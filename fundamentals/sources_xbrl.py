"""Full XBRL instance of a single SEC filing (v1.1.2 coverage release).

Company facts and the Financial Statement Data Sets carry only face-statement or non-dimensional facts.
Notes (debt, share-based compensation, regulatory capital) and dimensional facts are only in the filing's
own XBRL instance. This module downloads it on demand from EDGAR Archives (cached, gzip) and parses it
with the standard library. Every fact keeps the accession number, context dimensions and period, so each
value traces back to the filing.

Access follows the SEC fair-access policy (User-Agent with contact from FM_SEC_USER_AGENT, <= 5 req/s).
"""
from __future__ import annotations

import gzip
import html
import json
import re
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from .config import RateLimitedSession, sec_user_agent
from .sources_sec import SEC_DIR

XBRL_DIR = SEC_DIR / "xbrl"
ARCH = "https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/"
_SESS = None


def _sess() -> RateLimitedSession:
    global _SESS
    if _SESS is None:
        _SESS = RateLimitedSession(sec_user_agent(), min_interval=0.25, timeout=120)
    return _SESS


def _index(cik: int, accn: str) -> List[str]:
    """File names of a filing folder (EDGAR index.json), cached."""
    path = XBRL_DIR / f"{accn}.index.json"
    if path.exists():
        return json.loads(path.read_text())
    url = ARCH.format(cik=int(cik), nodash=accn.replace("-", "")) + "index.json"
    r = _sess().get(url)
    r.raise_for_status()
    names = [it["name"] for it in r.json().get("directory", {}).get("item", [])]
    XBRL_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(names))
    return names


def instance_name(cik: int, accn: str, hint: Optional[str] = None) -> Optional[str]:
    if hint:
        return hint
    names = _index(cik, accn)
    for n in names:
        if n.endswith("_htm.xml"):
            return n
    cands = [n for n in names if n.endswith(".xml") and not re.search(r"(_cal|_def|_lab|_pre|FilingSummary)", n)
             and not n.startswith("R")]
    return cands[0] if cands else None


