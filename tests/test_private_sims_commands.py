"""Exercise the same discord.py tree and callbacks that the guild sync uses."""
import json
import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands


class PrivateSimCommands(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, HYPED_GUILD_ID="101", SIM_CHANNEL_ID="202", OWNER_ID="303")
        env.start()
        self.addCleanup(env.stop)
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        await self.bot.load_extension("cogs.private_sims")
        self.guild = discord.Object(id=101)

    def interaction(self, guild=101, channel=202, owner=303):
        return SimpleNamespace(guild_id=guild, channel_id=channel,
                               user=SimpleNamespace(id=owner), response=AsyncMock(),
                               edit_original_response=AsyncMock())

    async def invoke(self, name, interaction, *args):
        command = self.bot.tree.get_command(name, guild=self.guild)
        await command.callback(command.binding, interaction, *args)

    async def test_guild_menu_and_attachment_schema(self):
        self.assertEqual(self.bot.tree.get_commands(), [])
        self.assertEqual(self.bot.tree.get_commands(guild=discord.Object(id=102)), [])
        payload = {c.name: c.to_dict(self.bot.tree)
                   for c in self.bot.tree.get_commands(guild=self.guild)}
        self.assertEqual(set(payload), {"sim", "simcheck"})
        self.assertEqual([(o["name"], o["type"], o.get("required", False))
                          for o in payload["sim"]["options"]],
                         [("equipped", 11, True), ("bags", 11, False)])

    async def test_channel_owner_and_guild(self):
        for ix in (self.interaction(channel=404), self.interaction(owner=404), self.interaction(guild=404)):
            await self.invoke("simcheck", ix)
            await self.invoke("sim", ix, None)
            self.assertEqual(ix.response.send_message.await_count, 2)
            ix.response.defer.assert_not_called()
        ix = self.interaction()
        with patch("cogs.sim_local.memory", return_value=270):
            await self.invoke("simcheck", ix)
        self.assertIn("270 MiB", ix.response.send_message.await_args.args[0])
        self.assertTrue(ix.response.send_message.await_args.kwargs["ephemeral"])

    async def test_quick_and_top_gear_hand_off(self):
        from sims.smoke import bags, profile

        def upload(data):
            raw = json.dumps(data).encode()
            return SimpleNamespace(size=len(raw), read=AsyncMock(return_value=raw))

        for bag_data in (None, bags):
            ix = self.interaction()
            with patch("cogs.sim_local.run", new_callable=AsyncMock,
                       return_value={"error": "Reached simulator"}) as run:
                await self.invoke("sim", ix, upload(profile), upload(bag_data) if bag_data else None)
            ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            ix.edit_original_response.assert_awaited_once_with(content="Reached simulator")
            self.assertEqual(run.await_args.args[0].get("bulkSettings"), bag_data)

    async def test_persistent_owner_panel_and_modal(self):
        from cogs.private_sims import PasteSim, leaderboard, rules
        from cogs.sim_local import PROFILES
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        self.assertTrue(cog.panel.is_persistent())
        denied = self.interaction(owner=777)
        self.assertFalse(await cog.panel.interaction_check(denied))
        ix = self.interaction()
        self.assertTrue(await cog.panel.interaction_check(ix))
        await cog.panel.launch.callback(ix)
        modal = ix.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, PasteSim)
        self.assertTrue(modal.equipped.required)
        self.assertFalse(modal.bags.required)
        self.assertEqual(len(leaderboard([]).fields), 9)
        self.assertEqual(len(cog.panel.rankings.options), len(PROFILES))
        self.assertIn("Patchwerk", rules().title)
        for bag_data in (None, bags):
            request_ix = self.interaction()
            with patch("cogs.sim_local.run", new_callable=AsyncMock,
                       return_value={"dps": 987.65, "usage":"sample"}) as sim, \
                    patch("cogs.sim_board.store") as store, patch.object(cog, "refresh", new_callable=AsyncMock):
                await cog.submit(request_ix, json.dumps(profile), json.dumps(bag_data) if bag_data else None)
                self.assertEqual(sim.await_args.args[0].get("bulkSettings"), bag_data)
                self.assertEqual(store.call_args.kwargs["score"], ("Warrior", "Big Snore", "Protection", 987.65))
                self.assertTrue(request_ix.response.defer.await_args.kwargs["ephemeral"])
                self.assertIn("Big Snore", request_ix.edit_original_response.await_args.kwargs["embed"].title)

    async def test_highscores_are_scoped_and_persistent(self):
        import tempfile
        from cogs.sim_board import store
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, DB_PATH=path+"/bot.db"):
            store(202, message=9001)
            store(202, score=("Warrior","Big Snore","Protection",310))
            store(202, score=("Warrior","BIG SNORE","Fury",220))
            store(202, score=("Warrior","Other","Arms",500))
            mid, rows = store(202)
            self.assertEqual(mid, 9001)
            self.assertEqual([r[-1] for r in rows], [500,310])
            self.assertEqual(store(999), (None, []))

    async def test_benchmark_ignores_supplied_sim_settings(self):
        from sims.smoke import profile, bags
        from cogs.sim_local import request
        edited = dict(profile, rotation={}, buffs={}, consumables={}, duration=1, simOptions={"iterations":1})
        self.assertEqual(request(edited)["baseRequest"], request(profile, bags)["baseRequest"])
        self.assertEqual(request(profile)["baseRequest"]["encounter"]["duration"], 180)

    async def test_panel_is_created_once_and_updated_in_place(self):
        import tempfile
        from unittest.mock import MagicMock
        cog = self.bot.get_cog("PrivateSims")
        channel = MagicMock(spec=discord.TextChannel)
        channel.guild = self.guild
        first = SimpleNamespace(id=777, author=SimpleNamespace(id=999), edit=AsyncMock())
        channel.send = AsyncMock(return_value=first)
        channel.fetch_message = AsyncMock(return_value=first)
        channel.history.return_value.__aiter__.return_value = []
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, DB_PATH=path+"/bot.db"), \
                patch.object(self.bot, "get_channel", return_value=channel), \
                patch.object(self.bot._connection, "user", first.author):
            await cog.refresh()
            await cog.refresh()
        channel.send.assert_awaited_once()
        channel.fetch_message.assert_awaited_once_with(777)
        first.edit.assert_awaited_once()
