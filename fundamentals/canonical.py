"""Canonical fiscal-year records from CVM rows and SEC company facts.

Each record: {'fy_end','fy_start','days','currency','filed','v','prov','flags',
'template','source'}. ``v[field] is None`` means *missing* (a data gap);
``0.0`` means a reported zero or a validated zero (integrity rule). Required
fields never default to zero, so removing a raw value always propagates as a
gap (guarantee G2). Optional components only default to zero when their
statement section reconciles to the reported total (guarantee G3).
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

import pandas as pd

TOL_REL = 0.01
TOL_ABS = 1000.0

# ---------------------------------------------------------------- CVM regexes
CAPEX_RE = re.compile(r"imobiliz|intang[ií]v|ativos? de contrato|infraestrutura|ativos? financeiros? (de|da) concess|ativos? biol[óo]g|propriedades? para investimento|aquisi[çc][ãa]o de (bens|ativos? fixos)|obras em andamento|software", re.I)
CAPEX_EXCL = re.compile(r"venda|aliena[çc]|recebimento|baixa|resgate|sinistro|indeniza|controlad|coligad|participa[çc]|combina[çc][ãa]o de neg|aquisi[çc][ãa]o de (empresa|investimento|subsidi|sociedade)", re.I)
DA_RE = re.compile(r"deprecia|amortiza|exaust", re.I)
DA_EXCL = re.compile(r"[áa]gio|des[áa]gio|custo[s]? de (transa|capta)|empr[ée]stimo|financiament|deb[êe]nture|mais.valia|valor justo|tribut|fiscal", re.I)
SBC_RE = re.compile(r"(baseado|baseada|base) em a[çc][õo]es|plano[s]? de op[çc]|op[çc][õo]es de (compra de )?a[çc][õo]es|remunera[çc][ãa]o (vari[áa]vel )?(em|com) a[çc][õo]es|stock option|pagamento[s]? (baseado|em) a[çc][õo]es|incentivo de longo prazo em a", re.I)
ISSUE_RE = re.compile(r"aumento de capital|emiss[ãa]o de a[çc][õo]es|integraliza[çc][ãa]o|subscri[çc][ãa]o|capitaliza[çc][ãa]o|exerc[íi]cio de op[çc]", re.I)
ISSUE_EXCL = re.compile(r"deb[êe]nture|nota|bond|empr[ée]stimo|financiament|n[ãa]o.controlador|minorit|custo|gasto", re.I)
TREASURY_RE = re.compile(r"tesouraria|recompra|a[çc][õo]es pr[óo]prias", re.I)
DIVPAID_RE = re.compile(r"dividendo|juros sobre (o )?capital|jcp", re.I)
DIVREC_RE = re.compile(r"(dividendo|juros sobre (o )?capital|jcp).*receb|receb.*(dividendo|juros sobre (o )?capital|jcp)", re.I)
INTPAID_RE = re.compile(r"\bjuros\b.{0,65}\bpagos?\b|\bpagamentos? (?:d[eo]s? )?juros\b|"
                        r"\bpagamentos?.{0,20}(?:empr[ée]stimo|financiamento|deb[êe]nture).{0,40}[-:–]\s*juros\s*$|"
                        r"^juros (de|sobre) (empr|financ|deb|arrend|capta)", re.I)
INTPAID_EXCL = re.compile(r"capital pr[óo]prio|dividendo|jcp|receb|l[íi]quid[oa]|principal|amortiza|"
                          r"multa|comiss|derivativ|varia[çc][ãaõo]|monet[áa]ri|cambial|taxas?\b", re.I)
INTPAID_AMBIGUOUS = re.compile(r"\bjuros\b.{0,30}(pagos?.{0,12}receb|l[íi]quid[oa])|"
                               r"\bpagamento[s]? de encargos financeiros\b|\bencargos financeiros pagos\b", re.I)
LEASE_RE = re.compile(r"arrendament|leasing|direito de uso", re.I)
# ---- pipeline 1.1 (v1.1 plan sections 4 and 6.5)
INTACCR_RE = re.compile(r"juros.{0,60}(empr[ée]stimo|financiament|deb[êe]nture|d[íi]vida|arrendament|capta|t[íi]tulos|bonds|notes|cr[ée]dito)|despesas? de juros", re.I)
INTACCR_EXCL = re.compile(INTPAID_EXCL.pattern + r"|pago|pagamento|aplica[çc]|receita|rendimento|\bativos?\b|concedid", re.I)
FLEET_ASSET = r"(carros?|ve[íi]culos?|frota|autom[óo]ve|caminh[õo]|equipamentos?.{0,25}loca|ativos?.{0,25}loca|m[áa]quinas.{0,25}loca|bens.{0,20}loca)"
FLEET_BUY_RE = re.compile(r"(aquisi[çc][ãa]o|aquisi[çc][õo]es|compras?|investimentos?) (de |em )?" + FLEET_ASSET, re.I)
FLEET_SELL_RE = re.compile(r"(venda|vendas|aliena[çc]|receita|baixa).{0,40}" + FLEET_ASSET, re.I)
FLEET_EXCL = re.compile(r"ganho|perda|lucro|preju|resultado|custo|deprecia|impair|provis", re.I)
FLEET_DEP_RE = re.compile(r"deprecia.{0,50}" + FLEET_ASSET, re.I)
REINV_RE = re.compile(r"im[óo]ve(l|is) a comercializar|estoques? (de )?im[óo]ve|im[óo]veis em constru|terrenos? (a|para|em) (incorpor|desenvolv|constru)|estoques? de terrenos|propriedades? para venda|im[óo]veis (concluídos|prontos)", re.I)
INVCHG_RE = re.compile(r"estoque|im[óo]ve(l|is) a comercializar|im[óo]veis em constru|terrenos", re.I)
ACQ_RE = re.compile(r"aquisi[çc][ãa]o (de )?(controlad|empresa|investiment|participa|subsidi|sociedade|neg[óo]cio)|combina[çc][ãa]o de neg|aquisi[çc][õo]es de (controlad|empresa|participa)", re.I)
OPTION_RE = re.compile(r"exerc[íi]cio de op[çc]|op[çc][õo]es de a[çc]|plano de op[çc]|stock option|baseado em a[çc]", re.I)


def _depth(code: str) -> int:
    return code.count(".")


class _Rows:
    """Fast lookups over one company's rows for one file / order / scope."""

    def __init__(self, df: pd.DataFrame, document: str = ""):
        self.document = document
        self.cash_period = {}
        if document:
            self.cash_period = {(str(s), str(c)): (str(scope), str(start), str(end))
                                for s, c, scope, start, end in
                                zip(df["STMT"], df["CD_CONTA"], df["SCOPE"], df["DT_INI_EXERC"], df["DT_FIM_EXERC"])
                                if s in ("DFC_MI", "DFC_MD")}
        self.by_stmt: Dict[str, Dict[str, Tuple[float, str]]] = defaultdict(dict)
        for stmt, code, desc, vl in zip(df["STMT"].astype(str), df["CD_CONTA"].astype(str),
                                        df["DS_CONTA"].astype(str), df["VL"]):
            self.by_stmt[stmt][code] = (float(vl) if pd.notna(vl) else None, desc)

    def get(self, stmt: str, code: str) -> Tuple[Optional[float], Optional[str]]:
        hit = self.by_stmt.get(stmt, {}).get(code)
        return (hit[0], hit[1]) if hit else (None, None)

    def find(self, stmt: str, pattern: str, depth: Optional[int] = None, prefix: str = "") -> Tuple[Optional[float], Optional[str]]:
        rx = re.compile(pattern, re.I)
        best = None
        for code, (vl, desc) in self.by_stmt.get(stmt, {}).items():
            if prefix and not code.startswith(prefix):
                continue
            if depth is not None and _depth(code) != depth:
                continue
            if rx.search(desc):
                if best is None or (_depth(code), code) < (_depth(best[0]), best[0]):
                    best = (code, vl)
        return (best[1], best[0]) if best else (None, None)

    def children(self, stmt: str, parent: str) -> List[Tuple[str, Optional[float], str]]:
        d = _depth(parent) + 1
        return [(c, vl, desc) for c, (vl, desc) in self.by_stmt.get(stmt, {}).items()
                if c.startswith(parent + ".") and _depth(c) == d]

    def has(self, stmt: str) -> bool:
        return bool(self.by_stmt.get(stmt))


