from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from telegram_bot.config import ChatHistoryConfig

logger = logging.getLogger(__name__)

_UPSERT_MESSAGE_SQL = """
INSERT INTO chat_messages (
    chat_id,
    message_id,
    sender_id,
    sent_at,
    edited_at,
    text,
    is_outgoing,
    reply_to_message_id,
    first_seen_at,
    last_seen_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(chat_id, message_id) DO UPDATE SET
    sender_id = COALESCE(excluded.sender_id, chat_messages.sender_id),
    sent_at = COALESCE(excluded.sent_at, chat_messages.sent_at),
    edited_at = COALESCE(excluded.edited_at, chat_messages.edited_at),
    text = excluded.text,
    is_outgoing = excluded.is_outgoing,
    reply_to_message_id = COALESCE(excluded.reply_to_message_id, chat_messages.reply_to_message_id),
    last_seen_at = excluded.last_seen_at
"""


@dataclass(frozen=True)
class StoredChatMessage:
    chat_id: int
    message_id: int
    sender_id: int | None
    sent_at: datetime | None
    edited_at: datetime | None
    text: str
    is_outgoing: bool
    reply_to_message_id: int | None


@dataclass(frozen=True)
class StoredRecalledMessage:
    id: int
    chat_id: int
    message_id: int
    sender_id: int | None
    sender_username: str
    sender_name: str
    sent_at: datetime | None
    recalled_at: datetime | None
    content: str
    media_kind: str
    reply_to_message_id: int | None
    is_outgoing: bool


@dataclass(frozen=True)
class ChatHistoryBackfillState:
    chat_id: int
    last_message_id: int
    is_complete: bool
    scanned_messages: int
    stored_messages: int
    updated_at: datetime | None
    completed_at: datetime | None
    last_error: str


