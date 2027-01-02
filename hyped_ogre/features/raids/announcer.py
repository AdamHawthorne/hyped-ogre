"""Public raid acknowledgement messages: opt-in pings, durable ✅ reactions."""
import asyncio
import logging
import os

import discord

from cogs import raid_acknowledgements as store, raid_sheets_v3
from cogs.raid_schedule import (
    BARROWS_TEAMS, RAID_PANEL_ACCENT, RAID_PANEL_IMAGE, read_raid, read_public_roster,
    roster_when, barrows_times, roster_groups, team_softres, shared_softres,
)
from hyped_ogre.features.raids.leaders import (
    effective_leaders, group_label, GROUPS,
)
from hyped_ogre.features.classrooms.config import GUILD_ID

LOGGER = logging.getLogger(__name__)

ROLES = ("Tanks", "Healers", "Melee", "Ranged")


def leader_invite_commands(path, event, selected):
    """Copyable /w commands for distinct, currently assigned group leaders.

    Match the actual selected character name by Discord ID, not the
    leader's Discord display name. One command is enough if one person leads
    Hyjal, Barrows and Ony during the same raid.
    """
    if not path:
        return []
    leaders = effective_leaders(path, event, selected)
    names = {
        str(row[0]): str(row[1]).strip()
        for row in selected if len(row) >= 2 and str(row[0]).isdigit()
    }
    invited = set()
    commands = []
    # Snore (configured owner) always appears first when leading a group,
    # even if their only assigned instance is listed after Hyjal.
    owner = os.getenv("OWNER_ID", "").strip()
    leader_order = [leaders.get(group) for group in GROUPS]
    leader_order = sorted(
        (member for member in leader_order if member),
        key=lambda member: 0 if owner and member == owner else 1,
    )
    for leader in leader_order:
        if leader in invited:
            continue
        name = names.get(leader, "").replace("\r", " ").replace("\n", " ").replace("`", "")
        if not name:
            continue
        commands.append(f"/w {name} inv")
        invited.add(leader)
    return commands


def _member_chunks(names):
    """No role field exceeds 1,024 characters or hides a raider."""
    chunks, current = [], []
    for name in names:
        if len(name) > 950:
            raise ValueError("A raid roster entry is too long for Discord.")
        if current and (len(current) >= 10 or
                        len("\n".join((*current, name))) > 950):
            chunks.append(current)
            current = []
        current.append(name)
    if current:
        chunks.append(current)
    return chunks or [[]]


