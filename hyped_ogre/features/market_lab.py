"""Private, offline auction research. All prices and virtual balances use copper.

The v1 series are immutable snapshots, keyed by feed and Blizzard time.
A listing leaving the feed is not proof of a sale. Only the paper accounts
assume fills. No transactions, player IDs, Discord posts or network requests.
"""

import itertools
import json
import math
import zlib
from statistics import median

from . import market_profit as profit

HOUR = 3600
DAY = 24 * HOUR
HORIZONS = (6, 12, 24, 48, 72)
CAPITAL = 1000 * 10000
# Simulation assumptions. Charge a 1% non-refundable listing reserve in
# addition to a 5% sale cut. Actual listing deposits are item-specific.
RESERVE = profit.RESERVE_PERCENT / 100
CUT = profit.CUT_PERCENT / 100
# Forever spell 18560 and 16153 respectively. Input costs exclude cooldowns.
RECIPES = {14342: (14256, 2), 12359: (10620, 1)}
# Limit compressed payloads in addition to the time limits. SQLite page
# overhead and transaction journals require additional headroom.
LIMITS = {"book": (30, 64), "focus": (365, 24), "forecast": (4, 8)}
SCHEMA = """
create table if not exists lab_frames(
 kind text,f text,t integer,data blob not null,primary key(kind,f,t)) without rowid;
create table if not exists lab_state(f text primary key,t integer,data blob);
create table if not exists lab_errors(f text primary key,t integer,error text);
create table if not exists lab_trades(
 strategy text,item integer,opened integer,closed integer,qty integer,cost integer,
 target integer,proceeds integer,reason text,primary key(strategy,item,opened)) without rowid;
"""


def encode(obj):
    return zlib.compress(
        json.dumps(obj, separators=(",", ":"), allow_nan=False).encode(), 3
    )


def decode(data):
    return json.loads(zlib.decompress(data))


def save(c, kind, feed, t, obj):
    days, mib = LIMITS[kind]
    c.execute("insert into lab_frames values(?,?,?,?)", (kind, feed, t, encode(obj)))
    c.execute(
        "delete from lab_frames where kind=? and f=? and t<?",
        (kind, feed, t - days * DAY),
    )
    size = c.execute(
        "select sum(length(data)) from lab_frames where kind=?", (kind,)
    ).fetchone()[0]
    while size > mib * 1024**2:
        f, stamp, n = c.execute(
            "select f,t,length(data) from lab_frames where kind=? order by t limit 1",
            (kind,),
        ).fetchone()
        c.execute(
            "delete from lab_frames where kind=? and f=? and t=?", (kind, f, stamp)
        )
        size -= n


def summarize(rows):
    """Sorted price/quantity/timer/partial reduction. All metrics count buyout units."""
    floor = rows[0][0]
    total = sum(r[1] for r in rows)
    depth = [0] * 4
    timers = [0] * 5
    quartiles = []
    seen = partial = largest = 0
    partial_floor = None
    for price, q, bucket, lost in rows:
        seen += q
        while len(quartiles) < 3 and seen * 4 >= total * (len(quartiles) + 1):
            quartiles.append(price)
        for i, pct in enumerate((101, 105, 110, 120)):
            if price * 100 <= floor * pct:
                depth[i] += q
        timers[bucket] += q
        largest = max(largest, q)
        if lost:
            partial += lost
            if partial_floor is None:
                partial_floor = price
    return {
        "price": floor,
        "units": total,
        "depth": depth,
        "quartiles": quartiles,
        "timers": timers,
        "largest": largest,
        "offers": len(rows),
        "partial": partial,
        "partial_floor": partial_floor,
    }


def collect(c, feed, t, comparable, focus):
    # Only a quantity reduction on a surviving, unchanged commodity listing
    # supplies partial-fill evidence. Prior IDs still exist at this point.
    partial = feed == "commodities" and comparable
    select = "max(coalesce(o.q-n.q,0),0)" if partial else "0"
    join = (
        """left join live o on o.f='commodities' and o.id=n.id
        and o.item=n.item and o.p=n.p"""
        if partial
        else ""
    )
    rows = c.execute(f"""select n.item,n.p,n.q,n.bucket,{select} from fresh n
        {join} where n.p>0 order by n.item,n.p""")
    book = {}
    for item, group in itertools.groupby(rows, lambda r: r[0]):
        book[item] = summarize([r[1:] for r in group])
    # Columnar storage avoids repeating field names for thousands of items.
    if book:
        save(
            c,
            "book",
            feed,
            t,
            {
                "items": list(book),
                **{k: [v[k] for v in book.values()] for k in next(iter(book.values()))},
            },
        )
    selected = {str(i): book[i] for i in sorted(focus) if i in book}
    for product, (ingredient, qty) in RECIPES.items():
        if str(product) in selected and ingredient in book:
            material = book[ingredient]
            if material["depth"][0] >= qty:
                selected[str(product)]["material_floor"] = material["price"] * qty
    checks = dict(
        c.execute(
            "select item,sum(n) from price_requests where t>? and t<=? group by item",
            (t - DAY, t),
        )
    )
    for item, row in selected.items():
        row["checks"] = checks.get(int(item), 0)
        row["comparable"] = comparable
    save(c, "focus", feed, t, selected)
    return selected


