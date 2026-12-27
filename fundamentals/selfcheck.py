"""Property tests and golden values (plan section 11.11 and section 8).

G1  removing an indicator value never increases S_inf or the star rating.
G2  removing a required raw accounting field (before indicators are computed)
    never increases S_inf or the star rating.
G3  removing an optional component line never increases them; edge-year removals
    with no other evidence are the documented indistinguishable limit and are
    counted separately.
Also: removed gate inputs trigger the gate; determinism; as-of builds never use
later filings; no price module is imported; anchors are monotone.
"""
from __future__ import annotations

import ast
import json
import math
import random
import time
from copy import deepcopy
from typing import Dict, List, Tuple

import pandas as pd

from . import build as B
from . import canonical as C
from . import metrics as MT
from . import scoring as SC
from . import sources_cvm as CVM
from . import sources_sec as SEC
from .config import OUT_DIR, PKG_DIR, methodology
from .universe import dashboard_universe

SEED = 20261226
REQ_CVM_CODES = {"DRE": ["3.01", "3.05", "3.07", "3.08"], "BPA": ["1", "1.01", "1.01.01"],
                 "BPP": ["2.01", "2.01.04", "2.02.01"], "DFC_MI": ["6.01"]}
REQ_SEC_TAGS = ["OperatingIncomeLoss", "Assets", "CashAndCashEquivalentsAtCarryingValue", "IncomeTaxExpenseBenefit",
                "NetCashProvidedByUsedInOperatingActivities", "StockholdersEquity", "LiabilitiesCurrent"]
OPT_SEC_TAGS = ["PaymentsToAcquirePropertyPlantAndEquipment", "ShareBasedCompensation", "PaymentsForRepurchaseOfCommonStock",
                "ProceedsFromIssuanceOfCommonStock", "PaymentsOfDividends", "LongTermDebtNoncurrent", "DebtCurrent"]


def _rank(res: dict) -> Tuple[float, int]:
    r = res.get("rating")
    if not isinstance(r, int):
        return (0.0, 0)
    return (round(res.get("s_inf", 0.0), 6), r)


def _rate(c, recs, ext, reg):
    return B.rate_company(c, recs, ext, reg)


def _sec_drop(facts: dict, tag: str, end: str) -> dict:
    f = deepcopy(facts)
    for tax in ("us-gaap", "ifrs-full"):
        obj = f.get("facts", {}).get(tax, {}).get(tag)
        if not obj:
            continue
        for unit, vals in obj["units"].items():
            obj["units"][unit] = [x for x in vals if x.get("end") != end]
    return f


