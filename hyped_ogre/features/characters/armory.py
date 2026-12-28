"""Forever EU character profile enrichment and guild membership verification.

The raid SQLite character_id/Discord owner remains authoritative. Blizzard
levels are cached separately and only used when a verified full name matches.
Forever API namespaces are still undocumented (November 2026); failures
must never edit registrations or stop the character board.
"""
import asyncio
from contextlib import closing
import json
import logging
import os
import re
import sqlite3
import time
from urllib.parse import quote

import aiohttp

from . import attunement

LOGGER = logging.getLogger(__name__)
HOST = "https://eu.api.blizzard.com"
TOKEN_URL = "https://oauth.battle.net/token"
NAMESPACE = "profile-forever-eu"
# Refresh a character roughly hourly, with batches capped to avoid bursts.
# The character board itself still redraws from saved data every minute.
CHECK_INTERVAL = 60 * 60
MAX_REFRESH = 12
INCOMPLETE_INTERVAL = 15 * 60
MAX_LEVEL = 60


def slug(name):
    """The Forever API uses first-last, with no realm or ruleset in the path."""
    parts = str(name or "").split()
    if len(parts) != 2 or any(not p.strip() for p in parts):
        return None
    if not all(re.fullmatch(r"[\w'-]+", part, re.UNICODE) for part in parts):
        return None
    return quote("-".join(parts).lower(), safe="-'")


def public_url(name):
    part = slug(name)
    return (f"https://worldofwarcraft.blizzard.com/en-gb/forever/eu/"
            f"armory/character/{part}") if part else None


def initialise(path):
    """Only additive, isolated cache storage. Never touch canonical characters."""
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        from . import membership
        membership.initialise(con)
        con.execute("""CREATE TABLE IF NOT EXISTS character_armory_cache (
            character_id INTEGER PRIMARY KEY,
            character_name TEXT NOT NULL,
            level INTEGER,
            race TEXT NOT NULL DEFAULT '',
            guild TEXT NOT NULL DEFAULT '',
            updated_at INTEGER NOT NULL,
            ilvl INTEGER,
            professions TEXT NOT NULL DEFAULT '[]',
            average_ilvl_version INTEGER NOT NULL DEFAULT 1
        )""")
        columns = {
            row[1] for row in con.execute("PRAGMA table_info(character_armory_cache)")
        }
        legacy = any(field not in columns for field in
                     ("ilvl", "professions", "average_ilvl_version"))
        if "ilvl" not in columns:
            con.execute("ALTER TABLE character_armory_cache ADD COLUMN ilvl INTEGER")
        if "professions" not in columns:
            con.execute(
                "ALTER TABLE character_armory_cache "
                "ADD COLUMN professions TEXT NOT NULL DEFAULT '[]'"
            )
        if "average_ilvl_version" not in columns:
            # Pre-existing entries favoured *equipped* iLvl. Force one
            # bounded refresh so V1 displays Blizzard's average iLvl instead.
            con.execute(
                "ALTER TABLE character_armory_cache ADD COLUMN "
                "average_ilvl_version INTEGER NOT NULL DEFAULT 1"
            )
        if "ony_completed" not in columns:
            con.execute("ALTER TABLE character_armory_cache ADD COLUMN ony_completed TEXT")
            legacy = True
        if legacy:
            # Invalidate only once on migration; future restarts respect TTL.
            con.execute("UPDATE character_armory_cache SET updated_at=0")


def cached(path):
    """Return only levels of characters still matching their stored name."""
    try:
        with closing(sqlite3.connect(path, timeout=20)) as con, con:
            return {
                int(cid): {
                    "name": name, "level": level, "updated_at": updated,
                    "ilvl": ilvl,
                    "profession_details": json.loads(professions or "[]"),
                    "ony_completed": attunement.decode(ony),
                }
                for cid, name, level, updated, ilvl, professions, ony in con.execute(
                    "SELECT character_id,character_name,level,updated_at,"
                    "ilvl,professions,ony_completed FROM character_armory_cache")
            }
    except sqlite3.OperationalError:
        return {}