def _reconciles(rows: _Rows, stmt: str, parent: str) -> Optional[bool]:
    total, _ = rows.get(stmt, parent)
    kids = rows.children(stmt, parent)
    if total is None:
        return None
    if not kids:
        return abs(total) <= TOL_ABS
    s = sum(v for _, v, _ in kids if v is not None)
    if any(v is None for _, v, _ in kids):
        return False
    return abs(s - total) <= max(TOL_ABS, TOL_REL * abs(total))


def _sum_matching(kids, include: re.Pattern, exclude: Optional[re.Pattern] = None, sign: int = 0):
    total, codes = 0.0, []
    for code, vl, desc in kids:
        if vl is None or not include.search(desc):
            continue
        if exclude is not None and exclude.search(desc):
            continue
        if sign > 0 and vl <= 0:
            continue
        if sign < 0 and vl >= 0:
            continue
        total += vl
        codes.append(code)
    return total, codes


def _cash_interest(cur, stmt, financing_ok):
    from .sources_cvm import PAID_INTEREST_NOTES
    hits, unverified = {}, []
    for code, (vl, desc) in cur.by_stmt[stmt].items():
        operating = code.startswith("6.01.") and not (stmt == "DFC_MI" and code.startswith("6.01.01."))
        if not (operating or code.startswith("6.03.")):
            continue
        explicit = (INTPAID_RE.search(desc) and not INTPAID_EXCL.search(desc)) or re.fullmatch(
            r"amortiza[çc][õo]es de juros de (?:financiamentos|empr[ée]stimos|deb[êe]ntures)", desc.strip(), re.I)
        ambiguous = INTPAID_AMBIGUOUS.search(desc)
        if not (explicit or ambiguous):
            continue
        if vl is None or vl > 0:
            unverified.append(code)
            continue
        if code.startswith("6.03.") and not financing_ok and vl:
            unverified.append(code)
            continue
        note = None
        if not explicit:
            scope_dates = cur.cash_period.get((stmt, code), ())
            note = PAID_INTEREST_NOTES.get((cur.document, *scope_dates, code))
            if note is None or desc.strip().casefold() != note[0] or vl != 1000 * note[1]:
                if vl:
                    unverified.append(code)
                continue
        hits[code] = (-vl, note[2] if note else desc)
    # Use a recognized subtotal once, not both the total and its details.
    roots = [c for c in hits if not any(c.startswith(p + ".") for p in hits)]
    if any(not any(c.startswith(p + ".") for p in roots) for c in unverified):
        return None, "unverified interest cash-flow disclosure"
    if not roots or not any(hits[c][0] for c in roots):
        return None, "no separate interest cash outflow"
    return sum(hits[c][0] for c in roots), stmt + " " + "; ".join(f"{c} ({hits[c][1]})" for c in roots)


NI_INCL = re.compile(r"(lucro|preju[íi]zo|resultado).{0,40}(per[íi]odo|exerc[íi]cio|consolidado)", re.I)
NI_EXCL = re.compile(r"opera[çc][õo]es|antes|participa[çc]|por a[çc][ãa]o|atribu", re.I)


def find_net_income(rows: "_Rows") -> Tuple[Optional[float], Optional[str]]:
    """Final net income line of the income statement (depth-1, last matching code)."""
    best = None
    for code, (vl, desc) in rows.by_stmt.get("DRE", {}).items():
        if _depth(code) != 1 or code.startswith("3.99"):
            continue
        if NI_INCL.search(desc) and not NI_EXCL.search(desc):
            key = tuple(int(x) for x in code.split("."))
            if best is None or key > best[0]:
                best = (key, code, vl)
    return (best[2], best[1]) if best else (None, None)


def detect_template(rows: _Rows) -> str:
    _, desc = rows.get("DRE", "3.01")
    if desc and re.search(r"intermedia", desc, re.I):
        return "bank"
    _, d2 = rows.get("BPP", "2.01.02")
    if d2 and re.search(r"seguradora", d2, re.I):
        return "insurer"
    return "general"


def _dfc_stmt(rows: _Rows) -> Optional[str]:
    if rows.has("DFC_MI"):
        return "DFC_MI"
    if rows.has("DFC_MD"):
        return "DFC_MD"
    return None


