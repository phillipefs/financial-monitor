import sqlite3
import unittest
from contextlib import closing

import numpy as np
import pandas as pd

from br_history.funds import distribution_factor, merge_notices, parse_notice
from br_history.history import FUND_CASH_MARKS, coverage_anchor, ledger_coverage

OLD = b"""<?xml version="1.0" encoding="UTF-8"?>
<DadosEconomicoFinanceiros><DadosGerais><CodISINCota>BRAAAACTF000</CodISINCota></DadosGerais>
<InformeRendimentos><Rendimento><DataBase>2017-03-31</DataBase><ValorProventoCota>8.7</ValorProventoCota>
<PeriodoReferencia>Marco</PeriodoReferencia></Rendimento><Amortizacao tipo=""/></InformeRendimentos>
</DadosEconomicoFinanceiros>"""

NEW = b"""<?xml version="1.0" encoding="UTF-8"?>
<DadosEconomicoFinanceiros><DadosGerais><Ano>2026</Ano></DadosGerais><InformeRendimentos>
<Provento><CodISIN>BRAAAACTF000</CodISIN><Rendimento><DataBase>2026-11-30</DataBase><ValorProvento>1.17</ValorProvento>
<PeriodoReferencia>Novembro</PeriodoReferencia></Rendimento>
<Amortizacao><DataBase>2026-11-30</DataBase><ValorProvento>0.5</ValorProvento></Amortizacao></Provento>
<Provento><CodISIN>BRAAAAR26M17</CodISIN><Rendimento><DataBase>2026-11-30</DataBase><ValorProvento>1.17</ValorProvento>
</Rendimento></Provento></InformeRendimentos></DadosEconomicoFinanceiros>"""


class FundNoticeTest(unittest.TestCase):
    def test_both_schemas_keep_only_the_quota(self):
        self.assertEqual(parse_notice(OLD, {"BRAAAACTF000"}),
                         [{"isin": "BRAAAACTF000", "kind": "income", "base": "2017-03-31", "value": 8.7, "period": "Marco"}])
        rows = parse_notice(NEW, {"BRAAAACTF000"})
        # The subscription receipts (R26) are another ISIN; the amortization counts as a distribution.
        self.assertEqual([(r["kind"], r["value"]) for r in rows], [("income", 1.17), ("amortization", 0.5)])
        self.assertEqual(parse_notice(OLD, {"BROTHERCTF00"}), [])

    def test_incomplete_or_dtd_notices_are_refused(self):
        with self.assertRaises(ValueError):
            parse_notice(OLD.replace(b"<DataBase>2017-03-31</DataBase>", b""), {"BRAAAACTF000"})
        with self.assertRaises(ValueError):
            parse_notice(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]>' + OLD[38:], {"BRAAAACTF000"})

    def test_merge_counts_repeats_once_and_keeps_two_periods(self):
        december = {"kind": "income", "base": "2017-12-28", "value": 0.92, "period": "Dezembro"}
        advance = {"kind": "income", "base": "2017-12-28", "value": 0.2, "period": "Antecip. Jan/2018"}
        rows = merge_notices([(2, [december]), (1, [december]), (3, [advance])])
        self.assertEqual([(r["value"], r["doc"]) for r in rows], [(0.92, 1), (0.2, 3)])
        with self.assertRaises(ValueError):
            merge_notices([(1, [december]), (2, [december | {"value": 0.95}])])


class FundFactorTest(unittest.TestCase):
    def test_notices_over_the_nominal_close_then_yahoo(self):
        days = pd.bdate_range("2024-01-01", periods=10)
        close = pd.Series(100.0, index=days)
        # Yahoo's raw close sits 2% under the exchange's (a rights factor it hides in the close).
        nominal = close / 0.98
        records = pd.DataFrame({"base": [days[2], days[5], days[9]], "value": [1.0, 2.0, 3.0]})
        yahoo = pd.Series(0.0, index=days)
        yahoo.iloc[6] = 1.96   # the second notice again, a session late: ignored
        yahoo.iloc[8] = 0.5    # after the last notice that has gone ex: used
        factor, used = distribution_factor(close, records, nominal, yahoo)
        y1, y2, y3 = 1.0 / nominal.iloc[2], 2.0 / nominal.iloc[5], 0.5 / 100.0
        # The third notice has no ex-date in the series yet.
        self.assertEqual(list(used["source"]), ["FNET", "FNET", "Yahoo"])
        np.testing.assert_allclose(factor.iloc[:3], (1 - y1) * (1 - y2) * (1 - y3))
        np.testing.assert_allclose(factor.iloc[3:6], (1 - y2) * (1 - y3))
        np.testing.assert_allclose(factor.iloc[6:8], 1 - y3)
        np.testing.assert_allclose(factor.iloc[8:], 1.0)

    def test_a_record_date_without_a_yahoo_bar_keeps_its_date(self):
        # Yahoo's bars around the record date were dropped (stale or broken prints, HGLG11 2018-04-30):
        # the factor lands on the last kept session, the ex-date still follows the record date.
        days = pd.bdate_range("2024-01-01", periods=10)
        close = pd.Series(100.0, index=days.delete([4, 5, 6]))
        factor, used = distribution_factor(close, pd.DataFrame({"base": [days[5]], "value": [1.0]}),
                                           pd.Series(100.0, index=days))
        self.assertEqual((used["session"].iloc[0], used["base"].iloc[0]), (days[3], days[5]))
        np.testing.assert_allclose(factor.loc[:days[3]], 0.99)
        np.testing.assert_allclose(factor.loc[days[7]:], 1.0)

    def test_without_the_exchange_close_the_notice_uses_yahoo(self):
        days = pd.bdate_range("2024-01-01", periods=5)
        close = pd.Series(50.0, index=days)
        traded = pd.Series(100.0, index=days)  # Yahoo's close before a later 2:1 split
        factor, used = distribution_factor(close, pd.DataFrame({"base": [days[1]], "value": [1.0]}), None, None, traded)
        self.assertEqual(used["source"].iloc[0], "FNET over Yahoo close")
        np.testing.assert_allclose(factor.iloc[:2], 0.99)


class FundMarksTest(unittest.TestCase):
    def test_subscription_marks_are_not_cash_and_the_anchor_follows_the_first_year(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE exdates (ticker, isin, last_cum, ex, kind, source)")
            marks = [("2017-01-02", "ER"), ("2017-02-01", "ER"), ("2017-02-15", "ERS"), ("2017-03-01", "ER")]
            db.executemany("INSERT INTO exdates VALUES ('AAAA11', 'BRAAAACTF000', '', ?, ?, '')", marks)
            paid = {pd.Timestamp(d): {"cash": 1.0} for d in ("2017-01-02", "2017-03-01")}
            found = ledger_coverage(db, [{"isin": "BRAAAACTF000"}], paid, pd.Timestamp("2017-01-02"),
                                    pd.Timestamp("2017-12-31"), pd.bdate_range("2017-01-02", "2017-12-29"), FUND_CASH_MARKS)
        self.assertEqual([(str(m.date()), ok) for m, ok in found],
                         [("2017-01-02", True), ("2017-02-01", False), ("2017-03-01", True)])
        # A Wednesday without a notice: the start is the next Monday.
        self.assertEqual(coverage_anchor(found, pd.Timestamp("2017-01-02")), pd.Timestamp("2017-02-06"))
        self.assertEqual(coverage_anchor([(pd.Timestamp("2017-01-17"), True)], pd.Timestamp("2017-01-17")),
                         pd.Timestamp("2017-01-16"))


if __name__ == "__main__":
    unittest.main()
