from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from bridge import VERSION
from build import HOST
from release import MANIFEST, PACKAGE, REPOSITORY, XPI, release
from tests.test_install import SDK, SimulatedEngine
from update import discover, extract_package, fetch, read_status, run_update


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.dist = Path(temp.name) / "dist"
        release(cls.dist, SDK)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installer = SimulatedEngine(self.root)
        self.attested = []
        self.version = VERSION
        self.assets = self.dist

    def fake_gh(self, *args):
        if args[0] == "api":
            def record(version, **changes):
                assets = [{"name": name, "size": (self.assets / name).stat().st_size, "state": "uploaded"}
                          for name in (MANIFEST, PACKAGE, XPI) if (self.assets / name).exists()]
                return {"tag_name": "v" + version, "immutable": True, "draft": False,
                        "prerelease": False, "assets": assets, **changes}
            return json.dumps([
                record("99.0.0", immutable=False), record("9.0.0-beta", prerelease=True),
                record("8.0.0", draft=True), record(self.version), record("0.1.0"),
            ]).encode()
        operation, tag = args[1:3]
        self.assertIn(REPOSITORY, args)
        if operation == "download":
            filename = args[args.index("--pattern") + 1]
            directory = Path(args[args.index("--dir") + 1])
            (directory / filename).write_bytes((self.assets / filename).read_bytes())
        else:
            self.assertEqual(operation, "verify-asset")
            self.attested.append((tag, Path(args[3]).name))

    def test_selects_attested_release_and_refuses_downgrade(self):
        with patch("update.gh", side_effect=self.fake_gh):
            doc = discover("0.2.0", "0.1.0", self.root)
            self.assertEqual(doc["version"], VERSION)
            self.assertEqual(self.attested, [("v" + VERSION, MANIFEST)])
            self.assertIsNone(discover(VERSION, "0.1.0", self.root))
            self.assertIsNone(discover("0.2.0", "9.0.0", self.root))

    def test_apply_stages_and_verifies_native_and_xpi(self):
        with patch("update.gh", side_effect=self.fake_gh), patch("update.shutil.which", return_value="/usr/bin/thunderbird"):
            self.assertFalse(run_update(self.installer, "apply", ["accounts.read"], False, 86400))
        approval, installed = self.installer.installed()
        self.assertEqual(installed, VERSION)
        self.assertEqual(approval["approved_scopes"], ["accounts.read"])
        self.assertEqual({name for _, name in self.attested}, {MANIFEST, PACKAGE, XPI})
        with ZipFile(self.installer.launcher) as adapter:
            self.assertIn(str(self.installer.token).encode(), adapter.read("settings.py"))
        staged = self.installer.state / f"local-api-thunderbird-v{VERSION}.xpi"
        self.assertEqual(staged.read_bytes(), (self.dist / XPI).read_bytes())

    def test_corrupt_metadata_and_authentication_failures_back_off(self):
        self.installer.state.mkdir(mode=0o700, parents=True)
        status = self.installer.state / "update-status.json"
        status.write_bytes(b"corrupt")
        status.chmod(0o600)
        with patch("update.gh", side_effect=ValueError("private authentication denied")) as github:
            self.assertTrue(run_update(self.installer, "check", [], True, 86400))
            self.assertEqual(read_status(status)["failures"], 1)
            self.assertIsNone(run_update(self.installer, "check", [], True, 86400))
            self.assertEqual(github.call_count, 1)
            self.assertTrue(run_update(self.installer, "check", [], False, 86400))
            result = read_status(status)
            self.assertEqual(result["failures"], 2)
            self.assertEqual(result["nextCheck"] - result["checkedAt"], 1800)

    def test_rejects_bad_digest_missing_asset_and_invalid_layout(self):
        with patch("update.gh", side_effect=self.fake_gh):
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                fetch("v" + VERSION, XPI, self.root, sha256(b"tampered").hexdigest())
        with patch("update.gh", return_value=b""):
            with self.assertRaisesRegex(ValueError, "Missing"):
                fetch("v" + VERSION, PACKAGE, self.root)
        package = self.root / "bad.zip"
        with ZipFile(package, "w") as archive:
            archive.writestr("../escaped", b"fixture")
        with self.assertRaisesRegex(ValueError, "layout"):
            extract_package(package, self.root / "staging", self.installer)
        self.assertFalse((self.root / "escaped").exists())
        self.assertFalse((self.root / HOST).exists())