def map_cvm_general(cur: _Rows, opening: Optional[_Rows], template: str = "general") -> Tuple[dict, dict, set]:
    v, prov, flags = {}, {}, set()

    def put(field, value, src):
        v[field] = value
        if value is not None:
            prov[field] = src

    # Income statement (fixed accounts, description-checked)
    def dre(code, pat, field):
        # Fixed account: if the code is absent the field is a gap (no substitute line, G2).
        # A regex search is used only when the code exists with another meaning (template shift).
        val, desc = cur.get("DRE", code)
        if desc is not None and not re.search(pat, desc, re.I):
            val, code = cur.find("DRE", pat, depth=_depth(code))
        put(field, val, f"DRE {code}")

    dre("3.01", r"receita", "revenue")
    dre("3.02", r"custo", "cogs")
    dre("3.03", r"resultado bruto", "gross_profit")
    dre("3.05", r"antes do resultado financeiro", "ebit")
    dre("3.07", r"antes dos tributos", "pretax")
    dre("3.08", r"imposto|tributos sobre o lucro", "tax")
    val, code = cur.find("DRE", r"equival[êe]ncia patrimonial", prefix="3.04")
    if val is None and cur.get("DRE", "3.04")[0] is not None:
        val, code = 0.0, "3.04 (no equity-method line: zero)"
    put("equity_income", val, f"DRE {code}")
    val, code = cur.find("DRE", r"despesas financeiras", prefix="3.06")
    put("fin_expense", abs(val) if val is not None else None, f"DRE {code}")
    ni, code = find_net_income(cur)
    put("ni", ni, f"DRE {code}")
    nip, code2 = cur.find("DRE", r"atribu[íi]do a(os)? s[óo]cios da (empresa )?controladora|controladora", depth=2, prefix=code or "3.")
    put("ni_parent", nip if nip is not None else ni, f"DRE {code2 or code}")

    # Balance sheet
    def bal(rows: _Rows, stmt, code, pat, field, prefix_field=""):
        val, desc = rows.get(stmt, code)
        if desc is not None and pat and not re.search(pat, desc, re.I):
            val, code = rows.find(stmt, pat, depth=_depth(code))
        put(prefix_field + field, val, f"{stmt} {code}")

    for rows, pf in ((cur, ""), (opening, "open_")):
        if rows is None:
            continue
        bal(rows, "BPA", "1", r"ativo total", "total_assets", pf)
        bal(rows, "BPA", "1.01", r"ativo circulante", "current_assets", pf)
        bal(rows, "BPA", "1.01.01", r"caixa", "cash", pf)
        sti, c = rows.get("BPA", "1.01.02")
        put(pf + "st_investments", sti if sti is not None else 0.0, f"BPA {c or '1.01.02 (absent=0)'}")
        bal(rows, "BPA", "1.02.03", r"imobilizado", "ppe_net", pf)
        bal(rows, "BPP", "2.01", r"passivo circulante", "current_liabilities", pf)
        if template == "insurer":
            # CVM insurer template has no borrowings account: structural zero (flagged)
            put(pf + "st_debt", 0.0, "insurer template (no borrowings account)")
            put(pf + "lt_debt", 0.0, "insurer template (no borrowings account)")
            flags.add("insurer_template_no_debt_account")
        else:
            bal(rows, "BPP", "2.01.04", r"empr[ée]stimos|financiamentos", "st_debt", pf)
            bal(rows, "BPP", "2.02.01", r"empr[ée]stimos|financiamentos", "lt_debt", pf)
        prov_lt, c = rows.get("BPP", "2.02.04")
        if prov_lt is not None and not re.search(r"provis", (rows.get("BPP", "2.02.04")[1] or ""), re.I):
            prov_lt, c = rows.find("BPP", r"^provis", depth=2, prefix="2.02")
        put(pf + "lt_provisions", prov_lt if prov_lt is not None else 0.0, f"BPP {c or '2.02.04 (absent=0)'}")
        eq, c = rows.find("BPP", r"patrim[ôo]nio l[íi]quido", depth=1)
        put(pf + "equity_total", eq, f"BPP {c}")
        mi, c2 = rows.find("BPP", r"n[ãa]o controladores", prefix=c or "2.03")
        put(pf + "equity_parent", (eq - mi) if (eq is not None and mi is not None) else eq, f"BPP {c} - {c2 or 'no NCI'}")
        # Lease liabilities kept outside the loan accounts (optional component).
        # Match at the shallowest depth only, so a parent and its children are never both counted.
        lease, found = 0.0, []
        for parent in ("2.01.05", "2.02.02"):
            for extra in (1, 2):
                d = _depth(parent) + extra
                hits = [(k, x[0]) for k, x in rows.by_stmt.get("BPP", {}).items()
                        if k.startswith(parent + ".") and _depth(k) == d and x[0] is not None and LEASE_RE.search(x[1])]
                if hits:
                    lease += sum(val for _, val in hits)
                    found += [k for k, _ in hits]
                    break
        put(pf + "lease_liab", lease, "BPP " + (",".join(found) if found else "(no lease lines outside loans)"))

    # Cash flow statement
    dfc = _dfc_stmt(cur)
    if dfc is None:
        for f in ("cfo", "cfi", "cff", "capex", "da", "sbc", "issuance", "buybacks", "dividends_paid",
                  "dividends_received", "interest_paid"):
            put(f, None, "no DFC")
        flags.add("no_cash_flow_statement")
        return v, prov, flags
    cfo, _ = cur.get(dfc, "6.01")
    cfi, _ = cur.get(dfc, "6.02")
    cff, _ = cur.get(dfc, "6.03")
    put("cfo", cfo, f"{dfc} 6.01")
    put("cfi", cfi, f"{dfc} 6.02")
    put("cff", cff, f"{dfc} 6.03")
    ok_inv = _reconciles(cur, dfc, "6.02")
    ok_fin = _reconciles(cur, dfc, "6.03")
    adj_parent = "6.01.01"
    ok_adj = _reconciles(cur, dfc, adj_parent) if dfc == "DFC_MI" else None
    inv_kids = cur.children(dfc, "6.02")
    fin_kids = cur.children(dfc, "6.03")
    adj_kids = cur.children(dfc, adj_parent) if dfc == "DFC_MI" else []
    op_all = [(c, x[0], x[1]) for c, x in cur.by_stmt.get(dfc, {}).items() if c.startswith("6.01.")]

    if ok_inv:
        s, codes = _sum_matching(inv_kids, CAPEX_RE, CAPEX_EXCL, sign=-1)
        put("capex", -s, f"{dfc} " + (",".join(codes) if codes else "6.02 (no capex lines)"))
    else:
        put("capex", None, f"{dfc} 6.02 does not reconcile")
        flags.add("cfi_integrity_fail")
    if ok_adj:
        s, codes = _sum_matching(adj_kids, DA_RE, DA_EXCL, sign=1)
        put("da", s, f"{dfc} " + (",".join(codes) if codes else "6.01.01 (no D&A lines)"))
        s, codes = _sum_matching(adj_kids, SBC_RE, None, sign=1)
        put("sbc", s, f"{dfc} " + (",".join(codes) if codes else "6.01.01 (no SBC lines)"))
    else:
        put("da", None, f"{dfc} 6.01.01 does not reconcile or direct method")
        put("sbc", None, f"{dfc} 6.01.01 does not reconcile or direct method")
        if dfc == "DFC_MI":
            flags.add("cfo_adjustments_integrity_fail")
    if ok_fin:
        s1, c1 = _sum_matching(fin_kids, ISSUE_RE, ISSUE_EXCL, sign=1)
        s2, c2 = _sum_matching(fin_kids, TREASURY_RE, None, sign=1)
        put("issuance", s1 + s2, f"{dfc} " + (",".join(c1 + c2) or "6.03 (none)"))
        s, codes = _sum_matching(fin_kids, TREASURY_RE, None, sign=-1)
        put("buybacks", -s, f"{dfc} " + (",".join(codes) or "6.03 (none)"))
        s, codes = _sum_matching(fin_kids, DIVPAID_RE, None, sign=-1)
        put("dividends_paid", -s, f"{dfc} " + (",".join(codes) or "6.03 (none)"))
    else:
        for f in ("issuance", "buybacks", "dividends_paid"):
            put(f, None, f"{dfc} 6.03 does not reconcile")
        flags.add("cff_integrity_fail")
    if ok_inv:
        s_inv, c_inv = _sum_matching(inv_kids, DIVREC_RE, None, sign=1)
        s_op, c_op = _sum_matching(op_all, DIVREC_RE, None, sign=1)
        put("dividends_received", s_inv + s_op, f"{dfc} " + (",".join(c_inv + c_op) or "(none)"))
    else:
        put("dividends_received", None, f"{dfc} 6.02 does not reconcile")
    interest, evidence = _cash_interest(cur, dfc, ok_fin)
    put("interest_paid", interest, evidence)
    _map_cvm_v11(cur, dfc, put, flags, ok_adj, ok_inv, ok_fin, adj_kids, inv_kids, fin_kids, op_all)
    return v, prov, flags


