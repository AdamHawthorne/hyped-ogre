"""Warcraft Logs v2 retrieval and boss-only raid summaries."""
from __future__ import annotations

import re
import time
from collections import OrderedDict
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

GUILD_REPORTS = """query HypedGuildReports($guild: Int!) {
  reportData { reports(guildID: $guild, limit: 25) {
    data { code title startTime endTime }
  } }
}"""
FOREVER_HOST = "forever.warcraftlogs.com"
API_HOST = "www.warcraftlogs.com"


def api_host(report_host: str) -> str:
    """Forever report URLs use the main Warcraft Logs public API."""
    return API_HOST if report_host in {FOREVER_HOST, "warcraftlogs.com"} else report_host
WCL_IMAGE = "https://i.vgy.me/dy0EEH.png"
ACCENT = 0xB84A3A
UK = ZoneInfo("Europe/London")
REPORT_RE = re.compile(r"^/reports/([A-Za-z0-9]{8,32})/?$")
GRAPHQL = """query HypedRaidReport($code: String!) {
  reportData {
    report(code: $code, allowUnlisted: false) {
      code title startTime endTime zone { name }
      fights { id encounterID name startTime endTime kill inProgress
               bossPercentage fightPercentage }
    }
  }
}"""


class WCLReportError(ValueError):
    """Unusable URL, missing report or unavailable public report."""


def parse_report_url(value: str) -> tuple[str, str, str]:
    """Return an approved API host, report code and canonical browser URL."""
    raw = str(value or "").strip()
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        if parts.port is not None:
            raise ValueError("Ports are not supported")
    except ValueError as exc:
        raise WCLReportError("Invalid Warcraft Logs report link.") from exc
    match = REPORT_RE.fullmatch(parts.path)
    if (parts.scheme != "https" or not host
            or not (host == "warcraftlogs.com" or host.endswith(".warcraftlogs.com"))
            or parts.username is not None or parts.password is not None
            or not match or len(raw) > 500):
        raise WCLReportError("Use a Warcraft Logs HTTPS link ending /reports/REPORTCODE.")
    return host, match.group(1), f"https://{host}/reports/{match.group(1)}"


def summarize_report(report: dict, report_url: str) -> dict:
    """Calculate boss metrics, omitting trash and in-progress fights.

    Report timestamps are UNIX milliseconds; fight timestamps are offsets
    relative to report start. Boss time is not the report recording window.
    """
    if not isinstance(report, dict) or not report.get("code"):
        raise WCLReportError("Report data is unavailable.")
    try:
        report_start = int(report["startTime"])
        report_end = int(report["endTime"])
    except (KeyError, ValueError, TypeError) as exc:
        raise WCLReportError("Report timestamps are unavailable.") from exc
    if report_end < report_start:
        raise WCLReportError("Report timestamps are inconsistent.")

    attempts = []
    for fight in report.get("fights") or ():
        if not isinstance(fight, dict) or not fight.get("encounterID"):
            continue
        if fight.get("inProgress") is True:
            continue
        try:
            start, end = int(fight["startTime"]), int(fight["endTime"])
            encounter_id = int(fight["encounterID"])
        except (KeyError, TypeError, ValueError):
            continue
        if start < 0 or end <= start:
            continue
        attempts.append({
            "id": fight.get("id"), "encounter_id": encounter_id,
            "name": str(fight.get("name") or "Unknown boss"),
            "start": start, "end": end, "kill": fight.get("kill") is True,
            "boss_percentage": fight.get("bossPercentage"),
        })
    attempts.sort(key=lambda fight: (fight["start"], fight["end"]))
    bosses = OrderedDict()
    for fight in attempts:
        boss = bosses.setdefault(fight["encounter_id"], {
            "encounter_id": fight["encounter_id"], "name": fight["name"],
            "pulls": 0, "killed": False, "best_remaining": None,
            "last_fight_id": None,
        })
        boss["pulls"] += 1
        boss["last_fight_id"] = fight["id"]
        boss["killed"] |= fight["kill"]
        pct = fight["boss_percentage"]
        if (not fight["kill"] and isinstance(pct, (int, float))
                and 0 <= pct <= 100):
            boss["best_remaining"] = (
                float(pct) if boss["best_remaining"] is None
                else min(boss["best_remaining"], float(pct))
            )

    first = report_start + attempts[0]["start"] if attempts else None
    last = report_start + max(f["end"] for f in attempts) if attempts else None
    return {
        "code": report["code"], "url": report_url,
        "title": str(report.get("title") or "Warcraft Logs"),
        "zone": (report.get("zone") or {}).get("name") or "Raid report",
        "report_start_ms": report_start, "report_end_ms": report_end,
        "first_pull_ms": first, "last_pull_ms": last,
        "raid_span_ms": max(0, last - first) if first is not None else None,
        "combat_ms": sum(f["end"] - f["start"] for f in attempts),
        "pulls": len(attempts),
        "wipes": sum(not f["kill"] for f in attempts),
        "kills": sum(b["killed"] for b in bosses.values()),
        "bosses": list(bosses.values()),
        "latest_fight": attempts[-1] if attempts else None,
    }


