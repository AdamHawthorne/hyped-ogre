"""EU Forever PvP Horde. Each feed advances independently, atomically."""

import itertools
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from email.utils import parsedate_to_datetime

import ijson

# Known guild staples for cold starts and missing Blizzard item records.
STAPLES = {
    1168: "Skullflame Shield",
    13468: "Black Lotus",
    13467: "Icecap",
    13463: "Dreamfoil",
    13465: "Mountain Silversage",
    13466: "Plaguebloom",
    13464: "Golden Sansam",
    8838: "Sungrass",
    8846: "Gromsblood",
    13512: "Flask of Supreme Power",
    13510: "Flask of the Titans",
    13511: "Flask of Distilled Wisdom",
    13454: "Greater Arcane Elixir",
    13444: "Major Mana Potion",
    13446: "Major Healing Potion",
    13457: "Greater Fire Protection Potion",
    13458: "Greater Nature Protection Potion",
    13459: "Greater Shadow Protection Potion",
    13456: "Greater Frost Protection Potion",
    13452: "Elixir of the Mongoose",
    13442: "Mighty Rage Potion",
    13455: "Greater Stoneshield Potion",
    12360: "Arcanite Bar",
    12363: "Arcane Crystal",
    14342: "Mooncloth",
    16203: "Greater Eternal Essence",
    16204: "Illusion Dust",
    14344: "Large Brilliant Shard",
    18253: "Major Rejuvenation Potion",
}
# Relative bounds in seconds. Unknown values provide no expiry evidence.
DURATIONS = {
    "SHORT": (1, 0, 1800),
    "MEDIUM": (2, 1800, 7200),
    "LONG": (3, 7200, 43200),
    "VERY_LONG": (4, 43200, None),
}
DAY = 86400
MAX_INTERVAL = 5400


@contextmanager
def db(path):
    with closing(sqlite3.connect(path, timeout=10)) as con:
        con.execute("pragma secure_delete=on")
        con.execute("pragma cache_size=-2048")
        con.execute("pragma temp_store=file")
        with con:
            yield con


def maintain(path, house):
    with db(path) as c:
        c.executescript("""
        create table if not exists identity(h integer primary key);
        create table if not exists flows(t int,item int,f text,sales int,cancel int,expiry int,primary key(t,item,f)) without rowid;
        create index if not exists flow_item on flows(item,t);
        create table if not exists timers(f text,id int,bucket int,earliest int,latest int,primary key(f,id)) without rowid;
        create table if not exists timer_counts(t int,f text,bucket int,listings int,units int,primary key(t,f,bucket)) without rowid;
        create table if not exists samples(f text,t int,primary key(f,t)) without rowid;
        create table if not exists feed(f text primary key, modified text, stamp int, checked int, previous int);
        create table if not exists live(f text,id integer,item integer,q integer,p real,primary key(f,id)) without rowid;
        create index if not exists quotes on live(item,p);
        create table if not exists history(item int,t int,f text,p real,q int,added int,removed int,primary key(item,t,f)) without rowid;
        create index if not exists expiry on history(t);
        create table if not exists price_originals(
            message integer primary key,expires integer not null,retry integer not null default 0);
        create table if not exists price_replies(
            message integer primary key,item integer,expires integer not null,
            revision text,retry integer not null default 0);
        create table if not exists price_requests(t integer,item integer,n integer,primary key(t,item)) without rowid;
        create table if not exists report_settings(k text primary key,v);
        create table if not exists price_channel(slot integer primary key,channel integer);
        create table if not exists wowhead_attempts(item integer primary key, attempted int);
        create table if not exists names(item integer primary key,name text,updated int);
        """)
        if c.execute("select h from identity").fetchone() not in (None, (house,)):
            raise ValueError("House changed")
        c.execute("insert or ignore into identity values(?)", (house,))
        cutoff = int(time.time()) - 30 * DAY + 600
        c.execute(
            "delete from timers where f in(select f from feed where stamp<=?)",
            (cutoff,),
        )
        c.execute("delete from timer_counts where t<=?", (cutoff,))
        c.execute("delete from flows where t<=?", (cutoff,))
        c.execute("delete from samples where t<=?", (cutoff,))
        c.execute("delete from history where t<=?", (cutoff,))
        c.execute(
            "delete from price_requests where t<=?", (int(time.time()) - 7 * DAY,)
        )
        c.execute("delete from names where name is null and updated<=?", (cutoff,))
        c.execute(
            "delete from wowhead_attempts where attempted<=?", (int(time.time()) - DAY,)
        )
        c.execute(
            "delete from live where f in(select f from feed where stamp<=?)", (cutoff,)
        )
        c.execute("delete from feed where stamp<=?", (cutoff,))


