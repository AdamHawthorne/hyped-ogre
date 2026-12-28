import sqlite3
import unittest

from hyped_ogre.features.characters import membership


class GuildSignupTest(unittest.TestCase):
    def test_guest_join_failure_and_departure(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE characters(character_id,discord_id,name,is_main,roster_visible);
            INSERT INTO characters VALUES(1,2,'Big Snore',1,0);
            CREATE TABLE character_board_overrides(character_id,hidden);
            INSERT INTO character_board_overrides VALUES(1,1);
        """)
        membership.initialise(con)

        def status():
            return con.execute("SELECT roster_visible,hidden FROM characters "
                               "CROSS JOIN character_board_overrides").fetchone()

        self.assertTrue(membership.queue_signup(con, 2, 1))
        membership.reconcile(con, 1, "Big Snore", "Other")
        self.assertEqual(status(), (0, 1))
        membership.queue_signup(con, 2, 1)
        membership.reconcile(con, 1, "Big Snore", "HYPED")
        self.assertEqual(status(), (1, 0))
        membership.reconcile(con, 1, "Big Snore", None)
        self.assertEqual(status(), (1, 0))
        membership.reconcile(con, 1, "Big Snore", "")
        self.assertEqual(status(), (0, 0))
