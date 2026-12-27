"""v1.2 methodology layer (approved proposals P1-P8) on top of the frozen v1.1.2 data collection.

Every rule here runs only when the active spec has features.v12 (methodology_v1_2.json), so v1.1.2 and earlier stay
reproducible. Each rule is generic (structural criteria), registered in methodology_v1_2.json before any v1.2 score,
and every value it adds keeps its source document, period and nature (flags + provenance).
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

import pandas as pd

from . import sources_sec as SEC

COGS_TAGS = {"CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices", "CostOfSales",
             "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
             "CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization", "GrossProfit"}
OPINC_LABEL = re.compile(r"^(total )?(operating (income|profit|loss)|income \(loss\) from operations|(income|loss) from operations)", re.I)
COGS_LABEL = re.compile(r"\bcosts? of (revenues?|sales|goods|services|products)\b|\bgross (profit|margin)\b", re.I)
# P4: credit-loss expense line on the face of an IFRS bank income statement (closed label list)
ECL_LABEL = re.compile(r"^(expected credit loss(es)?|credit loss(es)? (allowance )?expenses?|"
                       r"(provisions?|allowance) for (expected )?credit losses)$", re.I)
# P7: investment / digital-asset fair-value lines on the face of the income statement (closed label list)
GAIN_LABEL = re.compile(r"^(investment (and derivative (contract )?)?gains? \(?losses?\)?|"
                        r"(net )?(unrealized |realized )?(gains?|losses?|\(?gains?\)? losses?|gains? \(?losses?\)?) on digital assets|"
                        r"unrealized (gain|loss) on digital assets|digital asset impairment losses?(,? net)?|"
                        r"impairment losses? on digital assets)$", re.I)


def _copy(r: dict) -> dict:
    return {**r, "v": dict(r["v"]), "prov": dict(r.get("prov", {})), "flags": set(r.get("flags", set()))}


def _spec_block(spec: dict, key: str) -> dict:
    return (spec.get("v1_2") or {}).get(key, {})


# ------------------------------------------------------------------ FSDS helpers
def _con():
    from . import sources_fsds as F
    return F.con()


def _annual_accns(cik: int) -> List[Tuple[str, str, str]]:
    c = _con()
    if c is None:
        return []
    return list(c.execute("SELECT accn, period, filed FROM sub WHERE cik = ? AND form IN ('10-K','20-F','40-F','10-K/A','20-F/A') "
                          "ORDER BY period, filed", (int(cik),)))


def _face_lines(accn: str, stmt: str = "IS") -> List[Tuple[str, str, str]]:
    c = _con()
    return list(c.execute("SELECT tag, version, plabel FROM pre WHERE accn = ? AND stmt = ? ORDER BY line", (accn, stmt)))


def _num(accn: str, tag: str, ddate: str, qtrs: Tuple[int, ...]) -> Optional[float]:
    c = _con()
    q = ",".join(str(x) for x in qtrs)
    row = c.execute(f"SELECT value FROM num WHERE accn = ? AND tag = ? AND ddate = ? AND qtrs IN ({q}) AND segments = '' "
                    "AND coreg = '' ORDER BY qtrs DESC LIMIT 1", (accn, tag, ddate)).fetchone()
    return float(row[0]) if row and row[0] is not None else None


def _labelled_annual(cik: int, rx, stmt: str = "IS") -> Dict[str, List[Tuple[str, float, str]]]:
    """fy_end (YYYY-MM-DD) -> [(tag, value, accn)] for face lines whose label matches rx; the fiscal year's own
    annual filing first, else the latest filing carrying it as a comparative."""
    out: Dict[str, Dict[str, Tuple[float, str]]] = {}
    for accn, period, filed in _annual_accns(cik):
        lines = [(t, lab) for t, _v, lab in _face_lines(accn, stmt) if rx.match((lab or "").strip())]
        if not lines:
            continue
        c = _con()
        for t, lab in lines:
            for ddate, val in c.execute("SELECT ddate, value FROM num WHERE accn = ? AND tag = ? AND qtrs = 4 AND segments = '' "
                                        "AND coreg = ''", (accn, t)):
                d = f"{ddate[:4]}-{ddate[4:6]}-{ddate[6:]}"
                slot = out.setdefault(d, {})
                own = ddate == period
                if t not in slot or own:
                    slot[t] = (float(val), accn)
    return {d: [(t, v, a) for t, (v, a) in s.items()] for d, s in out.items()}


def _near(d: str, keys: List[str], tol: int = 10) -> Optional[str]:
    ts = pd.Timestamp(d)
    best = None
    for k in keys:
        dd = abs((pd.Timestamp(k) - ts).days)
        if dd <= tol and (best is None or dd < best[0]):
            best = (dd, k)
    return best[1] if best else None


# ------------------------------------------------------------------ P1 interest proxy
INT_EXP_TAG = re.compile(r"^(InterestExpense\w*|InterestAndDebtExpense|InterestCostsIncurred|FinanceCosts)$")
INT_PAID_TAG = re.compile(r"^(InterestPaid|InterestPaidNet|InterestPaidClassifiedAsOperatingActivities|InterestPaidClassifiedAsFinancingActivities)$")


def _fy_tags(cik: int, accn: str, fy_end: pd.Timestamp) -> set:
    """Standard-taxonomy tags with a non-dimensional fiscal-year duration fact in the filing's own XBRL instance."""
    from . import sources_xbrl as X
    out = set()
    for f in X.facts(int(cik), accn):
        if f["dims"] or f["prefix"] not in ("us-gaap", "ifrs-full") or not f["start"] or not f["end"]:
            continue
        if abs((pd.Timestamp(f["end"]) - fy_end).days) <= 7 and 350 <= (pd.Timestamp(f["end"]) - pd.Timestamp(f["start"])).days <= 380:
            out.add(f["tag"])
    return out


