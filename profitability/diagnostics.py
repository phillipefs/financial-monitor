"""Diagnostic report of the Profitability section: reproduces the December 2026 review from a generated dashboard.

    python -m profitability.diagnostics DASHBOARD_HTML OUTPUT_DIR [--cases ITUB4,BBAS3,...] [--skip-oos]

Writes ``diagnostics.json`` and ``diagnostics.md`` to OUTPUT_DIR (keep it outside the repository). The scores are
rebuilt from the page's DD_DATA with the current ``config.json``; nothing is written to the page or the repository.

Sections
  strategy_status     Strategy kinds and statuses, Strategy = P90 check, reason codes per zone, Drawdown Map results
                      without a zone score.
  episode_matrix      Completed P75/P90/P95 episodes per horizon (>=1, 3, 5, 10), normalizable populations, coverage,
                      and where the P95 sample is lost (rarity, maturity, peer group).
  cases               Case assets against the Drawdown Map's own engine (node): Walk-Forward, In-Sample, Line Price
                      and the 20/10-year windows; descriptive entry counts and win rates must equal the browser's.
  reconciliation      Shapley decomposition of the Any week 5Y gap between the Drawdown Map (mean, Walk-Forward
                      period, next open, nominal years) and the Profitability window (median, common window, weekly
                      close, actual days).
  reconstruction      Any-week statistics recomputed in plain Python from the raw payload vectors (no engine code),
                      with sample entries, against the payload; paired excess vs difference of medians.
  badges              Frequency and state, co-occurrence, contradictions, Highly Consistent with the 1.0 rule (win rate
                      only) and the current rule, and the benchmarks' own win rates.
  out_of_sample       Year-end rebuilds with only the weeks known then; Spearman IC with later 3Y/5Y returns, the
                      non-overlapping cuts, score bands, terciles, a trailing-CAGR baseline, groups, later maximum
                      loss, and whether the P90 zone score can be tested at all.
  pillars             Spearman correlation of the Profitability pillar scores (Consolidated groups).
  data_rules          Assets failing the data rules, and assets scored in one view only.
  score_set           (v1.1.1) Every zone-score episode has a valid execution and both 3Y and 5Y exits observed in the
                      raw payload; the 3Y and 5Y components share one set; scored zones meet the path rule at both
                      horizons; the any-week reference counts only weeks with both exits observed. Lists the episodes
                      kept out, with the carried price and the CAGR the 1.1.0 rule used for them.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import statistics
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from . import build, load_config
from .audit import meta_for, page_payloads
from .engine import BADGE_IDS as BADGES, ENTRY_BADGES, trades
from .parity import node_available
from .series import truncate, weekly, window_start
from .walkforward import first_signal_week, real_fill, study_entries, wf_lines

CASES = ("ITUB4", "BBAS3", "WEGE3", "EQTL3", "TAEE11", "CMIG4", "CLSC4", "AVGO", "TPL", "CTAS")
RECONSTRUCT = (("ITUB4", "BVSP"), ("AAPL", "SPY"), ("AVGO", "SPY"))
HORIZONS = {"1": 52, "3": 156, "5": 260}
STUDIES = (("WF", 0, "open"), ("IS", 0, "open"), ("WF", 0, "line"), ("WF", 20, "open"), ("WF", 10, "open"))


def _r(v, d=2):
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else round(float(v), d)


def _universe(base: dict) -> dict:
    """Ranked-universe assets per market: not excluded and without critical data notes."""
    out = {}
    for k, a in base["assets"].items():
        if not a["x"] and not a["dq"]["crit"]:
            out.setdefault(a["mk"], []).append(k)
    return out


# ---------------------------------------------------------------- 1. Strategy status
def strategy_status(base: dict) -> dict:
    out = {}
    for market in base["markets"]:
        rows = [a for a in base["assets"].values() if a["mk"] == market]
        scored = [a for a in rows if a["strat"]["score"] is not None]
        out[market] = {
            "assets": len(rows),
            "strategy_scored": len(scored),
            "strategy_equals_p90": sum(a["strat"]["score"] == a["strat"]["z"]["P90"]["s"] for a in scored),
            "combined": sum(a["strat"]["kind"] == "combined" for a in rows),
            "p95_scored": sum(a["strat"]["z"]["P95"]["s"] is not None for a in rows),
            "status": dict(pd.Series([a["strat"]["status"] or "none" for a in rows]).value_counts()),
            "zone_codes": {z: dict(pd.Series([a["strat"]["z"][z]["code"] for a in rows]).value_counts())
                           for z in ("P90", "P95")},
            "results_without_zone_score": {
                z: sum(1 for a in rows if not a["x"] and a["strat"]["z"][z]["d"]["1"]["n"]
                       and a["strat"]["z"][z]["s"] is None) for z in ("P90", "P95")},
        }
    return out


# ---------------------------------------------------------------- 2. Episode matrix
def episode_matrix(data: dict, base: dict, cfg: dict) -> dict:
    status = cfg["strategy"]["status"]
    min_assets = cfg["normalization"]["min_assets"]
    counts = {}
    for market, keys in _universe(base).items():
        for k in keys:
            s = weekly(k, data[k])
            entries = study_entries(s)[0]
            rec = {}
            for z in ("P75", "P90", "P95"):
                ze = [e for e in entries if e.z == z]
                filled = [e for e in ze if e.status == "filled"]
                rec[z] = {"signals": len(ze), **{h: sum(1 for e in filled if e.i + w < s.n and s.obs[e.i + w])
                                                 for h, w in HORIZONS.items()}}
            counts.setdefault(market, {})[k] = rec
    out = {}
    for market, assets in counts.items():
        universe = len(assets)
        table = []
        for z in ("P75", "P90", "P95"):
            for h in HORIZONS:
                v = [a[z][h] for a in assets.values()]
                five = sum(x >= status["provisional_min"] for x in v)
                table.append({"zone": z, "horizon": h + "Y", ">=1": sum(x >= 1 for x in v), ">=3": sum(x >= 3 for x in v),
                              ">=5": five, ">=10": sum(x >= status["eligible_min"] for x in v),
                              "normalizable": five if five >= min_assets else 0,
                              "coverage_pct": _r(100 * five / universe, 1), "median": _r(float(np.median(v)), 1)})
        signals = [a["P95"]["signals"] for a in assets.values()]
        out[market] = {
            "universe": universe, "table": table,
            "p95_stages": {"signals_any_status_>=5": sum(x >= 5 for x in signals),
                           **{f"completed_{h}Y_>=5": sum(a["P95"][h] >= 5 for a in assets.values()) for h in HORIZONS},
                           "peer_group_minimum": min_assets,
                           "signals_per_asset": _r(sum(signals) / universe, 2)},
            "p95_assets_5y_>=5": sorted(f"{k} ({a['P95']['5']})" for k, a in assets.items() if a["P95"]["5"] >= 5),
        }
    out["pooled_p95_5y_>=5"] = sum(a["P95"]["5"] >= 5 for m in counts.values() for a in m.values())
    return out


# ---------------------------------------------------------------- 3. Drawdown Map cases
def dd_studies(data: dict, keys, configs=STUDIES, *, cagr_years=()) -> dict:
    from generate_dashboard import DRAWDOWN_SCRIPT
    script = Path(__file__).with_name("dd_study.cjs").read_text(encoding="utf-8")
    bundle = json.dumps({"source": DRAWDOWN_SCRIPT, "data": {k: data[k] for k in keys},
                         "configs": [list(c) for c in configs], "cagrYears": list(cagr_years)}, allow_nan=False)
    run = subprocess.run(["node", "-e", script], input=bundle, encoding="utf-8", capture_output=True, timeout=900,
                         check=True)
    return json.loads(run.stdout)


def cases(data: dict, base: dict, keys) -> dict:
    keys = [k for k in keys if k in base["assets"]]
    js = dd_studies(data, keys) if node_available() else {}
    out, mismatches = {}, []
    for k in keys:
        a = base["assets"][k]
        p, st = a["prof"], a["strat"]
        row = {"group": p["g"], "window": p.get("win"), "profitability": p["score"], "strategy": st["score"],
               "kind": st["kind"], "p90_score": st["z"]["P90"]["s"], "p95_score": st["z"]["P95"]["s"],
               "zone_codes": {z: st["z"][z]["code"] for z in ("P90", "P95")},
               "any_week": {h: {f: p["h"][h].get(f) for f in ("n", "med", "mean", "win", "out", "ex", "mae", "maew")}
                            for h in p["h"]},
               "entries": {z: {h: st["z"][z]["d"][h] for h in HORIZONS} for z in ("P90", "P95")},
               "badges": [b["id"] + (" (provisional)" if b.get("prov") else "") for b in a["badges"]],
               "alerts": a["alerts"]}
        browser = js.get(k, {})
        row["drawdown_map"] = browser
        wf = browser.get("WF|0|open")
        if wf:
            for z in ("P90", "P95"):
                for h in HORIZONS:
                    ours, theirs = st["z"][z]["d"][h], wf["zones"][z]["cells"][h]
                    n_js = theirs["n"] if theirs else 0
                    # the payload rounds percentages to 2 decimals
                    if ours["n"] != n_js or (n_js and abs(ours["win"] - theirs["win"]) > 0.006):
                        mismatches.append(f"{k} {z} {h}Y: n {ours['n']} vs {n_js}, win {ours.get('win')} vs "
                                          f"{theirs and theirs['win']}")
        out[k] = row
    return {"node": bool(js), "assets": out, "descriptive_vs_browser_mismatches": mismatches}


def map_results_check(data: dict, page: dict) -> dict:
    """Check every published horizon (including empty cells) against the actual JavaScript Results study."""
    if not node_available():
        return {"node": False, "assets": 0, "cells": 0, "mismatches": [], "why": "Node unavailable"}
    assets = page["assets"]
    browser = dd_studies(data, assets, configs=(("WF", 0, "open"),))
    issues, cells = [], 0

    def check(label, actual, expected):
        if actual is None or expected is None:
            equal = actual is expected
        else:
            equal = math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9)
        if not equal:
            issues.append(f"{label}: page {actual}, Drawdown Map {expected}")

    for k, a in assets.items():
        wf = browser[k]["WF|0|open"]
        for z in ("P90", "P95", "Any week"):
            ref = z == "Any week"
            zone = a["strat"]["ref"] if ref else a["strat"]["z"][z]
            other = None if ref else wf["zones"][z]
            if other is not None:
                for field, rhs in (("tot", "total"), ("fill", "filled"), ("per_decade", "freq")):
                    check(f"{k} {z} {field}", zone[field], other[rhs])
                if zone.get("only_signal") != other["onlySignal"]:
                    issues.append(f"{k} {z}: single signal week differs")
            for h in HORIZONS:
                cells += 1
                label = f"{k} {z} {h}Y"
                row = zone["d"][h]
                ours = row.get("map")
                bench = wf["bench"][h]
                theirs = bench if other is None else other["cells"][h]
                check(label + " n", row["n"], theirs["n"] if theirs else 0)
                if other is not None:
                    check(label + " missing exits", zone["mat"].get(h, [0, None, 0])[2], other["missing"][h])
                if ours is None or theirs is None:
                    if ours is not theirs:
                        issues.append(label + ": empty cell differs")
                    continue
                for field in ("ann", "end", "win"):
                    check(label + " " + field, ours[field], theirs[field])
                if other is not None:
                    check(label + " edge", ours["edge"], theirs["ann"] - bench["ann"])
                    check(label + " without best", ours["without_best"], theirs["withoutBest"])
                    if h == "5":
                        check(label + " worst loss", ours["worst"], other["downWorst"])
    return {"node": True, "assets": len(assets), "cells": cells, "mismatches": issues}


# ---------------------------------------------------------------- 4. Shapley reconciliation
def reconciliation(data: dict, key: str, years: int = 20, weeks: int = 260) -> dict:
    """Any week 5Y: Drawdown Map (mean, Walk-Forward period, next open, nominal years) -> Profitability (median,
    common window, weekly close, actual days), with the exact Shapley value of each of the four factors."""
    s = weekly(key, data[key])
    lines = wf_lines(s)
    s0 = first_signal_week(s, lines)
    n = s.n
    i0 = window_start(s, years)
    dd_set = []
    for i in range(s0, n):
        if s.obs[i] and lines.el[i]:
            fill = real_fill(i, s)
            if fill["status"] == "filled" and i + weeks < n and s.obs[i + weeks]:
                dd_set.append((i, fill["px"]))
    window_set = [i for i in range(i0, n - weeks) if s.obs[i] and s.obs[i + weeks]]

    def value(stat, window, entry, ann):
        rows = dd_set if window == "dd" else [(i, None) for i in window_set]
        vals = []
        for i, px in rows:
            if entry == "open":
                if px is None:
                    fill = real_fill(i, s)
                    if fill["status"] != "filled":
                        continue
                    px = fill["px"]
                start = s.open_day[i + 1]
            else:
                px, start = s.p[i], s.close_day[i]
            factor = s.p[i + weeks] / px
            if ann == "nominal":           # the Drawdown Map: (1 + total return) ** (1 / years) - 1
                vals.append(factor ** (1 / round(weeks / 52)) - 1)
            else:                          # Profitability: actual elapsed days
                vals.append(factor ** (365.25 / (s.close_day[i + weeks] - start)) - 1)
        vals = np.array(vals) * 100
        return float(np.mean(vals) if stat == "mean" else np.median(vals)), len(vals)

    base = ("mean", "dd", "open", "nominal")
    target = ("median", "window", "close", "actual")
    names = ("mean_to_median", "window", "entry_price", "annualization")
    cache = {m: value(*(target[k] if m[k] else base[k] for k in range(4))) for m in itertools.product((0, 1), repeat=4)}
    shapley = {}
    for k in range(4):
        total = 0.0
        others = [j for j in range(4) if j != k]
        for sub in itertools.product((0, 1), repeat=3):
            m = [0] * 4
            for j, v in zip(others, sub):
                m[j] = v
            with_k = m.copy()
            with_k[k] = 1
            weight = math.factorial(sum(sub)) * math.factorial(3 - sum(sub)) / math.factorial(4)
            total += weight * (cache[tuple(with_k)][0] - cache[tuple(m)][0])
        shapley[names[k]] = _r(total)
    by_year = {}
    for i in range(s0, n - weeks):
        if s.obs[i] and s.obs[i + weeks]:
            g = (s.p[i + weeks] / s.p[i]) ** (365.25 / (s.close_day[i + weeks] - s.close_day[i])) - 1
            by_year.setdefault(s.week(i).year, []).append(g * 100)
    return {"drawdown_map": {"value": _r(cache[(0, 0, 0, 0)][0]), "n": cache[(0, 0, 0, 0)][1],
                             "from": s.week(dd_set[0][0]).isoformat() if dd_set else None},
            "profitability": {"value": _r(cache[(1, 1, 1, 1)][0]), "n": cache[(1, 1, 1, 1)][1],
                              "from": s.week(i0).isoformat()},
            "shapley_pp": shapley,
            "median_5y_cagr_by_entry_year": {y: _r(float(np.median(v)), 1) for y, v in sorted(by_year.items())}}


# ---------------------------------------------------------------- 5. Independent reconstruction
def _independent_series(entry: dict) -> dict:
    n = int(entry.get("nc", len(entry["p"])))
    start = date.fromisoformat(entry["start"])
    sd = entry.get("sd") or ""
    obs = entry.get("obs") or "1" * n
    return {"start": start, "n": n, "p": [float(x) for x in entry["p"][:n]], "obs": [c == "1" for c in obs[:n]],
            "close": [7 * i + (int(sd[i]) if i < len(sd) and sd[i].isdigit() else 4) for i in range(n)]}


def _linear_quantile(sorted_values: list, q: float) -> float:
    pos = (len(sorted_values) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)


def independent_any_week(entry: dict, bench: Optional[dict], years: int, weeks: int,
                         path_coverage: float = 0.9) -> dict:
    """Any-week statistics from the raw payload vectors, without the engine's code: buy at the close of every
    observed week of the last ``years`` years, sell ``weeks`` weeks later at the close (observed)."""
    a = _independent_series(entry)
    last = a["start"] + timedelta(days=7 * (a["n"] - 1))
    year = last.year - years
    month_end = (date(year + (last.month == 12), last.month % 12 + 1, 1) - timedelta(days=1)).day
    cut = date(year, last.month, min(last.day, month_end))
    i0 = max(0, -(-(cut - a["start"]).days // 7))
    b = _independent_series(bench) if bench else None
    shift = None
    if b and (a["start"] - b["start"]).days % 7 == 0:
        shift = (a["start"] - b["start"]).days // 7
    rows = []
    for i in range(i0, a["n"] - weeks):
        if not (a["obs"][i] and a["obs"][i + weeks]):
            continue
        p0, p1 = a["p"][i], a["p"][i + weeks]
        days = a["close"][i + weeks] - a["close"][i]
        growth = (p1 / p0) ** (365.25 / days) - 1
        path = [a["p"][k] for k in range(i, i + weeks + 1) if a["obs"][k]]
        mae = max(0.0, 1 - min(path) / p0) if len(path) / (weeks + 1) >= path_coverage else None
        bench_growth = None
        if shift is not None:
            bi, bj = i + shift, i + weeks + shift
            if bi >= 0 and bj < b["n"] and b["obs"][bi] and b["obs"][bj]:
                bench_growth = (b["p"][bj] / b["p"][bi]) ** (365.25 / (b["close"][bj] - b["close"][bi])) - 1
        rows.append({"i": i, "entry": (a["start"] + timedelta(days=a["close"][i])).isoformat(),
                     "exit": (a["start"] + timedelta(days=a["close"][i + weeks])).isoformat(), "days": days,
                     "p0": p0, "p1": p1, "tr": p1 / p0 - 1, "cagr": growth, "mae": mae, "bench": bench_growth})
    if not rows:
        return {"n": 0}
    growths = sorted(r["cagr"] for r in rows)
    paired = [r["cagr"] - r["bench"] for r in rows if r["bench"] is not None]
    maes = [r["mae"] for r in rows if r["mae"] is not None]
    benches = [r["bench"] for r in rows if r["bench"] is not None]
    pct = lambda v: None if v is None else 100 * v
    return {"n": len(rows), "cmp": len(paired), "from": rows[0]["entry"],
            "med": pct(statistics.median(growths)), "p25": pct(_linear_quantile(growths, .25)),
            "win": pct(sum(r["tr"] > 0 for r in rows) / len(rows)),
            "out": pct(sum(x > 0 for x in paired) / len(paired)) if paired else None,
            "ex": pct(statistics.median(paired)) if paired else None,
            "diff_of_medians": pct(statistics.median(growths) - statistics.median(benches)) if benches else None,
            "mae": pct(statistics.median(maes)) if maes else None,
            "sample": [rows[0], rows[len(rows) // 2], rows[-1]]}


def reconstruction(data: dict, base: dict, cfg: dict, pairs=RECONSTRUCT) -> dict:
    out, mismatches = {}, []
    for key, bench in pairs:
        if key not in data or key not in base["assets"]:
            continue
        prof = base["assets"][key]["prof"]
        win = prof.get("win")
        if not win:
            continue
        res = {}
        for h in ("3", "5"):
            if h not in prof["h"]:
                continue
            mine = independent_any_week(data[key], data.get(bench), win["y"], HORIZONS[h], cfg["path_coverage"])
            page = prof["h"][h]
            for f in ("n", "cmp", "med", "p25", "win", "out", "ex", "mae"):
                a, b = mine.get(f), page.get(f)
                if (a is None) != (b is None) or (a is not None and abs(round(a, 2) - b) > 0.006):
                    mismatches.append(f"{key} {h}Y {f}: independent {a} vs payload {b}")
            res[h] = {"independent": {k: (_r(v, 4) if isinstance(v, float) else v) for k, v in mine.items()
                                      if k != "sample"},
                      "payload": {f: page.get(f) for f in ("n", "cmp", "med", "p25", "win", "out", "ex", "mae")},
                      "sample_entries": [{k: (_r(v, 6) if isinstance(v, float) else v) for k, v in r.items()}
                                         for r in mine.get("sample", [])]}
        out[key] = {"benchmark": bench, "window": win, "horizons": res}
    return {"assets": out, "values_compared": sum(8 * len(v["horizons"]) for v in out.values()),
            "mismatches": mismatches}


# ---------------------------------------------------------------- 6. Badges
def badges_report(data: dict, base: dict, cfg: dict) -> dict:
    out = {}
    for market in base["markets"]:
        rows = [a for a in base["assets"].values() if a["mk"] == market]
        has = lambda a, b: any(x["id"] == b for x in a["badges"])
        hc_old = hc_new = 0
        lost = []
        for a in rows:
            ev = a["eval"]["highly_consistent"]
            if ev.get("checks"):
                win_ok = next(c[2] for c in ev["checks"] if c[0] == "win")
                hc_old += bool(win_ok)
                hc_new += ev["state"] == "pass"
                if win_ok and ev["state"] != "pass":
                    lost.append(a["tk"])
        out[market] = {
            "states": {b: dict(pd.Series([a["eval"][b]["state"] for a in rows]).value_counts()) for b in BADGES},
            # eligible grants; the Walk-Forward badges also have a provisional tier (1.2.0), counted apart
            "granted": {b: sum(any(x["id"] == b and not x.get("prov") for x in a["badges"]) for a in rows) for b in BADGES},
            "granted_provisional": {b: sum(any(x["id"] == b and x.get("prov") for x in a["badges"]) for a in rows)
                                    for b in ENTRY_BADGES},
            "zone_tiers": {b: dict(pd.Series([(z, a["eval"][b]["zones"][z].get("tier", "excluded"),
                                               a["eval"][b]["zones"][z]["state"]) for a in rows
                                              for z in ("P90", "P95")]).value_counts().sort_index().rename(
                                    lambda t: " ".join(t)))
                           for b in ENTRY_BADGES},
            "co_occurrence": {b: {c: sum(has(a, b) and has(a, c) for a in rows) for c in BADGES} for b in BADGES},
            "assets_with_alerts": sum(bool(a["alerts"]) for a in rows),
            "alerts_by_n": dict(pd.Series([x["n"] for a in rows for x in a["alerts"]]).value_counts().sort_index()),
            "contradictions": {
                "highly_consistent+low_profitability": sorted(a["tk"] for a in rows if has(a, "highly_consistent")
                                                              and has(a, "low_profitability")),
                "high_risk+fast_recovery": sorted(a["tk"] for a in rows if has(a, "high_risk")
                                                  and has(a, "fast_recovery")),
                "elite+extreme_loss_alert": sorted(a["tk"] for a in rows if has(a, "elite") and a["alerts"])},
            "highly_consistent": {"rule_1.0_win_only": hc_old, "rule_current": hc_new, "lost": sorted(lost)},
        }
    bench_win = {}
    for market, spec in cfg["universe"]["markets"].items():
        b = data.get(spec["benchmark"])
        if b:
            s = weekly(spec["benchmark"], b)
            i0 = window_start(s, 20)
            res = {}
            for h in ("3", "5"):
                w = HORIZONS[h]
                g = [(s.p[i + w] / s.p[i]) ** (365.25 / (s.close_day[i + w] - s.close_day[i])) - 1
                     for i in range(i0, s.n - w) if s.obs[i] and s.obs[i + w]]
                res[h + "Y"] = {"n": len(g), "median_cagr": _r(100 * float(np.median(g))),
                                "win_rate": _r(100 * float(np.mean(np.array(g) > 0)), 1)}
            bench_win[spec["benchmark"]] = res
    out["benchmark_own_20y_window"] = bench_win
    return out


# ---------------------------------------------------------------- 7. Out of sample
def _forward(series, cut: date, weeks: int):
    i = (cut - series.start).days // 7
    if i < 0 or i + weeks >= series.n or not series.obs[i] or not series.obs[i + weeks]:
        return None
    return (series.p[i + weeks] / series.p[i]) ** (365.25 / (series.close_day[i + weeks] - series.close_day[i])) - 1


def _forward_loss(series, cut: date, weeks: int):
    i = (cut - series.start).days // 7
    if i < 0 or i + weeks >= series.n or not series.obs[i]:
        return None
    path = [series.p[j] for j in range(i, i + weeks + 1) if series.obs[j]]
    return max(0.0, 1 - min(path) / series.p[i])


def _trailing(series, cut: date, years: int = 10):
    i = (cut - series.start).days // 7
    j = i - 52 * years
    if j < 0 or i >= series.n or not series.obs[i] or not series.obs[j]:
        return None
    return (series.p[i] / series.p[j]) ** (365.25 / (series.close_day[i] - series.close_day[j])) - 1


def _spearman(a: pd.Series, b: pd.Series) -> float:
    return float(a.corr(b, method="spearman"))


def out_of_sample(data: dict, meta: dict, cfg: dict, first: int = 2003, last: int = 2023) -> dict:
    markets = cfg["universe"]["markets"]
    benches = {m: s["benchmark"] for m, s in markets.items()}
    sub = {k: v for k, v in data.items()
           if (meta.get(k, {}).get("market") or v.get("grupo")) in markets or k in benches.values()}
    full = {k: weekly(k, v) for k, v in sub.items()}
    p90_entries = {k: [e for e in study_entries(s)[0] if e.z == "P90" and e.status == "filled"]
                   for k, s in full.items() if k not in benches.values()}
    cuts = []
    for y in range(first, last + 1):
        d = date(y, 12, 28)
        cuts.append(d - timedelta(days=d.weekday()))
    rows, sizes = [], []
    for cut in cuts:
        old = {k: t for k, e in sub.items() if (t := truncate(e, cut)) is not None}
        then = build(old, meta, cpi={}, config=cfg)
        for market in markets:
            mrows = [a for a in then["assets"].values() if a["mk"] == market]
            sizes.append({"cut": cut.isoformat(), "market": market, "assets": len(mrows),
                          "profitability_scored": sum(a["prof"]["score"] is not None for a in mrows),
                          "p90_scored": sum(a["strat"]["z"]["P90"]["s"] is not None for a in mrows),
                          "groups": dict(pd.Series([a["prof"]["g"] for a in mrows if a["prof"]["score"] is not None],
                                                   dtype=object).value_counts())})
        for k, a in then["assets"].items():
            score, p90 = a["prof"]["score"], a["strat"]["z"]["P90"]["s"]
            if score is None and p90 is None:
                continue
            s, b = full[k], full[benches[a["mk"]]]
            ci = (cut - s.start).days // 7
            later = [e for e in p90_entries[k] if e.i > ci and e.i + 156 < s.n and s.obs[e.i + 156]]
            later_med = float(np.median([(s.p[e.i + 156] / e.px) ** (365.25 / (s.close_day[e.i + 156]
                                                                                - s.open_day[e.i + 1])) - 1
                                         for e in later])) if later else None
            row = {"cut": cut, "year": cut.year, "k": k, "mk": a["mk"], "g": a["prof"]["g"], "prof": score,
                   "p90": p90, "tr10": _trailing(s, cut), "loss5": _forward_loss(s, cut, 260),
                   "later_p90": later_med, "later_p90_n": len(later)}
            for h, w in (("3", 156), ("5", 260)):
                f, fb = _forward(s, cut, w), _forward(b, cut, w)
                row["f" + h] = f
                row["x" + h] = None if f is None or fb is None else f - fb
            rows.append(row)
    df = pd.DataFrame(rows)
    out = {"cuts": [c.isoformat() for c in cuts], "sizes": sizes, "markets": {}}
    for market in markets:
        d = df[df.mk == market]
        res = {}
        for h in ("3", "5"):
            per_cut = []
            for cut, g in d.dropna(subset=["prof", "f" + h]).groupby("cut"):
                if len(g) >= 8:
                    per_cut.append({"year": cut.year, "ic": _r(_spearman(g.prof, g["f" + h]), 3), "n": len(g)})
            ics = np.array([x["ic"] for x in per_cut])
            step = int(h)
            last_year = per_cut[-1]["year"] if per_cut else None
            sparse = [x for x in per_cut if (last_year - x["year"]) % step == 0]
            sv = np.array([x["ic"] for x in sparse])
            band = d.dropna(subset=["prof", "f" + h, "x" + h]).copy()
            band["band"] = pd.cut(band.prof, [-1, 30, 70, 101], labels=["<30", "30-70", ">=70"])
            bands = band.groupby("band", observed=True).agg(
                n=("f" + h, "size"), median_cagr=("f" + h, "median"), mean_cagr=("f" + h, "mean"),
                median_excess=("x" + h, "median"), beat_share=("x" + h, lambda v: float((v > 0).mean())))
            spreads = []
            for cut, g in band.groupby("cut"):
                if len(g) >= 9:
                    q = g.prof.rank(pct=True)
                    spreads.append({"year": cut.year, "spread_pp": _r(100 * (g[q > 2 / 3]["x" + h].median()
                                                                             - g[q <= 1 / 3]["x" + h].median()), 1)})
            res[h + "Y"] = {
                "per_cut": per_cut, "mean_ic": _r(float(ics.mean()), 3) if ics.size else None,
                "positive_cuts": f"{int((ics > 0).sum())}/{ics.size}",
                "non_overlapping": sparse, "non_overlapping_mean": _r(float(sv.mean()), 3) if sv.size else None,
                "non_overlapping_t": _r(float(sv.mean() / (sv.std(ddof=1) / math.sqrt(sv.size))), 2)
                if sv.size > 2 and sv.std(ddof=1) > 0 else None,
                "bands": {str(i): {c: _r(100 * v, 1) if c != "n" else int(v) for c, v in r.items()}
                          for i, r in bands.iterrows()},
                "tercile_spread": spreads,
                "tercile_spread_mean": _r(float(np.mean([s["spread_pp"] for s in spreads])), 2) if spreads else None,
            }
        base_ic, prof_ic = [], []
        for cut, g in d.dropna(subset=["prof", "tr10", "x5"]).groupby("cut"):
            if len(g) >= 8:
                base_ic.append(_spearman(g.tr10, g.x5))
                prof_ic.append(_spearman(g.prof, g.x5))
        res["baseline_trailing_10y_cagr"] = {"cuts": len(base_ic), "mean_ic": _r(float(np.mean(base_ic)), 3) if base_ic else None,
                                             "score_mean_ic_same_rows": _r(float(np.mean(prof_ic)), 3) if prof_ic else None}
        groups = {}
        for gid in cfg["ranking_groups"]:
            vals = [(cut.year, _r(_spearman(g.prof, g.x5), 2), len(g))
                    for cut, g in d[d.g == gid].dropna(subset=["prof", "x5"]).groupby("cut") if len(g) >= 10]
            if vals:
                groups[gid] = {"mean_ic": _r(float(np.mean([v[1] for v in vals])), 3), "cuts": vals}
        res["groups_5y"] = groups
        loss = [_spearman(g.prof, -g.loss5) for _, g in d.dropna(subset=["prof", "loss5"]).groupby("cut") if len(g) >= 10]
        res["later_max_loss_5y"] = {"mean_ic_score_vs_lower_loss": _r(float(np.mean(loss)), 3) if loss else None,
                                    "positive_cuts": f"{sum(x > 0 for x in loss)}/{len(loss)}"}
        p90 = d.dropna(subset=["p90"])
        tested = [(cut.year, len(g.dropna(subset=["later_p90"])))
                  for cut, g in p90.groupby("cut")]
        res["p90_zone_score"] = {"cuts_with_scores": sorted({c.year for c in p90.cut}),
                                 "assets_with_later_completed_p90_entries": tested,
                                 "testable": any(n >= 8 for _, n in tested)}
        out["markets"][market] = res
    return out


# ---------------------------------------------------------------- 8-9. Pillars and data rules
def pillars(base: dict) -> dict:
    out = {}
    for market in base["markets"]:
        rows = []
        for a in base["assets"].values():
            if a["mk"] != market or a["prof"]["g"] != "consolidated" or a["prof"]["score"] is None:
                continue
            s5 = a["prof"]["h"]["5"]["s"]
            rows.append({"score": a["prof"]["score"], "median": s5["med"], "p25": s5["p25"], "outperf": s5["out"],
                         "mae": s5["mae"], "score_3y": a["prof"]["h"]["3"]["sc"], "score_5y": a["prof"]["h"]["5"]["sc"]})
        if rows:
            c = pd.DataFrame(rows).corr(method="spearman").round(2)
            out[market] = {"n": len(rows), "spearman": {i: dict(r) for i, r in c.iterrows()}}
    return out


def data_rules(base: dict) -> dict:
    out = {"strategy_zone_data_failures": [], "profitability_data_code": [], "p90_score_without_profitability": []}
    for k, a in base["assets"].items():
        if a["x"]:
            continue
        for z in ("P90", "P95"):
            q = a["strat"]["z"][z]
            if not q["dq"]["ok"] and a["strat"]["wf_start"]:
                out["strategy_zone_data_failures"].append(
                    {"asset": k, "zone": z, "signal_coverage_pct": a["strat"]["dq"]["cov"], "path_share_pct": q["dq"]["path"],
                     "score_set": q["ns"], "completed_5y": q["n5"], "code": q["code"]})
        if a["prof"].get("code") == "data":
            out["profitability_data_code"].append({"asset": k, "why": a["prof"]["why"]})
        if a["strat"]["z"]["P90"]["s"] is not None and a["prof"]["score"] is None:
            out["p90_score_without_profitability"].append({
                "asset": k, "p90": a["strat"]["z"]["P90"]["s"], "profitability_why": a["prof"].get("why"),
                "signal_period_coverage_pct": a["strat"]["dq"]["cov"]})
    return out


# ---------------------------------------------------------------- 10. Score set (v1.1.1)
def score_set(data: dict, base: dict, cfg: dict) -> dict:
    """Checks the zone-score episodes against the raw observation flags of the payload, and lists the episodes kept
    out of the score set with what the 1.1.0 rule computed for them (a carried price used as an exit)."""
    score_h = {h: cfg["horizons"][h] for h in cfg["strategy"]["horizons"]}
    min_share = cfg["strategy"]["data"]["min_path_share"]
    out = {"signals_checked": 0, "zones_checked": 0, "reference_checked": 0, "violations": [], "excluded": [],
           "reference": []}
    bad = out["violations"].append
    for k, a in sorted(base["assets"].items()):
        entry = data[k]
        n = int(entry.get("nc", len(entry["p"])))
        raw = (entry.get("obs") or "1" * n)[:n]
        start = date.fromisoformat(entry["start"])

        def week_of(iso: str) -> int:
            return (date.fromisoformat(iso) - start).days // 7

        def observed(i: int) -> bool:
            return 0 <= i < n and raw[i] == "1"
        series, fills = None, None
        for z in ("P90", "P95"):
            q = a["strat"]["z"][z]
            out["zones_checked"] += 1
            for week, _, _ in q["signals"]:
                i = week_of(week)
                out["signals_checked"] += 1
                for h, w in score_h.items():
                    if not observed(i + w):
                        bad({"asset": k, "zone": z, "signal": week, "check": f"{h}Y exit not observed"})
            if len(q["signals"]) != q["ns"] or any((q["h"].get(h) or {}).get("n", 0) != q["ns"] for h in score_h):
                bad({"asset": k, "zone": z, "check": "3Y and 5Y components do not share the score set",
                     "ns": q["ns"], "n": {h: (q["h"].get(h) or {}).get("n", 0) for h in score_h}})
            if q["s"] is not None:
                for h in score_h:
                    hh = q["h"][h]
                    share = hh["mae_n"] / hh["n"] if hh.get("n") else None
                    if share is None or share < min_share or abs(100 * share - (q["dq"]["path"].get(h) or -1)) > 0.05:
                        bad({"asset": k, "zone": z, "check": f"{h}Y path rule", "share": share,
                             "payload_pct": q["dq"]["path"].get(h)})
            for week, horizons in q["drop"]:
                i = week_of(week)
                if series is None:
                    series = weekly(k, entry)
                    fills = {e.i: e.px for e in study_entries(series)[0] if e.status == "filled"}
                for h in horizons:
                    w = score_h[h]
                    if observed(i + w):
                        bad({"asset": k, "zone": z, "signal": week, "check": f"dropped but {h}Y exit observed"})
                    px = fills.get(i)
                    old = None
                    if px is not None and i + w < series.n:
                        t = trades(series, [i], w, "open", px=[px], path_coverage=cfg["path_coverage"])
                        old = _r(100 * float(t.cagr[0]), 3)
                    last = max((j for j in range(i + w) if observed(j)), default=None)
                    out["excluded"].append({
                        "asset": k, "zone": z, "signal": week, "horizon": h + "Y",
                        "exit_week": (start + timedelta(days=7 * (i + w))).isoformat(),
                        "exit_observed": observed(i + w),
                        "carried_price": _r(entry["p"][i + w], 4) if i + w < n else None,
                        "last_observed_week": (start + timedelta(days=7 * last)).isoformat() if last is not None else None,
                        "last_observed_price": _r(entry["p"][last], 4) if last is not None else None,
                        "fill_price": _r(px, 4), "cagr_with_carried_price_pct": old,
                        "in_5y_risk_set": observed(i + score_h.get("5", w))})
        ref = a["strat"]["ref"]
        if a["strat"]["wf_start"]:
            if series is None:
                series = weekly(k, entry)
            entries, lines, s0 = study_entries(series)
            eligible = [i for i in range(s0, series.n) if series.obs[i] and lines.el[i]
                        and real_fill(i, series)["status"] == "filled"]
            both = [i for i in eligible if all(observed(i + w) for w in score_h.values())]
            ended = [i for i in eligible if i + max(score_h.values()) < n]
            out["reference_checked"] += 1
            miss = len(ended) - sum(1 for i in ended if all(observed(i + w) for w in score_h.values()))
            if len(both) != ref["n"] or miss != ref.get("miss"):
                bad({"asset": k, "check": "any-week reference", "payload": [ref["n"], ref.get("miss")],
                     "independent": [len(both), miss]})
            if miss:
                out["reference"].append({"asset": k, "weeks": ref["n"], "unobserved_exit": miss})
    return out


# ---------------------------------------------------------------- report
def return_rank_check(data: dict, page: dict, cfg: dict) -> dict:
    """Check all published CAGR columns, missing windows and local ranks against JS makeView."""
    if not node_available():
        return {"node": False, "checked": 0, "mismatches": ["Node unavailable: chart CAGR parity not checked"]}
    groups = cfg["ranking_groups"]
    years = sorted({5, 10} | {g["window_years"] for g in groups.values() if g["window_years"]})
    charts = dd_studies(data, data, configs=(), cagr_years=years)
    issues, leaders, ranks, overall = [], {}, {}, {}
    columns, available = 0, 0

    def compare(label, displayed, expected):
        nonlocal columns, available
        columns += 1
        available += expected is not None
        if displayed != expected:
            issues.append(f"{label}: published {displayed}, chart {expected}")

    for k, e in data.items():
        for y in ("5", "10"):
            w = charts[k]["windows"][y]
            compare(f"{k} map headline {y}Y", (e.get("st") or {}).get("c" + y), w["display"] if w else None)
    for k, a in page["assets"].items():
        if k not in charts:
            issues.append(f"{k}: missing Drawdown Map")
            continue
        windows, p = charts[k]["windows"], a["prof"]
        for y in ("5", "10"):
            w = windows[y]
            compare(f"{k} Profitability latest {y}Y", p["recent"][y], w["display"] if w else None)
            published = p["overall"][y]
            if w and published:
                if (not math.isclose(published["annual"], w["annual"], rel_tol=1e-12, abs_tol=1e-9)
                        or any(published[f] != w[f] for f in ("display", "from", "to", "carried"))):
                    issues.append(f"{k} Overall {y}Y: window differs from the chart")
                if p["code"] == "scored":
                    overall.setdefault((a["mk"], y), {})[k] = w["annual"]
                elif published["rank"] is not None or published["rank_n"] is not None:
                    issues.append(f"{k} Overall {y}Y: ineligible stock has a position")
            elif published is not w:
                issues.append(f"{k} Overall {y}Y: window availability differs")
        gid = p["g"]
        w, hold = windows.get(str(groups[gid]["window_years"])), p["hold"]
        compare(f"{k} Buy & hold", hold.get("display") if hold else None, w["display"] if w else None)
        if w and hold:
            if (not math.isclose(hold["annual"], w["annual"], rel_tol=1e-12, abs_tol=1e-9)
                    or any(hold.get(f) != w[f] for f in ("from", "to", "carried"))):
                issues.append(f"{k}: unrounded CAGR or grid endpoints differ from the chart")
        elif w is not hold:
            issues.append(f"{k}: buy-and-hold window availability differs")
        if p["code"] == "scored" and w:
            ranks.setdefault((a["mk"], gid), {})[k] = w["annual"]
        elif p["return_rank"] is not None or p["code"] == "scored":
            issues.append(f"{k}: inconsistent rank eligibility")
    for (market, gid), values in ranks.items():
        for k, v in values.items():
            rank = 1 + sum(x > v for x in values.values())
            if page["assets"][k]["prof"]["return_rank"] != rank:
                issues.append(f"{k}: expected chart-based rank {rank}")
            if rank == 1:
                leaders.setdefault(market, {}).setdefault(gid, []).append(k)
    overall_counts = {}
    for (market, y), values in overall.items():
        overall_counts.setdefault(market, {})[y] = len(values)
        for k, v in values.items():
            published = page["assets"][k]["prof"]["overall"][y]
            rank = 1 + sum(x > v for x in values.values())
            if (published["rank"], published["rank_n"]) != (rank, len(values)):
                issues.append(f"{k} Overall {y}Y: expected {rank} of {len(values)} in {market}")
    return {"node": True, "map_assets": len(data), "profitability_assets": len(page["assets"]),
            "columns": columns, "available": available, "unavailable": columns - available,
            "checked": sum(map(len, ranks.values())), "overall_ranked": overall_counts,
            "mismatches": issues, "leaders": leaders}


def consistency_check(data: dict, page: dict, cfg: dict) -> dict:
    """Reconstruct the two strict benchmark wins by joining price observations on the chart weeks."""
    def observed_quotes(k):
        s = weekly(k, data[k], complete_only=False)
        return pd.Series(s.p, index=pd.date_range(s.start, periods=s.n, freq="7D")).where(s.obs)

    indexes = {m: observed_quotes(spec["benchmark"]) for m, spec in cfg["universe"]["markets"].items()
               if spec["benchmark"] in data}
    measured, both, issues = {}, {}, []
    for k, a in page["assets"].items():
        m, p = a["mk"], a["prof"]
        windows, actual = p["overall"], p["halves"]
        if windows["10"] and windows["5"] and p["code"] == "scored" and m in indexes:
            dates = [windows["10"]["from"], windows["5"]["from"], windows["10"]["to"]]
            days = np.diff(pd.to_datetime(dates).values.astype("datetime64[D]").astype(int))
            quotes = pd.concat([observed_quotes(k), indexes[m]], axis=1).reindex(pd.to_datetime(dates)).to_numpy()
            if np.isfinite(quotes).all() and (quotes > 0).all() and (days > 0).all():
                rates = 100 * ((quotes[1:] / quotes[:-1]) ** (365.25 / days[:, None]) - 1)
                edges = rates[:, 0] - rates[:, 1]
                wins = int((edges > 0).sum())
                measured[m] = measured.get(m, 0) + 1
                both[m] = both.get(m, 0) + int(wins == 2)
                if (actual.get("wins") != wins or actual.get("weeks") != dates
                        or len(actual.get("periods", [])) != 2
                        or not math.isclose(actual["worst_edge"], float(edges.min()), abs_tol=1e-9)
                        or not np.allclose([[r["asset"], r["index"], r["edge"]] for r in actual["periods"]],
                                           np.column_stack((rates, edges)), rtol=1e-12, atol=1e-9)):
                    issues.append(f"{k}: halves differ from matched observations")
                continue
        if not actual.get("why") or "wins" in actual:
            issues.append(f"{k}: non-comparable periods must not receive a result")
    return {"measured": measured, "both": both, "mismatches": issues}


def run(page: Path, cases_keys=CASES, skip_oos: bool = False) -> dict:
    data, embedded = page_payloads(page)
    meta = meta_for(data)
    cfg = load_config()
    base = build(data, meta, cpi={}, config=cfg)
    report = {"version": cfg["version"], "page": str(page), "generated": base["generated"],
              "embedded_version": (embedded or {}).get("v")}
    report["strategy_status"] = strategy_status(base)
    report["episode_matrix"] = episode_matrix(data, base, cfg)
    report["cases"] = cases(data, base, cases_keys)
    report["reconciliation"] = {k: reconciliation(data, k, (base["assets"][k]["prof"].get("win") or {}).get("y", 20))
                                for k in cases_keys if k in base["assets"] and base["assets"][k]["prof"].get("win")}
    report["reconstruction"] = reconstruction(data, base, cfg)
    checked = embedded if embedded and embedded["v"] == cfg["version"] else base
    report["return_ranks"] = return_rank_check(data, checked, cfg)
    if checked is not embedded:
        report["return_ranks"]["mismatches"].append("The displayed Profitability payload is absent or from a different version")
    for k in sorted(base["assets"].keys() ^ checked["assets"].keys()):
        report["return_ranks"]["mismatches"].append(f"{k}: generated and displayed asset coverage differ")
    report["map_results"] = map_results_check(data, checked)
    report["consistency"] = consistency_check(data, checked, cfg)
    report["badges"] = badges_report(data, base, cfg)
    report["pillars"] = pillars(base)
    report["data_rules"] = data_rules(base)
    report["score_set"] = score_set(data, base, cfg)
    if not skip_oos:
        report["out_of_sample"] = out_of_sample(data, meta, cfg)
    return report


def _json_default(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return float(v)
    if isinstance(v, (date,)):
        return v.isoformat()
    return str(v)


def markdown(report: dict) -> str:
    lines = ["# Profitability — diagnostic report", "",
             f"Methodology v{report['version']} · page {report['page']} · rebuilt {report['generated']}", ""]
    titles = (("strategy_status", "1. Strategy status and reason codes"), ("episode_matrix", "2. Episode matrix"),
              ("cases", "3. Case assets against the Drawdown Map"), ("reconciliation", "4. Any week reconciliation (Shapley)"),
              ("reconstruction", "5. Independent reconstruction"), ("badges", "6. Badges"),
              ("out_of_sample", "7. Out-of-sample check"), ("pillars", "8. Pillar correlations"),
              ("data_rules", "9. Data rules"), ("score_set", "10. Score set (v1.1.1)"),
              ("return_ranks", "11. Live chart CAGR parity: all map headlines, Profitability columns and ranks"),
              ("map_results", "12. All Entry Performance cells vs Drawdown Map Results"),
              ("consistency", "13. Two consecutive five-year periods vs local index"))
    for key, title in titles:
        if key in report:
            lines += [f"## {title}", "", "```json", json.dumps(report[key], indent=1, ensure_ascii=False,
                                                               default=_json_default), "```", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("page", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cases", default=",".join(CASES), help="comma-separated case assets")
    parser.add_argument("--skip-oos", action="store_true", help="skip the out-of-sample rebuilds (about 30 s)")
    args = parser.parse_args()
    report = run(args.page, [c.strip() for c in args.cases.split(",") if c.strip()], args.skip_oos)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "diagnostics.json").write_text(json.dumps(report, indent=1, ensure_ascii=False,
                                                             default=_json_default), encoding="utf-8")
    (args.output / "diagnostics.md").write_text(markdown(report), encoding="utf-8")
    print(f"Diagnostics written to {args.output}")
    rec = report["reconstruction"]
    print(f"  independent reconstruction: {rec['values_compared']} values, {len(rec['mismatches'])} mismatches")
    ranks = report["return_ranks"]
    print(f"  chart CAGRs: {ranks.get('columns', 0)} columns, {ranks['checked']} local ranks, "
          f"{len(ranks['mismatches'])} mismatches")
    parity = report["map_results"]
    print(f"  Results parity: {parity['cells']} cells, {len(parity['mismatches'])} mismatches"
          if parity["node"] else "  Results parity not checked: Node unavailable")
    print(f"  descriptive vs browser: {len(report['cases']['descriptive_vs_browser_mismatches'])} mismatches")
    ss = report["score_set"]
    print(f"  score set: {ss['signals_checked']} signals, {ss['zones_checked']} zones, {ss['reference_checked']} "
          f"references checked, {len(ss['violations'])} violations, {len(ss['excluded'])} episode exits kept out")
    split = report["consistency"]
    print(f"  index halves: {split['measured']} measured; {split['both']} beat both; {len(split['mismatches'])} mismatches")
    if ranks["mismatches"] or parity["mismatches"] or split["mismatches"]:
        raise SystemExit("Return ranks, benchmark halves or Entry Performance differ; see diagnostics.json")


if __name__ == "__main__":
    main()
