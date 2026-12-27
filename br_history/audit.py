"""Compare a reviewed local dashboard and its Yahoo baseline across the B3 watchlist."""

import argparse
import json
import re
import subprocess
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from br_history.archive import read_only
from br_history.history import select_quotes, yahoo_daily
from finance_stocks import assets, fix_price_history
from generate_dashboard import DRAWDOWN_SCRIPT, _build_dd_entry, _dd_daily_weeks, _weekly_bars_from_daily


def payload(path):
    html = path.read_text(encoding="utf-8")
    data = re.search(r"window\.DD_DATA=(\{.*?\});window\.SIGNAL_HISTORY=", html)
    if not data or DRAWDOWN_SCRIPT not in html:
        raise ValueError(f"Drawdown payload or script missing: {path}")
    return json.loads(data.group(1))


def stale_weeks(entry):
    series = pd.Series(entry["p"], index=pd.date_range(entry["start"], periods=len(entry["p"]), freq="7D"))
    series = series.loc[np.array(list(entry["obs"])) == "1"]
    groups = series.ne(series.shift()).cumsum()
    return series.index[groups.map(groups.value_counts()).ge(26)]


def daily_execution_audit(asset, baseline, daily, as_of):
    """Measure the effect of deriving both weekly fields from the same Yahoo daily bars."""
    daily = yahoo_daily(fix_price_history(daily, asset))
    if daily.empty:
        return {}
    weekly = _weekly_bars_from_daily(daily)
    entry = _build_dd_entry(
        weekly["Close"], baseline["tk"], baseline["name"], "Brasil", 30, 40,
        "Yahoo daily", asset["buy"], open_=weekly["Open"], high=weekly["High"],
        low=weekly["Low"], volume=weekly["Volume"], today=as_of, anchor=baseline["start"],
        daily_weeks=_dd_daily_weeks(daily, {}), weekly_open=False, data_issue=asset.get("data_issue"),
    )
    if entry is None:
        return {}
    result = {f"yahoo_daily_{key}": entry["st"][key] for key in ("cagr", "md", "p95")}
    result["yahoo_daily_dq"] = "|".join(sorted(note["code"] for note in entry["dq"]))
    result["yahoo_daily_observed_open"] = entry["ot"].count("O")
    result["baseline_observed_open"] = baseline["ot"].count("O")
    return result


def audit_quotes(db, baseline, candidate, yahoo_folder, sources, as_of):
    rows = []
    for asset in assets:
        if asset.get("setor") != "Brasil":
            continue
        ticker = asset["ticker"].removesuffix(".SA")
        if ticker not in baseline or ticker not in candidate:
            raise ValueError(f"Missing DD payload for configured asset {ticker}")
        left, right = baseline[ticker], candidate[ticker]
        identities = db.execute("""
            SELECT isin, min(day), max(day), count(DISTINCT day) FROM quotes
            WHERE ticker = ? AND market IN ('010', '') AND isin <> ''
            GROUP BY isin ORDER BY max(day) DESC, count(DISTINCT day) DESC
        """, (ticker,)).fetchall()
        local = pd.DataFrame()
        summary = {}
        if identities:
            # This is a coverage candidate only. A latest ISIN is never promoted by the audit.
            isin, first, last, _ = identities[0]
            local, summary = select_quotes(db, ticker, isin, first, last, sources)
        yahoo_path = yahoo_folder / f"{asset['ticker']}.csv.gz"
        yahoo = pd.read_csv(yahoo_path, index_col=0, parse_dates=True) if yahoo_path.is_file() else pd.DataFrame()
        freeze = stale_weeks(left)
        local_weeks = local.index - pd.to_timedelta(local.index.weekday, unit="D") if len(local) else []
        notes = lambda entry: "|".join(sorted(n["code"] for n in entry["dq"]))
        result = {
            "ticker": ticker, "archive_identity": identities[0][0] if identities else None,
            "identities_found": len(identities),
            "first_archive_trade": str(local.index[0].date()) if len(local) else None,
            "last_archive_trade": str(local.index[-1].date()) if len(local) else None,
            "archive_trades": len(local), "archive_conflicts": summary.get("conflicts", 0),
            "archive_quantity_disagreements": summary.get("volume_disagreements", 0),
            "archive_rows_no_trade": summary.get("no_trade", 0), "archive_rows_invalid": summary.get("invalid", 0),
            "yahoo_daily": len(yahoo), "common_sessions": len(local.index.intersection(yahoo.index)),
            "archive_sessions_before_yahoo": int((local.index < yahoo.index.min()).sum()) if len(yahoo) else None,
            "baseline_frozen_weeks": len(freeze), "archive_traded_during_frozen_weeks": len(freeze.intersection(local_weeks)),
            "sources": json.dumps(summary.get("source_counts", {}), ensure_ascii=False),
            "baseline_dd_source": left["fonte"], "candidate_dd_source": right["fonte"],
            "baseline_start": left["start"], "candidate_start": right["start"],
            "baseline_weekly_observations": left["obs"].count("1"),
            "candidate_weekly_observations": right["obs"].count("1"),
            "baseline_dq": notes(left), "candidate_dq": notes(right),
        }
        for metric in ("cagr", "c5", "c10", "cd", "md", "p75", "p90", "p95"):
            result[f"baseline_{metric}"] = left["st"][metric]
            result[f"candidate_{metric}"] = right["st"][metric]
        if not yahoo.empty:
            result.update(daily_execution_audit(asset, left, yahoo, as_of))
        rows.append(result)
    return rows


def verify_results(baseline, candidate, tickers, output):
    expected = {"baseline": {k: baseline[k] for k in tickers}, "candidate": {k: candidate[k] for k in tickers}}
    script = (Path(__file__).with_name("audit_results.cjs")).read_text(encoding="utf-8")
    bundle = json.dumps({"groups": expected, "source": DRAWDOWN_SCRIPT}, allow_nan=False)
    run = subprocess.run(["node", "-e", script], input=bundle, encoding="utf-8",
                         capture_output=True, timeout=480, check=True)
    output.write_text(run.stdout, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("db", "manifest", "baseline", "candidate", "yahoo", "output"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--coverage-only", action="store_true", help="Skip repeating the Results check")
    args = parser.parse_args()
    sources = [item["id"] for item in json.loads(args.manifest.read_text(encoding="utf-8"))["sources"]]
    sources.sort(key=lambda source: source == "bovdb")
    baseline, candidate = payload(args.baseline), payload(args.candidate)
    with closing(read_only(args.db)) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(integrity)
        inventory = db.execute("""
            SELECT source, market, count(*), count(DISTINCT ticker), min(day), max(day)
            FROM quotes GROUP BY source, market ORDER BY source, market
        """).fetchall()
        totals = db.execute("SELECT count(*), count(DISTINCT ticker), min(day), max(day) FROM quotes").fetchone()
        other = db.execute(
            "SELECT count(DISTINCT day) FROM quotes WHERE ticker = 'ITIP11' AND market = '010'"
        ).fetchone()[0]
        rows = audit_quotes(db, baseline, candidate, args.yahoo, sources, args.as_of)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "inventory.json").write_text(
        json.dumps({"totals": totals, "inventory": inventory, "unmonitored_ITIP11_sessions": other}, indent=2),
        encoding="utf-8",
    )
    pd.DataFrame(rows).to_csv(args.output / "coverage.csv", index=False)
    if not args.coverage_only:
        verify_results(baseline, candidate, [row["ticker"] for row in rows], args.output / "results.json")
    print(f"Validated {len(rows)} monitored assets, {totals[1]} stored codes")


if __name__ == "__main__":
    main()
