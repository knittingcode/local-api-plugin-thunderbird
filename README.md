# Local API Thunderbird v0.3.0

A Thunderbird MailExtension, Native Messaging adapter, supervised Local API
worker and public release manager. The plugin uses Manifest V2 and requires
Thunderbird 140 or newer. It uses Local API engine v0.1.0 and SDK wire v1.0.

For verified public release installs, daily update checks, rollback and device
migration, see [Installation and updates](docs/updates.md).

## Upgrade from a source checkout

Run these commands from the plugin checkout with the SDK checkout next to it.
The installer uses the same XDG directories as the running engine.

```sh
upgrade_root=$(mktemp -d)
make upgrade DEST="$upgrade_root/artifacts"
make upgrade DEST="$upgrade_root/artifacts" \
  ARGS='--approve-native --scope mail.folders.read --scope mail.messages.read --scope mail.events.read'
make diagnose
```

The first command builds and validates the package. The second explicitly
approves native installation and the listed scopes. Omit any new scope you
do not want to grant. Existing scopes and the alias setting carry forward.
For a first installation, also grant `--scope accounts.read` if you want
the account and status endpoints. The installer preserves a disabled
worker's enabled state. The supervisor reloads the affected worker when
its approval changes. No systemd service restart is needed.

In Thunderbird **Add-ons and Themes**, use the gear menu's **Install Add-on
From File** to install `$upgrade_root/artifacts/local-api-thunderbird.xpi`
over the existing add-on. Keep the existing add-on installed and review
the Thunderbird permission prompt if one appears.
If the Snap file picker cannot access the package, copy it into
`$HOME/snap/thunderbird/common/` and select that copy. The stable extension
ID keeps existing storage, including `bridgeToken`. In the extension's
preferences, enable the accounts and folders you want to share, select
the Unread and Recent columns, and save. Subjects and senders each require
a separate opt-in. The options page shows bridge state and the last
successful synchronization in the current extension session.

