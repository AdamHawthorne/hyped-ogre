"""Bounded, read-only 2026 Hyped Warcraft Logs participation awards."""
import asyncio
from datetime import datetime, timezone
import math
import os
import re

import aiohttp

from . import armory, wrapped_events as awards
from .combat_consumes import CONSUMES, CONSUME_IDS, POTIONS, POTION_IDS
from ..raids.logs import API_HOST, WarcraftLogsClient, WCLReportError

# Same verified guild ID as the existing raid logs integration.
WCL_GUILD_ID = 834237
YEAR_START = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
YEAR_END = int(datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
MAX_REPORTS = 120
MAX_PAGES = 6
KILLS = "Logged boss kills (2026)"
PULLS = "Logged boss attempts (2026)"
HOURS = "Logged boss hours (2026)"
INDEX = """query WrappedReports($guild: Int!, $start: Float!, $end: Float!, $page: Int!) {
  reportData { reports(guildID: $guild, startTime: $start, endTime: $end, limit: 25, page: $page) {
    data { code startTime endTime } current_page has_more_pages
  } }
}"""
DETAIL = """query WrappedParticipants($code: String!) {
  reportData { report(code: $code, allowUnlisted: false) {
    code startTime endTime
    fights { id name encounterID startTime endTime kill inProgress size friendlyPlayers }
    masterData { actors { id name type subType } abilities { gameID name } }
  } }
}"""


SWEEPS = "Onyxia Tail Sweep hits (2026)"
TAIL = 15847
CASTS = """query WrappedCasts($code: String!, $left: Float!, $right: Float!, $filter: String!) {
  reportData { report(code: $code, allowUnlisted: false) {
    code events(dataType: Casts, startTime: $left, endTime: $right,
                filterExpression: $filter, limit: 10000) { data nextPageTimestamp }
  } }
}"""
DAMAGE = CASTS.replace("WrappedCasts", "WrappedSweeps").replace("dataType: Casts", "dataType: DamageTaken")
TAIL_FILTER = f"ability.id = {TAIL}"

FILTER = "ability.id in (" + ",".join(map(str, sorted(CONSUME_IDS))) + ")"


async def fetch_events(report, query, *, damage=False):
    """Read only tracked spells, in bounded pages. Never persist raw events."""
    code = report["code"]
    left, right = 0, report["endTime"] - report["startTime"]
    if not numeric(right) or right <= 0:
        raise WCLReportError("Missing report duration.")
    events = set()
    document, expression = (DAMAGE, TAIL_FILTER) if damage else (CASTS, FILTER)
    for _ in range(MAX_PAGES):
        data = await query(document, {"code": code, "left": left, "right": right, "filter": expression})
        source = data.get("report")
        if not isinstance(source, dict) or source.get("code") != code:
            raise WCLReportError("Missing cast report.")
        page = source.get("events")
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise WCLReportError("Missing cast events.")
        for event in page["data"]:
            if not isinstance(event, dict):
                raise WCLReportError("Invalid cast.")
            if event["type"] != ("damage" if damage else "cast"):
                continue
            stamp, actor, spell = event["timestamp"], event["targetID" if damage else "sourceID"], event["abilityGameID"]
            if not numeric(stamp) or type(actor) is not int or type(spell) is not int:
                raise WCLReportError("Invalid cast data.")
            if damage:
                if spell == TAIL:
                    # One connection per target and timestamp, even across page boundaries.
                    amount, absorbed = event.get("amount", 0), event.get("absorbed", 0)
                    if not numeric(amount) or not numeric(absorbed):
                        raise WCLReportError("Invalid Tail Sweep event.")
                    if amount > 0 or absorbed > 0 or event.get("overkill", 0) > 0:
                        events.add((stamp, actor))
            elif spell in CONSUME_IDS:
                events.add((stamp, actor, spell))
        cursor = page["nextPageTimestamp"]
        if cursor is None:
            report["tail_hits" if damage else "item_casts"] = events
            return
        if not numeric(cursor) or not left < cursor <= right:
            raise WCLReportError("Invalid cast cursor.")
        left = cursor
    raise WCLReportError("Cast page limit reached.")


async def fetch_casts(report, query):
    await fetch_events(report, query)


def participant_slug(name):
    return armory.slug(name) or armory.slug(str(name or "").replace("-", " "))


def onyxia(fight):
    return fight.get("encounterID") == 1084 or str(fight.get("name", "")).casefold() == "onyxia"


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def summarize(reports, roster):
    """Count boss participation only; never infer missing players or treat trash as bosses.

    Deduplicate reuploads per character and encounter when absolute fight
    intervals overlap substantially. Concurrent separate groups remain distinct.
    """
    matches = {}
    for name in roster:
        slug = armory.slug(name)
        if slug:
            matches.setdefault(slug, []).append(name)
    pulls = {}
    samples = {}
    include_sweeps = all("tail_hits" in r for r in reports if isinstance(r, dict))
    include_items = all("item_casts" in report for report in reports if isinstance(report, dict))
    for report in reports:
        if not isinstance(report, dict) or not numeric(report.get("startTime")):
            raise WCLReportError("Malformed report timestamp.")
        start = report["startTime"]
        master = report.get("masterData")
        if not isinstance(master, dict) or not isinstance(master.get("actors"), list):
            raise WCLReportError("Missing report actors.")
        actors = {}
        for actor in master["actors"]:
            if not isinstance(actor, dict) or str(actor.get("type", "")).casefold() != "player":
                continue
            names = matches.get(participant_slug(actor.get("name")), [])
            if len(names) == 1:
                actors[actor.get("id")] = names[0]
        fights = report.get("fights")
        if not isinstance(fights, list):
            raise WCLReportError("Missing report fights.")
        for fight in fights:
            if not isinstance(fight, dict):
                raise WCLReportError("Malformed report fight.")
            encounter = fight.get("encounterID")
            if not encounter or fight.get("inProgress") is not False:
                continue
            size = fight.get("size")
            players = fight.get("friendlyPlayers")
            if not isinstance(players, list):
                raise WCLReportError("Missing friendly player data.")
            if type(size) is int and size < 10:
                continue
            if type(size) is not int and len(set(players)) < 10:
                continue  # only raid-sized encounters, not 5-player dungeons
            left, right = fight.get("startTime"), fight.get("endTime")
            kill = fight.get("kill")
            if (not numeric(left) or not numeric(right)
                    or right <= left or not isinstance(players, list) or type(kill) is not bool):
                raise WCLReportError("Missing completed fight data.")
            counts = {}
            if include_items:
                for stamp, actor, spell in report["item_casts"]:
                    if actor in actors and actor in players and left <= stamp < right:
                        pair = counts.setdefault(actors[actor], [0, 0])
                        pair[0] += spell in POTION_IDS
                        pair[1] += 1
            hits = {}
            if include_sweeps and onyxia(fight):
                for stamp, actor in report["tail_hits"]:
                    if actor in actors and actor in players and left <= stamp < right:
                        name = actors[actor]
                        hits[name] = hits.get(name, 0) + 1
            left, right = start + left, start + right
            if not YEAR_START <= left < YEAR_END or right > YEAR_END:
                continue
            for actor in set(players).intersection(actors):
                name = actors[actor]
                stats = fight.get("stats", {}).get(actor)
                pulls.setdefault((name, encounter), []).append(
                    (left, right, kill, *counts.get(name, (0, 0)), hits.get(name, 0), stats))
    result = {}
    for (name, _), attempts in pulls.items():
        # Same participant + same encounter + substantially overlapping
        # absolute time = duplicate, even when a second log has different roster.
        unique = []
        for left, right, kill, pots, uses, taken, stats in sorted(attempts, key=lambda row: row[:2]):
            if unique:
                a, b, won, prev_pots, prev_uses, prev_taken, previous = unique[-1]
                overlap = min(b, right) - max(a, left)
                if overlap > 0 and overlap >= 0.5 * min(b-a, right-left):
                    unique[-1] = (min(a, left), max(b, right), won or kill,
                                  max(pots, prev_pots), max(uses, prev_uses), max(taken, prev_taken),
                                  previous | stats if previous is not None and stats is not None else None)
                    continue
            unique.append((left, right, kill, pots, uses, taken, stats))
        samples.setdefault(name, []).extend(row[-1] for row in unique)
        totals = result.setdefault(name, {KILLS: 0, PULLS: 0, HOURS: 0})
        totals[KILLS] += sum(row[2] for row in unique)
        totals[PULLS] += len(unique)
        totals[HOURS] += sum(b-a for a, b, *_ in unique)
        if include_sweeps:
            totals[SWEEPS] = totals.get(SWEEPS, 0) + sum(row[5] for row in unique)
        if include_items:
            for metric, index in ((POTIONS, 3), (CONSUMES, 4)):
                totals[metric] = totals.get(metric, 0) + sum(row[index] for row in unique)
    complete = {name: rows for name, rows in samples.items() if all(row is not None for row in rows)}
    for name, metrics in awards.totals(complete).items():
        result[name].update(metrics)
    for totals in result.values():
        totals[HOURS] = round(totals[HOURS] / 3_600_000, 1)
    return result


async def collect(roster, *, client=None, sweeps_only=False, death_review=False):
    """Accept complete event groups only. Preserve earlier groups on failure."""
    client = client or WarcraftLogsClient(os.getenv("WCL_CLIENT_ID", ""),
                                         os.getenv("WCL_CLIENT_SECRET", ""))
    if not client.configured:
        return {}, "Warcraft Logs credentials unavailable."
    rows = {}
    try:
        async with asyncio.timeout(85 if sweeps_only else 420), aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=12)
        ) as session:
            token = await client._authorise(session)

            remaining = 600

            async def query(document, variables):
                nonlocal remaining
                if not remaining:
                    raise WCLReportError("Request budget reached.")
                remaining -= 1
                async with session.post(
                    f"https://{API_HOST}/api/v2/client",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"query": document, "variables": variables},
                    allow_redirects=False,
                ) as response:
                    if response.status != 200:
                        raise WCLReportError("Warcraft Logs API unavailable.")
                    payload = await response.json()
                if not isinstance(payload, dict) or payload.get("errors"):
                    raise WCLReportError("Warcraft Logs query rejected.")
                data = (payload.get("data") or {}).get("reportData")
                if not isinstance(data, dict):
                    raise WCLReportError("Missing Warcraft Logs report data.")
                return data

            codes = set()
            for page in range(1, MAX_PAGES+1):
                data = await query(INDEX, {"guild": WCL_GUILD_ID, "start": YEAR_START,
                                           "end": YEAR_END, "page": page})
                index = data.get("reports")
                if (not isinstance(index, dict) or index.get("current_page") != page
                        or type(index.get("has_more_pages")) is not bool
                        or not isinstance(index.get("data"), list)):
                    raise WCLReportError("Incomplete report discovery.")
                for item in index["data"]:
                    code = item.get("code") if isinstance(item, dict) else None
                    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9]{8,32}", code):
                        raise WCLReportError("Invalid report code.")
                    codes.add(code)
                if len(codes) > MAX_REPORTS:
                    raise WCLReportError("Report safety limit reached.")
                if not index["has_more_pages"]:
                    break
            else:
                raise WCLReportError("Report pagination limit reached.")

            async def detail(code):
                report = (await query(DETAIL, {"code": code})).get("report")
                if not isinstance(report, dict) or report.get("code") != code:
                    raise WCLReportError("Report not public or unavailable.")
                return report

            reports = []
            codes = sorted(codes)
            for start in range(0, len(codes), 4):
                reports.extend(await asyncio.gather(*(detail(code) for code in codes[start:start+4])))
            rows = summarize(reports, roster)
            if not rows:
                return {}, "No matching logged raid participants found."
            status = f"Warcraft Logs: {len(codes)} public guild reports checked."
            lookups = () if death_review else ((True, "Swept Away"), (False, "Consumable awards"))
            for damage, label in lookups:
                if not damage and sweeps_only:
                    break
                selected = []
                for report in reports:
                    if damage and not any(onyxia(f) for f in report["fights"]):
                        report["tail_hits"] = set()
                    else:
                        selected.append(report)
                for start in range(0, len(selected), 4):
                    results = await asyncio.gather(
                        *(fetch_events(report, query, damage=damage)
                          for report in selected[start:start+4]), return_exceptions=True)
                    if any(isinstance(result, BaseException) for result in results):
                        status += f" {label} omitted due to incomplete data."
                        break
                else:
                    rows = summarize(reports, roster)
            if not sweeps_only:
                groups = []
                for report in reports:
                    fights = sorted((f for f in report["fights"] if f.get("encounterID")
                        and f.get("inProgress") is False and
                        (f["size"] if type(f.get("size")) is int else len(set(f["friendlyPlayers"]))) >= 10),
                        key=lambda f: f["startTime"])
                    if fights:
                        groups.append((report, fights))
                # A repair needs one complete detailed pass. Never merge a stale
                # pre-correction death count back into that result.
                for detailed in ((True,) if death_review else (False, True)):
                    for start in range(0, len(groups), 2):
                        batch = groups[start:start+2]
                        pages = await asyncio.gather(*(awards.stream(report, fights, query, detailed)
                                                       for report, fights in batch), return_exceptions=True)
                        if any(isinstance(page, BaseException) for page in pages):
                            label = "Damage, healing and resource" if detailed else "Raid event"
                            return rows, status + f" {label} awards incomplete and omitted."
                        for (_, fights), page in zip(batch, pages):
                            for fight, data in zip(fights, page):
                                if detailed and not death_review:
                                    for actor, metrics in data.items():
                                        fight["stats"][actor] = fight["stats"][actor] | metrics
                                else:
                                    fight["stats"] = dict(data)
                    rows = summarize(reports, roster)
                if death_review and (not groups or not any(
                        str(a.get("subType", "")).casefold() == "hunter"
                        for report, _ in groups for a in report["masterData"]["actors"]
                ) or not any(str(a.get("name", "")).casefold() in awards.HUNTER_ACTIONS
                             for report, _ in groups for a in report["masterData"].get("abilities") or ())):
                    return {}, "Hunter evidence unavailable."
                status += " Raid events checked."
            return rows, status
    except (WCLReportError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError):
        if rows:
            return rows, "Warcraft Logs participation loaded. Additional awards timed out."
        return {}, "Warcraft Logs incomplete or unavailable; raid awards omitted."
