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

import numpy as np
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
INTPAID_RE = re.compile(r"juros pagos|pagamento[s]? de juros|juros (de|sobre) (empr|financ|deb|arrend|capta)|encargos financeiros pagos|juros .*pagos", re.I)
INTPAID_EXCL = re.compile(r"capital pr[óo]prio|dividendo|jcp|receb", re.I)
LEASE_RE = re.compile(r"arrendament|leasing|direito de uso", re.I)
# ---- pipeline 1.1 (v1.1 plan sections 4 and 6.5)
INTACCR_RE = re.compile(r"juros.{0,60}(empr[ée]stimo|financiament|deb[êe]nture|d[íi]vida|arrendament|capta|t[íi]tulos|bonds|notes|cr[ée]dito)|encargos financeiros.{0,30}(empr|financ|deb|d[íi]vida)|despesas? de juros", re.I)
INTACCR_EXCL = re.compile(r"pago|pagamento|capital pr[óo]prio|jcp|dividendo|aplica[çc]|receita|rendimento|\bativos?\b|m[úu]tuo.{0,20}(concedido|receb)|varia[çc][ãa]o cambial(?!.*juros)", re.I)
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

    def __init__(self, df: pd.DataFrame):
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
    s_op, c_op = _sum_matching(op_all, INTPAID_RE, INTPAID_EXCL, sign=-1)
    s_fin, c_fin = _sum_matching(fin_kids, INTPAID_RE, INTPAID_EXCL, sign=-1) if ok_fin else (0.0, [])
    put("interest_paid", -(s_op + s_fin) if (c_op or c_fin) else None, f"{dfc} " + ",".join(c_op + c_fin))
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
ECL_RE_V112 = (r"perdas? (de cr[ée]dito )?esperadas?.{0,60}cr[ée]dito|perdas? esperadas? (decorrentes|associadas)|"
               r"provis[ãa]o (ao|para o) valor recuper[áa]vel de ativos financeiros")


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
    prov_exp, c = cur.find("DRE", r"cr[ée]dito.{0,40}(liquida|esperada)|perda.{0,30}cr[ée]dito|provis[ãa]o para cr[ée]dito|pcld|perdas esperadas", prefix="3.02")
    if prov_exp is None:
        prov_exp, c = cur.find("DRE", r"cr[ée]dito.{0,40}(liquida|esperada)|perda.{0,30}cr[ée]dito|provis[ãa]o para cr[ée]dito|pcld", prefix="3.")
    if prov_exp is None and COVERAGE_V112:
        # v1.1.2: IFRS 9 template wording ('Perdas esperadas decorrentes/associadas ao risco de crédito'), same concept
        prov_exp, c = cur.find("DRE", ECL_RE_V112, prefix="3.")
        if prov_exp is not None:
            flags.add("provisions_ifrs9_wording")
    put("provisions", abs(prov_exp) if prov_exp is not None else None, f"DRE {c}")
    if COVERAGE_V112 and v.get("bank_interest_expense") is None and prov_exp is not None and (c or "").startswith("3.01"):
        tot302, _ = cur.get("DRE", "3.02")
        if tot302 is not None and abs(tot302) < 1.0:
            # v1.1.2: net presentation (IFRS): intermediation result already net of funding costs (3.02 reported as
            # zero) and the credit-loss line inside 3.01; income before provisions = 3.01 + |credit losses|
            v["bank_interest_expense"] = 0.0
            prov["bank_interest_expense"] = "DRE 3.02 reported as zero (net presentation)"
            if v.get("bank_income") is not None:
                v["bank_income"] = v["bank_income"] + abs(prov_exp)
                prov["bank_income"] = f"DRE 3.01 + |{c}| (net presentation, before credit losses)"
            flags.add("bank_net_presentation")
    # Other credit-loss lines in 3.02 (e.g. other financial assets): net them in
    other_prov, c_other = cur.find("DRE", r"perda.{0,30}cr[ée]dito esperada com demais|demais ativos financeiros", prefix="3.02")
    if other_prov is not None and v.get("provisions") is not None:
        v["provisions"] = max(0.0, v["provisions"] - other_prov) if other_prov > 0 else v["provisions"] + abs(other_prov)
        prov["provisions"] += f" net {c_other}"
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


