"""Private Phase 1 market preview. No API traffic until explicitly configured."""

import asyncio
import io
import os
import shutil
import tempfile
import time
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks
from PIL import Image, ImageDraw, ImageFont

from . import market_store as store
from .characters.guild_craft_sync import access_token
from .classrooms.config import GUILD_ID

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


def chart(points, days):
    img = Image.new("RGB", (960, 440), "black")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=18)

    def label(x, y, s, color="white"):
        d.text((x, y), s, font=font, fill=color)

    mint = "#46efc1"
    pink = "#ff7899"
    blue = "#78aeff"
    label(24, 15, "Lowest unit buyout", mint)
    label(24, 238, "Incoming", blue)
    label(134, 238, "Outgoing (estimated, includes cancellations)", pink)
    start, end = points[0][0], points[-1][0]

    def x(t):
        return 30 + int(890 * (t - start) / max(1, end - start))

    for y in (60, 130, 200, 285, 380):
        d.line((25, y, 935, y), "#232733")
    prices = [p for _, p, *_ in points if p is not None]
    if prices:
        lo, hi = min(prices), max(prices)
        label(290, 15, f"Low {money(lo)}     High {money(hi)}")
        prev = None
        for t, p, *_ in points:
            if p is None:
                prev = None
                continue
            pos = (x(t), 195 - int(130 * (p - lo) / max(1, hi - lo)))
            if prev:
                d.line((prev, pos), mint, width=3)
            d.circle(pos, 3, mint)
            prev = pos
    bins = {}
    for t, _, _, a, b in points:
        bucket = x(t) // 12 * 12
        pair = bins.setdefault(bucket, [0, 0])
        pair[0] += a or 0
        pair[1] += b or 0
    peak = max(max(pair) for pair in bins.values())
    label(720, 238, f"Peak bin {peak:,}")
    for xx, pair in bins.items():
        for offset, n, color in zip((0, 5), pair, (blue, pink)):
            if n:
                d.rectangle(
                    (xx + offset, 380 - max(1, 95 * n // peak), xx + offset + 4, 380),
                    fill=color,
                )
    for xx, t in ((24, start), (760, end)):
        label(xx, 402, time.strftime("%d %b %H:%M UTC", time.gmtime(t)))
    label(370, 402, f"{days}d request · observed range")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return buf


def report(path, item, qty, days):
    title, points, filled, cost = store.quote(path, item, qty, days)
    status = freshness(store.state(path))
    if not points:
        return {"content": f"No observations for #{item} in this period.\n{status}"}
    first, last = points[0], points[-1]
    volume = "No comparable snapshots yet"
    if any(p[3] is not None for p in points):
        volume = f"+{sum(p[3] or 0 for p in points):,} in · {sum(p[4] or 0 for p in points):,} out"
    embed = discord.Embed(
        title=f"{title} · #{item}",
        colour=0x46EFC1,
        description=f"Forever EU PvP Horde · {days}d · all variants\n{status}\nCompared with first observation <t:{first[0]}:R>",
    )
    embed.add_field(
        name="Lowest / unit", value=f"{money(last[1])} ({change(first[1], last[1])})"
    )
    embed.add_field(
        name="Listed units", value=f"{last[2]:,} ({change(first[2], last[2])})"
    )
    embed.add_field(
        name="Estimated cost", value=f"{filled:,}/{qty:,} units · {money(cost)}"
    )
    embed.add_field(name="Observed volume", value=volume, inline=False)
    embed.set_footer(
        text="Gaps over 90 min excluded. Outgoing includes cancellations and expiries. Sales unconfirmed. Cost assumes divisible stacks."
    )
    embed.set_image(url="attachment://market.png")
    return {
        "embed": embed,
        "file": discord.File(chart(points, days), filename="market.png"),
    }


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
        self.poll.start()

    def cog_unload(self):
        self.poll.cancel()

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
                )

    @tasks.loop(seconds=POLL)
    async def poll(self):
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
                deadline = time.monotonic() + 45
                for (item,) in await asyncio.to_thread(store.missing, self.path):
                    if time.monotonic() > deadline:
                        break
                    async with session.get(
                        f"{BASE}/item/{item}",
                        params={"namespace": "static-forever-eu", "locale": "en_GB"},
                        allow_redirects=False,
                        timeout=8,
                    ) as r:
                        if r.status == 429:
                            self.retry = time.time() + max(
                                600, int(r.headers.get("Retry-After", "600"))
                            )
                        if r.status not in (200, 404):
                            raise RuntimeError(f"HTTP {r.status}")
                        name = (await r.json()).get("name") if r.status == 200 else None
                        await asyncio.to_thread(store.save_name, self.path, item, name)
                    await asyncio.sleep(0.25)
            self.error = "OK"
            self.failures = 0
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
        if not item.isascii() or not item.isdigit() or len(item) > 10:
            matches = await asyncio.to_thread(store.lookup, self.path, item)
            exact = [i for i, n in matches if n.casefold() == item.casefold()]
            if len(exact) != 1:
                await interaction.followup.send(
                    "Choose an autocomplete result or enter a numeric item ID. Names populate gradually.",
                    ephemeral=True,
                )
                return
            item = str(exact[0])
        result = await asyncio.to_thread(report, self.path, int(item), quantity, period)
        await interaction.followup.send(**result, ephemeral=True)

    @price.autocomplete("item")
    async def suggest(self, interaction: discord.Interaction, current: str):
        return [
            app_commands.Choice(name=f"{name[:80]} (#{i})", value=str(i))
            for i, name in await asyncio.to_thread(store.lookup, self.path, current)
        ]

    @market.command(name="status", description="Collector freshness, cadence and disk")
    @app_commands.checks.has_permissions(administrator=True)
    async def status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        state = await asyncio.to_thread(store.state, self.path)
        lines = [
            f"EU PvP Horde #{self.house} · poll {POLL}s · {self.error}",
            freshness(state),
        ]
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
        if self.retry > time.time():
            lines.append(f"Retry <t:{int(self.retry)}:R>")
        lines.append(
            f"DB {self.path.stat().st_size / 2**20:.1f} MiB · free {shutil.disk_usage(self.path.parent).free // 2**20} MiB"
        )
        await interaction.followup.send("\n".join(lines), ephemeral=True)


async def setup(bot):
    if os.getenv("FOREVER_PVP_HORDE_HOUSE") == str(HOUSE):
        path = Path(os.getenv("DB_PATH", "bot.db")).with_name("market.db")
        await asyncio.to_thread(store.maintain, path, HOUSE)
        await bot.add_cog(Market(bot))
