"""Persistent Patchwerk records for separate Discord panels."""
from contextlib import closing
import math
import os
from pathlib import Path
import sqlite3
import unicodedata

from cogs.sim_local import RULES


def character_name(profile):
    name = unicodedata.normalize("NFC", " ".join(profile["name"].split()))
    if not (2 <= len(name) <= 32 and all(c.isalpha() or c in " '-’" for c in name)):
        raise ValueError("Invalid character name")
    return name


def board_path():
    return Path(os.environ.get("DB_PATH", "/data/bot.db")).with_name("patchwerk.db")


class ClaimedCharacter(ValueError):
    """Another member submitted this name and class in the same scoring period."""


def _members(db):
    # Old scores mix imports and manual entries without submitter IDs. They
    # remain in the scores table and cannot be claimed by guessing a name.
    db.execute("""CREATE TABLE IF NOT EXISTS member_scores (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        channel INTEGER NOT NULL, rules TEXT NOT NULL, submitter INTEGER NOT NULL,
        class TEXT NOT NULL, character TEXT NOT NULL, name TEXT NOT NULL,
        spec TEXT NOT NULL, dps REAL NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        UNIQUE(channel, rules, class, character))""")


def store(channel, *, message=None, score=None, manual=None, submitter=None):
    with closing(sqlite3.connect(board_path(), timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS panels (channel INTEGER PRIMARY KEY, message INTEGER)")
        _members(db)
        if message is not None:
            db.execute("INSERT OR REPLACE INTO panels VALUES (?,?)", (channel, message))
        if score is not None:
            klass, name, spec, dps = score
            if (type(submitter) is not int or submitter <= 0 or manual not in ("quick", "top")
                    or not math.isfinite(dps) or dps <= 0):
                raise ValueError("A manual score requires its submitting member")
            changed = db.execute("""INSERT INTO member_scores
                        (channel,rules,submitter,class,character,name,spec,dps) VALUES (?,?,?,?,?,?,?,?)
                        ON CONFLICT(channel,rules,class,character) DO UPDATE SET
                        name=excluded.name,spec=excluded.spec,dps=excluded.dps,revision=revision+1
                        WHERE excluded.submitter=member_scores.submitter AND excluded.dps > member_scores.dps""",
                        (channel,RULES,submitter,klass,name.casefold(),name,spec,dps))
            if not changed.rowcount and not db.execute(
                    """SELECT 1 FROM member_scores WHERE channel=? AND rules=? AND class=?
                       AND character=? AND submitter=?""",
                    (channel,RULES,klass,name.casefold(),submitter)).fetchone():
                raise ClaimedCharacter
            # Removing a board entry does not undo completed simulations.
            db.execute("""CREATE TABLE IF NOT EXISTS sim_counts (
                channel INTEGER, rules TEXT, mode TEXT, runs INTEGER,
                PRIMARY KEY (channel,rules,mode))""")
            db.execute("""INSERT INTO sim_counts VALUES (?,?,?,1)
                        ON CONFLICT(channel,rules,mode) DO UPDATE SET runs=runs+1""",
                       (channel, RULES, manual))
        panel = db.execute("SELECT message FROM panels WHERE channel=?", (channel,)).fetchone()
        rows = db.execute("""SELECT class, name, spec, dps FROM member_scores
                          WHERE channel=? AND rules=? ORDER BY class, dps DESC, character""",
                          (channel, RULES)).fetchall()
        return (panel[0] if panel else None), rows


def submissions(channel, submitter):
    with closing(sqlite3.connect(board_path(), timeout=2)) as db, db:
        _members(db)
        return db.execute("""SELECT id, revision, name, class, spec, dps FROM member_scores
            WHERE channel=? AND rules=? AND submitter=? ORDER BY character,class""",
            (channel,RULES,submitter)).fetchall()


def remove(channel, submitter, entry_id, revision):
    # Recheck ownership and the score version under the write lock. An old
    # menu cannot delete an improved score or a later resubmission.
    with closing(sqlite3.connect(board_path(), timeout=2)) as db, db:
        return db.execute("""DELETE FROM member_scores
            WHERE channel=? AND rules=? AND submitter=? AND id=? AND revision=?""",
            (channel,RULES,submitter,entry_id,revision)).rowcount == 1


def extra_pages(channel, ids=None):
    """Remember only the additional board messages created by this cog."""
    path = board_path()
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS continuations (
            channel INTEGER, page INTEGER, message INTEGER, PRIMARY KEY(channel,page))""")
        if ids is not None:
            db.execute("DELETE FROM continuations WHERE channel=?", (channel,))
            db.executemany("INSERT INTO continuations VALUES (?,?,?)",
                           [(channel, i, mid) for i, mid in enumerate(ids)])
        return [row[0] for row in db.execute(
            "SELECT message FROM continuations WHERE channel=? ORDER BY page", (channel,))]

def usage(channel):
    path = board_path()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        count = db.execute("SELECT COUNT(*) FROM member_scores WHERE channel=? AND rules=?",
                           (channel, RULES)).fetchone()[0]
        counts = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sim_counts'").fetchone():
            counts = dict(db.execute("SELECT mode,runs FROM sim_counts WHERE channel=? AND rules=?",
                                     (channel, RULES)))
        return count, counts.get("quick", 0), counts.get("top", 0)
