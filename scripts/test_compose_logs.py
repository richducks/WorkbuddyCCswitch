"""Offline assertions for the base services' container log retention."""

import unittest
from pathlib import Path

import yaml


class ComposeLogsTests(unittest.TestCase):
    def test_both_services_use_local_driver_with_explicit_rotation_limits(self):
        compose_path = Path(__file__).resolve().parents[1] / "docker-compose.yml"
        services = yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"]

        for name in ("workbuddy-hermes", "wb2api-panel"):
            with self.subTest(service=name):
                logging = services[name].get("logging", {})
                self.assertEqual(logging.get("driver"), "local")
                options = logging.get("options", {})
                self.assertEqual(options.get("max-size"), "20m")
                self.assertEqual(options.get("max-file"), "3")

    def test_main_service_forwards_configurable_mcp_inflight_limit(self):
        compose_path = Path(__file__).resolve().parents[1] / "docker-compose.yml"
        services = yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"]
        environment = services["workbuddy-hermes"]["environment"]

        self.assertEqual(
            environment.get("WB_MEDIA_MCP_MAX_INFLIGHT"),
            "${WB_MEDIA_MCP_MAX_INFLIGHT:-6}",
        )


if __name__ == "__main__":
    unittest.main()
