import asyncio
import unittest
from unittest.mock import patch

from cogs import sim_local


class LocalTrial(unittest.TestCase):
    def test_limits(self):
        with patch.object(sim_local, "memory", return_value=90):
            with patch("asyncio.create_subprocess_exec") as create:
                self.assertIn("Skipped", asyncio.run(sim_local.run({}))["error"])
                create.assert_not_called()

    def test_gear(self):
        with self.assertRaises(ValueError):
            sim_local.items({"items": [{"id": 1}] * 41})
        with self.assertRaises(ValueError):
            sim_local.items({"items": [{"id": 1}]}, True)
        item = {"id": 19321, "enchant": 1704}
        self.assertEqual(sim_local.items({"items": [item]}), [item])
