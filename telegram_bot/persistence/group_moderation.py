from __future__ import annotations

import json
import sqlite3
import threading
import time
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
    detail TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    detector TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    false_positive INTEGER NOT NULL DEFAULT 0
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

CREATE TABLE IF NOT EXISTS moderation_warnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT '',
    created_ts REAL NOT NULL DEFAULT 0.0,
    chat_id TEXT NOT NULL DEFAULT '',
    chat_title TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT 'user',
    target_name TEXT NOT NULL DEFAULT '',
    target_username TEXT NOT NULL DEFAULT '',
    message_id INTEGER NOT NULL DEFAULT 0,
    message_text TEXT NOT NULL DEFAULT '',
    normalized_text TEXT NOT NULL DEFAULT '',
    detector TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    category TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    action_id INTEGER NOT NULL DEFAULT 0,
    revoked INTEGER NOT NULL DEFAULT 0,
    revoked_at TEXT NOT NULL DEFAULT '',
    revoked_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_mod_warnings_active
    ON moderation_warnings (chat_id, target_id, revoked, created_ts DESC);
CREATE INDEX IF NOT EXISTS idx_mod_warnings_action
    ON moderation_warnings (action_id);
"""

_ACTION_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("confidence", "REAL NOT NULL DEFAULT 0.0"),
    ("detector", "TEXT NOT NULL DEFAULT ''"),
    ("category", "TEXT NOT NULL DEFAULT ''"),
    ("false_positive", "INTEGER NOT NULL DEFAULT 0"),
)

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
    detail,
    confidence,
    detector,
    category,
    false_positive
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_WARNING_SQL = """
INSERT INTO moderation_warnings (
    created_at,
    created_ts,
    chat_id,
    chat_title,
    target_id,
    target_kind,
    target_name,
    target_username,
    message_id,
    message_text,
    normalized_text,
    detector,
    confidence,
    category,
    reason,
    action_id,
    revoked,
    revoked_at,
    revoked_reason
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '')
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
_UNKICKED_EXISTS_SQL = (
    "EXISTS ("
    "SELECT 1 FROM moderation_actions u "
    "WHERE u.action = 'unkick' AND u.status != 'failed' "
    "AND u.chat_id = a.chat_id AND u.target_id = a.target_id "
    "AND a.target_id != '' AND u.id > a.id"
    ")"
)
_WARN_REVOKED_EXISTS_SQL = (
    "EXISTS ("
    "SELECT 1 FROM moderation_warnings w "
    "WHERE w.action_id = a.id AND w.revoked = 1"
    ")"
)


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


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed != parsed:  # NaN
        return default
    return parsed


def _ensure_schema_migrations(conn: sqlite3.Connection) -> None:
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(moderation_actions)").fetchall()}
    for col_name, col_def in _ACTION_EXTRA_COLUMNS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE moderation_actions ADD COLUMN {col_name} {col_def}")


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
    keys = set(row.keys())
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
        "confidence": round(max(0.0, min(1.0, _to_float(row["confidence"], 0.0))), 4) if "confidence" in keys else 0.0,
        "detector": str(row["detector"] or "") if "detector" in keys else "",
        "category": str(row["category"] or "") if "category" in keys else "",
        "false_positive": bool(row["false_positive"]) if "false_positive" in keys else False,
        "is_unkicked": bool(row["is_unkicked"]) if "is_unkicked" in keys else False,
        "is_revoked": bool(row["is_revoked"]) if "is_revoked" in keys else False,
    }


