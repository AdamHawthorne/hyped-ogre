import unittest
from hyped_ogre.features.raids.party_export import build_export, build_bundle

def row(i, name, assignment, klass="Mage", role="DPS", spec="Fire"):
    return str(i), name, assignment, klass, role, spec

class PartyExportTests(unittest.TestCase):
    def test_exact_and_split(self):
        rows = [row(1,"Big Snore","Ony, Hyjal 🔸","Warrior","Tank","Protection"),
                row(2,"Two Ears","Ony, Hyjal 🔸","Shaman","Healer","Restoration"),
                row(3,"Blue Mage","Ony, Hyjal 🔹")]
        data, preview, n = build_export(9,"Hyjal 🔸",rows,"G2: Two Ears; G1: Big Snore",now=123)
        self.assertEqual(n,2)
        self.assertEqual(data, "HGT|1|RAID|Hyped|9|hyjal-orange|123|20\nCHAR|1|Big Snore|WARRIOR|T\nCHAR|2|Two Ears|SHAMAN|H\nEND\n")
        self.assertNotIn("Blue Mage", preview)
        with self.assertRaises(ValueError):
            build_export(9,"Hyjal",rows)
    def test_all_teams_preserve_roster_and_specs(self):
        selected = [row(1, "Big Snore", "Ony, Hyjal 🔸", "Warrior", "Tank", "Protection"),
                    row(2, "Two Ears", "Ony, Hyjal 🔹", "Shaman", "Healer", "Restoration"),
                    row(3, "Third Mage", "Hyjal", "Mage", "DPS", "Fire")]
        data, summary = build_bundle(9, selected, now=123)
        sections = data.split("END\n")
        self.assertEqual(len(sections), 4)
        self.assertIn("|ony|123|40", sections[0])
        self.assertIn("|hyjal-orange|123|20", sections[1])
        self.assertIn("|hyjal-blue|123|20", sections[2])
        self.assertIn("Third Mage", sections[1])
        self.assertNotIn("Third Mage", sections[2])
        self.assertIn("|restoration", sections[2])
        self.assertIn("Ony: 2", summary)

    def test_auto_and_validation(self):
        rows = [row(1, "Tank One", "Hyjal","Warrior","Tank","Protection"),
                row(2,"Healer One","Hyjal","Priest","Healer","Holy"),
                row(3,"Mana Shaman","Hyjal","Shaman","Healer","Restoration")]
        rows += [row(i+4,f"Mage {i}","Hyjal") for i in range(17)]
        a, _, n = build_export(9,"Hyjal",rows,now=123)
        b, _, _ = build_export(9,"Hyjal",list(reversed(rows)),now=123)
        self.assertEqual(a,b)
        self.assertEqual(n,20)
        self.assertEqual(a.count("CHAR|"),20)
        self.assertTrue(all(a.count(f"CHAR|{g}|") == 5 for g in range(1,5)))
        with self.assertRaises(ValueError):
            build_export(9,"Hyjal",rows,"G1: Tank One")
        with self.assertRaises(ValueError):
            build_export(9,"Hyjal",rows + [row(50,"Extra","Hyjal")])
        with self.assertRaises(ValueError):
            build_export(9,"Hyjal",[row(1,"A/B","Hyjal")])
        with self.assertRaises(ValueError):
            build_export(9,"Hyjal",[row(1,"Big Snore","Hyjal"),row(2,"Big-Snore","Hyjal")])

class DiscordExportTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_live_selection(self):
        from unittest.mock import AsyncMock, patch
        from types import SimpleNamespace
        import cogs.raid_signup as raid
        cog = raid.RaidPrototype(SimpleNamespace())
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=42), guild_id=77,
            channel_id=raid.TEST_CHANNEL_ID,
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        selected = [row(1,"Big Snore","Ony, Hyjal","Warrior","Tank","Protection"),
                    row(2,"Two Ears","Ony, Hyjal","Shaman","Healer","Restoration")]
        with patch.object(raid,"OWNER_ID",42), patch.object(raid,"GUILD_ID",77), \
             patch.object(raid,"read_raid",return_value={"roster_published":1}), \
             patch.object(raid.raid_sheets_v3,"read_selected",return_value=selected) as read:
            await cog.export.callback(cog,interaction,9,"Hyjal",None)
            read.assert_called_once_with(raid.RAID_DB,9)
            kwargs=interaction.followup.send.await_args.kwargs
            self.assertTrue(kwargs["ephemeral"])
            self.assertEqual(kwargs["file"].filename,"hyped-raid-9-hyjal.txt")
            self.assertIn(b"HGT|1|RAID|Hyped|9|hyjal|",kwargs["file"].fp.read())
            interaction.user.id=99
            await cog.export.callback(cog,interaction,9,"Hyjal",None)
            interaction.response.send_message.assert_awaited_once()
            self.assertEqual(read.call_count,1)
        interaction.user.id=42
        with patch.object(raid,"OWNER_ID",42), patch.object(raid,"GUILD_ID",77), \
             patch.object(raid,"read_raid",return_value={"roster_published":0}), \
             patch.object(raid.raid_sheets_v3,"read_selected") as read:
            await cog.export.callback(cog,interaction,9,"Hyjal",None)
            read.assert_not_called()
            self.assertIn("Publish",interaction.followup.send.await_args.args[0])
