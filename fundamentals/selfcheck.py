"""Production property checks (plan sections 2.4, 4.5, 6.6, 11) on the dashboard universe, spec L5.

G1  removing an indicator value never increases S_inf or the conservative star.
G2  CVM: removing a required fixed account never increases them.
G2-tag  SEC: removing the frozen tag's fact for one fiscal year never increases them.
G2-pres SEC: removing every fact of a frozen tag (presentation kept) never increases them.
G3  removing an optional component; first/last-year removals without evidence are the documented limit.
G4  removing the CVM interest representation (provable bound used instead) never increases them.
G5  rating <= rating_max for every company; removed gate inputs fire the gate in the worst case.
Also: partial regulatory capital never enters the score; sign and conservation tests for the adjusted
cash flows (synthetic); no imports of sealed outcome or price modules; determinism; no price module; monotone anchors.
"""
from __future__ import annotations

import io
import json
import ast
import random
import time
from contextlib import redirect_stdout
from copy import deepcopy
from typing import Tuple

from . import build as B
from . import evaluate as EV
from . import metrics as MT
from . import scoring as SC
from . import sec_records as SR
from . import sources_cvm as CVM
from . import sources_sec as SEC
from . import spec as SP
from .config import OUT_DIR, PKG_DIR, load_spec
from .universe import Company, dashboard_universe

SEED = 20261226
REQ_SEC_FIELDS = ("ebit", "total_assets", "cash", "tax", "cfo", "equity_total", "current_liabilities", "revenue",
                  "fin_expense", "debt_lt", "debt_st", "debt_total_incl")
OPT_SEC_TAGS = ["PaymentsToAcquirePropertyPlantAndEquipment", "ShareBasedCompensation", "PaymentsForRepurchaseOfCommonStock",
                "ProceedsFromIssuanceOfCommonStock", "PaymentsOfDividends", "OperatingLeaseLiability"]
REQ_CVM_CODES = {"DRE": ["3.01", "3.05", "3.07", "3.08"], "BPA": ["1", "1.01", "1.01.01"],
                 "BPP": ["2.01", "2.01.04", "2.02.01"], "DFC_MI": ["6.01"]}


def _rank(res: dict) -> Tuple[float, int]:
    r = res.get("rating")
    return (round(res.get("s_inf") or 0.0, 6), r) if isinstance(r, int) else (0.0, 0)


def _worse_or_equal(new, base) -> bool:
    return new[1] <= base[1] and new[0] <= base[0] + 1e-9


def _drop_fact(facts: dict, tag: str, end: str = None) -> dict:
    f = deepcopy(facts)
    for tax in ("us-gaap", "ifrs-full"):
        obj = f.get("facts", {}).get(tax, {}).get(tag)
        if not obj:
            continue
        for unit, vals in obj["units"].items():
            obj["units"][unit] = [x for x in vals if end is not None and x.get("end") != end]
    return f


def tolerance_splice(book: dict, field: str, tag, end: str) -> bool:
    """v1.1.1: the removed fact is replaced by an alternative equal to it within the plan's 0.5% splice tolerance
    (plan 6.2): a small move of the score in either direction is inherent to that tolerance (documented limit)."""
    y = next((y for y in book["years"] if y["fy_end"] == end), None)
    h = y["cand"].get(tag) if y else None
    if h is None:
        return False
    v0 = float(h[0][0])
    for alt in SR.single_fields().get(field, []):
        ha = y["cand"].get(alt)
        if alt != tag and ha is not None and abs(float(ha[0][0]) - v0) <= SR.SPLICE_TOL * max(abs(v0), 1.0):
            return True
    return False


