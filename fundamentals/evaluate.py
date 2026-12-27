"""Company evaluation at a date for one or several specs (shared by the snapshot and the backtest).

Pipeline 1.1: SEC frozen representation (sec_records), CVM TTM from the Q3 ITR, existence of the
quarterly filing from the filing index, capital entity consistency, mechanical sector models.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd

from . import canonical as C
from . import metrics as MT
from . import scoring as SC
from . import sec_records as SR
from . import spec as SP
from .universe import Company

OPTIONAL_SEC_11 = tuple(C.OPTIONAL_SEC) + ("op_lease_liab", "open_op_lease_liab")


@dataclass
class CompanyData:
    comp: Company
    source: str                                   # CVM | SEC
    cvm_recs: Dict[str, List[dict]] = field(default_factory=dict)      # track -> FY records
    cvm_ttm: Dict[str, Dict[int, dict]] = field(default_factory=dict)  # track -> {Y: TTM record}
    ttm_exist: Dict[int, pd.Timestamp] = field(default_factory=dict)   # CVM: Y -> first Q3 ITR receipt
    books: List[Tuple[dict, dict]] = field(default_factory=list)       # SEC: [(book, presented)] predecessors first
    q_filings: List[Tuple[pd.Timestamp, pd.Timestamp]] = field(default_factory=list)  # SEC: (report date, filed) of 10-Q
    ext_fn: Optional[Callable] = None
    reg_fn: Optional[Callable] = None
    cvm_sector: str = ""
    sic: int = 0


def sec_q_filings(subs: Optional[dict]) -> List[Tuple[pd.Timestamp, pd.Timestamp]]:
    out = []
    for form, filed, rd in (subs or {}).get("_report_dates", []):
        if form in ("10-Q", "10-Q/A") and rd:
            try:
                out.append((pd.Timestamp(rd), pd.Timestamp(filed)))
            except Exception:
                continue
    return out


def records_at(cd: CompanyData, D: Optional[pd.Timestamp], track: str) -> Tuple[List[dict], dict, dict]:
    """FY records available at D, TTM info {'required', 'rec'} and availability info."""
    ref = D if D is not None else pd.Timestamp.now().normalize()
    if cd.source == "CVM":
        recs, info = MT.available(cd.cvm_recs.get(track, []), D, track)
        ttm_info = {"required": False, "rec": None}
        if recs:
            last_end = max(r["fy_end"] for r in recs)
            for Y, first in sorted(cd.ttm_exist.items()):
                q_end = pd.Timestamp(f"{Y}-09-30")
                if q_end <= last_end or pd.isna(first) or first > ref or (ref - q_end).days > 183:
                    continue
                rec = cd.cvm_ttm.get(track, {}).get(Y)
                if rec is not None and track == "pit" and D is not None:
                    fv = rec.get("filed_value")
                    if fv is not None and pd.notna(fv) and fv > D:
                        rec = None                        # PIT: the version held was received after D
                if rec is not None and rec["after_fy"] != last_end:
                    rec = None
                ttm_info = {"required": True, "rec": rec, "q_end": q_end}
        return recs, ttm_info, info
    # SEC
    all_recs, ttm_rec = [], None
    for k, (book, pres) in enumerate(cd.books):
        recs, ttm, _fz = SR.resolve(book, D, track, pres)
        if k == len(cd.books) - 1:
            first = min((r["fy_end"] for r in recs), default=None)
            all_recs = [r for r in all_recs if first is None or r["fy_end"] < first] + recs
            ttm_rec = ttm
        else:
            for r in recs:
                r["flags"].add("predecessor_cik")
            all_recs += recs
    all_recs = sorted(all_recs, key=lambda r: r["fy_end"])
    taxes = {r.get("taxonomy") for r in all_recs[-10:]}
    if len(taxes) > 1:
        for r in all_recs:
            r["flags"].add("taxonomy_switch")
    asc842 = lambda r: r.get("taxonomy", "us-gaap") == "us-gaap" and r["fy_end"].year >= 2019
    C.apply_evidence_rule(all_recs, OPTIONAL_SEC_11, zero_is_gap=("capex", "da"),
                          end_gap=("sbc", "op_lease_liab", "lease_liab", "da", "capex", "lt_provisions"),
                          paired={"op_lease_liab": [("op_lease_cost", 0, asc842), ("op_lease_liab_lb", 0, asc842),
                                                    ("op_lease_liab_ub", 0, asc842)],
                                  "open_op_lease_liab": [("op_lease_cost", -1, asc842), ("open_op_lease_liab_lb", 0, asc842),
                                                         ("open_op_lease_liab_ub", 0, asc842)]})
    if SR.COVERAGE_V112:
        # v1.1.2: an opening balance is the previous year's closing balance (same date): a closing gap makes the next
        # year's opening a gap too (v1.1.1 let the latest year's opening fall to zero when no later year sandwiched it)
        for i in range(1, len(all_recs)):
            prev, cur = all_recs[i - 1], all_recs[i]
            if (cur["fy_end"] - prev["fy_end"]).days > 400:
                continue
            for f in ("op_lease_liab", "lease_liab", "lt_provisions", "st_investments"):
                if prev["v"].get(f) is None and f"gap_{f}" in prev["flags"] and cur["v"].get("open_" + f) in (None, 0.0):
                    cur["v"]["open_" + f] = None
                    cur["flags"].update({f"gap_open_{f}", f"gap_open_{f}_follows_previous_close"})
    recs, info = MT.available(all_recs, D, track)
    ttm_info = {"required": False, "rec": None}
    if recs:
        last_end = max(r["fy_end"] for r in recs)
        exists = any(rd > last_end and fd <= ref and (ref - rd).days <= 183 for rd, fd in cd.q_filings)
        if ttm_rec is not None and ttm_rec["after_fy"] != last_end:
            ttm_rec = None
        if ttm_rec is not None:
            _ttm_evidence(ttm_rec, [r for r in all_recs if r["fy_end"] == last_end][0])
        if exists or ttm_rec is not None:
            if ttm_rec is not None and track == "pit" and D is not None:
                ttm_rec, _ = (lambda x: (x[0][0] if x[0] else None, x[1]))(MT.available([ttm_rec], D, track))
            ttm_info = {"required": True, "rec": ttm_rec}
    return recs, ttm_info, info


def _ttm_evidence(ttm: dict, last: dict) -> None:
    """Optional components missing in the quarter: zero when the latest fiscal year had none,
    a gap (worst case in S_inf) when it reported them (evidence rule against the reference year)."""
    v, lv = ttm["v"], last["v"]
    for f in OPTIONAL_SEC_11:
        for key in (f,) if f.startswith("open_") else (f, "open_" + f):
            if key in ("open_da", "open_capex", "open_sbc", "open_issuance", "open_buybacks", "open_dividends_paid",
                       "open_dividends_received", "open_equity_income", "open_open_lease_liab", "open_open_st_investments",
                       "open_open_lt_provisions"):
                continue
            if v.get(key) is None:
                ref = lv.get(f if not key.startswith("open_") else f)
                last_gap = ref is None and any(fl == f"gap_{f}" or fl.startswith(f"gap_{f}_component") for fl in last["flags"])
                if ref in (None, 0.0) and not last_gap:
                    v[key] = 0.0
                else:
                    ttm["flags"].add(f"ttm_gap_{key}")     # v1.1.1: a gap in the latest FY is not 'had none'
                    v[key] = None


def rate(cd: CompanyData, D: Optional[pd.Timestamp], track: str, specs: Dict[str, dict],
         recs_ttm: Optional[Tuple] = None) -> Dict[str, dict]:
    """Score the company at D for every spec (name -> spec). Returns name -> result dict."""
    recs, ttm_info, info = recs_ttm or records_at(cd, D, track)
    ext = cd.ext_fn(D, recs[-1] if recs else None) if cd.ext_fn else {}
    reg = cd.reg_fn(D) if cd.reg_fn else None
    out = {}
    for name, spec in specs.items():
        with SP.using(spec):
            comp = Company(cd.comp.ticker, cd.comp.name, cd.comp.market, cd.comp.industry,
                           SP.sector_model(cd.comp.model, recs, spec, cd.cvm_sector, cd.sic),
                           variant=cd.comp.variant, cyclical=cd.comp.cyclical)
            comp.no_cogs = cd.comp.no_cogs
            r_recs, r_ttm, r_reg, rules = recs, ttm_info, reg, None
            if SP.feature(spec, "v12"):
                from . import v12 as V12
                r_recs, r_ttm, r_reg, comp, rules = V12.prepare(cd, recs, ttm_info, reg, comp, spec)
            mi = MT.compute(r_recs, comp, asof=None, track=track, mode="inf", ttm=r_ttm, reg=r_reg)
            ms = MT.compute(r_recs, comp, asof=None, track=track, mode="sup", ttm=r_ttm, reg=r_reg)
            sc = SC.score(comp, mi, ms, ext)
            sc["model"] = comp.model
            if rules is not None:
                sc["v12_rules"] = rules
                sc["variant"] = comp.variant
            sc["_mi"] = mi
            sc["pit_gaps"] = info.get("pit_gaps", 0)
            sc["ttm_required"] = bool(r_ttm.get("required"))
            sc["ttm_available"] = r_ttm.get("rec") is not None
        out[name] = sc
    return out
