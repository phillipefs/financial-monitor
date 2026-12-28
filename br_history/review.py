"""Review every Brazilian asset before it enters the reviewed-history registry.

For each asset the review joins its ticker lineage, decides each share event (split, reverse
split, bonus) from B3 and Yahoo against the nominal price and the exchange's ex-date marks,
applies B3's cash ledger, proposes the anchor after the last quarter without trades and compares the risk
metrics with the published payload. It writes a candidate registry and a report; promotion to
``br_history/approved.json`` and ``drawdown_anchors.json`` is a separate, approved step.

    python -m br_history.review DB MANIFEST BASELINE_HTML YAHOO_RAW_DIR OUTPUT --as-of 2026-12-27
"""

import argparse
import json
import math
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from br_history.archive import VERSION, digest, read_only
from br_history.audit import payload, verify_results
from br_history.events import isin_type
from br_history.history import (
    COLUMNS, OHLC, HistoricalPrices, adjust_for_events, join_yahoo, next_session, yahoo_daily,
)
from finance_stocks import assets
from generate_dashboard import _build_dd_entry, _dd_daily_weeks, _weekly_bars_from_daily

LINEAGE_FILE = Path(__file__).with_name("lineage.json")
# Events the sources get wrong, reviewed by hand with evidence: they replace what the review infers.
REVIEWED_FILE = Path(__file__).with_name("reviewed_events.json")
APPROVED_FILE = Path(__file__).with_name("approved.json")
PUBLICATION_EVIDENCE = (
    "Daily quotes: BovDB V2, Souza et al. (2024), DOI 10.7910/DVN/TMB4IG, CC BY-NC 4.0, to 2020-12-30; "
    "B3 COTAHIST from 2021, downloaded by the owner. Corporate actions: B3 listed-company data. The owner "
    "confirmed personal and noncommercial use and accepted that B3 terms restrict redistribution."
)
FLOOR = "1995-01-02"
# A history starts after its last run of this many weeks without a trade (owner's rule, 2026-12-27).
MAX_GAP_WEEKS = 13
# Below this share of traded weeks in some later 52-week window, the review warns.
THIN_WINDOW = 52
THIN_SHARE = 0.5
MIN_WEEKS = 40
# Share events at least this large must show in the nominal price.
LARGE_SHARE_EVENT = math.log(1.25)
# A one-session nominal move beyond this, with no share event, needs an explanation.
JUMP = math.log(1.5)
# Beyond this, a move no event explains blocks the asset (missing event or stray print).
BIG_MOVE = math.log(3)
# Close-to-close moves are compared only across short trading gaps.
JUMP_MAX_GAP_DAYS = 15
# A persistent level shift against Yahoo's split-adjusted close.
LEVEL_SHIFT = 0.05
LEVEL_WINDOW = 5
MARKER_DAYS = 3
# A share event may surface only at the next trade of an illiquid share.
LONG_REACH_DAYS = 60
# A bonus the exchange marks and Yahoo lists can be smaller than JUMP.
SMALL_EVENT = math.log(1.05)
# How close the nominal move must come to a simple ratio to infer a share event.
NICE_TOLERANCE = 0.04
# A ratio B3 or Yahoo lists stands unless the week around the ex-date contradicts it by more than
# this; the inferred ratio only fills in. Fitting the opening gap let a market move on the day
# replace a listed bonus (ITSA4 2009 and 2018: 10% read as 5%; VULC3 2016: 4:1 read as 5:1).
SOURCE_REACH = math.log(1.5)
SOURCE_AGREE = 0.01
SETTLED_SESSIONS = 5
# B3 may record a distribution days or weeks from the exchange's ex-date mark (GEPA4, ISAE3).
RECORD_DATE_REACH = 45
# Share of exchange cash marks the ledger may miss before the asset needs review.
MAX_UNMATCHED = 0.10
# Isolated B3 reference closes that differ are listed; more than this blocks.
MAX_REFERENCE_MISMATCHES = 3
# An unadjusted spin-off whose ex-date move exceeds this distorts the drawdown.
COMPLEX_MOVE = 0.10
# Installments that move the ex-date adjustment by more than this are checked against the opening gap.
INSTALLMENT_CHECK = 0.02
# The ledger may start later than the liquid history by this much before the asset stays on Yahoo.
LEDGER_DELAY_DAYS = 730


def yahoo_frames(folder, symbol):
    path = folder / f"{symbol}.csv.gz"
    if not path.is_file():
        return None, None, {}
    raw = pd.read_csv(path, index_col=0, parse_dates=True)
    raw.index = pd.DatetimeIndex(raw.index).tz_localize(None).normalize()
    raw = raw.loc[~raw.index.duplicated()].sort_index()
    factor = raw["Adj Close"] / raw["Close"]
    adjusted = raw[COLUMNS].copy()
    adjusted[OHLC] = adjusted[OHLC].mul(factor, axis=0)
    # Dividends and splits let the seam compare traded prices (history.compare_traded).
    for column in ("Dividends", "Stock Splits"):
        adjusted[column] = raw[column] if column in raw else 0.0
    splits = raw["Stock Splits"].loc[lambda s: s.fillna(0) > 0]
    return raw, adjusted, {str(day.date()): float(value) for day, value in splits.items()}


# ISIN class (characters 7-9) of shares, units, funds and BDRs. B3 reused some tickers for
# rights or debentures (KLBN11 for Klabin's debenture rights in Nov/2013, before the unit).
SHARE_CLASSES = ("ACN", "CDA", "UNT", "CTF", "BDR")


def segment_isin(db, ticker, first, last):
    rows = db.execute(f"""
        SELECT isin, count(*) FROM quotes WHERE ticker = ? AND isin <> '' AND day BETWEEN ? AND ?
          AND market = '010' AND trades > 0 AND substr(isin, 7, 3) IN ({",".join("?" for _ in SHARE_CLASSES)})
        GROUP BY isin ORDER BY count(*) DESC
    """, (ticker, first or "0000", last or "9999", *SHARE_CLASSES)).fetchall()
    return rows


