package main

import (
    "encoding/json"
    "math"
    "os"
    "sort"
    "time"

    "github.com/wowsims/forever/sim/core"
    p "github.com/wowsims/forever/sim/core/proto"
    "google.golang.org/protobuf/proto"
)

// Always use the same full encounter, tank assignment, healing and APL.
// Screening and confirmation have disjoint seeds. Each comparison within
// a stage uses the same seed and iteration count.
type gearScore struct {
    Death float64 `json:"death"`
    Dtps  float64 `json:"dtps"`
    Tps   float64 `json:"tps"`
    Dps   float64 `json:"dps"`
}

func gearTrial(base *p.RaidSimRequest, gear *p.EquipmentSpec, iterations int32, seed int64) (gearScore, bool) {
    trial := proto.Clone(base).(*p.RaidSimRequest)
    trial.SimOptions = &p.SimOptions{Iterations:iterations, RandomSeed:seed}
    trial.Raid.Parties[0].Players[0].Equipment = proto.Clone(gear).(*p.EquipmentSpec)
    if player := trial.Raid.Parties[0].Players[0]; player.Name == "rogue" { rogueRotation(player) }
    result := core.RunRaidSim(trial)
    if result.GetError() != nil || len(result.GetRaidMetrics().GetParties()) == 0 ||
        len(result.RaidMetrics.Parties[0].Players) == 0 { return gearScore{}, false }
    unit := result.RaidMetrics.Parties[0].Players[0]
    score := gearScore{unit.GetChanceOfDeath(),unit.GetDtps().GetAvg(),
        unit.GetThreat().GetAvg(),result.RaidMetrics.GetDps().GetAvg()}
    for _, value := range []float64{score.Death,score.Dtps,score.Tps,score.Dps} {
        if math.IsNaN(value) || math.IsInf(value,0) { return gearScore{}, false }
    }
    return score, score.Dps > 0 && (len(base.Raid.Tanks)==0 || score.Dtps > 0) &&
        score.Death >= 0 && score.Death <= 1
}

type gearSet struct {
    gearScore
    Items []*p.ItemSpec `json:"items"`
    Rotation string `json:"rotation,omitempty"`
    item *p.ItemSpec
    slot int
}

