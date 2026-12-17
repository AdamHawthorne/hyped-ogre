"""Regression coverage for Gargul loot imports."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from hyped_ogre.features.raids import loot

HEADER = "dateTime,character,itemID,offspec,id\n"
RAW = HEADER + (
    "2026-12-16,Stay Poor,278426,0,25182368051667915155\n"
    "2026-12-16,Stay Poor,278426,0,36175552011667915155\n"
    "2026-12-16,Row Smorc,278307,1,47810421289070290000\n"
    "2026-12-16,_disenchanted,278450,0,27793478156023649020\n"
)

class LootTests(unittest.IsolatedAsyncioTestCase):
    async def test_distinct_awards_and_same_id_dedupe(self):
        rows = loot.parse(RAW + RAW.splitlines()[1] + "\n")
        self.assertEqual(len(rows), 4)
        self.assertNotEqual(rows[0]["id"], rows[1]["id"])
        with self.assertRaises(ValueError):
            loot.parse(RAW + RAW.splitlines()[1].replace("Stay Poor", "Different") + "\n")

    async def test_grouping_and_compact_render(self):
        with patch.object(loot.items, "catalog", return_value={}):
            rows = loot.enrich("unused", loot.parse(RAW))
        blocks = loot.groups(rows, armory_links=False)
        self.assertEqual(len(blocks), 3)
        self.assertEqual(blocks[0].count("Gloomrunner"), 2)
        self.assertIn("Row Smorc (OS)", "\n".join(blocks))
        self.assertIn("Disenchanted", "\n".join(blocks))
        self.assertIn("view", loot.payload({"title": "Hyjal", "raid_at": "2026-12-16"}, 1, rows))

    async def test_unknown_and_optional_roll(self):
        raw = "dateTime,character,itemID,offspec,id,roll\n2026-12-16,Player,99999,0,2,83\n"
        with patch.object(loot.items, "catalog", return_value={}):
            rows = loot.enrich("unused", loot.parse(raw))
        self.assertEqual(rows[0]["boss"], "Unassigned / unknown source")
        self.assertIn("(83)", loot.groups(rows, armory_links=False)[0])

    async def test_durable_store_and_no_overwrite_after_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "raid.db")
            rows = loot.parse(RAW)
            loot.stage(path, 1, rows, RAW)
            self.assertEqual(loot.load(path, 1), (rows, RAW, None))
            loot.remember(path, 1, 456)
            loot.stage(path, 1, [], "")
            self.assertEqual(loot.load(path, 1), (rows, RAW, "456"))

    async def test_unarchived_raid_never_publishes(self):
        with self.assertRaises(ValueError):
            await loot.publish(None, "unused", {"archived_at": None}, 1, 2)
