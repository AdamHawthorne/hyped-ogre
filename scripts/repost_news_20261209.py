import asyncio
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import aiohttp
import discord
from hyped_ogre.features.forever.news import FORUMS, Story, article, story_card

END = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
START = END - timedelta(days=1)
CHANNEL = 502865940354957312


def button_urls(components):
    for component in components:
        if getattr(component, "url", None):
            yield component.url
        yield from button_urls(getattr(component, "children", []))


async def main():
    if datetime.now(timezone.utc) > END + timedelta(hours=24):
        raise SystemExit("Replay window expired")
    async with discord.Client(intents=discord.Intents.none()) as bot:
        await bot.login(os.environ["DISCORD_TOKEN"])
        channel = await bot.fetch_channel(CHANNEL)
        candidates = {}
        existing = set()
        async for msg in channel.history(after=START, oldest_first=True, limit=None):
            if msg.author.id != bot.user.id:
                continue
            existing.update(button_urls(msg.components))
            for e in msg.embeds:
                if e.author.name != "Hyped Ogre • Forever News" or not e.url or not e.timestamp:
                    continue
                if not START <= e.timestamp <= END or msg.created_at > END:
                    continue
                source = e.footer.text
                if source not in {"Wowhead", "Blizzard news", "Blizzard hotfixes", "Blizzard blue post"}:
                    continue
                link = urlsplit(e.url)
                if link.scheme != "https" or link.hostname not in {*FORUMS, "www.wowhead.com", "worldofwarcraft.blizzard.com"}:
                    continue
                candidates[e.url] = e
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            for url, e in sorted(candidates.items(), key=lambda item: item[1].timestamp):
                if url in existing:
                    print("Already rendered:", e.title)
                    continue
                body = e.description or e.title
                teaser = body.splitlines()[0] if e.footer.text == "Wowhead" else ""
                story = Story(url, e.title, url, e.timestamp, e.footer.text,
                              teaser if teaser else "", e.thumbnail.url or "", teaser)
                enriched = await article(session, story)
                if enriched.body == teaser and len(body) > len(teaser):
                    from dataclasses import replace
                    enriched = replace(enriched, body=body)
                sent = await channel.send(view=story_card(enriched), allowed_mentions=discord.AllowedMentions.none())
                confirmed = await channel.fetch_message(sent.id)
                if url not in set(button_urls(confirmed.components)):
                    raise RuntimeError("Missing publisher link after Discord delivery")
                print("Reposted:", e.title, confirmed.jump_url, flush=True)
        print(f"Eligible original stories: {len(candidates)}", flush=True)


asyncio.run(main())
