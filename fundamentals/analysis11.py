"""v1.1 validation analysis (plan sections 7-11): CIs, cluster-robust logistic, equivalence tests,
BR-US decomposition, event families, ladder comparison and the sector-model adoption rule."""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .backtest import wilson
from .config import WORK_DIR

SEED = 20261226
PPP_BRL = 2.5          # sample filter only (harmonized size, plan 8): R$ per US$ (PPP order of magnitude)


def load(tag: str, banks: bool = False) -> pd.DataFrame:
    frames = []
    for name in ([f"bt11_us_banks_{tag}.pkl"] if banks else [f"bt11_br_{tag}.pkl", f"bt11_us_{tag}.pkl"]):
        p = WORK_DIR / name
        if p.exists():
            frames.append(pd.read_pickle(p))
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if df.empty:
        return df
    df["rated"] = df["rating"].apply(lambda x: isinstance(x, (int, np.integer)))
    df["size_usd"] = np.where(df["currency"] == "BRL", df["size_lc"] / PPP_BRL, df["size_lc"])
    return df


def _sel(df, years, track="pit", spec="L5", observed="observed"):
    d = df[(df["track"] == track) & (df["spec"] == spec) & df["D"].between(*years) & df["rated"]]
    return d[d[observed]] if observed else d


def boot_ci(d: pd.DataFrame, stat, reps: int = 2000, seed: int = SEED) -> Tuple[float, float]:
    """Cluster bootstrap by company (resample companies with replacement)."""
    if d.empty:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    groups = {k: g for k, g in d.groupby("id")}
    ids = np.array(list(groups))
    vals = []
    for _ in range(reps):
        pick = rng.choice(ids, size=len(ids), replace=True)
        bd = pd.concat([groups[i] for i in pick], ignore_index=True)
        try:
            vals.append(stat(bd))
        except Exception:
            continue
    vals = [v for v in vals if v is not None and not (isinstance(v, float) and math.isnan(v))]
    if not vals:
        return (float("nan"), float("nan"))
    return (float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5)))


def rate_table(df, years, outcome="event", track="pit", spec="L5", by: Optional[List[str]] = None,
               observed="observed", reps: int = 400) -> pd.DataFrame:
    d = _sel(df, years, track, spec, observed)
    keys = ["rating"] + (by or [])
    rows = []
    for k, g in d.groupby(keys):
        n, e = len(g), int(g[outcome].sum())
        lo, hi = wilson(e, n)
        blo, bhi = boot_ci(g, lambda x: x[outcome].mean(), reps=reps) if n >= 30 else (float("nan"), float("nan"))
        rows.append({**dict(zip(keys, k if isinstance(k, tuple) else (k,))), "companies": g["id"].nunique(), "n": n,
                     "events": e, "rate": e / n if n else float("nan"), "wilson_lo": lo, "wilson_hi": hi,
                     "boot_lo": blo, "boot_hi": bhi, "insufficient": n < 30})
    return pd.DataFrame(rows)


def monotone(tab: pd.DataFrame) -> bool:
    t = tab.sort_values("rating")
    r = t["rate"].tolist()
    return all(r[i] > r[i + 1] for i in range(len(r) - 1)) if len(r) >= 2 else False


def spearman_ci(df, years, track="pit", spec="L5", reps: int = 400) -> dict:
    from scipy.stats import spearmanr
    d = df[(df["track"] == track) & (df["spec"] == spec) & df["D"].between(*years) & df["roic5"].notna() &
           df["s_inf"].notna() & df["rated"]]
    if len(d) < 10:
        return {"n": len(d)}
    rho = float(spearmanr(d["s_inf"], d["roic5"]).correlation)
    lo, hi = boot_ci(d, lambda x: float(spearmanr(x["s_inf"], x["roic5"]).correlation), reps=reps)
    med = d.groupby("rating")["roic5"].median().round(4).to_dict()
    return {"n": len(d), "companies": int(d["id"].nunique()), "rho": rho, "ci": [lo, hi], "median_future_roic_by_star": med}