def state(path):
    with db(path) as c:
        return {
            f: (m, t, k, prev) for f, m, t, k, prev in c.execute("select * from feed")
        }


def checked(path, f):
    with db(path) as c:
        c.execute("update feed set checked=? where f=?", (int(time.time()), f))


def positive(x):
    if type(x) is not int or x <= 0:
        raise ValueError("Invalid listing")
    return x


def ingest(path, house, f, modified, file):
    now = int(time.time())
    stamp = int(parsedate_to_datetime(modified).timestamp())
    if not now - 30 * DAY + 600 < stamp <= now + 300:
        raise ValueError("Invalid date")
    # Inspect metadata without building a Python list of all auctions.
    meta = {}
    for key, event, val in ijson.parse(file):
        if key in (
            "id",
            "name",
            "name.en_US",
            "name.en_GB",
            "ruleset.href",
            "auctions",
        ) and event in ("string", "number", "start_array"):
            meta[key] = val
    if (
        "auctions" not in meta
        or meta.get("id", house) != house
        or "/ruleset/1"
        != meta.get("ruleset.href", "/ruleset/1").split("?")[0].rstrip("/")[-10:]
    ):
        raise ValueError("Unexpected feed")
    if f == "items" and (
        meta.get("id") != house
        or not any(
            "horde" in str(v).lower() for k, v in meta.items() if k.startswith("name")
        )
    ):
        raise ValueError("Unexpected faction")
    file.seek(0)
    with db(path) as c:
        old = c.execute("select stamp from feed where f=?", (f,)).fetchone()
        if old and stamp < old[0]:
            raise ValueError("Older feed")
        if old and stamp == old[0]:
            c.execute("update feed set checked=? where f=?", (now, f))
            return
        c.execute(
            "create temp table fresh(id integer primary key,item int,q int,p real,bucket int,lo int,hi int)"
        )

        def rows():
            for a in ijson.items(file, "auctions.item"):
                q = positive(a["quantity"])
                p = a.get("unit_price")
                if p is not None:
                    p = positive(p)
                elif a.get("buyout"):
                    p = positive(a["buyout"]) / q
                bucket, lo, hi = DURATIONS.get(str(a.get("time_left")), (0, None, None))
                yield (
                    positive(a["id"]),
                    positive(a["item"]["id"]),
                    q,
                    p,
                    bucket,
                    stamp + lo if lo is not None else None,
                    stamp + hi if hi is not None else None,
                )

        c.executemany("insert into fresh values(?,?,?,?,?,?,?)", rows())
        # Comparing across missed hours misrepresents turnover.
        comparable = bool(old and stamp - old[0] <= MAX_INTERVAL)
        c.execute("insert into samples values(?,?)", (f, stamp))
        c.execute(
            """
        insert into history
        select item,?, ?,min(p),sum(q),case when ? then sum(inc) end,case when ? then sum(outgoing) end
        from (
          select n.item,n.p,n.q,max(n.q-coalesce(o.q,0),0) inc,0 outgoing
          from fresh n left join live o on o.f=? and o.id=n.id and o.item=n.item
          union all
          select o.item,null,0,0,max(o.q-coalesce(n.q,0),0)
          from live o left join fresh n on n.id=o.id and n.item=o.item where o.f=?
        ) group by item
        """,
            (stamp, f, comparable, comparable, f, f),
        )
        if comparable:
            classify(c, f, stamp)
        # Only current IDs need individual timers. Retain compact per-feed
        # counts for historical coverage without archiving millions of rows.
        c.execute(
            "insert into timer_counts select ?,?,bucket,count(*),sum(q) from fresh group by bucket",
            (stamp, f),
        )
        if comparable:
            c.execute(
                """
                update fresh as n set lo=max(n.lo,o.earliest),
                  hi=case when n.hi is null then o.latest when o.latest is null then n.hi else min(n.hi,o.latest) end
                from timers o join live l on l.f=o.f and l.id=o.id
                where o.f=? and n.id=o.id and n.item=l.item and n.bucket>0 and o.bucket>0
                  and (o.latest is null or n.lo<o.latest) and (n.hi is null or o.earliest<n.hi)
            """,
                (f,),
            )
        c.execute("delete from timers where f=?", (f,))
        c.execute("insert into timers select ?,id,bucket,lo,hi from fresh", (f,))
        c.execute("delete from live where f=?", (f,))
        c.execute("insert into live select ?,id,item,q,p from fresh", (f,))
        c.execute(
            "insert or replace into feed values(?,?,?,?,?)",
            (f, modified, stamp, now, old[0] if old else None),
        )


