import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import downgrade_reserve as dr


class DowngradeReserveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reserve = self.root / "reserve.json"
        self.backup = self.root / "reserve.before-downgrade.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_preserves_original_and_converts_objects_to_floors(self):
        original = b'{\n  "workbuddy.json": {"floor": 21.0, "trigger": 28.0},\n  "workbuddy2.json": 30.0\n}\n'
        self.reserve.write_bytes(original)
        result = subprocess.run(
            [sys.executable, str(Path(dr.__file__)), "--reserve", str(self.reserve),
             "--backup", str(self.backup), "--apply"],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.backup.read_bytes(), original)
        self.assertEqual(json.loads(self.reserve.read_text()), {
            "workbuddy.json": 21.0, "workbuddy2.json": 30.0,
        })
        report = json.loads(result.stdout)
        self.assertEqual(report["converted"], 1)
        self.assertEqual(report["hysteresis_lost"], 1)
        self.assertTrue(report["applied"])

    def test_dry_run_and_invalid_config_never_write(self):
        original = b'{"workbuddy.json":{"floor":21,"trigger":28}}'
        self.reserve.write_bytes(original)
        report = dr.convert_file(self.reserve, self.backup, apply=False)
        self.assertFalse(report["applied"])
        self.assertEqual(self.reserve.read_bytes(), original)
        self.assertFalse(self.backup.exists())
        self.reserve.write_text('{"workbuddy.json":{"floor":21,"trigger":20}}')
        with self.assertRaisesRegex(ValueError, "trigger"):
            dr.convert_file(self.reserve, self.backup, apply=True)
        self.assertEqual(self.reserve.read_text(), '{"workbuddy.json":{"floor":21,"trigger":20}}')
        self.assertFalse(self.backup.exists())

    def test_existing_backup_and_target_write_failure_preserve_source(self):
        original = b'{"workbuddy.json":{"floor":21,"trigger":28}}'
        self.reserve.write_bytes(original)
        self.backup.write_bytes(b"keep me")
        with self.assertRaisesRegex(FileExistsError, "backup"):
            dr.convert_file(self.reserve, self.backup, apply=True)
        self.assertEqual(self.reserve.read_bytes(), original)
        self.assertEqual(self.backup.read_bytes(), b"keep me")
        self.backup.unlink()
        with patch.object(dr, "atomic_write", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                dr.convert_file(self.reserve, self.backup, apply=True)
        self.assertEqual(self.reserve.read_bytes(), original)
        self.assertEqual(self.backup.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
