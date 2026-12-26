"""Scores, caps (gates), requirements, confidence and N/A (sections 5.6-6)."""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

from .config import methodology

M = methodology()
G = M["general"]
GC = M["gates_common"]
RC = M["requirements_common"]

CORE = {"general": ("roic", "nd_ebitda"), "utility": ("roic", "nd_ebitda"), "bank": ("roe", "capital_buffer"),
        "insurer": ("roe", None), "insurance_holding": ("roe", "holding_leverage")}


def round_half_up(x: float, nd: int = 1) -> float:
    q = Decimal(1).scaleb(-nd)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


def interp(x: float, anchors: List[List[float]]) -> float:
    xs = [a[0] for a in anchors]
    ps = [a[1] for a in anchors]
    if x is None:
        raise ValueError
    if x == math.inf:
        return ps[-1]
    if x == -math.inf:
        return ps[0]
    if x <= xs[0]:
        return ps[0]
    if x >= xs[-1]:
        return ps[-1]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            x0, x1, p0, p1 = xs[i - 1], xs[i], ps[i - 1], ps[i]
            return p0 + (p1 - p0) * (x - x0) / (x1 - x0)
    return ps[-1]


def model_spec(company) -> dict:
    spec = M["models"][company.model]
    dims = spec["dimensions"]
    anchors = dict(spec.get("anchors", {}))
    if spec.get("anchors_inherit"):
        base = M["models"][spec["anchors_inherit"]]["anchors"]
        anchors = {**base, **anchors}
    variant = None
    if company.variant and company.variant in spec.get("variants", {}):
        variant = spec["variants"][company.variant]
        dims = variant["dimensions"]
        anchors = {**anchors, **variant.get("anchors", {})}
    dims = {d: {"weight": x["weight"], "indicators": dict(x["indicators"])} for d, x in dims.items()}
    if company.model == "general" and company.no_cogs and "gpa" in dims["D1"]["indicators"]:
        w = dims["D1"]["indicators"].pop("gpa")
        if "roic" in dims["D1"]["indicators"]:
            dims["D1"]["indicators"]["roic"] += w      # declared inapplicability: weight to ROIC (plan section 4)
        elif not dims["D1"]["indicators"]:
            dims.pop("D1")
    return {"dims": dims, "anchors": anchors, "gates": spec.get("gates", {}), "requirements": spec.get("requirements", {}),
            "confidence_cap": spec.get("confidence_cap")}


def indicator_points(name: str, value, anchors: dict) -> Optional[float]:
    if value is None:
        return None
    if value == "inapplicable":
        return "inapplicable"
    if name == "liquidity":
        refin = value.get("refinancing")
        if refin is None:
            return None
        p = interp(refin, anchors["refinancing"])
        if value.get("runway") is not None:
            p = min(p, interp(value["runway"], anchors["runway"]))
        return p
    if name not in anchors:
        return None
    return interp(value, anchors[name])


