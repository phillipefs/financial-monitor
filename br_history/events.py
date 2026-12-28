"""Corporate-action ledger from B3's listed-company data (run locally, never in CI).

``fetch`` stores B3's raw answers per issuer root in a local cache. ``normalize`` turns them
into ``events.csv.gz`` next to a package manifest and records its checksum there. The
generator reads the ledger from the rebuilt SQLite.

B3 reports the last cum-right session (``lastDatePriorEx``/``lastDatePrior``); the ex-date is
the next exchange session. Cash values and prior closes follow ``quotedPerShares``. A distribution
paid in installments is one row per installment, and the ledger stores their sum.
"""

import argparse
import base64
import json
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from br_history.archive import EVENT_FIELDS, write_manifest, write_table

ENDPOINT = "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/{}/{}"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; research script)", "Accept": "application/json"}
PAUSE = 1.0
# Cash paid per share on the ex-date: dividends, interest on equity, other income and capital
# returned in cash all lower the price like a dividend.
CASH_LABELS = {"DIVIDENDO", "JRS CAP PROPRIO", "RENDIMENTO", "REST CAP DIN"}
# B3 gives these factors in percent of new shares per old share.
PERCENT_LABELS = {"DESDOBRAMENTO", "BONIFICACAO"}
TYPE_BY_ISIN = {"ACNOR": "ON", "ACNPR": "PN", "ACNPA": "PNA", "ACNPB": "PNB", "ACNPC": "PNC",
                "ACNPD": "PND", "CDAM": "UNT", "UNT": "UNT"}


def number(text):
    """B3 numbers use a comma for decimals and dots for thousands."""
    text = str(text or "").strip()
    return float(text.replace(".", "").replace(",", ".")) if text else None


def iso(text):
    text = str(text or "").strip()
    return datetime.strptime(text, "%d/%m/%Y").date().isoformat() if text else ""


def isin_type(isin):
    for code, kind in TYPE_BY_ISIN.items():
        if isin[6:6 + len(code)] == code:
            return kind
    return ""


def call(endpoint, payload, attempts=3):
    encoded = base64.b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode()
    request = urllib.request.Request(ENDPOINT.format(endpoint, encoded), headers=HEADERS)
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
            if not body.strip():
                return None
            data = json.loads(body)
            return json.loads(data) if isinstance(data, str) else data
        except json.JSONDecodeError:
            return None
        except (urllib.error.URLError, TimeoutError):
            if attempt == attempts:
                raise
            time.sleep(PAUSE * 5 * attempt)
    return None


def fetch(root, cache):
    """Store the issuer's supplement (share events, subscriptions) and full cash history."""
    supplement = call("GetListedSupplementCompany", {"issuingCompany": root, "language": "pt-br"})
    supplement = supplement[0] if isinstance(supplement, list) and supplement else supplement
    record = {"root": root, "retrieved": date.today().isoformat(), "supplement": supplement or None, "cash": []}
    name = (supplement or {}).get("tradingName", "").strip()
    # A slash in the trading name (AMBEV S/A) makes the cash search return nothing.
    for name in filter(None, [name.replace("/", "") if "/" in name else name]):
        pages, page = 1, 1
        while page <= pages:
            time.sleep(PAUSE)
            answer = call("GetListedCashDividends",
                          {"language": "pt-br", "pageNumber": page, "pageSize": 120, "tradingName": name}) or {}
            pages = (answer.get("page") or {}).get("totalPages") or 1
            record["cash"] += answer.get("results") or []
            page += 1
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{root}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return record


def installments(count):
    return f" ({count} installments)" if count > 1 else ""


