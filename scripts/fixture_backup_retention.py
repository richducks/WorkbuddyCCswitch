#!/usr/bin/env python3
"""Plan retention for explicitly marked synthetic CCswitchWB backup directories."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile

import restore_fixture_backup as restore


MARKER = ".ccswitchwb-synthetic-backups"
MARKER_BYTES = b"CCswitchWB synthetic backup directory v1\n"


class RetentionError(Exception):
    """A diagnostic that does not expose archive contents."""


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--backup-dir", type=Path, required=True)
    parser.add_argument("--gpg-home", type=Path, required=True)
    parser.add_argument("--signer", help="require a v2 signature from this full fingerprint")
    parser.add_argument("--keep", type=int, default=7)
    parser.add_argument("--apply", action="store_true",
                        help="delete eligible excess synthetic backups")
    return parser.parse_args(argv)


@contextmanager
def open_backup_directory(path):
    """Yield a pinned, private directory with the exact synthetic opt-in marker."""
    directory = restore.absolute_path(path)
    with restore.open_directory(directory) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise RetentionError("backup directory must be private and owned by the current user")
        try:
            marker_fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(marker_fd, "rb") as marker:
                if not stat.S_ISREG(os.fstat(marker.fileno()).st_mode) or marker.read(
                        len(MARKER_BYTES) + 1) != MARKER_BYTES:
                    raise RetentionError("missing or incorrect synthetic backup marker")
        except FileNotFoundError:
            raise RetentionError("missing or incorrect synthetic backup marker") from None
        yield fd


def validate_backup(directory_fd, name, home, signer=None):
    """Decrypt and fully stage one candidate in a private temporary directory."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, "rb") as ciphertext:
        info = os.fstat(ciphertext.fileno())
        if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size
                <= restore.MAX_CIPHERTEXT_BYTES):
            raise RetentionError("invalid or damaged archive")
        with tempfile.TemporaryDirectory(prefix=".fixture-retention-",
                                         dir=f"/proc/self/fd/{directory_fd}") as stage:
            work = Path(stage)
            work.chmod(0o700)
            candidate = work / "tree"
            restore.private_directory(candidate)
            with tempfile.NamedTemporaryFile(prefix="archive-", dir=work) as plaintext:
                os.fchmod(plaintext.fileno(), 0o600)
                restore.decrypt_archive(ciphertext, home, plaintext)
                if plaintext.seek(0, os.SEEK_END) > restore.MAX_TAR_BYTES:
                    raise RetentionError("invalid or damaged archive")
                plaintext.seek(0)
                stats = restore.stage_archive(plaintext, candidate)
                restore.authenticate_archive(candidate, home, signer, stats)
            restore.check_sqlite(candidate / restore.DATABASE)


def scan_backups(directory_fd, home, signer=None):
    """Classify every directory entry; unknown or invalid entries are protected."""
    records = []
    for name in sorted(os.listdir(directory_fd)):
        record = {"name": name, "eligible": False, "reason": "protected"}
        try:
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            record["mtime_ns"] = info.st_mtime_ns
            if (name != MARKER and name.endswith(".tar.gpg")
                    and stat.S_ISREG(info.st_mode)):
                validate_backup(directory_fd, name, home, signer)
                record.update(eligible=True, reason="")
        except (OSError, RetentionError, restore.RestoreError, tarfile.TarError, ValueError):
            record["eligible"] = False
        records.append(record)
    return records


def remove_excess(directory_fd, names):
    """Unlink only names already classified as verified excess fixtures."""
    deleted = []
    failures = []
    for name in names:
        try:
            if not stat.S_ISREG(os.stat(name, dir_fd=directory_fd,
                                        follow_symlinks=False).st_mode):
                raise OSError("not a regular file")
            os.unlink(name, dir_fd=directory_fd)
        except OSError:
            failures.append(name)
        else:
            deleted.append(name)
    return deleted, failures


def run(args):
    if sys.platform != "linux":
        raise RetentionError("fixture backup retention requires Linux")
    if args.signer is not None and not restore.manifest.FINGERPRINT.fullmatch(args.signer):
        raise RetentionError("signer must be a full fingerprint")
    with open_backup_directory(args.backup_dir) as directory_fd:
        restore.check_recovery_home(args.gpg_home)
        records = scan_backups(directory_fd, args.gpg_home, args.signer)
        plan = create_plan(records, keep=args.keep)
        if args.apply:
            deleted, failures = remove_excess(directory_fd, plan["excess"])
        else:
            deleted, failures = [], []
    return {"mode": "apply" if args.apply else "dry-run", **plan,
            "deleted": deleted, "failures": failures}


def main(argv=None):
    try:
        report = run(arguments(argv))
    except RetentionError as error:
        print(f"fixture backup retention: {error}", file=sys.stderr)
        return 1
    except (restore.RestoreError, ValueError):
        print("fixture backup retention: invalid retention request", file=sys.stderr)
        return 1
    except OSError:
        print("fixture backup retention: a local file operation failed", file=sys.stderr)
        return 1
    print(json.dumps(report, separators=(",", ":")))
    return 0


def create_plan(records, *, keep):
    """Return newest-first valid backups to keep or remove; never remove invalid ones."""
    if type(keep) is not int or keep < 1:
        raise ValueError("keep must be a positive integer")
    records = list(records)
    names = [record["name"] for record in records]
    if len(set(names)) != len(names):
        raise ValueError("backup names must be unique")
    eligible = sorted(
        (record for record in records if record["eligible"]),
        key=lambda record: (-record["mtime_ns"], record["name"]),
    )
    protected = sorted(record["name"] for record in records if not record["eligible"])
    return {
        "keep": [record["name"] for record in eligible[:keep]],
        "excess": [record["name"] for record in eligible[keep:]],
        "protected": protected,
    }


if __name__ == "__main__":
    sys.exit(main())
