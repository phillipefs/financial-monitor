"""Distributions of listed real estate funds (FIIs) from B3's FNET notices.

B3's corporate-action ledger holds no fund distributions, and Yahoo lists them only from March 2022: before
that, Yahoo's adjusted close of a fund is its price alone. Each fund files a structured "Rendimentos e
Amortizações" notice on FNET, B3's fund disclosure system, with the value per quota and the record date
(``DataBase``, the last session with the right). ``fund_distributions.json`` keeps those notices per fund. A
fund's drawdown history is Yahoo's raw close adjusted by them, and by Yahoo's own dividends after the last
notice; it starts in the week of the first notice.

    python -m br_history.funds fetch [TICKER ...]
    python -m br_history.funds check [TICKER ...]

``fetch`` refreshes the notices of the registered funds (documents are cached in .cache/fnet) and rewrites the
file. ``check`` compares them with the exchange's cash ex-date marks, with B3's list of each fund's
distributions (about the last twelve months) and with Yahoo's dividends, and gives the start: the week
after which every cash mark of the first year has a notice.
"""

import argparse
import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
FUNDS_FILE = ROOT / "br_history" / "fund_distributions.json"
CACHE = ROOT / ".cache" / "fnet"
SEARCH = "https://fnet.bmfbovespa.com.br/fnet/publico/pesquisarGerenciadorDocumentosDados"
DOWNLOAD = "https://fnet.bmfbovespa.com.br/fnet/publico/downloadDocumento?id={}"
B3_FUNDS = "https://sistemaswebb3-listados.b3.com.br/fundsProxy/fundsCall/GetListedSupplementFunds/"
# Category 14 (Aviso aos Cotistas - Estruturado), type 41 (Rendimentos e Amortizações), active documents.
QUERY = {"tipoFundo": 1, "idCategoriaDocumento": 14, "idTipoDocumento": 41, "situacao": "A"}
HEADERS = {"User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest"}
PAGE = 200
KINDS = {"Rendimento": "income", "Amortizacao": "amortization"}
VALUE_TAGS = ("ValorProventoCota", "ValorProvento", "ValorAmortizacaoCota", "ValorAmortizacao")
FIELDS = ["base", "value", "kind", "doc"]
# The exchange's close on the record date prices a notice unless it is older than this.
NOMINAL_REACH_DAYS = 10


def parse_notice(body, isins):
    """Distributions of the given quota ISINs in one FNET notice (both schemas).

    Until 2022 a notice describes one quota (``CodISINCota``); later notices hold one ``Provento`` block per
    ISIN, which can include subscription receipts (HGLG13) as well as the quota."""
    if b"<!DOCTYPE" in body[:4096].upper():
        raise ValueError("FNET notice declares a DTD")
    root = ET.fromstring(body)
    blocks = root.findall("./InformeRendimentos/Provento")
    if blocks:
        groups = [((block.findtext("CodISIN") or "").strip(), block) for block in blocks]
    else:
        info = root.find("./InformeRendimentos")
        groups = [] if info is None else [((root.findtext("./DadosGerais/CodISINCota") or "").strip(), info)]
    out = []
    for isin, block in groups:
        for tag, kind in KINDS.items():
            for element in block.findall(tag):
                texts = [child.text.strip() for child in element.iter() if child is not element and
                         (child.text or "").strip()]
                if not texts:
                    continue  # an empty element, such as <Amortizacao tipo=""/>
                if not isin:
                    raise ValueError(f"FNET {tag} without the quota's ISIN")
                base = (element.findtext("DataBase") or "").strip()
                value = next(((element.findtext(t) or "").strip() for t in VALUE_TAGS
                              if (element.findtext(t) or "").strip()), "")
                if not (base and value):
                    raise ValueError(f"Incomplete FNET {tag}: {texts}")
                if isin in isins and float(value) > 0:
                    out.append({"isin": isin, "kind": kind, "base": str(date.fromisoformat(base)),
                                "value": float(value), "period": (element.findtext("PeriodoReferencia") or "").strip()})
    return out


def merge_notices(notices):
    """One row per distribution from (document id, parsed rows); a repeated identical row counts once.

    A record date can carry two distributions for different periods (KNRI11 on 2017-12-28: December's income
    and an advance on January's). Two active notices that give one period different values are refused: the
    owner decides."""
    rows = {}
    for doc, parsed in sorted(notices, key=lambda item: item[0]):
        for row in parsed:
            key = (row["kind"], row["base"], row["period"].casefold())
            if key in rows and abs(rows[key]["value"] - row["value"]) > 1e-9:
                raise ValueError(f"Conflicting FNET notices for {key}: documents {rows[key]['doc']} and {doc}")
            rows.setdefault(key, {"base": row["base"], "value": row["value"], "kind": row["kind"], "doc": doc})
    return sorted(rows.values(), key=lambda row: (row["base"], row["kind"], row["doc"]))


def _get(url, attempts=3):
    for attempt in range(attempts):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=40).read()
        except OSError:
            if attempt + 1 == attempts:
                raise
            time.sleep(5 * (attempt + 1))