def clamp(x, limit=1):
    return max(-limit, min(limit, x))


def features(t, row, baseline):
    """Dimensionless inputs allow pooling across different prices and items."""
    p = row["price"]
    n = row["units"]
    angle = math.tau * t / DAY
    return [
        1,
        clamp(math.log(baseline / p)),
        clamp(math.log(row["quartiles"][1] / p)),
        row["depth"][1] / n,
        row["largest"] / n,
        row["timers"][1] / n,
        min(row["partial"] / n, 1),
        min(row["checks"] / 20, 1),
        math.sin(angle),
        math.cos(angle),
        math.sin(angle / 7),
        math.cos(angle / 7),
        clamp(math.log(row.get("material_floor", p) / p)),
        int(row["comparable"]),
    ]


def predict(weights, x):
    return clamp(sum(a * b for a, b in zip(weights, x, strict=True)), 0.7)


def learn(c, feed, t, book, state):
    """Train on matured forecasts only, scoring their original frozen predictions.

    Normalized online gradient descent on clipped log returns. Compare absolute
    log-price error against predicting no change on exactly the same examples.
    """
    models = state.setdefault("models", {})
    for hours in HORIZONS:
        model = models.setdefault(
            str(hours), {"n": 0, "error": 0, "naive": 0, "w": [], "last": 0}
        )
        due = t - hours * HOUR
        past = c.execute(
            """select t,data from lab_frames where kind='forecast'
            and f=? and t between ? and ? and t>? order by abs(t-?) limit 1""",
            (feed, due - 900, due + 900, model["last"], due),
        ).fetchone()
        if not past:
            continue
        model["last"] = past[0]
        for item, (price, x, estimates) in decode(past[1]).items():
            if item not in book:
                model["missing"] = model.get("missing", 0) + 1
                continue
            actual = math.log(book[item]["price"] / price)
            model["error"] += abs(actual - estimates[str(hours)])
            model["naive"] += abs(actual)
            model["n"] += 1
            w = model["w"]
            step = (
                0.04
                * (clamp(actual, 0.7) - predict(w, x))
                / (1 + sum(a * a for a in x))
            )
            for j, v in enumerate(x):
                w[j] += step * v
    forecasts = {}
    for item, row in book.items():
        prices = [
            r[0]
            for r in c.execute(
                """select p from history where item=? and f=?
            and t between ? and ? and p>0 order by t""",
                (int(item), feed, t - 7 * DAY, t),
            )
        ]
        if len(prices) < 12:
            continue
        baseline = median(prices)
        row["baseline"] = baseline
        if len(prices) >= 13 and feed == "commodities":
            prior = median(prices[:-1])
            row["prior"] = prior
            row["noise"] = median(abs(p / prior - 1) for p in prices[:-1])
        x = features(t, row, baseline)
        estimates = {}
        for horizon, model in models.items():
            if not model["w"]:
                model["w"] = [0.0] * len(x)
            estimates[horizon] = round(predict(model["w"], x), 7)
        forecasts[item] = (row["price"], x, estimates)
    save(c, "forecast", feed, t, forecasts)
    return forecasts


