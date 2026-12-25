"""Build Ogre's offline English item index from two manually downloaded Forever exports.

25 December 2026. Item names belong to Blizzard Entertainment.
python scripts/build_forever_names.py everlook.csv forever-kb.csv
https://everlookdb.com/downloads/items.csv
https://gblaku.github.io/wow-forever-kb/api/items.csv
Only IDs and current names are retained. Reject conflicts for manual review.
"""

import csv
import gzip
import re
import sys
from pathlib import Path

# Confirmed independently of estimated Classic data.
# https://outof.games/realms/forever/item/14867-warleaders-leggings/
MANUAL = {14867: "Warleader's Leggings"}


def collect(sources):
    names = dict(MANUAL)
    for rows, flags in sources:
        for row in rows:
            if any(row[key] != "0" for key in flags):
                continue
            item = int(row["id"])
            name = row["name"].strip()
            if name.endswith(" [DNT]"):
                continue
            if not (
                0 < item < 2**31 and re.fullmatch(r"[^<>\[\]@\x00-\x1f]{1,100}", name)
            ):
                raise ValueError(f"Invalid record {item}")
            if names.setdefault(item, name) != name:
                raise ValueError(f"Review conflicting names for {item}")
    return names


if __name__ == "__main__":
    csv.field_size_limit(10000000)
    with (
        open(sys.argv[1], encoding="utf-8-sig", newline="") as first,
        open(sys.argv[2], encoding="utf-8-sig", newline="") as second,
    ):
        names = collect(
            [
                (csv.DictReader(first), ("internal",)),
                (csv.DictReader(second), ("estimated", "hidden", "junk")),
            ]
        )
    dest = (
        Path(__file__).resolve().parents[1] / "hyped_ogre/features/forever_names.tsv.gz"
    )
    payload = "".join(f"{i}\t{n}\n" for i, n in sorted(names.items())).encode()
    dest.write_bytes(gzip.compress(payload, mtime=0))
    print(len(names), "Forever names")