The XPI is installed with Thunderbird's normal compatibility and permission
checks. Thunderbird
supports a self-hosted update URL with an update manifest, but this plugin
ships without one. Use the assisted file update for every release and
retain Thunderbird's normal signature and policy settings. A temporarily
loaded add-on must be loaded again after each restart.
[Thunderbird file installation](https://support.mozilla.org/en-US/kb/installing-addon-thunderbird) ·
[Thunderbird update URL validation](https://github.com/thunderbird/webext-linter/blob/main/assets/registry.yaml) ·
[Thunderbird extension settings policies](https://thunderbird.github.io/policy-templates/policies/main/)

For a first install, open the toolbar popup and pair using the local
credential file at
`${XDG_DATA_HOME:-$HOME/.local/share}/local-api-thunderbird/bridge-token`.
Accept the desktop portal prompt if it appears. Keep the credential local.
An already paired extension does not need this step.

### Recovery and rollback

`make rollback` restores the previous engine bundle and its scope approval,
the native adapter and the host manifest. The same command can be retried
after interruption. Running `make upgrade` again first recovers a pending
native transaction. The engine retains the previous bundle by digest, so
keep that bundle available while you need rollback. The live Thunderbird
extension reconnects automatically. The v0.3.0 XPI supports read-only mail with v0.2.0 native components and
legacy status and accounts with v0.1.0 native components. Keep the XPI
installed if you want to preserve its preferences. Reapprove scopes
explicitly when upgrading again after a rollback.

`make uninstall` disables the worker and removes the native adapter and
manifest. Local API v0.1.0 retains the disabled approval and package.
Remove the add-on in Thunderbird only if you also want to remove its
Thunderbird-side settings.

## HTTP and SSE

The canonical base is `/api/v1/plugins/thunderbird`. The table shows paths
under the optional `/thunderbird` alias. All calls use the existing Local API
bearer token. The contract is version 1.2.0.

| GET path | Scope | Output |
| --- | --- | --- |
| `/thunderbird/status` | `accounts.read` | Existing bridge status |
| `/thunderbird/accounts` | `accounts.read` | Existing account IDs and types, available independently of mail opt-in |
| `/thunderbird/accounts/{accountId}/folders` | `mail.folders.read` | Folder IDs, names, parent IDs, special use, enabled state and selected-folder unread counts for an opted-in account |
| `/thunderbird/messages/unread?folders=true` | `mail.messages.read` | Total and per-account unread counts. The query flag adds a selected-folder breakdown |
| `/thunderbird/messages/recent?limit=10` | `mail.messages.read` | Recent summaries, newest first by message date, subject to the configured cap and hard cap of 50 |
| `/thunderbird/messages/id/{messageId}` | `mail.messages.read` | Metadata for a message in the current recent snapshot |

| POST path | Required plugin scope |
| --- | --- |
| `/thunderbird/messages/{messageId}/open` | `mail.messages.open` |
| `/thunderbird/messages/{messageId}/mark-read` | `mail.messages.write` |
| `/thunderbird/messages/{messageId}/mark-unread` | `mail.messages.write` |

These requests use the engine's write credential and an empty body. The
extension opens the selected message in an active tab using
`messageDisplay.open`. Thunderbird's display preferences may mark a message
read when it is opened. Explicit read-status changes use `messages.update`
and require the separate Thunderbird permission granted in the options page.
Commands require matching v0.3.0 components, a recent selected message, and
an available bridge. Success is HTTP 204. A stale, moved, deleted or unknown
identifier returns 404. Missing Thunderbird write permission returns 403.
Offline, busy or unavailable sessions and unresolved operations return 503.
Refresh the current metadata before retrying after a timeout.
[Thunderbird message display API](https://webextension-api.thunderbird.net/en/mv2/messageDisplay.html)
· [Thunderbird messages API](https://webextension-api.thunderbird.net/en/mv2/messages.html)

The detail route uses the `id` segment because Local API wire 1.0's engine
rejects an overlapping template beside the literal `unread` and `recent`
routes. Details may return 404 for an event message outside the recent list.
Mail endpoints return 503 until a mail snapshot is available. Folder counts
for disabled folders are null. A null unread total means a complete count is
unknown. Message summaries expose the Thunderbird Date header as `sentAt`.
The Thunderbird MessageHeader API does not expose a server arrival
timestamp, so `receivedAt` is null. `sender` is Thunderbird's formatted
mailbox string when enabled.
[Thunderbird accounts API](https://webextension-api.thunderbird.net/en/mv2/accounts.html) ·
[Thunderbird folders API](https://webextension-api.thunderbird.net/en/mv2/folders.html) ·
[Thunderbird messages API](https://webextension-api.thunderbird.net/en/mv2/messages.html)

Subscribe to one topic per connection with
`GET /api/v1/events?topic=thunderbird%2Fmessage.received.v1` and the
`mail.events.read` scope. The other topic suffixes are
`message.updated.v1`, `unread.changed.v1`, and `connection.changed.v1`.
Thunderbird events drive message delivery and read and starred changes.
Unread events report transitions between known folder counts. Message
events contain IDs and flags. Moves, deletion, and folder changes invalidate
the snapshot. Those changes have no separate SSE topic. Connection events contain bridge state.
Delivery is best effort, batched with the next heartbeat, and has no replay.
A full queue can drop events. Reconnect and use the read endpoints to
reconcile local state.

### Privacy and freshness

All accounts and folders start disabled for new mail features, including
Trash, Junk, Drafts and Sent. Enabling an account exposes folder discovery
to callers with folder scope. Sharing folder counts, recent messages,
and message events requires enabling the folder. Subject and sender
settings apply per account to both list and detail responses. Legacy
`accounts.read` still exposes the same account IDs and types. The extension
uses the existing `accountsRead`, `nativeMessaging`, and `storage`
permissions plus `messagesRead`. Read and write access remain separate. Thunderbird grants `messagesUpdate`
only after the user requests it in options.

The extension maintains an in-memory cache. Counts come from Thunderbird's
local folder state and are invalidated by folder and message changes or
expire after 10 seconds. Recent queries are invalidated by mail changes,
selection changes and folder changes, or refreshed after 30 seconds. A
query examines the last 30 days of message dates and stops after 20 pages
or 2.3 seconds. A synchronization budget of 4.5 seconds and a catalog cap
of 200 folders bound background work. A recent or folder result is
`partial` when a relevant cap or deadline prevents a complete snapshot.
`local` means the data reflects a recent local Thunderbird snapshot.
IMAP server-side freshness and per-account connectivity are unavailable
through these APIs. `offline` indicates Thunderbird reports offline,
`stale` indicates the worker snapshot is over 12 seconds old, and
`updatedAt` is the worker's snapshot timestamp. A bridge disconnect
clears the worker snapshot and queued extension events.

Account IDs retain the legacy Thunderbird account identifier. Folder IDs
are opaque hashes of Thunderbird folder identifiers. Rename or move
operations may change the corresponding ID and require selecting the
folder again. Message IDs are random UUIDs attached to bounded in-memory
entries and may change after eviction, a move, an extension reload, or
a Thunderbird restart. Lookups reflect the latest cached selection.

### Compatibility

| Component | v0.3.0 compatibility |
| --- | --- |
| MailExtension | Thunderbird 140+, stable ID `local-api-thunderbird@knittingcode` |
| Native adapter and worker | Protocol 1. Legacy sync supports either v0.1.0 peer. Mixed v0.2.0/v0.3.0 components retain read-only mail. Commands require all v0.3.0 components |
| Worker bundle | Local API v0.1.0, protocol 1.0, manifest format 1 |
| Settings and pairing | Private native credential is reused. Extension preferences live in the separate `mailSettingsV1` storage key |

## Developer commands

```sh
make lint test
make package DEST=dist
make release
make integration ENGINE=local-api
make diagnose
```

`make integration` launches a separate engine using temporary XDG state
and synthetic mail. It needs loopback TCP and Unix socket access. Builds
use deterministic archive timestamps and depend on the SDK checkout,
Python/zlib version, and native bridge paths. CI pins the SDK and engine
revisions. To verify the real desktop integration after updating, use a disposable
profile and synthetic messages. Run these commands in the desktop session.

```sh
auth_api() {
  printf 'Authorization: Bearer %s\n' \
    "$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/local-api/read.token")" |
    curl --noproxy '*' --silent --show-error --header @- "$@"
}
api_root=http://127.0.0.1:8765
auth_api "$api_root/thunderbird/status"
auth_api "$api_root/thunderbird/accounts"
auth_api "$api_root/thunderbird/messages/unread?folders=true"
auth_api "$api_root/thunderbird/messages/recent?limit=10"
auth_api -N "$api_root/api/v1/events?topic=thunderbird%2Fmessage.received.v1"
```

With SSE open, deliver a synthetic message to a selected folder. Subscribe
to `thunderbird%2Funread.changed.v1` or
`thunderbird%2Fmessage.updated.v1` in another terminal, toggle the test
message's read state, and confirm the unread endpoint updates. Restart
Thunderbird, then check bridge status and the saved options again.

### Snap diagnosis and standalone verification

The inspected system had Ubuntu 26.04.1 LTS and Thunderbird **161.0**, Snap
package **161.0-1**, revision **1346**, with `confinement: strict`. Its
`/usr/bin/thunderbird` comes from the Ubuntu Snap transition package. The
installed Gecko archive contains both native messaging portal and proxy
dispatch code. The installed Ubuntu `xdg-desktop-portal` binary contains the
`org.freedesktop.portal.WebExtensions` interface and Mozilla manifest lookup
strings. This establishes that the launch path exists in the packages. Host
dispatch and the effective preferences still require a test in the desktop
session. [Thunderbird Snap support issue](https://bugzilla.mozilla.org/show_bug.cgi?id=1940050)
· [Mozilla portal and proxy design](https://firefox-source-docs.mozilla.org/toolkit/components/extensions/webextensions/native-messaging-portal-design.html)

The installer uses the host-side
`~/.mozilla/native-messaging-hosts/com.knittingcode.local_api_thunderbird.json`
manifest for both ordinary Gecko lookup and the desktop portal. Mozilla's
system paths on Linux are `/usr/lib/mozilla/native-messaging-hosts` and
`/usr/lib64/mozilla/native-messaging-hosts` on relevant builds.
[Mozilla Linux host manifest paths](https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_manifests#linux)

If the popup shows `worker_unavailable`, the adapter ran and could not reach
the supervised worker. Check `local-api plugins inspect thunderbird` and
`journalctl --user -u local-api.service -n 50`. For
`native_host_disconnected` or `handshake_timeout`, check the desktop
portal command above and Thunderbird's **Error Console** (Ctrl+Shift+J).
Record whether the console reports portal/proxy unavailability, a missing
host, permission denial, or an executable launch error. The effective
preferences `widget.use-xdg-desktop-portal.native-messaging` and
`widget.use-xdg-desktop-portal.native-messaging-proxy` can be inspected
in Config Editor. Preserve the package defaults during verification.

In the development sandbox, `snap run thunderbird --version` failed at
`snap-confine` with “has elevated permissions and is not confined but
should be.” Session D-Bus and socket bind/connect attempts were also denied
with `Operation not permitted`. The existing v0.2.0 bridge was verified by the operator. Repeat the checks
below for v0.3.0 in the host desktop session.

If the desktop test establishes a Snap-specific launch blocker, download
Mozilla's Linux tarball, extract it into a separate user-owned directory,
and launch it with an empty profile. Reuse the installed host manifest
and the generated XPI, then repeat the connection and restart checks above.
[Thunderbird standalone Linux installation](https://support.mozilla.org/en-US/kb/installing-thunderbird-linux)

```sh
standalone_test_root=$(mktemp -d)
tar -xf /absolute/path/to/downloaded-thunderbird.tar.xz -C "$standalone_test_root"
mkdir "$standalone_test_root/profile"
"$standalone_test_root/thunderbird/thunderbird" -no-remote -profile "$standalone_test_root/profile"
```

## Automated tests

```sh
PYTHONPATH=../local-api-sdk python3 -m unittest -v
node tests/background.test.cjs
cargo build --locked --manifest-path ../local-api/Cargo.toml
PYTHONPATH=. python3 tests/e2e.py ../local-api/target/debug/local-api
```

The HTTP integration test launches a separate engine using disposable XDG
directories. It covers registration, both HTTP endpoints, authorization,
response validation, engine restart and restart of a synthetic Thunderbird
stdio client. CI checks out both public dependencies at reviewed commit
SHAs, validates OpenAPI, and compares two independently built distributions.
Run `make lint test` and `make release` to reproduce the local checks. Python
3.11+, Node.js and the local Rust engine are required for development. Cosign
3.x verifies public releases from the update manager.

The [integration guide](docs/integration.md) covers Snap and Native Messaging
diagnostics. Review [Contributing](CONTRIBUTING.md), [Security](SECURITY.md)
and [Installation and updates](docs/updates.md) before publishing or deploying.

- [Integration architecture](docs/integration.md)
- [Local API engine](https://github.com/knittingcode/local-api)
- [Local API SDK](https://github.com/knittingcode/local-api-sdk)
