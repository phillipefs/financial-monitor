"""Scores, caps (gates), requirements, confidence and N/A (sections 5.6-6)."""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

from .spec import get as methodology

M = methodology()
G = M["general"]
GC = M["gates_common"]
RC = M["requirements_common"]

CORE = {"general": ("roic", "nd_ebitda"), "utility": ("roic", "nd_ebitda"), "bank": ("roe", "capital_buffer"),
        "insurer": ("roe", None), "insurance_holding": ("roe", "holding_leverage"),
        "rental": ("roic", "nd_ebitda"), "homebuilder": ("roic", "nd_ebitda")}

VARIANT_CORE = {"holding_nocap": ("roe", "equity_assets"), "broker": ("roe", "net_capital_coverage")}   # v1.2 P4 / P5


def feat(name: str) -> bool:
    f = M.get("features") or {}
    if name in ("H1", "H2", "H3"):
        return name in (f.get("harmonization") or [])
    return bool(f.get(name))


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
    if "inherit" in spec:            # v1.1 sector models reuse the parent's weights, anchors and gates
        spec = M["models"][spec["inherit"]]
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
    if company.model in ("general", "rental", "homebuilder") and company.no_cogs and "gpa" in dims["D1"]["indicators"]:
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
        observed = 0.0
        for ind_name, w in dspec["indicators"].items():
            p_inf = indicator_points(ind_name, met_inf["indicators"].get(ind_name), spec["anchors"])
            p_sup = indicator_points(ind_name, met_sup["indicators"].get(ind_name), spec["anchors"])
            if p_inf == "inapplicable":
                continue
            if p_inf is None:
                gap_dims.add(d)
                pi, ps = 0.0, (100.0 if p_sup is None else p_sup)
            else:
                observed += w
                pi, ps = p_inf, (p_sup if p_sup is not None else 100.0)
            points[ind_name] = {"value": met_inf["indicators"].get(ind_name), "points_inf": None if p_inf is None else round(pi, 1),
                                "points_sup": round(ps, 1), "weight": w, "dimension": d}
            di += w * pi
            ds += w * ps
            dw += w
        if dw == 0:
            continue
        obs_w += dspec["weight"] * observed / dw
        total_w += dspec["weight"]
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
    if company.model == "bank" and company.variant in VARIANT_CORE:
        core = VARIANT_CORE[company.variant]
    missing_core = [c for c in core if c and met_inf["indicators"].get(c) is None]
    if coverage < G["coverage_na_threshold"] or missing_core:
        out["rating"] = "N/A"
        out["na_reason"] = ("core indicator missing: " + ", ".join(missing_core)) if missing_core else f"coverage {coverage:.0%} < 70%"
        return out

    g_inf, g_sup = met_inf["gates"], met_sup["gates"]
    if feat("t4b_advisory") and "t4b" in met_inf:
        low, high = _funding_condition(g_inf), _funding_condition(g_sup)
        if low is True and high is True:
            out["funding_alert"] = "funding"
        elif low is not False or high is not False:
            out["funding_alert"] = "insufficient_data"
    caps_inf = _caps(company, spec, g_inf, external, met_inf, best=False)
    caps_sup = _caps(company, spec, g_sup, external, met_sup, best=True)
    sup_codes = {c[1] for c in caps_sup}
    limiters = []
    for level, code, reason in caps_inf:
        kind = "risk" if code in sup_codes else "data"
        limiters.append({"level": level, "code": code, "kind": kind, "reason": reason})
    cap_level = min((c[0] for c in caps_inf), default=5)
    cap_level_sup = min((c[0] for c in caps_sup), default=5)
    cap_reasons = [f"{l['reason']} (max {l['level']}★{'' if l['kind'] == 'risk' else ', data'})" for l in limiters]

    cuts = G["star_cuts"]
    star_of = lambda x: 5 if x >= cuts["5"] else 4 if x >= cuts["4"] else 3 if x >= cuts["3"] else 2 if x >= cuts["2"] else 1
    s_r = round_half_up(s_inf, 1)
    base = star_of(s_r)
    s_r_sup = round_half_up(s_sup, 1)
    base_sup = star_of(s_r_sup)
    level_key = "roic" if company.model in ("general", "utility", "rental", "homebuilder") else "roe"
    n = met_inf.get("n", 0)
    dmin = min((x["inf"] for x in dims_out.values()), default=0.0)
    dmin_sup = min((x["sup"] for x in dims_out.values()), default=0.0)
    req_inf = _requirements(company, spec, s_r, met_inf["indicators"].get(level_key), g_inf, n, dmin, coverage, gap_dims, cap_level, level_key, best=False)
    req_sup = _requirements(company, spec, s_r_sup, met_sup["indicators"].get(level_key), g_sup, n, dmin_sup, 1.0, set(), cap_level_sup, level_key, best=True)
    req_level = next((k for k in (5, 4, 3, 2) if req_inf[k]), 1)
    req_level_sup = next((k for k in (5, 4, 3, 2) if req_sup[k]), 1)
    if met_inf.get("ipo_two_years"):
        # v1.2 P6: two audited fiscal years + TTM; history cap on both ends (not a data gap)
        ipo_cap = M.get("v1_2", {}).get("P6_ipo", {}).get("cap", 3)
        cap_level, cap_level_sup = min(cap_level, ipo_cap), min(cap_level_sup, ipo_cap)
        limiters.append({"level": ipo_cap, "code": "IPO", "kind": "history",
                         "reason": f"two fiscal years + TTM (recent listing): capped at {ipo_cap}★"})
    stars = min(base, cap_level, req_level)
    stars_max = max(stars, min(base_sup, cap_level_sup, req_level_sup))
    if base < stars_max:
        limiters.append({"level": base, "code": "score", "kind": "data", "reason": f"S_inf {s_r} (S_sup {s_r_sup}): unknown indicators scored 0"})
    if req_level < min(base, cap_level):
        target = req_level + 1
        required = spec["requirements"].get(str(target), {})
        reasons = []
        if target in (4, 5):
            threshold = required.get(level_key)
            actual = met_inf["indicators"].get(level_key)
            if threshold is not None and (actual is None or actual < threshold):
                reasons.append(f"{level_key.upper()} below {threshold:.1%} or unavailable")
            if dmin < RC[str(target)]["min_dimension"]:
                reasons.append(f"lowest dimension {dmin:.1f} below {RC[str(target)]['min_dimension']}")
            if coverage < RC[str(target)]["min_coverage"]:
                reasons.append(f"coverage below {RC[str(target)]['min_coverage']:.0%}")
            if target == 5 and (g_inf.get("all_losses_10y") != 0 or n < RC["5"]["min_years"] or gap_dims & set(RC["5"]["no_gap_dims"])):
                reasons.append("loss-free history, minimum history or core-dimension completeness not met")
            if target == 4 and (g_inf.get("losses_5y") is None or g_inf["losses_5y"] > RC["4"]["max_losses_5y"]):
                reasons.append("too many losses or incomplete five-year profit history")
        elif target == 3:
            reasons.append("cumulative earnings or applicable operating cash flow not positive or incomplete")
        limiters.append({"level": req_level, "code": "requirements", "kind": "data" if req_level_sup > req_level else "risk",
                         "reason": f"Requirements for {target}★ not met" + (": " + "; ".join(reasons) if reasons else "")})
    short_history = (n < RC["5"]["min_years"] and min(base, cap_level) == 5)
    if short_history:
        limiters.append({"level": 4, "code": "history", "kind": "history", "reason": f"{n} fiscal years < 5 required for 5★"})
    gap = stars_max - stars
    if gap == 0:
        display = f"{stars}★"
    elif gap == 1:
        display = f"{stars}★ · data-limited"
    else:
        display = f"Indeterminate ({stars}–{stars_max}★)"
    # confidence (v1.0 rule) + v1.1 reasons
    conf_rank = {"High": 3, "Medium": 2, "Low": 1}
    rank_conf = {3: "High", 2: "Medium", 1: "Low"}
    flags = met_inf.get("flags", set())
    c = "High" if (n >= 8 and coverage >= 0.90) else "Medium" if (n >= 5 and coverage >= 0.80) else "Low"
    reasons = []
    if n < 8:
        reasons.append(f"{n} fiscal years")
    if coverage < 0.90:
        reasons.append(f"coverage {coverage:.0%}")
    if any(f in flags for f in ("taxonomy_switch",)):
        c = "Low"
        reasons.append("taxonomy switch")
    if external.get("annual_only") and conf_rank[c] > 2:
        c = "Medium"
    if external.get("annual_only"):
        reasons.append("annual filings only (no quarterly XBRL)")
    if spec.get("confidence_cap") and conf_rank[c] > conf_rank[spec["confidence_cap"]]:
        c = spec["confidence_cap"]
        reasons.append(f"model cap {spec['confidence_cap']}")
    if "capital_tier1_substitute" in flags and conf_rank[c] > 2:
        c = "Medium"
    bounded = met_inf.get("bounded") or set()
    if bounded and feat("provable_bounds"):
        c = rank_conf[max(1, conf_rank[c] - 1)]
        reasons.append("provable bound used: " + ", ".join(sorted(bounded)))
    if feat("v12"):
        # v1.2: labelled substitutes lower confidence one level (P1 interest proxy, P3 carried TTM balances,
        # P6 two-year history) and are listed
        subs = sorted({f for f in flags if f.startswith(("interest_proxy_", "ttm_carry_forward_")) or f == "ipo_two_years"})
        if subs:
            c = rank_conf[max(1, conf_rank[c] - 1)]
            reasons.append("v1.2 substitutes: " + ", ".join(subs))
    if met_inf.get("integrity"):
        c = "Low"
        reasons.append(f"{len(met_inf['integrity'])} integrity check(s) flagged")
    if "ttm_gap" in flags:
        reasons.append("TTM required but incomplete")
    if "ebit_derived" in flags or "interest_net_lower_bound" in flags or "pretax_derived" in flags:
        reasons.append("derived/approximate fields: " + ", ".join(sorted(f for f in flags if f in ("ebit_derived", "interest_net_lower_bound", "pretax_derived"))))
    if feat("confidence_v111"):
        # v1.1.1: confidence cannot exceed what the determination allows. The v1.0 rule only looked at history and
        # coverage, and coverage counts bounded indicators and presumed gates as observed, so an 'Indeterminate'
        # rating could show High confidence.
        def cap_to(level, why):
            nonlocal c
            if conf_rank[c] > conf_rank[level]:
                c = level
            reasons.append(why)
        if gap >= 2:
            cap_to("Low", f"indeterminate: missing data spans {stars}-{stars_max} stars")
        elif gap == 1:
            cap_to("Medium", "data-limited: missing data could raise the rating by one star")
        crit = []
        presumed = sorted({l["code"] for l in limiters if l["kind"] == "data" and l["code"] not in ("score", "requirements")})
        if presumed:
            crit.append("gate presumed from missing input: " + ", ".join(presumed))
        core_b = sorted(set(core) & set(bounded)) if bounded else []
        if core_b:
            crit.append("core indicator only bounded: " + ", ".join(core_b))
        if gap_dims & {"D1", "D3"}:
            crit.append("gap in " + "/".join(sorted(gap_dims & {"D1", "D3"})))
        if "ttm_gap" in flags:
            crit.append("TTM required but incomplete")
        if met_inf.get("regulatory_not_scored"):
            crit.append("regulatory indicator not scored: " + met_inf["regulatory_not_scored"])
        if crit:
            cap_to("Medium", "critical data missing (" + "; ".join(crit) + ")")
    nearest = min(cuts.values(), key=lambda k: abs(k - s_r))
    out.update({
        "rating": stars, "rating_max": stars_max, "display": display, "limiters": limiters,
        "s_r": s_r, "base_star": base, "cap_level": cap_level, "caps": cap_reasons,
        "requirement_level": req_level, "requirements": {str(k): v for k, v in req_inf.items()},
        "confidence": c, "confidence_reasons": reasons, "near_threshold": abs(s_r - nearest) < G["near_threshold_points"],
        "short_history": short_history, "deterioration": met_inf.get("deterioration", {}),
        "level_metric": {level_key: met_inf["indicators"].get(level_key)},
    })
    return out


