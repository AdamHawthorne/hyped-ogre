import asyncio
import unittest
from unittest.mock import patch

from cogs import sim_local


class LocalTrial(unittest.TestCase):
    def test_limits(self):
        with patch.object(sim_local, "memory", return_value=90):
            with patch("asyncio.create_subprocess_exec") as create:
                self.assertIn("Skipped", asyncio.run(sim_local.run({}))["error"])
                create.assert_not_called()

    def test_gear(self):
        with self.assertRaises(ValueError):
            sim_local.items({"items": [{"id": 1}] * 41})
        with self.assertRaises(ValueError):
            sim_local.items({"items": [{"id": 1}]}, True)
        item = {"id": 19321, "enchant": 1704}
        self.assertEqual(sim_local.items({"items": [item]}), [item])


class PrivateTrial(unittest.TestCase):
    def test_resize_preserves_config(self):
        from scripts.fly_production_once import trial_config
        original = {"guest": {"cpu_kind": "shared", "cpus": 1, "memory_mb": 256},
                    "env": {"DB_PATH": "/data/bot.db"}, "mounts": [{"volume": "original"}]}
        target = trial_config(original)
        self.assertEqual(target["guest"]["memory_mb"], 512)
        self.assertEqual(target["env"].pop("SIM_CHANNEL_ID"), "1564594901746716713")
        with self.assertRaises(ValueError):
            trial_config(target)
        target["guest"]["memory_mb"] = 256
        self.assertEqual(original, target)

    def test_named_sets_and_empty_offhand(self):
        from cogs.sim_local import render
        old = [{"id": 10123}] * 17
        gear = list(old)
        gear[14:16] = [{"id": 12345}, {}]
        row = {"dpsMetrics": {"avg": 212}, "gear": {"items": gear}}
        result = {"names": {"10123": "Old", "12345": "New Axe"}, "usage": "test",
                  "ranking": {"baseline": {"dpsMetrics": {"avg": 200}}, "topResults": [row]}}
        message, report = render(result, old)
        self.assertIn("Main hand → New Axe", message)
        self.assertIn("Off hand → Empty", message)
        self.assertNotIn("12345", message + report)
        self.assertIn("+12.0", message)