def _map_cvm_v11(cur, dfc, put, flags, ok_adj, ok_inv, ok_fin, adj_kids, inv_kids, fin_kids, op_all):
    """Pipeline 1.1 CVM fields (no effect on v1.0 indicators unless a v1.1 feature uses them)."""
    # accrued interest on debt (DFC indirect-method adjustment, recognized in P&L, hence <= DRE financial expenses)
    if ok_adj:
        s, codes = _sum_matching(adj_kids, INTACCR_RE, INTACCR_EXCL, sign=1)
        put("interest_accrued", s if codes else None, f"{dfc} " + (",".join(codes) or "6.01.01 (no accrued-interest line)"))
    else:
        put("interest_accrued", None, f"{dfc} 6.01.01 does not reconcile or direct method")
    # H1: rental fleet bought/sold inside operating cash flow (IAS 7.14 / IAS 16.68A), cash lines of 6.01.02
    chg = [(c, vl, d) for c, vl, d in op_all if c.startswith("6.01.02.")]
    ok_chg = _reconciles(cur, dfc, "6.01.02") if dfc == "DFC_MI" else None
    buys = [(c, vl, d) for c, vl, d in chg if vl is not None and FLEET_BUY_RE.search(d) and not FLEET_EXCL.search(d) and vl < 0]
    sells = [(c, vl, d) for c, vl, d in chg if vl is not None and FLEET_SELL_RE.search(d) and not FLEET_EXCL.search(d)
             and vl > 0 and not FLEET_BUY_RE.search(d)]
    if buys:
        put("fleet_purchases", sum(vl for _, vl, _ in buys), f"{dfc} " + ",".join(c for c, _, _ in buys))
        put("fleet_sales", sum(vl for _, vl, _ in sells) if sells else 0.0, f"{dfc} " + (",".join(c for c, _, _ in sells) or "(no sale line)"))
        put("fleet_lines_reconcile", 1.0 if ok_chg else 0.0, f"{dfc} 6.01.02 reconciles={ok_chg}")
    else:
        put("fleet_purchases", 0.0, f"{dfc} (no fleet purchase line in 6.01.02)")
        put("fleet_sales", 0.0, f"{dfc} (no fleet line)")
    deps, dcodes = _sum_matching(adj_kids, FLEET_DEP_RE, None, sign=1) if ok_adj else (0.0, [])
    put("fleet_depreciation", deps if dcodes else None, f"{dfc} " + (",".join(dcodes) or "(no separate fleet depreciation)"))
    # real-estate inventory change (cash sign: negative = outflow) and acquisitions
    inv = [(c, vl, d) for c, vl, d in chg if vl is not None and INVCHG_RE.search(d)]
    put("inventory_change_cash", sum(vl for _, vl, _ in inv) if inv else (0.0 if ok_chg else None),
        f"{dfc} " + (",".join(c for c, _, _ in inv) or "(no inventory line)"))
    if ok_inv:
        s, codes = _sum_matching(inv_kids, ACQ_RE, None, sign=-1)
        put("acquisitions", -s, f"{dfc} " + (",".join(codes) or "6.02 (none)"))
    else:
        put("acquisitions", None, f"{dfc} 6.02 does not reconcile")
    if ok_fin:
        s1, c1 = _sum_matching(fin_kids, ISSUE_RE, re.compile(ISSUE_EXCL.pattern + "|" + OPTION_RE.pattern, re.I), sign=1)
        put("issuance_ex_plans", s1, f"{dfc} " + (",".join(c1) or "6.03 (none)"))
    else:
        put("issuance_ex_plans", None, f"{dfc} 6.03 does not reconcile")
    # real-estate inventory on the balance sheet (current fixed account 1.01.04 + matching noncurrent lines)
    inv_cur, _ = cur.get("BPA", "1.01.04")
    nc = [(k, x[0]) for k, x in cur.by_stmt.get("BPA", {}).items()
          if k.startswith("1.02.") and x[0] is not None and REINV_RE.search(x[1])]
    nc_top = [(k, val) for k, val in nc if not any(k != o and k.startswith(o + ".") for o, _ in nc)]
    re_cur = [(k, x[0]) for k, x in cur.by_stmt.get("BPA", {}).items()
              if k.startswith("1.01.") and x[0] is not None and REINV_RE.search(x[1])]
    put("inventory", inv_cur, "BPA 1.01.04")
    re_top = [(k, val) for k, val in re_cur if not any(k != o and k.startswith(o + ".") for o, _ in re_cur)]
    put("re_inventory", (sum(val for _, val in re_top) + sum(val for _, val in nc_top)) if (re_top or nc_top) else 0.0,
        "BPA " + ",".join(k for k, _ in re_top + nc_top))


COVERAGE_V112 = False      # v1.1.2 coverage release (set by run112.activate); off = v1.1.1 mapping
ECL_RE_V112 = (r"perdas? (de cr[ée]dito )?esperadas?.{0,90}(cr[ée]dito|ativos financeiros|garantias financeiras)|"
               r"provis[ãa]o (ao|para o) valor recuper[áa]vel de ativos financeiros")
CREDIT_EXPENSE = re.compile(r"cr[ée]dito.{0,40}(liquida|esperada)|perda.{0,50}cr[ée]dito|provis[ãa]o para cr[ée]dito|"
                            r"pcld|prov\.? (?:p/|para) cr[eé]d\w*\.? liq\w*\.? duvid|"
                            + ECL_RE_V112, re.I)


def map_cvm_bank(cur: _Rows, opening: Optional[_Rows]) -> Tuple[dict, dict, set]:
    v, prov, flags = {}, {}, set()

    def put(field, value, src):
        v[field] = value
        if value is not None:
            prov[field] = src

    rev, c = cur.get("DRE", "3.01")
    put("bank_income", rev, "DRE 3.01")
    ie, c = cur.find("DRE", r"despesas? de juros|despesas? de capta|opera[çc][õo]es de capta", prefix="3.02")
    put("bank_interest_expense", ie, f"DRE {c}")
    matches = {k: (val, label) for k, (val, label) in cur.by_stmt["DRE"].items()
               if k.startswith(("3.01.", "3.02.", "3.04.")) and CREDIT_EXPENSE.search(label)}
    roots = [k for k in matches if not any(k.startswith(p + ".") for p in matches)]
    if any(re.search(ECL_RE_V112, matches[k][1], re.I) for k in roots):
        flags.add("provisions_ifrs9_wording")
    # The DRE uses a negative sign for expense and a positive sign for reversals.
    # A parent already includes its details; a zero in a second template is not a substitute.
    reliable = all(matches[k][0] is not None and
                   (not any(c.startswith(k + ".") for c in matches) or _reconciles(cur, "DRE", k))
                   for k in roots)
    prov_exp = -sum(matches[k][0] for k in roots) if roots and reliable else None
    put("provisions", prov_exp, "DRE " + ", ".join(f"{k} ({matches[k][1]})" for k in roots))
    net_codes = [k for k in roots if k.startswith("3.01.")]
    if COVERAGE_V112 and v.get("bank_interest_expense") is None and prov_exp is not None and net_codes:
        tot302, _ = cur.get("DRE", "3.02")
        if tot302 is not None and abs(tot302) < 1.0:
            # v1.1.2: net presentation (IFRS): intermediation result already net of funding costs (3.02 reported as
            # zero) and the credit-loss line inside 3.01; income before provisions = 3.01 + |credit losses|
            v["bank_interest_expense"] = 0.0
            prov["bank_interest_expense"] = "DRE 3.02 reported as zero (net presentation)"
            if v.get("bank_income") is not None:
                v["bank_income"] -= sum(matches[k][0] for k in net_codes)
                prov["bank_income"] = "DRE 3.01 before net credit losses: " + ", ".join(net_codes)
            flags.add("bank_net_presentation")
    pers, c1 = cur.find("DRE", r"despesas? (de|com) pessoal", prefix="3.04")
    adm, c2 = cur.find("DRE", r"despesas? (de )?administrativas", prefix="3.04")
    fee34, c3 = cur.find("DRE", r"receitas? de presta[çc][ãa]o de servi[çc]os|tarifas", prefix="3.04")
    put("fee_income_outside", fee34 if (fee34 is not None and fee34 > 0) else 0.0, f"DRE {c3 or '3.04 (none)'}")
    put("admin_expense", (abs(pers or 0.0) + abs(adm or 0.0)) if (pers is not None or adm is not None) else None, f"DRE {c1},{c2}")
    rtax, c = cur.find("DRE", r"despesas tribut[áa]rias", prefix="3.04")
    put("revenue_taxes", abs(rtax) if rtax is not None else 0.0, f"DRE {c or '(none)'}")
    pre, c = cur.find("DRE", r"resultado antes dos tributos|antes dos tributos sobre o lucro|lucro antes", depth=1)
    put("pretax", pre, f"DRE {c}")
    ni, c = find_net_income(cur)
    put("ni", ni, f"DRE {c}")
    nip, c2 = cur.find("DRE", r"atribu[íi]do a(os)? s[óo]cios da (empresa )?controladora|controladora", depth=2, prefix=c or "3.")
    put("ni_parent", nip if nip is not None else ni, f"DRE {c2 or c}")
    for rows, pf in ((cur, ""), (opening, "open_")):
        if rows is None:
            continue
        ta, c = rows.get("BPA", "1")
        put(pf + "total_assets", ta, "BPA 1")
        loans, c = rows.find("BPA", r"opera[çc][õo]es de cr[ée]dito")
        put(pf + "loans", loans, f"BPA {c}")
        eq, c = rows.find("BPP", r"patrim[ôo]nio l[íi]quido", depth=1)
        put(pf + "equity_total", eq, f"BPP {c}")
        mi, c2 = rows.find("BPP", r"n[ãa]o controladores", prefix=c or "2.0")
        put(pf + "equity_parent", (eq - mi) if (eq is not None and mi is not None) else eq, f"BPP {c} - {c2 or 'no NCI'}")
    return v, prov, flags


