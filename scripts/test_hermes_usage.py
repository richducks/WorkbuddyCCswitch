"""R5-01：Hermes ChatGPT/Codex 直连用量归集的单元测试。

覆盖验收要求的四类证据：总量守恒、无消息回退 last_seen、cutoff 去重、
空目录/锁库/无表不崩溃；另外校验只读、去重与指标分摊比例。
"""
import datetime
import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "usage_etl"))
import hermes_usage as h

BJ = datetime.timezone(datetime.timedelta(hours=8))
CODEX = "https://chatgpt.com/backend-api/codex"
GATEWAY = "http://127.0.0.1:8317/v1/"
USAGE_DDL = """CREATE TABLE session_model_usage (
    session_id TEXT, model TEXT, billing_provider TEXT, billing_base_url TEXT,
    billing_mode TEXT, task TEXT, api_call_count INTEGER, input_tokens INTEGER,
    output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
    first_seen REAL, last_seen REAL)"""
MESSAGES_DDL = "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, timestamp REAL)"


def stamp(month, day, hour, minute=0):
    return datetime.datetime(2026, month, day, hour, minute, tzinfo=BJ).timestamp()


def usage_row(session_id, model="gpt-6-sol", url=CODEX, task="", calls=10,
              inp=1000, out=100, cache_read=5000, cache_write=7,
              first=stamp(12, 10, 9), last=stamp(12, 10, 11)):
    return (session_id, model, "chatgpt", url, "", task, calls, inp, out,
            cache_read, cache_write, first, last)


def build_db(path, usage=(), messages=(), with_usage=True, with_messages=True):
    db = sqlite3.connect(path)
    try:
        if with_usage:
            db.execute(USAGE_DDL)
            db.executemany("INSERT INTO session_model_usage VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", usage)
        if with_messages:
            db.execute(MESSAGES_DDL)
            db.executemany("INSERT INTO messages(session_id, timestamp) VALUES (?,?)", messages)
        db.commit()
    finally:
        db.close()
    return Path(path)


