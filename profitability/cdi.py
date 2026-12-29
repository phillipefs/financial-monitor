"""CDI (Brazilian interbank deposit rate) from the Central Bank of Brazil, series SGS 12.

Information only: the Profitability details compare Brazilian assets with the CDI accrued over each entry's
interval. SGS 12 publishes the daily rate in percent per business day. The API serves daily series in windows of
at most ten years, so the history is read in chunks. Any failure leaves the CDI out of the page, disclosed; no score
depends on it.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Optional

import numpy as np

SGS_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.12/dados"
SOURCE = "Central Bank of Brazil, SGS series 12 (CDI, % per business day)"
USER_AGENT = {"User-Agent": "financial-monitor"}   # generic client name
CHUNK_YEARS = 9
DEADLINE_SECONDS = 90     # the daily dashboard never waits longer than this for an information-only series


class CDISeries:
    """Daily CDI as a cumulative index.

    Holding from the session of day ``a`` to the session of day ``b`` earns the overnight rates of the business days
    d with a <= d < b (each day's rate applies from that day to the next business day)."""

    def __init__(self, days, rates_pct):
        pairs = sorted(zip(days, rates_pct))
        if not pairs:
            raise ValueError("CDI series is empty")
        self.days = [d for d, _ in pairs]
        self.ordinals = np.array([d.toordinal() for d in self.days], dtype=np.int64)
        self.cum = np.cumsum(np.log1p(np.array([r for _, r in pairs], dtype=float) / 100.0))
        self.first, self.last = self.days[0], self.days[-1]

    def factor(self, start_ordinal, end_ordinal) -> np.ndarray:
        """Accrual factors between ordinal days (NaN where the series does not cover the interval)."""
        a = np.asarray(start_ordinal, dtype=np.int64)
        b = np.asarray(end_ordinal, dtype=np.int64)
        ia = np.searchsorted(self.ordinals, a, side="left") - 1     # last business day before a
        ib = np.searchsorted(self.ordinals, b, side="left") - 1     # last business day before b
        before = np.where(ia >= 0, self.cum[np.clip(ia, 0, None)], 0.0)
        through = np.where(ib >= 0, self.cum[np.clip(ib, 0, None)], 0.0)
        covered = (a >= self.ordinals[0]) & (b - 1 <= self.ordinals[-1] + 4) & (b >= a)
        return np.where(covered, np.exp(through - before), np.nan)

    def meta(self) -> dict:
        return {"ok": True, "source": SOURCE, "start": self.first.isoformat(), "end": self.last.isoformat()}


def _get(session, url: str, params: dict, deadline: float, tries: int = 3):
    last = None
    for attempt in range(tries):
        left = deadline - time.monotonic()
        if left <= 1:
            raise RuntimeError(f"CDI request abandoned after the time budget: {last}")
        try:
            response = session.get(url, params=params, headers=USER_AGENT, timeout=min(30.0, left))
            response.raise_for_status()
            return response.json()
        except Exception as exc:                  # retried, then raised
            last = exc
            time.sleep(min(3 * (attempt + 1), max(0.0, deadline - time.monotonic())))
    raise RuntimeError(f"CDI request failed: {last}")


def fetch_cdi(start: date = date(1995, 1, 1), end: Optional[date] = None,
              budget: float = DEADLINE_SECONDS) -> CDISeries:
    """Read SGS 12 from ``start`` to ``end`` (today) in chunks of up to nine years, within ``budget`` seconds."""
    import requests

    deadline = time.monotonic() + budget
    end = end or date.today()
    days, rates = [], []
    with requests.Session() as session:
        lo = start
        while lo <= end:
            hi = min(date(lo.year + CHUNK_YEARS, lo.month, 1) - timedelta(days=1), end)
            rows = _get(session, SGS_URL, {"formato": "json", "dataInicial": lo.strftime("%d/%m/%Y"),
                                           "dataFinal": hi.strftime("%d/%m/%Y")}, deadline)
            for row in rows:
                days.append(datetime.strptime(row["data"], "%d/%m/%Y").date())
                rates.append(float(row["valor"]))
            lo = hi + timedelta(days=1)
    unique = dict(zip(days, rates))
    return CDISeries(list(unique), list(unique.values()))
