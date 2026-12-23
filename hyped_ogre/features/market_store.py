"""EU Forever PvP Horde. Each feed advances independently, atomically."""

import itertools
import sqlite3
import time
from contextlib import closing, contextmanager
from email.utils import parsedate_to_datetime

import ijson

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
        create table if not exists samples(f text,t int,primary key(f,t)) without rowid;
        create table if not exists feed(f text primary key, modified text, stamp int, checked int, previous int);
        create table if not exists live(f text,id integer,item integer,q integer,p real,primary key(f,id)) without rowid;
        create index if not exists quotes on live(item,p);
        create table if not exists history(item int,t int,f text,p real,q int,added int,removed int,primary key(item,t,f)) without rowid;
        create index if not exists expiry on history(t);
        create table if not exists names(item integer primary key,name text,updated int);
        """)
        if c.execute("select h from identity").fetchone() not in (None, (house,)):
            raise ValueError("House changed")
        c.execute("insert or ignore into identity values(?)", (house,))
        cutoff = int(time.time()) - 30 * DAY + 600
        c.execute("delete from samples where t<=?", (cutoff,))
        c.execute("delete from history where t<=?", (cutoff,))
        c.execute("delete from names where updated<=?", (cutoff,))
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
            "create temp table fresh(id integer primary key,item int,q int,p real)"
        )

        def rows():
            for a in ijson.items(file, "auctions.item"):
                q = positive(a["quantity"])
                p = a.get("unit_price")
                if p is not None:
                    p = positive(p)
                elif a.get("buyout"):
                    p = positive(a["buyout"]) / q
                yield positive(a["id"]), positive(a["item"]["id"]), q, p

        c.executemany("insert into fresh values(?,?,?,?)", rows())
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
        c.execute("delete from live where f=?", (f,))
        c.execute("insert into live select ?,* from fresh", (f,))
        c.execute(
            "insert or replace into feed values(?,?,?,?,?)",
            (f, modified, stamp, now, old[0] if old else None),
        )


def lookup(path, term):
    with db(path) as c:
        return c.execute(
            """select item,name from names where name is not null and
        (instr(lower(name),lower(?)) or cast(item as text) like ?)
        order by lower(name)=lower(?) desc,name limit 25""",
            (term, term + "%", term),
        ).fetchall()


def missing(path):
    with db(path) as c:
        return c.execute(
            """select distinct l.item from live l left join names n using(item)
          where n.item is null or (n.name is null and n.updated<?) limit 40""",
            (time.time() - DAY,),
        ).fetchall()


def save_name(path, item, name):
    with db(path) as c:
        c.execute(
            "insert or replace into names values(?,?,?)", (item, name, int(time.time()))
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
        return (title and title[0]) or f"Item {item}", points, qty - left, round(cost)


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
