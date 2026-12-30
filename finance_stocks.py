from __future__ import annotations

import os
import tempfile
import time
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd
import requests
import yfinance as yf
from ta.momentum import RSIIndicator


def configure_yfinance_cache() -> None:
    cache_dir_env = os.getenv("YFINANCE_CACHE_DIR")
    cache_root = Path(cache_dir_env or os.getenv("RUNNER_TEMP") or tempfile.gettempdir())
    cache_dir = cache_root if cache_dir_env else cache_root / "financial-monitor" / "yfinance"

    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        yf.set_tz_cache_location(str(cache_dir))
    except OSError as exc:
        print(f"[WARN] Nao foi possivel configurar cache do yfinance: {exc}")


configure_yfinance_cache()


# ==========================================================
# RSI / SINAIS
# ==========================================================
def round_half_up(n) -> int:
    return int(Decimal(str(n)).quantize(0, rounding=ROUND_HALF_UP))


def round_rsi_or_nan(n) -> float:
    """Round an RSI to an int, or return NaN when the series is too short.

    Assets with < 15 bars for a given interval yield a NaN RSI (Wilder needs
    window+1 points). Instead of crashing on ``int(NaN)``, we keep NaN so the
    asset can still render the interval it *does* have (e.g. CRCL has a valid
    weekly RSI but not enough months yet)."""
    if n is None or pd.isna(n):
        return float("nan")
    return float(round_half_up(n))


def _fmt_rsi(v) -> str:
    """Console/text-table RSI: integer string, or 'n/a' when missing."""
    return "n/a" if v is None or pd.isna(v) else str(int(v))


def _compute_rsi_row(df: pd.DataFrame, window: int) -> pd.Series:
    """Compute the RSI/peak/drawdown/volume snapshot from an already-fetched
    OHLCV DataFrame.

    Shared by the per-ticker fetch (:func:`calculate_rsi`) and the batched fetch
    (:func:`collect_rsi_data`) so both paths produce identical results given the
    same price data — the only difference between them is how the bars arrive.
    """
    df = df.dropna()
    if df.empty:
        raise ValueError("no price data returned")

    df = df.copy()
    df["RSI"] = RSIIndicator(close=df["Close"], window=window).rsi()

    peak_date = df["Close"].idxmax()
    peak_close = float(df.loc[peak_date, "Close"])
    current_close = float(df["Close"].iloc[-1])
    drawdown_pct = ((current_close / peak_close) - 1.0) * 100.0 if peak_close else 0.0

    df["Peak_Close"] = peak_close
    df["Peak_Date"] = peak_date
    df["Drawdown_Pct"] = drawdown_pct

    # Volume: última semana FECHADA vs média das 4 anteriores.
    # A última barra (iloc[-1]) pode ser a semana em andamento (parcial). Ela só
    # é considerada fechada a partir do sábado (>=5 dias após a segunda de
    # início do bar). Durante seg-sex usamos iloc[-2] (última semana completa);
    # no fim de semana usamos iloc[-1] (a semana que acabou de fechar), evitando
    # tanto ler uma semana parcial quanto ficar 1 semana atrasado no fim de semana.
    volume = df["Volume"] if "Volume" in df.columns else None
    if volume is not None and len(volume) >= 6:
        last_start = volume.index[-1].date()
        days_since_start = (datetime.now().date() - last_start).days
        idx = -1 if days_since_start >= 5 else -2
        vol_last = float(volume.iloc[idx])
        vol_prev4_mean = float(volume.iloc[idx - 4:idx].mean())
    else:
        vol_last = float("nan")
        vol_prev4_mean = float("nan")
    df["Vol_Last"] = vol_last
    df["Vol_Prev4Mean"] = vol_prev4_mean

    return df[[
        "Close", "RSI", "Peak_Close", "Peak_Date", "Drawdown_Pct",
        "Vol_Last", "Vol_Prev4Mean",
    ]].iloc[-1]


def yahoo_raw_daily(ticker_symbol: str, period: str, *, daily_attempts: int = 1) -> pd.DataFrame:
    """Yahoo's raw daily bars (split-adjusted, not dividend-adjusted) with dividends and splits."""
    for attempt in range(daily_attempts):
        try:
            raw = yf.Ticker(ticker_symbol).history(period=period, interval="1d", auto_adjust=False)
            raw = raw[raw["Close"].gt(0) & raw["Close"].lt(float("inf"))]
            if raw.empty:
                raise ValueError("no price data returned")
            return raw
        except Exception:
            if attempt + 1 == daily_attempts:
                raise
            time.sleep((attempt + 1) * 5)


def clean_raw_daily(raw: pd.DataFrame, keep: Optional[pd.Series] = None) -> tuple:
    """Drop ticks outside 0.5x-2x of the trailing 20-day median, and bars ``keep`` marks False.

    Returns the kept bars and Yahoo's dividends on them: one booked on a dropped bar moves to the next kept day."""
    median = raw["Close"].rolling(20, min_periods=1).median()
    ok = (raw["Close"] >= median * 0.5) & (raw["Close"] <= median * 2.0)
    if keep is not None:
        ok &= keep.reindex(raw.index, fill_value=False)
    cum_div = raw["Dividends"].cumsum()[ok]
    dividends = cum_div.diff().fillna(cum_div.iloc[0])
    return raw[ok], dividends


