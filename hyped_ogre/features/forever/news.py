"""Publish Forever gameplay news from the publishers' feeds."""
import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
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
ANNOUNCEMENT = re.compile(r"announc|patch|hotfix|blue post|maintenance|downtime|opens? on|coming|goes live", re.I)
FORUM_FEEDS = {
    "https://us.forums.blizzard.com/en/wow/posts.json": 347,
    "https://eu.forums.blizzard.com/en/wow/posts.json": 360,
}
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
    summary: str = ""


def forum_stories(payload, feed):
    result = []
    for post in json.loads(payload)["latest_posts"]:
        if not post.get("staff") or post.get("category_id") != FORUM_FEEDS[feed]:
            continue
        if post.get("hidden") or post.get("deleted_at"):
            continue
        title = post["topic_title"]
        if MIXED.search(title) or PROMO.search(title):
            continue
        url = f"{feed.rsplit('/', 1)[0]}/t/{int(post['topic_id'])}/{int(post['post_number'])}"
        source = "Blizzard hotfixes" if "hotfix" in title.lower() else "Blizzard blue post"
        body = "" if post.get("truncated") else clean(post["cooked"])
        result.append(Story(url, title, url, datetime.fromisoformat(post["created_at"]), source, body, ""))
    return sorted(result, key=lambda story: story.published)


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
        summary = ""
        if feed == WOWHEAD:
            if link.netloc != "www.wowhead.com" or not re.fullmatch(r"/news(?:=|/)[\w/-]+", link.path):
                continue
            if "forever" not in {c.text.lower() for c in item.findall("category") if c.text}:
                continue
            if not (GAMEPLAY.search(title) or ANNOUNCEMENT.search(title)):
                continue
            source = "Wowhead"
            body = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description", "")
            if PROMO.search(body):
                continue
            summary = clean(item.findtext("description", ""))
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
        result.append(Story(key, title, url, parsedate_to_datetime(item.findtext("pubDate")), source, body, image, summary))
    return sorted(result, key=lambda s: s.published)


async def read(session, url):
    async with session.get(url) as response:
        response.raise_for_status()
        return await response.text()


async def article(session, story):
    if story.body or story.source == "Wowhead":
        return story.body
    if urlsplit(story.url).netloc in FORUMS:
        topic = json.loads(await read(session, story.url + ".json"))
        number = int(story.url.rsplit("/", 1)[1])
        for post in topic["post_stream"]["posts"]:
            if post["post_number"] == number and post.get("staff"):
                return clean(post["cooked"])
        raise ValueError("Blizzard staff reply unavailable")
    return clean(await read(session, story.url), blog=True)


def story_embed(story, body):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    title = story.title
    if story.source == "Blizzard hotfixes" and lines and DATE.fullmatch(lines[0]):
        title = "WoW: Forever Hotfixes · " + lines.pop(0)
    if story.summary:
        description = " ".join(story.summary.split())
    else:
        # Keep short section headings with the first change they describe.
        blocks = []
        heading = ""
        for line in lines:
            if len(line) <= 50 and not line.endswith((".", "!", "?")) and not line.startswith("•"):
                heading = line
                continue
            blocks.append(f"**{heading}**\n{line}" if heading else line)
            heading = ""
            if len(blocks) == 3:
                break
        description = "\n\n".join(blocks) or " ".join(lines) or title
    # Region tables in the feed flatten to one label/value per line.
    if re.search(r"lockout|reset", title, re.I):
        match = re.search(r"^Europe\s*\n((?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)days? at [^\n]{1,40})$", body, re.M)
        if match and match[1] not in description:
            description += "\n\n**EU reset** · " + match[1]
    if len(description) > 700:
        end = max(description.rfind(mark, 0, 700) for mark in (". ", "! ", "? ", ".\n"))
        if end >= 120:
            description = description[:end + 1]
        else:
            cut = description.rfind(" ", 0, 700)
            description = description[:cut if cut > 0 else 699].rstrip() + "…"
    embed = discord.Embed(title=title[:256], url=story.url, description=description,
                          colour=0xc69b55 if story.source == "Wowhead" else 0x479ee8,
                          timestamp=story.published)
    embed.set_author(name="Hyped Ogre • Forever News")
    embed.set_footer(text=story.source)
    if story.image:
        embed.set_thumbnail(url=story.image)
    return embed