def stability(df, years, track="pit", spec="L5") -> dict:
    d = df[(df["track"] == track) & (df["spec"] == spec) & df["D"].between(*years) & df["rated"]][["id", "D", "rating"]]
    nxt = d.copy()
    nxt["D"] -= 1
    j = d.merge(nxt, on=["id", "D"], suffixes=("", "_next"))
    if j.empty:
        return {"n": 0}
    return {"n": len(j), "within_one_star": float((abs(j["rating"] - j["rating_next"]) <= 1).mean())}


def logistic_cluster(df, years, outcome="event", track="pit", spec="L5", controls: Tuple[str, ...] = ("model",),
                     observed="observed") -> dict:
    """outcome ~ stars + US + controls; cluster-robust (company) sandwich standard errors."""
    from scipy.optimize import minimize
    from scipy.stats import norm
    d = _sel(df, years, track, spec, observed).copy()
    if len(d) < 100:
        return {"n": len(d)}
    X = pd.DataFrame({"const": 1.0, "stars": d["rating"].astype(float), "US": (d["country"] == "US").astype(float)}, index=d.index)
    if "model" in controls:
        for m in ("utility", "bank", "insurer", "insurance_holding", "rental", "homebuilder"):
            if (d["model"] == m).sum() >= 20:
                X[m] = (d["model"] == m).astype(float)
    if "sector" in controls:
        for s in sorted(d["sector"].dropna().unique()):
            if s not in ("Industrials",) and (d["sector"] == s).sum() >= 30:
                X["sec_" + s] = (d["sector"] == s).astype(float)
    if "size" in controls:
        X["log_size"] = np.log(d["size_usd"].clip(lower=1e6))
    if "year" in controls:
        for y in sorted(d["D"].unique())[1:]:
            X[f"y{y}"] = (d["D"] == y).astype(float)
    y_ = d[outcome].astype(float).values
    Xv = X.values

    def nll(b):
        z = Xv @ b
        return float(np.sum(np.logaddexp(0, z) - y_ * z))

    def grad(b):
        p = 1 / (1 + np.exp(-(Xv @ b)))
        return Xv.T @ (p - y_)

    res = minimize(nll, np.zeros(Xv.shape[1]), jac=grad, method="BFGS")
    b = res.x
    p = 1 / (1 + np.exp(-(Xv @ b)))
    H = Xv.T @ (Xv * (p * (1 - p))[:, None])
    Hinv = np.linalg.pinv(H)
    score = Xv * (y_ - p)[:, None]
    meat = np.zeros_like(H)
    for _, idx in d.reset_index().groupby("id").indices.items():
        s = score[idx].sum(axis=0)
        meat += np.outer(s, s)
    G = d["id"].nunique()
    k = Xv.shape[1]
    corr = (G / (G - 1)) * ((len(d) - 1) / (len(d) - k)) if G > 1 else 1.0
    V = corr * Hinv @ meat @ Hinv
    se = np.sqrt(np.diag(V))
    coef = {}
    for c, bi, si in zip(X.columns, b, se):
        z = bi / si if si > 0 else float("nan")
        coef[c] = {"b": float(bi), "se_cluster": float(si), "p": float(2 * (1 - norm.cdf(abs(z)))) if si > 0 else None,
                   "odds_ratio": float(math.exp(bi))}
    return {"n": int(len(d)), "companies": int(G), "coef": coef}


def tost(coef: dict, margin_or: float = 1.5) -> dict:
    """Equivalence test on a log-odds coefficient: H0 |OR| outside [1/m, m]; equivalent when both one-sided
    tests reject at 5% (i.e. the 90% CI of the OR lies inside the margin)."""
    from scipy.stats import norm
    b, se = coef["b"], coef["se_cluster"]
    lo, hi = b - norm.ppf(0.95) * se, b + norm.ppf(0.95) * se
    m = math.log(margin_or)
    return {"or": math.exp(b), "or_ci90": [math.exp(lo), math.exp(hi)], "margin": [1 / margin_or, margin_or],
            "equivalent": bool((lo > -m) and (hi < m))}


