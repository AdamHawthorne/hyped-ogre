"""Guild verification queue shared by raid signup and Blizzard refresh."""


def initialise(con):
    con.execute("""CREATE TABLE IF NOT EXISTS guild_signup_checks (
        character_id INTEGER PRIMARY KEY, owner INTEGER NOT NULL, name TEXT NOT NULL
    )""")


def queue_signup(con, owner, cid):
    # The live extension installs this queue at startup. Standalone databases
    # without guild sync retain the original offline registration behaviour.
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                       "AND name='guild_signup_checks'").fetchone():
        return False
    con.execute("INSERT OR REPLACE INTO guild_signup_checks "
                "SELECT character_id,discord_id,name FROM characters "
                "WHERE character_id=? AND discord_id=?", (cid, owner))
    return True


def reconcile(con, cid, name, guild):
    from .mutations import promote_to_roster, remove_from_roster

    if not isinstance(guild, str):
        return
    if "discord_id" not in {r[1] for r in con.execute("PRAGMA table_info(characters)")}:
        return
    row = con.execute("SELECT discord_id FROM characters WHERE character_id=? AND name=?",
                      (cid, name)).fetchone()
    if not row:
        return
    owner = row[0]
    pending = con.execute("DELETE FROM guild_signup_checks WHERE character_id=? "
                          "AND owner=? AND name=?", (cid, owner, name)).rowcount
    if guild.strip().casefold() != "hyped":
        remove_from_roster(con, owner, cid)
    elif pending:
        promote_to_roster(con, owner, cid)
        con.execute(
            "UPDATE character_board_overrides SET hidden=0 WHERE hidden=1 "
            "AND character_id IN (SELECT character_id FROM characters "
            "WHERE discord_id=? AND is_main=1 AND roster_visible=1)", (owner,)
        )
