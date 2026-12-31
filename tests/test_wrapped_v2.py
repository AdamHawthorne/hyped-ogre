"""Offline checks of the private annual preview and restart-safe snapshot storage."""
import asyncio
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from hyped_ogre.features.characters import wrapped as w, wrapped_v2 as v


class WrappedV2Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = v.Store(Path(self.tmp.name) / "wrapped.db")
        self.snapshot = w.Snapshot({
            "Big Snore": {"Total kills": 56079, "Critters killed": 2268, "Total deaths": 315},
            "Fu Ming": {"Total kills": 44488, "Critters killed": 2021, "Total deaths": 273},
            "Third Main": {"Total kills": 30, "Critters killed": 2},
            "Fourth Main": {"Total kills": 20, "Critters killed": 1},
            "Fifth Main": {"Total kills": 10, "Critters killed": 0},
            "Missing Alt": {}
        }, int(time.time()), members={"Big Snore": {"id": 42, "level": 60}})

    def test_unknown_metrics_preserve_zero_and_fractions(self):
        payload = {"categories": [{"statistics": [
            {"name": "New stat", "id": 99, "quantity": 2.5},
            {"name": "New stat", "id": 100, "quantity": 0},
            {"name": "Total kills", "quantity": 12.0},
            {"name": "Total deaths", "quantity": 2.5},
            {"name": "Bad", "quantity": float("nan")},
            {"name": "Missing"},
        ]}]}
        self.assertEqual(w.parse_counters(payload, {"id": 42}, discover=True),
            {"New stat [99]": 2.5, "New stat [100]": 0, "Total kills": 12})
        self.assertEqual(w.parse_counters(payload, {"id": 42}), {"Total kills": 12})

    def test_food_award_uses_discovered_counter_and_keeps_healthstone_stat(self):
        payload = {"statistics": [{"name": "Food eaten", "id": 55, "quantity": 278.0},
                                  {"name": "Healthstones used", "quantity": 72}]}
        row = w.parse_counters(payload, {}, discover=True)
        snap = w.Snapshot({"Big Snore": row}, 1)
        board = v.guild_awards(snap)
        self.assertIn("Bottomless Pit", board.description)
        self.assertIn("278** food items eaten", board.description)
        self.assertNotIn("Healthstone Enthusiast", board.description)
        self.assertIn("Bottomless Pit", v.personal(snap, "Big Snore").description)
        self.assertEqual(row["Healthstones used"], 72)
        self.assertEqual(len(v.GUILD_METRICS), 12)
        self.assertEqual(len(v.events.AWARDS), 15)
        payload["statistics"].append({"name": "Food eaten", "id": 56, "quantity": 100})
        self.assertNotIn("Food eaten", w.parse_counters(payload, {}, discover=True))

    def test_awards_and_personal(self):
        e = v.awards_pages(self.snapshot)[0]
        self.assertEqual(e.thumbnail.url, v.IMAGE)
        self.assertEqual(e.colour.value, v.GOLD)
        self.assertEqual(e.title, "Hyped Awards")
        self.assertNotIn("Guild Legends", e.description)
        self.assertNotIn("Special Awards", e.description)
        self.assertIn("56,079", e.description)
        personal = v.personal(self.snapshot, "Big Snore")
        leaders = v.leaderboard(self.snapshot, "Total kills")
        full = v.breakdown(self.snapshot, "Big Snore", 0)
        for rendered in (e, personal, leaders, full):
            self.assertIsNone(rendered.footer.text)
            self.assertNotIn("reporting", rendered.description)
            self.assertNotIn("<t:", rendered.description)
            self.assertNotIn("#1/5", rendered.description)
        self.assertIn("Lifetime character records", full.description)
        self.assertTrue(personal.description.startswith("# Big Snore\n\n## "))
        self.assertIn("2,268", personal.description)
        self.assertIn("`#1`", personal.description)
        self.assertIn("44,488", v.personal(self.snapshot, "Fu Ming").description)
        self.assertIn("`#2` **Fu Ming**", leaders.description)

    PORTRAIT = "https://render.worldofwarcraft.com/forever-eu/character/42/42-avatar.jpg"

    def media(self, url=None):
        return {"character": {"id": 42, "name": "Big", "surname": "Snore", "slug": "big-snore"},
                "assets": [{"key": "avatar", "value": url or self.PORTRAIT}]}

    def test_portrait_validates_character_and_official_asset(self):
        self.assertEqual(v.portrait_url(self.media(), "Big Snore", 42), self.PORTRAIT)
        self.assertIsNone(v.portrait_url(self.media(), "Big Snore", 43))
        self.assertIsNone(v.portrait_url(self.media(), "Fu Ming", 42))
        for url in ("https://evil.example/42-avatar.jpg",
                    self.PORTRAIT.replace("42-avatar", "43-avatar"),
                    self.PORTRAIT.replace("https:", "http:"),
                    self.PORTRAIT.replace("render.worldofwarcraft.com", "render.worldofwarcraft.com@evil.example")):
            self.assertIsNone(v.portrait_url(self.media(url), "Big Snore", 42))
        self.assertEqual(v.personal(self.snapshot, "Big Snore", portrait=self.PORTRAIT).thumbnail.url, self.PORTRAIT)
        self.assertIsNone(v.personal(self.snapshot, "Big Snore").thumbnail.url)

    async def test_media_lookup_success_and_optional_failure(self):
        from hyped_ogre.features.characters import guild_craft_sync as census
        session = MagicMock()
        response = MagicMock(status=200)
        response.json = AsyncMock(return_value=self.media())
        session.get.return_value.__aenter__.return_value = response
        with patch.object(v.armory, "credentials_configured", return_value=True), \
                patch.object(v.aiohttp, "ClientSession") as factory, \
                patch.object(census, "access_token", AsyncMock(return_value="token")):
            factory.return_value.__aenter__.return_value = session
            self.assertEqual(await v.fetch_portrait(self.snapshot, "Big Snore"), self.PORTRAIT)
            session.get.assert_called_once_with(
                f"{v.armory.HOST}/profile/wow/character/big-snore/character-media",
                headers={"Authorization": "Bearer token"},
                params={"namespace": v.armory.NAMESPACE, "locale": "en_GB"}, allow_redirects=False)
            response.status = 429
            self.assertIsNone(await v.fetch_portrait(self.snapshot, "Big Snore"))
            response.status = 404
            self.assertIsNone(await v.fetch_portrait(self.snapshot, "Big Snore"))
            response.status = 200
            response.json.side_effect = asyncio.TimeoutError
            self.assertIsNone(await v.fetch_portrait(self.snapshot, "Big Snore"))
            session.get.reset_mock()
            self.assertIsNone(await v.fetch_portrait(self.snapshot, "Fu Ming"))
            session.get.assert_not_called()

    def test_camping_is_logging_out_not_death(self):
        self.snapshot.rows["Big Snore"]["Times camped"] = 264
        card = v.personal(self.snapshot, "Big Snore")
        self.assertIn("264** times camped", card.description)
        self.assertIn("Ogre impressed. You even grind logging out.", card.description)
        self.assertNotIn("graveyard", v.winner_line("Times camped"))
        self.assertIn("Professional Camper", v.awards_pages(self.snapshot)[0].description)

    async def test_character_picker_portrait_reused_on_share(self):
        it = self.interaction()
        picker = v.Picker(it, self.snapshot, ["Big Snore", "Fu Ming"], "character")
        picker.children[0]._values = ["0"]
        with patch.object(v, "registered_names", return_value=["Big Snore"]), \
                patch.object(v, "private_channel", return_value=True), \
                patch.object(v, "fetch_portrait", AsyncMock(return_value=self.PORTRAIT)) as fetch:
            await picker.choose(it)
            card = it.edit_original_response.await_args.kwargs
            self.assertEqual(card["embed"].thumbnail.url, self.PORTRAIT)
            it.channel.send.assert_not_called()
            view = card["view"].with_page(it, 0)
            await view.share.callback(it)
            self.assertEqual(it.channel.send.await_args.kwargs["embed"].thumbnail.url, self.PORTRAIT)
            fetch.assert_awaited_once_with(self.snapshot, "Big Snore")
        with patch.object(v, "registered_names", return_value=[]), \
                patch.object(v, "fetch_portrait", AsyncMock()) as fetch:
            await picker.choose(it)
            fetch.assert_not_called()

    def test_economy_discovery_and_currency_safety(self):
        metric = "Gold earned from auctions [919]"
        rows = {"Big Snore": {metric: 12123456, "Auctions posted [100]": 31},
                "Fu Ming": {metric: 12123456}}
        snap = w.Snapshot(rows, int(time.time()))
        body = "\n".join(e.description for e in v.awards_pages(snap))
        self.assertIn("Wolf of Orgrimmar", body)
        self.assertIn("31** auctions posted", body)
        self.assertIn("gold earned from auctions", v.personal(snap, "Fu Ming").description)
        self.assertNotIn("12,123,456", body)
        self.assertNotIn("The Goblin", body)
        rows["Fu Ming"]["Gold earned from auctions [999]"] = 1
        self.assertNotIn("Wolf of Orgrimmar", v.awards_pages(snap)[0].description)

    def test_all_economy_awards_fit(self):
        row = {m: 1000 for _, m, _ in v.AWARDS}
        row.update(dict.fromkeys(v.ECONOMY, 1000))
        snap = w.Snapshot({"Big Snore": row}, int(time.time()))
        card = v.personal(snap, "Big Snore")
        self.assertLessEqual(len(card.description), 4096)
        for label in v.ECONOMY:
            self.assertIn(v.winner_line(label), card.description)

    def test_removed_awards_keep_underlying_statistics(self):
        self.snapshot.rows["Big Snore"].update({
            "Epic items looted": 999, "Health potions consumed": 1234, "Deaths from drowning": 56,
            "Flight paths taken": 42, "Number of times hearthed": 25})
        awards = "\n".join(page.description for page in v.awards_pages(self.snapshot))
        card = v.personal(self.snapshot, "Big Snore").description
        for text in ("Loot Goblin", "epics looted", "Always Prepared", "Swimming Lessons", "health potions used", "drownings"):
            self.assertNotIn(text, awards)
            self.assertNotIn(text, card)
        self.assertIn("The Wayfarer", awards)
        self.assertIn("Home Sweet Home", awards)
        full = v.breakdown(self.snapshot, "Big Snore", 0).description
        self.assertIn("Health potions consumed", full)
        self.assertIn("Deaths from drowning", full)
        self.assertIn("1,234", full)
        self.assertIn("56", full)

    def test_preview_raid_records_separate_from_lifetime_and_restart_safe(self):
        from hyped_ogre.features.characters import wrapped_raids as raids
        self.store.save(self.snapshot, daily=True)
        rows = {"Big Snore": {raids.KILLS: 5, raids.PULLS: 10, raids.HOURS: 1.5, raids.SWEEPS: 8, raids.CONSUMES: 700}}
        self.store.bind(1, 2, self.snapshot.stamp, raid_rows=rows)
        self.store.bind(3, 2, self.snapshot.stamp)
        rebooted = v.Store(self.store.path)
        enriched = rebooted.preview(1, 2)
        self.assertEqual(enriched.raid_rows, rows)
        self.assertEqual(rebooted.preview(3, 2), self.snapshot)
        self.assertNotIn(raids.KILLS, enriched.rows["Big Snore"])
        self.assertEqual(enriched.ranking(raids.KILLS), [("Big Snore", 5)])
        awards = "\n".join(page.description for page in v.awards_pages(enriched))
        self.assertIn("Swept Away", awards)
        card = v.personal(enriched, "Big Snore").description
        self.assertIn("8** Onyxia tail swipes taken", card)
        for title in ("Iron Gamer", "Progression Gamer", "Raid Veteran", "Auction House MVP"):
            self.assertNotIn(title, awards + card)
        self.assertIn(raids.HOURS, v.metrics(enriched))
        self.assertIn("Warcraft Logs: public Hyped raid reports in 2026", v.breakdown(enriched, "Big Snore", 0).description)
        self.assertNotIn(raids.KILLS, w.export_csv(self.snapshot).fp.getvalue().decode())

    def test_endgame_kills_exclude_entries_other_bosses_and_duplicate_ids(self):
        stats = [{"name": name, "id": i, "quantity": value} for i, (name, value) in enumerate([
            ("Total 5-player dungeons entered", 900), ("Baron Rivendare kills (Stratholme)", 5),
            ("Baron Rivendare kills (Stratholme)", 5), ("Nanaya Kills (Shaper's Terrace)", 3),
            ("General Drakkisath kills (Blackrock Spire)", 2), ("Bolt Kills (Shaper's Terrace)", 34),
            ("The Wild King kills (Hyjal Summit)", 12), ("Deaths to King Gordok", 7),
            ("Edwin Vancleef Kills (Deadmines)", 77)])]
        row = w.parse_counters({"statistics": stats}, {}, discover=True)
        self.assertEqual(row[v.DUNGEON_KILLS], 10)
        snap = w.Snapshot({"Big Snore": row, "Fu Ming": {"Total 5-player dungeons entered": 999}}, 1)
        self.assertEqual(snap.ranking(v.DUNGEON_KILLS), [("Big Snore", 10)])
        board = v.guild_awards(snap)
        self.assertIn("10** endgame dungeon final-boss kills", board.description)
        self.assertIsNone(board.footer.text)

    def test_guild_icons_use_only_available_usable_emoji(self):
        def emoji(name, ident, available=True, usable=True):
            obj = MagicMock(name=name)
            obj.name = name
            obj.available = available
            obj.is_usable.return_value = usable
            obj.__str__.return_value = f"<:{name}:{ident}>"
            return obj
        guild = SimpleNamespace(emojis=[
            emoji("ogrecrown", 100), emoji("Warrior", 101), emoji("Booba", 104),
            emoji("swords", 102, usable=False), emoji("Hunter", 103, available=False),
        ])
        self.assertEqual(v.category_icon(v.guild_icons(guild), v.raids.SWEEPS), "<:Booba:104> ")
        self.snapshot.raid_rows = {"Big Snore": {v.events.HEAL: 5200}}
        page = v.wcl_board(self.snapshot, guild=guild)
        self.assertEqual(page.thumbnail.url, v.IMAGE)
        self.assertIn("<:ogrecrown:100> **Big Snore**", page.description)
        self.assertNotIn("<:Warrior:101>", page.description)
        guild.emojis.extend([emoji("PepeMeltdown", 105), emoji("pepePinch", 106),
                             emoji("pepeHappy", 107, usable=False)])
        themed = v.wcl_board(self.snapshot, guild=guild)
        self.assertEqual(themed.description.lower().count("### <:pepe"), 15)
        self.assertIn("<:PepeMeltdown:105> Panic Button", themed.description)
        self.assertIn("<:pepePinch:106> Unpaid Intern", themed.description)
        self.assertNotIn("pepeHappy", themed.description)
        self.assertNotIn("<:Warrior:101>", themed.description)
        self.assertIn("<:ogrecrown:100>", themed.description)
        self.assertNotIn("First Blood", page.description)
        self.assertNotIn("The Sacrifice", page.description)
        self.assertEqual(page.description.count("### "), 15)
        e = v.awards_pages(self.snapshot, guild=guild)[0]
        self.assertIn("### <:Warrior:101> The Conqueror", e.description)
        self.assertIn("`#1` <:ogrecrown:100> **Big Snore** · **56,079** kills", e.description)
        self.assertNotIn("<:swords:", e.description)
        self.assertNotIn("<:Hunter:", e.description)
        self.assertEqual(e.description.count("<:ogrecrown:100>"), 3)
        self.assertNotIn("<:ogrecrown:", v.awards_pages(self.snapshot)[0].description)
        self.assertIn("<:ogrecrown:100> `#1`",
                      v.personal(self.snapshot, "Big Snore", guild=guild).description)
        self.assertIn("<:ogrecrown:100> `#1`",
                      v.leaderboard(self.snapshot, "Total kills", guild=guild).description)

    def test_awards_top_three_and_ties(self):
        self.snapshot.rows["Third Main"]["Total kills"] = 44488
        self.snapshot.rows["Fourth Main"]["Total kills"] = 44488
        block = v.award_line(self.snapshot, v.POSITIVE[0], {})
        self.assertTrue(block.startswith("### The Conqueror\n`#1` **Big Snore** · **56,079** kills\n"))
        self.assertIn("`#2` **Fourth Main**", block)
        self.assertIn("`#2` **Fu Ming**", block)
        self.assertNotIn("Third Main", block)
        self.assertIn("+1 tied at the cutoff", block)
        self.assertNotIn("#3", block)

    def test_requested_icons_and_pvp_award(self):
        for row in self.snapshot.rows.values():
            row.update({"Beverages consumed": 3, "Deaths from falling": 2,
                        "Quests abandoned": 1, "Total deaths from other players": 7})
        emojis = []
        for i, name in enumerate(("alchemy", "Priest", "pepebadman", "fisted"), 100):
            obj = MagicMock()
            obj.name = name
            obj.available = True
            obj.is_usable.return_value = True
            obj.__str__.return_value = f"<:{name}:{i}>"
            emojis.append(obj)
        guild = SimpleNamespace(emojis=emojis)
        body = "\n".join(e.description for e in v.awards_pages(self.snapshot, guild=guild))
        for i, (name, award) in enumerate(zip(("alchemy", "Priest", "pepebadman", "fisted"),
            ("Permanently Thirsty", "Spirit Healer's Favourite", "Gravity Tester", "Commitment Issues")), 100):
            self.assertIn(f"### <:{name}:{i}> {award}", body)
        self.assertIn("Walking Honour Point", body)
        self.assertIn("PvP deaths", body)
        self.assertNotIn("opposite-faction deaths", body)
        self.snapshot.rows["Big Snore"]["Deaths to opposing faction players [42]"] = 4
        body = "\n".join(e.description for e in v.awards_pages(self.snapshot, guild=guild))
        self.assertIn("**4** opposite-faction deaths", body)
        self.assertNotIn("7 PvP deaths", body)

    def test_every_first_place_has_a_distinct_line_and_awards_fit(self):
        metrics = [m for _, m, _ in v.AWARDS]
        names = ["A" * 30 + " " + "B" * 29, "Second Main", "Third Main", "Fourth Main", "Fifth Main"]
        rows = {name: {m: 1000000-i for m in metrics} for i, name in enumerate(names)}
        snap = w.Snapshot(rows, int(time.time()))
        card = v.personal(snap, names[0])
        for metric in metrics:
            self.assertIn(v.winner_line(metric), card.description)
        self.assertLessEqual(len(card.description), 4096)
        full = v.awards_pages(snap)
        self.assertLessEqual(max(len(page.description) for page in full), 4096)
        self.assertEqual(sum(page.description.count("`#1`") for page in full), len(metrics))
        self.assertTrue(all(len(page) <= 6000 for page in full))

    async def test_complete_list_paginates_and_restart_safe_navigation(self):
        metrics = [m for _, m, _ in v.AWARDS]
        names = [chr(65+i) * 30 + " " + chr(70+i) * 29 for i in range(5)]
        snap = w.Snapshot({name: {m: 1000000-i for m in metrics}
                           for i, name in enumerate(names)}, int(time.time()))
        pages = v.awards_pages(snap)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(page.title == "Hyped Awards" for page in pages))
        self.assertEqual(sum(page.description.count("### ") for page in pages), len(metrics))
        self.store.save(snap)
        self.store.bind(1, 2, snap.stamp)
        cog = SimpleNamespace(store=v.Store(self.store.path))
        # Use global persistent view, as after a restart.
        panel = v.Panel(cog)
        self.assertTrue(panel.is_persistent())
        self.assertEqual([b.label for b in panel.children], ["My Wrapped", "Previous", "Next"])
        it = self.interaction()
        it.message.embeds = [pages[0]]
        with patch.object(v, "private_channel", return_value=True):
            await panel.next.callback(it)
            edited = it.edit_original_response.await_args.kwargs
            self.assertEqual(edited["embed"].description, pages[1].description)
            self.assertFalse(edited["view"].previous.disabled)
            it.message.embeds = [pages[1]]
            await panel.previous.callback(it)
            self.assertEqual(it.edit_original_response.await_args.kwargs["embed"].description,
                             pages[0].description)
            self.assertTrue(it.edit_original_response.await_args.kwargs["view"].previous.disabled)
        it.edit_original_response.reset_mock()
        with patch.object(v, "private_channel", return_value=False):
            await panel.next.callback(it)
            it.edit_original_response.assert_not_called()

    def test_assigned_log_award_reactions_with_and_without_other_pepes(self):
        def emoji(name, ident, usable=True):
            obj = MagicMock()
            obj.name, obj.available = name, True
            obj.is_usable.return_value = usable
            obj.__str__.return_value = f"<:{name}:{ident}>"
            return obj

        guild = SimpleNamespace(emojis=[
            emoji("sumSmash", 101), emoji("LetsFuckingSco", 102), emoji("Mhm", 103),
        ])
        for with_pepes in (False, True):
            if with_pepes:
                guild.emojis.extend([emoji("pepelaughL", 104), emoji("pepeSad", 105),
                                     emoji("pepebadman", 106), emoji("pepeFire", 107),
                                     emoji("pepeClean", 108)])
            page = v.wcl_board(self.snapshot, guild=guild)
            self.assertEqual(page.title, "Hyped Log Awards")
            self.assertIn("### <:sumSmash:101> The Punching Bag", page.description)
            self.assertIn("### <:LetsFuckingSco:102> The Pyromaniac", page.description)
            self.assertIn("### <:Mhm:103> Clean Freak", page.description)
            if with_pepes:
                self.assertIn("### <:pepelaughL:104> Floor Inspector", page.description)
        guild.emojis = [emoji("Mhm", 103, usable=False), emoji("pepeClean", 108)]
        fallback = v.wcl_board(self.snapshot, guild=guild)
        self.assertIn("### <:pepeClean:108> Clean Freak", fallback.description)
        self.assertNotIn("Mhm", fallback.description)

    def test_new_award_icons(self):
        icons = {"flame": "<:flame:10>", "check": "<:check:11>",
                 "pepemeltdown": "<:pepeMeltdown:12>"}
        self.assertEqual(v.category_icon(icons, "Deaths from fire and lava"), "<:flame:10> ")
        self.assertEqual(v.category_icon(icons, "Times camped"), "<:check:11> ")
        self.assertEqual(v.category_icon({}, "Deaths from fire and lava"), "🔥 ")

    def test_chat_leaders_survive_restart_without_roster_match(self):
        self.store.save(self.snapshot)
        self.store.bind(1, 2, self.snapshot.stamp, chat_leaders=[("Discord Only", 1360)])
        snap = v.Store(self.store.path).preview(1, 2)
        self.assertIn("Discord Only", v.guild_awards(snap).description)
        self.assertNotIn("Discord Only", snap.rows)
        self.assertEqual(snap.raid_rows, {})

    def test_snapshot_restart_daily_and_expiry(self):
        self.assertTrue(self.store.daily_due(self.snapshot.stamp))
        self.store.save(self.snapshot, daily=True)
        self.store.bind(1, 2, self.snapshot.stamp)
        restarted = v.Store(self.store.path)
        self.assertEqual(restarted.preview(1, 2), self.snapshot)
        self.assertIsNone(restarted.preview(1, 3))
        self.assertFalse(restarted.daily_due(self.snapshot.stamp))
        self.assertTrue(restarted.daily_due(self.snapshot.stamp + v.DAY))
        self.assertTrue(restarted.daily_due(self.snapshot.stamp + (v.RETENTION_DAYS+1)*v.DAY))
        self.assertIsNone(restarted.preview(1, 2))

    def test_partial_snapshot_never_claims_daily_success(self):
        self.snapshot.warning = "Partial scan"
        self.store.save(self.snapshot, daily=True)
        self.assertTrue(self.store.daily_due(self.snapshot.stamp))

    def test_registered_lookup_uses_account_and_exact_slug(self):
        path = Path(self.tmp.name) / "raid.db"
        with sqlite3.connect(path) as con:
            con.execute("CREATE TABLE characters(discord_id,name,class_name,spec,role,is_main)")
            con.executemany("INSERT INTO characters VALUES(?,?,?,?,?,?)", [
                (10, "Big Snore", "Warrior", "", "", 1),
                (10, "Missing Alt", "", "", "", 0),
                (11, "Fu Ming", "", "", "", 1),
            ])
        self.assertEqual(v.registered_names(10, self.snapshot, path), ["Big Snore"])
        self.assertEqual(v.registered_names(11, self.snapshot, path), ["Fu Ming"])
        self.assertEqual(v.registered_names(12, self.snapshot, path), [])

    def interaction(self, owner=12):
        return SimpleNamespace(
            guild_id=w.GUILD_ID, guild=None, user=SimpleNamespace(id=owner), channel_id=2,
            channel=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=1))),
            message=SimpleNamespace(id=1, embeds=[]), response=AsyncMock(),
            followup=AsyncMock(), edit_original_response=AsyncMock())

    async def test_owner_command_persistent_buttons_and_private_sharing(self):
        async with commands.Bot(command_prefix="!", intents=discord.Intents.none()) as bot:
            await w.setup(bot)
            cmd = bot.tree.get_command("wrappedtest", guild=discord.Object(id=w.GUILD_ID))
            cog = cmd.binding
            cog.store = self.store
            self.assertTrue(cog.panel.is_persistent())
            self.assertEqual(len(cog.panel.children), 3)
            it = self.interaction()
            with patch.dict(os.environ, {"OWNER_ID": "34"}), \
                    patch.object(v, "private_channel", return_value=True), \
                    patch.object(cog, "current", AsyncMock(return_value=self.snapshot)) as scan, \
                    patch.object(w.wrapped_raids, "collect", AsyncMock(return_value=({}, "No reports."))) as collect:
                await cmd.callback(cog, it)
                scan.assert_not_called()
                collect.assert_not_called()
                it.channel.send.assert_not_called()
                it.user.id = 34
                await cmd.callback(cog, it)
                collect.assert_awaited_once_with(self.snapshot.rows)
                it.channel.send.assert_awaited_once()
                self.assertNotIn("embeds", it.channel.send.await_args.kwargs)
                self.assertIn("No qualifying gold", it.edit_original_response.await_args.kwargs["content"])
                sent = it.channel.send.await_args.kwargs
                self.assertEqual(sent["embed"].title, "Hyped Log Awards")
                self.assertTrue(sent["view"].previous.disabled)
                self.assertFalse(sent["view"].next.disabled)
                self.assertEqual([b.label for b in sent["view"].children], ["My Wrapped", "Previous", "Next"])
                self.assertEqual(self.store.preview(1, 2), self.snapshot)
                with patch.object(v, "registered_names", return_value=["Big Snore"]), \
                        patch.object(v, "fetch_portrait", AsyncMock(return_value=self.PORTRAIT)) as fetch:
                    await cog.panel.mine.callback(it)
                    call = it.followup.send.await_args
                    self.assertTrue(call.kwargs["ephemeral"])
                    self.assertEqual(call.kwargs["embed"].thumbnail.url, self.PORTRAIT)
                    personal = call.kwargs["view"]
                    # No public share just from viewing.
                    self.assertEqual(it.channel.send.await_count, 1)
                    await personal.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)
                    self.assertEqual(it.channel.send.await_args.kwargs["embed"].thumbnail.url, self.PORTRAIT)
                    fetch.assert_awaited_once_with(self.snapshot, "Big Snore")
                    await personal.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)
                with patch.object(v, "registered_names", return_value=[]):
                    other = v.PersonalView(it, self.snapshot, "Fu Ming")
                    await other.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)

    def test_single_board_retains_key_awards_with_long_names_and_ties(self):
        row = dict.fromkeys(v.ECONOMY, 10000)
        row.update({m: 100 for _, m, _ in v.AWARDS})
        snap = w.Snapshot({letter * 60: row for letter in "ABCDE"}, 1)
        board = v.guild_awards(snap)
        self.assertLessEqual(len(board.description), 4096)
        self.assertLessEqual(len(board), 6000)
        self.assertEqual(board.description.count("### "), 12)
        for title in ("Swept Away", "Commitment Issues", "Keyboard Warrior", "Chemical Dependency", "Professional Camper", "Dungeon Master", "Gravity Tester"):
            self.assertIn(title, board.description)
        for title in ("Special Awards", "The Ninja", "The Conqueror", "Potion Master", "The Critter Butcher", "The Adventurer"):
            self.assertNotIn(title, board.description)

    async def test_back_from_later_statistics_page_preserves_card_and_share(self):
        it = self.interaction()
        self.snapshot.rows["Big Snore"].update({str(i): i for i in range(18)})
        card = v.PersonalView(it, self.snapshot, "Big Snore", portrait=self.PORTRAIT)
        card.shared = True
        await card.all_stats.callback(it)
        full = it.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(full.all_stats.label, "Back")
        await next(b for b in full.children if b.label == "Next").callback(it)
        later = it.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(later.page, 1)
        self.assertEqual(later.all_stats.label, "Back")
        await later.all_stats.callback(it)
        result = it.response.edit_message.await_args.kwargs
        self.assertEqual(result["embed"].thumbnail.url, self.PORTRAIT)
        self.assertEqual(result["view"].all_stats.label, "Full statistics")
        self.assertTrue(result["view"].share.disabled)
        self.assertIsNone(result["view"].page)

    def test_one_bullet_per_personal_reading(self):
        data = {v.raids.PULLS:142, v.raids.HOURS:7.3, v.raids.POTIONS:64, v.raids.SWEEPS:0,
                v.raids.KILLS:65, "Baron Rivendare kills (Stratholme)":29, "Bandages used":370,
                "Flasks consumed":9, "Quests completed":963, "Fish caught":1372,
                "Flight paths taken":438, "Summons accepted":38}
        card = discord.Embed()
        v.personal_details(card, data, set())
        self.assertEqual([len(f.value.splitlines()) for f in card.fields], [5,1,2,2,2])
        self.assertTrue(all(line.startswith("• **") for f in card.fields for line in f.value.splitlines()))
        self.assertIn("46%", card.fields[0].value)

    def test_personal_stats_show_zero_without_inventing_missing_data(self):
        row = {"Flasks consumed [42]": 6, "Bandages used [987]": 0,
               "Baron Rivendare kills (Stratholme) [112]": 15}
        snap = w.Snapshot({"Big Snore": row}, 1, raid_rows={"Big Snore": {
            v.raids.PULLS: 20, v.raids.KILLS: 5, v.raids.HOURS: 2.5, v.raids.SWEEPS: 0}})
        card = v.personal(snap, "Big Snore")
        text = " ".join(f.name + " " + f.value for f in card.fields)
        for expected in ("25%", "2.5** hours", "0** Onyxia", "15** × Baron", "6** flasks", "0** bandages"):
            self.assertIn(expected, text)
        self.assertNotIn("elixirs", text)
        self.assertLessEqual(len(card), 6000)

    async def test_failed_binding_removes_board(self):
        it = self.interaction()
        first = SimpleNamespace(id=7, delete=AsyncMock())
        it.channel.send.return_value = first
        self.store.bind = MagicMock(side_effect=OSError())
        cog = SimpleNamespace(current=AsyncMock(return_value=self.snapshot), store=self.store)
        with patch.dict(os.environ, {"OWNER_ID": "12"}), patch.object(v, "private_channel", return_value=True), \
                patch.object(w.wrapped_raids, "collect", AsyncMock(return_value=({}, "No reports."))):
            await w.Wrapped.wrappedtest.callback(cog, it)
        first.delete.assert_awaited_once()

    async def test_public_channel_rejected(self):
        cog = w.Wrapped()
        it = self.interaction(34)
        with patch.dict(os.environ, {"OWNER_ID": "34"}), \
                patch.object(v, "private_channel", return_value=False), \
                patch.object(cog, "current", AsyncMock()) as scan:
            await cog.wrappedtest.callback(cog, it)
            scan.assert_not_called()
            it.channel.send.assert_not_called()
            panel = v.Panel(cog)
            await panel.mine.callback(it)
            it.followup.send.assert_not_called()

    async def test_pagination_and_embed_limits(self):
        it = self.interaction()
        for i in range(80):
            self.snapshot.rows["Big Snore"][f"Extra statistic {i} [123]"] = i
        choices = v.metrics(self.snapshot)
        picker = v.Picker(it, self.snapshot, choices, "metric")
        self.assertEqual(len(picker.children[0].options), 25)
        self.assertLessEqual(len(v.breakdown(self.snapshot, "Big Snore", 0)), 6000)
        personal = v.PersonalView(it, self.snapshot, "Big Snore", 0)
        self.assertEqual(len(personal.children), 4)






