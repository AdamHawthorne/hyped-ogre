package main

import (
    "encoding/json"
    "math"
    "os"
    "sort"

    "github.com/wowsims/forever/sim/core"
    p "github.com/wowsims/forever/sim/core/proto"
    "google.golang.org/protobuf/proto"
)

// Always use the same full encounter, tank assignment, healing and APL.
// Screening and confirmation have disjoint seeds. Each comparison within
// a stage uses the same seed and iteration count.
type tankScore struct {
    Death float64 `json:"death"`
    Dtps  float64 `json:"dtps"`
    Tps   float64 `json:"tps"`
    Dps   float64 `json:"dps"`
}

func tankTrial(base *p.RaidSimRequest, gear *p.EquipmentSpec, iterations int32, seed int64) (tankScore, bool) {
    trial := proto.Clone(base).(*p.RaidSimRequest)
    trial.SimOptions = &p.SimOptions{Iterations:iterations, RandomSeed:seed}
    trial.Raid.Parties[0].Players[0].Equipment = proto.Clone(gear).(*p.EquipmentSpec)
    result := core.RunRaidSim(trial)
    if result.GetError() != nil || len(result.GetRaidMetrics().GetParties()) == 0 ||
        len(result.RaidMetrics.Parties[0].Players) == 0 { return tankScore{}, false }
    unit := result.RaidMetrics.Parties[0].Players[0]
    score := tankScore{unit.GetChanceOfDeath(),unit.GetDtps().GetAvg(),
        unit.GetThreat().GetAvg(),unit.GetDps().GetAvg()}
    for _, value := range []float64{score.Death,score.Dtps,score.Tps,score.Dps} {
        if math.IsNaN(value) || math.IsInf(value,0) { return tankScore{}, false }
    }
    return score, score.Dtps > 0 && score.Death >= 0 && score.Death <= 1
}

type tankSet struct {
    tankScore
    Items []*p.ItemSpec `json:"items"`
    item *p.ItemSpec
    slot int
}

func orderTanks(sets []tankSet) {
    sort.SliceStable(sets, func(i,j int) bool {
        a,b := sets[i],sets[j]
        if a.Death != b.Death { return a.Death < b.Death }
        if a.Dtps != b.Dtps { return a.Dtps < b.Dtps }
        return a.Tps > b.Tps
    })
}

func shielded(gear *p.EquipmentSpec) bool {
    if len(gear.Items) <= 15 { return false }
    item := core.GetItemByID(gear.Items[15].GetId())
    return item != nil && item.WeaponType == p.WeaponType_WeaponTypeShield
}

type tankSearch struct {
    BagCount int `json:"bagCount"`
    Screened int `json:"screened"`
    Singles int `json:"singles"`
    Combinations int `json:"combinations"`
    ScreenIterations int32 `json:"screenIterations"`
    Failed int `json:"failed"`
    KeepShield bool `json:"keepShield"`
    Finalists []tankSet `json:"finalists"`
    Names map[int32]string `json:"names"`
}

func searchTanks(base *p.RaidSimRequest, player *p.Player, items []*p.ItemSpec) tankSearch {
    worn := player.Equipment
    search := tankSearch{BagCount:len(items),KeepShield:shielded(worn),
        Finalists:[]tankSet{},Names:map[int32]string{}}
    sort.Slice(items,func(i,j int) bool { return lessItem(items[i],items[j]) })
    seen := map[gearKey]bool{identity(worn):true}
    var candidates []tankSet
    // Use the WoWSims generator for class, unique, ring, trinket and hand
    // restrictions. Never give it the unrestricted inventory cross product.
    add := func(gear *p.EquipmentSpec, selected []*p.ItemSpec, multi bool) {
        if len(gear.GetItems()) != 17 || (search.KeepShield && !shielded(gear)) { return }
        slots := restore(gear,worn,selected,player)
        if (!multi && len(slots)!=1) || (multi && len(slots)<2) { return }
        id := identity(gear)
        if seen[id] { return }
        seen[id] = true
        candidates = append(candidates,tankSet{Items:gear.Items,item:selected[0],slot:slots[0]})
    }
    for _, item := range items {
        info := core.GetItemByID(item.GetId())
        if info == nil || !info.UsableBy(player.Class) { continue }
        before := len(candidates)
        selected := []*p.ItemSpec{item}
        for _, c := range generate(base,selected) { add(c.Gear,selected,false) }
        if len(candidates)>before { search.Screened++ }
    }
    search.Singles = len(candidates)
    if search.Singles==0 { return search }
    // Bound the workload independently of bag size. Up to five distinct
    // promising slots supply at most 26 additional multi-item trials.
    const maxCombos = 26
    search.ScreenIterations = int32(min(64,1600/(search.Singles+maxCombos)))
    evaluate := func(input []tankSet, iterations int32, seed int64) []tankSet {
        scored := make([]tankSet,0,len(input))
        for _, row := range input {
            score, ok := tankTrial(base,&p.EquipmentSpec{Items:row.Items},iterations,seed)
            if !ok { search.Failed++; continue }
            row.tankScore = score
            scored = append(scored,row)
        }
        orderTanks(scored)
        return scored
    }
    ranked := evaluate(candidates,search.ScreenIterations,73001)
    var picks []*p.ItemSpec
    used := map[int]bool{}
    picked := map[*p.ItemSpec]bool{}
    for _, row := range ranked {
        if used[row.slot] || picked[row.item] { continue }
        picks = append(picks,row.item)
        used[row.slot],picked[row.item] = true,true
        if len(picks)==5 { break }
    }
    if len(picks)>=2 {
        for _, c := range generate(base,picks) {
            add(c.Gear,picks,true)
            if len(candidates)-search.Singles >= maxCombos { break }
        }
        search.Combinations = len(candidates)-search.Singles
        ranked = append(ranked,evaluate(candidates[search.Singles:],search.ScreenIterations,73001)...)
        orderTanks(ranked)
    }
    // Confirm the shortlist independently before committing to the 500-pull runs.
    if len(ranked)>3 { ranked = evaluate(ranked[:min(7,len(ranked))],100,91001) }
    search.Finalists = evaluate(ranked[:min(3,len(ranked))],base.SimOptions.Iterations,base.SimOptions.RandomSeed)
    names := func(items []*p.ItemSpec) {
        for _, spec := range items {
            if item := core.GetItemByID(spec.GetId()); item != nil && item.Name!="" {
                search.Names[spec.GetId()] = item.Name
            }
        }
    }
    names(worn.Items)
    for _, row := range search.Finalists { names(row.Items) }
    return search
}

func runUmbrinoth(base *p.RaidSimRequest, player *p.Player, bags *p.BulkSettings) {
    configureUmbrinoth(base,player)
    equipped, ok := tankTrial(base,player.Equipment,base.SimOptions.Iterations,base.SimOptions.RandomSeed)
    if !ok { os.Exit(3) }
    output := map[string]any{
        "encounter":"Umbrinoth", "rotation":labels[player.Name], "iterations":base.SimOptions.Iterations,
        "dps":equipped.Dps, "tps":equipped.Tps, "dtps":equipped.Dtps, "death":equipped.Death,
        "targets":len(base.Encounter.Targets), "duration":base.Encounter.Duration,
        "variation":base.Encounter.DurationVariation, "hps":player.HealingModel.Hps,
    }
    if bags!=nil { output["search"] = searchTanks(base,player,bags.Items) }
    if err := json.NewEncoder(os.Stdout).Encode(output); err != nil { os.Exit(3) }
}