def _p1(cd, recs: List[dict], rules: List[str]) -> None:
    """Only where the interest expense is structurally undisclosed: the year's own annual XBRL instance carries no
    interest-expense fact at all (a value removed or unmapped elsewhere stays a gap). Proxy (a) cash interest paid
    of the same year; (b) only when the instance carries no interest-paid fact either, the contractual interest
    payable within 12 months stated in the same 10-K."""
    from . import sources_xbrl as X
    if cd.source != "SEC":
        return
    reps = ("fin_expense", "interest_incurred")
    sm = SEC.submissions(cd.comp.cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    col = lambda k: rec.get(k, [""] * n)
    annual = [(a, rd, doc) for a, f, rd, doc in zip(col("accessionNumber"), col("form"), col("reportDate"), col("primaryDocument"))
              if f in ("10-K", "20-F") and rd]
    for r in recs[-5:]:
        v = r["v"]
        if any(v.get(k) is not None for k in reps) or v.get("fin_expense_upper") is not None:
            continue
        hit = next(((a, rd, doc) for a, rd, doc in annual if abs((pd.Timestamp(rd) - r["fy_end"]).days) <= 7), None)
        if hit is None:
            continue
        accn, rd, doc = hit
        try:
            tags = _fy_tags(int(cd.comp.cik), accn, r["fy_end"])
        except Exception:
            continue
        if not tags or any(INT_EXP_TAG.match(t) for t in tags):
            continue                                   # interest expense disclosed in the filing: no proxy (gap)
        if any(INT_PAID_TAG.match(t) for t in tags):
            if v.get("interest_paid") is not None:
                v["interest_proxy_value"] = abs(v["interest_paid"])
                v["interest_proxy_kind"] = "paid"
                r["prov"]["interest_proxy"] = (f"cash interest paid in the fiscal year ({accn}, supplemental cash flow); "
                                               "historical cash basis, excludes accrued and capitalized timing")
                r["flags"].add("interest_proxy_paid")
            continue
        try:
            ci = X.contractual_interest_12m(int(cd.comp.cik), accn, doc, rd)
        except Exception:
            ci = None
        if ci:
            v["interest_proxy_value"] = ci["value"]
            v["interest_proxy_kind"] = "contractual"
            r["prov"]["interest_proxy"] = (ci["source"] + f"; contractual interest payable in the 12 months after {rd} "
                                           "(forward-looking, notes only; not the historical expense)")
            r["flags"].add("interest_proxy_contractual")
    if any("interest_proxy_value" in r["v"] for r in recs):
        rules.append("P1")


# ------------------------------------------------------------------ P3 TTM carry-forward
def _p3(ttm_info: dict, recs: List[dict], spec: dict, rules: List[str]) -> dict:
    blk = _spec_block(spec, "P3_ttm_carry_forward")
    t = ttm_info.get("rec") if ttm_info else None
    if not t or not recs:
        return ttm_info
    t = _copy(t)
    last = recs[-1]
    q_end = t["fy_end"]
    maxm = blk.get("max_staleness_months", 12)
    used = []
    for f in blk.get("fields", ["lease_liab", "op_lease_liab", "lt_provisions"]):
        for key, src_key, src_date, target_date in ((f, f, last["fy_end"], q_end),
                                                   ("open_" + f, "open_" + f, last.get("fy_start") or last["fy_end"] - pd.DateOffset(years=1),
                                                    q_end - pd.DateOffset(years=1))):
            if t["v"].get(key) is not None:
                continue
            val = last["v"].get(src_key)
            if val is None:
                continue
            months = (pd.Timestamp(target_date) - pd.Timestamp(src_date)).days / 30.44
            if months < -0.5 or months > maxm:
                continue
            t["v"][key] = val
            t["prov"][key] = f"carried forward from the annual balance of {pd.Timestamp(src_date).date()} (not disclosed in the quarter)"
            t["flags"].discard(f"ttm_gap_{key}")
            t["flags"].add(f"ttm_carry_forward_{key}")
            last["flags"].add(f"ttm_carry_forward_{key}")     # visible in the rating's flags and confidence
            used.append(key)
    if used:
        rules.append("P3")
        return {**ttm_info, "rec": t}
    return ttm_info


# ------------------------------------------------------------------ P4 / P5 assignment and data
def _p5_assign(cd, recs: List[dict], comp, reg, rules: List[str]):
    if cd.source != "SEC" or int(cd.sic or 0) != 6211 or comp.model not in ("general",) or len(recs) < 3:
        return comp, reg
    acc = _annual_accns(int(cd.comp.cik))
    if not acc:
        return comp, reg
    lines = _face_lines(acc[-1][0], "IS")
    if not lines or any(t == "OperatingIncomeLoss" or OPINC_LABEL.search(lab or "") for t, _v, lab in lines):
        return comp, reg                                  # operating income presented: general model
    if recs[-1]["v"].get("ebit") is not None:
        return comp, reg                                  # operating income derivable for the latest year: general model
    from . import sources_xbrl as X
    comp.model, comp.variant = "bank", "broker"
    nc = None
    sm = SEC.submissions(cd.comp.cik) or {}
    rec = sm.get("filings", {}).get("recent", {})
    n = len(rec.get("form", []))
    col = lambda k: rec.get(k, [""] * n)
    rows = sorted([(rd, a) for a, f, rd in zip(col("accessionNumber"), col("form"), col("reportDate")) if f in ("10-K", "10-Q") and rd],
                  reverse=True)
    now = pd.Timestamp.now()
    for rd, a in rows:
        if (now - pd.Timestamp(rd)).days > 15 * 31:
            break
        try:
            nc = X.broker_net_capital(int(cd.comp.cik), a, rd)
        except Exception:
            nc = None
        if nc:
            break
    reg = dict(reg or {})
    reg["net_capital"] = nc or {}
    rules.append("P5")
    return comp, reg


def _p4_assign(cd, recs: List[dict], comp, reg, rules: List[str]):
    if comp.model != "bank" or comp.variant or not reg or "codes" not in reg:
        return comp, recs
    if (reg.get("codes") or {}).get("match") in ("leader", "member"):
        return comp, recs
    comp.variant = "holding_nocap"
    rules.append("P4")
    if cd.source == "SEC":
        recs = _ifrs_bank_face(cd, recs)
    else:
        recs = _cvm_commercial_holding(recs)
    return comp, recs


def _cvm_commercial_holding(recs: List[dict]) -> List[dict]:
    """P4, CVM holding filing the commercial template: identities of the fixed accounts of the same statement give
    the bank-style cost/income inputs. Net revenue = gross result (3.03) + financial result (3.07 - 3.05);
    operating expenses = 3.03 - 3.05. No credit-provision line exists in this template (left as a gap)."""
    for r in recs:
        v = r["v"]
        if r.get("template") == "bank" or v.get("bank_income") is not None:
            continue
        gp, ebit, pre = v.get("gross_profit"), v.get("ebit"), v.get("pretax")
        if gp is None or ebit is None or pre is None:
            continue
        v["bank_income"] = gp + (pre - ebit)
        v["bank_interest_expense"] = 0.0
        v["admin_expense"] = gp - ebit
        v["revenue_taxes"] = 0.0
        r["prov"]["bank_income"] = "identity: DRE 3.03 + (3.07 - 3.05) (commercial template holding)"
        r["prov"]["admin_expense"] = "identity: DRE 3.03 - 3.05"
        r["flags"].add("v12_p4_commercial_template_identity")
    return recs


def _ifrs_bank_face(cd, recs: List[dict]) -> List[dict]:
    """P4 consolidated indicators of a holding filing IFRS statements with the SEC: credit-loss expense from the
    face line (closed label list); net revenue = total revenue - interest expense (both face lines of the same
    statement); non-interest expense = total operating expenses (face)."""
    ecl = _labelled_annual(int(cd.comp.cik), ECL_LABEL)
    keys = list(ecl)
    for r in recs:
        v = r["v"]
        d = _near(r["fy_end"].strftime("%Y-%m-%d"), keys)
        if v.get("provisions") is None and d:
            v["provisions"] = abs(sum(x[1] for x in ecl[d]))
            r["prov"]["provisions"] = "face line '" + "+".join(x[0] for x in ecl[d]) + f"' ({ecl[d][0][2]})"
            r["flags"].add("v12_p4_face_provisions")
    return recs


# ------------------------------------------------------------------ P7 operating earnings
def _p7(cd, recs: List[dict], ttm_info: dict, spec: dict, rules: List[str]) -> Tuple[List[dict], dict]:
    blk = _spec_block(spec, "P7_operating_earnings")
    tax = blk.get("statutory_tax", 0.21)
    g = _labelled_annual(int(cd.comp.cik), GAIN_LABEL)
    keys = list(g)

    def effect(items) -> float:
        # positive = gain (raises pre-tax income); 'Loss'/'Impairment' tags without 'Gain' are expenses
        tot = 0.0
        for tag, val, _a in items:
            gain_tag = "Gain" in tag and not re.search(r"Loss(es)?Operating$|ImpairmentOf", tag)
            tot += val if gain_tag else -val
        return tot

    for r in recs:
        v = r["v"]
        d = _near(r["fy_end"].strftime("%Y-%m-%d"), keys)
        e = effect(g[d]) if d else 0.0
        if d is None:
            r["flags"].add("v12_p7_no_fair_value_line")
        for k in ("pretax",):
            if v.get(k) is not None:
                v[k] = v[k] - e
        derived = str(r["prov"].get("ebit", "")).startswith("derived pretax")
        if v.get("ebit") is not None and d and (derived or any(re.search(r"Operating|Impairment", x[0]) for x in g[d])):
            v["ebit"] = v["ebit"] - e                      # EBIT derived from pre-tax income, or fair-value lines in opex
        elif v.get("ebit") is None and v.get("pretax") is not None:
            ie = abs(v.get("fin_expense") or 0.0)
            v["ebit"] = v["pretax"] + ie                   # pre-tax operating earnings + interest expense (BRK)
            r["prov"]["ebit"] = "pre-tax earnings excluding investment gains/losses + interest expense (v1.2 P7)"
        for k in ("ni", "ni_parent"):
            if v.get(k) is not None:
                v[k] = v[k] - e * (1 - tax)
        if v.get("tax") is not None:
            v["tax"] = v["tax"] - e * tax
        if d:
            r["prov"]["v12_p7"] = (f"fair-value effect {e:,.0f} removed (" + ", ".join(f"{x[0]} {x[1]:,.0f} [{x[2]}]" for x in g[d]) +
                                   f"); tax at {tax:.0%}")
            r["flags"].add("v12_p7_operating_earnings")
    # balance-sheet face of a segmented conglomerate: total debt, cash and short-term investments (proven partitions)
    fb = _face_bs(int(cd.comp.cik))
    for r in recs:
        prev_end = r.get("fy_start") or (r["fy_end"] - pd.DateOffset(years=1))
        for field, vals in fb.items():
            for key, date in ((field, r["fy_end"]), ("open_" + field, r["fy_end"] - pd.DateOffset(years=1))):
                dk = _near(pd.Timestamp(date).strftime("%Y-%m-%d"), list(vals))
                if dk is None:
                    continue
                cur = r["v"].get(key)
                if field == "debt_total" and cur not in (None, 0.0):
                    continue
                if field == "cash" and cur is not None:
                    continue
                if field == "st_investments" and cur not in (None, 0.0):
                    continue
                r["v"][key] = vals[dk][0]
                if field == "debt_total":
                    r["v"]["lease_liab" if key == "debt_total" else "open_lease_liab"] = 0.0   # finance leases in the total
                r["prov"][key] = f"face {vals[dk][1]} ({vals[dk][2]})"
                r["flags"].add(f"v12_p7_face_{field}")
    rules.append("P7")
    t = ttm_info.get("rec") if ttm_info else None
    if t is not None:
        # quarterly YTD fair-value lines are not mapped: the TTM is not used for these companies (annual only)
        ttm_info = {"required": False, "rec": None, "p7_annual_only": True}
    return recs, ttm_info


DEBT_TOTAL_TAGS = ("DebtAndCapitalLeaseObligations", "DebtLongtermAndShorttermCombinedAmount", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
FACE_BS_FIELDS = {
    "debt_total": lambda t, lab: t in DEBT_TOTAL_TAGS,
    "cash": lambda t, lab: t == "CashAndCashEquivalentsAtCarryingValue",
    "st_investments": lambda t, lab: bool(re.match(r"^short-term investments", (lab or "").strip(), re.I)),
}


def _face_bs(cik: int) -> Dict[str, Dict[str, Tuple[float, str, str]]]:
    """field -> date -> (value, source, accn) for P7 balance-sheet fields read from the face. A line reported only by
    segment is summed over one axis when that axis is a proven partition (its members of Assets add up to the
    undimensioned total assets of the same filing and date, within 0.5%)."""
    out: Dict[str, Dict[str, Tuple[float, str, str]]] = {f: {} for f in FACE_BS_FIELDS}
    c = _con()
    for accn, period, filed in _annual_accns(cik):
        lines = _face_lines(accn, "BS")
        for field, match in FACE_BS_FIELDS.items():
            tags = sorted({t for t, _v, lab in lines if match(t, lab)})
            for ddate in {d for (d,) in c.execute("SELECT DISTINCT ddate FROM num WHERE accn = ? AND tag = 'Assets' AND qtrs = 0", (accn,))}:
                ta = c.execute("SELECT uom, value FROM num WHERE accn = ? AND tag = 'Assets' AND ddate = ? AND qtrs = 0 AND segments = '' "
                               "AND coreg = ''", (accn, ddate)).fetchone()
                if not ta:
                    continue
                uom, ta_v = ta
                total, srcs = 0.0, []
                for t in tags:
                    rows = c.execute("SELECT segments, value FROM num WHERE accn = ? AND tag = ? AND ddate = ? AND qtrs = 0 AND uom = ? "
                                     "AND coreg = ''", (accn, t, ddate, uom)).fetchall()
                    und = [v for sg, v in rows if sg == ""]
                    if und:
                        total += und[0]
                        srcs.append(t)
                        continue
                    single = [(sg, v) for sg, v in rows if sg.count(";") == 1]
                    axes = {sg.split("=")[0] for sg, _ in single}
                    done = False
                    for ax in sorted(axes):
                        mem = {sg: v for sg, v in single if sg.startswith(ax + "=")}
                        ta_m = c.execute("SELECT segments, value FROM num WHERE accn = ? AND tag = 'Assets' AND ddate = ? AND qtrs = 0 "
                                         "AND uom = ? AND coreg = '' AND segments LIKE ?", (accn, ddate, uom, ax + "=%")).fetchall()
                        ta_m = {sg: v for sg, v in ta_m if sg.count(";") == 1}
                        if set(mem) <= set(ta_m) and ta_m and abs(sum(ta_m.values()) - ta_v) <= 0.005 * abs(ta_v):
                            total += sum(mem.values())
                            srcs.append(f"{t} (sum over {ax}, proven partition of total assets)")
                            done = True
                            break
                    if not done:
                        total, srcs = None, None
                        break
                if total is None or not srcs:
                    continue
                d = f"{ddate[:4]}-{ddate[4:6]}-{ddate[6:]}"
                if d not in out[field] or ddate == period:
                    out[field][d] = (total, "+".join(srcs), accn)
    return out


# ------------------------------------------------------------------ P8 GP/A inapplicability
def _p8(cd, recs: List[dict], comp, rules: List[str]):
    if cd.source != "SEC" or comp.no_cogs or comp.model not in ("general", "rental", "homebuilder"):
        return comp
    acc = _annual_accns(int(cd.comp.cik))
    if not acc:
        return comp
    accn = acc[-1][0]
    lines = _face_lines(accn, "IS")
    if not lines:
        return comp
    tags = {t for t, _v, _l in lines}
    labelled = any(COGS_LABEL.search(lab or "") for _t, _v, lab in lines)
    if not (tags & COGS_TAGS) and not labelled:
        comp.no_cogs = True
        rules.append("P8")
    return comp


# ------------------------------------------------------------------ entry point
def prepare(cd, recs: List[dict], ttm_info: dict, reg: Optional[dict], comp, spec: dict):
    """Returns (recs, ttm_info, reg, comp, rules) for the v1.2 spec; inputs are not mutated."""
    rules: List[str] = []
    recs = [_copy(r) for r in recs]
    p7 = _spec_block(spec, "P7_operating_earnings").get("assignments", {})
    if cd.comp.ticker in p7 and recs:
        recs, ttm_info = _p7(cd, recs, ttm_info, spec, rules)
        if p7[cd.comp.ticker].get("no_cogs"):
            comp.no_cogs = True
    comp, reg = _p5_assign(cd, recs, comp, reg, rules)
    comp, recs = _p4_assign(cd, recs, comp, reg, rules)
    comp = _p8(cd, recs, comp, rules)
    _p1(cd, recs, rules)
    ttm_info = _p3(ttm_info, recs, spec, rules)
    return recs, ttm_info, reg, comp, rules
