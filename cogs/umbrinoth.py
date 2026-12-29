"""WoWSims Forever v1.0.164 tank presets, independent of the Patchwerk leaderboard."""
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
    return (
        f"### Umbrinoth · {result['death']:.1%} simulated death rate\n"
        f"-# • Damage taken · **{result['dtps']:,.1f}/s**\n"
        f"-# • Threat · **{result['tps']:,.1f}/s**\n"
        f"-# • Damage dealt · **{result['dps']:,.1f} DPS**\n"
        f"-# {result['iterations']:,} fights · {result['duration']} ± {result['variation']}s · "
        f"{result['hps']:,.0f} reference HPS\n"
        "-# Modelled healing, soaks and adds · Equipped gear only · Private result"
        + (f"\n-# APL · {result['rotation']}" if result.get("rotation") else "")
    )
