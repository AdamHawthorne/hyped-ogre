"""WoWSims Forever encounter comparisons, independent of the Patchwerk leaderboard."""
from cogs import sim_local


def request(profile, bags=None):
    _, _, key = sim_local.identity(profile)
    if key not in sim_local.TANKS:
        raise ValueError("Tank export required")
    payload = sim_local.request(profile, bags)
    base = payload["baseRequest"]
    raid = base["raid"]
    party = raid["parties"][0]
    player = party["players"][0]
    player["reactionTimeMaxMs"] = 350
    player["distanceFromTarget"] = {"protwar":0, "protpal":5, "bear":25}[key]
    player["buffs"] = dict(greaterBlessingOfKings=True, greaterBlessingOfMight=1)
    raid["buffs"] = dict(powerWordFortitude=True, markOfTheWild=True, shadowProtection=True,
                         windfuryTotem=True, graceOfAirTotem=1)
    # Per-spec defaults from ui/specs/{warrior,paladin}/protection and druid/feralbear.
    # Keep the character's exported gear, race, talents and professions.
    if key == "protwar":
        raid["buffs"].update(strengthOfEarthTotem=1, leaderOfThePack=True)
        raid["debuffs"] = dict(curseOfRecklessness=True, faerieFire=True, exposeArmor=True,
                               insectSwarm=True, curseOfWeakness=True, vindication=True)
        player["consumables"] = dict(flaskId=13510, foodId=20452, conjuredId=9421,
            explosiveId=260814, mhImbueId=18262, extraIds=[21151,12451,12460,8410,12217],
            elixirIds=[13452,250329,9088], resourcePotId=13442, defensivePotId=13455,
            offensivePotId=250943)
    else:
        player["buffs"]["thorns"] = True
        raid["buffs"].update(arcaneIntellect=True, prayerOfSpirit=True, battleShout=1)
        party["buffs"] = dict(manaSpringTotem=1)
        raid["debuffs"] = dict(judgementOfLight=True, judgementOfWisdom=True,
                               exposeArmor=True, sunderArmor=True)
        if key == "bear":
            raid["buffs"].update(fireResistanceAura=True, strengthOfEarthTotem=1)
            party["buffs"].update(devotionAura=True, retributionAura=True)
            raid["debuffs"]["vindication"] = True
            player["consumables"] = dict(flaskId=274275, foodId=250068, conjuredId=9421,
                extraIds=[10646,12460,8411,12451,21151], elixirIds=[9088,250329,13452,3826],
                defensivePotId=13455, offensivePotId=13442)
        else:
            raid["buffs"]["leaderOfThePack"] = True
            player["buffs"]["greaterBlessingOfWisdom"] = 1
            raid["debuffs"].update(judgementOfTheCrusader=1, curseOfElements=True,
                curseOfRecklessness=True, faerieFire=True, giftOfArthas=True,
                demoralizingShout=True, insectSwarm=True)
            player["consumables"] = dict(flaskId=13512, foodId=13935, conjuredId=12662,
                explosiveId=18588, mhImbueId=20750, extraIds=[10646,12460],
                elixirIds=[21546,13454,250335,250341,13445,250350,13452], defensivePotId=13455)
    return payload


def render(result):
    if result["encounter"] != "Umbrinoth":
        raise ValueError("Wrong encounter")
    if result.get("byDPS"):
        return (f"### Umbrinoth · {result['dps']:,.1f} DPS · Equipped\n"
                f"-# {result['iterations']:,} fights · {result['duration']} ± {result['variation']}s · "
                f"APL · {result['rotation']} · Private result")
    return (
        f"### Umbrinoth · {1-result['death']:.1%} survival · Equipped\n"
        f"-# {result['death']:.1%} simulated death rate\n"
        f"-# • Damage taken · **{result['dtps']:,.1f}/s**\n"
        f"-# • Threat · **{result['tps']:,.1f}/s**\n"
        f"-# • Damage dealt · **{result['dps']:,.1f} DPS**\n"
        f"-# {result['iterations']:,} fights · {result['duration']} ± {result['variation']}s · "
        f"{result['hps']:,.0f} reference HPS\n"
        "-# Modelled healing, soaks and adds · Equipped gear only · Private result"
        + (f"\n-# APL · {result['rotation']}" if result.get("rotation") else "")
    )


def _fingerprint(item):
    item = item or {}
    return tuple(item.get(field, 0) for field in ("id", "randomSuffix", "enchant"))


def _gear(items, equipped, names):
    """Align retained rings and trinkets before describing replacements."""
    items = list(items)
    if len(items) != len(sim_local.SLOTS) or len(equipped) != len(items):
        raise ValueError("Incomplete gear set")
    for first in (10, 12):
        pair = items[first:first+2]
        old = [_fingerprint(x) for x in equipped[first:first+2]]
        def matches(order):
            return sum(_fingerprint(x) == y for x, y in zip(order, old))
        if matches(pair[::-1]) > matches(pair):
            items[first:first+2] = pair[::-1]
    changes, full = [], []
    for slot, item, worn in zip(sim_local.SLOTS, items, equipped):
        current, previous = _fingerprint(item), _fingerprint(worn)
        name = names.get(str(current[0]), "Unknown item") if current[0] else "Empty"
        full.append(f"{slot} · {name}")
        if current == previous:
            continue
        if current[0] == previous[0]:
            name += " (suffix changed)" if current[1] != previous[1] else " (enchant changed)"
        changes.append(f"{slot} → {name}")
    return " · ".join(changes), full


