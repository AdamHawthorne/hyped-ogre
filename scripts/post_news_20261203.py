import asyncio
import os
from collections import defaultdict

import aiohttp
import discord
from hyped_ogre.features.forever.news import WOWHEAD, Story, read, stories, story_embed

IDS = (1578174686901043291, 1578174688893341708, 1578174691158397100,
       1578174912550543426, 1578174914379124800, 1578174916627267776,
       1578174917831163905, 1578174919571808327, 1578174922688168138,
       1578175139504455722)


async def run():
    async with discord.Client(intents=discord.Intents.none()) as client:
        await client.login(os.environ["DISCORD_TOKEN"])
        channel = await client.fetch_channel(502865940354957312)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            feed = {s.url: s for s in stories(await read(session, WOWHEAD), WOWHEAD)}
        groups = defaultdict(list)
        for mid in IDS:
            try:
                msg = await channel.fetch_message(mid)
            except discord.NotFound:
                continue
            if msg.author.id != client.user.id or len(msg.embeds) != 1:
                continue
            embed = msg.embeds[0]
            if embed.author.name == "Hyped Ogre • Forever News":
                groups[embed.url].append(msg)
        for url, msgs in groups.items():
            first = msgs[0]
            prior = first.embeds[0]
            body = "\n".join(m.embeds[0].description for m in msgs)
            item = feed.get(url) or Story(url, prior.title, url, prior.timestamp,
                    prior.footer.text.split("  •  ")[0], body, prior.thumbnail.url or "")
            updated = story_embed(item, item.body or body)
            await first.edit(embed=updated, allowed_mentions=discord.AllowedMentions.none())
            saved = (await channel.fetch_message(first.id)).embeds[0]
            assert saved.description == updated.description and len(saved.description) <= 700
            for pos, msg in enumerate(msgs[1:], 2):
                if msg.embeds[0].footer.text.endswith(f"{pos}/{len(msgs)}"):
                    await msg.delete()
            print("Updated", saved.title, first.jump_url, flush=True)
        print("Verified compact stories:", len(groups))


asyncio.run(run())
