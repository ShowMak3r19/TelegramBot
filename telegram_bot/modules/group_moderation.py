from __future__ import annotations

import asyncio
import html
import logging
import re
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from telegram_bot.config import GroupModerationConfig, group_moderation_config_from_dict
from telegram_bot.persistence import ChatHistoryStore, GroupModerationStore
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.telegram_io import (
    event_message,
    get_reply_message,
    is_edited_event,
    is_outgoing,
    message_text,
    safe_delete_message,
    safe_edit_message,
)

from .base import ModuleCard

logger = logging.getLogger(__name__)

try:  # Telethon 在单元测试环境下可缺省，真实运行时使用底层 MTProto 接口
    from telethon.tl import functions as tl_functions, types as tl_types
except ImportError:  # pragma: no cover
    tl_functions = None
    tl_types = None

_URL_RE = re.compile(r"(?:https?://[^\s<>\"'()]+|(?:t\.me|telegram\.me)/[A-Za-z0-9_+/\-?=&#.%]+)", re.I)
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z][A-Za-z0-9_]{3,31}\b")
_CAPTURE_TIMEOUT_SECONDS = 12.0
_MAX_DELETE_HISTORY_ROUNDS = 10


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _format_dt(value: Any) -> str:
    if isinstance(value, datetime):
        try:
            if value.tzinfo is not None:
                return value.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            return value.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return value.isoformat(sep=" ", timespec="seconds")
    return str(value or "").strip()


