"""v1.2 methodology release runner (approved proposals P1-P8 on the v1.1.2 data collection; draft).

python -m fundamentals.run12 snapshot [TICKER ...]   dashboard snapshot, v1.2 methodology on the v1.1.2 data sources
python -m fundamentals.run12 compare                 v1.1.2 vs v1.2 coverage and ratings
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime

from . import sec_records as SR
from . import spec as SP
from .config import OUT_DIR


def activate() -> None:
    from . import canonical as C
    C.COVERAGE_V112 = True
    SR.COVERAGE_V112 = True
    SP.L5_VERSION = "1.2"
    from . import build as B
    B.V12 = True


def snapshot(tickers=None) -> dict:
    from . import build as B
    from .baseline import provenance
    activate()
    t0 = time.time()
    payload = B.build_snapshot_v11(tickers=tickers or None, ladder=("L5",), write=False, verbose=True)
    payload["pipeline"] = "1.2-draft"
    payload["methodology_version"] = "1.2"
    payload["built_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        payload["provenance"] = provenance()
    except Exception as exc:  # provenance is informative here (draft)
        payload["provenance"] = {"error": str(exc)}
    payload["elapsed_s"] = round(time.time() - t0, 1)
    name = "snapshot_v12.json" if not tickers else "snapshot_v12_partial.json"
    (OUT_DIR / name).write_text(json.dumps(payload, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
    return payload


def _cat(v: dict) -> str:
    if v.get("rating") == "—":
        return "not_company"
    if v.get("na_reason"):
        return "N/A"
    d = v.get("display") or ""
    if "Indeterminate" in d:
        return "Indeterminate"
    if "limited" in d:
        return "Limited"
    return "Determined"


def compare(old="snapshot_v112.json", new="snapshot_v12.json") -> dict:
    """v1.1.2 (data baseline) vs v1.2 (approved methodology changes), every asset."""
    a = json.loads((OUT_DIR / old).read_text(encoding="utf-8"))["companies"]
    b = json.loads((OUT_DIR / new).read_text(encoding="utf-8"))["companies"]
    rows, cnt_a, cnt_b = [], {}, {}
    for t in sorted(set(a) | set(b)):
        va = (a.get(t) or {}).get("versions", {}).get("L5", {})
        vb = (b.get(t) or {}).get("versions", {}).get("L5", {})
        ca, cb = _cat(va), _cat(vb)
        cnt_a[ca] = cnt_a.get(ca, 0) + 1
        cnt_b[cb] = cnt_b.get(cb, 0) + 1
        da = va.get("display") or va.get("na_reason") or va.get("rating")
        db = vb.get("display") or vb.get("na_reason") or vb.get("rating")
        if da != db or va.get("model") != vb.get("model"):
            rows.append({"ticker": t, "v112": da, "v12": db, "cat_v112": ca, "cat_v12": cb, "model_v12": vb.get("model"),
                         "variant_v12": vb.get("variant"),
                         "limiters_v12": [x.get("reason") for x in (vb.get("limiters") or [])],
                         "v12_rules": vb.get("v12_rules") or [],
                         "flags_v12": [f for f in (vb.get("flags") or []) if f.startswith(("v12_", "interest_proxy", "ttm_carry",
                                                                                        "npl_4966", "ipo_", "gpa_inapplicable"))]})
    out = {"counts_v112": cnt_a, "counts_v12": cnt_b, "changes": rows}
    (OUT_DIR / "compare_v112_v12.json").write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    return out


def _g3(ticker):
    activate()
    from .run111 import _g3_company
    return _g3_company(ticker)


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
    from . import selfcheck11 as S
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
    elif cmd == "compare":
        r = compare()
        print(json.dumps({k: r[k] for k in ("counts_v112", "counts_v12")}, indent=1))
        for x in r["changes"]:
            print(f"{x['ticker']:11s} {str(x['v112'])[:40]:40s} -> {x['v12']}  [{x.get('model_v12')}] {x.get('v12_rules')}")