def search(cnpj):
    rows, start = [], 0
    while True:
        params = {**QUERY, "d": 0, "s": start, "l": PAGE, "o[0][dataReferencia]": "asc", "cnpjFundo": cnpj}
        data = json.loads(_get(f"{SEARCH}?{urllib.parse.urlencode(params)}"))
        rows += data["data"]
        start += PAGE
        if start >= int(data["recordsTotal"]):
            return rows


def fetch_fund(fund, cache=CACHE):
    """Every active notice of one fund, parsed for the ISINs of its lineage."""
    folder = cache / fund["cnpj"]
    folder.mkdir(parents=True, exist_ok=True)
    isins = {segment["isin"] for segment in fund["lineage"]}
    documents = search(fund["cnpj"])
    notices = []
    for document in documents:
        path = folder / f"{int(document['id'])}.xml"
        if not path.exists():
            path.write_bytes(_get(DOWNLOAD.format(int(document["id"]))))
            time.sleep(0.15)
        notices.append((int(document["id"]), parse_notice(path.read_bytes(), isins)))
    return len(documents), merge_notices(notices)


def load(path=FUNDS_FILE):
    if not Path(path).is_file():
        return {}
    registry = json.loads(Path(path).read_text(encoding="utf-8"))
    if registry.get("version") != 1 or registry.get("fields") != FIELDS:
        raise ValueError("Unsupported fund distribution file")
    for ticker, fund in registry["funds"].items():
        if not (ticker.endswith(".SA") and fund.get("cnpj") and fund.get("lineage") and "distributions" in fund):
            raise ValueError(f"Invalid fund distribution entry: {ticker}")
    # A fund registered before its first fetch stays on Yahoo, where DISTRIBUTION_COVERAGE flags it.
    return {ticker: fund for ticker, fund in registry["funds"].items() if fund["distributions"]}


def distributions(fund):
    frame = pd.DataFrame(fund["distributions"], columns=FIELDS)
    frame["base"] = pd.to_datetime(frame["base"])
    return frame


def save(funds, path=FUNDS_FILE):
    """One distribution per line keeps the file reviewable in a diff."""
    lines = ["{", ' "version": 1,',
             ' "source": "FNET (B3) structured notices: Rendimentos e Amortizações; value per quota on the record date",',
             f' "fields": {json.dumps(FIELDS)},', ' "funds": {']
    for position, (ticker, fund) in enumerate(sorted(funds.items())):
        head = {key: value for key, value in fund.items() if key != "distributions"}
        lines.append(f'  {json.dumps(ticker)}: {{')
        for key, value in head.items():
            lines.append(f'   {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)},')
        lines.append('   "distributions": [')
        rows = [json.dumps([row[field] for field in FIELDS]) for row in fund["distributions"]]
        lines += [f"    {row}{',' if i + 1 < len(rows) else ''}" for i, row in enumerate(rows)]
        lines.append("   ]")
        lines.append("  }" + ("," if position + 1 < len(funds) else ""))
    lines += [" }", "}"]
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def distribution_factor(close, records, nominal=None, yahoo_dividends=None, traded=None):
    """The factor that turns a fund's raw close into a total-return close, and the distributions it holds.

    A notice adjusts every session up to its record date by 1 - value / close on that date, with the
    exchange's nominal close (``nominal``) when the archive has one within NOMINAL_REACH_DAYS, otherwise the
    traded close rebuilt from Yahoo (``traded``). Only notices whose ex-date is already in ``close`` count.
    After the last notice, Yahoo's dividends (on its ex-dates, over the previous raw close) take over. ``base`` is
    each distribution's record date (for Yahoo, the session before its ex-date); ``session`` the last kept
    session up to it, which can be earlier when Yahoo's bars around it are dropped."""
    sessions = pd.DatetimeIndex(close.index)
    rows = []
    last_ex = None
    for record in records.itertuples():
        position = sessions.searchsorted(record.base, side="right")
        if position == 0 or position >= len(sessions):
            continue  # before the series or not yet ex
        session = sessions[position - 1]
        last_ex = sessions[position]
        price, source = None, "FNET"
        if nominal is not None and len(nominal):
            prior = nominal.loc[:record.base]
            if len(prior) and (record.base - prior.index[-1]).days <= NOMINAL_REACH_DAYS:
                price = float(prior.iloc[-1])
        if price is None:
            price = float(traded.loc[session]) if traded is not None and session in traded.index else float(close.loc[session])
            source = "FNET over Yahoo close"
        rows.append({"session": session, "base": record.base, "value": float(record.value), "close": price,
                     "yield": float(record.value) / price, "source": source})
    if records.empty:
        last_ex = None
    elif last_ex is None:
        last_ex = sessions[0]
    if yahoo_dividends is not None:
        for day, cash in yahoo_dividends[yahoo_dividends > 0].items():
            position = sessions.searchsorted(day)
            if position == 0 or position >= len(sessions) or (last_ex is not None and sessions[position] <= last_ex):
                continue
            previous = sessions[position - 1]
            rows.append({"session": previous, "base": previous, "value": float(cash), "close": float(close.loc[previous]),
                         "yield": float(cash) / float(close.loc[previous]), "source": "Yahoo"})
    used = pd.DataFrame(rows, columns=["session", "base", "value", "close", "yield", "source"])
    step = pd.Series(1.0, index=sessions)
    for session, group in used.groupby("session"):
        step.loc[session] *= float(np.prod(1.0 - group["yield"].to_numpy()))
    # Each distribution scales its record session and every earlier one.
    factor = step[::-1].cumprod()[::-1]
    return factor, used.sort_values("session").reset_index(drop=True)


