#!/usr/bin/env python3
"""Exercise fixture recovery without using live credentials or data."""

from contextlib import closing, redirect_stderr, redirect_stdout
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
from typing import ClassVar
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name("restore_fixture_backup.py")
WRITER = SCRIPT.with_name("create_fixture_backup.py")
MARKER = ".ccswitchwb-synthetic-fixture"
DATABASE = "web/permissions.sqlite3"
USAGE_DATABASE = "web/usage_ledger.db"
_CONFIGURED_SIGNER = object()
DIRECTORIES = ("gateway", "media", "media/auths", "media/data", "media/data/empty", "web")
ESCAPED_FILE = "media/data/escaped\\line\nreturn\r.bin"
LONG_FILE = "media/data/" + ("long-" * 24) + "é.bin"
PAYLOADS = {
    "gateway/config.json": b'{"fixture":true}\n',
    "media/config.json": b"{}\n",
    "media/data/quiet-fixture-name": b"quiet-fixture-value\x00\xff",
    "web/bridge.token": b"synthetic bridge\n",
    "web/permissions.secret": b"synthetic permissions\n",
}


def create_db(path, table="permissions"):
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute(f"CREATE TABLE {table} (name TEXT)")
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute(f"INSERT INTO {table} VALUES ('committed-in-wal')")
        connection.commit()
    except BaseException:
        connection.close()
        raise
    return connection


def restore_module():
    if __package__:
        from . import restore_fixture_backup as restore
    else:
        import restore_fixture_backup as restore
    return restore


@unittest.skipUnless(sys.platform == "linux", "fixture restore requires Linux")
class RestoreCases(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="fixture-restore-test-")
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.out = self.base / "out"
        self.out.mkdir()
        self.target = self.out / "restored"
        self.ciphertext = self.base / "archive.gpg"
        self.ciphertext.write_bytes(b"not an OpenPGP archive")
        if not hasattr(self, "recovery"):
            self.recovery = self.base / "recovery"
            self.recovery.mkdir(mode=0o700)

    def args(self, home=None, signer=_CONFIGURED_SIGNER):
        arguments = ["--input", str(self.ciphertext), "--gpg-home", str(home or self.recovery),
                     "--target-dir", str(self.target)]
        if signer is _CONFIGURED_SIGNER:
            signer = getattr(self, "signer", None)
        if isinstance(signer, str):
            arguments.extend(["--signer", signer])
        return arguments

    def run_restore(self, home=None, *, plaintext=None, signer=_CONFIGURED_SIGNER):
        if plaintext is None:
            return subprocess.run(
                [sys.executable, "-B", str(SCRIPT), *self.args(home, signer)],
                capture_output=True, timeout=30,
            )
        # Inject already decrypted bytes to exercise validation on socket-restricted
        # systems. The separate GnuPG cases exercise the complete restore path.
        restore = restore_module()

        def supply_plaintext(_ciphertext, _home, output):
            output.write(plaintext)

        with patch.object(restore, "decrypt_archive", supply_plaintext):
            return self.run_main(home, signer=signer)

    def run_main(self, home=None, *, signer=_CONFIGURED_SIGNER):
        stderr = io.StringIO()
        stdout = io.StringIO()
        args = self.args(home, signer)
        with redirect_stderr(stderr), redirect_stdout(stdout):
            code = restore_module().main(args)
        return subprocess.CompletedProcess(args, code, stdout.getvalue().encode(),
                                           stderr.getvalue().encode())

    def assert_rejected(self, result, remaining=()):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.startswith(b"fixture restore:"), result.stderr)
        self.assertNotIn(os.fsencode(self.base), result.stderr)
        self.assertNotIn(b"quiet-fixture-value", result.stderr)
        self.assertNotIn(b"quiet-fixture-name", result.stderr)
        self.assertCountEqual(self.out.iterdir(), remaining)


