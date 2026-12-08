"""WoWSims Forever gear-only share links, using its published protobuf format."""
import base64
import zlib

# Directory, Class enum, Player spec oneof field (WoWSims proto/api.proto).
SIMS = {
    "warrior": (1, {"dps": 37, "protection": 38}),
    "paladin": (2, {"retribution": 23, "holy": 21, "protection": 22}),
    "hunter": (3, {"dps": 17}),
    "rogue": (4, {"dps": 29}),
    "priest": (5, {"healer": 55, "dps": 24}),
    "shaman": (7, {"elemental": 30, "enhancement": 31, "restoration": 32}),
    "mage": (8, {"dps": 20}),
    "warlock": (9, {"dps": 35}),
    "druid": (11, {"balance": 12, "feralcat": 13, "feralbear": 53, "restoration": 14}),
}


def _varint(number):
    result = bytearray()
    while number >= 128:
        result.append(128 | (number & 127))
        number >>= 7
    result.append(number)
    return bytes(result)


def _message(field, payload):
    return _varint(field * 8 + 2) + _varint(len(payload)) + payload


def gear_link(record, profile):
    klass = record["class_name"].lower()
    if klass not in SIMS:
        return None
    class_id, specs = SIMS[klass]
    spec = record["spec"].lower()
    if klass == "druid" and "feral" in spec:
        spec = "feralbear" if record.get("role") == "Tank" or "bear" in spec else "feralcat"
    if klass == "priest":
        spec = "dps" if spec == "shadow" else "healer"
    if spec not in specs:
        spec = next(iter(specs))
    # EquipmentSpec.items uses positional slots, including empty entries.
    slots = bytearray()
    for slot in profile["slots"]:
        item = bytearray()
        for field, key in enumerate(("id", "random_suffix", "enchant"), 1):
            if slot[key]:
                item.extend(_varint(field * 8) + _varint(slot[key]))
        slots.extend(_message(1, item))
    player = _varint(2 * 8) + _varint(class_id) + _message(3, slots) + _message(specs[spec], b"")
    settings = _message(3, player)
    encoded = base64.b64encode(zlib.compress(settings)).decode("ascii")
    return f"https://www.wowsims.com/forever/{klass}/{spec}/?i=g#{encoded}"
