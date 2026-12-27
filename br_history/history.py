"""Select and adjust reviewed Brazilian daily histories for the drawdown generator."""

import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from br_history.archive import VERSION, read_only

OHLC = ["Open", "High", "Low", "Close"]
COLUMNS = [*OHLC, "Volume"]
OVERLAP = 60
MIN_COMMON = 20
TOLERANCE = 0.001


def traded_bars(frame):
    prices = frame[OHLC]
    valid = (
        np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1) &
        prices["High"].ge(prices[["Open", "Close", "Low"]].max(axis=1)) &
        prices["Low"].le(prices[["Open", "Close"]].min(axis=1)) &
        np.isfinite(frame["Volume"]) & frame["Volume"].gt(0)
    )
    return frame.loc[valid]


def select_quotes(db, ticker, isin, start, end, sources):
    """Select one identity and keep the evidence for exclusions and source choices."""
    raw = pd.read_sql_query("""
        SELECT day, source, market, open AS Open, high AS High, low AS Low,
               close AS Close, quantity AS Volume, trades, quote_unit
        FROM quotes
        WHERE ticker = ? AND isin = ? AND day BETWEEN ? AND ? AND currency = 'R$'
          AND market IN ('010', '')
    """, db, params=(ticker, isin, start, end), parse_dates=["day"])
    raw = raw.loc[raw.source.isin(sources)].drop_duplicates().copy()
    quote_unit = pd.to_numeric(raw["quote_unit"])
    bad_unit = raw["market"].eq("010") & ~quote_unit.gt(0)
    raw.loc[bad_unit, OHLC] = np.nan
    raw[OHLC] = raw[OHLC].div(quote_unit.fillna(1), axis=0)
    no_trade = raw["trades"].le(0) | raw["Volume"].le(0)
    valid = traded_bars(raw.loc[raw["trades"].gt(0)])
    within = valid.groupby(["day", "source"])[COLUMNS].nunique().gt(1).any(axis=1)
    qty_disagreement = valid.loc[valid.market.eq("010")].groupby("day")["Volume"].nunique().gt(1)
    across = valid.groupby("day")[OHLC].agg(["min", "max"])
    inconsistent = pd.Series(False, index=across.index)
    for field in OHLC:
        inconsistent |= ~np.isclose(across[field]["min"], across[field]["max"], rtol=1e-7, atol=1e-8)
    conflicts = set(within[within].index.get_level_values(0)) | set(inconsistent[inconsistent].index)
    selected = valid.loc[~valid.day.isin(conflicts)].copy()
    selected["priority"] = selected.source.map({source: n for n, source in enumerate(sources)})
    selected = selected.sort_values(["day", "priority"]).drop_duplicates("day").set_index("day")
    summary = {
        "source_counts": {key: int(value) for key, value in selected.source.value_counts().items()},
        "conflicts": len(conflicts), "no_trade": int(no_trade.sum()),
        "volume_disagreements": int(qty_disagreement.sum()),
        "invalid": int(len(raw) - no_trade.sum() - len(valid)),
    }
    return selected[COLUMNS], summary


def adjust_for_events(daily, events):
    """Use date-ex, cash per old share, and new shares per old share."""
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
        factor = (1 - cash / previous_close) / shares if shares > 0 else np.nan
        if not group.get("evidence") or cash < 0 or not np.isfinite(factor) or factor <= 0:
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
    delta = float((ratio / scale - 1).abs().max()) if scale else None
    return {"days": len(common), "scale": scale, "max_relative_difference": delta,
            "ok": len(common) >= MIN_COMMON and delta is not None and delta <= TOLERANCE}


def yahoo_daily(daily):
    if daily is None or daily.empty:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([]), dtype=float)
    index = pd.DatetimeIndex(daily.index).tz_localize(None).normalize()
    daily = daily.reindex(columns=COLUMNS).set_axis(index).sort_index()
    return traded_bars(daily.loc[~daily.index.duplicated(keep=False)])


def calibrate_archive(archive, daily):
    """Verify stable price scales within the overlapping daily observations."""
    yahoo = yahoo_daily(daily)
    paired = archive["Close"].to_frame("archive").join(yahoo["Close"].rename("yahoo"), how="inner")
    ratio = paired["yahoo"] / paired["archive"]
    groups = (ratio.pct_change().abs().gt(TOLERANCE) |
              ratio.index.to_series().diff().dt.days.gt(7)).cumsum()
    accepted = []
    for _, segment in ratio.groupby(groups):
        if len(segment) < MIN_COMMON:
            continue
        factor = float(segment.median())
        if (segment / factor - 1).abs().max() > TOLERANCE:
            continue
        verified = archive.loc[segment.index[0]:segment.index[-1]].copy()
        verified[OHLC] *= factor
        accepted.append(verified)
    if not accepted:
        return yahoo, 0
    verified = pd.concat(accepted).sort_index()
    merged = pd.concat([yahoo.loc[~yahoo.index.isin(verified.index)], verified]).sort_index()
    return merged, len(verified)


