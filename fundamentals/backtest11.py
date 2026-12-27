"""Point-in-time validation, v1.1 (plan sections 7-11).

* Every ladder rung (L1..L5) is scored on the same company-dates and judged against identical
  outcomes (restated records, v1.0 spec on pipeline 1.1).
* Seal: before the v1.1 freeze only D <= 2015 is evaluated (calibration); later years need the
  freeze manifest (baseline.assert_unsealed).
* PIT for every rung; REV for L1 and L5 (restatement comparison).
"""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import baseline as BL
from . import build as B
from . import canonical as C
from . import evaluate as EV
from . import events as E
from . import metrics as MT
from . import sec_records as SR
from . import sources_cvm as CVM
from . import sources_sec as SEC
from . import spec as SP
from .backtest import CYC_BR, CYC_SIC, EXCL_BR, UTIL_BR, UTIL_SIC, _us_meta, br_universe
from .config import PKG_DIR, WORK_DIR, load_spec
from .universe import Company

LADDER = ("L1", "L2", "L3", "L4", "L5")
REV_SPECS = ("L1", "L5")
CAL_YEARS = list(range(2012, 2016))
ALL_YEARS = list(range(2012, 2026))
SECT = load_spec("sectors_common.json")



# output file prefix: "bt11" = archived v1.1 runs (never overwritten), "bt111" = v1.1.1
PREFIX = "bt11"

def sector_from_sic(sic: int) -> str:
    for lo, hi, s in SECT["sic"]:
        if lo <= sic <= hi:
            return s
    return "Other"


def sector_from_cvm(setor: str) -> str:
    for pat, s in SECT["cvm"]:
        if re.search(pat, setor or "", re.I):
            return s
    return "Other"


def _specs():
    return {n: SP.get(n) for n in LADDER}


PROSPECTIVE_D: Optional[pd.Timestamp] = None      # set by prospective(): rate only at that date, no outcomes


def evaluate_company(cd: EV.CompanyData, years: List[int], meta: dict, truth_recs: List[dict],
                     distress: List[pd.Timestamp], d204: List[pd.Timestamp], censor: Optional[pd.Timestamp]) -> List[dict]:
    specs = _specs()
    rows = []
    if PROSPECTIVE_D is not None:
        D = PROSPECTIVE_D
        rt = EV.records_at(cd, D, "pit")
        if not rt[0]:
            return rows
        res = EV.rate(cd, D, "pit", {n: specs[n] for n in ("L1", "L5")}, recs_ttm=rt)
        for n, sc in res.items():
            sc.pop("_mi", None)
            rows.append({**meta, "spec": n, "model": sc.get("model"), "D": D.strftime("%Y-%m-%d"), "track": "pit",
                         "rating": sc.get("rating"), "rating_max": sc.get("rating_max"), "display": sc.get("display"),
                         "s_inf": sc.get("s_inf"), "s_sup": sc.get("s_sup"), "coverage": sc.get("coverage"),
                         "confidence": sc.get("confidence"), "na_reason": sc.get("na_reason"),
                         "last_fy": str(max(r["fy_end"] for r in rt[0]))[:10]})
        return rows
    # outcomes (truth): restated records, v1.0 spec on pipeline 1.1, base model
    with SP.using(specs["L1"]):
        comp_t = Company(cd.comp.ticker, cd.comp.name, cd.comp.market, cd.comp.industry, cd.comp.model,
                         variant=cd.comp.variant, cyclical=cd.comp.cyclical)
        comp_t.no_cogs = cd.comp.no_cogs
        mi = MT.compute(truth_recs, comp_t, asof=None, track="rev", mode="inf")
    fy = E.fy_table(mi, truth_recs)
    for Y in years:
        D = pd.Timestamp(f"{Y}-12-31")
        if censor is not None and censor < D:
            continue
        rt_rev = EV.records_at(cd, D, "rev")
        if not rt_rev[0]:
            continue
        t_end = max(r["fy_end"] for r in rt_rev[0])
        out = E.outcomes(fy, t_end, D, distress, d204, cd.comp.model)
        size = (rt_rev[0][-1]["v"].get("total_assets") or 0.0)
        for track in ("pit", "rev"):
            rt = rt_rev if track == "rev" else EV.records_at(cd, D, "pit")
            if not rt[0]:
                continue
            use = {n: s for n, s in specs.items() if track == "pit" or n in REV_SPECS}
            res = EV.rate(cd, D, track, use, recs_ttm=rt)
            for n, sc in res.items():
                mi_ = sc.pop("_mi")
                rating = sc.get("rating")
                rmax = sc.get("rating_max", rating)
                det = None
                if isinstance(rating, int):
                    det = "determined" if rmax == rating else ("limited" if rmax - rating == 1 else "indeterminate")
                rows.append({**meta, "spec": n, "model": sc.get("model"), "D": Y, "track": track, "rating": rating,
                             "rating_max": rmax if isinstance(rating, int) else None, "determination": det,
                             "s_inf": sc.get("s_inf"), "s_sup": sc.get("s_sup"), "coverage": sc.get("coverage"),
                             "confidence": sc.get("confidence"), "n_years": sc.get("n_years"),
                             "ttm_required": sc.get("ttm_required"), "ttm_available": sc.get("ttm_available"),
                             "pit_gaps": sc.get("pit_gaps", 0), "na_reason": sc.get("na_reason"), "t_end": t_end.year,
                             "size_lc": size, "bounded": bool(mi_.get("bounded")), "limiter_kinds": ",".join(sorted({l["kind"] for l in sc.get("limiters") or []})),
                             **out})
    return rows


