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
    rdates = list(recent.get("reportDate", [""] * len(forms)))
    for extra in data.get("filings", {}).get("files", []):
        try:
            with z.open(extra["name"]) as fh:
                page = json.load(fh)
        except KeyError:
            continue
        forms += page.get("form", [])
        dates += page.get("filingDate", [])
        items += page.get("items", [])
        rdates += page.get("reportDate", [""] * len(page.get("form", [])))
    data["_filings"] = list(zip(forms, dates, items))
    data["_report_dates"] = list(zip(forms, dates, rdates))
    return data


# ------------------------------------------------------------------ v1.1: Financial Statement Data Sets
FSDS_DIR = SEC_DIR / "fsds"
FSDS_URL = "https://www.sec.gov/files/dera/data/financial-statement-data-sets/{q}.zip"


def fsds_quarters(first: str = "2009q2", last: str = "2026q3") -> List[str]:
    y0, q0 = int(first[:4]), int(first[-1])
    y1, q1 = int(last[:4]), int(last[-1])
    out = []
    y, q = y0, q0
    while (y, q) <= (y1, q1):
        out.append(f"{y}q{q}")
        q += 1
        if q == 5:
            y, q = y + 1, 1
    return out


def download_fsds(q: str, force: bool = False) -> Path:
    """One quarterly Financial Statement Data Set (sub/num/pre/tag), SEC bulk archive."""
    FSDS_DIR.mkdir(parents=True, exist_ok=True)
    path = FSDS_DIR / f"{q}.zip"
    if path.exists() and not force:
        return path
    sess = RateLimitedSession(sec_user_agent(), min_interval=0.5, timeout=1800)
    tmp = path.with_suffix(".part")
    with sess.session.get(FSDS_URL.format(q=q), stream=True, timeout=1800) as resp:
        resp.raise_for_status()
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(1 << 20):
                fh.write(chunk)
    tmp.replace(path)
    return path


# ------------------------------------------------------------------ v1.1: face-statement presentation (pre.txt)
PRE_DB = SEC_DIR / "fsds_pre.sqlite"
PRE_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A", "10-Q", "10-Q/A"}
PRE_STMTS = {"BS", "IS", "CF", "CI", "EQ"}


def build_pre_db(dictionary_tags: set, quarters: Optional[List[str]] = None) -> Path:
    """Index of dictionary tags presented on the face statements of each filing (accession).

    Source: SEC Financial Statement Data Sets (sub.txt + pre.txt). Only standard-taxonomy
    tags in ``dictionary_tags`` are kept. Stored in SQLite (stdlib) for per-company lookups.
    """
    import sqlite3
    import pandas as pd
    quarters = quarters or fsds_quarters()
    tmp = PRE_DB.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.execute("CREATE TABLE sub (accn TEXT PRIMARY KEY, cik INTEGER, form TEXT, period TEXT, fy TEXT, fp TEXT, filed TEXT)")
    con.execute("CREATE TABLE pre (accn TEXT, stmt TEXT, tag TEXT)")
    for q in quarters:
        z = zipfile.ZipFile(FSDS_DIR / f"{q}.zip")
        sub = pd.read_csv(z.open("sub.txt"), sep="\t", dtype=str, usecols=["adsh", "cik", "form", "period", "fy", "fp", "filed"])
        sub = sub[sub["form"].isin(PRE_FORMS)]
        pre = pd.read_csv(z.open("pre.txt"), sep="\t", dtype=str, usecols=["adsh", "stmt", "tag", "version"])
        pre = pre[pre["stmt"].isin(PRE_STMTS) & pre["adsh"].isin(sub["adsh"]) & pre["tag"].isin(dictionary_tags)
                  & (pre["version"].str.startswith("us-gaap") | pre["version"].str.startswith("ifrs"))]
        pre = pre.drop_duplicates(["adsh", "stmt", "tag"])
        con.executemany("INSERT OR REPLACE INTO sub VALUES (?,?,?,?,?,?,?)",
                        [(a, int(c), f, p, y, fp, fd) for a, c, f, p, y, fp, fd in
                         sub[["adsh", "cik", "form", "period", "fy", "fp", "filed"]].itertuples(index=False)])
        con.executemany("INSERT INTO pre VALUES (?,?,?)", list(pre[["adsh", "stmt", "tag"]].itertuples(index=False, name=None)))
        con.commit()
    con.execute("CREATE INDEX ix_pre_accn ON pre(accn)")
    con.execute("CREATE INDEX ix_sub_cik ON sub(cik)")
    con.commit()
    con.close()
    tmp.replace(PRE_DB)
    return PRE_DB


_PRE_CON = None


def presented_tags(cik: int) -> Dict[str, set]:
    """accession -> set of dictionary tags presented on its face statements (empty if unknown)."""
    import sqlite3
    global _PRE_CON
    if not PRE_DB.exists():
        return {}
    if _PRE_CON is None:
        _PRE_CON = sqlite3.connect(f"file:{PRE_DB.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    out: Dict[str, set] = {}
    for accn, tag in _PRE_CON.execute(
            "SELECT p.accn, p.tag FROM pre p JOIN sub s ON s.accn = p.accn WHERE s.cik = ?", (int(cik),)):
        out.setdefault(accn, set()).add(tag)
    for (accn,) in _PRE_CON.execute("SELECT accn FROM sub WHERE cik = ?", (int(cik),)):
        out.setdefault(accn, set())
    return out
