# Hyped Ogre production operations

These instructions apply to all contributors and automated agents working on this repository, including parallel conversations.

- Parallel development, tests and pull requests are permitted. Production operations must be serialized.
- Use the central GitHub Actions workflow `.github/workflows/deploy-manual.yml` for all production deployments, inspections and recovery operations, with concurrency group `hyped-ogre-production-deploy`. Do not issue independent Fly.io deploy, restart, rollback, or other mutating commands from separate conversations or workflows. Any future restart or rollback operation must be integrated into that same locked workflow before use.
- Before requesting a production operation, check active workflow runs, machine state and existing data-volume attachment. Never interrupt a running operation. Deploy only tested latest `main`.
- If the machine is replacing or otherwise unhealthy, block normal deployment and repeated restart or rollback attempts. Use read-only inspection first; do not retry a failed recovery blindly. Escalate a persistently wedged machine to Fly.io support.
- Preserve the existing persistent `/data` volume and verify backups before any normal deployment. Do not destroy, clone, migrate or restore production resources without explicit approval and a documented data-preservation plan.
- Verify the intended running release, original volume attachment, machine health, and a harmless Discord interaction before reporting deployment success. Clearly distinguish a committed change from a successful production deployment.

During an active incident, prefer preserving a functioning bot over forcing a code update. Documentation-only changes should not trigger deployment.

## Standing approval for small updates

The owner authorises merging and releasing small, low-risk changes requested by the owner without a separate approval prompt. This covers scoped wording, layout, roster display, documentation, tests and isolated reversible fixes with a clear impact. Judge risk by the effect of the whole change. Do not split larger work to qualify. For larger or uncertain changes, ask before merging. Changes to access, secrets, stored data or migrations, billing, release controls, infrastructure, automated messaging or pings require explicit approval. This standing approval does not authorise sending messages or publishing rosters.

Review the diff and wait for required checks. Preserve all branch protections, release gates and production checks below. Report the result and distinguish merged from deployed.

## Release policy

An approved main merge starts the central release immediately, never an independent deploy. A scheduled fallback or fresh manual dispatch may also release the selected latest main. Full Linux PR checks precede merge; the production workflow retests the exact main with offline Linux checks, builds the real release image and verifies the application. Windows checks are on-demand. A manual SHA pin is optional. Automatic release additionally requires a one-time HYPED_AUTO_DEPLOY_ENABLED=true setting. Never bypass the durable open release latch. Routine releases have no raid-night time restriction; all other production gates remain mandatory. Close the release gate during incidents. No automatic recovery mutations are allowed; use read-only inspection and a reviewed recovery plan.
