"""Snapshot build for the dashboard universe (latest data, operational view)."""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import canonical as C
from . import metrics as MT
from . import scoring as SC
from . import sources_cvm as CVM
from . import sources_reg as REG
from . import sources_sec as SEC
from .config import OUT_DIR, WORK_DIR, load_spec, spec_hashes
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


def sec_records(cik: int, track: str, predecessors: Tuple[int, ...] = ()) -> Tuple[List[dict], dict]:
    facts = SEC.company_facts(cik)
    if facts is None:
        return [], {}
    recs = C.sec_company_records(facts, track)
    for pc in predecessors:  # re-registered issuers: older fiscal years from the predecessor CIK
        pf = SEC.company_facts(pc)
        if pf:
            old = C.sec_company_records(pf, track)
            first = min((r["fy_end"] for r in recs), default=None)
            for r in old:
                r["flags"].add(f"predecessor_cik_{pc}")
            recs = sorted([r for r in old if first is None or r["fy_end"] < first] + recs, key=lambda r: r["fy_end"])
    taxes = {r.get("taxonomy") for r in recs[-10:]}
    if len(taxes) > 1:
        for r in recs:
            r["flags"].add("taxonomy_switch")
    C.apply_evidence_rule(recs, C.OPTIONAL_SEC, zero_is_gap=("capex", "da"))
    return recs, facts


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


