"""Offline tests for the disk watchdog, using synthetic volume data."""
import io
import os
import sys
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
try:
    import fcntl  # noqa: F401
except ImportError:  # Windows dev box
    sys.modules["fcntl"] = types.ModuleType("fcntl")

import boot  # noqa: E402
import notify  # noqa: E402

WEB = Path("synthetic-web-private-path")
GATEWAY = Path("synthetic-gateway-private-path")
VOLUMES = (("Web 数据卷", WEB), ("网关数据卷", GATEWAY))


def usage_percent(percent):
    return types.SimpleNamespace(total=100, used=percent, free=100 - percent)


class DiskWatchTests(unittest.TestCase):
    def run_watch(self, stop, usage):
        watcher = getattr(notify, "run_disk_watch", None)
        self.assertIsNotNone(watcher, "periodic stdout disk watcher is missing")
        output = io.StringIO()
        with redirect_stdout(output):
            watcher(VOLUMES, stop, usage=usage)
        return output.getvalue()

    def test_warns_at_threshold_once_per_volume_per_beijing_day(self):
        stop = threading.Event()
        # The third check crosses midnight in Beijing. The fourth returns to a
        # healthy Web volume while the gateway is still above threshold.
        times = iter((57598, 57599, 57600, 57601))
        readings = iter((84, 85, 85, 90, 85, 90, 84, 90))

        def wait(_interval):
            if next(finished):
                stop.set()
            return stop.is_set()

        finished = iter((False, False, False, True))
        usage = Mock(side_effect=lambda _path: usage_percent(next(readings)))
        with patch.object(stop, "wait", side_effect=wait) as sleeps, patch.object(
            notify.time, "time", side_effect=lambda: next(times)
        ):
            output = self.run_watch(stop, usage)

        self.assertEqual([call.args for call in sleeps.call_args_list], [(3600,)] * 4)
        lines = output.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("网关数据卷", lines[0])
        self.assertIn("85%", lines[0])
        self.assertIn("Web 数据卷", lines[1])
        self.assertIn("Web 数据卷", lines[2])
        self.assertIn("网关数据卷", lines[3])
        self.assertNotIn(str(WEB), output)
        self.assertNotIn(str(GATEWAY), output)

    def test_unreadable_volume_does_not_hide_another_warning_or_expose_error(self):
        stop = threading.Event()
        failure = OSError("synthetic-private-disk-error")

        def wait(_interval):
            stop.set()
            return True

        with patch.object(stop, "wait", side_effect=wait):
            output = self.run_watch(stop, Mock(side_effect=[failure, usage_percent(100)]))

        self.assertIn("网关数据卷", output)
        self.assertIn("100%", output)
        self.assertNotIn(str(failure), output)

    def test_already_stopped_watcher_does_not_probe(self):
        stop = threading.Event()
        stop.set()
        probe = Mock()
        self.assertEqual(self.run_watch(stop, probe), "")
        probe.assert_not_called()

    def test_does_not_warn_or_probe_next_volume_if_stopped_during_probe(self):
        stop = threading.Event()

        def probe(path):
            self.assertEqual(path, WEB)
            stop.set()
            return usage_percent(100)

        self.assertEqual(self.run_watch(stop, probe), "")

    def test_disk_webhook_alert_is_deduped_for_beijing_day(self):
        usage = usage_percent(85)
        try:
            alerts = notify.pending_alerts({}, {}, now=57599, disk=usage)
        except TypeError as exc:
            self.fail(f"disk usage is missing from the webhook alert checks: {exc}")
        key = "disk-high:1970-01-01"
        self.assertEqual([alert_key for alert_key, _ in alerts], [key])
        self.assertEqual(notify.pending_alerts({}, {key: 57599}, now=57599, disk=usage), [])
        self.assertEqual(
            [alert_key for alert_key, _ in notify.pending_alerts({}, {key: 57599}, now=57600, disk=usage)],
            ["disk-high:1970-01-02"],
        )
        self.assertEqual(notify.pending_alerts({}, {}, now=57599, disk=usage_percent(84)), [])


