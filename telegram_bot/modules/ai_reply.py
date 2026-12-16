from __future__ import annotations

import html
import json
import logging
import math
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from telegram_bot.config import AIConfig, AIReplyConfig
from telegram_bot.shared import telegram_media
from telegram_bot.shared.ai_client import ai_service_label, invoke_ai, resolve_ai_protocol
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.ai_responses import (
    build_sources_html,
    collect_image_inputs_for_responses,
    extract_requested_image_indexes,  # noqa: F401 - re-exported for tests
)
from telegram_bot.usage import record_ai_usage
from telegram_bot.shared.telegram_io import (
    TELEGRAM_SAFE_TEXT_LIMIT,
    atomic_write_text,
    event_message as _event_message,
    get_reply_message as _get_reply_message,
    is_edited_event as _is_edited_event,
    is_outgoing as _is_outgoing,
    message_text as _message_text,
    safe_delete_message,
    safe_edit_message,
    truncate_text,
)
from telegram_bot.shared.telegram_media import media_size_bytes, representative_frame_positions  # noqa: F401 - re-exported for tests

from .base import ModuleCard

logger = logging.getLogger(__name__)

MAX_CONTEXT_TEXT_CHARS = 8000
_SENSITIVE_RAW_KEYS = {"phone", "access_hash", "file_reference", "auth_key"}
_KNOWN_AI_SETTING_COMMANDS = {
    "/ai_show",
    "/ai_model",
    "/ai_reasoning",
    "/ai_web",
    "/ai_summary",
    "/ai_detail",
    "/ai_tokens",
    "/ai_timeout",
}

try:
    from openai import AsyncOpenAI
except ImportError:  # pragma: no cover - exercised only in deployments missing deps.
    AsyncOpenAI = None  # type: ignore[assignment]