class ArchiveValidationTests(RestoreCases):
    def setUp(self):
        super().setUp()
        db = self.base / "local.sqlite3"
        with closing(create_db(db)) as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
        self.files = {**PAYLOADS, DATABASE: db.read_bytes()}

    @staticmethod
    def sums_for(files):
        return b"".join(f"{hashlib.sha256(value).hexdigest()}  {name}\n".encode()
                        for name, value in files.items())

    def plaintext(self, *, files=None, directories=DIRECTORIES, extra=(), manifest=None):
        if files is None:
            files = self.files
        if manifest is None:
            manifest = self.sums_for(files)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name in directories:
                member = tarfile.TarInfo(name)
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            for name, value in files.items():
                member = tarfile.TarInfo(name)
                member.size = len(value)
                archive.addfile(member, io.BytesIO(value))
            for member in extra:
                archive.addfile(member)
            member = tarfile.TarInfo("SHA256SUMS")
            member.size = len(manifest)
            archive.addfile(member, io.BytesIO(manifest))
        return buffer.getvalue()

    def expect_archive_rejected(self, plaintext):
        self.assert_rejected(self.run_restore(plaintext=plaintext))

    def test_signer_policy_rejects_unsigned_legacy_restore(self):
        result = self.run_restore(plaintext=self.plaintext(), signer="A" * 40)
        self.assert_rejected(result)
        self.assertIn(b"trusted signer requires a signed archive", result.stderr)

    def test_legacy_payloads_can_have_manifest_filenames(self):
        legacy_payloads = {"manifest.json": b"{}", "manifest.json.sig": b"legacy data"}
        result = self.run_restore(plaintext=self.plaintext(files={**self.files, **legacy_payloads}))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, expected in legacy_payloads.items():
            self.assertEqual((self.target / name).read_bytes(), expected)

    def test_validated_archive_is_published(self):
        result = self.run_restore(plaintext=self.plaintext())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(self.out.iterdir(), [self.target])
        self.assertEqual((self.target / DATABASE).read_bytes(), self.files[DATABASE])
        self.assertTrue((self.target / "media/data/empty").is_dir())

    def optional_usage_snapshot(self):
        db = self.base / "usage.sqlite3"
        with closing(create_db(db, table="usage_events")) as connection:
            connection.execute("PRAGMA journal_mode=DELETE")
        return db.read_bytes()

    def test_optional_usage_ledger_snapshot_is_checked_and_restored(self):
        usage = self.optional_usage_snapshot()
        result = self.run_restore(plaintext=self.plaintext(
            files={**self.files, USAGE_DATABASE: usage}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / USAGE_DATABASE).read_bytes(), usage)
        with closing(sqlite3.connect((self.target / USAGE_DATABASE).as_uri() + "?mode=ro",
                                     uri=True)) as db:
            self.assertEqual(db.execute("SELECT name FROM usage_events").fetchall(),
                             [("committed-in-wal",)])

    def test_invalid_optional_usage_ledger_is_rejected_with_matching_manifest(self):
        files = {**self.files, USAGE_DATABASE: b"quiet-fixture-value"}
        self.expect_archive_rejected(self.plaintext(files=files))

    def test_writer_pax_directory_and_non_utf8_escaped_path_are_preserved(self):
        directory = "media/data/" + ("directory-" * 12) + "é"
        name = directory + "/" + os.fsdecode(b"nonutf-\xff\\slash\nreturn\r.bin")
        value = b"exact synthetic bytes"
        digest = hashlib.sha256(value).hexdigest().encode("ascii")
        manifest = (self.sums_for(self.files) + b"\\" + digest + b"  " + os.fsencode(directory)
                    + b"/nonutf-\xff\\\\slash\\nreturn\\r.bin\n")
        archive = self.plaintext(files={**self.files, name: value},
                                 directories=(*DIRECTORIES, directory), manifest=manifest)
        result = self.run_restore(plaintext=archive)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / name).read_bytes(), value)
        self.assertEqual((self.target / "SHA256SUMS").read_bytes(), manifest)

    @unittest.skipUnless(shutil.which("gpg"), "GnuPG required")
    def test_plaintext_archive_is_rejected(self):
        self.ciphertext.write_bytes(self.plaintext())
        self.assert_rejected(self.run_restore())

    @unittest.skipUnless(shutil.which("gpg"), "GnuPG required")
    def test_unencrypted_openpgp_literal_packet_is_rejected(self):
        # A literal data packet can make --decrypt emit a valid tar and exit 0
        # without ever emitting a successful decryption or integrity status.
        body = b"b\0\0\0\0\0" + self.plaintext()
        packet = b"\xcb\xff" + len(body).to_bytes(4, "big") + body
        self.ciphertext.write_bytes(packet)
        self.assert_rejected(self.run_restore())

    def test_valid_tar_requires_one_successful_integrity_protected_gpg_message(self):
        plaintext = self.plaintext()
        fingerprint = b"1" * 40
        protected = (
            b"[GNUPG:] DECRYPTION_KEY " + fingerprint + b" " + fingerprint + b" -\n"
            b"[GNUPG:] BEGIN_DECRYPTION\n"
            b"[GNUPG:] DECRYPTION_INFO 2 9 0\n"
            b"[GNUPG:] PLAINTEXT 62 0 \n"
            b"[GNUPG:] DECRYPTION_OKAY\n"
            b"[GNUPG:] GOODMDC\n"
            b"[GNUPG:] END_DECRYPTION\n"
        )
        unprotected = protected.replace(b"2 9 0", b"0 9 0").replace(b"[GNUPG:] GOODMDC\n", b"")

        def run_with_status(status, returncode):
            def simulate_gpg(command, *, stdout, pass_fds, **_):
                stdout.write(plaintext)
                os.write(pass_fds[0], status)
                return subprocess.CompletedProcess(command, returncode)

            with patch.object(restore_module().subprocess, "run", simulate_gpg):
                return self.run_main()

        cases = {"no integrity": (unprotected, 0), "multiple messages": (protected * 2, 0),
                 "GnuPG failed": (protected, 1)}
        for kind, (status, returncode) in cases.items():
            with self.subTest(kind=kind):
                self.assert_rejected(run_with_status(status, returncode))
        result = run_with_status(protected, 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / DATABASE).read_bytes(), self.files[DATABASE])

    def test_failed_manifest_check_cleans_staged_payloads(self):
        sums = self.sums_for(self.files)
        digest = hashlib.sha256(PAYLOADS["media/data/quiet-fixture-name"]).hexdigest().encode()
        self.expect_archive_rejected(self.plaintext(manifest=sums.replace(digest, b"0" * 64)))

    def test_duplicate_missing_and_extra_manifest_entries_are_rejected(self):
        sums = self.sums_for(self.files)
        first_line, rest = sums.split(b"\n", 1)
        extra = b"0" * 64 + b"  media/data/absent\n"
        cases = {"duplicate": sums + first_line + b"\n", "missing": rest, "extra": sums + extra}
        for kind, manifest in cases.items():
            with self.subTest(kind=kind):
                self.expect_archive_rejected(self.plaintext(manifest=manifest))

    def test_missing_required_file_with_matching_manifest_is_rejected(self):
        files = self.files.copy()
        del files["web/bridge.token"]
        self.expect_archive_rejected(self.plaintext(files=files))

    def test_missing_required_empty_directory_is_rejected(self):
        directories = tuple(name for name in DIRECTORIES if name != "media/auths")
        self.expect_archive_rejected(self.plaintext(directories=directories))

    def test_invalid_sqlite_with_matching_manifest_is_rejected(self):
        files = {**self.files, DATABASE: b"quiet-fixture-value"}
        self.expect_archive_rejected(self.plaintext(files=files))

    def test_unsafe_member_paths_with_matching_manifest_are_rejected(self):
        for name in ("../quiet-fixture-name", self.base.as_posix() + "/quiet-fixture-name",
                     "media//quiet-fixture-name", "media/./quiet-fixture-name",
                     "media/data/../quiet-fixture-name", "media/data/quiet-fixture-name/",
                     MARKER,
                     *(f"{DATABASE}{suffix}" for suffix in ("-wal", "-shm", "-journal")),
                     *(f"{USAGE_DATABASE}{suffix}" for suffix in ("-wal", "-shm", "-journal"))):
            with self.subTest(path=name):
                self.expect_archive_rejected(self.plaintext(files={**self.files, name: b"test"}))
                self.assertFalse((self.base / "quiet-fixture-name").exists())

    def test_duplicate_tar_member_is_rejected(self):
        duplicate = tarfile.TarInfo("media/data")
        duplicate.type = tarfile.DIRTYPE
        self.expect_archive_rejected(self.plaintext(extra=[duplicate]))

    def test_links_and_special_members_are_rejected(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.GNUTYPE_SPARSE):
            with self.subTest(kind=kind):
                member = tarfile.TarInfo("media/data/link")
                member.type = kind
                if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    member.linkname = "../quiet-fixture-name"
                self.expect_archive_rejected(self.plaintext(extra=[member]))

    def test_trailing_archive_is_rejected(self):
        archive = self.plaintext()
        self.expect_archive_rejected(archive + archive)

    def test_trailing_empty_tar_record_is_rejected(self):
        empty = io.BytesIO()
        with tarfile.open(fileobj=empty, mode="w"):
            pass
        self.expect_archive_rejected(self.plaintext() + empty.getvalue())

    def test_ciphertext_byte_limit_is_enforced(self):
        with self.ciphertext.open("wb") as source:
            source.truncate(restore_module().MAX_CIPHERTEXT_BYTES + 1)
        self.expect_archive_rejected(self.plaintext())

    def test_member_limit_is_enforced(self):
        count = restore_module().MAX_MEMBERS - len(self.files) - len(DIRECTORIES)
        extra = {f"media/data/f{n}": b"" for n in range(count)}
        self.expect_archive_rejected(self.plaintext(files={**self.files, **extra}))

    def test_preexisting_target_is_untouched(self):
        self.target.mkdir()
        sentinel = self.target / "sentinel"
        sentinel.write_bytes(b"original contents")
        before = self.target.stat()
        self.assert_rejected(self.run_restore(plaintext=self.plaintext()), (self.target,))
        self.assertEqual(self.target.stat().st_ino, before.st_ino)
        self.assertEqual(sentinel.read_bytes(), b"original contents")
        self.assertCountEqual(self.target.iterdir(), [sentinel])

    def test_empty_target_created_at_publication_is_untouched(self):
        restore = restore_module()
        publish = restore.publish_noreplace
        competing_inode = []

        def create_target_then_publish(*args):
            self.target.mkdir(mode=0o750)
            competing_inode.append(self.target.stat().st_ino)
            publish(*args)

        with patch.object(restore, "publish_noreplace", create_target_then_publish):
            self.assert_rejected(self.run_restore(plaintext=self.plaintext()), (self.target,))
        self.assertEqual(competing_inode, [self.target.stat().st_ino])
        self.assertEqual(list(self.target.iterdir()), [])


