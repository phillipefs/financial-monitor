"""Indicators from canonical fiscal-year records (methodology sections 4-5).

``compute(records, company, asof, track, mode)``:
* asof (Timestamp or None): only filings available at that date (point-in-time).
* track 'pit' | 'rev': which record set is passed (as first reported / restated).
* mode 'inf' | 'sup': optional-component gaps resolved at the worst / best case,
  so S_inf never increases when information is removed. Required-field gaps
  make the dependent indicator None (scored 0 in S_inf, 100 in S_sup).
"""
from __future__ import annotations

import math
from datetime import timedelta
from functools import lru_cache
from statistics import median
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .config import load_spec
from .spec import get as methodology

M = methodology()
G = M["general"]
LAMBDA = G["lambda_operating_assets"]


# ------------------------------------------------------------------ CPI / PPP
@lru_cache(maxsize=1)
def _cpi() -> dict:
    return load_spec("cpi_monthly.json")["series"]


def _cpi_level(currency: str, fy_end: pd.Timestamp) -> Tuple[Optional[float], bool]:
    """Average index over the 12 months ending at fy_end (monthly) or the
    month-weighted annual average (annual series). Returns (level, extrapolated)."""
    s = _cpi().get(currency)
    if s is None or pd.isna(fy_end):
        return None, False
    data = s["data"]
    if s["freq"] == "M":
        months = [(fy_end - pd.DateOffset(months=k)).strftime("%Y-%m") for k in range(12)]
        vals = [data.get(m) for m in months]
        if all(v is not None for v in vals):
            return float(np.mean(vals)), False
        # Official series can have holes (BLS did not publish CPI for Oct/2025):
        # average the available months when at least 10 of 12 exist (flagged).
        avail_vals = [v for v in vals if v is not None]
        if len(avail_vals) >= 10 and months[0] <= max(data):
            return float(np.mean(avail_vals)), True
        keys = sorted(data)
        last = keys[-1]
        if months[0] > last:
            # extrapolate with the latest 12-month inflation (flagged)
            lv = data[last]
            prev = data.get((pd.Timestamp(last + "-01") - pd.DateOffset(months=12)).strftime("%Y-%m"))
            if prev:
                infl_m = (lv / prev) ** (1 / 12)
                ext = []
                for m in months:
                    if m in data:
                        ext.append(data[m])
                    else:
                        k = (pd.Timestamp(m + "-01").to_period("M") - pd.Timestamp(last + "-01").to_period("M")).n
                        ext.append(lv * infl_m ** k)
                return float(np.mean(ext)), True
        return None, False
    y, m = fy_end.year, fy_end.month
    a, b = data.get(str(y)), data.get(str(y - 1))
    extrap = False
    if a is None and b is not None:
        bb = data.get(str(y - 2))
        if bb:
            a, extrap = b * (b / bb), True
    if a is None or (m < 12 and b is None):
        return None, False
    w = m / 12.0
    return (w * a + (1 - w) * (b if b is not None else a)), extrap


def inflation(currency: str, fy_end: pd.Timestamp) -> Tuple[Optional[float], bool]:
    a, e1 = _cpi_level(currency, fy_end)
    b, e2 = _cpi_level(currency, fy_end - pd.DateOffset(years=1))
    if a is None or b is None or b <= 0:
        return None, False
    return a / b - 1.0, (e1 or e2)


def ppp_to_usd(x: Optional[float], currency: str, fy_end: pd.Timestamp) -> Tuple[Optional[float], bool]:
    if x is None:
        return None, False
    if currency == "USD":
        return x, False
    pl, e1 = inflation(currency, fy_end)
    pu, e2 = inflation("USD", fy_end)
    if pl is None or pu is None:
        return None, False
    return (1 + x) * (1 + pu) / (1 + pl) - 1, (e1 or e2)


# ------------------------------------------------------------------ helpers
def _num(x) -> Optional[float]:
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def _avg(a: Optional[float], b: Optional[float], b_present: bool) -> Optional[float]:
    if a is None:
        return None
    if not b_present:
        return a           # no prior period at all: closing only (structural)
    if b is None:
        return None        # prior period exists but the value is missing: gap
    return (a + b) / 2.0


def jeffreys(k: int, n: int) -> float:
    return (k + 0.5) / (n + 1.0)


def d2_factor(n: int) -> float:
    d2 = G["d2"]
    n = max(3, min(10, n))
    return d2["10"] / d2[str(n)]


def max_drawdown(series: List[float]) -> float:
    peak, dd = -math.inf, 0.0
    for x in series:
        peak = max(peak, x)
        if peak > 0:
            dd = max(dd, 1 - x / peak)
    return dd


def ols_growth(years: List[float], vals: List[float]) -> Optional[float]:
    if len(vals) < 3 or any(v is None or v <= 0 for v in vals):
        return None
    x = np.array(years, dtype=float)
    y = np.log(np.array(vals, dtype=float))
    b = np.polyfit(x, y, 1)[0]
    return float(math.exp(b) - 1)


def blend(series: List[float], ttm: Optional[float], cyclical: bool, interval_mode: Optional[str] = None) -> Tuple[Optional[float], dict]:
    """Section 5.2 level blend with asymmetric (gains-only) outlier exclusion of T.

    v1.1.1: ``interval_mode`` ('inf'/'sup') when the series holds interval bounds: the outlier test depends on the
    series' median and MAD, so the bound is taken over both outlier states (min in S_inf, max in S_sup)."""
    if interval_mode is not None:
        a, ia = blend(series, ttm, cyclical)
        if a is None:
            return a, ia
        b_, ib = _blend_forced(series, ttm, cyclical, not ia["t_outlier"])
        pick_b = (b_ < a) if interval_mode == "inf" else (b_ > a)
        return (b_, {**ib, "interval_outlier_state_bound": True}) if pick_b else (a, ia)
    vals = [v for v in series if v is not None]
    if not vals:
        return None, {}
    n = len(vals)
    m10 = median(vals)
    m3 = median(vals[-3:])
    t = vals[-1] if ttm is None else ttm
    mad = median([abs(v - m10) for v in vals]) * G["outlier_mad_scale"]
    mad = max(mad, G["outlier_mad_floor"])
    t_outlier = t > m10 + G["outlier_mad_k"] * mad
    b = G["blend"]
    if n >= 6:
        w = b["cyclical_long"] if cyclical else b["long"]
        if t_outlier:
            lvl = w["m10"] * m10 + (w["m3"] + w["t"]) * m3
        else:
            lvl = w["m10"] * m10 + w["m3"] * m3 + w["t"] * t
    else:
        w = b["cyclical_short"] if cyclical else b["short"]
        lvl = (w["m10"] + w["t"]) * m10 if t_outlier else w["m10"] * m10 + w["t"] * t
    return lvl, {"m10": m10, "m3": m3, "t": t, "t_outlier": t_outlier, "n": n}


def _blend_forced(series, ttm, cyclical, t_outlier: bool):
    vals = [v for v in series if v is not None]
    n = len(vals)
    m10, m3 = median(vals), median(vals[-3:])
    t = vals[-1] if ttm is None else ttm
    b = G["blend"]
    if n >= 6:
        w = b["cyclical_long"] if cyclical else b["long"]
        lvl = w["m10"] * m10 + (w["m3"] + w["t"]) * m3 if t_outlier else w["m10"] * m10 + w["m3"] * m3 + w["t"] * t
    else:
        w = b["cyclical_short"] if cyclical else b["short"]
        lvl = (w["m10"] + w["t"]) * m10 if t_outlier else w["m10"] * m10 + w["t"] * t
    return lvl, {"m10": m10, "m3": m3, "t": t, "t_outlier": t_outlier, "n": n}


def _blend_bounded_t(series, t, cyclical, mode, historical_interval, t_bounds):
    if historical_interval or not t_bounds or t_bounds[0] == t_bounds[1]:
        return blend(series, t, cyclical, interval_mode=mode if historical_interval else None)
    # The gains-only outlier rule is discontinuous. Even with exact historical
    # observations, an uncertain recent return can straddle its cutoff.
    lo, hi = t_bounds
    left, right = blend(series, lo, cyclical), blend(series, hi, cyclical)
    candidates = [left, right]
    if not left[1]["t_outlier"] and right[1]["t_outlier"]:
        m = median(series)
        mad = max(G["outlier_mad_floor"], G["outlier_mad_scale"] * median([abs(v-m) for v in series]))
        candidates.append(_blend_forced(series, m + G["outlier_mad_k"] * mad, cyclical, False))
    return (min if mode == "inf" else max)(candidates, key=lambda item: item[0])


# ------------------------------------------------------------------ availability
def available(records: List[dict], asof: Optional[pd.Timestamp], track: str) -> Tuple[List[dict], dict]:
    """Records known at ``asof``. PIT/CVM: the version whose values we hold must
    have been received by asof; if only an earlier version existed, the year is a
    'PIT gap' (original values unavailable). SEC: record filed by asof; field-level
    values filed later are blanked."""
    info = {"pit_gaps": 0, "pit_gap_years": []}
    if asof is None:
        return [r for r in records], info
    out = []
    for r in records:
        filed = r.get("filed")
        if filed is None or pd.isna(filed) or filed > asof:
            continue
        if track == "pit" and r["source"] == "CVM":
            fv = r.get("filed_value")
            if fv is not None and not pd.isna(fv) and fv > asof:
                info["pit_gaps"] += 1
                info["pit_gap_years"].append(r["fy_end"].year)
                continue
        if track == "pit" and r["source"] == "SEC" and r.get("vf"):
            stamp = asof.strftime("%Y-%m-%d")
            if any(f and f > stamp for f in r["vf"].values()):
                r = dict(r)
                r["v"] = dict(r["v"])
                for k, f in r["vf"].items():
                    if f and f > stamp:
                        r["v"][k] = None
        out.append(r)
    return out, info


