# Installation and updates

The distribution supports Linux, Thunderbird 140 and later, and Local API
engine 0.1.0 with plugin wire 1.0. The v0.3.0 XPI keeps the existing extension ID
and local settings. Use Python 3.11 or later and Cosign 3.x installed from
a trusted distribution. The optional scheduler uses systemd user services.

## Install from public GitHub Releases

Install and start Local API 0.1.0 using the engine repository's installation
instructions. Once an approved release exists, download the manifest, its
Sigstore bundle and the manager from the public release. The following commands
verify the workflow signature and manager digest before installation.

```sh
set -eu
repo=knittingcode/local-api-plugin-thunderbird
tag=v0.3.0
stage=$(mktemp -d)
for asset in release-manifest.json release-manifest.sigstore.json local-api-thunderbird; do
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    "https://github.com/$repo/releases/download/$tag/$asset" --output "$stage/$asset"
done
cosign verify-blob "$stage/release-manifest.json" --bundle "$stage/release-manifest.sigstore.json" \
  --certificate-identity "https://github.com/$repo/.github/workflows/ci.yml@refs/heads/main" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
(
  cd "$stage"
  jq -er --arg repo "$repo" --arg version "${tag#v}" \
    'select(.repository == $repo and .version == $version) | .assets["local-api-thunderbird"] |
     select(test("^[a-f0-9]{64}$")) + "  local-api-thunderbird"' release-manifest.json |
    sha256sum --check --strict
)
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
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    "https://github.com/$repo/releases/download/$tag/$unit" --output "$stage/$unit"
  (
    cd "$stage"
    jq -er --arg unit "$unit" '.assets[$unit] | select(test("^[a-f0-9]{64}$")) + "  " + $unit' \
      release-manifest.json | sha256sum --check --strict
  )
  install -D -m 644 "$stage/$unit" "$HOME/.config/systemd/user/$unit"
done
systemctl --user daemon-reload
systemctl --user enable --now local-api-thunderbird-update.timer
systemctl --user start local-api-thunderbird-update.service
journalctl --user -u local-api-thunderbird-update.service -n 25
```

The timer wakes hourly with jitter. Persisted state limits successful checks to
once per day by default and unsuccessful checks to an exponential backoff
starting at 15 minutes. Rate limits defer scheduled retries using GitHub's
reset or retry headers. A successful check automatically downloads verified
assets to a private cache and updates the available version. Offline checks
leave the installation intact, and later checks retry interrupted transfers. A manual check bypasses the scheduler. Use
`systemctl --user disable --now local-api-thunderbird-update.timer` to disable
scheduled checks. Override the service's `ExecStart` to set
`--interval-hours` or to provide the absolute `--engine` path before the
`update` subcommand if the user service cannot find Local API. The timer logs
results to the journal. The paired v0.3.0 extension shows a discovered version
in options.

Scheduled checks download and verify assets. Native upgrades require an
explicit `update apply`, and Thunderbird installs the XPI through Add-ons
Manager. Revisit automatic installation after a published release passes a
full upgrade and rollback test on the supported host.

## Trust and rollback

Release discovery uses GitHub's public HTTPS release API and public release
asset URLs. The updater considers the newest 30 release records, ignores
drafts, prereleases and mutable releases, and compares stable SemVer versions.
Cosign verifies the manifest against the GitHub Actions OIDC issuer and the
exact protected main workflow. The signed manifest identifies the repository,
version, compatibility requirements and SHA-256 digests of the native archive
and XPI. Downloads are bounded, checked against those digests, and written
atomically. The updater revalidates the signed manifest and cached bytes
before binding the native package to the local bridge paths.

GitHub's immutable-release attestation remains available independently for
maintainer verification. GitHub CLI enforces login for its release verifier,
so public clients use the workflow signature and Sigstore trust roots instead.
Releases must include the signed bundle to be eligible for this update path.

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

## XPI updates

