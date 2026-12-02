#!/usr/bin/env python3
"""True-browser E2E for the permissions console (isolated instance, no production impact).

Serves build_permissions_app with a mock controller on 127.0.0.1 (ephemeral
port; set E2E_BASE_URL to drive an instance you started yourself), then drives
headless Chrome/Chromium via Playwright through the operator journey:
login gate → wrong password → login → initial-password banner → dismiss
( survives reload via sessionStorage ) → /healthz → /api/summary → logout.

Test-only tool: run inside the isolated venv (requirements-lock.txt plus
`coverage` and `playwright`). Chrome discovery order: $E2E_CHROME, then
well-known system names, then the ms-playwright browser cache.
"""
import glob
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "app"))

from permissions import build_permissions_app  # noqa: E402


def log(step, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + step + ((" — " + detail) if detail else ""))
    return ok


def find_chrome():
    candidate = os.environ.get("E2E_CHROME", "")
    for path in [candidate] if candidate else []:
        if Path(path).exists():
            return path
    for name in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    cache = Path.home() / ".cache" / "ms-playwright"
    for pattern in ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-linux*/headless_shell"):
        hits = sorted(glob.glob(str(cache / pattern)))
        if hits:
            return hits[-1]
    return None


def mock_controller():
    controller = Mock()
    controller.gateway.alive.return_value = True
    controller.status.return_value = {
        "gatewayAlive": True,
        "hermes": {"hasKey": True, "keyMasked": "secret-fragment", "providerEntry": {}},
        "sessions": [{"sessionId": "sensitive"}],
    }
    controller.provider_registry.list.return_value = []
    return controller


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def serve_app():
    root = tempfile.mkdtemp(prefix="wb-e2e-")
    app = build_permissions_app(mock_controller(), Path(root), bootstrap_password="123456",
                                bind_ip="127.0.0.1")
    port = free_port()
    from waitress import serve
    thread = threading.Thread(
        target=serve, args=(app,), kwargs={"host": "127.0.0.1", "port": port,
                                           "threads": 2, "_quiet": True}, daemon=True)
    thread.start()
    import urllib.request
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
                if r.status == 200:
                    return port
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("server did not become healthy")


def main():
    ok = True
    base = os.environ.get("E2E_BASE_URL") or f"http://127.0.0.1:{serve_app()}"
    print("base =", base)

    from playwright.sync_api import sync_playwright

    chrome = find_chrome()
    if not chrome:
        print("FAIL no chrome/chromium executable found (set E2E_CHROME)")
        return 1
    print("chrome =", chrome)

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(executable_path=chrome, headless=True)
        except Exception:
            browser = pw.chromium.launch(executable_path=chrome, headless=True,
                                         args=["--no-sandbox"])
        try:
            page = browser.new_context().new_page()

            # 1. 未登录访问控制台 → 重定向到中文登录页（含 CSRF）。
            page.goto(base + "/", wait_until="domcontentloaded")
            on_login = "/login" in page.url
            ok &= log("login-gate redirects to /login/", on_login, page.url)
            ok &= log("login page is simplified Chinese with CSRF",
                      "用户名" in page.content() and "密码" in page.content()
                      and 'name="csrf_token"' in page.content())

            # 2. 错误密码被拒绝：仍在登录页，看不到控制台提示条。
            page.fill('input[name="username"]', "admin")
            page.fill('input[name="password"]', "wrong-password")
            page.click('input[type="submit"]')
            page.wait_for_load_state("domcontentloaded")
            ok &= log("wrong password rejected", "/login" in page.url
                      and "wb-initial-banner" not in page.content(), page.url)

            # 3. 正确登录 admin/123456（开箱默认密码）→ 控制台 + 待改密提示条。
            page.goto(base + "/login/", wait_until="domcontentloaded")
            page.fill('input[name="username"]', "admin")
            page.fill('input[name="password"]', "123456")
            page.click('input[type="submit"]')
            page.wait_for_load_state("domcontentloaded")
            page.goto(base + "/", wait_until="domcontentloaded")
            ok &= log("default password login reaches console",
                      "/login" not in page.url, page.url)
            banner = page.locator("#wb-initial-banner")
            ok &= log("initial-password banner visible", banner.count() == 1
                      and banner.is_visible())

            # 4. 会话 API：共享 cookie 的 /api/summary 应为 200 且标记待改密。
            resp = page.context.request.get(base + "/api/summary")
            body = resp.json() if resp.status == 200 else {}
            ok &= log("/api/summary authorized via browser session",
                      resp.status == 200
                      and body.get("permissions", {}).get("initialPassword") is True,
                      f"status={resp.status}")
            ok &= log("healthz ok", page.context.request.get(base + "/healthz").status == 200)

            # 5. 关闭提示条（JS 移除 + sessionStorage 记忆），刷新后不再出现。
            banner.locator('button[aria-label="关闭提示"]').click()
            page.wait_for_timeout(200)
            gone = banner.count() == 0 or not banner.is_visible()
            page.reload(wait_until="domcontentloaded")
            ok &= log("banner dismiss survives reload", gone
                      and page.locator("#wb-initial-banner").count() == 0)

            # 6. 退出登录 → 回到登录页，会话 API 变 401。
            page.click('a:has-text("退出")')
            page.wait_for_load_state("domcontentloaded")
            ok &= log("logout returns to login", "/login" in page.url, page.url)
            ok &= log("/api/summary unauthorized after logout",
                      page.context.request.get(base + "/api/summary").status == 401)
        finally:
            browser.close()

    print("E2E " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
