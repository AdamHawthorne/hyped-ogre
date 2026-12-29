"""Bounded local trial for level-60 Forever characters."""
import asyncio
import json
import os
import re
import time
from pathlib import Path

from cogs.sim_updates import VERSION, SCORES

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


# Only these fields from an addon export may reach the engine. Presets, raid
# settings, consumables and the encounter always come from the pinned release.
RULES = f"Patchwerk · {SCORES} · 4"
# WoWSims Forever: Nature Power and Fire Power. Apply the same
# school bonuses to hybrid damage and item effects as to caster abilities.
SCHOOL_ELIXIRS = (250343, 6373)
PROFILES = {
    "Druid": {"Balance":"balance", "Feral":"cat", "Guardian":"bear"},
    "Hunter": {"Beast Mastery":"bm", "Marksmanship":"mm", "Survival":"sv"},
    "Mage": {"Arcane":"arcane", "Fire":"fire", "Frost":"frost"},
    "Paladin": {"Protection":"protpal", "Retribution":"ret"},
    "Priest": {"Shadow":"shadow"},
    "Rogue": {"Assassination":"rogue", "Combat":"rogue", "Subtlety":"rogue"},
    "Shaman": {"Enhancement":"enhancement", "Elemental":"elemental"},
    "Warlock": {"Affliction":"affliction", "Demonology":"demonology", "Destruction":"destruction"},
    "Warrior": {"Arms":"arms", "Fury":"fury", "Protection":"protwar"},
}
ALIASES = {"feralcat":"feral", "feralcombat":"feral", "cat":"feral", "bear":"guardian",
           "feralbear":"guardian", "sv":"survival", "mm":"marksmanship", "bm":"beastmastery", "prot":"protection",
           "sub":"subtlety", "ret":"retribution", "ele":"elemental", "enhance":"enhancement"}
CASTERS = {"arcaneFire","ffb","demoShadow","arcane","fire","frost","balance","elemental","shadow","affliction","demonology","destruction"}
TANKS = {"bear","protwar","protpal"}
RACES = "BloodElf Dwarf Gnome Human NightElf Orc Tauren Troll Undead HighOrderSkyborne WindshaperSkyborne".split()
PROFESSIONS = "Alchemy Blacksmithing Enchanting Engineering Herbalism Inscription Leatherworking Mining Skinning Tailoring".split()


def normal(value):
    return re.sub(r"[ _-]", "", str(value)).casefold()


def identity(profile):
    klass = str(profile["class"]).strip().title()
    spec = normal(profile["spec"])
    spec = ALIASES.get(spec, spec)
    for label, key in PROFILES.get(klass, {}).items():
        if normal(label) == spec:
            return klass, label, key
    raise ValueError("Use a supported DPS or tank specialisation.")


class RotationError(ValueError):
    pass


# Alternate playstyles cannot always be inferred from a /wse talent string.
# Only these UI choices can override inference. Ignore settings in the JSON.
CHOICES = {
    "sv": {"weave":"sv_weave", "turret":"sv", "melee":"sv_melee"},
    "demonology": {"fire":"demonology", "shadow":"demoShadow"},
    "arcane": {"arcane":"arcane", "arcane fire":"arcaneFire"},
    "fire": {"fire":"fire", "ffb":"ffb"},
    "frost": {"frost":"frost", "ffb":"ffb"},
}


def build_key(key, talents, choice=""):
    choice = " ".join(choice.casefold().split())
    if choice and choice != "auto":
        options = CHOICES.get(key, {})
        if choice not in options:
            raise RotationError("Leave the rotation blank for automatic selection."
                                + (" Options for this spec are " + ", ".join(options) + "." if options else ""))
        return options[choice]
    # Tree positions are 1-based in the pinned class proto files. The addon
    # omits trailing zeroes, including entire unused trees.
    a, b, c = (tree.ljust(25, "0") for tree in (talents + "--").split("-")[:3])
    if key == "sv":
        if c[15] != "0":  # Strider Kick. The melee preset takes Summon Hawk, weave takes Lone Wolf.
            return "sv_melee" if a[10] != "0" and b[8] == "0" else "sv_weave"
        if c[10] != "0" or c[17] != "0":
            return "sv_weave"  # Predator's Edge or Lacerating Strikes
        if c[1] != "0" and b[8] != "0":
            return "sv"  # ranged Lone Wolf preset, even with a two-handed stat weapon
        return "sv_auto"
    if key == "ret" and a[13] == "1":  # Holy Shock
        return "shock"
    if key == "demonology" and (b[8] > b[1] or (b[8] == b[1] and c[1] != "0")):
        return "demoShadow"  # Improved Sayaad over Improved Imp, then Improved Shadow Bolt
    if key == "arcane" and b[7] == "1" and b[11] != "0":
        return "arcaneFire"  # Pyroblast plus Heating Up
    if key in ("fire", "frost") and b[13] != "0" and c[15] != "0":
        return "ffb"  # Critical Mass and Fingers of Frost
    return key