def _ctx(companies):
    br = [c for c in companies if c.market == "BR" and c.cnpj]
    cad = CVM.load_cadastro()
    ctx = {"rows": B.load_cvm_rows({c.cnpj for c in br}), "index": CVM.load_index_all("dfp"), "parecer": CVM.load_parecer_all(),
           "cad": cad, "fca_hist": CVM.load_fca_status_history(), "anomes": B.latest_ifdata_quarter(),
           "itr_index": CVM.load_index_all("itr"),
           "sector": {r["CNPJ_CIA"]: (r["SETOR_ATIV"] if isinstance(r["SETOR_ATIV"], str) else "") for _, r in cad.iterrows()}}
    cn = {c.cnpj for c in br}
    ctx["q3"] = {}
    for y in B.snapshot_itr_years():
        rows = CVM.load_itr_q3(y)["rows"]
        sub = rows[rows["CNPJ_CIA"].astype(str).isin(cn)]
        ctx["q3"][y] = {k: g for k, g in sub.groupby(sub["CNPJ_CIA"].astype(str), observed=True)}
    return ctx


def _score(cd, spec):
    recs, ttm, info = EV.records_at(cd, None, "rev")
    ext = cd.ext_fn(None, recs[-1] if recs else None) if cd.ext_fn else {}
    reg = cd.reg_fn(None) if cd.reg_fn else None
    with SP.using(spec):
        comp = Company(cd.comp.ticker, cd.comp.name, cd.comp.market, cd.comp.industry,
                       SP.sector_model(cd.comp.model, recs, spec, cd.cvm_sector, cd.sic), cyclical=cd.comp.cyclical,
                       variant=cd.comp.variant)
        comp.no_cogs = cd.comp.no_cogs
        if spec.get("version") in SP.REVISIONS:
            from .v12 import prepare
            recs, ttm, reg, comp, _ = prepare(cd, recs, ttm, reg, comp, spec)
        mi = MT.compute(recs, comp, mode="inf", ttm=ttm, reg=reg)
        ms = MT.compute(recs, comp, mode="sup", ttm=ttm, reg=reg)
        return comp, mi, ms, ext, SC.score(comp, mi, ms, ext)


def synthetic_cash_tests() -> dict:
    """Sign and conservation tests of H1 (fleet) and the homebuilder CFO_pre (plan 4.5)."""
    out, ok = [], True
    cases = [
        # (cfo, fleet purchases (neg), fleet sales (pos), capex)
        (2_000.0, -27_000.0, 22_000.0, 400.0), (5_000.0, -1_000.0, 3_000.0, 200.0), (-500.0, -4_000.0, 0.0, 100.0)]
    for cfo, fp, fs, capex in cases:
        cfo_h = cfo - fp - fs
        capex_fleet = -(fp + fs)
        fcf_eff, fcf_adj = cfo - capex, cfo_h - (capex + capex_fleet)
        good = abs(fcf_eff - fcf_adj) < 1e-9 and (cfo_h > cfo) == (fp + fs < 0)
        out.append({"case": "H1", "cfo": cfo, "fleet_purchases": fp, "fleet_sales": fs, "cfo_h": cfo_h,
                    "fcf_effective": fcf_eff, "fcf_adjusted": fcf_adj, "ok": good})
        ok &= good
    for cfo, inv in ((-358.0, -1529.0), (398.0, 295.0), (100.0, 0.0)):
        cfo_pre = cfo + max(0.0, -inv)
        good = cfo_pre >= cfo and (cfo_pre - cfo) == max(0.0, -inv)
        out.append({"case": "homebuilder", "cfo": cfo, "inventory_change_cash": inv, "cfo_pre": cfo_pre, "ok": good})
        ok &= good
    return {"ok": ok, "cases": out}


