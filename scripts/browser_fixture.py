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

    controller = SimpleNamespace(
        gateway=SimpleNamespace(alive=lambda: True),
        status=lambda: {"gatewayAlive": True, "accounts": [], "sessions": [],
                        "hermes": {"hasKey": False, "providerEntry": {}}, "bridgeUrl": ""},
        usage_snapshot=lambda: {"available": False, "hint": "S0 fixture: no usage data"},
        media_status=lambda: {"reachable": False, "healthy": 0, "total": 0},
        provider_registry=SimpleNamespace(list=list),
    )
    return build_permissions_app(controller, state, bootstrap_password=bootstrap_password, bind_ip="127.0.0.1")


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