def build_lineage(db, ticker, curated):
    """Predecessors from the curated file, then the current ticker's single active identity."""
    issues, segments = [], []
    previous_until = None
    for item in curated:
        isins = segment_isin(db, item["ticker"], None, item["until"])
        if len(isins) != 1:
            issues.append(f"Predecessor {item['ticker']} has {len(isins)} archived identities.")
            return None, issues
        segment = {"ticker": item["ticker"], "isin": isins[0][0], "until": item["until"]}
        if previous_until:
            segment["from"] = str((pd.Timestamp(previous_until) + pd.Timedelta(days=1)).date())
        if segments and segments[-1].get("next_conversion"):
            segment["conversion"] = segments[-1].pop("next_conversion")
            segment["evidence"] = segments[-1].pop("next_evidence")
        segment["lineage_evidence"] = item["evidence"]
        if item.get("conversion"):
            segment["next_conversion"], segment["next_evidence"] = item["conversion"], item["evidence"]
        segments.append(segment)
        previous_until = item["until"]
    first = str((pd.Timestamp(previous_until) + pd.Timedelta(days=1)).date()) if previous_until else None
    isins = segment_isin(db, ticker, first, None)
    if not isins:
        issues.append("The quote archive has no trade for this ticker.")
        return None, issues
    if len(isins) > 1:
        issues.append("The ticker has several archived identities: "
                      + ", ".join(f"{isin} ({count})" for isin, count in isins) + ".")
        return None, issues
    current = {"ticker": ticker, "isin": isins[0][0]}
    if first:
        current["from"] = first
    if segments and segments[-1].get("next_conversion"):
        current["conversion"] = segments[-1].pop("next_conversion")
        current["evidence"] = segments[-1].pop("next_evidence")
    segments.append(current)
    for segment in segments:
        segment.pop("next_conversion", None), segment.pop("next_evidence", None)
    return segments, issues


def cash_specs(db, segments):
    """B3 cash ledger per segment: the segment's own issuer, or a successor's when B3 moved the history.

    B3 can file a predecessor's history under any later issuer of the lineage: TIM Participacoes
    (TCSL3, 1998-2011) sits under TIMP, the middle segment, not under TIMS."""
    specs = []
    for position, segment in enumerate(segments):
        kind = isin_type(segment["isin"]) or "ON"
        # 1990s tickers such as "POM 5" do not spell the issuer root; the ISIN does (BRPOMOACNPB1).
        roots = list(dict.fromkeys([*(later["ticker"][:4] for later in segments[position:]), segment["isin"][2:6]]))
        counts = {root: db.execute("""
            SELECT count(*) FROM events WHERE kind = 'cash' AND root = ? AND type_stock = ?
              AND last_cum BETWEEN ? AND ?""", (root, kind, segment.get("from", "0000"),
                                                segment.get("until", "9999"))).fetchone()[0] for root in roots}
        root = max(roots, key=lambda r: (counts[r], r == segment["ticker"][:4] and r.isalnum(),
                                         r == segment["isin"][2:6]))
        spec = {"root": root, "type": kind}
        if segment.get("from"):
            spec["from"] = segment["from"]
        if segment.get("until"):
            spec["until"] = segment["until"]
        if kind == "UNT":
            spec["unit"] = True
        if specs and specs[-1]["root"] == root and specs[-1]["type"] == kind:
            specs[-1].pop("until", None)
            if "until" in spec:
                specs[-1]["until"] = spec["until"]
        else:
            specs.append(spec)
    return specs


def nominal_ratio(daily, day, reach=MARKER_DAYS + 4):
    """Ex-date open (or the next session's) over the last close before it."""
    stamp = pd.Timestamp(day)
    position = daily.index.searchsorted(stamp)
    if not 0 < position < len(daily) or (daily.index[position] - stamp).days > reach:
        return None, None
    before, after = daily.iloc[position - 1], daily.iloc[position]
    return float(after["Open"] / before["Close"]), str(daily.index[position].date())


def mark_ratio(daily, day):
    """Like nominal_ratio, but a move beyond 3x after a long gap is still a share event."""
    ratio, session = nominal_ratio(daily, day)
    if ratio is None:
        ratio, session = nominal_ratio(daily, day, reach=LONG_REACH_DAYS)
        if ratio is None or abs(math.log(ratio)) < math.log(3):
            return None, None
    return ratio, session


def settled_ratio(daily, day, sessions=SETTLED_SESSIONS):
    """Median close of the first sessions from ``day`` against the last ones before it.

    A single opening trade of an illiquid share (VULC3's 300 shares at R$ 1.99 on its 2016
    reverse split, against a R$ 0.41 close) says less about the ratio than a week of closes."""
    position = daily.index.searchsorted(pd.Timestamp(day))
    before = daily["Close"].iloc[max(0, position - sessions):position]
    after = daily["Close"].iloc[position:position + sessions]
    if before.empty or after.empty:
        return None
    return float(after.median() / before.median())


def nice(value):
    """The simple split ratio nearest to ``value`` (shares per old share)."""
    large = [20, 25, 30, 40, 50, 80, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000]
    options = [n / d for n in range(1, 11) for d in range(1, 11)] + large + [1 / n for n in large] + [
        1.05, 1.15, 1.2, 1.3, 1.4, 1.6, 1.03, 1.02, 1.04]
    return min(options, key=lambda option: abs(math.log(option / value)))


def share_marks(db, segments):
    """Exchange ex-date marks of share events (EB, EG) or of unnamed distribution changes."""
    isins = tuple(segment["isin"] for segment in segments)
    placeholders = ",".join("?" for _ in isins)
    rows = db.execute(f"SELECT DISTINCT ex, kind FROM exdates WHERE isin IN ({placeholders})", isins).fetchall()
    return pd.DatetimeIndex(sorted({pd.Timestamp(ex) for ex, kind in rows
                                    if not kind or any(t.startswith(("EB", "EG")) for t in kind.split("+"))}))