# ------------------------------------------------------------------ per-year
REQ_GENERAL = ("ebit", "pretax", "tax", "ni", "total_assets", "equity_total", "cash", "cfo", "current_liabilities", "revenue")


def _debt(v: dict, pf: str = "") -> Optional[float]:
    if (pf + "debt_total") in v:
        return _num(v.get(pf + "debt_total"))
    st, lt = _num(v.get(pf + "st_debt")), _num(v.get(pf + "lt_debt"))
    if st is None or lt is None:
        return None
    return st + lt


def _tax_expense(r: dict) -> Optional[float]:
    t = _num(r["v"].get("tax"))
    if t is None:
        return None
    return -t if r["source"] == "CVM" else t


def _optional(v, key, mode, worst, best):
    val = _num(v.get(key))
    if val is not None:
        return val, False
    return (worst if mode == "inf" else best), True


def year_values(r: dict, prev: Optional[dict], mode: str) -> dict:
    """Balance-sheet based quantities for one FY (local currency)."""
    v = r["v"]
    out = {"fy_end": r["fy_end"], "currency": r["currency"], "gaps": []}
    v = r["v"]
    ta, eq, cash = _num(v.get("total_assets")), _num(v.get("equity_total")), _num(v.get("cash"))
    cl, ca = _num(v.get("current_liabilities")), _num(v.get("current_assets"))
    debt = _debt(v)

    def debt_bound(pf=""):
        # SEC debt is assembled from heterogeneous tags; when missing, resolve it by interval:
        # worst case = every liability not otherwise classified (total liabilities - current
        # non-debt liabilities is unknown, so use TA - equity - current liabilities, floor 0).
        t, e, c = _num(v.get(pf + "total_assets")), _num(v.get(pf + "equity_total")), _num(v.get(pf + "current_liabilities"))
        if t is None or e is None:
            return None
        if mode != "inf":
            return 0.0
        # v1.1.1: leases and long-term provisions that are known are part of total liabilities too, so the joint worst
        # case never exceeds total liabilities (v1.1 added them on top of a debt bound that already covered them)
        known = (_num(v.get(pf + "lease_liab")) or 0.0) + (_num(v.get(pf + "lt_provisions")) or 0.0) if feat("provable_bounds") else 0.0
        return max(0.0, t - e - known)   # total liabilities: strict upper bound

    if debt is None and r["source"] == "SEC" and "debt_total" in v:
        debt = debt_bound("")
        out_gap_debt = True
    else:
        out_gap_debt = False

    def bound_other(lease_known, prov_known, include_current: bool):
        # strict upper bound for unidentified debt-like liabilities: all liabilities (TA - equity) not already
        # classified. Long-term provisions cannot sit in current liabilities (excluded when known); lease
        # liabilities have a current portion, so their bound keeps current liabilities (v1.1 correction).
        if ta is None or eq is None:
            return 0.0 if mode == "sup" else float(abs(ta or 0.0))
        return max(0.0, ta - eq - (0.0 if include_current else (cl or 0.0)) - (debt or 0.0) - (lease_known or 0.0) - (prov_known or 0.0))

    lease = _num(v.get("lease_liab"))
    prov = _num(v.get("lt_provisions"))
    if lease is None or prov is None:
        both = lease is None and prov is None
        if lease is None:
            lease = bound_other(None, prov, include_current=True) if mode == "inf" else 0.0
            # v1.1.1: provable bounds of the lease liability when the filing reports them (H2 operating leases)
            l_ub, l_lb = _num(v.get("lease_liab_ub")), _num(v.get("lease_liab_lb"))
            if mode == "inf" and l_ub is not None:
                lease = min(lease, l_ub)
            if mode == "sup" and l_lb is not None:
                lease = l_lb
            out["gaps"].append("lease_liab")
        if prov is None:
            # with both missing, the joint worst case is already covered by the lease bound when that bound is the whole
            # residual (then the provision residual below is 0 by construction). v1.1.1: the lease can now be capped by a
            # provable bound, so the provisions always take the residual left after the lease actually used
            if feat("provable_bounds"):
                prov = bound_other(lease, None, include_current=False) if mode == "inf" else 0.0
            else:
                prov = (0.0 if both else bound_other(lease, None, include_current=False)) if mode == "inf" else 0.0
            out["gaps"].append("lt_provisions")
    sti, g = _optional(v, "st_investments", mode, 0.0, max(0.0, (ca or 0.0) - (cash or 0.0)))
    if not g and ta is not None and cash is not None and cash + sti > ta:
        # company tags overlap (e.g. securities also counted in cash equivalents): inconsistent -> gap
        sti, g = (0.0 if mode == "inf" else max(0.0, ta - cash)), True
    if g:
        out["gaps"].append("st_investments")

    if out_gap_debt:
        out["gaps"].append("debt_total")

    def ic_ao(pf):
        e, t, c = _num(v.get(pf + "equity_total")), _num(v.get(pf + "total_assets")), _num(v.get(pf + "cash"))
        d = debt if not pf else _debt(v, pf)
        if d is None and pf and r["source"] == "SEC" and (pf + "debt_total") in v:
            d = debt_bound(pf)
            if d is not None and pf + "debt_total" not in out["gaps"]:
                out["gaps"].append(pf + "debt_total")
        if pf:
            ls = _num(v.get(pf + "lease_liab"))
            pr = _num(v.get(pf + "lt_provisions"))
            s = _num(v.get(pf + "st_investments"))
            for nm, val in (("lease_liab", ls), ("lt_provisions", pr), ("st_investments", s)):
                if val is None and pf + nm not in out["gaps"]:
                    out["gaps"].append(pf + nm)     # v1.1.1: opening intervals recorded (relative indicators)
            if ls is None:
                l_ub, l_lb = _num(v.get(pf + "lease_liab_ub")), _num(v.get(pf + "lease_liab_lb"))
                if mode == "inf":
                    # The closing lease is not an upper bound on an earlier liability.
                    if l_ub is None and None in (t, e, d):
                        return None, None, None
                    ls = l_ub if l_ub is not None else max(0.0, t - e - d - (pr or 0.0))
                else:
                    ls = l_lb if l_lb is not None else 0.0
            if pr is None:
                if mode == "inf" and None in (t, e, d):
                    return None, None, None
                pr = max(0.0, t - e - d - ls) if mode == "inf" else 0.0
                opening_cl = _num(v.get(pf + "current_liabilities"))
                if mode == "inf" and opening_cl is not None:
                    pr = min(pr, max(0.0, t - e - opening_cl))
            if s is None:
                opening_ca = _num(v.get(pf + "current_assets"))
                if mode == "sup" and (c is None or (opening_ca is None and t is None)):
                    return None, None, None
                s = 0.0 if mode == "inf" else max(0.0, (opening_ca if opening_ca is not None else t) - c)
        else:
            ls, pr, s = lease, prov, sti
        if None in (e, t, c, d):
            return None, None, None
        return e + d + ls + pr - c - s, t - c - s, d + ls + pr - c - s

    ic, ao, nd = ic_ao("")
    # The prior balance sheet exists iff the prior-year total assets exist. Equity and cash
    # at the prior year end also appear in the equity and cash-flow statements of a first
    # filing, so they alone do not signal a prior balance sheet (structural: closing only).
    has_open = v.get("open_total_assets") is not None
    o_ic = o_ao = o_ta = None
    if has_open:
        o_ic, o_ao, _ = ic_ao("open_")
        o_ta = _num(v.get("open_total_assets"))
    elif prev is not None and (r["fy_end"] - prev["fy_end"]).days < 400:
        pv = year_values(prev, None, mode)
        o_ic, o_ao, o_ta, has_open = pv["ic"], pv["ao"], pv["ta"], True
    out.update({
        "ta": ta, "eq": eq, "debt": debt, "cash": cash, "sti": sti, "lease": lease, "prov": prov,
        "ic": ic, "ao": ao, "nd": nd,
        "ic_avg": _avg(ic, o_ic, has_open), "ao_avg": _avg(ao, o_ao, has_open), "ta_avg": _avg(ta, o_ta, has_open),
    })
    return out


