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
        assert len(message) <= 2000
        if "bulkSettings" in payload:
            rows = result["ranking"]["topResults"]
            assert 1 <= len(rows) <= 10 and "Unknown item" not in report
            assert all(row["dpsMetrics"]["avg"] > 0 for row in rows)
            assert "Lionheart Helm" in report
            assert not any(str(item["id"]) in report for item in bags["items"])
            score = rows[0]["dpsMetrics"]["avg"]
        else:
            score = result["dps"]
            assert score > 0
        if live:
            print(f"SIM_OK {score:.2f} {time.monotonic()-start:.2f}", flush=True)
        else:
            print(message, flush=True)
            print("Benchmark peak KiB", resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)


if __name__ == "__main__":
    asyncio.run(benchmark("--live" in sys.argv))
