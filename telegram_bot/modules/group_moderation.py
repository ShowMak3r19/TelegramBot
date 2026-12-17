from __future__ import annotations

import asyncio
from collections import Counter, deque
import html
import logging
import re
import time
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
from .group_moderation_local import (
    LocalSpamBayesModel,
    count_letters_or_cjk as _count_letters_or_cjk,
    evaluate_join_profile_spam,
    evaluate_local_rules,
    load_external_corpus_jsonl,
    normalize_spam_text,
    parse_external_corpus_text,
    save_external_corpus_jsonl,
    spam_text_template,
)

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
_PERM_CACHE_TTL_SECONDS = 300.0
_ADMIN_CACHE_TTL_SECONDS = 600.0
_AUTO_MOD_MODES = frozenset({"off", "observe", "warn_only", "enforce"})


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
    unwarn_prefixes: list[str] | None = None,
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
    for prefix in (unwarn_prefixes or []):
        cleaned = str(prefix or "").strip()
        if cleaned:
            candidates.append(("unwarn", cleaned))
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


def _detect_raw_media_type(media: Any) -> str:
    if media is None:
        return ""
    if getattr(media, "webpage", None) is not None:
        return "webpage"
    if getattr(media, "phone_number", None) is not None or "contact" in type(media).__name__.lower():
        return "contact"
    doc_obj = getattr(media, "document", None)
    if doc_obj is not None:
        attrs = getattr(doc_obj, "attributes", None) or []
        if any("sticker" in type(attr).__name__.lower() for attr in attrs):
            return "sticker"
        return "document"
    cls_name = type(media).__name__.lower()
    for key in ("photo", "document", "webpage", "poll", "contact", "geo", "dice", "invoice", "game"):
        if key in cls_name:
            return key
    return cls_name or "media"


def _extract_webpage_info(source_obj: Any) -> dict[str, str]:
    if source_obj is None:
        return {}
    webpage = getattr(source_obj, "web_preview", None)
    if webpage is None:
        webpage = getattr(source_obj, "webpage", None)
    if webpage is None:
        media = getattr(source_obj, "media", None)
        webpage = getattr(media, "webpage", None)
    if webpage is None:
        return {}
    info: dict[str, str] = {}
    url = str(getattr(webpage, "url", "") or "").strip()
    title = str(getattr(webpage, "title", "") or "").strip()[:160]
    desc = str(getattr(webpage, "description", "") or "").strip()[:500]
    site = str(getattr(webpage, "site_name", "") or "").strip()[:80]
    if url:
        info["url"] = url
    if title:
        info["title"] = title
    if desc:
        info["description"] = desc
    if site:
        info["site_name"] = site
    return info


def _normalize_contact_phone(value: Any) -> str:
    digits = re.sub(r"\D+", "", str(value or ""))
    return digits if len(digits) >= 6 else ""


def _normalize_contact_user_id(value: Any) -> str:
    text = str(value or "").strip()
    if text.isdigit() and int(text) > 0:
        return str(int(text))
    return ""


def _extract_vcard_display_name(vcard: Any) -> str:
    raw = str(vcard or "")
    if not raw:
        return ""
    for line in raw.splitlines():
        cleaned = line.strip()
        if cleaned.upper().startswith("FN"):
            _, _, val = cleaned.partition(":")
            val = val.strip()
            if val:
                return val[:120]
    return ""


def _extract_sticker_and_contact_meta(source_obj: Any) -> dict[str, Any]:
    if source_obj is None:
        return {}
    meta: dict[str, Any] = {}
    sticker_doc = getattr(source_obj, "sticker", None)
    if sticker_doc is None:
        media_obj = getattr(source_obj, "media", None)
        doc_obj = getattr(media_obj, "document", None) if media_obj is not None else getattr(source_obj, "document", None)
        if doc_obj is not None:
            attrs = getattr(doc_obj, "attributes", None) or []
            if any("sticker" in type(attr).__name__.lower() for attr in attrs):
                sticker_doc = doc_obj
    if sticker_doc is not None:
        doc_id = getattr(sticker_doc, "id", None)
        if doc_id is not None:
            meta["sticker_document_id"] = str(doc_id)
        for attr in getattr(sticker_doc, "attributes", None) or []:
            alt = str(getattr(attr, "alt", "") or "").strip()
            if alt and "sticker_emoji" not in meta:
                meta["sticker_emoji"] = alt[:32]
            sset = getattr(attr, "stickerset", None)
            if sset is not None:
                sset_id = getattr(sset, "id", None)
                if sset_id is not None:
                    meta["sticker_set_id"] = str(sset_id)
                short_name = str(getattr(sset, "short_name", "") or "").strip()
                if short_name:
                    meta["sticker_set_short_name"] = short_name[:120]

    contact_obj = getattr(source_obj, "contact", None)
    if contact_obj is None:
        candidate = getattr(source_obj, "media", None) or source_obj
        if candidate is not None and (
            getattr(candidate, "phone_number", None) is not None
            or "contact" in type(candidate).__name__.lower()
        ):
            contact_obj = candidate
    if contact_obj is not None:
        c_phone = str(getattr(contact_obj, "phone_number", "") or "").strip()
        c_first = str(getattr(contact_obj, "first_name", "") or "").strip()
        c_last = str(getattr(contact_obj, "last_name", "") or "").strip()
        c_name = " ".join(part for part in (c_first, c_last) if part).strip()
        if not c_name:
            c_name = _extract_vcard_display_name(getattr(contact_obj, "vcard", ""))
        c_uid = _normalize_contact_user_id(getattr(contact_obj, "user_id", None))
        if c_phone:
            meta["contact_phone"] = c_phone[:40]
        if c_name:
            meta["contact_name"] = c_name[:120]
        if c_uid:
            meta["contact_user_id"] = c_uid
    return meta


def _extract_readable_entity_label(entity: Any) -> str:
    if entity is None:
        return ""
    title = str(getattr(entity, "title", "") or "").strip()
    first = str(getattr(entity, "first_name", "") or "").strip()
    last = str(getattr(entity, "last_name", "") or "").strip()
    full_name = " ".join(part for part in (first, last) if part).strip() or title
    username = str(getattr(entity, "username", "") or "").strip().lstrip("@")
    if full_name:
        return full_name[:120]
    if username:
        return f"@{username}"[:120]
    return ""


def _extract_external_reply_info(message: Any, *, current_chat_id: Any = "") -> dict[str, Any]:
    """识别并提取跨群/跨频道外部引用（External Reply），严格排除本群普通回复。"""
    if message is None:
        return {}
    reply_header = getattr(message, "reply_to", None)
    if reply_header is None:
        return {}

    chat_id_str = str(current_chat_id or getattr(message, "chat_id", "") or "").strip()
    reply_to_peer_id = getattr(reply_header, "reply_to_peer_id", None)
    reply_peer_id_str = _extract_peer_id_from_tl(reply_to_peer_id)
    reply_from = getattr(reply_header, "reply_from", None)
    reply_media = getattr(reply_header, "reply_media", None)
    reply_to_chat = getattr(message, "reply_to_chat", None)
    reply_to_sender = getattr(message, "reply_to_sender", None)
    reply_to_chat_id = _extract_peer_id_from_tl(reply_to_chat)

    same_chat_peer = bool(reply_peer_id_str and chat_id_str and _same_peer_id(reply_peer_id_str, chat_id_str))
    same_chat_obj = bool(reply_to_chat_id and chat_id_str and _same_peer_id(reply_to_chat_id, chat_id_str))
    has_external_peer = bool(reply_peer_id_str and not same_chat_peer)
    has_external_chat = bool(reply_to_chat is not None and not same_chat_obj)
    is_external = (
        has_external_peer
        or has_external_chat
        or reply_from is not None
        or reply_media is not None
        or reply_to_sender is not None
    )
    if not is_external:
        return {}

    info: dict[str, Any] = {"external_reply": True}
    reply_msg_id = int(getattr(reply_header, "reply_to_msg_id", 0) or 0)
    if reply_msg_id > 0:
        info["external_reply_msg_id"] = reply_msg_id
    peer_id_for_audit = (
        reply_peer_id_str
        or _extract_peer_id_from_tl(getattr(reply_from, "from_id", None))
        or (reply_to_chat_id if not same_chat_obj else "")
    )
    if peer_id_for_audit:
        info["external_reply_peer_id"] = peer_id_for_audit

    from_parts: list[str] = []

    def _add_from(label: str) -> None:
        cleaned = str(label or "").strip()
        if not cleaned or _looks_like_int(cleaned) or cleaned in from_parts:
            return
        from_parts.append(cleaned)

    if reply_from is not None:
        _add_from(str(getattr(reply_from, "from_name", "") or ""))
        _add_from(str(getattr(reply_from, "post_author", "") or ""))
    _add_from(_extract_readable_entity_label(reply_to_chat))
    _add_from(_extract_readable_entity_label(reply_to_sender))
    if from_parts:
        info["external_reply_from"] = " / ".join(from_parts)[:200]

    quote_text = str(getattr(reply_header, "quote_text", "") or "").strip()
    if quote_text:
        info["external_reply_text"] = quote_text[:2000]

    ext_links: list[str] = []
    seen_links: set[str] = set()

    def _add_link(item: str) -> None:
        cleaned = str(item or "").strip().rstrip(".,;:!?)]}，。；：！？】）")
        if not cleaned or cleaned in seen_links:
            return
        seen_links.add(cleaned)
        ext_links.append(cleaned)

    for match in _URL_RE.findall(quote_text):
        _add_link(match)
    for match in _MENTION_RE.findall(quote_text):
        _add_link(match)
    for ent in getattr(reply_header, "quote_entities", None) or []:
        ent_url = getattr(ent, "url", None)
        if ent_url:
            _add_link(str(ent_url))
    for ent_obj in (reply_to_chat, reply_to_sender):
        uname = str(getattr(ent_obj, "username", "") or "").strip().lstrip("@")
        if uname:
            _add_link(f"@{uname}")

    if reply_media is not None:
        rm_type = _detect_raw_media_type(reply_media)
        if rm_type:
            info["external_reply_media_type"] = rm_type
        wp = _extract_webpage_info(reply_media)
        if wp.get("url"):
            _add_link(wp["url"])
        if wp.get("title"):
            info["external_reply_webpage_title"] = wp["title"]
        if wp.get("description"):
            info["external_reply_webpage_description"] = wp["description"]
        if wp.get("site_name"):
            info["external_reply_webpage_site_name"] = wp["site_name"]
        rm_extra = _extract_sticker_and_contact_meta(reply_media)
        if rm_extra:
            info["_reply_media_meta"] = rm_extra

    if ext_links:
        info["external_reply_links"] = ext_links[:30]
    return info


def _compose_external_reply_text(raw_meta: dict[str, Any] | None) -> str:
    if not isinstance(raw_meta, dict) or not raw_meta.get("external_reply"):
        return ""
    parts: list[str] = []
    for key in (
        "external_reply_from",
        "external_reply_text",
        "external_reply_webpage_title",
        "external_reply_webpage_description",
    ):
        val = str(raw_meta.get(key) or "").strip()
        if not val or _looks_like_int(val):
            continue
        if any(val in existing for existing in parts):
            continue
        parts.append(val)
    return "\n".join(parts)


def _compose_contact_text(raw_meta: dict[str, Any] | None) -> str:
    if not isinstance(raw_meta, dict):
        return ""
    name = str(raw_meta.get("contact_name") or "").strip()
    if not name or _looks_like_int(name):
        return ""
    return name[:200]


def _format_contact_preview(raw_meta: dict[str, Any] | None) -> str:
    if not isinstance(raw_meta, dict):
        return ""
    name = str(raw_meta.get("contact_name") or "").strip()
    phone = str(raw_meta.get("contact_phone") or "").strip()
    if not name and not phone:
        return ""
    if name and phone:
        return f"[名片] {name} ({phone})"
    return f"[名片] {name or phone}"


def _compose_moderation_eval_text(text: str, raw_meta: dict[str, Any] | None) -> str:
    parts: list[str] = []
    body = str(text or "").strip()
    if body:
        parts.append(body)
    if isinstance(raw_meta, dict):
        for key in ("webpage_title", "webpage_description"):
            val = str(raw_meta.get(key) or "").strip()
            if val and not any(val in existing for existing in parts):
                parts.append(val)
        contact_text = _compose_contact_text(raw_meta)
        if contact_text and not any(contact_text in existing for existing in parts):
            parts.append(contact_text)
        ext_text = _compose_external_reply_text(raw_meta)
        if ext_text and not any(ext_text in existing for existing in parts):
            parts.append(ext_text)
    return "\n".join(parts)


def _format_trigger_preview(text: str, raw_meta: dict[str, Any] | None) -> str:
    parts: list[str] = []
    body = str(text or "").strip()
    if body:
        parts.append(body)
    if not isinstance(raw_meta, dict):
        return body
    contact_line = _format_contact_preview(raw_meta)
    contact_embedded_in_ext = False
    if raw_meta.get("external_reply"):
        ext_from = str(raw_meta.get("external_reply_from") or "").strip()
        ext_body = str(raw_meta.get("external_reply_text") or "").strip()
        if not ext_body:
            wp_parts = [
                str(raw_meta.get("external_reply_webpage_title") or "").strip(),
                str(raw_meta.get("external_reply_webpage_description") or "").strip(),
            ]
            ext_body = " - ".join(p for p in wp_parts if p)
        if not ext_body and raw_meta.get("external_reply_media_type") == "contact" and contact_line:
            ext_body = contact_line
            contact_embedded_in_ext = True
        elif not ext_body and raw_meta.get("external_reply_media_type"):
            ext_body = f"[{raw_meta['external_reply_media_type']}]"
        label = f"外部引用 · {ext_from}" if ext_from else "外部引用"
        ext_line = f"[{label}] {ext_body}" if ext_body else f"[{label}]"
        parts.append(ext_line)
    if contact_line and not contact_embedded_in_ext:
        parts.append(contact_line)
    return "\n".join(parts)[:2000]


