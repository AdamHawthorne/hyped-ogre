"""Public Components V2 Warcraft Logs panel, using existing raid URLs.

No new bot token, Guild ID or report discovery is needed. Leadership attaches a
report to a raid as before; /logs and /postlogs read the latest attached URL.
"""
from __future__ import annotations

from datetime import datetime

import asyncio
import logging
import os
import sqlite3
import time

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs import raid_signup as raid
from hyped_ogre.features.classrooms.config import GUILD_ID, LEADERSHIP_ROLE_ID
from . import logs

LOG = logging.getLogger(__name__)
WCL_GUILD_ID = 834237
LOGS_CHANNEL_ID = 1225009176204546170


def leadership(interaction: discord.Interaction) -> bool:
    if interaction.guild_id != GUILD_ID or interaction.guild is None:
        return False
    owner = int(os.getenv("OWNER_ID") or 0)
    return (
        interaction.user.id in (owner, interaction.guild.owner_id)
        or any(r.id == LEADERSHIP_ROLE_ID
               for r in getattr(interaction.user, "roles", ()))
    )


def latest_link() -> tuple[int, str] | None:
    with raid.database(raid.RAID_DB) as db:
        row = db.execute(
            "SELECT raid_id, wcl_url FROM raids "
            "WHERE wcl_url IS NOT NULL AND TRIM(wcl_url) <> '' "
            "ORDER BY raid_at DESC, raid_id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    try:
        _, _, canonical = logs.parse_report_url(row[1])
    except logs.WCLReportError:
        return None
    return int(row[0]), canonical


def recent_linked_reports(now_ms):
    """Only explicit Forever raid links from the last 72 hours; no historical flood."""
    with raid.database(raid.RAID_DB) as db:
        rows = db.execute(
            "SELECT raid_at, wcl_url FROM raids WHERE wcl_url IS NOT NULL "
            "AND TRIM(wcl_url) <> '' ORDER BY raid_at DESC LIMIT 20"
        ).fetchall()
    result = []
    for raid_at, url in rows:
        try:
            host, code, _ = logs.parse_report_url(url)
            date = datetime.fromisoformat(raid_at)
            if date.tzinfo is None:
                continue
            start = int(date.timestamp() * 1000)
        except (TypeError, ValueError, OverflowError):
            continue
        if host == logs.FOREVER_HOST and now_ms - 72 * 3600000 <= start <= now_ms:
            result.append({"code": code, "startTime": start, "endTime": -1, "linked": True})
    return result


def ensure_panel_table():
    with raid.database(raid.RAID_DB) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS raid_logs_panel ("
            "guild_id INTEGER PRIMARY KEY, "
            "channel_id INTEGER NOT NULL, message_id INTEGER NOT NULL)"
        )


def saved_panel():
    with raid.database(raid.RAID_DB) as db:
        return db.execute(
            "SELECT channel_id, message_id FROM raid_logs_panel WHERE guild_id=?",
            (GUILD_ID,)
        ).fetchone()


def remember_panel(channel_id: int, message_id: int):
    with raid.database(raid.RAID_DB) as db:
        db.execute(
            "INSERT INTO raid_logs_panel (guild_id,channel_id,message_id) "
            "VALUES (?,?,?) ON CONFLICT(guild_id) DO UPDATE SET "
            "channel_id=excluded.channel_id, message_id=excluded.message_id",
            (GUILD_ID, channel_id, message_id),
        )


def report_url_for(code):
    return f"https://{logs.FOREVER_HOST}/reports/{code}"


def ensure_discovery_table():
    with raid.database(raid.RAID_DB) as db:
        db.execute("CREATE TABLE IF NOT EXISTS wcl_discovery_config (id INTEGER PRIMARY KEY, cutoff INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS wcl_discovery_posts (code TEXT PRIMARY KEY, message_id INTEGER NOT NULL, end_ms INTEGER NOT NULL)")
        # Ignore historical uploads on first activation, while allowing a raid
        # that has already started within the last 15 minutes.
        db.execute("INSERT OR IGNORE INTO wcl_discovery_config VALUES (1, ?)",
                   (int(time.time() * 1000) - 15 * 60 * 1000,))


def discovery_cutoff():
    with raid.database(raid.RAID_DB) as db:
        return db.execute("SELECT cutoff FROM wcl_discovery_config WHERE id=1").fetchone()[0]


def discovery_posts():
    with raid.database(raid.RAID_DB) as db:
        return db.execute("SELECT code, message_id, end_ms FROM wcl_discovery_posts").fetchall()


def remember_discovery(code, message_id, end):
    with raid.database(raid.RAID_DB) as db:
        db.execute("INSERT INTO wcl_discovery_posts VALUES (?, ?, ?) "
                   "ON CONFLICT(code) DO UPDATE SET message_id=excluded.message_id, end_ms=excluded.end_ms",
                   (code, message_id, end))


def safe_label(value) -> str:
    return discord.utils.escape_mentions(
        discord.utils.escape_markdown(str(value or "").replace("\n", " ")[:90])
    )


def panel_text(raid_id: int | None, summary: dict | None, error: str = "", *, linked=False) -> str:
    if raid_id is None and summary is None and not linked:
        return ("## <Hyped> Logs\n"
                "No raid report has been linked yet. Leadership can add "
                "a Warcraft Logs URL when completing a raid.")
    if summary is None:
        reason = (
            "Warcraft Logs API credentials have not been configured."
            if "not set" in error else
            "Report statistics are currently unavailable."
        )
        return (
            "## <Hyped> Logs\n" + (f"**Raid #{raid_id}** · " if raid_id is not None else "") + "Warcraft Logs\n"
            f"{reason}\n-# Use View report to open the log."
        )
    fight = summary.get("latest_fight")
    latest = (
        f"{safe_label(fight['name'])} · {'Killed' if fight['kill'] else 'Wipe'}"
        if fight else "No completed boss pulls"
    )
    date = int(summary["report_start_ms"] / 1000)
    raid_label = f" · Raid #{raid_id}" if raid_id is not None else ""
    return (
        "## <Hyped> Logs\n"
        f"**{safe_label(summary['zone'])}** · <t:{date}:D>{raid_label}\n"
        f"**First pull:** {logs.local_clock(summary['first_pull_ms'])}　"
        f"**Last pull ended:** {logs.local_clock(summary['last_pull_ms'])}\n"
        f"**Boss kills:** {summary['kills']}　"
        f"**Pulls:** {summary['pulls']} ({summary['wipes']} wipes)\n"
        f"**Boss combat:** {logs.duration(summary['combat_ms'])}　"
        f"**Session:** {logs.duration(summary['raid_span_ms'])}\n"
        f"-# Latest encounter: {latest}"
    )


class LogsPanel(discord.ui.LayoutView):
    """A single V2 container with right-side art and working actions."""

    def __init__(self, cog, raid_id=None, summary=None, report_url=None, error=""):
        super().__init__(timeout=None)
        self.cog = cog
        self.report_url = report_url
        self.raid_id = raid_id
        sections = [discord.ui.Section(
            discord.ui.TextDisplay(panel_text(raid_id, summary, error, linked=bool(report_url))),
            accessory=discord.ui.Thumbnail(
                logs.WCL_IMAGE, description="Hyped Warcraft Logs image"
            ),
        )]
        if summary:
            rows = logs.boss_details(summary).splitlines()
            details = []
            length = 0
            for row in rows:
                if length + len(row) + 1 > 2500:
                    details.append("-# More encounters in the full report.")
                    break
                details.append(row)
                length += len(row) + 1
            sections.extend([
                discord.ui.Separator(),
                discord.ui.TextDisplay("**Boss breakdown**\n" + "\n".join(details)),
            ])
        self.add_item(discord.ui.Container(*sections, accent_color=logs.ACCENT))
        if report_url:
            controls = discord.ui.ActionRow()
            controls.add_item(discord.ui.Button(
                label="View report", url=report_url, style=discord.ButtonStyle.link
            ))
            self.add_item(controls)

    async def boss_breakdown(self, interaction: discord.Interaction):
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message("This panel belongs to Hyped.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            record, summary, error = await self.cog.snapshot(report_url=self.report_url)
            if not record:
                answer = "No raid logs have been linked."
            elif summary:
                answer = ("**<Hyped> · Boss pulls**\n"
                          + logs.boss_details(summary))
            else:
                answer = f"Boss breakdown unavailable. {error}"
        except (sqlite3.Error, logs.WCLReportError) as exc:
            LOG.warning("WCL boss breakdown failed: %s", exc)
            answer = "Unable to retrieve boss fights from Warcraft Logs."
        await interaction.followup.send(answer[:1950], ephemeral=True)

    async def refresh_report(self, interaction: discord.Interaction):
        if not leadership(interaction):
            await interaction.response.send_message(
                "Only Hyped Leadership can refresh the logs panel.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            record, summary, error = await self.cog.snapshot(force=True, report_url=self.report_url)
            url = record[1] if record else None
            if interaction.message:
                await interaction.message.edit(
                    view=LogsPanel(self.cog, record[0] if record else None, summary, url, error)
                )
            answer = "Logs refreshed." if summary else f"Report is linked, but stats unavailable: {error}"
        except (sqlite3.Error, discord.HTTPException, logs.WCLReportError) as exc:
            LOG.warning("WCL panel refresh failed: %s", exc)
            answer = "Unable to refresh logs at present."
        await interaction.followup.send(answer[:1900], ephemeral=True)


class LogsCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.client = logs.WarcraftLogsClient(
            os.getenv("WCL_CLIENT_ID", ""), os.getenv("WCL_CLIENT_SECRET", "")
        )
        self.cache = {}
        self.export_lock = asyncio.Lock()
        self.lock = asyncio.Lock()
        self._restyle_pending = set()
        self._saved_restyle_pending = False

    async def cog_load(self):
        if GUILD_ID and int(os.getenv("HYPED_GUILD_ID") or 0) == GUILD_ID:
            await asyncio.to_thread(ensure_panel_table)
            await asyncio.to_thread(ensure_discovery_table)
            # Existing public cards are edited in place on the first successful
            # refresh. Limit the backfill to the 25 most recent tracked reports.
            prior_posts = await asyncio.to_thread(discovery_posts)
            self._restyle_pending = {row[0] for row in sorted(
                prior_posts, key=lambda row: row[2], reverse=True
            )[:25]}
            self._saved_restyle_pending = bool(await asyncio.to_thread(saved_panel))
            self.maintenance.start()

    async def cog_unload(self):
        if self.maintenance.is_running():
            self.maintenance.cancel()

    async def snapshot(self, *, force=False, report_url=None):
        record = (None, report_url) if report_url else await asyncio.to_thread(latest_link)
        if not record:
            posts = await asyncio.to_thread(discovery_posts)
            if posts:
                latest = max(posts, key=lambda row: row[2])
                record = (None, report_url_for(latest[0]))
        if record is None:
            return None, None, ""
        _, url = record
        if not self.client.configured:
            return record, None, "WCL_CLIENT_ID and WCL_CLIENT_SECRET are not set."
        async with self.lock:
            cached = self.cache.get(url)
            if cached and not force and time.monotonic() - cached[0] < 600:
                return record, cached[1], ""
            try:
                summary = await self.client.fetch(url)
            except (logs.WCLReportError, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                LOG.warning("WCL report fetch failed for raid %s: %s", record[0], exc)
                if cached:
                    return record, cached[1], ""
                return record, None, str(exc)
            self.cache[url] = time.monotonic(), summary
            return record, summary, ""

    async def build_panel(self, *, force=False):
        record, summary, error = await self.snapshot(force=force)
        return LogsPanel(self, record[0] if record else None, summary,
                         record[1] if record else None, error)

    async def refresh_saved(self, *, force=False):
        prior = await asyncio.to_thread(saved_panel)
        if not prior:
            return False
        channel = self.bot.get_channel(int(prior[0])) or await self.bot.fetch_channel(int(prior[0]))
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
            return False
        message = await channel.fetch_message(int(prior[1]))
        await message.edit(view=await self.build_panel(force=force))
        return True

    async def discover_reports(self):
        reports = []
        if self.client.configured:
            try:
                reports = await self.client.discover(WCL_GUILD_ID)
            except (logs.WCLReportError, aiohttp.ClientError, asyncio.TimeoutError, OSError):
                LOG.warning("WCL guild discovery failed; checking explicitly linked reports", exc_info=True)
        elif not getattr(self, "_missing_wcl_logged", False):
            LOG.warning("WCL credentials missing; only explicitly linked reports can be posted")
            self._missing_wcl_logged = True
        now = int(time.time() * 1000)
        # A guild query outage must not prevent posting explicitly linked raid logs.
        by_code = {str(item.get("code") or ""): item for item in reports if isinstance(item, dict)}
        for item in await asyncio.to_thread(recent_linked_reports, now):
            by_code.setdefault(item["code"], item)
        known = {code: (message_id, end) for code, message_id, end
                 in await asyncio.to_thread(discovery_posts)}
        # Include already-published cards even if they have left the guild API
        # page. Do not create extra historical posts or discard old statistics.
        for code in self._restyle_pending & known.keys():
            by_code.setdefault(code, {"code": code, "startTime": 0,
                                      "endTime": known[code][1]})
        reports = list(by_code.values())
        if not reports:
            return
        cutoff = await asyncio.to_thread(discovery_cutoff)
        channel = self.bot.get_channel(LOGS_CHANNEL_ID) or await self.bot.fetch_channel(LOGS_CHANNEL_ID)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
            raise logs.WCLReportError("Configured logs channel is not a Hyped text channel.")
        for report in sorted(reports, key=lambda item: item.get("startTime") or 0):
            code = str(report.get("code") or "")
            url = report_url_for(code)
            try:
                logs.parse_report_url(url)
                start = int(report["startTime"])
                end = int(report["endTime"])
            except (ValueError, KeyError, TypeError):
                continue
            previous = known.get(code)
            linked = bool(report.get("linked"))
            restyle = code in self._restyle_pending
            if previous is None and start < cutoff and not linked:
                continue
            if previous and not restyle and linked and previous[1] >= 0:
                continue
            if previous and not restyle and previous[1] >= 0 and previous[1] == end and end < now - 20 * 60 * 1000:
                continue
            # Keep old completed posts immutable; a link-only post can be enriched later.
            if previous and not restyle and previous[1] >= 0 and not linked and end < now - 48 * 3600 * 1000:
                continue
            _, summary, error = await self.snapshot(force=True, report_url=url)
            if summary is None and previous:
                continue  # Never replace an existing detailed post with a degraded card.
            panel = LogsPanel(self, summary=summary, report_url=url, error=error)
            recorded_end = (int(summary["report_end_ms"]) if summary else -1)
            if previous:
                try:
                    message = await channel.fetch_message(previous[0])
                except discord.NotFound:
                    self._restyle_pending.discard(code)
                    continue
                await message.edit(view=panel)
            else:
                # Recover a message sent immediately before a process crash.
                message = None
                async for candidate in channel.history(limit=100):
                    if candidate.author.id != self.bot.user.id:
                        continue
                    if any(getattr(child, "url", None) == url
                           for component in candidate.components
                           for child in getattr(component, "children", ())):
                        message = candidate
                        break
                if message:
                    await message.edit(view=panel)
                else:
                    message = await channel.send(view=panel, allowed_mentions=discord.AllowedMentions.none())
            await asyncio.to_thread(remember_discovery, code, message.id, recorded_end)
            self._restyle_pending.discard(code)

    @tasks.loop(seconds=60)
    async def maintenance(self):
        try:
            await self.discover_reports()
        except (discord.HTTPException, sqlite3.Error, logs.WCLReportError, aiohttp.ClientError, asyncio.TimeoutError, OSError):
            LOG.warning("Warcraft Logs board refresh delayed", exc_info=True)
        if self._saved_restyle_pending:
            try:
                # Refresh only the already-saved manual board; never repost it
                # as part of migration. Ordinary reports use discovery above.
                if await self.refresh_saved(force=True):
                    self._saved_restyle_pending = False
            except (discord.HTTPException, sqlite3.Error, logs.WCLReportError):
                LOG.warning("Saved Warcraft Logs board restyle delayed", exc_info=True)

    @maintenance.before_loop
    async def before_maintenance(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="logexport", description="Private Warcraft Logs export for analysis")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    @app_commands.describe(report="Public Warcraft Logs report URL; omit to use latest linked Hyped report",
                           fight_id="Optional fight ID for a smaller export")
    async def log_export(self, interaction: discord.Interaction, report: str = "", fight_id: int | None = None):
        from hyped_ogre.features.startup_greeting import OGRE_CONTROL_CHANNEL_ID
        from .log_export import export_report

        if not leadership(interaction) or interaction.channel_id != OGRE_CONTROL_CHANNEL_ID:
            await interaction.response.send_message("Only Leadership in the private Ogre channel can export logs.", ephemeral=True)
            return
        if self.export_lock.locked():
            await interaction.response.send_message("An export is already running.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with self.export_lock:
            try:
                if not report:
                    linked = await asyncio.to_thread(latest_link)
                    if not linked:
                        raise logs.WCLReportError("No linked Hyped report; supply a report URL.")
                    report = linked[1]
                code, archive, fights, events = await asyncio.wait_for(
                    export_report(self.client, report, fight_id,
                                  max_bytes=min(interaction.guild.filesize_limit, 24_000_000)),
                    timeout=180)
                await interaction.followup.send(
                    f"Exported {fights} completed boss pulls and {events:,} events. "
                    "Download the ZIP for analysis.",
                    file=discord.File(archive, filename=f"wcl-{code}.zip"), ephemeral=True)
            except logs.WCLReportError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, sqlite3.Error, discord.HTTPException):
                LOG.exception("Private WCL export failed")
                await interaction.followup.send("Export failed or timed out. Try a single fight ID.", ephemeral=True)


    @app_commands.command(name="logs", description="Show Hyped's latest Warcraft Logs raid report")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def show_logs(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        try:
            panel = await self.build_panel()
        except (sqlite3.Error, logs.WCLReportError):
            LOG.exception("Could not render Warcraft Logs")
            await interaction.followup.send("Ogre cannot read the linked raid report.", ephemeral=True)
            return
        await interaction.followup.send(view=panel, ephemeral=True)

    @app_commands.command(name="postlogs", description="Post or update the public Hyped Warcraft Logs board")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def post_logs(self, interaction: discord.Interaction):
        if not leadership(interaction) or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Only Hyped Leadership can post logs.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            prior = await asyncio.to_thread(saved_panel)
            if prior and int(prior[0]) == interaction.channel.id:
                try:
                    if await self.refresh_saved(force=True):
                        await interaction.followup.send(
                            "Updated the existing logs board.", ephemeral=True
                        )
                        return
                except discord.NotFound:
                    # Someone deleted the old message. Repair the saved reference
                    # by posting a replacement rather than trapping Leadership.
                    LOG.info("Saved logs board was deleted; creating a replacement.")
            panel = await self.build_panel(force=True)
            message = await interaction.channel.send(view=panel)
            await asyncio.to_thread(remember_panel, interaction.channel.id, message.id)
            await interaction.followup.send(
                f"Posted the [Hyped Logs board]({message.jump_url}).", ephemeral=True
            )
        except (discord.HTTPException, sqlite3.Error, logs.WCLReportError) as exc:
            LOG.warning("Could not publish Warcraft Logs panel: %s", exc, exc_info=True)
            await interaction.followup.send("Could not post logs. Try again shortly.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(LogsCog(bot))
