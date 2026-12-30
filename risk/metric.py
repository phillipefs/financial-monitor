# This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
# If a copy of the MPL was not distributed with this file, You can obtain one at https://mozilla.org/MPL/2.0/.
# Formula: "Risk" Pine Script indicator, (c) Skywalking2874 (MPL 2.0). Python port of its
# MQL5 adaptation (RiskEngine.mqh: RiskStep, RiskPrice, RiskZone).
"""Risk score of a daily close series: where today's time-weighted distance from the
374-bar simple moving average sits between the extremes reached so far.

    a = (ln(close) - ln(SMA)) * i ** 0.395      i: bar index from the first close of the series
    hi = max(0, a so far), lo = min(2.5, a so far)
    score = (a - lo) / (hi - lo)                in [0, 1]
    price at level r = SMA * exp((r * (hi - lo) + lo) / i ** 0.395)

The extremes only use past bars, so the score has no look-ahead, but it depends on where
the series starts (the bar index and the extremes) and on how prices are adjusted."""
from __future__ import annotations

import math
from typing import Optional

import numpy as np
import pandas as pd

RISK_MA = 374
RISK_EXPONENT = 0.395
# RiskZone bands of 0.1, lowest first.
RISK_BANDS = ("Extremely low", "Very low", "Low", "Low/Moderate", "Moderate", "Neutral", "Moderate/High", "High",
              "Very high", "Extreme")
# Matrix filter groups, the MT5 dashboard's default alert levels.
RISK_LOW, RISK_HIGH = 0.20, 0.80


def risk_path(values, ma: int = RISK_MA) -> tuple[np.ndarray, dict]:
    """Score of every bar (NaN where RiskStep leaves the state not ready) and the last bar's state.

    ``values`` are consecutive closes, one per bar. As in RiskStep, a bar needs a positive close,
    ``ma`` positive closes in its window and a bar index above zero; ``hi`` starts at 0, ``lo`` at 2.5,
    and both include the current bar."""
    v = np.asarray(values, dtype=float)
    n = len(v)
    valid = np.isfinite(v) & (v > 0)
    csum = np.concatenate(([0.0], np.cumsum(np.where(valid, v, 0.0))))
    ccount = np.concatenate(([0], np.cumsum(valid)))
    idx = np.arange(n)
    start = np.maximum(idx + 1 - ma, 0)
    count = ccount[idx + 1] - ccount[start]
    sma = (csum[idx + 1] - csum[start]) / ma
    ok = (idx >= ma - 1) & (count == ma) & valid & (sma > 0) & (idx > 0)
    factor = np.where(ok, idx.astype(float) ** RISK_EXPONENT, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        a = np.where(ok, (np.log(np.where(valid, v, 1.0)) - np.log(np.where(sma > 0, sma, 1.0))) * factor, np.nan)
    ok &= np.isfinite(a)
    hi = np.maximum(0.0, np.maximum.accumulate(np.where(ok, a, -np.inf)))
    lo = np.minimum(2.5, np.minimum.accumulate(np.where(ok, a, np.inf)))
    ready = ok & (hi > lo)
    with np.errstate(divide="ignore", invalid="ignore"):
        score = np.where(ready, (a - lo) / (hi - lo), np.nan)
    last = n - 1
    state = {"ready": bool(n and ready[last])}
    if state["ready"]:
        state.update(score=float(score[last]), sma=float(sma[last]), factor=float(factor[last]),
                     hi=float(hi[last]), lo=float(lo[last]))
    return score, state


def risk_level_price(state: dict, level: float) -> Optional[float]:
    """RiskPrice: the close that would read ``level`` with today's SMA and extremes."""
    if not state.get("ready") or state["factor"] <= 0:
        return None
    price = state["sma"] * math.exp((level * (state["hi"] - state["lo"]) + state["lo"]) / state["factor"])
    return price if math.isfinite(price) and price > 0 else None


def risk_zone(score: float) -> int:
    """RiskZone: band 0 (below 0.1) to 9 (0.9 and above)."""
    return sum(score >= edge / 10 for edge in range(1, 10))


def risk_band(score: float) -> str:
    """Matrix filter group of a score, on the two-decimal value the cell shows."""
    shown = float(f"{score:.2f}")
    return "low" if shown <= RISK_LOW else "high" if shown >= RISK_HIGH else "mid"


def risk_metric(close: pd.Series, ma: int = RISK_MA) -> Optional[dict]:
    """Today's risk of a daily close series, or None when the last bar has no score.

    A missing close is no bar (MT5 has no candle on that day); a non-positive one is an invalid
    bar, as in RiskStep. Returns the score, its band, the prices of levels 0.0 to 1.0, the number
    of bars, the first bar's date and the last close (the price of the score's own level)."""
    series = close.dropna()
    series = series[~series.index.duplicated(keep="last")].sort_index()
    if len(series) < ma:
        return None
    _, state = risk_path(series.to_numpy(dtype=float), ma)
    if not state["ready"]:
        return None
    levels = [risk_level_price(state, j / 10) for j in range(11)]
    if any(level is None for level in levels):
        return None
    score = state["score"]
    return {
        "s": round(score, 6),
        "z": risk_zone(score),
        "lv": [float(f"{level:.6g}") for level in levels],
        "p": float(f"{series.iloc[-1]:.6g}"),
        "n": len(series),
        "from": pd.Timestamp(series.index[0]).date().isoformat(),
        "ma": ma,
    }