def yahoo_shift(daily, yahoo_raw, day, points=LEVEL_WINDOW, days=90):
    """Change of Yahoo's split-adjusted close relative to the nominal close across ``day``."""
    if yahoo_raw is None:
        return None
    traded = yahoo_raw.loc[yahoo_raw["Volume"].fillna(0) > 0, "Close"]
    stamp = pd.Timestamp(day)
    common = daily["Close"].to_frame("ours").join(traded.rename("yahoo"), how="inner").dropna()
    common = common.loc[stamp - pd.Timedelta(days=days): stamp + pd.Timedelta(days=days)]
    before, after = common.loc[common.index < stamp], common.loc[common.index >= stamp]
    if len(before) < points or len(after) < points:
        return None
    ratio = lambda frame: float((frame["yahoo"] / frame["ours"]).median())
    return ratio(after.iloc[:points]) / ratio(before.iloc[-points:])


def share_events(db, daily, segments, sessions, yahoo_splits, yahoo_raw=None):
    """Decide each candidate share event; return accepted events, rejected candidates and notes."""
    isins = tuple(segment["isin"] for segment in segments)
    placeholders = ",".join("?" for _ in isins)
    candidates = {}
    for last_cum, shares, label, isin in db.execute(f"""
        SELECT DISTINCT last_cum, shares, label, isin FROM events
        WHERE kind = 'shares' AND isin IN ({placeholders})""", isins).fetchall():
        ex = next_session(sessions, last_cum)
        if ex is not None:
            item = candidates.setdefault(str(ex.date()), {"b3": [], "yahoo": None})
            item["b3"].append((label, float(shares)))
    for day, factor in yahoo_splits.items():
        candidates.setdefault(day, {"b3": [], "yahoo": None})["yahoo"] = factor
    marks = db.execute(f"SELECT DISTINCT ex, kind FROM exdates WHERE isin IN ({placeholders})", isins).fetchall()
    markers = pd.DatetimeIndex(sorted({row[0] for row in marks}))
    for day, kind in marks:
        # Old splits and reverse splits that neither B3 nor Yahoo lists: the exchange mark and
        # a nominal move to a simple ratio are the evidence.
        share_mark = not kind or any(token.startswith(("EB", "EG")) for token in kind.split("+"))
        ratio, _ = mark_ratio(daily, day)
        # Below the jump threshold a bonus needs Yahoo to list some split on the same date.
        threshold = SMALL_EVENT if day in yahoo_splits else JUMP
        if share_mark and ratio and abs(math.log(ratio)) > threshold and \
                abs(math.log(nice(1 / ratio) * ratio)) < NICE_TOLERANCE:
            candidates.setdefault(day, {"b3": [], "yahoo": None})["inferred"] = (nice(1 / ratio), kind)
    # Small bonuses that neither source lists: an exchange share mark where Yahoo's split-adjusted
    # close moves to a new basis against the nominal close by a simple ratio.
    for mark in share_marks(db, segments):
        day = str(mark.date())
        if day in candidates or not daily.index[0] < mark <= daily.index[-1]:
            continue
        shift = yahoo_shift(daily, yahoo_raw, day)
        if shift and abs(math.log(shift)) > 0.03 and abs(math.log(nice(shift) / shift)) < 0.01:
            candidates[day] = {"b3": [], "yahoo": None, "basis": nice(shift)}
    # Sources date the same event differently when the share does not trade in between: merge
    # candidates that reach the same first observed session, keeping the earliest date.
    merged = {}
    for day, item in sorted(candidates.items()):
        position = daily.index.searchsorted(pd.Timestamp(day))
        key = daily.index[position] if position < len(daily) else None
        target = merged.setdefault(key, (day, {"b3": [], "yahoo": None}))[1]
        target["b3"] += item["b3"]
        for field in ("yahoo", "inferred", "basis"):
            target[field] = target.get(field) or item.get(field)
    candidates = {day: item for day, item in merged.values()}
    accepted, rejected = {}, []
    for day, item in sorted(candidates.items()):
        stamp = pd.Timestamp(day)
        if not daily.index[0] < stamp <= daily.index[-1]:
            continue
        # The same event listed for each class of the lineage (UGPA3 and UGPA4) counts once.
        item["b3"] = list(dict.fromkeys(item["b3"]))
        b3 = math.prod(shares for _, shares in item["b3"]) if item["b3"] else None
        yahoo = item["yahoo"]
        inferred = item.get("inferred")
        basis = item.get("basis")
        ratio, session = mark_ratio(daily, day)
        marked = len(markers) and (abs((markers - stamp).days) <= MARKER_DAYS).any()
        settled = settled_ratio(daily, day)
        fit = lambda s, move: abs(math.log(move * s))
        listed = [value for value in (b3, yahoo) if value]
        if b3 and yahoo and abs(math.log(b3 / yahoo)) < SOURCE_AGREE:
            listed = [b3]
        plausible = [s for s in listed if settled and fit(s, settled) < SOURCE_REACH]
        if plausible:
            best = min(plausible, key=lambda s: fit(s, settled))
        else:
            # No listed ratio fits the price: the exchange mark's inference, then any option;
            # no event is the alternative.
            options = [value for value in (inferred[0] if inferred else None, basis) if value] or listed
            best = min(options, key=lambda s: fit(s, ratio)) if ratio and options else (options or [None])[0]
        parts = []
        if item["b3"]:
            parts.append("B3 " + " + ".join(f"{label} x{shares:g}" for label, shares in item["b3"]))
        if yahoo:
            parts.append(f"Yahoo split x{yahoo:g}")
        if inferred:
            parts.append(f"inferred x{inferred[0]:g} from exchange mark {inferred[1] or 'DISMES'}")
        if basis:
            parts.append(f"Yahoo's split-adjusted close changes basis by x{basis:g} at the exchange share mark")
        if ratio:
            parts.append(f"nominal open/previous close {ratio:.4f} on {session}")
        if marked:
            parts.append("exchange ex-date mark")
        evidence = "; ".join(parts)
        large = best and abs(math.log(best)) >= LARGE_SHARE_EVENT
        if ratio is None:
            verdict = marked and best and (b3 and yahoo and abs(math.log(b3 / yahoo)) < 0.01)
        elif large:
            verdict = abs(math.log(ratio * best)) < 0.5 * abs(math.log(best))
        else:
            # Small bonuses hide in daily noise; they need an exchange mark or both sources.
            verdict = best and (marked or (b3 and yahoo and abs(math.log(b3 / yahoo)) < 0.01)) and \
                abs(math.log(ratio * best)) <= abs(math.log(ratio)) + 0.03
        if verdict:
            accepted[day] = {"shares": round(best, 10), "evidence": evidence}
        else:
            rejected.append({"day": day, "evidence": evidence or "no source"})
    return accepted, rejected


