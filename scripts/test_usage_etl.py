import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ETL = Path(__file__).resolve().parent / "usage_etl" / "etl_behavior_ledger.py"


class UsageETLTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="usage # ")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.now = int(datetime.now(timezone.utc).timestamp())
        self.stats = self.root / "stats.json"
        self.snapshot = self.root / "usage_snapshot.json"
        self.ledger = self.root / "ledger.db"

    def run_etl(self, source="", html=None, hermes=None):
        env = {**os.environ, "CC_SWITCH_DB": str(source), "GW_STATS": str(self.stats),
               "BEHAVIOR_LEDGER_DB": str(self.ledger), "WB_USAGE_SNAPSHOT": str(self.snapshot),
               "HERMES_USAGE_DIR": str(hermes if hermes is not None else self.root / "hermes-absent")}
        if html:
            env["WB_USAGE_HTML"] = str(html)
        return subprocess.run(
            [sys.executable, str(ETL)], check=False, capture_output=True, text=True, env=env,
        )

    def write_hermes(self, rows, messages=()):
        """构造 Hermes profile 账本夹具（文件夹名 <profile>.db，与容器挂载一致）。"""
        folder = self.root / "hermes"
        folder.mkdir(exist_ok=True)
        path = folder / "vibe-coding.db"
        for stale in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
            if stale.exists():
                stale.unlink()
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS session_model_usage (
                session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT,
                billing_mode TEXT, task TEXT, api_call_count INTEGER, input_tokens INTEGER,
                output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                first_seen REAL, last_seen REAL)""")
            db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, timestamp REAL)")
            db.executemany("INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            db.executemany("INSERT INTO messages(session_id, timestamp) VALUES (?,?)", messages)
        return folder

    def write_stats(self, *rows):
        self.stats.write_text(json.dumps({"requests": rows}), encoding="utf-8")

    def test_gateway_only_is_idempotent_and_keeps_both_simultaneous_requests(self):
        row = {"account": "fixture-account", "at": self.now * 1000, "model": "auto",
               "resolvedModel": "fixture-model", "credit": 2.5}
        self.write_stats(row, row)
        first = self.run_etl()
        self.assertEqual(first.returncode, 0, first.stderr)
        summary = json.loads(first.stdout)
        self.assertEqual((summary["gateway_new_rows"], summary["last_7d"]["requests"]), (2, 2))
        self.assertEqual(json.loads(self.run_etl().stdout)["gateway_new_rows"], 0)
        payload = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual(payload["kpi"]["gateway_requests"], 2)
        self.assertEqual(payload["kpi"]["codex_requests"], 0)
        self.assertEqual(payload["kpi"]["models"], [
            {"model": "fixture-model", "chain": "gateway", "req": 2, "cost": 5.0},
        ])

    def test_empty_install_can_refresh_without_optional_sources(self):
        proc = self.run_etl()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual((payload["kpi"]["requests"], payload["days"]), (0, []))

    def test_dashboard_html_is_opt_in_and_survives_failures(self):
        dashboard = self.root / "usage_dashboard.html"
        self.run_etl()  # 未设置 WB_USAGE_HTML（宿主夜间 ETL）：不写看板
        self.assertFalse(dashboard.exists())
        dashboard.write_text("previous dashboard", encoding="utf-8")
        self.stats.write_text("{broken data", encoding="utf-8")
        self.assertNotEqual(self.run_etl(html=dashboard).returncode, 0)
        self.assertEqual(dashboard.read_text(encoding="utf-8"), "previous dashboard")
        self.write_stats({"account": "fixture-account", "at": self.now * 1000,
                          "model": "auto", "resolvedModel": "fixture-model", "credit": 1})
        self.assertEqual(self.run_etl(html=dashboard).returncode, 0)
        page = dashboard.read_text(encoding="utf-8")
        self.assertIn("<html", page[:200].lower())
        self.assertNotIn("__DATA__", page)
        self.assertIn("fixture-model", page)

    def test_broken_configured_source_preserves_last_snapshot(self):
        self.snapshot.write_text("previous snapshot", encoding="utf-8")
        self.stats.write_text("{broken data", encoding="utf-8")
        self.assertNotEqual(self.run_etl().returncode, 0)
        self.assertEqual(self.snapshot.read_text(encoding="utf-8"), "previous snapshot")

    def test_v2_ledger_migrates_without_losing_historical_model_data(self):
        with sqlite3.connect(self.ledger) as db:
            self.addCleanup(db.close)
            db.execute("""CREATE TABLE requests (
                request_id TEXT, created_ts INTEGER, model TEXT, input_tokens INTEGER,
                output_tokens INTEGER, cache_read_tokens INTEGER, total_cost_usd REAL,
                latency_ms INTEGER, first_token_ms INTEGER, status_code INTEGER, error_message TEXT,
                session_id TEXT, chain TEXT, cost_credit REAL, PRIMARY KEY (request_id, created_ts))""")
            db.execute("""INSERT INTO requests
                (request_id, created_ts, model, chain, cost_credit) VALUES ('old', ?, ?, 'gateway', 3.5)""",
                       (self.now, "{'id': 'old-model'}"))
        run = self.run_etl()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(self.snapshot.read_text())["kpi"]["models"],
                         [{"model": "old-model", "chain": "gateway", "req": 1, "cost": 3.5}])
        self.assertEqual(db.execute("SELECT resolved_model FROM requests").fetchone(), (None,))

    def test_codex_wal_source_is_read_only_and_counts_actual_insertions(self):
        path = self.root / "CC Switch #?.db"
        with sqlite3.connect(path) as src:
            self.addCleanup(src.close)
            src.execute("PRAGMA journal_mode=WAL")
            src.execute("""CREATE TABLE proxy_request_logs (
                request_id, created_at, model, input_tokens, output_tokens, cache_read_tokens,
                total_cost_usd, latency_ms, first_token_ms, status_code, error_message, session_id)""")
            src.execute("INSERT INTO proxy_request_logs VALUES (?, ?, ?, NULL, 4, NULL, 0.001, 10, 1, 200, NULL, NULL)",
                        ("a", self.now, "codex-fixture"))
            src.commit()
            first = self.run_etl(path)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(json.loads(first.stdout)["new_rows"], 1)
            self.assertEqual(json.loads(self.run_etl(path).stdout)["new_rows"], 0)
            self.assertEqual(src.execute("SELECT COUNT(*) FROM proxy_request_logs").fetchone()[0], 1)
            previous = self.snapshot.read_bytes()
            src.execute("INSERT INTO proxy_request_logs SELECT 'b', created_at, model, input_tokens, "
                        "output_tokens, cache_read_tokens, total_cost_usd, latency_ms, first_token_ms, "
                        "status_code, error_message, session_id FROM proxy_request_logs")
            src.commit()
            self.write_stats(
                {"account": "fixture", "at": self.now * 1000, "model": "fixture-model"},
                {"account": "missing-timestamp"},
            )
            self.assertNotEqual(self.run_etl(path).returncode, 0)
            self.assertEqual(self.snapshot.read_bytes(), previous)
            with sqlite3.connect(self.ledger) as ledger:
                self.assertEqual(ledger.execute("SELECT chain, COUNT(*) FROM requests GROUP BY chain").fetchall(),
                                 [("codex", 2)])
        self.assertEqual(json.loads(self.snapshot.read_text())["kpi"]["codex_requests"], 1)


    def test_dashboard_html_omits_model_cost_card_and_defaults_to_all_sources(self):
        dashboard = self.root / "usage_dashboard.html"
        self.write_stats({"account": "fixture-account", "at": self.now * 1000,
                          "model": "auto", "resolvedModel": "fixture-model", "credit": 1})
        proc = self.run_etl(html=dashboard)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        page = dashboard.read_text(encoding="utf-8")
        for token in ("每日成本按模型构成", 'id="chModel"', 'id="pieWrap"', 'id="modelSub"'):
            self.assertNotIn(token, page)
        for token in ('<option value="all" selected>全部来源</option>', 'id="tk-source-note"',
                      'id="chHour"', 'id="meta"'):
            self.assertIn(token, page)

    def test_dashboard_html_renders_hour_and_heat_charts_from_token_panel(self):
        dashboard = self.root / "usage_dashboard.html"
        row = self.hermes_row("2026-12-10", 9)
        folder = self.write_hermes([row], [("s1", row[12])])
        self.write_stats({"account": "fixture-account", "at": self.now * 1000,
                          "model": "auto", "resolvedModel": "fixture-model", "credit": 1})
        proc = self.run_etl(html=dashboard, hermes=folder)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        page = dashboard.read_text(encoding="utf-8")
        start = page.index('<div class="card"><h3 id="hourTitle">')
        end = page.index('<div class="card"><h3>旧口径缓存指标')
        cards = page[start:end]
        for token in ("$", "USD", "credits", "点数", "美元", "点"):
            self.assertNotIn(token, cards)
        for token in ("每小时请求次数（按模型堆叠）", "每小时已验证 Token（按模型堆叠）",
                      "星期 × 小时 日均 Token 热力图", 'id="chHour"', 'id="chHourG"', 'id="chHeat"'):
            self.assertIn(token, cards)
        self.assertIn("window.TK.renderLegacy", page)
        self.assertIn("function renderAll() { renderLegacyToken();", page)
        self.assertNotIn("function renderHour()", page)
        self.assertNotIn("function renderHeat()", page)

    # --- R5-01: Hermes ChatGPT/Codex 直连用量 -> external_token_usage -------
    @staticmethod
    def hermes_row(day, hour, model="gpt-6-sol", calls=3, inp=1000, out=200, cache_read=5000,
                   cache_write=0, session="s1"):
        start = datetime(*[int(p) for p in day.split("-")], hour,
                         tzinfo=timezone(timedelta(hours=8))).timestamp()
        return (session, model, "chatgpt", "https://chatgpt.com/backend-api/codex", "", "",
                calls, inp, out, cache_read, cache_write, start - 3600, start + 1800)

    def test_hermes_codex_rows_land_in_external_table_and_snapshot(self):
        folder = self.write_hermes([self.hermes_row("2026-12-10", 9)], [("s1", self.hermes_row("2026-12-10", 9)[12])])
        proc = self.run_etl(hermes=folder)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["hermes_codex_rows"], 1)
        self.assertEqual(summary["hermes_codex_total"], 6200)
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute(
                "SELECT source, day, hour, chain, model, requests, total FROM external_token_usage").fetchall(),
                [("hermes-codex", "2026-12-10", 9, "codex", "gpt-6-sol", 3, 6200)])
        payload = json.loads(self.snapshot.read_text(encoding="utf-8"))
        rows = [r for r in payload["token_usage"]["rows"] if r["model"] == "gpt-6-sol"]
        self.assertEqual([(r["day"], r["hour"], r["model_kind"], r["total"]) for r in rows],
                         [("2026-12-10", 9, "source_model", 6200)])
        # 外层 kpi 仍只统计 requests 表（不因外部来源而改写成本/请求口径）
        self.assertEqual(payload["kpi"]["requests"], 0)

    def test_external_import_is_idempotent_and_rebuilt_each_run(self):
        folder = self.write_hermes([self.hermes_row("2026-12-10", 9)], [("s1", self.hermes_row("2026-12-10", 9)[12])])
        self.assertEqual(json.loads(self.run_etl(hermes=folder).stdout)["hermes_codex_rows"], 1)
        self.assertEqual(json.loads(self.run_etl(hermes=folder).stdout)["hermes_codex_rows"], 1)
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM external_token_usage").fetchone()[0], 1)
        self.write_hermes([], [])
        self.assertEqual(json.loads(self.run_etl(hermes=folder).stdout)["hermes_codex_rows"], 0)
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM external_token_usage").fetchone()[0], 0)

    def test_external_import_skips_days_cc_switch_already_covers(self):
        source = self.root / "cc-switch.db"
        covered = int(datetime(2026, 11, 28, 12, tzinfo=timezone.utc).timestamp())
        with sqlite3.connect(source) as db:
            db.execute("""CREATE TABLE proxy_request_logs (request_id, created_at, model, input_tokens,
                output_tokens, cache_read_tokens, total_cost_usd, latency_ms, first_token_ms,
                status_code, error_message, session_id)""")
            db.execute("INSERT INTO proxy_request_logs VALUES ('x', ?, 'codex', 1, 1, 0, 0, 1, 1, 200, NULL, NULL)",
                       (covered,))
        folder = self.write_hermes(
            [self.hermes_row("2026-11-28", 12, session="old"),
             self.hermes_row("2026-12-10", 9, session="new")],
            [("old", covered), ("new", self.hermes_row("2026-12-10", 9)[12])])
        summary = json.loads(self.run_etl(source, hermes=folder).stdout)
        self.assertEqual((summary["hermes_codex_rows"], summary["hermes_codex_total"]), (1, 6200))
        with sqlite3.connect(self.ledger) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT day FROM external_token_usage")], ["2026-12-10"])

    def test_missing_or_broken_hermes_directory_reports_zero_without_failing(self):
        broken = self.root / "broken-hermes"
        broken.mkdir()
        (broken / "state.db").write_bytes(b"not a database")
        summary = json.loads(self.run_etl(hermes=broken).stdout)
        self.assertEqual((summary["hermes_codex_rows"], summary["hermes_codex_total"]), (0, 0))
        empty = self.root / "no-such-hermes"
        self.assertEqual(json.loads(self.run_etl(hermes=empty).stdout)["hermes_codex_rows"], 0)


if __name__ == "__main__":
    unittest.main()
