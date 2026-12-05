#!/usr/bin/env python3
"""Restore one locally generated CCswitchWB synthetic fixture backup."""

import argparse
from contextlib import closing, contextmanager
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile

import fixture_backup_manifest as manifest


MAX_TAR_BYTES = 32 * 1024 * 1024
MAX_CIPHERTEXT_BYTES = 34 * 1024 * 1024
MAX_MEMBERS = 512
MAX_PAX_BYTES = 8 * 1024
MAX_STATUS_BYTES = 64 * 1024
BLOCK = tarfile.BLOCKSIZE
ZERO_BLOCK = bytes(BLOCK)
MANIFEST = "SHA256SUMS"
METADATA = "manifest.json"
SIGNATURE = "manifest.json.sig"
SIGNED_METADATA = (METADATA, SIGNATURE)
DATABASE = "web/permissions.sqlite3"
OPTIONAL_DATABASES = ("web/usage_ledger.db",)
SQLITE_DATABASES = (DATABASE, *OPTIONAL_DATABASES)
REQUIRED_FILES = {"gateway/config.json", "web/bridge.token", "web/permissions.secret",
                  DATABASE, "media/config.json"}
REQUIRED_DIRS = {"gateway", "web", "media", "media/auths", "media/data"}
PRODUCTION_REQUIRED_FILES = {*REQUIRED_FILES, "web/usage_ledger.db"}
PRODUCTION_EXCLUDED_PATHS = {
    "gateway/logs", "gateway/.manual-checkin.lock",
    *(f"web/cc-switch-export.db{suffix}" for suffix in ("", "-wal", "-shm", "-journal")),
}
SQLITE_SIDECARS = {
    f"{database}{suffix}" for database in SQLITE_DATABASES
    for suffix in ("-wal", "-shm", "-journal")
}
RESERVED = {".ccswitchwb-synthetic-fixture", *SQLITE_SIDECARS}
PRODUCTION_RESERVED = RESERVED | PRODUCTION_EXCLUDED_PATHS


class RestoreError(Exception):
    """A fixed diagnostic safe to print without exposing archive data."""


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid arguments. See --help for the required options.")


