"""Controller for the WorkBuddy <-> Hermes Docker stack.

All credential files stay inside the private gateway data volume. This module
only exposes non-identifying labels to the web console.
"""
from __future__ import annotations

import http.client
import json
import math
import os
import re
import secrets
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from checkin import LABELS as CHECKIN_LABELS, atomic, candidates, day, lock, snapshot
from manual_checkin import request_manual_checkin
from provider_registry import ProviderRegistry

BJ = timezone(timedelta(hours=8))
ROOT = Path(os.environ.get("GW_ROOT", "/data/gateway"))
WEB_DATA = Path(os.environ.get("WEB_DATA", "/data/web"))
BIN = Path(os.environ.get("GW_BIN", "/app/bin/workbuddy-gateway"))
GW_PORT = int(os.environ.get("GW_PORT", "8317"))


def bind_ip(value: str) -> str:
    addr = IPv4Address(value)
    if addr.is_loopback or any(addr in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        return str(addr)
    raise ValueError("BIND_IP 必须是回环或专用局域网 IPv4 地址，不能是 0.0.0.0 或公网地址")


HOST_BIND_IP = bind_ip(os.environ.get("HOST_BIND_IP", "127.0.0.1"))
HOST_GW_PORT = int(os.environ.get("HOST_GW_PORT", str(GW_PORT)))
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT", "8318"))
HOST_BRIDGE_PORT = int(os.environ.get("HOST_BRIDGE_PORT", str(BRIDGE_PORT)))
LOGIN_TIMEOUT = int(os.environ.get("LOGIN_TIMEOUT", "300"))
AUTO_DISABLED_FILE = "auto-checkin.disabled"
ACCOUNT_AUTO_CHECKIN_SUFFIX = ".auto-checkin"
FILE_RE = re.compile(r"^workbuddy[0-9]*\.json$")
URL_RE = re.compile(r"https://copilot\.tencent\.com/login\?[^\s\u2580-\u25ff]+")
# Legacy ceilings, deliberately not extended and not configurable: the MCP
# ceiling is the worst-case blocking video call; the in-flight cap and
# disconnect cancellation keep console threads free instead.
MEDIA_MCP_TIMEOUT = 900.0
CONSOLE_THREADS = 16
CONSOLE_RESERVED_THREADS = 10
MEDIA_MCP_MAX_INFLIGHT_DEFAULT = CONSOLE_THREADS - CONSOLE_RESERVED_THREADS
MEDIA_MCP_POLL_SECONDS = 1.0
_MCP_GATE: tuple[int, threading.BoundedSemaphore] | None = None
_MCP_GATE_LOCK = threading.Lock()


class MediaReadWatch:
    """Interrupt blocking HTTP reads without restarting the HTTP parser."""

    def __init__(self, sock, disconnected, timeout):
        self.sock = sock
        self.disconnected = disconnected
        self.deadline = time.monotonic() + timeout
        self.header_lock = threading.Lock()
        self.headers_done = False
        self.stopped = threading.Event()
        self.cancelled = threading.Event()
        self.timed_out = threading.Event()
        self.thread = threading.Thread(target=self.watch, name="media-mcp-read", daemon=True)
        self.thread.start()

    def watch(self):
        while not self.stopped.is_set():
            if self.disconnected():
                self.cancelled.set()
            with self.header_lock:
                if not self.headers_done and time.monotonic() >= self.deadline:
                    self.timed_out.set()
            if not (self.cancelled.is_set() or self.timed_out.is_set()):
                self.stopped.wait(MEDIA_MCP_POLL_SECONDS)
                continue
            # HTTPResponse can own the socket after HTTPConnection detaches it.
            # Shutdown interrupts its buffered read; only the owner closes it.
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return

    def finish_headers(self):
        with self.header_lock:
            if time.monotonic() >= self.deadline:
                self.timed_out.set()
            self.headers_done = True

    def close(self):
        self.stopped.set()
        self.thread.join()


class MediaResponseBody:
    """Own the upstream response even when WSGI never starts iteration."""

    def __init__(self, response, conn, gate, disconnected, watch):
        self.response, self.conn, self.gate = response, conn, gate
        self.disconnected = disconnected
        self.watch = watch
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.closed:
            raise StopIteration
        try:
            if not (self.disconnected and self.disconnected()):
                chunk = self.response.read1(65536)
                if chunk and not (self.watch and self.watch.cancelled.is_set()):
                    return chunk
        except (OSError, http.client.HTTPException):
            cancelled = self.watch and self.watch.cancelled.is_set()
            self.close()
            if cancelled:
                raise StopIteration from None
            raise
        except BaseException:
            self.close()
            raise
        self.close()
        raise StopIteration

    def close(self):
        if self.closed:
            return
        self.closed = True
        close_media_response(self.conn, self.response, self.gate, self.watch)


def close_media_response(conn, response, gate, watch):
    if watch:
        watch.close()
    try:
        if response is not None:
            response.close()
    finally:
        try:
            if conn is not None:
                conn.close()
        finally:
            gate.release()


def media_mcp_inflight_limit() -> int:
    raw = os.environ.get("WB_MEDIA_MCP_MAX_INFLIGHT", "")
    try:
        limit = int(raw)
    except ValueError:
        return MEDIA_MCP_MAX_INFLIGHT_DEFAULT
    if limit < 1:
        return MEDIA_MCP_MAX_INFLIGHT_DEFAULT
    return min(limit, MEDIA_MCP_MAX_INFLIGHT_DEFAULT)


def media_mcp_gate() -> threading.BoundedSemaphore:
    """One bounded gate per process; rebuilt only when the configured limit changes."""
    global _MCP_GATE
    limit = media_mcp_inflight_limit()
    with _MCP_GATE_LOCK:
        if _MCP_GATE is None or _MCP_GATE[0] != limit:
            _MCP_GATE = (limit, threading.BoundedSemaphore(limit))
        return _MCP_GATE[1]



def checkin_only_marker(filename: str) -> Path:
    return ROOT / (filename + ".checkin-only")


def is_checkin_only(filename: str) -> bool:
    try:
        checkin_only_marker(filename).lstat()
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def private_write(path: Path, data: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write(data)


def private_read(path: Path) -> str:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("不是普通文件")
        return f.read()


def mask(value: str) -> str:
    if len(value) <= 10:
        return "***"
    return value[:4] + "***" + value[-4:]


def _epoch(value: object) -> int | None:
    """Normalise a gateway epoch-seconds field; anything else means unknown."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return value if value > 0 else None


def _expire_in(expire_at: int | None, now: float | None = None) -> int | None:
    """Whole days left before the quota window closes (negative once passed).

    Future windows round up so a TTL of 23h still reads "1 天"; past ones round
    down so "已过期" never shows 0.
    """
    if expire_at is None:
        return None
    delta = expire_at - (time.time() if now is None else now)
    return math.floor(delta / 86400) if delta < 0 else math.ceil(delta / 86400)


def expiry_windows(accounts: list[dict], now: float | None = None) -> dict:
    """Sum still-usable quota per expiry window for the console warning bar.

    Windows are measured from now to the earliest quota period end reported by
    the gateway (`quotaExpireAt`). Accounts with unknown or expired windows are
    left out entirely so the numbers never overstate what can still be spent.
    """
    now = time.time() if now is None else now
    windows = {"within3d": 3, "within7d": 7}
    out: dict[str, dict[str, float]] = {name: {"quota": 0.0, "accounts": 0.0} for name in windows}
    earliest: int | None = None
    for account in accounts:
        expire_at = _epoch(account.get("expireAt"))
        if expire_at is None:
            continue
        remaining = (account.get("quota") or {}).get("remaining")
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)) or remaining <= 0:
            continue
        earliest = expire_at if earliest is None else min(earliest, expire_at)
        for name, days in windows.items():
            if expire_at - now <= days * 86400:
                out[name]["quota"] += float(remaining)
                out[name]["accounts"] += 1
    return {**out, "earliestAt": earliest}


class Gateway:
    """Owns the single `serve` child process; a supervisor restarts it on crash."""

    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._shutdown = False
        self.version = "unknown"
        try:
            out = subprocess.run([str(BIN), "version"], cwd=ROOT, capture_output=True,
                                 text=True, check=True, timeout=10).stdout.strip()
            self.version = out.splitlines()[-1] if out else "unknown"
        except Exception:
            pass

    def _spawn(self) -> None:
        env = {**os.environ, "WB_MANUAL_CHECKIN_SOCKET": str(WEB_DATA / "manual-checkin.sock"),
               "WB_AUTO_CHECKIN_DISABLED_FILE": str(WEB_DATA / AUTO_DISABLED_FILE)}
        preserve = WEB_DATA / ".preserve-checkin-once"
        try:
            preserve.unlink()
        except FileNotFoundError:
            pass
        else:
            env["WB_PRESERVE_CHECKIN_SCHEDULE"] = "1"
        # Only serve inherits the container log stream; account login captures QR output separately.
        self.proc = subprocess.Popen(
            [str(BIN), "serve", "-addr", "0.0.0.0", "-port", str(GW_PORT)],
            cwd=ROOT, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, env=env,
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
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=10)

    def alive(self) -> bool:
        proc = self.proc
        return proc is not None and proc.poll() is None

    def shutdown(self) -> None:
        self.stop()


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


class Controller:
    def __init__(self, gateway: Gateway):
        self.gateway = gateway
        self.sessions: dict[str, LoginSession] = {}
        self._sessions_lock = threading.RLock()
        self._login_lock = threading.Lock()
        self._usage_lock = threading.Lock()  # 序列化「刷新数据」触发的容器内 ETL
        self._labels_lock = threading.Lock()
        self.labels_path = WEB_DATA / "labels.json"
        self._reserves_lock = threading.Lock()
        self.reserves_path = ROOT / "reserve.json"
        self._pins_lock = threading.Lock()
        self.pins_path = ROOT / "pins.json"
        self._orders_lock = threading.Lock()
        self.orders_path = ROOT / "order.json"
        self.provider_registry = ProviderRegistry(WEB_DATA / "providers.json")
        snapshot_override = os.environ.get("WB_USAGE_SNAPSHOT")
        self.usage_path = Path(snapshot_override) if snapshot_override else WEB_DATA / "usage_console_snapshot.json"
        # The host ETL can still update its legacy report, but never owns the console snapshot.
        self._usage_read_paths = (self.usage_path,) if snapshot_override else (
            self.usage_path, WEB_DATA / "usage_snapshot.json",
        )
        self.dashboard_path = WEB_DATA / "usage_dashboard.html"
        self._catalog: list[dict] = []
        self._catalog_refresh_at = 0.0
        self._catalog_fetching = False
        self._catalog_lock = threading.Lock()

    # ---------- labels / presentation ----------
    def _read_labels(self) -> dict[str, str]:
        try:
            data = json.loads(private_read(self.labels_path))
            return ({k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
                    if isinstance(data, dict) else {})
        except (OSError, ValueError):
            return {}

    def labels(self) -> dict[str, str]:
        with self._labels_lock:
            return self._read_labels()

    def set_label(self, filename: str, label: str) -> None:
        if not FILE_RE.match(filename) or not label.strip():
            raise ValueError("文件名或标签无效")
        label = re.sub(r"[\x00-\x1f\x7f]", "", label).strip()[:32]
        with self._labels_lock:
            data = self._read_labels()
            data[filename] = label
            private_write(self.labels_path, json.dumps(data, ensure_ascii=False))

    # ---------- reserve quotas (gateway hot-reloads ROOT/reserve.json) ----------
    DEFAULT_RESERVE = 100.0

    @staticmethod
    def _reserve_num(value) -> float | None:
        """变频参数合法性：非负有限数字，返回 float；否则 None。"""
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and value == value and 0 <= value < float("inf"):
            return float(value)
        return None

    @classmethod
    def _reserve_rule(cls, floor, trigger=None) -> dict[str, float]:
        floor_v = cls._reserve_num(floor)
        if floor_v is None:
            raise ValueError("最低保留值必须是非负数字")
        if trigger is None:
            trigger_v = floor_v
        else:
            trigger_v = cls._reserve_num(trigger)
            if trigger_v is None:
                raise ValueError("触发消耗值必须是非负数字")
        if trigger_v < floor_v:
            raise ValueError("触发消耗值不能低于最低保留值")
        return {"floor": floor_v, "trigger": trigger_v}

    def reserves(self) -> dict[str, dict[str, float]]:
        """变频保留参数：文件名 → {"floor": 最低保留值, "trigger": 触发消耗值}。

        兼容旧格式（纯数字 = 静态保留线，无滞回）；非法条目忽略，与网关解析规则一致。
        """
        try:
            data = json.loads(private_read(self.reserves_path))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict[str, float]] = {}
        for k, v in data.items():
            if not isinstance(k, str):
                continue
            num = self._reserve_num(v)
            if num is not None:
                out[k] = {"floor": num, "trigger": num}
            elif isinstance(v, dict):
                floor = self._reserve_num(v.get("floor"))
                if floor is None:
                    continue
                trigger = self._reserve_num(v.get("trigger"))
                # trigger 缺省/非法时按 floor 处理（无滞回），与网关 parseReserveRule 一致
                if trigger is None:
                    trigger = floor
                out[k] = {"floor": floor, "trigger": max(trigger, floor)}
        return out

    def set_reserve(self, filename: str, floor: float, trigger: float | None = None) -> None:
        if not FILE_RE.match(filename):
            raise ValueError("文件名无效")
        rule = self._reserve_rule(floor, trigger)
        with self._reserves_lock:
            data = self.reserves()
            data[filename] = rule
            atomic(self.reserves_path, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def set_reserve_all(self, floor: float, trigger: float | None = None) -> int:
        """在一次锁和一次文件替换中更新全部账号，写入失败不留下混合配置。"""
        rule = self._reserve_rule(floor, trigger)
        files = sorted(p.name for p in ROOT.glob("workbuddy*.json")
                       if p.is_file() and FILE_RE.match(p.name)
                       and p.name != "workbuddy-status.json")
        if not files:
            return 0
        with self._reserves_lock:
            data = self.reserves()
            data.update({name: dict(rule) for name in files})
            atomic(self.reserves_path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
        return len(files)

    # ---------- pinned accounts (gateway hot-reloads ROOT/pins.json) ----------
    def pins(self) -> dict[str, int]:
        """置顶账号：文件名 → 置顶顺序（1 最优先）。网关选号时先消耗置顶账号。"""
        try:
            data = json.loads(private_read(self.pins_path))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {name: rank for name, rank in data.items()
                if isinstance(name, str) and isinstance(rank, int) and not isinstance(rank, bool) and rank >= 1}

    def set_pin(self, filename: str, pinned: bool) -> None:
        if not isinstance(pinned, bool):
            raise ValueError("置顶参数必须为布尔值")
        if not FILE_RE.match(filename):
            raise ValueError("文件名无效")
        with self._pins_lock:
            data = self.pins()
            if pinned:
                if filename not in data:
                    data[filename] = (max(data.values()) + 1) if data else 1
            else:
                data.pop(filename, None)
            atomic(self.pins_path, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def orders(self) -> dict[str, int]:
        """手动序号：文件名 → 表格顺序（1 起）。网关用它决定置顶组内及同到期时的先后。"""
        try:
            data = json.loads(private_read(self.orders_path))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {name: seq for name, seq in data.items()
                if isinstance(name, str) and isinstance(seq, int) and not isinstance(seq, bool) and seq >= 1}

    def set_order(self, files: list) -> None:
        """保存拖动后的完整账号顺序（表格自上而下）。

        置顶账号的相对顺序回写 pins.json（网关按 rank 消耗置顶组），全表顺序写入
        order.json：置顶组内、未置顶组内到期相同或未知时按此先后消耗。
        """
        if not isinstance(files, list) or not files:
            raise ValueError("请提供完整的账号顺序")
        ordered: list[str] = []
        for item in files:
            if not isinstance(item, str) or not FILE_RE.match(item):
                raise ValueError("文件名无效")
            if item not in ordered:
                ordered.append(item)
        with self._pins_lock, self._orders_lock:
            pins = self.pins()
            pinned_ordered = [name for name in ordered if name in pins]
            # 已置顶但不在请求里的账号（异常场景）按原顺序排在置顶组末尾，避免 rank 冲突。
            leftover = sorted(set(pins) - set(pinned_ordered), key=lambda f: pins[f])
            for rank, name in enumerate(pinned_ordered + leftover, 1):
                pins[name] = rank
            atomic(self.pins_path, json.dumps(pins, ensure_ascii=False).encode("utf-8"))
            atomic(self.orders_path,
                   json.dumps({name: seq for seq, name in enumerate(ordered, 1)},
                              ensure_ascii=False).encode("utf-8"))

    def alias(self, filename: str, index: int) -> str:
        return self.labels().get(filename) or f"账号 {index} · {filename}"

    # ---------- status ----------
    def _status_doc(self) -> dict:
        for _ in range(3):
            try:
                return json.loads(private_read(ROOT / "workbuddy-status.json"))
            except (OSError, ValueError):
                time.sleep(1)
        return {"accounts": [], "updatedAt": 0}

    def media_status(self) -> dict:
        """Read-only health probe of the media panel over the compose network.

        Non-fatal on any error: the console keeps rendering and the panel link
        stays available even when the media service is down or rebuilding.
        """
        host = os.environ.get("WB2API_CONTAINER_NAME", "wb2api-panel")
        status = {"panelUrl": "/panel/", "reachable": False, "healthy": 0, "total": 0}
        conn = None
        try:
            conn = http.client.HTTPConnection(host, 7863, timeout=2)
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            body = resp.read(2048).decode("utf-8", "replace")
            if resp.status in (200, 503):
                doc = json.loads(body)
                if doc.get("service") == "workbuddy2api":
                    status["reachable"] = True
                    healthy, total = doc.get("healthy", 0), doc.get("total", 0)
                    if isinstance(healthy, int) and isinstance(total, int) and 0 <= healthy <= total:
                        status["healthy"], status["total"] = healthy, total
        except (OSError, http.client.HTTPException, ValueError):
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
        return status

    def media_proxy(self, *, method: str, resource: str, query_string: bytes,
                    content_type: str, body: bytes):
        """Proxy the media panel without exposing its API key to the browser."""
        if "\\" in resource or any(segment in {".", ".."} for segment in resource.split("/")):
            payload = json.dumps({"error": "媒体面板路径无效"}).encode("utf-8")
            return 400, payload, {"Content-Type": "application/json; charset=utf-8"}
        host = os.environ.get("WB2API_CONTAINER_NAME", "wb2api-panel")
        config = Path(os.environ.get("WB2API_CONFIG", "/run/wb2api/config.json"))
        api_key = json.loads(private_read(config))["api_key"]
        target = "/panel/" + urllib.parse.quote(
            resource, safe="/-._~!$&'()+,;=:@"
        )
        if query_string:
            target += "?" + query_string.decode("ascii")
        conn = http.client.HTTPConnection(host, 7863, timeout=30)
        request_headers = {"Authorization": "Bearer " + api_key}
        if content_type:
            request_headers["Content-Type"] = content_type
        try:
            conn.request(method, target, body=body, headers=request_headers)
            response = conn.getresponse()
            payload = response.read()
            if response.status == 401:
                payload = json.dumps({"error": "媒体服务鉴权配置异常"}).encode("utf-8")
                return 503, payload, {"Content-Type": "application/json; charset=utf-8"}
            headers = {}
            for name, value in response.getheaders():
                lower = name.lower()
                if lower not in {"content-type", "content-disposition", "content-security-policy"}:
                    continue
                if lower == "content-security-policy":
                    # 面板以同源 iframe 内嵌于控制台；上游默认 frame-ancestors 'none'
                    # 会让浏览器拒绝任何 iframe 渲染（媒体面板页因此空白）。
                    # 仅将该指令放宽为 'self'，其余 CSP 指令原样透传。
                    value = re.sub(r"frame-ancestors\s*[^;]*", "frame-ancestors 'self'", value)
                headers[name] = value
            return response.status, payload, headers
        finally:
            conn.close()

    def media_mcp(self, *, method: str, body: bytes, content_type: str,
                  forward_headers: dict, disconnected=None):
        """把 wb2api 的 MCP 端点透传到统一入口：Authorization 优先透传调用方凭据
        （上游 wb2api 自行校验），缺省时才注入服务端密钥；会话与协议版本头双向保留。
        MCP 长调用（生视频阻塞分钟级）远超面板代理的 30 秒，因此沿用 900 秒上限，
        但不再整段读取：响应按块转发；客户端在上游应答前断开时立刻释放线程并
        关闭上游连接；同一时刻在途的 MCP 调用受 WB_MEDIA_MCP_MAX_INFLIGHT 限制，
        超限直接返回 429（可重试），保证控制台状态查询始终有线程可用。"""
        host = os.environ.get("WB2API_CONTAINER_NAME", "wb2api-panel")
        request_headers = {name: value for name, value in forward_headers.items() if value}
        if not request_headers.get("Authorization"):
            config = Path(os.environ.get("WB2API_CONFIG", "/run/wb2api/config.json"))
            request_headers["Authorization"] = "Bearer " + json.loads(private_read(config))["api_key"]
        if content_type:
            request_headers["Content-Type"] = content_type
        gate = media_mcp_gate()
        if not gate.acquire(blocking=False):
            payload = json.dumps({"error": "媒体网关繁忙，请稍后重试", "retryable": True,
                                  "inflightLimit": media_mcp_inflight_limit()}, ensure_ascii=False)
            return 429, payload.encode(), {"Content-Type": "application/json; charset=utf-8",
                                           "Retry-After": "5"}
        conn = watch = response = stream = None
        try:
            conn = http.client.HTTPConnection(host, 7863, timeout=MEDIA_MCP_TIMEOUT)
            conn.request(method, "/mcp", body=body, headers=request_headers)
            sock = getattr(conn, "sock", None)
            if disconnected is not None and isinstance(sock, socket.socket):
                watch = MediaReadWatch(sock, disconnected, MEDIA_MCP_TIMEOUT)
            try:
                response = conn.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                if watch and watch.cancelled.is_set():
                    return 499, b"", {}
                if watch and watch.timed_out.is_set():
                    raise TimeoutError("upstream header timeout") from exc
                raise
            if watch:
                watch.finish_headers()
                if watch.cancelled.is_set():
                    return 499, b"", {}
                if watch.timed_out.is_set():
                    raise TimeoutError("upstream header timeout")
            headers = {name: value for name, value in response.getheaders()
                       if name.lower() in {"content-type", "mcp-session-id"}}
            stream = MediaResponseBody(response, conn, gate, disconnected, watch)
            return response.status, stream, headers
        finally:
            if stream is None:
                close_media_response(conn, response, gate, watch)

    def status(self) -> dict:
        doc = self._status_doc()
        today = day()
        auto_default = self.auto_checkin_enabled()
        updated = doc.get("updatedAt")
        snapshot_fresh = type(updated) in (int, float) and -5 <= time.time() - updated <= 35
        manual_available = (snapshot_fresh and self.gateway.alive()
                            and (WEB_DATA / "manual-checkin.sock").is_socket())
        labels = self.labels()
        reserves = self.reserves()
        pins = self.pins()
        orders = self.orders()
        by_file = {}
        for a in doc.get("accounts") or []:
            name = Path(a.get("path") or "").name
            if name:
                by_file[name] = a
        disk_files = sorted(p.name for p in ROOT.glob("workbuddy*.json") if p.is_file() and FILE_RE.match(p.name))
        all_files = sorted(set(by_file) | set(disk_files))
        accounts = []
        for i, name in enumerate(all_files, 1):
            a = by_file.get(name)
            auto_enabled = self.account_auto_checkin_enabled(name, default=auto_default)
            c = (a or {}).get("checkin") or {}
            current = snapshot_fresh and c.get("date") == today
            state = str(c.get("status", "")) if current else ""
            checkin = {
                "date": c.get("date"),
                "status": state,
                "label": CHECKIN_LABELS.get(state, "今日未确认") if current else "今日未确认",
                "attempts": c.get("attempts") if current else None,
                "lastAt": c.get("lastAt") if current else None,
                "nextAt": c.get("nextAt") if current and auto_enabled and manual_available else None,
                "message": c.get("message", "") if current else "",
            }
            eligible = bool(current and a and name in candidates({name: a}, [name], today))
            checkin_only = is_checkin_only(name)
            # 成长值（只读查询结果）：仅展示当日数据，隔天的缓存直接丢弃，避免误报已领取。
            g = (a or {}).get("growth") or {}
            try:
                g_day = datetime.fromtimestamp(g["updatedAt"], BJ).date() if g else None
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                g_day = None
            growth = g if snapshot_fresh and g_day is not None and g_day.isoformat() == today else None
            expire_at = _epoch(a.get("quotaExpireAt")) if a else None
            # 变频保留参数：无自定义时默认 floor=trigger=100（无滞回，等同旧版静态保留线）
            rule = reserves.get(name) or {"floor": self.DEFAULT_RESERVE, "trigger": self.DEFAULT_RESERVE}
            accounts.append({
                "file": name,
                "checkinOnly": checkin_only,
                "autoCheckinEnabled": auto_enabled,
                "pinRank": pins.get(name, 0),
                "seq": orders.get(name, 0),
                "label": labels.get(name) or f"账号 {i} · {name}",
                # reserveBlocked 由网关变频滞回逻辑计算：跌破最低保留值暂扣，补回到触发消耗值恢复）
                "reserveBlocked": bool(a.get("reserveBlocked")) if a else False,
                "loaded": a is not None,
                "edition": a.get("edition") if a else None,
                "state": a.get("state") if a else None,
                "schedulingEnabled": a.get("schedulingEnabled") if a else None,
                "planLabel": a.get("planLabel") if a else None,
                "quota": {
                    "total": a.get("quotaTotal") if a else None,
                    "used": a.get("quotaUsed") if a else None,
                    "remaining": a.get("quotaRemaining") if a else None,
                    "known": a.get("quotaKnown") if a else None,
                    "expireAt": a.get("quotaExpireAt") if a else None,
                    "batches": (a.get("creditBatches") or []) if snapshot_fresh else [],
                    "reserve": rule["floor"],
                    "trigger": rule["trigger"],
                } if a else None,
                "expireAt": expire_at,
                "expireIn": _expire_in(expire_at),
                "checkin": checkin,
                "growth": growth,
                "eligible": not checkin_only and eligible,
                "manualEligible": bool(not checkin_only and manual_available and current and c.get("manualReady") is True),
            })
        with self._sessions_lock:
            self._prune_sessions()
            sessions = [self._session_view(s, include_output=False) for s in self.sessions.values()]
        return {
            "now": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S CST"),
            "version": self.gateway.version,
            "gatewayAlive": self.gateway.alive(),
            "updatedAt": doc.get("updatedAt"),
            "accounts": accounts,
            "expiry": expiry_windows(accounts),
            "autoCheckinEnabled": auto_default,
            "sessions": sessions,
            "hermes": self.hermes(),
            "modelCatalog": self.model_catalog(),
            "bridgePort": HOST_BRIDGE_PORT,
            "bridgeUrl": f"http://{HOST_BIND_IP}:{HOST_BRIDGE_PORT}",
        }

    # ---------- usage dashboard ----------
    @staticmethod
    def _usage_payload(path: Path) -> dict:
        data = json.loads(private_read(path))
        if not isinstance(data, dict) or not isinstance(data.get("kpi"), dict) or not isinstance(data.get("days"), list):
            raise ValueError("用量快照格式不正确")
        if type(data["kpi"].get("requests", 0)) is not int:
            raise ValueError("用量快照缺少有效的请求数")
        return data

    def usage_snapshot(self) -> dict:
        """Read the last successful snapshot without triggering imports."""
        for path in self._usage_read_paths:
            try:
                return {"available": True, "payload": self._usage_payload(path)}
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                return {"available": False, "hint": "暂时无法读取用量数据。请联系管理员重新刷新。"}
        return {"available": False, "hint": "尚未生成用量数据。管理员可点击「刷新数据」，统计已记录的网关请求。"}

    @staticmethod
    def _usage_keeps_history(previous: dict, current: dict) -> bool:
        # A matching total can hide a lost day or an entire data source.
        def reduced(before, after):
            return type(before) is int and before > 0 and (type(after) is not int or after < before)

        for key in ("requests", "codex_requests", "gateway_requests"):
            if reduced(previous["kpi"].get(key), current["kpi"].get(key)):
                return False
        per_day = {day["day"]: day.get("req") for day in current["days"]}
        return not any(reduced(day.get("req"), per_day.get(day.get("day"))) for day in previous["days"]
                       if isinstance(day, dict))

    def usage_refresh(self) -> dict:
        """Increment the local ledger, then publish a validated snapshot atomically."""
        if not self._usage_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有一次刷新正在进行，请稍候再试。"}
        try:
            default_etl = Path(__file__).resolve().parents[1] / "scripts/usage_etl/etl_behavior_ledger.py"
            etl = Path(os.environ.get("WB_ETL_SCRIPT", default_etl))
            ledger = Path(os.environ.get("WB_LEDGER_DB", WEB_DATA / "usage_ledger.db"))
            cc_export = WEB_DATA / "cc-switch-export.db"
            previous = self.usage_snapshot().get("payload")
            if previous and previous["kpi"].get("requests", 0) and not ledger.is_file():
                return {"ok": False, "error": "已保留旧用量历史。请先按部署文档迁移原账本，再刷新。"}
            with tempfile.TemporaryDirectory(prefix=".usage-", dir=self.usage_path.parent) as work:
                candidate = Path(work) / self.usage_path.name
                # 看板 HTML 与快照同批生成：先落临时目录，校验通过后一起替换发布，
                # 校验失败（如历史守卫拦截）时不会留下与快照不一致的半新看板。
                candidate_html = Path(work) / "usage_dashboard.html"
                env = {**os.environ,
                       "BEHAVIOR_LEDGER_DB": str(ledger),
                       "CC_SWITCH_DB": os.environ.get("CC_SWITCH_DB", str(cc_export) if cc_export.is_file() else ""),
                       "GW_STATS": os.environ.get("GW_STATS", str(ROOT / "stats.json")),
                       "WB_USAGE_SNAPSHOT": str(candidate),
                       "WB_USAGE_HTML": str(candidate_html)}
                proc = subprocess.run(
                    [sys.executable, str(etl)], env=env, capture_output=True, text=True, timeout=300,
                )
                if proc.returncode != 0:
                    raise ValueError(proc.stderr.strip()[-1000:] or f"ETL 退出码 {proc.returncode}")
                summary = json.loads(proc.stdout)
                if not isinstance(summary, dict) or summary.get("snapshot_error") or summary.get("gateway_error"):
                    raise ValueError("ETL 未成功生成完整快照")
                payload = self._usage_payload(candidate)
                count = payload["kpi"].get("requests")
                if count is None or count != summary.get("total_requests"):
                    raise ValueError("用量快照与刷新结果不一致")
                if previous and not self._usage_keeps_history(previous, payload):
                    return {"ok": False, "error": "新账本缺少已有历史，已保留上次数据。请检查迁移的账本。"}
                os.replace(candidate, self.usage_path)
                if candidate_html.is_file():
                    os.replace(candidate_html, self.dashboard_path)
                summary["snapshot_path"] = str(self.usage_path)
                summary["dashboard_path"] = str(self.dashboard_path)  # ETL 只知临时路径，这里报最终位置
                return {"ok": True, "summary": summary, "snapshot": {"available": True, "payload": payload}}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "用量刷新超时，请稍后重试。"}
        except (OSError, ValueError) as exc:
            print(f"[usage] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return {"ok": False, "error": "用量刷新失败。请检查网关统计、可选数据源和数据目录权限。"}
        finally:
            self._usage_lock.release()

    # ---------- accounts ----------
    def next_filename(self) -> str:
        used = {p.name for p in ROOT.glob("workbuddy*.json")}
        used |= {p.name for p in (ROOT / ".disabled").glob("workbuddy*.json")}
        used |= {p.name.removesuffix(".checkin-only") for p in ROOT.glob("workbuddy*.json.checkin-only")}
        n = 2
        while f"workbuddy{n}.json" in used:
            n += 1
        return f"workbuddy{n}.json"

    def _prune_sessions(self) -> None:
        """Drop completed sessions after an hour. Caller holds _sessions_lock."""
        cutoff = time.monotonic() - 3600
        for sid in [sid for sid, s in self.sessions.items() if s.finished_at is not None and s.finished_at < cutoff]:
            del self.sessions[sid]

    def add_account(self, *, checkin_only: bool = False) -> dict:
        if not self._login_lock.acquire(blocking=False):
            raise ValueError("已有登录会话在进行，请等待完成或取消后再试")
        try:
            with self._sessions_lock:
                self._prune_sessions()
                if any(s.finished_at is None for s in self.sessions.values()):
                    raise ValueError("已有登录会话在进行，请等待完成或取消后再试")
            filename = self.next_filename()
            sid = secrets.token_hex(6)
            if checkin_only:
                atomic(checkin_only_marker(filename), b"checkin-only\n")
            proc = subprocess.Popen(
                [str(BIN), "login", "-auth", filename],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, stdin=subprocess.DEVNULL,
            )
            session = LoginSession(sid, filename, proc)
            with self._sessions_lock:
                self.sessions[sid] = session
            threading.Thread(target=self._pump, args=(session,), daemon=True).start()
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
                        if not s.url and (m := URL_RE.search(clean)):
                            s.url = m.group(0).rstrip(".,;)")
        except (OSError, UnicodeError):
            pass
        finally:
            if s.proc.poll() is None:
                try:
                    s.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    s.proc.terminate()
                    try:
                        s.proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        s.proc.kill()
                        s.proc.wait()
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
        expired = time.monotonic() - s.started > LOGIN_TIMEOUT
        if expired:
            self._stop_login(s)
        done = s.finished_at is not None
        status = "done" if done else ("expired" if expired else "waiting")
        show_output = include_output and not done and not s.stopping
        return {
            "sessionId": s.sid, "file": s.filename, "status": status,
            "checkinOnly": is_checkin_only(s.filename),
            "loginUrl": s.url if show_output else "", "output": "\n".join(s.output) if show_output else "",
            "credentialCreated": (ROOT / s.filename).exists(),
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

    def remove_account(self, filename: str) -> None:
        if not FILE_RE.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            src = ROOT / filename
            if not src.is_file():
                raise ValueError("凭据文件不存在")
            disabled = ROOT / ".disabled"
            disabled.mkdir(mode=0o700, exist_ok=True)
            os.replace(src, disabled / filename)

    def set_account_pool(self, filename: str, *, checkin_only: bool) -> None:
        if not FILE_RE.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            if not (ROOT / filename).is_file():
                raise ValueError("凭据文件不存在")
            with self._sessions_lock:
                if any(s.filename == filename and s.finished_at is None for s in self.sessions.values()):
                    raise ValueError("请等待扫码登录完成后再移动账号")
            marker = checkin_only_marker(filename)
            if checkin_only:
                atomic(marker, b"checkin-only\n")
            else:
                marker.unlink(missing_ok=True)

    # ---------- check-in ----------
    def auto_checkin_enabled(self) -> bool:
        try:
            (WEB_DATA / AUTO_DISABLED_FILE).lstat()
        except FileNotFoundError:
            return True
        except OSError:
            pass
        return False

    def set_auto_checkin(self, enabled: bool) -> bool:
        flag = WEB_DATA / AUTO_DISABLED_FILE
        if enabled:
            flag.unlink(missing_ok=True)
        else:
            atomic(flag, b"disabled\n")
        return self.auto_checkin_enabled()

    def account_auto_checkin_enabled(self, filename: str, *, default: bool) -> bool:
        if not FILE_RE.fullmatch(filename):
            return default
        try:
            return private_read(ROOT / (filename + ACCOUNT_AUTO_CHECKIN_SUFFIX)) == "enabled\n"
        except FileNotFoundError:
            return default
        except (OSError, ValueError):
            return False

    def set_account_auto_checkin(self, filename: str, enabled: bool) -> bool:
        if not FILE_RE.fullmatch(filename):
            raise ValueError("凭据文件名无效")
        with self._login_lock:
            if not (ROOT / filename).is_file():
                raise ValueError("凭据文件不存在")
            value = b"enabled\n" if enabled else b"disabled\n"
            atomic(ROOT / (filename + ACCOUNT_AUTO_CHECKIN_SUFFIX), value)
        return enabled

    def manual_checkin(self, name: str) -> str:
        if not FILE_RE.fullmatch(name):
            raise ValueError("凭据文件名无效")
        if is_checkin_only(name):
            raise ValueError("代签到账号仅参与自动签到")
        with lock(ROOT):
            return request_manual_checkin(WEB_DATA / "manual-checkin.sock", name)

    def checkin_all(self, only: list[str] | None = None) -> dict[str, str]:
        if only is not None and not all(FILE_RE.fullmatch(name) for name in only):
            raise ValueError("凭据文件名无效")
        with lock(ROOT):
            try:
                rows = snapshot(ROOT)
            except OSError as exc:
                raise ValueError("网关状态暂不可用，请稍后刷新") from exc
            if not self.gateway.alive() or not (WEB_DATA / "manual-checkin.sock").is_socket():
                raise ValueError("网关手动签到接口未启动")
            today = day()
            chosen = set(only) if only is not None else rows.keys()
            results = {}
            for name in sorted(chosen):
                state = rows.get(name, {}).get("checkin") or {}
                if (not FILE_RE.fullmatch(name) or is_checkin_only(name)
                        or state.get("date") != today or state.get("manualReady") is not True):
                    continue
                if day() != today:
                    results[name] = "已跨日，未尝试"
                    continue
                try:
                    results[name] = request_manual_checkin(WEB_DATA / "manual-checkin.sock", name)
                except ValueError as exc:
                    results[name] = str(exc)
            return results

    # ---------- model catalog (future models are picked up automatically) ----------
    def _fetch_catalog(self) -> list[dict]:
        try:
            key = self.api_key()
            if not key:
                return []
            req = urllib.request.Request(
                f"http://127.0.0.1:{GW_PORT}/v1/models",
                headers={"Authorization": "Bearer " + key},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                doc = json.load(resp)
        except (OSError, ValueError, TypeError):
            return []
        data = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(data, list):
            return []
        rows = []
        for item in data:
            mid = item.get("id") if isinstance(item, dict) else None
            if not isinstance(mid, str) or not mid:
                continue
            sites = item.get("capabilities_by_site")
            cn = sites.get("cn") if isinstance(sites, dict) else None
            caps = cn if isinstance(cn, dict) else {}
            row: dict[str, object] = {"id": mid}
            for field in ("context_length", "max_output_tokens"):
                value = caps.get(field, item.get(field, item.get("default_" + field)))
                if type(value) is int and value > 0:
                    row[field] = value
            rows.append(row)
        return rows

    def model_catalog(self) -> list[dict]:
        with self._catalog_lock:
            if self._catalog_fetching or time.monotonic() < self._catalog_refresh_at:
                return self._catalog
            self._catalog_fetching = True
        rows = []
        try:
            rows = self._fetch_catalog()
        finally:
            with self._catalog_lock:
                if rows:
                    self._catalog = rows
                self._catalog_refresh_at = time.monotonic() + (300 if rows else 30)
                self._catalog_fetching = False
                cached = self._catalog
        return cached

    # ---------- Hermes wiring ----------
    def hermes(self) -> dict:
        key = ""
        try:
            cfg = json.loads(private_read(ROOT / "config.json"))
            key = str((cfg.get("gateway") or {}).get("apiKey") or "")
        except (OSError, ValueError):
            pass
        entry: dict[str, object] = {
            "name": "WorkBuddy Gateway",
            "base_url": f"http://{HOST_BIND_IP}:{HOST_GW_PORT}/v1",
            "default_model": "hy3",
            "transport": "chat_completions",
            "key_env": "WORKBUDDY_GATEWAY_API_KEY",
        }
        models = self.model_catalog()
        if models:
            entry["models"] = models
        return {
            "endpoint": entry["base_url"],
            "model": entry["default_model"],
            "keyMasked": mask(key),
            "hasKey": bool(key),
            "providerEntry": entry,
            "configCommand": shlex.join(["hermes", "config", "set", "--force", "providers.workbuddy", json.dumps(entry)]),
            "refreshCommand": f"python3 scripts/refresh-hermes-models.py --gateway-host {HOST_BIND_IP} --gateway-port {HOST_GW_PORT}",
            "envVar": "WORKBUDDY_GATEWAY_API_KEY",
        }

    def api_key(self) -> str:
        cfg = json.loads(private_read(ROOT / "config.json"))
        return str((cfg.get("gateway") or {}).get("apiKey") or "")
