"""Offline Phase 3 integration and forward-only evaluation."""

import io
import json
import math
import tempfile
import time
import unittest
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

from hyped_ogre.features import market_lab as lab
from hyped_ogre.features import market_store as store


def listing(i, price, q, bucket="LONG", item=14256):
    return {
        "id": i,
        "item": {"id": item},
        "quantity": q,
        "unit_price": price,
        "time_left": bucket,
    }


class LabTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "market.db"
        self.t = int(time.time()) - 120 * lab.HOUR
        store.maintain(self.path, 113)

    def add(self, h, rows, feed="commodities"):
        t = self.t + h * lab.HOUR
        data = json.dumps({"id": 113, "name": "Horde", "auctions": rows}).encode()
        with patch.object(time, "time", return_value=t + 1):
            store.ingest(
                self.path,
                113,
                feed,
                formatdate(t, usegmt=True),
                io.BytesIO(data),
                research={14256, 14342},
            )

    def frame(self, kind, h, feed="commodities"):
        with store.db(self.path) as c:
            return lab.decode(
                c.execute(
                    "select data from lab_frames where kind=? and f=? and t=?",
                    (kind, feed, self.t + h * lab.HOUR),
                ).fetchone()[0]
            )

    def state(self):
        with store.db(self.path) as c:
            self.assertFalse(c.execute("select * from lab_errors").fetchall())
            return lab.decode(
                c.execute(
                    "select data from lab_state where f='commodities'"
                ).fetchone()[0]
            )

    def test_depth_weighting_timers_partial_and_isolation(self):
        self.add(0, [listing(1, 100, 12), listing(2, 101, 4), listing(3, 150, 99)])
        self.add(
            1,
            [
                listing(1, 100, 1, "SHORT"),
                listing(2, 101, 2, "MEDIUM"),
                listing(3, 105, 3),
                listing(4, 110, 4, "VERY_LONG"),
                listing(5, 120, 6, "?"),
                listing(6, 500, 4),
                listing(7, 600, 10, item=14342),
            ],
        )
        book = self.frame("focus", 1)
        row = book["14256"]
        self.assertEqual(row["depth"], [3, 6, 10, 16])
        self.assertEqual(row["quartiles"], [105, 110, 120])
        self.assertEqual(row["timers"], [6, 1, 2, 7, 4])
        self.assertEqual(row["largest"], 6)
        self.assertEqual(row["partial"], 13)
        self.assertEqual(row["partial_floor"], 100)
        self.assertEqual(book["14342"]["material_floor"], 201)
        self.add(1, [])
        self.add(1, [listing(1, 999, 2)], "items")
        self.assertEqual(self.frame("focus", 1), book)
        self.assertEqual(self.frame("book", 1, "items")["price"], [999])
        self.add(4, [listing(2, 101, 1)])
        self.assertFalse(self.frame("focus", 4)["14256"]["comparable"])
        self.assertEqual(self.frame("focus", 4)["14256"]["partial"], 0)

    def test_forecast_scoring_and_restart(self):
        for h in range(17):
            self.add(h, [listing(1, 100, 100)])
        self.assertFalse(self.frame("forecast", 10))
        frozen = self.frame("forecast", 11)
        self.assertEqual(self.state()["models"]["6"]["n"], 0)
        store.maintain(self.path, 113)
        self.add(17, [listing(1, 125, 80)])
        models = self.state()["models"]
        self.assertEqual(models["6"]["n"], 1)
        self.assertAlmostEqual(models["6"]["error"], math.log(1.25))
        self.assertAlmostEqual(models["6"]["naive"], math.log(1.25))
        self.assertEqual(models["12"]["n"], 0)
        self.assertEqual(frozen, self.frame("forecast", 11))
        self.assertGreater(self.frame("forecast", 17)["14256"][2]["6"], 0)
        self.add(18, [])
        self.assertEqual(self.state()["models"]["6"]["n"], 1)
        for h in range(19, 85):
            self.add(h, [listing(1, 110, 80)])
        self.assertEqual(self.state()["models"]["72"]["n"], 2)
        with store.db(self.path) as c:
            body = lab.summary(c, True)
            self.assertIn("72h", body)
            self.assertIn("1,000g", body)
            self.assertLess(len(body), 2000)

    def test_research_failure_preserves_collector(self):
        with patch.object(lab, "learn", side_effect=ValueError("hidden")):
            self.add(0, [listing(1, 100, 10)])
        with store.db(self.path) as c:
            self.assertEqual(
                c.execute("select count(*) from lab_frames").fetchone()[0], 0
            )
            self.assertEqual(c.execute("select p from history").fetchone()[0], 100)
            self.assertIn("ValueError", lab.summary(c))
            self.assertNotIn("hidden", lab.summary(c))
        self.add(1, [listing(1, 90, 10)])
        self.assertEqual(self.state()["items"], 1)

    def test_entry_exit_and_expiry(self):
        state = {"models": {"24": {"n": 500}}}
        row = {
            "price": 100,
            "depth": [120, 120],
            "partial": 10,
            "partial_floor": 100,
            "baseline": 150,
            "comparable": True,
        }
        book = {"1": row}
        forecasts = {"1": (100, [], {"24": math.log(1.5)})}
        with store.db(self.path) as c:

            def step(h):
                row["levels"] = [[row["price"], 120]]
                lab.simulate(c, self.t + h * lab.HOUR, book, forecasts, state)

            step(0)
            a = state["accounts"]["median"]
            self.assertEqual(a["cash"], lab.CAPITAL)
            self.assertFalse(a["held"])
            step(1)
            self.assertEqual(a["held"]["1"]["qty"], 10)
            self.assertEqual(a["cash"], lab.CAPITAL - 1021)
            forecasts.clear()
            row.update(price=155, partial=0)
            step(2)
            self.assertEqual(a["closed"], 0)
            row.update(partial=10, partial_floor=155)
            step(3)
            self.assertEqual(a["cash"], lab.CAPITAL - 1021 + 1425)
            self.assertEqual(state["accounts"]["model"]["wins"], 1)
            forecasts["1"] = (100, [], {"24": 0})
            row.update(price=100)
            step(4)
            step(5)
            book.clear()
            forecasts.clear()
            step(77)
            self.assertEqual(a["unsold"], 1)
            self.assertFalse(a["held"])
            self.assertEqual(
                c.execute("select count(*) from lab_trades").fetchone()[0], 3
            )

    def test_gap_cancels_order_and_cold_model_waits(self):
        state = {"models": {"24": {"n": 499}}}
        row = {
            "price": 100,
            "depth": [1000000, 1000000],
            "levels": [[100, 1000000]],
            "partial": 100000,
            "baseline": 200,
            "comparable": True,
        }
        with store.db(self.path) as c:
            lab.simulate(c, self.t, {"1": row}, {"1": (100, [], {"24": 0.5})}, state)
            self.assertNotIn("pending", state["accounts"]["model"])
            self.assertEqual(state["accounts"]["median"]["pending"]["qty"], 100)
            lab.simulate(c, self.t + 2 * lab.HOUR, {"1": row}, {}, state)
            self.assertFalse(state["accounts"]["median"]["held"])

    def test_retention_is_independent_of_raw_history(self):
        with store.db(self.path) as c:
            for kind in lab.LIMITS:
                lab.save(c, kind, "items", self.t, {"a": 1})
                lab.save(c, kind, "items", self.t + 31 * lab.DAY, {"b": 2})
            self.assertEqual(
                c.execute(
                    "select kind from lab_frames where t=?", (self.t,)
                ).fetchall(),
                [("focus",)],
            )
            with patch.dict(lab.LIMITS, {"book": (30, 0)}):
                lab.save(c, "book", "items", self.t + 32 * lab.DAY, {"c": 1})
            self.assertEqual(
                c.execute(
                    "select count(*) from lab_frames where kind='book'"
                ).fetchone()[0],
                0,
            )

    def test_item_readout_and_duplicate_trade_safety(self):
        for h in range(12):
            self.add(h, [listing(1, 100, 200)])
        self.add(12, [listing(2, 60, 170)])
        self.add(13, [listing(2, 60, 160)])
        self.add(14, [listing(2, 60, 150)])
        self.assertIn("14256", self.state()["accounts"]["median"]["held"])
        old = self.state()
        store.maintain(self.path, 113)
        self.add(14, [listing(2, 60, 150)])
        self.assertEqual(old, self.state())
        with store.db(self.path) as c:
            text = lab.inspect_item(c, 14256, str)
            self.assertIn("holding", text)
            self.assertIn("Learning", text)
            self.assertIn("Depth", text)
            self.assertIn("No tracked", lab.inspect_item(c, 123, str))
        self.add(15, [listing(3, 150, 150)])
        self.assertEqual(self.state()["accounts"]["median"]["closed"], 0)
        self.add(16, [listing(3, 150, 110)])
        self.assertEqual(self.state()["accounts"]["median"]["closed"], 1)
        with store.db(self.path) as c:
            self.assertIn("simulated ×", lab.inspect_item(c, 14256, str))

    def test_profit_trial_across_hourly_ingests_and_restart(self):
        for h in range(91):
            price = 8000 if h in (12, 13, 14, 89, 90) else 11000
            if 15 <= h <= 88:
                price = 11100  # Above the frozen target, with no equal-price queue.
            self.add(h, [listing(1, price, 420 - h * 2)])
            if h == 48:
                store.maintain(self.path, 113)
        state = self.state()
        self.assertEqual(state["trials"]["history"][0][-2:], ["14256", 2])
        self.assertEqual(state["plans"]["14256"]["trials"], 1)
        self.assertEqual(state["accounts"]["profit"]["mark"], lab.CAPITAL)
        self.assertNotIn("pending", state["accounts"]["profit"])

    def test_no_paper_entry_on_stale_feed(self):
        t = self.t
        with store.db(self.path) as c:
            c.execute(
                "create temp table fresh(id int,item int,q int,p real,bucket int)"
            )
            lab.process(c, "commodities", t, False, set(), t + 5401)
        self.assertNotIn("accounts", self.state())
