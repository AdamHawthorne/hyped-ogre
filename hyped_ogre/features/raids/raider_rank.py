"""Hyjal attendance informs leadership decisions. Only decisions grant Raider."""
from dataclasses import dataclass, field
from contextlib import closing
from datetime import datetime
import sqlite3
from pathlib import Path

from .season import in_season, UK


def recent(raids):
    window = sorted(
        (r for r in raids if r.get("archived_at") and in_season(r["raid_at"])
         and any("hyjal" in (r.get(k) or "").casefold()
                 for k in ("instance_1", "instance_2", "instance_3"))),
        key=lambda r: (datetime.fromisoformat(r["raid_at"]).replace(tzinfo=UK)
                       if datetime.fromisoformat(r["raid_at"]).tzinfo is None
                       else datetime.fromisoformat(r["raid_at"]), r["raid_id"]),
    )[-5:]
    return window


def _legacy(raids, signups, absences, attendance):
    """Reproduce the old labels exactly once, never to qualify new Raiders."""
    ids = [str(r["raid_id"]) for r in recent(raids)]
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


def initialise(con):
    """Run in the existing signup schema transaction, including on legacy DBs."""
    if "selection" not in {r[1] for r in con.execute("PRAGMA table_info(attendance)")}:
        con.execute("ALTER TABLE attendance ADD COLUMN selection TEXT")
    con.execute("""CREATE TABLE IF NOT EXISTS raider_decisions (
        id INTEGER PRIMARY KEY, discord_id INTEGER NOT NULL, actor INTEGER,
        action TEXT NOT NULL CHECK(action IN ('legacy','promote','keep','remove','hold')),
        raids TEXT NOT NULL, recorded_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    con.execute("""CREATE TABLE IF NOT EXISTS raider_panel (
        id INTEGER PRIMARY KEY CHECK(id=1), message_id INTEGER)""")
    if not con.execute("INSERT OR IGNORE INTO raider_panel(id) VALUES(1)").rowcount:
        return

    def rows(table):
        cur = con.execute(f"SELECT * FROM {table}")
        return [dict(zip((c[0] for c in cur.description), r)) for r in cur]
    ids, credit = _legacy(rows("raids"), rows("signups"), rows("raid_absences"), rows("attendance"))
    registered = {str(r[0]) for r in con.execute("SELECT DISTINCT discord_id FROM characters")}
    con.executemany("INSERT INTO raider_decisions(discord_id,action,raids) VALUES(?,'legacy',?)",
                    [(did, ",".join(ids[-4:])) for did in registered
                     if assessment(ids, credit, did)[0] == "eligible"])


@dataclass
class Review:
    raids: list = field(default_factory=list)
    names: dict = field(default_factory=dict)
    credit: dict = field(default_factory=dict)
    bench: set = field(default_factory=set)
    decisions: dict = field(default_factory=dict)
    message_id: int | None = None

    @property
    def ids(self):
        return [str(r["raid_id"]) for r in self.raids]

    @property
    def window(self):
        return ",".join(self.ids[-3:])

    def active(self, did):
        decision = self.decisions.get(str(did))
        return bool(decision and decision["action"] in ("legacy", "keep", "promote"))

    def history(self, did):
        did = str(did)
        return tuple("Bench" if (rid, did) in self.bench else
                     "Played" if rid in self.credit.get(did, ()) else "No credit"
                     for rid in self.ids[-3:])

    def group(self, did):
        did = str(did)
        if self.active(did):
            return "raiders"
        if len(self.ids) < 3 or "No credit" in self.history(did):
            return None
        decision = self.decisions.get(did)
        if decision and decision["raids"] == self.window:
            return "held"
        return "candidates"

    def label(self, did):
        attended = sum(x != "No credit" for x in self.history(did))
        group = self.group(did)
        status = {"raiders": "Raider", "candidates": "Review", "held": "Held",
                  None: "Member"}[group]
        return f"{attended}/{min(len(self.raids), 3)} · {status}"

    def export(self, did):
        # HGT v4 requires eligible iff count >= 3. Withhold unapproved facts
        # rather than fabricate a count or suggest a promotion/demotion.
        facts = assessment(self.ids, self.credit, did)
        if self.decisions.get(str(did), {}).get("action") in ("keep", "promote") and facts[0] == "eligible":
            return facts
        return "unknown", 0, 0

    def version(self, did):
        return (self.window, self.history(did), self.decisions.get(str(did), {}).get("id"),
                self.names.get(str(did)))


def snapshot(con):
    con.row_factory = sqlite3.Row
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "raider_panel" not in tables:
        return Review()
    state = Review(recent([dict(r) for r in con.execute("SELECT * FROM raids")]))
    state.message_id = con.execute("SELECT message_id FROM raider_panel WHERE id=1").fetchone()[0]
    for did, name in con.execute("SELECT discord_id,name FROM characters ORDER BY is_main DESC, character_id"):
        state.names.setdefault(str(did), name)
    for row in con.execute("SELECT * FROM raider_decisions WHERE id IN "
                           "(SELECT MAX(id) FROM raider_decisions GROUP BY discord_id)"):
        state.decisions[str(row["discord_id"])] = dict(row)
    if not state.raids:
        return state
    # On mixed nights an Ony-only assignment cannot count towards Hyjal.
    mixed = {str(r["raid_id"]) for r in state.raids
             if any(v and "hyjal" not in v.casefold() for v in
                    (r.get("instance_1"), r.get("instance_2"), r.get("instance_3")))}
    ids = state.ids
    fields = ",".join("?" for _ in ids)
    assignments = {}
    for table in ("raid_confirmed_roster", "raid_public_roster"):
        if table in tables:
            for rid, did, assignment in con.execute(
                    f"SELECT raid_id,discord_id,assignment FROM {table} WHERE discord_id IS NOT NULL "
                    f"AND raid_id IN ({fields})", ids):
                assignments[str(rid), str(did)] = (assignment or "").casefold()
    for rid, did, selection in con.execute(
            "SELECT a.raid_id,a.discord_id,a.selection FROM attendance a "
            "LEFT JOIN raid_absences b ON b.raid_id=a.raid_id AND b.discord_id=a.discord_id "
            "WHERE a.status IN ('Attended','Late') AND b.discord_id IS NULL "
            f"AND a.raid_id IN ({fields})", ids):
        rid, did = str(rid), str(did)
        if selection == "Bench":
            state.bench.add((rid, did))
        elif selection != "Selected" or (rid in mixed and "hyjal" not in assignments.get((rid, did), "")):
            continue
        state.credit.setdefault(did, set()).add(rid)
    return state


def read(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as con:
        con.execute("BEGIN")
        return snapshot(con)


def decide(path, did, actor, action, expected):
    """Recheck the exact officer preview under a write lock, then append once."""
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True, timeout=3)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        state = snapshot(con)
        if not state.names.get(did) or state.version(did) != expected:
            raise ValueError("The player, attendance or decision changed. Reopen the review.")
        group = state.group(did)
        allowed = {"raiders": ("keep", "remove"), "candidates": ("promote", "hold"),
                   "held": ("promote",)}
        if action not in allowed.get(group, ()):
            raise ValueError("This action is no longer available.")
        con.execute("INSERT INTO raider_decisions(discord_id,actor,action,raids) VALUES(?,?,?,?)",
                    (did, actor, action, state.window))
