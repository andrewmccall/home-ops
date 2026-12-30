# Isolated Hermes staging

This directory is deliberately absent from `../kustomization.yaml`.
`backend/` stages a separate API backend at zero replicas, with no network
allowances, Service, account, credentials or route. Evaluation does not activate
an assistant. The existing `../hermes` instance is independent.

The next increment's [trusted provider adapter](provider/README.md) has code and
offline verification only. It keeps model credentials, request limits and model
audit outside the native owner's container; its deployment and protected backup
storage are not yet implemented. [DESIGN.md](DESIGN.md) records that architecture.

## Staged API backend

This is a diagnostic baseline, not the final native-client deployment. Native
owner access requires a separate trusted provider adapter: the native agent must
not hold the real provider key or control the independent audit and request limits.
Do not configure these baseline credentials for native-client activation.

The backend pins Anthropic directly and one model, with no fallback provider.
There is no local inference workload or consumer sign-in. Provide a new API key
scoped to a **dedicated non-default Anthropic workspace**, together with a separate
random API-server bearer key. Never reuse another instance's credential.

Anthropic's [workspace limits](https://platform.claude.com/docs/en/manage-claude/workspaces#workspace-limits)
provide a monthly billing ceiling. Set and verify that limit in the provider
console before enabling provider egress. An additional API key in an existing
workspace does not create an independent budget. Billing is in USD; agree the
provider ceiling separately from any allowance expressed in another currency,
including exchange-rate and tax headroom. Keep account IDs, allowances and billing
configuration private. Increases require the operator; there is no automatic
spending increase based on activity. No billing limit is claimed to be configured
by these manifests.

Credentials for this instance stay out of Git, including encrypted manifests.
After the isolated namespace and deny policy have been prepared through the
reviewed deployment procedure, run from a trusted operator terminal:

```sh
python3 scripts/configure-hermes-local-credentials.py
```

The helper prompts without echo, generates the separate API-server key and
creates `hermes-local/hermes-local-credentials` through Kubernetes stdin after
checking that the namespace has only its namespace-wide deny policy. Values
stay out of files, arguments and output. It refuses to overwrite an existing
Secret, and neither creates a namespace nor starts anything. Secure restoration
and rotation of this out-of-band Secret belong in the private operator runbook.
Allowing provider traffic, changing replicas and including the backend in Flux
belong to a reviewed activation change. Do not apply or scale this directory as
an activation shortcut.

## Access after activation