def fetch_instance(cik: int, accn: str, hint: Optional[str] = None) -> Optional[Path]:
    """Download (once) and cache the XBRL instance of a filing; returns the gzip path."""
    path = XBRL_DIR / f"{accn}.xml.gz"
    if path.exists():
        return path
    name = instance_name(cik, accn, hint)
    if not name:
        return None
    url = ARCH.format(cik=int(cik), nodash=accn.replace("-", "")) + name
    r = _sess().get(url)
    if r.status_code == 404 and hint:
        return fetch_instance(cik, accn, None)
    r.raise_for_status()
    XBRL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with gzip.open(tmp, "wb") as fh:
        fh.write(r.content)
    tmp.replace(path)
    return path


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _ns(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


CET1_ACTUAL = re.compile(r"^(CommonEquityTierOneCapitalRatio|BankingRegulationCommonEquityTierOneRiskBasedCapitalRatioActual|"
                         r"CommonEquityTier(1|One)Capital(Ratio|ToRiskWeightedAssets|toRiskWeightedAssets))$", re.I)
CET1_REQUIRED = re.compile(r"^BankingRegulationCommonEquityTierOneRiskBasedCapitalRatioCapitalAdequacy(Minimum|WithBuffers?)$|"
                           r"^CommonEquityTier(1|One)CapitalRequiredForCapitalAdequacy(WithBuffers?)?ToRiskWeightedAssets$", re.I)
HOLDING_MEMBERS = re.compile(r"^(ParentCompanyMember|BankHoldingCompaniesMember|ConsolidatedEntitiesMember)$")


def _holding_context(dims: Dict[str, str]) -> Optional[bool]:
    """True: the reporting holding (consolidated); False: a subsidiary; None: not a capital context we can place."""
    other = {k: v for k, v in dims.items() if k not in ("ConsolidatedEntitiesAxis", "LegalEntityAxis",
                                                        "RiskWeightedAssetsCalculationMethodologyAxis")}
    if other:
        return None
    ce, le = dims.get("ConsolidatedEntitiesAxis"), dims.get("LegalEntityAxis")
    if ce == "SubsidiariesMember" or (le and re.search(r"(Bank|BankNA|Subsidiaries|Subsidiary|Institutions|NA)Member$", le) and
                                      not HOLDING_MEMBERS.match(le or "")):
        return False
    if ce is not None and not HOLDING_MEMBERS.match(ce):
        return False
    if le is not None and not HOLDING_MEMBERS.match(le) and ce != "ParentCompanyMember":
        return False
    return True


def holding_cet1(cik: int, accn: str, period_end: str, hint: Optional[str] = None) -> Optional[dict]:
    """CET1 ratio of the filer (bank holding company, consolidated) and the CET1 requirement stated for the same
    entity in the same filing, at the balance-sheet date. Basel III approaches: the binding (lowest) buffer.
    Same entity, same regime, same date (plan v1.1 section 3.1); subsidiary-bank values are context only."""
    fs = facts(int(cik), accn, hint)
    act: Dict[str, float] = {}
    req: Dict[str, float] = {}
    for f in fs:
        if f["instant"] != period_end or f["value"] is None:
            continue
        hold = _holding_context(f["dims"])
        if not hold:
            continue
        appr = f["dims"].get("RiskWeightedAssetsCalculationMethodologyAxis", "")
        appr = "advanced" if "Advanced" in appr else ("standardized" if "Standardized" in appr else "")
        if CET1_ACTUAL.match(f["tag"]) and 0.0 < f["value"] < 1.0:
            act[appr] = f["value"]
        elif CET1_REQUIRED.match(f["tag"]) and 0.0 < f["value"] < 1.0:
            req[appr] = max(req.get(appr, 0.0), f["value"])
    if not act or not req:
        return None
    rows = []
    for appr, a in act.items():
        r = req.get(appr, req.get("", None))
        if r is None and appr == "" and len(req) == 1:
            r = next(iter(req.values()))
        if r is None:
            continue
        rows.append({"approach": appr or "single", "cet1_ratio": a, "cet1_required": r, "buffer_pp": round(100 * (a - r), 3)})
    if not rows:
        return None
    bind = min(rows, key=lambda x: x["buffer_pp"])
    return {**bind, "approaches": rows, "accn": accn, "date": period_end, "entity": "filer (bank holding company, consolidated)",
            "source": f"SEC XBRL instance {accn}", "entity_consistency": "consistent"}


HTM_DIR = SEC_DIR / "htm"
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_BANK_WORDS = re.compile(r"\b(bank|banks|n\.a\.|national association|subsidiar|depository|institutions?)\b", re.I)
_NAME_STOP = {"inc", "co", "corp", "corporation", "company", "companies", "the", "and", "&", "ltd", "llc", "plc", "group",
              "holdings", "holding", "financial"}


def fetch_document(cik: int, accn: str, name: str) -> Optional[str]:
    """Primary HTML document of a filing (cached, gzip)."""
    path = HTM_DIR / f"{accn}.htm.gz"
    if not path.exists():
        r = _sess().get(ARCH.format(cik=int(cik), nodash=accn.replace("-", "")) + name)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        HTM_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(gzip.compress(r.content))
        tmp.replace(path)
    return gzip.decompress(path.read_bytes()).decode("utf-8", "ignore")


def _name_tokens(s: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in _NAME_STOP}


def _pct(cell: str) -> Optional[float]:
    m = re.fullmatch(r"\(?\s*(\d{1,2}(?:\.\d{1,2})?)\s*\)?\s*%?", cell.strip())
    return float(m.group(1)) / 100.0 if m else None


def holding_cet1_html(cik: int, accn: str, period_end: str, doc_name: str, filer_name: str) -> Optional[dict]:
    """Fallback when the filing's XBRL instance has no holding capital facts (capital tables in MD&A are not tagged).

    Closed layout rule, read from the filing's own primary document:
      * a table whose header states the balance-sheet date ("as of <Month> <day>, <year>") and a minimum or
        requirement column;
      * a row that starts with "Common Equity Tier 1" carrying one percentage: the requirement stated for the
        group of rows below it;
      * the next row naming the filer (name tokens of the SEC registrant, no bank/subsidiary words) carrying one
        percentage: the holding's CET1 ratio.
    Anything else (several percentages, no filer row, no date) is not read. The caller only uses this rule for a
    company after it reproduced the XBRL-tagged value of an earlier filing (cross-check)."""
    t = fetch_document(cik, accn, doc_name)
    if not t:
        return None
    y, m, d = int(period_end[:4]), int(period_end[5:7]), int(period_end[8:10])
    date_txt = re.compile(rf"{_MONTHS[m - 1]}\s+{d},\s+{y}", re.I)
    want = _name_tokens(filer_name)
    if not want:
        return None
    hits = []
    for tb in re.findall(r"<table.*?</table>", t, re.S | re.I):
        txt = html.unescape(re.sub(r"<[^>]+>", " ", tb))
        txt = re.sub(r"\s+", " ", txt)
        if "Common Equity Tier 1" not in txt or not date_txt.search(txt) or not re.search(r"(Minimum|Required|Requirement)", txt):
            continue
        rows = []
        for tr in re.findall(r"<tr.*?</tr>", tb, re.S | re.I):
            cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                     for c in re.findall(r"<t[dh].*?</t[dh]>", tr, re.S | re.I)]
            cells = [c for c in cells if c and c not in ("%", "$")]
            if cells:
                rows.append(cells)
        for i, r in enumerate(rows):
            if not re.match(r"^Common Equity Tier 1( capital)?( ratio)?(\s*\(\w\))?$", r[0], re.I):
                continue
            nums = [p for p in (_pct(c) for c in r[1:]) if p is not None]
            if len(nums) != 1:
                continue
            req = nums[0]
            for r2 in rows[i + 1:i + 4]:
                vals = [p for p in (_pct(c) for c in r2[1:]) if p is not None]
                label = r2[0]
                if re.match(r"^(Tier 1|Total|Tier 1 Leverage|Supplementary)", label, re.I):
                    break
                if len(vals) == 1 and not _BANK_WORDS.search(label) and want <= _name_tokens(label):
                    hits.append({"cet1_ratio": vals[0], "cet1_required": req, "label": label})
    uniq = {(h["cet1_ratio"], h["cet1_required"]) for h in hits}
    if len(uniq) != 1:
        return None
    h = hits[0]
    return {"approach": "single", "cet1_ratio": h["cet1_ratio"], "cet1_required": h["cet1_required"],
            "buffer_pp": round(100 * (h["cet1_ratio"] - h["cet1_required"]), 3),
            "approaches": [{"approach": "single", "cet1_ratio": h["cet1_ratio"], "cet1_required": h["cet1_required"]}],
            "accn": accn, "date": period_end, "entity": f"filer row '{h['label']}' (holding, consolidated)",
            "source": f"SEC filing {accn} primary document {doc_name} (capital table, untagged)",
            "entity_consistency": "consistent", "method": "html_table"}


