"""Deterioration outcomes (v1.1 plan section 7).

The "truth" is computed once per company from restated records with the v1.0 spec on pipeline
1.1, so every ladder rung (L1-L5) is evaluated against identical outcomes.

E_v1.0 (A11.6b) is recomputed with the original definition. The v1.1 taxonomy adds families
F1-F5 with severities 1-3 and the primary outcome "relevant adverse event".
"""
from __future__ import annotations

import math
from statistics import median
from typing import Dict, List, Optional

import pandas as pd

from .config import load_spec

V10 = load_spec("methodology_v1.json")
EV = load_spec("methodology_v1_1.json")["events_v11"]
T1 = {"general": (5.0, 1.5), "utility": (7.0, 1.2)}


def fy_table(mi: dict, recs: List[dict]) -> Dict[pd.Timestamp, dict]:
    """Per fiscal year quantities used by the outcomes (from compute() years + raw fields)."""
    years = {pd.Timestamp(y["fy"]): y for y in mi.get("years", [])}
    out = {}
    for r in recs:
        v = r["v"]
        y = years.get(r["fy_end"], {})
        num = lambda k: (float(v[k]) if v.get(k) is not None else None)
        out[r["fy_end"]] = {
            "ni": num("ni"), "div": num("dividends_paid"), "iss": num("issuance"), "iss_ex": num("issuance_ex_plans"),
            "acq": num("acquisitions"), "bb": num("buybacks"), "eq": num("equity_total"), "ta": num("total_assets"),
            "cfo": num("cfo"), "roic": y.get("roic_usd", y.get("roe_usd")), "nd": y.get("nd"), "ebitda": y.get("ebitda"),
            "ebit": y.get("ebit"), "interest": y.get("interest"), "rev_real": y.get("rev_real"),
        }
    return out


def _lev(x):
    nd, eb = x.get("nd"), x.get("ebitda")
    if nd is None or eb is None:
        return None
    if nd <= 0:
        return 0.0
    return math.inf if eb <= 0 else nd / eb


def _cov(x):
    eb, it, nd = x.get("ebit"), x.get("interest"), x.get("nd")
    if eb is None or it is None:
        return None
    if it <= 0:
        return math.inf
    return eb / it