class AIReplyModule:
    def __init__(self, card: ModuleCard, config: AIConfig, project_root: Path | None = None) -> None:
        self.card = card
        self.config = config
        self.project_root = project_root
        self.usage_path = self._resolve_path("runtime/data/ai_usage.jsonl")
        self.settings_path = self._resolve_path(self.config.reply.settings_store)
        self._programmatic_message_checker: Callable[[Any], bool] | None = None
        self._config_saver: Callable[[], None] | None = None
        self._load_ai_settings()
        self._sync_card_config()

    def set_programmatic_message_checker(self, checker: Callable[[Any], bool] | None) -> None:
        self._programmatic_message_checker = checker

    def set_config_saver(self, saver: Callable[[], None] | None) -> None:
        self._config_saver = saver

    def reload_runtime_settings(self) -> None:
        self._load_ai_settings()
        self._sync_card_config()

    async def start(self) -> None:
        self.card.status = "running"

    async def stop(self) -> None:
        self.card.status = "stopped"

    async def handle_message(self, event: Any) -> HandlerResult:
        if not self.config.reply_provider.enabled:
            return HandlerResult.ignored(self.card.id)
        if not _is_outgoing(event):
            return HandlerResult.ignored(self.card.id)
        if _is_edited_event(event):
            return HandlerResult.ignored(self.card.id)
        message = _event_message(event)
        if self._programmatic_message_checker is not None and self._programmatic_message_checker(message):
            return HandlerResult.ignored(self.card.id)

        if await self._handle_message_info_command(event):
            return HandlerResult.handled(self.card.id, "message info sent")

        if await self._handle_ai_setting_command(event):
            return HandlerResult.handled(self.card.id, "ai setting updated")

        text = _message_text(message or event)
        prompt = extract_ai_prompt(text, bool(getattr(message, "is_reply", False)), self.config.reply)
        if prompt is None:
            return HandlerResult.ignored(self.card.id)

        try:
            await self._handle_ai_chat(event, prompt)
        except Exception as exc:
            logger.exception("AI auto reply failed: %s", exc)
            return HandlerResult.failed(self.card.id, str(exc))
        return HandlerResult.handled(self.card.id, "ai reply sent", {"prompt": prompt})

    def update_config(self, values: dict[str, Any]) -> None:
        reply_values = values.get("reply")
        should_save_runtime_settings = False
        if isinstance(reply_values, dict):
            self.config.reply = _reply_config_from_dict({**asdict(self.config.reply), **reply_values})
            should_save_runtime_settings = any(
                key in reply_values
                for key in (
                    "reasoning_effort",
                    "reasoning_summary",
                    "web_search",
                    "image_detail",
                    "message_info_enabled",
                    "message_info_command_prefixes",
                    "max_tokens",
                    "timeout_seconds",
                )
            )
        provider_values = values.get("reply_provider")
        if isinstance(provider_values, dict):
            for key in ("name", "provider_type", "base_url", "model"):
                if key in provider_values:
                    setattr(self.config.reply_provider, key, str(provider_values.get(key) or ""))
                    if key == "model":
                        should_save_runtime_settings = True
            if "enabled" in provider_values:
                self.config.reply_provider.enabled = bool(provider_values["enabled"])
            if str(provider_values.get("api_key") or "").strip():
                self.config.reply_provider.api_key = str(provider_values["api_key"]).strip()
        self.settings_path = self._resolve_path(self.config.reply.settings_store)
        if should_save_runtime_settings and self.settings_path.exists():
            self._save_ai_settings()
        self._sync_card_config()

    async def _handle_ai_chat(self, event: Any, prompt: str) -> None:
        message = _event_message(event)
        if message is None:
            return

        provider_type = self.config.reply_provider.provider_type
        protocol = resolve_ai_protocol(provider_type)
        service_label = ai_service_label(provider_type)
        replied_message = await _get_reply_message(message)
        reply_text = _message_text(replied_message) if replied_message is not None else ""
        reply_has_media = bool(replied_message and getattr(replied_message, "media", None))
        quoted_for_display = "" if reply_has_media else reply_text
        if reply_text and prompt:
            question_for_display = prompt
            current_request = f"我回复了一条消息。被回复的消息如下：\n{reply_text}\n\n我的问题：\n{prompt}"
        elif reply_text:
            question_for_display = "请回答这条引用消息"
            current_request = f"请回答我回复的这条消息：\n{reply_text}"
        else:
            question_for_display = prompt or "继续根据上下文回答"
            current_request = prompt or "请根据最近上下文继续回答。"

        rendered_message = message
        initial_text = format_ai_group_message(
            question_for_display,
            "正在思考中……",
            self.config.reply_provider.model,
            quoted_for_display,
            service_label=service_label,
        )

        async def render_placeholder() -> None:
            nonlocal rendered_message
            deleted = await safe_delete_message(message, "ai_reply_trigger")
            if not deleted or not hasattr(event, "client"):
                await safe_edit_message(message, initial_text, parse_mode="html", link_preview=False)
                return
            send_kwargs: dict[str, Any] = {
                "parse_mode": "html",
                "link_preview": False,
            }
            if reply_has_media and replied_message is not None and getattr(replied_message, "id", None) is not None:
                send_kwargs["reply_to"] = getattr(replied_message, "id")
            rendered_message = await event.client.send_message(
                getattr(message, "chat_id", getattr(event, "chat_id", None)),
                initial_text,
                **send_kwargs,
            )

        image_inputs: list[dict[str, str]]
        media_error: str | None
        if getattr(message, "media", None):
            image_inputs, media_error = await collect_image_inputs_for_responses(event, prompt)
            await render_placeholder()
        else:
            await render_placeholder()
            image_inputs, media_error = await collect_image_inputs_for_responses(event, prompt)
        if media_error:
            logger.warning("AI media input hint: %s", media_error)

        context_text = await collect_context_with_reply_text(event, self.config.reply, reply_text)
        user_content_parts: list[str] = []
        if context_text:
            user_content_parts.append(context_text[:MAX_CONTEXT_TEXT_CHARS])
        user_content_parts.append("本次用户要求：\n" + current_request)
        user_content = "\n\n".join(user_content_parts)

        logger.info(
            "Triggering AI chat service=%s prompt=%s images=%s",
            service_label,
            (prompt or "[reply]")[:120],
            len(image_inputs),
        )
        started_at = time.monotonic()

        try:
            if protocol == "messages":
                answer_html, reasoning_html, powered_by, token_stats = await self._call_anthropic_messages_api(user_content, image_inputs)
            elif protocol == "chat_completions":
                answer_html, reasoning_html, powered_by, token_stats = await self._call_openai_chat_completions_api(
                    user_content,
                    image_inputs,
                )
            else:
                answer_html, reasoning_html, powered_by, token_stats = await self._call_openai_responses_api(user_content, image_inputs)
            elapsed_seconds = time.monotonic() - started_at
            final_text = format_ai_group_message(
                question_for_display,
                answer_html,
                self.config.reply_provider.model,
                quoted_for_display,
                answer_is_html=True,
                powered_by=powered_by,
                token_stats=token_stats,
                elapsed_seconds=elapsed_seconds,
                reasoning_html=reasoning_html,
                service_label=service_label,
            )
        except Exception as exc:
            logger.exception("AI chat failed (%s): %s", service_label, exc)
            elapsed_seconds = time.monotonic() - started_at
            error_html = format_markdown_for_telegram(f"{service_label} API 出错：{exc}")
            final_text = format_ai_group_message(
                question_for_display,
                error_html,
                self.config.reply_provider.model,
                quoted_for_display,
                answer_is_html=True,
                powered_by=f"{service_label} × {self.config.reply_provider.model}",
                elapsed_seconds=elapsed_seconds,
                service_label=service_label,
            )
        await safe_edit_message(rendered_message, final_text, parse_mode="html", link_preview=False)

    async def _handle_message_info_command(self, event: Any) -> bool:
        reply = self.config.reply
        if not reply.message_info_enabled:
            return False

        message = _event_message(event)
        text = _message_text(message or event).strip()
        if not command_matches_prefix(text, reply.message_info_command_prefixes):
            return False

        deleted = await safe_delete_message(message, "message_info_trigger")
        if not getattr(message, "is_reply", False):
            if deleted and hasattr(event, "client"):
                await event.client.send_message(
                    getattr(message, "chat_id", getattr(event, "chat_id", None)),
                    format_message_info_hint(reply),
                    parse_mode="html",
                )
            else:
                await safe_edit_message(message, format_message_info_hint(reply), parse_mode="html")
            return True

        replied = await _get_reply_message(message)
        if replied is None and deleted and hasattr(event, "client"):
            await event.client.send_message(
                getattr(message, "chat_id", getattr(event, "chat_id", None)),
                "未能读取被引用消息。",
                parse_mode="html",
            )
            return True
        if replied is None:
            await safe_edit_message(message, "未能读取被引用消息。", parse_mode="html")
            return True

        payload = await build_message_info_payload(event, replied)
        rendered = format_message_info_block(payload)
        if deleted and hasattr(event, "client"):
            await event.client.send_message(
                getattr(message, "chat_id", getattr(event, "chat_id", None)),
                rendered,
                parse_mode="html",
                link_preview=False,
                reply_to=getattr(replied, "id", None),
            )
        else:
            await safe_edit_message(message, rendered, parse_mode="html", link_preview=False)
        return True

    async def _invoke_reply_protocol(
        self,
        protocol: str,
        effective_prompt: str,
        image_inputs: list[dict[str, str]],
    ) -> tuple[str, str, str, str]:
        provider = self.config.reply_provider
        reply = self.config.reply
        logger.info(
            "AI reply request started protocol=%s model=%s base_url=%s images=%s web_search=%s reasoning=%s max_tokens=%s",
            protocol,
            provider.model,
            (provider.base_url or "").rstrip("/"),
            len(image_inputs),
            reply.web_search,
            reply.reasoning_effort,
            reply.max_tokens,
        )
        started_at = time.monotonic()
        try:
            result = await invoke_ai(
                provider,
                prompt=effective_prompt,
                developer_prompt=build_developer_prompt(reply),
                system_prompt=reply.system_prompt.strip(),
                image_inputs=image_inputs,
                image_detail=reply.image_detail,
                label_images=True,
                structured_user_content=True,
                max_tokens=reply.max_tokens,
                timeout_seconds=reply.timeout_seconds,
                reasoning_effort=reply.reasoning_effort,
                reasoning_summary=reply.reasoning_summary,
                web_search=reply.web_search,
                protocol_override=protocol,
                openai_client_cls=AsyncOpenAI,
                missing_key_message="AI 功能未配置 api_key，请在管理后台或 config.json 的 ai.reply_provider.api_key 中配置。",
                missing_model_message="AI 功能未配置 model，请在管理后台或 config.json 中配置。",
            )
            self._record_ai_usage("ai_chat", protocol, provider.model, True, started_at, result.raw_response)
        except Exception as exc:
            self._record_ai_usage("ai_chat", protocol, provider.model, False, started_at, error=str(exc))
            raise

        answer = result.text
        if result.truncated:
            reason = result.truncation_reason or "max_tokens"
            if protocol == "chat_completions":
                reason = "max_tokens"
            answer = (answer or "（模型未返回可显示文本）") + f"\n\n[输出未完成：{reason}]"
        final_html = format_markdown_for_telegram(truncate_text(answer or "（模型未返回可显示文本）", 2600))
        sources_html = build_sources_html(result.sources)
        if sources_html:
            final_html = f"{final_html}\n\n{sources_html}"
        reasoning_html = format_markdown_for_telegram(truncate_text(result.reasoning, 700)) if result.reasoning else ""

        api_name, source_tag, reasoning_tag = {
            "messages": ("Messages API", "web_search", "thinking"),
            "chat_completions": ("Chat Completions API", "sources", "reasoning"),
        }.get(protocol, ("Responses API", "web_search", "reasoning_summary"))
        powered_by = api_name
        if sources_html:
            powered_by += f" + {source_tag}"
        if image_inputs:
            powered_by += f" + Vision×{len(image_inputs)}" if len(image_inputs) > 1 else " + Vision"
        if result.reasoning:
            powered_by += f" + {reasoning_tag}"
        powered_by += f" × {provider.model}"
        return final_html, reasoning_html, powered_by, result.token_stats

    async def _call_openai_responses_api(self, effective_prompt: str, image_inputs: list[dict[str, str]]) -> tuple[str, str, str, str]:
        return await self._invoke_reply_protocol("responses", effective_prompt, image_inputs)

    async def _call_openai_chat_completions_api(
        self,
        effective_prompt: str,
        image_inputs: list[dict[str, str]],
    ) -> tuple[str, str, str, str]:
        return await self._invoke_reply_protocol("chat_completions", effective_prompt, image_inputs)

    async def _call_anthropic_messages_api(self, effective_prompt: str, image_inputs: list[dict[str, str]]) -> tuple[str, str, str, str]:
        return await self._invoke_reply_protocol("messages", effective_prompt, image_inputs)

    async def _handle_ai_setting_command(self, event: Any) -> bool:
        message = _event_message(event)
        owner_ids = self.config.reply.owner_user_ids
        if owner_ids and getattr(message, "sender_id", None) not in owner_ids:
            return False
        text = _message_text(message or event).strip()
        if not text:
            return False
        parts = text.split(None, 1)
        first_word = parts[0]
        value = parts[1] if len(parts) > 1 else ""
        shortcuts = {
            "/model": "/ai_model",
            "/m": "/ai_model",
            "/chat_model": "/ai_model",
        }
        command = shortcuts.get(first_word, first_word)
        if command not in _KNOWN_AI_SETTING_COMMANDS:
            return False

        reply = self.config.reply
        if command == "/ai_show":
            await safe_edit_message(
                message,
                (
                    f"<b>AI 设置</b>\n"
                    f"对话模型: <code>{html.escape(self.config.reply_provider.model)}</code>\n"
                    f"reasoning_effort: <code>{html.escape(reply.reasoning_effort)}</code>\n"
                    f"reasoning_summary: <code>{reply.reasoning_summary}</code>\n"
                    f"web_search: <code>{reply.web_search}</code>\n"
                    f"image_detail: <code>{html.escape(reply.image_detail)}</code>\n"
                    f"max_tokens: <code>{reply.max_tokens}</code>\n"
                    f"timeout_seconds: <code>{reply.timeout_seconds}</code>"
                ),
                parse_mode="html",
            )
            return True

        if command == "/ai_model" and value.strip():
            self.config.reply_provider.model = value.strip()
            self._save_ai_settings(persist_config=True)
            await safe_edit_message(message, format_ai_setting_message("对话模型", self.config.reply_provider.model), parse_mode="html")
            return True

        if command == "/ai_reasoning" and value.strip():
            normalized = value.strip().lower()
            if normalized not in {"none", "low", "medium", "high", "xhigh"}:
                await safe_edit_message(message, "reasoning_effort 只能是 none|low|medium|high|xhigh")
                return True
            reply.reasoning_effort = normalized
            self._save_ai_settings()
            await safe_edit_message(message, format_ai_setting_message("reasoning_effort", reply.reasoning_effort), parse_mode="html")
            return True

        if command in {"/ai_web", "/ai_summary"} and value.strip():
            parsed = parse_bool(value)
            if parsed is None:
                await safe_edit_message(message, "只能设置为 on/off、true/false 或 1/0")
                return True
            if command == "/ai_web":
                reply.web_search = parsed
                setting_name = "web_search"
                setting_value: Any = reply.web_search
            else:
                reply.reasoning_summary = parsed
                setting_name = "reasoning_summary"
                setting_value = reply.reasoning_summary
            self._save_ai_settings()
            await safe_edit_message(message, format_ai_setting_message(setting_name, setting_value), parse_mode="html")
            return True

        if command == "/ai_detail" and value.strip():
            normalized = value.strip().lower()
            if normalized not in {"low", "high", "auto", "original"}:
                await safe_edit_message(message, "image_detail 只能是 low|high|auto|original")
                return True
            reply.image_detail = normalized
            self._save_ai_settings()
            await safe_edit_message(message, format_ai_setting_message("image_detail", reply.image_detail), parse_mode="html")
            return True

        if command == "/ai_tokens" and value.strip():
            try:
                reply.max_tokens = max(256, min(int(value.strip()), 128000))
            except ValueError:
                await safe_edit_message(message, "max_tokens 必须是数字")
                return True
            self._save_ai_settings()
            await safe_edit_message(message, format_ai_setting_message("max_tokens", reply.max_tokens), parse_mode="html")
            return True

        if command == "/ai_timeout" and value.strip():
            try:
                parsed_timeout = float(value.strip())
                if not math.isfinite(parsed_timeout):
                    raise ValueError("non-finite timeout")
                reply.timeout_seconds = max(5.0, min(parsed_timeout, 600.0))
            except ValueError:
                await safe_edit_message(message, "timeout_seconds 必须是有限数字")
                return True
            self._save_ai_settings()
            await safe_edit_message(message, format_ai_setting_message("timeout_seconds", reply.timeout_seconds), parse_mode="html")
            return True

        await safe_edit_message(
            message,
            (
                "<b>AI 设置命令</b>\n"
                "<code>/ai_show</code>\n"
                "<code>/model gpt-5.5</code> 或 <code>/ai_model gpt-5.5</code>\n"
                "<code>/ai_reasoning none|low|medium|high|xhigh</code>\n"
                "<code>/ai_web on|off</code>\n"
                "<code>/ai_summary on|off</code>\n"
                "<code>/ai_detail low|high|auto|original</code>\n"
                "<code>/ai_tokens 25000</code>\n"
                "<code>/ai_timeout 180</code>"
            ),
            parse_mode="html",
        )
        return True

    def _record_ai_usage(
        self,
        feature: str,
        provider: str,
        model: str,
        success: bool,
        started_at: float,
        source: Any = None,
        error: str = "",
    ) -> None:
        record_ai_usage(
            self.usage_path,
            feature=feature,
            provider=provider,
            model=model,
            success=success,
            started_at=started_at,
            source=source,
            error=error,
        )

    def _load_ai_settings(self) -> None:
        if not self.settings_path.exists():
            return
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Failed to load AI settings store: %s", self.settings_path)
            return
        if not isinstance(data, dict):
            return
        if data.get("model"):
            self.config.reply_provider.model = str(data["model"])
        reply = self.config.reply
        if data.get("reasoning_effort"):
            reply.reasoning_effort = str(data["reasoning_effort"])
        if data.get("image_detail"):
            reply.image_detail = str(data["image_detail"])
        if "web_search" in data:
            reply.web_search = bool(data["web_search"])
        if "reasoning_summary" in data:
            reply.reasoning_summary = bool(data["reasoning_summary"])
        if "message_info_enabled" in data:
            reply.message_info_enabled = bool(data["message_info_enabled"])
        if isinstance(data.get("message_info_command_prefixes"), list):
            reply.message_info_command_prefixes = [str(item).strip() for item in data["message_info_command_prefixes"] if str(item).strip()]
        if data.get("max_tokens") is not None:
            try:
                reply.max_tokens = max(256, min(int(data["max_tokens"]), 128000))
            except (TypeError, ValueError):
                pass
        if data.get("timeout_seconds") is not None:
            try:
                parsed = float(data["timeout_seconds"])
                if math.isfinite(parsed):
                    reply.timeout_seconds = max(5.0, min(parsed, 600.0))
            except (TypeError, ValueError):
                pass

    def _save_ai_settings(self, *, persist_config: bool = False) -> None:
        payload = {
            "model": self.config.reply_provider.model,
            "reasoning_effort": self.config.reply.reasoning_effort,
            "reasoning_summary": self.config.reply.reasoning_summary,
            "web_search": self.config.reply.web_search,
            "image_detail": self.config.reply.image_detail,
            "message_info_enabled": self.config.reply.message_info_enabled,
            "message_info_command_prefixes": self.config.reply.message_info_command_prefixes,
            "max_tokens": self.config.reply.max_tokens,
            "timeout_seconds": self.config.reply.timeout_seconds,
        }
        atomic_write_text(self.settings_path, json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        if persist_config and callable(self._config_saver):
            try:
                self._config_saver()
            except Exception:
                logger.warning("Failed to persist main config after AI command update", exc_info=True)
        self._sync_card_config()

    def _sync_card_config(self) -> None:
        self.card.config = {
            "provider": self.config.reply_provider.name,
            "provider_type": self.config.reply_provider.provider_type,
            "model": self.config.reply_provider.model,
            "base_url": self.config.reply_provider.base_url,
            "reply": asdict(self.config.reply),
            "settings_store": str(self.settings_path),
        }

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute() or self.project_root is None:
            return path
        return self.project_root / path


def strip_first_wake_word(text: str, wake_words: list[str]) -> str | None:
    stripped = (text or "").strip()
    if not stripped or stripped[0] in {"/", ".", ","}:
        return None
    for wake_word in sorted((word.strip() for word in wake_words if word.strip()), key=len, reverse=True):
        escaped = re.escape(wake_word)
        if wake_word[-1].isascii() and wake_word[-1].isalnum():
            pattern = rf"(?:^|(?<=\s)){escaped}(?=$|\s|[,，:：!?！？])"
        else:
            pattern = rf"(?:^|(?<=\s)){escaped}(?=$|\s|[,，:：!?！？]|[^\x00-\x7f])"
        match = re.search(pattern, stripped)
        if match:
            return (stripped[: match.start()] + stripped[match.end() :]).strip()
    return None


def extract_ai_prompt(text: str, is_reply: bool, config: AIReplyConfig) -> str | None:
    stripped = text.strip()
    if not stripped:
        return None
    for prefix in sorted((item for item in config.command_prefixes if item), key=len, reverse=True):
        if stripped == prefix:
            return ""
        if stripped.startswith(prefix + " ") or stripped.startswith(prefix + "\n"):
            return stripped[len(prefix) :].strip()
    wake_prompt = strip_first_wake_word(stripped, config.wake_words)
    if wake_prompt is not None:
        return wake_prompt
    if is_reply:
        for trigger in sorted((item for item in config.reply_triggers if item), key=len, reverse=True):
            if stripped == trigger:
                return ""
            if stripped.startswith(trigger + " ") or stripped.startswith(trigger + "\n"):
                return stripped[len(trigger) :].strip()
    return None


def command_matches_prefix(text: str, prefixes: list[str]) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    for prefix in sorted((item.strip() for item in prefixes if item.strip()), key=len, reverse=True):
        if stripped == prefix or stripped.startswith(prefix + " ") or stripped.startswith(prefix + "\n"):
            return True
    return False


async def build_message_info_payload(event: Any, message: Any) -> dict[str, Any]:
    sender = await _resolve_message_sender(message)
    chat = await _resolve_message_chat(message)
    if chat is None:
        chat = await _resolve_event_chat(event)

    payload: dict[str, Any] = {
        "_": "Message",
        "id": getattr(message, "id", None),
        "from_user": entity_info(sender),
        "date": stringify_value(getattr(message, "date", None)),
        "chat": entity_info(chat),
        "chat_id": getattr(message, "chat_id", getattr(event, "chat_id", None)),
        "sender_id": getattr(message, "sender_id", None),
        "text": _message_text(message),
        "media": media_info(message),
        "grouped_id": getattr(message, "grouped_id", None),
        "outgoing": bool(getattr(message, "out", False)),
        "mentioned": bool(getattr(message, "mentioned", False)),
        "silent": bool(getattr(message, "silent", False)),
        "pinned": bool(getattr(message, "pinned", False)),
        "post": bool(getattr(message, "post", False)),
        "edit_date": stringify_value(getattr(message, "edit_date", None)),
        "reply_to_msg_id": getattr(getattr(message, "reply_to", None), "reply_to_msg_id", None),
        "raw": {
            "message": telegram_object_to_plain(message, max_depth=3),
            "from_user": telegram_object_to_plain(sender, max_depth=3),
            "chat": telegram_object_to_plain(chat, max_depth=3),
        },
    }
    return strip_empty_values(payload)


async def _resolve_message_sender(message: Any) -> Any:
    sender = getattr(message, "sender", None) or getattr(message, "from_user", None)
    if sender is not None:
        return sender
    if hasattr(message, "get_sender"):
        try:
            return await message.get_sender()
        except Exception:
            logger.exception("Failed to resolve message sender for /msg")
    return None


async def _resolve_message_chat(message: Any) -> Any:
    chat = getattr(message, "chat", None)
    if chat is not None:
        return chat
    if hasattr(message, "get_chat"):
        try:
            return await message.get_chat()
        except Exception:
            logger.exception("Failed to resolve message chat for /msg")
    return None


async def _resolve_event_chat(event: Any) -> Any:
    if hasattr(event, "get_chat"):
        try:
            return await event.get_chat()
        except Exception:
            logger.exception("Failed to resolve event chat for /msg")
    return None


def entity_info(entity: Any) -> dict[str, Any] | None:
    if entity is None:
        return None
    return strip_empty_values(
        {
            "_": entity.__class__.__name__,
            "id": getattr(entity, "id", None),
            "is_self": bool(getattr(entity, "is_self", False)),
            "is_contact": bool(getattr(entity, "contact", getattr(entity, "is_contact", False))),
            "is_mutual_contact": bool(getattr(entity, "mutual_contact", False)),
            "is_deleted": bool(getattr(entity, "deleted", False)),
            "is_bot": bool(getattr(entity, "bot", False)),
            "is_restricted": bool(getattr(entity, "restricted", False)),
            "is_support": bool(getattr(entity, "support", False)),
            "is_premium": bool(getattr(entity, "premium", False)),
            "first_name": getattr(entity, "first_name", None),
            "last_name": getattr(entity, "last_name", None),
            "title": getattr(entity, "title", None),
            "username": getattr(entity, "username", None),
            "status": stringify_value(getattr(entity, "status", None)),
            "dc_id": getattr(getattr(entity, "photo", None), "dc_id", None) or getattr(entity, "dc_id", None),
            "megagroup": getattr(entity, "megagroup", None),
            "broadcast": getattr(entity, "broadcast", None),
            "verified": getattr(entity, "verified", None),
            "scam": getattr(entity, "scam", None),
            "fake": getattr(entity, "fake", None),
        }
    )


def media_info(message: Any) -> dict[str, Any] | None:
    media = getattr(message, "media", None)
    document = telegram_media.media_document(message)
    file = getattr(message, "file", None)
    sticker = getattr(message, "sticker", None)
    if media is None and document is None and file is None and sticker is None:
        return None

    info = {
        "_": media.__class__.__name__ if media is not None else None,
        "mime_type": telegram_media.media_mime_type(message),
        "file_name": telegram_media.media_file_name(message),
        "file_suffix": telegram_media.media_file_suffix(message),
        "file_size": media_size_bytes(message),
        "is_sticker": telegram_media.media_has_sticker_attribute(message) or bool(sticker),
        "is_tgs_sticker": telegram_media.media_is_tgs_sticker(message),
        "is_motion": telegram_media.media_is_motion(message),
        "width": getattr(file, "width", None) if file is not None else getattr(document, "w", None),
        "height": getattr(file, "height", None) if file is not None else getattr(document, "h", None),
        "duration": getattr(file, "duration", None) if file is not None else getattr(document, "duration", None),
        "sticker": telegram_object_to_plain(sticker, max_depth=2) if sticker is not None else None,
        "document": telegram_object_to_plain(document, max_depth=2) if document is not None else None,
    }
    return strip_empty_values(info)


def telegram_object_to_plain(obj: Any, max_depth: int = 3) -> Any:
    return make_json_safe(obj, max_depth=max_depth)


def make_json_safe(value: Any, max_depth: int = 3, max_string: int = 600, max_items: int = 40) -> Any:
    if max_depth < 0:
        return stringify_value(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return truncate_plain_string(value, max_string)
    if isinstance(value, bytes):
        return f"<bytes len={len(value)}>"
    if isinstance(value, (list, tuple, set)):
        items = [make_json_safe(item, max_depth - 1, max_string, max_items) for item in list(value)[:max_items]]
        if len(value) > max_items:
            items.append(f"... {len(value) - max_items} more")
        return items
    if isinstance(value, dict):
        items: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if str(key).lower() in _SENSITIVE_RAW_KEYS:
                continue
            if index >= max_items:
                items["..."] = f"{len(value) - max_items} more"
                break
            items[str(key)] = make_json_safe(item, max_depth - 1, max_string, max_items)
        return strip_empty_values(items)
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat(sep=" ", timespec="seconds")
        except TypeError:
            return value.isoformat()
        except Exception:
            pass
    if hasattr(value, "to_dict"):
        try:
            data = value.to_dict()
            if isinstance(data, dict) and "_" not in data:
                data = {"_": value.__class__.__name__, **data}
            return make_json_safe(data, max_depth - 1, max_string, max_items)
        except Exception:
            pass
    return truncate_plain_string(str(value), max_string)


def strip_empty_values(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    return {key: value for key, value in data.items() if value not in (None, "", [], {})}


def truncate_plain_string(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"...<truncated {len(value) - limit} chars>"


def stringify_value(value: Any) -> str:
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat(sep=" ", timespec="seconds")
        except TypeError:
            return value.isoformat()
        except Exception:
            pass
    return str(value)


def format_message_info_block(payload: dict[str, Any]) -> str:
    json_text = json.dumps(payload, ensure_ascii=False, indent=4, default=str)
    text = "<blockquote expandable>" + html.escape(json_text, quote=False) + "</blockquote>"
    if len(text) <= TELEGRAM_SAFE_TEXT_LIMIT:
        return text

    compact_payload = dict(payload)
    compact_payload.pop("raw", None)
    json_text = json.dumps(compact_payload, ensure_ascii=False, indent=4, default=str)
    text = "<blockquote expandable>" + html.escape(json_text, quote=False) + "</blockquote>"
    if len(text) <= TELEGRAM_SAFE_TEXT_LIMIT:
        return text
    return "<blockquote expandable>" + html.escape(truncate_plain_string(json_text, 3200), quote=False) + "</blockquote>"


def format_message_info_hint(config: AIReplyConfig) -> str:
    command = next((item for item in config.message_info_command_prefixes if item), "/msg")
    return f"请回复一条消息后发送 <code>{html.escape(command)}</code> 查看该用户和该消息的信息。"


async def collect_short_context(event: Any, config: AIReplyConfig) -> tuple[str, str]:
    message = _event_message(event)
    reply_text = ""
    if message is not None and getattr(message, "is_reply", False):
        replied = await _get_reply_message(message)
        if replied and _message_text(replied):
            reply_text = _message_text(replied)

    context_text = await collect_context_with_reply_text(event, config, reply_text)
    return context_text, reply_text


async def collect_context_with_reply_text(event: Any, config: AIReplyConfig, reply_text: str = "") -> str:
    message = _event_message(event)
    recent_lines: list[str] = []
    client = getattr(event, "client", None)
    chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
    message_id = getattr(message, "id", None)
    if client is not None and chat_id is not None and message_id is not None:
        try:
            async for item in client.iter_messages(chat_id, limit=config.context_limit, max_id=message_id):
                item_text = _message_text(item)
                if item_text:
                    speaker = "我" if getattr(item, "out", False) else f"用户{getattr(item, 'sender_id', '')}"
                    recent_lines.append(f"{speaker}: {item_text}")
        except Exception:
            logger.exception("Failed to collect short AI context")

    recent_lines.reverse()
    context_parts: list[str] = []
    if recent_lines:
        context_parts.append("最近聊天上下文：\n" + "\n".join(recent_lines))
    if reply_text:
        context_parts.append("被回复的消息：\n" + reply_text)
    return "\n\n".join(context_parts)


def media_is_motion(message: Any) -> bool:
    return telegram_media.media_is_motion(message)


def media_may_be_video(message: Any) -> bool:
    return telegram_media.media_may_be_video(message)


def media_is_tgs_sticker(message: Any) -> bool:
    return telegram_media.media_is_tgs_sticker(message)


def media_file_suffix(message: Any) -> str:
    return telegram_media.media_file_suffix(message)


def build_developer_prompt(config: AIReplyConfig) -> str:
    parts = [
        "你是一个运行在 Telegram 群聊中的 AI 助手。",
        "默认使用简体中文回答，除非用户明确要求其他语言。",
        "回答要准确、简洁、可执行；必要时分点说明。",
    ]
    if config.web_search:
        parts.extend(
            [
                "只有在需要最新信息、实时信息、核实事实，或用户提供 URL 需要核对时，才使用 web_search 工具。",
                "如果使用了网页信息，请尽量在回答末尾保留可点击来源。",
            ]
        )
    return "\n".join(parts)


def format_markdown_for_telegram(text: str) -> str:
    if not text:
        return "<i>（模型未返回可显示文本）</i>"
    return html.escape(text)


def format_ai_group_message(
    question: str,
    answer: str,
    model: str,
    quoted_text: str = "",
    answer_is_html: bool = False,
    powered_by: str = "",
    token_stats: str = "",
    elapsed_seconds: float | None = None,
    reasoning_html: str = "",
    service_label: str = "OpenAI Responses",
) -> str:
    safe_question = html.escape(truncate_text(question.strip() or "继续根据上下文回答", 700))
    safe_answer = answer.strip() if answer_is_html else html.escape(truncate_text(answer.strip(), 2600))
    safe_model = html.escape(model.strip() or "unknown")
    safe_service = html.escape(service_label.strip() or "OpenAI Responses")
    parts: list[str] = []
    if quoted_text.strip():
        safe_quoted = html.escape(truncate_text(quoted_text.strip(), 900))
        parts.append("◔_◔ 引用消息：\n\n" f"<blockquote expandable>{safe_quoted}</blockquote>")
    parts.append("◔_◔ 你问：\n\n" f"<blockquote expandable>{safe_question}</blockquote>")
    parts.append(f"✨ <b>{safe_service}：</b>\n" f"<blockquote expandable>{safe_answer}</blockquote>")
    if reasoning_html.strip():
        parts.append("🧠 <b>思考摘要：</b>\n" f"<blockquote expandable>{reasoning_html}</blockquote>")
    parts.append("──────────")
    footer_lines = [f"<i>🚀 {html.escape(powered_by) if powered_by else safe_service + ' × ' + safe_model}</i>"]
    if token_stats:
        footer_lines.append(f"<i>📊 {html.escape(token_stats)}</i>")
    if elapsed_seconds is not None:
        footer_lines.append(f"<i>⏱️ Time: {max(0.0, elapsed_seconds):.1f}s</i>")
    parts.append("\n".join(footer_lines))
    parts.append(f"◆ 当前模型：<code>{safe_model}</code>")
    return "\n\n".join(parts)


def format_ai_setting_message(setting_name: str, value: Any) -> str:
    return f"<b>AI 设置已更新</b>\n{html.escape(setting_name)}: <code>{html.escape(str(value))}</code>"


def parse_bool(value: str) -> bool | None:
    normalized = value.strip().lower()
    if normalized in {"on", "true", "1", "yes", "y"}:
        return True
    if normalized in {"off", "false", "0", "no", "n"}:
        return False
    return None


def _media_mime_type(message: Any) -> str:
    return telegram_media.media_mime_type(message)


def _media_file_name(message: Any) -> str:
    return telegram_media.media_file_name(message)


def _reply_config_from_dict(data: dict[str, Any]) -> AIReplyConfig:
    defaults = AIReplyConfig()
    raw_ctx = data.get("context_limit")
    context_limit = defaults.context_limit if raw_ctx is None or raw_ctx == "" else max(0, int(raw_ctx))
    raw_timeout = data.get("timeout_seconds")
    try:
        parsed_timeout = defaults.timeout_seconds if raw_timeout is None or raw_timeout == "" else float(raw_timeout)
        timeout_seconds = max(5.0, min(parsed_timeout, 600.0)) if math.isfinite(parsed_timeout) else defaults.timeout_seconds
    except (TypeError, ValueError):
        timeout_seconds = defaults.timeout_seconds
    raw_tokens = data.get("max_tokens")
    max_tokens = defaults.max_tokens if raw_tokens is None or raw_tokens == "" else max(256, min(int(raw_tokens), 128000))
    system_prompt = defaults.system_prompt if data.get("system_prompt") is None else str(data.get("system_prompt"))
    return AIReplyConfig(
        system_prompt=system_prompt,
        owner_user_ids=[int(item) for item in data.get("owner_user_ids", []) if str(item).strip()],
        command_prefixes=_clean_list(data.get("command_prefixes")),
        wake_words=_clean_list(data.get("wake_words")),
        reply_triggers=_clean_list(data.get("reply_triggers")),
        context_limit=context_limit,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        reasoning_effort=str(data.get("reasoning_effort") or "none"),
        reasoning_summary=bool(data.get("reasoning_summary", True)),
        web_search=bool(data.get("web_search", True)),
        image_detail=str(data.get("image_detail") or "original"),
        message_info_enabled=bool(data.get("message_info_enabled", True)),
        message_info_command_prefixes=_clean_list(data.get("message_info_command_prefixes")) or ["/msg"],
        settings_store=str(data.get("settings_store") or "runtime/data/ai_settings.json"),
    )


def _clean_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