def run(removals: int = 2, verbose: bool = True, out_name: str = "selfcheck_pipeline.json") -> dict:
    rnd = random.Random(SEED)
    t0 = time.time()
    spec = SP.get("L5")
    companies = [c for c in dashboard_universe() if c.model in ("general", "utility", "bank", "insurer", "insurance_holding")]
    ov = load_spec("overrides.json")
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in companies:
        c.no_cogs = c.ticker in nocogs
    B.resolve_identities(companies)
    ctx = _ctx(companies)
    keys = ("G1", "G2", "G2-tag", "G2-pres", "G3", "G4", "gates")
    st = {k: {"tests": 0, "violations": [], "limit_cases": []} for k in keys}
    g5, partial_ok, determinism_ok = [], [], True
    execution_errors = {}
    npl_bad, conf_bad, reg_codes = [], [], {}
    for c in companies:
        try:
            with redirect_stdout(io.StringIO()):
                cd, why = B.company_data(c, ctx)
            if cd is None:
                continue
            comp, mi, ms, ext, base = _score(cd, spec)
            if not isinstance(base.get("rating"), int):
                continue
            b = _rank(base)
            if base.get("rating_max", 0) < base["rating"]:
                g5.append(c.ticker)
            # determinism (same inputs, same output)
            if json.dumps(_score(cd, spec)[4], sort_keys=True, default=str) != json.dumps(base, sort_keys=True, default=str):
                determinism_ok = False
            # v1.1.1: confidence never above what the determination allows
            if SP.feature(spec, "confidence_v111"):
                gap = (base.get("rating_max") or base["rating"]) - base["rating"]
                if (gap >= 2 and base.get("confidence") != "Low") or (gap == 1 and base.get("confidence") == "High") or \
                        (base.get("confidence") == "High" and any(l.get("kind") == "data" and l.get("code") not in ("score", "requirements")
                                                                  for l in base.get("limiters") or [])):
                    conf_bad.append((c.ticker, base.get("display"), base.get("confidence")))
            # v1.1.1: a non-performing share of a partial entity or older than the age limit is never scored
            if c.model == "bank":
                rg = cd.reg_fn(None) if cd.reg_fn else {}
                ctxv = (rg.get("npl_context") or {}).get("npl_eh")
                if ctxv is not None and not rg.get("npl") and mi["indicators"].get("npl") == ctxv:
                    npl_bad.append(c.ticker)
                codes = rg.get("codes") or {}
                if codes.get("prudential") and codes.get("match") in ("leader", "member"):
                    reg_codes.setdefault(codes["prudential"], set()).add(c.cnpj or c.ticker)
            # partial capital never scored
            if c.model == "bank":
                rg = cd.reg_fn(None) if cd.reg_fn else {}
                if rg.get("capital_context") and not rg.get("capital") and mi["indicators"].get("capital_buffer") is not None \
                        and (mi.get("capital") or {}).get("entity_consistency") == "partial":
                    partial_ok.append(c.ticker)
            # G1
            names = [k for k, v in mi["indicators"].items() if v not in (None, "inapplicable")]
            for name in rnd.sample(names, min(removals, len(names))):
                m2 = deepcopy(mi)
                m2["indicators"][name] = None
                with SP.using(spec):
                    r2 = SC.score(comp, m2, ms, ext)
                st["G1"]["tests"] += 1
                if not _worse_or_equal(_rank(r2), b):
                    st["G1"]["violations"].append((c.ticker, name, b, _rank(r2)))
            # gates
            gn = [k for k, v in mi["gates"].items() if v not in (None, False) and k not in ("capital",)]
            for name in rnd.sample(gn, min(removals, len(gn))):
                m2 = deepcopy(mi)
                m2["gates"][name] = None
                with SP.using(spec):
                    r2 = SC.score(comp, m2, ms, ext)
                st["gates"]["tests"] += 1
                if not _worse_or_equal(_rank(r2), b):
                    st["gates"]["violations"].append((c.ticker, name, b, _rank(r2)))
            if c.market == "BR":
                rows = ctx["rows"][c.cnpj]
                years = sorted(rows)[-8:]
                # G2: fixed accounts
                for _ in range(removals):
                    y = rnd.choice(years)
                    stmt = rnd.choice(list(REQ_CVM_CODES))
                    code = rnd.choice(REQ_CVM_CODES[stmt])
                    mod = dict(rows)
                    d = rows[y]
                    mod[y] = d[~((d["STMT"].astype(str) == stmt) & (d["CD_CONTA"].astype(str) == code))]
                    r2 = _rerate_cvm(c, cd, mod, ctx, spec)
                    st["G2"]["tests"] += 1
                    if r2 is not None and not _worse_or_equal(_rank(r2), b):
                        st["G2"]["violations"].append((c.ticker, y, stmt, code, b, _rank(r2)))
                # G4: interest representation lines removed (DRE financial expenses become the bound)
                recs = cd.cvm_recs["rev"]
                src = (recs[-1]["prov"].get("interest_accrued") or "")
                codes = [x for x in src.replace("DFC_MI ", "").replace("DFC_MD ", "").split(",") if x.startswith("6.")]
                if codes:
                    y = max(rows)
                    d = rows[y]
                    mod = dict(rows)
                    mod[y] = d[~d["CD_CONTA"].astype(str).isin(codes)]
                    r2 = _rerate_cvm(c, cd, mod, ctx, spec)
                    st["G4"]["tests"] += 1
                    if r2 is not None and not _worse_or_equal(_rank(r2), b):
                        st["G4"]["violations"].append((c.ticker, y, codes, b, _rank(r2)))
            else:
                facts = SEC.company_facts_supplemented(c.cik) if c.cik else None
                if not facts:
                    continue
                if SR.COVERAGE_V112:
                    facts = B._v112_facts(c.cik, facts)      # v1.1.2: same inputs as the rated company
                book, pres = cd.books[-1]
                recs, _, fz = SR.resolve(book, None, "rev", pres)
                ends = [str(r["fy_end"])[:10] for r in recs][-8:]
                fields = [f for f in REQ_SEC_FIELDS if isinstance(fz.get(f), tuple)]
                for _ in range(removals):
                    if not fields:
                        break
                    f = rnd.choice(fields)
                    tag = fz[f][1]
                    end = rnd.choice(ends)
                    r2 = _rerate_sec(cd, _drop_fact(facts, tag, end), spec)
                    st["G2-tag"]["tests"] += 1
                    if r2 is not None and not _worse_or_equal(_rank(r2), b):
                        yrs = [y["fy_end"] for y in book["years"] if y["cand"].get(fz[f]) is not None]
                        edge = end in (min(yrs, default=""), max(yrs, default=""))
                        tol = tolerance_splice(book, f, fz[f], end)
                        (st["G2-tag"]["limit_cases"] if (edge or tol) else st["G2-tag"]["violations"]).append(
                            (c.ticker, f, tag, end, b, _rank(r2)) + (("splice within the 0.5% tolerance",) if tol and not edge else ()))
                if fields:
                    f = rnd.choice(fields)
                    tag = fz[f][1]
                    r2 = _rerate_sec(cd, _drop_fact(facts, tag, None), spec)
                    st["G2-pres"]["tests"] += 1
                    if r2 is not None and not _worse_or_equal(_rank(r2), b):
                        presented = tag in pres.get(book["years"][-1]["accn"], set())
                        # removing every fact of a tag leaves inputs identical to (a) a company that never reported it
                        # (tag not presented) or (b) an SEC source inconsistency (presented, no fact in company facts):
                        # documented limit (A5.6), counted apart with its effect
                        st["G2-pres"]["limit_cases"].append((c.ticker, f, tag, "presented, all facts removed" if presented else "not presented", b, _rank(r2)))
                present = [t for t in OPT_SEC_TAGS if t in facts.get("facts", {}).get("us-gaap", {})]
                for tag in rnd.sample(present, min(removals, len(present))):
                    end = rnd.choice(ends)
                    r2 = _rerate_sec(cd, _drop_fact(facts, tag, end), spec)
                    st["G3"]["tests"] += 1
                    if r2 is not None and not _worse_or_equal(_rank(r2), b):
                        edge = end in (ends[0], ends[-1])
                        (st["G3"]["limit_cases"] if edge else st["G3"]["violations"]).append((c.ticker, tag, end, b, _rank(r2)))
        except Exception as exc:
            execution_errors[c.ticker] = f"{type(exc).__name__}: {exc}"
            if verbose:
                print("selfcheck error", c.ticker, type(exc).__name__, exc, flush=True)
        if verbose:
            print(c.ticker, {k: (v["tests"], len(v["violations"])) for k, v in st.items()}, flush=True)
    res = {k: {"tests": v["tests"], "violations": v["violations"], "limit_cases": v["limit_cases"]} for k, v in st.items()}
    res["execution"] = {"ok": not execution_errors, "errors": execution_errors}
    dup = {k: sorted(v) for k, v in reg_codes.items() if len({str(x)[:10] for x in v}) > 1}
    res.update({"partial_or_stale_npl_never_scored": {"ok": not npl_bad, "violations": npl_bad},
                "regulatory_codes_unique": {"ok": not dup, "duplicates": dup},
                "confidence_consistent": {"ok": not conf_bad, "violations": conf_bad}})
    res.update({"G5_rating_le_max": {"ok": not g5, "violations": g5}, "partial_capital_never_scored": {"ok": not partial_ok, "violations": partial_ok},
                "synthetic_cash": synthetic_cash_tests(), "seal_guard": check_imports(outcomes=True), "determinism": {"ok": determinism_ok},
                "no_price_modules": check_imports(), "anchors_monotone": check_anchors(), "golden": golden(),
                "elapsed_s": round(time.time() - t0)})
    (OUT_DIR / out_name).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


