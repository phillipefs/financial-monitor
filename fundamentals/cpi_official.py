"""Official consumer price indices for ``cpi_monthly.json`` (input refresh of the production pipeline).

Production change, recorded in ``freeze/runtime_v1.2.json`` ("production_changes"). It replaces the
frozen ``sources_macro.build`` (kept at the tag fundamentals-v1.2; removed from the tree by PC3) in
``pipeline.refresh`` because two of its endpoints stopped serving automated clients (FRED's graph CSV
download closes the connection for non-browser clients; verified 2026-12-26). The SERIES are the same,
read from the agencies that publish them, through their documented public APIs (no key):

USD  BLS Public Data API v1, series CUSR0000SA0 (CPI-U, all items, seasonally adjusted) — the series FRED
     republishes as CPIAUCSL. https://www.bls.gov/developers/
EUR  Eurostat dissemination API, dataset prc_hicp_minr (HICP, ECOICOP ver. 2), geo EA19, coicop18 TOTAL,
     unit I25 (2025=100) — the series FRED republishes as CP0000EZ19M086NEST.
     https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access
BRL  BCB SGS series 433 (IPCA monthly change, chained), unchanged.
TWD  DGBAS (Taiwan) CPI general index XML, unchanged endpoint, read with retries (the server drops connections).
JPY, CAD  World Bank FP.CPI.TOTL (annual), unchanged; the year range now follows the calendar.

On 2026-12-26 the USD and EUR series matched the shipped table exactly in every common month (262 and 263
months). The table format, keys and the way the scoring reads it are unchanged. Only the agencies' own
revisions (e.g. BLS seasonal-factor revisions every February) can change past values.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date
from typing import Dict

import requests

from .config import PKG_DIR

UA = {"User-Agent": "financial-monitor"}       # generic client name; the SEC contact is sent only to sec.gov
BLS = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
BLS_SERIES = "CUSR0000SA0"
EUROSTAT = ("https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/prc_hicp_minr"
            "?format=JSON&lang=EN&unit=I25&coicop18=TOTAL&geo=EA19&sinceTimePeriod=2005-01")
BCB = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados?formato=json&dataInicial=01/01/2005"
DGBAS = "https://ws.dgbas.gov.tw/001/Upload/461/relfile/11525/230555/pr0101a1m.xml"
WORLD_BANK = "https://api.worldbank.org/v2/country/{c}/indicator/FP.CPI.TOTL?format=json&date=2005:{y}&per_page=80"
FIRST = "2005-01"


def _get(url: str, tries: int = 5, **kw) -> requests.Response:
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, timeout=120, headers=UA, **kw)
            r.raise_for_status()
            _ = r.content                           # read the whole body inside the retry loop
            return r
        except Exception as exc:                    # retried, then raised
            last = exc
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def usd() -> Dict[str, float]:
    out: Dict[str, float] = {}
    y0, y_end = 2005, date.today().year
    while y0 <= y_end:                              # v1 API: at most 10 years per request
        y1 = min(y0 + 9, y_end)
        for i in range(5):
            try:
                r = requests.post(BLS, json={"seriesid": [BLS_SERIES], "startyear": str(y0), "endyear": str(y1)},
                                  headers={**UA, "Content-type": "application/json"}, timeout=120)
                js = r.json()
                if js.get("status") != "REQUEST_SUCCEEDED":
                    raise RuntimeError(f"BLS: {js.get('status')} {js.get('message')}")
                break
            except Exception:
                if i == 4:
                    raise
                time.sleep(5 * (i + 1))
        for x in js["Results"]["series"][0]["data"]:
            if re.fullmatch(r"M(0[1-9]|1[0-2])", x["period"]) and x["value"] not in ("-", ""):
                out[f"{x['year']}-{x['period'][1:]}"] = float(x["value"])
        y0 = y1 + 1
    return dict(sorted(out.items()))


def eur() -> Dict[str, float]:
    js = _get(EUROSTAT).json()
    idx, val = js["dimension"]["time"]["category"]["index"], js["value"]
    out = {t: float(val[str(i)]) for t, i in idx.items() if val.get(str(i)) is not None and t >= FIRST}
    return dict(sorted(out.items()))


def brl() -> Dict[str, float]:
    idx, level = {}, 100.0
    for r in _get(BCB).json():
        d, m, y = r["data"].split("/")
        level *= 1.0 + float(r["valor"]) / 100.0
        idx[f"{y}-{m}"] = round(level, 6)
    return idx


def twd() -> Dict[str, float]:
    xml = _get(DGBAS, tries=3).content.decode("utf-8")      # slow server (~40 s per read): bounded retries
    tw = {}
    for m in re.finditer(r"<Obs><Item>([^<]*)</Item><TIME_PERIOD>(\d{4})M(\d{2})</TIME_PERIOD><FREQ>M</FREQ><TYPE>([^<]*)</TYPE>"
                         r"\s*<Item_VALUE>([^<]*)</Item_VALUE></Obs>", xml):
        item, y, mo, typ, v = m.groups()
        if item.startswith("總指數") and typ == "原始值" and v.strip() and int(y) >= 2005:
            tw[f"{y}-{mo}"] = float(v)
    return tw


def annual(country: str) -> Dict[str, float]:
    js = _get(WORLD_BANK.format(c=country, y=date.today().year)).json()
    return dict(sorted({x["date"]: float(x["value"]) for x in js[1] if x.get("value") is not None}.items()))


def build(write: bool = True) -> dict:
    """Same payload format as the frozen sources_macro.build (keys, frequency, sorted JSON)."""
    data = {
        "BRL": {"freq": "M", "source": BCB, "data": brl()},
        "USD": {"freq": "M", "source": f"{BLS} series {BLS_SERIES} (BLS CPI-U, SA; = FRED CPIAUCSL)", "data": usd()},
        "EUR": {"freq": "M", "source": f"{EUROSTAT} (Eurostat HICP EA19, 2025=100; = FRED CP0000EZ19M086NEST)", "data": eur()},
        "TWD": {"freq": "M", "source": DGBAS, "data": twd()},
        "JPY": {"freq": "A", "source": WORLD_BANK.format(c="JPN", y=date.today().year), "data": annual("JPN")},
        "CAD": {"freq": "A", "source": WORLD_BANK.format(c="CAN", y=date.today().year), "data": annual("CAN")},
    }
    empty = [k for k, v in data.items() if not v["data"]]
    if empty:
        raise RuntimeError(f"empty CPI series: {empty}")
    payload = {"built_on": date.today().isoformat(),
               "note": "Price indices of the reporting currency's economy. Used for real revenue growth and the relative-PPP translation of returns. Never market FX.",
               "series": data}
    if write:
        (PKG_DIR / "cpi_monthly.json").write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
    return payload
