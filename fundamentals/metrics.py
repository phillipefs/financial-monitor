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

from .config import load_spec, methodology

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


def blend(series: List[float], ttm: Optional[float], cyclical: bool) -> Tuple[Optional[float], dict]:
    """Section 5.2 level blend with asymmetric (gains-only) outlier exclusion of T."""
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
        return max(0.0, t - e) if mode == "inf" else 0.0   # total liabilities: strict upper bound

    if debt is None and r["source"] == "SEC" and "debt_total" in v:
        debt = debt_bound("")
        out_gap_debt = True
    else:
        out_gap_debt = False

    def bound_other(lease_known, prov_known):
        # strict upper bound for unidentified debt-like liabilities: all liabilities
        # (TA - equity) not already classified; current liabilities are excluded only
        # when known (they can hold no long-term provisions).
        if ta is None or eq is None:
            return 0.0 if mode == "sup" else float(abs(ta or 0.0))
        return max(0.0, ta - eq - (cl or 0.0) - (debt or 0.0) - (lease_known or 0.0) - (prov_known or 0.0))

    lease = _num(v.get("lease_liab"))
    prov = _num(v.get("lt_provisions"))
    if lease is None or prov is None:
        u = bound_other(lease, prov)
        if lease is None:
            lease = u if mode == "inf" else 0.0
            out["gaps"].append("lease_liab")
            u = 0.0 if mode == "inf" else u
        if prov is None:
            prov = u if mode == "inf" else 0.0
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
        if pf:
            ls = _num(v.get(pf + "lease_liab"))
            pr = _num(v.get(pf + "lt_provisions"))
            s = _num(v.get(pf + "st_investments"))
            ls = (ls if ls is not None else (lease if mode == "inf" else 0.0))
            pr = (pr if pr is not None else (prov if mode == "inf" else 0.0))
            s = s if s is not None else (0.0 if mode == "inf" else sti)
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
    recs, avail_info = available(records, asof, track)
    lo, hi = G["valid_fy_days"]
    recs = [r for r in recs if r.get("days") is None or lo <= r["days"] <= hi]
    # A fiscal year counts only if it had its own annual filing (first filed within
    # 12 months of year end). Years known only from comparatives filed years later
    # (e.g. the first XBRL 20-F) lack full statements. Metadata rule, not a value rule.
    recs = [r for r in recs if r.get("filed") is not None and not pd.isna(r["filed"])
            and (r["filed"] - r["fy_end"]).days <= 365]
    recs = sorted(recs, key=lambda r: r["fy_end"])[-G["window_years"]:]
    res = {"n": len(recs), "indicators": {}, "years": [], "gates": {}, "flags": set(), "avail": avail_info,
           "currency": recs[-1]["currency"] if recs else None, "last_fy": recs[-1]["fy_end"] if recs else None,
           "template": recs[-1].get("template") if recs else None}
    if len(recs) < G["min_years"]:
        res["na_reason"] = f"fewer than {G['min_years']} fiscal years available ({len(recs)})"
        return res
    model = company.model
    for r in recs:
        res["flags"] |= set(r.get("flags", ()))
    if model in ("bank",):
        return _bank(recs, company, res, mode, reg)
    if model in ("insurer", "insurance_holding"):
        return _insurer(recs, company, res, mode)
    return _general(recs, company, res, mode, ttm)