def join_yahoo(archive, daily, sessions, gaps=(), reviewed_differences=None):
    """Fill only registered intervals and extend the tail after validating each seam."""
    yahoo = yahoo_daily(daily)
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
    trailing = compare_overlap(archive, yahoo, sessions[sessions <= end][-OVERLAP:])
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


class HistoricalPrices:
    def __init__(self, path, registry, *, public=False):
        self.path = Path(path)
        self.registry = json.loads(Path(registry).read_text(encoding="utf-8"))
        self.rules = self.registry["assets"]
        self.discovery_sources = self.registry.get("discovery_sources", [])
        if self.registry["version"] != VERSION or not (self.rules or self.discovery_sources):
            raise ValueError("Historical registry is empty or uses an unsupported version")
        if public and not self.registry.get("publication_evidence"):
            raise ValueError("Historical registry requires approval for public output")
        for ticker, rule in self.rules.items():
            start, end, anchor = map(date.fromisoformat, (rule["start"], rule["end"], rule["anchor"]))
            if not (ticker.endswith(".SA") and start <= end and anchor.weekday() == 0 and
                    rule["sources"] and rule["isin"] and rule["review"]):
                raise ValueError(f"Invalid reviewed history for {ticker}")
            last = start
            for first, stop in rule.get("yahoo_gaps", []):
                first, stop = date.fromisoformat(first), date.fromisoformat(stop)
                if not last < first <= stop < end:
                    raise ValueError(f"Invalid Yahoo gap for {ticker}")
                last = stop
        with closing(read_only(self.path)) as db:
            self.check_db(db, public)
            self.sessions = pd.DatetimeIndex([row[0] for row in db.execute("""
                SELECT DISTINCT day FROM quotes ORDER BY day
            """)])
            for ticker in self.rules:
                if self.rules[ticker].get("method") != "calibrated":
                    self.archived(db, ticker)

    def discover(self, ticker, daily, anchor):
        """Use archival OHLC for new shares only where the identity and price scale are clear."""
        rule = self.rules.get(ticker, {})
        sources = rule.get("sources", self.discovery_sources)
        if not sources:
            return None, "No historical source is configured for this instrument."
        with closing(read_only(self.path)) as db:
            candidates = db.execute("""
                SELECT isin, min(day), max(day) FROM quotes
                WHERE ticker = ? AND isin <> '' AND market IN ('010', '')
                GROUP BY isin
            """, (ticker.removesuffix(".SA"),)).fetchall()
            if rule.get("isin"):
                candidates = [record for record in candidates if record[0] == rule["isin"]]
            if len(candidates) != 1:
                return None, "The quote archive has no unambiguous instrument match."
            isin, start, stop = candidates[0]
            archive, summary = select_quotes(db, ticker.removesuffix(".SA"), isin,
                                             rule.get("start", start), rule.get("end", stop), sources)
        if anchor:
            archive = archive.loc[anchor:]
        combined, count = calibrate_archive(archive, daily)
        if summary["conflicts"] or count < MIN_COMMON:
            return None, f"Archive scale verified for {count:,} of {len(archive):,} eligible sessions."
        note = (f"{isin} | {count:,} of {len(archive):,} archive sessions verified on overlapping daily prices. "
                "Yahoo supplies the remaining sessions.")
        return combined, note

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

    def archived(self, db: sqlite3.Connection, ticker):
        rule = self.rules[ticker]
        daily, summary = select_quotes(
            db, ticker.removesuffix(".SA"), rule["isin"], rule["start"], rule["end"], rule["sources"],
        )
        if summary["conflicts"]:
            raise ValueError(f"{ticker} has unresolved archive conflicts")
        weeks = daily.index - pd.to_timedelta(daily.index.weekday, unit="D")
        if pd.Timestamp(rule["anchor"]) not in weeks or len(weeks[weeks >= rule["anchor"]].unique()) < 40:
            raise ValueError(f"{ticker} needs its approved anchor and forty observed weeks")
        return adjust_for_events(daily, rule.get("events", {})), summary

    def load(self, ticker, yahoo):
        rule = self.rules[ticker]
        with closing(read_only(self.path)) as db:
            archive, summary = self.archived(db, ticker)
        combined, review = join_yahoo(archive, yahoo, self.sessions, rule.get("yahoo_gaps", []),
                                      rule.get("reviewed_yahoo_differences"))
        return combined, rule, summary, review
