"""Known-answer tests of the Profitability and Strategy scores: python -m unittest profitability.test_profitability"""
import copy
import json
import math
import random
import unittest
from datetime import date, timedelta

import numpy as np

from profitability import engine
from profitability.cdi import CDISeries
from profitability.diagnostics import independent_any_week, map_results_check, return_rank_check
from profitability.engine import (_entry_code, _zone_code, any_week, badges, build, fast_recovery, fixed_zone_exits,
                                  history_status, load_config, strategy, trades, validate_config)
from profitability.parity import compare, node_available
from profitability.series import minus_years, truncate, weekly, window_start
from profitability.stats import cagr, competition_ranks, non_overlapping, percentile_scores, quantile, weighted
from profitability.walkforward import Entry, Lines, chart_window_cagr, detect, first_signal_week, js_round1, study_entries, wf_lines

CFG = load_config()


def entry(prices, start="2000-01-03", obs=None, opens=None, grupo="EUA", name="X"):
    n = len(prices)
    return {"name": name, "grupo": grupo, "start": start, "p": [float(x) for x in prices],
            "obs": obs or "1" * n, "o": [float(x) for x in (opens if opens is not None else prices)],
            "ot": "O" * n, "nc": n, "dq": []}


def growth(n, rate, base=100.0):
    return [base * (1 + rate) ** i for i in range(n)]


class StatsTest(unittest.TestCase):
    def test_cagr_from_elapsed_days(self):
        self.assertAlmostEqual(float(cagr(2.0, 5 * 365.25)), 2 ** 0.2 - 1, places=12)
        self.assertAlmostEqual(float(cagr(0.5, 365.25)), -0.5, places=12)

    def test_median_mean_and_cagr_of_mean_differ(self):
        factors = np.array([4.0, 1.0, 0.25])          # 3 entries over 2 years
        per_entry = cagr(factors, 2 * 365.25)          # 100%, 0%, -50% per year
        self.assertAlmostEqual(float(np.median(per_entry)), 0.0)
        self.assertAlmostEqual(float(np.mean(per_entry)), 1 / 6)
        self.assertAlmostEqual(float(cagr(factors.mean(), 2 * 365.25)), math.sqrt(1.75) - 1)

    def test_quantiles_are_numpy_linear(self):
        self.assertEqual(quantile([5, 1, 4, 2, 3], .25), 2.0)
        self.assertEqual(quantile([1, 2, 3, 4], .25), 1.75)
        self.assertAlmostEqual(quantile(range(11), .9), 9.0)

    def test_percentile_scores_average_ties_and_minimum(self):
        values = {f"a{i}": float(i) for i in range(10)}
        values["a9"] = values["a8"] = 8.0
        scores = percentile_scores(values, True, 10)
        self.assertEqual(scores["a0"], 0.0)
        self.assertAlmostEqual(scores["a8"], 100 * (9.5 - 1) / 9)     # ranks 9 and 10 tie at 9.5
        self.assertEqual(scores["a8"], scores["a9"])
        lower = percentile_scores(values, False, 10)
        self.assertEqual(lower["a0"], 100.0)
        self.assertTrue(all(v is None for v in percentile_scores(dict(list(values.items())[:9]), True, 10).values()))
        self.assertIsNone(weighted([(50.0, .5), (None, .5)]))
        self.assertEqual(competition_ranks({"a": 3.0, "b": 2.0, "c": 2.0, "d": 1.0}), {"a": 1, "b": 2, "c": 2, "d": 4})

    def test_non_overlapping_windows(self):
        self.assertEqual(non_overlapping(range(0, 783), 260), 4)
        self.assertEqual(non_overlapping(range(0, 261), 260), 2)
        self.assertEqual(non_overlapping([0, 100, 259, 400], 260), 2)

    def test_minus_years_clips_like_pandas(self):
        self.assertEqual(minus_years(date(2024, 2, 29), 5), date(2019, 2, 28))
        self.assertEqual(minus_years(date(2026, 12, 21), 20), date(2006, 12, 21))


class AnyWeekTest(unittest.TestCase):
    def test_constant_growth_known_answer(self):
        s = weekly("A", entry(growth(600, 0.002)))
        out = any_week(s, 0, "5", 260, CFG)
        expected = 1.002 ** (365.25 / 7) - 1          # 260 weeks over 1820 days
        self.assertEqual(out["exp"], 600 - 260)
        self.assertEqual(out["n"], 340)
        self.assertAlmostEqual(out["med"], expected, places=12)
        self.assertAlmostEqual(out["p25"], expected, places=12)
        self.assertEqual(out["mae"], 0.0)
        self.assertEqual(out["win"], 1.0)
        self.assertEqual(out["nonov"], 2)
        self.assertFalse(out["ok"])                    # no benchmark
        self.assertIn("benchmark unavailable", out["why"])

    def test_zero_return_is_not_a_win_and_losses_are_negative(self):
        flat = weekly("F", entry([100.0] * 300))
        self.assertEqual(any_week(flat, 0, "1", 52, CFG)["win"], 0.0)
        halving = weekly("H", entry(growth(400, 0.5 ** (1 / 260) - 1)))
        out = any_week(halving, 0, "5", 260, CFG)
        self.assertAlmostEqual(out["med"], 0.5 ** (365.25 / 1820) - 1, places=10)
        self.assertEqual(out["win"], 0.0)
        self.assertAlmostEqual(out["mae"], 0.5, places=10)

    def test_mae_uses_observed_closes_and_path_coverage(self):
        prices = [100, 90, 80, 50, 120, 130]
        s = weekly("M", entry(prices, obs="111011"))
        t = trades(s, [0], 5, "close", path_coverage=0.5)
        self.assertAlmostEqual(t.mae[0], 0.20)         # the unobserved 50 never enters the minimum
        t = trades(s, [0], 5, "close", path_coverage=0.9)
        self.assertTrue(np.isnan(t.mae[0]))            # 5 of 6 weeks observed < 90%
        self.assertAlmostEqual(t.tr[0], 0.30)

    def test_incomplete_horizons_and_coverage(self):
        prices = growth(400, 0.001)
        obs = "".join("0" if 100 <= i < 150 else "1" for i in range(400))
        s = weekly("C", entry(prices, obs=obs))
        out = any_week(s, 0, "1", 52, CFG)
        self.assertEqual(out["exp"], 400 - 52)
        valid = sum(1 for i in range(348) if obs[i] == "1" and obs[i + 52] == "1")
        self.assertEqual(out["n"], valid)
        self.assertLess(out["cov"], 0.9)
        self.assertIn("expected entries observed", out["why"])
        self.assertEqual(out["code"], "data")          # coverage, not sample size: the raw values may be biased

    def test_benchmark_on_an_offset_grid_and_missing_weeks(self):
        asset = weekly("A", entry(growth(300, 0.003), start="2000-01-03"))
        bench_obs = "".join("0" if i == 50 else "1" for i in range(320))
        bench = weekly("B", entry(growth(320, 0.001), start="1999-12-06", obs=bench_obs))   # 4 weeks earlier
        self.assertEqual(asset.shift_to(bench), 4)
        t = trades(asset, list(range(0, 248)), 52, "close", bench=bench)
        self.assertTrue(np.isnan(t.bench[46]))         # its benchmark entry (week 46 + 4 = 50) is unobserved
        ok = np.isfinite(t.bench)
        self.assertEqual(int((~ok).sum()), 1)          # week 50 is never a benchmark exit here (46 + 4 - 52 < 0)
        self.assertAlmostEqual(float(t.bench[0]), 1.001 ** (365.25 / 7) - 1, places=10)
        self.assertTrue(np.all(t.excess[ok] > 0))


