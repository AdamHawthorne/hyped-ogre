"""Durable raid-change outbox, written within the signup transaction."""

import json
import sqlite3


def enqueue(con, raid_id, member_id, kind, note, created_at):
    con.execute("INSERT INTO raid_activity_events "
                "(raid_id,discord_id,kind,note,created_at) VALUES (?,?,?,?,?)",
                (raid_id, member_id, kind, note or "", created_at))


def pending(con):
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute(
        "SELECT * FROM raid_activity_events WHERE delivered_message_id IS NULL "
        "ORDER BY event_id LIMIT 20")]


def delivered(con, event_id, message_id):
    con.execute("UPDATE raid_activity_events SET delivered_message_id=? WHERE event_id=?",
                (message_id, event_id))


def summaries(con):
    """Current responses, including absence-only accounts and their main."""
    con.row_factory = sqlite3.Row
    raids = [dict(r) for r in con.execute(
        "SELECT raid_id,title,raid_at,panel_channel_id,panel_message_id "
        "FROM raids WHERE archived_at IS NULL ORDER BY raid_at,raid_id")]
    for raid in raids:
        raid["rows"] = [dict(r) for r in con.execute("""
            SELECT ids.discord_id,
                   COALESCE(c.name, (SELECT m.name FROM characters m
                       WHERE m.discord_id=ids.discord_id AND m.is_main=1
                       ORDER BY m.character_id LIMIT 1)) AS character_name,
                   CASE WHEN a.discord_id IS NOT NULL THEN 'Absent'
                        ELSE COALESCE(s.availability,'Absent') END AS status,
                   CASE WHEN a.discord_id IS NOT NULL THEN 0 ELSE COALESCE(s.show_on_discord, r.default_show_discord, 1) END AS visible,
                   COALESCE(c.class_name,'') AS class_name,
                   COALESCE(c.spec,'') AS spec,
                   COALESCE(c.role,'') AS role,
                   COALESCE(s.note,'') AS signup_note,
                   COALESCE(a.note,'') AS absence_note
            FROM (SELECT discord_id FROM signups WHERE raid_id=?
                  UNION SELECT discord_id FROM raid_absences WHERE raid_id=?) ids
            LEFT JOIN signups s ON s.raid_id=? AND s.discord_id=ids.discord_id
            LEFT JOIN raid_absences a ON a.raid_id=? AND a.discord_id=ids.discord_id
            JOIN raids r ON r.raid_id=?
            LEFT JOIN characters c ON c.character_id=s.character_id
            ORDER BY LOWER(COALESCE(character_name,'')),ids.discord_id
        """, (raid["raid_id"],)*5)]
    return raids


def summary_ids(con):
    con.execute("CREATE TABLE IF NOT EXISTS raid_summary_messages "
                "(raid_id INTEGER PRIMARY KEY,message_id INTEGER NOT NULL)")
    return dict(con.execute("SELECT raid_id,message_id FROM raid_summary_messages"))


def save_summary(con, raid_id, message_id):
    con.execute("INSERT INTO raid_summary_messages VALUES (?,?) "
                "ON CONFLICT(raid_id) DO UPDATE SET message_id=excluded.message_id",
                (raid_id,message_id))


def forget_summary(con, raid_id):
    con.execute("DELETE FROM raid_summary_messages WHERE raid_id=?", (raid_id,))

def summary_states(con):
    con.execute("CREATE TABLE IF NOT EXISTS raid_summary_state "
                "(raid_id INTEGER PRIMARY KEY, state TEXT NOT NULL)")
    return {ident: json.loads(state) for ident, state in
            con.execute("SELECT raid_id,state FROM raid_summary_state")}


def save_state(con, raid_id, state):
    con.execute("INSERT OR REPLACE INTO raid_summary_state VALUES (?,?)",
                (raid_id, json.dumps(state)))
