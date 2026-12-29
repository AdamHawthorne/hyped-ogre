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


def store(channel, *, message=None, score=None, manual=None):
    path = Path(os.environ.get("DB_PATH", "/data/bot.db")).with_name("patchwerk.db")
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS panels (channel INTEGER PRIMARY KEY, message INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS scores (
            channel INTEGER, rules TEXT, class TEXT, character TEXT, name TEXT, spec TEXT, dps REAL,
            PRIMARY KEY (channel, rules, class, character))""")
        if message is not None:
            db.execute("INSERT OR REPLACE INTO panels VALUES (?,?)", (channel, message))
        if score:
            klass, name, spec, dps = score
            if not math.isfinite(dps) or dps <= 0:
                raise ValueError("Invalid DPS")
            db.execute("""INSERT INTO scores VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(channel,rules,class,character) DO UPDATE SET
                        name=excluded.name,spec=excluded.spec,dps=excluded.dps
                        WHERE excluded.dps > scores.dps""",
                       (channel, RULES, klass, name.casefold(), name, spec, dps))
            if manual in ("quick", "top"):
                # Count successful submissions including reruns, even if their score didn't improve.
                db.execute("""CREATE TABLE IF NOT EXISTS sim_counts (
                    channel INTEGER, rules TEXT, mode TEXT, runs INTEGER,
                    PRIMARY KEY (channel,rules,mode))""")
                db.execute("""INSERT INTO sim_counts VALUES (?,?,?,1)
                            ON CONFLICT(channel,rules,mode) DO UPDATE SET runs=runs+1""",
                           (channel, RULES, manual))
        panel = db.execute("SELECT message FROM panels WHERE channel=?", (channel,)).fetchone()
        rows = db.execute("""SELECT class, name, spec, dps FROM scores
                          WHERE channel=? AND rules=? ORDER BY class, dps DESC, character""",
                          (channel, RULES)).fetchall()
        return (panel[0] if panel else None), rows


def extra_pages(channel, ids=None):
    """Remember only the additional board messages created by this cog."""
    path = Path(os.environ.get("DB_PATH", "/data/bot.db")).with_name("patchwerk.db")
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
    path = Path(os.environ.get("DB_PATH", "/data/bot.db")).with_name("patchwerk.db")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        count = db.execute("SELECT COUNT(*) FROM scores WHERE channel=? AND rules=?",
                           (channel, RULES)).fetchone()[0]
        counts = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sim_counts'").fetchone():
            counts = dict(db.execute("SELECT mode,runs FROM sim_counts WHERE channel=? AND rules=?",
                                     (channel, RULES)))
        return count, counts.get("quick", 0), counts.get("top", 0)
