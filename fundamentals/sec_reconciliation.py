"""Closed, document-scoped reconciliations for the candidate SEC data layer."""
from __future__ import annotations

import calendar
import html
import json
import re
from collections import defaultdict
from datetime import date
from functools import lru_cache
from pathlib import Path

from . import sources_fsds as F
from . import sources_xbrl as X
from .canonical import ALT_AGGREGATES, SUM_TAGS


def _only(values):
    values = set(values)
    return values.pop() if len(values) == 1 else None


def face(c, accn, stmt, end, unit):
    """Keep report, presentation line and taxonomy; never join a note or a different currency."""
    rows = c.execute(
        "SELECT p.report,p.line,p.tag,p.plabel,n.value FROM pre p LEFT JOIN num n ON "
        "n.accn=p.accn AND n.tag=p.tag AND n.version=p.version AND n.coreg='' AND n.segments='' "
        "AND n.qtrs=4 AND n.ddate=? AND n.uom=? WHERE p.accn=? AND p.stmt=? AND p.inpth=0 "
        "ORDER BY p.report,p.line", (end.replace("-", ""), unit, accn, stmt))
    reports = defaultdict(lambda: defaultdict(set))
    for report, line, tag, label, value in rows:
        reports[report][(line, tag, label or "")].add(value)
    return [[(line, tag, label, _only(vals)) for (line, tag, label), vals in lines.items()]
            for lines in reports.values()]


def _p7_kind(label):
    label = re.sub(r"[()/,:]+", " ", label.lower())
    label = " ".join(label.split())
    if re.fullmatch(r"investment and derivative (?:contract )?gains?(?: losses?)?", label):
        return "investment+derivative", 1
    if re.fullmatch(r"investment gains?(?: losses?)?", label):
        return "investment", 1
    if re.fullmatch(r"derivative (?:contract )?gains?(?: losses?)?", label):
        return "derivative", 1
    if re.fullmatch(r"digital asset impairment losses?(?: gains? on sale)?(?: net)?|impairment losses? on digital assets", label):
        return "digital impairment", -1
    m = re.fullmatch(r"(?:net )?(?:(unrealized|realized) )?(gains?|loss(?:es)?)(?: losses?)? on digital assets", label)
    if m:
        return "digital " + (m[1] or "net"), 1 if m[2].startswith("gain") else -1
    return None


def fair_value_lines(report):
    kinds = defaultdict(list)
    for line, tag, label, val in report:
        kind = _p7_kind(label)
        if kind:
            economic, sign = kind
            kinds[economic].append((line, tag, label, val, sign))
    if "investment+derivative" in kinds:
        kinds.pop("investment", None)
        kinds.pop("derivative", None)
    if "digital net" in kinds and set(kinds) & {"digital realized", "digital unrealized"}:
        return None
    if any(len(rows) != 1 or rows[0][3] is None for rows in kinds.values()):
        return None
    return [rows[0] for rows in kinds.values()]


def _face_amount(report, tags):
    for tag in tags:
        vals = [v for _, t, _, v in report if t == tag and v is not None]
        if vals:
            return _only(vals)
    return None


_PRETAX = ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
           "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments")


def p7_bridge(cik, r):
    c = F.con()
    if c is None:
        return None
    end = r["fy_end"].date().isoformat()
    ed = end.replace("-", "")
    cutoff = r.get("selection_cutoff", "9999-12-31").replace("-", "")
    filings = c.execute("SELECT accn FROM sub WHERE cik=? AND form IN ('10-K','10-K/A','20-F','20-F/A','40-F','40-F/A') "
                        "AND period BETWEEN ? AND ? AND filed<=? ORDER BY (accn=?) DESC,(period=?) DESC,filed DESC,accn DESC",
                        (int(cik), ed, str(int(ed[:4])+3)+ed[4:], cutoff, r["accn"], ed))
    for (accn,) in filings:
        candidates = []
        for report in face(c, accn, "IS", end, r["currency"]):
            ni = _face_amount(report, ("ProfitLoss", "NetIncomeLoss"))
            if ni is None:
                continue
            selected = fair_value_lines(report)
            if selected is None:
                continue
            # A later report that stopped presenting a line cannot prove zero in the original.
            if not selected and accn != r["accn"]:
                continue
            candidates.append((accn, report, selected))
        if len(candidates) == 1:
            return candidates[0]
    return None


