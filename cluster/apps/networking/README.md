# Networking: routes, DNS, the public tunnel and routed pods

Public hostnames come in through one Cloudflare tunnel to the `external` Gateway
([cloudflared/README.md](cloudflared/README.md)); see "Making a service public" below.

Calico peers with the home gateway at `10.0.0.1`. It advertises pod blocks from
`10.42.0.0/16`, Service addresses from `10.43.0.0/16`, and external addresses from
`10.44.0.0/16`. BGP supplies unicast routes; it does not forward mDNS discovery.

## Routes, Gateways and DNS

Services are reached through two Envoy Gateways in this namespace (`envoy-gateway/`), by
HTTPRoutes (or GRPCRoutes) that sit next to each app, in this repo or another:

| Gateway | Reached from | DNS |
|---|---|---|
| `internal` | The LAN only | `external-dns-unifi`: a LAN record pointing at the Gateway |
| `external` | The LAN, and the internet through the public tunnel (`cloudflared/`) | Also `external-dns-cloudflare`: a proxied public record pointing at the tunnel |

Both listen on 443 with the `*.andrewmccall.com` certificate (`networking/ingress-tls`) and
redirect port 80 to HTTPS. A route attaches with:

```yaml
parentRefs:
  - name: internal          # or external
    namespace: networking
    sectionName: https
hostnames:
  - my-app.${DOMAIN}
```

DNS records follow the routes: add, change or delete a route and its records follow within
a minute. No tunnel or DNS setting needs editing.

**Key exchange.** Both Gateways prefer the hybrid post-quantum group `X25519MLKEM768`.
`external` accepts nothing else (the ClientTrafficPolicy in `envoy-gateway/gateway.yaml`):
its clients are the tunnel and LAN devices opening a public hostname, and when this was
set (December 2026) all of them already negotiated it. `internal` still falls back to
X25519 for older LAN clients. A client that lacks the group fails the handshake on
`external` only at home, and still works away from home through Cloudflare. macOS's
`/usr/bin/curl` is one such client; Homebrew's `curl` is not. To see who negotiates what,
and whether anything is being refused:

```promql
sum by (pod, envoy_ssl_curve) (increase(envoy_listener_ssl_curves[14d]))
sum by (pod) (increase(envoy_listener_ssl_connection_error[1d]))   # was 0 before the change
```

### Making a service public

Attaching a route to `external` publishes it on the internet. As a guard, `external` only
accepts routes from namespaces labelled for it, so both are needed:

1. The namespace carries `home-ops.andrewmccall.com/public-routes: "true"`. Labelled now:
   `house` (Home Assistant), `flux-system` (the GitHub webhook) and the game's namespaces
   (labelled in their own repository).
2. The route's `parentRefs` names the `external` Gateway.
3. The namespace may not open connections to the LAN, so a compromised public service
   cannot reach the devices at home: an egress NetworkPolicy allows `0.0.0.0/0` except
   `${HOME_CIDR}` (the LAN and any VLAN beside it, 10.0.0.0/16) and `${VPN_CIDR}`.
   Cluster services, internal routes and the internet stay reachable, because pod,
   Service and Gateway addresses are outside those ranges. A new VLAN must be carved
   from 10.0.0.0/16, or these rules will not cover it. Pods that must
   reach the LAN get their own policy: in `house`, `lan-devices` lets Home Assistant,
   Music Assistant and ESPHome through. `flux-system` also allows the API server on
   vecna (10.0.0.250:6443); the API is otherwise blocked too, as `kubernetes.default`
   leads to vecna's LAN address. The game's namespaces need the same rule in their own
   repository; until then they can reach the LAN.

Without the label the route is refused, and nothing is published:

```sh
kubectl -n <namespace> get httproute <name> -o jsonpath='{.status.parents[*].conditions[?(@.type=="Accepted")]}'
# "status":"False","reason":"NotAllowedByListeners" -> the namespace lacks the label
```

