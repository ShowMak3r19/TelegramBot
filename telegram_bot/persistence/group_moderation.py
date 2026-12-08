from __future__ import annotations

import json
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS moderation_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'command',
    chat_id TEXT NOT NULL DEFAULT '',
    chat_title TEXT NOT NULL DEFAULT '',
    chat_username TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT 'user',
    target_name TEXT NOT NULL DEFAULT '',
    target_username TEXT NOT NULL DEFAULT '',
    target_first_name TEXT NOT NULL DEFAULT '',
    target_last_name TEXT NOT NULL DEFAULT '',
    target_is_bot INTEGER NOT NULL DEFAULT 0,
    target_is_scam INTEGER NOT NULL DEFAULT 0,
    target_is_fake INTEGER NOT NULL DEFAULT 0,
    trigger_message_id INTEGER NOT NULL DEFAULT 0,
    trigger_text TEXT NOT NULL DEFAULT '',
    captured_message_count INTEGER NOT NULL DEFAULT 0,
    deleted_all_history INTEGER NOT NULL DEFAULT 0,
    reported_spam INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mod_actions_chat_action
    ON moderation_actions (chat_id, action, status, id DESC);
CREATE INDEX IF NOT EXISTS idx_mod_actions_target
    ON moderation_actions (target_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_mod_actions_action_status
    ON moderation_actions (action, status, id DESC);

CREATE TABLE IF NOT EXISTS banned_user_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action_id INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL DEFAULT '',
    chat_id TEXT NOT NULL DEFAULT '',
    chat_title TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT 'user',
    target_name TEXT NOT NULL DEFAULT '',
    target_username TEXT NOT NULL DEFAULT '',
    message_id INTEGER NOT NULL DEFAULT 0,
    message_date TEXT NOT NULL DEFAULT '',
    is_trigger INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    media_type TEXT NOT NULL DEFAULT 'none',
    has_media INTEGER NOT NULL DEFAULT 0,
    is_forward INTEGER NOT NULL DEFAULT 0,
    forward_from TEXT NOT NULL DEFAULT '',
    extracted_links TEXT NOT NULL DEFAULT '[]',
    reply_to_msg_id INTEGER NOT NULL DEFAULT 0,
    grouped_id TEXT NOT NULL DEFAULT '',
    raw_meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_banned_msgs_action
    ON banned_user_messages (action_id, is_trigger DESC, message_id DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_banned_msgs_chat_target
    ON banned_user_messages (chat_id, target_id, message_id DESC, id DESC);
"""

_INSERT_ACTION_SQL = """
INSERT INTO moderation_actions (
    created_at,
    action,
    status,
    source,
    chat_id,
    chat_title,
    chat_username,
    target_id,
    target_kind,
    target_name,
    target_username,
    target_first_name,
    target_last_name,
    target_is_bot,
    target_is_scam,
    target_is_fake,
    trigger_message_id,
    trigger_text,
    captured_message_count,
    deleted_all_history,
    reported_spam,
    reason,
    detail
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_MESSAGE_SQL = """
INSERT INTO banned_user_messages (
    action_id,
    captured_at,
    chat_id,
    chat_title,
    target_id,
    target_kind,
    target_name,
    target_username,
    message_id,
    message_date,
    is_trigger,
    text,
    media_type,
    has_media,
    is_forward,
    forward_from,
    extracted_links,
    reply_to_msg_id,
    grouped_id,
    raw_meta
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_TEXT_LIMIT = 16384


def _safe_close_sqlite(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except Exception:
        pass


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _json_dumps(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or fallback
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return fallback


def _json_loads(raw: Any, fallback: Any) -> Any:
    if isinstance(raw, (list, dict)):
        return raw
    text = str(raw or "").strip()
    if not text:
        return fallback
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def _action_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "created_at": str(row["created_at"] or ""),
        "action": str(row["action"] or ""),
        "status": str(row["status"] or ""),
        "source": str(row["source"] or "command"),
        "chat_id": str(row["chat_id"] or ""),
        "chat_title": str(row["chat_title"] or ""),
        "chat_username": str(row["chat_username"] or ""),
        "target_id": str(row["target_id"] or ""),
        "target_kind": str(row["target_kind"] or "user"),
        "target_name": str(row["target_name"] or ""),
        "target_username": str(row["target_username"] or ""),
        "target_first_name": str(row["target_first_name"] or ""),
        "target_last_name": str(row["target_last_name"] or ""),
        "target_is_bot": bool(row["target_is_bot"]),
        "target_is_scam": bool(row["target_is_scam"]),
        "target_is_fake": bool(row["target_is_fake"]),
        "trigger_message_id": int(row["trigger_message_id"] or 0),
        "trigger_text": str(row["trigger_text"] or ""),
        "captured_message_count": int(row["captured_message_count"] or 0),
        "deleted_all_history": bool(row["deleted_all_history"]),
        "reported_spam": bool(row["reported_spam"]),
        "reason": str(row["reason"] or ""),
        "detail": str(row["detail"] or ""),
    }


def _message_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "action_id": int(row["action_id"] or 0),
        "captured_at": str(row["captured_at"] or ""),
        "chat_id": str(row["chat_id"] or ""),
        "chat_title": str(row["chat_title"] or ""),
        "target_id": str(row["target_id"] or ""),
        "target_kind": str(row["target_kind"] or "user"),
        "target_name": str(row["target_name"] or ""),
        "target_username": str(row["target_username"] or ""),
        "message_id": int(row["message_id"] or 0),
        "message_date": str(row["message_date"] or ""),
        "is_trigger": bool(row["is_trigger"]),
        "text": str(row["text"] or ""),
        "media_type": str(row["media_type"] or "none"),
        "has_media": bool(row["has_media"]),
        "is_forward": bool(row["is_forward"]),
        "forward_from": str(row["forward_from"] or ""),
        "extracted_links": _json_loads(row["extracted_links"], []),
        "reply_to_msg_id": int(row["reply_to_msg_id"] or 0),
        "grouped_id": str(row["grouped_id"] or ""),
        "raw_meta": _json_loads(row["raw_meta"], {}),
    }


class GroupModerationStore:
    """SQLite 群组管理审计与被封禁广告账号发言样本库。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._finalizer: weakref.finalize | None = None
        self._initialized = False
        self._counts_cache: dict[str, int] | None = None

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        if self._conn is not None:
            if self.path is None or self.path.exists():
                yield self._conn
                return
            self._close_conn_locked()

        if self.path is None:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA_SQL)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=15.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA temp_store=MEMORY")
                conn.execute("PRAGMA cache_size=-8192")
                conn.executescript(_SCHEMA_SQL)
            except Exception:
                conn.close()
                raise
        self._conn = conn
        self._finalizer = weakref.finalize(self, _safe_close_sqlite, conn)
        self._initialized = True
        yield conn

    def _close_conn_locked(self) -> None:
        if self._finalizer is not None:
            self._finalizer.detach()
            self._finalizer = None
        if self._conn is not None:
            _safe_close_sqlite(self._conn)
            self._conn = None
        self._initialized = False

    def close(self) -> None:
        with self._lock:
            self._close_conn_locked()

    def record_action(
        self,
        action_entry: dict[str, Any],
        messages: list[dict[str, Any]] | None = None,
    ) -> int:
        valid_messages = [item for item in (messages or []) if isinstance(item, dict)]
        captured_count = len(valid_messages)
        if captured_count == 0 and action_entry.get("captured_message_count"):
            captured_count = max(0, _to_int(action_entry.get("captured_message_count"), 0))

        action_tuple = (
            str(action_entry.get("created_at") or "").strip(),
            str(action_entry.get("action") or "").strip().lower(),
            str(action_entry.get("status") or "").strip().lower(),
            str(action_entry.get("source") or "command").strip().lower(),
            str(action_entry.get("chat_id") or "").strip(),
            str(action_entry.get("chat_title") or "").strip()[:200],
            str(action_entry.get("chat_username") or "").strip().lstrip("@")[:120],
            str(action_entry.get("target_id") or "").strip(),
            str(action_entry.get("target_kind") or "user").strip().lower(),
            str(action_entry.get("target_name") or "").strip()[:200],
            str(action_entry.get("target_username") or "").strip().lstrip("@")[:120],
            str(action_entry.get("target_first_name") or "").strip()[:120],
            str(action_entry.get("target_last_name") or "").strip()[:120],
            1 if _to_bool(action_entry.get("target_is_bot")) else 0,
            1 if _to_bool(action_entry.get("target_is_scam")) else 0,
            1 if _to_bool(action_entry.get("target_is_fake")) else 0,
            _to_int(action_entry.get("trigger_message_id"), 0),
            str(action_entry.get("trigger_text") or "").strip()[:2000],
            captured_count,
            1 if _to_bool(action_entry.get("deleted_all_history")) else 0,
            1 if _to_bool(action_entry.get("reported_spam")) else 0,
            str(action_entry.get("reason") or "").strip()[:300],
            str(action_entry.get("detail") or "").strip()[:500],
        )

        with self._lock:
            with self._connection() as conn:
                with conn:
                    cursor = conn.execute(_INSERT_ACTION_SQL, action_tuple)
                    action_id = int(cursor.lastrowid or 0)
                    if valid_messages:
                        msg_rows = [
                            (
                                action_id,
                                str(item.get("captured_at") or action_entry.get("created_at") or "").strip(),
                                str(item.get("chat_id") or action_entry.get("chat_id") or "").strip(),
                                str(item.get("chat_title") or action_entry.get("chat_title") or "").strip()[:200],
                                str(item.get("target_id") or action_entry.get("target_id") or "").strip(),
                                str(item.get("target_kind") or action_entry.get("target_kind") or "user").strip().lower(),
                                str(item.get("target_name") or action_entry.get("target_name") or "").strip()[:200],
                                str(item.get("target_username") or action_entry.get("target_username") or "").strip().lstrip("@")[:120],
                                _to_int(item.get("message_id"), 0),
                                str(item.get("message_date") or "").strip(),
                                1 if _to_bool(item.get("is_trigger")) else 0,
                                str(item.get("text") or "")[:_TEXT_LIMIT],
                                str(item.get("media_type") or "none").strip()[:40],
                                1 if _to_bool(item.get("has_media")) else 0,
                                1 if _to_bool(item.get("is_forward")) else 0,
                                str(item.get("forward_from") or "").strip()[:200],
                                _json_dumps(item.get("extracted_links") or [], "[]"),
                                _to_int(item.get("reply_to_msg_id"), 0),
                                str(item.get("grouped_id") or "").strip()[:64],
                                _json_dumps(item.get("raw_meta") or {}, "{}"),
                            )
                            for item in valid_messages
                        ]
                        conn.executemany(_INSERT_MESSAGE_SQL, msg_rows)
            self._counts_cache = None
            return action_id

    def _missing_disk_db(self) -> bool:
        return self._conn is None and self.path is not None and not self.path.exists()

    def counts(self) -> dict[str, int]:
        with self._lock:
            if self._counts_cache is not None:
                return dict(self._counts_cache)
            if self._missing_disk_db():
                return {
                    "all": 0,
                    "kick": 0,
                    "unkick": 0,
                    "failed": 0,
                    "spam_messages": 0,
                    "unique_banned_targets": 0,
                }
            with self._connection() as conn:
                action_rows = conn.execute(
                    "SELECT action, status, COUNT(*) AS cnt FROM moderation_actions GROUP BY action, status"
                ).fetchall()
                total_actions = 0
                kick_ok = 0
                unkick_ok = 0
                failed = 0
                for row in action_rows:
                    act = str(row["action"] or "")
                    st = str(row["status"] or "")
                    cnt = int(row["cnt"] or 0)
                    total_actions += cnt
                    if st == "failed":
                        failed += cnt
                    elif act == "kick":
                        kick_ok += cnt
                    elif act == "unkick":
                        unkick_ok += cnt
                spam_messages = int(
                    conn.execute("SELECT COUNT(*) FROM banned_user_messages").fetchone()[0] or 0
                )
                unique_targets = int(
                    conn.execute(
                        "SELECT COUNT(DISTINCT target_id) FROM moderation_actions "
                        "WHERE action = 'kick' AND status != 'failed' AND target_id != ''"
                    ).fetchone()[0]
                    or 0
                )
            counts = {
                "all": total_actions,
                "kick": kick_ok,
                "unkick": unkick_ok,
                "failed": failed,
                "spam_messages": spam_messages,
                "unique_banned_targets": unique_targets,
            }
            self._counts_cache = counts
            return dict(counts)

    def latest_action(self) -> dict[str, Any] | None:
        with self._lock:
            if self._missing_disk_db():
                return None
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT * FROM moderation_actions ORDER BY id DESC LIMIT 1"
                ).fetchone()
                return _action_row_to_dict(row) if row is not None else None

    def latest_kick_for_chat(self, chat_id: str) -> dict[str, Any] | None:
        cleaned = str(chat_id or "").strip()
        if not cleaned:
            return None
        with self._lock:
            if self._missing_disk_db():
                return None
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT * FROM moderation_actions "
                    "WHERE chat_id = ? AND action = 'kick' AND status != 'failed' "
                    "ORDER BY id DESC LIMIT 1",
                    (cleaned,),
                ).fetchone()
                return _action_row_to_dict(row) if row is not None else None

    def get_action(self, action_id: int) -> dict[str, Any] | None:
        aid = _to_int(action_id, 0)
        if aid <= 0:
            return None
        with self._lock:
            if self._missing_disk_db():
                return None
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT * FROM moderation_actions WHERE id = ?",
                    (aid,),
                ).fetchone()
                return _action_row_to_dict(row) if row is not None else None

    def get_action_messages(self, action_id: int) -> list[dict[str, Any]]:
        aid = _to_int(action_id, 0)
        if aid <= 0:
            return []
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM banned_user_messages "
                    "WHERE action_id = ? "
                    "ORDER BY is_trigger DESC, message_id DESC, id DESC",
                    (aid,),
                ).fetchall()
                return [_message_row_to_dict(row) for row in rows]

    def query_actions(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        filter_key: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        safe_page_size = max(1, min(_to_int(page_size, 20), 200))
        requested_page = max(1, _to_int(page, 1))
        normalized_filter = str(filter_key or "all").strip().lower()
        if normalized_filter not in {"all", "kick", "unkick", "failed"}:
            normalized_filter = "all"
        cleaned_query = str(query or "").strip()

        where_parts: list[str] = []
        params: list[Any] = []
        if normalized_filter == "failed":
            where_parts.append("a.status = 'failed'")
        elif normalized_filter in {"kick", "unkick"}:
            where_parts.append("a.action = ? AND a.status != 'failed'")
            params.append(normalized_filter)

        if cleaned_query:
            like = f"%{_escape_like(cleaned_query)}%"
            where_parts.append(
                "("
                "a.chat_title LIKE ? ESCAPE '\\' OR "
                "a.chat_id LIKE ? ESCAPE '\\' OR "
                "a.target_name LIKE ? ESCAPE '\\' OR "
                "a.target_username LIKE ? ESCAPE '\\' OR "
                "a.target_id LIKE ? ESCAPE '\\' OR "
                "a.trigger_text LIKE ? ESCAPE '\\' OR "
                "a.reason LIKE ? ESCAPE '\\' OR "
                "a.detail LIKE ? ESCAPE '\\' OR "
                "EXISTS ("
                "  SELECT 1 FROM banned_user_messages m "
                "  WHERE m.action_id = a.id AND ("
                "    m.text LIKE ? ESCAPE '\\' OR m.extracted_links LIKE ? ESCAPE '\\'"
                "  )"
                ")"
                ")"
            )
            params.extend([like] * 10)

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""

        with self._lock:
            counts = self.counts()
            if self._missing_disk_db():
                return {
                    "total": 0,
                    "filtered_total": 0,
                    "page": 1,
                    "page_size": safe_page_size,
                    "total_pages": 1,
                    "filter": normalized_filter,
                    "query": cleaned_query,
                    "counts": counts,
                    "items": [],
                }
            with self._connection() as conn:
                filtered_total = int(
                    conn.execute(
                        f"SELECT COUNT(*) FROM moderation_actions a {where_sql}",
                        params,
                    ).fetchone()[0]
                    or 0
                )
                total_pages = max(1, (filtered_total + safe_page_size - 1) // safe_page_size)
                safe_page = min(requested_page, total_pages)
                offset = (safe_page - 1) * safe_page_size
                rows = conn.execute(
                    f"SELECT a.* FROM moderation_actions a {where_sql} "
                    "ORDER BY a.id DESC LIMIT ? OFFSET ?",
                    [*params, safe_page_size, offset],
                ).fetchall()
                items = [_action_row_to_dict(row) for row in rows]

        return {
            "total": counts["all"],
            "filtered_total": filtered_total,
            "page": safe_page,
            "page_size": safe_page_size,
            "total_pages": total_pages,
            "filter": normalized_filter,
            "query": cleaned_query,
            "counts": counts,
            "items": items,
        }

    def export_spam_samples(
        self,
        *,
        chat_id: str = "",
        limit: int = 50_000,
    ) -> list[dict[str, Any]]:
        """导出被封禁广告账号的去重发言样本（按最新在前），供后续自动禁言规则/模型训练使用。"""
        safe_limit = max(1, min(_to_int(limit, 50_000), 200_000))
        cleaned_chat = str(chat_id or "").strip()
        where_sql = "WHERE m.chat_id = ?" if cleaned_chat else ""
        params: list[Any] = [cleaned_chat] if cleaned_chat else []
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                rows = conn.execute(
                    f"""
                    SELECT
                        m.*,
                        a.action AS action_type,
                        a.status AS action_status,
                        a.reason AS ban_reason,
                        a.target_is_bot AS target_is_bot,
                        a.target_is_scam AS target_is_scam,
                        a.target_is_fake AS target_is_fake
                    FROM banned_user_messages m
                    LEFT JOIN moderation_actions a ON a.id = m.action_id
                    {where_sql}
                    ORDER BY m.id DESC
                    LIMIT ?
                    """,
                    [*params, safe_limit * 2],
                ).fetchall()

        seen_keys: set[tuple[str, str, int]] = set()
        samples: list[dict[str, Any]] = []
        for row in rows:
            item = _message_row_to_dict(row)
            msg_id = int(item["message_id"] or 0)
            if msg_id > 0:
                dedup_key = (item["chat_id"], item["target_id"], msg_id)
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)
            item["label"] = "spam_banned"
            item["ban_reason"] = str(row["ban_reason"] or "")
            item["target_is_bot"] = bool(row["target_is_bot"])
            item["target_is_scam"] = bool(row["target_is_scam"])
            item["target_is_fake"] = bool(row["target_is_fake"])
            samples.append(item)
            if len(samples) >= safe_limit:
                break
        return samples
