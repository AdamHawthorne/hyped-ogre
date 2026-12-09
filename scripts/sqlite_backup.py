"""Create verified local SQLite backups. Never publishes or restores data.

Each DB is transaction-consistent; the group is not a cross-DB atomic snapshot.
The destination must be a private directory on independent storage.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from contextlib import closing

REQUIRED = ("bot.db", "raid_signup.db")

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def backup(source, output, timeout=120):
    source, output = Path(source).resolve(strict=True), Path(output).resolve()
    if source == output or source in output.parents:
        raise ValueError("Backup destination must be outside the live data directory.")
    if output.exists():
        raise FileExistsError(output)
    for name in REQUIRED:
        if not (source / name).is_file():
            raise ValueError(f"Required database missing: {name}")
    paths = sorted(p for p in source.iterdir() if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"))
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".ogre-backup-", dir=output.parent))
    started = datetime.now(timezone.utc)
    try:
        rows = []
        for src in paths:
            if not src.is_file() or src.is_symlink():
                raise ValueError(f"Unexpected database path: {src.name}")
            dst = stage / src.name
            dst.touch(mode=0o600, exist_ok=False)
            deadline = time.monotonic() + timeout
            def progress(status, remaining, total):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"SQLite backup timed out: {src.name}")
            with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=5)) as origin:
                with closing(sqlite3.connect(dst)) as target:
                    origin.backup(target, pages=128, progress=progress, sleep=0.1)
                    if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError(f"Integrity check failed: {src.name}")
            rows.append({"name":src.name,"size":dst.stat().st_size,"sha256":digest(dst)})
        manifest = stage / "manifest.json"
        with os.fdopen(os.open(manifest, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
            json.dump({"started_at":started.isoformat(),"completed_at":datetime.now(timezone.utc).isoformat(),
                       "databases":rows}, out, indent=2)
        stage.rename(output)
        return rows
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(f"Verified {len(backup(args.source, args.output))} database backups.")
