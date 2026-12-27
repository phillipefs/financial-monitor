"""CLI: python -m fundamentals <command>

build [--tickers T ...]   snapshot of the dashboard universe (latest data) -> .cache/fundamentals/out/snapshot.json
explain <ticker>          indicators, points, caps and provenance of one company
selfcheck                 property tests (G1/G2/G3/gates), golden values, determinism, as-of leakage
backtest [br|us|all]      point-in-time validation (PIT and REV tracks)
analysis                  sensitivity, redundancy, inflation (perpetual inventory), lambda, restatements
report                    HTML report -> .cache/fundamentals/out/report.html
cpi                       rebuild fundamentals/cpi_monthly.json from official sources

v1.1 (pipeline 1.1; ladder L1..L5, L5 = v1.1):
build11 [--tickers T ...] snapshot of the dashboard universe for every ladder rung -> snapshot_v11.json
selfcheck11               v1.1 property tests (G1-G5, G2-tag, G2-presentation, sign/identity tests, seal)
backtest11 br|us|banks [--years Y0 Y1] [--tag T]   point-in-time validation (sealed years need the freeze)
analysis11 [--tag T]      results with CIs, parity, decomposition, adoption rule -> results_v11_<tag>.json
report11                  v1.0 x v1.1 comparison report -> report_v11.html
baseline-verify           recompute every hash of the three permanent copies of the v1.0 baseline
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fundamentals")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--tickers", nargs="*")
    e = sub.add_parser("explain")
    e.add_argument("ticker")
    sub.add_parser("selfcheck")
    bt = sub.add_parser("backtest")
    bt.add_argument("market", nargs="?", default="all", choices=("br", "us", "all"))
    sub.add_parser("analysis")
    sub.add_parser("report")
    sub.add_parser("cpi")
    b11 = sub.add_parser("build11")
    b11.add_argument("--tickers", nargs="*")
    sub.add_parser("selfcheck11")
    bt11 = sub.add_parser("backtest11")
    bt11.add_argument("market", choices=("br", "us", "banks"))
    bt11.add_argument("--years", nargs=2, type=int, default=[2012, 2015])
    bt11.add_argument("--tag", default="cal")
    an11 = sub.add_parser("analysis11")
    an11.add_argument("--tag", default="cal")
    sub.add_parser("report11")
    sub.add_parser("baseline-verify")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        from . import build
        p = build.build_snapshot(a.tickers)
        print(f"{len(p['companies'])} assets written to snapshot.json")
    elif a.cmd == "explain":
        from . import build
        p = build.build_snapshot([a.ticker], verbose=False, write=False)
        r = p["companies"].get(a.ticker)
        print(json.dumps(r, indent=1, default=str, ensure_ascii=False))
    elif a.cmd == "selfcheck":
        from . import selfcheck
        st = selfcheck.run()
        print(json.dumps({k: (v if not isinstance(v, dict) or "violations" not in v else
                              {"tests": v["tests"], "violations": len(v["violations"]), "limit_cases": v["limit_cases"]})
                          for k, v in st.items()}, indent=1, default=str))
    elif a.cmd == "backtest":
        from . import backtest
        if a.market in ("br", "all"):
            backtest.run_br()
        if a.market in ("us", "all"):
            backtest.run_us()
    elif a.cmd == "analysis":
        from . import analysis
        analysis.sensitivity()
        analysis.redundancy()
        analysis.pim_inflation()
        analysis.lambda_empirical()
        analysis.restatements()
        analysis.rad_probe()
    elif a.cmd == "report":
        from . import report
        print(report.write())
    elif a.cmd == "cpi":
        from . import sources_macro
        sources_macro.build()
    elif a.cmd == "build11":
        from . import build
        p = build.add_interest_estimates(build.build_snapshot_v11(a.tickers, write=False))
        from .config import OUT_DIR
        (OUT_DIR / "snapshot_v11.json").write_text(json.dumps(p, indent=1, default=str, ensure_ascii=False), encoding="utf-8")
        print(f"{len(p['companies'])} assets written to snapshot_v11.json")
    elif a.cmd == "selfcheck11":
        from . import selfcheck11
        r = selfcheck11.run()
        print(json.dumps({k: (v["tests"], len(v["violations"]), len(v["limit_cases"])) if isinstance(v, dict) and "tests" in v else v.get("ok") if isinstance(v, dict) else v for k, v in r.items()}, default=str))
    elif a.cmd == "backtest11":
        from . import backtest11
        years = list(range(a.years[0], a.years[1] + 1))
        if a.market == "br":
            backtest11.run_br(years=years, tag=a.tag)
        else:
            backtest11.run_us(years=years, banks=a.market == "banks", tag=a.tag)
    elif a.cmd == "analysis11":
        from . import analysis11
        from .config import OUT_DIR
        yrs = {"cal": ((2012, 2015), (2012, 2013)), "rep": ((2019, 2022), (2019, 2020))}.get(a.tag, ((2012, 2015), (2012, 2013)))
        res = analysis11.stage_results(a.tag, *yrs)
        (OUT_DIR / f"results_v11_{a.tag}.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    elif a.cmd == "report11":
        from . import report11
        print(report11.write())
    elif a.cmd == "baseline-verify":
        from . import baseline
        print(json.dumps(baseline.verify_v10(), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
