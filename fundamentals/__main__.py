"""CLI: python -m fundamentals <command>

build [--tickers T ...]   snapshot of the dashboard universe (latest data) -> .cache/fundamentals/out/snapshot.json
explain <ticker>          indicators, points, caps and provenance of one company
selfcheck                 property tests (G1/G2/G3/gates), golden values, determinism, as-of leakage
backtest [br|us|all]      point-in-time validation (PIT and REV tracks)
analysis                  sensitivity, redundancy, inflation (perpetual inventory), lambda, restatements
report                    HTML report -> .cache/fundamentals/out/report.html
cpi                       rebuild fundamentals/cpi_monthly.json from official sources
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
