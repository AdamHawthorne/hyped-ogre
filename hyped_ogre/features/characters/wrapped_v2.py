"""Private annual awards preview and daily snapshot history for future reset deltas."""
import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time

import discord

from ..classrooms.config import GUILD_ID
from . import armory, queries

IMAGE = "https://i.vgy.me/NSAkMI.png"
GOLD = 0xDF9D47
RETENTION_DAYS = 90
DAY = 86400
PAGE = 25
MENTIONS = discord.AllowedMentions.none()

# Curated awards only; new metrics are discoverable in the full leaderboard.
POSITIVE = (
    ("The Conqueror", "Total kills", "kills"),
    ("The Warlord", "Total Honorable Kills", "honourable kills"),
    ("Dungeon Master", "Total 5-player dungeons entered", "dungeon entries"),
    ("The Adventurer", "Quests completed", "quests completed"),
    ("Loot Goblin", "Epic items looted", "epics looted"),
    ("Master Angler", "Fish caught", "fish caught"),
    ("Duel Master", "Duels won", "duels won"),
    ("Always Prepared", "Health potions consumed", "health potions used"),
)
FUNNY = (
    ("The Critter Butcher", "Critters killed", "critters killed"),
    ("Permanently Thirsty", "Beverages consumed", "beverages consumed"),
    ("Spirit Healer's Favourite", "Total deaths", "deaths"),
    ("Gravity Tester", "Deaths from falling", "falling deaths"),
    ("Commitment Issues", "Quests abandoned", "quests abandoned"),
    ("Druid's Favourite", "Rebirthed by druids", "rebirths"),
    ("Professional Passenger", "Summons accepted", "summons accepted"),
    ("Camping Trip", "Times camped", "times camped"),
    ("Swimming Lessons", "Deaths from drowning", "drownings"),
    ("Playing with Fire", "Deaths from fire and lava", "fire/lava deaths"),
    ("Healthstone Enthusiast", "Healthstones used", "healthstones used"),
)
AWARDS = POSITIVE + FUNNY


def db_path():
    base = Path(os.getenv("DB_PATH", "/data/bot.db" if Path("/data").is_dir() else "bot.db"))
    return Path(os.getenv("WRAPPED_DB_PATH", str(base.with_name("wrapped.db"))))


