"""Rendering checks for the Hyped Ogre gold coin Ledger panel."""
import json
from types import SimpleNamespace
import unittest

import discord
from cogs.roll_panels import CoinLeaderboard, LEDGER_TEXT_LIMIT


class CoinLedgerPanelTests(unittest.TestCase):
    @staticmethod
    def render(rows):
        panel = CoinLeaderboard(rows, coin_emoji="🪙")
        return panel, json.dumps(panel.to_components(), ensure_ascii=False)

    def test_ledger_has_short_singular_footer_and_no_requester_line(self):
        rows = [{"rank": 1, "user_id": 456, "coins": 1}]
        _, content = self.render(rows)
        self.assertIn("## Ogre's Ledger", content)
        self.assertIn("Ogre give out 1 coin.", content)
        self.assertNotIn("<@123> asked who has most shiny.", content)
        self.assertNotIn("<@123>", content)
        self.assertIn("<@456>", content)
        self.assertNotIn("Hyped Gold Coins", content)
        self.assertNotIn("coins across the server", content)
        self.assertNotIn("Page 1 of 1", content)
        self.assertNotIn("asked...", content)
        self.assertNotIn("Who got most shiny things?", content)

    def test_plural_and_empty_totals(self):
        for count, expected in [(0, "0 coins"), (2, "2 coins"), (5, "5 coins")]:
            with self.subTest(count=count):
                rows = [{"rank": 1, "user_id": 456, "coins": count}] if count else []
                _, content = self.render(rows)
                self.assertIn("Ogre give out " + expected + ".", content)

    def test_full_size_ids_and_custom_coins_fit_in_one_static_message(self):
        for count in (15, 16, 36, 80, 120):
            with self.subTest(count=count):
                rows = [{"user_id": 10**18 + i, "coins": 1} for i in range(count)]
                icon = "<:ogrecoin:1565481626488807434>"
                panel = CoinLeaderboard(rows, coin_emoji=icon)
                self.assertFalse(panel.is_dispatchable())
                self.assertFalse(panel.files)
                self.assertLessEqual(panel.content_length(), LEDGER_TEXT_LIMIT)
                content = json.dumps(panel.to_components())
                self.assertIn(f"Ogre give out {count} coins.", content)
                self.assertEqual(content.count(icon), count if count <= 36 else 0)
                self.assertEqual(content.count("<@"), count)
                for row in rows:
                    self.assertIn(f"<@{row['user_id']}>", content)

    def test_oversized_ledger_keeps_full_standings_on_same_message(self):
        rows = [{"user_id": 10**18 + i, "coins": 200 - i} for i in range(200)]
        guild = SimpleNamespace(get_member=lambda uid: SimpleNamespace(display_name=f"Player {uid}"))
        panel = CoinLeaderboard(rows, guild=guild)
        content = json.dumps(panel.to_components())
        self.assertIn("Top 10 of 200", content)
        self.assertIn("Ogre give out 20100 coins.", content)
        self.assertLessEqual(panel.content_length(), LEDGER_TEXT_LIMIT)
        self.assertIn("attachment://ogres-ledger.txt", content)
        self.assertEqual(len(panel.files), 1)
        lines = panel.files[0].fp.read().decode().splitlines()
        self.assertEqual(len(lines), 201)
        self.assertEqual(lines[-1].strip(), f"1    Player {rows[-1]['user_id']}")

    def test_coin_totals_and_coin_image_are_unchanged(self):
        rows = [{"rank": 1, "user_id": 456, "coins": 5}]
        _, content = self.render(rows)
        self.assertNotIn("**1.**", content)
        self.assertIn("**5**", content)
        self.assertIn("🪙", content)
