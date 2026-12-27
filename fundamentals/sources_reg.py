"""Regulatory bank data.

Brazil: BCB IF.data (OData). Prudential conglomerates (type 1) carry capital
(CET1 ratio, the conservation/countercyclical/systemic buffer requirement ACP,
RWA); financial conglomerates (type 2) carry the credit portfolio by risk level
(AA..H), used for the E-H non-performing proxy.

United States: the FFIEC NIC bulk download (FR Y-9C) refuses automated
clients (HTTP 403, verified 26/12/2026). The documented fallback is the Tier 1
ratio tagged in SEC filings, flagged as a substitute; when even that is absent
the bank's capital indicator is a gap.
"""
from __future__ import annotations

import hashlib
import json
from typing import Dict, List, Optional

import requests

from .config import WORK_DIR

IFDATA = "https://olinda.bcb.gov.br/olinda/servico/IFDATA/versao/v1/odata"
CET1_MIN = 0.045  # Basel III minimum common equity Tier 1 (CMN Resolution 4.193 and successors)


def _get(url: str) -> list:
    for attempt in range(4):
        try:
            r = requests.get(url, timeout=180)
            if r.status_code == 200 and r.text.strip().startswith("{"):
                return r.json().get("value", [])
        except requests.RequestException:
            pass
    return []


def cadastro(anomes: int) -> List[dict]:
    path = WORK_DIR / f"ifdata_cad_{anomes}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    rows = _get(f"{IFDATA}/IfDataCadastro(AnoMes=@AnoMes)?@AnoMes={anomes}&$format=json&$top=100000")
    path.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def values(anomes: int, tipo: int, report: str, codes: List[str]) -> List[dict]:
    key = "_".join(sorted(codes))
    # v1.1: deterministic cache key (v1.0 used the salted built-in hash(), so caches were never reused across runs)
    path = WORK_DIR / f"ifdata11_{anomes}_{tipo}_{report}_{hashlib.md5(key.encode()).hexdigest()[:12]}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    out = []
    for code in codes:
        url = (f"{IFDATA}/IfDataValores(AnoMes=@AnoMes,TipoInstituicao=@TipoInstituicao,Relatorio=@Relatorio)"
               f"?@AnoMes={anomes}&@TipoInstituicao={tipo}&@Relatorio='{report}'&$format=json"
               f"&$filter=CodInst%20eq%20'{code}'")
        out.extend(_get(url))
    path.write_text(json.dumps(out), encoding="utf-8")
    return out


def conglomerates_for_root(root: Optional[str], anomes: int, name_hint: Optional[str] = None) -> Dict[str, Optional[str]]:
    """Prudential and financial conglomerate codes for a CNPJ root, with how they were matched.

    match: 'leader' (the root leads the conglomerate), 'member' (the root is an institution of it),
    'name' (only a name match: the measured entity is not shown to be the rated one).

    v1.1.1: ``root`` is None for an entity without a Brazilian CNPJ (foreign holding): only the name is
    searched. v1.1 passed the placeholder root '00000000', which is Banco do Brasil's real CNPJ root, so a
    foreign holding was matched as 'leader' of BB's conglomerate (C0080329)."""
    prud = fin = match = leader = name_found = None
    if root:
        for x in cadastro(anomes):
            if x.get("CnpjInstituicaoLider") == root:
                prud = prud or x.get("CodConglomeradoPrudencial")
                fin = fin or x.get("CodConglomeradoFinanceiro")
                match, leader = "leader", root
        if prud is None:
            for x in cadastro(anomes):
                if x.get("CodInst") == root:
                    prud = prud or x.get("CodConglomeradoPrudencial")
                    fin = fin or x.get("CodConglomeradoFinanceiro")
                    match, leader = "member", x.get("CnpjInstituicaoLider")
    if prud is None and name_hint:
        hits = [x for x in cadastro(anomes) if name_hint.upper() in str(x.get("NomeInstituicao", "")).upper()
                and x.get("CodConglomeradoPrudencial")]
        if len({x.get("CodConglomeradoPrudencial") for x in hits}) == 1:      # unambiguous name match only
            x = hits[0]
            prud, fin = x.get("CodConglomeradoPrudencial"), x.get("CodConglomeradoFinanceiro")
            match, leader, name_found = "name", x.get("CnpjInstituicaoLider"), x.get("NomeInstituicao")
    return {"prudential": prud, "financial": fin, "match": match, "leader_root": leader, "rated_root": root,
            "name_matched": name_found}


