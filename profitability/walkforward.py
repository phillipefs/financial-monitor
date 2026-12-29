"""Python mirrors of the Drawdown Map's live chart CAGR and Walk-Forward engine.

``chart_window_cagr`` mirrors the live window regardless of lines or execution. For entries,
only the Historical view (expanding lines) with Close Below execution is mirrored: ``wf_lines`` = ``wfLines``,
``detect`` = ``detect``, ``real_fill`` = ``realFill`` and ``study_entries`` = the entries of
``study("WF", 0, "open")``. Every floating-point step follows the JavaScript in the same order, so the entries are
identical. ``test_profitability.ParityTest`` and ``python -m profitability.audit`` run the browser code in node and
compare. Change both together: a change to the episode rules in DRAWDOWN_SCRIPT must be ported here.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from .series import Weekly, minus_years


def np_quantile(s: list, q: float) -> float:
    """JS ``npQ``: numpy's linear quantile with numpy's two-sided lerp, on an ascending list."""
    v = (len(s) - 1) * q
    lo = math.floor(v)
    hi = min(lo + 1, len(s) - 1)
    t = v - lo
    a = s[lo]
    d = s[hi] - a
    return s[hi] - d * (1 - t) if t >= 0.5 else a + d * t


def js_round1(v: float) -> float:
    """JS ``Math.round(v * 10) / 10`` (halves go up, towards +infinity)."""
    x = v * 10
    f = math.floor(x)
    return (f + 1 if x - f >= 0.5 else f) / 10


def chart_window_cagr(entry: dict, years: int) -> Optional[dict]:
    """Mirror windowStart/makeView on the displayed Monday grid, not the complete-week Results series."""
    if years <= 0:
        raise ValueError("A fixed CAGR window needs a positive number of years")
    prices = entry["p"]
    if len(prices) < 2:
        return None
    start = date.fromisoformat(entry["start"])
    j = len(prices) - 1
    end = start + timedelta(weeks=j)
    cut = minus_years(end, years)
    if start > cut + timedelta(days=14):
        return None
    i = max(0, (cut - start).days // 7)
    obs = entry.get("obs")
    while i > 0 and obs and obs[i] == "0":
        i -= 1
    span = (j - i) * 7 / 365.25
    annual = (math.pow(prices[j] / prices[i], 1 / span) - 1) * 100
    return {"from": (start + timedelta(weeks=i)).isoformat(), "to": end.isoformat(),
            "annual": annual, "display": js_round1(annual),
            "carried": bool(obs and (obs[i] == "0" or obs[j] == "0"))}


def py_round1(v: float) -> float:
    """JS ``pyRound1`` = Python's round(v, 1)."""
    return round(v, 1)


def drawdowns(p) -> list:
    """JS ``ddOf``: (close / running high - 1) * 100."""
    out, high = [], -math.inf
    for v in p:
        v = float(v)
        if v > high:
            high = v
        out.append((v / high - 1) * 100)
    return out


@dataclass
class Lines:
    el: list
    l75: list
    l90: list
    l95: list
    p50: list
    first: int
    dd: list


def wf_lines(series: Weekly) -> Lines:
    """JS ``wfLines``: each week's lines from every earlier observed weekly drawdown, after 5 years of history."""
    n = series.n
    dd = drawdowns(series.p)
    obs = series.obs
    el = [False] * n
    l75 = [None] * n
    l90 = [None] * n
    l95 = [None] * n
    p50 = [None] * n
    srt: list = []
    for i in range(n):
        if i >= 1 and obs[i - 1]:
            bisect.insort_left(srt, dd[i - 1])
        if obs[i] and i >= 1 and srt and series.start <= minus_years(series.start + timedelta(days=7 * i), 5):
            el[i] = True
            l75[i] = py_round1(np_quantile(srt, .25))
            l90[i] = py_round1(np_quantile(srt, .10))
            l95[i] = py_round1(np_quantile(srt, .05))
            p50[i] = js_round1(np_quantile(srt, .5))
    first = el.index(True) if True in el else -1
    return Lines(el, l75, l90, l95, p50, first, dd)


@dataclass
class Entry:
    i: int                 # signal week (its close is at or below the line)
    z: str                 # "P75", "P90" or "P95"
    line: float
    j: Optional[int] = None        # execution week (i + 1)
    px: Optional[float] = None     # execution price
    type: Optional[str] = None     # O, W, C, I or P (see FILL_LABELS in the browser)
    status: str = "pending"        # filled, gap (execution week not observed) or pending
    extra: dict = field(default_factory=dict)


def detect(p, dd: list, lines: Lines) -> list:
    """JS ``detect``: the dashboard's episode machine with each week's own lines.

    A P90/P95 episode starts when the drawdown reaches P90 and ends when it climbs back above P75; its entries are
    the first week at or below P90 and the first at or below P95. P75 runs its own episodes until the median."""
    out = []
    ep = None
    in75 = False
    for i in range(len(p)):
        if not lines.el[i]:
            continue
        l75, l90, l95, p50 = lines.l75[i], lines.l90[i], lines.l95[i], lines.p50[i]
        d = dd[i]
        if not in75 and d <= l75:
            in75 = True
            out.append(Entry(i, "P75", l75))
        elif in75 and d > p50:
            in75 = False
        if ep is None:
            if d <= l90:
                ep = {"P90": False, "P95": False}
            else:
                continue
        if d <= l90 and not ep["P90"]:
            ep["P90"] = True
            out.append(Entry(i, "P90", l90))
        if d <= l95 and not ep["P95"]:
            ep["P95"] = True
            out.append(Entry(i, "P95", l95))
        if d > l75:
            ep = None
    return out


def real_fill(i: int, series: Weekly) -> dict:
    """JS ``realFill``: the next week's observed open, or that week's close when the open is unavailable."""
    j = i + 1
    if j >= series.n:
        return {"j": None, "px": None, "type": None, "status": "pending"}
    if not series.obs[j]:
        return {"j": j, "px": None, "type": None, "status": "gap"}
    opening = series.o[j]
    px = float(opening) if opening is not None else float(series.p[j])
    kind = series.ot[j] if j < len(series.ot) and series.ot[j] else ("C" if opening is None else "O")
    return {"j": j, "px": px, "type": kind, "status": "filled"}


def first_signal_week(series: Weekly, lines: Lines) -> int:
    """JS ``s0`` of the Historical Walk-Forward study: the first eligible (observed, with lines) week."""
    s0 = series.n if lines.first < 0 else lines.first
    while s0 < series.n and not (series.obs[s0] and lines.el[s0]):
        s0 += 1
    return s0


def study_entries(series: Weekly, lines: Optional[Lines] = None) -> tuple[list, Lines, int]:
    """Entries of ``study("WF", 0, "open")`` on the complete weeks, each executed with Close Below."""
    lines = lines or wf_lines(series)
    s0 = first_signal_week(series, lines)
    entries = [e for e in detect(series.p, lines.dd, lines) if e.i >= s0]
    for e in entries:
        fill = real_fill(e.i, series)
        e.j, e.px, e.type, e.status = fill["j"], fill["px"], fill["type"], fill["status"]
    return entries, lines, s0
