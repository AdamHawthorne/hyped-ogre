"""Shared private leadership panel and officer-specific Raider review controls."""
import asyncio
from datetime import datetime
import logging
import sqlite3
import time

import discord

from hyped_ogre.features.classrooms.config import GUILD_ID, LEADERSHIP_ROLE_ID
from . import raider_rank
from .schedule import validate_wcl_url
from .season import UK

LOG = logging.getLogger(__name__)
TITLE = "Raider review"
GROUPS = {"candidates": "Promotion review", "raiders": "Current Raiders", "held": "Passed over"}
ACTIONS = {"promote": "Promote to Raider", "hold": "Not this time",
           "keep": "Keep Raider", "remove": "Remove Raider"}
RESULTS = {"promote": "Promoted to Raider", "hold": "Passed over this round",
           "keep": "Confirmed as Raider", "remove": "Removed Raider"}


def player_name(state, did):
    return discord.utils.escape_markdown(discord.utils.escape_mentions(state.names[did][:48]))


def members(state, group):
    return sorted((did for did in state.names if state.group(did) == group),
                  key=lambda did: (state.decisions.get(did, {}).get("action") != "legacy",
                                   state.names[did].casefold(), did))


def nights(state):
    labels = []
    for event in state.raids[-3:]:
        date = datetime.fromisoformat(event["raid_at"])
        if date.tzinfo:
            date = date.astimezone(UK)
        label = date.strftime("%d %b")
        try:
            url = validate_wcl_url(event.get("wcl_url"))
        except ValueError:
            url = None
        labels.append(f"[{label}]({url})" if url else label)
    return labels


def summary(state):
    players = members(state, "candidates")
    current = members(state, "raiders")
    legacy = sum(state.decisions[did]["action"] == "legacy" for did in current)
    lines = ["**Hyjal**  " + "  ·  ".join(nights(state)),
             "All three nights required. Bench counts when marked Attended.",
             f"\n**Ready for review ({len(players)})**"]
    if not players:
        lines.append("No new candidates.")
    for index, did in enumerate(players):
        bench = state.history(did).count("Bench")
        line = f"{player_name(state, did)} · {3-bench} played · {bench} bench"
        if len("\n".join(lines)) + len(line) > 3250:
            lines.append(f"See Promotion review for {len(players)-index} more.")
            break
        lines.append(line)
    full = [player_name(state, did) for did in current if state.history(did).count("No credit") == 0
            and len(state.ids) >= 3]
    if full:
        text = f"\n**Current Raiders with 3/3 ({len(full)})**\n" + ", ".join(full)
        if len("\n".join(lines)) + len(text) < 3550:
            lines.append(text)
    lines.append(f"\n**{len(current)} current Raiders** · {legacy} awaiting first review"
                 f" · {len(members(state, 'held'))} passed over")
    latest = max((row for row in state.decisions.values() if row["actor"]),
                 key=lambda r: r["id"], default=None)
    if latest:
        lines.append(f"Last decision by <@{latest['actor']}> · {RESULTS[latest['action']]} "
                     f"for <@{latest['discord_id']}>")
    embed = discord.Embed(title=TITLE, description="\n".join(lines), colour=0xB84A3A)
    embed.set_footer(text="Leadership only · Changes Ogre labels. Apply in-game ranks separately.")
    return embed


class Officers(discord.ui.View):
    def __init__(self, channel_id, *, owner=None):
        super().__init__(timeout=240 if owner else None)
        self.channel_id, self.owner = channel_id, owner

    async def interaction_check(self, interaction):
        if (interaction.guild_id == GUILD_ID and interaction.channel_id == self.channel_id
                and (self.owner is None or self.owner == interaction.user.id)
                and (interaction.user.id == interaction.guild.owner_id or
                     any(r.id == LEADERSHIP_ROLE_ID for r in interaction.user.roles))):
            return True
        await interaction.response.send_message("Only Hyped Leadership can use this review here.", ephemeral=True)
        return False

    async def on_error(self, interaction, error, item):
        LOG.error("Raider review failed", exc_info=error)
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send("Reopen the review and check the latest decision before retrying.", ephemeral=True)


class Panel(Officers):
    def __init__(self, channel_id):
        super().__init__(channel_id)
        for group, label in GROUPS.items():
            button = discord.ui.Button(label=label, custom_id=f"hyped:raider:{group}",
                                       style=discord.ButtonStyle.primary if group == "candidates"
                                       else discord.ButtonStyle.secondary)
            async def open_group(interaction, group=group):
                from cogs import raid_signup as raid
                await interaction.response.defer(ephemeral=True, thinking=True)
                state = await asyncio.to_thread(raider_rank.read, raid.RAID_DB)
                if interaction.message.id != state.message_id:
                    await interaction.edit_original_response(content="Use the latest Raider review post.")
                elif not members(state, group):
                    await interaction.edit_original_response(content="Nobody in this group right now.")
                else:
                    await interaction.edit_original_response(content=GROUPS[group],
                        view=Picker(self.channel_id, interaction.user.id, state, group))
            button.callback = open_group
            self.add_item(button)