def rebuilt_adjusted_history(ticker_symbol: str, period: str, *, daily_attempts: int = 1) -> Dict[str, pd.DataFrame]:
    """Weekly and monthly OHLCV rebuilt from Yahoo's raw daily close + dividends.

    Only for assets flagged ``rebuild_adjusted``, whose Yahoo auto-adjusted
    series is broken. XPML11: three ticks quoted 100x too low in Jan/2026 fed
    the next ex-dividend factor (~0.14), dividing every earlier price by ~8.
    Dropping ticks outside 0.5x-2x of the trailing 20-day median and
    back-adjusting the raw close by each dividend reproduces Yahoo's adjusted
    close exactly on clean series. Bars mirror Yahoo's: weeks labelled on
    Monday, months on the 1st.
    """
    daily, dividends = clean_raw_daily(yahoo_raw_daily(ticker_symbol, period, daily_attempts=daily_attempts))

    step = (1.0 - dividends / daily["Close"].shift(1)).fillna(1.0)
    # Each ex-date factor applies to every bar strictly before it.
    factor = step[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    adjusted = daily[["Open", "High", "Low", "Close"]].mul(factor, axis=0)
    adjusted["Volume"] = daily["Volume"]

    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    weekly = adjusted.resample("W-MON", label="left", closed="left").agg(agg)
    monthly = adjusted.resample("MS").agg(agg)
    # The price traded at the time: Yahoo's raw close is split-adjusted, so undo later splits.
    splits = daily.get("Stock Splits", pd.Series(0.0, index=daily.index)).fillna(0.0).replace(0.0, 1.0)
    traded = daily["Close"] * (splits[::-1].cumprod()[::-1] / splits)
    return {
        "1d": adjusted,
        "1wk": weekly.dropna(subset=["Close"]),
        "1mo": monthly.dropna(subset=["Close"]),
        "traded": traded,
    }


# CoinMarketCap global metrics: the public API sells this history only on paid
# plans, so we use the unauthenticated endpoint behind coinmarketcap.com's own
# charts. It is undocumented; if it fails, the assets drop out of the run and
# the Data Contract reports them as missing.
CMC_GLOBAL_URL = "https://api.coinmarketcap.com/data-api/v3/global-metrics/quotes"
CMC_HEADERS = {"User-Agent": "financial-monitor/1.0"}
CMC_GLOBAL_START = "2013-04-28"
_CMC_MAX_DAYS = 2000  # the historical endpoint refuses more than 2200 points per call
ETH_LAUNCH = "2015-08-07"


def _cmc_get(path: str, params: Optional[Dict[str, object]] = None, retries: int = 3) -> dict:
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(f"{CMC_GLOBAL_URL}/{path}", params=params, headers=CMC_HEADERS, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            code = str((payload.get("status") or {}).get("error_code", "0"))
            if code != "0":
                raise RuntimeError(f"CoinMarketCap error {code}: {payload['status'].get('error_message')}")
            return payload["data"]
        except Exception as exc:
            if attempt == retries:
                raise
            print(f"[WARN] CoinMarketCap {path} attempt {attempt}/{retries}: {exc}")
            time.sleep(attempt * 5)
    raise RuntimeError("unreachable")


def _cmc_point(stamp: pd.Timestamp, dominance: dict, quote: dict) -> Dict[str, object]:
    return {
        "date": stamp,
        "total": float(quote["totalMarketCap"]),
        "btc_dom": float(dominance.get("btcDominance") or 0.0),
        "eth_dom": float(dominance.get("ethDominance") or 0.0),
        "volume": float(quote.get("totalVolume24H") or 0.0),
        "alt_volume": float(quote.get("altcoinVolume24H") or 0.0),
    }


@lru_cache(maxsize=1)
def _cmc_global_daily() -> pd.DataFrame:
    """Daily total crypto market cap, BTC and ETH caps, and 24h volumes.

    CoinMarketCap snapshots each day at 00:00 UTC, so a point is the close of
    the previous UTC day and is dated one day back. The latest live quote is
    added as the in-progress day, with no volume so a week is never counted
    twice. Cached so the RSI and drawdown steps share one download per run.

    CoinMarketCap only reports ETH dominance from Oct/2020 and reports a BTC
    dominance of 0 on a few days, so the BTC and ETH caps come from
    CoinMetrics (they match CoinMarketCap's within 0.3% where both exist).
    CoinMarketCap's dominance fills the days CoinMetrics has not published
    yet, and the whole series if CoinMetrics is unavailable.
    """
    start = pd.Timestamp(CMC_GLOBAL_START, tz="UTC")
    end = pd.Timestamp.now(tz="UTC")
    rows = []
    while start < end:
        stop = min(start + pd.Timedelta(days=_CMC_MAX_DAYS), end)
        data = _cmc_get("historical", {
            "format": "chart", "interval": "1d",
            "timeStart": int(start.timestamp()), "timeEnd": int(stop.timestamp()),
        })
        for item in data.get("quotes") or []:
            stamp = pd.Timestamp(item["timestamp"]).tz_convert(None).normalize() - pd.Timedelta(days=1)
            rows.append(_cmc_point(stamp, item, item["quote"][0]))
        start = stop
    if not rows:
        raise ValueError("CoinMarketCap returned no global metrics")
    daily = pd.DataFrame(rows).drop_duplicates("date", keep="last").set_index("date").sort_index()

    try:
        live = _cmc_get("latest")
        quote = live["quotes"][0] if isinstance(live.get("quotes"), list) else live["quote"]
        stamp = pd.Timestamp(quote["last_updated"]).tz_convert(None).normalize()
        if stamp > daily.index[-1]:
            point = _cmc_point(stamp, live, quote)
            point.update(volume=float("nan"), alt_volume=float("nan"))
            daily.loc[stamp] = pd.Series(point).drop("date")
    except Exception as exc:  # the history alone is still usable
        print(f"[WARN] CoinMarketCap latest quote: {exc}")

    daily["btc_cap"] = float("nan")
    daily["eth_cap"] = float("nan")
    daily.attrs["source"] = "CoinMarketCap"
    try:
        from onchain import coinmetrics_asset_metric_rows

        for asset in ("btc", "eth"):
            rows = coinmetrics_asset_metric_rows(asset, "CapMrktCurUSD")
            caps = pd.Series({
                pd.Timestamp(r["time"]).tz_convert(None).normalize(): float(r["CapMrktCurUSD"])
                for r in rows if r.get("CapMrktCurUSD")
            })
            daily[f"{asset}_cap"] = caps.reindex(daily.index)
        daily.attrs["source"] = "CoinMarketCap + CoinMetrics"
    except Exception as exc:
        print(f"[WARN] CoinMetrics BTC/ETH caps, using CoinMarketCap dominance: {exc}")
    btc_dom = daily["btc_dom"].where(daily["btc_dom"] > 0)
    eth_dom = daily["eth_dom"].where((daily["eth_dom"] > 0) | (daily.index < pd.Timestamp(ETH_LAUNCH)))
    daily["btc_cap"] = daily["btc_cap"].fillna(daily["total"] * btc_dom / 100.0)
    daily["eth_cap"] = daily["eth_cap"].fillna(daily["total"] * eth_dom / 100.0)
    return daily


def cmc_global_source() -> str:
    """Source label for the cmc_global series of this run."""
    return str(_cmc_global_daily().attrs.get("source", "CoinMarketCap"))


def cmc_global_history(metric: str) -> Dict[str, pd.DataFrame]:
    """Daily closes ("1d") and weekly and monthly bars, in US$ billions, for a TradingView-style market-cap index.

    ``total2`` is the whole crypto market minus BTC; ``total3`` also removes
    ETH. Bars are built from daily closes (High/Low are the highest and lowest
    daily close) and labelled like Yahoo's: weeks on Monday, months on the 1st.
    TOTAL3 has no volume of its own, so its bars carry none.
    """
    daily = _cmc_global_daily()
    if metric == "total2":
        cap = daily["total"] - daily["btc_cap"]
        volume = daily["alt_volume"]
    elif metric == "total3":
        cap = daily["total"] - daily["btc_cap"] - daily["eth_cap"]
        volume = None
    else:
        raise ValueError(f"unknown CoinMarketCap metric {metric!r}")
    # Days without a BTC/ETH cap are dropped; after a long hole (ETH before
    # Oct/2020 when CoinMetrics is down) the series restarts past it.
    cap = cap.dropna() / 1e9
    holes = cap.index.to_series().diff() > pd.Timedelta(days=30)
    if holes.any():
        cap = cap[cap.index >= holes[holes].index[-1]]
    if cap.empty:
        raise ValueError(f"no {metric} history")
    bars = pd.DataFrame({"Open": cap, "High": cap, "Low": cap, "Close": cap})
    agg = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    if volume is not None:
        bars["Volume"] = volume / 1e9
        agg["Volume"] = "sum"
    weekly = bars.resample("W-MON", label="left", closed="left").agg(agg).dropna(subset=["Close"])
    weekly.attrs["last_session"] = (
        bars.index.to_series().resample("W-MON", label="left", closed="left").last().dropna().to_dict()
    )
    monthly = bars.resample("MS").agg(agg)
    return {
        "1d": cap,
        "1wk": weekly,
        "1mo": monthly.dropna(subset=["Close"]),
    }


def _last_years(df: pd.DataFrame, years: int) -> pd.DataFrame:
    """Mirror Yahoo's ``period="5y"`` on a longer series."""
    return df[df.index >= df.index[-1] - pd.DateOffset(years=years)]


def fix_price_history(df: Optional[pd.DataFrame], asset: Optional[Dict[str, object]], *,
                      monday_weeks: bool = False) -> Optional[pd.DataFrame]:
    """Apply an asset's manual fixes for Yahoo series that change scale without adjustment.

    ``ratio_breaks`` maps a break day to a factor: every bar that ends on or
    before that day has its OHLC multiplied by the factor and its volume divided
    by it (a bar ends where the next one starts, so a monthly bar that straddles
    the break keeps Yahoo's post-break close). ``history_start`` drops older bars
    whose prices are unreliable. Works on daily, weekly and monthly bars alike.
    """
    if df is None or df.empty or not asset:
        return df
    breaks = asset.get("ratio_breaks") or {}
    start = asset.get("history_start")
    if not breaks and not start:
        return df
    df = df.copy()
    idx = df.index.tz_localize(None) if getattr(df.index, "tz", None) is not None else df.index
    # The anchored drawdown series knows the end of each Monday week even if
    # that week is the last in a snapshot or followed by missing observations.
    ends = (pd.Series(idx - pd.to_timedelta(idx.weekday, unit="D") + pd.Timedelta(weeks=1), index=df.index)
            if monday_weeks else pd.Series(idx, index=df.index).shift(-1))
    prices = [c for c in ("Open", "High", "Low", "Close") if c in df.columns]
    for day, factor in breaks.items():
        before = (ends <= pd.Timestamp(day)).to_numpy()
        df.loc[before, prices] = df.loc[before, prices] * float(factor)
        if "Volume" in df.columns:
            df.loc[before, "Volume"] = df.loc[before, "Volume"] / float(factor)
    if start:
        df = df[idx >= pd.Timestamp(start)]
    return df


def calculate_rsi(ticker_symbol: str, interval: str, window: int, period: str,
                  asset: Optional[Dict[str, object]] = None) -> pd.Series:
    """Fetch one ticker's history (single HTTP request) and compute its snapshot."""
    df = yf.Ticker(ticker_symbol).history(interval=interval, period=period)
    return _compute_rsi_row(fix_price_history(df, asset), window)


def _download_batch(
    tickers: List[str],
    interval: str,
    period: str,
    chunk_size: int = 40,
    retries: int = 3,
    *,
    timeout: float = 10.0,
    actions: bool = False,
) -> Dict[str, pd.DataFrame]:
    """Bulk-download OHLCV for many tickers — one HTTP batch per chunk instead of
    one request per ticker.

    Returns ``{ticker: DataFrame}``. Tickers that come back empty are simply
    omitted from the dict so the caller can fall back to a single-ticker fetch
    (that fallback is what keeps assets from silently disappearing when Yahoo
    throttles a batch).
    """
    out: Dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), chunk_size):
        chunk = tickers[i:i + chunk_size]
        data = None
        for attempt in range(1, retries + 1):
            try:
                data = yf.download(
                    chunk, interval=interval, period=period, group_by="ticker",
                    auto_adjust=True, actions=actions, threads=True, progress=False, timeout=timeout,
                )
                if data is not None and not data.empty:
                    break
            except Exception as exc:  # network / parsing hiccup on the whole chunk
                print(f"[WARN] batch {interval} chunk {i // chunk_size + 1} "
                      f"attempt {attempt}/{retries}: {exc}")
            if attempt < retries:
                time.sleep(attempt * 5)

        if data is None or data.empty:
            continue

        multi = isinstance(data.columns, pd.MultiIndex)
        for tk in chunk:
            try:
                sub = data[tk] if multi else data
                sub = sub.dropna(how="all")
                if not sub.empty and "Close" in sub.columns and sub["Close"].notna().any():
                    out[tk] = sub
            except (KeyError, IndexError):
                pass  # ticker absent from this batch → caller will single-fetch it
    return out


