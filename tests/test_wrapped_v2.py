"""Offline checks of the private annual preview and restart-safe snapshot storage."""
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

    def test_awards_and_personal(self):
        e = v.awards_embed(self.snapshot, full=True)
        self.assertEqual(e.thumbnail.url, v.IMAGE)
        self.assertEqual(e.colour.value, v.GOLD)
        self.assertLess(e.description.index("# Guild Legends"), e.description.index("# Ogre's Special Awards"))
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
        self.assertIn("2,268", personal.description)
        self.assertIn("`#1`", personal.description)
        self.assertIn("44,488", v.personal(self.snapshot, "Fu Ming").description)
        self.assertIn("`#2` **Fu Ming**", leaders.description)

    def test_guild_icons_use_only_available_usable_emoji(self):
        def emoji(name, ident, available=True, usable=True):
            obj = MagicMock(name=name)
            obj.name = name
            obj.available = available
            obj.is_usable.return_value = usable
            obj.__str__.return_value = f"<:{name}:{ident}>"
            return obj
        guild = SimpleNamespace(emojis=[
            emoji("ogrecrown", 100), emoji("Warrior", 101),
            emoji("swords", 102, usable=False), emoji("Hunter", 103, available=False),
        ])
        e = v.awards_embed(self.snapshot, full=True, guild=guild)
        self.assertIn("<:Warrior:101> **The Conqueror**", e.description)
        self.assertIn("<:ogrecrown:100> **Big Snore**", e.description)
        self.assertNotIn("<:swords:", e.description)
        self.assertNotIn("<:Hunter:", e.description)
        self.assertEqual(e.description.count("<:ogrecrown:100>"), 1)
        self.assertNotIn("<:ogrecrown:", v.awards_embed(self.snapshot).description)
        self.assertIn("<:ogrecrown:100> `#1`",
                      v.personal(self.snapshot, "Big Snore", guild=guild).description)
        self.assertIn("<:ogrecrown:100> `#1`",
                      v.leaderboard(self.snapshot, "Total kills", guild=guild).description)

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
            message=SimpleNamespace(id=1), response=AsyncMock(),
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
                    patch.object(cog, "current", AsyncMock(return_value=self.snapshot)) as scan:
                await cmd.callback(cog, it)
                scan.assert_not_called()
                it.channel.send.assert_not_called()
                it.user.id = 34
                await cmd.callback(cog, it)
                it.channel.send.assert_awaited_once()
                self.assertEqual(self.store.preview(1, 2), self.snapshot)
                with patch.object(v, "registered_names", return_value=["Big Snore"]):
                    await cog.panel.mine.callback(it)
                    call = it.followup.send.await_args
                    self.assertTrue(call.kwargs["ephemeral"])
                    personal = call.kwargs["view"]
                    # No public share just from viewing.
                    self.assertEqual(it.channel.send.await_count, 1)
                    await personal.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)
                    await personal.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)
                with patch.object(v, "registered_names", return_value=[]):
                    other = v.PersonalView(it, self.snapshot, "Fu Ming")
                    await other.share.callback(it)
                    self.assertEqual(it.channel.send.await_count, 2)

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

