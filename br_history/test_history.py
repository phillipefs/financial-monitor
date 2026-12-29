import csv
import gzip
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import numpy as np
import pandas as pd

from br_history.archive import (
    EVENT_FIELDS, EXDATE_FIELDS, FIELDS, VERSION, build, cached_public_archive, create_package, digest, extend_package,
    supplement_package,
    parse_cotahist, read_only, write_table,
)
from br_history.events import normalize, normalize_record
from br_history.workflow import diff_ledger, promote, seal_overrides
from br_history.history import (
    COLUMNS, OHLC, HistoricalPrices, adjust_for_events, join_yahoo, select_quotes, yahoo_daily,
    yahoo_traded_close,
)


def bars(days, values):
    return pd.DataFrame([[v, v, v, v, 10] for v in values], index=days, columns=COLUMNS, dtype=float)


def cotahist_line(day, ticker, isin, close, *, market="010", bdi="02", unit=1, especi="ON  NM", dismes="100",
                  currency="R$"):
    record = [" "] * 245
    price = f"{round(close * 100):013d}"
    for start, value in {
        0: "01" + day.replace("-", ""), 10: bdi, 12: f"{ticker:<12}", 24: market, 39: f"{especi:<10}",
        52: f"{currency:<4}", 56: price, 69: price, 82: price, 108: price, 147: "00010",
        152: "000000000000001000", 170: "000000000000100000", 210: f"{unit:07d}", 230: f"{isin:<12}",
        242: f"{dismes:>3}",
    }.items():
        record[start:start + len(value)] = value
    return "".join(record) + "\n"


