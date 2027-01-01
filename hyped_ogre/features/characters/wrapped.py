"""Private Hyped Wrapped previews. Only Blizzard character lifetime counters."""
import asyncio
import csv
from dataclasses import dataclass, field, replace
import io
import logging
import math
import os
import time

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..classrooms.config import GUILD_ID
from . import armory, guild_craft_sync as census, wrapped_v2 as v2, wrapped_raids, wrapped_chat

# English labels from the Forever Statistics tab. Do not infer absent values.
METRICS = (
    "Total deaths", "Deaths from falling", "Deaths from drowning",
    "Deaths from fire and lava", "Total deaths from other players",
    "Total raid and dungeon deaths", "Rebirthed by druids",
    "Summons accepted", "Flight paths taken", "Number of times hearthed",
    "Critters killed", "Quests abandoned", "Quests completed", "Total kills",
    "Total 5-player dungeons entered", "Need rolls made on loot",
    "Greed rolls made on loot", "Epic items looted", "Fish caught",
    "Beverages consumed", "Healthstones used", "Health potions consumed",
    "Times camped", "Total Honorable Kills", "Duels won",
)
DEATHS = METRICS[0]
BY_NAME = {label.casefold(): label for label in METRICS}
BY_NAME["total honourable kills"] = "Total Honorable Kills"
HIGHLIGHTS = ("Deaths from falling", "Summons accepted", "Critters killed",
              "Quests abandoned", "Need rolls made on loot", "Fish caught",
              "Beverages consumed", "Times camped")
BATCH = 4
TTL = 900


class Unavailable(Exception):
    """Safe error text for the requesting Discord member."""


def parse_counters(payload, member, *, discover=False):
    if not isinstance(payload, dict):
        return {}
    char = payload.get("character")
    if char is not None:
        if not isinstance(char, dict) or char.get("id", member["id"]) != member["id"]:
            return {}
        if char.get("slug") and str(char["slug"]).lower() != member["slug"]:
            return {}
        if char.get("name") and char.get("surname"):
            if armory.slug(f"{char['name']} {char['surname']}") != member["slug"]:
                return {}

    result = {}
    pending = [payload]
    while pending:
        node = pending.pop()
        for key in ("categories", "sub_categories"):
            children = node.get(key)
            if isinstance(children, list):
                pending.extend(item for item in children if isinstance(item, dict))
        stats = node.get("statistics")
        if not isinstance(stats, list):
            continue
        for item in stats:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if isinstance(name, dict):
                name = name.get("en_GB") or name.get("en_US")
            label = " ".join(name.split()) if isinstance(name, str) else ""
            key = BY_NAME.get(label.casefold())
            known = key is not None
            if discover and not key and label:
                ident = item.get("id")
                # IDs distinguish repeated labels in different categories.
                key = f"{label} [{ident}]" if type(ident) is int else label
            value = item.get("quantity")
            # Forever serialises counts as JSON doubles, even for deaths.
            # Never truncate fractions or treat a boolean as a counter.
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if key and (type(value) is int or (discover and not known and
                    type(value) is float and math.isfinite(value))) and value >= 0:
                result[key] = value
    if discover:
        food = [key for key in result if v2.base_metric(key) == "food eaten"]
        if len(food) == 1:
            result["Food eaten"] = result.pop(food[0])
    if discover and (combined := v2.chemical(result)) is not None:
        result[v2.CHEMICAL] = combined
    if discover and (bosses := v2.dungeon_counts(result)):
        result[v2.DUNGEON_KILLS] = sum(bosses.values())
    return result


@dataclass
class Snapshot:
    rows: dict
    stamp: int
    warning: str = ""
    members: dict = field(default_factory=dict)
    raid_rows: dict = field(default_factory=dict)
    chat_leaders: list = field(default_factory=list)

    def records(self, name):
        return {**self.rows.get(name, {}), **self.raid_rows.get(name, {})}

    def ranking(self, metric):
        if metric == wrapped_chat.CHAT and self.chat_leaders:
            return self.chat_leaders
        return sorted(((name, row[metric]) for name, row in
                       ((name, self.records(name)) for name in self.rows)
                       if metric in row), key=lambda pair: (pair[1] if metric == v2.events.IMMORTAL else -pair[1], pair[0].casefold()))


