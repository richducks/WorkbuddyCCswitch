"""账号服务：管理扫码登录会话、凭据文件和账号级自动签到。

从 controller.py 提取（S2-01 accounts 服务拆分）。Controller 保留既有入口的
单行委托，以及 sessions、_sessions_lock 和 _login_lock 的兼容别名。
控制器模块的依赖通过注入的可调用对象在使用时解析，保留测试中的替换入口。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

ACCOUNT_AUTO_CHECKIN_SUFFIX = ".auto-checkin"


@dataclass(frozen=True)
class AccountSettings:
    root: Path
    binary: Path
    login_timeout: int
    filename_re: re.Pattern
    url_re: re.Pattern
    account_auto_checkin_suffix: str = ACCOUNT_AUTO_CHECKIN_SUFFIX


class LoginSession:
    def __init__(self, sid: str, filename: str, proc: subprocess.Popen):
        self.sid = sid
        self.filename = filename
        self.proc = proc
        self.started = time.monotonic()
        self.finished_at: float | None = None
        self.output: deque[str] = deque(maxlen=40)
        self.url = ""
        self.stopping = False


class AccountService:
    def __init__(
        self,
        settings: Callable[[], AccountSettings],
        process_api: Callable[[], ModuleType],
        thread_api: Callable[[], ModuleType],
        secrets_api: Callable[[], ModuleType],
        atomic_write: Callable[[Path, bytes], None],
        private_read: Callable[[Path], str],
        marker_of: Callable[[str], Path],
        pool_of: Callable[[str], bool],
    ) -> None:
        self._settings = settings
        self._process_api = process_api
        self._thread_api = thread_api
        self._secrets_api = secrets_api
        self._atomic_write = atomic_write
        self._private_read = private_read
        self._marker_of = marker_of
        self._pool_of = pool_of
        self.sessions: dict[str, LoginSession] = {}
        self._sessions_lock = threading.RLock()
        self._login_lock = threading.Lock()

    def next_filename(self) -> str:
        used = {p.name for p in self._settings().root.glob("workbuddy*.json")}
        used |= {p.name for p in (self._settings().root / ".disabled").glob("workbuddy*.json")}
        used |= {p.name.removesuffix(".checkin-only") for p in self._settings().root.glob("workbuddy*.json.checkin-only")}
        n = 2
        while f"workbuddy{n}.json" in used:
            n += 1
        return f"workbuddy{n}.json"

    def _prune_sessions(self) -> None:
        """Drop completed sessions after an hour. Caller holds _sessions_lock."""
        cutoff = time.monotonic() - 3600
        for sid in [sid for sid, s in self.sessions.items() if s.finished_at is not None and s.finished_at < cutoff]:
            del self.sessions[sid]

    def add_account(self, *, checkin_only: bool = False, file: str | None = None) -> dict:
        if not self._login_lock.acquire(blocking=False):
            raise ValueError("已有登录会话在进行，请等待完成或取消后再试")
        try:
            with self._sessions_lock:
                self._prune_sessions()
                if any(s.finished_at is None for s in self.sessions.values()):
                    raise ValueError("已有登录会话在进行，请等待完成或取消后再试")
            if file is not None:
                # 离线账号「继续扫码」：复用 login -auth 的按文件写凭据能力，重新登录到既有凭据。
                # 网关暂停（401/受限）的账号凭据已被改名为 <file>.disabled，这里同样允许
                # 继续扫码——重新登录成功后凭据恢复为生效文件，是暂停账号唯一的恢复路径。
                if not self._settings().filename_re.match(file):
                    raise ValueError("账号文件名无效")
                if self._credential_path(file) is None:
                    raise ValueError("账号凭据文件不存在，无法继续扫码")
                if self._pool_of(file) != checkin_only:
                    raise ValueError("账号池类型不匹配，请刷新页面后重试")
                filename = file
            else:
                filename = self.next_filename()
            sid = self._secrets_api().token_hex(6)
            if checkin_only:
                self._atomic_write(self._marker_of(filename), b"checkin-only\n")
            proc = self._process_api().Popen(
                [str(self._settings().binary), "login", "-auth", filename],
                cwd=self._settings().root, stdout=self._process_api().PIPE, stderr=self._process_api().STDOUT,
                text=True, bufsize=1, stdin=self._process_api().DEVNULL,
            )
            session = LoginSession(sid, filename, proc)
            with self._sessions_lock:
                self.sessions[sid] = session
            self._thread_api().Thread(target=self._pump, args=(session,), daemon=True).start()
            return {"sessionId": sid, "file": filename, "loginUrl": ""}
        finally:
            self._login_lock.release()

    def _pump(self, s: LoginSession) -> None:
        try:
            assert s.proc.stdout is not None
            with s.proc.stdout as output:
                for line in output:
                    # Keep a bounded QR preview in memory, never in a shared log file.
                    clean = re.sub(r"\x1b\[[0-9;]*m", "", line[:4096]).rstrip("\r\n")
                    with self._sessions_lock:
                        if s.stopping:
                            continue
                        if "[日志脱敏]" not in clean and "[Log]" not in clean:
                            s.output.append(clean)
                        if not s.url and (m := self._settings().url_re.search(clean)):
                            s.url = m.group(0).rstrip(".,;)")
        except (OSError, UnicodeError):
            pass
        finally:
            if s.proc.poll() is None:
                try:
                    s.proc.wait(timeout=2)
                except self._process_api().TimeoutExpired:
                    s.proc.terminate()
                    try:
                        s.proc.wait(timeout=10)
                    except self._process_api().TimeoutExpired:
                        s.proc.kill()
                        s.proc.wait()
            # 暂停账号重新扫码成功后，生效凭据已由 login 写好，顺手清掉旧的
            # <file>.disabled 残留，避免网关或运维误判账号仍处于暂停态。
            try:
                if (self._settings().root / s.filename).is_file():
                    (self._settings().root / (s.filename + ".disabled")).unlink(missing_ok=True)
            except OSError:
                pass
            with self._sessions_lock:
                s.output.clear()
                s.url = ""
                s.finished_at = time.monotonic()

    def _stop_login(self, s: LoginSession) -> None:
        if s.finished_at is None and not s.stopping:
            s.stopping = True
            if s.proc.poll() is None:
                s.proc.terminate()

    def _session_view(self, s: LoginSession, *, include_output: bool = True) -> dict:
        expired = time.monotonic() - s.started > self._settings().login_timeout
        if expired:
            self._stop_login(s)
        done = s.finished_at is not None
        status = "done" if done else ("expired" if expired else "waiting")
        show_output = include_output and not done and not s.stopping
        return {
            "sessionId": s.sid, "file": s.filename, "status": status,
            "checkinOnly": self._pool_of(s.filename),
            "loginUrl": s.url if show_output else "", "output": "\n".join(s.output) if show_output else "",
            "credentialCreated": (self._settings().root / s.filename).exists(),
        }

    def get_session(self, sid: str) -> dict:
        with self._sessions_lock:
            s = self.sessions.get(sid)
            if s is None:
                raise ValueError("登录会话不存在")
            return self._session_view(s)

    def cancel_session(self, sid: str) -> None:
        with self._sessions_lock:
            s = self.sessions.get(sid)
            if s is not None:
                self._stop_login(s)

    def _credential_path(self, filename: str) -> Path | None:
        """返回账号凭据文件：优先用当前生效文件，其次用网关暂停后的 ``<file>.disabled``。

        网关遇到 401/受限账号会把凭据改名成 ``<file>.disabled``（调度立即停止），
        但 status.json 仍列出该账号，控制台也照常渲染它的行。池标记、自动签到
        标记、移除归档这些操作只动旁路文件，必须对暂停账号继续可用，否则点击
        「代签到」只会报「凭据文件不存在」。
        """
        live = self._settings().root / filename
        if live.is_file():
            return live
        paused = self._settings().root / (filename + ".disabled")
        return paused if paused.is_file() else None

    def remove_account(self, filename: str) -> None:
        if not self._settings().filename_re.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            src = self._credential_path(filename)
            if src is None:
                raise ValueError("凭据文件不存在")
            disabled = self._settings().root / ".disabled"
            disabled.mkdir(mode=0o700, exist_ok=True)
            os.replace(src, disabled / filename)

    def set_account_pool(self, filename: str, *, checkin_only: bool) -> None:
        if not self._settings().filename_re.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            if self._credential_path(filename) is None:
                raise ValueError("凭据文件不存在")
            with self._sessions_lock:
                if any(s.filename == filename and s.finished_at is None for s in self.sessions.values()):
                    raise ValueError("请等待扫码登录完成后再移动账号")
            marker = self._marker_of(filename)
            if checkin_only:
                self._atomic_write(marker, b"checkin-only\n")
            else:
                marker.unlink(missing_ok=True)

    def account_auto_checkin_enabled(self, filename: str, *, default: bool) -> bool:
        if not self._settings().filename_re.fullmatch(filename):
            return default
        try:
            return self._private_read(self._settings().root / (filename + self._settings().account_auto_checkin_suffix)) == "enabled\n"
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            return False

    def set_account_auto_checkin(self, filename: str, enabled: bool) -> bool:
        if not self._settings().filename_re.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            if self._credential_path(filename) is None:
                raise ValueError("凭据文件不存在")
            value = b"enabled\n" if enabled else b"disabled\n"
            self._atomic_write(self._settings().root / (filename + self._settings().account_auto_checkin_suffix), value)
        return enabled
