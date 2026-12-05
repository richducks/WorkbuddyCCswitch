#!/usr/bin/env python3
"""Exercise fixture backup creation with isolated SQLite and GnuPG inputs."""

from contextlib import closing
import hashlib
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
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("create_fixture_backup.py")
MARKER = ".ccswitchwb-synthetic-fixture"
MARKER_BYTES = b"CCswitchWB synthetic backup fixture v1\n"
USAGE_DATABASE = "web/usage_ledger.db"
PAYLOADS = {
    "gateway/config.json": b'{"gateway":{"apiKey":"synthetic-value"}}\n',
    "web/bridge.token": b"synthetic-bridge-value\n",
    "web/permissions.secret": b"synthetic-permissions-value\n",
    "media/config.json": b"{}\n",
    "media/data/item.bin": b"\x00\xfffixture\n",
}


def create_usage_db(path):
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE usage_events (name TEXT)")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("INSERT INTO usage_events VALUES ('committed-in-wal')")
        connection.commit()
    except BaseException:
        connection.close()
        raise
    return connection


class FixtureCases(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="fixture-backup-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        if not hasattr(self, "sender"):
            self.sender = self.base / "sender"
            self.sender.mkdir(mode=0o700)
            self.recipient = "0" * 40
        if not hasattr(self, "signing"):
            self.signing = self.base / "signing"
            self.signing.mkdir(mode=0o700)
            self.signer = "0" * 40
        self.root = self.base / "fixture"
        for dirname in ("gateway", "web", "media/auths", "media/data/empty"):
            (self.root / dirname).mkdir(parents=True)
        (self.root / MARKER).write_bytes(MARKER_BYTES)
        for path, data in PAYLOADS.items():
            (self.root / path).write_bytes(data)
        self.output_dir = self.base / "out"
        self.output_dir.mkdir()
        self.output = self.output_dir / "archive.tar.gpg"
        self.db = self.root / "web/permissions.sqlite3"
        self.writer = sqlite3.connect(self.db)
        self.addCleanup(self.writer.close)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.execute("CREATE TABLE permissions (name TEXT)")
        self.writer.commit()
        self.writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.commit_row("committed-in-wal")
        # Reading the main file alone would lose the committed test row.
        with closing(sqlite3.connect(self.db.as_uri() + "?immutable=1", uri=True)) as raw:
            self.assertEqual(raw.execute("SELECT name FROM permissions").fetchall(), [])

    def commit_row(self, name):
        self.writer.execute("INSERT INTO permissions VALUES (?)", (name,))
        self.writer.commit()

    def args(self, *, root=None, home=None, recipient=None, output=None,
             signing_home=None, signer=None):
        return [
            "--fixture-root", str(root if root is not None else self.root),
            "--gpg-home", str(home if home is not None else self.sender),
            "--recipient", recipient if recipient is not None else self.recipient,
            "--signing-gpg-home", str(signing_home if signing_home is not None else self.signing),
            "--signer", signer if signer is not None else self.signer,
            "--output", str(output if output is not None else self.output),
        ]

    def run_backup(self, **kwargs):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *self.args(**kwargs)],
            capture_output=True, timeout=30,
        )

    def assert_rejected(self, result, reason, remaining=()):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertNotIn(b"synthetic-value", result.stderr)
        self.assertNotIn(os.fsencode(self.root), result.stderr)
        self.assertCountEqual(self.output_dir.iterdir(), remaining)


