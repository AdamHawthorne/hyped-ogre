import json
import unittest

from hyped_ogre.features.raids import loot, schedule


class SplitRaidTests(unittest.TestCase):
    def test_split_times_are_scoped(self):
        event = dict(raid_id=13, raid_at="2026-12-28T21:00:00+00:00", instance_1="Barrows (10m)")
        self.assertIn("Blue · 20:00 UK", schedule.roster_when(event))
        self.assertIn("Orange · 21:00 UK", schedule.roster_when(event))
        self.assertFalse(schedule.barrows_times(dict(event, raid_id=99)))

    def test_two_exports_with_local_ids(self):
        a = "datetime,character,itemid,offspec,id\nnow,Alice,123,0,7"
        b = a.replace("Alice", "Bob")
        rows, raw = loot.parse_exports([a, b])
        self.assertEqual(json.loads(raw)["exports"], [a, b])
        self.assertEqual([r["id"] for r in rows], ["1:7", "2:7"])
        self.assertEqual(loot.corrected_rows(rows, raw), rows)
        self.assertEqual(loot.parse_exports([a]), (loot.parse(a), a))
        for bad in [a, "bad csv"]:
            with self.assertRaises(ValueError):
                loot.parse_exports([a, bad])
