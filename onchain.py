from __future__ import annotations

import time
from datetime import datetime
from typing import Optional, Tuple, Dict, Callable, List

import pandas as pd
import requests

CM_BASE = "https://community-api.coinmetrics.io/v4"
FNG_URL = "https://api.alternative.me/fng/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145 Safari/537.36"
)

DEBUG = False  # True = inclui cap/supply no quadro

MvrvSnapshot = Tuple[float, float, float, float, float]


def _coinmetrics_request_json(
    url: str,
    params: Optional[Dict[str, object]] = None,
    retries: int = 3,
    wait_sec: int = 3,
    timeout: int = 30,
    verify_ssl: bool = True,
) -> Dict:
    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(
                url,
                params=params,
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=timeout,
                verify=verify_ssl,
            )
        except requests.RequestException as exc:
            last_exc = exc
        else:
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as exc:
                    last_exc = exc
            elif r.status_code in (408, 429) or 500 <= r.status_code < 600:
                last_exc = RuntimeError(f"CoinMetrics HTTP {r.status_code}: {r.text[:500]}")
            else:
                # Invalid requests and unavailable Community metrics cannot recover
                # on a later attempt; the caller can immediately use its fallback.
                raise RuntimeError(f"CoinMetrics HTTP {r.status_code}: {r.text[:500]}")

        if attempt < retries:
            time.sleep(wait_sec * attempt)

    raise RuntimeError(f"CoinMetrics request failed after {retries} attempts: {last_exc}")


def coinmetrics_asset_metric_rows(
    asset: str,
    metrics: str,
    frequency: str = "1d",
    page_size: int = 10000,
    retries: int = 3,
    wait_sec: int = 3,
    timeout: int = 30,
    verify_ssl: bool = True,
) -> List[Dict]:
    """Fetch all paginated rows from /timeseries/asset-metrics."""
    url = f"{CM_BASE}/timeseries/asset-metrics"
    params: Dict[str, object] = {
        "assets": asset.lower(),
        "metrics": metrics,
        "frequency": frequency,
        "page_size": page_size,
        "paging_from": "start",
    }
    rows: List[Dict] = []
    next_url: Optional[str] = None

    while True:
        js = _coinmetrics_request_json(
            next_url or url,
            params=None if next_url else params,
            retries=retries,
            wait_sec=wait_sec,
            timeout=timeout,
            verify_ssl=verify_ssl,
        )
        rows.extend(js.get("data", []))
        next_url = js.get("next_page_url")
        if not next_url:
            return rows


