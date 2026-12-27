"""Full Financial Statement Data Sets extract for the dashboard universe (v1.1.2 coverage release).

SEC company facts carry only standard-taxonomy, non-dimensional facts. The quarterly Financial Statement
Data Sets (sub/pre/num) also carry each filing's company-specific (extension) elements, its dimensional
facts and the full face-statement presentation (line order, statement, label). This module keeps, for a
given set of CIKs, every row of those three files for their periodic filings, in one SQLite store.

Source: https://www.sec.gov/dera/data/financial-statement-data-sets (same zips as sources_sec.FSDS_DIR).
Every value keeps its accession number, so it can be traced back to the filing on EDGAR.
"""
from __future__ import annotations

import re
import sqlite3
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .sources_sec import FSDS_DIR, SEC_DIR, fsds_quarters

DASH_DB = SEC_DIR / "fsds_dash.sqlite"
ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
QUARTER_FORMS = {"10-Q", "10-Q/A"}
FIRST_ANNUAL_Q = "2014q1"
FIRST_QUARTER_Q = "2023q1"


def _read_sub(z: zipfile.ZipFile, ciks: set, forms: set) -> List[list]:
    out = []
    with z.open("sub.txt") as fh:
        hdr = fh.readline().decode().rstrip("\r\n").split("\t")
        ix = {k: hdr.index(k) for k in ("adsh", "cik", "name", "sic", "form", "period", "fy", "fp", "filed", "fye", "instance")}
        for line in fh:
            p = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
            try:
                cik = int(p[ix["cik"]])
            except ValueError:
                continue
            if cik in ciks and p[ix["form"]] in forms:
                out.append([p[ix[k]] for k in ("adsh", "cik", "name", "sic", "form", "period", "fy", "fp", "filed", "fye", "instance")])
    return out


def _scan_quarter(args) -> Dict[str, list]:
    q, ciks, forms = args
    path = FSDS_DIR / f"{q}.zip"
    if not path.exists():
        return {"q": q, "sub": [], "pre": [], "num": []}
    with zipfile.ZipFile(path) as z:
        sub = _read_sub(z, ciks, forms)
        want = {r[0].encode() for r in sub}
        pre, num = [], []
        if want:
            with z.open("pre.txt") as fh:
                hdr = fh.readline().decode().rstrip("\r\n").split("\t")
                ix = {k: hdr.index(k) for k in ("adsh", "report", "line", "stmt", "inpth", "tag", "version", "plabel", "negating")}
                for line in fh:
                    if line[:20] not in want:
                        continue
                    p = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
                    pre.append([p[ix[k]] for k in ("adsh", "report", "line", "stmt", "inpth", "tag", "version", "plabel", "negating")])
            with z.open("num.txt") as fh:
                hdr = fh.readline().decode().rstrip("\r\n").split("\t")
                cols = ["adsh", "tag", "version", "ddate", "qtrs", "uom", "segments", "coreg", "value"]
                ix = {k: (hdr.index(k) if k in hdr else None) for k in cols}
                for line in fh:
                    if line[:20] not in want:
                        continue
                    p = line.decode("utf-8", "replace").rstrip("\r\n").split("\t")
                    row = [(p[ix[k]] if ix[k] is not None and ix[k] < len(p) else "") for k in cols]
                    if not row[8]:
                        continue
                    num.append(row)
    return {"q": q, "sub": sub, "pre": pre, "num": num}