The intended operator client is the official Hermes Mobile app, using its
[self-hosted connection](https://hermesagent.com/docs/user-guide/mobile). It
connects to the native Webapp listener (default port 9120), rather than the
OpenAI-compatible API on 8642. A subsequent increment must expose that operator
listener over authenticated HTTPS through the existing internal Gateway, reachable
on the LAN and private VPN. This backend keeps it disabled until that access is
implemented and verified. With Webapp disabled, the native control listener stays
on loopback port 8643. When Webapp is enabled, the native control protocol moves
onto its gated listener instead; treating port 9120 as static UI assets alone
would expose privileged operations. Neither native listener is an end-user API.

Reuse Authentik's existing `admins` group to admit operators to a dedicated
self-hosted OIDC client. Hermes supports native public-client PKCE sign-in; test
the actual mobile-app sign-in and WebSocket session before activation. Avoid an
extra proxy login wall that the native client cannot traverse. Actual users and
group memberships stay in Authentik, outside Git. No additional identity service
or cloud hosting is required for this access path.

Native Hermes sign-in grants owner access to the instance's conversations,
memory, jobs and controls; it does not implement separate restricted user roles.
See [the upstream ownership model](https://hermesagent.com/docs/user-guide/features/webapp-auth#one-owner-per-hermes).
The selected product interface is the native app for every admitted user, with
owner control of this isolated instance. A separate chat frontend is not planned.
A dedicated Authentik owner group will admit users to this instance alongside
`admins`; it must not grant admission to other instances or household services.
Group admission does not create different Hermes permission levels.

The provider key, spending and request limits, model policy and independent audit
copies must therefore be protected outside the native gateway container. Owner
access cannot be presented as a restricted chat or task-type authorization boundary.
Allowance and capability increases require a trusted operator. These controls and
grants are not implemented by this inactive baseline. Push notification pairing
and its connector plugin are outside this increment.

For a trusted Kubernetes operator, retain the existing Hermes terminal-chat
workflow once the new Deployment is active:

```sh
kubectl -n hermes-local exec -it deployment/hermes-local -c hermes -- hermes chat
```

This instance has its own conversations, workspace, credential and billing limit.
No user, Authentik grant, browser route or messaging integration is provisioned
by this inactive backend increment.

## Runtime isolation

An ordinary Deployment owns this one foreground gateway and its restart/health
checks. The image's s6/root bootstrap is bypassed, so both init and application
run as UID/GID 10000 with a read-only root filesystem, no capabilities, no token
and no host mounts. A small PID-1 launcher forwards shutdown and reaps adopted
children; the gateway runs as its child. The runtime PVC uses the existing
retained, local-only `longhorn-hdd` class. It is separate from every other
instance and is **not** an independent audit backup.

Bootstrap creates the workspace and private log directory, resets runtime
configuration to an empty operator-owned base and seals the policy in a
read-only mount. Conversation state is preserved. Imported credential files or
profiles make bootstrap fail. Hermes's own auth cache uses its supported
symlink target in a separate memory-backed emptyDir, reset on pod initialization;
cached keys stay off the persistent conversation volume. Tool discovery runs before building the global
deny list: the pinned image adds an A2A toolset during platform discovery.
Every registered platform gets an explicit empty tool list, and every discovered
toolset is globally denied. Startup independently verifies both the per-platform
resolution and the broadest tool selection. A missing deny entry stops startup.
Plugins, MCP and external memory are disabled. This
increment offers no jobs, coding tools or memory-management interface.

Hermes requires a native control API in addition to its OpenAI-compatible API.
The former is pinned to **127.0.0.1:8643** and must never be routed or forwarded.
Port 8642 is the operator API; it has privileged session/job operations and must
not be given directly to an end-user frontend. The native-client deployment must disable this raw API and expose only the
OIDC-authenticated native listener. The namespace denies all ingress and egress,
including DNS and the provider, so this stage cannot make model calls.

Both the namespace and pod opt out of Vector with `vector.dev/exclude: 'true'`,
which the source [supports by default](https://vector.dev/docs/reference/configuration/sources/kubernetes_logs/#pod-exclusion).
The launcher redirects stdout/stderr to private runtime storage before importing
the gateway. Verify the exclusion live before handling private content. Process
logs currently remain on the runtime volume; log retention, rotation and protected
archive handling must be implemented before activation.

## Conversation cleanup

Conversation history stays on the dedicated runtime volume. Managed configuration
enables Hermes's native cleanup of ended conversations inactive for 90 days, with
a 24-hour minimum interval between sweeps. Active conversations and pinned sessions
are preserved under the upstream pruning rules. Archived conversations are eligible
for automatic cleanup too: archiving is not a durable keep flag. Compression
lineages are treated together; a recent continuation preserves its older segments.
This is an inactivity policy, not a maximum age for every stored message.

The gateway runs maintenance on its housekeeping timer; CLI/cron startup paths
also consult the same managed settings. Eligible transcript files and session
media are handled by Hermes's own pruning cleanup. Optional SQLite compaction is
limited to once per 30 days and depends on free pages and other database holders.
This does not establish a deletion policy for process logs, job outputs, exports
or backups. Those copies require their own verified cleanup before activation.
Project workspace files remain independent of conversation retention.

## Offline runtime check

With the reviewed image already present in Docker:

```sh
python3 scripts/verify-hermes-local-runtime.py
```

This uses the exact manifest image, `--network none`, synthetic credentials and
disposable Docker volumes. A fixture helper prepares volume ownership to emulate
kubelet's fsGroup; the actual init and gateway containers both run non-root with
the manifest's restrictions. It checks startup, tool denial, listeners, bearer
authentication, SQLite integrity after shutdown, reinitialization and an empty
persisted session across restart, and absence of gateway output in container logs.
The pinned upstream gateway deliberately exits 1 on SIGTERM; the check requires
its completed teardown marker and a consistent database as well as that exit code.
It makes no model calls or downloads. Failure diagnostics
contain only synthetic test activity and remain in a private temporary directory
outside Git. The test cleans up its containers and volumes.

The check also executes the pinned gateway's native maintenance routine against
synthetic conversation rows. It verifies expired message deletion, preservation
of active/recent/pinned conversations and live compression lineages, and retention
of independent project files. Old archived conversations are deleted too.

An optional native-app admission evaluation uses a disposable configuration and
a synthetic loopback-only OIDC issuer, still with Docker networking disabled:

```sh
python3 scripts/verify-hermes-local-runtime.py --operator-auth
```

This leaves the deployment configuration unchanged. It exercises the actual
Webapp listener, brokered native-client PKCE login, OIDC claim verification and
a ticket-authenticated native WebSocket, independently of the raw API bearer key.
Missing/unissued credentials and invalid token claims are refused, and an already
redeemed authorization code cannot be reused. It does not configure Authentik,
grant users access or publish a route.
The real mobile sign-in flow, group admission, HTTPS reverse proxy, WebSocket
session and exclusion of private route activity from shared telemetry still need
end-to-end verification before operator access is activated.

This check does not prove a paid model response, complete conversation/routine
persistence, Kubernetes network enforcement, spending limits, native-client
admission, safety or backup/restore. It runs the Docker host's architecture;
an activation check must also cover the target cluster's architecture. Those
remain activation gates.

## Upstream runtime references

The current repository pins Hermes v1.0.8. Its upstream tag resolves to
`a6a705983d77be85fa50121eb5f7768f4f6c321d`:

- [Quickstart](https://github.com/NousResearch/hermes-agent/blob/a6a705983d77be85fa50121eb5f7768f4f6c321d/apps/docs/content/en/getting-started/quickstart.mdx)
  requires at least 64,000 context tokens and recommends 65,536 for llama.cpp.
- The [Docker entrypoint](https://github.com/NousResearch/hermes-agent/blob/a6a705983d77be85fa50121eb5f7768f4f6c321d/docker/entrypoint-dispatch.sh)
  starts s6 when it owns PID 1. Bootstrap, filesystem writes and non-root startup
  need an exact-image test. Do not copy a root bootstrap and assume that dropping
  the eventual service user meets a non-root pod requirement.
- The image declares a separate [dashboard service](https://github.com/NousResearch/hermes-agent/blob/a6a705983d77be85fa50121eb5f7768f4f6c321d/docker/s6-rc.d/dashboard/run).
  It is opt-in, but listeners and supervised services must be inspected in the
  final image. The raw API and dashboard are operator surfaces.
- [Platform tool selection](https://github.com/NousResearch/hermes-agent/blob/a6a705983d77be85fa50121eb5f7768f4f6c321d/tools/toolsets.py)
  distinguishes an explicit empty list from a missing setting. Cron has its own
  [resolver](https://github.com/NousResearch/hermes-agent/blob/a6a705983d77be85fa50121eb5f7768f4f6c321d/cron/scheduler.py),
  including per-job settings. Test API, CLI, cron and subagent invocation paths;
  a single platform setting is not proof of a global capability boundary.

## Privacy and activation gates

Read the networking, identity, storage and monitoring guides named in root
`AGENTS.md` before adding resources. Native-client identity, external provider controls, audit-copy protection,
log/export/backup retention and job behavior are still pending.

Vector currently collects container stdout/stderr into shared Loki. A private
instance requires a verified collection exclusion before it emits content,
private operational logs and an independent audit archive. Merely removing a
dashboard does not restrict datasource access. Keep content out of metrics,
traces, events, labels, notifications and public configuration too.

The default `longhorn` class joins off-site recurring backups. Existing
`longhorn-hdd` is local-only and retained, but selecting a disk/class alone does
not create an independently protected archive or encryption. Scratch classes
are unsuitable for durable audit data. Verify actual volume recurring-job
labels after provisioning. Consistent SQLite online backups, archive validation,
restore testing and retention across all copies remain separate activation
requirements; snapshotting a live file is not the backup procedure.

Subsequent increments must restrict agent egress to the trusted provider adapter
and identity path, mount no shared data or provider credentials, and verify direct
bypass attempts. The adapter must enforce its fixed provider/model, text-only
requests, concurrency, request limits and independent audit storage. Native owner
controls remain owner controls; model tool denial does not restrict an owner
using the gateway administration surface. Do not activate while model suitability,
non-root startup, private logging/backup, OIDC admission, job behavior, retention
or safety review remains unresolved. Reuse Authentik and the internal Gateway
after the actual native sign-in and network boundaries are tested. Publish no
external route.

## Checks

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
python3 scripts/verify-cluster.py
python3 scripts/verify-releases.py --base origin/main
```

Unit tests use synthetic state and `kubectl kustomize`;
they require no model or live cluster. The cluster check also renders the inactive
backend. The Helm check validates the active tree; this directory adds no HelmRelease.
