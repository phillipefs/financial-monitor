"""Build reviewed Brazilian daily histories for the drawdown generator.

Each reviewed asset joins the nominal quotes of its ticker lineage, adjusts them for the
corporate actions in the ledger on their ex-dates, and then continues with Yahoo after the
last archived session, once the overlap confirms a common price basis.
"""

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from br_history.archive import STANDARD_LOT, VERSION, read_only

OHLC = ["Open", "High", "Low", "Close"]
COLUMNS = [*OHLC, "Volume"]
OVERLAP = 60
MIN_COMMON = 20
TOLERANCE = 0.001
OUTLIERS = 2
OUTLIER_SHARE = 0.25
RECENT = 5
# On traded prices, this many of the last RECENT common sessions must print the archived close.
RECENT_AGREE = 3
YAHOO_OHLC_ROUNDOFF = 1e-10
# A B3 reference close may differ from the archived close of the same session by rounding only.
REFERENCE_TOLERANCE = 0.01
APPLIED_KINDS = ("cash", "shares")
# B3 may record a distribution days or weeks from the exchange's ex-date mark (GEPA4, ISAE3).
RECORD_DATE_REACH = 45
# Share of exchange cash marks the distributions may miss before the history needs review.
MAX_UNMATCHED = 0.10
# The exchange's cash ex-date marks: dividends and interest on equity of a company; income (ER, ERA,
# ERA, ERB...), amortization (EA) and dividends of a fund quota.
COMPANY_CASH_MARKS = ("ED", "EJ")
FUND_CASH_MARKS = ("ER", "EA", "ED")
# ERS marks a fund's subscription right; it falls on an income ex-date only by coincidence (HGLG11
# 2022-04-13 and 2026-02-11: rights alone, confirmed by B3's list of the quota's distributions).
NON_CASH_MARKS = ("ERS",)


def traded_bars(frame):
    prices = frame[OHLC]
    volume = frame["Volume"].to_numpy(dtype=float, na_value=np.nan)
    valid = (
        np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1) &
        prices["High"].ge(prices[["Open", "Close", "Low"]].max(axis=1)) &
        prices["Low"].le(prices[["Open", "Close"]].min(axis=1)) &
        np.isfinite(volume) & (volume > 0)
    )
    return frame.loc[valid]


def select_quotes(db, ticker, isin, start, end):
    """Traded standard-lot sessions of one instrument; conflicting duplicate days are excluded."""
    raw = pd.read_sql_query("""
        SELECT day, source, open AS Open, high AS High, low AS Low, close AS Close,
               quantity AS Volume, trades
        FROM quotes
        WHERE ticker = ? AND isin = ? AND day BETWEEN ? AND ? AND currency = 'R$' AND market = ?
    """, db, params=(ticker, isin, start, end, STANDARD_LOT), parse_dates=["day"]).drop_duplicates()
    summary = {"source_counts": {}, "conflicts": 0, "no_trade": 0, "invalid": 0}
    if raw.empty:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], name="day"), dtype=float), summary
    raw[COLUMNS] = raw[COLUMNS].astype(float)
    no_trade = raw["trades"].le(0) | raw["Volume"].le(0)
    valid = traded_bars(raw.loc[~no_trade])
    conflicts = valid.groupby("day")[COLUMNS].nunique().gt(1).any(axis=1)
    selected = valid.loc[~valid.day.isin(conflicts[conflicts].index)].drop_duplicates("day").set_index("day")
    summary.update(
        source_counts={key: int(value) for key, value in selected.source.value_counts().items()},
        conflicts=int(conflicts.sum()), no_trade=int(no_trade.sum()),
        invalid=int(len(raw) - no_trade.sum() - len(valid)),
    )
    return selected[COLUMNS].sort_index(), summary


