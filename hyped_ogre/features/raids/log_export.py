"""Bounded, private Warcraft Logs event export; no production writes."""
from __future__ import annotations

import csv
import io
import json
import zipfile

import aiohttp

from .logs import WCLReportError, parse_report_url, summarize_report

INDEX = """query ExportIndex($code: String!) {
  reportData { report(code: $code, allowUnlisted: false) {
    code title startTime endTime zone { name }
    fights { id encounterID name startTime endTime kill inProgress bossPercentage
      friendlyPlayers friendlySpecs friendlyItemLevels }
    masterData { actors { id name type subType petOwner } abilities { gameID name } }
  } }
}"""
EVENTS = """query ExportEvents($code: String!, $fight: Int!, $start: Float!, $end: Float!) {
  reportData { report(code: $code, allowUnlisted: false) {
    events(fightIDs: [$fight], startTime: $start, endTime: $end, dataType: All,
      limit: 10000, useActorIDs: true) { data nextPageTimestamp }
  } }
}"""
MAX_PAGES = 250
MAX_EVENTS = 750_000
MAX_RAW_BYTES = 120_000_000


def csv_data(rows, fields):
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ("'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v)
                         for k, v in row.items()})
    return out.getvalue()


async def export_report(client, url, fight_id=None, *, max_bytes=8_000_000):
    host, code, canonical = parse_report_url(url)
    if host not in {"forever.warcraftlogs.com", "www.warcraftlogs.com", "warcraftlogs.com"}:
        raise WCLReportError("Only Forever and main Warcraft Logs links are supported.")
    if not client.configured:
        raise WCLReportError("Warcraft Logs credentials are not configured.")
    endpoint = "https://www.warcraftlogs.com/api/v2/client"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session:
        token = await client._authorise(session)

        async def query(document, variables):
            async with session.post(endpoint, headers={"Authorization": f"Bearer {token}"},
                                    json={"query": document, "variables": variables},
                                    allow_redirects=False) as response:
                if response.status != 200:
                    raise WCLReportError(f"Export API returned HTTP {response.status}.")
                payload = await response.json()
            if payload.get("errors"):
                raise WCLReportError("Warcraft Logs rejected the export query.")
            report = ((payload.get("data") or {}).get("reportData") or {}).get("report")
            if not isinstance(report, dict):
                raise WCLReportError("Report is unavailable or not public.")
            return report

        report = await query(INDEX, {"code": code})
        summary = summarize_report(report, canonical)
        fights = sorted((f for f in report.get("fights") or []
                         if f.get("encounterID") and not f.get("inProgress")
                         and f.get("endTime", 0) > f.get("startTime", 0)),
                        key=lambda f: f["startTime"])
        if fight_id is not None:
            fights = [f for f in fights if f["id"] == fight_id]
        if not fights:
            raise WCLReportError("No completed boss encounters match this selection.")
        master = report.get("masterData") or {}
        actors = {a["id"]: a for a in master.get("actors") or []}
        compositions = []
        for f in fights:
            specs = f.get("friendlySpecs") or []
            levels = f.get("friendlyItemLevels") or []
            for i, actor_id in enumerate(f.get("friendlyPlayers") or []):
                actor = actors.get(actor_id, {})
                compositions.append({"fight_id": f["id"], "boss": f["name"], "actor_id": actor_id,
                    "name": actor.get("name"), "class": actor.get("subType"),
                    "spec": specs[i] if i < len(specs) else None,
                    "item_level": levels[i] if i < len(levels) else None})
        output = io.BytesIO()
        pages = total = raw_bytes = 0
        counts = {}
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("report.json", json.dumps(report, ensure_ascii=False))
            archive.writestr("encounters.csv", csv_data(fights, [
                "id", "encounterID", "name", "startTime", "endTime", "kill", "bossPercentage"]))
            archive.writestr("compositions.csv", csv_data(compositions, [
                "fight_id", "boss", "actor_id", "name", "class", "spec", "item_level"]))
            for f in fights:
                cursor = f["startTime"]
                count = 0
                with archive.open(f"events/fight-{f['id']}.ndjson", "w") as events:
                    while True:
                        pages += 1
                        if pages > MAX_PAGES:
                            raise WCLReportError("Export page limit reached; select a single fight.")
                        response = await query(EVENTS, {"code": code, "fight": f["id"],
                            "start": cursor, "end": f["endTime"]})
                        page = response.get("events")
                        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
                            raise WCLReportError("Event page is missing or malformed.")
                        for event in page["data"]:
                            if not isinstance(event, dict):
                                raise WCLReportError("Unexpected event shape.")
                            line = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
                            total += 1
                            count += 1
                            raw_bytes += len(line)
                            if total > MAX_EVENTS or raw_bytes > MAX_RAW_BYTES:
                                raise WCLReportError("Export size limit reached; select a single fight.")
                            events.write(line)
                        next_cursor = page.get("nextPageTimestamp")
                        if next_cursor is None:
                            break
                        if (not isinstance(next_cursor, (int, float)) or
                                not cursor < next_cursor <= f["endTime"]):
                            raise WCLReportError("Invalid pagination cursor; export stopped.")
                        cursor = next_cursor
                counts[str(f["id"])] = count
            archive.writestr("manifest.json", json.dumps({
                "format_version": 1, "report_url": canonical, "scope": "completed boss pulls",
                "fight_ids": [f["id"] for f in fights], "event_counts": counts,
                "event_pages": pages, "total_events": total,
                "timestamps": "milliseconds relative to report start",
                "limitations": ["No trash or downtime events", "Specs as reported by WCL, not inferred roles",
                                "Event data limited to what WCL exposes"],
                "summary": summary}, ensure_ascii=False, indent=2))
        if output.tell() > max_bytes:
            raise WCLReportError("ZIP exceeds the attachment limit; select a single fight.")
        output.seek(0)
        return code, output, len(fights), total
