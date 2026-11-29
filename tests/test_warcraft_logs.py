"""Regression tests for the Hyped Warcraft Logs report summariser."""
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from hyped_ogre.features.raids import logs


CODE = "7Rc3HPCWGYy1z4tT"
URL = f"https://classic.warcraftlogs.com/reports/{CODE}"


def report():
    return {
        "code": CODE, "title": "Hyped Hyjal", "zone": {"name": "Hyjal Summit"},
        "startTime": 1795982400000, "endTime": 1795993200000,
        "fights": [
            {"id": 1, "encounterID": 0, "name": "Trash",
             "startTime": 0, "endTime": 99999, "kill": False},
            {"id": 2, "encounterID": 100, "name": "First",
             "startTime": 600000, "endTime": 780000, "kill": True},
            {"id": 3, "encounterID": 200, "name": "Second",
             "startTime": 900000, "endTime": 1080000,
             "kill": False, "bossPercentage": 16.7},
            {"id": 4, "encounterID": 200, "name": "Second",
             "startTime": 1200000, "endTime": 1500000,
             "kill": True, "bossPercentage": 0},
            {"id": 5, "encounterID": 300, "name": "Third",
             "startTime": 1600000, "endTime": 1800000,
             "inProgress": True, "kill": False},
        ]
    }


class WarcraftLogsMetricsTests(unittest.TestCase):
    def test_url_parsing_accepts_classic_and_removes_report_fragment(self):
        self.assertEqual(
            logs.parse_report_url(URL + "#fight=3"),
            ("classic.warcraftlogs.com", CODE, URL),
        )

    def test_url_rejects_unsafe_hosts_and_non_reports(self):
        for value in (
            "https://warcraftlogs.com.evil.test/reports/" + CODE,
            "http://classic.warcraftlogs.com/reports/" + CODE,
            "https://user@classic.warcraftlogs.com/reports/" + CODE,
            "https://classic.warcraftlogs.com:9999/reports/" + CODE,
            "https://classic.warcraftlogs.com/redirect?url=" + CODE,
            "https://classic.warcraftlogs.com/reports/short",
        ):
            with self.subTest(value=value), self.assertRaises(logs.WCLReportError):
                logs.parse_report_url(value)

    def test_only_completed_boss_fights_count(self):
        original = report()
        item = logs.summarize_report(original, URL)
        self.assertEqual(item["pulls"], 3)
        self.assertEqual(item["kills"], 2)
        self.assertEqual(item["wipes"], 1)
        self.assertEqual(item["combat_ms"], 660000)
        self.assertEqual(item["raid_span_ms"], 900000)
        self.assertEqual(item["first_pull_ms"], original["startTime"] + 600000)
        self.assertEqual(item["last_pull_ms"], original["startTime"] + 1500000)
        self.assertEqual(item["zone"], "Hyjal Summit")
        self.assertIn("2 pulls", logs.boss_details(item))
        self.assertEqual(item["bosses"][1]["best_remaining"], 16.7)

    def test_unique_kill_count_even_if_relogged_boss(self):
        original = report()
        original["fights"].append({
            "id": 6, "encounterID": 100, "name": "First",
            "startTime": 2000000, "endTime": 2100000, "kill": True,
        })
        result = logs.summarize_report(original, URL)
        self.assertEqual(result["kills"], 2)
        self.assertEqual(result["pulls"], 4)
        self.assertEqual(result["wipes"], 1)

    def test_no_bosses_uses_unknown_pull_times(self):
        original = report()
        original["fights"] = [original["fights"][0]]
        result = logs.summarize_report(original, URL)
        self.assertEqual(result["pulls"], 0)
        self.assertIsNone(result["first_pull_ms"])
        self.assertIsNone(result["last_pull_ms"])
        self.assertIsNone(result["raid_span_ms"])
        self.assertEqual(logs.local_clock(None), "—")
        self.assertIn("No completed", logs.boss_details(result))

    def test_durations_and_uk_clock(self):
        self.assertEqual(logs.duration(3600000 + 3 * 60000), "1h 03m")
        self.assertEqual(logs.duration(59 * 60000), "59m")
        self.assertEqual(logs.duration(None), "—")
        instant = datetime(2026, 11, 29, 20, 8, tzinfo=ZoneInfo("Europe/London"))
        self.assertEqual(logs.local_clock(int(instant.timestamp() * 1000)), "20:08")

    def test_broken_metadata_rejected(self):
        with self.assertRaises(logs.WCLReportError):
            logs.summarize_report({"code": CODE, "startTime": 5, "endTime": 4}, URL)


if __name__ == "__main__":
    unittest.main()
