"""Build the portable, versioned GitHub release assets."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile
import tomllib

from bridge import VERSION
from build import HOST, ROOT, archive_files, build

PACKAGE = "thunderbird-linux.zip"
XPI = "local-api-thunderbird.xpi"
MANIFEST = "release-manifest.json"
SIGNATURE = "release-manifest.sigstore.json"
MANAGER = "local-api-thunderbird"
REPOSITORY = "knittingcode/local-api-plugin-thunderbird"
SIGNER = f"https://github.com/{REPOSITORY}/.github/workflows/ci.yml@refs/heads/main"
SETTINGS = b"SOCKET = '/local-api-thunderbird/bridge.sock'\nTOKEN_FILE = '/local-api-thunderbird/bridge-token'\n"
NATIVE_FILES = (HOST, "bundle/plugin.json", "bundle/openapi.json", "bundle/bin/thunderbird")


def release(destination, sdk, source_commit=None):
    if source_commit is not None and not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise ValueError("Expected the full source commit SHA")
    sdk_version = tomllib.loads((sdk / "pyproject.toml").read_text())["project"]["version"]
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        package = root / "package"
        build(package, sdk, Path("/local-api-thunderbird"), Path("/local-api-thunderbird/bridge-token"))
        shutil.move(package / XPI, destination / XPI)
        archive_files(destination / PACKAGE, package)
        manager = root / "manager"
        manager.mkdir()
        for module in ("update", "release", "install", "build", "bridge"):
            shutil.copyfile(ROOT / f"{module}.py", manager / f"{module}.py")
        (manager / "__main__.py").write_text("from update import main\nmain()\n")
        archive_files(destination / MANAGER, manager, "/usr/bin/python3 -I")
    if source_commit is not None:
        (destination / "SOURCE_COMMIT").write_text(source_commit + "\n")
    for filename in ("CHANGELOG.md", "docs/updates.md", "systemd/local-api-thunderbird-update.service",
                     "systemd/local-api-thunderbird-update.timer"):
        shutil.copyfile(ROOT / filename, destination / Path(filename).name)
    assets = {path.name: sha256(path.read_bytes()).hexdigest() for path in sorted(destination.iterdir())}
    manifest = {
        "schema": 1, "repository": REPOSITORY, "version": VERSION,
        "engine": "0.1.0", "sdk": sdk_version, "wire": "1.0", "bridge": 1,
        "thunderbirdMin": 140, "platform": "linux", "assets": assets,
    }
    if source_commit is not None:
        manifest["sourceCommit"] = source_commit
    (destination / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
    assets[MANIFEST] = sha256((destination / MANIFEST).read_bytes()).hexdigest()
    (destination / "SHA256SUMS").write_text("".join(f"{digest}  {name}\n" for name, digest in sorted(assets.items())))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--sdk", type=Path, default=ROOT.parent / "local-api-sdk")
    parser.add_argument("--source-commit")
    args = parser.parse_args()
    release(args.destination, args.sdk, args.source_commit)