def cvm_company_records(rows_by_file: Dict[int, pd.DataFrame], index: pd.DataFrame, track: str = "pit") -> List[dict]:
    """Build FY records for one CNPJ.

    rows_by_file: {file_year: rows of this CNPJ in that DFP file}.
    track 'pit': FY t values as reported in its own filing (DFP t, latest version);
    track 'rev': FY t values as restated in the next filing (DFP t+1 comparatives) when available.
    """
    records: List[dict] = []
    years = sorted(rows_by_file)
    for y in years:
        df = rows_by_file[y]
        if df is None or df.empty:
            continue
        def _active(scope_):
            # a scope is used when its statements carry any non-zero value (TIM files zeroed
            # consolidated statements); not tied to a single account, so removing one account
            # never switches the scope (G2)
            x = df[(df["SCOPE"].astype(str) == scope_) & (df["ORDEM"].astype(str) == "U")]["VL"]
            return bool((x.fillna(0.0).abs() > 0).any())
        scope = "con" if _active("con") else ("ind" if _active("ind") else "con")
        d = df[df["SCOPE"].astype(str) == scope]
        cur_df = d[d["ORDEM"].astype(str) == "U"]
        open_df = d[d["ORDEM"].astype(str) == "P"]
        src_year = y
        if track == "rev" and (y + 1) in rows_by_file and rows_by_file[y + 1] is not None:
            nxt = rows_by_file[y + 1]
            nscope = scope
            nd = nxt[(nxt["SCOPE"].astype(str) == nscope) & (nxt["ORDEM"].astype(str) == "P")]
            # Restated comparatives cover flows and the closing balance; keep the
            # opening balance from the year's own filing (its latest restatement is in DFP y).
            if not nd.empty and nd["DT_FIM_EXERC"].astype(str).max() == cur_df["DT_FIM_EXERC"].astype(str).max():
                cur_df = nd
                src_year = y + 1
        if cur_df.empty:
            continue
        dre = cur_df[cur_df["STMT"].astype(str) == "DRE"]
        fy_end = pd.to_datetime(cur_df["DT_FIM_EXERC"].astype(str).max(), errors="coerce")
        fy_start = pd.to_datetime(dre["DT_INI_EXERC"].astype(str).min(), errors="coerce") if not dre.empty else pd.NaT
        days = (fy_end - fy_start).days + 1 if pd.notna(fy_start) and pd.notna(fy_end) else None
        cur = _Rows(cur_df)
        opening = _Rows(open_df) if not open_df.empty else None
        template = detect_template(cur)
        if template == "bank":
            v, prov, flags = map_cvm_bank(cur, opening)
        else:
            v, prov, flags = map_cvm_general(cur, opening, template)
        # Filing dates (index): first version receipt = availability; version present = value date
        cnpj = str(df["CNPJ_CIA"].iloc[0])
        idx = index[(index["CNPJ_CIA"] == cnpj) & (index["FILE_YEAR"] == y)] if index is not None else pd.DataFrame()
        ver_present = pd.to_numeric(df["VERSAO"].astype(str), errors="coerce").max()
        filed_first = idx["DT_RECEB"].min() if not idx.empty else pd.NaT
        filed_value = idx.loc[idx["VERSAO"] == ver_present, "DT_RECEB"].min() if not idx.empty else pd.NaT
        if pd.isna(filed_value):
            filed_value = idx["DT_RECEB"].max() if not idx.empty else pd.NaT
        n_versions = int(idx["VERSAO"].nunique()) if not idx.empty else 1
        if scope == "ind":
            flags.add("individual_statements")
        records.append({
            "source": "CVM", "cnpj": cnpj, "fy_end": fy_end, "fy_start": fy_start, "days": days,
            "currency": "BRL", "template": template, "scope": scope, "file_year": y, "value_file_year": src_year,
            "filed": filed_first, "filed_value": filed_value, "n_versions": n_versions,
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


class _FactIndex:
    """Facts of one company in one currency, indexed by (tag, end) for O(1) picks."""

    def __init__(self, facts: dict, unit: str):
        self.facts = facts
        self.unit = unit
        self._idx: Dict[Tuple[str, str], Dict[str, list]] = {}

    def _index(self, tax: str, tag: str) -> Dict[str, list]:
        key = (tax, tag)
        if key not in self._idx:
            units = self.facts.get(tax, {}).get(tag, {}).get("units", {})
            vals = units.get(self.unit)
            if vals is None:
                vals = units.get("pure", [])
            d: Dict[str, list] = defaultdict(list)
            for x in vals:
                d[x.get("end")].append(x)
            self._idx[key] = d
        return self._idx[key]

    def vals(self, tax: str, tag: str) -> Iterable[dict]:
        for lst in self._index(tax, tag).values():
            yield from lst

    def pick(self, tax, tag, end, start=None, track="pit"):
        cands = []
        for x in self._index(tax, tag).get(end, ()):
            s = x.get("start")
            if start is not None:
                if s is None or abs((pd.Timestamp(s) - pd.Timestamp(start)).days) > 10:
                    continue
            elif s is not None:
                continue
            cands.append(x)
        if not cands:
            return None
        cands.sort(key=lambda x: x.get("filed", ""))
        x = cands[0] if track == "pit" else cands[-1]
        return float(x["val"]), x.get("filed"), x.get("form")


def sec_annual_periods(idx: _FactIndex) -> Dict[str, Tuple[str, str]]:
    periods: Dict[str, Counter] = defaultdict(Counter)
    filed: Dict[str, str] = {}
    for tax, tag in KEY_FLOW_TAGS:
        for x in idx.vals(tax, tag):
            if x.get("form") not in ANNUAL_FORMS or not x.get("start"):
                continue
            d = _days(x["start"], x["end"])
            if 350 <= d <= 380:
                periods[x["end"]][x["start"]] += 1
                f = x.get("filed")
                if f and (x["end"] not in filed or f < filed[x["end"]]):
                    filed[x["end"]] = f
    out = {end: (starts.most_common(1)[0][0], filed.get(end)) for end, starts in periods.items()}
    # 52/53-week calendars sometimes tag the same fiscal year with end dates days apart:
    # keep one end per fiscal year (the one with more facts).
    kept: Dict[str, Tuple[str, str]] = {}
    last = None
    for end in sorted(out):
        if last is not None and (pd.Timestamp(end) - pd.Timestamp(last)).days < 45:
            if sum(periods[end].values()) > sum(periods[last].values()):
                del kept[last]
                kept[end] = out[end]
                last = end
            continue
        kept[end] = out[end]
        last = end
    return kept


def _rank_tags(idx: _FactIndex, tags, periods, duration: bool):
    cover = []
    for i, (tax, tag) in enumerate(tags):
        n = sum(1 for end, (start, _) in periods.items()
                if idx.pick(tax, tag, end, start if duration else None, track="rev") is not None)
        if n:
            cover.append((-n, i, tax, tag))
    cover.sort()
    return [(tax, tag) for _, _, tax, tag in cover]


DURATION_FIELDS = {"revenue", "cogs", "gross_profit", "ebit", "fin_expense", "interest_paid", "pretax", "tax", "ni",
                   "ni_parent", "equity_income", "cfo", "cfi", "cff", "provisions", "bank_net_revenue",
                   "noninterest_expense", "premiums_earned", "claims", "acquisition_costs", "other_underwriting",
                   "equity_fv_gains"}
ABS_FIELDS = {"capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received"}


def sec_company_records(facts_json: dict, track: str = "pit") -> List[dict]:
    """FY records from company facts.

    PIT: each field takes the earliest-filed fact among all candidate tags (the
    value as first reported; later restatements and re-tagging are ignored).
    REV: the coverage-ranked tag's latest-filed fact (restated view).
    ``vf`` keeps the filing date of every value for as-of filtering.
    """
    facts = facts_json.get("facts", {})
    unit = _choose_currency(facts)
    if unit is None:
        return []
    idx = _FactIndex(facts, unit)
    periods = sec_annual_periods(idx)
    if not periods:
        return []
    ranked = {f: _rank_tags(idx, tags, periods, f in DURATION_FIELDS) for f, tags in TAGS.items()}
    taxonomies = {tax for tax in (US, IF) if tax in facts}
    records = []
    prev_end = None
    for end in sorted(periods):
        start, filed_first = periods[end]
        v, vf, prov, flags = {}, {}, {}, set()

        def choose(cands, at, st, dur):
            hits = []
            for rank, (tax, tag) in enumerate(cands):
                h = idx.pick(tax, tag, at, st if dur else None, track=track)
                if h is not None:
                    hits.append((h[1] or "9999", rank, tax, tag, h))
                    if track == "rev":
                        break
            if not hits:
                return None
            hits.sort(key=lambda t: (t[0], t[1]) if track == "pit" else (t[1],))
            _, _, tax, tag, h = hits[0]
            return h[0], h[1], f"{tax}:{tag} ({h[2]} {h[1]})"

        def take(field, at=end, st=start, prefix=""):
            dur = field in DURATION_FIELDS
            hit = choose(ranked.get(field, []), at, st, dur)
            if hit is None:
                v[prefix + field] = None
            else:
                v[prefix + field], vf[prefix + field], prov[prefix + field] = hit

        for f in TAGS:
            take(f)
        if v.get("fin_expense") is not None:
            v["fin_expense"] = abs(v["fin_expense"])
        if v.get("provisions") is not None:
            v["provisions"] = abs(v["provisions"])
        if v.get("gross_profit") is None and v.get("revenue") is not None and v.get("cogs") is not None:
            v["gross_profit"] = v["revenue"] - v["cogs"]
            vf["gross_profit"] = max(vf.get("revenue", ""), vf.get("cogs", ""))
            prov["gross_profit"] = "derived revenue - cogs"
        if v.get("pretax") is None:
            dom = idx.pick(US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic", end, start, track=track)
            forn = idx.pick(US, "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign", end, start, track=track)
            if dom is not None and forn is not None:
                v["pretax"] = dom[0] + forn[0]
                vf["pretax"] = max(dom[1] or "", forn[1] or "")
                prov["pretax"] = "us-gaap: BeforeIncomeTaxes Domestic + Foreign"
            else:
                cont = idx.pick(US, "IncomeLossFromContinuingOperations", end, start, track=track)
                if cont is not None and v.get("tax") is not None:
                    v["pretax"] = cont[0] + v["tax"]
                    vf["pretax"] = max(cont[1] or "", vf.get("tax", "") or "")
                    prov["pretax"] = "derived IncomeLossFromContinuingOperations + IncomeTaxExpenseBenefit"
        if v.get("fin_expense") is None:
            net = choose([(US, "InterestIncomeExpenseNonoperatingNet"), (US, "InterestIncomeExpenseNet")], end, start, True)
            if net is not None and net[0] < 0:
                v["fin_expense"], vf["fin_expense"] = -net[0], net[1]
                prov["fin_expense"] = net[2] + " (net interest expense, approximation of gross)"
                flags.add("interest_net_proxy")
        if v.get("pretax") is None and v.get("ni") is not None and v.get("tax") is not None:
            v["pretax"] = v["ni"] + v["tax"]
            vf["pretax"] = max(vf.get("ni", "") or "", vf.get("tax", "") or "")
            prov["pretax"] = "derived net income + income tax (assumes no discontinued operations)"
            flags.add("pretax_derived")
        if v.get("ebit") is None and v.get("pretax") is not None and v.get("fin_expense") is not None:
            v["ebit"] = v["pretax"] + v["fin_expense"] - (v.get("equity_income") or 0.0)
            vf["ebit"] = max(vf.get("pretax", ""), vf.get("fin_expense", ""))
            prov["ebit"] = "derived pretax + interest expense - equity income"
            flags.add("ebit_derived")

        def sum_tags(field, at=end, st=start, dur=True):
            sgn = abs if field in ABS_FIELDS else (lambda z: z)
            agg = choose(ALT_AGGREGATES.get(field, []), at, st, dur)
            if agg is not None:
                return sgn(agg[0]), agg[1], agg[2]
            total, found, fdates = 0.0, [], []
            for tax, tag in SUM_TAGS[field]:
                h = idx.pick(tax, tag, at, st if dur else None, track=track)
                if h is not None:
                    total += sgn(h[0])
                    found.append(f"{tax}:{tag}")
                    fdates.append(h[1] or "")
            if not found:
                return None, None, None
            return total, max(fdates), "+".join(found)

        for f in ("capex", "sbc", "issuance", "buybacks", "dividends_paid", "dividends_received"):
            v[f], vf[f], src = sum_tags(f)
            if src:
                prov[f] = src
        # Short-term investments: first available tag (the candidate concepts overlap; summing double counts)
        hit = choose(SUM_TAGS["st_investments"], end, None, False)
        v["st_investments"], vf["st_investments"] = (hit[0], hit[1]) if hit else (None, None)
        if hit:
            prov["st_investments"] = hit[2]
        v["lt_provisions"], vf["lt_provisions"], src = sum_tags("lt_provisions", dur=False)
        if src:
            prov["lt_provisions"] = src
        hit = choose(DA_TAGS, end, start, True)
        if hit is None:
            for parts in DA_PARTS:
                hs = [idx.pick(t, g, end, start, track=track) for t, g in parts]
                if any(h is not None for h in hs):
                    hit = (sum(abs(h[0]) for h in hs if h is not None), max(h[1] or "" for h in hs if h is not None),
                           "+".join(g for (t, g), h in zip(parts, hs) if h is not None))
                    break
        v["da"], vf["da"] = (abs(hit[0]), hit[1]) if hit else (None, None)
        if hit:
            prov["da"] = hit[2]

        def debt_at(at):
            hit = choose(DEBT_TOTAL_INCL_LEASE, at, None, False)
            if hit is not None:
                return hit[0], None, hit[1], hit[2], True
            st = choose(DEBT_ST, at, None, False)
            if st is None:
                parts = [(g, idx.pick(t, g, at, None, track=track)) for t, g in DEBT_ST_PARTS]
                found = [(g, h) for g, h in parts if h is not None]
                if found:
                    st = (sum(h[0] for _, h in found), max(h[1] or "" for _, h in found), "+".join(g for g, _ in found))
            lt = choose(DEBT_LT, at, None, False)
            if lt is None:
                h = idx.pick(US, "LongTermDebt", at, None, track=track)
                if h is not None:
                    c = idx.pick(US, "LongTermDebtCurrent", at, None, track=track)
                    lt = (h[0] - (c[0] if c else 0.0), h[1], "us-gaap:LongTermDebt - LongTermDebtCurrent")
            if st is None and lt is None:
                h = idx.pick(US, "DebtInstrumentCarryingAmount", at, None, track=track)
                if h is not None:
                    return h[0], None, h[1], "us-gaap:DebtInstrumentCarryingAmount (total)", False
                return None, None, None, None, False
            incl_lease = bool(lt and "CapitalLease" in lt[2])
            fdate = max((st[1] if st else "") or "", (lt[1] if lt else "") or "")
            return ((st[0] if st else 0.0) + (lt[0] if lt else 0.0), (st[0] if st else 0.0), fdate,
                    f"{st[2] if st else '-'} | {lt[2] if lt else '-'}", incl_lease)

        def lease_at(at):
            hit = choose(LEASE_IF_TOTAL, at, None, False)
            if hit is not None:
                return hit[0], hit[1], hit[2]
            parts = [(g, idx.pick(t, g, at, None, track=track)) for t, g in (LEASE_IF if IF in taxonomies else LEASE_US)]
            found = [(g, h) for g, h in parts if h is not None]
            if found:
                return sum(h[0] for _, h in found), max(h[1] or "" for _, h in found), "+".join(g for g, _ in found)
            return None, None, None

        for at, pf in ((end, ""), (prev_end, "open_")):
            if at is None:
                continue
            total, st_debt, fdate, src, incl = debt_at(at)
            v[pf + "debt_total"], vf[pf + "debt_total"] = total, fdate
            v[pf + "st_debt"] = st_debt
            if src:
                prov[pf + "debt_total"] = src
            if incl:
                v[pf + "lease_liab"], prov[pf + "lease_liab"] = 0.0, "included in debt"
            else:
                v[pf + "lease_liab"], vf[pf + "lease_liab"], src = lease_at(at)
                if src:
                    prov[pf + "lease_liab"] = src
            if pf:
                for f in ("total_assets", "current_assets", "cash", "current_liabilities", "equity_total",
                          "equity_parent", "ppe_net", "loans"):
                    take(f, at=at, prefix=pf)
                hit = choose(SUM_TAGS["st_investments"], at, None, False)
                v[pf + "st_investments"], vf[pf + "st_investments"] = (hit[0], hit[1]) if hit else (None, None)
                v[pf + "lt_provisions"], vf[pf + "lt_provisions"], _ = sum_tags("lt_provisions", at=at, dur=False)
        records.append({
            "source": "SEC", "fy_end": pd.Timestamp(end), "fy_start": pd.Timestamp(start),
            "days": _days(start, end), "currency": unit, "template": "general",
            "taxonomy": "ifrs-full" if any("ifrs-full:" in p for p in prov.values()) else "us-gaap",
            "filed": pd.Timestamp(filed_first) if filed_first else pd.NaT, "filed_value": None,
            "v": v, "vf": vf, "prov": prov, "flags": flags,
        })
        prev_end = end
    deduped: List[dict] = []
    for r in records:
        if deduped and (r["fy_end"] - deduped[-1]["fy_end"]).days < 45:
            nn = lambda x: sum(val is not None for val in x["v"].values())
            if nn(r) >= nn(deduped[-1]):
                deduped[-1] = r
            continue
        deduped.append(r)
    return deduped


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


# ---------------------------------------------------------------- v1.1: CVM TTM from the Q3 ITR
TTM_FLOW_CVM = ("revenue", "cogs", "gross_profit", "ebit", "pretax", "tax", "ni", "ni_parent", "equity_income",
                "fin_expense", "cfo", "capex", "da", "sbc", "dividends_received", "interest_paid", "interest_accrued",
                "fleet_purchases", "fleet_sales", "inventory_change_cash", "bank_income", "bank_interest_expense",
                "provisions", "admin_expense")
TTM_BAL_CVM = ("total_assets", "current_assets", "cash", "st_investments", "current_liabilities", "st_debt", "lt_debt",
               "lt_provisions", "equity_total", "equity_parent", "lease_liab", "ppe_net", "loans")


def cvm_ttm_records(q3_rows_by_year: Dict[int, pd.DataFrame], itr_index: pd.DataFrame, dfp_recs: List[dict],
                    cnpj: str) -> Dict[int, dict]:
    """TTM record per year Y (quarter end 30/09/Y): YTD(Q3,Y) + FY(Y-1) - YTD(Q3,Y-1), balances at 30/09/Y and
    30/09/Y-1. 'filed' = first receipt of the Q3 ITR (existence); 'filed_value' = receipt of the version held."""
    out: Dict[int, dict] = {}
    by_fy = {r["fy_end"].year: r for r in dfp_recs if pd.notna(r["fy_end"])}
    idx = itr_index[itr_index["CNPJ_CIA"] == cnpj] if itr_index is not None and not itr_index.empty else pd.DataFrame()
    for Y, df in q3_rows_by_year.items():
        if df is None or df.empty:
            continue
        qe = pd.Timestamp(f"{Y}-09-30")
        cands = [r for r in dfp_recs if pd.notna(r["fy_end"]) and r["fy_end"] < qe and (qe - r["fy_end"]).days < 366]
        if not cands:
            continue
        prev_fy = max(cands, key=lambda r: r["fy_end"])
        scope = prev_fy.get("scope", "con")
        d = df[df["SCOPE"].astype(str) == scope]
        if d.empty:
            continue
        fs = prev_fy["fy_end"] + pd.Timedelta(days=1)
        fy_start, q_end = fs.strftime("%Y-%m-%d"), f"{Y}-09-30"
        pstart, pend = (fs - pd.DateOffset(years=1)).strftime("%Y-%m-%d"), f"{Y - 1}-09-30"
        ini, fim = d["DT_INI_EXERC"].astype(str), d["DT_FIM_EXERC"].astype(str)
        is_bal = d["STMT"].astype(str).isin(["BPA", "BPP"])
        cur_df = d[(~is_bal & (ini == fy_start) & (fim == q_end)) | (is_bal & (fim == q_end))]
        pri_df = d[(~is_bal & (ini == pstart) & (fim == pend))]
        if cur_df.empty:
            continue
        open_df = None
        dprev = q3_rows_by_year.get(Y - 1)
        if dprev is not None and not dprev.empty:
            dp = dprev[dprev["SCOPE"].astype(str) == scope]
            open_df = dp[dp["STMT"].astype(str).isin(["BPA", "BPP"]) & (dp["DT_FIM_EXERC"].astype(str) == pend)]
        cur = _Rows(cur_df)
        opening = _Rows(open_df) if open_df is not None and not open_df.empty else None
        tmpl = detect_template(cur)
        mapper = (lambda a, b: map_cvm_bank(a, b)) if tmpl == "bank" else (lambda a, b: map_cvm_general(a, b, tmpl))
        vc, prov, flags = mapper(cur, opening)
        vp = mapper(_Rows(pri_df), None)[0] if not pri_df.empty else {}
        v = {}
        for f in TTM_FLOW_CVM:
            a, b, fy = vc.get(f), vp.get(f), prev_fy["v"].get(f)
            v[f] = (a + fy - b) if (a is not None and b is not None and fy is not None) else None
        for f in TTM_BAL_CVM:
            v[f] = vc.get(f)
            if ("open_" + f) in vc:
                v["open_" + f] = vc.get("open_" + f)
        ix = idx[idx["DT_REFER"] == pd.Timestamp(q_end)] if not idx.empty else pd.DataFrame()
        ver_present = pd.to_numeric(df["VERSAO"].astype(str), errors="coerce").max()
        filed_first = ix["DT_RECEB"].min() if not ix.empty else pd.NaT
        filed_value = ix.loc[ix["VERSAO"] == ver_present, "DT_RECEB"].min() if not ix.empty else pd.NaT
        out[Y] = {"source": "CVM", "kind": "ttm", "cnpj": cnpj, "fy_end": pd.Timestamp(q_end),
                  "after_fy": prev_fy["fy_end"], "fy_start": pd.Timestamp(q_end) - pd.DateOffset(years=1), "days": 365,
                  "currency": "BRL", "template": tmpl, "scope": scope, "filed": filed_first,
                  "filed_value": filed_value if pd.notna(filed_value) else filed_first,
                  "v": v, "prov": {k: f"TTM {k}: ITR Q3 YTD {Y} + DFP {Y-1} - ITR Q3 YTD {Y-1}" for k in TTM_FLOW_CVM if v.get(k) is not None},
                  "flags": set(flags) | {"ttm"}}
    return out


def ttm_existence_cvm(itr_index: pd.DataFrame, cnpj: str) -> Dict[int, pd.Timestamp]:
    """First receipt date of each year's Q3 ITR (the filing index decides whether TTM is required)."""
    if itr_index is None or itr_index.empty:
        return {}
    ix = itr_index[(itr_index["CNPJ_CIA"] == cnpj) & (itr_index["DT_REFER"].dt.month == 9)]
    return {int(y): g["DT_RECEB"].min() for y, g in ix.groupby(ix["DT_REFER"].dt.year)}
