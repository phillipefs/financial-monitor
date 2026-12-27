"""Compare two generated dashboards across the Brazilian watchlist.

    python -m br_history.audit BASELINE_HTML CANDIDATE_HTML OUTPUT_DIR

Writes ``coverage.csv`` (start, sources, Data Quality and risk metrics before and after) and
``results.json``: the dashboard's own JavaScript recomputes every window, method and execution of
the Drawdown Map and the Results, asserting their invariants on both payloads.
"""

import argparse
import json
import re
import subprocess
from pathlib import Path

import pandas as pd

from generate_dashboard import DRAWDOWN_SCRIPT

METRICS = ("cagr", "c5", "c10", "cd", "md", "p75", "p90", "p95")


def payload(path):
    html = Path(path).read_text(encoding="utf-8")
    data = re.search(r"window\.DD_DATA=(\{.*?\});window\.SIGNAL_HISTORY=", html)
    if not data or "const DATA=window.DD_DATA||{}" not in html:
        raise ValueError(f"Drawdown payload or script missing: {path}")
    return json.loads(data.group(1))


def compare(baseline, candidate):
    rows = []
    for ticker in sorted(k for k, v in candidate.items() if v["grupo"] == "Brasil"):
        left, right = baseline.get(ticker), candidate[ticker]
        codes = lambda entry, level: "|".join(sorted(n["code"] for n in entry["dq"] if n["level"] == level))
        row = {"ticker": ticker, "candidate_source": right["fonte"], "candidate_adjustment": right["adjustment"],
               "candidate_start": right["start"], "candidate_years": right["years"],
               "candidate_unobserved_weeks": right["obs"].count("0"),
               "candidate_critical": codes(right, "critical"), "candidate_warn": codes(right, "warn")}
        if left:
            row.update(baseline_source=left["fonte"], baseline_start=left["start"], baseline_years=left["years"],
                       baseline_critical=codes(left, "critical"))
            row.update({f"baseline_{m}": left["st"].get(m) for m in METRICS})
        row.update({f"candidate_{m}": right["st"].get(m) for m in METRICS})
        rows.append(row)
    return rows


def verify_results(baseline, candidate, tickers, output):
    expected = {"baseline": {k: baseline[k] for k in tickers if k in baseline},
                "candidate": {k: candidate[k] for k in tickers}}
    script = (Path(__file__).with_name("audit_results.cjs")).read_text(encoding="utf-8")
    bundle = json.dumps({"groups": expected, "source": DRAWDOWN_SCRIPT}, allow_nan=False)
    run = subprocess.run(["node", "-e", script], input=bundle, encoding="utf-8",
                         capture_output=True, timeout=900, check=True)
    output.write_text(run.stdout, encoding="utf-8")
    return json.loads(run.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("baseline", "candidate", "output"):
        parser.add_argument(field, type=Path)
    args = parser.parse_args()
    baseline, candidate = payload(args.baseline), payload(args.candidate)
    rows = compare(baseline, candidate)
    args.output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(args.output / "coverage.csv", index=False)
    checks = verify_results(baseline, candidate, [row["ticker"] for row in rows], args.output / "results.json")
    critical = sum(1 for row in rows if row["candidate_critical"])
    print(f"{len(rows)} Brazilian assets compared; {critical} with critical notes; "
          f"{len(checks)} Results combinations recomputed without a failed assertion.")


if __name__ == "__main__":
    main()