def adjust_for_events(daily, events):
    """Use the ex-date, cash per old share and new shares per old share.

    The reference close is the last archived close before the ex-date, a reviewed
    ``previous_close`` inside a gap, or B3's own ``prior_close`` when the session before
    the ex-date has no archived trade.
    """
    adjusted = daily.astype(float)
    for day, group in sorted(events.items(), reverse=True):
        stamp = pd.Timestamp(day)
        prior = daily.index.searchsorted(stamp)
        if not 0 < prior < len(daily):
            raise ValueError(f"Event {day} must have an observed price on each side")
        cash = float(group.get("cash", 0))
        shares = float(group.get("shares", 1))
        previous_close = daily["Close"].iloc[prior - 1]
        if "previous_close" in group:
            quote = group["previous_close"]
            session = pd.Timestamp(quote["session"])
            previous_close = float(quote["price"])
            if (not daily.index[prior - 1] < session < stamp or not quote.get("evidence")
                    or not np.isfinite(previous_close) or previous_close <= 0):
                raise ValueError(f"Invalid reference close during a gap: {day}")
        elif group.get("prior_close"):
            previous_close = float(group["prior_close"])
        factor = (1 - cash / previous_close) / shares if shares > 0 else np.nan
        # A rights issue enters as negative cash (the subscription price paid) with new shares.
        negative_cash = cash < 0 and not group.get("subscription")
        if not group.get("evidence") or negative_cash or not np.isfinite(factor) or factor <= 0:
            raise ValueError(f"Missing evidence or invalid corporate action: {day}")
        adjusted.loc[adjusted.index < stamp, OHLC] *= factor
        adjusted.loc[adjusted.index < stamp, "Volume"] *= shares
    return adjusted


def compare_overlap(reference, yahoo, sessions):
    common = reference["Close"].reindex(sessions).to_frame("archive").join(
        yahoo["Close"].rename("yahoo")
    ).dropna()
    ratio = common["yahoo"] / common["archive"]
    scale = float(ratio.median()) if len(ratio) else None
    deviation = (ratio / scale - 1).abs() if scale else pd.Series(dtype=float)
    # Yahoo occasionally prints another close for a single session; a missing or extra
    # distribution shifts every session on one side of its ex-date and still fails.
    outliers = int((deviation > TOLERANCE).sum())
    ok = (len(common) >= MIN_COMMON and outliers <= max(OUTLIERS, OUTLIER_SHARE * len(common))
          and bool((deviation.iloc[-RECENT:] <= TOLERANCE).all()))
    return {"days": len(common), "scale": scale, "outliers": outliers,
            "max_relative_difference": float(deviation.max()) if len(deviation) else None, "ok": ok}


def yahoo_traded_close(daily):
    """The close traded at the time, from Yahoo's adjusted close, dividends and splits.

    Yahoo multiplies every close before an ex-date by 1 - dividend / previous raw close, and its
    raw close is split-adjusted. Walking back from the latest close (already the traded price)
    undoes both; it matches Yahoo's raw close within 0.003% on the checked tickers. None when
    the frame has no dividend and split columns.

    An action whose session has no bar yet (the ex-date before its first trade) comes on a row
    without prices, yet Yahoo already adjusted every earlier close for it: it still counts,
    against the last close before it.
    """
    if daily is None or daily.empty or "Dividends" not in daily or "Stock Splits" not in daily:
        return None
    index = pd.DatetimeIndex(daily.index)
    if index.tz is not None:
        index = index.tz_localize(None)
    adj = daily["Close"].to_numpy(dtype=float)
    priced = ~np.isnan(adj)
    previous = pd.Series(adj).where(priced).ffill().shift(1).to_numpy()
    dividends = daily["Dividends"].fillna(0.0).to_numpy(dtype=float)
    splits = daily["Stock Splits"].fillna(0.0).replace(0.0, 1.0).to_numpy(dtype=float)
    multiplier, m = np.ones(len(adj)), 1.0
    later_splits, k = np.ones(len(adj)), 1.0
    for t in range(len(adj) - 1, -1, -1):
        multiplier[t], later_splits[t] = m, k
        if dividends[t] and np.isfinite(previous[t]) and previous[t] > 0:
            m *= previous[t] / (previous[t] + m * dividends[t])
        k *= splits[t]
    traded = pd.Series(adj / multiplier * later_splits, index=index.normalize())[priced]
    return traded.loc[~traded.index.duplicated(keep="last")]


