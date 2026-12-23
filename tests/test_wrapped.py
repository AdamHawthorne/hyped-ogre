"""Offline checks for lifetime counters and the guild-only Discord flow."""
import asyncio
import csv
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.ext import commands

from hyped_ogre.features.characters import wrapped as w


class WrappedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.member = {"id": 7, "slug": "fu-ming", "name": "Fu Ming"}
        self.snapshot = w.Snapshot({
            "Big Snore": {w.DEATHS: 12, "Summons accepted": 9},
            "Fu Ming": {w.DEATHS: 12, "Summons accepted": 0},
            "Other Main": {w.DEATHS: 4}, "Unavailable Alt": {},
        }, 1000)

    def test_categories_zero_and_mismatches(self):
        payload = {"character": {"id": 7}, "categories": [
            {"statistics": [{"name": "Total Deaths", "quantity": 0}]},
            {"sub_categories": [{"statistics": [
                {"name": {"en_GB": "Fish caught"}, "quantity": 11},
                {"name": "Critters killed", "quantity": True},
                {"name": "Times camped", "quantity": -1},
                {"name": "Quests completed"}, None]}]}]}
        self.assertEqual(w.parse_counters(payload, self.member),
                         {w.DEATHS: 0, "Fish caught": 11})
        for char in ({"id": 8}, {"slug": "other-name"}, {"name": "Big", "surname": "Snore"}):
            payload["character"] = char
            self.assertFalse(w.parse_counters(payload, self.member))

    def test_forever_json_double_counters(self):
        payload = {"character": {"id": 7, "slug": "fu-ming"}, "categories": [
            {"statistics": [{"id": 64222, "name": "Times camped", "quantity": 20.0}],
             "sub_categories": [{"statistics": [
                 {"id": 60, "name": "Total deaths", "quantity": 42.0},
                 {"name": "Critters killed", "quantity": 0.0},
                 {"name": "Summons accepted", "quantity": 2.75},
                 {"name": "Healthstones used", "quantity": -1.0},
                 {"name": "Duels won", "quantity": float("inf")},
                 {"name": "Fish caught", "quantity": float("nan")},
             ]}]}]}
        row = w.parse_counters(payload, self.member)
        self.assertEqual(row, {"Times camped": 20, w.DEATHS: 42, "Critters killed": 0})
        self.assertTrue(all(type(value) is int for value in row.values()))

    def test_ranks_coverage_and_no_unreported_zero(self):
        board = w.board(self.snapshot).description
        self.assertIn("3/4 reporting", board)
        self.assertEqual(board.count("`#1`"), 2)
        self.assertIn("`#3` Other Main", board)
        self.assertIn("Summons accepted", board)
        self.assertIn("#1/3", w.board(self.snapshot, character="fu-ming").description)
        self.assertIn("No reported", w.board(self.snapshot, "Fish caught").description)
        with self.assertRaises(w.Unavailable):
            w.board(self.snapshot, character="Stranger Name")
        attachment = w.export_csv(self.snapshot)
        rows = list(csv.DictReader(attachment.fp.read().decode("utf-8-sig").splitlines()))
        self.assertEqual(rows[1]["Summons accepted"], "0")
        self.assertEqual(rows[-1][w.DEATHS], "")

    async def test_guild_only_load_and_private_response(self):
        async with commands.Bot(command_prefix="!", intents=discord.Intents.none()) as bot:
            await w.setup(bot)
            self.assertIsNone(bot.tree.get_command("wrapped"))
            cmd = bot.tree.get_command("wrapped", guild=discord.Object(id=w.GUILD_ID))
            self.assertEqual(len(cmd.parameters[0].choices), 25)
            it = SimpleNamespace(guild_id=w.GUILD_ID, user=SimpleNamespace(id=12),
                                 response=AsyncMock(), edit_original_response=AsyncMock())
            with patch.object(w, "scan", return_value=self.snapshot) as fetch, \
                    patch.dict(os.environ, {"OWNER_ID": "34"}):
                await cmd.callback(cmd.binding, it, export=True)
                fetch.assert_not_called()
                it.response.send_message.assert_awaited_once()
                await cmd.callback(cmd.binding, it)
                it.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
                self.assertEqual(it.edit_original_response.await_args.kwargs["attachments"], [])
                it.user.id = 34
                await cmd.callback(cmd.binding, it, export=True)
                self.assertEqual(len(it.edit_original_response.await_args.kwargs["attachments"]), 1)
                fetch.assert_awaited_once()

    async def test_shared_scan_and_cooldown(self):
        cog = w.Wrapped()
        with patch.object(w, "scan", return_value=self.snapshot) as fetch:
            await asyncio.gather(cog.current(), cog.current())
            fetch.assert_awaited_once()
        cog.next_scan = 0
        with patch.object(w, "scan", side_effect=asyncio.TimeoutError) as fetch:
            for _ in range(2):
                with self.assertRaises(w.Unavailable):
                    await cog.current()
            fetch.assert_awaited_once()

    async def test_verified_roster_and_rate_limit(self):
        def response(payload, status=200):
            context = MagicMock()
            context.__aenter__.return_value = SimpleNamespace(
                status=status, json=AsyncMock(return_value=payload), raise_for_status=lambda: None)
            return context

        session = MagicMock()
        session.__aenter__.return_value = session
        session.post.return_value = response({"access_token": "example"})
        roster = [{"character": {"id": n, "name": "Test", "surname": str(n),
                                 "level": 60 if n > 1 else 5}} for n in range(1, 9)]
        session.get.side_effect = [
            response({"name": "Hyped"}), response({"members": roster}),
            response({"character": {"id": 2}, "categories": [{"statistics": [
                {"name": "Total deaths", "quantity": 42.0}]}]}),
            response({}, 404), response({}, 429), response({}, 503)]
        with patch.dict(os.environ, {"BLIZZARD_CLIENT_ID": "test", "BLIZZARD_CLIENT_SECRET": "test",
                                     "BLIZZARD_FOREVER_GUILD_SLUG": "hyped"}), \
                patch.object(w.aiohttp, "ClientSession", return_value=session):
            result = await w.scan()
        self.assertEqual(result.ranking(w.DEATHS), [("Test 2", 42)])
        self.assertIn("rate limit", result.warning)
        self.assertEqual(session.get.call_count, 6)
        first = session.get.call_args_list[2]
        self.assertEqual(first.args[0], w.armory.HOST + "/profile/wow/character/test-2/achievements/statistics")
        self.assertEqual(first.kwargs["params"]["namespace"], "profile-forever-eu")
        self.assertFalse(first.kwargs["allow_redirects"])
