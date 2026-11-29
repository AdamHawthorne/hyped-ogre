"""Construct the Logs Components V2 layout without credentials or Discord login."""
import unittest

from hyped_ogre.features.raids.logs_extension import LogsPanel, panel_text


class LogsPanelLayoutTests(unittest.TestCase):
    def test_unlinked_board_is_a_valid_v2_view(self):
        view = LogsPanel(object())
        self.assertGreater(view.total_children_count, 0)
        self.assertLess(view.total_children_count, 40)
        self.assertIn("<Hyped> Logs", panel_text(None, None))

    def test_linked_board_is_valid_before_api_configuration(self):
        url = "https://classic.warcraftlogs.com/reports/7Rc3HPCWGYy1z4tT"
        view = LogsPanel(object(), raid_id=7, report_url=url, error="not set")
        self.assertLess(view.total_children_count, 40)
        self.assertIn("Raid #7", panel_text(7, None, "not set"))

    def test_metrics_are_rendered_from_snapshot(self):
        summary = {
            "zone": "Hyjal Summit",
            "report_start_ms": 1795982400000,
            "first_pull_ms": 1795983000000,
            "last_pull_ms": 1795992000000,
            "kills": 5,
            "pulls": 17,
            "wipes": 12,
            "combat_ms": 6840000,
            "raid_span_ms": 9000000,
            "latest_fight": {"name": "Archimonde", "kill": True},
        }
        text = panel_text(8, summary)
        self.assertIn("17 (12 wipes)", text)
        self.assertIn("Boss kills:** 5", text)
        self.assertIn("Last pull ended:", text)
        self.assertIn("Archimonde", text)
        view = LogsPanel(object(), raid_id=8, summary=summary)
        self.assertLess(view.total_children_count, 40)


if __name__ == "__main__":
    unittest.main()
