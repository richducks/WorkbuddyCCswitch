#!/usr/bin/env python3
"""Canonical, secret-free metadata and OpenPGP authentication for fixture backups."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


FORMAT = "ccswitchwb-synthetic-backup"
PRODUCTION_FORMAT = "ccswitchwb-production-backup"
SCHEMA_VERSION = 1
ARCHIVE_VERSION = 2
PRODUCTION_ARCHIVE_VERSION = 3
ARCHIVE_VERSIONS = {
    FORMAT: ARCHIVE_VERSION,
    PRODUCTION_FORMAT: PRODUCTION_ARCHIVE_VERSION,
}
MAX_MANIFEST_BYTES = 4096
MAX_SIGNATURE_BYTES = 16 * 1024
MAX_STATUS_BYTES = 64 * 1024
FIELDS = {
    "format", "schema_version", "archive_version", "payload_files",
    "payload_directories", "payload_manifest_bytes", "payload_manifest_sha256",
}
INTEGER_FIELDS = {
    "schema_version", "archive_version", "payload_files", "payload_directories",
    "payload_manifest_bytes",
}
FINGERPRINT = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")


class ManifestError(Exception):
    """A fixed diagnostic that does not expose manifest contents or local paths."""


def _object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ManifestError("manifest contains duplicate JSON fields")
        result[key] = value
    return result


def canonical_json(document):
    return (json.dumps(document, ensure_ascii=True, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def build_manifest(payload, *, file_count, directory_count):
    return build_profile_manifest(
        payload, file_count=file_count, directory_count=directory_count,
        archive_format=FORMAT, archive_version=ARCHIVE_VERSION)


def build_production_manifest(payload, *, file_count, directory_count):
    return build_profile_manifest(
        payload, file_count=file_count, directory_count=directory_count,
        archive_format=PRODUCTION_FORMAT, archive_version=PRODUCTION_ARCHIVE_VERSION)


def build_profile_manifest(payload, *, file_count, directory_count,
                           archive_format, archive_version):
    document = {
        "format": archive_format,
        "schema_version": SCHEMA_VERSION,
        "archive_version": archive_version,
        "payload_files": file_count,
        "payload_directories": directory_count,
        "payload_manifest_bytes": len(payload),
        "payload_manifest_sha256": hashlib.sha256(payload).hexdigest(),
    }
    return canonical_json(document)


def parse_manifest(data, *, expected_format=FORMAT):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_MANIFEST_BYTES:
        raise ManifestError("manifest has an invalid size")
    try:
        document = json.loads(data, object_pairs_hook=_object_without_duplicates)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ManifestError("manifest is not valid JSON") from None
    if not isinstance(document, dict) or set(document) != FIELDS:
        raise ManifestError("manifest fields do not match the supported schema")
    if document["format"] != expected_format or expected_format not in ARCHIVE_VERSIONS:
        raise ManifestError("manifest format is unsupported")
    if (document["schema_version"] != SCHEMA_VERSION
            or document["archive_version"] != ARCHIVE_VERSIONS[expected_format]):
        raise ManifestError("manifest version is unsupported")
    for key in INTEGER_FIELDS:
        if type(document[key]) is not int or document[key] < 0:
            raise ManifestError("manifest contains an invalid integer")
    if document["payload_files"] > 512 or document["payload_directories"] > 512:
        raise ManifestError("manifest member counts exceed the fixture limits")
    if document["payload_manifest_bytes"] > 32 * 1024 * 1024:
        raise ManifestError("manifest payload size exceeds the fixture limit")
    digest = document["payload_manifest_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ManifestError("manifest payload digest is invalid")
    try:
        canonical = canonical_json(document)
    except (TypeError, ValueError):
        raise ManifestError("manifest cannot be encoded canonically") from None
    if data != canonical:
        raise ManifestError("manifest is not canonical JSON")
    return document


def validate_payload(document, payload, *, file_count, directory_count):
    if (document["payload_manifest_bytes"] != len(payload)
            or document["payload_manifest_sha256"] != hashlib.sha256(payload).hexdigest()
            or document["payload_files"] != file_count
            or document["payload_directories"] != directory_count):
        raise ManifestError("signed manifest does not match the archived payloads")


def _gpg_command(home):
    return [
        "gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty",
        "--no-autostart", "--no-auto-key-locate", "--no-auto-key-retrieve",
        "--no-auto-key-import",
    ]


def sign_detached(home, signer, data):
    if not FINGERPRINT.fullmatch(signer.removesuffix("!")):
        raise ManifestError("signer must be a full hexadecimal fingerprint")
    try:
        result = subprocess.run(
            [*_gpg_command(home), "--local-user", signer, "--output", "-", "--detach-sign"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=False,
        )
    except FileNotFoundError:
        raise ManifestError("GnuPG executable was not found") from None
    except subprocess.TimeoutExpired:
        raise ManifestError("GnuPG manifest signing timed out") from None
    if result.returncode or not 0 < len(result.stdout) <= MAX_SIGNATURE_BYTES:
        raise ManifestError("GnuPG manifest signing failed")
    return result.stdout


def verify_detached(home, fingerprint, data_path, signature_path):
    if not FINGERPRINT.fullmatch(fingerprint):
        raise ManifestError("signer must be a full hexadecimal fingerprint")
    fingerprint = fingerprint.upper()
    # The restore staging path can itself be under /proc/self/fd/N. Pass the
    # actual input descriptors too: that N belongs to this process and would
    # otherwise be closed in the GnuPG child.
    with data_path.open("rb") as data, signature_path.open("rb") as signature, \
            tempfile.TemporaryFile(dir=Path(data_path).parent) as status:
        command = [
            *_gpg_command(home), "--status-fd", str(status.fileno()),
            "--exit-on-status-write-error", "--verify",
            f"/proc/self/fd/{signature.fileno()}", f"/proc/self/fd/{data.fileno()}",
        ]
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                pass_fds=(status.fileno(), data.fileno(), signature.fileno()),
                timeout=30, check=False,
            )
        except FileNotFoundError:
            raise ManifestError("GnuPG executable was not found") from None
        except subprocess.TimeoutExpired:
            raise ManifestError("GnuPG manifest verification timed out") from None
        status.seek(0)
        records = status.read(MAX_STATUS_BYTES + 1)

    events = {}
    for line in records.split(b"\n"):
        if line.startswith(b"[GNUPG:] "):
            event, _, value = line[9:].partition(b" ")
            events.setdefault(event, []).append(value)
    failures = {
        b"BADSIG", b"ERRSIG", b"EXPSIG", b"EXPKEYSIG", b"REVKEYSIG", b"NO_PUBKEY",
        b"KEYEXPIRED", b"KEYREVOKED", b"FAILURE", b"NODATA", b"BADARMOR",
    }
    if (result.returncode or len(records) > MAX_STATUS_BYTES
            or len(events.get(b"GOODSIG", ())) != 1
            or len(events.get(b"VALIDSIG", ())) != 1
            or any(event in events for event in failures)):
        raise ManifestError("manifest signature was not authenticated")
    fields = events[b"VALIDSIG"][0].split()
    if len(fields) < 10 or not any(
            value.decode("ascii", "ignore").upper() == fingerprint
            for value in (fields[0], fields[9])):
        raise ManifestError("manifest signer does not match the trusted fingerprint")
