"""SEC records, pipeline 1.1 (v1.1 plan sections 5-6).

Two steps:
1. ``build_book(facts)``: every candidate tag's value for every fiscal year (and the
   following 10-Q year-to-date periods), first-filed and last-filed, with accession.
2. ``resolve(book, asof, track, presented)``: the frozen representation as of ``asof``.
   For each canonical field one tag is chosen from the latest annual filing filed by
   ``asof``: the first dictionary candidate presented on that filing's face statements
   (SEC Financial Statement Data Sets), else the first candidate reported in that filing,
   else the candidate reported most recently. The same tag is used for every year.
   A year without it is a gap, except before the tag's first appearance, where a class-A
   equivalent (same concept, official deprecation) or an alternative proven equal in the
   same filing (|diff| <= 0.5%) is spliced. Class-B derivations (identities) are used only
   when the company never reported the concept by ``asof``, and then for every year.
No year-level substitution by a non-equivalent tag (fixes the v1.0 G2 tag swaps).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

from .canonical import (ALT_AGGREGATES, ANNUAL_FORMS, DA_PARTS, DA_TAGS, DEBT_LT, DEBT_ST, DEBT_ST_PARTS,
                        DEBT_TOTAL_INCL_LEASE, IF, KEY_FLOW_TAGS, LEASE_IF, LEASE_IF_TOTAL, LEASE_US, SUM_TAGS, TAGS,
                        US, _choose_currency, _days)

SPLICE_TOL = 0.005
QUARTER_FORMS = {"10-Q", "10-Q/A"}

# v1.1.2 coverage release (data layer; off = v1.1.1 behaviour, so the frozen release stays reproducible)
COVERAGE_V112 = False
SBC_NOTES = (US, "AllocatedShareBasedCompensationExpense")
SBC_FACE_TAGS = {"ShareBasedCompensation", "AdjustmentsForSharebasedPayments", "AllocatedShareBasedCompensationExpense"}
PROV_V112 = [(US, "AccruedCappingClosurePostClosureAndEnvironmentalCostsNoncurrent")]
INTEREST_UB = (US, "InterestExpenseIncludingOtherFinancialCharges")     # extension face line mapped by label (FSDS)
LEASE_FACE = [(US, "LeaseLiabilitiesFaceCurrent"), (US, "LeaseLiabilitiesFaceNoncurrent")]      # idem (total leases)
FIN_LEASE_TOTAL = (US, "FinanceLeaseLiability")     # taxonomy total of the two finance-lease parts (same concept)
OP_LEASE_TOTAL = (US, "OperatingLeaseLiability")
NP_FIELDS = ("capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received")


def _prov_tags():
    return SUM_TAGS["lt_provisions"] + (PROV_V112 if COVERAGE_V112 else [])


def _np_tags(f: str) -> set:
    tags = {t for _, t in SUM_TAGS[f]} | {t for _, t in ALT_AGGREGATES.get(f, [])}
    return tags | (SBC_FACE_TAGS if f == "sbc" else set())

V11_TAGS: Dict[str, List[Tuple[str, str]]] = {
    "op_lease_liab": [(US, "OperatingLeaseLiability")],
    "op_lease_cost": [(US, "OperatingLeaseCost"), (US, "OperatingLeaseExpense")],
    "op_lease_rate": [(US, "OperatingLeaseWeightedAverageDiscountRatePercent"), (US, "LesseeOperatingLeaseDiscountRate")],
    "interest_incurred": [(US, "InterestCostsIncurred")],
    "interest_capitalized": [(US, "InterestCostsCapitalized")],
    "acquisitions": [(US, "PaymentsToAcquireBusinessesNetOfCashAcquired"), (US, "PaymentsToAcquireBusinessesGross"),
                     (IF, "CashFlowsUsedInObtainingControlOfSubsidiariesOrOtherBusinessesClassifiedAsInvestingActivities")],
    "issuance_ex_plans": [(US, "ProceedsFromIssuanceOfCommonStock"), (IF, "ProceedsFromIssuingShares")],
    "inventory": [(US, "InventoryNet"), (US, "InventoryRealEstate"), (US, "InventoryOperativeBuilders"), (IF, "Inventories")],
    "inventory_increase": [(US, "IncreaseDecreaseInInventories"), (US, "IncreaseDecreaseInFinishedGoodsAndWorkInProcessInventories")],
    "cet1_ratio": [(US, "CommonEquityTierOneCapitalRatio")],
    "net_interest_nonop": [(US, "InterestIncomeExpenseNonoperatingNet"), (US, "InterestIncomeExpenseNet")],
}
OP_LEASE_PARTS = [(US, "OperatingLeaseLiabilityCurrent"), (US, "OperatingLeaseLiabilityNoncurrent")]

# v1.1 semantic debt dictionary: totals are never mixed with components (fixes v1.0 lists).
DEBT_ST_TOTAL = [(US, "DebtCurrent"), (IF, "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings")]
DEBT_ST_GROUPS = [  # each inner list: alternatives (first present wins); groups are summed
    [[(US, "ShortTermBorrowings")], [(US, "CommercialPaper"), (US, "OtherShortTermBorrowings"), (US, "LinesOfCreditCurrent")],
     [(IF, "ShorttermBorrowings")]],
    [[(US, "LongTermDebtCurrent")], [(US, "LongTermDebtAndCapitalLeaseObligationsCurrent")],
     [(US, "SeniorNotesCurrent"), (US, "ConvertibleNotesPayableCurrent"), (US, "ConvertibleDebtCurrent")],
     [(IF, "CurrentPortionOfLongtermBorrowings")]],
]
DEBT_LT_TOTAL = [(US, "LongTermDebtNoncurrent"), (US, "LongTermDebtAndCapitalLeaseObligations"),
                 (IF, "NoncurrentPortionOfNoncurrentBorrowings"), (IF, "NoncurrentBorrowings"), (IF, "LongtermBorrowings")]
DEBT_LT_PARTS = [(US, "LongTermNotesPayable"), (US, "OtherLongTermDebtNoncurrent"), (US, "SeniorLongTermNotes"),
                 (US, "ConvertibleNotesPayableNoncurrent"), (US, "ConvertibleDebtNoncurrent"), (US, "ConvertibleLongTermNotesPayable")]



# class A: same concept (official US-GAAP deprecation -> replacement)
# v1.1.1: ordered tuples (total concepts first). v1.1 used sets, whose iteration order depends on the
# process hash seed: the splice chosen for a year could differ between runs (e.g. FTNT 2009-2016 revenue
# spliced from goods-only revenue in some processes). Goods-only concepts are equivalent to the total only
# when the year reports no services counterpart (GOODS_ONLY guard below).
CLASS_A = [
    ((US, "RevenueFromContractWithCustomerExcludingAssessedTax"), (US, "SalesRevenueNet"), (US, "SalesRevenueGoodsNet")),
    ((US, "CostOfGoodsAndServicesSold"), (US, "CostOfGoodsSold")),
    ((US, "InterestPaidNet"), (US, "InterestPaid")),
    # declared equivalent for its only use (effective tax rate = sum tax / sum pretax): the two US-GAAP pretax
    # subtotals differ by equity-method income
    ((US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
     (US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments")),
]
# goods-only concept -> its services counterpart: when the counterpart is reported (non-zero) in the year, the
# goods-only value is a component of the total, not an equivalent (inclusion, plan 6.1)
GOODS_ONLY = {(US, "SalesRevenueGoodsNet"): (US, "SalesRevenueServicesNet"), (US, "CostOfGoodsSold"): (US, "CostOfServices")}

DURATION = {"revenue", "cogs", "gross_profit", "ebit", "fin_expense", "interest_paid", "pretax", "tax", "ni", "ni_parent",
            "equity_income", "cfo", "cfi", "cff", "provisions", "bank_net_revenue", "noninterest_expense",
            "premiums_earned", "claims", "acquisition_costs", "other_underwriting", "equity_fv_gains",
            "op_lease_cost", "interest_incurred", "interest_capitalized", "acquisitions", "issuance_ex_plans",
            "inventory_increase", "net_interest_nonop", "da", "capex", "sbc", "issuance", "buybacks",
            "dividends_paid", "dividends_received"}
ABS = {"capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received", "acquisitions",
       "issuance_ex_plans", "op_lease_cost", "interest_incurred", "interest_capitalized", "da"}
INSTANT_SINGLE = {"st_investments": SUM_TAGS["st_investments"], "debt_total_incl": DEBT_TOTAL_INCL_LEASE,
                  "lease_if_total": LEASE_IF_TOTAL}
BAL_FIELDS = ("total_assets", "current_assets", "cash", "current_liabilities", "equity_total", "equity_parent",
              "ppe_net", "loans")


def single_fields() -> Dict[str, List[Tuple[str, str]]]:
    out = dict(TAGS)
    out.update(V11_TAGS)
    out.update(INSTANT_SINGLE)
    out["da_total"] = DA_TAGS
    out["debt_st"] = DEBT_ST_TOTAL
    out["debt_lt"] = DEBT_LT_TOTAL
    for f, cands in ALT_AGGREGATES.items():
        out[f"agg_{f}"] = cands
    return out


def is_duration(field: str) -> bool:
    base = field[4:] if field.startswith("agg_") else field
    return base in DURATION or base == "da_total"


def dictionary_tags() -> set:
    tags = set()
    for cands in single_fields().values():
        tags |= {t for _, t in cands}
    for lst in (SUM_TAGS.values()):
        tags |= {t for _, t in lst}
    for lst in (DEBT_ST_PARTS, LEASE_US, LEASE_IF, OP_LEASE_PARTS, *DA_PARTS, DEBT_LT_PARTS):
        tags |= {t for _, t in lst}
    for grp in DEBT_ST_GROUPS:
        for alt in grp:
            tags |= {t for _, t in alt}
    tags |= {"LongTermDebt", "LongTermDebtCurrent", "DebtInstrumentCarryingAmount",
             "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
             "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign", "IncomeLossFromContinuingOperations"}
    return tags


EXTRA_TAGS = [(US, "LongTermDebt"), (US, "LongTermDebtCurrent"), (US, "DebtInstrumentCarryingAmount"),
              (US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"),
              (US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign"),
              (US, "IncomeLossFromContinuingOperations"), (US, "SalesRevenueServicesNet"),
              (US, "LesseeOperatingLeaseLiabilityPaymentsDue"),
              SBC_NOTES, INTEREST_UB, *PROV_V112, *LEASE_FACE, FIN_LEASE_TOTAL]
EXTRA_DURATION = {"IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
                  "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign", "IncomeLossFromContinuingOperations",
                  "SalesRevenueServicesNet", SBC_NOTES[1], INTEREST_UB[1]}


def _all_candidates() -> Dict[Tuple[str, str], bool]:
    """tag -> is_duration"""
    out: Dict[Tuple[str, str], bool] = {}
    for f, cands in single_fields().items():
        for c in cands:
            out[c] = out.get(c, False) or is_duration(f)
    for f, lst in SUM_TAGS.items():
        for c in lst:
            out[c] = out.get(c, False) or (f != "st_investments" and f != "lt_provisions")
    for lst in (DEBT_ST_PARTS, LEASE_US, LEASE_IF, OP_LEASE_PARTS, DEBT_LT_PARTS):
        for c in lst:
            out.setdefault(c, False)
    for grp in DEBT_ST_GROUPS:
        for alt in grp:
            for c in alt:
                out.setdefault(c, False)
    for parts in DA_PARTS:
        for c in parts:
            out[c] = True
    for c in EXTRA_TAGS:
        out[c] = c[1] in EXTRA_DURATION
    return out


ALL_CANDS = _all_candidates()


# ------------------------------------------------------------------ facts index
class _Idx:
    def __init__(self, facts: dict, unit: str):
        self.facts, self.unit = facts, unit
        self._c: Dict[Tuple[str, str], Dict[str, list]] = {}

    def by_end(self, tax: str, tag: str) -> Dict[str, list]:
        key = (tax, tag)
        if key not in self._c:
            units = self.facts.get(tax, {}).get(tag, {}).get("units", {})
            vals = units.get(self.unit)
            if vals is None:
                vals = units.get("pure", [])
            d: Dict[str, list] = defaultdict(list)
            for x in vals:
                d[x.get("end")].append(x)
            self._c[key] = d
        return self._c[key]

    def pick(self, tax, tag, end, start=None, forms=None, tol_end=0):
        """(first, last) facts for the period: first/last by filing date; each (val, filed, accn, form)."""
        cands = []
        ends = [end] if not tol_end else [e for e in self.by_end(tax, tag)
                                          if e and abs((pd.Timestamp(e) - pd.Timestamp(end)).days) <= tol_end]
        for e in ends:
            for x in self.by_end(tax, tag).get(e, ()):
                s = x.get("start")
                if start is not None:
                    if s is None or abs((pd.Timestamp(s) - pd.Timestamp(start)).days) > 10:
                        continue
                elif s is not None:
                    continue
                allowed = forms if forms is not None else ANNUAL_FORMS | QUARTER_FORMS
                if x.get("form") not in allowed and not (x.get("audited_prospectus") and allowed & ANNUAL_FORMS):
                    continue
                cands.append(x)
        if not cands:
            return None
        cands.sort(key=lambda x: (x.get("filed", ""), x.get("accn", "")))
        f, l = cands[0], cands[0]
        for nxt in cands[1:]:
            # A comparative rounded to a coarser XBRL decimals interval is not a restatement.
            # Never infer precision from trailing zeros in a legitimate reported amount.
            old_d, new_d = l.get("decimals"), nxt.get("decimals")
            if old_d is not None and new_d is not None and str(new_d).lstrip("-").isdigit():
                old_d = float("inf") if old_d == "INF" else int(old_d)
                if old_d > int(new_d) and abs(l["val"] - nxt["val"]) <= .5 * 10 ** -int(new_d):
                    continue
            l = nxt
        mk = lambda x: (float(x["val"]), x.get("filed"), x.get("accn"), x.get("form"))
        return mk(f), mk(l), {x.get("accn"): float(x["val"]) for x in cands}


def _annual_periods(idx: _Idx) -> Dict[str, Tuple[str, str, str]]:
    """end -> (start, first filed, accession of the first annual filing reporting the year)."""
    periods: Dict[str, Counter] = defaultdict(Counter)
    first: Dict[str, Tuple[str, str]] = {}
    for tax, tag in KEY_FLOW_TAGS:
        for e, lst in idx.by_end(tax, tag).items():
            for x in lst:
                if (x.get("form") not in ANNUAL_FORMS and not x.get("audited_prospectus")) or not x.get("start"):
                    continue
                d = _days(x["start"], x["end"])
                if 350 <= d <= 380:
                    periods[e][x["start"]] += 1
                    f = (x.get("filed") or "9999", x.get("accn") or "")
                    if e not in first or f < first[e]:
                        first[e] = f
    out = {e: (st.most_common(1)[0][0], first[e][0], first[e][1]) for e, st in periods.items()}
    kept: Dict[str, Tuple[str, str, str]] = {}
    last = None
    for e in sorted(out):
        if last is not None and (pd.Timestamp(e) - pd.Timestamp(last)).days < 45:
            if sum(periods[e].values()) > sum(periods[last].values()):
                del kept[last]
                kept[e] = out[e]
                last = e
            continue
        kept[e] = out[e]
        last = e
    return kept


def build_book(facts_json: dict) -> Optional[dict]:
    facts = facts_json.get("facts", {})
    unit = facts_json.get("_audited_prospectus_unit") or _choose_currency(facts)
    if unit is None:
        return None
    idx = _Idx(facts, unit)
    periods = _annual_periods(idx)
    if not periods:
        return None
    ends = sorted(periods)
    years = []
    tag_first_end: Dict[Tuple[str, str], str] = {}
    tag_accns: Dict[Tuple[str, str], set] = defaultdict(set)
    for i, e in enumerate(ends):
        s, filed, accn = periods[e]
        prev = ends[i - 1] if i > 0 else None
        cand, cand_open = {}, {}
        for tg, dur in ALL_CANDS.items():
            h = idx.pick(tg[0], tg[1], e, s if dur else None, forms=ANNUAL_FORMS)
            if h is not None:
                cand[tg] = h
                tag_first_end.setdefault(tg, e)
                tag_accns[tg] |= set(h[2])
            if not dur and prev is not None:
                ho = idx.pick(tg[0], tg[1], prev, None, forms=ANNUAL_FORMS)
                if ho is not None:
                    cand_open[tg] = ho
        years.append({"fy_end": e, "fy_start": s, "filed": filed, "accn": accn, "prev_end": prev,
                      "cand": cand, "cand_open": cand_open})
    quarters = _quarter_rows(idx, ends, periods)
    taxonomies = {tax for tax in (US, IF) if tax in facts}
    return {"unit": unit, "years": years, "quarters": quarters, "tag_first_end": tag_first_end,
            "crypto_purchase_accessions": facts_json.get("_crypto_purchase_accessions", ()),
            "tag_accns": tag_accns, "taxonomies": taxonomies}


def _quarter_rows(idx, ends, periods):
    # 10-Q year-to-date periods after each fiscal year (TTM).
    quarters = []
    for i, e in enumerate(ends):
        fy_start_next = (pd.Timestamp(e) + pd.Timedelta(days=1))
        qs: Dict[str, Tuple[str, str]] = {}
        for tax, tag in KEY_FLOW_TAGS:
            for qe, lst in idx.by_end(tax, tag).items():
                for x in lst:
                    if x.get("form") not in QUARTER_FORMS or not x.get("start") or not qe:
                        continue
                    if abs((pd.Timestamp(x["start"]) - fy_start_next).days) > 10:
                        continue
                    d = _days(x["start"], qe)
                    if 60 <= d <= 300:
                        f = (x.get("filed") or "9999", x.get("accn") or "")
                        if qe not in qs or f < qs[qe]:
                            qs[qe] = f
        for qe, (qfiled, qaccn) in sorted(qs.items()):
            s_prev = periods[e][0]
            qe_prev = (pd.Timestamp(qe) - pd.DateOffset(years=1)).strftime("%Y-%m-%d")
            ytd, ytd_prev, bal, bal_prev = {}, {}, {}, {}
            for tg, dur in ALL_CANDS.items():
                if dur:
                    h = idx.pick(tg[0], tg[1], qe, fy_start_next.strftime("%Y-%m-%d"), forms=QUARTER_FORMS)
                    if h is not None:
                        ytd[tg] = h
                    hp = idx.pick(tg[0], tg[1], qe_prev, s_prev, forms=QUARTER_FORMS, tol_end=10)
                    if hp is not None:
                        ytd_prev[tg] = hp
                else:
                    h = idx.pick(tg[0], tg[1], qe, None, forms=QUARTER_FORMS)
                    if h is not None:
                        bal[tg] = h
                    hp = idx.pick(tg[0], tg[1], qe_prev, None, forms=QUARTER_FORMS, tol_end=10)
                    if hp is not None:
                        bal_prev[tg] = hp
            quarters.append({"q_end": qe, "after_fy": e, "fy_start": fy_start_next.strftime("%Y-%m-%d"),
                             "filed": qfiled, "accn": qaccn, "ytd": ytd, "ytd_prev": ytd_prev,
                             "bal": bal, "bal_prev": bal_prev})
    return quarters


def successor_quarters(book, facts_json):
    """Use a declared predecessor's FY only when the successor filing itself reconciles
    both the fiscal balance sheet and its prior-year YTD operating results/cash flows."""
    year = book["years"][-1]
    end = year["fy_end"]
    idx = _Idx(facts_json.get("facts", {}), book["unit"])
    added = []
    for q in _quarter_rows(idx, [end], {end: (year["fy_start"],)}):
        prior_date = (pd.Timestamp(q["q_end"]) - pd.DateOffset(years=1)).date().isoformat()
        prev = next((v for v in book["quarters"] if v["q_end"] == prior_date), None)
        if not prev:
            continue
        def agrees(old, new):
            return old is not None and new is not None and q["accn"] in new[2] and old[1][0] == new[2][q["accn"]]
        if not all(agrees(year["cand"].get(tag), idx.pick(*tag, end, forms=QUARTER_FORMS))
                   for tag in ((US, "Assets"), (US, "StockholdersEquity"))):
            continue
        if not all(agrees(prev["ytd"].get(tag), q["ytd_prev"].get(tag))
                   for tag in ((US, "NetIncomeLoss"), (US, "NetCashProvidedByUsedInOperatingActivities"))):
            continue
        q["bal_prev"] = {**prev["bal"], **q["bal_prev"]}
        added.append(q)
    ends = {q["q_end"] for q in added}
    return {**book, "quarters": [q for q in book["quarters"] if q["q_end"] not in ends] + added}


# ------------------------------------------------------------------ resolution
def _group_a(tag) -> list:
    """Class-A equivalents of ``tag`` in declared order (deterministic)."""
    for g in CLASS_A:
        if tag in g:
            return [c for c in g if c != tag]
    return []


def _goods_only_blocked(alt, cand: dict) -> bool:
    """A goods-only concept is not an equivalent of the total when its services counterpart is non-zero."""
    sv = GOODS_ONLY.get(alt)
    if sv is None:
        return False
    h = cand.get(sv)
    return h is not None and float(h[0][0]) != 0.0


def _val(h, track):
    if h is None:
        return None
    x = h[0] if track == "pit" else h[1]
    return x


def freeze(book: dict, years: List[dict], presented: Dict[str, set], asof: Optional[pd.Timestamp]) -> Dict[str, Optional[Tuple[str, str]]]:
    """Frozen tag per single field as of the latest annual filing in ``years``."""
    L = years[-1]
    pres = presented.get(L["accn"], set())
    stamp = asof.strftime("%Y-%m-%d") if asof is not None else "9999"
    # taxonomy of the latest annual filing (presented tag names are matched within it only)
    kinds = {t[0] for t, h in L["cand"].items() if h[0][2] == L["accn"]}
    l_tax = IF if kinds == {IF} else (US if US in kinds else (IF if IF in kinds else US))
    out = {}
    for f, cands in single_fields().items():
        known = [c for c in cands if c in book["tag_first_end"] and book["tag_first_end"][c] <= L["fy_end"]]
        # presented on the face of the latest annual filing (document structure, independent of fact values:
        # removing facts never switches the concept); class-B identities are allowed only outside the span in
        # which the frozen tag carries values (see resolve.derivable)
        # presented on the face (within the filing's taxonomy) and known in company facts by asof; a presented tag
        # with no fact at all is a source inconsistency (FS Data Sets vs company facts) and is not frozen
        choice = next((c for c in known if c[0] == l_tax and c[1] in pres), None)
        # structural choices (aggregate vs parts, debt structure, D&A total) follow the face presentation only;
        # a note-level total does not override the components presented on the face
        structural = f.startswith("agg_") or f in ("debt_total_incl", "debt_st", "debt_lt", "da_total", "lease_if_total")
        if choice is None and not (structural and pres):
            choice = next((c for c in known if L["accn"] in book["tag_accns"].get(c, ())), None)
        if choice is None and known and not structural:
            # reported most recently (latest fiscal year with a fact filed by asof)
            best = None
            for c in known:
                for j in range(len(years) - 1, -1, -1):
                    h = years[j]["cand"].get(c)
                    if h is not None and (h[0][1] or "9999") <= stamp:
                        if best is None or j > best[0]:
                            best = (j, c)
                        break
            choice = best[1] if best else None
        out[f] = choice
    return out


def _common_periods(years: List[dict], tag, alt) -> List[Tuple[str, bool]]:
    """(fy_end, equal within 0.5%) for every period where both tags are reported (same filing when both appear in one)."""
    out = []
    for y in years:
        a, b = y["cand"].get(tag), y["cand"].get(alt)
        if a is None or b is None:
            continue
        same = [(va, b[2][accn]) for accn, va in a[2].items() if accn in b[2]]
        if same:
            ok = any(abs(va - vb) <= SPLICE_TOL * max(abs(va), 1.0) for va, vb in same)
        else:
            va, vb = a[0][0], b[0][0]
            ok = abs(va - vb) <= SPLICE_TOL * max(abs(va), 1.0)
        out.append((y["fy_end"], ok))
    return out


def _proven_alt(years: List[dict], tag, alt, stamp: str) -> bool:
    """Candidate alternative: equal to the frozen tag within 0.5% in some common period (v1.1 rule; the splice of a
    given year is then checked locally by _near_ok)."""
    return any(ok for _, ok in _common_periods(years, tag, alt))


def _near_ok(years: List[dict], tag, alt, at: str) -> bool:
    """v1.1.1: the alternative splices the year ``at`` only if it equals the frozen tag in the common period(s) nearest
    in time to ``at`` (both sides on a tie). v1.1 accepted any matching period, so a coincidence far away spliced a
    different concept (CME: cash incl. clearing-house restricted cash, 32x the cash, next to periods where they differ);
    requiring every period instead rejected legitimate splices (INTC equity before minority interests existed)."""
    cp = _common_periods(years, tag, alt)
    if not cp or not at:
        return False
    try:
        t = pd.Timestamp(at)
    except (ValueError, TypeError):
        return False
    dist = [(abs((pd.Timestamp(e) - t).days), ok) for e, ok in cp]
    dmin = min(d for d, _ in dist)
    return all(ok for d, ok in dist if d - dmin <= 31)


def resolve(book: dict, asof: Optional[pd.Timestamp], track: str, presented: Optional[Dict[str, set]] = None,
            frozen: Optional[dict] = None) -> Tuple[List[dict], Optional[dict], dict]:
    """Annual records known at ``asof`` (filed <= asof; all if None), the TTM record if a newer
    10-Q exists, and the frozen map. Values keep the first-filed (PIT) or last-filed (REV) fact."""
    presented = presented or {}
    stamp = asof.strftime("%Y-%m-%d") if asof is not None else "9999-12-31"
    years = [y for y in book["years"] if (y["filed"] or "9999") <= stamp]
    if not years:
        return [], None, {}
    fz = frozen or freeze(book, years, presented, asof)
    fz = {**fz, "_years_ref": years}          # v1.1.1: local splice checks (_near_ok) in helpers
    # taxonomy switch (e.g. US-GAAP -> IFRS): years filed in the other taxonomy use that taxonomy's frozen tags
    tax_of = {}
    for y in years:
        kinds = {t[0] for t in y["cand"] if t in ALL_CANDS and y["cand"][t][0][2] == y["accn"]}
        tax_of[y["fy_end"]] = "ifrs-full" if kinds == {IF} else ("us-gaap" if US in kinds else None)
    main_tax = tax_of.get(years[-1]["fy_end"])
    fz_other = None
    other_years = [y for y in years if tax_of.get(y["fy_end"]) not in (None, main_tax)]
    if other_years and frozen is None:
        fz_other = freeze(book, other_years, presented, asof)
    if "_debt_struct_proven" not in fz:
        fz["_debt_struct_proven"] = False
        tot = fz.get("debt_total_incl")
        if tot is not None:
            st_c = next((c for c in DEBT_ST_TOTAL if any(y["cand"].get(c) for y in years)), None)
            lt_c = next((c for c in DEBT_LT_TOTAL if any(y["cand"].get(c) for y in years)), None)
            fz["_alt_debt_st"], fz["_alt_debt_lt"] = st_c, lt_c
            for y in years:
                a = y["cand"].get(tot)
                b = y["cand"].get(lt_c) if lt_c else None
                if a is None or b is None:
                    continue
                if st_c is not None and y["cand"].get(st_c) is not None:
                    stv = y["cand"][st_c][0][0]
                else:
                    vals, _ = _parts(y["cand"], DEBT_ST_GROUPS, "pit")
                    stv = sum(x for x in vals.values() if x is not None)
                comp = b[0][0] + stv
                if abs(a[0][0] - comp) <= SPLICE_TOL * max(abs(a[0][0]), 1.0):
                    fz["_debt_struct_proven"] = True
                    break
    if "_lt_splice" not in fz:
        fz["_lt_splice"] = None
        if fz.get("debt_lt") is None and fz.get("debt_total_incl") is None:
            for alt in DEBT_LT_TOTAL:
                for y in years:
                    a, b, c = y["cand"].get((US, "LongTermDebt")), y["cand"].get(alt), y["cand"].get((US, "LongTermDebtCurrent"))
                    if a is None or b is None:
                        continue
                    net = a[0][0] - (c[0][0] if c else 0.0)
                    if abs(net - b[0][0]) <= SPLICE_TOL * max(abs(net), 1.0):
                        fz["_lt_splice"] = alt
                        break
                if fz["_lt_splice"]:
                    break
    alts_cache: Dict[Tuple, list] = {}

    def alt_tags(field, tag):
        key = (field, tag)
        if key not in alts_cache:
            group = _group_a(tag)
            others = [c for c in single_fields()[field] if c != tag and c not in group]
            proven = [c for c in others if _proven_alt(years, tag, c, stamp)]
            alts_cache[key] = list(group) + proven
        return alts_cache[key]

    def value(field, y, cand_key="cand"):
        tag = fz.get(field)
        if fz_other is not None and tax_of.get(y["fy_end"]) not in (None, main_tax):
            tag = fz_other.get(field)
        if tag is None:
            return None, None, None
        h = y[cand_key].get(tag)
        if h is not None:
            x = _val(h, track)
            return x[0], x[1], f"{tag[0]}:{tag[1]}"
        if cand_key == "cand":
            # frozen tag missing this year: class-A equivalent or an alternative proven equal (<= 0.5%)
            # for a common period; otherwise a gap
            for alt in alt_tags(field, tag):
                h = y[cand_key].get(alt)
                if h is not None and not _goods_only_blocked(alt, y[cand_key]) and \
                        (alt in _group_a(tag) or _near_ok(years, tag, alt, y["fy_end"])):
                    x = _val(h, track)
                    return x[0], x[1], f"{alt[0]}:{alt[1]} (spliced: equivalent of {tag[1]})"
        return None, None, None

    # last fiscal year with a value for each frozen tag: after it the tag is discontinued and the
    # class-B identity may be used (temporal continuity; holes inside the series stay gaps)
    last_end, first_end = {}, {}
    for f, tag in fz.items():
        if not isinstance(tag, tuple):
            continue
        ends = [y["fy_end"] for y in years if y["cand"].get(tag) is not None or
                any(y["cand"].get(a) is not None for a in _group_a(tag))]
        last_end[f] = max(ends) if ends else None
        first_end[f] = min(ends) if ends else None

    def derivable(f, y):
        """Class-B identity allowed when the concept is not reported in that year's continuous span:
        never reported, before its first or after its last appearance. Holes inside stay gaps."""
        tag = fz.get(f)
        if tag is None:
            return True
        le, fe = last_end.get(f), first_end.get(f)
        return le is not None and (y["fy_end"] > le or y["fy_end"] < fe)

    fz["_alts"] = {f: alt_tags(f, fz[f]) for f in BAL_FIELDS + ("st_investments", "op_lease_liab")
                   if isinstance(fz.get(f), tuple)}
    for f in ("debt_st", "debt_lt"):
        fz[f"_alts_debt_{f[-2:]}"] = alt_tags(f, fz[f]) if isinstance(fz.get(f), tuple) else []
    fz["_st_comp_proven"] = False
    if isinstance(fz.get("debt_st"), tuple):
        for y in years:
            a = y["cand"].get(fz["debt_st"])
            vals, _ = _parts(y["cand"], DEBT_ST_GROUPS, "pit")
            if a is not None and vals and abs(a[0][0] - sum(vals.values())) <= SPLICE_TOL * max(abs(a[0][0]), 1.0):
                fz["_st_comp_proven"] = True
                break
    # the expense concept in the notes is used only by a company that reports it for the latest fiscal year (a partial or
    # discontinued series, e.g. one award type tagged without dimension in older years, is not the total)
    sbc_notes_known = COVERAGE_V112 and bool(years) and years[-1]["cand"].get(SBC_NOTES) is not None
    recs = []
    for i, y in enumerate(years):
        v, vf, prov, flags = {}, {}, {}, set()

        def put(field, x, filed, src):
            v[field] = x
            if x is not None:
                vf[field] = filed
                prov[field] = src

        for f in list(TAGS) + list(V11_TAGS):
            x, fd, src = value(f, y)
            put(f, x, fd, src)
        for f in ("fin_expense", "provisions", "op_lease_cost", "interest_incurred", "interest_capitalized"):
            if v.get(f) is not None:
                v[f] = abs(v[f])
        # class-B derivations only for concepts never reported by asof
        if derivable("gross_profit", y) and v.get("gross_profit") is None and v.get("revenue") is not None and v.get("cogs") is not None:
            put("gross_profit", v["revenue"] - v["cogs"], max(vf.get("revenue", ""), vf.get("cogs", "")), "derived revenue - cogs")
        if derivable("pretax", y) and v.get("pretax") is None:
            h1 = y["cand"].get((US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"))
            h2 = y["cand"].get((US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign"))
            hc = y["cand"].get((US, "IncomeLossFromContinuingOperations"))
            if h1 is not None and h2 is not None:
                a, b = _val(h1, track), _val(h2, track)
                put("pretax", a[0] + b[0], max(a[1] or "", b[1] or ""), "derived domestic + foreign pretax")
            elif hc is not None and v.get("tax") is not None:
                a = _val(hc, track)
                put("pretax", a[0] + v["tax"], max(a[1] or "", vf.get("tax", "")), "derived continuing operations + tax")
            elif v.get("ni") is not None and v.get("tax") is not None:
                put("pretax", v["ni"] + v["tax"], max(vf.get("ni", ""), vf.get("tax", "")), "derived net income + tax")
                flags.add("pretax_derived")
        if derivable("fin_expense", y) and v.get("fin_expense") is None and v.get("net_interest_nonop") is not None and v["net_interest_nonop"] < 0:
            # net interest expense is a LOWER bound of gross interest expense: best case only (v1.1)
            v["fin_expense_lower"] = -v["net_interest_nonop"]
            flags.add("interest_net_lower_bound")
        if COVERAGE_V112 and v.get("fin_expense") is None and y["cand"].get(INTEREST_UB) is not None:
            # v1.1.2: face line 'interest expense and other financial charges' (extension element mapped by label):
            # interest expense is one of its components, so it is an upper bound (worst case only)
            a = _val(y["cand"][INTEREST_UB], track)
            v["fin_expense_upper"] = abs(a[0])
            prov["fin_expense_upper"] = f"FSDS face extension (label: interest expense and other financial charges)"
            flags.add("interest_upper_bound_face")
        if derivable("ebit", y) and v.get("ebit") is None and v.get("pretax") is not None:
            fe = v.get("fin_expense") if v.get("fin_expense") is not None else v.get("fin_expense_lower")
            if fe is not None:
                put("ebit", v["pretax"] + fe - (v.get("equity_income") or 0.0), vf.get("pretax", ""),
                    "derived pretax + interest expense - equity income")
                flags.add("ebit_derived")
        # DA: frozen total tag; parts only when no total tag was ever reported
        if fz.get("da_total") is not None:
            x, fd, src = value("da_total", y)
            put("da", abs(x) if x is not None else None, fd, src)
        else:
            got = False
            for parts in DA_PARTS:
                hs = [y["cand"].get(p) for p in parts]
                if any(h is not None for h in hs):
                    xs = [_val(h, track) for h in hs if h is not None]
                    put("da", sum(abs(a[0]) for a in xs), max(a[1] or "" for a in xs), "+".join(p[1] for p, h in zip(parts, hs) if h is not None))
                    got = True
                    break
            if not got:
                v["da"] = None
        # optional summed components: frozen aggregate tag, else parts (G3 domain)
        for f in ("capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received"):
            if fz.get(f"agg_{f}") is not None:
                x, fd, src = value(f"agg_{f}", y)
                put(f, abs(x) if x is not None else None, fd, src)
            else:
                tot, found, fds, parts = 0.0, [], [], {}
                for c in SUM_TAGS[f]:
                    h = y["cand"].get(c)
                    if h is not None:
                        a = _val(h, track)
                        tot += abs(a[0])
                        found.append(c[1])
                        fds.append(a[1] or "")
                        parts[c] = abs(a[0])
                put(f, tot if found else None, max(fds) if fds else None, "+".join(found))
                v["_sumparts_" + f] = parts          # v1.1.1: per-component evidence (see _sum_parts_evidence)
            if COVERAGE_V112 and f == "sbc" and v.get("sbc") is None and y["cand"].get(SBC_NOTES) is not None:
                pres_y = (presented or {}).get(y["accn"]) or set()
                on_face = SBC_NOTES[1] in pres_y
                if on_face or (sbc_notes_known and pres_y and not (pres_y & SBC_FACE_TAGS)):
                    # v1.1.2: the cash-flow face shows share-based compensation under the expense concept, or shows no
                    # SBC line at all (aggregated in other items): the expense reported for the year measures it
                    a = _val(y["cand"][SBC_NOTES], track)
                    put("sbc", abs(a[0]), a[1], ("face" if on_face else "notes") + ": AllocatedShareBasedCompensationExpense")
                    v["_sumparts_sbc"] = {SBC_NOTES: abs(a[0])}
                    flags.add("sbc_expense_concept" if on_face else "sbc_from_notes")
        x, fd, src = value("st_investments", y)
        put("st_investments", x, fd, src)
        tot, found, fds = 0.0, [], []
        for c in _prov_tags():
            h = y["cand"].get(c)
            if h is not None:
                a = _val(h, track)
                tot += a[0]
                found.append(c[1])
                fds.append(a[1] or "")
        put("lt_provisions", tot if found else None, max(fds) if fds else None, "+".join(found))
        # debt structure (frozen), current and opening balance
        for ck, pf in (("cand", ""), ("cand_open", "open_")):
            if pf and y["prev_end"] is None:
                continue
            _debt_lease(v, vf, prov, y, ck, pf, fz, track, book)
            if pf:
                for f in BAL_FIELDS:
                    x, fd, src = _value_open(fz, f, y, track)
                    put(pf + f, x, fd, src)
                x, fd, src = _value_open(fz, "st_investments", y, track)
                put(pf + "st_investments", x, fd, src)
                tot, found = 0.0, []
                for c in _prov_tags():
                    h = y["cand_open"].get(c)
                    if h is not None:
                        tot += _val(h, track)[0]
                        found.append(c[1])
                put(pf + "lt_provisions", tot if found else None, None, "+".join(found))
                x, fd, src = _value_open(fz, "op_lease_liab", y, track)
                put(pf + "op_lease_liab", x, fd, src)
        # operating lease liability: frozen total, else current + noncurrent parts
        if v.get("op_lease_liab") is None and fz.get("op_lease_liab") is None:
            hs = [y["cand"].get(p) for p in OP_LEASE_PARTS]
            if any(h is not None for h in hs):
                xs = [_val(h, track) for h in hs if h is not None]
                put("op_lease_liab", sum(a[0] for a in xs), max(a[1] or "" for a in xs), "OperatingLeaseLiability current+noncurrent")
        # v1.1.1 provable bounds when the liability is missing (same filing, same date): every reported part is a
        # lower bound (both parts = the total, by classification), the undiscounted maturity total an upper bound
        # (present value <= undiscounted payments, ASC 842-20-50-6)
        for ck, pf in (("cand", ""), ("cand_open", "open_")):
            if v.get(pf + "op_lease_liab") is not None:
                continue
            if COVERAGE_V112 and all(y[ck].get(t) is not None for t in LEASE_FACE):
                # v1.1.2 identity: total lease liabilities on the face (current + noncurrent) minus finance leases
                tot = sum(abs(_val(y[ck][t], track)[0]) for t in LEASE_FACE)
                fin = [y[ck].get(t) for t in LEASE_US]
                if not all(h is not None for h in fin) and y[ck].get(FIN_LEASE_TOTAL) is not None:
                    fin = [y[ck].get(FIN_LEASE_TOTAL)]
                if all(h is not None for h in fin):
                    put(pf + "op_lease_liab", tot - sum(abs(_val(h, track)[0]) for h in fin), None,
                        "identity: face lease liabilities - finance lease liabilities")
                    flags.add("op_lease_from_face_identity")
                    continue
                v[pf + "op_lease_liab_ub"] = tot - sum(abs(_val(h, track)[0]) for h in fin if h is not None)
            parts = [y[ck].get(p) for p in OP_LEASE_PARTS]
            got = [_val(h, track)[0] for h in parts if h is not None]
            if got:
                v[pf + "op_lease_liab_lb"] = sum(abs(x) for x in got)
                if len(got) == len(OP_LEASE_PARTS):
                    v[pf + "op_lease_liab_ub"] = v[pf + "op_lease_liab_lb"]
            ub = y[ck].get((US, "LesseeOperatingLeaseLiabilityPaymentsDue"))
            if ub is not None and pf + "op_lease_liab_ub" not in v:
                v[pf + "op_lease_liab_ub"] = abs(_val(ub, track)[0])
        if v.get("inventory_increase") is not None:
            v["inventory_change_cash"] = -v["inventory_increase"]      # cash sign: negative = outflow
            vf["inventory_change_cash"] = vf.get("inventory_increase")
        np_ = None
        if COVERAGE_V112 and (presented or {}).get(y["accn"]):
            # v1.1.2: optional cash-flow fields with no line on the face of the year's own annual filing (full face
            # presentation, SEC Financial Statement Data Sets): the statement shows no such flow (plan A5.6 G3 integrity).
            # SBC also reported as an expense in the notes in any year: the notes series follows the evidence rule instead
            pres_y = (presented or {})[y["accn"]]
            if "__CF_PRESENTATION_KNOWN__" in pres_y:
                # only with the cash-flow statement's own presentation in the extract, and no unrecognised line whose
                # label could carry the field (e.g. 'Non-cash stock and deferred compensation expense')
                np_ = {f for f in NP_FIELDS if not (pres_y & _np_tags(f)) and f"__SUSPECT_{f}__" not in pres_y}
            else:
                np_ = set()
            if sbc_notes_known:
                np_.discard("sbc")
        recs.append({
            "not_presented": np_ or set(),
            "frozen_fields": {f for f, t in fz.items() if isinstance(t, tuple)},
            "source": "SEC", "fy_end": pd.Timestamp(y["fy_end"]), "fy_start": pd.Timestamp(y["fy_start"]),
            "days": _days(y["fy_start"], y["fy_end"]), "currency": book["unit"], "template": "general",
            "taxonomy": "ifrs-full" if any(str(p).startswith("ifrs-full:") for p in prov.values()) else "us-gaap",
            "filed": pd.Timestamp(y["filed"]) if y["filed"] and y["filed"] != "9999" else pd.NaT, "filed_value": None,
            "accn": y["accn"], "selection_cutoff": y["filed"] if track == "pit" else stamp,
            "v": v, "vf": vf, "prov": prov, "flags": flags,
        })
    _debt_components(recs)
    _sum_parts_evidence(recs, presented if COVERAGE_V112 else None)
    if book.get("crypto_purchase_accessions"):
        from . import sources_fsds as F
        from .sec_reconciliation import productive_capex
        for r in recs:
            if r["accn"] in book["crypto_purchase_accessions"]:
                productive_capex(F.con(), r)
    ttm = _ttm(book, years, recs, fz, track, asof)
    if ttm is not None:
        _debt_components([ttm], ref=recs[-1])
    return recs, ttm, fz


SUM_PART_FIELDS = ("capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received")
SUM_PART_END_GAP = ("capex", "sbc")     # recurrent components: present last year, absent in the latest = gap


def _sum_parts_evidence(recs: List[dict], presented: Optional[Dict[str, set]] = None) -> None:
    """v1.1.1 G3 rule for optional fields summed from components (no aggregate tag): a component absent in a year
    while present (non-zero) in both adjacent years, or absent in the latest year after being present (capex, SBC),
    makes the field a gap. v1.1 summed whatever components were present, so dropping one shrank the total (e.g. VST
    capex = PP&E + intangibles). First/last-appearance removals remain the documented limit."""
    n = len(recs)
    for f in SUM_PART_FIELDS:
        key = "_sumparts_" + f
        tags = sorted({t for r in recs for t in (r["v"].get(key) or {})})
        pres = {t: [((recs[i]["v"].get(key) or {}).get(t) not in (None, 0.0)) for i in range(n)] for t in tags}
        for i, r in enumerate(recs):
            parts = r["v"].get(key)
            if parts is None or r["v"].get(f) is None:
                continue
            pres_i = (presented or {}).get(r.get("accn")) if presented else None
            cf_ok = bool(pres_i) and "__CF_PRESENTATION_KNOWN__" in pres_i and f"__SUSPECT_{f}__" not in pres_i
            for t in tags:
                if parts.get(t) is not None:
                    continue
                if cf_ok and t[1] not in pres_i:
                    continue                      # v1.1.2: component not presented on the year's own face statement
                sand = (i - 1 >= 0 and pres[t][i - 1]) and (i + 1 < n and pres[t][i + 1])
                end = f in SUM_PART_END_GAP and i == n - 1 and i > 0 and pres[t][i - 1]
                if sand or end:
                    r["v"][f] = None
                    r["flags"].add(f"gap_{f}_component_{t[1]}")
                    break
    for r in recs:
        r["sumparts"] = {f: r["v"].pop("_sumparts_" + f) for f in SUM_PART_FIELDS if ("_sumparts_" + f) in r["v"]}


def _debt_components(recs: List[dict], ref: Optional[dict] = None) -> None:
    """Debt totals from frozen tags or components. A tag absent in a year is a gap only when
    the same tag is present in both adjacent years (evidence rule, A5.6 G3); otherwise it had
    not started or had ended (zero). Applied to closing and opening balances."""
    n = len(recs)
    for side in ("_st_parts", "_lt_parts"):
        tags = set()
        for r in recs:
            for pf in ("", "open_"):
                tags |= set((r["v"].get(pf + side) or {}).keys())
        pres = {t: [((recs[i]["v"].get(side) or {}).get(t) not in (None, 0.0)) for i in range(n)] for t in tags}
        for i, r in enumerate(recs):
            for pf, j in (("", i), ("open_", i - 1)):
                parts = r["v"].get(pf + side)
                if parts is None:
                    continue
                total, gap = 0.0, False
                frozen_total = bool(r["v"].get(pf + side.replace("_parts", "_total_frozen")))
                for t in tags:
                    val = parts.get(t)
                    if val is None and frozen_total and t in parts:
                        gap = True                # a frozen total tag missing (presented structure): gap
                        r["flags"].add(f"gap_{pf}debt_{t[1]}")
                        continue
                    if val is None:
                        if ref is not None:      # TTM: a component missing in the quarter is a gap when the
                            sand = t in (ref["v"].get("_parts_seen") or set())   # latest FY reported it non-zero
                        else:
                            sand = j >= 0 and (j - 1 >= 0 and pres[t][j - 1]) and (j + 1 < n and pres[t][j + 1])
                        if sand:
                            gap = True
                            r["flags"].add(f"gap_{pf}debt_{t[1]}")
                        continue
                    total += val
                r["v"][pf + side + "_sum"] = None if gap else total
                if pf == "" and ref is None:
                    r["v"].setdefault("_parts_seen", set()).update(t for t in tags if parts.get(t) not in (None, 0.0))
    for r in recs:
        v = r["v"]
        for pf in ("", "open_"):
            if pf + "_st_parts" not in v:
                continue
            st, lt = v.pop(pf + "_st_parts_sum", None), v.pop(pf + "_lt_parts_sum", None)
            v.pop(pf + "_st_parts", None)
            v.pop(pf + "_lt_parts", None)
            v.pop(pf + "_st_total_frozen", None)
            v.pop(pf + "_lt_total_frozen", None)
            v[pf + "st_debt"] = st
            v[pf + "debt_total"] = (st + lt) if (st is not None and lt is not None) else None


def _value_open(fz, f, y, track):
    tag = fz.get(f)
    if tag is None:
        return None, None, None
    h = y["cand_open"].get(tag)
    if h is None:
        for alt in fz.get("_alts", {}).get(f, []):
            if y["cand_open"].get(alt) is not None and \
                    (alt in _group_a(tag) or _near_ok(fz.get("_years_ref") or [], tag, alt, y.get("prev_end") or "")):
                x = _val(y["cand_open"][alt], track)
                return x[0], x[1], f"{alt[0]}:{alt[1]} (spliced)"
        return None, None, None
    x = _val(h, track)
    return x[0], x[1], f"{tag[0]}:{tag[1]}"


def _parts(cand, groups, track):
    """Sum over groups of the first present alternative set; returns (value_by_tag, filed list)."""
    vals, fds = {}, []
    for grp in groups:
        for alt in grp:
            hs = {t: cand.get(t) for t in alt}
            if any(h is not None for h in hs.values()):
                for t, h in hs.items():
                    if h is None:
                        continue          # absent member: missing only if the evidence rule says so
                    x = _val(h, track)
                    vals[t] = x[0]
                    fds.append(x[1] or "")
                break
    return vals, fds


def _debt_lease(v, vf, prov, y, ck, pf, fz, track, book):
    cand = y[ck]

    def g(tag):
        h = cand.get(tag)
        return None if h is None else _val(h, track)

    tot_tag = fz.get("debt_total_incl")
    if tot_tag is not None:
        x = g(tot_tag)
        if x is not None or not fz.get("_debt_struct_proven"):
            v[pf + "debt_total"] = x[0] if x else None
            vf[pf + "debt_total"] = x[1] if x else None
            # short-term debt is its own canonical field: from the ST total tag or ST components (refinancing ratio)
            st_tag0 = fz.get("debt_st") or fz.get("_alt_debt_st")
            stv = g(st_tag0) if st_tag0 else None
            if stv is not None:
                v[pf + "st_debt"] = stv[0]
            else:
                vals, _ = _parts(cand, DEBT_ST_GROUPS, track)
                v[pf + "st_debt"] = sum(vals.values()) if vals else (0.0 if x is not None and st_tag0 is None else None)
            prov[pf + "debt_total"] = f"{tot_tag[1]} (frozen)"
            v[pf + "lease_liab"], prov[pf + "lease_liab"] = 0.0, "included in debt"
            return
        prov[pf + "debt_structure"] = "frozen total tag missing: components structure (proven equal in a common year)"
    st_tag, lt_tag = fz.get("debt_st"), fz.get("debt_lt")
    if tot_tag is not None and st_tag is None and lt_tag is None:
        st_tag, lt_tag = fz.get("_alt_debt_st"), fz.get("_alt_debt_lt")
    fds = []
    # short-term: frozen total tag, else component groups
    st_comp = False
    if st_tag is not None:
        x = g(st_tag)
        if x is None:
            for alt in fz.get("_alts_debt_st", []):
                if g(alt) is not None and (alt in _group_a(st_tag) or _near_ok(fz.get("_years_ref") or [], st_tag, alt,
                                                                           y.get("fy_end") if ck == "cand" else (y.get("prev_end") or ""))):
                    x = g(alt)
                    break
        first_st = book["tag_first_end"].get(st_tag)
        y_end = y.get("fy_end", "9999") if ck == "cand" else (y.get("prev_end") or "")
        if x is None and fz.get("_st_comp_proven") and any(cand.get(t) is not None for grp in DEBT_ST_GROUPS for a in grp for t in a):
            st_comp = True            # frozen ST total missing: components proven equal to it in a common year
        elif x is None and first_st is not None and y_end < first_st:
            st_comp = True            # before the frozen total's first appearance: component structure
        else:
            v[pf + "_st_parts"] = {st_tag: (x[0] if x else None)}
            v[pf + "_st_total_frozen"] = True
            fds += [x[1] or ""] if x else []
    if st_tag is None or st_comp:
        vals, f2 = _parts(cand, DEBT_ST_GROUPS, track)
        v[pf + "_st_parts"] = vals
        fds += f2
    if lt_tag is not None:
        x = g(lt_tag)
        if x is None:
            for alt in fz.get("_alts_debt_lt", []):
                if g(alt) is not None and (alt in _group_a(lt_tag) or _near_ok(fz.get("_years_ref") or [], lt_tag, alt,
                                                                           y.get("fy_end") if ck == "cand" else (y.get("prev_end") or ""))):
                    x = g(alt)
                    break
        first_lt = book["tag_first_end"].get(lt_tag)
        y_end = y.get("fy_end", "9999") if ck == "cand" else (y.get("prev_end") or "")
        if x is None and first_lt is not None and y_end < first_lt:
            vals = {t: (g(t)[0] if g(t) else None) for t in DEBT_LT_PARTS if g(t) is not None}
            h = g((US, "LongTermDebt"))
            if h is not None:
                c = g((US, "LongTermDebtCurrent"))
                vals = {(US, "LongTermDebt-net-of-current"): h[0] - (c[0] if c else 0.0)}
            v[pf + "_lt_parts"] = vals
        else:
            v[pf + "_lt_parts"] = {lt_tag: (x[0] if x else None)}
            v[pf + "_lt_total_frozen"] = True
        fds += [x[1] or ""] if x else []
    else:
        h = g((US, "LongTermDebt"))
        sp = fz.get("_lt_splice")
        first_ltd = book["tag_first_end"].get((US, "LongTermDebt"))
        if h is not None:
            c = g((US, "LongTermDebtCurrent"))
            v[pf + "_lt_parts"] = {(US, "LongTermDebt-net-of-current"): h[0] - (c[0] if c else 0.0)}
            fds.append(h[1] or "")
        elif sp is not None and first_ltd is not None and g(sp) is not None and \
                (y.get("fy_end", "9999") if ck == "cand" else (y.get("prev_end") or "")) < first_ltd:
            x = g(sp)            # structure switch: total tag proven equal to LongTermDebt - current
            v[pf + "_lt_parts"] = {(US, "LongTermDebt-net-of-current"): x[0]}
            fds.append(x[1] or "")
            prov[pf + "debt_lt_splice"] = f"{sp[1]} spliced (proven equal to LongTermDebt - LongTermDebtCurrent)"
        else:
            vals = {t: (g(t)[0] if g(t) else None) for t in DEBT_LT_PARTS if g(t) is not None}
            v[pf + "_lt_parts"] = vals
            fds += [g(t)[1] or "" for t in vals]
    vf[pf + "debt_total"] = max(fds) if fds else None
    prov[pf + "debt_total"] = (f"ST {st_tag[1] if st_tag else 'components'} | LT {lt_tag[1] if lt_tag else 'components'}"
                               " (frozen structure)")
    incl = bool(lt_tag and "CapitalLease" in lt_tag[1])
    if incl:
        v[pf + "lease_liab"], prov[pf + "lease_liab"] = 0.0, "included in debt"
    else:
        _lease(v, vf, prov, cand, pf, track, book)


def _lease(v, vf, prov, cand, pf, track, book):
    h = cand.get(LEASE_IF_TOTAL[0])
    if h is not None:
        x = _val(h, track)
        v[pf + "lease_liab"], vf[pf + "lease_liab"], prov[pf + "lease_liab"] = x[0], x[1], LEASE_IF_TOTAL[0][1]
        return
    parts = LEASE_IF if IF in book["taxonomies"] else LEASE_US
    found = [(p, cand.get(p)) for p in parts]
    found = [(p, _val(h, track)) for p, h in found if h is not None]
    if COVERAGE_V112 and IF not in book["taxonomies"] and len(found) < len(parts):
        tot = cand.get(FIN_LEASE_TOTAL)
        if tot is not None:
            # v1.1.2: the finance-lease total tag is the same concept as the sum of its two parts
            x = _val(tot, track)
            v[pf + "lease_liab"], vf[pf + "lease_liab"], prov[pf + "lease_liab"] = abs(x[0]), x[1], FIN_LEASE_TOTAL[1]
            return
        if not found and all(cand.get(t) is not None for t in LEASE_FACE):
            # v1.1.2 identity (same filing, same date): lease liabilities on the face (current + noncurrent)
            # minus the operating lease liability reported for that date = finance lease liabilities
            op = cand.get(OP_LEASE_TOTAL)
            ops = [op] if op is not None else [cand.get(t) for t in OP_LEASE_PARTS]
            if all(h is not None for h in ops):
                face = sum(abs(_val(cand[t], track)[0]) for t in LEASE_FACE)
                opv = sum(abs(_val(h, track)[0]) for h in ops)
                diff = face - opv
                if diff >= -0.005 * face:
                    v[pf + "lease_liab"] = max(0.0, diff)
                    vf[pf + "lease_liab"] = max(_val(h, track)[1] or "" for h in ops + [cand[t] for t in LEASE_FACE])
                    prov[pf + "lease_liab"] = "identity: face lease liabilities - operating lease liability"
                    return
    if found:
        v[pf + "lease_liab"] = sum(x[0] for _, x in found)
        vf[pf + "lease_liab"] = max(x[1] or "" for _, x in found)
        prov[pf + "lease_liab"] = "+".join(p[1] for p, _ in found)
    else:
        v[pf + "lease_liab"] = None


TTM_FLOW = ("revenue", "cogs", "gross_profit", "ebit", "fin_expense", "interest_paid", "pretax", "tax", "ni", "ni_parent", "equity_fv_gains",
            "equity_income", "cfo", "da", "capex", "sbc", "dividends_received", "op_lease_cost", "interest_incurred",
            "inventory_increase")


def _ttm(book, years, recs, fz, track, asof) -> Optional[dict]:
    """Latest 10-Q after the latest fiscal year (filed by asof, at most 6 months old)."""
    if not recs:
        return None
    L = years[-1]
    stamp = asof.strftime("%Y-%m-%d") if asof is not None else "9999-12-31"
    qs = [q for q in book["quarters"] if q["after_fy"] == L["fy_end"] and (q["filed"] or "9999") <= stamp]
    if not qs:
        return None
    q = max(qs, key=lambda q: q["q_end"])
    ref = asof if asof is not None else pd.Timestamp.now()
    if (ref - pd.Timestamp(q["q_end"])).days > 183:
        return None
    last = recs[-1]
    v, prov, flags = {}, {}, {"ttm"}
    for f in TTM_FLOW:
        if f in ("da", "capex", "sbc", "dividends_received"):
            tag = fz.get("da_total") if f == "da" else fz.get(f"agg_{f}")
            if tag is None and f == "da":
                got = None
                for parts in DA_PARTS:
                    a = [q["ytd"].get(p) for p in parts]
                    b = [q["ytd_prev"].get(p) for p in parts]
                    if any(x is not None for x in a) and last["v"].get("da") is not None:
                        ya = sum(abs(_val(x, track)[0]) for x in a if x is not None)
                        yb = sum(abs(_val(x, track)[0]) for x in b if x is not None)
                        got = ya + last["v"]["da"] - yb
                        break
                v[f] = got
                continue
            if tag is None and f != "da":
                parts = SUM_TAGS[f]
                a = [q["ytd"].get(p) for p in parts]
                b = [q["ytd_prev"].get(p) for p in parts]
                seen = {t for t, x in ((last.get("sumparts") or {}).get(f) or {}).items() if x not in (None, 0.0)}
                if any(x is not None for x in a) and any(q["ytd"].get(t) is None or q["ytd_prev"].get(t) is None for t in seen):
                    v[f] = None                     # v1.1.1: a component of the latest FY missing in the quarter: gap
                    flags.add(f"ttm_gap_{f}_component")
                elif any(x is not None for x in a):
                    ytd = sum(abs(_val(x, track)[0]) for x in a if x is not None)
                    ytdp = sum(abs(_val(x, track)[0]) for x in b if x is not None)
                    fy = last["v"].get(f)
                    v[f] = (ytd + fy - ytdp) if fy is not None else None
                else:
                    v[f] = None if last["v"].get(f) not in (0.0,) else 0.0
                continue
        else:
            tag = fz.get(f)
        if tag is None:
            v[f] = None
            continue
        a, b, fy = q["ytd"].get(tag), q["ytd_prev"].get(tag), last["v"].get(f)
        key = {"da": "da_total", "capex": "agg_capex", "sbc": "agg_sbc", "dividends_received": "agg_dividends_received"}.get(f, f)
        if (a is None or b is None) and key in single_fields():
            for alt in [c for c in single_fields()[key] if c != tag]:
                if q["ytd"].get(alt) is not None and q["ytd_prev"].get(alt) is not None and \
                        not _goods_only_blocked(alt, q["ytd"]) and not _goods_only_blocked(alt, q["ytd_prev"]) and \
                        (alt in _group_a(tag) or _near_ok(years, tag, alt, years[-1]["fy_end"])):
                    a, b, tag = q["ytd"][alt], q["ytd_prev"][alt], alt
                    break
        if a is None or b is None or fy is None:
            v[f] = None
            continue
        ya, yb = _val(a, track)[0], _val(b, track)[0]
        if f in ABS:
            ya, yb = abs(ya), abs(yb)
        v[f] = ya + fy - yb
        prov[f] = f"TTM {tag[1]}: YTD {q['q_end']} + FY {L['fy_end']} - YTD prior"
    if v.get("fin_expense") is not None:
        v["fin_expense"] = abs(v["fin_expense"])
    if v.get("ebit") is None and v.get("pretax") is not None and last["v"].get("ebit") is not None and last["v"].get("pretax") is not None:
        # class-B identity in the quarter: TTM EBIT = TTM pretax + (FY EBIT - FY pretax), i.e. the latest fiscal
        # year's non-operating bridge carried over (flagged)
        v["ebit"] = v["pretax"] + (last["v"]["ebit"] - last["v"]["pretax"])
        prov["ebit"] = "TTM pretax + FY (EBIT - pretax) bridge (frozen EBIT tag absent from 10-Q)"
        flags.add("ttm_ebit_bridge")
    if v.get("inventory_increase") is not None:
        v["inventory_change_cash"] = -v["inventory_increase"]
    # balances at the quarter end and twelve months earlier
    pseudo = {"cand": q["bal"], "cand_open": q["bal_prev"], "prev_end": "x", "fy_end": q["q_end"]}
    vf: dict = {}
    for f in BAL_FIELDS + ("st_investments", "op_lease_liab"):
        tag = fz.get(f)
        for key, pf in (("bal", ""), ("bal_prev", "open_")):
            h = q[key].get(tag) if tag else None
            if h is None and tag is not None:
                for alt in [c for c in single_fields().get(f, []) if c != tag]:
                    if q[key].get(alt) is not None and (alt in _group_a(tag) or _near_ok(years, tag, alt, years[-1]["fy_end"])):
                        h = q[key][alt]
                        break
            v[pf + f] = _val(h, track)[0] if h is not None else None
    for ck, pf in (("cand", ""), ("cand_open", "open_")):
        _debt_lease(v, vf, prov, pseudo, ck, pf, fz, track, book)
    for pf, key in (("", "bal"), ("open_", "bal_prev")):
        tot, found = 0.0, []
        for c in _prov_tags():
            h = q[key].get(c)
            if h is not None:
                tot += _val(h, track)[0]
                found.append(c)
        v[pf + "lt_provisions"] = tot if found else None
    if fz.get("gross_profit") is None and v.get("revenue") is not None and v.get("cogs") is not None:
        v["gross_profit"] = v["revenue"] - v["cogs"]
    return {"source": "SEC", "kind": "ttm", "fy_end": pd.Timestamp(q["q_end"]), "after_fy": pd.Timestamp(L["fy_end"]),
            "fy_start": pd.Timestamp(q["q_end"]) - pd.DateOffset(years=1), "days": 365, "currency": book["unit"],
            "template": "general", "filed": pd.Timestamp(q["filed"]), "accn": q["accn"], "v": v, "vf": vf,
            "prov": prov, "flags": flags}