def compare_traded(archive, archive_traded, yahoo, yahoo_traded, sessions):
    """Seam on traded prices, which both sources print alike whatever each one adjusts.

    The archive is rescaled by Yahoo's adjustment factor at the last common session over the
    archive's own: only distributions and splits after that session remain in it. A distribution
    only one source knows before the seam (B3's ledger and Yahoo often differ in the last days)
    no longer blocks the series, and a stray Yahoo print does not move the scale.
    """
    frame = pd.DataFrame({"archive": archive["Close"], "archive_traded": archive_traded}).reindex(sessions)
    frame = frame.join(pd.DataFrame({"yahoo": yahoo["Close"], "yahoo_traded": yahoo_traded})).dropna()
    frame = frame.loc[(frame > 0).all(axis=1)]
    deviation = (frame["yahoo_traded"] / frame["archive_traded"] - 1).abs()
    agree = int((deviation.iloc[-RECENT:] <= TOLERANCE).sum())
    scale = None
    if len(frame):
        last = frame.iloc[-1]
        scale = float((last["yahoo"] / last["yahoo_traded"]) / (last["archive"] / last["archive_traded"]))
    ok = len(frame) >= MIN_COMMON and agree >= RECENT_AGREE
    return {"days": len(frame), "scale": scale, "outliers": int((deviation > TOLERANCE).sum()),
            "max_relative_difference": float(deviation.max()) if len(deviation) else None,
            "recent_agree": agree, "basis": "traded", "ok": ok}


def yahoo_daily(daily):
    if daily is None or daily.empty:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([]), dtype=float)
    index = pd.DatetimeIndex(daily.index).tz_localize(None).normalize()
    daily = daily.reindex(columns=COLUMNS).set_axis(index).sort_index()
    # Yahoo computes adjusted OHLC with floating-point arithmetic. Preserve a
    # traded bar when its adjusted close crosses a bound by roundoff alone.
    endpoints = daily[["Open", "Close"]]
    for column, bound, outside in (
        ("Low", endpoints.min(axis=1), np.greater),
        ("High", endpoints.max(axis=1), np.less),
    ):
        value = daily[column]
        roundoff = np.isclose(value, bound, rtol=YAHOO_OHLC_ROUNDOFF, atol=0)
        daily[column] = value.mask(outside(value, bound) & roundoff, bound)
    return traded_bars(daily.loc[~daily.index.duplicated(keep=False)])


def join_yahoo(archive, daily, sessions, gaps=(), reviewed_differences=None, archive_traded=None):
    """Fill only registered intervals and extend the tail after validating each seam.

    With the archive's traded (nominal) close and Yahoo's dividends and splits, the tail seam
    compares traded prices (``compare_traded``); otherwise it compares adjusted closes."""
    yahoo = yahoo_daily(daily)
    yahoo_traded = yahoo_traded_close(daily) if archive_traded is not None else None
    excluded = []
    for day, evidence in (reviewed_differences or {}).items():
        session = pd.Timestamp(day)
        if session not in archive.index or not evidence:
            raise ValueError(f"An overlap exception needs an archived bar and price evidence: {day}")
        if session in yahoo.index:
            excluded.append(session)
    yahoo = yahoo.drop(index=excluded)
    end = archive.index[-1]
    tail = yahoo.loc[yahoo.index > end]
    window = sessions[sessions <= end][-OVERLAP:]
    trailing = (compare_traded(archive, archive_traded, yahoo, yahoo_traded, window)
                if yahoo_traded is not None else compare_overlap(archive, yahoo, window))
    output = archive.copy()
    reviews = {"tail": trailing, "gaps": [], "excluded_yahoo_dates": [str(d.date()) for d in excluded]}
    if trailing["ok"] and not tail.empty:
        output[OHLC] *= trailing["scale"]
    for start, stop in gaps:
        start, stop = pd.Timestamp(start), pd.Timestamp(stop)
        left = compare_overlap(output, yahoo, sessions[sessions < start][-OVERLAP:])
        right = compare_overlap(output, yahoo, sessions[sessions > stop][:OVERLAP])
        common_scale = left["ok"] and right["ok"] and abs(left["scale"] / right["scale"] - 1) <= TOLERANCE
        extra = yahoo.loc[start:stop].loc[lambda f: ~f.index.isin(output.index)].copy()
        if common_scale and not extra.empty:
            extra[OHLC] /= (left["scale"] + right["scale"]) / 2
            output = pd.concat([output, extra]).sort_index()
        reviews["gaps"].append({"start": str(start.date()), "end": str(stop.date()),
                                "left": left, "right": right, "filled": len(extra) if common_scale else 0})
    reviews["tail"]["added"] = len(tail) if trailing["ok"] else 0
    if reviews["tail"]["added"]:
        output = pd.concat([output, tail])
    return output, reviews


