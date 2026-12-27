"""Point-in-time validation (plan section 11).

Two tracks, always reported separately:
* PIT: values as first reported, only filings received by the evaluation date.
* REV: same dates and fiscal years, restated values (look-ahead in values).
Outcomes (the "truth") use restated values in both tracks.
"""
from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from statistics import median
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from . import build as B
from . import canonical as C
from . import metrics as MT
from . import scoring as SC
from . import sources_cvm as CVM
from . import sources_reg as REG
from . import sources_sec as SEC
from .config import WORK_DIR, methodology
from .universe import Company

V = methodology()["validation"]
D_YEARS = list(range(2012, 2026))
UTIL_BR = re.compile(r"Energia El[ée]trica|Saneamento", re.I)
CYC_BR = re.compile(r"Petr[óo]leo|Extra[çc][ãa]o Mineral|Metalurgia|Siderurgia|Papel|Agricultura|Qu[íi]mic|Petroqu|Constru[çc][ãa]o Civil", re.I)
EXCL_BR = re.compile(r"Securitiza|Arrendamento Mercantil|Sem Setor Principal", re.I)
UTIL_SIC = {4911, 4922, 4923, 4924, 4931, 4932, 4939, 4941, 4991}
CYC_SIC = lambda s: (100 <= s <= 999) or (1000 <= s <= 1499) or (2600 <= s <= 2699) or (2800 <= s <= 2899) or s == 2911 or (3310 <= s <= 3399) or s == 1531


# ------------------------------------------------------------------ evaluation
def _event_info(recs_rev: List[dict], comp: Company, distress_dates: List[pd.Timestamp]):
    """Per-FY quantities for outcomes, from restated records."""
    m = MT.compute(recs_rev, comp, asof=None, track="rev", mode="inf")
    years = {}
    for y in m.get("years", []):
        years[pd.Timestamp(y["fy"])] = y
    fy = {}
    for r in recs_rev:
        v = r["v"]
        e = MT._num(v.get("equity_total"))
        fy[r["fy_end"]] = {"ni": MT._num(v.get("ni")), "div": MT._num(v.get("dividends_paid")),
                           "iss": MT._num(v.get("issuance")), "eq": e,
                           "roic": (years.get(r["fy_end"]) or {}).get("roic_usd", (years.get(r["fy_end"]) or {}).get("roe_usd")),
                           "nd": (years.get(r["fy_end"]) or {}).get("nd"), "ebitda": (years.get(r["fy_end"]) or {}).get("ebitda")}
    return fy


def _outcomes(fy: dict, t_end: pd.Timestamp, D: pd.Timestamp, distress: List[pd.Timestamp], censor_date: Optional[pd.Timestamp]):
    ends = sorted(fy)
    fut = [e for e in ends if t_end < e <= t_end + pd.DateOffset(years=3, days=30)]
    prev = fy.get(t_end, {})
    ev = []
    nis = [fy[e]["ni"] for e in fut]
    if sum(1 for x in nis if x is not None and x < 0) >= 2:
        ev.append("losses")
    for e in fut:
        nd, eb = fy[e]["nd"], fy[e]["ebitda"]
        if nd is not None and eb is not None and nd > 0 and (eb <= 0 or nd / eb > V["event_nd_ebitda"]):
            ev.append("leverage")
            break
    if prev.get("div") and prev["div"] > 0 and any(fy[e]["div"] is not None and fy[e]["div"] == 0 for e in fut):
        ev.append("dividend_cut")
    last_eq = prev.get("eq")
    for e in fut:
        iss = fy[e]["iss"]
        if iss is not None and last_eq and last_eq > 0 and iss / last_eq > V["event_issuance_equity"]:
            ev.append("dilution")
            break
        last_eq = fy[e]["eq"] or last_eq
    if any(D < d <= D + pd.DateOffset(years=3) for d in distress):
        ev.append("distress")
    observed = len(fut) >= 3 or bool(ev)
    roics = [fy[e]["roic"] for e in ends if t_end < e <= t_end + pd.DateOffset(years=5, days=30)]
    roics = [x for x in roics if x is not None]
    return {"event": bool(ev), "event_types": ",".join(sorted(set(ev))), "observed": observed, "n_future": len(fut),
            "roic5": median(roics) if len(roics) >= 3 else None, "roic5_n": len(roics)}


