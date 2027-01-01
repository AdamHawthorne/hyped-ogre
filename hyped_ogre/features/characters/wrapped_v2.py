"""Private annual awards preview and daily snapshot history for future reset deltas."""
import asyncio
from contextlib import closing, contextmanager
import json
import os
import re
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

import aiohttp
import discord

from ..classrooms.config import GUILD_ID
from . import armory, queries, wrapped_raids as raids, wrapped_events as events
from .wrapped_chat import CHAT

IMAGE = "https://i.vgy.me/NSAkMI.png"
GOLD = 0xDF9D47
RETENTION_DAYS = 90
DAY = 86400
PAGE = 25
MENTIONS = discord.AllowedMentions.none()
BOARD_EDIT = asyncio.Lock()

DUNGEON_KILLS = "Endgame dungeon final bosses killed"
FINAL_BOSSES = (
    "Emperor Dagran Thaurissan", "Overlord Wyrmthalak", "General Drakkisath",
    "King Gordok", "Baron Rivendare", "Darkmaster Gandling",
    "Varrox Bleakhoof", "Nanaya", "Alzzin the Wildshaper", "Prince Tortheldrin",
    "Balnazzar",
)
BOSS_KILL = re.compile(
    r"(" + "|".join(map(re.escape, FINAL_BOSSES)) + r") kills(?: \([^()]+\))?", re.I
)


def dungeon_counts(row):
    """One lifetime counter per final boss, even for duplicate statistic IDs."""
    counts = {}
    for label, value in row.items():
        if type(value) is int and value >= 0 and (match := BOSS_KILL.fullmatch(base_metric(label))):
            boss = match[1]
            counts[boss] = max(counts.get(boss, 0), value)
    return counts


CHEMICAL = "Flasks and elixirs consumed"


def chemical(row):
    total = 0
    for label in ("flasks consumed", "elixirs consumed"):
        values = [n for key, n in row.items() if base_metric(key) == label]
        if len(values) != 1:
            return None
        total += values[0]
    return total