def consumes(key):
    if key in CASTERS:
        return dict(flaskId=13512, foodId=13933, elixirIds=[13454,250341,*SCHOOL_ELIXIRS],
                    mhImbueId=20750, resourcePotId=13444, offensivePotId=250937)
    setup = dict(flaskId=274274, foodId=20452, elixirIds=[13452,*SCHOOL_ELIXIRS], extraIds=[12451,12460],
                 mhImbueId=18262, ohImbueId=18262, offensivePotId=250943)
    if key == "rogue":
        setup.update(mhWeaponImbueId=8928, ohWeaponImbueId=8985)
    return setup


def items(export, equipped=False):
    raw = export["items"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 40 or (equipped and len(raw) != 17):
        raise ValueError
    result = []
    for item in raw:
        if equipped and (item is None or item == {} or item == {"id": 0}):
            result.append({})
            continue
        if not isinstance(item, dict) or not item.get("id"):
            raise ValueError
        clean = {k: item[k] for k in ("id", "enchant", "randomSuffix") if k in item}
        if any(type(v) is not int or not 0 <= v < 2**31 for v in clean.values()):
            raise ValueError
        result.append(clean)
    if not any(result):
        raise ValueError
    return result


def request(profile, bags=None, *, choice=""):
    klass, _, key = identity(profile)
    if (profile["level"], profile["flavor"]) != (60, "forever"):
        raise ValueError
    talents = profile["talents"]
    if not re.fullmatch(r"[0-5]{0,25}(-[0-5]{0,25}){0,2}", talents) or not 1 <= sum(int(x) for x in talents if x.isdigit()) <= 51:
        raise ValueError
    key = build_key(key, talents, choice)
    races = {normal(r): r for r in RACES}
    player = dict(name=key, race="Race"+races[normal(profile["race"])], **{"class":"Class"+klass},
                  equipment={"items": items(profile["gear"], True)}, talentsString=talents,
                  consumables=consumes(key), reactionTimeMs=150, channelClipDelayMs=100,
                  inFrontOfTarget=key in TANKS, distanceFromTarget=20 if key in CASTERS else 5)
    if key in ("arms", "fury", "bear", "cat", "ret", "shock"):
        player["distanceFromTarget"] = 25
    if key == "protwar":
        player["distanceFromTarget"] = 0
    if key == "rogue":
        tree = (talents + "--").split("-")
        if tree[0][13:14] != "1" and tree[0][16:17] != "1" and tree[0][15:16] in ("", "0"):
            player["consumables"].update(mhWeaponImbueId=8985, ohWeaponImbueId=8928)
    for i, prof in enumerate(profile.get("professions",[])[:2],1):
        profession = str(prof["name"]).title()
        if profession in PROFESSIONS and type(prof["level"]) is int and 1 <= prof["level"] <= 300:
            player[f"profession{i}"] = profession
            player[f"prof{i}Rank"] = prof["level"]
    target = dict(level=63, mobType="MobTypeDragonkin", stats=[0]*27 + [3731, 0, 1000000],
                  swingSpeed=2, minBaseDamage=2000, tankIndex=0)
    payload = {"baseRequest": {
        "raid": {"parties":[{"players":[player]}], "tanks":[{"type":"Player"}] if key in TANKS else []},
        "encounter": {"duration":180, "executeProportion20":.2, "executeProportion35":.35, "targets":[target]}}}
    if bags is not None:
        payload["bulkSettings"] = {"items":items(bags)}
    return payload


async def run(payload, *, tank=False, best=False):
    start = time.monotonic()
    free = memory()
    if free < 128:
        return {"error": f"Skipped with {free} MiB available. Trial requires 128 MiB."}
    args = ["umbrinoth-dps"] if best else ["umbrinoth"] if tank else []
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/nice", "-n", "15", "/engine", *args, stdin=-1, stdout=-1, stderr=-3,
        env={"GOMAXPROCS": "1", "GOMEMLIMIT": "64MiB"})
    peak = 0
    minimum = free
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
                minimum = min(minimum, memory())
                if peak >= 112 or minimum < 64:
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
    result["resources"] = {"peak":peak, "available":minimum, "ms":round(1000*(time.monotonic()-start))}
    result["usage"] = f"{free} MiB available before · peak sample {peak} MiB · {time.monotonic()-start:.1f}s"
    return result


