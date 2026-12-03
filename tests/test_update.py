from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from bridge import VERSION
from build import HOST
from release import MANIFEST, PACKAGE, REPOSITORY, SIGNATURE, SIGNER, XPI, release
from tests.test_install import SDK, SimulatedEngine
from http.client import IncompleteRead
from io import BytesIO
from urllib.error import HTTPError, URLError

from update import (
    SignatureError, discover, extract_package, fetch, public_bytes, read_status,
    run_update, verify_manifest, version_tuple,
)


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.dist = Path(temp.name) / "dist"
        release(cls.dist, SDK)
        (cls.dist / SIGNATURE).write_bytes(b"synthetic signature")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installer = SimulatedEngine(self.root)
        self.attested = []
        self.version = VERSION
        self.assets = self.dist

    def fake_public_bytes(self, url, limit, accept):
        self.assertIn(REPOSITORY, url)
        if url.startswith("https://api.github.com/"):
            def record(version, **changes):
                assets = [
                    {"name": name, "size": (self.assets / name).stat().st_size, "state": "uploaded",
                     "digest": "sha256:" + sha256((self.assets / name).read_bytes()).hexdigest()}
                    for name in (MANIFEST, SIGNATURE, PACKAGE, XPI) if (self.assets / name).exists()
                ]
                return {"tag_name": "v" + version, "immutable": True, "draft": False,
                        "prerelease": False, "assets": assets, **changes}
            return json.dumps([
                record("99.0.0", immutable=False), record("9.0.0-beta", prerelease=True),
                record("8.0.0", draft=True), record(self.version), record("0.1.0"),
            ]).encode()
        return (self.assets / url.rsplit("/", 1)[1]).read_bytes()

    def fake_verify(self, manifest, bundle):
        self.assertEqual(bundle.read_bytes(), b"synthetic signature")
        self.attested.append(json.loads(manifest.read_bytes())["version"])

    def test_selects_attested_release_and_refuses_downgrade(self):
        with patch("update.public_bytes", side_effect=self.fake_public_bytes), \
                patch("update.verify_manifest", side_effect=self.fake_verify):
            doc = discover("0.2.0", "0.1.0", self.root)
            self.assertEqual(doc["version"], VERSION)
            self.assertEqual(self.attested, [VERSION])
            self.assertIsNone(discover(VERSION, "0.1.0", self.root))
            self.assertIsNone(discover("0.2.0", "9.0.0", self.root))

    def test_apply_stages_and_verifies_native_and_xpi(self):
        with patch("update.public_bytes", side_effect=self.fake_public_bytes), \
                patch("update.verify_manifest", side_effect=self.fake_verify), \
                patch("update.shutil.which", return_value="/usr/bin/thunderbird"):
            self.assertFalse(run_update(self.installer, "apply", ["accounts.read"], False, 86400))
        approval, installed = self.installer.installed()
        self.assertEqual(installed, VERSION)
        self.assertEqual(approval["approved_scopes"], ["accounts.read"])
        self.assertEqual(self.attested, [VERSION])
        with ZipFile(self.installer.launcher) as adapter:
            self.assertIn(str(self.installer.token).encode(), adapter.read("settings.py"))
        staged = self.installer.state / f"local-api-thunderbird-v{VERSION}.xpi"
        self.assertEqual(staged.read_bytes(), (self.dist / XPI).read_bytes())

    def test_corrupt_metadata_and_offline_failures_back_off(self):
        self.installer.state.mkdir(mode=0o700, parents=True)
        status = self.installer.state / "update-status.json"
        status.write_bytes(b"corrupt")
        status.chmod(0o600)
        with patch("update.public_bytes", side_effect=URLError("offline")) as github:
            self.assertTrue(run_update(self.installer, "check", [], True, 86400))
            self.assertEqual(read_status(status)["failures"], 1)
            self.assertIsNone(run_update(self.installer, "check", [], True, 86400))
            self.assertEqual(github.call_count, 1)
            self.assertTrue(run_update(self.installer, "check", [], False, 86400))
            result = read_status(status)
            self.assertEqual(result["failures"], 2)
            self.assertEqual(result["nextCheck"] - result["checkedAt"], 1800)

    def test_rejects_bad_digest_missing_asset_and_invalid_layout(self):
        with patch("update.public_bytes", side_effect=self.fake_public_bytes), \
                patch("update.verify_manifest", side_effect=self.fake_verify):
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                fetch("v" + VERSION, XPI, self.root, sha256(b"tampered").hexdigest())
        self.assets = self.root
        with patch("update.public_bytes", side_effect=self.fake_public_bytes):
            with self.assertRaisesRegex(ValueError, "Missing"):
                discover("0.2.0", "0.1.0", self.root)
        package = self.root / "bad.zip"
        with ZipFile(package, "w") as archive:
            archive.writestr("../escaped", b"fixture")
        with self.assertRaisesRegex(ValueError, "layout"):
            extract_package(package, self.root / "staging", self.installer)
        self.assertFalse((self.root / "escaped").exists())
        self.assertFalse((self.root / HOST).exists())

    def test_rate_limit_uses_retry_after_and_sends_no_credentials(self):
        def rate_limit(request, timeout):
            self.assertNotIn("Authorization", request.headers)
            raise HTTPError(request.full_url, 429, "rate limited", {"Retry-After": "7200"}, BytesIO())
        with patch("update.build_opener") as opener:
            opener.return_value.open.side_effect = rate_limit
            self.assertTrue(run_update(self.installer, "check", [], True, 86400))
        result = read_status(self.installer.state / "update-status.json")
        self.assertEqual(result["error"], "github_rate_limited")
        self.assertGreaterEqual(result["nextCheck"] - result["checkedAt"], 7200)

    def test_interrupted_response_and_invalid_version(self):
        with patch("update.build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = IncompleteRead(b"partial")
            with self.assertRaisesRegex(ValueError, "Interrupted"):
                public_bytes("https://api.github.com/", 128, "application/json")
        for version in ("0.1.0-beta", "00.1.0", "1.2", "../1.2.3"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                version_tuple(version)
        self.assertGreater(version_tuple("0.10.0"), version_tuple("0.9.9"))

    def test_scheduled_check_caches_verified_assets_and_signature_failure_is_closed(self):
        with patch("update.public_bytes", side_effect=self.fake_public_bytes) as request, \
                patch("update.verify_manifest", side_effect=self.fake_verify):
            self.assertFalse(run_update(self.installer, "check", [], True, 86400))
            self.assertEqual(request.call_count, 5)
            self.assertFalse(run_update(self.installer, "check", [], False, 86400))
            self.assertEqual(request.call_count, 8)
        self.assertIsNone(self.installer.installed()[1])
        with patch("update.public_bytes", side_effect=self.fake_public_bytes), \
                patch("update.verify_manifest", side_effect=SignatureError("invalid signature")):
            self.assertTrue(run_update(self.installer, "check", [], False, 86400))
        status = read_status(self.installer.state / "update-status.json")
        self.assertIsNone(status["available"])
        self.assertEqual(status["error"], "release_signature_failed")

    def test_verifier_requires_the_release_workflow_identity(self):
        manifest = self.dist / MANIFEST
        bundle = self.dist / SIGNATURE
        with patch("update.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["cosign"])) as run:
            with self.assertRaises(SignatureError):
                verify_manifest(manifest, bundle)
        run.assert_called_once_with(
            ["cosign", "verify-blob", str(manifest), "--bundle", str(bundle),
             "--certificate-identity", SIGNER,
             "--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"],
            check=True, capture_output=True, timeout=60,
        )
