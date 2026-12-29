"""Statistics shared by the Profitability Score and the Strategy Score."""
from __future__ import annotations

import math
from typing import Iterable, Mapping, Optional

import numpy as np
import pandas as pd

YEAR_DAYS = 365.25


def cagr(factor, days):
    """Annualized return of a wealth factor over ``days`` calendar days: factor ** (365.25 / days) - 1."""
    factor = np.asarray(factor, dtype=float)
    days = np.asarray(days, dtype=float)
    return np.power(factor, YEAR_DAYS / days) - 1.0


def median(values) -> Optional[float]:
    values = np.asarray(values, dtype=float)
    return float(np.median(values)) if values.size else None


def quantile(values, q: float) -> Optional[float]:
    """numpy's default (linear interpolation) quantile."""
    values = np.asarray(values, dtype=float)
    return float(np.quantile(values, q)) if values.size else None


def share(mask) -> Optional[float]:
    mask = np.asarray(mask, dtype=bool)
    return float(mask.mean()) if mask.size else None


def rolling_min(values: np.ndarray, valid: np.ndarray, length: int):
    """Minimum of the valid values and the count of valid values in every window of ``length`` weeks.

    Index s covers weeks s .. s + length - 1. Invalid weeks (not observed) never enter the minimum."""
    if length < 1 or len(values) < length:
        return np.empty(0), np.empty(0, dtype=np.int64)
    masked = np.where(valid, values, np.inf)
    view = np.lib.stride_tricks.sliding_window_view(masked, length)
    counts = np.lib.stride_tricks.sliding_window_view(valid.astype(np.int64), length).sum(axis=1)
    return view.min(axis=1), counts


def adverse_excursion(lowest, entry_price):
    """MAE = max(0, 1 - lowest price / entry price), as a fraction."""
    return np.maximum(0.0, 1.0 - np.asarray(lowest, dtype=float) / np.asarray(entry_price, dtype=float))


def non_overlapping(signals, weeks: int) -> int:
    """Largest number of holding periods of ``weeks`` weeks that do not overlap, taken greedily from the first entry.

    Weekly entries overlap heavily, so this count, far below the number of entries, is the number of distinct holding
    periods. Non-overlapping periods still share market regimes and crises: they are not independent observations."""
    count, free_from = 0, None
    for s in sorted(int(x) for x in signals):
        if free_from is None or s >= free_from:
            count += 1
            free_from = s + weeks
    return count


def percentile_scores(values: Mapping[str, float], higher_is_better: bool = True,
                      min_assets: int = 10) -> dict[str, Optional[float]]:
    """Percentile position 100 * (rank - 1) / (N - 1), ties at their average rank.

    Lower-is-better metrics use 100 minus the ascending score. Fewer than ``min_assets`` values: no scores."""
    keys = [k for k, v in values.items() if v is not None and math.isfinite(v)]
    if len(keys) < max(2, min_assets):
        return {k: None for k in values}
    ranks = pd.Series([values[k] for k in keys], index=keys, dtype=float).rank(method="average")
    out: dict[str, Optional[float]] = {k: None for k in values}
    n = len(keys)
    for key, rank in ranks.items():
        score = 100.0 * (rank - 1.0) / (n - 1.0)
        out[key] = score if higher_is_better else 100.0 - score
    return out


def weighted(parts: Iterable[tuple[Optional[float], float]]) -> Optional[float]:
    """Weighted sum; None as soon as a part is missing (a missing pillar is never scored as zero)."""
    total = 0.0
    for value, weight in parts:
        if value is None:
            return None
        total += value * weight
    return total


def competition_ranks(values: Mapping[str, Optional[float]]) -> dict[str, int]:
    """1 = highest value; ties share the best rank (1, 2, 2, 4)."""
    scored = sorted(((v, k) for k, v in values.items() if v is not None), key=lambda x: -x[0])
    out, prev, rank = {}, None, 0
    for pos, (value, key) in enumerate(scored, start=1):
        if value != prev:
            rank, prev = pos, value
        out[key] = rank
    return out