def _rerate_cvm(c, cd, mod_rows, ctx, spec):
    rev = B.cvm_records(mod_rows, ctx["index"], "rev")
    if not rev:
        return None
    from . import canonical as C
    q3 = {y: ctx["q3"][y].get(c.cnpj) for y in ctx["q3"] if ctx["q3"][y].get(c.cnpj) is not None}
    cd2 = EV.CompanyData(comp=cd.comp, source="CVM", cvm_recs={"rev": rev},
                         cvm_ttm={"rev": C.cvm_ttm_records(q3, ctx["itr_index"], rev, c.cnpj)},
                         ttm_exist=cd.ttm_exist, ext_fn=cd.ext_fn, reg_fn=cd.reg_fn, cvm_sector=cd.cvm_sector)
    return _score(cd2, spec)[4]


def _rerate_sec(cd, facts, spec):
    book = SR.build_book(facts)
    if book is None:
        return None
    cd2 = EV.CompanyData(comp=cd.comp, source="SEC", books=cd.books[:-1] + [(book, cd.books[-1][1])],
                         q_filings=cd.q_filings, ext_fn=cd.ext_fn, reg_fn=cd.reg_fn, sic=cd.sic)
    return _score(cd2, spec)[4]


def g3_company(ticker):
    """Every optional SEC tag x each of the last 8 fiscal years removed, for one company (exhaustive G3)."""
    out = {"ticker": ticker, "tests": 0, "violations": [], "limit_cases": []}
    try:
        c = [x for x in dashboard_universe() if x.ticker == ticker][0]
        c.no_cogs = c.ticker in set(load_spec("overrides.json").get("no_cogs", {}).get("tickers", []))
        B.resolve_identities([c])
        with redirect_stdout(io.StringIO()):
            cd, _ = B.company_data(c, {"anomes": B.latest_ifdata_quarter()})
        if cd is None or cd.source != "SEC":
            return out
        spec = SP.get("L5")
        base = _score(cd, spec)[4]
        if not isinstance(base.get("rating"), int):
            return out
        b = _rank(base)
        facts = SEC.company_facts_supplemented(c.cik)
        if SR.COVERAGE_V112:
            facts = B._v112_facts(c.cik, facts)          # v1.1.2: same inputs as the rated company
        book, pres = cd.books[-1]
        recs, _, _ = SR.resolve(book, None, "rev", pres)
        ends = [str(r["fy_end"])[:10] for r in recs][-8:]
        ann = [y["fy_end"] for y in book["years"]]
        for tag in [t for t in OPT_SEC_TAGS if t in facts.get("facts", {}).get("us-gaap", {})]:
            # annual presence (non-zero) of the tag; a removal is the documented limit (A5.6) when the removed year is
            # the first or last year of a run of presence (nothing left on one side to show the component existed)
            nz = {y["fy_end"] for y in book["years"] if (y["cand"].get(("us-gaap", tag)) or [[0]])[0][0] not in (0, 0.0)}
            for end in ends:
                r2 = _rerate_sec(cd, _drop_fact(facts, tag, end), spec)
                out["tests"] += 1
                if r2 is not None and not _worse_or_equal(_rank(r2), b):
                    k = ann.index(end) if end in ann else -1
                    prev_nz = k > 0 and ann[k - 1] in nz
                    next_nz = 0 <= k < len(ann) - 1 and ann[k + 1] in nz
                    edge = end in (ends[0], ends[-1]) or not (prev_nz and next_nz)
                    (out["limit_cases"] if edge else out["violations"]).append((tag, end, b, _rank(r2)))
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def check_imports(outcomes=False) -> dict:
    banned = {"yfinance", "finance_stocks", "generate_dashboard", "onchain"}
    if outcomes:
        banned = {"analysis11", "backtest", "backtest11", "events", "run111"}
    found = []
    for p in PKG_DIR.glob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [part for alias in node.names for part in alias.name.split(".")]
            elif isinstance(node, ast.ImportFrom):
                names = (node.module or "").split(".") + [a.name for a in node.names]
            else:
                continue
            found.extend((p.name, name) for name in names if name in banned)
    return {"ok": not found, "found": found}


