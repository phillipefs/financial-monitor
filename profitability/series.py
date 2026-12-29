"""A drawdown payload entry (DD_DATA) as a weekly series of complete weeks.

The dashboard keeps a regular grid of Monday-labelled weeks: week ``i`` is ``start + 7 days * i``. ``p`` holds the
adjusted weekly closes, ``obs`` marks observed weeks ("1") against weeks that only carry the previous close ("0"),
``o`` the execution open of each week (null when unavailable) and ``ot`` its type. ``od`` and ``sd`` give, per
week, the weekday of its first open and last close (0 = Monday, "-" = unknown). Only the first ``nc`` weeks are
complete; the week in progress never enters a score or a Results holding. The chart CAGR uses the full grid.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

import numpy as np

DEFAULT_CLOSE_DAY = 4   # Friday, as the browser's tradedAt assumes when the session day is unknown
DEFAULT_OPEN_DAY = 0    # Monday


def minus_years(day: date, years: int) -> date:
    """pandas DateOffset(years=-n): the same day, clipped to the month's last day."""
    year = day.year - years
    month_days = (date(year + (day.month == 12), day.month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, day.month, min(day.day, month_days))


def _offsets(text: Optional[str], n: int, default: int) -> np.ndarray:
    out = np.full(n, default, dtype=np.int64)
    if text:
        for i, char in enumerate(text[:n]):
            if char.isdigit():
                out[i] = int(char)
    return out


@dataclass(frozen=True)
class Weekly:
    key: str
    start: date
    p: np.ndarray          # adjusted closes, complete weeks
    obs: np.ndarray        # bool
    o: list                # execution opens (None when unavailable)
    ot: str
    close_day: np.ndarray  # days from ``start`` to each week's last session
    open_day: np.ndarray   # days from ``start`` to each week's first session

    @property
    def n(self) -> int:
        return len(self.p)

    def week(self, i: int) -> date:
        return self.start + timedelta(days=7 * int(i))

    def last_week(self) -> date:
        return self.week(self.n - 1)

    def years(self) -> float:
        """Complete-history years, as the drawdown payload measures them."""
        return max(self.n - 1, 0) * 7 / 365.25

    def shift_to(self, other: "Weekly") -> Optional[int]:
        """Index offset that maps this series' week i onto ``other``'s week i + shift (None off-grid)."""
        days = (self.start - other.start).days
        return None if days % 7 else days // 7


def weekly(key: str, entry: dict, *, complete_only: bool = True) -> Weekly:
    """The complete weeks of one payload entry. Never modifies ``entry``."""
    total = len(entry["p"])
    n = max(0, min(total, int(entry.get("nc", total)))) if complete_only else total
    start = date.fromisoformat(entry["start"])
    obs_text = entry.get("obs") or "1" * total
    o = list(entry.get("o") or [None] * total)[:n]
    weeks = np.arange(n, dtype=np.int64) * 7
    return Weekly(
        key=key,
        start=start,
        p=np.asarray(entry["p"][:n], dtype=float),
        obs=np.fromiter((c == "1" for c in obs_text[:n]), dtype=bool, count=n),
        o=o + [None] * (n - len(o)),
        ot=(entry.get("ot") or "")[:n],
        close_day=weeks + _offsets(entry.get("sd"), n, DEFAULT_CLOSE_DAY),
        open_day=weeks + _offsets(entry.get("od"), n, DEFAULT_OPEN_DAY),
    )


def window_start(series: Weekly, years: int) -> int:
    """First week on or after the last complete week minus ``years`` years."""
    cut = minus_years(series.last_week(), years)
    first = (cut - series.start).days
    return max(0, -(-first // 7))


def dividend_points(entry: dict, since: date) -> Optional[int]:
    """Changes of the traded/adjusted ratio (ex-dates and splits) on or after ``since``; None without ``tf``."""
    points = entry.get("tf")
    if not points:
        return None
    start = date.fromisoformat(entry["start"])
    offset = (since - start).days
    return sum(1 for day, _ in points[1:] if day >= offset)


def truncate(entry: dict, last_week: date) -> Optional[dict]:
    """A copy of ``entry`` that ends at ``last_week`` (all weeks complete), as if generated then."""
    start = date.fromisoformat(entry["start"])
    k = (last_week - start).days // 7 + 1
    k = min(k, int(entry.get("nc", len(entry["p"]))))
    if k < 2:
        return None
    out = dict(entry)
    for field in ("p", "o"):
        out[field] = list(entry[field][:k])
    for field in ("obs", "ot", "od", "sd"):
        if entry.get(field):
            out[field] = entry[field][:k]
    out["nc"] = k
    return out