SLOTS = ("Head", "Neck", "Shoulders", "Back", "Chest", "Wrists", "Hands",
         "Waist", "Legs", "Feet", "Ring 1", "Ring 2", "Trinket 1", "Trinket 2",
         "Main hand", "Off hand", "Ranged")


def render(result, equipped):
    ranking = result.get("ranking")
    baseline = ranking["baseline"]["dpsMetrics"]["avg"] if ranking else result["dps"]
    equipped_dps = result.get("dps", baseline)
    lines = [f"### {equipped_dps:,.1f} DPS · Equipped"]
    if result.get("rotation"):
        lines.append(f"-# APL · {result['rotation']} · WoWSims {VERSION}")
    if not ranking:
        lines.append("-# Quick Sim · Patchwerk · 180s · 3,000 iterations")
        if result.get("noChanges"):
            lines.append("No compatible alternative sets found. Check for duplicates or unknown items.")
        return "\n".join(lines), ""
    names = result["names"]

    def label(item):
        if not item.get("id"):
            return "Empty"
        return names.get(str(item["id"])) or "Unknown item"

    rows = sorted(ranking["topResults"], key=lambda r: -r["dpsMetrics"]["avg"])
    report = [f"Equipped gear · {equipped_dps:,.1f} DPS · 3,000 iterations",
              "Patchwerk · 180s · Fixed buffs and consumables"]
    if result.get("rotation"):
        report.append(f"Equipped APL · {result['rotation']} · WoWSims {VERSION}")
    if "screened" in result:
        report.append(f"{result['screened']}/{result['bagCount']} bag items produced distinct swaps · "
                      f"{result['singles']} swaps + {result['combinations']} combinations screened")
    report.append(f"2,000 iterations each vs equipped {baseline:,.1f} DPS")
    lines.append(f"### Top Gear · Best {len(rows)} tested" if len(rows) > 1 else "### Top Gear")
    lines.append(f"-# Patchwerk · 180s · Gains vs {baseline:,.1f} equipped DPS at 2,000 iterations")
    details = []
    for rank, row in enumerate(rows, 1):
        dps = row["dpsMetrics"]["avg"]
        items = row["gear"]["items"]
        # Only label a ring or trinket as a replacement if it actually left the pair.
        old_items = list(equipped)
        for i in (10, 12):
            if len(items) > i + 1 and items[i] != old_items[i] and items[i+1] != old_items[i+1]:
                if items[i] == old_items[i+1] or items[i+1] == old_items[i]:
                    old_items[i], old_items[i+1] = old_items[i+1], old_items[i]
        changes, full = [], []
        for i, slot in enumerate(SLOTS):
            item = items[i] if i < len(items) else {}
            old = old_items[i] or {}
            current = label(item)
            full.append(f"{slot}: {current}")
            if item.get("id") != old.get("id"):
                changes.append(f"{slot} → {current}")
            elif item.get("randomSuffix", 0) != old.get("randomSuffix", 0):
                changes.append(f"{slot} → {current} (suffix changed)")
            elif item.get("enchant", 0) != old.get("enchant", 0):
                changes.append(f"{slot} → {current} (enchant changed)")
        percent = f" · {(dps / baseline - 1):+.2%}" if baseline > 0 else ""
        score = f"{rank}. {dps:,.1f} DPS ({dps-baseline:+,.1f}{percent})"
        swaps = " · ".join(changes) or "Equipped"
        rotations = result.get("topRotations", [])
        if rank <= len(rotations) and rotations[rank-1] != result.get("rotation"):
            swaps += " · APL → " + rotations[rank-1]
        report.extend(["", score, swaps, *full])
        details.append((f"**{rank}. {dps:,.1f} DPS** · {dps-baseline:+,.1f}{percent}", swaps))
    # Reserve room for every finalist and the character header in a V2 message.
    budget = 3600 - len("\n".join(lines)) - sum(len(s) + 12 for s, _ in details)
    for i, (score, swaps) in enumerate(details):
        allowance = budget // (len(details) - i)
        if len(swaps.encode("utf-16-le")) // 2 > allowance:
            swaps = "See full changes in top-gear.txt"
        lines.extend([score, f"-# {swaps}"])
        budget -= len(swaps.encode("utf-16-le")) // 2
    return "\n".join(lines), "\n".join(report)
