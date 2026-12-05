#!/usr/bin/env python3
"""Create authenticated production backups without a plaintext staging tree.

The caller must stop gateway, web, and media writes before invocation. Only the
minimal SQLite snapshots and ciphertext are staged in the private output parent.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import re
import stat
import sys
import tarfile
from typing import BinaryIO, cast

import create_fixture_backup as fixture
import fixture_backup_manifest as manifest


EXCLUDED = {
    "gateway/logs",
    "gateway/.manual-checkin.lock",
    *(f"web/cc-switch-export.db{suffix}" for suffix in ("", "-wal", "-shm", "-journal")),
}
MEDIA_ROOTS = ("media/config.json", "media/auths", "media/data")


def in_media_scope(relative):
    return relative in MEDIA_ROOTS or relative.startswith(("media/auths/", "media/data/"))


def add_directory(archive, budget, name, directory, directories):
    info = os.fstat(directory)
    member = tarfile.TarInfo(name)
    member.type = tarfile.DIRTYPE
    member.mode = stat.S_IMODE(info.st_mode)
    member.mtime = int(info.st_mtime)
    budget.addfile(archive, member)
    directories.add(name)


def snapshot_sqlite(web, device, snapshots):
    """Require independent, integrity-checked snapshots of both production databases."""
    return fixture.snapshot_sqlite(web, device, snapshots, optional_databases=())


def write_archive(gateway, web, media, device, snapshot, target, *, signing=None):
    """Write the production namespace from three already-open source directories."""
    budget = fixture.ArchiveBudget(target)
    hashes = []
    directories = set()
    expected_snapshots = {path.name for path in snapshot.iterdir()}
    archived_snapshots = set()
    with tarfile.open(fileobj=cast(BinaryIO, budget), mode="w|") as archive:
        for name, directory, include in (
            ("gateway", gateway, None),
            ("web", web, None),
            ("media", media, in_media_scope),
        ):
            add_directory(archive, budget, name, directory, directories)
            fixture.add_tree(
                archive, budget, directory, device, snapshot, hashes,
                archived_snapshots, directories, name + "/",
                exclude=EXCLUDED.__contains__, include=include, allow_sockets=True)
        if archived_snapshots != expected_snapshots:
            raise fixture.BackupError("SQLite snapshot set changed during backup")
        payload_manifest = b"".join(hashes)
        fixture.add_metadata(archive, budget, fixture.MANIFEST, payload_manifest)
        if signing is not None:
            signing_home, signer = signing
            document = manifest.build_production_manifest(
                payload_manifest, file_count=len(hashes), directory_count=len(directories))
            try:
                signature = manifest.sign_detached(signing_home, signer, document)
            except manifest.ManifestError as error:
                raise fixture.BackupError(str(error)) from None
            fixture.add_metadata(archive, budget, fixture.SIGNED_METADATA[0], document)
            fixture.add_metadata(archive, budget, fixture.SIGNED_METADATA[1], signature)


def encrypt_archive(command, recipient, ciphertext, roots, device, snapshot, *, signing):
    gateway, web, media = roots
    return fixture.encrypt_stream(
        command, recipient, ciphertext,
        lambda target: write_archive(
            gateway, web, media, device, snapshot, target, signing=signing))


def arguments(argv):
    parser = fixture.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--deployment-root", type=Path, required=True)
    parser.add_argument("--gpg-home", type=Path, required=True,
                        help="dedicated public-only encryption GNUPGHOME")
    parser.add_argument("--recipient", required=True, help="full encryption key fingerprint")
    parser.add_argument("--signing-gpg-home", type=Path, required=True)
    parser.add_argument("--signer", required=True, help="full signing key fingerprint")
    parser.add_argument("--output", type=Path, required=True,
                        help="new ciphertext name inside an existing 0700 directory")
    parser.add_argument("--acknowledge-production-source", action="store_true", required=True,
                        help="acknowledge that the source contains production data")
    return parser.parse_args(argv)


def create_backup(args):
    root = fixture.absolute_path(args.deployment_root)
    home = fixture.absolute_path(args.gpg_home)
    signing_home = fixture.absolute_path(args.signing_gpg_home)
    output = fixture.absolute_path(args.output)
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", args.recipient):
        raise fixture.BackupError("recipient must be a full hexadecimal fingerprint")
    if not manifest.FINGERPRINT.fullmatch(args.signer):
        raise fixture.BackupError("signer must be a full hexadecimal fingerprint")
    if output.is_relative_to(root):
        raise fixture.BackupError("output cannot be inside the deployment root")
    if home.is_relative_to(root) or home == Path.home() / ".gnupg":
        raise fixture.BackupError("use a dedicated GPG home outside the deployment root")
    if signing_home.is_relative_to(root) or signing_home == Path.home() / ".gnupg":
        raise fixture.BackupError("use a dedicated signing GPG home outside the deployment root")
    if output.is_relative_to(home) or output.is_relative_to(signing_home):
        raise fixture.BackupError("output cannot be inside a dedicated GPG home")
    if signing_home.is_relative_to(home) or home.is_relative_to(signing_home):
        raise fixture.BackupError("encryption and signing GPG homes must be separate")

    with ExitStack() as stack:
        root_fd = stack.enter_context(
            fixture.open_directory(root, "invalid deployment root or symlink in its path"))
        device = os.fstat(root_fd).st_dev
        fixture.require_entries(
            root_fd, device, directories=("data", "wb2api-panel"))
        data = stack.enter_context(fixture.fixture_dir(root_fd, "data", device))
        gateway = stack.enter_context(fixture.fixture_dir(data, "gateway", device))
        web = stack.enter_context(fixture.fixture_dir(data, "web", device))
        media = stack.enter_context(fixture.fixture_dir(root_fd, "wb2api-panel", device))
        fixture.require_entries(gateway, device, files=("config.json",))
        fixture.require_entries(
            web, device,
            files=("bridge.token", "permissions.secret", *fixture.DATABASES))
        fixture.require_entries(
            media, device, files=("config.json",), directories=("auths", "data"))
        output_fd = stack.enter_context(
            fixture.open_directory(
                output.parent, "invalid output directory or symlink in its path"))
        info = os.fstat(output_fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise fixture.BackupError("output directory must be owned by the user and have mode 0700")
        fixture.write_backup(
            args, home, output.name, output_fd, (gateway, web, media), web, device,
            snapshotter=snapshot_sqlite, encryptor=encrypt_archive,
            temp_prefix=".production-backup-")


def main(argv=None):
    try:
        create_backup(arguments(argv))
    except fixture.BackupError as error:
        print(f"production backup: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError, ValueError, RecursionError):
        print("production backup: a local file or archive operation failed", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("production backup: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
