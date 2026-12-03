from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from build import HOST, ROOT
from install import Installer, atomic_write

SDK = ROOT.parent / "local-api-sdk"


class SimulatedEngine(Installer):
    def __init__(self, base):
        super().__init__(base / "home", base / "run", base / "data", base / "config")
        self.registrations = 0
        self.fail_release = None

    def cli(self, *args):
        if args == ("--version",):
            return "local-api 0.1.0"
        if args == ("plugins", "disable", "thunderbird"):
            approval, _ = self.installed()
            self.store(approval | {"enabled": False})
            return ""
        raise AssertionError(args)

    def store(self, approval):
        self.approval.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.approval, json.dumps(approval).encode(), 0o600)

    def register(self, bundle, scopes, alias):
        from shutil import copytree
        manifest = (bundle / "plugin.json").read_bytes()
        executable = bundle / "bin/thunderbird"
        approval = {
            "id": "thunderbird", "manifest_sha256": sha256(manifest).hexdigest(),
            "executable_sha256": sha256(executable.read_bytes()).hexdigest(),
            "approved_scopes": sorted(scopes), "alias": alias, "enabled": True,
        }
        target = self.bundle_path(approval)
        if not target.exists():
            copytree(bundle, target)
        self.store(approval)
        self.registrations += 1

    def wait_ready(self, version, enabled=True):
        if version == self.fail_release:
            raise ValueError("synthetic readiness failure")
        approval, release = self.installed()
        if release != version or approval["enabled"] != enabled:
            raise AssertionError((release, approval))


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.installer = SimulatedEngine(self.root)
        legacy = self.root / "legacy"
        (legacy / "bin").mkdir(parents=True)
        (legacy / "plugin.json").write_text('{"release":"0.1.0"}')
        (legacy / "bin/thunderbird").write_bytes(b"synthetic old worker")
        self.installer.register(legacy, ["accounts.read"], True)
        self.original = self.installer.installed()[0]
        self.installer.state.mkdir(mode=0o700, parents=True)
        self.installer.host.parent.mkdir(parents=True)
        atomic_write(self.installer.launcher, b"synthetic old adapter", 0o700)
        atomic_write(self.installer.host, b'{"name":"old"}', 0o600)
        atomic_write(self.installer.token, b"a" * 64 + b"\n", 0o600)
        self.destination = self.root / "dist"

    def test_upgrade_explicit_scopes_idempotency_and_native_rollback(self):
        installer = self.installer
        installer.install(self.destination, SDK, ["mail.messages.read"], False)
        self.assertEqual(installer.installed()[0], self.original)
        installer.install(self.destination, SDK, ["mail.messages.read"], True)
        approval, release = installer.installed()
        self.assertEqual(release, "0.3.0")
        self.assertEqual(approval["approved_scopes"], ["accounts.read", "mail.messages.read"])
        self.assertEqual(installer.launcher.read_bytes(), (self.destination / HOST).read_bytes())
        registrations = installer.registrations
        installer.install(self.destination, SDK, [], True)
        self.assertEqual(installer.registrations, registrations)
        installer.rollback()
        self.assertEqual(installer.installed()[0], self.original)
        self.assertEqual(installer.launcher.read_bytes(), b"synthetic old adapter")
        self.assertEqual(installer.host.read_bytes(), b'{"name":"old"}')
        self.assertEqual(installer.token.read_bytes(), b"a" * 64 + b"\n")
        self.assertEqual(installer.token.stat().st_mode & 0o777, 0o600)

    def test_failed_upgrade_restores_previous_registration(self):
        self.installer.fail_release = "0.3.0"
        with self.assertRaisesRegex(ValueError, "synthetic readiness failure"):
            self.installer.install(self.destination, SDK, [], True)
        self.assertEqual(self.installer.installed()[0], self.original)
        self.assertFalse(self.installer.journal.exists())

    def test_interrupted_upgrade_is_recoverable(self):
        installer = self.installer
        backup = installer.snapshot(self.original, "0.1.0")
        atomic_write(installer.journal, json.dumps(backup).encode(), 0o600)
        atomic_write(installer.launcher, b"partially replaced adapter", 0o700)
        installer.install(self.destination, SDK, [], False)
        self.assertEqual(installer.launcher.read_bytes(), b"synthetic old adapter")
        self.assertFalse(installer.journal.exists())

    def test_failed_fresh_install_removes_only_new_approval(self):
        installer = SimulatedEngine(self.root / "fresh")
        installer.fail_release = "0.3.0"
        with self.assertRaisesRegex(ValueError, "synthetic readiness failure"):
            installer.install(self.destination, SDK, ["mail.messages.write"], True)
        self.assertEqual(installer.installed(), (None, None))
        self.assertFalse(installer.launcher.exists())
        self.assertFalse(installer.journal.exists())
        self.assertTrue(installer.token.is_file())
