"""Per-raid role assignments must not change a character's stored main spec."""
import unittest
from unittest.mock import patch

from hyped_ogre.features.raids import sheets_dashboard as sheet


class RaidRoleTest(unittest.TestCase):
    def test_validated_leadership_tag(self):
        for note in ("Shadow DPS available", "[DPS: Holy]", "[DPS: Enhancement]", ""):
            self.assertIsNone(sheet._raid_assignment("Priest", note))

        for note in ("[Tank: Holy]", "[Tank: Retribution]", "Backup [Tank: Protection]"):
            self.assertIsNone(sheet._raid_assignment("Paladin", note))
        self.assertIsNone(sheet._raid_assignment("Mage", "[Tank: Protection]"))
        self.assertEqual(sheet._raid_assignment("Druid", "[tank: feral]"), ("Feral", "Tank"))
        self.assertEqual(sheet._raid_assignment("Druid", "[DPS: Feral]"), ("Feral", "DPS"))

    def test_preview_sync_and_removal(self):
        for klass, main, original_role, spec, role, group in (
            ("Priest", "Holy", "Healer", "Shadow", "DPS", "Ranged"),
            ("Shaman", "Restoration", "Healer", "Enhancement", "DPS", "Melee"),
            ("Paladin", "Retribution", "DPS", "Protection", "Tank", "Tanks"),
        ):
            event = {"raid_id": 12, "instance_1": "Ony", "instance_2": "Hyjal"}
            signup = dict(raid_id=12, character_id=5, discord_id=77, character="Test",
                          class_name=klass, spec=main, role=original_role, availability="Available",
                          submitted_at="now")
            old = [""] * len(sheet.COLUMNS)
            old[1:5] = ["Test", klass, main, original_role]
            old[8:14] = ["Signed", "Selected", "Yes", "🔸", "No", "Yes"]
            old[14] = f"[{role}: {spec}] Raid only"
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
                    self.assertEqual(approved[0][2], "Hyjal 🔸, Ony")
                    self.assertEqual(approved[0][3:], (klass, role, spec))
                    rows = [[]] * 7 + sheet._rows(None, event, {}, rows)
                    index = next(i for i, row in enumerate(rows) if row and row[1] == "Test")
                    self.assertEqual(rows[index - 1][0], group)
                    self.assertEqual(rows[index][3:5], [spec, role])
                rows[index][14] = ""
                reset = sheet._rows(None, event, {}, rows)
                self.assertEqual(next(r[3:5] for r in reset if r[1] == "Test"), [main, original_role])
                self.assertEqual((signup["spec"], signup["role"]), (main, original_role))
