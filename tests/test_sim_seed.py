import asyncio
import json
import os
import sqlite3
import tempfile
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from cogs import sim_board, sim_seed
from sims.smoke import profile


class RaiderImport(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = temp.name+"/signs.db"
        env = patch.dict(os.environ, RAID_DB_PATH=self.path, DB_PATH=temp.name+"/bot.db")
        env.start()
        self.addCleanup(env.stop)
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        self.db = db
        db.executescript("""
            CREATE TABLE raids(raid_id, raid_at, archived_at);
            CREATE TABLE raider_panel(id,message_id);
            INSERT INTO raider_panel VALUES (1,1);
            CREATE TABLE raider_decisions(id INTEGER PRIMARY KEY, discord_id, action);
            CREATE TABLE characters(character_id, discord_id, name, class_name, is_main, roster_visible, role);
            CREATE TABLE character_board_overrides(character_id, hidden);
            CREATE TABLE gear_exports(export_id INTEGER PRIMARY KEY, character_id, format, raw_text);
        """)
        self.lock = asyncio.Lock()
        self.refresh = AsyncMock()

    def add(self, cid, name, rank="promote", main=1, visible=1, **kwargs):
        db = self.db
        db.execute("INSERT INTO characters VALUES (?,?,?,'Warrior',?,?,'Tank')",(cid,cid,name,main,visible))
        db.execute("INSERT INTO raider_decisions(discord_id,action) VALUES(?,?)",(cid,rank))
        self.export(cid, name, **kwargs)

    def export(self, cid, name, **kwargs):
        data = dict(profile, name=name.split()[0], **kwargs)
        self.db.execute("INSERT INTO gear_exports(character_id,format,raw_text) VALUES(?,'wowsims_json',?)",
                        (cid,json.dumps(data)))
        self.db.commit()

    def archived(self):
        with sqlite3.connect(sim_board.board_path()) as db:
            return db.execute("SELECT class, name, spec, dps FROM scores WHERE channel=99 ORDER BY dps DESC").fetchall()

    async def run_batch(self):
        await sim_seed.populate(99, self.lock, self.refresh, pause=0)

    async def test_only_latest_visible_approved_main_once(self):
        self.add(1,"Big Snore",rank="legacy",level=50)
        self.export(1,"Big Snore")
        self.add(2,"Non Raider",rank="hold")
        self.add(3,"Alt",main=0)
        self.add(4,"Invisible",visible=0)
        self.add(5,"Demoted")
        self.add(6,"Hidden")
        self.add(7,"No Export")
        self.add(8,"Unsupported",rank="keep")
        self.export(8,"Unsupported",spec="holy")
        self.db.executescript("""
            INSERT INTO raider_decisions(discord_id,action) VALUES(5,'remove');
            INSERT INTO character_board_overrides VALUES(6,1);
            DELETE FROM gear_exports WHERE character_id=7;
        """)
        sim_seed.archive(99, ("Warrior","Big Snore","Protection",610))
        sim_seed.archive(99, ("Warrior","Non Raider","Fury",480))
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value={"dps":500}) as run:
            await self.run_batch()
            await self.run_batch()
            run.assert_awaited_once()
            self.assertNotIn("bulkSettings",run.await_args.args[0])
        self.refresh.assert_awaited_once_with(99)
        self.assertEqual([r[-1] for r in self.archived()], [610,480])
        self.assertEqual(sim_seed.checkpoint(99),dict(rules=sim_seed.sim_local.RULES,complete=True,pending=[],total=3,missing=1,skipped=1,scored=1,failed=0))

    async def test_worker_serialises_and_rechecks_rank(self):
        self.add(1,"Big Snore")
        self.add(2,"Next Player")
        self.add(3,"Another Raider")
        calls = []
        async def runner(payload):
            self.assertTrue(self.lock.locked())
            calls.append(payload)
            if len(calls)==1:
                self.db.execute("INSERT INTO raider_decisions(discord_id,action) VALUES(1,'remove')")
                self.db.commit()
            if len(calls)==2:
                raise TimeoutError
            return {"dps":540}
        with patch("cogs.sim_local.run", runner):
            await self.run_batch()
        self.assertEqual(len(calls),3)
        self.assertEqual(self.archived(),[("Warrior","Another Raider","Protection",540)])
        self.assertEqual(sim_seed.checkpoint(99)["failed"],1)
        self.assertFalse(self.lock.locked())

    async def test_resume_after_interruption(self):
        self.add(1,"Big Snore")
        self.add(2,"Other Warrior")
        with patch("cogs.sim_local.run", new_callable=AsyncMock,
                   side_effect=[{"dps":500},asyncio.CancelledError(),{"dps":490}]) as run:
            with self.assertRaises(asyncio.CancelledError):
                await self.run_batch()
            self.add(3,"Later Raider")
            await self.run_batch()
            self.assertEqual(run.await_count,3)
            self.assertEqual([r[1] for r in self.archived()], ["Big Snore","Other Warrior"])

    async def test_previous_rules_do_not_suppress_new_raider_sims(self):
        self.add(1, "Big Snore")
        sim_seed.checkpoint(99, {"complete":True, "pending":[]})
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value={"dps":501}) as run:
            await self.run_batch()
            await self.run_batch()
            run.assert_awaited_once()
            self.assertEqual(self.archived(), [("Warrior","Big Snore","Protection",501)])

    async def test_skips_and_usage_are_aggregate_only(self):
        self.add(1, "Moon", spec="restoration", **{"class":"druid"})
        self.add(2, "Frost", level=55)
        self.add(3, "Big Snore")
        self.db.execute("UPDATE characters SET role='Healer',class_name='Druid' WHERE character_id=1")
        self.db.commit()
        result = {"dps":501, "resources":{"peak":78, "available":208, "ms":3210}}
        with patch("cogs.sim_local.run", new_callable=AsyncMock, return_value=result):
            await self.run_batch()
        state = sim_seed.checkpoint(99)
        self.assertEqual((state["skipped"], state["roster_healers"], state["healing_specs"]), (2,1,1))
        self.assertEqual((state["peak"],state["available"],state["ms"]), (78,208,3210))
        self.assertNotIn("Moon", json.dumps(state))
        self.assertEqual(sim_board.store(99)[1], [])
        self.assertEqual(sim_board.usage(99), (0,0,0))
        for mode in ("quick","quick","top"):
            sim_board.store(99, score=("Warrior","Big Snore","Protection",400), manual=mode, submitter=3)
        self.assertEqual(sim_board.usage(99), (1,2,1))
        self.assertEqual(sim_board.usage(100), (0,0,0))
        self.assertEqual(self.archived()[0][-1],501)
        self.assertEqual(sim_board.store(99)[1][0][-1],400)

    async def test_member_score_cannot_be_replaced_or_removed_by_another_submitter(self):
        score = ("Warrior","Big Snore","Protection",610)
        sim_seed.archive(99,("Warrior","Big Snore","Protection",700))
        self.assertEqual(sim_board.store(99, message=44),(44,[]))
        with self.assertRaises(ValueError):
            sim_board.store(99,manual="top",score=score)
        sim_board.store(99,score=score,manual="quick",submitter=55)
        entry,version,*_ = sim_board.submissions(99,55)[0]
        with self.assertRaises(sim_board.ClaimedCharacter):
            sim_board.store(99,manual="quick",submitter=56,score=("Warrior","BIG SNORE","Fury",950))
        self.assertEqual(sim_board.submissions(99,56),[])
        self.assertFalse(sim_board.remove(99,56,entry,version))
        self.assertFalse(sim_board.remove(100,55,entry,version))
        with patch.object(sim_board,"RULES","different period"):
            self.assertFalse(sim_board.remove(99,55,entry,version))
        self.assertTrue(sim_board.remove(99,55,entry,version))
        self.assertEqual(sim_board.store(99),(44,[]))
        sim_board.store(99,score=score,manual="top",submitter=55)
        self.assertFalse(sim_board.remove(99,55,entry,version))
        self.assertEqual(sim_board.store(99),(44,[score]))
        self.assertEqual(self.archived()[0][-1],700)
