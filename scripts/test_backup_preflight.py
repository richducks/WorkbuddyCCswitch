import json
from pathlib import Path
import subprocess
import sys
import unittest

from backup_preflight import build_report


class BackupPreflightTests(unittest.TestCase):
    def setUp(self):
        self.mounts = [
            ("workbuddy-hermes", "/data/gateway", "bind", "data/gateway"),
            ("workbuddy-hermes", "/data/web", "bind", "data/web"),
            ("workbuddy-hermes", "/run/wb2api/config.json", "bind", "wb2api-panel/config.json"),
            ("wb2api-panel", "/app/config.json", "bind", "wb2api-panel/config.json"),
            ("wb2api-panel", "/app/auths", "bind", "wb2api-panel/auths"),
            ("wb2api-panel", "/app/data", "bind", "wb2api-panel/data"),
            ("wb2api-panel", "/app/logs", "bind", "wb2api-panel/logs"),
        ]

    def report(self, mounts=None, **changes):
        fields = dict(https_enabled=False, revision="a" * 40,
                      available_bytes=200, required_bytes=100)
        fields.update(changes)
        return build_report(self.mounts if mounts is None else mounts, **fields)

    def test_matches_expected_bindings_and_deduplicates_backup_sources(self):
        report = self.report()
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(len(report["matched"]), 7)
        self.assertEqual(report["backup_sources"].count("wb2api-panel/config.json"), 1)
        self.assertNotIn("wb2api-panel/logs", report["backup_sources"])
        self.assertEqual(report["capacity"]["status"], "sufficient")

    def test_reports_drift_without_echoing_untrusted_values(self):
        mounts = self.mounts[1:] + [
            ("workbuddy-hermes", "/data/gateway", "bind", "/private/SYNTHETIC-NOT-FOR-OUTPUT"),
            ("unrecognized", "/SYNTHETIC-NOT-FOR-OUTPUT", "volume", "arbitrary"),
        ]
        report = self.report(mounts, revision="SYNTHETIC-NOT-FOR-OUTPUT")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["mismatched"], [["workbuddy-hermes", "/data/gateway"]])
        self.assertEqual(report["unknown_count"], 1)
        self.assertNotIn("SYNTHETIC-NOT-FOR-OUTPUT", repr(report))
        self.assertIsNone(report["revision"])

    def test_duplicate_missing_and_missing_capacity_block(self):
        report = self.report(self.mounts[:-1] + self.mounts[:1], available_bytes=True)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["missing"], [["wb2api-panel", "/app/logs"]])
        self.assertEqual(report["duplicates"], [["workbuddy-hermes", "/data/gateway"]])
        self.assertEqual(report["capacity"]["status"], "unknown")

    def test_https_overlay_requires_review_even_with_matching_mounts(self):
        mounts = self.mounts + [
            ("workbuddy-https", "/etc/caddy/Caddyfile", "bind", "deploy/Caddyfile"),
            ("workbuddy-https", "/data", "volume", "workbuddy-caddy-data"),
            ("workbuddy-https", "/config", "volume", "workbuddy-caddy-config"),
        ]
        report = self.report(mounts, https_enabled=True)
        self.assertEqual(report["overlay_review"], ["deploy/Caddyfile", "workbuddy-caddy-config",
                                                   "workbuddy-caddy-data"])
        self.assertEqual(report["status"], "review_required")
        self.assertEqual(self.report(https_enabled=None)["status"], "blocked")

    def test_insufficient_capacity_blocks_even_with_matching_mounts(self):
        report = self.report(available_bytes=99)
        self.assertEqual(report["capacity"]["status"], "insufficient")
        self.assertEqual(report["status"], "blocked")


    def run_cli(self, data):
        return subprocess.run(
            [sys.executable, "-B", str(Path(__file__).with_name("backup_preflight.py"))],
            input=data, capture_output=True, timeout=10,
        )

    def evidence(self, **changes):
        fields = dict(schema_version=1, mounts=self.mounts, https_enabled=False,
                      revision="a" * 40, available_bytes=200, required_bytes=100)
        fields.update(changes)
        return json.dumps(fields).encode()

    def test_cli_reads_normalized_evidence_from_stdin(self):
        result = self.run_cli(self.evidence())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), self.report())

    def test_cli_emits_blocked_report_with_nonzero_exit(self):
        result = self.run_cli(self.evidence(available_bytes=99))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), self.report(available_bytes=99))

    def test_cli_reports_well_formed_unknown_mount_as_blocked(self):
        mounts = self.mounts + [("extra", "/extra", "bind", "SYNTHETIC-NOT-FOR-OUTPUT")]
        result = self.run_cli(self.evidence(mounts=mounts))
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["unknown_count"], 1)
        self.assertNotIn(b"SYNTHETIC-NOT-FOR-OUTPUT", result.stdout)

    def test_cli_rejects_invalid_input_without_echoing_it(self):
        for data in (b'\xff', b'{', b'null', b' ' * 65537,
                     b'{"schema_version": 1,' + self.evidence()[1:],
                     self.evidence(schema_version=True), self.evidence(mounts="not an array"),
                     self.evidence(mounts=[["extra", "/extra", "bind"]]),
                     self.evidence(mounts=[["extra", "/extra", "bind", None]]),
                     self.evidence(mounts=["SYNTHETIC-NOT-FOR-OUTPUT"]),
                     self.evidence(unknown="SYNTHETIC-NOT-FOR-OUTPUT")):
            with self.subTest(size=len(data)):
                result = self.run_cli(data)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(result.stderr.strip(), b"invalid preflight evidence")


if __name__ == "__main__":
    unittest.main()