class ForeverNews(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.next_fetch = {}
        self.validators = {}
        self.delivery = asyncio.Lock()
        self.channel_id = int(os.getenv("FOREVER_NEWS_CHANNEL_ID") or 0)
        self.db_path = os.getenv("DB_PATH", "bot.db")

    async def cog_load(self):
        if self.channel_id:
            self.poll.start()

    async def cog_unload(self):
        self.poll.cancel()

    @tasks.loop(seconds=30)
    async def poll(self):
        channel = self.bot.get_channel(self.channel_id)
        if channel is None:
            LOG.warning("Forever news channel %s unavailable", self.channel_id)
            return
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            with closing(sqlite3.connect(self.db_path)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS forever_news (key TEXT PRIMARY KEY, next_page INTEGER DEFAULT 0, done INTEGER DEFAULT 0)")
                await asyncio.gather(*(self.check_feed(db, session, channel, feed)
                                       for feed in (*FORUM_FEEDS, WOWHEAD, BLUE)))

    async def check_feed(self, db, session, channel, feed):
        now = time.monotonic()
        if now < self.next_fetch.get(feed, 0):
            return
        if feed == BLUE:
            self.next_fetch[feed] = now + 600
        try:
            async with session.get(feed, headers=self.validators.get(feed, {})) as response:
                if response.status == 304:
                    return
                if response.status in (429, 503):
                    retry = response.headers.get("Retry-After", "")
                    if retry.isdigit():
                        delay = int(retry)
                    else:
                        delay = max(60, parsedate_to_datetime(retry).timestamp() - time.time()) if retry else 60
                    self.next_fetch[feed] = now + max(delay, 30)
                    return
                response.raise_for_status()
                payload = await response.text()
                validators = {request: response.headers[header] for request, header in
                              (("If-None-Match", "ETag"), ("If-Modified-Since", "Last-Modified"))
                              if header in response.headers}
            items = forum_stories(payload, feed) if feed in FORUM_FEEDS else stories(payload, feed)
            async with self.delivery:
                if not db.execute("SELECT 1 FROM forever_news WHERE key=?", (feed,)).fetchone():
                    with db:
                        db.executemany("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", [(feed,)] + [(s.key,) for s in items])
                    if feed == WOWHEAD:
                        with db:
                            db.execute("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", (feed + "#announcements",))
                else:
                    if feed == WOWHEAD:
                        # Seed previously excluded announcement types once when upgrading.
                        marker = feed + "#announcements"
                        if not db.execute("SELECT 1 FROM forever_news WHERE key=?", (marker,)).fetchone():
                            with db:
                                old = [(s.key,) for s in items if not GAMEPLAY.search(s.title)
                                       or re.search(r"hotfix|patch notes|blue post", s.title, re.I)]
                                db.executemany("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", old + [(marker,)])
                    delivered = True
                    for story in items:
                        try:
                            await self.publish(db, session, channel, story)
                        except Exception:
                            delivered = False
                            LOG.exception("Forever news delivery failed for %s", story.url)
                    if not delivered:
                        self.validators.pop(feed, None)
                        return
            self.validators[feed] = validators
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
        if not row or row[0] == 0:
            await channel.send(embed=story_embed(story, body), allowed_mentions=discord.AllowedMentions.none())
        with db:
            db.execute("UPDATE forever_news SET next_page=MAX(next_page,1),done=1 WHERE key=?", (story.key,))
            db.execute("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", (digest,))


async def setup(bot):
    await bot.add_cog(ForeverNews(bot))
