"""Per-raid DPS assignments must not change a character's stored main spec."""
import unittest
from unittest.mock import patch

from hyped_ogre.features.raids import sheets_dashboard as sheet


class RaidDpsTest(unittest.TestCase):
    def test_validated_leadership_tag(self):
        for note in ("Shadow DPS available", "[DPS: Holy]", "[DPS: Enhancement]", ""):
            self.assertIsNone(sheet._raid_dps_spec("Priest", note))

    def test_preview_sync_and_removal(self):
        for klass, main, spec, group in (
            ("Priest", "Holy", "Shadow", "Ranged"),
            ("Shaman", "Restoration", "Enhancement", "Melee"),
        ):
            event = {"raid_id": 12, "instance_1": "Barrows"}
            signup = dict(raid_id=12, character_id=5, discord_id=77, character="Test",
                          class_name=klass, spec=main, role="Healer", availability="Available",
                          submitted_at="now")
            old = [""] * len(sheet.COLUMNS)
            old[1:5] = ["Test", klass, main, "Healer"]
            old[8:13] = ["Signed", "Selected", "Yes", "No", "🔸"]
            old[14] = f"[DPS: {spec}] Raid only"
            old[16:18] = ["77", "5"]
            rows = [[]] * 7 + [old]
            with (
                patch.object(sheet.raid_sheets, "_raid_snapshot", return_value=([], [], [signup], [], [])),
                patch.object(sheet.wowsims_gear, "latest_profiles", return_value=[]),
                patch.object(sheet.raid_history, "history_for_raid", return_value={}),
                patch.object(sheet.forever_item_data, "cached_catalog", return_value={}),
                patch.object(sheet, "_acknowledged_members", return_value=set()),
            ):
                for _ in range(2):
                    approved = sheet._approved(rows, event, include_details=True)
                    self.assertEqual(approved[0][3:], (klass, "DPS", spec))
                    rows = [[]] * 7 + sheet._rows(None, event, {}, rows)
                    index = next(i for i, row in enumerate(rows) if row and row[1] == "Test")
                    self.assertEqual(rows[index - 1][0], group)
                    self.assertEqual(rows[index][3:5], [spec, "DPS"])
                rows[index][14] = ""
                reset = sheet._rows(None, event, {}, rows)
                self.assertEqual(next(r[3:5] for r in reset if r[1] == "Test"), [main, "Healer"])
                self.assertEqual(signup["role"], "Healer")
