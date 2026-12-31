"""Offline checks only. No bot login, production volume or Blizzard requests."""

import asyncio
import io
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import UTC
from email.utils import formatdate
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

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
        self.assertEqual(s.lookup(self.path, "lot"), [(123, "Black Lotus")])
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

    async def test_plain_channel(self):
        row = listing()
        row["item"]["id"] = 13468
        self.add([row])
        self.assertEqual(s.lookup(self.path, "black lot"), [(13468, "Black Lotus")])
        self.assertEqual(s.channel(self.path), 0)
        s.channel(self.path, 777)
        s.maintain(self.path, 113)
        cog = object.__new__(market.Market)
        cog.room = s.channel(self.path)
        cog.path = self.path
        msg = MagicMock(content="black lotus", webhook_id=None, reply=AsyncMock())
        msg.guild.id = market.GUILD_ID
        msg.author.bot = False
        msg.channel.id = 778
        await cog.on_message(msg)
        msg.reply.assert_not_awaited()
        msg.channel.id = 777
        await cog.on_message(msg)
        embed = msg.reply.await_args.kwargs["embed"]
        self.assertEqual(embed.title, "Black Lotus")
        self.assertIn(f"Last update <t:{self.t}:R>", embed.description)
        self.assertNotIn("Compared", embed.description)
        self.assertNotIn("UTC", embed.description)
        self.assertEqual(s.channel(self.path, 0), 0)

    async def test_ambiguous(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        s.save_name(self.path, 1, "Flask of A")
        s.save_name(self.path, 2, "Flask of B")
        result = await cog.search("flask", 5)
        self.assertEqual(len(result["view"].children[0].options), 2)
        self.assertIsNone(await cog.search("hello everyone", 5))

    async def test_fetch_name(self):

        self.add([listing()])
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.name_lock = asyncio.Lock()
        cog.next_lookup = cog.retry = 0
        with (
            patch.object(market, "access_token", new=AsyncMock(return_value="fake")),
            patch.object(market.aiohttp, "ClientSession") as factory,
        ):
            session = MagicMock()
            factory.return_value.__aenter__.return_value = session
            response = session.get.return_value.__aenter__.return_value
            response.status = 200
            response.json = AsyncMock(
                return_value={"id": 123, "name": {"en_GB": "Example"}}
            )
            result = await cog.search("123", 5)
            self.assertEqual(result["embed"].title, "Example")
            self.assertEqual(s.lookup(self.path, "example"), [(123, "Example")])

    def test_hourly_volume(self):
        self.assertEqual(market.hourly_volume([(0, 1, 1, None, None)]), {})
        rows = [(3600 * i, 1, 1, 20, 30) for i in range(720)]
        rows.append((719 * 3600 + 5, 1, 1, 2, 3))
        hours = market.hourly_volume(rows)
        self.assertEqual(len(hours), 720)
        self.assertEqual(hours[719], [22, 33])
        with patch.object(market.ImageDraw.ImageDraw, "text") as draw:
            market.chart(rows, 30)
            self.assertIn(
                "Peak hourly volume 33", [call.args[1] for call in draw.call_args_list]
            )

    def test_timer_upgrade(self):
        self.add([listing()])
        with s.db(self.path) as c:
            c.execute("drop table timers")
            c.execute("drop table timer_counts")
        s.maintain(self.path, 113)
        self.assertEqual(s.quote(self.path, 123, 1, 1)[2], 1)
        self.add([listing() | {"time_left": "LONG"}, listing(2)], 3600)
        self.add([listing() | {"time_left": "MEDIUM"}], 7200)
        self.add([listing() | {"time_left": "SHORT"}], 7200, "commodities")
        with s.db(self.path) as c:
            self.assertEqual(
                c.execute(
                    "select bucket,earliest,latest from timers where f='items'"
                ).fetchall(),
                [(2, self.t + 10800, self.t + 14400)],
            )
            self.assertEqual(
                c.execute(
                    "select count(*) from timer_counts where bucket=0"
                ).fetchone(),
                (1,),
            )
        self.assertEqual(
            s.timer_coverage(self.path), {"items": (1, 1), "commodities": (1, 1)}
        )
        with patch.object(time, "time", return_value=self.t + 31 * s.DAY):
            s.maintain(self.path, 113)
        with s.db(self.path) as c:
            self.assertFalse(c.execute("select * from timers").fetchall())
            self.assertFalse(c.execute("select * from timer_counts").fetchall())

    def test_sales_stack(self):
        old = [
            listing(i, 10, p) | {"time_left": timer}
            for i, p, timer in [
                (1, 20, "LONG"),
                (2, 10, "LONG"),
                (3, 30, "LONG"),
                (4, 30, "SHORT"),
                (5, 20, "LONG"),
                (6, 10, "MEDIUM"),
                (7, 40, "OTHER"),
            ]
        ]
        self.add(old, f="commodities")
        self.add([old[0] | {"quantity": 6}], 3600, "commodities")
        points = s.quote(self.path, 123, 1, 7)[1]
        parts = s.breakdown(self.path, 123, points)
        self.assertEqual(list(parts.values()), [[14, 10, 10, 30]])
        self.assertEqual(sum(next(iter(parts.values()))), points[-1][4])
        data = market.report(self.path, 123, 1, 7)
        self.assertIn("Est. sales **14**", data["embed"].fields[-1].value)
        self.assertEqual(data["file"].fp.read(4), b"\x89PNG")

    def test_no_false_sales(self):
        self.t -= 4000
        old = [listing(i, 10, i * 10) | {"time_left": "VERY_LONG"} for i in (1, 2)]
        self.add(old)
        self.add([old[1]], 3600)
        pts = s.quote(self.path, 123, 1, 7)[1]
        self.assertEqual(
            list(s.breakdown(self.path, 123, pts).values()), [[0, 0, 0, 10]]
        )
        self.add([], 10100)
        self.assertIsNone(s.quote(self.path, 123, 1, 7)[1][-1][4])

    def test_removals_without_survivors_or_timers(self):
        self.add([listing() | {"time_left": "VERY_LONG"}], f="commodities")
        self.add([], 3600, "commodities")
        self.add([listing(3), listing(4)], f="items")
        self.add([], 3600, "items")
        pts = s.quote(self.path, 123, 1, 7)[1]
        self.assertEqual(
            list(s.breakdown(self.path, 123, pts).values()), [[0, 0, 0, 30]]
        )

    def test_queries(self):
        for term in [
            "Black Lotus",
            "PC Black Lotus",
            "price check: Black Lotus",
            "Check [Black Lotus]",
            "pricecheck for Black Lotus?",
        ]:
            self.assertEqual(market.query_text(term)[0], "Black Lotus")
        self.assertEqual(
            market.query_text("https://www.wowhead.com/classic/item=13468/black-lotus")[
                0
            ],
            "13468",
        )
        self.assertFalse(market.query_text("<@123>")[0])

    def test_public_volume(self):
        self.add([listing()])
        self.add([], 3600)
        card = market.report(self.path, 123, 1, 1)["embed"]
        self.assertEqual(
            card.fields[-1].value, "+0 in · 10 out\n**Best time to buy:** Pending"
        )
        for word in (
            "Est. sales",
            "Unknown",
            "Likely cancellations",
            "Possible expiries",
        ):
            self.assertNotIn(word, card.fields[-1].value)

    def test_brief(self):
        self.t -= 11 * 3600
        for hour in range(13):
            self.add(
                [listing(q=6, p=90 if hour == 12 else 100) | {"item": {"id": 13468}}],
                hour * 3600,
                "commodities",
            )
        self.add([], 11 * 3600)
        self.add([listing() | {"item": {"id": 647}}], 12 * 3600)
        now = self.t + 12 * 3600
        card = market.brief(self.path, now)
        for label in (
            f"**{market.markup('MoveTo')} Big movers**",
            "**🔭 Watchlist - Message chat for a price check.**",
            "• [Black Lotus]",
        ):
            self.assertIn(label, card.description)
        with s.db(self.path) as c:
            c.execute("update live set q=1")
        self.assertIn(
            f"**{market.markup('MoveTo')} Big movers**",
            market.brief(self.path, now).description,
        )
        for old in ("Potential buys", "📈", "near low", "**["):
            self.assertNotIn(old, str(card.to_dict()))
        self.assertIsNone(market.brief(self.path, now + 6000))

    def test_slots(self):
        from datetime import datetime

        for stamp in [
            "2026-12-23T09:00:00+00:00",
            "2026-07-23T08:00:00+00:00",
            "2026-07-23T20:00:00+00:00",
        ]:
            self.assertTrue(market.slot(datetime.fromisoformat(stamp)))
        self.assertIsNone(
            market.slot(datetime.fromisoformat("2026-12-23T11:00:00+00:00"))
        )
        self.assertFalse(s.claim(self.path, "2026-12-23-09"))
        s.setting(self.path, "enabled", 1)
        self.assertTrue(s.claim(self.path, "2026-12-23-09"))
        s.maintain(self.path, 113)
        self.assertFalse(s.claim(self.path, "2026-12-23-09"))
        self.assertTrue(s.claim(self.path, "2026-12-23-21"))

    async def test_preview_gate(self):
        cog = object.__new__(market.Market)
        cog.room = market.ROOM
        cog.path = self.path
        cog.previewed = False
        interaction = MagicMock(channel_id=market.ROOM)
        interaction.response.send_message = AsyncMock()
        await market.Market.schedule.callback(cog, interaction, True)
        self.assertFalse(s.setting(self.path, "enabled"))
        await market.Market.preview.callback(cog, interaction)
        self.assertFalse(cog.previewed)

    def test_summary_layout(self):
        rows = [
            listing(i, p=100) | {"item": {"id": i}}
            for i in (13468, 13510, 13511, 13512, 647)
        ]
        self.add(rows)
        self.add(
            [
                row | {"unit_price": price}
                for row, price in zip(rows, (20, 110, 110, 900, 300))
            ],
            3600,
        )
        self.add([], 3600, "commodities")
        card = market.brief(self.path, self.t + 3600)
        self.assertIsNone(card.title)
        self.assertTrue(card.description.startswith("## Ogre AH Trends and Checker\n"))
        self.assertEqual(card.thumbnail.url, "https://i.vgy.me/aVktlR.png")
        self.assertTrue(
            card.description.endswith(f"Last updated: <t:{self.t + 3600}:R>")
        )
        self.assertIn("Alchemy  ↗ 10.0%", card.description)
        self.assertNotIn("Raid consumables", card.description)
        self.assertIn("forever/item=13512", card.description)
        self.assertNotIn("forever/item=647", card.description)
        self.assertNotIn("BoE watch", str(card.to_dict()))

    async def test_class_menu(self):
        view = market.Supplies(self.path)
        self.assertTrue(view.is_persistent())
        self.assertEqual(len(view.classes.options), 9)
        self.assertEqual(len(market.GUIDES), 28)
        self.add(
            [
                listing(i) | {"item": {"id": i}}
                for i in set(market.ITEMS) | market.CLASS_ITEMS
            ]
        )
        for key, ids in market.GUIDES.items():
            cls = key.split("/")[0]
            pages = market.class_pages(self.path, cls, key)
            self.assertTrue(pages)
            self.assertTrue(all(len(p.description) < 4096 for p in pages))
            fields = [field for page in pages for field in page.fields]
            self.assertTrue(fields)
            seen = []
            for field in fields:
                self.assertLessEqual(len(field.value), 1024)
                self.assertNotIn("No buyout", field.value)
                for line in field.value.splitlines():
                    item = int(line.split("item=")[1].split(")")[0])
                    seen.append(item)
                    self.assertIn(
                        item, market.CLASS_OPTIONS[field.name.split(" · ")[0]]
                    )
            self.assertCountEqual(seen, market.guide_items(key))
            self.assertNotIn(13468, ids)
        x = MagicMock(guild_id=market.GUILD_ID, data={"values": ["druid"]})
        x.response.defer = AsyncMock()
        x.followup.send = AsyncMock()
        await view.classes.callback(x)
        result = x.followup.send.await_args.kwargs
        self.assertTrue(result["ephemeral"])
        self.assertEqual(len(result["view"].spec.options), 5)
        x.data["values"] = [result["view"].spec.options[1].value]
        x.edit_original_response = AsyncMock()
        await result["view"].spec.callback(x)
        x.edit_original_response.assert_awaited_once()

    def test_single_summary_and_limits(self):
        rows = [
            listing(i, p=100) | {"item": {"id": i}}
            for i in set(market.WATCH).union(*market.BASKETS.values())
        ]
        self.add(rows)
        self.add(rows, 3600)
        self.add([], 3600, "commodities")
        now = self.t + 3600
        card = market.brief(
            self.path, now, {"alchemy": "<:alchemy:111>", "cooking": "<:cooking:222>"}
        )
        self.assertIn(
            "\n**Profession trends**\n**<:alchemy:111> Alchemy", card.description
        )
        self.assertEqual(card.description.count("## "), 1)
        for row in card.description.splitlines():
            if "forever/item=" in row:
                self.assertTrue(row.startswith("• [") and "**" not in row)
        self.assertIn("<:alchemy:111>", card.description)
        self.assertEqual(
            card.description.split(
                "**🔭 Watchlist - Message chat for a price check.**"
            )[0].count("forever/item="),
            27,
        )
        self.assertFalse(card.footer.text)
        self.assertLessEqual(len(card), 6000)
        self.assertLessEqual(len(card.description), 4096)
        self.assertTrue(all(len(f.value) <= 1024 for f in card.fields))
        for old in ("Arrows ", "Top 3 by listed units", "⚔", "🛡"):
            self.assertNotIn(old, str(card.to_dict()))

        self.assertNotIn("Raid consumables", str(card.to_dict()))
        self.assertEqual(
            card.description.split(
                "**🔭 Watchlist - Message chat for a price check.**"
            )[0].count("• ["),
            27,
        )

    def test_high_price_and_mooncloth(self):
        self.add(
            [
                listing(i, q=n, p=price) | {"item": {"id": i}}
                for i, n, price in [
                    (14342, 1, 500),
                    (14047, 500, 1),
                    (14048, 200, 4),
                    (14256, 2, 600),
                ]
            ],
            7200,
        )
        self.add([], 7200, "commodities")
        desc = market.brief(self.path, self.t + 7200).description
        for name in ("Mooncloth", "Felcloth", "Runecloth"):
            self.assertIn(f"• [{name}]", desc)
        self.assertNotIn("Bolt of Runecloth", desc)

    def test_no_budget_or_unpriced_supplies(self):
        self.add([listing(1) | {"item": {"id": 3385}}])
        page = market.class_pages(self.path, "druid")[0]
        self.assertFalse(page.fields)
        self.assertNotIn("No buyout", page.description)
        self.assertNotIn("Includes alternatives", page.description)

    def test_guild_icons(self):
        emoji = MagicMock()
        emoji.name = "Alchemy"
        emoji.available = True
        emoji.__str__.return_value = "<:Alchemy:123>"
        self.assertEqual(
            market.profession_icons(MagicMock(emojis=[emoji])),
            {"alchemy": "<:Alchemy:123>"},
        )

    def test_listed_and_requested(self):
        now = self.t + 7200
        ids = [14048, 14047, 14256, 14342, 14341, 4339]
        self.add(
            [listing(i, q=n) | {"item": {"id": i}} for n, i in enumerate(ids, 1)], 7200
        )
        self.add([], 7200, "commodities")
        with s.db(self.path) as c:
            c.executemany(
                "insert into price_requests values(?,?,?)",
                [(now, i, n) for n, i in enumerate(ids, 1)]
                + [(now - 7 * s.DAY, 14048, 100)],
            )
        card = market.brief(self.path, now)
        lines = (
            card.description.split("Tailoring**\n")[1]
            .split("\n**🔭 Watchlist - Message chat for a price check.**")[0]
            .splitlines()
        )
        self.assertEqual(len(lines), 3)
        for line, item in zip(lines, [14342, 4339, 14341]):
            self.assertEqual(
                line,
                f"• [{market.BASKET_NAMES[item]}](https://www.wowhead.com/forever/item={item}) · 20c",
            )
        watch = card.description.split(
            "**🔭 Watchlist - Message chat for a price check.**\n"
        )[1]
        self.assertEqual(len(watch.splitlines()), 14)
        self.assertEqual(watch.count("Only snapshot"), 6)
        self.assertIn("1. [Bolt of Mageweave]", watch.splitlines()[0])
        self.assertNotRegex(watch, r"\d+ checks?\b")
        self.assertIn("6. [Bolt of Runecloth]", watch)
        self.assertIn("20c", watch)
        self.assertLessEqual(len(watch), 1024)

    async def test_public_requests_and_refresh(self):
        s.setting(self.path, "raid_board", 0)  # Explicit legacy embed override.
        self.add([listing() | {"item": {"id": 13468}}], 7200)
        self.add([], 7200, "commodities")
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.room = market.ROOM
        cog.board_lock = asyncio.Lock()
        cog.bot = MagicMock()
        channel = cog.bot.get_channel.return_value
        channel.guild.id = market.GUILD_ID
        channel.id = market.ROOM
        channel.send = AsyncMock(return_value=MagicMock(id=12345))
        edit = channel.get_partial_message.return_value.edit = AsyncMock()
        with patch.object(market, "slot", return_value="2026-12-23-21"):
            tick = market.Market.bulletin.coro
            await tick(cog)
            channel.send.assert_not_awaited()
            s.setting(self.path, "enabled", 1)
            await tick(cog)
            self.assertTrue(channel.send.await_args.kwargs["silent"])
            await tick(cog)
            edit.assert_not_awaited()
            private = await cog.search("Black Lotus", 5, private=True)
            self.assertNotIn("requested_item", private)
            msg = MagicMock(
                content="pc black lotus",
                webhook_id=None,
                reply=AsyncMock(),
                channel=channel,
                guild=channel.guild,
            )
            msg.author.bot = False
            msg.id = 123455
            msg.reply.return_value.id = 123456
            await cog.on_message(msg)
            msg.reply.assert_awaited_once()
            self.assertNotIn("requested_item", msg.reply.await_args.kwargs)
            await tick(cog)
            channel.get_partial_message.assert_called_once_with(12345)
            edit.assert_awaited_once()
            updated = edit.await_args.kwargs["embed"].description
            self.assertIn("1. [Black Lotus]", updated)
            self.assertNotIn("1 check", updated)
            await tick(cog)
            channel.send.assert_awaited_once()
            edit.assert_awaited_once()

    def test_warrior_expanded_options(self):
        self.add(
            [
                listing(i) | {"item": {"id": i}}
                for i in set(market.ITEMS) | market.CLASS_ITEMS
            ]
        )
        pages = market.class_pages(self.path, "warrior")
        fields = {f.name: f.value for page in pages for f in page.fields}
        self.assertGreater(len(fields["Elixirs"].splitlines()), 4)
        self.assertIn("Elixirs · continued", fields)
        self.assertIn("Smoked Desert Dumplings", fields["Food"])
        self.assertIn("Juju Might", fields["Juju and other buffs"])
        self.assertIn("Goblin Sapper Charge", fields["Engineering"])
        self.assertNotIn("Lesser Mana Potion", str(fields))
        self.assertTrue(
            any(
                "item=" + str(i) + ")" in str(fields)
                for i in market.CLASS_ITEMS - set(market.COVERAGE)
            )
        )

    def test_uncapped_class_coverage(self):
        self.add(
            [listing(i, p=12345678) | {"item": {"id": i}} for i in market.CLASS_ITEMS]
        )
        self.assertTrue(set().union(*market.HYJAL.values()) <= market.CLASS_ITEMS)
        self.assertTrue(
            {i for i, name in market.ITEMS.items() if "Elixir" in name}
            <= set(market.CLASS_OPTIONS["Elixirs"])
        )
        for cls in market.CLASSES:
            expected = set().union(
                *(
                    market.guide_items(key)
                    for key in market.GUIDES
                    if key.startswith(cls + "/")
                )
            )
            pages = market.class_pages(self.path, cls)
            seen = []
            for page in pages:
                self.assertLessEqual(len(page), 6000)
                for field in page.fields:
                    self.assertLessEqual(len(field.value), 1024)
                    seen.extend(
                        int(line.split("item=")[1].split(")")[0])
                        for line in field.value.splitlines()
                    )
            self.assertCountEqual(seen, expected)
        fury = next(k for k in market.GUIDES if k.startswith("warrior/fury/"))
        self.assertTrue({20452, 12404, 9206} <= market.guide_items(fury))

    def schedule_context(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.room = market.ROOM
        cog.previewed = True
        cog.board_lock = asyncio.Lock()
        cog.last_board = None
        cog.bot = MagicMock()
        channel = cog.bot.get_channel.return_value
        channel.id = market.ROOM
        channel.guild.id = market.GUILD_ID
        channel.send = AsyncMock(return_value=MagicMock(id=345))
        channel.get_partial_message.return_value.edit = AsyncMock()
        x = MagicMock(channel=channel, channel_id=market.ROOM, guild_id=market.GUILD_ID)
        x.response.defer = AsyncMock()
        x.followup.send = AsyncMock()
        return cog, x

    async def test_immediate_first_board(self):
        self.add([listing() | {"item": {"id": 13468}}], 7200)
        self.add([listing() | {"item": {"id": 10646}}], 7200, "commodities")
        cog, x = self.schedule_context()
        enable = market.Market.schedule.callback
        tick = market.Market.bulletin.coro
        with patch.object(market, "slot", return_value=None):
            await asyncio.gather(enable(cog, x, True), enable(cog, x, True), tick(cog))
            x.channel.send.assert_awaited_once()
            self.assertTrue(x.channel.send.await_args.kwargs["silent"])
            self.assertTrue(x.followup.send.await_args.kwargs["ephemeral"])
            self.assertEqual(s.setting(self.path, "board"), 345)
            self.assertIsNone(s.setting(self.path, "last"))
        with patch.object(market, "slot", return_value="2026-12-24-09"):
            await tick(cog)
            await tick(cog)
            self.assertEqual(x.channel.send.await_count, 2)

    async def test_enable_in_slot_and_disable(self):
        self.add([listing() | {"item": {"id": 13468}}], 7200)
        self.add([listing() | {"item": {"id": 10646}}], 7200, "commodities")
        cog, x = self.schedule_context()
        with patch.object(market, "slot", return_value="2026-12-24-09"):
            await market.Market.schedule.callback(cog, x, True)
            await market.Market.bulletin.coro(cog)
            x.channel.send.assert_awaited_once()
            self.assertEqual(s.setting(self.path, "last"), "2026-12-24-09")
            await market.Market.schedule.callback(cog, x, False)
        with patch.object(market, "slot", return_value="2026-12-24-21"):
            await market.Market.bulletin.coro(cog)
            x.channel.send.assert_awaited_once()

    async def test_first_board_waits_for_prices(self):
        cog, x = self.schedule_context()
        with patch.object(market, "slot", return_value=None):
            await market.Market.schedule.callback(cog, x, True)
            x.channel.send.assert_not_awaited()
            self.assertIn("Waiting", x.followup.send.await_args.args[0])
            self.add([listing() | {"item": {"id": 13468}}], 7200)
            self.add([], 7200, "commodities")
            await market.Market.bulletin.coro(cog)
            await market.Market.bulletin.coro(cog)
            x.channel.send.assert_awaited_once()

    async def test_skullflame_and_local_search(self):
        self.add(
            [
                listing() | {"item": {"id": 1168}},
                listing(2) | {"item": {"id": 1168}},
                listing(3),
            ]
        )
        self.assertEqual(s.name_coverage(self.path), (1, 2))
        s.save_name(self.path, 1168, None)
        s.seed_names(self.path, market.BASKET_NAMES)
        self.assertEqual(
            s.lookup(self.path, "Skullflame Shield"), [(1168, "Skullflame Shield")]
        )
        self.assertFalse(s.lookup(self.path, "Mooncloth"))
        cog = object.__new__(market.Market)
        cog.path = self.path
        for term in ("Skullflame Shield", "skull flame shield", "shield skullflame"):
            result = await cog.search(term, 5)
            self.assertEqual(result["embed"].title, "Skullflame Shield")
            self.assertEqual(result["requested_item"], 1168)
        s.save_name(self.path, 123, "Nature's Gift")
        self.assertEqual(
            s.loose_lookup(self.path, "Natures Gift"), [(123, "Nature's Gift")]
        )
        self.assertEqual(s.name_coverage(self.path), (2, 2))

    def test_wowhead_validation(self):
        xml = (
            b'<wowhead><item id="123"><name><![CDATA[Example]]></name></item></wowhead>'
        )
        self.assertEqual(market.wowhead_name(xml, 123), "Example")
        self.assertIsNone(market.wowhead_name(xml, 124))
        self.assertIsNone(market.wowhead_name(xml + xml, 123))
        self.assertIsNone(market.wowhead_name(b"<html>blocked</html>", 123))
        self.assertIsNone(
            market.wowhead_name(xml.replace(b"Example", b"@everyone"), 123)
        )

    async def test_wowhead_after_blizzard_miss_and_board_refresh(self):
        self.add([listing()], 7200)
        self.add([], 7200, "commodities")
        cog, x = self.schedule_context()
        cog.name_lock = asyncio.Lock()
        cog.next_lookup = cog.next_wowhead = cog.retry = 0
        s.save_name(self.path, 123, None)
        with s.db(self.path) as c:
            s.record_request(c, 123)
        self.assertEqual(s.fallback_ids(self.path), [(123,)])
        with patch.object(market, "slot", return_value=None):
            await market.Market.schedule.callback(cog, x, True)
            self.assertIn(
                "Item 123", x.channel.send.await_args.kwargs["embed"].description
            )
            with patch.object(market.aiohttp, "ClientSession") as factory:
                session = MagicMock()
                factory.return_value.__aenter__.return_value = session
                response = session.get.return_value.__aenter__.return_value
                response.status = 200

                async def chunks(size):
                    yield b'<wowhead><item id="123"><name>Exam'
                    yield b"ple</name></item></wowhead>"

                response.content = MagicMock()
                response.content.iter_chunked = chunks
                result = await cog.search("123", 5)
                self.assertEqual(result["embed"].title, "Example")
                session.get.assert_called_once_with(
                    "https://www.wowhead.com/forever/item=123&xml",
                    allow_redirects=False,
                )
                self.assertEqual(s.fallback_ids(self.path), [])
                self.assertEqual(s.lookup(self.path, "example"), [(123, "Example")])
                self.assertEqual(s.name_coverage(self.path), (1, 1))
            await market.Market.bulletin.coro(cog)
            x.channel.send.assert_awaited_once()
            edit = x.channel.get_partial_message.return_value.edit
            edit.assert_awaited_once()
            self.assertIn("Example", edit.await_args.kwargs["embed"].description)
        s.save_name(self.path, 123, "Blizzard")
        s.save_fallback(self.path, 123, "Outdated")
        self.assertEqual(s.quote(self.path, 123, 1, 7)[0], "Blizzard")

    async def test_wowhead_backoff(self):
        self.add([listing()])
        cog = object.__new__(market.Market)
        cog.path = self.path
        cog.next_wowhead = 0
        cog.retry = 0
        with patch.object(market.aiohttp, "ClientSession") as factory:
            session = MagicMock()
            factory.return_value.__aenter__.return_value = session
            response = session.get.return_value.__aenter__.return_value
            response.status = 429
            response.headers = {"Retry-After": "1200"}
            await cog.wowhead_lookup(123)
            self.assertGreater(cog.next_wowhead, time.monotonic() + 1190)
            self.assertEqual(cog.retry, 0)
            self.assertFalse(s.claim_fallback(self.path, 123))
            self.assertFalse(s.claim_fallback(self.path, 999))
            self.assertEqual(s.name_coverage(self.path), (0, 1))

    async def test_status_counts_live_ids_once(self):
        self.add([listing(), listing(2), listing(3) | {"item": {"id": 1168}}], 7200)
        self.add([listing(4)], 7200, "commodities")
        s.save_name(self.path, 98765, "No longer listed")
        cog, x = self.schedule_context()
        cog.error = "OK"
        cog.house = 113
        cog.retry = 0
        await market.Market.status.callback(cog, x)
        self.assertIn(
            "1/2 live IDs (50.0%) · 1 missing", x.followup.send.await_args.args[0]
        )

    async def test_failed_name_does_not_block_other_items(self):
        self.add([listing(i) | {"item": {"id": i}} for i in (50001, 50002, 50003)])
        cog, _ = self.schedule_context()
        cog.name_errors = {}
        session = MagicMock()
        first, second, third = MagicMock(), MagicMock(), MagicMock()
        first.__aenter__.return_value.status = 503
        second.__aenter__.return_value.status = 404
        third.__aenter__.return_value.status = 200
        third.__aenter__.return_value.json = AsyncMock(
            return_value={"id": 50003, "name": "Example"}
        )
        session.get.side_effect = [first, second, third]
        with patch.object(market.asyncio, "sleep", AsyncMock()):
            await cog.index_names(session, time.monotonic() + 60)
        self.assertIn("HTTP 503", cog.name_batch)
        self.assertEqual(s.name_progress(self.path), (1, 3, 1, 1, 1, 0))
        self.assertEqual(s.fallback_ids(self.path), [(50002,)])
        self.assertIn(50001, cog.name_errors)
        self.assertTrue(s.claim_fallback(self.path, 50002))
        self.assertEqual(s.name_progress(self.path), (1, 3, 1, 1, 0, 1))

    async def test_name_rate_limit_preserved(self):
        self.add([listing()])
        cog, _ = self.schedule_context()
        cog.name_errors = {}
        session = MagicMock()
        r = session.get.return_value.__aenter__.return_value
        r.status = 429
        r.headers = {"Retry-After": "1200"}
        await cog.index_names(session, time.monotonic() + 60)
        self.assertGreater(cog.retry, time.time() + 1190)
        self.assertIn("HTTP 429", cog.name_batch)
        self.assertEqual(s.missing(self.path), [(123,)])

    async def test_fallback_timeout_retries_after_untried(self):
        self.add([listing(), listing(2) | {"item": {"id": 456}}])
        for item in (123, 456):
            s.save_name(self.path, item, None)
        cog, _ = self.schedule_context()
        cog.next_wowhead = 0
        with patch.object(market.aiohttp, "ClientSession", side_effect=TimeoutError):
            await cog.wowhead_lookup(123)
        self.assertEqual(cog.fallback_result, "TimeoutError")
        self.assertEqual(s.fallback_ids(self.path), [(456,)])
        with patch.object(s.time, "time", return_value=time.time() + 3601):
            self.assertEqual(s.fallback_ids(self.path), [(456,), (123,)])

    def test_local_forever_names_fill_live_gaps_only(self):
        names = s.forever_names()
        self.assertEqual(len(names), 23758)
        self.assertEqual(names[268605], "Letter of Recommendation: Alchemy")
        self.assertEqual(names[14867], "Warleader's Leggings")
        self.assertEqual(names[1168], "Skullflame Shield")
        self.add(
            [listing(i) | {"item": {"id": i}} for i in (268605, 14867, 1168, 99999999)]
        )
        s.save_name(self.path, 1168, "Existing verified name")
        s.save_name(self.path, 268605, None)
        self.assertTrue(s.claim_fallback(self.path, 268605))
        for _ in range(2):
            s.seed_market_names(self.path, {})
        self.assertEqual(s.name_coverage(self.path), (3, 4))
        self.assertEqual(
            s.lookup(self.path, "Warleader's Leggings"), [(14867, names[14867])]
        )
        self.assertEqual(
            s.lookup(self.path, "existing"), [(1168, "Existing verified name")]
        )
        self.assertEqual(s.missing(self.path), [(99999999,)])
        self.assertFalse(s.fallback_ids(self.path))
        with s.db(self.path) as c:
            self.assertEqual(c.execute("select count(*) from names").fetchone()[0], 3)

    async def test_forbidden_pauses_fallback_for_day(self):
        self.add([listing()])
        cog, _ = self.schedule_context()
        cog.next_wowhead = 0
        with patch.object(market.aiohttp, "ClientSession") as factory:
            factory.return_value.__aenter__.return_value = MagicMock()
            response = factory.return_value.__aenter__.return_value.get.return_value.__aenter__.return_value
            response.status = 403
            response.headers = {}
            await cog.wowhead_lookup(123)
            self.assertGreater(cog.next_wowhead, time.monotonic() + s.DAY - 5)

    def test_fallback_priority_and_retry(self):
        self.add([listing(), listing(2) | {"item": {"id": 456}}])
        for item in (123, 456):
            s.save_name(self.path, item, None)
        with s.db(self.path) as c:
            s.record_request(c, 456)
        self.assertEqual(s.fallback_ids(self.path), [(456,), (123,)])
        self.assertTrue(s.claim_fallback(self.path, 456))
        self.assertEqual(s.fallback_ids(self.path), [(123,)])
        with patch.object(time, "time", return_value=time.time() + s.DAY + 1):
            self.assertTrue(s.claim_fallback(self.path, 456))

    def test_watchlist_daily_range(self):
        now = self.t + 7200
        with s.db(self.path) as c:
            self.assertEqual(market.watch_range(c, 123, now), "No buyout seen in 24h")
            c.executemany(
                "insert into history values(?, ?, ?, ?, ?, null, null)",
                [
                    (123, now - s.DAY - 1, "items", 1, 1),
                    (123, now - s.DAY, "items", 500, 2),
                    (123, now - 7200, "items", 200, 1),
                    (123, now - 3600, "items", 200, 1),
                    (123, now - 3600, "commodities", 900, 1),
                    (123, now, "items", None, 0),
                    (123, now + 1, "items", 800, 1),
                ],
            )
            self.assertEqual(
                market.watch_range(c, 123, now),
                f"Low 2s at <t:{now - 3600}:t> · High 5s at <t:{now - s.DAY}:t>",
            )
            self.assertEqual(
                market.watch_range(c, 123, now + 1),
                f"Low 2s at <t:{now - 3600}:t> · High 8s at <t:{now + 1}:t>",
            )
            c.execute("delete from history where p!=200")
            self.assertIn(
                f"Unchanged · last seen 2s at <t:{now - 3600}:t>",
                market.watch_range(c, 123, now),
            )

    def test_full_watchlist_with_ranges(self):
        now = self.t + 7200
        ids = set(market.WATCH).union(*market.BASKETS.values())
        rows = [listing(i, p=12345678) | {"item": {"id": i}} for i in ids]
        for hour in range(12, 0, -1):
            self.add(rows, 7200 - hour * 3600)
        self.add([row | {"unit_price": 22345678} for row in rows], 7200)
        self.add([], 7200, "commodities")
        with s.db(self.path) as c:
            for i in sorted(ids)[:11]:
                c.execute(
                    "insert into names values(?,?,?)",
                    (i, "Long auction item name " * 2, now),
                )
                c.execute("insert into price_requests values(?,?,?)", (now, i, 100))
        card = market.brief(
            self.path,
            now,
            {
                **{
                    k.split()[1].lower(): f"<:{k.split()[1]}:1234567890123456789>"
                    for k in market.BASKETS
                },
                "telescope": "<:telescope:123>",
                "moveto": "<a:MoveTo:456>",
            },
        )
        self.assertLessEqual(len(card), 6000)
        self.assertLessEqual(len(card.description), 4096)
        self.assertTrue(all(len(f.value) <= 1024 for f in card.fields))
        self.assertEqual(
            card.description.count("Low ")
            + sum(f.value.count("Low ") for f in card.fields),
            10,
        )
        body = card.description + "\n" + "\n".join(f.value for f in card.fields)
        for rank in range(1, 11):
            self.assertIn(f"\n{rank}. [Long auction", body)
        self.assertNotIn("11. [", body)
        self.assertEqual(body.count("vs median"), 3)
        self.assertEqual(str(card.to_dict()).count("Watchlist"), 1)
        self.assertNotIn("**[", body)
        self.assertIn(
            "<:telescope:123> Watchlist - Message chat for a price check.",
            [f.name for f in card.fields],
        )
        self.assertIn("<a:MoveTo:456> Big movers", [f.name for f in card.fields])
        self.assertEqual(body.count("Last updated:"), 1)
        self.assertTrue(body.endswith(f"Last updated: <t:{now}:R>"))
        for field in card.fields:
            if "Long auction" in field.value:
                self.assertEqual(
                    field.value.count("Long auction item name Long"),
                    field.value.count("High "),
                )

    def test_compact_price_range_independent_of_chart_period(self):
        self.t -= s.DAY
        self.add([listing(p=1)])
        self.add([listing(p=300)], s.DAY)
        self.add([listing(p=800)], s.DAY + 3600)
        self.add([listing(p=400)], s.DAY + 7200)
        self.add([], s.DAY + 7200, "commodities")
        now = self.t + s.DAY + 7200
        with patch.object(time, "time", return_value=now):
            for days in (1, 7, 14, 30):
                card = market.report(self.path, 123, 1, days)["embed"]
                self.assertEqual(card.description, f"Last update <t:{now}:R>")
                self.assertFalse(card.footer.text)
                self.assertEqual(
                    [field.name for field in card.fields],
                    [
                        "Lowest / unit",
                        "Listed units",
                        "24h unit buyout",
                        "Observed volume",
                    ],
                )
                self.assertEqual(
                    card.fields[2].value,
                    f"Low 3s at <t:{now - 7200}:t>\nHigh 8s at <t:{now - 3600}:t>",
                )
            bulk = market.report(self.path, 123, 5, 7)["embed"]
            self.assertIn("5/5 units", bulk.fields[3].value)
            self.assertNotIn("Estimated cost", str(bulk.to_dict()))

    def test_price_range_little_history(self):
        self.add([listing()])
        self.assertIn(
            "Only snapshot",
            market.report(self.path, 123, 1, 7)["embed"].fields[2].value,
        )
        self.add([listing()], 3600)
        self.assertIn(
            "Unchanged", market.report(self.path, 123, 1, 7)["embed"].fields[2].value
        )
        with patch.object(time, "time", return_value=self.t + 2 * s.DAY):
            self.assertEqual(
                market.report(self.path, 123, 1, 7)["embed"].fields[2].value,
                "No buyout seen in 24h",
            )

    async def test_price_reply_updates_then_expires_after_restart(self):
        self.add([listing(p=100)])
        cog, x = self.schedule_context()
        channel = x.channel
        msg = MagicMock(
            id=788,
            content="123",
            webhook_id=None,
            reply=AsyncMock(return_value=MagicMock(id=789)),
            channel=channel,
            guild=channel.guild,
        )
        msg.author.bot = False
        cog.resolve_id = AsyncMock()
        cog.wowhead_lookup = AsyncMock()
        start = self.t + 7200
        with patch.object(time, "time", return_value=start):
            await cog.on_message(msg)
        s.maintain(self.path, 113)
        cog, x = self.schedule_context()
        target = x.channel.get_partial_message.return_value
        target.delete = AsyncMock()
        tick = market.Market.refresh_replies.coro
        await tick(cog)
        target.edit.assert_not_awaited()
        self.add([listing(p=500)], 3600)
        await tick(cog)
        x.channel.get_partial_message.assert_called_once_with(789)
        target.edit.assert_awaited_once()
        args = target.edit.await_args.kwargs
        self.assertIn("5s", args["embed"].fields[0].value)
        self.assertEqual(args["attachments"][0].filename, "market.png")
        await tick(cog)
        target.edit.assert_awaited_once()
        s.save_name(self.path, 123, "Updated name")
        await tick(cog)
        self.assertEqual(target.edit.await_args.kwargs["embed"].title, "Updated name")
        with patch.object(time, "time", return_value=start + 2 * s.DAY - 1):
            await tick(cog)
            target.delete.assert_not_awaited()
        cog.room = 0
        x.channel.fetch_message = AsyncMock(return_value=msg)
        msg.pinned = False
        msg.edited_at = None
        msg.delete = AsyncMock()
        with patch.object(time, "time", return_value=start + 2 * s.DAY):
            await tick(cog)
            await tick(cog)
            target.delete.assert_awaited_once()
            self.assertEqual(s.due_replies(self.path, True), [])
            with s.db(self.path) as c:
                self.assertEqual(s.most_requested(c, time.time())[0][:2], (123, 1))
        x.channel.fetch_message.assert_awaited_once_with(788)
        msg.delete.assert_awaited_once()

    async def test_picked_reply_only_counts_once_and_keeps_deadline(self):
        self.add([listing()])
        cog, x = self.schedule_context()
        s.track_reply(self.path, 998, None)
        with s.db(self.path) as c:
            expiry = c.execute("select expires from price_replies").fetchone()[0]
        x.user.id = 321
        x.edit_original_response = AsyncMock(return_value=MagicMock(id=998))
        for private in (False, True):
            view = market.ItemChoice(cog, 321, [(123, "A"), (456, "B")], 1, 7, private)
            view.original_id = 996 if private else 997
            select = view.children[0]
            with patch.object(
                type(select),
                "values",
                new_callable=unittest.mock.PropertyMock,
                return_value=["123"],
            ):
                if private:
                    x.edit_original_response.return_value.id = 999
                await select.callback(x)
        s.track_reply(self.path, 998, 123)
        with s.db(self.path) as c:
            self.assertEqual(
                c.execute("select message,item,expires from price_replies").fetchall(),
                [(998, 123, expiry)],
            )
            self.assertEqual(s.most_requested(c, time.time())[0][:2], (123, 1))
            self.assertEqual(
                c.execute("select message,expires from price_originals").fetchall(),
                [(997, expiry)],
            )

    async def test_reply_cleanup_missing_and_retry(self):
        cog, x = self.schedule_context()
        tick = market.Market.refresh_replies.coro
        now = int(time.time())
        with patch.object(time, "time", return_value=now - 2 * s.DAY):
            s.track_reply(self.path, 246, None)
        target = x.channel.get_partial_message.return_value
        target.delete = AsyncMock(side_effect=OSError("offline"))
        with self.assertLogs(market.__name__, level="WARNING"):
            await tick(cog)
        await tick(cog)
        target.delete.assert_awaited_once()
        target.delete.side_effect = market.discord.NotFound(
            MagicMock(status=404, reason="Not Found"), "Gone"
        )
        with patch.object(time, "time", return_value=now + 301):
            await tick(cog)
            self.assertEqual(s.due_replies(self.path, True), [])
        with s.db(self.path) as c:
            self.assertEqual(
                c.execute("select count(*) from price_replies").fetchone()[0], 0
            )

    async def test_original_cleanup_preserves_edits_pins_and_unresolved_queries(self):
        cog, x = self.schedule_context()
        with patch.object(time, "time", return_value=time.time() - 2 * s.DAY):
            s.track_reply(self.path, 100, None, 10)
            s.track_reply(self.path, 101, 123, 11)
            s.track_reply(self.path, 102, 123, 12)
        pinned = MagicMock(pinned=True, edited_at=None, delete=AsyncMock())
        edited = MagicMock(pinned=False, edited_at=123, delete=AsyncMock())
        x.channel.fetch_message = AsyncMock(side_effect=[pinned, edited])
        await cog.expire_originals(x.channel)
        self.assertEqual(x.channel.fetch_message.await_count, 2)
        pinned.delete.assert_not_awaited()
        edited.delete.assert_not_awaited()
        self.assertEqual(s.expired_originals(self.path), [])

    async def test_request_permission_failure_does_not_block_reply(self):
        cog, x = self.schedule_context()
        with patch.object(time, "time", return_value=time.time() - 2 * s.DAY):
            s.track_reply(self.path, 100, 123, 10)
        target = x.channel.get_partial_message.return_value
        target.delete = AsyncMock()
        x.channel.fetch_message = AsyncMock(
            side_effect=market.discord.Forbidden(
                MagicMock(status=403, reason="Forbidden"), "missing permissions"
            )
        )
        with self.assertLogs(market.__name__, level="WARNING"):
            await market.Market.refresh_replies.coro(cog)
        target.delete.assert_awaited_once()
        self.assertFalse(s.due_replies(self.path, True))
        with patch.object(time, "time", return_value=time.time() + 301):
            self.assertEqual(s.expired_originals(self.path), [(10,)])

    def test_archive_14_day_switch_preserves_30_day_chart(self):
        self.t = (int(time.time()) // s.DAY - 20) * s.DAY + 10
        for f in ("items", "commodities"):
            self.add([listing(q=8, p=150)], 0, f)
            self.add([listing(q=6, p=125)], 3600, f)
            self.add([listing(q=6, p=200)], 10800, f)
            self.add([], 14400, f)
        self.add([listing(q=2, p=90)], 19 * s.DAY)
        with s.db(self.path) as c:
            c.execute(
                "insert or replace into flows values(?,?,?,?,?,?)",
                (self.t + 3600, 123, "commodities", 2, 0, 0),
            )
        before = s.quote(self.path, 123, 1, 30)
        flows = s.breakdown(self.path, 123, before[1])
        with patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="30"):
            s.maintain(self.path, 113)
            with s.db(self.path) as c:
                self.assertEqual(
                    c.execute("select count(*) from history").fetchone()[0], 9
                )
        with patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="14"):
            s.maintain(self.path, 113)
            size = s.archive_status(self.path)
            s.maintain(self.path, 113)
            self.assertEqual(s.archive_status(self.path), size)
            with s.db(self.path) as c:
                self.assertEqual(
                    c.execute("select count(*) from history").fetchone()[0], 1
                )
            self.assertEqual(s.quote(self.path, 123, 1, 30), before)
            self.assertEqual(s.breakdown(self.path, 123, before[1]), flows)
            self.assertEqual(len(s.quote(self.path, 123, 1, 14)[1]), 1)
        day, feeds = next(s.archive_history(self.path, 123, self.t, self.t + s.DAY))
        self.assertEqual(day, self.t - 10)
        data = feeds["commodities"]
        self.assertEqual((data["samples"], data["priced"], data["compared"]), (4, 3, 2))
        self.assertEqual(data["median"], 150)
        self.assertEqual(data["low"], [125, self.t + 3600])
        self.assertEqual(data["high"], [200, self.t + 10800])
        self.assertEqual(data["sales"], 2)
        self.assertEqual(data["removed"], 8)
        self.assertEqual(data["listed_sum"], 20)

    def test_archive_damaged_block_prevents_deletion(self):
        self.t = (int(time.time()) // s.DAY - 20) * s.DAY + 10
        self.add([listing()])
        with patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="30"):
            s.maintain(self.path, 113)
        with s.db(self.path) as c:
            c.execute("delete from market_blocks where kind='prices'")
        with (
            patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="14"),
            self.assertRaisesRegex(ValueError, "Incomplete auction archive"),
        ):
            s.maintain(self.path, 113)
        with s.db(self.path) as c:
            self.assertEqual(c.execute("select count(*) from history").fetchone()[0], 1)
            self.assertEqual(
                c.execute("select pruned from market_days").fetchone()[0], 0
            )

    def test_archive_late_feed_rebuild_and_age_tiers(self):
        self.t = (int(time.time()) // s.DAY - 2) * s.DAY + 10
        self.add([listing()])
        s.maintain(self.path, 113)
        self.add([listing(p=45)], 0, "commodities")
        s.maintain(self.path, 113)
        self.assertEqual(s.archive_status(self.path)[:2], (1, 2))
        with patch.object(time, "time", return_value=self.t + 32 * s.DAY):
            s.maintain(self.path, 113)
            with s.db(self.path) as c:
                self.assertEqual(
                    c.execute(
                        "select count(*) from market_blocks where kind='detail'"
                    ).fetchone()[0],
                    0,
                )
            _, prices = next(
                s.archive_history(self.path, 123, self.t, self.t, prices=True)
            )
            self.assertEqual(prices, {"items": [[10, 20]], "commodities": [[10, 45]]})
        with patch.object(time, "time", return_value=self.t + 367 * s.DAY):
            s.maintain(self.path, 113)
            self.assertFalse(
                list(s.archive_history(self.path, 123, self.t, self.t, prices=True))
            )
            self.assertEqual(
                len(list(s.archive_history(self.path, 123, self.t, self.t))), 1
            )

    def test_archive_failed_write_rolls_back(self):
        self.t = (int(time.time()) // s.DAY - 20) * s.DAY + 10
        self.add([listing()])
        with (
            patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="14"),
            patch.object(s, "pack", side_effect=OSError("full")),
            self.assertRaises(OSError),
        ):
            s.maintain(self.path, 113)
        self.assertEqual(s.archive_status(self.path), (0, 0, 0))
        self.assertEqual(s.quote(self.path, 123, 1, 30)[1][0][1], 20)

    def test_archive_backfill_cannot_prune_ahead_of_verified_days(self):
        day = (int(time.time()) // s.DAY - 22) * s.DAY
        with s.db(self.path) as c:
            c.executemany(
                "insert into history values(?,?,'items',?,1,null,null)",
                ((i, day, 100 + i) for i in range(1, 10001)),
            )
            c.execute(
                "insert into history values(123,?,'items',111,1,null,null)",
                (day + s.DAY,),
            )
        with patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS="14"):
            s.maintain(self.path, 113)
            with s.db(self.path) as c:
                self.assertEqual(
                    c.execute("select t from history").fetchall(), [(day + s.DAY,)]
                )
            self.assertEqual(s.archive_status(self.path)[:2], (1, 10000))
            self.assertEqual(
                [r[1] for r in s.quote(self.path, 123, 1, 30)[1]], [223, 111]
            )
            s.maintain(self.path, 113)
            self.assertEqual(s.archive_status(self.path)[:2], (2, 10001))
            self.assertEqual(
                [r[1] for r in s.quote(self.path, 123, 1, 30)[1]], [223, 111]
            )

    def test_archive_default_and_invalid_setting(self):
        for value in ("", "0", "1", "wrong", "30"):
            with patch.dict("os.environ", OGRE_MARKET_DETAIL_DAYS=value):
                self.assertEqual(s.detail_days(), 30)

    def test_raid_category_times(self):
        from datetime import datetime

        start = int(datetime(2026, 12, 20, tzinfo=UTC).timestamp())
        points = [
            (start + h * 3600, 50 if h % 24 == 4 else 200 if h % 24 == 18 else 100)
            for h in range(72)
        ]
        timing = market.raid_market.timing
        self.assertEqual(timing([points[:4]], points[3][0]), "Timing pending")
        self.assertEqual(timing([points[:24]], points[23][0]), "Low: 4am · High: 6pm")
        self.assertEqual(
            timing([points, [(t, p * 5000) for t, p in points]], points[-1][0]),
            "Buy: 4am · Sell: 6pm",
        )
        self.assertEqual(timing([points, points[-2:]], points[-1][0]), "Timing pending")
        self.assertEqual(
            timing([[(t, 100) for t, p in points]], points[-1][0]), "Prices steady"
        )

    async def test_one_raid_page(self):
        now = self.t + 7200
        self.t = now - 12 * 3600
        ids = sorted(
            set(market.COVERAGE).union(
                *market.raid_market.categories(market.ESSENTIALS).values(),
                {11737, 12640},
            )
        )
        for h in range(13):
            self.add(
                [
                    listing(i, p=(100000 if h < 12 else 123456)) | {"item": {"id": i}}
                    for i in ids
                ],
                3600 * h,
            )
        self.add([], 12 * 3600, "commodities")
        with s.db(self.path) as c:
            for i in ids[:10]:
                c.execute("insert into price_requests values(?,?,?)", (now, i, 100))
                c.execute(
                    "insert into names values(?,?,?)",
                    (i, "Long auction item name " * 2, now),
                )
        icons = {
            "alchemy": "<:alchemy:111>",
            "engineering": "<:engineering:222>",
            "ogrecoin": "<:ogrecoin:333>",
        }
        payload = market.raid_brief(self.path, now, icons)
        header, body = payload
        self.assertEqual(header, "## Raid consumes")
        self.assertLessEqual(len((header + body).encode("utf-16-le")) // 2, 3900)
        for word in (
            "raid log",
            "Price each",
            "3h change",
            "Stock at that price",
            "December raid sample",
            "Protection Potion",
            "Enchant materials",
            "Watchlist",
        ):
            self.assertNotIn(word, header + body)
        for emoji in icons.values():
            self.assertEqual(body.count(emoji), 1)
        alchemy, engineering, misc, footer = body.split("\n\n")
        self.assertTrue(alchemy.startswith("**<:alchemy:111> Alchemy**\n"))
        self.assertTrue(engineering.startswith("**<:engineering:222> Engineering**\n"))
        self.assertTrue(misc.startswith("**<:ogrecoin:333> Misc**\n"))
        self.assertIn("Long auction", misc)
        self.assertEqual(misc.count(" · price check"), 3)
        self.assertGreaterEqual(body.count("forever/item="), 12)
        for item in ("Mongoose", "Demon Slaying", "Flask of"):
            self.assertIn(item, "\n".join(alchemy.splitlines()[1:4]))
        self.assertIn("Goblin Sapper Charge", engineering.splitlines()[1])
        self.assertIn("Elemental Sharpening Stone", misc)
        for section in (alchemy, engineering, misc):
            for line in section.splitlines()[1:]:
                self.assertRegex(
                    line, r"^• \[.+?\]\(https://www\.wowhead\.com/forever/item=\d+\) · "
                )
                if not line.endswith(" · price check"):
                    self.assertIn("↗ 23.5%", line)
                    self.assertIn("10 listed", line)
        self.assertTrue(body.endswith(f"Last updated: <t:{now}:R>"))
        view = market.raid_view(payload)
        self.assertEqual(len(view.to_components()), 1)
        self.assertFalse(view.is_dispatchable())
        self.assertIsNone(market.raid_brief(self.path, now + 6000))

    async def test_raid_preview_is_private_until_explicit_switch(self):
        self.add([listing() | {"item": {"id": 13512}}], 7200)
        self.add([], 7200, "commodities")
        cog, x = self.schedule_context()
        cog.previewed = False
        staff = MagicMock(spec=market.discord.TextChannel)
        staff.permissions_for.return_value.view_channel = False
        preview = MagicMock(channel=staff, channel_id=1)
        preview.response.defer = AsyncMock()
        preview.followup.send = AsyncMock()
        s.setting(self.path, "board", 111)
        s.setting(self.path, "enabled", 1)
        await market.Market.preview.callback(cog, preview)
        private = preview.followup.send.await_args.kwargs
        self.assertTrue(private["ephemeral"])
        self.assertIsInstance(private["view"], market.discord.ui.LayoutView)
        self.assertIsNone(s.setting(self.path, "raid_board"))
        edit = x.channel.get_partial_message.return_value.edit
        edit.assert_not_awaited()
        with patch.object(market, "slot", return_value=None):
            await market.Market.schedule.callback(cog, x, True, raid_board=True)
            self.assertIsNone(edit.await_args.kwargs["embed"])
            self.assertIsInstance(
                edit.await_args.kwargs["view"], market.discord.ui.LayoutView
            )
            await market.Market.bulletin.coro(cog)
            edit.assert_awaited_once()
            self.add([listing(p=333) | {"item": {"id": 13512}}], 7260)
            with patch.object(market.time, "time", return_value=self.t + 7260):
                await market.Market.bulletin.coro(cog)
            self.assertEqual(edit.await_count, 2)
            x.channel.send.assert_not_awaited()
        with patch.object(market, "slot", return_value="2026-12-24-21"), patch.object(
            market.time, "time", return_value=self.t + 7260
        ):
            await market.Market.bulletin.coro(cog)
            sent = x.channel.send.await_args.kwargs
            self.assertTrue(sent["silent"])
            self.assertNotIn("embed", sent)
            self.assertIsInstance(sent["view"], market.discord.ui.LayoutView)

    def test_raid_times_and_reference(self):
        clock = market.raid_market.clock
        self.assertEqual(
            [clock(h) for h in [0, 2, 12, 15]], ["12am", "2am", "12pm", "3pm"]
        )
        self.assertEqual(clock(14, 5), "2:05pm")
        self.add([listing(1, p=100)], 0)
        self.add([listing(1, p=70)], 7200)
        with s.db(self.path) as c:
            self.assertEqual(market.raid_trend(c, 123, 70), "")
        self.t -= 3600
        self.add([listing(1, p=200)], 0, "commodities")
        self.add([listing(1, p=50)], 10800, "commodities")
        with s.db(self.path) as c:
            self.assertEqual(market.raid_trend(c, 123, 50), " ↘ 75.0%")

    def test_extra_raid_choices(self):
        ids = (13513, 250338, 12404, 250955, 250954, 18641)
        self.add([listing(i, p=45) | {"item": {"id": i}} for i in ids], 7200)
        self.add([], 7200, "commodities")
        _, body = market.raid_brief(self.path, self.t + 7200)
        self.assertIn("**Alchemy**\n• [", body)
        self.assertIn("**Engineering**\n• [", body)
        self.assertIn("**Misc**\n• [Dense Sharpening Stone]", body)
        for i in (250338, 12404, 250955, 18641):
            self.assertIn(f"item={i}) · **45c**", body)
        self.assertNotIn("item=250954)", body)
        self.assertNotIn("item=13513)", body)
        self.assertNotIn("→", body)

    def test_index_queue_priority_and_daily_cooldown(self):
        now = int(time.time())
        ids = range(50000, 50310)
        self.add([listing(i) | {"item": {"id": i}} for i in ids])
        s.save_name(self.path, 50000, "Already indexed")
        for i in range(50001, 50006):
            s.save_name(self.path, i, None)
        with s.db(self.path) as c:
            c.execute("insert into price_requests values(?,?,1)", (now, 50309))
            c.execute("update names set updated=? where item=50005", (now - s.DAY - 1,))
        queue = s.missing(self.path)
        self.assertEqual(len(queue), 300)
        self.assertEqual(queue[0], (50309,))
        self.assertTrue(all(item >= 50006 for (item,) in queue))
        for i in range(50006, 50050):
            s.save_name(self.path, i, None)
        self.assertEqual(len(s.fallback_ids(self.path)), 32)
        self.assertIn((50005,), s.missing(self.path))
        self.assertNotIn((50001,), s.missing(self.path))

    def test_chart_revision_refreshes_once(self):
        self.add([listing()])
        s.track_reply(self.path, 999, 123)
        with s.db(self.path) as c:
            c.execute("update price_replies set revision=substr(revision,4)")
        [(message, _, _, revision)] = s.due_replies(self.path, True)
        self.assertEqual(message, 999)
        s.finish_reply(self.path, message, revision)
        self.assertEqual(s.due_replies(self.path, True), [])

    def test_best_buy_per_item_independent_of_chart_length(self):
        from datetime import datetime

        start = int(datetime(2026, 7, 1, tzinfo=UTC).timestamp())
        now = start + 71 * 3600
        self.t = now
        with patch.object(time, "time", return_value=now):
            self.add([listing(p=100)])
            with s.db(self.path) as c:
                c.executemany(
                    "insert into history values(?,?,?,?,?,?,?)",
                    [
                        (
                            123,
                            start + h * 3600,
                            "items",
                            50 if h % 24 == 1 else 100,
                            10,
                            0,
                            0,
                        )
                        for h in range(71)
                    ],
                )
                c.execute("update history set p=1 where t=?", (now - 3600,))
            for days in (1, 7, 30):
                value = market.report(self.path, 123, 1, days)["embed"].fields[-1].value
                self.assertIn("**Best time to buy:** 2am UK", value)
                self.assertNotIn("24h low", value)
            with s.db(self.path) as c:
                c.execute("delete from history where t<=?", (now - s.DAY,))
            value = market.report(self.path, 123, 1, 7)["embed"].fields[-1].value
            self.assertIn("11pm UK (24h low)", value)
            with s.db(self.path) as c:
                c.execute("update history set p=100")
            self.assertIn(
                "No clear pattern",
                market.report(self.path, 123, 1, 7)["embed"].fields[-1].value,
            )
