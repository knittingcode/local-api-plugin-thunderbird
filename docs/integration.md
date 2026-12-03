# Thunderbird integration

The Local API engine starts the Python SDK worker on descriptor 3 and
identifies it through the approved bundle and contract digest. The worker
implements Local API wire 1.0 using the existing SDK. The engine is
responsible for HTTP authorization, contract validation and supervision.

Thunderbird starts the adapter through `messenger.runtime.connectNative()`.
The Manifest V2 add-on targets Thunderbird 140 and later and uses the
stable ID `local-api-thunderbird@knittingcode`. Its permissions cover
Native Messaging, reading accounts, and storing the bridge credential.
[Thunderbird MailExtensions](https://developer.thunderbird.net/add-ons/mailextensions)
· [Supported WebExtension APIs](https://developer.thunderbird.net/add-ons/mailextensions/supported-webextension-api)

## Bridge lifecycle

The adapter converts Mozilla's native-endian, 32-bit stdio frames into
big-endian frames on the Unix socket. Both legs carry UTF-8 JSON with a
64 KiB limit. The Thunderbird-facing and worker-facing sides use a fixed
version-1 handshake and a single outstanding synchronization request. The
adapter adds its own version to the handshake. Browser stdout is reserved
for protocol frames. [Mozilla Native Messaging](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_messaging)

The installer generates an owner-only 256-bit bridge credential. The
operator enters it into the chosen profile's popup. The add-on stores it
in `storage.local`, and the worker compares it during negotiation on a
private Unix socket after checking the peer UID. The worker serves one
active profile at a time. This phase uses a persistent shared credential
for explicit enrollment. One-time pairing and credential rotation are
future work. The native host allowlist and bridge credential grant access
to the bridge. Local API approvals and HTTP credentials are separate.

The extension takes an initial snapshot after negotiation and refreshes it
four seconds after each acknowledgement. Failures close the port and
schedule exponential backoff with jitter. An incompatible protocol or
rejected credential needs an operator to reconnect using the popup. Each
new connection negotiates afresh. The worker bounds handshake and frame
timeouts, clears the account snapshot on disconnect and drops stalled
sessions after 15 seconds. The worker uses a lock to protect the socket
pathname across supervision restarts.

## HTTP contract

The engine mounts both operations at `/api/v1/plugins/thunderbird` and
adds the `/thunderbird` alias when approved by the operator.

- `GET /status` reports the latest negotiated versions, availability of
  the paired Thunderbird profile, connection state and the last
  successful synchronization timestamp in UTC. Versions and timestamp
  start as null after a worker restart. They remain available during a
  Thunderbird disconnect in the same worker lifetime.
- `GET /accounts` serves the current in-memory snapshot or HTTP 503 with
  `accounts_unavailable` when synchronization is unavailable. The extension
  uses `accounts.list(false)` and projects only account IDs and types.
  It accepts up to 128 accounts and reports a degraded state if listing
  fails or exceeds that limit. The worker rejects malformed objects and
  duplicate IDs before updating the snapshot.
  [Thunderbird accounts API](https://webextension-api.thunderbird.net/en/mv2/accounts.html)

Mail operations and events are outside Phase 1. Account data stays in
memory and the bridge emits no account metadata or credentials in logs.