def decompose_gap(df, years, outcome="event", track="pit", spec="L5", controls=("model", "sector", "size", "year"),
                  reps: int = 200) -> dict:
    """BR-US gap per star: explained by composition (US model applied to BR covariates) vs residual."""
    from scipy.optimize import minimize
    d = _sel(df, years, track, spec).copy()
    if d.empty or d["country"].nunique() < 2:
        return {}

    def design(x):
        X = pd.DataFrame({"const": 1.0, "stars": x["rating"].astype(float)}, index=x.index)
        for m in ("utility", "bank", "insurer", "insurance_holding", "rental", "homebuilder"):
            X[m] = (x["model"] == m).astype(float)
        for s in sorted(d["sector"].dropna().unique()):
            X["sec_" + s] = (x["sector"] == s).astype(float)
        X["log_size"] = np.log(x["size_usd"].clip(lower=1e6))
        for yy in sorted(d["D"].unique())[1:]:
            X[f"y{yy}"] = (x["D"] == yy).astype(float)
        return X

    def fit(x):
        X = design(x).values
        y = x[outcome].astype(float).values
        f = lambda b: float(np.sum(np.logaddexp(0, X @ b) - y * (X @ b)) + 1e-3 * np.sum(b[1:] ** 2))
        g = lambda b: X.T @ (1 / (1 + np.exp(-(X @ b))) - y) + 2e-3 * np.r_[0, b[1:]]
        return minimize(f, np.zeros(X.shape[1]), jac=g, method="BFGS").x

    def gap_parts(x):
        us, br = x[x["country"] == "US"], x[x["country"] == "BR"]
        b_us = fit(us)
        p_br_us = 1 / (1 + np.exp(-(design(br).values @ b_us)))
        total = br[outcome].mean() - us[outcome].mean()
        explained = p_br_us.mean() - us[outcome].mean()
        return total, explained, total - explained

    tot, exp_, res = gap_parts(d)
    rng = np.random.default_rng(SEED)
    ids = d["id"].unique()
    groups = {k: g for k, g in d.groupby("id")}
    boots = []
    for _ in range(reps):
        bd = pd.concat([groups[i] for i in rng.choice(ids, size=len(ids), replace=True)], ignore_index=True)
        try:
            boots.append(gap_parts(bd))
        except Exception:
            continue
    ci = lambda j: [float(np.percentile([b[j] for b in boots], 2.5)), float(np.percentile([b[j] for b in boots], 97.5))] if boots else None
    return {"gap_br_minus_us": tot, "explained_by_composition": exp_, "residual": res,
            "ci_gap": ci(0), "ci_explained": ci(1), "ci_residual": ci(2), "n": int(len(d))}


def event_families(df, years, track="pit", spec="L5") -> dict:
    d = _sel(df, years, track, spec, "observed11")
    out = {}
    for (country, star), g in d.groupby(["country", "rating"]):
        n = len(g)
        row = {"n": n}
        for f in ("F1", "F2", "F3", "F4"):
            row[f] = float((g[f] > 0).mean())
            row[f + ">=2"] = float((g[f] >= 2).mean())
        row["F5_any"] = float((g["F5"].astype(str) != "").mean())
        for cls in ("stress", "explained", "unexplained"):
            row["F5_" + cls] = float((g["F5_class"] == cls).mean())
        row["adverse"] = float(g["adverse"].mean())
        row["E_v1.0"] = float(g["event"].mean()) if "event" in g else None
        out[f"{country} {int(star)}"] = row
    return out


def power_mdd(n1: int, n2: int, p: float, alpha: float = 0.05, power: float = 0.8) -> float:
    """Minimum detectable difference between two proportions around p."""
    from scipy.stats import norm
    if n1 == 0 or n2 == 0:
        return float("nan")
    z = norm.ppf(1 - alpha / 2) + norm.ppf(power)
    return float(z * math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)))


