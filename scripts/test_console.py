#!/usr/bin/env python3
"""Offline regressions for the console. No real credentials or gateway."""
import importlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

boot = importlib.import_module("boot")
ctrl = importlib.import_module("controller")


class GatewayContractTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.web = self.root / "web"
        self.web.mkdir()
        self.binary = self.root / "gateway-fixture"
        self.port = 19317
        self.spawn = Mock()
        for stub in (
            patch.multiple(ctrl, ROOT=self.root, WEB_DATA=self.web, BIN=self.binary, GW_PORT=self.port),
            patch.object(ctrl, "os", SimpleNamespace(environ={"GATEWAY_TEST_ENV": "fixture"})),
            patch.multiple(ctrl.subprocess, run=Mock(return_value=SimpleNamespace(stdout="fixture\n")), Popen=self.spawn),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.gateway = ctrl.Gateway()

    def test_gateway_contract_resolves_replaced_subprocess_at_each_operation(self):
        class ReplacementTimeoutExpired(Exception):
            pass

        # If the original module is used, setUp's guard returns an exited process.
        self.spawn.return_value.poll.return_value = 0
        version_api = SimpleNamespace(run=Mock(return_value=SimpleNamespace(stdout="replacement version\n")))
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [ReplacementTimeoutExpired(), -9]
        serve_api = SimpleNamespace(Popen=Mock(return_value=proc), STDOUT=object(), DEVNULL=object())
        stop_api = SimpleNamespace(TimeoutExpired=ReplacementTimeoutExpired)

        with self.subTest(operation="version"), patch.object(ctrl, "subprocess", version_api):
            gateway = ctrl.Gateway()
            version_api.run.assert_called_once_with(
                [str(self.binary), "version"], cwd=self.root, capture_output=True,
                text=True, check=True, timeout=10,
            )
            self.assertEqual(gateway.version, "replacement version")

        with self.subTest(operation="serve"), patch.object(ctrl, "subprocess", serve_api):
            gateway.start()
            serve_api.Popen.assert_called_once()
            args, kwargs = serve_api.Popen.call_args
            self.assertEqual(args, ([str(self.binary), "serve", "-addr", "0.0.0.0", "-port", str(self.port)],))
            self.assertIs(kwargs["stderr"], serve_api.STDOUT)
            self.assertIs(kwargs["stdin"], serve_api.DEVNULL)

        with self.subTest(operation="stop"), patch.object(ctrl, "subprocess", stop_api):
            gateway.stop(timeout=2)
            self.assertEqual(proc.method_calls, [
                call.poll(), call.terminate(), call.wait(2), call.kill(), call.wait(timeout=10),
            ])
            self.assertIsNone(gateway.proc)

    def test_gateway_contract_consumes_preserve_marker_on_first_spawn(self):
        marker = self.web / ".preserve-checkin-once"
        marker.touch()
        first = Mock()
        first.poll.return_value = None
        self.spawn.side_effect = [first, Mock()]

        self.gateway.start()
        self.assertFalse(marker.exists())
        first.poll.return_value = 1
        self.gateway.start()
        self.assertFalse(marker.exists())

        command = [str(self.binary), "serve", "-addr", "0.0.0.0", "-port", str(self.port)]
        options = {"cwd": self.root, "stderr": ctrl.subprocess.STDOUT, "stdin": ctrl.subprocess.DEVNULL}
        env = {
            "GATEWAY_TEST_ENV": "fixture",
            "WB_MANUAL_CHECKIN_SOCKET": str(self.web / "manual-checkin.sock"),
            "WB_AUTO_CHECKIN_DISABLED_FILE": str(self.web / "auto-checkin.disabled"),
        }
        self.assertEqual(self.spawn.call_args_list, [
            call(command, **options, env={**env, "WB_PRESERVE_CHECKIN_SCHEDULE": "1"}),
            call(command, **options, env=env),
        ])

    def test_gateway_contract_start_keeps_live_process(self):
        proc = self.spawn.return_value
        proc.poll.return_value = None

        self.gateway.start()
        self.gateway.start()

        self.spawn.assert_called_once()
        self.assertIs(self.gateway.proc, proc)
        self.assertTrue(self.gateway.alive())

    def test_gateway_contract_stop_kills_and_reaps_after_timeout(self):
        proc = self.spawn.return_value
        proc.poll.return_value = None
        proc.wait.side_effect = [ctrl.subprocess.TimeoutExpired(cmd=str(self.binary), timeout=2), -9]
        self.gateway.start()

        self.gateway.stop(timeout=2)

        self.assertEqual(proc.method_calls, [
            call.poll(), call.terminate(), call.wait(2), call.kill(), call.wait(timeout=10),
        ])
        self.assertIsNone(self.gateway.proc)
        self.assertFalse(self.gateway.alive())


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.web = self.root / "web"
        self.web.mkdir()
        for name, value in (("ROOT", self.root), ("WEB_DATA", self.web)):
            stub = patch.object(ctrl, name, value)
            stub.start()
            self.addCleanup(stub.stop)
        (self.root / "workbuddy-status.json").write_text('{"accounts": [], "updatedAt": 0}')
        self.console = ctrl.Controller(SimpleNamespace(version="test", alive=lambda: True))

    def test_checkin_only_marker_precedes_login_and_promotion_preserves_credential(self):
        name = "workbuddy2.json"
        credential = self.root / name
        marker = self.root / (name + ".checkin-only")

        def login(*args, **kwargs):
            self.assertTrue(marker.is_file())
            credential.write_text("fixture")
            return Mock(stdout=io.StringIO(), poll=lambda: 0)

        def run_pump(*, target, args, daemon):
            return SimpleNamespace(start=lambda: target(*args))

        with patch.object(ctrl.subprocess, "Popen", side_effect=login), patch.object(
            ctrl.threading, "Thread", side_effect=run_pump
        ):
            self.assertEqual(self.console.add_account(checkin_only=True)["file"], name)
        with self.assertRaisesRegex(ValueError, "仅参与自动签到"):
            self.console.manual_checkin(name)
        with patch.object(self.console, "hermes", return_value={}), patch.object(
            self.console, "model_catalog", return_value=[]
        ):
            self.assertTrue(self.console.status()["accounts"][0]["checkinOnly"])
            self.console.set_account_pool(name, checkin_only=False)
            self.assertFalse(self.console.status()["accounts"][0]["checkinOnly"])
            self.console.set_account_pool(name, checkin_only=True)
            self.assertTrue(self.console.status()["accounts"][0]["checkinOnly"])
            self.assertEqual(credential.read_text(), "fixture")
            self.console.set_account_pool(name, checkin_only=False)
            self.assertFalse(self.console.status()["accounts"][0]["checkinOnly"])
        self.assertEqual(credential.read_text(), "fixture")
        self.assertFalse(marker.exists())

    def test_permissions_server_errors_propagate(self):
        with patch.object(boot, "build_permissions_server", side_effect=RuntimeError("bootstrap failed")):
            with self.assertRaisesRegex(RuntimeError, "bootstrap failed"):
                boot.console_server(self.console)

    def test_stale_snapshot_cannot_confirm_today_checkin_or_growth(self):
        now = time.time()
        account = {
            "path": "workbuddy.json", "uid": "fixture", "edition": "cn", "state": "active",
            "checkin": {"date": ctrl.day(), "status": "success"},
            "growth": {"updatedAt": now, "checkedIn": True},
        }
        for updated, label in ((now - 60, "今日未确认"), (now, "已签到")):
            with self.subTest(updated=updated), patch.object(
                self.console, "_status_doc", return_value={"updatedAt": updated, "accounts": [account]}
            ):
                row = self.console.status()["accounts"][0]
                self.assertEqual(row["checkin"]["label"], label)
                self.assertEqual(row["growth"], account["growth"] if updated == now else None)

    def test_credit_batches_are_not_inferred_from_legacy_expiry_or_stale_snapshots(self):
        now = time.time()
        account = {"path": "workbuddy.json", "quotaKnown": True, "quotaExpireAt": now + 3600}
        batch = {"name": "奖励积分", "total": 50, "used": 25, "remaining": 25, "expiresAt": now + 600}
        for updated, details, expected in ((now, {}, []), (now, {"creditBatches": [batch]}, [batch]),
                                           (now - 60, {"creditBatches": [batch]}, [])):
            with self.subTest(updated=updated, details=details), patch.object(
                self.console, "_status_doc", return_value={"updatedAt": updated, "accounts": [account | details]}
            ):
                self.assertEqual(self.console.status()["accounts"][0]["quota"]["batches"], expected)

    def test_account_view_passes_reserve_blocked(self):
        # 变频方案：保护线暂扣状态透传到账号视图，供前端显示「保护线暂扣」徽章。
        # 与 edition/state 同级身份字段：快照过期仍透传（新鲜度门禁只作用于 creditBatches）
        now = time.time()
        account = {"path": "workbuddy.json", "quotaKnown": True, "quotaExpireAt": now + 3600}
        for updated, details, expected_blocked in (
            (now, {"reserveBlocked": True}, True),
            (now, {}, False),
            (now - 60, {"reserveBlocked": True}, True),
        ):
            with self.subTest(details=details), patch.object(
                self.console, "_status_doc", return_value={"updatedAt": updated, "accounts": [account | details]}
            ):
                row = self.console.status()["accounts"][0]
                self.assertEqual(row["reserveBlocked"], expected_blocked)

    def test_account_auto_checkin_overrides_legacy_default_and_survives_move(self):
        from console_routes import dispatch_console_api

        first, second = "workbuddy.json", "workbuddy2.json"
        for name in (first, second):
            (self.root / name).write_text("{}")
        self.console.set_auto_checkin(False)
        self.assertEqual(dispatch_console_api(self.console, "POST", "/api/checkin/settings", {},
                                              {"file": first, "enabled": True}), (200, {"enabled": True}))
        self.console.set_account_pool(first, checkin_only=True)
        saved = ctrl.Controller(self.console.gateway)
        self.assertEqual({a["file"]: a["autoCheckinEnabled"] for a in saved.status()["accounts"]},
                         {first: True, second: False})
        saved.set_auto_checkin(True)
        dispatch_console_api(saved, "POST", "/api/checkin/settings", {}, {"file": first, "enabled": False})
        self.assertEqual({a["file"]: a["autoCheckinEnabled"] for a in saved.status()["accounts"]},
                         {first: False, second: True})
        with self.assertRaises(ValueError):
            dispatch_console_api(saved, "POST", "/api/checkin/settings", {},
                                 {"file": "workbuddy3.json", "enabled": True})

    def test_failed_scheduling_write_preserves_previous_config(self):
        for setter, path, initial, update, expected in (
            (self.console.set_reserve, self.console.reserves_path, (25,), (30, 40), {"floor": 25.0, "trigger": 25.0}),
            (self.console.set_pin, self.console.pins_path, (True,), (False,), 1),
        ):
            with self.subTest(path=path.name):
                name = "workbuddy.json"
                setter(name, *initial)
                with patch.object(ctrl.os, "fsync", side_effect=OSError("disk full")):
                    with self.assertRaisesRegex(OSError, "disk full"):
                        setter(name, *update)
                self.assertEqual(json.loads(path.read_bytes()), {name: expected})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_reserve_defaults_are_300_floor_and_1000_trigger(self):
        name = "workbuddy-default.json"
        (self.root / name).write_text("{}", encoding="utf-8")
        (self.root / "workbuddy-status.json").write_text(json.dumps({
            "accounts": [{"path": str(self.root / name), "nickname": "默认账号",
                          "quotaRemaining": 500, "quotaKnown": True}],
            "updatedAt": int(time.time()),
        }), encoding="utf-8")
        account = next(a for a in self.console.status()["accounts"] if a["file"] == name)
        self.assertEqual(account["quota"]["reserve"], 300.0)
        self.assertEqual(account["quota"]["trigger"], 1000.0)
        self.assertEqual(account["label"], f"账号 1 · {name}")

    def test_reserve_tooltips_and_fallback_match_defaults(self):
        # 评论1：提示文案与前端兜底值必须跟网关/控制器的 300/1000 一致。
        html = (Path(__file__).resolve().parents[1] / "app" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("0 表示不保留，默认 300", html)
        self.assertIn("只有剩余积分低于该值才暂停调度", html)
        self.assertIn("1000 是恢复阈值，不是暂停阈值", html)
        self.assertIn("默认 1000，且不得低于最低保留值", html)
        self.assertIn("低于 1000 但高于最低保留值不会暂停", html)
        self.assertNotIn("0 表示不保留，默认 100", html)
        self.assertNotIn("默认与最低保留值相同", html)
        self.assertIn("q && q.reserve != null ? q.reserve : 300", html)
        self.assertIn("q && q.trigger != null ? q.trigger : (q && q.reserve != null ? reserve : 1000)", html)

    def test_reserve_hysteresis_params(self):
        name = "workbuddy.json"
        # 变频方案：floor=最低保留值，trigger=触发消耗值；trigger < floor 校验拒绝。
        self.console.set_reserve(name, 21, 28)
        self.assertEqual(self.console.reserves()[name], {"floor": 21.0, "trigger": 28.0})
        with self.assertRaisesRegex(ValueError, "触发消耗值不能低于最低保留值"):
            self.console.set_reserve(name, 30, 20)
        with self.assertRaisesRegex(ValueError, "最低保留值必须是非负数字"):
            self.console.set_reserve(name, -1)
        # trigger 缺省 = floor（无滞回）；旧格式纯数字读回为无滞回参数。
        self.console.set_reserve(name, 50)
        self.assertEqual(self.console.reserves()[name], {"floor": 50.0, "trigger": 50.0})
        self.console.reserves_path.write_text(json.dumps({"legacy.json": 25}), encoding="utf-8")
        self.assertEqual(self.console.reserves()["legacy.json"], {"floor": 25.0, "trigger": 25.0})
        # 批量应用校验与逐账号写入一致。
        (ctrl.ROOT / name).write_text("{}", encoding="utf-8")
        count = self.console.set_reserve_all(21, 28)
        expected = [p.name for p in ctrl.ROOT.glob("workbuddy*.json")
                    if p.is_file() and p.name != "workbuddy-status.json"]
        self.assertEqual(count, len(expected))
        self.assertEqual(self.console.reserves()[name], {"floor": 21.0, "trigger": 28.0})

    def test_reserve_batch_write_failure_preserves_whole_previous_config(self):
        for name in ("workbuddy.json", "workbuddy2.json"):
            (self.root / name).write_text("{}")
        original = {
            "workbuddy.json": {"floor": 10.0, "trigger": 20.0},
            "workbuddy2.json": {"floor": 30.0, "trigger": 40.0},
        }
        path = self.console.reserves_path
        path.write_text(json.dumps(original))
        real_atomic = ctrl.atomic
        calls = []

        def fail_when_second_account_is_updated(target, payload):
            document = json.loads(payload)
            calls.append(document)
            if document["workbuddy2.json"]["floor"] == 91:
                raise OSError("disk full")
            real_atomic(target, payload)

        with patch.object(ctrl, "atomic", side_effect=fail_when_second_account_is_updated):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.console.set_reserve_all(91, 99)
        self.assertEqual(json.loads(path.read_text()), original)
        self.assertEqual(len(calls), 1)

    def test_existing_blank_token_fails_closed(self):
        token = self.web / "bridge.token"
        token.write_text("\n")
        with self.assertRaisesRegex(ValueError, "令牌文件为空"):
            boot.ensure_token(token)

    def test_catalog_serves_cache_without_starting_a_second_refresh(self):
        started = threading.Event()
        release = threading.Event()

        def fetch():
            started.set()
            release.wait(3)
            return [{"id": "next"}]

        result = []
        with patch.object(self.console, "_fetch_catalog", side_effect=fetch) as loader:
            first = threading.Thread(target=self.console.model_catalog, daemon=True)
            second = threading.Thread(target=lambda: result.append(self.console.model_catalog()), daemon=True)
            first.start()
            try:
                self.assertTrue(started.wait(2))
                second.start()
                second.join(1)
                self.assertFalse(second.is_alive(), "a second reader must not wait for the gateway")
                self.assertEqual(result, [[]])
                self.assertEqual(loader.call_count, 1)
            finally:
                release.set()
                first.join(2)
                if second.ident is not None:
                    second.join(2)
            self.assertEqual(self.console.model_catalog(), [{"id": "next"}])

    def test_malformed_model_catalog_returns_empty(self):
        with patch.object(self.console, "api_key", return_value="fixture"):
            for payload in ([1], {"data": 42}):
                with self.subTest(payload=payload), patch.object(
                    ctrl.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())
                ):
                    self.assertEqual(self.console._fetch_catalog(), [])

    def test_catalog_skips_bad_rows_and_capabilities(self):
        payload = {"data": [None, {"id": "ok", "capabilities_by_site": {"cn": True}, "context_length": 8192}]}
        with patch.object(self.console, "api_key", return_value="fixture"), patch.object(
            ctrl.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())
        ):
            self.assertEqual(self.console.model_catalog(), [{"id": "ok", "context_length": 8192}])

    def test_gateway_routes_serve_output_to_container_without_opening_legacy_log(self):
        logs = self.root / "logs"
        logs.mkdir()
        legacy = logs / "stdout.log"
        legacy.symlink_to(self.root / "missing.log")
        proc = Mock()
        proc.poll.return_value = 0
        with patch.object(ctrl.subprocess, "run"), patch.object(ctrl.subprocess, "Popen", return_value=proc) as spawn:
            gw = ctrl.Gateway()
            try:
                gw.start()
                self.assertIsNone(spawn.call_args.kwargs.get("stdout"))
                self.assertEqual(spawn.call_args.kwargs["stderr"], ctrl.subprocess.STDOUT)
                self.assertFalse(legacy.exists(), "must not follow the old log path")
            finally:
                gw.stop()

    def test_startup_preserves_legacy_gateway_stdout(self):
        logs = self.root / "logs"
        logs.mkdir()
        legacy = logs / "stdout.log"
        content = b"X" * 24 + b"retained"
        legacy.write_bytes(content)
        boot.trim_logs(self.root, keep_bytes=8)
        self.assertEqual(legacy.read_bytes(), content)

    def test_supervisor_backs_off_when_new_children_exit_immediately(self):
        gw = ctrl.Gateway.__new__(ctrl.Gateway)
        crashed = SimpleNamespace(poll=lambda: 1, returncode=1)
        gw.proc, gw._lock, gw._shutdown = crashed, threading.Lock(), False
        delays = []

        def spawn():
            gw.proc = crashed
            gw._shutdown = len(delays) >= 4

        gw._spawn = spawn
        with patch.object(ctrl.time, "sleep", side_effect=delays.append):
            gw.supervise(poll_seconds=5)
        self.assertEqual(delays, [5, 10, 20, 30])

    def test_trim_replaces_large_log_without_touching_stale_temp_link(self):
        logs = self.root / "logs"
        logs.mkdir()
        log = logs / "large.log"
        log.write_bytes(b"X" * 24 + b"retained")
        other = self.root / "unrelated.txt"
        other.write_bytes(b"leave unchanged")
        (logs / "large.log.trim").symlink_to(other)
        boot.trim_logs(self.root, keep_bytes=8)
        self.assertEqual(other.read_bytes(), b"leave unchanged")
        self.assertEqual(log.read_bytes(), b"retained")

    def test_existing_login_must_exit_before_another_can_start(self):
        proc = Mock()
        proc.poll.return_value = None
        with patch.object(ctrl.subprocess, "Popen", return_value=proc) as spawn, patch.object(ctrl.threading, "Thread"):
            sid = self.console.add_account()["sessionId"]
            with self.assertRaises(ValueError):
                self.console.add_account()
            self.console.cancel_session(sid)
            with self.assertRaises(ValueError):
                self.console.add_account()
            self.assertEqual(spawn.call_count, 1)
            proc.terminate.assert_called_once()

    def test_completed_login_leaves_no_qr_log(self):
        proc = Mock(stdout=io.StringIO("fixture login output\n"), returncode=0)
        proc.poll.return_value = 0
        with patch.object(ctrl.subprocess, "Popen", return_value=proc), patch.object(ctrl.threading, "Thread"):
            sid = self.console.add_account()["sessionId"]
        self.console._pump(self.console.sessions[sid])
        self.assertEqual(self.console.get_session(sid)["status"], "done")
        self.assertEqual(self.console.get_session(sid)["output"], "")
        self.assertEqual(list(self.web.glob("login-*.log")), [])

    def test_resume_login_reuses_existing_credential_file(self):
        # 继续扫码：凭据存在时复用原文件重新登录；三条校验先于 Popen 发生。
        name = "workbuddy2.json"
        (self.root / name).write_text("{}")
        (self.root / (name + ".checkin-only")).write_text("checkin-only\n")
        with self.assertRaisesRegex(ValueError, "账号文件名无效"):
            self.console.add_account(file="../escape.json")
        with self.assertRaisesRegex(ValueError, "账号凭据文件不存在"):
            self.console.add_account(file="workbuddy9.json")
        with self.assertRaisesRegex(ValueError, "账号池类型不匹配"):
            self.console.add_account(file=name, checkin_only=False)
        proc = Mock(stdout=io.StringIO(), poll=lambda: None)
        with patch.object(ctrl.subprocess, "Popen", return_value=proc) as spawn, \
                patch.object(ctrl.threading, "Thread"):
            result = self.console.add_account(file=name, checkin_only=True)
        self.assertEqual(result["file"], name)
        self.assertEqual(spawn.call_args.args[0][3], name)  # [BIN, "login", "-auth", file]
        self.assertTrue((self.root / (name + ".checkin-only")).is_file())

    def test_remove_account_archives_credential_into_disabled(self):
        name = "workbuddy2.json"
        (self.root / name).write_text("{}")
        self.console.remove_account(name)
        self.assertFalse((self.root / name).exists())
        self.assertTrue((self.root / ".disabled" / name).is_file())
        with self.assertRaisesRegex(ValueError, "凭据文件名无效"):
            self.console.remove_account("../escape.json")
        with self.assertRaisesRegex(ValueError, "凭据文件不存在"):
            self.console.remove_account(name)

    def test_disabled_account_marker_operations_still_work(self):
        # 网关暂停的账号凭据被改名为 <file>.disabled；池/自动签到/移除只动旁路
        # 文件，必须照常可用，否则控制台「代签到」会误报「凭据文件不存在」。
        name = "workbuddy2.json"
        (self.root / (name + ".disabled")).write_text("{}")
        self.console.set_account_pool(name, checkin_only=True)
        self.assertTrue((self.root / (name + ".checkin-only")).is_file())
        self.assertTrue(self.console.set_account_auto_checkin(name, True))
        self.assertTrue((self.root / (name + ".auto-checkin")).is_file())
        with self.assertRaisesRegex(ValueError, "凭据文件不存在"):
            self.console.set_account_pool("workbuddy9.json", checkin_only=True)
        self.console.remove_account(name)
        self.assertFalse((self.root / (name + ".disabled")).exists())
        self.assertTrue((self.root / ".disabled" / name).is_file())

    def test_resume_login_accepts_gateway_disabled_credential(self):
        # 暂停账号（凭据为 <file>.disabled）允许继续扫码；登录写回凭据后清掉
        # .disabled 残留，避免账号一直停留在暂停态。
        name = "workbuddy2.json"
        (self.root / (name + ".disabled")).write_text("{}")
        proc = Mock(stdout=io.StringIO(), poll=lambda: None)
        with patch.object(ctrl.subprocess, "Popen", return_value=proc) as spawn, \
                patch.object(ctrl.threading, "Thread"):
            result = self.console.add_account(file=name, checkin_only=False)
        self.assertEqual(spawn.call_args.args[0][3], name)  # [BIN, "login", "-auth", file]
        (self.root / name).write_text("{}")  # 模拟扫码成功写回凭据
        self.console._pump(self.console.sessions[result["sessionId"]])
        self.assertFalse((self.root / (name + ".disabled")).exists())
        self.assertTrue((self.root / name).is_file())

    def test_set_account_pool_rejects_move_while_login_is_active(self):
        name = "workbuddy2.json"
        (self.root / name).write_text("{}")
        proc = Mock(stdout=io.StringIO(), poll=lambda: None)
        with patch.object(ctrl.subprocess, "Popen", return_value=proc), patch.object(ctrl.threading, "Thread"):
            sid = self.console.add_account(file=name, checkin_only=False)["sessionId"]
        with self.assertRaisesRegex(ValueError, "请等待扫码登录完成后再移动账号"):
            self.console.set_account_pool(name, checkin_only=True)
        self.console.cancel_session(sid)  # cancel 只终止进程，会话仍未标记完成
        with self.assertRaisesRegex(ValueError, "请等待扫码登录完成后再移动账号"):
            self.console.set_account_pool(name, checkin_only=True)
        self.console._pump(self.console.sessions[sid])  # 回收子进程并标记完成后放行
        self.console.set_account_pool(name, checkin_only=True)
        self.assertTrue((self.root / (name + ".checkin-only")).is_file())

    def test_expired_login_session_is_stopped_and_marked_expired(self):
        proc = Mock(stdout=io.StringIO(), poll=lambda: None)
        with patch.object(ctrl.subprocess, "Popen", return_value=proc), patch.object(ctrl.threading, "Thread"):
            sid = self.console.add_account()["sessionId"]
        self.console.sessions[sid].started -= 10**9  # 直接把会话起点置为远超登录超时
        view = self.console.get_session(sid)
        self.assertEqual(view["status"], "expired")
        self.assertEqual(view["loginUrl"], "")
        proc.terminate.assert_called_once()

    def test_next_filename_skips_disabled_and_checkin_only_names(self):
        (self.root / "workbuddy2.json").write_text("{}")
        disabled = self.root / ".disabled"
        disabled.mkdir(mode=0o700)
        (disabled / "workbuddy3.json").write_text("{}")
        (self.root / "workbuddy4.json.checkin-only").write_text("checkin-only\n")
        self.assertEqual(self.console.next_filename(), "workbuddy5.json")

    def test_binding_rejects_wildcard_and_public_addresses(self):
        for addr in ("0.0.0.0", "8.8.8.8", "::"):
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                ctrl.bind_ip(addr)
        self.assertEqual(ctrl.bind_ip("127.0.0.1"), "127.0.0.1")
        self.assertEqual(ctrl.bind_ip("192.168.50.10"), "192.168.50.10")

    def test_configured_host_drives_the_two_client_endpoints(self):
        with patch.object(ctrl, "HOST_BIND_IP", "192.168.50.10", create=True), patch.object(ctrl, "HOST_GW_PORT", 18317), patch.object(
            ctrl, "HOST_BRIDGE_PORT", 18318
        ):
            status = self.console.status()
        self.assertEqual(status["hermes"]["endpoint"], "http://192.168.50.10:18317/v1")
        self.assertEqual(status.get("bridgeUrl"), "http://192.168.50.10:18318")
        self.assertTrue(status["hermes"]["refreshCommand"].endswith("--gateway-host 192.168.50.10 --gateway-port 18317"))


    def test_usage_snapshot_degrades_gracefully_and_passes_valid_payload(self):
        missing = self.console.usage_snapshot()
        self.assertFalse(missing["available"])
        self.assertTrue(missing["hint"])
        snapshot = self.web / "usage_snapshot.json"
        snapshot.write_text("not json")
        self.assertFalse(self.console.usage_snapshot()["available"])
        payload = {"kpi": {"cost": 1}, "days": []}
        snapshot.write_text(json.dumps(payload))
        self.assertEqual(self.console.usage_snapshot(), {"available": True, "payload": payload})

    def test_usage_route_serves_snapshot_via_dispatch(self):
        from console_routes import dispatch_console_api

        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"cost": 1}, "days": []}))
        code, body = dispatch_console_api(self.console, "GET", "/api/usage", {}, {})
        self.assertEqual((code, body["available"]), (200, True))
        (self.web / "usage_snapshot.json").unlink()
        code, body = dispatch_console_api(self.console, "GET", "/api/usage", {}, {})
        self.assertEqual((code, body["available"]), (200, False))

    def _fake_etl_env(self, **extra):
        etl = self.root / "etl.py"
        etl.write_text("# fixture ETL\n")
        env = {"WB_ETL_SCRIPT": str(etl), "WB_LEDGER_DB": str(self.web / "usage_ledger.db"),
               "CC_SWITCH_DB": str(self.root / "src.db"), **extra}
        return patch.dict(ctrl.os.environ, env)

    def test_usage_refresh_runs_container_etl_and_serves_new_snapshot(self):
        env = {"CC_SWITCH_DB": "",
               "WB_ETL_SCRIPT": str(Path(__file__).parent / "usage_etl/etl_behavior_ledger.py"),
               "WB_LEDGER_DB": str(self.web / "usage_ledger.db"), "GW_STATS": str(self.root / "stats.json")}
        (self.root / "stats.json").write_text(json.dumps({"requests": [
            {"account": "fixture-account", "at": int(time.time() * 1000),
             "model": "auto", "resolvedModel": "fixture-model", "credit": 9}
        ]}))
        with patch.dict(ctrl.os.environ, env):
            result = self.console.usage_refresh()
            again = self.console.usage_refresh()
        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"]["gateway_new_rows"], 1)
        self.assertEqual(again["summary"]["gateway_new_rows"], 0)
        self.assertEqual(self.console.usage_snapshot()["payload"]["kpi"]["credit"], 9)
        host_snapshot = self.web / "usage_snapshot.json"
        host_snapshot.write_text(json.dumps({"kpi": {"requests": 1, "credit": 2}, "days": []}))
        self.assertEqual(self.console.usage_snapshot()["payload"]["kpi"]["credit"], 9)
        self.assertTrue((self.web / "usage_ledger.db").is_file())
        self.assertTrue((self.web / "usage_dashboard.html").is_file())
        self.assertFalse(self.console._usage_lock.locked())

    def test_usage_refresh_failure_keeps_old_snapshot_and_reports_error(self):
        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"cost": 1}, "days": []}))
        (self.web / "usage_dashboard.html").write_text("previous dashboard", encoding="utf-8")
        for proc in (SimpleNamespace(returncode=1, stdout="", stderr="test error"),
                     SimpleNamespace(returncode=0, stdout='{"snapshot_error": "disk full"}', stderr=""),
                     SimpleNamespace(returncode=0, stdout="{}", stderr="")):
            with self._fake_etl_env(), patch.object(ctrl.subprocess, "run", return_value=proc):
                result = self.console.usage_refresh()
            self.assertFalse(result["ok"])
            self.assertEqual(self.console.usage_snapshot()["payload"]["kpi"]["cost"], 1)
            self.assertEqual((self.web / "usage_dashboard.html").read_text(encoding="utf-8"),
                             "previous dashboard")
            self.assertEqual(list(self.web.glob(".usage-*")), [])

    def test_usage_refresh_preserves_history_until_the_old_ledger_is_migrated(self):
        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"requests": 8}, "days": []}))
        with self._fake_etl_env(), patch.object(ctrl.subprocess, "run") as run:
            result = self.console.usage_refresh()
        self.assertFalse(result["ok"])
        self.assertIn("迁移", result["error"])
        run.assert_not_called()

    def test_usage_refresh_does_not_trade_missing_history_for_new_requests(self):
        history = {"kpi": {"requests": 1, "codex_requests": 1}, "days": [{"day": "2020-01-01", "req": 1}]}
        (self.web / "usage_snapshot.json").write_text(json.dumps(history))
        (self.web / "usage_ledger.db").touch()
        (self.root / "stats.json").write_text(json.dumps({"requests": [
            {"account": "fixture-account", "at": int(time.time() * 1000),
             "model": "fixture-model", "credit": 1}
        ]}))
        with patch.dict(ctrl.os.environ, {"CC_SWITCH_DB": ""}):
            result = self.console.usage_refresh()
        self.assertFalse(result["ok"])
        self.assertIn("历史", result["error"])
        self.assertEqual(self.console.usage_snapshot()["payload"], history)

    def test_usage_refresh_is_serialized_by_lock(self):
        release = threading.Event()

        def blocked_run(argv, env=None, **kwargs):
            self.assertTrue(release.wait(timeout=5))
            return SimpleNamespace(returncode=0, stdout="{}\n", stderr="")

        with self._fake_etl_env(), patch.object(ctrl.subprocess, "run", side_effect=blocked_run):
            first = threading.Thread(target=self.console.usage_refresh)
            first.start()
            # 等线程真正拿到锁,避免竞争窗口里循环调用也执行了 ETL
            for _ in range(200):
                if self.console._usage_lock.locked():
                    break
                time.sleep(0.01)
            self.assertTrue(self.console._usage_lock.locked())
            second = self.console.usage_refresh()
            release.set()
        first.join(timeout=5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.get("ok", True))
        self.assertIn("已有一次刷新", second["error"])
        self.assertFalse(self.console._usage_lock.locked())

    def test_usage_snapshot_override_pins_path_without_legacy_fallback(self):
        # WB_USAGE_SNAPSHOT 显式指定后只读该文件：首选快照损坏时绝不回落到旧版快照
        override = self.root / "pinned-snapshot.json"
        override.write_text("{corrupted", encoding="utf-8")
        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"cost": 1}, "days": []}))
        with patch.dict(ctrl.os.environ, {"WB_USAGE_SNAPSHOT": str(override)}):
            console = ctrl.Controller(SimpleNamespace(version="test", alive=lambda: True))
        result = console.usage_snapshot()
        self.assertFalse(result["available"])
        self.assertIn("暂时无法读取", result["hint"])

    def test_usage_snapshot_override_missing_reports_no_data(self):
        # 显式指定但文件缺失 = 「尚未生成」提示，与损坏提示可区分，且旧版快照不会被读取
        missing = self.root / "pinned-snapshot.json"
        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"cost": 1}, "days": []}))
        with patch.dict(ctrl.os.environ, {"WB_USAGE_SNAPSHOT": str(missing)}):
            console = ctrl.Controller(SimpleNamespace(version="test", alive=lambda: True))
        result = console.usage_snapshot()
        self.assertFalse(result["available"])
        self.assertIn("尚未生成", result["hint"])

    def test_usage_refresh_timeout_keeps_old_snapshot_and_releases_lock(self):
        (self.web / "usage_snapshot.json").write_text(json.dumps({"kpi": {"cost": 1}, "days": []}))
        (self.web / "usage_dashboard.html").write_text("previous dashboard", encoding="utf-8")
        with self._fake_etl_env(), patch.object(ctrl.subprocess, "run",
                                                side_effect=ctrl.subprocess.TimeoutExpired(cmd="etl", timeout=300)):
            result = self.console.usage_refresh()
        self.assertFalse(result["ok"])
        self.assertIn("超时", result["error"])
        self.assertEqual(self.console.usage_snapshot()["payload"]["kpi"]["cost"], 1)
        self.assertEqual((self.web / "usage_dashboard.html").read_text(encoding="utf-8"), "previous dashboard")
        self.assertEqual(list(self.web.glob(".usage-*")), [])
        self.assertFalse(self.console._usage_lock.locked())

    def test_usage_refresh_rejects_snapshot_summary_mismatch(self):
        # ETL 汇总与候选快照请求数不一致时整批拒绝：旧快照/看板不动，临时目录清理，锁释放
        history = {"kpi": {"requests": 3}, "days": [{"day": "2020-01-01", "req": 3}]}
        (self.web / "usage_snapshot.json").write_text(json.dumps(history))
        (self.web / "usage_ledger.db").touch()

        def mismatch_run(argv, env, **kwargs):
            Path(env["WB_USAGE_SNAPSHOT"]).write_text(json.dumps(
                {"kpi": {"requests": 7}, "days": [{"day": "2026-12-05", "req": 7}]}))
            return SimpleNamespace(returncode=0, stdout=json.dumps({"total_requests": 5}), stderr="")

        stderr = io.StringIO()
        with self._fake_etl_env(), patch.object(ctrl.subprocess, "run", side_effect=mismatch_run), \
                patch.object(sys, "stderr", stderr):
            result = self.console.usage_refresh()
        self.assertFalse(result["ok"])
        self.assertIn("用量快照与刷新结果不一致", stderr.getvalue())
        self.assertEqual(self.console.usage_snapshot()["payload"], history)
        self.assertEqual(list(self.web.glob(".usage-*")), [])
        self.assertFalse(self.console._usage_lock.locked())

    def test_usage_refresh_route_dispatches_to_controller(self):
        from console_routes import dispatch_console_api

        with patch.object(self.console, "usage_refresh", return_value={"ok": True, "summary": {}}) as ref:
            code, body = dispatch_console_api(self.console, "POST", "/api/usage/refresh", {}, {})
        self.assertEqual((code, body["ok"]), (200, True))
        ref.assert_called_once_with()

    def test_usage_refresh_is_reachable_through_permissions(self):
        # 防回归:缺这行时网关层直接 404「接口不存在」(2026-11-28 实际踩坑)
        # permissions.py 依赖 flask(宿主机离线无),用 AST 直接读 PERMISSIONS 字典键
        import ast
        src = (Path(__file__).resolve().parents[1] / "app" / "permissions.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        keys = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "PERMISSIONS" for t in node.targets
            ):
                if isinstance(node.value, ast.Dict):
                    keys = [
                        (
                            (k.elts[0].value, k.elts[1].value),
                            v.value if isinstance(v, ast.Constant) else None,
                        )
                        for k, v in zip(node.value.keys, node.value.values)
                        if isinstance(k, ast.Tuple)
                    ]
        perm = dict(keys)
        self.assertIn(("POST", "usage/refresh"), perm)
        self.assertEqual(perm[("POST", "usage/refresh")], "usage_refresh")
        self.assertIn(("GET", "media/status"), perm)
        self.assertEqual(perm[("GET", "media/status")], "media")

    def test_media_status_degrades_when_panel_is_down(self):
        with patch.dict(os.environ, {"WB2API_CONTAINER_NAME": "no-such-host.invalid"}):
            doc = self.console.media_status()
        self.assertEqual(doc["panelUrl"], "/panel/")
        self.assertFalse(doc["reachable"])
        self.assertEqual((doc["healthy"], doc["total"]), (0, 0))

    def test_media_status_reports_account_pool_from_healthz(self):
        conn = Mock()
        payload = json.dumps({"service": "workbuddy2api", "healthy": 2, "total": 3}).encode()
        conn.getresponse.return_value = Mock(status=200, read=lambda n: payload)
        with patch.object(ctrl.http.client, "HTTPConnection", return_value=conn):
            doc = self.console.media_status()
        self.assertTrue(doc["reachable"])
        self.assertEqual((doc["healthy"], doc["total"]), (2, 3))
        conn.request.assert_called_once_with("GET", "/healthz")

    def test_media_status_uses_container_port_when_host_port_is_remapped(self):
        conn = Mock()
        payload = b'{"service":"workbuddy2api","healthy":0,"total":0}'
        conn.getresponse.return_value = Mock(status=503, read=lambda n: payload)
        with patch.dict(os.environ, {"HOST_WB2API_PORT": "27863"}), patch.object(
            ctrl.http.client, "HTTPConnection", return_value=conn
        ) as factory:
            doc = self.console.media_status()
        self.assertTrue(doc["reachable"])
        factory.assert_called_once_with("wb2api-panel", 7863, timeout=2)

    def test_media_proxy_keeps_api_key_on_server_side(self):
        config = self.root / "media-config.json"
        fixture_key = "fixture-media-secret-not-a-real-key"
        config.write_text(json.dumps({"api_key": fixture_key}), encoding="utf-8")
        conn = Mock()
        response = Mock(status=200)
        response.read.return_value = b'{"accounts":[]}'
        response.getheaders.return_value = [("Content-Type", "application/json")]
        conn.getresponse.return_value = response
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}), patch.object(
            ctrl.http.client, "HTTPConnection", return_value=conn
        ) as factory:
            status, body, headers = self.console.media_proxy(
                method="GET", resource="api/accounts", query_string=b"realm=cn",
                content_type="", body=b"",
            )
        self.assertEqual((status, body), (200, b'{"accounts":[]}'))
        self.assertEqual(headers, {"Content-Type": "application/json"})
        self.assertNotIn(fixture_key, body.decode())
        factory.assert_called_once_with("wb2api-panel", 7863, timeout=30)
        conn.request.assert_called_once_with(
            "GET", "/panel/api/accounts?realm=cn", body=b"",
            headers={"Authorization": "Bearer " + fixture_key},
        )
        conn.close.assert_called_once_with()

    def test_media_proxy_forwards_json_content_type(self):
        config = self.root / "media-config.json"
        config.write_text('{"api_key":"fixture-key"}', encoding="utf-8")
        conn = Mock()
        response = Mock(status=200)
        response.read.return_value = b'{"ok":true}'
        response.getheaders.return_value = [("Content-Type", "application/json")]
        conn.getresponse.return_value = response
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}), patch.object(
            ctrl.http.client, "HTTPConnection", return_value=conn
        ):
            self.console.media_proxy(
                method="POST", resource="api/proxies", query_string=b"",
                content_type="application/json", body=b'{"enabled":true}',
            )
        headers = conn.request.call_args.kwargs["headers"]
        self.assertEqual(headers["Content-Type"], "application/json")

    def test_media_proxy_rejects_path_escape_before_connecting(self):
        config = self.root / "media-config.json"
        config.write_text('{"api_key":"fixture-key"}', encoding="utf-8")
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}), patch.object(
            ctrl.http.client, "HTTPConnection"
        ) as factory:
            status, body, headers = self.console.media_proxy(
                method="GET", resource="../v1/models", query_string=b"",
                content_type="", body=b"",
            )
        self.assertEqual(status, 400)
        self.assertIn("路径", json.loads(body)["error"])
        self.assertEqual(headers, {"Content-Type": "application/json; charset=utf-8"})
        factory.assert_not_called()

    def test_media_proxy_upstream_auth_failure_never_opens_browser_key_gate(self):
        config = self.root / "media-config.json"
        config.write_text('{"api_key":"fixture-key"}', encoding="utf-8")
        conn = Mock()
        response = Mock(status=401)
        response.read.return_value = b'{"error":"unauthorized"}'
        response.getheaders.return_value = [("Content-Type", "application/json")]
        conn.getresponse.return_value = response
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}), patch.object(
            ctrl.http.client, "HTTPConnection", return_value=conn
        ):
            status, body, headers = self.console.media_proxy(
                method="GET", resource="api/overview", query_string=b"",
                content_type="", body=b"",
            )
        self.assertEqual(status, 503)
        self.assertIn("鉴权配置", json.loads(body)["error"])
        self.assertNotIn(b"fixture-key", body)
        self.assertEqual(headers, {"Content-Type": "application/json; charset=utf-8"})

    def test_media_proxy_preserves_download_and_security_headers(self):
        config = self.root / "media-config.json"
        config.write_text('{"api_key":"fixture-key"}', encoding="utf-8")
        conn = Mock()
        response = Mock(status=200)
        response.read.return_value = b"fixture-download"
        response.getheaders.return_value = [
            ("Content-Type", "application/json"),
            ("Content-Disposition", 'attachment; filename="accounts.json"'),
            ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"),
            ("Set-Cookie", "upstream=must-not-cross"),
        ]
        conn.getresponse.return_value = response
        with patch.dict(os.environ, {"WB2API_CONFIG": str(config)}), patch.object(
            ctrl.http.client, "HTTPConnection", return_value=conn
        ):
            status, body, headers = self.console.media_proxy(
                method="GET", resource="api/accounts/export", query_string=b"",
                content_type="", body=b"",
            )
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="accounts.json"')
        # 同源 iframe 内嵌面板：只放宽 frame-ancestors，其余 CSP 指令原样保留
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'none'; frame-ancestors 'self'")
        self.assertNotIn("Set-Cookie", headers)


if __name__ == "__main__":
    unittest.main(verbosity=2)
