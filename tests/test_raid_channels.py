"""Dedicated raid channel lifecycle uses real SQLite and mocked Discord."""
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from cogs import raid_signup as raid
from cogs import raid_schedule as schedule
from hyped_ogre.features.raids import channels

class Text:
    def __init__(self, guild, number, ident, position=0):
        self.guild = guild
        self.id = ident
        self.category_id = channels.CATEGORY_ID
        self.topic = channels.marker(number)
        self.name = "hyjal-16-dec"
        self.position = position
        self.edit = AsyncMock()
        self.delete = AsyncMock()

class Category:
    def __init__(self, guild):
        self.guild = guild
        self.id = channels.CATEGORY_ID

class RaidChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "raid.db")
        raid.create_schema(self.path)
        schedule.ensure_raid_fields(self.path)
        schedule.save_raid(self.path, 1, "2026-12-16 20:00", "Hyjal (20m)", custom_title="Progression")
        schedule.save_raid(self.path, 2, "2026-12-20 20:00", "Hyjal (20m)")
        schedule.record_panel(self.path, 1, 100, 101)
        schedule.record_panel(self.path, 2, 100, 102)

    def test_names_and_picker_title_and_bounded_migration(self):
        events = channels.all_events(self.path)
        self.assertEqual(channels.channel_name(events[0]), "hyjal-wednesday-16-dec")
        self.assertEqual(channels.channel_name(events[1]), "hyjal-sunday-20-dec")
        self.assertIn("Progression", channels.raid_picker_label(events[0]))
        self.assertIn("Wed 16 Dec", channels.raid_picker_label(events[0]))
        now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        self.assertEqual([e["raid_id"] for e in channels.migration_candidates(events, now)], [1, 2])
        self.assertEqual(channels.migration_candidates([{**events[0], "archived_at":"done"}], now), [])
        self.assertEqual(channels.migration_candidates([{**events[0], "dedicated_migrated":1}], now), [])
        self.assertEqual(channels.migration_candidates(events, datetime(2026,12,21,tzinfo=timezone.utc)), [])
        legacy = {**events[0], "instance_1":"Ony (40m)", "instance_2":"Hyjal (20m)",
                  "panel_message_id":None, "signup_open":0, "roster_published":1}
        self.assertEqual(channels.migration_candidates([legacy], now), [legacy])
        self.assertEqual(channels.migration_candidates([legacy, {**legacy, "raid_id":9}], now), [])

    def test_combined_name_uses_selected_instances_and_uk_day(self):
        event = {"raid_id": 3, "raid_at": "2027-06-30T23:30:00+00:00",
                 "instance_1": "Ony (40m)", "instance_2": "Hyjal (20m)"}
        self.assertEqual(channels.channel_name(event), "ony-hyj-thursday-1-jul")
        self.assertTrue(channels.raid_picker_label(event).startswith("Ony + Hyjal · Thu 1 Jul"))
        third = dict(event, instance_1="Barrows (10m)", instance_3="Onyxia")
        self.assertEqual(channels.channel_name(third), "ony-hyj-barrows-thursday-1-jul")
        single = dict(event, instance_2=None, custom_title="Hyjal next week")
        self.assertEqual(channels.channel_name(single), "ony-thursday-1-jul")
        self.assertNotIn("Ony + Hyjal", schedule.raid_panel_intro(single))

    def test_draft_uses_full_weekday_and_date_for_other_raids(self):
        draft = {"day": "2026-12-21", "instance_1": "Barrows (10m)"}
        self.assertEqual(channels.channel_name(draft), "barrows-monday-21-dec")
        self.assertEqual(channels.channel_name(dict(draft, instance_2="Hyjal (20m)")),
                         "barrows-hyjal-monday-21-dec")

    async def test_maintenance_renames_current_channels_in_place_once(self):
        guild = SimpleNamespace(id=77, create_text_channel=AsyncMock())
        one, two, other = Text(guild, 1, 201), Text(guild, 2, 202, 1), Text(guild, 3, 203, 2)
        two.name = "ony-hyj-dec-20"
        guild.fetch_channels = AsyncMock(return_value=[Category(guild), one, two, other])
        with schedule.database(self.path) as db:
            db.execute("UPDATE raids SET dedicated_channel_id=200+raid_id, "
                       "panel_channel_id=200+raid_id, dedicated_migrated=1")
            db.execute("UPDATE raids SET instance_2='Ony (40m)', signup_open=0, "
                       "roster_published=1 WHERE raid_id=2")
        before = channels.all_events(self.path)
        with patch.object(channels.discord, "TextChannel", Text), \
             patch.object(channels.discord, "CategoryChannel", Category), \
             patch.object(channels, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 15, tzinfo=timezone.utc)
            await channels.maintain(None, guild, self.path)
            for ch, name in ((one, "hyjal-wednesday-16-dec"), (two, "ony-hyj-sunday-20-dec")):
                self.assertEqual(ch.edit.await_args.kwargs["name"], name)
                ch.name = name
            await channels.maintain(None, guild, self.path)
            one.edit.assert_awaited_once()
            two.edit.assert_awaited_once()
            other.edit.assert_not_awaited()
            guild.create_text_channel.assert_not_awaited()
        self.assertEqual(channels.all_events(self.path), before)

    async def test_create_combined_channel(self):
        event = schedule.save_raid(self.path, 3, "2026-12-20 20:00", "Ony (40m)", "Hyjal (20m)")
        guild = SimpleNamespace(id=77, me=object())
        category = Category(guild)
        category.permissions_for = lambda _: SimpleNamespace(manage_channels=True)
        guild.fetch_channels = AsyncMock(return_value=[category])
        guild.create_text_channel = AsyncMock(return_value=Text(guild, 3, 203))
        with patch.object(channels.discord, "CategoryChannel", Category):
            await channels.ensure_channel(guild, self.path, event)
        self.assertEqual(guild.create_text_channel.await_args.args[0], "ony-hyj-sunday-20-dec")
        self.assertEqual(schedule.read_raid(self.path, 3)["dedicated_channel_id"], 203)

    async def test_combined_update_keeps_existing_channel_and_signup_message(self):
        guild = SimpleNamespace(id=77, me=object(), create_text_channel=AsyncMock())
        ch = Text(guild, 1, 201)
        ch.edit, ch.send = AsyncMock(), AsyncMock()
        ch.permissions_for = lambda _: SimpleNamespace(
            view_channel=True, send_messages=True, read_message_history=True)
        author = SimpleNamespace(id=42)
        message = SimpleNamespace(id=101, author=author, edit=AsyncMock())
        ch.fetch_message = AsyncMock(return_value=message)
        guild.fetch_channels = AsyncMock(return_value=[Category(guild), ch])
        cog = SimpleNamespace(bot=SimpleNamespace(user=author), make_panel=schedule.RaidEventPanel)
        with schedule.database(self.path) as db:
            db.execute("UPDATE raids SET dedicated_channel_id=201, panel_channel_id=201 WHERE raid_id=1")
        event = schedule.save_raid(self.path, 1, "2026-12-16 20:00", "Hyjal (20m)", "Ony (40m)")
        with patch.object(channels.discord, "TextChannel", Text), patch.object(channels.discord, "CategoryChannel", Category):
            await channels.publish(cog, guild, self.path, event, ping_role_ids=[123])
        self.assertEqual(ch.edit.await_args.kwargs["name"], "ony-hyj-wednesday-16-dec")
        guild.create_text_channel.assert_not_awaited()
        ch.fetch_message.assert_awaited_once_with(101)
        message.edit.assert_awaited_once()
        ch.send.assert_not_awaited()
        self.assertEqual(schedule.read_raid(self.path, 1)["panel_message_id"], 101)

    async def test_delete_only_owned_channel_after_completion_marker(self):
        guild = SimpleNamespace(id=77)
        ch = Text(guild, 1, 200)
        guild.fetch_channels = AsyncMock(return_value=[ch])
        with schedule.database(self.path) as db:
            db.execute("UPDATE raids SET dedicated_channel_id=200,panel_channel_id=200 WHERE raid_id=1")
        with patch.object(channels.discord, "TextChannel", Text):
            await channels.delete_completed(guild, self.path, 1)
            ch.delete.assert_not_awaited()
            with schedule.database(self.path) as db:
                db.execute("UPDATE raids SET archived_at='done' WHERE raid_id=1")
            channels.mark_completed(self.path, 1)
            ch.topic = "not Ogre owned"
            with self.assertRaises(ValueError):
                await channels.delete_completed(guild, self.path, 1)
            ch.delete.assert_not_awaited()
            ch.topic = channels.marker(1)
            await channels.delete_completed(guild, self.path, 1)
        ch.delete.assert_awaited_once()
        row = schedule.read_raid(self.path, 1)
        self.assertEqual(row["archived_at"], "done")
        self.assertIsNone(row["panel_channel_id"])
        self.assertEqual(schedule.read_raid(self.path, 2)["panel_channel_id"], 100)

    async def test_sort_positions_and_leave_nonraid_channel(self):
        guild = SimpleNamespace(id=77, _state=SimpleNamespace(http=SimpleNamespace(bulk_channel_update=AsyncMock())))
        one, two, other = Text(guild, 1, 201, 2), Text(guild, 2, 202, 1), Text(guild, 99, 203, 0)
        guild.fetch_channels = AsyncMock(return_value=[Category(guild), one, two, other])
        with schedule.database(self.path) as db:
            db.execute("UPDATE raids SET dedicated_channel_id=201 WHERE raid_id=1")
            db.execute("UPDATE raids SET dedicated_channel_id=202 WHERE raid_id=2")
        # Both raids are upcoming at this fixed reference time, independent of CI date.
        with patch.object(channels.discord, "TextChannel", Text), patch.object(channels.discord, "CategoryChannel", Category), patch.object(channels, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 15, tzinfo=timezone.utc)
            await channels.order_channels(guild, self.path)
        self.assertEqual(guild._state.http.bulk_channel_update.await_args.args[1],
                         [{"id":201,"position":0},{"id":202,"position":1},{"id":203,"position":2}])

    def test_upcoming_raid_precedes_uncompleted_past_raid(self):
        events = [{**e, "dedicated_channel_id": e["raid_id"] + 200}
                  for e in channels.all_events(self.path)]
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        self.assertEqual([e["raid_id"] for e in channels.ordered_events(events, now)], [2, 1])

    async def test_reuse_marked_channel_instead_of_duplicate(self):
        guild = SimpleNamespace(id=77, create_text_channel=AsyncMock())
        ch = Text(guild, 1, 201)
        guild.fetch_channels = AsyncMock(return_value=[Category(guild), ch])
        with patch.object(channels.discord, "TextChannel", Text), patch.object(channels.discord, "CategoryChannel", Category):
            result = await channels.ensure_channel(guild, self.path, schedule.read_raid(self.path, 1))
        self.assertIs(result, ch)
        guild.create_text_channel.assert_not_awaited()
        self.assertEqual(schedule.read_raid(self.path, 1)["dedicated_channel_id"], 201)
