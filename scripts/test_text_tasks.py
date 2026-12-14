"""Read-only text request history contracts (offline fixture)."""
import sqlite3
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
dispatch_console_api = importlib.import_module("console_routes").dispatch_console_api
UsageService = importlib.import_module("services.usage").UsageService


class TextTaskTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.web = Path(work.name)
        self.service = UsageService(self.web, self.web, lambda path: path.read_text())

    def test_missing_ledger_is_not_a_successful_empty_history(self):
        self.assertFalse(self.service.recent_gateway_requests()["available"])

    def test_recent_gateway_only_without_private_error_or_prompt(self):
        with sqlite3.connect(self.web / "usage_ledger.db") as db:
            db.execute("CREATE TABLE requests (created_ts INTEGER, model TEXT, resolved_model TEXT, "
                       "status_code INTEGER, latency_ms INTEGER, chain TEXT, error_message TEXT)")
            db.executemany("INSERT INTO requests VALUES (?,?,?,?,?,?,?)", [
                (1, "model-a", None, 401, 10, "gateway", "secret detail"),
                (2, "model-b", "resolved", 200, 20, "gateway", "prompt"),
                (3, "model-c", None, 500, 30, "codex", "private"),
            ])
        with patch.dict("os.environ", {"WB_LEDGER_DB": str(self.web / "usage_ledger.db")}):
            payload = self.service.recent_gateway_requests()
        self.assertTrue(payload["available"])
        self.assertEqual([item["model"] for item in payload["items"]], ["resolved", "model-a"])
        self.assertEqual(payload["items"][1]["status"], 401)
        self.assertNotIn("secret detail", str(payload))
        self.assertNotIn("prompt", str(payload))

    def test_route_dispatches_read_only_history(self):
        class Controller:
            def recent_gateway_requests(self):
                return {"available": True, "items": []}
        status, payload = dispatch_console_api(Controller(), "GET", "/api/text/tasks", {}, {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["available"])


if __name__ == "__main__":
    unittest.main()