def local_clock(instant_ms: int | None) -> str:
    if instant_ms is None:
        return "—"
    return datetime.fromtimestamp(instant_ms / 1000, UK).strftime("%H:%M")


def duration(milliseconds: int | None) -> str:
    if milliseconds is None:
        return "—"
    minutes = max(0, int(milliseconds) // 60000)
    hours, mins = divmod(minutes, 60)
    return f"{hours}h {mins:02d}m" if hours else f"{mins}m"


def boss_details(summary: dict) -> str:
    """Compact Discord-safe per-boss breakdown."""
    rows = []
    for boss in summary.get("bosses", []):
        name = boss["name"].replace(chr(96), "'").replace("@", "＠")[:70]
        if boss["killed"]:
            result = "Killed"
        elif boss["best_remaining"] is not None:
            result = f"Best {boss['best_remaining']:.1f}% HP"
        else:
            result = "Not killed"
        count = boss["pulls"]
        rows.append(f"**{name}** · {count} pull{'s' if count != 1 else ''} · {result}")
    return "\n".join(rows) or "No completed boss pulls have been recorded."


class WarcraftLogsClient:
    """Small authenticated client with an in-memory OAuth token cache."""

    def __init__(self, client_id: str, client_secret: str):
        self.client_id = str(client_id or "")
        self.client_secret = str(client_secret or "")
        self._token = None
        self._expiry = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    async def _authorise(self, session) -> str:
        import aiohttp
        if self._token and time.monotonic() < self._expiry:
            return self._token
        async with session.post(
            "https://www.warcraftlogs.com/oauth/token",
            auth=aiohttp.BasicAuth(self.client_id, self.client_secret),
            data={"grant_type": "client_credentials"},
        ) as response:
            if response.status != 200:
                raise WCLReportError(f"Warcraft Logs authentication failed ({response.status}).")
            payload = await response.json()
        token = payload.get("access_token")
        if not token:
            raise WCLReportError("Warcraft Logs did not return an access token.")
        self._token = token
        self._expiry = time.monotonic() + max(30, int(payload.get("expires_in") or 3600) - 120)
        return token

    async def fetch(self, report_url: str) -> dict:
        import aiohttp
        host, code, canonical = parse_report_url(report_url)
        if not self.configured:
            raise WCLReportError("WCL_CLIENT_ID and WCL_CLIENT_SECRET are not set.")
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            token = await self._authorise(session)
            async with session.post(
                f"https://{api_host(host)}/api/v2/client",
                headers={"Authorization": f"Bearer {token}"},
                json={"query": GRAPHQL, "variables": {"code": code}},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise WCLReportError(f"Warcraft Logs API error ({response.status}).")
                payload = await response.json()
        if payload.get("errors"):
            raise WCLReportError("Warcraft Logs rejected the report query.")
        report = ((payload.get("data") or {}).get("reportData") or {}).get("report")
        if not report:
            raise WCLReportError("This report is missing, private, or inaccessible.")
        return summarize_report(report, canonical)

    async def discover(self, guild_id: int) -> list[dict]:
        import aiohttp
        if not self.configured:
            return []
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
            token = await self._authorise(session)
            async with session.post(
                f"https://{API_HOST}/api/v2/client",
                headers={"Authorization": f"Bearer {token}"},
                json={"query": GUILD_REPORTS, "variables": {"guild": guild_id}},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise WCLReportError(f"Guild report discovery failed ({response.status}).")
                payload = await response.json()
        if payload.get("errors"):
            raise WCLReportError("Guild report discovery query rejected.")
        page = ((payload.get("data") or {}).get("reportData") or {}).get("reports")
        if not isinstance(page, dict):
            raise WCLReportError("Guild report list unavailable.")
        return page.get("data") or []
