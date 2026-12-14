#!/usr/bin/env python3
"""Exercise the actual FAB session and WorkBuddy authorization with isolated data."""
import io
import re
import stat
from contextlib import redirect_stdout, redirect_stderr
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from permissions import build_permissions_app

ADMIN_PASSWORD = "Synthetic-Admin-481!"
ROTATED_PASSWORD = "Synthetic-Rotated-693!"
LEGACY_PASSWORD = "123456"


class PermissionsTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.controller = Mock()
        self.controller.gateway.alive.return_value = True
        self.controller.media_mcp.return_value = (200, b"synthetic", {})
        self.controller.status.return_value = {
            "gatewayAlive": True,
            "hermes": {"hasKey": True, "keyMasked": "secret-fragment", "providerEntry": {}},
            "sessions": [{"sessionId": "sensitive"}],
        }
        self.app = self.build()
        self.client = self.app.test_client()

    def test_text_task_history_requires_session_and_returns_sanitized_payload(self):
        self.controller.recent_gateway_requests.return_value = {
            "available": True, "items": [{"time": 1, "model": "fixture", "status": 401, "latencyMs": 9}]}
        self.assertEqual(self.client.get("/api/text/tasks").status_code, 401)
        self.login("admin", ADMIN_PASSWORD)
        response = self.client.get("/api/text/tasks")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["items"][0]["status"], 401)
        self.controller.recent_gateway_requests.assert_called_once_with()

    def build(self, password=ADMIN_PASSWORD, bind_ip="127.0.0.1", root=None):
        return build_permissions_app(self.controller, self.root if root is None else root,
                                     bootstrap_password=password, bind_ip=bind_ip)

    def fresh(self, bind_ip="127.0.0.1"):
        root = self.root / "fresh"
        self.client = self.build(password=None, bind_ip=bind_ip, root=root).test_client()
        return root

    def make_legacy_database(self, pending):
        with self.app.app_context():
            sm = self.app.appbuilder.sm
            admin = sm.find_user(username="admin")
            admin.password = generate_password_hash(LEGACY_PASSWORD)
            self.app.appbuilder.session.execute(text("DROP TABLE wb_initial_admin"))
            if pending:
                self.app.appbuilder.session.execute(text("CREATE TABLE wb_initial_admin (user_id INTEGER PRIMARY KEY)"))
                self.app.appbuilder.session.execute(text("INSERT INTO wb_initial_admin VALUES (:id)"), {"id": admin.id})
            self.app.appbuilder.session.commit()

    def csrf(self, path):
        response = self.client.get(path)
        return re.search(r'name="csrf_token"[^>]+value="([^"]+)"', response.text)[1]

    def login(self, user, password):
        return self.client.post("/login/", data={
            "username": user, "password": password, "csrf_token": self.csrf("/login/"),
        })

    def change_password(self, old=ADMIN_PASSWORD, new=ROTATED_PASSWORD):
        return self.client.post("/initial-password", data={
            "current_password": old, "new_password": new,
            "csrf_token": self.csrf("/initial-password"),
        })

    def test_browser_session_expires_eight_hours_after_login_despite_cookie_refresh(self):
        start = 1_800_000_000
        self.controller.usage_refresh.return_value = {"ok": True}
        with patch("time.time", return_value=start) as clock:
            self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
            self.assertEqual(self.client.get("/api/summary").status_code, 200)
            clock.return_value = start + 8 * 3600 - 1
            with self.client.session_transaction() as saved:
                saved["locale"] = "en"  # Force a cookie rewrite during an active session.
            self.assertEqual(self.client.get("/api/summary").status_code, 200)
            csrf = re.search(r'name="wb-csrf" content="([^"]+)"', self.client.get("/").text)[1]
            clock.return_value += 1
            self.assertEqual(self.client.post("/api/usage/refresh", json={}, headers={
                "X-CSRFToken": csrf,
            }).status_code, 401)
            self.controller.usage_refresh.assert_not_called()
            self.assertEqual(self.client.get("/api/summary").status_code, 401)
            self.assertEqual(self.client.get("/").location, "/login/?next=/")
            self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
            self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_browser_session_without_login_metadata_requires_reauthentication(self):
        # An authenticated cookie issued before the new session checks.
        with self.client.session_transaction() as saved:
            with self.app.app_context():
                saved["_user_id"] = str(self.app.appbuilder.sm.find_user(username="admin").id)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)

    def test_own_password_change_invalidates_current_and_other_browser_sessions(self):
        other = self.client
        self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
        self.client = self.app.test_client()
        self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
        cookie = self.client.get_cookie("wb_permissions")

        self.assertEqual(self.change_password().location, "/login/")
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(other.get("/api/summary").status_code, 401)
        self.client.set_cookie("wb_permissions", cookie.value)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_fab_own_password_reset_invalidates_browser_session_and_audits_rotation(self):
        self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
        path = "/resetmypassword/form"
        token = self.csrf(path)
        with self.assertLogs("workbuddy.security.audit", level="INFO") as audit:
            response = self.client.post(path, data={
                "password": ROTATED_PASSWORD, "conf_password": ROTATED_PASSWORD, "csrf_token": token,
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual([record.getMessage() for record in audit.records], ["password_rotated"])
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_security_audit_emits_only_fixed_event_names(self):
        with self.assertLogs("workbuddy.security.audit", level="INFO") as audit:
            self.login("submitted-user", "synthetic-failed-password")
            self.login("admin", "synthetic-failed-password")
            self.login("admin", ADMIN_PASSWORD)
            self.change_password(old="incorrect")
            self.change_password()
        self.assertEqual([(record.msg, record.args) for record in audit.records], [
            ("login_failure", ()), ("login_failure", ()), ("login_success", ()),
            ("password_rotated", ()),
        ])

    def test_fab_does_not_log_attempted_username_on_login_failure(self):
        with self.assertNoLogs("flask_appbuilder.security", level="INFO"):
            self.login("submitted-user", "synthetic-failed-password")
            self.login("admin", "synthetic-failed-password")

    def test_account_pages_use_simplified_chinese_with_a_previous_english_session(self):
        with self.client.session_transaction() as saved:
            saved["locale"] = "en"
        login = self.client.get("/login/")
        self.assertIn("用户名", login.text)
        self.assertIn("密码", login.text)
        self.assertNotIn(">Sign In<", login.text)
        self.login("admin", ADMIN_PASSWORD)
        for path, labels in (
            ("/users/userinfo/", ("用户信息", "用户名", "重设密码")),
            ("/users/list/", ("用户列表", "用户名", "用户组", "取消")),
            ("/users/add", ("用于登录的密码", "停用账号即可禁止该用户登录")),
            ("/roles/list/", ("角色列表",)),
            ("/resetmypassword/form", ("密码", "确认密码")),
        ):
            response = self.client.get(path, follow_redirects=True)
            self.assertEqual(response.status_code, 200, path)
            for label in labels:
                self.assertIn(label, response.text, path)

    def test_fresh_loopback_requires_generated_password_and_reuses_it_on_restart(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            root = self.fresh(bind_ip="127.0.0.2")
        bootstrap = root / "permissions-bootstrap"
        self.assertTrue(bootstrap.is_file(), "fresh loopback must create a bootstrap file")
        self.assertEqual(stat.S_IMODE(bootstrap.stat().st_mode), 0o600)
        password = bootstrap.read_text().splitlines()[0]
        self.assertGreaterEqual(len(password), 40)
        self.assertFalse(password in output.getvalue(), "startup printed the bootstrap password")
        self.assertEqual(self.client.get("/healthz").status_code, 200)
        self.assertEqual(self.client.get("/initial-password").location, "/login/")
        self.login("admin", LEGACY_PASSWORD)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)

        self.client = self.build(password=None, root=root).test_client()
        self.assertTrue(password == bootstrap.read_text().splitlines()[0], "bootstrap changed on restart")
        self.assertEqual(self.login("admin", password).status_code, 302)
        for path in ("/login/", "/", "/initial-password", "/api/summary", "/permissions-bootstrap"):
            response = self.client.get(path, follow_redirects=True)
            self.assertFalse(password in response.text, f"bootstrap password leaked from {path}")
        self.assertEqual(self.client.get("/").location, "/initial-password")
        self.assertEqual(self.client.get("/api/summary").status_code, 403)
        self.assertEqual(self.change_password(old=password).status_code, 302)
        self.assertFalse(bootstrap.exists(), "rotated generated bootstrap should be removed")
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertFalse(self.client.get("/api/summary").json["permissions"]["initialPassword"])

        self.client = self.build(password=None, root=root, bind_ip="192.168.1.2").test_client()
        self.login("admin", password)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_generated_bootstrap_survives_failure_before_database_seed(self):
        root = self.root / "retry"
        with patch("permissions.generate_password_hash", side_effect=RuntimeError("synthetic seed failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic seed failure"):
                self.build(password=None, root=root)
        bootstrap = root / "permissions-bootstrap"
        self.assertTrue(bootstrap.is_file(), "write the bootstrap before seeding the database")
        password = bootstrap.read_text().splitlines()[0]
        with self.assertRaisesRegex(RuntimeError, "permissions-bootstrap"):
            self.build(password=None, root=root, bind_ip="192.168.1.2")
        self.client = self.build(password=None, root=root).test_client()
        self.assertTrue(password == bootstrap.read_text().splitlines()[0], "retry replaced the bootstrap")
        self.assertEqual(self.login("admin", password).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 403)
        with self.assertRaisesRegex(RuntimeError, "修改初始密码"):
            self.build(password=ADMIN_PASSWORD, root=root, bind_ip="192.168.1.2")

    def test_existing_database_with_renamed_admin_does_not_seed_another_admin(self):
        with self.app.app_context():
            sm = self.app.appbuilder.sm
            admin = sm.find_user(username="admin")
            admin.username = "fixture-owner"
            self.app.appbuilder.session.execute(text("DROP TABLE wb_initial_admin"))
            self.app.appbuilder.session.commit()

        app = self.build(password=None, bind_ip="192.168.1.2")
        self.assertFalse((self.root / "permissions-bootstrap").exists())
        with app.app_context():
            self.assertIsNone(app.appbuilder.sm.find_user(username="admin"))
        self.client = app.test_client()
        self.login("fixture-owner", ADMIN_PASSWORD)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_pending_gate_covers_all_route_families_with_valid_session_and_csrf(self):
        self.make_legacy_database(pending=True)
        self.client = self.build().test_client()
        password = LEGACY_PASSWORD
        bearer = {"Authorization": "Bearer fixture-media"}
        self.assertEqual(self.client.get("/mcp", headers=bearer).status_code, 403)
        self.assertEqual(self.login("admin", password).status_code, 302)
        csrf = self.csrf("/initial-password")
        for path in ("/", "/index.html", "/usage/dashboard", "/panel/", "/security/",
                     "/users/list/", "/roles/list/", "/resetmypassword/form"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).location, "/initial-password")
        for path in ("/api/summary", "/api/hermes/key", "/panel/api/overview", "/mcp"):
            self.assertEqual(self.client.get(path, headers=bearer).status_code, 403, path)
        headers = {**bearer, "X-CSRFToken": csrf, "Origin": "http://localhost"}
        for path in ("/api/accounts/move", "/panel/api/proxies", "/mcp", "/resetmypassword/form",
                     "/resetpassword/form", "/users/add"):
            self.assertEqual(self.client.post(path, json={}, headers=headers).status_code, 403, path)
        self.controller.status.assert_not_called()
        self.controller.set_account_pool.assert_not_called()
        self.controller.media_proxy.assert_not_called()
        self.controller.media_mcp.assert_not_called()
        self.assertEqual(self.client.get("/logout/").status_code, 302)
        self.assertEqual(self.client.get("/initial-password").location, "/login/")

    def test_legacy_upgrade_keeps_password_but_limits_it_to_local_rotation(self):
        for pending in (False, True):
            with self.subTest(old_pending_marker=pending):
                self.make_legacy_database(pending)
                with self.assertRaisesRegex(RuntimeError, "修改初始密码"):
                    self.build(bind_ip="192.168.1.2")
                self.client = self.build().test_client()
                self.assertFalse((self.root / "permissions-bootstrap").exists())
                self.login("admin", ADMIN_PASSWORD)
                self.assertEqual(self.client.get("/api/summary").status_code, 401)
                self.assertEqual(self.login("admin", LEGACY_PASSWORD).status_code, 302)
                self.assertEqual(self.client.get("/api/summary").status_code, 403)
                self.assertEqual(self.client.get("/").location, "/initial-password")
                self.assertEqual(self.change_password(old=LEGACY_PASSWORD).status_code, 302)
                self.assertEqual(self.client.get("/api/summary").status_code, 401)
                self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
                self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_bootstrap_sessions_cannot_gain_application_access_after_rotation(self):
        # Get a session before the upgrade so this also exercises pre-existing cookies.
        self.login("admin", ADMIN_PASSWORD)
        old_session = self.client
        self.make_legacy_database(pending=True)
        app = self.build()
        self.client = app.test_client()
        self.login("admin", LEGACY_PASSWORD)
        pending_session = self.client
        self.client = app.test_client()
        self.login("admin", LEGACY_PASSWORD)

        self.assertEqual(self.change_password(old=LEGACY_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(pending_session.get("/api/summary").status_code, 401)
        cookie = old_session.get_cookie("wb_permissions")
        self.client = self.build().test_client()
        self.client.set_cookie("wb_permissions", cookie.value)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_pending_password_change_requires_current_password_csrf_and_same_origin(self):
        self.make_legacy_database(pending=True)
        self.client = self.build().test_client()
        password = LEGACY_PASSWORD
        self.login("admin", password)
        fields = {"current_password": password, "new_password": ROTATED_PASSWORD}
        self.assertEqual(self.client.post("/initial-password", data=fields).status_code, 400)
        fields["csrf_token"] = self.csrf("/initial-password")
        self.assertEqual(self.client.post("/initial-password", data=fields, headers={
            "Origin": "http://cross-origin.invalid",
        }).status_code, 403)
        self.assertIn("当前密码错误", self.change_password(old="incorrect").text)
        self.assertEqual(self.change_password(old=password, new=LEGACY_PASSWORD).status_code, 200)
        self.assertEqual(self.change_password(old=password, new=password).status_code, 200)
        self.assertEqual(self.client.get("/api/summary").status_code, 403)
        self.assertEqual(self.change_password(old=password).status_code, 302)
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)

        csrf = re.search(r'name="wb-csrf" content="([^"]+)"', self.client.get("/").text)[1]
        body = {"file": "workbuddy2.json", "checkinOnly": True}
        self.assertEqual(self.client.post("/api/accounts/move", json=body).status_code, 400)
        self.assertEqual(self.client.post("/api/accounts/move", json=body, headers={
            "Origin": "http://cross-origin.invalid", "X-CSRFToken": csrf,
        }).status_code, 403)
        self.controller.set_account_pool.assert_not_called()
        self.assertEqual(self.client.post("/api/accounts/move", json=body, headers={
            "X-CSRFToken": csrf,
        }).status_code, 200)
        self.controller.set_account_pool.assert_called_once_with("workbuddy2.json", checkin_only=True)

    def test_pending_gate_blocks_other_accounts_from_rotating_or_using_app(self):
        root = self.fresh()
        app = self.client.application
        with app.app_context():
            sm = app.appbuilder.sm
            sm.add_user("reader", "Test", "Reader", "reader@example.invalid",
                        sm.find_role("WorkBuddy Read Only"), password="fixture-reader")
        self.assertEqual(self.login("reader", "fixture-reader").status_code, 302)
        self.assertEqual(self.client.get("/initial-password").status_code, 403)
        self.assertEqual(self.client.get("/security/").status_code, 403)
        self.assertEqual(self.client.get("/api/summary").status_code, 403)
        self.assertEqual(self.client.get("/logout/").status_code, 302)
        self.client = self.build(password=None, root=root).test_client()
        self.assertEqual(self.client.get("/initial-password").location, "/login/")

    def test_read_only_rejects_mutations_and_applies_role_revocation(self):
        with self.app.app_context():
            sm = self.app.appbuilder.sm
            self.assertTrue(sm.add_user("reader", "Test", "Reader", "reader@example.invalid",
                                        sm.find_role("WorkBuddy Read Only"), password="fixture-reader"))
        self.login("reader", "fixture-reader")
        result = self.client.get("/api/summary")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["sessions"], [])
        self.assertNotIn("secret-fragment", result.text)
        self.assertEqual(self.client.get("/api/session?id=test").status_code, 403)
        self.assertEqual(self.client.get("/api/hermes/key").status_code, 403)
        csrf = re.search(r'name="wb-csrf" content="([^"]+)"', self.client.get("/").text)[1]
        for route in ("move", "promote", "remove"):
            response = self.client.post("/api/accounts/" + route, json={"file": "workbuddy2.json"},
                                        headers={"X-CSRFToken": csrf})
            self.assertEqual(response.status_code, 403)
        self.controller.set_account_pool.assert_not_called()
        response = self.client.post("/api/checkin/settings", json={"file": "workbuddy2.json", "enabled": False},
                                    headers={"X-CSRFToken": csrf})
        self.assertEqual(response.status_code, 403)
        self.controller.set_account_auto_checkin.assert_not_called()
        self.controller.usage_snapshot.return_value = {"available": False, "hint": "missing"}
        self.assertFalse(result.json["permissions"]["usage_refresh"])
        self.assertEqual(self.client.get("/api/usage").status_code, 200)
        response = self.client.post("/api/usage/refresh", json={}, headers={"X-CSRFToken": csrf})
        self.assertEqual(response.status_code, 403)
        self.controller.usage_refresh.assert_not_called()
        self.assertEqual(self.change_password("fixture-reader", "AnotherReader123").status_code, 302)
        self.assertEqual(self.login("reader", "AnotherReader123").status_code, 302)
        with self.app.app_context():
            sm = self.app.appbuilder.sm
            role = sm.find_role("WorkBuddy Read Only")
            sm.del_permission_role(role, sm.find_permission_view_menu("can_status", "WorkBuddy"))
        self.assertEqual(self.client.get("/api/summary").status_code, 403)
        with self.app.app_context():
            sm = self.app.appbuilder.sm
            reader = sm.find_user(username="reader")
            reader.active = False
            sm.update_user(reader)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)

    def test_fresh_non_loopback_requires_explicit_strong_bootstrap(self):
        root = self.root / "lan"
        for password in (None, LEGACY_PASSWORD, "short"):
            with self.subTest(password_provided=password is not None):
                with self.assertRaisesRegex(RuntimeError, "permissions-bootstrap"):
                    self.build(password=password, bind_ip="192.168.1.2", root=root)
        self.assertFalse((root / "permissions-bootstrap").exists())

    def test_explicit_weak_password_is_refused_even_on_loopback(self):
        with self.assertRaisesRegex(RuntimeError, "permissions-bootstrap"):
            self.build(password=LEGACY_PASSWORD, root=self.root / "weak")

    def test_private_operator_file_is_used_and_existing_database_ignores_it(self):
        bootstrap = self.root / "permissions-bootstrap"
        bootstrap.write_text(ROTATED_PASSWORD + "\n")
        bootstrap.chmod(0o644)
        self.client = self.build(password=None, bind_ip="192.168.1.2").test_client()
        self.login("admin", ROTATED_PASSWORD)
        self.assertEqual(self.client.get("/api/summary").status_code, 401)
        self.assertEqual(self.login("admin", ADMIN_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

        root = self.root / "explicit"
        root.mkdir()
        bootstrap = root / "permissions-bootstrap"
        bootstrap.write_text(ROTATED_PASSWORD + "\n")
        bootstrap.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "permissions-bootstrap"):
            self.build(password=None, bind_ip="192.168.1.2", root=root)
        bootstrap.chmod(0o600)
        self.client = self.build(password=None, bind_ip="192.168.1.2", root=root).test_client()
        self.assertEqual(self.login("admin", ROTATED_PASSWORD).status_code, 302)
        self.assertEqual(self.client.get("/api/summary").status_code, 200)

    def test_strong_bootstrap_password_allows_fresh_lan_install(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        app = build_permissions_app(self.controller, Path(work.name),
                                    bootstrap_password="L0calOnly!L0calOnly", bind_ip="192.168.1.2")
        client = app.test_client()
        page = client.get("/login/")
        token = re.search(r'name="csrf_token"[^>]+value="([^"]+)"', page.text)[1]
        self.assertEqual(client.post("/login/", data={
            "username": "admin", "password": "L0calOnly!L0calOnly", "csrf_token": token,
        }).status_code, 302)
        summary = client.get("/api/summary")
        self.assertEqual(summary.status_code, 200)
        # 自定义 bootstrap 密码不是默认密码，不应出现待改密标记。
        self.assertFalse(summary.json["permissions"]["initialPassword"])
        self.assertNotIn("wb-initial-banner", client.get("/").text)

    def test_usage_endpoint_is_registered_and_session_gated(self):
        # /api/usage 必须注册在 PERMISSIONS，否则只读角色访问会 404（历史上 /api/pins 踩过这个坑）。
        self.controller.usage_snapshot.return_value = {"available": False, "hint": "missing"}
        self.assertEqual(self.client.get("/api/usage").status_code, 401)
        self.assertEqual(self.controller.usage_snapshot.call_count, 0)
        self.login("admin", ADMIN_PASSWORD)
        response = self.client.get("/api/usage")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"available": False, "hint": "missing"})
        self.assertEqual(self.controller.usage_snapshot.call_count, 1)

    def test_dashboard_page_is_session_gated_and_never_serves_broken_files(self):
        # /usage/dashboard 与 /api/usage 同权限（登录 + status）；未登录跳登录页，
        # 文件缺失或仍是未渲染模板（含 __DATA__）时返回带操作提示的 404 页。
        import permissions as perm_module
        from unittest.mock import patch as mock_patch
        web_dir = self.root / "web"
        web_dir.mkdir(exist_ok=True)
        page = web_dir / "usage_dashboard.html"
        with mock_patch.object(perm_module, "WEB_DATA", web_dir):
            response = self.client.get("/usage/dashboard")
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login", response.headers["Location"])
            self.login("admin", ADMIN_PASSWORD)
            page.write_text("<html><body>usage dashboard</body></html>", encoding="utf-8")
            response = self.client.get("/usage/dashboard")
            self.assertEqual(response.status_code, 200)
            self.assertIn("text/html", response.headers["Content-Type"])
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            self.assertIn("usage dashboard", response.text)
            page.write_text('{"data": "__DATA__"}', encoding="utf-8")
            self.assertEqual(self.client.get("/usage/dashboard").status_code, 404)
            page.unlink()
            missing = self.client.get("/usage/dashboard")
            self.assertEqual(missing.status_code, 404)
            self.assertIn("刷新数据", missing.text)

    def test_v2_console_shares_login_csrf_and_permission_gates_with_legacy_entry(self):
        # S3-01：/v2/ 构建产物页与旧入口 / 同一套约定——未登录跳登录页（next=/v2/）、登录后注入
        # 会话 CSRF 令牌、只读角色可读；产物缺失时给出可操作的 404 而非裸异常；assets 不允许目录穿越。
        import permissions as perm_module
        from unittest.mock import patch as mock_patch
        dist = self.root / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text(
            '<meta name="wb-csrf" content="" /><script type="module" src="/v2/assets/app.js"></script>',
            encoding="utf-8")
        (dist / "assets" / "app.js").write_text("export {};", encoding="utf-8")
        with mock_patch.object(perm_module, "WEB_DIST", dist):
            self.assertEqual(self.client.get("/v2/").status_code, 302)
            self.assertEqual(self.client.get("/v2/assets/app.js").status_code, 302)
            self.login("admin", ADMIN_PASSWORD)
            page = self.client.get("/v2/")
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.headers.get("Cache-Control"), "no-store")
            token = re.search(r'name="wb-csrf" content="([^"]+)"', page.text)[1]
            self.assertNotIn('content=""', page.text)
            # 注入的令牌就是本会话的 CSRF 令牌：不带 → 400，带 X-CSRFToken → 通过校验。
            self.controller.usage_refresh.return_value = {"ok": True}
            self.assertEqual(self.client.post("/api/usage/refresh", json={}).status_code, 400)
            self.assertEqual(self.client.post("/api/usage/refresh", json={}, headers={
                "X-CSRFToken": token}).status_code, 200)
            self.controller.usage_refresh.assert_called_once()
            # with：显式关闭 send_from_directory 返回的文件句柄，避免 ResourceWarning 在其它进程内测试里串扰。
            with self.client.get("/v2/assets/app.js") as script:
                self.assertEqual(script.status_code, 200)
                self.assertIn("javascript", script.headers["Content-Type"])
            self.assertEqual(self.client.get("/v2/assets/missing.js").status_code, 404)
            self.assertEqual(self.client.get("/v2/assets/..%2F..%2Findex.html").status_code, 404)
            self.client.get("/logout/")
            # 只读角色：页面可读（status 权限），刷新端点 403——新前端按 capabilities 隐藏按钮，服务端仍兜底。
            with self.app.app_context():
                sm = self.app.appbuilder.sm
                sm.add_user("reader", "Test", "Reader", "reader@example.invalid",
                            sm.find_role("WorkBuddy Read Only"), password="fixture-reader")
            self.login("reader", "fixture-reader")
            self.assertEqual(self.client.get("/v2/").status_code, 200)
            self.assertFalse(self.client.get("/api/summary").get_json()["permissions"]["usage_refresh"])
            self.assertEqual(self.client.post("/api/usage/refresh", json={}, headers={
                "X-CSRFToken": token}).status_code, 403)
            (dist / "index.html").unlink()
            missing = self.client.get("/v2/")
            self.assertEqual(missing.status_code, 404)
            self.assertIn("pnpm", missing.text)

    def test_media_status_reachable_for_admin_and_capability_exposed(self):
        self.login("admin", ADMIN_PASSWORD)
        summary = self.client.get("/api/summary")
        self.assertEqual(summary.status_code, 200)
        self.assertTrue(summary.get_json()["permissions"]["media"])
        self.controller.media_status.return_value = {
            "panelUrl": "/panel/", "reachable": False,
            "healthy": 0, "total": 0,
        }
        status = self.client.get("/api/media/status")
        self.assertEqual(status.status_code, 200)
        self.assertIn("panelUrl", status.get_json())

    def test_media_panel_proxy_uses_console_session_without_exposing_a_key(self):
        page = self.client.get("/panel/")
        self.assertEqual(page.status_code, 302)
        self.assertIn("/login", page.headers["Location"])
        # 面板脚本只在 401 时弹出密钥输入框；未登录代理必须避免这个状态码。
        self.assertEqual(self.client.get("/panel/api/overview").status_code, 403)

        self.login("admin", ADMIN_PASSWORD)
        self.controller.media_proxy.return_value = (
            200, b'{"ok":true}', {"Content-Type": "application/json"},
        )
        response = self.client.get("/panel/api/overview?realm=cn")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ok": True})
        self.assertNotIn("api_key", response.text)
        self.controller.media_proxy.assert_called_once_with(
            method="GET", resource="api/overview", query_string=b"realm=cn",
            content_type="", body=b"",
        )
    def test_media_panel_proxy_rejects_cross_origin_writes(self):
        self.login("admin", ADMIN_PASSWORD)
        self.controller.media_proxy.return_value = (
            200, b'{"ok":true}', {"Content-Type": "application/json"},
        )
        denied = self.client.post(
            "/panel/api/proxies", data=b'{"enabled":true}',
            content_type="application/json",
            headers={"Origin": "https://attacker.invalid"},
        )
        self.assertEqual(denied.status_code, 403)
        self.controller.media_proxy.assert_not_called()

        accepted = self.client.post(
            "/panel/api/proxies", data=b'{"enabled":true}',
            content_type="application/json",
            headers={"Origin": "http://localhost"},
        )
        self.assertEqual(accepted.status_code, 200)
        self.controller.media_proxy.assert_called_once_with(
            method="POST", resource="api/proxies", query_string=b"",
            content_type="application/json", body=b'{"enabled":true}',
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
