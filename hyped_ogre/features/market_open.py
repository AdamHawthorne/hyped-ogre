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

UK = ZoneInfo("Europe/London")
# Prefer item-specific guild art, then a relevant guild category. Never
# substitute a made-up emoji ID or send an unresolved Discord shortcode.
ALIASES = {
    10646: ("sappercharge", "sapper", "engineering"),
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
    18641: ("engineering",),
    18588: ("engineering",),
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

    def label(item, qty):
        name = names[item]
        keys = [name, f"item{item}", str(item), *ALIASES.get(item, ())]
        if name.endswith(" Potion"):
            keys.append(name.removesuffix(" Potion") + " Pot")
        if name.startswith("Flask of "):
            keys.append(name.removeprefix("Flask of ").removeprefix("the ") + " Flask")
        keys.extend(CATEGORIES.get(categories.get(item), ()))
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
        candidates.append((median(gains), wins / n, item, limit, wins, n))
    if not candidates:
        return None
    _, _, item, limit, wins, n = max(candidates)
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


def investments(c, stamp, names, money, label):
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
        if item not in names or plan.get("raw") is None:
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


def raid_calls(current, usual, sizes, asks, money, label):
    buys, highs = [], []
    for i, (low, high) in usual.items():
        total = current[i]
        if not total:
            continue
        qty = sizes[i]
        if total * 10 <= low * 9:
            saving = low - total
            qualifier = "at least " if high != low else ""
            buys.append(
                (
                    saving,
                    f"{label(i, qty)} · {money(total)}\n"
                    f"Save {qualifier}**{money(saving)}** ({floor(saving*100/low)}%) against the median.",
                )
            )
        elif total * 10 >= high * 11:
            # A steep ladder is a reason to wait, not evidence that a
            # seller can get the average price of the full stack.
            price, ahead = asks[i][0]
            note = f"Wait for {money(high)} or less for the lot."
            if price * qty * 10 >= high * 11:
                note += f" {ahead:,} listed at {money(price)}. A sale there nets {money(depth.net(price, 1))} each after the cut."
            highs.append((total - high, f"{label(i, qty)} · {money(total)}\n{note}"))
    return (
        [v for _, v in sorted(buys, reverse=True)[:3]],
        [v for _, v in sorted(highs, reverse=True)[:2]],
    )


def raid_bank(asks, money, label):
    """Price one per raider for a 20-player group. Never combine alternatives."""
    lines = []
    for item in (13457, 13458, 13446, 10646, 13444):
        total = depth.quote(asks.get(item, ()), 20)
        if not total:
            continue
        low, count = asks[item][0]
        line = f"{label(item, 20)} · {money(total)}"
        if total > 20 * low:
            line += f" · only {count} at {money(low)}"
        lines.append(line)
    return lines[:3]


def opening(path, now, essentials, names, money, icons=None):
    icon, label = guild_labels(icons, names, essentials)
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
        asks = {i: book_levels(c, i) for i in sorted(sizes)}
        current = {i: depth.quote(asks[i], n) for i, n in sizes.items()}
        if not any(current.values()):
            return None
        usual, windows, earlier = recent_lots(c, t, sizes, local)
        trades = investments(c, t, names, money, label)

    buys, highs = raid_calls(current, usual, sizes, asks, money, label)
    sections = []
    if buys:
        sections.append((icon("check") + "Stock up for raid", buys))
    if trades:
        sections.append((icon("ogrecoin", "coin") + "72h resale picks", trades))
    else:
        watch = watch_window(windows, current, sizes, money, label)
        if watch:
            sections.append((icon("telescope") + "Price pattern · watch only", [watch]))
    if highs:
        sections.append((icon("pepepinch") + "Wait or sell spares", highs))

    # Include a move only when the entire historical interval supports it.
    moves = []
    for i, qty in sizes.items():
        prev = bounds(old.get(str(i), {}), qty)
        if not prev or not current[i]:
            continue
        low, high = prev
        now_cost = current[i]
        if now_cost * 10 <= low * 9:
            change, verb = low - now_cost, "down"
        elif now_cost * 10 >= high * 11:
            change, verb = now_cost - high, "up"
        else:
            continue
        qualifier = "at least " if high != low else ""
        moves.append(
            (
                change,
                f"{label(i, qty)} · {money(now_cost)} · {verb} {qualifier}{money(change)}",
            )
        )
    if moves and not buys and not highs:
        sections.append(
            (
                f"Since yesterday at {close:%H:%M}",
                [v for _, v in sorted(moves, reverse=True)[:2]],
            )
        )

    limits = []
    if not sections and usual:
        for i in (13444, 13457, 13458, 10646, 13512, 13510, 13511):
            if i in usual and current.get(i):
                limit = usual[i][0] * 9 // 10
                if 0 < limit < current[i]:
                    limits.append(
                        f"{label(i, sizes[i])} · {money(current[i])} now · buy at {money(limit)} or less"
                    )
        if limits:
            sections.append(
                (icon("telescope") + "Watch for 10% below median", limits[:3])
            )

    if not (buys or highs or trades):
        bank = raid_bank(asks, money, label)
        if bank:
            sections.append(("Guild bank · one per raider for 20", bank))
    if not sections:
        quotes = [
            f"{label(i, sizes[i])} · {money(total)}"
            for i, total in current.items()
            if total
        ]
        sections.append(("Raid restock", quotes[:3]))

    header = f"**{icon('hypedrosterlogo', 'hypedlogo')}Ogre’s market open · {local:%a} {local.day} {local:%b}**"
    notes = [f"EU PvP Horde · {stamp:%H:%M} UK"]
    # An intraday drop can be worth reporting even when the item is
    # still expensive relative to the week. Never call it a buy by itself.
    drops = []
    for i, qty in sizes.items():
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
    elif buys or highs:
        discounts = sum(
            bool(current[i]) and current[i] * 10 <= low * 9
            for i, (low, _) in usual.items()
        )
        compared = sum(bool(current[i]) for i in usual)
        if discounts:
            header += f"\nMorning, Hyped. Of {compared} raid supplies, {discounts} came in at least 10% below the usual price."
        elif not trades:
            header += "\nMorning, Hyped. I’d only buy the marked-up supplies if you need them for tonight."
    if buys or highs or limits:
        notes.append("Medians use up to 7 days of prices")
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