def build(ciks: Iterable[int], workers: int = 6, last_q: Optional[str] = None) -> Path:
    """Rebuild the store for ``ciks`` (idempotent). Annual forms from 2014, 10-Q from 2023."""
    ciks = {int(c) for c in ciks}
    qs = fsds_quarters(FIRST_ANNUAL_Q, last_q or sorted(p.stem for p in FSDS_DIR.glob("*.zip"))[-1])
    jobs = [(q, ciks, ANNUAL_FORMS | (QUARTER_FORMS if q >= FIRST_QUARTER_Q else set())) for q in qs]
    tmp = DASH_DB.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.execute("CREATE TABLE sub (accn TEXT PRIMARY KEY, cik INTEGER, name TEXT, sic TEXT, form TEXT, period TEXT, fy TEXT,"
                " fp TEXT, filed TEXT, fye TEXT, instance TEXT, quarter TEXT)")
    con.execute("CREATE TABLE pre (accn TEXT, report INTEGER, line INTEGER, stmt TEXT, inpth INTEGER, tag TEXT, version TEXT,"
                " plabel TEXT, negating INTEGER)")
    con.execute("CREATE TABLE num (accn TEXT, tag TEXT, version TEXT, ddate TEXT, qtrs INTEGER, uom TEXT, segments TEXT,"
                " coreg TEXT, value REAL)")
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(_scan_quarter, jobs):
            con.executemany("INSERT OR REPLACE INTO sub VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [r + [res["q"]] for r in res["sub"]])
            con.executemany("INSERT INTO pre VALUES (?,?,?,?,?,?,?,?,?)", res["pre"])
            con.executemany("INSERT INTO num VALUES (?,?,?,?,?,?,?,?,?)",
                            [r[:4] + [int(r[4] or 0)] + r[5:8] + [float(r[8])] for r in res["num"]])
            con.commit()
    con.execute("CREATE INDEX ix_num_accn ON num(accn)")
    con.execute("CREATE INDEX ix_pre_accn ON pre(accn)")
    con.execute("CREATE INDEX ix_sub_cik ON sub(cik)")
    con.commit()
    con.close()
    tmp.replace(DASH_DB)
    return DASH_DB


_CON = None


def con() -> Optional[sqlite3.Connection]:
    global _CON
    if not DASH_DB.exists():
        return None
    if _CON is None:
        _CON = sqlite3.connect(f"file:{DASH_DB.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    return _CON


# ------------------------------------------------------------------ v1.1.2 uses
BLANK_CHECK_SIC = "6770"


def presented_full(cik: int) -> Dict[str, set]:
    """accession -> standard-taxonomy tags presented on its face statements (all tags, not only dictionary tags)."""
    c = con()
    out: Dict[str, set] = {}
    if c is None:
        return out
    for accn, tag, ver in c.execute("SELECT p.accn, p.tag, p.version FROM pre p JOIN sub s ON s.accn = p.accn "
                                    "WHERE s.cik = ? AND p.stmt IN ('BS','IS','CF','CI','EQ')", (int(cik),)):
        if ver.startswith("us-gaap") or ver.startswith("ifrs"):
            out.setdefault(accn, set()).add(tag)
    return out


# labels of cash-flow lines that could carry an optional field: an unrecognised line with such a label blocks the
# 'not presented -> zero' rule for that field (the field then follows the evidence rule)
SUSPECT_LABELS = {
    "sbc": re.compile(r"compensation|stock[- ]based|share[- ]based|equity[- ]based", re.I),
    "capex": re.compile(r"property|equipment|capital expenditure|software|intangible|plant|fixed asset|capitali[sz]ed", re.I),
    "issuance": re.compile(r"issu|exercise|proceeds from.*(stock|share|equity)", re.I),
    "buybacks": re.compile(r"repurchase|buy ?back|treasury|redemption of (common|ordinary)", re.I),
    "dividends_paid": re.compile(r"dividend", re.I),
    "dividends_received": re.compile(r"dividend|distribution", re.I),
}
CF_KNOWN = "__CF_PRESENTATION_KNOWN__"


def cash_flow_markers(cik: int, recognized: Dict[str, set]) -> Dict[str, set]:
    """accession -> {CF_KNOWN, '__SUSPECT_<field>__', ...}: whether the cash-flow statement's presentation is in the
    extract, and which optional fields have an unrecognised line whose label could carry them."""
    c = con()
    out: Dict[str, set] = {}
    if c is None:
        return out
    for accn, tag, ver, label in c.execute("SELECT p.accn, p.tag, p.version, p.plabel FROM pre p JOIN sub s ON s.accn = p.accn "
                                           "WHERE s.cik = ? AND p.stmt = 'CF' AND p.inpth = 0", (int(cik),)):
        m = out.setdefault(accn, {CF_KNOWN})
        if ver.startswith("us-gaap") or ver.startswith("ifrs"):
            continue        # a standard element has a known meaning: if it is not the field's own concept, it is not the field
        for f, rx in SUSPECT_LABELS.items():
            if tag not in recognized.get(f, set()) and rx.search(label or ""):
                m.add(f"__SUSPECT_{f}__")
    return out


def blank_check_accessions(cik: int) -> set:
    """Periodic filings the registrant made while classified as a blank-check shell (SIC 6770). After a reverse
    recapitalization (SPAC merger) the operating company's history replaces the shell's: the shell's own balance
    sheets and results do not describe the company being rated."""
    c = con()
    if c is None:
        return set()
    rows = c.execute("SELECT s.accn,s.name,s.period,s.sic,p.tag,p.plabel FROM sub s LEFT JOIN pre p "
                     "ON p.accn=s.accn AND p.stmt='BS' AND p.inpth=0 WHERE s.cik=?", (int(cik),))
    ledgers = {}
    for accn, name, period, sic, tag, label in rows:
        ledgers.setdefault((accn, name, period, sic), []).append((tag or "", label or ""))
    out, shell_until = set(), {}
    for (accn, name, period, sic), bs in ledgers.items():
        trust = any(t.startswith("AssetsHeldInTrust") or re.search(r"held in (?:the )?trust account", l, re.I) for t, l in bs)
        underwriting = any(t.startswith("DeferredUnderwriting") or re.search(r"deferred underwriting (?:fee|commission)", l, re.I)
                           for t, l in bs)
        redeemable = any(re.search(r"(?:common stock|shares?) subject to (?:possible )?redemption", l, re.I) for _, l in bs)
        if trust and (underwriting or redeemable):
            out.add(accn)
            shell_until[name] = max(period, shell_until.get(name, ""))
    # A different operating issuer's comparative is NOT the shell just because its FY predates the transaction.
    out.update(a for a, name, period, sic in ledgers if sic == BLANK_CHECK_SIC and period <= shell_until.get(name, ""))
    return out


# Company-specific (extension) elements on the face statements, mapped to a dictionary concept by statement and
# label. Closed list, declared before any score; a line is mapped only when the filing presents no standard tag of
# the same concept. The upper-bound concept is used only as a worst case (it includes other charges by its label).
FACE_LABEL_RULES = [
    ("CF", re.compile(r"^(total )?(stock|share|equity)[- ]based compensation( expense)?s?$", re.I), "ShareBasedCompensation",
     ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense")),
    ("IS", re.compile(r"^interest expenses?(,? net of (amounts? )?capitali[sz]ed( interest)?)?$", re.I), "InterestExpense",
     ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense")),
    ("IS", re.compile(r"^interest expenses? and other financ", re.I), "InterestExpenseIncludingOtherFinancialCharges",
     ("InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense")),
    # total lease liabilities (operating + finance) on the balance-sheet face; operating = total - finance (identity)
    ("BS", re.compile(r"^(current )?(portion of )?lease liabilit(y|ies)(,? current)?(,? net)?$", re.I), "LeaseLiabilitiesFaceCurrent",
     ("OperatingLeaseLiabilityCurrent", "OperatingLeaseLiability")),
    ("BS", re.compile(r"^(long[- ]term |non-?current )lease liabilit(y|ies)( \(non-?current\))?(,? net)?( of current portion)?$|"
                      r"^lease liabilit(y|ies),? (non-?current|net of current portion|less current portion)$", re.I),
     "LeaseLiabilitiesFaceNoncurrent", ("OperatingLeaseLiabilityNoncurrent", "OperatingLeaseLiability")),
]


def face_extension_facts(cik: int) -> List[dict]:
    """[{tag, end, start?, val, accn, form, filed, fy, fp, src, label, ext_tag}] mapped from extension face lines."""
    import re as _re  # noqa: F401  (rules compiled at import)
    c = con()
    if c is None:
        return []
    out = []
    subs = c.execute("SELECT accn, form, filed, fy, fp FROM sub WHERE cik = ?", (int(cik),)).fetchall()
    for accn, form, filed, fy, fp in subs:
        pre = c.execute("SELECT stmt, tag, version, plabel FROM pre WHERE accn = ? AND inpth = 0", (accn,)).fetchall()
        std = {t for _, t, v, _ in pre if v.startswith("us-gaap") or v.startswith("ifrs")}
        for stmt, tag, ver, label in pre:
            standard = ver.startswith("us-gaap") or ver.startswith("ifrs")
            for r_stmt, rx, target, std_same in FACE_LABEL_RULES:
                if stmt != r_stmt or not rx.match((label or "").strip()):
                    continue
                # standard elements are mapped only for share-based compensation, when the line is not one of the
                # concept's own tags (e.g. StockOptionPlanExpense labelled 'Stock-based compensation')
                if standard and (target != "ShareBasedCompensation" or tag in std_same):
                    break
                if any(s in std for s in std_same):
                    break
                qset = "(0)" if r_stmt == "BS" else "(1,2,3,4)"
                for ddate, qtrs, value in c.execute("SELECT ddate, qtrs, value FROM num WHERE accn = ? AND tag = ? AND "
                                                    f"segments = '' AND coreg = '' AND qtrs IN {qset}", (accn, tag)):
                    out.append({"tag": target, "ddate": ddate, "qtrs": int(qtrs), "val": float(value), "accn": accn,
                                "form": form, "filed": f"{filed[:4]}-{filed[4:6]}-{filed[6:8]}",
                                "fy": int(fy) if fy and str(fy).isdigit() else None, "fp": fp,
                                "src": "FSDS-face-extension", "label": label, "ext_tag": tag})
                break
    return out