class Picker(Officers):
    def __init__(self, channel_id, owner, state, group, page=0):
        super().__init__(channel_id, owner=owner)
        people = members(state, group)
        options = []
        for did in people[page*25:(page+1)*25]:
            flag = " · Needs review" if state.decisions.get(did, {}).get("action") == "legacy" else ""
            options.append(discord.SelectOption(label=state.names[did][:100], value=did,
                description=" / ".join(state.history(did)) + flag))
        select = discord.ui.Select(placeholder="Select a player to review", options=options)
        async def choose(interaction):
            did = select.values[0]
            lines = [f"**{player_name(state, did)}** · <@{did}>"]
            lines.extend(f"{night} · {status}" for night, status in zip(nights(state), state.history(did)))
            if "Bench" in state.history(did):
                lines.append("Verify the bench nights before approving. Older records may include automatic bench credit.")
            if group == "raiders":
                status = raider_rank.assessment(state.ids, state.credit, did)[0]
                if status in ("grace", "demote"):
                    lines.append("Attendance grace" if status == "grace" else "Low attendance · review rank")
            lines.append("Decisions apply to all characters on this account.")
            await interaction.response.edit_message(content="\n".join(lines),
                view=Decision(channel_id, owner, state, group, did), allowed_mentions=discord.AllowedMentions.none())
        select.callback = choose
        self.add_item(select)
        for target, label in ((page-1, "Previous"), (page+1, "Next")):
            if 0 <= target*25 < len(people):
                button = discord.ui.Button(label=label)
                async def turn(interaction, target=target):
                    await interaction.response.edit_message(view=Picker(channel_id, owner, state, group, target))
                button.callback = turn
                self.add_item(button)


class Decision(Officers):
    def __init__(self, channel_id, owner, state, group, did):
        super().__init__(channel_id, owner=owner)
        actions = {"candidates": ("promote", "hold"), "raiders": ("keep", "remove"),
                   "held": ("promote",)}[group]
        for action in actions:
            style = {"remove": discord.ButtonStyle.danger, "hold": discord.ButtonStyle.secondary}
            label = ACTIONS[action]
            if "Bench" in state.history(did) and action in ("promote", "keep"):
                label = "Confirm bench and " + label.lower()
            button = discord.ui.Button(label=label, style=style.get(action, discord.ButtonStyle.success))
            async def apply(interaction, action=action):
                from cogs import raid_signup as raid
                await interaction.response.defer()
                try:
                    await asyncio.to_thread(raider_rank.decide, raid.RAID_DB, did, interaction.user.id,
                                            action, state.version(did))
                except ValueError as error:
                    await interaction.edit_original_response(content=str(error), view=None)
                    return
                await interaction.edit_original_response(
                    content=f"{player_name(state, did)} · {RESULTS[action]}.", view=None,
                    allowed_mentions=discord.AllowedMentions.none())
                interaction.client.dispatch("raid_activity_changed", GUILD_ID)
            button.callback = apply
            self.add_item(button)


async def refresh(cog, channel, raid, channel_id):
    """Use the existing private notification checks and lock. Edit one durable post."""
    state = await asyncio.to_thread(raider_rank.read, raid.RAID_DB)
    if len(state.ids) < 3 and not state.message_id and not state.decisions:
        return
    embed = summary(state)
    key = state.message_id, embed.description
    if key == cog.review_key and time.monotonic() < cog.review_check_at:
        return
    message = None
    if state.message_id:
        try:
            message = await channel.fetch_message(state.message_id)
        except discord.NotFound:
            pass
        if message and (message.author.id != cog.bot.user.id or not message.embeds
                        or message.embeds[0].title != TITLE):
            raise ValueError("Raider review message mismatch")
    options = dict(embed=embed, view=Panel(channel_id), allowed_mentions=discord.AllowedMentions.none())
    if message is None:
        message = await channel.send(**options, silent=True)
        def save():
            with raid.database(raid.RAID_DB) as con:
                con.execute("UPDATE raider_panel SET message_id=? WHERE id=1", (message.id,))
        await asyncio.to_thread(save)
    elif message.embeds[0].description != embed.description:
        await message.edit(**options)
    cog.review_key = message.id, embed.description
    cog.review_check_at = time.monotonic() + 300
