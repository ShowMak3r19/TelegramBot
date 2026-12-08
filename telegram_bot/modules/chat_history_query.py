from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from telegram_bot.config import (
    ChatHistoryQueryConfig,
    TelegramConfig,
    chat_history_query_config_from_dict,
)
from telegram_bot.persistence import ChatHistoryStore, StoredRecalledMessage
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.telegram_io import (
    TELEGRAM_SAFE_TEXT_LIMIT,
    event_message,
    get_reply_message,
    is_edited_event,
    is_outgoing,
    message_text,
    safe_delete_message,
)

from .base import ModuleCard

logger = logging.getLogger(__name__)

_LIVE_TOKENS = frozenset({"live", "online", "tg", "现查", "实时"})
_ALL_TOKENS = frozenset({"all", "全部", "跨群"})
_SELF_TOKENS = frozenset({"me", "self", "自己", "我"})
_DELIVERY_SAVED_TOKENS = frozenset({"me", "saved", "dm", "pm", "私发", "收藏夹"})
_DELIVERY_GROUP_TOKENS = frozenset({"here", "group", "群发", "本群"})
_TARGET_REF_RE = re.compile(r"^@[A-Za-z0-9_]{3,64}$|^-?\d{5,20}$")
_SMALL_COUNT_RE = re.compile(r"^\d{1,4}$")
_MAX_SINGLE_RECALL_CONTENT_CHARS = 1800
_MAX_MULTI_RECALL_CONTENT_CHARS = 500


@dataclass(frozen=True)
class StatCommand:
    target_ref: str = ""
    force_live: bool = False
    all_groups: bool = False
    target_self: bool = False


@dataclass(frozen=True)
class RecallCommand:
    target_ref: str = ""
    limit: int | None = None
    delivery_override: str = ""


class _FallbackEntity:
    def __init__(self, entity_id: int) -> None:
        self.id = entity_id


