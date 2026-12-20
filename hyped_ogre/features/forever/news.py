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
from dataclasses import dataclass, replace
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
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
MAX_STORY_AGE_SECONDS = 48 * 60 * 60
NEWS_BODY_LIMIT = 1500
WOWHEAD_CONTENT_CLASSES = {
    "news-post-content", "news-post-body", "news-post-article",
    "news-article-content", "article-body", "article-content",
}
HOTFIX_LABELS = {
    "camping", "classes", "dungeons", "raids", "dungeons and raids", "items",
    "items and rewards", "quests", "professions", "pvp", "player versus player",
    "warrior", "paladin", "hunter", "rogue", "priest", "shaman", "mage",
    "warlock", "druid", "arms", "fury", "protection", "holy", "retribution",
    "discipline", "shadow", "restoration", "balance", "feral", "survival",
    "marksmanship", "beast mastery", "elemental", "enhancement",
    "arcane", "fire", "frost", "affliction", "demonology", "destruction",
    "assassination", "combat", "subtlety",
}



class BodyText(HTMLParser):
    def __init__(self, blog=False, recipes=False):
        super().__init__()
        self.blog = blog
        self.recipes = recipes
        self.in_recipe = False
        self.link_start = None
        self.link_label = ""
        self.depth = 0
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "template"}:
            self.ignored += 1
        if self.ignored:
            return
        if self.blog and tag == "div":
            if self.depth or "detail" in dict(attrs).get("class", "").split():
                self.depth += 1
        if self.blog and not self.depth:
            return
        if self.recipes:
            attributes = dict(attrs)
            if tag == "li":
                self.in_recipe = True
            if tag == "a":
                self.link_start = len(self.parts)
                self.link_label = attributes.get("title") or attributes.get("aria-label") or ""
                slug = re.search(r"/(?:item|spell|recipe)=\d+/([a-z0-9-]+)", attributes.get("href") or "")
                if slug and not self.link_label:
                    self.link_label = slug[1].replace("-", " ").title()
            if tag == "img" and self.link_start is not None and not self.link_label:
                self.link_label = attributes.get("alt") or ""
            if self.in_recipe and tag in {"p", "br", "div"}:
                self.parts.append(" ")
                return
            if tag in {"summary", "h1", "h2", "h3", "h4"}:
                self.parts.append("\n")
        if tag in {"p", "li", "br", "div", "blockquote", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("• ")
        if tag in {"td", "th"}:
            self.parts.append("  ")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "template"}:
            self.ignored = max(0, self.ignored - 1)
            return
        if self.ignored:
            return
        if self.recipes:
            if tag == "a" and self.link_start is not None:
                if not "".join(self.parts[self.link_start:]).strip():
                    self.parts.append(self.link_label)
                self.link_start = None
                self.parts.append(" ")
            if tag == "li":
                self.in_recipe = False
                self.parts.append("\n")
            if tag == "summary":
                self.parts.append("\n")
            if self.in_recipe and tag in {"p", "div"}:
                self.parts.append(" ")
                return
        if self.blog and self.depth and tag == "div":
            self.depth -= 1
        if tag in {"p", "li", "h2", "h3", "h4"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.ignored and (not self.blog or self.depth):
            self.parts.append(re.sub(r"\s+", " ", data))


def clean(html, blog=False, recipes=False):
    parser = BodyText(blog, recipes)
    parser.feed(html)
    lines = []
    for line in "".join(parser.parts).splitlines():
        line = re.sub(r"https?://\S+", "", line).strip()
        if line and not PROMO.search(line) and not re.search(r"continue reading|subscribe to wowhead", line, re.I):
            lines.append(line)
    return "\n".join(lines)


def media_url(base, value):
    if not value:
        return ""
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and not parts.username and len(url) <= 2048:
            return url
    except ValueError:
        pass
    return ""


class ArticleImage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.social = ""
        self.inline = ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and (attrs.get("property") or attrs.get("name")) in {"og:image", "twitter:image"}:
            self.social = self.social or attrs.get("content", "")
        if tag == "img" and not self.inline and "emoji" not in (attrs.get("class") or "").split():
            self.inline = attrs.get("src", "")


def article_image(html, url, *, allow_inline=False):
    parser = ArticleImage()
    parser.feed(html)
    return media_url(url, parser.social) or (media_url(url, parser.inline) if allow_inline else "")


class WowheadArticle(HTMLParser):
    """Read only a recognised public article body, never the entire page."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self, recipes=False):
        super().__init__()
        self.stack = []
        self.body = BodyText(recipes=recipes)
        self.found = False

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = set(attrs_dict.get("class", "").split())
        parent_active = self.stack[-1][1] if self.stack else False
        parent_blocked = self.stack[-1][2] if self.stack else False
        markers = (attrs_dict.get("id", "") + " " + attrs_dict.get("class", "")).lower()
        blocked = parent_blocked or tag in {
            "aside", "nav", "footer", "script", "style", "noscript", "template"
        } or bool(re.search(r"(^|[\s_-])(comments?|advertisement|sponsored|related|share|social|newsletter)([\s_-]|$)", markers))
        root = ("articleBody" in attrs_dict.get("itemprop", "").split()
                or bool(classes & WOWHEAD_CONTENT_CLASSES))
        active = not blocked and (parent_active or root)
        if active:
            self.found = True
            self.body.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.append((tag, active, blocked))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                if self.stack[index][1]:
                    self.body.handle_endtag(tag)
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.stack and self.stack[-1][1]:
            self.body.handle_data(data)


def wowhead_article_text(html, recipes=False):
    parser = WowheadArticle(recipes)
    parser.feed(html)
    if not parser.found:
        return ""
    return "\n".join(
        line for raw in "".join(parser.body.parts).splitlines()
        if (line := re.sub(r"https?://\S+", "", raw).strip())
        and not PROMO.search(line)
        and not re.search(r"continue reading|subscribe to wowhead", line, re.I)
    )


CRAFT_COST = re.compile(r"\b(?:crafting|recipe|reagent)\b.*\bcosts?\b|\bcosts?\b.*\brecipes?\b", re.I)
PROFESSION = re.compile(r"(?:Alchemy|Blacksmithing|Cooking|Enchanting|Engineering|Leatherworking|Tailoring|First Aid|Jewelcrafting|Inscription)(?:\s*\(\d+\))?", re.I)
COST_CHANGE = re.compile(r"\bReagent\s+([^•]+?)\s+amount (?:decreased|increased) from (\d+) to (\d+)\.", re.I)


def recipe_preview(body, summary):
    groups = {}
    heading = ""
    intro = ""
    for raw in body.splitlines():
        line = " ".join(raw.split())
        if PROFESSION.fullmatch(line):
            heading = line
            continue
        changes = list(COST_CHANGE.finditer(line))
        if changes:
            name = line[:changes[0].start()].strip("• -:")
            if not name or len(name) > 90:
                continue
            costs = ", ".join(f"{m[1]} {m[2]} → {m[3]}" for m in changes)
            row = f"- **{name}** · {costs}"
            rows = groups.setdefault(heading, [])
            if len(rows) < 3 and row not in rows:
                rows.append(row)
        elif not intro and not heading and not line.startswith("•") and line.endswith("."):
            intro = line
    if not intro:
        first = summary.splitlines()[:1]
        if first and not COST_CHANGE.search(first[0]) and not first[0].startswith("•"):
            intro = first[0]
    blocks = [trim_description(intro, 300)] if intro else []
    for profession, rows in groups.items():
        block = "**" + (profession or "Recipe examples") + "**"
        for row in rows:
            if len("\n\n".join([*blocks, block, row])) > NEWS_BODY_LIMIT - 55:
                break
            block += "\n" + row
        if "\n" in block:
            blocks.append(block)
    blocks.append("See the original article for the full recipe list.")
    return "\n\n".join(blocks)


def richer_body(body, summary):
    return len(" ".join(body.split())) > len(" ".join(summary.split())) + 80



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
    author: str = ""
    avatar: str = ""


def forum_media(story, post):
    avatar = (post.get("avatar_template") or "").replace("{size}", "120")
    return replace(story, author=post.get("display_username") or post.get("username") or "",
                   avatar=media_url(story.url, avatar),
                   image=article_image(post.get("cooked") or "", story.url, allow_inline=True))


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
        story = Story(url, title, url, datetime.fromisoformat(post["created_at"]), source, body, "")
        result.append(forum_media(story, post))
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
            if link.netloc != "www.wowhead.com" or not re.fullmatch(r"/(?:forever/)?news(?:=|/)[\w/-]+", link.path):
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
            image = article_image(body, url, allow_inline=not CRAFT_COST.search(title))
            body = clean(body, recipes=bool(CRAFT_COST.search(title)))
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
    if story.source == "Wowhead":
        # Many RSS entries supply only a teaser. Use a longer public
        # article body when available; never delay delivery on a blocked page.
        needs_detail = bool(story.summary) and not richer_body(story.body, story.summary)
        recipes = bool(CRAFT_COST.search(story.title))
        missing_names = recipes and not re.search(r"^• [^\n]+?\sReagent\s", story.body, re.M)
        if story.image and not needs_detail and not missing_names:
            return story
        try:
            html = await read(session, story.url)
            detail = wowhead_article_text(html, recipes) if needs_detail or missing_names else ""
            recovered = missing_names and re.search(r"^• [^\n]+?\sReagent\s", detail, re.M)
            body = detail if recovered or richer_body(detail, story.body) else story.body or story.summary
            return replace(story, body=body, image=story.image or article_image(html, story.url))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            LOG.debug("Wowhead article detail unavailable for %s", story.url)
        return replace(story, body=story.body or story.summary)
    if story.body:
        return story
    if urlsplit(story.url).netloc in FORUMS:
        topic = json.loads(await read(session, story.url + ".json"))
        number = int(story.url.rsplit("/", 1)[1])
        for post in topic["post_stream"]["posts"]:
            if post["post_number"] == number and post.get("staff"):
                return forum_media(replace(story, body=clean(post["cooked"])), post)
        raise ValueError("Blizzard staff reply unavailable")
    html = await read(session, story.url)
    return replace(story, body=clean(html, blog=True), image=article_image(html, story.url))


def format_details(lines, hotfix=False):
    """Preserve useful list items and attach section labels to their changes."""
    result, headings = [], []
    for line in lines:
        if PROMO.search(line) or re.search(r"^continue reading|^subscribe to", line, re.I):
            continue
        bullet = line.startswith("•")
        value = line.lstrip("• ").strip() if bullet else line
        if not value:
            continue
        label = value.rstrip(":").strip()
        is_heading = hotfix and (
            label.casefold() in HOTFIX_LABELS
            or (not bullet and len(label) <= 65 and value.endswith(":"))
        )
        if is_heading:
            headings.append(label)
            continue
        if headings:
            result.append("**" + " · ".join(headings) + "**")
            headings.clear()
        rendered = "- " + value if bullet else value
        if rendered not in result:
            result.append(rendered)
    # An isolated trailing category label is not a change.
    return "\n".join(result)


def trim_description(description, limit=NEWS_BODY_LIMIT):
    if len(description) <= limit:
        return description
    # Prefer a complete line or sentence, not a dangling section heading.
    prefix = description[:limit - 1]
    end = max(prefix.rfind("\n"), prefix.rfind(". ") + 1,
              prefix.rfind("! ") + 1, prefix.rfind("? ") + 1)
    if end >= limit // 2:
        prefix = prefix[:end]
    else:
        cut = prefix.rfind(" ")
        if cut >= limit // 2:
            prefix = prefix[:cut]
    prefix = prefix.rstrip()
    if prefix.splitlines()[-1].startswith("**") and prefix.splitlines()[-1].endswith("**"):
        prefix = prefix.rsplit("\n", 1)[0].rstrip()
    return prefix + "…"


def story_copy(story, body):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    title = story.title
    if story.source == "Wowhead" and CRAFT_COST.search(title) and COST_CHANGE.search(body):
        return title[:256], recipe_preview(body, story.summary)
    hotfix = story.source == "Blizzard hotfixes"
    if hotfix and lines and DATE.fullmatch(lines[0]):
        title = "WoW: Forever Hotfixes · " + lines.pop(0)
    summary = " ".join(story.summary.split())
    detail = format_details(lines, hotfix=hotfix)
    # The lockout summary deliberately prioritises the relevant EU reset
    # instead of the publisher's accompanying attunement guide.
    lockout = bool(re.search(r"lockout|reset", title, re.I))
    if summary and lockout:
        description = summary
    elif summary and detail:
        normal = " ".join(detail.split())
        description = detail if summary in normal else summary + "\n\n" + detail
    else:
        description = detail or summary or title
    if lockout:
        match = re.search(r"^Europe\s*\n((?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)days? at [^\n]{1,40})$", body, re.M)
        if match and match[1] not in description:
            description += "\n\n**EU reset** · " + match[1]
    description = trim_description(description)
    return title[:256], description


def news_body(description):
    """Discord subtext applies to one physical line, including wrapped prose."""
    rendered = []
    for line in description.splitlines():
        label = line.removeprefix("- ").rstrip(":")
        # Wowhead often flattens hotfix headings into ordinary text or
        # nested list labels. Preserve those and the existing bold headings.
        if (not line or line.startswith(("**", "# ", "## ", "### ", "-# "))
                or DATE.fullmatch(line) or label.casefold() in HOTFIX_LABELS
                or (len(label) <= 65 and (line.endswith(":") or
                    re.fullmatch(r"[A-Z][\w'’.-]*(?: (?:[A-Z][\w'’.-]*|of|the|and|in)){0,6}", label)))):
            rendered.append(line)
        else:
            rendered.append("-# " + ("• " + line[2:] if line.startswith("- ") else line))
    return trim_description("\n".join(rendered))


def story_card(story):
    title, description = story_copy(story, story.body)
    ui = discord.ui
    card = ui.Container(accent_colour=0xc69b55 if story.source == "Wowhead" else 0x479ee8)
    source = story.source
    if story.author:
        source += " · " + discord.utils.escape_markdown(story.author[:80])
    timestamp = discord.utils.format_dt(story.published, style="f")
    heading = ui.TextDisplay(f"-# Forever News · {source} · {timestamp}\n## {discord.utils.escape_markdown(title)}")
    if story.avatar:
        card.add_item(ui.Section(heading, accessory=ui.Thumbnail(story.avatar)))
    else:
        card.add_item(heading)
    card.add_item(ui.Separator())
    card.add_item(ui.TextDisplay(news_body(description)))
    if story.image:
        card.add_item(ui.MediaGallery(discord.MediaGalleryItem(story.image)))
    label = "Read on Wowhead" if story.source == "Wowhead" else "Read on Blizzard"
    card.add_item(ui.ActionRow(ui.Button(label=label, url=story.url)))
    return ui.LayoutView(timeout=None).add_item(card)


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
        if time.time() - story.published.timestamp() > MAX_STORY_AGE_SECONDS:
            with db:
                db.execute("INSERT OR REPLACE INTO forever_news(key,done) VALUES (?,1)", (story.key,))
            return
        story = await article(session, story)
        body = story.body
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
            await channel.send(view=story_card(story), allowed_mentions=discord.AllowedMentions.none())
        with db:
            db.execute("UPDATE forever_news SET next_page=MAX(next_page,1),done=1 WHERE key=?", (story.key,))
            db.execute("INSERT OR IGNORE INTO forever_news(key,done) VALUES (?,1)", (digest,))


async def setup(bot):
    await bot.add_cog(ForeverNews(bot))

