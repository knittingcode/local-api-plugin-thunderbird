"""Discover authenticated Thunderbird plugin releases and install verified native assets."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import BadZipFile, ZipFile

from bridge import VERSION
from build import HOST, SCOPES, validate_package
from install import Installer, atomic_write, optional_bytes, private_dir
from release import MANIFEST, NATIVE_FILES, PACKAGE, REPOSITORY, SETTINGS, XPI

DAY = 86400
MAX_FILE = 8 * 1024 * 1024


def version_tuple(version):
    if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9]\d{0,5})(\.(0|[1-9]\d{0,5})){2}", version):
        raise ValueError("Expected a stable Semantic Version")
    return tuple(map(int, version.split(".")))


def gh(*arguments):
    try:
        return subprocess.run(["gh", *arguments], check=True, capture_output=True, timeout=60,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"}).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("GitHub release request or attestation verification failed") from error


def fetch(tag, filename, directory, digest=None):
    target = directory / filename
    gh("release", "download", tag, "--repo", REPOSITORY, "--pattern", filename,
       "--dir", str(directory))
    if not target.is_file() or target.stat().st_size > MAX_FILE:
        raise ValueError(f"Missing or oversized release asset {filename}")
    gh("release", "verify-asset", tag, str(target), "--repo", REPOSITORY)
    if digest is not None and sha256(target.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Release digest mismatch for {filename}")
    return target


def manifest(tag, directory, engine):
    path = fetch(tag, MANIFEST, directory)
    doc = json.loads(path.read_bytes())
    if not isinstance(doc, dict):
        raise ValueError("Invalid release manifest")
    if (doc.get("repository"), doc.get("version")) != (REPOSITORY, tag[1:]):
        raise ValueError("Invalid release manifest identity")
    if doc.get("schema") != 1:
        return None
    assets = doc.get("assets")
    if not isinstance(assets, dict) or not all(
        isinstance(assets.get(name), str) and re.fullmatch("[a-f0-9]{64}", assets[name])
        for name in (PACKAGE, XPI)
    ):
        raise ValueError("Invalid release asset digests")
    if (doc.get("engine"), doc.get("wire"), doc.get("bridge"), doc.get("platform")) != (engine, "1.0", 1, "linux"):
        return None
    if doc.get("thunderbirdMin") != 140:
        return None
    return doc


def discover(installed, engine, directory):
    releases = json.loads(gh("api", "--hostname", "github.com", f"repos/{REPOSITORY}/releases?per_page=30"))
    candidates = []
    floor = version_tuple(installed) if installed else (0, 0, 0)
    for record in releases:
        tag = record["tag_name"]
        if record["draft"] or record["prerelease"] or not record.get("immutable") or not tag.startswith("v"):
            continue
        try:
            number = version_tuple(tag[1:])
        except ValueError:
            continue
        if number > floor:
            candidates.append((number, tag, record.get("assets", [])))
    for _, tag, assets in sorted(candidates, key=lambda candidate: candidate[0], reverse=True):
        sizes = {item["name"]: item.get("size") for item in assets if item.get("state") == "uploaded"}
        if not all(type(sizes.get(name)) is int and 0 < sizes[name] <= MAX_FILE
                   for name in (MANIFEST, PACKAGE, XPI)):
            raise ValueError(f"Missing or oversized assets in {tag}")
        doc = manifest(tag, directory, engine)
        if doc:
            return doc
        (directory / MANIFEST).unlink()
    return None


def extract_package(source, destination, installer):
    destination.mkdir(mode=0o700)
    with ZipFile(source) as archive:
        files = archive.infolist()
        if (sorted(info.filename for info in files) != sorted(NATIVE_FILES)
                or sum(info.file_size for info in files) > MAX_FILE):
            raise ValueError("Unexpected native package layout")
        for info in files:
            path = destination / info.filename
            path.parent.mkdir(parents=True, exist_ok=True)
            data = archive.read(info)
            if info.filename in (HOST, "bundle/bin/thunderbird"):
                bind_native(path, data, installer)
            else:
                path.write_bytes(data)


def bind_native(target, data, installer):
    from io import BytesIO

    socket_path = installer.runtime / "bridge.sock"
    if len(os.fsencode(socket_path)) >= 108 or not data.startswith(b"#!/usr/bin/python3 -I\n"):
        raise ValueError("Invalid native entry point or bridge path")
    with ZipFile(BytesIO(data)) as original:
        files = original.infolist()
        if (sum(info.file_size for info in files) > MAX_FILE
                or len({info.filename for info in files}) != len(files)
                or original.read("settings.py") != SETTINGS):
            raise ValueError("Invalid portable native settings")
        settings = f"SOCKET = {str(socket_path)!r}\nTOKEN_FILE = {str(installer.token)!r}\n"
        target.write_bytes(b"#!/usr/bin/python3 -I\n")
        with ZipFile(target, "a") as bound:
            for info in files:
                content = settings.encode() if info.filename == "settings.py" else original.read(info)
                bound.writestr(info, content)
    target.chmod(0o700)


def read_status(path):
    try:
        value = json.loads(optional_bytes(path) or b"{}")
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def run_update(installer, action, scopes, scheduled, interval, automatic=False):
    _, installed = installer.installed()
    state = installer.state / "update-status.json"
    private_dir(installer.state)
    with installer.lock():
        if action == "apply":
            installer.recover()
            _, installed = installer.installed()
        previous = read_status(state)
        now = int(time.time())
        if scheduled and (installer.state / "checks-disabled").exists():
            return
        if scheduled and type(previous.get("nextCheck")) is int and now < previous["nextCheck"]:
            return
        if action == "check":
            try:
                engine = installer.cli("--version").strip().removeprefix("local-api ")
                with tempfile.TemporaryDirectory(dir=installer.state) as directory:
                    doc = discover(installed, engine, Path(directory))
                result = {"installed": installed, "available": doc["version"] if doc else None,
                          "checkedAt": now, "nextCheck": now + interval, "failures": 0}
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                failures = previous.get("failures", 0)
                failures = min(failures + 1, 8) if type(failures) is int and 0 <= failures <= 8 else 1
                result = {"installed": installed, "available": None, "checkedAt": now,
                          "nextCheck": now + min(interval, 900 * 2 ** (failures - 1)),
                          "failures": failures, "error": "release_check_failed"}
            atomic_write(state, json.dumps(result).encode(), 0o600)
            print(json.dumps(result))
            return bool(result["failures"])
    if not shutil.which("thunderbird"):
        raise ValueError("Install Thunderbird before applying a release")
    snap_metadata = Path("/snap/thunderbird/current/meta/snap.yaml")
    if snap_metadata.is_file():
        match = re.search(r"^version:\s*[\x27\x22]?(\d+)\.", snap_metadata.read_text(), re.MULTILINE)
        if match and int(match.group(1)) < 140:
            raise ValueError("Thunderbird 140 or newer is required")
    engine = installer.cli("--version").strip().removeprefix("local-api ")
    with tempfile.TemporaryDirectory(dir=installer.state) as directory:
        root = Path(directory)
        doc = discover(installed, engine, root)
        if not doc:
            print("No newer compatible immutable release.")
            return False
        tag = "v" + doc["version"]
        package = fetch(tag, PACKAGE, root, doc["assets"][PACKAGE])
        xpi = fetch(tag, XPI, root, doc["assets"][XPI])
        dest = root / "native"
        extract_package(package, dest, installer)
        shutil.copyfile(xpi, dest / XPI)
        validate_package(dest, doc["version"])
        pending_xpi = installer.state / f"local-api-thunderbird-{tag}.xpi"
        atomic_write(pending_xpi, xpi.read_bytes(), 0o600)
        approval, _ = installer.installed()
        permissions = json.loads((dest / "bundle/plugin.json").read_bytes())["permissions"]
        current = (json.loads((installer.bundle_path(approval) / "plugin.json").read_bytes())["permissions"]
                   if approval else {})
        added = sorted(permissions.keys() - current.keys())
        if added:
            print("Release defines these additional scopes: " + ", ".join(added))
        if automatic and (not installed or added or version_tuple(installed)[:2] != version_tuple(doc["version"])[:2]):
            print("Manual approval required for this release.")
            return False
        installer.install(dest, None, scopes, True, doc["version"], installed or "")
        atomic_write(state, json.dumps({"installed": doc["version"], "available": None,
                                       "checkedAt": int(time.time()), "failures": 0}).encode(), 0o600)
        print(f"Verified Thunderbird XPI: {pending_xpi}")
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default="local-api")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("version", "status", "doctor"):
        commands.add_parser(name)
    update = commands.add_parser("update").add_subparsers(dest="action", required=True)
    check = update.add_parser("check")
    check.add_argument("--scheduled", action="store_true")
    check.add_argument("--auto-apply", action="store_true", help="Apply eligible patch updates after a scheduled check")
    check.add_argument("--interval-hours", type=int, default=24, choices=range(1, 169), metavar="1–168")
    apply = update.add_parser("apply")
    apply.add_argument("--scope", action="append", default=[], choices=SCOPES)
    update.add_parser("rollback")
    update.add_parser("recover")
    args = parser.parse_args()
    if getattr(args, "auto_apply", False) and not args.scheduled:
        parser.error("--auto-apply requires --scheduled")
    if args.command == "version":
        print(VERSION)
        return
    home = Path.home()
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute() or not runtime.is_dir():
        parser.error("run from a user session with XDG_RUNTIME_DIR set")
    installer = Installer(home, runtime, Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")),
                          Path(os.environ.get("XDG_CONFIG_HOME", home / ".config")), args.engine)
    try:
        if args.command == "status":
            _, installed = installer.installed()
            print(json.dumps({"manager": VERSION, "installed": installed,
                              "update": read_status(installer.state / "update-status.json")}))
        elif args.command == "doctor":
            print(f"Thunderbird command: {'present' if shutil.which('thunderbird') else 'absent'}")
            installer.diagnose()
        elif args.action == "rollback":
            installer.rollback()
        elif args.action == "recover":
            with installer.lock():
                installer.recover()
        else:
            status = installer.state / "update-status.json"
            interval = getattr(args, "interval_hours", 24) * 3600
            failed = run_update(installer, args.action, getattr(args, "scope", []),
                                getattr(args, "scheduled", False), interval)
            result = read_status(status)
            if getattr(args, "auto_apply", False) and failed is False and result.get("available"):
                run_update(installer, "apply", [], False, interval, automatic=True)
            if failed:
                sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError, BadZipFile, subprocess.SubprocessError) as error:
        parser.exit(1, f"Thunderbird update failed: {error}\n")


if __name__ == "__main__":
    main()