# ------------------------------------------------------------------ Brazil
def run_br(years: Optional[List[int]] = None, limit: Optional[int] = None, verbose: bool = True, tag: str = "cal") -> pd.DataFrame:
    years = years or CAL_YEARS
    BL.assert_unsealed(years)
    meta_all, distress, censor = br_universe()
    cad = CVM.load_cadastro()
    categ = {r["CNPJ_CIA"]: (r["CATEG_REG"] if isinstance(r["CATEG_REG"], str) else "") for _, r in cad.iterrows()}
    index = CVM.load_index_all("dfp")
    itr_index = CVM.load_index_all("itr")
    parecer = CVM.load_parecer_all()
    all_rows: Dict[str, Dict[int, pd.DataFrame]] = defaultdict(dict)
    for y in CVM.dfp_years():
        rows = CVM.load_year("dfp", y)["rows"]
        for k, g in rows.groupby(rows["CNPJ_CIA"].astype(str), observed=True):
            all_rows[k][y] = g
    q3: Dict[str, Dict[int, pd.DataFrame]] = defaultdict(dict)
    for y in CVM.itr_years():
        rows = CVM.load_itr_q3(y)["rows"]
        for k, g in rows.groupby(rows["CNPJ_CIA"].astype(str), observed=True):
            q3[k][y] = g
    cnpjs = sorted(all_rows)[:limit] if limit else sorted(all_rows)
    out, t0 = [], time.time()
    reg_cache: Dict[Tuple[str, int], dict] = {}
    for i, cnpj in enumerate(cnpjs):
        m = meta_all.get(cnpj, {"sector": "", "name": cnpj})
        if EXCL_BR.search(m.get("sector", "")):
            continue
        try:
            rev = B.cvm_records(all_rows[cnpj], index, "rev")
            pit = B.cvm_records(all_rows[cnpj], index, "pit")
        except Exception:
            continue
        if not rev or max((r["v"].get("total_assets") or 0) for r in rev) < 2e8:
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
        zc = [(r["v"].get("cogs") in (0.0, None)) for r in rev[-10:]]
        comp.no_cogs = model == "general" and sum(zc) > len(zc) / 2
        cd = EV.CompanyData(comp=comp, source="CVM", cvm_recs={"rev": rev, "pit": pit},
                            cvm_ttm={"rev": C.cvm_ttm_records(q3.get(cnpj, {}), itr_index, rev, cnpj),
                                     "pit": C.cvm_ttm_records(q3.get(cnpj, {}), itr_index, pit, cnpj)},
                            ttm_exist=C.ttm_existence_cvm(itr_index, cnpj), cvm_sector=m.get("sector", ""))

        def ext_fn(D, last, _c=cnpj):
            if last is None:
                return {"audit": "missing"}
            return {"audit": B.audit_status(parecer, _c, last["fy_end"]),
                    "distress": next((f"RJ/bankruptcy {str(d)[:10]}" for d in distress.get(_c, []) if D is not None and d <= D), None)}
        cd.ext_fn = ext_fn
        if model == "bank":
            def reg_fn(D, _c=cnpj, _n=m.get("name") or ""):
                am = (D.year if D is not None else 2026) * 100 + 6
                if (_c, am) not in reg_cache:
                    try:
                        reg_cache[(_c, am)] = B.bank_reg(_c, _n, am, ref=D)
                    except Exception:
                        reg_cache[(_c, am)] = {"pipeline": "1.1"}
                return reg_cache[(_c, am)]
            cd.reg_fn = reg_fn
        meta = {"id": cnpj, "country": "BR", "base_model": model, "cyclical": comp.cyclical,
                "sector": sector_from_cvm(m.get("sector", "")), "category": categ.get(cnpj, ""), "currency": "BRL"}
        try:
            out += evaluate_company(cd, years, meta, rev, distress.get(cnpj, []), [], censor.get(cnpj))
        except Exception as exc:
            if verbose:
                print("BR error", cnpj, type(exc).__name__, exc, flush=True)
        if verbose and i % 100 == 0:
            print(f"BR {i}/{len(cnpjs)} rows={len(out)} {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(out)
    df.to_pickle(WORK_DIR / f"{PREFIX}_br_{tag}.pkl")
    return df


# ------------------------------------------------------------------ United States
def _us_worker(args) -> List[dict]:
    ciks, years, banks = args
    out = []
    for cik in ciks:
        try:
            meta = _us_meta(cik)
            if not meta:
                continue
            sic = meta["sic"]
            is_bank = 6020 <= sic <= 6036 or sic in (6712,)
            if banks != is_bank:
                continue
            if not banks and (sic in (6770, 6798, 9995) or (6000 <= sic <= 6799 and not (6300 <= sic <= 6411) and not (6200 <= sic <= 6299))):
                continue
            facts = SEC.company_facts_supplemented(cik)      # v1.1.1: + FS Data Sets supplement
            if not facts:
                continue
            book = SR.build_book(facts)
            if book is None or len(book["years"]) < 3:
                continue
            subs = SEC.submissions(cik)
            model = "bank" if banks else ("utility" if sic in UTIL_SIC else ("insurer" if 6300 <= sic <= 6411 else "general"))
            comp = Company(str(cik), meta["name"] or str(cik), "US", str(sic), model, cyclical=CYC_SIC(sic))
            cd = EV.CompanyData(comp=comp, source="SEC", books=[(book, SEC.presented_tags(cik))],
                                q_filings=EV.sec_q_filings(subs), sic=sic)
            truth, _, _ = EV.records_at(cd, None, "rev")
            if len(truth) < 3:
                continue
            if truth[-1]["currency"] == "USD" and max((r["v"].get("total_assets") or 0) for r in truth) < 1e8:
                continue
            nc = [(r["v"].get("cogs") is None and r["v"].get("gross_profit") is None) for r in truth[-10:]]
            comp.no_cogs = model == "general" and sum(nc) > len(nc) / 2
            d204 = [pd.Timestamp(d) for f, d, it in subs["_filings"] if f.startswith("8-K") and it and "2.04" in str(it)] if subs else []
            censor = meta["dereg"] if (meta["dereg"] is not None and not meta["d103"]) else None

            def ext_fn(D, last, _m=meta):
                lo = D - pd.DateOffset(months=24)
                hit = next((d for d in _m["d103"] if lo < d <= D), None)
                return {"audit": "not_applicable", "distress": f"8-K 1.03 {str(hit)[:10]}" if hit else None,
                        "annual_only": _m["annual_only"]}
            cd.ext_fn = ext_fn
            if banks:
                cd.reg_fn = lambda D: {"pipeline": "1.1"}
            m = {"id": str(cik), "country": "US", "base_model": model, "cyclical": comp.cyclical,
                 "sector": sector_from_sic(sic), "category": "", "currency": truth[-1]["currency"], "sic": sic}
            out += evaluate_company(cd, years, m, truth, meta["d103"], d204, censor)
        except Exception as exc:
            out.append({"id": str(cik), "error": f"{type(exc).__name__}: {exc}"[:200]})
    return out


def run_us(years: Optional[List[int]] = None, workers: int = 10, limit: Optional[int] = None, verbose: bool = True,
           banks: bool = False, tag: str = "cal") -> pd.DataFrame:
    years = years or CAL_YEARS
    BL.assert_unsealed(years if not banks else [2016])     # the US-bank group is evaluated only after the freeze
    ciks = SEC.facts_ciks()
    if limit:
        ciks = ciks[:limit]
    chunks = [(ciks[i:i + 150], years, banks) for i in range(0, len(ciks), 150)]
    out, t0 = [], time.time()
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_us_worker, ch) for ch in chunks]
        for k, f in enumerate(as_completed(futs)):
            out += f.result()
            if verbose and k % 10 == 0:
                print(f"US{'-banks' if banks else ''} chunks {k + 1}/{len(chunks)} rows={len(out)} {time.time() - t0:.0f}s", flush=True)
    df = pd.DataFrame(out)
    if "error" in df.columns:
        errs = df[df["error"].notna()]
        errs.to_csv(WORK_DIR / f"{PREFIX}_us{'_banks' if banks else ''}_{tag}_errors.csv", index=False)
        df = df[df["error"].isna()].drop(columns=["error"])
    df.to_pickle(WORK_DIR / f"{PREFIX}_us{'_banks' if banks else ''}_{tag}.pkl")
    return df


def prospective(D: pd.Timestamp, workers: int = 8) -> pd.DataFrame:
    """Prospective snapshot (plan 11): PIT ratings of the whole validation universe with data filed by D."""
    global PROSPECTIVE_D
    PROSPECTIVE_D = D
    try:
        br = run_br(years=[2015], tag="prospective", verbose=False)
        us = _run_us_prospective(D, workers)
    finally:
        PROSPECTIVE_D = None
    df = pd.concat([br, us], ignore_index=True)
    df.to_pickle(WORK_DIR / f"{PREFIX}_prospective.pkl")
    return df


def _us_worker_prospective(args):
    global PROSPECTIVE_D
    ciks, D = args
    PROSPECTIVE_D = D
    return _us_worker((ciks, [2015], False))


def _run_us_prospective(D, workers):
    ciks = SEC.facts_ciks()
    chunks = [(ciks[i:i + 150], D) for i in range(0, len(ciks), 150)]
    out = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for f in as_completed([ex.submit(_us_worker_prospective, ch) for ch in chunks]):
            out += f.result()
    df = pd.DataFrame(out)
    if "error" in df.columns:
        df = df[df["error"].isna()].drop(columns=["error"])
    return df
