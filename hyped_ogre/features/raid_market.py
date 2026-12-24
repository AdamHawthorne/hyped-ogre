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
SPECS = {
    12640: "Fury",
    18405: "Frost Mage",
    1443: "Holy Priest",
    15063: "MM Hunter",
    15062: "MM Hunter",
    647: "Fury",
    812: "Holy Priest",
    19050: "Destro Lock",
}
EXTRAS = {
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
    "Arcanum supplies": (
        11737,
        11754,
        18335,
        18333,
        18332,
        18334,
        11733,
        11736,
        11734,
        11732,
    ),
    "BiS & pre-raid BoEs": tuple(SPECS),
}


def timing(series, end):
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
            return "Prices steady"
        if recurring:
            return f"Buy {low:02}:00 · Sell {high:02}:00"
        return f"Low {low:02}:00 · High {high:02}:00"
    return "Timing pending"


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
