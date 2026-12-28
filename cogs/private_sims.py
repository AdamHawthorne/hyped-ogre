"""Opt-in owner preview in one configured guild channel."""
import asyncio
import io
import json
import os

from cogs import sim_local
import discord
from discord import app_commands
from discord.ext import commands


GUILD_ID = int(os.getenv("HYPED_GUILD_ID") or 0)


def trial_access(interaction):
    owner = int(os.getenv("OWNER_ID") or 0)
    return (GUILD_ID > 0 and interaction.guild_id == GUILD_ID
            and str(interaction.channel_id) == os.getenv("SIM_CHANNEL_ID")
            and owner > 0 and interaction.user.id == owner)


class PrivateSims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = asyncio.Lock()

    @app_commands.command(name="simcheck", description="Check available memory before a private simulation")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def simcheck(self, interaction: discord.Interaction):
        if not trial_access(interaction):
            await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
            return
        available = sim_local.memory()
        load = os.getloadavg()[0]
        await interaction.response.send_message(
            f"{available} MiB available · 1-minute load {load:.2f} · trial requires 128 MiB",
            ephemeral=True)

    @app_commands.command(name="sim", description="Quick Sim or Top Gear with equipped WoWSims JSON")
    @app_commands.describe(bags="Attach WoWSims bag JSON for Top Gear, omit for Quick Sim")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def sim(self, interaction: discord.Interaction, equipped: discord.Attachment,
                  bags: discord.Attachment | None = None):
        if not trial_access(interaction):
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
    if GUILD_ID and os.getenv("SIM_CHANNEL_ID"):
        await bot.add_cog(PrivateSims(bot))

