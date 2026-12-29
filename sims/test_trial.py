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
                sim_board.store(123, message=456, manual="quick", submitter=1234, score=("Warrior","Big Snore","Protection",550))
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


class RotationRules(unittest.TestCase):
    def test_all_alternate_routes_come_from_the_pinned_presets(self):
        for key, talents, expected in [
            ("sv", "-00530501114-500230230050221051", "sv_weave"),
            ("sv", "3-00510503113-52225303000021004", "sv"),
            ("sv", "53200005001-005005-5002302300500221", "sv_melee"),
            ("sv", "--5", "sv_auto"),
            ("demonology", "011-0305003201220301351-0050055003", "demonology"),
            ("demonology", "011-0005003231220301351-0550005003", "demoShadow"),
            ("arcane", "050205203100311531-525000012001-003", "arcaneFire"),
            ("arcane", "050205223101311531-5500003-003", "arcane"),
            ("fire", "-5550000123011303-2035010311013002", "ffb"),
            ("ret", "05025210221021--0523300121130133", "shock"),
            ("ret", "050050002-503-05233011201301351", "ret"),
        ]:
            with self.subTest(talents=talents):
                self.assertEqual(sim_local.build_key(key, talents), expected)

    def test_override_is_restricted_to_in_class_presets_and_ignores_json(self):
        from sims.smoke import profile, bags
        data = dict(profile, spec="Survival", talents="-00530501114-500230230050221051",
                    rotation="turret", choice="melee", **{"class":"hunter"})
        auto = sim_local.request(data)["baseRequest"]
        self.assertEqual(auto, sim_local.request(data, bags)["baseRequest"])
        self.assertEqual(auto["raid"]["parties"][0]["players"][0]["name"], "sv_weave")
        self.assertEqual(auto["encounter"]["targets"][0]["mobType"], "MobTypeDragonkin")
        manual = sim_local.request(data, choice=" Turret ")["baseRequest"]
        self.assertEqual(manual["raid"]["parties"][0]["players"][0]["name"], "sv")
        for value in ("fire", "../turret", "custom", "arcane fire"):
            with self.assertRaises(sim_local.RotationError):
                sim_local.request(data, choice=value)
        with self.assertRaises(sim_local.RotationError):
            sim_local.request(profile, choice="weave")

    def test_result_names_rotation_and_weapon_changes(self):
        result = dict(dps=500, rotation="Backstab", names={"4":"New Axe"},
                      topRotations=["Sinister Strike"],
                      ranking={"baseline":{"dpsMetrics":{"avg":500}},
                               "topResults":[dict(gear={"items":[{"id":4}]},dpsMetrics={"avg":515})]})
        message, report = sim_local.render(result,[{"id":2}] + [{}]*16)
        for text in (message, report):
            self.assertIn("Backstab", text)
            self.assertIn("Sinister Strike", text)
            self.assertIn(sim_local.VERSION, text)


