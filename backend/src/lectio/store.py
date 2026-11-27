"""本机状态库（SQLite）：只放**没有文件可放**的东西。

    .state/agent.db
    ├── llm_calls   每次模型调用一行（成本账本）
    ├── jobs        任务记录（服务重启后还查得到）
    └── settings    键值配置（服务商、加密后的 Key）

和"文件即真相"不冲突
--------------------
讲义、讲稿、音频、视频仍然只在 `output/` 里，CLI 与界面读的是同一批文件。
这里放的三样以前要么在内存里（任务列表，服务一重启就没了），
要么只在浏览器里（服务商配置，后端根本拿不到 Key），
要么只记最后一次（`report.json` 的 token——整章跑完再跑一次全命中缓存，
成本就从九万 token 变成了几百）。

只用标准库 `sqlite3`。开 WAL：CLI 子进程在写账本的同时，服务进程可以读。
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                REAL    NOT NULL,
    run_id            TEXT    NOT NULL DEFAULT '',
    course            TEXT    NOT NULL DEFAULT '',
    stage             TEXT    NOT NULL DEFAULT '',
    model             TEXT    NOT NULL DEFAULT '',
    ok                INTEGER NOT NULL DEFAULT 0,
    seconds           REAL    NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_cny          REAL    NOT NULL DEFAULT 0,
    price_known       INTEGER NOT NULL DEFAULT 0,
    error             TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS llm_calls_run    ON llm_calls(run_id);
CREATE INDEX IF NOT EXISTS llm_calls_course ON llm_calls(course);

CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    seq        INTEGER NOT NULL DEFAULT 0,
    kind       TEXT    NOT NULL,
    course_id  TEXT    NOT NULL DEFAULT '',
    argv       TEXT    NOT NULL DEFAULT '[]',
    status     TEXT    NOT NULL,
    returncode INTEGER,
    started_at REAL    NOT NULL,
    ended_at   REAL,
    note       TEXT    NOT NULL DEFAULT '',
    budget_cny REAL,
    cost_cny   REAL    NOT NULL DEFAULT 0,
    progress   TEXT    NOT NULL DEFAULT '{}',
    log_path   TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def db_path() -> Path:
    """每次现算：测试会把 `paths.STATE_DIR` 指到临时目录。"""
    return paths.STATE_DIR / "agent.db"


def connect(path: Path | None = None, create: bool = True) -> sqlite3.Connection | None:
    """打开状态库。`create=False` 且库不存在时返回 None（只读查询不该顺手建库）。"""
    target = Path(path) if path else db_path()
    if not target.exists():
        if not create:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """给已经存在的库补上后来加的列。"""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(llm_calls)")}
    if "cached_tokens" not in columns:
        try:
            conn.execute("ALTER TABLE llm_calls ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0")
            conn.commit()
        except sqlite3.OperationalError:        # 另一个进程刚好同时加了这一列
            pass


# ---------------------------------------------------------------- 设置

def get_setting(key: str, default: Any = None) -> Any:
    conn = connect(create=False)
    if conn is None:
        return default
    with closing(conn):
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row["value"])
    except ValueError:
        return default


def set_setting(key: str, value: Any) -> None:
    conn = connect()
    with closing(conn), conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)))


# ---------------------------------------------------------------- 成本账本

def record_call(record: dict[str, Any], run_id: str = "", course: str = "") -> None:
    """记一次模型调用。**每次调用完立刻写**，不攒到运行结束。"""
    conn = connect()
    with closing(conn), conn:
        conn.execute(
            "INSERT INTO llm_calls(at, run_id, course, stage, model, ok, seconds, "
            "prompt_tokens, completion_tokens, reasoning_tokens, cost_cny, price_known, error, "
            "cached_tokens) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                time.time(), run_id, course,
                str(record.get("stage") or ""), str(record.get("model") or ""),
                1 if record.get("ok") else 0, float(record.get("seconds") or 0),
                int(record.get("prompt_tokens") or 0), int(record.get("completion_tokens") or 0),
                int(record.get("reasoning_tokens") or 0), float(record.get("cost_cny") or 0),
                1 if record.get("price_known") else 0, str(record.get("error") or "")[:300],
                int(record.get("cached_tokens") or 0),
            ))


def _usage(where: str, args: tuple) -> dict[str, Any]:
    empty = {"calls": 0, "failed": 0, "promptTokens": 0, "completionTokens": 0,
             "reasoningTokens": 0, "cachedTokens": 0, "cny": 0.0, "unpricedCalls": 0,
             "byModel": {}, "runs": 0}
    conn = connect(create=False)
    if conn is None:
        return empty
    with closing(conn):
        rows = conn.execute(
            "SELECT model, COUNT(*) AS calls, SUM(1 - ok) AS failed, "
            "SUM(prompt_tokens) AS p, SUM(completion_tokens) AS c, SUM(reasoning_tokens) AS r, "
            "SUM(cost_cny) AS cny, SUM(1 - price_known) AS unpriced, SUM(cached_tokens) AS cached "
            f"FROM llm_calls WHERE {where} GROUP BY model", args).fetchall()
        runs = conn.execute(
            f"SELECT COUNT(DISTINCT run_id) AS n FROM llm_calls WHERE {where}", args).fetchone()
    if not rows:
        return empty
    out = dict(empty, byModel={}, runs=int(runs["n"] or 0))
    for row in rows:
        out["calls"] += row["calls"]
        out["failed"] += int(row["failed"] or 0)
        out["promptTokens"] += int(row["p"] or 0)
        out["completionTokens"] += int(row["c"] or 0)
        out["reasoningTokens"] += int(row["r"] or 0)
        out["cachedTokens"] += int(row["cached"] or 0)
        out["cny"] += float(row["cny"] or 0)
        out["unpricedCalls"] += int(row["unpriced"] or 0)
        out["byModel"][row["model"]] = {
            "calls": row["calls"], "promptTokens": int(row["p"] or 0),
            "completionTokens": int(row["c"] or 0), "cny": round(float(row["cny"] or 0), 4),
        }
    out["cny"] = round(out["cny"], 4)
    return out


def course_usage(course: str) -> dict[str, Any]:
    """这门课**所有运行**累计的用量与估算成本。"""
    return _usage("course = ?", (course,))


def run_usage(run_id: str) -> dict[str, Any]:
    """一次运行（一个任务）的用量与估算成本。"""
    return _usage("run_id = ?", (run_id,))


# ---------------------------------------------------------------- 任务记录

def save_job(row: dict[str, Any]) -> None:
    conn = connect()
    with closing(conn), conn:
        conn.execute(
            "INSERT INTO jobs(id, seq, kind, course_id, argv, status, returncode, started_at, "
            "ended_at, note, budget_cny, cost_cny, progress, log_path) "
            "VALUES(:id, :seq, :kind, :course_id, :argv, :status, :returncode, :started_at, "
            ":ended_at, :note, :budget_cny, :cost_cny, :progress, :log_path) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status, returncode=excluded.returncode, "
            "ended_at=excluded.ended_at, note=excluded.note, cost_cny=excluded.cost_cny, "
            "progress=excluded.progress, course_id=excluded.course_id",
            {**row, "argv": json.dumps(row.get("argv") or [], ensure_ascii=False),
             "progress": json.dumps(row.get("progress") or {}, ensure_ascii=False)})


def load_jobs(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect(create=False)
    if conn is None:
        return []
    with closing(conn):
        rows = conn.execute(
            "SELECT * FROM jobs ORDER BY started_at DESC, seq DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        for key, fallback in (("argv", []), ("progress", {})):
            try:
                item[key] = json.loads(item[key])
            except (TypeError, ValueError):
                item[key] = fallback
        out.append(item)
    return out
