import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from cogs import raid_signup as raid, raid_schedule as schedule
from hyped_ogre.features.raids import attendance, raider_rank as ranks, raider_review as ui
from hyped_ogre.features.raids.notifications import CHANNEL_ID
from hyped_ogre.features.classrooms.config import GUILD_ID, LEADERSHIP_ROLE_ID


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "raid.db")
        raid.create_schema(self.path)
        schedule.ensure_raid_fields(self.path)
        raid.save_character(42, "Snore", "Warrior", "Protection", "Tank", self.path)
        self.cid = raid.member_characters(42, self.path)[0][0]
        for n in (1, 2, 3):
            self.night(n)

    def night(self, n, assignment="Hyjal"):
        schedule.save_raid(self.path, n, f"2026-12-{n+8:02} 20:00", "Hyjal (20m)", "Onyxia")
        schedule.raid_status(self.path, n, "confirm", confirmed_entries=[("42", "Snore", assignment)])
        schedule.raid_status(self.path, n, "archive", wcl_url="https://www.warcraftlogs.com/reports/abc")
        with raid.database(self.path) as con:
            con.execute("INSERT INTO signups(raid_id,discord_id,character_id,submitted_at) VALUES(?,42,?,'now')",
                        (n, self.cid))

    def record(self, n, selection="Selected", outcome="Attended", late=""):
        row = [str(n), "date", "42", "Discord", str(self.cid), "Snore", "Warrior", "Tank",
               selection, outcome, late]
        attendance.mirror_rows(self.path, [row])

    def state(self):
        return ranks.read(self.path)

    def apply(self, action):
        ranks.decide(self.path, "42", 55, action, self.state().version("42"))

    def test_only_preexisting_labels_are_copied_once_and_removal_survives_restarts(self):
        self.assertFalse(self.state().active(42))
        with raid.database(self.path) as con:
            con.execute("DROP TABLE raider_panel")
            con.execute("DROP TABLE raider_decisions")
            con.execute("ALTER TABLE attendance DROP COLUMN selection")
        raid.create_schema(self.path)
        self.assertTrue(self.state().active(42))
        self.assertEqual(self.state().label(42), "0/3 · Raider")
        self.assertEqual(self.state().export(42), ("unknown", 0, 0))
        self.apply("remove")
        for n in (1, 2, 3):
            self.record(n)
        raid.create_schema(self.path)
        self.assertFalse(self.state().active(42))
        self.assertEqual(self.state().group(42), "held")
        with raid.database(self.path) as con:
            self.assertEqual(con.execute("SELECT action,actor FROM raider_decisions ORDER BY id").fetchall(),
                             [("legacy", None), ("remove", 55)])
            self.assertEqual(con.execute("SELECT COUNT(*) FROM attendance").fetchone()[0], 3)

    def test_signups_pending_unselected_excused_and_absent_never_qualify(self):
        self.assertIsNone(self.state().group(42))
        self.record(1)
        self.record(2, late="10")
        for selection, status in (("Bench", "Pending"), ("Not selected", "Attended"),
                                  ("Selected", "Excused"), ("Selected", "Absent")):
            self.record(3, selection, status)
            self.assertIsNone(self.state().group(42))
            with self.assertRaises(ValueError):
                self.apply("promote")
        self.record(3, "Bench")
        self.assertEqual(self.state().history(42), ("Played", "Played", "Bench"))
        self.assertEqual(self.state().group(42), "candidates")
        self.assertFalse(self.state().active(42))
        self.assertEqual(self.state().export(42), ("unknown", 0, 0))
        self.apply("promote")
        self.assertTrue(self.state().active(42))
        self.assertEqual(self.state().export(42), ("eligible", 3, 3))
        self.apply("remove")
        self.assertEqual(self.state().export(42), ("unknown", 0, 0))
        self.night(4)
        self.record(4)
        self.assertEqual(self.state().group(42), "candidates")
        self.assertFalse(self.state().active(42))

    def test_latest_three_only_mixed_ony_and_stale_officer_decisions(self):
        for n in (1, 2, 3):
            self.record(n)
        stale = self.state().version("42")
        self.apply("hold")
        with self.assertRaises(ValueError):
            ranks.decide(self.path, "42", 99, "promote", stale)
        self.assertEqual(self.state().group("42"), "held")
        stale = self.state().version("42")
        self.record(3, "Bench")
        with self.assertRaises(ValueError):
            ranks.decide(self.path, "42", 99, "promote", stale)
        self.night(4, "Ony")
        self.record(4)
        self.assertEqual(self.state().history(42), ("Played", "Bench", "No credit"))
        self.assertIsNone(self.state().group(42))

    async def test_persistent_panel_is_private_and_uses_one_post(self):
        for n in (1, 2, 3):
            self.record(n)
        channel = NS(send=AsyncMock(), fetch_message=AsyncMock())
        message = NS(id=345, author=NS(id=88), edit=AsyncMock(), embeds=[])
        channel.send.return_value = channel.fetch_message.return_value = message
        cog = NS(bot=NS(user=NS(id=88)), review_key=None)
        with patch.object(raid, "RAID_DB", self.path):
            await ui.refresh(cog, channel, raid, CHANNEL_ID)
            options = channel.send.call_args.kwargs
            message.embeds = [options["embed"]]
            self.assertIn("Snore", options["embed"].description)
            self.assertIn("warcraftlogs.com", options["embed"].description)
            panel = options["view"]
            self.assertTrue(panel.is_persistent())
            self.assertTrue(options["silent"])
            interaction = NS(guild_id=GUILD_ID, guild=NS(owner_id=1), channel_id=CHANNEL_ID,
                             user=NS(id=55, roles=[]), message=message, response=AsyncMock(),
                             edit_original_response=AsyncMock(), client=MagicMock())
            self.assertFalse(await panel.interaction_check(interaction))
            interaction.user.roles = [NS(id=LEADERSHIP_ROLE_ID)]
            self.assertTrue(await panel.interaction_check(interaction))
            await panel.children[0].callback(interaction)
            picker = interaction.edit_original_response.call_args.kwargs["view"]
            select = picker.children[0]
            select._values = ["42"]
            await select.callback(interaction)
            view = interaction.response.edit_message.call_args.kwargs["view"]
            interaction.channel_id = 10
            self.assertFalse(await view.interaction_check(interaction))
            interaction.channel_id = CHANNEL_ID
            self.assertTrue(await view.interaction_check(interaction))
            await view.children[0].callback(interaction)
            self.assertTrue(self.state().active(42))
            await ui.refresh(cog, channel, raid, CHANNEL_ID)
            await ui.refresh(cog, channel, raid, CHANNEL_ID)
            channel.send.assert_awaited_once()
            message.edit.assert_awaited_once()

    async def test_paging_and_embed_bounds(self):
        state = self.state()
        for i in range(100):
            state.names[str(i)] = "Long Character Name" + str(i)
            state.credit[str(i)] = set("123")
        self.assertLess(len(ui.summary(state).description), 4096)
        view = ui.Picker(CHANNEL_ID, 42, state, "candidates", page=3)
        self.assertEqual(len(view.children[0].options), 25)
        self.assertEqual(view.children[1].label, "Previous")