def ladder_summary(df, years, track="pit", outcomes=("event", "adverse")) -> pd.DataFrame:
    rows = []
    for spec in sorted(df["spec"].unique()):
        r = {"spec": spec}
        d = _sel(df, years, track, spec, None)
        r["rated"] = int(len(d))
        r["na"] = int(((df["track"] == track) & (df["spec"] == spec) & df["D"].between(*years) & ~df["rated"]).sum())
        r["determined"] = float((d["determination"] == "determined").mean()) if len(d) else None
        r["indeterminate"] = float((d["determination"] == "indeterminate").mean()) if len(d) else None
        for oc in outcomes:
            obs = "observed" if oc == "event" else "observed11"
            t = rate_table(df, years, oc, track, spec, observed=obs, reps=0)
            r[f"{oc}_monotone"] = monotone(t)
            for _, x in t.iterrows():
                r[f"{oc}_{int(x['rating'])}"] = round(x["rate"], 4)
        sp = spearman_ci(df, years, track, spec, reps=0)
        r["spearman"] = sp.get("rho")
        rows.append(r)
    return pd.DataFrame(rows)


def adoption_rule(df, years, track="pit") -> dict:
    """Plan 4.4: L4 (H1-H3) vs L3 and L5 (sector models) vs L4, on calibration."""
    out = {}
    for new, old, subset in (("L4", "L3", None), ("L5", "L4", ("rental", "homebuilder"))):
        res = {}
        for scope in ("universe", "sector"):
            if scope == "sector" and subset is None:
                continue
            dn = _sel(df, years, track, new, "observed")
            do = _sel(df, years, track, old, "observed")
            if scope == "sector":
                ids = set(dn[dn["model"].isin(subset)]["id"])
                dn, do = dn[dn["id"].isin(ids)], do[do["id"].isin(ids)]
            tn = rate_table(dn.assign(track=track, spec=new), years, "event", track, new, reps=0) if len(dn) else pd.DataFrame()
            to = rate_table(do.assign(track=track, spec=old), years, "event", track, old, reps=0) if len(do) else pd.DataFrame()
            res[scope] = {"n_new": int(len(dn)), "companies": int(dn["id"].nunique()) if len(dn) else 0,
                          "monotone_new": monotone(tn) if len(tn) else None, "monotone_old": monotone(to) if len(to) else None,
                          "rates_new": tn.set_index("rating")["rate"].round(4).to_dict() if len(tn) else {},
                          "rates_old": to.set_index("rating")["rate"].round(4).to_dict() if len(to) else {},
                          "n_by_star_new": tn.set_index("rating")["n"].to_dict() if len(tn) else {}}
            if scope == "sector" and len(dn):
                sev_n = dn[(dn["F1"] > 0) | (dn["F3"] >= 2)]
                sev_o = do[(do["F1"] > 0) | (do["F3"] >= 2)]
                det = lambda x: float(((x["rating"] <= 3) | x["limiter_kinds"].astype(str).str.contains("risk")).mean()) if len(x) else None
                res[scope]["liquidity_detection_new"] = det(sev_n)
                res[scope]["liquidity_detection_old"] = det(sev_o)
                res[scope]["liquidity_cases"] = sev_n[["id", "D", "rating", "F1", "F3", "model"]].to_dict("records")
        sp_new = spearman_ci(df, years, track, new, reps=0).get("rho")
        sp_old = spearman_ci(df, years, track, old, reps=0).get("rho")
        res["spearman_new"], res["spearman_old"] = sp_new, sp_old
        crit = [res["universe"]["monotone_new"] or not res["universe"]["monotone_old"],
                (sp_new is not None and sp_old is not None and sp_new >= sp_old - 0.02)]
        if "sector" in res:
            s = res["sector"]
            crit.append(s["monotone_new"] or not s["monotone_old"] or s["n_new"] < 30)
            dn_, do_ = s.get("liquidity_detection_new"), s.get("liquidity_detection_old")
            crit.append(dn_ is None or do_ is None or dn_ >= do_)
        res["adopted"] = all(bool(c) for c in crit)
        res["criteria"] = crit
        out[f"{new}_vs_{old}"] = res
    return out


# ====================================================================== orchestration
def _v10(tag_years: Tuple[int, int]) -> pd.DataFrame:
    """Archived v1.0 backtest rows (L0) for the same evaluation years."""
    frames = []
    for name in ("bt_br.pkl", "bt_us.pkl"):
        p = WORK_DIR / name
        if p.exists():
            frames.append(pd.read_pickle(p))
    d = pd.concat(frames, ignore_index=True)
    d["spec"] = "L0"
    d["rated"] = d["rating"].apply(lambda x: isinstance(x, (int, np.integer)))
    return d[d["D"].between(*tag_years)]