def channel(path, new=None):
    with db(path) as c:
        if new is not None:
            c.execute("insert or replace into price_channel values(1,?)", (new,))
        row = c.execute("select channel from price_channel where slot=1").fetchone()
        return row[0] if row else 0


def seed_names(path, catalog):
    # Never introduce items that this house has not seen, or overwrite a real name.
    with db(path) as c:
        c.executemany(
            """insert into names(item,name,updated)
        select ?,?,? where exists(select 1 from history where item=?)
        on conflict(item) do update set name=excluded.name,updated=excluded.updated
        where names.name is null""",
            ((i, n, int(time.time()), i) for i, n in catalog.items()),
        )


def name_coverage(path):
    with db(path) as c:
        rows = c.execute("""select ids.item,n.name from (select distinct item from live) ids
        left join names n on ids.item=n.item""").fetchall()
    return sum(bool(name or i in STAPLES) for i, name in rows), len(rows)


def fallback_ids(path):
    # Prioritise recently requested items, including ones no longer listed.
    with db(path) as c:
        return c.execute(
            """select n.item from names n left join wowhead_attempts w using(item)
        left join (select item,max(t) as last from price_requests group by item) r using(item)
        where n.name is null and (w.attempted is null or w.attempted<=?)
        and (r.last is not null or exists(select 1 from live where item=n.item))
        order by r.last desc,n.updated,n.item limit 8""",
            (time.time() - DAY,),
        ).fetchall()


def claim_fallback(path, item):
    with db(path) as c:
        now = int(time.time())
        return (
            c.execute(
                """insert into wowhead_attempts(item,attempted)
            select ?,? where exists(select 1 from history where item=?)
            and not exists(select 1 from names where item=? and name is not null)
            on conflict(item) do update set attempted=excluded.attempted
            where attempted<=?""",
                (item, now, item, item, now - DAY),
            ).rowcount
            == 1
        )


def save_fallback(path, item, name):
    with db(path) as c:
        c.execute(
            """insert into names values(?,?,?) on conflict(item) do update
            set name=excluded.name,updated=excluded.updated where names.name is null""",
            (item, name, int(time.time())),
        )


def loose_lookup(path, term):
    # Only compare observed names locally. Never send Discord chat to a search site.
    def words(value):
        return re.findall(
            r"[a-z0-9]+", value.casefold().replace("'", "").replace("’", "")
        )

    parts = words(term)
    compact = "".join(parts)
    if len(compact) < 4:
        return []
    with db(path) as c:
        candidates = dict(
            c.execute("""select item,name from names where name is not null
            and exists(select 1 from history where history.item=names.item)""")
        )
        for i, n in STAPLES.items():
            if (
                i not in candidates
                and c.execute(
                    "select 1 from history where item=? limit 1", (i,)
                ).fetchone()
            ):
                candidates[i] = n
    exact = []
    matches = []
    for item, name in candidates.items():
        tokens = words(name)
        if compact == "".join(tokens):
            exact.append((item, name))
        elif len(parts) > 1 and set(parts) <= set(tokens):
            matches.append((item, name))
    return sorted(exact or matches, key=lambda x: (len(x[1]), x[1], x[0]))[:25]


def lookup(path, term):
    term = " ".join(term.lower().split())
    with db(path) as c:
        rows = c.execute(
            """select item,name from names where name is not null and
        (instr(lower(name),?) or instr(cast(item as text),?)=1)
        order by lower(name)=? desc,instr(lower(name),?)=1 desc,name limit 25""",
            (term, term, term, term),
        ).fetchall()
        observed = {
            item
            for item in STAPLES
            if c.execute(
                "select 1 from history where item=? limit 1", (item,)
            ).fetchone()
        }
        known = dict(
            c.execute(
                "select item,name from names where item in ("
                + ",".join("?" for _ in STAPLES)
                + ")",
                tuple(STAPLES),
            )
        )
    matches = dict(rows)
    for item, default in STAPLES.items():
        if item not in observed:
            continue
        name = known.get(item) or default
        if term in name.lower() or str(item).startswith(term):
            matches[item] = name

    def rank(pair):
        item, name = pair
        name = name.lower()
        return (term not in (name, str(item)), not name.startswith(term), name, item)

    return sorted(matches.items(), key=rank)[:25]


