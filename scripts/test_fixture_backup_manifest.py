#!/usr/bin/env python3
"""Tests for the synthetic backup manifest schema and signature trust checks."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import fixture_backup_manifest as manifest


class ManifestSchemaTests(unittest.TestCase):
    def setUp(self):
        self.payload = b"a" * 64 + b"  web/permissions.sqlite3\n"
        self.document = manifest.build_manifest(
            self.payload, file_count=1, directory_count=2)

    def test_canonical_manifest_binds_payload_without_secret_values(self):
        self.assertEqual(self.document, manifest.canonical_json(manifest.parse_manifest(self.document)))
        parsed = manifest.parse_manifest(self.document)
        self.assertEqual(parsed, {
            "format": "ccswitchwb-synthetic-backup",
            "schema_version": 1,
            "archive_version": 2,
            "payload_files": 1,
            "payload_directories": 2,
            "payload_manifest_bytes": len(self.payload),
            "payload_manifest_sha256": hashlib.sha256(self.payload).hexdigest(),
        })
        self.assertNotIn(b"synthetic-secret", self.document)
        self.assertNotIn(b"token", self.document)
        self.assertNotIn(b"/home/", self.document)
        manifest.validate_payload(parsed, self.payload, file_count=1, directory_count=2)

    def test_unknown_versions_fields_and_noncanonical_json_are_rejected(self):
        parsed = manifest.parse_manifest(self.document)
        cases = []
        for key, value in (("schema_version", 2), ("archive_version", 3),
                           ("payload_files", True), ("payload_directories", -1),
                           ("payload_manifest_sha256", "A" * 64)):
            changed = {**parsed, key: value}
            cases.append(manifest.canonical_json(changed))
        cases.extend([
            manifest.canonical_json({**parsed, "unexpected": "value"}),
            self.document + b"\n",
            self.document.replace(b'"format"', b'"format"', 1)[:-2] + b',"format":"ccswitchwb-synthetic-backup"}\n',
        ])
        for document in cases:
            with self.subTest(document=document[:100]):
                with self.assertRaises(manifest.ManifestError):
                    manifest.parse_manifest(document)

    def test_duplicate_json_keys_are_rejected(self):
        duplicate = self.document.replace(
            b'"archive_version":2', b'"archive_version":2,"archive_version":2')
        with self.assertRaises(manifest.ManifestError):
            manifest.parse_manifest(duplicate)

    def test_payload_digest_length_and_counts_must_match(self):
        parsed = manifest.parse_manifest(self.document)
        for kwargs in ({"payload": self.payload + b"x"},
                       {"file_count": 0}, {"directory_count": 3}):
            with self.subTest(kwargs=kwargs.keys()):
                arguments = {"payload": self.payload, "file_count": 1, "directory_count": 2}
                arguments.update(kwargs)
                with self.assertRaises(manifest.ManifestError):
                    manifest.validate_payload(parsed, **arguments)


class SignatureStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="fixture-manifest-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "recovery"
        self.home.mkdir(mode=0o700)
        self.data = self.base / "manifest.json"
        self.signature = self.base / "manifest.json.sig"
        self.data.write_bytes(b"{}\n")
        self.signature.write_bytes(b"synthetic signature")
        self.fingerprint = "A" * 40
        self.subkey = "B" * 40

    def run_verify(self, status, returncode=0, fingerprint=None):
        def simulate(command, *, pass_fds, **kwargs):
            os.write(pass_fds[0], status)
            return subprocess.CompletedProcess(command, returncode)
        with patch.object(manifest.subprocess, "run", simulate):
            return manifest.verify_detached(
                self.home, fingerprint or self.fingerprint, self.data, self.signature)

    def valid_status(self, first=None, primary=None):
        signer = (first or self.fingerprint).encode()
        primary = (primary or self.fingerprint).encode()
        return (b"[GNUPG:] NEWSIG\n[GNUPG:] GOODSIG " + signer + b" Fixture Signer\n"
                b"[GNUPG:] VALIDSIG " + signer
                + b" 2026-12-03 0 0 0 4 22 8 00 " + primary + b"\n")

    def test_valid_primary_and_subkey_signatures_are_accepted(self):
        self.run_verify(self.valid_status())
        self.run_verify(self.valid_status(first=self.subkey, primary=self.fingerprint))
        self.run_verify(self.valid_status(first=self.subkey, primary=self.subkey),
                        fingerprint=self.subkey)

    def test_missing_bad_wrong_or_multiple_valid_signatures_are_rejected(self):
        cases = [
            b"[GNUPG:] NEWSIG\n",
            self.valid_status().replace(b"GOODSIG", b"BADSIG"),
            self.valid_status(first="C" * 40, primary="C" * 40),
            self.valid_status() + self.valid_status(),
            self.valid_status() + b"[GNUPG:] FAILURE 12345 1\n",
        ]
        for status in cases:
            with self.subTest(status=status):
                with self.assertRaises(manifest.ManifestError):
                    self.run_verify(status)
        with self.assertRaises(manifest.ManifestError):
            self.run_verify(self.valid_status(), returncode=1)


if __name__ == "__main__":
    unittest.main()
