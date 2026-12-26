"""v1.1.1 technical audit of v1.1 (all assets, not only the reported examples).

Writes audit_v111.json: regulatory entity matches (dashboard and every BR bank of the backtests), statement
staleness, non-performing share age, confidence consistency, G3, hash consistency and SEC coverage.
Read-only with respect to v1.1 artifacts.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict

import pandas as pd

from . import baseline as BL
from . import build as B
from . import sources_cvm as CVM
from . import sources_reg as REG
from . import sources_sec as SEC
from .config import OUT_DIR, WORK_DIR


def _j(name):
    p = OUT_DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def regulatory_dashboard(v11: dict, v111: dict) -> list:
    rows = []
    for t, r in v11.items():
        if r.get("base_model") != "bank":
            continue
        a = r["versions"]["L5"]
        b = v111.get(t, {}).get("versions", {}).get("L5", {})
        ra, rb = a.get("regulatory") or {}, b.get("regulatory") or {}
        rows.append({"ticker": t, "cnpj": r.get("cnpj"),
                     "v11_codes": ra.get("codes"), "v111_codes": rb.get("codes"),
                     "v11_npl": {k: (ra.get("npl") or {}).get(k) for k in ("anomes", "npl_eh", "source")},
                     "v11_npl_scored": (a.get("indicators") or {}).get("npl", {}).get("points_inf") is not None if a.get("indicators") else None,
                     "v111_npl": {k: (rb.get("npl") or {}).get(k) for k in ("anomes", "npl_eh")},
                     "v111_npl_context": {k: (rb.get("npl_context") or {}).get(k) for k in ("anomes", "npl_eh", "age_months", "entity_consistency", "not_scored")},
                     "v111_res4966_context": rb.get("credit_quality_4966_context"),
                     "v11_capital": (a.get("capital") or {}).get("source") if isinstance(a.get("capital"), dict) else None,
                     "v111_capital": (b.get("capital") or {}).get("source") if isinstance(b.get("capital"), dict) else None,
                     "v111_capital_context": ((rb.get("capital_context") or {}).get("source")),
                     "v11_rating": a.get("rating"), "v111_rating": b.get("rating"), "v111_display": b.get("display")})
    return rows


def duplicate_codes(rows: list, key: str) -> dict:
    by = defaultdict(set)
    for r in rows:
        c = (r.get(key) or {})
        if c and c.get("prudential"):
            by[c["prudential"]].add(r["ticker"])
    return {k: sorted(v) for k, v in by.items() if len(v) > 1}


def regulatory_backtest() -> dict:
    """Every BR bank-model company of the v1.1 backtests, at each evaluation's IF.data quarter: v1.1 matcher (root,
    member, name, first word) vs v1.1.1 (root, member, unambiguous name; name = partial). Counts the evaluations
    whose v1.1 NPL came from an entity not shown to be the rated one."""
    frames = [pd.read_pickle(WORK_DIR / f"bt11_br_{t}.pkl") for t in ("cal", "rep") if (WORK_DIR / f"bt11_br_{t}.pkl").exists()]
    d = pd.concat(frames)
    b = d[(d["base_model"] == "bank") & (d["spec"] == "L5") & (d["track"] == "pit")][["id", "D", "rating"]].drop_duplicates(["id", "D"])
    cad = CVM.load_cadastro()
    names = dict(zip(cad["CNPJ_CIA"], cad["DENOM_SOCIAL"]))
    out, cnt = [], Counter()
    for _, r in b.iterrows():
        am = int(r["D"]) * 100 + 6
        root = B._cnpj_root(r["id"])
        nm = names.get(r["id"], "") or ""
        old = REG.conglomerates_for_root_v10(root, am, name_hint=nm)
        if old.get("prudential") is None and nm:
            old = REG.conglomerates_for_root_v10(root, am, name_hint=nm.split()[0])
        new = REG.conglomerates_for_root(root, am, name_hint=nm)
        same = (old.get("prudential"), old.get("financial")) == (new.get("prudential"), new.get("financial"))
        kind = ("same" if same else "changed") + f":{old.get('match')}->{new.get('match')}"
        cnt[kind] += 1
        if not same or old.get("match") == "name":
            out.append({"cnpj": r["id"], "name": nm, "D": int(r["D"]), "v11": old, "v111": new,
                        "v11_rating": r["rating"] if isinstance(r["rating"], (int,)) else str(r["rating"])})
    return {"evaluations": int(len(b)), "companies": int(b["id"].nunique()), "by_kind": dict(cnt), "cases": out[:60]}


def staleness(v11: dict, v111: dict) -> list:
    rows = []
    for t, r in v11.items():
        a = r.get("versions", {}).get("L5", {})
        b = v111.get(t, {}).get("versions", {}).get("L5", {})
        la, lb = a.get("last_fy"), b.get("last_fy")
        if la is None and lb is None:
            continue
        latest = None
        if r.get("market") == "US" and r.get("cik"):
            s = SEC.submissions(int(r["cik"])) or {}
            ann = [rd for f, fd, rd in s.get("_report_dates", []) if f in ("10-K", "20-F", "40-F") and rd]
            latest = max(ann) if ann else None
        rows.append({"ticker": t, "market": r.get("market"), "v11_last_fy": la, "v111_last_fy": lb, "latest_annual_filed": latest,
                     "v11_stale": bool(latest and la and str(la)[:10] < latest),
                     "v111_stale": bool(latest and lb and str(lb)[:10] < latest)})
    return rows


def confidence(v11: dict, v111: dict) -> dict:
    out = {"v11": Counter(), "v111": Counter(), "v11_high_contradictions": [], "v111_high_contradictions": []}
    for t, r in v11.items():
        for tag, src in (("v11", v11), ("v111", v111)):
            x = src.get(t, {}).get("versions", {}).get("L5", {})
            if not isinstance(x.get("rating"), int):
                continue
            gap = (x.get("rating_max") or x["rating"]) - x["rating"]
            det = "indeterminate" if gap >= 2 else "data-limited" if gap == 1 else "determined"
            out[tag][f"{det}:{x.get('confidence')}"] += 1
            crit = any(l.get("kind") == "data" and l.get("code") not in ("score", "requirements") for l in (x.get("limiters") or []))
            if x.get("confidence") == "High" and (gap >= 1 or crit):
                out[f"{tag}_high_contradictions"].append({"ticker": t, "display": x.get("display"), "presumed_gate": crit})
    out["v11"], out["v111"] = dict(out["v11"]), dict(out["v111"])
    return out


def sec_coverage() -> dict:
    con = sqlite3.connect(f"file:{SEC.NUM_SUPP_DB.as_posix()}?mode=ro", uri=True)
    con.execute(f"ATTACH DATABASE 'file:{SEC.PRE_DB.as_posix()}?mode=ro' AS pre")
    rows = con.execute("SELECT s.form, substr(s.filed,1,4), count(*), count(distinct s.cik) FROM missing m JOIN pre.sub s ON s.accn = m.accn "
                       "WHERE m.accn IN (SELECT DISTINCT accn FROM num) GROUP BY 1, 2").fetchall()
    tot = con.execute("SELECT count(*), (SELECT count(distinct accn) FROM num) FROM missing").fetchone()
    return {"missing_primary_filings": tot[0], "recovered_with_values": tot[1],
            "recovered_by_form_year": [{"form": f, "year": y, "filings": n, "companies": c} for f, y, n, c in rows]}


def npl_sensitivity() -> list:
    """Informative only (not adopted): the BR banks' L5 rating if the Res. 4.966 problem-assets share were scored with
    the E-H anchors, next to the v1.1.1 rating (E-H not scored when older than 15 months)."""
    import io
    from contextlib import redirect_stdout
    from . import evaluate as EV
    from . import spec as SP
    from .universe import dashboard_universe
    cs = [c for c in dashboard_universe() if c.model == "bank" and c.market == "BR"]
    B.resolve_identities(cs)
    cad = CVM.load_cadastro()
    ctx = {"rows": B.load_cvm_rows({c.cnpj for c in cs if c.cnpj}), "index": CVM.load_index_all("dfp"), "parecer": CVM.load_parecer_all(),
           "cad": cad, "fca_hist": CVM.load_fca_status_history(), "anomes": B.latest_ifdata_quarter(), "itr_index": CVM.load_index_all("itr"),
           "sector": {}, "q3": {}}
    cn = {c.cnpj for c in cs if c.cnpj}
    for y in CVM.itr_years():
        rows = CVM.load_itr_q3(y)["rows"]
        sub = rows[rows["CNPJ_CIA"].astype(str).isin(cn)]
        ctx["q3"][y] = {k: g for k, g in sub.groupby(sub["CNPJ_CIA"].astype(str), observed=True)}
    out = []
    for c in cs:
        with redirect_stdout(io.StringIO()):
            cd, why = B.company_data(c, ctx)
        if cd is None:
            continue
        reg = cd.reg_fn(None) or {}
        base = EV.rate(cd, None, "rev", {"L5": SP.get("L5")})["L5"]
        row = {"ticker": c.ticker, "v111": base.get("rating"), "v111_display": base.get("display"),
               "eh_2024_12": (reg.get("npl_context") or reg.get("npl") or {}).get("npl_eh"),
               "problem_assets_share": (reg.get("credit_quality_4966_context") or {}).get("problem_assets_share"),
               "delinquency_share": (reg.get("credit_quality_4966_context") or {}).get("delinquency_share")}
        for key, lab in (("eh_2024_12", "if_stale_eh_scored"), ("problem_assets_share", "if_problem_assets_scored")):
            if row.get(key) is None:
                continue
            r2 = dict(reg)
            r2["npl"] = {"npl_eh": row[key], "anomes": 0}
            cd.reg_fn = lambda D, _r=r2: _r
            x = EV.rate(cd, None, "rev", {"L5": SP.get("L5")})["L5"]
            row[lab] = x.get("display") or x.get("rating")
            cd.reg_fn = lambda D, _r=reg: _r
        out.append(row)
    return out


def run() -> dict:
    v11 = _j("snapshot_v11.json").get("companies", {})
    v111 = _j("snapshot_v111.json").get("companies", {})
    reg = regulatory_dashboard(v11, v111)
    sc11, sc111 = _j("selfcheck_v11.json"), _j("selfcheck_v111.json")
    sp = WORK_DIR / "seed_exposure_v111.json"
    seed = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else None
    mp = WORK_DIR / "sec_missing_v111.json"
    miss = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else []
    res = {
        "item1_regulatory": {"dashboard": reg, "v11_duplicate_prudential_codes": duplicate_codes(reg, "v11_codes"),
                             "v111_duplicate_prudential_codes": duplicate_codes(reg, "v111_codes"),
                             "backtest_br_banks": regulatory_backtest()},
        "item3_npl_sensitivity": npl_sensitivity(),
        "item2_staleness": staleness(v11, v111),
        "item2_sec_coverage": {**sec_coverage(),
                               "missing_in_company_facts_by_form_year_fsds": dict(Counter(f"{x['form']}|{x['filed'][:4]}|{'fsds' if x['in_fsds'] else 'no_xbrl_or_coregistrant'}" for x in miss))},
        "item4_confidence": confidence(v11, v111),
        "item5_g3": {"v11": sc11.get("G3"), "v111": sc111.get("G3")},
        "item6_hashes": {"v11": BL.audit_v11_hashes(),
                         "v111": BL.verify_freeze("v1.1.1") if BL.freeze_manifest_path("v1.1.1").exists() else None,
                         "snapshot_v11_spec_hash_recorded": _j("snapshot_v11.json").get("spec_hashes"),
                         "snapshot_v11_built_at_local": _j("snapshot_v11.json").get("built_at"),
                         "determinism_v111": _j("determinism_v111.json"),
                         "seed_dependent_revenue_splice_exposure": {"companies": len(seed) if seed is not None else None,
                                                                    "examples": (seed or [])[:15]}},
    }
    (OUT_DIR / "audit_v111.json").write_text(json.dumps({"provenance": BL.provenance(), **res}, indent=1, default=str, ensure_ascii=False),
                                             encoding="utf-8")
    return res


if __name__ == "__main__":
    r = run()
    print(json.dumps({k: (len(v) if isinstance(v, list) else list(v)[:6] if isinstance(v, dict) else v) for k, v in r.items()}, indent=1))
