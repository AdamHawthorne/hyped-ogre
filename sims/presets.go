package main

import (
    "encoding/json"
    "fmt"
    "os"
    "strings"
    "strconv"
    "google.golang.org/protobuf/proto"

    "github.com/wowsims/forever/sim/core"
    p "github.com/wowsims/forever/sim/core/proto"
    "github.com/wowsims/forever/sim/siml"
    "google.golang.org/protobuf/encoding/protojson"
)

// Materialise only the pinned release's class settings, rotation and test fixtures.
// No user-supplied text is ever interpreted as a path, rotation or SIML.
func buildCatalog() {
    catalog := map[string]json.RawMessage{}
    save := func(key string, player *p.Player) {
        if player.GetRotation() == nil || len(player.Rotation.PriorityList) == 0 || player.Spec == nil {
            panic("missing rotation or spec: "+key)
        }
        data, err := protojson.Marshal(player)
        if err != nil { panic(err) }
        catalog[key] = data
        fmt.Println("Prepared", key)
    }
    for key, folder := range map[string]string{
        "balance": "druid/balance", "shadow": "priest/dps", "elemental": "shaman/elemental",
        "enhancement": "shaman/enhancement", "protpal": "paladin/protection",
        "ret": "paladin/retribution",
    } {
        dir := "ui/specs/"+folder
        f, err := siml.ReadFile(dir+"/defaults.siml")
        if err != nil { panic(err) }
        pl := f.Settings.Player
        if key == "ret" { pl.Rotation = core.GetAplRotation(dir+"/apls","default").Rotation }
        save(key,pl)
    }
    // Read the actual builds, including their pet, ammo, distance, consumables
    // and imported APLs. The weave file inherits consumes from defaults.
    hunter := "ui/specs/hunter/dps/"
    defaults, err := siml.ReadFile(hunter+"defaults.siml")
    if err != nil { panic(err) }
    for _, key := range []string{"bm","mm","sv","sv_melee","sv_weave"} {
        f, err := siml.ReadFile(hunter+"builds/"+key+".siml")
        if err != nil { panic(err) }
        pl := f.Settings.Player
        if key == "sv_weave" { pl.Consumables = defaults.Settings.Player.Consumables }
        if pl.GetConsumables().GetFoodId() == 0 { panic("missing Hunter consumes: "+key) }
        save(key, pl)
    }
    shock, err := siml.ReadFile("ui/specs/paladin/retribution/builds/holy_shock.siml")
    if err != nil { panic(err) }
    shock.Settings.Player.Rotation = core.GetAplRotation("ui/specs/paladin/retribution/apls","holy_shock").Rotation
    save("shock",shock.Settings.Player)
    for key, file := range map[string]string{"affliction":"aff_wrack","demonology":"demo_fire_brand","demoShadow":"demo_shadow_brand","destruction":"destro"} {
        data, err := os.ReadFile("ui/specs/warlock/dps/builds/"+file+".build.json")
        if err != nil { panic(err) }
        var settings p.IndividualSimSettings
        if err := (protojson.UnmarshalOptions{DiscardUnknown:true}).Unmarshal(data,&settings); err != nil { panic(err) }
        save(key,settings.Player)
    }
    for _, v := range []struct{key, folder, apl, gear, talents, settings string}{
        {"protwar","warrior/protection","default","bis_balanced","03-05050105-050530120301021351",`{"protectionWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"defaultStance":"WarriorStanceDefensive","stanceSnapshot":true}}}}`},
        {"arms","warrior/dps","arms","bis_arms","30303213132215201-05050005012-1",`{"dpsWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"startingRage":50,"defaultStance":"WarriorStanceBerserker","stanceSnapshot":true}}}}`},
        {"fury","warrior/dps","fury","bis_fury","30303213102-050530035122100231",`{"dpsWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"startingRage":50,"defaultStance":"WarriorStanceBerserker","stanceSnapshot":true}}}}`},
        {"rogue","rogue/dps","default","backstab/backstab","005303002-3203030202012321351-005",`{"rogue":{"options":{"classOptions":{}}}}`},
        {"cat","druid/feralcat","adaptive","cat","050021-53200032123012125001-055",`{"feralCatDruid":{"options":{"assumeBleedActive":true}}}`},
        {"bear","druid/feralbear","adaptive","bear","-50230332123110125511-055",`{"feralBearDruid":{"options":{"assumeBleedActive":true}}}`},
        {"arcane","mage/dps","arcane","preraid","050205223101311531-5500003-003",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
        {"arcaneFire","mage/dps","arcaneFireFill","preraid","050205203100311531-525000012001-003",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
        {"ffb","mage/dps","ffb","preraidFire","-5550000123011303-2035010311013002",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
        {"fire","mage/dps","deepFire","preraidFire","0502052001001-55500001230133031-003",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
        {"frost","mage/dps","frost","preraidFrost","203205-3-053500031121331251",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
    } {
        dir := "ui/specs/"+v.folder
        var pl p.Player
        if err := protojson.Unmarshal([]byte(v.settings), &pl); err != nil { panic(err) }
        pl.TalentsString = v.talents
        pl.Rotation = core.GetAplRotation(dir+"/apls", v.apl).Rotation
        pl.Equipment = core.GetGearSet(dir+"/gear_sets", v.gear).GearSet
        save(v.key,&pl)
    }
    data,err := json.Marshal(catalog)
    if err != nil {panic(err)}
    if err := os.WriteFile("/presets.json",data,0644); err != nil {panic(err)}
}

// Match the named builds before the website Auto fallback. In particular,
// the ranged Survival and MM presets also carry two-handed stat weapons.
var labels = map[string]string{
    "bm":"Turret (Hawks)", "mm":"Turret", "sv":"Survival Turret",
    "sv_melee":"Survival Melee", "sv_weave":"Melee Weave (Max)",
    "rogue":"Direct", "balance":"Balance", "cat":"Adaptive Cat", "bear":"Adaptive Bear",
    "protwar":"Protection Warrior", "arms":"Arms", "fury":"Fury",
    "protpal":"Protection Paladin", "ret":"Retribution", "shock":"Holy Shock",
    "shadow":"Shadow", "elemental":"Elemental", "enhancement":"Enhancement",
    "affliction":"Affliction (Wrack)", "demonology":"Demo (Fire Brand)",
    "demoShadow":"Demo (Shadow Brand)", "destruction":"Destruction",
    "arcane":"Arcane", "arcaneFire":"Arcane Fire", "ffb":"Frostfire",
    "fire":"Fire", "frost":"Frost",
}

func talent(player *p.Player, tree, position int) byte {
    trees := strings.Split(player.TalentsString, "-")
    if tree >= len(trees) || position > len(trees[tree]) { return '0' }
    return trees[tree][position-1]
}

func mainHand(player *p.Player) *core.Item {
    if len(player.GetEquipment().GetItems()) <= 14 { return nil }
    return core.GetItemByID(player.Equipment.Items[14].GetId())
}

// WoWSims requires a dagger in both hands to cast Mutilate. Without
// them, the sim can return a plausible score made up of white swings.
func usableWeapons(player *p.Player, gear *p.EquipmentSpec) bool {
    if player.Name != "rogue" || talent(player,0,17) != '1' { return true }
    if len(gear.GetItems()) < 16 { return false }
    for _, slot := range []int{14,15} {
        weapon := core.GetItemByID(gear.Items[slot].GetId())
        if weapon == nil || weapon.WeaponType != p.WeaponType_WeaponTypeDagger { return false }
    }
    return true
}

// Mirror the switches in ui/specs/rogue/dps/spec.ts. Re-evaluate the
// dagger requirement for each bag set, never mutate the equipped request.
func rogueRotation(player *p.Player) string {
    mh := mainHand(player)
    slice := talent(player,0,6) == '3'
    mutilate := talent(player,0,17) == '1'
    hemo := talent(player,2,16) == '1'
    backstab := mh != nil && mh.WeaponType == p.WeaponType_WeaponTypeDagger && !mutilate && !hemo
    values := map[string]bool{"Use Backstab":backstab,"Use Slice and Dice":slice}
    for _, v := range player.Rotation.ValueVariables {
        if enabled, ok := values[v.Name]; ok {
            if v.GetValue().GetConst() == nil { os.Exit(5) }
            v.GetValue().GetConst().Val = strconv.FormatBool(enabled)
            delete(values,v.Name)
        }
    }
    if len(values) != 0 { os.Exit(5) }
    label := "Sinister Strike"
    if backstab { label = "Backstab" }
    if mutilate { label = "Mutilate" }
    if hemo { label = "Hemorrhage" }
    if slice { label += " + Slice and Dice" }
    return label
}

func applyPreset(base *p.RaidSimRequest, player *p.Player, isTankSim bool) string {
    key := player.Name
    if key == "sv_auto" {
        key = "sv"
        if mh := mainHand(player); mh != nil && mh.HandType == p.HandType_HandTypeTwoHand { key = "sv_weave" }
    }
    label := labels[key]
    if label == "" { os.Exit(5) }
    data,err := os.ReadFile("/presets.json")
    var catalog map[string]json.RawMessage
    var preset p.Player
    if err != nil || json.Unmarshal(data,&catalog) != nil || protojson.Unmarshal(catalog[key],&preset) != nil {os.Exit(5)}
    player.Spec = preset.Spec
    player.Rotation = preset.Rotation
    if isTankSim { return label }
    player.ReactionTimeMaxMs = 350
    player.ChannelClipDelayMaxMs = 250
    if key == "enhancement" {
        player.ReactionTimeMs, player.ReactionTimeMaxMs = preset.ReactionTimeMs, preset.ReactionTimeMaxMs
    }
    if key == "rogue" { label = rogueRotation(player) }
    if key == "ret" || key == "shock" || player.GetHunter() != nil {
        player.DistanceFromTarget = preset.DistanceFromTarget
        player.Consumables = proto.Clone(preset.Consumables).(*p.ConsumesSpec)
        player.Consumables.ElixirIds = append(player.Consumables.ElixirIds,250343,6373)
    }
    if hunter := player.GetHunter(); hunter != nil {
        options := hunter.GetOptions().GetClassOptions()
        if options == nil { os.Exit(5) }
        if talent(player,1,9) == '1' {
            options.PetType = p.HunterOptions_PetNone
            label += " · Lone Wolf"
        } else {
            if options.PetType == p.HunterOptions_PetNone { options.PetType = p.HunterOptions_Raptor }
            label += " · "+options.PetType.String()
        }
    }
    player.Buffs = core.FullIndividualBuffs
    base.Raid.Buffs = core.FullRaidBuffs
    base.Raid.Debuffs = core.FullDebuffs
    return label
}

// Resolve the pinned UI's Barrow Deeps/Umbrinoth preset, not arbitrary imported
// targets. The database supplies all waves, default strategies and tank healing.
func runUmbrinoth(base *p.RaidSimRequest, player *p.Player) {
    if player.Name != "protwar" && player.Name != "protpal" && player.Name != "bear" { os.Exit(2) }
    encounter := &p.Encounter{Duration: 493, DurationVariation: 22, ZoneId: 16871,
        ExecuteProportion_20: 0.2, ExecuteProportion_35: 0.35}
    for _, preset := range core.PresetEncounters {
        if preset.Path != "Barrow Deeps/Umbrinoth" { continue }
        for _, slot := range preset.Targets {
            encounter.Targets = append(encounter.Targets, core.GetPresetTargetWithPath(slot.Path).TunedConfig())
        }
        player.HealingModel = preset.HealingModel
        break
    }
    if len(encounter.Targets) != 22 || encounter.Targets[0].Id != 259913 ||
        player.HealingModel == nil || player.HealingModel.Hps != 828 { os.Exit(5) }
    base.Encounter = encounter
    base.SimOptions = &p.SimOptions{Iterations: 500, RandomSeed: 42}
    result := core.RunRaidSim(base)
    if result.GetError() != nil || len(result.GetRaidMetrics().GetParties()) == 0 ||
        len(result.RaidMetrics.Parties[0].Players) == 0 { os.Exit(3) }
    unit := result.RaidMetrics.Parties[0].Players[0]
    if unit.GetDtps().GetAvg() <= 0 { os.Exit(3) }
    if err := json.NewEncoder(os.Stdout).Encode(map[string]any{
        "encounter":"Umbrinoth", "rotation":labels[player.Name], "iterations":base.SimOptions.Iterations,
        "dps":unit.GetDps().GetAvg(), "tps":unit.GetThreat().GetAvg(),
        "dtps":unit.GetDtps().GetAvg(), "death":unit.GetChanceOfDeath(),
        "targets":len(encounter.Targets), "duration":encounter.Duration,
        "variation":encounter.DurationVariation, "hps":player.HealingModel.Hps,
    }); err != nil { os.Exit(3) }
}