def _warning_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "created_at": str(row["created_at"] or ""),
        "created_ts": float(row["created_ts"] or 0.0),
        "chat_id": str(row["chat_id"] or ""),
        "chat_title": str(row["chat_title"] or ""),
        "target_id": str(row["target_id"] or ""),
        "target_kind": str(row["target_kind"] or "user"),
        "target_name": str(row["target_name"] or ""),
        "target_username": str(row["target_username"] or ""),
        "message_id": int(row["message_id"] or 0),
        "message_text": str(row["message_text"] or ""),
        "normalized_text": str(row["normalized_text"] or ""),
        "detector": str(row["detector"] or ""),
        "confidence": round(max(0.0, min(1.0, _to_float(row["confidence"], 0.0))), 4),
        "category": str(row["category"] or ""),
        "reason": str(row["reason"] or ""),
        "action_id": int(row["action_id"] or 0),
        "revoked": bool(row["revoked"]),
        "revoked_at": str(row["revoked_at"] or ""),
        "revoked_reason": str(row["revoked_reason"] or ""),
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
            _ensure_schema_migrations(conn)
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
                _ensure_schema_migrations(conn)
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
            max(0.0, min(1.0, _to_float(action_entry.get("confidence"), 0.0))),
            str(action_entry.get("detector") or "").strip()[:40],
            str(action_entry.get("category") or "").strip()[:80],
            1 if _to_bool(action_entry.get("false_positive")) else 0,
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
                    "auto_ban": 0,
                    "auto_warn": 0,
                    "auto_observe": 0,
                    "unwarn": 0,
                    "unkick": 0,
                    "failed": 0,
                    "false_positive": 0,
                    "active_kick": 0,
                    "active_auto_ban": 0,
                    "active_warn": 0,
                    "active_observe": 0,
                    "revoked_or_fp": 0,
                    "spam_messages": 0,
                    "unique_banned_targets": 0,
                }
            with self._connection() as conn:
                action_rows = conn.execute(
                    "SELECT action, status, false_positive, COUNT(*) AS cnt "
                    "FROM moderation_actions GROUP BY action, status, false_positive"
                ).fetchall()
                total_actions = 0
                kick_ok = 0
                auto_ban_ok = 0
                auto_warn_ok = 0
                auto_observe_ok = 0
                unwarn_ok = 0
                unkick_ok = 0
                failed = 0
                false_positive = 0
                for row in action_rows:
                    act = str(row["action"] or "")
                    st = str(row["status"] or "")
                    fp = int(row["false_positive"] or 0)
                    cnt = int(row["cnt"] or 0)
                    total_actions += cnt
                    if fp:
                        false_positive += cnt
                    if st == "failed":
                        failed += cnt
                    elif act == "kick":
                        kick_ok += cnt
                    elif act == "auto_ban":
                        kick_ok += cnt
                        auto_ban_ok += cnt
                    elif act == "auto_warn":
                        auto_warn_ok += cnt
                    elif act == "auto_observe":
                        auto_observe_ok += cnt
                    elif act == "unwarn":
                        unwarn_ok += cnt
                    elif act == "unkick":
                        unkick_ok += cnt
                active_kick = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM moderation_actions a "
                        "WHERE a.action IN ('kick', 'auto_ban') AND a.status != 'failed' "
                        f"AND a.false_positive = 0 AND NOT {_UNKICKED_EXISTS_SQL}"
                    ).fetchone()[0]
                    or 0
                )
                active_auto_ban = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM moderation_actions a "
                        "WHERE a.action = 'auto_ban' AND a.status != 'failed' "
                        f"AND a.false_positive = 0 AND NOT {_UNKICKED_EXISTS_SQL}"
                    ).fetchone()[0]
                    or 0
                )
                active_warn = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM moderation_actions a "
                        "WHERE a.action = 'auto_warn' AND a.status != 'failed' "
                        f"AND a.false_positive = 0 AND NOT {_WARN_REVOKED_EXISTS_SQL}"
                    ).fetchone()[0]
                    or 0
                )
                active_observe = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM moderation_actions a "
                        "WHERE a.action = 'auto_observe' AND a.status != 'failed' "
                        "AND a.false_positive = 0"
                    ).fetchone()[0]
                    or 0
                )
                revoked_or_fp = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM moderation_actions a "
                        "WHERE a.false_positive = 1 "
                        "OR (a.action = 'unwarn' AND a.status != 'failed') "
                        f"OR (a.action = 'auto_warn' AND a.status != 'failed' AND {_WARN_REVOKED_EXISTS_SQL})"
                    ).fetchone()[0]
                    or 0
                )
                spam_messages = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM banned_user_messages m "
                        "LEFT JOIN moderation_actions a ON a.id = m.action_id "
                        "WHERE a.id IS NULL OR (a.action IN ('kick', 'auto_ban') AND a.status != 'failed' AND a.false_positive = 0)"
                    ).fetchone()[0]
                    or 0
                )
                unique_targets = int(
                    conn.execute(
                        "SELECT COUNT(DISTINCT a.target_id) FROM moderation_actions a "
                        "WHERE a.action IN ('kick', 'auto_ban') AND a.status != 'failed' "
                        f"AND a.false_positive = 0 AND a.target_id != '' AND NOT {_UNKICKED_EXISTS_SQL}"
                    ).fetchone()[0]
                    or 0
                )
            counts = {
                "all": total_actions,
                "kick": kick_ok,
                "auto_ban": auto_ban_ok,
                "auto_warn": auto_warn_ok,
                "auto_observe": auto_observe_ok,
                "unwarn": unwarn_ok,
                "unkick": unkick_ok,
                "failed": failed,
                "false_positive": false_positive,
                "active_kick": active_kick,
                "active_auto_ban": active_auto_ban,
                "active_warn": active_warn,
                "active_observe": active_observe,
                "revoked_or_fp": revoked_or_fp,
                "spam_messages": spam_messages,
                "unique_banned_targets": unique_targets,
            }
            self._counts_cache = counts
            return dict(counts)

    def record_warning(self, entry: dict[str, Any]) -> int:
        now_ts = _to_float(entry.get("created_ts"), 0.0) or time.time()
        warning_tuple = (
            str(entry.get("created_at") or "").strip(),
            now_ts,
            str(entry.get("chat_id") or "").strip(),
            str(entry.get("chat_title") or "").strip()[:200],
            str(entry.get("target_id") or "").strip(),
            str(entry.get("target_kind") or "user").strip().lower(),
            str(entry.get("target_name") or "").strip()[:200],
            str(entry.get("target_username") or "").strip().lstrip("@")[:120],
            _to_int(entry.get("message_id"), 0),
            str(entry.get("message_text") or "").strip()[:2000],
            str(entry.get("normalized_text") or "").strip()[:1000],
            str(entry.get("detector") or "").strip()[:40],
            max(0.0, min(1.0, _to_float(entry.get("confidence"), 0.0))),
            str(entry.get("category") or "").strip()[:80],
            str(entry.get("reason") or "").strip()[:300],
            _to_int(entry.get("action_id"), 0),
        )
        with self._lock:
            with self._connection() as conn:
                with conn:
                    cursor = conn.execute(_INSERT_WARNING_SQL, warning_tuple)
                    self._counts_cache = None
                    return int(cursor.lastrowid or 0)

    def count_active_warnings(
        self,
        chat_id: str,
        target_id: str,
        *,
        window_days: int = 7,
        now_ts: float | None = None,
    ) -> int:
        c_chat = str(chat_id or "").strip()
        c_target = str(target_id or "").strip()
        if not c_chat or not c_target:
            return 0
        with self._lock:
            if self._missing_disk_db():
                return 0
            with self._connection() as conn:
                if window_days > 0:
                    cutoff = (time.time() if now_ts is None else float(now_ts)) - (float(window_days) * 86400.0)
                    row = conn.execute(
                        "SELECT COUNT(*) FROM moderation_warnings "
                        "WHERE chat_id = ? AND target_id = ? AND revoked = 0 AND created_ts >= ?",
                        (c_chat, c_target, cutoff),
                    ).fetchone()
                else:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM moderation_warnings "
                        "WHERE chat_id = ? AND target_id = ? AND revoked = 0",
                        (c_chat, c_target),
                    ).fetchone()
                return int(row[0] or 0) if row is not None else 0

    def list_active_warnings(
        self,
        chat_id: str,
        target_id: str,
        *,
        window_days: int = 7,
        now_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        c_chat = str(chat_id or "").strip()
        c_target = str(target_id or "").strip()
        if not c_chat or not c_target:
            return []
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                if window_days > 0:
                    cutoff = (time.time() if now_ts is None else float(now_ts)) - (float(window_days) * 86400.0)
                    rows = conn.execute(
                        "SELECT * FROM moderation_warnings "
                        "WHERE chat_id = ? AND target_id = ? AND revoked = 0 AND created_ts >= ? "
                        "ORDER BY created_ts DESC, id DESC",
                        (c_chat, c_target, cutoff),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM moderation_warnings "
                        "WHERE chat_id = ? AND target_id = ? AND revoked = 0 "
                        "ORDER BY created_ts DESC, id DESC",
                        (c_chat, c_target),
                    ).fetchall()
                return [_warning_row_to_dict(row) for row in rows]

    def revoke_target_warnings(
        self,
        chat_id: str,
        target_id: str,
        *,
        revoked_at: str = "",
        revoked_reason: str = "",
    ) -> int:
        c_chat = str(chat_id or "").strip()
        c_target = str(target_id or "").strip()
        if not c_chat or not c_target:
            return 0
        with self._lock:
            if self._missing_disk_db():
                return 0
            with self._connection() as conn:
                with conn:
                    cur = conn.execute(
                        "UPDATE moderation_warnings "
                        "SET revoked = 1, revoked_at = ?, revoked_reason = ? "
                        "WHERE chat_id = ? AND target_id = ? AND revoked = 0",
                        (
                            str(revoked_at or "").strip(),
                            str(revoked_reason or "").strip()[:300],
                            c_chat,
                            c_target,
                        ),
                    )
                    revoked_count = int(cur.rowcount or 0)
                    if revoked_count > 0:
                        self._counts_cache = None
                    return revoked_count

    def mark_action_false_positive(
        self,
        action_id: int,
        *,
        revoked_at: str = "",
        revoked_reason: str = "",
    ) -> dict[str, Any] | None:
        aid = _to_int(action_id, 0)
        if aid <= 0:
            return None
        with self._lock:
            if self._missing_disk_db():
                return None
            with self._connection() as conn:
                row = conn.execute("SELECT * FROM moderation_actions WHERE id = ?", (aid,)).fetchone()
                if row is None:
                    return None
                revoked_warnings = 0
                with conn:
                    conn.execute(
                        "UPDATE moderation_actions SET false_positive = 1 WHERE id = ?",
                        (aid,),
                    )
                    cur = conn.execute(
                        "UPDATE moderation_warnings "
                        "SET revoked = 1, revoked_at = ?, revoked_reason = ? "
                        "WHERE action_id = ? AND revoked = 0",
                        (
                            str(revoked_at or "").strip(),
                            str(revoked_reason or "后台标记误判").strip()[:300],
                            aid,
                        ),
                    )
                    revoked_warnings = int(cur.rowcount or 0)
                updated = conn.execute("SELECT * FROM moderation_actions WHERE id = ?", (aid,)).fetchone()
            self._counts_cache = None
            if updated is None:
                return None
            payload = _action_row_to_dict(updated)
            payload["revoked_warnings"] = revoked_warnings
            return payload

    def latest_warn_for_chat(self, chat_id: str) -> dict[str, Any] | None:
        cleaned = str(chat_id or "").strip()
        if not cleaned:
            return None
        with self._lock:
            if self._missing_disk_db():
                return None
            with self._connection() as conn:
                row = conn.execute(
                    "SELECT * FROM moderation_actions "
                    "WHERE chat_id = ? AND action = 'auto_warn' AND status != 'failed' AND false_positive = 0 "
                    "ORDER BY id DESC LIMIT 1",
                    (cleaned,),
                ).fetchone()
                return _action_row_to_dict(row) if row is not None else None

    def list_confirmed_spam_messages(
        self,
        *,
        chat_id: str = "",
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        """拉取确认有效的已封禁广告发言（自动排除已标误判或封后已解封的账号），供指纹快筛与 AI Few-Shot 参考。"""
        safe_limit = max(1, min(_to_int(limit, 2000), 20_000))
        cleaned_chat = str(chat_id or "").strip()
        where_parts = [
            "a.action IN ('kick', 'auto_ban')",
            "a.status != 'failed'",
            "a.false_positive = 0",
            "NOT EXISTS ("
            "  SELECT 1 FROM moderation_actions u "
            "  WHERE u.chat_id = a.chat_id AND u.target_id = a.target_id "
            "    AND u.action = 'unkick' AND u.status != 'failed' AND u.id > a.id"
            ")",
        ]
        params: list[Any] = []
        if cleaned_chat:
            where_parts.append("m.chat_id = ?")
            params.append(cleaned_chat)
        where_sql = "WHERE " + " AND ".join(where_parts)
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                rows = conn.execute(
                    f"""
                    SELECT m.*, a.category AS action_category, a.reason AS action_reason
                    FROM banned_user_messages m
                    INNER JOIN moderation_actions a ON a.id = m.action_id
                    {where_sql}
                    ORDER BY m.is_trigger DESC, m.id DESC
                    LIMIT ?
                    """,
                    [*params, safe_limit],
                ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = _message_row_to_dict(row)
            item["category"] = str(row["action_category"] or "")
            item["ban_reason"] = str(row["action_reason"] or "")
            results.append(item)
        return results

    def list_false_positive_texts(
        self,
        *,
        chat_id: str = "",
        limit: int = 30,
    ) -> list[str]:
        """拉取近期被管理员标记为误判的正常发言，用于指纹排除与 AI 反例纠偏。"""
        safe_limit = max(1, min(_to_int(limit, 30), 200))
        cleaned_chat = str(chat_id or "").strip()
        where_parts = [
            "a.false_positive = 1",
            "a.detector != 'join_profile'",
            "(a.trigger_text != '' OR m.raw_meta != '{}')",
        ]
        params: list[Any] = []
        if cleaned_chat:
            where_parts.append("a.chat_id = ?")
            params.append(cleaned_chat)
        where_sql = "WHERE " + " AND ".join(where_parts)
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                rows = conn.execute(
                    f"""
                    SELECT a.trigger_text, m.text AS msg_text, m.raw_meta AS msg_raw_meta
                    FROM moderation_actions a
                    LEFT JOIN banned_user_messages m
                      ON m.action_id = a.id AND m.is_trigger = 1
                    {where_sql}
                    ORDER BY a.id DESC
                    LIMIT ?
                    """,
                    [*params, safe_limit * 2],
                ).fetchall()
        seen: set[str] = set()
        texts: list[str] = []

        def _append_candidate(raw_val: Any) -> bool:
            txt = str(raw_val or "").strip()
            if not txt or txt in seen:
                return False
            seen.add(txt)
            texts.append(txt)
            return len(texts) >= safe_limit

        for row in rows:
            meta = _json_loads(row["msg_raw_meta"], {})
            if isinstance(meta, dict):
                ext_txt = str(meta.get("external_reply_text") or "").strip()
                if ext_txt and _append_candidate(ext_txt):
                    break
                contact_name = str(meta.get("contact_name") or "").strip()
                if contact_name and _append_candidate(contact_name):
                    break
            if _append_candidate(row["trigger_text"]):
                break
        return texts

    def list_false_positive_contact_meta(
        self,
        *,
        chat_id: str = "",
        limit: int = 200,
    ) -> list[dict[str, str]]:
        """拉取被标记为误判的名片元数据，确保误判名片的手机号与联系人 ID 从指纹库中排除。"""
        safe_limit = max(1, min(_to_int(limit, 200), 1000))
        cleaned_chat = str(chat_id or "").strip()
        where_parts = ["a.false_positive = 1", "m.raw_meta LIKE '%contact_%'"]
        params: list[Any] = []
        if cleaned_chat:
            where_parts.append("a.chat_id = ?")
            params.append(cleaned_chat)
        where_sql = "WHERE " + " AND ".join(where_parts)
        with self._lock:
            if self._missing_disk_db():
                return []
            with self._connection() as conn:
                rows = conn.execute(
                    f"""
                    SELECT m.raw_meta
                    FROM moderation_actions a
                    INNER JOIN banned_user_messages m ON m.action_id = a.id
                    {where_sql}
                    ORDER BY a.id DESC, m.id DESC
                    LIMIT ?
                    """,
                    [*params, safe_limit],
                ).fetchall()
        items: list[dict[str, str]] = []
        for row in rows:
            meta = _json_loads(row["raw_meta"], {})
            if not isinstance(meta, dict):
                continue
            phone = str(meta.get("contact_phone") or "").strip()
            uid = str(meta.get("contact_user_id") or "").strip()
            name = str(meta.get("contact_name") or "").strip()
            if phone or uid or name:
                items.append({"contact_phone": phone, "contact_user_id": uid, "contact_name": name})
        return items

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
                    "WHERE chat_id = ? AND action IN ('kick', 'auto_ban') AND status != 'failed' "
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
        if normalized_filter not in {
            "all",
            "kick",
            "auto_ban",
            "warn",
            "observe",
            "unkick",
            "false_positive",
            "failed",
        }:
            normalized_filter = "all"
        cleaned_query = str(query or "").strip()

        where_parts: list[str] = []
        params: list[Any] = []
        if normalized_filter == "failed":
            where_parts.append("a.status = 'failed'")
        elif normalized_filter == "kick":
            where_parts.append(
                "a.action IN ('kick', 'auto_ban') AND a.status != 'failed' "
                f"AND a.false_positive = 0 AND NOT {_UNKICKED_EXISTS_SQL}"
            )
        elif normalized_filter == "auto_ban":
            where_parts.append(
                "a.action = 'auto_ban' AND a.status != 'failed' "
                f"AND a.false_positive = 0 AND NOT {_UNKICKED_EXISTS_SQL}"
            )
        elif normalized_filter == "warn":
            where_parts.append(
                "a.action = 'auto_warn' AND a.status != 'failed' "
                f"AND a.false_positive = 0 AND NOT {_WARN_REVOKED_EXISTS_SQL}"
            )
        elif normalized_filter == "observe":
            where_parts.append(
                "a.action = 'auto_observe' AND a.status != 'failed' AND a.false_positive = 0"
            )
        elif normalized_filter == "unkick":
            where_parts.append("a.action = 'unkick' AND a.status != 'failed'")
        elif normalized_filter == "false_positive":
            where_parts.append(
                "("
                "a.false_positive = 1 "
                "OR (a.action = 'unwarn' AND a.status != 'failed') "
                f"OR (a.action = 'auto_warn' AND a.status != 'failed' AND {_WARN_REVOKED_EXISTS_SQL})"
                ")"
            )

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
                "a.category LIKE ? ESCAPE '\\' OR "
                "a.detector LIKE ? ESCAPE '\\' OR "
                "EXISTS ("
                "  SELECT 1 FROM banned_user_messages m "
                "  WHERE m.action_id = a.id AND ("
                "    m.text LIKE ? ESCAPE '\\' OR m.extracted_links LIKE ? ESCAPE '\\' OR m.raw_meta LIKE ? ESCAPE '\\'"
                "  )"
                ")"
                ")"
            )
            params.extend([like] * 13)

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
                    f"SELECT a.*, "
                    f"CASE WHEN a.action IN ('kick', 'auto_ban') AND a.status != 'failed' AND {_UNKICKED_EXISTS_SQL} THEN 1 ELSE 0 END AS is_unkicked, "
                    f"CASE WHEN a.action = 'auto_warn' AND a.status != 'failed' AND (a.false_positive = 1 OR {_WARN_REVOKED_EXISTS_SQL}) THEN 1 ELSE 0 END AS is_revoked "
                    f"FROM moderation_actions a {where_sql} "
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
        """导出被封禁广告账号的去重发言样本（按最新在前，自动排除误判），供后续自动禁言规则/模型训练使用。"""
        safe_limit = max(1, min(_to_int(limit, 50_000), 200_000))
        cleaned_chat = str(chat_id or "").strip()
        where_parts = [
            "(a.id IS NULL OR (a.action IN ('kick', 'auto_ban') AND a.status != 'failed' AND a.false_positive = 0))"
        ]
        params: list[Any] = []
        if cleaned_chat:
            where_parts.append("m.chat_id = ?")
            params.append(cleaned_chat)
        where_sql = "WHERE " + " AND ".join(where_parts)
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
                        a.category AS ban_category,
                        a.detector AS ban_detector,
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
            item["category"] = str(row["ban_category"] or "")
            item["detector"] = str(row["ban_detector"] or "")
            item["target_is_bot"] = bool(row["target_is_bot"])
            item["target_is_scam"] = bool(row["target_is_scam"])
            item["target_is_fake"] = bool(row["target_is_fake"])
            samples.append(item)
            if len(samples) >= safe_limit:
                break
        return samples