class BootLoggingTests(unittest.TestCase):
    def test_main_starts_disk_watch_without_webhook_and_stops_it_at_shutdown(self):
        watcher_thread = Mock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.multiple(boot, WEB_DATA=WEB, ROOT=GATEWAY),
            patch.object(boot, "init", return_value="synthetic-bridge-token"),
            patch.object(boot, "Gateway"),
            patch.object(boot, "Controller"),
            patch.object(boot, "console_server") as console,
            patch.object(boot, "build_server") as bridge,
            patch.object(boot.logging, "getLogger"),
            patch.object(boot.signal, "signal"),
            patch.object(boot.threading, "Thread", side_effect=lambda **kw: (
                watcher_thread if kw["name"] == "disk-watch" else Mock()
            )) as threads,
            redirect_stdout(io.StringIO()),
        ):
            def check_watcher_running():
                workers = [call.kwargs for call in threads.call_args_list]
                self.assertNotIn("notify", {worker["name"] for worker in workers})
                watchers = [worker for worker in workers if worker["name"] == "disk-watch"]
                self.assertEqual(len(watchers), 1)
                self.assertIs(watchers[0]["target"], notify.run_disk_watch)
                volumes, stop = watchers[0]["args"]
                self.assertEqual(tuple(volumes), VOLUMES)
                self.assertFalse(stop.is_set())
                watcher_thread.start.assert_called_once()
                bridge.return_value.shutdown.side_effect = lambda: self.assertTrue(stop.is_set())

            console.return_value.run.side_effect = check_watcher_running
            boot.main()
            bridge.return_value.shutdown.assert_called_once()

    def test_invalid_webhook_kind_logs_only_fixed_text(self):
        kind = "synthetic-private-kind\nsynthetic-injected-log"
        url = "https://example.invalid/hook/synthetic-private-url"
        output = io.StringIO()
        with (
            patch.dict(os.environ, {"WB_NOTIFY_WEBHOOK": url, "WB_NOTIFY_KIND": kind}, clear=True),
            patch.object(boot.threading, "Thread") as worker,
            redirect_stdout(output),
        ):
            boot.start_notify(Mock())
        self.assertEqual(worker.call_args.kwargs["args"][3], "generic")
        self.assertIn("WB_NOTIFY_KIND", output.getvalue())
        self.assertNotIn("synthetic-private", output.getvalue())
        self.assertNotIn("synthetic-injected-log", output.getvalue())

    def test_non_finite_webhook_interval_uses_default(self):
        env = {"WB_NOTIFY_WEBHOOK": "https://example.invalid/hook", "WB_NOTIFY_INTERVAL": "inf"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(boot.threading, "Thread") as worker,
            redirect_stdout(io.StringIO()),
        ):
            try:
                boot.start_notify(Mock())
            except OverflowError:
                self.fail("a non-finite optional webhook interval prevented startup")
        self.assertEqual(worker.call_args.kwargs["args"][4], 900)

    def test_existing_gateway_config_is_left_intact_when_retention_is_unset(self):
        raw_config = '{"gateway":{"apiKey":"synthetic-private-key"},"logs":{"retentionDays":0}}\n'
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "gateway"
            root.mkdir()
            config = root / "config.json"
            config.write_text(raw_config, encoding="utf-8")
            with (
                patch.multiple(boot, ROOT=root, WEB_DATA=Path(directory) / "web"),
                patch.object(boot, "ensure_token", return_value="synthetic-bridge-token"),
                redirect_stdout(output),
            ):
                boot.init()
            self.assertEqual(config.read_text(encoding="utf-8"), raw_config)
        self.assertIn("logs.retentionDays", output.getvalue())
        self.assertNotIn("synthetic-private-key", output.getvalue())


if __name__ == "__main__":
    unittest.main()
