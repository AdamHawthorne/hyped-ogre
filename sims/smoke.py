from cogs.sim_local import request, render, run
import asyncio, sys
import json
import subprocess, time, resource
def gear(pairs):
    return {"items":[dict(id=i, **({"enchant":e} if e else {})) for i,e in pairs]}
profile=dict(name="Big Snore",flavor="forever",race="Tauren",level=60,spec="protection",talents="03-05050105-050530120301021351",professions=[dict(level=300,name=n) for n in ("Blacksmithing","Engineering")],gear=gear([(280910,1503),(278933,856),(280909,2483),(272415,7667),(280902,8719),(12936,1886),(279493,8719),(272403,0),(278920,8719),(226857,8719),(275975,0),(19325,0),(272437,0),(19287,0),(18348,1900),(278992,1704),(19107,0)]))
profile["class"]="warrior"
bags=gear([(18323,0),(19022,0),(19321,1704),(278315,1503),(12640,1506),(226863,927),(226865,8214),(226861,8719),(272414,7667),(18404,904),(16309,0),(18466,0),(13209,0),(13952,1900),(13003,0),(14803,0)])
quick=request(profile)
top=request(profile,bags)
assert top.pop("bulkSettings")==bags and top==quick
assert quick["baseRequest"]["raid"]["parties"][0]["players"][0]["equipment"]==profile["gear"]

async def benchmark(live=False):
    for payload in (quick, request(profile, bags)):
        start = time.monotonic()
        if live:
            result = await run(payload)
            if "error" in result:
                raise RuntimeError("Live trial skipped or stopped")
        else:
            result = json.loads(subprocess.check_output(
                ["/engine"], input=json.dumps(payload).encode(), timeout=60,
                env={"GOMAXPROCS": "1", "GOMEMLIMIT": "64MiB"}))
            result["usage"] = f"{time.monotonic()-start:.2f}s"
        message, report = render(result, profile["gear"]["items"])
        assert len(message) <= 4096
        assert result["iterations"] == 3000 and "3,000" in message + report
        if "bulkSettings" in payload:
            assert abs(result["dps"] - equipped_dps) < 0.001, "bagged items changed equipped score"
            rows = result["ranking"]["topResults"]
            assert len(rows) == 5 and "Unknown item" not in report
            assert all(row["dpsMetrics"]["avg"] > 0 for row in rows)
            assert result["comparisonIterations"] == 2000 and result["screenIterations"] == 125
            assert result["bagCount"] == 16 and result["screened"] > 10
            assert result["singles"] >= result["screened"] and 0 < result["combinations"] <= 32
            assert "2,000" in message and "%" in message
            values = [row["dpsMetrics"]["avg"] for row in rows]
            assert values == sorted(values, reverse=True)
            available = {x["id"]: x.get("enchant", 0) for x in bags["items"] + profile["gear"]["items"]}
            for row in rows:
                for item in row["gear"]["items"]:
                    if item.get("id"):
                        assert item.get("enchant", 0) == available[item["id"]], item
            assert not any(str(item["id"]) in report for item in bags["items"])
            score = rows[0]["dpsMetrics"]["avg"]
            if not live:
                reverse = request(profile, {"items": bags["items"][::-1]})
                again = json.loads(subprocess.check_output(
                    ["/engine"], input=json.dumps(reverse).encode(), timeout=60,
                    env={"GOMAXPROCS":"1", "GOMEMLIMIT":"64MiB"}))
                assert [row["gear"] for row in rows] == [row["gear"] for row in again["ranking"]["topResults"]]
                assert all(abs(a - b["dpsMetrics"]["avg"]) < .001
                           for a, b in zip(values, again["ranking"]["topResults"], strict=True))
        else:
            score = equipped_dps = result["dps"]
            assert score > 0
        if live:
            print(f"SIM_OK {score:.2f} {time.monotonic()-start:.2f}", flush=True)
        else:
            print(message, flush=True)
            print("Benchmark peak KiB", resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)


if __name__ == "__main__":
    asyncio.run(benchmark("--live" in sys.argv))


