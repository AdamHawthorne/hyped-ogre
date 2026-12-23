import unittest

from hyped_ogre.features.raids.raider_rank import _legacy, assessment


def raid(i, day, instance="Hyjal (20m)", archived=True):
    return dict(raid_id=i, raid_at=f"2026-12-{day:02}T20:00:00+00:00",
                instance_1=instance, archived_at="done" if archived else None)


def signup(i, member=10):
    return dict(raid_id=i, discord_id=member, availability="Available")


class LegacyRaiderRankTest(unittest.TestCase):
    def test_initial_window_excludes_barrows_and_future(self):
        raids = [raid(4, 9), raid(5, 13), raid(6, 15, "Barrows"),
                 raid(8, 16), raid(9, 20, archived=False)]
        ids, credit = _legacy(raids, [signup(i) for i in (4, 5, 6, 8)], [], [])
        self.assertEqual(ids, ["4", "5", "8"])
        self.assertEqual(assessment(ids, credit, 10), ("eligible", 3, 3))
        self.assertEqual(assessment(ids, credit, 11), ("grace", 0, 3))

    def test_grace_then_demotion_or_recovery(self):
        ids = ["1", "2", "3", "4", "5"]
        credit = {"10": {"1", "2", "3"}, "11": {"2", "3", "5"}}
        self.assertEqual(assessment(ids, credit, 10), ("grace", 2, 4))
        self.assertEqual(assessment(ids, credit, 11), ("eligible", 3, 4))
        self.assertEqual(assessment(["2", "3", "4", "5", "6"], credit, 10),
                         ("demote", 1, 4))

    def test_absence_and_no_show_override_signup_but_attendance_counts(self):
        raids = [raid(4, 9), raid(5, 13), raid(8, 16)]
        ids, credit = _legacy(raids, [signup(4), signup(5)],
                               [dict(raid_id=4, discord_id=10)],
                               [dict(raid_id=5, discord_id=10, status="No-show"),
                                dict(raid_id=8, discord_id=10, status="Late")])
        self.assertEqual(assessment(ids, credit, 10), ("grace", 1, 3))

    def test_no_demotions_before_three_raids(self):
        self.assertEqual(assessment(["1", "2"], {}, 10), ("unknown", 0, 2))