class StrategyTest(unittest.TestCase):
    def test_results_mean_annualizes_each_fill_over_nominal_years(self):
        prices = [100.] * 160
        prices[156:159] = [800., 12.5, 100.]  # three-year wealth factors: 8, 1/8, 1
        t = trades(weekly("X", entry(prices)), [0, 1, 2], 156, "open", px=[100.] * 3)
        result = engine._results_cell(t, 3, sensitivity=True)
        self.assertAlmostEqual(result["ann"], (100 - 50 + 0) / 3)
        self.assertAlmostEqual(result["end"], (700 - 87.5 + 0) / 3)
        self.assertAlmostEqual(result["win"], 100 / 3)
        self.assertAlmostEqual(result["without_best"], -25)
        only = trades(weekly("X", entry(prices)), [0], 156, "open", px=[100.])
        self.assertIsNone(engine._results_cell(only, 3, sensitivity=True)["without_best"])
        self.assertNotAlmostEqual(result["ann"], 100 * float(np.mean(t.cagr)))
    def test_fixed_exit_observation_and_censoring(self):
        p = [100.] * 320
        starts = [1, 60, 120, 180, 240, 300]
        for i in starts:
            p[i] = 60
        p[61:63] = [60, 55]              # equality is not an exit; first close above 60 is week 3
        p[121:173] = p[241:293] = [59] * 52
        obs = list("1" * len(p))
        obs[181] = "0"                   # first exit cannot be dated across the gap
        signals = [Entry(i, "P95", -40, status="filled") for i in starts]
        s = weekly("X", entry(p, obs="".join(obs)))
        result = fixed_zone_exits(s, signals, first=1, cfg=CFG)
        self.assertEqual((result["initial"], result["young"], result["lost"], result["n"]), (1, 1, 1, 3))
        self.assertEqual((result["quick"], result["no_exit"], result["med"]), (1, 2, None))
        self.assertTrue(result["data"])
        self.assertEqual(fixed_zone_exits(s, signals[1:2], 1, CFG)["med"], 3)

    def test_prolonged_and_deep_must_be_the_same_spell(self):
        p = [100.] * 500
        starts = [1 + 55 * j for j in range(8)]
        for j, i in enumerate(starts):
            p[i] = 50 if j in (0, 2) else 59
            if j in (1, 2):
                p[i+1:i+13] = [59] * 12
        events = [Entry(i, "P95", -40, status="filled") for i in starts]
        def evaluate():
            x = fixed_zone_exits(weekly("X", entry(p)), events, 0, CFG)
            rec = BadgeTest().rec()
            rec["strat"]["z"]["P95"]["exit"] = x
            return x, badges(rec, CFG)[1]
        x, ev = evaluate()
        self.assertEqual((x["deep"], x["depth_pp"], x["med"], x["quick"]), (1, 10, 1, 8))
        self.assertEqual(ev["prolonged_p95"]["state"], "fail")
        p[starts[1]+12] = 50
        x, ev = evaluate()
        self.assertEqual(x["deep"], 2)
        self.assertEqual(ev["prolonged_p95"]["zones"]["P95"]["tier"], "provisional")
        self.assertEqual(ev["prolonged_p95"]["state"], "pass")     # exactly 2/8; depth and duration inclusive
        self.assertEqual(ev["prolonged_p95"]["zones"]["P90"]["state"], "na")
        self.assertEqual(ev["fast_exit"]["state"], "pass")
    def test_episode_machine_one_entry_per_zone_per_episode(self):
        dd = [0, -15, -25, -35, -25, -15, -8, -22, -31, -12, -4, -21]
        n = len(dd)
        lines = Lines(el=[True] * n, l75=[-10.0] * n, l90=[-20.0] * n, l95=[-30.0] * n, p50=[-5.0] * n,
                      first=0, dd=dd)
        got = [(e.i, e.z) for e in detect([1.0] * n, dd, lines)]
        self.assertEqual(got, [(1, "P75"), (2, "P90"), (3, "P95"), (7, "P90"), (8, "P95"), (11, "P75"),
                               (11, "P90")])

    def _crash_series(self, seed=7, years=28):
        rnd = random.Random(seed)
        prices, price = [], 100.0
        for i in range(years * 52):
            shock = -0.06 if rnd.random() < 0.012 else 0.0
            price *= math.exp(rnd.gauss(0.0018, 0.03) + shock)
            prices.append(price)
        return prices

    def test_p95_inside_p90_episode_and_completed_set(self):
        s = weekly("S", entry(self._crash_series()))
        entries, lines, s0 = study_entries(s)
        p90 = [e.i for e in entries if e.z == "P90"]
        for e in entries:
            if e.z == "P95":
                self.assertTrue(any(i <= e.i for i in p90))
                self.assertLessEqual(lines.dd[e.i], e.line)
        out = strategy(s, CFG)
        for zone in ("P90", "P95"):
            z = out["z"][zone]
            completed = [e for e in entries if e.z == zone and e.status == "filled" and e.i + 260 < s.n]
            self.assertEqual(z["n5"], len(completed))
            self.assertEqual(z["ns"], len(completed))             # every week observed: score set = 5Y set
            self.assertEqual(z["h"]["5"]["n"], len(completed))
            self.assertEqual(z["h"]["3"]["n"], len(completed))    # 3Y uses the same score set
            if z["h"]["5"]["n"]:
                self.assertAlmostEqual(z["h"]["5"]["up"], z["h"]["5"]["med"] - out["ref"]["5"]["med"])

    def test_no_look_ahead(self):
        full = entry(self._crash_series(seed=11))
        s = weekly("S", full)
        lines = wf_lines(s)
        entries = [(e.i, e.z, e.line) for e in study_entries(s, lines)[0]]
        for cut in (400, 700, 1000, 1300):
            last = date.fromisoformat(full["start"]) + timedelta(days=7 * (cut - 1))
            prefix = weekly("S", truncate(full, last))
            self.assertEqual(prefix.n, cut)
            pl = wf_lines(prefix)
            self.assertEqual(pl.l90, lines.l90[:cut])
            self.assertEqual(pl.p50, lines.p50[:cut])
            got = [(e.i, e.z, e.line) for e in study_entries(prefix, pl)[0]]
            self.assertEqual(got, [x for x in entries if x[0] < cut])

    def test_descriptive_horizons_use_every_completed_episode(self):
        full = entry(self._crash_series(seed=11))
        long = weekly("S", full)
        entries = [e for e in study_entries(long)[0] if e.z == "P90" and e.status == "filled"]
        pick = next(e for e in reversed(entries) if e.i + 300 < long.n)
        last = date.fromisoformat(full["start"]) + timedelta(days=7 * (pick.i + 199))
        s = weekly("S", truncate(full, last))                 # pick: 3Y complete, 5Y not yet
        out = strategy(s, CFG)
        ents = [e for e in study_entries(s)[0] if e.status == "filled"]
        for zone in ("P90", "P95"):
            z = out["z"][zone]
            for h, w in (("1", 52), ("3", 156), ("5", 260)):
                done = [e for e in ents if e.z == zone and e.i + w < s.n]
                self.assertEqual(z["d"][h]["n"], len(done))
                if done:
                    self.assertAlmostEqual(z["d"][h]["up"], z["d"][h]["med"] - out["ref"]["d"][h]["med"])
            self.assertEqual(z["d"]["5"]["n"], z["n5"])
            self.assertEqual(z["h"]["3"]["n"], z["ns"])             # the score keeps its 3Y+5Y score set
        z = out["z"]["P90"]
        self.assertGreater(z["d"]["3"]["n"], z["h"]["3"]["n"])      # the pick is in d["3"] only
        waiting = [e for e in ents if e.z == "P90" and e.i + 260 >= s.n]
        self.assertTrue(pick.i + 156 < s.n <= pick.i + 260)
        self.assertIn(pick.i, [e.i for e in ents if e.z == "P90"])
        self.assertEqual(z["mat"]["5"]["n"], len(waiting))
        self.assertEqual(z["mat"]["5"]["next"], s.week(min(e.i for e in waiting) + 260).isoformat())
        eligible = [i for i in range(first_signal_week(s, wf_lines(s)), s.n)
                    if s.obs[i] and i + 1 < s.n and s.obs[i + 1]]
        self.assertEqual(out["ref"]["d"]["1"]["n"], sum(1 for i in eligible if i + 52 < s.n))
        for h in ("1", "3", "5"):
            n = z["d"][h]["n"]
            self.assertEqual(z["why"][h], "eligible" if n >= 10 else "provisional" if n >= 5 else "sample")

    def test_reason_codes(self):
        self.assertEqual(_entry_code(True, 0, 0, 0, False, CFG), "short")
        self.assertEqual(_entry_code(False, 0, 0, 0, True, CFG), "none")
        self.assertEqual(_entry_code(False, 2, 0, 2, True, CFG), "maturing")
        self.assertEqual(_entry_code(False, 2, 0, 0, True, CFG), "data")        # signals, none measurable
        self.assertEqual(_entry_code(False, 3, 0, 1, False, CFG), "data")
        self.assertEqual(_entry_code(False, 4, 4, 0, True, CFG), "sample")
        self.assertEqual(_entry_code(False, 5, 5, 0, True, CFG), "provisional")
        self.assertEqual(_entry_code(False, 12, 10, 0, False, CFG), "eligible")  # values exist: data flagged apart
        rec = {"x": None, "dq": {"crit": []}, "strat": {"wf_start": "2001-01-01"}}

        def zone(**kw):
            z = {"dq": {"ok": True}, "tot": 6, "ns": 6, "n5": 6, "mat": {"5": {"n": 0}}, "s": None}
            z.update(kw)
            return z
        self.assertEqual(_zone_code(rec, zone(), CFG), "group")
        self.assertEqual(_zone_code(rec, zone(s=55.0), CFG), "scored")
        self.assertEqual(_zone_code(rec, zone(ns=3), CFG), "sample")
        self.assertEqual(_zone_code(rec, zone(ns=4, n5=6), CFG), "sample")      # the score set decides
        self.assertEqual(_zone_code(rec, zone(ns=0, n5=0, mat={"5": {"n": 2}}), CFG), "maturing")
        self.assertEqual(_zone_code(rec, zone(tot=0, ns=0, n5=0), CFG), "none")
        self.assertEqual(_zone_code(rec, zone(dq={"ok": False}), CFG), "data")
        self.assertEqual(_zone_code(dict(rec, strat={"wf_start": None}), zone(), CFG), "short")
        self.assertEqual(_zone_code(dict(rec, x="FII"), zone(), CFG), "excluded")
        self.assertEqual(_zone_code(dict(rec, dq={"crit": ["FROZEN_PRICES"]}), zone(), CFG), "data")

    def test_signal_period_data_rule(self):
        prices = self._crash_series(seed=11)
        rnd = random.Random(5)
        obs = "".join("0" if i > 400 and rnd.random() < 0.15 else "1" for i in range(len(prices)))
        s = weekly("G", entry(prices, obs=obs))
        out = strategy(s, CFG)
        s0 = first_signal_week(s, wf_lines(s))
        self.assertAlmostEqual(out["dq"]["cov"], float(s.obs[s0:].mean()))
        self.assertFalse(out["dq"]["ok"])
        self.assertFalse(out["z"]["P90"]["dq"]["ok"])
        clean = strategy(weekly("C", entry(prices)), CFG)
        self.assertTrue(clean["dq"]["ok"] and clean["z"]["P90"]["dq"]["ok"])
        self.assertEqual(clean["z"]["P90"]["dq"]["path"], {"3": 1.0, "5": 1.0})
        # in build, the failing zone leaves its normalization group; the clean one stays
        data = {"BENCH": entry(growth(len(prices), 0.0015)), "GAPS": entry(prices, obs=obs), "CLEAN": entry(prices)}
        cfg = copy.deepcopy(CFG)
        cfg["universe"]["markets"] = {"EUA": dict(CFG["universe"]["markets"]["EUA"], benchmark="BENCH")}
        built = build(data, {"BENCH": {"market": "ETF"}, "GAPS": {"market": "EUA"}, "CLEAN": {"market": "EUA"}},
                      config=cfg)
        population = built["pop"]["strat"]["EUA"]["P90"]["5"]
        self.assertIn("CLEAN", population)
        self.assertNotIn("GAPS", population)
        self.assertEqual(built["assets"]["GAPS"]["strat"]["z"]["P90"]["code"], "data")
        self.assertEqual(built["assets"]["CLEAN"]["strat"]["z"]["P90"]["code"], "group")   # 1 asset < 10

    # ---- v1.1.1: the score set needs both exits observed; each indicator keeps its own horizon
    def _gapped(self, prices, weeks):
        obs = ["1"] * len(prices)
        for k in weeks:
            obs[k] = "0"
        return entry(prices, obs="".join(obs))

    @staticmethod
    def _filled(s, zone="P90"):
        return [e for e in study_entries(s)[0] if e.z == zone and e.status == "filled"]

    def test_unobserved_3y_exit_leaves_the_score_set(self):
        prices = self._crash_series(seed=1)
        clean = strategy(weekly("C", entry(prices)), CFG)["z"]["P90"]
        target = 437                                        # a P90 entry with 3Y and 5Y complete
        s = weekly("G", self._gapped(prices, [target + 156]))
        self.assertIn(target, [e.i for e in self._filled(s)])
        self.assertFalse(s.obs[target + 156])
        self.assertTrue(s.obs[target + 260])
        z = strategy(s, CFG)["z"]["P90"]
        week = s.week(target).isoformat()
        self.assertEqual(z["drop"], [[week, ["3"]]])
        self.assertNotIn(week, [x[0] for x in z["signals"]])
        self.assertEqual(z["ns"], clean["ns"] - 1)
        self.assertEqual(z["h"]["3"]["n"], z["ns"])        # 3Y and 5Y components: one score set
        self.assertEqual(z["h"]["5"]["n"], z["ns"])
        self.assertEqual(z["n5"], clean["n5"])              # still in the 5Y risk set
        self.assertEqual(z["d"]["5"]["n"], clean["d"]["5"]["n"])
        self.assertEqual(z["d"]["3"]["n"], clean["d"]["3"]["n"] - 1)   # its own 3Y exit is unobserved
        self.assertEqual(z["d"]["1"]["n"], clean["d"]["1"]["n"])
        self.assertEqual(z["mat"]["3"]["miss"], clean["mat"]["3"]["miss"] + 1)

    def test_any_week_reference_needs_both_exits(self):
        prices = self._crash_series(seed=4)
        rnd = random.Random(21)
        s = weekly("G", self._gapped(prices, [k for k in range(300, len(prices)) if rnd.random() < 0.03]))
        out = strategy(s, CFG)
        eligible = [i for i in range(first_signal_week(s, wf_lines(s)), s.n)
                    if s.obs[i] and i + 1 < s.n and s.obs[i + 1]]
        ended = [i for i in eligible if i + 260 < s.n]
        both = [i for i in ended if s.obs[i + 156] and s.obs[i + 260]]
        ref = out["ref"]
        self.assertEqual(ref["n"], len(both))
        self.assertEqual(ref["miss"], len(ended) - len(both))
        self.assertGreater(ref["miss"], 0)
        self.assertEqual(ref["3"]["n"], len(both))
        self.assertEqual(ref["5"]["n"], len(both))
        for h, w in (("1", 52), ("3", 156), ("5", 260)):  # descriptive rows: one horizon at a time
            self.assertEqual(ref["d"][h]["n"], sum(1 for i in eligible if i + w < s.n and s.obs[i + w]))

    def test_path_rule_at_each_score_horizon(self):
        prices = self._crash_series(seed=4)
        pick = self._filled(weekly("C", entry(prices)))[2].i
        gaps = range(pick + 2, pick + 18)                   # 16 weeks: 3Y path 89.7%, 5Y path 93.8%
        s = weekly("G", self._gapped(prices, gaps))
        out = strategy(s, CFG)
        z = out["z"]["P90"]
        self.assertTrue(out["dq"]["ok"])                    # the signal period passes
        self.assertLess(z["dq"]["path"]["3"], CFG["strategy"]["data"]["min_path_share"])
        self.assertGreaterEqual(z["dq"]["path"]["5"], CFG["strategy"]["data"]["min_path_share"])
        self.assertAlmostEqual(z["dq"]["path"]["3"], z["h"]["3"]["mae_n"] / z["h"]["3"]["n"])
        self.assertFalse(z["dq"]["ok"])
        data = {"BENCH": entry(growth(len(prices), 0.0015)), "GAPS": self._gapped(prices, gaps),
                "CLEAN": entry(prices)}
        cfg = copy.deepcopy(CFG)
        cfg["universe"]["markets"] = {"EUA": dict(CFG["universe"]["markets"]["EUA"], benchmark="BENCH")}
        built = build(data, {"BENCH": {"market": "ETF"}, "GAPS": {"market": "EUA"}, "CLEAN": {"market": "EUA"}},
                      config=cfg)
        for h in ("3", "5"):
            self.assertNotIn("GAPS", built["pop"]["strat"]["EUA"]["P90"][h])
            self.assertIn("CLEAN", built["pop"]["strat"]["EUA"]["P90"][h])
        self.assertEqual(built["assets"]["GAPS"]["strat"]["z"]["P90"]["code"], "data")

    def test_minimum_episodes_after_exclusion(self):
        prices = self._crash_series(seed=11)
        clean = strategy(weekly("C", entry(prices)), CFG)["z"]["P90"]
        self.assertEqual((clean["ns"], clean["st"]), (5, "provisional"))
        target = self._filled(weekly("C", entry(prices)))[0].i
        s = weekly("G", self._gapped(prices, [target + 156]))
        z = strategy(s, CFG)["z"]["P90"]
        self.assertEqual((z["ns"], z["n5"], z["st"]), (4, 5, "insufficient"))
        rec = {"x": None, "dq": {"crit": []}, "strat": {"wf_start": "2005-01-03"}}
        self.assertEqual(_zone_code(rec, dict(z, s=None), CFG), "sample")

    def test_valid_extreme_5y_loss_stays_visible_outside_the_score(self):
        prices = self._crash_series(seed=1)
        target = 571                                        # the P90 entry with a 61% loss within 5 years
        data = {"BENCH": entry(growth(len(prices), 0.0015)), "CLEAN": entry(prices),
                "GAPS": self._gapped(prices, [target + 156])}
        cfg = copy.deepcopy(CFG)
        cfg["universe"]["markets"] = {"EUA": dict(CFG["universe"]["markets"]["EUA"], benchmark="BENCH")}
        built = build(data, {"BENCH": {"market": "ETF"}, "GAPS": {"market": "EUA"}, "CLEAN": {"market": "EUA"}},
                      config=cfg)
        g, c = built["assets"]["GAPS"], built["assets"]["CLEAN"]
        z = g["strat"]["z"]["P90"]
        s = weekly("G", data["GAPS"])
        e = next(x for x in self._filled(s) if x.i == target)
        loss = 1 - min(s.p[k] for k in range(target + 1, target + 261) if s.obs[k]) / e.px
        self.assertGreaterEqual(loss * 100, CFG["badges"]["extreme_loss_alert"]["min_worst_mae"])
        self.assertEqual(z["drop"], [[s.week(target).isoformat(), ["3"]]])     # out of the score set
        self.assertEqual((z["ns"], z["n5"]), (4, 5))
        self.assertEqual(z["d"]["5"]["n"], 5)
        self.assertAlmostEqual(z["d"]["5"]["maew"], round(loss * 100, 2))      # still in the 5Y statistics
        self.assertEqual([a for a in g["alerts"] if a["zone"] == "P90"],
                         [{"zone": "P90", "n": 5, "worst": round(loss * 100, 2)}])
        self.assertEqual(g["alerts"], c["alerts"])                              # same alerts as without the gap
        lr, hr = g["eval"]["low_risk"]["zones"]["P90"], g["eval"]["high_risk"]["zones"]["P90"]
        # risk evaluated on the 5Y set: 5 episodes, the provisional tier (1.2.0); the alert stays with the badge
        self.assertEqual((lr["state"], lr["tier"], lr["n"]), ("fail", "provisional", 5))
        self.assertEqual((hr["state"], hr["tier"], hr["n"]), ("pass", "provisional", 5))
        self.assertTrue(any(b["id"] == "high_risk" and b.get("prov") and "P90" in b["zones"] for b in g["badges"]))
        self.assertLess(z["h"]["5"]["maew"], round(loss * 100, 2))              # the score set no longer holds it

    def test_exclude_entries_leaves_one_episode_out(self):
        s = weekly("C", entry(self._crash_series(seed=1)))
        base = strategy(s, CFG)
        cfg = copy.deepcopy(CFG)
        cfg["strategy"]["exclude_entries"] = {("C", "P90", 571)}           # audit-only switch (badge sensitivity)
        out = strategy(s, cfg)
        z, b = out["z"]["P90"], base["z"]["P90"]
        self.assertEqual((z["tot"], z["fill"], z["n5"]), (b["tot"] - 1, b["fill"] - 1, b["n5"] - 1))
        self.assertNotIn(s.week(571).isoformat(), [x[0] for x in z["signals"]])
        self.assertIn(s.week(571).isoformat(), [x[0] for x in b["signals"]])
        self.assertEqual(json.dumps(out["z"]["P95"], sort_keys=True, default=str),
                         json.dumps(base["z"]["P95"], sort_keys=True, default=str))   # the other zone is untouched

    def test_time_to_target_keeps_misses_in_the_denominator(self):
        prices = [100.0] * 200
        for k, v in ((3, 111.0), (14, 111.0), (60, 105.0)):
            prices[k] = v
        prices[40:200] = [100.0] * 160
        s = weekly("T", entry(prices))
        es = [Entry(0, "P90", -20, 1, 100.0, "O", "filled"), Entry(10, "P90", -20, 11, 100.0, "O", "filled"),
              Entry(100, "P90", -20, 101, 100.0, "O", "filled")]
        fr = fast_recovery(s, es, CFG)
        self.assertEqual(fr["n"], 3)
        self.assertEqual(fr["med"], 4.0)                      # hits after 3 and 4 weeks, one miss
        self.assertAlmostEqual(fr["hit52"], 2 / 3)
        fr = fast_recovery(s, es[1:], CFG)
        self.assertIsNone(fr["med"])                          # one hit of two: the median is not reached
        self.assertEqual(js_round1(-0.25), -0.2)              # Math.round(-2.5) = -2


