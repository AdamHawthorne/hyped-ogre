"""Guild wanted list: real member demand, sourced shortlist and verified supply.

A missing Blizzard known_recipes row means *not confirmed*, not proof a
player has never learned the recipe. Prices are not fabricated.
"""
import sqlite3
from collections import defaultdict
from contextlib import closing
from urllib.parse import quote

from . import priority_recipes


# Raid supply first, by class/role coverage. The order is a fallback for
# recipes nobody has requested, not fake demand or a universal BiS list.
# This draws on Forever raid consumable, enchanting and cooking guides.
# https://www.wowhead.com/forever/guide/professions/cooking/overview-leveling
# https://www.wowhead.com/forever/guide/professions/enchanting/overview
RAID_ESSENTIALS = (
    ("Alchemy", "Flask of the Titans", "tank flask"),
    ("Alchemy", "Flask of Supreme Power", "caster flask"),
    ("Alchemy", "Flask of Distilled Wisdom", "healer flask"),
    ("Enchanting", "Enchant Weapon - Crusader", "melee enchant"),
    ("Enchanting", "Enchant Weapon - Spell Power", "caster enchant"),
    ("Enchanting", "Enchant Weapon - Healing Power", "healer enchant"),
    ("Cooking", "Swiftstrike Steak", "Agility food"),
    ("Cooking", "Steaming Stag Steak", "Strength food"),
    ("Cooking", "Prehistoric Pulled Raptor", "Intellect food"),
    ("Cooking", "Savory Turtle Stew", "Stamina food"),
    ("Alchemy", "Elixir of the Mongoose", "physical DPS"),
    ("Alchemy", "Greater Arcane Elixir", "caster DPS"),
    ("Alchemy", "Mageblood Potion", "mana regeneration"),
    ("Cooking", "Plated Armorfish", "tank food"),
    ("Enchanting", "Enchant Bracer - Greater Spellpower", "caster enchant"),
    ("Enchanting", "Enchant Gloves - Superior Strength", "melee enchant"),
    ("Enchanting", "Enchant 2H Weapon - Spellblasting", "2H caster enchant"),
    ("Enchanting", "Enchant 2H Weapon - Mighty Healing Power", "2H healer enchant"),
    ("Alchemy", "Flask of Natural Accuracy", "physical DPS flask"),
    ("Alchemy", "Flask of Natural Aggression", "physical DPS flask"),
    ("Engineering", "Goblin Sapper Charge", "raid AoE"),
    ("Engineering", "Arcane Bomb", "utility"),
)