def conglomerates_for_root_v10(root: str, anomes: int, name_hint: Optional[str] = None) -> Dict[str, Optional[str]]:
    """Prudential and financial conglomerate codes for a CNPJ root, with how they were matched.

    match: 'leader' (the root leads the conglomerate), 'member' (the root is an institution of it),
    'name' (only a name match: the measured entity is not shown to be the rated one)."""
    prud = fin = match = leader = None
    for x in cadastro(anomes):
        if x.get("CnpjInstituicaoLider") == root:
            prud = prud or x.get("CodConglomeradoPrudencial")
            fin = fin or x.get("CodConglomeradoFinanceiro")
            match, leader = "leader", root
    if prud is None:
        for x in cadastro(anomes):
            if x.get("CodInst") == root:
                prud = prud or x.get("CodConglomeradoPrudencial")
                fin = fin or x.get("CodConglomeradoFinanceiro")
                match, leader = "member", x.get("CnpjInstituicaoLider")
    if prud is None and name_hint:
        for x in cadastro(anomes):
            if name_hint.upper() in str(x.get("NomeInstituicao", "")).upper():
                prud = prud or x.get("CodConglomeradoPrudencial")
                fin = fin or x.get("CodConglomeradoFinanceiro")
                match, leader = "name", x.get("CnpjInstituicaoLider")
    return {"prudential": prud, "financial": fin, "match": match, "leader_root": leader}


def _col(rows: List[dict], startswith: str) -> Optional[float]:
    for x in rows:
        if str(x.get("NomeColuna", "")).strip().startswith(startswith) and x.get("Saldo") is not None:
            return float(x["Saldo"])
    return None


def bank_capital(code: str, anomes: int) -> Optional[dict]:
    rows = values(anomes, 1, "5", [code])
    rows = [x for x in rows if x.get("CodInst") == code]
    if not rows:
        return None
    cet1 = _col(rows, "Índice de Capital Principal")
    tier1 = _col(rows, "Índice de Capital Nível I")
    basel = _col(rows, "Índice de Basileia")
    acp = _col(rows, "Adicional de Capital Principal")
    rwa = _col(rows, "Ativos Ponderados pelo Risco")
    capital_principal = _col(rows, "Capital Principal para Comparação")
    if rwa is None and cet1 and capital_principal:
        rwa = capital_principal / cet1
    req = CET1_MIN + (acp / rwa if (acp is not None and rwa) else 0.0) if cet1 is not None else None
    return {"cet1": cet1, "tier1": tier1, "basel": basel, "acp": acp, "rwa": rwa, "requirement": req,
            "source": f"BCB IF.data {anomes} report 5 {code}", "requirement_basis": "4.5% + ACP/RWA",
            "date": f"{anomes // 100}-{anomes % 100:02d}-{[31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][anomes % 100 - 1]}",
            "entity": f"prudential conglomerate {code} (IF.data type 1)",
            "approach": "BCB Basel III, RWA as reported (credit + market + operational); approach not stated in report 5",
            "regime": "BCB Basel III (Res. CMN 4.955/4.958)"}


def _prev_quarter(am: int) -> int:
    y, m = divmod(am, 100)
    return (y - 1) * 100 + 12 if m == 3 else y * 100 + (m - 3)


def bank_npl(code: str, anomes: int, max_back: int = 12) -> Optional[dict]:
    """E-H share of the domestic portfolio. The risk-level report stopped after the
    Res. CMN 4.966 transition, so the latest quarter with data is used (flagged)."""
    am, rows = anomes, []
    for _ in range(max_back):
        rows = [x for x in values(am, 2, "8", [code]) if x.get("CodInst") == code]
        if rows:
            break
        am = _prev_quarter(am)
    if not rows:
        return None
    lvl = {str(x["NomeColuna"]).strip(): float(x["Saldo"]) for x in rows if x.get("Saldo") is not None}
    dom = sum(lvl.get(k, 0.0) for k in ("AA", "A", "B", "C", "D", "E", "F", "G", "H"))
    bad = sum(lvl.get(k, 0.0) for k in ("E", "F", "G", "H"))
    if dom <= 0:
        return None
    return {"npl_eh": bad / dom, "anomes": am, "stale": am != anomes,
            "source": f"BCB IF.data {am} report 8 {code} (E-H / AA-H)"}


