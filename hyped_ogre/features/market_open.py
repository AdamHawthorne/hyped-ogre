"""A dated UK opening note. Compare identical quantities at both snapshots."""

from datetime import datetime, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from . import market_depth as depth
from . import market_lab as lab
from . import market_profit as profit
from . import market_store as store

UK = ZoneInfo("Europe/London")
SHOPPING = (
    (10646, "Goblin Sapper Charges"),
    (13444, "Major Mana Potions"),
    (13457, "Greater Fire Protection Potions"),
)
BULK = (13463, 13465, 13468, 14256)


def previous_close(c, local):
    close = (local - timedelta(days=1)).replace(
        hour=21, minute=0, second=0, microsecond=0
    )
    end = int(close.timestamp())
    result = c.execute(
        """select t,data from lab_frames where kind='focus' and f='commodities'
        and t between ? and ? order by t desc limit 1""",
        (end - store.MAX_INTERVAL, end),
    ).fetchone()
    if not result:
        return None, {}
    return datetime.fromtimestamp(result[0], UK), lab.decode(result[1])


def recent_lots(c, stamp, sizes):
    """Compare equal quantities over the prior week, at most one observation per hour."""
    costs = {i: {} for i in sizes}
    rows = c.execute(
        """select t,data from lab_frames where kind='focus' and f='commodities'
        and t>=? and t<? order by t""",
        (stamp - 7 * lab.DAY, stamp),
    )
    for t, data in rows:
        book = lab.decode(data)
        for item, qty in sizes.items():
            total = depth.quote(book.get(str(item), {}).get("levels", ()), qty)
            if total is not None:
                costs[item][t // lab.HOUR] = total
    return {i: median(v.values()) for i, v in costs.items() if len(v) >= 12}


def book_levels(c, item):
    return depth.levels(
        c.execute(
            """select p,q from live where item=? and f='commodities'
        and p>0 and q>0 order by p limit 100""",
            (item,),
        )
    )


def investments(c, stamp, names, money):
    """Only quote current, depth-priced plans. A conditional gain is not expected profit."""
    row = c.execute(
        """select data from lab_state where f='commodities' and t=?
        and not exists(select 1 from lab_errors where f='commodities')""",
        (stamp,),
    ).fetchone()
    if not row:
        return "I’m waiting for fresh resale data before suggesting a trade."
    state = lab.decode(row[0])
    picks = []
    watch = None
    for plan in sorted(state.get("plans", {}).values(), key=profit.rank, reverse=True):
        if plan.get("t") != stamp or not plan.get("group", "").startswith("depth:"):
            continue
        item, qty = int(plan["item"]), plan["qty"]
        if item not in names or plan.get("raw") is None:
            continue
        raw = depth.quote(book_levels(c, item), qty)
        if (
            raw != plan["raw"]
            or raw > plan["max_raw"]
            or depth.cost(raw) != plan["cost"]
        ):
            continue
        n = plan["trials"]
        ev = plan["ev"]
        if n < profit.MIN_TRIALS:
            if watch is None and ev is None:
                watch = (
                    f"Watch only. {qty} × {names[item]} costs {money(raw)}. "
                    f"At {money(plan['target'])} each, the lot would earn {money(plan['profit'])} "
                    f"after costs **if sold**. {n}/{profit.MIN_TRIALS} comparable trials completed."
                )
            continue
        if not ev or ev <= 0:
            continue
        picks.append(
            f"**{qty} × {names[item]}** for {money(raw)} total. "
            f"Target {money(plan['target'])} each. "
            f"Estimated net **+{money(ev)}** ({ev / plan['cost']:.1%}) "
            f"on the full lot. {plan['wins']}/{n} similar lots sold in simulation."
        )
        if len(picks) == 2:
            break
    if picks:
        return "\n".join(picks) + (
            "\nEstimates include a 5% cut, 1% execution, 1% reserve and full losses on unsold lots."
        )
    if watch:
        return "No qualifying investment yet. " + watch
    return (
        "No trade cleared the profit and evidence checks after costs and unsold lots."
    )


def raid_value(current, usual, sizes, names, money):
    differences = [
        (usual[i] - price, i)
        for i, price in current.items()
        if price and i in usual and abs(price - usual[i]) >= 0.1 * usual[i]
    ]
    deals = []
    for saving, item in sorted(differences, reverse=True):
        if saving <= 0 or len(deals) == 2:
            break
        deals.append(
            f"{sizes[item]} × {names[item]} for {money(current[item])} "
            f"saves {money(saving)} ({saving / usual[item]:.0%})"
        )
    lines = ["Stock up if needed. " + ". ".join(deals) + " vs median."] if deals else []
    if differences and min(differences)[0] < 0:
        saving, item = min(differences)
        lines.append(
            f"Wait if you can. {sizes[item]} × {names[item]} costs {money(current[item])}, "
            f"{money(-saving)} above the recent median."
        )
    return "\n".join(lines)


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
        t = stamps["commodities"]
        stamp = datetime.fromtimestamp(t, UK)
        close, old = previous_close(c, local)
        asks = {i: book_levels(c, i) for i in sorted(set(sizes).union(BULK))}
        current = {i: depth.quote(asks[i], n) for i, n in sizes.items()}
        if not any(current.values()):
            return None
        usual = recent_lots(c, t, sizes)
        trades = investments(c, t, names, money)

    prior = {
        i: depth.quote(old.get(str(i), {}).get("levels", ()), n)
        for i, n in sizes.items()
    }
    moves = {i: v / prior[i] - 1 for i, v in current.items() if v and prior[i]}
    header = (
        f"**Ogre’s market open | {local:%A} {local.day} {local:%B %Y}**\n"
        f"EU PvP Horde · {stamp:%d %b %H:%M} UK snapshot"
    )
    if moves:
        up = sum(v > 0 for v in moves.values())
        down = sum(v < 0 for v in moves.values())
        n = len(moves)
        header += (
            f"\n\nMorning, Hyped. Since yesterday’s {close:%H:%M} snapshot, "
            f"{up} of {n} raid supplies rose, {down} fell and {n-up-down} held steady. "
            f"The median price change was {median(moves.values()):+.1%}."
        )
    else:
        header += "\n\nMorning, Hyped. No matching lots from last night, so I’m leaving out overnight changes."

    shop = [(i, label) for i, label in SHOPPING if current.get(i)]
    if shop:
        total = sum(current[i] for i, _ in shop)
        note = " · ".join(f"5 {label} for {money(current[i])}" for i, label in shop)
        if len(shop) > 1:
            note += f"\n**{money(total)} total**"
            if all(prior[i] for i, _ in shop):
                diff = total - sum(prior[i] for i, _ in shop)
                if diff:
                    note += f", {money(abs(diff))} {'more' if diff > 0 else 'less'} than last night"
            note += "."
    else:
        available = [
            f"{sizes[i]} × {names[i]} for {money(v)}" for i, v in current.items() if v
        ]
        note = "\n".join(available[:3])
    lines = [header, "**Raid shopping**\n" + note]
    value = raid_value(current, usual, sizes, names, money)
    if value:
        lines.append("**Raid deals · up to 7 days of matching lots**\n" + value)
    elif moves:
        movers = []
        for item, sign in (
            (max(moves, key=moves.get), 1),
            (min(moves, key=moves.get), -1),
        ):
            move = moves[item]
            if sign * move >= 0.005:
                movers.append(
                    f"{sizes[item]} × {names[item]} {'rose' if move > 0 else 'fell'} {abs(move):.1%}, "
                    f"from {money(prior[item])} to {money(current[item])}."
                )
        if movers:
            lines.append("**Overnight movers**\n" + " ".join(movers))
    lines.append("**Resale opportunities · 72h**\n" + trades)
    extras = []
    for title, ids in (
        ("Flasks, one each", essentials["Flasks"]),
        ("Protection potions, five each", (13458, 13456, 13459)),
    ):
        prices = [f"{names[i]} at {money(current[i])}" for i in ids if current.get(i)]
        if prices:
            extras.append(f"**{title}**\n" + " · ".join(prices[:3]))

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
        extras.append(
            f"**Watch the depth**\n{names[item]} starts at {money(low)}. Only {count} listed at that price. "
            f"Buying {qty} costs {money(total)}, {money(extra)} more than the lowest price suggests."
        )
    footer = "Asking prices only. Sales are simulated. Check your quantity with `/price` before buying."

    # Keep the investment verdict and shopping list intact on long days.
    def fits(parts):
        return len("\n\n".join([*parts, footer]).encode("utf-16-le")) <= 4000

    if not fits(lines) and len(lines) > 3:
        del lines[2]
    for section in extras:
        if fits([*lines, section]):
            lines.append(section)
    return "\n\n".join([*lines, footer])
