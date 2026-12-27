"""Import historical B3 files and rebuild a local, read-only runtime database."""

import argparse
import bz2
import csv
import gzip
import hashlib
import io
import json
import re
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

FIELDS = (
    "day", "ticker", "isin", "market", "bdi", "currency", "source",
    "open", "high", "low", "close", "trades", "quantity", "volume", "quote_unit",
)
CWI_FIELDS = (
    "DATPRE", "CODNEG", "CODISI", "TPMERC", "CODBDI", "MODREF",
    "PREABE", "PREMAX", "PREMIN", "PREULT", "TOTNEG", "QUATOT", "VOLTOT", "FATCOT",
)
PULSE_FIELDS = (
    "refdate", "symbol", "isin", "instrument_market", "bdi_code", "trading_currency",
    "open", "high", "low", "close", "trade_quantity", "traded_contracts", "volume",
    "allocation_lot_size",
)
VERSION = 1
CREATE = """
CREATE TABLE quotes (
    day TEXT NOT NULL, ticker TEXT NOT NULL, isin TEXT NOT NULL, market TEXT NOT NULL,
    bdi TEXT NOT NULL, currency TEXT NOT NULL, source TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, trades INTEGER, quantity INTEGER,
    volume REAL, quote_unit INTEGER
);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def cotahist(values, source, price_scale):
    day, ticker, isin, market, bdi, currency, *numbers = values
    market = market.zfill(3)
    if market not in {"010", "020"}:
        return None
    prices = [float(Decimal(value) / price_scale) for value in numbers[:4]]
    trades, quantity, volume, unit = numbers[4:]
    return (
        date.fromisoformat(day).isoformat(), ticker.strip(), isin.strip(), market,
        bdi.zfill(2), currency.strip(), source, *prices,
        int(trades), int(quantity), float(Decimal(volume) / 100), int(unit),
    )


def input_rows(path, kind, source):
    if kind == "bovdb":
        with closing(read_only(path)) as db:
            yield from db.execute("""
                SELECT p.date, trim(t.ticker), coalesce(trim(t.codisi), ''), '', '', 'R$', ?,
                       p.open, p.high, p.low, p.close, p.business, p.amount_stock, p.volume, NULL
                FROM price p JOIN ticker t ON p.id_ticker = t.id_ticker
            """, (source,))
    elif kind == "cotahist":
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if not name.lower().endswith(".txt"):
                    continue
                with archive.open(name) as stream:
                    for line in io.TextIOWrapper(stream, encoding="latin-1"):
                        if not line.startswith("01"):
                            continue
                        if len(line.rstrip("\r\n")) < 245:
                            raise ValueError(f"Truncated COTAHIST row in {name}")
                        day = f"{line[2:6]}-{line[6:8]}-{line[8:10]}"
                        values = (day, line[12:24], line[230:242], line[24:27], line[10:12],
                                  line[52:56], line[56:69], line[69:82], line[82:95],
                                  line[108:121], line[147:152], line[152:170], line[170:188],
                                  line[210:217])
                        row = cotahist(values, source, 100)
                        if row is not None:
                            yield row
    else:
        stream_open, fields, record, precision = (
            (bz2.open, CWI_FIELDS, "TIPREG", 1) if kind == "cwi"
            else (gzip.open, PULSE_FIELDS, "regtype", 100)
        )
        with stream_open(path, "rt", encoding="utf-8-sig", newline="") as stream:
            for item in csv.DictReader(stream):
                if item[record].zfill(2) != "01":
                    continue
                row = cotahist(tuple(item[k] for k in fields), source, precision)
                if row is not None:
                    yield row


def insert(db, rows):
    return db.executemany("INSERT INTO quotes VALUES (" + ",".join("?" for _ in FIELDS) + ")", rows).rowcount


def finish(db):
    db.execute("CREATE INDEX quotes_ticker ON quotes(ticker, isin, day)")
    db.execute(f"PRAGMA user_version = {VERSION}")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Quote database failed its integrity check")


def export(db, folder):
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    current = None
    try:
        query = f"""SELECT DISTINCT {','.join(FIELDS)} FROM quotes
                    ORDER BY {','.join(FIELDS)}"""
        for row in db.execute(query):
            year = row[0][:4]
            if not files or files[-1]["year"] != year:
                if current:
                    current.close()
                if not re.fullmatch(r"\d{4}", year):
                    raise ValueError(f"Invalid archive year: {year}")
                files.append({"year": year, "file": f"{year}.csv.gz", "rows": 0})
                path = folder / files[-1]["file"]
                current = io.TextIOWrapper(gzip.GzipFile(filename=str(path), mode="wb", mtime=0),
                                           encoding="utf-8", newline="")
                writer = csv.writer(current, lineterminator="\n")
                writer.writerow(FIELDS)
            writer.writerow(row)
            files[-1]["rows"] += 1
    finally:
        if current:
            current.close()
    for item in files:
        item["sha256"] = digest(folder / item["file"])
    return files


def atomic_database(target, populate):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staging = Path(temp) / "quotes.sqlite"
        with closing(sqlite3.connect(staging)) as db, db:
            db.executescript(CREATE)
            populate(db)
            finish(db)
        staging.replace(target)


def create_package(config, folder):
    inputs = json.loads(config.read_text(encoding="utf-8"))
    sources = []
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        with closing(sqlite3.connect(Path(temp) / "raw.sqlite")) as db, db:
            db.executescript(CREATE)
            for entry in inputs:
                path = config.parent / entry["path"]
                source = entry["id"]
                if any(item["id"] == source for item in sources):
                    raise ValueError(f"Duplicate source: {source}")
                count = insert(db, input_rows(path, entry["kind"], source))
                if not count:
                    raise ValueError(f"No rows from {path}")
                first, last = db.execute(
                    "SELECT min(day), max(day) FROM quotes WHERE source = ?", (source,)
                ).fetchone()
                sources.append({k: v for k, v in entry.items() if k != "path"} |
                               {"sha256": digest(path), "first": first, "last": last, "rows": count})
                print(f"{source}: {count:,} rows ({first} to {last})", flush=True)
            files = export(db, folder)
    if not files:
        raise ValueError("Empty archive")
    (folder / "manifest.json").write_text(
        json.dumps({"version": VERSION, "sources": sources, "files": files}, indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )


def build(manifest_path, target, *, public=False):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sources = {item["id"]: item for item in manifest["sources"]}
    if manifest["version"] != VERSION or not manifest["files"] or not sources:
        raise ValueError("Empty or unsupported archive version")
    if public and any(
        source["publication"] != "approved" or not source.get("publication_evidence")
        for source in sources.values()
    ):
        raise ValueError("Archive contains data without a recorded publication approval")

    def populate(db):
        years = set()
        for file in manifest["files"]:
            year = file["year"]
            if not re.fullmatch(r"\d{4}", year) or year in years or file["file"] != f"{year}.csv.gz":
                raise ValueError(f"Invalid archive partition: {year}")
            years.add(year)
            path = manifest_path.parent / file["file"]
            if digest(path) != file["sha256"]:
                raise ValueError(f"Checksum mismatch: {path}")
            with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
                rows = csv.reader(stream)
                if tuple(next(rows)) != FIELDS:
                    raise ValueError(f"Unexpected archive columns: {path}")

                def checked():
                    for row in rows:
                        if len(row) != len(FIELDS) or row[6] not in sources or row[0][:4] != year:
                            raise ValueError(f"Unexpected row in {path}")
                        yield tuple(value if value != "" or i < 7 else None for i, value in enumerate(row))

                if insert(db, checked()) != file["rows"]:
                    raise ValueError(f"Row count mismatch: {path}")
        db.execute("INSERT INTO metadata VALUES ('manifest_sha256', ?)", (digest(manifest_path),))
        db.execute("INSERT INTO metadata VALUES ('public', ?)", ("1" if public else "0",))

    atomic_database(target, populate)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("package")
    package.add_argument("inputs", type=Path)
    package.add_argument("folder", type=Path)
    rebuild = commands.add_parser("build")
    rebuild.add_argument("manifest", type=Path)
    rebuild.add_argument("output", type=Path)
    rebuild.add_argument("--public", action="store_true")
    args = parser.parse_args()
    if args.command == "package":
        args.folder.parent.mkdir(parents=True, exist_ok=True)
        if args.folder.exists():
            raise FileExistsError(f"Choose a new version folder: {args.folder}")
        with tempfile.TemporaryDirectory(dir=args.folder.parent) as temp:
            folder = Path(temp) / "package"
            create_package(args.inputs, folder)
            folder.replace(args.folder)
    else:
        build(args.manifest, args.output, public=args.public)


if __name__ == "__main__":
    main()
