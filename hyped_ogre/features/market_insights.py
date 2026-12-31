"""Read-only interpretation of the auction lab's recorded observations."""

import math
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from zoneinfo import ZoneInfo

from . import market_depth as depth
from . import market_lab as lab
from . import market_profit as profit
from .market_store import MAX_INTERVAL

LABELS = {
    "median": "Median recovery",
    "model": "24h model",
    "profit": "Net profit model",
}

MIN_SCORES = 500
MIN_HISTORY = 12


@dataclass(frozen=True)
class Reading:
    item: int
    feed: str
    stamp: int
    price: float
    depth: int
    units: int
    partial: int
    comparable: bool
    usual: float | None
    samples: int
    forecast: float | None
    supply_move: float | None = None
    lot: dict | None = None

    @property
    def move(self):
        return self.price / self.usual - 1 if self.usual else None

    @property
    def break_even(self):
        if self.lot:
            return math.ceil(self.lot["cost"] * 100 / ((100 - depth.CUT_PERCENT) * self.lot["qty"]))
        return None

    @property
    def liquid(self):
        return (
            self.feed == "commodities"
            and self.comparable
            and self.partial > 0
            and self.lot is not None
        )

    def context(self, money):
        if self.usual is None:
            return f"{self.samples}/{MIN_HISTORY} earlier prices recorded. Too early to value this listing."
        if abs(self.move) < 0.01:
            return f"Near its recent median of {money(self.usual)}."
        return f"{abs(self.move):.0%} {'below' if self.move < 0 else 'above'} its recent median of {money(self.usual)}."

    def liquidity(self):
        if self.depth < 10:
            return f"Only {self.depth:,} within 1% of the low. A larger purchase could cost more."
        if not self.comparable:
            return "The last snapshots were too far apart or this is the first observation."
        if self.feed != "commodities":
            return "The item feed cannot distinguish purchases from cancellations."
        if not self.partial:
            return "No partial stack reductions in the latest interval. Resale demand is unclear."
        return f"Surviving stacks shrank by {self.partial:,} units. This suggests demand but does not confirm sales."


def model_read(model):
    """Compare like-for-like outcomes. Never convert error into a probability."""
    n = model["n"]
    if n < MIN_SCORES:
        return f"Learning · {n:,}/{MIN_SCORES} scored forecasts."
    error = model["error"]
    naive = model["naive"]
    if error == naive:
        return f"Tied with predicting no change across {n:,} forecasts."
    if naive == 0:
        return "Predicting no change was exact. Ignore model targets."
    diff = abs(error - naive) / naive
    return f"Across {n:,} forecasts, error was {diff:.1%} {'lower' if error < naive else 'higher'} than predicting no change."


def readings(c, now, item=None):
    """Read each feed independently inside the caller's SQLite snapshot."""
    results = []
    warnings = []
    states = {}
    stamps = dict(c.execute("select f,stamp from feed"))
    failures = dict(c.execute("select f,t from lab_errors"))
    for feed, stamp, data in c.execute("select f,t,data from lab_state order by f"):
        if (
            stamps.get(feed) != stamp
            or feed in failures
            or not 0 <= now - stamp <= MAX_INTERVAL
        ):
            warnings.append(
                f"{feed.capitalize()} research is out of date. Waiting for a fresh snapshot."
            )
            continue
        frames = {
            kind: lab.decode(blob)
            for kind, blob in c.execute(
                "select kind,data from lab_frames where f=? and t=? and kind in ('focus','forecast')",
                (feed, stamp),
            )
        }
        if "focus" not in frames:
            warnings.append(f"Missing {feed} research data.")
            continue
        state = lab.decode(data)
        states[feed] = (stamp, state)
        model = state["models"]["24"]
        trusted = model["n"] >= MIN_SCORES and model["error"] < model["naive"]
        past = c.execute(
            """select data from lab_frames where kind='focus' and f=? and t between ? and ?
                order by abs(t-?) limit 1""",
            (feed, stamp - lab.DAY - 900, stamp - lab.DAY + 900, stamp - lab.DAY),
        ).fetchone()
        previous = lab.decode(past[0]) if past else {}
        for key, row in frames["focus"].items():
            i = int(key)
            if item is not None and i != item:
                continue
            prices = [
                p
                for (p,) in c.execute(
                    """select p from history where item=? and f=?
                and t>=? and t<? and p>0 and q>0""",
                    (i, feed, stamp - 7 * lab.DAY, stamp),
                )
            ]
            yesterday = previous.get(key, {}).get("units")
            forecast = frames.get("forecast", {}).get(key)
            target = None
            if (
                trusted
                and forecast
                and forecast[0] == row["price"]
                and row["comparable"]
            ):
                target = math.floor(forecast[0] * math.exp(forecast[2]["24"]))
            results.append(
                Reading(
                    i,
                    feed,
                    stamp,
                    row["price"],
                    row["depth"][0],
                    row["units"],
                    row["partial"],
                    row["comparable"],
                    median(prices) if len(prices) >= MIN_HISTORY else None,
                    len(prices),
                    target,
                    row["units"] / yesterday - 1 if yesterday else None,
                    depth.lot(row) if feed == "commodities" else None,
                )
            )
    return results, states, warnings


