from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

_MAX_RUNTIME_INCIDENTS = 50
_DETAIL_LIMIT = 220
_NORMALIZE_NUM_RE = re.compile(r"\b\d{3,}\b")
_NORMALIZE_HEX_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_NORMALIZE_SPACE_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_CAUSED_BY_RE = re.compile(r"\s*\(caused by [^)]+\)", re.I)

# module_id -> (view_id, display_name, icon_key)
MODULE_TARGETS: dict[str, tuple[str, str, str]] = {
    "red_packet": ("moduleRedPacket", "自动抢红包", "red_packet"),
    "send_red_packet": ("moduleSendRedPacket", "发红包", "send_red_packet"),
    "chat_games": ("moduleChatGames", "聊天小游戏", "chat_games"),
    "ai_reply": ("moduleAiReply", "AI 自动回复", "ai_reply"),
    "chat_summary": ("moduleChatSummary", "群聊分析", "chat_summary"),
    "user_profile": ("moduleUserProfile", "群友画像", "user_profile"),
    "ai_image": ("moduleAiImage", "AI 生图", "ai_image"),
    "ai_decrypt": ("moduleAiDecrypt", "AI 解密", "ai_decrypt"),
    "gif": ("moduleGif", "GIF动图", "gif"),
    "word_cloud": ("moduleWordCloud", "词云", "word_cloud"),
    "quote": ("moduleQuote", "语录贴纸", "quote"),
    "checkin": ("moduleCheckin", "自动签到", "checkin"),
    "auto_forward": ("moduleAutoForward", "自动转发", "auto_forward"),
    "group_moderation": ("moduleGroupModeration", "群组管理", "group_moderation"),
    "chat_history_query": ("moduleChatHistoryQuery", "聊天历史", "chat_history_query"),
    "magnet_import": ("moduleMagnetImport", "磁力数据导入", "magnet_import"),
    "rex_widget_sync": ("moduleRexWidgetSync", "Rex 模块同步", "rex_widget_sync"),
    "nono_avatar_sync": ("moduleNonoAvatarSync", "NONO 头像同步", "nono_avatar_sync"),
}

_AI_MODULES: frozenset[str] = frozenset({"ai_reply", "chat_summary", "user_profile", "ai_decrypt", "ai_image"})

# Sub-module logger suffixes that map to a parent module id
_LOGGER_MODULE_ALIASES: dict[str, str] = {
    "magnet_channel": "magnet_import",
    "magnet_channel_export": "magnet_import",
    "magnet_avdb": "magnet_import",
    "user_profile_analytics": "user_profile",
}

