import unittest
from types import SimpleNamespace
from hyped_ogre.features.characters import attunement, roster, v2


class AttunementTests(unittest.TestCase):
    def test_counts_unique_required_quests_only(self):
        ids = attunement.parse({"quests": [{"id": 4903}, {"quest": {"id": 6584}},
                                          {"id": 98325}, {"id": 4903}]})
        self.assertEqual(attunement.display(ids), "2/14")
        self.assertEqual(attunement.display([]), "0/14")
        self.assertEqual(attunement.display(None), "")

    def test_invalid_payload_does_not_erase_progress(self):
        for payload in ({}, {"quests": None}, {"quests": [{}]}, {"quests": [True]}):
            self.assertIsNone(attunement.parse(payload))
        self.assertEqual(attunement.merge([4903], None), [4903])
        self.assertEqual(attunement.merge([4903], []), [4903])
        self.assertIsNone(attunement.merge(None, None))

    def test_final_quest_uses_guild_check_in_both_boards(self):
        class Check:
            name = "check"
            def __str__(self):
                return "<:check:123>"
        guild = SimpleNamespace(emojis=[Check()])
        self.assertEqual(attunement.display([6602], guild), "<:check:123>")
        self.assertEqual(attunement.display([6602]), "14/14")
        row = dict(character_id=1, discord_id=42, name="Big Snore",
                   class_name="Warrior", spec="Protection", role="Tank",
                   is_main=True, level=60, ilvl="60", ony_completed=[6602],
                   professions="Min: 300", attendance="100%")
        self.assertEqual(roster.render([row], guild)[0].fields[2].value, "<:check:123>")
        board = roster.render([row, dict(row, character_id=2, ony_completed=None),
                               dict(row, character_id=3, board_hidden=True),
                               dict(row, character_id=4, is_main=False)], guild)[0]
        self.assertIsNone(board.description)
        self.assertEqual(board.fields[2].name, "Ony Attune (1/2)")
        self.assertIn("Ony <:check:123>", v2.character_line(row, guild))