def apply_p7(cik, r, tax):
    bridge = p7_bridge(cik, r)
    v = r["v"]
    if bridge is None:
        for k in ("ni", "ni_parent", "pretax", "ebit", "tax"):
            v[k] = None
        r["flags"].add("gap_p7_unreconciled_statement")
        r["prov"]["v12_p7"] = "No complete, unambiguous consolidated annual income statement bridge"
        return
    accn, report, lines = bridge
    if not lines:
        r["flags"].add("v12_p7_no_fair_value_line")
        return
    effect = sum(value * sign for _, _, _, value, sign in lines)
    data = {"pretax": _face_amount(report, _PRETAX), "tax": _face_amount(report, ("IncomeTaxExpenseBenefit",)),
            "ni": _face_amount(report, ("ProfitLoss",)), "ni_parent": _face_amount(report, ("NetIncomeLoss",)),
            "ebit": _face_amount(report, ("OperatingIncomeLoss",))}
    if data["ni"] is None and data["ni_parent"] is not None and data["pretax"] is not None and data["tax"] is not None:
        if data["ni_parent"] == data["pretax"] - data["tax"]:
            data["ni"] = data["ni_parent"]
    adjustments = {"pretax": effect, "tax": tax * effect, "ni": (1-tax)*effect, "ni_parent": (1-tax)*effect}
    if data["ebit"] is not None:
        adjustments["ebit"] = sum(value*sign for _, tag, label, value, sign in lines
                                  if "Operating" in tag or "impairment" in label.lower())
    for field, adj in adjustments.items():
        before = data[field]
        v[field] = None if before is None else before - adj
        r["prov"][field] = f"SEC {accn} annual IS: {before} minus P7 {adj}"
    if data["ebit"] is None:
        old_bridge = str(r["prov"].get("ebit", "")).startswith("derived pretax")
        def same_statement(field, default_tag):
            matched = re.match(r"(?:us-gaap|ifrs-full):(\w+)", r["prov"].get(field, ""))
            tag = matched[1] if matched else default_tag
            return _only(x[0] for x in F.con().execute(
                "SELECT value FROM num WHERE accn=? AND tag=? AND ddate=? AND qtrs=4 AND coreg='' AND segments='' "
                "AND uom=? AND (version LIKE 'us-gaap%' OR version LIKE 'ifrs%')",
                (accn, tag, r["fy_end"].strftime("%Y%m%d"), r["currency"])))
        ie = same_statement("fin_expense", "InterestExpense")
        equity = same_statement("equity_income", "IncomeLossFromEquityMethodInvestments") if old_bridge else 0.0
        if old_bridge and equity is None and v.get("equity_income") is None:
            equity = 0.0
        v["ebit"] = None if None in (v["pretax"], ie, equity) else v["pretax"] + abs(ie) - equity
        r["prov"]["ebit"] = f"SEC {accn} P7 adjusted pretax + interest expense {ie} - equity income adjustment {equity}"
    r["prov"]["v12_p7"] = (f"SEC {accn} consolidated IS, {r['fy_end'].date()}, {r['currency']}: "
                           + "; ".join(f"line {line}: {lbl} [{tag}] {val:g} x {sign}" for line, tag, lbl, val, sign in lines)
                           + f"; signed effect {effect:g}; tax {tax:.0%}")
    r["flags"].add("v12_p7_operating_earnings")


_DIGITAL_PURCHASES = re.compile(r"^(?:purchases?|acquisitions?) of (?:digital assets?|crypto[- ]?assets?|bitcoin)s?$", re.I)
_CAPEX_PARTS = {tag for _, tag in SUM_TAGS["capex"]} | {"PaymentsToAcquireOtherIndefiniteLivedIntangibleAssets"}
_CAPEX_TOTALS = {tag for _, tag in ALT_AGGREGATES["capex"]}


