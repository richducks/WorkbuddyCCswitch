#!/usr/bin/env python3
"""Exercise production-shaped backups with synthetic data only."""

from contextlib import closing
import hashlib
import importlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from typing import ClassVar

import fixture_backup_manifest as manifest
import create_fixture_backup as fixture
import restore_fixture_backup as restore
import test_restore_fixture_backup as fixture_tests

create_db = fixture_tests.create_db


class ProductionManifestTests(unittest.TestCase):
    def test_production_profile_is_distinct_and_explicitly_required(self):
        payload = b"a" * 64 + b"  web/permissions.sqlite3\n"
        build = getattr(manifest, "build_production_manifest", None)
        self.assertIsNotNone(build, "production manifest profile is missing")
        document = build(payload, file_count=1, directory_count=2)
        parsed = manifest.parse_manifest(
            document, expected_format="ccswitchwb-production-backup")
        self.assertEqual(parsed, {
            "format": "ccswitchwb-production-backup",
            "schema_version": 1,
            "archive_version": 3,
            "payload_files": 1,
            "payload_directories": 2,
            "payload_manifest_bytes": len(payload),
            "payload_manifest_sha256": hashlib.sha256(payload).hexdigest(),
        })
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_manifest(document)


class ProductionArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="production-backup-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        with closing(create_db(self.base / "permissions.sqlite3")) as database:
            database.execute("PRAGMA journal_mode=DELETE")
        with closing(create_db(self.base / "usage.sqlite3", table="usage_events")) as database:
            database.execute("PRAGMA journal_mode=DELETE")
        self.files = {
            "gateway/config.json": b'{"synthetic":true}\n',
            "gateway/.disabled/account.json": b"synthetic disabled credential\n",
            "web/bridge.token": b"synthetic bridge\n",
            "web/permissions.secret": b"synthetic permissions\n",
            "web/permissions.sqlite3": (self.base / "permissions.sqlite3").read_bytes(),
            "web/usage_ledger.db": (self.base / "usage.sqlite3").read_bytes(),
            "media/config.json": b"{}\n",
            "media/auths/account.json.bak": b"synthetic auth backup\n",
            "media/data/request-log.json": b"synthetic business audit\n",
        }
        self.directories = (
            "gateway", "gateway/.disabled", "web", "media", "media/auths",
            "media/auths/empty", "media/data",
        )

    def plaintext(self, files=None, directories=None):
        if files is None:
            files = self.files
        if directories is None:
            directories = self.directories
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w") as archive:
            for name in directories:
                member = tarfile.TarInfo(name)
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            for name, value in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
            sums = b"".join(
                f"{hashlib.sha256(value).hexdigest()}  {name}\n".encode()
                for name, value in files.items())
            member = tarfile.TarInfo("SHA256SUMS")
            member.size = len(sums)
            archive.addfile(member, io.BytesIO(sums))
        return output.getvalue()

    def test_production_shape_preserves_unknown_files_and_empty_directories(self):
        stage = getattr(restore, "stage_production_archive", None)
        self.assertIsNotNone(stage, "production archive staging profile is missing")
        candidate = self.base / "candidate"
        candidate.mkdir()
        stats = stage(io.BytesIO(self.plaintext()), candidate)
        self.assertEqual(stats["file_count"], len(self.files))
        self.assertEqual(
            (candidate / "media/data/request-log.json").read_bytes(),
            self.files["media/data/request-log.json"])
        self.assertTrue((candidate / "media/auths/empty").is_dir())

    def test_production_shape_requires_the_authoritative_usage_ledger(self):
        files = self.files.copy()
        del files["web/usage_ledger.db"]
        candidate = self.base / "missing-usage"
        candidate.mkdir()
        with self.assertRaisesRegex(restore.RestoreError, "required archive"):
            restore.stage_production_archive(io.BytesIO(self.plaintext(files=files)), candidate)

    def test_production_shape_rejects_excluded_runtime_and_export_files(self):
        excluded = (
            "gateway/logs", "gateway/.manual-checkin.lock",
            "web/cc-switch-export.db", "web/cc-switch-export.db-wal",
            "web/cc-switch-export.db-shm", "web/cc-switch-export.db-journal",
        )
        for name in excluded:
            with self.subTest(name=name):
                files = self.files.copy()
                directories = self.directories
                if name == "gateway/logs":
                    directories = (*directories, name)
                else:
                    files[name] = b"must not enter production archive"
                candidate = self.base / ("reserved-" + hashlib.sha256(name.encode()).hexdigest()[:8])
                candidate.mkdir()
                with self.assertRaisesRegex(restore.RestoreError, "reserved"):
                    restore.stage_production_archive(
                        io.BytesIO(self.plaintext(files=files, directories=directories)), candidate)


class ProductionSourceCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="production-writer-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.deployment = self.base / "deployment"
        gateway = self.deployment / "data/gateway"
        web = self.deployment / "data/web"
        media = self.deployment / "wb2api-panel"
        for directory in (
            gateway / ".disabled", gateway / "logs", web,
            media / "auths/empty", media / "data",
        ):
            directory.mkdir(parents=True, exist_ok=True)
        for path, value in {
            gateway / "config.json": b"{}\n",
            gateway / ".disabled/account.json": b"disabled credential\n",
            gateway / ".manual-checkin.lock": b"runtime lock\n",
            gateway / "logs/app.log": b"runtime log\n",
            web / "bridge.token": b"bridge\n",
            web / "permissions.secret": b"permissions\n",
            web / "cc-switch-export.db": b"disposable export\n",
            web / "cc-switch-export.db-wal": b"disposable export wal\n",
            media / "config.json": b"{}\n",
            media / "auths/account.json.bak": b"auth backup\n",
            media / "data/request-log.json": b"business audit\n",
            media / "unrelated.log": b"not in backup scope\n",
        }.items():
            path.write_bytes(value)
        self.permissions = create_db(web / "permissions.sqlite3")
        self.usage = create_db(web / "usage_ledger.db", table="usage_events")
        self.addCleanup(self.permissions.close)
        self.addCleanup(self.usage.close)

    def write(self, *, signing=None):
        production = importlib.import_module("create_production_backup")
        snapshots = self.base / "snapshots"
        snapshots.mkdir()
        output = io.BytesIO()
        options = {} if signing is None else {"signing": signing}
        with fixture.open_directory(self.deployment, "invalid test root") as root:
            device = os.fstat(root).st_dev
            with fixture.fixture_dir(root, "data", device) as data:
                with fixture.fixture_dir(data, "gateway", device) as gateway:
                    with fixture.fixture_dir(data, "web", device) as web:
                        production.snapshot_sqlite(web, device, snapshots)
                        with fixture.fixture_dir(root, "wb2api-panel", device) as media:
                            production.write_archive(
                                gateway, web, media, device, snapshots, output, **options)
        return output


class ProductionWriterTests(ProductionSourceCase):
    def test_writer_maps_layout_and_excludes_only_explicit_runtime_scope(self):
        output = self.write()
        with tarfile.open(fileobj=io.BytesIO(output.getvalue()), mode="r:") as archive:
            names = set(archive.getnames())
        self.assertIn("gateway/.disabled/account.json", names)
        self.assertIn("media/data/request-log.json", names)
        self.assertIn("media/auths/empty", names)
        self.assertNotIn("gateway/logs", names)
        self.assertNotIn("gateway/.manual-checkin.lock", names)
        self.assertNotIn("web/cc-switch-export.db", names)
        self.assertNotIn("web/cc-switch-export.db-wal", names)
        self.assertNotIn("media/unrelated.log", names)
        self.assertNotIn("web/permissions.sqlite3-wal", names)
        candidate = self.base / "candidate"
        candidate.mkdir()
        stats = restore.stage_production_archive(io.BytesIO(output.getvalue()), candidate)
        self.assertEqual(stats["file_count"], 9)

    def test_writer_excludes_unix_sockets(self):
        path = self.deployment / "data/gateway/gateway.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            previous = os.getcwd()
            try:
                os.chdir(path.parent)
                listener.bind(path.name)
            finally:
                os.chdir(previous)
            try:
                output = self.write()
            except fixture.BackupError as error:
                self.fail(f"Unix socket was not excluded: {error}")
        with tarfile.open(fileobj=io.BytesIO(output.getvalue()), mode="r:") as archive:
            self.assertNotIn("gateway/gateway.sock", archive.getnames())

    def test_production_snapshot_requires_both_databases(self):
        self.usage.close()
        web_path = self.deployment / "data/web"
        for name in ("usage_ledger.db", "usage_ledger.db-wal", "usage_ledger.db-shm"):
            (web_path / name).unlink(missing_ok=True)
        production = importlib.import_module("create_production_backup")
        snapshot = getattr(production, "snapshot_sqlite", None)
        if snapshot is None:
            self.fail("production SQLite snapshot policy is missing")
        snapshots = self.base / "incomplete-snapshots"
        snapshots.mkdir()
        with fixture.open_directory(self.deployment, "invalid test root") as root:
            device = os.fstat(root).st_dev
            with fixture.fixture_dir(root, "data", device) as data:
                with fixture.fixture_dir(data, "web", device) as web:
                    with self.assertRaises(fixture.BackupError):
                        snapshot(web, device, snapshots)


@unittest.skipUnless(sys.platform == "linux" and shutil.which("gpg") and shutil.which("gpgconf"),
                     "GnuPG on Linux required")
class ProductionGPGCase(ProductionSourceCase):
    recovery: ClassVar[Path]
    sender: ClassVar[Path]
    signing: ClassVar[Path]
    wrong_home: ClassVar[Path]
    recipient: ClassVar[str]
    signer: ClassVar[str]
    wrong_signer: ClassVar[str]
    gpg = staticmethod(fixture_tests.GPGRestoreTests.gpg)
    generate_key = classmethod(fixture_tests.GPGRestoreTests.generate_key.__func__)

    @classmethod
    def setUpClass(cls):
        fixture_tests.GPGRestoreTests.setUpClass.__func__(cls)