@lru_cache(maxsize=64)
def facts(cik: int, accn: str, hint: Optional[str] = None) -> List[dict]:
    """All numeric facts of the filing: {tag, prefix, value, start, end, instant, dims, unit, decimals, accn}."""
    path = fetch_instance(cik, accn, hint)
    if path is None:
        return []
    with gzip.open(path, "rb") as fh:
        root = ET.parse(fh).getroot()
    ctx: Dict[str, dict] = {}
    for c in root.iter():
        if _local(c.tag) != "context":
            continue
        cid = c.get("id")
        d = {"dims": {}, "start": None, "end": None, "instant": None, "entity_id": None}
        for e in c.iter():
            ln = _local(e.tag)
            if ln == "explicitMember":
                d["dims"][e.get("dimension", "").split(":")[-1]] = (e.text or "").strip().split(":")[-1]
            elif ln == "typedMember":
                d["dims"][e.get("dimension", "").split(":")[-1]] = "".join(e.itertext()).strip()
            elif ln == "startDate":
                d["start"] = (e.text or "").strip()[:10]
            elif ln == "endDate":
                d["end"] = (e.text or "").strip()[:10]
            elif ln == "instant":
                d["instant"] = (e.text or "").strip()[:10]
            elif ln == "identifier" and e.get("scheme", "").rstrip("/") in ("http://www.sec.gov/CIK", "https://www.sec.gov/CIK"):
                d["entity_id"] = (e.text or "").strip()
        ctx[cid] = d
    units: Dict[str, str] = {}
    for u in root.iter():
        if _local(u.tag) == "unit":
            meas = [(_local(m.tag), (m.text or "").strip().split(":")[-1]) for m in u.iter() if _local(m.tag) == "measure"]
            units[u.get("id")] = "/".join(m for _, m in meas)
    nsmap = {}
    out = []
    for el in root:
        cref = el.get("contextRef")
        if cref is None or el.get("unitRef") is None:
            continue
        txt = (el.text or "").strip()
        if not txt:
            continue
        try:
            val = float(txt)
        except ValueError:
            continue
        ns = _ns(el.tag)
        prefix = "us-gaap" if "fasb.org/us-gaap" in ns else ("ifrs-full" if "ifrs" in ns else
                                                             ("dei" if "/dei/" in ns else ("srt" if "fasb.org/srt" in ns else "ext")))
        c = ctx.get(cref, {})
        out.append({"tag": _local(el.tag), "prefix": prefix, "value": val, "start": c.get("start"), "end": c.get("end"),
                    "instant": c.get("instant"), "dims": c.get("dims", {}), "unit": units.get(el.get("unitRef"), ""),
                    "decimals": el.get("decimals"), "accn": accn, "entity_id": c.get("entity_id")})
    return out


