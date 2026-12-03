"""Build the Local API bundle, standalone native host, and Thunderbird XPI."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from bridge import VERSION

ROOT = Path(__file__).resolve().parent
HOST = "com.knittingcode.local_api_thunderbird"


SCOPES = {
    "mail.messages.open": "Open selected messages in Thunderbird",
    "mail.messages.write": "Change read status of selected messages",
    "accounts.read": "Read Thunderbird connection status and account summaries",
    "mail.folders.read": "Read folder names and counts for opted-in accounts",
    "mail.messages.read": "Read unread totals and opted-in message metadata",
    "mail.events.read": "Subscribe to Thunderbird connection, unread, and message state events",
}


def archive_files(target, source, interpreter=None):
    if interpreter:
        target.write_bytes(f"#!{interpreter}\n".encode())
    with ZipFile(target, "a" if interpreter else "w") as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                info = ZipInfo(path.relative_to(source).as_posix())
                info.external_attr = 0o644 << 16
                archive.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)
    if interpreter:
        target.chmod(0o700)


def validate_package(destination, version=VERSION):
    bundle = destination / "bundle"
    manifest = json.loads((bundle / "plugin.json").read_bytes())
    contract = bundle / "openapi.json"
    if (manifest["release"] != version or manifest["wireVersions"] != ["1.0"]
            or manifest["pluginId"] != "thunderbird" or manifest["manifestVersion"] != 1
            or manifest["executable"] != "bin/thunderbird" or manifest["contract"]["path"] != "openapi.json"
            or hashlib.sha256(contract.read_bytes()).hexdigest() != manifest["contract"]["sha256"]):
        raise ValueError("Invalid bundle manifest or contract digest")
    for path in (destination / HOST, bundle / "bin/thunderbird",
                 destination / "local-api-thunderbird.xpi"):
        with ZipFile(path) as archive:
            members = archive.infolist()
            if (sum(item.file_size for item in members) > 8 * 1024 * 1024
                    or len({item.filename for item in members}) != len(members)
                    or archive.testzip() is not None):
                raise ValueError(f"Corrupt archive: {path.name}")
            if path.suffix == ".xpi":
                extension = json.loads(archive.read("manifest.json"))
                if (extension["version"] != version or extension["manifest_version"] != 2
                        or extension["browser_specific_settings"]["gecko"]["id"]
                        != "local-api-thunderbird@knittingcode"
                        or extension["browser_specific_settings"]["gecko"].get("strict_min_version") != "140.0"
                        or set(extension.get("optional_permissions", ())) != {"messagesUpdate"}
                        or set(extension["permissions"]) != {"accountsRead", "messagesRead", "nativeMessaging", "storage"}):
                    raise ValueError("Invalid extension manifest")
                for name in (*extension["background"]["scripts"], extension["options_ui"]["page"],
                             extension["browser_action"]["default_popup"]):
                    archive.getinfo(name)
            else:
                archive.getinfo("__main__.py")
                if path.parent == bundle / "bin" and archive.read("contract/openapi.json") != contract.read_bytes():
                    raise ValueError("Worker contract does not match bundle")


def build(destination, sdk, bridge_dir, token_file):
    socket_path = bridge_dir / "bridge.sock"
    if len(os.fsencode(socket_path)) >= 108:
        raise ValueError(f"Unix socket path is too long: {socket_path}")
    if not (sdk / "local_api_sdk" / "__init__.py").is_file():
        raise ValueError(f"Local API SDK source missing from {sdk}")

    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    bundle = destination / "bundle"
    (bundle / "bin").mkdir(parents=True)
    contract = (ROOT / "openapi.json").read_bytes()
    (bundle / "openapi.json").write_bytes(contract)
    manifest = {
        "manifestVersion": 1,
        "pluginId": "thunderbird",
        "release": VERSION,
        "wireVersions": ["1.0"],
        "executable": "bin/thunderbird",
        "contract": {"path": "openapi.json", "sha256": hashlib.sha256(contract).hexdigest()},
        "permissions": SCOPES,
    }
    (bundle / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n")

    for module, target in (("adapter", destination / HOST), ("worker", bundle / "bin/thunderbird")):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            for name in ("bridge.py", f"{module}.py"):
                shutil.copyfile(ROOT / name, source / name)
            (source / "settings.py").write_text(
                f"SOCKET = {str(socket_path)!r}\nTOKEN_FILE = {str(token_file)!r}\n"
            )
            if module == "worker":
                for name in ("event_channel.py", "mail_data.py"):
                    shutil.copyfile(ROOT / name, source / name)
                shutil.copytree(sdk / "local_api_sdk", source / "local_api_sdk",
                                ignore=shutil.ignore_patterns("__pycache__"))
                resource = source / "contract"
                resource.mkdir()
                (resource / "__init__.py").touch()
                (resource / "openapi.json").write_bytes(contract)
            (source / "__main__.py").write_text(f"from {module} import main\nmain()\n")
            archive_files(target, source, "/usr/bin/python3 -I")

    extension = ROOT / "extension"
    extension_manifest = json.loads((extension / "manifest.json").read_bytes())
    if extension_manifest["version"] != VERSION:
        raise ValueError("extension and plugin versions differ")
    archive_files(destination / "local-api-thunderbird.xpi", extension)
    validate_package(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--sdk", type=Path, default=ROOT.parent / "local-api-sdk")
    parser.add_argument("--bridge-dir", type=Path, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    build(args.destination.resolve(), args.sdk.resolve(), args.bridge_dir.resolve(),
          args.token_file.resolve())


if __name__ == "__main__":
    main()
