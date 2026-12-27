"""Snapshot build for the dashboard universe (latest data, operational view)."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from . import canonical as C
from . import metrics as MT
from . import sources_cvm as CVM
from . import sources_reg as REG
from . import sources_sec as SEC
from .config import load_spec
from .spec import get as methodology
from .universe import Company, dashboard_universe

AUDIT_MAP = {"Sem Ressalva": "clean", "Com Ressalva": "qualified", "Negativa de Opinião": "adverse", "Adverso": "adverse"}


def _cnpj_root(cnpj: str) -> str:
    return re.sub(r"\D", "", cnpj)[:8]


def resolve_identities(companies: List[Company]) -> None:
    fca = CVM.load_fca_securities()
    t2c = SEC.ticker_to_cik()
    tick2cnpj = dict(zip(fca["Codigo_Negociacao"], fca["CNPJ_Companhia"]))
    for c in companies:
        if c.model in ("not_company",):
            continue
        if c.market == "BR":
            if not c.cnpj:
                c.cnpj = tick2cnpj.get(c.ticker.replace(".SA", "").upper())
            if not c.cnpj and c.share_class_group:
                for o in companies:
                    if o.share_class_group == c.share_class_group and o is not c:
                        cand = o.cnpj or tick2cnpj.get(o.ticker.replace(".SA", "").upper())
                        if cand:
                            c.cnpj = cand
                            c.notes.append(f"CNPJ from share-class group {c.share_class_group}")
                            break
            if not c.cnpj:
                c.notes.append("CNPJ not found in CVM FCA securities file")
        else:
            if not c.cik:
                c.cik = t2c.get(c.ticker.upper()) or t2c.get(c.ticker.upper().replace("-", "."))
            if not c.cik:
                c.notes.append("CIK not found in SEC company_tickers")


def load_cvm_rows(cnpjs: set) -> Dict[str, Dict[int, pd.DataFrame]]:
    out: Dict[str, Dict[int, pd.DataFrame]] = defaultdict(dict)
    for y in CVM.dfp_years():
        rows = CVM.load_year("dfp", y)["rows"]
        sub = rows[rows["CNPJ_CIA"].astype(str).isin(cnpjs)]
        for k, g in sub.groupby(sub["CNPJ_CIA"].astype(str), observed=True):
            out[k][y] = g
    return out


def snapshot_itr_years():
    # A live TTM needs a recent ITR and its opening balance twelve months earlier.
    earliest = pd.Timestamp.now().normalize() - pd.Timedelta(days=183 + 372)
    return [y for y in CVM.itr_years() if y >= earliest.year]


def cvm_records(rows_by_file, index, track):
    recs = C.cvm_company_records(rows_by_file, index, track)
    from . import sec_records as SR
    if SR.COVERAGE_V112:
        _v112_dmpl_sbc(recs)
    # CVM: integrity checks already decide zero vs gap; only reported zeros sandwiched by presence become gaps
    C.apply_evidence_rule(recs, ("capex", "da"), zero_is_gap=("capex", "da"), none_to_zero=False)
    return recs


def _v112_dmpl_sbc(recs: List[dict]) -> None:
    """v1.1.2: direct-method cash flow statements carry no reconciliation lines, so the share-based payment
    add-back cannot appear in them by construction. The equity-settled share-based payments recognized in the
    year are read from the same filing's DMPL (fixed account 5.04.03), only when the DMPL reconciles."""
    for r in recs:
        v, prov = r["v"], r["prov"]
        if v.get("sbc") is not None or not str(prov.get("cfo", "")).startswith("DFC_MD"):
            continue
        ordem = "U" if r["value_file_year"] == r["file_year"] else "P"
        try:
            d = CVM.dmpl_sbc(r["cnpj"], int(r["value_file_year"]), ordem, r["scope"], str(r["fy_end"])[:10])
        except Exception:
            d = None
        if d is not None:
            v["sbc"] = d["sbc"]
            prov["sbc"] = d["source"] + " (direct-method DFC: equity-settled share-based payments from the DMPL)"
            r["flags"].add("sbc_from_dmpl")


