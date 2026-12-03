import asyncio
import os
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date
from zoneinfo import ZoneInfo

import aiohttp
import discord
from hyped_ogre.features.forever.news import BLUE, WOWHEAD, FORUM_FEEDS, ForeverNews, forum_stories, read, stories


async def run():
    day = date(2026, 12, 3)
    clock = ZoneInfo("Europe/London")
    async with discord.Client(intents=discord.Intents.none()) as client:
        await client.login(os.environ["DISCORD_TOKEN"])
        channel = await client.fetch_channel(502865940354957312)
        guild = await client.fetch_guild(channel.guild.id)
        channel = await guild.fetch_channel(channel.id)
        member = await guild.fetch_member(client.user.id)
        permissions = channel.permissions_for(member)
        print("Channel:", channel.name, "View Channel:", permissions.view_channel,
              "Send Messages:", permissions.send_messages, "Embed Links:", permissions.embed_links,
              "Read Message History:", permissions.read_message_history, flush=True)
        cog = ForeverNews(client)
        assert channel.id == cog.channel_id
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            batch = {}
            failures = []
            for feed in (WOWHEAD, BLUE, *FORUM_FEEDS):
                try:
                    payload = await read(session, feed)
                    entries = forum_stories(payload, feed) if feed in FORUM_FEEDS else stories(payload, feed)
                    for item in entries:
                        if item.published.astimezone(clock).date() == day:
                            batch[item.key] = item
                except Exception as exc:
                    failures.append(feed)
                    print("Feed failed", feed, type(exc).__name__, flush=True)
            with closing(sqlite3.connect(cog.db_path)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS forever_news (key TEXT PRIMARY KEY, next_page INTEGER DEFAULT 0, done INTEGER DEFAULT 0)")
                for item in sorted(batch.values(), key=lambda s: s.published):
                    # A quiet first scan marks old items as done with zero pages.
                    # Preserve actual deliveries and resume interrupted originals.
                    row = db.execute("SELECT next_page,done FROM forever_news WHERE key=?", (item.key,)).fetchone()
                    if row == (0, 1):
                        item = replace(item, key=f"backfill:{day}:{item.key}")
                    if item.url in {"https://eu.forums.blizzard.com/en/wow/t/647931/1",
                                    "https://us.forums.blizzard.com/en/wow/t/2437758/1"}:
                        item = replace(item, body="Blizzard shared Episode 9 of the WoW: Forever Podcast, Get Ready for Raiding, featuring Joardee. [Watch the episode on YouTube](https://www.youtube.com/watch?v=dHjbjHEVsCQ).")
                    try:
                        await cog.publish(db, session, channel, item)
                    except ValueError as exc:
                        print("Story failed", item.url, exc, flush=True)
                        failures.append(item.url)
            urls = {s.url for s in batch.values()}
            confirmed = []
            async for message in channel.history(limit=200):
                if message.author.id == client.user.id and any(e.url in urls for e in message.embeds):
                    confirmed.append(message.jump_url)
            for url in reversed(confirmed):
                print("Discord receipt", url)
            print("Qualifying stories:", len(batch), "Confirmed Discord messages:", len(confirmed))
            if failures or not confirmed:
                raise RuntimeError("Incomplete live test")


asyncio.run(run())