class FixtureGuardTests(FixtureCases):
    def test_invalid_fingerprints_are_rejected(self):
        for value in ("0" * 16, "0" * 40 + "!", "0x" + "0" * 40):
            with self.subTest(form_length=len(value)):
                self.assert_rejected(self.run_backup(recipient=value), b"fingerprint")

    def test_preexisting_output_is_untouched(self):
        self.output.write_bytes(b"previous ciphertext")
        self.assert_rejected(self.run_backup(), b"output already exists", [self.output])
        self.assertEqual(self.output.read_bytes(), b"previous ciphertext")

    def test_output_inside_gpg_home_is_rejected(self):
        output = self.sender / "archive.tar.gpg"
        self.assert_rejected(self.run_backup(output=output), b"inside the dedicated GPG home")
        self.assertFalse(output.exists())

    def test_marker_must_be_exact(self):
        marker = self.root / MARKER
        marker.unlink()
        self.assert_rejected(self.run_backup(), b"synthetic fixture marker")
        marker.write_bytes(MARKER_BYTES + b"unexpected")
        self.assert_rejected(self.run_backup(), b"synthetic fixture marker")

    def test_symlink_fixture_root_is_rejected(self):
        root_alias = self.base / "alias"
        root_alias.symlink_to(self.root, target_is_directory=True)
        self.assert_rejected(self.run_backup(root=root_alias), b"fixture root")

    def test_output_inside_fixture_is_rejected_including_an_alias(self):
        internal = self.root / "web/backup.gpg"
        self.assert_rejected(self.run_backup(output=internal), b"inside the fixture")
        self.assert_rejected(self.run_backup(output="/" + str(internal)), b"inside the fixture")
        self.assertFalse(internal.exists())
        alias = self.base / "web-alias"
        alias.symlink_to(internal.parent, target_is_directory=True)
        self.assert_rejected(self.run_backup(output=alias / internal.name), b"output directory")
        self.assertFalse(internal.exists())

    def test_each_required_path_is_checked(self):
        for name in ("gateway/config.json", "web/bridge.token", "web/permissions.secret",
                     "web/permissions.sqlite3", "media/config.json", "media/auths", "media/data"):
            with self.subTest(name=name):
                path = self.root / name
                moved = self.base / "moved"
                path.rename(moved)
                try:
                    self.assert_rejected(self.run_backup(), b"required fixture")
                finally:
                    moved.rename(path)

    @unittest.skipUnless(shutil.which("gpg"), "GnuPG required")
    def test_missing_recipient(self):
        self.assert_rejected(self.run_backup(), b"recipient fingerprint was not found")


class SQLiteSnapshotTests(FixtureCases):
    def test_wal_snapshot_excludes_later_writes(self):
        import create_fixture_backup as backup

        snapshots = self.base / "snapshots"
        snapshots.mkdir()
        with backup.open_directory(self.db.parent, "test directory open failed") as web:
            backup.snapshot_sqlite(web, self.db.stat().st_dev, snapshots)
        self.commit_row("committed-after-snapshot")
        snapshot = snapshots / "permissions.sqlite3"
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as saved:
            self.assertEqual(saved.execute("SELECT name FROM permissions").fetchall(),
                             [("committed-in-wal",)])
        self.assertEqual(self.writer.execute("SELECT name FROM permissions").fetchall(),
                         [("committed-in-wal",), ("committed-after-snapshot",)])

    def test_optional_usage_ledger_wal_snapshot_excludes_later_writes(self):
        import create_fixture_backup as backup

        path = self.root / USAGE_DATABASE
        writer = create_usage_db(path)
        self.addCleanup(writer.close)
        with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as raw:
            self.assertEqual(raw.execute("SELECT name FROM usage_events").fetchall(), [])
        snapshots = self.base / "snapshots"
        snapshots.mkdir()
        with backup.open_directory(self.db.parent, "test directory open failed") as web:
            backup.snapshot_sqlite(web, self.db.stat().st_dev, snapshots)
        writer.execute("INSERT INTO usage_events VALUES ('committed-after-snapshot')")
        writer.commit()
        snapshot = snapshots / "usage_ledger.db"
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as saved:
            self.assertEqual(saved.execute("SELECT name FROM usage_events").fetchall(),
                             [("committed-in-wal",)])
        self.assertEqual(writer.execute("SELECT name FROM usage_events").fetchall(),
                         [("committed-in-wal",), ("committed-after-snapshot",)])

    def test_optional_usage_ledger_requires_regular_main_and_no_orphan_sidecars(self):
        import create_fixture_backup as backup

        path = self.root / USAGE_DATABASE
        for kind in ("directory", "fifo"):
            with self.subTest(kind=kind):
                if kind == "directory":
                    path.mkdir()
                else:
                    os.mkfifo(path)
                snapshots = self.base / f"snapshots-{kind}"
                snapshots.mkdir()
                with backup.open_directory(self.db.parent, "test directory open failed") as web:
                    with self.assertRaises(backup.BackupError):
                        backup.snapshot_sqlite(web, self.db.stat().st_dev, snapshots)
                if kind == "directory":
                    path.rmdir()
                else:
                    path.unlink()
        for suffix in ("-wal", "-shm", "-journal"):
            with self.subTest(suffix=suffix):
                sidecar = self.root / f"{USAGE_DATABASE}{suffix}"
                sidecar.write_bytes(b"orphan synthetic sidecar")
                snapshots = self.base / f"snapshots{suffix}"
                snapshots.mkdir()
                with backup.open_directory(self.db.parent, "test directory open failed") as web:
                    with self.assertRaisesRegex(backup.BackupError, "SQLite"):
                        backup.snapshot_sqlite(web, self.db.stat().st_dev, snapshots)
                sidecar.unlink()


