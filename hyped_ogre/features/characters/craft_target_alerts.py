"""One-time announcements for newly learned recipes on Ogre's targeted list.

Use Blizzard known_recipes deltas only, never initial character imports.
Watch the public target selection and all explicitly requested recipes; queue events before
changing that selection so confirmation removes the recipe without losing
the announcement. All state is durable in Ogre's existing SQLite database.
"""
import sqlite3
import time
from contextlib import closing


SCHEMA = """
CREATE TABLE IF NOT EXISTS craft_target_watch (
    recipe_id INTEGER PRIMARY KEY,
    watched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS craft_target_alerts (
    character_id INTEGER NOT NULL,
    profession TEXT NOT NULL,
    recipe_id INTEGER NOT NULL,
    character_name TEXT NOT NULL,
    recipe_name TEXT NOT NULL,
    detected_at INTEGER NOT NULL,
    announced_at INTEGER,
    PRIMARY KEY(character_id, profession, recipe_id)
);
CREATE INDEX IF NOT EXISTS idx_craft_target_alerts_pending
    ON craft_target_alerts(announced_at, detected_at);
"""

# Same active/visible requirements as the public guild crafter directory.
VISIBLE = """(
    (c.roster_visible=1 AND COALESCE(h.hidden,0)=0)
    OR (m.active=1 AND NOT EXISTS (
        SELECT 1 FROM characters hidden_c
        JOIN character_board_overrides hidden_h
            ON hidden_h.character_id=hidden_c.character_id
        WHERE LOWER(hidden_c.name)=LOWER(m.name) AND hidden_h.hidden=1
    ))
)"""


def _connect(path):
    return sqlite3.connect(path, timeout=20)


def sync_targets(path, targeted, *, now=None, limit=5):
    """Queue newly learned watched recipes; then update the watch selection.

    A first scan establishes a baseline for curated targets. Explicit requests
    can recover verified discoveries after the request timestamp. An event is queued before a confirmed owner removes the target
    from the published list. Repeated scans cannot queue it twice.
    """
    stamp = int(time.time() if now is None else now)
    current = {
        ident for recipe in targeted
        for ident in recipe.get("recipe_ids", ())
        if type(ident) is int and ident > 0
    }
    with closing(_connect(path)) as con, con:
        con.executescript(SCHEMA)
        con.row_factory = sqlite3.Row
        results = con.execute(
            """
            SELECT d.character_id,d.profession,d.recipe_id,d.detected_at,
                   COALESCE(c.name,m.name) AS character_name,
                   r.name AS recipe_name
            FROM craft_discoveries d
            LEFT JOIN craft_target_watch w ON w.recipe_id=d.recipe_id
            JOIN craft_known k ON k.character_id=d.character_id
                AND k.profession=d.profession AND k.recipe_id=d.recipe_id
            JOIN craft_catalog r ON r.recipe_id=d.recipe_id
            LEFT JOIN characters c ON c.character_id=d.character_id
            LEFT JOIN character_board_overrides h
                ON h.character_id=c.character_id
            LEFT JOIN craft_guild_members m
                ON d.character_id=-m.blizzard_id
            WHERE (d.detected_at > w.watched_at OR EXISTS (
                SELECT 1 FROM craft_desires request
                LEFT JOIN craft_desire_links link ON link.request_id=request.request_id
                WHERE COALESCE(link.recipe_id,request.recipe_id)=d.recipe_id
                  AND request.requested_at <= d.detected_at
            )) AND """ + VISIBLE + """
            ORDER BY d.detected_at,d.character_id,d.recipe_id
            """
        ).fetchall()
        for row in results:
            if not row["character_name"]:
                continue
            # Blizzard often supplies a registered character from both
            # guild-roster and Discord-linked scans. One announcement/name.
            existing = con.execute(
                "SELECT 1 FROM craft_target_alerts "
                "WHERE LOWER(character_name)=LOWER(?) AND recipe_id=?",
                (row["character_name"], row["recipe_id"]),
            ).fetchone()
            if existing:
                continue
            con.execute(
                "INSERT OR IGNORE INTO craft_target_alerts "
                "(character_id,profession,recipe_id,character_name,recipe_name,"
                "detected_at) VALUES (?,?,?,?,?,?)",
                (row["character_id"],row["profession"],row["recipe_id"],
                 row["character_name"],row["recipe_name"],row["detected_at"]),
            )
        # Retain watches across normal refreshes, but stop watching recipes
        # that are no longer in the public selection. Explicit requests remain
        # eligible independently through their durable request records.
        if current:
            con.execute(
                "DELETE FROM craft_target_watch WHERE recipe_id NOT IN ("
                + ",".join("?" for _ in current) + ")",
                sorted(current),
            )
        else:
            con.execute("DELETE FROM craft_target_watch")
        con.executemany(
            "INSERT OR IGNORE INTO craft_target_watch VALUES (?,?)",
            ((ident,stamp) for ident in sorted(current)),
        )
        # Pending messages can survive a quota error or a Discord outage.
        # Do not announce anyone who is now hidden, inactive or lacks the
        # learned recipe in a current confirmed snapshot.
        pending = con.execute(
            """
            SELECT a.character_id,a.profession,a.recipe_id,
                   a.character_name,a.recipe_name,a.detected_at
            FROM craft_target_alerts a
            JOIN craft_known k ON k.character_id=a.character_id
                AND k.profession=a.profession AND k.recipe_id=a.recipe_id
            LEFT JOIN characters c ON c.character_id=a.character_id
            LEFT JOIN character_board_overrides h
                ON h.character_id=c.character_id
            LEFT JOIN craft_guild_members m
                ON a.character_id=-m.blizzard_id
            WHERE a.announced_at IS NULL AND """ + VISIBLE + """
            ORDER BY a.detected_at,a.recipe_id LIMIT ?
            """, (max(1,min(int(limit),10)),)
        ).fetchall()
        return [dict(row) for row in pending]


def mark_announced(path, *, character_id, profession, recipe_id,
                   announced_at=None):
    stamp = int(time.time() if announced_at is None else announced_at)
    with closing(_connect(path)) as con, con:
        return con.execute(
            "UPDATE craft_target_alerts SET announced_at=? "
            "WHERE character_id=? AND profession=? AND recipe_id=? "
            "AND announced_at IS NULL",
            (stamp, character_id, profession, recipe_id),
        ).rowcount == 1