def compute(records: List[dict], company, asof: Optional[pd.Timestamp] = None, track: str = "rev",
            mode: str = "inf", ttm: Optional[dict] = None, reg: Optional[dict] = None) -> dict:
    """``ttm``: {'required': bool, 'rec': TTM record or None} (v1.1; ignored unless the spec enables TTM)."""
    recs, avail_info = available(records, asof, track)
    lo, hi = G["valid_fy_days"]
    recs = [r for r in recs if r.get("days") is None or lo <= r["days"] <= hi]
    # A fiscal year counts only if it had its own annual filing (first filed within
    # 12 months of year end). Years known only from comparatives filed years later
    # (e.g. the first XBRL 20-F) lack full statements. Metadata rule, not a value rule.
    # v1.1.2: a year first published as a comparative (IPO / spin-off: the first 10-K carries three years of
    # results and two balance sheets) also counts when its year-end balance sheet is reported, i.e. full statements
    recs = [r for r in recs if r.get("filed") is not None and not pd.isna(r["filed"])
            and ((r["filed"] - r["fy_end"]).days <= 365 or
                 (feat("coverage_v112") and r.get("source") == "SEC" and _num(r["v"].get("total_assets")) is not None
                  and _num(r["v"].get("equity_total")) is not None))]
    recs = sorted(recs, key=lambda r: r["fy_end"])[-G["window_years"]:]
    res = {"n": len(recs), "indicators": {}, "years": [], "gates": {}, "flags": set(), "avail": avail_info,
           "currency": recs[-1]["currency"] if recs else None, "last_fy": recs[-1]["fy_end"] if recs else None,
           "template": recs[-1].get("template") if recs else None}
    ipo = (feat("ipo_two_years") and len(recs) == M.get("v1_2", {}).get("P6_ipo", {}).get("min_years", 2)
           and bool(ttm and ttm.get("required") and ttm.get("rec") is not None))
    if len(recs) < G["min_years"] and not ipo:
        res["na_reason"] = f"fewer than {G['min_years']} fiscal years available ({len(recs)})"
        return res
    if ipo:
        res["ipo_two_years"] = True             # v1.2 P6: two audited fiscal years + TTM, 3-star cap (history)
        res["flags"].add("ipo_two_years")
    model = company.model
    for r in recs:
        res["flags"] |= set(r.get("flags", ()))
    if model in ("bank",):
        return _bank(recs, company, res, mode, reg, ttm)
    if model in ("insurer", "insurance_holding"):
        return _insurer(recs, company, res, mode, ttm)
    return _general(recs, company, res, mode, ttm)


def feat(name: str) -> bool:
    """v1.1 feature switches of the active spec (absent in v1.0 -> False)."""
    f = M.get("features") or {}
    if name in ("H1", "H2", "H3"):
        return name in (f.get("harmonization") or [])
    return bool(f.get(name))


def _interest_reps(src: str) -> List[str]:
    """Representations of interest for coverage, in order (pipeline 1.1: expense basis, A4)."""
    if feat("H3"):
        return ["interest_incurred", "fin_expense", "interest_paid"] if src == "SEC" else ["interest_paid", "interest_accrued", "fin_expense"]
    return ["fin_expense", "interest_paid"] if src == "SEC" else ["interest_accrued", "interest_paid", "fin_expense"]


def _interest_series(recs, mode) -> List[Tuple[Optional[float], str]]:
    """Per-year interest for coverage and its evidence kind.

    The representation is frozen from the latest record (first one present). A year without
    it: with provable bounds (v1.1) the CVM DRE financial expenses are an upper bound of
    interest on debt (worst case; 'bounded'); the SEC has no upper bound (None in S_inf), and
    net interest expense is a lower bound (best case, S_sup only). Without provable bounds
    (v1.0 spec) the next representation is used as a value, as in the PoC."""
    src = recs[-1]["source"]
    reps = _interest_reps(src)
    if src == "CVM":
        # A DRE financial-expense total includes non-interest items such as FX.
        reps = [field for field in reps if field != "fin_expense"]
    last = recs[-1]["v"]
    ff = recs[-1].get("frozen_fields")
    frozen = None
    if ff is not None:
        # SEC v1.1: the presented concept is frozen even when its values are missing (no switching to cash interest)
        frozen = next((r for r in reps if r in ff), None)
    if frozen is None:
        frozen = next((r for r in reps if _num(last.get(r)) is not None), None)
    if frozen is None:
        frozen = next((r for r in reps if any(_num(x["v"].get(r)) is not None for x in recs)), reps[0])
    out = []
    for r in recs:
        v = r["v"]
        val = _num(v.get(frozen))
        if frozen == "interest_incurred" and val is None and _num(v.get("fin_expense")) is not None:
            cap = _num(v.get("interest_capitalized"))
            val = _num(v.get("fin_expense")) + (cap or 0.0) if (cap is not None or _num(last.get("interest_capitalized")) is None) else None
        if val is not None:
            out.append((abs(val), "observed"))
            continue
        prx = _num(v.get("interest_proxy_value")) if feat("interest_proxy") else None
        has_bound = (src == "CVM" and frozen != "fin_expense" and _num(v.get("fin_expense")) is not None) or \
                    (feat("coverage_v112") and _num(v.get("fin_expense_upper")) is not None)
        if prx is not None and not has_bound:
            out.append((abs(prx), "proxy_" + str(v.get("interest_proxy_kind", ""))))   # v1.2 P1: labelled proxy, both cases
            continue
        if feat("provable_bounds") or src == "CVM":
            if src == "CVM" and frozen != "fin_expense" and _num(v.get("fin_expense")) is not None:
                ub = abs(_num(v.get("fin_expense")))
                out.append((ub if mode == "inf" else 0.0, "bounded"))
            elif mode == "sup":
                lb = _num(v.get("fin_expense_lower"))
                out.append((lb if lb is not None else 0.0, "best_case"))
            elif feat("coverage_v112") and _num(v.get("fin_expense_upper")) is not None:
                out.append((abs(_num(v.get("fin_expense_upper"))), "bounded"))   # v1.1.2 face upper bound (worst case)
            else:
                out.append((None, "missing"))
        else:
            alt = next((abs(_num(v.get(x))) for x in reps if _num(v.get(x)) is not None), None)
            if alt is None and _num(v.get("fin_expense_lower")) is not None:
                alt = _num(v.get("fin_expense_lower"))
            out.append((alt, "observed" if alt is not None else "missing"))
    return out


IC_INTERVAL_GAPS = {"lease_liab", "lt_provisions", "st_investments", "debt_total",
                    "open_lease_liab", "open_lt_provisions", "open_st_investments", "open_debt_total"}


def _h2_applies(r) -> bool:
    return feat("H2") and r["source"] == "SEC" and r.get("taxonomy", "us-gaap") == "us-gaap" and r["fy_end"].year >= 2019


def _adjusted_view(r) -> dict:
    """Record view with H2 (operating leases in debt) folded into the lease liability."""
    if not _h2_applies(r):
        return r
    if r.get("kind") == "ttm" and _num(r["v"].get("op_lease_liab")) is None:
        # quarterly filings often omit the operating lease liability: the TTM stays on the unadjusted, consistent
        # basis (no lease in debt and no lease cost added back), flagged
        r["flags"].add("ttm_h2_not_applied")
        return r
    v = dict(r["v"])
    for pf in ("", "open_"):
        if pf == "open_" and (pf + "total_assets") not in v:
            continue
        op = _num(v.get(pf + "op_lease_liab"))
        fl = _num(v.get(pf + "lease_liab"))
        if op is None and (pf + "op_lease_liab") in v:
            v[pf + "lease_liab"] = None                      # gap -> bounds in year_values
            # v1.1.1: provable bounds of the operating lease liability (finance leases known or absent)
            if fl is not None or pf + "lease_liab" not in r["v"]:
                lb, ub = _num(v.get(pf + "op_lease_liab_lb")), _num(v.get(pf + "op_lease_liab_ub"))
                if lb is not None and ub is not None and ub < lb:
                    ub = None                                 # inconsistent maturity table: no upper bound
                if lb is not None:
                    v[pf + "lease_liab_lb"] = (fl or 0.0) + lb
                if ub is not None:
                    v[pf + "lease_liab_ub"] = (fl or 0.0) + ub
        elif op is not None:
            v[pf + "lease_liab"] = (fl or 0.0) + op if fl is not None or pf + "lease_liab" not in v else None
    return {**r, "v": v}


def _ttm_quantities(ttm_rec, last_year, company, mode, tax_rate):
    """TTM flows and quarter-end balances (plan 5.3). Returns dict or None."""
    if ttm_rec is None:
        return None
    r = _adjusted_view(ttm_rec)
    v = r["v"]
    yv = year_values(r, None, mode)
    ebit = _num(v.get("ebit"))
    ni, cfo = _num(v.get("ni")), _num(v.get("cfo"))
    nopat = ebit * (1 - tax_rate) if (ebit is not None and tax_rate is not None) else None
    roic = None
    roic_bounds = None
    if nopat is not None and yv["ic_avg"] is not None and yv["ao_avg"] is not None:
        denom = max(yv["ic_avg"], LAMBDA * yv["ao_avg"])
        if denom > 0:
            roic = min(max(nopat / denom, G["roic_year_clip"][0]), G["roic_year_clip"][1])
            if yv["gaps"] and feat("provable_bounds"):
                other = year_values(r, None, "sup" if mode == "inf" else "inf")
                if other["ic_avg"] is not None and other["ao_avg"] is not None:
                    alt = max(other["ic_avg"], LAMBDA * other["ao_avg"])
                    if alt > 0:
                        # A negative NOPAT reverses the direction of the denominator bound.
                        end = min(max(nopat / alt, G["roic_year_clip"][0]), G["roic_year_clip"][1])
                        bounds = [ppp_to_usd(x, r["currency"], r["fy_end"])[0] for x in (roic, end)]
                        if None not in bounds:
                            roic_bounds = (min(bounds), max(bounds))
                        roic = min(roic, end) if mode == "inf" else max(roic, end)
    roic_usd, _ = ppp_to_usd(roic, r["currency"], r["fy_end"])
    rev, gp = _num(v.get("revenue")), _num(v.get("gross_profit"))
    if gp is None and rev is not None and _num(v.get("cogs")) is not None:
        c = _num(v.get("cogs"))
        gp = rev + c if r["source"] == "CVM" else rev - c
    gpa = (gp / yv["ta_avg"]) if (gp is not None and yv["ta_avg"]) else None
    da = _num(v.get("da"))
    ei = _num(v.get("equity_income")) or 0.0
    dr = _num(v.get("dividends_received")) or 0.0
    ebitda = (ebit + (da or 0.0) - ei + dr) if (ebit is not None and (da is not None or mode == "inf")) else None
    if _h2_applies(r) and ebitda is not None and "ttm_h2_not_applied" not in r.get("flags", set()):
        ebitda += abs(_num(v.get("op_lease_cost")) or 0.0)
    capex = _num(v.get("capex"))
    sbc = _num(v.get("sbc")) or 0.0
    fcf_eff = (cfo - capex - sbc) if (cfo is not None and capex is not None) else None
    return {"roic_usd": roic_usd, "roic_bounds": roic_bounds, "gpa": gpa, "ebitda": ebitda, "nd": yv["nd"], "cash": yv["cash"], "sti": yv["sti"],
            "st_debt": _num(v.get("st_debt")), "cfo": cfo, "ni": ni, "fcf_eff": fcf_eff, "ta": yv["ta"],
            "q_end": r["fy_end"].strftime("%Y-%m-%d")}


