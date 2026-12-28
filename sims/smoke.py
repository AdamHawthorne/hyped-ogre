from cogs.sim_local import request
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

for payload in (quick, request(profile, bags)):
    start = time.monotonic()
    result = json.loads(subprocess.check_output(
        ["/engine"], input=json.dumps(payload).encode(), timeout=60,
        env={"GOMAXPROCS": "1", "GOMEMLIMIT": "64MiB"}))
    print("Trial benchmark", round(time.monotonic()-start,2), "seconds, cumulative child high water KiB", resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss, flush=True)
    if "bulkSettings" in payload:
        print("Top baseline", result["baseline"]["dpsMetrics"]["avg"], flush=True)
        assert 1 <= len(result["topResults"]) <= 10
        assert result["baseline"]["dpsMetrics"]["avg"] > 0
        for row in result["topResults"]:
            print("Trial set", row["dpsMetrics"]["avg"], [i.get("id",0) for i in row["gear"]["items"]], flush=True)
            assert row["dpsMetrics"]["avg"] > 0 and row["gear"]["items"]
    else:
        print("Quick DPS",result["dps"],flush=True)
        assert result["dps"] > 0