def _held_crypto_on_bs(c, accn):
    return any((tag in {"IndefiniteLivedIntangibleAssetsExcludingGoodwill", "CryptoAssetFairValue"} or
                re.fullmatch(r"(?:Digital|Crypto)Assets?(?:Net)?(?:Non[Cc]urrent|Current)?", tag))
               and re.fullmatch(r"(?:digital assets?|crypto[- ]?assets?|bitcoin)(?:,\s*net)?", label or "", re.I)
               for tag, label in c.execute("SELECT tag,plabel FROM pre WHERE accn=? AND stmt='BS' AND inpth=0", (accn,)))


def _investing_purchase(report):
    for i, (_, _, label, _) in enumerate(report):
        if _DIGITAL_PURCHASES.fullmatch(label.strip()):
            next_total = next((tag for _, tag, _, _ in report[i+1:]
                               if re.fullmatch(r"NetCashProvidedByUsedIn(?:Operating|Investing|Financing)Activities", tag)), "")
            if next_total != "NetCashProvidedByUsedInInvestingActivities":
                return False
    return True


def productive_capex(c, r):
    """Re-read the CF instead of subtracting a possibly already excluded crypto cash flow."""
    if c is None:
        return
    end = r["fy_end"].date().isoformat()
    reports = face(c, r["accn"], "CF", end, r["currency"])
    flagged = [rep for rep in reports if any(_DIGITAL_PURCHASES.fullmatch(l.strip()) for _, _, l, _ in rep)]
    if not flagged:
        return
    v = r["v"]
    v["capex"] = None
    r["flags"].update({"gap_capex", "gap_capex_treasury_scope"})
    if len(flagged) != 1 or not _held_crypto_on_bs(c, r["accn"]) or not _investing_purchase(flagged[0]):
        return
    report = flagged[0]
    evidence_accn = r["accn"]
    excluded = [(t, val) for _, t, l, val in report if _DIGITAL_PURCHASES.fullmatch(l.strip())]
    if any(tag == "PaymentsToAcquireIntangibleAssets" and val and any(d is not None and abs(val) == abs(d) for _, d in excluded)
           and not _DIGITAL_PURCHASES.fullmatch(label.strip()) for _, tag, label, val in report):
        # Equal amounts alone do not establish an alias. Require a same-FY comparative
        # separating the two concepts, with unchanged PPE, treasury purchases and net CFI.
        net_tag = "NetCashProvidedByUsedInInvestingActivities"
        ppe_tag = "PaymentsToAcquirePropertyPlantAndEquipment"
        controls = [_face_amount(report, (tag,)) for tag in (net_tag, ppe_tag)]
        if None in controls:
            return
        cutoff = (r.get("selection_cutoff") or "9999-12-31").replace("-", "")
        query = ("SELECT b.accn FROM sub a JOIN sub b ON a.cik=b.cik WHERE a.accn=? AND b.form IN ('10-K','10-K/A','20-F') "
                 "AND b.period>a.period AND b.filed<=? ORDER BY b.filed DESC")
        resolved = None
        for (accn,) in c.execute(query, (r["accn"], cutoff)):
            for rep in face(c, accn, "CF", end, r["currency"]):
                other = _face_amount(rep, ("PaymentsToAcquireOtherIndefiniteLivedIntangibleAssets",))
                crypto = [abs(x) for _, _, l, x in rep if _DIGITAL_PURCHASES.fullmatch(l.strip()) and x is not None]
                if other is not None and crypto == [abs(x) for _, x in excluded if x is not None] and \
                        controls == [_face_amount(rep, (tag,)) for tag in (net_tag, ppe_tag)] and _investing_purchase(rep):
                    resolved = accn, rep
                    break
            if resolved:
                break
        if not resolved:
            return
        evidence_accn, report = resolved
    parts = [(t, val) for _, t, l, val in report if t in _CAPEX_PARTS and not _DIGITAL_PURCHASES.fullmatch(l.strip())]
    if (not parts or any(val is None for _, val in parts+excluded) or len({t for t, _ in parts}) != len(parts)
            or any(t in _CAPEX_TOTALS for _, t, _, _ in report)):
        return
    v["capex"] = sum(abs(val) for _, val in parts)
    r["prov"]["capex"] = (f"SEC {evidence_accn} CF investing activities and BS digital-asset holdings {end} {r['currency']}: "
                          f"productive {parts}; treasury purchases excluded {excluded}")
    r["flags"] = {f for f in r["flags"] if f != "gap_capex" and not f.startswith(("gap_capex_component_", "gap_capex_treasury"))}
    r["flags"].add("sec_productive_capex")