def roster_embeds(event, selected, *, path=None, acknowledged_ids=(),
                  check_marker=store.ACK_EMOJI):
    """Render one standard embed per instance team, sharing one message budget."""
    entries = [
        (str(row[1]), str(row[2]), str(row[3]), str(row[4]),
         str(row[5]), str(row[0]))
        for row in selected if len(row) >= 6 and str(row[1]).strip()
    ]
    if not entries:
        return []
    # Leadership assignments remain available for the separate T-15 invite
    # message. Do not render unresolvable <@id> text in V1 role headings.
    checked = {str(value) for value in acknowledged_ids}
    result = []
    panel_url = (
        f"https://discord.com/channels/{GUILD_ID}/"
        f"{event['panel_channel_id']}/{event['panel_message_id']}"
        if event.get("panel_channel_id") and event.get("panel_message_id") else None
    )
    main = discord.Embed(
        title=f"<Hyped> Raid #{event['raid_id']} | Confirmed roster",
        url=panel_url,
        colour=RAID_PANEL_ACCENT,
    )
    detail = roster_when(event)
    if shared_softres(event):
        detail += f"\n[SoftRes sign-up]({event['softres_url']})"
    if event.get("wcl_url"):
        detail += f"\n[Warcraft Logs]({event['wcl_url']})"
    main.description = detail
    main.set_thumbnail(url=RAID_PANEL_IMAGE)
    # Sunday runs Ony in the two Hyjal teams. Show each person once.
    tokens = [{t.strip().casefold() for t in row[1].split(",")} for row in entries]
    # Raid 16 runs a single Hyjal team after optional Onyxia spots.
    team_icon = "🔸" if {"ony", "hyjal 🔸"} in tokens else "🔹"
    combined = {"ony", f"hyjal {team_icon}"}
    optional_ony = (
        str(event["raid_id"]) == "16"
        and combined in tokens
        and all(t in ({"ony"}, combined) for t in tokens)
    )
    if optional_ony:
        entries = [
            (name, "Ony" if t == {"ony"} else f"Hyjal {team_icon}", *rest)
            for (name, _, *rest), t in zip(entries, tokens)
        ]
    blue_reserve = {"ony", raid_sheets_v3.BLUE_RESERVE.casefold()}
    blue_ony = {"ony", raid_sheets_v3.BLUE_ONY_ONLY.casefold()}
    split = (
        str(event["raid_id"]) == "14"
        and all(t in ({"ony"}, blue_reserve, blue_ony, {"hyjal 🔸"}, {"hyjal 🔹"},
                      {"ony", "hyjal 🔸"}, {"ony", "hyjal 🔹"}) for t in tokens)
        and all(any(team in t for t in tokens) for team in ("hyjal 🔸", "hyjal 🔹"))
        and all(any(instance in (event.get(k) or "").casefold()
                    for k in ("instance_1", "instance_2", "instance_3"))
                for instance in ("ony", "hyjal"))
    )
    # Raid 14's Ony column is yes/no. Keep the two leadership assignments
    # display-only so they never count towards a Hyjal team or its exports.
    extras = {"🔸": [], "🔹": []}
    reserves = []
    if split:
        by_name = {"somebody stopme": "🔸", "under geared": "🔹"}
        remaining = []
        for entry, assigned in zip(entries, tokens):
            colour = by_name.get(entry[0].strip().casefold())
            if assigned == blue_reserve:
                reserves.append(entry)
            elif assigned == blue_ony:
                extras["🔹"].append(entry)
            elif assigned == {"ony"} and colour:
                extras[colour].append(entry)
            else:
                remaining.append((entry, assigned))
        entries = [
            (name + (" (Hyjal only)" if "ony" not in t else ""),
             next((v.strip() for v in assignment.split(",")
                   if v.strip().casefold().startswith("hyjal")), "Ony"), *rest)
            for (name, assignment, *rest), t in remaining
        ]
    groups = roster_groups(
        event, entries, by_role="four", acknowledged_ids=checked, check_marker=check_marker
    )
    if not split:
        if team_softres(event):
            main.description += "\n" + team_softres(event)
        groups = sorted(groups, key=lambda pair: group_label(pair[0]) != "Ony",
                        reverse=optional_ony)
    for group, players in groups:
        if not players:
            continue
        members = {role: [] for role in ROLES}
        for role, name in players:
            members[role].append(name)
        chunks = {role: _member_chunks(members[role]) for role in ROLES}
        pages = max(map(len, chunks.values()))
        key = group_label(group)
        if optional_ony and key == "Ony":
            names = [name for _, name in players]
            parts = [names] if len("\n".join(names)) <= 1024 else _member_chunks(names)
            for index, chunk in enumerate(parts):
                heading = "Pug / optional ony" if not index else "Pug / optional ony · continued"
                result[-1].add_field(name=heading, value="\n".join(chunk), inline=False)
            continue
        if split and key == "Ony":
            extra = discord.Embed(title=f"Ony only ({len(players)})", colour=RAID_PANEL_ACCENT)
            extra.description = "\n".join(name for _, name in players)
            result.append(extra)
            continue
        if split and key.startswith("Hyjal "):
            colour = "Orange" if key.endswith("🔸") else "Blue"
            title = f"Hyjal {colour} ({len(players)}) {key[-1]}"
        elif optional_ony and key == f"Hyjal {team_icon}":
            title = f"Ony + Hyjal ({len(players)}) {team_icon}"
        elif key == "Hyjal":
            title = f"Hyjal ({len(players)}) 🔹🔸"
        elif key.startswith("Hyjal "):
            title = f"Hyjal ({len(players)}) {key[-1]}"
        elif key == "Barrows Chill":
            title = f"Barrows Chill ({len(players)})"
        elif key.startswith("Barrows"):
            title = f"Barrows ({len(players)}) {key[-1]}"
            if slot := barrows_times(event).get(key[-1]):
                title += f" {slot}"
        elif key == "Ony":
            title = f"Ony ({len(players)})"
        else:
            title = f"{group} ({len(players)})"
        # The V1 role heading is a plain instance label. Leadership is used
        # only to build copyable /w commands sent 15 minutes before the raid.
        current = discord.Embed(colour=RAID_PANEL_ACCENT) if result else main
        if split and key.startswith("Hyjal "):
            current.set_thumbnail(url=RAID_PANEL_IMAGE)
            links = team_softres(event, colour)
            if links:
                current.description = "\n".join(filter(None, (current.description, links)))
        group_heading = title
        for page in range(pages):
            tanks = chunks["Tanks"][page] if page < len(chunks["Tanks"]) else []
            healers = chunks["Healers"][page] if page < len(chunks["Healers"]) else []
            melee = chunks["Melee"][page] if page < len(chunks["Melee"]) else []
            ranged = chunks["Ranged"][page] if page < len(chunks["Ranged"]) else []
            group_name = group_heading if page == 0 else f"{title} · continued"
            fields = [
                (group_name,
                 f"**Tanks ({len(members['Tanks'])})**\n" + ("\n".join(tanks) or "—"),
                 True),
                ("\u200b",
                 f"**Healers ({len(members['Healers'])})**\n" + ("\n".join(healers) or "—"),
                 True),
                ("\u200b", "\u200b", False),
                (f"Melee ({len(members['Melee'])})" if page == 0 else "Melee",
                 "\n".join(melee) or "—", True),
                (f"Ranged ({len(members['Ranged'])})" if page == 0 else "Ranged",
                 "\n".join(ranged) or "—", True),
                # End this instance's second inline pair before the next
                # group's heading. Without this break, Discord puts that
                # heading into the third column beside Melee and Ranged.
                ("\u200b", "\u200b", False),
            ]
            addition = sum(len(n) + len(v) for n, v, _ in fields)
            if (len(current.fields) + len(fields) > 25 or
                    len(current) + addition > 5850):
                result.append(current)
                current = discord.Embed(
                    title=f"<Hyped> Raid #{event['raid_id']} | Roster continued",
                    colour=RAID_PANEL_ACCENT,
                )
            for name, value, inline in fields:
                current.add_field(name=name, value=value, inline=inline)

        if split and key.startswith("Hyjal ") and extras[key[-1]]:
            only = roster_groups(event, extras[key[-1]], by_role="four",
                                 acknowledged_ids=checked, check_marker=check_marker)
            names = [name for label, rows in only if group_label(label) == "Ony"
                     for _, name in rows]
            current.add_field(name=f"Ony only ({len(names)})",
                              value="\n".join(names), inline=False)
        if split and key == "Hyjal 🔹" and reserves:
            reserve_groups = roster_groups(
                event, reserves, by_role="four", acknowledged_ids=checked, check_marker=check_marker
            )
            names = [name for label, rows in reserve_groups if group_label(label) == "Ony"
                     for _, name in rows]
            for index, chunk in enumerate(_member_chunks(names)):
                heading = f"Hyjal Blue reserves ({len(names)})" if not index else "Reserves · continued"
                current.add_field(name=heading, value="\n".join(chunk), inline=False)
        result.append(current)
    if len(result) > 10 or sum(len(embed) for embed in result) > 5900:
        if checked and check_marker == store.ACK_EMOJI:
            # Custom emoji markup counts in full for each instance appearance.
            return roster_embeds(event, selected, path=path, acknowledged_ids=checked,
                                 check_marker="✅")
        raise ValueError("Confirmed raid roster exceeds Discord's embed limits.")
    return result

