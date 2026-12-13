from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from telegram_bot.config import AIConfig, ChatSummaryConfig, chat_summary_config_from_dict
from telegram_bot.persistence import ChatHistoryStore, StoredChatMessage
from telegram_bot.shared.ai_messages import (
    aclose_anthropic,
    anthropic_create_message,
    build_openai_chat_messages,
    collect_anthropic_text_and_sources,
    collect_chat_completions_text_and_sources,
    is_anthropic_provider,
    is_chat_completions_provider,
    make_async_anthropic_client,
)
from telegram_bot.shared.ai_responses import (
    AsyncOpenAI,
    acquire_async_openai_client,
    build_token_stats,
    collect_response_text_and_sources,
    extract_usage_counts,
    release_async_openai_client,
)
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.telegram_io import (
    TELEGRAM_SAFE_TEXT_LIMIT,
    event_message,
    get_reply_message,
    is_edited_event,
    is_outgoing,
    message_text,
    obj_get,
    safe_delete_message,
    safe_edit_message,
    truncate_text,
)

from .base import ModuleCard

logger = logging.getLogger(__name__)

_DIRECT_TRANSCRIPT_MAX_CHARS = 85_000
_CHUNK_MAX_CHARS = 60_000
_SINGLE_MESSAGE_TEXT_LIMIT = 600
_MAX_EXTRA_REPLY_CONTEXTS = 25
_MAX_LIVE_ENTITY_LOOKUPS = 10
_CHUNK_CONCURRENCY = 3
_EXPANDABLE_THRESHOLD = 420

_COUNT_TOKEN_RE = re.compile(r"^(\d+)(?:条)?$")
_DURATION_TOKEN_RE = re.compile(
    r"^(\d+(?:\.\d+)?)(m|min|mins|分钟|分|h|hr|hrs|hour|hours|小时|时|d|day|days|天)$",
    re.IGNORECASE,
)
_TODAY_TOKEN_RE = re.compile(r"^(?:today|今天|今日)$", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:[a-zA-Z0-9_+-]+)?\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*]\s+(.+)$")

_CHUNK_EXTRACT_SYSTEM_PROMPT = (
    "你是严谨的群聊记录整理员。任务是从给定的一段群聊记录中提炼关键事实、讨论脉络、发言人立场与原话要点，"
    "供后续全局综合分析使用。严格忠于原文，准确区分发言人与回复关系，不得编造记录中未出现的内容。"
    "使用简洁的简体中文要点输出。"
)


@dataclass(frozen=True)
class ChatSummaryCommand:
    scope_kind: str  # "count" | "duration" | "today" | "from_reply"
    limit: int
    duration_seconds: int = 0
    scope_label: str = ""
    question: str = ""
    explicit_scope: bool = False


@dataclass(frozen=True)
class SummaryMessage:
    message_id: int
    sender_id: int | None
    sender_name: str
    sender_username: str
    sent_at: datetime | None
    text: str
    reply_to_message_id: int | None = None
    is_outgoing: bool = False


