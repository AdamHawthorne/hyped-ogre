"""Shared Hyjal-only eligibility for Sheets and officer exports.

The first assessment uses all three completed Hyjal nights; later windows
use three of four. A demotion recommendation requires two successive
assessed windows below threshold. Nothing is changed in-game here.
"""
from contextlib import closing
from datetime import datetime
import sqlite3
from pathlib import Path

from .season import in_season, UK


def evaluate(raids, signups, absences, attendance):
    window = sorted(
        (r for r in raids if r.get("archived_at") and in_season(r["raid_at"])
         and any("hyjal" in (r.get(k) or "").casefold()
                 for k in ("instance_1", "instance_2", "instance_3"))),
        key=lambda r: (datetime.fromisoformat(r["raid_at"]).replace(tzinfo=UK)
                       if datetime.fromisoformat(r["raid_at"]).tzinfo is None
                       else datetime.fromisoformat(r["raid_at"]), r["raid_id"]),
    )[-5:]
    ids = [str(r["raid_id"]) for r in window]
    allowed = set(ids)
    absent = {(str(r["raid_id"]), str(r["discord_id"])) for r in absences}
    no_show = {(str(r["raid_id"]), str(r["discord_id"])) for r in attendance
               if r["status"] == "No-show"}
    credit = {}
    for r in signups:
        pair = str(r["raid_id"]), str(r["discord_id"])
        if (pair[0] in allowed and r["availability"] == "Available"
                and pair not in absent and pair not in no_show):
            credit.setdefault(pair[1], set()).add(pair[0])
    for r in attendance:
        rid, did = str(r["raid_id"]), str(r["discord_id"])
        if rid in allowed and r["status"] in ("Attended", "Late", "AFK"):
            credit.setdefault(did, set()).add(rid)
    return ids, credit


def assessment(ids, credit, discord_id):
    own = credit.get(str(discord_id), set())
    current = ids[-4:]
    count = len(own.intersection(current))
    if len(current) < 3:
        state = "unknown"
    elif count >= 3:
        state = "eligible"
    elif len(ids) < 4 or len(own.intersection(ids[:-1][-4:])) >= 3:
        state = "grace"
    else:
        state = "demote"
    return state, count, len(current)


def read(path):
    """Read a single consistent local DB snapshot, independently of Sheets."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as con:
        con.row_factory = sqlite3.Row
        con.execute("BEGIN")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"raids", "signups", "raid_absences", "attendance"} <= tables:
            return [], {}
        def rows(sql):
            return [dict(r) for r in con.execute(sql)]
        return evaluate(rows("SELECT * FROM raids"),
                        rows("SELECT raid_id,discord_id,availability FROM signups"),
                        rows("SELECT raid_id,discord_id FROM raid_absences"),
                        rows("SELECT raid_id,discord_id,status FROM attendance"))


def label(ids, credit, discord_id):
    state, count, total = assessment(ids, credit, discord_id)
    names = {"unknown": "Not assessed", "eligible": "Eligible",
             "grace": "Grace", "demote": "Demotion review"}
    return f"{count}/{total} · {names[state]}"
