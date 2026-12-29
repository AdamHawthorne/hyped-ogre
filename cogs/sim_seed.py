"""Dormant Raider import. Imported results are isolated from the member leaderboard."""
import asyncio
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3

from cogs import sim_board, sim_local
from hyped_ogre.features.raids import raider_rank


def raiders():
    """Use the Characters board's approved rank, visibility and newest WSE per main."""
    path = Path(os.getenv("RAID_DB_PATH", "/data/raid_signup.db"))
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        db.execute("BEGIN")
        ranks = raider_rank.snapshot(db)
        rows = db.execute("""
            SELECT c.discord_id, c.character_id, c.name, c.class_name, c.role, g.export_id, g.raw_text
            FROM characters c
            LEFT JOIN character_board_overrides b ON b.character_id=c.character_id
            LEFT JOIN gear_exports g ON g.export_id=(
                SELECT MAX(export_id) FROM gear_exports
                WHERE character_id=c.character_id AND format='wowsims_json')
            WHERE c.is_main=1 AND c.roster_visible=1 AND COALESCE(b.hidden,0)=0
            ORDER BY c.character_id""")
        return [dict(r) for r in rows if ranks.active(r["discord_id"])]


def prepare(row):
    profile = json.loads(row["raw_text"])
    name = sim_board.character_name({"name":row["name"]})
    exported = " ".join(profile["name"].split()).casefold()
    if exported not in (name.casefold(), name.split()[0].casefold()):
        raise ValueError("Mismatched character")
    klass, spec, _ = sim_local.identity(profile)
    if sim_local.normal(klass) != sim_local.normal(row["class_name"]):
        raise ValueError("Mismatched class")
    return (klass, name, spec), sim_local.request(profile)


def skipped_details(state, row):
    # Roster role and exported spec are independent. Never infer a healer
    # from class alone or assume malformed JSON was a healing build.
    if not row:
        return
    if sim_local.normal(row.get("role")) in {"heal", "healer", "healing", "healers"}:
        state["roster_healers"] = state.get("roster_healers", 0) + 1
    try:
        profile = json.loads(row["raw_text"])
        klass = sim_local.normal(profile["class"])
        spec = sim_local.normal(profile["spec"])
    except (ValueError, TypeError, KeyError, RecursionError):
        return
    healing = {"priest":{"holy","discipline","disc"}, "paladin":{"holy"},
               "shaman":{"restoration","resto"}, "druid":{"restoration","resto"}}
    if spec in healing.get(klass, set()):
        state["healing_specs"] = state.get("healing_specs", 0) + 1


def archive(channel, score):
    klass, name, spec, dps = score
    with closing(sqlite3.connect(sim_board.board_path(), timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS scores (
            channel INTEGER, rules TEXT, class TEXT, character TEXT, name TEXT, spec TEXT, dps REAL,
            PRIMARY KEY (channel, rules, class, character))""")
        db.execute("""INSERT INTO scores VALUES (?,?,?,?,?,?,?)
                      ON CONFLICT(channel,rules,class,character) DO UPDATE SET
                      name=excluded.name,spec=excluded.spec,dps=excluded.dps WHERE excluded.dps > scores.dps""",
                   (channel, sim_local.RULES, klass, name.casefold(), name, spec, dps))


def checkpoint(channel, state=None):
    # No exported gear is copied to the sim database. Save only source IDs
    # and aggregate progress, so a reconnect never starts a fresh import.
    with closing(sqlite3.connect(sim_board.board_path(), timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS raider_seed (channel INTEGER PRIMARY KEY, state TEXT NOT NULL)")
        if state is None:
            row = db.execute("SELECT state FROM raider_seed WHERE channel=?", (channel,)).fetchone()
            if row:
                saved = json.loads(row[0])
                # Pre-elixir checkpoints have no rules key. Never reuse old
                # completion markers when the leaderboard starts a new model.
                if saved.get("rules") == sim_local.RULES:
                    return saved
            rows = raiders()
            pending = [[r["character_id"], r["export_id"]] for r in rows if r["export_id"]]
            state = dict(rules=sim_local.RULES, pending=pending, total=len(rows), missing=len(rows)-len(pending),
                         skipped=0, scored=0, failed=0, complete=False)
        db.execute("INSERT OR REPLACE INTO raider_seed VALUES (?,?)", (channel, json.dumps(state)))
        return state


def current(key):
    return next((r for r in raiders() if [r["character_id"], r["export_id"]] == key), None)


async def populate(channel, busy, refresh, *, pause=1):
    state = await asyncio.to_thread(checkpoint, channel)
    if state["complete"]:
        return
    while state["pending"]:
        key = state["pending"][0]
        row = await asyncio.to_thread(current, key)
        try:
            labels, payload = prepare(row)
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError, IndexError):
            status = "skipped"
        else:
            status = "failed"
            try:
                async with busy:
                    result = await sim_local.run(payload)
                dps = result.get("dps")
                if dps is not None and math.isfinite(dps) and dps > 0:
                    # Recheck rank, source and visibility after the potentially slow sim.
                    if await asyncio.to_thread(current, key) == row:
                        await asyncio.to_thread(archive, channel, (*labels, dps))
                        status = "scored"
                        if stats := result.get("resources"):
                            state["peak"] = max(state.get("peak", 0), stats["peak"])
                            state["available"] = min(state.get("available", stats["available"]), stats["available"])
                            state["ms"] = state.get("ms", 0) + stats["ms"]
                    else:
                        status = "skipped"
            except (TimeoutError, OSError, TypeError, ValueError):
                pass
            await asyncio.sleep(pause)
        if status == "skipped":
            skipped_details(state, row)
        state[status] += 1
        state["pending"].pop(0)
        await asyncio.to_thread(checkpoint, channel, state)
    # Don't mark the job complete until Discord accepted the updated board.
    await refresh(channel)
    state["complete"] = True
    await asyncio.to_thread(checkpoint, channel, state)