def unexplained_jumps(daily, events, start):
    """Nominal moves beyond JUMP between nearby sessions that no share event explains."""
    shares_only = {day: {"shares": event["shares"], "evidence": "check"}
                   for day, event in events.items() if event.get("shares", 1) != 1}
    adjusted = adjust_for_events(daily, {d: e for d, e in shares_only.items()
                                         if daily.index[0] < pd.Timestamp(d) <= daily.index[-1]})
    close = adjusted["Close"].loc[start:]
    ratio = np.log(close / close.shift())
    gap = close.index.to_series().diff().dt.days
    flagged = ratio.loc[((ratio.abs() > JUMP) & (gap <= JUMP_MAX_GAP_DAYS)) | (ratio.abs() > BIG_MOVE)]
    previous = close.index.to_series().shift()
    return [{"day": str(day.date()), "prev": str(previous[day].date()), "move": round(float(math.exp(value)) - 1, 3)}
            for day, value in flagged.items()]


def level_shifts(ours, yahoo_raw, start):
    """Persistent shifts of our split-adjusted close against Yahoo's split-adjusted close."""
    if yahoo_raw is None:
        return []
    # Zero-volume Yahoo bars repeat stale quotes and would show false shifts.
    traded = yahoo_raw.loc[yahoo_raw["Volume"].fillna(0) > 0, "Close"]
    common = ours["Close"].loc[start:].to_frame("ours").join(traded.rename("yahoo"), how="inner").dropna()
    if len(common) < 4 * LEVEL_WINDOW:
        return []
    log_ratio = np.log(common["ours"] / common["yahoo"])
    before = log_ratio.rolling(LEVEL_WINDOW).median()
    after = log_ratio[::-1].rolling(LEVEL_WINDOW).median()[::-1]
    step = (after.shift(-1) - before).dropna()
    shifts, last = [], None
    for day, value in step.loc[step.abs() > LEVEL_SHIFT].items():
        if last is not None and (day - last).days < 30:
            continue
        shifts.append({"day": str((common.index[common.index.get_loc(day) + 1]).date()),
                       "shift": round(math.exp(value) - 1, 3)})
        last = day
    return shifts


def traded_weeks(index):
    """Monday labels of the weeks with at least one trade."""
    return pd.DatetimeIndex(index - pd.to_timedelta(index.weekday, unit="D")).unique().sort_values()


def liquidity_anchor(index, floor=FLOOR, max_gap=MAX_GAP_WEEKS, min_weeks=MIN_WEEKS):
    """First Monday after the last run of max_gap or more weeks without a trade.

    Shorter runs only carry the last close for a few weeks; a quarter or more without a trade
    would freeze the drawdown, so the history starts after the last such run."""
    floor_week = pd.Timestamp(floor) - pd.Timedelta(days=pd.Timestamp(floor).weekday())
    weeks = traded_weeks(index)
    weeks = weeks[weeks >= floor_week]
    if len(weeks) < min_weeks:
        return None
    missing = (weeks[1:] - weeks[:-1]).days // 7 - 1
    late = np.flatnonzero(missing >= max_gap)
    start = weeks[late[-1] + 1] if len(late) else weeks[0]
    if (weeks >= start).sum() < min_weeks:
        return None
    return str(start.date())


def thin_windows(index, start, window=THIN_WINDOW, share=THIN_SHARE):
    """Share of traded weeks since start, and the 52-week windows below the warning share."""
    weeks = traded_weeks(index)
    weeks = weeks[weeks >= pd.Timestamp(start)]
    grid = pd.date_range(weeks[0], weeks[-1], freq="7D")
    observed = pd.Series(grid.isin(weeks).astype(float), index=grid)
    rolling = observed.rolling(window).mean().dropna()
    thin = rolling[rolling < share]
    years = sorted({day.year for day in thin.index})
    return float(observed.mean()), years


def ledger_coverage(db, segments, events, first, last, traded=None):
    """Exchange cash ex-date marks (ED/EJ...) and whether the ledger holds that distribution.

    B3's ledger matches a mark within four days, or further away (up to RECORD_DATE_REACH days) when
    the share has no trade from one date to the other: the adjustment then lands on the same session."""
    isins = tuple(segment["isin"] for segment in segments)
    placeholders = ",".join("?" for _ in isins)
    marks = sorted({pd.Timestamp(ex) for ex, kind in db.execute(f"""
        SELECT DISTINCT ex, kind FROM exdates WHERE isin IN ({placeholders}) AND ex BETWEEN ? AND ?""",
        (*isins, str(first.date()), str(last.date())))
        if any(token.startswith(("ED", "EJ")) for token in kind.split("+"))})
    paid = pd.DatetimeIndex(sorted(pd.Timestamp(day) for day, event in events.items() if event.get("cash")))
    traded = pd.DatetimeIndex([]) if traded is None else traded

    def matched(mark):
        if not len(paid):
            return False
        gaps = (paid - mark).days
        if (abs(gaps) <= 4).any():
            return True
        for day in paid[abs(gaps) <= RECORD_DATE_REACH]:
            low, high = sorted((mark, day))
            if not ((traded >= low) & (traded < high)).any():
                return True
        return False

    return [(mark, matched(mark)) for mark in marks]


def coverage_start(marks):
    """The day after the last unmatched mark that precedes the ledger's first matched mark.

    The marks start at the liquidity anchor. B3 sometimes holds those first distributions under
    another record date (GEPA4 2016-2017): starting after them keeps the first year clean."""
    start = None
    for mark, matched in marks:
        if matched:
            break
        start = mark + pd.Timedelta(days=1)
    return start


def monday_on_or_after(index, day):
    weeks = pd.DatetimeIndex(index - pd.to_timedelta(index.weekday, unit="D")).unique()
    later = weeks[weeks >= pd.Timestamp(day) - pd.Timedelta(days=pd.Timestamp(day).weekday())]
    return str(later[0].date()) if len(later) else None


