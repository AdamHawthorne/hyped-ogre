"""Synthetic forward-only scenarios. No live trading or Discord traffic."""

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from hyped_ogre.features import market_insights as insights
from hyped_ogre.features import market_lab as lab
from hyped_ogre.features import market_profit as profit
from hyped_ogre.features import market_store as store
from hyped_ogre.features.market import compact

T = int(datetime(2026, 12, 25, 15, tzinfo=UTC).timestamp())
H = profit.HOUR
KEY = "13457"


def quote(**kw):
    return {
        "price": 8000,
        "prior": 11000,
        "noise": 0.02,
        "partial": 18,
        "partial_floor": 8000,
        "units": 120,
        "depth": [40],
        "comparable": True,
    } | kw


def results(count=20, hours=8):
    return [[T - 1000, "1:1", str(i), hours] for i in range(count)]


class ProfitTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "market.db"
        store.maintain(self.path, 113)

    def test_frozen_entry_and_exit(self):
        state = {}

        def step(h, row):
            profit.update(state, T + h * H, {KEY: row}, True)

        step(0, quote())
        plan = state["plans"][KEY]
        self.assertEqual(plan["qty"], 4)
        self.assertEqual(plan["target"], 10890)
        self.assertIsNone(plan["ev"])
        step(1, quote())
        trials = state["trials"]
        self.assertEqual(trials["active"][KEY]["cost"], 32644)
        for h in range(2, 74):
            row = quote(price=12000, partial_floor=12000, partial=4 if h == 7 else 0)
            step(h, row)
            if h < 73:
                self.assertFalse(trials["history"])
        self.assertEqual(trials["history"][0][-1], 6)
        self.assertFalse(trials["active"])

    def test_held_out_losses_scored_after_full_window(self):
        state = {"trials": {"start": T, "history": results()}}
        for h in range(74):
            row = quote() if h < 2 else quote(price=12000, partial=0)
            profit.update(state, T + h * H, {KEY: row}, True)
            if h < 73:
                self.assertNotIn("evaluation", state["trials"])
        stats = state["trials"]["evaluation"]
        self.assertEqual(stats["actual"], -32644)
        self.assertGreater(stats["estimated"], 0)
        self.assertGreater(stats["absolute"], stats["flat"])
        self.assertIn("mean estimated", insights.opportunities(state, str, compact))

    def test_no_fill_and_gap(self):
        p = profit.candidate(KEY, quote(), T, [])
        for row in (quote(price=12000), quote(depth=[39]), quote(comparable=False)):
            self.assertIsNone(profit.entry(row, p, T + H))
        self.assertIsNone(profit.entry(quote(), p, T + 2 * H))
        state = {}
        profit.update(state, T, {KEY: quote()}, True)
        profit.update(state, T + 2 * H, {KEY: quote()}, False)
        self.assertFalse(state["trials"]["active"])
        self.assertFalse(state["plans"])

    def test_price_bounce_without_demand_is_loss(self):
        state = {}
        for h in range(74):
            row = quote() if h < 2 else quote(price=14000, partial=0)
            profit.update(state, T + h * H, {KEY: row}, True)
        self.assertEqual(state["trials"]["history"][0][-1], 0)

    def test_cost_limits_and_evidence(self):
        for row in (
            quote(depth=[9]),
            quote(partial=0),
            quote(prior=8100),
            quote(price=500000, prior=900000),
        ):
            self.assertIsNone(profit.candidate(KEY, row, T, []))
        for n in (0, 19):
            self.assertIsNone(profit.candidate(KEY, quote(), T, results(n))["ev"])
        good = profit.candidate(KEY, quote(), T, results())
        self.assertGreater(good["ev"], 0)
        self.assertLess(good["ev"], good["profit"])
        self.assertLessEqual(good["score"], 100)
        self.assertEqual(good["hours"], 8)
        self.assertLessEqual(
            profit.spend(good["max_buy"], 4) * 108, profit.net(good["target"], 4) * 100
        )
        bad = profit.candidate(KEY, quote(), T, results(hours=0))
        self.assertLess(bad["ev"], 0)
        self.assertIn("Pass", insights.plan_text({"plans": {KEY: bad}}, KEY, compact))
        self.assertLess(
            profit.candidate(KEY, quote(noise=0.18), T, [])["score"], good["score"]
        )

    def test_paper_ledger_and_equal_age_comparison(self):
        state = {
            "models": {"24": {"n": 0}},
            "trials": {"start": T, "history": results()},
        }
        with store.db(self.path) as c:

            def tick(h, row):
                book = {KEY: row}
                profit.update(state, T + h * H, book, True)
                lab.simulate(c, T + h * H, book, {}, state)

            tick(0, quote())
            a = state["accounts"]["profit"]
            self.assertIn("pending", a)
            self.assertEqual(a["cash"], lab.CAPITAL)
            tick(1, quote())
            self.assertEqual(a["cash"], lab.CAPITAL - 32644)
            tick(2, quote(price=11000, partial_floor=11000))
            self.assertEqual(a["cash"], lab.CAPITAL + 8738)
            self.assertIn("Waiting", insights.comparison(c, state))
            state["trials"]["as_of"] = T + 73 * H
            self.assertIn("+0.87g", insights.comparison(c, state))

    def test_windows_require_history_and_ignore_future(self):
        with store.db(self.path) as c:
            row = SimpleNamespace(stamp=T, item=int(KEY), feed="commodities")
            self.assertIn("0/3 Sundays", insights.windows(c, row))
            c.executemany(
                "insert into history values(?,?,?,?,?,?,?)",
                [
                    (
                        int(KEY),
                        T + h * H,
                        "commodities",
                        80
                        if (15 + h) % 24 < 3
                        else 120
                        if 17 <= (15 + h) % 24 < 20
                        else 100,
                        100,
                        0,
                        0,
                    )
                    for h in range(-24 * 23, 25)
                ],
            )
            text = insights.windows(c, row)
            self.assertIn("12am to 3am", text)
            self.assertIn("over 3 Sundays", text)
            self.assertIn("+20.0%", text)
