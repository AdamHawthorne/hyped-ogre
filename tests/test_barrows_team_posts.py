"""Barrows posting tests. No live Discord or Google calls."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs import raid_acknowledgements as ack, raid_poster as poster
from cogs import raid_schedule as schedule, raid_sheets_v3 as sheets, raid_signup as raid
from hyped_ogre.features.raids import announcer, party_export
from wowsims_helper import signup_with_export


class BarrowsPosts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'raid.db')
        raid.create_schema(self.path)
        schedule.ensure_raid_fields(self.path)
        schedule.save_raid(self.path, 15, "2026-12-30 20:00", "Barrows (10m)")
        schedule.record_panel(self.path, 15, 123, 111)
        self.event = schedule.read_raid(self.path, 15)
        self.players = [
            (str(i * 10 + j + 100), f"Player {i}{j}", key, "Mage", "DPS", "Fire")
            for i, key in enumerate(schedule.BARROWS_TEAMS) for j in range(10)
        ]
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.guild = SimpleNamespace(id=888, me=object())
        self.channel.permissions_for.return_value = SimpleNamespace(
            view_channel=True, send_messages=True, read_message_history=True, add_reactions=True)
        self.messages = {i: SimpleNamespace(
            id=i, jump_url=f"https://discord.com/channels/888/123/{i}",
            add_reaction=AsyncMock(), delete=AsyncMock(), edit=AsyncMock(),
            content="", embeds=[], author=SimpleNamespace(id=42))
            for i in range(201, 204)}
        self.channel.send = AsyncMock(side_effect=list(self.messages.values()))
        self.channel.fetch_message = AsyncMock(side_effect=self.messages.get)
        self.bot = SimpleNamespace(get_channel=lambda _: self.channel, user=SimpleNamespace(id=42))

    def publish(self):
        schedule.raid_status(self.path, 15, "confirm", confirmed_entries=self.players)
        self.save_grid()

    def save_grid(self):
        sheets._save_public_for_one(self.path, 15, [
            (*row[1:], row[0]) for row in self.players])

    async def send(self, team=None):
        return await announcer.announce(self.bot, self.path, 15, 888, self.players, team=team)

    def test_sheet_migrates_exact_marker_and_supports_healing(self):
        for uid, name, klass, spec, role in (
            (11, "Holy Switch", "Paladin", "Retribution", "DPS"),
            (12, "Off Spec", "Shaman", "Restoration", "Healer"),
            (13, "Third Team", "Priest", "Shadow", "DPS")):
            raid.save_character(uid, name, klass, spec, role, self.path)
            signup_with_export(15, uid, raid.member_characters(uid, self.path)[0][0], self.path)
        rows = sheets._header(self.event, sheets._rows(self.path, self.event, {}), "")
        for row in rows[7:]:
            if row[16] == "11":
                row[14] = "[Healer: Holy] Barrows Orange"
            if row[16] == "12":
                row[14] = "[DPS: Enhancement] Barrows Orange"
            if row[16] == "13":
                row[12], row[14] = "No", "Barrows Chill (8/9)"
        expected = sheets._approved(rows, self.event, include_details=True)
        body = sheets._rows(self.path, self.event, {}, old_rows=rows)
        synced = sheets._header(self.event, body, "")
        approved = sheets._approved(synced, self.event, include_details=True)
        self.assertCountEqual(approved, expected)
        by_id = {r[0]: r for r in approved}
        self.assertEqual(by_id["11"][4:], ("Healer", "Holy"))
        self.assertEqual(by_id["12"][4:], ("DPS", "Enhancement"))
        self.assertEqual(by_id["13"][2], "Barrows Chill")
        self.assertIn("Chill", sheets.VALUES[12])
        chill = next(r for r in body if r[16] == "13")
        self.assertEqual(chill[12], "Chill")
        chill[12] = "No"
        self.assertEqual(len(sheets._approved(sheets._header(self.event, body, ""), self.event)), 2)

    async def test_three_posts_no_cross_team_mentions_reactions_or_reping(self):
        self.publish()
        _, options = poster.confirmation_preview(self.event, self.players)
        self.assertEqual(len(options["embeds"]), 3)
        await self.send()
        for idx, (key, name) in enumerate(schedule.BARROWS_TEAMS.items()):
            sent = self.channel.send.await_args_list[idx].kwargs
            self.assertEqual(len(sent["embeds"]), 1)
            self.assertIn(name, sent["embeds"][0].title)
            self.assertEqual(sent["content"].count("<@"), 10)
            self.assertFalse(sent["allowed_mentions"].everyone)
            for uid, char, assignment, *_ in self.players:
                self.assertEqual(f"<@{uid}>" in sent["content"], assignment == key)
                self.assertEqual(char in str(sent["embeds"][0].to_dict()), assignment == key)
            self.assertEqual(party_export.build_export(15, key, self.players)[2], 10)
        schedule.ensure_raid_fields(self.path)
        intro = schedule.raid_panel_intro(schedule.read_raid(self.path, 15))
        for mid in self.messages:
            self.assertIn(f"/123/{mid}", intro)
        self.assertIsNone(ack.acknowledge(self.path, 123, 202, 100))
        self.assertEqual(ack.acknowledge(self.path, 123, 201, 100), 15)
        self.assertIsNone(ack.acknowledge(self.path, 123, 201, 100))
        with self.assertRaises(ValueError):
            await self.send()
        self.assertEqual(self.channel.send.await_count, 3)
        self.players[0], self.players[10] = (
            ('100', 'Moving', 'Barrows 🔸', 'Hunter', 'DPS', 'Marksmanship'),
            ('110', 'Moved', 'Barrows 🔹', 'Warrior', 'DPS', 'Fury'))
        self.save_grid()
        with patch.object(sheets, 'sync_acknowledgements'):
            await announcer.refresh(self.bot, self.path, 15, 888)
        for message in self.messages.values():
            for call in message.edit.await_args_list:
                self.assertFalse(call.kwargs["allowed_mentions"].users)
        self.assertIn('Moving', str(self.messages[202].edit.await_args.kwargs['embeds'][0].to_dict()))
        self.assertNotIn(('100', 'Moving'), ack.pending(self.path, 15))
        self.assertIsNone(ack.acknowledge(self.path, 123, 202, 110))
        self.assertEqual(ack.acknowledge(self.path, 123, 201, 110), 15)
        schedule.raid_status(self.path, 15, "reopen")
        ack.retract(self.path, 15)
        await announcer.refresh(self.bot, self.path, 15, 888)
        for message in self.messages.values():
            message.delete.assert_awaited_once()
        self.assertFalse(ack.team_posts(self.path, 15))
        self.assertIsNone(ack.announcement(self.path, 15))

    async def test_single_team_then_resume_partial_failure(self):
        self.publish()
        await self.send("Barrows Chill")
        self.save_grid()
        self.assertEqual(len(ack.pending(self.path, 15)), 10)
        self.assertEqual(ack.acknowledge(self.path, 123, 201, 120), 15)
        self.channel.send.side_effect = [self.messages[202], RuntimeError("offline")]
        with self.assertRaisesRegex(RuntimeError, "offline"):
            await self.send()
        self.channel.send.side_effect = [self.messages[203]]
        await self.send()
        self.assertEqual(ack.team_posts(self.path, 15), {
            'Barrows Chill': 201, 'Barrows 🔹': 202, 'Barrows 🔸': 203})
        self.assertEqual(len(ack.pending(self.path, 15)), 29)

    async def test_buttons_and_no_send_on_duplicate_or_overfilled_team(self):
        buttons = poster.RaidRosterPreview(None, 99, 15, self.players,
                                          already_announced=True, posted_teams={'Barrows Chill': 123})
        self.assertTrue(buttons.team_buttons['Barrows Chill'].disabled)
        self.assertFalse(buttons.team_buttons['Barrows 🔸'].disabled)
        self.assertFalse(buttons.publish_and_ping.disabled)
        self.publish()
        self.players.append(self.players[0])
        with self.assertRaisesRegex(ValueError, "twice"):
            await self.send()
        self.players[-1] = ('999', 'Extra', 'Barrows Chill', 'Priest', 'Healer', 'Holy')
        with self.assertRaisesRegex(ValueError, "ten players"):
            await self.send()
        self.channel.send.assert_not_awaited()
