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

CREATE TABLE IF NOT EXISTS assistant_messages (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL,
    role        TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'ask',
    content     TEXT NOT NULL DEFAULT '',
    mentions    TEXT NOT NULL DEFAULT '[]',
    sources     TEXT NOT NULL DEFAULT '[]',
    drafts      TEXT NOT NULL DEFAULT '[]',
    cost_cny    REAL NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS assistant_messages_scope ON assistant_messages(scope, created_at);

CREATE TABLE IF NOT EXISTS assistant_session_meta (
    scope      TEXT PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT '',
    pinned     INTEGER NOT NULL DEFAULT 0,
    pinned_at  REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS embedding_cache (
    key        TEXT NOT NULL,
    model      TEXT NOT NULL,
    vec        TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (key, model)
);
"""


_INIT_CACHE: set[tuple[str, int, int]] = set()


def db_path() -> Path:
    """每次现算：测试会把 `paths.STATE_DIR` 指到临时目录。"""
    return paths.STATE_DIR / "agent.db"


def connect(path: Path | None = None, create: bool = True) -> sqlite3.Connection | None:
    """打开状态库。`create=False` 且库不存在时返回 None（只读查询不该顺手建库）。"""
    target = Path(path) if path else db_path()
    existed = target.exists()
    if not existed:
        if not create:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=15)
    conn.row_factory = sqlite3.Row
    key: tuple[str, int, int] | None = None
    if existed:
        try:
            st = target.stat()
            if st.st_ino:
                key = (str(target.resolve()), st.st_ino, st.st_ctime_ns)
        except OSError:
            pass
    if key and key in _INIT_CACHE:
        return conn
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    conn.executescript(SCHEMA)
    _migrate(conn)
    try:
        st = target.stat()
        if st.st_ino:
            _INIT_CACHE.add((str(target.resolve()), st.st_ino, st.st_ctime_ns))
    except OSError:
        pass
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


def update_setting(key: str, updater: Any, default: Any = None) -> Any:
    """在 `BEGIN IMMEDIATE` 写事务内原子读-改-写一条设置，避免并发更新互相覆盖。"""
    conn = connect()
    conn.isolation_level = None
    with closing(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            current = default
            if row is not None:
                try:
                    current = json.loads(row["value"])
                except ValueError:
                    current = default
            updated = updater(current)
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(updated, ensure_ascii=False)),
            )
            conn.execute("COMMIT")
            return updated
        except Exception:
            conn.execute("ROLLBACK")
            raise


# ---------------------------------------------------------------- 成本账本

def record_call(record: dict[str, Any], run_id: str = "", course: str = "") -> None:
    """记一次模型调用。**每次调用完立刻写**，不攒到运行结束。"""
    from .net import redact_secrets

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
                1 if record.get("price_known") else 0, redact_secrets(str(record.get("error") or ""))[:300],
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


def course_usage_many() -> dict[str, dict[str, Any]]:
    """一次查出所有课程的累计用量与成本，避免课程列表 N+1 查询。"""
    conn = connect(create=False)
    if conn is None:
        return {}
    with closing(conn):
        rows = conn.execute(
            "SELECT course, model, COUNT(*) AS calls, SUM(1 - ok) AS failed, "
            "SUM(prompt_tokens) AS p, SUM(completion_tokens) AS c, SUM(reasoning_tokens) AS r, "
            "SUM(cost_cny) AS cny, SUM(1 - price_known) AS unpriced, SUM(cached_tokens) AS cached "
            "FROM llm_calls WHERE course != '' GROUP BY course, model"
        ).fetchall()
        runs = {
            row["course"]: int(row["n"] or 0)
            for row in conn.execute(
                "SELECT course, COUNT(DISTINCT run_id) AS n FROM llm_calls WHERE course != '' GROUP BY course"
            ).fetchall()
        }
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        cid = row["course"]
        out = result.setdefault(cid, {
            "calls": 0, "failed": 0, "promptTokens": 0, "completionTokens": 0,
            "reasoningTokens": 0, "cachedTokens": 0, "cny": 0.0, "unpricedCalls": 0,
            "byModel": {}, "runs": runs.get(cid, 0),
        })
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
    for out in result.values():
        out["cny"] = round(out["cny"], 4)
    return result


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
            "started_at=excluded.started_at, ended_at=excluded.ended_at, note=excluded.note, "
            "cost_cny=excluded.cost_cny, progress=excluded.progress, course_id=excluded.course_id",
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


def delete_jobs(job_ids: list[str]) -> int:
    """删除已结束的历史任务记录。"""
    ids = [str(j).strip() for j in job_ids if str(j).strip()]
    if not ids:
        return 0
    conn = connect(create=False)
    if conn is None:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with closing(conn), conn:
        cur = conn.execute(f"DELETE FROM jobs WHERE id IN ({placeholders})", ids)
        return int(cur.rowcount or 0)


# ---------------------------------------------------------------- AI 备课助手会话

def _decode_assistant_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    for key in ("mentions", "sources", "drafts"):
        try:
            parsed = json.loads(item.get(key) or "[]")
            item[key] = parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            item[key] = []
    return {
        "id": str(item.get("id") or ""),
        "scope": str(item.get("scope") or ""),
        "role": str(item.get("role") or "user"),
        "mode": str(item.get("mode") or "ask"),
        "content": str(item.get("content") or ""),
        "mentions": item["mentions"],
        "sources": item["sources"],
        "drafts": item["drafts"],
        "costCny": round(float(item.get("cost_cny") or 0.0), 4),
        "createdAt": float(item.get("created_at") or 0.0),
    }


def list_assistant_messages(scope: str, limit: int = 60) -> list[dict[str, Any]]:
    """按课程作用域读取最近 N 条 AI 备课助手消息（按时间升序返回）。"""
    conn = connect(create=False)
    if conn is None:
        return []
    lim = max(1, min(200, int(limit or 60)))
    with closing(conn):
        rows = conn.execute(
            "SELECT * FROM assistant_messages WHERE scope = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (str(scope or ""), lim),
        ).fetchall()
    return [_decode_assistant_row(r) for r in reversed(rows)]


def add_assistant_message(
    scope: str,
    role: str,
    content: str,
    *,
    mode: str = "ask",
    mentions: list[dict[str, Any]] | None = None,
    sources: list[dict[str, Any]] | None = None,
    drafts: list[dict[str, Any]] | None = None,
    cost_cny: float = 0.0,
    msg_id: str = "",
) -> dict[str, Any]:
    """写入一条 AI 备课助手消息并返回序列化后的结构。"""
    import uuid

    mid = (msg_id or "").strip() or uuid.uuid4().hex[:12]
    now = time.time()
    m_list = mentions if isinstance(mentions, list) else []
    s_list = sources if isinstance(sources, list) else []
    d_list = drafts if isinstance(drafts, list) else []
    conn = connect()
    with closing(conn), conn:
        conn.execute(
            "INSERT INTO assistant_messages("
            "id, scope, role, mode, content, mentions, sources, drafts, cost_cny, created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                mid,
                str(scope or ""),
                str(role or "user"),
                str(mode or "ask"),
                str(content or ""),
                json.dumps(m_list, ensure_ascii=False),
                json.dumps(s_list, ensure_ascii=False),
                json.dumps(d_list, ensure_ascii=False),
                float(cost_cny or 0.0),
                now,
            ),
        )
    return {
        "id": mid,
        "scope": str(scope or ""),
        "role": str(role or "user"),
        "mode": str(mode or "ask"),
        "content": str(content or ""),
        "mentions": m_list,
        "sources": s_list,
        "drafts": d_list,
        "costCny": round(float(cost_cny or 0.0), 4),
        "createdAt": now,
    }


def mark_assistant_drafts_imported(msg_id: str, imported_draft_ids: list[str]) -> dict[str, Any] | None:
    """将指定消息中已入库的草稿题标为 `imported = True`，避免重复入库。"""
    return _mark_assistant_drafts_flag(msg_id, imported_draft_ids, "imported")


def mark_assistant_drafts_applied(msg_id: str, applied_draft_ids: list[str]) -> dict[str, Any] | None:
    """将指定消息中已应用落盘的讲稿/讲义改写项标为 `applied = True`。"""
    return _mark_assistant_drafts_flag(msg_id, applied_draft_ids, "applied")


def _mark_assistant_drafts_flag(
    msg_id: str,
    draft_ids: list[str],
    flag_key: str,
) -> dict[str, Any] | None:
    mid = str(msg_id or "").strip()
    if not mid or not draft_ids:
        return None
    wanted = {str(x).strip() for x in draft_ids if str(x).strip()}
    if not wanted:
        return None
    conn = connect(create=False)
    if conn is None:
        return None
    with closing(conn), conn:
        row = conn.execute("SELECT * FROM assistant_messages WHERE id = ?", (mid,)).fetchone()
        if row is None:
            return None
        decoded = _decode_assistant_row(row)
        changed = False
        for d in decoded["drafts"]:
            if isinstance(d, dict) and str(d.get("draftId") or "") in wanted and not d.get(flag_key):
                d[flag_key] = True
                changed = True
        if changed:
            conn.execute(
                "UPDATE assistant_messages SET drafts = ? WHERE id = ?",
                (json.dumps(decoded["drafts"], ensure_ascii=False), mid),
            )
    return decoded


def clear_assistant_messages(scope: str) -> int:
    """清空指定课程作用域的 AI 备课助手记录。"""
    conn = connect(create=False)
    if conn is None:
        return 0
    sc = str(scope or "")
    with closing(conn), conn:
        cur = conn.execute("DELETE FROM assistant_messages WHERE scope = ?", (sc,))
        conn.execute("DELETE FROM assistant_session_meta WHERE scope = ?", (sc,))
        return int(cur.rowcount or 0)


def delete_assistant_scopes(scopes: list[str]) -> int:
    """批量删除多个 AI 会话作用域的全部消息。"""
    cleaned = [str(s or "").strip() for s in scopes if str(s or "").strip()]
    if not cleaned:
        return 0
    conn = connect(create=False)
    if conn is None:
        return 0
    placeholders = ",".join("?" for _ in cleaned)
    with closing(conn), conn:
        cur = conn.execute(
            f"DELETE FROM assistant_messages WHERE scope IN ({placeholders})",
            tuple(cleaned),
        )
        conn.execute(
            f"DELETE FROM assistant_session_meta WHERE scope IN ({placeholders})",
            tuple(cleaned),
        )
        return int(cur.rowcount or 0)


def get_assistant_session_meta(scope: str) -> dict[str, Any]:
    """读取单个 AI 会话的自定义标题与置顶状态。"""
    sc = str(scope or "").strip()
    if not sc:
        return {"scope": "", "title": "", "pinned": False, "pinnedAt": 0.0}
    conn = connect(create=False)
    if conn is None:
        return {"scope": sc, "title": "", "pinned": False, "pinnedAt": 0.0}
    with closing(conn):
        row = conn.execute(
            "SELECT title, pinned, pinned_at FROM assistant_session_meta WHERE scope = ?",
            (sc,),
        ).fetchone()
    if not row:
        return {"scope": sc, "title": "", "pinned": False, "pinnedAt": 0.0}
    return {
        "scope": sc,
        "title": str(row["title"] or ""),
        "pinned": bool(row["pinned"]),
        "pinnedAt": float(row["pinned_at"] or 0.0),
    }


def update_assistant_session_meta(
    scope: str,
    *,
    title: str | None = None,
    pinned: bool | None = None,
) -> dict[str, Any]:
    """更新 AI 会话的自定义标题或置顶状态。"""
    sc = str(scope or "").strip()
    if not sc:
        return {"scope": "", "title": "", "pinned": False, "pinnedAt": 0.0}
    conn = connect(create=True)
    assert conn is not None
    with closing(conn), conn:
        row = conn.execute(
            "SELECT title, pinned, pinned_at FROM assistant_session_meta WHERE scope = ?",
            (sc,),
        ).fetchone()
        next_title = str(row["title"] or "") if row else ""
        next_pinned = bool(row["pinned"]) if row else False
        next_pinned_at = float(row["pinned_at"] or 0.0) if row else 0.0
        if title is not None:
            next_title = " ".join(str(title).split())[:60]
        if pinned is not None:
            next_pinned = bool(pinned)
            next_pinned_at = time.time() if next_pinned else 0.0
        if not next_title and not next_pinned:
            conn.execute("DELETE FROM assistant_session_meta WHERE scope = ?", (sc,))
        else:
            conn.execute(
                """
                INSERT INTO assistant_session_meta (scope, title, pinned, pinned_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope) DO UPDATE SET
                    title = excluded.title,
                    pinned = excluded.pinned,
                    pinned_at = excluded.pinned_at
                """,
                (sc, next_title, 1 if next_pinned else 0, next_pinned_at),
            )
    return {
        "scope": sc,
        "title": next_title,
        "pinned": next_pinned,
        "pinnedAt": next_pinned_at,
    }


def delete_assistant_messages(ids: list[str]) -> int:
    """按消息 ID 批量删除单条或多条 AI 对话消息。"""
    cleaned = [str(mid or "").strip() for mid in ids if str(mid or "").strip()]
    if not cleaned:
        return 0
    conn = connect(create=False)
    if conn is None:
        return 0
    placeholders = ",".join("?" for _ in cleaned)
    with closing(conn), conn:
        cur = conn.execute(
            f"DELETE FROM assistant_messages WHERE id IN ({placeholders})",
            tuple(cleaned),
        )
        return int(cur.rowcount or 0)


def list_assistant_sessions(chapter_id: str = "", mode: str = "") -> list[dict[str, Any]]:
    """列出 AI 会话目录（按最近活跃倒序），支持按单章 PPT 与模式筛选。"""
    conn = connect(create=False)
    if conn is None:
        return []
    cid = str(chapter_id or "").strip()
    want_mode = str(mode or "").strip()
    with closing(conn):
        rows = conn.execute(
            "SELECT scope, role, mode, content, created_at FROM assistant_messages "
            "ORDER BY created_at ASC"
        ).fetchall()
        meta_rows = conn.execute(
            "SELECT scope, title, pinned, pinned_at FROM assistant_session_meta"
        ).fetchall()
    meta_map = {
        str(m["scope"] or "").strip(): {
            "title": str(m["title"] or "").strip(),
            "pinned": bool(m["pinned"]),
            "pinnedAt": float(m["pinned_at"] or 0.0),
        }
        for m in meta_rows
    }
    buckets: dict[str, dict[str, Any]] = {}
    for r in rows:
        sc = str(r["scope"] or "").strip()
        if not sc:
            continue
        sc_chapter = ""
        if sc.startswith("ch:"):
            rest = sc[3:]
            sc_chapter = rest.split("::", 1)[0]
        if cid:
            matched = sc == f"ch:{cid}" or sc.startswith(f"ch:{cid}::") or sc == cid
            if not matched:
                continue
        cur = buckets.get(sc)
        if cur is None:
            cur = {
                "scope": sc,
                "chapterId": sc_chapter or (cid if cid else ""),
                "title": "",
                "mode": str(r["mode"] or "ask"),
                "messageCount": 0,
                "updatedAt": 0.0,
                "pinned": False,
                "_pinnedAt": 0.0,
            }
            buckets[sc] = cur
        cur["messageCount"] += 1
        ts = float(r["created_at"] or 0.0)
        if ts >= cur["updatedAt"]:
            cur["updatedAt"] = ts
            cur["mode"] = str(r["mode"] or cur["mode"])
        if not cur["title"] and str(r["role"] or "") == "user":
            txt = " ".join(str(r["content"] or "").split())
            cur["title"] = txt[:28] + ("…" if len(txt) > 28 else "")
    out = [
        item
        for item in buckets.values()
        if (not want_mode or item["mode"] == want_mode)
    ]
    for item in out:
        meta = meta_map.get(item["scope"])
        if meta:
            if meta["title"]:
                item["title"] = meta["title"]
            item["pinned"] = meta["pinned"]
            item["_pinnedAt"] = meta["pinnedAt"]
        if not item["title"]:
            item["title"] = "未命名对话"
    out.sort(
        key=lambda x: (1 if x["pinned"] else 0, x["_pinnedAt"] if x["pinned"] else x["updatedAt"]),
        reverse=True,
    )
    for item in out:
        item.pop("_pinnedAt", None)
    return out


# ---------------------------------------------------------------- 习题向量缓存


def get_embeddings(keys: list[str], model: str) -> dict[str, list[float]]:
    """批量读取已缓存的题干向量；库不存在时返回空字典。"""
    cleaned = list(dict.fromkeys(str(k or "").strip() for k in keys if str(k or "").strip()))
    mdl = str(model or "").strip()
    if not cleaned or not mdl:
        return {}
    conn = connect(create=False)
    if conn is None:
        return {}
    out: dict[str, list[float]] = {}
    with closing(conn):
        for start in range(0, len(cleaned), 200):
            chunk = cleaned[start : start + 200]
            ph = ",".join("?" for _ in chunk)
            rows = conn.execute(
                f"SELECT key, vec FROM embedding_cache WHERE model = ? AND key IN ({ph})",
                (mdl, *chunk),
            ).fetchall()
            for r in rows:
                try:
                    arr = json.loads(r["vec"])
                    if isinstance(arr, list) and arr:
                        out[str(r["key"])] = [float(x) for x in arr]
                except (TypeError, ValueError):
                    continue
    return out


def put_embeddings(vectors: dict[str, list[float]], model: str) -> None:
    """批量写入题干向量缓存。"""
    mdl = str(model or "").strip()
    if not vectors or not mdl:
        return
    now = time.time()
    conn = connect()
    with closing(conn), conn:
        conn.executemany(
            "INSERT OR REPLACE INTO embedding_cache(key, model, vec, updated_at) VALUES(?,?,?,?)",
            [
                (str(k), mdl, json.dumps(list(v)), now)
                for k, v in vectors.items()
                if str(k).strip() and v
            ],
        )
