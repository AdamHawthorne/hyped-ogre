package main

import (
    "encoding/json"
    "sort"
    "slices"
    "google.golang.org/protobuf/proto"
    "io"
    "os"

    "github.com/wowsims/forever/sim"
    "github.com/wowsims/forever/sim/core"
    "github.com/wowsims/forever/sim/core/bulk"
    p "github.com/wowsims/forever/sim/core/proto"
    "google.golang.org/protobuf/encoding/protojson"
)

func main() {
    sim.RegisterAll()
    if len(os.Args) == 2 && os.Args[1] == "catalog" { buildCatalog(); return }
    data, err := io.ReadAll(os.Stdin)
    var req p.BulkSimRequest
    if err != nil || protojson.Unmarshal(data, &req) != nil {
        os.Exit(2)
    }
    base := req.GetBaseRequest()
    parties := base.GetRaid().GetParties()
    if len(parties) != 1 || len(parties[0].GetPlayers()) != 1 ||
        len(base.GetEncounter().GetTargets()) != 1 || base.GetEncounter().GetDuration() <= 0 ||
        base.GetEncounter().GetDuration() > 300 || base.GetEncounter().GetDurationVariation() > 60 {
        os.Exit(2)
    }
    player := parties[0].Players[0]
    isTankSim := len(os.Args) == 2 && os.Args[1] == "umbrinoth"
    bestGear := len(os.Args) == 2 && os.Args[1] == "umbrinoth-dps"
    tankProfile := player.Name == "protwar" || player.Name == "protpal" || player.Name == "bear"
    rotation := applyPreset(base, player, isTankSim || (bestGear && tankProfile))
    for _, item := range player.GetEquipment().GetItems() {
        if item.GetId() != 0 && core.GetItemByID(item.GetId()) == nil { os.Exit(6) }
    }
    if isTankSim || bestGear {
        if (isTankSim && !tankProfile) || (tankProfile && len(base.Raid.Tanks)!=1) ||
            (!tankProfile && len(base.Raid.Tanks)!=0) || len(player.GetEquipment().GetItems()) != 17 ||
            len(req.GetBulkSettings().GetItems()) > 40 { os.Exit(2) }
        if !usableWeapons(player, player.Equipment) {
            json.NewEncoder(os.Stdout).Encode(map[string]string{"error":"requires-two-daggers"})
            return
        }
        runUmbrinoth(base, player, req.BulkSettings, rotation, bestGear)
        return
    }
    const boardIterations = 3000
    const finalIterations = 2000
    const screenIterations = 125
    base.SimOptions = &p.SimOptions{Iterations: boardIterations, RandomSeed: 42}
    verify := len(os.Args) == 2 && os.Args[1] == "check"
    casts := map[int32]int32{}
    if verify { base.SimOptions.Iterations = 100 }

    // Each run gets a fresh request. Never feed a bag result to the leaderboard.
    rotations := map[gearKey]string{}
    score := func(gear *p.EquipmentSpec, iterations int32, seed int64) *p.BulkGearResult {
        trial := proto.Clone(base).(*p.RaidSimRequest)
        trial.SimOptions.Iterations = iterations
        trial.SimOptions.RandomSeed = seed
        trial.Raid.Parties[0].Players[0].Equipment = proto.Clone(gear).(*p.EquipmentSpec)
        if player.Name == "rogue" {
            rotations[identity(gear)] = rogueRotation(trial.Raid.Parties[0].Players[0])
        }
        result := core.RunRaidSim(trial)
        if result.GetError() != nil || result.GetRaidMetrics().GetDps() == nil { os.Exit(3) }
        // Only the image test sees cast counts. A positive DPS result can
        // come from auto-attacks even when the intended rotation is broken.
        if verify {
            for _, action := range result.RaidMetrics.Parties[0].Players[0].Actions {
                if id := action.GetId().GetSpellId(); id != 0 && !action.IsPassive {
                    for _, target := range action.Targets {
                        if target.Casts > 0 { casts[id] += target.Casts }
                    }
                }
            }
        }
        return &p.BulkGearResult{Gear: gear, DpsMetrics: result.RaidMetrics.Dps}
    }
    worn := player.Equipment
    if !usableWeapons(player, worn) {
        json.NewEncoder(os.Stdout).Encode(map[string]string{"error":"requires-two-daggers"})
        return
    }
    equipped := score(worn, base.SimOptions.Iterations, 42)
    output := map[string]any{"rotation":rotation, "dps": equipped.DpsMetrics.Avg, "iterations": base.SimOptions.Iterations}
    if verify { output["casts"] = casts }
    out := json.NewEncoder(os.Stdout)
    if req.BulkSettings == nil {
        out.Encode(output)
        return
    }
    items := req.BulkSettings.Items
    if len(items) > 40 || len(worn.Items) != 17 { os.Exit(2) }
    sort.Slice(items, func(i,j int) bool { return lessItem(items[i],items[j]) })

    // Never expand the cross product of the whole inventory. Generate all legal
    // placements for one bag entry at a time, including paired slots and weapons.
    type trialSet struct {
        gear *p.EquipmentSpec
        item *p.ItemSpec
        slot int
        dps float64
    }
    var trials []trialSet
    seen := map[gearKey]bool{identity(worn): true}
    screened := 0
    screen := func(gear *p.EquipmentSpec, item *p.ItemSpec, slot int) {
        if !usableWeapons(player, gear) { return }
        key := identity(gear)
        if seen[key] { return }
        seen[key] = true
        dps := score(gear, screenIterations, 73).DpsMetrics.Avg
        trials = append(trials, trialSet{gear, item, slot, dps})
    }
    for _, item := range items {
        if core.GetItemByID(item.GetId()) == nil { continue }
        before := len(trials)
        for _, candidate := range generate(base, []*p.ItemSpec{item}) {
            slots := restore(candidate.Gear, worn, []*p.ItemSpec{item}, player)
            if len(slots) == 1 { screen(candidate.Gear, item, slots[0]) }
        }
        if len(trials) > before { screened++ }
    }
    output["bagCount"], output["screened"] = len(items), screened
    if len(trials) == 0 {
        output["noChanges"] = true
        out.Encode(output)
        return
    }
    singles := len(trials)
    order := func() {
        sort.SliceStable(trials, func(i,j int) bool { return trials[i].dps > trials[j].dps })
    }
    order()
    // Prefer the best item in each slot. Include close losses too, as crossing
    // a set bonus or a stat cap can reverse the result of a single swap.
    var picks []*p.ItemSpec
    usedSlots := map[int]bool{}
    usedItems := map[[2]int32]bool{}
    for _, t := range trials {
        key := itemKey(t.item)
        if usedSlots[t.slot] || usedItems[key] { continue }
        usedSlots[t.slot], usedItems[key] = true, true
        picks = append(picks, t.item)
        if len(picks) == 5 { break }
    }
    if len(picks) >= 2 {
        for _, candidate := range generate(base, picks) {
            if len(restore(candidate.Gear, worn, picks, player)) >= 2 {
                screen(candidate.Gear, nil, -1)
            }
            if len(trials)-singles >= 32 { break }
        }
    }
    order()
    // Use a fresh common seed for confirmation, independent of shortlisting.
    ranked := &p.BulkSimResult{Baseline: score(worn, finalIterations, 42)}
    for _, t := range trials[:min(5,len(trials))] {
        ranked.TopResults = append(ranked.TopResults, score(t.gear, finalIterations, 42))
    }
    sort.SliceStable(ranked.TopResults, func(i,j int) bool {
        return ranked.TopResults[i].DpsMetrics.Avg > ranked.TopResults[j].DpsMetrics.Avg
    })
    if player.Name == "rogue" {
        var top []string
        for _, row := range ranked.TopResults { top = append(top, rotations[identity(row.Gear)]) }
        output["topRotations"] = top
    }
    raw, err := protojson.Marshal(ranked)
    if err != nil { os.Exit(3) }
    names := map[int32]string{}
    for _, row := range append(ranked.TopResults, ranked.Baseline) {
        for _, spec := range row.GetGear().GetItems() {
            if item := core.GetItemByID(spec.GetId()); item != nil && item.Name != "" {
                names[spec.GetId()] = item.Name
            }
        }
    }
    output["ranking"], output["names"] = json.RawMessage(raw), names
    output["singles"], output["combinations"] = singles, len(trials)-singles
    output["comparisonIterations"], output["screenIterations"] = finalIterations, screenIterations
    out.Encode(output)
}

