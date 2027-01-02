"""One active roster announcement or a set of Barrows team posts, with durable reaction acknowledgements.

Acknowledgement removes a mention from the outstanding list and adds a Sheet
tick beside the member's Discord name. It never changes sign-ups, roster
selection, attendance or the raid panel.
"""
from datetime import datetime, timezone

from cogs.raid_schedule import database

ACK_EMOJI = "<:check:1566948806535159808>"


def announcement(path, raid_id):
    with database(path) as con:
        return con.execute(
            "SELECT channel_id, message_id FROM raid_ack_announcements "
            "WHERE raid_id=?", (raid_id,)
        ).fetchone()


def team_posts(path, raid_id):
    with database(path) as con:
        return dict(con.execute(
            "SELECT team, message_id FROM raid_ack_team_posts WHERE raid_id=?", (raid_id,)
        ))


def members(path, raid_id, team=None):
    with database(path) as con:
        return con.execute(
            "SELECT discord_id, character, acknowledged_at "
            "FROM raid_ack_members WHERE raid_id=? AND (? IS NULL OR team=?) ORDER BY position",
            (raid_id, team, team)
        ).fetchall()


def pending(path, raid_id):
    return [(member_id, character) for member_id, character, acknowledged in
            members(path, raid_id) if acknowledged is None]


def record_announcement(path, raid_id, channel_id, message_id, selected, *, team=None):
    """Save one active post; withdrawing and deleting allows a fresh ping."""
    selected = [(str(discord_id), name) for discord_id, name in selected
                if str(discord_id).isdigit() and int(discord_id) > 0]
    # One signup per Discord member. Deduplicate defensively.
    selected = list({discord_id: (discord_id, name) for discord_id, name in selected}.values())
    if not selected:
        raise ValueError("No selected Discord members to announce.")
    with database(path) as con:
        active = con.execute(
            "SELECT channel_id, retracted_at, deleted_at FROM raid_ack_announcements "
            "WHERE raid_id=?", (raid_id,)).fetchone()
        if active:
            posted = dict(con.execute(
                "SELECT team, message_id FROM raid_ack_team_posts WHERE raid_id=?", (raid_id,)))
            if not team or not posted or team in posted or active != (channel_id, None, None):
                raise ValueError("Ogre already announced this roster.")
        else:
            con.execute(
                "INSERT INTO raid_ack_announcements "
                "(raid_id, channel_id, message_id, created_at) VALUES (?,?,?,?)",
                (raid_id, channel_id, message_id, datetime.now(timezone.utc).isoformat()),
            )
        if team:
            con.execute("INSERT INTO raid_ack_team_posts VALUES (?,?,?)",
                        (raid_id, team, message_id))
        con.executemany(
            "INSERT INTO raid_ack_members "
            "(raid_id, discord_id, character, position, team) VALUES (?,?,?,?,?)",
            [(raid_id, member_id, name[:80], i, team or "")
             for i, (member_id, name) in enumerate(selected)],
        )


def requires_ack(raid_id, assignment):
    """Raid 16 keeps optional Ony guests on the grid but off the nod list."""
    return not (str(raid_id) == "16" and assignment.strip().casefold() == "ony")


def reconcile_roster(con, raid_id, roster):
    """Keep the active post's recipients in the public roster transaction."""
    active = con.execute(
        "SELECT 1 FROM raid_ack_announcements a JOIN raids r USING (raid_id) "
        "WHERE raid_id=? AND r.roster_published=1 AND r.archived_at IS NULL "
        "AND a.retracted_at IS NULL AND a.deleted_at IS NULL", (raid_id,)
    ).fetchone()
    if not active:
        return
    # Guests appear in the grid but cannot react on behalf of a raid spot.
    teams = {r[0] for r in con.execute(
        "SELECT team FROM raid_ack_team_posts WHERE raid_id=?", (raid_id,))}
    desired = {}
    for name, assignment, _, _, _, member_id in roster:
        if not requires_ack(raid_id, assignment):
            continue
        if teams and assignment not in teams:
            continue
        if member_id.isdecimal() and int(member_id) > 0:
            desired[member_id] = (name[:80], assignment if teams else "")
    existing = con.execute(
        "SELECT discord_id, character, team FROM raid_ack_members "
        "WHERE raid_id=? ORDER BY position", (raid_id,)
    ).fetchall()
    if existing == [(uid, *value) for uid, value in desired.items()]:
        return
    con.executemany(
        "DELETE FROM raid_ack_members WHERE raid_id=? AND discord_id=?",
        [(raid_id, uid) for uid, _, _ in existing if uid not in desired],
    )
    # Never overwrite acknowledged_at for a retained Discord account.
    con.executemany(
        "INSERT INTO raid_ack_members (raid_id, discord_id, character, position, team) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(raid_id, discord_id) DO UPDATE SET "
        "character=excluded.character, position=excluded.position, team=excluded.team",
        [(raid_id, uid, name, i, team) for i, (uid, (name, team)) in enumerate(desired.items())],
    )
    con.execute("UPDATE raid_ack_announcements SET needs_refresh=1 WHERE raid_id=?",
                (raid_id,))