def team_mode(selected):
    """Keep multi-instance nights and two-team rosters on their existing path."""
    return (any(row[2] == "Barrows Chill" for row in selected)
            and all(row[2] in BARROWS_TEAMS for row in selected))


def team_cards(event, selected, team, *, path=None, acknowledged_ids=(), preview=False):
    cards = roster_embeds(event, selected, path=path, acknowledged_ids=acknowledged_ids)
    if team and cards:
        label = BARROWS_TEAMS[team]
        status = "Preview" if preview else "Confirmed roster"
        cards[0].title = f"<Hyped> Raid #{event['raid_id']} | Barrows {label} | {status}"
        cards[0].colour = {"Blue": 0x3587DA, "Orange": 0xEF872B, "Chill": 0x36AA92}[label]
    return cards


async def announce(bot, path, raid_id, guild_id, selected=None, *, team=None):
    """One announcement per raid or per requested Barrows team. Never reping."""
    event = read_raid(path, raid_id)
    if not event or not event.get("roster_published") or event.get("archived_at"):
        raise ValueError("Publish an active roster before announcing.")
    channel_id, panel_id = event.get("panel_channel_id"), event.get("panel_message_id")
    if not channel_id or not panel_id:
        raise ValueError("Ogre needs a posted raid panel to announce.")
    if selected is None:
        selected = await asyncio.to_thread(raid_sheets_v3.read_selected, path, raid_id)
    # Everyone on the selected roster appears in the V1 grid, including
    # PUGs with no Discord account. Only saved Discord IDs receive pings.
    selected = [tuple(row) for row in selected if len(row) >= 6 and str(row[1]).strip()]
    existing = store.announcement(path, raid_id)
    posted = store.team_posts(path, raid_id) if existing else {}
    if existing and (not posted or existing[0] != channel_id or store.is_retracted(path, raid_id)):
        raise ValueError("Ogre already announced this raid. No extra pings sent.")
    split = team_mode(selected) or bool(posted)
    if team is not None and (not split or team not in BARROWS_TEAMS):
        raise ValueError("Open a fresh Barrows team preview.")
    if split:
        if any(row[2] not in BARROWS_TEAMS for row in selected):
            raise ValueError("Check the Barrows team assignments before posting.")
        ids = [int(r[0]) for r in selected if str(r[0]).isdigit() and int(r[0]) > 0]
        if len(ids) != len(set(ids)):
            raise ValueError("A Discord member is selected twice. Check the sheet.")
        targets = [team] if team else list(BARROWS_TEAMS)
    else:
        targets = [None]
    # Preflight the whole selection before sending the first ping.
    plans = []
    for key in targets:
        if key in posted:
            continue
        group = [r for r in selected if not key or r[2] == key]
        if not group and split and not team:
            continue
        if key and len(group) > 10:
            raise ValueError(f"Barrows {BARROWS_TEAMS[key]} has more than ten players.")
        pinged = [(str(r[0]), str(r[1])) for r in group
                  if str(r[0]).isdigit() and int(r[0]) > 0
                  and store.requires_ack(raid_id, r[2])]
        if not pinged:
            raise ValueError("No selected Discord members to ping. PUGs cannot be tagged.")
        content = store.render(raid_id, pinged, len(pinged))
        embeds = team_cards(event, group, key, path=path)
        if not embeds:
            raise ValueError("Selected roster lacks class and raid assignment details.")
        plans.append((key, pinged, content, embeds))
    if not plans:
        raise ValueError("Ogre already announced these teams. No extra pings sent.")
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
        raise ValueError("Ogre can't access the raid panel channel.")
    me = channel.guild.me
    if me is None:
        raise ValueError("Ogre couldn't verify channel permissions.")
    permissions = channel.permissions_for(me)
    if not (permissions.view_channel and permissions.send_messages
            and permissions.add_reactions and permissions.read_message_history):
        raise ValueError("Ogre needs View Channel, Send Messages, Add Reactions "
                         "and Read Message History in the raid channel.")
    links = []
    for key, pinged, content, embeds in plans:
        link = await _send(channel, channel_id, path, raid_id, key, pinged, content, embeds)
        links.append(f"[{BARROWS_TEAMS[key]}]({link})" if key else link)
    return " · ".join(links)


