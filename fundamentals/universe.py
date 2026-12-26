"""Dashboard universe, read from ``finance_stocks.py`` without importing it.

Importing ``finance_stocks`` would pull in yfinance (a price library); the
methodology must stay price-independent, so the ``assets`` literal is parsed
with :mod:`ast` instead.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .config import REPO_DIR, load_spec

NOT_COMPANY_SECTORS = {"Indices", "Cripto", "ETF", "Commodities", "Moeda"}
CYCLICAL_INDUSTRIES = {"Materials", "Energy", "Agribusiness"}


def load_assets() -> List[dict]:
    src = (REPO_DIR / "finance_stocks.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "assets" for t in node.targets):
            return ast.literal_eval(node.value)
    raise RuntimeError("assets list not found in finance_stocks.py")


@dataclass
class Company:
    ticker: str
    name: str
    market: str                 # "BR" or "US"
    industry: str
    model: str                  # general | utility | bank | insurer | insurance_holding | holding_lookthrough | na | not_company
    variant: Optional[str] = None
    cyclical: bool = False
    no_cogs: bool = False
    lookthrough: Optional[str] = None
    na_reason: Optional[str] = None
    cik: Optional[int] = None
    cnpj: Optional[str] = None
    share_class_group: Optional[str] = None
    notes: List[str] = field(default_factory=list)


def dashboard_universe() -> List[Company]:
    ov = load_spec("overrides.json")
    tick_ov: Dict[str, dict] = ov.get("tickers", {})
    out: List[Company] = []
    for a in load_assets():
        t = a["ticker"]
        setor = a.get("setor", "")
        ind = a.get("industria", "")
        o = tick_ov.get(t, {})
        if setor in NOT_COMPANY_SECTORS:
            out.append(Company(t, a.get("name", t), "-", setor, "not_company"))
            continue
        market = "BR" if setor == "Brasil" else "US"
        model = o.get("model")
        if model is None:
            model = "utility" if ind == "Utilities" else "general"
        c = Company(
            ticker=t, name=a.get("name", t), market=market, industry=ind, model=model,
            variant=o.get("variant"),
            cyclical=bool(o.get("cyclical", ind in CYCLICAL_INDUSTRIES)),
            no_cogs=bool(o.get("no_cogs", False)),
            lookthrough=o.get("lookthrough"),
            na_reason=o.get("na_reason"),
            cik=o.get("cik"), cnpj=o.get("cnpj"),
            share_class_group=o.get("share_class_group"),
        )
        out.append(c)
    return out
