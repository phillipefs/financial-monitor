"""CVM open data (DFP, ITR, FCA, registry, audit reports).

Raw archives live in ``.cache/fundamentals/raw/cvm``. Parsed tables are cached
as pickles in ``.cache/fundamentals/work``. Statement files keep only the
latest version of each filing; the index keeps every version with its receipt
date (``DT_RECEB``), which drives the point-in-time rules.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import pandas as pd
import requests

from .config import RAW_DIR, WORK_DIR

CVM_BASE = "https://dados.cvm.gov.br/dados/CIA_ABERTA"
DFP_DIR = RAW_DIR / "cvm" / "dfp"
ITR_DIR = RAW_DIR / "cvm" / "itr"
FCA_DIR = RAW_DIR / "cvm" / "fca"
CAD_PATH = RAW_DIR / "cvm" / "cad" / "cad_cia_aberta.csv"

STATEMENTS = ("BPA", "BPP", "DRE", "DFC_MI", "DFC_MD")
SCALE = {"MIL": 1000.0, "UNIDADE": 1.0}

# Independent cash-flow observations, in signed BRL thousands, not issuer-specific rules.
# Bind the transcription to the indexed document, scope, YTD, account and amount. A new
# version, a changed value or a different period must supply its own independent evidence.
PAID_INTEREST_NOTES = {
    ("156081", "con", "2025-01-01", "2025-12-31", "6.01.03.04"):
        ("juros pagos/recebidos", -5052396, "CVM DFP 156081, full signed statements p.75, 'Juros pagos' (consolidated); debt roll-forward p.192"),
    ("156081", "con", "2024-01-01", "2024-12-31", "6.01.03.04"):
        ("juros pagos/recebidos", -4335392, "CVM DFP 156081, full signed statements p.75, 'Juros pagos' (consolidated comparative)"),
    ("154939", "con", "2025-01-01", "2025-12-31", "6.01.03.01"):
        ("pagamento de encargos financeiros", -5831609, "CVM DFP 154939, English FY2025 Financial Statements p.51, 'Payment of interests' "
                   "(https://api.mziq.com/mzfilemanager/v2/d/abb77a17-3348-4bc7-849a-154998e06ca3/36110832-f9d7-8eb3-259c-12501882eba1)"),
    ("154939", "con", "2024-01-01", "2024-12-31", "6.01.03.01"):
        ("pagamento de encargos financeiros", -6650869, "CVM DFP 154939, English FY2025 Financial Statements p.51, 'Payment of interests' (consolidated comparative)"),
}


def download(kind: str, year: int, force: bool = False) -> Path:
    """Download one annual archive (dfp/itr/fca) if missing."""
    folder = {"dfp": DFP_DIR, "itr": ITR_DIR, "fca": FCA_DIR}[kind]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}_cia_aberta_{year}.zip"
    if path.exists() and not force:
        return path
    url = f"{CVM_BASE}/DOC/{kind.upper()}/DADOS/{kind}_cia_aberta_{year}.zip"
    resp = requests.get(url, timeout=300)
    resp.raise_for_status()
    path.write_bytes(resp.content)
    return path


def _read_csv(z: zipfile.ZipFile, name: str) -> pd.DataFrame:
    with z.open(name) as fh:
        return pd.read_csv(io.TextIOWrapper(fh, encoding="latin-1"), sep=";", dtype=str,
                           quoting=csv.QUOTE_MINIMAL, on_bad_lines="skip")


def _parse_statement_zip(path: Path, kind: str, year: int) -> Dict[str, pd.DataFrame]:
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    frames: List[pd.DataFrame] = []
    for stmt in STATEMENTS:
        for scope in ("con", "ind"):
            name = f"{kind}_cia_aberta_{stmt}_{scope}_{year}.csv"
            if name not in names:
                continue
            df = _read_csv(z, name)
            if df.empty:
                continue
            keep = ["CNPJ_CIA", "CD_CVM", "VERSAO", "ORDEM_EXERC", "DT_INI_EXERC", "DT_FIM_EXERC",
                    "CD_CONTA", "DS_CONTA", "VL_CONTA", "ESCALA_MOEDA", "ST_CONTA_FIXA", "DT_REFER"]
            for k in keep:
                if k not in df.columns:
                    df[k] = None
            df = df[keep].copy()
            df["STMT"] = stmt
            df["SCOPE"] = scope
            frames.append(df)
    rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if not rows.empty:
        scale = rows["ESCALA_MOEDA"].map(SCALE).fillna(1.0)
        rows["VL"] = pd.to_numeric(rows["VL_CONTA"], errors="coerce") * scale
        rows["ORDEM"] = rows["ORDEM_EXERC"].str.contains("LTIMO", na=False) & ~rows["ORDEM_EXERC"].str.contains("PEN", na=False)
        rows["ORDEM"] = rows["ORDEM"].map({True: "U", False: "P"})
        rows["FIXA"] = rows["ST_CONTA_FIXA"].eq("S")
        rows["FILE_YEAR"] = year
        rows = rows.drop(columns=["VL_CONTA", "ORDEM_EXERC", "ST_CONTA_FIXA", "ESCALA_MOEDA"])
        for col in ("CNPJ_CIA", "CD_CVM", "VERSAO", "STMT", "SCOPE", "ORDEM", "DT_INI_EXERC", "DT_FIM_EXERC", "DT_REFER"):
            rows[col] = rows[col].astype("category")
    index_name = f"{kind}_cia_aberta_{year}.csv"
    index = _read_csv(z, index_name) if index_name in names else pd.DataFrame()
    parecer = pd.DataFrame()
    pname = f"{kind}_cia_aberta_parecer_{year}.csv"
    if pname in names:
        p = _read_csv(z, pname)
        if "TP_RELAT_AUD" in p.columns:
            parecer = p[["CNPJ_CIA", "DT_REFER", "VERSAO", "TP_RELAT_AUD"]].copy()
    return {"rows": rows, "index": index, "parecer": parecer}


def load_year(kind: str, year: int, refresh: bool = False) -> Dict[str, pd.DataFrame]:
    cache = WORK_DIR / f"cvm_{kind}_{year}.pkl"
    if cache.exists() and not refresh:
        return pd.read_pickle(cache)
    path = download(kind, year)
    parsed = _parse_statement_zip(path, kind, year)
    pd.to_pickle(parsed, cache)
    return parsed


def dfp_years() -> List[int]:
    return sorted(int(re.search(r"(\d{4})", p.name).group(1)) for p in DFP_DIR.glob("dfp_cia_aberta_*.zip"))


def load_index_all(kind: str = "dfp") -> pd.DataFrame:
    """All filing versions with receipt dates (one row per company, reference date, version)."""
    frames = []
    years = dfp_years() if kind == "dfp" else sorted(int(re.search(r"(\d{4})", p.name).group(1)) for p in ITR_DIR.glob("*.zip"))
    for y in years:
        idx = load_year(kind, y)["index"]
        if idx is not None and not idx.empty:
            idx = idx.copy()
            idx["FILE_YEAR"] = y
            frames.append(idx)
    out = pd.concat(frames, ignore_index=True)
    out["DT_RECEB"] = pd.to_datetime(out["DT_RECEB"], errors="coerce")
    out["DT_REFER"] = pd.to_datetime(out["DT_REFER"], errors="coerce")
    out["VERSAO"] = pd.to_numeric(out["VERSAO"], errors="coerce")
    return out


def load_parecer_all() -> pd.DataFrame:
    frames = []
    for y in dfp_years():
        p = load_year("dfp", y)["parecer"]
        if p is not None and not p.empty:
            frames.append(p)
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    if not out.empty:
        out = out[out["TP_RELAT_AUD"].notna() & out["TP_RELAT_AUD"].ne("")]
        out["DT_REFER"] = pd.to_datetime(out["DT_REFER"], errors="coerce")
    return out


def load_fca_securities(year: Optional[int] = None) -> pd.DataFrame:
    """Ticker -> CNPJ mapping from the FCA securities file (latest year by default)."""
    years = sorted(int(re.search(r"(\d{4})", p.name).group(1)) for p in FCA_DIR.glob("*.zip"))
    year = year or years[-1]
    z = zipfile.ZipFile(FCA_DIR / f"fca_cia_aberta_{year}.zip")
    name = [n for n in z.namelist() if "valor_mobiliario" in n][0]
    df = _read_csv(z, name)
    df["Codigo_Negociacao"] = df["Codigo_Negociacao"].str.strip().str.upper()
    return df


def load_fca_status_history() -> pd.DataFrame:
    """Issuer situation by FCA reference year (history of RJ / bankruptcy / liquidation)."""
    frames = []
    for p in sorted(FCA_DIR.glob("*.zip")):
        y = int(re.search(r"(\d{4})", p.name).group(1))
        z = zipfile.ZipFile(p)
        names = [n for n in z.namelist() if n.endswith(f"geral_{y}.csv")]
        if not names:
            continue
        g = _read_csv(z, names[0])
        cols = [c for c in ("CNPJ_Companhia", "Data_Referencia", "Situacao_Emissor", "Data_Situacao_Emissor", "Setor_Atividade") if c in g.columns]
        g = g[cols].copy()
        g["FCA_YEAR"] = y
        frames.append(g)
    out = pd.concat(frames, ignore_index=True)
    out["Data_Situacao_Emissor"] = pd.to_datetime(out.get("Data_Situacao_Emissor"), errors="coerce")
    return out


def load_cadastro() -> pd.DataFrame:
    return pd.read_csv(CAD_PATH, sep=";", encoding="latin-1", dtype=str)


DISTRESS_RE = re.compile(r"RECUPERA[ÇC][ÃA]O JUDICIAL|RECUPERA[ÇC][ÃA]O EXTRAJUDICIAL|FAL[ÊE]NCIA|FALIDA|LIQUIDA[ÇC][ÃA]O", re.I)


def load_itr_periods(year: int, refresh: bool = False) -> Dict[str, pd.DataFrame]:
    """All fiscal quarters. Never reuse the legacy September-only derived cache."""
    return load_year("itr", year, refresh)


# Older self-check/backtest callers still use this name.
load_itr_q3 = load_itr_periods


def itr_years() -> List[int]:
    return sorted(int(re.search(r"(\d{4})", p.name).group(1)) for p in ITR_DIR.glob("itr_cia_aberta_*.zip"))


# ------------------------------------------------------------------ v1.1.2: DMPL fixed accounts (equity-settled SBC)
DMPL_CODES = ("5.01", "5.02", "5.03", "5.04", "5.04.03", "5.05", "5.06", "5.07")


def load_dmpl(kind: str, year: int, refresh: bool = False) -> pd.DataFrame:
    """Statement of changes in equity (DMPL), fixed accounts only, total-equity column (consolidated column for
    consolidated statements, parent equity column for individual ones). Cached separately so the statement
    pickles of earlier versions stay untouched."""
    cache = WORK_DIR / f"cvm_{kind}_dmpl_{year}.pkl"
    if cache.exists() and not refresh:
        return pd.read_pickle(cache)
    path = download(kind, year)
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    frames = []
    for scope, col in (("con", "Patrimônio Líquido Consolidado"), ("ind", "Patrimônio Líquido")):
        name = f"{kind}_cia_aberta_DMPL_{scope}_{year}.csv"
        if name not in names:
            continue
        df = _read_csv(z, name)
        if df.empty or "COLUNA_DF" not in df.columns:
            continue
        df = df[(df["COLUNA_DF"].astype(str).str.strip() == col) & df["CD_CONTA"].isin(DMPL_CODES)].copy()
        scale = df["ESCALA_MOEDA"].map(SCALE).fillna(1.0)
        df["VL"] = pd.to_numeric(df["VL_CONTA"], errors="coerce") * scale
        df["ORDEM"] = (df["ORDEM_EXERC"].str.contains("LTIMO", na=False) & ~df["ORDEM_EXERC"].str.contains("PEN", na=False)).map(
            {True: "U", False: "P"})
        df["SCOPE"] = scope
        frames.append(df[["CNPJ_CIA", "VERSAO", "ORDEM", "DT_FIM_EXERC", "SCOPE", "CD_CONTA", "DS_CONTA", "VL"]])
    out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["CNPJ_CIA", "VERSAO", "ORDEM", "DT_FIM_EXERC", "SCOPE", "CD_CONTA", "DS_CONTA", "VL"])
    pd.to_pickle(out, cache)
    return out


def dmpl_sbc(cnpj: str, file_year: int, ordem: str, scope: str, fy_end: str, kind: str = "dfp") -> Optional[dict]:
    """Equity-settled share-based payments recognized in the year (DMPL 5.04.03 'Opções Outorgadas Reconhecidas'),
    used only when the statement reconciles: 5.03 + 5.04 + 5.05 + 5.06 = 5.07 (5.03 = 5.01 + 5.02)."""
    d = load_dmpl(kind, file_year)
    d = d[(d["CNPJ_CIA"] == cnpj) & (d["ORDEM"] == ordem) & (d["SCOPE"] == scope) & (d["DT_FIM_EXERC"].astype(str) == fy_end)]
    if d.empty:
        return None
    ver = pd.to_numeric(d["VERSAO"], errors="coerce").max()
    d = d[pd.to_numeric(d["VERSAO"], errors="coerce") == ver]
    val = {r.CD_CONTA: r.VL for r in d.itertuples()}
    need = ("5.04", "5.04.03", "5.05", "5.06", "5.07")
    if any(val.get(k) is None or pd.isna(val.get(k)) for k in need):
        return None
    start = val.get("5.03")
    if start is None or pd.isna(start):
        if val.get("5.01") is None or pd.isna(val.get("5.01")):
            return None
        start = val["5.01"] + (0.0 if val.get("5.02") is None or pd.isna(val.get("5.02")) else val["5.02"])
    tot = start + val["5.04"] + val["5.05"] + val["5.06"]
    tol = max(1000.0, 0.005 * abs(val["5.07"]))
    if abs(tot - val["5.07"]) > tol or val["5.04.03"] < 0:
        return None
    return {"sbc": float(val["5.04.03"]), "source": f"CVM {kind.upper()} {file_year} DMPL 5.04.03 ({scope}, {ordem}, v{int(ver)})",
            "reconciled": True}