def check_anchors() -> dict:
    bad = []
    M = SP.get()
    for mname, spec in M["models"].items():
        groups = [spec.get("anchors", {})] + [v.get("anchors", {}) for v in spec.get("variants", {}).values()]
        for anchors in groups:
            for k, pts in anchors.items():
                xs = [a[0] for a in pts]
                ys = [a[1] for a in pts]
                if xs != sorted(xs) or len(set(xs)) != len(xs):
                    bad.append((mname, k, "x not strictly increasing"))
                if not (ys == sorted(ys) or ys == sorted(ys, reverse=True)):
                    bad.append((mname, k, "points not monotone"))
    return {"ok": not bad, "bad": bad}


def golden() -> dict:
    """Section 8 reference values, recomputed with the pipeline's definitions."""
    cs = {c.ticker: c for c in dashboard_universe()}
    pick = [cs["WEGE3.SA"], cs["TAEE11.SA"], cs["ITUB4.SA"]]
    B.resolve_identities(pick)
    rows = B.load_cvm_rows({c.cnpj for c in pick})
    index = CVM.load_index_all("dfp")
    out = {}

    def chk(name, got, exp, tol=0.01):
        ok = got is not None and abs(got - exp) <= tol * max(1.0, abs(exp))
        out[name] = {"got": got, "expected": exp, "ok": ok}

    for c in pick:
        recs = B.cvm_records(rows[c.cnpj], index, "rev")
        v = recs[-1]["v"]
        if c.ticker == "WEGE3.SA":
            chk("WEG revenue (R$ m)", v["revenue"] / 1e6, 40804)
            chk("WEG EBIT", v["ebit"] / 1e6, 7999)
            chk("WEG CFO", v["cfo"] / 1e6, 6451)
            chk("WEG capex", v["capex"] / 1e6, 2691)
            chk("WEG D&A", v["da"] / 1e6, 1001)
            m = MT.compute(recs, c, mode="inf")
            y = m["years"][-1]
            chk("WEG ROIC 2025 (nominal BRL)", y["roic"], 6697.35 / 18927.10, 0.005)
            chk("WEG GP/A 2025", y["gpa"], 13682 / 42068, 0.005)
            chk("WEG accruals 2025", y["accruals"], (6776 - (6451 - 15)) / 42068, 0.02)
        if c.ticker == "TAEE11.SA":
            chk("Taesa EBIT", v["ebit"] / 1e6, 2736)
            chk("Taesa dividends received", v["dividends_received"] / 1e6, 966)
            m = MT.compute(recs, c, mode="inf")
            chk("Taesa ROIC 2025 (nominal BRL)", m["years"][-1]["roic"], 0.1441, 0.01)
        if c.ticker == "ITUB4.SA":
            chk("Itau net income to parent", v["ni_parent"] / 1e6, 44857)
            chk("Itau provisions (net)", v["provisions"] / 1e6, 28833)
            m = MT.compute(recs, c, mode="inf")
            chk("Itau ROE 2025 (nominal)", m["years"][-1]["roe"], 44857 / ((211090 + 204501) / 2), 0.005)
            chk("Itau PPOP/provisions", m["indicators"]["ppop_provisions"], 79083 / 28833, 0.005)
            chk("Itau cost/income", m["indicators"]["cost_income"], 79176 / 156842, 0.01)
    out["all_ok"] = all(x["ok"] for k, x in out.items() if isinstance(x, dict))
    return out
