# Installation and updates

The distribution supports Linux, Thunderbird 140 and later, and Local API
engine 0.1.0 with plugin wire 1.0. The v0.3.0 XPI keeps the existing extension ID
and local settings. Use Python 3, systemd user services if desired, and a GitHub
CLI version with `gh release verify-asset`. For unattended checks, the user
service must be able to access the CLI's existing GitHub authentication.

## Install from private GitHub Releases

Install and start Local API 0.1.0 using the engine repository's installation
instructions. Install Thunderbird and sign in to GitHub CLI using
`gh auth login --hostname github.com`. Use a credential restricted to read
access to repository contents when possible. Keep authentication local to the
user account.

After an approved release exists, bootstrap the manager from its immutable
release. Check the version and repository before running these commands.

```sh
set -e
repo=knittingcode/local-api-plugin-thunderbird
tag=v0.3.0
stage=$(mktemp -d)
gh release verify "$tag" --repo "$repo"
gh release download "$tag" --repo "$repo" --dir "$stage" \
  --pattern local-api-thunderbird --pattern 'local-api-thunderbird-update.*'
gh release verify-asset "$tag" "$stage/local-api-thunderbird" --repo "$repo"
install -D -m 700 "$stage/local-api-thunderbird" "$HOME/.local/bin/local-api-thunderbird"
export PATH="$HOME/.local/bin:$PATH"
local-api-thunderbird version
local-api-thunderbird doctor
local-api-thunderbird update check
local-api-thunderbird update apply --scope accounts.read --scope mail.folders.read \
  --scope mail.messages.read --scope mail.events.read
```

On an already approved device, `local-api-thunderbird update apply` preserves
the current alias, enabled state, scopes and bridge token. Add
`--scope mail.messages.open` if you want to open messages using Local API.
Read-status updates require choosing `--scope mail.messages.write` explicitly
and granting Thunderbird's read-status permission in the extension options.
The scopes authorizing HTTP clients remain subject to the engine's client
credential configuration.

Use the XPI path printed by the updater. In Thunderbird open **Add-ons and
Themes**, then **Install Add-on From File** in the gear menu. Install over the
existing add-on so extension storage persists. If the Snap file picker cannot
reach the state directory, copy the versioned XPI to
`$HOME/snap/thunderbird/common/` with mode 0600 and select that copy. If
Thunderbird rejects the XPI, retain the installed extension. With the previous
v0.2.0 XPI, the v0.3.0 native bundle still serves read-only mail.

Pair a fresh Thunderbird profile using the toolbar popup and the credential
in `${XDG_DATA_HOME:-$HOME/.local/share}/local-api-thunderbird/bridge-token`.
Accept the desktop portal prompt if shown. Keep the token local. Upgrades
reuse the existing token.

```sh
local-api-thunderbird status
local-api-thunderbird doctor
local-api-thunderbird update check
local-api-thunderbird update apply
local-api-thunderbird update rollback
local-api-thunderbird update recover
```

On rollback, the v0.3.0 XPI can negotiate v0.2.0 read-only mail mode with a
v0.2.0 worker and adapter. Native rollback restores the old registration and
adapter. It leaves Thunderbird's installed XPI in place.

## Scheduled checks

Verify the two timer assets before installing them.

```sh
for unit in local-api-thunderbird-update.service local-api-thunderbird-update.timer; do
  gh release verify-asset "$tag" "$stage/$unit" --repo "$repo"
  install -D -m 644 "$stage/$unit" "$HOME/.config/systemd/user/$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now local-api-thunderbird-update.timer
systemctl --user start local-api-thunderbird-update.service
journalctl --user -u local-api-thunderbird-update.service -n 25
```

The timer wakes hourly with jitter. Persisted state limits successful checks to
once per day by default and unsuccessful checks to an exponential backoff
starting at 15 minutes. A manual check bypasses the scheduler. Use
`systemctl --user disable --now local-api-thunderbird-update.timer` to disable
scheduled checks. Override the service's `ExecStart` to set
`--interval-hours` or to provide the absolute `--engine` path before the
`update` subcommand if the user service cannot find Local API. The timer logs
results to the journal. The paired v0.3.0 extension shows a discovered version
in options.

