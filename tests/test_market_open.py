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
from hyped_ogre.features import market_open as opening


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
                    (7, 13452, 20, 3000),
                    (4, 13457, 6, 4000),
                    (5, 13458, 4, 1000),
                    (6, 13512, 1, 30000),
                ],
            )
            old = {
                "10646": {"levels": [[1000, 1], [2250, 4]]},
                "13452": {"levels": [[2000, 5]]},
                "13457": {"levels": [[4000, 5]]},
                "13458": {"levels": [[1100, 5]]},
                "13512": {"levels": [[30000, 1]]},
            }
            lab.save(c, "focus", "commodities", self.last, old)
            lab.save(c, "focus", "commodities", self.last + 3600, {})

    def test_full_lots_only_and_no_lookahead(self):
        text = market.opening_text(self.path, self.now)
        self.assertIn("20:15", text)
        self.assertIn("1g 50s · up 50s", text)
        self.assertIn("90s · down 10s", text)
        self.assertIn("only 1 at 10s", text)
        self.assertNotIn("Raid shopping", text)
        self.assertNotIn("resale picks", text)
        self.assertNotIn("Nature Protection", text)
        self.assertLessEqual(len(text.encode("utf-16-le")), 4000)

    def test_old_frames_and_stale_feed(self):
        with store.db(self.path) as c:
            c.execute(
                "update lab_frames set data=?", (lab.encode({"10646": {"price": 1}}),)
            )
        text = market.opening_text(self.path, self.now)
        self.assertNotIn("last night", text)
        self.assertNotIn("rose", text)
        self.assertIn("Raid watchlist", text)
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
            self.assertIn("Goblin Sapper Charge", first.args[0])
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
                        "13452": {"levels": [[2000, 5]]},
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
                    "13452": {"levels": [[2000, 5]]},
                    "13512": {"levels": []},
                },
            )
        text = market.opening_text(self.path, self.now)
        self.assertIn("Save **60s** (40%)", text)
        self.assertIn("Wait for 1g or less for the lot", text)
        self.assertNotIn("Save **4g**", text)
        self.assertIn("Flask of Supreme Power** · 3g", text)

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
        self.assertNotIn("resale picks", report(19))
        self.assertNotIn("19/20", report(19))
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
        self.assertNotIn("resale picks", report())

    def test_legacy_depth_bands_bound_quantity_and_never_invent_prices(self):
        old = dict(price=100, units=120, depth=[1, 2, 5, 7])
        self.assertEqual(opening.bounds(old, 1), (100, 100))
        self.assertEqual(opening.bounds(old, 5), (500, 535))
        self.assertIsNone(opening.bounds(old, 8))
        self.assertIsNone(opening.bounds(old | {"levels": [[100, 1]]}, 5))
        self.assertEqual(
            opening.bounds(old | {"levels": [[100, 1], [108, 4]]}, 5), (532, 532)
        )
        with store.db(self.path) as c:
            c.execute("delete from lab_frames")
            for hour in range(1, 13):
                lab.save(
                    c,
                    "focus",
                    "commodities",
                    self.now - hour * lab.HOUR,
                    {
                        "10646": old | {"price": 2500},
                        "13444": old | {"price": 2700},
                        "13512": old | {"price": 25000},
                    },
                )
        text = market.opening_text(self.path, self.now)
        self.assertIn("Save at least **35s**", text)
        self.assertIn("Wait for 2g 50s", text)
        # 1g50 looks high vs 5 x 27s, but not vs the upper bound.
        self.assertNotIn("Mana Potion", text)

    def test_server_emoji_priority_and_fallback(self):
        def emoji(key, usable=True, available=True):
            obj = MagicMock()
            obj.name = key
            obj.is_usable.return_value = usable
            obj.available = available
            obj.__str__.return_value = f"<:{key}:123>"
            return obj

        guild = MagicMock(
            emojis=[
                emoji("Hyped_Major_Mana_Potion"),
                emoji("manaPot"),
                emoji("GFPP"),
                emoji("GFrPP", False),
                emoji("frost", available=False),
                emoji("Pots"),
                emoji("flask"),
                emoji("Sapper"),
            ]
        )
        _, label = opening.guild_labels(
            market.opening_icons(guild), market.BASKET_NAMES, market.ESSENTIALS
        )
        self.assertTrue(label(13444, 5).startswith("<:Hyped_Major_Mana_Potion:123>"))
        self.assertTrue(label(13457, 5).startswith("<:GFPP:123>"))
        self.assertTrue(label(13456, 5).startswith("<:Pots:123>"))
        self.assertTrue(label(13510, 1).startswith("<:flask:123>"))
        self.assertTrue(label(10646, 5).startswith("<:Sapper:123>"))
        self.assertNotIn("<:", label(13933, 5))

    async def test_same_guild_art_in_preview_and_post(self):
        cog = object.__new__(market.Market)
        cog.room, cog.path = market.ROOM, self.path
        staff = MagicMock(spec=discord.TextChannel)
        staff.permissions_for.return_value.view_channel = False
        x = MagicMock(channel=staff, channel_id=1)
        x.response.defer = AsyncMock()
        x.followup.send = AsyncMock()
        channel = MagicMock()
        channel.send = AsyncMock()
        e = MagicMock()
        e.name = "mongoose"
        e.available = e.is_usable.return_value = True
        e.__str__.return_value = "<a:mongoose:123>"
        channel.guild.emojis = x.guild.emojis = [e]
        store.setting(self.path, "enabled", 1)
        with patch.object(market.time, "time", return_value=self.now), patch.object(
            market, "slot", return_value="2026-03-29-09"
        ):
            await market.Market.preview.callback(cog, x, morning=True)
            await cog.publish_board(channel)
        preview = x.followup.send.await_args.args[0]
        self.assertIn("<a:mongoose:123> **5 × Elixir of the Mongoose**", preview)
        self.assertEqual(channel.send.await_args.kwargs["content"], preview)

    def test_recurring_price_window_is_only_a_watch(self):
        with store.db(self.path) as c:
            c.execute("delete from lab_frames")
            for days in range(1, 6):
                date = datetime.fromtimestamp(self.now - days * lab.DAY, market.UK)
                for hour in (12, 13, 18, 19):
                    t = int(date.replace(hour=hour, minute=15).timestamp())
                    p = 2000 if hour < 15 else 2800
                    lab.save(
                        c, "focus", "commodities", t, {"10646": {"levels": [[p, 30]]}}
                    )
        text = market.opening_text(self.path, self.now)
        self.assertIn("Price pattern · watch only", text)
        self.assertIn("5/5 days", text)
        self.assertNotIn("Estimated net", text)
        with store.db(self.path) as c:
            c.execute("delete from lab_frames where t=(select min(t) from lab_frames)")
        self.assertNotIn("Price pattern", market.opening_text(self.path, self.now))

    def test_quiet_market_sets_purchase_limits(self):
        with store.db(self.path) as c:
            c.execute("delete from lab_frames")
            for hour in range(1, 13):
                lab.save(
                    c,
                    "focus",
                    "commodities",
                    self.now - hour * lab.HOUR,
                    {"13452": {"levels": [[3000, 50]]}},
                )
        text = market.opening_text(self.path, self.now)
        self.assertIn("buy at 1g 35s or less", text)
        self.assertNotIn("No trade", text)

    def test_hyped_profession_art_and_three_hour_drop(self):
        icons = {
            name: f"<:{name}:123>"
            for name in (
                "alchemy",
                "engineering",
                "cooking",
                "telescope",
                "ogrecoin",
                "blacksmithing",
                "enchanting",
                "herbalism",
                "pepepinch",
                "check",
            )
        }
        _, label = opening.guild_labels(icons, market.BASKET_NAMES, market.ESSENTIALS)
        for i, key in (
            (13457, "alchemy"),
            (13444, "alchemy"),
            (13510, "alchemy"),
            (10646, "engineering"),
            (250070, "cooking"),
            (18262, "blacksmithing"),
            (13463, "herbalism"),
        ):
            self.assertTrue(label(i, 5).startswith(icons[key]))
        with store.db(self.path) as c:
            c.execute("insert into live values('commodities',99,9224,5,6397)")
            lab.save(
                c,
                "focus",
                "commodities",
                self.now - 2700 - 3 * lab.HOUR,
                {"9224": {"price": 12398, "units": 314, "depth": [10, 30, 90, 125]}},
            )
        text = market.opening_text(self.path, self.now, icons)
        self.assertIn("<:alchemy:123> **5 × Potion of Demon Slaying**", text)
        self.assertIn("3g 19s 85c", text)
        self.assertIn("down at least 3g 5c (48%)", text)
        self.assertNotIn("Stock up", text)
        with store.db(self.path) as c:
            for hour in range(24, 36):
                lab.save(
                    c,
                    "focus",
                    "commodities",
                    self.now - 2700 - hour * lab.HOUR,
                    {"9224": {"levels": [[4305, 100]]}},
                )
        elevated = market.opening_text(self.path, self.now, icons)
        self.assertIn("Still at least 48% above", elevated)
        self.assertIn("<:pepepinch:123> Wait or sell spares", elevated)
        self.assertNotIn("Stock up", elevated)

    def test_priorities_and_no_protection_including_resale(self):
        from hyped_ogre.features import market_profit as profit

        stamp = self.now - 2700
        row = dict(
            price=3000,
            prior=4000,
            noise=0,
            comparable=True,
            partial=4,
            units=100,
            levels=[[3000, 100]],
            depth=[100, 100],
        )
        history = [[stamp - 50, "depth:1:1", "13457", 6]] * 20
        plan = profit.candidate("13457", row, stamp, history)
        self.assertGreater(plan["ev"], 0)
        with store.db(self.path) as c:
            c.execute("update live set q=100,p=3000 where item=13457")
            c.execute(
                "insert into lab_state values('commodities',?,?)",
                (stamp, lab.encode({"plans": {"13457": plan}})),
            )
            c.executemany(
                "insert into live values('commodities',?,?,?,?)",
                [
                    (i, i, 20, p)
                    for i, p in [
                        (9224, 7700),
                        (274274, 440000),
                        (260814, 14500),
                        (18641, 3000),
                        (18262, 40000),
                    ]
                ],
            )
            for h in range(24, 36):
                lab.save(
                    c,
                    "focus",
                    "commodities",
                    stamp - h * lab.HOUR,
                    {
                        "13457": {"levels": [[30000, 100]]},
                        "18262": {"levels": [[50000, 100]]},
                        "13452": {"levels": [[4000, 100]]},
                        "9224": {"levels": [[9000, 100]]},
                        "10646": {"levels": [[3000, 100]]},
                        "260814": {"levels": [[16000, 100]]},
                    },
                )
        text = market.opening_text(
            self.path,
            self.now,
            {"engineering": "<:engineering:123>", "alchemy": "<:alchemy:123>"},
        )
        for name in (
            "Mongoose",
            "Demon Slaying",
            "Flask of Natural Aggression",
            "Flask of Supreme Power",
            "Goblin Sapper Charge",
            "Elemental Sharpening Stone",
        ):
            self.assertIn(name, text)
        self.assertIn("<:alchemy:123> **5 × Potion of Demon Slaying", text)
        self.assertIn("<:engineering:123> **5 × Goblin Sapper Charge", text)
        self.assertNotIn("Protection Potion", text)
        self.assertNotIn("resale picks", text)
        self.assertLessEqual(len(text.encode("utf-16-le")), 4000)

    def test_volume_affects_order_but_not_lot_cost(self):
        items = [18641, 10646]
        prices = {18641: 5000, 10646: 10000}
        usual = {18641: (6600, 6600), 10646: (11500, 11500)}
        buys, _, _ = opening.raid_calls(
            items,
            prices,
            usual,
            {i: 5 for i in items},
            {},
            {},
            None,
            str,
            lambda i, q: str(i),
        )
        self.assertIn("10646 · 10000", buys[0])
        self.assertIn("Save **1500**", buys[0])