def _records(t: pd.DataFrame) -> list:
    return t.round(4).to_dict("records") if len(t) else []


def stage_results(tag: str, years: Tuple[int, int], roic_years: Tuple[int, int], reps: int = 400) -> dict:
    df = load(tag)
    if df.empty:
        return {}
    v10 = _v10(years)
    v10r = _v10(roic_years)
    res = {"tag": tag, "years": list(years), "rows": int(len(df)), "companies": int(df["id"].nunique()),
           "companies_by_country": df.groupby("country")["id"].nunique().to_dict()}
    res["ladder"] = _records(ladder_summary(df, years))
    t0 = rate_table(v10.assign(spec="L0"), years, "event", "pit", "L0", reps=reps)
    res["L0_event"] = _records(t0)
    res["L0_spearman"] = spearman_ci(v10r.assign(spec="L0"), roic_years, "pit", "L0", reps=reps)
    res["L0_monotone"] = monotone(t0)
    res["tables"] = {}
    for spec in ("L1", "L5"):
        res["tables"][spec] = {
            "event": _records(rate_table(df, years, "event", "pit", spec, reps=reps)),
            "adverse": _records(rate_table(df, years, "adverse", "pit", spec, observed="observed11", reps=reps)),
            "event_rev": _records(rate_table(df, years, "event", "rev", spec, reps=0)),
            "adverse_rev": _records(rate_table(df, years, "adverse", "rev", spec, observed="observed11", reps=0)),
        }
    cuts = {}
    for by in ("country", "model", "sector", "determination", "confidence"):
        cuts[by] = {"event": _records(rate_table(df, years, "event", "pit", "L5", by=[by], reps=0)),
                    "adverse": _records(rate_table(df, years, "adverse", "pit", "L5", by=[by], observed="observed11", reps=0))}
    df["period"] = df["D"].astype(str)
    cuts["period"] = {"adverse": _records(rate_table(df, years, "adverse", "pit", "L5", by=["period"], observed="observed11", reps=0))}
    res["cuts"] = cuts
    res["spearman"] = {s: spearman_ci(df, roic_years, "pit", s, reps=reps) for s in ("L1", "L5")}
    res["stability"] = {s: stability(df, years, "pit", s) for s in ("L1", "L5")}
    res["families"] = event_families(df, years)
    res["logit"] = {}
    for oc, obs in (("event", "observed"), ("adverse", "observed11")):
        for name, ctl in (("base", ("model",)), ("controls", ("model", "sector", "size", "year"))):
            lg = logistic_cluster(df, years, oc, "pit", "L5", ctl, obs)
            if "coef" in lg:
                lg["tost_US"] = tost(lg["coef"]["US"])
                lg["tost_models"] = {m: tost(lg["coef"][m]) for m in ("utility", "bank", "insurer", "rental", "homebuilder") if m in lg["coef"]}
            res["logit"][f"{oc}_{name}"] = lg
    res["decomposition"] = {oc: decompose_gap(df, years, oc, reps=100) for oc in ("event", "adverse")}
    # restricted samples (parity diagnostics)
    d5 = df[(df["spec"] == "L5")]
    restr = {
        "determined_only": d5[d5["determination"] == "determined"],
        "br_category_A_and_us": d5[(d5["country"] == "US") | d5["category"].astype(str).str.contains("A")],
        "size_ge_100m_usd_ppp": d5[d5["size_usd"] >= 1e8],
    }
    res["parity_restricted"] = {k: {"event": _records(rate_table(v, years, "event", "pit", "L5", by=["country"], reps=0)),
                                    "adverse": _records(rate_table(v, years, "adverse", "pit", "L5", by=["country"], observed="observed11", reps=0))}
                                for k, v in restr.items()}
    # PIT vs REV agreement
    a = df[(df["spec"] == "L5") & df["rated"]].pivot_table(index=["id", "D"], columns="track", values="rating", aggfunc="first").dropna()
    res["pit_rev_same_star"] = float((a["pit"] == a["rev"]).mean()) if len(a) else None
    res["pit_gaps_share"] = float((df[(df["spec"] == "L5") & (df["track"] == "pit")]["pit_gaps"] > 0).mean())
    # power: 5-star vs 4-star adverse
    t = rate_table(df, years, "adverse", "pit", "L5", observed="observed11", reps=0).set_index("rating")
    if 5 in t.index and 4 in t.index:
        res["power_mdd_5v4"] = power_mdd(int(t.loc[5, "n"]), int(t.loc[4, "n"]), float(t.loc[4, "rate"]))
    if tag == "cal":
        res["adoption"] = adoption_rule(df, years)
    return res


