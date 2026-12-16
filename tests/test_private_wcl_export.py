import unittest
from hyped_ogre.features.raids.log_export import csv_data, INDEX, EVENTS

class TestLogExport(unittest.TestCase):
    def test_csv_escapes_formulas(self):
        self.assertEqual(csv_data([{"name": "=1+1", "id": 1}], ["name", "id"]),
                         "name,id\r\n'=1+1,1\r\n")

    def test_queries_scope_public_and_paginate(self):
        self.assertIn("allowUnlisted: false", INDEX)
        self.assertIn("friendlySpecs", INDEX)
        self.assertIn("fightIDs: [$fight]", EVENTS)
        self.assertIn("nextPageTimestamp", EVENTS)