class Store:
    def __init__(self, path=None):
        self.path = Path(path) if path else db_path()

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=15)) as con, con:
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("""CREATE TABLE IF NOT EXISTS snapshots (
                stamp INTEGER PRIMARY KEY, payload TEXT NOT NULL, daily INTEGER NOT NULL DEFAULT 0
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS previews (
                message_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL,
                stamp INTEGER NOT NULL REFERENCES snapshots(stamp) ON DELETE CASCADE
            )""")
            yield con

    def daily_due(self, now=None):
        now = int(time.time()) if now is None else now
        with self.connection() as con:
            con.execute("DELETE FROM snapshots WHERE stamp < ?", (now - RETENTION_DAYS * DAY,))
            return not con.execute("SELECT 1 FROM snapshots WHERE daily=1 AND stamp>=?",
                                   (now // DAY * DAY,)).fetchone()

    def save(self, snapshot, *, daily=False):
        payload = json.dumps({"rows": snapshot.rows, "warning": snapshot.warning,
                              "members": snapshot.members}, allow_nan=False)
        with self.connection() as con:
            con.execute("""INSERT OR IGNORE INTO snapshots(stamp,payload,daily) VALUES(?,?,?)""",
                        (snapshot.stamp, payload, int(daily and not snapshot.warning)))
            if daily and not snapshot.warning:
                con.execute("UPDATE snapshots SET daily=1 WHERE stamp=?", (snapshot.stamp,))

    def bind(self, message_id, channel_id, stamp):
        with self.connection() as con:
            con.execute("INSERT INTO previews VALUES(?,?,?)", (message_id, channel_id, stamp))

    def preview(self, message_id, channel_id):
        from .wrapped import Snapshot
        with self.connection() as con:
            row = con.execute("""SELECT s.stamp,s.payload FROM snapshots s JOIN previews p
                ON p.stamp=s.stamp WHERE p.message_id=? AND p.channel_id=? AND s.stamp>=?""",
                (message_id, channel_id, int(time.time()) - RETENTION_DAYS * DAY)).fetchone()
        if row:
            data = json.loads(row[1])
            return Snapshot(data["rows"], row[0], data["warning"], data["members"])
        return None


def private_channel(interaction):
    channel = interaction.channel
    return (interaction.guild_id == GUILD_ID and interaction.guild is not None
            and isinstance(channel, discord.TextChannel)
            and not channel.permissions_for(interaction.guild.default_role).view_channel
            and channel.permissions_for(interaction.user).view_channel)


def registered_names(user_id, snapshot, path=None):
    base = "/data/raid_signup.db" if Path("/data").is_dir() else "raid_signup.db"
    db = Path(path or os.getenv("RAID_DB_PATH", base)).resolve()
    # Read only, do not create or migrate the roster database.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=5)) as con:
        registered = queries.list_characters(con, user_id)
    names = {armory.slug(n): n for n, row in snapshot.rows.items() if row}
    return list(dict.fromkeys(names[slug] for row in registered
                              if (slug := armory.slug(row[0])) and slug in names))


def safe(value):
    return discord.utils.escape_markdown(str(value))


def meta(snapshot):
    coverage = sum(bool(row) for row in snapshot.rows.values())
    return f"{coverage}/{len(snapshot.rows)} characters reporting · <t:{snapshot.stamp}:f>"


def metric_label(metric):
    # Keep IDs visible for disambiguation in the dynamic leaderboard.
    return safe(metric)


def embed(snapshot, title, description):
    e = discord.Embed(title=title[:256], description=description[:4096], colour=GOLD)
    e.set_footer(text="Blizzard EU · Lifetime per character, not calendar year · Missing values excluded")
    return e


def award_line(snapshot, award):
    title, metric, unit = award
    ranked = snapshot.ranking(metric)
    if not ranked or ranked[0][1] <= 0:
        return None
    name, value = ranked[0]
    tied = sum(v == value for _, v in ranked) - 1
    extra = f" (+{tied} tied)" if tied else ""
    return f"**{title}**\n{safe(name)}{extra} · **{value:,}** {unit} · {len(ranked)} reporting"


def awards_embed(snapshot, full=False):
    sections = []
    for title, awards in (("Guild legends", POSITIVE if full else POSITIVE[:6]),
                          ("Ogre's special awards", FUNNY if full else FUNNY[:5])):
        lines = [line for award in awards if (line := award_line(snapshot, award))]
        if lines:
            sections.append(f"**{title}**\n\n" + "\n\n".join(lines))
    body = "\n\n".join(sections) or "No qualifying award values reported."
    e = embed(snapshot, "Hyped Awards 2026", meta(snapshot) + "\n\n" + body)
    e.set_thumbnail(url=IMAGE)
    return e


def metrics(snapshot):
    reported = {m for row in snapshot.rows.values() for m in row}
    curated = [m for _, m, _ in AWARDS if m in reported]
    return list(dict.fromkeys(curated + sorted(reported, key=str.casefold)))


def leaderboard(snapshot, metric):
    ranked = snapshot.ranking(metric)
    lines = [meta(snapshot), f"**{len(ranked)} reporting this statistic**"]
    for name, value in ranked[:5]:
        rank = 1 + sum(v > value for _, v in ranked)
        lines.append(f"`#{rank}` {safe(name)} · **{value:,}**")
    return embed(snapshot, metric_label(metric), "\n".join(lines))


def personal(snapshot, name):
    data = snapshot.rows[name]
    # Rank by percentile, not raw rank alone; avoid tiny sample awards.
    candidates = []
    for title, metric, unit in AWARDS:
        if data.get(metric, 0) <= 0:
            continue
        ranked = snapshot.ranking(metric)
        rank = 1 + sum(v > data[metric] for _, v in ranked)
        if len(ranked) >= 5:
            candidates.append(((rank - 1) / (len(ranked) - 1), rank, title, metric, unit, len(ranked)))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    lines = [meta(snapshot), ""]
    if candidates:
        lines.append(f"**{candidates[0][2]}**")
        lines.extend(f"{title} · **{data[metric]:,}** {unit} · #{rank}/{count}"
                     for _, rank, title, metric, unit, count in candidates[:6])
    else:
        lines.append("Not enough comparable award statistics for a personal title yet.")
        lines.extend(f"{metric_label(m)} · **{v:,}**" for m, v in list(data.items())[:5])
    e = embed(snapshot, f"{name} | Wrapped 2026", "\n".join(lines))
    return e


def breakdown(snapshot, name, page):
    data = snapshot.rows[name]
    keys = sorted(data, key=str.casefold)
    lines = []
    for metric in keys[page * 15:(page + 1) * 15]:
        value = data[metric]
        ranked = snapshot.ranking(metric)
        rank = 1 + sum(v > value for _, v in ranked)
        lines.append(f"{metric_label(metric)[:140]} · **{value:,}** · #{rank}/{len(ranked)}")
    return embed(snapshot, f"{name} | Full statistics",
                 meta(snapshot) + "\n\n" + "\n".join(lines)
                 + f"\n\nPage {page+1}/{max(1, (len(keys)+14)//15)}")


class PrivateView(discord.ui.View):
    def __init__(self, interaction, snapshot):
        super().__init__(timeout=600)
        self.user_id = interaction.user.id
        self.channel_id = interaction.channel_id
        self.snapshot = snapshot

    async def interaction_check(self, interaction):
        if (interaction.user.id == self.user_id and interaction.channel_id == self.channel_id
                and private_channel(interaction)):
            return True
        await interaction.response.send_message("This private preview belongs to another user or channel.",
                                                ephemeral=True)
        return False


class Picker(PrivateView):
    def __init__(self, interaction, snapshot, choices, kind, page=0):
        super().__init__(interaction, snapshot)
        self.choices, self.kind, self.page = choices, kind, page
        start = page * PAGE
        options = [discord.SelectOption(label=str(label)[:100], value=str(i))
                   for i, label in enumerate(choices[start:start+PAGE], start)]
        select = discord.ui.Select(placeholder="Choose a character" if kind == "character"
                                   else "Choose a statistic", options=options)
        select.callback = self.choose
        self.add_item(select)
        for step, label in ((-1, "Previous"), (1, "Next")):
            button = discord.ui.Button(label=label, row=1, disabled=not
                                       (0 <= page+step and (page+step)*PAGE < len(choices)))
            async def navigate(it, step=step):
                await it.response.edit_message(view=Picker(it, snapshot, choices, kind, page+step))
            button.callback = navigate
            self.add_item(button)

    async def choose(self, interaction):
        selected = next(c for c in self.children if isinstance(c, discord.ui.Select))
        value = self.choices[int(selected.values[0])]
        if self.kind == "character":
            await interaction.response.defer(ephemeral=True)
            try:
                owned = await asyncio.to_thread(registered_names, interaction.user.id, self.snapshot)
            except sqlite3.Error:
                owned = []
            if value not in owned:
                await interaction.followup.send("Character registration no longer available.", ephemeral=True)
                return
            await interaction.edit_original_response(content=None, embed=personal(self.snapshot, value),
                view=PersonalView(interaction, self.snapshot, value))
        else:
            await interaction.response.edit_message(content=None, embed=leaderboard(self.snapshot, value))


class PersonalView(PrivateView):
    def __init__(self, interaction, snapshot, name, page=None):
        super().__init__(interaction, snapshot)
        self.name, self.page = name, page
        self.shared = False
        self.share_lock = asyncio.Lock()
        if page is not None:
            for step, label in ((-1, "Previous"), (1, "Next")):
                button = discord.ui.Button(label=label, row=1, disabled=not
                    (0 <= page+step and (page+step)*15 < len(snapshot.rows[name])))
                async def navigate(it, step=step):
                    await it.response.edit_message(embed=breakdown(snapshot, name, page+step),
                        view=self.with_page(it, page+step))
                button.callback = navigate
                self.add_item(button)

    def with_page(self, interaction, page):
        view = PersonalView(interaction, self.snapshot, self.name, page)
        view.shared = self.shared
        view.share_lock = self.share_lock
        view.share.disabled = self.shared
        return view

    @discord.ui.button(label="Share My Wrapped", style=discord.ButtonStyle.primary)
    async def share(self, interaction, button):
        await interaction.response.defer()
        async with self.share_lock:
            if self.shared:
                await interaction.followup.send("Already shared from this preview.", ephemeral=True)
                return
            try:
                owned = await asyncio.to_thread(registered_names, interaction.user.id, self.snapshot)
                if self.name not in owned or not private_channel(interaction):
                    await interaction.followup.send("Character or private channel no longer available.", ephemeral=True)
                    return
                # Explicit click is consent; sharing is confined to this test channel.
                await interaction.channel.send(embed=personal(self.snapshot, self.name), allowed_mentions=MENTIONS)
                self.shared = True
                button.disabled = True
            except (sqlite3.Error, discord.HTTPException):
                await interaction.followup.send("Could not share your Wrapped.", ephemeral=True)
                return
            await interaction.edit_original_response(view=self)
            await interaction.followup.send("Your Wrapped was shared in this private channel.", ephemeral=True)

    @discord.ui.button(label="Full statistics", style=discord.ButtonStyle.secondary)
    async def all_stats(self, interaction, button):
        await interaction.response.edit_message(embed=breakdown(self.snapshot, self.name, 0),
            view=self.with_page(interaction, 0))


class Panel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    async def get_snapshot(self, interaction):
        if not private_channel(interaction) or interaction.message is None:
            await interaction.response.send_message("This preview is only available in its private channel.",
                                                    ephemeral=True)
            return None
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            snap = await asyncio.to_thread(self.cog.store.preview, interaction.message.id, interaction.channel_id)
        except sqlite3.Error:
            snap = None
        if not snap:
            await interaction.followup.send("Preview expired or unavailable. Ask Ogre's owner to repost it.",
                                            ephemeral=True)
        return snap

    @discord.ui.button(label="My Wrapped", custom_id="hyped_wrapped_v2:mine", style=discord.ButtonStyle.primary)
    async def mine(self, interaction, button):
        snap = await self.get_snapshot(interaction)
        if not snap:
            return
        try:
            names = await asyncio.to_thread(registered_names, interaction.user.id, snap)
        except sqlite3.Error:
            names = []
        if not names:
            await interaction.followup.send("No matching registered characters reporting stats. Register your character first.",
                                            ephemeral=True)
        elif len(names) == 1:
            await interaction.followup.send(embed=personal(snap, names[0]),
                view=PersonalView(interaction, snap, names[0]), ephemeral=True)
        else:
            await interaction.followup.send("Choose one of your registered characters.",
                view=Picker(interaction, snap, names, "character"), ephemeral=True)

    @discord.ui.button(label="Leaderboards", custom_id="hyped_wrapped_v2:leaders")
    async def leaders(self, interaction, button):
        snap = await self.get_snapshot(interaction)
        if snap:
            labels = metrics(snap)
            if labels:
                await interaction.followup.send("Choose a statistic.", view=Picker(interaction, snap, labels, "metric"),
                                                ephemeral=True)
            else:
                await interaction.followup.send("No statistics available.", ephemeral=True)

    @discord.ui.button(label="All Awards", custom_id="hyped_wrapped_v2:awards")
    async def all_awards(self, interaction, button):
        snap = await self.get_snapshot(interaction)
        if snap:
            await interaction.followup.send(embed=awards_embed(snap, full=True), ephemeral=True)
