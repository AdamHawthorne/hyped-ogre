"""A dated UK opening note. Compare identical quantities at both snapshots."""

import re
from datetime import datetime, timedelta
from math import ceil, floor
from statistics import median
from zoneinfo import ZoneInfo

from . import market_depth as depth
from . import market_lab as lab
from . import market_profit as profit
from . import market_store as store
from . import market_usage

UK = ZoneInfo("Europe/London")
# Fallback only. Successful item casts by encounter participants in six distinct Hyped
# sessions: two Onyxia + Hyjal runs (27 Dec 2026), two Barrow Deeps runs
# each on 28 and 30 Dec. Excludes duplicate log perspectives, buffs and hits.
# This snapshot only weights editorial choices. Never use it for fills, bids
# or extrapolating a player's quote to a whole guild.
FLASKS = {13512: 60, 13511: 33, 274274: 22, 13510: 11, 274275: 10, 274273: 1, 274276: 0}
EXPLOSIVES = {
    10646: 280,
    18641: 172,
    260814: 35,
    15993: 5,
    18588: 4,
    260817: 2,
    260816: 1,
}
MONGOOSE = 13452
DEMON = 9224
FOCUS = {MONGOOSE: 539, DEMON: 54, **FLASKS, **EXPLOSIVES}
# One additional saving may surface from other high-cost raid supplies.
EXTRAS = {
    3826: 81,
    6373: 74,
    7676: 102,
    9206: 208,
    9264: 101,
    12404: 70,
    13442: 91,
    13443: 24,
    13446: 89,
    13455: 14,
    21151: 324,
    247755: 84,
    250329: 207,
    250333: 139,
    250335: 166,
    250337: 44,
    250338: 4,
    250340: 5,
    250343: 84,
    250943: 159,
    250955: 29,
    18262: 121,
    13444: 551,
    20520: 190,
    250341: 424,
    13454: 316,
    250937: 301,
    12820: 177,
}
USAGE = FOCUS | EXTRAS

# Prefer item-specific guild art, then a relevant guild category. Never
# substitute a made-up emoji ID or send an unresolved Discord shortcode.
ALIASES = {
    **{i: ("engineering",) for i in EXPLOSIVES},
    10646: ("sappercharge", "sapper", "engineering"),
    DEMON: ("demonslaying", "demonpot", "alchemy"),
    13444: ("manapotion", "manapot", "mmp"),
    13446: ("healthpotion", "healingpot", "healthpot"),
    13452: ("mongoose",),
    13456: ("gfrpp", "frostprot"),
    13457: ("gfpp", "fireprot"),
    13458: ("gnpp", "natureprot"),
    13459: ("gspp", "shadowprot"),
    13460: ("ghpp", "holyprot"),
    13461: ("gapp", "arcaneprot"),
    18262: ("sharpeningstone", "blacksmithing"),
    12359: ("mining",),
    14256: ("tailoring",),
    14342: ("tailoring",),
    14344: ("enchanting",),
    **{i: ("herbalism",) for i in (13463, 13464, 13465, 13466, 13467, 13468)},
}
CATEGORIES = {
    "Protection potions": ("protectionpotion", "potion", "pots", "alchemy"),
    "Combat potions": ("combatpotion", "potion", "pots", "alchemy"),
    "Flasks": ("flask", "flasks", "alchemy"),
    "Food": ("food", "cooking"),
    "Elixirs": ("elixir", "alchemy"),
    "Weapon buffs": ("weaponbuff", "imbue", "enchanting"),
}


def normal(name):
    return re.sub("[^a-z0-9]", "", name.casefold())


def guild_labels(icons, names, essentials):
    available = {normal(k): v for k, v in (icons or {}).items()}
    categories = {i: title for title, ids in essentials.items() for i in ids}

    def icon(*keys):
        for key in keys:
            for prefix in ("", "hyped", "wow"):
                if value := available.get(prefix + normal(key)):
                    return value + " "
        return ""

    def label(item, qty, *, linked=False):
        name = names[item]
        keys = [name, f"item{item}", str(item), *ALIASES.get(item, ())]
        if name.endswith(" Potion"):
            keys.append(name.removesuffix(" Potion") + " Pot")
        if name.startswith("Flask of "):
            keys.append(name.removeprefix("Flask of ").removeprefix("the ") + " Flask")
        keys.extend(CATEGORIES.get(categories.get(item), ()))
        if linked:
            return f"{icon(*keys)}[{name}](https://www.wowhead.com/forever/item={item})"
        return f"{icon(*keys)}**{qty} × {name}**"

    return icon, label