class ChatHistoryStore:
    """SQLite-backed text-only archive for monitored Telegram messages."""

    def __init__(self, config: ChatHistoryConfig, project_root: Path) -> None:
        self.config = config
        configured_path = Path(config.database_path)
        self.path = configured_path if configured_path.is_absolute() else project_root / configured_path
        self._connection: sqlite3.Connection | None = None
        self._read_connection: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._read_lock = threading.RLock()
        self._schema_ready = False
        self._closed = False
        self._sender_profile_cache: dict[int, tuple[str, str, float]] = {}
        self._last_prune_at: float = 0.0

    def record_event(self, event: Any) -> bool:
        if not self.config.enabled:
            return False

        normalized = self._normalize_event(event)
        if normalized is None:
            return False
        chat_id, message_id, values = normalized
        if values is None:
            self.delete_message(chat_id, message_id)
            return False

        sender_profile = _extract_sender_profile(event)
        with self._lock:
            if self._closed:
                return False
            connection = self._connect()
            connection.execute(_UPSERT_MESSAGE_SQL, values)
            if sender_profile is not None:
                self._upsert_sender_profile_locked(connection, *sender_profile)
        return True

    def should_record_media_stub(self, event: Any) -> bool:
        """Fast check for media-only messages that need recall placeholder tracking."""
        if not self.config.enabled or self._closed:
            return False
        nested_message = getattr(event, "message", None)
        message = nested_message if getattr(nested_message, "id", None) is not None else event
        raw = getattr(message, "raw_text", getattr(message, "message", ""))
        if isinstance(raw, str) and raw.strip():
            return False
        if raw and str(raw).strip():
            return False
        return bool(extract_media_placeholder(message))

    def record_media_stub(
        self,
        event: Any,
        *,
        retention_days: int = 7,
    ) -> bool:
        """Record lightweight metadata for a media-only message so recalls can still be traced."""
        if not self.config.enabled:
            return False
        nested_message = getattr(event, "message", None)
        message = nested_message if getattr(nested_message, "id", None) is not None else event
        chat_id = _as_int(getattr(event, "chat_id", getattr(message, "chat_id", None)))
        message_id = _as_int(getattr(message, "id", None))
        if chat_id is None or message_id is None:
            return False
        raw = str(getattr(message, "raw_text", getattr(message, "message", "")) or "").strip()
        if raw:
            return False
        media_kind = extract_media_placeholder(message)
        if not media_kind:
            return False

        sender_id = _as_int(getattr(message, "sender_id", getattr(event, "sender_id", None)))
        sender_profile = _extract_sender_profile(event)
        sender_username = sender_profile[1] if sender_profile is not None else ""
        sender_name = sender_profile[2] if sender_profile is not None else ""
        sent_at = _as_timestamp(getattr(message, "date", None))
        reply_to_message_id = _as_int(getattr(message, "reply_to_msg_id", None))
        is_outgoing = int(bool(getattr(message, "out", getattr(event, "out", False))))
        now = time.time()

        with self._lock:
            if self._closed:
                return False
            connection = self._connect()
            connection.execute(
                """
                INSERT INTO chat_media_stubs (
                    chat_id, message_id, sender_id, sender_username, sender_name,
                    sent_at, media_kind, is_outgoing, reply_to_message_id, seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET
                    sender_id = COALESCE(excluded.sender_id, chat_media_stubs.sender_id),
                    sender_username = CASE WHEN excluded.sender_username != '' THEN excluded.sender_username ELSE chat_media_stubs.sender_username END,
                    sender_name = CASE WHEN excluded.sender_name != '' THEN excluded.sender_name ELSE chat_media_stubs.sender_name END,
                    sent_at = COALESCE(excluded.sent_at, chat_media_stubs.sent_at),
                    media_kind = excluded.media_kind,
                    is_outgoing = excluded.is_outgoing,
                    reply_to_message_id = COALESCE(excluded.reply_to_message_id, chat_media_stubs.reply_to_message_id),
                    seen_at = excluded.seen_at
                """,
                (
                    chat_id,
                    message_id,
                    sender_id,
                    sender_username,
                    sender_name,
                    sent_at,
                    media_kind,
                    is_outgoing,
                    reply_to_message_id,
                    now,
                ),
            )
            if sender_profile is not None:
                self._upsert_sender_profile_locked(connection, *sender_profile)
            self._maybe_prune_locked(connection, media_stub_retention_days=max(1, int(retention_days)))
        return True

    def record_deleted_messages(
        self,
        chat_id: Any,
        deleted_ids: list[Any],
        *,
        ignore_outgoing: bool = True,
        allowed_chat_ids: set[int] | None = None,
        retention_days: int = 30,
        max_records: int = 5000,
    ) -> list[StoredRecalledMessage]:
        """Match deleted message IDs against local archives and persist recall records without deleting originals."""
        if not self.config.enabled or not self.path.exists():
            return []
        unique_ids = list(
            dict.fromkeys(
                parsed
                for value in deleted_ids
                if (parsed := _as_int(value)) is not None and parsed > 0
            )
        )
        if not unique_ids:
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is not None and allowed_chat_ids is not None and numeric_chat_id not in allowed_chat_ids:
            return []

        now = time.time()
        captured: list[StoredRecalledMessage] = []
        with self._lock:
            if self._closed:
                return []
            connection = self._connect()
            candidates = self._lookup_deleted_candidates_locked(
                connection,
                numeric_chat_id,
                unique_ids,
                allowed_chat_ids=allowed_chat_ids,
            )
            if not candidates:
                return []

            connection.execute("BEGIN IMMEDIATE")
            try:
                for item in candidates:
                    if ignore_outgoing and item["is_outgoing"]:
                        continue
                    cursor = connection.execute(
                        """
                        INSERT INTO recalled_messages (
                            chat_id, message_id, sender_id, sender_username, sender_name,
                            sent_at, recalled_at, content, media_kind, reply_to_message_id, is_outgoing
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(chat_id, message_id) DO NOTHING
                        """,
                        (
                            item["chat_id"],
                            item["message_id"],
                            item["sender_id"],
                            item["sender_username"],
                            item["sender_name"],
                            item["sent_at"],
                            now,
                            item["content"],
                            item["media_kind"],
                            item["reply_to_message_id"],
                            int(bool(item["is_outgoing"])),
                        ),
                    )
                    if cursor.rowcount and cursor.rowcount > 0:
                        captured.append(
                            StoredRecalledMessage(
                                id=int(cursor.lastrowid or 0),
                                chat_id=item["chat_id"],
                                message_id=item["message_id"],
                                sender_id=item["sender_id"],
                                sender_username=item["sender_username"],
                                sender_name=item["sender_name"],
                                sent_at=_from_timestamp(item["sent_at"]),
                                recalled_at=_from_timestamp(now),
                                content=item["content"],
                                media_kind=item["media_kind"],
                                reply_to_message_id=item["reply_to_message_id"],
                                is_outgoing=bool(item["is_outgoing"]),
                            )
                        )
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

            if captured:
                self._maybe_prune_locked(
                    connection,
                    retention_days=max(0, int(retention_days)),
                    max_records=max(100, int(max_records)),
                )
        return captured

    def _lookup_deleted_candidates_locked(
        self,
        connection: sqlite3.Connection,
        numeric_chat_id: int | None,
        unique_ids: list[int],
        *,
        allowed_chat_ids: set[int] | None = None,
    ) -> list[dict[str, Any]]:
        matched: dict[tuple[int, int], dict[str, Any]] = {}
        batch_size = 400
        if numeric_chat_id is not None:
            for start in range(0, len(unique_ids), batch_size):
                batch = unique_ids[start : start + batch_size]
                placeholders = ",".join("?" for _ in batch)
                text_rows = connection.execute(
                    f"""
                    SELECT
                        m.chat_id, m.message_id, m.sender_id, m.sent_at, m.text,
                        m.is_outgoing, m.reply_to_message_id,
                        COALESCE(p.username, ''), COALESCE(p.display_name, '')
                    FROM chat_messages m
                    LEFT JOIN chat_sender_profiles p ON p.sender_id = m.sender_id
                    WHERE m.chat_id = ? AND m.message_id IN ({placeholders})
                    """,
                    (numeric_chat_id, *batch),
                ).fetchall()
                for row in text_rows:
                    key = (int(row[0]), int(row[1]))
                    matched[key] = {
                        "chat_id": int(row[0]),
                        "message_id": int(row[1]),
                        "sender_id": int(row[2]) if row[2] is not None else None,
                        "sent_at": row[3],
                        "content": str(row[4]),
                        "media_kind": "",
                        "is_outgoing": bool(row[5]),
                        "reply_to_message_id": int(row[6]) if row[6] is not None else None,
                        "sender_username": str(row[7] or ""),
                        "sender_name": str(row[8] or ""),
                    }
                stub_rows = connection.execute(
                    f"""
                    SELECT
                        s.chat_id, s.message_id, s.sender_id, s.sent_at, s.media_kind,
                        s.is_outgoing, s.reply_to_message_id,
                        CASE WHEN s.sender_username != '' THEN s.sender_username ELSE COALESCE(p.username, '') END,
                        CASE WHEN s.sender_name != '' THEN s.sender_name ELSE COALESCE(p.display_name, '') END
                    FROM chat_media_stubs s
                    LEFT JOIN chat_sender_profiles p ON p.sender_id = s.sender_id
                    WHERE s.chat_id = ? AND s.message_id IN ({placeholders})
                    """,
                    (numeric_chat_id, *batch),
                ).fetchall()
                for row in stub_rows:
                    key = (int(row[0]), int(row[1]))
                    if key in matched:
                        continue
                    media_kind = str(row[4] or "[媒体]")
                    matched[key] = {
                        "chat_id": int(row[0]),
                        "message_id": int(row[1]),
                        "sender_id": int(row[2]) if row[2] is not None else None,
                        "sent_at": row[3],
                        "content": media_kind,
                        "media_kind": media_kind,
                        "is_outgoing": bool(row[5]),
                        "reply_to_message_id": int(row[6]) if row[6] is not None else None,
                        "sender_username": str(row[7] or ""),
                        "sender_name": str(row[8] or ""),
                    }
            return [matched[(numeric_chat_id, mid)] for mid in unique_ids if (numeric_chat_id, mid) in matched]

        # 普通群/私聊的 UpdateDeleteMessages 不带 chat_id：只匹配非超级群且全局唯一命中的 message_id，避免跨群撞号
        by_msg_id: dict[int, list[dict[str, Any]]] = {}
        for start in range(0, len(unique_ids), batch_size):
            batch = unique_ids[start : start + batch_size]
            placeholders = ",".join("?" for _ in batch)
            text_rows = connection.execute(
                f"""
                SELECT
                    m.chat_id, m.message_id, m.sender_id, m.sent_at, m.text,
                    m.is_outgoing, m.reply_to_message_id,
                    COALESCE(p.username, ''), COALESCE(p.display_name, '')
                FROM chat_messages m
                LEFT JOIN chat_sender_profiles p ON p.sender_id = m.sender_id
                WHERE m.message_id IN ({placeholders}) AND m.chat_id > -1000000000000
                """,
                tuple(batch),
            ).fetchall()
            for row in text_rows:
                cid = int(row[0])
                if allowed_chat_ids is not None and cid not in allowed_chat_ids:
                    continue
                mid = int(row[1])
                by_msg_id.setdefault(mid, []).append(
                    {
                        "chat_id": cid,
                        "message_id": mid,
                        "sender_id": int(row[2]) if row[2] is not None else None,
                        "sent_at": row[3],
                        "content": str(row[4]),
                        "media_kind": "",
                        "is_outgoing": bool(row[5]),
                        "reply_to_message_id": int(row[6]) if row[6] is not None else None,
                        "sender_username": str(row[7] or ""),
                        "sender_name": str(row[8] or ""),
                    }
                )
            stub_rows = connection.execute(
                f"""
                SELECT
                    s.chat_id, s.message_id, s.sender_id, s.sent_at, s.media_kind,
                    s.is_outgoing, s.reply_to_message_id,
                    CASE WHEN s.sender_username != '' THEN s.sender_username ELSE COALESCE(p.username, '') END,
                    CASE WHEN s.sender_name != '' THEN s.sender_name ELSE COALESCE(p.display_name, '') END
                FROM chat_media_stubs s
                LEFT JOIN chat_sender_profiles p ON p.sender_id = s.sender_id
                WHERE s.message_id IN ({placeholders}) AND s.chat_id > -1000000000000
                """,
                tuple(batch),
            ).fetchall()
            for row in stub_rows:
                cid = int(row[0])
                if allowed_chat_ids is not None and cid not in allowed_chat_ids:
                    continue
                mid = int(row[1])
                if any(existing["chat_id"] == cid for existing in by_msg_id.get(mid, ())):
                    continue
                media_kind = str(row[4] or "[媒体]")
                by_msg_id.setdefault(mid, []).append(
                    {
                        "chat_id": cid,
                        "message_id": mid,
                        "sender_id": int(row[2]) if row[2] is not None else None,
                        "sent_at": row[3],
                        "content": media_kind,
                        "media_kind": media_kind,
                        "is_outgoing": bool(row[5]),
                        "reply_to_message_id": int(row[6]) if row[6] is not None else None,
                        "sender_username": str(row[7] or ""),
                        "sender_name": str(row[8] or ""),
                    }
                )
        results: list[dict[str, Any]] = []
        for mid in unique_ids:
            items = by_msg_id.get(mid, [])
            if len(items) == 1:
                results.append(items[0])
        return results

    def upsert_sender_profile(self, sender_id: Any, *, username: str = "", display_name: str = "") -> None:
        if not self.config.enabled:
            return
        numeric_sender_id = _as_int(sender_id)
        if numeric_sender_id is None:
            return
        clean_username = str(username or "").strip().lstrip("@")
        clean_name = str(display_name or "").strip()
        if not clean_username and not clean_name:
            return
        with self._lock:
            if self._closed:
                return
            connection = self._connect()
            self._upsert_sender_profile_locked(connection, numeric_sender_id, clean_username, clean_name)

    def _upsert_sender_profile_locked(
        self,
        connection: sqlite3.Connection,
        sender_id: int,
        username: str,
        display_name: str,
    ) -> None:
        now = time.time()
        cached = self._sender_profile_cache.get(sender_id)
        if cached is not None and cached[0] == username and cached[1] == display_name and now - cached[2] < 600:
            return
        connection.execute(
            """
            INSERT INTO chat_sender_profiles (sender_id, username, display_name, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sender_id) DO UPDATE SET
                username = CASE WHEN excluded.username != '' THEN excluded.username ELSE chat_sender_profiles.username END,
                display_name = CASE WHEN excluded.display_name != '' THEN excluded.display_name ELSE chat_sender_profiles.display_name END,
                updated_at = excluded.updated_at
            """,
            (sender_id, username, display_name, now),
        )
        if len(self._sender_profile_cache) > 4096:
            self._sender_profile_cache.clear()
        self._sender_profile_cache[sender_id] = (username, display_name, now)

    def _maybe_prune_locked(
        self,
        connection: sqlite3.Connection,
        *,
        retention_days: int = 30,
        max_records: int = 5000,
        media_stub_retention_days: int = 7,
    ) -> None:
        now = time.time()
        if now - self._last_prune_at < 3600:
            return
        self._last_prune_at = now
        self._prune_locked(
            connection,
            retention_days=retention_days,
            max_records=max_records,
            media_stub_retention_days=media_stub_retention_days,
        )

    def prune_recalled_records(
        self,
        *,
        retention_days: int = 30,
        max_records: int = 5000,
        media_stub_retention_days: int = 7,
    ) -> None:
        if not self.config.enabled or not self.path.exists():
            return
        with self._lock:
            if self._closed:
                return
            self._prune_locked(
                self._connect(),
                retention_days=retention_days,
                max_records=max_records,
                media_stub_retention_days=media_stub_retention_days,
            )

    def _prune_locked(
        self,
        connection: sqlite3.Connection,
        *,
        retention_days: int = 30,
        max_records: int = 5000,
        media_stub_retention_days: int = 7,
    ) -> None:
        now = time.time()
        if retention_days > 0:
            cutoff = now - retention_days * 86400
            connection.execute("DELETE FROM recalled_messages WHERE recalled_at < ?", (cutoff,))
        if max_records > 0:
            connection.execute(
                """
                DELETE FROM recalled_messages
                WHERE id NOT IN (
                    SELECT id FROM recalled_messages ORDER BY recalled_at DESC, id DESC LIMIT ?
                )
                """,
                (max_records,),
            )
        if media_stub_retention_days > 0:
            stub_cutoff = now - media_stub_retention_days * 86400
            connection.execute("DELETE FROM chat_media_stubs WHERE seen_at < ?", (stub_cutoff,))

    def should_archive_event(self, event: Any) -> bool:
        """Fast pre-check before hopping to a worker thread."""
        if not self.config.enabled or self._closed:
            return False
        nested_message = getattr(event, "message", None)
        message = nested_message if getattr(nested_message, "id", None) is not None else event
        raw = getattr(message, "raw_text", getattr(message, "message", ""))
        if isinstance(raw, str) and raw.strip():
            return True
        if raw and str(raw).strip():
            return True
        return _is_edited_event(event, message)

    def record_events(self, events: list[Any], *, fallback_chat_id: Any = None) -> int:
        """Persist a Telegram history page in one transaction and return text rows stored."""
        if not self.config.enabled or not events:
            return 0

        upserts: list[tuple[Any, ...]] = []
        deletions: list[tuple[int, int]] = []
        sender_profiles: dict[int, tuple[str, str]] = {}
        for event in events:
            profile = _extract_sender_profile(event)
            if profile is not None:
                sid, uname, dname = profile
                prev = sender_profiles.get(sid)
                if prev is None:
                    sender_profiles[sid] = (uname, dname)
                else:
                    sender_profiles[sid] = (uname or prev[0], dname or prev[1])
            normalized = self._normalize_event(event, fallback_chat_id=fallback_chat_id)
            if normalized is None:
                continue
            chat_id, message_id, values = normalized
            if values is None:
                deletions.append((chat_id, message_id))
            else:
                upserts.append(values)

        with self._lock:
            if self._closed:
                return 0
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            try:
                if deletions:
                    connection.executemany(
                        "DELETE FROM chat_messages WHERE chat_id = ? AND message_id = ?",
                        deletions,
                    )
                if upserts:
                    connection.executemany(_UPSERT_MESSAGE_SQL, upserts)
                for sid, (uname, dname) in sender_profiles.items():
                    self._upsert_sender_profile_locked(connection, sid, uname, dname)
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
        return len(upserts)

    def _normalize_event(
        self,
        event: Any,
        *,
        fallback_chat_id: Any = None,
    ) -> tuple[int, int, tuple[Any, ...] | None] | None:
        nested_message = getattr(event, "message", None)
        message = nested_message if getattr(nested_message, "id", None) is not None else event
        chat_id = _as_int(
            getattr(event, "chat_id", getattr(message, "chat_id", fallback_chat_id))
            or fallback_chat_id
        )
        message_id = _as_int(getattr(message, "id", None))
        if chat_id is None or message_id is None:
            return None

        text = str(getattr(message, "raw_text", getattr(message, "message", "")) or "").strip()
        if not text:
            # 仅编辑消息清空文本时删除已有归档；新消息无文字（贴纸/纯图等）直接跳过，避免无效写盘
            if _is_edited_event(event, message):
                return chat_id, message_id, None
            return None
        text = text[: self.config.max_text_length]

        sender_id = _as_int(getattr(message, "sender_id", getattr(event, "sender_id", None)))
        sent_at = _as_timestamp(getattr(message, "date", None))
        edited_at = _as_timestamp(getattr(message, "edit_date", None))
        reply_to_message_id = _as_int(getattr(message, "reply_to_msg_id", None))
        now = time.time()
        return (
            chat_id,
            message_id,
            (
                chat_id,
                message_id,
                sender_id,
                sent_at,
                edited_at,
                text,
                int(bool(getattr(message, "out", False))),
                reply_to_message_id,
                now,
                now,
            ),
        )

    def delete_message(self, chat_id: int, message_id: int) -> None:
        if not self.config.enabled or not self.path.exists():
            return
        with self._lock:
            if self._closed:
                return
            self._connect().execute(
                "DELETE FROM chat_messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )

    def record_chat_migration(
        self,
        old_chat_id: Any,
        new_chat_id: Any,
        *,
        migrated_from_max_id: int | None = None,
    ) -> bool:
        """Record a Telegram basic-group -> supergroup migration mapping."""
        if not self.config.enabled:
            return False
        old_id = _as_int(old_chat_id)
        new_id = _as_int(new_chat_id)
        if old_id is None or new_id is None or old_id == new_id:
            return False
        max_id = _as_int(migrated_from_max_id) if migrated_from_max_id is not None else None
        if max_id is not None and max_id <= 0:
            max_id = None
        now = time.time()
        with self._lock:
            if self._closed:
                return False
            self._connect().execute(
                """
                INSERT INTO chat_migrations (old_chat_id, new_chat_id, migrated_from_max_id, migrated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(old_chat_id) DO UPDATE SET
                    new_chat_id = excluded.new_chat_id,
                    migrated_from_max_id = COALESCE(excluded.migrated_from_max_id, chat_migrations.migrated_from_max_id),
                    migrated_at = excluded.migrated_at
                """,
                (old_id, new_id, max_id, now),
            )
        return True

    def get_migrated_from_chat_ids(self, chat_id: Any) -> list[int]:
        """Return ancestor chat IDs migrated into ``chat_id``, ordered oldest-first."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return []
        with self._read_lock:
            if self._closed:
                return []
            lineage = self._chat_lineage_locked(self._connect_read(), numeric_chat_id)
        return [cid for cid in lineage if cid != numeric_chat_id]

    def resolve_canonical_chat_id(self, chat_id: Any) -> int | None:
        """Follow migration links forward from an old basic group ID to its current supergroup ID."""
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return None
        if not self.config.enabled or not self.path.exists():
            return numeric_chat_id
        with self._read_lock:
            if self._closed:
                return numeric_chat_id
            return self._resolve_canonical_locked(self._connect_read(), numeric_chat_id)

    def _chat_lineage_locked(self, connection: sqlite3.Connection, numeric_chat_id: int) -> list[int]:
        """Return [oldest_ancestor, ..., numeric_chat_id] without cycles."""
        ancestors: list[int] = []
        visited: set[int] = {numeric_chat_id}
        frontier = [numeric_chat_id]
        while frontier:
            current = frontier.pop(0)
            rows = connection.execute(
                """
                SELECT old_chat_id
                FROM chat_migrations
                WHERE new_chat_id = ?
                ORDER BY migrated_at ASC, old_chat_id ASC
                """,
                (current,),
            ).fetchall()
            for row in rows:
                old_id = int(row[0])
                if old_id in visited:
                    continue
                visited.add(old_id)
                ancestors.append(old_id)
                frontier.append(old_id)
        ancestors.reverse()
        ancestors.append(numeric_chat_id)
        return ancestors

    def _resolve_canonical_locked(self, connection: sqlite3.Connection, numeric_chat_id: int) -> int:
        current = numeric_chat_id
        visited: set[int] = {current}
        while True:
            row = connection.execute(
                "SELECT new_chat_id FROM chat_migrations WHERE old_chat_id = ?",
                (current,),
            ).fetchone()
            if row is None or row[0] is None:
                return current
            nxt = int(row[0])
            if nxt in visited:
                return current
            visited.add(nxt)
            current = nxt

    def count_user_messages(self, chat_id: Any, sender_id: Any) -> int:
        """Fast index-backed count of stored text messages for one user in one chat."""
        if not self.config.enabled or not self.path.exists():
            return 0
        numeric_chat_id = _as_int(chat_id)
        numeric_sender_id = _as_int(sender_id)
        if numeric_chat_id is None or numeric_sender_id is None:
            return 0
        with self._read_lock:
            if self._closed:
                return 0
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            if len(lineage) == 1:
                row = conn.execute(
                    "SELECT COUNT(*) FROM chat_messages WHERE chat_id = ? AND sender_id = ?",
                    (numeric_chat_id, numeric_sender_id),
                ).fetchone()
            else:
                placeholders = ",".join("?" for _ in lineage)
                row = conn.execute(
                    f"SELECT COUNT(*) FROM chat_messages WHERE chat_id IN ({placeholders}) AND sender_id = ?",
                    (*lineage, numeric_sender_id),
                ).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def count_user_messages_across_chats(
        self,
        chat_ids: list[Any],
        sender_id: Any,
    ) -> dict[int, int]:
        """Return stored text message counts grouped by chat_id for one user."""
        if not self.config.enabled or not self.path.exists():
            return {}
        numeric_chat_ids = list(
            dict.fromkeys(
                parsed
                for value in chat_ids
                if (parsed := _as_int(value)) is not None
            )
        )
        numeric_sender_id = _as_int(sender_id)
        if not numeric_chat_ids or numeric_sender_id is None:
            return {}
        with self._read_lock:
            if self._closed:
                return {}
            conn = self._connect_read()
            owner_by_member: dict[int, int] = {}
            all_members: list[int] = []
            for cid in numeric_chat_ids:
                for member in self._chat_lineage_locked(conn, cid):
                    if member not in owner_by_member or member != cid:
                        owner_by_member[member] = cid
                    if member not in all_members:
                        all_members.append(member)
            placeholders = ",".join("?" for _ in all_members)
            rows = conn.execute(
                f"""
                SELECT chat_id, COUNT(*)
                FROM chat_messages
                WHERE chat_id IN ({placeholders}) AND sender_id = ?
                GROUP BY chat_id
                """,
                (*all_members, numeric_sender_id),
            ).fetchall()
        counts: dict[int, int] = {}
        for row in rows:
            owner = owner_by_member.get(int(row[0]), int(row[0]))
            counts[owner] = counts.get(owner, 0) + int(row[1])
        return counts

    def get_recalled_messages(
        self,
        chat_id: Any,
        *,
        sender_id: Any = None,
        limit: int = 1,
    ) -> list[StoredRecalledMessage]:
        """Return most recent recalled messages for one chat (optionally filtered by sender)."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return []
        numeric_sender_id = _as_int(sender_id) if sender_id is not None else None
        bounded_limit = max(1, min(int(limit or 1), 100))
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            chat_clause = "r.chat_id = ?" if len(lineage) == 1 else f"r.chat_id IN ({','.join('?' for _ in lineage)})"
            if numeric_sender_id is not None:
                rows = conn.execute(
                    f"""
                    SELECT
                        r.id, r.chat_id, r.message_id, r.sender_id,
                        CASE WHEN r.sender_username != '' THEN r.sender_username ELSE COALESCE(p.username, '') END,
                        CASE WHEN r.sender_name != '' THEN r.sender_name ELSE COALESCE(p.display_name, '') END,
                        r.sent_at, r.recalled_at, r.content, r.media_kind,
                        r.reply_to_message_id, r.is_outgoing
                    FROM recalled_messages r
                    LEFT JOIN chat_sender_profiles p ON p.sender_id = r.sender_id
                    WHERE {chat_clause} AND r.sender_id = ?
                    ORDER BY r.recalled_at DESC, r.id DESC
                    LIMIT ?
                    """,
                    (*lineage, numeric_sender_id, bounded_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT
                        r.id, r.chat_id, r.message_id, r.sender_id,
                        CASE WHEN r.sender_username != '' THEN r.sender_username ELSE COALESCE(p.username, '') END,
                        CASE WHEN r.sender_name != '' THEN r.sender_name ELSE COALESCE(p.display_name, '') END,
                        r.sent_at, r.recalled_at, r.content, r.media_kind,
                        r.reply_to_message_id, r.is_outgoing
                    FROM recalled_messages r
                    LEFT JOIN chat_sender_profiles p ON p.sender_id = r.sender_id
                    WHERE {chat_clause}
                    ORDER BY r.recalled_at DESC, r.id DESC
                    LIMIT ?
                    """,
                    (*lineage, bounded_limit),
                ).fetchall()
        return [
            StoredRecalledMessage(
                id=int(row[0]),
                chat_id=int(row[1]),
                message_id=int(row[2]),
                sender_id=int(row[3]) if row[3] is not None else None,
                sender_username=str(row[4] or ""),
                sender_name=str(row[5] or ""),
                sent_at=_from_timestamp(row[6]),
                recalled_at=_from_timestamp(row[7]),
                content=str(row[8] or ""),
                media_kind=str(row[9] or ""),
                reply_to_message_id=int(row[10]) if row[10] is not None else None,
                is_outgoing=bool(row[11]),
            )
            for row in rows
        ]

    def count_recalled_messages(self, chat_id: Any = None) -> int:
        if not self.config.enabled or not self.path.exists():
            return 0
        numeric_chat_id = _as_int(chat_id) if chat_id is not None else None
        with self._read_lock:
            if self._closed:
                return 0
            conn = self._connect_read()
            if numeric_chat_id is not None:
                lineage = self._chat_lineage_locked(conn, numeric_chat_id)
                if len(lineage) == 1:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM recalled_messages WHERE chat_id = ?",
                        (numeric_chat_id,),
                    ).fetchone()
                else:
                    placeholders = ",".join("?" for _ in lineage)
                    row = conn.execute(
                        f"SELECT COUNT(*) FROM recalled_messages WHERE chat_id IN ({placeholders})",
                        tuple(lineage),
                    ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM recalled_messages"
                ).fetchone()
        return int(row[0]) if row is not None and row[0] is not None else 0

    def get_user_messages(
        self,
        chat_id: Any,
        sender_id: Any,
        limit: int | None = None,
    ) -> list[StoredChatMessage]:
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        numeric_sender_id = _as_int(sender_id)
        if numeric_chat_id is None or numeric_sender_id is None:
            return []
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            # sent_at 为 Unix 时间戳（>0），SQLite 中 NULL 在 DESC 排最后，直接按索引顺序避免临时 B-Tree 排序
            if len(lineage) == 1:
                query = """
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE chat_id = ? AND sender_id = ?
                    ORDER BY sent_at DESC, message_id DESC
                """
                parameters: tuple[Any, ...] = (numeric_chat_id, numeric_sender_id)
            else:
                placeholders = ",".join("?" for _ in lineage)
                rank_cases = " ".join(f"WHEN ? THEN {idx}" for idx in range(len(lineage)))
                query = f"""
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE chat_id IN ({placeholders}) AND sender_id = ?
                    ORDER BY COALESCE(sent_at, 0) DESC, CASE chat_id {rank_cases} ELSE 0 END DESC, message_id DESC
                """
                parameters = (*lineage, numeric_sender_id, *lineage)
            if limit is not None:
                query += " LIMIT ?"
                parameters += (max(1, int(limit)),)
            rows = conn.execute(query, parameters).fetchall()

        messages = [
            StoredChatMessage(
                chat_id=int(row[0]),
                message_id=int(row[1]),
                sender_id=int(row[2]) if row[2] is not None else None,
                sent_at=_from_timestamp(row[3]),
                edited_at=_from_timestamp(row[4]),
                text=str(row[5]),
                is_outgoing=bool(row[6]),
                reply_to_message_id=int(row[7]) if row[7] is not None else None,
            )
            for row in rows
        ]
        messages.reverse()
        return messages

    def get_user_messages_across_chats(
        self,
        chat_ids: list[Any],
        sender_id: Any,
    ) -> list[StoredChatMessage]:
        """Return one user's complete text history across the selected chats."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_ids = list(
            dict.fromkeys(
                parsed
                for value in chat_ids
                if (parsed := _as_int(value)) is not None
            )
        )
        numeric_sender_id = _as_int(sender_id)
        if not numeric_chat_ids or numeric_sender_id is None:
            return []
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            expanded_ids: list[int] = []
            for cid in numeric_chat_ids:
                for member in self._chat_lineage_locked(conn, cid):
                    if member not in expanded_ids:
                        expanded_ids.append(member)
            placeholders = ",".join("?" for _ in expanded_ids)
            query = f"""
                SELECT
                    chat_id,
                    message_id,
                    sender_id,
                    sent_at,
                    edited_at,
                    text,
                    is_outgoing,
                    reply_to_message_id
                FROM chat_messages
                WHERE chat_id IN ({placeholders}) AND sender_id = ?
                ORDER BY sent_at ASC, chat_id ASC, message_id ASC
            """
            rows = conn.execute(
                query,
                (*expanded_ids, numeric_sender_id),
            ).fetchall()
        return [
            StoredChatMessage(
                chat_id=int(row[0]),
                message_id=int(row[1]),
                sender_id=int(row[2]) if row[2] is not None else None,
                sent_at=_from_timestamp(row[3]),
                edited_at=_from_timestamp(row[4]),
                text=str(row[5]),
                is_outgoing=bool(row[6]),
                reply_to_message_id=int(row[7]) if row[7] is not None else None,
            )
            for row in rows
        ]

    def get_recent_chat_messages(
        self,
        chat_id: Any,
        limit: int = 5000,
    ) -> list[StoredChatMessage]:
        """Return recent messages in one chat using the primary key index."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return []
        bounded_limit = max(1, int(limit))
        chunks: list[list[StoredChatMessage]] = []
        remaining = bounded_limit
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            for member_cid in reversed(lineage):
                if remaining <= 0:
                    break
                rows = conn.execute(
                    """
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE chat_id = ?
                    ORDER BY message_id DESC
                    LIMIT ?
                    """,
                    (member_cid, remaining),
                ).fetchall()
                if not rows:
                    continue
                part = [
                    StoredChatMessage(
                        chat_id=int(row[0]),
                        message_id=int(row[1]),
                        sender_id=int(row[2]) if row[2] is not None else None,
                        sent_at=_from_timestamp(row[3]),
                        edited_at=_from_timestamp(row[4]),
                        text=str(row[5]),
                        is_outgoing=bool(row[6]),
                        reply_to_message_id=int(row[7]) if row[7] is not None else None,
                    )
                    for row in rows
                ]
                part.reverse()
                chunks.append(part)
                remaining -= len(part)
        chunks.reverse()
        messages: list[StoredChatMessage] = []
        for part in chunks:
            messages.extend(part)
        return messages

    def get_chat_messages_range(
        self,
        chat_id: Any,
        *,
        min_message_id: int | None = None,
        max_message_id: int | None = None,
        since_ts: float | None = None,
        limit: int = 200,
    ) -> list[StoredChatMessage]:
        """Return chat messages in chronological order using the (chat_id, message_id) PK index."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return []
        bounded_limit = max(1, min(int(limit or 200), 20000))
        min_id = _as_int(min_message_id) if min_message_id is not None else None
        max_id = _as_int(max_message_id) if max_message_id is not None else None

        if min_id is not None:
            clauses = ["chat_id = ?", "message_id >= ?"]
            params: list[Any] = [numeric_chat_id, min_id]
            if max_id is not None:
                clauses.append("message_id < ?")
                params.append(max_id)
            params.append(bounded_limit)
            with self._read_lock:
                if self._closed:
                    return []
                rows = self._connect_read().execute(
                    f"""
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE {' AND '.join(clauses)}
                    ORDER BY message_id ASC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
            return _filter_range_rows(rows, since_ts=since_ts, reverse_rows=False)

        chunks: list[list[StoredChatMessage]] = []
        remaining = bounded_limit
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            for idx, member_cid in enumerate(reversed(lineage)):
                if remaining <= 0:
                    break
                clauses = ["chat_id = ?"]
                params = [member_cid]
                if idx == 0 and max_id is not None:
                    clauses.append("message_id < ?")
                    params.append(max_id)
                params.append(remaining)
                rows = conn.execute(
                    f"""
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE {' AND '.join(clauses)}
                    ORDER BY message_id DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
                if not rows:
                    continue
                hit_since_cutoff = False
                if since_ts is not None:
                    oldest_row_ts = float(rows[-1][3]) if rows[-1][3] is not None else None
                    if oldest_row_ts is not None and oldest_row_ts < since_ts:
                        hit_since_cutoff = True
                part = _filter_range_rows(rows, since_ts=since_ts, reverse_rows=True)
                if part:
                    chunks.append(part)
                    remaining -= len(part)
                if hit_since_cutoff:
                    break
        chunks.reverse()
        messages: list[StoredChatMessage] = []
        for part in chunks:
            messages.extend(part)
        return messages

    def get_sender_profiles(self, sender_ids: list[Any]) -> dict[int, tuple[str, str]]:
        """Batch lookup cached (username, display_name) pairs for sender IDs."""
        if not self.config.enabled or not self.path.exists():
            return {}
        unique_ids = list(
            dict.fromkeys(
                parsed
                for value in sender_ids
                if (parsed := _as_int(value)) is not None
            )
        )
        if not unique_ids:
            return {}
        result: dict[int, tuple[str, str]] = {}
        with self._read_lock:
            if self._closed:
                return {}
            connection = self._connect_read()
            batch_size = 500
            for start in range(0, len(unique_ids), batch_size):
                batch = unique_ids[start : start + batch_size]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"""
                    SELECT sender_id, username, display_name
                    FROM chat_sender_profiles
                    WHERE sender_id IN ({placeholders})
                    """,
                    tuple(batch),
                ).fetchall()
                for row in rows:
                    result[int(row[0])] = (str(row[1] or ""), str(row[2] or ""))
        return result

    def get_active_senders(
        self,
        chat_id: Any,
        *,
        since_ts: float | None = None,
        limit: int = 60,
    ) -> list[dict[str, Any]]:
        """Return most active senders in a chat with cached profile names."""
        if not self.config.enabled or not self.path.exists():
            return []
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return []
        bounded_limit = max(1, min(int(limit or 60), 200))
        with self._read_lock:
            if self._closed:
                return []
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            chat_clause = "m.chat_id = ?" if len(lineage) == 1 else f"m.chat_id IN ({','.join('?' for _ in lineage)})"
            clauses = [chat_clause, "m.sender_id IS NOT NULL"]
            params: list[Any] = list(lineage)
            if since_ts is not None:
                clauses.append("(m.sent_at IS NULL OR m.sent_at >= ?)")
                params.append(float(since_ts))
            where_sql = " AND ".join(clauses)
            params.append(bounded_limit)
            rows = conn.execute(
                f"""
                SELECT
                    m.sender_id,
                    COUNT(*) AS msg_count,
                    COALESCE(p.username, ''),
                    COALESCE(p.display_name, ''),
                    MAX(m.sent_at) AS last_sent_at
                FROM chat_messages m
                LEFT JOIN chat_sender_profiles p ON p.sender_id = m.sender_id
                WHERE {where_sql}
                GROUP BY m.sender_id
                ORDER BY msg_count DESC, last_sent_at DESC
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            sid = int(row[0])
            username = str(row[2] or "").strip().lstrip("@")
            display_name = str(row[3] or "").strip()
            label = display_name or (f"@{username}" if username else f"用户 {sid}")
            items.append(
                {
                    "sender_id": sid,
                    "count": int(row[1] or 0),
                    "username": username,
                    "display_name": display_name,
                    "label": label,
                    "last_sent_at": float(row[4]) if row[4] is not None else None,
                }
            )
        return items

    def resolve_sender_id_by_ref(self, chat_id: Any, ref: str) -> int | None:
        """Resolve a numeric ID, @username, or cached display name against local archive."""
        if not self.config.enabled or not self.path.exists():
            return None
        cleaned = (ref or "").strip()
        if not cleaned:
            return None
        numeric = _as_int(cleaned)
        if numeric is not None:
            return numeric
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return None
        needle = cleaned.lstrip("@").lower()
        with self._read_lock:
            if self._closed:
                return None
            conn = self._connect_read()
            lineage = self._chat_lineage_locked(conn, numeric_chat_id)
            chat_clause = "m.chat_id = ?" if len(lineage) == 1 else f"m.chat_id IN ({','.join('?' for _ in lineage)})"
            row = conn.execute(
                f"""
                SELECT m.sender_id, COUNT(*) AS cnt
                FROM chat_messages m
                JOIN chat_sender_profiles p ON p.sender_id = m.sender_id
                WHERE {chat_clause}
                  AND (LOWER(p.username) = ? OR LOWER(p.display_name) = ?)
                GROUP BY m.sender_id
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (*lineage, needle, needle),
            ).fetchone()
            if row is not None and row[0] is not None:
                return int(row[0])
            row = conn.execute(
                f"""
                SELECT m.sender_id, COUNT(*) AS cnt
                FROM chat_messages m
                JOIN chat_sender_profiles p ON p.sender_id = m.sender_id
                WHERE {chat_clause}
                  AND (LOWER(p.username) LIKE ? OR LOWER(p.display_name) LIKE ?)
                GROUP BY m.sender_id
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (*lineage, f"%{needle}%", f"%{needle}%"),
            ).fetchone()
            if row is not None and row[0] is not None:
                return int(row[0])
        return None

    def get_messages_by_ids(
        self,
        chat_id: Any,
        message_ids: list[int],
    ) -> dict[int, StoredChatMessage]:
        """Batch lookup messages in one chat by primary key."""
        if not self.config.enabled or not self.path.exists():
            return {}
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return {}
        unique_ids = list(
            dict.fromkeys(
                parsed
                for value in message_ids
                if (parsed := _as_int(value)) is not None and parsed > 0
            )
        )
        if not unique_ids:
            return {}
        result: dict[int, StoredChatMessage] = {}
        with self._read_lock:
            if self._closed:
                return {}
            connection = self._connect_read()
            batch_size = 500
            for start in range(0, len(unique_ids), batch_size):
                batch = unique_ids[start : start + batch_size]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"""
                    SELECT
                        chat_id,
                        message_id,
                        sender_id,
                        sent_at,
                        edited_at,
                        text,
                        is_outgoing,
                        reply_to_message_id
                    FROM chat_messages
                    WHERE chat_id = ? AND message_id IN ({placeholders})
                    """,
                    (numeric_chat_id, *batch),
                ).fetchall()
                for row in rows:
                    item = StoredChatMessage(
                        chat_id=int(row[0]),
                        message_id=int(row[1]),
                        sender_id=int(row[2]) if row[2] is not None else None,
                        sent_at=_from_timestamp(row[3]),
                        edited_at=_from_timestamp(row[4]),
                        text=str(row[5]),
                        is_outgoing=bool(row[6]),
                        reply_to_message_id=int(row[7]) if row[7] is not None else None,
                    )
                    result[item.message_id] = item
        return result

    def mark_backfill_started(self, chat_id: Any) -> None:
        numeric_chat_id = _required_int(chat_id, "chat_id")
        now = time.time()
        with self._lock:
            if self._closed:
                return
            self._connect().execute(
                """
                INSERT INTO chat_history_backfill (
                    chat_id, last_message_id, is_complete, scanned_messages,
                    stored_messages, started_at, updated_at, completed_at, last_error
                ) VALUES (?, 0, 0, 0, 0, ?, ?, NULL, '')
                ON CONFLICT(chat_id) DO UPDATE SET
                    is_complete = 0,
                    started_at = excluded.started_at,
                    updated_at = excluded.updated_at,
                    completed_at = NULL,
                    last_error = ''
                """,
                (numeric_chat_id, now, now),
            )

    def update_backfill_progress(
        self,
        chat_id: Any,
        last_message_id: Any,
        *,
        scanned_messages: int,
        stored_messages: int,
    ) -> None:
        numeric_chat_id = _required_int(chat_id, "chat_id")
        numeric_message_id = max(0, _required_int(last_message_id, "last_message_id"))
        now = time.time()
        with self._lock:
            if self._closed:
                return
            self._connect().execute(
                """
                INSERT INTO chat_history_backfill (
                    chat_id, last_message_id, is_complete, scanned_messages,
                    stored_messages, started_at, updated_at, completed_at, last_error
                ) VALUES (?, ?, 0, ?, ?, ?, ?, NULL, '')
                ON CONFLICT(chat_id) DO UPDATE SET
                    last_message_id = MAX(chat_history_backfill.last_message_id, excluded.last_message_id),
                    is_complete = 0,
                    scanned_messages = chat_history_backfill.scanned_messages + excluded.scanned_messages,
                    stored_messages = chat_history_backfill.stored_messages + excluded.stored_messages,
                    updated_at = excluded.updated_at,
                    completed_at = NULL,
                    last_error = ''
                """,
                (
                    numeric_chat_id,
                    numeric_message_id,
                    max(0, int(scanned_messages)),
                    max(0, int(stored_messages)),
                    now,
                    now,
                ),
            )

    def mark_backfill_complete(self, chat_id: Any, last_message_id: Any) -> None:
        numeric_chat_id = _required_int(chat_id, "chat_id")
        numeric_message_id = max(0, _required_int(last_message_id, "last_message_id"))
        now = time.time()
        with self._lock:
            if self._closed:
                return
            self._connect().execute(
                """
                INSERT INTO chat_history_backfill (
                    chat_id, last_message_id, is_complete, scanned_messages,
                    stored_messages, started_at, updated_at, completed_at, last_error
                ) VALUES (?, ?, 1, 0, 0, ?, ?, ?, '')
                ON CONFLICT(chat_id) DO UPDATE SET
                    last_message_id = MAX(chat_history_backfill.last_message_id, excluded.last_message_id),
                    is_complete = 1,
                    updated_at = excluded.updated_at,
                    completed_at = excluded.completed_at,
                    last_error = ''
                """,
                (numeric_chat_id, numeric_message_id, now, now, now),
            )

    def mark_backfill_failed(self, chat_id: Any, error: str) -> None:
        numeric_chat_id = _required_int(chat_id, "chat_id")
        now = time.time()
        with self._lock:
            if self._closed:
                return
            self._connect().execute(
                """
                INSERT INTO chat_history_backfill (
                    chat_id, last_message_id, is_complete, scanned_messages,
                    stored_messages, started_at, updated_at, completed_at, last_error
                ) VALUES (?, 0, 0, 0, 0, ?, ?, NULL, ?)
                ON CONFLICT(chat_id) DO UPDATE SET
                    is_complete = 0,
                    updated_at = excluded.updated_at,
                    completed_at = NULL,
                    last_error = excluded.last_error
                """,
                (numeric_chat_id, now, now, str(error or "")[:1000]),
            )

    def get_backfill_state(self, chat_id: Any) -> ChatHistoryBackfillState | None:
        if not self.config.enabled or not self.path.exists():
            return None
        numeric_chat_id = _as_int(chat_id)
        if numeric_chat_id is None:
            return None
        with self._read_lock:
            if self._closed:
                return None
            row = self._connect_read().execute(
                """
                SELECT chat_id, last_message_id, is_complete, scanned_messages,
                       stored_messages, updated_at, completed_at, last_error
                FROM chat_history_backfill
                WHERE chat_id = ?
                """,
                (numeric_chat_id,),
            ).fetchone()
        if row is None:
            return None
        return ChatHistoryBackfillState(
            chat_id=int(row[0]),
            last_message_id=int(row[1]),
            is_complete=bool(row[2]),
            scanned_messages=int(row[3]),
            stored_messages=int(row[4]),
            updated_at=_from_timestamp(row[5]),
            completed_at=_from_timestamp(row[6]),
            last_error=str(row[7] or ""),
        )

    def close(self) -> None:
        with self._lock:
            with self._read_lock:
                self._closed = True
                if self._read_connection is not None:
                    self._read_connection.close()
                    self._read_connection = None
                if self._connection is not None:
                    self._connection.close()
                    self._connection = None

    def _connect_read(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("Chat history store is closed")
        if self._read_connection is not None:
            return self._read_connection
        if not self._schema_ready:
            with self._lock:
                if self._closed:
                    raise RuntimeError("Chat history store is closed")
                self._connect()
        connection = sqlite3.connect(self.path, timeout=10.0, isolation_level=None, check_same_thread=False)
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA temp_store=MEMORY")
            connection.execute("PRAGMA cache_size=-32768")
            connection.execute("PRAGMA mmap_size=268435456")
        except Exception:
            connection.close()
            raise
        self._read_connection = connection
        return connection

    def _connect(self) -> sqlite3.Connection:
        if self._closed:
            raise RuntimeError("Chat history store is closed")
        if self._connection is not None:
            return self._connection

        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10.0, isolation_level=None, check_same_thread=False)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA temp_store=MEMORY")
            connection.execute("PRAGMA cache_size=-32768")
            connection.execute("PRAGMA mmap_size=268435456")
            connection.execute("PRAGMA journal_size_limit=67108864")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    sender_id INTEGER,
                    sent_at REAL,
                    edited_at REAL,
                    text TEXT NOT NULL,
                    is_outgoing INTEGER NOT NULL DEFAULT 0,
                    reply_to_message_id INTEGER,
                    first_seen_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_messages_sender_time
                ON chat_messages (chat_id, sender_id, sent_at DESC, message_id DESC)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_history_backfill (
                    chat_id INTEGER PRIMARY KEY,
                    last_message_id INTEGER NOT NULL DEFAULT 0,
                    is_complete INTEGER NOT NULL DEFAULT 0,
                    scanned_messages INTEGER NOT NULL DEFAULT 0,
                    stored_messages INTEGER NOT NULL DEFAULT 0,
                    started_at REAL,
                    updated_at REAL NOT NULL,
                    completed_at REAL,
                    last_error TEXT NOT NULL DEFAULT ''
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_sender_profiles (
                    sender_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    display_name TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_media_stubs (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    sender_id INTEGER,
                    sender_username TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    sent_at REAL,
                    media_kind TEXT NOT NULL,
                    is_outgoing INTEGER NOT NULL DEFAULT 0,
                    reply_to_message_id INTEGER,
                    seen_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_media_stubs_seen
                ON chat_media_stubs (seen_at)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS recalled_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    sender_id INTEGER,
                    sender_username TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '',
                    sent_at REAL,
                    recalled_at REAL NOT NULL,
                    content TEXT NOT NULL,
                    media_kind TEXT NOT NULL DEFAULT '',
                    reply_to_message_id INTEGER,
                    is_outgoing INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (chat_id, message_id)
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_recalled_messages_chat_time
                ON recalled_messages (chat_id, recalled_at DESC, id DESC)
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_recalled_messages_chat_sender_time
                ON recalled_messages (chat_id, sender_id, recalled_at DESC, id DESC)
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_migrations (
                    old_chat_id INTEGER PRIMARY KEY,
                    new_chat_id INTEGER NOT NULL,
                    migrated_from_max_id INTEGER,
                    migrated_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_migrations_new_chat
                ON chat_migrations (new_chat_id)
                """
            )
        except Exception:
            connection.close()
            raise
        self._connection = connection
        self._schema_ready = True
        logger.info("Chat history database ready: path=%s", self.path)
        return connection


def _filter_range_rows(
    rows: list[Any],
    *,
    since_ts: float | None,
    reverse_rows: bool,
) -> list[StoredChatMessage]:
    messages: list[StoredChatMessage] = []
    for row in rows:
        sent_ts = float(row[3]) if row[3] is not None else None
        if since_ts is not None and sent_ts is not None and sent_ts < since_ts:
            continue
        messages.append(
            StoredChatMessage(
                chat_id=int(row[0]),
                message_id=int(row[1]),
                sender_id=int(row[2]) if row[2] is not None else None,
                sent_at=_from_timestamp(row[3]),
                edited_at=_from_timestamp(row[4]),
                text=str(row[5]),
                is_outgoing=bool(row[6]),
                reply_to_message_id=int(row[7]) if row[7] is not None else None,
            )
        )
    if reverse_rows:
        messages.reverse()
    return messages


def extract_media_placeholder(message: Any) -> str:
    """Return a lightweight placeholder label for non-text Telegram media without downloading."""
    media = getattr(message, "media", None)
    if media is None:
        return ""
    media_type = type(media).__name__
    if media_type in {"MessageMediaWebPage", "MessageMediaEmpty"}:
        return ""
    if getattr(message, "sticker", None) is not None or "Sticker" in media_type:
        return "[贴纸]"
    if getattr(message, "gif", None) is not None:
        return "[GIF动图]"
    if getattr(message, "voice", None) is not None:
        return "[语音]"
    if getattr(message, "video_note", None) is not None:
        return "[视频消息]"
    if getattr(message, "video", None) is not None:
        return "[视频]"
    if getattr(message, "audio", None) is not None:
        return "[音频]"
    if getattr(message, "photo", None) is not None or "Photo" in media_type:
        return "[图片]"
    if getattr(message, "poll", None) is not None or "Poll" in media_type:
        return "[投票]"
    if getattr(message, "geo", None) is not None or "Geo" in media_type or "Venue" in media_type:
        return "[位置]"
    if getattr(message, "contact", None) is not None or "Contact" in media_type:
        return "[联系人]"
    if getattr(message, "dice", None) is not None or "Dice" in media_type:
        return "[骰子]"
    if getattr(message, "game", None) is not None or "Game" in media_type:
        return "[游戏]"
    document = getattr(message, "document", None) or getattr(media, "document", None)
    if document is not None or "Document" in media_type:
        attributes = getattr(document, "attributes", None) or ()
        for attr in attributes:
            attr_name = type(attr).__name__
            if "Sticker" in attr_name:
                return "[贴纸]"
            if "Animated" in attr_name:
                return "[GIF动图]"
            if "Audio" in attr_name:
                return "[语音]" if bool(getattr(attr, "voice", False)) else "[音频]"
            if "Video" in attr_name:
                return "[视频消息]" if bool(getattr(attr, "round_message", False)) else "[视频]"
        mime = str(getattr(document, "mime_type", "") or "").lower()
        if mime.startswith("image/"):
            return "[图片]"
        if mime.startswith("video/"):
            return "[视频]"
        if mime.startswith("audio/"):
            return "[音频]"
        return "[文件]"
    return "[媒体]"


def _extract_sender_profile(event: Any) -> tuple[int, str, str] | None:
    nested_message = getattr(event, "message", None)
    message = nested_message if getattr(nested_message, "id", None) is not None else event
    sender_id = _as_int(getattr(message, "sender_id", getattr(event, "sender_id", None)))
    if sender_id is None:
        return None
    sender = getattr(message, "sender", None) or getattr(event, "sender", None)
    if sender is None:
        return None
    username = str(getattr(sender, "username", "") or "").strip().lstrip("@")
    first_name = str(getattr(sender, "first_name", "") or "").strip()
    last_name = str(getattr(sender, "last_name", "") or "").strip()
    title = str(getattr(sender, "title", "") or "").strip()
    display_name = " ".join(part for part in (first_name, last_name) if part).strip() or title
    if not username and not display_name:
        return None
    return sender_id, username, display_name


def _is_edited_event(event: Any, message: Any) -> bool:
    return bool(getattr(event, "_tgbot_edited", False) or getattr(message, "edit_date", None) is not None)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _required_int(value: Any, name: str) -> int:
    parsed = _as_int(value)
    if parsed is None:
        raise ValueError(f"{name} must be an integer")
    return parsed


def _as_timestamp(value: Any) -> float | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _from_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
