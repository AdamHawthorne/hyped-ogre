"""Private Phase 1 market preview. No API traffic until explicitly configured."""

import asyncio
import html
import io
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime
from pathlib import Path
from statistics import median
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont

from ..core.emojis import markup
from . import market_insights, market_lab, market_open, market_usage, raid_market
from . import market_store as store
from .characters.guild_craft_sync import access_token
from .classrooms.config import GUILD_ID
from .market_catalog import GUIDES, ITEMS

BASE = "https://eu.api.blizzard.com/data/wow"
GUILD = discord.Object(id=GUILD_ID)
FEEDS = {"items": "", "commodities": "/commodities"}
HOUSE = 113
POLL = 300


def money(p):
    if p is None:
        return "no buyout"
    g, r = divmod(round(p), 10000)
    return f"{g:,}g {r // 100}s {r % 100}c"


def change(a, b):
    return f"{(b / a - 1):+.1%}" if a and b is not None else "n/a"


def freshness(state):
    lines = []
    for f in FEEDS:
        if f not in state:
            lines.append(f"Missing {f} feed")
            continue
        _, t, _, _ = state[f]
        warning = "STALE · " if time.time() - t > store.MAX_INTERVAL else ""
        lines.append(
            f"{warning}{f.title()} · <t:{t}:F> (<t:{t}:R>) · {time.strftime('%H:%M:%S UTC', time.gmtime(t))}"
        )
    return "\n".join(lines)