class UmbrinothGear(unittest.TestCase):
    def setUp(self):
        from sims.smoke import profile
        self.worn = profile["gear"]["items"]
        self.result = dict(encounter="Umbrinoth", iterations=500, hps=828, duration=493, variation=22,
                           rotation="Protection Warrior", death=.52, dtps=688.2, dps=750.3, tps=2336,
                           search=dict(screened=7, bagCount=9, singles=10, combinations=12, failed=0,
                                       names={}, keepShield=True, finalists=[], screenIterations=44))

    def candidate(self, name, death, dtps=670, tps=2300, dps=750):
        items = list(self.worn)
        search = self.result["search"]
        item_id = len(search["finalists"]) + 1
        items[0] = {"id":item_id}
        search["names"][str(item_id)] = name
        search["finalists"].append(dict(items=items, death=death, dtps=dtps, tps=tps, dps=dps))

    def test_survival_first_then_damage_taken_then_threat(self):
        from cogs.umbrinoth import comparison
        self.candidate("Fragile", .62, dtps=400, dps=5000)
        self.candidate("Robust", .34, dtps=690, tps=2000)
        self.candidate("Strong", .34, dtps=690, tps=2400)
        msg, report = comparison(self.result, self.worn)
        self.assertIn("Best tested set · 66.0% survival", msg)
        self.assertIn("+18.0 pp", msg)
        self.assertLess(msg.index("Strong"), msg.index("Robust"))
        self.assertLess(msg.index("Robust"), msg.index("Fragile"))
        self.assertIn("Equipped · 48.0% survival · 260/500 deaths", msg)
        self.assertIn("Top two tied", msg)
        self.assertEqual(report.count("Ranged · "), 4)
        self.assertIn("Head → Strong", report)
        self.assertNotIn("MiB", msg + report)
        self.assertLess(len(msg.encode("utf-16-le")), 7000)

    def test_keep_current_when_alternatives_are_worse(self):
        from cogs.umbrinoth import comparison
        self.candidate("Weaker", .52, dtps=704, tps=6000)
        self.candidate("Same", .52, dtps=688.2, tps=2336)
        msg, _ = comparison(self.result, self.worn)
        self.assertIn("Equipped ranks first", msg)
        self.assertIn("Equipped · 48.0% survival · 260/500 deaths", msg)
        self.assertLess(msg.index("Same"),msg.index("Weaker"))

    def test_bag_validation_and_same_base_request(self):
        from cogs.umbrinoth import request
        from sims.smoke import bags, profile
        data = request(profile, bags)
        self.assertEqual(data.pop("bulkSettings"), bags)
        self.assertEqual(data, request(profile))
        for bad in ({"items":[{"id":1}]*41},{"items":[{"id":-1}]},{"items":"broken"},{}):
            with self.assertRaises((KeyError,ValueError)):
                request(profile,bad)
        with self.assertRaises(ValueError):
            request(dict(profile,spec="fury"),bags)

    def test_no_usable_bags_and_pair_alignment(self):
        from cogs.umbrinoth import comparison, _gear
        msg, report = comparison(self.result,self.worn)
        self.assertIn("No compatible changes",msg)
        self.assertEqual(report,"")
        self.result["search"]["failed"] = 2
        self.assertIn("No alternative set finished", comparison(self.result,self.worn)[0])
        gear = list(self.worn)
        gear[12:14] = [{"id":18466}, gear[12]]
        changes, _ = _gear(gear, self.worn, {"18466":"New Trinket"})
        self.assertEqual(changes, "Trinket 2 → New Trinket")

    def test_damage_ranking_and_time_limited_comparison(self):
        from cogs.umbrinoth import comparison
        self.result.update(byDPS=True, hps=0)
        self.result["search"]["limited"] = True
        self.candidate("Fragile", .62, dps=980)
        self.candidate("Robust", .34, dps=730)
        msg, report = comparison(self.result, self.worn)
        self.assertIn("1. 980.0 DPS · +229.7 DPS", msg)
        self.assertIn("Equipped · 750.3 DPS", msg)
        self.assertIn("500 fights per final set", msg)
        self.assertIn("time limit", report)
        self.assertNotIn("survival", msg)
        self.assertNotIn("HPS", msg)
        self.result.pop("search")
        msg, report = comparison(self.result, self.worn)
        self.assertIn("750.3 DPS · Equipped", msg)
        self.assertFalse(report)

    def test_five_alternatives_in_addition_to_better_equipped(self):
        from cogs.umbrinoth import comparison
        for n in range(5):
            self.candidate("Helm "+str(n), .6+n/100, dps=680-n)
        for damage in (False,True):
            self.result.update(byDPS=damage,hps=0 if damage else 828)
            msg,report = comparison(self.result,self.worn)
            self.assertIn("Equipped ranks first",msg)
            self.assertIn("5 compared",msg)
            self.assertEqual(msg.count("Head → Helm"),5)
            self.assertIn("**5. ",msg)
            self.assertNotIn("**6. ",msg)
            self.assertEqual(report.count("Ranged · "),6)
            self.assertLess(len(msg.encode("utf-16-le")),7200)
