package main

import (
    "encoding/json"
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
    base.SimOptions = &p.SimOptions{Iterations: 1000, RandomSeed: 42}
    out := json.NewEncoder(os.Stdout)
    if req.BulkSettings == nil {
        result := core.RunRaidSim(base)
        if result.GetError() != nil || result.GetRaidMetrics().GetDps() == nil {
            os.Exit(3)
        }
        out.Encode(map[string]float64{"dps": result.RaidMetrics.Dps.Avg})
        return
    }
    count := bulk.BulkCombinationCount(&p.BulkCombinationCountRequest{
        BaseRequest: base, BulkSettings: req.BulkSettings,
    })
    if count.Error != nil || count.Combinations < 1 || count.Combinations > 200 {
        os.Exit(4)
    }
    req.TopResults = 10
    progress := make(chan *p.ProgressMetrics, 16)
    bulk.BulkSimAsync(&req, progress, "ogre")
    for update := range progress {
        if result := update.GetFinalBulkSimResult(); result != nil && result.Error == nil && result.Baseline != nil {
            raw, err := protojson.Marshal(result)
            if err == nil {
                os.Stdout.Write(raw)
                return
            }
        }
    }
    os.Exit(3)
}