def get_signal(
    rsi_weekly: float,
    rsi_monthly: float,
    buy_threshold: int,
    sell_threshold: int,
    ultra_threshold: int,
    buy_mensal: Optional[int] = None,
) -> str:
    # Per-asset monthly gate: when `buy_mensal` is set, a weekly reading inside
    # the buy zone only counts as a buy if the monthly RSI confirms it
    # (monthly <= buy_mensal). A NaN monthly compares False -> blocked, since
    # the rule requires the confirmation. Assets without the parameter keep the
    # original weekly-only behavior.
    if (
        buy_mensal is not None
        and rsi_weekly <= buy_threshold
        and not rsi_monthly <= buy_mensal
    ):
        return "Neutral"
    if rsi_weekly <= buy_threshold and rsi_monthly <= ultra_threshold:
        return "UltraBuy"
    if rsi_weekly <= buy_threshold:
        return "Buy"
    if rsi_weekly >= sell_threshold:
        return "Sell"
    return "Neutral"


def get_signal_emoji(signal: str) -> str:
    return {"UltraBuy": "🟢🟢", "Buy": "🟢", "Neutral": "🔵", "Sell": "🔴"}.get(signal, "⚪")


# ==========================================================
# TABELAS (Web + Mobile)
# ==========================================================
def _mk_table(df: pd.DataFrame) -> str:
    header = f"{'TICK':<8} {'NAME':<12} {'CLOSE':>9} {'RSIw':>5} {'RSIm':>5}"
    sep = "-" * len(header)
    lines = [header, sep]

    for _, r in df.iterrows():
        tick = str(r["Ticker"])[:8].ljust(8)
        name = str(r.get("Name", ""))[:12].ljust(12)
        close = f"{float(r['Weekly_Close']):.2f}".rjust(9)
        rsiw = _fmt_rsi(r["Weekly_RSI"]).rjust(5)
        rsim = _fmt_rsi(r["Monthly_RSI"]).rjust(5)
        lines.append(f"{tick} {name} {close} {rsiw} {rsim}")

    return "```\n" + "\n".join(lines) + "\n```"


def _mk_table_compact(df: pd.DataFrame) -> str:
    header = f"{'TICK':<7} {'NAME':<9} {'CLOSE':>9} {'RSIw':>5} {'RSIm':>5}"
    sep = "-" * len(header)
    lines = [header, sep]

    for _, r in df.iterrows():
        tick = str(r["Ticker"])[:7].ljust(7)
        name = str(r.get("Name", ""))[:9].ljust(9)

        close_txt = f"{float(r['Weekly_Close']):.2f}"
        close_txt = close_txt[:9].rjust(9)

        rsiw = _fmt_rsi(r["Weekly_RSI"]).rjust(5)
        rsim = _fmt_rsi(r["Monthly_RSI"]).rjust(5)

        lines.append(f"{tick} {name} {close_txt} {rsiw} {rsim}")

    return "```\n" + "\n".join(lines) + "\n```"


def _mk_table_indices(df: pd.DataFrame) -> str:
    header = f"{'TICK':<6} {'NAME':<12} {'CLOSE':>8} {'W':>3} {'M':>3} {'SIG':<6}"
    sep = "-" * len(header)
    lines = [header, sep]

    sig_map = {
        "UltraBuy": "🟢 UBuy",
        "Buy": "🟢 Buy ",
        "Neutral": "🔵 Neut",
        "Sell": "🔴 Sell",
    }

    for _, r in df.iterrows():
        tick = str(r["Ticker"])[:6].ljust(6)
        name = str(r.get("Name", ""))[:12].ljust(12)

        close = f"{float(r['Weekly_Close']):.0f}".rjust(8)
        w = _fmt_rsi(r["Weekly_RSI"]).rjust(3)
        m = _fmt_rsi(r["Monthly_RSI"]).rjust(3)

        sig = sig_map.get(str(r.get("Signal", "")), "      ")
        sig = sig[:6].ljust(6)

        lines.append(f"{tick} {name} {close} {w} {m} {sig}")

    return "```\n" + "\n".join(lines) + "\n```"


