package main

import (
    "encoding/json"
    "sort"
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
    patchwerk(base,player)
    for _, item := range player.GetEquipment().GetItems() {
        if item.GetId() != 0 && core.GetItemByID(item.GetId()) == nil { os.Exit(6) }
    }
    base.SimOptions = &p.SimOptions{Iterations: 1000, RandomSeed: 42}
    if len(os.Args) == 2 && os.Args[1] == "check" { base.SimOptions.Iterations = 5 }
    out := json.NewEncoder(os.Stdout)
    if req.BulkSettings == nil {
        result := core.RunRaidSim(base)
        if result.GetError() != nil || result.GetRaidMetrics().GetDps() == nil {
            os.Exit(3)
        }
        out.Encode(map[string]float64{"dps": result.RaidMetrics.Dps.Avg})
        return
    }
    // Bound generation as well as scoring. Each pool contributes up to two sets.
    items := req.BulkSettings.Items
    req.BulkSettings = nil
    // Every ranked baseline uses the same seed and iteration count.
    equipped := core.RunRaidSim(proto.Clone(base).(*p.RaidSimRequest))
    if equipped.GetError() != nil || equipped.GetRaidMetrics().GetDps() == nil { os.Exit(3) }
    base.SimOptions.Iterations = 250
    seen := make(map[string]bool)
    for start := 0; start < len(items) && len(req.Candidates) < 10; start += 4 {
        group := items[start:min(start+4, len(items))]
        pool := &p.BulkSimRequest{BaseRequest: base, BulkSettings: &p.BulkSettings{Items: group}}
        if bulk.EnsureBulkSimCandidatesGenerated(pool) != nil {
            os.Exit(4)
        }
        added := 0
        for i := len(pool.Candidates)-1; i >= 0 && added < 2 && len(req.Candidates) < 10; i-- {
            candidate := pool.Candidates[i]
            key := candidate.Gear.String()
            if seen[key] {
                continue
            }
            seen[key] = true
            candidate.Index = int32(len(req.Candidates))
            req.Candidates = append(req.Candidates, candidate)
            added++
        }
    }
    if len(req.Candidates) == 0 {
        out.Encode(map[string]any{"dps":equipped.RaidMetrics.Dps.Avg, "noChanges":true})
        return
    }
    // The native adaptive ranker may allocate tens of thousands of iterations.
    // Score each sampled set serially at a fixed count with a common seed.
    score := func(gear *p.EquipmentSpec) *p.BulkGearResult {
        trial := proto.Clone(base).(*p.RaidSimRequest)
        trial.Raid.Parties[0].Players[0].Equipment = proto.Clone(gear).(*p.EquipmentSpec)
        result := core.RunRaidSim(trial)
        if result.GetError() != nil || result.GetRaidMetrics().GetDps() == nil {
            os.Exit(3)
        }
        return &p.BulkGearResult{Gear: gear, DpsMetrics: result.RaidMetrics.Dps}
    }
    ranked := &p.BulkSimResult{Baseline: score(player.Equipment)}
    for _, candidate := range req.Candidates {
        ranked.TopResults = append(ranked.TopResults, score(candidate.Gear))
    }
    sort.SliceStable(ranked.TopResults, func(i, j int) bool {
        return ranked.TopResults[i].DpsMetrics.Avg > ranked.TopResults[j].DpsMetrics.Avg
    })
    // Use spare trial slots to test the strongest distinct single-slot gains together.
    // Reuse the generator so paired slots and weapon rules still apply.
    picks := []*p.ItemSpec{}
    taken := map[int]bool{}
    for _, row := range ranked.TopResults {
        if row.DpsMetrics.Avg <= ranked.Baseline.DpsMetrics.Avg || len(ranked.TopResults) >= 10 {
            break
        }
        changed := -1
        for slot, item := range row.Gear.Items {
            if slot >= len(player.Equipment.Items) || proto.Equal(item, player.Equipment.Items[slot]) {
                continue
            }
            if changed >= 0 || item.GetId() == 0 {
                changed = -1
                break
            }
            changed = slot
        }
        if changed < 0 || taken[changed] {
            continue
        }
        taken[changed] = true
        picks = append(picks, row.Gear.Items[changed])
        if len(picks) < 2 {
            continue
        }
        pool := &p.BulkSimRequest{BaseRequest: base, BulkSettings: &p.BulkSettings{Items: picks}}
        if bulk.EnsureBulkSimCandidatesGenerated(pool) != nil {
            break
        }
        for _, candidate := range pool.Candidates {
            hits := 0
            for _, pick := range picks {
                for _, item := range candidate.Gear.Items {
                    if proto.Equal(pick, item) {
                        hits++
                        break
                    }
                }
            }
            if hits == len(picks) && !seen[candidate.Gear.String()] {
                seen[candidate.Gear.String()] = true
                ranked.TopResults = append(ranked.TopResults, score(candidate.Gear))
                break
            }
        }
        if len(picks) == 3 {
            break
        }
    }
    sort.SliceStable(ranked.TopResults, func(i, j int) bool {
        return ranked.TopResults[i].DpsMetrics.Avg > ranked.TopResults[j].DpsMetrics.Avg
    })
    raw, err := protojson.Marshal(ranked)
    if err != nil {
        os.Exit(3)
    }
    // Use the exact same pinned Forever database for scoring and display.
    names := map[int32]string{}
    for _, row := range append(ranked.TopResults, ranked.Baseline) {
        for _, spec := range row.GetGear().GetItems() {
            if item := core.GetItemByID(spec.GetId()); item != nil && item.Name != "" {
                names[spec.GetId()] = item.Name
            }
        }
    }
    out.Encode(map[string]any{"dps":equipped.RaidMetrics.Dps.Avg, "ranking": json.RawMessage(raw), "names": names})
}
