"""Opt-in owner preview in one configured guild channel."""
import asyncio
import io
import json
import os

from cogs import sim_local
import discord
from discord import app_commands
from discord.ext import commands


class PrivateSims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = asyncio.Lock()

    @app_commands.command(name="simcheck", description="Check available memory before a private simulation")
    async def simcheck(self, interaction: discord.Interaction):
        if (not interaction.guild_id or str(interaction.channel_id) != os.getenv("SIM_CHANNEL_ID")
                or not await self.bot.is_owner(interaction.user)):
            await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
            return
        available = sim_local.memory()
        load = os.getloadavg()[0]
        await interaction.response.send_message(
            f"{available} MiB available · 1-minute load {load:.2f} · trial requires 128 MiB",
            ephemeral=True)

    @app_commands.command(name="sim", description="Quick Sim or Top Gear with equipped WoWSims JSON")
    @app_commands.describe(bags="Attach WoWSims bag JSON for Top Gear, omit for Quick Sim")
    async def sim(self, interaction: discord.Interaction, equipped: discord.Attachment,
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
                if equipped.size + (bags.size if bags else 0) > 500000:
                    raise ValueError
                profile = json.loads(await equipped.read())
                bag_data = json.loads(await bags.read()) if bags else None
                result = await sim_local.run(sim_local.request(profile, bag_data))
                if "error" in result:
                    await interaction.edit_original_response(content=result["error"])
                    return
                content, report = sim_local.render(result, profile["gear"]["items"])
                files = []
                if report:
                    files.append(discord.File(io.BytesIO(report.encode()), filename="top-gear.txt"))
                await interaction.edit_original_response(content=content, attachments=files,
                                                         allowed_mentions=discord.AllowedMentions.none())
            except (ValueError, KeyError, TypeError, TimeoutError, OSError, AttributeError, discord.HTTPException):
                await interaction.edit_original_response(content="Check the equipped and bag exports. This trial supports Big Snore’s Tauren Protection profile.")


async def setup(bot):
    await bot.add_cog(PrivateSims(bot))

