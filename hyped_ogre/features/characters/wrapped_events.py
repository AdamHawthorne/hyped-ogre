"""Bounded event processing for the annual WCL page. No raw events retained."""
import asyncio
from collections import Counter, OrderedDict
import math
import time

from .combat_consumes import EXPLOSIVES
from ..raids.logs import WCLReportError

COMEBACK, FLOOR, LAST, IMMORTAL, TAKEN, PYRO, INTERRUPT, DISPEL, RES, PANIC, HIT, SUPPORT, EDGE, HEAL, MANA = (
    "Resurrections received", "Seconds dead", "Last standing on wipes", "Deaths per 100 pulls",
    "Largest enemy hit taken", "Explosives used", "Interrupts", "Dispels", "Resurrections",
    "Low HP healthstones", "Largest hit", "Effective healing to other raiders", "Sub-5% HP survivals",
    "Largest effective heal", "Seconds below 5% mana",
)
AWARDS = (
    ("Back from the Dead", COMEBACK, "combat resurrections received"), ("Floor Inspector", FLOOR, "dead"),
    ("Last Man Standing", LAST, "wipes"), ("The Immortal", IMMORTAL, "deaths / 100 pulls"),
    ("The Punching Bag", TAKEN, "damage in one enemy hit"), ("The Pyromaniac", PYRO, "explosives"),
    ("Unpaid Intern", INTERRUPT, "interrupts"), ("Clean Freak", DISPEL, "dispels"),
    ("The Ambulance", RES, "resurrections"), ("Panic Button", PANIC, "stones below 20% HP"),
    ("Overcompensating", HIT, "damage in one hit"), ("Life Support", SUPPORT, "healing to other raiders"),
    ("Living on the Edge", EDGE, "pulls survived below 5% HP"),
    ("Miracle Worker", HEAL, "effective healing in one hit"), ("Mana Bankruptcy", MANA, "below 5% mana"),
)
# 10052, 10057 and 10058 are mana gems, not healthstones.
HEALTHSTONES = {6262, 6263, 5720, 5723, 11732}
CORE = "type in ('death','resurrect','interrupt','dispel') or (type = 'cast' and ability.id in (" + ",".join(
    map(str, sorted(EXPLOSIVES | HEALTHSTONES))) + "))"
DETAIL = "type in ('damage','heal','cast','resourcechange','death','resurrect')"
QUERY = """query WrappedEvents($code: String!, $ids: [Int], $left: Float!, $right: Float!, $filter: String!) {
 reportData { report(code: $code, allowUnlisted: false) {
   code events(dataType: All, fightIDs: $ids, startTime: $left, endTime: $right,
     includeResources: true, filterExpression: $filter, limit: 8000) { data nextPageTimestamp }
 } }
}"""
# Only affirmative, player-initiated actions. A trap tick, pet attack,
# projectile impact or passive proc can continue after a real death.
HUNTER_ACTIONS = frozenset({
    "aimed shot", "arcane shot", "multi-shot", "serpent sting", "scorpid sting",
    "viper sting", "concussive shot", "distracting shot", "hunter's mark",
    "raptor strike", "wing clip", "mongoose bite", "volley", "explosive trap",
    "immolation trap", "frost trap", "freezing trap", "rapid fire", "scatter shot",
    "tranquilizing shot", "wyvern sting", "mend pet", "intimidation", "bestial wrath",
})
_CACHE = OrderedDict()


def number(x):
    return type(x) in (float, int) and math.isfinite(x) and x >= 0


