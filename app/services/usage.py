"""用量快照服务：读取、刷新并原子发布控制台用量快照。

从 controller.py 提取（S2-01 首个服务拆分）。Controller 保留既有公开入口并
委托到这里；HTTP/会话/HTML 路由仍属 console 层。文件路径在构造期捕获，
因为测试会在构造 Controller 前替换控制器模块的 ROOT/WEB_DATA 常量。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from collections.abc import Callable
from pathlib import Path

# app/services/usage.py -> 仓库根，与原 controller.py 的 parents[1] 同指一处
_REPO_ROOT = Path(__file__).resolve().parents[2]


class UsageService:
    """持有用量快照全部状态：读取路径、刷新锁、ETL 调用与发布校验。"""

    def __init__(self, root: Path, web_data: Path, private_read: Callable[[Path], str]) -> None:
        self.root = root
        self.web_data = web_data
        self._private_read = private_read
        snapshot_override = os.environ.get("WB_USAGE_SNAPSHOT")
        self.snapshot_path = Path(snapshot_override) if snapshot_override else web_data / "usage_console_snapshot.json"
        # The host ETL can still update its legacy report, but never owns the console snapshot.
        self.read_paths = (self.snapshot_path,) if snapshot_override else (
            self.snapshot_path, web_data / "usage_snapshot.json",
        )
        self.dashboard_path = web_data / "usage_dashboard.html"
        self._lock = threading.Lock()

    def _payload(self, path: Path) -> dict:
        data = json.loads(self._private_read(path))
        if not isinstance(data, dict) or not isinstance(data.get("kpi"), dict) or not isinstance(data.get("days"), list):
            raise ValueError("用量快照格式不正确")
        if type(data["kpi"].get("requests", 0)) is not int:
            raise ValueError("用量快照缺少有效的请求数")
        return data

    def snapshot(self) -> dict:
        """Read the last successful snapshot without triggering imports."""
        for path in self.read_paths:
            try:
                return {"available": True, "payload": self._payload(path)}
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                return {"available": False, "hint": "暂时无法读取用量数据。请联系管理员重新刷新。"}
        return {"available": False, "hint": "尚未生成用量数据。管理员可点击「刷新数据」，统计已记录的网关请求。"}

    def recent_gateway_requests(self) -> dict:
        """Read recorded text requests; this is history, not the media growth-task queue."""
        ledger = Path(os.environ.get("WB_LEDGER_DB", self.web_data / "usage_ledger.db"))
        if not ledger.is_file():
            return {"available": False, "hint": "尚无文本请求账本，请先在用量复盘刷新数据。", "items": []}
        try:
            with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("""SELECT created_ts, model, resolved_model, status_code, latency_ms
                    FROM requests WHERE chain = 'gateway' ORDER BY created_ts DESC LIMIT 50""").fetchall()
        except (OSError, sqlite3.Error):
            return {"available": False, "hint": "文本请求账本暂时无法读取。", "items": []}
        return {"available": True, "hint": "数据来自上次用量刷新；仅显示最近 50 条网关请求，不包含提示词。",
                "items": [{"time": row[0], "model": row[2] or row[1], "status": row[3],
                           "latencyMs": row[4]} for row in rows]}

    @staticmethod
    def _keeps_history(previous: dict, current: dict) -> bool:
        # A matching total can hide a lost day or an entire data source.
        def reduced(before, after):
            return type(before) is int and before > 0 and (type(after) is not int or after < before)

        for key in ("requests", "codex_requests", "gateway_requests"):
            if reduced(previous["kpi"].get(key), current["kpi"].get(key)):
                return False
        per_day = {day["day"]: day.get("req") for day in current["days"]}
        return not any(reduced(day.get("req"), per_day.get(day.get("day"))) for day in previous["days"]
                       if isinstance(day, dict))

    def refresh(self) -> dict:
        """Increment the local ledger, then publish a validated snapshot atomically."""
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "error": "已有一次刷新正在进行，请稍候再试。"}
        try:
            default_etl = _REPO_ROOT / "scripts/usage_etl/etl_behavior_ledger.py"
            etl = Path(os.environ.get("WB_ETL_SCRIPT", default_etl))
            ledger = Path(os.environ.get("WB_LEDGER_DB", self.web_data / "usage_ledger.db"))
            cc_export = self.web_data / "cc-switch-export.db"
            previous = self.snapshot().get("payload")
            if previous and previous["kpi"].get("requests", 0) and not ledger.is_file():
                return {"ok": False, "error": "已保留旧用量历史。请先按部署文档迁移原账本，再刷新。"}
            with tempfile.TemporaryDirectory(prefix=".usage-", dir=self.snapshot_path.parent) as work:
                candidate = Path(work) / self.snapshot_path.name
                # 看板 HTML 与快照同批生成：先落临时目录，校验通过后一起替换发布，
                # 校验失败（如历史守卫拦截）时不会留下与快照不一致的半新看板。
                candidate_html = Path(work) / "usage_dashboard.html"
                env = {**os.environ,
                       "BEHAVIOR_LEDGER_DB": str(ledger),
                       "CC_SWITCH_DB": os.environ.get("CC_SWITCH_DB", str(cc_export) if cc_export.is_file() else ""),
                       "GW_STATS": os.environ.get("GW_STATS", str(self.root / "stats.json")),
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
                payload = self._payload(candidate)
                count = payload["kpi"].get("requests")
                if count is None or count != summary.get("total_requests"):
                    raise ValueError("用量快照与刷新结果不一致")
                if previous and not self._keeps_history(previous, payload):
                    return {"ok": False, "error": "新账本缺少已有历史，已保留上次数据。请检查迁移的账本。"}
                os.replace(candidate, self.snapshot_path)
                if candidate_html.is_file():
                    os.replace(candidate_html, self.dashboard_path)
                summary["snapshot_path"] = str(self.snapshot_path)
                summary["dashboard_path"] = str(self.dashboard_path)  # ETL 只知临时路径，这里报最终位置
                return {"ok": True, "summary": summary, "snapshot": {"available": True, "payload": payload}}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "用量刷新超时，请稍后重试。"}
        except (OSError, ValueError) as exc:
            print(f"[usage] {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return {"ok": False, "error": "用量刷新失败。请检查网关统计、可选数据源和数据目录权限。"}
        finally:
            self._lock.release()
