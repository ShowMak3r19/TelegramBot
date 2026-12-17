from __future__ import annotations

import asyncio
import logging
from typing import Any

from telegram_bot.config import ChatHistoryConfig, TelegramConfig
from telegram_bot.persistence import ChatHistoryStore

logger = logging.getLogger(__name__)


class ChatHistoryBackfillJob:
    """Resumable, text-only history import for configured Telegram chats."""

    def __init__(
        self,
        config: ChatHistoryConfig,
        telegram_config: TelegramConfig,
        telegram: Any,
        store: ChatHistoryStore,
    ) -> None:
        self.config = config
        self.telegram_config = telegram_config
        self.telegram = telegram
        self.store = store
        self._task: asyncio.Task[None] | None = None
        self._rerun_requested = False
        self.current_chat_id = ""
        self.scanned_messages = 0
        self.stored_messages = 0
        self.last_error = ""
        self.last_error_chat_id = ""

    async def start(self) -> None:
        if not self.config.enabled or not self.config.backfill_enabled:
            logger.info("Chat history backfill disabled by config")
            return
        if not getattr(self.telegram, "connected", False):
            logger.warning("Chat history backfill skipped because Telegram is not connected")
            return
        if self._task is not None and not self._task.done():
            self._rerun_requested = True
            logger.info("Chat history backfill already running; queued follow-up pass")
            return
        groups = self._monitored_groups()
        if not groups:
            logger.info("Chat history backfill skipped because no monitored groups are configured")
            return
        self._rerun_requested = False
        self._task = asyncio.create_task(self._run(), name="chat-history-backfill")
        logger.info("Chat history backfill scheduled: groups=%s", len(groups))

    async def stop(self) -> None:
        self._rerun_requested = False
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        logger.info("Chat history backfill stopped")

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled and self.config.backfill_enabled,
            "running": self._task is not None and not self._task.done(),
            "current_chat_id": self.current_chat_id,
            "scanned_messages": self.scanned_messages,
            "stored_messages": self.stored_messages,
            "last_error": self.last_error,
            "last_error_chat_id": self.last_error_chat_id,
        }

    async def _run(self) -> None:
        try:
            while True:
                self._rerun_requested = False
                groups = self._monitored_groups()
                for chat_id in groups:
                    if not _is_numeric_chat_id(chat_id):
                        logger.warning("Chat history backfill skipped non-numeric chat target: %s", chat_id)
                        continue
                    self.current_chat_id = chat_id
                    try:
                        await self._backfill_chat(chat_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self.last_error = str(exc)
                        self.last_error_chat_id = chat_id
                        try:
                            await asyncio.to_thread(self.store.mark_backfill_failed, chat_id, str(exc))
                        except Exception:
                            logger.exception("Failed to record backfill error state: chat_id=%s", chat_id)
                        logger.exception("Chat history backfill failed: chat_id=%s", chat_id)
                if not self._rerun_requested:
                    break
        finally:
            self.current_chat_id = ""

    async def _backfill_chat(self, chat_id: str) -> None:
        predecessors: list[str] = []
        if chat_id.startswith("-100"):
            stored_ancestors = await asyncio.to_thread(self.store.get_migrated_from_chat_ids, chat_id)
            predecessors = [str(cid) for cid in stored_ancestors]
            if not predecessors and hasattr(self.telegram, "get_migrated_from_chat_id"):
                current_state = await asyncio.to_thread(self.store.get_backfill_state, chat_id)
                if current_state is None:
                    info = await self.telegram.get_migrated_from_chat_id(chat_id)
                    if info is not None:
                        old_chat_id, max_id = info
                        await asyncio.to_thread(
                            self.store.record_chat_migration,
                            old_chat_id,
                            chat_id,
                            migrated_from_max_id=max_id,
                        )
                        predecessors = [old_chat_id]
            for old_chat_id in predecessors:
                await self._backfill_predecessor_if_needed(old_chat_id, chat_id)

        discovered_old = await self._backfill_single_chat(chat_id)
        if discovered_old and discovered_old not in predecessors and discovered_old != chat_id:
            await asyncio.to_thread(self.store.record_chat_migration, discovered_old, chat_id)
            await self._backfill_predecessor_if_needed(discovered_old, chat_id)

    async def _backfill_predecessor_if_needed(self, old_chat_id: str, new_chat_id: str) -> None:
        if not _is_numeric_chat_id(old_chat_id):
            return
        old_state = await asyncio.to_thread(self.store.get_backfill_state, old_chat_id)
        if old_state is not None and old_state.is_complete:
            return
        prev_current = self.current_chat_id
        self.current_chat_id = old_chat_id
        try:
            logger.info(
                "Chat history backfill importing pre-migration group history: old_chat_id=%s -> new_chat_id=%s",
                old_chat_id,
                new_chat_id,
            )
            await self._backfill_single_chat(old_chat_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                await asyncio.to_thread(self.store.mark_backfill_failed, old_chat_id, str(exc))
            except Exception:
                logger.exception("Failed to record predecessor backfill error: chat_id=%s", old_chat_id)
            logger.warning(
                "Pre-migration chat history backfill skipped/failed (continuing supergroup): old_chat_id=%s error=%s",
                old_chat_id,
                exc,
            )
        finally:
            self.current_chat_id = prev_current

    async def _backfill_single_chat(self, chat_id: str) -> str | None:
        state = await asyncio.to_thread(self.store.get_backfill_state, chat_id)
        checkpoint = state.last_message_id if state is not None else 0
        await asyncio.to_thread(self.store.mark_backfill_started, chat_id)
        batch_size = max(1, int(self.config.backfill_batch_size))
        batch: list[Any] = []
        last_message_id = checkpoint
        scanned_for_chat = 0
        stored_for_chat = 0
        discovered_old_chat_id: str | None = None
        logger.info(
            "Chat history backfill started: chat_id=%s min_id=%s batch_size=%s",
            chat_id,
            checkpoint,
            batch_size,
        )

        async for message in self.telegram.iter_history_messages(chat_id, min_id=checkpoint):
            if discovered_old_chat_id is None and chat_id.startswith("-100"):
                discovered_old_chat_id = _migrated_from_chat_id(message)
            batch.append(message)
            message_id = _message_id(message)
            if message_id is not None:
                last_message_id = max(last_message_id, message_id)
            if len(batch) >= batch_size:
                stored = await self._flush_batch(chat_id, batch, last_message_id)
                scanned_for_chat += len(batch)
                stored_for_chat += stored
                batch = []

        if batch:
            stored = await self._flush_batch(chat_id, batch, last_message_id)
            scanned_for_chat += len(batch)
            stored_for_chat += stored

        await asyncio.to_thread(self.store.mark_backfill_complete, chat_id, last_message_id)
        if self.last_error_chat_id == chat_id or not self.last_error_chat_id:
            self.last_error = ""
            self.last_error_chat_id = ""
        logger.info(
            "Chat history backfill completed: chat_id=%s checkpoint=%s scanned=%s stored_text=%s",
            chat_id,
            last_message_id,
            scanned_for_chat,
            stored_for_chat,
        )
        return discovered_old_chat_id

    async def _flush_batch(self, chat_id: str, batch: list[Any], last_message_id: int) -> int:
        stored = await asyncio.to_thread(
            self.store.record_events,
            batch,
            fallback_chat_id=chat_id,
        )
        await asyncio.to_thread(
            self.store.update_backfill_progress,
            chat_id,
            last_message_id,
            scanned_messages=len(batch),
            stored_messages=stored,
        )
        self.scanned_messages += len(batch)
        self.stored_messages += stored
        logger.info(
            "Chat history backfill progress: chat_id=%s checkpoint=%s scanned_total=%s stored_text_total=%s",
            chat_id,
            last_message_id,
            self.scanned_messages,
            self.stored_messages,
        )
        return stored

    def _monitored_groups(self) -> list[str]:
        groups: list[str] = []
        for value in self.telegram_config.monitored_groups:
            chat_id = str(value).strip()
            if chat_id and chat_id not in groups:
                groups.append(chat_id)
        return groups


def _is_numeric_chat_id(value: str) -> bool:
    cleaned = str(value or "").strip()
    return bool(cleaned) and (cleaned.isdigit() or (cleaned.startswith("-") and cleaned[1:].isdigit()))


def _message_id(message: Any) -> int | None:
    try:
        value = int(getattr(message, "id", 0))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if value > 0 else None


def _migrated_from_chat_id(message: Any) -> str | None:
    action = getattr(message, "action", None)
    if action is None or type(action).__name__ != "MessageActionChannelMigrateFrom":
        return None
    raw_old = getattr(action, "chat_id", None)
    try:
        numeric = int(str(raw_old).strip())
    except (TypeError, ValueError):
        return None
    if numeric == 0:
        return None
    return f"-{abs(numeric)}"
