"""Build and verify the live Fundamentals snapshot: snapshot, selfcheck, g3full, determinism.

Historical calibration, backtests and their sealed cohorts belong to their Git tags,
not the monthly production pipeline.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone

from . import sec_records as SR
from . import spec as SP
from . import __version__
from .config import OUT_DIR, REPO_DIR, methodology_integrity


def activate() -> None:
    from . import canonical as C
    C.COVERAGE_V112 = True
    SR.COVERAGE_V112 = True


def snapshot(tickers=None) -> dict:
    from . import build as B
    activate()
    t0 = time.time()
    integrity = methodology_integrity()
    if not integrity["ok"]:
        raise ValueError(f"Fundamentals runtime integrity failed: {integrity}")
    payload = B.build_snapshot(tickers=tickers or None)
    payload["pipeline"] = payload["methodology_version"] = __version__
    payload["built_at"] = datetime.now().isoformat(timespec="seconds")
    head, dirty = None, None
    if (REPO_DIR / ".git").exists():
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_DIR, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "fundamentals"], cwd=REPO_DIR, text=True).splitlines()
    payload["provenance"] = {"methodology_version": "v" + __version__, "spec_file": SP.REVISION_FILE,
                             "spec_sha256": integrity["spec_sha256"], "code_sha256": integrity["frozen_code_sha256"],
                             "git_head": head, "package_clean": not dirty if dirty is not None else None,
                             "package_dirty": [line[3:] for line in dirty] if dirty is not None else None,
                             "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    payload["elapsed_s"] = round(time.time() - t0, 1)
    name = "snapshot_v12.json" if not tickers else "snapshot_v12_partial.json"
    (OUT_DIR / name).write_text(json.dumps(payload, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    return payload


def _g3(ticker):
    activate()
    from .selfcheck import g3_company
    return g3_company(ticker)


def g3full(workers: int = 8) -> dict:
    from concurrent.futures import ProcessPoolExecutor
    from .universe import dashboard_universe
    activate()
    ticks = [c.ticker for c in dashboard_universe() if c.market == "US" and c.model in ("general", "utility", "bank", "insurer", "insurance_holding")]
    with ProcessPoolExecutor(max_workers=workers, initializer=activate) as ex:
        res = list(ex.map(_g3, ticks))
    tot = {"companies": len([r for r in res if r["tests"]]), "tests": sum(r["tests"] for r in res),
           "violations": [(r["ticker"],) + tuple(v) for r in res for v in r["violations"]],
           "limit_cases": [(r["ticker"],) + tuple(v) for r in res for v in r["limit_cases"]],
           "errors": {r["ticker"]: r["error"] for r in res if r.get("error")}}
    (OUT_DIR / "g3full_v12.json").write_text(json.dumps(tot, indent=1, default=str), encoding="utf-8")
    print({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in tot.items()})
    return tot


def selfcheck() -> dict:
    from . import selfcheck as S
    activate()
    r = S.run(out_name="selfcheck_v12.json", verbose=False)
    print({k: (v["tests"], len(v["violations"]), len(v["limit_cases"])) for k, v in r.items() if isinstance(v, dict) and "tests" in v})
    print({k: v.get("ok") for k, v in r.items() if isinstance(v, dict) and "ok" in v})
    return r


def determinism(seeds=("1", "2")) -> dict:
    import os
    import subprocess
    outs = {}
    for sd in seeds:
        env = {**os.environ, "PYTHONHASHSEED": sd, "PYTHONIOENCODING": "utf-8"}
        subprocess.run([sys.executable, "-m", "fundamentals.run12", "snapshot"], env=env, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        d = json.loads((OUT_DIR / "snapshot_v12.json").read_text(encoding="utf-8"))["companies"]
        outs[sd] = {t: c.get("versions", {}).get("L5") for t, c in d.items()}
    base = outs[seeds[0]]
    diff = sorted(t for t in base if any(json.dumps(base[t], sort_keys=True, default=str) !=
                                         json.dumps(outs[s].get(t), sort_keys=True, default=str) for s in seeds[1:]))
    res = {"seeds": list(seeds), "companies": len(base), "differing": diff, "ok": not diff}
    (OUT_DIR / "determinism_v12.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(res)
    return res


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snapshot"
    if cmd == "snapshot":
        snapshot(sys.argv[2:] or None)
    elif cmd == "g3full":
        g3full()
    elif cmd == "selfcheck":
        selfcheck()
    elif cmd == "determinism":
        determinism()
    else:
        raise SystemExit("Expected snapshot, g3full, selfcheck or determinism")
