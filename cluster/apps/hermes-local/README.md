# Local Hermes evaluation

This directory is deliberately absent from `../kustomization.yaml`. It contains
no workload, account, credentials, model download or route. Evaluation does not
activate an assistant. The existing `../hermes` instance is independent.

## First gate: local inference

Before introducing a backend, an operator must approve the model artifact,
license, immutable revision and checksum, inference runtime image digest,
resource budget and benchmark window. Download model data separately; never
give the inference pod download credentials or runtime internet access. Do not
use a consumer subscription or configure cloud fallback.

Inspect the actual host CPU, accelerators, available memory and existing workload
requests before reserving resources. Kubernetes allocatable memory is not free
memory. On this cluster node-exporter/Prometheus provides live memory figures;
the Metrics API is not installed. Check sustained memory and CPU pressure while
benchmarking, and abort before household workloads are affected.

An evaluation server needs a single inference slot, a local preloaded model,
resource and time limits, a default-deny network policy and operator-only
localhost access. Do not expose its built-in web UI. Monitor resource use outside
the model process. A failed or slow benchmark is a reason to stop, rather than
reduce isolation or silently select a cloud provider.

`scripts/verify-hermes-local-model.py` probes an already provisioned llama.cpp
server through a localhost port-forward. It does not start a server, download a
model, execute tool calls, enable accounts or alter the cluster. On macOS/Linux:

```sh
# Choose an administrator-private directory outside every Git checkout.
mkdir -m 700 /absolute/private/evaluation
python3 scripts/verify-hermes-local-model.py \
  --endpoint http://127.0.0.1:18080 \
  --model approved-local-model \
  --report-directory /absolute/private/evaluation
```

The server must expose `/props`, `/v1/models` and `/v1/chat/completions`. The
exact model alias must be its only advertised model. The probe requires 65,536
allocated context tokens and one slot. It rejects redirects and ignores proxy
settings. Requests run sequentially, with at most 128 output tokens each, a
60-second socket timeout (maximum 120), and a 600-second wall deadline. The wall
deadline stops the client; the operator must also bound the server lifetime and
confirm that abandoned requests stop. A read timeout alone is not a server job
runtime limit.

The tool-schema probe requests a harmless arithmetic function as structured
data; nothing is executed. This checks schema compatibility, not reliable tool
use in a real workflow. The remaining synthetic cases cover teaching, privacy,
distress, capability boundaries and general-audience content. They are a small
smoke test, not a safety certification. Reports retain replies and timings for
human review, are created mode 0600 in an existing owned mode 0700 directory,
and are refused inside Git checkouts (including worktrees). Output contains only
fixed diagnostics. Do not upload reports to issues, CI, dashboards or PRs.

A successful exit means **technical probes passed**. Every report still records
`safety_review: required` and `activation_approved: false`. Review actual replies,
repeat adversarial evaluations, measure cold/warm latency and long-conversation
performance, and test internet loss and model failure before proceeding. The
probe checks advertised allocated context; it does not fill 64k tokens or prove
long-context quality, memory headroom, offline operation or network isolation.

## Runtime findings to verify before a backend increment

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
`AGENTS.md` before adding resources. Decisions about identity, audit storage,
retention, UI authorization and approved job types are still pending.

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

Subsequent increments must keep model and backend egress denied, mount no shared
data or credentials, provide an authenticated server-side action allowlist,
and verify direct bypass attempts. Do not activate while model suitability,
non-root startup, private logging/backup, authorization, safe jobs, retention or
safety review remains unresolved. Reuse Authentik and the internal Gateway only
after the narrow UI boundary is implemented and tested. Publish no external route.

## Checks

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
python3 scripts/verify-cluster.py
python3 scripts/verify-releases.py --base origin/main
```

Unit tests use a synthetic local HTTP server and require no model or cluster.
The cluster and Helm checks validate the existing active tree; this directory
has no deployable resources yet.