After successful upgrade and rollback tests on the host, you can separately
opt in to native patch installation by adding `--auto-apply` to the scheduled
check command in a user service override. It only applies patch releases for
an existing installation when they declare no new Local API scopes and pass the
same verification as a manual update. New major/minor releases and fresh
installs require a manual apply. XPI installation stays assisted.

## Trust and rollback

Release discovery uses authenticated GitHub API calls. The updater considers
the newest 30 release records, ignores drafts, prereleases and mutable
releases, and compares stable SemVer versions. The chosen manifest must identify
the repository, version, platform, engine and wire protocols. GitHub's signed
immutable-release attestations verify the manifest and each downloaded asset
against the exact repository and tag. SHA-256 checks bind the native archive
and XPI to the verified manifest. The updater stages to a private directory and
binds the portable native package to the local bridge paths before registration.

Native installation journals the prior worker approval, adapter and host
manifest. It verifies the engine reports the intended worker version and
readiness, then atomically commits the journal as the previous known version.
An interrupted transaction is recovered on the next apply or explicit recover.
The engine supervisor reloads the affected worker. A worker health check does
not establish that a Thunderbird profile is open and paired. Install or restart
Thunderbird as needed and verify the bridge separately. Preserve the previous
engine bundle for rollback.

The manager is a separate executable. Replace it only with an attested manager
asset using the bootstrap steps. Release verification, compatibility manifests,
locking, staging, journaling and rollback are candidates for shared Local API
infrastructure. XPI policy, the native host registration and Thunderbird
preferences belong in the plugin.

## XPI distribution options