def simulate(c, t, book, forecasts, state):
    """Isolated paper books. Place one order per strategy per tick, fill next tick.

    Require fresh commodity evidence on exit, write unsold stock down to zero
    after 72h. These are intentionally conservative paper rules, not sales data.
    """
    accounts = state.setdefault("accounts", {})
    strategies = ["median", "model"]
    if "trials" in state:
        strategies.append("profit")
    for strategy in strategies:
        a = accounts.setdefault(
            strategy, {"cash": CAPITAL, "held": {}, "wins": 0, "closed": 0, "unsold": 0}
        )
        held = a["held"]
        for item, pos in list(held.items()):
            row = book.get(item)
            age = t - pos["opened"]
            eligible = 0 < age <= profit.WINDOW and profit.exit_seen(row, pos)
            if not eligible and age < 72 * HOUR:
                continue
            proceeds = profit.net(pos["target"], pos["qty"]) if eligible else 0
            a["cash"] += proceeds
            a["closed"] += 1
            a["wins"] += int(proceeds > pos["cost"])
            a["unsold"] += int(not eligible)
            c.execute(
                "insert into lab_trades values(?,?,?,?,?,?,?,?,?)",
                (
                    strategy,
                    int(item),
                    pos["opened"],
                    t,
                    pos["qty"],
                    pos["cost"],
                    pos["target"],
                    proceeds,
                    "simulated" if eligible else "unsold",
                ),
            )
            del held[item]
        order = a.pop("pending", None)
        if strategy == "profit":
            if order:
                item = order["item"]
                fill = profit.entry(book.get(item), order, t)
                if fill and fill["cost"] <= a["cash"] and item not in held:
                    a["cash"] -= fill["cost"]
                    held[item] = fill
            if len(held) < 10:
                options = [
                    plan
                    for key, plan in state["plans"].items()
                    if key not in held
                    and (plan["ev"] or 0) > 0
                    and plan["cost"] <= a["cash"]
                ]
                if options:
                    a["pending"] = max(options, key=profit.rank)
            continue
        if order and 0 < t - order["t"] <= 5400:
            item = order["item"]
            row = book.get(item)
            if row and row["comparable"] and row["price"] <= order["limit"]:
                # Bound spend using the upper edge of the observed 1% band.
                price = math.ceil(row["price"] * 1.01)
                qty = min(order["qty"], row["depth"][0] // 10)
                cost = math.ceil(price * qty * (1 + RESERVE))
                if qty and cost <= min(a["cash"], CAPITAL // 20):
                    a["cash"] -= cost
                    held[item] = {
                        "opened": t,
                        "qty": qty,
                        "cost": cost,
                        "target": order["target"],
                    }
        if len(held) >= 10:
            continue
        if strategy == "model" and state["models"]["24"]["n"] < 500:
            continue
        best = 0
        for item, (price, _, estimates) in forecasts.items():
            row = book[item]
            if item in held or not row["comparable"] or not row["partial"]:
                continue
            target = math.floor(
                row["baseline"]
                if strategy == "median"
                else price * math.exp(estimates["24"])
            )
            unit = math.ceil(price * 1.01)
            margin = target * (1 - CUT) / (unit * (1 + RESERVE)) - 1
            qty = min(
                100,
                row["depth"][0] // 10,
                row["partial"],
                int(min(a["cash"], CAPITAL // 20) / (unit * (1 + RESERVE))),
            )
            if qty > 0 and margin >= 0.08 and margin > best:
                best = margin
                a["pending"] = {
                    "item": item,
                    "limit": price,
                    "t": t,
                    "qty": qty,
                    "target": target,
                }
    c.execute("delete from lab_trades where closed<?", (t - 365 * DAY,))


def process(c, feed, t, comparable, focus, now):
    book = collect(c, feed, t, comparable, focus)
    old = c.execute("select t,data from lab_state where f=?", (feed,)).fetchone()
    state = decode(old[1]) if old else {}
    forecasts = learn(c, feed, t, book, state)
    if feed == "commodities" and 0 <= now - t <= 5400:
        continuous = bool(
            comparable
            and old
            and old[0]
            == c.execute("select stamp from feed where f=?", (feed,)).fetchone()[0]
            and 0 < t - old[0] <= 5400
        )
        if not continuous:
            for account in state.get("accounts", {}).values():
                account.pop("pending", None)
        profit.update(state, t, book, continuous)
        simulate(c, t, book, forecasts, state)
        for a in state["accounts"].values():
            # Indicative liquidation at current lowest ask. Missing quotes mark at zero.
            a["mark"] = a["cash"] + sum(
                profit.net(math.floor(book[k]["price"]), pos["qty"])
                for k, pos in a["held"].items()
                if k in book
            )
            a["unpriced"] = sum(k not in book for k in a["held"])
    state.update(items=len(book), predicted=len(forecasts))
    c.execute(
        "insert or replace into lab_state values(?,?,?)", (feed, t, encode(state))
    )


def capture(c, feed, t, comparable, focus, now):
    # A research failure must not block the auction board. A failed SQLite
    # transaction itself still propagates to the collector for a clean retry.
    c.execute("savepoint research")
    try:
        process(c, feed, t, comparable, focus, now)
        c.execute("delete from lab_errors where f=?", (feed,))
    except Exception as exc:  # noqa: BLE001 - isolate optional analytics from snapshot ingestion
        c.execute("rollback to research")
        c.execute(
            "insert or replace into lab_errors values(?,?,?)",
            (feed, t, type(exc).__name__),
        )
    finally:
        c.execute("release research")


def summary(c, verbose=False):
    lines = []
    errors = c.execute("select f,t,error from lab_errors").fetchall()
    for f, t, error in errors:
        lines.append(f"{f} · {error} <t:{t}:R>")
    size = c.execute("select coalesce(sum(length(data)),0) from lab_frames").fetchone()[
        0
    ]
    snapshots = c.execute(
        "select count(*) from lab_frames where kind='book'"
    ).fetchone()[0]
    lines.append(f"Research · {snapshots} feed snapshots · {size / 2**20:.2f} MiB")
    if not verbose:
        return "\n".join(lines)
    for feed, t, data in c.execute("select f,t,data from lab_state order by f"):
        state = decode(data)
        lines.append(
            f"**{feed}** <t:{t}:R> · {state['items']} tracked · {state['predicted']} forecast"
        )
        for hours, m in state["models"].items():
            if m["n"]:
                lines.append(
                    f"{hours}h · {m['n']:,} scored · {m.get('missing', 0):,} missing · {m['error'] / m['n']:.4f} vs {m['naive'] / m['n']:.4f}"
                )
        for name, a in state.get("accounts", {}).items():
            basis = sum(p["cost"] for p in a["held"].values())
            profit = a["cash"] + basis - CAPITAL
            lines.append(
                f"**{name}** · {a['cash'] / 10000:.2f}g cash · {len(a['held'])} open · {a['closed']} closed · {a['wins']} wins · {a['unsold']} unsold · {profit / 10000:+.2f}g realised"
            )
    lines.append(
        "Mean absolute log error vs unchanged price. Lower is better. Scores require two observed prices.\nSimulated commodities only · 1,000g each · 5% cut + 1% cost · unsold after 72h written off. Fills are estimates."
    )
    return "\n".join(lines)


def inspect_item(c, item, format_price):
    """Read-only private diagnostics. Suppress untrained target prices."""
    key = str(item)
    lines = [f"**Auction research · #{item}**"]
    for feed, t, data in c.execute("select f,t,data from lab_state order by f"):
        state = decode(data)
        frames = {
            kind: decode(blob).get(key)
            for kind, blob in c.execute(
                "select kind,data from lab_frames where f=? and t=? and kind in ('focus','forecast')",
                (feed, t),
            )
        }
        row = frames.get("focus")
        if row:
            lines.extend(
                [
                    f"**{feed}** <t:{t}:R> · {format_price(row['price'])} · {row['units']:,} units",
                    "Depth +1/5/10/20% · " + " / ".join(str(n) for n in row["depth"]),
                    "Quartiles · "
                    + " / ".join(format_price(p) for p in row["quartiles"]),
                ]
            )
            forecast = frames.get("forecast")
            if forecast:
                price, _, estimates = forecast
                values = [
                    f"{h}h {format_price(price * math.exp(est))}"
                    for h, est in estimates.items()
                    if state["models"][h]["n"] >= 500
                ]
                lines.append(
                    " · ".join(values)
                    or "Learning · waiting for 500 scored examples per horizon"
                )
            else:
                lines.append("Waiting for 12 priced observations in seven days")
        for strategy, a in state.get("accounts", {}).items():
            pos = a["held"].get(key)
            if pos:
                lines.append(
                    f"{strategy} · holding {pos['qty']} · cost {format_price(pos['cost'])} · target {format_price(pos['target'])} each"
                )
    for strategy, t, qty, cost, proceeds, reason in c.execute(
        "select strategy,closed,qty,cost,proceeds,reason from lab_trades where item=? order by closed desc limit 4",
        (item,),
    ):
        lines.append(
            f"{strategy} · {reason} ×{qty} <t:{t}:R> · {format_price(cost)} spent · {format_price(proceeds)} returned"
        )
    if len(lines) == 1:
        lines.append("No tracked buyout or simulated trades for this item yet.")
    lines.append("Experimental price forecasts and virtual trades only.")
    return "\n".join(lines)
