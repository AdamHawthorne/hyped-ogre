"""New-target recipe announcements are sourced, private-safe and idempotent."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from hyped_ogre.features.characters import (
    craft_target_alerts, craft_wanted, crafting,
    professions_channel as board,
)


class TargetAlertsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = str(Path(temporary.name) / "craft.db")
        with closing(sqlite3.connect(self.path)) as con, con:
            con.executescript("""
                CREATE TABLE characters (
                    character_id INTEGER PRIMARY KEY,
                    discord_id INTEGER,
                    name TEXT,
                    roster_visible INTEGER);
                CREATE TABLE character_board_overrides (
                    character_id INTEGER PRIMARY KEY,
                    hidden INTEGER);
            """)
            con.execute(
                "INSERT INTO characters VALUES (1,100,'Guild Alchemist',1)"
            )
        crafting.initialise(self.path)
        crafting.save_catalog(self.path, [
            {"id": 91200, "name": "Flask of the Titans",
             "profession": "Alchemy"},
            {"id": 91201, "name": "Flask of Supreme Power",
             "profession": "Alchemy"},
        ])

    def profile(self, recipe_ids=()):
        return {
            "primaries": [{
                "profession": {"name": "Alchemy"},
                "tiers": [{
                    "skill_points": 300,
                    "known_recipes": [
                        {"id": recipe, "name": (
                            "Flask of the Titans" if recipe == 91200
                            else "Flask of Supreme Power"
                        )}
                        for recipe in recipe_ids
                    ],
                }],
            }],
            "secondaries": [],
        }

    def targeted(self):
        return craft_wanted.top_ten(self.path, 20)["recipes"]

    def test_newly_learned_target_queues_once_and_survives_list_removal(self):
        before = self.targeted()
        self.assertEqual(before[0]["recipe_ids"], (91200,))
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, before, now=1000
        ), [])
        self.assertTrue(crafting.save_profile(
            self.path, 1, self.profile(), observed_at=1050
        ))
        self.assertTrue(crafting.save_profile(
            self.path, 1, self.profile((91200,)), observed_at=1100
        ))
        after = self.targeted()
        self.assertNotIn("Flask of the Titans", [r["name"] for r in after])
        found = craft_target_alerts.sync_targets(
            self.path, after, now=1200
        )
        self.assertEqual(len(found), 1)
        event = found[0]
        self.assertEqual(event["character_name"], "Guild Alchemist")
        self.assertEqual(event["recipe_name"], "Flask of the Titans")
        self.assertEqual(event["recipe_id"], 91200)
        # If Discord is unavailable, retry the saved pending alert.
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, after, now=1300
        ), found)
        self.assertTrue(craft_target_alerts.mark_announced(
            self.path, character_id=event["character_id"],
            profession=event["profession"], recipe_id=event["recipe_id"],
            announced_at=1350,
        ))
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, after, now=1400
        ), [])
        self.assertFalse(craft_target_alerts.mark_announced(
            self.path, character_id=event["character_id"],
            profession=event["profession"], recipe_id=event["recipe_id"],
            announced_at=1450,
        ))

    def test_first_profile_import_is_not_a_new_recipe_alert(self):
        original = self.targeted()
        craft_target_alerts.sync_targets(self.path, original, now=1000)
        crafting.save_profile(self.path, 1, self.profile((91200,)),
                              observed_at=1100)
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, self.targeted(), now=1200
        ), [])

    def test_preexisting_discoveries_do_not_trigger_on_first_deployment(self):
        crafting.save_profile(self.path, 1, self.profile(),
                              observed_at=1000)
        crafting.save_profile(self.path, 1, self.profile((91200,)),
                              observed_at=1100)
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, self.targeted(), now=1200
        ), [])

    def test_hidden_member_is_never_announced(self):
        wanted = self.targeted()
        craft_target_alerts.sync_targets(self.path, wanted, now=1000)
        crafting.save_profile(self.path, 1, self.profile(),
                              observed_at=1050)
        crafting.save_profile(self.path, 1, self.profile((91200,)),
                              observed_at=1100)
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute("INSERT INTO character_board_overrides VALUES (1,1)")
        self.assertEqual(craft_target_alerts.sync_targets(
            self.path, self.targeted(), now=1200
        ), [])

    def test_unregistered_guild_crafter_can_trigger_notice(self):
        crafting.guild_roster(self.path, [{
            "id": 900, "slug": "guild-alchemist",
            "name": "Guild Alchemist", "level": 60, "rank": 3,
        }], observed_at=900)
        watch = self.targeted()
        craft_target_alerts.sync_targets(self.path, watch, now=1000)
        crafting.save_profile(self.path, -900, self.profile(),
                              observed_at=1050)
        crafting.save_profile(self.path, -900, self.profile((91200,)),
                              observed_at=1100)
        events = craft_target_alerts.sync_targets(
            self.path, self.targeted(), now=1200
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["character_name"], "Guild Alchemist")


class TargetAnnouncementMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_is_ogre_voice_with_wowhead_and_no_mentions(self):
        event = {
            "character_id": 1,
            "profession": "Alchemy",
            "recipe_id": 91200,
            "character_name": "Guild Alchemist",
            "recipe_name": "Flask of the Titans",
            "detected_at": 1100,
        }
        text = board.format_target_announcement(event)
        self.assertEqual(
            text,
            "**Guild Alchemist** has learned **Flask of the Titans**. Nice work! "
            "[Wowhead](<https://www.wowhead.com/forever/search?q=Flask%20of%20the%20Titans>)",
        )
        self.assertNotIn("<@", text)

        cog = board.ProfessionBoard(MagicMock())
        channel = SimpleNamespace(
            id=12345, name=board.CHANNEL_NAME, send=AsyncMock(),
        )
        with patch.object(
            board.craft_target_alerts, "sync_targets",
            return_value=[event]
        ) as sync, patch.object(
            board.craft_target_alerts, "mark_announced", return_value=True
        ) as marked:
            result = await cog.announce_target_learnings(
                channel, [{"recipe_ids": (91200,)}]
            )
        self.assertEqual(result, 1)
        sync.assert_called_once()
        marked.assert_called_once()
        self.assertEqual(channel.send.call_count, 1)
        self.assertEqual(
            channel.send.call_args.kwargs["allowed_mentions"].to_dict(),
            discord.AllowedMentions.none().to_dict(),
        )

    async def test_discord_failure_does_not_mark_alert_sent(self):
        event = {
            "character_id": 1, "profession": "Alchemy", "recipe_id": 91200,
            "character_name": "Guild Alchemist",
            "recipe_name": "Flask of the Titans",
        }
        cog = board.ProfessionBoard(MagicMock())
        channel = SimpleNamespace(
            id=12345, name=board.CHANNEL_NAME,
            send=AsyncMock(side_effect=discord.HTTPException(
                MagicMock(status=429, reason="Rate limited"), "Quota"
            )),
        )
        with patch.object(
            board.craft_target_alerts, "sync_targets",
            return_value=[event],
        ), patch.object(
            board.craft_target_alerts, "mark_announced"
        ) as marked:
            self.assertEqual(
                await cog.announce_target_learnings(
                    channel, [{"recipe_ids": (91200,)}]
                ), 0
            )
        marked.assert_not_called()

    async def test_never_announces_in_private_test_channel(self):
        cog = board.ProfessionBoard(MagicMock())
        channel = SimpleNamespace(
            id=board.raid.TEST_CHANNEL_ID, name=board.CHANNEL_NAME,
            send=AsyncMock(),
        )
        with patch.object(
            board.craft_target_alerts, "sync_targets"
        ) as sync:
            self.assertEqual(await cog.announce_target_learnings(
                channel, []
            ), 0)
        sync.assert_not_called()
        channel.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
