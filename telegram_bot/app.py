from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import signal
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, TypeVar

from . import __version__
from .admin import AdminServer
from .admin.update_checker import ImageUpdateChecker
from .config import AIProviderConfig, AppConfig, ProxyConfig, _mask_secret
from .jobs import ChatHistoryBackfillJob
from .logging_setup import RecentLogBuffer, configure_logging
from .modules import ModuleRegistry, create_default_registry
from .notifications import NotificationCenter
from .persistence import ChatHistoryStore
from .runtime import RuntimeMetrics, ensure_runtime_dirs, system_snapshot
from .shared.ai_messages import aclose_pooled_anthropic_clients
from .shared.ai_models import fetch_ai_models as fetch_provider_ai_models
from .shared.ai_responses import aclose_pooled_openai_clients
from .shared.net import (
    normalize_proxy_scheme,
    parse_proxy_url,
    set_active_proxy_config,
    test_proxy_connectivity,
)
from .telegram import TelegramAdapter
from .usage import build_ai_usage_stats

_SAFE_SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

T = TypeVar("T")
logger = logging.getLogger(__name__)

MODULE_CONFIG_EXPORT_FORMAT = "telebot-modules-config"
MODULE_CONFIG_EXPORT_VERSION = 1
_MODULE_CONFIG_ATTRS: dict[str, str] = {
    "red_packet": "red_packet",
    "send_red_packet": "send_red_packet",
    "ai_decrypt": "ai_decrypt",
    "gif": "gif",
    "checkin": "checkin",
    "auto_forward": "auto_forward",
    "group_moderation": "group_moderation",
    "chat_history_query": "chat_history_query",
    "word_cloud": "word_cloud",
    "user_profile": "user_profile",
    "chat_summary": "chat_summary",
    "deep_report": "deep_report",
    "quote": "quote",
    "chat_games": "chat_games",
    "magnet_import": "magnet_import",
    "rex_widget_sync": "rex_widget_sync",
    "nono_avatar_sync": "nono_avatar_sync",
}
_AI_SUBCONFIG_MODULES = frozenset({"ai_reply", "ai_image"})
_EXPORTABLE_MODULE_IDS = frozenset(_MODULE_CONFIG_ATTRS) | _AI_SUBCONFIG_MODULES
_MODULE_SECRET_FIELDS: dict[str, frozenset[str]] = {
    "magnet_import": frozenset({"api_password"}),
    "rex_widget_sync": frozenset({"hub_password"}),
    "nono_avatar_sync": frozenset({"password"}),
}


