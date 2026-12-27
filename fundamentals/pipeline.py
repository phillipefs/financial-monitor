"""Fundamentals production pipeline; v1.2 retained as the historical baseline.

python -m fundamentals.pipeline refresh [--offline] [--no-selfcheck] [--dry-run]
                                     update sources incrementally (monitored companies only where the source allows
                                     it), rebuild the ratings, validate and replace the local fundamentals.json
python -m fundamentals.pipeline export [--snapshot PATH]               export an existing full snapshot (no download)
python -m fundamentals.pipeline validate                               validate the published file against itself
python -m fundamentals.pipeline status                                 one-line summary of the published file

The dashboard reads only ``fundamentals.json`` (repository root). It is replaced atomically and only after the
acceptance checks pass; otherwise the last valid file stays published untouched. The methodology is never changed
here: the scoring code, evidence files and inherited spec must match the version's manifest, or the refresh stops.
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import __version__ as VERSION
from .config import OUT_DIR, PKG_DIR, RAW_DIR, REPO_DIR, RUNTIME, WORK_DIR, methodology_integrity
from .contract import validate_export

PUBLISHED = REPO_DIR / "fundamentals.json"
MANIFEST = RAW_DIR / "sources_manifest.json"
SCHEMA = 1
# Input data files shipped inside the package. They are inputs, not methodology: a refresh may update them.
DATA_FILES = {"cpi_monthly.json"}
STALE_FY_MONTHS = 15         # v1.0 plan 13: latest fiscal year older than 15 months -> stale
STALE_REFRESH_DAYS = 45      # v1.0 plan 13: published file older than 45 days -> Data Quality warning
MAX_COVERAGE_DROP = 0.05     # acceptance: rated share may not fall by more than 5 percentage points
MAX_ERROR_SHARE = 0.10       # acceptance: pipeline errors in at most 10% of the rated companies


def _log(msg: str) -> None:
    print(f"[fundamentals {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


# ====================================================================== incremental source refresh
def _manifest() -> dict:
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _remote_meta(sess, url: str) -> Optional[dict]:
    """Only a 404 establishes that this archive is absent; access/rate/server errors do not."""
    import requests
    for attempt in range(4):
        try:
            r = sess.head(url, timeout=120, allow_redirects=True)
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                return {"last_modified": r.headers.get("Last-Modified"), "etag": r.headers.get("ETag"),
                        "size": r.headers.get("Content-Length")}
            last = f"HTTP {r.status_code}"
            if r.status_code not in (403, 408, 429) and r.status_code < 500:
                break
        except requests.RequestException as exc:
            last = str(exc)
        if attempt < 3:
            time.sleep(2 ** (attempt + 1))
    raise RuntimeError(f"source unreachable: {url} ({last})")


def _lm_ts(lm: Optional[str]) -> Optional[float]:
    try:
        return email.utils.parsedate_to_datetime(lm).timestamp() if lm else None
    except Exception:
        return None


def _needs_download(path: Path, meta: dict, prev: Optional[dict]) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return True
    # Compare upstream versions to upstream versions, never the full SEC archive size to a filtered ZIP.
    keys = ("etag", "last_modified", "size")
    return not any(meta.get(k) for k in keys) or any(meta.get(k) != (prev or {}).get(k) for k in keys)


def _download(sess, url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    for attempt in range(4):
        try:
            with sess.get(url, stream=True, timeout=1800) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
            os.replace(tmp, path)
            return
        except Exception as exc:  # retried, then raised
            last = exc
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"download failed: {url}: {last}")


def _sync(sess, key: str, url: str, path: Path, man: dict, changed: List[str]) -> bool:
    """Download when missing or newer upstream. Returns True when present after the call."""
    meta = _remote_meta(sess, url)
    if meta is None:
        return path.exists()
    if _needs_download(path, meta, man.get(key)):
        _log(f"download {key}")
        _download(sess, url, path)
        changed.append(key)
    man[key] = {**meta, "checked_at": _now_iso()}
    return True


def _quarter_next(q: str) -> str:
    y, n = int(q[:4]), int(q[-1])
    return f"{y + (n == 4)}q{1 if n == 4 else n + 1}"


def monitored_ciks() -> List[int]:
    """SEC registrants of the dashboard universe, plus declared predecessor registrants (older fiscal years)."""
    from .build import resolve_identities
    from .config import load_spec
    from .universe import dashboard_universe
    comps = dashboard_universe()
    resolve_identities(comps)
    ciks = {int(c.cik) for c in comps if getattr(c, "cik", None)}
    for o in load_spec("overrides.json").get("tickers", {}).values():
        ciks.update(int(x) for x in o.get("predecessor_ciks", []) or [])
    return sorted(ciks)


def _sec_json(sess, url: str) -> Optional[bytes]:
    """One data.sec.gov document (None when the registrant has no such document)."""
    for attempt in range(5):
        try:
            r = sess.get(url, retries=1)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            json.loads(r.content)
            return r.content
        except Exception as exc:
            if getattr(getattr(exc, "response", None), "status_code", None) == 404:
                return None
            last = exc
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"SEC document unavailable: {url}: {last}")


def sec_company_documents(sess, ciks: List[int], log=_log) -> dict:
    """Company facts and filing index of each monitored registrant from the SEC per-company APIs, packed into
    ``companyfacts.zip`` / ``submissions.zip`` with the member names of the SEC bulk archives, so the frozen
    readers (sources_sec.company_facts / submissions) read them unchanged. Replaces the two bulk archives of
    every SEC filer (about 3 GB) with the documents of the monitored registrants only."""
    import zipfile
    from . import sources_sec as SEC
    SEC.SEC_DIR.mkdir(parents=True, exist_ok=True)
    tmp_f, tmp_s = SEC.FACTS_ZIP.with_suffix(".zip.part"), SEC.SUBS_ZIP.with_suffix(".zip.part")
    n_f = n_s = size = 0
    with zipfile.ZipFile(tmp_f, "w", zipfile.ZIP_DEFLATED) as zf, zipfile.ZipFile(tmp_s, "w", zipfile.ZIP_DEFLATED) as zs:
        for i, cik in enumerate(ciks):
            name = f"CIK{cik:010d}.json"
            sub = _sec_json(sess, f"https://data.sec.gov/submissions/{name}")
            if sub is not None:
                zs.writestr(name, sub)
                n_s += 1
                size += len(sub)
                for extra in json.loads(sub).get("filings", {}).get("files", []):
                    page = _sec_json(sess, f"https://data.sec.gov/submissions/{extra['name']}")
                    if page is not None:
                        zs.writestr(extra["name"], page)
                        size += len(page)
            facts = _sec_json(sess, f"https://data.sec.gov/api/xbrl/companyfacts/{name}")
            if facts is not None:
                zf.writestr(name, facts)
                n_f += 1
                size += len(facts)
            if (i + 1) % 25 == 0:
                log(f"SEC company documents {i + 1}/{len(ciks)}")
    os.replace(tmp_f, SEC.FACTS_ZIP)
    os.replace(tmp_s, SEC.SUBS_ZIP)
    return {"registrants": len(ciks), "facts": n_f, "submissions": n_s, "mb": round(size / 1e6, 1)}


def _filter_fsds(src: Path, dst: Path, ciks: set) -> int:
    """Keep only the filings of ``ciks`` (sub.txt rows by registrant; pre.txt and num.txt rows by accession). The
    rows are copied byte for byte, so the frozen builders read them exactly as in the full quarterly archive."""
    import zipfile
    keep = set()
    tmp = dst.with_name(dst.name + ".part")
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zo:
        with zi.open("sub.txt") as fh, zo.open("sub.txt", "w") as out:
            hdr = fh.readline()
            out.write(hdr)
            cols = hdr.decode().rstrip("\r\n").split("\t")
            ia, ic = cols.index("adsh"), cols.index("cik")
            for line in fh:
                p = line.split(b"\t")
                try:
                    cik = int(p[ic])
                except (ValueError, IndexError):
                    continue
                if cik in ciks:
                    out.write(line)
                    keep.add(p[ia])
        for name in ("pre.txt", "num.txt"):
            with zi.open(name) as fh, zo.open(name, "w") as out:
                out.write(fh.readline())
                for line in fh:
                    if line.split(b"\t", 1)[0] in keep:
                        out.write(line)
    os.replace(tmp, dst)
    return len(keep)


def sync_fsds(sess, ciks: List[int], man: dict, changed: List[str], log=_log) -> List[str]:
    """Recheck the latest 4 held quarters and up to 8 least recently checked older quarters per refresh."""
    from . import sources_sec as SEC
    from .config import _sha256
    SEC.FSDS_DIR.mkdir(parents=True, exist_ok=True)
    want = set(ciks)
    if not want:
        raise ValueError("No monitored SEC registrants resolved")
    refilter = want != set(man.get("_fsds_ciks") or [])
    have = {p.stem for p in SEC.FSDS_DIR.glob("*.zip")}
    older = sorted(have)[:-4]
    review = set(sorted(have)[-4:] + sorted(older, key=lambda q: (man.get(f"sec/fsds/{q}", {}).get("checked_at", ""), q))[:8])
    cur = f"{datetime.now().year}q{(datetime.now().month - 1) // 3 + 1}"
    tmp = RAW_DIR / "tmp_fsds_full.zip"
    q = "2009q2"
    while q < cur:
        key = f"sec/fsds/{q}"
        prev = man.get(key) or {}
        path = SEC.FSDS_DIR / f"{q}.zip"
        if refilter or not prev or q not in have or q in review or path.stat().st_size == 0:
            url = SEC.FSDS_URL.format(q=q)
            time.sleep(0.15)                             # raw HEAD session is not rate-limited like the company APIs
            meta = _remote_meta(sess, url)
            if meta is None:
                if prev or q in have or _quarter_next(q) != cur:
                    raise RuntimeError(f"Missing historical FS Data Set: {q}")
                break                                    # only the most recently completed quarter may be pending
            if refilter or not prev.get("upstream_sha256") or _needs_download(path, meta, prev):
                _download(sess, url, tmp)
                try:
                    digest = _sha256(tmp)                 # SEC archive bytes, independent of local ZIP times/filter
                    old = prev.get("upstream_sha256")
                    reasons = []
                    if old and digest != old:
                        reasons.append("upstream revision")
                    if prev and refilter:
                        reasons.append("universe refilter")
                    if not old or reasons or not path.is_file() or path.stat().st_size == 0:
                        n = _filter_fsds(tmp, path, want)
                        reason = " + ".join(reasons) or ("new quarter" if not prev else "local rebuild")
                        prev = {**prev, "filings_kept": n, "last_download_reason": reason}
                        changed.append(key)
                        log(f"FS Data Sets {q}: {n} filings kept ({reason})")
                    else:
                        prev = {**prev, "last_download_reason": "upstream metadata only"}
                    prev["upstream_sha256"] = digest
                finally:
                    tmp.unlink(missing_ok=True)
            man[key] = {**prev, **meta, "checked_at": _now_iso()}
        q = _quarter_next(q)
    man["_fsds_ciks"] = sorted(want)
    return sorted(p.stem for p in SEC.FSDS_DIR.glob("*.zip"))


def refresh_cpi(log=_log) -> bool:
    """CPI table from the publishing agencies (cpi_official). A failed source keeps the shipped table."""
    cpi = PKG_DIR / "cpi_monthly.json"
    before = cpi.read_bytes()
    try:
        from . import cpi_official
        new = cpi_official.build(write=False)
        old = json.loads(before)
        size = lambda s: len(s.get("data") or {})
        shrunk = [k for k, s in old["series"].items() if size(new["series"].get(k) or {}) < size(s)]
        if shrunk:
            raise ValueError(f"CPI series shorter than the shipped table: {shrunk}")
        if {k: v["data"] for k, v in new["series"].items()} == {k: v["data"] for k, v in old["series"].items()}:
            return False                                 # same values: keep the file (no new commit)
        cpi.write_text(json.dumps(new, indent=1, sort_keys=True), encoding="utf-8")
        return True
    except Exception as exc:
        cpi.write_bytes(before)
        log(f"CPI refresh skipped ({type(exc).__name__}: {exc}); shipped table kept")
        return False


def refresh_sources(log=_log) -> dict:
    """Incremental update of the raw sources of the v1.2 snapshot, limited to the monitored companies where the
    source allows it. The derived stores are rebuilt from them on every run with the frozen builders."""
    import requests
    from . import sec_records as SR
    from . import sources_cvm as CVM
    from . import sources_fsds as F
    from . import sources_sec as SEC
    from .config import RateLimitedSession, sec_user_agent
    man = _manifest()
    changed: List[str] = []
    rl = RateLimitedSession(sec_user_agent(), min_interval=0.15, timeout=300)     # SEC only: declared contact
    sec = rl.session
    gen = requests.Session()
    gen.headers.update({"User-Agent": "financial-monitor"})                       # other public sources
    t0 = time.time()
    # Never silently keep an archive which was previously present but now returns 404.
    def sync_checked(sess, key, url, path, *, optional=False):
        previous = man.get(key)
        present = _sync(sess, key, url, path, man, changed)
        if man.get(key) is previous and (present or previous is not None or not optional):
            raise RuntimeError(f"Missing required or previously observed source: {key}")
        return present

    # --- CVM open data (first: the FCA securities file maps B3 tickers to CNPJ)
    # --- (annual archives are regenerated upstream when a filing or restatement arrives)
    year = datetime.now().year
    absent = []
    for kind, first in (("dfp", 2010), ("itr", 2011), ("fca", 2010)):
        folder = {"dfp": CVM.DFP_DIR, "itr": CVM.ITR_DIR, "fca": CVM.FCA_DIR}[kind]
        for y in range(first, year + 1):
            path = folder / f"{kind}_cia_aberta_{y}.zip"
            before = len(changed)
            key = f"cvm/{kind}/{y}"
            if not sync_checked(gen, key, f"{CVM.CVM_BASE}/DOC/{kind.upper()}/DADOS/{kind}_cia_aberta_{y}.zip", path, optional=True):
                absent.append(key)
            if len(changed) > before:
                for stale in (f"cvm_{kind}_{y}.pkl", f"cvm_itrq3_{y}.pkl" if kind == "itr" else None, f"cvm_{kind}_dmpl_{y}.pkl"):
                    if stale and (WORK_DIR / stale).exists():
                        (WORK_DIR / stale).unlink()
    man["_cvm_absent"] = absent
    sync_checked(gen, "cvm/cad", f"{CVM.CVM_BASE}/CAD/DADOS/cad_cia_aberta.csv", CVM.CAD_PATH)
    # --- SEC: ticker map, then the documents of the monitored registrants only
    sync_checked(sec, "sec/company_tickers.json", SEC.URLS["company_tickers.json"], SEC.TICKERS_JSON)
    SEC.ticker_to_cik.cache_clear()
    ciks = monitored_ciks()
    docs = sec_company_documents(rl, ciks, log)
    man["_sec_company_documents"] = {**docs, "fetched_at": _now_iso()}
    log(f"SEC company documents: {docs}")
    # --- SEC Financial Statement Data Sets (filtered store; bounded upstream revision checks)
    quarters = sync_fsds(sec, ciks, man, changed, log)
    # --- derived SEC stores, rebuilt every run from the filtered inputs with the frozen builders (fast)
    workers = min(6, os.cpu_count() or 2)
    log(f"build face-presentation index ({len(quarters)} quarters)")
    SEC.build_pre_db(SR.dictionary_tags(), quarters)
    log(f"build FS Data Sets extract for {len(ciks)} registrants")
    F.build(ciks, workers=workers, last_q=quarters[-1])
    log("build FS Data Sets supplement (filings absent from company facts)")
    SEC.build_num_supplement(workers=workers)
    man["_pre_quarters"] = quarters
    # --- Older IF.data clients cached transport failures as empty registries AND empty values.
    for p in WORK_DIR.glob("ifdata*.json"):
        try:
            if not json.loads(p.read_text(encoding="utf-8")):
                p.unlink()
        except Exception:
            p.unlink()
    # --- FDIC (context only): refresh monthly
    for p in WORK_DIR.glob("fdic_*.json"):
        if time.time() - p.stat().st_mtime > 25 * 86400:
            p.unlink()
    # --- CPI table (input of the inflation adjustment)
    if refresh_cpi(log):
        changed.append("cpi_monthly.json")
    man["_refreshed_at"] = _now_iso()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(MANIFEST, json.dumps(man, indent=1, sort_keys=True))
    log(f"sources ready in {time.time() - t0:.0f}s; changed: {', '.join(changed) or 'none'}")
    return {"changed": changed, "fsds_last_quarter": quarters[-1] if quarters else None, "sec_documents": docs}


def source_dates() -> dict:
    """Last-Modified of each upstream archive family, for the Data Quality panel."""
    man = _manifest()
    fam: Dict[str, str] = {}
    for k, v in man.items():
        if k.startswith("_") or not isinstance(v, dict):
            continue
        if k.startswith("sec/fsds/"):
            continue                                     # reported as the latest quarter held, below
        g = "/".join(k.split("/")[:2])
        ts = _lm_ts(v.get("last_modified"))
        if ts is not None:
            iso = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
            fam[g] = max(fam.get(g, ""), iso)
    if man.get("_pre_quarters"):
        fam["sec/fsds (latest quarter)"] = man["_pre_quarters"][-1]
    if (man.get("_sec_company_documents") or {}).get("fetched_at"):
        fam["sec/company APIs (fetched)"] = man["_sec_company_documents"]["fetched_at"][:10]
    return dict(sorted(fam.items()))


# ====================================================================== export (dashboard contract)
MODEL_LABEL = {"general": "General", "utility": "Utilities / real assets", "bank": "Banks", "insurer": "P&C insurer",
               "insurance_holding": "Insurance holding", "holding_lookthrough": "Look-through holding",
               "homebuilder": "Homebuilder", "rental": "Asset rental"}
VARIANT_LABEL = {"holding_nocap": "financial holding (P4)", "broker": "broker-dealer (P5)", "real_assets": "real assets",
                 "concession": "concession", "br_no_underwriting": "no structured underwriting data"}
DIM_LABEL = {
    "general": {"D1": "Profitability", "D2": "Cash quality", "D3": "Solidity", "D4": "Stability", "D5": "Growth & allocation"},
    "bank": {"D1": "Profitability", "D2": "Credit quality", "D3": "Capital", "D4": "Efficiency", "D5": "Stability"},
    "insurer": {"D1": "Profitability", "D2": "Underwriting", "D3": "Leverage", "D4": "Stability"},
    "insurance_holding": {"D1": "Profitability", "D3": "Leverage", "D4": "Stability"},
}
IND = {  # key: (label, unit, description)
    "roic": ("ROIC (USD, PPP)", "pct", "Return on invested capital, inflation-adjusted to USD terms"),
    "gpa": ("Gross profit / assets", "pct", "Gross profitability"),
    "accruals": ("Accruals / assets", "pct", "Net income minus cash from operations (less SBC), lower is better"),
    "fcf_consistency": ("FCF consistency", "pct", "Share of years with positive free cash flow (small-sample estimator)"),
    "fcf_nopat_10y": ("FCF / NOPAT (10y)", "pct", "Cumulative free cash flow over cumulative NOPAT"),
    "nd_ebitda": ("Net debt / EBITDA", "x", "Leverage"),
    "coverage": ("Interest coverage", "x", "EBIT / gross interest expense"),
    "liquidity": ("Liquidity & runway", "liq", "Refinancing capacity (cash + CFO over short-term debt); runway if cash burn"),
    "loss_freq": ("Loss frequency", "pct", "Share of loss years (small-sample estimator)"),
    "roic_rel_drawdown": ("ROIC relative drawdown", "ratio", "Depth of the worst ROIC year relative to the median"),
    "roe_rel_drawdown": ("ROE relative drawdown", "ratio", "Depth of the worst ROE year relative to the median"),
    "revenue_drawdown": ("Real revenue drawdown", "pct", "Largest fall of inflation-adjusted revenue from its peak"),
    "revenue_growth": ("Real revenue growth", "pct", "Trend growth of inflation-adjusted revenue per year"),
    "net_issuance": ("Net cash share issuance / invested capital", "pct", "Issuance proceeds less buybacks divided by invested capital, not a change in shares outstanding"),
    "roe": ("ROE (USD, PPP)", "pct", "Return on equity, inflation-adjusted to USD terms"),
    "ppop_provisions": ("Pre-provision profit / provisions", "x", "(Pre-tax income + provisions) / provisions"),
    "npl": ("Non-performing loans", "pct", "E-H share (BCB) or nonaccrual loans / loans (SEC)"),
    "problem_assets": ("Problem assets (Res. 4.966)", "pct", "Problem assets / domestic credit portfolio (BCB IF.data)"),
    "capital_buffer": ("CET1 buffer", "pp", "CET1 ratio minus the entity's own requirement"),
    "equity_assets": ("Equity / assets", "pct", "Book leverage"),
    "equity_assets_ins": ("Equity / assets", "pct", "Book leverage"),
    "cost_income": ("Cost / income", "pct", "Operating efficiency, lower is better"),
    "net_capital_coverage": ("Net capital coverage", "x", "Regulatory net capital over the requirement (binding entity)"),
    "combined_ratio": ("Combined ratio", "pct", "Losses and expenses over earned premiums"),
    "premiums_equity": ("Premiums / equity", "x", "Underwriting leverage"),
    "holding_leverage": ("Net debt / dividends received", "x", "Holding leverage"),
}
FIELD = {"op_lease_liab": "operating lease liability", "lease_liab": "lease liability", "lt_provisions": "long-term provisions",
         "debt_total": "total debt", "capex": "capex", "da": "depreciation & amortization", "sbc": "share-based compensation",
         "buybacks": "buybacks", "issuance": "share issuance", "equity_income": "equity-method income",
         "lease": "lease liability"}


def _f(x):
    """Snapshot numbers -> JSON-safe (infinities kept as strings)."""
    if isinstance(x, float):
        if not math.isfinite(x):
            return "inf" if x > 0 else "-inf"
        return round(x, 6)
    if x in ("inf", "-inf", "Infinity", "-Infinity"):
        return "inf" if not str(x).startswith("-") else "-inf"
    return x


def _months(a: str, b: datetime) -> Optional[int]:
    try:
        d = datetime.strptime(a[:10], "%Y-%m-%d")
        return (b.year - d.year) * 12 + (b.month - d.month)
    except Exception:
        return None


def _status(v: dict) -> str:
    if v.get("rating") == "—":
        return "not_company"
    if v.get("na_reason") or not isinstance(v.get("rating"), int):
        return "na"
    d = v.get("display") or ""
    return "indeterminate" if "Indeterminate" in d else ("limited" if "limited" in d else "determined")


def _basis(key: str, v: dict, cyc: bool, reg: dict) -> str:
    """Period and data age of one indicator, so annual, TTM and regulatory figures are never confused."""
    fy = (v.get("last_fy") or "")[:10]
    n = v.get("n_years")
    tt = v.get("ttm") or {}
    q_end = tt.get("q_end")
    ttm_req = bool(v.get("ttm_required"))
    if ttm_req and q_end:
        t_part = f"TTM to {q_end}"
    elif ttm_req and v.get("ttm_available"):
        t_part = "TTM from the latest quarterly filing"
    elif ttm_req:
        t_part = "TTM missing: worst/best-case interval"
    else:
        t_part = f"latest FY {fy}"
    if key in ("roic", "gpa", "roe"):
        if n and n < 6:
            return f"Short history: median of {n} fiscal years and {t_part} (median alone if recent gain is an outlier)"
        return f"Blend of {n} fiscal years (median) + last 3 years + {t_part}"
    if key == "nd_ebitda":
        if cyc:
            return f"Net debt at FY {fy} / average EBITDA of the last 3 fiscal years (cyclical)"
        return f"Net debt and EBITDA, {t_part}" if ttm_req else f"Net debt and EBITDA, FY {fy}"
    if key == "liquidity":
        basis = f"Cash, short-term debt and CFO, {t_part}" if ttm_req else f"Cash, short-term debt and CFO, FY {fy}"
        if v.get("t4b"):
            run = v["t4b"]["cash_runway"]
            cash = "unavailable" if run is None else "no cash deficit" if run == "inf" or run == math.inf else f"{run:.2f} years"
            return f"{basis}. Scored runway includes SBC. Separate T4b cash runway (CFO minus all capex): {cash}."
        return basis
    if key == "coverage":
        return f"EBIT / interest, FY {fy}"
    if key == "accruals":
        return f"Average of the last {min(3, n or 3)} fiscal years (to FY {fy})"
    if key == "net_issuance":
        return f"Last {min(5, n or 5)} fiscal years (to FY {fy})"
    if key in ("fcf_consistency", "loss_freq", "roic_rel_drawdown", "roe_rel_drawdown", "revenue_drawdown", "revenue_growth", "fcf_nopat_10y"):
        return f"{n} fiscal years (to FY {fy})"
    if key == "capital_buffer":
        cap = v.get("capital") or {}
        return f"Regulatory data-base {cap.get('date') or '—'} · {cap.get('entity') or ''}".strip(" ·")
    if key == "problem_assets":
        src = ((reg or {}).get("npl_4966") or {}).get("source") or "BCB IF.data report 16"
        return src
    if key == "npl":
        src = ((reg or {}).get("npl") or {}).get("source")
        return src or f"Nonaccrual loans / loans, FY {fy}"
    if key == "net_capital_coverage":
        nc = v.get("net_capital") or {}
        return f"Broker-dealer net capital, {nc.get('date') or nc.get('period') or 'latest filing'}"
    return f"FY {fy}"


def _notes(v: dict) -> List[dict]:
    """Human-readable data notes: proxies, carried annual balances, derivations, bounds, gaps, rules."""
    flags = list(v.get("flags") or [])
    fy = (v.get("last_fy") or "")[:10]
    q_end = (v.get("ttm") or {}).get("q_end")
    out: List[dict] = []

    def add(kind, text):
        if not any(o["text"] == text for o in out):
            out.append({"kind": kind, "text": text})
    carried = sorted({f.replace("ttm_carry_forward_", "").replace("open_", "") for f in flags if f.startswith("ttm_carry_forward_")})
    if carried:
        add("carry_forward", "Annual balance carried into the TTM (P3): " + ", ".join(FIELD.get(x, x) for x in carried) +
            f" from FY {fy} (closing and opening balances), not disclosed in the quarterly filing" +
            (f" to {q_end}" if q_end else "") + ". These are not quarterly observations.")
    if "interest_proxy_contractual" in flags:
        add("proxy", "Interest proxy (P1): contractual interest payable in the next 12 months, from the 10-K debt note. "
                     "Interest expense is not reported for these years; this is not a reported expense.")
    if "interest_proxy_paid" in flags:
        add("proxy", "Interest proxy (P1): cash interest paid (cash-flow supplemental disclosure) in years without a "
                     "reported interest expense. Not a reported expense.")
    if "ipo_two_years" in flags:
        add("history", "Short history (P6): two complete fiscal years plus TTM, including audited prospectus statements. "
                       "Rating capped at 3★.")
    if "npl_4966_problem_assets" in flags:
        add("regulatory", "Credit quality (P2): problem assets under Res. CMN 4.966 replace the discontinued E–H share "
                          "(different criteria; own anchors).")
    if any(f.startswith("v12_p7") for f in flags):
        add("model", "Operating earnings (P7): gains and losses on investments and digital assets are removed from pre-tax "
                     "income and EBIT (21% statutory tax). Annual statements only (no TTM).")
    if any(f.startswith("v12_p7_face") for f in flags):
        add("derived", "Debt, cash or short-term investments read from the face balance sheet by segment; segments proven "
                       "to add up to total assets.")
    if any(f.startswith("v12_p4") for f in flags):
        add("model", "Financial holding (P4): consolidated indicators of the holding itself; subsidiaries are not mixed in.")
    if "ebit_derived" in flags:
        add("derived", "EBIT derived by accounting identity (pre-tax income plus interest expense) in some years.")
    if "pretax_derived" in flags:
        add("derived", "Pre-tax income derived by accounting identity in some years.")
    if "interest_net_lower_bound" in flags:
        add("bound", "Interest expense bounded from below by net interest expense (provable bound; worst case used).")
    if "interest_upper_bound_face" in flags:
        add("bound", "Interest expense bounded by a face-statement total (provable bound).")
    if "op_lease_from_face_identity" in flags:
        add("derived", "Finance lease obtained from the face lease total minus the operating lease (identity).")
    if "roic_drawdown_interval" in flags or "gpa_interval_years" in flags:
        add("bound", "Some yearly values are intervals (missing components); worst case used in the rating.")
    if "cpi_extrapolated" in flags:
        add("data", "Inflation index extrapolated for months not yet published (real growth and USD adjustment).")
    if "individual_statements" in flags:
        add("data", "Parent-only (individual) statements in some years: no consolidated statements filed.")
    if any(f in flags for f in ("sbc_from_notes", "sbc_from_dmpl", "sbc_expense_concept")):
        add("derived", "Share-based compensation taken from the notes, the DMPL or the expense concept (not the cash-flow line).")
    if "taxonomy_switch" in flags:
        add("data", "Reporting taxonomy changed within the window (US GAAP / IFRS).")
    if any(f.startswith("predecessor_cik") for f in flags):
        add("data", "Older fiscal years come from a predecessor registrant.")
    if "provisions_ifrs9_wording" in flags:
        add("derived", "Credit-loss provisions identified by the IFRS 9 wording of the statement line.")
    gaps = sorted({f.replace("gap_open_", "gap_").replace("gap_", "").split("_component")[0].split("_within")[0]
                   .split("_follows")[0] for f in flags if f.startswith("gap_")})
    if gaps:
        names = sorted({FIELD.get(g.split("_")[0] if g.startswith(("debt_", "capex")) and g not in FIELD else g,
                                  g.replace("_", " ")) for g in gaps})
        add("gap", "Missing data treated as gaps (scored 0 in the conservative score, never assumed): " + ", ".join(names) + ".")
    return out


def _indicators(v: dict, cyc: bool, reg: dict) -> List[dict]:
    out = []
    for key, i in (v.get("indicators") or {}).items():
        val = i.get("value")
        pi, ps = i.get("points_inf"), i.get("points_sup")
        if val == "inapplicable":
            state = "inapplicable"
        elif val is None or (isinstance(val, dict) and all(x is None for x in val.values())):
            state = "gap"
        elif pi != ps:
            state = "interval"
        else:
            state = "observed"
        if isinstance(val, dict):
            val = {k: _f(x) for k, x in val.items()}
        out.append({"key": key, "dim": i.get("dimension"), "weight": i.get("weight"),
                    "value": _f(val), "pts": [_f(pi), _f(ps)], "state": state, "basis": _basis(key, v, cyc, reg),
                    **{k: i[k] for k in ("tags", "provenance") if i.get(k)}})
    order = {"D1": 1, "D2": 2, "D3": 3, "D4": 4, "D5": 5}
    return sorted(out, key=lambda x: (order.get(x["dim"], 9), -(x["weight"] or 0)))


def _capital(v: dict) -> Optional[dict]:
    cap = v.get("capital")
    if not cap or cap.get("cet1") is None:
        return None
    keep = ("cet1", "requirement", "date", "entity", "approach", "regime", "source", "requirement_basis", "entity_consistency", "form")
    out = {k: _f(cap.get(k)) for k in keep if cap.get(k) is not None}
    if cap.get("requirement") is not None:
        out["buffer_pp"] = _f(cap["cet1"] - cap["requirement"])
    return out


TOKEN = {"ttm_carry_forward_op_lease_liab": "annual operating lease liability carried into the TTM (P3)",
         "ttm_carry_forward_lease_liab": "annual lease liability carried into the TTM (P3)",
         "ttm_carry_forward_lt_provisions": "annual long-term provisions carried into the TTM (P3)",
         "interest_proxy_contractual": "contractual interest used as interest proxy (P1)",
         "interest_proxy_paid": "cash interest paid used as interest proxy (P1)",
         "ipo_two_years": "two fiscal years plus TTM, prospectus statements included (P6)",
         "ebit_derived": "EBIT derived by accounting identity", "pretax_derived": "pre-tax income derived by accounting identity",
         "interest_net_lower_bound": "interest bounded by net interest", "interest_upper_bound_face": "interest bounded by a face total",
         "coverage": "interest coverage"}


def _human_reason(r: str) -> str:
    """Engine confidence reasons -> readable text (field tokens replaced; opening balances merged with closing ones)."""
    if ": " not in r or "(" in r.split(": ", 1)[0]:
        return r
    head, tail = r.split(": ", 1)
    toks = [t.strip() for t in tail.split(",")]
    if not all(t and " " not in t for t in toks):
        return r
    out = []
    for t in toks:
        h = TOKEN.get(t.replace("_open_", "_"), t.replace("_", " "))
        if h not in out:
            out.append(h)
    return f"{head}: {'; '.join(out)}"


def _fp(v: dict) -> str:
    """Fingerprint of the inputs that justify a rating change (new filing, restatement, regulatory data-base)."""
    keep = {"years": v.get("years"), "ttm": v.get("ttm"), "capital": (v.get("capital") or {}).get("date"),
            "last_fy": v.get("last_fy"), "reg": json.dumps((v.get("regulatory") or {}), sort_keys=True, default=str)[:4000]}
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:16]


def export(payload: dict, built_at: Optional[str] = None) -> dict:
    """Export a snapshot from this exact runtime (one record per configured asset)."""
    from .universe import dashboard_universe
    if payload.get("methodology_version") != VERSION:
        raise ValueError(f"Will not relabel snapshot {payload.get('methodology_version')} as {VERSION}")
    integ = methodology_integrity()
    source = payload.get("provenance") or {}
    if not integ["ok"] or (source.get("spec_sha256"), source.get("code_sha256")) != (integ["spec_sha256"], integ["frozen_code_sha256"]):
        raise ValueError("Snapshot provenance does not match the verified runtime; rebuild before exporting")
    cyc = {c.ticker: bool(getattr(c, "cyclical", False)) for c in dashboard_universe()}
    now = datetime.now()
    comps = {}
    for t, c in payload["companies"].items():
        v = (c.get("versions") or {}).get("L5") or {}
        st = _status(v)
        rec = {"name": c.get("name"), "market": c.get("market"), "status": st}
        if st == "not_company":
            comps[t] = rec
            continue
        if st == "na":
            rec["na_reason"] = v.get("na_reason") or "insufficient information"
            comps[t] = rec
            continue
        model = v.get("model") or c.get("base_model")
        reg = v.get("regulatory") or {}
        age = _months(v.get("last_fy") or "", now)
        rec.update({
            "rating": v.get("rating"), "rating_max": v.get("rating_max"), "display": v.get("display"),
            "score": [_f(v.get("s_inf")), _f(v.get("s_sup"))], "coverage": _f(v.get("coverage")),
            "confidence": v.get("confidence"), "confidence_reasons": [_human_reason(r) for r in v.get("confidence_reasons") or []],
            "model": model, "model_label": MODEL_LABEL.get(model, model), "variant": v.get("variant"),
            "variant_label": VARIANT_LABEL.get(v.get("variant")), "n_years": v.get("n_years"),
            "last_fy": (v.get("last_fy") or "")[:10] or None, "fy_age_months": age,
            "stale": None if age is None else age > STALE_FY_MONTHS,
            "ttm": {"required": bool(v.get("ttm_required")), "available": bool(v.get("ttm_available")),
                    "q_end": (v.get("ttm") or {}).get("q_end"), "required_end": (v.get("ttm") or {}).get("required_end")},
            "near_threshold": bool(v.get("near_threshold")), "short_history": bool(v.get("short_history")),
            "limiters": [{k: l.get(k) for k in ("code", "kind", "level", "reason")} for l in (v.get("limiters") or [])],
            "dimensions": [{"key": d, "label": DIM_LABEL.get(model, DIM_LABEL["general"]).get(d, d), "inf": _f(x.get("inf")),
                            "sup": _f(x.get("sup")), "weight": x.get("weight")} for d, x in sorted((v.get("dimensions") or {}).items())],
            "indicators": _indicators(v, cyc.get(t, False), reg),
            "notes": _notes(v), "rules": v.get("v12_rules") or [],
            "data_fp": _fp(v),
        })
        if c.get("lookthrough"):
            rec["lookthrough"] = c["lookthrough"]
            rec["caps"] = v.get("caps") or []
            rec["holding_cap"] = v.get("holding_cap")
        if v.get("t4b"):
            rec["t4b"] = {k: _f(x) for k, x in v["t4b"].items()}
        cap = _capital(v)
        if cap:
            rec["capital"] = cap
        if v.get("net_capital"):
            nc = v["net_capital"]
            rec["net_capital"] = {k: _f(nc.get(k)) for k in ("coverage", "binding_entity", "aggregate", "date", "source") if nc.get(k) is not None}
        comps[t] = rec
    counts: Dict[str, int] = {}
    for r in comps.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"schema": SCHEMA, "feature": "fundamentals", "methodology_version": VERSION, "freeze_tag": integ.get("tag"),
            "spec_sha256": integ["spec_sha256"], "frozen_code_sha256": integ["frozen_code_sha256"],
            "built_at": built_at or payload.get("built_at"), "refreshed_at": _now_iso(),
            "data_view": payload.get("view"), "ifdata_quarter": payload.get("ifdata_quarter"), "sources": source_dates(),
            "price_free": True, "indicator_meta": {k: {"label": a, "unit": b, "desc": c} for k, (a, b, c) in IND.items()},
            "counts": dict(sorted(counts.items())), "companies": dict(sorted(comps.items()))}


# ====================================================================== acceptance checks
def _rated(c: dict) -> bool:
    return c.get("status") in ("determined", "limited", "indeterminate")


def _t4b_migration(old, new):
    """The only approved relaxation is a former T4b cap with otherwise unchanged risk gates and scores."""
    def other_gates(record):
        return {(l.get("code"), l.get("level"), l.get("kind")) for l in record.get("limiters", [])
                if l.get("code") not in ("T4b", "score", "requirements", "history")}
    return (old.get("rating") == 2 and new.get("rating", 0) > 2 and new.get("t4b") is not None
            and old.get("score") == new.get("score") and old.get("dimensions") == new.get("dimensions")
            and other_gates(old) == other_gates(new)
            and any(l.get("code") == "T4b" and l.get("level") == 2 for l in old.get("limiters", []))
            and not any(l.get("code") == "T4b" for l in new.get("limiters", [])))


def validate(cand: dict, prev: Optional[dict], universe: Optional[List[str]] = None, errors: Optional[Dict[str, str]] = None,
             *, existing_publication: bool = False) -> dict:
    """Acceptance criteria of the v1.0 plan (13), checked before a refresh is published."""
    problems, warnings = [], []
    integ = methodology_integrity()
    try:
        validate_export(cand)
    except (ValueError, TypeError) as exc:
        return {"ok": False, "problems": [str(exc)], "warnings": [], "rated": 0, "in_scope": 0, "integrity": integ}
    if cand.get("methodology_version") != VERSION or cand.get("schema") != SCHEMA:
        problems.append("schema or methodology version mismatch")
    if (cand.get("spec_sha256"), cand.get("frozen_code_sha256")) != (integ["spec_sha256"], integ["frozen_code_sha256"]):
        # The read-only command can recognize the exact pre-cleanup publication.
        # Refresh, export and every new candidate must have the current code digest.
        retained = existing_publication and hashlib.sha256(
            json.dumps(cand, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        ).hexdigest() == json.loads(RUNTIME.read_text(encoding="utf-8")).get("retained_publication_sha256")
        if not retained:
            problems.append("export does not identify the verified specification and code")
        else:
            warnings.append("Existing publication matches the pinned pre-cleanup snapshot; no new export was performed")
    if not integ["ok"]:
        problems.append(f"methodology files differ from v{VERSION} (spec_ok={integ['spec_ok']}, changed={integ['code_files_changed']})")
    comps = cand.get("companies") or {}
    if universe is not None:
        missing = sorted(set(universe) - set(comps))
        if missing:
            problems.append(f"{len(missing)} configured assets missing from the export: {missing[:10]}")
        extra = sorted(set(comps) - set(universe))
        if extra:
            problems.append(f"unconfigured assets in the export: {extra[:10]}")
    from collections import Counter
    if cand.get("counts") != dict(Counter(c["status"] for c in comps.values())):
        problems.append("summary counts differ from the final company records")
    for t, c in comps.items():
        if c.get("status") in ("determined", "limited", "indeterminate"):
            r, m = c.get("rating"), c.get("rating_max")
            if type(r) is not int or type(m) is not int or not 1 <= r <= m <= 5:
                problems.append(f"{t}: invalid rating {r}/{m}")
            if c.get("status") != ("determined" if r == m else "limited" if m == r + 1 else "indeterminate"):
                problems.append(f"{t}: status inconsistent with star interval")
            tt = c.get("ttm") or {}
            if tt.get("available") and (not tt.get("required") or not tt.get("q_end")):
                problems.append(f"{t}: TTM must identify its actual end date")
    n_rated = sum(_rated(c) for c in comps.values())
    n_scope = sum(c.get("status") != "not_company" for c in comps.values()) or 1
    errs = errors or {}
    if len(errs) > MAX_ERROR_SHARE * n_scope:
        problems.append(f"pipeline errors in {len(errs)} companies (> {MAX_ERROR_SHARE:.0%})")
    elif errs:
        warnings.append(f"pipeline errors in {len(errs)} companies: {sorted(errs)[:10]}")
    big = []
    if prev and prev.get("companies"):
        p = prev["companies"]
        p_rated = sum(_rated(c) for c in p.values())
        p_scope = sum(c.get("status") != "not_company" for c in p.values()) or 1
        if n_rated / n_scope < p_rated / p_scope - MAX_COVERAGE_DROP:
            problems.append(f"rated coverage fell from {p_rated}/{p_scope} to {n_rated}/{n_scope}")
        for t, c in comps.items():
            o = p.get(t) or {}
            same_data = c.get("data_fp") == o.get("data_fp")
            if same_data and prev.get("methodology_version") == VERSION and o.get("t4b") and c.get("t4b"):
                same_data = all(o["t4b"].get(k) == c["t4b"].get(k) for k in ("period_end", "funds", "cfo", "capex"))
            if _rated(o) and _rated(c) and abs(c["rating"] - o["rating"]) >= 2 and same_data:
                if prev.get("methodology_version") in ("1.2", "1.2.1", "1.2.2") and VERSION == "1.2.3" and _t4b_migration(o, c):
                    warnings.append(f"{t}: approved change from a binding T4b cap to a financing advisory")
                else:
                    big.append(t)
            if _rated(o) and not _rated(c) and t not in errs:
                warnings.append(f"{t}: rated before, now N/A ({c.get('na_reason')})")
        if big:
            problems.append(f"rating moved by 2 or more stars without new data: {big}")
    return {"ok": not problems, "problems": problems, "warnings": warnings, "rated": n_rated, "in_scope": n_scope,
            "integrity": integ}


def _carry_forward(cand: dict, prev: Optional[dict], errors: Dict[str, str]) -> List[str]:
    """A company that fails in this refresh keeps its last valid record, flagged with the date it comes from."""
    kept = []
    if not prev or prev.get("methodology_version") != cand.get("methodology_version"):
        return kept
    for t, why in errors.items():
        o = (prev.get("companies") or {}).get(t)
        if o and _rated(o):
            age = _months(o.get("last_fy") or "", datetime.now())
            cand["companies"][t] = {**o, "fy_age_months": age, "stale": None if age is None else age > STALE_FY_MONTHS,
                                    "carried_forward": {"from": o.get("carried_forward", {}).get("from") or prev.get("refreshed_at"),
                                                        "methodology_version": prev["methodology_version"], "reason": why[:200]}}
            kept.append(t)
    if kept:
        from collections import Counter
        cand["counts"] = dict(sorted(Counter(c["status"] for c in cand["companies"].values()).items()))
    return kept


def _summary(report: dict) -> str:
    lines = [f"## Fundamentals refresh (methodology v{VERSION})", "",
             f"- Result: **{'validated and written locally (remote not confirmed)' if report.get('published') else ('dry run: validated, not written' if report.get('dry_run') and report.get('ok') else 'not published (last valid file kept)')}**",
             f"- Rated companies: {report.get('rated')} of {report.get('in_scope')} in scope",
             f"- Sources changed: {', '.join(report.get('changed') or []) or 'none'}"]
    for k in ("problems", "warnings", "carried_forward"):
        if report.get(k):
            lines.append(f"- {k.replace('_', ' ').capitalize()}: " + "; ".join(map(str, report[k]))[:3000])
    return "\n".join(lines) + "\n"


def _prepare_candidate(payload, prev, selfcheck):
    from . import run12
    errors = {t: v["versions"]["L5"]["na_reason"] for t, v in payload["companies"].items()
              if str(((v.get("versions") or {}).get("L5") or {}).get("na_reason") or "").startswith("pipeline error")}
    cand = export(payload)
    kept = _carry_forward(cand, prev, errors)
    rep = validate(cand, prev, _configured(), errors)
    if errors and prev and prev.get("methodology_version") != VERSION:
        rep["ok"] = False
        rep["problems"].append("incomplete version migration: keep the previous complete snapshot")
    if selfcheck and rep["ok"]:
        _log(f"property tests (selfcheck v{VERSION})")
        from . import selfcheck as checks
        run12.activate()
        sc = checks.run(out_name="selfcheck_pipeline.json", verbose=False)
        bad = {k: len(v["violations"]) for k, v in sc.items() if isinstance(v, dict) and v.get("violations")}
        flags = {k: v.get("ok") for k, v in sc.items() if isinstance(v, dict) and "ok" in v and v.get("ok") is False}
        if bad or flags:
            rep["ok"] = False
            rep["problems"].append(f"selfcheck failed: violations={bad} checks={flags}")
        rep["selfcheck"] = {k: (v["tests"], len(v["violations"])) for k, v in sc.items() if isinstance(v, dict) and "tests" in v}
    rep["carried_forward"] = kept
    return cand, rep


def refresh(offline: bool = False, selfcheck: bool = True, dry_run: bool = False) -> int:
    """Exit codes: 0 published or unchanged, 2 validation failed (last valid file kept), 1 infrastructure error."""
    from . import run12
    t0 = time.time()
    integ = methodology_integrity()
    if not integ["ok"]:
        _log(f"methodology integrity check failed: {integ}")
        return 2
    prev = json.loads(PUBLISHED.read_text(encoding="utf-8")) if PUBLISHED.exists() else None
    src = {"changed": []} if offline else refresh_sources()
    _log(f"build v{VERSION} snapshot")
    cand, rep = _prepare_candidate(run12.snapshot(), prev, selfcheck)
    rep.update({"changed": src.get("changed"), "elapsed_s": round(time.time() - t0), "dry_run": dry_run})
    cand_path = OUT_DIR / "fundamentals_candidate.json"
    _atomic_write(cand_path, json.dumps(cand, ensure_ascii=False, separators=(",", ":")))
    if rep["ok"] and not dry_run:
        _atomic_write(PUBLISHED, json.dumps(cand, ensure_ascii=False, indent=1) + "\n")
        rep["published"] = True
    (OUT_DIR / "fundamentals_refresh_report.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
    text = _summary(rep)
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0 if rep["ok"] else 2


def _configured() -> List[str]:
    from .universe import dashboard_universe
    return [c.ticker for c in dashboard_universe()]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fundamentals.pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refresh")
    r.add_argument("--offline", action="store_true", help="skip downloads (use the local cache)")
    r.add_argument("--no-selfcheck", action="store_true")
    r.add_argument("--dry-run", action="store_true", help="run every step but do not replace fundamentals.json")
    e = sub.add_parser("export")
    e.add_argument("--snapshot", default=str(OUT_DIR / "snapshot_v12.json"))
    e.add_argument("--publish", action="store_true", help="validate and write fundamentals.json")
    sub.add_parser("validate")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "refresh":
        try:
            return refresh(offline=a.offline, selfcheck=not a.no_selfcheck, dry_run=a.dry_run)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            _log(f"refresh failed ({type(exc).__name__}: {exc}); the published fundamentals.json is unchanged")
            return 1
    if a.cmd == "export":
        payload = json.loads(Path(a.snapshot).read_text(encoding="utf-8"))
        prev = json.loads(PUBLISHED.read_text(encoding="utf-8")) if PUBLISHED.exists() else None
        cand, rep = _prepare_candidate(payload, prev, selfcheck=a.publish)
        print(json.dumps({k: rep[k] for k in ("ok", "problems", "warnings", "rated", "in_scope")}, indent=1))
        if a.publish and rep["ok"]:
            _atomic_write(PUBLISHED, json.dumps(cand, ensure_ascii=False, indent=1) + "\n")
            print(f"written {PUBLISHED}")
        return 0 if rep["ok"] else 2
    if a.cmd == "validate":
        cur = json.loads(PUBLISHED.read_text(encoding="utf-8"))
        rep = validate(cur, None, _configured(), existing_publication=True)
        print(json.dumps({k: rep[k] for k in ("ok", "problems", "warnings", "rated", "in_scope")}, indent=1))
        return 0 if rep["ok"] else 2
    if a.cmd == "status":
        cur = json.loads(PUBLISHED.read_text(encoding="utf-8")) if PUBLISHED.exists() else {}
        print(json.dumps({k: cur.get(k) for k in ("methodology_version", "built_at", "refreshed_at", "counts", "sources")}, indent=1))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
