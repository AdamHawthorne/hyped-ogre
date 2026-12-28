"""Bounded local trial for one level-60 protection warrior."""
import asyncio
import json
import os
import re
import time
from pathlib import Path

MIB = 1024 * 1024


def memory():
    info = {k: int(v.split()[0]) // 1024 for k, v in
            (line.split(":") for line in Path("/proc/meminfo").read_text().splitlines())}
    available = info["MemAvailable"]
    limit = Path("/sys/fs/cgroup/memory.max")
    if limit.exists() and (value := limit.read_text().strip()) != "max":
        used = int(limit.with_name("memory.current").read_text())
        available = min(available, (int(value) - used) // MIB)
    return available


def items(export, equipped=False):
    raw = export["items"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 40 or (equipped and len(raw) != 17):
        raise ValueError
    result = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id"):
            raise ValueError
        clean = {k: item[k] for k in ("id", "enchant", "randomSuffix") if k in item}
        if any(type(v) is not int or not 0 <= v < 2**31 for v in clean.values()):
            raise ValueError
        result.append(clean)
    return result


def request(profile, bags=None):
    if (profile["class"], profile["spec"], profile["race"], profile["level"],
            profile["flavor"]) != ("warrior", "protection", "Tauren", 60, "forever"):
        raise ValueError
    if not re.fullmatch(r"[0-5]{0,25}-[0-5]{0,25}-[0-5]{1,25}", profile["talents"]):
        raise ValueError
    if sorted(p["name"] for p in profile["professions"] if p["level"] == 300) != [
            "Blacksmithing", "Engineering"]:
        raise ValueError
    player = dict(name="Tank", race="RaceTauren", **{"class": "ClassWarrior"},
                  profession1="Blacksmithing", profession2="Engineering",
                  equipment={"items": items(profile["gear"], True)},
                  talentsString=profile["talents"], inFrontOfTarget=True,
                  protectionWarrior={"options": {"classOptions": {
                      "queueDelay": 250, "useBattleShout": True,
                      "defaultStance": "WarriorStanceDefensive", "stanceSnapshot": True}}})
    target = dict(level=63, stats=[0]*27 + [3731, 0, 1000000],
                  swingSpeed=2, minBaseDamage=2000, tankIndex=0)
    payload = {"baseRequest": {
        "raid": {"parties": [{"players": [player]}], "tanks": [{"type": "Player"}]},
        "encounter": {"duration": 180, "executeProportion20": .2, "targets": [target]}}}
    if bags is not None:
        payload["bulkSettings"] = {"items": items(bags)}
    return payload


async def run(payload):
    start = time.monotonic()
    free = memory()
    if free < 128:
        return {"error": f"Skipped with {free} MiB available. Trial requires 128 MiB."}
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/nice", "-n", "15", "/engine", stdin=-1, stdout=-1, stderr=-3,
        env={"GOMAXPROCS": "1", "GOMEMLIMIT": "64MiB"})
    peak = 0
    try:
        async with asyncio.timeout(60 if "bulkSettings" in payload else 30):
            proc.stdin.write(json.dumps(payload).encode())
            proc.stdin.close()
            reader = asyncio.create_task(proc.stdout.read())
            while proc.returncode is None:
                try:
                    rss = int(Path(f"/proc/{proc.pid}/statm").read_text().split()[1])
                except (FileNotFoundError, ProcessLookupError):
                    break
                peak = max(peak, rss * os.sysconf("SC_PAGE_SIZE") // MIB)
                if peak >= 88 or memory() < 40:
                    return {"error": f"Stopped for memory pressure. Sampled peak {peak} MiB."}
                await asyncio.sleep(.05)
            raw = await reader
            if await proc.wait():
                return {"error": f"Engine stopped ({proc.returncode}). Sampled peak {peak} MiB."}
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    result = json.loads(raw)
    result["usage"] = f"{free} MiB available before · peak sample {peak} MiB · {time.monotonic()-start:.1f}s"
    return result