class CDITest(unittest.TestCase):
    def test_accrual_between_sessions(self):
        days = [date(2020, 1, 1) + timedelta(days=k) for k in range(10)]
        cdi = CDISeries(days, [0.05] * 10)
        a, b = days[1].toordinal(), days[6].toordinal()
        self.assertAlmostEqual(float(cdi.factor(a, b)), 1.0005 ** 5, places=12)
        self.assertTrue(np.isnan(cdi.factor(days[0].toordinal() - 3, b)))


class BadgeTest(unittest.TestCase):
    def rec(self, win=.90, s_med=80.0, ex=0.0001, group="consolidated", zone=None, out=.60):
        h = {"ok": True, "win": win, "out": out, "ex": ex, "s": {"med": s_med}}
        zone = zone or {"ns": 3, "n5": 3, "n1": 3, "h": {}, "d": {}, "fr": {"n": 3}}
        return {"x": None, "prof": {"g": group, "h": {"5": h, "3": h}, "score": 70.0, "pct": 90.0},
                "strat": {"z": {"P90": copy.deepcopy(zone), "P95": copy.deepcopy(zone)}}}

    def test_boundaries(self):
        granted, evals, _ = badges(self.rec(), CFG)
        ids = {b["id"] for b in granted}
        self.assertTrue({"highly_consistent", "highly_profitable", "elite"} <= ids)
        _, evals, _ = badges(self.rec(win=.8999, s_med=79.99, ex=0.0), CFG)
        self.assertEqual(evals["highly_consistent"]["state"], "fail")
        self.assertEqual(evals["highly_profitable"]["state"], "fail")
        self.assertEqual(evals["elite"]["state"], "fail")    # excess 0 is not positive
        self.assertEqual(evals["low_risk"]["state"], "na")    # 3 episodes: not evaluated, never failed
        _, evals, _ = badges(self.rec(s_med=20.0, ex=-0.0001), CFG)
        self.assertEqual(evals["low_profitability"]["state"], "pass")
        _, evals, _ = badges(self.rec(group="emerging"), CFG)
        self.assertEqual(evals["highly_consistent"]["state"], "na")
        self.assertEqual(evals["elite"]["state"], "na")

    def test_highly_consistent_needs_win_rate_and_outperformance(self):
        for win, out, state in ((.90, .60, "pass"), (.90, .599, "fail"), (.899, 1.0, "fail"), (1.0, 1.0, "pass")):
            _, evals, _ = badges(self.rec(win=win, out=out), CFG)
            self.assertEqual(evals["highly_consistent"]["state"], state, (win, out))
            self.assertEqual([c[0] for c in evals["highly_consistent"]["checks"]], ["win", "hc_out"])
        _, evals, _ = badges(self.rec(out=None), CFG)
        self.assertEqual(evals["highly_consistent"]["state"], "na")

    def test_contradictory_risk_zones(self):
        def zone(mae, p90, worst):
            return {"ns": 12, "n5": 12, "n1": 12, "fr": {"n": 0}, "h": {"5": {}, "3": {}},
                    "d": {"5": {"mae": mae, "mae90": p90, "maew": worst}}}
        r = self.rec()
        r["strat"]["z"]["P90"] = zone(.10, .20, .30)
        r["strat"]["z"]["P95"] = zone(.20, .40, .50)
        granted, evals, _ = badges(r, CFG)
        ids = {b["id"] for b in granted}
        self.assertNotIn("low_risk", ids)
        self.assertIn("high_risk", ids)
        self.assertEqual(evals["low_risk"]["conflict"], ["P95"])
        self.assertEqual(evals["low_risk"]["zones"]["P90"]["state"], "pass")

    def test_extreme_loss_alert_with_small_sample(self):
        r = self.rec()
        r["strat"]["z"]["P90"] = {"ns": 4, "n5": 4, "n1": 4, "fr": {"n": 0}, "h": {},
                                  "d": {"5": {"mae": .3, "mae90": .4, "maew": .5}}}
        _, evals, alerts = badges(r, CFG)
        self.assertEqual(evals["high_risk"]["state"], "na")
        self.assertEqual(alerts, [{"zone": "P90", "n": 4, "worst": 50.0}])
        # the alert reads the 5Y risk set: a smaller score set (3Y exit unobserved) does not hide it
        r["strat"]["z"]["P90"]["ns"] = 2
        self.assertEqual(badges(r, CFG)[2], [{"zone": "P90", "n": 4, "worst": 50.0}])

    def test_efficient_timing_counts_the_score_set(self):
        r = self.rec()
        h = {"up": .05, "ex": .01}
        r["strat"]["z"]["P90"] = {"ns": 4, "n5": 12, "n1": 0, "fr": {"n": 0}, "h": {"3": h, "5": h}, "d": {}}
        _, evals, _ = badges(r, CFG)          # 12 episodes in the 5Y set, 4 in the score set: the score set counts
        self.assertEqual(evals["efficient_timing"]["zones"]["P90"], {"state": "na", "tier": "insufficient", "n": 4, "min": 5})
        for ns, tier in ((9, "provisional"), (10, "eligible")):
            r["strat"]["z"]["P90"]["ns"] = ns
            ev = badges(r, CFG)[1]["efficient_timing"]["zones"]["P90"]
            self.assertEqual((ev["state"], ev["tier"], ev["n"]), ("pass", tier, ns))

    # ---- 1.2.0: evidence tiers of the Walk-Forward badges
    @staticmethod
    def zone(k=0, kind="low", fr_n=None, excl=0, lost=None, dq_ok=True):
        """A zone where every badge set holds k episodes; 'low' passes Low Risk, 'high' passes High Risk."""
        mae = {"low": (.10, .20, .30), "high": (.30, .40, .50)}[kind]
        h = {"up": .05, "ex": .01}
        return {"ns": k, "n5": k, "n1": k, "fr": {"n": k if fr_n is None else fr_n, "excl": excl, "med": 10.0, "hit52": .8},
                "h": {"3": h, "5": h}, "d": {"5": {"mae": mae[0], "mae90": mae[1], "maew": mae[2]}},
                "lost": lost or {}, "dq": {"ok": dq_ok}}

    def test_tiers_at_the_boundaries(self):
        for k, tier in ((4, "insufficient"), (5, "provisional"), (9, "provisional"), (10, "eligible"), (14, "eligible")):
            for kind, risk in (("low", "low_risk"), ("high", "high_risk")):
                granted, evals, _ = badges(self.rec(zone=self.zone(k, kind)), CFG)
                for bid in (risk, "fast_recovery", "efficient_timing"):
                    ev = evals[bid]["zones"]["P90"]
                    self.assertEqual((ev["tier"], ev["n"]), (tier, k), (bid, k))
                    self.assertEqual(ev["state"], "na" if tier == "insufficient" else "pass", (bid, k))
                    self.assertNotIn("data", ev)                        # a small sample is not a data problem
                    got = [b for b in granted if b["id"] == bid]
                    if tier == "insufficient":
                        self.assertEqual(got, [])
                    else:
                        self.assertEqual(got, [dict({"id": bid, "zones": ["P90", "P95"]}, **({"prov": True} if tier == "provisional" else {}))])

    def test_provisional_applies_the_same_criteria(self):
        z = self.zone(6, "low")
        z["d"]["5"]["maew"] = .3501                                     # worst loss just above Low Risk's 35%
        z["fr"]["hit52"] = .6999                                        # recovery just under 70%
        z["h"]["5"] = {"up": .0199, "ex": .01}                          # 5Y uplift just under 2 pp/yr
        granted, evals, _ = badges(self.rec(zone=z), CFG)
        for bid in ("low_risk", "fast_recovery", "efficient_timing"):
            ev = evals[bid]["zones"]["P90"]
            self.assertEqual((ev["state"], ev["tier"]), ("fail", "provisional"), bid)
            self.assertEqual(evals[bid]["state"], "fail")
        self.assertFalse([b for b in granted if b["id"] in ("low_risk", "fast_recovery", "efficient_timing")])

    def test_fast_recovery_counts_both_gates(self):
        _, evals, _ = badges(self.rec(zone=self.zone(12, fr_n=7, excl=5)), CFG)
        ev = evals["fast_recovery"]["zones"]["P90"]
        self.assertEqual((ev["state"], ev["tier"], ev["n"]), ("pass", "provisional", 7))
        _, evals, _ = badges(self.rec(zone=self.zone(12, fr_n=4, excl=8)), CFG)
        ev = evals["fast_recovery"]["zones"]["P90"]                     # 8 entries lost to unobserved paths
        self.assertEqual((ev["state"], ev["tier"], ev["n"], ev.get("data")), ("na", "insufficient", 4, True))

    def test_conflicting_risk_by_tier(self):
        r = self.rec()
        r["strat"]["z"]["P90"], r["strat"]["z"]["P95"] = self.zone(12, "low"), self.zone(7, "high")
        granted, evals, _ = badges(r, CFG)            # eligible Low Risk yields only to an eligible High Risk
        self.assertIn({"id": "low_risk", "zones": ["P90"]}, granted)
        self.assertIn({"id": "high_risk", "zones": ["P95"], "prov": True}, granted)
        self.assertNotIn("conflict", evals["low_risk"])
        r["strat"]["z"]["P90"] = self.zone(8, "low")
        granted, evals, _ = badges(r, CFG)            # a provisional one yields to either tier
        self.assertFalse([b for b in granted if b["id"] == "low_risk"])
        self.assertEqual((evals["low_risk"]["state"], evals["low_risk"]["conflict"]), ("fail", ["P95"]))
        self.assertEqual(evals["low_risk"]["zones"]["P90"]["state"], "pass")
        r["strat"]["z"]["P95"] = self.zone(12, "high")
        granted, evals, _ = badges(r, CFG)
        self.assertFalse([b for b in granted if b["id"] == "low_risk"])

    def test_extreme_loss_alert_keeps_its_rule(self):
        for k, alert in ((3, True), (6, True), (9, True), (10, False)):
            granted, _, alerts = badges(self.rec(zone=self.zone(k, "high")), CFG)
            self.assertEqual(bool([a for a in alerts if a["zone"] == "P90"]), alert, k)
            if 5 <= k < 10:                            # shown with the provisional High Risk, not instead of it
                self.assertIn({"id": "high_risk", "zones": ["P90", "P95"], "prov": True}, granted)

    def test_data_quality_prevented_the_evaluation(self):
        def ev(zone, **rec):
            r = self.rec(zone=zone)
            r.update(rec)
            return badges(r, CFG)[1]["low_risk"]["zones"]["P90"]
        self.assertTrue(ev(self.zone(3, lost={"5": 2}))["data"])          # 3 + 2 unobserved would reach 5
        self.assertNotIn("data", ev(self.zone(3, lost={"5": 1})))           # 4: still a small sample
        z = self.zone(3, dq_ok=False)
        r = self.rec(zone=z)
        r["strat"]["dq"] = {"cov": 85.0, "ok": False}                        # the zone fails the data rule
        self.assertTrue(badges(r, CFG)[1]["low_risk"]["zones"]["P90"]["data"])
        r["strat"]["dq"] = {"cov": None, "ok": False}                        # no lines yet: a short history
        self.assertNotIn("data", badges(r, CFG)[1]["low_risk"]["zones"]["P90"])
        self.assertTrue(ev(self.zone(3), dq={"crit": ["FROZEN_PRICES"]})["data"])
        z = self.zone(7)
        z["d"]["5"] = {}                                                     # enough episodes, no observed path
        e = ev(z)
        self.assertEqual((e["state"], e["tier"], e["data"]), ("na", "provisional", True))


