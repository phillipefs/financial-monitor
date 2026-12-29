"""Profitability Score (Any week) and Strategy Score (Walk-Forward P90/P95), computed from the drawdown payload.

``build`` returns the page payload. It reads the payload entries and never modifies them. Every weight, minimum
and threshold comes from ``config.json``; README.md documents the formulas.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import numpy as np

from .series import Weekly, dividend_points, weekly, window_start
from .stats import (adverse_excursion, cagr, competition_ranks, median, non_overlapping, percentile_scores,
                    quantile, rolling_min, share, weighted)
from .walkforward import Entry, chart_window_cagr, real_fill, study_entries

CONFIG_PATH = Path(__file__).with_name("config.json")
CPI_PATH = Path(__file__).resolve().parent.parent / "fundamentals" / "cpi_monthly.json"
ZONES = ("P90", "P95")
# Walk-Forward badges with evidence tiers (1.2.0); each counts its own episode set
EXIT_BADGES = ("fast_exit", "prolonged_p95")
ENTRY_BADGES = ("low_risk", "fast_recovery", "efficient_timing", "high_risk", *EXIT_BADGES)


# ---------------------------------------------------------------- configuration and inputs
def validate_config(cfg: dict) -> dict:
    """Weights must add up to 1 and every group needs a window when it scores."""
    def check(weights: dict, label: str):
        if weights and abs(sum(weights.values()) - 1.0) > 1e-9:
            raise ValueError(f"Profitability config: {label} weights add up to {sum(weights.values())}, not 1")
    check(cfg["profitability"]["pillars"], "profitability pillars")
    check(cfg["strategy"]["pillars"], "strategy pillars")
    check(cfg["strategy"]["zones"], "strategy zones")
    check(cfg["strategy"]["horizons"], "strategy horizons")
    for gid, group in cfg["ranking_groups"].items():
        check(group["score_horizons"], f"{gid} horizons")
        if group["score_horizons"] and not group["window_years"]:
            raise ValueError(f"Profitability config: group {gid} scores without a window")
        if set(group["score_horizons"]) - set(cfg["horizons"]):
            raise ValueError(f"Profitability config: group {gid} uses an unknown horizon")
    statuses = [s["id"] for s in cfg["history_status"]]
    if set(statuses) != set(cfg["ranking_groups"]):
        raise ValueError("Profitability config: history statuses and ranking groups must match")
    try:
        hc = cfg["badges"]["highly_consistent"]
        percents = [float(hc["min_win_rate"]), float(hc["min_outperformance"])]
        data = cfg["strategy"]["data"]
        shares = [float(data["min_signal_coverage"]), float(data["min_path_share"])]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Profitability config: missing or invalid 1.1 rule ({exc})") from exc
    if not all(0 <= v <= 100 for v in percents) or not all(0 < v <= 1 for v in shares):
        raise ValueError("Profitability config: Highly Consistent rules are percents (0-100) and Strategy data "
                         "rules are shares (0-1]")
    for bid in ENTRY_BADGES:      # 1.2.0: eligible (min_episodes) and provisional tiers
        rule = cfg["badges"][bid]
        low, high = rule.get("provisional_min_episodes"), rule.get("min_episodes")
        if not isinstance(low, int) or not isinstance(high, int) or not 1 <= low < high:
            raise ValueError(f"Profitability config: {bid} needs 1 <= provisional_min_episodes < min_episodes")
    return cfg


def load_config(path: Optional[Path] = None) -> dict:
    return validate_config(json.loads(Path(path or CONFIG_PATH).read_text(encoding="utf-8")))


def load_cpi(path: Optional[Path] = None) -> dict:
    """Monthly price indices by currency ({"BRL": {"2005-01": level, ...}, ...}); {} when unavailable."""
    try:
        raw = json.loads(Path(path or CPI_PATH).read_text(encoding="utf-8"))
        return {code: dict(series["data"]) for code, series in raw["series"].items()}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def monthly_levels(series: dict) -> tuple:
    """{"YYYY-MM": level} -> (first month as numpy month number, levels with NaN for missing months)."""
    months = sorted(series)
    first = np.datetime64(months[0], "M").astype(np.int64)
    last = np.datetime64(months[-1], "M").astype(np.int64)
    levels = np.full(int(last - first) + 1, np.nan)
    for month, level in series.items():
        levels[int(np.datetime64(month, "M").astype(np.int64) - first)] = float(level)
    return int(first), levels


# ---------------------------------------------------------------- formatting helpers
def _num(value, digits: int = 2):
    if value is None:
        return None
    value = float(value)
    return round(value, digits) if math.isfinite(value) else None


def _pct(value, digits: int = 2):
    return None if value is None else _num(float(value) * 100, digits)


def _iso(series: Weekly, day_offset) -> str:
    return (series.start + timedelta(days=int(day_offset))).isoformat()


# ---------------------------------------------------------------- trades
@dataclass
class Trades:
    signal: np.ndarray       # signal (or entry) week of each trade
    start_day: np.ndarray    # days from series.start to the entry session
    end_day: np.ndarray      # days from series.start to the exit session
    tr: np.ndarray           # total return (fraction)
    cagr: np.ndarray         # annualized from the actual elapsed days
    mae: np.ndarray          # NaN where less than the required share of the path was observed
    observed_loss: np.ndarray  # Drawdown Map: all observed weekly closes, no additional coverage gate
    bench: np.ndarray        # benchmark CAGR over the same weeks (NaN when not comparable)
    cdi: np.ndarray          # CDI CAGR over the same sessions (NaN when not covered)
    real: np.ndarray         # CPI-deflated CAGR (NaN when the CPI does not cover both months)

    @property
    def excess(self) -> np.ndarray:
        return self.cagr - self.bench


def trades(series: Weekly, signals, weeks: int, mode: str, *, px=None, bench: Optional[Weekly] = None,
           cdi=None, cpi: Optional[tuple] = None, path_coverage: float = 0.9) -> Trades:
    """Trades whose entry and exit weeks are known to be observed.

    ``close``: buy at the close of week s, sell at the close of week s + weeks (Any week).
    ``open``: buy at ``px``, the execution price in week s + 1 (Close Below), sell at the close of week s + weeks.
    MAE uses the observed weekly closes of the holding path (never intraweek lows)."""
    s = np.asarray(signals, dtype=np.int64)
    p, obs = series.p, series.obs
    exit_ = s + weeks
    if mode == "close":
        price = p[s]
        start_day = series.close_day[s]
        first, length = s, weeks + 1
    elif mode == "open":
        price = np.asarray(px, dtype=float)
        start_day = series.open_day[s + 1]
        first, length = s + 1, weeks
    else:
        raise ValueError(mode)
    end_day = series.close_day[exit_]
    factor = p[exit_] / price
    days = (end_day - start_day).astype(float)
    growth = cagr(factor, days) if len(s) else np.empty(0)

    lows, counts = rolling_min(p, obs, length)
    if len(s):
        lowest, observed = lows[first], counts[first]
        observed_loss = adverse_excursion(lowest, price)
        mae = np.where(observed / length >= path_coverage, observed_loss, np.nan)
    else:
        observed_loss = mae = np.empty(0)

    bench_cagr = np.full(len(s), np.nan)
    shift = series.shift_to(bench) if bench is not None else None
    if shift is not None and len(s):
        a = (s if mode == "close" else s + 1) + shift          # benchmark entry week
        b = exit_ + shift                                       # benchmark exit week
        inside = (a >= 0) & (b < bench.n)
        a_, b_ = np.where(inside, a, 0), np.where(inside, b, 0)
        if mode == "close":
            b_price, b_start = bench.p[a_], bench.close_day[a_]
            priced = np.ones(len(s), dtype=bool)
        else:
            b_price = np.array([np.nan if bench.o[k] is None else float(bench.o[k]) for k in a_])
            b_start = bench.open_day[a_]
            priced = np.isfinite(b_price)
        ok = inside & bench.obs[a_] & bench.obs[b_] & priced
        b_days = (bench.close_day[b_] - b_start).astype(float)
        with np.errstate(invalid="ignore", divide="ignore"):
            value = np.power(bench.p[b_] / b_price, 365.25 / b_days) - 1.0
        bench_cagr = np.where(ok, value, np.nan)

    cdi_cagr = np.full(len(s), np.nan)
    if cdi is not None and len(s):
        base = series.start.toordinal()
        cdi_factor = cdi.factor(base + start_day, base + end_day)
        cdi_cagr = np.where(np.isfinite(cdi_factor), cagr(np.nan_to_num(cdi_factor, nan=1.0), days), np.nan)

    real = np.full(len(s), np.nan)
    if cpi is not None and len(s):
        first_month, levels = cpi
        start64 = np.datetime64(series.start, "D")
        m0 = (start64 + start_day).astype("datetime64[M]").astype(np.int64) - first_month
        m1 = (start64 + end_day).astype("datetime64[M]").astype(np.int64) - first_month
        inside = (m0 >= 0) & (m1 >= 0) & (m0 < len(levels)) & (m1 < len(levels))
        c0 = np.where(inside, levels[np.clip(m0, 0, len(levels) - 1)], np.nan)
        c1 = np.where(inside, levels[np.clip(m1, 0, len(levels) - 1)], np.nan)
        with np.errstate(invalid="ignore"):
            real = np.power(factor / (c1 / c0), 365.25 / days) - 1.0
        real = np.where(np.isfinite(real), real, np.nan)
    return Trades(s, start_day, end_day, factor - 1.0, growth, mae, observed_loss, bench_cagr, cdi_cagr, real)


def _results_cell(t: Trades, years: int, *, sensitivity: bool = False) -> Optional[dict]:
    """Drawdown Map outcome/aggr, in unrounded percent (including its nominal holding years)."""
    if not t.tr.size:
        return None
    end = t.tr * 100
    ann = (np.power(1 + end / 100, 1 / years) - 1) * 100
    cell = {"ann": float(np.mean(ann)), "end": float(np.mean(end)),
            "win": int(np.count_nonzero(end > 0)) / len(end) * 100,
            "worst": -float(t.observed_loss.max()) * 100}
    if sensitivity:
        cell["without_best"] = float(np.delete(ann, np.argmax(ann)).mean()) if len(ann) > 1 else None
    return cell


def _trade_stats(t: Trades, weeks: int) -> dict:
    """Distribution of one set of trades (percent units, rounded for the page)."""
    n = len(t.signal)
    out = {"n": n}
    if not n:
        return out
    mae = t.mae[np.isfinite(t.mae)]
    comparable = np.isfinite(t.bench)
    excess = t.excess[comparable]
    out.update({
        "med": median(t.cagr), "mean": float(np.mean(t.cagr)), "p25": quantile(t.cagr, .25),
        "worst": float(np.min(t.cagr)), "wtr": float(np.min(t.tr)), "win": share(t.tr > 0),
        "cmp": int(comparable.sum()), "out": share(excess > 0), "ex": median(excess),
        "mae_n": int(mae.size), "mae": median(mae), "mae90": quantile(mae, .9),
        "maew": float(mae.max()) if mae.size else None,
        "m20": share(mae > .20), "m30": share(mae > .30),
        "nonov": non_overlapping(t.signal, weeks),
    })
    covered = np.isfinite(t.cdi)
    out["cdi_n"] = int(covered.sum())
    if covered.any():
        out.update({"cdi": median(t.cdi[covered]), "cdi_beat": share(t.cagr[covered] > t.cdi[covered]),
                    "cdi_ex": median(t.cagr[covered] - t.cdi[covered])})
    real = t.real[np.isfinite(t.real)]
    out["real_n"] = int(real.size)
    if real.size:
        out["real"] = median(real)
    return out


_PCT_FIELDS = ("med", "mean", "p25", "worst", "wtr", "win", "out", "ex", "mae", "mae90", "maew", "m20", "m30",
               "cdi", "cdi_beat", "cdi_ex", "real", "up", "exup")
# Fields of the descriptive entry statistics kept in the page payload (Entry Performance view).
_DESCRIPTIVE = ("n", "med", "mean", "win", "out", "ex", "mae", "maew", "up", "map")


def _public(stats: dict) -> dict:
    """Percent units with two decimals; counts and labels unchanged; raw floats dropped."""
    out = {}
    for key, value in stats.items():
        if key.startswith("_"):
            continue
        out[key] = _pct(value) if key in _PCT_FIELDS else value
    return out


def benchmark_halves(entry: dict, benchmark: Optional[dict], prof: dict) -> dict:
    """Compare the two halves of the live 10Y window on three matched, observed chart weeks."""
    if prof["code"] == "excluded":
        return {"why": "excluded"}
    ten, five = prof["overall"]["10"], prof["overall"]["5"]
    if not ten or not five:
        return {"why": "short"}
    if benchmark is None:
        return {"why": "benchmark"}
    if prof["code"] != "scored":
        return {"why": "data" if prof["code"] == "data" else "not_ranked"}
    weeks = [date.fromisoformat(value) for value in (ten["from"], five["from"], ten["to"])]
    if not weeks[0] < weeks[1] < weeks[2]:
        return {"why": "data"}

    def prices_at_weeks(source: dict) -> Optional[list[float]]:
        start, prices, obs = date.fromisoformat(source["start"]), source["p"], source.get("obs")
        result = []
        for week in weeks:
            i, off = divmod((week - start).days, 7)
            if off or not 0 <= i < len(prices) or (obs and obs[i] != "1"):
                return None
            px = prices[i]
            if not math.isfinite(px) or px <= 0:
                return None
            result.append(px)
        return result

    stock, index = prices_at_weeks(entry), prices_at_weeks(benchmark)
    if stock is None:
        return {"why": "data"}
    if index is None:
        return {"why": "benchmark"}
    periods = []
    for i in range(2):
        exponent = 365.25 / (weeks[i+1] - weeks[i]).days
        a, b = ((math.pow(px[i+1] / px[i], exponent) - 1) * 100 for px in (stock, index))
        periods.append({"asset": a, "index": b, "edge": a - b})
    return {"wins": sum(v["edge"] > 0 for v in periods), "worst_edge": min(v["edge"] for v in periods),
            "weeks": [w.isoformat() for w in weeks], "periods": periods}


# ---------------------------------------------------------------- Profitability (Any week)
def any_week(series: Weekly, i0: int, horizon: str, weeks: int, cfg: dict, *, bench=None, cdi=None,
             cpi=None) -> dict:
    """Every week from ``i0`` with a complete horizon: buy at its close, sell ``weeks`` weeks later at the close."""
    rules = cfg["profitability"]
    n = series.n
    last = n - 1 - weeks
    expected = max(0, last - i0 + 1)
    out = {"exp": expected, "n": 0, "ok": False}
    if not expected:
        out["why"] = "No entry in the window has completed this horizon."
        return out
    idx = np.arange(i0, last + 1)
    signals = idx[series.obs[idx] & series.obs[idx + weeks]]
    t = trades(series, signals, weeks, "close", bench=bench, cdi=cdi, cpi=cpi,
               path_coverage=cfg["path_coverage"])
    out.update(_trade_stats(t, weeks))
    out["cov"] = out["n"] / expected
    if out["n"]:
        out["from"] = _iso(series, t.start_day.min())
        out["to"] = _iso(series, t.end_day.max())
    reasons = []
    if out["n"] < rules["min_entries"]:
        reasons.append(f"{out['n']} valid entries (minimum {rules['min_entries']})")
    data_issue = out["cov"] < rules["min_coverage"] or bench is None or (
        out["n"] and (out["cmp"] / out["n"] < rules["min_benchmark_coverage"]
                      or out["mae_n"] / out["n"] < rules["min_mae_coverage"]))
    if out["cov"] < rules["min_coverage"]:
        reasons.append(f"{out['cov']:.0%} of expected entries observed (minimum {rules['min_coverage']:.0%})")
    if bench is None:
        reasons.append("benchmark unavailable")
    elif out["n"] and out["cmp"] / out["n"] < rules["min_benchmark_coverage"]:
        reasons.append(f"benchmark covers {out['cmp'] / out['n']:.0%} of entries "
                       f"(minimum {rules['min_benchmark_coverage']:.0%})")
    if out["n"] and out["mae_n"] / out["n"] < rules["min_mae_coverage"]:
        reasons.append(f"{out['mae_n'] / out['n']:.0%} of entries have an observed path "
                       f"(minimum {rules['min_mae_coverage']:.0%})")
    out["ok"] = not reasons
    if reasons:
        out["why"] = "; ".join(reasons)
        # "data": observation, benchmark or path coverage below its minimum (the raw values may be biased);
        # "sample": only too few entries.
        out["code"] = "data" if data_issue else "sample"
    out["cov"] = round(out["cov"], 4)
    return out


def history_status(years: float, cfg: dict) -> str:
    for status in cfg["history_status"]:
        if years >= status["min_years"]:
            return status["id"]
    return cfg["history_status"][-1]["id"]


# ---------------------------------------------------------------- Strategy (Walk-Forward P90/P95)
def _zone_status(count: int, cfg: dict) -> str:
    rules = cfg["strategy"]["status"]
    return "eligible" if count >= rules["eligible_min"] else "provisional" if count >= rules["provisional_min"] \
        else "insufficient"


def fast_recovery(series: Weekly, entries: list, cfg: dict) -> dict:
    """Weeks from the signal to the first weekly close >= entry * (1 + target), within 12 months.

    Entries that never reach the target stay in the denominator; their time counts as not reached."""
    rules = cfg["recovery"]
    horizon = rules["weeks_12m"]
    target = 1.0 + rules["target"]
    times, before, excluded = [], [], 0
    for e in entries:
        path = range(e.i + 1, e.i + horizon + 1)
        observed = [k for k in path if series.obs[k]]
        if len(observed) / horizon < cfg["path_coverage"]:
            excluded += 1
            continue
        hit = next((k for k in observed if series.p[k] >= e.px * target), None)
        times.append(math.inf if hit is None else hit - e.i)
        until = [series.p[k] for k in observed if hit is None or k <= hit]
        before.append(max(0.0, 1.0 - min(until) / e.px))
    out = {"n": len(times), "excl": excluded}
    if times:
        med = float(np.median(np.array(times, dtype=float)))
        reached = np.array([t for t in times if math.isfinite(t)])
        out.update({
            "med": None if not math.isfinite(med) else med,
            "reached": int(reached.size),
            "hit13": share([t <= rules["weeks_3m"] for t in times]),
            "hit26": share([t <= rules["weeks_6m"] for t in times]),
            "hit52": share([t <= rules["weeks_12m"] for t in times]),
            "mae_before": median(before),
        })
    return out


def fixed_zone_exits(series: Weekly, entries: list[Entry], first: int, cfg: dict) -> dict:
    """Time and depth until the first strict exit from the price line known at the signal."""
    horizon = cfg["horizons"]["1"]
    fast, risk = (cfg["badges"][key] for key in EXIT_BADGES)
    times, depths, measured = [], [], []
    initial = young = lost = deep = 0
    for e in entries:
        i, end = e.i, e.i + horizon
        if i == first:
            initial += 1
            continue
        if end >= series.n:
            young += 1
            continue
        obs = series.obs[i + 1:end + 1]
        if e.status != "filled" or not obs[-1] or obs.mean() < cfg["path_coverage"]:
            lost += 1
            continue
        high = float(series.p[:i + 1].max())
        line = high * (1 + e.line / 100)
        path = series.p[i:end + 1]
        hits = np.flatnonzero(path[1:] > line)
        stop = int(hits[0]) + 1 if hits.size else horizon
        if not obs[:stop].all():  # a missing close could have been the first exit
            lost += 1
            continue
        weeks = stop if hits.size else math.inf
        depth = max(0., 100 * (line - float(path[:stop + 1].min())) / high)
        times.append(weeks)
        depths.append(depth)
        measured.append(i)
        if weeks >= risk["min_weeks"] and (depth >= risk["min_depth_pp"] or
                                           math.isclose(depth, risk["min_depth_pp"], rel_tol=0, abs_tol=1e-12)):
            deep += 1
    n = len(times)
    return {"n": n, "med": _num(median(times)), "quick": sum(t <= fast["within_weeks"] for t in times),
            "no_exit": times.count(math.inf), "deep": deep, "depth_pp": _num(max(depths)) if depths else None,
            "young": young, "initial": initial, "lost": lost,
            "data": bool(lost and n / (n + lost) < cfg["strategy"]["data"]["min_path_share"]),
            "_measured": measured}


def strategy(series: Weekly, cfg: dict, *, bench=None) -> dict:
    """P90 and P95 entries of the Historical Walk-Forward study with Close Below execution.

    Each indicator uses the entries measurable at its own horizons (v1.1.1):
    - the zone scores (and Efficient Timing) pair 3Y and 5Y, so they use one score set: entries with a valid execution
      and both exits observed; the Any-week reference follows the same rule, so the uplift compares like with like;
    - 5Y risk (Low/High Risk, Extreme loss alert) uses every entry with its 5Y exit observed (``d["5"]``);
    - the descriptive statistics use every entry completed at each horizon, one horizon at a time.
    An unobserved exit week carries the previous close on the grid; that price is never used as an exit."""
    h5 = cfg["horizons"]["5"]
    score_h = {h: cfg["horizons"][h] for h in cfg["strategy"]["horizons"]}
    last_h = max(score_h.values())
    entries, lines, s0 = study_entries(series)
    n = series.n
    out = {"wf_start": series.week(lines.first).isoformat() if lines.first >= 0 else None, "z": {}}

    # Audit-only switches (absent from config.json): signals from a common date, the best episode left out, and given
    # entries left out ((asset, zone, signal week index) tuples: the badge sensitivity of `python -m profitability.audit`).
    since = cfg["strategy"].get("signal_since")
    exclude = cfg["strategy"].get("exclude_entries") or ()
    first_week = max(s0, -(-(date.fromisoformat(since) - series.start).days // 7)) if since else s0

    def complete(i: int, weeks: int) -> bool:
        return i + weeks < n and bool(series.obs[i + weeks])

    def scored_exits(i: int) -> bool:
        """Both score horizons ended with an observed exit week."""
        return all(complete(i, weeks) for weeks in score_h.values())

    def unobserved(i: int) -> list:
        """Score horizons that ended on an unobserved week (empty while a horizon is still open)."""
        return [h for h, weeks in score_h.items() if i + weeks < n and not series.obs[i + weeks]]

    def path_share(done: list, weeks: int) -> Optional[float]:
        """Share of the entries whose holding path (execution week to exit) is observed at the path minimum."""
        if not done:
            return None
        return sum(float(series.obs[e.i + 1:e.i + weeks + 1].mean()) >= cfg["path_coverage"] for e in done) / len(done)

    # Data quality of the signal period (v1.1.0): an unobserved week can hide or shift an episode.
    data_rules = cfg["strategy"]["data"]
    period = series.obs[first_week:n]
    coverage = float(period.mean()) if lines.first >= 0 and period.size else None
    out["dq"] = {"cov": coverage, "ok": coverage is not None and coverage >= data_rules["min_signal_coverage"]}

    # Any-week reference: every eligible week of the same period, executed the same way.
    signal_weeks = [i for i in range(first_week, n) if series.obs[i] and lines.el[i]]
    period_years = (signal_weeks[-1] - signal_weeks[0]) * 7 / 365.25 if signal_weeks else 0
    eligible = []
    for i in signal_weeks:
        fill = real_fill(i, series)
        if fill["status"] == "filled":
            eligible.append((i, fill["px"]))
    ref_rows = [(i, px) for i, px in eligible if scored_exits(i)]
    ref_weeks, ref_px = [i for i, _ in ref_rows], [px for _, px in ref_rows]
    ref = {"n": len(ref_weeks), "miss": sum(1 for i, _ in eligible if i + last_h < n and unobserved(i))}
    for h in score_h:
        t = trades(series, ref_weeks, cfg["horizons"][h], "open", px=ref_px, bench=bench,
                   path_coverage=cfg["path_coverage"])
        stats = _trade_stats(t, cfg["horizons"][h])
        ref[h] = {"med": stats.get("med"), "ex": stats.get("ex"), "n": stats["n"], "cmp": stats.get("cmp", 0)}
    if ref_weeks:
        ref["from"], ref["to"] = series.week(ref_weeks[0]).isoformat(), series.week(ref_weeks[-1]).isoformat()
    # Descriptive reference: every eligible week with that horizon complete (the Drawdown Map's Any week rows).
    ref["d"] = {}
    for h, weeks in cfg["horizons"].items():
        rows = [(i, px) for i, px in eligible if complete(i, weeks)]
        t = trades(series, [i for i, _ in rows], weeks, "open", px=[px for _, px in rows],
                   bench=bench, path_coverage=cfg["path_coverage"])
        stats = _trade_stats(t, weeks)
        ref["d"][h] = {"n": stats["n"], "med": stats.get("med"), "ex": stats.get("ex"),
                       "map": _results_cell(t, int(h))}
    out["ref"] = ref

    for zone in ZONES:
        ze = [e for e in entries if e.z == zone and e.i >= first_week and (series.key, zone, e.i) not in exclude]
        filled = [e for e in ze if e.status == "filled"]
        # Score set (v1.1.1): valid execution and every score horizon's exit observed, one set for 3Y and 5Y.
        cs = [e for e in filled if scored_exits(e.i)]
        if cfg["strategy"].get("drop_best") and len(cs) > 1:
            best = max(cs, key=lambda e: series.p[e.i + h5] / e.px)
            cs = [e for e in cs if e is not best]
        c5 = [e for e in filled if complete(e.i, h5)]            # 5Y risk set: d["5"], badges and alerts
        c1 = [e for e in filled if complete(e.i, cfg["recovery"]["weeks_12m"])]
        z = {"tot": len(ze), "fill": len(filled), "pend": sum(e.status == "pending" for e in ze),
             "gap": sum(e.status == "gap" for e in ze), "ns": len(cs), "n5": len(c5), "n1": len(c1),
             "st": _zone_status(len(cs), cfg), "h": {},
             "types": {k: sum(e.type == k for e in filled) for k in sorted({e.type for e in filled})},
             "signals": [[series.week(e.i).isoformat(), e.line, _num(e.px, 4)] for e in cs],
             # executed entries kept out of the score set: a score horizon ended on an unobserved week
             "drop": [[series.week(e.i).isoformat(), unobserved(e.i)] for e in filled if unobserved(e.i)]}
        if len(ze) == 1:
            z["only_signal"] = series.week(ze[0].i).isoformat()
        if cs:
            z["from"], z["to"] = series.week(cs[0].i).isoformat(), series.week(cs[-1].i).isoformat()
        for h in score_h:
            t = trades(series, [e.i for e in cs], cfg["horizons"][h], "open", px=[e.px for e in cs],
                       bench=bench, path_coverage=cfg["path_coverage"])
            stats = _trade_stats(t, cfg["horizons"][h])
            if stats["n"]:
                ref_h = ref[h]
                stats["up"] = None if ref_h["med"] is None else stats["med"] - ref_h["med"]
                stats["exup"] = None if ref_h["ex"] is None or stats["ex"] is None else stats["ex"] - ref_h["ex"]
                stats["_tr"] = t.tr.tolist()
            z["h"][h] = stats
        z["fr"] = fast_recovery(series, c1, cfg)
        z["exit"] = fixed_zone_exits(series, ze, s0, cfg)
        z["per_decade"] = len(ze) / period_years * 10 if period_years > 0 else None
        # Episodes whose horizon has ended but cannot be measured because a week was not observed (execution or exit),
        # per badge episode set (1.2.0): a badge kept under the provisional minimum by them was prevented by the data.
        w12 = cfg["recovery"]["weeks_12m"]
        gaps = [e for e in ze if e.status == "gap"]

        def unmeasured(weeks: int, ok) -> int:
            return sum(1 for e in gaps if e.i + weeks < n) + sum(1 for e in filled if e.i + weeks < n and not ok(e.i))
        z["lost"] = {"5": unmeasured(h5, lambda i: bool(series.obs[i + h5])),
                     "s": unmeasured(last_h, scored_exits),
                     "1": unmeasured(w12, lambda i: bool(series.obs[i + w12]))}
        # Path rule at each score horizon (v1.1.1): the share equals that component's mae_n / n.
        shares = {h: path_share(cs, weeks) for h, weeks in score_h.items()}
        z["dq"] = {"path": shares, "ok": out["dq"]["ok"] and all(
            v is None or v >= data_rules["min_path_share"] for v in shares.values())}

        # Descriptive statistics (v1.1.0): every episode completed at each horizon, as the Drawdown Map's Results.
        z["d"], z["mat"], z["why"] = {}, {}, {}
        for h, weeks in cfg["horizons"].items():
            done = [e for e in filled if complete(e.i, weeks)]
            t = trades(series, [e.i for e in done], weeks, "open", px=[e.px for e in done],
                       bench=bench, path_coverage=cfg["path_coverage"])
            stats = _trade_stats(t, weeks)
            cell = _results_cell(t, int(h), sensitivity=True)
            stats["map"] = cell
            if cell is not None:
                cell["edge"] = cell["ann"] - ref["d"][h]["map"]["ann"]
            if stats["n"]:
                ref_med = ref["d"][h]["med"]
                stats["up"] = None if ref_med is None else stats["med"] - ref_med
                stats["pth"] = path_share(done, weeks)
            z["d"][h] = stats
            waiting = [e for e in ze if e.status == "pending" or (e.status == "filled" and e.i + weeks >= n)]
            z["mat"][h] = {"n": len(waiting),
                           "next": series.week(min(e.i for e in waiting) + weeks).isoformat() if waiting else None,
                           "miss": sum(1 for e in filled if e.i + weeks < n and not series.obs[e.i + weeks])}
            z["why"][h] = _entry_code(lines.first < 0, len(ze), stats["n"], len(waiting), out["dq"]["ok"], cfg)
        out["z"][zone] = z
    return out


def _entry_code(short: bool, signals: int, done: int, waiting: int, data_ok: bool, cfg: dict) -> str:
    """Why a zone has (or lacks) completed entries at a horizon.

    short: under 5 years of history, so no Walk-Forward lines yet; none: no signal; maturing: signals whose horizon
    has not ended; data: the signal period fails the observation rule, or no signal could be measured (execution or
    exit week unobserved); sample / provisional / eligible: 1-4, 5-9, 10+ completed entries. Data quality is flagged
    separately (zone ``dq``), so measured values are never presented as clean when the period is not."""
    status = cfg["strategy"]["status"]
    if short:
        return "short"
    if not data_ok and not done:
        return "data"
    if not signals:
        return "none"
    if not done:
        return "maturing" if waiting else "data"
    return "eligible" if done >= status["eligible_min"] else "provisional" if done >= status["provisional_min"] \
        else "sample"


# ---------------------------------------------------------------- badges
# Each check is [code, value, passed]. The page labels a code and shows its rule from the configuration
# (PROFITABILITY_SCRIPT's CHECKS); the evaluation itself happens only here.
BADGE_IDS = ("elite", "highly_profitable", "highly_consistent", "low_risk", "fast_recovery", "efficient_timing",
             "high_risk", "low_profitability", *EXIT_BADGES)


def badges(rec: dict, cfg: dict) -> tuple[list, dict, list]:
    """A missing sample is 'na' (not evaluated), never a failure."""
    rules = cfg["badges"]
    group = cfg["ranking_groups"][rec["prof"]["g"]]
    horizon = group["badges"]
    prof = rec["prof"]
    evals, granted, alerts = {}, [], []

    def settle(bid: str, checks, extra: dict):
        state = "pass" if all(c[2] for c in checks) else "fail"
        evals[bid] = {"state": state, "checks": checks, **extra}
        return state

    def any_week_badge(bid: str, checks_fn):
        if rec.get("x"):
            evals[bid] = {"state": "na", "why": rec["x"]}
            return
        if not horizon:
            evals[bid] = {"state": "na", "why": f"Not evaluated for the {group['label']} group."}
            return
        h = prof["h"].get(horizon) or {}
        checks = checks_fn(h) if h.get("ok") else None
        if checks is None:
            evals[bid] = {"state": "na", "h": horizon,
                          "why": h.get("why") or "No comparable group of at least "
                                                 f"{cfg['normalization']['min_assets']} assets."}
        elif settle(bid, checks, {"h": horizon}) == "pass":
            granted.append({"id": bid, "h": horizon})

    def score(h, field):
        return (h.get("s") or {}).get(field)

    r = rules["highly_profitable"]
    any_week_badge("highly_profitable", lambda h: None if score(h, "med") is None or h.get("ex") is None else [
        ["med_score", _num(score(h, "med"), 1), score(h, "med") >= r["min_median_score"]],
        ["excess", _pct(h["ex"]), h["ex"] * 100 > r["min_excess"]]])
    r = rules["highly_consistent"]     # v1.1.0: positive and ahead of the benchmark in most entries
    any_week_badge("highly_consistent", lambda h: None if h.get("out") is None else [
        ["win", _pct(h["win"], 1), h["win"] * 100 >= r["min_win_rate"]],
        ["hc_out", _pct(h["out"], 1), h["out"] * 100 >= r["min_outperformance"]]])
    r = rules["low_profitability"]
    any_week_badge("low_profitability", lambda h: None if score(h, "med") is None or h.get("ex") is None else [
        ["med_score_low", _num(score(h, "med"), 1), score(h, "med") <= r["max_median_score"]],
        ["excess_neg", _pct(h["ex"]), h["ex"] * 100 < r["max_excess"]]])

    r = rules["elite"]
    if rec.get("x"):
        evals["elite"] = {"state": "na", "why": rec["x"]}
    elif not group["elite"]:
        evals["elite"] = {"state": "na", "why": f"Elite requires the Consolidated or Established ranking, "
                                                f"not {group['label']}."}
    elif prof.get("score") is None or prof.get("pct") is None:
        evals["elite"] = {"state": "na", "why": prof.get("why") or "No comparable Profitability Score."}
    else:
        ex = prof["h"]["5"].get("ex")
        checks = [["elite_pct", _num(prof["pct"], 1), prof["pct"] >= r["min_percentile"]],
                  ["excess_5y", _pct(ex), ex is not None and ex * 100 > r["min_excess_5y"]]]
        if settle("elite", checks, {"h": "5"}) == "pass":
            granted.insert(0, {"id": "elite", "h": "5"})

    # Walk-Forward badges, evaluated per zone in evidence tiers (1.2.0). Each badge counts its own episode set:
    # Low/High Risk every episode with its 5Y exit observed (n5), Fast Recovery the entries with 12 months complete
    # and their path observed (the smaller of n1 and fr.n, the two gates of 1.1.1), Efficient Timing the score set (ns).
    # Eligible (10+) keeps the 1.1.1 rules and results; provisional (5-9) applies exactly the same checks; under 5 the
    # evidence is insufficient: no badge and never a failure.
    zones = rec["strat"]["z"]
    sdq = rec["strat"].get("dq") or {}
    critical = bool((rec.get("dq") or {}).get("crit"))
    count_field = {"low_risk": "n5", "high_risk": "n5", "fast_recovery": "n1", "efficient_timing": "ns"}
    lost_field = {"low_risk": "5", "high_risk": "5", "fast_recovery": "1", "efficient_timing": "s"}

    def tier_of(bid: str, n: int) -> str:
        r = rules[bid]
        return "eligible" if n >= r["min_episodes"] else "provisional" if n >= r["provisional_min_episodes"] \
            else "insufficient"

    def blocked_by_data(z: dict, bid: str, n: int) -> bool:
        """The data, not the sample, kept the badge from an evaluation: episodes lost to unobserved weeks or paths
        would have reached the provisional minimum, the zone fails the data rule, or the asset has critical data."""
        lost = (z.get("lost") or {}).get(lost_field[bid], 0)
        if bid == "fast_recovery":
            lost += (z.get("fr") or {}).get("excl", 0)      # 12 months complete, path under the coverage minimum
        rule_fails = sdq.get("cov") is not None and not (z.get("dq") or {}).get("ok", True)
        return critical or rule_fails or n + lost >= rules[bid]["provisional_min_episodes"]

    def zone_eval(zone: str, bid: str, checks_fn) -> dict:
        z = zones[zone]
        if rec.get("x"):
            return {"state": "na", "why": rec["x"]}
        n = z[count_field[bid]]
        if bid == "fast_recovery":
            n = min(n, (z.get("fr") or {}).get("n", 0))
        tier = tier_of(bid, n)
        if tier == "insufficient":
            out = {"state": "na", "tier": tier, "n": n, "min": rules[bid]["provisional_min_episodes"]}
            if blocked_by_data(z, bid, n):
                out["data"] = True
            return out
        checks = checks_fn(z)
        if checks is None:
            return {"state": "na", "tier": tier, "n": n, "why": "Not enough observed paths.", "data": True}
        return {"state": "pass" if all(c[2] for c in checks) else "fail", "tier": tier, "n": n, "checks": checks}

    def risk_checks(kind: str):
        r = rules[kind]

        def fn(z):
            h = z["d"].get("5") or {}          # every entry with its 5Y exit observed (not only the score set)
            if h.get("mae") is None:
                return None
            mae, p90, worst = h["mae"] * 100, h["mae90"] * 100, h["maew"] * 100
            if kind == "low_risk":
                return [["lr_med", _num(mae), mae <= r["max_median_mae"]],
                        ["lr_p90", _num(p90), p90 <= r["max_p90_mae"]],
                        ["lr_worst", _num(worst), worst <= r["max_worst_mae"]]]
            hit = p90 >= r["min_p90_mae"] or worst >= r["min_worst_mae"]   # either condition is enough
            return [["hr_p90", _num(p90), hit], ["hr_worst", _num(worst), hit]]
        return fn

    def recovery_checks(z):
        r = rules["fast_recovery"]
        fr = z["fr"]
        if fr.get("n", 0) < r["provisional_min_episodes"]:      # the tier already counted fr.n
            return None
        med = fr.get("med")
        return [["fr_med", None if med is None else _num(med, 1), med is not None and med <= r["max_median_weeks"]],
                ["fr_hit", _pct(fr["hit52"], 1), fr["hit52"] * 100 >= r["min_hit_12m"]]]

    def timing_checks(z):
        r = rules["efficient_timing"]
        h3, h5 = z["h"].get("3") or {}, z["h"].get("5") or {}
        if h3.get("up") is None or h5.get("up") is None:
            return None
        return [["et_up3", _pct(h3["up"]), h3["up"] * 100 >= r["min_uplift_3y"]],
                ["et_up5", _pct(h5["up"]), h5["up"] * 100 >= r["min_uplift_5y"]],
                ["et_ex3", _pct(h3.get("ex")), h3.get("ex") is not None and h3["ex"] * 100 > r["min_excess"]],
                ["et_ex5", _pct(h5.get("ex")), h5.get("ex") is not None and h5["ex"] * 100 > r["min_excess"]]]

    def exit_eval(zone, bid):
        if bid == "prolonged_p95" and zone != "P95":
            return {"state": "na", "why": "Only defined for P95."}
        if rec.get("x"):
            return {"state": "na", "why": rec["x"]}
        x = zones[zone].get("exit")
        if x is None:
            return {"state": "na", "why": "Fixed-line follow-up unavailable."}
        n, r = x["n"], rules[bid]
        tier = tier_of(bid, n)
        ev = {"state": "na", "tier": tier, "n": n, "min": r["provisional_min_episodes"]}
        if critical or x["data"] or (sdq.get("cov") is not None and not sdq["ok"]):
            return {**ev, "data": True, "why": "Insufficient coverage or critical price data."}
        if tier == "insufficient":
            if n + x["lost"] >= ev["min"]:
                ev["data"] = True
            return ev
        if bid == "fast_exit":
            checks = [["exit_med", x["med"], x["med"] is not None and x["med"] <= r["max_median_weeks"]],
                      ["exit_quick", _pct(x["quick"] / n), 100 * x["quick"] >= r["min_exit_pct"] * n]]
        else:
            checks = [["deep_n", x["deep"], x["deep"] >= r["min_events"]],
                      ["deep_share", _pct(x["deep"] / n), 100 * x["deep"] >= r["min_share_pct"] * n]]
        return {**ev, "state": "pass" if all(c[2] for c in checks) else "fail", "checks": checks}

    per_zone = {zone: {
        "low_risk": zone_eval(zone, "low_risk", risk_checks("low_risk")),
        "high_risk": zone_eval(zone, "high_risk", risk_checks("high_risk")),
        "fast_recovery": zone_eval(zone, "fast_recovery", recovery_checks),
        # Efficient Timing pairs 3Y and 5Y on the same episodes: the score set (ns).
        "efficient_timing": zone_eval(zone, "efficient_timing", timing_checks),
        **{bid: exit_eval(zone, bid) for bid in EXIT_BADGES},
    } for zone in ZONES}

    def passing(bid: str, tiers: tuple) -> list:
        return [z for z in ZONES if per_zone[z][bid]["state"] == "pass" and per_zone[z][bid].get("tier") in tiers]
    high_eligible = passing("high_risk", ("eligible",))
    high_any = passing("high_risk", ("eligible", "provisional"))
    for bid in ENTRY_BADGES:
        eligible, provisional = passing(bid, ("eligible",)), passing(bid, ("provisional",))
        state = "pass" if eligible or provisional else \
            ("fail" if any(per_zone[z][bid]["state"] == "fail" for z in ZONES) else "na")
        evals[bid] = {"state": state, "zones": {z: per_zone[z][bid] for z in ZONES}}
        if bid == "low_risk":
            # Contradictory evidence: an eligible Low Risk yields only to an eligible High Risk (the 1.1.1 rule); a
            # provisional one yields to a High Risk of either tier. Each zone stays reported.
            conflict = []
            if eligible and high_eligible:
                eligible, conflict = [], high_eligible
            if provisional and high_any:
                provisional, conflict = [], high_any
            if conflict:
                evals[bid]["conflict"] = conflict
                if not eligible and not provisional:
                    evals[bid]["state"] = "fail"
        if eligible:
            granted.append({"id": bid, "zones": eligible})
        if provisional:
            granted.append({"id": bid, "zones": provisional, "prov": True})
    granted.sort(key=lambda b: BADGE_IDS.index(b["id"]))       # stable: the eligible badge before the provisional one

    floor = rules["extreme_loss_alert"]["min_worst_mae"]
    for zone in ZONES:
        z = zones[zone]
        worst = (z["d"].get("5") or {}).get("maew")       # 5Y risk set, as the risk badges
        if worst is not None and worst * 100 >= floor and z["n5"] < rules["high_risk"]["min_episodes"]:
            alerts.append({"zone": zone, "n": z["n5"], "worst": _pct(worst)})
    return granted, evals, alerts


# ---------------------------------------------------------------- build
def _critical(entry: dict) -> list:
    return sorted({n["code"] for n in entry.get("dq", []) if n.get("level") == "critical"})


def build(dd_data: dict, meta: Optional[dict] = None, *, cdi=None, cpi: Optional[dict] = None,
          config: Optional[dict] = None, generated: Optional[date] = None, cdi_error: Optional[str] = None) -> dict:
    """Page payload. ``meta`` maps a payload key to {"market": setor, "sector": industria}."""
    cfg = config or load_config()
    meta = meta or {}
    markets = cfg["universe"]["markets"]
    excluded = cfg["universe"]["excluded"]
    min_assets = cfg["normalization"]["min_assets"]
    horizons = cfg["horizons"]
    cpi = cpi if cpi is not None else {}

    cpi_arrays = {code: monthly_levels(series) for code, series in cpi.items() if series}
    bench = {}
    for market, spec in markets.items():
        entry = dd_data.get(spec["benchmark"])
        bench[market] = weekly(spec["benchmark"], entry) if entry and len(entry.get("p", [])) > 1 else None

    assets = {}
    for key, entry in dd_data.items():
        info = meta.get(key, {})
        market = info.get("market") or entry.get("grupo")
        if market not in markets:
            continue
        series = weekly(key, entry)
        if series.n < 2:
            continue
        spec = markets[market]
        years = series.years()
        status = history_status(years, cfg)
        group = cfg["ranking_groups"][status]
        rec = {"tk": key, "name": entry.get("name", key), "mk": market, "sec": info.get("sector"),
               "years": round(years, 1), "hs": status, "start": entry["start"], "end": series.last_week().isoformat(),
               "fonte": entry.get("fonte"), "adj": entry.get("adjustment"),
               "dq": {"crit": _critical(entry),
                      "warn": sorted({n["code"] for n in entry.get("dq", []) if n.get("level") == "warn"})},
               "x": excluded.get(key)}
        b = bench[market]
        market_cdi = cdi if spec.get("cdi") else None
        market_cpi = cpi_arrays.get(spec.get("cpi"))

        window_years = group["window_years"]
        live = {y: chart_window_cagr(entry, y) for y in {*cfg["overall_windows"], window_years} if y}
        prof = {"g": status, "h": {}, "full": {}, "hold": live.get(window_years),
                "recent": {str(y): live[y]["display"] if live[y] else None for y in cfg["overall_windows"]},
                "overall": {str(y): dict(live[y], rank=None, rank_n=None) if live[y] else None
                            for y in cfg["overall_windows"]}}
        if group["window_years"]:
            i0 = window_start(series, group["window_years"])
            prof["win"] = {"y": group["window_years"], "from": series.week(i0).isoformat(),
                           "to": series.last_week().isoformat()}
            rec["div"] = dividend_points(entry, series.week(i0))
            for h, weeks in horizons.items():
                if int(h) >= group["window_years"]:   # a horizon as long as the window has almost no entries
                    continue
                prof["h"][h] = any_week(series, i0, h, weeks, cfg, bench=b, cdi=market_cdi, cpi=market_cpi)
        for h, weeks in horizons.items():
            stats = any_week(series, 0, h, weeks, cfg, bench=b, cdi=market_cdi, cpi=market_cpi)
            prof["full"][h] = {k: stats.get(k) for k in ("exp", "n", "med", "p25", "win", "out", "ex", "mae",
                                                          "nonov", "from", "to", "cdi", "real")}
        rec["prof"] = prof
        rec["strat"] = strategy(series, cfg, bench=b)
        assets[key] = rec

    def scorable(rec: dict) -> bool:
        return not rec["x"] and not rec["dq"]["crit"]

    # ---- Profitability: percentile scores inside market x ranking group x horizon
    pop = {}
    weights = cfg["profitability"]["pillars"]
    for market in markets:
        pop[market] = {}
        for gid, group in cfg["ranking_groups"].items():
            members = [k for k, r in assets.items() if r["mk"] == market and r["prof"]["g"] == gid and scorable(r)]
            pop[market][gid] = {"members": len(members)}
            for h in group["score_horizons"]:
                eligible = [k for k in members if assets[k]["prof"]["h"].get(h, {}).get("ok")]
                pop[market][gid][h] = sorted(eligible)
                pick = lambda field: {k: assets[k]["prof"]["h"][h][field] for k in eligible}
                s_med = percentile_scores(pick("med"), True, min_assets)
                s_p25 = percentile_scores(pick("p25"), True, min_assets)
                s_out = percentile_scores(pick("out"), True, min_assets)
                s_mae = percentile_scores(pick("mae"), False, min_assets)
                for k in eligible:
                    hh = assets[k]["prof"]["h"][h]
                    hh["s"] = {"med": s_med[k], "p25": s_p25[k], "out": s_out[k], "mae": s_mae[k]}
                    hh["sc"] = weighted([(s_med[k], weights["median_cagr"]), (s_p25[k], weights["downside_p25"]),
                                         (s_out[k], weights["outperformance"]), (s_mae[k], weights["resilience_mae"])])
            finals = {}
            for k, r in assets.items():
                if r["mk"] != market or r["prof"]["g"] != gid:
                    continue
                prof = r["prof"]
                if r["x"]:
                    prof["why"], prof["code"] = "Not ranked: " + r["x"], "excluded"
                elif r["dq"]["crit"]:
                    prof["why"], prof["code"] = "Critical data quality: " + ", ".join(r["dq"]["crit"]), "data"
                elif not group["score_horizons"]:
                    prof["why"], prof["code"] = "Under 3 years of complete history: raw statistics only.", "short"
                else:
                    parts, why, code = [], None, None
                    for h, wt in group["score_horizons"].items():
                        hh = prof["h"].get(h, {})
                        if why:
                            pass
                        elif not hh.get("ok"):
                            why, code = f"{h}Y not eligible: {hh.get('why', 'no data')}", hh.get("code", "sample")
                        elif hh.get("sc") is None:
                            why = (f"Only {len(pop[market][gid][h])} comparable assets in the {group['label']} "
                                   f"{h}Y ranking (minimum {min_assets}).")
                            code = "group"
                        parts.append((hh.get("sc"), wt))
                    score = weighted(parts)
                    prof["score"] = score
                    if score is None:
                        prof["why"], prof["code"] = why, code
                    else:
                        prof["code"] = "scored"
                        finals[k] = score
            pct = percentile_scores(finals, True, min_assets) if finals else {}
            ranks = competition_ranks(finals)
            return_ranks = competition_ranks({k: assets[k]["prof"]["hold"]["annual"] for k in finals})
            for k, score in finals.items():
                assets[k]["prof"].update({"pct": pct.get(k), "rank": ranks[k], "rank_n": len(finals),
                                          "return_rank": return_ranks[k]})

        # Overall changes the return comparison, not the peer group used to score a stock or award badges.
        for y in map(str, cfg["overall_windows"]):
            comparable = {k: r["prof"]["overall"][y] for k, r in assets.items()
                          if r["mk"] == market and r["prof"]["code"] == "scored" and r["prof"]["overall"][y] is not None}
            for k, rank in competition_ranks({k: w["annual"] for k, w in comparable.items()}).items():
                comparable[k].update(rank=rank, rank_n=len(comparable))

    # ---- Cross-market position (Both Markets): the market-relative Profitability Scores of one history group, all
    #      markets together, ranked with the local rule (competition ranks on the unrounded scores). Presentation only:
    #      no score, local rank or normalization group changes, and returns in different currencies are never compared.
    for gid in cfg["ranking_groups"]:
        scored = {k: r["prof"]["score"] for k, r in assets.items()
                  if r["prof"]["g"] == gid and r["prof"].get("code") == "scored"}
        xranks = competition_ranks(scored)
        for k in scored:
            assets[k]["prof"].update({"xrank": xranks[k], "xrank_n": len(scored)})

    # ---- Strategy: percentile scores inside market x zone x horizon, among assets with 5+ episodes
    s_weights, z_weights, h_weights = cfg["strategy"]["pillars"], cfg["strategy"]["zones"], cfg["strategy"]["horizons"]
    strat_pop = {}
    for market in markets:
        strat_pop[market] = {}
        members = [k for k, r in assets.items() if r["mk"] == market and scorable(r)]
        for zone in ZONES:
            strat_pop[market][zone] = {}
            for h in h_weights:
                eligible = [k for k in members if assets[k]["strat"]["z"][zone]["st"] != "insufficient"
                            and assets[k]["strat"]["z"][zone]["dq"]["ok"]
                            and assets[k]["strat"]["z"][zone]["h"].get(h, {}).get("mae") is not None
                            and assets[k]["strat"]["z"][zone]["h"][h].get("up") is not None]
                strat_pop[market][zone][h] = sorted(eligible)
                pick = lambda field: {k: assets[k]["strat"]["z"][zone]["h"][h][field] for k in eligible}
                s_med = percentile_scores(pick("med"), True, min_assets)
                s_up = percentile_scores(pick("up"), True, min_assets)
                s_win = percentile_scores(pick("win"), True, min_assets)
                s_mae = percentile_scores(pick("mae"), False, min_assets)
                for k in eligible:
                    hh = assets[k]["strat"]["z"][zone]["h"][h]
                    hh["s"] = {"med": s_med[k], "up": s_up[k], "win": s_win[k], "mae": s_mae[k]}
                    hh["sc"] = weighted([(s_med[k], s_weights["median_cagr"]), (s_up[k], s_weights["uplift"]),
                                         (s_win[k], s_weights["win_rate"]), (s_mae[k], s_weights["risk_mae"])])
        combined, partial = {}, {z: {} for z in ZONES}
        for k, r in assets.items():
            if r["mk"] != market:
                continue
            st = r["strat"]
            for zone in ZONES:
                z = st["z"][zone]
                z["s"] = weighted([(z["h"].get(h, {}).get("sc"), wt) for h, wt in h_weights.items()])
                z["code"] = _zone_code(r, z, cfg)
            scores = {zone: st["z"][zone]["s"] for zone in ZONES}
            if not scorable(r):
                st["why"] = "Not ranked: " + r["x"] if r["x"] else "Critical data quality: " + ", ".join(
                    r["dq"]["crit"])
                st["kind"] = None
            elif all(v is not None for v in scores.values()):
                st["score"] = weighted([(scores[z], z_weights[z]) for z in ZONES])
                st["kind"] = "combined"
                st["status"] = "provisional" if any(st["z"][z]["st"] == "provisional" for z in ZONES) else "eligible"
                combined[k] = st["score"]
            elif any(v is not None for v in scores.values()):
                zone = next(z for z in ZONES if scores[z] is not None)
                st["score"], st["kind"], st["status"] = scores[zone], zone, st["z"][zone]["st"]
                partial[zone][k] = scores[zone]
                other = next(z for z in ZONES if z != zone)
                oz = st["z"][other]
                st["why"] = (f"Partial: {zone} only. {other} has {oz['ns']} episode"
                             f"{'' if oz['ns'] == 1 else 's'} with 3Y and 5Y exits observed" + (
                                 f" (minimum {cfg['strategy']['status']['provisional_min']})."
                                 if oz["st"] == "insufficient" else
                                 "; it fails the data rule." if not oz["dq"]["ok"] else
                                 f"; its comparable group has fewer than {min_assets} assets."))
            else:
                st["kind"], st["status"] = None, "insufficient"
                counts = ", ".join(f"{z} {st['z'][z]['ns']}" for z in ZONES)
                st["why"] = (f"Episodes with execution and 3Y and 5Y exits observed: {counts}. A zone needs "
                             f"{cfg['strategy']['status']['provisional_min']} or more, and a comparable group of "
                             f"{min_assets} assets.")
        for scores, kind in ((combined, "combined"), *((partial[z], z) for z in ZONES)):
            ranks = competition_ranks(scores)
            for k in scores:
                assets[k]["strat"].update({"rank": ranks[k], "rank_n": len(scores)})

    # ---- badges, then public rounding
    out_assets = {}
    for k, r in assets.items():
        r["prof"]["halves"] = benchmark_halves(dd_data[k], dd_data.get(markets[r["mk"]]["benchmark"]), r["prof"])
        granted, evals, alerts = badges(r, cfg)
        r["badges"], r["eval"], r["alerts"] = granted, evals, alerts
        out_assets[k] = _public_asset(r)

    return {
        "v": cfg["version"],
        "generated": (generated or date.today()).isoformat(),
        "cfg": cfg,
        "markets": {m: {"label": s["label"], "currency": s["currency"],
                        "bench": _bench_meta(s, bench[m]), "cdi": bool(s.get("cdi")),
                        "groups": {g: {"members": v["members"], **{h: len(v[h]) for h in v if h != "members"}}
                                   for g, v in pop[m].items()},
                        "strat": {z: {h: len(v) for h, v in strat_pop[m][z].items()} for z in ZONES}}
                    for m, s in markets.items()},
        "pop": {"prof": {m: {g: {h: v[h] for h in v if h != "members"} for g, v in pop[m].items()} for m in pop},
                "strat": strat_pop},
        "cdi": cdi.meta() if cdi is not None else {"ok": False, "error": cdi_error or "Not requested."},
        "cpi": {c: {"from": min(s), "to": max(s)} for c, s in cpi.items() if s and c in {m.get("cpi") for m in markets.values()}},
        "assets": out_assets,
    }


def _zone_code(rec: dict, z: dict, cfg: dict) -> str:
    """Why a zone has (or lacks) a score, in the order a reader needs it: exclusion, data, history, signals,
    maturity, sample size, peer group."""
    if rec["x"]:
        return "excluded"
    if rec["dq"]["crit"]:
        return "data"
    if rec["strat"]["wf_start"] is None:
        return "short"
    if not z["dq"]["ok"]:
        return "data"
    if not z["tot"]:
        return "none"
    if not z["ns"]:
        return "maturing" if z["mat"]["5"]["n"] else "data"
    if z["ns"] < cfg["strategy"]["status"]["provisional_min"]:
        return "sample"
    return "group" if z["s"] is None else "scored"


def _bench_meta(spec: dict, series: Optional[Weekly]) -> dict:
    if series is None:
        return {"key": spec["benchmark"], "label": spec["benchmark_label"], "ok": False}
    return {"key": spec["benchmark"], "label": spec["benchmark_label"], "ok": True,
            "from": series.start.isoformat(), "to": series.last_week().isoformat()}


def _round_scores(d: Optional[dict]) -> Optional[dict]:
    return None if d is None else {k: _num(v, 1) for k, v in d.items()}


def _public_asset(r: dict) -> dict:
    out = {k: r[k] for k in ("tk", "name", "mk", "sec", "years", "hs", "start", "end", "fonte", "adj", "dq", "x")}
    if "div" in r:
        out["div"] = r["div"]
    prof = r["prof"]
    p = {"g": prof["g"], "win": prof.get("win"), "score": _num(prof.get("score"), 1), "why": prof.get("why"),
         "return_rank": prof.get("return_rank"), "recent": prof["recent"], "hold": prof["hold"], "overall": prof["overall"],
         "halves": prof["halves"],
         "code": prof.get("code"), "pct": _num(prof.get("pct"), 1), "rank": prof.get("rank"),
         "rank_n": prof.get("rank_n"), "xrank": prof.get("xrank"), "xrank_n": prof.get("xrank_n"), "h": {}, "full": {}}
    for h, hh in prof["h"].items():
        q = _public(hh)
        q["s"] = _round_scores(hh.get("s"))
        q["sc"] = _num(hh.get("sc"), 1)
        p["h"][h] = q
    for h, hh in prof["full"].items():
        p["full"][h] = _public(hh)
    out["prof"] = p
    st = r["strat"]
    ref = {k: (_public(v) if isinstance(v, dict) and k != "d" else v) for k, v in st["ref"].items()}
    ref["d"] = {h: _public(v) for h, v in st["ref"]["d"].items()}
    s = {"wf_start": st["wf_start"], "score": _num(st.get("score"), 1), "kind": st.get("kind"),
         "status": st.get("status"), "why": st.get("why"), "rank": st.get("rank"), "rank_n": st.get("rank_n"),
         "dq": {"cov": _pct(st["dq"]["cov"], 1), "ok": bool(st["dq"]["ok"])}, "ref": ref, "z": {}}
    for zone, z in st["z"].items():
        zz = {k: z[k] for k in ("tot", "fill", "pend", "gap", "ns", "n5", "n1", "st", "types", "signals", "drop",
                                "code", "why")}
        # maturing signals per horizon as [count, first completion week, unobserved exits]; omitted when none
        zz["mat"] = {h: [m["n"], m["next"], m["miss"]] for h, m in z["mat"].items() if m["n"] or m["miss"]}
        zz.update({k: z[k] for k in ("from", "to", "only_signal") if k in z})
        zz["exit"] = {k: v for k, v in z["exit"].items() if not k.startswith("_")}
        zz["per_decade"] = z["per_decade"]
        zz["dq"] = {"path": {h: _pct(v, 1) for h, v in z["dq"]["path"].items()}, "ok": bool(z["dq"]["ok"])}
        zz["d"] = {}
        for h, d in z["d"].items():
            q = _public({k: d.get(k) for k in _DESCRIPTIVE if k in d})
            q["pth"] = _pct(d.get("pth"), 1)
            zz["d"][h] = q
        zz["s"] = _num(z.get("s"), 1)
        zz["h"] = {}
        for h, hh in z["h"].items():
            q = _public(hh)
            q["s"] = _round_scores(hh.get("s"))
            q["sc"] = _num(hh.get("sc"), 1)
            zz["h"][h] = q
        fr = z["fr"]
        zz["fr"] = {"n": fr.get("n", 0), "excl": fr.get("excl", 0), "reached": fr.get("reached"),
                    "med": _num(fr.get("med"), 1),
                    **{k: _pct(fr.get(k)) for k in ("hit13", "hit26", "hit52", "mae_before")}}
        s["z"][zone] = zz
    out["strat"] = s
    out["badges"] = r["badges"]
    out["eval"] = r["eval"]
    out["alerts"] = r["alerts"]
    return out