`GatewayRouteNotAccepted` alerts on any route a Gateway refuses. Before publishing,
decide how the service authenticates: anything on `external` faces the whole internet.

## NetworkPolicies: pods are reachable from the LAN

BGP routes pod addresses to the LAN, so a pod with no NetworkPolicy can be reached
directly from any LAN device, bypassing the Gateways. Every namespace this repo owns
carries a `default` policy (in its `networkpolicy.yaml`) that selects all pods and
admits only:

- the same namespace;
- `monitoring`, for Prometheus scrapes, where the namespace serves metrics;
- the Envoy proxies, where the namespace has routes on a Gateway:

```yaml
- namespaceSelector:
    matchLabels:
      kubernetes.io/metadata.name: networking
  podSelector:
    matchLabels:
      app.kubernetes.io/managed-by: envoy-gateway
      app.kubernetes.io/component: proxy
```

Anything else is an extra named policy beside `default` (policies add up): the Envoy
proxies accept all traffic, OTLP on the collector is open to every namespace, MQTT
admits `house` and `monitoring`, and Home Assistant and Music Assistant admit the LAN
(`${LAN_CIDR}`) for discovery and players. Traffic from the node is always allowed by
Calico, so kubelet probes, API-server webhook calls and `kubectl port-forward` need no
rule. A new namespace copies the `default` pattern; a new app needing LAN access gets
its own policy scoped to its pods. `kube-system` and `calico-system` have none. `games`
admits only Bedrock (TCP 19132, UDP 19133) from the LAN and the VPN (`${VPN_CIDR}`), and may not
reach either.

## Wi-Fi channels

Every access point radio is on a fixed channel, set by hand in the UniFi app, and
UniFi's nightly channel optimiser (Network, Settings, WiFi) is off. Keep this table in
step when a channel changes:

| AP | 2.4 GHz | 5 GHz | 6 GHz |
| --- | --- | --- | --- |
| Ground Floor (U7 Pro XGS, wired) | 6, 20 MHz | 48, 80 MHz | auto, 160 MHz |
| Garage (U6 Mesh, wired) | 11, 20 MHz | 36, 80 MHz | |
| Top Floor (U6 Mesh, wireless mesh off Ground Floor) | 11, 20 MHz | auto (follows Ground Floor) | |

- **2.4 GHz: channels 6 and 11 only, 20 MHz.** Zigbee2MQTT is on Zigbee channel 11
  (2405 MHz), inside Wi-Fi channel 1. In December 2026 the optimiser kept moving
  radios onto channel 1 and Zigbee link quality fell from about 160 to 138.
- **5 GHz: no radar (DFS) channels**, so 36-48 or 149-165, up to 80 MHz. On a DFS
  channel a radar detection switches the radio off for 30 minutes or more; the Garage
  was on 124 and dropped its clients that way. Top Floor's 5 GHz carries its mesh
  uplink, so it stays on auto and follows Ground Floor.
- **6 GHz may stay on auto**: it has no radar channels and no Zigbee.
- The 14 December 2026 scan found neighbours weak (-80 to -90 dBm), and the 149-165
  block 43% busy at the Garage, which is why it uses 36.

UniFi Poller (`monitoring/unpoller`) reports the live channels, and
`monitoring/alerts/network-rules.yaml` alerts on Wi-Fi over Zigbee
(`WifiOverlapsZigbee`), a radar channel (`WifiOnRadarChannel`) and an access point
offline; `ZigbeeLinkQualityDropped` (`house-rules.yaml`) catches the effect. They reach
Hermes and do not hold the k3s upgrade. No agent can change a channel: Hermes and
Sproozi recommend one, and you set it in the UniFi app.

## UniFi keys

A UniFi API key has its admin's rights, and the narrowest role that can change
anything is Full Management of the whole Network app (firewall, VPN and Wi-Fi
passwords included). So each key comes from an admin made for it:

| Admin | Role | Key | Held by | Secret |
| --- | --- | --- | --- | --- |
| `home-ops-readonly` | Network: View Only; nothing else | `unpoller` | UniFi Poller | `monitoring/unpoller-unifi` |
| `home-ops-network` | Network: Full Management; nothing else | `external-dns` | external-dns (LAN DNS records) and `scripts/configure-unifi-pod-routing.py` | `networking/external-dns-unifi-secret` |

To make an admin and its key:

1. Sign in to the gateway at `https://10.0.0.1` as the owner. In UniFi OS, open
   **Admins & Users** and create the admin: **Restrict to local access only**, a
   username and a password from your password manager, **Role: Custom** with
   **Network** set as in the table and every other application and UniFi OS setting
   *None*.
2. Sign out, and sign in at `https://10.0.0.1` as the new admin.
3. Open **Network**, then **Settings > Control Plane > Integrations**, and **Create API
   Key**, named after the service that will hold it. UniFi shows it only once.
4. Put it straight into the SOPS secret from the repository root; the script prompts
   without echo and never writes the key in plain text:

   ```sh
   python3 scripts/sops-set-secret.py cluster/apps/monitoring/unpoller/unifi-key.sops.yaml monitoring unpoller-unifi UNIFI_API_KEY
   # Replaces only that key in the existing Secret, so it must decrypt it first:
   python3 scripts/sops-set-secret.py --cluster-age-key cluster/apps/networking/external-dns/external-dns-unifi-secret.sops.yaml networking external-dns-unifi-secret UNIFI_API_KEY
   ```

If **Integrations** offers no key to a View Only admin, UniFi Poller can sign in with
that admin's username and password (`UP_UNIFI_DEFAULT_USER` and `UP_UNIFI_DEFAULT_PASS`
in place of `UP_UNIFI_DEFAULT_API_KEY`). Once a replaced key's service works
(`kubectl -n networking logs deploy/external-dns-unifi -c webhook`), delete the old
key under Integrations, signed in as the admin that made it. Deleting an admin revokes
all its keys.

## UniFi asymmetric pod TCP

The node and home clients share `10.0.0.0/23`. A client sends traffic for a pod
through the gateway, while the node normally returns it directly to the client.
UniFi sees only part of the TCP handshake. Its Internal-to-External **Block
Invalid Traffic** policy can then drop subsequent packets. BGP-routed pod
addresses fall under this zone pair in the current configuration.

An isolated HTTP test established this failure: traffic reached the pod, its
SYN-ACK left the node directly, and the final ACK did not reach the node. Sending
only that test pod's replies through the gateway restored HTTP. A temporary
router exception for one client, one pod and one port also restored HTTP.
After the exception was removed and policy propagation settled, HTTP failed again.

The retained router policy is **Allow asymmetric LAN to Kubernetes pods**:

| Match | Value |
|---|---|
| Source | Internal zone, `10.0.0.0/23` |
| Destination | External zone, `10.42.0.0/16` |
| Protocol | IPv4 TCP |
| Connection state | `INVALID` |
| Action | Allow, before the existing invalid-state block |

This permits invalid-state TCP packets only for that LAN-to-pod scope. It does
not distinguish a legitimate asymmetric flow from another packet classified
invalid in the same scope. The current zone policy already allows general LAN
outbound traffic to these addresses. If LAN-to-pod restrictions are introduced,
review this earlier exception alongside them. If the node moves to a separate
transit network and return routing becomes symmetric, remove the exception.

Manage this policy with the supported UniFi Integration API:

```sh
# Read-only plan; --insecure accepts this gateway's self-signed TLS certificate.
python3 scripts/configure-unifi-pod-routing.py --insecure
python3 scripts/configure-unifi-pod-routing.py --apply --insecure
# Roll back only the exact managed policy:
python3 scripts/configure-unifi-pod-routing.py --remove --insecure
```

The helper reads the existing `external-dns-unifi-secret` credential in memory,
requires the home controller and Default site, resolves zone IDs, and checks the
policy's ordering. It saves a local mode-0600 policy snapshot under
`.engineering/unifi-firewall/` before mutation. Reapplying an identical rule makes
no changes. Router policies are outside Flux's Kubernetes inventory; this helper
is their explicit application step. It does not change BGP advertisements.