def parse_character(payload, expected_name):
    """Reject mismatched identity, malformed level, and unavailable characters."""
    if not isinstance(payload, dict):
        return None
    full = " ".join(
        str(payload.get(key) or "").strip()
        for key in ("name", "surname")
    ).strip()
    if full.casefold() != " ".join(expected_name.split()).casefold():
        return None
    level = payload.get("level")
    if not isinstance(level, int) or isinstance(level, bool):
        return None
    if not 1 <= level <= MAX_LEVEL:
        return None
    race = payload.get("race") or {}
    guild = payload.get("guild")
    if guild is not None and (not isinstance(guild, dict)
                              or not isinstance(guild.get("name"), str)
                              or not guild["name"].strip()):
        return None
    guild = guild or {}
    # Prefer Blizzard's average_item_level for the guild roster.
    # Equipped iLvl is only a fallback when the average is not available.
    # Never mistake character level for equipment item level.
    average = None
    for field in ("average_item_level", "equipped_item_level"):
        value = payload.get(field)
        if type(value) in (int, float) and 1 <= value <= 250:
            average = round(float(value), 1) if isinstance(value, float) else value
            break
    return {
        "level": level, "ilvl": average, "profession_details": [],
        "race": str(race.get("name") or "")[:48] if isinstance(race, dict) else "",
        "guild": str(guild.get("name") or "")[:100] if isinstance(guild, dict) else "",
    }


def parse_professions(payload):
    """Normalise Blizzard profile profession tiers to the same WoWSims shape."""
    if not isinstance(payload, dict):
        return []
    entries = payload.get("primaries", payload.get("primary_professions", []))
    if not isinstance(entries, list):
        return []
    results = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        profession = item.get("profession")
        if not isinstance(profession, dict):
            continue
        name = profession.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        tiers = item.get("tiers", [])
        skill = item.get("skill_points")
        if isinstance(tiers, list) and tiers:
            valid = [t.get("skill_points") for t in tiers
                     if isinstance(t, dict) and type(t.get("skill_points")) is int]
            if valid:
                skill = max(valid)
        if type(skill) is not int or not 1 <= skill <= 999:
            skill = None
        results.append({"name": name.strip()[:48], "level": skill})
        if len(results) == 2:
            break
    return results


def credentials_configured():
    """Report configuration only; never log or reveal credential values."""
    return bool(
        os.getenv("BLIZZARD_CLIENT_ID", "").strip()
        and os.getenv("BLIZZARD_CLIENT_SECRET", "").strip()
    )


def coverage(path):
    """Validate cached iLvl against the current canonical visible character."""
    initialise(path)
    with closing(sqlite3.connect(path, timeout=20)) as con, con:
        row = con.execute(
            "SELECT COUNT(*), "
            "SUM(CASE WHEN a.level BETWEEN 1 AND 60 "
            "AND a.character_name = c.name THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN a.ilvl BETWEEN 1 AND 250 "
            "AND a.character_name = c.name THEN 1 ELSE 0 END) "
            "FROM characters c LEFT JOIN character_armory_cache a "
            "ON a.character_id=c.character_id "
            "WHERE c.roster_visible=1"
        ).fetchone()
    return {
        "credentials": credentials_configured(),
        "visible": int(row[0] or 0),
        "levels": int(row[1] or 0),
        "ilvls": int(row[2] or 0),
    }


def candidates(path, now=None, limit=MAX_REFRESH, *, for_crafting=False,
               force=False):
    """Visible registrations and raid signups awaiting guild verification."""
    now = int(now if now is not None else time.time())
    if for_crafting:
        from . import crafting
        crafting.initialise(path)
    try:
        with closing(sqlite3.connect(path, timeout=20)) as con, con:
            con.row_factory = sqlite3.Row
            records = con.execute(
                "SELECT c.character_id,c.name,a.character_name,a.updated_at, "
                "a.level,a.ilvl,a.professions "
                "FROM characters c LEFT JOIN character_armory_cache a "
                "ON c.character_id=a.character_id "
                "LEFT JOIN guild_signup_checks q ON q.character_id=c.character_id "
                "AND q.name=c.name "
                "WHERE c.roster_visible=1 OR q.character_id IS NOT NULL "
                "ORDER BY q.character_id IS NULL,c.is_main DESC,c.character_id"
            ).fetchall()
            verified = set()
            if for_crafting:
                verified = {
                    entry[0] for entry in con.execute(
                        "SELECT DISTINCT character_id FROM craft_professions "
                        "WHERE recipe_count>=0"
                    )
                }
    except sqlite3.OperationalError:
        return []
    result = []
    # Oldest attempts first, avoiding starvation during repeated failures.
    records.sort(key=lambda row: row['updated_at'] or 0)
    for row in records:
        name = row["name"]
        if not slug(name):
            continue
        fresh = (
            row["character_name"] == name and row["updated_at"] is not None
            and now - row["updated_at"] < (
                INCOMPLETE_INTERVAL if (for_crafting or not row['level']
                    or not row['ilvl'] or not row['professions']
                    or row['professions'] == '[]') else CHECK_INTERVAL
            )
        )
        if not force and fresh and (not for_crafting or row["character_id"] in verified):
            continue
        result.append((row["character_id"], name))
        if len(result) >= limit:
            break
    return result


