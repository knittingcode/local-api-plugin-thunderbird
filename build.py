"""Build the Local API bundle, standalone native host, and Thunderbird XPI."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipapp
from zipfile import ZIP_DEFLATED, ZipFile

from bridge import VERSION

ROOT = Path(__file__).resolve().parent
HOST = "com.knittingcode.local_api_thunderbird"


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
        "permissions": {"accounts.read": "Read Thunderbird connection status and account summaries"},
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
                shutil.copytree(sdk / "local_api_sdk", source / "local_api_sdk",
                                ignore=shutil.ignore_patterns("__pycache__"))
                resource = source / "contract"
                resource.mkdir()
                (resource / "__init__.py").touch()
                (resource / "openapi.json").write_bytes(contract)
            zipapp.create_archive(source, target, interpreter="/usr/bin/python3 -I",
                                  main=f"{module}:main", compressed=True)

    extension = ROOT / "extension"
    extension_manifest = json.loads((extension / "manifest.json").read_bytes())
    if extension_manifest["version"] != VERSION:
        raise ValueError("extension and plugin versions differ")
    with ZipFile(destination / "local-api-thunderbird.xpi", "w", ZIP_DEFLATED) as archive:
        for path in sorted(extension.iterdir()):
            archive.write(path, path.name)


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