# ==========================================================
# GRUPOS / ORDEM
# ==========================================================
INDEX_NAMES_ORDER = ["Ibovespa", "S&P 500", "Nasdaq 100", "Dow Jones", "DAX", "PHLX Semis"]
INDEX_NAME_SET = set(INDEX_NAMES_ORDER)

GROUP_ORDER = ["Indices", "Cripto", "EUA", "ETF", "Commodities", "Brasil", "Moeda"]


# ==========================================================
# FORMATAÇÃO DA MENSAGEM (NOVO LAYOUT POR MERCADO)
# ==========================================================
def _format_section(df_section: pd.DataFrame, title: str) -> List[str]:
    """Monta uma seção inteira (título + blocos Ultra/Buy/Neutral/Sell) já ordenados."""
    if df_section.empty:
        return []

    parts: List[str] = []
    parts.append("")
    parts.append(f"*{title} ({len(df_section)})*")

    ordem = ["UltraBuy", "Buy", "Neutral", "Sell"]
    cols = ["Ticker", "Name", "Weekly_Close", "Weekly_RSI", "Monthly_RSI"]

    for sig in ordem:
        sub = df_section[df_section["Signal"] == sig].copy()
        if sub.empty:
            continue

        # Ordenação inteligente por tipo de sinal
        if sig in ["UltraBuy", "Buy"]:
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[True, True])
        elif sig == "Sell":
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[False, False])
        else:
            sub = sub.sort_values(["Weekly_RSI", "Monthly_RSI"], ascending=[True, True])

        parts.append("")
        parts.append(f"*{get_signal_emoji(sig)} {sig} ({len(sub)})*")

        use_compact = (sig == "Buy") or (sub["Weekly_Close"].max() >= 10000)
        parts.append(_mk_table_compact(sub[cols]) if use_compact else _mk_table(sub[cols]))

    return parts


def formatar_mensagem(df_sorted: pd.DataFrame) -> str:
    now = datetime.now().strftime("%d/%m/%Y %H:%M")
    counts: Dict[str, int] = df_sorted["Signal"].value_counts().to_dict()

    def c(sig: str) -> int:
        return int(counts.get(sig, 0))

    msg: List[str] = []
    msg.append(f"*📊 RSI Monitor — {now}*")
    msg.append(
        f"UltraBuy: *{c('UltraBuy')}* | Buy: *{c('Buy')}* | Neutral: *{c('Neutral')}* | Sell: *{c('Sell')}*"
    )

    # ======================================================
    # 1) ÍNDICES (sempre primeiro, com tabela própria)
    # ======================================================
    indices = df_sorted[df_sorted["Name"].isin(INDEX_NAME_SET)].copy()
    if not indices.empty:
        indices["__ord"] = indices["Name"].map({n: i for i, n in enumerate(INDEX_NAMES_ORDER)})
        indices = indices.sort_values("__ord").drop(columns="__ord")

        msg.append("")
        msg.append(f"*📌 Indices ({len(indices)})*")

        counts_idx = indices["Signal"].value_counts().to_dict()
        legenda = (
            f"{get_signal_emoji('UltraBuy')} UltraBuy:{counts_idx.get('UltraBuy',0)}  "
            f"{get_signal_emoji('Buy')} Buy:{counts_idx.get('Buy',0)}  "
            f"{get_signal_emoji('Neutral')} Neutral:{counts_idx.get('Neutral',0)}  "
            f"{get_signal_emoji('Sell')} Sell:{counts_idx.get('Sell',0)}"
        )
        msg.append(legenda)
        msg.append(_mk_table_indices(indices[["Ticker", "Name", "Weekly_Close", "Weekly_RSI", "Monthly_RSI", "Signal"]]))

    # ======================================================
    # 2) NOVO LAYOUT: EUA x BRASIL (mesma mensagem)
    # ======================================================
    df_rest = df_sorted[~df_sorted["Name"].isin(INDEX_NAME_SET)].copy()

    # garante que "setor" existe
    if "Setor" not in df_rest.columns:
        df_rest["Setor"] = ""

    for grupo in GROUP_ORDER:
        sub = df_rest[df_rest["Setor"] == grupo].copy()
        if sub.empty:
            continue

        # títulos bonitos
        title_map = {
            "Cripto": "🪙 Cripto",
            "EUA": "🇺🇸 Mercado Americano",
            "ETF": "🧺 ETFs",
            "Brasil": "🇧🇷 Brasil",
            "Moeda": "💱 Moedas",
            "Indices": "📌 Indices",  # não deve cair aqui (já foi tratado)
        }
        msg.extend(_format_section(sub, title_map.get(grupo, grupo)))

    return "\n".join(msg)