class ArchiveBudgetTests(FixtureCases):
    def write_archive(self, before_archive=None):
        import create_fixture_backup as backup

        target = io.BytesIO()
        with backup.open_directory(self.root, "invalid fixture root") as root:
            with tempfile.TemporaryDirectory(prefix="archive-budget-", dir=self.base) as work:
                snapshot = Path(work) / "snapshots"
                snapshot.mkdir()
                with backup.fixture_dir(root, "web", os.fstat(root).st_dev) as web:
                    backup.snapshot_sqlite(web, os.fstat(root).st_dev, snapshot)
                if before_archive is not None:
                    before_archive()
                backup.write_archive(root, os.fstat(root).st_dev, snapshot, target)
        target.seek(0)
        return target

    def test_archive_member_budget_includes_manifest(self):
        import create_fixture_backup as backup

        for index in range(499):
            (self.root / f"media/data/extra-{index:03}.txt").write_bytes(b"x")
        archive_bytes = self.write_archive()
        archive_bytes.seek(0)
        with tarfile.open(fileobj=archive_bytes, mode="r:") as archive:
            self.assertEqual(len(archive.getmembers()), backup.MAX_MEMBERS)
        import restore_fixture_backup as restore

        staged = self.base / "staged-boundary"
        restore.private_directory(staged)
        archive_bytes.seek(0)
        restore.stage_archive(archive_bytes, staged)
        restore.check_sqlite(staged / restore.DATABASE)

        (self.root / "media/data/one-too-many.txt").write_bytes(b"x")
        with self.assertRaisesRegex(backup.BackupError, "member limit"):
            self.write_archive()

    def test_archive_plaintext_budget_stops_oversized_fixture(self):
        import create_fixture_backup as backup

        with patch.object(backup, "MAX_TAR_BYTES", 1024):
            with self.assertRaisesRegex(backup.BackupError, "size limit"):
                self.write_archive()

    def test_optional_database_created_after_snapshot_is_rejected(self):
        import create_fixture_backup as backup

        def create_late():
            create_usage_db(self.root / USAGE_DATABASE).close()

        with self.assertRaisesRegex(backup.BackupError, "SQLite snapshot set changed"):
            self.write_archive(before_archive=create_late)

    def test_optional_database_deleted_after_snapshot_is_rejected(self):
        import create_fixture_backup as backup

        create_usage_db(self.root / USAGE_DATABASE).close()

        def delete_late():
            for suffix in ("", "-wal", "-shm", "-journal"):
                (self.root / f"{USAGE_DATABASE}{suffix}").unlink(missing_ok=True)

        with self.assertRaisesRegex(backup.BackupError, "SQLite snapshot set changed"):
            self.write_archive(before_archive=delete_late)

    def test_ciphertext_budget_is_checked_before_publication(self):
        import create_fixture_backup as backup

        with tempfile.TemporaryFile() as ciphertext:
            ciphertext.write(b"12")
            ciphertext.flush()
            with patch.object(backup, "MAX_CIPHERTEXT_BYTES", 1):
                with self.assertRaisesRegex(backup.BackupError, "ciphertext size limit"):
                    backup.check_ciphertext_size(ciphertext)


