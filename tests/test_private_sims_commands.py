"""Exercise the same discord.py tree and callbacks that the guild sync uses."""
import json
import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands


class PrivateSimCommands(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, HYPED_GUILD_ID="101", SIM_CHANNEL_ID="202", OWNER_ID="303")
        env.start()
        self.addCleanup(env.stop)
        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        self.addAsyncCleanup(self.bot.close)
        await self.bot.load_extension("cogs.private_sims")
        self.guild = discord.Object(id=101)

    def interaction(self, guild=101, channel=202, owner=303):
        return SimpleNamespace(guild_id=guild, channel_id=channel,
                               user=SimpleNamespace(id=owner), response=AsyncMock(),
                               edit_original_response=AsyncMock())

    async def invoke(self, name, interaction, *args):
        command = self.bot.tree.get_command(name, guild=self.guild)
        await command.callback(command.binding, interaction, *args)

    async def test_guild_menu_and_attachment_schema(self):
        self.assertEqual(self.bot.tree.get_commands(), [])
        self.assertEqual(self.bot.tree.get_commands(guild=discord.Object(id=102)), [])
        payload = {c.name: c.to_dict(self.bot.tree)
                   for c in self.bot.tree.get_commands(guild=self.guild)}
        self.assertEqual(set(payload), {"sim", "simcheck"})
        self.assertEqual([(o["name"], o["type"], o.get("required", False))
                          for o in payload["sim"]["options"]],
                         [("equipped", 11, True), ("bags", 11, False)])

    async def test_channel_owner_and_guild(self):
        for ix in (self.interaction(channel=404), self.interaction(owner=404), self.interaction(guild=404)):
            await self.invoke("simcheck", ix)
            await self.invoke("sim", ix, None)
            self.assertEqual(ix.response.send_message.await_count, 2)
            ix.response.defer.assert_not_called()
        ix = self.interaction()
        with patch("cogs.sim_local.memory", return_value=270):
            await self.invoke("simcheck", ix)
        self.assertIn("270 MiB", ix.response.send_message.await_args.args[0])
        self.assertTrue(ix.response.send_message.await_args.kwargs["ephemeral"])

    async def test_quick_and_top_gear_hand_off(self):
        from sims.smoke import bags, profile

        def upload(data):
            raw = json.dumps(data).encode()
            return SimpleNamespace(size=len(raw), read=AsyncMock(return_value=raw))

        for bag_data in (None, bags):
            ix = self.interaction()
            with patch("cogs.sim_local.run", new_callable=AsyncMock,
                       return_value={"error": "Reached simulator"}) as run:
                await self.invoke("sim", ix, upload(profile), upload(bag_data) if bag_data else None)
            ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            ix.edit_original_response.assert_awaited_once_with(content="Reached simulator")
            self.assertEqual(run.await_args.args[0].get("bulkSettings"), bag_data)

    async def test_persistent_owner_panel_and_modal(self):
        from cogs.private_sims import PasteSim, leaderboard, ART, TITLE
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        self.assertTrue(cog.panel.is_persistent())
        denied = self.interaction(owner=777)
        self.assertFalse(await cog.panel.interaction_check(denied))
        ix = self.interaction()
        self.assertTrue(await cog.panel.interaction_check(ix))
        await cog.panel.launch.callback(ix)
        modal = ix.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, PasteSim)
        self.assertTrue(modal.equipped.required)
        self.assertFalse(modal.bags.required)
        self.assertEqual(leaderboard([]), [""])
        self.assertIsInstance(cog.panel, discord.ui.LayoutView)
        card, controls_row = cog.panel.to_components()
        self.assertEqual(controls_row["type"], 1)
        self.assertEqual(controls_row["components"][0]["label"], "Sim")
        self.assertNotIn("hyped:patchwerk:run", str(card))
        self.assertEqual(card["accent_color"], 0xE9B95C)
        self.assertIn(TITLE, str(card))
        self.assertIn(ART, str(card))
        self.assertNotIn("No scores", str(card))
        self.assertNotIn("Private test", str(card))
        controls = [c for c in cog.panel.walk_children() if c.is_dispatchable()]
        self.assertEqual(controls, [cog.panel.launch, cog.panel.umbrinoth, cog.panel.remove_sim])
        self.assertEqual(cog.panel.launch.label, "Sim")
        self.assertEqual(cog.panel.umbrinoth.label, "Umbrinoth Sim")
        self.assertTrue(all(c.style == discord.ButtonStyle.secondary for c in controls[:2]))
        self.assertEqual(controls[-1].label,"Remove Sim")
        self.assertEqual(controls[-1].style,discord.ButtonStyle.danger)
        for bag_data in (None, bags):
            request_ix = self.interaction()
            with patch("cogs.sim_local.run", new_callable=AsyncMock,
                       return_value={"dps": 987.65, "usage":"sample"}) as sim, \
                    patch("cogs.sim_board.store") as store, patch.object(cog, "refresh", new_callable=AsyncMock):
                await cog.submit(request_ix, json.dumps(profile), json.dumps(bag_data) if bag_data else None)
                self.assertEqual(sim.await_args.args[0].get("bulkSettings"), bag_data)
                self.assertEqual(store.call_args.kwargs["score"], ("Warrior", "Big Snore", "Protection", 987.65))
                self.assertTrue(request_ix.response.defer.await_args.kwargs["ephemeral"])
                result = request_ix.edit_original_response.await_args.kwargs
                self.assertNotIn("embed", result)
                self.assertIn("Big Snore", str(result["view"].to_components()))

    async def test_highscores_are_scoped_and_persistent(self):
        import tempfile
        from cogs.sim_board import store
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, DB_PATH=path+"/bot.db"):
            store(202, message=9001)
            store(202, submitter=303, manual="quick", score=("Warrior","Big Snore","Protection",310))
            store(202, submitter=303, manual="quick", score=("Warrior","BIG SNORE","Fury",220))
            store(202, submitter=303, manual="quick", score=("Warrior","Other","Arms",500))
            mid, rows = store(202)
            self.assertEqual(mid, 9001)
            self.assertEqual([r[-1] for r in rows], [500,310])
            self.assertEqual(store(999), (None, []))

    async def test_benchmark_ignores_supplied_sim_settings(self):
        from sims.smoke import profile, bags
        from cogs.sim_local import request
        edited = dict(profile, rotation={}, buffs={}, consumables={}, duration=1, simOptions={"iterations":1})
        self.assertEqual(request(edited)["baseRequest"], request(profile, bags)["baseRequest"])
        self.assertEqual(request(profile)["baseRequest"]["encounter"]["duration"], 180)

    async def test_panel_is_created_once_and_updated_in_place(self):
        import tempfile
        from unittest.mock import MagicMock
        cog = self.bot.get_cog("PrivateSims")
        channel = MagicMock(spec=discord.TextChannel)
        channel.guild = self.guild
        first = SimpleNamespace(id=777, author=SimpleNamespace(id=999), edit=AsyncMock())
        channel.send = AsyncMock(return_value=first)
        channel.fetch_message = AsyncMock(return_value=first)
        channel.history.return_value.__aiter__.return_value = []
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, DB_PATH=path+"/bot.db"), \
                patch.object(self.bot, "get_channel", return_value=channel), \
                patch.object(self.bot._connection, "user", first.author):
            await cog.refresh()
            await cog.refresh()
        channel.send.assert_awaited_once()
        channel.fetch_message.assert_awaited_once_with(777)
        first.edit.assert_awaited_once()

        self.assertIsNone(first.edit.await_args.kwargs["embed"])
        self.assertIsInstance(first.edit.await_args.kwargs["view"], discord.ui.LayoutView)

    async def test_complete_board_and_overflow(self):
        from cogs.private_sims import leaderboard
        rows = [("Warrior", f"Member{i:03}", "Protection", i) for i in range(160)]
        pages = leaderboard(rows)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(p.encode("utf-16-le")) <= 7300 for p in pages))
        self.assertTrue(all("Warrior" in p and "Mage" not in p for p in pages))
        self.assertEqual("".join(pages).count("Member"), 160)
        self.assertEqual(pages[0].splitlines()[1], "-# • **Member159** · Protection · **159.0 DPS**")
        self.assertIn("• **Member000**", pages[-1].splitlines()[-1])
        self.assertEqual("".join(pages).count("-# • "), 160)

    async def test_top_gear_file_and_compact_swaps(self):
        from cogs.private_sims import result_view
        from cogs.sim_local import render
        old = [{"id":i} for i in range(1,18)]
        gear = old.copy()
        gear[12:14] = [{"id":18}, old[12]]
        data = {"names":{"18":"New Trinket", "13":"Retained"}, "dps":500,
                "usage":"78 MiB · 4.8s", "ranking":{"baseline":{"dpsMetrics":{"avg":501}},
                "topResults":[{"gear":{"items":gear}, "dpsMetrics":{"avg":520}}]}}
        message, report = render(data, old)
        view = result_view("Warrior", "Big Snore", "Protection", message, bool(report))
        text = str(view.to_components())
        for part in ["Big Snore", "New Trinket", "attachment://top-gear.txt", "+19.0", "+3.79%"]:
            self.assertIn(part, text)
        for part in ["MiB", "4.8s", "Retained"]:
            self.assertNotIn(part, text)
        self.assertIn("Retained", report)

    async def test_member_button_and_private_results_only_in_live_channel(self):
        from cogs.private_sims import LIVE_CHANNEL, SUMMARY
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        self.assertEqual(LIVE_CHANNEL, 1587275771431362590)
        self.assertIn("Patchwerk", SUMMARY.splitlines()[2])
        self.assertIn("3,000 iterations", SUMMARY.splitlines()[2])
        self.assertIn("Umbrinoth", SUMMARY.splitlines()[3])
        self.assertEqual(SUMMARY.splitlines()[1], "-# Sim your gear and optional bag items using /wse export")
        other = self.interaction(channel=LIVE_CHANNEL, owner=404, guild=999)
        self.assertFalse(await cog.panel.interaction_check(other))
        ix = self.interaction(channel=LIVE_CHANNEL, owner=404)
        self.assertTrue(await cog.panel.interaction_check(ix))
        await cog.panel.launch.callback(ix)
        modal = ix.response.send_modal.await_args.args[0]
        self.assertIn("name and DPS", modal.equipped.label)
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value={"dps":500}) as run, \
                patch("cogs.sim_board.store") as store, patch.object(cog, "refresh", new_callable=AsyncMock) as refresh:
            await cog.submit(ix, json.dumps(profile), json.dumps(bags))
            self.assertEqual(run.await_args.args[0]["bulkSettings"], bags)
            ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            store.assert_called_once_with(LIVE_CHANNEL, score=("Warrior", "Big Snore", "Protection", 500), manual="top", submitter=404)
            refresh.assert_awaited_once_with(LIVE_CHANNEL)
            await cog.submit(other, json.dumps(profile), None)
            run.assert_awaited_once()
        await self.invoke("simcheck", ix)
        self.assertIn("Private", ix.response.send_message.await_args.args[0])

    async def test_post_separate_live_board_once(self):
        import tempfile
        from unittest.mock import MagicMock
        from cogs.private_sims import LIVE_CHANNEL
        from cogs.sim_board import store
        cog = self.bot.get_cog("PrivateSims")
        channel = MagicMock(spec=discord.TextChannel)
        channel.guild = self.guild
        first = SimpleNamespace(id=818, author=SimpleNamespace(id=999), edit=AsyncMock())
        channel.send = AsyncMock(return_value=first)
        channel.fetch_message = AsyncMock(return_value=first)
        channel.history.return_value.__aiter__.return_value = []
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, DB_PATH=path+"/bot.db"), \
                patch.object(self.bot, "get_channel", return_value=channel) as lookup, \
                patch.object(self.bot._connection, "user", first.author):
            store(202, message=777, submitter=303, manual="quick", score=("Warrior","Secret","Protection",700))
            await cog.refresh(LIVE_CHANNEL)
            lookup.assert_called_once_with(LIVE_CHANNEL)
            self.assertEqual(store(LIVE_CHANNEL), (818, []))
            self.assertNotIn("Secret", str(channel.send.await_args.kwargs["view"].to_components()))
            self.assertEqual(store(202)[0], 777)
            await cog.refresh(LIVE_CHANNEL)
            channel.send.assert_awaited_once()
            first.edit.assert_awaited_once()

    async def test_read_only_live_probe_matches_rendered_card(self):
        import io
        from cogs.sim_probe import check_live_panel
        from cogs.private_sims import LIVE_CHANNEL
        parts = self.bot.get_cog("PrivateSims").panel.to_components()
        message = {"author":{"id":"999"}, "components":parts}
        responses = [io.BytesIO(json.dumps(data).encode()) for data in
                     ({"guild_id":"101"}, message, {"id":"999"})]
        with patch("cogs.sim_probe.sqlite3.connect") as connect, \
                patch("cogs.sim_probe.urllib.request.urlopen", side_effect=responses) as read:
            db = connect.return_value.__enter__.return_value
            db.execute.return_value.fetchone.return_value = (818,)
            self.assertEqual(check_live_panel("101", {}), "verified")
            self.assertTrue(all(c.args[0].get_method() == "GET" for c in read.call_args_list))
            self.assertIn(f"/channels/{LIVE_CHANNEL}/messages/818", read.call_args_list[1].args[0].full_url)

    async def test_manual_sim_waits_for_active_background_run(self):
        import asyncio
        from cogs.private_sims import LIVE_CHANNEL
        from sims.smoke import profile
        cog = self.bot.get_cog("PrivateSims")
        ix = self.interaction(channel=LIVE_CHANNEL, owner=808)
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value={"error":"busy"}) as run:
            async with cog.busy:
                task = asyncio.create_task(cog.submit(ix, json.dumps(profile), None))
                await asyncio.sleep(0)
                ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
                run.assert_not_awaited()
            await task
            run.assert_awaited_once()

    async def test_umbrinoth_empty_bags_are_an_equipped_only_private_tank_sim(self):
        from cogs.private_sims import LIVE_CHANNEL, PasteUmbrinoth
        from sims.smoke import profile
        cog = self.bot.get_cog("PrivateSims")
        ix = self.interaction(channel=LIVE_CHANNEL, owner=987)
        await cog.panel.umbrinoth.callback(ix)
        modal = ix.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, PasteUmbrinoth)
        self.assertEqual(len(modal.children), 2)
        self.assertFalse(modal.bags.required)
        data = dict(encounter="Umbrinoth", death=.52, tps=2336, dps=750.3,
                    dtps=688.2, iterations=500, duration=493, variation=22, hps=828)
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value=data) as run, \
                patch("cogs.sim_board.store") as store, patch.object(cog, "refresh") as refresh:
            modal.equipped._value = json.dumps(dict(profile, consumables={}, buffs={}, healingModel={}))
            await modal.on_submit(ix)
            ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            run.assert_awaited_once()
            self.assertTrue(run.await_args.kwargs["umbrinoth"])
            payload = run.await_args.args[0]
            self.assertNotIn("bulkSettings", payload)
            player = payload["baseRequest"]["raid"]["parties"][0]["players"][0]
            self.assertEqual(player["consumables"]["flaskId"], 13510)
            self.assertNotIn("healingModel", player)
            content = str(ix.edit_original_response.await_args.kwargs["view"].to_components())
            for part in ("Big Snore", "Umbrinoth", "52.0%", "688.2", "2,336.0", "750.3", "828"):
                self.assertIn(part, content)
            store.assert_not_called()
            refresh.assert_not_called()

    async def test_umbrinoth_rejects_healer_and_unauthorised_submissions(self):
        from sims.smoke import profile
        cog = self.bot.get_cog("PrivateSims")
        with patch("cogs.sim_local.run", new_callable=AsyncMock) as run:
            denied = self.interaction(owner=505)
            await cog.submit(denied, json.dumps(profile), None, boss=True)
            denied.response.defer.assert_not_called()
            ix = self.interaction()
            await cog.submit(ix, json.dumps(dict(profile, spec="holy", **{"class":"priest"})), None, boss=True)
            self.assertIn("DPS or tank", ix.edit_original_response.await_args.kwargs["content"])
            run.assert_not_awaited()

    async def test_rotation_menu_after_import_is_private_and_single_use(self):
        from cogs.private_sims import LIVE_CHANNEL, RotationPicker
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        for best in (False, True):
            ix = self.interaction(channel=LIVE_CHANNEL, owner=404)
            await (cog.panel.umbrinoth if best else cog.panel.launch).callback(ix)
            modal = ix.response.send_modal.await_args.args[0]
            self.assertEqual(len(modal.children),2)
            modal.equipped._value = json.dumps(dict(profile, spec="Survival", **{"class":"hunter"},
                                                    talents="-00530501114-500230230050221051"))
            modal.bags._value = json.dumps(bags)
            with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value=dict(
                    dps=800,rotation="Survival Turret",encounter="Umbrinoth",byDPS=True,
                    iterations=500,duration=493,variation=22)) as run, patch("cogs.sim_board.store") as store, \
                    patch.object(cog, "refresh", new_callable=AsyncMock):
                await modal.on_submit(ix)
                run.assert_not_awaited()
                self.assertFalse(cog.manual.locked())
                self.assertTrue(ix.response.defer.await_args.kwargs["ephemeral"])
                menu = ix.edit_original_response.await_args.kwargs["view"]
                self.assertIsInstance(menu, RotationPicker)
                self.assertEqual([o.value for o in menu.menu.options],["auto","weave","turret","melee"])
                pick = self.interaction(channel=LIVE_CHANNEL, owner=404)
                menu.menu._values = ["shadow"]
                await menu.pick(pick)
                menu.menu._values = ["turret"]
                await menu.pick(self.interaction(channel=LIVE_CHANNEL,owner=405))
                run.assert_not_awaited()
                await menu.menu.callback(pick)
                self.assertIsNone(menu.payload)
                await menu.pick(pick)
                run.assert_awaited_once()
                self.assertEqual(run.await_args.kwargs["umbrinoth"],best)
                self.assertEqual(run.await_args.args[0]["bulkSettings"],bags)
                base = run.await_args.args[0]["baseRequest"]
                self.assertEqual(base["raid"]["parties"][0]["players"][0]["name"], "sv")
                self.assertIn("Survival Turret",str(pick.edit_original_response.await_args.kwargs["view"].to_components()))
                self.assertEqual(store.call_count, int(not best))

    async def test_mage_auto_and_menu_timeout(self):
        from cogs.private_sims import LIVE_CHANNEL
        from sims.smoke import profile
        cog = self.bot.get_cog("PrivateSims")
        ix = self.interaction(channel=LIVE_CHANNEL)
        mage = dict(profile, spec="Fire", **{"class":"mage"})
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value={"error":"test"}) as run:
            await cog.submit(ix, json.dumps(mage), None)
            menu = ix.edit_original_response.await_args.kwargs["view"]
            self.assertEqual([o.value for o in menu.menu.options], ["auto", "fire", "ffb"])
            await menu.on_timeout()
            self.assertIsNone(menu.payload)
            run.assert_not_awaited()
            await cog.submit(ix, json.dumps(mage), None)
            menu = ix.edit_original_response.await_args.kwargs["view"]
            menu.menu._values = ["auto"]
            await menu.pick(self.interaction(channel=LIVE_CHANNEL))
            run.assert_awaited_once()

    async def test_umbrinoth_bag_modal_returns_private_file_and_never_publishes(self):
        from cogs.private_sims import LIVE_CHANNEL
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        ix = self.interaction(channel=LIVE_CHANNEL, owner=808)
        await cog.panel.umbrinoth.callback(ix)
        modal = ix.response.send_modal.await_args.args[0]
        modal.equipped._value = json.dumps(profile)
        modal.bags._value = json.dumps(bags)
        items = list(profile["gear"]["items"])
        items[0] = bags["items"][3]
        data = dict(encounter="Umbrinoth", iterations=500, duration=493, variation=22, hps=828,
                    rotation="Protection Warrior", death=.52, dtps=688, tps=2336, dps=750,
                    search=dict(screened=1, bagCount=16, singles=1, combinations=0, failed=0,
                                keepShield=True, screenIterations=50, names={"278315":"Test Helm"},
                                finalists=[dict(items=items,death=.45,dtps=655,tps=2200,dps=712)]))
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value=data) as run, \
                patch("cogs.sim_board.store") as store, patch.object(cog,"refresh") as refresh:
            await modal.on_submit(ix)
            ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
            self.assertEqual(run.await_args.args[0]["bulkSettings"], bags)
            self.assertTrue(run.await_args.kwargs["umbrinoth"])
            response = ix.edit_original_response.await_args.kwargs
            view = str(response["view"].to_components())
            self.assertIn("attachment://umbrinoth-gear.txt", view)
            self.assertIn("55.0% survival", view)
            self.assertIn("Head → Test Helm", view)
            self.assertEqual(response["attachments"][0].filename, "umbrinoth-gear.txt")
            self.assertIn("Test Helm", response["attachments"][0].fp.read().decode())
            malformed = self.interaction(channel=LIVE_CHANNEL,owner=808)
            modal.bags._value = "not json"
            await modal.on_submit(malformed)
            self.assertIn("40 bag items", malformed.edit_original_response.await_args.kwargs["content"])
            run.assert_awaited_once()
            store.assert_not_called()
            refresh.assert_not_called()

    async def test_best_gear_uses_private_encounter_and_spec_role(self):
        from cogs.private_sims import LIVE_CHANNEL, PasteUmbrinoth
        from sims.smoke import profile, bags
        cog = self.bot.get_cog("PrivateSims")
        for klass, spec, tank in (("warrior","protection",True),("paladin","prot",True),
                                  ("druid","bear",True),("warrior","fury",False),("druid","feral",False)):
            ix = self.interaction(channel=LIVE_CHANNEL, owner=808)
            await cog.panel.umbrinoth.callback(ix)
            modal = ix.response.send_modal.await_args.args[0]
            self.assertIsInstance(modal, PasteUmbrinoth)
            self.assertEqual(len(modal.children), 2)
            self.assertIn("private", modal.equipped.label)
            modal.equipped._value = json.dumps(dict(profile, spec=spec, **{"class":klass}))
            modal.bags._value = json.dumps(bags)
            items = list(profile["gear"]["items"])
            items[0] = bags["items"][3]
            data = dict(encounter="Umbrinoth", byDPS=not tank, iterations=1000, duration=493, variation=22,
                        hps=828 if tank else 0, rotation=spec, death=.1, dtps=650, tps=2100, dps=600,
                        search=dict(screened=1, bagCount=16, singles=1, combinations=0, failed=0,
                                    keepShield=tank, screenIterations=48, names={"278315":"Test Helm"},
                                    finalists=[dict(items=items,death=.6,dtps=750,tps=2100,dps=850)]))
            with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value=data) as run, \
                    patch("cogs.sim_board.store") as store, patch.object(cog,"refresh") as refresh:
                await modal.on_submit(ix)
                ix.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
                self.assertTrue(run.await_args.kwargs["umbrinoth"])
                payload = run.await_args.args[0]
                self.assertEqual(payload["bulkSettings"], bags)
                self.assertEqual(bool(payload["baseRequest"]["raid"]["tanks"]), tank)
                response = ix.edit_original_response.await_args.kwargs
                view = str(response["view"].to_components())
                if tank:
                    self.assertIn("Equipped ranks first · 90.0% survival",view)
                    self.assertIn("1. 40.0% survival",view)
                    self.assertIn("750.0 DTPS",view)
                else:
                    self.assertIn("1. 850.0 DPS · +250.0 DPS", view)
                self.assertIn("Head → Test Helm", view)
                self.assertEqual("survival" in view, tank)
                self.assertEqual(response["attachments"][0].filename, "umbrinoth-gear.txt" if tank else "umbrinoth-dps.txt")
                store.assert_not_called()
                refresh.assert_not_called()

    async def test_release_review_private_persistent_deduplicated_and_owner_only(self):
        import tempfile
        from unittest.mock import MagicMock
        from cogs import sim_review, sim_updates
        review = self.bot.get_cog("PrivateSims").reviews
        self.assertTrue(review.view.is_persistent())
        release = sim_updates.Release("v9.0.0","b"*40,"v9.0.0","Fix @everyone\n"+"x"*5000)
        channel = MagicMock(spec=discord.TextChannel)
        channel.id, channel.guild = 202,self.guild
        posted = SimpleNamespace(id=45,author=SimpleNamespace(id=99),edit=AsyncMock())
        channel.send = AsyncMock(return_value=posted)
        channel.fetch_message = AsyncMock(return_value=posted)
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,DB_PATH=d+"/bot.db"), \
                patch.object(self.bot,"get_channel",return_value=channel) as lookup, \
                patch.object(self.bot._connection,"user",posted.author), \
                patch.object(sim_updates,"latest",return_value=None) as latest, \
                patch.object(sim_updates,"checks",return_value=("failed",42)) as checks:
            await review.refresh()
            lookup.assert_not_called()
            latest.return_value = release
            await review.refresh()
            await review.refresh()
            channel.send.assert_awaited_once()
            lookup.assert_called_once_with(202)
            details = channel.send.await_args.kwargs
            self.assertTrue(details["view"].approve.disabled)
            self.assertNotIn("@everyone",details["embed"].description)
            self.assertLess(len(details["embed"]),6000)
            checks.return_value = ("passed",43)
            await review.refresh()
            self.assertFalse(posted.edit.await_args.kwargs["view"].approve.disabled)
            for bad in (self.interaction(owner=888),self.interaction(channel=404),self.interaction(guild=505)):
                bad.message = posted
                await review.decide(bad,"approve")
                bad.response.send_message.assert_awaited_once()
            ix = self.interaction()
            ix.message = posted
            latest.return_value = sim_updates.Release(release.tag,"c"*40,release.scores,"changed")
            await review.decide(ix,"approve")
            self.assertIn("outdated",ix.edit_original_response.await_args.kwargs["content"])
            latest.return_value = release
            checks.return_value = ("failed",44)
            await review.decide(ix,"approve")
            self.assertIsNone(sim_review.record(202,pin=release.pin)[2])
            checks.return_value = ("passed",45)
            await review.view.approve.callback(ix)
            self.assertEqual(sim_review.record(202,pin=release.pin)[2],"approve")
            self.assertIsNone(posted.edit.await_args.kwargs["view"])
            self.assertIn("separate production merge",ix.edit_original_response.await_args.kwargs["content"])
            await review.decide(ix,"skip")
            self.assertEqual(sim_review.record(202,pin=release.pin)[2],"approve")
            await review.refresh()
            channel.send.assert_awaited_once()

    async def test_ready_refreshes_without_importing_raiders(self):
        from cogs.private_sims import LIVE_CHANNEL, CHANNEL
        cog = self.bot.get_cog("PrivateSims")
        with patch.object(cog.reviews, "start"), patch.object(cog, "refresh", new_callable=AsyncMock) as refresh, \
                patch("cogs.sim_seed.populate", new_callable=AsyncMock) as seed:
            await cog.on_ready()
            self.assertEqual([call.args[0] for call in refresh.await_args_list],[LIVE_CHANNEL,CHANNEL])
            seed.assert_not_called()

    async def test_remove_sim_only_own_character_in_original_channel(self):
        import tempfile
        from cogs.private_sims import LIVE_CHANNEL, RemoveSimView
        from cogs import sim_board
        cog = self.bot.get_cog("PrivateSims")
        def member(uid=404):
            return self.interaction(channel=LIVE_CHANNEL, owner=uid)
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, DB_PATH=d+"/bot.db"), \
                patch.object(cog,"refresh",new_callable=AsyncMock) as refresh:
            for uid, name in [(404,"Big Snore"),(404,"Another"),(405,"Other Player")]:
                sim_board.store(LIVE_CHANNEL,submitter=uid,manual="quick",score=("Warrior",name,"Protection",600))
            ix = member()
            await cog.panel.remove_sim.callback(ix)
            ix.response.defer.assert_awaited_once_with(ephemeral=True,thinking=True)
            view = ix.edit_original_response.await_args.kwargs["view"]
            self.assertIsInstance(view,RemoveSimView)
            self.assertEqual([o.label for o in view.menu.options],["Another · Warrior","Big Snore · Warrior"])
            self.assertTrue(view.confirm.disabled)
            view.menu._values = [view.menu.options[1].value]
            await view.menu.callback(member())
            self.assertFalse(view.confirm.disabled)
            await view.confirm.callback(member(405))
            await view.confirm.callback(self.interaction(channel=202,owner=404))
            refresh.assert_not_called()
            await view.confirm.callback(member())
            refresh.assert_awaited_once_with(LIVE_CHANNEL)
            self.assertEqual([r[1] for r in sim_board.store(LIVE_CHANNEL)[1]],["Another","Other Player"])
            single = member()
            await cog.panel.remove_sim.callback(single)
            menu = single.edit_original_response.await_args.kwargs["view"]
            self.assertIn("Another",menu.prompt())
            self.assertNotIn(menu.menu, menu.children)
            await menu.cancel.callback(member())
            self.assertEqual(len(sim_board.submissions(LIVE_CHANNEL,404)),1)
            empty = member(409)
            await cog.panel.remove_sim.callback(empty)
            self.assertIn("no Patchwerk",empty.edit_original_response.await_args.kwargs["content"])
            self.assertEqual(sim_board.usage(LIVE_CHANNEL),(2,3,0))

    async def test_remove_sim_old_menu_and_pagination(self):
        import tempfile
        from cogs import sim_board
        cog = self.bot.get_cog("PrivateSims")
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, DB_PATH=d+"/bot.db"), \
                patch.object(cog,"refresh",new_callable=AsyncMock) as refresh:
            for suffix in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                sim_board.store(202,submitter=303,manual="quick",score=("Mage","Alt "+suffix,"Fire",600))
            ix = self.interaction()
            await cog.panel.remove_sim.callback(ix)
            view = ix.edit_original_response.await_args.kwargs["view"]
            self.assertEqual(len(view.menu.options),25)
            await view.more.callback(ix)
            self.assertEqual(len(view.menu.options),1)
            view.menu._values = [view.menu.options[0].value]
            await view.menu.callback(ix)
            self.assertIn("Alt Z",view.prompt())
            sim_board.store(202,submitter=303,manual="top",score=("Mage","Alt Z","Fire",710))
            await view.confirm.callback(ix)
            self.assertIn("changed",ix.edit_original_response.await_args.kwargs["content"])
            refresh.assert_not_called()
            self.assertEqual(sim_board.usage(202),(26,26,1))
