package main

import (
    "encoding/json"
    "fmt"
    "os"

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
        "ret": "paladin/retribution", "hunter": "hunter/dps",
    } {
        dir := "ui/specs/"+folder
        f, err := siml.ReadFile(dir+"/defaults.siml")
        if err != nil { panic(err) }
        pl := f.Settings.Player
        if key == "hunter" { pl.Rotation = core.GetAplRotation(dir+"/apls","turret").Rotation }
        if key == "ret" { pl.Rotation = core.GetAplRotation(dir+"/apls","default").Rotation }
        save(key,pl)
    }
    for key, file := range map[string]string{"affliction":"aff_wrack","demonology":"demo_shadow_brand","destruction":"destro"} {
        data, err := os.ReadFile("ui/specs/warlock/dps/builds/"+file+".build.json")
        if err != nil { panic(err) }
        var settings p.IndividualSimSettings
        if err := (protojson.UnmarshalOptions{DiscardUnknown:true}).Unmarshal(data,&settings); err != nil { panic(err) }
        save(key,settings.Player)
    }
    for _, v := range []struct{key, folder, apl, gear, talents, settings string}{
        {"protwar","warrior/protection","default","bis_balanced","03-05050105-050530120301021351",`{"protectionWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"defaultStance":"WarriorStanceDefensive","stanceSnapshot":true}}}}`},
        {"arms","warrior/dps","arms","bis_arms","30303213132215201-05050005012-1",`{"dpsWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"defaultStance":"WarriorStanceBattle","stanceSnapshot":true}}}}`},
        {"fury","warrior/dps","fury","bis_fury","30303213102-050530035122100231",`{"dpsWarrior":{"options":{"classOptions":{"queueDelay":250,"useBattleShout":true,"defaultStance":"WarriorStanceBerserker","stanceSnapshot":true}}}}`},
        {"rogue","rogue/dps","default","backstab/backstab","005303002-3203030202012321351-005",`{"rogue":{"options":{"classOptions":{}}}}`},
        {"cat","druid/feralcat","adaptive","cat","050021-53200032123012125001-055",`{"feralCatDruid":{"options":{"assumeBleedActive":true}}}`},
        {"bear","druid/feralbear","adaptive","bear","-50230332123110125511-055",`{"feralBearDruid":{"options":{"assumeBleedActive":true}}}`},
        {"arcane","mage/dps","arcane","preraid","050205223101311531-5500003-003",`{"mage":{"options":{"classOptions":{"defaultMageArmor":1}}}}`},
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

func applyPreset(base *p.RaidSimRequest, player *p.Player, isTankSim bool) {
    data,err := os.ReadFile("/presets.json")
    var catalog map[string]json.RawMessage
    var preset p.Player
    if err != nil || json.Unmarshal(data,&catalog) != nil || protojson.Unmarshal(catalog[player.Name],&preset) != nil {os.Exit(5)}
    player.Spec = preset.Spec
    player.Rotation = preset.Rotation
    if isTankSim { return }
    player.Buffs = core.FullIndividualBuffs
    base.Raid.Buffs = core.FullRaidBuffs
    base.Raid.Debuffs = core.FullDebuffs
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
        "encounter":"Umbrinoth", "iterations":base.SimOptions.Iterations,
        "dps":unit.GetDps().GetAvg(), "tps":unit.GetThreat().GetAvg(),
        "dtps":unit.GetDtps().GetAvg(), "death":unit.GetChanceOfDeath(),
        "targets":len(encounter.Targets), "duration":encounter.Duration,
        "variation":encounter.DurationVariation, "hps":player.HealingModel.Hps,
    }); err != nil { os.Exit(3) }
}
