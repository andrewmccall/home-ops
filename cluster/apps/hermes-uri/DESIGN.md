# hermes-uri native-client instance

This design uses the official native clients. Signing in grants owner control
of this instance, including administrative surfaces. It provides no separate
restricted-user role. Identity admission, container isolation, provider access,
spending limits and independent audit copies are separate controls.

## Trust and ownership

- The agent owns its conversations, workspace and native gateway. It has no
  provider credential, Kubernetes token, host mount or other instance's data.
  Its model toolsets remain empty. Native owner operations run inside its own
  container; they are not a separate coding execution worker.
- A trusted provider adapter owns the dedicated Anthropic API credential and a
  separate private audit volume. Its only inference operation is a text-only
  Messages request to one fixed HTTPS endpoint and model. It bounds output,
  concurrency and request frequency. No generic HTTP proxy exists.
- A dedicated non-default Anthropic workspace enforces the monthly spending
  limit. Native client estimates are not the billing authority. The provider
  remains disabled until the credential and workspace limit are verified.
- A backup Job alone mounts the independent archive volume. All volumes use
  local-only storage; encryption keys and credentials remain outside Git.
  Independent volumes protect against agent changes, while sharing one host
  and disk still shares their hardware failure modes.
- Authentik admits the existing administrator group and a dedicated instance
  owner group. Actual users and memberships stay in Authentik. This membership
  does not grant household or cluster administration.

## Network path

The native app reaches authenticated HTTPS on the existing internal Gateway,
over the LAN or existing VPN. No external Gateway route or public tunnel is
added. The native listener is an owner interface, not a chat-only endpoint.

The planned agent can reach only the dedicated provider adapter and an
Authentik-only listener on the existing internal proxy. It must have no DNS
egress: unrestricted queries to the cluster resolver can themselves transmit
data outside the cluster. Use Kubernetes Service-address environment injection
for the provider's HTTP endpoint and a host alias for the existing internal
Gateway's fixed address and Authentik hostname. Re-evaluate these addresses on
pod initialization; do not deploy an additional DNS proxy. This permits service
environment variables inside this isolated namespace, without granting a token
or any Kubernetes API access. Ordinary household
routes attach to the existing HTTPS listener, so granting the agent their proxy
port would grant more access than login requires. The additional private
identity listener routes only to Authentik. Authentik was verified to generate
issuer/discovery URLs with the listener's port; browser sign-in, token exchange
and native-client compatibility still need a complete test on that listener.

The trusted adapter can reach DNS and public HTTPS addresses. Its application interface
constructs the sole upstream URL itself, ignores caller credentials, refuses
tools and alternate models, and never follows a redirect. The agent cannot
reach that public network allowance directly. All other ingress/egress is denied.

## Requests and audit

Admission commits a private audit row before contacting the provider. Exactly
one model request runs at a time. Response chunks are committed before forwarding
so delivered partial replies survive a crash. Identical normalized requests repeated within
two minutes replay the saved response; this avoids another paid request after
a transport retry. Full request/response records remain on the adapter's volume,
outside the agent's mounts. They contain conversation content and must not enter
container logs, shared telemetry or Git.

After interruption, pending calls become unknown and block new admission until
an operator reviews them. Unknown calls are never automatically resubmitted.
Owner access inside the agent cannot clear this external admission control.
The initial limits are eight requests per 15 minutes, forty per rolling day,
one concurrent request, 90 seconds upstream runtime and 1,024 output tokens.
Auxiliary model calls and scheduled model calls count toward those limits too.

Ended, inactive agent conversations use native 90-day cleanup; active and pinned
conversations remain. Provider audit records expire after 90 days. Expiring an
old unknown record retains a content-free pause flag requiring operator review.
Operator review events expire on the same schedule. Backup publication must
apply the same cleanup to the copy, validate SQLite and verify a restore before
replacing the previous verified copy. A live file copy of state.db is insufficient.

The ordinary native client provides review of live threads and jobs. Independent
audit review and recovery require trusted Kubernetes operator access. Weekly
digests are local metadata summaries by default, with no automatic transmission.

## Alternatives and revisit conditions

A profile inside another gateway shares its native owner access and filesystem
trust. It cannot provide this instance's isolation. A separate mobile chat UI
would need its own authorization, thread mapping and schedule implementation;
the native client is the selected interface. The provider adapter remains
necessary because native owner access must not expose provider credentials or
control the independent audit and request limits.

The existing Sproozi installation was inspected too. Its shared gateway uses
workload authentication: coding runs hold their own Claude subscription token,
and the gateway forwards it. Its configured SRE workflows also admit Kubernetes
reads and GitHub pull requests. This instance needs a separately held regular API
key and private request/response retention without those integrations. Reusing
that deployment would require changing its credential and audit boundaries.
Keep its current workflows independent; assess it again for later isolated coding.

Keep this scope text-only and without model tools. Review coding in a separate
execution worker, outside the gateway's credentials and storage. Revisit
authorization if distinct native-user roles become a supported upstream feature.
Revisit backup hardware when recovery from host or disk loss is required.

## Activation evidence

The original backend remains inactive. The provider adapter currently has
behavioral tests for policy, durable admission/replay, limits, audit expiry and
HTTP routing. Its exact-image offline check also covers real Hermes SDK replies,
session-store reopen, independent model audit, the disabled production entry
point and empty container logs. Native app sign-in/WebSockets have an offline exact-image proof
against a synthetic issuer. Neither proof establishes live cluster isolation,
the new identity listener, encrypted storage, backups, paid inference, model
safety or an actual phone connection. Those are required before activation.

Independent model-request records survive deletion inside the native gateway.
They are not a comprehensive audit of every owner terminal or administrative
operation. Owner-editable session files and nightly copies cannot establish
tamper-proof attribution of those operations. Distinct restricted-user roles or
a separate authorization boundary would be needed for that guarantee.
