"""Bounded commodity quotes. Prices and costs are integer copper."""

from math import ceil

MAX_UNITS = 100
CAP = 500000
RESERVE_PERCENT = 1
CUT_PERCENT = 5


def levels(rows):
    """Aggregate sorted asks through MAX_UNITS, including the entire last tier."""
    result = []
    seen = 0
    for price, qty, *_ in rows:
        price = ceil(price)
        if result and result[-1][0] == price:
            result[-1][1] += qty
        elif seen >= MAX_UNITS:
            break
        else:
            result.append([price, qty])
        seen += qty
    return result


def quote(asks, qty):
    """Cost before allowances. Never extrapolate the last available price."""
    total = 0
    if 0 < qty <= MAX_UNITS:
        for price, available in asks:
            take = min(qty, available)
            total += take * price
            qty -= take
            if not qty:
                return total
    return None


def spend(unit, qty):
    return (unit * qty * (100 + RESERVE_PERCENT) + 99) // 100


def net(unit, qty):
    return unit * qty * (100 - CUT_PERCENT) // 100


def capacity(row):
    # At most one tenth of supply within 5% of the low. A fill still has
    # to pass the full ladder, frozen budget and demand checks.
    return min(MAX_UNITS, row["depth"][1] // 10)


def cost(raw):
    # Apply 1% adverse execution and the listing reserve once per lot.
    return spend((raw * 101 + 99) // 100, 1)


def lot(row, budget=CAP, target=None):
    """Largest qualifying lot. Only observed partial reductions support demand."""
    if not row["comparable"] or not row.get("levels") or not row["partial"]:
        return None
    qty = min(capacity(row), row["partial"])
    while qty:
        raw = quote(row["levels"], qty)
        if raw is None:
            return None
        total = cost(raw)
        if total <= min(budget, CAP) and (
            target is None or net(target, qty) * 100 >= total * 108
        ):
            return {"qty": qty, "raw": raw, "cost": total}
        qty -= 1
    return None


def entry(row, order, t):
    """All or nothing on the next snapshot, including previously queued orders."""
    if not (row and row["comparable"] and 0 < t - order["t"] <= 5400):
        return None
    qty = order["qty"]
    if qty > capacity(row):
        return None
    raw = quote(row.get("levels", ()), qty)
    if raw is None:
        return None
    if "max_raw" in order and raw > order["max_raw"]:
        return None
    # Legacy orders expressed limits per unit, before or after execution.
    if "limit" in order and raw > order["limit"] * qty:
        return None
    if "max_raw" not in order and "max_buy" in order:
        if (raw * 101 + 99) // 100 > order["max_buy"] * qty:
            return None
    total = cost(raw)
    proceeds = net(order["target"], qty)
    if total > CAP or proceeds * 100 < total * 108:
        return None
    if (order.get("ev") or 0) > 0 and int(order["rate"] * proceeds) <= total:
        return None
    return {"opened": t, "qty": qty, "cost": total, "target": order["target"]}


def exit_seen(row, pos):
    """Require fresh evidence sufficient to clear any queue at the target."""
    if not row or not row["comparable"] or not row.get("levels"):
        return False
    price, available = row["levels"][0]
    target = pos["target"]
    ahead = available if price == target else 0
    return (
        price >= target
        and (row["partial_floor"] or 0) >= target
        and row["partial"] >= ahead + pos["qty"]
    )


def mark(row, qty):
    """Indicative value only. Never treat higher sell listings as bids."""
    if not row or not row["comparable"] or not row.get("levels"):
        return 0, qty
    supported = min(qty, row["partial"], capacity(row))
    return net(row["levels"][0][0], supported), qty - supported