def _cvm_filings(rows_by_file, index, cnpj, all_scopes=False):
    """One actual statement version and scope per reference date; the bulk archive holds the latest."""
    ix = index[index["CNPJ_CIA"] == cnpj] if index is not None and not index.empty else pd.DataFrame()
    indexed = {pd.Timestamp(k): g for k, g in ix.groupby("DT_REFER")} if not ix.empty else {}
    filings = {}
    for year, rows in sorted(rows_by_file.items()):
        if rows is None or rows.empty:
            continue
        for ref, d in rows.groupby("DT_REFER", observed=True):
            end = pd.to_datetime(ref, errors="coerce")
            nums = pd.to_numeric(d["VERSAO"], errors="coerce")
            if pd.isna(end) or nums.isna().all():
                continue
            version = int(nums.max())
            d = d[nums == version]
            cur = d[d["ORDEM"] == "U"]
            active = set(cur.loc[cur["VL"].fillna(0).ne(0), "SCOPE"])
            scope = "con" if "con" in active else "ind" if "ind" in active else None
            if scope is None:
                continue
            g = indexed.get(end)
            held = g[pd.to_numeric(g["VERSAO"], errors="coerce") == version] if g is not None else None
            receipts = pd.to_datetime(held["DT_RECEB"], errors="coerce") if held is not None else None
            doc = str(held.iloc[0].get("ID_DOC", "")) if held is not None and not held.empty else ""
            filings[end] = {
                "rows": d if all_scopes else d[d["SCOPE"] == scope], "scope": scope, "file_year": year, "document": doc, "version": version,
                "filed": pd.to_datetime(g["DT_RECEB"], errors="coerce").min() if g is not None else pd.NaT,
                "filed_value": receipts.min() if receipts is not None else pd.NaT,
                "n_versions": g["VERSAO"].nunique() if g is not None else 0,
            }
    return filings


def cvm_company_records(rows_by_file: Dict[int, pd.DataFrame], index: pd.DataFrame, track: str = "pit") -> List[dict]:
    """Build FY records for one CNPJ.

    rows_by_file: {file_year: rows of this CNPJ in that DFP file}.
    track 'pit': FY t values as reported in its own filing (DFP t, latest version);
    track 'rev': FY t values as restated in the next filing (DFP t+1 comparatives) when available.
    """
    records: List[dict] = []
    cnpj = next((str(d["CNPJ_CIA"].iloc[0]) for d in rows_by_file.values() if d is not None and not d.empty), None)
    filings = _cvm_filings(rows_by_file, index, cnpj)
    ends = sorted(filings)
    for i, fy_end in enumerate(ends):
        filing = source = filings[fy_end]
        d, scope = filing["rows"], filing["scope"]
        end = str(fy_end.date())
        cur_df = d[(d["ORDEM"] == "U") & (d["DT_FIM_EXERC"] == end)]
        open_df = d[d["ORDEM"] == "P"]
        dre_start = cur_df.loc[cur_df["STMT"] == "DRE", "DT_INI_EXERC"].dropna().astype(str)
        annual_start = dre_start.min() if not dre_start.empty else None
        if track == "rev" and i + 1 < len(ends):
            nxt = filings[ends[i + 1]]
            nd = nxt["rows"]
            nd = nd[(nd["ORDEM"] == "P") & (nd["DT_FIM_EXERC"] == end)]
            if nxt["scope"] == scope and (nd["STMT"].eq("DRE") & nd["DT_INI_EXERC"].eq(annual_start)).any():
                source, cur_df = nxt, nd
        if cur_df.empty:
            continue
        fy_start = pd.to_datetime(annual_start, errors="coerce") if annual_start is not None else pd.NaT
        if pd.notna(fy_start):
            cur_df = cur_df[cur_df["STMT"].isin(("BPA", "BPP")) | (cur_df["DT_INI_EXERC"] == annual_start)]
            open_df = open_df[open_df["DT_FIM_EXERC"] == str((fy_start - pd.Timedelta(days=1)).date())]
        days = (fy_end - fy_start).days + 1 if pd.notna(fy_start) and pd.notna(fy_end) else None
        cur = _Rows(cur_df, source["document"])
        opening = _Rows(open_df) if not open_df.empty else None
        template = detect_template(cur)
        if template == "bank":
            v, prov, flags = map_cvm_bank(cur, opening)
        else:
            v, prov, flags = map_cvm_general(cur, opening, template)
        if scope == "ind":
            flags.add("individual_statements")
        records.append({
            "source": "CVM", "cnpj": cnpj, "fy_end": fy_end, "fy_start": fy_start, "days": days,
            "currency": "BRL", "template": template, "scope": scope, "file_year": filing["file_year"],
            "value_file_year": source["file_year"], "document": source["document"], "version": source["version"],
            "filed": filing["filed"], "filed_value": source["filed_value"], "n_versions": int(filing["n_versions"]),
            "v": v, "prov": prov, "flags": flags,
        })
    # one record per fiscal year end (keep latest file if duplicated)
    by_end = {}
    for r in records:
        if pd.isna(r["fy_end"]):
            continue
        by_end[r["fy_end"]] = r
    return [by_end[k] for k in sorted(by_end)]


# ---------------------------------------------------------------- SEC mapping
ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A", "10-KT", "10-KT/A"}