def _funding_condition(g):
    """True/False if funding dependence can be assessed; None if evidence is missing."""
    fcf, years = g.get("sum_fcf_5y"), g.get("runway")
    if fcf is None:
        return None
    if fcf >= 0:
        return False
    return None if years is None else years < GC["t4b_runway_years"]


def _caps(company, spec, g, external, met, best: bool):
    """(level, code, reason) of every gate. Worst case (best=False): a missing input fires the gate
    ('assumed'); best case (best=True): a missing input does not fire."""
    caps = []
    mg = spec["gates"]

    def cap(level, code, reason):
        caps.append((level, code, reason))

    if company.model in ("general", "utility", "rental", "homebuilder"):
        nd, cov = g.get("nd_ebitda"), g.get("coverage")
        if nd is None or cov is None:
            if not best:
                cap(2, "T1", "solvency inputs unavailable (T1 assumed)")
            elif nd is not None or cov is not None:
                x_nd = nd if nd is not None else 0.0
                x_cov = cov if cov is not None else math.inf
                if x_nd > mg["t1_nd_ebitda"] or x_cov < mg["t1_coverage"]:
                    cap(2, "T1", "T1 critical solvency")
                elif x_nd > mg["t2_nd_ebitda"] or x_cov < mg["t2_coverage"]:
                    cap(3, "T2", "T2 fragile solvency")
        else:
            if nd > mg["t1_nd_ebitda"] or cov < mg["t1_coverage"] or g.get("ebitda_le0_nd_pos"):
                cap(2, "T1", f"T1 critical solvency (ND/EBITDA {nd:.1f}x, coverage {cov:.1f}x)")
            elif nd > mg["t2_nd_ebitda"] or cov < mg["t2_coverage"]:
                cap(3, "T2", f"T2 fragile solvency (ND/EBITDA {nd:.1f}x, coverage {cov:.1f}x)")
        if g.get("sum_cfo_5y") is None:
            if not best:
                cap(1, "T4", "T4 operating cash flow unavailable (assumed)")
        elif g["sum_cfo_5y"] <= 0:
            cap(1, "T4", "T4 cumulative operating cash flow <= 0")
        if not feat("t4b_advisory"):
            condition = _funding_condition(g)
            if condition is True or (condition is None and not best):
                if feat("t4b_cash_runway"):
                    years = g.get("runway")
                    reason = ("cash runway unavailable (assumed)" if years is None else
                              f"available cash covers {years:.2f} years of the after-capex deficit, below {GC['t4b_runway_years']:g} years")
                    message = f"T4b negative cumulative free cash flow; {reason}"
                else:
                    message = "T4b cash burn with short runway"
                cap(2, "T4b", "T4b free cash flow unavailable (assumed)" if g.get("sum_fcf_5y") is None else message)
        if g.get("equity_negative_losses"):
            cap(1, "T5", "T5 negative equity from accumulated losses")
        if "liquidity_trap" in g:
            lt = g.get("liquidity_trap")
            if lt is None and not best:
                cap(M.get("liquidity_trap", {}).get("cap", 2), "LIQ", "effective-cash liquidity unavailable (assumed)")
            elif lt:
                cap(M.get("liquidity_trap", {}).get("cap", 2), "LIQ", "effective cash insufficient for 12 months without refinancing")
    if company.model == "bank" and company.variant == "broker":
        # v1.2 P5: regulatory net capital of the regulated broker-dealer subsidiaries vs their minimum (entity-level rule)
        nc = g.get("net_capital_coverage")
        if nc is None:
            if not best:
                cap(1, "NCAP", "regulatory net capital unavailable (assumed)")
        elif nc < 1.0:
            cap(mg.get("net_capital_below_min", 1), "NCAP", f"net capital {nc:.2f}x below the regulatory minimum")
        elif nc < mg.get("net_capital_early_warning", [1.2, 2])[0]:
            cap(mg["net_capital_early_warning"][1], "NCAP", f"net capital {nc:.2f}x below the early-warning level (1.2x)")
        elif nc < mg.get("net_capital_restriction", [1.5, 3])[0]:
            cap(mg["net_capital_restriction"][1], "NCAP", f"net capital {nc:.2f}x below the restriction level (1.5x)")
    if company.model == "bank" and company.variant not in ("broker", "holding_nocap"):
        capd = g.get("capital") or {}
        ratio = capd.get("cet1") if capd.get("cet1") is not None else capd.get("tier1")
        req = capd.get("requirement")
        if ratio is None or req is None:
            if not best:
                cap(1, "CAP", "capital adequacy unavailable (assumed)")
        else:
            minimum = 0.045 if capd.get("cet1") is not None else 0.06
            if ratio < minimum:
                cap(1, "CAP", f"capital {ratio:.1%} below regulatory minimum")
            elif ratio < req:
                cap(2, "CAP", f"capital {ratio:.1%} below requirement {req:.1%}")
            elif ratio < req + mg["capital_req_margin"]:
                cap(3, "CAP", f"capital buffer {ratio - req:.1%} < 1.5pp")
    if company.model == "bank":
        ea = g.get("equity_assets")
        if ea is None:
            if not best:
                cap(2, "EQA", "equity/assets unavailable (assumed)")
        elif ea < mg["equity_assets_2"]:
            cap(2, "EQA", f"equity/assets {ea:.1%} < 3%")
        elif ea < mg["equity_assets_3"]:
            cap(3, "EQA", f"equity/assets {ea:.1%} < 5%")
        if g.get("equity_nonpositive"):
            cap(1, "EQ0", "non-positive equity")
    if company.model in ("insurer", "insurance_holding") and g.get("equity_negative_losses"):
        cap(1, "T5", "T5 negative equity from accumulated losses")
    l5, s5 = g.get("losses_5y"), g.get("sum_ni_5y")
    if l5 is None or s5 is None:
        if not best:
            cap(2, "T3", "T3 net income history unavailable (assumed)")
    elif l5 >= GC["t3_losses"] or s5 <= 0:
        cap(2, "T3", f"T3 recurring losses ({l5} in 5y, sum {'<=0' if s5 <= 0 else '>0'})")
    if g.get("loss_latest") is None:
        if not best:
            cap(3, "T3b", "T3b latest result unavailable (assumed)")
    elif g["loss_latest"]:
        cap(3, "T3b", "T3b loss in the latest fiscal year or TTM")
    aud = external.get("audit")
    if aud == "adverse":
        cap(1, "T6", "T6 adverse opinion / disclaimer")
    elif aud == "qualified":
        cap(2, "T6", "T6 qualified audit opinion")
    elif aud == "missing" and not best:
        cap(1, "T6", "T6 audit report unavailable (assumed)")
    if external.get("distress"):
        cap(1, "T7", f"T7 {external['distress']}")
    det = met.get("deterioration", {})
    if det.get("flag"):
        cap(M["general"]["deterioration"]["cap"], "T8", f"T8 deterioration: {det.get('reason')}")
    return caps