def evaluate(comp: Company, recs_pit: List[dict], recs_rev: List[dict], ext_fn, reg_fn, distress: List[pd.Timestamp],
             censor_date: Optional[pd.Timestamp], ident: str, country: str) -> List[dict]:
    rows = []
    if not recs_rev:
        return rows
    fy = _event_info(recs_rev, comp, distress)
    for Y in D_YEARS:
        D = pd.Timestamp(f"{Y}-12-31")
        avail_pit, info = MT.available(recs_pit, D, "pit")
        avail_rev, _ = MT.available(recs_rev, D, "rev")
        if not avail_rev:
            continue
        t_end = max(r["fy_end"] for r in avail_rev)
        if censor_date is not None and censor_date < D:
            continue
        out = _outcomes(fy, t_end, D, distress, censor_date)
        ext = ext_fn(D, avail_rev[-1] if avail_rev else None)
        reg = reg_fn(D) if reg_fn else None
        for track, recs in (("pit", recs_pit), ("rev", recs_rev)):
            mi = MT.compute(recs, comp, asof=D, track=track, mode="inf", reg=reg)
            ms = MT.compute(recs, comp, asof=D, track=track, mode="sup", reg=reg)
            sc = SC.score(comp, mi, ms, ext)
            rows.append({"id": ident, "country": country, "model": comp.model, "cyclical": comp.cyclical, "D": Y,
                         "track": track, "rating": sc.get("rating"), "s_inf": sc.get("s_inf"), "s_sup": sc.get("s_sup"),
                         "coverage": sc.get("coverage"), "n_years": mi.get("n"), "t_end": t_end.year,
                         "pit_gaps": info.get("pit_gaps", 0) if track == "pit" else 0,
                         "na_reason": sc.get("na_reason"), "roic_latest": mi.get("roic_latest_usd", mi.get("roe_latest_usd")),
                         **out})
    return rows


# ------------------------------------------------------------------ Brazil
def br_universe() -> Tuple[Dict[str, dict], Dict[str, List[pd.Timestamp]], Dict[str, Optional[pd.Timestamp]]]:
    cad = CVM.load_cadastro()
    meta = {}
    for _, r in cad.iterrows():
        cnpj = r["CNPJ_CIA"]
        sv = lambda x: x if isinstance(x, str) else ""
        meta.setdefault(cnpj, {"name": sv(r.get("DENOM_SOCIAL")), "sector": sv(r.get("SETOR_ATIV")),
                               "cancel": r.get("DT_CANCEL"), "motivo": sv(r.get("MOTIVO_CANCEL")),
                               "sit_emissor": sv(r.get("SIT_EMISSOR")), "dt_sit": r.get("DT_INI_SIT_EMISSOR")})
    fca = CVM.load_fca_status_history()
    idx = CVM.load_index_all("dfp")
    distress: Dict[str, List[pd.Timestamp]] = defaultdict(list)
    for cnpj, m in meta.items():
        if CVM.DISTRESS_RE.search(m["sit_emissor"]):
            d = pd.to_datetime(m["dt_sit"], errors="coerce")
            if pd.notna(d):
                distress[cnpj].append(d)
    for _, r in fca.iterrows():
        if CVM.DISTRESS_RE.search(str(r.get("Situacao_Emissor") or "")) and pd.notna(r.get("Data_Situacao_Emissor")):
            distress[r["CNPJ_Companhia"]].append(r["Data_Situacao_Emissor"])
    for _, r in idx.iterrows():
        if "RECUPERA" in str(r.get("DENOM_CIA", "")).upper() and pd.notna(r.get("DT_RECEB")):
            distress[r["CNPJ_CIA"]].append(r["DT_RECEB"])
    censor = {}
    for cnpj, m in meta.items():
        d = pd.to_datetime(m["cancel"], errors="coerce")
        if pd.notna(d) and not CVM.DISTRESS_RE.search(m["sit_emissor"]) and "OF[ÍI]CIO" not in m["motivo"].upper():
            censor[cnpj] = d
    return meta, distress, censor