# ------------------------------------------------------------------ v1.2 P1: contractual interest (forward-looking proxy)
_INT12 = re.compile(r"As of (?P<date>[A-Z][a-z]+ \d{1,2}, \d{4}),(?:[^.]|\.\d){0,300}?\.\s*(?:Future|Estimated) interest payments "
                    r"(?:associated with|on|related to) (?:the |our )?[A-Za-z ]{1,40}? total(?:ed|ing)? \$\s?(?P<tot>[\d,.]+) "
                    r"(?P<u1>million|billion), with \$\s?(?P<n12>[\d,.]+) (?P<u2>million|billion) (?:payable|due) within "
                    r"(?:the next )?(?:12|twelve) months", re.I)


def contractual_interest_12m(cik: int, accn: str, doc_name: str, period_end: str) -> Optional[dict]:
    """Contractual interest on debt payable within 12 months after the balance-sheet date, from the filing's own
    text (MD&A 'material cash requirements' disclosure, Regulation S-K Item 303(b)(1)). Closed sentence pattern:
    'As of <date>, ... Future interest payments associated with the <debt> total $X, with $Y payable within 12
    months'. Forward-looking contractual amount, not the historical expense: used only as a labelled proxy."""
    t = fetch_document(cik, accn, doc_name)
    if not t:
        return None
    txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t)))
    y, m, d = int(period_end[:4]), int(period_end[5:7]), int(period_end[8:10])
    want = f"{_MONTHS[m - 1]} {d}, {y}"
    hits = []
    for mt in _INT12.finditer(txt):
        if mt.group("date") != want:
            continue
        mult = 1e9 if mt.group("u2").lower() == "billion" else 1e6
        hits.append(float(mt.group("n12").replace(",", "")) * mult)
    if len(set(hits)) != 1:
        return None
    return {"value": hits[0], "date": period_end, "accn": accn, "kind": "contractual_interest_next_12m",
            "source": f"SEC filing {accn} {doc_name}: MD&A contractual obligations (future interest payable within 12 months)"}


# ------------------------------------------------------------------ v1.2 P5: broker-dealer regulatory net capital
_NC_REQ = {"MinimumNetCapitalRequiredForEntity1", "MinimumNetCapitalRequiredForEntity",
           "BrokerDealerMinimumNetCapitalRequired", "AlternativeNetCapitalRequirement"}
_NC_EXCESS = {"ExcessCapital", "BrokerDealerExcessNetCapital", "ExcessNetCapital"}


def broker_net_capital(cik: int, accn: str, period_end: str) -> Optional[dict]:
    """Regulatory net capital of the filer's regulated operating subsidiaries (SEC Rule 15c3-1 and foreign
    equivalents), per legal entity: coverage = (minimum required + excess) / minimum required. The binding
    (lowest) entity coverage is scored; the aggregate is shown. Broker-dealer capital rules apply at entity level."""
    fs = facts(int(cik), accn)
    req: Dict[str, float] = {}
    exc: Dict[str, float] = {}
    for f in fs:
        if f["instant"] != period_end or f["value"] is None:
            continue
        other = {k: v for k, v in f["dims"].items() if k != "LegalEntityAxis"}
        if other:
            continue
        ent = f["dims"].get("LegalEntityAxis", "")
        if f["tag"] in _NC_REQ and f["value"] > 0:
            req[ent] = f["value"]
        elif f["tag"] in _NC_EXCESS:
            exc[ent] = f["value"]
    ents = sorted(e for e in req if e in exc and e)
    rows = [{"entity": e, "required": req[e], "net_capital": req[e] + exc[e], "coverage": (req[e] + exc[e]) / req[e]} for e in ents]
    agg = ({"required": req[""], "net_capital": req[""] + exc[""], "coverage": (req[""] + exc[""]) / req[""]}
           if "" in req and "" in exc else None)
    if not rows and agg is None:
        return None
    complete = {e for e in req if e} == {e for e in exc if e}
    bind = min(rows, key=lambda x: x["coverage"]) if rows and complete else None
    return {"coverage": bind["coverage"] if bind else None, "binding_entity": bind["entity"] if bind else None, "entities": rows, "aggregate": agg,
            "date": period_end, "accn": accn, "source": f"SEC XBRL instance {accn} (regulated operating subsidiaries, entity level)"}
