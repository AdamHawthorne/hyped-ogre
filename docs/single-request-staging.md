# Single-request deployment prototype

This is an offline-tested candidate for a future release controller, not an enabled deployment path. No production credentials, workflow changes, Fly resources, Discord interactions, or volume mutations are authorized by this PR.

The 9 December CLI issued repeated update requests after HTTP 408 and replacing/concurrent update responses. The prototype sends one POST to the existing staging Machine with its exact current version and lease, preserving the entire configuration except an immutable image digest. A timeout, redirect, non-success response or unreadable response is an ambiguous outcome: stop, inspect, do not retry. It deliberately rejects the live app. A successful HTTP response is not a health check.

Before any live use: provision an isolated staging app, volume and Discord token; verify actual API configuration and lease lifecycle, test successful updates and ambiguous failures, confirm the original volume, exact image, sustained machine health and Discord interaction. Integrate with the existing central locked workflow, snapshots and durable latch only after review. Do not close #195 or use the old flyctl production update path in the meantime.

API reference: https://docs.fly.io/machines/api/machines-resource
