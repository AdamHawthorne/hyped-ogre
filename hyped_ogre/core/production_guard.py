"""Protect the live guild against accidentally booting with empty storage."""
import os
from pathlib import Path

def check_data(root, mountinfo, env):
    root = Path(root)
    # Linux mountinfo column 5 is the mounted path; /data has no escaped characters.
    if not any(len(parts) > 4 and parts[4] == str(root)
               for parts in (line.split() for line in mountinfo.splitlines())):
        raise RuntimeError("Production data mount is missing; refusing to start.")
    for key, name in (("DB_PATH","bot.db"), ("RAID_DB_PATH","raid_signup.db")):
        expected = root / name
        if env.get(key) != str(expected) or expected.is_symlink() or not expected.is_file():
            raise RuntimeError(f"Production {key} missing or misconfigured; refusing to start.")
        with expected.open("rb") as db:
            if db.read(16) != b"SQLite format 3\x00":
                raise RuntimeError(f"Production {key} has no SQLite header; refusing to start.")

def guard_production():
    if os.environ.get("FLY_APP_NAME") == "hyped-diceman":
        check_data(Path("/data"), Path("/proc/self/mountinfo").read_text(), os.environ)