def _cash_runway(funds, reported_flows):
    cfo, capex = (_num(reported_flows.get(k)) for k in ("cfo", "capex"))
    if cfo is None or capex is None:
        return None
    if cfo >= capex:
        return math.inf
    return funds / (capex - cfo) if funds is not None else None


def _general(recs, company, res, mode, ttm_info=None):
    ind = res["indicators"]
    lam = LAMBDA
    years = []
    prev = None
    tax_hist = []
    bounded, integrity = set(), []
    interest = _interest_series(recs, mode)
    h1 = feat("H1")
    model = company.model
    for i, r0 in enumerate(recs):
        r = _adjusted_view(r0)
        v = r["v"]
        yv = year_values(r, prev, mode)
        ic_alt, yv2 = None, None
        if yv["gaps"] and feat("provable_bounds"):
            yv2 = year_values(r, prev, "sup" if mode == "inf" else "inf")
            ic_alt = yv2["ic_avg"]
        te, pre = _tax_expense(r), _num(v.get("pretax"))
        tax_hist.append((te, pre))
        window = tax_hist[-3:]
        if all(a is not None and b is not None for a, b in window):
            s_pre = sum(b for _, b in window)
            t = (sum(a for a, _ in window) / s_pre) if s_pre > 0 else None
        else:
            t = "gap"
        stat = M["general"]["statutory_tax"].get(r["currency"], M["general"]["statutory_tax"]["DEFAULT"])
        if t is None:
            t = stat
        if t == "gap":
            t = None
        else:
            t = min(max(t, G["tax_rate_clip"][0]), G["tax_rate_clip"][1])
        ebit = _num(v.get("ebit"))
        intr, ikind = interest[i]
        if intr is None and _h2_applies(r0):
            # financial debt (excluding operating leases) immaterial (A5.4: <= 2% of assets): financial interest = 0
            fd = _debt(r0["v"])
            ta_ = _num(r0["v"].get("total_assets"))
            if fd is not None and ta_ and fd <= G["debt_materiality_assets"] * ta_:
                intr, ikind = 0.0, "immaterial_debt"
        lease_int = 0.0
        lease_int_nopat = None
        nopat_extra = 0.0           # v1.1.1: width of the lease-interest interval added to NOPAT when the liability is a gap
        if _h2_applies(r0):
            op_c, op_o = _num(r0["v"].get("op_lease_liab")), _num(r0["v"].get("open_op_lease_liab"))
            rate = _num(r0["v"].get("op_lease_rate"))
            if rate is not None and rate > 1:
                rate = rate / 100.0
            if op_c is not None and rate is not None:
                lease_int = rate * op_c         # closing liability x weighted average discount rate
            elif op_c is None and mode == "inf" and (r0["v"].get("op_lease_liab", 0.0) is None):
                # liability is a gap: the interest component lies in [0, operating lease cost]; coverage takes the upper
                # bound (worst), NOPAT the lower bound (worst)
                cost = _num(r0["v"].get("op_lease_cost"))
                lease_int = abs(cost) if cost is not None else 0.0
                lease_int_nopat = 0.0
                nopat_extra = lease_int
            elif op_c is None and mode == "sup" and feat("provable_bounds") and (r0["v"].get("op_lease_liab", 0.0) is None):
                # v1.1.1 best case: coverage with no lease interest, NOPAT with the largest interest component (v1.1 used the
                # NOPAT lower bound in both modes, so the best case was not the best case)
                cost = _num(r0["v"].get("op_lease_cost"))
                lease_int = 0.0
                lease_int_nopat = abs(cost) if cost is not None else 0.0
                nopat_extra = lease_int_nopat
            ebit_cov = (ebit + lease_int) if ebit is not None else None
            if ebit is not None:
                ebit = ebit + (lease_int if lease_int_nopat is None else lease_int_nopat)
            if intr is not None:
                intr = intr + lease_int
        else:
            ebit_cov = ebit
        if ikind == "bounded":
            bounded.add("coverage")
        nopat = ebit * (1 - t) if (ebit is not None and t is not None) else None
        # v1.1.1: NOPAT interval (lease-interest component of a missing operating lease liability in [0, cost])
        if nopat is not None and lease_int_nopat is not None:
            ebit_raw = ebit - lease_int_nopat
            nopat_lo, nopat_hi = ebit_raw * (1 - t), (ebit_raw + nopat_extra) * (1 - t)
        else:
            nopat_lo = nopat_hi = nopat
        roic = None
        dens = []
        clip = lambda x: min(max(x, G["roic_year_clip"][0]), G["roic_year_clip"][1])
        if nopat is not None and yv["ic_avg"] is not None and yv["ao_avg"] is not None:
            denom = max(yv["ic_avg"], lam * yv["ao_avg"])
            if denom > 0:
                roic = clip(nopat / denom)
                dens.append(denom)
            if roic is not None and yv["gaps"] and feat("provable_bounds"):
                # interval worst/best case: with a negative NOPAT the smallest denominator is the worst case,
                # so both bound directions are evaluated (v1.1; fixes a sign non-monotonicity)
                if yv2["ic_avg"] is not None and yv2["ao_avg"] is not None:
                    d2 = max(yv2["ic_avg"], lam * yv2["ao_avg"])
                    if d2 > 0:
                        r2 = clip(nopat / d2)
                        roic = min(roic, r2) if mode == "inf" else max(roic, r2)
                        dens.append(d2)
        roic_lo = roic_hi = roic
        if roic is not None and feat("provable_bounds") and (len(dens) > 1 or nopat_lo != nopat_hi):
            cands = [clip(nn / dd) for nn in (nopat_lo, nopat_hi) for dd in dens]
            roic_lo, roic_hi = min(cands + [roic]), max(cands + [roic])
        nd_alt = yv2["nd"] if yv2 is not None else None
        roic_usd, ext = ppp_to_usd(roic, r["currency"], r["fy_end"])
        roic_usd_lo = ppp_to_usd(roic_lo, r["currency"], r["fy_end"])[0]
        roic_usd_hi = ppp_to_usd(roic_hi, r["currency"], r["fy_end"])[0]
        if ext:
            res["flags"].add("cpi_extrapolated")
        rev = _num(v.get("revenue"))
        gp = _num(v.get("gross_profit"))
        if gp is None and rev is not None and _num(v.get("cogs")) is not None:
            c = _num(v.get("cogs"))
            gp = rev + c if r["source"] == "CVM" else rev - c
        gpa = (gp / yv["ta_avg"]) if (gp is not None and yv["ta_avg"]) else None
        ni, cfo = _num(v.get("ni")), _num(v.get("cfo"))
        # H1: IFRS rental fleet inside CFO moved to investing (FCF unchanged: identity)
        fp, fs = _num(v.get("fleet_purchases")), _num(v.get("fleet_sales"))
        fleet_active = h1 and fp is not None and fp != 0.0
        cfo_h = (cfo - fp - (fs or 0.0)) if (fleet_active and cfo is not None) else cfo
        capex_fleet = (-(fp + (fs or 0.0))) if fleet_active else 0.0
        inv_chg = _num(v.get("inventory_change_cash"))
        # inventory investment (cash outflow) is treated as investment; cash from inventory liquidation
        # (units delivered) stays operating: CFO_pre = CFO + max(0, -inventory change)
        cfo_pre = (cfo + max(0.0, -inv_chg)) if (cfo is not None and inv_chg is not None) else None
        sbc, g_sbc = _optional(v, "sbc", mode, max(cfo or 0.0, 0.0), 0.0)
        capex_val = _num(v.get("capex"))
        capex_gap = capex_val is None
        if capex_gap:
            capex_val = (max(cfo or 0.0, 0.0) + 1.0) if mode == "inf" else 0.0
        cfo_acc = cfo_h if fleet_active else cfo
        accr = ((ni - (cfo_acc - sbc)) / yv["ta_avg"]) if (None not in (ni, cfo_acc) and yv["ta_avg"]) else None
        if g_sbc and mode == "inf":
            accr = None            # SBC unknown: accruals unbounded in the worst case -> gap
        fcf = (cfo - capex_val - sbc) if cfo is not None else None             # effective FCF (= adjusted under H1)
        fcf_bounded = not ((capex_gap or g_sbc) and mode == "inf")
        da = _num(v.get("da"))
        if da is None:
            ppe = _num(v.get("ppe_net"))
            da = 0.0 if mode == "inf" else (ppe if ppe is not None else 0.1 * (yv["ta"] or 0.0))
        ei, g_ei = _optional(v, "equity_income", mode, max(ebit or 0.0, 0.0), 0.0)
        dr, g_dr = _optional(v, "dividends_received", mode, 0.0, max(ei, 0.0))
        ebitda = (ebit - (lease_int if lease_int_nopat is None else lease_int_nopat) + da - ei + dr) if ebit is not None else None
        if _h2_applies(r0) and ebitda is not None:
            ebitda += abs(_num(r0["v"].get("op_lease_cost")) or 0.0)
        infl_local, _ = inflation(r["currency"], r["fy_end"])
        cpi_lvl, _ = _cpi_level(r["currency"], r["fy_end"])
        rev_real = (rev / cpi_lvl) if (rev is not None and cpi_lvl) else None
        iss = _num(v.get("issuance"))
        bb = _num(v.get("buybacks"))
        if iss is None:
            iss = None if mode == "inf" else 0.0
        if bb is None:
            bb = 0.0 if mode == "inf" else (iss or 0.0)
        net_iss = (iss - bb) if iss is not None else None
        # sector cash concepts (always computed and shown; used only by the sector models)
        fcf_maint = (cfo_h - da - sbc) if cfo_h is not None else None
        fcf_pre = (cfo_pre - capex_val - sbc) if cfo_pre is not None else None
        divp = _num(v.get("dividends_paid"))
        re_inv, re_inv_open = _num(v.get("re_inventory")), (_num(prev["v"].get("re_inventory")) if prev is not None else None)
        if inv_chg is not None and re_inv is not None and re_inv_open is not None and model == "homebuilder":
            d_bs = re_inv - re_inv_open
            if d_bs != 0 and inv_chg != 0 and (d_bs > 0) == (inv_chg > 0):
                integrity.append({"fy": r["fy_end"].strftime("%Y-%m-%d"), "field": "inventory_change_cash", "value": inv_chg,
                                  "bound": -d_bs, "kind": "sign_check",
                                  "note": "cash-flow inventory change has the same sign as the balance-sheet change (non-cash land/permutas or capitalized interest)"})
        if _num(v.get("fin_expense")) is not None and intr is not None and ikind == "observed" and r["source"] == "CVM" \
                and _interest_reps("CVM")[0] == "interest_accrued" and abs(intr) > abs(_num(v.get("fin_expense"))) * 1.01:
            integrity.append({"fy": r["fy_end"].strftime("%Y-%m-%d"), "field": "interest_accrued",
                              "value": intr, "bound": abs(_num(v.get("fin_expense"))),
                              "note": "accrued interest above DRE financial expenses (capitalized interest released through cost of sales?)"})
        years.append({
            "fy": r["fy_end"].strftime("%Y-%m-%d"), "nopat": nopat, "tax_rate": t, "roic": roic, "roic_usd": roic_usd,
            "nopat_lo": nopat_lo, "nopat_hi": nopat_hi, "roic_usd_lo": roic_usd_lo, "roic_usd_hi": roic_usd_hi,
            "nd_lo": (min(yv["nd"], nd_alt) if (yv["nd"] is not None and nd_alt is not None) else yv["nd"]),
            "nd_hi": (max(yv["nd"], nd_alt) if (yv["nd"] is not None and nd_alt is not None) else yv["nd"]),
            "gpa": gpa, "accruals": accr, "fcf": fcf, "ni": ni, "cfo": cfo, "rev": rev, "rev_real": rev_real,
            "nd": yv["nd"], "ebitda": ebitda, "ebit": ebit, "ebit_cov": ebit_cov, "interest": intr, "interest_kind": ikind, "ic_avg": yv["ic_avg"],
            "ao_avg": yv["ao_avg"], "ta": yv["ta"], "eq": yv["eq"], "cash": yv["cash"], "sti": yv["sti"],
            "st_debt": _num(v.get("st_debt")), "net_issuance": net_iss, "capex_gap": capex_gap, "fcf_bounded": fcf_bounded,
            "gaps": yv["gaps"] + (["sbc"] if g_sbc else []) + (["equity_income"] if g_ei else []) + (["dividends_received"] if g_dr else []),
            "infl_local": infl_local, "ic_avg_alt": ic_alt, "denominator": "lambda*AO" if (yv["ic_avg"] is not None and yv["ao_avg"] is not None and yv["ic_avg"] < lam * yv["ao_avg"]) else "IC",
            # effective vs adjusted cash (v1.1 plan 4.5: both always visible)
            "cfo_effective": cfo, "cfo_h": cfo_h, "cfo_pre": cfo_pre, "capex_reported": None if capex_gap else capex_val,
            "capex_fleet": capex_fleet, "capex_total_adjusted": (None if capex_gap else capex_val) if not fleet_active else ((capex_val + capex_fleet) if not capex_gap else None),
            "fcf_effective": fcf, "fcf_maintenance": fcf_maint, "fcf_pre_inventory": fcf_pre, "fleet_active": fleet_active,
            "op_lease_gap": bool(_h2_applies(r0) and (r0["v"].get("op_lease_liab", 0.0) is None or r0["v"].get("open_op_lease_liab", 0.0) is None)),
            "growth_capex_est": ((capex_val + capex_fleet - da) if (fleet_active and not capex_gap) else None),
            "dividends_paid": divp, "buybacks": _num(v.get("buybacks")), "issuance": _num(v.get("issuance")),
            "re_inventory": _num(v.get("re_inventory")), "equity_total": _num(v.get("equity_total")),
        })
        prev = r
    res["years"] = years
    res["bounded"] = bounded
    res["integrity"] = integrity
    n = len(years)
    last = years[-1]
    cyc = company.cyclical
    adj_active = any(y["fleet_active"] for y in years) or model in ("rental", "homebuilder")

    # TTM (v1.1): required when a newer quarterly filing exists (filing index); intervals when fields are missing
    ttm_req = bool(ttm_info and ttm_info.get("required")) and feat("ttm")
    tq = _ttm_quantities(ttm_info.get("rec") if ttm_info else None, last, company, mode, last["tax_rate"]) if ttm_req else None
    TT = M.get("ttm", {})
    t_roic = t_gpa = None
    if ttm_req:
        res["ttm"] = {"required": True, "q_end": tq["q_end"] if tq else None}
        t_roic = tq["roic_usd"] if tq and tq["roic_usd"] is not None else (TT.get("t_worst_roic", -0.5) if mode == "inf" else TT.get("t_best_roic", 1.0))
        t_gpa = tq["gpa"] if tq and tq["gpa"] is not None else (TT.get("t_worst_gpa", 0.0) if mode == "inf" else TT.get("t_best_gpa", 0.45))
        if tq is None or tq["roic_usd"] is None:
            res["flags"].add("ttm_gap")
    # D1
    roic_series = [y["roic_usd"] for y in years]
    if any(x is None for x in roic_series):
        ind["roic"] = None
    else:
        has_iv = feat("provable_bounds") and any(y.get("roic_usd_lo") != y.get("roic_usd_hi") for y in years)
        bounds = tq.get("roic_bounds") if tq else None
        if ttm_req and (tq is None or tq["roic_usd"] is None):
            bounds = (TT["t_worst_roic"], TT["t_best_roic"])
        ind["roic"], res["roic_blend"] = _blend_bounded_t(roic_series, t_roic, cyc, mode, has_iv, bounds)
    if company.no_cogs:
        ind["gpa"] = "inapplicable"
    else:
        gps = [y["gpa"] for y in years]
        if feat("coverage_v112") and any(x is None for x in gps) and gps[-1] is not None and \
                sum(x is None for x in gps) * 2 < len(gps):
            # v1.1.2: an older year without gross profit is an interval, not a gap of the whole blend: worst case at
            # minus infinity (S_inf), best case at plus infinity (S_sup); medians stay bounded by the known years
            big = 1e9 if mode == "sup" else -1e9
            ind["gpa"] = blend([x if x is not None else big for x in gps], t_gpa, cyc, interval_mode=mode)[0]
            res["flags"].add("gpa_interval_years")
        else:
            gp_bounds = (TT["t_worst_gpa"], TT["t_best_gpa"]) if ttm_req and (tq is None or tq["gpa"] is None) else None
            ind["gpa"] = None if any(x is None for x in gps) else _blend_bounded_t(gps, t_gpa, cyc, mode, False, gp_bounds)[0]
    # D2
    acc = [y["accruals"] for y in years[-min(3, n):]]
    ind["accruals"] = None if any(a is None for a in acc) else float(np.mean(acc))
    sector_on = feat("sector_models")
    if sector_on and model == "rental":
        fcf_basis = [y["fcf_maintenance"] for y in years]
    elif sector_on and model == "homebuilder":
        fcf_basis = [y["fcf_pre_inventory"] for y in years]
    else:
        fcf_basis = [y["fcf"] for y in years]
    if any(f is None for f in fcf_basis):
        ind["fcf_consistency"] = None
    else:
        ind["fcf_consistency"] = jeffreys(sum(f > 0 for f in fcf_basis), n)
    fcfs = [y["fcf"] for y in years]
    s_fcf = sum(f for f in fcfs if f is not None) if (all(f is not None for f in fcfs) and all(y["fcf_bounded"] for y in years)) else None
    s_nopat = sum(y["nopat"] for y in years) if all(y["nopat"] is not None for y in years) else None
    if s_fcf is None or s_nopat is None:
        ind["fcf_nopat_10y"] = None
    else:
        ind["fcf_nopat_10y"] = -math.inf if s_nopat <= 0 else s_fcf / s_nopat
        if feat("provable_bounds"):
            # v1.1.1: NOPAT is a denominator here, so its interval is evaluated at both ends (worst in S_inf, best in S_sup)
            vals = []
            for key in ("nopat_lo", "nopat_hi"):
                sn = sum(y[key] for y in years)
                vals.append(-math.inf if sn <= 0 else s_fcf / sn)
            ind["fcf_nopat_10y"] = min(vals) if mode == "inf" else max(vals)
    # D3
    nd = last["nd"]
    ta = last["ta"]
    if cyc:
        eb = [y["ebitda"] for y in years[-3:]]
        ebitda_lev = float(np.mean(eb)) if all(e is not None for e in eb) else None
    elif ttm_req:
        if tq is not None and tq["ebitda"] is not None and tq["nd"] is not None:
            ebitda_lev, nd, ta = tq["ebitda"], tq["nd"], tq["ta"] or ta
        else:
            ebitda_lev, nd = (None, None)
    else:
        ebitda_lev = last["ebitda"]
    if ttm_req and not cyc and (ebitda_lev is None or nd is None):
        ind["nd_ebitda"] = math.inf if mode == "inf" else 0.0      # TTM required but missing: interval
    elif nd is None or ebitda_lev is None or ta is None:
        ind["nd_ebitda"] = None
    elif nd <= 0 or abs(nd) <= G["nd_materiality_assets"] * ta:
        ind["nd_ebitda"] = 0.0
    elif ebitda_lev <= 0:
        ind["nd_ebitda"] = math.inf
    else:
        ind["nd_ebitda"] = nd / ebitda_lev
    debt_gross = (last["nd"] + (last["cash"] or 0) + (last["sti"] or 0)) if last["nd"] is not None else None
    ebit, inte = last.get("ebit_cov", last["ebit"]), last["interest"]
    if ebit is None or debt_gross is None:
        ind["coverage"] = None
    elif debt_gross <= G["debt_materiality_assets"] * (last["ta"] or 0) or (inte is not None and ebit > 0 and inte <= G["interest_materiality_ebit"] * ebit):
        ind["coverage"] = math.inf
    elif inte is None:
        ind["coverage"] = None
    elif ebit <= 0:
        ind["coverage"] = 0.0
    else:
        ind["coverage"] = ebit / inte if inte > 0 else math.inf
    liq_src = tq if (ttm_req and tq is not None) else None
    if ttm_req and tq is None:
        refin = 0.0 if mode == "inf" else math.inf
        runway = None
        stdebt, liq_cash, cfo_liq, fcf_liq = None, None, None, None
    else:
        stdebt = (liq_src or last)["st_debt"]
        cash_x = (liq_src or last)["cash"]
        liq_cash = (cash_x or 0.0) + ((liq_src or last)["sti"] or 0.0) if cash_x is not None else None
        cfo_liq = liq_src["cfo"] if liq_src else (last["cfo_h"] if last["fleet_active"] else last["cfo"])
        fcf_liq = liq_src["fcf_eff"] if liq_src else last["fcf"]
        if liq_cash is None or cfo_liq is None:
            refin = None
        elif stdebt is None:
            refin = math.inf if (last["nd"] is not None and debt_gross is not None and debt_gross <= 0) else None
        elif stdebt <= 0:
            refin = math.inf
        else:
            refin = (liq_cash + cfo_liq) / stdebt
        runway = None
        if fcf_liq is not None and fcf_liq < 0 and liq_cash is not None:
            runway = liq_cash / abs(fcf_liq)
        elif feat("coverage_v112") and fcf_liq is not None and fcf_liq >= 0:
            runway = math.inf      # v1.1.2 fix: no cash burn in the latest year/TTM -> runway unbounded (was 'unknown')
    ind["liquidity"] = {"refinancing": refin, "runway": runway}
    # D4
    nis = [y["ni"] for y in years]
    if any(x is None for x in nis):
        ind["loss_freq"] = None
    else:
        ind["loss_freq"] = jeffreys(sum(x < 0 for x in nis), n)
    rs = [y["roic_usd"] for y in years]
    iv_years = feat("provable_bounds") and any((set(y["gaps"]) & IC_INTERVAL_GAPS) or y.get("op_lease_gap") for y in years)
    if feat("coverage_v112") and iv_years and all(x is not None for x in rs) and \
            all(y.get("roic_usd_lo") is not None and y.get("roic_usd_hi") is not None for y in years):
        # v1.1.2: provable bounds instead of a gap. True median in [med(lo), med(hi)], true minimum in [min(lo), min(hi)]:
        # worst case (med_hi - min_lo) / max(med_lo, floor); best case max(0, med_lo - min_hi) / max(med_hi, floor)
        lo = [min(y["roic_usd_lo"], y["roic_usd_hi"]) for y in years]
        hi = [max(y["roic_usd_lo"], y["roic_usd_hi"]) for y in years]
        m_lo, m_hi, fl = median(lo), median(hi), G["relative_drawdown_floor"]
        if mode == "inf":
            ind["roic_rel_drawdown"] = math.inf if m_lo <= 0 else d2_factor(n) * (m_hi - min(lo)) / max(m_lo, fl)
        else:
            ind["roic_rel_drawdown"] = math.inf if m_hi <= 0 else d2_factor(n) * max(0.0, m_lo - min(hi)) / max(m_hi, fl)
        res["flags"].add("roic_drawdown_interval")
    elif any(x is None for x in rs) or iv_years:
        # a relative drawdown is not monotone in bounded inputs: any year whose invested capital is an interval
        # makes it a gap (v1.1 covered debt gaps only; v1.1.1 extends it to leases, provisions, short-term
        # investments and opening balances, the G3 violations of v1.1)
        ind["roic_rel_drawdown"] = None
    else:
        med = median(rs)
        ind["roic_rel_drawdown"] = math.inf if med <= 0 else d2_factor(n) * (med - min(rs)) / max(med, G["relative_drawdown_floor"])
    rr = [y["rev_real"] for y in years]
    if any(x is None for x in rr):
        ind["revenue_drawdown"] = None
    else:
        ind["revenue_drawdown"] = min(1.0, d2_factor(n) * max_drawdown(rr))
    # D5
    if any(x is None for x in rr):
        ind["revenue_growth"] = None
    elif any(x <= 0 for x in rr):
        ind["revenue_growth"] = -math.inf
    else:
        yrs = [r["fy_end"].year + r["fy_end"].dayofyear / 366.0 for r in recs]
        ind["revenue_growth"] = ols_growth(yrs, rr)
    k = min(5, n)
    nets = [y["net_issuance"] for y in years[-k:]]
    ics = [y["ic_avg"] for y in years[-k:]]
    if any(x is None for x in nets) or any(x is None for x in ics):
        ind["net_issuance"] = None
    else:
        def _ni_ratio(xs):
            s_ic = sum(max(x, 0.0) for x in xs)
            return (sum(nets) / s_ic) if s_ic > 0 else (math.inf if sum(nets) > 0 else 0.0)
        ind["net_issuance"] = _ni_ratio(ics)
        # v1.1.1: with interval invested capital the worst case is the larger ratio (both bound directions)
        alt = [y["ic_avg_alt"] if y.get("ic_avg_alt") is not None else y["ic_avg"] for y in years[-k:]]
        if alt != ics:
            r2 = _ni_ratio(alt)
            ind["net_issuance"] = max(ind["net_issuance"], r2) if mode == "inf" else min(ind["net_issuance"], r2)

    # Gate inputs
    k5 = years[-min(5, n):]
    gi = res["gates"]
    gi["nd_ebitda"] = ind["nd_ebitda"]
    gi["coverage"] = ind["coverage"]
    gi["ebitda_le0_nd_pos"] = (ebitda_lev is not None and ebitda_lev <= 0 and nd is not None and nd > 0)
    gi["losses_5y"] = None if any(y["ni"] is None for y in k5) else sum(y["ni"] < 0 for y in k5)
    gi["sum_ni_5y"] = None if any(y["ni"] is None for y in k5) else sum(y["ni"] for y in k5)
    loss_fy = None if last["ni"] is None else last["ni"] < 0
    if ttm_req:
        ni_t = tq["ni"] if tq else None
        if ni_t is None:
            gi["loss_latest"] = None if mode == "inf" else bool(loss_fy)
        else:
            gi["loss_latest"] = bool(loss_fy) or ni_t < 0 if loss_fy is not None else (True if ni_t < 0 else None)
    else:
        gi["loss_latest"] = loss_fy
    # T4 basis: CFO (v1.0), CFO_h when the fleet is reclassified (H1), CFO_pre for homebuilders
    if sector_on and model == "homebuilder":
        cfo_basis = [y["cfo_pre"] for y in k5]
    elif h1:
        cfo_basis = [y["cfo_h"] for y in k5]
    else:
        cfo_basis = [y["cfo"] for y in k5]
    gi["sum_cfo_5y"] = None if any(c is None for c in cfo_basis) else sum(cfo_basis)
    if sector_on and model == "rental":
        fb = [y["fcf_maintenance"] for y in k5]
        gi["sum_fcf_5y"] = None if any(f is None for f in fb) else sum(fb)
    elif sector_on and model == "homebuilder":
        gen = []
        for j in range(len(k5)):
            yj = k5[j]
            prev_nd = years[n - len(k5) + j - 1]["nd"] if (n - len(k5) + j - 1) >= 0 else None
            if yj["nd"] is None or prev_nd is None or yj["dividends_paid"] is None:
                gen.append(None)
                continue
            gen.append(-(yj["nd"] - prev_nd) + (yj["dividends_paid"] or 0.0) + (yj["buybacks"] or 0.0) - (yj["issuance"] or 0.0))
        gi["sum_fcf_5y"] = None if any(x is None for x in gen) else sum(gen)
        res["shareholder_cash_generation_5y"] = gi["sum_fcf_5y"]
    else:
        gi["sum_fcf_5y"] = None if any((y["fcf"] is None or not y["fcf_bounded"]) for y in k5) else sum(y["fcf"] for y in k5)
    gi["runway"] = runway
    if feat("t4b_cash_runway"):
        # Do not substitute an annual observation for a required but missing TTM.
        source = (ttm_info.get("rec") or {}) if ttm_req else recs[-1]
        flows = source.get("v", {})
        gi["runway"] = _cash_runway(liq_cash, flows)
        res["t4b"] = {"cash_runway": gi["runway"], "funds": liq_cash, "cfo": _num(flows.get("cfo")),
                      "capex": _num(flows.get("capex")), "cumulative_fcf": gi["sum_fcf_5y"],
                      "fiscal_years": len(k5), "period_end": str(source["fy_end"].date()) if source else None}
    gi["equity_negative_losses"] = (last["eq"] is not None and last["eq"] < 0 and
                                    all(y["ni"] is not None for y in years) and sum(y["ni"] for y in years) < 0)
    gi["equity_negative_buybacks"] = (last["eq"] is not None and last["eq"] < 0 and not gi["equity_negative_losses"])
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    gi["sum_ni_all"] = None if any(x is None for x in nis) else sum(nis)
    # effective-cash liquidity gate (v1.1 plan 4.5) for companies with a cash-flow adjustment
    if feat("liquidity_trap") and adj_active:
        if fcf_liq is None or liq_cash is None or (fcf_liq < 0 and stdebt is None):
            gi["liquidity_trap"] = None
        else:
            gi["liquidity_trap"] = bool(fcf_liq < 0 and liq_cash < (stdebt or 0.0) + abs(fcf_liq))
    res["deterioration"] = _deterioration(years, n, mode)
    res["roic_latest_usd"] = last["roic_usd"]
    # informative sector indicators (no score): DL/equity, years of inventory
    eqt = last["equity_total"]
    res["informative"] = {"nd_equity": (last["nd"] / eqt) if (last["nd"] is not None and eqt and eqt > 0) else None,
                          "years_of_inventory": None}
    if model == "homebuilder" or (last["re_inventory"] or 0) > 0:
        cogs_last = _num(recs[-1]["v"].get("cogs"))
        if last["re_inventory"] and cogs_last:
            res["informative"]["years_of_inventory"] = last["re_inventory"] / abs(cogs_last)
    return res