def _extract_training_texts_from_row(row: dict[str, Any]) -> list[str]:
    """选择可用于广告指纹和本地模型训练的干净文本，避免外部引用广告的掩护正文污染模型。"""
    meta = row.get("raw_meta") if isinstance(row.get("raw_meta"), dict) else {}
    if meta.get("exclude_text_from_training"):
        return []
    body_text = str(row.get("text") or "").strip()
    contact_text = _compose_contact_text(meta)
    candidates: list[str] = []

    def _push(val: str) -> None:
        cleaned = str(val or "").strip()
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)

    if meta.get("external_reply"):
        _push(str(meta.get("external_reply_text") or ""))
        _push(_compose_external_reply_text(meta))
        _push(contact_text)
        # 仅当掩护正文自身也具有明显广告特征时才并入训练，绝不将“牛啊”“不错”等正常短语训为垃圾样本
        if body_text and evaluate_local_rules(body_text)["score"] >= 0.45:
            _push(body_text)
        return candidates
    _push(body_text)
    _push(contact_text)
    return candidates


def _extract_links_and_meta(
    message: Any,
    text: str,
    *,
    chat_id: Any = "",
    external_reply_override: dict[str, Any] | None = None,
) -> tuple[list[str], dict[str, Any]]:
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

    wp_info = _extract_webpage_info(message)
    if wp_info.get("url"):
        _add(wp_info["url"])

    meta: dict[str, Any] = {
        "text_length": len(text or ""),
        "line_count": len((text or "").splitlines()) if text else 0,
        "has_buttons": bool(button_urls or rows or buttons),
    }
    if button_urls:
        meta["button_urls"] = button_urls[:20]
    if wp_info.get("title"):
        meta["webpage_title"] = wp_info["title"]
    if wp_info.get("description"):
        meta["webpage_description"] = wp_info["description"]
    if wp_info.get("site_name"):
        meta["webpage_site_name"] = wp_info["site_name"]
    via_bot_id = getattr(message, "via_bot_id", None)
    if via_bot_id is not None:
        meta["via_bot_id"] = str(via_bot_id)

    meta.update(_extract_sticker_and_contact_meta(message))
    is_fwd, fwd_from = _extract_forward_info(message)
    if is_fwd and fwd_from and fwd_from != "forwarded" and not _looks_like_int(fwd_from):
        meta["forward_from_name"] = fwd_from[:180]

    ext_info = (
        dict(external_reply_override)
        if external_reply_override is not None
        else _extract_external_reply_info(message, current_chat_id=chat_id)
    )
    if ext_info.get("external_reply"):
        rm_extra = ext_info.pop("_reply_media_meta", None)
        for key, val in ext_info.items():
            if not key.startswith("_"):
                meta[key] = val
        for lk in ext_info.get("external_reply_links") or []:
            _add(str(lk))
        if isinstance(rm_extra, dict):
            for key, val in rm_extra.items():
                if key not in meta:
                    meta[key] = val

    contact_name_val = str(meta.get("contact_name") or "").strip()
    if contact_name_val:
        for match in _URL_RE.findall(contact_name_val):
            _add(match)
        for match in _MENTION_RE.findall(contact_name_val):
            _add(match)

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


def _extract_bare_channel_id(value: Any) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("-100") and text[4:].isdigit():
        val = int(text[4:])
        return val if val > 0 else None
    if _looks_like_int(text):
        val = abs(int(text))
        return val if val > 0 else None
    return None


def _is_input_peer(value: Any) -> bool:
    if value is None:
        return False
    if getattr(value, "SUBCLASS_OF_ID", None) == 0xC91C90B6:
        return True
    return type(value).__name__.startswith("InputPeer")


def _is_from_message_input_peer(value: Any) -> bool:
    return type(value).__name__ in {
        "InputPeerUserFromMessage",
        "InputPeerChannelFromMessage",
        "InputUserFromMessage",
        "InputChannelFromMessage",
    }


def _to_input_peer_from_entity(entity: Any) -> Any | None:
    if entity is None:
        return None
    if _is_input_peer(entity):
        return entity
    if tl_types is None or getattr(entity, "min", False):
        return None
    access_hash = getattr(entity, "access_hash", None)
    eid = getattr(entity, "id", None)
    if access_hash is None or eid is None:
        return None
    cls_name = type(entity).__name__
    if cls_name == "User" and hasattr(tl_types, "InputPeerUser"):
        return tl_types.InputPeerUser(int(eid), int(access_hash))
    if cls_name in {"Channel", "ChannelForbidden"} and hasattr(tl_types, "InputPeerChannel"):
        return tl_types.InputPeerChannel(int(eid), int(access_hash))
    return None