async def fetch_profile(session, token, name, *, diagnostics=None):
    """Only Blizzard's fixed EU host; never accept arbitrary link/redirect."""
    path = slug(name)
    if path is None:
        return None
    url = f"{HOST}/profile/wow/character/{path}"
    async with session.get(
        url, params={"namespace": NAMESPACE, "locale": "en_GB"},
        headers={"Authorization": "Bearer " + token}, allow_redirects=False,
    ) as response:
        if response.status == 404:
            if diagnostics is not None:
                diagnostics["outcome"] = "not_found"
            return None
        response.raise_for_status()
        profile = parse_character(await response.json(), name)
    if profile is None:
        if diagnostics is not None:
            diagnostics["outcome"] = "invalid_profile"
        return None
    if diagnostics is not None:
        diagnostics["outcome"] = "ok"
    # Professions are a separate endpoint. A 404 or temporary failure
    # does not invalidate the character's level or equipped item level.
    try:
        async with session.get(
            f"{HOST}/profile/wow/character/{path}/professions",
            params={"namespace": NAMESPACE, "locale": "en_GB"},
            headers={"Authorization": "Bearer " + token},
            allow_redirects=False,
        ) as response:
            if response.status == 200:
                profession_payload = await response.json()
                profile["profession_details"] = parse_professions(
                    profession_payload
                )
                # Only explicitly supplied known_recipes are treated as
                # verified character ownership; missing endpoints don't erase.
                profile["craft_snapshot"] = profession_payload
                entries = (profession_payload.get("primaries",
                           profession_payload.get("primary_professions"))
                           if isinstance(profession_payload, dict) else None)
                profile["professions_verified"] = isinstance(entries, list) and (
                    not entries or len(profile["profession_details"]) == len(entries))

    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        LOGGER.debug("Optional Blizzard professions unavailable: %s", name)
    try:
        async with session.get(
            f"{url}/quests/completed",
            params={"namespace": NAMESPACE, "locale": "en_GB"},
            headers={"Authorization": "Bearer " + token}, allow_redirects=False,
        ) as response:
            if response.status == 200:
                profile["ony_completed"] = attunement.parse(await response.json())
            elif response.status == 429:
                LOGGER.warning("Forever quest endpoint rate limited.")
                profile["quest_rate_limited"] = True
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        LOGGER.debug("Optional Blizzard quests unavailable: %s", name)
    return profile


def merge_professions(previous, name, profile):
    """Keep known skill points on partial responses; honour verified changes."""
    old = []
    if previous and previous[0] == name:
        try:
            decoded = json.loads(previous[1] or "[]")
            if isinstance(decoded, list):
                old = [p for p in decoded if isinstance(p, dict)
                       and isinstance(p.get("name"), str)]
        except (TypeError, ValueError):
            pass
    if not profile or not profile.get("professions_verified"):
        return old
    prior = {p["name"].casefold(): p.get("level") for p in old}
    return [{"name": p["name"],
             "level": p["level"] if p.get("level") is not None
             else prior.get(p["name"].casefold())}
            for p in profile["profession_details"]]