def metrics(entry):
    st = entry["st"]
    return {key: st.get(key) for key in ("cagr", "c10", "c5", "md", "p75", "p90", "p95")}


REVIEWED = {}


def review_asset(store, db, asset, curated, yahoo_folder, baseline, as_of):
    ticker = asset["ticker"]
    key = ticker.removesuffix(".SA")
    base = baseline.get(key)
    row = {"ticker": ticker, "baseline_start": (base or {}).get("start")}
    raw, adjusted_yahoo, splits = yahoo_frames(yahoo_folder, ticker)
    segments, issues = build_lineage(db, key, curated.get(ticker, []))
    if segments is None:
        return row | {"status": "pending", "issues": " ".join(issues)}, None, None
    for kind, text in (("CTF", "Real estate fund: B3's ledger has no fund distributions"),
                       ("BDR", "BDR: B3's ledger has no distributions of the underlying company")):
        if any(segment["isin"][6:9] == kind for segment in segments):
            return row | {"status": "pending", "issues": text + ", so the Yahoo history stays."}, None, None
    rule = {"start": FLOOR, "end": "9999-12-31", "anchor": FLOOR, "lineage": segments, "review": "draft"}
    daily, conversions, summary = store.nominal(db, rule)
    if daily.empty or summary["conflicts"]:
        return row | {"status": "pending", "issues": "No conflict-free archived trades."}, None, None
    accepted, rejected = share_events(db, daily, segments, store.sessions, splits, raw)
    reviewed = REVIEWED.get(ticker, {})
    for day, event in reviewed.get("share_events", {}).items():
        accepted[day] = {"shares": float(event["shares"]), "evidence": "Reviewed: " + event["evidence"]}
    for day, event in conversions.items():
        accepted[day] = {"shares": event["shares"] * accepted.get(day, {}).get("shares", 1),
                         "evidence": "Lineage conversion: " + event["evidence"]}
    liquid = liquidity_anchor(daily.index)
    row.update(archive_first=str(daily.index[0].date()), archive_last=str(daily.index[-1].date()),
               segments=" > ".join(f"{s['ticker']}({s['first']}..{s['last']}, {s['sessions']})"
                                   for s in summary["segments"] if s["sessions"]),
               share_events=len(accepted), rejected_share_events=len(rejected), liquidity_anchor=liquid,
               rejected=json.dumps(rejected[:8], ensure_ascii=False))
    if liquid is None:
        return row | {"status": "pending", "issues": f"Fewer than {MIN_WEEKS} traded weeks after the last run of "
                                                f"{MAX_GAP_WEEKS} weeks without a trade."}, None, None
    for segment, item in zip(rule["lineage"], curated.get(ticker, [])):
        segment["evidence"] = segment.get("evidence") or item["evidence"]
    for segment in rule["lineage"]:
        segment.pop("lineage_evidence", None)
    rule.update(b3_events=cash_specs(db, segments),
                share_events={day: event for day, event in accepted.items() if day not in conversions})
    ledger = store.ledger(db, rule, daily.index[0], daily.index[-1])
    # Reviewed distributions from the issuer's own records cover marks B3's ledger lacks (ITSA4 in 1995).
    ledger |= {day: {"cash": float(event["cash"])} for day, event in reviewed.get("events", {}).items()}
    marks = ledger_coverage(db, segments, ledger, pd.Timestamp(liquid), daily.index[-1], daily.index)
    covered = coverage_start(marks)
    anchor = monday_on_or_after(daily.index, max(pd.Timestamp(liquid), covered or pd.Timestamp(liquid)))
    row["ledger_starts"] = str(covered.date()) if covered else None
    if anchor is None:
        return row | {"status": "pending", "issues": "No archived week after the ledger starts."}, None, None
    decision = None
    if (pd.Timestamp(anchor) - pd.Timestamp(liquid)).days > LEDGER_DELAY_DAYS:
        decision = (f"B3's cash ledger covers this lineage only from {row['ledger_starts']}: the reviewed history "
                    f"starts there, although the share trades regularly from {liquid}.")
    context = {"db": db, "store": store, "daily": daily, "raw": raw, "adjusted_yahoo": adjusted_yahoo,
               "accepted": accepted, "marks": marks, "segments": segments, "curated": curated.get(ticker, []),
               "share_marks": share_marks(db, segments), "asset": asset, "key": key, "as_of": as_of}
    moved = []
    for _ in range(3):
        result = evaluate(context, dict(rule, events={}), anchor)
        dates = result["problem_dates"]
        first_year = [d for d in dates if (pd.Timestamp(d) - pd.Timestamp(anchor)).days <= 365]
        before_published = base and dates and all(d < base["start"] for d in dates)
        if not result["problems"] or not (first_year or before_published):
            break
        # A problem the sources cannot resolve, early in the history or before the published
        # start: begin after it rather than guess; the history never gets shorter than published.
        last = max(first_year if not before_published else dates)
        moved.append(last)
        anchor = monday_on_or_after(daily.index, pd.Timestamp(last) + pd.Timedelta(days=7))
        if anchor is None:
            break
    row.update(result["row"])
    if moved:
        row["anchor_moved_after"] = " ".join(moved)
    problems, warnings, entry, rule = result["problems"], result["warnings"], result["entry"], result["rule"]
    if entry is not None:
        row.update(candidate_start=entry["start"], candidate_years=entry["years"],
                   candidate_filled=entry["obs"].count("0"),
                   candidate_dq="|".join(n["code"] for n in entry["dq"] if n["level"] != "info"))
        traded, thin = thin_windows(daily.index, entry["start"])
        row["traded_weeks"] = round(traded, 3)
        if thin:
            warnings.append(f"Fewer than half of the weeks have a trade in some 52-week windows ending in "
                            f"{', '.join(map(str, thin))}: those weeks carry the last close.")
        for name, value in metrics(entry).items():
            row[f"after_{name}"] = value
        if base:
            for name, value in metrics(base).items():
                row[f"before_{name}"] = value
    registered = asset.get("history_start")
    if not problems and entry and registered and entry["start"] < str(registered)[:10]:
        decision = (f"finance_stocks.py registers history_start {str(registered)[:10]} for this asset; "
                    f"the reviewed archive would start {entry['start']}.")
        warnings.insert(0, decision)
        row["status"] = "decision"
    elif not problems and decision and base and entry and entry["start"] > base["start"]:
        # Shorter than the published history: the owner decides between the two.
        warnings.insert(0, decision + f" The published history starts {base['start']}.")
        row["status"] = "decision"
    else:
        row["status"] = "pending" if problems else "candidate"
        if decision:
            warnings.insert(0, decision)
    if asset.get("data_issue") and not problems:
        # The hand-registered Yahoo issue does not apply to the reviewed archive series.
        rule["resolved_scale_break_evidence"] = (
            f"Reviewed archive lineage from {rule['anchor']}: no unexplained nominal move at the exchange's share "
            f"marks. Source events rejected by the nominal price: "
            + ("; ".join(item["evidence"] for item in rejected) or "none") + ".")
    row["issues"] = " | ".join(problems)
    row["warnings"] = " | ".join(warnings)
    rule["review"] = (f"Reviewed on {as_of}: lineage {row['segments']}; {len(accepted)} share events, "
                      f"{row.get('cash_events', 0)} cash distributions from B3; no run of {MAX_GAP_WEEKS} weeks without "
                      f"a trade from {rule['anchor']}.")
    return row, rule, entry


