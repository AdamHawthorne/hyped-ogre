import sqlite3
import unittest
from hyped_ogre.features.raids import activity, notifications


class RaidSummaryTests(unittest.TestCase):
    def test_current_responses_and_archive_filter(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE raids(raid_id,title,raid_at,panel_channel_id,panel_message_id,archived_at);
            CREATE TABLE characters(character_id,discord_id,name,is_main,class_name,spec,role);
            CREATE TABLE signups(raid_id,discord_id,character_id,availability,note);
            CREATE TABLE raid_absences(raid_id,discord_id,note);
            INSERT INTO raids VALUES(1,'Hyjal','2026-12-09',10,20,NULL);
            INSERT INTO raids VALUES(2,'Old','2026-11-29',10,21,'done');
            INSERT INTO characters VALUES(1,101,'Main',1,'Warrior','Fury','DPS'),(2,101,'Alt',0,'Warrior','Protection','Tank'),(3,102,'Other',1,'Priest','Holy','Healer'),(4,104,'Quiet Player',1,'Hunter','Survival','DPS');
            INSERT INTO signups VALUES(1,101,2,'Available','Ready'),(1,104,4,'Available','');
            INSERT INTO raid_absences VALUES(1,102,'Working'),(1,103,'Away');
        """)
        con.execute("ALTER TABLE raids ADD default_show_discord INTEGER DEFAULT 1")
        con.execute("ALTER TABLE signups ADD show_on_discord INTEGER")
        raids = activity.summaries(con)
        self.assertEqual(len(raids), 1)
        rows = {r["discord_id"]: r for r in raids[0]["rows"]}
        self.assertEqual(rows[101]["character_name"], "Alt")
        self.assertEqual(rows[102]["character_name"], "Other")
        self.assertIsNone(rows[103]["character_name"])
        self.assertEqual(rows[102]["status"], "Absent")
        view = notifications.summary_view(raids[0])
        content = "\n".join(x.content for c in view.children for x in c.children)
        for value in ("<@101>", "<@102>", "<@103>", "Alt", "Other", "Ready", "Working", "Away"):
            self.assertIn(value, content)
        self.assertIn('Attending (2)', content)
        self.assertIn('Tanks: 1 · Healers: 0 · Melee: 1 · Ranged: 0', content)
        self.assertIn('Sign-up notes (1)', content)
        self.assertNotIn('<@104>', content)
        self.assertNotIn('Quiet Player', content)
        con.execute("UPDATE raids SET default_show_discord=0")
        con.execute("UPDATE signups SET show_on_discord=1 WHERE discord_id=101")
        hidden = activity.summaries(con)[0]
        delta = notifications.changes({str(k): v for k, v in rows.items()}, hidden["rows"])
        self.assertEqual(len(delta), 1)
        self.assertIn("<@104>", delta[0])
        private = notifications.summary_view(hidden, delta)
        blocks = [item.content for container in private.children for item in container.children]
        roster = next(block for block in blocks if block.startswith("### Hidden"))
        self.assertIn("Quiet Player", roster)
        self.assertNotIn("Alt", roster)
        self.assertTrue(any(block.startswith("### Updates") for block in blocks))
        self.assertLessEqual(view.content_length(), 4000)
        self.assertEqual(activity.summary_ids(con), {})
        activity.save_summary(con, 1, 99)
        self.assertEqual(activity.summary_ids(con), {1: 99})
        activity.forget_summary(con, 1)
        self.assertEqual(activity.summary_ids(con), {})