def _extract_non_min_input_peer_from_result(result: Any, target_id: str, *, is_channel: bool) -> Any | None:
    """从 Telethon 返回的 Updates/User/Channel 对象中提取非 min 的正式 InputPeer。"""
    if result is None or not target_id:
        return None
    candidates: list[Any] = []
    if isinstance(result, (list, tuple)):
        candidates.extend(result)
    else:
        candidates.append(result)
        for attr in ("users", "chats"):
            items = getattr(result, attr, None)
            if isinstance(items, (list, tuple)):
                candidates.extend(items)
    for item in candidates:
        item_id = getattr(item, "id", None)
        if item_id is None:
            continue
        item_is_channel = _peer_is_channel(None, item)
        if is_channel != item_is_channel:
            continue
        if not _same_peer_id(item_id, target_id):
            continue
        peer = _to_input_peer_from_entity(item)
        if peer is not None:
            return peer
    return None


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
    if (
        "useridinvalid" in lowered
        or "peeridinvalid" in lowered
        or "cannot find any entity" in lowered
        or "could not find the input entity" in lowered
    ):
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
        self._target_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._seen_msg_keys: set[tuple[str, int]] = set()
        self._seen_msg_order: deque[tuple[str, int]] = deque()
        # (chat_id, key) -> deque[(ts, target_id)]，用于追踪多号短时间同文案复读刷屏
        self._burst_windows: dict[tuple[str, str], deque[tuple[float, str]]] = {}
        # 缓存已封禁广告特征（归一化文案、换数字模板、贴纸文档 ID 与误判排除集）
        self._fingerprint_cache: dict[str, Any] | None = None
        # 权限缓存：(chat_id, target_id) -> (is_admin_or_creator, ts); chat_id -> (can_moderate, err, ts)
        self._target_admin_cache: dict[tuple[str, str], tuple[bool, float]] = {}
        self._my_perm_cache: dict[str, tuple[bool, str, float]] = {}
        self.store = GroupModerationStore(self._resolve_db_path())
        self.local_model = LocalSpamBayesModel(self._resolve_model_path())
        self._sync_card_state()

    def set_programmatic_message_checker(self, checker: Callable[[Any], bool]) -> None:
        self._programmatic_message_checker = checker

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute() or self.project_root is None:
            return path
        return self.project_root / path

    def _resolve_db_path(self) -> Path | None:
        configured = str(self.config.database_path or "").strip()
        if not configured:
            return None
        return self._resolve_path(configured)

    def _resolve_model_path(self) -> Path | None:
        configured = str(self.config.local_model_path or "").strip()
        if not configured:
            return None
        return self._resolve_path(configured)

    def _resolve_external_corpus_path(self) -> Path | None:
        configured = str(self.config.external_corpus_path or "").strip()
        if not configured:
            return None
        return self._resolve_path(configured)

    def _invalidate_fingerprint_cache(self) -> None:
        self._fingerprint_cache = None

    async def start(self) -> None:
        self.card.status = "running"
        if self.config.enable_local_ml_model and not self.local_model.is_ready:
            try:
                await asyncio.to_thread(self.retrain_local_model)
            except Exception:
                logger.debug("Initial local spam model training skipped", exc_info=True)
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
        prev_model = self._resolve_model_path()
        self.config = group_moderation_config_from_dict({**asdict(self.config), **data})
        next_db = self._resolve_db_path()
        if prev_db != next_db:
            self.store.close()
            self.store = GroupModerationStore(next_db)
        next_model = self._resolve_model_path()
        if prev_model != next_model:
            self.local_model = LocalSpamBayesModel(next_model)
        self._invalidate_fingerprint_cache()
        self._sync_card_state()

    def _sync_card_state(self) -> None:
        self.card.config = asdict(self.config)
        try:
            counts = self.store.counts()
            latest = self.store.latest_action()
        except Exception:
            counts = {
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
            latest = None
        self.card.metrics = {
            "counts": counts,
            "last": latest or {},
            "database_path": self.config.database_path,
            "auto_moderation_mode": self.config.auto_moderation_mode,
            "local_model": self.local_model.metadata(),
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

    def mark_action_false_positive(
        self,
        action_id: int,
        *,
        reason: str = "",
    ) -> dict[str, Any]:
        """在后台将自动识别记录标记为误判，同时撤销该条产生的警告并更新本地指纹与统计模型。"""
        updated = self.store.mark_action_false_positive(
            action_id,
            revoked_at=_now_str(),
            revoked_reason=str(reason or "后台标记误判").strip(),
        )
        if updated is None:
            return {"ok": False, "error": "未找到对应的审计记录"}
        self._invalidate_fingerprint_cache()
        self._schedule_local_retrain()
        self._sync_card_state()
        return {
            "ok": True,
            "action": updated,
            "revoked_warnings": int(updated.get("revoked_warnings") or 0),
        }

    def revoke_target_warnings(
        self,
        *,
        chat_id: str,
        target_id: str,
        target_name: str = "",
        target_username: str = "",
        target_kind: str = "user",
        chat_title: str = "",
        source: str = "admin_ui",
        reason: str = "",
    ) -> dict[str, Any]:
        cleaned_chat = str(chat_id or "").strip()
        cleaned_target = str(target_id or "").strip()
        if not cleaned_chat or not cleaned_target:
            return {"ok": False, "error": "缺少群组 ID 或目标账号 ID"}
        revoked = self.store.revoke_target_warnings(
            cleaned_chat,
            cleaned_target,
            revoked_at=_now_str(),
            revoked_reason=str(reason or "管理员清除警告").strip(),
        )
        action_id = self.store.record_action(
            {
                "created_at": _now_str(),
                "action": "unwarn",
                "status": "success",
                "source": source,
                "chat_id": cleaned_chat,
                "chat_title": str(chat_title or cleaned_chat).strip(),
                "target_id": cleaned_target,
                "target_kind": str(target_kind or "user").strip().lower() or "user",
                "target_name": str(target_name or cleaned_target).strip(),
                "target_username": str(target_username or "").strip().lstrip("@"),
                "reason": str(reason or "").strip(),
                "detail": f"已清除 {revoked} 条有效警告" if revoked > 0 else "当前无有效警告记录",
            }
        )
        self._invalidate_fingerprint_cache()
        self._sync_card_state()
        return {"ok": True, "revoked": revoked, "action_id": action_id}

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

    def _target_exempt(self, target_info: dict[str, Any]) -> bool:
        exempt = [str(item).strip() for item in self.config.exempt_users if str(item).strip()]
        if not exempt:
            return False
        tid = str(target_info.get("target_id") or "").strip()
        uname = str(target_info.get("target_username") or "").strip().lstrip("@").lower()
        for item in exempt:
            if _looks_like_int(item):
                if tid and _same_peer_id(tid, item):
                    return True
            elif uname and uname == item.lstrip("@").lower():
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
        message = event_message(event)
        if self._is_programmatic_message(message):
            return HandlerResult.ignored(self.card.id)

        if is_outgoing(event):
            if is_edited_event(event):
                return HandlerResult.ignored(self.card.id)
            parsed = parse_moderation_command(
                message_text(message or event),
                self.config.kick_command_prefixes,
                self.config.unkick_command_prefixes,
                self.config.unwarn_command_prefixes,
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
            if action == "unwarn":
                return await self._handle_unwarn(event, message, client, chat, chat_id, parsed)
            return await self._handle_unkick(event, message, client, chat, chat_id, parsed)

        mode = str(self.config.auto_moderation_mode or "off").strip().lower()
        if mode == "off" or mode not in _AUTO_MOD_MODES:
            return HandlerResult.ignored(self.card.id)
        return await self._handle_auto_moderation(event, message, mode)

    def _get_target_lock(self, chat_id: str, target_id: str) -> asyncio.Lock:
        key = (chat_id, target_id)
        lock = self._target_locks.get(key)
        if lock is None:
            if len(self._target_locks) > 2048:
                # 清理空闲锁避免长跑内存堆积
                idle_keys = [k for k, v in self._target_locks.items() if not v.locked()]
                for k in idle_keys[:1024]:
                    self._target_locks.pop(k, None)
            lock = asyncio.Lock()
            self._target_locks[key] = lock
        return lock

    def _mark_message_seen(self, chat_id: str, msg_id: int) -> bool:
        """返回 True 表示首次处理；False 表示重复事件已处理过。"""
        if msg_id <= 0:
            return True
        key = (chat_id, msg_id)
        if key in self._seen_msg_keys:
            return False
        self._seen_msg_keys.add(key)
        self._seen_msg_order.append(key)
        while len(self._seen_msg_order) > 2048:
            oldest = self._seen_msg_order.popleft()
            self._seen_msg_keys.discard(oldest)
        return True

    def _load_fingerprint_cache(self) -> dict[str, Any]:
        if self._fingerprint_cache is not None:
            return self._fingerprint_cache
        fp_texts = self.store.list_false_positive_texts(limit=100)
        fp_contacts = self.store.list_false_positive_contact_meta(limit=200)
        excluded_norms: set[str] = set()
        excluded_templates: set[str] = set()
        excluded_contact_phones: set[str] = set()
        excluded_contact_user_ids: set[str] = set()
        for txt in fp_texts:
            norm = normalize_spam_text(txt)
            if norm:
                excluded_norms.add(norm)
                tmpl = spam_text_template(norm)
                if tmpl:
                    excluded_templates.add(tmpl)
        for cmeta in fp_contacts:
            p_norm = _normalize_contact_phone(cmeta.get("contact_phone"))
            if p_norm:
                excluded_contact_phones.add(p_norm)
            u_norm = _normalize_contact_user_id(cmeta.get("contact_user_id"))
            if u_norm:
                excluded_contact_user_ids.add(u_norm)
            cname = str(cmeta.get("contact_name") or "").strip()
            if cname:
                cnorm = normalize_spam_text(cname)
                if cnorm:
                    excluded_norms.add(cnorm)
                    ctmpl = spam_text_template(cnorm)
                    if ctmpl:
                        excluded_templates.add(ctmpl)

        confirmed = self.store.list_confirmed_spam_messages(limit=2000)
        exact_norms: set[str] = set()
        templates: set[str] = set()
        sticker_doc_ids: set[str] = set()
        contact_user_ids: set[str] = set()
        contact_phones: set[str] = set()
        few_shot_samples: list[str] = []
        seen_few_shot: set[str] = set()

        for row in confirmed:
            meta = row.get("raw_meta") if isinstance(row.get("raw_meta"), dict) else {}
            s_doc_id = str(meta.get("sticker_document_id") or "").strip()
            if s_doc_id:
                sticker_doc_ids.add(s_doc_id)
            c_uid = _normalize_contact_user_id(meta.get("contact_user_id"))
            if c_uid and c_uid not in excluded_contact_user_ids:
                contact_user_ids.add(c_uid)
            c_phone = _normalize_contact_phone(meta.get("contact_phone"))
            if c_phone and c_phone not in excluded_contact_phones:
                contact_phones.add(c_phone)
            for text in _extract_training_texts_from_row(row):
                norm = normalize_spam_text(text)
                if norm and norm not in excluded_norms:
                    if len(norm) >= 4 and _count_letters_or_cjk(norm) >= 3:
                        exact_norms.add(norm)
                    tmpl = spam_text_template(norm)
                    if (
                        tmpl
                        and "#" in tmpl
                        and tmpl not in excluded_templates
                        and len(tmpl) >= 5
                        and _count_letters_or_cjk(tmpl) >= 4
                    ):
                        templates.add(tmpl)
                if norm and norm not in seen_few_shot:
                    seen_few_shot.add(norm)
                    compact_line = " ".join(text.split())[:120]
                    if compact_line:
                        few_shot_samples.append(compact_line)

        self._fingerprint_cache = {
            "exact_norms": exact_norms,
            "templates": templates,
            "sticker_doc_ids": sticker_doc_ids,
            "contact_user_ids": contact_user_ids,
            "contact_phones": contact_phones,
            "excluded_contact_user_ids": excluded_contact_user_ids,
            "excluded_contact_phones": excluded_contact_phones,
            "few_shot_samples": few_shot_samples[:50],
            "false_positive_samples": fp_texts[:10],
        }
        return self._fingerprint_cache

    def _record_and_count_burst(
        self,
        chat_id: str,
        burst_key: str,
        target_id: str,
        now_ts: float,
        *,
        structured: bool = False,
    ) -> int:
        window = max(0, int(self.config.duplicate_burst_window_seconds))
        if window <= 0 or not burst_key:
            return 1
        if not structured and (len(burst_key) < 5 or _count_letters_or_cjk(burst_key) < 4):
            return 1
        key = (chat_id, burst_key)
        dq = self._burst_windows.get(key)
        if dq is None:
            if len(self._burst_windows) > 4096:
                cutoff_all = now_ts - float(window)
                stale = [k for k, v in self._burst_windows.items() if not v or v[-1][0] < cutoff_all]
                for k in stale:
                    self._burst_windows.pop(k, None)
            dq = deque()
            self._burst_windows[key] = dq
        cutoff = now_ts - float(window)
        while dq and dq[0][0] < cutoff:
            dq.popleft()
        dq.append((now_ts, target_id))
        return len({uid for _, uid in dq if uid})

    async def _enrich_external_reply_info(
        self,
        client: Any,
        message: Any,
        chat_id_str: str,
    ) -> dict[str, Any]:
        """对跨群外部引用尽力补全来源名称或原帖内容（带短超时保护，失败静默跳过）。"""
        ext = _extract_external_reply_info(message, current_chat_id=chat_id_str)
        if not ext or client is None:
            return ext

        reply_header = getattr(message, "reply_to", None)
        ext_links = list(ext.get("external_reply_links") or [])
        seen_links = set(ext_links)

        def _append_link(raw_val: str) -> None:
            cleaned = str(raw_val or "").strip().rstrip(".,;:!?)]}，。；：！？】）")
            if cleaned and cleaned not in seen_links:
                seen_links.add(cleaned)
                ext_links.append(cleaned)

        # 1) 若缺少可读来源名，尝试解析外部 peer 实体标题/用户名
        if not ext.get("external_reply_from") and reply_header is not None and hasattr(client, "get_entity"):
            peer_candidate = getattr(reply_header, "reply_to_peer_id", None) or getattr(
                getattr(reply_header, "reply_from", None),
                "from_id",
                None,
            )
            if peer_candidate is not None:
                try:
                    entity = await asyncio.wait_for(client.get_entity(peer_candidate), timeout=1.5)
                except Exception:
                    entity = None
                if entity is not None:
                    label = _extract_readable_entity_label(entity)
                    if label:
                        ext["external_reply_from"] = label[:200]
                    uname = str(getattr(entity, "username", "") or "").strip().lstrip("@")
                    if uname:
                        _append_link(f"@{uname}")

        # 2) 若外部引用未内联 quote_text 且无网页卡片文案，尝试拉取公开外部原消息
        if (
            not ext.get("external_reply_text")
            and not ext.get("external_reply_webpage_title")
            and not ext.get("external_reply_webpage_description")
            and ext.get("external_reply_msg_id")
            and hasattr(client, "get_messages")
        ):
            target_peer = getattr(message, "reply_to_chat", None) or (
                getattr(reply_header, "reply_to_peer_id", None) if reply_header is not None else None
            )
            if target_peer is not None:
                try:
                    fetched = await asyncio.wait_for(
                        client.get_messages(target_peer, ids=int(ext["external_reply_msg_id"])),
                        timeout=2.0,
                    )
                except Exception:
                    fetched = None
                if isinstance(fetched, (list, tuple)):
                    fetched = next((item for item in fetched if item is not None), None)
                if fetched is not None:
                    fetched_text = message_text(fetched)
                    if fetched_text:
                        ext["external_reply_text"] = fetched_text[:2000]
                    fetched_links, fetched_meta = _extract_links_and_meta(
                        fetched,
                        fetched_text,
                        chat_id="",
                        external_reply_override={},
                    )
                    for lk in fetched_links:
                        _append_link(lk)
                    if fetched_meta.get("webpage_title") and not ext.get("external_reply_webpage_title"):
                        ext["external_reply_webpage_title"] = fetched_meta["webpage_title"]
                    if fetched_meta.get("webpage_description") and not ext.get("external_reply_webpage_description"):
                        ext["external_reply_webpage_description"] = fetched_meta["webpage_description"]
                    if fetched_meta.get("webpage_site_name") and not ext.get("external_reply_webpage_site_name"):
                        ext["external_reply_webpage_site_name"] = fetched_meta["webpage_site_name"]
                    rm_meta = dict(ext.get("_reply_media_meta") or {})
                    for key in (
                        "sticker_document_id",
                        "sticker_emoji",
                        "sticker_set_id",
                        "sticker_set_short_name",
                        "contact_phone",
                        "contact_name",
                        "contact_user_id",
                    ):
                        if key in fetched_meta and key not in rm_meta:
                            rm_meta[key] = fetched_meta[key]
                    if rm_meta:
                        ext["_reply_media_meta"] = rm_meta
                    if not ext.get("external_reply_from"):
                        for ent_obj in (getattr(fetched, "chat", None), getattr(fetched, "sender", None)):
                            label = _extract_readable_entity_label(ent_obj)
                            if label:
                                ext["external_reply_from"] = label[:200]
                                break

        if ext_links:
            ext["external_reply_links"] = ext_links[:30]
        return ext

    def _build_single_message_record(
        self,
        msg_obj: Any,
        *,
        chat_id: str,
        chat_title: str,
        target_info: dict[str, Any],
        source: str,
        external_reply: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        text = message_text(msg_obj)
        media_type, has_media = _detect_media_type(msg_obj)
        is_forward, forward_from = _extract_forward_info(msg_obj)
        links, raw_meta = _extract_links_and_meta(
            msg_obj,
            text,
            chat_id=chat_id,
            external_reply_override=external_reply,
        )
        raw_meta["source"] = source
        raw_meta["target_is_bot"] = bool(target_info.get("target_is_bot"))
        raw_meta["target_is_scam"] = bool(target_info.get("target_is_scam"))
        raw_meta["target_is_fake"] = bool(target_info.get("target_is_fake"))
        reply_to = getattr(msg_obj, "reply_to_msg_id", None)
        if reply_to is None:
            reply_header = getattr(msg_obj, "reply_to", None)
            reply_to = getattr(reply_header, "reply_to_msg_id", 0)
        return {
            "captured_at": _now_str(),
            "chat_id": chat_id,
            "chat_title": chat_title,
            "target_id": target_info["target_id"],
            "target_kind": target_info["target_kind"],
            "target_name": target_info["target_name"],
            "target_username": target_info["target_username"],
            "message_id": int(getattr(msg_obj, "id", 0) or 0),
            "message_date": _format_dt(getattr(msg_obj, "date", None)),
            "is_trigger": True,
            "text": text,
            "media_type": media_type,
            "has_media": has_media,
            "is_forward": is_forward,
            "forward_from": forward_from,
            "extracted_links": links,
            "reply_to_msg_id": int(reply_to or 0),
            "grouped_id": str(getattr(msg_obj, "grouped_id", "") or "").strip(),
            "raw_meta": raw_meta,
        }

    async def _is_target_admin_cached(
        self,
        client: Any,
        chat_peer: Any,
        chat_id_str: str,
        target_info: dict[str, Any],
    ) -> bool:
        if target_info.get("target_kind") != "user" or not hasattr(client, "get_permissions"):
            return False
        target_id = str(target_info.get("target_id") or "").strip()
        if not target_id:
            return False
        now_m = time.monotonic()
        cache_key = (chat_id_str, target_id)
        cached = self._target_admin_cache.get(cache_key)
        if cached is not None and (now_m - cached[1]) < _ADMIN_CACHE_TTL_SECONDS:
            return cached[0]
        target_lookup = target_info.get("input_peer") or target_info.get("entity") or target_info.get("peer") or (
            int(target_id) if _looks_like_int(target_id) else target_id
        )
        is_admin = False
        try:
            perms = await client.get_permissions(chat_peer, target_lookup)
            is_admin = bool(getattr(perms, "is_creator", False) or getattr(perms, "is_admin", False))
        except Exception:
            is_admin = False
        if len(self._target_admin_cache) > 4096:
            self._target_admin_cache.clear()
        self._target_admin_cache[cache_key] = (is_admin, now_m)
        return is_admin

    async def _can_self_moderate_cached(
        self,
        client: Any,
        chat_peer: Any,
        chat_id_str: str,
    ) -> tuple[bool, str]:
        if not hasattr(client, "get_me") or not hasattr(client, "get_permissions"):
            return True, ""
        now_m = time.monotonic()
        cached = self._my_perm_cache.get(chat_id_str)
        if cached is not None and (now_m - cached[2]) < _PERM_CACHE_TTL_SECONDS:
            return cached[0], cached[1]
        can_mod = True
        err = ""
        try:
            me = await client.get_me()
            if me is not None:
                my_perms = await client.get_permissions(chat_peer, me)
                is_creator = bool(getattr(my_perms, "is_creator", False))
                is_admin = bool(getattr(my_perms, "is_admin", False))
                if not is_creator and not is_admin:
                    can_mod = False
                    err = "当前账号不是该群管理员，无法执行自动反广告处置"
                elif is_admin and not is_creator and getattr(my_perms, "delete_messages", True) is False:
                    can_mod = False
                    err = "当前管理员权限缺少「删除消息」权限"
        except Exception:
            can_mod = True
            err = ""
        self._my_perm_cache[chat_id_str] = (can_mod, err, now_m)
        return can_mod, err

    def _sample_normal_ham_messages(
        self,
        *,
        chat_ids: list[str],
        banned_target_ids: set[str],
        limit: int = 2500,
    ) -> list[dict[str, Any]]:
        """从本地聊天历史采样正常群友发言作为负样本（自动排除已封禁账号与疑似漏网广告）。"""
        if self.chat_history is None or not chat_ids:
            return []
        per_chat = max(200, limit // max(1, len(chat_ids)))
        ham_rows: list[dict[str, Any]] = []
        for cid in chat_ids:
            if not _looks_like_int(cid):
                continue
            try:
                recent = self.chat_history.get_recent_chat_messages(cid, limit=per_chat * 2)
            except Exception:
                continue
            sender_freq = Counter(str(msg.sender_id) for msg in recent if msg.sender_id is not None)
            # 先取较活跃用户的干净消息，不足再补齐其他非封禁用户的干净消息
            for require_active in (True, False):
                for msg in recent:
                    if len(ham_rows) >= limit:
                        return ham_rows
                    text = str(msg.text or "").strip()
                    if not text:
                        continue
                    sid = str(msg.sender_id or "")
                    if sid and sid in banned_target_ids:
                        continue
                    if require_active and sender_freq.get(sid, 0) < 3:
                        continue
                    if not require_active and sender_freq.get(sid, 0) >= 3:
                        continue
                    # 排除漏网的明显广告，避免污染本地负样本
                    check = evaluate_local_rules(text)
                    if check["score"] >= 0.50:
                        continue
                    ham_rows.append({"text": text})
        return ham_rows

    def retrain_local_model(self) -> dict[str, Any]:
        """基于本群已封禁样本、正常聊天历史、可选外部开源语料与误判反例重训纯本地模型。"""
        confirmed = self.store.list_confirmed_spam_messages(limit=5000)
        fp_texts = self.store.list_false_positive_texts(limit=200)
        banned_ids = {str(item.get("target_id") or "") for item in confirmed if item.get("target_id")}
        chat_ids_seen: list[str] = []
        for cid in [str(item.get("chat_id") or "") for item in confirmed] + [str(g) for g in self.config.allowed_groups]:
            c = cid.strip()
            if c and _looks_like_int(c) and c not in chat_ids_seen:
                chat_ids_seen.append(c)
        own_ham = self._sample_normal_ham_messages(
            chat_ids=chat_ids_seen[:10],
            banned_target_ids=banned_ids,
            limit=2500,
        )
        # 本群真实封禁给 3 倍权重、本群正常聊天给 2 倍权重，确保始终贴合本群语境
        # 对外部引用广告优先使用外部引用主体训练，避免“牛啊”等掩护正文污染模型
        weighted_own_spam: list[dict[str, Any]] = []
        for item in confirmed:
            for train_text in _extract_training_texts_from_row(item):
                weighted_own_spam.append({**item, "text": train_text, "weight": 3})
        weighted_own_ham = [{**item, "weight": 2} for item in own_ham]
        ext_spam, ext_ham = load_external_corpus_jsonl(self._resolve_external_corpus_path())
        meta = self.local_model.train(
            weighted_own_spam + ext_spam,
            weighted_own_ham + ext_ham,
            fp_texts,
            external_spam_count=len(ext_spam),
            external_ham_count=len(ext_ham),
        )
        self._invalidate_fingerprint_cache()
        self._sync_card_state()
        logger.info(
            "Local spam model retrained: ready=%s spam=%s ham=%s ext=%s/%s fp=%s vocab=%s",
            meta["ready"],
            meta["spam_docs"],
            meta["ham_docs"],
            meta["external_spam_docs"],
            meta["external_ham_docs"],
            meta["false_positive_docs"],
            meta["vocab_size"],
        )
        return meta

    def import_external_corpus(
        self,
        raw_content: str,
        *,
        source_name: str = "uploaded",
        replace: bool = False,
    ) -> dict[str, Any]:
        """导入 CSV / JSONL 外部开源广告语料到运行时数据目录，并立即重训本地模型。"""
        corpus_path = self._resolve_external_corpus_path()
        if corpus_path is None:
            return {"ok": False, "error": "未配置外部语料存储路径"}
        parsed = parse_external_corpus_text(raw_content, default_source=source_name)
        if not parsed:
            return {"ok": False, "error": "未解析到有效语料行（支持含 label/text 列的 CSV 或 JSONL）"}
        merged: list[dict[str, str]] = []
        if not replace and corpus_path.exists():
            try:
                existing_raw = corpus_path.read_text(encoding="utf-8", errors="replace")
                merged.extend(parse_external_corpus_text(existing_raw, default_source="external"))
            except OSError:
                pass
        merged.extend(parsed)
        spam_cnt, ham_cnt = save_external_corpus_jsonl(corpus_path, merged)
        meta = self.retrain_local_model()
        return {
            "ok": True,
            "imported_rows": len(parsed),
            "external_spam_docs": spam_cnt,
            "external_ham_docs": ham_cnt,
            "local_model": meta,
        }

    def clear_external_corpus(self) -> dict[str, Any]:
        """清空运行时外部语料文件并基于本群自身数据重新训练模型。"""
        corpus_path = self._resolve_external_corpus_path()
        removed = False
        if corpus_path is not None and corpus_path.exists():
            try:
                corpus_path.unlink()
                removed = True
            except OSError as exc:
                return {"ok": False, "error": f"删除外部语料文件失败：{exc}"}
        meta = self.retrain_local_model()
        return {"ok": True, "removed": removed, "local_model": meta}

    def _schedule_local_retrain(self) -> None:
        if not self.config.enable_local_ml_model:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                self.retrain_local_model()
            except Exception:
                logger.debug("Sync local model retrain failed", exc_info=True)
            return
        task = loop.create_task(asyncio.to_thread(self.retrain_local_model))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _evaluate_local_spam_pipeline(
        self,
        *,
        text: str,
        sender_name: str,
        links: list[str],
        raw_meta: dict[str, Any],
        burst_accounts: int = 1,
        contact_burst_accounts: int = 1,
    ) -> dict[str, Any]:
        """三层纯本地综合评估（指纹快筛 + 反混淆特征规则 + 本地自学习模型），返回完整明细。"""
        norm = normalize_spam_text(text)
        tmpl = spam_text_template(norm)
        cache = self._load_fingerprint_cache()

        # 优先检查管理员自定义正常词白名单，命中直接放行
        rule_res = evaluate_local_rules(
            text,
            sender_name=sender_name,
            links=links,
            raw_meta=raw_meta,
            custom_blacklist=self.config.custom_blacklist_keywords,
            custom_whitelist=self.config.custom_whitelist_keywords,
        )
        if rule_res["whitelisted"]:
            return {
                "is_spam": False,
                "score": 0.0,
                "high_confidence": False,
                "detector": "whitelist",
                "category": "白名单放行",
                "reason": rule_res["reasons"][0],
                "reasons": list(rule_res["reasons"]),
                "normalized_text": norm,
                "burst_accounts": max(burst_accounts, contact_burst_accounts),
                "fingerprint_hit": False,
                "rule_score": 0.0,
                "ml_prob": 0.0,
                "ml_contribution": 0.0,
                "ml_matched_features": [],
            }

        # 第一层：已封禁广告文案/模板指纹、广告贴纸与广告名片快筛（高确定性直封）
        if self.config.enable_fingerprint_fast_match:
            sticker_doc_id = str(raw_meta.get("sticker_document_id") or "").strip()
            if sticker_doc_id and sticker_doc_id in cache["sticker_doc_ids"]:
                return {
                    "is_spam": True,
                    "score": 0.99,
                    "high_confidence": True,
                    "detector": "sticker_fingerprint",
                    "category": "广告贴纸",
                    "reason": "命中已封禁广告贴纸特征",
                    "reasons": ["命中已封禁广告贴纸特征"],
                    "normalized_text": norm,
                    "burst_accounts": max(burst_accounts, contact_burst_accounts),
                    "fingerprint_hit": True,
                    "rule_score": 0.0,
                    "ml_prob": 0.0,
                    "ml_contribution": 0.0,
                    "ml_matched_features": [],
                }
            c_uid = _normalize_contact_user_id(raw_meta.get("contact_user_id"))
            if c_uid and c_uid in cache["contact_user_ids"]:
                return {
                    "is_spam": True,
                    "score": 0.99,
                    "high_confidence": True,
                    "detector": "contact_fingerprint",
                    "category": "广告名片",
                    "reason": "命中已封禁广告名片账号特征",
                    "reasons": ["命中已封禁广告名片账号特征"],
                    "normalized_text": norm,
                    "burst_accounts": max(burst_accounts, contact_burst_accounts),
                    "fingerprint_hit": True,
                    "rule_score": rule_res["score"] if self.config.enable_local_rules else 0.0,
                    "ml_prob": 0.0,
                    "ml_contribution": 0.0,
                    "ml_matched_features": [],
                }
            c_phone = _normalize_contact_phone(raw_meta.get("contact_phone"))
            if c_phone and c_phone in cache["contact_phones"]:
                return {
                    "is_spam": True,
                    "score": 0.99,
                    "high_confidence": True,
                    "detector": "contact_fingerprint",
                    "category": "广告名片",
                    "reason": "命中已封禁广告名片手机号特征",
                    "reasons": ["命中已封禁广告名片手机号特征"],
                    "normalized_text": norm,
                    "burst_accounts": max(burst_accounts, contact_burst_accounts),
                    "fingerprint_hit": True,
                    "rule_score": rule_res["score"] if self.config.enable_local_rules else 0.0,
                    "ml_prob": 0.0,
                    "ml_contribution": 0.0,
                    "ml_matched_features": [],
                }
            fp_candidates: list[tuple[str, str]] = []
            if norm:
                fp_candidates.append((norm, tmpl))
            contact_raw = _compose_contact_text(raw_meta)
            if contact_raw:
                c_norm = normalize_spam_text(contact_raw)
                if c_norm and all(c_norm != existing[0] for existing in fp_candidates):
                    fp_candidates.append((c_norm, spam_text_template(c_norm)))
            if raw_meta.get("external_reply"):
                for ext_raw in (
                    str(raw_meta.get("external_reply_text") or "").strip(),
                    _compose_external_reply_text(raw_meta),
                ):
                    ext_norm = normalize_spam_text(ext_raw)
                    if ext_norm and all(ext_norm != existing[0] for existing in fp_candidates):
                        fp_candidates.append((ext_norm, spam_text_template(ext_norm)))

            for cand_norm, _ in fp_candidates:
                if cand_norm in cache["exact_norms"]:
                    return {
                        "is_spam": True,
                        "score": 0.99,
                        "high_confidence": True,
                        "detector": "fingerprint",
                        "category": "已知广告文案",
                        "reason": "命中已封禁广告文案指纹",
                        "reasons": ["命中已封禁广告文案指纹"],
                        "normalized_text": cand_norm,
                        "burst_accounts": max(burst_accounts, contact_burst_accounts),
                        "fingerprint_hit": True,
                        "rule_score": rule_res["score"] if self.config.enable_local_rules else 0.0,
                        "ml_prob": 0.0,
                        "ml_contribution": 0.0,
                        "ml_matched_features": [],
                    }
            for cand_norm, cand_tmpl in fp_candidates:
                if cand_tmpl and "#" in cand_tmpl and cand_tmpl in cache["templates"]:
                    return {
                        "is_spam": True,
                        "score": 0.98,
                        "high_confidence": True,
                        "detector": "fingerprint",
                        "category": "已知广告模板",
                        "reason": "命中已封禁广告数字变体模板",
                        "reasons": ["命中已封禁广告数字变体模板"],
                        "normalized_text": cand_norm,
                        "burst_accounts": max(burst_accounts, contact_burst_accounts),
                        "fingerprint_hit": True,
                        "rule_score": rule_res["score"] if self.config.enable_local_rules else 0.0,
                        "ml_prob": 0.0,
                        "ml_contribution": 0.0,
                        "ml_matched_features": [],
                    }

        # 第二层：纯本地反混淆特征与黑灰产意图规则打分
        if self.config.enable_local_rules:
            rule_score = float(rule_res["score"])
            reasons = list(rule_res["reasons"])
            category = str(rule_res["category"] or "广告推广")
            blacklisted = bool(rule_res["blacklisted"])
        else:
            rule_score = 0.0
            reasons = []
            category = "广告推广"
            blacklisted = False

        # 第三层：纯本地字符 N-gram 朴素贝叶斯自学习模型
        ml_prob = 0.0
        ml_contribution = 0.0
        ml_feats: list[str] = []
        if self.config.enable_local_ml_model and self.local_model.is_ready and text.strip():
            ml_res = self.local_model.predict(
                text,
                sender_name=sender_name,
                has_links=bool(links),
            )
            ml_prob = float(ml_res["prob"])
            ml_contribution = float(ml_res["contribution"])
            ml_feats = list(ml_res["matched_features"])
            if ml_contribution > 0:
                reasons.append(f"本地模型风险分 {round(ml_prob * 100)}%")

        # 多号同文案/同名片群控复读加权
        burst_boost = 0.0
        if contact_burst_accounts >= 2:
            burst_boost = 0.88
            reasons.append(f"多号同发相同联系人名片({contact_burst_accounts}个账号)")
            category = "广告名片"
        elif burst_accounts >= 2:
            if rule_score >= 0.30 or ml_prob >= 0.65:
                burst_boost = 0.45
                reasons.append(f"多号同文案复读({burst_accounts}个账号)")
            elif burst_accounts >= 3 and len(norm) >= 6 and _count_letters_or_cjk(norm) >= 4:
                burst_boost = 0.58
                reasons.append(f"多号密集同文案刷屏({burst_accounts}个账号)")

        # 联系人名片广告载体加权：仅当已命中实质广告规则或本地模型高风险时加分，普通无广告词名片保守放行
        contact_boost = 0.0
        has_contact_meta = bool(raw_meta.get("contact_phone") or raw_meta.get("contact_name"))
        if has_contact_meta and (rule_score >= 0.45 or ml_prob >= 0.70 or ml_contribution >= 0.20):
            contact_boost = 0.25
            reasons.append("联系人名片夹带广告引流")
            if category == "广告推广":
                category = "广告名片"

        # 跨群外部引用轻度加权：仅当已命中实质广告规则或本地模型风险时加分，避免误杀正常跨群引用
        external_reply_boost = 0.0
        if raw_meta.get("external_reply") and (rule_score >= 0.25 or ml_prob >= 0.65 or ml_contribution >= 0.15):
            external_reply_boost = 0.18
            reasons.append("跨群外部引用夹带广告内容")
            if category == "广告推广":
                category = "外部引用广告"

        total_score = round(
            min(1.0, rule_score + ml_contribution + burst_boost + contact_boost + external_reply_boost),
            4,
        )
        warn_th = float(self.config.warn_score_threshold)
        direct_th = float(self.config.direct_ban_score_threshold)
        is_spam = total_score >= warn_th
        effective_burst = max(burst_accounts, contact_burst_accounts)
        high_conf = is_spam and (
            blacklisted
            or total_score >= direct_th
            or (burst_boost > 0 and effective_burst >= 2)
        )

        if blacklisted:
            detector = "custom_rule"
        elif burst_boost > 0:
            detector = "local_burst"
        elif rule_score > 0 and ml_contribution > 0:
            detector = "local_hybrid"
        elif ml_contribution > 0:
            detector = "local_ml"
        else:
            detector = "local_rule"

        return {
            "is_spam": is_spam,
            "score": total_score,
            "high_confidence": high_conf,
            "detector": detector,
            "category": category,
            "reason": "；".join(reasons[:4]) if reasons else "未命中广告特征",
            "reasons": reasons,
            "normalized_text": norm,
            "burst_accounts": effective_burst,
            "fingerprint_hit": False,
            "rule_score": round(rule_score, 4),
            "ml_prob": round(ml_prob, 4),
            "ml_contribution": round(ml_contribution, 4),
            "ml_matched_features": ml_feats,
        }

    def evaluate_test_message(
        self,
        text: str = "",
        *,
        sender_name: str = "",
        username: str = "",
    ) -> dict[str, Any]:
        """供管理后台「本地识别在线测试」预览发言识别或新成员入群昵称/用户名识别结果。"""
        raw = str(text or "").strip()
        clean_name = str(sender_name or "").strip()
        clean_user = str(username or "").strip().lstrip("@")
        join_res = evaluate_join_profile_spam(
            display_name=clean_name,
            username=clean_user,
            custom_blacklist=self.config.custom_blacklist_keywords,
            custom_whitelist=self.config.custom_whitelist_keywords,
        )
        # 若仅填了昵称/用户名而正文留空，则直接按「新成员入群检测」返回结果
        if not raw:
            if join_res["is_spam"]:
                decision = "join_ban"
                decision_label = "入群即封禁（完整模式下检测到广告昵称/用户名直接踢出）"
            else:
                decision = "pass"
                decision_label = "入群放行（昵称/用户名非明确广告，等待发言再判）"
            return {
                "is_spam": bool(join_res["is_spam"]),
                "score": float(join_res["score"]),
                "high_confidence": bool(join_res["is_spam"]),
                "detector": "join_profile",
                "category": str(join_res["category"]),
                "reason": str(join_res["reason"]),
                "reasons": list(join_res["reasons"]),
                "normalized_text": str(join_res["normalized_text"]),
                "ml_prob": 0.0,
                "ml_contribution": 0.0,
                "decision": decision,
                "decision_label": decision_label,
                "join_profile": join_res,
                "warn_score_threshold": self.config.warn_score_threshold,
                "direct_ban_score_threshold": self.config.direct_ban_score_threshold,
                "local_model": self.local_model.metadata(),
            }

        links, raw_meta = _extract_links_and_meta(None, raw)
        res = self._evaluate_local_spam_pipeline(
            text=raw,
            sender_name=clean_name,
            links=links,
            raw_meta=raw_meta,
            burst_accounts=1,
        )
        if not res["is_spam"]:
            decision = "pass"
            decision_label = "放行（正常发言）"
        elif res["high_confidence"] and self.config.direct_ban_high_confidence:
            decision = "direct_ban"
            decision_label = "高确定性直封（完整模式下直接封禁并删全历史）"
        else:
            decision = "warn"
            decision_label = f"删消息并警告（{self.config.warn_window_days} 天内满 {self.config.warn_limit} 次后再发封禁）"
        return {
            **res,
            "decision": decision,
            "decision_label": decision_label,
            "join_profile": join_res,
            "warn_score_threshold": self.config.warn_score_threshold,
            "direct_ban_score_threshold": self.config.direct_ban_score_threshold,
            "local_model": self.local_model.metadata(),
        }

    async def handle_chat_action(self, event: Any) -> HandlerResult:
        """监听新成员入群事件：仅当昵称或 @用户名 高确定性命中广告特征时直接封禁，不确定一律放行等发言。"""
        mode = str(self.config.auto_moderation_mode or "off").strip().lower()
        if mode == "off" or mode not in _AUTO_MOD_MODES or not self.config.auto_kick_ad_username_on_join:
            return HandlerResult.ignored(self.card.id)
        if not (bool(getattr(event, "user_joined", False)) or bool(getattr(event, "user_added", False))):
            return HandlerResult.ignored(self.card.id)

        action_msg = getattr(event, "action_message", None) or getattr(event, "message", None)
        chat_id = getattr(event, "chat_id", getattr(action_msg, "chat_id", None))
        chat = await self._resolve_chat(event, action_msg, chat_id)
        if not self._chat_allowed(chat_id, chat) or not _is_group_context(event, chat, chat_id):
            return HandlerResult.ignored(self.card.id)

        client = getattr(event, "client", None)
        if client is None:
            return HandlerResult.ignored(self.card.id)

        joined_users: list[Any] = []
        if hasattr(event, "get_users"):
            try:
                res_users = await event.get_users()
                if isinstance(res_users, (list, tuple)):
                    joined_users = [u for u in res_users if u is not None]
            except Exception:
                joined_users = []
        if not joined_users and hasattr(event, "get_user"):
            try:
                one = await event.get_user()
                if one is not None:
                    joined_users = [one]
            except Exception:
                joined_users = []
        if not joined_users:
            raw_users = getattr(event, "users", None)
            if isinstance(raw_users, (list, tuple)):
                joined_users = [u for u in raw_users if u is not None]
            elif getattr(event, "user", None) is not None:
                joined_users = [getattr(event, "user")]
        if not joined_users:
            return HandlerResult.ignored(self.card.id)

        me_id = ""
        if hasattr(client, "get_me"):
            try:
                me = await client.get_me()
                me_id = str(getattr(me, "id", "") or "")
            except Exception:
                me_id = ""

        chat_id_str = str(chat_id or "")
        chat_title = str(getattr(chat, "title", "") or getattr(chat, "username", "") or chat_id_str).strip()
        chat_username = str(getattr(chat, "username", "") or "").strip().lstrip("@")
        chat_peer = chat if chat is not None else chat_id
        min_trusted = max(0, int(self.config.trusted_min_history_messages))
        handled_any = False
        banned_any = False

        for user in joined_users:
            target_info = _build_target_info(user)
            target_id = str(target_info.get("target_id") or "").strip()
            if not target_id or (me_id and _same_peer_id(me_id, target_id)):
                continue
            if self._target_exempt(target_info):
                continue

            # 老群友退群重进豁免
            if (
                min_trusted > 0
                and self.chat_history is not None
                and _looks_like_int(chat_id_str)
                and _looks_like_int(target_id)
            ):
                try:
                    hist_cnt = int(self.chat_history.count_user_messages(chat_id_str, target_id) or 0)
                except Exception:
                    hist_cnt = 0
                if hist_cnt >= min_trusted:
                    continue

            if await self._is_target_admin_cached(client, chat_peer, chat_id_str, target_info):
                continue

            verdict = evaluate_join_profile_spam(
                display_name=target_info["target_name"],
                username=target_info["target_username"],
                is_scam=bool(target_info.get("target_is_scam")),
                is_fake=bool(target_info.get("target_is_fake")),
                custom_blacklist=self.config.custom_blacklist_keywords,
                custom_whitelist=self.config.custom_whitelist_keywords,
            )
            if not verdict["is_spam"]:
                continue

            profile_label = _format_target_label(target_info)
            trigger_text = f"[入群昵称/用户名] {profile_label}"
            action_msg_id = int(getattr(action_msg, "id", 0) or 0)

            # observe 与 warn_only 模式下不执行入群踢人，仅记入后台审计观察
            if mode != "enforce":
                mode_label = "观察模式" if mode == "observe" else "仅警告模式"
                self.store.record_action(
                    {
                        "created_at": _now_str(),
                        "action": "auto_observe",
                        "status": "success",
                        "source": "auto_moderation",
                        "chat_id": chat_id_str,
                        "chat_title": chat_title,
                        "chat_username": chat_username,
                        "target_id": target_id,
                        "target_kind": target_info["target_kind"],
                        "target_name": target_info["target_name"],
                        "target_username": target_info["target_username"],
                        "target_first_name": target_info["target_first_name"],
                        "target_last_name": target_info["target_last_name"],
                        "target_is_bot": target_info["target_is_bot"],
                        "target_is_scam": target_info["target_is_scam"],
                        "target_is_fake": target_info["target_is_fake"],
                        "trigger_message_id": action_msg_id,
                        "trigger_text": trigger_text,
                        "reason": verdict["reason"],
                        "detail": f"{mode_label}（未踢人）：检测到入群广告昵称/用户名，拟直接永久封禁；依据：{verdict['reason']}",
                        "confidence": verdict["score"],
                        "detector": "join_profile",
                        "category": verdict["category"],
                    }
                )
                self._sync_card_state()
                logger.info(
                    "Join-profile spam observed: chat_id=%s target_id=%s label=%s reason=%s",
                    chat_id_str,
                    target_id,
                    profile_label,
                    verdict["reason"],
                )
                continue

            can_mod, perm_err = await self._can_self_moderate_cached(client, chat_peer, chat_id_str)
            if not can_mod:
                logger.warning("Join-profile auto ban skipped due to permissions: chat_id=%s err=%s", chat_id_str, perm_err)
                continue

            target_peer = target_info.get("entity") or (int(target_id) if _looks_like_int(target_id) else target_id)
            try:
                await self._execute_ban(
                    client,
                    chat_peer,
                    chat,
                    chat_id,
                    target_peer,
                    revoke_basic_history=self.config.delete_all_messages,
                    target_info=target_info,
                    trigger_msg_id=action_msg_id,
                )
            except Exception as exc:
                err_msg = _humanize_telegram_error(exc)
                logger.warning("Join-profile auto ban failed: chat_id=%s target_id=%s err=%s", chat_id_str, target_id, exc)
                self.store.record_action(
                    {
                        "created_at": _now_str(),
                        "action": "auto_ban",
                        "status": "failed",
                        "source": "auto_moderation",
                        "chat_id": chat_id_str,
                        "chat_title": chat_title,
                        "chat_username": chat_username,
                        "target_id": target_id,
                        "target_kind": target_info["target_kind"],
                        "target_name": target_info["target_name"],
                        "target_username": target_info["target_username"],
                        "target_first_name": target_info["target_first_name"],
                        "target_last_name": target_info["target_last_name"],
                        "target_is_bot": target_info["target_is_bot"],
                        "target_is_scam": target_info["target_is_scam"],
                        "target_is_fake": target_info["target_is_fake"],
                        "trigger_message_id": action_msg_id,
                        "trigger_text": trigger_text,
                        "reason": verdict["reason"],
                        "detail": f"入群广告账号自动封禁失败：{err_msg}",
                        "confidence": verdict["score"],
                        "detector": "join_profile",
                        "category": verdict["category"],
                    }
                )
                self._sync_card_state()
                continue

            banned_any = True
            handled_any = True
            action_id = self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "auto_ban",
                    "status": "success",
                    "source": "auto_moderation",
                    "chat_id": chat_id_str,
                    "chat_title": chat_title,
                    "chat_username": chat_username,
                    "target_id": target_id,
                    "target_kind": target_info["target_kind"],
                    "target_name": target_info["target_name"],
                    "target_username": target_info["target_username"],
                    "target_first_name": target_info["target_first_name"],
                    "target_last_name": target_info["target_last_name"],
                    "target_is_bot": target_info["target_is_bot"],
                    "target_is_scam": target_info["target_is_scam"],
                    "target_is_fake": target_info["target_is_fake"],
                    "trigger_message_id": action_msg_id,
                    "trigger_text": trigger_text,
                    "deleted_all_history": False,
                    "reason": verdict["reason"],
                    "detail": f"新成员入群昵称/用户名明确为广告，已立即永久封禁；依据：{verdict['reason']}",
                    "confidence": verdict["score"],
                    "detector": "join_profile",
                    "category": verdict["category"],
                }
            )
            self._sync_card_state()
            logger.info(
                "Join-profile auto ban succeeded: action_id=%s chat_id=%s target_id=%s label=%s",
                action_id,
                chat_id_str,
                target_id,
                profile_label,
            )

        # 若本次踢掉了入群广告号且群里有入群系统消息，顺手清理保持群聊干净
        if banned_any and action_msg is not None:
            action_msg_id = int(getattr(action_msg, "id", 0) or 0)
            if action_msg_id > 0 and hasattr(client, "delete_messages"):
                try:
                    await client.delete_messages(chat_peer, [action_msg_id], revoke=True)
                except TypeError:
                    await client.delete_messages(chat_peer, [action_msg_id])
                except Exception:
                    pass
            else:
                await safe_delete_message(action_msg, "group_moderation_join_service_cleanup")

        if handled_any:
            return HandlerResult.handled(self.card.id, "auto banned join ad user")
        return HandlerResult.ignored(self.card.id)

    async def _classify_incoming_spam(
        self,
        *,
        chat_id_str: str,
        chat_title: str,
        target_info: dict[str, Any],
        text: str,
        media_type: str,
        links: list[str],
        raw_meta: dict[str, Any],
        history_count: int,
    ) -> dict[str, Any] | None:
        """纯本地三层识别（指纹快筛 + 反混淆意图规则 + 本地自学习模型 + 多号复读），零外部 AI 调用。"""
        eval_text = _compose_moderation_eval_text(text, raw_meta)
        ext_text = _compose_external_reply_text(raw_meta)
        norm = normalize_spam_text(eval_text)
        now_ts = time.time()
        target_id_str = str(target_info.get("target_id") or "")
        burst_source = ext_text if (raw_meta.get("external_reply") and ext_text) else eval_text
        burst_norm = normalize_spam_text(burst_source)
        burst_tmpl = spam_text_template(burst_norm)
        burst_key = burst_tmpl if (burst_tmpl and "#" in burst_tmpl) else burst_norm
        burst_accounts = self._record_and_count_burst(
            chat_id_str,
            burst_key,
            target_id_str,
            now_ts,
        )
        cache = self._load_fingerprint_cache()
        contact_burst_accounts = 1
        c_uid = _normalize_contact_user_id(raw_meta.get("contact_user_id"))
        if c_uid and c_uid not in cache["excluded_contact_user_ids"]:
            contact_burst_accounts = max(
                contact_burst_accounts,
                self._record_and_count_burst(
                    chat_id_str,
                    f"contact_uid:{c_uid}",
                    target_id_str,
                    now_ts,
                    structured=True,
                ),
            )
        c_phone = _normalize_contact_phone(raw_meta.get("contact_phone"))
        if c_phone and c_phone not in cache["excluded_contact_phones"]:
            contact_burst_accounts = max(
                contact_burst_accounts,
                self._record_and_count_burst(
                    chat_id_str,
                    f"contact_phone:{c_phone}",
                    target_id_str,
                    now_ts,
                    structured=True,
                ),
            )
        has_contact_info = bool(raw_meta.get("contact_phone") or raw_meta.get("contact_name"))
        has_sticker_id = bool(raw_meta.get("sticker_document_id"))
        has_external_signal = bool(raw_meta.get("external_reply") and (ext_text or links or has_contact_info or has_sticker_id))
        if not eval_text and not has_contact_info and not has_sticker_id:
            return None
        if not has_contact_info and not has_sticker_id and not links and not has_external_signal and len(norm) <= 2:
            return None

        evaluated = self._evaluate_local_spam_pipeline(
            text=eval_text,
            sender_name=str(target_info.get("target_name") or ""),
            links=links,
            raw_meta=raw_meta,
            burst_accounts=burst_accounts,
            contact_burst_accounts=contact_burst_accounts,
        )
        if not evaluated["is_spam"]:
            return None
        return {
            "is_spam": True,
            "confidence": float(evaluated["score"]),
            "high_confidence": bool(evaluated["high_confidence"]),
            "detector": str(evaluated["detector"]),
            "category": str(evaluated["category"]),
            "reason": str(evaluated["reason"]),
            "normalized_text": str(evaluated["normalized_text"]),
            "burst_accounts": int(evaluated.get("burst_accounts") or max(burst_accounts, contact_burst_accounts)),
        }

    async def _send_group_notice(self, client: Any, chat_peer: Any, html_text: str) -> None:
        if not hasattr(client, "send_message"):
            return
        try:
            sent = await client.send_message(chat_peer, html_text, parse_mode="html")
        except TypeError:
            sent = await client.send_message(chat_peer, html_text)
        except Exception as exc:
            logger.warning("Failed to send group moderation notice: %s", exc)
            return
        delay = max(0, int(self.config.warn_message_delete_after_seconds))
        if delay > 0 and sent is not None:
            self._schedule_delete(sent, float(delay), "group_moderation_warn_notice_cleanup")

    async def _handle_auto_moderation(
        self,
        event: Any,
        message: Any,
        mode: str,
    ) -> HandlerResult:
        if message is None:
            return HandlerResult.ignored(self.card.id)
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        chat = await self._resolve_chat(event, message, chat_id)
        if not self._chat_allowed(chat_id, chat) or not _is_group_context(event, chat, chat_id):
            return HandlerResult.ignored(self.card.id)

        client = getattr(event, "client", None)
        if client is None:
            return HandlerResult.ignored(self.card.id)

        text = message_text(message)
        media_type, has_media = _detect_media_type(message)
        has_external_reply_hint = bool(_extract_external_reply_info(message, current_chat_id=chat_id))
        # 跳过纯入群/改群名等空系统服务消息
        if not text and not has_media and not has_external_reply_hint:
            return HandlerResult.ignored(self.card.id)

        chat_id_str = str(chat_id or "")
        msg_id = int(getattr(message, "id", 0) or 0)
        if not is_edited_event(event) and not self._mark_message_seen(chat_id_str, msg_id):
            return HandlerResult.ignored(self.card.id)

        target_info, err = await self._resolve_replied_target(client, message, chat_id)
        if err or target_info is None:
            return HandlerResult.ignored(self.card.id)
        if self._target_exempt(target_info):
            return HandlerResult.ignored(self.card.id)

        # 不审自己
        if hasattr(client, "get_me"):
            try:
                me = await client.get_me()
                if me is not None and _same_peer_id(getattr(me, "id", ""), target_info["target_id"]):
                    return HandlerResult.ignored(self.card.id)
            except Exception:
                pass

        # 老群友免审（本群历史发言达到阈值直接放行）
        history_count = 0
        if (
            self.chat_history is not None
            and _looks_like_int(chat_id_str)
            and _looks_like_int(target_info["target_id"])
        ):
            try:
                history_count = int(self.chat_history.count_user_messages(chat_id_str, target_info["target_id"]) or 0)
            except Exception:
                history_count = 0
        min_trusted = max(0, int(self.config.trusted_min_history_messages))
        if min_trusted > 0 and history_count >= min_trusted:
            return HandlerResult.ignored(self.card.id)

        chat_peer = chat if chat is not None else chat_id
        if await self._is_target_admin_cached(client, chat_peer, chat_id_str, target_info):
            return HandlerResult.ignored(self.card.id)

        chat_title = str(getattr(chat, "title", "") or getattr(chat, "username", "") or chat_id_str).strip()
        chat_username = str(getattr(chat, "username", "") or "").strip().lstrip("@")
        external_reply_info = (
            await self._enrich_external_reply_info(client, message, chat_id_str)
            if has_external_reply_hint
            else {}
        )
        links, raw_meta = _extract_links_and_meta(
            message,
            text,
            chat_id=chat_id_str,
            external_reply_override=external_reply_info,
        )
        trigger_preview = _format_trigger_preview(text, raw_meta)

        target_lock = self._get_target_lock(chat_id_str, target_info["target_id"])
        async with target_lock:
            verdict = await self._classify_incoming_spam(
                chat_id_str=chat_id_str,
                chat_title=chat_title,
                target_info=target_info,
                text=text,
                media_type=media_type,
                links=links,
                raw_meta=raw_meta,
                history_count=history_count,
            )
            if verdict is None:
                return HandlerResult.ignored(self.card.id)

            warn_limit = max(1, int(self.config.warn_limit))
            warn_window_days = max(1, int(self.config.warn_window_days))
            prior_warnings = self.store.count_active_warnings(
                chat_id_str,
                target_info["target_id"],
                window_days=warn_window_days,
            )
            high_conf = bool(verdict.get("high_confidence"))
            should_direct_ban = bool(self.config.direct_ban_high_confidence and high_conf)
            should_escalate_ban = prior_warnings >= warn_limit

            trigger_record = self._build_single_message_record(
                message,
                chat_id=chat_id_str,
                chat_title=chat_title,
                target_info=target_info,
                source="auto_trigger",
                external_reply=external_reply_info,
            )

            # 1) 观察模式：只记录判定结果与原消息，绝不删消息、不发警告、不封禁
            if mode == "observe":
                if should_direct_ban:
                    planned = "拟高确定性直接封禁并清空历史"
                elif should_escalate_ban:
                    planned = f"拟因 {warn_window_days} 天内已满 {warn_limit} 次警告升级封禁"
                else:
                    planned = f"拟删消息并记第 {prior_warnings + 1}/{warn_limit} 次警告"
                detail_text = f"观察模式（未动手）：{planned}；判定依据：{verdict['reason']}"
                action_id = self.store.record_action(
                    {
                        "created_at": _now_str(),
                        "action": "auto_observe",
                        "status": "success",
                        "source": "auto_moderation",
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
                        "trigger_message_id": msg_id,
                        "trigger_text": trigger_preview,
                        "reason": verdict["reason"],
                        "detail": detail_text,
                        "confidence": verdict["confidence"],
                        "detector": verdict["detector"],
                        "category": verdict["category"],
                    },
                    [trigger_record],
                )
                self._sync_card_state()
                logger.info(
                    "Auto moderation observe hit: action_id=%s chat_id=%s target_id=%s detector=%s conf=%.2f",
                    action_id,
                    chat_id_str,
                    target_info["target_id"],
                    verdict["detector"],
                    verdict["confidence"],
                )
                return HandlerResult.ignored(self.card.id)

            can_mod, perm_err = await self._can_self_moderate_cached(client, chat_peer, chat_id_str)
            if not can_mod:
                logger.warning("Auto moderation skipped due to permissions: chat_id=%s err=%s", chat_id_str, perm_err)
                return HandlerResult.ignored(self.card.id)

            # 2) 完整封禁模式下的直接封禁 / 满警告升级封禁
            if mode == "enforce" and (should_direct_ban or should_escalate_ban):
                return await self._execute_auto_ban(
                    client=client,
                    chat_peer=chat_peer,
                    chat=chat,
                    chat_id=chat_id,
                    chat_id_str=chat_id_str,
                    chat_title=chat_title,
                    chat_username=chat_username,
                    target_info=target_info,
                    trigger_message=message,
                    verdict=verdict,
                    prior_warnings=prior_warnings,
                    warn_limit=warn_limit,
                    warn_window_days=warn_window_days,
                    is_direct_ban=should_direct_ban,
                    trigger_external_reply=external_reply_info,
                )

            # 3) 删除消息 + 发送警告（warn_only 模式，或 enforce 模式下尚未满警告上限）
            return await self._execute_auto_warn(
                client=client,
                chat_peer=chat_peer,
                chat_id_str=chat_id_str,
                chat_title=chat_title,
                chat_username=chat_username,
                target_info=target_info,
                trigger_message=message,
                trigger_record=trigger_record,
                verdict=verdict,
                prior_warnings=prior_warnings,
                warn_limit=warn_limit,
                warn_window_days=warn_window_days,
                mode=mode,
            )

    async def _execute_auto_warn(
        self,
        *,
        client: Any,
        chat_peer: Any,
        chat_id_str: str,
        chat_title: str,
        chat_username: str,
        target_info: dict[str, Any],
        trigger_message: Any,
        trigger_record: dict[str, Any],
        verdict: dict[str, Any],
        prior_warnings: int,
        warn_limit: int,
        warn_window_days: int,
        mode: str,
    ) -> HandlerResult:
        msg_id = int(getattr(trigger_message, "id", 0) or 0)
        text = _format_trigger_preview(
            message_text(trigger_message),
            trigger_record.get("raw_meta") if isinstance(trigger_record, dict) else None,
        )
        deleted = False
        delete_err = ""
        if msg_id > 0 and hasattr(client, "delete_messages"):
            try:
                await client.delete_messages(chat_peer, [msg_id], revoke=True)
                deleted = True
            except TypeError:
                await client.delete_messages(chat_peer, [msg_id])
                deleted = True
            except Exception as exc:
                delete_err = _humanize_telegram_error(exc)
        if not deleted:
            deleted = await safe_delete_message(trigger_message, "auto_moderation_warn_delete")
        if not deleted:
            err_text = delete_err or "删除违规消息失败"
            self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "auto_warn",
                    "status": "failed",
                    "source": "auto_moderation",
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
                    "trigger_message_id": msg_id,
                    "trigger_text": text,
                    "reason": verdict["reason"],
                    "detail": f"自动删消息失败：{err_text}",
                    "confidence": verdict["confidence"],
                    "detector": verdict["detector"],
                    "category": verdict["category"],
                },
                [trigger_record],
            )
            self._sync_card_state()
            return HandlerResult.failed(self.card.id, err_text)

        new_count = prior_warnings + 1
        now_str = _now_str()
        mode_note = "（当前为仅警告模式）" if mode == "warn_only" and new_count > warn_limit else ""
        detail_text = (
            f"已自动删除消息并记第 {new_count}/{warn_limit} 次警告（{warn_window_days} 天内累计）{mode_note}；"
            f"判定：{verdict['reason']}"
        )
        action_id = self.store.record_action(
            {
                "created_at": now_str,
                "action": "auto_warn",
                "status": "success",
                "source": "auto_moderation",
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
                "trigger_message_id": msg_id,
                "trigger_text": text,
                "reason": verdict["reason"],
                "detail": detail_text,
                "confidence": verdict["confidence"],
                "detector": verdict["detector"],
                "category": verdict["category"],
            },
            [trigger_record],
        )
        self.store.record_warning(
            {
                "created_at": now_str,
                "created_ts": time.time(),
                "chat_id": chat_id_str,
                "chat_title": chat_title,
                "target_id": target_info["target_id"],
                "target_kind": target_info["target_kind"],
                "target_name": target_info["target_name"],
                "target_username": target_info["target_username"],
                "message_id": msg_id,
                "message_text": text,
                "normalized_text": verdict.get("normalized_text") or "",
                "detector": verdict["detector"],
                "confidence": verdict["confidence"],
                "category": verdict["category"],
                "reason": verdict["reason"],
                "action_id": action_id,
            }
        )
        self._sync_card_state()

        label = html.escape(_format_target_label(target_info))
        cat = html.escape(verdict["category"] or "违规广告")
        if mode == "warn_only" and new_count > warn_limit:
            warn_html = (
                f"⚠️ <b>{label}</b> 的消息涉嫌{cat}，已自动删除"
                f"（{warn_window_days} 天内第 <b>{new_count}</b> 次警告）。如有误判请联系管理员。"
            )
        else:
            warn_html = (
                f"⚠️ <b>{label}</b> 的消息涉嫌{cat}，已自动删除"
                f"（{warn_window_days} 天内警告 <b>{new_count}/{warn_limit}</b>，"
                f"满 {warn_limit} 次后再发将自动封禁并清理全部消息）。如有误判请联系管理员。"
            )
        await self._send_group_notice(client, chat_peer, warn_html)
        logger.info(
            "Auto moderation warn executed: action_id=%s chat_id=%s target_id=%s warn=%s/%s detector=%s conf=%.2f",
            action_id,
            chat_id_str,
            target_info["target_id"],
            new_count,
            warn_limit,
            verdict["detector"],
            verdict["confidence"],
        )
        return HandlerResult.handled(
            self.card.id,
            "auto warned spam message",
            {
                "action_id": action_id,
                "chat_id": chat_id_str,
                "target_id": target_info["target_id"],
                "warning_count": new_count,
                "warn_limit": warn_limit,
            },
        )

    async def _execute_auto_ban(
        self,
        *,
        client: Any,
        chat_peer: Any,
        chat: Any,
        chat_id: Any,
        chat_id_str: str,
        chat_title: str,
        chat_username: str,
        target_info: dict[str, Any],
        trigger_message: Any,
        verdict: dict[str, Any],
        prior_warnings: int,
        warn_limit: int,
        warn_window_days: int,
        is_direct_ban: bool,
        trigger_external_reply: dict[str, Any] | None = None,
    ) -> HandlerResult:
        trigger_msg_id = int(getattr(trigger_message, "id", 0) or 0)
        trigger_raw_text = message_text(trigger_message)
        target_peer = target_info.get("entity") or target_info.get("peer") or (
            int(target_info["target_id"]) if _looks_like_int(target_info["target_id"]) else target_info["target_id"]
        )
        # 提前解析输入实体，确保 min=True 用户在抓历史、举报、封禁与清空全历史各步骤都可用
        input_chat, input_target = await self._resolve_input_entities(
            client,
            chat_peer,
            target_peer,
            target_info=target_info,
            trigger_msg_id=trigger_msg_id,
        )
        captured_messages, album_ids = await self._capture_target_messages(
            client,
            chat_peer,
            chat_id_str,
            chat_title,
            target_info,
            trigger_message,
            trigger_external_reply=trigger_external_reply,
        )
        trigger_cap = next((item for item in captured_messages if item.get("is_trigger")), None)
        trigger_text = _format_trigger_preview(
            trigger_raw_text,
            trigger_cap.get("raw_meta") if isinstance(trigger_cap, dict) else trigger_external_reply,
        )
        captured_msg_ids = [
            int(item["message_id"]) for item in captured_messages if int(item.get("message_id") or 0) > 0
        ]
        reported_spam = False
        if self.config.report_spam and _is_supergroup(chat, chat_id) and captured_msg_ids:
            reported_spam = await self._execute_report_spam(client, input_chat, input_target, captured_msg_ids)

        try:
            await self._execute_ban(
                client,
                chat_peer,
                chat,
                chat_id,
                target_peer,
                revoke_basic_history=self.config.delete_all_messages,
                target_info=target_info,
                trigger_msg_id=trigger_msg_id,
            )
        except Exception as exc:
            err_msg = _humanize_telegram_error(exc)
            logger.warning(
                "Auto ban failed: chat_id=%s target_id=%s error=%s",
                chat_id_str,
                target_info["target_id"],
                exc,
            )
            # 封禁失败时（非管理员权限保护）兜底删除触发广告消息，避免广告残留在群里
            fallback_deleted = False
            exc_low = f"{type(exc).__name__} {exc}".lower()
            if "useradmininvalid" not in exc_low:
                fallback_ids = list(album_ids) if album_ids else ([trigger_msg_id] if trigger_msg_id > 0 else [])
                if fallback_ids and hasattr(client, "delete_messages"):
                    try:
                        await client.delete_messages(chat_peer, fallback_ids, revoke=True)
                        fallback_deleted = True
                    except TypeError:
                        try:
                            await client.delete_messages(chat_peer, fallback_ids)
                            fallback_deleted = True
                        except Exception:
                            pass
                    except Exception:
                        pass
                if not fallback_deleted and trigger_message is not None:
                    fallback_deleted = await safe_delete_message(
                        trigger_message,
                        "auto_moderation_ban_failed_fallback_delete",
                    )
            fail_detail = (
                f"自动封禁失败：{err_msg}（已兜底删除触发消息）"
                if fallback_deleted
                else f"自动封禁失败：{err_msg}"
            )
            self.store.record_action(
                {
                    "created_at": _now_str(),
                    "action": "auto_ban",
                    "status": "failed",
                    "source": "auto_moderation",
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
                    "reason": verdict["reason"],
                    "detail": fail_detail,
                    "confidence": verdict["confidence"],
                    "detector": verdict["detector"],
                    "category": verdict["category"],
                }
            )
            self._sync_card_state()
            return HandlerResult.failed(self.card.id, err_msg)

        deleted_all, delete_note = await self._execute_delete_messages(
            client,
            chat_peer,
            chat,
            chat_id,
            target_peer,
            album_ids=album_ids,
            captured_ids=captured_msg_ids,
            target_info=target_info,
            trigger_msg_id=trigger_msg_id,
        )
        status = "partial" if delete_note and "失败" in delete_note else "success"
        trigger_mode_desc = (
            "高确定性广告直接永久封禁"
            if is_direct_ban
            else f"{warn_window_days} 天内已累计 {prior_warnings} 次警告（满 {warn_limit} 次）再次违规，自动永久封禁"
        )
        detail_parts = [trigger_mode_desc]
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
                "action": "auto_ban",
                "status": status,
                "source": "auto_moderation",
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
                "reason": verdict["reason"],
                "detail": detail_text,
                "confidence": verdict["confidence"],
                "detector": verdict["detector"],
                "category": verdict["category"],
            },
            captured_messages,
        )
        self._invalidate_fingerprint_cache()
        self._schedule_local_retrain()
        self._sync_card_state()

        # 满警告升级封禁时在群里发简短自动撤回提示；高确定性广告号直接静默封清避免群控冲群时刷屏
        if not is_direct_ban:
            label = html.escape(_format_target_label(target_info))
            cat = html.escape(verdict["category"] or "违规广告")
            ban_html = (
                f"🚫 已自动封禁并清理 <b>{label}</b>"
                f"（{warn_window_days} 天内警告已满 {warn_limit} 次，再次触发：{cat}）。"
            )
            await self._send_group_notice(client, chat_peer, ban_html)

        logger.info(
            "Auto moderation ban executed: action_id=%s chat_id=%s target_id=%s direct=%s detector=%s conf=%.2f captured=%s",
            action_id,
            chat_id_str,
            target_info["target_id"],
            is_direct_ban,
            verdict["detector"],
            verdict["confidence"],
            len(captured_messages),
        )
        return HandlerResult.handled(
            self.card.id,
            "auto banned spammer",
            {
                "action_id": action_id,
                "chat_id": chat_id_str,
                "target_id": target_info["target_id"],
                "direct_ban": is_direct_ban,
                "captured_messages": len(captured_messages),
                "deleted_all_history": deleted_all,
            },
        )

    async def _handle_unwarn(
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
            latest = self.store.latest_warn_for_chat(chat_id_str)
            hint = f"用法：<code>{prefix} @用户名</code> 或 <code>{prefix} 用户ID</code>（也可回复消息发送）"
            if latest and latest.get("target_id"):
                latest_label = html.escape(_format_target_label(latest))
                latest_id = html.escape(str(latest["target_id"]))
                hint += f"\n本群最近警告：{latest_label}，可发 <code>{prefix} {latest_id}</code>"
            await self._finish_command_message(message, hint, is_error=True)
            return HandlerResult.handled(self.card.id, "unwarn missing target")

        if err or target_info is None:
            await self._finish_command_message(message, f"⚠️ {err or '无法识别撤销警告目标'}", is_error=True)
            return HandlerResult.handled(self.card.id, "unwarn target rejected", {"error": err})

        res = self.revoke_target_warnings(
            chat_id=chat_id_str,
            target_id=target_info["target_id"],
            target_name=target_info["target_name"],
            target_username=target_info["target_username"],
            target_kind=target_info["target_kind"],
            chat_title=chat_title,
            source="command",
            reason=reason,
        )
        label = html.escape(_format_target_label(target_info))
        revoked = int(res.get("revoked") or 0)
        feedback = (
            f"✅ 已清除 <b>{label}</b> 的 {revoked} 条有效警告"
            if revoked > 0
            else f"ℹ️ <b>{label}</b> 当前没有未过期的警告记录"
        )
        await self._finish_command_message(message, feedback, is_error=False)
        return HandlerResult.handled(
            self.card.id,
            "unwarned user",
            {"action_id": res.get("action_id"), "target_id": target_info["target_id"], "revoked": revoked},
        )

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
        input_sender = getattr(replied, "input_sender", None)
        if _is_input_peer(input_sender):
            target_info["input_peer"] = input_sender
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

        target_lookup = target_info.get("input_peer") or target_info.get("entity") or target_info.get("peer") or (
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
        *,
        trigger_external_reply: dict[str, Any] | None = None,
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

        def _build_record(
            msg_obj: Any,
            *,
            is_trigger: bool,
            source: str,
            external_reply: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            text = message_text(msg_obj)
            media_type, has_media = _detect_media_type(msg_obj)
            is_forward, forward_from = _extract_forward_info(msg_obj)
            links, raw_meta = _extract_links_and_meta(
                msg_obj,
                text,
                chat_id=chat_id,
                external_reply_override=external_reply,
            )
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
            existing_meta = existing.get("raw_meta")
            rec_meta = rec.get("raw_meta")
            if isinstance(existing_meta, dict) and isinstance(rec_meta, dict):
                if rec_meta.get("external_reply") and not existing_meta.get("external_reply"):
                    for k, v in rec_meta.items():
                        if k != "source" and k not in existing_meta:
                            existing_meta[k] = v
                    if rec.get("extracted_links") and not existing.get("extracted_links"):
                        existing["extracted_links"] = list(rec["extracted_links"])
                for k in (
                    "contact_phone",
                    "contact_name",
                    "contact_user_id",
                    "sticker_document_id",
                    "sticker_emoji",
                    "sticker_set_id",
                    "sticker_set_short_name",
                ):
                    if k in rec_meta and k not in existing_meta:
                        existing_meta[k] = rec_meta[k]

        if replied is not None:
            replied_ext = (
                trigger_external_reply
                if trigger_external_reply is not None
                else await self._enrich_external_reply_info(client, replied, chat_id)
            )
            _merge(_build_record(replied, is_trigger=True, source="trigger", external_reply=replied_ext))

        limit = max(1, int(self.config.capture_history_limit))
        if hasattr(client, "iter_messages"):
            target_lookup = target_info.get("input_peer") or target_info.get("entity") or target_info.get("peer") or (
                int(target_info["target_id"]) if _looks_like_int(target_info["target_id"]) else target_info["target_id"]
            )

            async def _fetch_live() -> None:
                async for msg in client.iter_messages(chat_peer, from_user=target_lookup, limit=limit):
                    msg_id = int(getattr(msg, "id", 0) or 0)
                    is_trig = replied_msg_id > 0 and msg_id == replied_msg_id
                    msg_ext: dict[str, Any] | None = None
                    if is_trig and trigger_external_reply is not None:
                        msg_ext = trigger_external_reply
                    elif _extract_external_reply_info(msg, current_chat_id=chat_id):
                        msg_ext = await self._enrich_external_reply_info(client, msg, chat_id)
                    _merge(
                        _build_record(
                            msg,
                            is_trigger=is_trig,
                            source="telegram_history",
                            external_reply=msg_ext,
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

    async def _lookup_participant_input_peer(
        self,
        client: Any,
        input_chat: Any,
        target_info: dict[str, Any] | None,
        *,
        include_kicked: bool = False,
    ) -> Any | None:
        """从超级群成员列表（或封禁名单）检索完整非 min 用户实体，解决无用户名且未缓存账号的实体缺失问题。"""
        if not target_info or target_info.get("target_kind") == "channel":
            return None
        target_id = str(target_info.get("target_id") or "").strip()
        if not _looks_like_int(target_id) or int(target_id) <= 0:
            return None
        if tl_types is None or not hasattr(client, "iter_participants"):
            return None

        filters: list[tuple[Any, int]] = []
        if include_kicked and hasattr(tl_types, "ChannelParticipantsKicked"):
            filters.append((tl_types.ChannelParticipantsKicked(""), 100))
        if hasattr(tl_types, "ChannelParticipantsSearch"):
            queries: list[str] = []
            for raw_q in (
                target_info.get("target_username"),
                target_info.get("target_first_name"),
                target_info.get("target_name"),
            ):
                q = str(raw_q or "").strip().lstrip("@")
                if q and q != target_id and q not in queries:
                    queries.append(q)
            for q in queries[:2]:
                filters.append((tl_types.ChannelParticipantsSearch(q), 50))
        if hasattr(tl_types, "ChannelParticipantsRecent"):
            filters.append((tl_types.ChannelParticipantsRecent(), 100))

        for part_filter, limit in filters:
            async def _scan(f: Any = part_filter, lim: int = limit) -> Any | None:
                async for participant in client.iter_participants(input_chat, filter=f, limit=lim):
                    if not _same_peer_id(getattr(participant, "id", ""), target_id):
                        continue
                    peer = _to_input_peer_from_entity(participant)
                    if peer is not None:
                        target_info["entity"] = participant
                        target_info["input_peer"] = peer
                        return peer
                    if hasattr(client, "get_input_entity"):
                        try:
                            resolved = await client.get_input_entity(participant)
                            target_info["entity"] = participant
                            target_info["input_peer"] = resolved
                            return resolved
                        except Exception:
                            pass
                return None

            try:
                found = await asyncio.wait_for(_scan(), timeout=5.0)
                if found is not None:
                    return found
            except Exception:
                continue
        return None

    async def _resolve_input_entities(
        self,
        client: Any,
        chat_peer: Any,
        target_peer: Any,
        *,
        target_info: dict[str, Any] | None = None,
        trigger_msg_id: int = 0,
        allow_participant_lookup: bool = True,
        reuse_cached_from_message: bool = True,
    ) -> tuple[Any, Any]:
        input_chat = chat_peer
        input_target = target_peer
        if not hasattr(client, "get_input_entity"):
            return input_chat, input_target

        try:
            input_chat = await client.get_input_entity(chat_peer)
        except Exception:
            input_chat = chat_peer

        cached_peer = target_info.get("input_peer") if target_info is not None else None
        if cached_peer is not None and _is_input_peer(cached_peer):
            if not _is_from_message_input_peer(cached_peer) or reuse_cached_from_message:
                return input_chat, cached_peer

        # 优先尝试常规缓存/实体解析；min=True 实体需按数字 ID 查内存缓存与 session
        target_id_str = str(
            (target_info.get("target_id") if target_info else "")
            or getattr(target_peer, "id", "")
            or (target_peer if isinstance(target_peer, (int, str)) else "")
        ).strip()
        target_username = str(target_info.get("target_username") or "").strip().lstrip("@") if target_info else ""
        is_channel_target = bool(
            (target_info and target_info.get("target_kind") == "channel")
            or _peer_is_channel(target_peer, target_info.get("entity") if target_info else None)
        )

        direct_candidates: list[Any] = []
        if getattr(target_peer, "min", False) and _looks_like_int(target_id_str):
            direct_candidates.append(int(target_id_str))
        else:
            direct_candidates.append(target_peer)
        if target_username:
            direct_candidates.append(f"@{target_username}")

        for cand in direct_candidates:
            try:
                resolved = await client.get_input_entity(cand)
                if resolved is not None:
                    if target_info is not None:
                        target_info["input_peer"] = resolved
                    return input_chat, resolved
            except Exception:
                continue

        # 若前面已为同一条消息解析过 FromMessage 引用，复用避免重复 RPC
        if cached_peer is not None and _is_from_message_input_peer(cached_peer):
            return input_chat, cached_peer

        input_chat_peer: Any = None
        if _is_input_peer(input_chat):
            input_chat_peer = input_chat
        elif (
            tl_types is not None
            and type(input_chat).__name__ == "InputChannel"
            and hasattr(tl_types, "InputPeerChannel")
        ):
            input_chat_peer = tl_types.InputPeerChannel(input_chat.channel_id, input_chat.access_hash)

        # 针对超级群 min=True 陌生账号，使用 MTProto *FromMessage 换取完整实体或直接构造输入引用
        msg_id = int(trigger_msg_id or 0)
        if msg_id > 0 and tl_types is not None and input_chat_peer is not None:
            if not is_channel_target and _looks_like_int(target_id_str) and int(target_id_str) > 0:
                uid = int(target_id_str)
                from_msg_peer = (
                    tl_types.InputPeerUserFromMessage(peer=input_chat_peer, msg_id=msg_id, user_id=uid)
                    if hasattr(tl_types, "InputPeerUserFromMessage")
                    else None
                )
                if tl_functions is not None and callable(client) and hasattr(tl_types, "InputUserFromMessage"):
                    try:
                        users_res = await client(
                            tl_functions.users.GetUsersRequest(
                                [tl_types.InputUserFromMessage(peer=input_chat_peer, msg_id=msg_id, user_id=uid)]
                            )
                        )
                        upgraded = _extract_non_min_input_peer_from_result(users_res, target_id_str, is_channel=False)
                        if upgraded is not None:
                            if target_info is not None:
                                target_info["input_peer"] = upgraded
                            return input_chat, upgraded
                    except Exception:
                        pass
                if (
                    from_msg_peer is not None
                    and tl_functions is not None
                    and callable(client)
                    and type(input_chat_peer).__name__ == "InputPeerChannel"
                    and hasattr(tl_functions.channels, "GetParticipantRequest")
                ):
                    try:
                        part_res = await client(
                            tl_functions.channels.GetParticipantRequest(
                                channel=input_chat,
                                participant=from_msg_peer,
                            )
                        )
                        upgraded = _extract_non_min_input_peer_from_result(part_res, target_id_str, is_channel=False)
                        if upgraded is not None:
                            if target_info is not None:
                                target_info["input_peer"] = upgraded
                            return input_chat, upgraded
                    except Exception:
                        pass
                if from_msg_peer is not None:
                    if target_info is not None:
                        target_info["input_peer"] = from_msg_peer
                    return input_chat, from_msg_peer
            elif is_channel_target:
                bare_cid = _extract_bare_channel_id(target_id_str)
                if bare_cid is not None:
                    from_msg_peer = (
                        tl_types.InputPeerChannelFromMessage(peer=input_chat_peer, msg_id=msg_id, channel_id=bare_cid)
                        if hasattr(tl_types, "InputPeerChannelFromMessage")
                        else None
                    )
                    if (
                        tl_functions is not None
                        and callable(client)
                        and hasattr(tl_types, "InputChannelFromMessage")
                        and hasattr(tl_functions.channels, "GetChannelsRequest")
                    ):
                        try:
                            ch_res = await client(
                                tl_functions.channels.GetChannelsRequest(
                                    [
                                        tl_types.InputChannelFromMessage(
                                            peer=input_chat_peer,
                                            msg_id=msg_id,
                                            channel_id=bare_cid,
                                        )
                                    ]
                                )
                            )
                            upgraded = _extract_non_min_input_peer_from_result(ch_res, target_id_str, is_channel=True)
                            if upgraded is not None:
                                if target_info is not None:
                                    target_info["input_peer"] = upgraded
                                return input_chat, upgraded
                        except Exception:
                            pass
                    if from_msg_peer is not None:
                        if target_info is not None:
                            target_info["input_peer"] = from_msg_peer
                        return input_chat, from_msg_peer

        # 无消息上下文（如入群事件）时，兜底从群成员列表检索完整实体
        if allow_participant_lookup and not is_channel_target:
            participant_peer = await self._lookup_participant_input_peer(client, input_chat, target_info)
            if participant_peer is not None:
                return input_chat, participant_peer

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
        target_info: dict[str, Any] | None = None,
        trigger_msg_id: int = 0,
    ) -> None:
        supergroup = _is_supergroup(chat, chat_id)
        input_chat, input_target = await self._resolve_input_entities(
            client,
            chat_peer,
            target_peer,
            target_info=target_info,
            trigger_msg_id=trigger_msg_id,
        )
        if supergroup:
            if tl_functions is not None and tl_types is not None and callable(client):
                rights = tl_types.ChatBannedRights(until_date=None, view_messages=True)
                try:
                    ban_res = await client(
                        tl_functions.channels.EditBannedRequest(
                            channel=input_chat,
                            participant=input_target,
                            banned_rights=rights,
                        )
                    )
                except Exception:
                    if _is_from_message_input_peer(input_target):
                        fallback_peer = await self._lookup_participant_input_peer(client, input_chat, target_info)
                        if fallback_peer is not None:
                            ban_res = await client(
                                tl_functions.channels.EditBannedRequest(
                                    channel=input_chat,
                                    participant=fallback_peer,
                                    banned_rights=rights,
                                )
                            )
                        else:
                            raise
                    else:
                        raise
                if target_info is not None:
                    upgraded = _extract_non_min_input_peer_from_result(
                        ban_res,
                        str(target_info.get("target_id") or ""),
                        is_channel=(target_info.get("target_kind") == "channel"),
                    )
                    if upgraded is not None:
                        target_info["input_peer"] = upgraded
                return
            if hasattr(client, "edit_permissions"):
                await client.edit_permissions(chat_peer, input_target if _is_input_peer(input_target) else target_peer, view_messages=False)
                return
            if hasattr(client, "kick_participant"):
                await client.kick_participant(chat_peer, input_target if _is_input_peer(input_target) else target_peer)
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
        target_info: dict[str, Any] | None = None,
        trigger_msg_id: int = 0,
    ) -> tuple[bool, str]:
        supergroup = _is_supergroup(chat, chat_id)
        deleted_all = False
        notes: list[str] = []

        # 超级群通过底层 MTProto 清空全部历史时，先执行 DeleteParticipantHistoryRequest 再删单条触发消息，
        # 避免 InputPeerUserFromMessage 引用的触发消息被提前删除导致清空历史失败。
        use_mtproto_delete_all = (
            self.config.delete_all_messages
            and supergroup
            and tl_functions is not None
            and callable(client)
        )
        if use_mtproto_delete_all:
            input_chat, input_target = await self._resolve_input_entities(
                client,
                chat_peer,
                target_peer,
                target_info=target_info,
                trigger_msg_id=trigger_msg_id,
                reuse_cached_from_message=False,
            )

            async def _run_delete_history(participant_peer: Any) -> None:
                for _ in range(_MAX_DELETE_HISTORY_ROUNDS):
                    res = await client(
                        tl_functions.channels.DeleteParticipantHistoryRequest(
                            channel=input_chat,
                            participant=participant_peer,
                        )
                    )
                    offset = int(getattr(res, "offset", 0) or 0)
                    if offset <= 0:
                        break

            try:
                await _run_delete_history(input_target)
                deleted_all = True
            except Exception as exc:
                retried = False
                if _is_from_message_input_peer(input_target):
                    fallback_peer = await self._lookup_participant_input_peer(
                        client,
                        input_chat,
                        target_info,
                        include_kicked=True,
                    )
                    if fallback_peer is not None:
                        try:
                            await _run_delete_history(fallback_peer)
                            deleted_all = True
                            retried = True
                        except Exception as retry_exc:
                            exc = retry_exc
                if not retried:
                    logger.warning("DeleteParticipantHistoryRequest failed: %s", exc)
                    notes.append(f"清空历史消息失败：{_humanize_telegram_error(exc)}")

            if album_ids and hasattr(client, "delete_messages"):
                try:
                    await client.delete_messages(chat_peer, album_ids, revoke=True)
                except TypeError:
                    await client.delete_messages(chat_peer, album_ids)
                except Exception as exc:
                    logger.debug("Deleting trigger message(s) returned warning: %s", exc)
            if not deleted_all and captured_ids and hasattr(client, "delete_messages"):
                extra_ids = [mid for mid in captured_ids if mid not in set(album_ids)]
                if extra_ids:
                    try:
                        await client.delete_messages(chat_peer, extra_ids, revoke=True)
                    except Exception:
                        pass
            return deleted_all, "；".join(notes)

        if album_ids and hasattr(client, "delete_messages"):
            try:
                await client.delete_messages(chat_peer, album_ids, revoke=True)
            except TypeError:
                await client.delete_messages(chat_peer, album_ids)
            except Exception as exc:
                logger.debug("Deleting trigger message(s) returned warning: %s", exc)

        if self.config.delete_all_messages:
            if supergroup:
                if hasattr(client, "delete_participant_history"):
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

        replied_msg_id = int(getattr(replied, "id", 0) or 0) if replied is not None else 0
        target_peer = target_info.get("entity") or target_info.get("peer") or (
            int(target_info["target_id"]) if _looks_like_int(target_info["target_id"]) else target_info["target_id"]
        )
        # 提前解析输入实体，兼容超级群 min=True 陌生账号
        await self._resolve_input_entities(
            client,
            chat_peer,
            target_peer,
            target_info=target_info,
            trigger_msg_id=replied_msg_id,
        )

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
        trigger_msg_id = replied_msg_id if replied is not None else (
            captured_msg_ids[0] if captured_msg_ids else 0
        )
        trigger_cap = next((item for item in captured_messages if item.get("is_trigger")), None)
        if trigger_cap is None and captured_messages:
            trigger_cap = captured_messages[0]
        base_trigger_text = message_text(replied) if replied is not None else (
            str(trigger_cap.get("text") or "") if isinstance(trigger_cap, dict) else ""
        )
        trigger_text = _format_trigger_preview(
            base_trigger_text,
            trigger_cap.get("raw_meta") if isinstance(trigger_cap, dict) else None,
        )

        reported_spam = False
        if self.config.report_spam and _is_supergroup(chat, chat_id) and captured_msg_ids:
            input_chat, input_target = await self._resolve_input_entities(
                client,
                chat_peer,
                target_peer,
                target_info=target_info,
                trigger_msg_id=trigger_msg_id,
            )
            reported_spam = await self._execute_report_spam(client, input_chat, input_target, captured_msg_ids)

        try:
            await self._execute_ban(
                client,
                chat_peer,
                chat,
                chat_id,
                target_peer,
                revoke_basic_history=self.config.delete_all_messages,
                target_info=target_info,
                trigger_msg_id=trigger_msg_id,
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
            target_info=target_info,
            trigger_msg_id=trigger_msg_id,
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
                "detector": "manual",
            },
            captured_messages,
        )
        self._invalidate_fingerprint_cache()
        self._schedule_local_retrain()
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

        revoked_warnings = self.store.revoke_target_warnings(
            chat_id_str,
            target_id,
            revoked_at=_now_str(),
            revoked_reason=reason or "解封同步清零警告",
        )
        unkick_detail = "已移出群黑名单（可重新通过链接或邀请入群）"
        if revoked_warnings > 0:
            unkick_detail += f"，并同步清除 {revoked_warnings} 条警告"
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
                "detail": unkick_detail,
            }
        )
        self._invalidate_fingerprint_cache()
        self._schedule_local_retrain()
        self._sync_card_state()
        logger.info("Group moderation unkick succeeded: action_id=%s chat_id=%s target_id=%s", action_id, chat_id_str, target_id)
        return {"ok": True, "action_id": action_id, "target": target_info}
