# Authentik: one login for the cluster's apps

Authentik at `https://auth.${DOMAIN}` (LAN only, internal Gateway) holds the users. Apps
log in against it with OIDC and create the user on first login; Authentik groups decide
who may use an app and with what role. It works with the internet down: the hostname is
on the home gateway's DNS (external-dns-unifi), the database is local, and nothing in a
login leaves the house.

| Piece | Where |
|---|---|
| Server and worker | `helmrelease.yaml` (Docker Hub `authentik/server`) |
| Database | `database.yaml`, a CloudNativePG `Cluster`; the operator makes `authentik-db-app`. Authentik connects over TLS and verifies the certificate against the operator's CA (`authentik-db-ca`) |
| Groups, applications, who may use them | `blueprints.yaml`, applied by the worker |
| Users, passwords, MFA | Authentik itself, not git (this repo is public) |
| Secret key, akadmin bootstrap, client secrets | `secrets.sops.yaml` |

## Groups

| Group | Gets |
|---|---|
| `admins` | Authentik superuser, Grafana server admin, the Longhorn UI, the code-servers |
| `household` | Grafana Viewer |
| `hermes-owners` | Owner access to the main Hermes instance only |
| `hermes-uri-owners` | Owner access to the isolated Hermes URI instance only |

A user in none of these groups cannot open any app. Add a person in the Authentik admin UI
(Directory > Users), then add them to a group.

`admins` also retains admission to both Hermes instances. Membership in either
Hermes owner group grants no Authentik superuser or household app role, and does
not admit the user to the other Hermes instance. Native Hermes provides owner
control within the admitted instance, not separate parent/restricted-user roles.
Keep actual accounts and group memberships outside Git.

## Apps using it

| App | How | Client secret also in |
|---|---|---|
| Grafana | Its own OIDC login (`auth.generic_oauth` in `monitoring/grafana/helmrelease.yaml`); role from the `groups` claim on every login. The local `admin` login stays as the way in when Authentik is down. | `monitoring/grafana/oidc.sops.yaml` |
| Longhorn UI | No login of its own: an Envoy `SecurityPolicy` (`core/longhorn/securitypolicy.yaml`) logs in before the route. | `core/longhorn/oidc.sops.yaml` |
| Home Assistant and ESPHome code-servers | The same, one client for both hosts (`house/code-servers-securitypolicy.yaml`); admins only. | `house/code-servers-oidc.sops.yaml` |
| Main Hermes native clients | Public PKCE client `hermes`; `hermes-owners` or `admins`; callback `https://hermes.${DOMAIN}/auth/callback` | No client secret |
| Hermes URI native clients | Separate public PKCE client `hermes-uri`; `hermes-uri-owners` or `admins`; callback `https://hermes-uri.${DOMAIN}/auth/callback`. Its isolated gateway is staged separately. | No client secret |

Both Hermes clients use the private identity listener on port 4443. Identity
registration alone creates neither a running gateway nor its DNS record. The
gateway's internal HTTPRoute creates its LAN DNS record through external-dns;
register the callback here before enabling that route and listener.

### Setting up native Hermes access

After the relevant gateway has passed deployment and admission checks:

1. Create or select the local account in Directory > Users. Add it to the desired
   instance's owner group. Add a trusted operator to both groups if both instances
   are needed; existing `admins` already has access to both. No users are created
   by the blueprint.
2. On the LAN or existing private VPN, open Hermes iOS and choose Connect to a
   Self-Hosted Server. Enter the instance's HTTPS hostname without `:9120` and
   complete browser sign-in through this Authentik installation.
3. Verify the instance name and a persisted conversation; repeat for the other
   connection if needed. Check that an account in only one owner group is refused
   admission to the other instance, and that unrelated accounts are refused both.

The hostnames are `https://hermes.${DOMAIN}` and
`https://hermes-uri.${DOMAIN}`. They remain LAN/private-VPN routes; no public
tunnel is required. Provider credentials belong on the server, not in the app.
Configure personalities and conversations through the admitted instance; keeping
accounts, prompts, provider settings and private content out of this public repo
remains a separate responsibility from configuring group admission.

The internal Gateway also serves an identity-only HTTPS listener on port 4443.
Only routes from namespaces labelled `home-ops.andrewmccall.com/identity-routes`
may attach; Authentik is the sole namespace with that label. Its route attaches
to both the normal HTTPS listener and this one. Authentik derives OIDC issuer and
endpoint URLs from the request host, including its port, so clients using the
identity listener must consistently configure that issuer. Existing OIDC apps
continue using their existing port-443 issuers.

### Adding an app

1. Generate a client secret and add it to `secrets.sops.yaml` and to a Secret beside the
   app (`scripts/sops-set-secret.py`). Restart the Authentik worker afterwards: it reads
   the secrets as environment variables at start.
2. Add an `oauth2provider`, an `application` and a `policybinding` per allowed group to
   `blueprints.yaml`, copying an existing entry. The redirect URI must match exactly.
3. Point the app at the issuer `https://auth.${DOMAIN}/application/o/<slug>/`. An app with
   no login of its own gets a `SecurityPolicy` with `oidc` targeting its HTTPRoute
   (redirect `https://<host>/oauth2/callback`); Envoy then needs a secret with key
   `client-secret` in the route's namespace.
4. After the first deploy, restart the Authentik worker (step 1), then check the policy:
   `kubectl get securitypolicy -A`. If it reports "failed fetching openid-configuration
   ... 404", Envoy looked the application up before the blueprint created it and keeps
   that result: `kubectl -n networking rollout restart deploy/envoy-gateway`.

On a new install the blueprint can fail its first run, before Authentik's default flows
exist; the worker retries it. `kubectl -n authentik exec deploy/authentik-worker -- ak
apply_blueprint mounted/cm-authentik-blueprints/blueprints.yaml` applies it at once.
Blueprints are applied, not owned: removing an entry leaves the object in Authentik, so
delete it in the UI too.

## The akadmin account

The bootstrap admin `akadmin` exists from the first start; its password is in
`secrets.sops.yaml`:

```bash
kubectl -n authentik get secret authentik-secrets -o jsonpath='{.data.AUTHENTIK_BOOTSTRAP_PASSWORD}' | base64 -d | pbcopy
```

Use it to create your own user in `admins`, then deactivate `akadmin`. The bootstrap
values apply only to an empty database; changing them later does nothing.

## If Authentik is down

Grafana still takes its local `admin` login. The Longhorn UI returns an error until
Authentik is back; `kubectl -n longhorn port-forward svc/longhorn-frontend 8080:80`
reaches it directly.

## The secret key

`AUTHENTIK_SECRET_KEY` signs Authentik's session cookies, and is also a master API
token: sent as a bearer token it is accepted as the embedded outpost's account with
access to every object. Keep it secret like an admin password. It does not derive user
IDs (the OIDC `sub` hashes the user's ID with the install ID, which is in the database)
and encrypts nothing stored, so changing it only logs everyone out of Authentik once.
To change it, set a new value (`openssl rand 60 | base64`) in `secrets.sops.yaml`, push,
and restart `authentik-server` and `authentik-worker` together. Last changed 2026-12-07.