class ChatHistoryQueryModule:
    """群聊发言统计（本地优先、未回填现查）与实时防撤回查询模块。"""

    def __init__(
        self,
        card: ModuleCard,
        config: ChatHistoryQueryConfig,
        project_root: Path | None = None,
        chat_history: ChatHistoryStore | None = None,
        telegram_config: TelegramConfig | None = None,
    ) -> None:
        self.card = card
        self.config = config
        self.project_root = project_root
        self.chat_history = chat_history
        self.telegram_config = telegram_config
        self._programmatic_message_checker: Callable[[Any], bool] | None = None
        self._active_messages: set[tuple[str, str]] = set()
        self._stat_queries = 0
        self._recall_queries = 0
        self._recalled_captured = 0
        self._sync_card_config()
        self._refresh_metrics()

    def set_programmatic_message_checker(self, checker: Callable[[Any], bool]) -> None:
        self._programmatic_message_checker = checker

    def should_capture_media_stubs(self) -> bool:
        return bool(self.card.enabled and self.config.capture_media_placeholders)

    async def start(self) -> None:
        self.card.status = "running"
        self._refresh_metrics()

    async def stop(self) -> None:
        self.card.status = "stopped"

    def update_config(self, values: dict[str, Any]) -> None:
        data = values.get("chat_history_query", values)
        if not isinstance(data, dict):
            return
        self.config = chat_history_query_config_from_dict({**asdict(self.config), **data})
        self._sync_card_config()
        self._refresh_metrics()

    async def handle_deleted_event(self, event: Any) -> int:
        if not self.card.enabled or self.chat_history is None or not self.chat_history.config.enabled:
            return 0
        deleted_ids = list(getattr(event, "deleted_ids", None) or [])
        if not deleted_ids:
            return 0
        chat_id = getattr(event, "chat_id", None)
        allowed_ids = self._numeric_monitored_chat_ids()
        captured = await asyncio.to_thread(
            self.chat_history.record_deleted_messages,
            chat_id,
            deleted_ids,
            ignore_outgoing=self.config.recall_ignore_self,
            allowed_chat_ids=allowed_ids if allowed_ids else None,
            retention_days=self.config.recall_retention_days,
            max_records=self.config.recall_max_records,
        )
        if captured:
            self._recalled_captured += len(captured)
            self._refresh_metrics()
            logger.info(
                "Captured recalled messages: chat_id=%s count=%s message_ids=%s",
                captured[0].chat_id,
                len(captured),
                [item.message_id for item in captured[:10]],
            )
        return len(captured)

    async def handle_message(self, event: Any) -> HandlerResult:
        if is_edited_event(event) or not is_outgoing(event):
            return HandlerResult.ignored(self.card.id)

        message = event_message(event)
        if self._is_programmatic_message(message):
            return HandlerResult.ignored(self.card.id)

        text = message_text(message)
        stat_cmd = parse_stat_command(text, self.config)
        recall_cmd = parse_recall_command(text, self.config) if stat_cmd is None else None
        if stat_cmd is None and recall_cmd is None:
            return HandlerResult.ignored(self.card.id)

        msg_key = (str(getattr(message, "chat_id", "")), str(getattr(message, "id", "")))
        if msg_key[1] and msg_key in self._active_messages:
            return HandlerResult.ignored(self.card.id)
        if msg_key[1]:
            self._active_messages.add(msg_key)
        try:
            if stat_cmd is not None:
                return await self._handle_stat_command(event, message, stat_cmd)
            assert recall_cmd is not None
            return await self._handle_recall_command(event, message, recall_cmd)
        finally:
            self._active_messages.discard(msg_key)

    async def _handle_stat_command(
        self,
        event: Any,
        message: Any,
        command: StatCommand,
    ) -> HandlerResult:
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        client = getattr(event, "client", None)
        if client is None or chat_id is None or not hasattr(client, "send_message"):
            return HandlerResult.failed(self.card.id, "Telegram client cannot send messages")

        # 先取出被回复消息，避免删掉指令后无法再调用 message.get_reply_message()
        replied = None
        if not command.target_ref and not command.target_self and getattr(message, "is_reply", False):
            replied = await get_reply_message(message)

        if self.config.delete_command:
            await safe_delete_message(message, "chat_history_stat_command")

        if not command.all_groups and not _is_group_chat_id(chat_id):
            await client.send_message(
                chat_id,
                "发言统计仅支持在群聊中使用（私聊可加 all 查监控群汇总）。",
                link_preview=False,
            )
            return HandlerResult.handled(self.card.id, "stat private chat rejected")

        try:
            target, target_id = await self._resolve_target(
                client,
                target_ref=command.target_ref,
                target_self=command.target_self,
                replied=replied,
            )
        except ValueError as exc:
            await client.send_message(chat_id, f"❌ {exc}", link_preview=False)
            return HandlerResult.handled(self.card.id, "stat target unresolved")

        if target_id is None:
            prefix = (self.config.stat_command_prefixes or ["/stat"])[0]
            await client.send_message(
                chat_id,
                f"请回复某人消息后发送 {prefix}，或使用 {prefix} @用户名（支持附加 live 强制现查、all 查全部监控群）。",
                link_preview=False,
            )
            return HandlerResult.handled(self.card.id, "stat target missing")

        user_label = format_user_label(target, target_id)
        try:
            if command.all_groups:
                rendered = await self._build_all_groups_stat_text(
                    event,
                    client,
                    current_chat_id=chat_id,
                    target=target,
                    target_id=target_id,
                    user_label=user_label,
                    force_live=command.force_live,
                )
            else:
                rendered = await self._build_single_group_stat_text(
                    event,
                    client,
                    chat_id=int(chat_id),
                    target=target,
                    target_id=target_id,
                    user_label=user_label,
                    force_live=command.force_live,
                )
        except Exception as exc:
            logger.exception("Chat history stat failed: chat_id=%s target_id=%s", chat_id, target_id)
            await client.send_message(chat_id, f"❌ 发言统计查询失败：{exc}", link_preview=False)
            return HandlerResult.failed(self.card.id, str(exc))

        # 严格单独发送，不传 reply_to，不回复被统计用户
        await client.send_message(chat_id, rendered, parse_mode="html", link_preview=False)
        self._stat_queries += 1
        self._refresh_metrics()
        logger.info(
            "Chat history stat handled: chat_id=%s target_id=%s all_groups=%s force_live=%s",
            chat_id,
            target_id,
            command.all_groups,
            command.force_live,
        )
        return HandlerResult.handled(
            self.card.id,
            "chat history stat sent",
            {"chat_id": str(chat_id), "target_id": str(target_id)},
        )

    async def _build_single_group_stat_text(
        self,
        event: Any,
        client: Any,
        *,
        chat_id: int,
        target: Any,
        target_id: int,
        user_label: str,
        force_live: bool,
    ) -> str:
        chat_title = await self._resolve_chat_title(event, client, chat_id)
        count, source_label = await self._query_chat_user_count(
            client,
            chat_id=chat_id,
            target=target,
            target_id=target_id,
            force_live=force_live,
        )
        return format_stat_message(
            user_label=user_label,
            entries=[(chat_title, count)],
            source_label=source_label,
        )

    async def _build_all_groups_stat_text(
        self,
        event: Any,
        client: Any,
        *,
        current_chat_id: Any,
        target: Any,
        target_id: int,
        user_label: str,
        force_live: bool,
    ) -> str:
        chat_ids = self._collect_all_stat_chat_ids(current_chat_id)
        if not chat_ids:
            raise RuntimeError("尚未配置监控群组，无法进行跨群统计。")

        local_complete_ids: list[int] = []
        live_ids: list[int] = []
        for cid in chat_ids:
            if not force_live and await self._is_local_backfill_complete(cid):
                local_complete_ids.append(cid)
            else:
                live_ids.append(cid)

        counts_by_chat: dict[int, int] = {}
        used_local = False
        used_live = False
        if local_complete_ids and self.chat_history is not None:
            local_map = await asyncio.to_thread(
                self.chat_history.count_user_messages_across_chats,
                local_complete_ids,
                target_id,
            )
            for cid in local_complete_ids:
                counts_by_chat[cid] = int(local_map.get(cid, 0))
            used_local = True

        for cid in live_ids:
            count, src = await self._query_chat_user_count(
                client,
                chat_id=cid,
                target=target,
                target_id=target_id,
                force_live=True,
                allow_local_fallback=True,
            )
            counts_by_chat[cid] = count
            if src == "现查":
                used_live = True
            else:
                used_local = True

        entries: list[tuple[str, int]] = []
        for cid in chat_ids:
            cnt = counts_by_chat.get(cid, 0)
            if cnt <= 0 and len(chat_ids) > 1:
                continue
            title = await self._resolve_chat_title(
                event if str(cid) == str(current_chat_id) else None,
                client,
                cid,
            )
            entries.append((title, cnt))

        if not entries:
            fallback_cid = chat_ids[0]
            title = await self._resolve_chat_title(
                event if str(fallback_cid) == str(current_chat_id) else None,
                client,
                fallback_cid,
            )
            entries.append((title, 0))
        else:
            entries.sort(key=lambda item: item[1], reverse=True)

        if used_local and used_live:
            source_label = "缓存 + 现查"
        elif used_live:
            source_label = "现查"
        else:
            source_label = "缓存"

        return format_stat_message(
            user_label=user_label,
            entries=entries,
            source_label=source_label,
            include_total=len(entries) > 1,
        )

    async def _query_chat_user_count(
        self,
        client: Any,
        *,
        chat_id: int,
        target: Any,
        target_id: int,
        force_live: bool,
        allow_local_fallback: bool = True,
    ) -> tuple[int, str]:
        if not force_live and await self._is_local_backfill_complete(chat_id):
            assert self.chat_history is not None
            count = await asyncio.to_thread(self.chat_history.count_user_messages, chat_id, target_id)
            return count, "缓存"

        try:
            live_count = await _fetch_live_user_count(client, chat_id, target, target_id)
            if live_count is not None:
                return live_count, "现查"
        except Exception as exc:
            logger.warning(
                "Live user message count failed; chat_id=%s target_id=%s error=%s",
                chat_id,
                target_id,
                exc,
            )

        if allow_local_fallback and self.chat_history is not None and self.chat_history.config.enabled:
            count = await asyncio.to_thread(self.chat_history.count_user_messages, chat_id, target_id)
            return count, "缓存（现查回退）"
        raise RuntimeError("当前无法通过 Telegram 现查且本地聊天库未启用。")

    async def _is_local_backfill_complete(self, chat_id: int) -> bool:
        if self.chat_history is None or not self.chat_history.config.enabled:
            return False
        state = await asyncio.to_thread(self.chat_history.get_backfill_state, chat_id)
        return bool(state is not None and state.is_complete)

    async def _handle_recall_command(
        self,
        event: Any,
        message: Any,
        command: RecallCommand,
    ) -> HandlerResult:
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        client = getattr(event, "client", None)
        if client is None or chat_id is None or not hasattr(client, "send_message"):
            return HandlerResult.failed(self.card.id, "Telegram client cannot send messages")

        replied = None
        if not command.target_ref and getattr(message, "is_reply", False):
            replied = await get_reply_message(message)

        if self.config.delete_command:
            await safe_delete_message(message, "chat_history_recall_command")

        delivery = command.delivery_override or self.config.recall_delivery
        send_target: Any = "me" if delivery == "saved" else chat_id

        if not _is_group_chat_id(chat_id):
            await client.send_message(
                send_target,
                "防撤回查询仅支持在群聊中触发。",
                link_preview=False,
            )
            return HandlerResult.handled(self.card.id, "recall private chat rejected")

        if self.chat_history is None or not self.chat_history.config.enabled:
            await client.send_message(
                send_target,
                "本地聊天归档未启用，无法查询撤回消息。",
                link_preview=False,
            )
            return HandlerResult.handled(self.card.id, "recall store disabled")

        target_id: int | None = None
        target_label = ""
        if command.target_ref or replied is not None:
            try:
                target, resolved_id = await self._resolve_target(
                    client,
                    target_ref=command.target_ref,
                    target_self=False,
                    replied=replied,
                )
            except ValueError as exc:
                await client.send_message(send_target, f"❌ {exc}", link_preview=False)
                return HandlerResult.handled(self.card.id, "recall target unresolved")
            target_id = resolved_id
            if target_id is not None:
                target_label = format_user_label(target, target_id)

        limit = min(
            max(1, command.limit if command.limit is not None else self.config.recall_default_limit),
            self.config.recall_max_limit,
        )
        records = await asyncio.to_thread(
            self.chat_history.get_recalled_messages,
            chat_id,
            sender_id=target_id,
            limit=limit,
        )
        include_chat_title = delivery == "saved"
        chat_title = await self._resolve_chat_title(event, client, int(chat_id)) if include_chat_title else ""

        if not records:
            empty_text = format_recall_empty_message(
                chat_title=chat_title,
                target_label=target_label,
                include_chat_title=include_chat_title,
            )
            await client.send_message(send_target, empty_text, parse_mode="html", link_preview=False)
            return HandlerResult.handled(self.card.id, "recall empty")

        resolved_labels = await self._resolve_recalled_sender_labels(client, records)
        rendered = format_recalled_messages(
            chat_title=chat_title,
            records=records,
            sender_labels=resolved_labels,
            target_label=target_label,
            include_chat_title=include_chat_title,
        )
        await client.send_message(send_target, rendered, parse_mode="html", link_preview=False)
        self._recall_queries += 1
        self._refresh_metrics()
        logger.info(
            "Chat history recall handled: chat_id=%s target_id=%s count=%s delivery=%s",
            chat_id,
            target_id,
            len(records),
            delivery,
        )
        return HandlerResult.handled(
            self.card.id,
            "chat history recall sent",
            {"chat_id": str(chat_id), "count": len(records), "delivery": delivery},
        )

    async def _resolve_recalled_sender_labels(
        self,
        client: Any,
        records: list[StoredRecalledMessage],
    ) -> dict[int, str]:
        labels: dict[int, str] = {}
        missing_ids: list[int] = []
        for record in records:
            if record.sender_id is None:
                continue
            if record.sender_username:
                labels[record.sender_id] = f"@{record.sender_username.lstrip('@')}"
            elif record.sender_name:
                labels[record.sender_id] = record.sender_name
            elif record.sender_id not in missing_ids:
                missing_ids.append(record.sender_id)

        if missing_ids and hasattr(client, "get_entity"):
            for sid in missing_ids[:10]:
                try:
                    entity = await client.get_entity(sid)
                except Exception:
                    continue
                label = format_user_label(entity, sid)
                labels[sid] = label
                username = str(getattr(entity, "username", "") or "").strip().lstrip("@")
                name = _entity_display_name(entity)
                if self.chat_history is not None and (username or name):
                    await asyncio.to_thread(
                        self.chat_history.upsert_sender_profile,
                        sid,
                        username=username,
                        display_name=name,
                    )
        return labels

    async def _resolve_target(
        self,
        client: Any,
        *,
        target_ref: str,
        target_self: bool,
        replied: Any,
    ) -> tuple[Any | None, int | None]:
        if target_self:
            if hasattr(client, "get_me"):
                me = await client.get_me()
                me_id = _entity_id(me)
                if me_id is not None:
                    return me, me_id
            return None, None

        if target_ref:
            lookup: Any = target_ref.strip()
            if re.fullmatch(r"-?\d+", lookup):
                lookup = int(lookup)
            if hasattr(client, "get_entity"):
                try:
                    entity = await client.get_entity(lookup)
                    entity_id = _entity_id(entity)
                    if entity_id is not None:
                        return entity, entity_id
                except Exception as exc:
                    if isinstance(lookup, int):
                        return _FallbackEntity(lookup), lookup
                    raise ValueError(f"找不到目标用户 {target_ref}") from exc
            if isinstance(lookup, int):
                return _FallbackEntity(lookup), lookup
            raise ValueError(f"当前客户端无法解析目标用户 {target_ref}")

        if replied is not None:
            target = getattr(replied, "sender", None)
            if target is None and hasattr(replied, "get_sender"):
                try:
                    target = await replied.get_sender()
                except Exception:
                    logger.warning("Failed to get_sender from replied message")
            replied_sender_id = _as_int(getattr(replied, "sender_id", None))
            if target is None and replied_sender_id is not None and hasattr(client, "get_entity"):
                try:
                    target = await client.get_entity(replied_sender_id)
                except Exception:
                    pass
            if isinstance(replied_sender_id, int) and replied_sender_id < 0:
                target_id = replied_sender_id
            else:
                target_id = _entity_id(target) or replied_sender_id
            if target is None and target_id is not None:
                target = _FallbackEntity(target_id)
            return target, target_id

        return None, None

    async def _resolve_chat_title(self, event: Any | None, client: Any, chat_id: int) -> str:
        if event is not None:
            chat = getattr(event, "chat", None)
            if chat is None and hasattr(event, "get_chat"):
                try:
                    chat = await event.get_chat()
                except Exception:
                    chat = None
            title = _chat_title_from_obj(chat)
            if title:
                return title

        if self.telegram_config is not None:
            meta = self.telegram_config.monitored_group_meta.get(str(chat_id))
            if isinstance(meta, dict):
                title = str(meta.get("title") or "").strip()
                if title:
                    return title

        if client is not None and hasattr(client, "get_entity"):
            try:
                entity = await client.get_entity(chat_id)
                title = _chat_title_from_obj(entity)
                if title:
                    return title
            except Exception:
                pass
        return str(chat_id)

    def _collect_all_stat_chat_ids(self, current_chat_id: Any) -> list[int]:
        ids: list[int] = []
        current_int = _as_int(current_chat_id)
        if current_int is not None and _is_group_chat_id(current_int):
            ids.append(current_int)
        if self.telegram_config is not None:
            for item in self.telegram_config.monitored_groups:
                parsed = _as_int(item)
                if parsed is not None and _is_group_chat_id(parsed) and parsed not in ids:
                    ids.append(parsed)
        return ids

    def _numeric_monitored_chat_ids(self) -> set[int]:
        if self.telegram_config is None:
            return set()
        result: set[int] = set()
        for item in self.telegram_config.monitored_groups:
            parsed = _as_int(item)
            if parsed is not None:
                result.add(parsed)
        return result

    def _is_programmatic_message(self, message: Any) -> bool:
        if self._programmatic_message_checker is None or message is None:
            return False
        try:
            return bool(self._programmatic_message_checker(message))
        except Exception:
            logger.exception("Chat history programmatic message check failed")
            return False

    def _sync_card_config(self) -> None:
        self.card.config = asdict(self.config)

    def _refresh_metrics(self) -> None:
        stored_recalled = 0
        if self.chat_history is not None and self.chat_history.config.enabled:
            try:
                stored_recalled = self.chat_history.count_recalled_messages()
            except Exception:
                stored_recalled = 0
        self.card.metrics = {
            "stat_queries": self._stat_queries,
            "recall_queries": self._recall_queries,
            "recalled_captured": self._recalled_captured,
            "stored_recalled_count": stored_recalled,
        }


