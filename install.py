"""Install the user-level native host and prepare an approvable Local API bundle."""

import argparse
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile

from bridge import valid_token
from build import HOST, ROOT, build


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private user-owned directory: {path}")


def atomic_write(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        temporary = Path(staging.name)
        try:
            os.fchmod(staging.fileno(), mode)
            staging.write(data)
            staging.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new directory for build artifacts")
    parser.add_argument("--sdk", type=Path, default=ROOT.parent / "local-api-sdk")
    args = parser.parse_args()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute() or not runtime.is_dir():
        parser.error("run from a user session with XDG_RUNTIME_DIR set")
    home = Path.home()
    state = Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")) / "local-api-thunderbird"
    if not state.is_absolute():
        parser.error("XDG_DATA_HOME must be absolute")
    private_dir(state)
    token_file = state / "bridge-token"
    try:
        # O_EXCL preserves the existing pairing across reinstallations.
        with os.fdopen(os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write(secrets.token_hex(32) + "\n")
    except FileExistsError:
        info = token_file.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or not valid_token(token_file.read_text().strip())):
            raise ValueError(f"Invalid bridge credential file: {token_file}")

    bridge_dir = runtime / "local-api-thunderbird"
    private_dir(bridge_dir)
    destination = args.destination.resolve()
    build(destination, args.sdk.resolve(), bridge_dir, token_file)
    launcher = state / HOST
    atomic_write(launcher, (destination / HOST).read_bytes(), 0o700)
    extension = json.loads((ROOT / "extension/manifest.json").read_bytes())
    manifest = {
        "name": HOST,
        "description": "Local API Thunderbird Native Messaging adapter",
        "type": "stdio",
        "path": str(launcher),
        "allowed_extensions": [extension["browser_specific_settings"]["gecko"]["id"]],
    }
    manifests = home / ".mozilla/native-messaging-hosts"
    manifests.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(manifests / f"{HOST}.json", (json.dumps(manifest, indent=2) + "\n").encode(), 0o600)
    print(f"Native host manifest installed in {manifests}")
    print(f"Local API bundle ready at {destination / 'bundle'}")
    print(f"Thunderbird XPI ready at {destination / 'local-api-thunderbird.xpi'}")
    print(f"Bridge credential file: {token_file}")


if __name__ == "__main__":
    main()
