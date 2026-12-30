# hermes-uri trusted provider adapter

This increment contains executable code and offline checks only. It adds no
Deployment, credentials, network allowance or live service. The diagnostic
`../backend` remains outside the active Flux tree and at zero replicas.
See [the native-client design](../DESIGN.md) for the intended trust boundaries.

Native app owners control the isolated gateway. This adapter will run separately
so the gateway has no real provider key and cannot erase model-request audit
records or change the admission policy. It uses libraries already installed in
the exact pinned Hermes image; there is no runtime package installation.

## Provider policy

The HTTP surface is `GET /health` and `POST /v1/messages`. It constructs the
Anthropic URL itself, sends only its own credential and never follows a redirect.
Requests must use the fixed model, text-only messages and no tools. Caller
metadata, credentials, alternate service tiers and arbitrary provider options
are removed. A generic educational/safety/disclosure instruction is prepended;
this is not a substitute for model evaluation or the enforced boundaries.

Limits are one concurrent request, eight admissions per rolling 15 minutes,
forty per rolling day, 90 seconds per upstream call, 1,024 output tokens, 1 MiB
of normalized input and 256 KiB of response data. These limits include auxiliary
and scheduled model requests. A dedicated non-default Anthropic workspace must
enforce the monthly billing ceiling. The adapter cannot infer or configure that
ceiling from the regular model credential.

Production defaults to provider-disabled. Enabling it requires a private
`ANTHROPIC_WORKSPACE_ID`; startup verifies the credential's workspace through an
unbilled model-list request, and each model response must identify that workspace.
The operator must separately verify its Console spending limit before activation.
Do not place an Admin API key in this workload. Workspace identifiers, allowance
amounts and credentials stay outside Git.

## Audit and interruptions

Admission commits the normalized request to a private SQLite WAL database before
making an upstream request. Responses, status, timestamps and replay counts are
stored there. Each response chunk is committed before it is forwarded, preserving
delivered partial replies across a crash. Identical normalized requests within two minutes reuse a completed
response without another paid admission. Pause also blocks cached responses.

The runner explicitly keeps capturing an admitted response after client
detachment. A transport interruption, response overflow, workspace mismatch or
incomplete stream leaves the call unknown. A process restart converts pending
calls to unknown. Either state blocks new paid requests until operator review;
there is no automatic resubmission. A stream needs its terminal message event,
not just a clean HTTP EOF, to count as complete.

Records expire after 90 days. Cleanup enables SQLite secure deletion and truncates
the WAL after deleting expired content. An expiring unresolved call leaves a
content-free pause flag. Cleanup failure stops the production process. Operational
logs are private, rotate daily and expire by age. Container stdout/stderr are
suppressed and HTTP access logging is disabled. An audit-storage failure prevents
admission; corruption also fails the readiness check.

The eventual deployment must mount the audit volume only into trusted provider
and backup workloads, use encrypted local-only storage and exclude all pods from
shared log collection. An independent, validated SQLite backup and restore path
is still required. This component alone is not that backup implementation.

## Operator review

Only a trusted Kubernetes operator with exec access to the eventual provider
workload can run these commands. There is no operator HTTP route. Inside that
container, with `STATE_DIR` pointing at its private audit directory:

```sh
python review.py digest --days 7
python review.py show CALL_ID
python review.py pause
python review.py resolve CALL_ID
python review.py resume
```

The digest prints metadata only. `show` explicitly prints private model content
to the operator's terminal; keep it out of shared logs, Git and issue comments.
Review interrupted calls against finalized provider usage before resolving them;
resolution is refused for the first three minutes and preserves the partial reply.
Resume does not clear other
unresolved calls. Review commands fail on missing/corrupt data instead of creating
an empty audit. No digest is automatically sent anywhere.

## Verification

Install the repository's test dependencies, including `aiohttp==3.14.5`, then run:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p test_hermes_uri_provider.py
python3 scripts/verify-hermes-uri-provider.py
```

The second command requires the reviewed manifest image already present in
Docker; it does not pull images. It runs non-root with a read-only root, dropped
capabilities, resource limits and networking disabled. Synthetic tests exercise
authorization, private operator review, durable replay, interruption and restart
gates, concurrency, client detachment, retention, missing/corrupt audit data and
response limits. Real Hermes/SDK turns exercise the adapter and reopen the session
store with persisted replies. A separate production-entry-point check verifies
disabled startup, private file permissions and empty container logs. Fixtures are
removed afterward; synthetic failure diagnostics remain outside Git.

Paid inference, provider billing limits, target-cluster isolation, encrypted
storage, backup/restore, native phone access and safety review remain activation
gates. The native owner's terminal and administrative activity do not become a
complete tamper-proof audit merely because model requests are independently kept.