def exclude_treasury_purchases(cik, facts):
    c = F.con()
    if c is None:
        return
    by_accn = defaultdict(list)
    for accn, tag, label in c.execute(
            "SELECT p.accn,p.tag,p.plabel FROM pre p JOIN sub s USING(accn) WHERE s.cik=? AND p.stmt='CF' AND p.inpth=0",
            (int(cik),)):
        by_accn[accn].append((tag, label or ""))
    marked = {a for a, lines in by_accn.items() if any(_DIGITAL_PURCHASES.fullmatch(l.strip()) for _, l in lines)}
    if not marked:
        return
    facts["_crypto_purchase_accessions"] = sorted(marked)
    # Generic intangible cash-flow concepts are excluded only where the CF labels them as crypto
    # or explicitly presents a separate crypto tag and no intangible-purchase line.
    generic = "PaymentsToAcquireIntangibleAssets"
    rejected = {a for a in marked if _held_crypto_on_bs(c, a) and not any(
        t == generic and not _DIGITAL_PURCHASES.fullmatch(l.strip()) for t, l in by_accn[a])}
    tx = facts["facts"].get("us-gaap", {})
    if generic in tx:
        node = tx[generic]
        tx[generic] = {**node, "units": {u: [v for v in vals if v.get("accn") not in rejected]
                                         for u, vals in node.get("units", {}).items()}}


_PROSPECTUS = re.compile(r"(?:S-1|F-1)(?:/A)?|424B[1-8]")


def verified_fiscal_years(document, issuer):
    """Unqualified audit opinion naming this registrant and explicitly identifying the years audited."""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", document)).split())
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    pat = (r"We have audited the accompanying consolidated balance sheets of (.{2,160}?)"
           r"\s+(?:\([^)]*\)\s+)?as of ([A-Za-z]+ \d{1,2}, \d{4})(.{0,900}?)"
           r"for each of the (two|three) years in the period ended ([A-Za-z]+ \d{1,2}, \d{4})")
    from datetime import datetime
    for m in re.finditer(pat, text, re.I):
        if not re.search(r"report of (?:an? |the )?independent registered public accounting firm", text[max(0,m.start()-1500):m.start()], re.I):
            continue
        name = re.sub(r"\s+and (?:its )?subsidiaries$", "", m[1], flags=re.I)
        if norm(name) != norm(issuer) or m[2].lower() != m[5].lower():
            continue
        if not all(re.search(k, m[3], re.I) for k in (r"(operations|income|earnings|loss)", r"cash flows")):
            continue
        opinion = re.search(r"in our opinion,? (.{0,240}?)present fairly,? in all material respects", text[m.end():m.end()+1000], re.I)
        if not opinion or re.search(r"\b(?:not|except|qualified|adverse)\b", opinion[1], re.I):
            continue
        if not re.search(r"/s/\s*[a-z]", text[m.end():m.end()+14000], re.I):
            continue
        end = datetime.strptime(m[5], "%B %d, %Y").date()
        return {f"{end.year-i:04}-{end.month:02}-{min(end.day,calendar.monthrange(end.year-i,end.month)[1]):02}"
                for i in range(2 if m[4].lower() == "two" else 3)}
    return set()


