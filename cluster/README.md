## :construction: Installation

Create namespace
```bash
kubectl create namespace flux-system
```

Add the SOPS private key ([Secrets (SOPS)](#secrets-sops))
```bash
kubectl -n flux-system create secret generic sops-age \
  --from-file=pq.agekey="$HOME/Library/Application Support/sops/age/keys.txt"
```

Generate a key (ECDSA P-384, like the one in use)
```
flux create secret git flux-cluster \
    --url=ssh://git@github.com/andrewmccall/home-ops \
    --ssh-key-algorithm=ecdsa --ssh-ecdsa-curve=p384
  ```

Put the key as a read-only deploy key in GitHub. Flux only reads this repository.

Install Flux
```bash

flux bootstrap git \
  --url=ssh://git@github.com/andrewmccall/home-ops.git \
  --branch=main \
  --private-key-file=../key \
  --path=cluster/flux-system/ \
  --cluster-domain=cluster.andrewmccall.com
```

Enable k3s upgrades (if not already done by ansible)
`
kubectl label node --all k3s-upgrade=true
```

The CloudNativePG operator is a Flux HelmRelease in `core/cloudnative-pg/`; no manual
install is needed. Its README has the runbook for adopting a hand-installed operator.

## Secrets (SOPS)

Secrets in git (`*.sops.yaml`, `*.enc.yaml`, here and in the survival repo) are
encrypted with SOPS to one **post-quantum age key** (ML-KEM-768 + X25519, age 1.3+;
`.sops.yaml` holds its `age1pq1…` recipient). The repository is public, so a classic
key would let anyone who copies the files today decrypt them once quantum attacks are
practical.

- **Where the private key lives:** `~/Library/Application Support/sops/age/keys.txt`
  (sops's default path on macOS) and the `flux-system/sops-age` Secret, entry
  `pq.agekey`. Keep a copy in the password manager: without it nothing in git can be
  decrypted or rebuilt. The Secret is not in git; kustomize-controller loads every
  `*.agekey` entry in it.
- **Tools:** sops 3.12+ and age 1.3+ (`brew upgrade sops age`); Flux 2.9+ decrypts
  post-quantum age. A file cannot be encrypted to both a post-quantum and a classic
  recipient.
- **Editing:** `sops <file>`, or `scripts/sops-set-secret.py`, which takes the key from
  the cluster.

### Rotating the key

1. `age-keygen -o new.txt`, then add it to the cluster as another entry:
   `kubectl -n flux-system patch secret sops-age --type=merge -p "{\"data\":{\"pq2.agekey\":\"$(base64 < new.txt | tr -d '\n')\"}}"`.
2. Set the new recipient in `.sops.yaml` (both repos) and re-encrypt each file with a
   fresh data key: `sops rotate -i --add-age <new> --rm-age <old> <file>`.
3. Push, check every Kustomization is Ready, then delete the old Secret entry.

Re-encrypting does not take old ciphertext out of git history. If a key may be
exposed, also replace the secret values themselves at their providers.

## Secrets in etcd

k3s encrypts Secrets in etcd (`secrets-encryption` in `/etc/rancher/k3s/config.yaml`,
provider `secretbox`). `sudo k3s secrets-encrypt status` on vecna shows the state.

The key is in `/var/lib/rancher/k3s/server/cred/encryption-config.json` on vecna. k3s
also stores it in etcd, encrypted with the server token
(`/var/lib/rancher/k3s/server/token`), so restoring an etcd snapshot onto a new disk
needs that token. Keep a copy of the token next to the SOPS key. A CA rotation
changes only the token's `K10…` prefix, not the secret after the last colon.

## Cluster CA

k3s's certificate authorities are ECDSA P-384 and its service-account signing key is
RSA-4096, replaced on 2026-12-07 with `k3s certificate rotate-ca` (k3s docs, "Rotating
Self-Signed CA Certificates"). `scripts/k3s-rotate-ca-p384.sh` generated them. It is
the k3s project's `rotate-default-ca-certs.sh` with three changes: P-384 and SHA-384,
a 4096-bit service-account key, and the cross-signed root listed before the
self-signed one in each bundle. With upstream's order an OpenSSL client that holds
only the old root fails to verify the API server. Leaf certificates stay P-256; k3s
offers no other.

**Step 2 is not done.** The old P-256 roots and the old RSA-2048 service-account key
are still trusted, so running pods and existing kubeconfigs kept working. To drop them:

1. Restart every pod, and copy the new `/etc/rancher/k3s/k3s.yaml` from vecna into
   `~/.kube/config`. Anything still holding only the old root or an old token breaks
   at the next step.
2. In `/var/lib/rancher/k3s/server/rotate-ca/tls` on vecna, cut each `*-ca.crt` down
   to `<name>-ca.pem` followed by `<name>-root-ssigned.pem`, and `service.key` down to
   its first key. Run `k3s certificate rotate-ca --path=/var/lib/rancher/k3s/server/rotate-ca`
   and restart k3s.
3. Delete `/var/lib/rancher/k3s/server/backup-before-ca-rotation-20261207` (the old CA
   keys) and this list.

## Updates and maintenance windows

Renovate opens and automerges dependency PRs; Flux applies a merge within minutes.
All times are Europe/London.

| What | When it lands | Why |
|---|---|---|
| Most updates (Helm charts, GitHub releases, Ansible collections, most Docker Hub images) | Nightly, 00:00-06:00, once the release is **7 days old** | The cooldown gives a compromised release time to be caught and pulled. No PR exists before then; the Renovate Dashboard issue lists what is waiting. |
| Images Renovate cannot date (see below) | **Sunday 00:00-06:00** (Saturday night), any age | No release date means no cooldown, so they are batched where Sunday shows any breakage before the k3s upgrade. |
| k3s patch releases | **Monday 01:00-04:00** (Sunday night), only if the cluster is healthy | A day after the image batch. The upgrade job first checks that nodes, every Flux Kustomization and HelmRelease are Ready and no warning or critical alert is firing (house device alerts and alerts labelled `blocks_upgrade: "false"`, such as Wi-Fi, aside), and otherwise does nothing. |
| k3s minor releases (e.g. 1.37 to 1.38) | When a person merges the PR | Check that Calico supports the new Kubernetes minor first (`ansible/roles/calico/defaults/main.yml`). Then it lands in the next Monday window. |
| Our own images and charts, Minecraft Bedrock | Bedrock at any time, ours nightly, no cooldown | We publish ours. Bedrock clients update themselves and cannot join an older server. |
| Longhorn and CloudNativePG minors, any major | When a person merges the PR | Each needs its own care; see the comments in `renovate.json5`. |
| Longhorn patches | Nightly as above, except the nights of the 6th and 7th | An upgrade detaches every volume for a moment and replaces the pods using them; the Ashes world map build runs from 04:00 UTC on the 6th for about 20 h. |

Renovate gets release dates only from Docker Hub's tag API, and only for repositories
under its 1,000-tag anonymous paging limit. Home Assistant, ESPHome and code-server
(nightly dev builds put them over), Music Assistant, the UniFi webhook (ghcr.io only)
and agent-sandbox (registry.k8s.io) are undated, so they use the Sunday batch. When
adding an image, prefer the project's own Docker Hub repository; a ghcr.io-only image
goes in the Sunday list in `renovate.json5`.

The policy lives in the comments of `renovate.json5`, and the k3s window and health
check in `cluster/core/system-upgrade/server-plan.yaml`.

### Watching or holding a k3s upgrade

```bash
kubectl -n system-upgrade get plan k3s-server    # target version and status message
kubectl -n system-upgrade get jobs               # one job per attempt
kubectl -n system-upgrade logs job/<name> -c prepare   # "NOT UPGRADING: ..." names the problem
```

The job and its events are gone 15 minutes after it ends. Loki keeps both:
`{namespace="system-upgrade", container="prepare"}` for the health check, and
`{namespace="system-upgrade", container="event-logger"}` for the pod's events
(FailedScheduling, image pulls, the deadline).

The health check reads live alerts, so a firing warning holds the upgrade until
it clears, and the job retries it until 04:00.

A failed job (`SystemUpgradePlanFailed` alerts) leaves the plan stuck: the node
stays in `status.applying`, so the controller ignores the window, never retries on
its own, and retries at once whenever it next re-syncs the plan (a controller
restart or a version bump), at any hour. Once you know why it failed, reset it so
it waits for the next Monday:

```bash
kubectl -n system-upgrade patch plan k3s-server --subresource=status --type=merge \
  -p '{"status":{"applying":null}}'
kubectl -n system-upgrade get plan k3s-server    # message: "current time is not within configured window"
```

Reset it before anything restarts the controller, such as a Renovate bump of
system-upgrade-controller. To skip a week on purpose, leave the Renovate PR unmerged; once it is
merged, set `version` in `server-plan.yaml` back to the running version
(`kubectl get nodes` shows it).

## Cluster DNS domain

This k3s cluster uses `cluster.andrewmccall.com`. CoreDNS's `kubernetes` zone and
the kubelet's pod DNS search suffixes use that domain. Kubernetes defaults to
`cluster.local` in many generators; it is incorrect for this cluster.

Always pass `--cluster-domain=cluster.andrewmccall.com` to `flux bootstrap` or
`flux install --export` when regenerating Flux components. Keep the Kustomize
patches in `flux-system/flux-system/kustomization.yaml` aligned with the generated
arguments. They change the event and source artifact addresses without editing
`gotk-components.yaml`. A further patch raises the generated `flux-system`
GitRepository interval from 1m to 30m, because GitHub webhooks trigger fetches
([polling intervals](core/flux-system/webhook/README.md#polling-intervals)). Each
patch tests the original value first so generator changes fail visibly instead of
overwriting a different flag.

Run this after changing manifests:

```sh
python3 scripts/verify-cluster.py
```

The check renders all Flux entry points and rejects `cluster.local`, including
new manifests. It also checks the actual controller addresses. The GitHub workflow
`Validate cluster manifests` runs the same command for PRs and pushes to main.
Application configurations should use `service.namespace.svc` for in-cluster DNS
when a full absolute DNS name is unnecessary.

Pods search only the cluster suffixes, not the LAN's DHCP search domain
(`andrewmccall.com`, set in UniFi). k3s gives pods `/etc/rancher/k3s/resolv.conf`
(`k3s_pod_resolv_conf`, written by `ansible/cluster/k3s.yaml`): the host's nameservers
with no search line. Cloudflare answers "no records" for names that do not exist under
`andrewmccall.com`, and musl-based images (Home Assistant) stop at that answer, so with
the LAN domain in the search list `pypi.org` failed as `pypi.org.andrewmccall.com`.
Single-label LAN names such as `gond` still resolve from pods: the gateway answers them.
Rerun `ansible/cluster/k3s.yaml` if the LAN's nameservers change; pods created after that
get the new file.

The root `flux-system/kustomization.yaml` includes the generated controller overlay
and a Flux `base` Kustomization. That Kustomization manages `cluster/base`, including
the app/controller dependency definitions and SOPS-encrypted cluster settings.
Keep this link when regenerating bootstrap manifests.

### Recover Flux from the wrong artifact hostname

On 2026-10-17 the running source-controller advertised
`source-controller.flux-system.svc.cluster.local.`. Flux could fetch Git, but other
controllers could not resolve its artifact URLs, so CRDs, core and apps stopped
reconciling. Correcting only an app Service URL cannot repair that failure.

After publishing the validated domain fix on main, repair the live address
arguments so Flux can recover without first needing its broken artifact URL.
The helper preserves all other arguments and tests the observed value before
patching, so a concurrent update causes a failure. Its default is a server dry run:

```sh
python3 scripts/repair-flux-domain.py
python3 scripts/repair-flux-domain.py --apply
kubectl -n flux-system rollout status deployment/source-controller --timeout=120s
kubectl -n flux-system rollout status deployment/kustomize-controller --timeout=120s
kubectl -n flux-system rollout status deployment/helm-controller --timeout=120s
flux reconcile source git flux-system -n flux-system
kubectl -n flux-system get gitrepositories,kustomizations
```

Do not reapply the whole generated Flux bundle just to repair DNS. Review any
controller version changes as a Flux upgrade. Before reconciling an upgrade, run
[`flux migrate`](https://fluxcd.io/flux/cmd/flux_migrate/) against the cluster to
migrate stored custom-resource versions. During this cutover, a stored notification
Provider `v1beta2` prevented the new CRD from applying until migration completed.
`flux migrate -f cluster --dry-run` checks whether the repository also needs API
version updates.

Recovering Flux resumes deployment of the current contents of main. For the Hermes
migration, first complete the credential and data-retention steps in the
[cutover guide](apps/hermes/README.md). Then reconcile the Flux, CRD, controller
and app Kustomizations in that guide's order.