class ProductionSigningTests(ProductionGPGCase):
    def test_writer_emits_a_signed_production_manifest(self):
        try:
            output = self.write(signing=(self.signing, self.signer))
        except TypeError as error:
            self.fail(f"production signing interface is missing: {error}")
        candidate = self.base / "signed-candidate"
        candidate.mkdir()
        stats = restore.stage_production_archive(io.BytesIO(output.getvalue()), candidate)
        self.assertTrue(stats["signed_trailer"])
        document = (candidate / restore.METADATA).read_bytes()
        parsed = manifest.parse_manifest(
            document, expected_format=manifest.PRODUCTION_FORMAT)
        self.assertEqual(parsed["archive_version"], 3)
        manifest.verify_detached(
            self.recovery, self.signer, candidate / restore.METADATA,
            candidate / restore.SIGNATURE)
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_manifest(document)


class ProductionCLITests(ProductionGPGCase):
    def run_writer(self, ciphertext, *, acknowledge=True):
        writer = Path(__file__).resolve().with_name("create_production_backup.py")
        command = [
            sys.executable, "-B", str(writer),
            "--deployment-root", str(self.deployment),
            "--gpg-home", str(self.sender), "--recipient", self.recipient,
            "--signing-gpg-home", str(self.signing), "--signer", self.signer,
            "--output", str(ciphertext),
        ]
        if acknowledge:
            command.append("--acknowledge-production-source")
        return subprocess.run(command, capture_output=True, timeout=30)

    def run_restore(self, ciphertext, target, signer=None):
        reader = Path(__file__).resolve().with_name("restore_production_backup.py")
        return subprocess.run(
            [sys.executable, "-B", str(reader), "--input", str(ciphertext),
             "--gpg-home", str(self.recovery), "--signer", signer or self.signer,
             "--target-dir", str(target)], capture_output=True, timeout=30)

    def test_cli_publishes_private_ciphertext_and_restores_to_a_new_target(self):
        output_dir = self.base / "private-output"
        output_dir.mkdir(mode=0o700)
        ciphertext = output_dir / "production.tar.gpg"
        result = self.run_writer(ciphertext)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(ciphertext.is_file(), "production ciphertext was not published")
        info = ciphertext.stat()
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)
        self.assertEqual(list(output_dir.iterdir()), [ciphertext])

        target = self.base / "new-restore-target"
        result = self.run_restore(ciphertext, target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (target / "media/data/request-log.json").read_bytes(), b"business audit\n")
        self.assertTrue((target / "media/auths/empty").is_dir())
        self.assertFalse((target / "gateway/.manual-checkin.lock").exists())
        self.assertFalse((target / "web/cc-switch-export.db").exists())
        for name, table in (
            ("permissions.sqlite3", "permissions"),
            ("usage_ledger.db", "usage_events"),
        ):
            uri = (target / "web" / name).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as database:
                self.assertEqual(database.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(
                    database.execute(f"SELECT name FROM {table}").fetchall(),
                    [("committed-in-wal",)])

    def test_cli_requires_explicit_production_acknowledgement(self):
        output_dir = self.base / "ack-output"
        output_dir.mkdir(mode=0o700)
        ciphertext = output_dir / "production.tar.gpg"
        result = self.run_writer(ciphertext, acknowledge=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(ciphertext.exists())
        self.assertEqual(list(output_dir.iterdir()), [])

    def test_cli_rejects_a_non_private_output_directory(self):
        output_dir = self.base / "public-output"
        output_dir.mkdir(mode=0o755)
        ciphertext = output_dir / "production.tar.gpg"
        result = self.run_writer(ciphertext)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"mode 0700", result.stderr)
        self.assertFalse(ciphertext.exists())
        self.assertEqual(list(output_dir.iterdir()), [])

    def test_cli_does_not_publish_when_the_usage_database_is_missing(self):
        self.usage.close()
        web = self.deployment / "data/web"
        for name in ("usage_ledger.db", "usage_ledger.db-wal", "usage_ledger.db-shm"):
            (web / name).unlink(missing_ok=True)
        output_dir = self.base / "incomplete-output"
        output_dir.mkdir(mode=0o700)
        ciphertext = output_dir / "production.tar.gpg"
        result = self.run_writer(ciphertext)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(ciphertext.exists())
        self.assertEqual(list(output_dir.iterdir()), [])

    def test_restore_rejects_an_unsigned_production_archive_without_a_target(self):
        plaintext = self.write().getvalue()
        output_dir = self.base / "unsigned-output"
        output_dir.mkdir(mode=0o700)
        ciphertext = output_dir / "unsigned.tar.gpg"
        self.gpg(
            self.sender, "--trust-model", "always", "--recipient", self.recipient,
            "--output", str(ciphertext), "--encrypt", data=plaintext)
        target = self.base / "unsigned-target"
        result = self.run_restore(ciphertext, target)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"requires a signed archive", result.stderr)
        self.assertFalse(target.exists())
        self.assertEqual(list(self.base.glob(".production-restore-*")), [])


if __name__ == "__main__":
    unittest.main()
