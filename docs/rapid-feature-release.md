# Rapid feature release plan

Goal: request -> isolated change -> automated safety checks -> merge -> one controlled production update -> verification, with an ordinary release taking minutes rather than manual recovery. This is a target, not a measured SLA.

Current incident: #195 must stay open. Do not enable the old CLI update path. Main matches c9d595b runtime; #198 is a staging-only prototype. Verify active volume snapshots through #199, independent encrypted SQLite backups with a restore drill, and live Discord health.

## One-time acceptance
- Provision a separate Fly app called hyped-ogre-staging with its own /data volume and scoped token, separate Discord test bot/server, synthetic data only. No production Discord, Google Sheets or Warcraft Logs credentials or IDs.
- Configure GitHub environment staging with STAGING_FLY_API_TOKEN secret and STAGING_MACHINE_ID / STAGING_VOLUME_ID variables; restrict to main. Push a known staging image by digest. Dispatch Staging single-request acceptance on main. The script acquires a lease, performs a single update, confirms the new instance/digest and mount on three observations, then releases the lease. On ambiguous failures it stops; the finite lease expires. Do not rerun on uncertainty.
- Verify an actual Discord interaction and data persistence in staging. Exercise stale version and failed update paths safely. Review Fly logs/support diagnosis of the original host failure.
- Integrate the accepted controller into the existing production concurrency group, keeping a fail-closed gate, exact SHA, snapshot/backup check, lease, one request, and read-only readiness. Preserve all configuration except the approved image; use immutable digest. Keep deployment and application acceptance distinct. Do not close the incident latch or enable automatic releases until this is verified and approved.

## Normal feature loop after acceptance
1. User describes feature, assistant builds on isolated branch with regression tests.
2. CI validates Linux/Windows, builds image and exercises synthetic Discord/SQLite paths. Merge exact tested revision only.
3. Coalesced central release checks latest main, skips unchanged runtime, honors raid freeze and existing latch. Cache dependencies/layers and avoid needless duplicate work only with exact artifact provenance.
4. Build immutable candidate, validate current machine and /data, verify recent recovery point, acquire lease, submit single update; no automatic retries/rollback on an ambiguous result.
5. Observe expected instance/image, health, and Discord interaction; report actual release SHA. No routine deployments during protected raid windows or active incident.

No production mutation is added by this plan or the staging workflow.