def hourly_volume(points):
    """Group changes by the UTC hour of the reporting snapshot."""
    hours = {}
    for stamp, _, _, incoming, outgoing in points:
        if incoming is None and outgoing is None:
            continue
        pair = hours.setdefault(stamp // 3600, [0, 0])
        pair[0] += incoming or 0
        pair[1] += outgoing or 0
    return hours


def chart(points, days):
    img = Image.new("RGB", (1080, 520), "black")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=19)

    def label(x, y, s, color="white", anchor="lt"):
        d.text((x, y), s, font=font, fill=color, anchor=anchor)

    mint, blue, pink = "#46efc1", "#78aeff", "#ff87a1"
    start, end = points[0][0], points[-1][0]

    def x(t):
        return 192 + round(846 * (t - start) / max(1, end - start))

    prices = [p for _, p, *_ in points if p is not None]
    label(20, 16, "Lowest unit buyout", mint)
    if prices:
        lo, hi = min(prices), max(prices)
        for frac in [0, 0.5, 1] if hi - lo >= 2 else [0, 1] if hi != lo else [0.5]:
            y = round(213 - 150 * frac)
            d.line((178, y, 1050, y), "#263139")
            label(166, y, money(lo + frac * (hi - lo)), "#c3ccd4", "rm")
        prev = None
        for t, p, *_ in points:
            if p is None:
                prev = None
                continue
            pos = (x(t), 213 - round(150 * (p - lo) / (hi - lo)) if hi > lo else 138)
            if prev and t - prev[0] <= store.MAX_INTERVAL:
                d.line((prev[1], pos), mint, width=3)
            d.circle(pos, 2 if len(points) > 100 else 4, mint)
            prev = t, pos
    else:
        label(192, 124, "No buyouts observed")
    hours = hourly_volume(points)
    peak = max((max(pair) for pair in hours.values()), default=0)
    label(20, 253, "In", blue)
    label(76, 253, "Out", pink)
    value = f"{peak:,}" if hours else "pending"
    label(1050, 253, f"Peak hourly volume {value}", anchor="rt")
    for n in sorted({0, peak // 2, peak}):
        y = 442 - round(130 * n / max(1, peak))
        d.line((178, y, 1050, y), "#263139")
        label(166, y, f"{n:,}", "#c3ccd4", "rm")
    bins = {}
    reported = {point[0] // 3600: point[0] for point in points}
    for hour, pair in hours.items():
        prior = bins.setdefault(round(x(reported[hour]) / 12) * 12, [0, 0])
        for i, n in enumerate(pair):
            prior[i] = max(prior[i], n)
    for xx, pair in bins.items():
        for offset, n, color in zip((-5, 1), pair, (blue, pink)):
            if n:
                d.rectangle(
                    (
                        xx + offset,
                        442 - max(1, round(130 * n / peak)),
                        xx + offset + 4,
                        441,
                    ),
                    fill=color,
                )
    if not hours:
        label(192, 365, "Waiting for another snapshot")
    label(20, 476, "UTC", "#c3ccd4")
    ticks = 5 if end > start else 1
    for i in range(ticks):
        t = start + round((end - start) * i / 4)
        label(
            x(t),
            476,
            time.strftime("%d %b %H:%M", time.gmtime(t)),
            "#c3ccd4",
            "rt" if i == 4 else "mt",
        )
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def report(path, item, qty, days):
    title, points, filled, cost = store.quote(path, item, qty, days)
    state = store.state(path)
    stamp = points[-1][0] if points else max((v[1] for v in state.values()), default=0)
    status = f"Last update <t:{stamp}:R>" if stamp else "Waiting for first update"
    if stamp and time.time() - stamp > store.MAX_INTERVAL:
        status += " · STALE"
    for feed in FEEDS:
        if feed not in state:
            status += f" · Missing {feed}"
    if not points:
        return {
            "content": f"No observations for {title} (#{item}) in this period.\n{status}"
        }
    flows = store.breakdown(path, item, points)
    first, last = points[0], points[-1]
    volume = "No comparable snapshots yet"
    if any(p[3] is not None for p in points):
        volume = f"+{sum(p[3] or 0 for p in points):,} in · {sum(p[4] or 0 for p in points):,} out"
    sold = sum(parts[0] for parts in flows.values())
    if sold:
        volume += f" · Est. sales **{sold:,}**"
    embed = discord.Embed(
        title=title,
        colour=0x46EFC1,
        description=status,
    )
    embed.add_field(
        name="Lowest / unit", value=f"{money(last[1])} ({change(first[1], last[1])})"
    )
    embed.add_field(
        name="Listed units", value=f"{last[2]:,} ({change(first[2], last[2])})"
    )
    with store.db(path) as c:
        now = time.time()
        daily = watch_range(c, item, now, separator="\n")
        # The same seven-day window for every chart length, including one day.
        prices = c.execute(
            """select t,min(p) from history where item=? and t>? and t<=?
            and p>0 and q>0 group by t order by t""",
            (item, now - 7 * store.DAY, now),
        )
        buy_time = raid_market.best_buy(prices, now)
    volume += f"\n**Best time to buy:** {buy_time}"
    embed.add_field(name="24h unit buyout", value=daily)
    if qty > 1:
        # Preserve the bulk quote only when /price explicitly requests it.
        embed.add_field(
            name=f"Buying {qty:,} units",
            value=f"{filled:,}/{qty:,} units · {money(cost)}",
            inline=False,
        )
    embed.add_field(name="Observed volume", value=volume, inline=False)
    embed.set_image(url="attachment://market.png")
    return {
        "embed": embed,
        "file": discord.File(chart(points, days), filename="market.png"),
    }


ROOM = 1585405793514033232
UK = ZoneInfo("Europe/London")
BOES = {
    647: "Destiny",
    14551: "Edgemaster's Handguards",
    14555: "Alcor's Sunrazor",
    14553: "Sash of Mercy",
    2244: "Krol Blade",
    812: "Glowing Brightwood Staff",
}
THUMB = "https://i.vgy.me/aVktlR.png"
CLASSES = sorted({key.split("/")[0] for key in GUIDES})
BASKETS = {
    "⚗️ Alchemy": (
        13510,
        13511,
        13512,
        274273,
        274274,
        274275,
        274276,
        13444,
        13446,
        13454,
        13452,
        13455,
        250937,
        250943,
        250341,
        250333,
    ),
    "✨ Enchanting": (16203, 16204, 14344, 16202, 14343, 20750, 20747, 20746),
    "🍖 Cooking": (
        250070,
        250071,
        250072,
        250069,
        250081,
        250068,
        249870,
        13933,
        13935,
        12217,
    ),
    "⚒️ Blacksmithing": (12404, 12643, 18262, 12360, 12359, 11371),
    "💣 Engineering": (10646, 15993, 16005, 18641, 16040, 260817, 260814),
    "🧵 Tailoring": (14342, 14048, 14047, 14256, 14341, 4339),
    "🪡 Leatherworking": (8170, 15407, 8171, 12810, 15417, 15410),
    "🌿 Herbalism": (13468, 13467, 13463, 13465, 13466, 13464, 8846, 8838),
    "⛏️ Mining": (10620, 12363, 12365, 12359, 3858, 7911, 11370),
}
WATCH = {
    **store.STAPLES,
    **ITEMS,
    12811: "Righteous Orb",
    12800: "Azerothian Diamond",
    7068: "Elemental Fire",
    7078: "Essence of Fire",
    12803: "Living Essence",
}
# Curated raid choices only. Order also breaks ties after sales and guide coverage.
ESSENTIALS = {
    "Flasks": (13512, 13510, 13511, 274274, 274273, 274275, 274276),
    "Elixirs": (
        13452,
        13454,
        250341,
        250333,
        250329,
        250335,
        250351,
        250337,
        250343,
        9264,
        21546,
        6373,
    ),
    "Food": (250070, 250071, 250072, 250069, 250081, 249870, 13933, 250066, 12217),
    "Weapon buffs": (18262, 20749, 20750, 20747, 277502, 277500, 277501, 3829, 3824),
    "Combat potions": (13444, 13446, 13442, 250943, 250937, 250949, 13455, 18253),
    "Protection potions": (13457, 13459, 13458, 13456, 13461, 13460),
    "Raid utility": (20520, 10646, 12451, 12460, 12820, 7676, 5634, 3387),
}
COVERAGE = {
    item: sum(item in ids for ids in GUIDES.values())
    for items in ESSENTIALS.values()
    for item in items
}
WATCH = {
    item: name for item, name in WATCH.items() if item not in ITEMS or item in COVERAGE
}


# Archon WoW Forever Hyjal consumables, checked 23 Dec 2026. Snapshot only.
# https://www.archon.gg/wow-forever/builds/{spec}/{class}/20-player/consumables-and-enchants/normal/all-bosses
HYJAL = {
    "druid/balance": [
        20750,
        13512,
        13454,
        13452,
        250343,
        13935,
        20746,
        9155,
        13510,
        13511,
        13928,
        250066,
        13444,
        13446,
        20747,
    ],
    "druid/feral": [13510, 13442, 250069, 12643],
    "druid/restoration": [
        13452,
        250341,
        20747,
        13511,
        250333,
        249870,
        249876,
        250066,
        20750,
        13510,
        13512,
        20007,
    ],
    "hunter/beast-mastery": [13511, 13444, 20747, 250069],
    "hunter/marksmanship": [
        20747,
        13511,
        13510,
        13452,
        250341,
        9206,
        250069,
        13934,
        13928,
        20007,
        274274,
    ],
    "hunter/survival": [13511, 13444, 250069, 12404],
    "mage/arcane": [13512, 13444, 13935, 20750],
    "mage/fire": [20750, 13444, 13512, 13935, 20746, 13446, 13928, 20747, 250068],
    "mage/frost": [13512, 13444, 13935, 20750],
    "paladin/holy": [
        20747,
        13511,
        13452,
        250333,
        250341,
        249870,
        250066,
        20750,
        13510,
        13512,
        13928,
        20007,
        13444,
    ],
    "paladin/protection": [
        13510,
        13512,
        13452,
        13454,
        9206,
        250068,
        13935,
        20750,
        3829,
        3824,
        9155,
        20452,
        13455,
    ],
    "paladin/retribution": [13512, 13444, 13935, 3824],
    "priest/discipline": [
        13444,
        13511,
        249870,
        250066,
        249876,
        20747,
        20750,
        20746,
        13935,
    ],
    "priest/holy": [
        20747,
        13511,
        13452,
        250333,
        250341,
        249870,
        249876,
        250066,
        20750,
        13510,
        13512,
        20007,
    ],
    "priest/shadow": [
        13512,
        9264,
        13454,
        13452,
        13935,
        20750,
        20746,
        9155,
        13511,
        249870,
        250066,
        274273,
        13444,
    ],
    "rogue/assassination": [
        13510,
        274274,
        274273,
        13452,
        9206,
        250335,
        250069,
        13934,
        12404,
        13928,
        13446,
    ],
    "rogue/combat": [
        13510,
        13452,
        9206,
        9187,
        250069,
        13934,
        12404,
        13512,
        13513,
        13928,
        13446,
    ],
    "rogue/subtlety": [13510, 13446, 250069, 12404],
    "shaman/elemental": [13512, 13444, 13935, 20750],
    "shaman/enhancement": [
        13512,
        13510,
        13511,
        13452,
        13454,
        9206,
        250066,
        20452,
        3824,
        12643,
        13444,
    ],
    "shaman/restoration": [13444, 13511, 20747, 249870],
    "warlock/affliction": [13512, 13444],
    "warlock/demonology": [
        13444,
        13512,
        13935,
        20750,
        20746,
        13446,
        13928,
        20747,
        250066,
    ],
    "warlock/destruction": [
        13444,
        13512,
        13935,
        250068,
        20750,
        20746,
        13928,
        13446,
        20747,
        250066,
    ],
    "warrior/arms": [9206, 13452, 13442, 20452, 12404],
    "warrior/fury": [13510, 13442, 20452, 12404, 9206, 13445, 13452],
    "warrior/protection": [13510, 250068, 20452, 250069, 12404, 12643, 18262, 13455],
}

CLASS_OPTIONS = {
    "Flasks": ESSENTIALS["Flasks"] + (13506, 13513),
    "Elixirs": tuple(i for i, n in ITEMS.items() if "Elixir" in n) + (9088,),
    "Food": ESSENTIALS["Food"]
    + (
        250068,
        274971,
        20452,
        13931,
        250067,
        13928,
        13934,
        13935,
        13932,
        249876,
        267341,
        13810,
        250065,
    ),
    "Weapon buffs": ESSENTIALS["Weapon buffs"]
    + (8928, 8985, 12643, 12404, 20746, 277499),
    "Combat potions": ESSENTIALS["Combat potions"]
    + (9224, 250955, 250953, 250951, 250950, 241650, 282013),
    "Protection potions": ESSENTIALS["Protection potions"] + (9036, 250954),
    "Raid utility": (
        20520,
        7676,
        5634,
        3387,
        20008,
        9172,
        2459,
        10305,
        12662,
        13180,
        11951,
        11952,
        15723,
        277493,
    ),
    "Juju and other buffs": (
        12451,
        12460,
        12820,
        12455,
        12457,
        246948,
        21151,
        21114,
        227286,
        18269,
        18284,
        20079,
        8410,
        8411,
        8412,
        8423,
        8424,
        11563,
        5206,
        21519,
    ),
    "Engineering": (
        10646,
        260817,
        260814,
        15993,
        16005,
        16040,
        18641,
        260816,
        260818,
        16023,
        18587,
        18588,
        260825,
        260830,
    ),
    "Ammunition": (274387, 274388),
}
CLASS_ITEMS = set().union(*CLASS_OPTIONS.values())


def guide_items(key):
    return (set(GUIDES[key]) | set(HYJAL.get(key.rsplit("/", 1)[0], ()))) & CLASS_ITEMS


def popularity(c, now, items):
    return {
        i: c.execute(
            "select coalesce(sum(sales),0) from flows where item=? and t>=?",
            (i, now - store.DAY),
        ).fetchone()[0]
        for i in items
    }


def ranked(available, sales, observed):
    for title, items in CLASS_OPTIONS.items():
        choices = [i for i in items if i in available]
        choices.sort(
            key=lambda i: (
                i in observed,
                i in COVERAGE,
                sales.get(i, 0),
                COVERAGE.get(i, 0),
            ),
            reverse=True,
        )
        if choices:
            yield title, choices


def profession_icons(guild):
    return {
        e.name.casefold(): str(e) for e in getattr(guild, "emojis", ()) if e.available
    }


def link(item):
    return f"[{BASKET_NAMES[item]}](https://www.wowhead.com/forever/item={item})"


def compact(price):
    gold, rem = divmod(round(price), 10000)
    silver, copper = divmod(rem, 100)
    return (
        " ".join(
            f"{n}{unit}" for n, unit in ((gold, "g"), (silver, "s"), (copper, "c")) if n
        )
        or "0c"
    )


def direction(value):
    return (
        "↗" if value > 0.0005 else "↘" if value < -0.0005 else "→"
    ) + f" {abs(value):.1%}"


def spec_label(key):
    _, spec, role = key.split("/")
    name = spec.replace("-", " ").title()
    if spec == "feral":
        name += " Tank" if role.endswith("tank") else " DPS"
    return name


def class_pages(path, cls, selected="all"):
    guides = {
        k: v
        for k, v in GUIDES.items()
        if k.startswith(cls + "/") and selected in ("all", k)
    }
    ids = set().union(*(guide_items(k) for k in guides))
    observed = set().union(*(HYJAL.get(k.rsplit("/", 1)[0], ()) for k in guides))
    prices = {}
    with store.db(path) as c:
        c.execute("begin")
        sales = popularity(c, time.time(), ids)
        for item in ids:
            price = c.execute(
                "select min(p) from live where item=? and p is not null", (item,)
            ).fetchone()[0]
            if price:
                prices[item] = price
    links = []
    for key in guides:
        name = spec_label(key)
        links.append(f"[{name}](https://www.wowhead.com/forever/guide/classes/{key})")
    state = store.state(path)
    fresh = len(state) == 2 and all(
        time.time() - row[1] <= store.MAX_INTERVAL for row in state.values()
    )
    sections = []
    for title, choices in ranked(prices, sales, observed):
        lines = []
        for i in choices:
            line = f"**{link(i)}**  **{compact(prices[i])}**"
            if len("\n".join([*lines, line])) > 1024:
                sections.append((title, "\n".join(lines)))
                lines = []
                title = title.split(" · ")[0] + " · continued"
            lines.append(line)
        sections.append((title, "\n".join(lines)))
    pages = []
    for start in range(0, max(len(sections), 1), 4):
        card = discord.Embed(title=f"{cls.title()} · Raid consumables", colour=0xE9B95C)
        card.set_thumbnail(url=THUMB)
        card.description = " · ".join(links)
        if not fresh:
            card.description += "\n**Snapshot stale or incomplete**"
        if not sections:
            card.description += "\nNo priced consumables available right now."
        for name, value in sections[start : start + 4]:
            card.add_field(
                name=name,
                value=value,
                inline=False,
            )
        if len(sections) > 4:
            card.set_footer(text=f"Page {len(pages) + 1} of {(len(sections) + 3) // 4}")
        pages.append(card)
    return pages


class Pages(discord.ui.View):
    def __init__(self, pages, path, cls):
        super().__init__(timeout=300)
        self.path = path
        self.cls = cls
        self.spec.options = [discord.SelectOption(label="All specs", value="all")] + [
            discord.SelectOption(label=spec_label(k), value=k)
            for k in GUIDES
            if k.startswith(cls + "/")
        ]
        self.pages = pages
        self.index = 0
        self.previous.disabled = True
        self.next_page.disabled = len(pages) == 1

    @discord.ui.select(placeholder="Filter by spec", row=1)
    async def spec(self, interaction, select):
        selected = interaction.data["values"][0]
        if selected not in {option.value for option in self.spec.options}:
            return
        await interaction.response.defer()
        self.pages = await asyncio.to_thread(class_pages, self.path, self.cls, selected)
        self.index = 0
        self.previous.disabled = True
        self.next_page.disabled = len(self.pages) == 1
        for option in self.spec.options:
            option.default = option.value == selected
        await interaction.edit_original_response(embed=self.pages[0], view=self)

    async def move(self, interaction, step):
        self.index = max(0, min(len(self.pages) - 1, self.index + step))
        self.previous.disabled = self.index == 0
        self.next_page.disabled = self.index == len(self.pages) - 1
        await interaction.response.edit_message(embed=self.pages[self.index], view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        await self.move(interaction, -1)

    @discord.ui.button(label="Next")
    async def next_page(self, interaction, button):
        await self.move(interaction, 1)


class Supplies(discord.ui.View):
    def __init__(self, path):
        super().__init__(timeout=None)
        self.path = path
        self.classes.options = [
            discord.SelectOption(
                label=cls.title(), value=cls, emoji=markup(cls.title())
            )
            for cls in CLASSES
        ]

    @discord.ui.select(
        custom_id="ogre:market:class:v1", placeholder="Raid consumables by class"
    )
    async def classes(self, interaction, select):
        cls = interaction.data["values"][0]
        if cls not in CLASSES or interaction.guild_id != GUILD_ID:
            return
        await interaction.response.defer(ephemeral=True)
        pages = await asyncio.to_thread(class_pages, self.path, cls)
        await interaction.followup.send(
            embed=pages[0], view=Pages(pages, self.path, cls), ephemeral=True
        )


BASKET_NAMES = {
    **raid_market.NAMES,
    **BOES,
    **WATCH,
    **ITEMS,
    13928: "Grilled Squid",
    16202: "Lesser Eternal Essence",
    14343: "Small Brilliant Shard",
    12359: "Thorium Bar",
    11371: "Dark Iron Bar",
    14048: "Bolt of Runecloth",
    14047: "Runecloth",
    14256: "Felcloth",
    14341: "Rune Thread",
    4339: "Bolt of Mageweave",
    8170: "Rugged Leather",
    15407: "Cured Rugged Hide",
    8171: "Rugged Hide",
    12810: "Enchanted Leather",
    15417: "Devilsaur Leather",
    15410: "Scale of Onyxia",
    10620: "Thorium Ore",
    12365: "Dense Stone",
    3858: "Mithril Ore",
    7911: "Truesilver Ore",
    11370: "Dark Iron Ore",
}


def watch_range(c, item, now, *, separator=" · "):
    # Compare the cheapest unit buyout at each snapshot. Latest wins ties.
    points = c.execute(
        """
        select t,min(p) from history
        where item=? and t>=? and t<=? and p>0 and q>0
        group by t order by t desc
    """,
        (item, now - store.DAY, now),
    ).fetchall()
    if not points:
        return "No buyout seen in 24h"
    low_at, low = min(points, key=lambda row: row[1])
    high_at, high = max(points, key=lambda row: row[1])
    if low == high:
        label = "Only snapshot" if len(points) == 1 else "Unchanged · last seen"
        return f"{label} {compact(low)} at <t:{low_at}:t>"
    return f"Low {compact(low)} at <t:{low_at}:t>{separator}High {compact(high)} at <t:{high_at}:t>"


def raid_trend(c, item, price):
    # Match the feed with the cheapest live listing. Skip missing or stale
    # reference points instead of treating them as an unchanged price.
    row = c.execute(
        """select h.p from feed f join history h on h.f=f.f
        where h.item=? and h.p>0 and h.q>0
        and exists(select 1 from live l where l.f=f.f and l.item=h.item and l.p=?)
        and h.t between f.stamp-11700 and f.stamp-9900
        order by abs(h.t-(f.stamp-10800)), h.t desc limit 1""",
        (item, price),
    ).fetchone()
    return f" {direction(price / row[0] - 1)}" if row else ""


def watch_title(icons):
    return f"{icons.get('telescope', '🔭')} Watchlist - Message chat for a price check."


def watch_lines(c, now, *, raid=False):
    entries = []
    for rank, (item, _, name, price) in enumerate(store.most_requested(c, now), 1):
        label = discord.utils.escape_markdown(
            (name or BASKET_NAMES.get(item) or f"Item {item}")[:48]
        )
        cost = f" · {compact(price)}" if price else ""
        if raid and price:
            cost += raid_trend(c, item, price)
        entries.append(
            f"{rank}. [{label}](https://www.wowhead.com/forever/item={item}){cost}\n   "
            + watch_range(c, item, now)
        )
    return entries


def watch_fields(title, entries):
    # Never split an item from its low/high times across Discord fields.
    fields = []
    value = ""
    for entry in entries:
        if len(value) + 1 + len(entry) > 1024:
            fields.append((title if not fields else "\u200b", value))
            value = ""
        value = (value + "\n" + entry).lstrip()
    fields.append((title if not fields else "\u200b", value))
    return fields


def listing_rows(rows):
    return "\n".join(f"• {row}" for row in rows)


def heading_list(title, rows):
    return f"\n**{title}**\n{listing_rows(rows)}"


def brief(path, now, icons=None) -> discord.Embed | None:
    card = discord.Embed(colour=0xE9B95C)
    card.set_thumbnail(url=THUMB)
    state = store.state(path)
    if any(f not in state or now - state[f][1] > store.MAX_INTERVAL for f in FEEDS):
        return None
    end = min(v[1] for v in state.values())
    card.description = "## Ogre AH Trends and Checker"
    icons = icons or {}
    big_moves = []
    changes = {}
    prices = {}
    listed = {}
    unit_prices = {}
    with store.db(path) as c:
        c.execute("begin")
        requests = watch_lines(c, now)

        start = (
            c.execute(
                "select min(t) from samples where t>=?", (end - store.DAY - 300,)
            ).fetchone()[0]
            or end
        )
        for item in set(WATCH).union(*BASKETS.values()):
            rows = c.execute(
                """select t,min(p),sum(q) from history where item=? and t>=? group by t order by t""",
                (item, now - 7 * store.DAY),
            ).fetchall()
            if not rows:
                continue
            t, p, q = rows[-1]
            if not p or not q or now - t > store.MAX_INTERVAL:
                continue
            listed[item] = q
            unit_prices[item] = p
            old = next(
                (
                    price
                    for stamp, price, _ in rows
                    if start <= stamp < start + 1800 and stamp < t and price
                ),
                None,
            )
            if old and end - start >= 3000:
                changes[item] = p / old - 1
            line = f"{link(item)} · {compact(p)}"
            if item in changes:
                line += f" {direction(changes[item])}"
            prices[item] = line
            if item not in WATCH:
                continue
            prior = [v for _, v, _ in rows[:-1] if v]
            baseline = median(prior) if len(prior) >= 12 else None
            delta = (p - baseline) / baseline if baseline else None
            if delta is not None and abs(delta) >= 0.10:
                signal = f"{link(item)} · {compact(p)} · {delta:+.0%} vs median"
                big_moves.append((abs(delta), signal))
    labels = []
    for name, ids in BASKETS.items():
        available = sorted(
            (i for i in ids if i in listed), key=listed.get, reverse=True
        )
        # Reserve the highest unit price and Mooncloth, then fill by listed units.
        featured = [14342] if 14342 in available else []
        if available:
            featured.append(max(available, key=unit_prices.get))
        top = list(dict.fromkeys(featured + available))[:3]
        if not top:
            continue
        moves = [changes[i] for i in ids if i in changes]
        fallback, profession = name.split(" ", 1)
        icon = icons.get(profession.casefold(), fallback)
        trend = f"  {direction(median(moves))}" if len(moves) >= 3 else ""
        labels.append(
            heading_list(
                f"{icon} {profession}{trend}",
                [prices[i] for i in top],
            )
        )
    if not labels and not big_moves and not requests:
        return None
    if labels:
        card.description += "\n**Profession trends**" + "".join(labels)
    watch = watch_title(icons)
    entries = requests or ["No items yet."]
    # Keep the relative timestamp in Markdown even when the list spans fields.
    entries.append(f"\nLast updated: <t:{end}:R>")
    tail = f"\n**{watch}**\n" + "\n".join(entries)
    # Reserve room for the complete Watchlist before optional moves.
    fields = watch_fields(watch, entries)
    budget = sum(len(title) + len(value) for title, value in fields)
    name = f"{icons.get('moveto', markup('MoveTo'))} Big movers"
    rows = [line for _, line in sorted(big_moves, reverse=True)[:3]]
    while rows:
        section = heading_list(name, rows)
        if len(card.description) + len(section) + len(tail) <= 4096:
            card.description += section
            break
        value = listing_rows(rows)
        if len(card) + len(name) + len(value) + budget <= 6000:
            card.add_field(name=name, value=value, inline=False)
            break
        rows.pop()
    if not card.fields and len(card.description) + len(tail) <= 4096:
        card.description += tail
    else:
        for title, value in fields:
            card.add_field(name=title, value=value, inline=False)
    return card


def raid_brief(path, now, icons=None):
    """Rank by raid use first, then group the selected quotes for the 21:00 board."""
    icon, _ = market_open.guild_labels(icons, BASKET_NAMES, ESSENTIALS)
    with store.db(path) as c:
        c.execute("begin")
        stamps = dict(c.execute("select f,stamp from feed"))
        if any(
            f not in stamps or not 0 <= now - stamps[f] <= store.MAX_INTERVAL
            for f in FEEDS
        ):
            return None
        end = min(stamps[f] for f in FEEDS)
        usage, _ = market_usage.weights(c, now, market_open.USAGE)
        # Keep the four priority groups even on nights with a different boss mix.
        candidates = set(usage) | market_open.FOCUS.keys()
        prices, lines = {}, {}
        for item in sorted(candidates):
            if item not in BASKET_NAMES:
                continue
            row = c.execute(
                "select p,sum(q) from live where item=? and p>0 and q>0 group by p order by p limit 1",
                (item,),
            ).fetchone()
            if not row:
                continue
            price, stock = row
            prices[item] = price
            uses = f" · {usage[item]:,} used" if usage.get(item) else ""
            lines[item] = (
                f"• {link(item)} · **{compact(price)}**"
                f"{raid_trend(c, item, price)} · {stock:,} listed{uses}"
            )
        requests = store.most_requested(c, now)
    # Rank by replacement value. Reserve one quote per priority before filling
    # remaining space with the highest-impact supplies across all categories.
    ranked = sorted(prices, key=lambda i: usage.get(i, 0) * prices[i], reverse=True)
    groups = (
        (market_open.MONGOOSE,),
        market_open.FLASKS,
        (market_open.DEMON,),
        market_open.EXPLOSIVES,
    )
    first = {next((i for i in ranked if i in group), None) for group in groups}
    ranked = [i for i in ranked if usage.get(i) or i in first]
    ranked.sort(key=lambda i: i not in first)
    heading = "## Raid consumes"
    footer = f"-# Last updated: <t:{end}:R>"
    alchemy = (
        CLASS_OPTIONS["Flasks"]
        + CLASS_OPTIONS["Elixirs"]
        + CLASS_OPTIONS["Combat potions"]
        + (13443,)  # Superior Mana Potion
    )
    headers = {
        "Alchemy": icon("alchemy"),
        "Engineering": icon("engineering"),
        "Misc": icon("misc", "ogrecoin", "ogrecrown"),
    }
    sections = {name: [] for name in headers}

    def render():
        blocks = [
            "\n".join([f"**{headers[name]}{name}**", *rows])
            for name, rows in sections.items()
            if rows
        ]
        return "\n\n".join([*blocks, footer])

    def add(group, line):
        # Include every header and line break in Discord's shared text limit.
        sections[group].append(line)
        if len((heading + render()).encode("utf-16-le")) > 3900 * 2:
            sections[group].pop()
            return False
        return True

    shown = set()
    for item in ranked[:18]:
        if item in market_open.EXPLOSIVES:
            group = "Engineering"
        elif item in alchemy:
            group = "Alchemy"
        else:
            group = "Misc"
        if add(group, lines[item]):
            shown.add(item)

    checks = 0
    for item, _, name, price in requests:
        if item in shown:
            continue
        title = discord.utils.escape_markdown(
            (name or BASKET_NAMES.get(item) or f"Item {item}")[:36]
        )
        cost = compact(price) if price else "no buyout"
        if add(
            "Misc",
            f"• [{title}](https://www.wowhead.com/forever/item={item}) · {cost} · price check",
        ):
            checks += 1
        if checks == 3:
            break
    if not shown and not checks:
        return None
    return heading, render()


def raid_view(payload):
    heading, body = payload
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay(heading), accessory=discord.ui.Thumbnail(THUMB)
            ),
            discord.ui.TextDisplay(body),
            accent_color=0xE9B95C,
        )
    )
    return view


def query_text(raw):
    raw = raw.strip()
    link = re.fullmatch(
        r"<?https://(?:www\.)?wowhead\.com/(?:[\w-]+/)*item=(\d{1,10})(?:/[^\s>]*)?>?",
        raw,
        re.IGNORECASE,
    )
    if link:
        return link[1], True
    prefix = re.match(
        r"^(?:price\s*check|pc|check|price)\b[\s:?-]*(?:for\s+|on\s+)?",
        raw,
        re.IGNORECASE,
    )
    term = raw[prefix.end() :] if prefix else raw
    term = term.strip(" ?!.[]")
    if (
        not term
        or len(term) > 100
        or (len(term) < 3 and not term.isdigit())
        or any(x in term for x in ("<", ">", "@", "://", "\n"))
        or raw.startswith(("/", "!"))
    ):
        return "", False
    return term, bool(prefix)


def opening_icons(guild):
    """Read the guild cache on the bot loop before rendering off-thread."""
    return {
        e.name: str(e) for e in getattr(guild, "emojis", ())
        if e.available and e.is_usable()
    }


def opening_text(path, now, icons=None):
    return market_open.opening(path, now, ESSENTIALS, BASKET_NAMES, compact, icons)


def slot(now):
    local = now.astimezone(UK)
    if local.hour in (9, 21) and local.minute < 15:
        return local.strftime("%Y-%m-%d-%H")
    return None


def english(name):
    if isinstance(name, dict):
        name = name.get("en_GB") or name.get("en_US")
    return name.strip() if isinstance(name, str) and name.strip() else None


def wowhead_name(data, item):
    # Only accept an unambiguous item record for the requested Forever ID.
    # Extract the two scalar fields without evaluating XML declarations/entities.
    text = data.decode("utf-8-sig")
    records = re.findall(r'<item\s+id=["\'](\d+)["\'][^>]*>', text)
    if records != [str(item)] or "<wowhead>" not in text:
        return None
    match = re.search(
        r"<item\s+id=[^>]*>\s*<name>(?:<!\[CDATA\[(.*?)\]\]>|([^<]+))</name>", text
    )
    if not match or "</item>" not in text or "</wowhead>" not in text:
        return None
    name = (match[1] or html.unescape(match[2] or "")).strip()
    if re.fullmatch(r"[^<>\[\]@\x00-\x1f]{1,100}", name) and any(
        c.isalpha() for c in name
    ):
        return name
    return None


class ItemChoice(discord.ui.View):
    def __init__(self, cog, author, matches, qty, days, private):
        super().__init__(timeout=120)
        self.original_id = None
        select = discord.ui.Select(
            placeholder="Choose an item",
            options=[
                discord.SelectOption(label=f"{name[:80]} (#{item})", value=str(item))
                for item, name in matches
            ],
        )

        async def pick(interaction):
            if interaction.user.id != author:
                await interaction.response.send_message(
                    "Start your own price search to choose an item.", ephemeral=True
                )
                return
            if not private and interaction.channel_id != cog.room:
                await interaction.response.send_message(
                    "Price searches are off here.", ephemeral=True
                )
                return
            if self.is_finished():
                return
            self.stop()
            item = int(select.values[0])
            await interaction.response.defer()
            result = await asyncio.to_thread(report, cog.path, item, qty, days)
            file = result.pop("file", None)
            sent = await interaction.edit_original_response(
                content=result.pop("content", None),
                view=None,
                attachments=[file] if file else [],
                **result,
            )
            if not private and interaction.channel_id == ROOM and "embed" in result:
                await asyncio.to_thread(
                    store.track_reply, cog.path, sent.id, item, self.original_id
                )

        select.callback = pick
        self.add_item(select)


def lab_report(c, now, item_id=None):
    rows, states, warnings = market_insights.readings(c, now, item_id)
    title = "Ogre AH · Market report"
    if item_id is not None:
        title = BASKET_NAMES.get(item_id, f"Item #{item_id}")
    card = discord.Embed(title=title, colour=0xE9B95C)
    if not states:
        card.description = (
            "\n".join(warnings) or "Waiting for a fresh research snapshot."
        )
        return card
    card.description = "\n".join(
        [
            f"Updated <t:{min(t for t, _ in states.values())}:R> · Prices compared with up to 7 days of history",
            *warnings,
        ]
    )

    def section(name, value):
        if value:
            card.add_field(name=name, value=value, inline=False)

    if item_id is not None:
        card.url = f"https://www.wowhead.com/forever/item={item_id}"
        for row in rows:
            section(row.feed.capitalize(), market_insights.item_text(row, compact))
            if row.feed == "commodities":
                section(
                    "72h paper trade",
                    market_insights.plan_text(
                        states[row.feed][1], str(item_id), compact
                    ),
                )
            section("UK trading windows", market_insights.windows(c, row))
        if not rows:
            section(
                "No current data",
                "This item has no priced listing in the latest tracked selection.",
            )
    else:
        overview = market_insights.overview(rows)
        if overview:
            card.description += "\n\n" + overview
        cheap, high, resales = market_insights.shortlist(rows)
        ready = sum(r.usual is not None for r in rows)
        if not ready:
            section(
                "Building price history",
                "Waiting for 12 earlier priced snapshots per item.",
            )
        else:

            def entry(r):
                return (
                    f"{link(r.item)} · **{compact(r.price)}** · {r.move:+.0%} vs median"
                )

            section(
                "Below the usual price",
                "\n".join(
                    f"{entry(r)} · {r.depth:,} within 1% of the low" for r in cheap
                )
                or "No discounts of 10% or more with at least ten units near the low.",
            )
            section(
                "If you have stock to sell",
                "\n".join(f"{entry(r)} · {r.units:,} listed" for r in high)
                or "No tracked buyouts at least 10% above their median.",
            )
            section(
                "Resale watch · 24h",
                "\n".join(
                    f"{link(r.item)} · {r.lot['qty']} × {compact(r.lot['raw'] / r.lot['qty'])} average · {compact(r.break_even)} break-even · {compact(r.forecast)} estimated"
                    for r in resales
                )
                or "No qualifying opportunities. Looking for a discount, partial stack reductions and an 8% cushion above break-even.",
            )
    for feed, (_, state) in states.items():
        if item_id is None or any(r.feed == feed for r in rows):
            section(
                f"24h model · {feed}", market_insights.model_read(state["models"]["24"])
            )
    if item_id is None and "commodities" in states:
        section(
            "Virtual portfolios · 1,000g each",
            market_insights.paper_results(states["commodities"][1]),
        )
        portfolio = states["commodities"][1]
        if "trials" in portfolio:
            section(
                "72h resale experiments",
                market_insights.opportunities(portfolio, link, compact),
            )
            section("Strategy comparison", market_insights.comparison(c, portfolio))
    card.set_footer(
        text="Asking prices only. Paper lots include 1% execution, 1% reserve and a 5% sale cut. Unsold trades are written off after 72h."
    )
    return card


class Market(commands.Cog):
    market = app_commands.Group(
        name="market",
        description="Auction diagnostics",
        guild_ids=[GUILD_ID],
        default_permissions=discord.Permissions(administrator=True),
    )

    def __init__(self, bot):
        self.bot = bot
        self.path = Path(os.getenv("DB_PATH", "bot.db")).with_name("market.db")
        self.house = HOUSE
        self.error = "Starting"
        self.retry = 0
        self.failures = 0
        self.room = 0
        self.name_lock = asyncio.Lock()
        self.next_lookup = 0
        self.next_wowhead = 0
        self.name_errors = {}
        self.name_batch = "pending"
        self.fallback_result = "pending"
        self.previewed = False
        self.board_lock = asyncio.Lock()
        self.last_board = None
        self.usage_status = "Checking archived raids"
        self.usage_client = market_usage.WarcraftLogsClient(
            os.getenv("WCL_CLIENT_ID", ""), os.getenv("WCL_CLIENT_SECRET", "")
        )
        self.raid_usage.start()
        self.poll.start()
        self.bulletin.start()
        self.refresh_replies.start()

    def cog_unload(self):
        self.raid_usage.cancel()
        self.poll.cancel()
        self.bulletin.cancel()
        self.refresh_replies.cancel()

    @tasks.loop(minutes=1)
    async def raid_usage(self):
        try:
            self.usage_status = await market_usage.sync(
                self.path, market_usage.raid_path(), self.usage_client, int(time.time())
            )
        except Exception as exc:
            # Keep failures independent of the AH poll and raid completion.
            self.usage_status = f"Update delayed ({type(exc).__name__})"

    async def get_feed(self, session, f, suffix, state):
        headers = {}
        if f in state:
            headers["If-Modified-Since"] = state[f][0]
        url = f"{BASE}/ruleset/1/auctions/{self.house}{suffix}"
        async with session.get(
            url,
            params={"namespace": "dynamic-forever-eu", "locale": "en_GB"},
            headers=headers,
            allow_redirects=False,
        ) as r:
            if r.status == 304 and f in state:
                await asyncio.to_thread(store.checked, self.path, f)
                return
            if r.status != 200:
                if r.status == 429:
                    self.retry = time.time() + max(
                        600, int(r.headers.get("Retry-After", "600"))
                    )
                raise RuntimeError(f"HTTP {r.status}")
            with tempfile.TemporaryFile() as tmp:
                async for block in r.content.iter_chunked(131072):
                    if tmp.tell() + len(block) > 128 * 1024**2:
                        raise ValueError("Oversized snapshot")
                    await asyncio.to_thread(tmp.write, block)
                tmp.seek(0)
                await asyncio.to_thread(
                    store.ingest,
                    self.path,
                    self.house,
                    f,
                    r.headers["Last-Modified"],
                    tmp,
                    research=set(BASKET_NAMES),
                )

    @tasks.loop(seconds=POLL)
    async def poll(self):
        # Bound the entire backfill, including slow feeds, before the next poll.
        index_until = time.monotonic() + POLL - 30
        stage = "storage"
        try:
            await asyncio.to_thread(store.maintain, self.path, self.house)
            if time.time() < self.retry:
                return
            if shutil.disk_usage(self.path.parent).free < 128 * 1024**2:
                self.error = "Paused · less than 128 MiB free"
                return
            stage = "OAuth"
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=100)
            ) as session:
                token = await access_token(session)
                if not token:
                    raise ValueError("No token")
                session.headers["Authorization"] = "Bearer " + token
                state = await asyncio.to_thread(store.state, self.path)
                for stage, suffix in FEEDS.items():
                    await self.get_feed(session, stage, suffix, state)
                stage = "item names"
                await asyncio.to_thread(
                    store.seed_market_names, self.path, BASKET_NAMES
                )
                await self.index_names(session, index_until)
            for (item,) in await asyncio.to_thread(store.fallback_ids, self.path):
                if not self.next_wowhead <= time.monotonic() < index_until:
                    break
                await self.wowhead_lookup(item)
                await asyncio.sleep(2)
            self.error = "OK"
            self.failures = 0
            if self.retry <= time.time():
                self.retry = 0
        except Exception as exc:  # noqa: BLE001 - preserve scheduler and suppress API details
            self.failures += 1
            reason = (
                str(exc)
                if type(exc) is RuntimeError and str(exc).startswith("HTTP ")
                else type(exc).__name__
            )
            self.error = f"{stage} · {reason}"
            self.retry = max(
                self.retry,
                time.time() + min(1800, 240 * 2 ** min(3, self.failures - 1)),
            )

    @app_commands.command(
        name="price", description="Private EU PvP Horde auction prices and supply"
    )
    @app_commands.guilds(GUILD)
    @app_commands.guild_only()
    @app_commands.choices(
        period=[
            app_commands.Choice(name=s, value=n)
            for s, n in [("24h", 1), ("7d", 7), ("14d", 14), ("30d", 30)]
        ]
    )
    async def price(
        self,
        interaction: discord.Interaction,
        item: str,
        quantity: app_commands.Range[int, 1, 1000000] = 1,
        period: int = 7,
    ):
        await interaction.response.defer(ephemeral=True)
        result = await self.search(item, interaction.user.id, quantity, period, True)
        await interaction.followup.send(
            **(
                result
                or {"content": "No matching item yet. Try a shorter name or item ID."}
            ),
            ephemeral=True,
        )

    async def index_names(self, session, index_until):
        deadline = min(index_until, time.monotonic() + 120)
        self.name_errors = {
            i: t for i, t in self.name_errors.items() if t > time.monotonic()
        }
        found = missed = errors = 0
        reason = ""
        for (item,) in await asyncio.to_thread(store.missing, self.path):
            if time.monotonic() >= deadline:
                break
            if item in self.name_errors:
                continue
            failure = None
            try:
                async with session.get(
                    f"{BASE}/item/{item}",
                    params={"namespace": "static-forever-eu", "locale": "en_GB"},
                    allow_redirects=False,
                    timeout=8,
                ) as r:
                    if r.status == 429:
                        delay = r.headers.get("Retry-After", "600")
                        self.retry = time.time() + max(
                            600,
                            int(delay) if delay.isdecimal() and len(delay) < 9 else 600,
                        )
                    if r.status not in (200, 404):
                        failure = f"HTTP {r.status}"
                        if r.status < 500:
                            reason = failure
                            errors += 1
                            break
                    else:
                        row = await r.json() if r.status == 200 else {}
                        name = (
                            english(row.get("name"))
                            if isinstance(row, dict) and row.get("id") == item
                            else None
                        )
                        await asyncio.to_thread(store.save_name, self.path, item, name)
                        if name:
                            found += 1
                        else:
                            missed += 1
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                failure = type(exc).__name__
            if failure:
                reason = failure
                self.name_errors[item] = time.monotonic() + 3600
                errors += 1
                if errors >= 3:
                    break
            await asyncio.sleep(0.25)
        self.name_batch = f"<t:{int(time.time())}:R> · {found} found · {missed} misses"
        if errors:
            self.name_batch += f" · {errors} errors ({reason})"

    async def wowhead_lookup(self, item):
        if item in store.STAPLES or time.monotonic() < self.next_wowhead:
            return
        self.next_wowhead = time.monotonic() + 2
        if not await asyncio.to_thread(store.claim_fallback, self.path, item):
            return
        try:
            # A separate session prevents forwarding the Blizzard bearer token.
            async with (
                asyncio.timeout(4),
                aiohttp.ClientSession() as session,
                session.get(
                    f"https://www.wowhead.com/forever/item={int(item)}&xml",
                    allow_redirects=False,
                ) as r,
            ):
                self.fallback_at = int(time.time())
                self.fallback_result = f"HTTP {r.status}"
                if r.status == 404:
                    return
                if r.status != 200:
                    if r.status >= 500 or r.status == 429:
                        await asyncio.to_thread(store.retry_fallback, self.path, item)
                    delay = r.headers.get("Retry-After", "600")
                    self.next_wowhead = time.monotonic() + max(
                        store.DAY if r.status == 403 else 600,
                        int(delay) if delay.isdecimal() and len(delay) < 9 else 600,
                    )
                    return
                data = bytearray()
                async for block in r.content.iter_chunked(8192):
                    if len(data) + len(block) > 131072:
                        self.fallback_result = "response too large"
                        return
                    data.extend(block)
                self.fallback_result = "no matching XML"
                name = wowhead_name(data, item)
                if name:
                    await asyncio.to_thread(store.save_fallback, self.path, item, name)
                    self.fallback_result = "found"
                elif b"<wowhead>" not in data:
                    self.next_wowhead = time.monotonic() + 600
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            self.fallback_at = int(time.time())
            self.fallback_result = type(exc).__name__
            await asyncio.to_thread(store.retry_fallback, self.path, item)
            self.next_wowhead = time.monotonic() + 60

    async def resolve_id(self, item):
        if (
            self.name_lock.locked()
            or time.monotonic() < self.next_lookup
            or time.time() < self.retry
        ):
            return
        async with self.name_lock:
            if not await asyncio.to_thread(store.needs_name, self.path, item):
                return
            self.next_lookup = time.monotonic() + 2
            try:
                async with asyncio.timeout(6), aiohttp.ClientSession() as session:
                    token = await access_token(session)
                    if not token:
                        return
                    async with session.get(
                        f"{BASE}/item/{item}",
                        params={"namespace": "static-forever-eu", "locale": "en_GB"},
                        headers={"Authorization": "Bearer " + token},
                        allow_redirects=False,
                    ) as r:
                        if r.status == 429:
                            self.next_lookup = time.monotonic() + 600
                        if r.status == 200:
                            row = await r.json()
                            if (
                                isinstance(row, dict)
                                and row.get("id") == item
                                and english(row.get("name"))
                            ):
                                await asyncio.to_thread(
                                    store.save_name,
                                    self.path,
                                    item,
                                    english(row["name"]),
                                )
            except (aiohttp.ClientError, TimeoutError, ValueError):
                return

    async def search(self, term, user, qty=1, days=7, private=False):
        term = " ".join(term.split()).lstrip("#")
        if not term:
            return None
        if term.isascii() and term.isdigit() and len(term) <= 10:
            item = int(term)
            await self.resolve_id(item)
            if await asyncio.to_thread(store.unresolved, self.path, item):
                await self.wowhead_lookup(item)
        else:
            matches = await asyncio.to_thread(store.lookup, self.path, term)
            if not matches:
                matches = await asyncio.to_thread(store.loose_lookup, self.path, term)
            if not matches:
                return None
            exact = [pair for pair in matches if pair[1].casefold() == term.casefold()]
            options = exact or matches
            if len(options) > 1:
                return {
                    "content": "Which item?",
                    "view": ItemChoice(self, user, options, qty, days, private),
                }
            item = options[0][0]
        result = await asyncio.to_thread(report, self.path, item, qty, days)
        if not private and "embed" in result:
            result["requested_item"] = item
        return result

    @market.command(
        name="channel",
        description="Enable plain item searches here or disable this channel",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def set_room(self, interaction: discord.Interaction, enabled: bool = True):
        if not enabled and self.room != interaction.channel_id:
            await interaction.response.send_message(
                "This channel is already off.", ephemeral=True
            )
            return
        if not enabled or interaction.channel_id != ROOM:
            await asyncio.to_thread(store.setting, self.path, "enabled", 0)
        self.room = await asyncio.to_thread(
            store.channel, self.path, interaction.channel_id if enabled else 0
        )
        await interaction.response.send_message(
            "Type an item name or ID here for a price board."
            if enabled
            else "Channel price replies disabled.",
            ephemeral=True,
        )

    @market.command(
        name="preview", description="Privately preview the morning market open and evening raid board"
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        morning="Leave blank for both, True for the 09:00 opening only, False for the evening raid board only"
    )
    async def preview(self, interaction: discord.Interaction, morning: bool | None = None):
        if (
            interaction.channel_id == ROOM
            or not isinstance(interaction.channel, discord.TextChannel)
            or interaction.channel.permissions_for(
                interaction.guild.default_role
            ).view_channel
        ):
            await interaction.response.send_message(
                "Use a private staff channel for this preview.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        now = time.time()
        if morning is not False:
            text = await asyncio.to_thread(
                opening_text, self.path, now, opening_icons(interaction.guild)
            )
            await interaction.followup.send(
                text or "Morning report waiting for fresh prices and enough stock to quote raid supplies.",
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            if text:
                self.previewed = True
            if morning is True:
                return
        card = await asyncio.to_thread(
            raid_brief, self.path, now, opening_icons(interaction.guild)
        )
        if card is None:
            await interaction.followup.send(
                "Waiting for fresh auction and commodity prices.", ephemeral=True
            )
            return
        await interaction.followup.send(view=raid_view(card), ephemeral=True)
        self.previewed = True

    @market.command(
        name="schedule",
        description="Post the first board now and schedule 09:00 and 21:00 UK reports, or disable them",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        raid_board="Use the raid preview on the public board. Leave blank to keep the current layout."
    )
    async def schedule(
        self,
        interaction: discord.Interaction,
        enabled: bool,
        raid_board: bool | None = None,
    ):
        if enabled and (
            not self.previewed or self.room != ROOM or interaction.channel_id != ROOM
        ):
            await interaction.response.send_message(
                "Preview privately first, enable /market channel in #auction-house, then enable the schedule there.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        async with self.board_lock:
            if not enabled:
                await asyncio.to_thread(store.setting, self.path, "enabled", 0)
                message = "Scheduled reports off."
            elif self.room != ROOM or interaction.guild_id != GUILD_ID:
                message = "Enable /market channel in #auction-house first."
            else:
                if raid_board is not None:
                    await asyncio.to_thread(
                        store.setting, self.path, "raid_board", int(raid_board)
                    )
                await asyncio.to_thread(store.setting, self.path, "enabled", 1)
                try:
                    result = await self.publish_board(interaction.channel, initial=True)
                    message = f"09:00 and 21:00 UK reports enabled. {result}"
                except (discord.HTTPException, sqlite3.Error, OSError):
                    logging.getLogger(__name__).exception(
                        "Initial auction report unavailable"
                    )
                    message = "Schedule enabled, but I couldn't confirm the board. Check the channel and my permissions before trying again."
        await interaction.followup.send(message, ephemeral=True)

    @tasks.loop(minutes=1)
    async def bulletin(self):
        if self.room != ROOM:
            return
        try:
            async with self.board_lock:
                channel = self.bot.get_channel(ROOM)
                if channel and channel.guild.id == GUILD_ID:
                    await self.publish_board(channel)
        except (discord.HTTPException, sqlite3.Error, OSError):
            logging.getLogger(__name__).exception("Auction report unavailable")

    async def publish_board(self, channel, *, initial=False):
        """Called under board_lock by both the schedule command and minute loop."""
        if self.room != ROOM or not await asyncio.to_thread(
            store.setting, self.path, "enabled"
        ):
            return "Reports are off."
        key = slot(datetime.now(UK))
        due = key and await asyncio.to_thread(store.setting, self.path, "last") != key
        if due and key.endswith("-09"):
            text = await asyncio.to_thread(
                opening_text, self.path, time.time(), opening_icons(channel.guild)
            )
            if not text:
                return "Waiting for fresh opening prices. I'll check again in a minute."
            if self.room != ROOM or not await asyncio.to_thread(store.claim, self.path, key):
                return "Opening skipped or already handled."
            # Keep the dated note separate from the editable evening board.
            await asyncio.to_thread(store.setting, self.path, "first_pending", 0)
            await channel.send(
                content=text,
                silent=True,
                suppress_embeds=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return "Morning market report posted."
        board = await asyncio.to_thread(store.setting, self.path, "board")
        if (
            not due
            and not board
            and not initial
            and not await asyncio.to_thread(store.setting, self.path, "first_pending")
        ):
            return
        raid = await asyncio.to_thread(store.setting, self.path, "raid_board")
        if raid is None:
            # Use the new board from the next evening slot, keeping an explicit
            # legacy layout override and an existing message's format intact.
            raid = bool(due or await asyncio.to_thread(store.setting, self.path, "board_v2"))
        card = await asyncio.to_thread(
            raid_brief if raid else brief,
            self.path,
            time.time(),
            opening_icons(channel.guild) if raid else profession_icons(channel.guild),
        )
        if card is None:
            if initial and not board:
                await asyncio.to_thread(store.setting, self.path, "first_pending", 1)
            return "Waiting for fresh prices. I'll check again in a minute."
        if self.room != ROOM:
            return "Channel changed. No board posted."
        payload = card if raid else card.to_dict()
        # A message converted to Components V2 cannot be changed back to an
        # embed. Use a fresh silent post on an explicit switch back.
        if (
            board
            and not raid
            and await asyncio.to_thread(store.setting, self.path, "board_v2")
        ):
            board = None
        if board and not due:
            if initial or payload != self.last_board:
                try:
                    message = channel.get_partial_message(board)
                    if raid:
                        await message.edit(
                            content=None,
                            embed=None,
                            view=raid_view(card),
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        await asyncio.to_thread(store.setting, self.path, "board_v2", 1)
                    else:
                        await message.edit(embed=card)
                except discord.NotFound:
                    await asyncio.to_thread(store.setting, self.path, "board", 0)
                    if not initial:
                        return
                else:
                    self.last_board = payload
                    return "Existing board refreshed."
            else:
                return
        if due and not await asyncio.to_thread(store.claim, self.path, key):
            return "Scheduled slot already handled."
        # Consume a deferred first post before sending so an uncertain Discord
        # response cannot trigger a fresh send every minute.
        await asyncio.to_thread(store.setting, self.path, "first_pending", 0)
        sent = await channel.send(
            silent=True,
            allowed_mentions=discord.AllowedMentions.none(),
            **(
                {"view": raid_view(card)}
                if raid
                else {"embed": card, "view": Supplies(self.path)}
            ),
        )
        await asyncio.to_thread(store.setting, self.path, "board", sent.id)
        await asyncio.to_thread(store.setting, self.path, "board_v2", int(bool(raid)))
        self.last_board = payload
        return "Board posted silently."

    @tasks.loop(seconds=30)
    async def refresh_replies(self):
        channel = self.bot.get_channel(ROOM)
        if not channel or channel.guild.id != GUILD_ID:
            return
        try:
            work = await asyncio.to_thread(
                store.due_replies, self.path, self.room == ROOM
            )
            for message, item, expires, revision in work:
                target = channel.get_partial_message(message)
                try:
                    if time.time() >= expires:
                        await target.delete()
                        revision = None
                    elif self.room == ROOM:
                        # Public searches use the default one unit and seven-day chart.
                        result = await asyncio.to_thread(report, self.path, item, 1, 7)
                        if "embed" in result:
                            await target.edit(
                                embed=result["embed"],
                                attachments=[result["file"]],
                                allowed_mentions=discord.AllowedMentions.none(),
                            )
                    else:
                        continue
                except discord.NotFound:
                    revision = None
                except (
                    discord.HTTPException,
                    OSError,
                    aiohttp.ClientError,
                    discord.RateLimited,
                ):
                    await asyncio.to_thread(
                        store.finish_reply, self.path, message, retry=True
                    )
                    logging.getLogger(__name__).warning(
                        "Price reply unavailable: %s", message
                    )
                    continue
                await asyncio.to_thread(
                    store.finish_reply, self.path, message, revision
                )
            await self.expire_originals(channel)
        except (sqlite3.Error, OSError):
            logging.getLogger(__name__).exception(
                "Auction price reply maintenance unavailable"
            )

    async def expire_originals(self, channel):
        # Only successful public checks are queued. Never scan channel history.
        if channel.guild.me is None:
            return
        permissions = channel.permissions_for(channel.guild.me)
        if not (permissions.manage_messages and permissions.read_message_history):
            return
        for (message,) in await asyncio.to_thread(store.expired_originals, self.path):
            try:
                original = await channel.fetch_message(message)
                if (
                    not original.pinned
                    and original.edited_at is None
                    and not original.author.bot
                ):
                    await original.delete()
            except discord.NotFound:
                pass
            except (
                discord.HTTPException,
                OSError,
                aiohttp.ClientError,
                discord.RateLimited,
            ):
                await asyncio.to_thread(
                    store.finish_original, self.path, message, retry=True
                )
                logging.getLogger(__name__).warning(
                    "Cannot clean up price request %s", message
                )
                continue
            await asyncio.to_thread(store.finish_original, self.path, message)

    @commands.Cog.listener()
    async def on_message(self, message):
        if (
            not self.room
            or not message.guild
            or message.guild.id != GUILD_ID
            or message.channel.id != self.room
            or message.author.bot
            or message.webhook_id
        ):
            return
        term, explicit = query_text(message.content)
        if not term:
            return
        result = await self.search(term, message.author.id)
        if not result and (
            explicit or (len(term.split()) <= 4 and message.channel.id == ROOM)
        ):
            result = {
                "content": f"No matching item yet. [Search Wowhead](https://www.wowhead.com/forever/search?q={quote_plus(term)})"
            }
        if result and message.channel.id == self.room:
            item = result.pop("requested_item", None)
            if message.channel.id == ROOM and isinstance(
                result.get("view"), ItemChoice
            ):
                result["view"].original_id = message.id
            sent = await message.reply(
                **result,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )

            if message.channel.id == ROOM:
                await asyncio.to_thread(
                    store.track_reply, self.path, sent.id, item, message.id
                )

    @price.autocomplete("item")
    async def suggest(self, interaction: discord.Interaction, current: str):
        return [
            app_commands.Choice(name=f"{name[:80]} (#{i})", value=str(i))
            for i, name in await asyncio.to_thread(store.lookup, self.path, current)
        ]

    def research_status(self, verbose=False, item_id=None):
        with store.db(self.path) as c:
            c.execute("begin")
            if item_id is not None:
                return market_lab.inspect_item(c, item_id, compact)
            return market_lab.summary(c, verbose)

    def read_market(self, item_id):
        with store.db(self.path) as c:
            c.execute("begin")
            return lab_report(c, int(time.time()), item_id)

    @market.command(
        name="lab",
        description="Private market interpretation, forecasts and virtual trading",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        details="Show raw research scores and trade history instead of the interpretation"
    )
    async def lab(
        self,
        interaction: discord.Interaction,
        item_id: app_commands.Range[int, 1, 2147483647] | None = None,
        details: bool = False,
    ):
        await interaction.response.defer(ephemeral=True)
        if details:
            body = await asyncio.to_thread(self.research_status, True, item_id)
            for chunk in [body[i : i + 1950] for i in range(0, len(body), 1950)]:
                await interaction.followup.send(chunk, ephemeral=True)
        else:
            card = await asyncio.to_thread(self.read_market, item_id)
            await interaction.followup.send(embed=card, ephemeral=True)

    @lab.autocomplete("item_id")
    async def suggest_lab(self, interaction: discord.Interaction, current: str):
        query = str(current or "").casefold()
        return [
            app_commands.Choice(name=f"{name} (#{i})", value=i)
            for i, name in sorted(BASKET_NAMES.items(), key=lambda x: x[1])
            if query in name.casefold() or str(i).startswith(query)
        ][:25]

    @market.command(name="status", description="Collector freshness, cadence and disk")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        state = await asyncio.to_thread(store.state, self.path)
        lines = [
            f"EU PvP Horde #{self.house} · poll {POLL}s · {self.error}",
            freshness(state),
        ]
        known, total, recent, primary, fallback, waiting = await asyncio.to_thread(
            store.name_progress, self.path
        )
        lines.append(
            f"Item names · {known:,}/{total:,} live IDs ({known / total:.1%}) · {total - known:,} missing"
            if total
            else "Item names · no live IDs yet"
        )
        lines.append(
            f"Names saved (live, 24h) · {recent:,} · due Blizzard {primary:,} · Wowhead {fallback:,} · cooling down {waiting:,}"
        )
        lines.append(f"Last Blizzard batch · {getattr(self, 'name_batch', 'pending')}")
        last = f"<t:{self.fallback_at}:R>" if hasattr(self, "fallback_at") else ""
        lines.append(
            f"Last Wowhead · {getattr(self, 'fallback_result', 'pending')} {last}"
        )
        delay = getattr(self, "next_wowhead", 0) - time.monotonic()
        if delay > 2:
            lines.append(f"Wowhead paused until <t:{int(time.time() + delay)}:R>")
        stats = await asyncio.to_thread(store.cadence, self.path)
        for f, (_, t, k, prev) in state.items():
            count, typical, gaps = stats.get(f, (0, None, 0))
            median_text = f"{typical / 60:.1f} min" if typical else "pending"
            lines.append(
                f"{f} · {count} snapshots in 24h · median {median_text} · {gaps} gaps over 90 min"
            )
            lines.append(
                f"{f} checked <t:{k}:R> · last interval {str(t - prev) + 's' if prev else 'pending'}"
            )
        for feed, (known, total) in (
            await asyncio.to_thread(store.timer_coverage, self.path)
        ).items():
            lines.append(f"{feed} time left · {known:,}/{total:,} listings")
        if self.retry > time.time():
            lines.append(f"Retry <t:{int(self.retry)}:R>")
        lines.append(f"Raid weights · {getattr(self, 'usage_status', 'pending')}")
        lines.append(await asyncio.to_thread(self.research_status))
        days, observations, size = await asyncio.to_thread(
            store.archive_status, self.path
        )
        lines.append(
            f"Archive · {days:,} UTC days · {observations:,} observations · {size / 2**20:.2f} MiB · raw {store.detail_days()}d"
        )
        lines.append(
            f"DB {self.path.stat().st_size / 2**20:.1f} MiB · free {shutil.disk_usage(self.path.parent).free // 2**20} MiB"
        )
        await interaction.followup.send("\n".join(lines), ephemeral=True)


async def setup(bot):
    if os.getenv("FOREVER_PVP_HORDE_HOUSE") == str(HOUSE):
        path = Path(os.getenv("DB_PATH", "bot.db")).with_name("market.db")
        await asyncio.to_thread(store.maintain, path, HOUSE, schema_only=True)
        await asyncio.to_thread(store.seed_market_names, path, BASKET_NAMES)
        room = await asyncio.to_thread(store.channel, path)
        cog = Market(bot)
        cog.room = room
        await bot.add_cog(cog)
        bot.add_view(Supplies(path))