def audit_status(parecer: pd.DataFrame, cnpj: str, fy_end: pd.Timestamp) -> str:
    p = parecer[(parecer["CNPJ_CIA"] == cnpj) & (parecer["DT_REFER"] == fy_end)]
    if p.empty:
        return "missing"
    types = set(p["TP_RELAT_AUD"].map(AUDIT_MAP).dropna())
    if "adverse" in types:
        return "adverse"
    if "qualified" in types:
        return "qualified"
    return "clean" if types else "missing"


def br_distress(cad: pd.DataFrame, fca_hist: pd.DataFrame, cnpj: str, asof: Optional[pd.Timestamp]) -> Optional[str]:
    rows = cad[cad["CNPJ_CIA"] == cnpj]
    for _, r in rows.iterrows():
        sit = str(r.get("SIT_EMISSOR") or "")
        dt = pd.to_datetime(r.get("DT_INI_SIT_EMISSOR"), errors="coerce")
        if CVM.DISTRESS_RE.search(sit) and (asof is None or (pd.notna(dt) and dt <= asof)):
            return f"issuer status: {sit.title()} since {str(dt)[:10]}"
    h = fca_hist[fca_hist["CNPJ_Companhia"] == cnpj]
    if asof is not None:
        h = h[h["Data_Situacao_Emissor"] <= asof]
    if not h.empty:
        last = h.sort_values(["FCA_YEAR", "Data_Situacao_Emissor"]).iloc[-1]
        sit = str(last.get("Situacao_Emissor") or "")
        if CVM.DISTRESS_RE.search(sit):
            return f"issuer status (FCA): {sit}"
    return None


def us_distress(subs: Optional[dict], asof: pd.Timestamp, months: int = 24) -> Optional[str]:
    if not subs:
        return None
    lo = asof - pd.DateOffset(months=months)
    for form, date, items in subs.get("_filings", []):
        if form.startswith("8-K") and items and "1.03" in str(items):
            d = pd.Timestamp(date)
            if lo < d <= asof:
                return f"8-K item 1.03 (bankruptcy/receivership) filed {date}"
    return None


def latest_ifdata_quarter() -> int:
    now = datetime.now()
    for y in (now.year, now.year - 1):
        for m in (12, 9, 6, 3):
            am = y * 100 + m
            if am > now.year * 100 + now.month:
                continue
            if REG.cadastro(am):
                return am
    return 202412


NPL_MAX_AGE_MONTHS = 15     # v1.1.1: staleness threshold of the v1.0 plan (13: data older than 15 months is stale)


def bank_reg(cnpj: Optional[str], name: str, anomes: int, ref: Optional[pd.Timestamp] = None) -> dict:
    """Regulatory indicators of a bank (BCB IF.data) with entity consistency (v1.1 adjustment 2, extended in
    v1.1.1 to every regulatory indicator, not only capital).

    ``cnpj`` None = entity without a Brazilian CNPJ (foreign holding): name search only, always 'partial'.
    Capital and the E-H non-performing share enter the score only when the measured conglomerate is led by
    (or includes) the rated entity; otherwise they are context. The E-H share (Res. 2.682, IF.data report 8)
    ended in 2024-12 with Res. CMN 4.966: an observation older than NPL_MAX_AGE_MONTHS before ``ref`` is not
    scored. Under P2 a consistent conglomerate's domestic problem-asset share may replace E-H."""
    root = _cnpj_root(cnpj) if cnpj else None
    ref = pd.Timestamp(ref) if ref is not None else pd.Timestamp.now().normalize()
    codes = REG.conglomerates_for_root(root, anomes, name_hint=name)
    out = {"codes": codes, "pipeline": "1.1.1"}
    if anomes >= 202503:
        out["credit_quality_regime"] = "Res. CMN 4.966"
    consistent = codes.get("match") in ("leader", "member")
    if codes.get("prudential"):
        cap = REG.bank_capital(codes["prudential"], anomes)
        if cap is not None:
            cap["entity_consistency"] = "consistent" if consistent else "partial"
            cap["rated_root"], cap["conglomerate_leader_root"], cap["match"] = root, codes.get("leader_root"), codes.get("match")
        if consistent:
            out["capital"] = cap
        else:
            out["capital_context"] = cap
        cq = REG.bank_credit_quality_4966(codes["prudential"], anomes) if anomes >= 202503 else None
        if cq is not None:
            out["credit_quality_4966_context"] = cq
        if anomes >= 202503:
            pa = REG.bank_problem_assets(codes["prudential"], anomes)
            if pa is not None:
                pa["entity_consistency"] = "consistent" if consistent else "partial"
                out["npl_4966"] = pa
    npl = None
    if codes.get("financial"):
        npl = REG.bank_npl(codes["financial"], anomes)
    elif codes.get("prudential"):
        npl = REG.bank_npl(codes["prudential"], anomes)
    if npl is not None:
        age = (ref.year - npl["anomes"] // 100) * 12 + (ref.month - npl["anomes"] % 100)
        npl["age_months"] = age
        npl["entity_consistency"] = "consistent" if consistent else "partial"
        if not consistent:
            npl["not_scored"] = "measured entity is not shown to be the rated one (context only)"
        elif age > NPL_MAX_AGE_MONTHS:
            npl["not_scored"] = (f"E-H data-base {npl['anomes']} is {age} months old (> {NPL_MAX_AGE_MONTHS}); the E-H series "
                                 "(Res. 2.682) ended in 2024-12 with Res. CMN 4.966")
        if npl.get("not_scored"):
            out["npl_context"] = npl
        else:
            out["npl"] = npl
    return out


M_LOOK = methodology()["models"]["holding_lookthrough"]


# ====================================================================== v1.1 snapshot
def _clean(x):
    if isinstance(x, float) and not math.isfinite(x):
        return str(x)
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, set):
        return sorted(_clean(v) for v in x)
    return x


