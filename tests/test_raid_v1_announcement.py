"""V1 announcement layout, real confirmation links, and V2 isolation."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs import raid_acknowledgements as ack
from cogs import raid_schedule as schedule
from cogs import raid_signup as raid
from hyped_ogre.features.raids import announcer
from hyped_ogre.features.classrooms.config import GUILD_ID


class RaidAnnouncementLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "raids.db")
        raid.create_schema(self.path)
        schedule.ensure_raid_fields(self.path)
        self.event = schedule.save_raid(
            self.path, 1, "2026-12-09 21:00",
            "Hyjal (20m)", "Barrows (10m)",
            wowsims_policy="fresh",
            check_message_url=(
                "https://discord.com/channels/451518969417957376/"
                "1563663151323553802/1565538887076679731"),
        )
        schedule.record_panel(self.path, 1, 111, 222)

    @staticmethod
    def selected():
        return [
            ("101", "Prot", "Hyjal, Barrows 🔸", "Warrior", "Tank", "Protection"),
            ("102", "Holy", "Hyjal, Barrows 🔹", "Priest", "Healer", "Holy"),
            ("103", "Survival", "Hyjal, Barrows 🔸", "Hunter", "DPS", "Survival"),
            ("104", "Beast", "Hyjal, Barrows 🔹", "Hunter", "DPS", "Beast Mastery"),
            ("105", "Frost", "Hyjal", "Mage", "DPS", "Frost"),
            ("106", "Feral", "Hyjal", "Druid", "DPS", "Feral"),
        ]

    def test_sunday_ony_in_hyjal_teams(self):
        event = dict(self.event, raid_id=14, instance_1="Ony (40m)",
                     instance_2="Hyjal (20m)", instance_3=None)
        selected = [(str(i), f"Player{i:02}", "Ony, Hyjal " + ("🔸" if i < 20 else "🔹"),
                     "Mage", "DPS", "Arcane") for i in range(40)]
        from cogs import raid_poster
        pages, options = raid_poster.confirmation_preview(event, selected)
        self.assertEqual(pages, ["**Confirm roster?**"])
        preview = options["embeds"]
        self.assertEqual(len(preview), 2)
        self.assertIn("Roster preview", preview[0].title)
        public = announcer.roster_embeds(event, selected)
        for cards in (preview, public):
            self.assertEqual([card.thumbnail.url for card in cards],
                             [schedule.RAID_PANEL_IMAGE] * 2)
        self.assertEqual([e.to_dict()["fields"] for e in preview],
                         [e.to_dict()["fields"] for e in public])
        self.assertEqual(raid_poster.confirmation_preview(
            dict(event, raid_id=15), selected)[1], {})
        embeds = announcer.roster_embeds(event, selected, acknowledged_ids=[21],
                                         check_marker="ACK")
        self.assertEqual([e.fields[0].name for e in embeds],
                         ["Hyjal Orange (20) 🔸", "Hyjal Blue (20) 🔹"])
        bodies = ["\n".join(f.value for f in e.fields) for e in embeds]
        for i in range(40):
            self.assertIn(f"Player{i:02}", bodies[i // 20])
            self.assertEqual("".join(bodies).count(f"Player{i:02}"), 1)
        self.assertIn("Player21 ACK", bodies[1])
        self.assertEqual(len(announcer.roster_embeds(dict(event, raid_id=15), selected)), 3)
        selected[21] = ("21", "Peem Pek", "Hyjal 🔹", "Hunter", "DPS", "Marksmanship")
        selected.extend([("41", "Somebody Stopme", "Ony", "Rogue", "DPS", "Subtlety"),
                         ("42", "Under Geared", "Ony", "Rogue", "DPS", "Assassination")])
        event["softres_url"] = "https://softres.it/raid/withdrawn"
        self.assertNotIn("withdrawn", schedule.raid_panel_intro(event))
        self.assertNotIn("withdrawn", str([e.to_dict() for e in announcer.roster_embeds(event, selected)]))
        self.assertIsNone(raid_poster.draft_from_event(event)["softres_url"])
        event.update({key: "https://softres.it/raid/" + key for key in schedule.TEAM_LINKS})
        cards = announcer.roster_embeds(event, selected, acknowledged_ids=[41], check_marker="ACK")
        self.assertEqual(len(cards), 2)
        for index, team in enumerate(("orange", "blue")):
            for key in schedule.TEAM_LINKS:
                self.assertEqual(event[key] in cards[index].description, team in key)
                self.assertIn(event[key], schedule.raid_panel_intro(event))
            self.assertIn("Ony + Hyjal, 2 SR", cards[index].description)
            self.assertEqual(cards[index].description.count("softres.it"), 1)
        for card in cards:
            self.assertEqual(card.fields[-1].name, "Ony only (1)")
            self.assertIn("(20)", card.fields[0].name)
        self.assertIn("Somebody Stopme ACK", cards[0].fields[-1].value)
        self.assertIn("Under Geared", cards[1].fields[-1].value)
        self.assertNotIn("Under Geared", str(cards[0].to_dict()))
        self.assertNotIn("Somebody Stopme", str(cards[1].to_dict()))
        self.assertIn("Peem Pek (Hyjal only)", str(cards[1].to_dict()))
        self.assertLessEqual(sum(map(len, cards)), 5900)
        self.assertEqual(len(announcer.roster_embeds(event, selected)), 2)
        selected.append(("43", "Unassigned", "Ony", "Mage", "DPS", "Fire"))
        self.assertIn("Unassigned", announcer.roster_embeds(event, selected)[2].description)

    def test_raid16_optional_ony(self):
        event = dict(self.event, raid_id=16, instance_1="Ony (40m)",
                     instance_2="Hyjal (20m)", instance_3=None)
        selected = [(i, f"Player{i:02}", "Hyjal 🔹, Ony" if i < 20 else "Ony",
                     "Rogue", "DPS", "Subtlety") for i in range(34)]
        cards = announcer.roster_embeds(event, selected)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].fields[0].name, "Ony + Hyjal (20) 🔹")
        optional = cards[0].fields[-1]
        self.assertEqual(optional.name, "Pug / optional ony")
        for i in range(34):
            self.assertEqual(str(cards[0].to_dict()).count(f"Player{i:02}"), 1)
            self.assertEqual(f"Player{i:02}" in optional.value, i >= 20)

    def test_raid16_orange_matches_softres(self):
        event = dict(self.event, raid_id=16, instance_1="Ony (40m)",
                     instance_2="Hyjal (20m)", instance_3=None,
                     softres_orange_url="https://softres.it/raid/Example")
        selected = [(i, f"Player{i:02}", "Hyjal 🔸, Ony" if i < 20 else "Ony",
                     "Rogue", "DPS", "Subtlety") for i in range(34)]
        card, = announcer.roster_embeds(event, selected)
        self.assertEqual(card.fields[0].name, "Ony + Hyjal (20) 🔸")
        self.assertEqual(card.fields[-1].name, "Pug / optional ony")
        self.assertEqual(len(card.fields[-1].value.splitlines()), 14)
        self.assertIn("Orange SoftRes", card.description)
        self.assertNotIn("🔹", str(card.to_dict()))

    def test_blue_reserves_from_sheet_are_ony_starters_only(self):
        from hyped_ogre.features.raids import sheets_dashboard as sheet
        from hyped_ogre.features.raids.party_export import select_team

        event = dict(self.event, raid_id=14, instance_1="Ony (40m)",
                     instance_2="Hyjal (20m)", instance_3=None)

        def row(uid, name, hyjal, note=""):
            data = [""] * len(sheet.COLUMNS)
            data[1:5] = [name, "Rogue", "Subtlety", "DPS"]
            data[8:15] = ["Signed", "Selected", "Yes", hyjal, "No", "Yes", note]
            data[16] = str(uid)
            return data

        note = "[Hyjal reserve: Blue] Selected for Ony."
        rows = [[]] * 7 + [
            row(1, "Orange Main", "🔸"), row(2, "Blue Main", "🔹"),
            row(3, "Somebody Stopme", "No", note), row(4, "Stabby mikey", "No", note),
        ]
        selected = sheet._approved(rows, event, include_details=True)
        cards = announcer.roster_embeds(event, selected, acknowledged_ids=[4], check_marker="ACK")
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[1].fields[0].name, "Hyjal Blue (1) 🔹")
        field = cards[1].fields[-1]
        self.assertEqual(field.name, "Hyjal Blue reserves (2)")
        self.assertFalse(field.inline)
        self.assertIn("Stabby mikey ACK", field.value)
        rendered = str([c.to_dict() for c in cards])
        self.assertNotIn("Ony only", rendered)
        for name in ("Somebody Stopme", "Stabby mikey"):
            self.assertIn(name, field.value)
            self.assertEqual(rendered.count(name), 1)
        self.assertEqual(len(select_team(selected, "Ony")), 4)
        self.assertEqual([p.name for p in select_team(selected, "Hyjal 🔹")], ["Blue Main"])
        self.assertEqual(len(select_team(selected, "Hyjal 🔸")), 1)

        # Keep an Ony-only player on the Blue card after promoting the other reserve.
        rows[-1][11] = "🔹"
        rows[-2][14] = "[Ony only: Blue]"
        selected = sheet._approved(rows, event, include_details=True)
        cards = announcer.roster_embeds(event, selected, acknowledged_ids=[3], check_marker="ACK")
        self.assertEqual(len(cards), 2)
        self.assertNotIn("Somebody Stopme", str(cards[0].to_dict()))
        self.assertEqual(cards[1].fields[0].name, "Hyjal Blue (2) 🔹")
        self.assertEqual(cards[1].fields[-1].name, "Ony only (1)")
        self.assertIn("Somebody Stopme ACK", cards[1].fields[-1].value)
        self.assertNotIn("reserves", str([c.to_dict() for c in cards]))
        self.assertEqual(len(select_team(selected, "Ony")), 4)
        self.assertEqual({p.name for p in select_team(selected, "Hyjal 🔹")}, {"Blue Main", "Stabby mikey"})
        self.assertEqual(len(select_team(selected, "Hyjal 🔸")), 1)

        # A withdrawal supersedes the display note.
        rows[-2][9] = "Bench"
        selected = sheet._approved(rows, event, include_details=True)
        cards = announcer.roster_embeds(event, selected)
        self.assertEqual(cards[1].fields[0].name, "Hyjal Blue (2) 🔹")
        self.assertNotIn("reserves", str([c.to_dict() for c in cards]))
        self.assertEqual(len(select_team(selected, "Hyjal 🔹")), 2)

    def test_full_ony_and_split_hyjal_fit_after_all_acknowledge(self):
        event = dict(self.event, instance_3="Ony")
        selected = [
            (str(i), f"Roster Healer {i:02}", "Ony, Hyjal " + ("🔸" if i < 20 else "🔹"),
             "Druid", "Healer", "Restoration")
            for i in range(40)
        ]
        embeds = announcer.roster_embeds(event, selected, acknowledged_ids=range(40))
        self.assertLessEqual(sum(map(len, embeds)), 5900)
        lines = [line for embed in embeds for field in embed.fields
                 for line in field.value.splitlines()]
        for _, name, *_ in selected:
            self.assertEqual(sum(line.endswith(name + " ✅") for line in lines), 2)

    def test_collecting_v2_has_wowsims_but_never_manual_confirmation_link(self):
        event = schedule.read_raid(self.path, 1)
        text = schedule.raid_panel_intro(event)
        self.assertIn("Fresh export required", text)
        self.assertIn("[Get addon]", text)
        self.assertNotIn("Confirm raid spot", text)
        self.assertNotIn("1565538887076679731", text)
        self.assertFalse(event.get("confirmation_url"))
        self.assertIsInstance(schedule.RaidEventPanel(event), discord.ui.LayoutView)

    def test_published_v2_links_v1_and_keeps_original_signup_wowsims(self):
        schedule.raid_status(
            self.path, 1, "confirm",
            confirmed_entries=[("101", "Prot", "Hyjal", "Warrior", "Tank", "Protection")],
        )
        before = schedule.read_raid(self.path, 1)
        self.assertNotIn("Confirm raid spot", schedule.raid_panel_intro(before))
        ack.record_announcement(self.path, 1, 333, 444, [("101", "Prot")])
        after = schedule.read_raid(self.path, 1)
        url = f"https://discord.com/channels/{GUILD_ID}/333/444"
        self.assertEqual(after["confirmation_url"], url)
        text = schedule.raid_panel_intro(after)
        self.assertIn(f"[Confirm raid spot]({url})", text)
        self.assertNotIn("1565538887076679731", text)
        self.assertIn("WoWSims:", text)
        self.assertIn("Get addon", text)
        self.assertIn("Instances:", text)
        # Even a cached event without its computed link renders correctly;
        # the persistent V2 panel reloads the recorded message ID.
        from cogs import raid_signup as signup
        with patch.object(signup, "RAID_DB", self.path):
            panel = signup.RaidPrototype(SimpleNamespace()).make_panel(before)
        rendered = "\n".join(item.content for item in panel.walk_children()
                             if isinstance(item, discord.ui.TextDisplay))
        self.assertIn(f"[Confirm raid spot]({url})", rendered)
        buttons = [item.label for item in panel.walk_children()
                   if isinstance(item, discord.ui.Button)]
        self.assertTrue({"Attend", "WoWSims", "Absent"}.issubset(buttons))
        # Unpublishing invalidates the link without deleting V2 sign-ups.
        ack.retract(self.path, 1)
        self.assertNotIn("Confirm raid spot",
                         schedule.raid_panel_intro(schedule.read_raid(self.path, 1)))

    def test_v1_two_by_two_role_grid_and_instance_split_counts(self):
        embeds = announcer.roster_embeds(
            schedule.read_raid(self.path, 1), self.selected()
        )
        self.assertEqual(len(embeds), 3)
        self.assertEqual(embeds[0].title,
                         "<Hyped> Raid #1 | Confirmed roster")
        self.assertEqual(embeds[0].url,
                         f"https://discord.com/channels/{GUILD_ID}/111/222")
        self.assertNotIn("author", embeds[0].to_dict())
        self.assertEqual(len(embeds[0].fields), 6)
        self.assertEqual([f.name for f in embeds[0].fields[:6]],
                         ["Hyjal (6) 🔹🔸", "\u200b", "\u200b",
                          "Melee (2)", "Ranged (2)", "\u200b"])
        self.assertEqual([f.inline for f in embeds[0].fields[:6]],
                         [True, True, False, True, True, False])
        self.assertIn("**Tanks (1)**", embeds[0].fields[0].value)
        self.assertIn("**Healers (1)**", embeds[0].fields[1].value)
        self.assertEqual(embeds[1].fields[0].name, "Barrows (2) 🔸")
        self.assertEqual(embeds[2].fields[0].name, "Barrows (2) 🔹")
        self.assertIn("Survival", embeds[0].fields[3].value)
        self.assertIn("Beast", embeds[0].fields[4].value)
        self.assertIn("Frost", embeds[0].fields[4].value)
        self.assertEqual(embeds[0].thumbnail.url, schedule.RAID_PANEL_IMAGE)
        self.assertNotIn("footer", embeds[0].to_dict())
        self.assertNotIn("<@", str([e.to_dict() for e in embeds]))
        # A non-inline field ends each group, so Discord cannot place the
        # next instance beside Melee/Ranged as a third column.
        self.assertTrue(all(
            not embed.fields[-1].inline for embed in embeds
        ))
        self.assertNotIn("Fresh export", str([e.to_dict() for e in embeds]))
        for embed in embeds:
            self.assertLessEqual(len(embed.fields), 25)
            self.assertLessEqual(len(embed), 6000)
        self.assertLessEqual(sum(len(e) for e in embeds), 5900)

    def test_unregistered_guest_is_visible_in_grid_without_reaction_id(self):
        selection = self.selected() + [
            ("", "GuestShaman", "Hyjal", "Shaman", "DPS", "Enhancement"),
        ]
        embeds = announcer.roster_embeds(self.event, selection)
        self.assertEqual(embeds[0].fields[0].name, "Hyjal (7) 🔹🔸")
        self.assertIn("GuestShaman", embeds[0].fields[3].value)
        self.assertNotIn("<@None>", str([e.to_dict() for e in embeds]))

    def test_ony_is_first_and_each_team_has_its_own_embed(self):
        selected = self.selected() + [
            ("107", "OnyTank", "Ony", "Warrior", "Tank", "Protection"),
        ]
        self.event["instance_3"] = "Ony (40m)"
        embeds = announcer.roster_embeds(self.event, selected)
        self.assertEqual(len(embeds), 4)
        self.assertEqual(len(embeds[0].fields), 6)
        self.assertEqual(embeds[0].fields[0].name, "Ony (1)")
        self.assertIn("**Tanks (1)**", embeds[0].fields[0].value)
        self.assertTrue(all(not embed.fields[-1].inline for embed in embeds))

    def test_thirty_guild_players_fit_without_losing_names(self):
        people = [
            (str(100+i), f"Member{i:02}", "Hyjal, Barrows " +
             ("🔸" if i % 2 else "🔹"), "Mage", "DPS", "Frost")
            for i in range(30)
        ]
        embeds = announcer.roster_embeds(self.event, people)
        self.assertLessEqual(len(embeds), 10)
        self.assertLessEqual(sum(len(e) for e in embeds), 5900)
        body = "\n".join(f.value for e in embeds for f in e.fields)
        for player in people:
            self.assertEqual(body.count(player[1]), 2)
        self.assertTrue(all(len(field.value) <= 1024
                            for embed in embeds for field in embed.fields))


class RaidAnnouncementWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "raids.db")
        raid.create_schema(self.path)
        schedule.ensure_raid_fields(self.path)
        schedule.save_raid(self.path, 1, "2026-12-09 21:00", "Hyjal (20m)")
        schedule.record_panel(self.path, 1, 333, 555)
        schedule.raid_status(self.path, 1, "confirm",
                             confirmed_entries=[
                                 ("101", "Mage", "Hyjal", "Mage", "DPS", "Frost")])
        self.selected = [("101", "Mage", "Hyjal", "Mage", "DPS", "Frost")]
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.guild = SimpleNamespace(id=GUILD_ID, me=object())
        self.channel.permissions_for.return_value = SimpleNamespace(
            view_channel=True, send_messages=True,
            add_reactions=True, read_message_history=True,
        )
        self.message = SimpleNamespace(
            id=444, jump_url=f"https://discord.com/channels/{GUILD_ID}/333/444",
            add_reaction=AsyncMock(), delete=AsyncMock(),
        )
        self.channel.send = AsyncMock(return_value=self.message)
        self.bot = SimpleNamespace(get_channel=lambda _id: self.channel,
                                   fetch_channel=AsyncMock())

    async def test_team_links_modal(self):
        from cogs import raid_poster
        poster = SimpleNamespace(draft={}, authorised=lambda i: True, changed=AsyncMock())
        modal = raid_poster.TeamSoftResModal(poster)
        self.assertEqual(len(modal.children), 2)
        for key, field in modal.inputs.items():
            field._value = "https://softres.it/raid/" + key
        interaction = SimpleNamespace(response=AsyncMock())
        await modal.on_submit(interaction)
        poster.changed.assert_awaited_once()
        self.assertEqual(poster.changed.await_args.kwargs["softres_blue_url"],
                         "https://softres.it/raid/softres_blue_url")

    async def test_initial_announcement_is_v1_and_saves_reaction_permalink(self):
        selected = self.selected + [
            ("", "GuestMage", "Hyjal", "Mage", "DPS", "Frost"),
        ]
        link = await announcer.announce(
            self.bot, self.path, 1, GUILD_ID, selected=selected,
        )
        self.assertEqual(link, self.message.jump_url)
        call = self.channel.send.await_args.kwargs
        self.assertIn("<@101>", call["content"])
        self.assertEqual(len(call["embeds"]), 1)
        self.assertTrue(call["embeds"][0].fields[0].name.startswith(
            "Hyjal (2) 🔹🔸"))
        self.assertIn("GuestMage", call["embeds"][0].fields[-2].value)
        self.assertFalse(call["embeds"][0].fields[-1].inline)
        self.assertNotIn("GuestMage", call["content"])
        self.assertTrue(all(isinstance(e, discord.Embed) for e in call["embeds"]))
        self.assertEqual(ack.announcement(self.path, 1), (333, 444))
        self.assertIn("/333/444", schedule.raid_panel_intro(
            schedule.read_raid(self.path, 1)))
        self.assertEqual(schedule.read_raid(self.path, 1)["panel_message_id"], 555)
        self.message.add_reaction.assert_awaited_once_with(ack.ACK_EMOJI)

    async def test_confirmation_no_longer_contains_early_invite_commands(self):
        import os
        with patch.dict(os.environ, {"OWNER_ID": "101"}):
            await announcer.announce(
                self.bot, self.path, 1, GUILD_ID, selected=self.selected,
            )
            text = self.channel.send.await_args.kwargs["content"]
            self.assertTrue(text.startswith(
                "React below to confirm raid spot " + ack.ACK_EMOJI
            ))
            self.assertIn("**Still need nod (1/1):** <@101>", text)
            self.assertNotIn("/w", text)
            self.assertNotIn("View raid roster", text)
            self.assertNotIn("Ogre cross name off list", text)
            from cogs import raid_sheets_v3 as sheets
            sheets._save_public_for_one(
                self.path, 1, [("Mage", "Hyjal", "Mage", "DPS", "Frost", "101")]
            )
            ack.acknowledge(self.path, 333, 444, 101)
            original = self.channel.send.await_args.kwargs
            edited = SimpleNamespace(
                content=original["content"], embeds=original["embeds"],
                edit=AsyncMock(),
            )
            self.channel.fetch_message = AsyncMock(return_value=edited)
            with patch.object(announcer.raid_sheets_v3, "sync_acknowledgements",
                              return_value=True):
                await announcer.refresh(self.bot, self.path, 1, GUILD_ID)
            updated = edited.edit.await_args_list[0].kwargs["content"]
            self.assertIn("**All 1 acknowledged.** Ogre got nod from everyone!", updated)
            self.assertNotIn("/w", updated)
            self.assertNotIn("View raid roster", updated)

    async def test_oversize_embed_keeps_tag_current_and_queues_retry(self):
        await announcer.announce(self.bot, self.path, 1, GUILD_ID, selected=self.selected)
        ack.acknowledge(self.path, 333, 444, 101)
        message = SimpleNamespace(content="<@101>", edit=AsyncMock())
        self.channel.fetch_message = AsyncMock(return_value=message)
        with patch.object(announcer, "roster_embeds", side_effect=ValueError("too large")):
            await announcer.retry_dirty(self.bot, self.path, GUILD_ID)
        message.edit.assert_awaited_once()
        fields = message.edit.await_args.kwargs
        self.assertIn("All 1 acknowledged", fields["content"])
        self.assertNotIn("embeds", fields)
        self.assertFalse(fields["allowed_mentions"].users)
        self.assertEqual(ack.dirty_announcements(self.path), [1])

    async def test_reaction_refresh_updates_outstanding_mentions_without_reping(self):
        from cogs import raid_sheets_v3 as sheets
        await announcer.announce(self.bot, self.path, 1, GUILD_ID,
                                 selected=self.selected)
        sheets._save_public_for_one(
            self.path, 1, [("Mage", "Hyjal", "Mage", "DPS", "Frost", "101")])
        recorded = ack.acknowledge(self.path, 333, 444, 101)
        self.assertEqual(recorded, 1)
        old = self.channel.send.await_args.kwargs
        edited = SimpleNamespace(content=old["content"], embeds=old["embeds"],
                                 edit=AsyncMock())
        self.channel.fetch_message = AsyncMock(return_value=edited)
        with patch.object(announcer.raid_sheets_v3, "sync_acknowledgements",
                          return_value=True):
            await announcer.refresh(self.bot, self.path, 1, GUILD_ID)
        kw = edited.edit.await_args_list[0].kwargs
        self.assertIn("All 1 acknowledged", kw["content"])
        self.assertNotIn("<@101>", kw["content"])
        self.assertFalse(kw["allowed_mentions"].everyone)
        self.assertFalse(kw["allowed_mentions"].users)
        self.assertEqual(ack.dirty_announcements(self.path), [])
        self.assertEqual(self.channel.send.await_count, 1)
        self.assertTrue(any(
            ack.ACK_EMOJI in field.value for field in edited.edit.await_args.kwargs["embeds"][0].fields
        ))


if __name__ == "__main__":
    unittest.main()