@unittest.skipUnless(sys.platform == "linux" and shutil.which("gpg") and shutil.which("gpgconf"),
                     "GnuPG on Linux required")
class GPGRestoreTests(RestoreCases):
    include_usage_ledger = False
    recipient: ClassVar[str]
    signer: ClassVar[str]
    wrong_signer: ClassVar[str]

    @classmethod
    def setUpClass(cls):
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                probe.bind(b"\0fixture-restore-" + os.urandom(16).hex().encode("ascii"))
            except PermissionError as error:
                raise unittest.SkipTest(
                    "local Unix socket binding is unavailable for GnuPG"
                ) from error
        scratch = tempfile.TemporaryDirectory(prefix="fixture-restore-gpg-")
        cls.addClassCleanup(scratch.cleanup)
        cls.recovery = Path(scratch.name) / "recovery"
        cls.sender = Path(scratch.name) / "sender"
        cls.signing = Path(scratch.name) / "signing"
        cls.wrong_home = Path(scratch.name) / "wrong"
        for home in (cls.recovery, cls.sender, cls.signing, cls.wrong_home):
            home.mkdir(mode=0o700)
            if len(os.fsencode(home / "S.gpg-agent.extra")) >= 108:
                subprocess.run(["gpgconf", "--homedir", str(home), "--create-socketdir"],
                               capture_output=True, check=True, timeout=15)
                cls.addClassCleanup(
                    subprocess.run, ["gpgconf", "--homedir", str(home), "--remove-socketdir"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                )
            cls.addClassCleanup(
                subprocess.run, ["gpgconf", "--homedir", str(home), "--kill", "all"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
            )
        cls.recipient = cls.generate_key(cls.recovery, "Fixture Recovery <fixture@invalid.example>")
        cls.wrong_signer = cls.generate_key(cls.wrong_home, "Other Fixture <other@invalid.example>")
        cls.gpg(
            cls.signing, "--pinentry-mode", "loopback", "--passphrase", "",
            "--quick-generate-key", "Fixture Manifest <manifest@invalid.example>",
            "ed25519", "sign", "1d",
        )
        listing = cls.gpg(cls.signing, "--with-colons", "--list-keys").stdout
        cls.signer = next(line.split(b":")[9].decode() for line in listing.splitlines()
                          if line.startswith(b"fpr:"))
        public_key = cls.gpg(cls.recovery, "--export", cls.recipient).stdout
        cls.gpg(cls.sender, "--import", data=public_key)
        signer_public = cls.gpg(cls.signing, "--export", cls.signer).stdout
        cls.gpg(cls.recovery, "--import", data=signer_public)

    @staticmethod
    def gpg(home, *args, data=None):
        return subprocess.run(
            ["gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty", *args],
            input=data, capture_output=True, check=True, timeout=30,
        )

    @classmethod
    def generate_key(cls, home, label):
        cls.gpg(home, "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-generate-key", label, "ed25519", "cert", "1d")
        listing = cls.gpg(home, "--with-colons", "--list-keys", label).stdout
        fingerprint = next(line.split(b":")[9].decode() for line in listing.splitlines()
                           if line.startswith(b"fpr:"))
        cls.gpg(home, "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-add-key", fingerprint, "cv25519", "encr", "1d")
        return fingerprint

    def setUp(self):
        super().setUp()
        fixture = self.base / "fixture"
        for name in DIRECTORIES:
            (fixture / name).mkdir(parents=True, exist_ok=True)
        (fixture / MARKER).write_bytes(b"CCswitchWB synthetic backup fixture v1\n")
        self.files = {**PAYLOADS, ESCAPED_FILE: b"escaped", LONG_FILE: b"long"}
        for name, value in self.files.items():
            (fixture / name).write_bytes(value)
        db_path = fixture / DATABASE
        writer = create_db(db_path)
        self.addCleanup(writer.close)
        with closing(sqlite3.connect(db_path.as_uri() + "?immutable=1", uri=True)) as raw:
            self.assertEqual(raw.execute("SELECT name FROM permissions").fetchall(), [])
        if self.include_usage_ledger:
            usage_path = fixture / USAGE_DATABASE
            usage_writer = create_db(usage_path, table="usage_events")
            self.addCleanup(usage_writer.close)
            with closing(sqlite3.connect(usage_path.as_uri() + "?immutable=1", uri=True)) as raw:
                self.assertEqual(raw.execute("SELECT name FROM usage_events").fetchall(), [])
        self.ciphertext.unlink()
        result = subprocess.run(
            [sys.executable, "-B", str(WRITER), "--fixture-root", str(fixture),
             "--gpg-home", str(self.sender), "--recipient", self.recipient,
             "--signing-gpg-home", str(self.signing), "--signer", self.signer,
             "--output", str(self.ciphertext)],
            capture_output=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_writer_round_trip_preserves_bytes_empty_directories_and_wal_row(self):
        clear = self.gpg(self.recovery, "--decrypt", str(self.ciphertext)).stdout
        expected = {}
        with tarfile.open(fileobj=io.BytesIO(clear), mode="r:") as archive:
            for member in archive:
                if member.isfile():
                    with archive.extractfile(member) as source:
                        expected[member.name] = source.read()
        escaped_digest = hashlib.sha256(b"escaped").hexdigest().encode("ascii")
        self.assertIn(b"\\" + escaped_digest + b"  media/data/escaped\\\\line\\nreturn\\r.bin\n",
                      expected["SHA256SUMS"])
        result = self.run_restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual(self.out.iterdir(), [self.target])
        files, directories = {}, set()
        for path in [self.target, *self.target.rglob("*")]:
            info = path.lstat()
            self.assertEqual(info.st_uid, os.geteuid())
            name = path.relative_to(self.target).as_posix()
            if stat.S_ISDIR(info.st_mode):
                self.assertEqual(stat.S_IMODE(info.st_mode), 0o700)
                directories.add(name)
            else:
                self.assertTrue(stat.S_ISREG(info.st_mode))
                self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
                self.assertEqual(info.st_nlink, 1)
                files[name] = path.read_bytes()
        self.assertEqual(directories, {".", *DIRECTORIES})
        self.assertEqual(files, expected)
        for name, value in self.files.items():
            self.assertEqual(files[name], value)
        uri = (self.target / DATABASE).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT name FROM permissions").fetchall(),
                             [("committed-in-wal",)])
        if self.include_usage_ledger:
            uri = (self.target / USAGE_DATABASE).as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("SELECT name FROM usage_events").fetchall(),
                                 [("committed-in-wal",)])

    def test_signed_archive_requires_the_configured_trusted_signer(self):
        result = self.run_restore(signer=None)
        self.assert_rejected(result)
        self.assertIn(b"requires a trusted signer", result.stderr)

    def test_wrong_trusted_signer_is_rejected(self):
        result = self.run_restore(signer=self.wrong_signer)
        self.assert_rejected(result)
        self.assertIn(b"manifest authentication failed", result.stderr)

    def test_tampered_signed_manifest_is_rejected(self):
        clear = self.gpg(self.recovery, "--decrypt", str(self.ciphertext)).stdout
        rebuilt = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(clear), mode="r:") as source, \
                tarfile.open(fileobj=rebuilt, mode="w") as target:
            for member in source:
                data = None
                if member.isfile():
                    with source.extractfile(member) as payload:
                        data = payload.read()
                if member.name == "manifest.json":
                    import fixture_backup_manifest as metadata
                    document = metadata.parse_manifest(data)
                    document["payload_files"] += 1
                    data = metadata.canonical_json(document)
                    member.size = len(data)
                target.addfile(member, io.BytesIO(data) if data is not None else None)
        self.ciphertext.unlink()
        self.gpg(self.sender, "--trust-model", "always", "--recipient", self.recipient,
                 "--output", str(self.ciphertext), "--encrypt", data=rebuilt.getvalue())
        result = self.run_restore()
        self.assert_rejected(result)
        self.assertIn(b"manifest authentication failed", result.stderr)

    def test_corrupted_authenticated_ciphertext_cleans_stage(self):
        ciphertext = bytearray(self.ciphertext.read_bytes())
        ciphertext[-1] ^= 1
        self.ciphertext.write_bytes(ciphertext)
        self.assert_rejected(self.run_restore())

    def test_wrong_recovery_key_cleans_stage(self):
        self.assert_rejected(self.run_restore(self.wrong_home))


class OptionalUsageLedgerGPGRestoreTests(GPGRestoreTests):
    include_usage_ledger = True


if __name__ == "__main__":
    unittest.main()