def top_ten(path, limit=10):
    with closing(sqlite3.connect(path, timeout=20)) as con:
        con.row_factory = sqlite3.Row
        recipes = [dict(row) for row in con.execute(
            "SELECT recipe_id,profession,name FROM craft_catalog "
            "WHERE name<>'' ORDER BY recipe_id"
        )]
        wishes = con.execute(
            "SELECT COALESCE(l.recipe_id,d.recipe_id) AS recipe_id, "
            "COUNT(DISTINCT d.request_id) AS requests, "
            "COUNT(DISTINCT d.user_id) AS users "
            "FROM craft_desires d LEFT JOIN craft_desire_links l "
            "ON l.request_id=d.request_id "
            "WHERE COALESCE(l.recipe_id,d.recipe_id) IS NOT NULL "
            "GROUP BY COALESCE(l.recipe_id,d.recipe_id)"
        ).fetchall()
        verified = {
            row[0] for row in con.execute(
                "SELECT DISTINCT k.recipe_id FROM craft_known k "
                "JOIN characters c ON c.character_id=k.character_id "
                "LEFT JOIN character_board_overrides h "
                "ON h.character_id=c.character_id "
                "WHERE c.roster_visible=1 AND COALESCE(h.hidden,0)=0 "
                "UNION SELECT DISTINCT k.recipe_id FROM craft_known k "
                "JOIN craft_guild_members m ON k.character_id=-m.blizzard_id "
                "WHERE m.active=1"
            )
        }
        census = con.execute(
            "SELECT COUNT(*),SUM(CASE WHEN checked_at>0 THEN 1 ELSE 0 END) "
            "FROM craft_guild_members WHERE active=1",
        ).fetchone()
    demand = {r["recipe_id"]: (r["requests"], r["users"]) for r in wishes}
    curated = {}
    relevant = {
        "Alchemy", "Blacksmithing", "Enchanting", "Engineering",
        "Leatherworking", "Tailoring", "Cooking", "First Aid", "Fishing",
    }
    # Keep the wider craft and PvP shortlist behind the raid priorities.
    for prof, titles in priority_recipes.PRIORITIES.items():
        if prof not in relevant:
            continue
        for rank, title in enumerate(titles):
            curated[(prof, priority_recipes.normalized(title))] = (
                max(1, 100 - rank * 5), "craft/PvP priority"
            )
    for rank, (prof, title, purpose) in enumerate(RAID_ESSENTIALS):
        curated[(prof, priority_recipes.normalized(title))] = (
            10000 - rank * 100, purpose
        )

    matched = defaultdict(lambda: {"ids": [], "requests": 0, "users": 0,
                                  "points": 0, "purpose": "",
                                  "profession": "", "name": ""})
    for recipe in recipes:
        key = (recipe["profession"], priority_recipes.normalized(recipe["name"]))
        base, purpose = curated.get(key, (0, ""))
        req, users = demand.get(recipe["recipe_id"], (0, 0))
        if not base and not req:
            continue
        entry = matched[key]
        entry["ids"].append(recipe["recipe_id"])
        entry["requests"] += req
        entry["users"] += users
        if base > entry["points"]:
            entry["points"] = base
            entry["purpose"] = purpose
        entry["profession"], entry["name"] = recipe["profession"], recipe["name"]

    result = []
    for entry in matched.values():
        if any(ident in verified for ident in entry["ids"]):
            continue
        result.append({
            "name": entry["name"], "profession": entry["profession"],
            "requests": entry["requests"], "requesters": entry["users"],
            "score": entry["points"], "purpose": entry["purpose"],
            "recipe_ids": tuple(sorted(set(entry["ids"]))),
        })
    # Any real chat request outranks every unrequested curated item.
    # Rank real demand by distinct people, then messages, then raid usefulness.
    result.sort(key=lambda entry: (
        -int(entry["requesters"] > 0), -entry["requesters"],
        -entry["requests"], -entry["score"],
        entry["profession"].casefold(), entry["name"].casefold()
    ))
    return {"recipes": result[:max(0, min(int(limit), 20))],
            "guild_members": census[0] or 0, "guild_scanned": census[1] or 0}


def format_wanted(result):
    rows = result["recipes"]
    lines = ["**Ogre's 10 most wanted recipes**"]
    lines.append(
        "-# None have a confirmed crafter in Ogre's records yet. "
        "Blizzard can hide recipes, so this isn't proof nobody knows them."
    )
    for index, row in enumerate(rows, 1):
        url = "https://www.wowhead.com/forever/search?q=" + quote(row["name"], safe="")
        requests = (
            f" · {row['requesters']} guildie(s) asking"
            if row["requesters"]
            else f" · {row['purpose'] or 'guild priority'}"
        )
        lines.append(
            f"{index}. [{row['name']}](<{url}>) · "
            f"{row['profession']}{requests}"
        )
    if not rows:
        lines.append("Ogre's still fetching the recipe book. Ask for a craft to get things moving.")
    lines.append(
        f"-# Guild recipe scan: {result['guild_scanned']}/{result['guild_members']} "
        "members checked. Guild requests always come first, then "
        "raid consumables, enchants and useful crafts."
    )
    return "\n".join(lines)[:1950]
