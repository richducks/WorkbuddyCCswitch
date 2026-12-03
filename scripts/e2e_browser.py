#!/usr/bin/env python3
"""True-browser E2E for the permissions console (isolated instance, no production impact).

Serves the console with disposable state on a loopback-only ephemeral port.
Drives headless Chrome/Chromium through first login, the password-change gate,
credential rotation, authenticated summary, and logout.

Test-only tool: run inside the isolated venv (requirements-lock.txt plus
`coverage` and `playwright`). Chrome discovery order: $E2E_CHROME, then
well-known system names, then the ms-playwright browser cache.
"""
import glob
import os
import secrets
import shutil
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from werkzeug.serving import make_server

from browser_fixture import create_fixture_app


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


@contextmanager
def serve_app():
    with TemporaryDirectory(prefix="wb-e2e-") as temp:
        state = Path(temp)
        app = create_fixture_app(state)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}", state / "permissions-bootstrap"
            finally:
                server.shutdown()
                thread.join()


def login(page, base, password):
    page.goto(base + "/login/", wait_until="domcontentloaded")
    page.fill('input[name="username"]', "admin")
    page.fill('input[name="password"]', password)
    page.click('input[type="submit"]')
    page.wait_for_load_state("domcontentloaded")


def exercise_browser(base, bootstrap):
    from playwright.sync_api import sync_playwright

    initial_password = bootstrap.read_text(encoding="utf-8").partition("\n")[0]
    new_password = "E2E-only-" + secrets.token_urlsafe(32)
    chrome = find_chrome()
    if not chrome:
        return log("Chrome/Chromium executable available (set E2E_CHROME)", False)
    print("chrome =", chrome)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, headless=True,
                                     args=["--disable-background-networking"])
        try:
            context = browser.new_context()
            context.route("**/*", lambda route: route.continue_()
                          if route.request.url.startswith(base + "/") else route.abort())
            page = context.new_page()

            page.goto(base + "/", wait_until="domcontentloaded")
            ok = log("login gate redirects to /login/", urlsplit(page.url).path == "/login/", page.url)
            ok &= log("login page is simplified Chinese with CSRF",
                      "用户名" in page.content() and "密码" in page.content()
                      and 'name="csrf_token"' in page.content())
            ok &= log("/api/summary requires login", context.request.get(base + "/api/summary").status == 401)

            login(page, base, "123456")
            ok &= log("legacy fixed password rejected", urlsplit(page.url).path == "/login/", page.url)
            login(page, base, initial_password)
            ok &= log("generated initial password lands on the password change page",
                      urlsplit(page.url).path == "/initial-password", page.url)
            page.goto(base + "/", wait_until="domcontentloaded")
            if not log("console directs pending login to password change",
                       urlsplit(page.url).path == "/initial-password", page.url):
                return False
            ok &= log("/api/summary blocked pending password change",
                      context.request.get(base + "/api/summary").status == 403)
            ok &= log("healthz remains available pending password change",
                      context.request.get(base + "/healthz").status == 200)
            ok &= log("static assets remain available pending password change",
                      context.request.get(base + "/providers.js").status == 200)
            page.get_by_role("link", name="退出").click()
            ok &= log("pending user can log out", urlsplit(page.url).path == "/login/", page.url)

            login(page, base, initial_password)
            page.fill('input[name="current_password"]', initial_password)
            page.fill('input[name="new_password"]', new_password)
            page.get_by_role("button", name="保存密码").click()
            page.wait_for_load_state("domcontentloaded")
            ok &= log("password change returns to login", urlsplit(page.url).path == "/login/", page.url)
            ok &= log("/api/summary unauthorized immediately after password change",
                      context.request.get(base + "/api/summary").status == 401)
            ok &= log("generated bootstrap file removed after password change", not bootstrap.exists())
            login(page, base, initial_password)
            ok &= log("used initial password rejected", urlsplit(page.url).path == "/login/", page.url)
            login(page, base, new_password)
            page.goto(base + "/", wait_until="domcontentloaded")
            if not log("new password reaches console", urlsplit(page.url).path == "/", page.url):
                return False
            ok &= log("/api/summary authorized after rotation",
                      context.request.get(base + "/api/summary").status == 200)

            page.locator("#logoutLink").click()
            ok &= log("logout returns to login", urlsplit(page.url).path == "/login/", page.url)
            ok &= log("/api/summary unauthorized after logout",
                      context.request.get(base + "/api/summary").status == 401)
            return ok
        finally:
            browser.close()


def main():
    with serve_app() as (base, bootstrap):
        print("base =", base)
        ok = log("fresh loopback console generates a bootstrap file", bootstrap.is_file())
        if ok:
            ok = exercise_browser(base, bootstrap)
    print("E2E " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