def _general(recs, company, res, mode, ttm):
    ind = res["indicators"]
    lam = LAMBDA
    years = []
    prev = None
    tax_hist = []
    for i, r in enumerate(recs):
        v = r["v"]
        yv = year_values(r, prev, mode)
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
        nopat = ebit * (1 - t) if (ebit is not None and t is not None) else None
        roic = None
        if nopat is not None and yv["ic_avg"] is not None and yv["ao_avg"] is not None:
            denom = max(yv["ic_avg"], lam * yv["ao_avg"])
            if denom > 0:
                roic = min(max(nopat / denom, G["roic_year_clip"][0]), G["roic_year_clip"][1])
        roic_usd, ext = ppp_to_usd(roic, r["currency"], r["fy_end"])
        if ext:
            res["flags"].add("cpi_extrapolated")
        rev = _num(v.get("revenue"))
        gp = _num(v.get("gross_profit"))
        if gp is None and rev is not None and _num(v.get("cogs")) is not None:
            c = _num(v.get("cogs"))
            gp = rev + c if r["source"] == "CVM" else rev - c
        gpa = (gp / yv["ta_avg"]) if (gp is not None and yv["ta_avg"]) else None
        ni, cfo = _num(v.get("ni")), _num(v.get("cfo"))
        sbc, g_sbc = _optional(v, "sbc", mode, max(cfo or 0.0, 0.0), 0.0)
        capex_val = _num(v.get("capex"))
        capex_gap = capex_val is None
        if capex_gap:
            capex_val = (max(cfo or 0.0, 0.0) + 1.0) if mode == "inf" else 0.0
        accr = ((ni - (cfo - sbc)) / yv["ta_avg"]) if (None not in (ni, cfo) and yv["ta_avg"]) else None
        if g_sbc and mode == "inf":
            accr = None            # SBC unknown: accruals unbounded in the worst case -> gap
        fcf = (cfo - capex_val - sbc) if cfo is not None else None
        fcf_bounded = not ((capex_gap or g_sbc) and mode == "inf")
        da = _num(v.get("da"))
        if da is None:
            ppe = _num(v.get("ppe_net"))
            da = 0.0 if mode == "inf" else (ppe if ppe is not None else 0.1 * (yv["ta"] or 0.0))
        ei, g_ei = _optional(v, "equity_income", mode, max(ebit or 0.0, 0.0), 0.0)
        dr, g_dr = _optional(v, "dividends_received", mode, 0.0, max(ei, 0.0))
        ebitda = (ebit + da - ei + dr) if ebit is not None else None
        interest = _num(v.get("interest_paid"))
        interest = interest if interest is not None else _num(v.get("fin_expense"))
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
        years.append({
            "fy": r["fy_end"].strftime("%Y-%m-%d"), "nopat": nopat, "tax_rate": t, "roic": roic, "roic_usd": roic_usd,
            "gpa": gpa, "accruals": accr, "fcf": fcf, "ni": ni, "cfo": cfo, "rev": rev, "rev_real": rev_real,
            "nd": yv["nd"], "ebitda": ebitda, "ebit": ebit, "interest": interest, "ic_avg": yv["ic_avg"],
            "ao_avg": yv["ao_avg"], "ta": yv["ta"], "eq": yv["eq"], "cash": yv["cash"], "sti": yv["sti"],
            "st_debt": _num(v.get("st_debt")), "net_issuance": net_iss, "capex_gap": capex_gap, "fcf_bounded": fcf_bounded,
            "gaps": yv["gaps"] + (["sbc"] if g_sbc else []) + (["equity_income"] if g_ei else []) + (["dividends_received"] if g_dr else []),
            "infl_local": infl_local, "denominator": "lambda*AO" if (yv["ic_avg"] is not None and yv["ao_avg"] is not None and yv["ic_avg"] < lam * yv["ao_avg"]) else "IC",
        })
        prev = r
    res["years"] = years
    n = len(years)
    last = years[-1]
    cyc = company.cyclical

    # D1
    roic_series = [y["roic_usd"] for y in years]
    if any(x is None for x in roic_series):
        ind["roic"] = None
    else:
        ind["roic"], res["roic_blend"] = blend(roic_series, None, cyc)
    if company.no_cogs:
        ind["gpa"] = "inapplicable"
    else:
        gps = [y["gpa"] for y in years]
        ind["gpa"] = None if any(x is None for x in gps) else blend(gps, None, cyc)[0]
    # D2
    acc = [y["accruals"] for y in years[-min(3, n):]]
    ind["accruals"] = None if any(a is None for a in acc) else float(np.mean(acc))
    fcfs = [y["fcf"] for y in years]
    if any(f is None for f in fcfs):
        ind["fcf_consistency"] = None
    else:
        ind["fcf_consistency"] = jeffreys(sum(f > 0 for f in fcfs), n)
    # sums of FCF are unbounded below when capex/SBC is unknown: any such year -> gap
    s_fcf = sum(f for f in fcfs if f is not None) if (all(f is not None for f in fcfs) and all(y["fcf_bounded"] for y in years)) else None
    s_nopat = sum(y["nopat"] for y in years) if all(y["nopat"] is not None for y in years) else None
    if s_fcf is None or s_nopat is None:
        ind["fcf_nopat_10y"] = None
    else:
        ind["fcf_nopat_10y"] = -math.inf if s_nopat <= 0 else s_fcf / s_nopat
    # D3
    nd = last["nd"]
    if cyc:
        eb = [y["ebitda"] for y in years[-3:]]
        ebitda_lev = float(np.mean(eb)) if all(e is not None for e in eb) else None
    else:
        ebitda_lev = last["ebitda"]
    ta = last["ta"]
    if nd is None or ebitda_lev is None or ta is None:
        ind["nd_ebitda"] = None
    elif nd <= 0 or abs(nd) <= G["nd_materiality_assets"] * ta:
        ind["nd_ebitda"] = 0.0
    elif ebitda_lev <= 0:
        ind["nd_ebitda"] = math.inf
    else:
        ind["nd_ebitda"] = nd / ebitda_lev
    debt_gross = (last["nd"] + (last["cash"] or 0) + (last["sti"] or 0)) if last["nd"] is not None else None
    ebit, inte = last["ebit"], last["interest"]
    if ebit is None or debt_gross is None:
        ind["coverage"] = None
    elif debt_gross <= G["debt_materiality_assets"] * (ta or 0) or (inte is not None and ebit > 0 and inte <= G["interest_materiality_ebit"] * ebit):
        ind["coverage"] = math.inf
    elif inte is None:
        ind["coverage"] = None
    elif ebit <= 0:
        ind["coverage"] = 0.0
    else:
        ind["coverage"] = ebit / inte if inte > 0 else math.inf
    stdebt = last["st_debt"]
    liq_cash = (last["cash"] or 0.0) + (last["sti"] or 0.0) if last["cash"] is not None else None
    if liq_cash is None or last["cfo"] is None:
        refin = None
    elif stdebt is None:
        # unknown short-term debt: infinite only when the company has no debt at all
        refin = math.inf if (last["nd"] is not None and debt_gross is not None and debt_gross <= 0) else None
    elif stdebt <= 0:
        refin = math.inf
    else:
        refin = (liq_cash + last["cfo"]) / stdebt
    runway = None
    if last["fcf"] is not None and last["fcf"] < 0 and liq_cash is not None:
        runway = liq_cash / abs(last["fcf"])
    ind["liquidity"] = {"refinancing": refin, "runway": runway}
    # D4
    nis = [y["ni"] for y in years]
    if any(x is None for x in nis):
        ind["loss_freq"] = None
    else:
        ind["loss_freq"] = jeffreys(sum(x < 0 for x in nis), n)
    rs = [y["roic_usd"] for y in years]
    if any(x is None for x in rs):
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
        s_ic = sum(max(x, 0.0) for x in ics)
        ind["net_issuance"] = (sum(nets) / s_ic) if s_ic > 0 else (math.inf if sum(nets) > 0 else 0.0)

    # Gate inputs
    k5 = years[-min(5, n):]
    gi = res["gates"]
    gi["nd_ebitda"] = ind["nd_ebitda"]
    gi["coverage"] = ind["coverage"]
    gi["ebitda_le0_nd_pos"] = (ebitda_lev is not None and ebitda_lev <= 0 and nd is not None and nd > 0)
    gi["losses_5y"] = None if any(y["ni"] is None for y in k5) else sum(y["ni"] < 0 for y in k5)
    gi["sum_ni_5y"] = None if any(y["ni"] is None for y in k5) else sum(y["ni"] for y in k5)
    gi["loss_latest"] = None if last["ni"] is None else last["ni"] < 0
    gi["sum_cfo_5y"] = None if any(y["cfo"] is None for y in k5) else sum(y["cfo"] for y in k5)
    gi["sum_fcf_5y"] = None if any((y["fcf"] is None or not y["fcf_bounded"]) for y in k5) else sum(y["fcf"] for y in k5)
    gi["runway"] = runway
    gi["equity_negative_losses"] = (last["eq"] is not None and last["eq"] < 0 and
                                    all(y["ni"] is not None for y in years) and sum(y["ni"] for y in years) < 0)
    gi["equity_negative_buybacks"] = (last["eq"] is not None and last["eq"] < 0 and not gi["equity_negative_losses"])
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    gi["sum_ni_all"] = None if any(x is None for x in nis) else sum(nis)
    res["deterioration"] = _deterioration(years, n)
    res["roic_latest_usd"] = last["roic_usd"]
    return res