def bounds(row, qty):
    """Bound older research quotes using only the advertised quantity bands."""
    if "levels" in row:
        cost = depth.quote(row["levels"], qty)
        return (cost, cost) if cost else None
    low = row.get("price")
    if not low or row.get("units", 0) < qty:
        return None
    if qty == 1:
        return low, low
    # The first unit is at the low. Charge remaining units at the upper
    # edge of each band. Never assume a full stack at the cheapest price.
    cost, seen = low, 1
    for pct, count in zip((101, 105, 110, 120), row.get("depth", ())):
        take = max(0, min(qty, count) - seen)
        cost += take * floor(low * pct / 100)
        seen += take
        if seen == qty:
            return low * qty, cost
    return None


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


def recent_lots(c, stamp, sizes, local):
    """Compare equal quantities over the prior week, at most one observation per hour."""
    costs = {i: {} for i in sizes}
    windows = {i: {} for i in sizes}
    earlier = {}
    rows = c.execute(
        """select t,data from lab_frames where kind='focus' and f='commodities'
        and t>=? and t<? order by t""",
        (stamp - 7 * lab.DAY, stamp),
    )
    for t, data in rows:
        book = lab.decode(data)
        dt = datetime.fromtimestamp(t, UK)
        if abs(stamp - t - 3 * lab.HOUR) <= 900:
            earlier = book
        for item, qty in sizes.items():
            row = book.get(str(item), {})
            interval = bounds(row, qty)
            if interval is None:
                continue
            costs[item][t // lab.HOUR] = interval
            if dt.date() >= local.date() or dt.hour not in (12, 13, 14, 18, 19, 20):
                continue
            # Pay the upper bound to acquire a lot. For resale, use the
            # lowest competing ask, never a depth-weighted purchase price.
            entry, exit_asks = windows[item].setdefault(dt.date(), ({}, {}))
            if dt.hour < 15:
                entry[dt.hour] = interval[1]
            else:
                low = row["levels"][0][0] if row.get("levels") else row["price"]
                exit_asks[dt.hour] = low
    usual = {
        i: (
            floor(median(lo for lo, _ in v.values())),
            ceil(median(hi for _, hi in v.values())),
        )
        for i, v in costs.items()
        if len(v) >= 12
    }
    return usual, windows, earlier


def watch_window(windows, current, sizes, money, label):
    """Historical screen only. No fill probabilities inferred from price changes."""
    candidates = []
    for item, days in windows.items():
        if not current[item]:
            continue
        qty = sizes[item]
        gains, ceilings, purchases = [], [], []
        for entries, exits in days.values():
            if len(entries) < 2 or len(exits) < 2:
                continue
            raw = ceil(median(entries.values()))
            # Stress the evening ask by 5% before applying the AH cut.
            sale = floor(median(exits.values()) * 95 / 100)
            proceeds = depth.net(sale, qty)
            gains.append(proceeds - depth.cost(raw))
            purchases.append(raw)
            budget = min(depth.CAP, proceeds * 100 // 108)
            ceilings.append((budget * 100 // 101) * 100 // 101)
        n = len(gains)
        wins = sum(g > 0 for g in gains)
        if n < 5 or wins * 5 < n * 4:
            continue
        limit = floor(median(ceilings))
        if limit <= 0 or current[item] > depth.CAP:
            continue
        # Only flag a pattern when the median historical acquisition lot
        # would have cleared the same 8% return requirement.
        if median(purchases) > limit:
            continue
        candidates.append(
            (item in FOCUS, median(gains), wins / n, item, limit, wins, n)
        )
    if not candidates:
        return None
    _, _, _, item, limit, wins, n = max(candidates)
    return (
        f"{label(item, sizes[item])} · {money(current[item])} now · check at noon for {money(limit)} or less\n"
        f"On {wins}/{n} days the 12–3pm price left a margin after fees even at 5% below "
        "the 6–9pm asking price. Sales unconfirmed."
    )


def book_levels(c, item):
    return depth.levels(
        c.execute(
            """select p,q from live where item=? and f='commodities'
        and p>0 and q>0 order by p limit 100""",
            (item,),
        )
    )


def investments(c, stamp, names, money, label, excluded):
    """Only promote a positive estimated return from current depth trials."""
    row = c.execute(
        """select data from lab_state where f='commodities' and t=?
        and not exists(select 1 from lab_errors where f='commodities')""",
        (stamp,),
    ).fetchone()
    if not row:
        return []
    picks = []
    for plan in sorted(
        lab.decode(row[0]).get("plans", {}).values(), key=profit.rank, reverse=True
    ):
        ev = plan.get("ev") or 0
        if (
            ev <= 0
            or plan["trials"] < profit.MIN_TRIALS
            or plan.get("t") != stamp
            or not plan.get("group", "").startswith("depth:")
        ):
            continue
        item, qty = int(plan["item"]), plan["qty"]
        if item in excluded or item not in names or plan.get("raw") is None:
            continue
        raw = depth.quote(book_levels(c, item), qty)
        if (
            raw != plan["raw"]
            or raw > plan["max_raw"]
            or depth.cost(raw) != plan["cost"]
        ):
            continue
        picks.append(
            f"{label(item, qty)} · {money(raw)} now · pay up to {money(plan['max_raw'])} total\n"
            f"Target {money(plan['target'])} each. Estimated net **+{money(ev)}** "
            f"({ev / plan['cost']:.1%}) at today’s ask. {plan['wins']}/{plan['trials']} similar lots sold in simulation."
        )
        if len(picks) == 2:
            break
    return picks


def featured(current, usual, sizes, usage):
    """Give each priority a slot. Rank within it by the impact of a price move."""

    def rank(i):
        total = current[i]
        low, high = usual.get(i, (total, total))
        discounted = total * 10 <= low * 9
        expensive = total * 10 >= high * 11
        change = max(low - total, total - high, 0)
        # Volume is only a ranking weight. Published amounts always use
        # the tier-by-tier price for the quantity shown.
        weight = usage.get(i, 0) / sizes[i]
        return (
            weight > 0,
            discounted,
            expensive,
            (change if discounted or expensive else total) * weight,
        )

    selected = []
    for group in ((MONGOOSE,), FLASKS, (DEMON,), EXPLOSIVES):
        available = sorted((i for i in group if current.get(i)), key=rank, reverse=True)
        if available:
            selected.append(available[0])
        if len(available) > 1 and (group is FLASKS or rank(available[1])[1]):
            selected.append(available[1])
    extras = [
        i
        for i in usage
        if i not in FOCUS and current.get(i) and (rank(i)[1] or not selected)
    ]
    if extras:
        selected.append(max(extras, key=rank))
    return selected


def raid_calls(
    items, current, usual, sizes, asks, old, close, money, label, usage=USAGE
):
    buys, highs, watch = [], [], []
    for i in items:
        total, qty = current[i], sizes[i]
        line = f"{label(i, qty)} · {money(total)}"
        if i in usual:
            low, high = usual[i]
            if total * 10 <= low * 9:
                saving = low - total
                qualifier = "at least " if high != low else ""
                note = f"Save {qualifier}**{money(saving)}** ({floor(saving*100/low)}%) against the median."
                buys.append(
                    (i in FOCUS, saving * usage.get(i, 0) / qty, f"{line} · {note}")
                )
                continue
            if total * 10 >= high * 11:
                price, ahead = asks[i][0]
                note = f"Wait for {money(high)} or less for the lot."
                if price * qty * 10 >= high * 11:
                    note += f" {ahead:,} listed at {money(price)}. A sale there nets {money(depth.net(price, 1))} each after the cut."
                highs.append(f"{line}\n{note}")
                continue
            limit = low * 9 // 10
            if limit:
                line += f" · buy at {money(limit)} or less"
        elif close and (prev := bounds(old.get(str(i), {}), qty)):
            low, high = prev
            if total < low or total > high:
                verb, change = (
                    ("down", low - total) if total < low else ("up", total - high)
                )
                bound = "at least " if low != high else ""
                line += (
                    f" · {verb} {bound}{money(change)} since yesterday at {close:%H:%M}"
                )
        if len(asks[i]) > 1 and asks[i][0][1] < qty:
            price, count = asks[i][0]
            line += f" · only {count} at {money(price)}"
        watch.append(line)
    return [row for _, _, row in sorted(buys, reverse=True)], highs, watch


def opening(path, now, essentials, names, money, icons=None):
    icon, label = guild_labels(icons, names, essentials)
    local = datetime.fromtimestamp(now, UK)
    excluded = set(essentials["Protection potions"]) | {9036, 250954}
    with store.db(path) as c:
        c.execute("begin")
        stamps = dict(c.execute("select f,stamp from feed"))
        if any(
            f not in stamps or not 0 <= now - stamps[f] <= store.MAX_INTERVAL
            for f in ("items", "commodities")
        ):
            return None
        usage, _ = market_usage.weights(c, now, USAGE)
        sizes = {
            i: 1 if i in FLASKS else 5
            for i in sorted(FOCUS.keys() | usage.keys())
            if i in names
        }
        t = stamps["commodities"]
        stamp = datetime.fromtimestamp(t, UK)
        close, old = previous_close(c, local)
        asks = {i: book_levels(c, i) for i in sorted(sizes)}
        current = {i: depth.quote(asks[i], n) for i, n in sizes.items()}
        if not any(current.values()):
            return None
        usual, windows, earlier = recent_lots(c, t, sizes, local)
        trades = investments(c, t, names, money, label, excluded)

    items = featured(current, usual, sizes, usage)
    buys, highs, limits = raid_calls(
        items, current, usual, sizes, asks, old, close, money, label, usage
    )
    sections = []
    if buys:
        sections.append((icon("check") + "Stock up for raid", buys))
    if limits:
        sections.append(("Raid watchlist", limits))
    if highs:
        sections.append((icon("pepepinch") + "Wait or sell spares", highs))
    if trades:
        sections.append((icon("ogrecoin", "coin") + "72h resale picks", trades))
    else:
        watch = watch_window(windows, current, sizes, money, label)
        if watch:
            sections.append((icon("telescope") + "Price pattern · watch only", [watch]))

    header = f"**{icon('hypedrosterlogo', 'hypedlogo')}Ogre’s market open · {local:%a} {local.day} {local:%b}**"
    notes = [f"EU PvP Horde · {stamp:%H:%M} UK"]
    # An intraday drop can be worth reporting even when the item is
    # still expensive relative to the week. Never call it a buy by itself.
    drops = []
    for i in items:
        qty = sizes[i]
        row = earlier.get(str(i), {})
        prev = bounds(row, qty)
        if not prev or not current[i]:
            continue
        low, high = prev
        if current[i] * 5 <= low * 4:
            drops.append((low - current[i], i, low, high))
    if drops:
        saving, i, low, high = max(drops)
        qualifier = "at least " if low != high else ""
        header += (
            f"\n{label(i, sizes[i])} · **{money(current[i])}** now, "
            f"down {qualifier}{money(saving)} ({floor(saving*100/low)}%) in about three hours."
        )
        if i in usual and current[i] > usual[i][1]:
            premium = (current[i] - usual[i][1]) * 100 // usual[i][1]
            if premium:
                header += f" Still at least {premium}% above the recent median."
    elif buys:
        header += "\nMorning, Hyped. These are the biggest savings on the supplies we use most."
    if any(i in usual for i in items):
        notes.append("Up to 7 days of prices · buy targets 10% below median")
    if trades:
        notes.append("Simulated net includes costs and 72h write-offs")
    footer = "-# " + " · ".join(notes) + " · Check `/price`"
    # Include the first call in each section before adding secondary picks.
    selected = [[] for _ in sections]

    def render():
        body = [
            f"**{title}**\n" + "\n".join(lines)
            for (title, _), lines in zip(sections, selected)
            if lines
        ]
        return "\n\n".join([header, *body, footer])

    for rank in range(max(len(rows) for _, rows in sections)):
        for (_, rows), lines in zip(sections, selected):
            if rank < len(rows):
                lines.append(rows[rank])
                if len(render().encode("utf-16-le")) > 4000:
                    lines.pop()
    return render()