def parse_stat_command(text: str, config: ChatHistoryQueryConfig) -> StatCommand | None:
    rest = _strip_command_prefix(text, config.stat_command_prefixes)
    if rest is None:
        return None
    if not rest:
        return StatCommand()

    tokens = rest.split()
    target_ref = ""
    force_live = False
    all_groups = False
    target_self = False
    for token in tokens:
        lower = token.lower()
        if lower in _LIVE_TOKENS:
            force_live = True
        elif lower in _ALL_TOKENS:
            all_groups = True
        elif lower in _SELF_TOKENS:
            target_self = True
        elif _TARGET_REF_RE.fullmatch(token):
            if target_ref:
                return None
            target_ref = token
        else:
            return None
    return StatCommand(
        target_ref=target_ref,
        force_live=force_live,
        all_groups=all_groups,
        target_self=target_self,
    )


def parse_recall_command(text: str, config: ChatHistoryQueryConfig) -> RecallCommand | None:
    rest = _strip_command_prefix(text, config.recall_command_prefixes)
    if rest is None:
        return None
    if not rest:
        return RecallCommand()

    tokens = rest.split()
    target_ref = ""
    limit: int | None = None
    delivery_override = ""
    for token in tokens:
        lower = token.lower()
        if lower in _DELIVERY_SAVED_TOKENS:
            delivery_override = "saved"
        elif lower in _DELIVERY_GROUP_TOKENS:
            delivery_override = "group"
        elif _SMALL_COUNT_RE.fullmatch(token) and 1 <= int(token) <= 9999:
            if limit is not None:
                return None
            limit = int(token)
        elif _TARGET_REF_RE.fullmatch(token):
            if target_ref:
                return None
            target_ref = token
        else:
            return None
    return RecallCommand(
        target_ref=target_ref,
        limit=limit,
        delivery_override=delivery_override,
    )


