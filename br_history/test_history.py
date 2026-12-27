import csv
import gzip
import json
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

import pandas as pd

from br_history.archive import FIELDS, build, digest, input_rows, read_only
from br_history.history import COLUMNS, OHLC, HistoricalPrices, adjust_for_events, calibrate_archive, join_yahoo, select_quotes


def bars(days, values):
    return pd.DataFrame([[v, v, v, v, 10] for v in values], index=days, columns=COLUMNS)


class HistoryTest(unittest.TestCase):
    def test_native_cotahist_trade_fields(self):
        record = [" "] * 245
        for start, value in {
            0: "0120200312", 10: "02WEGE3       010", 52: "R$  ",
            56: "0000000002570", 69: "0000000002600", 82: "0000000002400",
            108: "0000000002490", 147: "29781", 152: "000000000007630000",
            170: "000000019455500000", 210: "0000001", 230: "BRWEGEACNOR0",
        }.items():
            record[start:start + len(value)] = value
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "native.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("COTAHIST.TXT", "".join(record) + "\n")
            row, = input_rows(path, "cotahist", "2020-fixture")
        self.assertEqual(row[:5], ("2020-03-12", "WEGE3", "BRWEGEACNOR0", "010", "02"))
        self.assertEqual(row[11:13], (29781, 7630000))

    def test_calibration_does_not_extrapolate_to_unobserved_history(self):
        days = pd.bdate_range("2020-01-01", periods=72)
        archive = bars(days[:67], range(100, 167))
        reference = bars(days[10:], range(220, 344, 2)).drop(days[40])
        joined, count = calibrate_archive(archive, reference)
        self.assertEqual(count, 57)
        self.assertEqual(joined.index[0], days[10])
        self.assertEqual(joined.loc[days[40], "Close"], 280)
        self.assertEqual(joined.index[-1], days[-1])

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

    def test_tail_and_gap_require_matching_observation_bases(self):
        days = pd.bdate_range("2024-01-01", periods=140)
        archive = bars(days[:130], range(100, 230)).drop(index=days[65:70])
        yahoo = bars(days, range(200, 480, 2))
        gap = [(str(days[65].date()), str(days[69].date()))]
        joined, reviews = join_yahoo(archive, yahoo, days, gap)
        pd.testing.assert_frame_equal(joined, yahoo, check_dtype=False, check_freq=False)
        self.assertEqual(reviews["gaps"][0]["filled"], 5)
        self.assertEqual(reviews["tail"]["added"], 10)
        yahoo.loc[days[95], OHLC] /= 2
        joined, reviews = join_yahoo(archive, yahoo, days, gap)
        self.assertEqual(reviews["gaps"][0]["filled"], 0)
        self.assertEqual(reviews["tail"]["added"], 0)
        pd.testing.assert_frame_equal(archive, joined)
        exception = {str(days[95].date()): "Independent close fixture"}
        joined, reviews = join_yahoo(archive, yahoo, days, gap, exception)
        self.assertEqual(reviews["gaps"][0]["filled"], 5)
        self.assertEqual(reviews["tail"]["added"], 10)
        self.assertEqual(joined["Close"].loc[days[95]], 390)

    def test_missing_yahoo_preserves_reviewed_archive(self):
        days = pd.bdate_range("2024-01-01", periods=65)
        archive = bars(days, range(100, 165))
        combined, review = join_yahoo(archive, None, days)
        self.assertFalse(review["tail"]["ok"])
        pd.testing.assert_frame_equal(combined, archive)

    def test_cash_action_inside_gap_uses_reviewed_previous_session(self):
        days = pd.to_datetime(["2024-06-28", "2025-01-02"])
        raw = bars(days, [40, 52])
        payout = {
            "cash": 1, "evidence": "event fixture",
            "previous_close": {"session": "2024-08-02", "price": 50, "evidence": "quote fixture"},
        }
        revised = adjust_for_events(raw, {"2024-08-05": payout})
        self.assertAlmostEqual(revised.Close.iloc[0], 39.2)
        self.assertEqual(revised.Close.iloc[-1], 52)
        payout["previous_close"]["session"] = "2024-08-05"
        with self.assertRaisesRegex(ValueError, "reference close"):
            adjust_for_events(raw, {"2024-08-05": payout})

    def test_package_integrity_scope_and_publication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            partition = root / "2024.csv.gz"
            day = "2024-01-02"
            with gzip.open(partition, "wt", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(FIELDS)
                writer.writerow([day, "OUTX11", "BROUTX", "010", "12", "R$", "s", 4000, 6000, 3000, 5000, 1, 5, 25, 1000])
                writer.writerow([day, "OUTX11", "BROUTX", "020", "96", "R$", "s", 4, 6, 3, 6, 1, 5, 25, 1])
                writer.writerow([day, "OUTX11", "NEWISIN", "010", "12", "R$", "s", 4, 6, 3, 6, 1, 5, 25, 1])
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({
                "version": 1, "sources": [{"id": "s", "publication": "local_review"}],
                "files": [{"file": partition.name, "rows": 3, "year": "2024", "sha256": digest(partition)}],
            }), encoding="utf-8")
            dbfile = root / "local.sqlite"
            with self.assertRaisesRegex(ValueError, "publication"):
                build(manifest, dbfile, public=True)
            build(manifest, dbfile)
            with closing(read_only(dbfile)) as db:
                daily, notes = select_quotes(db, "OUTX11", "BROUTX", day, day, ["s"])
            self.assertEqual(daily.Close.iloc[0], 5)
            self.assertEqual(notes["conflicts"], 0)
            prior = digest(dbfile)
            partition.write_bytes(b"broken")
            with self.assertRaisesRegex(ValueError, "Checksum"):
                build(manifest, dbfile)
            self.assertEqual(digest(dbfile), prior)
            registry = root / "approved.json"
            registry.write_text('{"version": 1, "assets": {"OUTX11.SA": {}}}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "public"):
                HistoricalPrices(dbfile, registry, public=True)


if __name__ == "__main__":
    unittest.main()
