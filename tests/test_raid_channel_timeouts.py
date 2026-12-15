"""Ensure Discord channel actions fail visibly rather than hanging."""
import asyncio
import unittest
from hyped_ogre.features.raids.channels import bounded

class RaidChannelTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_names_failed_phase(self):
        with self.assertRaisesRegex(ValueError, "creating the dedicated channel"):
            await bounded(asyncio.sleep(10), "creating the dedicated channel", timeout=.01)

    async def test_success_returns_result(self):
        self.assertEqual(await bounded(asyncio.sleep(0, result=42), "test"), 42)
