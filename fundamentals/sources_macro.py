"""Consumer price indices by reporting currency (macro data, never stock prices).

Builds ``cpi_monthly.json`` (versioned in the package) from official sources:
BRL  - IBGE IPCA via BCB SGS series 433 (monthly % change)
USD  - BLS CPI-U via FRED CPIAUCSL
EUR  - Eurostat HICP (euro area) via FRED CP0000EZ19M086NEST
TWD  - DGBAS (Taiwan) CPI general index, official XML
JPY, CAD - World Bank FP.CPI.TOTL (annual index; national sources)
"""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date
from typing import Dict, Optional

import requests

from .config import PKG_DIR, load_dotenv_value

SOURCES = {
    "BRL": "https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados?formato=json&dataInicial=01/01/2005",
    "USD": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCSL",
    "EUR": "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CP0000EZ19M086NEST",
    "TWD": "https://ws.dgbas.gov.tw/001/Upload/461/relfile/11525/230555/pr0101a1m.xml",
    "JPY": "https://api.worldbank.org/v2/country/JPN/indicator/FP.CPI.TOTL?format=json&date=2005:2026&per_page=60",
    "CAD": "https://api.worldbank.org/v2/country/CAN/indicator/FP.CPI.TOTL?format=json&date=2005:2026&per_page=60",
}


def _ua() -> str:
    # v1.1: the SEC contact (FM_SEC_USER_AGENT) is sent only to the SEC; other services get a generic client name
    return "financial-monitor"


def _fred(url: str) -> Dict[str, float]:
    text = requests.get(url, timeout=180, headers={"User-Agent": _ua()}).text
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        key = list(row.keys())[1]
        try:
            out[row["observation_date"][:7]] = float(row[key])
        except (TypeError, ValueError):
            continue
    return {k: v for k, v in out.items() if k >= "2005-01"}


def build() -> dict:
    data: Dict[str, dict] = {}
    # BRL: chain monthly % changes into an index (2005-01 = 100 before the first change)
    rows = requests.get(SOURCES["BRL"], timeout=60).json()
    idx, level = {}, 100.0
    for r in rows:
        d, m, y = r["data"].split("/")
        level *= 1.0 + float(r["valor"]) / 100.0
        idx[f"{y}-{m}"] = round(level, 6)
    data["BRL"] = {"freq": "M", "source": SOURCES["BRL"], "data": idx}
    data["USD"] = {"freq": "M", "source": SOURCES["USD"], "data": _fred(SOURCES["USD"])}
    data["EUR"] = {"freq": "M", "source": SOURCES["EUR"], "data": _fred(SOURCES["EUR"])}
    xml = requests.get(SOURCES["TWD"], timeout=120, headers={"User-Agent": _ua()}).content.decode("utf-8")
    tw = {}
    for m in re.finditer(r"<Obs><Item>([^<]*)</Item><TIME_PERIOD>(\d{4})M(\d{2})</TIME_PERIOD><FREQ>M</FREQ><TYPE>([^<]*)</TYPE>\s*<Item_VALUE>([^<]*)</Item_VALUE></Obs>", xml):
        item, y, mo, typ, val = m.groups()
        if item.startswith("總指數") and typ == "原始值" and val.strip():
            if int(y) >= 2005:
                tw[f"{y}-{mo}"] = float(val)
    data["TWD"] = {"freq": "M", "source": SOURCES["TWD"], "data": tw}
    for cur in ("JPY", "CAD"):
        js = requests.get(SOURCES[cur], timeout=60).json()
        ann = {x["date"]: float(x["value"]) for x in js[1] if x.get("value") is not None}
        data[cur] = {"freq": "A", "source": SOURCES[cur], "data": dict(sorted(ann.items()))}
    payload = {"built_on": date.today().isoformat(),
               "note": "Price indices of the reporting currency's economy. Used for real revenue growth and the relative-PPP translation of returns. Never market FX.",
               "series": data}
    (PKG_DIR / "cpi_monthly.json").write_text(json.dumps(payload, indent=1, sort_keys=True), encoding="utf-8")
    return payload


if __name__ == "__main__":
    p = build()
    for k, v in p["series"].items():
        keys = sorted(v["data"])
        print(k, v["freq"], len(keys), keys[0], keys[-1])


# ------------------------------------------------------------------ v1.1: policy rates (statistical estimates only)
POLICY = {"BRL": "https://api.bcb.gov.br/dados/serie/bcdata.sgs.4189/dados?formato=json&dataInicial=01/01/2005",
          "USD": "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2005-01-01&endDate=2026-12-31"}


def build_policy_rates() -> dict:
    """Monthly policy rates (% a.a.): Selic accumulated in the month, annualized (BCB SGS 4189); Fed funds (FRED).
    Used only by the informative statistical interest estimate; never by a rating."""
    import requests
    out = {"note": "Informative statistical estimates only; ratings never use policy rates.", "series": {}}
    r = requests.get(POLICY["BRL"], timeout=120, headers={"User-Agent": _ua()})
    out["series"]["BRL"] = {"source": POLICY["BRL"], "data": {f"{x['data'][6:10]}-{x['data'][3:5]}": float(x["valor"]) / 100 for x in r.json()}}
    rows = requests.get(POLICY["USD"], timeout=180, headers={"User-Agent": _ua()}).json().get("refRates", [])
    acc: Dict[str, list] = {}
    for x in rows:
        acc.setdefault(x["effectiveDate"][:7], []).append(float(x["percentRate"]) / 100)
    out["series"]["USD"] = {"source": POLICY["USD"] + " (NY Fed EFFR, monthly mean)", "data": {k: sum(v) / len(v) for k, v in sorted(acc.items())}}
    (PKG_DIR / "policy_rates.json").write_text(json.dumps(out, indent=0), encoding="utf-8")
    return out