def _v112_facts(cik: int, facts: dict) -> dict:
    """v1.1.2: company facts without blank-check shell filings, plus extension face lines mapped by label (FSDS)."""
    from . import sources_fsds as F
    spac = F.blank_check_accessions(cik)
    out = {**facts, "facts": {tax: dict(tags) for tax, tags in facts.get("facts", {}).items()}}
    out["_v112_annual_from_instance"] = _v112_missing_annual(cik, out, spac)
    if spac:
        for tax, tags in out["facts"].items():
            for tag, node in list(tags.items()):
                units = {u: [x for x in v if x.get("accn") not in spac] for u, v in node.get("units", {}).items()}
                tags[tag] = {**node, "units": units}
        out["_v112_blank_check_excluded"] = sorted(spac)
    ext = F.face_extension_facts(cik)
    if ext:
        known = set()
        for tags in out["facts"].values():
            for node in tags.values():
                for vals in node.get("units", {}).values():
                    known.update(x["end"] for x in vals if x.get("end"))
        known = sorted(known)
        unit = C._choose_currency(out["facts"]) or "USD"
        tx = out["facts"].setdefault("us-gaap", {})
        added = 0
        for e in ext:
            if e["accn"] in spac:
                continue
            end = SEC._snap(f"{e['ddate'][:4]}-{e['ddate'][4:6]}-{e['ddate'][6:8]}", known)
            x = {"end": end, "val": e["val"], "accn": e["accn"], "fy": e["fy"], "fp": e["fp"], "form": e["form"],
                 "filed": e["filed"], "src": e["src"], "label": e["label"], "ext_tag": e["ext_tag"]}
            if e["qtrs"]:
                approx = (pd.Timestamp(end) - pd.DateOffset(months=3 * e["qtrs"])) + pd.offsets.MonthEnd(0)
                x["start"] = (pd.Timestamp(SEC._snap(approx.strftime("%Y-%m-%d"), known)) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            node = tx.get(e["tag"], {"units": {}})
            lst = list(node.get("units", {}).get(unit, []))
            if any(y.get("accn") == e["accn"] and y.get("end") == end and y.get("start") == x.get("start") for y in lst):
                continue
            lst.append(x)
            tx[e["tag"]] = {**node, "units": {**node.get("units", {}), unit: lst}}
            added += 1
        out["_v112_face_extension_facts"] = added
        out["_v112_recent_filings"] = _v112_recent_mapped(cik, ext, out, unit, spac)
    from .sec_reconciliation import add_prospectus, exclude_treasury_purchases
    exclude_treasury_purchases(cik, out)
    add_prospectus(cik, out, SEC.submissions(cik) or {}, spac)
    return out


def _v112_missing_annual(cik: int, out: dict, spac: set) -> List[str]:
    """Recover missing annual filings and the latest eligible 10-Q from the registrant's own instance."""
    from . import sec_records as SR
    from . import sources_xbrl as X
    sm = SEC.submissions(cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    col = lambda k: rec.get(k, [""] * n)
    filings = list(zip(col("accessionNumber"), col("form"), col("filingDate"), col("reportDate")))
    ends = {a: rd for a, form, _, rd in filings if rd and a not in spac and form in C.ANNUAL_FORMS | SR.QUARTER_FORMS}
    # A cover-page share count (or one isolated income fact) is not a complete filing.
    flows, balances = defaultdict(set), set()
    last_end = ""
    for field in ("ni", "cfo", "total_assets"):
        for tax, tag in C.TAGS[field]:
            for unit, values in out["facts"].get(tax, {}).get(tag, {}).get("units", {}).items():
                for x in values:
                    a, end, start = x.get("accn"), x.get("end"), x.get("start")
                    if not end or ends.get(a) != end or x.get("val") is None:
                        continue
                    if field == "total_assets" and not start:
                        balances.add((a, unit))
                    elif field != "total_assets" and start:
                        days = C._days(start, end)
                        if x.get("form") in C.ANNUAL_FORMS and 350 <= days <= 380:
                            last_end = max(last_end, end)
                        elif x.get("form") not in SR.QUARTER_FORMS or not 60 <= days <= 300:
                            continue
                        flows[a, unit, start].add(field)
    present = {a for (a, unit, _), fields in flows.items() if len(fields) == 2 and (a, unit) in balances}
    done = []
    latest_q = max((rd for form, rd in zip(col("form"), col("reportDate")) if form in SR.QUARTER_FORMS and rd and rd > last_end), default=None)
    for accn, form, fdate, rd in filings:
        quarterly = form in SR.QUARTER_FORMS and rd == latest_q
        if (not quarterly and form not in C.ANNUAL_FORMS) or accn in present or accn in spac or not rd or rd < last_end:
            continue
        try:
            fs = X.facts(int(cik), accn)
        except Exception:
            continue
        added = 0
        for f in fs:
            if f["dims"] or str(f.get("entity_id", "")).lstrip("0") != str(int(cik)) or f["prefix"] not in ("us-gaap", "ifrs-full", "dei"):
                continue
            end = f["end"] or f["instant"]
            if not end:
                continue
            x = {"end": end, "val": f["value"], "accn": accn, "form": form, "filed": fdate, "decimals": f.get("decimals"),
                 "src": "XBRL-instance (filing absent from company facts)"}
            if f["start"]:
                x["start"] = f["start"]
            tags = out["facts"].setdefault(f["prefix"], {})
            node = tags.get(f["tag"], {"units": {}})
            unit = f["unit"] or "pure"
            lst = list(node.get("units", {}).get(unit, []))
            if any(y.get("accn") == accn and y.get("end") == end and y.get("start") == x.get("start") for y in lst):
                continue
            lst.append(x)
            tags[f["tag"]] = {**node, "units": {**node.get("units", {}), unit: lst}}
            added += 1
        if added:
            done.append(f"{accn} ({form} {rd}, {added} facts)")
    return done


def _v112_recent_mapped(cik: int, ext: List[dict], out: dict, unit: str, spac: set) -> int:
    """Filings newer than the latest FS Data Sets quarter: the same face lines (tag -> concept mapping learned from the
    company's previous filings) are read from the filing's own XBRL instance (EDGAR Archives), exact periods."""
    from . import sources_fsds as F
    from . import sources_xbrl as X
    c = F.con()
    if c is None or not ext:
        return 0
    mapping = {}
    for e in ext:
        mapping.setdefault(e["ext_tag"], e["tag"])
    known = {a for (a,) in c.execute("SELECT accn FROM sub WHERE cik = ?", (int(cik),))}
    last_q = c.execute("SELECT MAX(quarter) FROM sub").fetchone()[0] or ""
    sm = SEC.submissions(cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    rows = list(zip(rec.get("accessionNumber", []), rec.get("form", []), rec.get("filingDate", [])))
    tx = out["facts"].setdefault("us-gaap", {})
    added = 0
    for accn, form, fdate in rows:
        if accn in known or accn in spac or form not in ("10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A"):
            continue
        q = f"{fdate[:4]}q{(int(fdate[5:7]) - 1) // 3 + 1}"
        if q <= last_q:
            continue                                  # in a published quarter but not in the extract: not a periodic XBRL filing
        try:
            facts = X.facts(int(cik), accn)
        except Exception:
            continue
        for f in facts:
            tgt = mapping.get(f["tag"])
            if tgt is None or f["dims"] or (f["unit"] or "").upper() != unit.upper():
                continue
            end = f["end"] or f["instant"]
            x = {"end": end, "val": f["value"], "accn": accn, "form": form, "filed": fdate, "src": "XBRL-instance (face line mapped)",
                 "ext_tag": f["tag"]}
            if f["start"]:
                x["start"] = f["start"]
            node = tx.get(tgt, {"units": {}})
            lst = list(node.get("units", {}).get(unit, []))
            if any(y.get("accn") == accn and y.get("end") == end and y.get("start") == x.get("start") for y in lst):
                continue
            lst.append(x)
            tx[tgt] = {**node, "units": {**node.get("units", {}), unit: lst}}
            added += 1
    return added


def _v112_presented(cik: int) -> Dict[str, set]:
    from . import sources_fsds as F
    from . import sec_records as SR
    pres = {k: set(v) for k, v in SEC.presented_tags(cik).items()}
    for accn, tags in F.presented_full(cik).items():
        pres.setdefault(accn, set()).update(tags)
    ext = F.face_extension_facts(cik)
    mapped_src = {}
    for e in ext:                                    # an extension line mapped by label is a presented line
        pres.setdefault(e["accn"], set()).add(e["tag"])
        mapped_src.setdefault(e["tag"], set()).add(e["ext_tag"])
    recognized = {f: SR._np_tags(f) | ({t for k, v in mapped_src.items() if k == "ShareBasedCompensation" for t in v}
                                       if f == "sbc" else set()) for f in SR.NP_FIELDS}
    for accn, marks in F.cash_flow_markers(cik, recognized).items():
        pres.setdefault(accn, set()).update(marks)
    return pres


def _v112_bank_capital(cik: int, max_age_months: int = 15) -> Optional[dict]:
    """v1.1.2: bank-holding CET1 and the requirement stated by the same holding, from the most recent 10-Q/10-K
    (filing index, so filings newer than the latest FS Data Sets quarter count). Order per filing: the XBRL
    instance (holding context, binding approach); else the filing's capital table (untagged MD&A), used only
    for a company whose table reproduced the XBRL-tagged holding value of an earlier filing (cross-check)."""
    from . import sources_xbrl as X
    sm = SEC.submissions(cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    col = lambda k: rec.get(k, [""] * n)
    rows = [(a, f, fd, rd, doc) for a, f, fd, rd, doc in zip(col("accessionNumber"), col("form"), col("filingDate"),
                                                               col("reportDate"), col("primaryDocument"))
            if f in ("10-K", "10-Q") and rd]
    rows.sort(key=lambda x: (x[3], x[2]), reverse=True)
    now = pd.Timestamp.now()
    rows = [r for r in rows if (now - pd.Timestamp(r[3])).days <= max_age_months * 31]
    name = sm.get("name", "")
    found_xbrl, html_ok, cross = {}, None, None
    for accn, form, fdate, pe, doc in rows:
        try:
            h = X.holding_cet1(int(cik), accn, pe)
        except Exception:
            h = None
        if h:
            found_xbrl[accn] = (h, form, fdate, pe, doc)
    # cross-check of the table rule on filings that carry both (newest first)
    for accn, (h, form, fdate, pe, doc) in found_xbrl.items():
        try:
            t = X.holding_cet1_html(int(cik), accn, pe, doc, name)
        except Exception:
            t = None
        if t is None:
            continue
        ok = abs(t["cet1_ratio"] - h["cet1_ratio"]) < 5e-4 and abs(t["cet1_required"] - h["cet1_required"]) < 5e-4
        cross = {"accn": accn, "date": pe, "xbrl": [h["cet1_ratio"], h["cet1_required"]],
                 "table": [t["cet1_ratio"], t["cet1_required"]], "match": ok}
        html_ok = ok
        break
    for accn, form, fdate, pe, doc in rows:
        h = found_xbrl.get(accn, (None,))[0]
        method = "xbrl"
        if h is None and html_ok:
            try:
                h = X.holding_cet1_html(int(cik), accn, pe, doc, name)
            except Exception:
                h = None
            method = "html_table"
        if h:
            return {"cet1": h["cet1_ratio"], "requirement": h["cet1_required"], "approach": h["approach"],
                    "approaches": h["approaches"], "date": h["date"], "accn": accn, "form": form, "filed": fdate,
                    "entity": h.get("entity", "filer (bank holding company, consolidated)"),
                    "source": h["source"] + " (holding, consolidated)", "method": method, "table_cross_check": cross,
                    "requirement_basis": "CET1 requirement stated by the same holding in the same filing (incl. buffers)",
                    "regime": "US Basel III (12 CFR 217)", "entity_consistency": "consistent"}
    return None


def company_data(c: Company, ctx: dict):
    """CompanyData for a dashboard company (latest data)."""
    from . import evaluate as EV
    from . import sec_records as SR
    if c.market == "BR":
        rows = ctx["rows"].get(c.cnpj)
        if not rows:
            return None, "no CVM filings found"
        rev = cvm_records(rows, ctx["index"], "rev")
        if not rev:
            return None, "no usable CVM statements"
        periods = {y: group[c.cnpj] for y, group in ctx["q3"].items() if c.cnpj in group}
        cd = EV.CompanyData(comp=c, source="CVM", cvm_recs={"rev": rev},
                            cvm_ttm={"rev": C.cvm_ttm_records(periods, ctx["itr_index"], rev, c.cnpj)},
                            ttm_exist=C.ttm_existence_cvm(ctx["itr_index"], c.cnpj),
                            cvm_sector=ctx["sector"].get(c.cnpj, ""))
        parecer, cad, fca_hist = ctx["parecer"], ctx["cad"], ctx["fca_hist"]
        cd.ext_fn = lambda D, last, _c=c.cnpj: {"audit": audit_status(parecer, _c, last["fy_end"]) if last else "missing",
                                                "distress": br_distress(cad, fca_hist, _c, None)}
        if c.model == "bank":
            reg = bank_reg(c.cnpj, c.name, ctx["anomes"])
            cd.reg_fn = lambda D, _r=reg: _r
        return cd, None
    if not c.cik:
        return None, "no SEC CIK"
    facts = SEC.company_facts_supplemented(c.cik)          # v1.1.1: + FS Data Sets for filings missing from company facts
    v112 = SR.COVERAGE_V112
    if v112 and facts is not None:
        facts = _v112_facts(c.cik, facts)
    books = []
    for pc in tuple(load_spec("overrides.json")["tickers"].get(c.ticker, {}).get("predecessor_ciks", [])):
        pf = SEC.company_facts_supplemented(pc)
        if pf:
            b = SR.build_book(_v112_facts(pc, pf) if v112 else pf)
            if b:
                books.append((b, _v112_presented(pc) if v112 else SEC.presented_tags(pc)))
    b = SR.build_book(facts) if facts is not None else None
    if b is not None:
        books.append((b, _v112_presented(c.cik) if v112 else SEC.presented_tags(c.cik)))
    elif books and facts:
        predecessor, presentation = books[-1]
        books[-1] = (SR.successor_quarters(predecessor, facts), presentation)
    if not books:
        if facts and facts.get("facts"):
            return None, "XBRL facts present; no complete eligible annual financial statements of the operating issuer verified"
        return None, "no XBRL financial statements in SEC company facts"
    subs = SEC.submissions(c.cik)
    forms = {f for f, _, _ in (subs or {}).get("_filings", [])[:200]}
    annual_only = ("20-F" in forms or "40-F" in forms) and "10-Q" not in forms
    try:
        sic = int((subs or {}).get("sic") or 0)
    except ValueError:
        sic = 0
    cd = EV.CompanyData(comp=c, source="SEC", books=books, q_filings=EV.sec_q_filings(subs), sic=sic)
    cd.ext_fn = lambda D, last, _s=subs, _a=annual_only: {"audit": "not_applicable",
                                                         "distress": us_distress(_s, pd.Timestamp.now()), "annual_only": _a}
    if c.model == "bank":
        ifname = load_spec("overrides.json")["tickers"].get(c.ticker, {}).get("ifdata_name")
        reg = {"pipeline": "1.1"}
        if ifname:
            # foreign holding: no Brazilian CNPJ -> name search only; the BR conglomerate is at most 'partial'
            r = bank_reg(None, ifname, ctx["anomes"])
            reg.update({k: v for k, v in r.items() if k not in ("capital", "npl")})
            if r.get("capital"):
                reg["capital_context"] = {**r["capital"], "entity_consistency": "partial"}
            if r.get("npl"):
                reg["npl_context"] = {**r["npl"], "entity_consistency": "partial"}
        reg["fdic_context"] = REG.fdic_subsidiaries_cet1((subs or {}).get("name") or c.name)
        if v112 and not ifname:
            cap = _v112_bank_capital(c.cik)
            if cap:
                reg["capital"] = cap
            if b and b["years"]:
                from .sec_reconciliation import bank_npl
                latest = b["years"][-1]
                npl = bank_npl(c.cik, latest["accn"], latest["fy_end"], b["unit"])
                if npl:
                    reg["npl"] = npl
        cd.reg_fn = lambda D, _r=reg: _r
    return cd, None


def build_snapshot(tickers: Optional[List[str]] = None, verbose: bool = True) -> dict:
    from . import evaluate as EV
    from . import spec as SP
    ladder = ("L5",)  # Snapshot/export schema key, not an attribution backtest.
    companies = dashboard_universe()
    ov = load_spec("overrides.json")
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in companies:
        c.no_cogs = c.ticker in nocogs
    p7 = (SP.get().get("v1_2") or {}).get("P7_operating_earnings", {}).get("assignments", {})
    for c in companies:
        if c.ticker in p7:
            c.model, c.na_reason = p7[c.ticker]["model"], None
            c.no_cogs = c.no_cogs or bool(p7[c.ticker].get("no_cogs"))
    if tickers:
        keep = set(tickers)
        lt = {c.lookthrough for c in companies if c.ticker in keep and c.lookthrough}
        companies = [c for c in companies if c.ticker in keep or c.ticker in lt]
    resolve_identities(companies)
    br = [c for c in companies if c.market == "BR" and c.cnpj and c.model not in ("na", "not_company")]
    cad = CVM.load_cadastro()
    ctx = {"rows": load_cvm_rows({c.cnpj for c in br}), "index": CVM.load_index_all("dfp"),
           "parecer": CVM.load_parecer_all(), "cad": cad, "fca_hist": CVM.load_fca_status_history(),
           "anomes": latest_ifdata_quarter(), "itr_index": CVM.load_index_all("itr"),
           "sector": {r["CNPJ_CIA"]: (r["SETOR_ATIV"] if isinstance(r["SETOR_ATIV"], str) else "") for _, r in cad.iterrows()}}
    ctx["q3"] = {}
    cn = {c.cnpj for c in br}
    for y in snapshot_itr_years():
        rows = CVM.load_itr_periods(y)["rows"]
        sub = rows[rows["CNPJ_CIA"].astype(str).isin(cn)]
        ctx["q3"][y] = {k: g for k, g in sub.groupby(sub["CNPJ_CIA"].astype(str), observed=True)}
    specs = {n: SP.get(n) for n in ladder}
    results: Dict[str, dict] = {}
    for c in companies:
        base = {"ticker": c.ticker, "name": c.name, "market": c.market, "industry": c.industry, "base_model": c.model,
                "cnpj": c.cnpj, "cik": c.cik, "notes": list(c.notes)}
        if c.model == "not_company":
            results[c.ticker] = {**base, "versions": {n: {"rating": "—", "na_reason": "not a company"} for n in ladder}}
            continue
        if c.model == "na":
            results[c.ticker] = {**base, "versions": {n: {"rating": "N/A", "na_reason": c.na_reason} for n in ladder}}
            continue
        if c.model == "holding_lookthrough":
            continue
        try:
            cd, why = company_data(c, ctx)
            if cd is None:
                results[c.ticker] = {**base, "versions": {n: {"rating": "N/A", "na_reason": why} for n in ladder}}
                continue
            res = EV.rate(cd, None, "rev", specs)
            vers = {}
            for n, sc in res.items():
                mi = sc.pop("_mi")
                keep = {k: sc.get(k) for k in ("rating", "rating_max", "display", "na_reason", "s_inf", "s_sup", "coverage",
                                               "confidence", "confidence_reasons", "limiters", "caps", "model", "n_years",
                                               "last_fy", "ttm_required", "ttm_available", "base_star", "cap_level",
                                               "requirement_level", "dimensions", "near_threshold", "short_history",
                                               "v12_rules", "variant")}
                if n == ladder[-1]:
                    keep.update({"indicators": sc.get("indicators"), "years": mi.get("years", []),
                                 "gate_inputs": {k: v for k, v in mi.get("gates", {}).items() if k != "capital"},
                                 "capital": mi.get("capital"), "capital_context": mi.get("capital_context"),
                                 "bounded": sorted(mi.get("bounded", [])), "integrity": mi.get("integrity", []),
                                 "informative": mi.get("informative"), "ttm": mi.get("ttm"), "flags": sorted(mi.get("flags", set())),
                                 "shareholder_cash_generation_5y": mi.get("shareholder_cash_generation_5y")})
                    if mi.get("net_capital"):
                        keep["net_capital"] = mi.get("net_capital")
                    if mi.get("t4b"):
                        keep["t4b"] = {**mi["t4b"], "alert": sc.get("funding_alert")}
                    if cd.reg_fn:
                        rg = cd.reg_fn(None) or {}
                        keep["regulatory"] = {k: v for k, v in rg.items() if k != "capital"}
                        if rg.get("capital"):
                            keep["regulatory"]["capital_used"] = rg["capital"]
                vers[n] = _clean(keep)
            results[c.ticker] = {**base, "versions": vers}
        except Exception as exc:
            import traceback
            results[c.ticker] = {**base, "versions": {n: {"rating": "N/A", "na_reason": f"pipeline error: {type(exc).__name__}: {exc}"} for n in ladder},
                                 "traceback": traceback.format_exc()[-1500:]}
        if verbose:
            v = results[c.ticker]["versions"]
            print(f"{c.ticker:11s} " + " ".join(f"{n}:{str(v[n].get('rating')):3s}" for n in ladder) +
                  f" | {v[ladder[-1]].get('display') or v[ladder[-1]].get('na_reason')}", flush=True)
    # look-through holdings (each ladder spec)
    for c in companies:
        if c.model != "holding_lookthrough":
            continue
        base = {"ticker": c.ticker, "name": c.name, "market": c.market, "industry": c.industry, "base_model": c.model,
                "lookthrough": c.lookthrough, "cnpj": c.cnpj, "notes": list(c.notes)}
        tgt = results.get(c.lookthrough, {}).get("versions", {})
        lev = None
        if c.cnpj and c.cnpj in ctx["rows"]:
            recs = cvm_records(ctx["rows"][c.cnpj], ctx["index"], "rev")
            hc = Company(c.ticker, c.name, "BR", c.industry, "insurance_holding")
            lev = MT.compute(recs, hc, mode="inf").get("indicators", {}).get("holding_leverage")
        vers = {}
        for n in ladder:
            t = tgt.get(n, {})
            if t.get("rating") in (None, "N/A", "—"):
                vers[n] = {"rating": "N/A", "na_reason": f"look-through target {c.lookthrough} not rated"}
                continue
            cap_level, note = 5, None
            if lev is None:
                cap_level, note = 3, "holding leverage unavailable (assumed above 3x)"
            elif lev > M_LOOK["holding_leverage_gate"]:
                cap_level, note = M_LOOK["holding_leverage_cap"], f"holding net debt / dividends received {lev:.1f}x > 3x"
            r = min(t["rating"], cap_level)
            rm = min(t.get("rating_max", t["rating"]), cap_level if lev is not None else 5)
            rm = max(rm, r)
            disp = f"{r}★" if rm == r else (f"{r}★ · data-limited" if rm - r == 1 else f"Indeterminate ({r}–{rm}★)")
            conf = t.get("confidence")
            vers[n] = _clean({"rating": r, "rating_max": rm, "display": disp, "s_inf": t.get("s_inf"), "s_sup": t.get("s_sup"),
                              "confidence": "Medium" if conf == "High" else conf, "coverage": t.get("coverage"),
                              "model": "holding_lookthrough", "holding_cap": cap_level, "caps": ([note] if note else []) + [f"look-through: {c.lookthrough} {t.get('display')}"],
                              "limiters": ([{"level": cap_level, "code": "LEV", "kind": "data" if lev is None else "risk", "reason": note}] if note else []),
                              "confidence_reasons": ["look-through holding (model cap Medium)"] + list(t.get("confidence_reasons") or [])})
        results[c.ticker] = {**base, "versions": vers}
    return {"ladder": list(ladder), "view": "latest (includes restatements)",
            "ifdata_quarter": ctx["anomes"], "companies": results}
