"""Sensitivity, empirical inflation/lambda checks, redundancy, restatement bias, coverage."""
from __future__ import annotations

import copy
import json
import math
import random
from collections import Counter, defaultdict
from statistics import median
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from . import build as B
from . import canonical as C
from . import metrics as MT
from . import scoring as SC
from . import sources_cvm as CVM
from . import sources_sec as SEC
from .config import OUT_DIR, WORK_DIR, load_spec, methodology
from .universe import dashboard_universe

SEED = 7


# ------------------------------------------------------------------ inputs
def load_inputs() -> List[dict]:
    """Recompute metric bundles (inf/sup) for every rated dashboard company once."""
    cache = WORK_DIR / "analysis_inputs.pkl"
    if cache.exists():
        return pd.read_pickle(cache)
    comps = [c for c in dashboard_universe() if c.model in ("general", "utility", "bank", "insurer", "insurance_holding")]
    ov = load_spec("overrides.json")
    nocogs = set(ov.get("no_cogs", {}).get("tickers", []))
    for c in comps:
        c.no_cogs = c.ticker in nocogs
    B.resolve_identities(comps)
    rows = B.load_cvm_rows({c.cnpj for c in comps if c.market == "BR" and c.cnpj})
    index = CVM.load_index_all("dfp")
    parecer = CVM.load_parecer_all()
    cad = CVM.load_cadastro()
    fca = CVM.load_fca_status_history()
    anomes = B.latest_ifdata_quarter()
    out = []
    for c in comps:
        try:
            if c.market == "BR":
                if c.cnpj not in rows:
                    continue
                recs = B.cvm_records(rows[c.cnpj], index, "rev")
                ext = {"audit": B.audit_status(parecer, c.cnpj, recs[-1]["fy_end"]), "distress": B.br_distress(cad, fca, c.cnpj, None)}
                reg = B.bank_reg_v10(c.cnpj, c.name, anomes) if c.model == "bank" else None
            else:
                if not c.cik:
                    continue
                preds = tuple(ov["tickers"].get(c.ticker, {}).get("predecessor_ciks", []))
                recs, _ = B.sec_records(c.cik, "rev", preds)
                ext, reg = {"audit": "not_applicable", "distress": None}, None
                ifname = ov["tickers"].get(c.ticker, {}).get("ifdata_name")
                if c.model == "bank" and ifname:
                    reg = B.bank_reg_v10("00000000000000", ifname, anomes)
            if not recs:
                continue
            out.append({"c": c, "recs": recs, "ext": ext, "reg": reg})
        except Exception:
            continue
    pd.to_pickle(out, cache)
    return out


def _score(c, recs, ext, reg) -> dict:
    mi = MT.compute(recs, c, mode="inf", reg=reg)
    ms = MT.compute(recs, c, mode="sup", reg=reg)
    return SC.score(c, mi, ms, ext), mi, ms


def _stars(res) -> Optional[int]:
    r = res.get("rating")
    return r if isinstance(r, int) else None