def nominal_close(db, lineage):
    """The exchange's close of a lineage (standard lot, traded sessions), each segment in its own dates."""
    parts = []
    for segment in lineage:
        daily, _ = select_quotes(db, segment["ticker"], segment["isin"], segment.get("from", "1900-01-01"),
                                 segment.get("until", "9999-12-31"))
        parts.append(daily["Close"])
    close = pd.concat(parts).sort_index() if parts else pd.Series(dtype=float)
    return close[~close.index.duplicated(keep="last")]


def ledger_coverage(db, segments, events, first, last, traded=None, prefixes=COMPANY_CASH_MARKS):
    """Exchange cash ex-date marks (ED/EJ for a company) and whether the ledger holds that distribution.

    A distribution matches a mark within four days, or further away (up to RECORD_DATE_REACH days) when
    the share has no trade from one date to the other: the adjustment then lands on the same session."""
    isins = tuple(segment["isin"] for segment in segments)
    placeholders = ",".join("?" for _ in isins)
    marks = sorted({pd.Timestamp(ex) for ex, kind in db.execute(f"""
        SELECT DISTINCT ex, kind FROM exdates WHERE isin IN ({placeholders}) AND ex BETWEEN ? AND ?""",
        (*isins, str(first.date()), str(last.date())))
        if any(token.startswith(prefixes) and token not in NON_CASH_MARKS for token in kind.split("+"))})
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


def coverage_anchor(marks, first):
    """The Monday after the last unmatched mark of the first year, else the Monday of ``first``'s week.

    From that week's close on, every exchange cash mark of the first year has a distribution; a later
    unmatched mark is reported, not used to move the start."""
    year = [mark for mark, matched in marks if not matched and mark < first + pd.Timedelta(days=366)]
    if year:
        return year[-1] + pd.Timedelta(days=7 - year[-1].weekday())
    return first - pd.Timedelta(days=first.weekday())


def day_in(stamp, rule):
    return pd.Timestamp(rule["start"]) < stamp <= pd.Timestamp(rule["end"])


def next_session(sessions, day):
    """The first exchange session after ``day`` (the ex-date of a last cum-right session)."""
    position = sessions.searchsorted(pd.Timestamp(day), side="right")
    return sessions[position] if position < len(sessions) else None