US = "us-gaap"
IF = "ifrs-full"
TAGS: Dict[str, List[Tuple[str, str]]] = {
    "revenue": [(US, "Revenues"), (US, "RevenueFromContractWithCustomerExcludingAssessedTax"),
                (US, "RevenueFromContractWithCustomerIncludingAssessedTax"), (US, "SalesRevenueNet"),
                (US, "SalesRevenueGoodsNet"), (US, "RevenuesNetOfInterestExpense"),
                (IF, "Revenue"), (IF, "RevenueFromContractsWithCustomers")],
    "cogs": [(US, "CostOfRevenue"), (US, "CostOfGoodsAndServicesSold"), (US, "CostOfGoodsSold"),
             (US, "CostOfServices"), (US, "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization"),
             (US, "CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization"), (IF, "CostOfSales")],
    "gross_profit": [(US, "GrossProfit"), (IF, "GrossProfit")],
    "ebit": [(US, "OperatingIncomeLoss"), (IF, "ProfitLossFromOperatingActivities")],
    "fin_expense": [(US, "InterestExpense"), (US, "InterestExpenseNonoperating"), (US, "InterestExpenseDebt"),
                    (US, "InterestAndDebtExpense"), (US, "InterestExpenseBorrowings"), (US, "InterestExpenseLongTermDebt"),
                    (IF, "FinanceCosts"), (IF, "InterestExpense"), (IF, "InterestExpenseOnBorrowings")],
    "interest_paid": [(US, "InterestPaidNet"), (US, "InterestPaid"),
                      (IF, "InterestPaidClassifiedAsOperatingActivities"), (IF, "InterestPaidClassifiedAsFinancingActivities")],
    "pretax": [(US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"),
               (US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
               (IF, "ProfitLossBeforeTax")],
    "tax": [(US, "IncomeTaxExpenseBenefit"), (IF, "IncomeTaxExpenseContinuingOperations")],
    "ni": [(US, "ProfitLoss"), (US, "NetIncomeLoss"), (US, "NetIncomeLossAvailableToCommonStockholdersBasic"), (IF, "ProfitLoss")],
    "ni_parent": [(US, "NetIncomeLoss"), (US, "NetIncomeLossAvailableToCommonStockholdersBasic"), (US, "ProfitLoss"),
                  (IF, "ProfitLossAttributableToOwnersOfParent"), (IF, "ProfitLoss")],
    "equity_income": [(US, "IncomeLossFromEquityMethodInvestments"),
                      (IF, "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod")],
    "total_assets": [(US, "Assets"), (IF, "Assets")],
    "current_assets": [(US, "AssetsCurrent"), (IF, "CurrentAssets")],
    "cash": [(US, "CashAndCashEquivalentsAtCarryingValue"), (US, "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
             (US, "Cash"), (US, "CashAndDueFromBanks"), (IF, "CashAndCashEquivalents"), (IF, "Cash")],
    "current_liabilities": [(US, "LiabilitiesCurrent"), (IF, "CurrentLiabilities")],
    "equity_total": [(US, "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"), (US, "StockholdersEquity"), (IF, "Equity")],
    "equity_parent": [(US, "StockholdersEquity"), (IF, "EquityAttributableToOwnersOfParent"), (IF, "Equity")],
    "cfo": [(US, "NetCashProvidedByUsedInOperatingActivities"), (US, "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
            (IF, "CashFlowsFromUsedInOperatingActivities"), (IF, "CashFlowsFromUsedInOperatingActivitiesContinuingOperations")],
    "cfi": [(US, "NetCashProvidedByUsedInInvestingActivities"), (US, "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"),
            (IF, "CashFlowsFromUsedInInvestingActivities")],
    "cff": [(US, "NetCashProvidedByUsedInFinancingActivities"), (US, "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"),
            (IF, "CashFlowsFromUsedInFinancingActivities")],
    "ppe_net": [(US, "PropertyPlantAndEquipmentNet"),
                (US, "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization"),
                (IF, "PropertyPlantAndEquipment")],
    # bank
    "loans": [(US, "LoansAndLeasesReceivableNetReportedAmount"), (US, "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss"),
              (US, "LoansAndLeasesReceivableNetOfDeferredIncome"), (IF, "LoansAndAdvancesToCustomers")],
    "provisions": [(US, "ProvisionForLoanLeaseAndOtherLosses"), (US, "ProvisionForLoanAndLeaseLosses"),
                   (US, "ProvisionForCreditLosses"), (US, "CreditLossExpenseReversal"), (US, "ProvisionForLoanLossesExpensed"),
                   (IF, "ImpairmentLossImpairmentGainAndReversalOfImpairmentLossDeterminedInAccordanceWithIFRS9")],
    "bank_net_revenue": [(US, "RevenuesNetOfInterestExpense"), (US, "Revenues")],
    "noninterest_expense": [(US, "NoninterestExpense"), (US, "OperatingExpenses"), (US, "CostsAndExpenses")],
    "tier1_ratio": [(US, "TierOneRiskBasedCapitalToRiskWeightedAssets")],
    "tier1_required": [(US, "TierOneRiskBasedCapitalRequiredForCapitalAdequacyToRiskWeightedAssets")],
    "nonaccrual": [(US, "FinancingReceivableExcludingAccruedInterestNonaccrual"), (US, "LoansAndLeasesReceivableNonaccrualStatus")],
    # insurer
    "premiums_earned": [(US, "PremiumsEarnedNet"), (US, "PremiumsEarnedNetPropertyAndCasualty")],
    "claims": [(US, "PolicyholderBenefitsAndClaimsIncurredNet"), (US, "IncurredClaimsPropertyCasualtyAndLiability")],
    "acquisition_costs": [(US, "DeferredPolicyAcquisitionCostAmortizationExpense")],
    "other_underwriting": [(US, "OtherUnderwritingExpense")],
    "equity_fv_gains": [(US, "EquitySecuritiesFvNiGainLoss")],
}
# Components summed when present (optional components; evidence rule applies)
SUM_TAGS: Dict[str, List[Tuple[str, str]]] = {
    "capex": [(US, "PaymentsToAcquirePropertyPlantAndEquipment"), (US, "PaymentsToAcquireIntangibleAssets"),
              (US, "PaymentsToDevelopSoftware"), (US, "PaymentsForSoftware"), (US, "PaymentsForCapitalImprovements"),
              (US, "PaymentsToAcquireOilAndGasPropertyAndEquipment"), (US, "PaymentsToExploreAndDevelopOilAndGasProperties"),
              (US, "PaymentsToAcquireMiningAssets"), (US, "PaymentsToAcquireOtherPropertyPlantAndEquipment"),
              (IF, "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
              (IF, "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities")],
    "sbc": [(US, "ShareBasedCompensation"), (IF, "AdjustmentsForSharebasedPayments")],
    "issuance": [(US, "ProceedsFromIssuanceOfCommonStock"), (US, "ProceedsFromStockOptionsExercised"),
                 (US, "ProceedsFromIssuanceOfSharesUnderIncentiveAndShareBasedCompensationPlansIncludingStockOptions"),
                 (IF, "ProceedsFromIssuingShares"), (IF, "ProceedsFromExerciseOfOptions")],
    "buybacks": [(US, "PaymentsForRepurchaseOfCommonStock"), (IF, "PaymentsToAcquireOrRedeemEntitysShares"), (IF, "PurchaseOfTreasuryShares")],
    "dividends_paid": [(US, "PaymentsOfDividends"), (IF, "DividendsPaidClassifiedAsFinancingActivities")],
    "dividends_received": [(US, "ProceedsFromEquityMethodInvestmentDividendsOrDistributions"),
                           (IF, "DividendsReceivedClassifiedAsInvestingActivities"), (IF, "DividendsReceivedClassifiedAsOperatingActivities")],
    "st_investments": [(US, "ShortTermInvestments"), (US, "MarketableSecuritiesCurrent"), (US, "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
                       (IF, "ShorttermDepositsNotClassifiedAsCashEquivalents"), (IF, "CurrentFinancialAssetsAtFairValueThroughProfitOrLoss")],
    "lt_provisions": [(US, "PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent"),
                      (US, "DefinedBenefitPensionPlanLiabilitiesNoncurrent"), (US, "AssetRetirementObligationsNoncurrent"),
                      (IF, "NoncurrentProvisions")],
}
ALT_AGGREGATES = {
    "capex": [(US, "PaymentsToAcquireProductiveAssets"),
              (IF, "PurchaseOfPropertyPlantAndEquipmentIntangibleAssetsOtherThanGoodwillInvestmentPropertyAndOtherNoncurrentAssets")],
    "issuance": [(US, "ProceedsFromIssuanceOrSaleOfEquity")],
    "dividends_paid": [(US, "PaymentsOfDividendsCommonStock")],
    "buybacks": [(US, "PaymentsForRepurchaseOfEquity")],
}
DA_TAGS = [(US, "DepreciationDepletionAndAmortization"), (US, "DepreciationAmortizationAndAccretionNet"),
           (US, "DepreciationAndAmortization"), (US, "DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"),
           (IF, "AdjustmentsForDepreciationAndAmortisationExpense"), (IF, "DepreciationAndAmortisationExpense"),
           (IF, "DepreciationAmortisationAndImpairmentLossReversalOfImpairmentLossRecognisedInProfitOrLoss")]
DA_PARTS = [[(US, "Depreciation"), (US, "AmortizationOfIntangibleAssets")],
            [(IF, "AdjustmentsForDepreciationExpense"), (IF, "AdjustmentsForAmortisationExpense")]]
DEBT_TOTAL_INCL_LEASE = [(US, "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"),
                         (US, "DebtAndCapitalLeaseObligations")]
DEBT_ST = [(US, "DebtCurrent"), (US, "LongTermDebtAndCapitalLeaseObligationsCurrent"),
           (IF, "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"), (IF, "ShorttermBorrowings")]
DEBT_ST_PARTS = [(US, "LongTermDebtCurrent"), (US, "ShortTermBorrowings"), (US, "CommercialPaper"),
                 (US, "OtherShortTermBorrowings"), (US, "LinesOfCreditCurrent"), (US, "SeniorNotesCurrent"),
                 (US, "ConvertibleNotesPayableCurrent"), (US, "ConvertibleDebtCurrent"),
                 (IF, "CurrentPortionOfLongtermBorrowings")]
DEBT_LT = [(US, "LongTermDebtNoncurrent"), (US, "LongTermDebtAndCapitalLeaseObligations"),
           (US, "LongTermNotesPayable"), (US, "OtherLongTermDebtNoncurrent"), (US, "SeniorLongTermNotes"),
           (US, "ConvertibleNotesPayableNoncurrent"), (US, "ConvertibleDebtNoncurrent"), (US, "ConvertibleLongTermNotesPayable"),
           (IF, "NoncurrentPortionOfNoncurrentBorrowings"), (IF, "LongtermBorrowings"), (IF, "NoncurrentBorrowings")]
LEASE_US = [(US, "FinanceLeaseLiabilityCurrent"), (US, "FinanceLeaseLiabilityNoncurrent")]
LEASE_IF = [(IF, "CurrentLeaseLiabilities"), (IF, "NoncurrentLeaseLiabilities")]
LEASE_IF_TOTAL = [(IF, "LeaseLiabilities")]

KEY_FLOW_TAGS = [(US, "Revenues"), (US, "RevenueFromContractWithCustomerExcludingAssessedTax"), (US, "NetIncomeLoss"),
                 (US, "ProfitLoss"), (US, "NetCashProvidedByUsedInOperatingActivities"), (US, "OperatingIncomeLoss"),
                 (IF, "Revenue"), (IF, "ProfitLoss"), (IF, "CashFlowsFromUsedInOperatingActivities")]


def _choose_currency(facts: dict) -> Optional[str]:
    counts = Counter()
    for tax, tag in [(US, "Assets"), (IF, "Assets"), (US, "NetIncomeLoss"), (US, "ProfitLoss"), (IF, "ProfitLoss"),
                     (US, "StockholdersEquity"), (IF, "Equity")]:
        for unit, vals in facts.get(tax, {}).get(tag, {}).get("units", {}).items():
            if "/" in unit:
                continue
            counts[unit] += sum(1 for x in vals if x.get("form") in ANNUAL_FORMS)
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def _days(a: str, b: str) -> int:
    return (pd.Timestamp(b) - pd.Timestamp(a)).days + 1


OPTIONAL_SEC = ("capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received", "st_investments",
                "lt_provisions", "equity_income", "lease_liab", "open_lease_liab", "open_st_investments",
                "open_lt_provisions", "da")


TRAILING_RUN_GAP = True     # v1.1.1


def apply_evidence_rule(records: List[dict], fields: Iterable[str], zero_is_gap: Iterable[str] = (),
                        none_to_zero: bool = True, end_gap: Iterable[str] = (), paired: Optional[dict] = None) -> None:
    """G3 evidence rule for optional components without a reconciling total.

    A year where the component is absent is a *gap* when the component is present
    (non-zero) in both adjacent years (an absence sandwiched by presence is evidence
    of missing data); otherwise it is a valid
    zero (the component had not started yet, or had ended). Debt and leases are
    also gaps when the year shows material interest expense. ``zero_is_gap``
    applies the same sandwich test to reported zeros (capex, D&A).

    Documented limit: removing a component in its first/last year of presence,
    with no interest evidence, is indistinguishable from it starting/ending then.
    """
    zero_is_gap = set(zero_is_gap)
    end_gap = set(end_gap)
    paired = paired or {}
    n = len(records)

    def upstream_gap(i, f):
        # v1.1.1: a gap already established upstream (e.g. a missing component of a summed field) stays a gap
        return any(fl == f"gap_{f}" or fl.startswith(f"gap_{f}_component") for fl in records[i]["flags"])

    def present(i, f):
        val = records[i]["v"].get(f)
        # a year known to be a gap is evidence that the component exists (v1.1 counted it as absent, so two
        # adjacent holes made each other 'not sandwiched' and both became zero)
        return val not in (None, 0.0) or (val is None and upstream_gap(i, f))

    for f in fields:
        pes0 = paired.get(f)
        pes0 = [pes0] if isinstance(pes0, tuple) else (pes0 or [])
        for i, r in enumerate(records):        # v1.1.1 first pass: within-year evidence before presence is computed
            if pes0 and r["v"].get(f) is None:
                for pe in pes0:
                    j = i + pe[1]
                    if 0 <= j < n and records[j]["v"].get(pe[0]) not in (None, 0.0) and (len(pe) < 3 or pe[2](records[j])):
                        r["v"][f] = None
                        r["flags"].update({f"gap_{f}", f"gap_{f}_within_year_evidence"})
                        break
        pres = [present(i, f) for i in range(n)]
        for i, r in enumerate(records):
            val = r["v"].get(f, None)
            if val is None and upstream_gap(i, f):
                r["v"][f] = None
                continue
            sandwiched = (i > 0 and pres[i - 1]) and (i + 1 < n and pres[i + 1])
            if f in end_gap and i == n - 1 and i > 0 and pres[i - 1]:
                sandwiched = True    # v1.1: stock-like component present last year, absent in the latest one -> gap
            if f in end_gap and TRAILING_RUN_GAP and i > 0 and any(pres[:i]) and \
                    all(records[k]["v"].get(f) in (None, 0.0) and not pres[k] for k in range(i, n)) and val is None:
                sandwiched = True    # v1.1.1: the whole trailing run of absence after the last presence (plan A5.6:
                #                      present in the window -> absence is a gap); v1.1 looked one year back only
            # v1.1.1 within-year evidence: a paired field reported non-zero in the same (offset 0) or the previous
            # (offset -1) record shows the component exists (e.g. operating lease cost without the liability)
            pes = paired.get(f)
            pes = [pes] if isinstance(pes, tuple) else (pes or [])
            within = False
            if val is None:
                for pe in pes:
                    j = i + pe[1]
                    if 0 <= j < n and records[j]["v"].get(pe[0]) not in (None, 0.0) and (len(pe) < 3 or pe[2](records[j])):
                        within = True
                        break
            if val is None and f in (r.get("not_presented") or ()) and not within:
                # v1.1.2: the year's own face statement (full presentation) shows no such line: zero, not a gap
                r["v"][f] = 0.0
                r["prov"][f] = (r["prov"].get(f, "") + " not presented on the face of the year's annual filing -> zero").strip()
                continue
            if val is None:
                if sandwiched or within or not none_to_zero:
                    r["flags"].add(f"gap_{f}")
                    r["v"][f] = None             # explicit gap (an absent key would read as 'not applicable')
                    if within:
                        r["flags"].add(f"gap_{f}_within_year_evidence")
                else:
                    r["v"][f] = 0.0
                    r["prov"][f] = (r["prov"].get(f, "") + " absent (not sandwiched by presence) -> zero").strip()
            elif val == 0.0 and f in zero_is_gap and sandwiched:
                r["v"][f] = None
                r["flags"].add(f"gap_zero_{f}")
    for pf in ("", "open_"):
        if not none_to_zero:
            break
        key = pf + "debt_total"
        if not any(key in r["v"] for r in records):
            continue
        pres = [(r["v"].get(key) or 0.0) > 0 for r in records]
        for i, r in enumerate(records):
            v = r["v"]
            if key not in v or v.get(key) is not None:
                continue
            if r.get("frozen_fields") is not None:
                # v1.1 SEC records: a missing debt total comes from a frozen (presented) structure: stays a gap
                r["flags"].add(f"gap_{key}")
                continue
            ebit = v.get("ebit") or 0.0
            fin = v.get("fin_expense") or 0.0
            material_interest = fin > 0 and fin > abs(ebit) * 0.01
            if material_interest or ((i > 0 and pres[i - 1]) and (i + 1 < len(records) and pres[i + 1])):
                r["flags"].add(f"gap_{key}")
            else:
                v[key] = 0.0
                v[pf + "st_debt"] = 0.0
                r["prov"][key] = "no debt tags, no material interest, not sandwiched by debt -> zero"


# ---------------------------------------------------------------- CVM TTM from a fiscal-quarter ITR
TTM_FLOW_CVM = ("revenue", "cogs", "gross_profit", "ebit", "pretax", "tax", "ni", "ni_parent", "equity_income",
                "fin_expense", "cfo", "capex", "da", "sbc", "dividends_received", "interest_paid", "interest_accrued",
                "fleet_purchases", "fleet_sales", "inventory_change_cash", "bank_income", "bank_interest_expense",
                "provisions", "admin_expense")
TTM_BAL_CVM = ("total_assets", "current_assets", "cash", "st_investments", "current_liabilities", "st_debt", "lt_debt",
               "lt_provisions", "equity_total", "equity_parent", "lease_liab", "ppe_net", "loans")


def cvm_fiscal_quarter(after_fy, end):
    start = after_fy + pd.Timedelta(days=1)
    return next((n for n in (1, 2, 3)
                 if abs((end + pd.Timedelta(days=1) - (start + pd.DateOffset(months=3 * n))).days) <= 7), None)


def cvm_ttm_records(rows_by_year: Dict[int, pd.DataFrame], itr_index: pd.DataFrame, dfp_recs: List[dict],
                    cnpj: str) -> Dict[pd.Timestamp, dict]:
    """FY + current YTD − comparative YTD in the same ITR, never a sum of quarterly balances."""
    out = {}
    filings = _cvm_filings(rows_by_year, itr_index, cnpj, all_scopes=True)
    day = pd.Timedelta(days=1)
    for qe, filing in filings.items():
        fy = max((r for r in dfp_recs if r["fy_end"] < qe), key=lambda r: r["fy_end"], default=None)
        if not fy or pd.isna(fy["fy_start"]):
            continue
        scope = fy["scope"]
        fs, ps = fy["fy_end"] + day, fy["fy_start"]
        if not 358 <= (fs - ps).days <= 372:
            continue
        # Calendar-month quarters, allowing a 52/53-week reporting calendar. The actual
        # reported comparative boundaries must still support the same fiscal-quarter length.
        quarter = cvm_fiscal_quarter(fy["fy_end"], qe)
        if quarter is None:
            continue
        d = filing["rows"][filing["rows"]["SCOPE"] == scope]
        if d.empty:
            continue
        bal = d["STMT"].isin(("BPA", "BPP"))
        current = (d["ORDEM"] == "U") & (d["DT_FIM_EXERC"] == str(qe.date()))
        cur_df = d[current & (bal | (d["DT_INI_EXERC"] == str(fs.date())))]
        pri_df = d[(d["ORDEM"] == "P") & ~bal & (d["DT_INI_EXERC"] == str(ps.date()))]
        ends = {pd.Timestamp(s) for s in pri_df.loc[pri_df["STMT"] == "DRE", "DT_FIM_EXERC"].dropna().unique()}
        comparable = [p for p in ends if abs(((qe - fs) - (p - ps)).days) <= 7 and 358 <= (qe - p).days <= 372]
        if len(comparable) != 1 or not cur_df["STMT"].eq("DRE").any():
            continue
        pe = comparable[0]
        pri_df = pri_df[pri_df["DT_FIM_EXERC"] == str(pe.date())]
        cur, prior = _Rows(cur_df, filing["document"]), _Rows(pri_df, filing["document"])
        tmpl = detect_template(cur)
        if tmpl != fy["template"] or (detect_template(prior) == "bank") != (tmpl == "bank"):
            continue
        op = filings.get(pe)
        opening = None
        if op:
            dp = op["rows"][op["rows"]["SCOPE"] == scope]
            obs = dp[(dp["ORDEM"] == "U") & dp["STMT"].isin(("BPA", "BPP")) & (dp["DT_FIM_EXERC"] == str(pe.date()))]
            if not obs.empty:
                opening = _Rows(obs)
        mapper = map_cvm_bank if tmpl == "bank" else lambda a, b: map_cvm_general(a, b, tmpl)
        vc, pc, flags = mapper(cur, opening)
        vp, pp, _ = mapper(prior, None)
        v, prov = {}, {}
        itr = f"ITR {filing['document']} v{filing['version']} {scope}"
        dfp = f"DFP {fy.get('document', '')} FY {fy['fy_end'].date()}"
        for f in TTM_FLOW_CVM:
            a, b, annual = vc.get(f), vp.get(f), fy["v"].get(f)
            v[f] = a + annual - b if None not in (a, b, annual) else None
            if v[f] is not None:
                prov[f] = (f"Derived BRL: {itr} {fs.date()}..{qe.date()} {pc.get(f)} + {dfp} {fy['prov'].get(f)}"
                           f" - {itr} {ps.date()}..{pe.date()} {pp.get(f)}")
        for f in TTM_BAL_CVM:
            for key in (f, "open_" + f):
                v[key] = vc.get(key)
                if v[key] is not None:
                    source = f"{itr} {qe.date()}" if key == f else f"ITR {op['document']} v{op['version']} {pe.date()}"
                    prov[key] = f"{source} {pc.get(key)}"
        out[qe] = {"source": "CVM", "kind": "ttm", "cnpj": cnpj, "fy_end": qe, "quarter": quarter,
                   "after_fy": fy["fy_end"], "fy_start": pe + day, "days": (qe - pe).days,
                   "currency": "BRL", "template": tmpl, "scope": scope, "document": filing["document"],
                   "version": filing["version"], "filed": filing["filed"], "filed_value": filing["filed_value"],
                   "opening_filed_value": op["filed_value"] if opening is not None else pd.NaT,
                   "v": v, "prov": prov, "flags": set(flags) | {"ttm"}}
    return out


def ttm_existence_cvm(itr_index: pd.DataFrame, cnpj: str) -> Dict[pd.Timestamp, pd.Timestamp]:
    """First receipt of each ITR, independent of whether its YTD or its held version is usable."""
    if itr_index is None or itr_index.empty:
        return {}
    ix = itr_index[itr_index["CNPJ_CIA"] == cnpj]
    return {pd.Timestamp(end): pd.to_datetime(g["DT_RECEB"], errors="coerce").min() for end, g in ix.groupby("DT_REFER")}
