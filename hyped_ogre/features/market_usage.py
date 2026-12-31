"""Aggregate public Warcraft Logs attached to completed raids, off the completion path."""

import asyncio
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

import aiohttp

from . import market_store as store
from .raids.logs import API_HOST, WarcraftLogsClient, WCLReportError, parse_report_url

KEY = "raid_consumption_v1"
WINDOW = 6
AGE = 28 * store.DAY
# Successful item-use spell IDs mapped to Forever items. Exclude buffs,
# damage, protection pots, multi-charge effects and permanent enchants.
SPELLS = {
    3223: 3826,  # Troll's Blood Elixir
    7844: 6373,  # Elixir of Fire Power
    9512: 7676,  # Thistle Tea
    11405: 9206,  # Elixir of Greater Strength
    11406: 9224,  # Potion of Demon Slaying
    11474: 9264,  # Elixir of Shadow Power
    13241: 10646,  # Goblin Sapper Charge
    16138: 12404,  # Dense Sharpening Stone
    17038: 12820,  # Winterfall Firewater
    17528: 13442,  # Mighty Rage Potion
    17530: 13443,  # Superior Mana Potion
    17531: 13444,  # Major Mana Potion
    17534: 13446,  # Major Healing Potion
    17538: 13452,  # Elixir of the Mongoose
    17539: 13454,  # Greater Arcane Elixir
    17540: 13455,  # Greater Stoneshield Potion
    17626: 13510,  # Flask of the Titans
    17627: 13511,  # Flask of Distilled Wisdom
    17628: 13512,  # Flask of Supreme Power
    19769: 15993,  # Thorium Grenade
    22756: 18262,  # Elemental Sharpening Stone
    23000: 18588,  # Ez-Thro Dynamite II
    23063: 18641,  # Dense Dynamite
    27869: 20520,  # Dark Rune
    25804: 21151,  # Rumsey Rum Black Label
    1245249: 247755,  # Elixir of Minor Force
    1250920: 250329,  # Elixir of the Phalanx
    1250926: 250333,  # Greater Cleric's Elixir
    1250931: 250335,  # Elixir of Greater Fortitude
    1250940: 250337,  # Elixir of the Owl
    1250941: 250338,  # Elixir of Sages
    1250944: 250340,  # Lesser Mageblood Elixir
    1250948: 250341,  # Greater Mageblood Elixir
    1250972: 250343,  # Elixir of Nature Power
    1251932: 250937,  # Major Spellblasting Potion
    1251940: 250943,  # Major Frenzy Potion
    1252559: 250955,  # Potion of Beast Slaying
    1269282: 260814,  # SAF-T Clever Dynamite
    1269270: 260816,  # EZ-Thro Thorium Grenade
    1269334: 260817,  # EZ-Thro Dark Bomb
    1293740: 274273,  # Flask of Natural Accuracy
    1293741: 274274,  # Flask of Natural Aggression
    1293742: 274275,  # Flask of Natural Precision
    1293743: 274276,  # Flask of Natural Swiftness
}
FILTER = "ability.id in (" + ",".join(map(str, sorted(SPELLS))) + ")"
DETAIL = """query RaidUsage($code: String!) {
 reportData { report(code: $code, allowUnlisted: false) {
   code startTime endTime
   fights { encounterID startTime inProgress friendlyPlayers }
   masterData { actors { id type name } }
 } }
}"""
CASTS = """query RaidUses($code: String!, $left: Float!, $right: Float!, $filter: String!) {
 reportData { report(code: $code, allowUnlisted: false) {
   code events(dataType: Casts, startTime: $left, endTime: $right,
               filterExpression: $filter, limit: 10000) { data nextPageTimestamp }
 } }
}"""


def completed(path, now):
    """Read committed archive rows only. Never create or write the raid database."""
    if not path.is_file():
        raise FileNotFoundError("Raid archive unavailable")
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as c:
        rows = c.execute(
            """SELECT wcl_url, second_wcl_url FROM raids
               WHERE archived_at IS NOT NULL AND archived_at != ''
               AND unixepoch(raid_at) BETWEEN ? AND ?
               AND (coalesce(wcl_url,'') != '' OR coalesce(second_wcl_url,'') != '')
               ORDER BY unixepoch(raid_at) DESC, raid_id DESC LIMIT 24""",
            (now - AGE, now),
        ).fetchall()
    codes = []
    for pair in rows:
        for url in pair:
            if not url:
                continue
            try:
                _, code, _ = parse_report_url(url)
            except WCLReportError:
                continue
            if code not in codes:
                codes.append(code)
    return codes[: 2 * WINDOW]


