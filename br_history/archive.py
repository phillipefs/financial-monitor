"""Import historical B3 files and rebuild a local, read-only runtime database.

Package v2 holds standard-lot (TPMERC 010) daily quotes of every instrument, with prices per
share (divided by the B3 quote factor), plus the ex-dates observed in the sources and the
reviewed corporate-action ledger. The CI rebuilds the SQLite from the versioned package.

``package`` builds a version from the original sources (``package_inputs.json``); ``extend`` builds
the next version from the current package and B3's annual COTAHIST files alone; ``supplement``
adds to the BovDB years the spot quotes B3 classified outside the standard-lot BDI.
"""

import argparse
import collections
import csv
import gzip
import hashlib
import io
import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from bisect import bisect_right
from contextlib import closing
from decimal import Decimal
from pathlib import Path

import numpy as np

FIELDS = (
    "day", "ticker", "isin", "market", "bdi", "currency", "source",
    "open", "high", "low", "close", "trades", "quantity", "volume", "quote_unit",
    "especi", "dismes",
)
EXDATE_FIELDS = ("ticker", "isin", "last_cum", "ex", "kind", "source")
EVENT_FIELDS = (
    "root", "type_stock", "isin", "label", "kind", "last_cum", "value", "shares",
    "quoted_per_shares", "prior_close", "approved_on", "source", "retrieved",
)
VERSION = 2
STANDARD_LOT = "010"
CREATE = """
CREATE TABLE quotes (
    day TEXT NOT NULL, ticker TEXT NOT NULL, isin TEXT NOT NULL, market TEXT NOT NULL,
    bdi TEXT NOT NULL, currency TEXT NOT NULL, source TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, trades INTEGER, quantity INTEGER,
    volume REAL, quote_unit INTEGER, especi TEXT NOT NULL, dismes TEXT NOT NULL
);
CREATE TABLE exdates (
    ticker TEXT NOT NULL, isin TEXT NOT NULL, last_cum TEXT NOT NULL, ex TEXT NOT NULL,
    kind TEXT NOT NULL, source TEXT NOT NULL
);
CREATE TABLE events (
    root TEXT NOT NULL, type_stock TEXT NOT NULL, isin TEXT NOT NULL, label TEXT NOT NULL,
    kind TEXT NOT NULL, last_cum TEXT NOT NULL, value REAL, shares REAL,
    quoted_per_shares REAL, prior_close REAL, approved_on TEXT NOT NULL,
    source TEXT NOT NULL, retrieved TEXT NOT NULL
);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
# Rows a check input may have on one side only (ticker relabels such as GTDP4B) before failing.
CHECK_ONE_SIDED = 0.005
EX_MARKER = re.compile(r"^E[A-Z]{1,3}$")
INTEGER_FIELDS = {FIELDS.index(name) for name in ("trades", "quantity", "quote_unit")}
REAL_FIELDS = {FIELDS.index(name) for name in ("open", "high", "low", "close", "volume")}


def typed_quote(row, source=None):
    """A package CSV row as Python values, to rewrite it unchanged.

    SQLite parses some decimal strings, such as 0.045399999999999996, to a neighbouring double, so
    a row inserted as text would come back as 0.0454; Python's float() restores the exact value.
    """
    out = [None if value == "" and (i in INTEGER_FIELDS or i in REAL_FIELDS)
           else int(value) if i in INTEGER_FIELDS else float(value) if i in REAL_FIELDS else value
           for i, value in enumerate(row)]
    if source:
        out[FIELDS.index("source")] = source
    return tuple(out)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def ex_kind(especi):
    """The ex-right markers of a COTAHIST specification field (ON  EJ -> EJ)."""
    return "+".join(token for token in especi.split()[1:] if EX_MARKER.match(token))


def cotahist_lines(path):
    path = Path(path)
    if path.suffix.upper() == ".ZIP":
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                filename = Path(name).name.upper()
                # B3 names the inner file COTAHIST.A1997, COTAHIST_A2001 or COTAHIST_A2002.TXT.
                if filename.endswith(".TXT") or re.fullmatch(r"COTAHIST[._]A\d{4}", filename):
                    with archive.open(name) as stream:
                        yield from io.TextIOWrapper(stream, encoding="latin-1")
    else:
        with path.open(encoding="latin-1") as stream:
            yield from stream


def parse_cotahist(line, source):
    """Standard-lot quote in reais, prices per share. None for other records."""
    if not line.startswith("01") or line[24:27] != STANDARD_LOT:
        return None
    if len(line.rstrip("\r\n")) < 245:
        raise ValueError("Truncated COTAHIST row")
    currency = line[52:56].strip()
    if currency != "R$":
        return None
    unit = int(line[210:217])
    if unit <= 0:
        raise ValueError(f"Invalid quote factor: {line[:40]}")
    prices = [float(Decimal(line[a:b]) / 100 / unit) for a, b in ((56, 69), (69, 82), (82, 95), (108, 121))]
    return (
        f"{line[2:6]}-{line[6:8]}-{line[8:10]}", line[12:24].strip(), line[230:242].strip(),
        STANDARD_LOT, line[10:12], currency, source, *prices,
        int(line[147:152]), int(line[152:170]), float(Decimal(line[170:188]) / 100), unit,
        line[39:49].strip(), line[242:245].strip(),
    )


def entry_paths(config_dir, entry):
    paths = entry.get("paths") or [entry["path"]]
    return [config_dir / path for path in paths]


def input_rows(config_dir, entry):
    first, last = entry.get("from", "0000-00-00"), entry.get("until", "9999-99-99")
    if entry["kind"] == "bovdb":
        # BovDB V2 holds the BDI 02 standard-lot rows of COTAHIST, already per share.
        path, = entry_paths(config_dir, entry)
        with closing(read_only(path)) as db:
            yield from db.execute("""
                SELECT p.date, trim(t.ticker), coalesce(trim(t.codisi), ''), ?, '02', 'R$', ?,
                       p.open, p.high, p.low, p.close, p.business, p.amount_stock, p.volume, 1, '', ''
                FROM price p JOIN ticker t ON p.id_ticker = t.id_ticker
                WHERE p.date BETWEEN ? AND ?
            """, (STANDARD_LOT, entry["id"], first, last))
    elif entry["kind"] == "cotahist":
        for path in entry_paths(config_dir, entry):
            for line in cotahist_lines(path):
                row = parse_cotahist(line, entry["id"])
                if row is not None and first <= row[0] <= last:
                    yield row
    else:
        raise ValueError(f"Unknown input kind: {entry['kind']}")


def bovdb_exdates(config_dir, entry):
    """BovDB eventprice dates are the last cum-right session (data-com)."""
    path, = entry_paths(config_dir, entry)
    first, last = entry.get("from", "0000-00-00"), entry.get("until", "9999-99-99")
    with closing(read_only(path)) as db:
        return db.execute("""
            SELECT DISTINCT trim(t.ticker), coalesce(trim(t.codisi), ''), e.date, v.ds_bovespa
            FROM eventprice e JOIN event v ON v.id_event = e.id_event
            JOIN ticker t ON t.id_ticker = e.id_ticker
            WHERE e.date BETWEEN ? AND ?
        """, (first, last)).fetchall()


def insert(db, table, rows):
    columns = {"quotes": FIELDS, "check_quotes": FIELDS, "exdates": EXDATE_FIELDS, "events": EVENT_FIELDS}[table]
    return db.executemany(f"INSERT INTO {table} VALUES ({','.join('?' for _ in columns)})", rows).rowcount


def compare_check(db, check_id, against, first, last):
    """Every common (ticker, day) must match the packaged source exactly."""
    query = f"""
        SELECT a.open, a.high, a.low, a.close, a.quantity, b.open, b.high, b.low, b.close, b.quantity
        FROM check_quotes a JOIN quotes b ON a.ticker = b.ticker AND a.day = b.day
        WHERE a.source = ? AND b.source = ? AND a.bdi = '02' AND a.day BETWEEN ? AND ?
    """
    rows = np.array(db.execute(query, (check_id, against, first, last)).fetchall(), dtype=float)
    common = len(rows)
    mismatches = 0
    if common:
        prices = ~np.isclose(rows[:, :4], rows[:, 5:9], rtol=1e-9, atol=1e-9).all(axis=1)
        mismatches = int((prices | (rows[:, 4] != rows[:, 9])).sum())
    count = lambda sql, *args: db.execute(sql, args).fetchone()[0]
    only_check = count(f"""
        SELECT count(*) FROM check_quotes a WHERE a.source = ? AND a.bdi = '02' AND a.day BETWEEN ? AND ?
          AND NOT EXISTS (SELECT 1 FROM quotes b WHERE b.source = ? AND b.ticker = a.ticker AND b.day = a.day)
    """, check_id, first, last, against)
    only_source = count(f"""
        SELECT count(*) FROM quotes b WHERE b.source = ? AND b.day BETWEEN ? AND ?
          AND NOT EXISTS (SELECT 1 FROM check_quotes a WHERE a.source = ? AND a.ticker = b.ticker AND a.day = b.day)
    """, against, first, last, check_id)
    result = {"id": check_id, "against": against, "from": first, "until": last, "common": common,
              "mismatches": mismatches, "only_check": only_check, "only_source": only_source}
    if not common or mismatches or max(only_check, only_source) > CHECK_ONE_SIDED * common:
        raise ValueError(f"Source check failed: {json.dumps(result)}")
    return result


def cotahist_exdates(db, sources, seeds):
    """A change in DISMES marks the first ex-right session of an instrument."""
    placeholders = ",".join("?" for _ in sources + seeds)
    rows = db.execute(f"""
        SELECT ticker, isin, day, dismes, especi, source FROM (
            SELECT ticker, isin, day, dismes, especi, source FROM quotes WHERE source IN ({placeholders})
            UNION ALL
            SELECT ticker, isin, day, dismes, especi, source FROM check_quotes WHERE source IN ({placeholders})
        ) ORDER BY ticker, isin, day
    """, (*sources, *seeds, *sources, *seeds))
    found, previous = [], None
    for ticker, isin, day, dismes, especi, source in rows:
        if previous and previous[:2] == (ticker, isin) and dismes and previous[3] and dismes != previous[3]:
            if source in sources:
                found.append((ticker, isin, previous[2], day, ex_kind(especi), source))
        previous = (ticker, isin, day, dismes)
    return found


def export_quotes(db, folder):
    folder.mkdir(parents=True, exist_ok=True)
    files, current, writer = [], None, None
    try:
        for row in db.execute(f"SELECT DISTINCT {','.join(FIELDS)} FROM quotes ORDER BY {','.join(FIELDS)}"):
            year = row[0][:4]
            if not files or files[-1]["year"] != year:
                if current:
                    current.close()
                if not re.fullmatch(r"\d{4}", year):
                    raise ValueError(f"Invalid archive year: {year}")
                files.append({"year": year, "file": f"{year}.csv.gz", "rows": 0})
                current = io.TextIOWrapper(gzip.GzipFile(filename=str(folder / files[-1]["file"]), mode="wb", mtime=0),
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


def write_table(path, fields, rows):
    count = 0
    with io.TextIOWrapper(gzip.GzipFile(filename=str(path), mode="wb", mtime=0), encoding="utf-8", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(fields)
        for row in rows:
            writer.writerow(row)
            count += 1
    return {"file": path.name, "rows": count, "sha256": digest(path)}


def create_package(config, folder):
    inputs = json.loads(config.read_text(encoding="utf-8"))
    sources, checks = [], []
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        with closing(sqlite3.connect(Path(temp) / "raw.sqlite")) as db, db:
            db.executescript(CREATE)
            db.execute(f"CREATE TABLE check_quotes AS SELECT * FROM quotes WHERE 0")
            package_ids = [entry["id"] for entry in inputs if not entry.get("check_against")]
            check_ids = [entry["id"] for entry in inputs if entry.get("check_against")]
            if len(set(package_ids + check_ids)) != len(inputs):
                raise ValueError("Duplicate source id")
            for entry in inputs:
                table = "check_quotes" if entry.get("check_against") else "quotes"
                count = insert(db, table, input_rows(config.parent, entry))
                if not count:
                    raise ValueError(f"No rows from {entry['id']}")
                first, last = db.execute(f"SELECT min(day), max(day) FROM {table} WHERE source = ?",
                                         (entry["id"],)).fetchone()
                print(f"{entry['id']}: {count:,} rows ({first} to {last})", flush=True)
                if entry.get("check_against"):
                    db.execute("CREATE INDEX IF NOT EXISTS quotes_source_day ON quotes(source, ticker, day)")
                    db.execute("CREATE INDEX IF NOT EXISTS check_source_day ON check_quotes(source, ticker, day)")
                    checks.append(compare_check(db, entry["id"], entry["check_against"], first, last))
                    print(f"  check: {checks[-1]}", flush=True)
                    continue
                files = [{"file": path.name, "sha256": digest(path)} for path in entry_paths(config.parent, entry)]
                meta = {k: v for k, v in entry.items() if k not in ("path", "paths")}
                sources.append(meta | {"inputs": files, "first": first, "last": last, "rows": count})
            db.execute("CREATE INDEX quotes_ticker ON quotes(ticker, isin, day)")
            sessions = [row[0] for row in db.execute("SELECT DISTINCT day FROM quotes ORDER BY day")]
            exdates = []
            for entry in inputs:
                if entry["kind"] == "bovdb" and not entry.get("check_against"):
                    until = entry.get("until", "9999-99-99")
                    for ticker, isin, last_cum, kind in bovdb_exdates(config.parent, entry):
                        position = bisect_right(sessions, last_cum)
                        # Later ex-dates belong to the next source, which records its own.
                        if position < len(sessions) and sessions[position] <= until:
                            exdates.append((ticker, isin, last_cum, sessions[position], kind, entry["id"]))
            cotahist = [entry["id"] for entry in inputs if entry["kind"] == "cotahist" and not entry.get("check_against")]
            seeds = [entry["id"] for entry in inputs if entry["kind"] == "cotahist" and entry.get("check_against")]
            exdates += cotahist_exdates(db, cotahist, seeds)
            files = export_quotes(db, folder)
            exdate_file = write_table(folder / "exdates.csv.gz", EXDATE_FIELDS, sorted(set(exdates)))
    if not files:
        raise ValueError("Empty archive")
    manifest = {"version": VERSION, "sources": sources, "checks": checks, "files": files, "exdates": exdate_file}
    write_manifest(folder / "manifest.json", manifest)


def extend_package(manifest_path, cotahist_paths, folder, source_id="cotahist"):
    """A new package version from the current one and B3's annual COTAHIST files of its last year onward.

    Earlier years are copied unchanged, so the original sources (BovDB, older COTAHIST files) are not
    needed. The package's last year may be replaced by its complete annual file only if the file holds
    exactly the package's quotes up to the package's last session. The package's ex-dates are kept; the
    new rows add those found by DISMES changes against each instrument's last earlier quote (an
    instrument without a COTAHIST quote since 2020, where BovDB has no DISMES, gets none).
    """
    base = json.loads(manifest_path.read_text(encoding="utf-8"))
    for item in [*base["files"], base["exdates"], *([base["events"]] if base.get("events") else [])]:
        if digest(manifest_path.parent / item["file"]) != item["sha256"]:
            raise ValueError(f"Checksum mismatch: {item['file']}")
    source = next((s for s in base["sources"] if s["id"] == source_id), None)
    if source is None or source["kind"] != "cotahist":
        raise ValueError(f"The package has no COTAHIST source {source_id}")
    years = [item["year"] for item in base["files"]]
    folder.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        with closing(sqlite3.connect(Path(temp) / "extend.sqlite")) as db, db:
            db.executescript(CREATE)
            db.execute("CREATE TABLE check_quotes AS SELECT * FROM quotes WHERE 0")
            entry = {"id": source_id, "kind": "cotahist", "paths": [str(Path(p).resolve()) for p in cotahist_paths]}
            if not insert(db, "quotes", input_rows(Path("."), entry)):
                raise ValueError("No standard-lot rows in the COTAHIST files")
            new_years = sorted(row[0] for row in db.execute("SELECT DISTINCT substr(day, 1, 4) FROM quotes"))
            if new_years[0] < years[-1]:
                raise ValueError(f"Only the package's last year ({years[-1]}) or later years can change")
            replaced = [year for year in new_years if year in years]
            for year in replaced:
                item = next(f for f in base["files"] if f["year"] == year)
                insert(db, "check_quotes", [typed_quote(row, "package_check") for row in
                                            read_table(manifest_path.parent / item["file"], FIELDS, item["rows"])])
            # Each instrument's last quote before the new rows, however many years back, seeds DISMES.
            latest = {}
            for item in base["files"]:  # earlier sources have no DISMES
                if source["first"][:4] <= item["year"] < new_years[0]:
                    for row in read_table(manifest_path.parent / item["file"], FIELDS, item["rows"]):
                        latest[row[1], row[2]] = row
            insert(db, "check_quotes", [typed_quote(row, "package_seed") for row in latest.values()])
            db.execute("CREATE INDEX quotes_ticker_day ON quotes(ticker, day)")
            db.execute("CREATE INDEX check_ticker_day ON check_quotes(source, ticker, day)")
            same = " AND ".join(f"b.{name} IS a.{name}" for name in FIELDS if name != "source")
            kept = db.execute("SELECT count(*), min(day), max(day) FROM check_quotes WHERE source = 'package_check'"
                              ).fetchone()
            missing = db.execute(f"""
                SELECT count(*) FROM check_quotes a WHERE a.source = 'package_check'
                  AND NOT EXISTS (SELECT 1 FROM quotes b WHERE b.day = a.day AND b.ticker = a.ticker AND {same})
            """).fetchone()[0]
            added = db.execute(f"""
                SELECT count(*) FROM quotes a WHERE a.day BETWEEN ? AND ?
                  AND NOT EXISTS (SELECT 1 FROM check_quotes b WHERE b.source = 'package_check'
                                  AND b.day = a.day AND b.ticker = a.ticker AND {same})
            """, (kept[1], kept[2])).fetchone()[0] if kept[0] else 0
            if missing or added:
                raise ValueError(f"The new COTAHIST differs from the archived quotes of {', '.join(replaced)} up to "
                                 f"{kept[2]}: {missing} of {kept[0]} differ or are missing, {added} are new")
            new_rows, first, last = db.execute("SELECT count(*), min(day), max(day) FROM quotes").fetchone()
            print(f"{source_id}: {new_rows:,} rows ({first} to {last}); {kept[0]:,} archived quotes of "
                  f"{', '.join(replaced) or 'no year'} found unchanged", flush=True)
            exdates = [tuple(row) for row in read_table(manifest_path.parent / base["exdates"]["file"],
                                                        EXDATE_FIELDS, base["exdates"]["rows"])]
            exdates += cotahist_exdates(db, [source_id], ["package_seed"])
            files = [dict(item) for item in base["files"] if item["year"] < new_years[0]]
            for item in files:
                shutil.copyfile(manifest_path.parent / item["file"], folder / item["file"])
            files += export_quotes(db, folder)
            exdate_file = write_table(folder / "exdates.csv.gz", EXDATE_FIELDS, sorted(set(exdates)))
    if base.get("events"):
        shutil.copyfile(manifest_path.parent / base["events"]["file"], folder / base["events"]["file"])
    names = {Path(path).name for path in cotahist_paths}
    inputs = [item for item in source["inputs"] if item["file"] not in names]
    inputs += [{"file": Path(path).name, "sha256": digest(path)} for path in cotahist_paths]
    source = source | {"inputs": sorted(inputs, key=lambda item: item["file"]), "last": last,
                       "rows": sum(f["rows"] for f in files if f["year"] >= source["first"][:4])}
    check = {"id": f"{source_id}_extend_{'_'.join(new_years)}", "against": "package", "from": kept[1] or first,
             "until": kept[2] or first, "common": kept[0], "mismatches": 0, "added_from": first, "added_until": last}
    manifest = base | {"sources": [source if s["id"] == source_id else s for s in base["sources"]],
                       "checks": [*base.get("checks", []), check], "files": files, "exdates": exdate_file}
    write_manifest(folder / "manifest.json", manifest)
    return manifest


def supplement_package(manifest_path, cotahist_paths, folder, source_id="cotahist", until="2020-12-31"):
    """Add B3's spot-market quotes outside the standard-lot BDI (02) to the BovDB years.

    BovDB holds only BDI 02 rows, so it lacks spot trades B3 classified otherwise: META (61) in
    1997-2001, judicial recovery (08), units under 14 in 2006-2007, funds (12) and others. For each annual
    COTAHIST file up to ``until`` this checks that its BDI 02 quotes match the package by ISIN and day,
    then adds the other TPMERC 010 quotes under the package's ticker for the ISIN (1997 rows use the
    older "POM 4" form). A quote whose instrument already has a row that day, or two such quotes of one
    instrument on one day, are left out. Ex-dates of the added rows come from DISMES changes in the
    official series. Existing rows and years without additions stay byte-identical.
    """
    base = json.loads(manifest_path.read_text(encoding="utf-8"))
    for item in [*base["files"], base["exdates"], *([base["events"]] if base.get("events") else [])]:
        if digest(manifest_path.parent / item["file"]) != item["sha256"]:
            raise ValueError(f"Checksum mismatch: {item['file']}")
    def year_of(path):
        for line in cotahist_lines(path):
            if line.startswith("01"):
                return line[2:6]
        raise ValueError(f"No quotes in {path}")

    # One annual file at a time: all of them together would hold millions of rows.
    official = {year_of(path): path for path in cotahist_paths}
    years = [item["year"] for item in base["files"]]
    if len(official) != len(cotahist_paths) or any(year not in years or year > until[:4] for year in official):
        raise ValueError("Give one annual COTAHIST file per package year, up to the cut")

    def official_rows(year):
        rows = (parse_cotahist(line, source_id) for line in cotahist_lines(official[year]))
        return [row for row in rows if row is not None and row[0][:4] == year and row[0] <= until]
    # The package's ticker for each ISIN, by year: 1997 COTAHIST rows read "POM 4" where BovDB reads POMO4.
    names = collections.defaultdict(dict)
    for item in base["files"]:
        counts = collections.Counter((row[2], row[1]) for row in read_table(
            manifest_path.parent / item["file"], FIELDS, item["rows"]) if row[2])
        for (isin, ticker), _ in counts.most_common():
            names[isin].setdefault(item["year"], ticker)

    def ticker_for(isin, year, fallback):
        known = names.get(isin)
        if not known:
            return fallback
        nearest = min(known, key=lambda other: (abs(int(other) - int(year)), other > year))
        return known[nearest]

    exdates = {tuple(row) for row in read_table(manifest_path.parent / base["exdates"]["file"], EXDATE_FIELDS,
                                                base["exdates"]["rows"])}
    marked = {(row[1], row[3]) for row in exdates}
    previous, checks, files = {}, [], []
    folder.mkdir(parents=True)
    for item in base["files"]:
        year = item["year"]
        if year not in official:
            shutil.copyfile(manifest_path.parent / item["file"], folder / item["file"])
            files.append(dict(item))
            continue
        rows = read_table(manifest_path.parent / item["file"], FIELDS, item["rows"])
        quotes = official_rows(year)
        held = {(row[0], row[2]) for row in rows if row[2]}
        ours = {(row[2], row[0]): [float(row[i]) for i in (7, 8, 9, 10, 12)] for row in rows if row[2]}
        common = mismatches = only_official = 0
        candidates = collections.defaultdict(list)
        for row in quotes:
            if not row[2]:
                continue
            if row[4] == "02":
                mine = ours.get((row[2], row[0]))
                if mine is None:
                    only_official += 1
                    continue
                common += 1
                mismatches += not np.allclose(mine, [row[i] for i in (7, 8, 9, 10)] + [float(row[12])],
                                              rtol=1e-9, atol=1e-9)
            elif (row[0], row[2]) not in held:
                candidates[row[0], row[2]].append(row)
        added = [rows_of_day[0] for rows_of_day in candidates.values() if len(rows_of_day) == 1]
        checks.append({"year": year, "common": common, "mismatches": mismatches, "only_official": only_official,
                       "added": len(added), "ambiguous": sum(len(r) for r in candidates.values() if len(r) > 1)})
        if not common or mismatches:
            raise ValueError(f"Official BDI 02 quotes differ from the package in {year}: {checks[-1]}")
        added_days = {(row[0], row[2]) for row in added}
        # DISMES changes in the official series (every BDI) mark the first ex-right session.
        for row in sorted(quotes, key=lambda r: (r[2], r[0], r[4])):
            isin, day, dismes = row[2], row[0], row[16]
            if not isin:
                continue
            last = previous.get(isin)
            if (last and dismes and last[1] and dismes != last[1] and (day, isin) in added_days
                    and (isin, day) not in marked):
                exdates.add((ticker_for(isin, year, row[1]), isin, last[0], day, ex_kind(row[15]), source_id))
            previous[isin] = (day, dismes)
        print(f"{year}: {checks[-1]}", flush=True)
        if not added:
            shutil.copyfile(manifest_path.parent / item["file"], folder / item["file"])
            files.append(dict(item))
            continue
        new_rows = [typed_quote(row) for row in rows]
        new_rows += [(row[0], ticker_for(row[2], year, row[1])) + row[2:] for row in added]
        with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
            with closing(sqlite3.connect(Path(temp) / "year.sqlite")) as db, db:
                db.executescript(CREATE)
                insert(db, "quotes", new_rows)
                exported, = export_quotes(db, Path(temp) / "out")
            rebuilt = {tuple(r) for r in read_table(Path(temp) / "out" / exported["file"], FIELDS, exported["rows"])}
            if not {tuple(r) for r in rows} <= rebuilt:
                raise ValueError(f"Existing quotes of {year} changed on export")
            shutil.copyfile(Path(temp) / "out" / exported["file"], folder / exported["file"])
            files.append(exported)
    if base.get("events"):
        shutil.copyfile(manifest_path.parent / base["events"]["file"], folder / base["events"]["file"])
    exdate_file = write_table(folder / "exdates.csv.gz", EXDATE_FIELDS, sorted(exdates))
    source = next(s for s in base["sources"] if s["id"] == source_id)
    source = source | {"supplement": {
        "description": "Spot-market (TPMERC 010) quotes outside BDI 02 for the BovDB years, which hold BDI 02 only.",
        "until": until, "rows": sum(check["added"] for check in checks),
        "inputs": [{"file": Path(p).name, "sha256": digest(p)} for p in cotahist_paths]}}
    manifest = base | {"sources": [source if s["id"] == source_id else s for s in base["sources"]],
                       "checks": [*base.get("checks", []), {"id": f"{source_id}_supplement", "against": "package",
                                                            "years": checks}],
                       "files": files, "exdates": exdate_file}
    write_manifest(folder / "manifest.json", manifest)
    return manifest


def write_manifest(path, manifest):
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def read_table(path, fields, expected):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        rows = csv.reader(stream)
        if tuple(next(rows)) != fields:
            raise ValueError(f"Unexpected columns: {path}")
        out = []
        for row in rows:
            if len(row) != len(fields):
                raise ValueError(f"Unexpected row in {path}")
            out.append(row)
    if len(out) != expected:
        raise ValueError(f"Row count mismatch: {path}")
    return out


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

    def checked_file(item):
        path = manifest_path.parent / item["file"]
        if digest(path) != item["sha256"]:
            raise ValueError(f"Checksum mismatch: {path}")
        return path

    def populate(db):
        years = set()
        numeric = {FIELDS.index(name) for name in ("open", "high", "low", "close", "trades", "quantity",
                                                    "volume", "quote_unit")}
        for file in manifest["files"]:
            year = file["year"]
            if not re.fullmatch(r"\d{4}", year) or year in years or file["file"] != f"{year}.csv.gz":
                raise ValueError(f"Invalid archive partition: {year}")
            years.add(year)
            path = checked_file(file)
            with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
                rows = csv.reader(stream)
                if tuple(next(rows)) != FIELDS:
                    raise ValueError(f"Unexpected archive columns: {path}")

                def checked():
                    for row in rows:
                        if len(row) != len(FIELDS) or row[6] not in sources or row[0][:4] != year:
                            raise ValueError(f"Unexpected row in {path}")
                        yield tuple(None if i in numeric and value == "" else value for i, value in enumerate(row))

                if insert(db, "quotes", checked()) != file["rows"]:
                    raise ValueError(f"Row count mismatch: {path}")
        exdates = manifest.get("exdates")
        if exdates:
            insert(db, "exdates", read_table(checked_file(exdates), EXDATE_FIELDS, exdates["rows"]))
        events = manifest.get("events")
        if events:
            rows = read_table(checked_file(events), EVENT_FIELDS, events["rows"])
            numbers = {EVENT_FIELDS.index(name) for name in ("value", "shares", "quoted_per_shares", "prior_close")}
            insert(db, "events", [tuple(None if i in numbers and value == "" else value
                                        for i, value in enumerate(row)) for row in rows])
        db.execute("CREATE INDEX exdates_ticker ON exdates(ticker, isin, ex)")
        db.execute("CREATE INDEX events_root ON events(root, type_stock, last_cum)")
        db.execute("INSERT INTO metadata VALUES ('manifest_sha256', ?)", (digest(manifest_path),))
        db.execute("INSERT INTO metadata VALUES ('public', ?)", ("1" if public else "0",))

    atomic_database(target, populate)


def finish(db):
    db.execute("CREATE INDEX quotes_ticker ON quotes(ticker, isin, day)")
    db.execute("CREATE INDEX quotes_day ON quotes(day)")
    db.execute(f"PRAGMA user_version = {VERSION}")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Quote database failed its integrity check")


def atomic_database(target, populate):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staging = Path(temp) / "quotes.sqlite"
        with closing(sqlite3.connect(staging)) as db, db:
            db.executescript(CREATE)
            populate(db)
            finish(db)
        staging.replace(target)


def cached_public_archive(manifest, folder):
    """Reuse a local public build only for the same versioned manifest."""
    checksum = digest(manifest)
    target = folder / f"br-quotes-v{VERSION}-{checksum}.sqlite"

    def matches():
        if not target.is_file():
            return False
        try:
            with closing(read_only(target)) as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                metadata = dict(db.execute("SELECT key, value FROM metadata"))
        except sqlite3.DatabaseError:
            return False
        return version == VERSION and metadata.get("manifest_sha256") == checksum and metadata.get("public") == "1"

    if not matches():
        try:
            build(manifest, target, public=True)
        except PermissionError:
            # Another generator may have finished the same build while this one was running.
            if not matches():
                raise
    return target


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
    extend = commands.add_parser("extend", help="New version from the current package and annual COTAHIST files")
    extend.add_argument("manifest", type=Path, help="Current package manifest (database/manifest.json)")
    extend.add_argument("folder", type=Path, help="New version folder")
    extend.add_argument("cotahist", type=Path, nargs="+", help="COTAHIST_A<year> .TXT or .ZIP, last year onward")
    supplement = commands.add_parser("supplement", help="Add spot quotes outside BDI 02 to the BovDB years")
    supplement.add_argument("manifest", type=Path, help="Current package manifest (database/manifest.json)")
    supplement.add_argument("folder", type=Path, help="New version folder")
    supplement.add_argument("cotahist", type=Path, nargs="+", help="COTAHIST_A<year> .TXT or .ZIP up to 2020")
    args = parser.parse_args()
    if args.command in ("package", "extend", "supplement"):
        args.folder.parent.mkdir(parents=True, exist_ok=True)
        if args.folder.exists():
            raise FileExistsError(f"Choose a new version folder: {args.folder}")
        with tempfile.TemporaryDirectory(dir=args.folder.parent) as temp:
            folder = Path(temp) / "package"
            if args.command == "package":
                create_package(args.inputs, folder)
            elif args.command == "extend":
                extend_package(args.manifest, args.cotahist, folder)
            else:
                supplement_package(args.manifest, args.cotahist, folder)
            folder.replace(args.folder)
    else:
        build(args.manifest, args.output, public=args.public)


if __name__ == "__main__":
    main()
