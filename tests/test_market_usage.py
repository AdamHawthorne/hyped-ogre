"""Completed raid archives and WCL-shaped fixtures. No live API or Discord posts."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from hyped_ogre.features import market, market_usage as usage, market_store as store

NOW = 1798750800
URL = "https://forever.warcraftlogs.com/reports/"


def row(ident, offset=0, n=10):
    return dict(
        start=NOW - 7200 - offset,
        first=NOW - 7100 - offset,
        signature=ident,
        counts={"18641": n},
    )


class RaidWeights(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "market.db"
        self.raids = Path(tmp.name) / "raids.db"
        store.maintain(self.db, 113)
        c = sqlite3.connect(self.raids)
        self.addCleanup(c.close)
        self.conn = c
        c.execute(
            "create table raids(raid_id integer primary key, raid_at, archived_at, wcl_url, second_wcl_url)"
        )
        c.execute(
            "insert into raids values(1,datetime(?,'unixepoch'),null,?,?)",
            (NOW - 7200, URL + "ReportAA#fight=3", URL + "ReportBB"),
        )
        c.commit()
        self.client = MagicMock(configured=True)

    async def test_archive_split_restart_and_retry(self):
        async def run(now=NOW):
            return await usage.sync(self.db, self.raids, self.client, now)

        with patch.object(usage, "download", new_callable=AsyncMock) as dl:
            dl.side_effect = [row("team1"), TimeoutError(), row("team2", 1)]
            self.assertIn("fallback", await run())
            dl.assert_not_awaited()
            self.conn.execute("update raids set archived_at='done'")
            self.conn.execute(
                "insert into raids select 2,raid_at,archived_at,wcl_url,? from raids where raid_id=1",
                ("https://example.org/reports/FakeLink",),
            )
            self.conn.commit()
            self.assertIn("1 pending", await run())
            self.assertIn("1 WCL", await run(NOW + 59))
            self.assertEqual(dl.await_count, 2)
            self.assertIn("2 WCL", await run(NOW + 301))
            self.assertIn("2 WCL", await run(NOW + 321))
            self.assertEqual(
                [r.args[1] for r in dl.await_args_list],
                ["ReportAA", "ReportBB", "ReportBB"],
            )
            with store.db(self.db) as c:
                self.assertEqual(usage.weights(c, NOW, {}), ({18641: 20}, 2))
            dl.side_effect = [TimeoutError(), TimeoutError()]
            self.assertIn("2 WCL", await run(NOW + 4200))
            self.assertIn("fallback", await run(NOW + usage.AGE))

    def test_six_distinct_recent_reports(self):
        cache = {str(i): row(str(i), i * 100, n=i + 1) for i in range(8)}
        cache["another-perspective"] = row("0", 2)
        cache["future"] = row("f", -10000)
        cache["old"] = row("o", usage.AGE)
        self.assertEqual(
            [r["signature"] for r in usage.selected(cache, NOW)], list("012345")
        )

    async def test_casts_only_across_pages(self):
        report = dict(
            startTime=10000,
            endTime=20000,
            fights=[
                dict(
                    encounterID=12,
                    startTime=500,
                    inProgress=False,
                    friendlyPlayers=[1, 3],
                )
            ],
            masterData=dict(
                actors=[
                    dict(id=i, type="Player" if i != 3 else "Pet", name=f"Player{i}")
                    for i in (1, 2, 3)
                ]
            ),
        )
        use = dict(type="cast", sourceID=1, timestamp=300, abilityGameID=17538)
        first = dict(
            events=dict(
                data=[
                    use,
                    dict(use, type="applybuff"),
                    dict(use, sourceID=2),
                    dict(use, sourceID=3),
                    dict(use, abilityGameID=17543),
                ],
                nextPageTimestamp=300,
            )
        )
        last = dict(
            events=dict(
                data=[use, dict(use, timestamp=720, abilityGameID=13241)],
                nextPageTimestamp=None,
            )
        )
        query = AsyncMock(side_effect=[report, first, last])
        data = await usage.fetch("ReportAA", query)
        self.assertEqual(data["counts"], {"13452": 1, "10646": 1})
        self.assertNotIn("Player1", json.dumps(data))
        self.assertEqual(query.await_args.args[1]["left"], 300)
        with self.assertRaises(usage.WCLReportError):
            await usage.fetch("ReportAA", AsyncMock(side_effect=[report, first, first]))

    async def test_new_weights_drive_both_boards_and_evening_default(self):
        with store.db(self.db) as c:
            c.executemany(
                "insert into feed(f,stamp) values(?,?)",
                [(f, NOW - 600) for f in market.FEEDS],
            )
            c.executemany(
                "insert into live values('commodities',?,?,?,?)",
                [
                    (1, 10646, 20, 100),
                    (2, 18641, 1, 100),
                    (3, 18641, 4, 150),
                    (4, 13457, 50, 1),
                ],
            )
        self.assertIn("Goblin Sapper", market.opening_text(self.db, NOW))
        store.setting(self.db, usage.KEY, json.dumps({"ReportAA": row("new")}))
        opening = market.opening_text(self.db, NOW)
        self.assertIn("Dense Dynamite", opening)
        self.assertIn("7s", opening)
        self.assertNotIn("Goblin Sapper", opening)
        title, body = market.raid_brief(
            self.db, NOW, {"engineering": "<:engineering:123>"}
        )
        self.assertEqual(title, "## Raid consumes")
        self.assertTrue(
            body.startswith("**<:engineering:123> Engineering**\n• [Dense Dynamite]")
        )
        self.assertNotIn("**Alchemy", body)
        self.assertNotIn("**Misc", body)
        self.assertIn("1 listed · 10 used", body)
        self.assertNotIn("Protection", body)
        cog = object.__new__(market.Market)
        cog.path = self.db
        cog.room = market.ROOM
        cog.last_board = None
        channel = MagicMock()
        channel.send = AsyncMock(return_value=MagicMock(id=88))
        store.setting(self.db, "enabled", 1)
        with patch.object(market.time, "time", return_value=NOW), patch.object(
            market, "slot", return_value="2026-12-31-21"
        ):
            await cog.publish_board(channel)
            await cog.publish_board(channel)
        channel.send.assert_awaited_once()
        self.assertIsInstance(
            channel.send.await_args.kwargs["view"], market.discord.ui.LayoutView
        )
        self.assertEqual(store.setting(self.db, "board_v2"), 1)
