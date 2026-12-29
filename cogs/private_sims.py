"""Owner-only Patchwerk trial. The board receives equipped DPS only."""
import asyncio
import io
import json
import logging
import os
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands
from cogs import sim_local, sim_board
from cogs.emojis import markup, option_emoji

GUILD_ID = int(os.getenv("HYPED_GUILD_ID") or 0)
CHANNEL = int(os.getenv("SIM_CHANNEL_ID") or 0)
LOG = logging.getLogger(__name__)
GOLD = 0xDDA647
MARKER = "Hyped Ogre · Patchwerk"
NONE = discord.AllowedMentions.none()


def trial_access(interaction):
    owner = int(os.getenv("OWNER_ID") or 0)
    return (GUILD_ID > 0 and interaction.guild_id == GUILD_ID and CHANNEL > 0
            and interaction.channel_id == CHANNEL and owner > 0 and interaction.user.id == owner)


def leaderboard(rows, selected=None):
    title = f"{markup(selected)} {selected} · Top 10" if selected else "Patchwerk · Class leaderboard"
    board = discord.Embed(title=title, colour=GOLD)
    if not selected:
        board.description = ("**Run Sim** to paste your WoWSims export. Add bags to compare gear privately.\n"
                             "Only your best **equipped DPS** counts. One place per character.")
    for klass in ([selected] if selected else sim_local.PROFILES):
        top = [r for r in rows if r[0] == klass][:(10 if selected else 3)]
        values = [f"`{i}` **{name}** · {dps:,.1f}\n{spec}" for i, (_, name, spec, dps) in enumerate(top, 1)]
        board.add_field(name="Equipped DPS" if selected else f"{markup(klass)} {klass}",
                        value="\n".join(values) or "*No scores yet*", inline=not selected)
    board.set_footer(text=f"{MARKER} · 180s · 3,000 iterations · Private test")
    return board


def rules():
    card = discord.Embed(title="Patchwerk · Sim settings", colour=GOLD,
        description="One stationary level 63 boss · 3,731 armour · 180s · no movement or adds")
    card.add_field(name="Shared settings", inline=False, value=(
        "WoWSims Forever 1.0.161 · standard raid buffs, individual buffs and boss debuffs. "
        "Fixed seed and rotation preset. Tanks face the boss and take swings. DPS attacks from behind. "
        "Your gear, enchants, talents, race and professions come from the level 60 export."))
    card.add_field(name="Physical builds", inline=False, value=(
        "Flask of Natural Aggression, Smoked Desert Dumplings, Elixir of the Mongoose, Juju Power and Might, "
        "Elemental Sharpening Stones and Major Frenzy Potion. Rogues also get Instant and Deadly Poison."))
    card.add_field(name="Caster builds", inline=False, value=(
        "Flask of Supreme Power, Lobster Stew, Greater Arcane Elixir, Greater Mageblood Elixir, "
        "Wizard Oil, Major Mana Potion and Major Spellblasting Potion."))
    card.add_field(name="Scoring", inline=False, value=(
        "DPS and tank specs only. Consumables apply where compatible. The rotation controls potion use. "
        "The board ranks equipped DPS at 3,000 iterations. Bag comparisons screen individual swaps "
        "and up to 32 combinations at 125 iterations each. The best five are tested again against equipped "
        "gear at 2,000 iterations each. The search is selective. Scores use self-reported gear."))
    return card


class PasteSim(discord.ui.Modal, title="Run a Patchwerk sim"):
    equipped = discord.ui.TextInput(label="Equipped WoWSims export", style=discord.TextStyle.paragraph,
                                   placeholder='Paste the full character JSON with gear and talents', max_length=4000)
    bags = discord.ui.TextInput(label="Bagged gear (optional)", style=discord.TextStyle.paragraph,
                               placeholder='Paste the bags JSON to compare sets', required=False, max_length=4000)

    def __init__(self, cog):
        super().__init__(timeout=600)
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.submit(interaction, self.equipped.value, self.bags.value.strip() or None)


class Panel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    async def interaction_check(self, interaction):
        if trial_access(interaction):
            return True
        await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
        return False

    @discord.ui.button(label="Run Sim", style=discord.ButtonStyle.primary, custom_id="hyped:patchwerk:run")
    async def launch(self, interaction, button):
        await interaction.response.send_modal(PasteSim(self.cog))

    @discord.ui.button(label="Sim settings", custom_id="hyped:patchwerk:rules")
    async def settings(self, interaction, button):
        await interaction.response.send_message(embed=rules(), ephemeral=True)

    @discord.ui.select(custom_id="hyped:patchwerk:class", row=1, placeholder="View a class top 10",
                       options=[discord.SelectOption(label=k, value=k, emoji=option_emoji(k))
                                for k in sim_local.PROFILES])
    async def rankings(self, interaction, select):
        await interaction.response.defer(ephemeral=True, thinking=True)
        _, rows = await asyncio.to_thread(sim_board.store, CHANNEL)
        await interaction.edit_original_response(embed=leaderboard(rows, select.values[0]))