func generate(base *p.RaidSimRequest, items []*p.ItemSpec) []*p.BulkGearCandidate {
    pool := &p.BulkSimRequest{BaseRequest: base, BulkSettings: &p.BulkSettings{Items: items}}
    if bulk.EnsureBulkSimCandidatesGenerated(pool) != nil { os.Exit(4) }
    return pool.Candidates
}

func itemKey(item *p.ItemSpec) [2]int32 {
    return [2]int32{item.GetId(), item.GetRandomSuffix()}
}

func lessItem(a, b *p.ItemSpec) bool {
    if a.GetId() != b.GetId() { return a.GetId() < b.GetId() }
    if a.GetRandomSuffix() != b.GetRandomSuffix() { return a.GetRandomSuffix() < b.GetRandomSuffix() }
    return a.GetEnchant() < b.GetEnchant()
}

type gearKey [17][3]int32

func identity(gear *p.EquipmentSpec) gearKey {
    var key gearKey
    for i, item := range gear.Items {
        key[i] = [3]int32{item.GetId(), item.GetRandomSuffix(), item.GetEnchant()}
    }
    // Ring and trinket ordering does not create a new gear set.
    for _, i := range []int{10,12} {
        if slices.Compare(key[i][:], key[i+1][:]) > 0 { key[i], key[i+1] = key[i+1], key[i] }
    }
    return key
}

// Bulk normally carries compatible enchants over from the replaced slot.
// Match physical items back to their exports, keeping unchanged slots first,
// then moved equipment, then one copy of each selected item.
func restore(gear, worn *p.EquipmentSpec, items []*p.ItemSpec, player *p.Player) []int {
    used := make([]bool, len(worn.Items)+len(items))
    for i, item := range gear.Items {
        if item.GetId() != 0 && itemKey(item) == itemKey(worn.Items[i]) { used[i] = true }
    }
    var slots []int
    sources := append(slices.Clone(worn.Items), items...)
    for i, item := range gear.Items {
        if item.GetId() == 0 || itemKey(item) == itemKey(worn.Items[i]) { continue }
        found := false
        for j, src := range sources {
            if used[j] || itemKey(item) != itemKey(src) { continue }
            used[j], found = true, true
            if j >= len(worn.Items) { slots = append(slots, i) }
            if (i != 10 && i != 11) || player.Profession1 == p.Profession_Enchanting || player.Profession2 == p.Profession_Enchanting {
                item.Enchant = src.GetEnchant()
            }
            break
        }
        if !found { return nil }
    }
    return slots
}