def run_br(limit: Optional[int] = None, verbose: bool = True) -> pd.DataFrame:
    meta, distress, censor = br_universe()
    index = CVM.load_index_all("dfp")
    parecer = CVM.load_parecer_all()
    all_rows: Dict[str, Dict[int, pd.DataFrame]] = defaultdict(dict)
    for y in CVM.dfp_years():
        rows = CVM.load_year("dfp", y)["rows"]
        for k, g in rows.groupby(rows["CNPJ_CIA"].astype(str), observed=True):
            all_rows[k][y] = g
    cnpjs = sorted(all_rows)
    if limit:
        cnpjs = cnpjs[:limit]
    out = []
    t0 = time.time()
    reg_cache: Dict[Tuple[str, int], dict] = {}
    for i, cnpj in enumerate(cnpjs):
        m = meta.get(cnpj, {"sector": "", "name": cnpj})
        if EXCL_BR.search(m.get("sector", "")):
            continue
        try:
            rev = B.cvm_records(all_rows[cnpj], index, "rev")
            pit = B.cvm_records(all_rows[cnpj], index, "pit")
        except Exception:
            continue
        if not rev:
            continue
        ta = [r["v"].get("total_assets") or 0 for r in rev]
        if max(ta) < 2e8:          # R$ 200 million: excludes shells (price-free threshold)
            continue
        tmpl = rev[-1]["template"]
        if tmpl == "bank":
            model = "bank"
        elif tmpl == "insurer":
            model = "insurance_holding" if re.search(r"Emp\. Adm\. Part", m.get("sector", "")) else "insurer"
        else:
            model = "utility" if UTIL_BR.search(m.get("sector", "")) else "general"
        comp = Company(cnpj, m.get("name") or cnpj, "BR", m.get("sector", ""), model,
                       variant="br_no_underwriting" if model == "insurer" else None,
                       cyclical=bool(CYC_BR.search(m.get("sector", ""))))
        zero_cogs = [(r["v"].get("cogs") in (0.0, None)) for r in rev[-10:]]
        comp.no_cogs = model == "general" and sum(zero_cogs) > len(zero_cogs) / 2

        def ext_fn(D, last, _cnpj=cnpj):
            if last is None:
                return {"audit": "missing"}
            return {"audit": B.audit_status(parecer, _cnpj, last["fy_end"]),
                    "distress": next((f"RJ/bankruptcy {str(d)[:10]}" for d in distress.get(_cnpj, []) if d <= D), None)}

        reg_fn = None
        if model == "bank":
            def reg_fn(D, _cnpj=cnpj, _name=m.get("name") or ""):
                am = (D.year) * 100 + 6        # June of the evaluation year (published well before December)
                key = (_cnpj, am)
                if key not in reg_cache:
                    try:
                        reg_cache[key] = B.bank_reg_v10(_cnpj, _name, am)
                    except Exception:
                        reg_cache[key] = {}
                return reg_cache[key]
        out += evaluate(comp, pit, rev, ext_fn, reg_fn, distress.get(cnpj, []), censor.get(cnpj), cnpj, "BR")
        if verbose and i % 50 == 0:
            print(f"BR {i}/{len(cnpjs)} rows={len(out)} {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(out)
    df.to_pickle(WORK_DIR / "bt_br.pkl")
    return df


# ------------------------------------------------------------------ United States
def _us_meta(cik: int) -> Optional[dict]:
    s = SEC.submissions(cik)
    if not s:
        return None
    try:
        sic = int(s.get("sic") or 0)
    except ValueError:
        sic = 0
    d103 = [pd.Timestamp(d) for f, d, it in s["_filings"] if f.startswith("8-K") and it and "1.03" in str(it)]
    dereg = [pd.Timestamp(d) for f, d, it in s["_filings"] if f in ("15-12G", "15-12B", "15-15D", "25-NSE", "25")]
    forms = {f for f, _, _ in s["_filings"]}
    return {"sic": sic, "name": s.get("name"), "d103": d103, "dereg": min(dereg) if dereg else None,
            "annual_only": ("20-F" in forms or "40-F" in forms) and "10-Q" not in forms}


def _us_worker(ciks: List[int]) -> List[dict]:
    out = []
    for cik in ciks:
        try:
            meta = _us_meta(cik)
            if not meta:
                continue
            sic = meta["sic"]
            if sic in (6770, 6798, 9995) or (6000 <= sic <= 6799 and not (6300 <= sic <= 6411) and not (6200 <= sic <= 6299)):
                continue
            facts = SEC.company_facts(cik)
            if not facts:
                continue
            rev = C.sec_company_records(facts, "rev")
            if len(rev) < 3:
                continue
            ta = [r["v"].get("total_assets") or 0 for r in rev]
            if rev[-1]["currency"] == "USD" and max(ta) < V["us_min_assets_usd"]:
                continue
            pit = C.sec_company_records(facts, "pit")
            for recs in (rev, pit):
                C.apply_evidence_rule(recs, C.OPTIONAL_SEC, zero_is_gap=("capex", "da"))
            model = "utility" if sic in UTIL_SIC else ("insurer" if 6300 <= sic <= 6411 else "general")
            comp = Company(str(cik), meta["name"] or str(cik), "US", str(sic), model, cyclical=CYC_SIC(sic))
            nc = [(r["v"].get("cogs") is None and r["prov"].get("gross_profit") is None) for r in rev[-10:]]
            comp.no_cogs = model == "general" and sum(nc) > len(nc) / 2
            censor = None
            if meta["dereg"] is not None and not meta["d103"]:
                censor = meta["dereg"]

            def ext_fn(D, last, _m=meta):
                lo = D - pd.DateOffset(months=24)
                hit = next((d for d in _m["d103"] if lo < d <= D), None)
                return {"audit": "not_applicable", "distress": f"8-K 1.03 {str(hit)[:10]}" if hit else None,
                        "annual_only": _m["annual_only"]}

            out += evaluate(comp, pit, rev, ext_fn, None, meta["d103"], censor, str(cik), "US")
        except Exception:
            continue
    return out


def run_us(workers: int = 10, limit: Optional[int] = None, verbose: bool = True) -> pd.DataFrame:
    ciks = SEC.facts_ciks()
    if limit:
        ciks = ciks[:limit]
    chunks = [ciks[i:i + 200] for i in range(0, len(ciks), 200)]
    out = []
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_us_worker, ch) for ch in chunks]
        for k, f in enumerate(as_completed(futs)):
            out += f.result()
            if verbose and k % 10 == 0:
                print(f"US chunks {k + 1}/{len(chunks)} rows={len(out)} {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(out)
    df.to_pickle(WORK_DIR / "bt_us.pkl")
    return df


# ------------------------------------------------------------------ analysis
def wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (c - h, c + h)


def event_table(df: pd.DataFrame, years: Tuple[int, int], track: str, by: Optional[str] = None) -> pd.DataFrame:
    d = df[(df["track"] == track) & df["D"].between(*years) & df["rating"].apply(lambda x: isinstance(x, (int, np.integer))) & df["observed"]]
    keys = ["rating"] + ([by] if by else [])
    rows = []
    for k, g in d.groupby(keys):
        n, e = len(g), int(g["event"].sum())
        lo, hi = wilson(e, n)
        rows.append({**dict(zip(keys, k if isinstance(k, tuple) else (k,))), "n": n, "events": e,
                     "rate": e / n if n else float("nan"), "ci_lo": lo, "ci_hi": hi})
    return pd.DataFrame(rows)


def spearman(df: pd.DataFrame, years: Tuple[int, int], track: str) -> dict:
    from scipy.stats import spearmanr
    d = df[(df["track"] == track) & df["D"].between(*years) & df["roic5"].notna() & df["s_inf"].notna() &
           df["rating"].apply(lambda x: isinstance(x, (int, np.integer)))]
    if len(d) < 10:
        return {"n": len(d)}
    r = spearmanr(d["s_inf"], d["roic5"])
    med = d.groupby("rating")["roic5"].median().to_dict()
    return {"n": len(d), "rho": float(r.correlation), "p": float(r.pvalue), "median_future_roic_by_star": med}


def transitions(df: pd.DataFrame, track: str) -> dict:
    d = df[(df["track"] == track) & df["rating"].apply(lambda x: isinstance(x, (int, np.integer)))][["id", "D", "rating"]]
    nxt = d.copy()
    nxt["D"] -= 1
    j = d.merge(nxt, on=["id", "D"], suffixes=("", "_next"))
    if j.empty:
        return {}
    within1 = float((abs(j["rating"] - j["rating_next"]) <= 1).mean())
    mat = pd.crosstab(j["rating"], j["rating_next"], normalize="index").round(3)
    return {"n": len(j), "within_one_star": within1, "matrix": mat.to_dict()}


def logistic(df: pd.DataFrame, years: Tuple[int, int], track: str) -> dict:
    """event ~ stars + country(US) + model dummies, maximum likelihood (scipy)."""
    from scipy.optimize import minimize
    d = df[(df["track"] == track) & df["D"].between(*years) & df["observed"] &
           df["rating"].apply(lambda x: isinstance(x, (int, np.integer)))].copy()
    if len(d) < 50:
        return {"n": len(d)}
    X = pd.DataFrame({"const": 1.0, "stars": d["rating"].astype(float), "US": (d["country"] == "US").astype(float)})
    for mname in ("utility", "bank", "insurer", "insurance_holding"):
        if (d["model"] == mname).sum() >= 20:
            X[mname] = (d["model"] == mname).astype(float)
    y = d["event"].astype(float).values
    Xv = X.values

    def nll(b):
        z = Xv @ b
        return float(np.sum(np.logaddexp(0, z) - y * z))

    def grad(b):
        p = 1 / (1 + np.exp(-(Xv @ b)))
        return Xv.T @ (p - y)

    res = minimize(nll, np.zeros(Xv.shape[1]), jac=grad, method="BFGS")
    b = res.x
    p = 1 / (1 + np.exp(-(Xv @ b)))
    W = p * (1 - p)
    cov = np.linalg.pinv(Xv.T @ (Xv * W[:, None]))
    se = np.sqrt(np.diag(cov))
    from scipy.stats import norm
    zs = b / se
    return {"n": int(len(d)), "coef": {c: {"b": float(bi), "se": float(si), "p": float(2 * (1 - norm.cdf(abs(zi))))}
                                    for c, bi, si, zi in zip(X.columns, b, se, zs)}}


def kaplan_meier(df: pd.DataFrame, years: Tuple[int, int], track: str) -> dict:
    """Secondary: survival to the first event within 3 years, censoring short histories."""
    d = df[(df["track"] == track) & df["D"].between(*years) & df["rating"].apply(lambda x: isinstance(x, (int, np.integer)))]
    out = {}
    for star, g in d.groupby("rating"):
        # discrete annual KM using n_future as exposure, event at first event year unknown -> conservative: year 3
        n = len(g)
        ev = g["event"].astype(bool)
        exp_years = g["n_future"].clip(upper=3)
        at_risk = n
        s = 1.0
        for t in (1, 2, 3):
            d_t = int(((exp_years == t) & ev).sum()) if t < 3 else int(((exp_years >= 3) & ev).sum())
            c_t = int(((exp_years == t) & ~ev).sum()) if t < 3 else 0
            if at_risk > 0:
                s *= 1 - d_t / at_risk
            at_risk -= d_t + c_t
        out[int(star)] = {"n": n, "survival_3y": s}
    return out