class PrivateSims(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.busy = asyncio.Lock()
        self.board_lock = asyncio.Lock()
        self.panel = Panel(self)

    async def cog_load(self):
        self.bot.add_view(self.panel)

    async def cog_unload(self):
        self.panel.stop()

    @commands.Cog.listener()
    async def on_ready(self):
        try:
            await self.refresh()
        except (discord.HTTPException, OSError, sqlite3.Error):
            LOG.exception("Could not restore private Patchwerk panel")

    async def refresh(self):
        async with self.board_lock:
            channel = self.bot.get_channel(CHANNEL) or await self.bot.fetch_channel(CHANNEL)
            if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
                raise ValueError("Wrong simulation channel")
            mid, rows = await asyncio.to_thread(sim_board.store, CHANNEL)
            message = None
            if mid:
                try:
                    message = await channel.fetch_message(mid)
                except discord.NotFound:
                    pass
            if not message:
                async for candidate in channel.history(limit=50):
                    if (candidate.author.id == self.bot.user.id and candidate.embeds
                            and (candidate.embeds[0].footer.text or "").startswith(MARKER)):
                        message = candidate
                        break
            payload = dict(embed=leaderboard(rows), view=self.panel, allowed_mentions=NONE)
            if message:
                if message.author.id != self.bot.user.id:
                    raise ValueError("Wrong panel author")
                await message.edit(**payload)
            else:
                message = await channel.send(**payload)
            if message.id != mid:
                await asyncio.to_thread(sim_board.store, CHANNEL, message=message.id)

    @app_commands.command(name="simcheck", description="Check available memory before a private simulation")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def simcheck(self, interaction: discord.Interaction):
        if not trial_access(interaction):
            await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
            return
        await interaction.response.send_message(
            f"{sim_local.memory()} MiB available · 1-minute load {os.getloadavg()[0]:.2f} · trial requires 128 MiB",
            ephemeral=True)

    @app_commands.command(name="sim", description="Run the same Patchwerk test using optional file imports")
    @app_commands.describe(bags="Attach WoWSims bag JSON for Top Gear, omit for Quick Sim")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def sim(self, interaction: discord.Interaction, equipped: discord.Attachment,
                  bags: discord.Attachment | None = None):
        await self.submit(interaction, equipped, bags)

    async def submit(self, interaction, equipped, bags):
        if not trial_access(interaction):
            await interaction.response.send_message("Private Ogre test only.", ephemeral=True)
            return
        if self.busy.locked():
            await interaction.response.send_message("Ogre is already simming.", ephemeral=True)
            return
        async with self.busy:
            await interaction.response.defer(ephemeral=True, thinking=True)
            edit = interaction.edit_original_response
            try:
                async def decode(source):
                    if isinstance(source, str):
                        return json.loads(source.strip().removeprefix("```json").strip("` \r\n"))
                    if source.size > 100000:
                        raise ValueError
                    return json.loads(await source.read())
                profile = await decode(equipped)
                bag_data = await decode(bags) if bags else None
                name = sim_board.character_name(profile)
                klass, spec, _ = sim_local.identity(profile)
                payload = sim_local.request(profile, bag_data)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, discord.HTTPException):
                await edit(content="Use the full level 60 Forever DPS or tank character export in the first box. "
                                   "Paste up to 40 bag items in the second box or leave it empty.")
                return
            try:
                result = await sim_local.run(payload)
                if "error" in result:
                    await edit(content=result["error"])
                    return
                content, report = sim_local.render(result, profile["gear"]["items"])
                score = (klass, name, spec, result["dps"])
            except (ValueError, TypeError, KeyError, OSError, TimeoutError, AttributeError):
                await edit(content="The sim did not finish. Try equipped gear alone or a smaller bag selection.")
                return
            try:
                await asyncio.to_thread(sim_board.store, CHANNEL, score=score)
                await self.refresh()
            except (ValueError, OSError, sqlite3.Error, discord.HTTPException):
                LOG.exception("Could not update private Patchwerk board")
                content += "\nCould not refresh the board. Your private results are below."
            card = discord.Embed(title=f"{markup(klass)} {name} · {spec}", description=content, colour=GOLD)
            files = [discord.File(io.BytesIO(report.encode()), filename="top-gear.txt")] if report else []
            await edit(embed=card, attachments=files, allowed_mentions=NONE)


async def setup(bot):
    if GUILD_ID and CHANNEL:
        await bot.add_cog(PrivateSims(bot))