def _looks_like_int(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if text[0] in "+-":
        return text[1:].isdigit()
    return text.isdigit()


def _normalize_peer_id(value: Any) -> str:
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    return raw


def _same_peer_id(left: Any, right: Any) -> bool:
    a = _normalize_peer_id(left)
    b = _normalize_peer_id(right)
    if not a or not b:
        return False
    if a == b:
        return True
    # 兼容 Channel ID 裸值与 -100 前缀形式
    a_bare = a[4:] if a.startswith("-100") else a.lstrip("-")
    b_bare = b[4:] if b.startswith("-100") else b.lstrip("-")
    return bool(a_bare and a_bare == b_bare)


def _extract_peer_id_from_tl(peer: Any) -> str:
    if peer is None:
        return ""
    for attr in ("user_id", "channel_id", "chat_id", "id"):
        val = getattr(peer, attr, None)
        if val is not None:
            if attr == "channel_id" and _looks_like_int(str(val)) and int(val) > 0:
                return f"-100{int(val)}"
            return str(val)
    return ""


def _peer_is_channel(peer: Any, entity: Any = None) -> bool:
    if peer is not None and (
        getattr(peer, "channel_id", None) is not None
        or type(peer).__name__ in {"PeerChannel", "InputPeerChannel"}
    ):
        return True
    if entity is not None:
        cls_name = type(entity).__name__
        if cls_name in {"Channel", "InputPeerChannel"} or bool(getattr(entity, "broadcast", False)):
            return True
        if getattr(entity, "title", None) and not getattr(entity, "first_name", None):
            return True
    return False


def _is_supergroup(chat: Any, chat_id: Any) -> bool:
    if chat is not None:
        if bool(getattr(chat, "megagroup", False)) or bool(getattr(chat, "gigagroup", False)):
            return True
        if type(chat).__name__ == "Channel":
            return True
    return str(chat_id or "").strip().startswith("-100")


def _is_group_context(event: Any, chat: Any, chat_id: Any) -> bool:
    if bool(getattr(event, "is_private", False)):
        return False
    if chat is not None:
        if bool(getattr(chat, "broadcast", False)) and not bool(getattr(chat, "megagroup", False)):
            return False
        if bool(getattr(chat, "megagroup", False)) or bool(getattr(chat, "gigagroup", False)):
            return True
        cls_name = type(chat).__name__
        if cls_name == "Chat":
            return True
        if cls_name == "User":
            return False
    if bool(getattr(event, "is_group", False)):
        return True
    cid = str(chat_id or "").strip()
    if cid.startswith("-"):
        return True
    return False


def parse_moderation_command(
    text: str,
    kick_prefixes: list[str],
    unkick_prefixes: list[str],
) -> dict[str, str] | None:
    """精确匹配群管指令前缀，避免普通聊天中的关键字误触发。"""
    normalized = (text or "").strip()
    if not normalized:
        return None
    candidates: list[tuple[str, str]] = []
    for prefix in kick_prefixes:
        cleaned = str(prefix or "").strip()
        if cleaned:
            candidates.append(("kick", cleaned))
    for prefix in unkick_prefixes:
        cleaned = str(prefix or "").strip()
        if cleaned:
            candidates.append(("unkick", cleaned))
    candidates.sort(key=lambda item: len(item[1]), reverse=True)

    lowered = normalized.lower()
    for action, prefix in candidates:
        low_prefix = prefix.lower()
        if lowered == low_prefix:
            return {"action": action, "prefix": prefix, "args": ""}
        if lowered.startswith(low_prefix) and len(normalized) > len(prefix) and normalized[len(prefix)].isspace():
            return {"action": action, "prefix": prefix, "args": normalized[len(prefix) :].strip()}
    return None


def _looks_like_target_token(token: str) -> bool:
    cleaned = str(token or "").strip()
    if not cleaned:
        return False
    if cleaned.startswith("@") and len(cleaned) >= 2:
        return True
    if _looks_like_int(cleaned):
        return True
    if re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/[A-Za-z0-9_]+$", cleaned, re.I):
        return True
    return False


def _split_target_and_reason(args: str, *, prefer_reason_only: bool = False) -> tuple[str, str]:
    cleaned = (args or "").strip()
    if not cleaned:
        return "", ""
    if prefer_reason_only:
        return "", cleaned
    parts = cleaned.split(None, 1)
    first = parts[0].strip()
    rest = parts[1].strip() if len(parts) > 1 else ""
    if _looks_like_target_token(first):
        return first, rest
    return "", cleaned


def _detect_media_type(message: Any) -> tuple[str, bool]:
    media = getattr(message, "media", None)
    if getattr(message, "sticker", None) is not None:
        return "sticker", True
    if getattr(message, "gif", None) is not None:
        return "gif", True
    if getattr(message, "video", None) is not None or getattr(message, "video_note", None) is not None:
        return "video", True
    if getattr(message, "voice", None) is not None:
        return "voice", True
    if getattr(message, "audio", None) is not None:
        return "audio", True
    if getattr(message, "photo", None) is not None:
        return "photo", True
    if getattr(message, "document", None) is not None:
        return "document", True
    if getattr(message, "poll", None) is not None:
        return "poll", True
    if getattr(message, "contact", None) is not None:
        return "contact", True
    if getattr(message, "geo", None) is not None or getattr(message, "venue", None) is not None:
        return "geo", True
    if getattr(message, "web_preview", None) is not None:
        return "webpage", True
    if media is not None:
        cls_name = type(media).__name__.lower()
        for key in ("photo", "document", "webpage", "poll", "contact", "geo", "dice", "invoice", "game"):
            if key in cls_name:
                return key, True
        return cls_name or "media", True
    return "none", False


def _extract_links_and_meta(message: Any, text: str) -> tuple[list[str], dict[str, Any]]:
    links: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        cleaned = str(item or "").strip().rstrip(".,;:!?)]}，。；：！？】）")
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        links.append(cleaned)

    for match in _URL_RE.findall(text or ""):
        _add(match)
    for match in _MENTION_RE.findall(text or ""):
        _add(match)

    entities = getattr(message, "entities", None) or []
    for ent in entities:
        ent_url = getattr(ent, "url", None)
        if ent_url:
            _add(str(ent_url))

    button_urls: list[str] = []
    reply_markup = getattr(message, "reply_markup", None)
    rows = getattr(reply_markup, "rows", None) or []
    for row in rows:
        for btn in getattr(row, "buttons", None) or []:
            btn_url = getattr(btn, "url", None)
            if btn_url:
                button_urls.append(str(btn_url))
                _add(str(btn_url))
    buttons = getattr(message, "buttons", None) or []
    if isinstance(buttons, (list, tuple)):
        for row in buttons:
            if not isinstance(row, (list, tuple)):
                continue
            for btn in row:
                btn_url = getattr(btn, "url", None)
                if btn_url and str(btn_url) not in button_urls:
                    button_urls.append(str(btn_url))
                    _add(str(btn_url))

    webpage = getattr(message, "web_preview", None)
    if webpage is None:
        media = getattr(message, "media", None)
        webpage = getattr(media, "webpage", None)
    webpage_url = str(getattr(webpage, "url", "") or "").strip()
    webpage_title = str(getattr(webpage, "title", "") or "").strip()[:160]
    webpage_site = str(getattr(webpage, "site_name", "") or "").strip()[:80]
    if webpage_url:
        _add(webpage_url)

    meta: dict[str, Any] = {
        "text_length": len(text or ""),
        "line_count": len((text or "").splitlines()) if text else 0,
        "has_buttons": bool(button_urls or rows or buttons),
    }
    if button_urls:
        meta["button_urls"] = button_urls[:20]
    if webpage_title:
        meta["webpage_title"] = webpage_title
    if webpage_site:
        meta["webpage_site_name"] = webpage_site
    via_bot_id = getattr(message, "via_bot_id", None)
    if via_bot_id is not None:
        meta["via_bot_id"] = str(via_bot_id)
    return links[:50], meta


def _extract_forward_info(message: Any) -> tuple[bool, str]:
    fwd = getattr(message, "fwd_from", None) or getattr(message, "forward", None)
    if fwd is None:
        return False, ""
    from_name = str(getattr(fwd, "from_name", "") or "").strip()
    from_id = getattr(fwd, "from_id", None)
    if from_name:
        return True, from_name[:180]
    peer_id = _extract_peer_id_from_tl(from_id)
    if peer_id:
        return True, peer_id
    chat_obj = getattr(fwd, "chat", None) or getattr(fwd, "sender", None)
    if chat_obj is not None:
        label = _entity_display_name(chat_obj)
        if label:
            return True, label[:180]
    return True, "forwarded"


def _entity_display_name(entity: Any, fallback_id: str = "") -> str:
    if entity is None:
        return fallback_id or "未知账号"
    title = str(getattr(entity, "title", "") or "").strip()
    first = str(getattr(entity, "first_name", "") or "").strip()
    last = str(getattr(entity, "last_name", "") or "").strip()
    full_name = " ".join(part for part in (first, last) if part).strip() or title
    username = str(getattr(entity, "username", "") or "").strip().lstrip("@")
    if full_name:
        return full_name
    if username:
        return f"@{username}"
    eid = getattr(entity, "id", None)
    return str(eid) if eid is not None else (fallback_id or "未知账号")


def _format_target_label(target_info: dict[str, Any]) -> str:
    name = str(target_info.get("target_name") or "").strip()
    username = str(target_info.get("target_username") or "").strip().lstrip("@")
    tid = str(target_info.get("target_id") or "").strip()
    kind_prefix = "[频道马甲] " if target_info.get("target_kind") == "channel" else ""
    if name and username and name.lower() != f"@{username.lower()}":
        return f"{kind_prefix}{name} (@{username})"
    if name:
        return f"{kind_prefix}{name}"
    if username:
        return f"{kind_prefix}@{username}"
    return f"{kind_prefix}{tid or '未知账号'}"


def _build_target_info(
    entity: Any,
    *,
    peer: Any = None,
    fallback_id: str = "",
) -> dict[str, Any]:
    is_channel = _peer_is_channel(peer, entity)
    raw_id = getattr(entity, "id", None)
    if raw_id is not None:
        if is_channel and _looks_like_int(str(raw_id)) and int(raw_id) > 0:
            target_id = f"-100{int(raw_id)}"
        else:
            target_id = str(raw_id)
    else:
        target_id = _extract_peer_id_from_tl(peer) or str(fallback_id or "").strip()

    first_name = str(getattr(entity, "first_name", "") or "").strip() if entity is not None else ""
    last_name = str(getattr(entity, "last_name", "") or "").strip() if entity is not None else ""
    username = str(getattr(entity, "username", "") or "").strip().lstrip("@") if entity is not None else ""
    target_name = _entity_display_name(entity, target_id)
    return {
        "target_id": target_id,
        "target_kind": "channel" if is_channel else "user",
        "target_name": target_name,
        "target_username": username,
        "target_first_name": first_name,
        "target_last_name": last_name,
        "target_is_bot": bool(getattr(entity, "bot", False)) if entity is not None else False,
        "target_is_scam": bool(getattr(entity, "scam", False)) if entity is not None else False,
        "target_is_fake": bool(getattr(entity, "fake", False)) if entity is not None else False,
        "entity": entity,
        "peer": peer,
    }


def _humanize_telegram_error(exc: Exception) -> str:
    cls_name = type(exc).__name__
    text = str(exc or "").strip()
    lowered = f"{cls_name} {text}".lower()
    if "chatadminrequired" in lowered or "admin_rank" in lowered:
        return "当前账号缺少该群的管理员封禁或删消息权限"
    if "useradmininvalid" in lowered:
        return "无法操作群主或其他管理员"
    if "channelprivate" in lowered:
        return "无权访问该群组或已被移出群组"
    if "useridinvalid" in lowered or "peeridinvalid" in lowered or "cannot find any entity" in lowered:
        return "未找到目标用户或频道马甲"
    if "messageidinvalid" in lowered or "messagedeleteforbidden" in lowered:
        return "目标消息已不存在或无权删除"
    if "floodwait" in lowered:
        return "触发 Telegram 频率限制，请稍后重试"
    return text or cls_name


class GroupModerationModule:
    def __init__(
        self,
        card: ModuleCard,
        config: GroupModerationConfig,
        project_root: Path | None = None,
        chat_history: ChatHistoryStore | None = None,
    ) -> None:
        self.card = card
        self.config = config
        self.project_root = project_root
        self.chat_history = chat_history
        self._programmatic_message_checker: Callable[[Any], bool] | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self.store = GroupModerationStore(self._resolve_db_path())
        self._sync_card_state()

    def set_programmatic_message_checker(self, checker: Callable[[Any], bool]) -> None:
        self._programmatic_message_checker = checker

    def _resolve_db_path(self) -> Path | None:
        configured = str(self.config.database_path or "").strip()
        if not configured:
            return None
        path = Path(configured)
        if not path.is_absolute() and self.project_root is not None:
            path = self.project_root / path
        return path

    async def start(self) -> None:
        self.card.status = "running"
        self._sync_card_state()

    async def stop(self) -> None:
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)
            self._bg_tasks.clear()
        self.store.close()
        self.card.status = "stopped"

    def update_config(self, values: dict[str, Any]) -> None:
        data = values.get("group_moderation", values)
        if not isinstance(data, dict):
            return
        prev_db = self._resolve_db_path()
        self.config = group_moderation_config_from_dict({**asdict(self.config), **data})
        next_db = self._resolve_db_path()
        if prev_db != next_db:
            self.store.close()
            self.store = GroupModerationStore(next_db)
        self._sync_card_state()

    def _sync_card_state(self) -> None:
        self.card.config = asdict(self.config)
        try:
            counts = self.store.counts()
            latest = self.store.latest_action()
        except Exception:
            counts = {"all": 0, "kick": 0, "unkick": 0, "failed": 0, "spam_messages": 0, "unique_banned_targets": 0}
            latest = None
        self.card.metrics = {
            "counts": counts,
            "last": latest or {},
            "database_path": self.config.database_path,
        }

    def query_actions(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        filter_key: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        return self.store.query_actions(
            page=page,
            page_size=page_size,
            filter_key=filter_key,
            query=query,
        )

    def get_action_detail(self, action_id: int) -> dict[str, Any] | None:
        action = self.store.get_action(action_id)
        if action is None:
            return None
        return {
            "action": action,
            "messages": self.store.get_action_messages(action_id),
        }

    def export_spam_samples(self, *, chat_id: str = "", limit: int = 50_000) -> list[dict[str, Any]]:
        return self.store.export_spam_samples(chat_id=chat_id, limit=limit)

    def _is_programmatic_message(self, message: Any) -> bool:
        if self._programmatic_message_checker is None or message is None:
            return False
        try:
            return bool(self._programmatic_message_checker(message))
        except Exception:
            logger.exception("Group moderation programmatic message check failed")
            return False

    def _chat_allowed(self, chat_id: Any, chat: Any) -> bool:
        allowed = [str(item).strip() for item in self.config.allowed_groups if str(item).strip()]
        if not allowed:
            return True
        cid = str(chat_id or "").strip()
        if cid and any(_same_peer_id(cid, item) for item in allowed if _looks_like_int(item)):
            return True
        username = str(getattr(chat, "username", "") or "").strip().lstrip("@").lower()
        if username:
            allowed_names = {item.lstrip("@").lower() for item in allowed if not _looks_like_int(item)}
            if username in allowed_names:
                return True
        return False

    def _schedule_delete(self, message: Any, delay_seconds: float, reason: str) -> None:
        if message is None:
            return
        if delay_seconds <= 0:
            task = asyncio.create_task(safe_delete_message(message, reason))
        else:
            async def _delayed() -> None:
                try:
                    await asyncio.sleep(delay_seconds)
                    await safe_delete_message(message, reason)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.debug("Scheduled command cleanup failed: %s", reason, exc_info=True)

            task = asyncio.create_task(_delayed())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _finish_command_message(
        self,
        message: Any,
        feedback_html: str,
        *,
        is_error: bool = False,
    ) -> None:
        if message is None:
            return
        delay = max(0, int(self.config.feedback_delete_after_seconds))
        if not is_error and self.config.delete_command and delay == 0:
            await safe_delete_message(message, "group_moderation_silent_cleanup")
            return
        await safe_edit_message(message, feedback_html, parse_mode="html")
        if self.config.delete_command:
            cleanup_delay = max(3, delay) if is_error else delay
            self._schedule_delete(message, float(cleanup_delay), "group_moderation_feedback_cleanup")

    async def handle_message(self, event: Any) -> HandlerResult:
        if is_edited_event(event) or not is_outgoing(event):
            return HandlerResult.ignored(self.card.id)
        message = event_message(event)
        if self._is_programmatic_message(message):
            return HandlerResult.ignored(self.card.id)

        parsed = parse_moderation_command(
            message_text(message or event),
            self.config.kick_command_prefixes,
            self.config.unkick_command_prefixes,
        )
        if parsed is None:
            return HandlerResult.ignored(self.card.id)

        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        chat = await self._resolve_chat(event, message, chat_id)
        if not self._chat_allowed(chat_id, chat):
            return HandlerResult.ignored(self.card.id)

        if not _is_group_context(event, chat, chat_id):
            await self._finish_command_message(message, "⚠️ 群组管理指令仅支持在群组中使用。", is_error=True)
            return HandlerResult.handled(self.card.id, "group moderation ignored non-group")

        client = getattr(event, "client", None)
        if client is None:
            await self._finish_command_message(message, "⚠️ Telegram 客户端未就绪，请稍后重试。", is_error=True)
            return HandlerResult.failed(self.card.id, "Telegram client unavailable")

        action = parsed["action"]
        if action == "kick":
            return await self._handle_kick(event, message, client, chat, chat_id, parsed)
        return await self._handle_unkick(event, message, client, chat, chat_id, parsed)

    async def _resolve_chat(self, event: Any, message: Any, chat_id: Any) -> Any:
        chat = getattr(event, "chat", None) or getattr(message, "chat", None)
        if chat is None and hasattr(event, "get_chat"):
            try:
                chat = await event.get_chat()
            except Exception:
                chat = None
        if chat is None and hasattr(message, "get_chat"):
            try:
                chat = await message.get_chat()
            except Exception:
                chat = None
        client = getattr(event, "client", None)
        if chat is None and client is not None and chat_id is not None and hasattr(client, "get_entity"):
            try:
                chat = await client.get_entity(chat_id)
            except Exception:
                chat = None
        return chat

    async def _resolve_replied_target(self, client: Any, replied: Any, chat_id: Any) -> tuple[dict[str, Any] | None, str]:
        from_id = getattr(replied, "from_id", None)
        sender_id = getattr(replied, "sender_id", None)
        sender = getattr(replied, "sender", None)
        if sender is None and hasattr(replied, "get_sender"):
            try:
                sender = await replied.get_sender()
            except Exception:
                sender = None

        raw_sender_id = _extract_peer_id_from_tl(from_id) or _normalize_peer_id(sender_id)
        if not raw_sender_id and sender is None:
            return None, "无法封禁匿名群管理员发送的消息"
        if raw_sender_id and _same_peer_id(raw_sender_id, chat_id):
            return None, "无法封禁匿名群管理员发送的消息"

        if sender is None and raw_sender_id and hasattr(client, "get_entity"):
            try:
                lookup: Any = int(raw_sender_id) if _looks_like_int(raw_sender_id) else raw_sender_id
                sender = await client.get_entity(lookup)
            except Exception:
                sender = None

        target_info = _build_target_info(sender, peer=from_id, fallback_id=raw_sender_id)
        if not target_info["target_id"]:
            return None, "未能识别被回复消息的发送者"
        if _same_peer_id(target_info["target_id"], chat_id):
            return None, "无法封禁匿名群管理员发送的消息"
        return target_info, ""

    async def _resolve_arg_target(self, client: Any, raw_target: str) -> tuple[dict[str, Any] | None, str]:
        cleaned = str(raw_target or "").strip()
        if not cleaned:
            return None, "请指定目标用户（@用户名 或 用户 ID）"
        lookup: Any = int(cleaned) if _looks_like_int(cleaned) else cleaned
        entity = None
        if hasattr(client, "get_entity"):
            try:
                entity = await client.get_entity(lookup)
            except Exception as exc:
                if _looks_like_int(cleaned):
                    return _build_target_info(None, fallback_id=cleaned), ""
                return None, f"未找到目标账号：{html.escape(_humanize_telegram_error(exc))}"
        if entity is None and not _looks_like_int(cleaned):
            return None, "未能解析目标账号"
        return _build_target_info(entity, fallback_id=cleaned if _looks_like_int(cleaned) else ""), ""

    async def _check_kick_safety(
        self,
        client: Any,
        chat_peer: Any,
        target_info: dict[str, Any],
    ) -> str:
        target_id = target_info["target_id"]
        me = None
        if hasattr(client, "get_me"):
            try:
                me = await client.get_me()
            except Exception:
                me = None
        if me is not None and _same_peer_id(getattr(me, "id", ""), target_id):
            return "不能封禁当前登录账号自己"

        target_lookup = target_info.get("entity") or target_info.get("peer") or (
            int(target_id) if _looks_like_int(target_id) else target_id
        )
        if target_info.get("target_kind") == "user" and hasattr(client, "get_permissions"):
            try:
                perms = await client.get_permissions(chat_peer, target_lookup)
                if getattr(perms, "is_creator", False) or getattr(perms, "is_admin", False):
                    return "不能封禁群主或其他管理员"
            except Exception:
                pass

        if me is not None and hasattr(client, "get_permissions"):
            try:
                my_perms = await client.get_permissions(chat_peer, me)
                is_creator = bool(getattr(my_perms, "is_creator", False))
                is_admin = bool(getattr(my_perms, "is_admin", False))
                if not is_creator and not is_admin:
                    return "当前账号不是该群管理员，无权执行封禁"
                if is_admin and not is_creator and getattr(my_perms, "ban_users", True) is False:
                    return "当前管理员权限缺少「封禁用户」权限"
            except Exception:
                pass
        return ""

    async def _capture_target_messages(
        self,
        client: Any,
        chat_peer: Any,
        chat_id: str,
        chat_title: str,
        target_info: dict[str, Any],
        replied: Any | None,
    ) -> tuple[list[dict[str, Any]], list[int]]:
        """在删消息前尽量抓全目标账号在本群的发言，供审计复查与未来自动禁言训练使用。"""
        captured_at = _now_str()
        by_msg_id: dict[int, dict[str, Any]] = {}
        synthetic_rows: list[dict[str, Any]] = []
        album_ids: set[int] = set()
        replied_grouped_id = str(getattr(replied, "grouped_id", "") or "").strip() if replied is not None else ""
        replied_msg_id = int(getattr(replied, "id", 0) or 0) if replied is not None else 0
        if replied_msg_id > 0:
            album_ids.add(replied_msg_id)

        def _build_record(msg_obj: Any, *, is_trigger: bool, source: str) -> dict[str, Any]:
            text = message_text(msg_obj)
            media_type, has_media = _detect_media_type(msg_obj)
            is_forward, forward_from = _extract_forward_info(msg_obj)
            links, raw_meta = _extract_links_and_meta(msg_obj, text)
            raw_meta["source"] = source
            raw_meta["target_is_bot"] = bool(target_info.get("target_is_bot"))
            raw_meta["target_is_scam"] = bool(target_info.get("target_is_scam"))
            raw_meta["target_is_fake"] = bool(target_info.get("target_is_fake"))
            reply_to = getattr(msg_obj, "reply_to_msg_id", None)
            if reply_to is None:
                reply_header = getattr(msg_obj, "reply_to", None)
                reply_to = getattr(reply_header, "reply_to_msg_id", 0)
            grouped_id = str(getattr(msg_obj, "grouped_id", "") or "").strip()
            msg_id = int(getattr(msg_obj, "id", 0) or 0)
            if replied_grouped_id and grouped_id == replied_grouped_id and msg_id > 0:
                album_ids.add(msg_id)
            return {
                "captured_at": captured_at,
                "chat_id": chat_id,
                "chat_title": chat_title,
                "target_id": target_info["target_id"],
                "target_kind": target_info["target_kind"],
                "target_name": target_info["target_name"],
                "target_username": target_info["target_username"],
                "message_id": msg_id,
                "message_date": _format_dt(getattr(msg_obj, "date", None)),
                "is_trigger": is_trigger,
                "text": text,
                "media_type": media_type,
                "has_media": has_media,
                "is_forward": is_forward,
                "forward_from": forward_from,
                "extracted_links": links,
                "reply_to_msg_id": int(reply_to or 0),
                "grouped_id": grouped_id,
                "raw_meta": raw_meta,
            }

        def _merge(rec: dict[str, Any]) -> None:
            mid = int(rec.get("message_id") or 0)
            if mid <= 0:
                synthetic_rows.append(rec)
                return
            existing = by_msg_id.get(mid)
            if existing is None:
                by_msg_id[mid] = rec
                return
            if rec.get("is_trigger") and not existing.get("is_trigger"):
                existing["is_trigger"] = True
            if not existing.get("text") and rec.get("text"):
                existing["text"] = rec["text"]

        if replied is not None:
            _merge(_build_record(replied, is_trigger=True, source="trigger"))

        limit = max(1, int(self.config.capture_history_limit))
        if hasattr(client, "iter_messages"):
            target_lookup = target_info.get("entity") or target_info.get("peer") or (
                int(target_info["target_id"]) if _looks_like_int(target_info["target_id"]) else target_info["target_id"]
            )

            async def _fetch_live() -> None:
                async for msg in client.iter_messages(chat_peer, from_user=target_lookup, limit=limit):
                    msg_id = int(getattr(msg, "id", 0) or 0)
                    _merge(
                        _build_record(
                            msg,
                            is_trigger=(replied_msg_id > 0 and msg_id == replied_msg_id),
                            source="telegram_history",
                        )
                    )

            try:
                await asyncio.wait_for(_fetch_live(), timeout=_CAPTURE_TIMEOUT_SECONDS)
            except Exception as exc:
                logger.debug("Live spam history capture skipped/partial (chat=%s target=%s): %s", chat_id, target_info["target_id"], exc)

        if self.chat_history is not None and _looks_like_int(chat_id) and _looks_like_int(target_info["target_id"]):
            try:
                stored_msgs = self.chat_history.get_user_messages(chat_id, target_info["target_id"], limit=limit)
            except Exception as exc:
                logger.debug("Local chat history fallback capture failed: %s", exc)
                stored_msgs = []
            for stored in stored_msgs:
                if stored.message_id in by_msg_id:
                    continue
                links, raw_meta = _extract_links_and_meta(None, stored.text)
                raw_meta["source"] = "local_chat_history"
                raw_meta["target_is_bot"] = bool(target_info.get("target_is_bot"))
                raw_meta["target_is_scam"] = bool(target_info.get("target_is_scam"))
                raw_meta["target_is_fake"] = bool(target_info.get("target_is_fake"))
                _merge(
                    {
                        "captured_at": captured_at,
                        "chat_id": chat_id,
                        "chat_title": chat_title,
                        "target_id": target_info["target_id"],
                        "target_kind": target_info["target_kind"],
                        "target_name": target_info["target_name"],
                        "target_username": target_info["target_username"],
                        "message_id": int(stored.message_id),
                        "message_date": _format_dt(stored.sent_at),
                        "is_trigger": (replied_msg_id > 0 and int(stored.message_id) == replied_msg_id),
                        "text": stored.text,
                        "media_type": "none",
                        "has_media": False,
                        "is_forward": False,
                        "forward_from": "",
                        "extracted_links": links,
                        "reply_to_msg_id": int(stored.reply_to_message_id or 0),
                        "grouped_id": "",
                        "raw_meta": raw_meta,
                    }
                )

        ordered = sorted(
            by_msg_id.values(),
            key=lambda item: (0 if item.get("is_trigger") else 1, -int(item.get("message_id") or 0)),
        )
        ordered.extend(synthetic_rows)
        return ordered, sorted(album_ids)

    async def _resolve_unkick_peer(self, client: Any, chat_peer: Any, target_info: dict[str, Any]) -> Any:
        target_id = str(target_info.get("target_id") or "").strip()
        target_username = str(target_info.get("target_username") or "").strip().lstrip("@")
        candidates: list[Any] = []
        if target_id:
            candidates.append(int(target_id) if _looks_like_int(target_id) else target_id)
        if target_username:
            candidates.append(f"@{target_username}")

        if hasattr(client, "get_input_entity"):
            for cand in candidates:
                try:
                    return await client.get_input_entity(cand)
                except Exception:
                    continue
        if hasattr(client, "get_entity"):
            for cand in candidates:
                try:
                    return await client.get_entity(cand)
                except Exception:
                    continue
        # 兜底：若重启后本地 session 缓存未命中无用户名账号，从本群封禁名单检索对应实体
        if (
            target_id
            and tl_types is not None
            and hasattr(client, "iter_participants")
            and hasattr(tl_types, "ChannelParticipantsKicked")
        ):
            try:
                async for participant in client.iter_participants(
                    chat_peer,
                    filter=tl_types.ChannelParticipantsKicked(""),
                    limit=200,
                ):
                    if _same_peer_id(getattr(participant, "id", ""), target_id):
                        return participant
            except Exception:
                pass
        return candidates[0] if candidates else target_id

    async def _resolve_input_entities(
        self,
        client: Any,
        chat_peer: Any,
        target_peer: Any,
    ) -> tuple[Any, Any]:
        input_chat = chat_peer
        input_target = target_peer
        if hasattr(client, "get_input_entity"):
            try:
                input_chat = await client.get_input_entity(chat_peer)
            except Exception:
                input_chat = chat_peer
            try:
                input_target = await client.get_input_entity(target_peer)
            except Exception:
                input_target = target_peer
        return input_chat, input_target

    async def _execute_report_spam(
        self,
        client: Any,
        input_chat: Any,
        input_target: Any,
        message_ids: list[int],
    ) -> bool:
        if not message_ids:
            return False
        if hasattr(client, "report_spam"):
            try:
                await client.report_spam(input_chat, input_target, message_ids[:20])
                return True
            except Exception as exc:
                logger.warning("Report spam failed: %s", exc)
                return False
        if tl_functions is not None and callable(client):
            try:
                await client(
                    tl_functions.channels.ReportSpamRequest(
                        channel=input_chat,
                        participant=input_target,
                        id=message_ids[:20],
                    )
                )
                return True
            except Exception as exc:
                logger.warning("ReportSpamRequest failed: %s", exc)
        return False

    async def _execute_ban(
        self,
        client: Any,
        chat_peer: Any,
        chat: Any,
        chat_id: Any,
        target_peer: Any,
        *,
        revoke_basic_history: bool,
    ) -> None:
        supergroup = _is_supergroup(chat, chat_id)
        input_chat, input_target = await self._resolve_input_entities(client, chat_peer, target_peer)
        if supergroup:
            if tl_functions is not None and tl_types is not None and callable(client):
                rights = tl_types.ChatBannedRights(until_date=None, view_messages=True)
                await client(
                    tl_functions.channels.EditBannedRequest(
                        channel=input_chat,
                        participant=input_target,
                        banned_rights=rights,
                    )
                )
                return
            if hasattr(client, "edit_permissions"):
                await client.edit_permissions(chat_peer, target_peer, view_messages=False)
                return
            if hasattr(client, "kick_participant"):
                await client.kick_participant(chat_peer, target_peer)
                return
            raise RuntimeError("当前 Telegram 客户端不支持封禁成员操作")

        # 普通群（Basic Group）
        if tl_functions is not None and callable(client) and _looks_like_int(str(chat_id)):
            basic_chat_id = abs(int(str(chat_id)))
            try:
                await client(
                    tl_functions.messages.DeleteChatUserRequest(
                        chat_id=basic_chat_id,
                        user_id=input_target,
                        revoke_history=revoke_basic_history,
                    )
                )
                return
            except Exception:
                if hasattr(client, "kick_participant"):
                    await client.kick_participant(chat_peer, target_peer)
                    return
                raise
        if hasattr(client, "kick_participant"):
            await client.kick_participant(chat_peer, target_peer)
            return
        if hasattr(client, "edit_permissions"):
            await client.edit_permissions(chat_peer, target_peer, view_messages=False)
            return
        raise RuntimeError("当前 Telegram 客户端不支持移出普通群成员")

    async def _execute_delete_messages(
        self,
        client: Any,
        chat_peer: Any,
        chat: Any,
        chat_id: Any,
        target_peer: Any,
        *,
        album_ids: list[int],
        captured_ids: list[int],
    ) -> tuple[bool, str]:
        supergroup = _is_supergroup(chat, chat_id)
        deleted_all = False
        notes: list[str] = []

        if album_ids and hasattr(client, "delete_messages"):
            try:
                await client.delete_messages(chat_peer, album_ids, revoke=True)
            except TypeError:
                await client.delete_messages(chat_peer, album_ids)
            except Exception as exc:
                logger.debug("Deleting trigger message(s) returned warning: %s", exc)

        if self.config.delete_all_messages:
            if supergroup:
                input_chat, input_target = await self._resolve_input_entities(client, chat_peer, target_peer)
                if tl_functions is not None and callable(client):
                    try:
                        for _ in range(_MAX_DELETE_HISTORY_ROUNDS):
                            res = await client(
                                tl_functions.channels.DeleteParticipantHistoryRequest(
                                    channel=input_chat,
                                    participant=input_target,
                                )
                            )
                            offset = int(getattr(res, "offset", 0) or 0)
                            if offset <= 0:
                                break
                        deleted_all = True
                    except Exception as exc:
                        logger.warning("DeleteParticipantHistoryRequest failed: %s", exc)
                        notes.append(f"清空历史消息失败：{_humanize_telegram_error(exc)}")
                        if captured_ids and hasattr(client, "delete_messages"):
                            try:
                                await client.delete_messages(chat_peer, captured_ids, revoke=True)
                            except Exception:
                                pass
                elif hasattr(client, "delete_participant_history"):
                    await client.delete_participant_history(chat_peer, target_peer)
                    deleted_all = True
                elif captured_ids and hasattr(client, "delete_messages"):
                    try:
                        await client.delete_messages(chat_peer, captured_ids, revoke=True)
                    except TypeError:
                        await client.delete_messages(chat_peer, captured_ids)
                    deleted_all = True
            else:
                notes.append("普通群不支持一键清空全部历史，已尽力删除可撤回消息")
                if captured_ids and hasattr(client, "delete_messages"):
                    try:
                        await client.delete_messages(chat_peer, captured_ids, revoke=True)
                    except TypeError:
                        await client.delete_messages(chat_peer, captured_ids)
                    except Exception:
                        pass

        return deleted_all, "；".join(notes)

    async def _handle_kick(
        self,
        event: Any,
        message: Any,
        client: Any,
        chat: Any,
        chat_id: Any,
        parsed: dict[str, str],
    ) -> HandlerResult:
        chat_id_str = str(chat_id or "")
        chat_title = str(getattr(chat, "title", "") or getattr(chat, "username", "") or chat_id_str).strip()
        chat_username = str(getattr(chat, "username", "") or "").strip().lstrip("@")
        replied = await get_reply_message(message)

        if replied is not None:
            target_info, err = await self._resolve_replied_target(client, replied, chat_id)
            _, reason = _split_target_and_reason(parsed["args"], prefer_reason_only=True)
        else:
            raw_target, reason = _split_target_and_reason(parsed["args"], prefer_reason_only=False)
            if not raw_target:
                prefix = html.escape(parsed["prefix"])
                await self._finish_command_message(
                    message,
                    f"用法：回复广告消息发送 <code>{prefix}</code>，或发送 <code>{prefix} @用户名</code>",
                    is_error=True,
                )
                return HandlerResult.handled(self.card.id, "kick missing target")
            target_info, err = await self._resolve_arg_target(client, raw_target)

        if err or target_info is None:
            await self._finish_command_message(message, f"⚠️ {err or '无法识别目标账号'}", is_error=True)
            return HandlerResult.handled(self.card.id, "kick target rejected", {"error": err})

        chat_peer = chat if chat is not None else chat_id
        safety_error = await self._check_kick_safety(client, chat_peer, target_info)
        if safety_error:
            self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "kick",
                    "status": "failed",
                    "source": "command",
                    "chat_id": chat_id_str,
                    "chat_title": chat_title,
                    "chat_username": chat_username,
                    "target_id": target_info["target_id"],
                    "target_kind": target_info["target_kind"],
                    "target_name": target_info["target_name"],
                    "target_username": target_info["target_username"],
                    "target_first_name": target_info["target_first_name"],
                    "target_last_name": target_info["target_last_name"],
                    "target_is_bot": target_info["target_is_bot"],
                    "target_is_scam": target_info["target_is_scam"],
                    "target_is_fake": target_info["target_is_fake"],
                    "trigger_message_id": int(getattr(replied, "id", 0) or 0) if replied is not None else 0,
                    "trigger_text": message_text(replied) if replied is not None else "",
                    "reason": reason,
                    "detail": safety_error,
                }
            )
            self._sync_card_state()
            await self._finish_command_message(message, f"⚠️ {html.escape(safety_error)}", is_error=True)
            return HandlerResult.handled(self.card.id, "kick safety blocked", {"reason": safety_error})

        # 关键顺序：必须在删除任何消息前完整采集该广告账号的发言样本
        captured_messages, album_ids = await self._capture_target_messages(
            client,
            chat_peer,
            chat_id_str,
            chat_title,
            target_info,
            replied,
        )
        captured_msg_ids = [
            int(item["message_id"]) for item in captured_messages if int(item.get("message_id") or 0) > 0
        ]
        trigger_msg_id = int(getattr(replied, "id", 0) or 0) if replied is not None else (
            captured_msg_ids[0] if captured_msg_ids else 0
        )
        trigger_text = message_text(replied) if replied is not None else (
            str(captured_messages[0].get("text") or "") if captured_messages else ""
        )

        target_peer = target_info.get("entity") or target_info.get("peer") or (
            int(target_info["target_id"]) if _looks_like_int(target_info["target_id"]) else target_info["target_id"]
        )
        reported_spam = False
        if self.config.report_spam and _is_supergroup(chat, chat_id) and captured_msg_ids:
            input_chat, input_target = await self._resolve_input_entities(client, chat_peer, target_peer)
            reported_spam = await self._execute_report_spam(client, input_chat, input_target, captured_msg_ids)

        try:
            await self._execute_ban(
                client,
                chat_peer,
                chat,
                chat_id,
                target_peer,
                revoke_basic_history=self.config.delete_all_messages,
            )
        except Exception as exc:
            err_msg = _humanize_telegram_error(exc)
            logger.warning("Kick failed: chat_id=%s target_id=%s error=%s", chat_id_str, target_info["target_id"], exc)
            self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "kick",
                    "status": "failed",
                    "source": "command",
                    "chat_id": chat_id_str,
                    "chat_title": chat_title,
                    "chat_username": chat_username,
                    "target_id": target_info["target_id"],
                    "target_kind": target_info["target_kind"],
                    "target_name": target_info["target_name"],
                    "target_username": target_info["target_username"],
                    "target_first_name": target_info["target_first_name"],
                    "target_last_name": target_info["target_last_name"],
                    "target_is_bot": target_info["target_is_bot"],
                    "target_is_scam": target_info["target_is_scam"],
                    "target_is_fake": target_info["target_is_fake"],
                    "trigger_message_id": trigger_msg_id,
                    "trigger_text": trigger_text,
                    "reported_spam": reported_spam,
                    "reason": reason,
                    "detail": f"封禁失败：{err_msg}",
                }
            )
            self._sync_card_state()
            await self._finish_command_message(message, f"❌ 封禁失败：{html.escape(err_msg)}", is_error=True)
            return HandlerResult.failed(self.card.id, err_msg)

        deleted_all, delete_note = await self._execute_delete_messages(
            client,
            chat_peer,
            chat,
            chat_id,
            target_peer,
            album_ids=album_ids,
            captured_ids=captured_msg_ids,
        )

        status = "partial" if delete_note and "失败" in delete_note else "success"
        detail_parts = ["已永久封禁"]
        if deleted_all:
            detail_parts.append("已清空该账号全部群内历史消息")
        elif album_ids:
            detail_parts.append(f"已删除 {len(album_ids)} 条触发消息")
        if reported_spam:
            detail_parts.append("已举报垃圾广告")
        if captured_messages:
            detail_parts.append(f"已归档 {len(captured_messages)} 条发言样本")
        if delete_note:
            detail_parts.append(delete_note)
        detail_text = "；".join(detail_parts)

        action_id = self.store.record_action(
            {
                "created_at": _now_str(),
                "action": "kick",
                "status": status,
                "source": "command",
                "chat_id": chat_id_str,
                "chat_title": chat_title,
                "chat_username": chat_username,
                "target_id": target_info["target_id"],
                "target_kind": target_info["target_kind"],
                "target_name": target_info["target_name"],
                "target_username": target_info["target_username"],
                "target_first_name": target_info["target_first_name"],
                "target_last_name": target_info["target_last_name"],
                "target_is_bot": target_info["target_is_bot"],
                "target_is_scam": target_info["target_is_scam"],
                "target_is_fake": target_info["target_is_fake"],
                "trigger_message_id": trigger_msg_id,
                "trigger_text": trigger_text,
                "deleted_all_history": deleted_all,
                "reported_spam": reported_spam,
                "reason": reason,
                "detail": detail_text,
            },
            captured_messages,
        )
        self._sync_card_state()

        label = _format_target_label(target_info)
        sample_hint = f"，已归档 {len(captured_messages)} 条发言" if captured_messages else ""
        await self._finish_command_message(
            message,
            f"✅ 已删除并封禁 <b>{html.escape(label)}</b>{sample_hint}",
            is_error=False,
        )
        logger.info(
            "Group moderation kick succeeded: action_id=%s chat_id=%s target_id=%s captured=%s deleted_all=%s",
            action_id,
            chat_id_str,
            target_info["target_id"],
            len(captured_messages),
            deleted_all,
        )
        return HandlerResult.handled(
            self.card.id,
            "kicked user",
            {
                "action_id": action_id,
                "chat_id": chat_id_str,
                "target_id": target_info["target_id"],
                "captured_messages": len(captured_messages),
                "deleted_all_history": deleted_all,
            },
        )

    async def _handle_unkick(
        self,
        event: Any,
        message: Any,
        client: Any,
        chat: Any,
        chat_id: Any,
        parsed: dict[str, str],
    ) -> HandlerResult:
        chat_id_str = str(chat_id or "")
        raw_target, reason = _split_target_and_reason(parsed["args"], prefer_reason_only=False)
        replied = await get_reply_message(message)

        target_info: dict[str, Any] | None = None
        err = ""
        if raw_target:
            target_info, err = await self._resolve_arg_target(client, raw_target)
        elif replied is not None:
            target_info, err = await self._resolve_replied_target(client, replied, chat_id)
            _, reason = _split_target_and_reason(parsed["args"], prefer_reason_only=True)
        else:
            prefix = html.escape(parsed["prefix"])
            latest = self.store.latest_kick_for_chat(chat_id_str)
            hint = f"用法：<code>{prefix} @用户名</code> 或 <code>{prefix} 用户ID</code>（也可回复消息发送）"
            if latest and latest.get("target_id"):
                latest_label = html.escape(_format_target_label(latest))
                latest_id = html.escape(str(latest["target_id"]))
                hint += f"\n本群最近封禁：{latest_label}，可发 <code>{prefix} {latest_id}</code>"
            await self._finish_command_message(message, hint, is_error=True)
            return HandlerResult.handled(self.card.id, "unkick missing target")

        if err or target_info is None:
            await self._finish_command_message(message, f"⚠️ {err or '无法识别解封目标'}", is_error=True)
            return HandlerResult.handled(self.card.id, "unkick target rejected", {"error": err})

        result = await self.unkick_target(
            client,
            chat if chat is not None else chat_id,
            target_info,
            chat_id=chat_id_str,
            chat_obj=chat,
            source="command",
            reason=reason,
        )
        if not result["ok"]:
            await self._finish_command_message(
                message,
                f"❌ 解封失败：{html.escape(result['error'])}",
                is_error=True,
            )
            return HandlerResult.failed(self.card.id, result["error"])

        label = _format_target_label(result["target"])
        await self._finish_command_message(
            message,
            f"✅ 已解封 <b>{html.escape(label)}</b>",
            is_error=False,
        )
        return HandlerResult.handled(
            self.card.id,
            "unkicked user",
            {
                "action_id": result["action_id"],
                "chat_id": chat_id_str,
                "target_id": result["target"]["target_id"],
            },
        )

    async def unkick_target(
        self,
        client: Any,
        chat_peer: Any,
        target: dict[str, Any] | str,
        *,
        chat_id: str = "",
        chat_obj: Any = None,
        source: str = "admin_ui",
        reason: str = "",
    ) -> dict[str, Any]:
        """对指定群组和目标执行解封并记录审计日志（供指令与 Web 后台共用）。"""
        chat = chat_obj
        if chat is None and not isinstance(chat_peer, (int, str)):
            chat = chat_peer
        if chat is None and hasattr(client, "get_entity"):
            try:
                lookup_chat: Any = int(chat_peer) if isinstance(chat_peer, str) and _looks_like_int(chat_peer) else chat_peer
                chat = await client.get_entity(lookup_chat)
            except Exception:
                chat = None

        chat_id_str = str(chat_id or getattr(chat, "id", "") or chat_peer or "").strip()
        if chat is not None and _is_supergroup(chat, chat_id_str) and _looks_like_int(chat_id_str) and int(chat_id_str) > 0:
            chat_id_str = f"-100{int(chat_id_str)}"
        chat_title = str(getattr(chat, "title", "") or getattr(chat, "username", "") or chat_id_str).strip()
        chat_username = str(getattr(chat, "username", "") or "").strip().lstrip("@")

        if isinstance(target, dict):
            target_info = dict(target)
        else:
            resolved, err = await self._resolve_arg_target(client, str(target))
            if err or resolved is None:
                return {"ok": False, "error": err or "未能解析目标账号"}
            target_info = resolved

        target_id = str(target_info.get("target_id") or "").strip()
        if not target_id:
            return {"ok": False, "error": "缺少目标账号 ID"}

        if not _is_supergroup(chat, chat_id_str):
            detail = "普通群无黑名单列表，移出后可直接重新邀请入群"
            action_id = self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "unkick",
                    "status": "failed",
                    "source": source,
                    "chat_id": chat_id_str,
                    "chat_title": chat_title,
                    "chat_username": chat_username,
                    "target_id": target_id,
                    "target_kind": target_info.get("target_kind") or "user",
                    "target_name": target_info.get("target_name") or target_id,
                    "target_username": target_info.get("target_username") or "",
                    "reason": reason,
                    "detail": detail,
                }
            )
            self._sync_card_state()
            return {"ok": False, "error": detail, "action_id": action_id, "target": target_info}

        target_peer = target_info.get("entity") or target_info.get("peer")
        if target_peer is None:
            target_peer = await self._resolve_unkick_peer(client, chat if chat is not None else chat_peer, target_info)
        effective_chat = chat if chat is not None else (
            int(chat_peer) if isinstance(chat_peer, str) and _looks_like_int(chat_peer) else chat_peer
        )

        try:
            input_chat, input_target = await self._resolve_input_entities(client, effective_chat, target_peer)
            if tl_functions is not None and tl_types is not None and callable(client):
                rights = tl_types.ChatBannedRights(until_date=None, view_messages=False)
                await client(
                    tl_functions.channels.EditBannedRequest(
                        channel=input_chat,
                        participant=input_target,
                        banned_rights=rights,
                    )
                )
            elif hasattr(client, "edit_permissions"):
                await client.edit_permissions(effective_chat, target_peer, view_messages=True)
            else:
                raise RuntimeError("当前 Telegram 客户端不支持解封操作")
        except Exception as exc:
            err_msg = _humanize_telegram_error(exc)
            action_id = self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "unkick",
                    "status": "failed",
                    "source": source,
                    "chat_id": chat_id_str,
                    "chat_title": chat_title,
                    "chat_username": chat_username,
                    "target_id": target_id,
                    "target_kind": target_info.get("target_kind") or "user",
                    "target_name": target_info.get("target_name") or target_id,
                    "target_username": target_info.get("target_username") or "",
                    "reason": reason,
                    "detail": f"解封失败：{err_msg}",
                }
            )
            self._sync_card_state()
            return {"ok": False, "error": err_msg, "action_id": action_id, "target": target_info}

        action_id = self.store.record_action(
            {
                "created_at": _now_str(),
                "action": "unkick",
                "status": "success",
                "source": source,
                "chat_id": chat_id_str,
                "chat_title": chat_title,
                "chat_username": chat_username,
                "target_id": target_id,
                "target_kind": target_info.get("target_kind") or "user",
                "target_name": target_info.get("target_name") or target_id,
                "target_username": target_info.get("target_username") or "",
                "reason": reason,
                "detail": "已移出群黑名单（可重新通过链接或邀请入群）",
            }
        )
        self._sync_card_state()
        logger.info("Group moderation unkick succeeded: action_id=%s chat_id=%s target_id=%s", action_id, chat_id_str, target_id)
        return {"ok": True, "action_id": action_id, "target": target_info}