def verify_presets():
    from cogs.sim_local import PROFILES
    with open("/presets.json") as source:
        presets = json.load(source)
    seen = set()
    labels = {"bm":"Turret (Hawks) · Cat", "mm":"Turret · Raptor", "sv":"Survival Turret · Lone Wolf",
              "sv_weave":"Melee Weave (Max) · Lone Wolf", "sv_melee":"Survival Melee · Raptor",
              "demoShadow":"Demo (Shadow Brand)", "demonology":"Demo (Fire Brand)",
              "affliction":"Affliction (Wrack)", "destruction":"Destruction",
              "ffb":"Frostfire", "arcaneFire":"Arcane Fire", "shock":"Holy Shock",
              "rogue":"Backstab + Slice and Dice", "cat":"Adaptive Cat", "bear":"Adaptive Bear",
              "protwar":"Protection Warrior", "protpal":"Protection Paladin", "ret":"Retribution"}
    def run_fixture(klass, spec, key, *, talents=None, expect=None, choice="", weapons=None):
        sample = presets[key]
        fixture = dict(profile, spec=spec,
                       race={"Mage":"Troll","Rogue":"Orc","Priest":"Undead","Warlock":"Orc",
                             "Paladin":"BloodElf","Hunter":"Orc","Shaman":"Orc"}.get(klass,"Tauren"),
                       gear=sample["equipment"], talents=talents or sample["talentsString"])
        fixture["class"] = klass.lower()
        fixture["gear"]["items"] += [{}]*(17-len(fixture["gear"]["items"]))
        if weapons:
            fixture["gear"] = {"items": list(fixture["gear"]["items"])}
            fixture["gear"]["items"][14:16] = [{"id": item, "enchant":1900} for item in weapons]
        req = request(fixture, choice=choice)
        selected = req["baseRequest"]["raid"]["parties"][0]["players"][0]["name"]
        print("Validating Patchwerk", klass, spec, key, selected, flush=True)
        assert selected == (key if not choice else "sv"), (key,selected)
        result = json.loads(subprocess.check_output(
            ["/engine","check"], input=json.dumps(req).encode(), timeout=20,
            env={"GOMAXPROCS":"1", "GOMEMLIMIT":"64MiB"}))
        if expect == "requires-two-daggers":
            assert result.get("error") == expect, result
            return
        assert result["dps"] > 0 and result["rotation"] == (expect or labels.get(key,key.title())), result
        casts = result["casts"]
        print("APL_OK",key,result["rotation"],round(result["dps"],1),
              sorted(casts, key=casts.get, reverse=True)[:10], flush=True)
        # Require a characteristic cast from the actual simulation for each
        # fixture. Names alone cannot tell us a rotation actually fired.
        spells = {"balance":9876, "cat":9830, "bear":9881, "bm":19574, "mm":20904, "sv":14287,
                  "sv_weave":14266, "sv_melee":14268, "arcane":1239700, "arcaneFire":18809,
                  "fire":11129, "ffb":1237313, "frost":10181, "protpal":20924, "ret":20968,
                  "shock":25902, "shadow":18807, "enhancement":17364, "elemental":15208,
                  "affliction":1316697, "demonology":11668, "demoShadow":11661, "destruction":1293813,
                  "arms":21553, "fury":23894, "protwar":23925}
        if selected != "rogue":
            assert str(spells[selected]) in casts, (selected,result)
        if selected == "sv_weave":
            assert "20904" in casts, result  # ranged shot as well as Raptor Strike
        if selected == "sv":
            assert "14266" not in casts, result
        if key == "rogue":
            builder = {"Mutilate":"1241584", "Sinister":"11294", "Backstab":"11281", "Hemorrhage":"16511"}
            assert builder[result["rotation"].split()[0]] in casts, result
            assert ("6774" in casts) == ("Slice and Dice" in result["rotation"]), result
        seen.add(key)
        return result["dps"]

    for klass, specs in PROFILES.items():
        for spec, key in specs.items():
            if key == "rogue" and spec != "Combat":
                continue
            run_fixture(klass, spec, key)
    run_fixture("Rogue","Assassination","rogue",talents="00530311231251031-32030302020103-001",
                expect="Mutilate + Slice and Dice", weapons=(278461,12590))
    run_fixture("Rogue","Assassination","rogue",talents="00530311231251031-32030302020103-001",
                expect="requires-two-daggers", weapons=(17068,12590))
    run_fixture("Rogue","Combat","rogue",talents="00530320201-3200132202012321551",
                expect="Sinister Strike + Slice and Dice", weapons=(17068,278218))
    run_fixture("Rogue","Subtlety","rogue",talents="0053031121135102-02-0052030313210001",
                expect="Hemorrhage + Slice and Dice", weapons=(17068,18202))
    run_fixture("Rogue","Subtlety","rogue",talents="005320012-320002-025210231321101151",
                expect="Hemorrhage", weapons=(17068,18202))
    run_fixture("Mage","Arcane","arcaneFire")
    run_fixture("Mage","Fire","ffb")
    run_fixture("Mage","Frost","frost",talents="2032250100003--053500001121331251")
    run_fixture("Warlock","Demonology","demoShadow")
    run_fixture("Paladin","Retribution","shock")
    run_fixture("Warrior","Protection","protwar",talents="04-05050005-050530120301021351")
    run_fixture("Warrior","Protection","protwar",talents="103-0505000500-050032120331021351")
    run_fixture("Hunter","Survival","sv_melee")
    weave = run_fixture("Hunter","Survival","sv_weave")
    turret = run_fixture("Hunter","Survival","sv_weave",choice="turret",expect=labels["sv"])
    assert weave > turret, (weave,turret)
    assert seen == set(presets), set(presets) - seen


if __name__ == "__main__" and "--live" not in sys.argv:
    verify_presets()