async def refresh(path, *, now=None, limit=MAX_REFRESH,
                  for_crafting=False, force=False, detailed=False,
                  throttle=0.0):
    """Blizzard profile sync; force bypasses TTL but never drops verified data.

    Return the historical successful-profile count by default. Detailed mode
    returns actual attempt/outcome counts for the private manual command.
    """
    report = {
        "eligible": 0, "attempted": 0, "updated": 0, "new_ilvls": 0,
        "changed_ilvls": 0, "unchanged_ilvls": 0, "missing_ilvl": 0,
        "not_found": 0, "invalid_profile": 0, "api_errors": 0,
        "skipped_invalid_name": 0, "auth_error": False,
        "rate_limited": False,
    }
    client_id = os.getenv("BLIZZARD_CLIENT_ID", "").strip()
    client_secret = os.getenv("BLIZZARD_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        LOGGER.info("Forever Armory sync unavailable: Blizzard credentials not configured.")
        report["auth_error"] = True
        return report if detailed else 0
    initialise(path)
    available = candidates(
        path, now=now, limit=limit, for_crafting=for_crafting, force=force
    )
    report["eligible"] = len(available)
    if detailed and force:
        # A missing or invalid full name cannot be used to address the API.
        report["skipped_invalid_name"] = max(
            0, coverage(path)["visible"] - len(available)
        )
    if not available:
        return report if detailed else 0
    now = int(now if now is not None else time.time())
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                TOKEN_URL,
                auth=aiohttp.BasicAuth(client_id, client_secret),
                data={"grant_type": "client_credentials"},
                allow_redirects=False,
            ) as response:
                response.raise_for_status()
                token = (await response.json()).get("access_token")
            if not isinstance(token, str) or not token:
                report["auth_error"] = True
                return report if detailed else 0
            updated = 0
            for index, (char_id, name) in enumerate(available):
                # Sequential profiles plus a bounded gap avoid API bursts.
                if index and throttle > 0:
                    await asyncio.sleep(min(float(throttle), 2.0))
                report["attempted"] += 1
                diagnostics = {} if detailed else None
                request_failed = False
                try:
                    if detailed:
                        profile = await fetch_profile(
                            session, token, name, diagnostics=diagnostics
                        )
                    else:
                        profile = await fetch_profile(session, token, name)
                except aiohttp.ClientResponseError as exc:
                    if exc.status == 429:
                        # Stop immediately rather than hammer a rate-limited API.
                        report["rate_limited"] = True
                        report["api_errors"] += 1
                        LOGGER.warning("Forever Armory rate limited; stopping refresh.")
                        break
                    LOGGER.warning("Forever Armory profile unavailable: %s", type(exc).__name__)
                    report["api_errors"] += 1
                    request_failed = True
                    profile = None
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                    LOGGER.warning("Forever Armory profile unavailable: %s", type(exc).__name__)
                    report["api_errors"] += 1
                    request_failed = True
                    profile = None

                if detailed and profile is None and not request_failed:
                    outcome = diagnostics.get("outcome", "invalid_profile")
                    report[outcome] += 1

                with closing(sqlite3.connect(path, timeout=20)) as con, con:
                    # Never transfer a cache record to a renamed/deleted character.
                    present = con.execute(
                        "SELECT 1 FROM characters WHERE character_id=? "
                        "AND name=? AND (roster_visible=1 OR EXISTS (SELECT 1 FROM "
                        "guild_signup_checks q WHERE q.character_id=characters.character_id "
                        "AND q.name=characters.name))", (char_id, name)
                    ).fetchone()
                    if not present:
                        continue
                    previous = con.execute(
                        "SELECT character_name, professions, ilvl, ony_completed "
                        "FROM character_armory_cache WHERE character_id=?",
                        (char_id,),
                    ).fetchone()
                    professions = merge_professions(previous, name, profile)
                    old_ilvl = (
                        previous[2] if previous and previous[0] == name else None
                    )
                    prior_ony = attunement.decode(previous[3]) if previous and previous[0] == name else None
                    current_ony = profile.get("ony_completed") if profile else None
                    merged_ony = attunement.merge(prior_ony, current_ony)
                    con.execute(
                        "INSERT INTO character_armory_cache "
                        "(character_id,character_name,level,race,guild,updated_at,"
                        "ilvl,professions,ony_completed) VALUES (?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(character_id) "
                        "DO UPDATE SET character_name=excluded.character_name,"
                        "level=CASE WHEN character_armory_cache.character_name=excluded.character_name "
                        "THEN COALESCE(excluded.level,character_armory_cache.level) ELSE excluded.level END,"
                        "race=excluded.race,guild=excluded.guild,updated_at=excluded.updated_at,"
                        "ilvl=CASE WHEN character_armory_cache.character_name=excluded.character_name "
                        "THEN COALESCE(excluded.ilvl,character_armory_cache.ilvl) ELSE excluded.ilvl END,"
                        "professions=excluded.professions,ony_completed=excluded.ony_completed",
                        (char_id, name, profile["level"] if profile else None,
                         profile["race"] if profile else "",
                         profile["guild"] if profile else "", now,
                         profile["ilvl"] if profile else None,
                         json.dumps(professions), attunement.encode(merged_ony)),
                    )
                    if profile and "guild" in profile:
                        from . import membership
                        membership.reconcile(con, char_id, name, profile["guild"])
                if profile and "craft_snapshot" in profile:
                    try:
                        from hyped_ogre.features.characters import crafting
                        crafting.initialise(path)
                        crafting.save_profile(
                            path, char_id, profile["craft_snapshot"], observed_at=now
                        )
                    except (sqlite3.Error, ValueError, TypeError):
                        LOGGER.warning(
                            "Crafting snapshot not saved for character %s", char_id
                        )
                if profile and profile.get("quest_rate_limited"):
                    report["rate_limited"] = True
                    break
                if profile is not None:
                    updated += 1
                    if detailed:
                        report["updated"] += 1
                        current = profile.get("ilvl")
                        if current is None:
                            report["missing_ilvl"] += 1
                        elif old_ilvl is None:
                            report["new_ilvls"] += 1
                        elif current == old_ilvl:
                            report["unchanged_ilvls"] += 1
                        else:
                            report["changed_ilvls"] += 1
            return report if detailed else updated
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        LOGGER.warning("Forever Armory credentials/API unavailable: %s", type(exc).__name__)
        report["auth_error"] = True
        return report if detailed else 0