async def fetch_one(session, headers, params, member):
    url = f"{armory.HOST}/profile/wow/character/{member['slug']}/achievements/statistics"
    try:
        async with session.get(url, headers=headers, params=params,
                               allow_redirects=False) as response:
            if response.status != 200:
                return response.status, {}
            return 200, parse_counters(await response.json(), member, discover=True)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return 0, {}


async def scan():
    if not armory.credentials_configured():
        raise Unavailable("Ogre’s Blizzard credentials are missing.")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as session:
        token = await census.access_token(session)
        if not isinstance(token, str) or not token:
            raise Unavailable("Blizzard authentication failed. Please try again later.")
        headers = {"Authorization": "Bearer " + token}
        params = {"namespace": armory.NAMESPACE, "locale": "en_GB"}
        members = await census.fetch_members(session, headers, params)
        if not members:
            raise Unavailable("Could not verify the Hyped roster on Blizzard EU.")
        rows = {m["name"]: {} for m in members}
        eligible = [m for m in members if type(m["level"]) is not int or m["level"] >= 10]
        warning = ""
        responses = 0
        attempted = 0
        deadline = time.monotonic() + 240
        for start in range(0, len(eligible), BATCH):
            if time.monotonic() >= deadline:
                warning = "Partial scan. The request timed out."
                break
            batch = eligible[start:start + BATCH]
            results = await asyncio.gather(*(fetch_one(session, headers, params, m)
                                             for m in batch))
            for member, (status, counters) in zip(batch, results):
                attempted += 1
                responses += int(status == 200)
                rows[member["name"]] = counters
                if status == 429:
                    warning = "Partial scan. Blizzard rate limit reached."
                elif status == 401:
                    warning = "Partial scan. Blizzard authorisation expired."
            if warning:
                break
            if start + BATCH < len(eligible):
                await asyncio.sleep(1)
        if not any(rows.values()):
            if not attempted:
                raise Unavailable("No eligible characters found on the Hyped roster.")
            raise Unavailable(warning or (
                f"Blizzard returned {responses}/{attempted} successful profile responses. "
                "No matching lifetime counters found."
            ))
        return Snapshot(rows, int(time.time()), warning,
                        {m["name"]: {"id": m["id"], "level": m["level"]} for m in members})


def board(snapshot, stat=None, character=None):
    rows = snapshot.rows
    count = len(rows)
    coverage = sum(bool(v) for v in rows.values())
    heading = "Hyped Wrapped"
    lines = [f"**{coverage}/{count}** guild characters with data · <t:{snapshot.stamp}:R>"]
    if snapshot.warning:
        lines.append(snapshot.warning)
    if character:
        slug = armory.slug(character.replace("-", " ")) or armory.slug(character)
        name = next((n for n in rows if slug and armory.slug(n) == slug), None)
        if not name:
            raise Unavailable("No match on Hyped’s roster. Use the full name, for example Fu Ming.")
        heading += f" · {name}"
        lines.append("")
        for metric in ([stat] if stat else METRICS):
            if metric in rows[name]:
                value = rows[name][metric]
                ranked = snapshot.ranking(metric)
                rank = 1 + sum(v > value for _, v in ranked)
                lines.append(f"{metric} **{value:,}** · #{rank}/{len(ranked)}")
        if not any(metric in rows[name] for metric in ([stat] if stat else METRICS)):
            lines.append("No reported value for this selection.")
    else:
        metric = stat or DEATHS
        ranked = snapshot.ranking(metric)
        lines.append(f"\n**{metric}** · {len(ranked)}/{count} reporting")
        if not ranked:
            lines.append("No reported values.")
        prior = None
        for i, (name, value) in enumerate(ranked[:10 if stat else 5], 1):
            if value != prior:
                rank = i
            lines.append(f"`#{rank}` {name} · **{value:,}**")
            prior = value
        if not stat:
            lines.append("\n**Other guild records**")
            for label in HIGHLIGHTS:
                top = snapshot.ranking(label)
                if top and top[0][1] > 0:
                    winner, high = top[0]
                    ties = sum(v == high for _, v in top) - 1
                    extra = f" (+{ties} tied)" if ties else ""
                    lines.append(f"{label} · **{winner}**{extra} · {high:,} ({len(top)}/{count})")
    embed = discord.Embed(title=heading, description="\n".join(lines), colour=0xDF9D47)
    embed.set_footer(text="Blizzard EU · Lifetime per character · Includes time before Hyped · Missing values excluded")
    return embed