def verify_umbrinoth():
    from cogs import umbrinoth
    with open("/presets.json") as source:
        presets = json.load(source)
    for key, klass, spec, race in (("protwar","warrior","protection","Tauren"),
                                   ("protpal","paladin","protection","BloodElf"),
                                   ("bear","druid","guardian","Tauren")):
        fixture = profile.copy()
        if key != "protwar":
            sample = presets[key]
            fixture.update(spec=spec, race=race, gear=sample["equipment"], talents=sample["talentsString"])
            fixture["class"] = klass
            fixture["gear"]["items"] += [{}]*(17-len(fixture["gear"]["items"]))
        start = time.monotonic()
        data = subprocess.check_output(["/engine","umbrinoth"],
            input=json.dumps(umbrinoth.request(fixture)).encode(), timeout=30,
            env={"GOMAXPROCS":"1", "GOMEMLIMIT":"64MiB"})
        row = json.loads(data)
        print("Umbrinoth",key,row,round(time.monotonic()-start,2),"seconds",
              resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,"peak KiB",flush=True)
        assert row["rotation"] == {"protwar":"Protection Warrior","protpal":"Protection Paladin","bear":"Adaptive Bear"}[key]
        assert (row["targets"],row["duration"],row["variation"],row["hps"]) == (22,493,22,828)
        assert row["dps"] > 0 and row["dtps"] > 0 and row["tps"] > 0 and 0 <= row["death"] <= 1
        assert resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss < 112 * 1024
        # Exercise the same single-worker and memory guards used in Discord.
        sample_bags = bags if key == "protwar" else {"items":[{"id":18466},{"id":13209}]}
        result = asyncio.run(run(umbrinoth.request(fixture, sample_bags), tank=True))
        assert "error" not in result, result
        assert result["iterations"] in (500,1000)
        if result["iterations"] == 500:
            assert all(result[k] == row[k] for k in ("death","dtps","tps","dps")), result
            assert result["search"]["limited"]
        assert result["byDPS"] is False
        search = result["search"]
        finalists = search["finalists"]
        print("SURVIVAL_OK", key, result["resources"], result["iterations"], search["screened"], search["singles"],
              search["combinations"], search["screenIterations"], search["failed"],
              [(x["death"],round(x["dtps"],2)) for x in finalists],flush=True)
        message, report = umbrinoth.comparison(result, fixture["gear"]["items"])
        assert "Unknown item" not in report and "survival" in message
        assert len(message.encode("utf-16-le")) < 7200
        if key == "protwar":
            print("BEST_GEAR", message.replace("\n"," / "),flush=True)
        assert 0 < len(finalists) <= 3 and search["failed"] == 0
        assert search["singles"] >= search["screened"] > 0
        assert search["combinations"] <= 57
        assert result["resources"]["peak"] < 112 and result["resources"]["ms"] < 60000
        scores = [(x["death"],x["dtps"],-x["tps"]) for x in finalists]
        assert scores == sorted(scores)
        if key == "protwar":
            assert search["keepShield"] and search["combinations"] > 26 and len(finalists) == 3
            assert all(x["items"][15]["id"] in (19321,278992) for x in finalists)
        available = {(item.get("id"),item.get("enchant",0)) for item in
                     fixture["gear"]["items"] + sample_bags["items"]}
        for x in finalists:
            assert 0 <= x["death"] <= 1 and x["dtps"] > 0 and x["tps"] > 0
            for item in x["items"]:
                if item.get("id"):
                    assert (item["id"],item.get("enchant",0)) in available, item
                    assert search["names"][str(item["id"])]


if __name__ == "__main__" and "--live" not in sys.argv:
    verify_umbrinoth()


def verify_best_gear():
    from cogs import umbrinoth
    with open("/presets.json") as source:
        presets = json.load(source)
    for key in ("protwar", "sv_weave", "fire"):
        fixture = profile.copy()
        if key != "protwar":
            sample = presets[key]
            klass, spec = ("hunter", "survival") if key == "sv_weave" else ("mage", "fire")
            fixture.update(spec=spec, race="Troll", gear=sample["equipment"], talents=sample["talentsString"])
            fixture["class"] = klass
            fixture["gear"]["items"] += [{}]*(17-len(fixture["gear"]["items"]))
        sample_bags = {"items":[{"id":18466},{"id":13209}]}
        payload = (umbrinoth.request if key == "protwar" else request)(fixture, sample_bags)
        result = asyncio.run(run(payload, best=True))
        assert "error" not in result, result
        assert result["byDPS"] and result["iterations"] in (500, 1000)
        assert (result["targets"],result["duration"],result["variation"]) == (22,493,22)
        assert result["hps"] == (828 if key == "protwar" else 0)
        search = result["search"]
        scores = [row["dps"] for row in search["finalists"]]
        assert scores and scores == sorted(scores,reverse=True) and min(scores)>0
        assert result["dps"]>0 and search["failed"] == 0
        assert result["resources"]["peak"] < 112 and result["resources"]["ms"] < 60000
        message, report = umbrinoth.comparison(result, fixture["gear"]["items"])
        assert "DPS" in message and "Unknown item" not in report and "Patchwerk" not in report
        assert ("survival" in message) == (key == "protwar")
        print("UMBRINOTH_DPS_OK",key,result["rotation"],result["resources"],result["iterations"],
              result["dps"],scores,flush=True)


if __name__ == "__main__" and "--live" not in sys.argv:
    verify_best_gear()
