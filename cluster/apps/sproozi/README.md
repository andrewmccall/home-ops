# Sproozi

[Sproozi](https://github.com/andrewmccall/sproozi) runs coding agents in disposable
sandbox Pods and gives them access to outside services only through its gateway.
Hermes (`../hermes`) is the persistent assistant that asks it for runs.

Sproozi is an early preview. Its gateway can read Pods, Pod logs, events,
ServiceAccounts, Services and workload controllers in **every** namespace. It can
read Secrets in no namespace. A run sees only what its AgentPolicy grants. Installing it on vecna accepts that read
access (decided 2026-11-10).

## What is here

| File | Source |
| --- | --- |
| `install.yaml` | `install/install.yaml` from the v0.2.6 Kubernetes release archive, unchanged |
| `certificates.yaml` | `self-managed-ca/certificates.yaml` from the same archive, unchanged |
| `../../crds/sproozi/crds.yaml` | `crds.yaml` from the same archive, unchanged |
| `kustomization.yaml` | Patches for this cluster, described below |

The release creates the `sproozi-system` and `sproozi-agents` namespaces, the
controller, the shared gateway and a small certificate controller. That controller
creates the gateway's private CA, its TLS certificate and the
`sproozi-sandbox-trust` ConfigMap in `sproozi-agents`. Its Secrets are empty in
Git; the certificate controller fills them. Deleting this app deletes the CA.

Patches:

- The certificate's DNS name uses `cluster.andrewmccall.com`; the release names
  `cluster.local`, which this cluster does not use.
- `SPROOZI_ENABLED_CAPABILITIES` is `kubernetes.read,model.inference,github.pull_request`
  (the release also enables package installs and egress, which nothing here uses).
  The gateway refuses to start a capability without its credential. Model calls
  use the runs' own Claude token (Claude subscription, below); pull requests use
  `capability-proxy-github-app.sops.yaml` (`app-id`, `installation-id`,
  `private-key.pem` of the `sproozi-pr-agent` App (5699817), installed only on home-ops),
  set with `scripts/sops-set-secret.py`.
- The certificate also names `platform.claude.com`, which the gateway's workload mode
  inspects for Claude Code's sign-in routes (the long-lived token below never uses it).

Each patch tests the release's original value first, so a new release that changes
it fails to render instead of being silently overwritten.

## SRE workflows for Hermes

Hermes starts runs through the **task service** (`tasks.yaml`), an MCP server at
`https://sproozi-tasks.sproozi-system.svc:8443/mcp`. `tasks.json` maps each workflow
name to a fixed template and capabilities; Hermes supplies only the task text, so
it cannot choose an image, model, policy or credential.

| Workflow | Template / runtime | Model | Can do |
| --- | --- | --- | --- |
| `triage` | `sre-triage` / `claude-haiku` | `claude-haiku-5-5` | Read pods, logs, events, services, Deployments, ReplicaSets, StatefulSets; 15 min; 2 at once |
| `fix` | `sre-fix` / `claude-sonnet` | `claude-sonnet-5-5` | The same reads, plus one PR against `andrewmccall/home-ops` `main`; 45 min; 1 at once |

Both are in `sre.yaml`. Runs use the release's `sproozi-native` image (Claude Code,
git, gh, kubectl). Each runtime sets the gateway proxy and git identity, then runs
Sproozi's `claude-launch.py` from the run contract (Sproozi ADR 0054): one
`claude --print`, whose final answer becomes the run result (cut to 3,584 bytes and
marked truncated if longer); a Claude error fails the run with no result. A run
holds only its own Claude token; the gateway adds the GitHub App token to requests
it allows. Budgets cap tokens only; the Claude plan's usage limits are the ceiling.

Policy gaps to know when reading a triage: Sproozi's Kubernetes read covers only
the resources above, so triage cannot see Secrets, ConfigMaps, nodes, DaemonSets,
PVCs or Flux objects. Metrics and logs come from Grafana instead (below). Its namespace list has no wildcard; **add new namespaces to
both policies in `sre.yaml`** (at most 32).

### Claude subscription

The runs use a long-lived token from `claude setup-token` for Andrew's Claude plan,
not an API key. The gateway runs in workload mode (`model-gateway-auth`, generated in
`kustomization.yaml`) and holds no Anthropic key or token, so it forwards the run's
own credential and still inspects and counts every call. Runs count against the
plan's usage limits. Hermes is unaffected: it has its own API key and does not use
this gateway.

The token is the key `token` of the Secret `claude-sign-in` in `sproozi-agents`
(`claude-sign-in.sops.yaml`). Each runtime's `signIn` mounts it and sets it as
`CLAUDE_CODE_OAUTH_TOKEN`, so every run uses the same token. It does not refresh
and nothing writes it back; when it expires or is revoked, runs fail with
`SandboxExitNonZero` until it is replaced. A run can read its own token.

