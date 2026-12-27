"""v1.1.1 corrective release: orchestration of the audit, tests, freeze, validation runs and archive.

Every output carries ``provenance`` (spec and code hashes, LF-normalized; git HEAD; whether fundamentals/
was clean). Archived v1.1 files are never overwritten: v1.1.1 writes ``*_v111*`` outputs and ``bt111_*``
backtests. Order (pre-registration discipline): selfcheck -> calibration -> freeze (commit + tag) ->
snapshot, replication, US banks, prospective on the frozen commit -> results -> report -> archive.

    python -m fundamentals.run111 <step>
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from collections import Counter
from contextlib import redirect_stdout

import pandas as pd

from . import analysis11 as A
from . import backtest11 as BT
from . import baseline as BL
from .config import OUT_DIR, REPO_DIR, WORK_DIR

VERSION = "v1.1.1"
BT.PREFIX = "bt111"
A.PREFIX = "bt111"
A.ROIC_WINDOW_FIX = True


def _write(name: str, payload: dict) -> None:
    payload = {"provenance": BL.provenance(), **payload}
    (OUT_DIR / name).write_text(json.dumps(payload, indent=1, default=str, ensure_ascii=False), encoding="utf-8")


def _criteria() -> dict:
    spec = json.loads((BL.PKG_DIR / "methodology_v1_1_1.json").read_text(encoding="utf-8"))
    return spec["validation_v111"]["criteria"]


def step_selfcheck():
    from . import selfcheck11
    r = selfcheck11.run(out_name="selfcheck_v111.json")
    r = json.loads((OUT_DIR / "selfcheck_v111.json").read_text(encoding="utf-8"))
    _write("selfcheck_v111.json", r)
    print({k: (len(v["violations"]) if isinstance(v, dict) and isinstance(v.get("violations"), list) else v.get("ok") if isinstance(v, dict) else v)
           for k, v in r.items() if k not in ("golden", "provenance")})


DET_CODE = r"""
import sys, json, io
from contextlib import redirect_stdout
sys.path.insert(0, r"{repo}")
from fundamentals import build as B
with redirect_stdout(io.StringIO()):
    s = B.build_snapshot_v11(write=False, verbose=False, ladder=("L5",))
