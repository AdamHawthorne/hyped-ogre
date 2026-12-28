"""Opt-in owner preview in one configured guild channel."""
import asyncio
import io
import json
import os

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands


class PrivateSims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = asyncio.Lock()

    @app_commands.command(name="sim", description="Quick Sim or Top Gear with a WoWSims RaidSimRequest")
    @app_commands.describe(bags="Attach WoWSims bag JSON for Top Gear, omit for Quick Sim")
    async def sim(self, interaction: discord.Interaction, profile: discord.Attachment,
                  bags: discord.Attachment | None = None):
        if (not interaction.guild_id or str(interaction.channel_id) != os.getenv("SIM_CHANNEL_ID")
                or not await self.bot.is_owner(interaction.user)):
            await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
            return
        if self.busy.locked():
            await interaction.response.send_message("Ogre is already simming.", ephemeral=True)
            return
        async with self.busy:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                if profile.size + (bags.size if bags else 0) > 500000:
                    raise ValueError
                data = {"profile": json.loads(await profile.read())}
                if bags:
                    data["bags"] = json.loads(await bags.read())
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=125)) as client:
                    async with client.post("http://hyped-ogre-sims.flycast/sim", json=data,
                                           headers={"Authorization": "Bearer " + os.environ["SIM_TOKEN"]},
                                           allow_redirects=False) as response:
                        response.raise_for_status()
                        result = await response.json()
                if "error" in result:
                    await interaction.edit_original_response(content=result["error"])
                    return
                baseline = result["dps"]
                lines = [f"**Equipped** {baseline:,.1f} DPS"]
                files = []
                if bags:
                    rows = sorted(result["sets"], key=lambda row: -row["dps"])
                    for rank, row in enumerate(rows, 1):
                        dps = row["dps"]
                        lines.append(f"Set {rank} · {dps:,.1f} DPS ({dps-baseline:+,.1f})")
                    files.append(discord.File(io.BytesIO(json.dumps(rows, indent=2).encode()),
                                              filename="top-gear.json"))
                await interaction.edit_original_response(content="\n".join(lines), attachments=files)
            except (ValueError, KeyError, TypeError, TimeoutError, aiohttp.ClientError, discord.HTTPException):
                await interaction.edit_original_response(content="Check the JSON exports and worker availability.")


async def setup(bot):
    await bot.add_cog(PrivateSims(bot))