class HistoricalPrices:
    def __init__(self, path, registry, *, public=False, validate=True):
        self.path = Path(path)
        self.registry = (registry if isinstance(registry, dict)
                         else json.loads(Path(registry).read_text(encoding="utf-8")))
        self.rules = self.registry["assets"]
        if self.registry["version"] != VERSION:
            raise ValueError("Historical registry uses an unsupported version")
        if public and not self.registry.get("publication_evidence"):
            raise ValueError("Historical registry requires approval for public output")
        for ticker, rule in self.rules.items():
            self.check_rule(ticker, rule)
        with closing(read_only(self.path)) as db:
            self.check_db(db, public)
            self.sessions = pd.DatetimeIndex([row[0] for row in db.execute(
                "SELECT DISTINCT day FROM quotes ORDER BY day")])
            # Validate every reviewed series up front: a broken registry fails before any download.
            self.cache = {ticker: self.archived(db, ticker) for ticker in self.rules} if validate else {}

    @staticmethod
    def check_rule(ticker, rule):
        start, end, anchor = map(date.fromisoformat, (rule["start"], rule["end"], rule["anchor"]))
        lineage = rule.get("lineage") or []
        if not (ticker.endswith(".SA") and start <= end and anchor.weekday() == 0 and lineage and rule["review"]):
            raise ValueError(f"Invalid reviewed history for {ticker}")
        last = None
        for segment in lineage:
            first, stop = segment.get("from"), segment.get("until")
            if not (segment.get("ticker") and segment.get("isin")):
                raise ValueError(f"Lineage segment without identity for {ticker}")
            if last and (not first or first <= last):
                raise ValueError(f"Lineage segments must follow each other for {ticker}")
            if segment.get("conversion") and not segment.get("evidence"):
                raise ValueError(f"A lineage conversion needs evidence for {ticker}")
            last = stop or "9999-12-31"
        if last != "9999-12-31":
            raise ValueError(f"The last lineage segment of {ticker} must stay open")
        previous = start
        for first, stop in rule.get("yahoo_gaps", []):
            first, stop = date.fromisoformat(first), date.fromisoformat(stop)
            if not previous < first <= stop < end:
                raise ValueError(f"Invalid Yahoo gap for {ticker}")
            previous = stop
        for field in ("events", "share_events"):
            for day, event in rule.get(field, {}).items():
                if not event.get("evidence"):
                    raise ValueError(f"Corporate action without evidence for {ticker}: {day}")
        for day, event in rule.get("share_events", {}).items():
            if not float(event.get("shares", 0)) > 0:
                raise ValueError(f"Invalid share event for {ticker}: {day}")
        for day, evidence in rule.get("drop_events", {}).items():
            if not evidence:
                raise ValueError(f"Dropping a ledger event needs evidence for {ticker}: {day}")

    def check_db(self, db, public):
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise ValueError("Unsupported historical SQLite version")
        meta = dict(db.execute("SELECT key, value FROM metadata"))
        if meta.get("manifest_sha256") != self.registry["manifest_sha256"]:
            raise ValueError("Historical registry and archive versions differ")
        if public and meta.get("public") != "1":
            raise ValueError("Historical archive was not built for public output")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Historical SQLite failed its integrity check")

    def nominal(self, db, rule, start=None, end=None):
        """The lineage's nominal quotes, with each conversion as a share event."""
        start, end = start or rule["start"], end or rule["end"]
        frames, conversions, summary = [], {}, {"source_counts": {}, "conflicts": 0, "segments": []}
        for segment in rule["lineage"]:
            first = max(start, segment.get("from") or start)
            last = min(end, segment.get("until") or end)
            if first > last:
                continue
            daily, notes = select_quotes(db, segment["ticker"], segment["isin"], first, last)
            if segment.get("conversion") and frames and not daily.empty:
                conversions[str(daily.index[0].date())] = {
                    "shares": float(segment["conversion"]), "evidence": segment["evidence"],
                    "origin": "lineage"}
            frames.append(daily)
            summary["conflicts"] += notes["conflicts"]
            for source, count in notes["source_counts"].items():
                summary["source_counts"][source] = summary["source_counts"].get(source, 0) + count
            summary["segments"].append({"ticker": segment["ticker"], "isin": segment["isin"],
                                        "sessions": len(daily),
                                        "first": str(daily.index[0].date()) if len(daily) else None,
                                        "last": str(daily.index[-1].date()) if len(daily) else None})
        frames = [frame for frame in frames if not frame.empty]
        daily = pd.concat(frames).sort_index() if frames else select_quotes(db, "", "", start, end)[0]
        if daily.index.duplicated().any():
            raise ValueError("Lineage segments overlap")
        return daily, conversions, summary

    def ledger(self, db, rule, first=None, last=None):
        """Corporate actions grouped by ex-date.

        Cash comes from the B3 ledger (``b3_events``). Share events are the reviewed
        ``share_events``: B3 and Yahoo disagree often enough that each split, reverse split or
        bonus is confirmed against the nominal price before it enters the registry.
        ``events`` replaces an ex-date's cash and ``drop_events`` removes ledger cash.
        ``rights`` adds reviewed rights issues the ledger lacks, like B3's subscriptions.
        """
        events = {}
        for spec in rule.get("b3_events", []):
            rows = db.execute("""
                SELECT last_cum, value, prior_close, label FROM events
                WHERE kind = 'cash' AND root = ? AND type_stock = ? AND last_cum BETWEEN ? AND ?
            """, (spec["root"], spec["type"], spec.get("from", "0000"), spec.get("until", "9999"))).fetchall()
            multiplier = float(spec.get("multiplier", 1))
            for last_cum, value, prior_close, label in rows:
                ex = next_session(self.sessions, last_cum)
                if ex is None:
                    continue
                group = events.setdefault(str(ex.date()), {"cash": 0.0, "shares": 1.0, "items": []})
                group["cash"] += float(value) * multiplier
                group["items"].append(f"{label} {spec['root']} {spec['type']} {value:g}")
                group["last_cum"] = last_cum
                # A unit's distribution sums its classes; their reference closes are not the unit's.
                if prior_close and multiplier == 1 and not spec.get("unit"):
                    group.setdefault("prior_close", float(prior_close))
        for group in events.values():
            group["evidence"] = "B3 listed-company cash distributions: " + "; ".join(group.pop("items"))
            group["origin"] = "b3"
        for day in rule.get("drop_events", {}):
            events.pop(day, None)
        isins = tuple(segment["isin"] for segment in rule["lineage"])
        for last_cum, price, ratio, label, isin in db.execute(f"""
            SELECT DISTINCT last_cum, value, shares, label, isin FROM events
            WHERE kind = 'subscription' AND isin IN ({",".join("?" for _ in isins)})
        """, isins).fetchall():
            ex = next_session(self.sessions, last_cum)
            if price and ratio and (isin[6:10] == "CDAM" or isin[6:9] == "UNT"):
                # B3 sometimes gives a unit's rights as underlying shares per unit at the per-share price
                # (SANB11 2013: 2.97 shares per unit at R$ 0.1677): restate them per unit.
                per_share = [float(r) for v, r in db.execute("""
                    SELECT value, shares FROM events WHERE kind = 'subscription' AND last_cum = ?
                      AND isin LIKE ? AND isin != ? AND shares > 0""", (last_cum, isin[:6] + "%", isin))
                    if v and abs(float(v) / float(price) - 1) < 1e-6]
                if per_share and abs(float(ratio) / max(per_share) - 1) > 1e-6:
                    shares_per_unit = float(ratio) / max(per_share)
                    ratio, price = max(per_share), float(price) * shares_per_unit
            if ex is not None and price and ratio and day_in(ex, rule):
                group = events.setdefault(str(ex.date()), {"cash": 0.0, "origin": "b3"})
                group.setdefault("rights", []).append((float(ratio), float(price), f"B3 rights issue {label} {isin} "
                                                       f"{ratio:.2%} at R$ {price:g}"))
        for day, item in rule.get("rights", {}).items():
            if day_in(pd.Timestamp(day), rule):
                group = events.setdefault(day, {"cash": 0.0, "origin": "reviewed"})
                group.setdefault("rights", []).append((float(item["ratio"]), float(item["price"]),
                                                       "Reviewed rights issue: " + item["evidence"]))
        for day, event in rule.get("share_events", {}).items():
            group = events.setdefault(day, {"cash": 0.0, "origin": "reviewed"})
            group["shares"] = float(event["shares"])
            group["evidence"] = "; ".join(filter(None, [group.get("evidence"), event["evidence"]]))
        for day, event in rule.get("events", {}).items():
            # A reviewed entry replaces the date's cash and evidence; a reviewed share event stays.
            kept = {"shares": events[day]["shares"]} if events.get(day, {}).get("shares", 1) != 1 else {}
            events[day] = kept | dict(event) | {"origin": "reviewed"}
        if first is not None:
            events = {day: event for day, event in events.items() if first < pd.Timestamp(day) <= last}
        return events

    def archived(self, db: sqlite3.Connection, ticker):
        return self.archived_rule(db, self.rules[ticker], ticker)

    def archived_rule(self, db, rule, ticker="candidate"):
        """Nominal lineage adjusted on each ex-date; checks the anchor and forty observed weeks."""
        daily, conversions, summary = self.nominal(db, rule)
        if summary["conflicts"]:
            raise ValueError(f"{ticker} has unresolved archive conflicts")
        weeks = daily.index - pd.to_timedelta(daily.index.weekday, unit="D")
        if pd.Timestamp(rule["anchor"]) not in weeks or len(weeks[weeks >= rule["anchor"]].unique()) < 40:
            raise ValueError(f"{ticker} needs its approved anchor and forty observed weeks")
        events = self.ledger(db, rule, daily.index[0], daily.index[-1])
        for event in events.values():
            # B3's reference close stands in when the last cum-right session has no archived trade,
            # and on a split's ex-date, where B3 quotes both the close and the cash on the new basis.
            if (event.get("last_cum") and pd.Timestamp(event["last_cum"]) in daily.index
                    and event.get("shares", 1) == 1):
                event.pop("prior_close", None)
        for day, event in list(events.items()):
            # Rights below the cum-right close are worth their discount; others are not taken up.
            # The ratio applies to the position after a share event of the same ex-date (Itausa's
            # bonus and subscription of 2007-2009 and 2012): a holder of one old share subscribes
            # ratio * shares new ones.
            for ratio, price, text in event.pop("rights", []):
                position = daily.index.searchsorted(pd.Timestamp(day))
                held = event.get("shares", 1.0)
                if 0 < position and price < daily["Close"].iloc[position - 1] / held:
                    event["cash"] = event.get("cash", 0.0) - ratio * price * held
                    event["shares"] = held * (1 + ratio)
                    event["subscription"] = True
                    event["evidence"] = "; ".join(filter(None, [event.get("evidence"), text]))
            if not event.get("evidence"):
                events.pop(day)
        for day, event in conversions.items():
            if day in events:
                events[day] = events[day] | {"shares": events[day].get("shares", 1) * event["shares"],
                                             "evidence": f"{events[day]['evidence']}; {event['evidence']}"}
            else:
                events[day] = event
        summary["events"] = len(events)
        summary["rights_issues"] = sum(1 for event in events.values() if event.get("subscription"))
        # The nominal close is the price traded at the time (the predecessor's, before a conversion).
        summary["traded"] = daily["Close"].astype(float)
        return adjust_for_events(daily, events), summary

    def archive_identities(self, db, ticker):
        # Share, unit, fund and BDR classes: B3 reused some tickers for rights or debentures.
        return db.execute("""
            SELECT isin, min(day), max(day) FROM quotes
            WHERE ticker = ? AND isin <> '' AND market = ? AND currency = 'R$'
              AND substr(isin, 7, 3) IN ('ACN', 'CDA', 'UNT', 'CTF', 'BDR')
              AND trades > 0 AND quantity > 0 AND open > 0 AND high > 0 AND low > 0 AND close > 0
              AND high >= max(open, low, close) AND low <= min(open, high, close)
            GROUP BY isin
        """, (ticker.removesuffix(".SA"), STANDARD_LOT)).fetchall()

    def coverage(self, ticker):
        """First traded date of the reviewed lineage, or of the ticker's only archived identity."""
        rule = self.rules.get(ticker)
        with closing(read_only(self.path)) as db:
            if rule:
                daily, _, _ = self.nominal(db, rule, start="1900-01-01", end="9999-12-31")
                return (str(daily.index[0].date()), "") if len(daily) else (None, "No archived trade.")
            candidates = self.archive_identities(db, ticker)
        if len(candidates) == 1:
            return candidates[0][1], ""
        if candidates:
            return None, "Multiple instrument identities require review."
        return None, "No eligible archive trade for this instrument."

    def load(self, ticker, yahoo):
        rule = self.rules[ticker]
        if ticker not in self.cache:
            with closing(read_only(self.path)) as db:
                self.cache[ticker] = self.archived(db, ticker)
        archive, summary = self.cache[ticker]
        combined, review = join_yahoo(archive, yahoo, self.sessions, rule.get("yahoo_gaps", []),
                                      rule.get("reviewed_yahoo_differences"), summary.get("traded"))
        review.update(archive_start=str(archive.index[0].date()), archive_end=str(archive.index[-1].date()))
        return combined, rule, summary, review