class ChatSummaryModule:
    def __init__(
        self,
        card: ModuleCard,
        config: ChatSummaryConfig,
        ai_config: AIConfig,
        project_root: Path | None = None,
        chat_history: ChatHistoryStore | None = None,
    ) -> None:
        self.card = card
        self.config = config
        self.ai_config = ai_config
        self.project_root = project_root
        self.chat_history = chat_history
        self.usage_path = self._resolve_path("runtime/data/ai_usage.jsonl")
        self._programmatic_message_checker: Any = None
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._active_messages: set[tuple[str, str]] = set()
        self._sync_card_config()

    def set_programmatic_message_checker(self, checker: Any) -> None:
        self._programmatic_message_checker = checker

    async def start(self) -> None:
        self.card.status = "running"

    async def stop(self) -> None:
        self.card.status = "stopped"
        tasks = list(self._active_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_tasks.clear()

    def update_config(self, values: dict[str, Any]) -> None:
        data = values.get("chat_summary", values)
        if not isinstance(data, dict):
            return
        self.config = chat_summary_config_from_dict({**asdict(self.config), **data})
        self._sync_card_config()

    async def handle_message(self, event: Any) -> HandlerResult:
        if not is_outgoing(event):
            return HandlerResult.ignored(self.card.id)
        if is_edited_event(event):
            return HandlerResult.ignored(self.card.id)

        message = event_message(event)
        if self._programmatic_message_checker is not None and self._programmatic_message_checker(message):
            return HandlerResult.ignored(self.card.id)

        command = extract_chat_summary_command(
            message_text(message or event),
            bool(getattr(message, "is_reply", False)),
            self.config,
        )
        if command is None:
            return HandlerResult.ignored(self.card.id)

        msg_key = (str(getattr(message, "chat_id", "")), str(getattr(message, "id", "")))
        if msg_key[1] and msg_key in self._active_messages:
            return HandlerResult.ignored(self.card.id)
        if msg_key[1]:
            self._active_messages.add(msg_key)
        try:
            return await self._handle_summary_command(event, message, command)
        finally:
            self._active_messages.discard(msg_key)

    async def _handle_summary_command(
        self,
        event: Any,
        message: Any,
        command: ChatSummaryCommand,
    ) -> HandlerResult:
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        client = getattr(event, "client", None)
        if not _is_group_chat_id(chat_id):
            await self._publish_one_shot_notice(event, message, "群聊分析只能在群聊中使用。")
            return HandlerResult.handled(self.card.id, "private chat rejected")

        request_started_at = time.monotonic()
        cmd_message_id = getattr(message, "id", None)
        replied = await get_reply_message(message) if getattr(message, "is_reply", False) else None
        effective_model = self._effective_model()
        mode_title = "群聊分析" if command.question else "群聊总结"

        logger.info(
            "Chat summary command accepted: chat_id=%s message_id=%s scope=%s limit=%s has_question=%s model=%s",
            chat_id,
            cmd_message_id,
            command.scope_kind,
            command.limit,
            bool(command.question),
            effective_model or "(unset)",
        )

        status_message = await self._open_status_message(
            event,
            message,
            format_summary_progress(
                mode_title,
                f"正在读取聊天记录（{command.scope_label}）……",
                question=command.question,
            ),
        )

        try:
            messages, extra_replies, source_label = await self._collect_messages(
                event,
                chat_id,
                cmd_message_id,
                replied,
                command,
            )
            if len(messages) < self.config.min_required_messages:
                await self._update_or_send(
                    event,
                    status_message,
                    format_summary_status(
                        mode_title,
                        f"在指定范围内仅读取到 {len(messages)} 条有效文本消息，"
                        f"至少需要 {self.config.min_required_messages} 条才能进行分析。",
                    ),
                )
                return HandlerResult.handled(self.card.id, "insufficient messages")

            time_span = _format_time_span(messages)
            transcript_lines = build_transcript_lines(messages, extra_replies=extra_replies)
            transcript_text = "\n".join(transcript_lines)
            reply_anchor_text = _format_reply_anchor(replied) if replied is not None and command.explicit_scope else ""

            status_message = await self._update_or_send(
                event,
                status_message,
                format_summary_progress(
                    mode_title,
                    f"已读取 {len(messages)} 条有效消息（{source_label}），正在调用 {effective_model or 'AI 模型'} 分析……",
                    question=command.question,
                    detail=f"时间跨度：{time_span}" if time_span else "",
                ),
            )

            answer, total_tokens, token_stats, chunk_count = await self._analyze_transcript(
                event=event,
                status_message=status_message,
                mode_title=mode_title,
                command=command,
                transcript_lines=transcript_lines,
                transcript_text=transcript_text,
                extra_replies=extra_replies,
                reply_anchor_text=reply_anchor_text,
                message_count=len(messages),
                time_span=time_span,
            )

            elapsed_seconds = time.monotonic() - request_started_at
            rendered = format_summary_result(
                question=command.question,
                answer=answer,
                scope_label=command.scope_label,
                message_count=len(messages),
                time_span=time_span,
                source_label=source_label,
                model=effective_model,
                token_stats=token_stats,
                elapsed_seconds=elapsed_seconds,
                chunk_count=chunk_count,
            )
            await self._update_or_send(event, status_message, rendered)

            self.card.metrics["analyses"] = int(self.card.metrics.get("analyses", 0)) + 1
            self.card.metrics["last_message_count"] = len(messages)
            self.card.metrics["last_model"] = effective_model
            logger.info(
                "Chat summary completed: chat_id=%s message_id=%s messages=%s chunks=%s total_tokens=%s latency_ms=%s",
                chat_id,
                cmd_message_id,
                len(messages),
                chunk_count,
                total_tokens,
                int(elapsed_seconds * 1000),
            )
            return HandlerResult.handled(
                self.card.id,
                "chat summary sent",
                {"messages": len(messages), "chunks": chunk_count},
            )
        except Exception as exc:
            logger.exception(
                "Chat summary failed: chat_id=%s message_id=%s error=%s",
                chat_id,
                cmd_message_id,
                exc,
            )
            self.card.metrics["failures"] = int(self.card.metrics.get("failures", 0)) + 1
            await self._update_or_send(
                event,
                status_message,
                format_summary_status(mode_title, f"分析失败：{truncate_text(str(exc), 420)}"),
            )
            return HandlerResult.handled(self.card.id, "chat summary failed")

    async def _open_status_message(self, event: Any, message: Any, html_text: str) -> Any:
        client = getattr(event, "client", None)
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        if self.config.delete_command:
            deleted = await safe_delete_message(message, "chat_summary_command")
            if deleted and client is not None and hasattr(client, "send_message"):
                return await client.send_message(
                    chat_id,
                    html_text,
                    parse_mode="html",
                    link_preview=False,
                )
        await safe_edit_message(message, html_text, parse_mode="html", link_preview=False)
        return message

    async def _publish_one_shot_notice(self, event: Any, message: Any, notice: str) -> None:
        rendered = format_summary_status("群聊分析", notice)
        client = getattr(event, "client", None)
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        if self.config.delete_command:
            deleted = await safe_delete_message(message, "chat_summary_notice")
            if deleted and client is not None and hasattr(client, "send_message"):
                await client.send_message(chat_id, rendered, parse_mode="html", link_preview=False)
                return
        await safe_edit_message(message, rendered, parse_mode="html", link_preview=False)

    async def _update_or_send(self, event: Any, status_message: Any, rendered: str) -> Any:
        if await safe_edit_message(status_message, rendered, parse_mode="html", link_preview=False):
            return status_message
        client = getattr(event, "client", None)
        chat_id = getattr(status_message, "chat_id", getattr(event, "chat_id", None))
        if client is not None and hasattr(client, "send_message"):
            return await client.send_message(
                chat_id,
                rendered,
                parse_mode="html",
                link_preview=False,
            )
        return status_message

    async def _collect_messages(
        self,
        event: Any,
        chat_id: Any,
        cmd_message_id: int | None,
        replied: Any,
        command: ChatSummaryCommand,
    ) -> tuple[list[SummaryMessage], list[SummaryMessage], str]:
        client = getattr(event, "client", None)
        since_ts = _compute_since_timestamp(command)
        min_message_id = (
            getattr(replied, "id", None)
            if command.scope_kind == "from_reply" and replied is not None
            else None
        )
        fetch_limit = min(self.config.max_limit, max(command.limit, self.config.min_limit))
        # 略微多取几条用于过滤掉指令/空消息后仍满足目标数量
        raw_fetch_limit = min(self.config.max_limit + 40, fetch_limit + 25)

        archived_rows: list[StoredChatMessage] = []
        archived_profiles: dict[int, tuple[str, str]] = {}
        backfill_complete = False
        chat_history_enabled = self.chat_history is not None and bool(self.chat_history.config.enabled)

        if chat_history_enabled and self.chat_history is not None:
            store = self.chat_history

            def _read_local() -> tuple[list[StoredChatMessage], dict[int, tuple[str, str]], bool]:
                rows = store.get_chat_messages_range(
                    chat_id,
                    min_message_id=min_message_id,
                    max_message_id=cmd_message_id,
                    since_ts=since_ts,
                    limit=raw_fetch_limit,
                )
                sender_ids = [row.sender_id for row in rows if row.sender_id is not None]
                profiles = store.get_sender_profiles(sender_ids)
                bf = store.get_backfill_state(chat_id)
                return rows, profiles, bool(bf and bf.is_complete)

            try:
                archived_rows, archived_profiles, backfill_complete = await asyncio.to_thread(_read_local)
            except Exception:
                logger.exception("Chat summary local archive query failed; falling back to Telegram: chat_id=%s", chat_id)

        archived_messages = [
            _summary_message_from_stored(row, archived_profiles)
            for row in archived_rows
            if not _should_skip_message(row.message_id, row.text, cmd_message_id, self.config)
        ]

        needs_live = False
        if client is not None and hasattr(client, "iter_messages"):
            if not archived_messages:
                needs_live = True
            elif command.scope_kind == "count" and len(archived_messages) < fetch_limit and not backfill_complete:
                needs_live = True
            elif command.scope_kind == "from_reply" and min_message_id is not None:
                if archived_messages[0].message_id > min_message_id and not backfill_complete:
                    needs_live = True
            elif command.scope_kind in {"duration", "today"} and since_ts is not None:
                earliest = archived_messages[0].sent_at
                if (
                    len(archived_messages) < fetch_limit
                    and not backfill_complete
                    and (earliest is None or earliest.timestamp() > since_ts + 60)
                ):
                    needs_live = True

        live_messages: list[SummaryMessage] = []
        if needs_live and client is not None:
            live_messages = await _fetch_live_messages(
                client,
                chat_id,
                cmd_message_id=cmd_message_id,
                min_message_id=min_message_id,
                since_ts=since_ts,
                limit=raw_fetch_limit,
                config=self.config,
            )

        merged = _merge_messages(
            archived_messages,
            live_messages,
            limit=fetch_limit,
            from_reply=(command.scope_kind == "from_reply"),
        )
        # 回复起点模式下确保被回复消息本身包含在内（如果它有正文）
        if (
            command.scope_kind == "from_reply"
            and replied is not None
            and getattr(replied, "id", None) is not None
            and all(item.message_id != getattr(replied, "id", None) for item in merged)
        ):
            replied_item = _summary_message_from_live(replied)
            if replied_item is not None and replied_item.text:
                merged = [replied_item, *merged][:fetch_limit]

        merged = await self._enrich_missing_sender_names(client, merged)

        extra_replies: list[SummaryMessage] = []
        if chat_history_enabled and self.chat_history is not None and merged:
            extra_replies = await self._load_external_replies(self.chat_history, chat_id, merged)

        if archived_messages and live_messages:
            source_label = "本地归档+实时补拉"
        elif live_messages:
            source_label = "实时拉取"
        else:
            source_label = "本地归档"
        return merged, extra_replies, source_label

    async def _enrich_missing_sender_names(
        self,
        client: Any,
        messages: list[SummaryMessage],
    ) -> list[SummaryMessage]:
        missing_counts: dict[int, int] = {}
        for item in messages:
            if item.sender_id is not None and not item.sender_name and not item.sender_username:
                missing_counts[item.sender_id] = missing_counts.get(item.sender_id, 0) + 1
        if not missing_counts or client is None or not hasattr(client, "get_entity"):
            return messages

        top_missing = [
            sid
            for sid, _ in sorted(missing_counts.items(), key=lambda pair: pair[1], reverse=True)[
                :_MAX_LIVE_ENTITY_LOOKUPS
            ]
        ]
        resolved: dict[int, tuple[str, str]] = {}
        for sid in top_missing:
            try:
                entity = await client.get_entity(sid)
                username, display_name = _entity_name_parts(entity)
                if username or display_name:
                    resolved[sid] = (username, display_name)
                    if self.chat_history is not None:
                        await asyncio.to_thread(
                            self.chat_history.upsert_sender_profile,
                            sid,
                            username=username,
                            display_name=display_name,
                        )
            except Exception:
                continue
        if not resolved:
            return messages

        updated: list[SummaryMessage] = []
        for item in messages:
            if item.sender_id in resolved and not item.sender_name and not item.sender_username:
                username, display_name = resolved[item.sender_id]
                updated.append(
                    SummaryMessage(
                        message_id=item.message_id,
                        sender_id=item.sender_id,
                        sender_name=display_name,
                        sender_username=username,
                        sent_at=item.sent_at,
                        text=item.text,
                        reply_to_message_id=item.reply_to_message_id,
                        is_outgoing=item.is_outgoing,
                    )
                )
            else:
                updated.append(item)
        return updated

    async def _load_external_replies(
        self,
        store: ChatHistoryStore,
        chat_id: Any,
        messages: list[SummaryMessage],
    ) -> list[SummaryMessage]:
        present_ids = {item.message_id for item in messages}
        missing_counts: dict[int, int] = {}
        for item in messages:
            rid = item.reply_to_message_id
            if rid is not None and rid > 0 and rid not in present_ids:
                missing_counts[rid] = missing_counts.get(rid, 0) + 1
        if not missing_counts:
            return []

        target_ids = [
            rid
            for rid, _ in sorted(missing_counts.items(), key=lambda pair: (pair[1], pair[0]), reverse=True)[
                :_MAX_EXTRA_REPLY_CONTEXTS
            ]
        ]

        def _query() -> list[SummaryMessage]:
            found = store.get_messages_by_ids(chat_id, target_ids)
            if not found:
                return []
            sender_ids = [row.sender_id for row in found.values() if row.sender_id is not None]
            profiles = store.get_sender_profiles(sender_ids)
            rows = sorted(found.values(), key=lambda item: item.message_id)
            return [_summary_message_from_stored(row, profiles) for row in rows if row.text.strip()]

        try:
            return await asyncio.to_thread(_query)
        except Exception:
            logger.debug("Failed to load external reply contexts for chat_summary", exc_info=True)
            return []

    async def _analyze_transcript(
        self,
        *,
        event: Any,
        status_message: Any,
        mode_title: str,
        command: ChatSummaryCommand,
        transcript_lines: list[str],
        transcript_text: str,
        extra_replies: list[SummaryMessage],
        reply_anchor_text: str,
        message_count: int,
        time_span: str,
    ) -> tuple[str, int, str, int]:
        if len(transcript_text) <= _DIRECT_TRANSCRIPT_MAX_CHARS:
            prompt = build_direct_analysis_prompt(
                transcript_text=transcript_text,
                extra_replies=extra_replies,
                question=command.question,
                scope_label=command.scope_label,
                message_count=message_count,
                time_span=time_span,
                reply_anchor_text=reply_anchor_text,
            )
            answer, total_tokens, token_stats = await self._call_ai_with_timeout(prompt, self.config.system_prompt)
            return answer, total_tokens, token_stats, 1

        chunks = split_transcript_chunks(transcript_lines, _CHUNK_MAX_CHARS)
        status_message = await self._update_or_send(
            event,
            status_message,
            format_summary_progress(
                mode_title,
                f"记录较长（{message_count} 条），正在分段提炼（共 {len(chunks)} 段）……",
                question=command.question,
                detail=f"时间跨度：{time_span}" if time_span else "",
            ),
        )
        semaphore = asyncio.Semaphore(_CHUNK_CONCURRENCY)
        chunk_notes: list[str] = [""] * len(chunks)
        chunk_tokens: list[int] = [0] * len(chunks)

        async def _extract_chunk(index: int, chunk_text: str) -> None:
            chunk_prompt = build_chunk_extract_prompt(
                chunk_text=chunk_text,
                chunk_index=index + 1,
                chunk_total=len(chunks),
                question=command.question,
                reply_anchor_text=reply_anchor_text,
            )
            async with semaphore:
                note, used_tokens, _ = await self._call_ai_with_timeout(chunk_prompt, _CHUNK_EXTRACT_SYSTEM_PROMPT)
            chunk_notes[index] = note.strip()
            chunk_tokens[index] = used_tokens

        await asyncio.gather(*(_extract_chunk(idx, chunk) for idx, chunk in enumerate(chunks)))

        await self._update_or_send(
            event,
            status_message,
            format_summary_progress(
                mode_title,
                f"已完成 {len(chunks)} 段提炼，正在综合生成最终分析……",
                question=command.question,
            ),
        )
        reduce_prompt = build_reduce_analysis_prompt(
            chunk_notes=chunk_notes,
            extra_replies=extra_replies,
            question=command.question,
            scope_label=command.scope_label,
            message_count=message_count,
            time_span=time_span,
            reply_anchor_text=reply_anchor_text,
        )
        final_answer, final_tokens, _ = await self._call_ai_with_timeout(reduce_prompt, self.config.system_prompt)
        total_tokens = sum(chunk_tokens) + final_tokens
        token_stats = f"Tokens: {total_tokens:,} (共 {len(chunks) + 1} 次调用)" if total_tokens else ""
        return final_answer, total_tokens, token_stats, len(chunks)

    async def _call_ai_with_timeout(self, prompt: str, system_prompt: str) -> tuple[str, int, str]:
        timeout_seconds = max(5.0, float(self.config.timeout_seconds))
        started_at = time.monotonic()
        task = asyncio.create_task(self._call_ai(prompt, system_prompt))
        self._active_tasks.add(task)
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
            if task in done:
                return await task
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            self._active_tasks.discard(task)

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        protocol = self._protocol_name()
        model = self._effective_model()
        error = f"AI 分析超过 {timeout_seconds:g} 秒，已自动停止。请检查 AI 服务状态或适当调高超时。"
        self._record_ai_usage(protocol, model, False, started_at, error=error)
        raise TimeoutError(error)

    async def _call_ai(self, prompt: str, system_prompt: str) -> tuple[str, int, str]:
        provider = self.ai_config.reply_provider
        model = self._effective_model()
        if not provider.api_key:
            raise ValueError("请先在管理后台的「AI 服务配置」中填写回复服务 API Key。")
        if not model:
            raise ValueError("请先在「AI 服务配置」中填写默认模型，或在「群聊分析」中指定模型。")

        started_at = time.monotonic()
        use_anthropic = is_anthropic_provider(provider.provider_type)
        use_chat_completions = is_chat_completions_provider(provider.provider_type)
        protocol = self._protocol_name()
        response: Any = None
        logger.info(
            "Chat summary AI request started: protocol=%s model=%s timeout_seconds=%s max_tokens=%s prompt_chars=%s",
            protocol,
            model,
            self.config.timeout_seconds,
            self.config.max_tokens,
            len(prompt),
        )
        try:
            if use_anthropic:
                response = await self._call_anthropic(prompt, system_prompt, model)
                answer, _ = collect_anthropic_text_and_sources(response)
                if obj_get(response, "stop_reason") == "max_tokens":
                    answer = (answer or "") + "\n\n[输出已达长度上限]"
            elif use_chat_completions:
                response = await self._call_openai_chat_completions(prompt, system_prompt, model)
                answer, _ = collect_chat_completions_text_and_sources(response)
                choices = obj_get(response, "choices", []) or []
                finish_reason = str(obj_get(choices[0] if choices else {}, "finish_reason", "") or "").lower()
                if finish_reason in {"length", "max_tokens"}:
                    answer = (answer or "") + "\n\n[输出已达长度上限]"
            else:
                response = await self._call_openai_responses(prompt, system_prompt, model)
                answer, _ = collect_response_text_and_sources(response)
                status = str(obj_get(response, "status", "") or "").lower()
                incomplete_reason = str(
                    obj_get(obj_get(response, "incomplete_details", {}) or {}, "reason", "") or ""
                ).lower()
                if status == "incomplete" and incomplete_reason:
                    answer = (answer or "") + f"\n\n[输出未完成：{incomplete_reason}]"

            counts = extract_usage_counts(response)
            token_stats = build_token_stats(response)
            self._record_ai_usage(protocol, model, True, started_at, response)
            return (answer or "").strip() or "（模型未返回可显示内容）", counts["total_tokens"], token_stats
        except Exception as exc:
            self._record_ai_usage(protocol, model, False, started_at, response, str(exc))
            raise

    async def _call_openai_responses(self, prompt: str, system_prompt: str, model: str) -> Any:
        if AsyncOpenAI is None:
            raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
        provider = self.ai_config.reply_provider
        client, http_client, pooled = acquire_async_openai_client(
            AsyncOpenAI,
            api_key=provider.api_key,
            base_url=provider.base_url,
            timeout=self.config.timeout_seconds,
        )
        try:
            return await client.responses.create(
                model=model,
                input=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                store=False,
                max_output_tokens=self.config.max_tokens,
            )
        finally:
            await release_async_openai_client(client, http_client, pooled=pooled)

    async def _call_openai_chat_completions(self, prompt: str, system_prompt: str, model: str) -> Any:
        if AsyncOpenAI is None:
            raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
        provider = self.ai_config.reply_provider
        client, http_client, pooled = acquire_async_openai_client(
            AsyncOpenAI,
            api_key=provider.api_key,
            base_url=provider.base_url,
            timeout=self.config.timeout_seconds,
        )
        try:
            return await client.chat.completions.create(
                model=model,
                messages=build_openai_chat_messages(
                    prompt,
                    [],
                    "",
                    system_prompt=system_prompt,
                ),
                max_tokens=self.config.max_tokens,
            )
        finally:
            await release_async_openai_client(client, http_client, pooled=pooled)

    async def _call_anthropic(self, prompt: str, system_prompt: str, model: str) -> Any:
        provider = self.ai_config.reply_provider
        client = make_async_anthropic_client(provider.api_key, provider.base_url, self.config.timeout_seconds)
        try:
            return await anthropic_create_message(
                client,
                {
                    "model": model,
                    "max_tokens": self.config.max_tokens,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        finally:
            await aclose_anthropic(client)

    def _effective_model(self) -> str:
        return self.config.model.strip() or self.ai_config.reply_provider.model.strip()

    def _protocol_name(self) -> str:
        provider_type = self.ai_config.reply_provider.provider_type
        if is_anthropic_provider(provider_type):
            return "messages"
        if is_chat_completions_provider(provider_type):
            return "chat_completions"
        return "responses"

    def _record_ai_usage(
        self,
        protocol: str,
        model: str,
        success: bool,
        started_at: float,
        source: Any = None,
        error: str = "",
    ) -> None:
        now = time.time()
        record = {
            "ts": now,
            "iso_time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            "day": time.strftime("%Y-%m-%d", time.localtime(now)),
            "feature": "chat_summary",
            "provider": protocol,
            "model": model or "unknown",
            "success": bool(success),
            "latency_ms": int(max(0, (time.monotonic() - started_at) * 1000)),
            **extract_usage_counts(source),
        }
        if error:
            record["error"] = error[:800]
        try:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            with self.usage_path.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            logger.exception("Failed to write chat summary AI usage stats")

    def _sync_card_config(self) -> None:
        self.card.config = asdict(self.config)

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute() or self.project_root is None:
            return path
        return self.project_root / path


def extract_chat_summary_command(
    text: str,
    is_reply: bool,
    config: ChatSummaryConfig,
) -> ChatSummaryCommand | None:
    stripped = (text or "").strip()
    if not stripped:
        return None

    matched_prefix = ""
    for prefix in sorted((item.strip() for item in config.command_prefixes if item.strip()), key=len, reverse=True):
        if stripped == prefix:
            matched_prefix = prefix
            break
        if len(stripped) > len(prefix) and stripped.startswith(prefix) and stripped[len(prefix)].isspace():
            matched_prefix = prefix
            break
    if not matched_prefix:
        return None

    rest = stripped[len(matched_prefix) :].strip()
    if not rest:
        if is_reply:
            return ChatSummaryCommand(
                scope_kind="from_reply",
                limit=config.max_limit,
                scope_label="自引用消息起",
                question="",
                explicit_scope=False,
            )
        return ChatSummaryCommand(
            scope_kind="count",
            limit=config.default_limit,
            scope_label=f"最近 {config.default_limit} 条",
            question="",
            explicit_scope=False,
        )

    parts = rest.split(None, 1)
    first_token = parts[0]
    tail = parts[1].strip() if len(parts) > 1 else ""

    # 1. 条数：如 300、300条、300 条
    count_match = _COUNT_TOKEN_RE.fullmatch(first_token)
    if count_match:
        requested = int(count_match.group(1))
        bounded = max(config.min_limit, min(requested, config.max_limit))
        question = tail
        if not first_token.endswith("条") and question:
            q_parts = question.split(None, 1)
            if q_parts[0] == "条":
                question = q_parts[1].strip() if len(q_parts) > 1 else ""
        return ChatSummaryCommand(
            scope_kind="count",
            limit=bounded,
            scope_label=f"最近 {bounded} 条",
            question=question,
            explicit_scope=True,
        )

    # 2. 今日窗口：today / 今天 / 今日
    if _TODAY_TOKEN_RE.fullmatch(first_token):
        return ChatSummaryCommand(
            scope_kind="today",
            limit=config.max_limit,
            scope_label="今天",
            question=tail,
            explicit_scope=True,
        )

    # 3. 相对时间窗口：30m / 2h / 1d / 30分钟 / 2小时 / 1天
    duration_match = _DURATION_TOKEN_RE.fullmatch(first_token)
    if duration_match:
        amount = float(duration_match.group(1))
        unit = duration_match.group(2).lower()
        if unit in {"m", "min", "mins", "分钟", "分"}:
            seconds = int(round(amount * 60))
            label = f"最近 {_fmt_num(amount)} 分钟"
        elif unit in {"h", "hr", "hrs", "hour", "hours", "小时", "时"}:
            seconds = int(round(amount * 3600))
            label = f"最近 {_fmt_num(amount)} 小时"
        else:
            seconds = int(round(amount * 86400))
            label = f"最近 {_fmt_num(amount)} 天"
        bounded_seconds = max(60, min(seconds, 30 * 86400))
        return ChatSummaryCommand(
            scope_kind="duration",
            limit=config.max_limit,
            duration_seconds=bounded_seconds,
            scope_label=label,
            question=tail,
            explicit_scope=True,
        )

    # 4. 纯自然语言问题（回复某条消息时默认以该消息为起点，否则取默认条数）
    if is_reply:
        return ChatSummaryCommand(
            scope_kind="from_reply",
            limit=config.max_limit,
            scope_label="自引用消息起",
            question=rest,
            explicit_scope=False,
        )
    return ChatSummaryCommand(
        scope_kind="count",
        limit=config.default_limit,
        scope_label=f"最近 {config.default_limit} 条",
        question=rest,
        explicit_scope=False,
    )


def build_transcript_lines(
    messages: list[SummaryMessage],
    *,
    extra_replies: list[SummaryMessage] | None = None,
) -> list[str]:
    local_tz = datetime.now().astimezone().tzinfo
    known_by_id: dict[int, SummaryMessage] = {item.message_id: item for item in messages}
    for item in extra_replies or ():
        known_by_id.setdefault(item.message_id, item)

    local_dates = {
        item.sent_at.astimezone(local_tz).strftime("%Y-%m-%d")
        for item in messages
        if item.sent_at is not None
    }
    include_date = len(local_dates) > 1

    lines: list[str] = []
    for item in messages:
        lines.append(_format_single_transcript_line(item, known_by_id, local_tz, include_date=include_date))
    return lines


def split_transcript_chunks(lines: list[str], max_chars: int = _CHUNK_MAX_CHARS) -> list[str]:
    if not lines:
        return []
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in lines:
        line_len = len(line) + 1
        if current and current_len + line_len > max_chars:
            chunks.append("\n".join(current))
            current = [line]
            current_len = line_len
        else:
            current.append(line)
            current_len += line_len
    if current:
        chunks.append("\n".join(current))
    return chunks


def build_direct_analysis_prompt(
    *,
    transcript_text: str,
    extra_replies: list[SummaryMessage],
    question: str,
    scope_label: str,
    message_count: int,
    time_span: str,
    reply_anchor_text: str = "",
) -> str:
    parts: list[str] = [
        f"分析范围：{scope_label}（共 {message_count} 条有效文本消息"
        + (f"，时间跨度 {time_span}" if time_span else "")
        + "）。",
    ]
    if extra_replies:
        local_tz = datetime.now().astimezone().tzinfo
        ref_lines = [
            _format_single_transcript_line(item, {}, local_tz, include_date=True)
            for item in extra_replies
        ]
        parts.append("【窗口外被引用原消息（仅供参考上下文）】\n" + "\n".join(ref_lines))
    if reply_anchor_text:
        parts.append(f"【用户重点引用的消息】\n{reply_anchor_text}")
    parts.append(f"【群聊记录（按时间正序）】\n{transcript_text}")
    if question.strip():
        parts.append(
            f"【用户问题】\n{question.strip()}\n\n"
            "请紧扣上述问题，结合聊天记录中的完整上下文、人物观点和回复关系作出清晰、有条理的回答。"
            "若问题涉及多个群友或争议话题，请明确区分各自立场与关键论点；不要编造记录中没有的事实。"
        )
    else:
        parts.append(
            "【分析任务】\n"
            "请对上述群聊内容做一份清晰易读的总结：\n"
            "1. 先用一两句话概括这段时间的整体讨论重心；\n"
            "2. 按话题分组梳理主要讨论脉络、关键观点/分歧及核心参与人；\n"
            "3. 提炼有价值的结论、信息点或待办（如没有可略过）。\n"
            "保持克制凝练，突出干货，跳过无意义的灌水寒暄。"
        )
    return "\n\n".join(parts)


def build_chunk_extract_prompt(
    *,
    chunk_text: str,
    chunk_index: int,
    chunk_total: int,
    question: str,
    reply_anchor_text: str = "",
) -> str:
    parts = [f"这是全部群聊记录的第 {chunk_index}/{chunk_total} 段（按时间正序）。"]
    if reply_anchor_text:
        parts.append(f"【用户重点引用的消息】\n{reply_anchor_text}")
    if question.strip():
        parts.append(
            f"【最终需要回答的用户问题】\n{question.strip()}\n"
            "请重点提取本段中与该问题直接或间接相关的发言、观点、回复互动、时间线与关键细节；"
            "若本段几乎无关，请简短说明本段在聊什么即可。"
        )
    else:
        parts.append("请按话题提炼本段聊天记录的核心议题、主要发言人立场、分歧和结论，保留关键时间点和具体名词。")
    parts.append(f"【本段群聊记录】\n{chunk_text}")
    return "\n\n".join(parts)


def build_reduce_analysis_prompt(
    *,
    chunk_notes: list[str],
    extra_replies: list[SummaryMessage],
    question: str,
    scope_label: str,
    message_count: int,
    time_span: str,
    reply_anchor_text: str = "",
) -> str:
    parts: list[str] = [
        f"以下是一段较长群聊记录（{scope_label}，共 {message_count} 条有效消息"
        + (f"，时间跨度 {time_span}" if time_span else "")
        + f"）按时间顺序切分为 {len(chunk_notes)} 段后的提炼笔记。",
    ]
    if extra_replies:
        local_tz = datetime.now().astimezone().tzinfo
        ref_lines = [
            _format_single_transcript_line(item, {}, local_tz, include_date=True)
            for item in extra_replies
        ]
        parts.append("【窗口外被引用原消息】\n" + "\n".join(ref_lines))
    if reply_anchor_text:
        parts.append(f"【用户重点引用的消息】\n{reply_anchor_text}")
    for index, note in enumerate(chunk_notes, start=1):
        parts.append(f"【第 {index}/{len(chunk_notes)} 段提炼】\n{note or '（无显著内容）'}")
    if question.strip():
        parts.append(
            f"【用户问题】\n{question.strip()}\n\n"
            "请综合各段提炼内容，去重并按清晰逻辑回答上述问题。准确区分不同发言人的立场与前因后果，不编造事实。"
        )
    else:
        parts.append(
            "【汇总任务】\n"
            "请综合各段提炼，合并跨段延续的同一话题，输出一份结构清晰、重点突出的完整群聊总结。"
        )
    return "\n\n".join(parts)


def render_markdown_to_telegram_html(text: str) -> str:
    """Safely convert common LLM Markdown into Telegram-compatible HTML without unclosed tags."""
    raw = (text or "").strip()
    if not raw:
        return "<i>（模型未返回可显示内容）</i>"

    fenced_blocks: list[str] = []

    def _stash_fence(match: re.Match[str]) -> str:
        code_body = html.escape(match.group(1).strip("\n"), quote=False)
        token = f"\x00FENCE{len(fenced_blocks)}\x00"
        fenced_blocks.append(f"<pre><code>{code_body}</code></pre>")
        return token

    working = _CODE_FENCE_RE.sub(_stash_fence, raw)
    rendered_lines: list[str] = []
    for line in working.splitlines():
        stripped = line.strip()
        if stripped.startswith("\x00FENCE") and stripped.endswith("\x00"):
            rendered_lines.append(stripped)
            continue
        if stripped in {"---", "***", "___"}:
            rendered_lines.append("──────────")
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            rendered_lines.append(f"<b>{_format_inline_markdown(heading_match.group(1))}</b>")
            continue

        bullet_match = _BULLET_RE.match(line)
        if bullet_match:
            indent = "  " * min(len(bullet_match.group(1)) // 2, 2)
            rendered_lines.append(f"{indent}• {_format_inline_markdown(bullet_match.group(2))}")
            continue

        rendered_lines.append(_format_inline_markdown(line))

    result = "\n".join(rendered_lines)
    for idx, block in enumerate(fenced_blocks):
        result = result.replace(f"\x00FENCE{idx}\x00", block)
    return result


def _format_inline_markdown(line: str) -> str:
    inline_codes: list[str] = []

    def _stash_inline(match: re.Match[str]) -> str:
        token = f"\x00CODE{len(inline_codes)}\x00"
        inline_codes.append(f"<code>{html.escape(match.group(1), quote=False)}</code>")
        return token

    protected = _INLINE_CODE_RE.sub(_stash_inline, line)
    escaped = html.escape(protected, quote=False)
    escaped = _BOLD_RE.sub(r"<b>\1</b>", escaped)
    for idx, snippet in enumerate(inline_codes):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def format_summary_progress(title: str, status: str, *, question: str = "", detail: str = "") -> str:
    lines = [f"<b>{html.escape(title)}</b>"]
    if question.strip():
        lines.append(f"问题：<i>{html.escape(truncate_text(question.strip(), 180))}</i>")
    lines.append(html.escape(status))
    if detail.strip():
        lines.append(f"<i>{html.escape(detail.strip())}</i>")
    return "\n".join(lines)


def format_summary_status(title: str, message: str) -> str:
    return f"<b>{html.escape(title)}</b>\n{html.escape(message)}"


def format_summary_result(
    *,
    question: str,
    answer: str,
    scope_label: str,
    message_count: int,
    time_span: str,
    source_label: str,
    model: str,
    token_stats: str = "",
    elapsed_seconds: float | None = None,
    chunk_count: int = 1,
) -> str:
    is_qa = bool(question.strip())
    header = "🔎 <b>群聊分析</b>" if is_qa else "📝 <b>群聊总结</b>"

    meta_bits = [f"{scope_label}", f"有效 {message_count} 条"]
    if time_span:
        meta_bits.append(time_span)
    if chunk_count > 1:
        meta_bits.append(f"分段 {chunk_count}")
    meta_bits.append(source_label)
    meta_line = f"<i>范围：{' · '.join(html.escape(bit) for bit in meta_bits)}</i>"

    footer_bits: list[str] = []
    if model.strip():
        footer_bits.append(f"模型 <code>{html.escape(model.strip())}</code>")
    if token_stats.strip():
        footer_bits.append(html.escape(token_stats.strip()))
    if elapsed_seconds is not None:
        footer_bits.append(f"耗时 {max(0.0, elapsed_seconds):.1f}s")
    footer_line = f"<i>{' · '.join(footer_bits)}</i>" if footer_bits else ""

    prefix_parts = [header]
    if is_qa:
        safe_q = html.escape(truncate_text(question.strip(), 320))
        prefix_parts.append(f"<b>问题：</b>{safe_q}")
    prefix_parts.append(meta_line)
    prefix_text = "\n".join(prefix_parts)

    suffix_text = f"\n──────────\n{footer_line}" if footer_line else ""
    overhead = len(prefix_text) + len(suffix_text) + len("\n\n<blockquote expandable></blockquote>") + 40
    answer_budget = max(800, min(2800, TELEGRAM_SAFE_TEXT_LIMIT - overhead))

    plain_answer = truncate_text((answer or "").strip(), answer_budget)
    body_html = render_markdown_to_telegram_html(plain_answer)
    # 若 HTML 标签转义后仍超限，收缩纯文本再重渲染，确保永不截断 HTML 标签
    while len(prefix_text) + len(body_html) + len(suffix_text) + 45 > TELEGRAM_SAFE_TEXT_LIMIT and answer_budget > 400:
        answer_budget = int(answer_budget * 0.82)
        plain_answer = truncate_text((answer or "").strip(), answer_budget)
        body_html = render_markdown_to_telegram_html(plain_answer)

    quote_tag = "<blockquote expandable>" if len(plain_answer) >= _EXPANDABLE_THRESHOLD else "<blockquote>"
    return f"{prefix_text}\n\n{quote_tag}{body_html}</blockquote>{suffix_text}"


async def _fetch_live_messages(
    client: Any,
    chat_id: Any,
    *,
    cmd_message_id: int | None,
    min_message_id: int | None,
    since_ts: float | None,
    limit: int,
    config: ChatSummaryConfig,
) -> list[SummaryMessage]:
    kwargs: dict[str, Any] = {"limit": limit}
    if cmd_message_id is not None:
        kwargs["max_id"] = cmd_message_id
    if min_message_id is not None:
        # Telethon min_id 是严格大于，减 1 以包含起点消息本身
        kwargs["min_id"] = max(0, int(min_message_id) - 1)
        kwargs["reverse"] = True

    collected: list[SummaryMessage] = []
    try:
        async for raw in client.iter_messages(chat_id, **kwargs):
            item = _summary_message_from_live(raw)
            if item is None:
                continue
            if since_ts is not None and item.sent_at is not None and item.sent_at.timestamp() < since_ts:
                if min_message_id is None:
                    break
                continue
            if _should_skip_message(item.message_id, item.text, cmd_message_id, config):
                continue
            collected.append(item)
    except Exception:
        logger.exception("Chat summary live Telegram history fetch failed: chat_id=%s", chat_id)
    if min_message_id is None:
        collected.reverse()
    return collected


def _merge_messages(
    archived: list[SummaryMessage],
    live: list[SummaryMessage],
    *,
    limit: int,
    from_reply: bool,
) -> list[SummaryMessage]:
    merged: dict[int, SummaryMessage] = {item.message_id: item for item in archived}
    for item in live:
        existing = merged.get(item.message_id)
        if existing is None:
            merged[item.message_id] = item
        else:
            merged[item.message_id] = SummaryMessage(
                message_id=item.message_id,
                sender_id=item.sender_id if item.sender_id is not None else existing.sender_id,
                sender_name=item.sender_name or existing.sender_name,
                sender_username=item.sender_username or existing.sender_username,
                sent_at=item.sent_at or existing.sent_at,
                text=item.text or existing.text,
                reply_to_message_id=(
                    item.reply_to_message_id
                    if item.reply_to_message_id is not None
                    else existing.reply_to_message_id
                ),
                is_outgoing=item.is_outgoing or existing.is_outgoing,
            )
    ordered = sorted(merged.values(), key=lambda row: row.message_id)
    if len(ordered) <= limit:
        return ordered
    return ordered[:limit] if from_reply else ordered[-limit:]


def _summary_message_from_stored(
    row: StoredChatMessage,
    profiles: dict[int, tuple[str, str]],
) -> SummaryMessage:
    username, display_name = profiles.get(row.sender_id, ("", "")) if row.sender_id is not None else ("", "")
    return SummaryMessage(
        message_id=row.message_id,
        sender_id=row.sender_id,
        sender_name=display_name,
        sender_username=username,
        sent_at=row.sent_at,
        text=row.text.strip(),
        reply_to_message_id=row.reply_to_message_id,
        is_outgoing=row.is_outgoing,
    )


def _summary_message_from_live(message: Any) -> SummaryMessage | None:
    msg_id = getattr(message, "id", None)
    if msg_id is None:
        return None
    text = message_text(message).strip()
    if not text:
        return None
    sender = getattr(message, "sender", None)
    username, display_name = _entity_name_parts(sender)
    sent_at = getattr(message, "date", None)
    if isinstance(sent_at, datetime) and sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=timezone.utc)
    reply_to = getattr(message, "reply_to_msg_id", None)
    if reply_to is None:
        reply_obj = getattr(message, "reply_to", None)
        reply_to = getattr(reply_obj, "reply_to_msg_id", None)
    return SummaryMessage(
        message_id=int(msg_id),
        sender_id=getattr(message, "sender_id", None),
        sender_name=display_name,
        sender_username=username,
        sent_at=sent_at if isinstance(sent_at, datetime) else None,
        text=text,
        reply_to_message_id=int(reply_to) if reply_to is not None else None,
        is_outgoing=bool(getattr(message, "out", False)),
    )


def _entity_name_parts(entity: Any) -> tuple[str, str]:
    if entity is None:
        return "", ""
    username = str(getattr(entity, "username", "") or "").strip().lstrip("@")
    first = str(getattr(entity, "first_name", "") or "").strip()
    last = str(getattr(entity, "last_name", "") or "").strip()
    title = str(getattr(entity, "title", "") or "").strip()
    display_name = " ".join(part for part in (first, last) if part).strip() or title
    return username, display_name


def _speaker_label(item: SummaryMessage) -> str:
    if item.sender_name and item.sender_username:
        return f"{item.sender_name}(@{item.sender_username})"
    if item.sender_name:
        return item.sender_name
    if item.sender_username:
        return f"@{item.sender_username}"
    if item.is_outgoing:
        return "我"
    if item.sender_id is not None:
        return f"用户{item.sender_id}"
    return "未知成员"


def _format_single_transcript_line(
    item: SummaryMessage,
    known_by_id: dict[int, SummaryMessage],
    local_tz: Any,
    *,
    include_date: bool,
) -> str:
    time_part = ""
    if item.sent_at is not None:
        fmt = "%m-%d %H:%M" if include_date else "%H:%M"
        time_part = item.sent_at.astimezone(local_tz).strftime(fmt)
    head = f"[{time_part} #{item.message_id}]" if time_part else f"[#{item.message_id}]"
    speaker = _speaker_label(item)
    reply_part = ""
    if item.reply_to_message_id:
        ref = known_by_id.get(item.reply_to_message_id)
        if ref is not None:
            ref_preview = truncate_text(ref.text.replace("\n", " "), 36)
            reply_part = f" (回复 #{ref.message_id} {_speaker_label(ref)}: {ref_preview})"
        else:
            reply_part = f" (回复 #{item.reply_to_message_id})"
    body = truncate_text(item.text.replace("\n", " \\n "), _SINGLE_MESSAGE_TEXT_LIMIT)
    return f"{head} {speaker}{reply_part}: {body}"


def _format_reply_anchor(replied: Any) -> str:
    item = _summary_message_from_live(replied)
    if item is None:
        return ""
    local_tz = datetime.now().astimezone().tzinfo
    return _format_single_transcript_line(item, {}, local_tz, include_date=True)


def _format_time_span(messages: list[SummaryMessage]) -> str:
    dated = [item.sent_at for item in messages if item.sent_at is not None]
    if not dated:
        return ""
    local_tz = datetime.now().astimezone().tzinfo
    start = dated[0].astimezone(local_tz)
    end = dated[-1].astimezone(local_tz)
    if start.date() == end.date():
        return f"{start.strftime('%H:%M')}~{end.strftime('%H:%M')}"
    return f"{start.strftime('%m-%d %H:%M')}~{end.strftime('%m-%d %H:%M')}"


def _compute_since_timestamp(command: ChatSummaryCommand) -> float | None:
    if command.scope_kind == "duration" and command.duration_seconds > 0:
        return time.time() - command.duration_seconds
    if command.scope_kind == "today":
        now_local = datetime.now().astimezone()
        start_of_day = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        return start_of_day.timestamp()
    return None


def _should_skip_message(
    message_id: int,
    text: str,
    cmd_message_id: int | None,
    config: ChatSummaryConfig,
) -> bool:
    if cmd_message_id is not None and message_id == cmd_message_id:
        return True
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if extract_chat_summary_command(cleaned, False, config) is not None:
        return True
    return False


def _is_group_chat_id(chat_id: Any) -> bool:
    if isinstance(chat_id, bool) or chat_id is None:
        return False
    try:
        return int(chat_id) < 0
    except (TypeError, ValueError):
        return False


def _fmt_num(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:g}"