async def fetch(code, query):
    report = await query(DETAIL, {"code": code})
    start = report["startTime"]
    duration = report["endTime"] - start
    fights = [
        f
        for f in report["fights"]
        if f.get("encounterID", 0) and f.get("inProgress") is False
    ]
    if not fights or not 0 < duration <= store.DAY * 1000:
        raise WCLReportError("No finished encounters.")
    actors = {
        a["id"]: a["name"]
        for a in report["masterData"]["actors"]
        if a["type"] == "Player"
    }
    players = {i for f in fights for i in f["friendlyPlayers"] if i in actors}
    # Different uploads of the same pull may use different actor IDs.
    first = min(fights, key=lambda f: f["startTime"])
    roster = sorted(actors[i] for i in first["friendlyPlayers"] if i in actors)
    if not roster:
        raise WCLReportError("Missing player roster.")
    signature = hashlib.sha256(
        json.dumps([first["encounterID"], roster]).encode()
    ).hexdigest()
    left = 0
    events = set()
    for _ in range(6):
        source = await query(
            CASTS, dict(code=code, left=left, right=duration, filter=FILTER)
        )
        page = source["events"]
        if not isinstance(page["data"], list):
            raise WCLReportError("Invalid events.")
        for event in page["data"]:
            if event["type"] != "cast":
                continue
            stamp, actor, spell = (
                event["timestamp"],
                event["sourceID"],
                event["abilityGameID"],
            )
            if actor in players and spell in SPELLS and 0 <= stamp <= duration:
                events.add((stamp, actor, spell))
        cursor = page["nextPageTimestamp"]
        if cursor is None:
            if not events:
                raise WCLReportError("No tracked casts.")
            return dict(
                start=start / 1000,
                first=(start + first["startTime"]) / 1000,
                signature=signature,
                counts=dict(Counter(str(SPELLS[s]) for _, _, s in events)),
            )
        if not left < cursor <= duration:
            raise WCLReportError("Invalid page.")
        left = cursor
    raise WCLReportError("Incomplete event stream.")


async def download(client, code):
    async with asyncio.timeout(45), aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=12)
    ) as session:
        token = await client._authorise(session)

        async def query(document, variables):
            async with session.post(
                f"https://{API_HOST}/api/v2/client",
                headers={"Authorization": f"Bearer {token}"},
                json={"query": document, "variables": variables},
                allow_redirects=False,
            ) as response:
                response.raise_for_status()
                payload = await response.json()
            report = ((payload.get("data") or {}).get("reportData") or {}).get("report")
            if payload.get("errors") or not report or report.get("code") != code:
                raise WCLReportError("Incomplete or inaccessible report.")
            return report

        return await fetch(code, query)


def selected(cache, now):
    reports = []
    for row in sorted(cache.values(), key=lambda r: r.get("start", 0), reverse=True):
        if not row.get("counts") or not now - AGE <= row["start"] <= now:
            continue
        if any(
            row["signature"] == r["signature"] and abs(row["first"] - r["first"]) < 90
            for r in reports
        ):
            continue
        reports.append(row)
        if len(reports) == WINDOW:
            break
    return reports


def weights(c, now, fallback):
    row = c.execute("select v from report_settings where k=?", (KEY,)).fetchone()
    reports = selected(json.loads(row[0]), now) if row else []
    if not reports:
        return fallback, 0
    counts = Counter()
    for r in reports:
        counts.update({int(k): v for k, v in r["counts"].items()})
    return counts, len(reports)


def raid_path():
    default = "/data/raid_signup.db" if os.path.isdir("/data") else "raid_signup.db"
    return Path(os.getenv("RAID_DB_PATH", default))


async def sync(path, raids, client, now):
    """At most two new downloads per pass. Save finished aggregates and retry times only."""
    codes = await asyncio.to_thread(completed, raids, now)
    raw = await asyncio.to_thread(store.setting, path, KEY)
    old = json.loads(raw) if raw else {}
    cache = {code: old.get(code, {}) for code in codes}
    budget = 2
    for code in codes:
        row = cache[code]
        if not budget or not client.configured:
            break
        if row.get("retry", 0) > now or (row.get("counts") and "retry" not in row):
            continue
        budget -= 1
        try:
            data = await download(client, code)
            if not now - AGE <= data["start"] <= now:
                raise WCLReportError("Report outside the rolling window.")
        except (
            aiohttp.ClientError,
            TimeoutError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
        ):
            failures = row.get("failures", 0) + 1
            cache[code] = dict(
                row,
                failures=failures,
                retry=now + min(21600, 300 * 2 ** min(7, failures - 1)),
            )
        else:
            # Give a newly completed live upload one more pass after it settles.
            if not row.get("counts") and now - data["start"] < store.DAY:
                data["retry"] = now + 3600
            cache[code] = data
    if cache != old:
        await asyncio.to_thread(store.setting, path, KEY, json.dumps(cache))
    reports = selected(cache, now)
    sample = (
        f"{len(reports)} WCL reports · {sum(sum(r['counts'].values()) for r in reports):,} uses"
        if reports
        else "December fallback"
    )
    pending = sum(not r.get("counts") for r in cache.values())
    if not client.configured:
        return sample + " · WCL credentials unavailable"
    return sample + (f" · {pending} pending or unavailable" if pending else "")