Use the verified XPI and Thunderbird's **Install Add-on From File** workflow.
Thunderbird supports a self-hosted HTTPS `update_url` and an update JSON keyed
by the extension's stable ID, with a higher version, a compatible application
range and the HTTPS XPI link. Thunderbird applies the target build's signing
and policy requirements. A public release alone does not configure this feed.
Enable self-hosting only after approving a stable feed origin and verifying
the signed or policy-accepted XPI update end to end on the supported Snap.
An approved Thunderbird Add-ons listing can also provide catalog updates.
[Thunderbird update URL validation](https://github.com/thunderbird/webext-linter/blob/main/assets/registry.yaml)
· [Gecko update manifest format](https://extensionworkshop.com/documentation/publish/self-distribution/)
· [Thunderbird file installation](https://support.mozilla.org/en-US/kb/installing-addon-thunderbird)

## Migrate to a new device

1. Export through **Transfer settings to another device** in the add-on options.
   The JSON includes account display names, folder paths and sharing choices.
   Transfer it privately. It excludes bridge credentials, GitHub authentication,
   message metadata and Local API HTTP credentials.
2. Install Thunderbird and set up accounts, install and start Local API, then
   follow the fresh install steps above. Reauthorize Local API scopes and the Native Messaging portal independently. Pair using the new token.
3. Import the file in options, select a destination account per source, and
   apply the mapping. Matching uses exact paths inside the explicitly selected
   account. Review renamed or unmatched folders and click **Save settings**.
   Reauthorize Thunderbird write permission if you need it.

## First approved release

In the Thunderbird repository's **Settings → General**, enable **Immutable
releases**. Under **Settings → Environments**, configure `thunderbird-release`
with selected deployment branches restricted to `main`, required reviewers
and prevention of self-review when a second reviewer is available. Disable
administrator bypass of deployment protection rules. Set
`LOCAL_API_RELEASE_SETTINGS_READ_TOKEN` as an environment secret using an
existing fine-grained credential scoped to this repository with
**Administration: Read** and the default **Metadata: Read**. GitHub requires
Administration read for the settings endpoint. The workflow's built-in token
handles release writes independently. Public clients use anonymous HTTPS.

Set the default workflow token to read-only and protect `main` with pull
request review and the repository's CI status check. Require review of
changes to the release workflow and packaging scripts. Enable private
vulnerability reporting, secret scanning and push protection where available.

From a maintainer shell with GitHub CLI access, dispatch the signing rehearsal
after the candidate lands on main.

```sh
repo=knittingcode/local-api-plugin-thunderbird
gh workflow run ci.yml -R "$repo" --ref main \
  -f expected_version=0.3.0 -f sign=true -f publish=false
```

Inspect the completed run and download `thunderbird-signed-distribution`
with `gh run download RUN_ID -R "$repo" -n thunderbird-signed-distribution`.
In the download directory, use an independently installed Cosign to verify
the signature, then check the artifact digests.

```sh
cosign verify-blob release-manifest.json --bundle release-manifest.sigstore.json \
  --certificate-identity "https://github.com/$repo/.github/workflows/ci.yml@refs/heads/main" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
jq -er '.assets | to_entries[] | .value + "  " + .key' release-manifest.json |
  sha256sum --check --strict
sha256sum --check --strict SHA256SUMS
```

Compare `SOURCE_COMMIT` and the signed `sourceCommit` with the run's head SHA.
Test the host and XPI with a disposable profile and synthetic messages.

After owner approval, confirm main still points to the reviewed candidate and
dispatch the release.

```sh
gh workflow run ci.yml -R "$repo" --ref main \
  -f expected_version=0.3.0 -f publish=true
```

The signing job tests and signs the run's artifacts. The protected publish
job verifies the signed candidate and immutability setting, rejects existing
tags, publishes the assets, and checks the resulting release state.
Investigate any failed job in Actions before retrying. If publication already
succeeded, inspect the existing immutable release before taking further action.
For a bad published version, use native rollback locally and issue a higher
corrected version after review.

## Verify on the desktop host

Run the disposable engine test before installing into a desktop profile.

```sh
make lint test
make integration ENGINE=../local-api/target/debug/local-api
stage=$(mktemp -d)
make release DEST="$stage/first"
make release DEST="$stage/second"
diff -r "$stage/first" "$stage/second"
(cd "$stage/first" && sha256sum --check --strict SHA256SUMS)
systemctl --user status local-api.service
snap list thunderbird
```

Use a separate test user with its own Local API installation and a disposable
Thunderbird profile containing only synthetic mail for write, move, delete and
open tests. The bridge accepts one active Thunderbird profile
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
