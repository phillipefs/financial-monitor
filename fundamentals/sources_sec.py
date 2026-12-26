"""SEC EDGAR data (company facts, submissions) from the official bulk archives.

All requests declare the SEC-mandated User-Agent (``FM_SEC_USER_AGENT``).
The bulk archives are read lazily, one CIK at a time.
"""
from __future__ import annotations

import gzip
import json
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from .config import RAW_DIR, RateLimitedSession, sec_user_agent

SEC_DIR = RAW_DIR / "sec"
FACTS_ZIP = SEC_DIR / "companyfacts.zip"
SUBS_ZIP = SEC_DIR / "submissions.zip"
TICKERS_JSON = SEC_DIR / "company_tickers.json"

URLS = {
    "companyfacts.zip": "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip",
    "submissions.zip": "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip",
    "company_tickers.json": "https://www.sec.gov/files/company_tickers.json",
}


def download_bulk(name: str, force: bool = False) -> Path:
    SEC_DIR.mkdir(parents=True, exist_ok=True)
    path = SEC_DIR / name
    if path.exists() and not force:
        return path
    sess = RateLimitedSession(sec_user_agent(), min_interval=0.25, timeout=1800)
    with sess.session.get(URLS[name], stream=True, timeout=1800) as resp:
        resp.raise_for_status()
        with open(path, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)
    return path


def _read_maybe_gzip(path: Path) -> bytes:
    data = path.read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


@lru_cache(maxsize=1)
def ticker_to_cik() -> Dict[str, int]:
    data = json.loads(_read_maybe_gzip(TICKERS_JSON))
    out: Dict[str, int] = {}
    for row in data.values():
        out[str(row["ticker"]).upper()] = int(row["cik_str"])
    return out


@lru_cache(maxsize=1)
def _facts_zip() -> zipfile.ZipFile:
    return zipfile.ZipFile(FACTS_ZIP)


@lru_cache(maxsize=1)
def _subs_zip() -> zipfile.ZipFile:
    return zipfile.ZipFile(SUBS_ZIP)


def facts_ciks() -> List[int]:
    return [int(n[3:13]) for n in _facts_zip().namelist() if n.startswith("CIK") and n.endswith(".json")]


def company_facts(cik: int) -> Optional[dict]:
    name = f"CIK{cik:010d}.json"
    try:
        with _facts_zip().open(name) as fh:
            return json.load(fh)
    except KeyError:
        return None


def submissions(cik: int) -> Optional[dict]:
    """Submission metadata (SIC, tickers, filings). Merges overflow pages."""
    z = _subs_zip()
    name = f"CIK{cik:010d}.json"
    try:
        with z.open(name) as fh:
            data = json.load(fh)
    except KeyError:
        return None
    recent = data.get("filings", {}).get("recent", {})
    forms = list(recent.get("form", []))
    dates = list(recent.get("filingDate", []))
    items = list(recent.get("items", []))
    for extra in data.get("filings", {}).get("files", []):
        try:
            with z.open(extra["name"]) as fh:
                page = json.load(fh)
        except KeyError:
            continue
        forms += page.get("form", [])
        dates += page.get("filingDate", [])
        items += page.get("items", [])
    data["_filings"] = list(zip(forms, dates, items))
    return data
