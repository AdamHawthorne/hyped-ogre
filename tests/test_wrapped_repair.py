"""Offline checks for the 2026 Floor Inspector correction and in-place edit."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from hyped_ogre.features.characters import wrapped as w, wrapped_events as e
from hyped_ogre.features.characters import wrapped_raids as raids, wrapped_v2 as v
from hyped_ogre.features.characters import wrapped_repair as fix


def event(t, kind, src, dst, spell=0, **extra):
    return dict(timestamp=t, type=kind, sourceID=src, targetID=dst, abilityGameID=spell, **extra)


class HunterEvidence(IsolatedAsyncioTestCase):
    def pull(self):
        return e.Pull(dict(friendlyPlayers=[1, 2], startTime=0, endTime=60000, kill=False),
                      {1, 2}, {1}, {13555})

    def test_real_death_after_feign_and_resurrection_before_feign(self):
        p = self.pull()
        for ev in [event(500, "death", 9, 1), event(3500, "resurrect", 2, 1),
                   event(4000, "death", 9, 1), event(6144, "cast", 1, 9, 13555),
                   event(50000, "death", 9, 1)]:
            p.add(ev)
        rows = p.finish()
        self.assertEqual(rows[1][e.FLOOR], 13000)
        self.assertEqual(rows[1]["deaths"], 2)
        self.assertEqual(rows[1][e.COMEBACK], 1)
        self.assertEqual(rows[2][e.LAST], 1)

    def test_no_pet_or_passive_inference_or_class_exemption(self):
        p = self.pull()
        for ev in [event(100, "death", 9, 1), event(102, "cast", 1, 9, 13555),
                   event(2010, "cast", 7, 9, 13555), event(3000, "damage", 1, 9, 13555),
                   event(3100, "cast", 1, 9, 123), event(4000, "death", 9, 2),
                   event(5100, "cast", 2, 9, 13555)]:
            p.add(ev)
        rows = p.finish()
        self.assertEqual(rows[1][e.FLOOR], 59900)
        self.assertEqual(rows[2][e.FLOOR], 56000)

    async def test_both_streams_agree_across_pages(self):
        r = dict(code="hunter01", startTime=0, endTime=60000, masterData=dict(
            actors=[dict(id=1, type="Player", subType="Hunter"), dict(id=2, type="Player")],
            abilities=[dict(gameID=13555, name="Serpent Sting")]))
        fights = [dict(id=4, friendlyPlayers=[1, 2], startTime=0, endTime=60000, kill=False)]
        self.addCleanup(e._CACHE.clear)
        def page(events, cursor=None):
            return dict(report=dict(code=r["code"], events=dict(data=events, nextPageTimestamp=cursor)))
        for detailed in (False, True):
            query = AsyncMock(side_effect=[
                page([event(1000, "death", 9, 1)], 1500),
                page([event(3144, "cast", 1, 9, 13555),
                      event(5100, "damage", 9, 1, targetResources=dict(hitPoints=1, maxHitPoints=100)),
                      event(59000, "death", 9, 2)])])
            rows, = await e.stream(r, fights, query, detailed)
            self.assertEqual(rows[1][e.FLOOR], 0)
            self.assertEqual(rows[1][e.EDGE], 1)
            self.assertEqual(rows[1][e.LAST], 1)
            self.assertEqual(e.totals({"hunter": [rows[1]] * 10})["hunter"][e.IMMORTAL], 0)
            if not detailed:
                self.assertIn("13555", query.await_args.args[1]["filter"])


class CorrectBoard(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = v.Store(Path(temp.name) / "wrapped.db")
        self.snap = w.Snapshot({"A": {}, "B": {}}, int(time.time()))
        self.store.save(self.snap)
        base = {raids.PULLS: 10, raids.KILLS: 3, raids.HOURS: 1, e.IMMORTAL: 10}
        self.old = {"A": {**base, e.FLOOR: 120, e.PYRO: 7}, "B": {**base, e.FLOOR: 80}}
        self.new = {"A": {**base, e.IMMORTAL: 0}, "B": {**base, e.FLOOR: 80}}
        self.status = "Warcraft Logs: 2 public guild reports checked. Raid events checked."
        for mid, cid in [(22, fix.TARGET), (33, 44), (fix.CUTOFF+1, fix.TARGET)]:
            self.store.bind(mid, cid, self.snap.stamp, raid_rows=self.old, chat_leaders=[["C", 120]])
        channel = MagicMock(spec=discord.TextChannel)
        channel.id = fix.TARGET
        channel.guild = NS(id=v.GUILD_ID, emojis=[])
        self.msg = NS(id=22, author=NS(id=11), guild=channel.guild, channel=channel,
                      embeds=[discord.Embed(title=v.WCL_TITLE)],
                      components=[NS(children=[NS(custom_id="hyped_wrapped_v2:mine")])])
        async def edit(**kwargs):
            self.msg.embeds = [kwargs["embed"]]
        self.msg.edit = AsyncMock(side_effect=edit)
        channel.fetch_message = AsyncMock(return_value=self.msg)
        self.cog = NS(store=self.store, bot=NS(get_channel=lambda cid: channel, user=NS(id=11)),
                      preview_lock=asyncio.Lock())

    async def test_existing_post_and_saved_navigation_only(self):
        with patch.object(raids, "collect", AsyncMock(return_value=(self.new, self.status))) as scan:
            self.assertTrue(await fix.repair(self.cog))
            self.assertTrue(await fix.repair(self.cog))
            scan.assert_awaited_once()
        self.msg.edit.assert_awaited_once()
        self.msg.channel.send.assert_not_called()
        updated = self.store.preview(22, fix.TARGET)
        self.assertEqual(updated.ranking(e.FLOOR), [("B", 80)])
        self.assertEqual(updated.raid_rows["A"][e.PYRO], 7)
        self.assertEqual(updated.chat_leaders, [["C", 120]])
        self.assertEqual(self.store.preview(33, 44).raid_rows, self.old)
        self.assertEqual(self.store.preview(fix.CUTOFF+1, fix.TARGET).raid_rows, self.old)
        self.assertTrue(fix.same_page(self.msg.embeds[0], v.wcl_board(updated)))

    async def test_incomplete_or_wrong_board_never_edits(self):
        for rows, status in [(self.new, "Incomplete"), ({"B": self.new["B"]}, self.status)]:
            with patch.object(raids, "collect", AsyncMock(return_value=(rows, status))):
                await fix.repair(self.cog)
        self.msg.author.id = 9
        with patch.object(raids, "collect", AsyncMock()) as scan:
            await fix.repair(self.cog)
            scan.assert_not_awaited()
        self.msg.edit.assert_not_awaited()
        self.assertEqual(self.store.preview(22, fix.TARGET).raid_rows, self.old)

    async def test_resume_interrupted_edit_without_rescoring(self):
        edit = self.msg.edit
        self.msg.edit = AsyncMock(side_effect=TimeoutError)
        with patch.object(raids, "collect", AsyncMock(return_value=(self.new, self.status))) as scan:
            with self.assertRaises(TimeoutError):
                await fix.repair(self.cog)
            self.msg.edit = edit
            self.assertTrue(await fix.repair(self.cog))
            scan.assert_awaited_once()
            edit.assert_awaited_once()