def tokens(rows, field):
    return sum(r[field] for r in rows)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class HermesUsageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="hermes usage ")
        self.addCleanup(work.cleanup)
        self.dir = Path(work.name)

    def collect(self, *args, **kwargs):
        return h.collect(self.dir, *args, **kwargs)

    # --- 总量守恒 -------------------------------------------------------
    def test_each_metric_is_conserved_when_split_across_hours(self):
        build_db(self.dir / "vibe-coding.db",
                 [usage_row("s1")],
                 [("s1", stamp(12, 10, 9, 5)), ("s1", stamp(12, 10, 9, 40)),
                  ("s1", stamp(12, 10, 10, 15)), ("s1", stamp(12, 10, 11, 0))])
        rows = self.collect()
        self.assertEqual([r["hour"] for r in rows], [9, 10, 11])
        for field, expected in (("requests", 10), ("input", 1000), ("output", 100),
                                ("cache_read", 5000), ("cache_write", 7), ("total", 6107)):
            self.assertEqual(tokens(rows, field), expected, field)
        for row in rows:
            self.assertEqual(row["total"], row["input"] + row["output"]
                             + row["cache_read"] + row["cache_write"])
            self.assertEqual((row["source"], row["chain"], row["model"]),
                             ("hermes-codex", "codex", "gpt-6-sol"))

    def test_apportion_uses_largest_remainder_and_is_deterministic(self):
        buckets = [(("2026-12-10", 9), 3), (("2026-12-10", 10), 1)]
        first = h.apportion(10, buckets)
        self.assertEqual(first, {("2026-12-10", 9): 8, ("2026-12-10", 10): 2})
        self.assertEqual(h.apportion(10, buckets), first)  # 同样输入同样输出
        self.assertEqual(h.apportion(0, buckets), {("2026-12-10", 9): 0, ("2026-12-10", 10): 0})
        self.assertEqual(h.apportion(5, []), {})

    def test_message_activity_decides_the_split(self):
        build_db(self.dir / "p.db", [usage_row("s1", calls=4, inp=400, out=0, cache_read=0, cache_write=0)],
                 [("s1", stamp(12, 10, 9, 1)), ("s1", stamp(12, 10, 9, 2)),
                  ("s1", stamp(12, 10, 9, 3)), ("s1", stamp(12, 10, 10, 1))])
        rows = self.collect()
        self.assertEqual({r["hour"]: r["input"] for r in rows}, {9: 300, 10: 100})

    # --- 无消息回退 -----------------------------------------------------
    def test_missing_messages_table_falls_back_to_last_seen(self):
        build_db(self.dir / "p.db", [usage_row("s1", last=stamp(12, 10, 14, 40))], with_messages=False)
        rows = self.collect()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["day"], rows[0]["hour"]), ("2026-12-10", 14))
        self.assertEqual(rows[0]["total"], 6107)

    def test_empty_messages_fall_back_to_last_seen(self):
        build_db(self.dir / "p.db", [usage_row("s1", last=stamp(11, 30, 8, 10))], [("other", stamp(12, 1, 1))])
        rows = self.collect()
        self.assertEqual([(r["day"], r["hour"]) for r in rows], [("2026-11-30", 8)])
        self.assertEqual(tokens(rows, "total"), 6107)

    def test_messages_after_last_seen_are_ignored(self):
        # 行在 10:00 结束；10:05 与 14:30 的消息属于之后的活动，不参与分摊。
        build_db(self.dir / "p.db", [usage_row("s1", last=stamp(12, 10, 10))],
                 [("s1", stamp(12, 10, 10, 5)), ("s1", stamp(12, 10, 14, 30))])
        rows = self.collect()
        self.assertEqual([r["hour"] for r in rows], [10])
        self.assertEqual(tokens(rows, "total"), 6107)

    def test_cross_day_session_is_booked_on_its_last_seen_day(self):
        # 长会话 12-09 15:00 → 12-10 09:30：累计行只在结算日（12-10）入账，
        # 不跨日切分；小时权重只用 12-10 当天到 last_seen 为止的消息。
        build_db(self.dir / "p.db",
                 [usage_row("s1", first=stamp(12, 9, 15), last=stamp(12, 10, 9, 30))],
                 [("s1", stamp(12, 9, 15, 30)), ("s1", stamp(12, 9, 16, 30)),
                  ("s1", stamp(12, 9, 17, 30)), ("s1", stamp(12, 10, 9, 10))])
        rows = self.collect()
        self.assertEqual([(r["day"], r["hour"]) for r in rows], [("2026-12-10", 9)])
        self.assertEqual(tokens(rows, "total"), 6107)

    # --- cutoff 去重 ----------------------------------------------------
    def test_cutoff_drops_cc_switch_overlapping_days(self):
        build_db(self.dir / "p.db",
                 [usage_row("cc-day", last=stamp(11, 28, 10)),
                  usage_row("after", last=stamp(12, 10, 10))],
                 [("cc-day", stamp(11, 28, 9, 30)), ("after", stamp(12, 10, 9, 30))])
        full = self.collect()
        self.assertEqual(sorted({r["day"] for r in full}), ["2026-11-28", "2026-12-10"])
        cut = self.collect(cutoff_day="2026-11-28")
        self.assertEqual([r["day"] for r in cut], ["2026-12-10"])
        self.assertLess(tokens(cut, "total"), tokens(full, "total"))

    def test_cutoff_is_strictly_greater(self):
        build_db(self.dir / "p.db", [usage_row("s1", first=stamp(12, 1, 9), last=stamp(12, 1, 9))], [])
        self.assertEqual(self.collect(cutoff_day="2026-12-01"), [])
        self.assertEqual(len(self.collect(cutoff_day="2026-11-30")), 1)

    # --- 不崩溃 ---------------------------------------------------------
    def test_missing_and_empty_directory_return_nothing(self):
        self.assertEqual(h.collect(self.dir / "absent"), [])
        self.assertEqual(self.collect(), [])

    def test_environment_variable_selects_the_directory(self):
        build_db(self.dir / "p.db", [usage_row("s1", last=stamp(12, 10, 9))], with_messages=False)
        old = h.DEFAULT_DIR
        try:
            h.DEFAULT_DIR = str(self.dir)
            self.assertEqual(len(h.collect()), 1)
        finally:
            h.DEFAULT_DIR = old

    def test_broken_locked_and_tableless_databases_are_skipped(self):
        build_db(self.dir / "good.db", [usage_row("s1", last=stamp(12, 10, 9))], with_messages=False)
        (self.dir / "garbage.db").write_bytes(b"not a sqlite database at all")
        build_db(self.dir / "no-usage.db", with_usage=False, with_messages=True)
        rows = self.collect()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["model"], "gpt-6-sol")

    def test_exclusive_lock_never_raises(self):
        path = build_db(self.dir / "p.db", [usage_row("s1", last=stamp(12, 10, 9))], with_messages=False)
        holder = sqlite3.connect(path, timeout=0.1)
        try:
            holder.execute("BEGIN EXCLUSIVE")
            rows = self.collect()  # 只读打开失败（或退化到 immutable）都不许抛异常
            self.assertIsInstance(rows, list)
            for row in rows:
                self.assertEqual(set(row), {"source", "day", "hour", "chain", "model", "requests",
                                            "input", "output", "cache_read", "cache_write", "total"})
        finally:
            holder.rollback()
            holder.close()
        self.assertEqual(len(self.collect()), 1)  # 锁释放后仍能正常归集

    # --- 只读 / 去重 / 过滤 ---------------------------------------------
    def test_source_database_is_never_modified(self):
        path = build_db(self.dir / "p.db", [usage_row("s1")], [("s1", stamp(12, 10, 9, 30))])
        before = digest(path)
        wal, shm = Path(f"{path}-wal"), Path(f"{path}-shm")
        had_wal, had_shm = wal.exists(), shm.exists()
        self.collect()
        self.assertEqual(digest(path), before)
        self.assertEqual(wal.exists(), had_wal)
        self.assertEqual(shm.exists(), had_shm)

    def test_same_session_in_two_ledgers_is_counted_once(self):
        row = usage_row("s1", last=stamp(12, 10, 9))
        build_db(self.dir / "root.db", [row], with_messages=False)
        build_db(self.dir / "vibe-coding.db", [row], with_messages=False)
        rows = self.collect()
        self.assertEqual(tokens(rows, "total"), 6107)

    def test_non_codex_empty_model_and_zero_token_rows_are_ignored(self):
        build_db(self.dir / "p.db", [
            usage_row("gateway", url=GATEWAY, last=stamp(12, 10, 9)),
            usage_row("blank", model="   ", last=stamp(12, 10, 9)),
            usage_row("zero", inp=0, out=0, cache_read=0, cache_write=0, last=stamp(12, 10, 9)),
            usage_row("keep", last=stamp(12, 10, 9)),
        ], with_messages=False)
        rows = self.collect()
        self.assertEqual([r["model"] for r in rows], ["gpt-6-sol"])

    def test_profile_subdirectory_layout_is_scanned(self):
        nested = self.dir / "vibe-coding"
        nested.mkdir()
        build_db(nested / "state.db", [usage_row("s1", last=stamp(12, 10, 9))], with_messages=False)
        (nested / "projects.db").write_bytes(b"unrelated")
        self.assertEqual(len(self.collect()), 1)

    def test_multi_profile_rows_are_merged_per_day_hour_model(self):
        build_db(self.dir / "a.db", [usage_row("a", last=stamp(12, 10, 9))], with_messages=False)
        build_db(self.dir / "b.db", [usage_row("b", calls=2, inp=20, out=2, cache_read=0, cache_write=0,
                                              last=stamp(12, 10, 9))], with_messages=False)
        rows = self.collect()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["requests"], rows[0]["input"]), (12, 1020))
        self.assertEqual(rows[0]["total"], 6107 + 22)


if __name__ == "__main__":
    unittest.main()