def _yahoo_raw(ticker):
    import yfinance as yf

    raw = yf.Ticker(ticker).history(period="max", interval="1d", auto_adjust=False, actions=True)
    raw.index = pd.DatetimeIndex(raw.index).tz_localize(None).normalize()
    return raw


def b3_recent(root):
    """B3's list of a fund's distributions (about the last twelve months), from its public funds page."""
    import base64

    payload = json.dumps({"cnpj": "0", "identifierFund": root, "typeFund": 7}, separators=(",", ":"))
    url = B3_FUNDS + base64.b64encode(payload.encode()).decode()
    return json.loads(_get(url)).get("cashDividends") or []


def check(funds, db_path):
    """Each fund's notices against the exchange's cash marks, B3's recent list and Yahoo, for a human to read."""
    from br_history.archive import read_only
    from br_history.history import FUND_CASH_MARKS, coverage_anchor, ledger_coverage, nominal_close

    for ticker, fund in funds.items():
        records = distributions(fund)
        by_base = records.groupby("base")["value"].sum()
        with closing(read_only(db_path)) as db:
            nominal = nominal_close(db, fund["lineage"])
            sessions = nominal.index
            ex = {sessions[sessions.searchsorted(b, side="right")]: v for b, v in by_base.items()
                  if sessions.searchsorted(b, side="right") < len(sessions)}
            first = min(ex)
            marks = ledger_coverage(db, fund["lineage"], {d: {"cash": v} for d, v in ex.items()}, first,
                                    sessions[-1], sessions, FUND_CASH_MARKS)
        missing = [str(mark.date()) for mark, ok in marks if not ok]
        print(f"{ticker}: {len(records)} distributions {records['base'].iloc[0].date()}..{records['base'].iloc[-1].date()}; "
              f"exchange cash marks from {first.date()}: {len(marks)}, without a notice: {len(missing)} {missing[:10]}; "
              f"start (anchor): {coverage_anchor(marks, first).date()}")
        quota = fund["lineage"][-1]
        recent = {}
        for row in b3_recent(quota["ticker"][:4]):
            if row.get("isinCode") == quota["isin"]:
                day = pd.Timestamp(date(*map(int, reversed(row["lastDatePrior"].split("/")))))
                recent[day] = recent.get(day, 0.0) + float(row["rate"].replace(".", "").replace(",", "."))
        listed = pd.Series(recent, dtype=float).sort_index()
        overlap = listed[listed.index <= by_base.index[-1]]
        agree = sum(abs(by_base.get(day, np.nan) - value) <= 1e-6 for day, value in overlap.items())
        print(f"   B3's recent list: {len(listed)} distributions of the quota; {agree} of {len(overlap)} up to the last "
              f"notice match a notice's record date and value")
        raw = _yahoo_raw(ticker)
        yd = raw.loc[raw["Dividends"] > 0, "Dividends"]
        yahoo_yield = (yd / raw["Close"].shift(1).reindex(yd.index)).rename("yahoo")
        fnet = pd.Series({d: v / nominal.loc[:b].iloc[-1] for b, v in by_base.items()
                          for d in [sessions[sessions.searchsorted(b, side="right")]] if d in ex}, name="fnet", dtype=float)
        both = pd.concat([yahoo_yield, fnet], axis=1).dropna()
        off = both[(both["yahoo"] / both["fnet"] - 1).abs() > 0.01]
        print(f"   Yahoo dividends {len(yd)} (from {yd.index[0].date() if len(yd) else '-'}); on a notice's ex-date "
              f"{len(both)}; yield off by more than 1%: {len(off)}" + (f" {[str(d.date()) for d in off.index[:8]]}" if len(off) else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("fetch", "check"):
        command = commands.add_parser(name)
        command.add_argument("tickers", nargs="*")
    args = parser.parse_args()
    registry = json.loads(FUNDS_FILE.read_text(encoding="utf-8"))
    funds = registry["funds"]
    chosen = {t: f for t, f in funds.items() if not args.tickers or t in args.tickers or t.removesuffix(".SA") in args.tickers}
    if args.command == "fetch":
        for ticker, fund in chosen.items():
            count, rows = fetch_fund(fund)
            fund.update(retrieved=str(date.today()), notices=count, distributions=rows)
            print(f"{ticker}: {count} notices, {len(rows)} distributions, {rows[0]['base']}..{rows[-1]['base']}")
        save(funds)
    else:
        import generate_dashboard
        historical = generate_dashboard._load_br_history()
        check(chosen, historical.path)


if __name__ == "__main__":
    main()
