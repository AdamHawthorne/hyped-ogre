import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from hyped_ogre.features.rolls.coins import ensure_coin_schema, coin_standings, coin_total
from hyped_ogre.features.rolls.ogre_events import claim_drop
from hyped_ogre.features.rolls.returned_coin import return_coin, cancel_unclaimed, bind_drop


def missing(code=10007):
    return discord.NotFound(Mock(status=404, reason="missing"), {"code": code, "message": "missing"})


class ReturnTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys=ON")
        ensure_coin_schema(self.db)
        self.guild = SimpleNamespace(id=77, get_member=Mock(return_value=None),
                                     fetch_member=AsyncMock(side_effect=missing()))
        self.message = AsyncMock(id=123, reactions=[])
        self.channel = SimpleNamespace(guild=self.guild, send=AsyncMock(return_value=self.message),
                                       fetch_message=AsyncMock(return_value=self.message))
        self.award(42)

    def award(self, uid, amount=1):
        self.db.execute(
            "INSERT INTO roll_coin_awards(guild_id,roll_date,user_id,username,winning_roll,"
            "source,awarded_at,coins_awarded) VALUES (77,?,?, 'winner',99,'rolls',1,?)",
            (str(uid), uid, amount),
        )

    async def run_return(self):
        return await return_coin(self.db, self.guild, self.channel, "coin")

    async def test_only_one_debit_resume_and_single_claim_without_ogre_funding(self):
        self.award(99, 2)
        self.assertTrue(await self.run_return())
        self.guild.fetch_member.assert_awaited_once_with(42)
        self.message.add_reaction.assert_awaited_once_with("coin")
        self.assertEqual(coin_total(self.db, 77, 0), 0)
        self.assertEqual(coin_total(self.db, 77, 42), 0)
        self.assertEqual(coin_standings(self.db, 77), [{"user_id": 99, "coins": 2, "rank": 1}])
        self.message.reactions = [SimpleNamespace(me=True, emoji="coin")]
        self.assertFalse(await self.run_return())
        self.assertTrue(claim_drop(self.db, 77, 123, 5, "winner"))
        self.assertFalse(claim_drop(self.db, 77, 123, 6, "late"))
        self.assertFalse(cancel_unclaimed(self.db, 77, 123))
        self.assertFalse(await self.run_return())
        self.channel.send.assert_awaited_once()
        self.assertEqual(coin_total(self.db, 77, 5), 1)
        self.assertEqual(coin_standings(self.db, 77)[1]["user_id"], 5)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM roll_coin_awards").fetchone()[0], 2)

    async def test_ambiguous_or_uncertain_departure_does_not_spend(self):
        self.award(43)
        for error in (missing(10004), discord.Forbidden(Mock(status=403), "forbidden")):
            self.guild.fetch_member.side_effect = error
            with self.assertRaises(discord.HTTPException):
                await self.run_return()
        self.guild.fetch_member.side_effect = missing()
        self.assertFalse(await self.run_return())
        self.channel.send.assert_not_awaited()
        self.assertEqual(coin_total(self.db, 77, 42), 1)

    async def test_cache_miss_is_not_departure_and_future_leavers_are_safe(self):
        self.guild.fetch_member.side_effect = None
        self.assertFalse(await self.run_return())
        self.guild.fetch_member.side_effect = missing()
        self.assertFalse(await self.run_return())
        self.channel.send.assert_not_awaited()

    async def test_missing_reaction_permission_releases_debit(self):
        self.message.add_reaction.side_effect = discord.Forbidden(Mock(status=403), "no")
        with self.assertRaises(discord.Forbidden):
            await self.run_return()
        self.message.delete.assert_awaited_once()
        self.assertEqual(coin_total(self.db, 77, 42), 1)
        self.assertFalse(claim_drop(self.db, 77, 123, 5, "winner"))

    async def test_timeout_reuses_message_and_conflicting_debit_rolls_back(self):
        self.message.add_reaction.side_effect = [TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            await self.run_return()
        self.assertTrue(await self.run_return())
        self.channel.send.assert_awaited_once()
        self.assertFalse(bind_drop(self.db, 77, 42, 999))
        self.assertFalse(claim_drop(self.db, 77, 999, 5, "late"))