class BuildTest(unittest.TestCase):
    def test_benchmark_halves_require_matched_observations_and_strict_wins(self):
        start = date(2000, 1, 3)
        dates = [(start + timedelta(weeks=i)).isoformat() for i in (0, 260, 520)]
        prof = {"code": "scored", "overall": {"10": {"from": dates[0], "to": dates[2]}, "5": {"from": dates[1]}}}
        stock = entry([100.] * 260 + [200.] * 260 + [220.])
        # The benchmark starts a week earlier; its extra week after the stock must not enter either half.
        index = entry([9.] + [10.] * 260 + [20.] * 260 + [20., 999.], (start-timedelta(weeks=1)).isoformat())
        result = engine.benchmark_halves(stock, index, prof)
        self.assertEqual((result["weeks"], result["wins"], result["worst_edge"]), (dates, 1, 0.))
        self.assertAlmostEqual(result["periods"][1]["edge"], 100 * (1.1**(365.25/1820)-1))
        stock["p"][520] = 100.
        self.assertEqual(engine.benchmark_halves(stock, index, prof)["wins"], 0)
        index["obs"] = "1"*261 + "0" + "1"*261
        self.assertEqual(engine.benchmark_halves(stock, index, prof), {"why": "benchmark"})
        self.assertEqual(engine.benchmark_halves(stock, index, {**prof, "code": "data"}), {"why": "data"})
        prof["overall"]["10"] = None
        self.assertEqual(engine.benchmark_halves(stock, index, prof), {"why": "short"})

    def test_overall_uses_one_unrounded_window_across_eligible_groups(self):
        data = self.universe(count=12, years=21)
        n = 7 * 52
        start = date(2000, 1, 3) + timedelta(weeks=len(data["BENCH"]["p"]) - n)
        for i in range(12):
            rate = .00900002 if i < 2 else .00900001 if i == 2 else .0001
            data[f"S{i:02d}"] = entry(growth(n, rate), start.isoformat())
        data["S11"]["dq"] = [{"code": "TEST", "level": "critical"}]
        rows = build(data, config=self.config())["assets"]
        def window(k, years):
            return rows[k]["prof"]["overall"][str(years)]
        self.assertEqual(rows["A11"]["prof"]["return_rank"], 1)
        self.assertEqual((window("A11", 10)["rank"], window("A11", 10)["rank_n"]), (1, 12))
        self.assertEqual((window("A11", 5)["rank"], window("A11", 5)["rank_n"]), (4, 23))
        self.assertEqual([window(k, 5)["rank"] for k in ("S00", "S01", "S02")], [1, 1, 3])
        self.assertEqual(window("S01", 5)["display"], window("S02", 5)["display"])
        self.assertIsNone(window("S00", 10))
        self.assertIsNone(window("S11", 5)["rank"])

    def test_local_return_rank_uses_live_close_before_display_rounding(self):
        data = self.universe()
        n = data["A00"]["nc"]
        for k, rate in (("A08", .00400001), ("A09", .00400002), ("A10", .00400002)):
            data[k] = entry(growth(n, rate))
        data["A01"]["p"][-1] *= 12  # changes the buy-and-hold leader, not the median weekly purchase
        data["A01"]["nc"] -= 1  # the final price belongs to the chart, not the score or entry studies
        data["A11"]["dq"] = [{"code": "TEST", "level": "critical"}]
        rows = build(data, config=self.config())["assets"]
        self.assertEqual([rows[k]["prof"]["return_rank"] for k in ("A01","A09","A10","A08","A11")], [1,2,2,4,None])
        self.assertLess(rows["A01"]["prof"]["h"]["5"]["med"], rows["A09"]["prof"]["h"]["5"]["med"])
        self.assertEqual(rows["A09"]["prof"]["hold"]["display"], rows["A08"]["prof"]["hold"]["display"])
        hold = rows["A08"]["prof"]["hold"]
        self.assertEqual(hold["to"], (date(2000,1,3) + timedelta(weeks=n-1)).isoformat())
        self.assertAlmostEqual(hold["annual"], 100*((1.00400001)**(365.25/7)-1), places=9)

    def test_live_window_rewinds_gap_and_annualizes_on_grid_not_sessions(self):
        start, end = date(2019, 12, 30), date(2025, 1, 13)
        n = (end - start).days // 7 + 1
        sample = entry([80, 100, 100] + [120] * (n-4) + [150], start.isoformat())
        sample.update(obs="110" + "1" * (n-3), nc=n-1, sd="4" * (n-1) + "0")
        w = chart_window_cagr(sample, 5)
        self.assertEqual((w["from"], w["to"], w["carried"]), ("2020-01-06", end.isoformat(), False))
        self.assertAlmostEqual(w["annual"], 100 * (1.5 ** (365.25 / (7 * (n-2))) - 1))
        self.assertEqual(w["display"], js_round1(w["annual"]))
        sample["obs"] = sample["obs"][:-1] + "0"
        sample["p"][-1] = 120
        self.assertTrue(chart_window_cagr(sample, 5)["carried"])
        for lag, available in ((14, True), (21, False)):
            first = date(2020, 1, 13) + timedelta(days=lag)
            short = entry([100.] * ((end-first).days//7 + 1), first.isoformat())
            self.assertEqual(chart_window_cagr(short, 5) is not None, available)

    def universe(self, count=12, years=11):
        weeks = int(years * 52.2) + 2
        data = {"BENCH": entry(growth(weeks, 0.0015), grupo="ETF")}
        for k in range(count):
            data[f"A{k:02d}"] = entry(growth(weeks, 0.00055 + 0.0002 * k), name=f"Asset {k}")
        return data

    def config(self):
        cfg = copy.deepcopy(CFG)
        cfg["universe"]["markets"] = {"EUA": dict(CFG["universe"]["markets"]["EUA"], benchmark="BENCH")}
        return cfg

    def test_known_scores_and_untouched_input(self):
        data = self.universe()
        before = json.dumps(data, sort_keys=True)
        out = build(data, {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data}, config=self.config())
        self.assertEqual(before, json.dumps(data, sort_keys=True))
        a = out["assets"]
        self.assertEqual(a["A11"]["prof"]["g"], "established")
        h5 = a["A11"]["prof"]["h"]["5"]
        self.assertTrue(h5["ok"])
        self.assertEqual(h5["s"]["med"], 100.0)
        # 7 assets grow faster than the benchmark (k >= 5), 5 slower: outperformance 100% vs 0%
        self.assertEqual(h5["out"], 100.0)
        s_out = 100 * ((5 + 1 + 12) / 2 - 1) / 11              # average rank of the 7 tied winners
        self.assertAlmostEqual(h5["s"]["out"], round(s_out, 1), places=1)
        self.assertEqual(h5["s"]["mae"], 50.0)                   # every MAE is 0: all tied
        expected = .40 * 100 + .25 * 100 + .20 * s_out + .15 * 50
        self.assertAlmostEqual(a["A11"]["prof"]["score"], round(expected, 1), places=1)
        self.assertEqual(a["A11"]["prof"]["rank"], 1)
        self.assertEqual(json.loads(json.dumps(out, allow_nan=False))["v"], CFG["version"])

    def test_fewer_than_ten_assets_are_not_scored(self):
        data = self.universe(count=9)
        out = build(data, {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data}, config=self.config())
        rec = out["assets"]["A00"]["prof"]
        self.assertIsNone(rec["score"])
        self.assertIn("minimum 10", rec["why"])
        self.assertEqual(rec["code"], "group")

    def test_short_histories_and_groups(self):
        self.assertEqual(history_status(2.9, CFG), "insufficient")
        self.assertEqual(history_status(3.0, CFG), "emerging")
        self.assertEqual(history_status(9.99, CFG), "provisional")
        self.assertEqual(history_status(10, CFG), "established")
        self.assertEqual(history_status(25, CFG), "consolidated")
        s = weekly("A", entry(growth(1100, 0.001)))
        for years in (20, 10, 5):
            i0, cut = window_start(s, years), minus_years(s.last_week(), years)
            self.assertGreaterEqual(s.week(i0), cut)
            self.assertLess(s.week(i0 - 1), cut)

    def test_excluded_and_critical_assets_are_not_scored(self):
        data = self.universe()
        data["A03"]["dq"] = [{"code": "FROZEN_PRICES", "level": "critical", "text": "x"}]
        cfg = self.config()
        cfg["universe"]["excluded"] = {"A04": "Test exclusion."}
        out = build(data, {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data}, config=cfg)
        self.assertIn("Critical data quality", out["assets"]["A03"]["prof"]["why"])
        self.assertEqual(out["assets"]["A04"]["prof"]["why"], "Not ranked: Test exclusion.")
        self.assertEqual([out["assets"][k]["prof"]["code"] for k in ("A03", "A04", "A11")],
                         ["data", "excluded", "scored"])
        self.assertEqual(out["assets"]["A04"]["strat"]["z"]["P90"]["code"], "excluded")
        self.assertNotIn("A03", out["pop"]["prof"]["EUA"]["established"]["5"])
        self.assertEqual(len(out["pop"]["prof"]["EUA"]["established"]["5"]), 10)   # 12 - 2: still enough
        self.assertIsNotNone(out["assets"]["A11"]["prof"]["score"])
        self.assertIsNone(out["assets"]["A03"]["prof"]["score"])

    def test_renormalization_after_a_score_set_exclusion(self):
        def crash(seed, years=28):
            rnd = random.Random(seed)
            prices, price = [], 100.0
            for _ in range(years * 52):
                shock = -0.06 if rnd.random() < 0.012 else 0.0          # StrategyTest._crash_series
                price *= math.exp(rnd.gauss(0.0018, 0.03) + shock)
                prices.append(price)
            return prices
        seeds = (1, 3, 4, 6, 8, 10, 11, 16, 19, 20, 22, 23)            # 5+ P90 episodes each
        data = {"BENCH": entry(growth(28 * 52, 0.0015), grupo="ETF")}
        data.update({f"S{k:02d}": entry(crash(k)) for k in seeds})
        meta = {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data}
        before = build(data, meta, config=self.config())
        self.assertEqual(len(before["pop"]["strat"]["EUA"]["P90"]["5"]), 12)
        gapped = copy.deepcopy(data)
        obs = list(gapped["S01"]["obs"])
        obs[571 + 156] = "0"                                            # S01: 5 -> 4 episodes in the score set
        gapped["S01"]["obs"] = "".join(obs)
        after = build(gapped, meta, config=self.config())
        pop = after["pop"]["strat"]["EUA"]["P90"]
        self.assertEqual(len(pop["5"]), 11)
        self.assertNotIn("S01", pop["5"])
        self.assertEqual(after["assets"]["S01"]["strat"]["z"]["P90"]["code"], "sample")
        self.assertIsNone(after["assets"]["S01"]["strat"]["z"]["P90"]["s"])
        for h in ("3", "5"):                                            # independent percentile positions
            for field, higher in (("med", True), ("up", True), ("win", True), ("mae", False)):
                values = {k: after["assets"][k]["strat"]["z"]["P90"]["h"][h][field] for k in pop[h]}
                for k, v in values.items():
                    below = sum(1 for w in values.values() if (w < v if higher else w > v))
                    ties = sum(1 for w in values.values() if w == v)
                    expected = 100 * (below + (ties - 1) / 2) / (len(values) - 1)
                    got = after["assets"][k]["strat"]["z"]["P90"]["h"][h]["s"][field]
                    self.assertAlmostEqual(got, expected, delta=0.051, msg=(k, h, field))
        changed = [k for k in pop["5"] if after["assets"][k]["strat"]["z"]["P90"]["s"]
                   != before["assets"][k]["strat"]["z"]["P90"]["s"]]
        self.assertTrue(changed)
        for k in pop["5"]:                                              # the other assets' own data did not change
            self.assertEqual(after["assets"][k]["strat"]["z"]["P90"]["h"], {
                h: dict(v, s=after["assets"][k]["strat"]["z"]["P90"]["h"][h]["s"],
                        sc=after["assets"][k]["strat"]["z"]["P90"]["h"][h]["sc"])
                for h, v in before["assets"][k]["strat"]["z"]["P90"]["h"].items()})

    def two_markets(self, br_rates):
        """EUA: the 12-asset universe; Brasil: one asset per rate, an excluded asset and a provisional history."""
        weeks = int(11 * 52.2) + 2
        data = self.universe()
        for k, rate in enumerate(br_rates):
            data[f"B{k:02d}"] = entry(growth(weeks, rate), grupo="Brasil", name=f"BR {k}")
        data["BXX"] = entry(growth(weeks, 0.004), grupo="Brasil")                      # excluded: never ranked
        data["BSH"] = entry(growth(int(6 * 52.2) + 2, 0.002), grupo="Brasil")           # provisional group
        cfg = copy.deepcopy(CFG)
        cfg["universe"]["markets"] = {m: dict(CFG["universe"]["markets"][m], benchmark="BENCH") for m in ("Brasil", "EUA")}
        cfg["universe"]["excluded"] = {"BXX": "Test exclusion."}
        meta = {k: {"market": "ETF" if k == "BENCH" else "Brasil" if k.startswith("B") else "EUA"} for k in data}
        return build(data, meta, config=cfg), data

    def assert_cross_market(self, out):
        a = out["assets"]
        for gid in CFG["ranking_groups"]:
            scored = [k for k, r in a.items() if r["prof"]["g"] == gid and r["prof"]["code"] == "scored"]
            for k, r in a.items():
                if r["prof"]["g"] != gid:
                    continue
                if k in scored:                                     # one population per group, every market
                    self.assertEqual(r["prof"]["xrank_n"], len(scored), k)
                else:                                               # no score: no position, never a zero
                    self.assertIsNone(r["prof"]["xrank"], k)
            for x in scored:                                        # each market's local order and ties are kept
                for y in scored:
                    px, py = a[x]["prof"], a[y]["prof"]
                    if a[x]["mk"] == a[y]["mk"]:
                        self.assertEqual(px["rank"] < py["rank"], px["xrank"] < py["xrank"], (x, y))
                        self.assertEqual(px["rank"] == py["rank"], px["xrank"] == py["xrank"], (x, y))
            ordered = sorted(scored, key=lambda k: a[k]["prof"]["xrank"])
            for pos, k in enumerate(ordered, start=1):              # competition ranks: 1, 2, 2, 4
                same = [j for j in ordered if a[j]["prof"]["xrank"] == a[k]["prof"]["xrank"]]
                self.assertEqual(a[k]["prof"]["xrank"], ordered.index(same[0]) + 1, k)
            for x, y in zip(ordered, ordered[1:]):
                self.assertGreaterEqual(a[x]["prof"]["score"], a[y]["prof"]["score"], (x, y))

    def test_cross_market_position_ties_share_the_rank(self):
        rates = [0.00055 + 0.0002 * k for k in range(12)]               # identical to the EUA universe
        out, _ = self.two_markets(rates)
        a = out["assets"]
        self.assert_cross_market(out)
        self.assertEqual(a["B11"]["prof"]["score"], a["A11"]["prof"]["score"])
        self.assertEqual([a[k]["prof"]["xrank"] for k in ("A11", "B11", "A10", "B10")], [1, 1, 3, 3])
        self.assertEqual(a["A11"]["prof"]["xrank_n"], 24)
        self.assertEqual((a["BXX"]["prof"]["code"], a["BXX"]["prof"]["xrank"]), ("excluded", None))
        self.assertEqual(a["BSH"]["prof"]["g"], "provisional")
        self.assertIsNone(a["BSH"]["prof"]["xrank"])                    # 1 provisional member: no score, no position

    def test_cross_market_position_never_changes_scores_or_local_ranks(self):
        rates = [0.0006 + 0.00021 * k for k in range(13)]               # interleaves with the EUA scores
        out, data = self.two_markets(rates)
        self.assert_cross_market(out)
        a = out["assets"]
        self.assertEqual(a["A00"]["prof"]["xrank_n"], 25)
        alone = build({k: v for k, v in data.items() if not k.startswith("B") or k == "BENCH"},
                      {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data if not k.startswith("B") or k == "BENCH"},
                      config=self.config())
        for k, r in alone["assets"].items():                             # the same EUA scores and local ranks
            for f in ("score", "pct", "rank", "rank_n", "h", "overall"):
                self.assertEqual(a[k]["prof"][f], r["prof"][f], (k, f))
            self.assertEqual(r["prof"]["xrank_n"], 12)
        markets = {a[k]["mk"] for k in a if a[k]["prof"]["xrank"] is not None}
        self.assertEqual(markets, {"Brasil", "EUA"})

    def test_eligible_tier_is_the_1_1_1_rule(self):
        def crash(seed, years=28):
            rnd = random.Random(seed)
            prices, price = [], 100.0
            for _ in range(years * 52):
                shock = -0.06 if rnd.random() < 0.012 else 0.0
                price *= math.exp(rnd.gauss(0.0018, 0.03) + shock)
                prices.append(price)
            return prices
        data = {"BENCH": entry(growth(28 * 52, 0.0015), grupo="ETF")}
        data.update({f"S{k:02d}": entry(crash(k)) for k in range(1, 25)})
        meta = {k: {"market": "EUA" if k != "BENCH" else "ETF"} for k in data}
        new = build(data, meta, config=self.config())
        old_cfg = self.config()
        for bid in engine.ENTRY_BADGES:   # disable the provisional tier; eligible grants must not move
            old_cfg["badges"][bid]["provisional_min_episodes"] = old_cfg["badges"][bid]["min_episodes"]
        old = build(data, meta, config=old_cfg)
        for k, a in new["assets"].items():
            b = old["assets"][k]
            self.assertEqual([x for x in a["badges"] if not x.get("prov")], b["badges"], k)
            self.assertEqual(a["alerts"], b["alerts"], k)
            self.assertEqual((a["prof"], a["strat"]), (b["prof"], b["strat"]), k)    # scores never move
            for bid in ("low_risk", "fast_recovery", "efficient_timing", "high_risk"):
                for z in ("P90", "P95"):
                    ev, ov = a["eval"][bid]["zones"][z], b["eval"][bid]["zones"][z]
                    if ev.get("tier") == "eligible":
                        self.assertEqual(ev, ov, (k, bid, z))
        prov = [(k, x["id"]) for k, a in new["assets"].items() for x in a["badges"] if x.get("prov")]
        self.assertTrue(prov)

    def test_config_weights_must_add_up(self):
        cfg = copy.deepcopy(CFG)
        cfg["profitability"]["pillars"]["median_cagr"] = 0.5
        with self.assertRaises(ValueError):
            validate_config(cfg)

    def test_config_1_1_rules(self):
        self.assertEqual(CFG["revisions"][-1]["version"], CFG["version"])
        for bid in engine.ENTRY_BADGES:
            self.assertEqual((CFG["badges"][bid]["min_episodes"], CFG["badges"][bid]["provisional_min_episodes"]), (10, 5))
            for bad in (10, 0, None):
                cfg = copy.deepcopy(CFG)
                cfg["badges"][bid]["provisional_min_episodes"] = bad
                with self.assertRaises(ValueError):
                    validate_config(cfg)
        self.assertEqual(CFG["badges"]["highly_consistent"], {"min_win_rate": 90, "min_outperformance": 60})
        for path, value in ((("badges", "highly_consistent"), {"min_win_rate": 90}),
                            (("strategy", "data"), {"min_signal_coverage": 1.2, "min_path_share": .9}),
                            (("strategy", "data"), {"min_path_share": .9})):
            cfg = copy.deepcopy(CFG)
            cfg[path[0]][path[1]] = value
            with self.assertRaises(ValueError):
                validate_config(cfg)

    def test_independent_reconstruction_matches_the_engine(self):
        rnd = random.Random(9)
        prices, price = [], 40.0
        for _ in range(12 * 52):
            price *= math.exp(rnd.gauss(0.002, 0.03))
            prices.append(price)
        obs = "".join("0" if rnd.random() < 0.02 else "1" for _ in prices)
        sd = "".join(rnd.choice("34") for _ in prices)
        asset = dict(entry(prices, obs=obs), sd=sd)
        bench = dict(entry(growth(13 * 52, 0.0016), start="1999-12-27"), sd="4" * (13 * 52))
        a, b = weekly("A", asset), weekly("B", bench)
        i0 = window_start(a, 10)
        for h, w in (("3", 156), ("5", 260)):
            engine_out = any_week(a, i0, h, w, CFG, bench=b)
            mine = independent_any_week(asset, bench, 10, w)
            self.assertEqual(mine["n"], engine_out["n"])
            self.assertEqual(mine["cmp"], engine_out["cmp"])
            for f in ("med", "p25", "win", "out", "ex", "mae"):
                self.assertAlmostEqual(mine[f], 100 * engine_out[f], places=9, msg=f)


@unittest.skipUnless(node_available(), "node is required for the browser parity test")
class ParityTest(unittest.TestCase):
    def test_drawdown_chart_validates_display_dates_and_unrounded_ranks(self):
        data = BuildTest().universe()
        cfg = BuildTest().config()
        data["A01"]["p"][-1] *= 6
        data["A01"]["nc"] -= 1
        for d in data.values():
            d["st"] = {f"c{y}": chart_window_cagr(d, y)["display"] for y in (5, 10)}
        page = build(data, config=cfg)
        good = return_rank_check(data, page, cfg)
        self.assertEqual(good["mismatches"], [])
        self.assertEqual(good["checked"], len(page["assets"]))
        page["assets"]["A01"]["prof"]["hold"]["display"] += .1
        page["assets"]["A01"]["prof"]["overall"]["10"]["rank"] = 999
        data["BENCH"]["st"]["c5"] = None  # check a non-ranked chart's headline too
        problems = return_rank_check(data, page, cfg)["mismatches"]
        self.assertTrue(any("A01 Buy & hold" in msg for msg in problems))
        self.assertTrue(any("A01 Overall 10Y" in msg for msg in problems))
        self.assertTrue(any("BENCH map headline 5Y" in msg for msg in problems))

    def test_python_mirror_matches_the_browser_engine(self):
        rnd = random.Random(3)
        data = {}
        for k in range(6):
            prices, price = [], 50.0
            for i in range(26 * 52):
                price *= math.exp(rnd.gauss(0.0015, 0.035) - (0.08 if rnd.random() < 0.01 else 0))
                prices.append(price)
            obs = "".join("0" if rnd.random() < 0.01 else "1" for _ in prices)
            opens = [None if rnd.random() < 0.05 else p * (1 + rnd.gauss(0, 0.01)) for p in prices]
            e = entry(prices, obs=obs)
            e["o"] = opens
            e["ot"] = "".join("-" if c == "0" else ("C" if o is None else "O") for c, o in zip(obs, opens))
            e["nc"] = len(prices) - 1
            data[f"S{k}"] = e
        self.assertEqual(compare(data), [])
        data["SHORT"] = entry(growth(104, 0.001))
        parity = map_results_check(data, build(data, config=CFG))
        self.assertEqual(parity["cells"], len(data) * 3 * 3)
        self.assertEqual(parity["mismatches"], [])


if __name__ == "__main__":
    unittest.main()