def run(sample: int = 0, removals: int = 3, verbose: bool = True) -> dict:
    rnd = random.Random(SEED)
    t0 = time.time()
    companies = [c for c in dashboard_universe() if c.model in ("general", "utility", "bank", "insurer", "insurance_holding")]
    ov = json.loads((PKG_DIR / "overrides.json").read_text(encoding="utf-8"))
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in companies:
        c.no_cogs = c.ticker in nocogs
    B.resolve_identities(companies)
    if sample:
        companies = rnd.sample(companies, sample)
    br = [c for c in companies if c.market == "BR" and c.cnpj]
    rows = B.load_cvm_rows({c.cnpj for c in br})
    index = CVM.load_index_all("dfp")
    parecer = CVM.load_parecer_all()
    cad = CVM.load_cadastro()
    fca = CVM.load_fca_status_history()
    anomes = B.latest_ifdata_quarter()
    stats = {k: {"tests": 0, "violations": [], "limit_cases": 0} for k in ("G1", "G2", "G3", "gates")}
    for c in companies:
        try:
            if c.market == "BR":
                if c.cnpj not in rows:
                    continue
                base_rows = rows[c.cnpj]
                recs = B.cvm_records(base_rows, index, "rev")
                if not recs:
                    continue
                ext = {"audit": B.audit_status(parecer, c.cnpj, recs[-1]["fy_end"]), "distress": B.br_distress(cad, fca, c.cnpj, None)}
                reg = B.bank_reg_v10(c.cnpj, c.name, anomes) if c.model == "bank" else None
            else:
                if not c.cik:
                    continue
                facts = SEC.company_facts(c.cik)
                if not facts:
                    continue
                recs, _ = B.sec_records(c.cik, "rev")
                ext, reg = {"audit": "not_applicable", "distress": None}, None
            base = _rate(c, recs, ext, reg)
            if base.get("rating") in ("N/A",):
                continue
            # ---- G1: indicator removal
            m_inf = MT.compute(recs, c, mode="inf", reg=reg)
            m_sup = MT.compute(recs, c, mode="sup", reg=reg)
            names = [k for k, v in m_inf["indicators"].items() if v not in (None, "inapplicable")]
            for name in rnd.sample(names, min(removals, len(names))):
                mi = deepcopy(m_inf)
                mi["indicators"][name] = None
                res = SC.score(c, mi, m_sup, ext)
                stats["G1"]["tests"] += 1
                if _rank(res) > _rank(base):
                    stats["G1"]["violations"].append((c.ticker, name, _rank(base), _rank(res)))
            # ---- gates: removing gate inputs triggers the gate
            gnames = [k for k, v in m_inf["gates"].items() if v is not None and k != "capital"]
            for name in rnd.sample(gnames, min(removals, len(gnames))):
                mi = deepcopy(m_inf)
                mi["gates"][name] = None
                res = SC.score(c, mi, m_sup, ext)
                stats["gates"]["tests"] += 1
                if _rank(res) > _rank(base):
                    stats["gates"]["violations"].append((c.ticker, name, _rank(base), _rank(res)))
            # ---- G2 / G3: raw removal before indicators
            if c.market == "BR":
                years = sorted(base_rows)[-10:]
                for test in ("G2", "G3"):
                    for _ in range(removals):
                        y = rnd.choice(years)
                        df = base_rows[y]
                        u = df[(df["ORDEM"].astype(str) == "U")]
                        if test == "G2":
                            stmt = rnd.choice(list(REQ_CVM_CODES))
                            code = rnd.choice(REQ_CVM_CODES[stmt])
                            mask = (df["STMT"].astype(str) == stmt) & (df["CD_CONTA"].astype(str) == code)
                        else:
                            cand = u[u["STMT"].astype(str).isin(["DFC_MI", "DFC_MD"]) &
                                     u["CD_CONTA"].astype(str).str.match(r"^6\.0[123]\.\d\d$|^6\.01\.01\.\d\d$")]
                            if cand.empty:
                                continue
                            code = rnd.choice(cand["CD_CONTA"].astype(str).tolist())
                            mask = df["CD_CONTA"].astype(str) == code
                        mod = dict(base_rows)
                        mod[y] = df[~mask]
                        r2 = B.cvm_records(mod, index, "rev")
                        res = _rate(c, r2, ext, reg) if r2 else {"rating": "N/A"}
                        stats[test]["tests"] += 1
                        if _rank(res) > _rank(base):
                            stats[test]["violations"].append((c.ticker, y, code, _rank(base), _rank(res)))
            else:
                ends = sorted({r["fy_end"].strftime("%Y-%m-%d") for r in recs})[-10:]
                for test, tags in (("G2", REQ_SEC_TAGS), ("G3", OPT_SEC_TAGS)):
                    for _ in range(removals):
                        end = rnd.choice(ends)
                        tag = rnd.choice(tags)
                        f2 = _sec_drop(facts, tag, end)
                        r2 = C.sec_company_records(f2, "rev")
                        C.apply_evidence_rule(r2, C.OPTIONAL_SEC, zero_is_gap=("capex", "da"))
                        res = _rate(c, r2, ext, reg) if r2 else {"rating": "N/A"}
                        stats[test]["tests"] += 1
                        if _rank(res) > _rank(base):
                            edge = end in (ends[0], ends[-1])
                            if test == "G3" and edge:
                                stats[test]["limit_cases"] += 1
                            else:
                                stats[test]["violations"].append((c.ticker, end, tag, _rank(base), _rank(res)))
        except Exception as exc:
            stats.setdefault("errors", []).append((c.ticker, f"{type(exc).__name__}: {exc}"))
        if verbose:
            print(c.ticker, {k: (v["tests"], len(v["violations"])) for k, v in stats.items() if isinstance(v, dict)}, flush=True)
    stats["elapsed_s"] = round(time.time() - t0, 1)
    stats["no_price_modules"] = check_imports()
    stats["anchors_monotone"] = check_anchors()
    stats["golden"] = golden()
    stats["determinism"] = determinism()
    stats["asof_no_leak"] = asof_check()
    (OUT_DIR / "selfcheck.json").write_text(json.dumps(stats, indent=1, default=str), encoding="utf-8")
    return stats


def check_imports() -> dict:
    banned = {"yfinance", "finance_stocks", "generate_dashboard", "onchain"}
    found = []
    for p in PKG_DIR.glob("*.py"):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found += [(p.name, a.name) for a in node.names if a.name.split(".")[0] in banned]
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in banned:
                found.append((p.name, node.module))
    return {"ok": not found, "found": found}


def check_anchors() -> dict:
    bad = []
    M = methodology()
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


def determinism() -> dict:
    a = B.build_snapshot(["WEGE3.SA", "MSFT", "ITUB4.SA"], verbose=False, write=False)["companies"]
    b = B.build_snapshot(["WEGE3.SA", "MSFT", "ITUB4.SA"], verbose=False, write=False)["companies"]
    strip = lambda d: json.dumps(d, sort_keys=True, default=str)
    return {"ok": strip(a) == strip(b)}


def asof_check() -> dict:
    """As-of builds must not use filings received after the as-of date."""
    asof = pd.Timestamp("2019-12-31")
    cs = {c.ticker: c for c in dashboard_universe()}
    pick = [cs[t] for t in ("WEGE3.SA", "PETR4.SA", "MSFT", "INTC")]
    B.resolve_identities(pick)
    rows = B.load_cvm_rows({c.cnpj for c in pick if c.cnpj})
    index = CVM.load_index_all("dfp")
    leaks = []
    for c in pick:
        if c.market == "BR":
            recs = C.cvm_company_records(rows[c.cnpj], index, "pit")
        else:
            recs = C.sec_company_records(SEC.company_facts(c.cik), "pit")
        used, _ = MT.available(recs, asof, "pit")
        for r in used:
            if r["filed"] > asof or (r.get("filed_value") is not None and not pd.isna(r["filed_value"]) and r["filed_value"] > asof):
                leaks.append((c.ticker, str(r["fy_end"])[:10]))
            for k, f in (r.get("vf") or {}).items():
                if f and f > asof.strftime("%Y-%m-%d") and r["v"].get(k) is not None:
                    leaks.append((c.ticker, k, f))
    return {"ok": not leaks, "leaks": leaks[:20]}