def add_prospectus(cik, facts, subs, shells):
    """P6: no generic annual-form whitelist for prospectuses or pro-forma, carve-out and acquired entities."""
    from .canonical import KEY_FLOW_TAGS
    tx = facts["facts"]
    annual = {x["end"] for tax, tag in KEY_FLOW_TAGS for xs in tx.get(tax, {}).get(tag, {}).get("units", {}).values()
              for x in xs if x.get("form") in F.ANNUAL_FORMS and x.get("start") and x.get("end") and
              350 <= (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days+1 <= 380}
    if len(annual) >= 2:
        return
    rec = subs.get("filings", {}).get("recent", {})
    for a, form, filed, doc, tagged in zip(*(rec.get(k, ()) for k in
            ("accessionNumber", "form", "filingDate", "primaryDocument", "isXBRL"))):
        if not _PROSPECTUS.fullmatch(form) or a in shells or str(tagged) != "1" or not doc:
            continue
        try:
            fs = [f for f in X.facts(cik, a) if f["prefix"] in ("us-gaap", "ifrs-full") and not f["dims"]
                  and str(f["entity_id"]).lstrip("0") == str(int(cik))]
            if not fs:
                continue
            audited = verified_fiscal_years(X.fetch_document(cik, a, doc) or "", subs.get("name", ""))
        except (OSError, RuntimeError, ValueError, X.ET.ParseError):
            continue
        for end in sorted(audited - annual):
            group = defaultdict(list)
            for f in fs:
                if f["end"] == end and f["start"] and 350 <= (date.fromisoformat(end)-date.fromisoformat(f["start"])).days+1 <= 380:
                    group[(f["unit"], f["start"], f["prefix"])].append(f)
            for (unit, start, tax), ys in group.items():
                tags = {f["tag"] for f in ys}
                bs = [f for f in fs if f["unit"] == unit and f["instant"] == end and f["prefix"] == tax]
                if (not tags.intersection({"NetIncomeLoss", "ProfitLoss"}) or not tags.intersection(
                        {"NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"})
                        or not any(f["tag"] == "Assets" for f in bs)):
                    continue
                if facts.setdefault("_audited_prospectus_unit", unit) != unit:
                    continue
                for f in ys+bs:
                    x = {"end": end, "val": f["value"], "accn": a, "form": form, "filed": filed, "decimals": f["decimals"],
                         "audited_prospectus": True, "src": f"{form} audited consolidated financial statements, {doc}"}
                    if f["start"]:
                        x["start"] = start
                    node = tx.setdefault(tax, {}).get(f["tag"], {})
                    units = dict(node.get("units", {}))
                    units[unit] = list(units.get(unit, ())) + [x]
                    tx[tax][f["tag"]] = {**node, "units": units}


def tables(document):
    for t in re.findall(r"<table\b.*?</table\s*>", document, re.I | re.S):
        rows = []
        for tr in re.findall(r"<tr\b.*?</tr\s*>", t, re.I | re.S):
            cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
                     for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]\s*>", tr, re.I | re.S)]
            cells = [c for c in cells if c and c not in {"$", "%"}]
            if cells:
                rows.append(cells)
        if rows:
            yield rows


def _numbers(row, n):
    xs = [str(x).replace(",", "").strip().rstrip("%").strip() for x in row]
    if len(xs) == n and all(re.fullmatch(r"\d+(?:\.\d+)?", x) for x in xs):
        return list(map(float, xs))
    return None


def firmwide_loans(document, end, currency, gross):
    """Same fiscal-date table and a separate consolidated XBRL gross-loan balance."""
    if currency != "USD":
        return None  # This layout has dollar symbols but no explicit ISO currency.
    d = date.fromisoformat(end)
    month_day = f"{calendar.month_name[d.month]} {d.day},"
    hits = set()
    for rows in tables(document):
        hdr = rows[0]
        if not re.fullmatch(re.escape(month_day)+r"\s*\(in (millions|billions|thousands), except ratios\)", hdr[0], re.I):
            continue
        years = hdr[1:]
        if not years or not all(re.fullmatch(r"\d{4}", y) for y in years) or years.count(str(d.year)) != 1:
            continue
        if len(rows) != 4 or [r[0].lower() for r in rows[1:]] != [
                "total nonaccrual loans", "total loans", "firmwide nonaccrual loans to total loans outstanding"]:
            continue
        ix = years.index(str(d.year))
        vals = [_numbers(r[1:], len(years)) for r in rows[1:]]
        if any(x is None for x in vals):
            continue
        scale = next(k for word, k in (("millions", 1e6), ("billions", 1e9), ("thousands", 1e3)) if word in hdr[0].lower())
        num, den, pct = (x[ix] for x in vals)
        if (0 <= num <= den and den > 0 and den*scale == gross and
                abs(num / den * 100 - pct) <= .005001):
            hits.add((num*scale, den*scale))
    return _only(hits)