def normalize_record(record):
    root, retrieved = record["root"], record["retrieved"]
    source = "B3 listedCompaniesProxy"
    rows = set()
    # B3 lists each installment of a distribution as an identical row, without its payment date:
    # the rows add up (CMIG's December 2023 interest on equity, R$ 0.601 per share, is two rows of
    # 0.3005). The review checks the sum against the ex-date opening gap.
    cash = Counter()
    for item in record.get("cash") or []:
        label = (item.get("corporateAction") or "").strip()
        unit = number(item.get("quotedPerShares")) or 1.0
        value = number(item.get("valueCash"))
        last_cum = iso(item.get("lastDatePriorEx"))
        if not last_cum or value is None or value <= 0:
            continue
        prior = number(item.get("closingPricePriorExDate"))
        cash[((item.get("typeStock") or "").strip(), label, last_cum, value / unit, unit,
              prior / unit if prior else None, iso(item.get("dateApproval")))] += 1
    for (kind, label, last_cum, value, unit, prior, approved), count in cash.items():
        rows.add((root, kind, "", label, "cash" if label in CASH_LABELS else "other", last_cum, value * count,
                  None, unit, prior, approved, f"{source} GetListedCashDividends{installments(count)}", retrieved))
    supplement = record.get("supplement") or {}
    # The paginated history lags; the supplement lists the last twelve months, per ISIN, with one
    # item per installment and its payment date.
    known = {(kind, label, last_cum, round(value, 9)) for kind, label, last_cum, value, *_ in cash}
    payments = {}
    for item in supplement.get("cashDividends") or []:
        isin = (item.get("isinCode") or "").strip()
        label = (item.get("label") or "").strip()
        value = number(item.get("rate"))
        last_cum = iso(item.get("lastDatePrior"))
        if not (isin_type(isin) and last_cum and value and value > 0):
            continue
        key = (isin, label, last_cum, value, iso(item.get("approvedOn")))
        payments.setdefault(key, []).append((item.get("paymentDate") or "").strip())
    for (isin, label, last_cum, value, approved), dates in payments.items():
        kind = isin_type(isin)
        if (kind, label, last_cum, round(value, 9)) in known:
            continue
        count = len(set(dates)) if all(dates) else len(dates)
        rows.add((root, kind, isin, label, "cash" if label in CASH_LABELS else "other", last_cum, value * count,
                  None, 1.0, None, approved, f"{source} GetListedSupplementCompany{installments(count)}",
                  retrieved))
    for item in supplement.get("stockDividends") or []:
        label = (item.get("label") or "").strip()
        factor = number(item.get("factor"))
        last_cum = iso(item.get("lastDatePrior"))
        isin = (item.get("isinCode") or "").strip()
        if not last_cum or not factor or factor <= 0 or not isin:
            continue
        if label in PERCENT_LABELS:
            kind, shares = "shares", 1 + factor / 100
        elif label == "GRUPAMENTO":
            kind, shares = "shares", factor
        else:
            kind, shares = "other", factor
        rows.add((root, isin_type(isin), isin, label, kind, last_cum, None, shares, None, None,
                  iso(item.get("approvedOn")), f"{source} GetListedSupplementCompany", retrieved))
    for item in supplement.get("subscriptions") or []:
        isin = (item.get("isinCode") or "").strip()
        last_cum = iso(item.get("lastDatePrior"))
        if not last_cum or not isin:
            continue
        rows.add((root, isin_type(isin), isin, (item.get("label") or "SUBSCRICAO").strip(), "subscription",
                  last_cum, number(item.get("priceUnit")), (number(item.get("percentage")) or 0) / 100,
                  None, None, iso(item.get("approvedOn")), f"{source} GetListedSupplementCompany", retrieved))
    return rows


def normalize(cache, manifest_path):
    """Rebuild the package's ledger from every issuer in the cache."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # The ledger is rebuilt from the cache alone: an issuer missing there would lose its events.
    missing = sorted(set((manifest.get("events") or {}).get("issuers", [])) - {p.stem for p in cache.glob("*.json")})
    if missing:
        raise ValueError(f"The cache lacks issuers of the current ledger: {' '.join(missing)}. "
                         "Fetch them with --issuers-from.")
    rows = set()
    for path in sorted(cache.glob("*.json")):
        rows |= normalize_record(json.loads(path.read_text(encoding="utf-8")))
    ordered = sorted(rows, key=lambda row: tuple("" if value is None else str(value) for value in row))
    manifest["events"] = write_table(manifest_path.parent / "events.csv.gz", EVENT_FIELDS, ordered) | {
        "issuers": sorted(path.stem for path in cache.glob("*.json")),
        "origin": "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/",
    }
    write_manifest(manifest_path, manifest)
    return manifest["events"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    get = commands.add_parser("fetch")
    get.add_argument("cache", type=Path)
    get.add_argument("roots", nargs="*")
    get.add_argument("--issuers-from", type=Path, help="Also fetch every issuer of this package manifest's ledger")
    get.add_argument("--refresh", action="store_true", help="Fetch roots already in the cache again")
    norm = commands.add_parser("normalize")
    norm.add_argument("cache", type=Path)
    norm.add_argument("manifest", type=Path)
    args = parser.parse_args()
    if args.command == "fetch":
        roots = list(args.roots)
        if args.issuers_from:
            roots += json.loads(args.issuers_from.read_text(encoding="utf-8"))["events"]["issuers"]
        if not roots:
            parser.error("give issuer roots or --issuers-from")
        for root in dict.fromkeys(root.upper() for root in roots):
            if not args.refresh and (args.cache / f"{root}.json").is_file():
                continue
            record = fetch(root, args.cache)
            supplement = record["supplement"] or {}
            print(f"{root}: {supplement.get('tradingName', '-')!s:24} cash={len(record['cash'])} "
                  f"stock={len(supplement.get('stockDividends') or [])}", flush=True)
            time.sleep(PAUSE)
    else:
        result = normalize(args.cache, args.manifest)
        print(f"{result['rows']} events from {len(result['issuers'])} issuers, sha256 {result['sha256']}")


if __name__ == "__main__":
    main()