The official [UniFi policy API](https://developer.ui.com/network/v10.6.106/createfirewallpolicy)
and [zone firewall documentation](https://help.ui.com/hc/en-us/articles/115003173168-Zone-Based-Firewalls-in-UniFi)
provide the underlying policy model.

## Scoped Avahi relay

`avahi-relay` runs on `vecna` with host networking. Its controller selects exactly
one local, running, non-host-network pod in `house` bearing the label
`home-ops.andrewmccall.com/mdns-relay=music-assistant`. Avahi sees only `enp5s0`
and that pod's host-side Calico veth. Other pods do not join this discovery path.

The service allowlist is Spotify Connect, Sendspin clients and servers, and Music
Assistant (`_spotify-connect`, `_sendspin`, `_sendspin-server`, `_mass`, all TCP).
Avahi's filter restricts service advertisements; queries and host-address records
can still pass between the two allowed interfaces. It is not a packet firewall.
DLNA uses SSDP and is outside this relay. The configured Rec Room TV DLNA player
will need a separate discovery path before its playback can be relied on after
a pod-network cutover. AirPlay and Chromecast discovery are also outside the list.

The controller polls namespaced pod metadata every three seconds and updates the
interface allowlist after pod replacement. Multiple eligible pods or API errors
stop reflection. Avahi also stops if its controller status goes stale for 25
seconds. No eligible pod is a healthy idle state. Use a single-replica Recreate
Music Assistant deployment to avoid ambiguous targets during updates.

Calico veths normally have no IPv4 address, so the controller adds
`169.254.1.1/32` only to the selected link. It journals ownership and the kernel
interface index in `/run/home-ops-mdns/owned.json`; a reused interface name does
not establish ownership. Removing an interface's last IPv4 address flushes its
link routes, so cleanup journals and restores the existing direct pod route.
It does not create a route where none existed. Pod deletion normally removes
the veth and address together. Keep this Calico-specific behavior under test
when changing CNI or kernel versions.

Avahi runs as UID 86 with no capabilities and no D-Bus access. The controller has
`NET_ADMIN` in the host network namespace and write access to its small host state
directory; that capability can change node networking, despite the controller's
narrow logic. Its projected API token can list/get pods in `house`, cannot read
Secrets, and is mounted only into the controller. Images are pinned by digest.
The host's existing non-reflecting Avahi instance remains separate.

Verification:

```sh
python3 -m unittest discover -s tests -p test_avahi_relay.py
python3 scripts/verify-mdns-relay.py
# During isolated testing, select the labelled MA-image probe instead:
python3 scripts/verify-mdns-relay.py --pod mdns-relay-probe-v3
```

The read-only live check verifies normal pod networking, active relay selection,
Spotify/Sendspin resolution and TCP connectivity, and exclusion of SSH service
discovery. It needs awake LAN devices. It does not prove audible playback.
Disposable-pod replacement, relay replacement, API-access loss and route
preservation were exercised before the production cutover. The unit tests cover
ownership, reused interface names and interrupted route restoration.

The 2026-10-18 cutover put Music Assistant 2.10.7 on normal pod networking.
The UI, routed pod API and advertised Service ports were reachable from the LAN;
Spotify logged in and Satellite1 reconnected over Sendspin. An untargeted Home
Assistant pod received none of the tested discovery services. The user also
confirmed normal audible Spotify playback on the office Satellite1 after cutover.

To roll back a Music Assistant pod-network cutover, restore its
`hostNetwork: true` and `dnsPolicy: ClusterFirstWithHostNet`, then reconcile Flux.
The relay ignores host-network targets. Remove the relay only after returning
Music Assistant to that working configuration, allowing graceful controller
shutdown to clean up its address. This arrangement is specific to this routed
Calico home cluster; Music Assistant's upstream deployment guidance does not
support Kubernetes networking.