def _pc_table(rows, end):
    """Only the unadjusted P&C series, all three components and matching full-year columns."""
    years = None
    cols = {}
    wanted = {"loss and loss expense ratio", "policy acquisition cost ratio", "administrative expense ratio", "p&c combined ratio"}
    for row in rows:
        if all(re.fullmatch(r"\d{4}", str(x)) for x in row):
            years = row
            continue
        label = row[0].lower()
        if label in wanted:
            if not years or label in cols:
                return None
            cols[label] = _numbers(row[1:], len(years))
    if set(cols) != wanted or any(x is None for x in cols.values()) or years.count(end[:4]) != 1:
        return None
    i = years.index(end[:4])
    total = cols.pop("p&c combined ratio")[i]
    parts = [v[i] for v in cols.values()]
    if abs(sum(parts) - total) > .150001 or total <= 0:
        return None
    return total / 100


def _pc_face(c, r):
    if c is None:
        return None
    end, accn, unit = r["fy_end"].date().isoformat(), r["accn"], r["currency"]
    dim = "ProductOrService=PropertyLiabilityAndCasualtyInsuranceSegment;"
    pc = _only(x[0] for x in c.execute(
        "SELECT value FROM num WHERE accn=? AND tag='PremiumsEarnedNet' AND segments=? AND coreg='' "
        "AND ddate=? AND qtrs=4 AND uom=? AND version LIKE 'us-gaap%'", (accn, dim, end.replace("-", ""), unit)))
    hits = set()
    for report in face(c, accn, "IS", end, unit):
        pe = _face_amount(report, ("PremiumsEarnedNetPropertyAndCasualty", "PremiumsEarnedNet"))
        # Do not allocate consolidated expenses on the basis of a partial premium denominator.
        if not pe or pc != pe or _face_amount(report, ("LiabilityForFuturePolicyBenefitsPeriodExpense",)) not in (None, 0):
            continue
        tags = ("PolicyholderBenefitsAndClaimsIncurredNet", "DeferredPolicyAcquisitionCostAmortizationExpense", "OtherUnderwritingExpense")
        nums = [_face_amount(report, (tag,)) for tag in tags]
        if all(v is not None and v >= 0 for v in nums):
            hits.add((sum(nums)/pe, f"SEC {accn}: P&C earned premiums equal all earned premiums ({pe:g} {unit}); "
                      + " + ".join(f"{tag} {val:g}" for tag, val in zip(tags, nums))))
    return _only(hits)


_DOCS = Path(__file__).with_name("sec_evidence")


def _archived_table(cik, accn, end):
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accn):
        return None
    path = _DOCS / (accn + ".json")
    if path.is_file():
        doc = json.loads(path.read_text(encoding="utf-8"))
        if (doc["cik"], doc["accession"], doc["period"], doc["form"], doc["scope"]) == (cik, accn, end, "10-K", "consolidated P&C"):
            ratio = _pc_table(doc["table"], end)
            if ratio is not None:
                return ratio, f"SEC {accn}, Form 10-K p.{doc['form_page']}, annual consolidated P&C table; {doc['filing_url']}"
    return None


def _annual_primary(cik, accn, end):
    from . import sources_sec as SEC
    recent = (SEC.submissions(cik) or {}).get("filings", {}).get("recent", {})
    return next((doc for a, form, rd, doc in zip(*(recent.get(k, ()) for k in
                 ("accessionNumber", "form", "reportDate", "primaryDocument")))
                 if a == accn and form in F.ANNUAL_FORMS and rd == end), None)