def shortlist(rows):
    # A cheap raid supply can be useful even with no evidence of resale.
    valued = sorted((r for r in rows if r.usual), key=lambda r: (r.move, r.item))
    cheap = [r for r in valued if r.price <= 0.9 * r.usual and r.depth >= 10][:3]
    high = [r for r in reversed(valued) if r.price * 10 >= 11 * r.usual][:3]
    resales = [
        r
        for r in valued
        if r.liquid
        and r.lot["raw"] <= 0.9 * r.usual * r.lot["qty"]
        and r.forecast
        and min(r.forecast, r.usual) >= 1.08 * r.break_even
    ]
    resales.sort(key=lambda r: min(r.forecast, r.usual) / r.break_even, reverse=True)
    return cheap, high, resales[:3]


def overview(rows):
    valued = [r for r in rows if r.usual]
    if not valued:
        return ""
    low = sum(r.price * 10 <= 9 * r.usual for r in valued)
    high = sum(r.price * 10 >= 11 * r.usual for r in valued)
    text = f"{len(valued)} prices compared · {low} at least 10% below median · {high} at least 10% above"
    changes = [r.supply_move for r in valued if r.supply_move is not None]
    if len(changes) >= max(5, len(valued) / 2):
        text += f" Median change in listed supply over 24h is {median(changes):+.0%}."
    return text


def paper_results(state):
    lines = []
    for strategy, a in state.get("accounts", {}).items():
        basis = sum(p["cost"] for p in a["held"].values())
        realised = a["cash"] + basis - lab.CAPITAL
        name = LABELS[strategy]
        closed = a["closed"]
        line = f"**{name}** · {realised / 10000:+.2f}g realised · {len(a['held'])} open"
        if "mark" in a:
            unrealised = a["mark"] - a["cash"] - basis
            line += f" · {unrealised / 10000:+.2f}g unrealised · {a['mark'] / 10000:,.2f}g"
            if "unsupported_units" in a:
                line += " after cut, depth limited"
                if a["unsupported_units"]:
                    line += f" · {a['unsupported_units']} units valued at zero"
            else:
                line += " at lowest ask after cut"
            if "unsupported_units" not in a and a["unpriced"]:
                line += f" · {a['unpriced']} unpriced at zero"
        if closed:
            line += f" · {a['wins']}/{closed} profitable · {a['unsold']} written off"
        elif strategy == "model" and state["models"]["24"]["n"] < MIN_SCORES:
            line += " · waiting for 500 scores"
        else:
            line += " · no closed trades yet"
        lines.append(line)
    return "\n".join(lines)


def item_text(r, money):
    lines = [
        f"**{money(r.price)}** · {r.context(money)}",
        f"{r.depth:,} of {r.units:,} units within 1% of the low.",
        r.liquidity(),
    ]
    if r.supply_move is not None:
        lines.append(f"Buyout supply {r.supply_move:+.0%} since this hour yesterday.")
    if r.forecast is not None:
        lines.append(
            f"24h estimate **{money(r.forecast)}** ({r.forecast / r.price - 1:+.1%})."
        )
    if r.feed == "commodities" and r.usual:
        if not r.lot:
            lines.append("No simulated lot supported by the latest depth and demand data.")
            return "\n".join(lines)
        lines.append(
            f"{r.lot['qty']} units at {money(r.lot['raw'] / r.lot['qty'])} average. "
            f"Simulated break-even **{money(r.break_even)}** per unit."
        )
        if r.forecast is None:
            lines.append("No qualifying 24h price estimate.")
        elif r.forecast < r.break_even:
            lines.append("The estimated price would not cover costs.")
        elif shortlist([r])[2]:
            lines.append(
                "The 24h price forecast clears costs. Check the separate 72h resale evidence."
            )
        elif r.liquid:
            lines.append(
                "The discount or potential return is too small for the shortlist."
            )
    return "\n".join(lines)


def plan_text(state, key, money):
    plan = state.get("plans", {}).get(key)
    if not plan:
        return "No qualifying lot. Waiting for stock, partial reductions and at least 8% upside after costs."
    text = f"Setup {plan['score']}/100 · {plan['qty']} units · maximum average {money(plan['max_buy'])}\nTarget {money(plan['target'])} each · net if sold {money(plan['profit'])} · at risk {money(plan['cost'])}"
    if "raw" in plan:
        text += f"\nQuoted lot {money(plan['raw'])} before costs ({money(plan['raw'] / plan['qty'])} average)"
    text += f"\nSimilar trials · {plan['wins']}/{plan['trials']} simulated exits"
    if plan["hours"]:
        text += f" · median {plan['hours']}h among exits"
    if plan["ev"] is None:
        return (
            text + f"\nResearch only. Waiting for {profit.MIN_TRIALS} completed trials."
        )
    return (
        text
        + f"\nEstimated net including write-offs {plan['ev'] / 10000:+.2f}g · "
        + ("Paper candidate" if plan["ev"] > 0 else "Pass")
    )