class TelegramBotApplication:
    def __init__(self, config: AppConfig, config_path: Path, project_root: Path | None = None) -> None:
        self.config = config
        self.config_path = config_path
        self.project_root = Path(project_root) if project_root is not None else Path(__file__).resolve().parents[1]
        set_active_proxy_config(config.proxy)
        self.metrics = RuntimeMetrics()
        self.chat_history = ChatHistoryStore(config.chat_history, self.project_root)
        self.modules: ModuleRegistry = create_default_registry(config, self.project_root, self.chat_history)
        self.recent_logs: RecentLogBuffer = RecentLogBuffer()
        self.telegram = TelegramAdapter(
            config.telegram,
            self.project_root,
            self._on_telegram_message,
            proxy_config=config.proxy,
            deleted_callback=self._on_telegram_deleted,
            chat_action_callback=self._on_telegram_chat_action,
            chat_migration_callback=self._on_telegram_chat_migration,
            chat_meta_update_callback=self._on_telegram_chat_meta_update,
        )
        self.telegram.add_authorized_listener(self._on_telegram_authorized)
        self.telegram.add_reconnect_listener(self._on_telegram_reconnected)
        self.chat_history_backfill = ChatHistoryBackfillJob(
            config.chat_history,
            config.telegram,
            self.telegram,
            self.chat_history,
        )
        send_red_packet = self.modules.get("send_red_packet")
        if send_red_packet is not None:
            send_red_packet.set_history_reader(self.telegram.iter_history_messages)
            self.telegram.add_reconnect_listener(send_red_packet.request_claim_recovery)
        checkin = self.modules.get("checkin")
        if checkin is not None and hasattr(checkin, "set_sender"):
            checkin.set_sender(self.telegram.send_message)
        for module in self.modules.all():
            if hasattr(module, "set_programmatic_message_checker"):
                module.set_programmatic_message_checker(self.telegram.is_programmatic_message)
            if hasattr(module, "set_config_saver"):
                module.set_config_saver(lambda: self.config.save(self.config_path))
        magnet_import = self.modules.get("magnet_import")
        if magnet_import is not None and hasattr(magnet_import, "set_history_reader"):
            magnet_import.set_history_reader(self.telegram.iter_history_messages)
        if magnet_import is not None and hasattr(magnet_import, "set_file_sender"):
            magnet_import.set_file_sender(self.telegram.send_file)
        if magnet_import is not None and hasattr(magnet_import, "request_channel_scan"):
            # 断线期间的频道消息收不到，重连后从游标补漏
            self.telegram.add_reconnect_listener(lambda: magnet_import.request_channel_scan(full=False))
        rex_widget_sync = self.modules.get("rex_widget_sync")
        if rex_widget_sync is not None and hasattr(rex_widget_sync, "set_history_reader"):
            rex_widget_sync.set_history_reader(self.telegram.iter_history_messages)
        deep_report = self.modules.get("deep_report")
        if deep_report is not None and hasattr(deep_report, "set_telegram_helpers"):
            deep_report.set_telegram_helpers(
                send_message=self.telegram.send_message,
                send_file=self.telegram.send_file,
                get_client=lambda: self.telegram.client if self.telegram.connected else None,
            )
        self.admin = AdminServer(self)
        self.notifications = NotificationCenter(self)
        self.update_checker = ImageUpdateChecker(
            project_root=self.project_root,
            current_version=__version__,
        )
        self.loop: asyncio.AbstractEventLoop | None = None
        self.service_state = "starting"
        self.dashboard_history: list[dict[str, float]] = []
        self._restarting = False

    async def run_forever(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._install_signal_handlers()
        ensure_runtime_dirs(
            self.project_root,
            [
                self.config.runtime.data_dir,
                self.config.runtime.tmp_dir,
                self.config.telegram.session_dir,
                self.config.logs.dir,
            ],
        )
        self.recent_logs = configure_logging(self.config.logs, self.project_root)
        self.notifications.attach_log_handler()
        logger.info("Starting %s %s", self.config.project_name, __version__)
        self.admin.start()
        await self.start_service()
        self.update_checker.start()
        stop_event = asyncio.Event()
        self._stop_event = stop_event
        await stop_event.wait()

    async def start_service(self) -> None:
        self.service_state = "starting"
        await self.telegram.start()
        if self.telegram.connected:
            await self.reconcile_monitored_groups(trigger_backfill=False)
        await self.chat_history_backfill.start()
        await self.modules.start_enabled()
        self.service_state = "running"
        logger.info("Core service started")

    async def stop_service(self) -> None:
        self.service_state = "stopping"
        await self.chat_history_backfill.stop()
        await self.modules.stop_all()
        await self.telegram.stop()
        await aclose_pooled_openai_clients()
        await aclose_pooled_anthropic_clients()
        self.service_state = "stopped"
        logger.info("Core service stopped")

    async def restart_service(self) -> None:
        if getattr(self, "_restarting", False):
            logger.warning("Service restart already in progress; ignoring duplicate request")
            return
        self._restarting = True
        await self.stop_service()
        chat_history = getattr(self, "chat_history", None)
        if chat_history is not None and hasattr(chat_history, "close"):
            try:
                chat_history.close()
            except Exception:
                logger.exception("Failed to close chat history before restart")
        argv = [sys.executable, "-m", "telegram_bot", "--config", str(self.config_path)]
        logger.warning("Replacing the Python process for a full service restart")
        for handler in logging.getLogger().handlers:
            try:
                handler.flush()
            except Exception:
                pass
        try:
            os.execv(sys.executable, argv)
        except OSError:
            self._restarting = False
            logger.exception("Full service restart failed; restoring the stopped service")
            await self.start_service()
            raise

    async def shutdown(self) -> None:
        await self.update_checker.stop()
        await self.stop_service()
        self.chat_history.close()
        self.admin.stop()
        if hasattr(self, "_stop_event"):
            self._stop_event.set()

    def request_service_action(self, action: str) -> None:
        if not self.loop:
            return
        mapping = {
            "start": self.start_service,
            "stop": self.stop_service,
            "restart": self.restart_service,
        }
        func = mapping[action]
        asyncio.run_coroutine_threadsafe(func(), self.loop)

    def _should_capture_media_stub(self, event: Any) -> bool:
        module = self.modules.get("chat_history_query")
        if module is None or not hasattr(module, "should_capture_media_stubs"):
            return False
        if not module.should_capture_media_stubs():
            return False
        return self.chat_history.should_record_media_stub(event)

    async def _archive_telegram_event(self, event: Any) -> None:
        archive_text = self.chat_history.should_archive_event(event)
        capture_stub = False if archive_text else self._should_capture_media_stub(event)
        if not archive_text and not capture_stub:
            return
        try:
            if archive_text:
                await asyncio.to_thread(self.chat_history.record_event, event)
            else:
                await asyncio.to_thread(self.chat_history.record_media_stub, event)
        except Exception:
            self.notifications.record_system_error(
                source_id="chat_history",
                source_name="群聊历史存储",
                icon="settings",
                title="群聊消息归档异常",
                detail="本地群聊数据库写入失败，请检查磁盘空间与目录权限。",
            )
            logger.exception("Failed to archive monitored Telegram message text")

    async def _on_telegram_deleted(self, event: Any) -> None:
        module = self.modules.get("chat_history_query")
        if module is None or not module.card.enabled or not hasattr(module, "handle_deleted_event"):
            return
        try:
            await module.handle_deleted_event(event)
        except Exception:
            logger.exception("Failed to record deleted Telegram message")

    async def _on_telegram_chat_action(self, event: Any) -> None:
        module = self.modules.get("group_moderation")
        if module is None or not module.card.enabled or not hasattr(module, "handle_chat_action"):
            return
        try:
            await module.handle_chat_action(event)
        except Exception:
            logger.exception("Failed to handle group moderation join event")

    async def _on_telegram_chat_meta_update(self, chat_id: str, title: str, username: str) -> None:
        try:
            self.config.save(self.config_path)
        except Exception:
            logger.exception("Failed to persist updated group metadata: chat_id=%s", chat_id)

    async def _on_telegram_chat_migration(self, old_chat_id: str, new_chat_id: str, title: str = "") -> None:
        relevant = self._is_chat_referenced(old_chat_id) or self._is_chat_referenced(new_chat_id)
        if not relevant:
            return
        meta = await self.telegram.get_chat_meta(new_chat_id) if self.telegram.connected else None
        resolved_title = (meta.get("title") if meta else "") or title
        resolved_username = meta.get("username", "") if meta else ""
        resolved_kind = meta.get("kind", "group") if meta else "group"

        try:
            await asyncio.to_thread(self.chat_history.record_chat_migration, old_chat_id, new_chat_id)
        except Exception:
            logger.exception("Failed to persist chat migration record: %s -> %s", old_chat_id, new_chat_id)

        changed = self._migrate_chat_id_in_config(
            old_chat_id,
            new_chat_id,
            title=resolved_title,
            username=resolved_username,
            kind=resolved_kind,
        )
        if changed:
            self.config.save(self.config_path)
            logger.info(
                "Monitored group migrated automatically: old_chat_id=%s new_chat_id=%s title=%s",
                old_chat_id,
                new_chat_id,
                resolved_title,
            )
        if self.telegram.connected and self.service_state == "running":
            await self.chat_history_backfill.start()

    async def _on_telegram_reconnected(self) -> None:
        if not self.telegram.connected:
            return
        await self.reconcile_monitored_groups(trigger_backfill=False)
        if self.service_state == "running":
            await self.chat_history_backfill.start()

    async def reconcile_monitored_groups(self, *, trigger_backfill: bool = False) -> bool:
        """Align monitored groups with live Telegram dialogs (handle upgrades, renames, @username resolution)."""
        if not self.telegram.connected or not hasattr(self.telegram, "inspect_reconcile_info"):
            return False
        if not self._has_any_configured_chats():
            return False
        try:
            info = await self.telegram.inspect_reconcile_info()
        except Exception as exc:
            logger.warning("Failed to reconcile monitored groups with Telegram dialogs: %s", exc)
            return False
        return await self._apply_reconcile_info(info, trigger_backfill=trigger_backfill)

    async def _apply_reconcile_info(self, info: dict[str, Any], *, trigger_backfill: bool = False) -> bool:
        migrations: dict[str, str] = info.get("migrations") or {}
        dialog_meta: dict[str, dict[str, str]] = info.get("meta") or {}
        username_to_id: dict[str, str] = info.get("username_to_id") or {}

        changed = False
        migrated_any = False

        for old_chat_id, new_chat_id in migrations.items():
            if not (self._is_chat_referenced(old_chat_id) or self._is_chat_referenced(new_chat_id)):
                continue
            try:
                await asyncio.to_thread(self.chat_history.record_chat_migration, old_chat_id, new_chat_id)
            except Exception:
                logger.exception("Failed to record reconciled chat migration: %s -> %s", old_chat_id, new_chat_id)
            target_meta = dialog_meta.get(new_chat_id) or {}
            if self._migrate_chat_id_in_config(
                old_chat_id,
                new_chat_id,
                title=target_meta.get("title", ""),
                username=target_meta.get("username", ""),
                kind=target_meta.get("kind", "group"),
            ):
                changed = True
                migrated_any = True
                logger.info(
                    "Reconciled migrated group: old_chat_id=%s new_chat_id=%s title=%s",
                    old_chat_id,
                    new_chat_id,
                    target_meta.get("title", ""),
                )

        # 将以 @username 配置的监听项解析为稳定数字 chat_id，防止后续修改 @username 导致监控失效
        if username_to_id and self.config.telegram.monitored_groups:
            updated_groups: list[str] = []
            resolved_usernames = False
            for raw_item in self.config.telegram.monitored_groups:
                cleaned = str(raw_item or "").strip()
                if not cleaned:
                    continue
                target_id = cleaned
                if not _is_numeric_id(cleaned):
                    mapped = username_to_id.get(cleaned.lstrip("@").lower())
                    if mapped:
                        target_id = mapped
                        resolved_usernames = True
                        old_meta = self.config.telegram.monitored_group_meta.pop(cleaned, None)
                        if isinstance(old_meta, dict) and target_id not in self.config.telegram.monitored_group_meta:
                            self.config.telegram.monitored_group_meta[target_id] = old_meta
                if target_id not in updated_groups:
                    updated_groups.append(target_id)
            if resolved_usernames:
                self.config.telegram.monitored_groups = updated_groups
                changed = True

        # 刷新监控群最新群名与用户名，确保改名后管理后台与各模块立即同步
        for raw_item in self.config.telegram.monitored_groups:
            chat_id = str(raw_item or "").strip()
            latest = dialog_meta.get(chat_id)
            if not latest:
                continue
            current = self.config.telegram.monitored_group_meta.get(chat_id)
            if current != latest:
                self.config.telegram.monitored_group_meta[chat_id] = dict(latest)
                changed = True

        if changed:
            self.config.save(self.config_path)
            logger.info("Monitored groups metadata reconciled and saved")
        if trigger_backfill and migrated_any and self.telegram.connected and self.service_state == "running":
            await self.chat_history_backfill.start()
        return changed

    def _has_any_configured_chats(self) -> bool:
        return bool(
            self.config.telegram.monitored_groups
            or self.config.group_moderation.allowed_groups
            or self.config.send_red_packet.strict_min_packet_group_ids
            or self.config.magnet_import.watch_chats
            or self.config.magnet_import.channel_chat
            or self.config.magnet_import.channel_export_chat
            or self.config.rex_widget_sync.channel_chat
            or any(str(task.target or "").strip() for task in self.config.checkin.tasks)
        )

    def _is_chat_referenced(self, chat_id: str) -> bool:
        cleaned = str(chat_id or "").strip()
        if not cleaned:
            return False
        if cleaned in {str(item).strip() for item in self.config.telegram.monitored_groups}:
            return True
        if cleaned in {str(item).strip() for item in self.config.group_moderation.allowed_groups}:
            return True
        if cleaned in {str(item).strip() for item in self.config.send_red_packet.strict_min_packet_group_ids}:
            return True
        if cleaned in {str(item).strip() for item in self.config.magnet_import.watch_chats}:
            return True
        if str(self.config.magnet_import.channel_chat or "").strip() == cleaned:
            return True
        if str(self.config.magnet_import.channel_export_chat or "").strip() == cleaned:
            return True
        if str(self.config.rex_widget_sync.channel_chat or "").strip() == cleaned:
            return True
        if any(str(task.target or "").strip() == cleaned for task in self.config.checkin.tasks):
            return True
        return False

    def _migrate_chat_id_in_config(
        self,
        old_chat_id: str,
        new_chat_id: str,
        *,
        title: str = "",
        username: str = "",
        kind: str = "group",
    ) -> bool:
        changed = False
        tg = self.config.telegram
        new_monitored, replaced = _replace_chat_id_in_list(tg.monitored_groups, old_chat_id, new_chat_id)
        if replaced:
            tg.monitored_groups = new_monitored
            changed = True

        old_meta = tg.monitored_group_meta.pop(old_chat_id, None)
        if old_meta is not None:
            changed = True
        if new_chat_id in tg.monitored_groups:
            existing_new = tg.monitored_group_meta.get(new_chat_id)
            base_meta = existing_new if isinstance(existing_new, dict) else (old_meta if isinstance(old_meta, dict) else {})
            merged_meta = {
                "title": str(title or base_meta.get("title") or new_chat_id).strip(),
                "username": str(username or base_meta.get("username") or "").strip(),
                "kind": str(kind or base_meta.get("kind") or "group").strip(),
            }
            if tg.monitored_group_meta.get(new_chat_id) != merged_meta:
                tg.monitored_group_meta[new_chat_id] = merged_meta
                changed = True

        new_allowed, mod_replaced = _replace_chat_id_in_list(
            self.config.group_moderation.allowed_groups, old_chat_id, new_chat_id
        )
        if mod_replaced:
            self.config.group_moderation.allowed_groups = new_allowed
            changed = True

        new_strict, rp_replaced = _replace_chat_id_in_list(
            self.config.send_red_packet.strict_min_packet_group_ids, old_chat_id, new_chat_id
        )
        if rp_replaced:
            self.config.send_red_packet.strict_min_packet_group_ids = new_strict
            changed = True

        new_watch, watch_replaced = _replace_chat_id_in_list(
            self.config.magnet_import.watch_chats, old_chat_id, new_chat_id
        )
        if watch_replaced:
            self.config.magnet_import.watch_chats = new_watch
            changed = True
        if str(self.config.magnet_import.channel_chat or "").strip() == old_chat_id:
            self.config.magnet_import.channel_chat = new_chat_id
            changed = True
        if str(self.config.magnet_import.channel_export_chat or "").strip() == old_chat_id:
            self.config.magnet_import.channel_export_chat = new_chat_id
            changed = True
        if str(self.config.rex_widget_sync.channel_chat or "").strip() == old_chat_id:
            self.config.rex_widget_sync.channel_chat = new_chat_id
            changed = True
        for task in self.config.checkin.tasks:
            if str(task.target or "").strip() == old_chat_id:
                task.target = new_chat_id
                if title:
                    task.target_title = title
                changed = True
        return changed

    async def _on_telegram_message(self, event: Any) -> None:
        self.metrics.messages_seen += 1
        # 归档与模块分发并行启动，不让磁盘 I/O 拖慢自动抢红包等低延迟响应
        archive_task: asyncio.Task[None] | None = None
        if self.chat_history.should_archive_event(event) or self._should_capture_media_stub(event):
            archive_task = asyncio.create_task(self._archive_telegram_event(event))
        try:
            results = await self.modules.dispatch_message(event)
            active_results = [result for result in results if result.status != "ignored"]
            if active_results:
                logger.info(
                    "Telegram message module results: %s",
                    ", ".join(f"{result.module_id}={result.status}" for result in active_results),
                )
            elif results:
                logger.debug(
                    "Telegram message module results: %s",
                    ", ".join(f"{result.module_id}={result.status}" for result in results),
                )
            else:
                logger.debug("Telegram message matched no enabled module")
            if any(result.status == "handled" for result in results):
                self.metrics.messages_handled += 1
            failed_results = [result for result in results if result.status == "failed"]
            if failed_results:
                self.metrics.failures += 1
                for result in failed_results:
                    self.notifications.record_module_error(
                        result.module_id,
                        result.message or "模块处理消息失败",
                    )
        except Exception:
            self.metrics.failures += 1
            self.notifications.record_system_error(
                source_id="dispatcher",
                source_name="消息分发器",
                icon="logs",
                title="Telegram 消息分发异常",
                detail="消息分发过程中发生内部异常，部分群聊指令可能未能响应。",
            )
            logger.exception("Telegram message dispatch failed")
        finally:
            if archive_task is not None:
                await archive_task

    def status_snapshot(self, *, compact: bool = False) -> dict[str, Any]:
        metrics = self.metrics.snapshot()
        system = system_snapshot(self.project_root, metrics["uptime_seconds"])
        self._record_dashboard_sample(metrics, system)
        return {
            "project": {
                "name": self.config.project_name,
                "version": __version__,
                "config_path": str(self.config_path),
                "root": str(self.project_root),
            },
            "service": {"state": self.service_state},
            "telegram": self.telegram.status(),
            "chat_history_backfill": self.chat_history_backfill.status(),
            "metrics": metrics,
            "system": system,
            "history": [] if compact else self.dashboard_history,
            "modules": self.modules.card_summaries() if compact else self.modules.cards(),
            "notifications": self.notifications.snapshot(),
            "update": self.update_checker.snapshot(),
            "logs": {
                "dir": self.config.logs.dir,
                "file_name": self.config.logs.file_name,
                "max_bytes": self.config.logs.max_bytes,
                "max_files": self.config.logs.max_files,
            },
        }

    def _record_dashboard_sample(self, metrics: dict[str, Any], system: dict[str, Any]) -> None:
        stats = system.get("stats", {})
        sample = {
            "ts": time.time(),
            "cpu": float(metrics.get("cpu_percent") or 0),
            "memory": float(stats.get("memory_percent") or 0),
            "upload_bytes": float(stats.get("upload_bytes") or 0),
            "download_bytes": float(stats.get("download_bytes") or 0),
        }
        self.dashboard_history.append(sample)
        if len(self.dashboard_history) > 720:
            del self.dashboard_history[:-720]

    def ai_snapshot(self) -> dict[str, Any]:
        self._sync_runtime_ai_settings_from_modules()
        return {
            "providers": {
                "reply": self._public_ai_provider(self.config.ai.reply_provider),
                "image": self._public_ai_provider(self.config.ai.image_provider),
            },
            "reply": asdict(self.config.ai.reply),
            "image": asdict(self.config.ai.image),
        }

    def ai_usage_snapshot(self, range_key: str = "today") -> dict[str, Any]:
        data_dir = Path(self.config.runtime.data_dir)
        if not data_dir.is_absolute():
            data_dir = self.project_root / data_dir
        return build_ai_usage_stats(data_dir / "ai_usage.jsonl", range_key)

    def _call_on_loop(self, fn: Callable[[], T], *, timeout: float = 15.0) -> T:
        loop = getattr(self, "loop", None)
        if loop is None or not loop.is_running():
            return fn()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            return fn()

        async def _invoke() -> T:
            return fn()

        return asyncio.run_coroutine_threadsafe(_invoke(), loop).result(timeout=timeout)

    def notifications_snapshot(self) -> dict[str, Any]:
        return self.notifications.snapshot()

    def mark_notifications_read(
        self,
        *,
        notification_id: str | None = None,
        mark_all: bool = False,
    ) -> dict[str, Any]:
        return self.notifications.mark_read(notification_id=notification_id, mark_all=mark_all)

    def dismiss_notification(self, notification_id: str) -> dict[str, Any]:
        return self.notifications.dismiss(notification_id)

    def clear_runtime_notifications(self) -> dict[str, Any]:
        return self.notifications.clear_runtime()

    def update_status_snapshot(self) -> dict[str, Any]:
        return self.update_checker.snapshot()

    def changelog_snapshot(self) -> dict[str, Any]:
        return self.update_checker.changelog_payload(self.project_root)

    def check_image_update(self) -> dict[str, Any]:
        update = self.update_checker.check_now()
        changelog = self.update_checker.changelog_payload(self.project_root)
        return {
            "ok": not bool(update.get("error")),
            "update": update,
            "changelog": changelog,
        }

    def _schedule_module_action(self, module_id: str, action: Callable[[], Any]) -> None:
        loop = getattr(self, "loop", None)
        if not loop or self.service_state != "running":
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            task = asyncio.create_task(action())
            task.add_done_callback(lambda fut: _log_task_error(module_id, fut, self.notifications))
        else:
            future = asyncio.run_coroutine_threadsafe(action(), loop)
            future.add_done_callback(lambda fut: _log_task_error(module_id, fut, self.notifications))

    def module_statistics_snapshot(self, module_id: str) -> dict[str, Any] | None:
        def _read() -> dict[str, Any] | None:
            module = self.modules.get(module_id)
            if module is None or not hasattr(module, "statistics_snapshot"):
                return None
            return module.statistics_snapshot()

        return self._call_on_loop(_read)

    def update_ai_config(self, values: dict[str, Any]) -> dict[str, Any]:
        return self._call_on_loop(lambda: self._update_ai_config_sync(values))

    def fetch_ai_models(self, values: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = values if isinstance(values, dict) else {}
        provider_key = str(payload.get("provider") or "reply_provider").strip().lower()
        if provider_key in {"reply", "reply_provider"}:
            saved_provider = self.config.ai.reply_provider
            is_image_provider = False
        elif provider_key in {"image", "image_provider"}:
            saved_provider = self.config.ai.image_provider
            is_image_provider = True
        else:
            raise ValueError("不支持的 AI 服务标识，仅支持 reply_provider 或 image_provider。")

        provider_type = str(payload.get("provider_type") or saved_provider.provider_type or "openai").strip()
        if "base_url" in payload:
            base_url = str(payload.get("base_url") or "").strip()
        else:
            base_url = str(saved_provider.base_url or "").strip()
        if is_image_provider and not base_url:
            if "fallback_base_url" in payload:
                base_url = str(payload.get("fallback_base_url") or "").strip()
            else:
                base_url = str(self.config.ai.reply_provider.base_url or "").strip()

        api_key = self._resolve_provider_api_key(payload.get("api_key"), saved_provider.api_key)
        if is_image_provider and not api_key:
            api_key = self._resolve_provider_api_key(
                payload.get("fallback_api_key"),
                self.config.ai.reply_provider.api_key,
            )

        return fetch_provider_ai_models(
            provider_type=provider_type,
            base_url=base_url,
            api_key=api_key,
        )

    @staticmethod
    def _resolve_provider_api_key(raw_value: Any, saved_value: str) -> str:
        raw = str(raw_value or "").strip()
        saved = str(saved_value or "").strip()
        if not raw:
            return saved
        masked = _mask_secret(saved) if saved else ""
        if masked and raw == masked:
            return saved
        return raw

    def _update_ai_config_sync(self, values: dict[str, Any]) -> dict[str, Any]:
        ai = values.get("ai", values)
        if not isinstance(ai, dict):
            return self.ai_snapshot()

        previous_enabled = {
            module_id: bool(module.card.enabled)
            for module_id in ("ai_reply", "ai_image", "ai_decrypt")
            if (module := self.modules.get(module_id)) is not None
        }
        self._sync_runtime_ai_settings_from_modules()
        self._update_provider(self.config.ai.reply_provider, ai.get("reply_provider"))
        self._update_provider(self.config.ai.image_provider, ai.get("image_provider"))
        if isinstance(ai.get("reply"), dict):
            self._update_ai_reply_settings(ai["reply"])
        if isinstance(ai.get("image"), dict):
            self._update_ai_image_settings(ai["image"])
        self._sync_ai_module_cards()
        self._apply_ai_module_runtime_changes(previous_enabled)
        self.config.save(self.config_path)
        logger.info("AI config updated from admin UI")
        return self.ai_snapshot()

    def settings_snapshot(self) -> dict[str, Any]:
        data = self.config.public_dict()
        data["telegram"]["has_api_hash"] = bool(self.config.telegram.api_hash)
        data["telegram"]["has_bot_token"] = bool(self.config.telegram.bot_token)
        data["proxy"]["has_password"] = bool(self.config.proxy.password)
        data["telegram_runtime"] = self.telegram.status()
        return data

    async def _on_telegram_authorized(self) -> None:
        if not self.config.telegram.enabled:
            self.config.telegram.enabled = True
        self.config.save(self.config_path)
        if self.service_state == "running":
            await self.reconcile_monitored_groups(trigger_backfill=False)
            await self.chat_history_backfill.start()
            await self.modules.start_enabled()

    def _run_coro_on_loop(self, coro_factory: Callable[[], Any], *, timeout: float = 35.0) -> Any:
        loop = getattr(self, "loop", None)
        if loop is None or not loop.is_running():
            raise RuntimeError("应用事件循环尚未就绪")
        return asyncio.run_coroutine_threadsafe(coro_factory(), loop).result(timeout=timeout)

    def telegram_qr_start(self, *, force: bool = False) -> dict[str, Any]:
        return self._run_coro_on_loop(lambda: self.telegram.start_qr_login(force=force), timeout=35.0)

    def telegram_qr_status(self) -> dict[str, Any]:
        return self._call_on_loop(self.telegram.qr_login_status)

    def telegram_qr_password(self, password: str) -> dict[str, Any]:
        return self._run_coro_on_loop(lambda: self.telegram.submit_2fa_password(password), timeout=35.0)

    def telegram_qr_cancel(self) -> dict[str, Any]:
        return self._run_coro_on_loop(self.telegram.cancel_qr_login, timeout=15.0)

    def telegram_logout(self) -> dict[str, Any]:
        return self._run_coro_on_loop(self.telegram.logout, timeout=25.0)

    def telegram_reconnect(self) -> dict[str, Any]:
        return self._run_coro_on_loop(self._reconnect_telegram_and_sync, timeout=35.0)

    async def _reconnect_telegram_and_sync(self) -> dict[str, Any]:
        status = await self.telegram.reconnect()
        if self.telegram.connected and self.service_state == "running":
            await self.chat_history_backfill.start()
            await self.modules.start_enabled()
        return status

    def test_proxy(self, values: dict[str, Any] | None = None) -> dict[str, Any]:
        candidate = self._build_proxy_candidate(values if isinstance(values, dict) else {})
        return test_proxy_connectivity(candidate)

    def _build_proxy_candidate(self, values: dict[str, Any]) -> ProxyConfig:
        current = self.config.proxy
        raw_url = str(values.get("url") or "").strip()
        parsed_url: dict[str, Any] = {}
        if raw_url:
            parsed_url = parse_proxy_url(raw_url)
        scheme = normalize_proxy_scheme(parsed_url.get("scheme", values.get("scheme", current.scheme)))
        host = str(parsed_url.get("host", values.get("host", current.host)) or "").strip()
        raw_port = parsed_url.get("port", values.get("port", current.port))
        try:
            port = int(raw_port)
        except (TypeError, ValueError) as exc:
            raise ValueError("代理端口必须为 1~65535 的整数") from exc
        if not (1 <= port <= 65535):
            raise ValueError("代理端口必须为 1~65535 的整数")
        username = str(parsed_url.get("username", values.get("username", current.username)) or "").strip()
        if values.get("clear_password"):
            password = ""
        elif parsed_url and "password" in parsed_url and parsed_url["password"]:
            password = str(parsed_url["password"])
        elif "password" in values:
            raw_pwd = str(values.get("password") or "")
            masked_current = _mask_secret(current.password) if current.password else ""
            if raw_pwd and raw_pwd != masked_current:
                password = raw_pwd
            else:
                password = current.password
        else:
            password = current.password
        rdns = bool(parsed_url.get("rdns", values.get("rdns", current.rdns)))
        return ProxyConfig(
            enabled=True,
            scheme=scheme,
            host=host,
            port=port,
            username=username,
            password=password,
            rdns=rdns,
            apply_to_telegram=bool(values.get("apply_to_telegram", current.apply_to_telegram)),
            apply_to_http=bool(values.get("apply_to_http", current.apply_to_http)),
            no_proxy=list(current.no_proxy),
        )

    def list_groups(self) -> list[dict[str, Any]]:
        if not self.loop:
            raise RuntimeError("Application loop is not ready")

        async def _load_and_reconcile() -> list[dict[str, Any]]:
            if hasattr(self.telegram, "list_groups_with_reconcile_info"):
                groups, reconcile = await self.telegram.list_groups_with_reconcile_info()
                await self._apply_reconcile_info(reconcile, trigger_backfill=False)
                return groups
            return await self.telegram.list_groups()

        future = asyncio.run_coroutine_threadsafe(_load_and_reconcile(), self.loop)
        return future.result(timeout=30)

    def list_targets(self) -> list[dict[str, Any]]:
        if not self.loop:
            raise RuntimeError("Application loop is not ready")
        future = asyncio.run_coroutine_threadsafe(self.telegram.list_targets(), self.loop)
        return future.result(timeout=30)

    def request_magnet_channel_scan(self, full: bool, rebuild: bool = False) -> bool:
        module = self.modules.get("magnet_import")
        if not self.loop or module is None or not hasattr(module, "request_channel_scan"):
            return False
        if not self.telegram.connected:
            return False

        async def _request() -> bool:
            return module.request_channel_scan(full=full, rebuild=rebuild)

        return asyncio.run_coroutine_threadsafe(_request(), self.loop).result(timeout=10)

    def request_rex_widget_scan(self, full: bool) -> bool:
        module = self.modules.get("rex_widget_sync")
        if not self.loop or module is None or not hasattr(module, "request_scan"):
            return False
        if not self.telegram.connected:
            return False

        async def _request() -> bool:
            return module.request_scan(full=full)

        return asyncio.run_coroutine_threadsafe(_request(), self.loop).result(timeout=10)

    def request_nono_avatar_scan(self, *, dry_run: bool = False, force: bool = False) -> bool:
        module = self.modules.get("nono_avatar_sync")
        if not self.loop or module is None or not hasattr(module, "request_scan"):
            return False

        async def _request() -> bool:
            return module.request_scan(dry_run=dry_run, force=force)

        return asyncio.run_coroutine_threadsafe(_request(), self.loop).result(timeout=10)

    def request_magnet_avdb_run(self, force: bool, rebuild: bool, update_existing: bool = False) -> bool:
        module = self.modules.get("magnet_import")
        if not self.loop or module is None or not hasattr(module, "request_avdb_run"):
            return False

        async def _request() -> bool:
            return module.request_avdb_run(force=force, rebuild=rebuild, update_existing=update_existing)

        return asyncio.run_coroutine_threadsafe(_request(), self.loop).result(timeout=10)

    def run_magnet_channel_export(self) -> dict[str, Any]:
        module = self.modules.get("magnet_import")
        if not self.loop or module is None or not hasattr(module, "run_channel_export"):
            return {"status": "failed", "detail": "模块不可用"}
        return asyncio.run_coroutine_threadsafe(module.run_channel_export(), self.loop).result(timeout=600)

    def sync_magnet_channel_history(self, *, force: bool = False) -> dict[str, Any]:
        module = self.modules.get("magnet_import")
        if not self.loop or module is None or not hasattr(module, "sync_channel_history"):
            return {"status": "failed", "detail": "模块不可用"}
        return asyncio.run_coroutine_threadsafe(module.sync_channel_history(force=force), self.loop).result(timeout=120)

    def query_group_moderation_actions(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        filter_key: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "query_actions"):
            return {
                "items": [],
                "page": 1,
                "page_size": max(1, min(int(page_size or 20), 200)),
                "total": 0,
                "filtered_total": 0,
                "total_pages": 1,
                "filter": "all",
                "query": "",
                "counts": {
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
                },
            }
        return module.query_actions(
            page=page,
            page_size=page_size,
            filter_key=filter_key,
            query=query,
        )

    def get_group_moderation_action_detail(self, action_id: int) -> dict[str, Any] | None:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "get_action_detail"):
            return None
        return module.get_action_detail(action_id)

    def export_group_moderation_samples(self, *, chat_id: str = "", limit: int = 50_000) -> list[dict[str, Any]]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "export_spam_samples"):
            return []
        return module.export_spam_samples(chat_id=chat_id, limit=limit)

    def unkick_group_moderation_target(
        self,
        *,
        chat_id: str,
        target_id: str,
        target_username: str = "",
        target_name: str = "",
        target_kind: str = "user",
        reason: str = "",
    ) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "unkick_target"):
            return {"ok": False, "error": "群组管理模块不可用"}
        if not self.loop or not self.telegram.connected or self.telegram.client is None:
            return {"ok": False, "error": "Telegram 客户端未连接，请上线后重试"}
        cleaned_chat = str(chat_id or "").strip()
        cleaned_target = str(target_id or "").strip()
        if not cleaned_chat or not cleaned_target:
            return {"ok": False, "error": "缺少群组 ID 或目标账号 ID"}
        target_info = {
            "target_id": cleaned_target,
            "target_username": str(target_username or "").strip().lstrip("@"),
            "target_name": str(target_name or "").strip() or cleaned_target,
            "target_kind": str(target_kind or "user").strip().lower() or "user",
        }
        future = asyncio.run_coroutine_threadsafe(
            module.unkick_target(
                self.telegram.client,
                cleaned_chat,
                target_info,
                chat_id=cleaned_chat,
                source="admin_ui",
                reason=str(reason or "").strip(),
            ),
            self.loop,
        )
        return future.result(timeout=30)

    def mark_group_moderation_false_positive(self, action_id: int, *, reason: str = "") -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "mark_action_false_positive"):
            return {"ok": False, "error": "群组管理模块不可用"}
        return module.mark_action_false_positive(action_id, reason=reason)

    def revoke_group_moderation_warnings(
        self,
        *,
        chat_id: str,
        target_id: str,
        target_name: str = "",
        target_username: str = "",
        target_kind: str = "user",
        chat_title: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "revoke_target_warnings"):
            return {"ok": False, "error": "群组管理模块不可用"}
        return module.revoke_target_warnings(
            chat_id=chat_id,
            target_id=target_id,
            target_name=target_name,
            target_username=target_username,
            target_kind=target_kind,
            chat_title=chat_title,
            source="admin_ui",
            reason=reason,
        )

    def retrain_group_moderation_local_model(self) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "retrain_local_model"):
            return {"ok": False, "error": "群组管理模块不可用"}
        meta = module.retrain_local_model()
        return {"ok": True, "local_model": meta}

    def test_group_moderation_message(
        self,
        *,
        text: str = "",
        sender_name: str = "",
        username: str = "",
    ) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "evaluate_test_message"):
            return {"ok": False, "error": "群组管理模块不可用"}
        cleaned_text = str(text or "").strip()
        cleaned_name = str(sender_name or "").strip()
        cleaned_user = str(username or "").strip().lstrip("@")
        if not cleaned_text and not cleaned_name and not cleaned_user:
            return {"ok": False, "error": "请输入测试消息内容或入群昵称/用户名"}
        return {
            "ok": True,
            "result": module.evaluate_test_message(
                cleaned_text,
                sender_name=cleaned_name,
                username=cleaned_user,
            ),
        }

    def import_group_moderation_corpus(
        self,
        *,
        content: str,
        source_name: str = "uploaded",
        replace: bool = False,
    ) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "import_external_corpus"):
            return {"ok": False, "error": "群组管理模块不可用"}
        return module.import_external_corpus(
            content,
            source_name=str(source_name or "uploaded").strip() or "uploaded",
            replace=bool(replace),
        )

    def clear_group_moderation_corpus(self) -> dict[str, Any]:
        module = self.modules.get("group_moderation")
        if module is None or not hasattr(module, "clear_external_corpus"):
            return {"ok": False, "error": "群组管理模块不可用"}
        return module.clear_external_corpus()

    def list_deep_reports(self, *, limit: int = 100) -> dict[str, Any]:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "list_reports"):
            return {"ok": False, "error": "深度报告模块不可用", "reports": [], "jobs": []}
        return {
            "ok": True,
            "reports": module.list_reports(limit=limit),
            "jobs": module.list_jobs() if hasattr(module, "list_jobs") else [],
        }

    def get_deep_report_file(self, report_id: str) -> tuple[Path, dict[str, Any]] | None:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "get_report_html_path"):
            return None
        html_path = module.get_report_html_path(report_id)
        if html_path is None:
            return None
        meta = module.get_report_metadata(report_id) or {"report_id": report_id, "filename": f"{report_id}.html"}
        return html_path, meta

    def delete_deep_report(self, report_id: str) -> dict[str, Any]:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "delete_report"):
            return {"ok": False, "error": "深度报告模块不可用"}
        deleted = bool(module.delete_report(report_id))
        if not deleted:
            return {"ok": False, "error": "报告不存在或已被删除"}
        return {"ok": True, "report_id": report_id}

    def list_deep_report_group_members(self, chat_id: str, *, days: int = 7, limit: int = 60) -> dict[str, Any]:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "list_group_members"):
            return {"ok": False, "error": "深度报告模块不可用", "members": []}
        try:
            numeric_chat_id = int(str(chat_id).strip())
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的群组 ID", "members": []}
        members = module.list_group_members(numeric_chat_id, days=days, limit=limit)
        return {"ok": True, "chat_id": numeric_chat_id, "members": members}

    def start_deep_report_job(
        self,
        *,
        chat_id: str,
        mode: str = "group",
        target_ref: str = "",
        scope_kind: str = "duration",
        days: int | None = None,
        limit: int | None = None,
        question: str = "",
        delivery: str = "admin_only",
    ) -> dict[str, Any]:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "start_admin_job"):
            return {"ok": False, "error": "深度报告模块不可用"}
        try:
            numeric_chat_id = int(str(chat_id).strip())
        except (TypeError, ValueError):
            return {"ok": False, "error": "请先选择有效的目标群聊"}
        if str(mode).strip().lower() == "member" and not str(target_ref or "").strip():
            return {"ok": False, "error": "群友深度档案模式请先选择目标成员或输入 @用户名 / ID"}
        if self.loop is None:
            return {"ok": False, "error": "服务事件循环未就绪，请稍后重试"}
        job = self._call_on_loop(
            lambda: module.start_admin_job(
                chat_id=numeric_chat_id,
                mode=mode,
                target_ref=target_ref,
                scope_kind=scope_kind,
                days=days,
                limit=limit,
                question=question,
                delivery=delivery,
            )
        )
        return {"ok": True, "job": job.to_dict()}

    def resend_deep_report(self, report_id: str, *, delivery: str = "saved_messages") -> dict[str, Any]:
        module = self.modules.get("deep_report")
        if module is None or not hasattr(module, "resend_report"):
            return {"ok": False, "error": "深度报告模块不可用"}
        if self.loop is None:
            return {"ok": False, "error": "服务事件循环未就绪"}
        future = asyncio.run_coroutine_threadsafe(
            module.resend_report(report_id, delivery=delivery),
            self.loop,
        )
        try:
            meta = future.result(timeout=45)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "report": meta}

    def query_magnet_channel_history(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: str = "all",
        query: str = "",
    ) -> dict[str, Any]:
        module = self.modules.get("magnet_import")
        if module is None or not hasattr(module, "query_channel_history"):
            return {
                "items": [],
                "page": 1,
                "page_size": max(1, min(int(page_size or 20), 200)),
                "total": 0,
                "filtered_total": 0,
                "total_pages": 1,
                "status": "all",
                "query": "",
                "counts": {"all": 0, "imported": 0, "skipped": 0, "failed": 0},
                "imported": 0,
                "last_message_id": 0,
                "scanning": False,
                "last": {},
                "history_backfilled": False,
                "history_full_backfilled": False,
            }
        return module.query_channel_history(page=page, page_size=page_size, status=status, query=query)

    def update_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        def _apply() -> tuple[bool, bool, bool]:
            tg_cfg = self.config.telegram
            proxy_cfg = self.config.proxy
            prev_monitored = list(tg_cfg.monitored_groups)
            prev_tg_conn = (
                tg_cfg.enabled,
                tg_cfg.api_id,
                tg_cfg.api_hash,
                tg_cfg.bot_token,
                tg_cfg.session_name,
            )
            prev_tg_proxy = (
                proxy_cfg.enabled,
                proxy_cfg.scheme,
                proxy_cfg.host,
                proxy_cfg.port,
                proxy_cfg.username,
                proxy_cfg.password,
                proxy_cfg.rdns,
                proxy_cfg.apply_to_telegram,
            )

            telegram = values.get("telegram")
            if isinstance(telegram, dict):
                if "monitored_groups" in telegram:
                    groups = telegram["monitored_groups"]
                    if isinstance(groups, list):
                        meta = telegram.get("monitored_group_meta")
                        self.telegram.update_monitored_groups(groups, meta if isinstance(meta, dict) else None)
                if "enabled" in telegram:
                    tg_cfg.enabled = bool(telegram["enabled"])
                if "api_id" in telegram:
                    raw_api_id = telegram.get("api_id")
                    if raw_api_id is None or str(raw_api_id).strip() == "":
                        tg_cfg.api_id = None
                    else:
                        try:
                            parsed_id = int(str(raw_api_id).strip())
                        except ValueError as exc:
                            raise ValueError("Telegram API ID 必须为正整数") from exc
                        if parsed_id <= 0:
                            raise ValueError("Telegram API ID 必须为正整数")
                        tg_cfg.api_id = parsed_id
                if telegram.get("clear_api_hash"):
                    tg_cfg.api_hash = ""
                elif "api_hash" in telegram:
                    raw_hash = str(telegram.get("api_hash") or "").strip()
                    masked_hash = _mask_secret(tg_cfg.api_hash) if tg_cfg.api_hash else ""
                    if raw_hash and raw_hash != masked_hash:
                        tg_cfg.api_hash = raw_hash
                if telegram.get("clear_bot_token"):
                    tg_cfg.bot_token = ""
                elif "bot_token" in telegram:
                    raw_token = str(telegram.get("bot_token") or "").strip()
                    masked_token = _mask_secret(tg_cfg.bot_token) if tg_cfg.bot_token else ""
                    if raw_token and raw_token != masked_token:
                        tg_cfg.bot_token = raw_token
                if "session_name" in telegram:
                    raw_name = str(telegram.get("session_name") or "").strip() or "telegram_bot"
                    if ".." in raw_name or not _SAFE_SESSION_NAME_RE.fullmatch(raw_name):
                        raise ValueError("Session 名称仅允许字母、数字、点、下划线和短横线")
                    tg_cfg.session_name = raw_name

            proxy = values.get("proxy")
            if isinstance(proxy, dict):
                raw_url = str(proxy.get("url") or "").strip()
                parsed_url: dict[str, Any] = parse_proxy_url(raw_url) if raw_url else {}
                new_enabled = bool(proxy.get("enabled", proxy_cfg.enabled))
                new_scheme = normalize_proxy_scheme(parsed_url.get("scheme", proxy.get("scheme", proxy_cfg.scheme)))
                new_host = str(parsed_url.get("host", proxy.get("host", proxy_cfg.host)) or "").strip()
                raw_port = parsed_url.get("port", proxy.get("port", proxy_cfg.port))
                try:
                    new_port = int(raw_port)
                except (TypeError, ValueError) as exc:
                    raise ValueError("代理端口必须为 1~65535 的整数") from exc
                if not (1 <= new_port <= 65535):
                    raise ValueError("代理端口必须为 1~65535 的整数")
                if new_enabled and not new_host:
                    raise ValueError("启用代理时必须填写代理主机地址")
                new_username = str(parsed_url.get("username", proxy.get("username", proxy_cfg.username)) or "").strip()
                if proxy.get("clear_password"):
                    new_password = ""
                elif parsed_url and parsed_url.get("password"):
                    new_password = str(parsed_url["password"])
                elif "password" in proxy:
                    raw_pwd = str(proxy.get("password") or "")
                    masked_pwd = _mask_secret(proxy_cfg.password) if proxy_cfg.password else ""
                    new_password = raw_pwd if (raw_pwd and raw_pwd != masked_pwd) else proxy_cfg.password
                else:
                    new_password = proxy_cfg.password
                new_rdns = bool(parsed_url.get("rdns", proxy.get("rdns", proxy_cfg.rdns)))
                new_apply_tg = bool(proxy.get("apply_to_telegram", proxy_cfg.apply_to_telegram))
                new_apply_http = bool(proxy.get("apply_to_http", proxy_cfg.apply_to_http))
                if "no_proxy" in proxy:
                    raw_no_proxy = proxy.get("no_proxy")
                    if isinstance(raw_no_proxy, str):
                        new_no_proxy = [item.strip() for item in re.split(r"[\s,;]+", raw_no_proxy) if item.strip()]
                    elif isinstance(raw_no_proxy, list):
                        new_no_proxy = [str(item).strip() for item in raw_no_proxy if str(item).strip()]
                    else:
                        new_no_proxy = list(proxy_cfg.no_proxy)
                else:
                    new_no_proxy = list(proxy_cfg.no_proxy)

                proxy_cfg.enabled = new_enabled
                proxy_cfg.scheme = new_scheme
                proxy_cfg.host = new_host
                proxy_cfg.port = new_port
                proxy_cfg.username = new_username
                proxy_cfg.password = new_password
                proxy_cfg.rdns = new_rdns
                proxy_cfg.apply_to_telegram = new_apply_tg
                proxy_cfg.apply_to_http = new_apply_http
                proxy_cfg.no_proxy = new_no_proxy
                set_active_proxy_config(proxy_cfg)

            self.config.save(self.config_path)
            logger.info("Settings updated from admin UI")

            next_tg_conn = (
                tg_cfg.enabled,
                tg_cfg.api_id,
                tg_cfg.api_hash,
                tg_cfg.bot_token,
                tg_cfg.session_name,
            )
            next_tg_proxy = (
                proxy_cfg.enabled,
                proxy_cfg.scheme,
                proxy_cfg.host,
                proxy_cfg.port,
                proxy_cfg.username,
                proxy_cfg.password,
                proxy_cfg.rdns,
                proxy_cfg.apply_to_telegram,
            )
            reconnect_requested = bool(values.get("reconnect_telegram", True))
            needs_reconnect = reconnect_requested and (next_tg_conn != prev_tg_conn or next_tg_proxy != prev_tg_proxy)
            added_monitored = any(item not in prev_monitored for item in tg_cfg.monitored_groups)
            return (
                needs_reconnect,
                bool(self.loop and self.loop.is_running() and self.service_state == "running"),
                added_monitored,
            )

        needs_reconnect, can_reconnect, added_monitored = self._call_on_loop(_apply)
        reconnected = False
        if needs_reconnect and can_reconnect:
            self.telegram_reconnect()
            reconnected = True
        elif added_monitored and can_reconnect and self.telegram.connected and self.loop is not None:
            asyncio.run_coroutine_threadsafe(self.chat_history_backfill.start(), self.loop)
        return {
            "reconnected": reconnected,
            "telegram": self.telegram.status(),
            "settings": self.settings_snapshot(),
        }

    def update_module(self, module_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        return self._call_on_loop(lambda: self._update_module_sync(module_id, values))

    def _update_module_sync(self, module_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        module = self.modules.get(module_id)
        if module is None:
            return None

        if "enabled" in values:
            enabled = bool(values["enabled"])
            module.card.enabled = enabled
            if hasattr(self.config.modules, module_id):
                setattr(self.config.modules, module_id, enabled)
            if module_id == "ai_reply":
                self.config.ai.reply_provider.enabled = enabled
            elif module_id == "ai_image":
                self.config.ai.image_provider.enabled = enabled
            action = module.start if enabled else module.stop
            self._schedule_module_action(module_id, action)

        if "config" in values and isinstance(values["config"], dict):
            module.update_config(values["config"])
            if module_id == "red_packet" and hasattr(module, "config"):
                self.config.red_packet = module.config
            if module_id == "send_red_packet" and hasattr(module, "config"):
                self.config.send_red_packet = module.config
            if module_id == "ai_decrypt" and hasattr(module, "config"):
                self.config.ai_decrypt = module.config
            if module_id == "gif" and hasattr(module, "config"):
                self.config.gif = module.config
            if module_id == "checkin" and hasattr(module, "config"):
                self.config.checkin = module.config
            if module_id == "auto_forward" and hasattr(module, "config"):
                self.config.auto_forward = module.config
            if module_id == "group_moderation" and hasattr(module, "config"):
                self.config.group_moderation = module.config
            if module_id == "chat_history_query" and hasattr(module, "config"):
                self.config.chat_history_query = module.config
            if module_id == "word_cloud" and hasattr(module, "config"):
                self.config.word_cloud = module.config
            if module_id == "user_profile" and hasattr(module, "config"):
                self.config.user_profile = module.config
            if module_id == "chat_summary" and hasattr(module, "config"):
                self.config.chat_summary = module.config
            if module_id == "deep_report" and hasattr(module, "config"):
                self.config.deep_report = module.config
            if module_id == "quote" and hasattr(module, "config"):
                self.config.quote = module.config
            if module_id == "chat_games" and hasattr(module, "config"):
                self.config.chat_games = module.config
            if module_id == "magnet_import" and hasattr(module, "config"):
                self.config.magnet_import = module.config
            if module_id == "rex_widget_sync" and hasattr(module, "config"):
                self.config.rex_widget_sync = module.config
            if module_id == "nono_avatar_sync" and hasattr(module, "config"):
                self.config.nono_avatar_sync = module.config

        self.config.save(self.config_path)
        logger.info("Module updated: %s", module_id)
        return module.card.__dict__

    def export_modules_config(self, module_ids: list[str] | None = None) -> dict[str, Any]:
        return self._call_on_loop(lambda: self._export_modules_config_sync(module_ids))

    def _export_modules_config_sync(self, module_ids: list[str] | None = None) -> dict[str, Any]:
        self._sync_runtime_ai_settings_from_modules()
        wanted = (
            {str(item).strip() for item in module_ids if str(item).strip()}
            if module_ids is not None
            else None
        )
        exported_modules: dict[str, dict[str, Any]] = {}
        for module in self.modules.all():
            module_id = module.card.id
            if module_id not in _EXPORTABLE_MODULE_IDS:
                continue
            if wanted is not None and module_id not in wanted:
                continue
            if module_id == "ai_reply":
                cfg_data = asdict(self.config.ai.reply)
            elif module_id == "ai_image":
                cfg_data = asdict(self.config.ai.image)
            else:
                cfg_data = asdict(getattr(self.config, _MODULE_CONFIG_ATTRS[module_id]))
            for secret_key in _MODULE_SECRET_FIELDS.get(module_id, frozenset()):
                cfg_data.pop(secret_key, None)
            exported_modules[module_id] = {
                "name": module.card.name,
                "enabled": bool(module.card.enabled),
                "config": cfg_data,
            }
        if not exported_modules:
            raise ValueError("至少选择一个有效的功能模块")
        return {
            "format": MODULE_CONFIG_EXPORT_FORMAT,
            "schema_version": MODULE_CONFIG_EXPORT_VERSION,
            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "project": {
                "name": self.config.project_name,
                "version": __version__,
            },
            "excluded": [
                "admin",
                "telegram",
                "proxy",
                "logs",
                "runtime",
                "chat_history",
                "ai.reply_provider",
                "ai.image_provider",
                "module_passwords",
            ],
            "modules": exported_modules,
        }

    def import_modules_config(
        self,
        payload: dict[str, Any],
        *,
        module_ids: list[str] | None = None,
        apply_enabled: bool = True,
    ) -> dict[str, Any]:
        return self._call_on_loop(
            lambda: self._import_modules_config_sync(
                payload,
                module_ids=module_ids,
                apply_enabled=apply_enabled,
            )
        )

    def _import_modules_config_sync(
        self,
        payload: dict[str, Any],
        *,
        module_ids: list[str] | None = None,
        apply_enabled: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("导入内容必须是 JSON 对象")
        fmt = payload.get("format")
        if fmt is not None and str(fmt).strip() != MODULE_CONFIG_EXPORT_FORMAT:
            raise ValueError("不支持的配置文件格式，请使用功能模块导出的 JSON 文件")
        raw_modules = payload.get("modules")
        if not isinstance(raw_modules, dict) or not raw_modules:
            raise ValueError("配置文件中缺少有效的 modules 字段")

        wanted = (
            {str(item).strip() for item in module_ids if str(item).strip()}
            if module_ids is not None
            else None
        )
        registered_map = {m.card.id: m for m in self.modules.all() if m.card.id in _EXPORTABLE_MODULE_IDS}
        ignored = sorted(key for key in raw_modules if key not in registered_map)
        targets: list[tuple[str, Any, dict[str, Any]]] = []
        for module in self.modules.all():
            module_id = module.card.id
            if module_id not in registered_map or module_id not in raw_modules:
                continue
            if wanted is not None and module_id not in wanted:
                continue
            entry = raw_modules[module_id]
            if not isinstance(entry, dict):
                raise ValueError(f"模块 {module_id} 配置格式无效")
            targets.append((module_id, module, entry))

        if not targets:
            raise ValueError("未找到可导入的功能模块")

        ai_targeted = any(module_id in _AI_SUBCONFIG_MODULES for module_id, _, _ in targets)
        previous_ai_enabled: dict[str, bool] = {}
        if ai_targeted:
            self._sync_runtime_ai_settings_from_modules()
            previous_ai_enabled = {
                mid: bool(mod.card.enabled)
                for mid in ("ai_reply", "ai_image")
                if (mod := self.modules.get(mid)) is not None
            }

        imported: list[str] = []
        for module_id, module, entry in targets:
            cfg_in = entry.get("config")
            if module_id == "ai_reply":
                if isinstance(cfg_in, dict):
                    self._update_ai_reply_settings(cfg_in)
                if apply_enabled and "enabled" in entry:
                    self.config.ai.reply_provider.enabled = bool(entry["enabled"])
            elif module_id == "ai_image":
                if isinstance(cfg_in, dict):
                    self._update_ai_image_settings(cfg_in)
                if apply_enabled and "enabled" in entry:
                    self.config.ai.image_provider.enabled = bool(entry["enabled"])
            else:
                if isinstance(cfg_in, dict):
                    cleaned = dict(cfg_in)
                    for secret_key in _MODULE_SECRET_FIELDS.get(module_id, frozenset()):
                        if not str(cleaned.get(secret_key) or "").strip():
                            cleaned.pop(secret_key, None)
                    module.update_config(cleaned)
                    if hasattr(module, "config"):
                        setattr(self.config, _MODULE_CONFIG_ATTRS[module_id], module.config)
                if apply_enabled and "enabled" in entry:
                    enabled = bool(entry["enabled"])
                    changed = bool(module.card.enabled) != enabled
                    module.card.enabled = enabled
                    if hasattr(self.config.modules, module_id):
                        setattr(self.config.modules, module_id, enabled)
                    if changed:
                        self._schedule_module_action(module_id, module.start if enabled else module.stop)
            imported.append(module_id)

        if ai_targeted:
            self._sync_ai_module_cards()
            self._apply_ai_module_runtime_changes(previous_ai_enabled)

        self.config.save(self.config_path)
        logger.info("Modules config imported: modules=%s apply_enabled=%s", imported, apply_enabled)
        return {
            "imported": imported,
            "ignored": ignored,
            "apply_enabled": bool(apply_enabled),
            "modules": self.modules.cards(),
            "ai": self.ai_snapshot(),
        }

    def _public_ai_provider(self, provider: AIProviderConfig) -> dict[str, Any]:
        data = asdict(provider)
        data["has_api_key"] = bool(provider.api_key)
        data["api_key"] = ""
        return data

    def _update_provider(self, provider: AIProviderConfig, values: Any) -> None:
        if not isinstance(values, dict):
            return
        for key in ("name", "provider_type", "base_url", "model"):
            if key in values:
                setattr(provider, key, str(values.get(key) or ""))
        if "enabled" in values:
            provider.enabled = bool(values["enabled"])
        if "api_key" in values and str(values.get("api_key") or "").strip():
            provider.api_key = str(values["api_key"]).strip()

    def _sync_ai_module_cards(self) -> None:
        self.config.modules.ai_reply = self.config.ai.reply_provider.enabled
        self.config.modules.ai_image = self.config.ai.image_provider.enabled
        reply = self.modules.get("ai_reply")
        if reply:
            reply.card.enabled = self.config.ai.reply_provider.enabled
            if hasattr(reply, "update_config"):
                reply.update_config({"reply": asdict(self.config.ai.reply)})
            reply.card.config.update(
                {
                    "provider": self.config.ai.reply_provider.name,
                    "provider_type": self.config.ai.reply_provider.provider_type,
                    "model": self.config.ai.reply_provider.model,
                    "base_url": self.config.ai.reply_provider.base_url,
                    "reply": asdict(self.config.ai.reply),
                }
            )
            if hasattr(reply, "_sync_card_config"):
                reply._sync_card_config()
        image = self.modules.get("ai_image")
        if image:
            image.card.enabled = self.config.ai.image_provider.enabled
            if hasattr(image, "update_config"):
                image.update_config({"image": asdict(self.config.ai.image)})
            image.card.config.update(
                {
                    "provider": self.config.ai.image_provider.name,
                    "provider_type": self.config.ai.image_provider.provider_type,
                    "model": self.config.ai.image_provider.model,
                    "base_url": self.config.ai.image_provider.base_url,
                    "image": asdict(self.config.ai.image),
                }
            )
            if hasattr(image, "_sync_card_config"):
                image._sync_card_config()
        decrypt = self.modules.get("ai_decrypt")
        if decrypt and hasattr(decrypt, "_sync_card_config"):
            decrypt._sync_card_config()

    def _sync_runtime_ai_settings_from_modules(self) -> None:
        reply = self.modules.get("ai_reply")
        if reply and hasattr(reply, "reload_runtime_settings"):
            reply.reload_runtime_settings()
        image = self.modules.get("ai_image")
        if image and hasattr(image, "reload_runtime_settings"):
            image.reload_runtime_settings()

    def _update_ai_reply_settings(self, values: dict[str, Any]) -> None:
        for key in ("system_prompt", "reasoning_effort", "image_detail", "settings_store"):
            if key in values:
                setattr(self.config.ai.reply, key, str(values.get(key) or ""))
        for key in ("command_prefixes", "wake_words", "reply_triggers", "message_info_command_prefixes"):
            if isinstance(values.get(key), list):
                setattr(self.config.ai.reply, key, [str(item).strip() for item in values[key] if str(item).strip()])
        for key in ("context_limit", "max_tokens"):
            if key in values and values.get(key) is not None and values.get(key) != "":
                parsed_int = int(values[key])
                if parsed_int < 0:
                    raise ValueError(f"{key} 不能为负数")
                setattr(self.config.ai.reply, key, parsed_int)
        if "timeout_seconds" in values and values.get("timeout_seconds") is not None and values.get("timeout_seconds") != "":
            parsed_float = float(values["timeout_seconds"])
            if not math.isfinite(parsed_float):
                raise ValueError("timeout_seconds 必须为有限数字")
            self.config.ai.reply.timeout_seconds = max(5.0, min(parsed_float, 600.0))
        for key in ("reasoning_summary", "web_search", "message_info_enabled"):
            if key in values:
                setattr(self.config.ai.reply, key, bool(values[key]))

    def _update_ai_image_settings(self, values: dict[str, Any]) -> None:
        for key in ("size", "ratio", "quality", "send_mode", "output_dir", "settings_store"):
            if key in values:
                setattr(self.config.ai.image, key, str(values.get(key) or ""))
        for key in ("command_prefixes", "size_commands", "ratio_commands", "send_mode_commands", "model_commands"):
            if isinstance(values.get(key), list):
                setattr(self.config.ai.image, key, [str(item).strip() for item in values[key] if str(item).strip()])
        if "timeout_seconds" in values and values.get("timeout_seconds") is not None and values.get("timeout_seconds") != "":
            parsed = float(values["timeout_seconds"])
            if not math.isfinite(parsed):
                raise ValueError("timeout_seconds 必须为有限数字")
            self.config.ai.image.timeout_seconds = max(5.0, min(parsed, 600.0))

    def _apply_ai_module_runtime_changes(self, previous_enabled: dict[str, bool]) -> None:
        if not self.loop or self.service_state != "running":
            return
        for module_id, was_enabled in previous_enabled.items():
            module = self.modules.get(module_id)
            if module is None or bool(module.card.enabled) == was_enabled:
                continue
            action = module.start if module.card.enabled else module.stop
            self._schedule_module_action(module_id, action)

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
            if sig is None:
                continue
            try:
                loop.add_signal_handler(sig, lambda: asyncio.create_task(self.shutdown()))
            except NotImplementedError:
                pass


def _is_numeric_id(value: str) -> bool:
    cleaned = str(value or "").strip()
    return bool(cleaned) and (cleaned.isdigit() or (cleaned.startswith("-") and cleaned[1:].isdigit()))


def _replace_chat_id_in_list(items: list[str], old_chat_id: str, new_chat_id: str) -> tuple[list[str], bool]:
    updated: list[str] = []
    replaced = False
    for raw in items:
        cleaned = str(raw or "").strip()
        if not cleaned:
            continue
        if cleaned == old_chat_id:
            replaced = True
            target = new_chat_id
        else:
            target = cleaned
        if target not in updated:
            updated.append(target)
    return updated, replaced


def _log_task_error(module_id: str, future: Any, notifications: NotificationCenter | None = None) -> None:
    try:
        exc = future.exception()
    except Exception:
        return
    if exc is not None:
        if notifications is not None:
            notifications.record_module_error(
                module_id,
                str(exc) or type(exc).__name__,
                title="模块启停失败",
            )
        logger.error("Module lifecycle action failed: %s", module_id, exc_info=exc)