# Loggers whose failures are already surfaced deterministically by live health checks or explicit app hooks
_LIVE_COVERED_LOGGERS: frozenset[str] = frozenset(
    {
        "telegram_bot.app",
        "telegram_bot.telegram.client",
        "telegram_bot.jobs.chat_history_backfill",
        "telegram_bot.modules.magnet_import",
        "telegram_bot.modules.magnet_channel",
        "telegram_bot.modules.magnet_channel_export",
        "telegram_bot.modules.magnet_avdb",
        "telegram_bot.modules.rex_widget_sync",
        "telegram_bot.modules.nono_avatar_sync",
        "telegram_bot.modules.checkin",
        "telegram_bot.admin.server",
    }
)


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _clean_detail(value: Any, limit: int = _DETAIL_LIMIT) -> str:
    text = _NORMALIZE_SPACE_RE.sub(" ", str(value or "").strip())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _fingerprint(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def _normalize_signature(text: str) -> str:
    normalized = _NORMALIZE_HEX_RE.sub("<hex>", str(text or "").strip().lower())
    normalized = _NORMALIZE_NUM_RE.sub("<n>", normalized)
    normalized = _NORMALIZE_SPACE_RE.sub(" ", normalized)
    return normalized[:180]


def _severity_rank(severity: str) -> int:
    return 0 if severity == "error" else 1


def _looks_like_raw_log(text: str) -> bool:
    if not text:
        return True
    lowered = text.lower()
    if any(
        token in lowered
        for token in (
            "traceback",
            "caused by",
            "errno",
            "httperror",
            "urlerror",
            "exception",
            "status_code=",
            "latency_ms=",
            "chat_id=",
            "message_id=",
            "error_type=",
            "template=",
            "sender_id=",
            "http 4",
            "http 5",
        )
    ):
        return True
    cjk_count = len(_CJK_RE.findall(text))
    ascii_count = len(_ASCII_LETTER_RE.findall(text))
    if cjk_count == 0 and ascii_count > 0:
        return True
    return ascii_count > max(cjk_count * 2, 18)


def _humanize_error(raw: Any, *, fallback: str, subject: str = "") -> str:
    text = _CAUSED_BY_RE.sub("", _clean_detail(raw, limit=400)).strip()
    lowered = text.lower()

    if any(k in lowered for k in ("channelprivateerror", "channel specified is private", "lack permission to access", "banned from it")):
        return f"{subject}无访问权限，或账号已退出/被移出该群组".strip()
    if any(k in lowered for k in ("authkeyunregistered", "sessionrevoked", "sessionexpired", "user_deactivated", "session password needed")):
        return "Telegram 登录会话已失效，需要重新扫码登录"
    if any(k in lowered for k in ("peeridinvalid", "chatwriteforbidden", "userbannedinchannel", "chatadminrequired", "channel_private", "write forbidden")):
        return f"{subject}目标群组或用户不可达，或当前账号缺少发言权限".strip()
    if any(k in lowered for k in ("floodwait", "flood wait", "too many requests", "rate limit", "http 429", "429 ")):
        return f"{subject}触发接口频率限制，请稍后重试或降低请求频率".strip()
    if any(k in lowered for k in ("insufficient_quota", "quota exceeded", "insufficient balance", "billing", "http 402", "余额不足", "配额")):
        return f"{subject}账户额度或余额不足，请检查服务配额".strip()
    if any(
        k in lowered
        for k in (
            "unauthorized",
            "invalid_api_key",
            "invalid api key",
            "incorrect api key",
            "authentication failed",
            "invalid credentials",
            "http 401",
            "401 ",
            "未登录",
            "密码错误",
        )
    ):
        return f"{subject}认证失败，请检查密钥或登录账号密码".strip()
    if any(k in lowered for k in ("forbidden", "http 403", "403 ")):
        return f"{subject}请求被拒绝，当前账号或密钥缺少权限".strip()
    if any(k in lowered for k in ("not found", "model_not_found", "http 404", "404 ")):
        return f"{subject}接口地址或目标模型不存在，请核对配置".strip()
    if any(k in lowered for k in ("bad gateway", "service unavailable", "gateway timeout", "internal server error", "http 500", "http 502", "http 503", "http 504", "502 ", "503 ", "504 ")):
        return f"{subject}上游服务返回异常或暂时不可用，请稍后重试".strip()
    if any(k in lowered for k in ("socks", "proxyerror", "proxy ", "代理连接", "代理失败")):
        return "网络代理连接异常，请检查代理地址、端口或认证配置"
    if any(k in lowered for k in ("timed out", "timeout", "read timed out", "超时")):
        return f"{subject}请求超时，目标服务响应过慢或网络不稳定".strip()
    if any(
        k in lowered
        for k in (
            "connection refused",
            "connectionerror",
            "connecterror",
            "connection reset",
            "failed to establish",
            "cannot connect",
            "name or service not known",
            "temporary failure in name resolution",
            "getaddrinfo",
            "network is unreachable",
            "remote disconnected",
            "sslerror",
            "certificate verify failed",
        )
    ):
        return f"{subject}网络连接失败，无法访问目标服务".strip()
    if any(k in lowered for k in ("ffmpeg", "ffprobe", "video to gif", "gif conversion")):
        return "视频或动图转码失败，源文件可能不受支持或已损坏"
    if any(k in lowered for k in ("font", "truetype", "pil.")):
        return "图片生成所需字体或绘图资源异常，无法完成渲染"
    if any(k in lowered for k in ("sqlite", "database is locked", "disk i/o")):
        return "本地聊天数据库读写异常，请检查存储空间与磁盘状态"
    if any(k in lowered for k in ("no space left", "permission denied", "permissionerror")):
        return "运行目录磁盘空间不足或缺少写入权限"
    if any(k in lowered for k in ("jsondecode", "expecting value", "returned empty", "空响应", "empty answer")):
        return f"{subject}上游返回结果为空或格式异常".strip()
    if any(k in lowered for k in ("no image input", "media download", "media conversion")):
        return f"{subject}媒体附件读取或下载失败".strip()
    if any(k in lowered for k in ("no red packet id", "no passphrase", "target button was missing", "no stable id")):
        return "命中红包规则但未能完整解析口令或按钮，请核对模板规则"

    if not _looks_like_raw_log(text):
        return _clean_detail(text)
    return _clean_detail(fallback)


def _is_ai_service_config_error(raw: Any) -> bool:
    lowered = str(raw or "").lower()
    return any(
        k in lowered
        for k in (
            "unauthorized",
            "invalid_api_key",
            "invalid api key",
            "incorrect api key",
            "authentication",
            "http 401",
            "401 ",
            "http 402",
            "insufficient_quota",
            "quota",
            "model_not_found",
            "http 404",
            "404 ",
            "configuration error",
            "未配置",
            "缺少",
        )
    )


def _is_proxy_related_error(raw: Any) -> bool:
    lowered = str(raw or "").lower()
    return any(k in lowered for k in ("代理", "proxy", "socks"))


def _default_module_error_copy(module_id: str, source_name: str) -> str:
    return {
        "red_packet": "自动抢红包执行失败，可能是口令解析或发送受限",
        "send_red_packet": "发红包结算或回复消息失败，请留意群聊状态",
        "chat_games": "聊天小游戏结算或发送消息失败",
        "ai_reply": "AI 自动回复请求失败，上游模型暂时无法响应",
        "chat_summary": "群聊分析失败，聊天记录读取或模型调用异常",
        "user_profile": "群友画像分析失败，模型调用或样本处理异常",
        "ai_image": "AI 生图请求失败，生图接口暂时不可用或参数受限",
        "ai_decrypt": "AI 解密答题失败，识图或模型请求异常",
        "gif": "GIF 动图转换失败，请检查源视频格式与转码状态",
        "word_cloud": "词云图片生成失败，统计或绘图过程异常",
        "quote": "语录贴纸生成或保存失败，上游接口可能暂时不可用",
        "checkin": "自动签到消息发送失败，目标群组或账号可能不可达",
        "auto_forward": "消息自动转发失败，可能缺少目标会话转发权限",
        "group_moderation": "群组管理封禁或解封执行失败，请检查群管理员权限",
        "chat_history_query": "聊天历史统计或防撤回查询失败，请检查本地归档与群聊访问状态",
        "magnet_import": "磁力数据导入执行失败，请检查服务连接或文件格式",
        "rex_widget_sync": "Rex 模块同步失败，请检查 Hub 连接与频道权限",
        "nono_avatar_sync": "NONO 头像同步失败，请检查站点连接与登录状态",
    }.get(module_id, f"{source_name}运行出现异常")


@dataclass
class _RuntimeIncident:
    id: str
    source_id: str
    source_name: str
    icon: str
    severity: str
    title: str
    detail: str
    target_view: str
    target_section: str
    target_label: str
    count: int
    read: bool
    created_at: str
    updated_at: str
    updated_mono: float
    signature: str
    last_origin: str = "direct"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": "runtime",
            "severity": self.severity,
            "source_id": self.source_id,
            "source_name": self.source_name,
            "icon": self.icon,
            "title": self.title,
            "detail": self.detail,
            "target_view": self.target_view,
            "target_section": self.target_section,
            "target_label": self.target_label,
            "count": self.count,
            "read": self.read,
            "dismissible": True,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class NotificationLogHandler(logging.Handler):
    """Captures ERROR/CRITICAL logs from feature modules and core jobs into NotificationCenter."""

    def __init__(self, center: "NotificationCenter") -> None:
        super().__init__(level=logging.ERROR)
        self._center = center

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.levelno < logging.ERROR:
                return
            name = str(record.name or "")
            if not name.startswith("telegram_bot.") or name == __name__:
                return
            if name in _LIVE_COVERED_LOGGERS:
                return
            message = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                exc_text = str(record.exc_info[1]).strip()
                if exc_text and exc_text not in message:
                    message = f"{message}：{exc_text}"
            if not message:
                return
            self._center.ingest_error_log(name, message)
        except Exception:
            return


class NotificationCenter:
    """Aggregates live health diagnostics and deduplicated runtime error incidents."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._runtime_incidents: dict[str, _RuntimeIncident] = {}
        self._live_read_fingerprints: dict[str, str] = {}
        self._live_dismissed_fingerprints: dict[str, str] = {}
        self._live_first_seen: dict[str, str] = {}
        self.log_handler = NotificationLogHandler(self)

    def attach_log_handler(self, root_logger: logging.Logger | None = None) -> None:
        target = root_logger or logging.getLogger()
        if self.log_handler not in target.handlers:
            target.addHandler(self.log_handler)

    def record_module_error(
        self,
        module_id: str,
        detail: str,
        *,
        title: str | None = None,
        severity: str = "error",
        origin: str = "direct",
    ) -> dict[str, Any] | None:
        meta = MODULE_TARGETS.get(module_id)
        if meta is None:
            return self.record_system_error(
                source_id=module_id or "system",
                source_name=module_id or "系统运行",
                icon="logs",
                title=title or "功能执行异常",
                detail=_humanize_error(detail, fallback="功能执行出现异常，请稍后重试"),
                target_view="",
                target_label="",
                severity=severity,
                origin=origin,
            )
        view_id, default_name, icon = meta
        module = self.app.modules.get(module_id) if getattr(self.app, "modules", None) else None
        source_name = getattr(getattr(module, "card", None), "name", "") or default_name
        friendly = _humanize_error(
            detail,
            fallback=_default_module_error_copy(module_id, source_name),
        )

        # 仅当用户跳转后有非常明确的可操作项时才提供跳转，否则只做中文问题提示
        target_view = ""
        target_label = ""
        if module_id in _AI_MODULES and _is_ai_service_config_error(detail):
            target_view = "aiServices"
            target_label = "前往检查 AI 服务"
        elif module_id == "red_packet" and any(
            k in str(detail or "").lower()
            for k in ("no red packet id", "no passphrase", "target button was missing", "no stable id")
        ):
            target_view = view_id
            target_label = "前往核对红包模板"

        return self.record_system_error(
            source_id=module_id,
            source_name=source_name,
            icon=icon,
            title=title or f"{source_name}执行失败",
            detail=friendly,
            target_view=target_view,
            target_label=target_label,
            severity=severity,
            origin=origin,
        )

    def record_system_error(
        self,
        *,
        source_id: str,
        source_name: str,
        icon: str,
        title: str,
        detail: str,
        target_view: str = "",
        target_section: str = "",
        target_label: str = "",
        severity: str = "error",
        origin: str = "direct",
    ) -> dict[str, Any] | None:
        cleaned_detail = _clean_detail(detail)
        if not cleaned_detail:
            return None
        sev = "warning" if severity == "warning" else "error"
        sig = _normalize_signature(cleaned_detail)
        now_str = _now_str()
        now_mono = time.monotonic()

        with self._lock:
            existing = self._find_matching_incident_locked(source_id, sig, cleaned_detail, now_mono)
            if existing is not None:
                # 仅当 logger.exception 与 HandlerResult.failed 在 1.5s 内先后上报同一事件时视为回声不重复计数
                is_same_event_echo = (
                    existing.last_origin != origin
                    and (now_mono - existing.updated_mono) < 1.5
                    and (cleaned_detail in existing.detail or existing.detail in cleaned_detail)
                )
                if not is_same_event_echo:
                    existing.count += 1
                if len(cleaned_detail) > len(existing.detail) or not is_same_event_echo:
                    existing.detail = cleaned_detail
                if title and not is_same_event_echo:
                    existing.title = title
                if target_view and not existing.target_view:
                    existing.target_view = target_view
                    existing.target_section = target_section
                    existing.target_label = target_label
                if sev == "error":
                    existing.severity = "error"
                existing.read = False
                existing.updated_at = now_str
                existing.updated_mono = now_mono
                existing.last_origin = origin
                return existing.to_dict()

            incident_id = f"runtime:{source_id}:{_fingerprint(f'{source_id}|{sig}')}"
            incident = _RuntimeIncident(
                id=incident_id,
                source_id=source_id,
                source_name=source_name,
                icon=icon,
                severity=sev,
                title=title or f"{source_name}异常",
                detail=cleaned_detail,
                target_view=target_view,
                target_section=target_section,
                target_label=target_label if target_view else "",
                count=1,
                read=False,
                created_at=now_str,
                updated_at=now_str,
                updated_mono=now_mono,
                signature=sig,
                last_origin=origin,
            )
            self._runtime_incidents[incident_id] = incident
            self._prune_runtime_locked()
            return incident.to_dict()

    def _find_matching_incident_locked(
        self,
        source_id: str,
        signature: str,
        detail: str,
        now_mono: float,
    ) -> _RuntimeIncident | None:
        direct_id = f"runtime:{source_id}:{_fingerprint(f'{source_id}|{signature}')}"
        direct = self._runtime_incidents.get(direct_id)
        if direct is not None:
            return direct
        lowered = detail.lower()
        for item in self._runtime_incidents.values():
            if item.source_id != source_id:
                continue
            if (now_mono - item.updated_mono) < 1.5:
                existing_lower = item.detail.lower()
                if lowered in existing_lower or existing_lower in lowered:
                    return item
        return None

    def _prune_runtime_locked(self) -> None:
        if len(self._runtime_incidents) <= _MAX_RUNTIME_INCIDENTS:
            return
        ordered = sorted(
            self._runtime_incidents.values(),
            key=lambda item: (not item.read, item.updated_mono),
        )
        excess = len(self._runtime_incidents) - _MAX_RUNTIME_INCIDENTS
        for item in ordered[:excess]:
            self._runtime_incidents.pop(item.id, None)

    def ingest_error_log(self, logger_name: str, message: str) -> None:
        if logger_name.startswith("telegram_bot.modules."):
            suffix = logger_name.split(".", 2)[-1].split(".")[0]
            module_id = _LOGGER_MODULE_ALIASES.get(suffix, suffix)
            if module_id in MODULE_TARGETS:
                module = self.app.modules.get(module_id) if getattr(self.app, "modules", None) else None
                if module is not None and not getattr(module.card, "enabled", False):
                    return
                self.record_module_error(module_id, message, origin="log")
                return

        if logger_name.startswith("telegram_bot.persistence."):
            self.record_system_error(
                source_id="chat_history",
                source_name="群聊历史存储",
                icon="settings",
                title="群聊消息归档异常",
                detail=_humanize_error(message, fallback="本地群聊数据库写入失败，请检查磁盘空间与权限"),
                origin="log",
            )

    def mark_read(self, *, notification_id: str | None = None, mark_all: bool = False) -> dict[str, Any]:
        live_items = self._collect_live_items()
        with self._lock:
            if mark_all:
                for item, fp in live_items:
                    self._live_read_fingerprints[item["id"]] = fp
                for incident in self._runtime_incidents.values():
                    incident.read = True
            elif notification_id:
                target_id = str(notification_id).strip()
                if target_id in self._runtime_incidents:
                    self._runtime_incidents[target_id].read = True
                else:
                    for item, fp in live_items:
                        if item["id"] == target_id:
                            self._live_read_fingerprints[target_id] = fp
                            break
        return self.snapshot()

    def dismiss(self, notification_id: str) -> dict[str, Any]:
        target_id = str(notification_id or "").strip()
        if not target_id:
            return self.snapshot()
        live_items = self._collect_live_items()
        with self._lock:
            if target_id in self._runtime_incidents:
                self._runtime_incidents.pop(target_id, None)
            else:
                for item, fp in live_items:
                    if item["id"] == target_id:
                        self._live_dismissed_fingerprints[target_id] = fp
                        self._live_read_fingerprints[target_id] = fp
                        break
        return self.snapshot()

    def clear_all(self) -> dict[str, Any]:
        live_items = self._collect_live_items()
        with self._lock:
            self._runtime_incidents.clear()
            for item, fp in live_items:
                self._live_dismissed_fingerprints[item["id"]] = fp
                self._live_read_fingerprints[item["id"]] = fp
        return self.snapshot()

    def clear_runtime(self) -> dict[str, Any]:
        return self.clear_all()

    def snapshot(self) -> dict[str, Any]:
        live_pairs = self._collect_live_items()
        now_str = _now_str()
        with self._lock:
            active_live_ids = {item["id"] for item, _ in live_pairs}
            for stale_id in list(self._live_read_fingerprints):
                if stale_id not in active_live_ids:
                    self._live_read_fingerprints.pop(stale_id, None)
            for stale_id in list(self._live_dismissed_fingerprints):
                if stale_id not in active_live_ids:
                    self._live_dismissed_fingerprints.pop(stale_id, None)
            for stale_id in list(self._live_first_seen):
                if stale_id not in active_live_ids:
                    self._live_first_seen.pop(stale_id, None)

            live_out: list[dict[str, Any]] = []
            for item, fp in live_pairs:
                nid = item["id"]
                if self._live_dismissed_fingerprints.get(nid) == fp:
                    continue
                first_seen = self._live_first_seen.setdefault(nid, item.get("updated_at") or now_str)
                item["created_at"] = item.get("created_at") or first_seen
                item["updated_at"] = item.get("updated_at") or first_seen
                item["read"] = self._live_read_fingerprints.get(nid) == fp
                live_out.append(item)

            runtime_out = [
                inc.to_dict()
                for inc in sorted(
                    self._runtime_incidents.values(),
                    key=lambda inc: (inc.read, _severity_rank(inc.severity), -inc.updated_mono),
                )
            ]

        live_out.sort(key=lambda item: (item["read"], _severity_rank(item["severity"]), item["id"]))
        items = live_out + runtime_out

        unread_count = sum(1 for item in items if not item["read"])
        unread_error_count = sum(1 for item in items if not item["read"] and item["severity"] == "error")
        unread_warning_count = sum(1 for item in items if not item["read"] and item["severity"] == "warning")
        error_count = sum(1 for item in items if item["severity"] == "error")
        warning_count = sum(1 for item in items if item["severity"] == "warning")
        return {
            "total_count": len(items),
            "unread_count": unread_count,
            "unread_error_count": unread_error_count,
            "unread_warning_count": unread_warning_count,
            "error_count": error_count,
            "warning_count": warning_count,
            "live_count": len(live_out),
            "runtime_count": len(runtime_out),
            "items": items,
        }

    # ---- Live Diagnostics ----

    def _collect_live_items(self) -> list[tuple[dict[str, Any], str]]:
        items: list[tuple[dict[str, Any], str]] = []
        app = self.app

        def add_live(
            *,
            nid: str,
            severity: str,
            source_id: str,
            source_name: str,
            icon: str,
            title: str,
            detail: str,
            target_view: str = "",
            target_section: str = "",
            target_label: str = "",
            at: str = "",
        ) -> None:
            cleaned = _clean_detail(detail)
            ts = str(at or "").strip()
            fp = _fingerprint(f"{severity}|{title}|{cleaned}|{ts}")
            items.append(
                (
                    {
                        "id": nid,
                        "kind": "live",
                        "severity": "warning" if severity == "warning" else "error",
                        "source_id": source_id,
                        "source_name": source_name,
                        "icon": icon,
                        "title": title,
                        "detail": cleaned,
                        "target_view": target_view,
                        "target_section": target_section,
                        "target_label": target_label if target_view else "",
                        "count": 1,
                        "read": False,
                        "dismissible": True,
                        "created_at": ts,
                        "updated_at": ts,
                    },
                    fp,
                )
            )

        service_state = str(getattr(app, "service_state", "") or "")
        if service_state == "stopped":
            add_live(
                nid="live:service:stopped",
                severity="error",
                source_id="service",
                source_name="核心服务",
                icon="power",
                title="核心服务已停止",
                detail="Telegram 监听与全部功能模块当前已暂停运行。",
                target_view="dashboard",
                target_section="serviceMenu",
                target_label="前往启动服务",
            )

        # Telegram gateway health
        telegram = getattr(app, "telegram", None)
        if telegram is not None and hasattr(telegram, "status") and service_state != "starting":
            tg = telegram.status() or {}
            tg_enabled = bool(tg.get("enabled", False))
            tg_connected = bool(tg.get("connected", False))
            auth_state = str(tg.get("auth_state") or "")
            last_error = str(tg.get("last_error") or "").strip()
            proxy_enabled = bool(getattr(getattr(app, "config", None), "proxy", None) and app.config.proxy.enabled)

            if last_error:
                mentions_proxy = _is_proxy_related_error(last_error) and proxy_enabled
                if auth_state == "needs_login":
                    title = "Telegram 账号待扫码登录"
                    severity = "warning"
                    detail = "当前尚未登录 Telegram 账号，需要扫码完成授权。"
                    target_label = "前往扫码登录"
                elif auth_state == "unconfigured":
                    title = "Telegram API 凭据未配置"
                    severity = "warning"
                    detail = "尚未填写 api_id 或 api_hash，无法连接 Telegram。"
                    target_label = "前往配置凭据"
                elif mentions_proxy:
                    title = "Telegram 代理连接异常"
                    severity = "error"
                    detail = _humanize_error(last_error, fallback="网络代理连接失败，请检查代理地址与连通性")
                    target_label = "前往检查代理"
                else:
                    title = "Telegram 连接异常"
                    severity = "error"
                    detail = _humanize_error(last_error, fallback="连接 Telegram 失败，请检查网络或代理设置后重试")
                    target_label = "前往重连账号"
                add_live(
                    nid=f"live:telegram:{auth_state or 'error'}",
                    severity=severity,
                    source_id="proxy" if mentions_proxy else "telegram",
                    source_name="网络代理" if mentions_proxy else "Telegram 网关",
                    icon="proxy" if mentions_proxy else "telegram",
                    title=title,
                    detail=detail,
                    target_view="settings",
                    target_section="settingsProxyCard" if mentions_proxy else "settingsTelegramAccountCard",
                    target_label=target_label,
                )
            elif tg_enabled and not tg_connected and service_state != "stopped":
                if auth_state == "needs_login":
                    add_live(
                        nid="live:telegram:needs_login",
                        severity="warning",
                        source_id="telegram",
                        source_name="Telegram 网关",
                        icon="telegram",
                        title="Telegram 账号待扫码登录",
                        detail="当前尚未完成账号登录，扫码授权后即可自动上线。",
                        target_view="settings",
                        target_section="settingsTelegramAccountCard",
                        target_label="前往扫码登录",
                    )
                elif auth_state == "unconfigured":
                    add_live(
                        nid="live:telegram:unconfigured",
                        severity="warning",
                        source_id="telegram",
                        source_name="Telegram 网关",
                        icon="telegram",
                        title="Telegram API 凭据未配置",
                        detail="已启用 Telegram 但缺少 api_id 或 api_hash。",
                        target_view="settings",
                        target_section="settingsTelegramAccountCard",
                        target_label="前往配置凭据",
                    )
                else:
                    add_live(
                        nid="live:telegram:disconnected",
                        severity="error",
                        source_id="telegram",
                        source_name="Telegram 网关",
                        icon="telegram",
                        title="Telegram 网关未连接",
                        detail="Telegram 已启用但当前处于离线状态，请检查网络或尝试重连。",
                        target_view="settings",
                        target_section="settingsTelegramAccountCard",
                        target_label="前往重连账号",
                    )

        # Chat history backfill (纯中文提示，不跳转以免跳进群组列表不知所措)
        backfill = getattr(app, "chat_history_backfill", None)
        if backfill is not None and hasattr(backfill, "status"):
            bf = backfill.status() or {}
            bf_error = str(bf.get("last_error") or "").strip()
            if bf_error:
                bf_chat_id = str(bf.get("last_error_chat_id") or "").strip()
                chat_label = self._resolve_monitored_chat_label(bf_chat_id)
                subject = f"群组「{chat_label}」" if chat_label else "部分监听群组"
                add_live(
                    nid="live:chat_history:backfill_error",
                    severity="error",
                    source_id="chat_history",
                    source_name="历史消息回填",
                    icon="settings",
                    title="群聊历史回填失败",
                    detail=_humanize_error(
                        bf_error,
                        fallback=f"{subject}历史消息拉取失败，请检查群组访问权限或稍后再试",
                        subject=subject,
                    ),
                )

        # AI provider configuration checks for enabled AI modules
        modules_registry = getattr(app, "modules", None)
        config = getattr(app, "config", None)
        if modules_registry is not None and config is not None:
            reply_users = [
                mod.card.name
                for mid in ("ai_reply", "chat_summary", "user_profile", "ai_decrypt")
                if (mod := modules_registry.get(mid)) is not None and bool(mod.card.enabled)
            ]
            if reply_users and getattr(config, "ai", None) is not None:
                rp = config.ai.reply_provider
                missing = _missing_provider_fields(rp)
                if missing:
                    add_live(
                        nid="live:ai_services:reply_incomplete",
                        severity="warning",
                        source_id="ai_services",
                        source_name="AI 服务配置",
                        icon="aiServices",
                        title="AI 回复服务配置不完整",
                        detail=f"已启用「{'、'.join(reply_users)}」，但 AI 回复服务缺少：{'、'.join(missing)}。",
                        target_view="aiServices",
                        target_label="前往补全 AI 配置",
                    )

            img_mod = modules_registry.get("ai_image")
            if img_mod is not None and bool(img_mod.card.enabled) and getattr(config, "ai", None) is not None:
                ip = config.ai.image_provider
                missing = _missing_provider_fields(ip)
                if missing:
                    add_live(
                        nid="live:ai_services:image_incomplete",
                        severity="warning",
                        source_id="ai_services",
                        source_name="AI 服务配置",
                        icon="aiServices",
                        title="AI 生图服务配置不完整",
                        detail=f"已启用「{img_mod.card.name}」，但 AI 生图服务缺少：{'、'.join(missing)}。",
                        target_view="aiServices",
                        target_label="前往补全 AI 配置",
                    )

            # Per-module diagnostics (enabled modules only)
            for module in modules_registry.all():
                card = module.card
                if not card.enabled:
                    continue
                mid = card.id
                view_id, default_name, icon = MODULE_TARGETS.get(mid, ("modules", card.name, "modules"))
                name = card.name or default_name
                metrics = card.metrics if isinstance(card.metrics, dict) else {}
                cfg_dict = card.config if isinstance(card.config, dict) else {}

                if str(card.status or "").lower() in {"error", "failed"}:
                    add_live(
                        nid=f"live:{mid}:card_status",
                        severity="error",
                        source_id=mid,
                        source_name=name,
                        icon=icon,
                        title=f"{name}运行状态异常",
                        detail=f"{name}当前处于异常状态，建议检查模块配置或重启服务。",
                        target_view=view_id,
                        target_label=f"前往检查{name}",
                    )

                if mid == "magnet_import":
                    self._check_magnet_import(module, name, icon, view_id, metrics, add_live)
                elif mid == "rex_widget_sync":
                    self._check_rex_widget_sync(module, name, icon, view_id, metrics, add_live)
                elif mid == "nono_avatar_sync":
                    self._check_nono_avatar_sync(module, name, icon, view_id, cfg_dict, metrics, add_live)
                elif mid == "checkin":
                    self._check_checkin(module, name, icon, view_id, metrics, add_live)
                elif mid == "quote":
                    mod_cfg = getattr(module, "config", None)
                    api_url = str(getattr(mod_cfg, "api_url", cfg_dict.get("api_url", "")) or "").strip()
                    if not api_url:
                        add_live(
                            nid="live:quote:missing_api_url",
                            severity="warning",
                            source_id=mid,
                            source_name=name,
                            icon=icon,
                            title="语录贴纸接口未配置",
                            detail="已启用语录贴纸模块，但尚未填写语录生成接口地址。",
                            target_view=view_id,
                            target_label="前往补全配置",
                        )

        return items

    def _resolve_monitored_chat_label(self, chat_id: str) -> str:
        cleaned = str(chat_id or "").strip()
        if not cleaned:
            return ""
        meta = getattr(getattr(getattr(self.app, "config", None), "telegram", None), "monitored_group_meta", None)
        if isinstance(meta, dict):
            entry = meta.get(cleaned)
            if isinstance(entry, dict):
                title = str(entry.get("title") or entry.get("name") or "").strip()
                if title:
                    return title
        return cleaned

    def _check_magnet_import(
        self,
        module: Any,
        name: str,
        icon: str,
        view_id: str,
        metrics: dict[str, Any],
        add_live: Any,
    ) -> None:
        cfg = getattr(module, "config", None)
        if cfg is not None:
            missing = []
            if not str(getattr(cfg, "api_base_url", "") or "").strip():
                missing.append("接口地址")
            if not str(getattr(cfg, "api_username", "") or "").strip():
                missing.append("登录用户名")
            if not str(getattr(cfg, "api_password", "") or "").strip():
                missing.append("登录密码")
            if missing:
                add_live(
                    nid="live:magnet_import:config_incomplete",
                    severity="warning",
                    source_id="magnet_import",
                    source_name=name,
                    icon=icon,
                    title="磁力数据导入缺少连接配置",
                    detail=f"MagnetBoard 缺少：{'、'.join(missing)}，自动与手动导入将无法执行。",
                    target_view=view_id,
                    target_label="前往补全配置",
                )

        last = metrics.get("last") if isinstance(metrics.get("last"), dict) else {}
        if str(last.get("status") or "") == "failed":
            file_part = f"文件「{last.get('file')}」" if last.get("file") else "最近一次 CSV 文件"
            add_live(
                nid="live:magnet_import:csv_failed",
                severity="error",
                source_id="magnet_import",
                source_name=name,
                icon=icon,
                title="磁力 CSV 导入失败",
                detail=_humanize_error(
                    last.get("detail"),
                    fallback=f"{file_part}导入失败，请检查文件格式或服务连接",
                    subject=f"{file_part}：",
                ),
                target_view=view_id,
                target_label="前往查看导入记录",
                at=str(last.get("at") or ""),
            )

        channel = metrics.get("channel") if isinstance(metrics.get("channel"), dict) else {}
        ch_last = channel.get("last") if isinstance(channel.get("last"), dict) else {}
        if str(ch_last.get("status") or "") == "failed":
            add_live(
                nid="live:magnet_import:channel_failed",
                severity="error",
                source_id="magnet_import",
                source_name=name,
                icon=icon,
                title="磁力频道采集失败",
                detail=_humanize_error(ch_last.get("detail"), fallback="频道磁力采集执行失败，可前往重新扫描"),
                target_view=view_id,
                target_label="前往重试频道采集",
                at=str(ch_last.get("at") or ""),
            )

        export = metrics.get("channel_export") if isinstance(metrics.get("channel_export"), dict) else {}
        exp_last = export.get("last") if isinstance(export.get("last"), dict) else {}
        if str(exp_last.get("status") or "") == "failed":
            add_live(
                nid="live:magnet_import:export_failed",
                severity="error",
                source_id="magnet_import",
                source_name=name,
                icon=icon,
                title="磁力每周导出失败",
                detail=_humanize_error(exp_last.get("detail"), fallback="每周定时导出任务失败，可前往手动重试"),
                target_view=view_id,
                target_label="前往重试导出",
                at=str(exp_last.get("at") or ""),
            )

        avdb = metrics.get("avdb") if isinstance(metrics.get("avdb"), dict) else {}
        avdb_last = avdb.get("last") if isinstance(avdb.get("last"), dict) else {}
        if str(avdb_last.get("status") or "") == "failed":
            add_live(
                nid="live:magnet_import:avdb_failed",
                severity="error",
                source_id="magnet_import",
                source_name=name,
                icon=icon,
                title="磁力 AVDB 同步失败",
                detail=_humanize_error(avdb_last.get("detail"), fallback="AVDB 资源包下载或导入失败，可前往手动重试"),
                target_view=view_id,
                target_label="前往重试 AVDB 同步",
                at=str(avdb_last.get("at") or ""),
            )

    def _check_rex_widget_sync(
        self,
        module: Any,
        name: str,
        icon: str,
        view_id: str,
        metrics: dict[str, Any],
        add_live: Any,
    ) -> None:
        cfg = getattr(module, "config", None)
        if cfg is not None:
            missing = []
            if not str(getattr(cfg, "hub_base_url", "") or "").strip():
                missing.append("Hub 地址")
            if not str(getattr(cfg, "hub_password", "") or "").strip():
                missing.append("登录密码")
            if not str(getattr(cfg, "channel_chat", "") or "").strip():
                missing.append("监听频道")
            if missing:
                add_live(
                    nid="live:rex_widget_sync:config_incomplete",
                    severity="warning",
                    source_id="rex_widget_sync",
                    source_name=name,
                    icon=icon,
                    title="Rex 模块同步配置不完整",
                    detail=f"缺少必要配置：{'、'.join(missing)}。",
                    target_view=view_id,
                    target_label="前往补全配置",
                )

        last = metrics.get("last") if isinstance(metrics.get("last"), dict) else {}
        if str(last.get("status") or "") == "failed":
            title_part = f"模块「{last.get('title')}」" if last.get("title") else ""
            add_live(
                nid="live:rex_widget_sync:last_failed",
                severity="error",
                source_id="rex_widget_sync",
                source_name=name,
                icon=icon,
                title="Rex 模块同步失败",
                detail=_humanize_error(
                    last.get("detail"),
                    fallback=f"{title_part}同步至 Hub 失败，请检查服务连接或手动补扫",
                    subject=f"{title_part}：" if title_part else "",
                ),
                target_view=view_id,
                target_label="前往重试同步",
                at=str(last.get("at") or ""),
            )
        elif int(metrics.get("pending_from") or 0) > 0:
            pending_from = int(metrics.get("pending_from") or 0)
            add_live(
                nid="live:rex_widget_sync:pending_gap",
                severity="warning",
                source_id="rex_widget_sync",
                source_name=name,
                icon=icon,
                title="Rex 同步存在待补漏区间",
                detail=f"从消息 #{pending_from} 起仍有未同步成功的记录，建议手动执行增量补扫。",
                target_view=view_id,
                target_label="前往增量补扫",
                at=str(last.get("at") or ""),
            )

    def _check_nono_avatar_sync(
        self,
        module: Any,
        name: str,
        icon: str,
        view_id: str,
        cfg_dict: dict[str, Any],
        metrics: dict[str, Any],
        add_live: Any,
    ) -> None:
        cfg = getattr(module, "config", None)
        if cfg is not None:
            missing = []
            if not str(getattr(cfg, "base_url", "") or "").strip():
                missing.append("NONO 地址")
            if not str(getattr(cfg, "username", "") or "").strip():
                missing.append("用户名")
            if not str(getattr(cfg, "password", "") or "").strip():
                missing.append("密码")
            if missing:
                add_live(
                    nid="live:nono_avatar_sync:config_incomplete",
                    severity="warning",
                    source_id="nono_avatar_sync",
                    source_name=name,
                    icon=icon,
                    title="NONO 头像同步缺少连接配置",
                    detail=f"缺少必要凭据：{'、'.join(missing)}。",
                    target_view=view_id,
                    target_label="前往补全配置",
                )

        if cfg_dict.get("schedule_valid") is False:
            add_live(
                nid="live:nono_avatar_sync:invalid_cron",
                severity="warning",
                source_id="nono_avatar_sync",
                source_name=name,
                icon=icon,
                title="NONO 定时 Cron 表达式无效",
                detail="当前的 5 位 Cron 定时计划格式不正确，定时任务不会按期触发。",
                target_view=view_id,
                target_label="前往修正定时",
            )

        last = metrics.get("last") if isinstance(metrics.get("last"), dict) else {}
        last_status = str(last.get("status") or "")
        if last_status == "failed":
            add_live(
                nid="live:nono_avatar_sync:last_failed",
                severity="error",
                source_id="nono_avatar_sync",
                source_name=name,
                icon=icon,
                title="NONO 头像同步失败",
                detail=_humanize_error(last.get("detail"), fallback="最近一次头像扫描执行失败，可前往重新触发扫描"),
                target_view=view_id,
                target_label="前往重试扫描",
                at=str(last.get("at") or ""),
            )
        elif last_status == "partial":
            add_live(
                nid="live:nono_avatar_sync:partial",
                severity="warning",
                source_id="nono_avatar_sync",
                source_name=name,
                icon=icon,
                title="NONO 头像同步存在部分失败",
                detail=_humanize_error(last.get("detail"), fallback="本次扫描有部分演员头像替换失败，可前往查看详情"),
                target_view=view_id,
                target_label="前往查看结果",
                at=str(last.get("at") or ""),
            )

    def _check_checkin(
        self,
        module: Any,
        name: str,
        icon: str,
        view_id: str,
        metrics: dict[str, Any],
        add_live: Any,
    ) -> None:
        last_error = str(metrics.get("last_error") or "").strip()
        if last_error:
            task_label = str(metrics.get("last_failed_task") or "").strip()
            subject = f"签到任务「{task_label}」" if task_label else "自动签到"
            add_live(
                nid="live:checkin:send_failed",
                severity="error",
                source_id="checkin",
                source_name=name,
                icon=icon,
                title="自动签到发送失败",
                detail=_humanize_error(
                    last_error,
                    fallback=f"{subject}发送失败，请检查目标群组或机器人是否可达",
                    subject=f"{subject}：",
                ),
                target_view=view_id,
                target_label="前往检查签到任务",
                at=str(metrics.get("last_failed_at") or ""),
            )


def _missing_provider_fields(provider: Any) -> list[str]:
    missing: list[str] = []
    if not str(getattr(provider, "base_url", "") or "").strip():
        missing.append("接口地址")
    if not str(getattr(provider, "api_key", "") or "").strip():
        missing.append("API Key")
    if not str(getattr(provider, "model", "") or "").strip():
        missing.append("模型名称")
    return missing
