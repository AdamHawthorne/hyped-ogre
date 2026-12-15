"""Ensure Discord channel actions fail visibly rather than hanging."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import discord
from hyped_ogre.features.raids import channels
from hyped_ogre.features.raids.channels import bounded

class RaidChannelTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_names_failed_phase(self):
        with self.assertRaisesRegex(ValueError, "creating the dedicated channel"):
            await bounded(asyncio.sleep(10), "creating the dedicated channel", timeout=.01)

    async def test_success_returns_result(self):
        self.assertEqual(await bounded(asyncio.sleep(0, result=42), "test"), 42)

    async def test_unsupported_guild_channel_does_not_block_raid_category(self):
        rows = [{"id": "101", "type": 4}, {"id": "102", "type": 0},
                {"id": "103", "type": 999}, {"id": "104", "type": 5}]
        http = SimpleNamespace(get_all_guild_channels=AsyncMock(return_value=rows))
        guild = SimpleNamespace(id=42, _state=SimpleNamespace(http=http),
                                fetch_channels=AsyncMock(side_effect=discord.InvalidData("unknown type")))
        with patch.object(channels.discord, "CategoryChannel", side_effect=lambda **kw: SimpleNamespace(id=int(kw["data"]["id"]))) as category, \
             patch.object(channels.discord, "TextChannel", side_effect=lambda **kw: SimpleNamespace(id=int(kw["data"]["id"]))) as text:
            result = await channels.fetch_raid_channels(guild)
        self.assertEqual([item.id for item in result], [101, 102, 103, 104])
        self.assertEqual(category.call_count, 1)
        self.assertEqual(text.call_count, 2)
        http.get_all_guild_channels.assert_awaited_once_with(42)

    async def test_normal_inventory_does_not_use_fallback(self):
        items = [object()]
        guild = SimpleNamespace(fetch_channels=AsyncMock(return_value=items))
        self.assertIs(await channels.fetch_raid_channels(guild), items)