# ==========================================================
# ASSETS
# ==========================================================
# favorite="s": boas empresas para monitorar de perto.
# hold="s": empresas lucrativas e perenes, para comprar e manter no longo prazo.
# Omitir o campo ou usar "n" para os demais.
assets = [
    # Índices
    {"ticker": "^BVSP", "name": "Ibovespa", "buy": 35, "sell": 70, "ultra": 42, "setor": "Indices", "favorite": "s", "hold": "s"},
    {"ticker": "^GSPC", "name": "S&P 500", "buy": 35, "sell": 70, "ultra": 40, "setor": "Indices", "favorite": "s", "hold": "s"},
    {"ticker": "^NDX", "name": "Nasdaq 100", "buy": 35, "sell": 70, "ultra": 40, "setor": "Indices", "favorite": "s", "hold": "s"},
    {"ticker": "^DJI", "name": "Dow Jones", "buy": 35, "sell": 70, "ultra": 40, "setor": "Indices"},
    {"ticker": "^GDAXI", "name": "DAX", "buy": 35, "sell": 70, "ultra": 40, "setor": "Indices"},
    {"ticker": "^SOX", "name": "PHLX Semis", "buy": 35, "sell": 70, "ultra": 40, "setor": "Indices"},

    # Cripto
    {"ticker": "BTC-USD", "name": "Bitcoin", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "ETH-USD", "name": "Ethereum", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "SOL-USD", "name": "Solana", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "AAVE-USD", "name": "Aave", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "UNI7083-USD", "display_ticker": "UNI", "name": "Uniswap", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "LINK-USD", "name": "Chainlink", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    {"ticker": "HYPE32196-USD", "display_ticker": "HYPE", "name": "Hyperliquid", "buy": 30, "sell": 70, "ultra": 45, "setor": "Cripto"},
    # TOTAL2/TOTAL3 (mercado cripto sem BTC / sem BTC e ETH), como os CRYPTOCAP da TradingView,
    # em US$ bilhões: total do CoinMarketCap menos as caps do CoinMetrics (cmc_global_history).
    # O CoinMarketCap soma todas as moedas, então fica ~3,5% acima da TradingView. Antes de 2015
    # o BTC era >85% do mercado e a subtração amplifica o descompasso entre as fontes (erro
    # mediano de 42% em 2013, 4% em 2014, ~1% depois); history_start descarta esse trecho.
    {"ticker": "TOTAL2", "name": "Altcoins", "buy": 35, "sell": 70, "ultra": 45, "setor": "Cripto",
     "cmc_global": "total2", "history_start": "2015-01-01"},
    {"ticker": "TOTAL3", "name": "Altcoins ex-ETH", "buy": 35, "sell": 70, "ultra": 45, "setor": "Cripto",
     "cmc_global": "total3", "history_start": "2015-01-01"},

    # EUA
    {"ticker": "AMZN", "name": "Amazon", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "GOOGL", "name": "Google", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "AAPL", "name": "Apple", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "MSFT", "name": "Microsoft", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "TSLA", "name": "Tesla", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s"},
    {"ticker": "MSTR", "name": "Strategy", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "TM", "name": "Toyota", "buy": 25, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    {"ticker": "BLK", "name": "BlackRock", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "JPM", "name": "JP Morgan", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "CAT", "name": "Caterpillar", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "V", "name": "Visa", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "MA", "name": "Mastercard", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "SPGI", "name": "S&P Global", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "MCO", "name": "Moody's", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "LIN", "name": "Linde", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Materials", "favorite": "s", "hold": "s"},
    {"ticker": "UNH", "name": "UnitedHealth", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare"},
    {"ticker": "NVDA", "name": "Nvidia", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s"},
    {"ticker": "AVGO", "name": "Broadcom", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "META", "name": "Meta", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "BRK-B", "name": "Berkshire", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s"},
    {"ticker": "COST", "name": "Costco", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "WMT", "name": "Walmart", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s"},
    {"ticker": "LLY", "name": "Eli Lilly", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare", "favorite": "s"},
    {"ticker": "XOM", "name": "Exxon", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Energy", "favorite": "s", "hold": "s"},
    {"ticker": "AMD", "name": "AMD", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "INTC", "name": "Intel", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "MU", "name": "Micron", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "ORCL", "name": "Oracle", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "SAP", "name": "SAP", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "NOW", "name": "ServiceNow", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "PANW", "name": "Palo Alto", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "AMAT", "name": "Applied Mat", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "TSM", "name": "TSMC", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "ASML", "name": "ASML", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "SMH", "name": "Semis ETF", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "PLTR", "name": "Palantir", "buy": 35, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s"},
    {"ticker": "APP", "name": "AppLovin", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "NFLX", "name": "Netflix", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Telecom & Media"},
    {"ticker": "ANET", "name": "Arista", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s"},
    {"ticker": "KLAC", "name": "KLA", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "LRCX", "name": "Lam Research", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s", "hold": "s"},
    {"ticker": "QCOM", "name": "Qualcomm", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "NU", "name": "Nubank", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "HD", "name": "Home Depot", "buy": 35, "sell": 70, "ultra": 45, "setor": "EUA", "industria": "Consumer", "favorite": "s"},
    {"ticker": "JNJ", "name": "J&J", "buy": 35, "sell": 70, "ultra": 45, "setor": "EUA", "industria": "Healthcare", "favorite": "s"},
    {"ticker": "PG", "name": "P&G", "buy": 35, "sell": 70, "ultra": 45, "setor": "EUA", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "ADBE", "name": "Adobe", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "UNP", "name": "Union Pacific", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s", "hold": "s"},
    {"ticker": "MELI", "name": "MercadoLibre", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    {"ticker": "DDOG", "name": "Datadog", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "CRWV", "name": "CoreWeave", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "GEV", "name": "GE Vernova", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "VRT", "name": "Vertiv", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "RKLB", "name": "Rocket Lab", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "ASTS", "name": "AST SpaceMobile", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Telecom & Media"},
    {"ticker": "HOOD", "name": "Robinhood", "buy": 35, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "COIN", "name": "Coinbase", "buy": 35, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "CRCL", "name": "Circle", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "MRVL", "name": "Marvell", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "CDNS", "name": "Cadence", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "VST", "name": "Vistra", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Utilities"},
    {"ticker": "CEG", "name": "Constellation", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Utilities"},
    {"ticker": "OKLO", "name": "Oklo", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Utilities"},
    {"ticker": "CCJ", "name": "Cameco", "buy": 30, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Energy"},
    {"ticker": "LEU", "name": "Centrus Energy", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Energy"},
    {"ticker": "XE", "name": "X-Energy", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "PL", "name": "Planet Labs", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "SPCX", "name": "SpaceX", "buy": 30, "sell": 75, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "CRWD", "name": "CrowdStrike", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s", "hold": "s"},
    {"ticker": "ETN", "name": "Eaton", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    # Compositoras de longo prazo (CAGR 20a acima do S&P e pior janela de 10 anos positiva)
    {"ticker": "TDG", "name": "TransDigm", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "ODFL", "name": "Old Dominion", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "APH", "name": "Amphenol", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s"},
    {"ticker": "HEI", "name": "Heico", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "ORLY", "name": "O'Reilly", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "ISRG", "name": "Intuitive Surgical", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare", "favorite": "s", "hold": "s"},
    {"ticker": "IDXX", "name": "IDEXX", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare", "favorite": "s"},
    {"ticker": "MNST", "name": "Monster Beverage", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    {"ticker": "AME", "name": "Ametek", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "VRSN", "name": "VeriSign", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    # Bateram o S&P em 100% das janelas móveis de 10 anos (retorno total, estudo 19/12/2026)
    {"ticker": "MPWR", "name": "Monolithic Power", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors"},
    {"ticker": "TPL", "name": "Texas Pacific Land", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Energy"},
    {"ticker": "WST", "name": "West Pharmaceutical", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare"},
    {"ticker": "RBC", "name": "RBC Bearings", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "TDY", "name": "Teledyne", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "TXRH", "name": "Texas Roadhouse", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    # Posições da Berkshire (13F 30/09/2026) que bateram o S&P no longo prazo
    {"ticker": "CB", "name": "Chubb", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s"},
    {"ticker": "AXP", "name": "American Express", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    {"ticker": "ADP", "name": "ADP", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "CTAS", "name": "Cintas", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s"},
    {"ticker": "FAST", "name": "Fastenal", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s", "hold": "s"},
    {"ticker": "KO", "name": "Coca-Cola", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s"},
    {"ticker": "WM", "name": "Waste Management", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials", "favorite": "s", "hold": "s"},
    # Bateram o S&P em 79-97% das janelas de 10 anos (CAGR histórico 13-20%).
    # INTU e ACN entraram em queda forte em 2026 pelo medo de a IA canibalizar software e consultoria.
    {"ticker": "TJX", "name": "TJX Companies", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s"},
    {"ticker": "ROST", "name": "Ross Stores", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    {"ticker": "PGR", "name": "Progressive", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s"},
    {"ticker": "CME", "name": "CME Group", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s"},
    {"ticker": "NEE", "name": "NextEra Energy", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Utilities"},
    {"ticker": "INTU", "name": "Intuit", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "ACN", "name": "Accenture", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "FTNT", "name": "Fortinet", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology", "favorite": "s"},
    {"ticker": "SNDK", "name": "SanDisk", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Technology"},
    {"ticker": "PH", "name": "Parker-Hannifin", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Industrials"},
    {"ticker": "MSCI", "name": "MSCI", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "IBKR", "name": "Interactive Brokers", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Financials"},
    # BKNG: o histórico desde 1999 inclui a queda da Priceline na bolha pontocom (-99,2% até 2003);
    # é preço real. O desdobramento 25:1 de 06/04/2026 já vem ajustado no Yahoo.
    {"ticker": "BKNG", "name": "Booking Holdings", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer"},
    # Perenes de alta qualidade com CAGR de 20 anos acima do S&P (revisão de 21/12/2026)
    {"ticker": "TMO", "name": "Thermo Fisher", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Healthcare", "favorite": "s"},
    {"ticker": "TXN", "name": "Texas Instruments", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Semiconductors", "favorite": "s"},
    {"ticker": "MCD", "name": "McDonald's", "buy": 35, "sell": 70, "ultra": 40, "setor": "EUA", "industria": "Consumer", "favorite": "s", "hold": "s"},

    # ETFs
    {"ticker": "XBI", "name": "Biotech ETF", "buy": 32, "sell": 70, "ultra": 40, "setor": "ETF"},
    {"ticker": "SPY", "name": "S&P 500 ETF", "buy": 30, "sell": 70, "ultra": 40, "setor": "ETF"},
    {"ticker": "QQQ", "name": "Nasdaq 100 ETF", "buy": 30, "sell": 70, "ultra": 40, "setor": "ETF"},
    {"ticker": "IWM", "name": "Russell 2000 ETF", "buy": 30, "sell": 70, "ultra": 40, "setor": "ETF"},
    {"ticker": "TLT", "name": "20+ Year Treasury ETF", "buy": 30, "sell": 70, "ultra": 40, "setor": "ETF"},
    {"ticker": "EWZ", "name": "Brazil ETF", "buy": 30, "sell": 70, "ultra": 40, "setor": "ETF", "favorite": "s", "hold": "s"},
    {"ticker": "SOXX", "name": "iShares Semis", "buy": 35, "sell": 70, "ultra": 40, "setor": "ETF"},
    # --- Commodities (metais, energia e agrícolas) ---
    {"ticker": "GLD", "name": "Gold", "buy": 35, "sell": 70, "ultra": 45, "setor": "Commodities"},
    {"ticker": "SLV", "name": "Silver", "buy": 32, "sell": 70, "ultra": 40, "setor": "Commodities"},
    {"ticker": "CPER", "name": "Copper", "buy": 35, "sell": 70, "ultra": 45, "setor": "Commodities"},
    {"ticker": "CL=F", "name": "WTI Oil", "buy": 32, "sell": 70, "ultra": 40, "setor": "Commodities"},
    {"ticker": "WEAT", "name": "Wheat", "buy": 32, "sell": 70, "ultra": 40, "setor": "Commodities"},
    {"ticker": "SOYB", "name": "Soybean", "buy": 32, "sell": 70, "ultra": 40, "setor": "Commodities"},


    # Moeda
    {"ticker": "BRL=X", "name": "Dolar", "buy": 32, "sell": 70, "ultra": 45, "setor": "Moeda"},
    {"ticker": "DX-Y.NYB", "display_ticker": "DXY", "name": "Dollar Index", "buy": 32, "sell": 70, "ultra": 45, "setor": "Moeda"},

    # Brasil
    {"ticker": "ABEV3.SA", "name": "Ambev", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "LREN3.SA", "name": "Lojas Renner", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer", "favorite": "s"},
    {"ticker": "GRND3.SA", "name": "Grendene", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer", "favorite": "s"},
    # VULC3: antes de 13/06/2007 o Yahoo traz preços quebrados (808 a 113.216 e um grupamento
    # 0,01 sem ajuste coerente); a série só faz sentido a partir do primeiro negócio seguinte.
    {"ticker": "VULC3.SA", "name": "Vulcabras", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer",
     "history_start": "2007-06-15", "favorite": "s"},
    # CGRA4: as duas primeiras semanas do Yahoo (03 e 10/01/2000) repetem 3,55 com volume zero,
    # 10x o primeiro negócio real (0,335 em 17/01/2000). history_start descarta esse preço fantasma,
    # que criaria um drawdown artificial de -90% até 2007 e distorceria P75/P90/P95 e o CAGR.
    {"ticker": "CGRA4.SA", "name": "Grazziotin", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer", "favorite": "s",
     "history_start": "2000-01-17"},
    {"ticker": "MDIA3.SA", "name": "M. Dias Branco", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer"},
    # RIAA3 (ex-GUAR3): mesmo preço fantasma da CGRA4 — 03 e 10/01/2000 repetem 2,58 com
    # volume zero, 7,6x o primeiro negócio real (0,341 em 17/01/2000).
    {"ticker": "RIAA3.SA", "name": "Riachuelo", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer",
     "history_start": "2000-01-17"},
    # JBSS32: a troca de JBSS3 por BDR (1 BDR = 1 ação da NYSE) em 09/06/2025 ficou
    # sem ajuste no Yahoo; o preço dobra nesse dia. ratio_breaks reescala o que vem antes.
    {"ticker": "JBSS32.SA", "name": "JBS", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer",
     "ratio_breaks": {"2025-06-09": 2.0}},
    {"ticker": "ALUP11.SA", "name": "Alupar", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "CMIG4.SA", "name": "Cemig", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "AXIA3.SA", "name": "AXIA Energia", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "CPFE3.SA", "name": "CPFL Energia", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "EGIE3.SA", "name": "Engie Brasil", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "TAEE11.SA", "name": "Taesa", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "ISAE4.SA", "name": "ISA Energia Brasil PFD", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "ISAE3.SA", "name": "ISA Energia Brasil ON", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "CPLE3.SA", "name": "Copel", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "EQTL3.SA", "name": "Equatorial", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    # EQPA3: após o corte automático (salto de 20x em 27/12/2012), o Yahoo ainda repete 4,39, 1,54 e
    # 0,585 sem volume até 22/04/2013, até 2x o primeiro negócio real (0,268 em 23/04/2013). Esses
    # preços criavam um drawdown artificial de -90% que levava o CAGR Hist a 0,1% e o P95 a -88%.
    {"ticker": "EQPA3.SA", "name": "Equatorial Pará", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities",
     "history_start": "2013-04-23"},
    {"ticker": "ENGI11.SA", "name": "Energisa", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "ENGI4.SA", "name": "Energisa PN", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "CLSC4.SA", "name": "Celesc", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "CEBR3.SA", "name": "CEB", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "CEEB3.SA", "name": "Coelba", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "EKTR4.SA", "name": "Elektro", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "GEPA4.SA", "name": "Rio Paranapanema", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "CGAS5.SA", "name": "Comgás", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "BBAS3.SA", "name": "Banco do Brasil", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "BPAC11.SA", "name": "BTG Pactual", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "BRBI11.SA", "name": "BR Partners", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s"},
    {"ticker": "BRSR6.SA", "name": "Banrisul", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s"},
    # BBDC4: houve ruptura de escala no Yahoo em 29/05/2009 sem queda equivalente no COTAHIST.
    # 01/06 é a primeira segunda-feira que exclui toda a semana da ruptura.
    {"ticker": "BBDC4.SA", "name": "Bradesco", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s",
     "history_start": "2009-06-01"},
    {"ticker": "ITUB4.SA", "name": "Itaú", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "SANB11.SA", "name": "Santander", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s"},
    {"ticker": "ITSA4.SA", "name": "Itaúsa", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "BMEB4.SA", "name": "Banco Mercantil", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s"},
    {"ticker": "BEES3.SA", "name": "Banestes", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials"},
    {"ticker": "BGIP4.SA", "name": "Banese", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s"},
    {"ticker": "BAZA3.SA", "name": "Banco da Amazônia", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials"},
    {"ticker": "BMGB4.SA", "name": "Banco BMG", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials"},
    {"ticker": "PINE4.SA", "name": "Banco Pine", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials"},
    {"ticker": "ABCB4.SA", "name": "ABC Brasil", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "VALE3.SA", "name": "Vale", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "PETR4.SA", "name": "Petrobras", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Energy", "favorite": "s"},
    # UGPA3: antes de 28/06/2021 o Yahoo cota a ação ~2,16x abaixo do real (fator =
    # mediana de ADR UGP x USD/BRL ÷ UGPA3, set/2011-jun/2021). Antes de set/2011 a
    # ON era ilíquida (a líquida era a UGPA4) e a série tem preços parados, por isso history_start.
    {"ticker": "UGPA3.SA", "name": "Ultrapar", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Energy", "favorite": "s",
     "ratio_breaks": {"2021-06-28": 2.164}, "history_start": "2011-09-01"},
    {"ticker": "VBBR3.SA", "name": "Vibra", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Energy"},
    # PRIO3: o histórico desde 2010 inclui a HRT, que caiu 99,7% até 2016; é preço real, não quebra de ajuste.
    {"ticker": "PRIO3.SA", "name": "PRIO", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Energy", "favorite": "s"},
    {"ticker": "RANI3.SA", "name": "Irani", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials"},
    {"ticker": "SUZB3.SA", "name": "Suzano", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "UNIP6.SA", "name": "Unipar", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "FESA4.SA", "name": "Ferbasa", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "BRAP4.SA", "name": "Bradespar", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "PSSA3.SA", "name": "Porto Seguro", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "BBSE3.SA", "name": "BB Seguridade", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "CXSE3.SA", "name": "Caixa Seguros", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s"},
    {"ticker": "CSMG3.SA", "name": "Copasa", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "SAPR11.SA", "name": "Sanepar", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities"},
    {"ticker": "SAPR4.SA", "name": "Sanepar PN", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s"},
    {"ticker": "SBSP3.SA", "name": "Sabesp", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Utilities", "favorite": "s", "hold": "s"},
    {"ticker": "VIVT3.SA", "name": "Vivo", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Telecom & Media", "favorite": "s", "hold": "s"},
    {"ticker": "TIMS3.SA", "name": "TIM", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Telecom & Media", "favorite": "s", "hold": "s"},
    {"ticker": "RADL3.SA", "name": "Droga Raia", "buy": 32, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Consumer", "favorite": "s", "hold": "s"},
    {"ticker": "WEGE3.SA", "name": "WEG", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials", "favorite": "s", "hold": "s"},
    {"ticker": "POMO4.SA", "name": "Marcopolo", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials"},
    {"ticker": "SHUL4.SA", "name": "Schulz", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials", "favorite": "s"},
    {"ticker": "LEVE3.SA", "name": "Mahle Metal Leve", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials", "favorite": "s"},
    {"ticker": "RAPT4.SA", "name": "Randoncorp", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials"},
    # FRAS3: até 2013 a ação líquida era a FRAS4; a ON quase não negociava (97-100% dos pregões
    # sem volume, saltos de +190% em 128 ações). Começa no primeiro pregão regular de 2014.
    # Até 28/03/2022 o fechamento bruto do Yahoo fica 2,5% abaixo do COTAHIST (razão 1,02498 em 98% dos
    # pregões de 2014 a 2022, 1,00000 depois), sem evento nem gap de abertura em 29/03: salto artificial.
    {"ticker": "FRAS3.SA", "name": "Fras-le", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials",
     "history_start": "2014-01-08", "ratio_breaks": {"2022-03-29": 1.025}},
    # KEPL3: 2000-2006 repete o mesmo preço sem volume e 2007 traz a recapitalização (-48% e -43%
    # em dias isolados, com cara de subscrição sem ajuste). Começa depois dela.
    {"ticker": "KEPL3.SA", "name": "Kepler Weber", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials",
     "history_start": "2008-01-02"},
    {"ticker": "TGMA3.SA", "name": "Tegma", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials"},
    {"ticker": "ROMI3.SA", "name": "Romi", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials", "favorite": "s"},
    {"ticker": "EMBJ3.SA", "name": "Embraer", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials"},
    {"ticker": "MOTV3.SA", "name": "Motiva", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials"},
    {"ticker": "TOTS3.SA", "name": "Totvs", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Technology", "favorite": "s", "hold": "s"},
    # B3SA3/BVMF3: ruptura de escala no Yahoo em 09/05/2011, com continuidade no COTAHIST.
    {"ticker": "B3SA3.SA", "name": "B3", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Financials", "favorite": "s", "hold": "s",
     "history_start": "2011-05-09"},
    {"ticker": "RENT3.SA", "name": "Localiza", "buy": 30, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Industrials", "favorite": "s"},
    {"ticker": "SOJA3.SA", "name": "Boa Safra", "buy": 30, "sell": 70, "ultra": 40, "buy_mensal": 40, "setor": "Brasil", "industria": "Agribusiness"},
    {"ticker": "KLBN11.SA", "name": "Klabin", "buy": 35, "sell": 70, "ultra": 45, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "KLBN4.SA", "name": "Klabin PN", "buy": 35, "sell": 70, "ultra": 45, "setor": "Brasil", "industria": "Materials", "favorite": "s"},
    {"ticker": "GGBR4.SA", "name": "Gerdau", "buy": 32, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials"},
    # GOAU3: em 2000 o Yahoo cai 75% num dia e volta +228% três meses depois, quase sem volume.
    {"ticker": "GOAU3.SA", "name": "Metalúrgica Gerdau", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Materials",
     "data_issue": "In 2000 Yahoo's prices fall 75% in one day and jump 228% back three months later, with almost no volume. The artificial drawdown distorts percentiles, entries and CAGR."},
    {"ticker": "MULT3.SA", "name": "Multiplan", "buy": 35, "sell": 70, "ultra": 45, "setor": "Brasil", "industria": "Real Estate", "favorite": "s", "hold": "s"},
    # IGTI11: a unit nasceu em nov/2021 (incorporação pela Jereissati), então o histórico tem ~5 anos.
    {"ticker": "IGTI11.SA", "name": "Iguatemi", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    {"ticker": "CYRE3.SA", "name": "Cyrela", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    {"ticker": "CURY3.SA", "name": "Cury", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate", "favorite": "s", "hold": "s"},
    {"ticker": "DIRR3.SA", "name": "Direcional", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate", "hold": "s"},
    {"ticker": "EZTC3.SA", "name": "EZTec", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    # FIIs. XPML11: o ajustado do Yahoo tem um print quebrado em jan/2026 (cota a
    # R$1,07); rebuild_adjusted reconstrói a série a partir do close bruto + proventos.
    {"ticker": "BTLG11.SA", "name": "BTG Logística", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    {"ticker": "KNRI11.SA", "name": "Kinea Renda Imob.", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    {"ticker": "HGLG11.SA", "name": "Pátria Log", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate"},
    {"ticker": "XPML11.SA", "name": "XP Malls", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Real Estate", "rebuild_adjusted": True},
    {"ticker": "AGRO3.SA", "name": "BrasilAgro", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Agribusiness"},
    {"ticker": "SLCE3.SA", "name": "SLC Agricola", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Agribusiness"},
    {"ticker": "FLRY3.SA", "name": "Fleury", "buy": 32, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Healthcare"},
    {"ticker": "RDOR3.SA", "name": "Rede D'Or", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Healthcare", "favorite": "s", "hold": "s"},
    {"ticker": "SAUD3.SA", "name": "Bradsaúde", "buy": 35, "sell": 70, "ultra": 40, "setor": "Brasil", "industria": "Healthcare"},
]


# ==========================================================
# MAIN
# ==========================================================
def _normalize_ticker(ticker: str, remove_crypto_suffix: bool = False) -> str:
    normalized = ticker.replace(".SA", "").replace("^", "")
    if remove_crypto_suffix:
        normalized = normalized.replace("-USD", "")
    return normalized


def _build_asset_row(
    asset: Dict[str, object],
    weekly: pd.Series,
    monthly: pd.Series,
    remove_crypto_suffix: bool = False,
) -> Dict[str, object]:
    """Assemble the output row from precomputed weekly/monthly snapshots.

    Independent of how the snapshots were fetched (single request or batch), so
    both paths yield identical rows."""
    ticker = str(asset["ticker"])
    weekly_rsi = round_rsi_or_nan(weekly["RSI"])
    monthly_rsi = round_rsi_or_nan(monthly["RSI"])

    # The weekly RSI is the primary signal; without it there is nothing to show
    # (e.g. a ticker with < 15 weeks of history). Skip such assets — they enter
    # automatically once enough history accrues. A missing MONTHLY RSI, however,
    # is tolerated: the asset still renders with its weekly reading.
    if pd.isna(weekly_rsi):
        raise ValueError("insufficient history for weekly RSI")

    # get_signal handles a NaN monthly gracefully: NaN comparisons are False, so
    # UltraBuy (which needs the monthly confirmation) simply can't trigger — and
    # a buy_mensal-gated asset stays blocked until its monthly RSI exists.
    buy_mensal = asset.get("buy_mensal")
    signal = get_signal(
        float(weekly_rsi),
        float(monthly_rsi),
        int(asset["buy"]),
        int(asset["sell"]),
        int(asset["ultra"]),
        buy_mensal=None if buy_mensal is None else int(buy_mensal),
    )

    # Confirmação por volume: semana fechada vs média das 4 anteriores.
    vol_last = float(weekly["Vol_Last"])
    vol_prev4 = float(weekly["Vol_Prev4Mean"])
    if vol_last > 0 and vol_prev4 > 0:
        vol_ratio: Optional[float] = round(vol_last / vol_prev4, 2)
        vol_high: Optional[bool] = bool(vol_ratio > 1.0)
    else:
        vol_ratio = None  # sem volume confiável (ex.: câmbio) ou histórico curto
        vol_high = None

    display_ticker = asset.get("display_ticker")
    norm_ticker = (
        str(display_ticker)
        if display_ticker
        else _normalize_ticker(ticker, remove_crypto_suffix=remove_crypto_suffix)
    )

    return {
        "Ticker": norm_ticker,
        "Yahoo_Ticker": ticker,
        "Name": asset["name"],
        "Weekly_Close": float(round(weekly["Close"], 2)),
        "Weekly_RSI": weekly_rsi,
        "Monthly_RSI": monthly_rsi,
        "Drawdown_Pct": float(round(weekly["Drawdown_Pct"], 2)),
        "Peak_Close": float(round(weekly["Peak_Close"], 2)),
        "Peak_Date": weekly["Peak_Date"],
        "Signal": signal,
        # Per-asset thresholds carried through so the dashboard's Watch-zone can
        # measure each asset's distance to its OWN buy/sell trigger (not a generic
        # 30/70). Buy fires at RSI<=buy; Sell fires at RSI>=sell. Buy_Mensal is
        # the optional monthly gate (None = weekly-only entry, current default).
        "Buy_Threshold": int(asset["buy"]),
        "Sell_Threshold": int(asset["sell"]),
        "Buy_Mensal": None if buy_mensal is None else int(buy_mensal),
        "Vol_Ratio": vol_ratio,
        "Vol_High": vol_high,
        "Setor": asset.get("setor", ""),
        "Industria": str(asset.get("industria", "")),
        "Favorite": str(asset.get("favorite", "n")).strip().lower() == "s",
        "Hold": str(asset.get("hold", "n")).strip().lower() == "s",
    }


def _own_source(asset: Dict[str, object]) -> bool:
    """Assets whose bars never come from Yahoo's batched auto-adjusted download."""
    return bool(asset.get("rebuild_adjusted") or asset.get("cmc_global"))


def fetch_asset_rsi(asset: Dict[str, object], remove_crypto_suffix: bool = False) -> Dict[str, object]:
    """Fetch a single asset (weekly + monthly, two HTTP requests) and build its row.

    Used as the per-ticker fallback when the bulk download misses a ticker, and
    directly by callers that need one asset in isolation."""
    ticker = str(asset["ticker"])
    if asset.get("cmc_global"):
        bars = cmc_global_history(str(asset["cmc_global"]))
        weekly = _compute_rsi_row(fix_price_history(_last_years(bars["1wk"], 5), asset), 14)
        monthly = _compute_rsi_row(fix_price_history(_last_years(bars["1mo"], 5), asset), 14)
    elif asset.get("rebuild_adjusted"):
        bars = rebuilt_adjusted_history(ticker, period="5y")
        weekly = _compute_rsi_row(fix_price_history(bars["1wk"], asset), 14)
        monthly = _compute_rsi_row(fix_price_history(bars["1mo"], asset), 14)
    else:
        weekly = calculate_rsi(ticker, interval="1wk", window=14, period="5y", asset=asset)
        monthly = calculate_rsi(ticker, interval="1mo", window=14, period="5y", asset=asset)
    return _build_asset_row(asset, weekly, monthly, remove_crypto_suffix=remove_crypto_suffix)


def collect_rsi_data(
    asset_list: Optional[List[Dict[str, object]]] = None,
    remove_crypto_suffix: bool = False,
) -> pd.DataFrame:
    """Fetch RSI/volume/drawdown snapshots for every asset.

    Fast path: two bulk downloads (all weekly bars, all monthly bars) instead of
    ~2 requests per asset, collapsing hundreds of round-trips to a handful. Any
    ticker missing from a batch falls back to a single-ticker fetch, so transient
    Yahoo throttling no longer silently drops assets from the universe.
    """
    asset_list = list(asset_list or assets)
    # Assets flagged rebuild_adjusted skip the batch: their Yahoo adjusted bars
    # are broken, so they are always rebuilt by fetch_asset_rsi. cmc_global
    # assets are not on Yahoo at all.
    tickers = [str(a["ticker"]) for a in asset_list if not _own_source(a)]

    weekly_batch = _download_batch(tickers, interval="1wk", period="5y")
    monthly_batch = _download_batch(tickers, interval="1mo", period="5y")

    results: List[Dict[str, object]] = []
    fallbacks = 0
    for asset in asset_list:
        ticker = str(asset["ticker"])
        if _own_source(asset):
            try:
                results.append(fetch_asset_rsi(asset, remove_crypto_suffix=remove_crypto_suffix))
            except Exception as exc:
                print(f"[WARN] {ticker}: {exc}")
            continue
        wdf = weekly_batch.get(ticker)
        mdf = monthly_batch.get(ticker)

        # Fast path: both series arrived in the bulk download.
        if wdf is not None and mdf is not None:
            try:
                weekly = _compute_rsi_row(fix_price_history(wdf, asset), 14)
                monthly = _compute_rsi_row(fix_price_history(mdf, asset), 14)
                results.append(_build_asset_row(asset, weekly, monthly,
                                                 remove_crypto_suffix=remove_crypto_suffix))
                continue
            except ValueError as exc:
                # Genuinely too little history (e.g. a just-listed ticker) — no
                # point refetching, it would fail the same way.
                if "insufficient history" in str(exc):
                    print(f"[WARN] {ticker}: {exc}")
                    continue
                # Unexpected compute error → try a clean single fetch below.

        # Fallback: missing from a batch, or an unexpected batch compute error.
        try:
            results.append(fetch_asset_rsi(asset, remove_crypto_suffix=remove_crypto_suffix))
            fallbacks += 1
        except Exception as exc:
            print(f"[WARN] {ticker}: {exc}")

    if fallbacks:
        print(f"  [batch] {len(results)}/{len(asset_list)} assets "
              f"({fallbacks} recovered via single-fetch fallback)")
    return pd.DataFrame(results)


def main() -> None:
    df = collect_rsi_data()
    if df.empty:
        print("RSI Monitor\nSem dados hoje (yfinance retornou vazio).")
        return

    print(formatar_mensagem(df))


if __name__ == "__main__":
    main()