def _deterioration(years, n) -> dict:
    r = min(3, n // 2)
    p = min(5, n - r)
    out = {"flag": False, "reason": None}
    if r < 1 or p < 1:
        return out
    rec = [y["roic_usd"] for y in years[-r:]]
    pri = [y["roic_usd"] for y in years[-(r + p):-r]]
    if None not in rec and None not in pri:
        mr, mp = median(rec), median(pri)
        if mp > 0 and mr < G["deterioration"]["ratio"] * mp and (mp - mr) >= G["deterioration"]["min_drop"]:
            out = {"flag": True, "reason": f"ROIC median {mr:.1%} (last {r}y) vs {mp:.1%} (prior {p}y)"}
    def lev(y):
        if y["nd"] is None or y["ebitda"] is None:
            return None
        if y["nd"] <= 0:
            return 0.0
        return math.inf if y["ebitda"] <= 0 else y["nd"] / y["ebitda"]
    a, b = lev(years[-1]), lev(years[-1 - r]) if n > r else None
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


def _bank(recs, company, res, mode, reg):
    ind = res["indicators"]
    n = len(recs)
    roes = _roe_series(recs, mode)
    if any(x[0] == "neg_equity" for x in roes[-1:]):
        res["gates"]["equity_nonpositive"] = True
    usd = [x[1] for x in roes]
    nis = [x[2] for x in roes]
    if any(x is None for x in usd):
        ind["roe"] = None
    else:
        ind["roe"], res["roe_blend"] = blend(usd, None, False)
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
    if cap and cap.get("cet1") is not None and cap.get("requirement") is not None:
        ind["capital_buffer"] = cap["cet1"] - cap["requirement"]
        res["capital"] = cap
    elif src == "SEC" and _num(last.get("tier1_ratio")) is not None and _num(last.get("tier1_required")) is not None:
        ind["capital_buffer"] = _num(last.get("tier1_ratio")) - _num(last.get("tier1_required"))
        res["capital"] = {"tier1": _num(last.get("tier1_ratio")), "requirement": _num(last.get("tier1_required")),
                          "source": "SEC XBRL Tier 1 (substitute for CET1)", "cet1": None}
        res["flags"].add("capital_tier1_substitute")
    else:
        ind["capital_buffer"] = None
    npl = (reg or {}).get("npl")
    if npl and npl.get("npl_eh") is not None:
        ind["npl"] = npl["npl_eh"]
    elif src == "SEC" and _num(last.get("nonaccrual")) is not None and _num(last.get("loans")):
        ind["npl"] = _num(last.get("nonaccrual")) / _num(last.get("loans"))
    else:
        ind["npl"] = None
    _stability(res, ind, usd, nis, n, "roe_rel_drawdown")
    gi = res["gates"]
    gi["capital"] = res.get("capital")
    gi["equity_assets"] = ind["equity_assets"]
    k5 = nis[-min(5, n):]
    gi["losses_5y"] = None if any(x is None for x in k5) else sum(x < 0 for x in k5)
    gi["sum_ni_5y"] = None if any(x is None for x in k5) else sum(k5)
    gi["loss_latest"] = None if nis[-1] is None else nis[-1] < 0
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    res["years"] = [{"fy": r["fy_end"].strftime("%Y-%m-%d"), "roe": x[0] if x[0] != "neg_equity" else None,
                     "roe_usd": x[1], "ni": x[2]} for r, x in zip(recs, roes)]
    res["roe_latest_usd"] = usd[-1]
    res["deterioration"] = _deterioration([{"roic_usd": y["roe_usd"], "nd": None, "ebitda": None, "fy": y["fy"]} for y in res["years"]], n)
    return res


def _insurer(recs, company, res, mode):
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
    if any(x is None for x in usd):
        ind["roe"] = None
    else:
        ind["roe"], res["roe_blend"] = blend(usd, None, False)
    last = adj_recs[-1]["v"]
    eq, ta = _num(last.get("equity_total")), _num(last.get("total_assets"))
    if company.model == "insurer":
        pe = _num(last.get("premiums_earned"))
        cl, ac, ou = _num(last.get("claims")), _num(last.get("acquisition_costs")), _num(last.get("other_underwriting"))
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
    gi["loss_latest"] = None if nis[-1] is None else nis[-1] < 0
    gi["all_losses_10y"] = None if any(x is None for x in nis) else sum(x < 0 for x in nis)
    gi["equity_negative_losses"] = (eq is not None and eq < 0 and gi["sum_ni_5y"] is not None and gi["sum_ni_5y"] < 0)
    res["years"] = [{"fy": r["fy_end"].strftime("%Y-%m-%d"), "roe": x[0] if x[0] != "neg_equity" else None,
                     "roe_usd": x[1], "ni": x[2]} for r, x in zip(adj_recs, roes)]
    res["roe_latest_usd"] = usd[-1]
    res["deterioration"] = _deterioration([{"roic_usd": y["roe_usd"], "nd": None, "ebitda": None, "fy": y["fy"]} for y in res["years"]], n)
    return res