@unittest.skipUnless(shutil.which("gpg") and shutil.which("gpgconf"), "GnuPG required")
class FixtureBackupTests(FixtureCases):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="fixture-gpg-")
        cls.addClassCleanup(temp.cleanup)
        # GnuPG 2.x key generation and decryption require a local agent socket.
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                # The Linux abstract namespace avoids filesystem path length limits.
                probe.bind(b"\0fixture-gpg-" + os.urandom(16).hex().encode("ascii"))
            except PermissionError as error:
                raise unittest.SkipTest("local Unix socket binding is unavailable for GnuPG") from error
        cls.recovery = Path(temp.name) / "recovery"
        cls.sender = Path(temp.name) / "sender"
        cls.signing = Path(temp.name) / "signing"
        for home in (cls.recovery, cls.sender, cls.signing):
            home.mkdir(mode=0o700)
            if len(os.fsencode(home / "S.gpg-agent.extra")) >= 108:
                subprocess.run(
                    ["gpgconf", "--homedir", str(home), "--create-socketdir"],
                    capture_output=True, check=True, timeout=15,
                )
                cls.addClassCleanup(
                    subprocess.run, ["gpgconf", "--homedir", str(home), "--remove-socketdir"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                )
            cls.addClassCleanup(
                subprocess.run, ["gpgconf", "--homedir", str(home), "--kill", "all"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )

        def make_key(home, label, usage):
            cls.gpg(
                home, "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-generate-key", label, "ed25519", usage, "1d",
            )
            rows = cls.gpg(home, "--with-colons", "--list-keys", label).stdout
            return next(row.split(b":")[9].decode() for row in rows.splitlines()
                        if row.startswith(b"fpr:"))

        cls.recipient = make_key(cls.recovery, "Fixture Recovery <fixture@invalid.example>", "cert")
        cls.gpg(
            cls.recovery, "--pinentry-mode", "loopback", "--passphrase", "",
            "--quick-add-key", cls.recipient, "cv25519", "encr", "1d",
        )
        cls.sign_only = make_key(cls.recovery, "Fixture Signing <signing@invalid.example>", "sign")
        cls.signer = make_key(cls.signing, "Fixture Manifest <manifest@invalid.example>", "sign")
        public_keys = cls.gpg(cls.recovery, "--export", cls.recipient, cls.sign_only).stdout
        cls.gpg(cls.sender, "--import", data=public_keys)
        signer_public = cls.gpg(cls.signing, "--export", cls.signer).stdout
        cls.gpg(cls.recovery, "--import", data=signer_public)
        secrets = cls.gpg(cls.sender, "--with-colons", "--list-secret-keys").stdout
        if any(row.startswith(b"sec:") for row in secrets.splitlines()):
            raise AssertionError("Sender has private key material")

    @staticmethod
    def gpg(home, *args, data=None, check=True):
        return subprocess.run(
            ["gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty", *args],
            input=data, capture_output=True, check=check, timeout=30,
        )

    def read_archive(self):
        plaintext = self.gpg(self.recovery, "--decrypt", str(self.output)).stdout
        with tarfile.open(fileobj=io.BytesIO(plaintext), mode="r:") as archive:
            dirs = set()
            files = {}
            for entry in archive:
                self.assertNotIn(entry.name, dirs | files.keys())
                if entry.isdir():
                    dirs.add(entry.name)
                else:
                    self.assertTrue(entry.isfile())
                    with archive.extractfile(entry) as source:
                        files[entry.name] = source.read()
        return dirs, files

    def pop_signed_metadata(self, dirs, files):
        import fixture_backup_manifest as metadata

        document = metadata.parse_manifest(files.pop("manifest.json"))
        signature = files.pop("manifest.json.sig")
        self.assertGreater(len(signature), 0)
        metadata.validate_payload(
            document, files["SHA256SUMS"],
            file_count=len(files) - 1, directory_count=len(dirs),
        )

    def archived_rows(self, db_bytes, table="permissions"):
        snapshot = self.base / "recovered.sqlite3"
        snapshot.write_bytes(db_bytes)
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("delete",))
            return db.execute(f"SELECT name FROM {table}").fetchall()

    def test_wal_snapshot_archive_manifest_and_empty_directories(self):
        (self.root / "web/permissions.sqlite3-journal").write_bytes(b"")
        result = self.run_backup(recipient=self.recipient.lower())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertCountEqual(self.output_dir.iterdir(), [self.output])
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertNotEqual(self.gpg(self.sender, "--decrypt", str(self.output),
                                     check=False).returncode, 0)
        dirs, files = self.read_archive()
        self.pop_signed_metadata(dirs, files)
        self.assertEqual(dirs, {"gateway", "web", "media", "media/auths", "media/data",
                                "media/data/empty"})
        sums = files.pop("SHA256SUMS")
        self.assertCountEqual(sums.splitlines(), [
            f"{hashlib.sha256(value).hexdigest()}  {path}".encode()
            for path, value in files.items()
        ])
        self.assertEqual(self.archived_rows(files.pop("web/permissions.sqlite3")),
                         [("committed-in-wal",)])
        self.assertEqual(files, PAYLOADS)

    def test_optional_usage_ledger_is_archived_as_a_sqlite_snapshot(self):
        writer = create_usage_db(self.root / USAGE_DATABASE)
        self.addCleanup(writer.close)
        result = self.run_backup(recipient=self.recipient.lower())
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        _, files = self.read_archive()
        self.pop_signed_metadata(_, files)
        sums = files.pop("SHA256SUMS")
        self.assertCountEqual(sums.splitlines(), [
            f"{hashlib.sha256(value).hexdigest()}  {path}".encode()
            for path, value in files.items()
        ])
        self.assertEqual(self.archived_rows(files.pop(USAGE_DATABASE), "usage_events"),
                         [("committed-in-wal",)])
        self.assertEqual(self.archived_rows(files.pop("web/permissions.sqlite3")),
                         [("committed-in-wal",)])
        self.assertEqual(files, PAYLOADS)

    def test_gpg_encryption_failure_cleans_stage(self):
        self.assert_rejected(self.run_backup(recipient=self.sign_only), b"encryption failed")

    def test_output_created_at_publication_is_untouched(self):
        import create_fixture_backup as backup

        link = os.link

        def race_then_link(*args, **kwargs):
            self.output.write_bytes(b"competing ciphertext")
            return link(*args, **kwargs)

        stderr = io.StringIO()
        with patch.object(backup.os, "link", side_effect=race_then_link), patch("sys.stderr", stderr):
            self.assertNotEqual(backup.main(self.args()), 0)
        self.assertIn("output already exists", stderr.getvalue())
        self.assertCountEqual(self.output_dir.iterdir(), [self.output])
        self.assertEqual(self.output.read_bytes(), b"competing ciphertext")

    def test_invalid_optional_sqlite_is_rejected_without_details(self):
        (self.root / USAGE_DATABASE).write_bytes(b"synthetic-value")
        self.assert_rejected(self.run_backup(), b"SQLite")

    def test_symlinks_are_rejected_including_sqlite_sidecars(self):
        outside = self.base / "outside"
        outside.write_bytes(b"synthetic-value")
        for path in ("media/data/link", "web/permissions.sqlite3-journal",
                     "web/usage_ledger.db-wal"):
            with self.subTest(path=path):
                link = self.root / path
                link.symlink_to(outside)
                self.assert_rejected(self.run_backup(), b"symlink")
                link.unlink()

    def test_special_file_is_rejected(self):
        os.mkfifo(self.root / "media/data/queue")
        self.assert_rejected(self.run_backup(), b"special file")

    def test_hard_link_to_outside_file_is_rejected(self):
        outside = self.base / "outside"
        outside.write_bytes(b"synthetic-value")
        os.link(outside, self.root / "media/data/link")
        self.assert_rejected(self.run_backup(), b"hard-linked file")

    def test_invalid_sqlite_is_rejected_without_details(self):
        self.writer.close()
        self.db.write_bytes(b"synthetic-value")
        self.assert_rejected(self.run_backup(), b"SQLite")

    def test_private_keyring_is_rejected(self):
        self.assert_rejected(self.run_backup(home=self.recovery), b"public-only")


if __name__ == "__main__":
    unittest.main()