def opportunities(state, link, money):
    trials = state["trials"]
    lines = [
        f"Completed trials · {len(trials['history'])} · In progress · {len(trials['active'])}"
    ]
    stats = trials.get("evaluation")
    if stats:
        n = stats["n"]
        lines.append(
            f"{n} scored lots · mean estimated {stats['estimated'] / n / 10000:+.2f}g vs simulated {stats['actual'] / n / 10000:+.2f}g · average error {stats['absolute'] / n / 10000:.2f}g vs {stats['flat'] / n / 10000:.2f}g predicting break-even"
        )
    plans = sorted(state["plans"].values(), key=profit.rank, reverse=True)
    positive = [p for p in plans if (p["ev"] or 0) > 0][:3]
    for p in positive:
        lines.append(
            f"{link(int(p['item']))} · {p['score']}/100 · {p['qty']} × up to {money(p['max_buy'])} average · target {money(p['target'])} · est. net {p['ev'] / 10000:+.2f}g"
        )
    if not positive:
        lines.append("No positive estimated net profit backed by enough trials.")
        for p in sorted(
            (p for p in plans if p["ev"] is None), key=profit.rank, reverse=True
        )[:2]:
            lines.append(
                f"Learning · {link(int(p['item']))} · {p['score']}/100 · {p['trials']}/{profit.MIN_TRIALS} similar trials"
            )
    lines.append(
        "Scores rank setups. Partial reductions suggest demand but cannot confirm sales."
    )
    return "\n".join(lines)


def comparison(c, state):
    start = state["trials"].get("depth_start", state["trials"]["start"])
    # Same opening window and full follow-up for all three accounts.
    through = state["trials"]["as_of"] - profit.WINDOW
    records = c.execute(
        """select strategy,count(*),sum(proceeds-cost),sum(cost)
        from lab_trades where opened>=? and opened<=? group by strategy""",
        (start, through),
    ).fetchall()
    if not records:
        return "Waiting for depth-priced trades to reach 72h."
    lines = [f"Lots opened since <t:{start}:f> with 72h of follow-up"]
    for strategy, n, gain, cost in sorted(
        records, key=lambda row: row[2], reverse=True
    ):
        lines.append(
            f"{LABELS[strategy]} · {n} trades · {gain / 10000:+.2f}g · {gain / cost:+.1%} on spend"
        )
    return "\n".join(lines)


def windows(c, row):
    # Normalise each complete day to its own median before pooling.
    zone = ZoneInfo("Europe/London")
    today = datetime.fromtimestamp(row.stamp, zone).date()
    days = {}
    for t, p in c.execute(
        """select t,p from history where item=? and f=? and t>=? and t<? and p>0 and q>0""",
        (row.item, row.feed, row.stamp - 28 * lab.DAY, row.stamp),
    ):
        dt = datetime.fromtimestamp(t, zone)
        if dt.date() < today:
            days.setdefault(dt.date(), {}).setdefault(dt.hour, []).append(p)
    slots = {}
    sunday = []
    for day, by_hour in days.items():
        if len(by_hour) < 20:
            continue
        hourly = {h: median(values) for h, values in by_hour.items()}
        base = median(hourly.values())
        for h in range(0, 24, 3):
            if all(i in hourly for i in range(h, h + 3)):
                slots.setdefault(h, []).append(
                    median(hourly[i] for i in range(h, h + 3)) / base - 1
                )
        if day.weekday() == 6 and all(i in hourly for i in range(17, 20)):
            sunday.append(median(hourly[i] for i in range(17, 20)) / base - 1)
    moves = {h: median(v) for h, v in slots.items() if len(v) >= 7}
    lines = []

    def clock(h):
        return f"{h % 12 or 12}{'am' if h % 24 < 12 else 'pm'}"

    if len(moves) == 8 and max(moves.values()) > min(moves.values()):
        for label, h in [
            ("Cheapest", min(moves, key=moves.get)),
            ("Highest", max(moves, key=moves.get)),
        ]:
            lines.append(
                f"{label} {clock(h)} to {clock(h + 3)} · {moves[h]:+.1%} vs daily median"
            )
    else:
        lines.append(
            "No distinct daily pattern yet. Each window needs seven days of prices."
        )
    if len(sunday) >= 3:
        lines.append(
            f"Sunday pre-raid 5pm to 8pm · {median(sunday):+.1%} vs daily median over {len(sunday)} Sundays"
        )
    else:
        lines.append(f"Sunday pre-raid · {len(sunday)}/3 Sundays observed")
    return "\n".join(lines)