class Pull:
    def __init__(self, fight, players, hunters=frozenset(), actions=frozenset()):
        self.hunters = hunters
        self.actions = actions
        self.suspect = set()
        self.fight = fight
        self.rows = {a: Counter() for a in players.intersection(fight["friendlyPlayers"])}
        self.dead = {}
        self.last = None
        self.hp = {}
        self.mana = {}
        self.close = set()
        self.seen = set()

    def resources(self, actor, info, stamp):
        if actor not in self.rows or not isinstance(info, dict) or actor in self.dead:
            return
        hp, cap = info.get("hitPoints"), info.get("maxHitPoints")
        if number(hp) and number(cap) and cap and hp <= cap:
            self.hp[actor] = (stamp, hp / cap)
            if 0 < hp < cap * .05:
                self.close.add(actor)
        for power in info.get("classResources") or ():
            if power.get("type") != 0:
                continue
            value, limit = power.get("amount"), power.get("max")
            if number(value) and number(limit) and limit:
                low = value < limit * .05
                then, was_low = self.mana.get(actor, (stamp, False))
                if low and was_low and 0 < stamp - then <= 10000:
                    self.rows[actor][MANA] += stamp - then
                self.mana[actor] = (stamp, low)

    def add(self, e):
        t, kind = e["timestamp"], e["type"]
        src, dst, spell = e.get("sourceID"), e.get("targetID"), e.get("abilityGameID")
        rows = self.rows
        if kind in ("death", "resurrect", "interrupt", "dispel", "cast"):
            if kind != "cast" or spell in HEALTHSTONES | EXPLOSIVES:
                key = (t, kind, src, None if kind == "cast" else dst, spell, e.get("extraAbilityGameID"))
                if key in self.seen:
                    return
                self.seen.add(key)
        if kind == "death" and dst in self.hunters:
            if any(e.get(flag) is True for flag in ("feignDeath", "isFeignDeath", "feign", "fake")):
                return
            if dst in self.dead:
                # A second death with no intervening action is ambiguous.
                self.suspect.discard(dst)
            else:
                self.suspect.add(dst)
        if (kind == "cast" and src in self.suspect and src in self.dead
                and spell in self.actions and t - self.dead[src] >= 500):
            # A successful manual hunter cast before a resurrection contradicts
            # an open death. Undo only that interval, preserving prior real deaths.
            self.dead.pop(src)
            self.suspect.discard(src)
            rows[src]["deaths"] -= 1
            self.last = None
        if kind == "death" and dst in rows and dst not in self.dead:
            self.dead[dst] = t
            self.hp.pop(dst, None)
            self.mana.pop(dst, None)
            rows[dst]["deaths"] += 1
            if len(self.dead) == len(rows):
                self.last = dst if sum(x == t for x in self.dead.values()) == 1 else None
        if kind == "resurrect" and dst in rows:
            self.suspect.discard(dst)
            if dst in self.dead:
                rows[dst][FLOOR] += t - self.dead.pop(dst)
            if src in rows and src != dst:
                rows[src][RES] += 1
                if self.fight["startTime"] <= t < self.fight["endTime"]:
                    rows[dst][COMEBACK] += 1
        amount = e.get("amount")
        if (kind == "damage" and dst in rows and src not in rows and src is not None
                and e.get("sourceIsFriendly") is False and number(amount)):
            rows[dst][TAKEN] = max(rows[dst][TAKEN], amount)
        if src in rows:
            row = rows[src]
            if kind in ("interrupt", "dispel"):
                row[INTERRUPT if kind == "interrupt" else DISPEL] += 1
            if kind == "cast" and spell in EXPLOSIVES:
                row[PYRO] += 1
            if kind == "damage" and number(amount) and dst not in rows and e.get("targetIsFriendly") is False:
                row[HIT] = max(row[HIT], amount)
            if kind == "heal" and number(amount) and dst in rows:
                row[HEAL] = max(row[HEAL], amount)
                if src != dst:
                    row[SUPPORT] += amount
        self.resources(src, e.get("sourceResources"), t)
        self.resources(dst, e.get("targetResources"), t)
        actor = {1: src, 2: dst}.get(e.get("resourceActor"))
        self.resources(actor, e, t)
        if kind == "cast" and spell in HEALTHSTONES and src in self.hp:
            when, fraction = self.hp[src]
            if 0 <= t - when <= 1000 and 0 < fraction < .2:
                rows[src][PANIC] += 1

    def finish(self):
        for actor, stamp in self.dead.items():
            self.rows[actor][FLOOR] += self.fight["endTime"] - stamp
        for actor in self.close:
            if not self.rows[actor]["deaths"]:
                self.rows[actor][EDGE] += 1
        if not self.fight["kill"] and len(self.rows) > 1 and self.dead:
            alive = self.rows.keys() - self.dead.keys()
            last = next(iter(alive)) if len(alive) == 1 else None if alive else self.last
            if last is not None:
                self.rows[last][LAST] += 1
        return self.rows


async def stream(report, fights, query, detailed):
    players = {a["id"] for a in report["masterData"]["actors"] if a.get("type") == "Player"}
    key = (report["code"], report["startTime"], report["endTime"], detailed,
           tuple((f["id"], f["startTime"], f["endTime"]) for f in fights))
    if key in _CACHE and time.monotonic() - _CACHE[key][0] < 1800:
        return _CACHE[key][1]
    master = report["masterData"]
    hunters = {a["id"] for a in master["actors"] if a["id"] in players
               and str(a.get("subType", "")).casefold() == "hunter"}
    actions = {a["gameID"] for a in master.get("abilities") or ()
               if type(a.get("gameID")) is int and str(a.get("name", "")).casefold() in HUNTER_ACTIONS}
    expression = DETAIL if detailed else CORE
    if not detailed and hunters and actions:
        expression += " or (type = 'cast' and ability.id in (" + ",".join(map(str, sorted(actions))) + "))"
    pulls = [Pull(f, players, hunters, actions) for f in fights]
    left, right = fights[0]["startTime"], fights[-1]["endTime"]
    pos = 0
    for _ in range(160 if detailed else 10):
        data = await query(QUERY if detailed else QUERY.replace("includeResources: true,", ""), dict(code=report["code"], ids=[f["id"] for f in fights],
                                       left=left, right=right, filter=expression))
        source = data.get("report") or {}
        page = source.get("events") or {}
        if source.get("code") != report["code"] or not isinstance(page.get("data"), list):
            raise WCLReportError("Missing event page")
        for event in page["data"]:
            t = event["timestamp"]
            while pos < len(pulls) and fights[pos]["endTime"] < t:
                pos += 1
            if pos < len(pulls) and fights[pos]["startTime"] <= t:
                pulls[pos].add(event)
        cursor = page["nextPageTimestamp"]
        if cursor is None:
            result = [p.finish() for p in pulls]
            if len(_CACHE) >= 48:
                _CACHE.popitem(last=False)
            _CACHE[key] = (time.monotonic(), result)
            return result
        if not number(cursor) or not left < cursor <= right:
            raise WCLReportError("Invalid cursor")
        left = cursor
        del page, source, data
        await asyncio.sleep(0)
    raise WCLReportError("Event budget reached")


def totals(samples):
    result = {}
    for name, attempts in samples.items():
        counts = Counter()
        for row in attempts:
            counts.update(row)
        score = {metric: counts[metric] for _, metric, _ in AWARDS if counts[metric]}
        for metric in (HIT, HEAL, TAKEN):
            if metric in score:
                score[metric] = max(row[metric] for row in attempts)
        for metric in (MANA, FLOOR):
            if metric in score:
                score[metric] = round(score[metric] / 1000, 3)
        if len(attempts) >= 10:
            score[IMMORTAL] = round(100 * counts["deaths"] / len(attempts), 6)
        result[name] = score
    return result