def evaluate(ctx, rule, anchor):
    """Checks and the drawdown entry for one anchor."""
    db, store, daily, raw = ctx["db"], ctx["store"], ctx["daily"], ctx["raw"]
    accepted, segments = ctx["accepted"], ctx["segments"]
    near = lambda day, width: bool(len(ctx["share_marks"]) and
                                   (abs((ctx["share_marks"] - pd.Timestamp(day)).days) <= width).any())
    marks = ctx["share_marks"]
    # An illiquid share shows a share event at its next trade: a mark between the two trades counts.
    at_mark = lambda jump: near(jump["day"], MARKER_DAYS) or bool(len(marks) and (
        (marks > pd.Timestamp(jump["prev"])) & (marks <= pd.Timestamp(jump["day"]))).any())
    rule.update(start=anchor, anchor=anchor, end=str(daily.index[-1].date()))
    row, problems, warnings, dates = {"proposed_anchor": anchor}, [], [], []
    later = [(mark, matched) for mark, matched in ctx["marks"] if mark >= pd.Timestamp(anchor)]
    unmatched = [str(mark.date()) for mark, matched in later if not matched]
    row.update(cash_marks=len(later), cash_marks_matched=len(later) - len(unmatched),
               unmatched_cash_marks=" ".join(unmatched))
    complex_events = complex_actions(db, rule, daily, store.sessions)
    row["complex_events"] = " ".join(f"{c['ex']}:{c['label']}:{c['move']:+.1%}" for c in complex_events)
    base_ledger = store.ledger(db, rule)
    reviewed_events = REVIEWED.get(ctx["asset"]["ticker"], {}).get("events", {})
    for item in complex_events:
        if item["ex"] in reviewed_events:
            continue
        if abs(item["move"]) <= COMPLEX_MOVE:
            continue
        valued = value_complex(item, daily, raw)
        if valued is None:
            problems.append(f"{item['ex']} {item['label']} {item['move']:+.0%} needs a reviewed value.")
            dates.append(item["ex"])
            continue
        cash, evidence = valued
        group = base_ledger.get(item["ex"], {})
        rule["events"][item["ex"]] = {"cash": round(group.get("cash", 0.0) + cash, 10),
                                      "evidence": "; ".join(filter(None, [group.get("evidence"), evidence]))}
        if "opening gap" in evidence:
            warnings.append(f"{item['ex']} {item['label']} valued from the ex-date opening gap ({item['move']:+.0%}).")
    for day, event in reviewed_events.items():
        if pd.Timestamp(anchor) < pd.Timestamp(day) <= daily.index[-1]:
            rule["events"][day] = {"cash": float(event["cash"]), "evidence": "Reviewed: " + event["evidence"]}
    if not rule["events"]:
        rule.pop("events")
    rights = {day: {"ratio": float(item["ratio"]), "price": float(item["price"]), "evidence": item["evidence"]}
              for day, item in REVIEWED.get(ctx["asset"]["ticker"], {}).get("rights", {}).items()
              if pd.Timestamp(anchor) < pd.Timestamp(day) <= daily.index[-1]}
    if rights:
        rule["rights"] = rights
    archived, summary = store.archived_rule(db, rule)
    events = store.ledger(db, rule, archived.index[0], archived.index[-1])
    jumps = unexplained_jumps(daily, accepted, anchor)
    split_only = adjust_for_events(daily, {d: {"shares": e["shares"], "evidence": "x"} for d, e in accepted.items()
                                           if daily.index[0] < pd.Timestamp(d) <= daily.index[-1]})
    differs = [item["until"] for item in ctx["curated"] if item.get("yahoo_differs")]
    compare_from = max([anchor, "2000-01-01"] + [str((pd.Timestamp(d) + pd.Timedelta(days=1)).date()) for d in differs])
    shifts = level_shifts(split_only, raw, compare_from)
    event_days = pd.DatetimeIndex([pd.Timestamp(day) for day in accepted])
    yahoo_factor = [shift for shift in shifts
                    if len(event_days) and (abs((event_days - pd.Timestamp(shift["day"])).days) <= 10).any()]
    shifts = [shift for shift in shifts if shift not in yahoo_factor]
    cash_checks = reference_mismatches(db, rule, daily, store.sessions)
    installment_flags = installment_checks(db, rule, daily, store.sessions, events)
    combined, seam = join_yahoo(archived, ctx["adjusted_yahoo"], store.sessions, archive_traded=summary["traded"])
    weekly = _weekly_bars_from_daily(combined)
    entry = _build_dd_entry(
        weekly["Close"], ctx["key"], ctx["asset"].get("name", ctx["key"]), "Brasil", 30, 40, "review",
        ctx["asset"]["buy"], open_=weekly["Open"], high=weekly["High"], low=weekly["Low"], volume=weekly["Volume"],
        daily_weeks=_dd_daily_weeks(combined, {}), today=ctx["as_of"], weekly_open=False, anchor=anchor,
    )
    if raw is not None:
        ours = archived["Close"].loc["2010-01-01":]
        theirs = ctx["adjusted_yahoo"]["Close"].reindex(ours.index).dropna()
        if len(theirs) > 20:
            ratio = ours.reindex(theirs.index) / theirs
            row["yahoo_adjusted_drift_since_2010"] = round(float(ratio.iloc[0] / ratio.iloc[-1] - 1), 3)
    marked_jumps = [j for j in jumps if at_mark(j)]
    # Beyond 3x with no event, a move is a missing event or a stray print, not the market.
    big_jumps = [j for j in jumps if j not in marked_jumps and abs(math.log1p(j["move"])) > BIG_MOVE]
    marked_shifts = [s for s in shifts if near(s["day"], 10)]
    row.update(
        yahoo_factor_differs=" ".join(f"{s['day']} {s['shift']:+.1%}" for s in yahoo_factor),
        market_moves=" ".join(f"{j['day']} {j['move']:+.0%}" for j in jumps if j not in marked_jumps),
        yahoo_inconsistencies=" ".join(f"{s['day']} {s['shift']:+.1%}" for s in shifts if s not in marked_shifts),
        reference_mismatch_days=" ".join(f"{c['last_cum']}:{c['ratio']:.3f}" for c in cash_checks),
        installment_gaps=" ".join(f"{c['ex']}:{c['gap']:.1%}/{c['single']:.1%}/{c['full']:.1%}"
                                  for c in installment_flags),
        rights_issues=summary["rights_issues"],
        cash_events=sum(1 for e in events.values() if e.get("cash", 0) > 0),
        seam_days=seam["tail"]["days"], seam_max_diff=seam["tail"]["max_relative_difference"],
    )
    if marked_jumps:
        problems.append("Nominal moves at exchange share marks without a share event: "
                        + ", ".join(f"{j['day']} {j['move']:+.0%}" for j in marked_jumps[:6]))
        dates += [j["day"] for j in marked_jumps]
    if big_jumps:
        problems.append("Moves beyond 3x that no event explains: "
                        + ", ".join(f"{j['day']} {j['move']:+.0%}" for j in big_jumps[:6]))
        dates += [j["day"] for j in big_jumps]
    if marked_shifts:
        problems.append("Yahoo's basis changes at exchange share marks without a share event: "
                        + ", ".join(f"{s['day']} {s['shift']:+.1%}" for s in marked_shifts[:6]))
        dates += [s["day"] for s in marked_shifts]
    if len(cash_checks) > MAX_REFERENCE_MISMATCHES:
        problems.append(f"{len(cash_checks)} B3 reference closes differ from the archive: "
                        + ", ".join(f"{c['last_cum']} {c['ratio']:.3f}" for c in cash_checks[:6]))
    if len(unmatched) > MAX_UNMATCHED * max(len(later), 1):
        problems.append(f"{len(unmatched)} of {len(later)} exchange cash ex-date marks have no B3 distribution.")
    if installment_flags:
        warnings.append("Ex-date opening gaps closer to one installment than to their sum: " + ", ".join(
            f"{c['ex']} gap {c['gap']:.1%} (one {c['single']:.1%}, all {c['full']:.1%})" for c in installment_flags[:6]))
    if not seam["tail"]["ok"]:
        warnings.append(f"Yahoo seam does not match ({seam['tail']['outliers']} of {seam['tail']['days']} sessions "
                        f"differ by more than 0.1%): the chart keeps the archive until the next package.")
    if entry is None:
        problems.append("Fewer than forty observed weeks.")
    return {"row": row, "problems": problems, "warnings": warnings, "problem_dates": sorted(dates),
            "entry": entry, "rule": rule}


