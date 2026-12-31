"""Forward-only resale trials. Every price and balance is in copper.

One independent trial per item at a time. Freeze the decision at observation,
fill on the next snapshot, then wait the full follow-up before learning even
from an early success. This avoids preferentially learning quick wins.
"""

import math
from statistics import median

from . import market_depth as depth
from .market_depth import CAP, entry, net

HOUR = 3600
WINDOW = 72 * HOUR
MIN_TRIALS = 20


def settle(trials, t, book, continuous):
    history = trials.setdefault("history", [])
    active = trials.setdefault("active", {})
    for key, p in list(active.items()):
        row = book.get(key)
        if not continuous:
            del active[key]
            continue
        if "opened" not in p:
            fill = entry(row, p, t)
            if not fill:
                del active[key]
                continue
            p.update(fill)
            continue
        age = t - p["opened"]
        if "exit_hours" not in p and 0 < age <= WINDOW and depth.exit_seen(row, p):
            p["exit_hours"] = max(1, round(age / HOUR))
        if age >= WINDOW:
            if p.get("rate") is not None:
                # Evaluate the frozen, pre-entry estimate at actual paper cost.
                stats = trials.setdefault(
                    "evaluation",
                    {"n": 0, "estimated": 0, "actual": 0, "absolute": 0, "flat": 0},
                )
                gross = net(p["target"], p["qty"])
                predicted = math.floor(p["rate"] * gross) - p["cost"]
                actual = (gross if "exit_hours" in p else 0) - p["cost"]
                stats["n"] += 1
                stats["estimated"] += predicted
                stats["actual"] += actual
                stats["absolute"] += abs(predicted - actual)
                stats["flat"] += abs(actual)
            history.append([t, p["group"], key, p.get("exit_hours", 0)])
            del active[key]
    trials["history"] = [h for h in history if t - h[0] < 56 * 24 * HOUR]


def candidate(key, row, t, history):
    if not (
        row["comparable"]
        and row["partial"]
        and row.get("prior")
        and row.get("levels")
    ):
        return None
    price = row["price"]
    risk = row["noise"]
    target = math.floor(
        min(row["prior"] * (1 - min(0.15, risk / 2)), price * 140 / 100)
    )
    lot = depth.lot(row, target=target)
    if not lot or lot["raw"] * 10 > row["prior"] * 9 * lot["qty"]:
        return None
    qty, cost = lot["qty"], lot["cost"]
    average = lot["raw"] / qty
    discount = 1 - average / row["prior"]
    proceeds = net(target, qty)
    ceiling = min(CAP, proceeds * 100 // 108)
    turnover = row["partial"] / row["units"]
    group = f"depth:{int(turnover >= 0.01)}:{int(target >= average * 1.25)}"
    samples = [h for _, g, _, h in history if g == group]
    local = [h for _, g, k, h in history if k == key and g == group]
    wins = [h for h in samples if h]
    # Pool across comparable trades. Shrink item results toward other items,
    # using a neutral Beta(1,1) prior for peers. Never train on open trades.
    peers = (len(wins) - sum(map(bool, local)) + 1) / (len(samples) - len(local) + 2)
    rate = (sum(map(bool, local)) + 10 * peers) / (len(local) + 10)
    ready = len(samples) >= MIN_TRIALS
    ev = math.floor(rate * proceeds) - cost if ready else None
    if ev is not None and ev > 0:
        ceiling = min(ceiling, math.floor(rate * proceeds) - 1)
    # Reverse the two rounded allowances on the whole order.
    max_raw = min((ceiling * 100 // 101) * 100 // 101, math.floor(row["prior"] * 0.9 * qty))
    margin = proceeds / cost - 1
    score = round(
        25 * min(discount / 0.35, 1)
        + 20 * min(turnover / 0.03, 1)
        + 15 * min(row["depth"][0] / 100, 1)
        + 15 * max(0, 1 - risk / 0.15)
        + 15 * min(margin / 0.25, 1)
        + (10 * rate if ready else 0)
    )
    return {
        "item": key,
        "t": t,
        "group": group,
        "max_buy": max_raw // qty,
        "max_raw": max_raw,
        "qty": qty,
        "target": target,
        "score": score,
        "cost": cost,
        "raw": lot["raw"],
        "profit": proceeds - cost,
        "ev": ev,
        "rate": rate if ready else None,
        "trials": len(samples),
        "wins": len(wins),
        "hours": round(median(wins)) if len(wins) >= 5 else None,
    }


def update(state, t, book, continuous):
    trials = state.setdefault("trials", {"start": t})
    trials.setdefault("depth_start", t)
    trials["as_of"] = t
    settle(trials, t, book, continuous)
    plans = {}
    if continuous:
        for key, row in book.items():
            plan = candidate(key, row, t, trials["history"])
            if plan:
                plans[key] = plan
                trials["active"].setdefault(key, plan.copy())
    state["plans"] = plans


def rank(plan):
    return (
        plan["ev"] if plan["ev"] is not None else -math.inf,
        plan["score"],
        plan["profit"],
    )
