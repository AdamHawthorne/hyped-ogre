"""Publish Forever gameplay news from the publishers' feeds."""
import hashlib
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import aiohttp
import discord
from discord.ext import commands, tasks

LOG = logging.getLogger(__name__)
BLUE = "https://wowcampfire.com/blue-tracker/feed.xml"
WOWHEAD = "https://www.wowhead.com/news/rss/forever"
PROMO = re.compile(r"sponsored|affiliate|promo code|paid partnership|giveaway|black friday|celebration pass|shop now", re.I)
MIXED = re.compile(r"wow weekly|midnight|trading post|the war within", re.I)
GAMEPLAY = re.compile(r"raid|dungeon|quest|reputation|profession|craft|attune|boss|loot|class|talent|pvp|battleground|alterac|darkmoon|biome|unlock|release|launch|gear|season|event", re.I)
FORUMS = {"eu.forums.blizzard.com", "us.forums.blizzard.com"}
DATE = re.compile(r"^(?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}, \d{4}$")


class BodyText(HTMLParser):
    def __init__(self, blog=False):
        super().__init__()
        self.blog = blog
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if self.blog and tag == "div":
            if self.depth or "detail" in dict(attrs).get("class", "").split():
                self.depth += 1
        if self.blog and not self.depth:
            return
        if tag in {"p", "li", "br", "div", "blockquote", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")
        if tag in {"td", "th"}:
            self.parts.append("  ")

    def handle_endtag(self, tag):
        if self.blog and self.depth and tag == "div":
            self.depth -= 1
        if tag in {"p", "li", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.blog or self.depth:
            self.parts.append(re.sub(r"\s+", " ", data))


def clean(html, blog=False):
    parser = BodyText(blog)
    parser.feed(html)
    lines = []
    for line in "".join(parser.parts).splitlines():
        line = re.sub(r"https?://\S+", "", line).strip()
        if line and not PROMO.search(line) and not re.search(r"continue reading|subscribe to wowhead", line, re.I):
            lines.append(line)
    return "\n".join(lines)


@dataclass(frozen=True)
class Story:
    key: str
    title: str
    url: str
    published: datetime
    source: str
    body: str
    image: str


def stories(xml, feed):
    channel = ET.fromstring(xml).find("channel")
    if channel is None or channel.find("item") is None:
        raise ValueError("Expected a populated RSS channel")
    result = []
    for item in channel.findall("item"):
        title = item.findtext("title", "").strip()
        url = item.findtext("link", "").split("?")[0]
        link = urlsplit(url)
        if link.scheme != "https" or PROMO.search(title) or MIXED.search(title):
            continue
        source, body, image, key = "Blizzard blue post", "", "", url
        if feed == WOWHEAD:
            if link.netloc != "www.wowhead.com" or not re.fullmatch(r"/news(?:=|/)[\w/-]+", link.path):
                continue
            if "forever" not in {c.text.lower() for c in item.findall("category") if c.text}:
                continue
            if not GAMEPLAY.search(title) or re.search(r"hotfix|patch notes|blue post", title, re.I):
                continue
            source = "Wowhead"
            body = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description", "")
            if PROMO.search(body):
                continue
            body = clean(body)
            media = item.find("{http://search.yahoo.com/mrss/}content")
            if media is not None:
                candidate = media.get("url", "")
                if urlsplit(candidate).netloc == "wow.zamimg.com" and candidate.startswith("https://"):
                    image = candidate
            key = item.findtext("guid") or url
        elif link.netloc in FORUMS and re.fullmatch(r"/en/wow/t/(?:[\w-]+/)?\d+/\d+", link.path):
            if "hotfix" in title.lower():
                if link.path.endswith("/1"):  # Rolling archive. Each dated reply is a separate update.
                    continue
                source = "Blizzard hotfixes"
        elif link.netloc == "worldofwarcraft.blizzard.com" and "forever" in title.lower():
            if "hotfix" in title.lower():  # Mirrored by the dated forum replies.
                continue
            source = "Blizzard news"
            key = url + "#" + title
        else:
            continue
        result.append(Story(key, title, url, parsedate_to_datetime(item.findtext("pubDate")), source, body, image))
    return sorted(result, key=lambda s: s.published)


async def read(session, url):
    async with session.get(url) as response:
        response.raise_for_status()
        return await response.text()


async def article(session, story):
    if story.source == "Wowhead":
        return story.body
    if urlsplit(story.url).netloc in FORUMS:
        topic = json.loads(await read(session, story.url + ".json"))
        number = int(story.url.rsplit("/", 1)[1])
        for post in topic["post_stream"]["posts"]:
            if post["post_number"] == number and post.get("staff"):
                return clean(post["cooked"])
        raise ValueError("Blizzard staff reply unavailable")
    return clean(await read(session, story.url), blog=True)


def pages(body):
    result = []
    while len(body) > 3800:
        cut = body.rfind("\n", 0, 3801)
        if cut < 1:
            cut = body.rfind(" ", 0, 3801)
        cut = cut if cut > 0 else 3800
        result.append(body[:cut])
        body = body[cut:].lstrip()
    if body:
        result.append(body)
    return result


class ForeverNews(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.channel_id = int(os.getenv("FOREVER_NEWS_CHANNEL_ID") or 0)
        self.db_path = os.getenv("DB_PATH", "bot.db")

    async def cog_load(self):
        if self.channel_id:
            self.poll.start()

    async def cog_unload(self):
        self.poll.cancel()

    @tasks.loop(minutes=10)
    async def poll(self):
        channel = self.bot.get_channel(self.channel_id)
        if channel is None:
            LOG.warning("Forever news channel %s unavailable", self.channel_id)
            return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            with closing(sqlite3.connect(self.db_path)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS forever_news (key TEXT PRIMARY KEY, next_page INTEGER DEFAULT 0, done INTEGER DEFAULT 0)")
                for feed in (BLUE, WOWHEAD):
                    try:
                        items = stories(await read(session, feed), feed)
                        if not db.execute("SELECT 1 FROM forever_news WHERE key=?", (feed,)).fetchone():
                            with db:
                                db.executemany("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", [(feed,)] + [(s.key,) for s in items])
                            continue
                        for story in items:
                            try:
                                await self.publish(db, session, channel, story)
                            except Exception:
                                LOG.exception("Forever news delivery failed for %s", story.url)
                    except Exception:
                        LOG.exception("Forever news poll failed for %s", feed)

    @poll.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def publish(self, db, session, channel, story):
        row = db.execute("SELECT next_page,done FROM forever_news WHERE key=?", (story.key,)).fetchone()
        if row and row[1]:
            return
        body = await article(session, story)
        if not body:
            raise ValueError("Empty article body")
        # US and EU forums frequently mirror the same blue post.
        digest = "body:" + hashlib.sha256(body.encode()).hexdigest()
        with db:
            db.execute("INSERT OR IGNORE INTO forever_news(key) VALUES (?)", (story.key,))
            if db.execute("SELECT 1 FROM forever_news WHERE key=? AND done=1", (digest,)).fetchone():
                db.execute("UPDATE forever_news SET done=1 WHERE key=?", (story.key,))
                return
        parts = pages(body)
        title = story.title
        if story.source == "Blizzard hotfixes" and DATE.fullmatch(body.splitlines()[0]):
            title = "WoW: Forever Hotfixes · " + body.splitlines()[0]
        for idx in range(row[0] if row else 0, len(parts)):
            embed = discord.Embed(title=title[:256], url=story.url, description=parts[idx],
                                  colour=0xc69b55 if story.source == "Wowhead" else 0x479ee8,
                                  timestamp=story.published)
            embed.set_author(name="Hyped Ogre • Forever News")
            footer = story.source
            if len(parts) > 1:
                footer += f"  •  {idx + 1}/{len(parts)}"
            embed.set_footer(text=footer)
            if idx == 0 and story.image:
                embed.set_thumbnail(url=story.image)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            with db:
                db.execute("UPDATE forever_news SET next_page=? WHERE key=?", (idx + 1, story.key))
        with db:
            db.execute("UPDATE forever_news SET done=1 WHERE key=?", (story.key,))
            db.execute("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", (digest,))


async def setup(bot):
    await bot.add_cog(ForeverNews(bot))