def export_csv(snapshot):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Character", "Fetched (Unix)", "Scan warning", *METRICS])
    for name, values in sorted(snapshot.rows.items()):
        writer.writerow([name if name[0].isalnum() else "'" + name, snapshot.stamp,
                         snapshot.warning, *(values.get(key, "") for key in METRICS)])
    return discord.File(io.BytesIO(output.getvalue().encode("utf-8-sig")),
                        filename="Hyped-Wrapped-Lifetime.csv")


class Wrapped(commands.Cog):
    preview_lock = asyncio.Lock()

    def __init__(self):
        self.lock = asyncio.Lock()
        self.snapshot = None
        self.next_scan = 0.0
        self.store = v2.Store()
        self.bot = None
        self.panel = None
        self.review_task = None

    async def current(self):
        async with self.lock:
            if time.monotonic() < self.next_scan:
                if self.snapshot:
                    return self.snapshot
                raise Unavailable("Blizzard scan unavailable. Please retry in a minute.")
            self.snapshot = None
            self.next_scan = time.monotonic() + 60
            try:
                self.snapshot = await scan()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                raise Unavailable("Blizzard EU is unavailable. Please try again later.") from None
            finally:
                self.next_scan = time.monotonic() + (TTL if self.snapshot else 60)
            return self.snapshot

    async def cog_load(self):
        if self.bot is not None:
            self.panel = v2.Panel(self)
            self.bot.add_view(self.panel)
            self.collect_daily.start()
            if self.bot.is_ready():
                await self.on_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        from . import wrapped_repair
        if self.review_task is None:
            self.review_task = asyncio.create_task(wrapped_repair.run(self))

    async def cog_unload(self):
        self.collect_daily.cancel()
        if self.review_task is not None:
            self.review_task.cancel()
            await asyncio.gather(self.review_task, return_exceptions=True)
        if self.panel is not None:
            self.panel.stop()

    @tasks.loop(minutes=60)
    async def collect_daily(self):
        if not self.bot.is_ready() or not armory.credentials_configured():
            return
        try:
            if await asyncio.to_thread(self.store.daily_due):
                snapshot = await self.current()
                await asyncio.to_thread(self.store.save, snapshot, daily=True)
        except (Unavailable, OSError, v2.sqlite3.Error):
            logging.getLogger(__name__).warning("Wrapped daily snapshot unavailable")

    @app_commands.command(name="wrappedtest", description="Owner only: post Wrapped 2026 in a private channel")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    async def wrappedtest(self, interaction: discord.Interaction):
        if (interaction.guild_id != GUILD_ID or
                str(interaction.user.id) != os.getenv("OWNER_ID") or
                not v2.private_channel(interaction)):
            await interaction.response.send_message(
                "Owner only. Use a private text channel with @everyone denied View Channel.",
                ephemeral=True)
            return
        if Wrapped.preview_lock.locked():
            await interaction.response.send_message("Ogre is already collecting Wrapped.", ephemeral=True)
            return
        async with Wrapped.preview_lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await Wrapped.publish_preview(self, interaction)

    async def publish_preview(self, interaction):
        try:
            snapshot = await self.current()
            if snapshot.warning:
                raise Unavailable(snapshot.warning + " Retry before publishing awards.")
            await asyncio.to_thread(self.store.save, snapshot)
            # Collect raid participation only for the owner preview, never
            # change the cached Blizzard scan or the weekly snapshot baseline.
            (raid_rows, raid_status), (messages, chat_leaders, chat_status) = await asyncio.gather(
                wrapped_raids.collect(snapshot.rows), wrapped_chat.count(interaction.guild, snapshot.rows))
            for name, n in messages.items():
                raid_rows.setdefault(name, {})[wrapped_chat.CHAT] = n
            snapshot = replace(snapshot, raid_rows=raid_rows, chat_leaders=chat_leaders)
            if not v2.private_channel(interaction):
                raise Unavailable("Channel is no longer private.")
            try:
                board = v2.wcl_board(snapshot, guild=interaction.guild)
            except ValueError as exc:
                raise Unavailable(str(exc)) from exc
            message = await interaction.channel.send(
                embed=board, view=v2.Panel(self, count=2),
                allowed_mentions=discord.AllowedMentions.none())
            try:
                await asyncio.to_thread(self.store.bind, message.id, interaction.channel_id,
                                        snapshot.stamp, raid_rows=snapshot.raid_rows, chat_leaders=chat_leaders)
            except (OSError, v2.sqlite3.Error):
                await message.delete()
                raise
        except (Unavailable, OSError, v2.sqlite3.Error, discord.HTTPException) as exc:
            logging.getLogger(__name__).warning("Wrapped preview did not publish: %s", type(exc).__name__)
            await interaction.edit_original_response(content=(
                str(exc) if isinstance(exc, Unavailable) else "Could not publish the private preview."))
            return
        gold = ("Economy records in personal statistics." if any(v2.money(m) for _, m, _ in v2.special_awards(snapshot))
                else "No qualifying gold or auction awards shown.")
        covered = {boss for row in snapshot.rows.values() for boss, n in v2.dungeon_counts(row).items() if n}
        dungeon = ("Dungeon Master counts " + ", ".join(b for b in v2.FINAL_BOSSES if b.casefold() in covered)
                   + "." if covered else "No endgame dungeon final-boss kills reported.")
        hits = sum(row.get(wrapped_raids.SWEEPS, 0) for row in raid_rows.values())
        tail = f"Swept Away ({hits:,} hits)." if hits else "No verified Tail Sweep hits available."
        await interaction.edit_original_response(
            content=f"Posted the Wrapped board. {raid_status} {chat_status} {tail} {gold} {dungeon}")

    @app_commands.command(name="wrapped", description="Private Hyped lifetime records from Blizzard EU")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.guild_only()
    @app_commands.describe(stat="Choose a top ten, or leave blank for highlights",
                           character="Full character name, for example Big Snore",
                           export="Bot owner only: attach all 25 counters for the whole roster")
    @app_commands.choices(stat=[app_commands.Choice(name=m, value=m) for m in METRICS])
    async def wrapped(self, interaction: discord.Interaction, stat: str | None = None,
                      character: app_commands.Range[str, 1, 60] | None = None,
                      export: bool = False):
        if interaction.guild_id != GUILD_ID or (export and str(interaction.user.id) != os.getenv("OWNER_ID")):
            await interaction.response.send_message("Unavailable here. Only Ogre’s owner can export.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.lock.locked() or time.monotonic() >= self.next_scan:
            await interaction.edit_original_response(
                content="Checking Hyped’s Blizzard roster and lifetime stats. This can take a few minutes."
            )
        try:
            snapshot = await self.current()
            embed = board(snapshot, stat, character)
        except Unavailable as exc:
            await interaction.edit_original_response(content=str(exc))
            return
        await interaction.edit_original_response(
            content=None, embed=embed, attachments=[export_csv(snapshot)] if export else [],
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot):
    cog = Wrapped()
    cog.bot = bot
    await bot.add_cog(cog)