out = {{t: {{k: v for k, v in r.get("versions", {{}}).get("L5", {{}}).items()}} for t, r in s["companies"].items()}}
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(out, sort_keys=True, default=str))
"""


def step_determinism(seeds=("1", "2", "3")):
    """Cross-process determinism: the dashboard snapshot (L5) under different PYTHONHASHSEED values must be identical
    (v1.1's in-process test could not see set-order dependence)."""
    code = DET_CODE.format(repo=str(REPO_DIR))
    tmp = WORK_DIR / "det111"
    tmp.mkdir(exist_ok=True)
    procs = []
    for sd in seeds:
        env = {**os.environ, "PYTHONHASHSEED": sd, "PYTHONIOENCODING": "utf-8"}
        procs.append(subprocess.Popen([sys.executable, "-c", code, str(tmp / f"seed{sd}.json")], env=env, cwd=str(REPO_DIR)))
    for p in procs:
        p.wait()
    outs = {sd: json.loads((tmp / f"seed{sd}.json").read_text(encoding="utf-8")) for sd in seeds}
    base = outs[seeds[0]]
    diff = sorted({t for sd in seeds[1:] for t in set(base) | set(outs[sd])
                   if json.dumps(base.get(t), sort_keys=True) != json.dumps(outs[sd].get(t), sort_keys=True)})
    res = {"seeds": list(seeds), "companies": len(base), "differing": diff, "ok": not diff}
    _write("determinism_v111.json", res)
    print(res)


def _g3_company(ticker):
    """Every optional SEC tag x each of the last 8 fiscal years removed, for one company (exhaustive G3)."""
    from . import build as B, selfcheck11 as S, sec_records as SR, sources_sec as SEC, spec as SP
    from .config import load_spec
    from .universe import dashboard_universe
    out = {"ticker": ticker, "tests": 0, "violations": [], "limit_cases": []}
    try:
        c = [x for x in dashboard_universe() if x.ticker == ticker][0]
        c.no_cogs = c.ticker in set(load_spec("overrides.json").get("no_cogs", {}).get("tickers", []))
        B.resolve_identities([c])
        with redirect_stdout(io.StringIO()):
            cd, _ = B.company_data(c, {"anomes": B.latest_ifdata_quarter()})
        if cd is None or cd.source != "SEC":
            return out
        spec = SP.get("L5")
        base = S._score(cd, spec)[4]
        if not isinstance(base.get("rating"), int):
            return out
        b = S._rank(base)
        facts = SEC.company_facts_supplemented(c.cik)
        if SR.COVERAGE_V112:
            facts = B._v112_facts(c.cik, facts)          # v1.1.2: same inputs as the rated company
        book, pres = cd.books[-1]
        recs, _, _ = SR.resolve(book, None, "rev", pres)
        ends = [str(r["fy_end"])[:10] for r in recs][-8:]
        ann = [y["fy_end"] for y in book["years"]]
        for tag in [t for t in S.OPT_SEC_TAGS if t in facts.get("facts", {}).get("us-gaap", {})]:
            # annual presence (non-zero) of the tag; a removal is the documented limit (A5.6) when the removed year is
            # the first or last year of a run of presence (nothing left on one side to show the component existed)
            nz = {y["fy_end"] for y in book["years"] if (y["cand"].get(("us-gaap", tag)) or [[0]])[0][0] not in (0, 0.0)}
            for end in ends:
                r2 = S._rerate_sec(cd, S._drop_fact(facts, tag, end), spec)
                out["tests"] += 1
                if r2 is not None and not S._worse_or_equal(S._rank(r2), b):
                    k = ann.index(end) if end in ann else -1
                    prev_nz = k > 0 and ann[k - 1] in nz
                    next_nz = 0 <= k < len(ann) - 1 and ann[k + 1] in nz
                    edge = end in (ends[0], ends[-1]) or not (prev_nz and next_nz)
                    (out["limit_cases"] if edge else out["violations"]).append((tag, end, b, S._rank(r2)))
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def step_g3full(workers: int = 8):
    from concurrent.futures import ProcessPoolExecutor
    from .universe import dashboard_universe
    ticks = [c.ticker for c in dashboard_universe() if c.market == "US" and c.model in ("general", "utility", "bank", "insurer", "insurance_holding")]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        res = list(ex.map(_g3_company, ticks))
    tot = {"companies": len([r for r in res if r["tests"]]), "tests": sum(r["tests"] for r in res),
           "violations": [(r["ticker"],) + tuple(v) for r in res for v in r["violations"]],
           "limit_cases": [(r["ticker"],) + tuple(v) for r in res for v in r["limit_cases"]],
           "errors": {r["ticker"]: r["error"] for r in res if r.get("error")},
           "rule": "every optional SEC tag x each of the last 8 fiscal years; edge = first/last record year or first/last appearance of the tag (documented limit)"}
    _write("g3full_v111.json", tot)
    print({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in tot.items() if k != "rule"})


def step_cal_br():
    BT.run_br(years=list(range(2012, 2016)), tag="cal")


def step_cal_us():
    BT.run_us(years=list(range(2012, 2016)), workers=8, tag="cal")


def step_cal_results():
    cal = A.stage_results("cal", (2012, 2015), (2012, 2013), reps=200)
    _write("results_v111_cal.json", cal)
    lad = {r["spec"]: r for r in cal["ladder"]}
    print("L5", lad.get("L5"), "adoption", {k: v.get("adopted") for k, v in cal.get("adoption", {}).items()})


def step_freeze():
    cal = json.loads((OUT_DIR / "results_v111_cal.json").read_text(encoding="utf-8"))
    lad = {r["spec"]: r for r in cal["ladder"]}
    summary = {"L5": lad.get("L5"), "spearman_L5": cal["spearman"]["L5"],
               "adoption": {k: v.get("adopted") for k, v in cal.get("adoption", {}).items()},
               "targets_note": "C3 and C4 targets unchanged from the v1.1 freeze (not re-derived); C3 evaluated as planned (upper Wilson bound)"}
    out = BL.freeze_v111(_criteria(), summary, commit=True)
    out["verify"] = BL.verify_freeze("v1.1.1")
    print(json.dumps(out, indent=1))


def step_snapshot():
    from . import build as B
    with redirect_stdout(io.StringIO()):
        p = B.add_interest_estimates(B.build_snapshot_v11(write=False, verbose=False))
    p["methodology_version"] = VERSION
    _write("snapshot_v111.json", p)
    print(len(p["companies"]), "assets -> snapshot_v111.json")


def step_rep_br():
    BT.run_br(years=list(range(2019, 2023)), tag="rep")


def step_rep_us():
    BT.run_us(years=list(range(2019, 2023)), workers=8, tag="rep")


def step_banks():
    BT.run_us(years=list(range(2015, 2023)), workers=8, banks=True, tag="banks")


def step_prospective():
    m = json.loads(BL.freeze_manifest_path("v1.1.1").read_text(encoding="utf-8"))
    D = pd.Timestamp(m["frozen_at"][:10])
    df = BT.prospective(D)
    print("prospective rows", len(df))


def step_results():
    fz = json.loads(BL.freeze_manifest_path("v1.1.1").read_text(encoding="utf-8"))
    rep = A.stage_results("rep", (2019, 2022), (2019, 2020), reps=200)
    rep["criteria_eval"] = A.evaluate_criteria(rep, fz["criteria"])
    _write("results_v111_rep.json", rep)
    db = A.load("banks", banks=True)
    if len(db):
        years = (2015, 2022)
        banks = {"tag": "banks", "years": list(years), "rows": int(len(db)), "companies": int(db["id"].nunique()),
                 "ladder": A._records(A.ladder_summary(db, years, roic_years=(2015, 2020))),
                 "tables": {s: {"event": A._records(A.rate_table(db, years, "event", "pit", s, reps=200)),
                                "adverse": A._records(A.rate_table(db, years, "adverse", "pit", s, observed="observed11", reps=200))} for s in ("L1", "L5")},
                 "spearman": {s: A.spearman_ci(db, (2015, 2020), "pit", s, reps=200) for s in ("L1", "L5")},
                 "na_reasons": db[(db["spec"] == "L5") & (db["track"] == "pit")]["na_reason"].fillna("rated").str.slice(0, 60).value_counts().head(8).to_dict()}
        _write("results_v111_banks.json", banks)
    p = WORK_DIR / "bt111_prospective.pkl"
    if p.exists():
        dp = pd.read_pickle(p)
        d5 = dp[dp["spec"] == "L5"]
        pros = {"D": str(d5["D"].iloc[0]) if len(d5) else None, "companies": int(d5["id"].nunique()),
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "file": p.name,
                "readings": "12 meses (preliminar), 24 meses e 36 meses (primária)",
                "distribution": dict(Counter(str(x) for x in d5["rating"]).most_common()),
                "by_country": {k: int(v) for k, v in d5.groupby("country")["id"].nunique().items()},
                "v1_1_prospective_preserved": {"file": "bt11_prospective.pkl",
                                               "sha256": hashlib.sha256((WORK_DIR / "bt11_prospective.pkl").read_bytes()).hexdigest()}}
        _write("results_v111_prospective.json", pros)
    pairs = {}
    for tag, yrs, ry in (("cal", (2012, 2015), (2012, 2013)), ("rep", (2019, 2022), (2019, 2020))):
        for a, b in (("v1.0", "v1.1"), ("v1.0", "v1.1.1"), ("v1.1", "v1.1.1")):
            pairs[f"{tag}:{a}->{b}"] = A.paired(a, b, tag, yrs, ry)
    _write("results_v111_paired.json", pairs)
    print("results ok", {k: v.get("pass") for k, v in rep["criteria_eval"].items()})


def step_archive():
    files = [OUT_DIR / n for n in ("snapshot_v111.json", "results_v111_cal.json", "results_v111_rep.json", "results_v111_banks.json",
                                   "results_v111_prospective.json", "results_v111_paired.json", "selfcheck_v111.json",
                                   "determinism_v111.json", "g3full_v111.json", "audit_v111.json", "report_v111.html")] + \
            [WORK_DIR / n for n in ("bt111_br_cal.pkl", "bt111_us_cal.pkl", "bt111_br_rep.pkl", "bt111_us_rep.pkl",
                                    "bt111_us_banks_banks.pkl", "bt111_prospective.pkl")] + \
            [BL.freeze_manifest_path("v1.1.1"), BL.PKG_DIR.parent / ".cache" / "fundamentals" / "raw" / "sec" / "fsds_num_supp.sqlite"]
    files = [f for f in files if f.exists()]
    man = {f.relative_to(REPO_DIR).as_posix(): BL.sha256_norm(f) for f in files}
    txt = "".join(f"{v}  {k}\n" for k, v in sorted(man.items()))
    wc = BL.BASELINE_DIR / "v1.1.1"
    wc.mkdir(parents=True, exist_ok=True)
    (wc / "MANIFEST.sha256").write_text(txt, encoding="utf-8", newline="\n")
    ext = BL.EXTERNAL_ROOT / "fundamentals-v1.1.1"
    ext.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ext / "fundamentals-v1.1.1-artifacts.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f.relative_to(REPO_DIR).as_posix())
    (ext / "MANIFEST.sha256").write_text(txt, encoding="utf-8", newline="\n")
    filesmap = {f"fundamentals-v1.1.1/{k}": REPO_DIR / k for k in man if not k.endswith(".sqlite")}
    filesmap["fundamentals-v1.1.1/MANIFEST.sha256"] = wc / "MANIFEST.sha256"
    sha = BL.orphan_branch("baseline/fundamentals-v1.1.1", filesmap,
                           "Fundamentals v1.1.1 artifacts: audit, results, backtests, prospective snapshot, report.\n\n" + BL.CO_AUTHOR)
    if not BL._tag_exists("fundamentals-v1.1.1-results"):
        BL._git("tag", "-a", "fundamentals-v1.1.1-results", sha, "-m", "Fundamentals v1.1.1 artifacts (local; no push)")
    print("archive ok", sha, len(man), "files", hashlib.sha256(txt.encode()).hexdigest())


if __name__ == "__main__":
    t0 = time.time()
    globals()[f"step_{sys.argv[1]}"]()
    print(f"DONE {sys.argv[1]} {time.time() - t0:.0f}s", flush=True)
