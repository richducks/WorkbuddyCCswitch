#!/usr/bin/env python3
"""Create one encrypted archive from a local synthetic CCswitchWB fixture."""

import argparse
from contextlib import closing, contextmanager
import hashlib
import io
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import BinaryIO, cast

import fixture_backup_manifest as manifest


MARKER = ".ccswitchwb-synthetic-fixture"
MARKER_BYTES = b"CCswitchWB synthetic backup fixture v1\n"
DATABASE = "permissions.sqlite3"
OPTIONAL_DATABASE = "usage_ledger.db"
DATABASES = (DATABASE, OPTIONAL_DATABASE)
SQLITE_SIDECARS = {
    f"{database}{suffix}" for database in DATABASES
    for suffix in ("-wal", "-shm", "-journal")
}
MANIFEST = "SHA256SUMS"
SIGNED_METADATA = ("manifest.json", "manifest.json.sig")
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_CIPHERTEXT_BYTES = 34 * 1024 * 1024
MAX_TAR_BYTES = 32 * 1024 * 1024
MAX_MEMBERS = 512


class BackupError(Exception):
    """A diagnostic safe to print without exposing fixture data."""


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments. See --help for the required options.")


def arguments(argv):
    parser = ArgumentParser(
        description=__doc__, allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""The fixture root must contain {MARKER} with exactly this line plus a newline:
  {MARKER_BYTES.decode().rstrip()}
Required paths: gateway/config.json, web/bridge.token, web/permissions.secret,
web/{DATABASE}, media/config.json, media/auths/ and media/data/.

Use a caller-controlled synthetic tree on Linux. The marker is an opt-in guard,
not proof that the supplied files lack real data. Keep the fixture paths, GPG
home, output parent, and non-SQLite fixture files quiescent throughout the run.
SQLite writes may continue through existing connections. The read-only online
backup captures a consistent snapshot and uses normal WAL shared-memory
coordination. This tool gives no whole-stack live consistency warranty.

The encrypted v2 tar contains relative paths, empty directories, SHA256SUMS,
canonical manifest.json metadata, and its detached OpenPGP signature. The signed
manifest binds the payload digest and member counts without embedding fixture
contents, account values, key material, hostnames, or absolute paths. The marker
and raw SQLite sidecars are omitted. Symlinks, hard-linked files, special files
and cross-device entries are rejected. A private temporary SQLite snapshot is
removed after use. An abrupt process kill or power loss can leave private
temporary files behind.

Use separate dedicated, private GnuPG homes for public-key-only encryption and
manifest signing. The recipient and signer are full hexadecimal fingerprints
(40 or 64 digits, no prefix). GnuPG selects an encryption subkey for a primary
recipient fingerprint; explicit subkeys are pinned. The output's parent must
already exist and support hard links. The private ciphertext is published only
to a new name. A failure syncing the output directory can occur after publication.
""",
    )
    parser.add_argument("--fixture-root", type=Path, required=True, help="synthetic fixture directory")
    parser.add_argument("--gpg-home", type=Path, required=True, help="dedicated public-key-only GnuPG home")
    parser.add_argument("--recipient", required=True, help="full recipient fingerprint")
    parser.add_argument("--signing-gpg-home", type=Path, required=True,
                        help="dedicated private signing-key GnuPG home")
    parser.add_argument("--signer", required=True, help="full manifest signer fingerprint")
    parser.add_argument("--output", type=Path, required=True, help="new ciphertext file outside the fixture")
    return parser.parse_args(argv)


def absolute_path(path):
    if ".." in path.parts:
        raise BackupError("paths must use explicit directory components without '..'")
    # Linux treats a double leading slash as the same root.
    return Path("/") / os.path.abspath(path).lstrip("/")


@contextmanager
def open_directory(path, error):
    """Open an absolute directory path without following any component symlink."""
    fd = os.open(path.anchor, DIRECTORY_FLAGS)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            except OSError:
                raise BackupError(error) from None
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def check_entry(info, device, *, allow_sockets=False):
    if stat.S_ISLNK(info.st_mode):
        raise BackupError("fixture contains a symlink")
    if info.st_dev != device:
        raise BackupError("fixture contains a cross-device entry")
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1:
            raise BackupError("fixture contains a hard-linked file")
    elif not stat.S_ISDIR(info.st_mode) and not (allow_sockets and stat.S_ISSOCK(info.st_mode)):
        raise BackupError("fixture contains a special file")
    return info


def entry_info(parent, name, device, *, allow_sockets=False):
    return check_entry(
        os.stat(name, dir_fd=parent, follow_symlinks=False), device,
        allow_sockets=allow_sockets)


@contextmanager
def fixture_dir(parent, name, device):
    fd = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    try:
        check_entry(os.fstat(fd), device)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def fixture_file(parent, name, device):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as source:
        info = check_entry(os.fstat(source.fileno()), device)
        if not stat.S_ISREG(info.st_mode):
            raise BackupError("fixture file changed during backup")
        yield source, info


def verify_marker(root, device):
    try:
        info = entry_info(root, MARKER, device)
        if stat.S_ISREG(info.st_mode):
            with fixture_file(root, MARKER, device) as (marker, _):
                if marker.read(len(MARKER_BYTES) + 1) == MARKER_BYTES:
                    return
    except FileNotFoundError:
        pass
    raise BackupError("missing or incorrect synthetic fixture marker")


def require_entries(parent, device, files=(), directories=()):
    try:
        if (all(stat.S_ISREG(entry_info(parent, name, device).st_mode) for name in files)
                and all(stat.S_ISDIR(entry_info(parent, name, device).st_mode) for name in directories)):
            return
    except FileNotFoundError:
        pass
    raise BackupError("a required fixture file or directory is missing or has the wrong type")


def snapshot_sqlite(web, device, snapshots, *, optional_databases=(OPTIONAL_DATABASE,)):
    """Snapshot each present optional and every required database independently."""
    require_entries(web, device, files=(DATABASE,))
    for database in DATABASES:
        try:
            info = entry_info(web, database, device)
        except FileNotFoundError:
            if database == DATABASE:
                raise BackupError("required fixture file changed during backup") from None
            if database not in optional_databases:
                raise BackupError("required SQLite database changed during backup") from None
            for suffix in ("-wal", "-shm", "-journal"):
                sidecar = f"{database}{suffix}"
                try:
                    entry_info(web, sidecar, device)
                except FileNotFoundError:
                    continue
                raise BackupError("optional SQLite sidecar without a database") from None
            continue
        if not stat.S_ISREG(info.st_mode):
            raise BackupError("SQLite database must be a regular file")
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = f"{database}{suffix}"
            try:
                info = entry_info(web, sidecar, device)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                raise BackupError("SQLite sidecar must be a regular file")

        # SQLite needs the database name beside its WAL. Keep the checked web
        # directory open across the SQLite connections and use a read-only URI.
        source_uri = (Path(f"/proc/self/fd/{web}") / database).as_uri() + "?mode=ro"
        snapshot = snapshots / database
        os.close(os.open(snapshot, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            with closing(sqlite3.connect(source_uri, uri=True)) as source:
                with closing(sqlite3.connect(snapshot)) as target:
                    source.execute("BEGIN")
                    source.execute("PRAGMA schema_version").fetchone()  # Pin the read snapshot.
                    source.backup(target)
                    mode = target.execute("PRAGMA journal_mode=DELETE").fetchone()
                    integrity = target.execute("PRAGMA integrity_check").fetchall()
                    if mode != ("delete",) or integrity != [("ok",)]:
                        raise BackupError("SQLite snapshot failed integrity verification")
        except sqlite3.Error:
            raise BackupError("SQLite snapshot failed") from None


def gpg_recipient(home, home_fd, fingerprint):
    info = os.fstat(home_fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise BackupError("GPG home must be private and owned by the current user")
    for name in os.listdir(home_fd):
        if stat.S_ISLNK(os.stat(name, dir_fd=home_fd, follow_symlinks=False).st_mode):
            raise BackupError("dedicated GPG home contains a symlink")
    try:
        with fixture_dir(home_fd, "private-keys-v1.d", info.st_dev) as private:
            if os.listdir(private):
                raise BackupError("GPG home must be public-only")
    except FileNotFoundError:
        pass
    try:
        legacy = os.stat("secring.gpg", dir_fd=home_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(legacy.st_mode) or legacy.st_size:
            raise BackupError("GPG home must be public-only")

    command = ["gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty", "--no-autostart",
               "--no-auto-key-locate", "--no-auto-key-retrieve", "--no-encrypt-to"]
    try:
        listing = subprocess.run(
            [*command, "--with-colons", "--with-fingerprint", "--with-subkey-fingerprint",
             "--list-keys", "--", fingerprint],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        raise BackupError("GnuPG executable was not found") from None
    key_type = None
    if listing.returncode == 0:
        for line in listing.stdout.splitlines():
            fields = line.split(b":")
            if fields[0] in (b"pub", b"sub"):
                key_type = fields[0]
            elif fields[0] == b"fpr" and key_type:
                if len(fields) > 9 and fields[9] == fingerprint.encode("ascii"):
                    return command, fingerprint + ("!" if key_type == b"sub" else "")
                key_type = None
    raise BackupError("recipient fingerprint was not found in the dedicated GPG home")


def gpg_signer(home, home_fd, fingerprint):
    info = os.fstat(home_fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise BackupError("signing GPG home must be private and owned by the current user")
    for name in os.listdir(home_fd):
        if stat.S_ISLNK(os.stat(name, dir_fd=home_fd, follow_symlinks=False).st_mode):
            raise BackupError("dedicated signing GPG home contains a symlink")
    command = [
        "gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty",
        "--no-autostart", "--no-auto-key-locate", "--no-auto-key-retrieve",
    ]
    try:
        listing = subprocess.run(
            [*command, "--with-colons", "--with-fingerprint", "--with-subkey-fingerprint",
             "--list-secret-keys", "--", fingerprint],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False,
        )
    except FileNotFoundError:
        raise BackupError("GnuPG executable was not found") from None
    except subprocess.TimeoutExpired:
        raise BackupError("GnuPG signing key lookup timed out") from None
    key_type = None
    if listing.returncode == 0:
        for line in listing.stdout.splitlines():
            fields = line.split(b":")
            if fields[0] in (b"sec", b"ssb"):
                key_type = fields[0]
            elif fields[0] == b"fpr" and key_type:
                if len(fields) > 9 and fields[9] == fingerprint.encode("ascii"):
                    return command, fingerprint + ("!" if key_type == b"ssb" else "")
                key_type = None
    raise BackupError("signer fingerprint was not found in the dedicated signing GPG home")


class ArchiveBudget:
    """Count tar bytes and members before the restore side would reject them."""

    def __init__(self, target):
        self.target = target
        self.size = 0
        self.members = 0

    def write(self, data):
        if self.size + len(data) > MAX_TAR_BYTES:
            raise BackupError("archive exceeds the fixture size limit")
        written = self.target.write(data)
        self.size += len(data) if written is None else written
        return written

    def addfile(self, archive, member, source=None):
        if self.members >= MAX_MEMBERS:
            raise BackupError("archive exceeds the fixture member limit")
        if source is None:
            archive.addfile(member)
        else:
            archive.addfile(member, source)
        self.members += 1


class HashingReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size):
        data = self.source.read(size)
        self.digest.update(data)
        return data


def add_payload(archive, budget, member, source, hashes):
    reader = HashingReader(source)
    budget.addfile(archive, member, reader)
    name = os.fsencode(member.name)
    prefix = b""
    if any(byte in name for byte in (b"\\", b"\r", b"\n")):
        name = name.replace(b"\\", b"\\\\").replace(b"\r", b"\\r").replace(b"\n", b"\\n")
        prefix = b"\\"
    hashes.append(prefix + reader.digest.hexdigest().encode("ascii") + b"  " + name + b"\n")


def add_tree(archive, budget, directory, device, snapshot, hashes, archived_snapshots,
             directories, prefix="", *, exclude=None, include=None, allow_sockets=False):
    for name in sorted(os.listdir(directory)):
        info = entry_info(directory, name, device, allow_sockets=allow_sockets)
        relative = prefix + name
        if relative == MANIFEST or relative in SIGNED_METADATA:
            raise BackupError("fixture contains a reserved manifest name")
        if include is not None and not include(relative):
            continue
        if exclude is not None and exclude(relative):
            continue
        if relative == MARKER or (prefix == "web/" and name in SQLITE_SIDECARS):
            continue
        if stat.S_ISSOCK(info.st_mode):
            continue
        member = tarfile.TarInfo(relative)
        member.mode = info.st_mode & 0o777
        member.mtime = int(info.st_mtime)
        if stat.S_ISDIR(info.st_mode):
            member.type = tarfile.DIRTYPE
            budget.addfile(archive, member)
            directories.add(relative)
            with fixture_dir(directory, name, device) as child:
                add_tree(archive, budget, child, device, snapshot, hashes,
                         archived_snapshots, directories, relative + "/",
                         exclude=exclude, include=include, allow_sockets=allow_sockets)
        elif prefix == "web/" and name in DATABASES:
            # Payload is the independently checked snapshot, never the raw main db.
            # A source database without its snapshot means the fixture changed
            # after the snapshot phase; do not turn that into a generic OSError.
            try:
                source = (snapshot / name).open("rb")
            except FileNotFoundError:
                raise BackupError("SQLite snapshot set changed during backup") from None
            with source:
                archived_snapshots.add(name)
                member.size = os.fstat(source.fileno()).st_size
                add_payload(archive, budget, member, source, hashes)
        else:
            with fixture_file(directory, name, device) as (source, opened):
                member.size = opened.st_size
                add_payload(archive, budget, member, source, hashes)


def add_metadata(archive, budget, name, data):
    member = tarfile.TarInfo(name)
    member.mode = 0o600
    member.size = len(data)
    budget.addfile(archive, member, io.BytesIO(data))


def write_archive(root, device, snapshot, target, *, signing=None):
    """Write a legacy v1 tar for focused tests, or an authenticated v2 archive."""
    budget = ArchiveBudget(target)
    hashes = []
    directories = set()
    expected_snapshots = {path.name for path in snapshot.iterdir()}
    archived_snapshots = set()
    with tarfile.open(fileobj=cast(BinaryIO, budget), mode="w|") as archive:
        add_tree(archive, budget, root, device, snapshot, hashes, archived_snapshots, directories)
        # A snapshotted optional database whose source disappeared must not be
        # silently omitted: that would publish a valid but incomplete backup.
        if archived_snapshots != expected_snapshots:
            raise BackupError("SQLite snapshot set changed during backup")
        payload_manifest = b"".join(hashes)
        add_metadata(archive, budget, MANIFEST, payload_manifest)
        if signing is not None:
            signing_home, signer = signing
            document = manifest.build_manifest(
                payload_manifest, file_count=len(hashes), directory_count=len(directories))
            try:
                signature = manifest.sign_detached(signing_home, signer, document)
            except manifest.ManifestError as error:
                raise BackupError(str(error)) from None
            add_metadata(archive, budget, SIGNED_METADATA[0], document)
            add_metadata(archive, budget, SIGNED_METADATA[1], signature)


def encrypt_stream(command, recipient, ciphertext, writer):
    try:
        with subprocess.Popen(
            [*command, "--trust-model", "always", "--recipient", recipient,
             "--output", "-", "--encrypt"],
            stdin=subprocess.PIPE, stdout=ciphertext, stderr=subprocess.DEVNULL,
        ) as gpg:
            try:
                writer(gpg.stdin)
                gpg.stdin.close()
                if gpg.wait() != 0:
                    raise BackupError("GPG encryption failed")
            except BaseException:
                if gpg.poll() is None:
                    gpg.kill()
                try:
                    gpg.stdin.close()
                except BrokenPipeError:
                    pass
                raise
    except BrokenPipeError:
        raise BackupError("GPG encryption failed") from None


def encrypt_archive(command, recipient, ciphertext, root, device, snapshot, *, signing=None):
    return encrypt_stream(
        command, recipient, ciphertext,
        lambda target: write_archive(root, device, snapshot, target, signing=signing))


def create_backup(args):
    root = absolute_path(args.fixture_root)
    home = absolute_path(args.gpg_home)
    signing_home = absolute_path(args.signing_gpg_home)
    output = absolute_path(args.output)
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", args.recipient):
        raise BackupError("recipient must be a full hexadecimal fingerprint")
    if not manifest.FINGERPRINT.fullmatch(args.signer):
        raise BackupError("signer must be a full hexadecimal fingerprint")
    if output.is_relative_to(root):
        raise BackupError("output cannot be inside the fixture")
    if home.is_relative_to(root) or home == Path.home() / ".gnupg":
        raise BackupError("use a dedicated GPG home outside the fixture")
    if signing_home.is_relative_to(root) or signing_home == Path.home() / ".gnupg":
        raise BackupError("use a dedicated signing GPG home outside the fixture")
    if output.is_relative_to(home):
        raise BackupError("output cannot be inside the dedicated GPG home")
    if output.is_relative_to(signing_home):
        raise BackupError("output cannot be inside the signing GPG home")
    if signing_home.is_relative_to(home) or home.is_relative_to(signing_home):
        raise BackupError("encryption and signing GPG homes must be separate")

    with open_directory(root, "invalid fixture root or symlink in its path") as root_fd:
        device = os.fstat(root_fd).st_dev
        verify_marker(root_fd, device)
        require_entries(root_fd, device, directories=("gateway", "web", "media"))
        with fixture_dir(root_fd, "gateway", device) as gateway:
            require_entries(gateway, device, files=("config.json",))
        with fixture_dir(root_fd, "media", device) as media:
            require_entries(media, device, files=("config.json",), directories=("auths", "data"))
        with fixture_dir(root_fd, "web", device) as web:
            require_entries(web, device, files=("bridge.token", "permissions.secret", DATABASE))
            with open_directory(output.parent, "invalid output directory or symlink in its path") as output_fd:
                write_backup(args, home, output.name, output_fd, root_fd, web, device)


def check_ciphertext_size(ciphertext):
    if os.fstat(ciphertext.fileno()).st_size > MAX_CIPHERTEXT_BYTES:
        raise BackupError("archive exceeds the ciphertext size limit")


def write_backup(args, home, output_name, output_fd, root, web, device, *,
                 snapshotter=None, encryptor=None, temp_prefix=".fixture-backup-"):
    if snapshotter is None:
        snapshotter = snapshot_sqlite
    if encryptor is None:
        encryptor = encrypt_archive
    try:
        os.stat(output_name, dir_fd=output_fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise BackupError("output already exists")

    with open_directory(home, "invalid dedicated GPG home or symlink in its path") as home_fd:
        command, recipient = gpg_recipient(home, home_fd, args.recipient.upper())
    signing_home = absolute_path(args.signing_gpg_home)
    with open_directory(
            signing_home, "invalid signing GPG home or symlink in its path") as signing_fd:
        _, signer = gpg_signer(signing_home, signing_fd, args.signer.upper())
    with tempfile.TemporaryDirectory(prefix=temp_prefix, dir=f"/proc/self/fd/{output_fd}") as work:
        snapshots = Path(work) / "snapshots"
        snapshots.mkdir(mode=0o700)
        snapshotter(web, device, snapshots)
        stage_fd, stage = tempfile.mkstemp(prefix="ciphertext-", dir=work)
        with os.fdopen(stage_fd, "wb") as ciphertext:
            encryptor(command, recipient, ciphertext, root, device, snapshots,
                      signing=(signing_home, signer))
            ciphertext.flush()
            check_ciphertext_size(ciphertext)
            os.fsync(ciphertext.fileno())
        try:
            os.link(stage, output_name, dst_dir_fd=output_fd, follow_symlinks=False)
        except FileExistsError:
            raise BackupError("output already exists") from None
    try:
        os.fsync(output_fd)
    except OSError:
        raise BackupError("ciphertext published, but output directory sync failed") from None


def main(argv=None):
    try:
        create_backup(arguments(argv))
    except BackupError as error:
        print(f"fixture backup: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError, RecursionError):
        print("fixture backup: a local file or archive operation failed", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("fixture backup: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
