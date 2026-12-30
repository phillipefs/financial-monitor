"""risk_metric against a bar-by-bar transcription of the MT5 RiskStep/RiskPrice (RiskEngine.mqh)."""
import math
import random
import unittest

import numpy as np
import pandas as pd

from risk.metric import RISK_BANDS, risk_band, risk_metric, risk_path, risk_zone


def mql_risk(prices, ma):
    """RiskStep, line by line: running sum, valid_count, extremes starting at hi=0 and lo=2.5."""
    s = {"sum": 0.0, "hi": 0.0, "lo": 2.5, "valid": 0}
    positive = lambda v: math.isfinite(v) and v > 0
    out = []
    for i, price in enumerate(prices):
        ready = False
        if positive(price):
            s["sum"] += price
            s["valid"] += 1
        leaving = prices[i - ma] if i >= ma else 0
        if i >= ma and positive(leaving):
            s["sum"] -= leaving
            s["valid"] -= 1
        if not (i < ma - 1 or s["valid"] != ma or not positive(price)):
            sma = s["sum"] / ma
            if positive(sma) and i > 0:
                factor = i ** 0.395
                a = (math.log(price) - math.log(sma)) * factor
                if math.isfinite(a):
                    s["hi"] = max(s["hi"], a)
                    s["lo"] = min(s["lo"], a)
                    if s["hi"] > s["lo"]:
                        score = (a - s["lo"]) / (s["hi"] - s["lo"])
                        levels = [sma * math.exp((j / 10 * (s["hi"] - s["lo"]) + s["lo"]) / factor) for j in range(11)]
                        out.append((score, levels))
                        ready = True
        if not ready:
            out.append(None)
    return out


def walk(n, seed=1234):
    rng = random.Random(seed)
    prices = [100.0]
    for _ in range(n - 1):
        prices.append(prices[-1] * math.exp(rng.gauss(0, 0.025)))
    return prices


class RiskMetricTest(unittest.TestCase):
    def assert_same_path(self, prices, ma):
        expected = mql_risk(prices, ma)
        score, _ = risk_path(prices, ma)
        for i, (want, got) in enumerate(zip(expected, score)):
            if want is None:
                self.assertTrue(math.isnan(got), f"bar {i}: expected no score, got {got}")
            else:
                self.assertTrue(math.isclose(got, want[0], abs_tol=1e-9), f"bar {i}: {got} != {want[0]}")

    def test_matches_mql_step(self):
        prices = walk(6000)
        for ma in (2, 20, 374, 5000):
            self.assert_same_path(prices, ma)

    def test_invalid_prices_break_the_window(self):
        prices = walk(1200, seed=7)
        prices[500] = 0.0
        prices[800] = -3.0
        prices[801] = float("nan")
        self.assert_same_path(prices, 50)

    def test_last_bar_levels_and_inverse(self):
        prices = walk(6000)
        index = pd.bdate_range("2000-01-03", periods=len(prices))
        result = risk_metric(pd.Series(prices, index=index))
        score, levels = mql_risk(prices, 374)[-1]
        self.assertTrue(math.isclose(result["s"], score, abs_tol=1e-6))
        for got, want in zip(result["lv"], levels):
            self.assertTrue(math.isclose(got, want, rel_tol=1e-5))
        self.assertEqual(result["lv"], sorted(result["lv"]))
        # The price of today's own score is today's close.
        _, state = risk_path(prices, 374)
        recovered = state["sma"] * math.exp((state["score"] * (state["hi"] - state["lo"]) + state["lo"]) / state["factor"])
        self.assertTrue(math.isclose(recovered, prices[-1], rel_tol=1e-12))
        self.assertEqual(result["n"], 6000)
        self.assertEqual(result["from"], "2000-01-03")
        self.assertEqual(result["z"], risk_zone(score))
        self.assertTrue(math.isclose(result["p"], prices[-1], rel_tol=1e-5))

    def test_missing_closes_are_not_bars(self):
        prices = walk(1000, seed=3)
        index = pd.bdate_range("2010-01-04", periods=len(prices))
        gappy = pd.Series(prices, index=index)
        gappy.iloc[[100, 400]] = np.nan
        self.assertEqual(risk_metric(gappy, 50), risk_metric(gappy.dropna(), 50))
        self.assertEqual(risk_metric(gappy, 50)["n"], 998)

    def test_no_score(self):
        index = pd.bdate_range("2020-01-01", periods=400)
        self.assertIsNone(risk_metric(pd.Series(100.0, index=index)))  # flat: hi == lo
        self.assertIsNone(risk_metric(pd.Series(walk(373), index=index[:373])))  # shorter than the SMA
        prices = walk(400)
        prices[-1] = 0.0
        self.assertIsNone(risk_metric(pd.Series(prices, index=index)))  # invalid last bar

    def test_bands(self):
        self.assertEqual(len(RISK_BANDS), 10)
        self.assertEqual([risk_zone(x) for x in (0.0, 0.0999, 0.1, 0.3, 0.5999, 0.6, 0.9, 1.0)],
                         [0, 0, 1, 3, 5, 6, 9, 9])
        # The band follows the cell's two decimals: 0.205 is 0.20499... in binary and shows 0.20.
        self.assertEqual([risk_band(x) for x in (0.0, 0.2, 0.205, 0.2051, 0.5, 0.7949, 0.795, 1.0)],
                         ["low", "low", "low", "mid", "mid", "mid", "high", "high"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
