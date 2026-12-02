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


def main():
    signal.signal(signal.SIGTERM, stop)
    controller = SimpleNamespace(
        gateway=SimpleNamespace(alive=lambda: True),
        status=lambda: {"gatewayAlive": True, "accounts": [], "sessions": [],
                        "hermes": {"hasKey": False, "providerEntry": {}}, "bridgeUrl": ""},
        usage_snapshot=lambda: {"available": False, "hint": "S0 fixture: no usage data"},
        media_status=lambda: {"available": False},
        provider_registry=SimpleNamespace(list=list),
    )
    with TemporaryDirectory(prefix="wbcc-e2e-") as state:
        # The usage dashboard reads WEB_DATA captured at import time.
        os.environ.update(GW_ROOT=state, WEB_DATA=state)
        from permissions import build_permissions_app

        app = build_permissions_app(controller, Path(state),
                                    bootstrap_password=os.environ["WB_FIXTURE_PASSWORD"], bind_ip="127.0.0.1")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        print(f"BASE_URL=http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