def criteria_from_calibration(cal: dict) -> dict:
    """Numeric targets fixed from the calibration window only (plan 11), before unsealing."""
    t = {r["rating"]: r for r in cal["tables"]["L5"]["adverse"]}
    s5 = t.get(5, {})
    sp = cal["spearman"]["L5"].get("rho")
    target5 = max(0.05, round(float(s5.get("wilson_hi") or 0.10) + 0.005, 3)) if s5 else 0.10
    return {
        "C1_adverse_monotone": "relevant adverse event rate strictly decreasing from 1 to 5 stars (L5, PIT)",
        "C2_eventv10_monotone": "E_v1.0 rate strictly decreasing from 1 to 5 stars (L5, PIT)",
        "C3_5star_adverse": f"5-star relevant adverse rate <= {target5:.3f} (calibration upper Wilson bound {s5.get('wilson_hi')}, floor 5%)",
        "C3_value": target5,
        "C4_spearman": f"Spearman(S_inf, future 5y ROIC) >= {round(sp - 0.05, 3) if sp is not None else None} (calibration rho {sp} - 0.05)",
        "C4_value": round(sp - 0.05, 3) if sp is not None else None,
        "C5_stability": "share of year-on-year changes within +/-1 star >= 75%",
        "C6_parity_country": "US coefficient (cluster-robust logistic with model, sector, size and year controls, adverse outcome) equivalent: 90% CI of the odds ratio inside [0.67, 1.5]",
        "C7_parity_models": "model coefficients (utility, bank, insurer) equivalent under the same margin",
        "C8_indeterminate": "diagnostic: adverse rate of indeterminate ratings lies between the conservative and maximum stars' rates",
        "labels": {"replication_2019_2022": "not out-of-sample", "us_banks": "group never evaluated", "prospective": "only fully independent evaluation"},
    }


def _truth(x) -> bool:
    return x is True or (isinstance(x, str) and x.strip().lower() == "true")


def evaluate_criteria(res: dict, crit: dict) -> dict:
    out = {}
    lad = {r["spec"]: r for r in res.get("ladder", [])}
    l5 = lad.get("L5", {})
    out["C1_adverse_monotone"] = {"value": {k: l5.get(f"adverse_{k}") for k in range(1, 6)}, "pass": _truth(l5.get("adverse_monotone"))}
    out["C2_eventv10_monotone"] = {"value": {k: l5.get(f"event_{k}") for k in range(1, 6)}, "pass": _truth(l5.get("event_monotone"))}
    t = {r["rating"]: r for r in res["tables"]["L5"]["adverse"]}
    r5 = t.get(5, {}).get("rate")
    out["C3_5star_adverse"] = {"value": r5, "pass": r5 is not None and r5 <= crit["C3_value"]}
    sp = res["spearman"]["L5"].get("rho")
    out["C4_spearman"] = {"value": sp, "pass": sp is not None and crit.get("C4_value") is not None and sp >= crit["C4_value"]}
    stb = res["stability"]["L5"].get("within_one_star")
    out["C5_stability"] = {"value": stb, "pass": stb is not None and stb >= 0.75}
    lg = res["logit"].get("adverse_controls", {})
    tu = lg.get("tost_US", {})
    out["C6_parity_country"] = {"value": tu, "pass": _truth(tu.get("equivalent"))}
    tm = lg.get("tost_models", {})
    out["C7_parity_models"] = {"value": tm, "pass": bool(tm) and all(_truth(x.get("equivalent")) for k, x in tm.items() if k in ("utility", "bank", "insurer"))}
    return out
