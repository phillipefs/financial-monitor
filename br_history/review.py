"""Review every monitored Brazilian ticker before updating the historical registry."""

import argparse
import json
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

from br_history.archive import VERSION, digest
from br_history.audit import payload
from br_history.history import HistoricalPrices, yahoo_daily
from finance_stocks import assets
from generate_dashboard import _build_dd_entry, _dd_daily_weeks, _weekly_bars_from_daily

LIMITS = {"md": 5, "p90": 3, "p95": 3, "cagr": 2}


def compare(store, baseline, yahoo_folder, as_of):
    reviewed, daily_fallback, pending, report, entries = {}, {}, {}, [], {}
    for asset in assets:
        if asset.get("setor") != "Brasil":
            continue
        ticker = asset["ticker"]
        key = ticker.removesuffix(".SA")
        original = baseline.get(key)
        row = {"ticker": ticker, "baseline_start": original["start"] if original else None}
        report.append(row)
        if not original:
            pending[ticker] = "A baseline is required to compare the historical risk metrics."
            continue
        path = yahoo_folder / f"{ticker}.csv.gz"
        if not path.is_file():
            pending[ticker] = "A daily Yahoo comparison is unavailable."
            continue
        if any(asset.get(field) for field in ("ratio_breaks", "history_start", "data_issue", "rebuild_adjusted")):
            pending[ticker] = "The existing price or adjustment correction needs an instrument-specific review."
            continue
        yahoo = pd.read_csv(path, index_col=0, parse_dates=True)
        frame, diagnostic = store.discover(ticker, yahoo, original["start"])
        has_archive = frame is not None
        row["archive_review"] = diagnostic
        if not has_archive:
            frame = yahoo_daily(yahoo)
        if frame.empty:
            pending[ticker] = "There are no usable daily observations."
            continue
        weekly = _weekly_bars_from_daily(frame)
        entry = _build_dd_entry(
            weekly.Close, key, original["name"], "Brasil", 30, 40,
            "Brazilian archive + Yahoo" if has_archive else "Yahoo daily", asset["buy"],
            open_=weekly.Open, high=weekly.High, low=weekly.Low, volume=weekly.Volume,
            daily_weeks=_dd_daily_weeks(frame, {}), today=as_of, weekly_open=False, anchor=original["start"],
        )
        if entry is None:
            pending[ticker] = "The combined history has fewer than forty observed weeks."
            continue
        row["candidate_start"] = entry["start"]
        row["baseline_observed_weeks"] = original["obs"].count("1")
        row["candidate_observed_weeks"] = entry["obs"].count("1")
        row["candidate_warnings"] = " | ".join(note["code"] for note in entry["dq"])
        differences = {}
        for key_metric, limit in LIMITS.items():
            before, after = original["st"][key_metric], entry["st"][key_metric]
            row[f"before_{key_metric}"], row[f"after_{key_metric}"] = before, after
            if abs(after - before) >= limit:
                differences[key_metric] = round(after - before, 1)
        entries[key] = entry
        if entry["start"] != original["start"] or entry["as_of"] != original["as_of"]:
            pending[ticker] = "An observation changed the starting or final week of the comparison."
        elif differences:
            pending[ticker] = "Historical risk metrics require review: " + ", ".join(
                f"{metric} {delta:+.1f} pp" for metric, delta in differences.items()
            )
        elif any(note["level"] == "critical" for note in entry["dq"]):
            pending[ticker] = "The candidate still has a critical price or liquidity alert."
        elif has_archive:
            reviewed[ticker] = {
                "method": "calibrated", "anchor": original["start"],
                "start": original["start"], "end": str(store.sessions[-1].date()),
                "sources": store.discovery_sources,
                "isin": diagnostic.split(" | ", 1)[0],
                "review": f"Compared with the existing anchor and historical risk metrics on {as_of}.",
            }
        else:
            pending[ticker] = diagnostic
            daily_fallback[ticker] = original["start"]
    for row in report:
        ticker = row["ticker"]
        row["status"] = ("eligible" if ticker in reviewed else
                         "yahoo_daily" if ticker in daily_fallback else "pending")
        row["pending_reason"] = pending.get(ticker, "")
    return reviewed, daily_fallback, pending, report, entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("db", "manifest", "baseline", "yahoo", "output"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    sources = sorted((s["id"] for s in manifest["sources"]), key=lambda value: value == "bovdb")
    registry = {"version": VERSION, "manifest_sha256": digest(args.manifest),
                "discovery_sources": sources, "assets": {}}
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "registry.json"
        path.write_text(json.dumps(registry), encoding="utf-8")
        store = HistoricalPrices(args.db, path)
        reviewed, daily_fallback, pending, report, entries = compare(
            store, payload(args.baseline), args.yahoo, args.as_of,
        )
    args.output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(report).to_csv(args.output / "promotion-review.csv", index=False)
    registry.update(assets=reviewed, yahoo_daily=daily_fallback, pending=pending)
    (args.output / "registry.json").write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    (args.output / "reviewed-payload.json").write_text(json.dumps(entries, allow_nan=False), encoding="utf-8")
    print(f"{len(report)} assessed, {len(reviewed)} eligible, "
          f"{len(daily_fallback)} with a reviewed Yahoo daily fallback, {len(pending)} pending archive")


if __name__ == "__main__":
    main()
