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

    def test_comparisons_use_final_baseline_and_preserve_top_five(self):
        old = [{"id": 1}] * 17
        rows = [{"dpsMetrics": {"avg": x}, "gear": {"items": [{"id": 2}] + old[1:]}}
                for x in range(206, 211)]
        result = {"names": {"1":"Old", "2":"New"}, "usage":"304 MiB available before · peak sample 78 MiB · 4.8s", "dps":201,
                  "screened":15, "bagCount":16, "singles":19, "combinations":26,
                  "ranking": {"baseline": {"dpsMetrics":{"avg":200}}, "topResults":rows}}
        message, report = sim_local.render(result, old)
        self.assertIn("201.0 DPS · Equipped", message)
        self.assertNotIn("MiB", message + report)
        self.assertIn("2,000 iterations each vs equipped 200.0", report)
        self.assertIn("15/16", report)
        self.assertIn("19 swaps + 26 combinations", report)
        self.assertIn("1. 210.0 DPS** · +10.0 · +5.00%", message)
        self.assertIn("5. 206.0 DPS (+6.0 · +3.00%)", report)
        self.assertLessEqual(len(message), 4096)

    def test_new_scores_do_not_mix_with_old_rules(self):
        import tempfile
        from cogs import sim_board
        with tempfile.TemporaryDirectory() as path, patch.dict("os.environ", DB_PATH=path+"/bot.db"):
            with patch.object(sim_board, "RULES", "Patchwerk · v1.0.161 · 1"):
                sim_board.store(123, message=456, score=("Warrior","Big Snore","Protection",550))
            self.assertEqual(sim_board.store(123), (456, []))
            self.assertIn("3,000", sim_local.render({"dps":540, "usage":"test"}, [])[0])

    def test_school_elixirs_cover_all_presets_without_changing_food(self):
        for specs in sim_local.PROFILES.values():
            for key in specs.values():
                with self.subTest(key=key):
                    setup = sim_local.consumes(key)
                    caster = key in sim_local.CASTERS
                    self.assertEqual(setup["foodId"], 13933 if caster else 20452)
                    existing = [13454, 250341] if caster else [13452]
                    self.assertEqual(setup["elixirIds"], [*existing, 250343, 6373])
