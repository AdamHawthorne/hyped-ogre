import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from sqlite_backup import backup, digest

class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        for name in ("bot.db", "raid_signup.db"):
            with closing(sqlite3.connect(self.data / name)) as con:
                con.execute("CREATE TABLE records (value INTEGER)")
                con.execute("INSERT INTO records VALUES (42)")
                con.commit()
    def test_backup_includes_committed_wal_data_and_manifest(self):
        with closing(sqlite3.connect(self.data / "bot.db")) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("INSERT INTO records VALUES (99)")
            con.commit()
            out = self.root / "copy"
            backup(self.data, out)
            with closing(sqlite3.connect(out / "bot.db")) as copied:
                self.assertEqual(copied.execute("SELECT value FROM records").fetchall(), [(42,),(99,)])
            manifest = json.loads((out / "manifest.json").read_text())
            for row in manifest["databases"]:
                self.assertEqual(row["sha256"], digest(out / row["name"]))
    def test_missing_database_does_not_publish_backup(self):
        (self.data / "raid_signup.db").unlink()
        out = self.root / "copy"
        with self.assertRaises(ValueError):
            backup(self.data, out)
        self.assertFalse(out.exists())
    def test_corrupt_source_does_not_publish_backup(self):
        (self.data / "raid_signup.db").write_bytes(b"broken")
        out = self.root / "copy"
        with self.assertRaises(sqlite3.DatabaseError):
            backup(self.data, out)
        self.assertFalse(out.exists())
    def test_never_overwrite_or_write_into_live_data(self):
        with self.assertRaises(ValueError):
            backup(self.data, self.data / "backup")
        out = self.root / "copy"
        backup(self.data, out)
        with self.assertRaises(FileExistsError):
            backup(self.data, out)