def acknowledge(path, channel_id, message_id, member_id):
    """Return raid_id when this is a NEW acknowledgement; otherwise None."""
    with database(path) as con:
        row = con.execute(
            "SELECT a.raid_id, a.retracted_at, r.archived_at, COALESCE(p.team,'') "
            "FROM raid_ack_announcements a "
            "JOIN raids r ON r.raid_id=a.raid_id "
            "LEFT JOIN raid_ack_team_posts p ON p.raid_id=a.raid_id "
            "WHERE a.channel_id=? AND COALESCE(p.message_id,a.message_id)=? AND a.deleted_at IS NULL",
            (channel_id, message_id),
        ).fetchone()
        if not row or row[1] or row[2]:
            return None
        raid_id = row[0]
        changed = con.execute(
            "UPDATE raid_ack_members SET acknowledged_at=? "
            "WHERE raid_id=? AND discord_id=? AND team=? AND acknowledged_at IS NULL",
            (datetime.now(timezone.utc).isoformat(), raid_id, str(member_id), row[3]),
        )
        if changed.rowcount != 1:
            return None
        con.execute("UPDATE raid_ack_announcements SET needs_refresh=1 "
                    "WHERE raid_id=?", (raid_id,))
        return raid_id


def retract(path, raid_id):
    """Withdraw an earlier one-time announcement, without clearing its history."""
    with database(path) as con:
        result = con.execute(
            "UPDATE raid_ack_announcements SET retracted_at=COALESCE(retracted_at, ?), "
            "needs_refresh=1 WHERE raid_id=? AND retracted_at IS NULL",
            (datetime.now(timezone.utc).isoformat(), raid_id),
        )
        return result.rowcount == 1


def clear_withdrawn(path, raid_id):
    """Clear a withdrawn reaction post only after Discord confirmed deletion.

    Keep historical attendance and roster data. Reset acknowledgement state
    so a freshly confirmed roster can ping selected members exactly once.
    """
    with database(path) as con:
        row = con.execute(
            "SELECT a.retracted_at, r.roster_published, r.archived_at "
            "FROM raid_ack_announcements a JOIN raids r ON r.raid_id=a.raid_id "
            "WHERE a.raid_id=?", (raid_id,),
        ).fetchone()
        if not row or not row[0] or row[1] or row[2]:
            return False
        con.execute("DELETE FROM raid_ack_members WHERE raid_id=?", (raid_id,))
        con.execute("DELETE FROM raid_ack_team_posts WHERE raid_id=?", (raid_id,))
        con.execute("DELETE FROM raid_ack_announcements WHERE raid_id=?", (raid_id,))
        return True


def is_retracted(path, raid_id):
    with database(path) as con:
        row = con.execute(
            "SELECT retracted_at FROM raid_ack_announcements WHERE raid_id=?",
            (raid_id,),
        ).fetchone()
    return bool(row and row[0])


def render_retracted(raid_id, panel_url=None):
    """Never include player mentions when withdrawing a published roster."""
    result = (
        f"**<Hyped> Raid #{raid_id} | Roster withdrawn**\n"
        "Ogre fixing raid team. Old roster not current. "
        "Sign-ups stay open. Check raid panel for updates. "
        "Ogre stop collecting nods on this message."
    )
    if panel_url:
        result += f"\n\n[View raid panel]({panel_url})"
    return result


def dirty_announcements(path):
    with database(path) as con:
        return [row[0] for row in con.execute(
            "SELECT raid_id FROM raid_ack_announcements WHERE needs_refresh=1"
        )]


def mark_refreshed(path, raid_id):
    with database(path) as con:
        con.execute("UPDATE raid_ack_announcements SET needs_refresh=0 "
                    "WHERE raid_id=?", (raid_id,))


def mark_deleted(path, raid_id):
    """Record completed-raid Discord cleanup without losing ack history."""
    with database(path) as con:
        con.execute(
            "UPDATE raid_ack_announcements SET deleted_at=COALESCE(deleted_at, ?), "
            "needs_refresh=0 WHERE raid_id=?",
            (datetime.now(timezone.utc).isoformat(), raid_id),
        )


def render(raid_id, awaiting, total, panel_url=None):
    """Keep acknowledgement prompts separate from T-15 leader invites.

    panel_url remains accepted for older callers; the linked V1 embed
    title already takes players to the original V2 signup message.
    """
    if not total:
        return "**No Discord members currently selected.**"
    intro = f"React below to confirm raid spot {ACK_EMOJI}"
    if awaiting:
        mentions = " ".join(f"<@{int(member_id)}>" for member_id, _ in awaiting)
        status = f"**Still need nod ({len(awaiting)}/{total}):** {mentions}"
    else:
        status = f"**All {total} acknowledged.** Ogre got nod from everyone!"
    result = intro + "\n\n" + status
    if len(result) > 2000:
        raise ValueError("Too many selected raiders for one Discord announcement.")
    return result