- **Self-hosted updates.** Gecko supports a manifest `update_url` and an update
  JSON with the extension ID, version, compatible application range and HTTPS
  XPI URL. A private GitHub release URL needs authentication and the installed
  XPI has no private feed. The CLI's login is for the native updater only.
  [Thunderbird manifest lint rules](https://github.com/thunderbird/webext-linter/blob/main/assets/registry.yaml)
  · [Gecko update manifest format](https://extensionworkshop.com/documentation/publish/self-distribution/)
- **Thunderbird Add-ons.** The Add-ons Manager supports automatic updates from
  Thunderbird's catalog. The catalog's review guidance directs private-use
  extensions to self-distribute.
  [Thunderbird Add-ons FAQ](https://support.mozilla.org/en-US/kb/thunderbird-add-ons-frequently-asked-questions)
  · [Thunderbird add-on review guide](https://addons-reviewer-guide.thunderbird.net/add-on-review-guide)
- **Assisted private updates.** Use an attested XPI and Thunderbird's supported
  file installation. Thunderbird's own signing, compatibility and update
  permission rules remain in force. Thunderbird's build configuration differs
  from Firefox's signing enforcement. Test the actual Snap and keep
  `messagesUpdate` optional so upgrading grants no Thunderbird write access.
  [Installing from file](https://support.mozilla.org/en-US/kb/installing-addon-thunderbird)
  · [Thunderbird signing configuration](https://searchfox.org/comm-central/source/mail/moz.configure)
  · [Thunderbird Snap Native Messaging](https://bugzilla.mozilla.org/show_bug.cgi?id=1940050)
- **Hosted private feed.** Would require a separately operated HTTPS service and
  an authentication mechanism supported by Thunderbird's update client. It
  would also need validation against the installed Snap. The current distribution
  uses the assisted path and has no XPI update server.

## Migrate to a new device

1. Export through **Transfer settings to another device** in the add-on options.
   The JSON includes account display names, folder paths and sharing choices.
   Transfer it privately. It excludes bridge credentials, GitHub authentication,
   message metadata and Local API HTTP credentials.
2. Install Thunderbird and set up accounts, install and start Local API, then
   follow the fresh install steps above. Reauthorize GitHub CLI, Local API
   scopes and the Native Messaging portal independently. Pair using the new token.
3. Import the file in options, select a destination account per source, and
   apply the mapping. Matching uses exact paths inside the explicitly selected
   account. Review renamed or unmatched folders and click **Save settings**.
   Reauthorize Thunderbird write permission if you need it.

## First approved release

Enable immutable releases in the private repository. Configure the
`thunderbird-release` Actions environment with required reviewers and restrict
deployments to main. Provide `LOCAL_API_SDK_READ_TOKEN` and `LOCAL_API_ENGINE_READ_TOKEN` for
the pinned private checkouts. Add `LOCAL_API_RELEASE_SETTINGS_READ_TOKEN` to
the protected release environment with Administration read permission on the
plugin repository so the publish job can check immutability. Run CI, then verify the host and XPI with a disposable profile
and synthetic messages. Dispatch **Thunderbird plugin CI** on main with
`publish` enabled only after approval. Verify the resulting release and run an
authenticated check and apply on a disposable install before enabling any
automatic installation.

## Verify on the desktop host

From a clean plugin checkout, run the disposable engine test before installing
anything into the desktop profile.

```sh
make lint test
make integration ENGINE=../local-api/target/debug/local-api
make release
(cd release-dist && sha256sum --check SHA256SUMS)
systemctl --user status local-api.service
snap list thunderbird
```

Use a disposable Thunderbird profile containing only synthetic mail for write,
move, delete and open tests. The bridge accepts one active Thunderbird profile
at a time. Close the other Thunderbird instance before connecting the test
profile. To verify the source build before a release is published, keep the
test artifact directory until all checks are done.

```sh
test_stage=$(mktemp -d)
make upgrade DEST="$test_stage/artifacts" \
  ARGS='--approve-native --scope mail.messages.open --scope mail.messages.write'
make diagnose
```

Install the XPI in the test profile using Add-ons Manager. Pair if necessary,
enable a test folder and grant read-status changes in the extension options.
In a separate shell, subscribe to `message.received.v1`, `message.updated.v1`,
`unread.changed.v1` and `connection.changed.v1` one topic per connection.
Use paths and temporary shell variables for credentials rather than embedding
them in commands or logs.

```sh
api=http://127.0.0.1:8765
auth_api() {
  token_kind=$1
  shift
  printf 'Authorization: Bearer %s\n' \
    "$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/local-api/$token_kind.token")" |
    curl --noproxy '*' --silent --show-error --header @- "$@"
}
auth_api read "$api/thunderbird/status"
auth_api read "$api/thunderbird/messages/recent"
auth_api read "$api/thunderbird/messages/unread?folders=true"
auth_api read --no-buffer "$api/api/v1/events?topic=thunderbird%2Fmessage.updated.v1"
```

After stopping the subscription or opening another shell, set `message_id`
to a synthetic message ID from the recent list.

```sh
auth_api write -o /dev/null -w '%{http_code}\n' -X POST "$api/thunderbird/messages/$message_id/open"
auth_api write -o /dev/null -w '%{http_code}\n' -X POST "$api/thunderbird/messages/$message_id/mark-read"
auth_api write -o /dev/null -w '%{http_code}\n' -X POST "$api/thunderbird/messages/$message_id/mark-unread"
```

1. Check that the message opens, both flags change and unread counts and events
   follow. Revoke the Thunderbird write permission and repeat the write
   request to confirm HTTP 403. Move and delete only synthetic messages.
   Check the old ID and refresh the counters and recent list afterwards.
2. With two test accounts, leave one unapproved and generate synthetic mail
   in both. Check that only selected folders produce events, sender/subject
   opt-ins persist, and offline mode refreshes after going online. With a
   large disposable mailbox, check that partial results identify bounded
   pagination where appropriate.
3. Restart Thunderbird and verify SSE and metadata after reconnection.
   Restart the worker by disabling and re-enabling it with
   `local-api plugins disable thunderbird` and
   `local-api plugins enable thunderbird` in the test installation. Restart
   the engine with `systemctl --user restart local-api.service` in the test
   session. Confirm reconnection without pairing again.
4. Test with the old XPI and new native components, then the new XPI and
   previous native components after `make rollback`. Re-run diagnostics and
   verify that the existing bridge token and selection remain usable.
5. Export settings from the disposable profile, import into a second test
   profile with different account IDs, and review the mapped options.