def unresolved(path, item):
    with db(path) as c:
        return item not in STAPLES and bool(
            c.execute(
                """select 1 from history h left join names n using(item)
            where h.item=? and n.name is null limit 1""",
                (item,),
            ).fetchone()
        )


def needs_name(path, item):
    with db(path) as c:
        return (
            item not in STAPLES
            and not c.execute(
                "select 1 from names where item=? and (name is not null or updated>?)",
                (item, time.time() - DAY),
            ).fetchone()
            and bool(
                c.execute(
                    "select 1 from history where item=? limit 1", (item,)
                ).fetchone()
            )
        )


def missing(path):
    with db(path) as c:
        return c.execute(
            """select distinct l.item from live l left join names n using(item)
          where n.item is null or (n.name is null and n.updated<?) order by n.item is null desc limit 120""",
            (time.time() - DAY,),
        ).fetchall()


def save_name(path, item, name):
    with db(path) as c:
        c.execute(
            "insert into names values(?,?,?) on conflict(item) do update set name=excluded.name,updated=excluded.updated where excluded.name is not null or names.name is null",
            (item, name, int(time.time())),
        )


def quote(path, item, qty, days):
    with db(path) as c:
        c.execute("begin")
        title = c.execute("select name from names where item=?", (item,)).fetchone()
        left = qty
        cost = 0
        for price, n in c.execute(
            "select p,q from live where item=? and p is not null order by p", (item,)
        ):
            take = min(n, left)
            cost += price * take
            left -= take
            if not left:
                break
        history = c.execute(
            "select t,f,p,q,added,removed from history where item=? and t>=? order by t",
            (item, time.time() - days * DAY),
        )
        points = []
        feeds = {}
        for t, f, p, q, inc, out in history:
            feeds[f] = (p, q)
            low = min((x for x, _ in feeds.values() if x is not None), default=None)
            if points and points[-1][0] == t:
                last = points.pop()
                inc = (
                    (inc or 0) + (last[3] or 0)
                    if inc is not None or last[3] is not None
                    else None
                )
                out = (
                    (out or 0) + (last[4] or 0)
                    if out is not None or last[4] is not None
                    else None
                )
            points.append((t, low, sum(n for _, n in feeds.values()), inc, out))
        return (
            (title and title[0]) or STAPLES.get(item) or f"Item {item}",
            points,
            qty - left,
            round(cost),
        )


def cadence(path):
    """Summarise unique upstream timestamps, never poll or HTTP 304 times."""
    from statistics import median

    result = {}
    with db(path) as c:
        for (feed,) in c.execute("select f from feed"):
            times = [
                row[0]
                for row in c.execute(
                    "select t from samples where f=? and t>=? order by t",
                    (feed, int(time.time()) - DAY),
                )
            ]
            intervals = [b - a for a, b in itertools.pairwise(times)]
            result[feed] = (
                len(times),
                median(intervals) if intervals else None,
                sum(g > MAX_INTERVAL for g in intervals),
            )
    return result


def timer_coverage(path):
    with db(path) as c:
        return {
            feed: (known, total)
            for feed, known, total in c.execute("""
            select f,sum(case when bucket>0 then listings else 0 end),sum(listings)
            from timer_counts join feed using(f) where t=stamp group by f""")
        }


def classify(c, feed, stamp):
    """Partition outgoing units while old listings, timers and new IDs coexist.

    Lower prices only provide evidence for interchangeable commodities.
    Keep unknowns implicit as the remainder, including pre-upgrade history.
    """
    c.execute(
        """
    with survivors as materialized (
      select o.item,min(o.p) as floor
      from live o join fresh n on o.id=n.id and o.item=n.item and o.p=n.p
      where o.f=:f and o.p>0 and n.q<=o.q group by o.item
    ), losses as (
      select o.item,o.q-coalesce(n.q,0) as units,
        case
          when n.id is not null then
            case when :f='commodities' and o.p=n.p and o.p>0 then 1 else 0 end
          when a.earliest is null then 0
          when a.latest<=:stamp then 3
          when a.earliest<=:stamp then 0
          when :f!='commodities' or o.p is null or s.floor is null then 0
          when o.p<s.floor then 1
          when o.p>s.floor then 2
          else 0
        end as reason
      from live o left join fresh n on n.id=o.id and n.item=o.item
      left join timers a on a.id=o.id and a.f=o.f
      left join survivors s on s.item=o.item
      where o.f=:f and o.q>coalesce(n.q,0)
    )
    insert into flows
    select :stamp,item,:f,sum(units*(reason=1)),sum(units*(reason=2)),sum(units*(reason=3))
    from losses group by item having max(reason)>0
    """,
        {"stamp": stamp, "f": feed},
    )