def format_stat_message(
    *,
    user_label: str,
    entries: list[tuple[str, int]],
    source_label: str,
    include_total: bool = False,
) -> str:
    safe_user = html.escape(user_label, quote=False)
    safe_source = html.escape(source_label, quote=False)
    if len(entries) == 1 and not include_total:
        title, count = entries[0]
        safe_title = html.escape(title, quote=False)
        card_body = (
            f"<b>{safe_user}</b>\n"
            f"{safe_title} · <code>{int(count):,}</code> 条\n"
            f"来源：{safe_source}"
        )
        return f"<b>发言统计</b>\n<blockquote>{card_body}</blockquote>"

    total = 0
    rows: list[str] = []
    for title, count in entries:
        value = int(count)
        total += value
        rows.append(f"• {html.escape(title, quote=False)}：<code>{value:,}</code> 条")
    footer = (
        f"<b>合计</b>：<code>{total:,}</code> 条 · 来源：{safe_source}"
        if include_total and len(entries) > 1
        else f"来源：{safe_source}"
    )
    card_body = f"<b>{safe_user}</b>\n\n" + "\n".join(rows) + f"\n\n{footer}"
    tag = "<blockquote expandable>" if len(entries) > 5 else "<blockquote>"
    header = "<b>发言统计 · 跨群汇总</b>" if include_total and len(entries) > 1 else "<b>发言统计</b>"
    return f"{header}\n{tag}{card_body}</blockquote>"


