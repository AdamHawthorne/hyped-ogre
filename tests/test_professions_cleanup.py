"""Channel cleanup is strictly scoped and preserves the tracked pinned board."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from hyped_ogre.features.characters import professions_channel as professions


class ProfessionsCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = MagicMock()
        self.bot.user = SimpleNamespace(id=777)
        self.board = professions.ProfessionBoard(self.bot)
        self.channel = SimpleNamespace(
            id=456, name="professions",
            fetch_message=AsyncMock(),
            purge=AsyncMock(),
        )
        self.saved = SimpleNamespace(
            id=999, author=SimpleNamespace(id=777), pinned=True,
            channel=SimpleNamespace(id=456),
        )
        self.requested = SimpleNamespace(id=998, author=SimpleNamespace(id=777), pinned=True,
            channel=SimpleNamespace(id=456), components=[SimpleNamespace(children=[
                SimpleNamespace(content=professions.REQUESTED_HEADING)])])
        self.channel.fetch_message.side_effect = lambda ident: self.saved if ident == 999 else self.requested
        lookup = patch.object(professions.crafting, "requested_panel", return_value=998)
        lookup.start()
        self.addCleanup(lookup.stop)
        self.board._channel = AsyncMock(return_value=self.channel)

    async def test_manual_cleanup_preserves_only_tracked_pinned_board(self):
        seen = [
            self.saved, self.requested,
            SimpleNamespace(id=100, pinned=True),  # Other pinned messages go.
            SimpleNamespace(id=101, pinned=False),
            SimpleNamespace(id=102, pinned=False),
        ]
        async def purge(**kwargs):
            self.assertIsNone(kwargs["limit"])
            self.assertTrue(kwargs["bulk"])
            self.assertIn("manual", kwargs["reason"].lower())
            return [m for m in seen if kwargs["check"](m)]
        self.channel.purge.side_effect = purge
        with patch.object(professions.crafting, "channel",
                          return_value=(456, 999)):
            result = await self.board.clean_professions(
                reason="Manual guild owner cleanup"
            )
        self.assertEqual(result, {"ok": True, "deleted": 3})
        self.assertEqual([c.args[0] for c in self.channel.fetch_message.await_args_list], [999, 998])
        self.channel.purge.assert_awaited_once()

    async def test_missing_board_blocks_all_deletion(self):
        with patch.object(professions.crafting, "channel",
                          return_value=(456, 0)):
            result = await self.board.clean_professions(reason="test")
        self.assertFalse(result["ok"])
        self.channel.purge.assert_not_awaited()

    async def test_wrong_author_or_unpinned_board_blocks_deletion(self):
        for changes in ({"pinned": False}, {"author": SimpleNamespace(id=222)},
                        {"channel": SimpleNamespace(id=987)}):
            with self.subTest(changes=changes):
                self.channel.purge.reset_mock()
                board = SimpleNamespace(
                    id=999, author=SimpleNamespace(id=777),
                    pinned=True, channel=SimpleNamespace(id=456),
                )
                for key, value in changes.items():
                    setattr(board, key, value)
                self.saved = board
                with patch.object(professions.crafting, "channel",
                                  return_value=(456, 999)):
                    result = await self.board.clean_professions(reason="test")
                self.assertFalse(result["ok"])
                self.channel.purge.assert_not_awaited()

    async def test_wrong_channel_or_test_channel_never_touched(self):
        for name, ident in (("general", 456),
                            ("professions", professions.raid.TEST_CHANNEL_ID)):
            with self.subTest(name=name, ident=ident):
                channel = SimpleNamespace(
                    name=name, id=ident, purge=AsyncMock()
                )
                self.board._channel.return_value = channel
                result = await self.board.clean_professions(reason="test")
                self.assertFalse(result["ok"])
                channel.purge.assert_not_awaited()

    async def test_missing_discord_board_message_does_not_delete(self):
        self.channel.fetch_message.side_effect = discord.NotFound(
            MagicMock(status=404, reason="Unknown Message"), "missing",
        )
        with patch.object(professions.crafting, "channel",
                          return_value=(456, 999)):
            result = await self.board.clean_professions(reason="test")
        self.assertFalse(result["ok"])
        self.channel.purge.assert_not_awaited()

    async def test_owner_only_command_refuses_unauthorised_member(self):
        interaction = SimpleNamespace(
            guild_id=professions.GUILD_ID,
            guild=SimpleNamespace(owner_id=42),
            user=SimpleNamespace(id=99),
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        with patch.dict(professions.os.environ, {"OWNER_ID": "42"}):
            await self.board.clean.callback(self.board, interaction)
        interaction.response.send_message.assert_awaited_once()
        self.channel.purge.assert_not_awaited()

    async def test_owner_can_invoke_manual_cleanup_with_ephemeral_result(self):
        interaction = SimpleNamespace(
            guild_id=professions.GUILD_ID,
            guild=SimpleNamespace(owner_id=42),
            user=SimpleNamespace(id=42),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch.dict(professions.os.environ, {"OWNER_ID": "42"}), \
             patch.object(self.board, "clean_professions",
                          new_callable=AsyncMock,
                          return_value={"ok": True, "deleted": 8}) as clean:
            await self.board.clean.callback(self.board, interaction)
        clean.assert_awaited_once()
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("8 messages", interaction.followup.send.await_args.args[0])

    def test_cleanup_schedule_uses_2am_uk_local_time(self):
        scheduled = professions.ProfessionBoard.nightly_cleanup.time
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(scheduled[0].hour, 2)
        self.assertEqual(scheduled[0].minute, 0)
        self.assertEqual(str(scheduled[0].tzinfo), "Europe/London")


if __name__ == "__main__":
    unittest.main()