Create the token, or replace it (about once a year, or when a run fails like that).
Run `claude setup-token` on your own machine, sign in, and copy the token it prints.
Then paste it at the prompt (nothing is echoed or written to disk):

```sh
claude setup-token
python3 scripts/sops-set-secret.py --cluster-age-key \
    cluster/apps/sproozi/claude-sign-in.sops.yaml sproozi-agents claude-sign-in token
```

Commit and merge the change. Flux updates the Secret, but a Pod that already runs
keeps the old value; new runs get the new one.

Earlier the runs shared a refreshing login in the claim
`sproozi-login-claude-code-default`. Nothing uses it now. Sproozi never deletes it:
`kubectl delete pvc -n sproozi-agents sproozi-login-claude-code-default` removes it
by hand.

The task service's TLS certificate is signed by a private CA made for it whose
key was discarded; Hermes trusts `../hermes/sproozi-tasks-ca.crt`. Both use ECDSA
P-384 and last a year: the certificate expires on 2027-12-02, the CA a day later.
To replace it, make a new P-384 CA and certificate for
`sproozi-tasks.sproozi-system.svc` (and its `.svc.cluster.andrewmccall.com` name), store the certificate and key with
`scripts/sops-set-secret.py` in `task-tls.sops.yaml` (`tls.crt`, `tls.key`), and
replace the CA file. The bearer token is in `task-token.sops.yaml` and, as
`SPROOZI_TASK_TOKEN`, in Hermes's Secret; rotate both together.

## Prometheus and Loki

Both workflows may use Grafana's MCP server (`../monitoring/mcp-grafana`), registered
in the gateway as `grafana` and granted as `mcp.grafana`. The policies in `sre.yaml`
allow five read tools, each pinned to one datasource: `query_prometheus`,
`list_prometheus_metric_names` and `list_prometheus_label_values` on Prometheus,
`query_loki_logs` and `list_loki_label_values` on Loki (which also holds vecna's
journal). Budgets cap calls per run: 40 for triage, 60 for a fix.

The MCP server holds no credential. The gateway sends a Grafana service account token
with each call (`bearerTokenFile`, from the Secret `sproozi-mcp-grafana`), the server
forwards it, and Grafana allows that account only what a Viewer may do: no write tool
would work even if the policy allowed one. Runs never see the token. The server is
reached at `https://mcp-grafana.andrewmccall.com/mcp` on the internal Gateway, because
the gateway accepts only HTTPS with a publicly trusted certificate.

To make or replace the token:

1. In Grafana, as an admin: **Administration > Users and access > Service accounts >
   Add service account**, named `sproozi`, role **Viewer**.
2. **Add service account token**; copy it (Grafana shows it once).
3. From the repository root, store it without echo:

   ```sh
   python3 scripts/sops-set-secret.py --cluster-age-key cluster/apps/sproozi/mcp-grafana-token.sops.yaml sproozi-system sproozi-mcp-grafana token
   ```

   (`--cluster-age-key` is needed only when the file already exists.)
4. The gateway reads the token only at start:
   `kubectl -n sproozi-system rollout restart deploy/sproozi-gateway`.

Check it after a change: a triage run's report should quote metrics or log lines, and
`kubectl -n monitoring logs deploy/mcp-grafana` logs one line per tool call with the
`sproozi` identity. A `401` there means the token was revoked or expired.

## Upgrading

Download the new release's Kubernetes archive and `checksums.txt`, check the
archive, and replace the three vendored files. Read the release notes'
"Breaking changes" first. Before crossing a minor version, delete finished
AgentRuns and stop running ones while the old controller still runs.

```sh
VERSION=0.2.6
curl -fsSLO "https://github.com/andrewmccall/sproozi/releases/download/v$VERSION/sproozi_${VERSION}_kubernetes.tar.gz"
curl -fsSLO "https://github.com/andrewmccall/sproozi/releases/download/v$VERSION/checksums.txt"
grep "sproozi_${VERSION}_kubernetes.tar.gz" checksums.txt | shasum -a 256 -c -
```

## First check

The release's first check needs no model or GitHub credential. It starts a sandbox
that lists Sproozi's Pods through the gateway, then tries three things its
policy forbids. Run it from the extracted archive; its resources are not kept in Git:

```sh
kubectl apply -f sproozi-release/first-check/resources.yaml
kubectl create -f sproozi-release/first-check/agentrun.yaml
kubectl logs -n sproozi-agents -l sproozi.com/agentrun=first-check -c agent -f
kubectl wait agentrun/first-check -n sproozi-system --for=jsonpath='{.status.phase}'=Succeeded --timeout=300s
kubectl delete agentrun first-check -n sproozi-system
kubectl delete -f sproozi-release/first-check/resources.yaml
```

The log must show `PERMITTED: Pod read succeeded` and three `DENIED` lines.
`UNEXPECTED: ... reachable` means network policy is not enforced from Pod start.
