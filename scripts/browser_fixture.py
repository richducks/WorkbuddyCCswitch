"""Serve the real console with disposable state and no upstream adapters."""
import os
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))


def stop(_signum, _frame):
    raise SystemExit(0)


def create_fixture_app(state: Path, *, bootstrap_password: str | None = None):
    # The usage dashboard reads WEB_DATA captured at import time.
    os.environ.update(GW_ROOT=str(state), WEB_DATA=str(state))
    from permissions import build_permissions_app

    reserves = {
        "workbuddy.json": {"floor": 21.0, "trigger": 28.0},
        "workbuddy2.json": {"floor": 11.0, "trigger": 18.0},
    }

    def set_reserve(filename, floor, trigger=None):
        assert filename in reserves
        reserves[filename].update(floor=float(floor), trigger=float(trigger if trigger is not None else floor))

    def set_reserve_all(floor, trigger=None):
        for reserve in reserves.values():
            reserve.update(floor=float(floor), trigger=float(trigger if trigger is not None else floor))
        return len(reserves)

    def status():
        accounts = []
        for index, (filename, reserve) in enumerate(reserves.items(), 1):
            accounts.append({
                "file": filename, "label": f"S0 fixture {index}", "loaded": True,
                "edition": "plus", "state": "active", "checkinOnly": False, "reserveBlocked": False,
                "quota": {"known": True, "remaining": 100, "total": 200,
                          "reserve": reserve["floor"], "trigger": reserve["trigger"]},
                "checkin": {"status": "success", "label": "已签到"},
            })
        return {
            "gatewayAlive": True, "sessions": [], "bridgeUrl": "",
            "hermes": {"hasKey": False, "providerEntry": {}},
            "accounts": accounts,
        }

    controller = SimpleNamespace(
        gateway=SimpleNamespace(alive=lambda: True),
        status=status,
        usage_snapshot=lambda: {"available": False, "hint": "S0 fixture: no usage data"},
        # 新入口 /v2/ 的刷新按钮走 POST /api/usage/refresh（需 CSRF + usage_refresh 能力），fixture 不跑 ETL。
        usage_refresh=lambda: {
            "ok": True, "summary": {"new_rows": 0, "gateway_new_rows": 0, "total_requests": 0},
            "snapshot": {"available": False, "hint": "S0 fixture: no usage data"},
        },
        media_status=lambda: {"reachable": False, "healthy": 0, "total": 0},
        provider_registry=SimpleNamespace(list=list),
        set_reserve=set_reserve,
        set_reserve_all=set_reserve_all,
    )
    app = build_permissions_app(controller, state, bootstrap_password=bootstrap_password, bind_ip="127.0.0.1")
    viewer_password = os.environ.get("WB_FIXTURE_VIEWER_PASSWORD")
    if viewer_password:
        # 只读角色账号：验证 /v2/ 按 capabilities 隐藏写入口、服务端对写请求仍 403。
        with app.app_context():
            sm = app.appbuilder.sm
            assert sm.add_user("viewer", "E2E", "Viewer", "viewer@example.invalid",
                               sm.find_role("WorkBuddy Read Only"), password=viewer_password)
    return app


def main():
    signal.signal(signal.SIGTERM, stop)
    with TemporaryDirectory(prefix="wbcc-e2e-") as temp:
        state = Path(temp)
        app = create_fixture_app(state, bootstrap_password=os.environ.get("WB_FIXTURE_PASSWORD"))
        server = make_server("127.0.0.1", 0, app, threaded=True)
        bootstrap = state / "permissions-bootstrap"
        if bootstrap.is_file():
            print(f"BOOTSTRAP_PATH={bootstrap}", flush=True)
        print(f"BASE_URL=http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