def value_complex(item, daily, yahoo_raw):
    """Cash value per share of a spin-off or a distribution in shares, with its evidence."""
    stamp = pd.Timestamp(item["ex"])
    position = daily.index.searchsorted(stamp)
    previous_close = float(daily["Close"].iloc[position - 1])
    if yahoo_raw is not None and stamp in yahoo_raw.index and yahoo_raw.at[stamp, "Dividends"] > 0:
        before = yahoo_raw["Close"].loc[:stamp - pd.Timedelta(days=1)].iloc[-1]
        share = float(yahoo_raw.at[stamp, "Dividends"]) / float(before)
        return previous_close * share, (f"B3 {item['label']} on {item['ex']} valued with Yahoo's distribution "
                                        f"({share:.2%} of the previous close)")
    share = -item["move"]
    if share <= 0:
        return None
    return previous_close * share, (f"B3 {item['label']} on {item['ex']} valued from the ex-date opening gap "
                                    f"({share:.2%} of the previous close); review")


def complex_actions(db, rule, daily, sessions):
    """Spin-offs, mergers and capital returned in shares: B3 gives no cash value to adjust with."""
    isins = tuple(segment["isin"] for segment in rule["lineage"])
    roots = tuple({spec["root"] for spec in rule["b3_events"]})
    found = []
    rows = db.execute(f"""
        SELECT DISTINCT last_cum, label FROM events WHERE kind = 'other'
          AND (isin IN ({','.join('?' for _ in isins)}) OR (isin = '' AND root IN ({','.join('?' for _ in roots)})))
    """, (*isins, *roots)).fetchall()
    for last_cum, label in rows:
        ex = next_session(sessions, last_cum)
        if ex is None or not pd.Timestamp(rule["start"]) < ex <= daily.index[-1]:
            continue
        ratio, _ = nominal_ratio(daily, str(ex.date()))
        if ratio is not None and label != "RESG TOTAL RV":
            found.append({"ex": str(ex.date()), "label": label, "move": ratio - 1})
    return found