@lru_cache(maxsize=64)
def bank_npl(cik, accn, end, unit):
    doc = _annual_primary(cik, accn, end)
    if not doc:
        return None
    try:
        gross_tag = "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLossesNetOfDeferredIncome"
        c = F.con()
        face_gross = set()
        if c is not None:
            rows = c.execute(
                "SELECT p.plabel,n.value FROM pre p JOIN num n ON n.accn=p.accn AND n.tag=p.tag AND n.version=p.version "
                "WHERE p.accn=? AND p.stmt='BS' AND p.inpth=0 AND p.tag=? AND n.ddate=? AND n.qtrs=0 AND n.coreg='' "
                "AND n.segments='' AND n.uom=?", (accn, gross_tag, end.replace("-", ""), unit))
            face_gross = {v for label, v in rows if re.fullmatch(r"(?:total )?loans(?:\s*\(included [^)]* at fair value\))?",
                                                                  label or "", re.I)}
        # Some filers use their own extension for *gross* loans. The BS line, XBRL and MD&A
        # total must agree; a similarly named extension in a note does not establish its scope.
        fs = [f for f in X.facts(cik, accn) if f["instant"] == end and not f["dims"] and f["unit"] == unit
              and str(f["entity_id"]).lstrip("0") == str(cik)]
        gross = _only(f["value"] for f in fs if f["tag"] == gross_tag and
                      (f["prefix"] == "us-gaap" or (f["prefix"] == "ext" and f["value"] in face_gross)))
        if not gross or gross <= 0:
            return None
        num = _only(f["value"] for f in fs if f["prefix"] == "us-gaap" and f["tag"] == "FinancingReceivableExcludingAccruedInterestNonaccrual")
        if num is not None and 0 <= num <= gross:
            source = "XBRL consolidated financing receivables excluding accrued interest (nonaccrual / gross)"
        else:
            pair = firmwide_loans(X.fetch_document(cik, accn, doc) or "", end, unit, gross)
            if not pair:
                return None
            num, gross = pair
            source = "firmwide nonaccrual loans to total loans table; denominator agrees with consolidated XBRL"
        return {"npl_eh": num / gross, "numerator": num, "denominator": gross, "unit": unit, "date": end,
                "accn": accn, "entity_consistency": "consistent", "kind": "nonaccrual loans / total loans",
                "source": f"SEC {accn} {doc}: {source}; {num:g} / {gross:g} {unit} ({gross_tag})"}
    except (OSError, RuntimeError, ValueError, X.ET.ParseError):
        return None


def annual_sector_data(cd, r, comp):
    if comp.model not in ("bank", "insurer") or cd.source != "SEC" or comp.variant == "broker":
        return None
    cik, accn, end = int(cd.comp.cik), r["accn"], r["fy_end"].date().isoformat()
    v = r["v"]
    if comp.model == "insurer":
        hit = _pc_face(F.con(), r) or _archived_table(cik, accn, end)
        if not hit:
            doc = _annual_primary(cik, accn, end)
            if doc:
                try:
                    text = X.fetch_document(cik, accn, doc) or ""
                    ratios = {x for rows in tables(text) if any("consolidated p&c" in " ".join(row).lower() for row in rows)
                              and any("years ended" in " ".join(row).lower() for row in rows)
                              and (x := _pc_table(rows, end)) is not None}
                    x = _only(ratios)
                    if x is not None:
                        hit = x, f"SEC {accn} {doc} consolidated annual P&C table (3 ratios reconciled)"
                except (OSError, RuntimeError, ValueError):
                    pass
        v["sec_combined_ratio"] = hit[0] if hit else None
        r["prov"]["combined_ratio"] = hit[1] if hit else "No reconciled annual P&C underwriting disclosure"
        r["flags"].add("sec_pc_reconciled" if hit else "gap_pc_scope")
        return None
    npl = bank_npl(cik, accn, end, r["currency"])
    # A numerator on its own must not be divided by a different net loan portfolio.
    if not npl:
        v["nonaccrual"] = None
    else:
        r["prov"]["npl"] = npl["source"]
        r["flags"].add("sec_firmwide_npl")
    return npl