async def _send(channel, channel_id, path, raid_id, key, pinged, content, embeds):
    message = await channel.send(
        content=content, embeds=embeds,
        allowed_mentions=discord.AllowedMentions(
            everyone=False, roles=False, users=True),
    )
    try:
        store.record_announcement(path, raid_id, channel_id, message.id, pinged, team=key)
    except Exception:
        try:
            await message.delete()
        except discord.HTTPException:
            LOGGER.warning("Untracked raid announcement could not be removed.")
        raise
    try:
        await message.add_reaction(store.ACK_EMOJI)
    except discord.HTTPException:
        LOGGER.warning("Ogre could not pre-add the ✅ reaction for Raid #%s", raid_id)
    return message.jump_url


async def refresh(bot, path, raid_id, guild_id):
    """Remove acknowledged mentions from the existing message, without pinging."""
    location = store.announcement(path, raid_id)
    if not location:
        return
    channel_id, message_id = location
    event = read_raid(path, raid_id)
    posts = store.team_posts(path, raid_id) or {None: message_id}
    withdrawn = store.is_retracted(path, raid_id)
    if event and (event.get("archived_at") or withdrawn):
        # Delete only Ogre's separate V1 confirmation + reaction message.
        # The original V2 sign-up panel is a separate, protected message ID.
        # Completed raids retain acknowledgement history; withdrawn ones
        # clear it only after deletion so selected members can be pinged anew.
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
            raise ValueError("Saved acknowledgement channel is outside this guild.")
        for post_id in posts.values():
            if post_id == event.get("panel_message_id"):
                raise ValueError("Cannot remove the sign-up panel.")
            try:
                message = await channel.fetch_message(post_id)
                if bot.user is None or message.author.id != bot.user.id:
                    raise ValueError("Saved acknowledgement is not authored by Ogre.")
                await message.delete()
            except discord.NotFound:
                continue
        if withdrawn and not event.get("archived_at"):
            store.clear_withdrawn(path, raid_id)
        else:
            store.mark_deleted(path, raid_id)
        return
    roster = read_public_roster(path, raid_id, include_identity=True)
    for key, post_id in posts.items():
        await _refresh_post(bot, path, raid_id, channel_id, post_id, event, roster, key)
    await asyncio.to_thread(raid_sheets_v3.sync_acknowledgements, path, raid_id)
    store.mark_refreshed(path, raid_id)


