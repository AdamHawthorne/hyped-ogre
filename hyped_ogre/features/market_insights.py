"""Read-only interpretation of the auction lab's recorded observations."""

import math
from dataclasses import dataclass
from statistics import median

from . import market_lab as lab
from .market_store import MAX_INTERVAL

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

    @property
    def move(self):
        return self.price / self.usual - 1 if self.usual else None

    @property
    def break_even(self):
        # Same upper edge of the +1% band and costs as the paper accounts.
        # Use a single unit, including the simulator's copper rounding.
        cost = math.ceil(math.ceil(self.price * 1.01) * (1 + lab.RESERVE))
        return math.ceil(cost / (1 - lab.CUT))

    @property
    def liquid(self):
        return (
            self.feed == "commodities"
            and self.comparable
            and self.partial > 0
            and self.depth >= 10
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
        and r.price <= 0.9 * r.usual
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
        name = "Median recovery" if strategy == "median" else "24h model"
        closed = a["closed"]
        line = f"**{name}** · {realised / 10000:+.2f}g realised · {len(a['held'])} open"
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
        lines.append(f"Simulated break-even **{money(r.break_even)}** per unit.")
        if r.forecast is None:
            lines.append("No qualifying 24h estimate. Hold off on a resale.")
        elif r.forecast < r.break_even:
            lines.append("The estimated price would not cover costs.")
        elif shortlist([r])[2]:
            lines.append(
                "Worth watching for resale. Check the live price and available quantity first."
            )
        elif r.liquid:
            lines.append(
                "The discount or potential return is too small for the shortlist."
            )
    return "\n".join(lines)
