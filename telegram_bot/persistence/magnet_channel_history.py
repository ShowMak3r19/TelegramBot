from __future__ import annotations

import sqlite3
import threading
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS channel_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL DEFAULT '',
    message_id INTEGER NOT NULL DEFAULT 0,
    code TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    is_uncensored INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    push_status TEXT NOT NULL DEFAULT '',
    push_actors TEXT NOT NULL DEFAULT '',
    push_detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_channel_history_msg_id
    ON channel_history (message_id DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_channel_history_status_msg_id
    ON channel_history (status, message_id DESC, id DESC);
"""

_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("push_status", "TEXT NOT NULL DEFAULT ''"),
    ("push_actors", "TEXT NOT NULL DEFAULT ''"),
    ("push_detail", "TEXT NOT NULL DEFAULT ''"),
)

_PUSH_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_channel_history_push_status_msg_id
    ON channel_history (push_status, message_id DESC, id DESC);
"""

_INSERT_SQL = """
INSERT INTO channel_history (
    at,
    message_id,
    code,
    title,
    size,
    is_uncensored,
    status,
    mode,
    url,
    detail,
    push_status,
    push_actors,
    push_detail
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_MODE_SEARCH_LABELS: dict[str, tuple[str, ...]] = {
    "live": ("实时监听", "live"),
    "catchup": ("启动补漏", "catchup"),
    "full": ("全量提取", "full"),
    "rebuild": ("全量重建", "rebuild"),
    "backfill": ("momo 历史", "历史回填", "backfill"),
}

_STATUS_SEARCH_LABELS: dict[str, tuple[str, ...]] = {
    "imported": ("已导入", "成功", "imported"),
    "skipped": ("已跳过", "跳过", "skipped"),
    "failed": ("失败", "failed"),
    "cancelled": ("已取消", "取消", "cancelled"),
}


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


def _entry_row(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (
        str(entry.get("at") or "").strip(),
        _to_int(entry.get("message_id"), 0),
        str(entry.get("code") or "").strip(),
        str(entry.get("title") or "").strip()[:200],
        str(entry.get("size") or "").strip(),
        1 if _to_bool(entry.get("is_uncensored")) else 0,
        str(entry.get("status") or "").strip(),
        str(entry.get("mode") or "").strip(),
        str(entry.get("url") or "").strip(),
        str(entry.get("detail") or "").strip()[:240],
        str(entry.get("push_status") or "").strip()[:32],
        str(entry.get("push_actors") or "").strip()[:160],
        str(entry.get("push_detail") or "").strip()[:240],
    )


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "at": str(row["at"] or ""),
        "message_id": int(row["message_id"] or 0),
        "code": str(row["code"] or ""),
        "title": str(row["title"] or ""),
        "size": str(row["size"] or ""),
        "is_uncensored": bool(row["is_uncensored"]),
        "status": str(row["status"] or ""),
        "mode": str(row["mode"] or ""),
        "url": str(row["url"] or ""),
        "detail": str(row["detail"] or ""),
        "push_status": str(row["push_status"] or ""),
        "push_actors": str(row["push_actors"] or ""),
        "push_detail": str(row["push_detail"] or ""),
    }


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SQL)
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(channel_history)")}
    for col, col_def in _MIGRATION_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE channel_history ADD COLUMN {col} {col_def}")
    conn.executescript(_PUSH_INDEX_SQL)


class ChannelHistoryStore:
    """SQLite 全量频道监控记录存储，支持按消息倒序分页、状态筛选与关键词搜索。"""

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
            _ensure_schema(conn)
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
                _ensure_schema(conn)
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

    def append(self, entries: list[dict[str, Any]]) -> int:
        rows = [_entry_row(item) for item in entries if isinstance(item, dict)]
        if not rows:
            return 0
        with self._lock:
            with self._connection() as conn:
                with conn:
                    conn.executemany(_INSERT_SQL, rows)
            self._counts_cache = None
        return len(rows)

    def migrate_legacy_entries(self, entries: list[dict[str, Any]]) -> int:
        valid = [item for item in entries if isinstance(item, dict)]
        if not valid:
            return 0
        with self._lock:
            if self.counts()["all"] == 0:
                # 旧 state["history"] 按最新在前存储，反转后写入保持插入顺序一致
                return self.append(list(reversed(valid)))
            return self.merge_backfill(valid)

    def merge_backfill(self, items: list[dict[str, Any]]) -> int:
        valid = [item for item in items if isinstance(item, dict)]
        if not valid:
            return 0
        with self._lock:
            with self._connection() as conn:
                existing_ids = {
                    int(row[0])
                    for row in conn.execute("SELECT DISTINCT message_id FROM channel_history WHERE message_id > 0")
                }
                seen: set[int] = set()
                pending: list[dict[str, Any]] = []
                for item in valid:
                    msg_id = _to_int(item.get("message_id"), 0)
                    if msg_id > 0:
                        if msg_id in existing_ids or msg_id in seen:
                            continue
                        seen.add(msg_id)
                    pending.append(item)
                if not pending:
                    return 0
                pending.sort(key=lambda item: (_to_int(item.get("message_id"), 0), str(item.get("at") or "")))
                rows = [_entry_row(item) for item in pending]
                with conn:
                    conn.executemany(_INSERT_SQL, rows)
            self._counts_cache = None
            return len(rows)

    def clear(self) -> None:
        with self._lock:
            with self._connection() as conn:
                with conn:
                    conn.execute("DELETE FROM channel_history")
            self._counts_cache = {"all": 0, "imported": 0, "skipped": 0, "failed": 0, "pushed": 0}

    def _missing_disk_db(self) -> bool:
        return self._conn is None and self.path is not None and not self.path.exists()

    def pushed_message_ids(self, message_ids: Iterable[int]) -> set[int]:
        ids = sorted({_to_int(mid, 0) for mid in message_ids if _to_int(mid, 0) > 0})
        if not ids:
            return set()
        placeholders = ", ".join("?" for _ in ids)
        with self._lock:
            if self._missing_disk_db():
                return set()
            with self._connection() as conn:
                rows = conn.execute(
                    f"SELECT DISTINCT message_id FROM channel_history WHERE push_status = 'pushed' AND message_id IN ({placeholders})",
                    ids,
                ).fetchall()
                return {int(row[0]) for row in rows}

    def update_push_results(self, updates: dict[int, dict[str, str]]) -> int:
        if not updates:
            return 0
        updated = 0
        with self._lock:
            with self._connection() as conn:
                with conn:
                    for raw_mid, info in updates.items():
                        mid = _to_int(raw_mid, 0)
                        if mid <= 0 or not isinstance(info, dict):
                            continue
                        push_status = str(info.get("push_status") or "").strip()[:32]
                        push_actors = str(info.get("push_actors") or "").strip()[:160]
                        push_detail = str(info.get("push_detail") or "").strip()[:240]
                        cursor = conn.execute(
                            """
                            UPDATE channel_history
                            SET push_status = ?, push_actors = ?, push_detail = ?
                            WHERE id = (
                                SELECT id FROM channel_history
                                WHERE message_id = ?
                                ORDER BY id DESC
                                LIMIT 1
                            )
                            """,
                            (push_status, push_actors, push_detail, mid),
                        )
                        updated += int(cursor.rowcount or 0)
            self._counts_cache = None
        return updated

    def counts(self) -> dict[str, int]:
        with self._lock:
            if self._counts_cache is not None:
                return dict(self._counts_cache)
            if self._missing_disk_db():
                return {"all": 0, "imported": 0, "skipped": 0, "failed": 0, "pushed": 0}
            with self._connection() as conn:
                totals = {"all": 0, "imported": 0, "skipped": 0, "failed": 0, "pushed": 0}
                for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM channel_history GROUP BY status"):
                    st = str(row["status"] or "")
                    cnt = int(row["cnt"] or 0)
                    totals["all"] += cnt
                    if st == "imported":
                        totals["imported"] += cnt
                    elif st == "skipped":
                        totals["skipped"] += cnt
                    elif st in {"failed", "cancelled"}:
                        totals["failed"] += cnt
                pushed_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM channel_history WHERE push_status = 'pushed'"
                ).fetchone()
                totals["pushed"] = int(pushed_row["cnt"] or 0) if pushed_row is not None else 0
            self._counts_cache = totals
            return dict(totals)

    def total(self) -> int:
        return self.counts()["all"]

    def query(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        safe_page_size = max(1, min(_to_int(page_size, 20), 200))
        req_page = max(1, _to_int(page, 1))
        status_key = str(status or "all").strip().lower()
        if status_key not in {"all", "imported", "skipped", "failed", "pushed"}:
            status_key = "all"
        q = str(query or "").strip().lower()

        where_clauses: list[str] = []
        params: list[Any] = []

        if status_key == "imported":
            where_clauses.append("status = 'imported'")
        elif status_key == "skipped":
            where_clauses.append("status = 'skipped'")
        elif status_key == "failed":
            where_clauses.append("status IN ('failed', 'cancelled')")
        elif status_key == "pushed":
            where_clauses.append("push_status = 'pushed'")

        if q:
            like_pattern = f"%{_escape_like(q)}%"
            search_parts = [
                "LOWER(code) LIKE ? ESCAPE '\\'",
                "LOWER(title) LIKE ? ESCAPE '\\'",
                "LOWER(at) LIKE ? ESCAPE '\\'",
                "LOWER(detail) LIKE ? ESCAPE '\\'",
                "LOWER(size) LIKE ? ESCAPE '\\'",
                "LOWER(url) LIKE ? ESCAPE '\\'",
                "LOWER(mode) LIKE ? ESCAPE '\\'",
                "LOWER(status) LIKE ? ESCAPE '\\'",
                "LOWER(push_status) LIKE ? ESCAPE '\\'",
                "LOWER(push_actors) LIKE ? ESCAPE '\\'",
                "LOWER(push_detail) LIKE ? ESCAPE '\\'",
                "('#' || CAST(message_id AS TEXT)) LIKE ? ESCAPE '\\'",
            ]
            search_params: list[Any] = [like_pattern] * len(search_parts)

            matched_modes = [
                key
                for key, labels in _MODE_SEARCH_LABELS.items()
                if any(q in label.lower() for label in labels)
            ]
            if matched_modes:
                placeholders = ", ".join("?" for _ in matched_modes)
                search_parts.append(f"mode IN ({placeholders})")
                search_params.extend(matched_modes)

            matched_statuses = [
                key
                for key, labels in _STATUS_SEARCH_LABELS.items()
                if any(q in label.lower() for label in labels)
            ]
            if matched_statuses:
                placeholders = ", ".join("?" for _ in matched_statuses)
                search_parts.append(f"status IN ({placeholders})")
                search_params.extend(matched_statuses)

            if any(q in label for label in ("已推", "已推送", "自动推送", "cd2", "pushed")):
                search_parts.append("push_status = 'pushed'")
            if any(q in label for label in ("推送失败", "推 cd2 失败")):
                search_parts.append("push_status = 'failed'")

            if q in "无码破解":
                search_parts.append("is_uncensored = 1")

            where_clauses.append("(" + " OR ".join(search_parts) + ")")
            params.extend(search_params)

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

        with self._lock:
            counts = self.counts()
            if self._missing_disk_db():
                return {
                    "items": [],
                    "page": 1,
                    "page_size": safe_page_size,
                    "total": 0,
                    "filtered_total": 0,
                    "total_pages": 1,
                    "status": status_key,
                    "query": str(query or "").strip(),
                    "counts": counts,
                }
            with self._connection() as conn:
                if not where_sql:
                    filtered_total = counts["all"]
                else:
                    row = conn.execute(
                        f"SELECT COUNT(*) AS cnt FROM channel_history {where_sql}",
                        params,
                    ).fetchone()
                    filtered_total = int(row["cnt"] or 0) if row is not None else 0

                total_pages = max(1, (filtered_total + safe_page_size - 1) // safe_page_size)
                safe_page = min(req_page, total_pages)
                offset = (safe_page - 1) * safe_page_size

                rows = conn.execute(
                    f"""
                    SELECT at, message_id, code, title, size, is_uncensored, status, mode, url, detail,
                           push_status, push_actors, push_detail
                    FROM channel_history
                    {where_sql}
                    ORDER BY message_id DESC, id DESC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, safe_page_size, offset],
                ).fetchall()
                items = [_row_to_dict(row) for row in rows]

        return {
            "items": items,
            "page": safe_page,
            "page_size": safe_page_size,
            "total": counts["all"],
            "filtered_total": filtered_total,
            "total_pages": total_pages,
            "status": status_key,
            "query": str(query or "").strip(),
            "counts": counts,
        }