# ------------------------------------------------------------------ sensitivity
def sensitivity(draws: int = 200, kappa: float = 60.0) -> dict:
    data = load_inputs()
    rnd = np.random.default_rng(SEED)
    base = {}
    bundles = {}
    for d in data:
        res, mi, ms = _score(d["c"], d["recs"], d["ext"], d["reg"])
        if _stars(res) is not None:
            base[d["c"].ticker] = _stars(res)
            bundles[d["c"].ticker] = (d, mi, ms)
    M0 = copy.deepcopy(methodology())
    out = {"n_companies": len(base)}

    def rescore(mod_fn):
        orig = copy.deepcopy(SC.M["models"])
        try:
            mod_fn(SC.M["models"])
            changed = {}
            for t, (d, mi, ms) in bundles.items():
                s = _stars(SC.score(d["c"], mi, ms, d["ext"]))
                if s != base[t]:
                    changed[t] = (base[t], s)
            return changed
        finally:
            SC.M["models"].clear()
            SC.M["models"].update(orig)

    # 1) Dirichlet weights (dimension and indicator weights), ~ +-25% relative sd
    flips = Counter()
    shares = []
    for _ in range(draws):
        def mod(models):
            for mname, spec in models.items():
                if "dimensions" not in spec:
                    continue
                dims = spec["dimensions"]
                w0 = np.array([dims[k]["weight"] for k in dims], dtype=float)
                w = rnd.dirichlet(kappa * w0 / w0.sum()) * w0.sum()
                for k, wi in zip(dims, w):
                    dims[k]["weight"] = float(wi)
                    ind = dims[k]["indicators"]
                    if len(ind) > 1:
                        v0 = np.array(list(ind.values()), dtype=float)
                        v = rnd.dirichlet(kappa * v0 / v0.sum()) * v0.sum()
                        for kk, vi in zip(list(ind), v):
                            ind[kk] = float(vi)
        ch = rescore(mod)
        shares.append(len(ch) / max(1, len(base)))
        flips.update(ch.keys())
    out["weights_dirichlet"] = {"draws": draws, "kappa": kappa, "mean_share_changed": float(np.mean(shares)),
                                "p95_share_changed": float(np.percentile(shares, 95)),
                                "most_sensitive": [(t, round(n / draws, 2)) for t, n in flips.most_common(15)]}

    # 2) Anchors +-10% (scale anchor x positions)
    for label, fac in (("anchors_minus_10pct", 0.9), ("anchors_plus_10pct", 1.1)):
        def mod(models, f=fac):
            for spec in models.values():
                for group in [spec.get("anchors", {})] + [v.get("anchors", {}) for v in spec.get("variants", {}).values()]:
                    for k, pts in group.items():
                        for p in pts:
                            p[0] = p[0] * f
        ch = rescore(mod)
        out[label] = {"share_changed": len(ch) / len(base), "changed": ch}

    # 3) lambda variants and inflation methods (need metric recomputation)
    def recompute(patch):
        changed = {}
        for t, (d, mi0, ms0) in bundles.items():
            with patch:
                res, _, _ = _score(d["c"], d["recs"], d["ext"], d["reg"])
            s = _stars(res)
            if s != base[t]:
                changed[t] = (base[t], s)
        return changed

    class Lam:
        def __init__(self, lam): self.lam, self.old = lam, MT.LAMBDA
        def __enter__(self): MT.LAMBDA = self.lam
        def __exit__(self, *a): MT.LAMBDA = self.old

    for lam in (0.0, 0.33, 0.67):
        ch = recompute(Lam(lam))
        out[f"lambda_{lam}"] = {"share_changed": len(ch) / len(base), "changed": ch}

    class Infl:
        def __init__(self, kind): self.kind, self.old = kind, MT.ppp_to_usd
        def __enter__(self):
            old = self.old
            if self.kind == "nominal":
                MT.ppp_to_usd = lambda x, cur, fy: (x, False)
            elif self.kind == "fisher_real_anchors":
                def f(x, cur, fy):
                    if x is None:
                        return None, False
                    pl, e = MT.inflation(cur, fy)
                    if pl is None:
                        return None, False
                    real = (1 + x) / (1 + pl) - 1
                    return real + 0.025, e      # anchors are nominal USD: add the long-run US CPI (2.5%)
                MT.ppp_to_usd = f
        def __exit__(self, *a): MT.ppp_to_usd = self.old

    for kind in ("nominal", "fisher_real_anchors"):
        ch = recompute(Infl(kind))
        by_mkt = Counter(bundles[t][0]["c"].market for t in ch)
        up = sum(1 for t, (a, b) in ch.items() if b is not None and a is not None and b > a)
        out[f"inflation_{kind}"] = {"share_changed": len(ch) / len(base), "by_market": dict(by_mkt), "upgrades": up,
                                    "downgrades": len(ch) - up, "changed": ch}
    (OUT_DIR / "sensitivity.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return out


# ------------------------------------------------------------------ redundancy
def redundancy() -> dict:
    from scipy.stats import spearmanr
    data = load_inputs()
    rows = []
    for d in data:
        if d["c"].model != "general":
            continue
        mi = MT.compute(d["recs"], d["c"], mode="inf", reg=d["reg"])
        ind = mi.get("indicators", {})
        r = {}
        for k, v in ind.items():
            if k == "liquidity" and isinstance(v, dict):
                v = v.get("refinancing")
            if isinstance(v, (int, float)) and v is not None and math.isfinite(v):
                r[k] = v
        rows.append(r)
    df = pd.DataFrame(rows)
    cols = [c for c in df.columns if df[c].notna().sum() >= 30]
    corr = df[cols].corr(method="spearman")
    high = [(a, b, round(corr.loc[a, b], 2)) for i, a in enumerate(cols) for b in cols[i + 1:] if abs(corr.loc[a, b]) > 0.8]
    out = {"n": len(df), "matrix": corr.round(2).to_dict(), "pairs_above_0.8": high}
    # leave-one-indicator-out
    base = {}
    bundles = {}
    for d in data:
        res, mi, ms = _score(d["c"], d["recs"], d["ext"], d["reg"])
        if _stars(res) is not None:
            base[d["c"].ticker] = _stars(res)
            bundles[d["c"].ticker] = (d, mi, ms)
    loo = {}
    for ind_name in ("roic", "gpa", "accruals", "fcf_consistency", "nd_ebitda", "coverage", "liquidity", "loss_freq",
                     "roic_rel_drawdown", "revenue_drawdown", "revenue_growth", "net_issuance"):
        orig = copy.deepcopy(SC.M["models"])
        try:
            for spec in SC.M["models"].values():
                for dim in spec.get("dimensions", {}).values():
                    if ind_name in dim["indicators"] and len(dim["indicators"]) > 1:
                        dim["indicators"].pop(ind_name)
            ch = sum(1 for t, (d, mi, ms) in bundles.items() if _stars(SC.score(d["c"], mi, ms, d["ext"])) != base[t])
        finally:
            SC.M["models"].clear()
            SC.M["models"].update(orig)
        loo[ind_name] = round(ch / len(base), 3)
    out["leave_one_out_share_changed"] = loo
    (OUT_DIR / "redundancy.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return out


# ------------------------------------------------------------------ inflation (perpetual inventory)
def pim_inflation() -> dict:
    """Current-cost reference by the perpetual inventory method (OECD capital-stock practice).

    K_t = K_{t-1} (1 - d) (P_t / P_{t-1}) + capex_t, d = median(D&A_t / PPE_{t-1}), K_0 = PPE_0 (historical).
    Current-cost ROIC (a real return on operating capital) = NOPAT_cc / IC_cc, where
    IC_cc = IC + (K - PPE) and NOPAT_cc = NOPAT - (d K_{t-1} P_t/P_{t-1} - D&A)(1 - t).
    Regressing the historical-cost bias (ROIC_hc - ROIC_cc) on local inflation estimates phi:
    HC ROIC ~ r + phi*pi. phi = 1 -> full Fisher/PPP is right; phi = 0 -> no adjustment is right.
    """
    data = load_inputs()
    pts = []
    for d in data:
        c = d["c"]
        if c.model not in ("general", "utility"):
            continue
        mi = MT.compute(d["recs"], c, mode="inf", reg=d["reg"])
        years = mi.get("years", [])
        recs = sorted(d["recs"], key=lambda r: r["fy_end"])[-len(years):] if years else []
        if len(years) < 9:
            continue
        ppe = [MT._num(r["v"].get("ppe_net")) for r in recs]
        capex = [MT._num(r["v"].get("capex")) for r in recs]
        da = [MT._num(r["v"].get("da")) for r in recs]
        if any(x is None for x in ppe + capex + da) or min(ppe) <= 0:
            continue
        deps = [da[i] / ppe[i - 1] for i in range(1, len(recs)) if ppe[i - 1] > 0]
        dep = min(max(median(deps), 0.02), 0.5)
        K = ppe[0]
        for i in range(1, len(recs)):
            lv, _ = MT._cpi_level(recs[i]["currency"], recs[i]["fy_end"])
            lp, _ = MT._cpi_level(recs[i - 1]["currency"], recs[i - 1]["fy_end"])
            if not lv or not lp:
                break
            ratio = lv / lp
            da_cc = dep * K * ratio
            K = K * (1 - dep) * ratio + capex[i]
            y = years[i]
            if i < 6 or y["nopat"] is None or y["ic_avg"] is None or y["tax_rate"] is None:
                continue
            ic_cc = y["ic_avg"] + (K - ppe[i])
            nopat_cc = y["nopat"] - (da_cc - da[i]) * (1 - y["tax_rate"])
            if ic_cc <= 0 or y["roic"] is None:
                continue
            roic_cc = nopat_cc / ic_cc
            pts.append({"ticker": c.ticker, "market": c.market, "fy": y["fy"], "pi": y["infl_local"],
                        "roic_hc": y["roic"], "roic_cc": roic_cc, "bias": y["roic"] - roic_cc,
                        "ppe_share": ppe[i] / max(y["ta"] or 1, 1)})
    df = pd.DataFrame(pts)
    out = {"n_obs": len(df), "n_companies": int(df["ticker"].nunique()) if len(df) else 0}
    if len(df) >= 30:
        X = np.column_stack([np.ones(len(df)), df["pi"].values])
        b, *_ = np.linalg.lstsq(X, df["bias"].values, rcond=None)
        resid = df["bias"].values - X @ b
        s2 = resid @ resid / (len(df) - 2)
        se = np.sqrt(np.diag(s2 * np.linalg.inv(X.T @ X)))
        out.update({"phi": float(b[1]), "phi_se": float(se[1]), "intercept": float(b[0]),
                    "median_bias_by_market": df.groupby("market")["bias"].median().round(4).to_dict(),
                    "mean_pi_by_market": df.groupby("market")["pi"].mean().round(4).to_dict()})
        # residual cross-country bias of each method relative to the current-cost reference
        d_pi = df[df.market == "BR"]["pi"].mean() - df[df.market == "US"]["pi"].mean()
        out["implied_residual_BR_vs_US_pp"] = {
            "nominal (no adjustment)": round(100 * b[1] * d_pi, 2),
            "PPP / Fisher (method)": round(-100 * (1 - b[1]) * d_pi, 2),
        }
        out["note"] = "positive = BR flattered relative to US; negative = BR penalised; threshold for v1.1 action: |PPP residual| > 2pp"
    (OUT_DIR / "pim_inflation.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    df.to_csv(OUT_DIR / "pim_points.csv", index=False)
    return out


# ------------------------------------------------------------------ lambda (empirical)
def lambda_empirical() -> dict:
    """How often the floor binds, year-to-year stability and (calibration window) predictive power."""
    from scipy.stats import spearmanr
    data = load_inputs()
    res = {}
    for lam in (0.0, 0.33, 0.5, 0.67):
        old = MT.LAMBDA
        MT.LAMBDA = lam
        binds = tot = 0
        deltas = []
        pred_x, pred_y = [], []
        try:
            for d in data:
                c = d["c"]
                if c.model not in ("general", "utility"):
                    continue
                mi = MT.compute(d["recs"], c, mode="inf", reg=d["reg"])
                ys = mi.get("years", [])
                r = [y["roic"] for y in ys]
                for y in ys:
                    if y["ic_avg"] is not None and y["ao_avg"] is not None:
                        tot += 1
                        binds += int(y["ic_avg"] < lam * y["ao_avg"]) if lam > 0 else int(y["ic_avg"] <= 0)
                deltas += [abs(a - b) for a, b in zip(r[1:], r[:-1]) if a is not None and b is not None]
                # calibration window: as of 2013-12-31 vs median of the following 5 years (restated)
                m13 = MT.compute(d["recs"], c, asof=pd.Timestamp("2013-12-31"), track="rev", mode="inf", reg=d["reg"])
                lvl = m13.get("indicators", {}).get("roic")
                fut = [y["roic_usd"] for y in ys if 2014 <= int(y["fy"][:4]) <= 2018 and y["roic_usd"] is not None]
                if lvl is not None and len(fut) >= 3:
                    pred_x.append(lvl)
                    pred_y.append(median(fut))
        finally:
            MT.LAMBDA = old
        rho = spearmanr(pred_x, pred_y).correlation if len(pred_x) >= 10 else None
        res[str(lam)] = {"floor_binds_share": binds / tot if tot else None, "median_abs_yoy_change": median(deltas) if deltas else None,
                         "calibration_spearman_2013_vs_2014_18": rho, "n_pred": len(pred_x)}
    (OUT_DIR / "lambda_empirical.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    return res


# ------------------------------------------------------------------ restatement bias
def restatements() -> dict:
    idx = CVM.load_index_all("dfp")
    g = idx.groupby(["CNPJ_CIA", "FILE_YEAR"])
    agg = g.agg(n=("VERSAO", "nunique"), first=("DT_RECEB", "min"), last=("DT_RECEB", "max")).reset_index()
    agg["lag"] = (agg["last"] - agg["first"]).dt.days
    by_year = agg.groupby("FILE_YEAR").apply(lambda x: pd.Series({
        "company_years": len(x), "restated": int((x["n"] > 1).sum()),
        "share": float((x["n"] > 1).mean()), "lag_median_days": float(x.loc[x["n"] > 1, "lag"].median()) if (x["n"] > 1).any() else None,
        "lag_p90_days": float(x.loc[x["n"] > 1, "lag"].quantile(0.9)) if (x["n"] > 1).any() else None,
        "over_30_days": int(((x["n"] > 1) & (x["lag"] > 30)).sum())})).reset_index()
    out = {"cvm_by_year": by_year.to_dict(orient="records")}
    # SEC: first vs latest value of key fields, dashboard US companies
    diffs = Counter()
    tot = Counter()
    mags = []
    for c in dashboard_universe():
        if c.market != "US" or c.model in ("na", "not_company"):
            continue
        B.resolve_identities([c])
        if not c.cik:
            continue
        f = SEC.company_facts(c.cik)
        if not f:
            continue
        pit = {r["fy_end"]: r for r in C.sec_company_records(f, "pit")}
        rev = {r["fy_end"]: r for r in C.sec_company_records(f, "rev")}
        for e in set(pit) & set(rev):
            for k in ("revenue", "ebit", "ni", "total_assets", "equity_total", "cfo"):
                a, b = pit[e]["v"].get(k), rev[e]["v"].get(k)
                if a is None or b is None:
                    continue
                tot[k] += 1
                if abs(a - b) > 0.01 * max(abs(a), abs(b), 1):
                    diffs[k] += 1
                    mags.append(abs(a - b) / max(abs(a), abs(b), 1))
    out["sec_first_vs_latest"] = {k: {"pairs": tot[k], "differ_gt_1pct": diffs[k], "share": diffs[k] / tot[k] if tot[k] else None}
                                  for k in tot}
    out["sec_median_abs_rel_diff_when_differ"] = median(mags) if mags else None
    (OUT_DIR / "restatements.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return out


def rad_probe(n: int = 3) -> dict:
    """Can original (superseded) CVM filing versions be downloaded from RAD/ENET?"""
    import requests
    idx = CVM.load_index_all("dfp")
    g = idx.groupby(["CNPJ_CIA", "FILE_YEAR"])["VERSAO"].nunique()
    targets = g[g > 1].index[:n]
    out = []
    for cnpj, fy in targets:
        row = idx[(idx["CNPJ_CIA"] == cnpj) & (idx["FILE_YEAR"] == fy)].sort_values("VERSAO").iloc[0]
        url = row["LINK_DOC"]
        try:
            r = requests.get(url, timeout=60, allow_redirects=True)
            ctype = r.headers.get("Content-Type")
            size = len(r.content)
            head = r.content[:4]
            out.append({"cnpj": cnpj, "file_year": int(fy), "version": int(row["VERSAO"]), "status": r.status_code,
                        "content_type": ctype, "bytes": size, "zip_magic": head[:2] == b"PK"})
        except Exception as exc:
            out.append({"cnpj": cnpj, "file_year": int(fy), "error": f"{type(exc).__name__}: {exc}"})
    (OUT_DIR / "rad_probe.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    return {"probes": out}


# ------------------------------------------------------------------ coverage
def coverage(snapshot: dict) -> dict:
    comps = snapshot["companies"]
    by_model = defaultdict(Counter)
    ind_obs = defaultdict(Counter)
    for t, r in comps.items():
        m = r.get("model")
        by_model[m][str(r.get("rating"))] += 1
        for k, v in (r.get("indicators") or {}).items():
            ind_obs[(m, k)]["total"] += 1
            if v.get("points_inf") is not None:
                ind_obs[(m, k)]["observed"] += 1
    na = Counter(r.get("na_reason") for r in comps.values() if r.get("rating") == "N/A")
    cov = {f"{m}:{k}": round(c["observed"] / c["total"], 3) for (m, k), c in ind_obs.items()}
    return {"ratings_by_model": {m: dict(c) for m, c in by_model.items()}, "na_reasons": dict(na), "indicator_observed_share": cov}
