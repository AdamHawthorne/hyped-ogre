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
