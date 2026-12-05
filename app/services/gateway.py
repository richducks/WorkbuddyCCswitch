"""Lifecycle of the Go gateway child process."""
from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType


@dataclass(frozen=True)
class GatewaySettings:
    binary: Path
    root: Path
    web_data: Path
    port: int
    auto_disabled_file: str


class GatewayService:
    """Owns the single `serve` child process; a supervisor restarts it on crash."""

    def __init__(self, settings: Callable[[], GatewaySettings],
                 environ: Callable[[], Mapping[str, str]],
                 process_api: Callable[[], ModuleType]) -> None:
        self._settings = settings
        self._environ = environ
        self._process_api = process_api
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._shutdown = False
        self.version = "unknown"
        try:
            config = self._settings()
            out = self._process_api().run(
                [str(config.binary), "version"], cwd=config.root, capture_output=True,
                text=True, check=True, timeout=10,
            ).stdout.strip()
            self.version = out.splitlines()[-1] if out else "unknown"
        except Exception:
            pass

    def _spawn(self) -> None:
        config = self._settings()
        env = {**self._environ(), "WB_MANUAL_CHECKIN_SOCKET": str(config.web_data / "manual-checkin.sock"),
               "WB_AUTO_CHECKIN_DISABLED_FILE": str(config.web_data / config.auto_disabled_file)}
        preserve = config.web_data / ".preserve-checkin-once"
        try:
            preserve.unlink()
        except FileNotFoundError:
            pass
        else:
            env["WB_PRESERVE_CHECKIN_SCHEDULE"] = "1"
        # Only serve inherits the container log stream; account login captures QR output separately.
        process_api = self._process_api()
        self.proc = process_api.Popen(
            [str(config.binary), "serve", "-addr", "0.0.0.0", "-port", str(config.port)],
            cwd=config.root, stderr=process_api.STDOUT,
            stdin=process_api.DEVNULL, env=env,
        )

    def start(self) -> None:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return
            self._spawn()

    def supervise(self, poll_seconds: int = 5) -> None:
        """Restart the gateway child if it dies; back off if restarts keep failing."""
        delay = poll_seconds
        while not self._shutdown:
            time.sleep(delay)
            if self._shutdown:
                break
            with self._lock:
                if self._shutdown:
                    return
                if self.proc is None or self.proc.poll() is None:
                    delay = poll_seconds
                    continue
                print(f"[boot] 网关进程意外退出（退出码 {self.proc.returncode}），正在重启", flush=True)
                try:
                    self._spawn()
                except OSError as exc:
                    print(f"[boot] 网关重启失败：{type(exc).__name__}: {exc}", flush=True)
                # A successful Popen is not recovery; reset only after a live poll.
                delay = min(delay * 2, max(poll_seconds, 30))

    def stop(self, timeout: int = 20) -> None:
        with self._lock:
            self._shutdown = True
            proc, self.proc = self.proc, None
            if proc is None:
                return
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout)
                except self._process_api().TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)

    def alive(self) -> bool:
        proc = self.proc
        return proc is not None and proc.poll() is None

    def shutdown(self) -> None:
        self.stop()