def bovdb_fixture(path, rows, events=()):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE ticker (id_ticker INT, id_company INT, ticker TEXT, id_type INT, codisi TEXT);
            CREATE TABLE price (id_ticker INTEGER, date TEXT, open REAL, high REAL, low REAL, average REAL,
                close REAL, buy_offer REAL, business INTEGER, sell_offer REAL, amount_stock INTEGER,
                volume REAL, factor REAL);
            CREATE TABLE event (id_event INTEGER PRIMARY KEY, description TEXT, ds_bovespa TEXT);
            CREATE TABLE eventprice (id_ticker INTEGER, date DATE, id_event INTEGER, factor REAL, applied INTEGER);
            INSERT INTO ticker VALUES (1, 1, 'OLDX3', 1, 'BROLDXACNOR1');
            INSERT INTO event VALUES (1, 'ex-dividendos', 'ED');
        """)
        db.executemany("INSERT INTO price VALUES (1, ?, ?, ?, ?, ?, ?, 0, 5, 0, 1000, 1000, 1)",
                       [(day, close, close, close, close, close) for day, close in rows])
        db.executemany("INSERT INTO eventprice VALUES (1, ?, 1, 0.9, 1)", [(day,) for day in events])


class ArchiveTest(unittest.TestCase):
    def test_cotahist_rows_are_per_share_standard_lot_in_reais(self):
        row = parse_cotahist(cotahist_line("2004-01-09", "BBAS3", "BRBBASACNOR3", 25.85, unit=1000,
                                           especi="ON  EG", dismes="174"), "s")
        self.assertEqual(row[:7], ("2004-01-09", "BBAS3", "BRBBASACNOR3", "010", "02", "R$", "s"))
        self.assertAlmostEqual(row[10], 0.02585)
        self.assertEqual(row[14:], (1000, "ON  EG", "174"))
        self.assertIsNone(parse_cotahist(cotahist_line("2004-01-09", "BBAS3F", "X", 1, market="020"), "s"))
        self.assertIsNone(parse_cotahist(cotahist_line("1994-06-01", "BBAS3", "X", 1, currency="CR$"), "s"))

    def test_package_checks_overlap_and_records_ex_dates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bovdb_fixture(root / "bovdb.db", [("2020-12-28", 10), ("2020-12-29", 10), ("2020-12-30", 11)],
                          events=["2020-12-28"])
            (root / "check.txt").write_text("".join(
                cotahist_line(day, "OLDX3", "BROLDXACNOR1", close, dismes="100")
                for day, close in [("2020-12-28", 10), ("2020-12-29", 10), ("2020-12-30", 11)]), encoding="latin-1")
            (root / "new.txt").write_text(
                cotahist_line("2021-01-04", "OLDX3", "BROLDXACNOR1", 11, dismes="100")
                + cotahist_line("2021-01-05", "OLDX3", "BROLDXACNOR1", 10, especi="ON  EJ", dismes="101")
                + cotahist_line("2021-01-05", "FUND11", "BRFUNDCTF000", 99, bdi="12"), encoding="latin-1")
            inputs = [
                {"id": "bovdb", "kind": "bovdb", "path": "bovdb.db", "until": "2020-12-30",
                 "publication": "approved", "publication_evidence": "fixture"},
                {"id": "cotahist", "kind": "cotahist", "paths": ["new.txt"], "from": "2021-01-01",
                 "publication": "approved", "publication_evidence": "fixture"},
                {"id": "check", "kind": "cotahist", "path": "check.txt", "check_against": "bovdb",
                 "publication": "local_review"},
            ]
            config = root / "inputs.json"
            config.write_text(json.dumps(inputs), encoding="utf-8")
            create_package(config, root / "pkg")
            manifest = json.loads((root / "pkg" / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["checks"][0]["mismatches"], 0)
            self.assertEqual([s["id"] for s in manifest["sources"]], ["bovdb", "cotahist"])
            build(root / "pkg" / "manifest.json", root / "quotes.sqlite", public=True)
            with closing(read_only(root / "quotes.sqlite")) as db:
                exdates = db.execute("SELECT last_cum, ex, kind, source FROM exdates ORDER BY ex").fetchall()
                funds = db.execute("SELECT count(*) FROM quotes WHERE bdi = '12'").fetchone()[0]
            # BovDB records the last cum-right session; COTAHIST marks the first ex session.
            self.assertEqual(exdates, [("2020-12-28", "2020-12-29", "ED", "bovdb"),
                                       ("2021-01-04", "2021-01-05", "EJ", "cotahist")])
            self.assertEqual(funds, 1)
            # Any different quote in the overlap fails the package.
            (root / "check.txt").write_text(cotahist_line("2020-12-29", "OLDX3", "BROLDXACNOR1", 9),
                                            encoding="latin-1")
            with self.assertRaisesRegex(ValueError, "Source check failed"):
                create_package(config, root / "pkg2")

    def test_supplement_adds_spot_quotes_outside_the_standard_lot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bovdb_fixture(root / "bovdb.db", [("2020-12-28", 10), ("2020-12-29", 10)])
            (root / "2021.txt").write_text(cotahist_line("2021-01-04", "OLDX3", "BROLDXACNOR1", 9), encoding="latin-1")
            (root / "inputs.json").write_text(json.dumps([
                {"id": "bovdb", "kind": "bovdb", "path": "bovdb.db", "until": "2020-12-30",
                 "publication": "approved", "publication_evidence": "fixture"},
                {"id": "cotahist", "kind": "cotahist", "paths": ["2021.txt"], "from": "2021-01-01",
                 "publication": "approved", "publication_evidence": "fixture"},
            ]), encoding="utf-8")
            create_package(root / "inputs.json", root / "pkg")
            base = json.loads((root / "pkg" / "manifest.json").read_text(encoding="utf-8"))
            # B3 lists the same share under its older code and, for the last session, under BDI 61 (META).
            (root / "COTAHIST_A2020.TXT").write_text("".join([
                cotahist_line("2020-12-28", "OLD 3", "BROLDXACNOR1", 10, dismes="100"),
                cotahist_line("2020-12-29", "OLD 3", "BROLDXACNOR1", 10, dismes="100"),
                cotahist_line("2020-12-30", "OLD 3", "BROLDXACNOR1", 9, bdi="61", especi="ON  ED", dismes="101"),
                cotahist_line("2020-12-30", "FUND11", "BRFUNDCTF000", 99, bdi="12"),
                cotahist_line("2020-12-30", "TWIN3", "BRTWINACNOR1", 5, bdi="61"),
                cotahist_line("2020-12-30", "TWIN3", "BRTWINACNOR1", 6, bdi="08"),
            ]), encoding="latin-1")
            manifest = supplement_package(root / "pkg" / "manifest.json", [root / "COTAHIST_A2020.TXT"], root / "next")
            self.assertEqual(manifest["files"][1], base["files"][1])
            self.assertEqual(manifest["checks"][-1]["years"][0] | {}, {"year": "2020", "common": 2, "mismatches": 0,
                                                                     "only_official": 0, "added": 2, "ambiguous": 2})
            build(root / "next" / "manifest.json", root / "next.sqlite", public=True)
            with closing(read_only(root / "next.sqlite")) as db:
                daily, _ = select_quotes(db, "OLDX3", "BROLDXACNOR1", "2020-01-01", "2021-12-31")
                exdates = db.execute("SELECT ticker, last_cum, ex, kind FROM exdates").fetchall()
                funds = db.execute("SELECT ticker, bdi FROM quotes WHERE isin = 'BRFUNDCTF000'").fetchall()
            self.assertEqual(list(daily.Close), [10, 10, 9, 9])
            self.assertEqual(exdates, [("OLDX3", "2020-12-29", "2020-12-30", "ED")])
            self.assertEqual(funds, [("FUND11", "12")])
            (root / "COTAHIST_A2020.TXT").write_text(
                cotahist_line("2020-12-28", "OLD 3", "BROLDXACNOR1", 12), encoding="latin-1")
            with self.assertRaisesRegex(ValueError, "differ from the package in 2020"):
                supplement_package(root / "pkg" / "manifest.json", [root / "COTAHIST_A2020.TXT"], root / "bad")

    def test_extend_needs_only_the_new_annual_file(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bovdb_fixture(root / "bovdb.db", [("2020-12-29", 10), ("2020-12-30", 11)], events=["2020-12-29"])
            year_2021 = [cotahist_line("2021-01-04", "OLDX3", "BROLDXACNOR1", 11, dismes="100"),
                         cotahist_line("2021-01-05", "OLDX3", "BROLDXACNOR1", 10, especi="ON  EJ", dismes="101")]
            (root / "partial.txt").write_text("".join(year_2021), encoding="latin-1")
            (root / "inputs.json").write_text(json.dumps([
                {"id": "bovdb", "kind": "bovdb", "path": "bovdb.db", "until": "2020-12-30",
                 "publication": "approved", "publication_evidence": "fixture"},
                {"id": "cotahist", "kind": "cotahist", "paths": ["partial.txt"], "from": "2021-01-01",
                 "publication": "approved", "publication_evidence": "fixture"},
            ]), encoding="utf-8")
            create_package(root / "inputs.json", root / "pkg")
            base = json.loads((root / "pkg" / "manifest.json").read_text(encoding="utf-8"))
            (root / "bovdb.db").unlink()  # the original sources are no longer needed
            complete = year_2021 + [cotahist_line("2021-01-06", "OLDX3", "BROLDXACNOR1", 9, especi="ON  ED",
                                                  dismes="102")]
            (root / "COTAHIST_A2021.TXT").write_text("".join(complete), encoding="latin-1")
            (root / "COTAHIST_A2022.TXT").write_text(
                cotahist_line("2022-01-03", "OLDX3", "BROLDXACNOR1", 9, dismes="102"), encoding="latin-1")
            manifest = extend_package(root / "pkg" / "manifest.json",
                                      [root / "COTAHIST_A2021.TXT", root / "COTAHIST_A2022.TXT"], root / "next")
            self.assertEqual(manifest["files"][0], base["files"][0])
            self.assertEqual([f["rows"] for f in manifest["files"]], [2, 3, 1])
            build(root / "next" / "manifest.json", root / "next.sqlite", public=True)
            with closing(read_only(root / "next.sqlite")) as db:
                exdates = db.execute("SELECT last_cum, ex, kind, source FROM exdates ORDER BY ex").fetchall()
            self.assertEqual(exdates, [("2020-12-29", "2020-12-30", "ED", "bovdb"),
                                       ("2021-01-04", "2021-01-05", "EJ", "cotahist"),
                                       ("2021-01-05", "2021-01-06", "ED", "cotahist")])
            self.assertEqual(manifest["sources"][1]["rows"], 4)
            self.assertEqual(manifest["checks"][-1]["common"], 2)
            # Up to the package's last session the new file must hold exactly its quotes; older years stay frozen.
            (root / "COTAHIST_A2021.TXT").write_text(
                cotahist_line("2021-01-04", "OLDX3", "BROLDXACNOR1", 12, dismes="100") + complete[1], encoding="latin-1")
            with self.assertRaisesRegex(ValueError, "1 of 2 differ or are missing, 1 are new"):
                extend_package(root / "pkg" / "manifest.json", [root / "COTAHIST_A2021.TXT"], root / "bad")
            (root / "COTAHIST_A2021.TXT").write_text(
                "".join(complete) + cotahist_line("2021-01-05", "NEWX3", "BRNEWXACNOR1", 5), encoding="latin-1")
            with self.assertRaisesRegex(ValueError, "0 of 2 differ or are missing, 1 are new"):
                extend_package(root / "pkg" / "manifest.json", [root / "COTAHIST_A2021.TXT"], root / "extra")
            (root / "COTAHIST_A2020.TXT").write_text(
                cotahist_line("2020-12-30", "OLDX3", "BROLDXACNOR1", 11), encoding="latin-1")
            with self.assertRaisesRegex(ValueError, "last year"):
                extend_package(root / "pkg" / "manifest.json", [root / "COTAHIST_A2020.TXT"], root / "old")

    def test_build_verifies_checksums_publication_and_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            partition = root / "2024.csv.gz"
            with gzip.open(partition, "wt", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(FIELDS)
                writer.writerow(["2024-01-02", "OUTX11", "BROUTX", "010", "12", "R$", "s",
                                 5, 6, 4, 5, 1, 5, 25, 1, "CI", "100"])
            exdates = write_table(root / "exdates.csv.gz", EXDATE_FIELDS, [])
            manifest = root / "manifest.json"
            payload = {"version": VERSION, "sources": [{"id": "s", "publication": "local_review"}],
                       "files": [{"file": partition.name, "rows": 1, "year": "2024", "sha256": digest(partition)}],
                       "exdates": exdates}
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "publication"):
                build(manifest, root / "local.sqlite", public=True)
            build(manifest, root / "local.sqlite")
            original = partition.read_bytes()
            partition.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "Checksum"):
                build(manifest, root / "other.sqlite")
            partition.write_bytes(original)
            payload["sources"][0].update(publication="approved", publication_evidence="fixture")
            manifest.write_text(json.dumps(payload), encoding="utf-8")
            cached = cached_public_archive(manifest, root / "cache")
            built_at = cached.stat().st_mtime_ns
            self.assertEqual(cached_public_archive(manifest, root / "cache"), cached)
            self.assertEqual(cached.stat().st_mtime_ns, built_at)
            with closing(read_only(cached)) as db:
                daily, notes = select_quotes(db, "OUTX11", "BROUTX", "2024-01-01", "2024-12-31")
            self.assertEqual(daily.Close.iloc[0], 5)


class EventsTest(unittest.TestCase):
    def test_b3_records_normalize_units_ratios_and_recent_cash(self):
        record = {"root": "BBAS", "retrieved": "2026-12-27", "cash": [
            {"typeStock": "PN", "valueCash": "0,1237", "corporateAction": "DIVIDENDO", "lastDatePriorEx": "29/09/1997",
             "closingPricePriorExDate": "12,39", "quotedPerShares": "1000", "dateApproval": "29/09/1997"},
            {"typeStock": "ON", "valueCash": "0,5", "corporateAction": "REST CAP DIN", "lastDatePriorEx": "01/02/2021",
             "closingPricePriorExDate": "20", "quotedPerShares": "1", "dateApproval": "01/01/2021"},
        ], "supplement": {
            "cashDividends": [
                {"isinCode": "BRBBASACNOR3", "label": "JRS CAP PROPRIO", "rate": "0,10", "lastDatePrior": "01/09/2026"},
                {"isinCode": "BRBBASACNOR3", "label": "REST CAP DIN", "rate": "0,50", "lastDatePrior": "01/02/2021"},
            ],
            "stockDividends": [
                {"label": "DESDOBRAMENTO", "factor": "100,0", "isinCode": "BRBBASACNOR3", "lastDatePrior": "15/04/2024"},
                {"label": "GRUPAMENTO", "factor": "0,001", "isinCode": "BRBBASACNOR3", "lastDatePrior": "23/01/2004"},
                {"label": "BONIFICACAO", "factor": "3,0", "isinCode": "BRBBASACNOR3", "lastDatePrior": "23/12/2025"},
                {"label": "CIS RED CAP", "factor": "100,0", "isinCode": "BRBBASACNOR3", "lastDatePrior": "01/10/2021"},
            ],
            "subscriptions": [{"isinCode": "BRBBASACNOR3", "label": "SUBSCRICAO", "percentage": "9,6",
                               "priceUnit": "22,26", "lastDatePrior": "12/07/2004"}],
        }}
        rows = {(r[3], r[5]): dict(zip(EVENT_FIELDS, r)) for r in normalize_record(record)}
        old = rows[("DIVIDENDO", "1997-09-29")]
        self.assertAlmostEqual(old["value"], 0.0001237)
        self.assertAlmostEqual(old["prior_close"], 0.01239)
        self.assertEqual(rows[("REST CAP DIN", "2021-02-01")]["kind"], "cash")
        self.assertEqual(sum(1 for key in rows if key == ("REST CAP DIN", "2021-02-01")), 1)
        self.assertEqual(rows[("JRS CAP PROPRIO", "2026-09-01")]["type_stock"], "ON")
        self.assertEqual(rows[("DESDOBRAMENTO", "2024-04-15")]["shares"], 2)
        self.assertEqual(rows[("GRUPAMENTO", "2004-01-23")]["shares"], 0.001)
        self.assertAlmostEqual(rows[("BONIFICACAO", "2025-12-23")]["shares"], 1.03)
        self.assertEqual(rows[("CIS RED CAP", "2021-10-01")]["kind"], "other")
        self.assertAlmostEqual(rows[("SUBSCRICAO", "2004-07-12")]["shares"], 0.096)

    def test_installments_of_one_distribution_add_up(self):
        # CMIG's December 2023 interest on equity: R$ 0.601 per share in two installments, two identical rows.
        row = {"typeStock": "PN", "valueCash": "0,30051039777", "corporateAction": "JRS CAP PROPRIO",
               "lastDatePriorEx": "21/12/2023", "closingPricePriorExDate": "11,49", "quotedPerShares": "1",
               "dateApproval": "14/12/2023"}
        recent = {"isinCode": "BRCMIGACNPR3", "label": "JRS CAP PROPRIO", "rate": "0,11359686721",
                  "lastDatePrior": "22/12/2026", "approvedOn": "10/12/2026"}
        listed = {"isinCode": "BRCMIGACNPR3", "label": "JRS CAP PROPRIO", "rate": "0,30051039777",
                  "lastDatePrior": "21/12/2023", "approvedOn": "14/12/2023", "paymentDate": "30/06/2024"}
        record = {"root": "CMIG", "retrieved": "2026-12-27", "cash": [row, dict(row)], "supplement": {
            "cashDividends": [recent | {"paymentDate": "30/06/2027"}, recent | {"paymentDate": "30/12/2027"},
                              listed, listed | {"paymentDate": "30/12/2024"}]}}
        rows = {r[5]: dict(zip(EVENT_FIELDS, r)) for r in normalize_record(record)}
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(rows["2023-12-21"]["value"], 0.60102079554)
        self.assertTrue(rows["2023-12-21"]["source"].endswith("GetListedCashDividends (2 installments)"))
        self.assertAlmostEqual(rows["2026-12-22"]["value"], 0.22719373442)


class HistoryTest(unittest.TestCase):
    def test_ex_date_scales_all_price_fields_and_split_volume(self):
        days = pd.bdate_range("2020-03-10", periods=4)
        raw = bars(days, [39.61, 36.19, 31.25, 36.49])
        ex = {"2020-03-12": {"cash": 0.18142052744, "evidence": "fixture"}}
        revised = adjust_for_events(raw, ex)
        self.assertAlmostEqual(revised.Close.pct_change().iloc[2] * 100, -13.21512690)
        pd.testing.assert_series_equal(raw.iloc[-1], revised.iloc[-1], check_dtype=False)
        split = adjust_for_events(raw, {"2020-03-12": {"shares": 2.5, "evidence": "fixture"}})
        self.assertAlmostEqual(split.Open.iloc[1], 36.19 / 2.5)
        self.assertEqual(split.Volume.iloc[1], 25)
        with self.assertRaises(ValueError):
            adjust_for_events(raw, {"2020-03-12": {"cash": 50, "evidence": "fixture"}})
        with self.assertRaises(ValueError):
            adjust_for_events(raw, {"2020-03-12": {"cash": -1, "evidence": "fixture"}})

    def test_yahoo_ohlc_tolerates_only_float_roundoff(self):
        days = pd.bdate_range("2014-01-23", periods=4)
        incoming = bars(days, [6.22280502319336, 6, 6, 6])
        incoming.loc[days[0], "Close"] = 6.222805023193359
        incoming.loc[days[1], "Close"] = 6.001
        incoming.loc[days[2], "Volume"] = 0
        incoming.loc[days[3], "High"] = float("nan")
        checked = yahoo_daily(incoming)
        self.assertEqual(checked.index.tolist(), [days[0]])
        self.assertEqual(checked["Low"].iloc[0], incoming.loc[days[0], "Close"])

    def test_seam_tolerates_a_stray_close_but_not_a_basis_change(self):
        days = pd.bdate_range("2024-01-01", periods=140)
        archive = bars(days[:130], range(100, 230))
        yahoo = bars(days, range(200, 480, 2))
        yahoo.loc[days[100], OHLC] *= 1.02
        joined, reviews = join_yahoo(archive, yahoo, days)
        self.assertTrue(reviews["tail"]["ok"])
        self.assertEqual(reviews["tail"]["outliers"], 1)
        self.assertEqual(reviews["tail"]["added"], 10)
        self.assertEqual(joined["Close"].iloc[-1], yahoo["Close"].iloc[-1])
        # A distribution only Yahoo knows shifts every earlier session of the overlap.
        shifted = yahoo.copy()
        shifted.loc[:days[120], OHLC] *= 0.98
        joined, reviews = join_yahoo(archive, shifted, days)
        self.assertFalse(reviews["tail"]["ok"])
        pd.testing.assert_frame_equal(archive, joined)

    def test_traded_seam_ignores_distributions_one_source_lacks(self):
        days = pd.bdate_range("2024-01-01", periods=140)
        raw = pd.Series(np.arange(100.0, 240.0), index=days)

        def yahoo_with(dividends):
            # Yahoo's adjusted bars: each dividend scales the closes before its ex-date.
            factor = pd.Series(1.0, index=days)
            for i, cash in dividends.items():
                factor.iloc[:i] *= 1 - cash / raw.iloc[i - 1]
            frame = bars(days, raw * factor)
            frame["Dividends"] = 0.0
            for i, cash in dividends.items():
                frame.iloc[i, frame.columns.get_loc("Dividends")] = cash
            frame["Stock Splits"] = 0.0
            return frame

        # The archive ends on day 129 and already applied a distribution going ex on that day.
        nominal = raw.iloc[:130]
        archive = adjust_for_events(bars(days[:130], nominal), {str(days[129].date()): {
            "cash": 2.0, "evidence": "ledger"}})
        # Yahoo lacks it and knows a later one (ex on day 135): the seam scales by that one only.
        yahoo = yahoo_with({135: 3.0})
        joined, review = join_yahoo(archive, yahoo, days, archive_traded=nominal)
        self.assertTrue(review["tail"]["ok"])
        self.assertAlmostEqual(review["tail"]["scale"], 1 - 3.0 / raw.iloc[134])
        self.assertEqual(review["tail"]["added"], 10)
        self.assertAlmostEqual(joined["Close"].iloc[129], yahoo["Close"].iloc[129])
        self.assertAlmostEqual(joined["Close"].iloc[128] / joined["Close"].iloc[129],
                               archive["Close"].iloc[128] / archive["Close"].iloc[129])
        # Prints that disagree in three of the last five sessions keep the archive alone.
        misprinted = yahoo.copy()
        misprinted.loc[days[125:128], OHLC] *= 1.02
        joined, review = join_yahoo(archive, misprinted, days, archive_traded=nominal)
        self.assertFalse(review["tail"]["ok"])
        pd.testing.assert_frame_equal(archive, joined)

    def test_ex_date_without_a_bar_yet_still_counts(self):
        # On the ex-date's morning Yahoo lists the dividend on a row without prices (yfinance
        # appends one for an event after the last bar) and already adjusted every earlier close.
        days = pd.bdate_range("2024-01-01", periods=136)
        raw = pd.Series(np.arange(100.0, 235.0), index=days[:135])
        cash = 3.0
        yahoo = bars(days[:135], raw * (1 - cash / raw.iloc[-1]))
        yahoo.loc[days[135]] = np.nan
        yahoo["Dividends"] = 0.0
        yahoo["Stock Splits"] = 0.0
        yahoo.loc[days[135], ["Dividends", "Volume"]] = [cash, 0.0]
        traded = yahoo_traded_close(yahoo)
        pd.testing.assert_series_equal(traded, raw, check_names=False, check_freq=False)
        # The seam on traded prices therefore holds and the archive takes Yahoo's basis.
        archive = bars(days[:130], raw.iloc[:130])
        joined, review = join_yahoo(archive, yahoo, days, archive_traded=raw.iloc[:130])
        self.assertTrue(review["tail"]["ok"])
        self.assertEqual(review["tail"]["added"], 5)
        self.assertAlmostEqual(joined["Close"].iloc[129], yahoo["Close"].iloc[129])

    def test_missing_yahoo_preserves_reviewed_archive(self):
        days = pd.bdate_range("2024-01-01", periods=65)
        archive = bars(days, range(100, 165))
        combined, review = join_yahoo(archive, None, days)
        self.assertFalse(review["tail"]["ok"])
        pd.testing.assert_frame_equal(combined, archive)

    def test_lineage_ledger_and_rights_issue(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            days = pd.bdate_range("2012-01-02", periods=320)
            rows = []
            for i, day in enumerate(days):
                old = i < 200
                price = 50.0 if old else 10.0
                rows.append([str(day.date()), "OLDX3" if old else "NEWX3", "BROLDXACNOR1" if old else "BRNEWXACNOR1",
                             "010", "02", "R$", "s", price, price, price, price, 5, 100, 1000, 1, "ON", "1"])
            files = []
            for year in ("2012", "2013"):
                partition = root / f"{year}.csv.gz"
                part = [row for row in rows if row[0].startswith(year)]
                with gzip.open(partition, "wt", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(FIELDS)
                    writer.writerows(part)
                files.append({"file": partition.name, "rows": len(part), "year": year, "sha256": digest(partition)})
            cum = str(days[249].date())
            events = write_table(root / "events.csv.gz", EVENT_FIELDS, [
                ("NEWX", "ON", "", "DIVIDENDO", "cash", cum, 1.0, "", 1, 10.0, cum, "fixture", "2026-12-27"),
                ("NEWX", "ON", "BRNEWXACNOR1", "SUBSCRICAO", "subscription", str(days[279].date()), 5.0, 0.5,
                 "", "", cum, "fixture", "2026-12-27"),
            ])
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "version": VERSION, "sources": [{"id": "s", "publication": "local_review"}],
                "files": files, "exdates": write_table(root / "exdates.csv.gz", EXDATE_FIELDS, []), "events": events,
            }), encoding="utf-8")
            build(manifest, root / "quotes.sqlite")
            anchor = str((days[0] - pd.Timedelta(days=days[0].weekday())).date())
            registry = {"version": VERSION, "manifest_sha256": digest(manifest), "assets": {"NEWX3.SA": {
                "start": anchor, "end": str(days[-1].date()), "anchor": anchor, "review": "fixture",
                "lineage": [{"ticker": "OLDX3", "isin": "BROLDXACNOR1", "until": str(days[199].date()), "evidence": "x"},
                            {"ticker": "NEWX3", "isin": "BRNEWXACNOR1", "from": str(days[200].date()),
                             "conversion": 5, "evidence": "Each OLDX3 became 5 NEWX3"}],
                "b3_events": [{"root": "NEWX", "type": "ON"}],
            }}}
            history = HistoricalPrices(root / "quotes.sqlite", registry)
            daily, summary = history.cache["NEWX3.SA"]
            # Conversion 1:5, then a 10% cash distribution, then rights 50% at R$ 5 when the close is R$ 10:
            # (10 + 0.5 * 5) / (1.5 * 10) = 0.8333.
            rights = (10 + 0.5 * 5) / (1.5 * 10)
            self.assertAlmostEqual(daily.Close.iloc[0], 50 / 5 * 0.9 * rights)
            self.assertAlmostEqual(daily.Close.iloc[260], 10 * rights)
            self.assertEqual(daily.Close.iloc[-1], 10)
            self.assertEqual(summary["rights_issues"], 1)
            self.assertEqual(summary["source_counts"], {"s": 320})
            self.assertEqual(history.coverage("NEWX3.SA"), (str(days[0].date()), ""))

    def test_reviewed_rights_after_a_bonus_of_the_same_day(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            days = pd.bdate_range("2012-01-02", periods=300)
            rows = [[str(day.date()), "BONX4", "BRBONXACNPR1", "010", "02", "R$", "s", *[11.0 if i < 150 else 10.0] * 4,
                     5, 100, 1000, 1, "PN", "1"] for i, day in enumerate(days)]
            files = []
            for year in ("2012", "2013"):
                partition = root / f"{year}.csv.gz"
                part = [row for row in rows if row[0].startswith(year)]
                with gzip.open(partition, "wt", encoding="utf-8", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(FIELDS)
                    writer.writerows(part)
                files.append({"file": partition.name, "rows": len(part), "year": year, "sha256": digest(partition)})
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "version": VERSION, "sources": [{"id": "s", "publication": "local_review"}], "files": files,
                "exdates": write_table(root / "exdates.csv.gz", EXDATE_FIELDS, []),
                "events": write_table(root / "events.csv.gz", EVENT_FIELDS, []),
            }), encoding="utf-8")
            build(manifest, root / "quotes.sqlite")
            anchor = str((days[0] - pd.Timedelta(days=days[0].weekday())).date())
            bonus, later = str(days[150].date()), str(days[250].date())
            registry = {"version": VERSION, "manifest_sha256": digest(manifest), "assets": {"BONX4.SA": {
                "start": anchor, "end": str(days[-1].date()), "anchor": anchor, "review": "fixture",
                "lineage": [{"ticker": "BONX4", "isin": "BRBONXACNPR1"}], "b3_events": [],
                "share_events": {bonus: {"shares": 1.1, "evidence": "10% bonus"}},
                "rights": {bonus: {"ratio": 0.1, "price": 5.0, "evidence": "10% of the post-bonus position at R$ 5"},
                           later: {"ratio": 0.1, "price": 12.0, "evidence": "above the close: not taken up"}},
            }}}
            daily, summary = HistoricalPrices(root / "quotes.sqlite", registry).cache["BONX4.SA"]
            # One old share becomes 1.1, then subscribes 0.11 more at R$ 5:
            # (11 + 1.1 * 0.1 * 5) / (1.1 * 1.1 * 11) per old share.
            self.assertAlmostEqual(daily.Close.iloc[0], 11 * (1 + 0.55 / 11) / 1.21)
            self.assertEqual(daily.Close.iloc[-1], 10)
            self.assertEqual(summary["rights_issues"], 1)


class ReviewTest(unittest.TestCase):
    def test_liquidity_anchor_and_simple_ratios(self):
        from br_history.review import coverage_start, liquidity_anchor, nice, thin_windows
        # Trades every 70 business days (14 weeks), then every day: the history starts after the last gap.
        sparse = pd.bdate_range("2000-01-03", "2002-12-31")[::70]
        dense = pd.bdate_range("2003-01-06", "2006-12-29")
        # The last sparse trade is within 13 weeks of the dense period, so the history starts at its week.
        last_sparse_week = sparse[-1] - pd.Timedelta(days=sparse[-1].weekday())
        self.assertLess((dense[0] - sparse[-1]).days, 13 * 7)
        self.assertEqual(liquidity_anchor(sparse.append(dense)), last_sparse_week.strftime("%Y-%m-%d"))
        self.assertIsNone(liquidity_anchor(sparse))
        # Gaps shorter than 13 weeks do not move the start, but thin windows are reported.
        every_eighth = pd.bdate_range("2000-01-03", "2002-12-31")[::40]
        self.assertEqual(liquidity_anchor(every_eighth.append(dense)), "2000-01-03")
        share, years = thin_windows(every_eighth.append(dense), "2000-01-03")
        self.assertLess(share, 0.8)
        self.assertIn(2001, years)
        self.assertEqual(nice(1 / 0.0995), 10)
        self.assertEqual(nice(1 / 997), 0.001)
        self.assertEqual(nice(1.408), 1.4)
        marks = [(pd.Timestamp("2004-02-13"), False), (pd.Timestamp("2004-07-26"), False),
                 (pd.Timestamp("2004-09-01"), True), (pd.Timestamp("2006-07-26"), False)]
        self.assertEqual(coverage_start(marks), pd.Timestamp("2004-07-27"))

    def test_a_listed_ratio_beats_the_opening_gap_unless_the_week_contradicts_it(self):
        from br_history.review import share_events
        days = pd.bdate_range("2016-03-01", periods=20)
        ex = days[10]
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE events (last_cum, shares, label, isin, kind)")
        db.execute("CREATE TABLE exdates (ex, kind, isin)")
        db.execute("INSERT INTO exdates VALUES (?, 'EG', 'BRVULCACNOR2')", (str(ex.date()),))
        # B3 lists the 4:1 reverse split for both classes of the lineage: it counts once.
        db.executemany("INSERT INTO events VALUES (?, 0.25, 'GRUPAMENTO', ?, 'shares')",
                       [(str(days[9].date()), "BRVULCACNOR2"), (str(days[9].date()), "BRVULCACNPR0")])
        segments = [{"isin": "BRVULCACNOR2"}, {"isin": "BRVULCACNPR0"}]
        # VULC3 2016: R$ 0.40 before; a 300-share opening print at R$ 1.99 fits 5:1, the week after trades
        # near R$ 1.40, which fits 4:1.
        close = [0.40] * 10 + [1.60] + [1.40] * 9
        opens = [0.40] * 10 + [1.99] + [1.40] * 9
        daily = pd.DataFrame({"Open": opens, "Close": close}, index=days)
        accepted, _ = share_events(db, daily, segments, days, {str(ex.date()): 0.25})
        self.assertEqual(accepted[str(ex.date())]["shares"], 0.25)
        self.assertEqual(accepted[str(ex.date())]["evidence"].count("GRUPAMENTO"), 1)
        # A listed ratio the week contradicts (Yahoo's x0.05 for a 100:1 reverse split) leaves the inference.
        db.execute("DELETE FROM events")
        daily = pd.DataFrame({"Open": [0.40] * 10 + [40.0] * 10, "Close": [0.40] * 10 + [40.0] * 10}, index=days)
        accepted, _ = share_events(db, daily, segments, days, {str(ex.date()): 0.05})
        self.assertEqual(accepted[str(ex.date())]["shares"], 0.01)

    def test_ledger_matches_a_shifted_record_date_without_trades_between(self):
        from br_history.review import ledger_coverage
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE exdates (ticker, isin, last_cum, ex, kind, source)")
        db.executemany("INSERT INTO exdates VALUES ('GEPA4', 'BRGEPAACNPR9', ?, ?, 'ED', 'bovdb')",
                       [("2016-10-10", "2016-10-11"), ("2017-04-25", "2017-04-26")])
        segments = [{"ticker": "GEPA4", "isin": "BRGEPAACNPR9"}]
        # B3 records both distributions 16 and 3 days after the exchange's ex-dates.
        events = {"2016-10-27": {"cash": 1.0}, "2017-04-29": {"cash": 1.0}}
        idle = pd.DatetimeIndex(["2016-10-03", "2016-11-04", "2017-04-20", "2017-05-05"])
        busy = idle.append(pd.DatetimeIndex(["2016-10-17"])).sort_values()
        span = (pd.Timestamp("2016-01-01"), pd.Timestamp("2017-12-31"))
        self.assertEqual([m for _, m in ledger_coverage(db, segments, events, *span, idle)], [True, True])
        # A trade between the two dates would land the adjustment on the wrong side of it.
        self.assertEqual([m for _, m in ledger_coverage(db, segments, events, *span, busy)], [False, True])

    def test_long_runs_without_trades_are_critical(self):
        from generate_dashboard import _dd_quality
        weeks = pd.date_range("2020-01-06", periods=80, freq="7D")
        frame = pd.DataFrame({"Close": 10.0, "Volume": 1.0, "Filled": False}, index=weeks)
        frame.loc[weeks[10:40], "Filled"] = True
        codes = {note["code"]: note for note in _dd_quality(frame, {}, None)}
        self.assertEqual(codes["ILLIQUID_GAP"]["level"], "critical")
        self.assertIn("30 consecutive weeks", codes["ILLIQUID_GAP"]["text"])
        frame["Filled"] = False
        self.assertNotIn("ILLIQUID_GAP", {note["code"] for note in _dd_quality(frame, {}, None)})


class WorkflowTest(unittest.TestCase):
    @staticmethod
    def event(root, value, retrieved="2026-12-27"):
        return (root, "PN", "", "DIVIDENDO", "cash", "2025-04-30", value, None, 1.0, 10.0, "2025-04-30", "B3", retrieved)

    def test_ledger_diff_ignores_retrieval_dates_and_flags_new_issuers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            write_table(root / "old.csv.gz", EVENT_FIELDS, [self.event("CMIG", 0.3)])
            write_table(root / "same.csv.gz", EVENT_FIELDS, [self.event("CMIG", 0.3, "2026-12-28")])
            write_table(root / "new.csv.gz", EVENT_FIELDS,
                        [self.event("CMIG", 0.6, "2026-12-28"), self.event("PINE", 0.1)])
            self.assertEqual(diff_ledger(root / "old.csv.gz", root / "same.csv.gz"), {})
            report = diff_ledger(root / "old.csv.gz", root / "new.csv.gz", until="2026-12-23")
            self.assertTrue(report["PINE"]["new_issuer"])
            self.assertEqual((report["CMIG"]["added"], report["CMIG"]["removed"], report["CMIG"]["archived"]), (1, 1, 2))

    def test_normalize_refuses_a_cache_without_current_issuers(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "cache").mkdir()
            (root / "cache" / "PINE.json").write_text(json.dumps({"root": "PINE", "retrieved": "2026-12-28"}))
            (root / "manifest.json").write_text(json.dumps({"events": {"issuers": ["CMIG", "PINE"]}}))
            with self.assertRaisesRegex(ValueError, "CMIG"):
                normalize(root / "cache", root / "manifest.json")

    def test_promote_registers_a_new_asset_and_refuses_changes_to_approved_ones(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            package, database = root / "pkg", root / "database"
            package.mkdir()
            database.mkdir()
            files = [write_table(package / "2026.csv.gz", FIELDS, []),
                     write_table(package / "exdates.csv.gz", EXDATE_FIELDS, [])]
            events = write_table(package / "events.csv.gz", EVENT_FIELDS, [self.event("PINE", 0.1)])
            (package / "manifest.json").write_text(json.dumps(
                {"version": VERSION, "files": [files[0] | {"year": "2026"}], "exdates": files[1], "events": events}))
            write_table(database / "events.csv.gz", EVENT_FIELDS, [])
            rule = {"start": "2007-04-02", "end": "2026-12-23", "anchor": "2007-04-02", "review": "old"}
            registry, anchors = root / "approved.json", root / "anchors.json"
            registry.write_text(json.dumps({"version": VERSION, "manifest_sha256": "old", "assets": {"AAA3.SA": rule},
                                            "pending": {"PINE4.SA": "not reviewed"}}, indent=1) + "\n")
            anchors.write_bytes(json.dumps({"anchors": {"ZZZ3": "2000-01-03", "AAA3": "2007-04-02"}},
                                           indent=2).replace("\n", "\r\n").encode() + b"\r\n")
            preview = root / "preview.json"
            new_rule = dict(rule, anchor="2008-01-07", start="2008-01-07")
            entry = {"manifest_sha256": digest(package / "manifest.json"), "decisions": {},
                     "assets": {"AAA3.SA": dict(rule, review="new"), "PINE4.SA": new_rule}}
            preview.write_text(json.dumps(entry))
            paths = {"database": database, "registry": registry, "anchors_path": anchors}
            with self.assertRaisesRegex(ValueError, "Not approved"):
                promote(package, preview, ["XXXX3.SA"], **paths)
            promote(package, preview, ["PINE4.SA"], **paths)
            saved = json.loads(registry.read_text())
            self.assertEqual(saved["manifest_sha256"], entry["manifest_sha256"])
            self.assertEqual(saved["assets"]["PINE4.SA"]["anchor"], "2008-01-07")
            self.assertEqual(saved["assets"]["AAA3.SA"]["review"], "old")
            self.assertNotIn("PINE4.SA", saved["pending"])
            self.assertEqual(list(json.loads(anchors.read_text())["anchors"]), ["AAA3", "PINE4", "ZZZ3"])
            self.assertIn(b"\r\n", anchors.read_bytes())
            self.assertEqual(digest(database / "events.csv.gz"), events["sha256"])
            entry["assets"]["AAA3.SA"] = dict(rule, anchor="2009-01-05")
            preview.write_text(json.dumps(entry))
            with self.assertRaisesRegex(ValueError, "changes approved assets"):
                promote(package, preview, ["PINE4.SA"], **paths)
            promote(package, preview, [], keep=["AAA3.SA"], **paths)
            self.assertEqual(json.loads(registry.read_text())["assets"]["AAA3.SA"]["anchor"], "2007-04-02")
            # A replaced asset whose new start is a decision needs the owner's words, which are recorded.
            entry["decisions"] = {"AAA3.SA": "history_start is registered later."}
            preview.write_text(json.dumps(entry))
            with self.assertRaisesRegex(ValueError, "owner's decision"):
                promote(package, preview, [], replace_existing=True, **paths)
            result = promote(package, preview, [], replace_existing=True, decision="Approved.", today="2026-12-28",
                             **paths)
            saved = json.loads(registry.read_text())
            self.assertEqual(result["replaced"], ["AAA3.SA"])
            self.assertEqual(saved["assets"]["AAA3.SA"]["anchor"], "2009-01-05")
            self.assertEqual(json.loads(anchors.read_text())["anchors"]["AAA3"], "2009-01-05")
            self.assertEqual(saved["owner_decisions"]["assets"]["AAA3.SA"],
                             "history_start is registered later. Owner, 2026-12-28: Approved.")

    def test_seal_records_only_a_changed_overrides_file(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            (package / "freeze").mkdir()
            (package / "scoring.py").write_bytes(b"x = 1\r\n")
            (package / "overrides.json").write_bytes(b'{"tickers": {}}\r\n')
            sha = lambda name: hashlib.sha256((package / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            files = {name: sha(name) for name in ("overrides.json", "scoring.py")}
            runtime = package / "freeze" / "runtime_candidate.json"
            runtime.write_text(json.dumps({"files": files, "frozen_code_sha256": "old"}, indent=1))
            with self.assertRaisesRegex(ValueError, "changed: nothing"):
                seal_overrides(package)
            (package / "overrides.json").write_bytes(b'{"tickers": {"PINE4.SA": {"model": "bank"}}}\r\n')
            sealed = seal_overrides(package)
            code = hashlib.sha256()
            for name in sorted(files):
                code.update(name.encode())
                code.update(sha(name).encode())
            saved = json.loads(runtime.read_text())
            self.assertEqual(saved["files"]["overrides.json"], sha("overrides.json"))
            self.assertEqual(saved["frozen_code_sha256"], code.hexdigest())
            self.assertEqual(sealed["frozen_code_sha256"], code.hexdigest())
            (package / "scoring.py").write_bytes(b"x = 2\r\n")
            with self.assertRaisesRegex(ValueError, "scoring.py"):
                seal_overrides(package)


if __name__ == "__main__":
    unittest.main()