def installment_checks(db, rule, daily, sessions, events):
    """Distributions B3 lists in installments whose ex-date opening gap looks like one installment.

    The ledger adds up identical B3 rows (one per installment). Where the sum moves the adjustment
    by more than INSTALLMENT_CHECK and the shares traded on the last cum-right session, the opening
    gap of the ex-date should sit closer to the sum than to a single installment.
    """
    extra = {}
    for spec in rule["b3_events"]:
        for last_cum, value, source in db.execute("""
            SELECT last_cum, value, source FROM events WHERE kind = 'cash' AND root = ? AND type_stock = ?
              AND last_cum BETWEEN ? AND ? AND source LIKE '% installments)'""",
                                                  (spec["root"], spec["type"], max(spec.get("from", "0000"), rule["start"]),
                                                   spec.get("until", "9999"))).fetchall():
            count = int(source.rsplit("(", 1)[1].split()[0])
            ex = next_session(sessions, last_cum)
            if ex is not None:
                key = (str(ex.date()), last_cum)
                extra[key] = extra.get(key, 0.0) + float(value) * float(spec.get("multiplier", 1)) * (count - 1) / count
    found = []
    for (ex, last_cum), surplus in sorted(extra.items()):
        event = events.get(ex)
        position = daily.index.searchsorted(pd.Timestamp(ex))
        if (not event or event.get("origin") != "b3" or event.get("shares", 1) != 1 or position == 0
                or position >= len(daily) or daily.index[position] != pd.Timestamp(ex)
                or daily.index[position - 1] != pd.Timestamp(last_cum)):
            continue
        previous = float(daily["Close"].iloc[position - 1])
        full, single = event["cash"] / previous, (event["cash"] - surplus) / previous
        gap = 1 - float(daily["Open"].iloc[position]) / previous
        if full - single > INSTALLMENT_CHECK and abs(gap - single) < abs(gap - full):
            found.append({"ex": ex, "full": full, "single": single, "gap": gap})
    return found


def reference_mismatches(db, rule, daily, sessions):
    """B3's reference close against the archived close of the same last cum-right session.

    On a split's ex-date B3 quotes the previous close on the new basis.
    """
    found = []
    splits = {day: event["shares"] for day, event in rule.get("share_events", {}).items()}
    for spec in rule["b3_events"]:
        if spec.get("unit"):
            continue
        for last_cum, prior in db.execute("""
            SELECT DISTINCT last_cum, prior_close FROM events WHERE kind = 'cash' AND root = ? AND type_stock = ?
              AND last_cum BETWEEN ? AND ? AND prior_close > 0""",
                                          (spec["root"], spec["type"], max(spec.get("from", "0000"), rule["start"]),
                                           spec.get("until", "9999"))).fetchall():
            stamp = pd.Timestamp(last_cum)
            if stamp in daily.index:
                ex = next_session(sessions, last_cum)
                shares = splits.get(str(ex.date()), 1) if ex is not None else 1
                ratio = float(prior) / float(daily.at[stamp, "Close"])
                # B3 quotes a split day's reference close on either basis.
                if min(abs(ratio - 1), abs(ratio * shares - 1)) > 0.01:
                    found.append({"last_cum": last_cum, "ratio": ratio})
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("db", "manifest", "baseline", "yahoo", "output"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--only", nargs="*", help="Review only these Yahoo tickers")
    parser.add_argument("--results", action="store_true", help="Also compare Results entries with Node.js")
    args = parser.parse_args()
    curated = json.loads(LINEAGE_FILE.read_text(encoding="utf-8"))["assets"]
    REVIEWED.update(json.loads(REVIEWED_FILE.read_text(encoding="utf-8"))["assets"])
    registry = {"version": VERSION, "manifest_sha256": digest(args.manifest), "assets": {}}
    store = HistoricalPrices(args.db, registry, validate=False)
    baseline = payload(args.baseline)
    rows, rules, entries = [], {}, {}
    with closing(read_only(args.db)) as db:
        for asset in assets:
            if asset.get("setor") != "Brasil" or (args.only and asset["ticker"] not in args.only):
                continue
            try:
                row, rule, entry = review_asset(store, db, asset, curated, args.yahoo, baseline, args.as_of)
            except Exception as exc:  # report and continue: one broken asset must not hide the rest
                row, rule, entry = {"ticker": asset["ticker"], "status": "error", "issues": repr(exc)}, None, None
            rows.append(row)
            print(f"{row['ticker']:10} {row['status']:9} {row.get('baseline_start')} -> {row.get('candidate_start')} "
                  f"{row.get('issues', '')[:110]}", flush=True)
            if rule:
                rules[asset["ticker"]] = rule
            if entry:
                entries[asset["ticker"].removesuffix(".SA")] = entry
    args.output.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(args.output / "review.csv", index=False)
    # Preview registry: candidates and decisions, with the reasons of the rest. Promotion copies
    # the approved entries to br_history/approved.json with their anchors.
    previous = json.loads(APPROVED_FILE.read_text(encoding="utf-8")) if APPROVED_FILE.is_file() else {}
    status = {row["ticker"]: row for row in rows}
    preview = {
        "version": VERSION, "manifest_sha256": registry["manifest_sha256"],
        "publication_evidence": PUBLICATION_EVIDENCE,
        "assets": {t: rule for t, rule in rules.items() if status[t]["status"] in ("candidate", "decision")},
        "pending": {t: row["issues"] or row.get("warnings", "") for t, row in status.items()
                    if row["status"] not in ("candidate", "decision")},
        "yahoo_daily": {t: start for t, start in previous.get("yahoo_daily", {}).items()
                        if t in status and status[t]["status"] not in ("candidate", "decision")},
        "decisions": {t: row["warnings"] for t, row in status.items() if row["status"] == "decision"},
    }
    (args.output / "registry_preview.json").write_text(json.dumps(preview, indent=1, ensure_ascii=False) + "\n",
                                                       encoding="utf-8")
    (args.output / "rules.json").write_text(json.dumps(rules, indent=1, ensure_ascii=False), encoding="utf-8")
    (args.output / "payload.json").write_text(json.dumps(entries, allow_nan=False), encoding="utf-8")
    if args.results:
        tickers = [t for t in entries if t in baseline]
        verify_results(baseline, entries, tickers, args.output / "results.json")
    counts = pd.Series([row["status"] for row in rows]).value_counts().to_dict()
    print(f"{len(rows)} assets: {counts}")


if __name__ == "__main__":
    main()
