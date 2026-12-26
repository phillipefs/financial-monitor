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
    # CVM: integrity checks already decide zero vs gap; only reported zeros sandwiched by presence become gaps
    C.apply_evidence_rule(recs, ("capex", "da"), zero_is_gap=("capex", "da"), none_to_zero=False)
    return recs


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


def bank_reg(cnpj: str, name: str, anomes: int) -> dict:
    root = _cnpj_root(cnpj)
    codes = REG.conglomerates_for_root(root, anomes, name_hint=name)
    if codes.get("prudential") is None:
        for alt in (name.split()[0],):
            codes = REG.conglomerates_for_root(root, anomes, name_hint=alt)
    out = {"codes": codes}
    if codes.get("prudential"):
        out["capital"] = REG.bank_capital(codes["prudential"], anomes)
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
                reg = bank_reg(c.cnpj, c.name, anomes) if c.model == "bank" else None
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
                    reg = bank_reg("00000000000000", ifname, anomes)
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