def format_recall_empty_message(
    *,
    chat_title: str = "",
    target_label: str = "",
    include_chat_title: bool = False,
) -> str:
    header = f"<b>撤回消息 · {html.escape(chat_title, quote=False)}</b>" if include_chat_title and chat_title else "<b>撤回消息</b>"
    if target_label:
        safe_target = html.escape(target_label, quote=False)
        body = (
            f"未找到 <b>{safe_target}</b> 的撤回记录（仅记录模块启用后被删除的消息）。"
            if include_chat_title
            else f"未找到 <b>{safe_target}</b> 在本群的撤回记录（仅记录模块启用后被删除的消息）。"
        )
    else:
        body = (
            "暂无撤回记录（仅记录模块启用后被删除的消息）。"
            if include_chat_title
            else "当前群暂无撤回记录（仅记录模块启用后被删除的消息）。"
        )
    return f"{header}\n<blockquote>{body}</blockquote>"


def format_recalled_messages(
    *,
    chat_title: str,
    records: list[StoredRecalledMessage],
    sender_labels: dict[int, str] | None = None,
    target_label: str = "",
    include_chat_title: bool = False,
) -> str:
    labels = sender_labels or {}
    count = len(records)
    if count == 1:
        record = records[0]
        header = (
            f"<b>撤回消息 · {html.escape(chat_title, quote=False)}</b>"
            if include_chat_title and chat_title
            else "<b>撤回消息</b>"
        )
        sender_text = html.escape(_record_sender_label(record, labels), quote=False)
        time_html = _format_recall_time_html(record.sent_at, record.recalled_at)
        body_html, is_long = _format_recall_content(record, max_chars=_MAX_SINGLE_RECALL_CONTENT_CHARS)
        quote_open = "<blockquote expandable>" if is_long else "<blockquote>"
        return f"{header}\n{quote_open}<b>{sender_text}</b> · {time_html}\n\n{body_html}</blockquote>"

    header_parts = ["最近撤回"]
    if include_chat_title and chat_title:
        header_parts.append(html.escape(chat_title, quote=False))
    if target_label:
        header_parts.append(html.escape(target_label, quote=False))
    header = f"<b>{' · '.join(header_parts)}（{count} 条）</b>"

    per_item_limit = max(80, min(_MAX_MULTI_RECALL_CONTENT_CHARS, (TELEGRAM_SAFE_TEXT_LIMIT - 480) // max(1, count)))
    blocks: list[str] = [header]
    current_len = len(header) + 1
    omitted = 0
    for idx, record in enumerate(records, 1):
        sender_text = html.escape(_record_sender_label(record, labels), quote=False)
        time_html = _format_recall_time_html(record.sent_at, record.recalled_at)
        body_html, is_long = _format_recall_content(record, max_chars=per_item_limit)
        expandable = count >= 3 or is_long
        quote_open = "<blockquote expandable>" if expandable else "<blockquote>"
        block = f"{quote_open}<b>{idx}. {sender_text}</b> · {time_html}\n\n{body_html}</blockquote>"
        block_len = len(block) + 1
        if current_len + block_len > TELEGRAM_SAFE_TEXT_LIMIT - 40:
            omitted = count - idx + 1
            break
        blocks.append(block)
        current_len += block_len
    if omitted > 0:
        blocks.append(f"<i>…其余 {omitted} 条因长度限制已省略</i>")
    return "\n".join(blocks)


async def _fetch_live_user_count(
    client: Any,
    chat_id: int,
    target: Any,
    target_id: int,
) -> int | None:
    if not hasattr(client, "get_messages"):
        return None
    from_peer: Any = target if target is not None and not isinstance(target, _FallbackEntity) else target_id
    result = await client.get_messages(chat_id, from_user=from_peer, limit=0)
    total = getattr(result, "total", None)
    if isinstance(total, int) and total >= 0:
        return total
    if isinstance(result, (list, tuple)):
        return len(result)
    return None


def _strip_command_prefix(text: str, prefixes: list[str]) -> str | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    sorted_prefixes = sorted(
        (prefix.strip() for prefix in prefixes if str(prefix or "").strip()),
        key=len,
        reverse=True,
    )
    cleaned_lower = cleaned.lower()
    for prefix in sorted_prefixes:
        if not cleaned_lower.startswith(prefix.lower()):
            continue
        remainder = cleaned[len(prefix) :]
        if remainder and not remainder[0].isspace():
            continue
        return remainder.strip()
    return None


def format_user_label(target: Any, target_id: Any) -> str:
    username = str(getattr(target, "username", "") or "").strip().lstrip("@")
    if username:
        return f"@{username}"
    display_name = _entity_display_name(target)
    if display_name:
        return display_name
    return f"用户 {target_id}"


def _entity_display_name(entity: Any) -> str:
    if entity is None:
        return ""
    first_name = str(getattr(entity, "first_name", "") or "").strip()
    last_name = str(getattr(entity, "last_name", "") or "").strip()
    full_name = " ".join(part for part in (first_name, last_name) if part).strip()
    if full_name:
        return full_name
    return str(getattr(entity, "title", "") or "").strip()


def _chat_title_from_obj(chat: Any) -> str:
    if chat is None:
        return ""
    title = str(getattr(chat, "title", "") or "").strip()
    if title:
        return title
    username = str(getattr(chat, "username", "") or "").strip().lstrip("@")
    if username:
        return f"@{username}"
    return ""


def _record_sender_label(record: StoredRecalledMessage, resolved_labels: dict[int, str]) -> str:
    if record.sender_id is not None and record.sender_id in resolved_labels:
        return resolved_labels[record.sender_id]
    if record.sender_username:
        return f"@{record.sender_username.lstrip('@')}"
    if record.sender_name:
        return record.sender_name
    if record.sender_id is not None:
        return f"用户 {record.sender_id}"
    return "未知用户"


def _format_recall_content(record: StoredRecalledMessage, *, max_chars: int) -> tuple[str, bool]:
    content = (record.content or "").strip()
    if record.media_kind and content == record.media_kind:
        return f"<i>{html.escape(record.media_kind, quote=False)}（未保存媒体文件）</i>", False
    if len(content) > max_chars:
        content = content[: max_chars - 1] + "…"
    plain = content or "[空内容]"
    is_long = len(plain) > 180 or plain.count("\n") >= 3
    return html.escape(plain, quote=False), is_long


def _format_recall_time_html(sent_at: datetime | None, recalled_at: datetime | None) -> str:
    now_local = datetime.now().astimezone()

    def _fmt(dt: datetime | None) -> str:
        if dt is None:
            return "未知"
        local_dt = dt.astimezone()
        if local_dt.date() == now_local.date():
            return local_dt.strftime("%H:%M:%S")
        return local_dt.strftime("%m-%d %H:%M:%S")

    if sent_at is not None and recalled_at is not None:
        return f"<code>{html.escape(_fmt(sent_at), quote=False)}</code> → <code>{html.escape(_fmt(recalled_at), quote=False)}</code>"
    if recalled_at is not None:
        return f"撤回 <code>{html.escape(_fmt(recalled_at), quote=False)}</code>"
    if sent_at is not None:
        return f"发送 <code>{html.escape(_fmt(sent_at), quote=False)}</code>"
    return "时间未知"


def _entity_id(entity: Any) -> int | None:
    return _as_int(getattr(entity, "id", None))


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _is_group_chat_id(chat_id: Any) -> bool:
    numeric = _as_int(chat_id)
    return numeric is not None and numeric < 0