def breakdown(path, item, points):
    if not points:
        return {}
    with db(path) as c:
        rows = c.execute(
            """select t,sum(sales),sum(cancel),sum(expiry) from flows
        where item=? and t between ? and ? group by t""",
            (item, points[0][0], points[-1][0]),
        )
        by_time = {t: (sold, cancel, expired) for t, sold, cancel, expired in rows}
    hours = {}
    for t, _, _, _, out in points:
        if out is None:
            continue
        parts = by_time.get(t, (0, 0, 0))
        if sum(parts) > out:
            parts = (0, 0, 0)
        totals = hours.setdefault(t // 3600, [0, 0, 0, 0])
        for i, n in enumerate((*parts, out - sum(parts))):
            totals[i] += n
    return hours


def setting(path, key, value=None):
    with db(path) as c:
        if value is not None:
            c.execute(
                "insert or replace into report_settings values(?,?)", (key, value)
            )
        row = c.execute("select v from report_settings where k=?", (key,)).fetchone()
        return row[0] if row else None


def claim(path, key):
    with db(path) as c:
        c.execute("begin immediate")
        if not c.execute(
            "select 1 from report_settings where k='enabled' and v=1"
        ).fetchone():
            return False
        return (
            c.execute(
                "insert into report_settings values('last',?) on conflict(k) do update set v=excluded.v where v<excluded.v",
                (key,),
            ).rowcount
            == 1
        )


def record_request(c, item):
    c.execute(
        "insert into price_requests values(?,?,1) on conflict(t,item) do update set n=n+1",
        (int(time.time()), item),
    )


def most_requested(c, now):
    return c.execute(
        """
        select r.item, sum(r.n) as total, names.name,
            (select min(p) from live where live.item=r.item)
        from price_requests r left join names using(item)
        where r.t>? and r.t<=?
        group by r.item order by total desc,max(r.t) desc,r.item limit 5
        """,
        (now - 7 * DAY, now),
    ).fetchall()


# Only public Ogre price responses in #auction-house enter this table.
# Keep message expiry independent of the seven-day aggregate request counts.
def reply_revision(c):
    return ":".join(str(t) for (t,) in c.execute("select stamp from feed order by f"))


def track_reply(path, message, item, original=None):
    now = int(time.time())
    with db(path) as c:
        c.execute("begin immediate")
        previous = c.execute(
            "select item from price_replies where message=?", (message,)
        ).fetchone()
        if previous and previous[0] is not None:
            return
        c.execute(
            """insert into price_replies(message,item,expires,revision)
            values(?,?,?,? || ':' || coalesce((select name from names where item=?),''))
            on conflict(message) do update set item=excluded.item,revision=excluded.revision""",
            (message, item, now + 2 * DAY, reply_revision(c), item),
        )
        if item is not None:
            record_request(c, item)
            if original is not None:
                # Separate expiry lets either message disappear without losing the other.
                c.execute(
                    """insert or ignore into price_originals(message,expires)
                    select ?,expires from price_replies where message=?""",
                    (original, message),
                )


def due_replies(path, active):
    now = int(time.time())
    with db(path) as c:
        c.execute("begin")
        return c.execute(
            """select r.message,r.item,r.expires,? || ':' || coalesce(n.name,'') as current_revision
            from price_replies r left join names n using(item)
            where r.retry<=? and (r.expires<=? or (? and r.item is not null and r.revision!=current_revision))
            order by r.expires limit 25""",
            (reply_revision(c), now, now, active),
        ).fetchall()


def finish_reply(path, message, revision=None, *, retry=False):
    with db(path) as c:
        if retry:
            c.execute(
                "update price_replies set retry=? where message=?",
                (int(time.time()) + 300, message),
            )
        elif revision is None:
            c.execute("delete from price_replies where message=?", (message,))
        else:
            c.execute(
                "update price_replies set revision=?,retry=0 where message=?",
                (revision, message),
            )


def expired_originals(path):
    now = int(time.time())
    with db(path) as c:
        return c.execute(
            "select message from price_originals where expires<=? and retry<=? order by expires limit 25",
            (now, now),
        ).fetchall()


def finish_original(path, message, *, retry=False):
    with db(path) as c:
        if retry:
            c.execute(
                "update price_originals set retry=? where message=?",
                (int(time.time()) + 300, message),
            )
        else:
            c.execute("delete from price_originals where message=?", (message,))