def arguments(argv):
    parser = ArgumentParser(
        description=__doc__, allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""Linux only. Use a locally generated fixture backup from create_fixture_backup.py.
The archive cannot prove synthetic provenance. Never use this tool for production
or live data. GnuPG checks ciphertext integrity. For v2 archives, --signer also
authenticates canonical manifest.json against a full trusted fingerprint; v1
fixture archives without that metadata remain readable for compatibility.

Use a dedicated, private fixture recovery GNUPGHOME with the fixture recovery
private key and the manifest signer's public key. Keep the inputs, GPG home and
target parent under your control while restoring. The target's parent must exist
and support Linux renameat2(RENAME_NOREPLACE).

Decrypted plaintext and restored files are staged privately on the target
filesystem. A crash or abrupt kill can leave plaintext in a .fixture-restore-*
staging directory. Inspect and remove that residue after the restore has stopped.
The published directory includes SHA256SUMS and, for v2, signed manifest metadata.
The target must not already exist.

Fixture limits: {MAX_CIPHERTEXT_BYTES // (1024 * 1024)} MiB ciphertext,
{MAX_TAR_BYTES // (1024 * 1024)} MiB decrypted tar, and {MAX_MEMBERS} files and directories including SHA256SUMS.
""",
    )
    parser.add_argument("--input", type=Path, required=True, help="encrypted fixture backup file")
    parser.add_argument("--gpg-home", type=Path, required=True, help="dedicated fixture recovery GNUPGHOME")
    parser.add_argument("--signer", help="require a v2 signature from this full fingerprint")
    parser.add_argument("--target-dir", type=Path, required=True, help="new directory for the restored fixture")
    return parser.parse_args(argv)


def absolute_path(path):
    if ".." in path.parts:
        raise RestoreError("paths must omit '..' components")
    return Path("/") / os.path.abspath(path).lstrip("/")


@contextmanager
def open_directory(path):
    """Pin the directory, rejecting symlinks in all components."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def check_recovery_home(home):
    with open_directory(home) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RestoreError("GPG home must be private and owned by the current user")
        if any(stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
               for name in os.listdir(fd)):
            raise RestoreError("dedicated GPG home contains a symlink")


def decrypt_archive(ciphertext, home, plaintext):
    # Keep machine statuses separate from both diagnostic text and plaintext.
    with tempfile.TemporaryFile(dir=Path(plaintext.name).parent) as status:
        command = [
            "gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty",
            "--no-auto-key-locate", "--no-auto-key-retrieve", "--no-auto-key-import",
            "--no-allow-multiple-messages", "--max-output", str(MAX_TAR_BYTES),
            "--status-fd", str(status.fileno()), "--exit-on-status-write-error",
            "--output", "-", "--decrypt",
        ]
        try:
            result = subprocess.run(command, stdin=ciphertext, stdout=plaintext,
                                    stderr=subprocess.DEVNULL, pass_fds=(status.fileno(),),
                                    timeout=60, check=False)
        except FileNotFoundError:
            raise RestoreError("GnuPG executable was not found") from None
        except subprocess.TimeoutExpired:
            raise RestoreError("GnuPG decryption timed out") from None
        status.seek(0)
        records = status.read(MAX_STATUS_BYTES + 1)

    events = {}
    for line in records.split(b"\n"):
        if line.startswith(b"[GNUPG:] "):
            event, _, value = line[9:].partition(b" ")
            events.setdefault(event, []).append(value)
    required = (b"BEGIN_DECRYPTION", b"END_DECRYPTION", b"DECRYPTION_KEY", b"PLAINTEXT",
                b"DECRYPTION_INFO", b"DECRYPTION_OKAY")
    failures = (b"BADMDC", b"ERRMDC", b"DECRYPTION_FAILED", b"BADARMOR", b"NODATA", b"FAILURE")
    if (result.returncode or len(records) > MAX_STATUS_BYTES
            or any(len(events.get(event, ())) != 1 for event in required)
            or any(event in events for event in failures)):
        raise RestoreError("GnuPG did not successfully decrypt one integrity-protected message")
    info = re.fullmatch(rb"([0-9]{1,3}) [0-9]{1,3}(?: ([0-9]{1,3}))?",
                        events[b"DECRYPTION_INFO"][0])
    if (info is None or (info[1] != b"2" and not int(info[2] or b"0"))
            or not events[b"PLAINTEXT"][0].startswith(b"62 ")):
        raise RestoreError("GnuPG message does not match the integrity-protected fixture format")


def read_header(block):
    # Reject unsupported types before tarfile can interpret GNU sparse metadata
    # or normalize old-style directory names. The writer uses local PAX headers.
    if block[156:157] not in (tarfile.REGTYPE, tarfile.DIRTYPE, tarfile.XHDTYPE):
        raise RestoreError("invalid or unsupported archive member")
    member = tarfile.TarInfo.frombuf(block, sys.getfilesystemencoding(), "surrogateescape")
    name, _, padding = block[:100].partition(b"\0")
    if any(padding) or any(block[345:500]) or member.linkname or member.size < 0:
        raise RestoreError("invalid archive member header")
    return member, name


def read_pax(archive, size):
    if not 0 < size <= MAX_PAX_BYTES:
        raise RestoreError("invalid archive extended header size")
    remaining = archive.read(size)
    if len(remaining) != size:
        raise RestoreError("truncated archive extended header")
    read_padding(archive, size)
    fields = {}
    while remaining:
        digits, separator, _ = remaining.partition(b" ")
        if not separator or len(digits) > 4 or not digits.isdigit():
            raise RestoreError("invalid archive extended header")
        length = int(digits)
        record = remaining[len(digits) + 1:length]
        key, equals, value = record[:-1].partition(b"=")
        if (length > len(remaining) or not record.endswith(b"\n") or not equals
                or key not in (b"path", b"mtime", b"hdrcharset") or key in fields):
            raise RestoreError("invalid or unsupported archive extended field")
        fields[key] = value
        remaining = remaining[length:]
    if (b"hdrcharset" in fields and fields[b"hdrcharset"] != b"BINARY"
            or b"mtime" in fields and re.fullmatch(rb"-?[0-9]+", fields[b"mtime"]) is None):
        raise RestoreError("invalid archive extended field value")
    return fields


def read_padding(archive, size):
    padding = -size % BLOCK
    if archive.read(padding) != bytes(padding):
        raise RestoreError("invalid archive member padding")


def read_member(archive, block):
    member, raw_name = read_header(block)
    fields = {}
    if member.type == tarfile.XHDTYPE:
        if raw_name != b"././@PaxHeader":
            raise RestoreError("invalid archive extended header name")
        fields = read_pax(archive, member.size)
        member, raw_name = read_header(archive.read(BLOCK))
        if member.type == tarfile.XHDTYPE:
            raise RestoreError("nested archive extended headers are unsupported")
    if b"path" in fields:
        name = (os.fsdecode(fields[b"path"]) if b"hdrcharset" in fields
                else fields[b"path"].decode("utf-8"))
        if raw_name != name.encode("ascii", "replace")[:100]:
            raise RestoreError("archive path does not match its extended header")
    else:
        name = os.fsdecode(raw_name)

    is_dir = member.type == tarfile.DIRTYPE
    if is_dir:
        name = name.removesuffix("/")  # The writer appends one slash to directory headers.
    if "\x00" in name or any(part in ("", ".", "..") for part in name.split("/")):
        raise RestoreError("unsafe or ambiguous archive path")
    if (is_dir and member.size != 0) or member.size > MAX_TAR_BYTES:
        raise RestoreError("invalid archive member size")
    return name, is_dir, member.size


def manifest_line(name, digest):
    name = os.fsencode(name)
    if any(char in name for char in (b"\\", b"\r", b"\n")):
        escaped = name.replace(b"\\", b"\\\\").replace(b"\r", b"\\r").replace(b"\n", b"\\n")
        return b"\\" + digest + b"  " + escaped + b"\n"
    return digest + b"  " + name + b"\n"


@contextmanager
def private_file(path):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as output:
        os.fchmod(output.fileno(), 0o600)
        yield output


def write_member(archive, destination, size):
    digest = hashlib.sha256()
    with private_file(destination) as output:
        while size:
            data = archive.read(min(size, 64 * 1024))
            if not data:
                raise RestoreError("truncated archive payload")
            output.write(data)
            digest.update(data)
            size -= len(data)
    return digest.hexdigest().encode("ascii")


def private_directory(path):
    path.mkdir(mode=0o700)
    path.chmod(0o700)


def stage_archive(archive, candidate, *, required_files=None, required_dirs=None, reserved=None):
    if required_files is None:
        required_files = REQUIRED_FILES
    if required_dirs is None:
        required_dirs = REQUIRED_DIRS
    if reserved is None:
        reserved = RESERVED
    dirs = set()
    files = set()
    hashes = []
    signed_trailer = []
    while (block := archive.read(BLOCK)) != ZERO_BLOCK:
        if len(files) + len(dirs) >= MAX_MEMBERS:
            raise RestoreError("archive exceeds the fixture member limit")
        name, is_dir, size = read_member(archive, block)
        if name in dirs or name in files or name in reserved:
            raise RestoreError("duplicate or reserved archive path")
        parent, _, _ = name.rpartition("/")
        if parent and parent not in dirs:
            raise RestoreError("archive member does not have an explicit parent directory")
        destination = candidate / name
        if MANIFEST in files:
            expected_name = (SIGNED_METADATA[len(signed_trailer)]
                             if len(signed_trailer) < len(SIGNED_METADATA) else None)
            if name != expected_name or is_dir or size == 0:
                raise RestoreError("unexpected data after the archive manifest")
            limit = manifest.MAX_MANIFEST_BYTES if name == METADATA else manifest.MAX_SIGNATURE_BYTES
            if size > limit:
                raise RestoreError("signed manifest metadata exceeds the fixture limit")
            data = archive.read(size)
            if len(data) != size:
                raise RestoreError("truncated signed manifest metadata")
            with private_file(destination) as output:
                output.write(data)
            signed_trailer.append(name)
            files.add(name)
        elif is_dir and name != MANIFEST:
            private_directory(destination)
            dirs.add(name)
        elif name == MANIFEST:
            expected = b"".join(hashes)
            if is_dir or size != len(expected) or archive.read(size) != expected:
                raise RestoreError("archive manifest does not match the payloads")
            with private_file(destination) as output:
                output.write(expected)
            files.add(name)
        else:
            hashes.append(manifest_line(name, write_member(archive, destination, size)))
            files.add(name)
        read_padding(archive, size)

    # The writer appends two zero blocks and pads to one tar record boundary.
    # The first zero block was already consumed by the loop condition.
    padding = BLOCK + (-(archive.tell() + BLOCK) % tarfile.RECORDSIZE)
    if archive.read(padding) != bytes(padding) or archive.read(1):
        raise RestoreError("archive end marker is incomplete or followed by unexpected data")
    if (MANIFEST not in files or not required_files <= files or not required_dirs <= dirs):
        raise RestoreError("a required archive file or directory is missing or has the wrong type")
    if signed_trailer and tuple(signed_trailer) != SIGNED_METADATA:
        raise RestoreError("signed manifest metadata is incomplete")
    return {"file_count": len(hashes), "directory_count": len(dirs),
            "signed_trailer": bool(signed_trailer)}


def stage_production_archive(archive, candidate):
    """Stage the production namespace without changing legacy fixture rules."""
    return stage_archive(
        archive, candidate, required_files=PRODUCTION_REQUIRED_FILES,
        reserved=PRODUCTION_RESERVED)


def authenticate_archive(candidate, home, signer, stats, *,
                         expected_format=manifest.FORMAT, require_signature=False):
    # Legacy payloads may share these names; only the validated trailer defines v2.
    if not stats["signed_trailer"]:
        if signer is not None or require_signature:
            raise RestoreError("trusted signer requires a signed archive")
        return 1
    if signer is None:
        raise RestoreError("signed archive requires a trusted signer fingerprint")
    metadata_path = candidate / METADATA
    try:
        document = metadata_path.read_bytes()
        parsed = manifest.parse_manifest(document, expected_format=expected_format)
        manifest.validate_payload(
            parsed, (candidate / MANIFEST).read_bytes(),
            file_count=stats["file_count"], directory_count=stats["directory_count"],
        )
        manifest.verify_detached(home, signer, metadata_path, candidate / SIGNATURE)
    except manifest.ManifestError:
        raise RestoreError("archive manifest authentication failed") from None
    return parsed["archive_version"]


def authenticate_production_archive(candidate, home, signer, stats):
    return authenticate_archive(
        candidate, home, signer, stats,
        expected_format=manifest.PRODUCTION_FORMAT, require_signature=True)


def check_sqlite(path):
    with path.open("rb") as database:
        header = database.read(20)
    # The writer emits a standalone snapshot in DELETE journal mode.
    if not header.startswith(b"SQLite format 3\0") or header[18:20] != b"\x01\x01":
        raise RestoreError("SQLite payload is not a standalone fixture snapshot")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as database:
            database.execute("PRAGMA trusted_schema=OFF")
            if database.execute("PRAGMA integrity_check(1)").fetchall() != [("ok",)]:
                raise RestoreError("SQLite integrity check failed")
    except sqlite3.Error:
        raise RestoreError("SQLite integrity check failed") from None


def publish_noreplace(stage_fd, stage_name, parent_fd, target_name):
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError:
        raise RestoreError("atomic no-replace publication is unavailable") from None
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    RENAME_NOREPLACE = 1
    if rename(stage_fd, os.fsencode(stage_name), parent_fd, os.fsencode(target_name), RENAME_NOREPLACE):
        if ctypes.get_errno() == errno.EEXIST:
            raise RestoreError("target directory already exists")
        raise RestoreError("atomic no-replace publication failed")


def restore_backup(args, *, production=False):
    profile = "production" if production else "fixture"
    if sys.platform != "linux":
        raise RestoreError(f"{profile} restore requires Linux")
    home = absolute_path(args.gpg_home)
    ciphertext_path = absolute_path(args.input)
    target = absolute_path(args.target_dir)
    if args.signer is not None and not manifest.FINGERPRINT.fullmatch(args.signer):
        raise RestoreError("signer must be a full hexadecimal fingerprint")
    if home.is_relative_to(Path.home() / ".gnupg"):
        raise RestoreError("use a dedicated fixture recovery GPG home")
    if target.is_relative_to(home):
        raise RestoreError("target directory must be outside the dedicated GPG home")
    if not target.name:
        raise RestoreError("target directory already exists")

    with open_directory(target.parent) as parent_fd:
        try:
            os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise RestoreError("target directory already exists")
        check_recovery_home(home)
        with open_directory(ciphertext_path.parent) as input_fd:
            fd = os.open(ciphertext_path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                         dir_fd=input_fd)
        with os.fdopen(fd, "rb") as ciphertext:
            info = os.fstat(ciphertext.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CIPHERTEXT_BYTES:
                raise RestoreError("input must be a nonempty regular ciphertext file within the fixture limit")
            with tempfile.TemporaryDirectory(prefix=f".{profile}-restore-", dir=f"/proc/self/fd/{parent_fd}") as stage:
                work = Path(stage)
                work.chmod(0o700)
                candidate = work / "tree"
                private_directory(candidate)
                with tempfile.NamedTemporaryFile(prefix="archive-", dir=work) as plaintext:
                    os.fchmod(plaintext.fileno(), 0o600)
                    decrypt_archive(ciphertext, home, plaintext)
                    if plaintext.seek(0, os.SEEK_END) > MAX_TAR_BYTES:
                        raise RestoreError("decrypted archive exceeds the fixture size limit")
                    plaintext.seek(0)
                    if production:
                        stats = stage_production_archive(plaintext, candidate)
                        authenticate_production_archive(candidate, home, args.signer, stats)
                    else:
                        stats = stage_archive(plaintext, candidate)
                        authenticate_archive(candidate, home, args.signer, stats)
                if production:
                    for database in SQLITE_DATABASES:
                        check_sqlite(candidate / database)
                else:
                    check_sqlite(candidate / DATABASE)
                    for database in OPTIONAL_DATABASES:
                        path = candidate / database
                        if path.exists():
                            check_sqlite(path)
                with open_directory(target.parent) as current_parent:
                    if not os.path.samestat(os.fstat(current_parent), os.fstat(parent_fd)):
                        raise RestoreError("target parent changed during restore")
                stage_fd = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    publish_noreplace(stage_fd, candidate.name, parent_fd, target.name)
                finally:
                    os.close(stage_fd)


def main(argv=None):
    try:
        restore_backup(arguments(argv))
    except RestoreError as error:
        print(f"fixture restore: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError):
        print("fixture restore: a local file or archive operation failed", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("fixture restore: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