def bank_credit_quality_4966(code: str, anomes: int) -> Optional[dict]:
    """v1.1.1, context only: problem assets and delinquency shares of the prudential conglomerate's portfolio
    (IF.data report 16, published from 2025 under Res. CMN 4.966). Not equivalent to the E-H share of
    Res. 2.682 (report 8, last quarter 2024-12): never scored."""
    rows = [x for x in values(anomes, 1, "16", [code]) if x.get("CodInst") == code]
    if not rows:
        return None
    col = lambda name: next((float(x["Saldo"]) for x in rows if str(x.get("NomeColuna", "")).strip().startswith(name)
                             and x.get("Saldo") is not None), None)
    total, prob, delinq = col("Total Geral"), col("Ativos problem"), col("Inadimpl")
    if not total:
        return None
    return {"problem_assets_share": (prob / total) if prob is not None else None,
            "delinquency_share": (delinq / total) if delinq is not None else None, "anomes": anomes,
            "source": f"BCB IF.data {anomes} report 16 {code} (Res. CMN 4.966; context only, not equivalent to E-H)"}


def bank_problem_assets(code: str, anomes: int) -> Optional[dict]:
    """v1.2 P2: Res. CMN 4.966 problem-asset share of the domestic portfolio of the prudential conglomerate
    (IF.data report 16): Ativos problematicos / (Total Geral - Total Exterior)."""
    rows = [x for x in values(anomes, 1, "16", [code]) if x.get("CodInst") == code]
    col = lambda name: next((float(x["Saldo"]) for x in rows if str(x.get("NomeColuna", "")).strip().startswith(name)
                             and x.get("Saldo") is not None), None)
    tg, te, pa = col("Total Geral"), col("Total Exterior"), col("Ativos problem")
    if not tg or pa is None:
        return None
    dom = tg - (te or 0.0)
    if dom <= 0:
        return None
    return {"problem_assets_share": pa / dom, "anomes": anomes, "problem_assets": pa, "domestic_portfolio": dom,
            "source": f"BCB IF.data {anomes} report 16 {code}: Ativos problematicos / (Total Geral - Total Exterior)"}


# ------------------------------------------------------------------ v1.1: FDIC (context only)
FDIC = "https://api.fdic.gov/banks"


def fdic_subsidiaries_cet1(holding_name: str) -> List[dict]:
    """CET1 of FDIC-insured subsidiaries of a holding (context only: never the holding's capital)."""
    path = WORK_DIR / f"fdic_{hashlib.md5(holding_name.upper().encode()).hexdigest()[:12]}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    out = []
    try:
        q = requests.get(f"{FDIC}/institutions", params={"filters": f'NAMEHCR:"{holding_name.upper()}" AND ACTIVE:1',
                                                          "fields": "CERT,NAME,NAMEHCR,ASSET", "limit": 20}, timeout=60).json()
        for d in q.get("data", []):
            cert = d["data"]["CERT"]
            f = requests.get(f"{FDIC}/financials", params={"filters": f"CERT:{cert}", "fields": "CERT,REPDTE,IDT1CER,ASSET",
                                                            "sort_by": "REPDTE", "sort_order": "DESC", "limit": 1}, timeout=60).json()
            for x in f.get("data", []):
                out.append({"cert": cert, "name": d["data"]["NAME"], "repdte": x["data"].get("REPDTE"),
                            "cet1": (x["data"].get("IDT1CER") or 0) / 100.0, "assets_thousand": x["data"].get("ASSET"),
                            "requirement_bank_level": 0.07, "source": "FDIC BankFind (insured subsidiary; context only)"})
    except Exception:
        out = []
    path.write_text(json.dumps(out), encoding="utf-8")
    return out
