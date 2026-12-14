#!/usr/bin/env python3
"""Hermes ChatGPT/Codex 直连用量只读归集（R5-01）。

每个 Hermes profile 的 ``state.db`` 中，``session_model_usage`` 按
“session × model × task” 聚合，本身没有逐请求时间。本模块：

1. 只挑选 ``billing_base_url LIKE 'https://chatgpt.com/backend-api/codex%'``、
   模型非空且 Token 总量 > 0 的行；
2. 记帐日取该行 ``last_seen`` 所在的 UTC+8 自然日（结算日，不跨日切分）；
3. 日内按该天 ``[00:00, last_seen]`` 的 ``messages`` 时间戳统计消息数作为活动
   权重，按小时用最大余数法分摊 api_call_count / input / output / cache_read /
   cache_write，各指标合计与源行严格一致（总量守恒）；
4. 无消息记录的 session/model 行整行回退到 ``last_seen`` 的 day/hour。

只读取聚合 Token 与时间戳：不 SELECT 消息正文、不碰 auth.json/.env，源库以
``mode=ro`` 打开，绝不写入。目录不存在、库被占用、表缺失时安静返回空结果，
不影响 CC Switch / 网关等其它来源。

返回值（按 day、hour、model 升序）::

    {"source": "hermes-codex", "day": "2026-12-10", "hour": 9, "chain": "codex",
     "model": "gpt-6-sol", "requests": 42, "input": 337956, "output": 35463,
     "cache_read": 1855617, "cache_write": 0, "total": 2229036}

``total`` = input + output + cache_read + cache_write，与账本其它行
（“总 Token = 归一化输入 + 输出”，输入含缓存）保持同一不变量。
"""
import datetime
import os
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter
from contextlib import closing
from pathlib import Path

SOURCE = "hermes-codex"
CHAIN = "codex"
DEFAULT_DIR = "/hermes-usage"
CODEX_URL_LIKE = "https://chatgpt.com/backend-api/codex%"
BJ_OFFSET = 8 * 3600          # UTC+8，与账本 TZ "'unixepoch','+8 hours'" 一致
DAY = 86400
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write")


def usage_dir(value=None):
    """归集目录：显式参数 > HERMES_USAGE_DIR > /hermes-usage。"""
    return Path(value if value is not None else os.environ.get("HERMES_USAGE_DIR") or DEFAULT_DIR).expanduser()


def db_files(directory):
    """待扫描的库文件：目录内 *.db，加一层 profile 子目录的 state.db（宿主直跑用）。

    容器内是扁平挂载 /hermes-usage/<profile>.db；宿主机直接指向
    ~/.hermes/profiles 时是 <profile>/state.db。排序保证结果确定；
    目录缺失/不可读时返回空列表。
    """
    try:
        root = Path(directory).expanduser()
        if not root.is_dir():
            return []
        found = {p for p in root.glob("*.db") if p.is_file()}
        found |= {p for p in root.glob("*/state.db") if p.is_file()}
        return sorted(found)
    except OSError:
        return []


def _open_ro(path):
    """只读打开；WAL 库在只读挂载下退化时回退 immutable，仍失败则抛错由调用方跳过。"""
    uri = Path(path).resolve().as_uri()
    last = None
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        conn = None
        try:
            conn = sqlite3.connect(uri + suffix, uri=True)
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except sqlite3.Error as exc:  # 锁定 / 只读 shm 不可用 / 非 SQLite 文件
            last = exc
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    raise last if last is not None else sqlite3.DatabaseError(f"无法只读打开 {path}")


def _has_table(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def hour_key(ts):
    """epoch 秒 → (UTC+8 的 YYYY-MM-DD, 0-23)。"""
    hours = int((float(ts) + BJ_OFFSET) // 3600)
    moment = datetime.datetime.fromtimestamp(hours * 3600, datetime.timezone.utc)
    return moment.date().isoformat(), moment.hour


def apportion(value, buckets):
    """最大余数法：把 value 按 buckets=[(key, weight)] 分摊，合计与 value 严格相等。"""
    value = int(value or 0)
    buckets = list(buckets)
    total = sum(w for _, w in buckets)
    if not buckets or total <= 0:
        return {}
    if value <= 0:
        return {key: 0 for key, _ in buckets}
    if len(buckets) == 1:
        return {buckets[0][0]: value}
    raw = [(key, value * weight / total) for key, weight in buckets]
    out = {key: int(share) for key, share in raw}
    remaining = value - sum(out.values())
    # 余数大的先补；余数相同按 key 升序，保证同样输入得到同样输出。
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i][1] - int(raw[i][1])), raw[i][0]))
    for index in order[:max(0, remaining)]:
        out[raw[index][0]] += 1
    return out