def _am_ts(am: int) -> pd.Timestamp:
    return pd.Timestamp(year=am // 100, month=am % 100, day=1) + pd.offsets.MonthEnd(0)


def bank_reg(cnpj: Optional[str], name: str, anomes: int, ref: Optional[pd.Timestamp] = None) -> dict:
    """Regulatory indicators of a bank (BCB IF.data) with entity consistency (v1.1 adjustment 2, extended in
    v1.1.1 to every regulatory indicator, not only capital).

    ``cnpj`` None = entity without a Brazilian CNPJ (foreign holding): name search only, always 'partial'.
    Capital and the E-H non-performing share enter the score only when the measured conglomerate is led by
    (or includes) the rated entity; otherwise they are context. The E-H share (Res. 2.682, IF.data report 8)
    ended in 2024-12 with Res. CMN 4.966: an observation older than NPL_MAX_AGE_MONTHS before ``ref`` is not
    scored (gap); the Res. 4.966 measures (report 16) are shown as context only."""
    root = _cnpj_root(cnpj) if cnpj else None
    ref = pd.Timestamp(ref) if ref is not None else pd.Timestamp.now().normalize()
    codes = REG.conglomerates_for_root(root, anomes, name_hint=name)
    out = {"codes": codes, "pipeline": "1.1.1"}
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
        if V12 and anomes >= 202503:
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


def bank_reg_v10(cnpj: str, name: str, anomes: int) -> dict:
    """v1.0/v1.1 behaviour, kept unchanged for the archived v1.0 code paths (documented defects: placeholder
    root '00000000' = Banco do Brasil; first-word name fallback; NPL without entity or age check)."""
    root = _cnpj_root(cnpj)
    codes = REG.conglomerates_for_root_v10(root, anomes, name_hint=name)
    if codes.get("prudential") is None:
        for alt in (name.split()[0],):
            codes = REG.conglomerates_for_root_v10(root, anomes, name_hint=alt)
    out = {"codes": codes, "pipeline": "1.1"}
    if codes.get("prudential"):
        cap = REG.bank_capital(codes["prudential"], anomes)
        # v1.1 entity consistency: the measured conglomerate must be led by, or include, the rated entity
        consistent = codes.get("match") in ("leader", "member")
        if cap is not None:
            cap["entity_consistency"] = "consistent" if consistent else "partial"
            cap["rated_root"], cap["conglomerate_leader_root"], cap["match"] = root, codes.get("leader_root"), codes.get("match")
        if consistent:
            out["capital"] = cap
        else:
            out["capital_context"] = cap
    if codes.get("financial"):
        out["npl"] = REG.bank_npl(codes["financial"], anomes)
    elif codes.get("prudential"):
        out["npl"] = REG.bank_npl(codes["prudential"], anomes)
    return out


def rate_company(c: Company, recs: List[dict], external: dict, reg: Optional[dict] = None,
                 asof: Optional[pd.Timestamp] = None, track: str = "rev") -> dict:
    m_inf = MT.compute(recs, c, asof=asof, track=track, mode="inf", reg=reg)
    m_sup = MT.compute(recs, c, asof=asof, track=track, mode="sup", reg=reg)
    res = SC.score(c, m_inf, m_sup, external)
    res["years"] = m_inf.get("years", [])
    res["flags"] = sorted(m_inf.get("flags", set()))
    res["gate_inputs"] = {k: (v if not isinstance(v, float) or math.isfinite(v) else str(v)) for k, v in m_inf.get("gates", {}).items()
                          if k != "capital"}
    res["capital"] = m_inf.get("capital")
    res["pit_gaps"] = m_inf.get("avail", {}).get("pit_gaps", 0)
    return res


def build_snapshot(tickers: Optional[List[str]] = None, verbose: bool = True, write: bool = True) -> dict:
    companies = dashboard_universe()
    ov = load_spec("overrides.json")
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in companies:
        c.no_cogs = c.ticker in nocogs
    if tickers:
        keep = set(tickers)
        lt = {c.lookthrough for c in companies if c.ticker in keep and c.lookthrough}
        companies = [c for c in companies if c.ticker in keep or c.ticker in lt]
    resolve_identities(companies)
    br = [c for c in companies if c.market == "BR" and c.cnpj and c.model not in ("na", "not_company")]
    rows = load_cvm_rows({c.cnpj for c in br})
    index = CVM.load_index_all("dfp")
    parecer = CVM.load_parecer_all()
    cad = CVM.load_cadastro()
    fca_hist = CVM.load_fca_status_history()
    anomes = latest_ifdata_quarter()
    results: Dict[str, dict] = {}
    for c in companies:
        base = {"ticker": c.ticker, "name": c.name, "market": c.market, "industry": c.industry, "model": c.model,
                "variant": c.variant, "cyclical": c.cyclical, "no_cogs": c.no_cogs, "cnpj": c.cnpj, "cik": c.cik,
                "share_class_group": c.share_class_group, "notes": list(c.notes)}
        if c.model == "not_company":
            results[c.ticker] = {**base, "rating": "—", "na_reason": "not a company"}
            continue
        if c.model == "na":
            results[c.ticker] = {**base, "rating": "N/A", "na_reason": c.na_reason}
            continue
        if c.model == "holding_lookthrough":
            continue
        try:
            if c.market == "BR":
                if not c.cnpj or c.cnpj not in rows:
                    results[c.ticker] = {**base, "rating": "N/A", "na_reason": "no CVM filings found"}
                    continue
                recs = cvm_records(rows[c.cnpj], index, "rev")
                if not recs:
                    results[c.ticker] = {**base, "rating": "N/A", "na_reason": "no usable CVM statements"}
                    continue
                ext = {"audit": audit_status(parecer, c.cnpj, recs[-1]["fy_end"]),
                       "distress": br_distress(cad, fca_hist, c.cnpj, None)}
                reg = bank_reg_v10(c.cnpj, c.name, anomes) if c.model == "bank" else None
                if c.model == "bank" and recs[-1]["template"] != "bank":
                    base["notes"].append("bank model on a non-bank CVM template")
            else:
                if not c.cik:
                    results[c.ticker] = {**base, "rating": "N/A", "na_reason": "no SEC CIK"}
                    continue
                preds = tuple(load_spec("overrides.json")["tickers"].get(c.ticker, {}).get("predecessor_ciks", []))
                recs, facts = sec_records(c.cik, "rev", preds)
                if not recs:
                    results[c.ticker] = {**base, "rating": "N/A", "na_reason": "no XBRL financial statements in SEC company facts"}
                    continue
                subs = SEC.submissions(c.cik)
                forms = {f for f, _, _ in (subs or {}).get("_filings", [])[:200]}
                annual_only = ("20-F" in forms or "40-F" in forms) and "10-Q" not in forms
                ext = {"audit": "not_applicable", "distress": us_distress(subs, pd.Timestamp.now()), "annual_only": annual_only}
                reg = None
                ifname = load_spec("overrides.json")["tickers"].get(c.ticker, {}).get("ifdata_name")
                if c.model == "bank" and ifname:
                    reg = bank_reg_v10("00000000000000", ifname, anomes)
            res = rate_company(c, recs, ext, reg)
            res.update(base)
            res["audit"] = ext.get("audit")
            res["distress"] = ext.get("distress")
            if reg:
                res["regulatory"] = {"ifdata_quarter": anomes, **{k: v for k, v in reg.items() if k != "capital"}}
            results[c.ticker] = res
        except Exception as exc:  # keep going; report the failure
            results[c.ticker] = {**base, "rating": "N/A", "na_reason": f"pipeline error: {type(exc).__name__}: {exc}"}
        if verbose:
            r = results[c.ticker]
            print(f"{c.ticker:12s} {str(r.get('rating')):4s} S_inf={r.get('s_inf')} S_sup={r.get('s_sup')} cov={r.get('coverage')} {r.get('na_reason') or ''}", flush=True)
    for c in companies:
        if c.model != "holding_lookthrough":
            continue
        base = {"ticker": c.ticker, "name": c.name, "market": c.market, "industry": c.industry, "model": c.model,
                "lookthrough": c.lookthrough, "cnpj": c.cnpj, "notes": list(c.notes)}
        tgt = results.get(c.lookthrough)
        if not tgt or tgt.get("rating") in ("N/A", "—"):
            results[c.ticker] = {**base, "rating": "N/A", "na_reason": f"look-through target {c.lookthrough} not rated"}
            continue
        lev, lev_note = None, None
        if c.cnpj and c.cnpj in rows:
            recs = cvm_records(rows[c.cnpj], index, "rev")
            hc = Company(c.ticker, c.name, "BR", c.industry, "insurance_holding")
            mh = MT.compute(recs, hc, mode="inf")
            lev = mh.get("indicators", {}).get("holding_leverage")
        cap_level = 5
        if lev is None:
            cap_level, lev_note = 3, "holding leverage unavailable (assumed above 3x)"
        elif lev > M_LOOK["holding_leverage_gate"]:
            cap_level, lev_note = M_LOOK["holding_leverage_cap"], f"holding net debt / dividends received {lev:.1f}x > 3x"
        stars = min(tgt["rating"], cap_level)
        conf = tgt.get("confidence")
        if conf == "High":
            conf = "Medium"
        results[c.ticker] = {**base, "rating": stars, "s_inf": tgt.get("s_inf"), "s_sup": tgt.get("s_sup"),
                             "confidence": conf, "holding_leverage": lev if lev is None or math.isfinite(lev) else "inf",
                             "caps": ([lev_note] if lev_note else []) + [f"look-through: {c.lookthrough} rated {tgt['rating']}★"],
                             "coverage": tgt.get("coverage")}
    payload = {"built_at": datetime.now().isoformat(timespec="seconds"), "methodology": spec_hashes(),
               "view": "latest (includes restatements)", "ifdata_quarter": anomes, "companies": results}
    if write:
        (OUT_DIR / "snapshot.json").write_text(json.dumps(payload, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    return payload


M_LOOK = load_spec("methodology_v1.json")["models"]["holding_lookthrough"]
V12 = False        # v1.2 methodology runner (run12) only: P7 model declarations and the Res. 4.966 data of P2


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
    return out


def _v112_missing_annual(cik: int, out: dict, spac: set) -> List[str]:
    """Annual filings (10-K/20-F/40-F) listed in the filing index whose facts are absent from SEC company facts
    (observed for some 20-F filers, e.g. a newer taxonomy): every non-dimensional standard-taxonomy fact of the
    filing's own XBRL instance is added in the company-facts format (same accession, form and filing date),
    comparatives included. Only filings newer than the latest annual filing present in company facts."""
    from . import sources_xbrl as X
    present, last_end = set(), ""
    for tags in out["facts"].values():
        for node in tags.values():
            for vals in node.get("units", {}).values():
                for x in vals:
                    if x.get("accn"):
                        present.add(x["accn"])
                    if x.get("form") in C.ANNUAL_FORMS and x.get("end", "") > last_end:
                        last_end = x["end"]
    sm = SEC.submissions(cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    col = lambda k: rec.get(k, [""] * n)
    done = []
    for accn, form, fdate, rd in zip(col("accessionNumber"), col("form"), col("filingDate"), col("reportDate")):
        if form not in ("10-K", "20-F", "40-F") or accn in present or accn in spac or not rd or rd <= last_end:
            continue
        try:
            fs = X.facts(int(cik), accn)
        except Exception:
            continue
        added = 0
        for f in fs:
            if f["dims"] or f["prefix"] not in ("us-gaap", "ifrs-full", "dei"):
                continue
            end = f["end"] or f["instant"]
            if not end:
                continue
            x = {"end": end, "val": f["value"], "accn": accn, "form": form, "filed": fdate, "fp": "FY",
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
        q3 = {y: ctx["q3"][y].get(c.cnpj) for y in ctx["q3"] if ctx["q3"][y].get(c.cnpj) is not None}
        cd = EV.CompanyData(comp=c, source="CVM", cvm_recs={"rev": rev},
                            cvm_ttm={"rev": C.cvm_ttm_records(q3, ctx["itr_index"], rev, c.cnpj)},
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
            b = SR.build_book(pf)
            if b:
                books.append((b, SEC.presented_tags(pc)))
    b = SR.build_book(facts) if facts is not None else None
    if b is not None:
        books.append((b, _v112_presented(c.cik) if v112 else SEC.presented_tags(c.cik)))
    if not books:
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
        cd.reg_fn = lambda D, _r=reg: _r
    return cd, None


def build_snapshot_v11(tickers: Optional[List[str]] = None, ladder=("L1", "L2", "L3", "L4", "L5"),
                       write: bool = True, verbose: bool = True) -> dict:
    from . import evaluate as EV
    from . import spec as SP
    companies = dashboard_universe()
    ov = load_spec("overrides.json")
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in companies:
        c.no_cogs = c.ticker in nocogs
    if V12:
        # v1.2 P7: declared operating-earnings assignment (model + GP/A inapplicability) for the two former N/A models
        p7 = (SP.get("L5").get("v1_2") or {}).get("P7_operating_earnings", {}).get("assignments", {})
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
    for y in CVM.itr_years():
        rows = CVM.load_itr_q3(y)["rows"]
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
                              "model": "holding_lookthrough", "caps": ([note] if note else []) + [f"look-through: {c.lookthrough} {t.get('display')}"],
                              "limiters": ([{"level": cap_level, "code": "LEV", "kind": "data" if lev is None else "risk", "reason": note}] if note else []),
                              "confidence_reasons": ["look-through holding (model cap Medium)"] + list(t.get("confidence_reasons") or [])})
        results[c.ticker] = {**base, "versions": vers}
    from .config import load_spec as _ls
    import hashlib as _h
    payload = {"built_at": datetime.now().isoformat(timespec="seconds"), "pipeline": "1.1", "ladder": list(ladder),
               "spec_hashes": {"v1.0": _h.sha256(json.dumps(_ls("methodology_v1.json"), sort_keys=True).encode()).hexdigest()[:16],
                               "v1.1": _h.sha256(json.dumps(_ls("methodology_v1_1.json"), sort_keys=True).encode()).hexdigest()[:16]},
               "view": "latest (includes restatements)", "ifdata_quarter": ctx["anomes"], "companies": results}
    if write:
        (OUT_DIR / "snapshot_v11.json").write_text(json.dumps(payload, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    return payload


def add_interest_estimates(payload: dict) -> dict:
    """Informative statistical estimate (v1.1 plan 2.3; never used by a rating): interest ~ average gross debt x
    (policy rate + spread), spread quantiles from observed company-years with fiscal year <= 2018 (calibration side
    of the cut). Shown only where coverage has no observed interest."""
    import numpy as np
    pr = json.loads((PKG_DIR_ / "policy_rates.json").read_text(encoding="utf-8"))["series"]

    def rate_at(cur, fy):
        ser = pr.get(cur, {}).get("data", {})
        end = pd.Timestamp(fy)
        ks = [(end - pd.DateOffset(months=i)).strftime("%Y-%m") for i in range(12)]
        xs = [ser[k] for k in ks if k in ser]
        return sum(xs) / len(xs) if len(xs) >= 10 else None

    spreads = {"BRL": [], "USD": []}
    for r in payload["companies"].values():
        l5 = r.get("versions", {}).get("L5", {})
        ys = l5.get("years") or []
        cur = "BRL" if r.get("market") == "BR" else "USD"
        prev = None
        for y in ys:
            gd = (y.get("nd") or 0) + (y.get("cash") or 0) + (y.get("sti") or 0) if y.get("nd") is not None else None
            if prev is not None and gd and prev > 0 and y.get("interest") and y.get("interest_kind") == "observed" and y["fy"][:4] <= "2018":
                pol = rate_at(cur, y["fy"])
                avg = (gd + prev) / 2
                if pol is not None and avg > 0:
                    s = y["interest"] / avg - pol
                    if -0.2 < s < 0.5:
                        spreads[cur].append(s)
            prev = gd
    q = {c: (np.percentile(v, [10, 50, 90]).tolist() if len(v) >= 30 else None) for c, v in spreads.items()}
    for r in payload["companies"].values():
        l5 = r.get("versions", {}).get("L5", {})
        ind = (l5.get("indicators") or {}).get("coverage")
        ys = l5.get("years") or []
        if not ys or ind is None or ind.get("points_inf") is not None:
            continue
        cur = "BRL" if r.get("market") == "BR" else "USD"
        if q.get(cur) is None:
            continue
        last, before = ys[-1], (ys[-2] if len(ys) > 1 else None)
        gd = lambda y: (y.get("nd") or 0) + (y.get("cash") or 0) + (y.get("sti") or 0) if y and y.get("nd") is not None else None
        a, b = gd(last), gd(before)
        pol = rate_at(cur, last["fy"])
        if a is None or pol is None or not last.get("ebit"):
            continue
        avg = (a + (b if b is not None else a)) / 2
        est = [avg * max(pol + s, 0.0) for s in q[cur]]
        l5["estimates"] = {"interest": {"label": "statistical estimate (not used by the rating)", "p10_p50_p90": est,
                                        "method": f"average gross debt x (policy rate {pol:.2%} + spread quantiles {[round(x, 4) for x in q[cur]]})",
                                        "coverage_p50": (last["ebit"] / est[1]) if est[1] else None,
                                        "coverage_range": [(last["ebit"] / est[2]) if est[2] else None, (last["ebit"] / est[0]) if est[0] else None]}}
    payload["interest_estimate_spreads"] = {"quantiles": q, "n": {c: len(v) for c, v in spreads.items()}}
    return payload


from .config import PKG_DIR as PKG_DIR_
