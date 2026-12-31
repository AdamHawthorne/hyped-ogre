"""A dated UK opening note. Compare identical quantities at both snapshots."""

from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from . import market_depth as depth
from . import market_lab as lab
from . import market_store as store

UK = ZoneInfo("Europe/London")
SHOPPING = (
    (10646, "Goblin Sapper Charges"),
    (13444, "Major Mana Potions"),
    (13457, "Greater Fire Protection Potions"),
)
BULK = (13463, 13465, 13468, 14256)


def previous_close(c, local):
    close = (local - timedelta(days=1)).replace(hour=21, minute=0, second=0, microsecond=0)
    end = int(close.timestamp())
    result = c.execute(
        """select t,data from lab_frames where kind='focus' and f='commodities'
        and t between ? and ? order by t desc limit 1""",
        (end - store.MAX_INTERVAL, end),
    ).fetchone()
    if not result:
        return None, {}
    return datetime.fromtimestamp(result[0], UK), lab.decode(result[1])


def opening(path, now, essentials, names, money):
    local = datetime.fromtimestamp(now, UK)
    sizes = {
        item: 1 if category == "Flasks" else 5
        for category, items in essentials.items()
        for item in items
    }
    with store.db(path) as c:
        c.execute("begin")
        stamps = dict(c.execute("select f,stamp from feed"))
        if any(
            f not in stamps or not 0 <= now - stamps[f] <= store.MAX_INTERVAL
            for f in ("items", "commodities")
        ):
            return None
        stamp = datetime.fromtimestamp(stamps["commodities"], UK)
        close, old = previous_close(c, local)
        # Even if research is warming up, the current book can price full lots.
        asks = {
            i: depth.levels(c.execute(
                """select p,q from live where item=? and f='commodities'
                and p>0 and q>0 order by p limit 100""", (i,)
            ))
            for i in sorted(set(sizes).union(BULK))
        }

    current = {i: depth.quote(asks[i], n) for i, n in sizes.items()}
    prior = {
        i: depth.quote(old.get(str(i), {}).get("levels", ()), n)
        for i, n in sizes.items()
    }
    moves = {i: v / prior[i] - 1 for i, v in current.items() if v and prior[i]}
    lines = [
        f"**Ogre’s market open | {local:%A} {local.day} {local:%B %Y}**\n"
        f"EU PvP Horde · {stamp:%d %b %H:%M} UK snapshot"
    ]
    if moves:
        up = sum(v > 0 for v in moves.values())
        down = sum(v < 0 for v in moves.values())
        n = len(moves)
        middle = median(moves.values())
        direction = "held steady" if abs(middle) < 0.0005 else (
            "rose" if middle > 0 else "fell"
        ) + f" {abs(middle):.1%}"
        lines.append(
            f"Morning, Hyped. The median cost of raid supplies {direction} overnight. "
            f"Since yesterday’s {close:%H:%M} snapshot, "
            f"{up} of {n} raid supplies rose, {down} fell and {n-up-down} held steady. "
            "I compared lots of five, or one for flasks."
        )
        movers = []
        for item, sign in ((max(moves, key=moves.get), 1), (min(moves, key=moves.get), -1)):
            move = moves[item]
            if sign * move < 0.005:
                continue
            movers.append(
                f"{sizes[item]} × {names[item]} {'rose' if move > 0 else 'fell'} {abs(move):.1%}, "
                f"from {money(prior[item])} to {money(current[item])}."
            )
        if movers:
            lines.append("**Overnight movers**\n" + " ".join(movers))
    else:
        lines.append(
            "Morning, Hyped. I don’t have matching lots from last night yet, "
            "so I’m leaving out overnight changes."
        )

    shop = [(i, label) for i, label in SHOPPING if current.get(i)]
    if shop:
        parts = [f"five {label} for {money(current[i])}" for i, label in shop]
        shopping = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
        total = sum(current[i] for i, _ in shop)
        note = f"You can pick up {shopping}."
        if len(shop) > 1:
            note += f" That comes to **{money(total)}**"
            if all(prior[i] for i, _ in shop):
                diff = total - sum(prior[i] for i, _ in shop)
                if diff:
                    note += f", {money(abs(diff))} {'more' if diff > 0 else 'less'} than last night"
            note += "."
        lines.append("**Raid shopping**\n" + note)

    premiums = []
    for item, levels in asks.items():
        qty = 20 if item in BULK else sizes[item]
        total = depth.quote(levels, qty)
        if total:
            extra = total - levels[0][0] * qty
            if extra >= 0.05 * levels[0][0] * qty:
                premiums.append((extra, item, qty, total))
    if premiums:
        extra, item, qty, total = max(premiums)
        low, count = asks[item][0]
        lines.append(
            f"**Watch the depth**\n{names[item]} starts at {money(low)}. Only {count} listed at that price. "
            f"Buying {qty} costs {money(total)}, {money(extra)} more than the lowest price suggests."
        )
    if not shop and not moves and not premiums:
        available = [f"{sizes[i]} × {names[i]} for {money(v)}" for i, v in current.items() if v]
        if not available:
            return None
        lines.append("**Raid shopping**\n" + "\n".join(available[:3]))
    lines.append("These are asking prices. Check your own quantity with `/price` before buying.")
    return "\n\n".join(lines)
