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


# ------------------------------------------------------------------ v1.1.1: FS Data Sets supplement
# SEC company facts omit some periodic filings that the Financial Statement Data Sets carry (verified
# 26/12/2026: the FY2025 20-F of 230 IFRS filers filed in 2026, e.g. TSM and NU, plus ~390 earlier primary
# filings). Their numeric, non-dimensional values are taken from num.txt of the quarter the filing was
# submitted in, for the primary filer only (co-registrant listings carry no facts of their own).
NUM_SUPP_DB = SEC_DIR / "fsds_num_supp.sqlite"


def _quarter_of(filed: str) -> str:
    return f"{filed[:4]}q{(int(filed[4:6]) - 1) // 3 + 1}"


def _companyfacts_accns(cik: int, facts: Optional[dict] = None) -> set:
    f = facts if facts is not None else (company_facts(cik) or {})
    out = set()
    for tax in ("us-gaap", "ifrs-full"):
        for o in f.get("facts", {}).get(tax, {}).values():
            for vals in o["units"].values():
                out.update(x.get("accn") for x in vals)
    return out


def missing_primary_accessions() -> Dict[str, List[str]]:
    """quarter -> accessions of periodic filings in FS Data Sets (primary filer) with no fact in company facts."""
    import sqlite3
    con = sqlite3.connect(f"file:{PRE_DB.as_posix()}?mode=ro", uri=True)
    by_cik: Dict[int, List[tuple]] = {}
    for accn, cik, filed in con.execute("SELECT accn, cik, filed FROM sub"):
        by_cik.setdefault(int(cik), []).append((accn, filed))
    con.close()
    out: Dict[str, List[str]] = {}
    for cik in facts_ciks():
        rows = by_cik.get(cik)
        if not rows:
            continue
        have = _companyfacts_accns(cik)
        for accn, filed in rows:
            if accn not in have:
                out.setdefault(_quarter_of(filed), []).append(accn)
    return out


def _scan_num(args) -> List[tuple]:
    q, accns = args
    want = {a.encode() for a in accns}
    rows = []
    with zipfile.ZipFile(FSDS_DIR / f"{q}.zip") as z, z.open("num.txt") as fh:
        hdr = fh.readline().decode().rstrip("\n").split("\t")
        ix = {k: hdr.index(k) for k in ("adsh", "tag", "version", "ddate", "qtrs", "uom", "segments", "coreg", "value")}
        for line in fh:
            if line[:20] not in want:
                continue
            p = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
            ver = p[ix["version"]]
            if not (ver.startswith("us-gaap") or ver.startswith("ifrs")):
                continue
            if (len(p) > ix["segments"] and p[ix["segments"]]) or (len(p) > ix["coreg"] and p[ix["coreg"]]) or not p[ix["value"]]:
                continue
            rows.append((p[ix["adsh"]], p[ix["tag"]], "ifrs-full" if ver.startswith("ifrs") else "us-gaap", p[ix["ddate"]],
                         int(p[ix["qtrs"]]), p[ix["uom"]], float(p[ix["value"]])))
    return rows


def build_num_supplement(workers: int = 6) -> Path:
    """One pass over the quarters with missing primary filings; stdlib SQLite store (idempotent rebuild)."""
    import sqlite3
    from concurrent.futures import ProcessPoolExecutor
    miss = missing_primary_accessions()
    tmp = NUM_SUPP_DB.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.execute("CREATE TABLE num (accn TEXT, tag TEXT, tax TEXT, ddate TEXT, qtrs INTEGER, uom TEXT, value REAL)")
    con.execute("CREATE TABLE missing (accn TEXT PRIMARY KEY, quarter TEXT)")
    con.executemany("INSERT OR REPLACE INTO missing VALUES (?,?)", [(a, q) for q, lst in miss.items() for a in lst])
    jobs = [(q, lst) for q, lst in sorted(miss.items()) if (FSDS_DIR / f"{q}.zip").exists()]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for rows in ex.map(_scan_num, jobs):
            con.executemany("INSERT INTO num VALUES (?,?,?,?,?,?,?)", rows)
            con.commit()
    con.execute("CREATE INDEX ix_num_accn ON num(accn)")
    con.commit()
    con.close()
    tmp.replace(NUM_SUPP_DB)
    return NUM_SUPP_DB