def _deterioration(years, n, mode: str = "inf") -> dict:
    """T8. v1.1.1: with interval inputs the gate is evaluated at its own worst case (S_inf: recent years at their lower
    bound, prior years at their upper bound; leverage now high, before low) and best case (S_sup: the opposite). v1.1
    used the S_inf values of every year, so lowering a prior year's ROIC could switch the gate off."""
    r = min(3, n // 2)
    p = min(5, n - r)
    out = {"flag": False, "reason": None}
    if r < 1 or p < 1:
        return out
    lo_k, hi_k = ("roic_usd_lo", "roic_usd_hi") if mode == "inf" else ("roic_usd_hi", "roic_usd_lo")
    pick = lambda y, k: y[k] if k in y else y["roic_usd"]
    rec = [pick(y, lo_k) for y in years[-r:]]
    pri = [pick(y, hi_k) for y in years[-(r + p):-r]]
    if None not in rec and None not in pri:
        mr, mp = median(rec), median(pri)
        if mp > 0 and mr < G["deterioration"]["ratio"] * mp and (mp - mr) >= G["deterioration"]["min_drop"]:
            out = {"flag": True, "reason": f"ROIC median {mr:.1%} (last {r}y) vs {mp:.1%} (prior {p}y)"}
    def lev(y, k="nd"):
        nd = y[k] if k in y else y["nd"]
        if nd is None or y["ebitda"] is None:
            return None
        if nd <= 0:
            return 0.0
        return math.inf if y["ebitda"] <= 0 else nd / y["ebitda"]
    now_k, before_k = ("nd_hi", "nd_lo") if mode == "inf" else ("nd_lo", "nd_hi")
    a, b = lev(years[-1], now_k), lev(years[-1 - r], before_k) if n > r else None
    crosses = any(y["fy"][:4] in ("2019",) for y in years[-1 - r:]) if n > r else False
    if a is not None and b is not None and not crosses and math.isfinite(a) and math.isfinite(b) and a - b >= G["deterioration"]["leverage_turns"]:
        out = {"flag": True, "reason": (out["reason"] + "; " if out["reason"] else "") + f"ND/EBITDA {b:.1f}x -> {a:.1f}x"}
    return out


def _roe_series(recs, mode):
    out = []
    for i, r in enumerate(recs):
        v = r["v"]
        ni = _num(v.get("ni_parent"))
        eq = _num(v.get("equity_parent"))
        if "open_equity_parent" in v:
            oeq, has = _num(v.get("open_equity_parent")), True
        elif i > 0 and (r["fy_end"] - recs[i - 1]["fy_end"]).days < 400:
            oeq, has = _num(recs[i - 1]["v"].get("equity_parent")), True
        else:
            oeq, has = None, False
        avg = _avg(eq, oeq, has)
        if ni is None or avg is None:
            out.append((None, None, ni))
            continue
        roe = (ni / avg) if avg > 0 else None
        if avg <= 0:
            out.append(("neg_equity", None, ni))
            continue
        usd, _ = ppp_to_usd(roe, r["currency"], r["fy_end"])
        out.append((roe, usd, ni))
    return out


def _stability(res, ind, series_usd, nis, n, key):
    if any(x is None for x in nis):
        ind["loss_freq"] = None
    else:
        ind["loss_freq"] = jeffreys(sum(x < 0 for x in nis), n)
    if any(x is None for x in series_usd):
        ind[key] = None
    else:
        med = median(series_usd)
        ind[key] = math.inf if med <= 0 else d2_factor(n) * (med - min(series_usd)) / max(med, G["relative_drawdown_floor"])


def _ttm_roe(ttm, mode):
    """T component for ROE (v1.1): TTM net income / average equity (quarter end, 12 months earlier)."""
    if not (ttm and ttm.get("required") and feat("ttm")):
        return None, False
    TT = M.get("ttm", {})
    r = ttm.get("rec")
    if r is not None:
        v = r["v"]
        ni = _num(v.get("ni_parent")) if _num(v.get("ni_parent")) is not None else _num(v.get("ni"))
        eq = _num(v.get("equity_parent")) if _num(v.get("equity_parent")) is not None else _num(v.get("equity_total"))
        oeq = _num(v.get("open_equity_parent")) if _num(v.get("open_equity_parent")) is not None else _num(v.get("open_equity_total"))
        avg = _avg(eq, oeq, oeq is not None)
        if ni is not None and avg and avg > 0:
            usd, _ = ppp_to_usd(ni / avg, r["currency"], r["fy_end"])
            return usd, True
    return (TT.get("t_worst_roic", -0.5) if mode == "inf" else TT.get("t_best_roic", 1.0)), True


def _financial_latest_loss(fy_ni, ttm, mode):
    if fy_ni is not None and fy_ni < 0:
        return True
    if not (ttm and ttm.get("required") and feat("ttm")):
        return None if fy_ni is None else False
    values = ((ttm.get("rec") or {}).get("v") or {})
    recent = _num(values.get("ni_parent", values.get("ni")))
    if recent is not None and recent < 0:
        return True
    if fy_ni is None or recent is None:
        return None if mode == "inf" else False
    return False


def _sec_bank_capital(last: dict) -> Optional[dict]:
    """US holding capital (v1.1 entity consistency): undimensioned CommonEquityTierOneCapitalRatio is the
    registrant's consolidated ratio; requirement 4.5% + 2.5% buffer for assets < US$100 bn (12 CFR 217.11).
    Larger holdings need a stated requirement (SCB, G-SIB): without it the capital indicator is a gap."""
    cet1 = _num(last.get("cet1_ratio"))
    ta = _num(last.get("total_assets"))
    if cet1 is None or ta is None:
        return None
    if cet1 > 1:
        cet1 = cet1 / 100.0
    if ta < 100e9:
        return {"cet1": cet1, "requirement": 0.07, "source": "SEC XBRL CommonEquityTierOneCapitalRatio (registrant, consolidated)",
                "requirement_basis": "4.5% + 2.5% capital conservation buffer (12 CFR 217.11; total assets < US$100 bn)",
                "entity_consistency": "consistent"}
    return {"cet1": cet1, "requirement": None, "source": "SEC XBRL CommonEquityTierOneCapitalRatio",
            "requirement_basis": "stress capital buffer / G-SIB surcharge not available as a standard fact",
            "entity_consistency": "requirement_unknown"}


def _bank(recs, company, res, mode, reg, ttm=None):
    ind = res["indicators"]
    n = len(recs)
    roes = _roe_series(recs, mode)
    if any(x[0] == "neg_equity" for x in roes[-1:]):
        res["gates"]["equity_nonpositive"] = True
    usd = [x[1] for x in roes]
    nis = [x[2] for x in roes]
    t_roe, _ = _ttm_roe(ttm, mode)
    if any(x is None for x in usd):
        ind["roe"] = None
    else:
        ind["roe"], res["roe_blend"] = blend(usd, t_roe, False)
    last = recs[-1]["v"]
    src = recs[-1]["source"]
    pre, prov = _num(last.get("pretax")), _num(last.get("provisions"))
    if pre is None or prov is None:
        ind["ppop_provisions"] = None
    else:
        ind["ppop_provisions"] = math.inf if prov <= 0 else (pre + prov) / prov
    eq, ta = _num(last.get("equity_total")), _num(last.get("total_assets"))
    ind["equity_assets"] = (eq / ta) if (eq is not None and ta) else None
    if src == "CVM":
        bi, ie, rt, adm = (_num(last.get("bank_income")), _num(last.get("bank_interest_expense")),
                           _num(last.get("revenue_taxes")), _num(last.get("admin_expense")))
        if None in (bi, ie, adm):
            ind["cost_income"] = None
        else:
            net = bi - abs(ie) + (_num(last.get("fee_income_outside")) or 0.0) - (rt or 0.0)
            ind["cost_income"] = adm / net if net > 0 else math.inf
    else:
        ne, nr = _num(last.get("noninterest_expense")), _num(last.get("bank_net_revenue"))
        ind["cost_income"] = (ne / nr) if (ne is not None and nr and nr > 0) else None
    cap = (reg or {}).get("capital")
    if src == "SEC" and cap is None:
        sc = _sec_bank_capital(last)
        if sc is not None:
            res["capital_context"] = sc
            if sc.get("requirement") is not None:
                cap = sc
    if cap and cap.get("cet1") is not None and cap.get("requirement") is not None:
        ind["capital_buffer"] = cap["cet1"] - cap["requirement"]
        res["capital"] = cap
    elif str((reg or {}).get("pipeline", "")).startswith("1.1") or "cet1_ratio" in last:
        ind["capital_buffer"] = None          # v1.1: no Tier 1 / subsidiary substitutes (entity consistency)
    elif src == "SEC" and _num(last.get("tier1_ratio")) is not None and _num(last.get("tier1_required")) is not None:
        ind["capital_buffer"] = _num(last.get("tier1_ratio")) - _num(last.get("tier1_required"))
        res["capital"] = {"tier1": _num(last.get("tier1_ratio")), "requirement": _num(last.get("tier1_required")),
                          "source": "SEC XBRL Tier 1 (substitute for CET1)", "cet1": None}
        res["flags"].add("capital_tier1_substitute")
    else:
        ind["capital_buffer"] = None
    nsr = []
    if (reg or {}).get("capital_context") and not (reg or {}).get("capital"):
        nsr.append("capital of a partial entity (context only)")
    npl = (reg or {}).get("npl")
    if npl and npl.get("npl_eh") is not None:
        ind["npl"] = npl["npl_eh"]
    elif src == "SEC" and _num(last.get("nonaccrual")) is not None and _num(last.get("loans")):
        ind["npl"] = _num(last.get("nonaccrual")) / _num(last.get("loans"))
    else:
        ind["npl"] = None
    if feat("npl_4966"):
        # v1.2 P2: one credit-quality measure per regime. The Res. 4.966 problem-asset share replaces the E-H share
        # only when the E-H series is discontinued for the bank and the same consistent conglomerate reports it.
        pa = (reg or {}).get("npl_4966")
        if ind["npl"] is None and pa and pa.get("problem_assets_share") is not None and pa.get("entity_consistency") == "consistent":
            ind["problem_assets"] = pa["problem_assets_share"]
            ind["npl"] = "inapplicable"
            res["flags"].add("npl_4966_problem_assets")
        else:
            ind["problem_assets"] = "inapplicable"
    if ind["npl"] is None and company.variant != "broker":
        if src == "CVM" and feat("npl_4966") and (reg or {}).get("credit_quality_regime") == "Res. CMN 4.966":
            pa = (reg or {}).get("npl_4966") or {}
            why = "partial entity (context only)" if pa.get("entity_consistency") == "partial" else "no usable domestic portfolio disclosure"
            nsr.append("Res. CMN 4.966 problem assets: " + why)
        elif ((reg or {}).get("npl_context") or {}).get("not_scored"):
            nsr.append("NPL " + reg["npl_context"]["not_scored"])
    if nsr:
        res["regulatory_not_scored"] = "; ".join(nsr)
    if company.variant == "broker":
        # v1.2 P5: credit-provision measures do not describe a broker-dealer; regulatory net capital coverage instead
        ind["ppop_provisions"] = "inapplicable"
        ind["npl"] = "inapplicable"
        ind["problem_assets"] = "inapplicable"
        nc = (reg or {}).get("net_capital") or {}
        ind["net_capital_coverage"] = nc.get("coverage")
        res["net_capital"] = nc or None
        res["gates"]["net_capital_coverage"] = nc.get("coverage")
    _stability(res, ind, usd, nis, n, "roe_rel_drawdown")
    gi = res["gates"]
    gi["capital"] = res.get("capital")
    gi["equity_assets"] = ind["equity_assets"]
    k5 = nis[-min(5, n):]
    gi["losses_5y"] = None if any(x is None for x in k5) else sum(x < 0 for x in k5)
    gi["sum_ni_5y"] = None if any(x is None for x in k5) else sum(k5)
    gi["loss_latest"] = _financial_latest_loss(nis[-1], ttm, mode)
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    res["years"] = [{"fy": r["fy_end"].strftime("%Y-%m-%d"), "roe": x[0] if x[0] != "neg_equity" else None,
                     "roe_usd": x[1], "ni": x[2]} for r, x in zip(recs, roes)]
    res["roe_latest_usd"] = usd[-1]
    res["deterioration"] = _deterioration([{"roic_usd": y["roe_usd"], "nd": None, "ebitda": None, "fy": y["fy"]} for y in res["years"]], n)
    return res


def _insurer(recs, company, res, mode, ttm=None):
    ind = res["indicators"]
    n = len(recs)
    adj_recs = []
    for r in recs:
        v = dict(r["v"])
        fv = _num(v.get("equity_fv_gains"))
        if fv is not None and _num(v.get("ni_parent")) is not None:
            v["ni_parent"] = _num(v["ni_parent"]) - 0.79 * fv
        adj_recs.append({**r, "v": v})
    roes = _roe_series(adj_recs, mode)
    usd = [x[1] for x in roes]
    nis = [x[2] for x in roes]
    if ttm and ttm.get("rec") and recs[-1]["v"].get("equity_fv_gains") is not None:
        rec = ttm["rec"]
        vals = dict(rec["v"])
        ni = _num(vals.get("ni_parent", vals.get("ni")))
        fv = _num(vals.get("equity_fv_gains"))
        if ni is None or fv is None:
            vals["ni_parent"] = vals["ni"] = None
            res["flags"].add("ttm_gap")
        else:
            vals["ni_parent"] = ni - 0.79 * fv
        ttm = {**ttm, "rec": {**rec, "v": vals}}
    t_roe, _ = _ttm_roe(ttm, mode)
    if any(x is None for x in usd):
        ind["roe"] = None
    else:
        ind["roe"], res["roe_blend"] = blend(usd, t_roe, False)
    last = adj_recs[-1]["v"]
    eq, ta = _num(last.get("equity_total")), _num(last.get("total_assets"))
    if company.model == "insurer":
        pe = _num(last.get("premiums_earned"))
        cl, ac, ou = _num(last.get("claims")), _num(last.get("acquisition_costs")), _num(last.get("other_underwriting"))
        if "sec_combined_ratio" in last or (adj_recs[-1].get("source") == "SEC" and feat("v12")):
            ind["combined_ratio"] = last.get("sec_combined_ratio")
        else:
            ind["combined_ratio"] = ((cl + ac + (ou or 0.0)) / pe) if (None not in (pe, cl, ac) and pe > 0) else None
        ind["premiums_equity"] = (pe / eq) if (pe is not None and eq and eq > 0) else None
        ind["equity_assets_ins"] = (eq / ta) if (eq is not None and ta) else None
    else:
        k = min(3, n)
        drs = [_num(r["v"].get("dividends_received")) for r in adj_recs[-k:]]
        debt = _debt(last)
        cash = _num(last.get("cash"))
        sti = _num(last.get("st_investments")) or 0.0
        if debt is None or cash is None:
            ind["holding_leverage"] = None
        else:
            ndh = debt - cash - sti
            if ndh <= 0:
                ind["holding_leverage"] = 0.0
            elif any(d is None for d in drs):
                ind["holding_leverage"] = None
            else:
                avg_dr = float(np.mean(drs))
                ind["holding_leverage"] = math.inf if avg_dr <= 0 else ndh / avg_dr
    _stability(res, ind, usd, nis, n, "roe_rel_drawdown")
    gi = res["gates"]
    k5 = nis[-min(5, n):]
    gi["losses_5y"] = None if any(x is None for x in k5) else sum(x < 0 for x in k5)
    gi["sum_ni_5y"] = None if any(x is None for x in k5) else sum(k5)
    gi["loss_latest"] = _financial_latest_loss(nis[-1], ttm, mode)
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    gi["equity_negative_losses"] = (eq is not None and eq < 0 and gi["sum_ni_5y"] is not None and gi["sum_ni_5y"] < 0)
    res["years"] = [{"fy": r["fy_end"].strftime("%Y-%m-%d"), "roe": x[0] if x[0] != "neg_equity" else None,
                     "roe_usd": x[1], "ni": x[2]} for r, x in zip(adj_recs, roes)]
    res["roe_latest_usd"] = usd[-1]
    res["deterioration"] = _deterioration([{"roic_usd": y["roe_usd"], "nd": None, "ebitda": None, "fy": y["fy"]} for y in res["years"]], n)
    return res
