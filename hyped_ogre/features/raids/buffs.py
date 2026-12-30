"""Conservative WoW: Forever raid class-coverage checker.

This checks *potential* buffs based on class/spec on the selected roster.
It cannot verify a player has cast the buff, learned an optional talent,
placed a totem, brought the correct pet or selected the correct group.

Sources: WoW: Forever Wowhead class changes (Oct 2026), especially
https://www.wowhead.com/forever/news/many-buffs-now-raid-wide-class-changes-in-latest-wow-forever-build-383456
Avoid using outdated Classic Era party-wide assumptions for Oct 2026 Forever.
"""
# All-class caster coverage; the conditional entries require the stated spec.
CLASS_COVERAGE = (
    ("Intellect", "Mage", None),
    ("Fortitude", "Priest", None),
    ("Mark of the Wild", "Druid", None),
    ("Paladin Blessings", "Paladin", None),
    ("Battle Shout", "Warrior", None),
    ("Shaman Totems", "Shaman", None),
)
SPEC_COVERAGE = (
    ("Trueshot Aura", "Hunter", ("Marksmanship",)),
    ("Leader of the Pack", "Druid", ("Feral", "Feral Combat")),
    ("Moonkin Aura", "Druid", ("Balance",)),
)
# Only assigned, selected, signed-up members contribute.
def _selected(body, flag, expected):
    selected = []
    for row in body:
        if len(row) <= max(flag, 9) or row[8] != "Signed" or row[9] != "Selected":
            continue
        if row[flag] != expected:
            continue
        selected.append((row[2].strip().casefold(), row[3].strip().casefold()))
    return selected


def missing_entries(assigned):
    """Missing items from the same class/spec checklist shown in the Sheet.

    Calculate the count from structured entries, not comma-separated text
    (nor the number of assigned players).
    """
    result = []
    for label, klass, _ in CLASS_COVERAGE:
        if not any(k == klass.casefold() for k, _ in assigned):
            result.append(label)
    for label, klass, specs in SPEC_COVERAGE:
        if not any(k == klass.casefold() and spec in
                   tuple(s.casefold() for s in specs)
                   for k, spec in assigned):
            result.append(label)
    return result


def missing_coverage(assigned):
    if not assigned:
        return "No team selected"
    entries = missing_entries(assigned)
    return ", ".join(entries) if entries else "Core class coverage present"


def instance_summaries(body, event):
    """Four G/H rows for the raid's active teams, irrespective of Show."""
    names = " ".join(str(event.get(key) or "").casefold()
                     for key in ("instance_1", "instance_2", "instance_3"))
    # Keep the existing four dashboard positions stable for earlier raids:
    # Barrows diamond groups, Hyjal, Ony. At most three instances can be
    # chosen; when UBRS is selected at least one old slot is free.
    output = [
        ("Barrows 🔸", _selected(body, 12, "🔸")) if "barrows" in names else None,
        ("Barrows 🔹", _selected(body, 12, "🔹")) if "barrows" in names else None,
        ("Hyjal", _selected(body, 11, "Yes")) if "hyjal" in names else None,
        ("Ony", _selected(body, 13, "Yes")) if "ony" in names else None,
    ]
    if "ubrs" in names or "upper blackrock spire" in names:
        available = next((i for i, entry in enumerate(output) if entry is None), None)
        if available is not None:
            output[available] = ("UBRS", _selected(body, 20, "Yes"))
    if "hyjal" in names and any(len(row) > 11 and row[11] in ("🔸", "🔹") for row in body):
        output[2] = ("Hyjal 🔸", _selected(body, 11, "🔸") + _selected(body, 11, "Yes"))
        output.append(("Hyjal 🔹", _selected(body, 11, "🔹")))
    if "barrows" in names and (chill := _selected(body, 12, "Chill")):
        slot = next((i for i, item in enumerate(output) if item is None), None)
        if slot is not None:
            output[slot] = ("Barrows Chill", chill)
    return [
        (f"{name} ({len(missing_entries(assigned))})",
         missing_coverage(assigned)) if entry else ("", "")
        for entry in output
        for name, assigned in ([entry] if entry else [("", [])])
    ]
