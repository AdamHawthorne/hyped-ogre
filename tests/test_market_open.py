"""Offline checks for quantity-matched opening text and private previews."""

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from hyped_ogre.features import market
from hyped_ogre.features import market_lab as lab
from hyped_ogre.features import market_store as store


class OpeningTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        store.maintain(self.path, 113)
        # First morning after the UK clocks move forward.
        self.now = int(datetime(2026, 3, 29, 9, tzinfo=market.UK).timestamp())
        self.last = int(datetime(2026, 3, 28, 20, 15, tzinfo=market.UK).timestamp())
        with store.db(self.path) as c:
            c.executemany(
                "insert into feed(f,stamp) values(?,?)",
                [(f, self.now - 2700) for f in market.FEEDS],
            )
            c.executemany(
                "insert into live values('commodities',?,?,?,?)",
                [
                    (1, 10646, 1, 1000),
                    (2, 10646, 100, 2000),
                    (3, 13444, 20, 3000),
                    (4, 13457, 6, 4000),
                    (5, 13458, 4, 1000),
                    (6, 13512, 1, 30000),
                ],
            )
            old = {
                "10646": {"levels": [[1000, 1], [2250, 4]]},
                "13444": {"levels": [[2000, 5]]},
                "13457": {"levels": [[4000, 5]]},
                "13458": {"levels": [[1100, 5]]},
                "13512": {"levels": [[30000, 1]]},
            }
            lab.save(c, "focus", "commodities", self.last, old)
            lab.save(c, "focus", "commodities", self.last + 3600, {})

    def test_full_lots_only_and_no_lookahead(self):
        text = market.opening_text(self.path, self.now)
        self.assertIn("20:15", text)
        self.assertIn("1 of 4 raid supplies rose, 1 fell and 2 held steady", text)
        self.assertIn("fell 10.0%, from 1g to 90s", text)
        self.assertIn("4g 40s", text)
        self.assertIn("40s more than last night", text)
        self.assertIn("40s more than the lowest", text)
        self.assertNotIn("Nature Protection", text)
        self.assertLessEqual(len(text.encode("utf-16-le")), 4000)

    def test_old_frames_and_stale_feed(self):
        with store.db(self.path) as c:
            c.execute(
                "update lab_frames set data=?", (lab.encode({"10646": {"price": 1}}),)
            )
        text = market.opening_text(self.path, self.now)
        self.assertIn("leaving out overnight changes", text)
        self.assertNotIn("rose", text)
        self.assertIn("90s", text)
        self.assertIsNone(market.opening_text(self.path, self.now + 2701))

    async def test_preview_stays_private(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.previewed = False
        staff = MagicMock(spec=discord.TextChannel)
        staff.permissions_for.return_value.view_channel = False
        x = MagicMock(channel=staff, channel_id=1)
        x.response.defer = AsyncMock()
        x.followup.send = AsyncMock()
        with patch.object(market.time, "time", return_value=self.now):
            await market.Market.preview.callback(cog, x, morning=True)
        x.followup.send.assert_awaited_once()
        self.assertTrue(x.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("market open", x.followup.send.await_args.args[0])
        self.assertIsNone(store.setting(self.path, "last"))
        staff.send.assert_not_called()

    async def test_retry_and_restart_do_not_edit_the_open(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.room = market.ROOM
        cog.last_board = None
        channel = MagicMock()
        channel.send = AsyncMock(return_value=MagicMock(id=456))
        store.setting(self.path, "enabled", 1)
        with patch.object(market, "slot", return_value="2026-03-29-09"):
            with patch.object(market.time, "time", return_value=self.now + 3600):
                await cog.publish_board(channel)
            self.assertIsNone(store.setting(self.path, "last"))
            with patch.object(market.time, "time", return_value=self.now):
                await cog.publish_board(channel)
                store.maintain(self.path, 113)
                await cog.publish_board(channel)
        channel.send.assert_awaited_once()
        payload = channel.send.await_args.kwargs
        self.assertEqual(
            set(payload), {"content", "silent", "suppress_embeds", "allowed_mentions"}
        )
        self.assertTrue(payload["silent"] and payload["suppress_embeds"])
        self.assertFalse(payload["allowed_mentions"].to_dict()["parse"])
        self.assertIsNone(store.setting(self.path, "board"))
        channel.get_partial_message.assert_not_called()

    async def test_default_preview_sends_both_privately_and_false_only_evening(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.previewed = False
        staff = MagicMock(spec=discord.TextChannel)
        staff.permissions_for.return_value.view_channel = False
        x = MagicMock(channel=staff, channel_id=1)
        x.response.defer = AsyncMock()
        x.followup.send = AsyncMock()
        with patch.object(market.time, "time", return_value=self.now):
            await market.Market.preview.callback(cog, x)
            first, second = x.followup.send.await_args_list
            self.assertEqual(first.args[0], market.opening_text(self.path, self.now))
            self.assertIn("Resale opportunities", first.args[0])
            self.assertIsInstance(second.kwargs["view"], discord.ui.LayoutView)
            self.assertTrue(first.kwargs["ephemeral"] and second.kwargs["ephemeral"])
            x.followup.send.reset_mock()
            await market.Market.preview.callback(cog, x, morning=False)
            x.followup.send.assert_awaited_once()
            self.assertIn("view", x.followup.send.await_args.kwargs)
        for key in ("board", "last", "enabled"):
            self.assertIsNone(store.setting(self.path, key))
        staff.send.assert_not_called()

    def test_matching_raid_savings_exclude_current_thin_and_future_prices(self):
        stamp = self.now - 2700
        with store.db(self.path) as c:
            for h in [*range(24, 34), -1, 0]:
                lab.save(
                    c,
                    "focus",
                    "commodities",
                    stamp - h * lab.HOUR,
                    {
                        "10646": {"levels": [[1000, 1], [3500, 4]]},
                        "13444": {"levels": [[2000, 5]]},
                        "13512": {"levels": [[70000, 1]]},
                    },
                )
        self.assertNotIn("Stock up", market.opening_text(self.path, self.now))
        with store.db(self.path) as c:
            lab.save(
                c,
                "focus",
                "commodities",
                stamp - 35 * lab.HOUR,
                {
                    "10646": {"levels": [[1000, 1], [3500, 4]]},
                    "13444": {"levels": [[2000, 5]]},
                    "13512": {"levels": []},
                },
            )
        text = market.opening_text(self.path, self.now)
        self.assertIn("saves 60s (40%)", text)
        self.assertIn("50s above the recent median", text)
        self.assertNotIn("saves 4g", text)
        self.assertIn("Flask of Supreme Power at 3g", text)

    def test_investments_require_current_unchanged_depth_and_evidence(self):
        from hyped_ogre.features import market_profit as profit

        stamp = self.now - 2700
        row = dict(
            price=3000,
            prior=4000,
            noise=0,
            comparable=True,
            partial=4,
            units=20,
            levels=[[3000, 20]],
            depth=[20, 20],
        )

        def report(n=20, result=6, **updates):
            history = [[stamp - 50, "depth:1:1", "13444", result]] * n
            plan = profit.candidate("13444", row, stamp, history)
            state = {"plans": {"13444": plan | updates}}
            with store.db(self.path) as c:
                c.execute(
                    "insert or replace into lab_state values('commodities',?,?)",
                    (stamp, lab.encode(state)),
                )
            return market.opening_text(self.path, self.now)

        text = report()
        self.assertIn("2 × Major Mana Potion", text)
        self.assertIn("Target 40s each", text)
        self.assertIn("Estimated net **+", text)
        self.assertIn("20/20 similar lots", text)
        self.assertIn("Watch only", report(19))
        self.assertIn("19/20", report(19))
        for text in (
            report(19),
            report(result=0),
            report(t=stamp - 3600),
            report(group="1:1"),
        ):
            self.assertNotIn("Estimated net", text)
        with store.db(self.path) as c:
            c.execute("update live set q=1 where item=13444")
        self.assertNotIn("Estimated net", report())
        with store.db(self.path) as c:
            c.execute("update live set q=20 where item=13444")
            c.execute(
                "insert into lab_errors values('commodities',?,'ValueError')", (stamp,)
            )
        self.assertIn("waiting for fresh resale data", report())
