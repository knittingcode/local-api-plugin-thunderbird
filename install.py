"""Install, upgrade or roll back the user-level Thunderbird native components."""

import argparse
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile
from time import monotonic, sleep
from zipfile import ZipFile

from bridge import VERSION, valid_token
from build import HOST, ROOT, SCOPES, build, validate_package


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private user-owned directory: {path}")


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staging:
        temporary = Path(staging.name)
        try:
            os.fchmod(staging.fileno(), mode)
            staging.write(data)
            staging.flush()
            os.fsync(staging.fileno())
            staging.close()
            temporary.replace(path)
            fsync_dir(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def optional_bytes(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Expected a private user-owned file: {path}")
    return path.read_bytes()


def ensure_token(path):
    data = optional_bytes(path)
    if data is None:
        atomic_write(path, (secrets.token_hex(32) + "\n").encode(), 0o600)
    elif not valid_token(data.decode("ascii").strip()):
        raise ValueError("Invalid bridge credential")


class Installer:
    def __init__(self, home, runtime, data, config, engine="local-api"):
        if not all(path.is_absolute() for path in (home, runtime, data, config)):
            raise ValueError("XDG runtime, data and configuration paths must be absolute")
        self.state = data / "local-api-thunderbird"
        self.runtime = runtime / "local-api-thunderbird"
        self.token = self.state / "bridge-token"
        self.launcher = self.state / HOST
        self.host = home / ".mozilla/native-messaging-hosts" / f"{HOST}.json"
        self.approval = config / "local-api/plugins/thunderbird"
        self.engine_lock = config / "local-api/settings.lock"
        self.bundles = data / "local-api/bundles"
        self.engine = engine
        self.journal = self.state / "update-pending.json"
        self.previous = self.state / "rollback.json"

    def cli(self, *args):
        return subprocess.run([self.engine, *map(str, args)], check=True,
                              capture_output=True, text=True, timeout=15).stdout

    @contextmanager
    def lock(self):
        private_dir(self.state)
        with (self.state / "install.lock").open("a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def bundle_path(self, approval):
        digests = [approval[key] for key in ("manifest_sha256", "executable_sha256")]
        if not all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in digests):
            raise ValueError("Invalid engine bundle digests")
        return self.bundles / "-".join(digests)

    def installed(self):
        raw = optional_bytes(self.approval)
        if raw is None:
            return None, None
        approval = json.loads(raw)
        release = json.loads((self.bundle_path(approval) / "plugin.json").read_bytes())["release"]
        return approval, release

    def register(self, bundle, scopes, alias):
        args = ["plugins", "install", bundle]
        if alias:
            args.append("--alias")
        for scope in sorted(scopes):
            args.extend(("--scope", scope))
        self.cli(*args)

    def wait_ready(self, version, enabled=True):
        until = monotonic() + 20
        while monotonic() < until:
            try:
                status = json.loads(self.cli("plugins", "inspect", "thunderbird"))
                if status["release"] == version and (
                    status["state"] == "ready" if enabled else not status["enabled"]
                ):
                    return status
            except subprocess.CalledProcessError:
                pass
            sleep(0.25)
        raise ValueError("Local API did not report the expected worker readiness")

    def snapshot(self, approval, release):
        adapter = optional_bytes(self.launcher)
        host = optional_bytes(self.host)
        return {
            "approval": approval, "release": release,
            "adapter": adapter.hex() if adapter is not None else None,
            "host": host.hex() if host is not None else None,
        }

    def restore(self, record):
        current, _ = self.installed()
        approval = record["approval"]
        if approval and current != approval:
            self.register(self.bundle_path(approval), approval["approved_scopes"], approval["alias"])
            if not approval["enabled"]:
                self.cli("plugins", "disable", "thunderbird")
        elif not approval and current:
            # Engine 0.1 has no remove command. Undo only a new registration,
            # under the same settings lock taken by the engine's install CLI.
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(self.engine_lock, flags, 0o600), "r+") as lock:
                metadata = os.fstat(lock.fileno())
                if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                        or stat.S_IMODE(metadata.st_mode) != 0o600):
                    raise ValueError("Invalid Local API settings lock")
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.approval.unlink(missing_ok=True)
                fsync_dir(self.approval.parent)
        for key, path, mode in (("adapter", self.launcher, 0o700), ("host", self.host, 0o600)):
            data = record[key]
            if data is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, bytes.fromhex(data), mode)
        if approval:
            self.wait_ready(record["release"], approval["enabled"])

    def recover(self):
        raw = optional_bytes(self.journal)
        if raw is not None:
            self.restore(json.loads(raw))
            self.journal.unlink()
            fsync_dir(self.state)
            print("Recovered an interrupted native update.")

    def install(self, destination, sdk, selected, approve, version=VERSION, expected_release=None):
        with self.lock():
            self.recover()
            engine_version = self.cli("--version").strip()
            if engine_version != "local-api 0.1.0":
                raise ValueError(f"Unsupported engine version: {engine_version}")
            approval, release = self.installed()
            print(f"Installed worker version: {release or 'none'}")
            if expected_release is not None and (release or "") != expected_release:
                raise ValueError("Installed version changed during staging; run the check again")
            private_dir(self.runtime)
            ensure_token(self.token)
            if destination.exists():
                validate_package(destination, version)
            else:
                build(destination, sdk, self.runtime, self.token)
            # Built settings are specific to this desktop session.
            expected = f"SOCKET = {str(self.runtime / 'bridge.sock')!r}\nTOKEN_FILE = {str(self.token)!r}\n"
            for native in (destination / HOST, destination / "bundle/bin/thunderbird"):
                with ZipFile(native) as archive:
                    if archive.read("settings.py").decode() != expected:
                        raise ValueError("Package was built for a different bridge directory or credential path")
            print(f"Thunderbird XPI: {destination / 'local-api-thunderbird.xpi'}")
            if not approve:
                print("Package validated. Pass --approve-native to install; each --scope grants that capability.")
                return

            existing = set(approval["approved_scopes"]) if approval else set()
            scopes = existing | set(selected)
            permissions = json.loads((destination / "bundle/plugin.json").read_bytes())["permissions"]
            if not scopes <= permissions.keys():
                raise ValueError("Release requires review of existing scope approvals")
            alias = approval["alias"] if approval else True
            enabled = approval["enabled"] if approval else True
            self.host.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            manifest = {
                "name": HOST, "description": "Local API Thunderbird Native Messaging adapter",
                "type": "stdio", "path": str(self.launcher),
                "allowed_extensions": ["local-api-thunderbird@knittingcode"],
            }
            native = (destination / HOST).read_bytes()
            bundle_manifest = (destination / "bundle/plugin.json").read_bytes()
            worker = (destination / "bundle/bin/thunderbird").read_bytes()
            same_worker = approval and approval["manifest_sha256"] == sha256(bundle_manifest).hexdigest() \
                and approval["executable_sha256"] == sha256(worker).hexdigest()
            if not (same_worker and scopes == existing and optional_bytes(self.launcher) == native
                    and json.loads(optional_bytes(self.host) or b"null") == manifest):
                record = self.snapshot(approval, release)
                atomic_write(self.journal, json.dumps(record).encode(), 0o600)
                try:
                    self.register(destination / "bundle", scopes, alias)
                    if not enabled:
                        self.cli("plugins", "disable", "thunderbird")
                    atomic_write(self.launcher, native, 0o700)
                    atomic_write(self.host, (json.dumps(manifest, indent=2) + "\n").encode(), 0o600)
                    adapter = subprocess.run([self.launcher, "--version"], check=True,
                                             capture_output=True, text=True, timeout=5)
                    if adapter.stdout.strip() != version:
                        raise ValueError("Native adapter reported an unexpected version")
                    self.wait_ready(version, enabled)
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.recover()
                    raise
                if release != version or optional_bytes(self.previous) is None:
                    self.journal.replace(self.previous)
                else:
                    self.journal.unlink()
                fsync_dir(self.state)
            else:
                self.wait_ready(version, enabled)
            print(f"Native components installed. Install the v{version} XPI over the existing add-on if needed.")

    def rollback(self):
        with self.lock():
            self.recover()
            stored = optional_bytes(self.previous)
            if stored is None:
                raise ValueError("No previous native installation was recorded")
            atomic_write(self.journal, stored, 0o600)
            self.restore(json.loads(stored))
            self.journal.unlink()
            fsync_dir(self.state)
            print("Previous native worker, scopes and adapter restored.")

    def uninstall(self):
        with self.lock():
            self.recover()
            approval, _ = self.installed()
            if approval and approval["enabled"]:
                self.cli("plugins", "disable", "thunderbird")
            self.host.unlink(missing_ok=True)
            self.launcher.unlink(missing_ok=True)
            print("Native integration disabled. Bridge credential and Thunderbird settings retained.")

    def diagnose(self):
        _, release = self.installed()
        print(f"Local API: {self.cli('--version').strip()}")
        print(f"Worker bundle: {release or 'absent'}")
        print(f"Adapter: {'present' if self.launcher.is_file() else 'absent'}")
        print(f"Native host manifest: {'present' if self.host.is_file() else 'absent'}")
        print(f"Incomplete transaction: {'yes' if self.journal.exists() else 'no'}")
        if release is not None:
            print(self.cli("plugins", "inspect", "thunderbird").strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "upgrade", "rollback", "diagnose", "uninstall"))
    parser.add_argument("destination", type=Path, nargs="?")
    parser.add_argument("--sdk", type=Path, default=ROOT.parent / "local-api-sdk")
    parser.add_argument("--engine", default="local-api")
    parser.add_argument("--approve-native", action="store_true")
    parser.add_argument("--scope", choices=SCOPES, action="append", default=[])
    args = parser.parse_args()
    home = Path.home()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute() or not runtime.is_dir():
        parser.error("run from a user session with XDG_RUNTIME_DIR set")
    installer = Installer(home, runtime, Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")),
                          Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")), args.engine)
    try:
        if args.action in ("install", "upgrade"):
            if not args.destination:
                parser.error("a package destination is required")
            installer.install(args.destination.resolve(), args.sdk.resolve(), args.scope, args.approve_native)
        else:
            getattr(installer, args.action)()
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Local API command failed: {error.stderr.strip()}\n")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