func orderSets(sets []gearSet, byDPS bool) {
    sort.SliceStable(sets, func(i,j int) bool {
        a,b := sets[i],sets[j]
        if byDPS { return a.Dps > b.Dps }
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

type gearSearch struct {
    BagCount int `json:"bagCount"`
    Screened int `json:"screened"`
    Singles int `json:"singles"`
    Combinations int `json:"combinations"`
    ScreenIterations int32 `json:"screenIterations"`
    Limited bool `json:"limited"`
    Failed int `json:"failed"`
    KeepShield bool `json:"keepShield"`
    Finalists []gearSet `json:"finalists"`
    Names map[int32]string `json:"names"`
}

// Reserve time for matched confirmation before expanding the search. All
// budgets are per request, on one worker, below the outer 60-second cutoff.
func searchGear(base *p.RaidSimRequest, player *p.Player, items []*p.ItemSpec,
    byDPS bool, start time.Time, equipped *gearScore) gearSearch {
    worn := player.Equipment
    search := gearSearch{BagCount:len(items),KeepShield:len(base.Raid.Tanks)>0 && shielded(worn),
        Finalists:[]gearSet{},Names:map[int32]string{}}
    sort.Slice(items,func(i,j int) bool { return lessItem(items[i],items[j]) })
    seen := map[gearKey]bool{identity(worn):true}
    var candidates []gearSet
    // Use the WoWSims generator for class, unique, ring, trinket and hand
    // restrictions. Never give it the unrestricted inventory cross product.
    add := func(gear *p.EquipmentSpec, selected []*p.ItemSpec, multi bool) {
        if len(gear.GetItems()) != 17 || !usableWeapons(player,gear) || (search.KeepShield && !shielded(gear)) { return }
        slots := restore(gear,worn,selected,player)
        if (!multi && len(slots)!=1) || (multi && len(slots)<2) { return }
        id := identity(gear)
        if seen[id] { return }
        seen[id] = true
        candidates = append(candidates,gearSet{Items:gear.Items,item:selected[0],slot:slots[0]})
    }
    for _, item := range items {
        info := core.GetItemByID(item.GetId())
        if info == nil || !info.UsableBy(player.Class) { continue }
        selected := []*p.ItemSpec{item}
        for _, c := range generate(base,selected) { add(c.Gear,selected,false) }
    }
    search.Singles = len(candidates)
    if search.Singles==0 { return search }
    // Six distinct slots give 57 multi-slot subsets. Paired slots can
    // produce more placements, so keep a separate ceiling on candidates.
    const maxCombos = 57
    const maxFinalists = 5
    batch := time.Since(start) // measured cost of 500 equipped fights
    combos, shortlist, recheck := maxCombos, 8, int32(150)
    budget := 3600
    // Leave room for two additional confirmations on slower shared CPUs.
    if batch > 2200*time.Millisecond {
        budget, recheck = 2400, 100
    }
    if batch > 3*time.Second {
        combos, shortlist, recheck, budget = 32, 7, 100, 1800
        search.Limited = true
    }
    search.ScreenIterations = int32(min(48,budget/(search.Singles+combos)))
    evaluate := func(input []gearSet, iterations int32, seed int64, stop time.Duration) []gearSet {
        scored := make([]gearSet,0,len(input))
        for _, row := range input {
            if time.Since(start) >= stop { search.Limited = true; break }
            score, ok := gearTrial(base,&p.EquipmentSpec{Items:row.Items},iterations,seed)
            if !ok { search.Failed++; continue }
            row.gearScore = score
            scored = append(scored,row)
        }
        orderSets(scored,byDPS)
        return scored
    }
    reserve := maxFinalists*batch
    screenUntil := min(27*time.Second, max(2*batch, 53*time.Second-reserve-2*batch))
    ranked := evaluate(candidates,search.ScreenIterations,73001,screenUntil)
    search.Singles = len(ranked)
    tested := map[*p.ItemSpec]bool{}
    for _,row := range ranked { tested[row.item] = true }
    search.Screened = len(tested)
    var picks []*p.ItemSpec
    used := map[int]bool{}
    picked := map[*p.ItemSpec]bool{}
    for _, row := range ranked {
        if used[row.slot] || picked[row.item] { continue }
        picks = append(picks,row.item)
        used[row.slot],picked[row.item] = true,true
        if len(picks)==6 { break }
    }
    if len(picks)>=2 && time.Since(start)<screenUntil {
        candidates = nil
        for _, c := range generate(base,picks) {
            add(c.Gear,picks,true)
            if len(candidates) >= combos { break }
        }
        extra := evaluate(candidates,search.ScreenIterations,73001,screenUntil)
        search.Combinations = len(extra)
        ranked = append(ranked,extra...)
        orderSets(ranked,byDPS)
    }
    if len(ranked)>maxFinalists {
        pool := ranked[:min(shortlist,len(ranked))]
        confirmed := evaluate(pool,recheck,91001,53*time.Second-reserve)
        // A partially checked shortlist must not displace untested contenders.
        if len(confirmed)==len(pool) { ranked = confirmed }
    }
    search.Finalists = evaluate(ranked[:min(maxFinalists,len(ranked))],500,42,56*time.Second-batch)
    // Never compare different fight counts. Only commit a second independent
    // batch if every finalist and equipped completed it successfully.
    if len(search.Finalists)>0 {
        all := append([]gearSet{{Items:worn.Items,gearScore:*equipped}},search.Finalists...)
        complete := true
        for i,row := range all {
            if time.Since(start)+time.Duration(len(all)-i)*batch > 54*time.Second {
                complete = false
                break
            }
            extra,ok := gearTrial(base,&p.EquipmentSpec{Items:row.Items},500,125003)
            if !ok { search.Failed++; complete = false; break }
            all[i].gearScore = gearScore{
                math.Round((row.Death+extra.Death)*500)/1000,
                (row.Dtps+extra.Dtps)/2,(row.Tps+extra.Tps)/2,(row.Dps+extra.Dps)/2}
        }
        if complete {
            *equipped = all[0].gearScore
            search.Finalists = all[1:]
            orderSets(search.Finalists,byDPS)
            base.SimOptions.Iterations = 1000
        } else { search.Limited = true }
    }
    if player.Name == "rogue" {
        for i,row := range search.Finalists {
            alt := proto.Clone(player).(*p.Player)
            alt.Equipment = &p.EquipmentSpec{Items:row.Items}
            search.Finalists[i].Rotation = rogueRotation(alt)
        }
    }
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

func runUmbrinoth(base *p.RaidSimRequest, player *p.Player, bags *p.BulkSettings, rotation string, byDPS bool) {
    start := time.Now()
    configureUmbrinoth(base,player)
    equipped, ok := gearTrial(base,player.Equipment,base.SimOptions.Iterations,base.SimOptions.RandomSeed)
    if !ok { os.Exit(3) }
    var search *gearSearch
    if bags!=nil {
        result := searchGear(base,player,bags.Items,byDPS,start,&equipped)
        search = &result
    }
    output := map[string]any{
        "encounter":"Umbrinoth", "rotation":rotation, "byDPS":byDPS, "iterations":base.SimOptions.Iterations,
        "dps":equipped.Dps, "tps":equipped.Tps, "dtps":equipped.Dtps, "death":equipped.Death,
        "targets":len(base.Encounter.Targets), "duration":base.Encounter.Duration,
        "variation":base.Encounter.DurationVariation, "hps":player.GetHealingModel().GetHps(),
    }
    if search!=nil { output["search"] = search }
    if err := json.NewEncoder(os.Stdout).Encode(output); err != nil { os.Exit(3) }
}
