#!/usr/bin/env python3
"""Exercise synthetic encrypted-backup retention without touching real backups."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import create_fixture_backup as create


SCRIPT = Path(__file__).with_name("fixture_backup_retention.py")
MARKER = ".ccswitchwb-synthetic-backups"
MARKER_BYTES = b"CCswitchWB synthetic backup directory v1\n"


class RetentionPlanTests(unittest.TestCase):
    def test_keeps_newest_valid_backups_and_protects_invalid_ones(self):
        from fixture_backup_retention import create_plan

        records = [
            {"name": "old.tar.gpg", "eligible": True, "mtime_ns": 10},
            {"name": "newest.tar.gpg", "eligible": True, "mtime_ns": 30},
            {"name": "middle.tar.gpg", "eligible": True, "mtime_ns": 20},
            {"name": "damaged.tar.gpg", "eligible": False, "reason": "invalid"},
        ]
        self.assertEqual(create_plan(records, keep=1), {
            "keep": ["newest.tar.gpg"],
            "excess": ["middle.tar.gpg", "old.tar.gpg"],
            "protected": ["damaged.tar.gpg"],
        })

    def test_rejects_invalid_keep_and_duplicate_names(self):
        from fixture_backup_retention import create_plan

        for keep in (0, -1, 1.5, "1", True):
            with self.subTest(keep=keep), self.assertRaises(ValueError):
                create_plan([], keep=keep)
        records = [
            {"name": "same.tar.gpg", "eligible": True, "mtime_ns": 10},
            {"name": "same.tar.gpg", "eligible": False, "mtime_ns": 20},
        ]
        with self.assertRaises(ValueError):
            create_plan(records, keep=1)


class EmptyDirectoryCLITests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="fixture-retention-test-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.backups = self.base / "backups"
        self.backups.mkdir(mode=0o700)
        self.home = self.base / "recovery"
        self.home.mkdir(mode=0o700)
        self.unrelated = self.backups / "do-not-delete.txt"
        self.unrelated.write_bytes(b"preserve")

    def run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--backup-dir", str(self.backups),
             "--gpg-home", str(self.home), "--keep", "1", *extra],
            capture_output=True, timeout=30,
        )

    def test_missing_marker_fails_without_touching_files(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"synthetic backup marker", result.stderr)
        self.assertEqual(self.unrelated.read_bytes(), b"preserve")

    def test_marked_empty_directory_defaults_to_dry_run(self):
        (self.backups / MARKER).write_bytes(MARKER_BYTES)
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "mode": "dry-run", "keep": [], "excess": [],
            "protected": [MARKER, "do-not-delete.txt"],
            "deleted": [], "failures": [],
        })
        self.assertEqual(self.unrelated.read_bytes(), b"preserve")


class SyntheticFixtureCLITests(unittest.TestCase):
    def setUp(self):
        if not (shutil.which("gpg") and shutil.which("gpgconf")):
            self.skipTest("GnuPG required")
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                probe.bind(b"\0fixture-retention-" + os.urandom(16).hex().encode("ascii"))
            except PermissionError as error:
                raise unittest.SkipTest(
                    "local Unix socket binding is unavailable for GnuPG"
                ) from error
        scratch = tempfile.TemporaryDirectory(prefix="fixture-retention-fixture-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.backups = self.base / "backups"
        self.backups.mkdir(mode=0o700)
        (self.backups / MARKER).write_bytes(MARKER_BYTES)
        self.recovery = self.base / "recovery"
        self.sender = self.base / "sender"
        self.signing = self.base / "signing"
        self.recovery.mkdir(mode=0o700)
        self.sender.mkdir(mode=0o700)
        self.signing.mkdir(mode=0o700)
        self.recipient = self._key()
        public = self.gpg(self.recovery, "--export", self.recipient).stdout
        self.gpg(self.sender, "--import", data=public)
        self.gpg(self.signing, "--pinentry-mode", "loopback", "--passphrase", "",
                 "--quick-generate-key", "Retention Manifest <manifest@invalid.example>",
                 "ed25519", "sign", "1d")
        listing = self.gpg(self.signing, "--with-colons", "--list-keys").stdout
        self.signer = next(line.split(b":")[9].decode() for line in listing.splitlines()
                           if line.startswith(b"fpr:"))
        signer_public = self.gpg(self.signing, "--export", self.signer).stdout
        self.gpg(self.recovery, "--import", data=signer_public)

    def tearDown(self):
        for home in (self.recovery, self.sender, self.signing):
            subprocess.run(["gpgconf", "--homedir", str(home), "--kill", "all"],
                           capture_output=True, timeout=15)

    @staticmethod
    def gpg(home, *args, data=None):
        return subprocess.run(
            ["gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty", *args],
            input=data, capture_output=True, check=True, timeout=30,
        )

    def _key(self):
        self.gpg(self.recovery, "--pinentry-mode", "loopback", "--passphrase", "",
                 "--quick-generate-key", "Retention Test <retention@invalid.example>",
                 "ed25519", "cert", "1d")
        listing = self.gpg(self.recovery, "--with-colons", "--list-keys").stdout
        fingerprint = next(line.split(b":")[9].decode() for line in listing.splitlines()
                           if line.startswith(b"fpr:"))
        self.gpg(self.recovery, "--pinentry-mode", "loopback", "--passphrase", "",
                 "--quick-add-key", fingerprint, "cv25519", "encr", "1d")
        return fingerprint

    def _fixture(self, label):
        fixture = self.base / f"fixture-{label}"
        for name in ("gateway", "web", "media/auths", "media/data"):
            (fixture / name).mkdir(parents=True, exist_ok=True)
        (fixture / ".ccswitchwb-synthetic-fixture").write_bytes(
            b"CCswitchWB synthetic backup fixture v1\n")
        for name, value in {
            "gateway/config.json": b"{}\n",
            "web/bridge.token": b"synthetic-bridge\n",
            "web/permissions.secret": b"synthetic-secret\n",
            "media/config.json": b"{}\n",
        }.items():
            (fixture / name).write_bytes(value)
        db = fixture / "web/permissions.sqlite3"
        database = sqlite3.connect(db)
        try:
            database.execute("PRAGMA journal_mode=WAL")
            database.execute("CREATE TABLE permissions (name TEXT)")
            database.execute("INSERT INTO permissions VALUES ('retention')")
            database.commit()
        finally:
            database.close()
        return fixture

    def _backup(self, mtime_ns):
        output = self.backups / f"fixture-{mtime_ns}.tar.gpg"
        create.create_backup(SimpleNamespace(
            fixture_root=self._fixture(mtime_ns), gpg_home=self.sender,
            recipient=self.recipient, signing_gpg_home=self.signing,
            signer=self.signer, output=output,
        ))
        os.utime(output, ns=(mtime_ns, mtime_ns))
        return output

    def run_cli(self, *extra, home=None, require_signature=True):
        signer_args = ["--signer", self.signer] if require_signature else []
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), "--backup-dir", str(self.backups),
             "--gpg-home", str(home or self.recovery), *signer_args,
             "--keep", "1", *extra],
            capture_output=True, timeout=120,
        )

    def test_dry_run_classifies_valid_invalid_and_unrelated_files(self):
        old = self._backup(100)
        newest = self.backups / "fixture-20000102T000000Z.tar.gpg"
        newest.write_bytes(old.read_bytes())
        os.utime(newest, ns=(200, 200))
        damaged = self.backups / "damaged.tar.gpg"
        damaged.write_bytes(b"not an encrypted backup")
        unrelated = self.backups / "notes.txt"
        unrelated.write_bytes(b"retain")

        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "dry-run")
        self.assertEqual(report["keep"], [newest.name])
        self.assertEqual(report["excess"], [old.name])
        self.assertEqual(report["protected"], [MARKER, damaged.name, unrelated.name])
        self.assertEqual(report["deleted"], [])
        self.assertEqual(report["failures"], [])
        for path in (old, newest, damaged, unrelated):
            self.assertTrue(path.exists(), path.name)

    def test_backup_that_cannot_be_verified_is_never_deleted(self):
        backup = self._backup(100)
        wrong_home = self.base / "wrong-key"
        wrong_home.mkdir(mode=0o700)

        result = self.run_cli("--apply", home=wrong_home)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["keep"], [])
        self.assertEqual(report["excess"], [])
        self.assertEqual(report["protected"], [MARKER, backup.name])
        self.assertEqual(report["deleted"], [])
        self.assertTrue(backup.exists())

    def test_apply_protects_backups_signed_by_an_untrusted_fingerprint(self):
        old = self._backup(100)
        newest = self._backup(200)
        result = self.run_cli("--apply", "--signer", "A" * 40)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertCountEqual(report["protected"], [MARKER, old.name, newest.name])
        self.assertEqual(report["deleted"], [])
        self.assertTrue(old.exists())
        self.assertTrue(newest.exists())

    def test_apply_rejects_malformed_signer(self):
        result = self.run_cli("--apply", "--signer", "not-a-fingerprint")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(b"signer must be a full fingerprint", result.stderr)

    def test_apply_protects_unsigned_legacy_backup_when_signer_is_required(self):
        fixture = self._fixture("legacy")
        snapshots = self.base / "snapshots"
        snapshots.mkdir(mode=0o700)
        legacy = self.backups / "legacy.tar.gpg"
        with create.open_directory(self.sender, "invalid test keyring") as sender:
            command, recipient = create.gpg_recipient(self.sender, sender, self.recipient)
        with create.open_directory(fixture, "invalid test fixture") as root:
            device = os.fstat(root).st_dev
            with create.fixture_dir(root, "web", device) as web:
                create.snapshot_sqlite(web, device, snapshots)
            with legacy.open("xb") as ciphertext:
                create.encrypt_archive(command, recipient, ciphertext, root, device, snapshots)
        os.utime(legacy, ns=(100, 100))
        original = legacy.read_bytes()

        permissive = self.run_cli(require_signature=False)
        self.assertEqual(permissive.returncode, 0, permissive.stderr)
        self.assertEqual(json.loads(permissive.stdout)["keep"], [legacy.name])

        signed = self._backup(200)
        result = self.run_cli("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "mode": "apply",
            "keep": [signed.name],
            "excess": [],
            "protected": [MARKER, legacy.name],
            "deleted": [],
            "failures": [],
        })
        self.assertEqual(legacy.read_bytes(), original)

    def test_apply_deletes_only_verified_excess(self):
        old = self._backup(100)
        newest = self._backup(200)
        damaged = self.backups / "damaged.tar.gpg"
        damaged.write_bytes(b"not an encrypted backup")
        unrelated = self.backups / "notes.txt"
        unrelated.write_bytes(b"retain")

        result = self.run_cli("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["mode"], "apply")
        self.assertEqual(report["keep"], [newest.name])
        self.assertEqual(report["excess"], [old.name])
        self.assertEqual(report["protected"], [MARKER, damaged.name, unrelated.name])
        self.assertEqual(report["deleted"], [old.name])
        self.assertEqual(report["failures"], [])
        self.assertFalse(old.exists())
        for path in (newest, damaged, unrelated, self.backups / MARKER):
            self.assertTrue(path.exists(), path.name)

        second = self.run_cli("--apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        repeat = json.loads(second.stdout)
        self.assertEqual(repeat["keep"], [newest.name])
        self.assertEqual(repeat["excess"], [])
        self.assertEqual(repeat["deleted"], [])


if __name__ == "__main__":
    unittest.main()
