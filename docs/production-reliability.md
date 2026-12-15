# Production reliability and disaster recovery

## Release controls
- Main merges request one central release check after a two-minute consolidation period. Newer main commits supersede obsolete candidates. The 20-minute schedule is a fallback, not the primary trigger. Running releases are never cancelled by new merges. Identical runtime trees are skipped and the exact revision is tested before releasing. Manual dispatch remains available. Enable HYPED_AUTO_DEPLOY_ENABLED=true once in the production environment to opt in.
- The production environment variable HYPED_PRODUCTION_ENABLED must explicitly be true. Missing or false blocks releases. Set it false during incidents. Do not enable until the incident has ended, tests pass, and the owner approves resuming releases.
- Production dispatch reruns are non-mutating. Before the machine update the controller opens a durable GitHub issue titled Hyped Ogre production release latch - do not close until verified. An open latch blocks all further releases, even for a different SHA. The controller closes it only after verified machine/image/volume stability. If a run is cancelled or fails during release, investigate and close the issue only after verified recovery. Build-only failures before the latch may be reconsidered on the next schedule; they do not restart the bot. No automatic rollback or retry of a failed machine update. Never issue independent Fly mutations.
- All production operations use the same concurrency group. GitHub may replace pending requests; do not assume FIFO. Inspect runs before dispatch. Exact merged commit is retested, and main must remain unchanged at preflight.
- Routine deploys are blocked Wednesday and Sunday 18:00 UK through 03:00 the following day. Add one-off raid freeze dates via the environment gate.
- Repository owner must enable branch protection or a ruleset, require Linux/Windows safety checks, restrict direct pushes and review workflow changes. Restrict production secrets to the production environment and main. For unattended routine releases do not configure required deployment reviewers; restrict access to the main branch and production credentials instead. Revoke legacy Fly credentials that bypass this path after verifying replacement credentials. Do not rotate credentials mid-incident.
- This PR deliberately does not configure external services, change memory/VM size, or modify the live Fly app.

## Incident response
1. Freeze production releases. Record active workflows, machine state, image, machine ID, volume ID, latest lifecycle events and request IDs. Inspect only.
2. Check existing volume and backup metadata. A timeout does not establish data loss; do not destroy the original.
3. If a normal machine start is necessary, use a single reviewed operation after confirming the prior operation is finished, the machine is stopped and there is no active lease. No repeated metadata operations. Escalate a wedged machine to Fly support.
4. If the host is unrecoverable, attempt an independent volume fork or snapshot restoration after documenting the recovery point. Keep original data. Do not activate a second Discord worker until the original is fenced; token rotation is a last-resort controlled cutover, not an automatic recovery.
5. Verify SQLite integrity, expected schema and actual guild records before allowing writes. Verify coin ledger, raid signups and character counts. Observe process stability and Discord interaction; record deployed version. No further feature deployment during incident.

## Backups
- The existing Fly snapshot guard stays in place. Snapshot metadata is not proof of database integrity.
- scripts/sqlite_backup.py creates transaction-consistent copies of each SQLite DB (including committed WAL data), verifies integrity, records SHA-256 hashes, and publishes the completed directory atomically. It does not provide a cross-DB atomic snapshot. Do not copy live SQLite files with cp.
- Run on a trusted host with live source access and private independent destination; package and encrypt before transmission. Do not upload raw guild databases to GitHub Actions artifacts or logs.
- Proposed production policy: every 15 minutes, encrypted independent storage; daily integrity checks and weekly restoration drill; daily backups retained 30 days. Requires an independently provisioned encrypted storage endpoint, scoped credentials, monitoring and a tested backup transfer. The utility alone is not a scheduled or off-site backup system.
- Verify original data with a harmless read-only check; never restore over the live volume.

## Target architecture
Phase 1: controlled release, fail-closed storage boot guard, independent encrypted backups, uptime alerts, staging with isolated Discord token and synthetic data.
Phase 2: inventory all persistent DBs and transaction boundaries. Migrate SQLite schemas and writes to separately hosted managed PostgreSQL in staged increments with reconciliation, shadow reads and rollback. No production migration until verified on staging.
Phase 3: active/passive application workers on distinct hosts; external database-backed leader lease with fencing and idempotency for coin/raid mutations; no two active Discord workers. Test failover and loss of lease. Target RPO/RTO 15 minutes, not guarantees.


Incident 2026-12-09: application code restored to 8 December commit `cf77a0f3efc082cd2806dd7066454f9c9b875c20` (including the distinct CompanionRankExport cog name). The production startup guard is removed with the other 9 December runtime changes. Retain the release latch #195; do not retry production while machine replacement is unresolved. The CLI retried machine update requests despite the single workflow; investigate a truly single-request recovery mechanism before attempting another release. No data rollback or volume mutation is authorized by this source rollback.


2026-12-15: read-only inspection confirmed the running image is built from c9d595bf4ab8ae23cb739805f86818b4436c889e. PR #197 reconciled main to this application revision; the incident latch remains open. The inspection must derive the snapshot volume from the current /data mount, not a historical ID. Verify current backups before releasing. Keep independent backup and staging acceptance outstanding.


## Controlled first release after recovery
Once the incident is verified recovered, the owner may choose a supervised single-machine production trial rather than making a separate staging installation a prerequisite. This accepts a possible bot outage if Fly fails again. Set HYPED_AUTO_DEPLOY_ENABLED=false before closing #195; verify the current bot can answer a harmless Discord interaction and reads the existing guild records, confirm no active release and current snapshots, then explicitly close the old incident latch and enable production. Use the central manual workflow, main, deploy, exact main SHA. The new controller preserves the entire existing config except the unique run-specific image tag and issues one version-checked update under a finite lease; the existing snapshot, serialization and verification checks still apply. On an ambiguous response leave the new latch open and never retry. Even on successful manual infrastructure verification the new latch remains open until the operator confirms Discord and guild data. Only then close that latch and enable automatic releases. Independent backup, staging, and failover remain worthwhile follow-up work, not an assertion of zero risk. No direct terminal deploy or recovery bypass.
