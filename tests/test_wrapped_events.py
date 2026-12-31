from collections import Counter
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from hyped_ogre.features.characters import wrapped as w, wrapped_events as e, wrapped_chat as chat
from hyped_ogre.features.characters import wrapped_raids as r, wrapped_v2 as v


def fight():
    return dict(id=1, friendlyPlayers=[1, 2, 3], size=10, kill=False, inProgress=False,
                encounterID=1084, startTime=0, endTime=60000)


def report():
    return dict(code="public01", fights=[fight()], startTime=r.YEAR_START, endTime=r.YEAR_START+60000,
                masterData=dict(actors=[dict(id=n, name=name, type="Player")
                                       for n, name in enumerate(("Big Snore", "Fu Ming", "Other Main"), 1)]))


def event(t, kind, src, dst, **extra):
    return dict(timestamp=t, type=kind, sourceID=src, targetID=dst, **extra)


class EventTests(IsolatedAsyncioTestCase):
    def test_death_order_dead_time_rez_and_wipe(self):
        p = e.Pull(fight(), {1, 2, 3})
        for ev in [event(1000, "death", 20, 1), event(1000, "death", 20, 1),
                   event(8000, "resurrect", 2, 1), event(9000, "death", 20, 2),
                   event(10000, "death", 20, 3)]:
            p.add(ev)
        rows = p.finish()
        self.assertEqual(rows[1][e.COMEBACK], 1)
        self.assertEqual(rows[1][e.FLOOR], 7000)
        self.assertEqual(rows[2][e.FLOOR], 51000)
        self.assertEqual(rows[1][e.LAST], 1)
        self.assertEqual(rows[2][e.RES], 1)
        self.assertEqual(rows[2][e.COMEBACK], 0)

    def test_combat_resurrection_counts_one_recipient_inside_pull(self):
        p = e.Pull(fight(), {1, 2, 3})
        for t, src, dst in [(20, 1, 2), (20, 1, 2), (30, 2, 2), (40, 99, 2),
                            (50, 1, 99), (60000, 1, 2)]:
            p.add(event(t, "resurrect", src, dst))
        rows = p.finish()
        self.assertEqual(rows[2][e.COMEBACK], 1)
        self.assertEqual(rows[1][e.COMEBACK], 0)
        snap = w.Snapshot({"A": {}}, 1, raid_rows={"A": rows[2]})
        self.assertIn("combat resurrections received", v.wcl_board(snap).description)

    def test_final_death_and_tied_wipe(self):
        for last in (5000, 6000):
            p = e.Pull(fight(), {1, 2, 3})
            for t, actor in [(4000, 1), (5000, 2), (last, 3)]:
                p.add(event(t, "death", 9, actor))
            self.assertEqual(p.finish()[3][e.LAST], int(last == 6000))

    def test_damage_resources_and_success_events(self):
        f = fight()
        f["kill"] = True
        p = e.Pull(f, {1, 2, 3})
        mana = dict(classResources=[dict(type=0, amount=4, max=100)])
        for ev in [
            event(1, "cast", 1, 3, abilityGameID=13241), event(1, "cast", 1, 2, abilityGameID=13241),
            event(2, "interrupt", 1, 20), event(3, "dispel", 1, 3),
            event(4, "damage", 1, 2, amount=20), event(5, "damage", 1, 1, amount=99),
            event(5, "damage", 20, 1, amount=421, sourceIsFriendly=False),
            event(5, "damage", 22, 1, amount=850, sourceIsFriendly=True),
            event(5, "damage", 19, 1, amount=80, sourceIsFriendly=False),
            event(6, "damage", 1, 20, amount=500, targetIsFriendly=False),
            event(7, "damage", 1, 20, amount=700, targetIsFriendly=False),
            event(8, "cast", 1, 1, abilityGameID=11732, resourceActor=1, hitPoints=20, maxHitPoints=100),
            event(10, "cast", 1, 1, abilityGameID=11732, resourceActor=1, hitPoints=4, maxHitPoints=100, **mana),
            event(1000, "death", 20, 2), event(2010, "cast", 1, 1, sourceResources=mana),
            event(20000, "cast", 1, 1, sourceResources=mana)]:
            p.add(ev)
        rows = p.finish()
        self.assertEqual(rows[2]["deaths"], 1)
        for metric in (e.PYRO, e.INTERRUPT, e.DISPEL, e.PANIC, e.EDGE):
            self.assertEqual(rows[1][metric], 1, metric)
        self.assertEqual(rows[1][e.TAKEN], 421)
        self.assertNotIn(e.TAKEN, rows[2])
        self.assertEqual(e.totals({"A": [rows[1], Counter({e.TAKEN: 250})]})["A"][e.TAKEN], 421)
        self.assertEqual(rows[1][e.HIT], 700)
        self.assertEqual(rows[1][e.MANA], 2000)

    def test_rates_minimums_and_zero_deaths(self):
        p = e.Pull(fight(), {1, 2, 3})
        for i in range(100):
            p.add(event(i, "heal", 1, 2, amount=30, overheal=70))
        rows = e.totals({"A": [p.finish()[1]], "B": [Counter()] * 10, "C": [Counter(deaths=1)] * 10})
        self.assertEqual(rows["A"][e.SUPPORT], 3000)
        self.assertEqual(rows["A"][e.HEAL], 30)
        self.assertNotIn(e.IMMORTAL, rows["A"])
        self.assertNotIn(e.SUPPORT, rows["B"])
        snap = w.Snapshot(dict.fromkeys(rows, {}), 1, raid_rows=rows)
        self.assertEqual(snap.ranking(e.IMMORTAL)[0], ("B", 0))
        self.assertIn("**B** · 0.00 deaths", v.wcl_board(snap).description)

    async def test_stream_boundaries_cache_and_reupload(self):
        e._CACHE.clear()
        self.addCleanup(e._CACHE.clear)
        a = report()
        def page(events, cursor=None):
            return {"report": {"code": a["code"], "events": {"data": events, "nextPageTimestamp": cursor}}}
        query = AsyncMock(side_effect=[page([event(10, "death", 9, 1)], 20),
                                       page([event(21, "death", 9, 2)])])
        stats = await e.stream(a, a["fights"], query, False)
        a["fights"][0]["stats"] = stats[0]
        await e.stream(a, a["fights"], query, False)
        self.assertEqual(query.await_count, 2)
        totals = r.summarize([a, a], ["Big Snore", "Fu Ming"])
        self.assertEqual(totals["Fu Ming"][e.FLOOR], 59.979)
        self.assertEqual(totals["Big Snore"][e.FLOOR], 59.99)
        with self.assertRaises(e.WCLReportError):
            await e.stream(a, a["fights"], AsyncMock(return_value=page([], 0)), True)

    async def test_new_wcl_first_then_guild_and_back_after_restart(self):
        snap = w.Snapshot({"Big Snore": {"Fish caught": 12}}, 1, raid_rows={"Big Snore": {e.HIT: 9851}})
        cog = NS(store=NS(preview=lambda *_: snap))
        it = NS(message=NS(id=1, embeds=[v.wcl_board(snap)]), guild=None,
                response=AsyncMock(), channel_id=1, edit_original_response=AsyncMock())
        with patch.object(v, "private_channel", return_value=True):
            await v.Panel(cog).next.callback(it)
            edited = it.edit_original_response.await_args.kwargs
            self.assertEqual(edited["embed"].title, "Hyped Awards")
            self.assertIn("12** fish caught", edited["embed"].description)
            self.assertFalse(edited["view"].previous.disabled)
            self.assertTrue(edited["view"].next.disabled)
            it.message.embeds = [edited["embed"]]
            await v.Panel(cog).previous.callback(it)
            restored = it.edit_original_response.await_args.kwargs
            self.assertEqual(restored["embed"].title, "Hyped Log Awards")
            self.assertIn("9,851", restored["embed"].description)
            self.assertTrue(restored["view"].previous.disabled)
            self.assertFalse(restored["view"].next.disabled)

    async def test_pre_rename_board_navigates_and_picks_up_new_title(self):
        snap = w.Snapshot({"Big Snore": {}}, 1)
        panel = v.Panel(NS(store=NS(preview=lambda *_: snap)))
        old = v.wcl_board(snap)
        old.title = "Warcraft Logs · 2026"
        it = NS(message=NS(id=1, embeds=[old]), guild=None,
                response=AsyncMock(), channel_id=1, edit_original_response=AsyncMock())
        with patch.object(v, "private_channel", return_value=True):
            await panel.next.callback(it)
            guild_page = it.edit_original_response.await_args.kwargs["embed"]
            self.assertEqual(guild_page.title, "Hyped Awards")
            it.message.embeds = [guild_page]
            await panel.previous.callback(it)
            self.assertEqual(it.edit_original_response.await_args.kwargs["embed"].title, "Hyped Log Awards")

    async def test_legacy_guild_first_next_and_back_restore_one_embed(self):
        snap = w.Snapshot({"Big Snore": {}}, 1, raid_rows={"Big Snore": {m: 1 for _, m, _ in e.AWARDS}})
        panel = v.Panel(NS(store=NS(preview=lambda *_: snap)))
        it = NS(message=NS(id=1, embeds=[v.guild_awards(snap)]), guild=None,
                response=AsyncMock(), channel_id=1, edit_original_response=AsyncMock())
        with patch.object(v, "private_channel", return_value=True):
            await panel.next.callback(it)
            page = it.edit_original_response.await_args.kwargs["embed"]
            self.assertIsNone(page.footer.text)
            self.assertEqual(page.description.count("Big Snore"), 15)
            self.assertLess(len(page.description), 4096)
            it.message.embeds = [page]
            await panel.previous.callback(it)
            restored = it.edit_original_response.await_args.kwargs["embed"]
            self.assertIsNone(restored.footer.text)
            self.assertEqual(restored.title, "Hyped Awards")

    async def test_chat_ignores_bot_and_unmatched_users(self):
        async def history(**kwargs):
            for uid, bot, hook in [(1, False, None), (1, True, None), (3, False, None), (5, True, 8)]:
                yield NS(is_system=lambda: False, created_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
                         author=NS(id=uid, bot=bot, display_name="Fu Ming"), webhook_id=hook)
        channel = NS(history=history, permissions_for=lambda _: NS(view_channel=True, read_message_history=True))
        with patch.object(chat, "mains", return_value={"1": "big-snore"}):
            counts, leaders, status = await chat.count(NS(get_channel=lambda _: channel, me=True), ["Big Snore", "Fu Ming"])
        self.assertEqual(counts, {"Big Snore": 1})
        self.assertEqual(leaders, [("Fu Ming", 1), ("Fu Ming", 1)])
        self.assertIn("2 Discord authors", status)
        self.assertEqual(v.chemical({"Flasks consumed [32]": 3, "Elixirs consumed [31]": 7}), 10)
        self.assertIsNone(v.chemical({"Flasks consumed [32]": 3}))

    async def test_full_collection_keeps_verified_group_on_later_failure(self):
        from unittest.mock import MagicMock
        for failed in [True, False]:
            e._CACHE.clear()
            self.addCleanup(e._CACHE.clear)
            client = MagicMock(configured=True)
            client._authorise = AsyncMock(return_value="token")
            code = report()["code"]
            def packet(events):
                return {"report": {"code": code, "events": {"data": events, "nextPageTimestamp": None}}}
            packets = [
                {"reports": {"current_page": 1, "data": [{"code": code}], "has_more_pages": False}},
                {"report": report()}, packet([]), packet([]),
                packet([event(10, "death", 9, 1), event(12, "interrupt", 2, 9)]),
                {} if failed else packet([event(10, "death", 9, 1),
                    event(11, "damage", 2, 9, amount=3567, targetIsFriendly=False)])]
            with patch.object(r.aiohttp, "ClientSession") as factory:
                session = factory.return_value.__aenter__.return_value
                session.post = MagicMock()
                response = session.post.return_value.__aenter__.return_value
                response.status = 200
                response.json = AsyncMock(side_effect=[{"data": {"reportData": p}} for p in packets])
                rows, status = await r.collect(["Big Snore", "Fu Ming"], client=client)
            self.assertEqual(rows["Big Snore"][e.FLOOR], 59.99)
            self.assertEqual(rows["Fu Ming"][e.INTERRUPT], 1)
            if failed:
                self.assertNotIn(e.HIT, rows["Fu Ming"])
                self.assertIn("incomplete", status)
            else:
                self.assertEqual(rows["Fu Ming"][e.HIT], 3567)
                self.assertIn("events checked", status)

    async def test_unregistered_discord_authors_and_full_year_history(self):
        leaders = [1360, 1004, 991, 610, 607]
        rest, extra = divmod(15630 - sum(leaders), 189)
        async def history(**kwargs):
            for uid, total in enumerate(leaders + [rest + (i < extra) for i in range(189)]):
                msg = NS(author=NS(id=uid, display_name=f"User {uid}", bot=False), webhook_id=None,
                         created_at=datetime(2026, 12, 31, tzinfo=timezone.utc), is_system=lambda: False)
                for _ in range(total):
                    yield msg
        channel = NS(history=history, permissions_for=lambda _: NS(view_channel=True, read_message_history=True))
        with patch.object(chat, "mains", side_effect=OSError):
            personal, podium, status = await chat.count(NS(get_channel=lambda _: channel, me=True), {})
        self.assertFalse(personal)
        self.assertEqual([n for _, n in podium[:5]], leaders)
        self.assertIn("15,630 member messages from 194", status)
        self.assertFalse(podium[5][0])
        self.assertIn("1,360", v.guild_awards(w.Snapshot({}, 1, chat_leaders=podium)).description)

    def test_life_support_only_counts_effective_healing_to_other_raiders(self):
        p = e.Pull(fight(), {1, 2})
        p.add(event(10, "heal", 1, 1, amount=7900))
        p.add(event(20, "heal", 1, 50, amount=8800))
        p.add(event(30, "heal", 1, 2, amount=900, overheal=4000))
        p.add(event(40, "heal", 1, 2, amount=0, overheal=600))
        p.add(event(50, "heal", 1, 2, amount=1200))
        rows = e.totals({"A": [p.finish()[1], Counter({e.SUPPORT: 800})]})
        self.assertEqual(rows["A"][e.SUPPORT], 2900)
        self.assertEqual(rows["A"][e.HEAL], 7900)
        board = v.wcl_board(w.Snapshot({"A": {}}, 1, raid_rows=rows))
        self.assertIn("Life Support", board.description)
        self.assertIn("2,900 healing to other raiders", board.description)
        self.assertNotIn("Thoughts and Prayers", board.description)

    def test_largest_effective_heal_is_peak_not_sum(self):
        p = e.Pull(fight(), {1, 2})
        p.add(event(30, "heal", 1, 2, amount=900, overheal=4000))
        p.add(event(40, "heal", 1, 2, amount=1200))
        rows = e.totals({"A": [p.finish()[1], Counter({e.HEAL: 800})]})
        self.assertEqual(rows["A"][e.HEAL], 1200)

    def test_podium_ties_and_lowest_death_rate(self):
        rows = {name: {e.IMMORTAL: n, e.TAKEN: n} for name, n in zip("ABCD", [0, 1, 2, 2])}
        board = v.wcl_board(w.Snapshot(dict.fromkeys(rows, {}), 1, raid_rows=rows))
        text = board.description
        self.assertIn("Back from the Dead", text)
        self.assertNotIn("Friendly Fire", text)
        self.assertNotIn("The Comeback Kid", text)
        immortal = text.split("The Immortal")[1].split("The Punching Bag")[0]
        self.assertIn("`#1` **A**", immortal)
        self.assertIn("`#2` **B**", immortal)
        self.assertIn("`#3` **C**", immortal)
        self.assertIn("+1 tied", immortal)
        taken = text.split("The Punching Bag")[1].split("The Pyromaniac")[0]
        self.assertEqual(taken.count("`#1`"), 2)
        self.assertIn("`#3` **B**", taken)

    def test_every_award_keeps_three_places_for_long_names(self):
        rows = {letter*60: {m: n for _, m, _ in e.AWARDS} for n, letter in enumerate("ABC", 1)}
        board = v.wcl_board(w.Snapshot(dict.fromkeys(rows, {}), 1, raid_rows=rows))
        self.assertLessEqual(len(board.description), 4096)
        self.assertLessEqual(len(board), 6000)
        text = board.description + "".join(f.value for f in board.fields)
        for i in (1, 2, 3):
            self.assertEqual(text.count(f"`#{i}`"), 15)