def _requirements(company, spec, s_r, lvl, g, n, dmin, coverage, gap_dims, cap_level, level_key, best: bool) -> dict:
    cuts = G["star_cuts"]
    r5 = spec["requirements"].get("5", {})
    r4 = spec["requirements"].get("4", {})
    l5, s5 = g.get("losses_5y"), g.get("sum_ni_5y")
    al = g.get("all_losses_10y")
    ok = {}
    ok[5] = (s_r >= cuts["5"] and lvl is not None and lvl >= r5.get(level_key, 9) and (al == 0 or (best and al is None))
             and n >= RC["5"]["min_years"] and dmin >= RC["5"]["min_dimension"] and coverage >= RC["5"]["min_coverage"]
             and not (gap_dims & set(RC["5"]["no_gap_dims"])) and cap_level == 5)
    ok[4] = (s_r >= cuts["4"] and lvl is not None and lvl >= r4.get(level_key, 9)
             and ((l5 is not None and l5 <= RC["4"]["max_losses_5y"]) or (best and l5 is None))
             and dmin >= RC["4"]["min_dimension"] and coverage >= RC["4"]["min_coverage"])
    s5_ok = (s5 is not None and s5 > 0) or (best and s5 is None)
    cfo = g.get("sum_cfo_5y")
    if company.model == "bank":
        ok[3] = s_r >= cuts["3"] and s5_ok
    elif company.model in ("insurer", "insurance_holding"):
        ok[3] = s_r >= cuts["3"] and s5_ok and (cfo is None or cfo > 0)
    else:
        ok[3] = s_r >= cuts["3"] and s5_ok and ((cfo or 0) > 0 or (best and cfo is None))
    ok[2] = s_r >= cuts["2"]
    return ok
