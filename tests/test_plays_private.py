import asyncio
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from hyped_ogre.features.plays.extension import Plays, setup
from hyped_ogre.features.plays.game import Ballot, Game, check_pack


class Rules(unittest.TestCase):
    def test_solo_first_choice_and_timed_voting(self):
        solo = Ballot("AB")
        solo.vote(10, "A", 10)
        self.assertEqual(solo.leaders(10), ["A"])
        with self.assertRaises(ValueError):
            solo.vote(10, "B", 10)
        guild = Ballot("ABC", deadline=100)
        guild.vote(10, "B", 1)
        guild.vote(11, "A", 2)
        guild.vote(10, "C", 3)
        self.assertEqual(guild.leaders(99), [])
        self.assertEqual(guild.leaders(100), ["A", "C"])
        with self.assertRaises(ValueError):
            guild.vote(13, "A", 100)

    def test_bad_pack_rejected(self):
        with self.assertRaises(ValueError):
            check_pack(b"not the reviewed file")

    def test_roll_boundaries_and_resume(self):
        for odds in (50, 70):
            for roll, hit in [(100 - odds, False), (101 - odds, True)]:
                game = Game({}, path="A" * 14)
                with patch.object(
                    Game,
                    "page",
                    return_value={"options": {"B": ["Risk", ""]}, "odds": odds},
                ):
                    game.play("B", roll)
                    self.assertEqual(game.hit, hit)
                    self.assertIn(str(roll), game.last)


def mock_interaction(owner=21):
    return SimpleNamespace(
        user=SimpleNamespace(id=owner),
        response=AsyncMock(),
        followup=AsyncMock(),
        edit_original_response=AsyncMock(),
    )


class Commands(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.cog = Plays(21, self.path)

    async def test_private_registration(self):
        bot = commands.Bot(command_prefix="*", intents=discord.Intents.default())
        with patch.dict(
            os.environ, OWNER_ID="21", ADMIN_GUILD_ID="456", HYPED_GUILD_ID="654"
        ):
            await setup(bot)
            self.assertIsNone(bot.tree.get_command("hypedtest"))
            cmd = bot.tree.get_command("hypedtest", guild=discord.Object(id=456))
            self.assertIsNone(cmd)
            self.assertIsInstance(bot.get_cog("Plays"), Plays)
            self.assertIn("on_message", bot.extra_events)
            self.assertIsNone(
                bot.tree.get_command("hypedtest", guild=discord.Object(id=654))
            )
        await bot.close()

    async def test_private_only(self):
        ix = mock_interaction(1)
        await self.cog.choose(ix, "x", "B")
        ix.edit_original_response.assert_not_awaited()
        m = SimpleNamespace(
            author=SimpleNamespace(id=21), channel=AsyncMock(), content="!kodo"
        )
        await self.cog.on_message(m)
        m.channel.send.assert_not_awaited()
        channel = Mock(spec=discord.DMChannel)
        channel.send = AsyncMock()
        pack = AsyncMock()
        pack.filename = "Hyped-Last-Kodo.zip"
        pack.size = 100
        pack.read.return_value = b"wrong zip"
        event = SimpleNamespace(
            author=SimpleNamespace(id=1),
            channel=channel,
            content="",
            attachments=[pack],
        )
        await self.cog.on_message(event)
        channel.send.assert_not_awaited()
        pack.read.assert_not_awaited()
        event.author.id = 21
        await self.cog.on_message(event)
        pack.read.assert_awaited_once()
        self.assertIn("original", channel.send.await_args.args[0])
        self.assertFalse(self.cog.run.archive.exists())
        event.content = "!kodo"
        event.attachments = []
        await self.cog.on_message(event)
        self.assertIn(".zip", channel.send.await_args.args[0])

    async def test_stale_click_and_resume(self):
        info = {
            "id": "D01",
            "title": "Title",
            "portrait": "Tinker",
            "story": "Text",
            "options": {"A": ["a", "ok"], "B": ["b", "ok"]},
        }
        data = {
            "nodes": [info],
            "flags": {},
            "roots": [0, 0, 0],
            "chapters": ["Test"],
            "alt": {"D01": "A or B"},
        }
        run = self.cog.run
        run.root.mkdir(parents=True)
        run.archive.touch()
        import io

        run.pack = SimpleNamespace(data=data, image=lambda name: io.BytesIO(b"x"))
        channel = Mock(spec=discord.DMChannel)
        channel.send = AsyncMock()
        await self.cog.on_message(
            SimpleNamespace(
                author=SimpleNamespace(id=21),
                channel=channel,
                content="!kodo",
                attachments=[],
            )
        )
        view = channel.send.await_args.kwargs["view"]
        self.assertEqual([x.label for x in view.children], ["A", "B"])
        clicks = [mock_interaction(), mock_interaction()]
        await asyncio.gather(*(view.children[1].callback(ix) for ix in clicks))
        self.assertEqual(sum(ix.edit_original_response.await_count for ix in clicks), 1)
        self.assertEqual(sum(ix.followup.send.await_count for ix in clicks), 1)
        self.assertEqual(run.load().path, "B")
        self.assertEqual(run.load(True).path, "")
        self.assertEqual(run.load().path, "B")
