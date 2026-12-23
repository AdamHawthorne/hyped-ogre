"""Offline checks only. No bot login, production volume or Blizzard requests."""

import io
import json
import sqlite3
import tempfile
import time
import unittest
from email.utils import formatdate
from pathlib import Path
from unittest.mock import MagicMock, patch

from hyped_ogre.features import market
from hyped_ogre.features import market_store as s


def listing(i=1, q=10, p=20):
    return {"id": i, "item": {"id": 123}, "quantity": q, "unit_price": p}


class MarketTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "market.db"
        s.maintain(self.path, 113)
        self.t = int(time.time()) - 7200

    def add(self, rows, delta=0, f="items", name="Horde Auction House"):
        data = {
            "id": 113,
            "name": name,
            "auctions": rows,
            "ruleset": {
                "href": "https://eu.api.blizzard.com/data/wow/ruleset/1?namespace=dynamic-forever-eu"
            },
        }
        s.ingest(
            self.path,
            113,
            f,
            formatdate(self.t + delta, usegmt=True),
            io.BytesIO(json.dumps(data).encode()),
        )

    def test_restart_and_partial(self):
        self.add([listing()])
        s.maintain(self.path, 113)
        self.add([listing()])
        self.add([listing(q=4), listing(2, 7, 25)], 3600)
        _, series, n, cost = s.quote(self.path, 123, 6, 1)
        self.assertEqual(
            series, [(self.t, 20, 10, None, None), (self.t + 3600, 20, 11, 7, 6)]
        )
        self.assertEqual((n, cost), (6, 130))

    def test_disappearance(self):
        self.add([listing()])
        self.add([], 60)
        self.assertEqual(s.quote(self.path, 123, 1, 1)[1][-1][1:], (None, 0, 0, 10))

    def test_rollback(self):
        self.add([listing()])
        with self.assertRaises(sqlite3.IntegrityError):
            self.add([listing(), listing()], 60)
        with self.assertRaises(ValueError):
            self.add([listing()], -1)
        with self.assertRaises(ValueError):
            self.add([], 120, name="Alliance Auction House")
        with self.assertRaises(ValueError):
            s.maintain(self.path, 115)
        self.assertEqual(s.state(self.path)["items"][1], self.t)
        self.assertEqual(s.quote(self.path, 123, 11, 7)[2:], (10, 200))

    def test_two_feeds(self):
        self.add(
            [
                {"id": 1, "item": {"id": 123}, "quantity": 2, "buyout": 30},
                {"id": 2, "item": {"id": 123}, "quantity": 1, "bid": 5},
            ]
        )
        self.add([listing()], f="commodities")
        _, pts, n, cost = s.quote(self.path, 123, 20, 1)
        self.assertEqual(pts, [(self.t, 15, 13, None, None)])
        self.assertEqual((n, cost), (12, 230))

    def test_names_and_retention(self):
        self.add([listing()])
        self.assertEqual(s.missing(self.path), [(123,)])
        s.save_name(self.path, 123, "Black Lotus")
        self.assertEqual(s.lookup(self.path, "lot"), [(123, "Black Lotus")])
        with patch.object(time, "time", return_value=self.t + 31 * s.DAY):
            s.maintain(self.path, 113)
        self.assertFalse(s.lookup(self.path, "lot"))
        self.assertFalse(s.state(self.path))
        self.assertEqual(s.quote(self.path, 123, 1, 30)[1:], ([], 0, 0))

    def test_private_report(self):
        self.add([listing()])
        data = market.report(self.path, 123, 5, 7)
        self.assertIn("STALE", data["embed"].description)
        self.assertIn("Missing commodities", data["embed"].description)
        self.assertEqual(data["file"].fp.read(4), b"\x89PNG")
        self.assertEqual(
            [x.value for x in market.Market.price.parameters[-1].choices],
            [1, 7, 14, 30],
        )

    async def test_conditional(self):
        self.add([listing()])
        session = MagicMock()
        session.get.return_value.__aenter__.return_value.status = 304
        cog = MagicMock(path=self.path, house=113)
        state = s.state(self.path)
        await market.Market.get_feed(cog, session, "items", "", state)
        self.assertEqual(
            session.get.call_args.kwargs["headers"]["If-Modified-Since"],
            state["items"][0],
        )
        self.assertEqual(s.state(self.path)["items"][1], self.t)

    def test_cadence_excludes_repeats_and_long_gap_volume(self):
        self.t -= 7200
        self.add([listing()])
        self.add([listing()], 3600)
        self.add([listing()], 3600)
        s.checked(self.path, "items")
        self.add([listing()], 7202)
        self.add([], 14000)
        self.add([listing()], f="commodities")
        self.assertEqual(
            s.cadence(self.path), {"items": (4, 3602, 1), "commodities": (1, None, 0)}
        )
        self.assertEqual(s.quote(self.path, 123, 1, 1)[1][-1][3:], (None, None))

    async def test_wrong_house_does_not_start(self):
        bot = MagicMock()
        with patch.dict("os.environ", FOREVER_PVP_HORDE_HOUSE="114"):
            await market.setup(bot)
        bot.add_cog.assert_not_called()
        self.assertEqual(market.HOUSE, 113)