def comparison(result, equipped):
    if result["encounter"] != "Umbrinoth":
        raise ValueError("Wrong encounter")
    search = result.get("search")
    if not search:
        return render(result), ""
    if not search["finalists"]:
        reason = ("No alternative set finished the simulation." if search["failed"] or search.get("limited") else
                  "No compatible changes found. Check for duplicates or incompatible items.")
        return render(result) + "\n" + reason, ""

    fights = result["iterations"]
    baseline = dict(result, items=equipped)
    by_dps = result.get("byDPS", False)
    def rank_key(row):
        return -row["dps"] if by_dps else (row["death"], row["dtps"], -row["tps"])
    alternatives = sorted(search["finalists"], key=rank_key)[:5]
    ranked = sorted([baseline, *alternatives], key=rank_key)
    winner = ranked[0]
    best = "Equipped ranks first" if winner is baseline else "Best tested set"
    coverage = (f"{search['screened']}/{search['bagCount']} bag items tested · "
                f"{search['singles']} single swaps + {search['combinations']} combinations")
    conditions = f"{fights:,} fights per final set · {result['duration']} ± {result['variation']}s"
    if result.get("hps"):
        conditions += f" · {result['hps']:,.0f} reference HPS"
    if by_dps:
        heading = "Umbrinoth · Best Gear by DPS"
        rules = "Highest average DPS across the encounter, including adds."
        lines = [f"### Umbrinoth · {best} · {winner['dps']:,.1f} DPS",
                 f"-# Equipped · {result['dps']:,.1f} DPS · Ranked by damage including adds"]
    else:
        heading = "Umbrinoth · Progression tank gear"
        rules = "Fewest deaths, then lower damage taken per second, then higher threat."
        lines = [f"### Umbrinoth · {best} · {1-winner['death']:.1%} survival",
                 f"-# Equipped · {1-result['death']:.1%} survival · {round(fights*result['death'])}/{fights} deaths"]
        lines.append(f"-# {result['dtps']:,.1f} DTPS · {result['tps']:,.1f} TPS · {result['dps']:,.1f} DPS")
    lines.extend([f"-# {conditions}", f"-# {coverage}"])
    report = [heading, conditions, coverage, rules, f"APL · {result['rotation']}",
              f"Initial screening used {search['screenIterations']} fights per set.",
              "The search samples combinations. Only the final sets below have confirmed scores."]
    if not by_dps:
        report.append("Survival changes are percentage points compared with equipped gear.")
    if search.get("limited"):
        lines.append("-# Ogre reduced the search to stay within the time limit.")
        report.append(lines[-1][3:])
    if search["keepShield"]:
        report.append("Shield retained throughout the search.")
    if search["failed"]:
        lines.append(f"-# {search['failed']} simulations excluded after errors.")
        report.append(lines[-1][3:])
    # These are observed results under one healing model. Do not present
    # small differences as certainty, even when a tie-breaker picked a winner.
    gap = round(fights*ranked[1]["death"]) - round(fights*winner["death"])
    if by_dps:
        note = "Small DPS differences may be simulation noise."
    elif gap == 0:
        note = "Top two tied on deaths. Lower damage taken wins, then higher threat."
    else:
        note = "Small gaps may be simulation noise. Your raid’s healing and soaks will vary."
    report.append(note)
    # Equipped is always a reference, never one of the five bagged options.
    lines.append(f"### Bagged sets · {len(alternatives)} compared")
    _, worn = _gear(equipped, equipped, search["names"])
    report.extend(["", *(line[3:] for line in lines[1:2 if by_dps else 3]), *worn])
    for rank, row in enumerate(alternatives, 1):
        changes, full = _gear(row["items"], equipped, search["names"])
        if by_dps:
            delta = row["dps"] - result["dps"]
            tag = f"{delta:+,.1f} DPS"
            title = f"{rank}. {row['dps']:,.1f} DPS · {tag}"
            metrics = ""
            if result.get("hps"):
                metrics = f"{1-row['death']:.1%} survival · {row['dtps']:,.1f} DTPS · {row['tps']:,.1f} TPS"
            if row.get("rotation") and row["rotation"] != result["rotation"]:
                metrics = f"APL · {row['rotation']}"
        else:
            deaths = round(fights*row["death"])
            delta = (result["death"] - row["death"]) * 100
            tag = f"{delta:+.1f} pp"
            title = f"{rank}. {1-row['death']:.1%} survival · {deaths} deaths · {tag}"
            metrics = f"{row['dtps']:,.1f} DTPS · {row['tps']:,.1f} TPS · {row['dps']:,.1f} DPS"
        lines.append(f"**{title}**")
        if metrics:
            lines.append(f"-# {metrics}")
        if changes:
            filename = "umbrinoth-dps.txt" if by_dps else "umbrinoth-gear.txt"
            lines.append("-# " + (changes if len(changes.encode("utf-16-le")) <= 720 else f"See changes in {filename}"))
        report.extend(["", title, metrics, changes or "Equipped gear", *full])
    lines.extend([f"-# {note}", f"-# APL · {result['rotation']} · Private comparison"])
    return "\n".join(lines), "\n".join(report)