def _messages_by_session(db):
    """codex 计费会话的全部消息时间戳（只取时间列，不读正文）。"""
    found = {}
    for session_id, ts in db.execute(
        """SELECT session_id, timestamp FROM messages WHERE session_id IN (
               SELECT session_id FROM session_model_usage WHERE billing_base_url LIKE ?)""",
        (CODEX_URL_LIKE,),
    ):
        if ts is None:
            continue
        found.setdefault(session_id, []).append(float(ts))
    for stamps in found.values():
        stamps.sort()
    return found


def _day_start(ts):
    """epoch 秒 → 所在 UTC+8 自然日 00:00 的 epoch 秒。"""
    return (int((float(ts) + BJ_OFFSET) // DAY)) * DAY - BJ_OFFSET


def _buckets(timestamps, first_seen, last_seen):
    """行内活动分布：[(day,hour) 权重]，日归属 = last_seen 所在日。

    源行是“session × model × task”的累计值，没有逐请求时间。记帐日取该行
    ``last_seen``（结算日）：一行只在它最后一次被写入的那天入账，不跨日切分
    ——跨日切分会把长会话的用量摊回开始日（实测把 12-10 的 11.07M 摊成
    2.55M），与运营口径不符。日内小时粒度用当天 ``[当日 00:00, last_seen]``
    的消息时间戳做活动权重，无消息则回退到 last_seen 的小时。
    """
    anchor = last_seen if last_seen is not None else first_seen
    if anchor is None:
        return []
    day, hour = hour_key(anchor)
    if timestamps:
        lo = bisect_left(timestamps, _day_start(anchor))
        hi = bisect_right(timestamps, float(anchor))
        counts = Counter(hour_key(ts) for ts in timestamps[lo:hi])
        if counts:
            return sorted(counts.items())
    return [((day, hour), 1)]


def _profile_rows(path, seen):
    """单个 profile 库 → 未分摊的源行；重复会话（根库/profile 库并存）只取一次。"""
    with closing(_open_ro(path)) as db:
        if not _has_table(db, "session_model_usage"):
            return []
        usage = db.execute(
            """SELECT session_id, model, billing_base_url, task, api_call_count,
                      input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                      first_seen, last_seen
               FROM session_model_usage
               WHERE billing_base_url LIKE ? AND trim(model) <> ''
                 AND (input_tokens + output_tokens + cache_read_tokens + cache_write_tokens) > 0
               ORDER BY last_seen, session_id, model, task""",
            (CODEX_URL_LIKE,),
        ).fetchall()
        activity = _messages_by_session(db) if _has_table(db, "messages") else {}

    rows = []
    for (session_id, model, url, task, calls, inp, out, cache_read, cache_write,
         first_seen, last_seen) in usage:
        key = (session_id, model, url, task, calls, inp, out, cache_read, cache_write,
               first_seen, last_seen)
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "model": model.strip(),
            "requests": int(calls or 0),
            "input": int(inp or 0),
            "output": int(out or 0),
            "cache_read": int(cache_read or 0),
            "cache_write": int(cache_write or 0),
            "buckets": _buckets(activity.get(session_id), first_seen, last_seen),
        })
    return rows


def aggregate(rows, cutoff_day=None):
    """分摊 + 聚合；cutoff_day 为 'YYYY-MM-DD' 时只保留严格更晚的日期。"""
    merged = {}
    for row in rows:
        buckets = row["buckets"]
        if not buckets:
            continue
        splits = {name: apportion(row[name], buckets) for name in ("requests",) + TOKEN_FIELDS}
        for (day, hour), _weight in buckets:
            if cutoff_day and day <= cutoff_day:
                continue
            cell = merged.setdefault((day, hour, row["model"]), {
                "source": SOURCE, "day": day, "hour": hour, "chain": CHAIN,
                "model": row["model"], "requests": 0, "input": 0, "output": 0,
                "cache_read": 0, "cache_write": 0, "total": 0,
            })
            for name in ("requests",) + TOKEN_FIELDS:
                cell[name] += splits[name].get((day, hour), 0)
            cell["total"] += sum(splits[name].get((day, hour), 0) for name in TOKEN_FIELDS)
    return [merged[key] for key in sorted(merged)]


def collect(directory=None, cutoff_day=None):
    """归集目录下全部 Hermes 库；任何单库错误（锁库/损坏/无表）只跳过该库。"""
    rows, seen = [], set()
    for path in db_files(usage_dir() if directory is None else directory):
        try:
            rows.extend(_profile_rows(path, seen))
        except (sqlite3.Error, OSError, ValueError, TypeError):
            continue
    return aggregate(rows, cutoff_day)


def total_tokens(rows):
    return sum(int(row.get("total") or 0) for row in rows or [])