def outcomes(fy: Dict[pd.Timestamp, dict], t_end: pd.Timestamp, D: pd.Timestamp, distress: List[pd.Timestamp],
             d204: List[pd.Timestamp], base_model: str) -> dict:
    ends = sorted(fy)
    fut = [e for e in ends if t_end < e <= t_end + pd.DateOffset(years=3, days=30)]
    past = [e for e in ends if e <= t_end][-5:]
    prev = fy.get(t_end, {})
    # ---------------- E_v1.0 (A11.6b), unchanged definition
    ev = []
    nis = [fy[e]["ni"] for e in fut]
    if sum(1 for x in nis if x is not None and x < 0) >= 2:
        ev.append("losses")
    for e in fut:
        nd, eb = fy[e]["nd"], fy[e]["ebitda"]
        if nd is not None and eb is not None and nd > 0 and (eb <= 0 or nd / eb > V10["validation"]["event_nd_ebitda"]):
            ev.append("leverage")
            break
    if prev.get("div") and prev["div"] > 0 and any(fy[e]["div"] is not None and fy[e]["div"] == 0 for e in fut):
        ev.append("dividend_cut")
    last_eq = prev.get("eq")
    for e in fut:
        iss = fy[e]["iss"]
        if iss is not None and last_eq and last_eq > 0 and iss / last_eq > V10["validation"]["event_issuance_equity"]:
            ev.append("dilution")
            break
        last_eq = fy[e]["eq"] or last_eq
    in_win = lambda ds: [d for d in ds if D < d <= D + pd.DateOffset(years=3)]
    if in_win(distress):
        ev.append("distress")
    observed = len(fut) >= 3 or bool(ev)
    roics = [fy[e]["roic"] for e in ends if t_end < e <= t_end + pd.DateOffset(years=5, days=30)]
    roics = [x for x in roics if x is not None]
    out = {"event": bool(ev), "event_types": ",".join(sorted(set(ev))), "observed": observed, "n_future": len(fut),
           "roic5": median(roics) if len(roics) >= 3 else None, "roic5_n": len(roics)}
    # ---------------- v1.1 families
    f1 = 3 if in_win(distress) else (2 if in_win(d204) else 0)
    # F2 recurring losses
    f2 = 0
    if sum(1 for x in nis if x is not None and x < 0) >= 2:
        loss = -sum(x for x in nis if x is not None and x < 0)
        eq0 = prev.get("eq")
        neg_eq = any((fy[e]["eq"] is not None and fy[e]["eq"] <= 0) for e in fut)
        if neg_eq or (eq0 is not None and eq0 > 0 and loss / eq0 > EV["F2"]["s3_loss_equity"]) or (eq0 is not None and eq0 <= 0):
            f2 = 3
        elif eq0 and loss / eq0 > EV["F2"]["s2_loss_equity"]:
            f2 = 2
        else:
            f2 = 1
    # F3 solvency stress (model's T1 thresholds)
    t1_nd, t1_cov = T1.get(base_model if base_model in T1 else "general", T1["general"])
    f3 = 0
    if base_model == "bank":
        ratios = [(fy[e]["eq"] / fy[e]["ta"]) for e in fut if fy[e]["eq"] is not None and fy[e]["ta"]]
        if any(fy[e]["eq"] is not None and fy[e]["eq"] <= 0 for e in fut):
            f3 = 3
        elif any(r < 0.03 for r in ratios):
            f3 = 2
    else:
        breach, cov_below_1 = 0, False
        for e in fut:
            lv, cv = _lev(fy[e]), _cov(fy[e])
            hit = (lv is not None and lv > t1_nd) or (cv is not None and fy[e]["nd"] is not None and fy[e]["nd"] > 0 and cv < t1_cov)
            breach += bool(hit)
            cov_below_1 |= bool(cv is not None and fy[e]["nd"] is not None and fy[e]["nd"] > 0 and cv < 1.0)
        if breach:
            neg_eq = any(fy[e]["eq"] is not None and fy[e]["eq"] <= 0 for e in fut)
            f3 = 3 if (f1 or neg_eq) else (2 if (breach >= 2 or cov_below_1) else 1)
    # F4 structural deterioration
    f4 = 0
    pr = [fy[e]["roic"] for e in past if fy[e]["roic"] is not None]
    fr = [fy[e]["roic"] for e in fut if fy[e]["roic"] is not None]
    if len(pr) >= 2 and len(fr) >= 2:
        mp, mf = median(pr), median(fr)
        if mp > 0 and mf < 0.6 * mp and (mp - mf) >= 0.05:
            f4 = 3 if mf < 0 else (2 if (mp - mf) / mp > EV["F4"]["s2_drop"] else 1)
    peak = max((fy[e]["rev_real"] for e in past if fy[e]["rev_real"] is not None), default=None)
    if peak:
        drops = [1 - fy[e]["rev_real"] / peak for e in fut if fy[e]["rev_real"] is not None]
        if drops and max(drops) >= 0.25:
            f4 = max(f4, 2 if max(drops) >= 0.40 else 1)
    # F5 possibly legitimate decisions
    f5_events = []
    stress = any((fy[e]["ni"] is not None and fy[e]["ni"] < 0) or (fy[e]["cfo"] is not None and fy[e]["cfo"] < 0) for e in fut) or f3 > 0
    if prev.get("div") and prev["div"] > 0 and any(fy[e]["div"] is not None and fy[e]["div"] == 0 for e in fut):
        f5_events.append("dividend_cut")
    last_eq = prev.get("eq")
    acq_big = False
    for e in fut:
        iss = fy[e]["iss_ex"] if fy[e]["iss_ex"] is not None else fy[e]["iss"]
        base = last_eq if (last_eq and last_eq > 0) else None
        if iss is None:
            last_eq = fy[e]["eq"] or last_eq
            continue
        thr = (iss / base > 0.20) if base else bool(fy[e]["ta"] and iss / fy[e]["ta"] > 0.10)
        if thr:
            f5_events.append("issuance")
            acq = (fy[e]["acq"] or 0.0)
            nxt = [x for x in fut if x > e][:1]
            acq += sum(fy[x]["acq"] or 0.0 for x in nxt)
            acq_big |= acq >= 0.5 * iss
            break
        last_eq = fy[e]["eq"] or last_eq
    l0 = _lev(prev)
    lvs = [_lev(fy[e]) for e in fut]
    if l0 is not None and any(x is not None and math.isfinite(x) and x - l0 >= 1.5 for x in lvs):
        f5_events.append("leverage_up")
        dnd = max(((fy[e]["nd"] or 0) - (prev.get("nd") or 0)) for e in fut)
        acq = sum((fy[e]["acq"] or 0.0) for e in fut)
        bb = sum((fy[e]["bb"] or 0.0) for e in fut)
        acq_big |= dnd > 0 and (acq + bb) >= 0.5 * dnd
    f5_class = None
    if f5_events:
        f5_class = "stress" if stress else ("explained" if acq_big else "unexplained")
    adverse = bool(f1 or f2 >= 2 or f3 >= 2 or f4 >= 2)
    out.update({"F1": f1, "F2": f2, "F3": f3, "F4": f4, "F5": ",".join(f5_events), "F5_class": f5_class,
                "adverse": adverse, "observed11": len(fut) >= 3 or adverse or bool(f1)})
    return out