async def _refresh_post(bot, path, raid_id, channel_id, message_id, event, roster, key):
    entries = store.members(path, raid_id, key)
    waiting = [(member_id, name) for member_id, name, acked in entries
               if acked is None]
    content = store.render(raid_id, waiting, len(entries))
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    message = await channel.fetch_message(message_id)
    if message.content != content:
        # Keep the tag list current even when a roster edit fails. Discord
        # preserves the existing embeds when the edit omits that field.
        await message.edit(content=content, allowed_mentions=discord.AllowedMentions.none())

    selected = [
        (member_id, name, assignment, klass, role, spec)
        for name, assignment, klass, role, spec, member_id
        in roster if not key or assignment == key
    ]
    embeds = team_cards(
        event, selected, key, path=path,
        acknowledged_ids={member_id for member_id, _, acked in entries
                          if acked is not None},
    )
    # A first reaction can arrive before the public grid has been cached.
    # Only clear the previous grid when there are no recipients either.
    if ((embeds or not entries)
            and [e.to_dict() for e in message.embeds] != [e.to_dict() for e in embeds]):
        await message.edit(embeds=embeds, allowed_mentions=discord.AllowedMentions.none())


async def reaction(bot, path, payload, guild_id):
    if (payload.guild_id != guild_id or
            str(payload.emoji) not in (store.ACK_EMOJI, "✅") or
            (bot.user and payload.user_id == bot.user.id)):
        return False
    raid_id = store.acknowledge(
        path, payload.channel_id, payload.message_id, payload.user_id)
    if raid_id is None:
        return False
    try:
        await refresh(bot, path, raid_id, guild_id)
    except (discord.HTTPException, ValueError) as exc:
        # The SQL record is durable; the background sync will retry.
        LOGGER.warning("Raid #%s acknowledgement refresh delayed: %s", raid_id, exc)
    return True


async def retry_dirty(bot, path, guild_id):
    for raid_id in store.dirty_announcements(path):
        try:
            await refresh(bot, path, raid_id, guild_id)
        except (discord.HTTPException, ValueError) as exc:
            LOGGER.warning("Raid #%s acknowledgement retry delayed: %s", raid_id, exc)
