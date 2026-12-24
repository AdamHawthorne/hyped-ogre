"""Bounded, read-only 2026 Hyped Warcraft Logs participation awards."""
import asyncio
from datetime import datetime, timezone
import math
import os
import re

import aiohttp

from . import armory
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
    fights { encounterID startTime endTime kill inProgress size friendlyPlayers }
    masterData { actors { id name type } }
  } }
}"""


def participant_slug(name):
    return armory.slug(name) or armory.slug(str(name or "").replace("-", " "))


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
            left, right = start + left, start + right
            if not YEAR_START <= left < YEAR_END or right > YEAR_END:
                continue
            for name in {actors[p] for p in players if p in actors}:
                pulls.setdefault((name, encounter), []).append((left, right, kill))
    result = {}
    for (name, _), attempts in pulls.items():
        # Same participant + same encounter + substantially overlapping
        # absolute time = duplicate, even when a second log has different roster.
        unique = []
        for left, right, kill in sorted(attempts):
            if unique:
                a, b, won = unique[-1]
                overlap = min(b, right) - max(a, left)
                if overlap > 0 and overlap >= 0.5 * min(b-a, right-left):
                    unique[-1] = (min(a, left), max(b, right), won or kill)
                    continue
            unique.append((left, right, kill))
        totals = result.setdefault(name, {KILLS: 0, PULLS: 0, HOURS: 0})
        totals[KILLS] += sum(kill for _, _, kill in unique)
        totals[PULLS] += len(unique)
        totals[HOURS] += sum(b-a for a, b, _ in unique)
    for totals in result.values():
        totals[HOURS] = round(totals[HOURS] / 3_600_000, 1)
    return result


async def collect(roster, *, client=None):
    """All-or-nothing pilot: incomplete discovery or detail fetch omits raid awards."""
    client = client or WarcraftLogsClient(os.getenv("WCL_CLIENT_ID", ""),
                                         os.getenv("WCL_CLIENT_SECRET", ""))
    if not client.configured:
        return {}, "Warcraft Logs credentials unavailable."
    try:
        async with asyncio.timeout(85), aiohttp.ClientSession(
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
            return rows, f"Warcraft Logs: {len(codes)} public guild reports checked."
    except (WCLReportError, aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError):
        return {}, "Warcraft Logs incomplete or unavailable; raid awards omitted."