def score(company, met_inf: dict, met_sup: dict, external: dict) -> dict:
    """Combine indicators into S_inf / S_sup, apply caps and requirements."""
    spec = model_spec(company)
    out = {"model": company.model, "variant": company.variant, "n_years": met_inf.get("n", 0),
           "currency": met_inf.get("currency"), "last_fy": str(met_inf.get("last_fy"))[:10] if met_inf.get("last_fy") is not None else None}
    if met_inf.get("na_reason"):
        out.update({"rating": "N/A", "na_reason": met_inf["na_reason"]})
        return out
    dims_out, s_inf, s_sup, wsum = {}, 0.0, 0.0, 0.0
    total_w, obs_w = 0.0, 0.0
    gap_dims = set()
    points = {}
    for d, dspec in spec["dims"].items():
        di, ds, dw = 0.0, 0.0, 0.0
        for ind_name, w in dspec["indicators"].items():
            p_inf = indicator_points(ind_name, met_inf["indicators"].get(ind_name), spec["anchors"])
            p_sup = indicator_points(ind_name, met_sup["indicators"].get(ind_name), spec["anchors"])
            if p_inf == "inapplicable":
                continue
            total_w += w * dspec["weight"]
            if p_inf is None:
                gap_dims.add(d)
                pi, ps = 0.0, (100.0 if p_sup is None else p_sup)
            else:
                obs_w += w * dspec["weight"]
                pi, ps = p_inf, (p_sup if p_sup is not None else 100.0)
            points[ind_name] = {"value": met_inf["indicators"].get(ind_name), "points_inf": None if p_inf is None else round(pi, 1),
                                "points_sup": round(ps, 1), "weight": w, "dimension": d}
            di += w * pi
            ds += w * ps
            dw += w
        if dw == 0:
            continue
        dims_out[d] = {"inf": di / dw, "sup": ds / dw, "weight": dspec["weight"]}
        s_inf += dspec["weight"] * di / dw
        s_sup += dspec["weight"] * ds / dw
        wsum += dspec["weight"]
    s_inf /= wsum
    s_sup /= wsum
    coverage = obs_w / total_w if total_w else 0.0
    out.update({"s_inf": round(s_inf, 2), "s_sup": round(s_sup, 2), "coverage": round(coverage, 3),
                "dimensions": {d: {"inf": round(x["inf"], 1), "sup": round(x["sup"], 1), "weight": x["weight"]} for d, x in dims_out.items()},
                "indicators": points})
    core = CORE.get(company.model, ("roic", "nd_ebitda"))
    missing_core = [c for c in core if c and met_inf["indicators"].get(c) is None]
    if coverage < G["coverage_na_threshold"] or missing_core:
        out["rating"] = "N/A"
        out["na_reason"] = ("core indicator missing: " + ", ".join(missing_core)) if missing_core else f"coverage {coverage:.0%} < 70%"
        return out

    caps, cap_reasons = [], []
    g = met_inf["gates"]
    mg = spec["gates"]

    def cap(level, reason):
        caps.append(level)
        cap_reasons.append(f"{reason} (max {level}★)")

    if company.model in ("general", "utility"):
        nd, cov = g.get("nd_ebitda"), g.get("coverage")
        if nd is None or cov is None:
            cap(2, "solvency inputs unavailable (T1 assumed)")
        else:
            if nd > mg["t1_nd_ebitda"] or cov < mg["t1_coverage"] or g.get("ebitda_le0_nd_pos"):
                cap(2, f"T1 critical solvency (ND/EBITDA {nd:.1f}x, coverage {cov:.1f}x)")
            elif nd > mg["t2_nd_ebitda"] or cov < mg["t2_coverage"]:
                cap(3, f"T2 fragile solvency (ND/EBITDA {nd:.1f}x, coverage {cov:.1f}x)")
        if g.get("sum_cfo_5y") is None:
            cap(1, "T4 operating cash flow unavailable (assumed)")
        elif g["sum_cfo_5y"] <= 0:
            cap(1, "T4 cumulative operating cash flow <= 0")
        sf = g.get("sum_fcf_5y")
        if sf is None:
            cap(2, "T4b free cash flow unavailable (assumed)")
        elif sf < 0 and (g.get("runway") is None or g["runway"] < GC["t4b_runway_years"]):
            cap(2, "T4b cash burn with short runway")
        if g.get("equity_negative_losses"):
            cap(1, "T5 negative equity from accumulated losses")
    if company.model == "bank":
        capd = g.get("capital") or {}
        ratio = capd.get("cet1") if capd.get("cet1") is not None else capd.get("tier1")
        req = capd.get("requirement")
        if ratio is None or req is None:
            cap(1, "capital adequacy unavailable (assumed)")
        else:
            minimum = 0.045 if capd.get("cet1") is not None else 0.06
            if ratio < minimum:
                cap(1, f"capital {ratio:.1%} below regulatory minimum")
            elif ratio < req:
                cap(2, f"capital {ratio:.1%} below requirement {req:.1%}")
            elif ratio < req + mg["capital_req_margin"]:
                cap(3, f"capital buffer {ratio - req:.1%} < 1.5pp")
        ea = g.get("equity_assets")
        if ea is None:
            cap(2, "equity/assets unavailable (assumed)")
        elif ea < mg["equity_assets_2"]:
            cap(2, f"equity/assets {ea:.1%} < 3%")
        elif ea < mg["equity_assets_3"]:
            cap(3, f"equity/assets {ea:.1%} < 5%")
        if g.get("equity_nonpositive"):
            cap(1, "non-positive equity")
    if company.model in ("insurer", "insurance_holding") and g.get("equity_negative_losses"):
        cap(1, "T5 negative equity from accumulated losses")
    # losses (all models)
    l5, s5 = g.get("losses_5y"), g.get("sum_ni_5y")
    if l5 is None or s5 is None:
        cap(2, "T3 net income history unavailable (assumed)")
    elif l5 >= GC["t3_losses"] or s5 <= 0:
        cap(2, f"T3 recurring losses ({l5} in 5y, sum {'<=0' if s5 <= 0 else '>0'})")
    if g.get("loss_latest") is None:
        cap(3, "T3b latest result unavailable (assumed)")
    elif g["loss_latest"]:
        cap(3, "T3b loss in the latest fiscal year")
    # audit / issuer status (external)
    aud = external.get("audit")
    if aud == "adverse":
        cap(1, "T6 adverse opinion / disclaimer")
    elif aud == "qualified":
        cap(2, "T6 qualified audit opinion")
    elif aud == "missing":
        cap(1, "T6 audit report unavailable (assumed)")
    if external.get("distress"):
        cap(1, f"T7 {external['distress']}")
    det = met_inf.get("deterioration", {})
    if det.get("flag"):
        cap(M["general"]["deterioration"]["cap"], f"T8 deterioration: {det.get('reason')}")
    cap_level = min(caps) if caps else 5

    s_r = round_half_up(s_inf, 1)
    cuts = G["star_cuts"]
    base = 5 if s_r >= cuts["5"] else 4 if s_r >= cuts["4"] else 3 if s_r >= cuts["3"] else 2 if s_r >= cuts["2"] else 1
    level_key = "roic" if company.model in ("general", "utility") else "roe"
    lvl = met_inf["indicators"].get(level_key)
    n = met_inf.get("n", 0)
    dmin = min((x["inf"] for x in dims_out.values()), default=0.0)
    req_ok = {}
    r5 = spec["requirements"].get("5", {})
    r4 = spec["requirements"].get("4", {})
    req_ok[5] = (s_r >= cuts["5"] and lvl is not None and lvl >= r5.get(level_key, 9) and g.get("all_losses_10y") == 0
                 and n >= RC["5"]["min_years"] and dmin >= RC["5"]["min_dimension"] and coverage >= RC["5"]["min_coverage"]
                 and not (gap_dims & set(RC["5"]["no_gap_dims"])) and cap_level == 5)
    req_ok[4] = (s_r >= cuts["4"] and lvl is not None and lvl >= r4.get(level_key, 9) and l5 is not None and l5 <= RC["4"]["max_losses_5y"]
                 and dmin >= RC["4"]["min_dimension"] and coverage >= RC["4"]["min_coverage"])
    if company.model == "bank":
        req_ok[3] = s_r >= cuts["3"] and s5 is not None and s5 > 0
    else:
        req_ok[3] = s_r >= cuts["3"] and s5 is not None and s5 > 0 and (g.get("sum_cfo_5y") is None or g["sum_cfo_5y"] > 0) \
            if company.model in ("insurer", "insurance_holding") else (s_r >= cuts["3"] and s5 is not None and s5 > 0 and (g.get("sum_cfo_5y") or 0) > 0)
    req_ok[2] = s_r >= cuts["2"]
    req_level = next((k for k in (5, 4, 3, 2) if req_ok[k]), 1)
    stars = min(base, cap_level, req_level)
    short_history = (n < RC["5"]["min_years"] and min(base, cap_level) == 5)
    # confidence
    conf_rank = {"High": 3, "Medium": 2, "Low": 1}
    flags = met_inf.get("flags", set())
    c = "High" if (n >= 8 and coverage >= 0.90) else "Medium" if (n >= 5 and coverage >= 0.80) else "Low"
    if any(f in flags for f in ("taxonomy_switch",)):
        c = "Low"
    if external.get("annual_only") and conf_rank[c] > 2:
        c = "Medium"
    if spec.get("confidence_cap") and conf_rank[c] > conf_rank[spec["confidence_cap"]]:
        c = spec["confidence_cap"]
    if "capital_tier1_substitute" in flags and conf_rank[c] > 2:
        c = "Medium"
    nearest = min(cuts.values(), key=lambda k: abs(k - s_r))
    out.update({
        "rating": stars, "s_r": s_r, "base_star": base, "cap_level": cap_level, "caps": cap_reasons,
        "requirement_level": req_level, "requirements": {str(k): v for k, v in req_ok.items()},
        "confidence": c, "near_threshold": abs(s_r - nearest) < G["near_threshold_points"],
        "short_history": short_history, "deterioration": det, "level_metric": {level_key: lvl},
    })
    return out
