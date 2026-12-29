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
    for klass, specs in PROFILES.items():
        for key in set(specs.values()):
            print("Validating Patchwerk", klass, key, flush=True)
            sample = presets[key]
            fixture = dict(profile, spec=next(k for k,v in specs.items() if v == key),
                           race={"Mage":"Troll","Rogue":"Orc","Priest":"Undead","Warlock":"Orc",
                                 "Paladin":"BloodElf","Hunter":"Orc","Shaman":"Orc"}.get(klass,"Tauren"),
                           gear=sample["equipment"], talents=sample["talentsString"])
            fixture["class"] = klass.lower()
            fixture["gear"]["items"] += [{}]*(17-len(fixture["gear"]["items"]))
            result = json.loads(subprocess.check_output(
                ["/engine","check"], input=json.dumps(request(fixture)).encode(), timeout=20,
                env={"GOMAXPROCS":"1", "GOMEMLIMIT":"64MiB"}))
            assert result["dps"] > 0, key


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
        assert (row["targets"],row["duration"],row["variation"],row["hps"]) == (22,493,22,828)
        assert row["dps"] > 0 and row["dtps"] > 0 and row["tps"] > 0 and 0 <= row["death"] <= 1
        assert resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss < 112 * 1024


if __name__ == "__main__" and "--live" not in sys.argv:
    verify_umbrinoth()