_SUPP_CON = None


def _snap(d: str, known: List[str], tol: int = 10) -> str:
    """Month-end-rounded FS Data Sets date -> the nearest exact period end known for the company (+/- tol days)."""
    import pandas as pd
    t = pd.Timestamp(d)
    best = None
    for k in known:
        dd = abs((pd.Timestamp(k) - t).days)
        if dd <= tol and (best is None or dd < best[0]):
            best = (dd, k)
    return best[1] if best else t.strftime("%Y-%m-%d")


def company_facts_supplemented(cik: int) -> Optional[dict]:
    """Company facts plus the values of periodic filings missing from them (FS Data Sets, v1.1.1).
    Each supplemented fact carries 'src': 'FSDS'."""
    import sqlite3
    import pandas as pd
    global _SUPP_CON
    facts = company_facts(cik)
    if facts is None or not NUM_SUPP_DB.exists() or not PRE_DB.exists():
        return facts
    if _SUPP_CON is None:
        _SUPP_CON = sqlite3.connect(f"file:{NUM_SUPP_DB.as_posix()}?mode=ro", uri=True, check_same_thread=False)
        _SUPP_CON.execute(f"ATTACH DATABASE 'file:{PRE_DB.as_posix()}?mode=ro' AS pre")
    subs = _SUPP_CON.execute("SELECT s.accn, s.form, s.filed, s.fy, s.fp FROM pre.sub s JOIN missing m ON m.accn = s.accn "
                             "WHERE s.cik = ?", (int(cik),)).fetchall()
    if not subs:
        return facts
    have = _companyfacts_accns(cik, facts)
    subs = [s for s in subs if s[0] not in have]
    if not subs:
        return facts
    known = set()
    for tax in facts.get("facts", {}).values():
        for o in tax.values():
            for vals in o["units"].values():
                known.update(x["end"] for x in vals if x.get("end"))
    sm = submissions(cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    rep = dict(zip(rec.get("accessionNumber", []), rec.get("reportDate", [])))
    known.update(r for r in rep.values() if r)
    known = sorted(known)
    # copy-on-write of the touched nodes only (the company facts object stays unchanged)
    out = {**facts, "facts": {tax: dict(tags) for tax, tags in facts.get("facts", {}).items()}}
    touched = set()
    for accn, form, filed, fy, fp in subs:
        fdate = f"{filed[:4]}-{filed[4:6]}-{filed[6:8]}"
        for _, tag, tax, ddate, qtrs, uom, value in _SUPP_CON.execute("SELECT * FROM num WHERE accn = ?", (accn,)):
            dd = f"{ddate[:4]}-{ddate[4:6]}-{ddate[6:8]}"
            end = _snap(dd, known)
            x = {"end": end, "val": value, "accn": accn, "fy": int(fy) if fy and str(fy).isdigit() else None, "fp": fp,
                 "form": form, "filed": fdate, "src": "FSDS"}
            if qtrs:
                approx = (pd.Timestamp(end) - pd.DateOffset(months=3 * qtrs)) + pd.offsets.MonthEnd(0)
                x["start"] = (pd.Timestamp(_snap(approx.strftime("%Y-%m-%d"), known)) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            tx = out["facts"].setdefault(tax, {})
            if (tax, tag) not in touched:
                old_node = tx.get(tag, {"units": {}})
                tx[tag] = {**old_node, "units": {u: list(v) for u, v in old_node.get("units", {}).items()}}
                touched.add((tax, tag))
            tx[tag]["units"].setdefault(uom, []).append(x)
    return out
