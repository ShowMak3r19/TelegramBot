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
_DETAIL_LIMIT = 360
_NORMALIZE_NUM_RE = re.compile(r"\b\d{3,}\b")
_NORMALIZE_HEX_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_NORMALIZE_SPACE_RE = re.compile(r"\s+")

# module_id -> (view_id, display_name, icon_key)
MODULE_TARGETS: dict[str, tuple[str, str, str]] = {
    "red_packet": ("moduleRedPacket", "自动抢红包", "red_packet"),
    "send_red_packet": ("moduleSendRedPacket", "发红包", "send_red_packet"),
    "chat_games": ("moduleChatGames", "聊天小游戏", "chat_games"),
    "ai_reply": ("moduleAiReply", "AI 自动回复", "ai_reply"),
    "user_profile": ("moduleUserProfile", "群友画像", "user_profile"),
    "ai_image": ("moduleAiImage", "AI 生图", "ai_image"),
    "ai_decrypt": ("moduleAiDecrypt", "AI 解密", "ai_decrypt"),
    "gif": ("moduleGif", "GIF动图", "gif"),
    "word_cloud": ("moduleWordCloud", "词云", "word_cloud"),
    "quote": ("moduleQuote", "语录贴纸", "quote"),
    "checkin": ("moduleCheckin", "自动签到", "checkin"),
    "auto_forward": ("moduleAutoForward", "自动转发", "auto_forward"),
    "magnet_import": ("moduleMagnetImport", "磁力数据导入", "magnet_import"),
    "rex_widget_sync": ("moduleRexWidgetSync", "Rex 模块同步", "rex_widget_sync"),
    "nono_avatar_sync": ("moduleNonoAvatarSync", "NONO 头像同步", "nono_avatar_sync"),
}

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
            # Never allow logging handler errors to disrupt the application
            return