def coinmetrics_daily_price_series(
    asset: str,
    retries: int = 3,
    wait_sec: int = 3,
    timeout: int = 30,
    verify_ssl: bool = True,
) -> pd.Series:
    """Return daily USD close history for a crypto asset from CoinMetrics.

    PriceUSD is preferred. CapMrktCurUSD / SplyCur is kept as a fallback because
    those two metrics are broadly documented and match the current price formula.
    Each value is the close at the END of its labeled UTC day; only completed days.
    """
    rows = coinmetrics_asset_metric_rows(
        asset=asset,
        metrics="PriceUSD,CapMrktCurUSD,SplyCur",
        retries=retries,
        wait_sec=wait_sec,
        timeout=timeout,
        verify_ssl=verify_ssl,
    )
    if not rows:
        raise RuntimeError(f"CoinMetrics returned no rows for {asset}")

    df = pd.DataFrame(rows)
    if "time" not in df.columns:
        raise RuntimeError(f"CoinMetrics response missing time for {asset}")

    df["time"] = pd.to_datetime(df["time"], utc=True, errors="coerce").dt.tz_convert(None)
    df = df.dropna(subset=["time"]).copy()
    for col in ("PriceUSD", "CapMrktCurUSD", "SplyCur"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    price = pd.Series(index=df.index, dtype="float64")
    if "PriceUSD" in df.columns:
        price = df["PriceUSD"].copy()

    if {"CapMrktCurUSD", "SplyCur"}.issubset(df.columns):
        implied = df["CapMrktCurUSD"] / df["SplyCur"]
        price = price.fillna(implied)

    out = (
        pd.Series(price.values, index=df["time"])
        .dropna()
        .sort_index()
    )
    out = out[out > 0]
    if out.empty:
        raise RuntimeError(f"CoinMetrics returned no usable price history for {asset}")
    return out


def coinmetrics_weekly_from_daily(out: pd.Series) -> pd.Series:
    """Monday-labelled weekly closes of a daily CoinMetrics series (coinmetrics_daily_price_series)."""
    weekly = out.resample("W-MON", label="left", closed="left").last().dropna()
    # Weekly labels mark the start of the bucket. Daily PriceUSD (and the
    # implied cap/supply price) is the close at the END of its labeled UTC day,
    # identical to ReferenceRateUSD at midnight of the following day.
    weekly.attrs["price_as_of"] = (out.index[-1] + pd.Timedelta(days=1)).isoformat() + "Z"
    weekly.attrs["last_session"] = (
        out.index.to_series().resample("W-MON", label="left", closed="left").last().dropna().to_dict()
    )
    return weekly


def coinmetrics_weekly_price_series(
    asset: str,
    retries: int = 3,
    wait_sec: int = 3,
    timeout: int = 30,
    verify_ssl: bool = True,
) -> pd.Series:
    """Return weekly USD close history for a crypto asset from CoinMetrics."""
    return coinmetrics_weekly_from_daily(coinmetrics_daily_price_series(
        asset, retries=retries, wait_sec=wait_sec, timeout=timeout, verify_ssl=verify_ssl))


# ==========================================================
# COINMETRICS
# ==========================================================
def coinmetrics_price_realized_mvrv(
    asset: str,
    retries: int = 3,
    wait_sec: int = 10,
    timeout: int = 30,
    verify_ssl: bool = True,
) -> MvrvSnapshot:
    """
    Retorna: (price, realized_price, mvrv, cap_mrkt_usd, supply)

    Observação:
      - price = CapMrktCurUSD / SplyCur
      - realized_price = price / CapMVRVCur  (porque CapMVRVCur = price/realized)
    """
    url = f"{CM_BASE}/timeseries/asset-metrics"
    params = {
        "assets": asset.lower(),
        "metrics": "CapMrktCurUSD,SplyCur,CapMVRVCur",
        "frequency": "1d",
        "page_size": 30,
    }

    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(
                url,
                params=params,
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=timeout,
                verify=verify_ssl,
            )
            if r.status_code != 200:
                raise RuntimeError(f"CoinMetrics HTTP {r.status_code}: {r.text[:500]}")

            js = r.json()
            rows = js.get("data", [])
            if not rows:
                raise RuntimeError("CoinMetrics retornou data vazio.")

            row = None
            for candidate in reversed(rows):
                if all(
                    candidate.get(k) not in (None, "", "NaN")
                    for k in ("CapMrktCurUSD", "SplyCur", "CapMVRVCur")
                ):
                    row = candidate
                    break
            if row is None:
                raise RuntimeError("Não achei linha válida com CapMrktCurUSD/SplyCur/CapMVRVCur.")

            cap = float(row["CapMrktCurUSD"])
            sply = float(row["SplyCur"])
            mvrv = float(row["CapMVRVCur"])

            if sply <= 0 or mvrv <= 0:
                raise RuntimeError(f"Valores inválidos: SplyCur={sply}, MVRV={mvrv}")

            price = cap / sply
            realized = price / mvrv

            return price, realized, mvrv, cap, sply

        except Exception as e:
            last_exc = e
            if attempt < retries:
                time.sleep(wait_sec)
            else:
                raise RuntimeError(
                    f"Falhou CoinMetrics ({asset}) após {retries} tentativas: {last_exc}"
                ) from last_exc

    raise RuntimeError(f"Falhou CoinMetrics ({asset}): {last_exc}")


# ==========================================================
# FEAR & GREED INDEX (alternative.me)
# ==========================================================
def fear_greed_index(
    limit: int = 8,
    retries: int = 2,
    wait_sec: int = 5,
    timeout: int = 20,
    verify_ssl: bool = True,
) -> Optional[Dict[str, object]]:
    """
    Busca o Crypto Fear & Greed Index (alternative.me).

    Retorna dict com value (0-100), classification, avg_7d e delta_7d,
    ou None caso a API falhe (o chamador trata como indisponível).
    """
    params = {"limit": limit, "format": "json"}

    last_exc: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(
                FNG_URL,
                params=params,
                headers={"User-Agent": UA, "Accept": "application/json"},
                timeout=timeout,
                verify=verify_ssl,
            )
            if r.status_code != 200:
                raise RuntimeError(f"F&G HTTP {r.status_code}: {r.text[:200]}")

            rows = r.json().get("data", [])
            if not rows:
                raise RuntimeError("F&G retornou data vazio.")

            values = [
                int(x["value"])
                for x in rows
                if str(x.get("value", "")).strip() not in ("", "None", "NaN")
            ]
            if not values:
                raise RuntimeError("F&G sem valores numéricos válidos.")

            current = values[0]
            classification = str(rows[0].get("value_classification", "")).strip()
            window = values[:7]
            avg_7d = round(sum(window) / len(window))
            week_ago = values[7] if len(values) > 7 else values[-1]
            delta_7d = current - week_ago

            return {
                "value": current,
                "classification": classification,
                "avg_7d": avg_7d,
                "delta_7d": delta_7d,
            }

        except Exception as e:
            last_exc = e
            if attempt < retries:
                time.sleep(wait_sec)

    print(f"[WARN] Fear & Greed indisponível: {last_exc}")
    return None


# ==========================================================
# CLASSIFICAÇÃO
#   - BTC: sua regra original
#   - ETH: regra mais conservadora (baseada nos cenários)
# ==========================================================
def classify_mvrv_btc(mvrv: float) -> Dict[str, str]:
    if mvrv < 0.85:
        return {"zone": "CAPITULATION", "opportunity": "🟢⭐⭐⭐⭐⭐", "risk": "VERY LOW", "action": "BUY HEAVY"}
    if mvrv < 1.00:
        return {"zone": "DEEP VALUE", "opportunity": "🟢⭐⭐⭐⭐⭐", "risk": "LOW", "action": "ACCUMULATE STRONG"}
    if mvrv < 1.20:
        return {"zone": "BUY ZONE", "opportunity": "🟢⭐⭐⭐⭐", "risk": "MEDIUM", "action": "ACCUMULATE / DCA"}
    if mvrv < 2.00:
        return {"zone": "NEUTRAL", "opportunity": "🔵⭐⭐", "risk": "MEDIUM", "action": "HOLD / DCA"}
    if mvrv < 3.50:
        return {"zone": "HIGH RISK", "opportunity": "🟠⭐", "risk": "HIGH", "action": "REDUCE"}
    return {"zone": "EUPHORIA", "opportunity": "🔴☠", "risk": "EXTREME", "action": "TAKE PROFIT"}


def classify_mvrv_eth(mvrv: float) -> Dict[str, str]:
    if mvrv < 0.60:
        return {"zone": "HISTORIC ZONE", "opportunity": "🟢🟢⭐⭐⭐⭐⭐",
                "risk": "VERY LOW", "action": "BUY HEAVY"}

    if mvrv < 0.75:
        return {"zone": "EXTREME CAPITULATION", "opportunity": "🟢⭐⭐⭐⭐⭐",
                "risk": "LOW", "action": "BUY HEAVY"}

    if mvrv < 0.85:
        return {"zone": "CAPITULATION", "opportunity": "🟢⭐⭐⭐⭐",
                "risk": "HIGH", "action": "ACCUMULATE STRONG"}

    if mvrv < 0.90:
        return {"zone": "DEEP VALUE", "opportunity": "🟢⭐⭐⭐",
                "risk": "MEDIUM", "action": "ACCUMULATE"}

    if mvrv < 1.00:
        return {"zone": "VALUE (BELOW REALIZED)", "opportunity": "🟡⭐⭐⭐",
                "risk": "MEDIUM", "action": "FIRST BUY ZONE"}

    # ===== NÃO COMPRA =====
    if mvrv < 1.30:
        return {"zone": "FAIR VALUE", "opportunity": "🔵⭐⭐",
                "risk": "MEDIUM", "action": "HOLD"}

    if mvrv < 2.00:
        return {"zone": "PREMIUM", "opportunity": "🔵⭐",
                "risk": "MEDIUM/HIGH", "action": "STOP BUY"}

    # ===== RISCO ALTO =====
    if mvrv < 2.40:
        return {"zone": "OVERHEATED", "opportunity": "🟠⭐",
                "risk": "HIGH", "action": "REDUCE"}

    if mvrv < 2.70:
        return {"zone": "TOP ZONE", "opportunity": "🔴⭐",
                "risk": "VERY HIGH", "action": "DISTRIBUTE"}

    return {"zone": "EUPHORIA", "opportunity": "🔴☠",
            "risk": "EXTREME", "action": "TAKE PROFIT"}


CLASSIFIERS: Dict[str, Callable[[float], Dict[str, str]]] = {
    "BTC": classify_mvrv_btc,
    "ETH": classify_mvrv_eth,
}


# ==========================================================
# FORMATAÇÃO
# ==========================================================
def mk_block(
    asset_label: str,
    price: float,
    realized: float,
    mvrv: float,
    cap: float,
    sply: float,
) -> str:
    pct = (mvrv - 1.0) * 100.0
    classifier = CLASSIFIERS.get(asset_label.upper(), classify_mvrv_btc)
    cls = classifier(mvrv)

    lines = [
        f"{asset_label} (CoinMetrics)",
        "-------------------------",
        f"{'PRICE':<12}{price:>12,.0f}",
        f"{'REALIZED':<12}{realized:>12,.0f}",
        f"{'MVRV':<12}{mvrv:>12.4f}",
        f"{'ABOVE RP%':<12}{pct:>11.1f}%",
        f"{'ZONE':<12}{cls['zone']}",
        f"{'OPPORT':<12}{cls['opportunity']}",
        f"{'RISK':<12}{cls['risk']}",
        f"{'ACTION':<12}{cls['action']}",
    ]

    if DEBUG:
        lines += [
            "-----",
            f"{'CAPUSD':<12}{cap:>12,.0f}",
            f"{'SUPPLY':<12}{sply:>12,.0f}",
        ]

    return "\n".join(lines)


def mk_msg_combined(
    eth: MvrvSnapshot,
    btc: MvrvSnapshot,
) -> str:
    now = datetime.now().strftime("%d/%m/%Y %H:%M")

    eth_price, eth_realized, eth_mvrv, eth_cap, eth_sply = eth
    btc_price, btc_realized, btc_mvrv, btc_cap, btc_sply = btc

    body = "\n\n".join([
        mk_block("ETH", eth_price, eth_realized, eth_mvrv, eth_cap, eth_sply),
        mk_block("BTC", btc_price, btc_realized, btc_mvrv, btc_cap, btc_sply),
    ])

    return (
        f"*🧠 On-chain Monitor — {now}*\n"
        "```\n"
        f"{body}\n"
        "```"
    )


# ==========================================================
# MAIN
# ==========================================================
def main() -> None:
    eth = coinmetrics_price_realized_mvrv("eth")
    btc = coinmetrics_price_realized_mvrv("btc")

    print(mk_msg_combined(eth, btc))


if __name__ == "__main__":
    main()
