"""Private market interpretation using offline SQLite snapshots."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from hyped_ogre.features import market
from hyped_ogre.features import market_insights as insights
from hyped_ogre.features import market_lab as lab
from hyped_ogre.features import market_store as store

T = 1798100000
ITEM = 13457


def sample():
    return insights.Reading(
        ITEM, "commodities", T, 8000, 40, 120, 18, True, 11000, 24, 10500,
        lot={"qty": 4, "raw": 32000, "cost": 32644},
    )


class InsightsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        store.maintain(self.path, 113)

    def seed(self, c, n=600, error=30):
        state = {
            "models": {"24": {"n": n, "error": error, "naive": 40}},
            "accounts": {
                "median": {
                    "cash": lab.CAPITAL - 50000,
                    "held": {"1": {"cost": 40000}},
                    "closed": 2,
                    "unsold": 1,
                    "wins": 1,
                }
            },
        }
        c.execute("insert into feed(f,stamp) values('commodities',?)", (T,))
        c.execute(
            "insert into lab_state values('commodities',?,?)", (T, lab.encode(state))
        )
        focus = {}
        forecasts = {}
        for i, p in [(ITEM, 8000), (14342, 13000)]:
            c.executemany(
                "insert into history values(?,?,?,?,?,?,?)",
                [
                    (i, T - h * 3600, "commodities", 11000, 130, 0, 0)
                    for h in range(1, 13)
                ],
            )
            focus[str(i)] = {
                "price": p,
                "levels": [[p, 40]],
                "depth": [40, 60, 90, 120],
                "units": 120,
                "partial": 18,
                "comparable": True,
            }
            forecasts[str(i)] = [p, [], {"24": 0.25}]
        lab.save(c, "focus", "commodities", T, focus)
        lab.save(c, "forecast", "commodities", T, forecasts)

    def test_selective_and_read_only(self):
        with store.db(self.path) as c:
            self.seed(c)
            edits = c.total_changes
            card = market.lab_report(c, T)
            self.assertIn("Greater Fire Protection Potion", card.fields[0].value)
            self.assertIn("Mooncloth", card.fields[1].value)
            self.assertIn("break-even", card.fields[2].value)
            self.assertIn("25.0% lower", card.fields[3].value)
            self.assertIn("-1.00g realised", card.fields[4].value)
            self.assertIn("1 written off", card.fields[4].value)
            detail = market.lab_report(c, T, ITEM)
            self.assertIn("24h estimate", detail.fields[0].value)
            self.assertIn("below", detail.fields[0].value)
            self.assertLess(len(card), 6000)
            self.assertTrue(all(len(f.value) <= 1024 for f in card.fields))
            self.assertEqual(c.total_changes, edits)

    def test_unreliable_forecasts_are_withheld(self):
        with store.db(self.path) as c:
            self.seed(c, n=499)
            self.assertIsNone(insights.readings(c, T, ITEM)[0][0].forecast)
            self.assertIn("Learning", str(market.lab_report(c, T).to_dict()))
            for error in (40, 41):
                state = {"models": {"24": {"n": 600, "error": error, "naive": 40}}}
                c.execute("update lab_state set data=?", (lab.encode(state),))
                self.assertIsNone(insights.readings(c, T, ITEM)[0][0].forecast)
                self.assertNotIn(
                    "24h estimate **", str(market.lab_report(c, T, ITEM).to_dict())
                )
            self.assertIn("higher", str(market.lab_report(c, T).to_dict()))

    def test_incomplete_capture(self):
        with store.db(self.path) as c:
            self.assertIn("Waiting", market.lab_report(c, T).description)
            self.seed(c)
            self.assertFalse(market.lab_report(c, T + 5401).fields)
            c.execute(
                "insert into lab_errors values('commodities',?,'ValueError')", (T,)
            )
            self.assertFalse(market.lab_report(c, T).fields)
            c.execute("delete from lab_errors")
            c.execute("update feed set stamp=stamp+3600")
            self.assertFalse(market.lab_report(c, T).fields)

    def test_no_resale_on_thin_or_unconfirmed_demand(self):
        row = sample()
        self.assertEqual(insights.shortlist([row])[2], [row])
        for change in (
            {"feed": "items"},
            {"comparable": False},
            {"partial": 0},
            {"depth": 9, "lot": None},
            {"lot": {"qty": 4, "raw": 40000, "cost": 40804}},
            {"forecast": 8500},
            {"forecast": None},
            {"usual": None},
            {"usual": 8200},
        ):
            self.assertFalse(insights.shortlist([replace(row, **change)])[2])
        self.assertIn(
            "would not cover", insights.item_text(replace(row, forecast=8200), str)
        )

    async def test_lab_private_and_raw_still_available(self):
        cog = object.__new__(market.Market)
        cog.path = self.path
        interaction = MagicMock()
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        await market.Market.lab.callback(cog, interaction)
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("embed", interaction.followup.send.await_args.kwargs)
        await market.Market.lab.callback(cog, interaction, details=True)
        self.assertIn("Research", interaction.followup.send.await_args.args[0])
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])

    def test_supply_uses_only_same_item_at_same_hour(self):
        with store.db(self.path) as c:
            self.seed(c)
            lab.save(
                c, "focus", "commodities", T - lab.DAY, {str(ITEM): {"units": 240}}
            )
            card = market.lab_report(c, T, ITEM)
            self.assertIn("-50%", card.fields[0].value)
            self.assertNotIn(
                "yesterday", market.lab_report(c, T, 14342).fields[0].value
            )

    def test_exact_ten_percent_qualifies(self):
        row = replace(sample(), usual=10000, price=9000)
        cheap, high, _ = insights.shortlist([row, replace(row, price=11000)])
        self.assertEqual(len(cheap), 1)
        self.assertEqual(len(high), 1)