# Curated awards only; new metrics are discoverable in the full leaderboard.
POSITIVE = (
    ("The Conqueror", "Total kills", "kills"),
    ("Chemical Dependency", CHEMICAL, "flasks and elixirs"),
    ("Keyboard Warrior", CHAT, "messages in #in-game-chat (2026)"),
    ("The Warlord", "Total Honorable Kills", "honourable kills"),
    ("Dungeon Master", DUNGEON_KILLS, "endgame dungeon final-boss kills"),
    ("The Adventurer", "Quests completed", "quests completed"),
    ("Master Angler", "Fish caught", "fish caught"),
    ("Duel Master", "Duels won", "duels won"),
    ("The Wayfarer", "Flight paths taken", "flights taken"),
    ("Potion Master", raids.POTIONS, "combat potions used on bosses (2026)"),
)
FUNNY = (
    ("Swept Away", raids.SWEEPS, "Onyxia tail swipes taken (2026)"),
    ("The Critter Butcher", "Critters killed", "critters killed"),
    ("Permanently Thirsty", "Beverages consumed", "beverages consumed"),
    ("Spirit Healer's Favourite", "Total deaths", "deaths"),
    ("Gravity Tester", "Deaths from falling", "falling deaths"),
    ("Walking Honour Point", "Total deaths from other players", "PvP deaths"),
    ("Commitment Issues", "Quests abandoned", "quests abandoned"),
    ("Druid's Favourite", "Rebirthed by druids", "rebirths"),
    ("Professional Passenger", "Summons accepted", "summons accepted"),
    ("Professional Camper", "Times camped", "times camped"),
    ("Home Sweet Home", "Number of times hearthed", "hearths used"),
    ("Playing with Fire", "Deaths from fire and lava", "fire/lava deaths"),
    ("Bottomless Pit", "Food eaten", "food items eaten"),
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
            con.execute("""CREATE TABLE IF NOT EXISTS preview_raid_stats (
                message_id INTEGER PRIMARY KEY REFERENCES previews(message_id) ON DELETE CASCADE,
                payload TEXT NOT NULL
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

    def bind(self, message_id, channel_id, stamp, *, raid_rows=None, chat_leaders=None):
        with self.connection() as con:
            con.execute("INSERT INTO previews VALUES(?,?,?)", (message_id, channel_id, stamp))
            if chat_leaders:
                raid_rows = {**(raid_rows or {}), "_chat_leaders": chat_leaders}
            if raid_rows:
                con.execute("INSERT INTO preview_raid_stats VALUES(?,?)",
                            (message_id, json.dumps(raid_rows, allow_nan=False)))

    def preview(self, message_id, channel_id):
        from .wrapped import Snapshot
        with self.connection() as con:
            row = con.execute("""SELECT s.stamp,s.payload,r.payload FROM snapshots s JOIN previews p
                ON p.stamp=s.stamp LEFT JOIN preview_raid_stats r ON r.message_id=p.message_id WHERE p.message_id=? AND p.channel_id=? AND s.stamp>=?""",
                (message_id, channel_id, int(time.time()) - RETENTION_DAYS * DAY)).fetchone()
        if row:
            data = json.loads(row[1])
            stats = json.loads(row[2] or "{}")
            leaders = stats.pop("_chat_leaders", [])
            return Snapshot(data["rows"], row[0], data["warning"], data["members"], stats, leaders)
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
    names = {armory.slug(n): n for n in snapshot.rows if snapshot.records(n)}
    return list(dict.fromkeys(names[slug] for row in registered
                              if (slug := armory.slug(row[0])) and slug in names))


def safe(value):
    return discord.utils.escape_markdown(str(value))


# Preferred existing guild emoji names, in order. No guessed Discord IDs,
# no uploads and no unusable external emoji references.
AWARD_ICONS = {
    CHEMICAL: ("alchemy", "drink"),
    CHAT: ("chat", "keyboard"),
    "Total kills": ("swords", "sword", "Warrior"),
    "Total Honorable Kills": ("horde", "pvp", "Melee"),
    DUNGEON_KILLS: ("dungeon", "Tank"),
    "Quests completed": ("quest", "questcomplete", "MoveTo"),
    "Fish caught": ("fish", "fishing"),
    "Duels won": ("duel", "sword", "Warrior"),
    "Flight paths taken": ("MoveTo", "flight", "Hunter"),
    raids.SWEEPS: ("Booba",),
    raids.POTIONS: ("alchemy", "drink"),
    "Number of times hearthed": ("MoveTo", "hearthstone"),
    "Critters killed": ("critter", "rabbit", "Hunter"),
    "Beverages consumed": ("alchemy", "beer", "drink"),
    "Total deaths": ("Priest", "skull", "death"),
    "Deaths from falling": ("pepebadman", "fall", "falling"),
    "Total deaths from other players": ("horde", "pvp", "Melee"),
    "Quests abandoned": ("fisted", "questfailed", "quest"),
    "Rebirthed by druids": ("rebirth", "Druid"),
    "Summons accepted": ("summon", "Warlock"),
    "Times camped": ("check", "campfire", "camp"),
    "Deaths from fire and lava": ("flame", "fire", "lava"),
    "Food eaten": ("food", "cooking", "fish"),
    "Healthstones used": ("healthstone", "Warlock"),
}


PVP_DEATHS = "Total deaths from other players"
# Only explicitly faction-specific statistic names qualify, not generic PvP deaths.
FACTION_DEATH_LABELS = {
    "deaths to opposite faction", "deaths to opposing faction",
    "deaths from opposing faction players", "deaths from opposite faction players",
    "deaths to enemy faction players", "deaths from enemy faction players",
    "deaths to opposing faction players", "deaths to opposite faction players",
    "total deaths from opposing faction players",
    "total deaths from opposite faction players",
    "deaths from the opposing faction", "deaths from the opposite faction",
}
WINNER_LINES = {
    CHEMICAL: "Ogre found your shopping list at the alchemist.",
    CHAT: "Ogre had to scroll back a long way.",
    "Total kills": "Ogre says leave some mobs for rest of guild. Or not. Good smashing.",
    "Total Honorable Kills": "Ogre approves. Make Alliance run faster than you.",
    DUNGEON_KILLS: "Ogre checked. The last boss knows you by name.",
    "Quests completed": "Big quest log. Bigger gaming. Ogre impressed.",
    "Fish caught": "Ogre brings fire. You bring fish. Excellent division of labour.",
    "Duels won": "Ogre challenges you next. Ogre may suddenly be busy.",
    "Flight paths taken": "Ogre says birds do all travelling. Very efficient gamer.",
    raids.SWEEPS: "Ogre says the dragon has a front AND a back.",
    raids.POTIONS: "Ogre hears glass bottles every time you move.",
    "Number of times hearthed": "Ogre says home is where the hearthstone is.",
    "Critters killed": "Ogre wanted rabbits for stew. You have exceeded brief.",
    "Beverages consumed": "Ogre says save some for rest of guild. Thirsty little gamer.",
    "Total deaths": "Spirit Healer knows your name. Ogre knows repair bill.",
    "Deaths from falling": "Ogre says ground is not shortcut. You keep testing.",
    PVP_DEATHS: "Ogre says enemy gamers not meant to farm YOU.",
    "Quests abandoned": "Ogre finds your abandoned quests. Ogre is not doing them.",
    "Rebirthed by druids": "Ogre thanks druids for keeping this one operational.",
    "Summons accepted": "Ogre says legs are optional when warlock online.",
    "Times camped": "Ogre impressed. You even grind logging out.",
    "Deaths from fire and lava": "Ogre says FIRE BAD. Apparently needs another demonstration.",
    "Food eaten": "Ogre left you a seat at the feast. You ate that too.",
}


def base_metric(metric):
    return re.sub(r" \[\d+\]$", "", metric).casefold()


def faction_metric(metric):
    return base_metric(metric) in FACTION_DEATH_LABELS


# Monetary counters are comparable within one label. No denomination is assumed.
ECONOMY = {
    "Most gold ever owned": ("The Goblin", "Ogre needs a bigger vault."),
    "Total gold acquired": ("Filthy Rich", "Ogre volunteers to count it."),
    "Average gold earned per day": ("Full-Time Farmer", "Ogre asks if you take weekends off."),
    "Gold earned from auctions": ("Wolf of Orgrimmar", "Ogre checks your listings before breakfast."),
    "Most expensive auction sold": ("Daylight Robbery", "Ogre hopes the buyer is okay."),
    "Most expensive bid on auction": ("More Money Than Sense", "Ogre saw that bid. So did the bank."),
    "Gold looted": ("Loose Change", "Ogre checks every pocket twice."),
    "Gold from quest rewards": ("Honest Living", "Ogre has another errand for you."),
    "Gold from vendors": ("Vendor Royalty", "Ogre kept the receipts."),
    "Gold spent on talent tree respecs": ("Midlife Crisis", "Ogre liked your last spec too."),
    "Gold spent on travel": ("Frequent Flyer", "Ogre says try walking."),
    "Gold spent on postage": ("Special Delivery", "Ogre knows the postman by name."),
    "Gold spent at barber shops": ("Fresh Trim", "Ogre liked the old haircut."),
    "Gold spent on repairs": ("Armour Warranty", "Ogre thinks the blacksmith owes you a drink."),
    "Auctions posted": ("Serial Entrepreneur", "Ogre found your stall. It fills the whole market."),
    "Auction purchases": ("Shopping Addiction", "Ogre says your bags are full again."),
}
ECONOMY_KEYS = {name.casefold(): name for name in ECONOMY}


def money(metric):
    label = ECONOMY_KEYS.get(base_metric(metric))
    return label if label not in ("Auctions posted", "Auction purchases") else None


def reading(metric, value, unit):
    if money(metric):
        return unit
    return f"**{value:,}** {unit}"


def special_awards(snapshot):
    # Prefer a clearly named faction-specific counter if actually returned.
    # Never sum ambiguous counters or label all player deaths as faction deaths.
    exact = sorted({metric for row in snapshot.rows.values() for metric in row
                    if faction_metric(metric)}, key=str.casefold)
    awards = FUNNY
    if len(exact) == 1:
        awards = tuple((title, exact[0], "opposite-faction deaths") if metric == PVP_DEATHS
                       else (title, metric, unit) for title, metric, unit in FUNNY)
    labels = {}
    for row in snapshot.rows.values():
        for metric in row:
            key = base_metric(metric)
            if key in ECONOMY_KEYS:
                labels.setdefault(key, set()).add(metric)
    for label, (title, _) in ECONOMY.items():
        matches = labels.get(label.casefold(), set())
        if len(matches) == 1:
            awards += ((title, next(iter(matches)), label.lower()),)
    return awards


def winner_line(metric):
    if base_metric(metric) in ECONOMY_KEYS:
        return ECONOMY[ECONOMY_KEYS[base_metric(metric)]][1]
    return WINNER_LINES[PVP_DEATHS if faction_metric(metric) else metric]


def guild_icons(guild):
    return {emoji.name.casefold(): str(emoji) for emoji in getattr(guild, "emojis", ())
            if emoji.available and emoji.is_usable()}


def icon(icons, *names):
    for name in names:
        if value := icons.get(name.casefold()):
            return value + " "
    return ""


def category_icon(icons, metric):
    return (icon(icons, *AWARD_ICONS.get(PVP_DEATHS if faction_metric(metric) else metric, ()))
            or ("🔥 " if metric == "Deaths from fire and lava" else ""))


def rank_label(rank, icons):
    return (icon(icons, "ogrecrown") if rank == 1 else "") + f"`#{rank}`"


def metric_label(metric):
    # Keep IDs visible for disambiguation in the dynamic leaderboard.
    return safe(metric)


def embed(title, description):
    return discord.Embed(title=title[:256], description=description[:4096], colour=GOLD)


def award_line(snapshot, award, icons, *, places=3):
    title, metric, unit = award
    ranked = [(name, value) for name, value in snapshot.ranking(metric) if value > 0]
    if not ranked:
        return None
    lines = [f"### {category_icon(icons, metric)}{title}"]
    for name, value in ranked[:places]:
        rank = 1 + sum(v > value for _, v in ranked)
        crown = icon(icons, "ogrecrown") if rank == 1 else ""
        # Keep the award block compact even for unusually long profile names.
        display = safe(name[:60])
        if money(metric):
            if rank == 1 and len(lines) == 1:
                lines.append(f"*{money(metric)}*")
            lines.append(f"`#{rank}` {crown}**{display}**")
        elif rank == 1:
            lines.append(f"`#1` {crown}**{display}** · **{value:,}** {unit}")
        else:
            lines.append(f"`#{rank}` **{display}** · {value:,} {unit}")
    more = sum(value == ranked[places-1][1] for _, value in ranked[places:]) if len(ranked) > places else 0
    if more:
        lines.append(f"*+{more} tied at the cutoff*")
    return "\n".join(lines)


# Keep personal records independent of the shorter guild shortlist.
GUILD_METRICS = (
    "Total Honorable Kills", DUNGEON_KILLS, "Quests abandoned", CHEMICAL,
    CHAT, "Times camped", raids.SWEEPS, "Fish caught", "Duels won",
    "Total deaths", "Deaths from falling", "Food eaten",
)


WCL_PEPES = {
    events.COMEBACK: "pepeHappy", events.FLOOR: "pepeSad",
    events.LAST: "pepeSweat", events.IMMORTAL: "pepeChad",
    events.TAKEN: "pepebadman", events.PYRO: "pepeFire",
    events.INTERRUPT: "pepepinch", events.DISPEL: "pepeClean",
    events.RES: "pepeHeart", events.PANIC: "pepeMeltdown",
    events.HIT: "pepeStrong", events.SUPPORT: "pepeLove",
    events.EDGE: "pepePanic", events.HEAL: "pepeBless",
    events.MANA: "pepeCry",
}


WCL_REACTIONS = {
    events.FLOOR: "pepelaughL",
    events.TAKEN: "sumSmash",
    events.PYRO: "LetsFuckingSco",
    events.DISPEL: "Mhm",
}


def wcl_pepes(icons):
    """Prefer assigned guild reactions, then the original Pepe and rotating fallbacks."""
    pool = sorted(key for key in icons if key.startswith("pepe"))
    reactions = {}
    for i, (_, metric, _) in enumerate(events.AWARDS):
        preferred = WCL_REACTIONS.get(metric)
        reaction = icon(icons, preferred) if preferred else ""
        reaction = reaction or icon(icons, WCL_PEPES[metric])
        if not reaction and pool:
            reaction = icon(icons, pool[i % len(pool)])
        if reaction:
            reactions[metric] = reaction
    return reactions


def wcl_reading(metric, value, unit):
    if metric in (events.FLOOR, events.MANA):
        minutes, seconds = divmod(round(value), 60)
        return f"{minutes}m {seconds:02d}s {unit}"
    if metric == events.IMMORTAL:
        return f"{value:.2f} {unit}"
    return f"{value:,} {unit}"


WCL_TITLE = "Hyped Log Awards"
LEGACY_WCL_TITLE = "Warcraft Logs · 2026"


def wcl_board(snapshot, *, guild=None):
    icons = guild_icons(guild)
    # Keep the podium intact even when long names and custom emoji fill the description.
    for style, width in ((icons, 60), (icons, 26), ({}, 26)):
        reactions = wcl_pepes(style)
        board = discord.Embed(title=WCL_TITLE, colour=GOLD)
        board.set_thumbnail(url=IMAGE)
        for title, metric, unit in events.AWARDS:
            heading = reactions.get(metric, "") + title
            ranked = snapshot.ranking(metric)
            lines = []
            for index, (name, value) in enumerate(ranked[:3]):
                if index == 0 or value != ranked[index-1][1]:
                    rank = index + 1
                crown = icon(style, "ogrecrown") if rank == 1 else ""
                display = safe(name if len(name) <= width else name[:width-1] + "…")
                detail = wcl_reading(metric, value, unit).rstrip()
                lines.append(f"`#{rank}` {crown}**{display}** · {detail}")
            if len(ranked) > 3:
                extra = sum(n == ranked[2][1] for _, n in ranked[3:])
                if extra:
                    lines.append(f"*+{extra} tied at the cutoff*")
            body = "\n".join(lines) or "No qualifying data"
            block = f"### {heading}\n{body}"
            description = "\n\n".join(filter(None, [board.description, block]))
            if not board.fields and len(description) <= 4000:
                board.description = description
            else:
                board.add_field(name=heading, value=body, inline=False)
        if len(board) <= 5900:
            return board
    raise ValueError("Unable to fit WCL podiums in one embed.")


def guild_awards(snapshot, *, guild=None):
    """One embed. Prefer full podiums, then drop decoration before shortening them."""
    awards = {award[1]: award for award in AWARDS}
    icons = guild_icons(guild)
    for style, places in ((icons, 3), ({}, 3), (icons, 1), ({}, 1)):
        blocks = [award_line(snapshot, awards[key], style, places=places)
                  or f"### {awards[key][0]}\nNo qualifying data" for key in GUILD_METRICS]
        body = "\n\n".join(blocks)
        if len(body) <= 4000:
            break
    else:
        raise ValueError("Unable to fit guild records in one embed.")
    board = embed("Hyped Awards", body or "No qualifying award values reported.")
    board.set_thumbnail(url=IMAGE)
    return board


def awards_pages(snapshot, *, guild=None):
    """One ordered list, split only between complete award blocks."""
    icons = guild_icons(guild)
    pages = []
    body = ""
    for award in POSITIVE + special_awards(snapshot):
        block = award_line(snapshot, award, icons)
        if not block:
            continue
        separator = "\n\n" if body else ""
        if body and len(body) + len(separator) + len(block) > 3900:
            pages.append(body)
            body = block
        else:
            body += separator + block
    if body or not pages:
        pages.append(body or "No qualifying award values reported.")
    embeds = []
    for i, body in enumerate(pages):
        e = embed("Hyped Awards", body)
        e.set_thumbnail(url=IMAGE)
        if len(pages) > 1:
            e.set_footer(text=f"Page {i+1}/{len(pages)}")
        embeds.append(e)
    return embeds


def metrics(snapshot):
    reported = {m for name in snapshot.rows for m in snapshot.records(name)}
    curated = [m for _, m, _ in POSITIVE + special_awards(snapshot) if m in reported]
    return list(dict.fromkeys(curated + sorted(reported, key=str.casefold)))


def leaderboard(snapshot, metric, *, guild=None):
    icons = guild_icons(guild)
    ranked = snapshot.ranking(metric)
    lines = []
    for name, value in ranked[:5]:
        rank = 1 + sum((v < value if metric == events.IMMORTAL else v > value) for _, v in ranked)
        lines.append(f"{rank_label(rank, icons)} **{safe(name)}**\n{value:,}")
    return embed(f"Leaderboard | {metric_label(metric)}",
                 "\n\n".join(lines) or "No reported values.")


def portrait_url(payload, name, member_id):
    """Accept only a matching character's official Forever EU avatar."""
    if not isinstance(payload, dict):
        return None
    char = payload.get("character")
    path = armory.slug(name)
    if (not isinstance(char, dict) or type(member_id) is not int
            or char.get("id") != member_id or not path):
        return None
    if char.get("slug") and str(char["slug"]).lower() != path:
        return None
    if char.get("name") and char.get("surname"):
        if armory.slug(f"{char['name']} {char['surname']}") != path:
            return None
    assets = payload.get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("key") != "avatar":
            continue
        url = asset.get("value")
        if not isinstance(url, str) or len(url) > 2048:
            continue
        try:
            parsed = urlsplit(url)
            if (parsed.scheme == "https" and parsed.netloc == "render.worldofwarcraft.com"
                    and re.fullmatch(rf"/forever-eu/character/[0-9]+/{member_id}-avatar\.(?:jpg|png|webp)",
                                     parsed.path) and not parsed.fragment):
                return url
        except ValueError:
            continue
    return None


async def fetch_portrait(snapshot, name):
    """Optional on-demand media lookup; never block a card on missing media."""
    from . import guild_craft_sync as census

    path = armory.slug(name)
    member = snapshot.members.get(name, {})
    member_id = member.get("id")
    if not path or type(member_id) is not int or not armory.credentials_configured():
        return None
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            token = await census.access_token(session)
            if not isinstance(token, str) or not token:
                return None
            async with session.get(
                f"{armory.HOST}/profile/wow/character/{path}/character-media",
                headers={"Authorization": "Bearer " + token},
                params={"namespace": armory.NAMESPACE, "locale": "en_GB"},
                allow_redirects=False,
            ) as response:
                if response.status == 200:
                    return portrait_url(await response.json(), name, member_id)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        pass
    return None


def personal_details(card, data, highlighted):
    """Show measured zeros, skip missing values, and avoid repeating highlights."""
    def section(title, rows):
        if not rows:
            return
        value = "\n".join(f"• {row}" for row in rows)
        if len(value) <= 1024 and len(card) + len(title) + len(value) <= 5900:
            card.add_field(name=title, value=value, inline=False)

    def readings(spec):
        return [f"**{data[key]:,}** {label}" for key, label in spec
                if key in data and key not in highlighted]

    raid = readings(((raids.PULLS, "boss pulls"), (raids.HOURS, "hours in boss fights"),
                     (raids.POTIONS, "combat potions"), (raids.SWEEPS, "Onyxia tail swipes")))
    if data.get(raids.PULLS) and raids.KILLS in data:
        pulls, kills = data[raids.PULLS], data[raids.KILLS]
        if 0 <= kills <= pulls:
            raid.append(f"**{kills / pulls:.0%}** of pulls ended in a kill")
    section("Hyped raids · 2026", raid)

    bosses = dungeon_counts(data)
    ordered = sorted(((bosses[b.casefold()], b) for b in FINAL_BOSSES
                      if bosses.get(b.casefold())), key=lambda pair: (-pair[0], pair[1]))
    if ordered:
        section("Most defeated dungeon bosses · Lifetime",
                [f"**{n:,}** × {boss}" for n, boss in ordered[:3]])

    for title, spec in (
        ("Supplies", (("Flasks consumed", "flasks"), ("Elixirs consumed", "elixirs"),
                      ("Mana potions consumed", "mana potions"), ("Health potions consumed", "healing potions"),
                      ("Healthstones used", "healthstones"), ("Bandages used", "bandages"))),
        ("Adventures", (("Total kills", "kills"), ("Total Honorable Kills", "honourable kills"),
                        ("Quests completed", "quests completed"), ("Quests abandoned", "quests abandoned"),
                        ("Total deaths", "deaths"), ("Deaths from falling", "falling deaths"),
                        ("Fish caught", "fish caught"), ("Duels won", "duels won"))),
        ("Travel", (("Flight paths taken", "flights"), ("Number of times hearthed", "hearths"),
                    ("Summons accepted", "summons"), ("Times camped", "camps"))),
    ):
        values = []
        for label, unit in spec:
            keys = [key for key in data if base_metric(key) == label.casefold()]
            if len(keys) == 1:
                values.extend(readings([(keys[0], unit)]))
        if values:
            section(title + " · Lifetime", values)


def personal(snapshot, name, *, guild=None, portrait=None):
    icons = guild_icons(guild)
    data = snapshot.records(name)
    # Rank by percentile, not raw rank alone; show every curated first place.
    candidates = []
    for title, metric, unit in POSITIVE + special_awards(snapshot):
        if data.get(metric, 0) <= 0:
            continue
        ranked = snapshot.ranking(metric)
        rank = 1 + sum(v > data[metric] for _, v in ranked)
        if rank == 1 or len(ranked) >= 5:
            candidates.append(((rank - 1) / max(1, len(ranked) - 1), rank, title, metric, unit))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    lines = [f"# {safe(name)}"]
    highlighted = set()
    if candidates:
        _, rank, title, metric, unit = candidates[0]
        lines.append(f"## {category_icon(icons, metric)}{title}\n"
                     f"{reading(metric, data[metric], unit)} · {rank_label(rank, icons)}"
                     + (f"\n*{winner_line(metric)}*" if rank == 1 else ""))
        # Retain every curated first-place achievement even if there are more
        # than six. Other highlights fill up to six total where available.
        winners = [row for row in candidates[1:] if row[1] == 1]
        others = [row for row in candidates[1:] if row[1] != 1]
        if winners:
            lines.append("## More guild records")
            lines.extend(f"{rank_label(rank, icons)} {category_icon(icons, metric)}"
                         f"{reading(metric, data[metric], unit)}\n*{winner_line(metric)}*"
                         for _, rank, _, metric, unit in winners)
        remaining = others[:max(0, 5 - len(winners))]
        highlighted = {item[3] for item in [candidates[0], *winners, *remaining]}
        if remaining:
            lines.append("## Your standout stats")
            lines.extend(f"{rank_label(rank, icons)} {category_icon(icons, metric)}"
                         f"{reading(metric, data[metric], unit)}"
                         for _, rank, _, metric, unit in remaining)
    card = embed("Hyped Wrapped 2026", "\n\n".join(lines))
    personal_details(card, data, highlighted)
    if not candidates and not card.fields:
        fallback = [f"**{value:,}** · {metric_label(key)[:140]}" for key, value in data.items()
                    if key not in ("Epic items looted", raids.KILLS, raids.CONSUMES) and not money(key)]
        card.description += "\n\n" + ("\n".join(fallback[:6]) or "See Full Statistics for available counters.")
    if portrait:
        card.set_thumbnail(url=portrait)
    return card


def breakdown(snapshot, name, page, *, guild=None):
    icons = guild_icons(guild)
    data = snapshot.records(name)
    keys = sorted(data, key=str.casefold)
    lines = []
    for metric in keys[page * 15:(page + 1) * 15]:
        value = data[metric]
        ranked = snapshot.ranking(metric)
        rank = 1 + sum((v < value if metric == events.IMMORTAL else v > value) for _, v in ranked)
        lines.append(f"{rank_label(rank, icons)} {metric_label(metric)[:140]} · **{value:,}**")
    return embed(f"{name} | Full statistics",
                 "\n".join(lines)
                 + f"\n\nPage {page+1}/{max(1, (len(keys)+14)//15)}"
                 + "\n*Blizzard: Lifetime character records, including activity before joining Hyped.*"
                 + ("\n*Warcraft Logs: public Hyped raid reports in 2026; recorded boss encounters only.*"
                    if snapshot.raid_rows else ""))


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
            portrait = await fetch_portrait(self.snapshot, value)
            await interaction.edit_original_response(content=None,
                embed=personal(self.snapshot, value, guild=interaction.guild, portrait=portrait),
                view=PersonalView(interaction, self.snapshot, value, portrait=portrait))
        else:
            await interaction.response.edit_message(content=None, embed=leaderboard(self.snapshot, value, guild=interaction.guild))


class PersonalView(PrivateView):
    def __init__(self, interaction, snapshot, name, page=None, *, portrait=None):
        super().__init__(interaction, snapshot)
        self.name, self.page = name, page
        self.portrait = portrait
        self.shared = False
        self.share_lock = asyncio.Lock()
        if page is not None:
            self.all_stats.label = "Back"
            for step, label in ((-1, "Previous"), (1, "Next")):
                button = discord.ui.Button(label=label, row=1, disabled=not
                    (0 <= page+step and (page+step)*15 < len(snapshot.records(name))))
                async def navigate(it, step=step):
                    await it.response.edit_message(embed=breakdown(snapshot, name, page+step, guild=it.guild),
                        view=self.with_page(it, page+step))
                button.callback = navigate
                self.add_item(button)

    def with_page(self, interaction, page):
        view = PersonalView(interaction, self.snapshot, self.name, page, portrait=self.portrait)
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
                await interaction.channel.send(embed=personal(self.snapshot, self.name, guild=interaction.guild, portrait=self.portrait), allowed_mentions=MENTIONS)
                self.shared = True
                button.disabled = True
            except (sqlite3.Error, discord.HTTPException):
                await interaction.followup.send("Could not share your Wrapped.", ephemeral=True)
                return
            await interaction.edit_original_response(view=self)
            await interaction.followup.send("Your Wrapped was shared in this private channel.", ephemeral=True)

    @discord.ui.button(label="Full statistics", style=discord.ButtonStyle.secondary)
    async def all_stats(self, interaction, button):
        if self.page is not None:
            await interaction.response.edit_message(
                embed=personal(self.snapshot, self.name, guild=interaction.guild, portrait=self.portrait),
                view=self.with_page(interaction, None))
            return
        await interaction.response.edit_message(embed=breakdown(self.snapshot, self.name, 0, guild=interaction.guild),
            view=self.with_page(interaction, 0))


class Panel(discord.ui.View):
    def __init__(self, cog, *, page=0, count=None):
        super().__init__(timeout=None)
        self.cog = cog
        # The global restart-safe view registers all IDs. Individual messages
        # omit navigation on a single page and disable unavailable directions.
        if count is not None:
            if count <= 1:
                self.remove_item(self.previous)
                self.remove_item(self.next)
            else:
                self.previous.disabled = page == 0
                self.next.disabled = page == count - 1

    async def get_snapshot(self, interaction, *, navigation=False):
        if not private_channel(interaction) or interaction.message is None:
            await interaction.response.send_message("This preview is only available in its private channel.",
                                                    ephemeral=True)
            return None
        await interaction.response.defer(ephemeral=True, thinking=not navigation)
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
            portrait = await fetch_portrait(snap, names[0])
            await interaction.followup.send(
                embed=personal(snap, names[0], guild=interaction.guild, portrait=portrait),
                view=PersonalView(interaction, snap, names[0], portrait=portrait), ephemeral=True)
        else:
            await interaction.followup.send("Choose one of your registered characters.",
                view=Picker(interaction, snap, names, "character"), ephemeral=True)

    async def navigate(self, interaction, step):
        async with BOARD_EDIT:
            await self._navigate(interaction, step)

    async def _navigate(self, interaction, step):
        snap = await self.get_snapshot(interaction, navigation=True)
        if not snap:
            return
        shown = interaction.message.embeds
        marker = (shown[0].footer.text or "") if shown else ""
        # Only legacy multi-page awards use "Page n/m". Both new and older
        # two-page boards support the same restart-safe directional buttons.
        if shown and not re.fullmatch(r"Page (\d+)/(\d+)", marker):
            if not private_channel(interaction):
                return
            target = 1 if step > 0 else 0
            # Old posts started on Hyped Awards. Render the opposite board
            # from the message so both orders work after a restart.
            render = guild_awards if shown[0].title in (WCL_TITLE, LEGACY_WCL_TITLE) else wcl_board
            board = render(snap, guild=interaction.guild)
            await interaction.edit_original_response(embed=board,
                view=Panel(self.cog, page=target, count=2), allowed_mentions=MENTIONS)
            return
        pages = awards_pages(snap, guild=interaction.guild)
        # The displayed footer is the current page; no mutable global page
        # state, so messages and bot restarts stay independent.
        current = 0
        if interaction.message.embeds:
            footer = interaction.message.embeds[0].footer.text or ""
            match = re.fullmatch(r"Page (\d+)/(\d+)", footer)
            if match:
                current = int(match.group(1)) - 1
        target = min(len(pages) - 1, max(0, current + step))
        if not private_channel(interaction):
            await interaction.followup.send("This channel is no longer private.", ephemeral=True)
            return
        await interaction.edit_original_response(embed=pages[target],
            view=Panel(self.cog, page=target, count=len(pages)), allowed_mentions=MENTIONS)

    @discord.ui.button(label="Previous", custom_id="hyped_wrapped_v2:previous")
    async def previous(self, interaction, button):
        await self.navigate(interaction, -1)

    @discord.ui.button(label="Next", custom_id="hyped_wrapped_v2:next")
    async def next(self, interaction, button):
        await self.navigate(interaction, 1)

