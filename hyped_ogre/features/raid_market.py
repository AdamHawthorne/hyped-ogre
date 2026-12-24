"""Raid board category timing. All clock hours are Europe/London."""

from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

UK = ZoneInfo("Europe/London")
# Forever item IDs. The gear shortlist includes both raid and pre-raid BiS,
# scoped to the specs in Wowhead's Forever /guide/classes/*/*/bis-gear.
NAMES = {
    11737: "Libram of Voracity",
    11733: "Libram of Constitution",
    11736: "Libram of Resilience",
    11734: "Libram of Tenacity",
    11732: "Libram of Rumination",
    18332: "Libram of Rapidity",
    18333: "Libram of Focus",
    18334: "Libram of Protection",
    11754: "Black Diamond",
    18335: "Pristine Black Diamond",
    13926: "Golden Pearl",
    7080: "Essence of Water",
    7082: "Essence of Air",
    12640: "Lionheart Helm",
    18405: "Belt of the Archmage",
    1443: "Jeweled Amulet of Cainwyn",
    15063: "Devilsaur Gauntlets",
    15062: "Devilsaur Leggings",
    19050: "Mantle of the Timbermaw",
}
# Additional recommendations from Forever class enchant/consumable guides.
# Keep this display selection independent of the collector's research set.
ADDITIONS = {
    "Flasks": (13513,),
    "Elixirs": (250338, 250348, 9206, 9179, 9088, 247755, 250336),
    "Weapon buffs": (8928, 8985, 12643, 12404, 277499),
    "Combat potions": (9224, 250955, 250953, 250951, 250950),
    "Protection potions": (250954,),
    "Raid utility": (260814, 18641, 21151, 246948, 20008),
}


def categories(essentials):
    return {
        **{title: essentials[title] + extra for title, extra in ADDITIONS.items()},
        "Enchant materials": (
            14344,
            16203,
            16204,
            12811,
            16202,
            14343,
            13926,
            12803,
            7078,
            7080,
            7082,
        ),
    }


def clock(hour, minute=0):
    minutes = f":{minute:02}" if minute else ""
    return f"{hour % 12 or 12}{minutes}{'am' if hour < 12 else 'pm'}"


def _windows(series, end):
    """Compare a fixed basket of displayed items, each relative to its own median.

    Require three distinct dates at every hour for recurring windows. Otherwise
    use the latest day's observed extremes. Never impute missing hours.
    """
    daily = []
    recent = []
    for points in series:
        prices = {}
        last = {}
        for t, p in points:
            dt = datetime.fromtimestamp(t, UK)
            prices.setdefault(dt.hour, {})[dt.date()] = p
            if t > end - 86400:
                last[dt.hour] = p
        daily.append(
            {
                hour: median(days.values())
                for hour, days in prices.items()
                if len(days) >= 3
            }
        )
        recent.append(last)
    for recurring, baskets in ((True, daily), (False, recent)):
        hours = set.intersection(*(set(r) for r in baskets)) if baskets else set()
        if len(hours) < (24 if recurring else 6):
            continue
        bases = [median(row[h] for h in hours) for row in baskets]
        index = {
            h: median(row[h] / base for row, base in zip(baskets, bases, strict=True))
            for h in sorted(hours)
        }
        low = min(index, key=index.get)
        high = max(index, key=index.get)
        if index[high] / index[low] < 1.01:
            return None, None, recurring
        return low, high, recurring
    return None


def best_buy(points, end):
    result = _windows([points], end)
    if result is None:
        return "Pending"
    low, _, recurring = result
    if low is None:
        return "No clear pattern"
    return f"{clock(low)} UK" + ("" if recurring else " (24h low)")


def timing(series, end):
    result = _windows(series, end)
    if result is None:
        return "Timing pending"
    low, high, recurring = result
    if low is None:
        return "Prices steady"
    if recurring:
        return f"Buy: {clock(low)} · Sell: {clock(high)}"
    return f"Low: {clock(low)} · High: {clock(high)}"


def rank(ids, available, coverage, sales):
    """Cover more specs before repeating a popular option for the same builds."""
    choices = [i for i in ids if i in available]
    covered = set()
    while choices:
        item = max(
            choices,
            key=lambda i: (
                len(coverage.get(i, set()) - covered),
                sales.get(i, 0),
                len(coverage.get(i, set())),
            ),
        )
        yield item
        choices.remove(item)
        covered.update(coverage.get(item, ()))
