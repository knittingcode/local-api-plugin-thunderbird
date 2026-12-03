# Local API Thunderbird plugin

Phase 1 provides a Thunderbird MailExtension, a native stdio adapter and a
supervised Local API worker. The only operations are authenticated
`GET /thunderbird/status` and `GET /thunderbird/accounts`. Both require the
approved plugin scope `accounts.read`.

## Install and verify on Linux

Run these commands from the plugin checkout in your desktop session. The
installer needs Python 3.11+ and the SDK checkout beside this repository.
The approval command uses your existing Local API installation.

```sh
snap list thunderbird
snap connections thunderbird
systemctl --user status local-api.service --no-pager
busctl --user introspect org.freedesktop.portal.Desktop \
  /org/freedesktop/portal/desktop org.freedesktop.portal.WebExtensions

build_parent=$(mktemp -d)
python3 install.py "$build_parent/artifacts"
local-api plugins install "$build_parent/artifacts/bundle" --alias --scope accounts.read
local-api plugins inspect thunderbird
```

The installer stages the worker and XPI, installs the native adapter and Gecko
host manifest in your home directory, and preserves the existing bridge
credential across installs. Wait for the worker's `state` to become `ready`.

Use an empty disposable Thunderbird profile for the first check. Put the XPI
somewhere the Snap can access using the desktop file chooser, for example in
the Snap's common directory. Keep the profile directory for the restart check.

```sh
snap_test_root=$(mktemp -d "$HOME/snap/thunderbird/common/local-api-test.XXXXXX")
mkdir "$snap_test_root/profile"
cp "$build_parent/artifacts/local-api-thunderbird.xpi" "$snap_test_root/"
snap run thunderbird -no-remote -profile "$snap_test_root/profile"
```

1. Dismiss account setup. In **Add-ons and Themes**, use the gear menu's
   **Install Add-on From File** and select the copied XPI. For a temporary
   test, use **Debug Add-ons → Load Temporary Add-on** and select the XPI.
   A temporary add-on must be loaded again after a Thunderbird restart.
   [Thunderbird XPI installation](https://support.mozilla.org/en-US/kb/installing-addon-thunderbird)
   · [Temporary add-on installation](https://developer.thunderbird.net/add-ons/hello-world-add-on)
2. Open **Local API Thunderbird** in the toolbar. Enter the credential from
   `${XDG_DATA_HOME:-$HOME/.local/share}/local-api-thunderbird/bridge-token`
   in the popup and click **Connect**. Accept the desktop portal prompt if
   one appears. Keep the credential local.
3. Run the authenticated requests below. Expect a connected status with both
   versions and a synchronization timestamp, and an account array with only
   `id` and `type` keys. An empty array is valid.
4. Restart Local API with `systemctl --user restart local-api.service`.
   Confirm that the popup reconnects and the timestamp advances. Close the
   disposable Thunderbird instance and confirm status becomes disconnected
   and accounts returns HTTP 503. Reopen the same disposable profile and
   confirm it reconnects. A temporary install may also require entering the
   bridge credential again.

```sh
auth_api() {
  printf 'Authorization: Bearer %s\n' \
    "$(cat "${XDG_CONFIG_HOME:-$HOME/.config}/local-api/read.token")" |
    curl --noproxy '*' --silent --show-error --include --header @- "$@"
}
auth_api http://127.0.0.1:8765/thunderbird/status
auth_api http://127.0.0.1:8765/thunderbird/accounts
```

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
with `Operation not permitted`. The Snap's actual Native Messaging result
and standalone fallback remain unverified.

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
stdio client. CI needs `LOCAL_API_SDK_READ_TOKEN` and
`LOCAL_API_ENGINE_READ_TOKEN` with read access to the private checkouts.

- [Integration architecture](docs/integration.md)
- [Local API engine](https://github.com/knittingcode/local-api)
- [Local API SDK](https://github.com/knittingcode/local-api-sdk)