class NotificationCenter:
    """Aggregates live health diagnostics and deduplicated runtime error incidents."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._runtime_incidents: dict[str, _RuntimeIncident] = {}
        self._live_read_fingerprints: dict[str, str] = {}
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
    ) -> dict[str, Any] | None:
        meta = MODULE_TARGETS.get(module_id)
        if meta is None:
            return self.record_system_error(
                source_id=module_id or "system",
                source_name=module_id or "系统运行",
                icon="logs",
                title=title or "功能执行异常",
                detail=detail,
                target_view="logs",
                target_label="查看日志中心",
                severity=severity,
            )
        view_id, default_name, icon = meta
        module = self.app.modules.get(module_id) if getattr(self.app, "modules", None) else None
        source_name = getattr(getattr(module, "card", None), "name", "") or default_name
        return self.record_system_error(
            source_id=module_id,
            source_name=source_name,
            icon=icon,
            title=title or f"{source_name}执行出错",
            detail=detail,
            target_view=view_id,
            target_label=f"前往{source_name}",
            severity=severity,
        )

    def record_system_error(
        self,
        *,
        source_id: str,
        source_name: str,
        icon: str,
        title: str,
        detail: str,
        target_view: str,
        target_section: str = "",
        target_label: str = "",
        severity: str = "error",
    ) -> dict[str, Any] | None:
        cleaned_detail = _clean_detail(detail)
        if not cleaned_detail:
            return None
        sev = "warning" if severity == "warning" else "error"
        sig = _normalize_signature(cleaned_detail)
        now_str = _now_str()
        now_mono = time.monotonic()

        with self._lock:
            # Merge rapid-fire duplicate reports from the same source (e.g. logger.exception + HandlerResult.failed)
            existing = self._find_matching_incident_locked(source_id, sig, cleaned_detail, now_mono)
            if existing is not None:
                # Only increment count when this is not a same-tick logger + handler echo
                is_same_event_echo = (now_mono - existing.updated_mono) < 1.5 and (
                    cleaned_detail in existing.detail or existing.detail in cleaned_detail
                )
                if not is_same_event_echo:
                    existing.count += 1
                if len(cleaned_detail) > len(existing.detail) or not is_same_event_echo:
                    existing.detail = cleaned_detail
                if title and not is_same_event_echo:
                    existing.title = title
                if sev == "error":
                    existing.severity = "error"
                existing.read = False
                existing.updated_at = now_str
                existing.updated_mono = now_mono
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
                target_label=target_label or f"前往{source_name}",
                count=1,
                read=False,
                created_at=now_str,
                updated_at=now_str,
                updated_mono=now_mono,
                signature=sig,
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
        # Fallback: same source within 1.5s whose text contains/is contained by the existing error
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
                self.record_module_error(module_id, message)
                return

        if logger_name.startswith("telegram_bot.persistence."):
            self.record_system_error(
                source_id="chat_history",
                source_name="群聊历史存储",
                icon="settings",
                title="群聊消息归档出错",
                detail=message,
                target_view="settings",
                target_section="settingsGroupsCard",
                target_label="前往系统配置",
            )
            return

        if logger_name == "telegram_bot.app":
            if "Telegram message dispatch failed" in message:
                self.record_system_error(
                    source_id="dispatcher",
                    source_name="消息分发器",
                    icon="logs",
                    title="Telegram 消息分发异常",
                    detail=message,
                    target_view="logs",
                    target_label="查看运行日志",
                )
            elif "Failed to archive monitored Telegram message text" in message:
                self.record_system_error(
                    source_id="chat_history",
                    source_name="群聊历史存储",
                    icon="settings",
                    title="群聊消息归档出错",
                    detail=message,
                    target_view="settings",
                    target_section="settingsGroupsCard",
                    target_label="前往系统配置",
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
                # Live faults remain visible until repaired, but dismissing marks them read
                for item, fp in live_items:
                    if item["id"] == target_id:
                        self._live_read_fingerprints[target_id] = fp
                        break
        return self.snapshot()

    def clear_runtime(self) -> dict[str, Any]:
        with self._lock:
            self._runtime_incidents.clear()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        live_pairs = self._collect_live_items()
        now_str = _now_str()
        with self._lock:
            active_live_ids = {item["id"] for item, _ in live_pairs}
            # Auto-prune read/first-seen records for live issues that have recovered
            for stale_id in list(self._live_read_fingerprints):
                if stale_id not in active_live_ids:
                    self._live_read_fingerprints.pop(stale_id, None)
            for stale_id in list(self._live_first_seen):
                if stale_id not in active_live_ids:
                    self._live_first_seen.pop(stale_id, None)

            live_out: list[dict[str, Any]] = []
            for item, fp in live_pairs:
                nid = item["id"]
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
            target_view: str,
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
                        "target_label": target_label or f"前往{source_name}",
                        "count": 1,
                        "read": False,
                        "dismissible": False,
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
                detail="Telegram 监听与全部功能模块当前已暂停，点击打开服务控制重新启动。",
                target_view="dashboard",
                target_section="serviceMenu",
                target_label="打开服务控制",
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
                mentions_proxy = ("代理" in last_error or "proxy" in last_error.lower()) and proxy_enabled
                if auth_state == "needs_login":
                    title = "Telegram 账号待扫码登录"
                    severity = "warning"
                elif auth_state == "unconfigured":
                    title = "Telegram API 凭据未配置"
                    severity = "warning"
                elif mentions_proxy:
                    title = "Telegram 代理连接异常"
                    severity = "error"
                else:
                    title = "Telegram 连接异常"
                    severity = "error"
                add_live(
                    nid=f"live:telegram:{auth_state or 'error'}",
                    severity=severity,
                    source_id="proxy" if mentions_proxy else "telegram",
                    source_name="网络代理" if mentions_proxy else "Telegram 网关",
                    icon="proxy" if mentions_proxy else "telegram",
                    title=title,
                    detail=last_error,
                    target_view="settings",
                    target_section="settingsProxyCard" if mentions_proxy else "settingsTelegramAccountCard",
                    target_label="前往网络代理" if mentions_proxy else "前往 Telegram 登录",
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
                        detail="当前尚未完成账号登录，请前往「系统配置 → Telegram 账号与登录」扫码登录。",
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
                        detail="已启用 Telegram 但缺少 api_id 或 api_hash，请补全配置后重新连接。",
                        target_view="settings",
                        target_section="settingsTelegramAccountCard",
                        target_label="前往 Telegram 配置",
                    )
                else:
                    add_live(
                        nid="live:telegram:disconnected",
                        severity="error",
                        source_id="telegram",
                        source_name="Telegram 网关",
                        icon="telegram",
                        title="Telegram 网关未连接",
                        detail="Telegram 服务已启用但当前处于离线状态，请检查网络/代理配置或尝试重连。",
                        target_view="settings",
                        target_section="settingsTelegramAccountCard",
                        target_label="前往 Telegram 设置",
                    )

        # Chat history backfill
        backfill = getattr(app, "chat_history_backfill", None)
        if backfill is not None and hasattr(backfill, "status"):
            bf = backfill.status() or {}
            bf_error = str(bf.get("last_error") or "").strip()
            if bf_error:
                add_live(
                    nid="live:chat_history:backfill_error",
                    severity="error",
                    source_id="chat_history",
                    source_name="历史消息回填",
                    icon="settings",
                    title="群聊历史回填失败",
                    detail=bf_error,
                    target_view="settings",
                    target_section="settingsGroupsCard",
                    target_label="检查监听群组",
                )

        # AI provider configuration checks for enabled AI modules
        modules_registry = getattr(app, "modules", None)
        config = getattr(app, "config", None)
        if modules_registry is not None and config is not None:
            reply_users = [
                mod.card.name
                for mid in ("ai_reply", "user_profile", "ai_decrypt")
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
                        target_label="前往 AI 服务",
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
                        target_label="前往 AI 服务",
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
                        detail=f"模块当前状态为 {card.status}，请进入模块检查配置或日志。",
                        target_view=view_id,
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
                            detail="已启用语录贴纸模块，但尚未填写 Quote API 地址。",
                            target_view=view_id,
                        )

        return items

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
                )

        last = metrics.get("last") if isinstance(metrics.get("last"), dict) else {}
        if str(last.get("status") or "") == "failed":
            file_part = f"{last.get('file')}：" if last.get("file") else ""
            add_live(
                nid="live:magnet_import:csv_failed",
                severity="error",
                source_id="magnet_import",
                source_name=name,
                icon=icon,
                title="磁力 CSV 导入失败",
                detail=f"{file_part}{last.get('detail') or '最近一次 CSV 导入执行失败'}",
                target_view=view_id,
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
                detail=str(ch_last.get("detail") or "最近一次频道采集导入失败"),
                target_view=view_id,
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
                detail=str(exp_last.get("detail") or "最近一次导出任务失败"),
                target_view=view_id,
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
                detail=str(avdb_last.get("detail") or "最近一次 AVDB 同步失败"),
                target_view=view_id,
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
                )

        last = metrics.get("last") if isinstance(metrics.get("last"), dict) else {}
        if str(last.get("status") or "") == "failed":
            title_part = f"{last.get('title')}：" if last.get("title") else ""
            add_live(
                nid="live:rex_widget_sync:last_failed",
                severity="error",
                source_id="rex_widget_sync",
                source_name=name,
                icon=icon,
                title="Rex 模块同步失败",
                detail=f"{title_part}{last.get('detail') or '最近一次同步执行失败'}",
                target_view=view_id,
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
                detail=f"从消息 #{pending_from} 起仍有之前失败未补齐的记录，可在模块内手动补扫。",
                target_view=view_id,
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
                )

        if cfg_dict.get("schedule_valid") is False:
            add_live(
                nid="live:nono_avatar_sync:invalid_cron",
                severity="warning",
                source_id="nono_avatar_sync",
                source_name=name,
                icon=icon,
                title="NONO 定时 Cron 表达式无效",
                detail=str(cfg_dict.get("schedule_description") or "请检查 5 位 Cron 定时计划配置。"),
                target_view=view_id,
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
                detail=str(last.get("detail") or "最近一次扫描执行失败"),
                target_view=view_id,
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
                detail=str(last.get("detail") or "部分演员头像替换出错，请查看扫描结果详情。"),
                target_view=view_id,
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
            detail = f"任务「{task_label}」：{last_error}" if task_label else last_error
            add_live(
                nid="live:checkin:send_failed",
                severity="error",
                source_id="checkin",
                source_name=name,
                icon=icon,
                title="自动签到发送失败",
                detail=detail,
                target_view=view_id,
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
