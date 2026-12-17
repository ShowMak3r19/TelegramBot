from __future__ import annotations

import asyncio
import base64
import html
import logging
import re
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from telegram_bot.config import ProxyConfig, TelegramConfig
from telegram_bot.shared.net import build_telethon_proxy

logger = logging.getLogger(__name__)
MessageCallback = Callable[[Any], Awaitable[None]]
_PROGRAMMATIC_MESSAGE_HISTORY_LIMIT = 1024
_TRACKED_CLIENT_METHODS = ("send_message", "send_file", "forward_messages", "edit_message")
# Telethon 自动重连 5 次失败后会彻底断开且不再重试，由看门狗兜底
_WATCHDOG_INTERVAL_SECONDS = 30.0
_QR_MAX_REFRESH_ROUNDS = 6
_CONNECT_TIMEOUT_SECONDS = 20.0
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class _PendingProgrammaticOperation:
    token: int
    method_name: str
    target: str | None
    text: str | None
    plain_text: str | None = None


class ProgrammaticMessageTracker:
    """Tracks outgoing messages created through Telegram client APIs."""

    def __init__(self, history_limit: int = _PROGRAMMATIC_MESSAGE_HISTORY_LIMIT) -> None:
        self.history_limit = max(1, history_limit)
        self._keys: set[tuple[str, str]] = set()
        self._history: deque[tuple[str, str]] = deque()
        self._pending: dict[int, _PendingProgrammaticOperation] = {}
        self._next_token = 0

    def begin(self, method_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> int:
        self._next_token += 1
        target = _operation_target(args, kwargs)
        text = _operation_text(method_name, args, kwargs)
        plain_text = _plain_operation_text(text, kwargs.get("parse_mode"))
        self._pending[self._next_token] = _PendingProgrammaticOperation(
            self._next_token,
            method_name,
            target,
            text,
            plain_text,
        )
        return self._next_token

    def finish(self, token: int, result: Any) -> None:
        pending = self._pending.pop(token, None)
        if pending is not None:
            self._remember_result(result, pending.target)

    def cancel(self, token: int) -> None:
        self._pending.pop(token, None)

    def is_programmatic(self, message: Any) -> bool:
        key = _message_key(message)
        if key is not None and key in self._keys:
            return True

        chat_id = _message_chat_id(message)
        text = _message_text(message)
        for pending in self._pending.values():
            if pending.target is not None and chat_id != pending.target:
                continue
            if not _pending_operation_matches_message(pending, message, text):
                continue
            if key is not None:
                self._remember(key)
            return True
        return False

    def _remember_result(self, result: Any, fallback_chat_id: str | None) -> None:
        if isinstance(result, (list, tuple)):
            for item in result:
                self._remember_result(item, fallback_chat_id)
            return
        message_id = getattr(result, "id", None)
        if message_id is None:
            return
        chat_id = _message_chat_id(result) or fallback_chat_id
        if chat_id is not None:
            self._remember((chat_id, str(message_id)))

    def _remember(self, key: tuple[str, str]) -> None:
        if key in self._keys:
            return
        self._keys.add(key)
        self._history.append(key)
        while len(self._history) > self.history_limit:
            self._keys.discard(self._history.popleft())


def render_qr_svg_data_url(content: str) -> str:
    """将文本渲染为离线可用的纯 SVG Data URL，不依赖外部 CDN。"""
    text = str(content or "").strip()
    if not text:
        raise ValueError("二维码内容不能为空")
    try:
        import qrcode
    except ImportError as exc:
        raise RuntimeError("缺少 qrcode 依赖，请重新安装 requirements.txt 后重试") from exc

    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(text)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    commands: list[str] = []
    for y, row in enumerate(matrix):
        x = 0
        while x < size:
            if not row[x]:
                x += 1
                continue
            run_start = x
            while x < size and row[x]:
                x += 1
            commands.append(f"M{run_start} {y}h{x - run_start}v1h-{x - run_start}z")
    path_data = "".join(commands)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="280" height="280" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path fill="#111111" d="{path_data}"/>'
        f"</svg>"
    )
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


class TelegramAdapter:
    def __init__(
        self,
        config: TelegramConfig,
        project_root: Path,
        callback: MessageCallback,
        proxy_config: ProxyConfig | None = None,
        deleted_callback: MessageCallback | None = None,
        chat_action_callback: MessageCallback | None = None,
        chat_migration_callback: Callable[[str, str, str], Awaitable[None]] | None = None,
        chat_meta_update_callback: Callable[[str, str, str], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.project_root = project_root
        self.callback = callback
        self.deleted_callback = deleted_callback
        self.chat_action_callback = chat_action_callback
        self.chat_migration_callback = chat_migration_callback
        self.chat_meta_update_callback = chat_meta_update_callback
        self.proxy_config = proxy_config
        self.client: Any | None = None
        self._programmatic_messages = ProgrammaticMessageTracker()
        self.connected = False
        self.auth_state = "disabled"
        self.account: dict[str, Any] | None = None
        self.last_error = ""
        self.watchdog_interval = _WATCHDOG_INTERVAL_SECONDS
        self._watchdog_task: asyncio.Task[Any] | None = None
        self._reconnect_listeners: list[Callable[[], Any]] = []
        self._authorized_listeners: list[Callable[[], Any]] = []
        # 测试可注入自定义客户端构造器，避免单元测试依赖真实 Telethon 网络。
        self._client_factory: Callable[..., Any] | None = None
        self._qr_lock: asyncio.Lock | None = None
        self._qr_state = "idle"
        self._qr_url = ""
        self._qr_image = ""
        self._qr_expires_at = 0.0
        self._qr_version = 0
        self._qr_error = ""
        self._qr_password_hint = ""
        self._qr_client: Any | None = None
        self._qr_task: asyncio.Task[Any] | None = None
        self._qr_generation = 0
        self._monitored_cache_key: tuple[str, ...] | None = None
        self._monitored_id_set: frozenset[str] = frozenset()
        self._monitored_username_set: frozenset[str] = frozenset()
        self._seen_migrations: set[tuple[str, str]] = set()

    def add_reconnect_listener(self, listener: Callable[[], Any]) -> None:
        """看门狗重连成功后回调（断线期间的消息不会自动补发，需要的模块自行补漏）。"""
        self._reconnect_listeners.append(listener)

    def add_authorized_listener(self, listener: Callable[[], Any]) -> None:
        """扫码或两步验证登录成功并上线后回调。"""
        self._authorized_listeners.append(listener)

    def set_deleted_callback(self, callback: MessageCallback | None) -> None:
        """设置消息删除事件（MessageDeleted）回调，用于防撤回记录。"""
        self.deleted_callback = callback

    def set_chat_action_callback(self, callback: MessageCallback | None) -> None:
        """设置群成员变动事件（ChatAction）回调，用于新成员入群检测。"""
        self.chat_action_callback = callback

    def _get_qr_lock(self) -> asyncio.Lock:
        if self._qr_lock is None:
            self._qr_lock = asyncio.Lock()
        return self._qr_lock

    def _session_base_path(self) -> Path:
        session_dir = Path(self.config.session_dir)
        if not session_dir.is_absolute():
            session_dir = self.project_root / session_dir
        session_dir.mkdir(parents=True, exist_ok=True)
        return session_dir / self.config.session_name

    def _build_client(self) -> tuple[Any, Any]:
        telethon_proxy = build_telethon_proxy(self.proxy_config)
        session_path = self._session_base_path()

        if self._client_factory is not None:
            client = self._client_factory(
                str(session_path),
                int(self.config.api_id),  # type: ignore[arg-type]
                self.config.api_hash,
                proxy=telethon_proxy,
            )
            return client, None

        try:
            import telethon
            from telethon import TelegramClient, events
        except ImportError as exc:
            raise RuntimeError(f"Telethon 未安装：{exc}") from exc

        if telethon_proxy is not None:
            _ensure_telethon_proxy_backend()

        rich_messages_available = hasattr(getattr(telethon, "types", None), "InputRichMessageMarkdown")
        logger.info(
            "Telethon runtime loaded: version=%s rich_messages=%s proxy=%s",
            getattr(telethon, "__version__", "unknown"),
            rich_messages_available,
            f"{telethon_proxy['proxy_type']}://{telethon_proxy['addr']}:{telethon_proxy['port']}"
            if telethon_proxy
            else "direct",
        )
        if not rich_messages_available:
            logger.warning(
                "Telegram Rich Messages are unavailable in this Telethon runtime. "
                "Run ./nas-conda-setup.sh and restart the process."
            )

        kwargs: dict[str, Any] = {}
        if telethon_proxy is not None:
            kwargs["proxy"] = telethon_proxy
        client = TelegramClient(str(session_path), int(self.config.api_id), self.config.api_hash, **kwargs)  # type: ignore[arg-type]
        return client, events

    def _attach_handlers(self, client: Any, events_mod: Any) -> None:
        if getattr(client, "_tgbot_handlers_attached", False):
            return
        self.client = client
        self._install_programmatic_message_tracking()
        if events_mod is None:
            try:
                from telethon import events as events_mod
            except ImportError:
                events_mod = None
        if events_mod is not None and hasattr(client, "on"):
            @client.on(events_mod.NewMessage)
            async def _on_message(event: Any) -> None:
                await self._handle_monitored_event(event, "message")

            @client.on(events_mod.MessageEdited)
            async def _on_message_edited(event: Any) -> None:
                try:
                    setattr(event, "_tgbot_edited", True)
                except Exception:
                    pass
                await self._handle_monitored_event(event, "edited message")

            if hasattr(events_mod, "MessageDeleted"):
                @client.on(events_mod.MessageDeleted)
                async def _on_message_deleted(event: Any) -> None:
                    await self._handle_deleted_event(event)

            if hasattr(events_mod, "ChatAction"):
                @client.on(events_mod.ChatAction)
                async def _on_chat_action(event: Any) -> None:
                    await self._handle_chat_action_event(event)

            if hasattr(events_mod, "Raw"):
                @client.on(events_mod.Raw)
                async def _on_raw_update(update: Any) -> None:
                    await self._handle_raw_update(update)
        try:
            setattr(client, "_tgbot_handlers_attached", True)
        except Exception:
            pass

    async def _activate_authorized_client(self, client: Any, events_mod: Any = None) -> None:
        self._attach_handlers(client, events_mod)
        me = None
        if hasattr(client, "get_me"):
            try:
                me = await asyncio.wait_for(client.get_me(), timeout=15.0)
            except Exception as exc:
                logger.warning("Failed to fetch Telegram account info: %s", exc)
        self.account = _summarize_account(me)
        self.connected = True
        self.auth_state = "authorized"
        self.last_error = ""
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._watchdog())
        logger.info(
            "Telegram adapter connected (account=%s)",
            self.account.get("display_name") if self.account else "unknown",
        )

    async def start(self) -> None:
        if not self.config.enabled:
            self.connected = False
            self.auth_state = "disabled"
            self.account = None
            self.last_error = ""
            logger.info("Telegram adapter disabled by config")
            return
        if not self.config.api_id or not self.config.api_hash:
            self.connected = False
            self.auth_state = "unconfigured"
            self.account = None
            self.last_error = "Telegram api_id/api_hash 尚未配置"
            logger.warning(self.last_error)
            return

        self.auth_state = "connecting"
        self.last_error = ""
        try:
            client, events_mod = self._build_client()
        except Exception as exc:
            self.connected = False
            self.auth_state = "error"
            self.account = None
            self.last_error = str(exc)
            logger.error("Failed to create Telegram client: %s", exc)
            return

        if self.config.bot_token:
            try:
                await asyncio.wait_for(client.start(bot_token=self.config.bot_token), timeout=25.0)
                await self._activate_authorized_client(client, events_mod)
            except Exception as exc:
                await _safe_disconnect(client)
                self.client = None
                self.connected = False
                self.auth_state = "error"
                self.account = None
                self.last_error = f"Telegram Bot 登录失败：{exc}"
                logger.warning("Telegram bot start failed: %s", exc)
            return

        try:
            await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT_SECONDS)
        except Exception as exc:
            await _safe_disconnect(client)
            self.client = None
            self.connected = False
            self.auth_state = "error"
            self.account = None
            self.last_error = f"连接 Telegram 失败（如无透明代理，请先配置网络代理）：{exc}"
            logger.warning("Telegram connect failed: %s", exc)
            return

        try:
            authorized = bool(await asyncio.wait_for(client.is_user_authorized(), timeout=15.0))
        except Exception as exc:
            await _safe_disconnect(client)
            self.client = None
            self.connected = False
            self.auth_state = "error"
            self.account = None
            self.last_error = f"检查 Telegram 登录态失败：{exc}"
            logger.warning("Telegram authorization check failed: %s", exc)
            return

        if not authorized:
            # 容器/后台模式下绝不阻塞在命令行 input()，留待用户在 Web 界面扫码登录。
            await _safe_disconnect(client)
            self.client = None
            self.connected = False
            self.auth_state = "needs_login"
            self.account = None
            self.last_error = "Telegram 账号尚未登录，请在「系统配置 → Telegram 账号与登录」中扫码登录"
            logger.warning("Telegram session is not authorized yet; waiting for Web QR login")
            return

        await self._activate_authorized_client(client, events_mod)

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(self.watchdog_interval)
            if self.client is None or self.client.is_connected():
                continue
            if self.connected:
                logger.warning("Telegram connection lost; watchdog will reconnect")
            self.connected = False
            try:
                await self.client.connect()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"Reconnect failed: {exc}"
                logger.warning("Telegram watchdog reconnect failed: %s", exc)
                continue
            if not self.client.is_connected():
                continue
            self.connected = True
            self.auth_state = "authorized"
            self.last_error = ""
            logger.info("Telegram adapter reconnected by watchdog")
            await self._notify_listeners(self._reconnect_listeners, "reconnect")

    async def _notify_listeners(self, listeners: list[Callable[[], Any]], label: str) -> None:
        for listener in list(listeners):
            try:
                result = listener()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("Telegram %s listener failed", label)

    async def _handle_monitored_event(self, event: Any, event_name: str) -> None:
        if self._should_monitor(event):
            self._log_monitored_message(event, event_name)
            await self.callback(event)

    async def _handle_deleted_event(self, event: Any) -> None:
        if self.deleted_callback is None:
            return
        chat_id = getattr(event, "chat_id", None)
        if chat_id is not None:
            if not self._should_monitor(event):
                return
        else:
            id_set, username_set = self._monitored_group_sets()
            if id_set and not username_set and all(item.startswith("-100") for item in id_set):
                # 仅监控超级群时，无 chat_id 的 UpdateDeleteMessages 必然来自普通群/私聊，直接跳过
                return
        deleted_ids = getattr(event, "deleted_ids", None) or []
        if not deleted_ids:
            return
        logger.debug(
            "Monitored Telegram message deleted: chat_id=%s count=%s",
            chat_id,
            len(deleted_ids),
        )
        await self.deleted_callback(event)

    async def _handle_chat_action_event(self, event: Any) -> None:
        new_title = str(getattr(event, "new_title", "") or "").strip()
        if new_title and self._should_monitor(event):
            chat_id = _normalise_chat_id(getattr(event, "chat_id", None))
            if chat_id is not None:
                chat = getattr(event, "chat", None)
                username = str(getattr(chat, "username", "") or "").strip() if chat is not None else ""
                await self._notify_chat_meta_update(chat_id, new_title, username)

        if self.chat_action_callback is None:
            return
        if not (bool(getattr(event, "user_joined", False)) or bool(getattr(event, "user_added", False))):
            return
        if not self._should_monitor(event):
            return
        logger.debug(
            "Monitored Telegram join event: chat_id=%s user_joined=%s user_added=%s",
            getattr(event, "chat_id", None),
            bool(getattr(event, "user_joined", False)),
            bool(getattr(event, "user_added", False)),
        )
        await self.chat_action_callback(event)

    async def _handle_raw_update(self, update: Any) -> None:
        message = getattr(update, "message", None)
        if message is None:
            return
        action = getattr(message, "action", None)
        if action is None:
            return
        action_name = type(action).__name__
        if action_name == "MessageActionChatMigrateTo":
            peer = getattr(message, "peer_id", None)
            raw_old = getattr(peer, "chat_id", None)
            if raw_old is None:
                raw_old = getattr(message, "chat_id", None)
            old_chat_id = _format_basic_group_id(raw_old)
            new_chat_id = _format_channel_id(getattr(action, "channel_id", None))
            if old_chat_id and new_chat_id and old_chat_id != new_chat_id:
                await self._notify_chat_migration(old_chat_id, new_chat_id, "")
        elif action_name == "MessageActionChannelMigrateFrom":
            peer = getattr(message, "peer_id", None)
            raw_new = getattr(peer, "channel_id", None)
            if raw_new is None:
                raw_new = getattr(message, "chat_id", None)
            old_chat_id = _format_basic_group_id(getattr(action, "chat_id", None))
            new_chat_id = _format_channel_id(raw_new)
            title = str(getattr(action, "title", "") or "").strip()
            if old_chat_id and new_chat_id and old_chat_id != new_chat_id:
                await self._notify_chat_migration(old_chat_id, new_chat_id, title)

    async def _notify_chat_migration(self, old_chat_id: str, new_chat_id: str, title: str) -> None:
        pair = (old_chat_id, new_chat_id)
        if pair in self._seen_migrations:
            return
        self._seen_migrations.add(pair)
        logger.info("Telegram group migration detected: old_chat_id=%s new_chat_id=%s title=%s", old_chat_id, new_chat_id, title)
        if self.chat_migration_callback is None:
            return
        try:
            await self.chat_migration_callback(old_chat_id, new_chat_id, title)
        except Exception:
            self._seen_migrations.discard(pair)
            logger.exception("Telegram chat migration callback failed: %s -> %s", old_chat_id, new_chat_id)

    async def _notify_chat_meta_update(self, chat_id: str, title: str, username: str) -> None:
        existing = self.config.monitored_group_meta.get(chat_id)
        kind = str(existing.get("kind") or "group").strip() if isinstance(existing, dict) else "group"
        prev_username = str(existing.get("username") or "").strip() if isinstance(existing, dict) else ""
        prev_title = str(existing.get("title") or "").strip() if isinstance(existing, dict) else ""
        resolved_username = username or prev_username
        if prev_title == title and prev_username == resolved_username and chat_id in self.config.monitored_group_meta:
            return
        self.config.monitored_group_meta[chat_id] = {
            "title": title,
            "username": resolved_username,
            "kind": kind,
        }
        logger.info("Monitored Telegram group renamed: chat_id=%s title=%s", chat_id, title)
        if self.chat_meta_update_callback is None:
            return
        try:
            await self.chat_meta_update_callback(chat_id, title, resolved_username)
        except Exception:
            logger.exception("Telegram chat metadata update callback failed: chat_id=%s", chat_id)

    async def stop(self) -> None:
        await self._cleanup_qr_flow()
        await self._stop_active_client()
        logger.info("Telegram adapter stopped")

    async def _stop_active_client(self) -> None:
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            await asyncio.gather(self._watchdog_task, return_exceptions=True)
            self._watchdog_task = None
        if self.client is not None:
            await _safe_disconnect(self.client)
            self.client = None
        self.connected = False

    async def reconnect(self) -> dict[str, Any]:
        """以最新 Telegram 凭据与代理配置热重连，无需重启整个容器。"""
        async with self._get_qr_lock():
            await self._cleanup_qr_flow()
            await self._stop_active_client()
            await self.start()
        if self.connected:
            await self._notify_listeners(self._reconnect_listeners, "reconnect")
        return self.status()

    async def _cleanup_qr_flow(self, *, keep_client: Any = None) -> None:
        self._qr_generation += 1
        task = self._qr_task
        self._qr_task = None
        current_task = asyncio.current_task()
        if task is not None and task is not current_task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        temp_client = self._qr_client
        self._qr_client = None
        if temp_client is not None and temp_client is not self.client and temp_client is not keep_client:
            await _safe_disconnect(temp_client)
        self._qr_url = ""
        self._qr_image = ""
        self._qr_expires_at = 0.0
        self._qr_password_hint = ""

    def qr_login_status(self) -> dict[str, Any]:
        now = time.time()
        expires_in = max(0, int(round(self._qr_expires_at - now))) if self._qr_state == "pending" else 0
        return {
            "state": self._qr_state,
            "qr_image": self._qr_image if self._qr_state == "pending" else "",
            "expires_at": self._qr_expires_at if self._qr_state == "pending" else 0,
            "expires_in": expires_in,
            "version": self._qr_version,
            "error": self._qr_error,
            "password_hint": self._qr_password_hint if self._qr_state == "password_required" else "",
            "account": dict(self.account) if self.account else None,
            "auth_state": self.auth_state,
            "connected": self.connected,
            "proxy_active": bool(build_telethon_proxy(self.proxy_config)),
        }

    async def start_qr_login(self, *, force: bool = False) -> dict[str, Any]:
        """创建二维码登录会话，并在后台事件循环中等待扫码确认。"""
        if not self.config.api_id or not self.config.api_hash:
            raise ValueError("请先填写并保存 Telegram API ID 与 API Hash")
        if str(self.config.bot_token or "").strip():
            raise ValueError("当前配置了 Bot Token，扫码登录仅适用于个人账号，请先清空 Bot Token")

        async with self._get_qr_lock():
            await self._cleanup_qr_flow()
            self._qr_error = ""

            if self.connected and self.client is not None and not force:
                self._qr_state = "authorized"
                return self.qr_login_status()

            # 先断开当前客户端，避免 Telethon SQLite session 文件锁冲突。
            await self._stop_active_client()

            try:
                client, events_mod = self._build_client()
                await asyncio.wait_for(client.connect(), timeout=_CONNECT_TIMEOUT_SECONDS)
            except Exception as exc:
                self._qr_state = "error"
                self._qr_error = f"连接 Telegram 失败（如无透明代理，请先配置网络代理）：{exc}"
                self.auth_state = "error"
                self.last_error = self._qr_error
                raise RuntimeError(self._qr_error) from exc

            try:
                if bool(await asyncio.wait_for(client.is_user_authorized(), timeout=15.0)):
                    await self._activate_authorized_client(client, events_mod)
                    self._qr_state = "authorized"
                    self._qr_error = ""
                    await self._notify_listeners(self._authorized_listeners, "authorized")
                    return self.qr_login_status()

                qr_login = await asyncio.wait_for(client.qr_login(), timeout=20.0)
                qr_image = render_qr_svg_data_url(qr_login.url)
            except Exception as exc:
                await _safe_disconnect(client)
                self._qr_state = "error"
                self._qr_error = f"生成登录二维码失败：{exc}"
                self.last_error = self._qr_error
                raise RuntimeError(self._qr_error) from exc

            self._qr_generation += 1
            generation = self._qr_generation
            self._qr_client = client
            self._qr_url = str(qr_login.url)
            self._qr_image = qr_image
            self._qr_expires_at = _expires_timestamp(getattr(qr_login, "expires", None))
            self._qr_version += 1
            self._qr_state = "pending"
            self._qr_error = ""
            self._qr_password_hint = ""
            self.auth_state = "needs_login"
            self._qr_task = asyncio.create_task(self._wait_qr_login(qr_login, client, events_mod, generation))
            # 让后台任务立即进入 qr_login.wait() 注册 UpdateLoginToken 监听器，避免极速扫码竞态。
            await asyncio.sleep(0)
            return self.qr_login_status()

    async def _wait_qr_login(self, qr_login: Any, client: Any, events_mod: Any, generation: int) -> None:
        try:
            for round_idx in range(_QR_MAX_REFRESH_ROUNDS):
                if generation != self._qr_generation:
                    return
                remaining = self._qr_expires_at - time.time()
                wait_timeout = max(5.0, min(remaining if remaining > 0 else 30.0, 60.0))
                try:
                    await qr_login.wait(timeout=wait_timeout)
                except asyncio.TimeoutError:
                    if generation != self._qr_generation:
                        return
                    if round_idx >= _QR_MAX_REFRESH_ROUNDS - 1:
                        self._qr_state = "expired"
                        self._qr_image = ""
                        self._qr_url = ""
                        self._qr_expires_at = 0.0
                        self._qr_error = "二维码已过期，请点击「刷新二维码」重新生成"
                        self._qr_client = None
                        await _safe_disconnect(client)
                        return
                    try:
                        await asyncio.wait_for(qr_login.recreate(), timeout=15.0)
                        if generation != self._qr_generation:
                            return
                        self._qr_url = str(qr_login.url)
                        self._qr_image = render_qr_svg_data_url(self._qr_url)
                        self._qr_expires_at = _expires_timestamp(getattr(qr_login, "expires", None))
                        self._qr_version += 1
                        self._qr_error = ""
                    except Exception as exc:
                        if generation != self._qr_generation:
                            return
                        self._qr_state = "error"
                        self._qr_image = ""
                        self._qr_error = f"刷新二维码失败：{exc}"
                        self._qr_client = None
                        await _safe_disconnect(client)
                        return
                    continue
                except Exception as exc:
                    if generation != self._qr_generation:
                        return
                    if _is_session_password_needed_error(exc):
                        self._qr_password_hint = await _fetch_password_hint(client)
                        self._qr_state = "password_required"
                        self._qr_image = ""
                        self._qr_url = ""
                        self._qr_expires_at = 0.0
                        self._qr_error = ""
                        logger.info("Telegram QR login scanned; waiting for 2FA password")
                        return
                    self._qr_state = "error"
                    self._qr_image = ""
                    self._qr_url = ""
                    self._qr_error = f"扫码登录失败：{exc}"
                    self._qr_client = None
                    await _safe_disconnect(client)
                    logger.warning("Telegram QR login failed: %s", exc)
                    return

                # 扫码成功，完成激活上线
                await self._finish_qr_authorization(client, events_mod, generation)
                return
        except asyncio.CancelledError:
            raise

    async def _finish_qr_authorization(self, client: Any, events_mod: Any, generation: int) -> None:
        if generation != self._qr_generation:
            await _safe_disconnect(client)
            return
        self._qr_client = None
        self._qr_task = None
        self._qr_url = ""
        self._qr_image = ""
        self._qr_expires_at = 0.0
        self._qr_password_hint = ""
        self._qr_error = ""
        await self._activate_authorized_client(client, events_mod)
        self._qr_state = "authorized"
        await self._notify_listeners(self._authorized_listeners, "authorized")

    async def submit_2fa_password(self, password: str) -> dict[str, Any]:
        """扫码触发两步验证（2FA）后提交云密码完成登录。"""
        pwd = str(password or "")
        if not pwd:
            raise ValueError("请输入 Telegram 两步验证密码")
        async with self._get_qr_lock():
            if self._qr_state != "password_required" or self._qr_client is None:
                raise ValueError("当前没有等待两步验证的扫码会话，请重新生成二维码")
            client = self._qr_client
            generation = self._qr_generation
            try:
                await asyncio.wait_for(client.sign_in(password=pwd), timeout=20.0)
            except Exception as exc:
                if _is_password_invalid_error(exc):
                    self._qr_error = "两步验证密码错误，请核对后重新输入"
                    raise ValueError(self._qr_error) from exc
                self._qr_error = f"两步验证失败：{exc}"
                raise RuntimeError(self._qr_error) from exc

            await self._finish_qr_authorization(client, None, generation)
            return self.qr_login_status()

    async def cancel_qr_login(self) -> dict[str, Any]:
        """取消进行中的扫码登录并清理临时连接。"""
        async with self._get_qr_lock():
            await self._cleanup_qr_flow()
            self._qr_state = "idle"
            self._qr_error = ""
            return self.qr_login_status()

    async def logout(self) -> dict[str, Any]:
        """退出当前 Telegram 登录态并清理本地 session 文件，便于切换账号。"""
        async with self._get_qr_lock():
            await self._cleanup_qr_flow()
            client = self.client
            if self._watchdog_task is not None:
                self._watchdog_task.cancel()
                await asyncio.gather(self._watchdog_task, return_exceptions=True)
                self._watchdog_task = None
            self.client = None
            if client is not None:
                try:
                    if hasattr(client, "is_connected") and not client.is_connected():
                        await asyncio.wait_for(client.connect(), timeout=10.0)
                    if hasattr(client, "log_out"):
                        await asyncio.wait_for(client.log_out(), timeout=15.0)
                except Exception as exc:
                    logger.warning("Telegram log_out failed (will remove local session): %s", exc)
                finally:
                    await _safe_disconnect(client)
            self._remove_local_session_files()
            self.connected = False
            self.account = None
            self.auth_state = "needs_login" if self.config.enabled else "disabled"
            self.last_error = "已退出当前 Telegram 账号，请重新扫码登录"
            self._qr_state = "idle"
            self._qr_error = ""
            logger.info("Telegram account logged out")
            return self.status()

    def _remove_local_session_files(self) -> None:
        base = self._session_base_path()
        for suffix in (".session", ".session-journal", ".session-wal", ".session-shm"):
            candidate = Path(f"{base}{suffix}")
            try:
                if candidate.exists():
                    candidate.unlink()
            except OSError as exc:
                logger.warning("Failed to remove session file %s: %s", candidate, exc)

    async def list_groups(self) -> list[dict[str, Any]]:
        groups, _ = await self.list_groups_with_reconcile_info()
        return groups

    async def list_groups_with_reconcile_info(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not self.client or not self.connected:
            raise RuntimeError("Telegram client is not connected")

        selected = {str(item).strip() for item in self.config.monitored_groups if str(item).strip()}
        dialogs = await self.client.get_dialogs()
        reconcile = self._extract_dialog_reconcile_info(dialogs)
        migrations: dict[str, str] = reconcile["migrations"]
        migrated_selected_targets = {migrations[old_id] for old_id in selected if old_id in migrations}
        effective_selected = selected | migrated_selected_targets

        groups: list[dict[str, Any]] = []
        for dialog in dialogs:
            entity = dialog.entity
            if _is_migrated_or_deactivated_chat(entity):
                continue
            is_group = bool(getattr(dialog, "is_group", False))
            is_channel = bool(getattr(dialog, "is_channel", False))
            megagroup = bool(getattr(entity, "megagroup", False))
            broadcast = bool(getattr(entity, "broadcast", False))
            if not (is_group or megagroup or broadcast):
                continue

            chat_id = _dialog_peer_id(dialog, entity, is_group, is_channel, megagroup, broadcast)
            username = getattr(entity, "username", "") or ""
            targets = {chat_id}
            if username:
                targets.add(username)
                targets.add(f"@{username}")
            groups.append(
                {
                    "id": chat_id,
                    "title": getattr(dialog, "title", "") or chat_id,
                    "username": username,
                    "kind": "channel" if broadcast else "group",
                    "megagroup": megagroup,
                    "broadcast": broadcast,
                    "selected": bool(effective_selected & targets),
                }
            )
        groups.sort(key=lambda item: item["title"].lower())
        return groups, reconcile

    async def inspect_reconcile_info(self) -> dict[str, Any]:
        """Fetch live dialogs and inspect basic-group migrations & latest group metadata."""
        if not self.client or not self.connected:
            return {"migrations": {}, "meta": {}, "username_to_id": {}}
        dialogs = await asyncio.wait_for(self.client.get_dialogs(), timeout=25.0)
        info = self._extract_dialog_reconcile_info(dialogs)
        migrations: dict[str, str] = info["migrations"]
        meta: dict[str, dict[str, str]] = info["meta"]

        # 已从对话列表消失的普通群，兜底用 get_entity 核查是否已迁移为超级群
        for raw_id in list(self.config.monitored_groups):
            cleaned = str(raw_id or "").strip()
            if not _is_basic_group_id(cleaned) or cleaned in migrations:
                continue
            if not hasattr(self.client, "get_entity"):
                continue
            try:
                entity = await asyncio.wait_for(self.client.get_entity(int(cleaned)), timeout=10.0)
            except Exception as exc:
                logger.debug("Failed to inspect monitored basic group %s: %s", cleaned, exc)
                continue
            migrated_to = _entity_migrated_to_chat_id(entity)
            if migrated_to and migrated_to != cleaned:
                migrations[cleaned] = migrated_to
                if migrated_to not in meta:
                    fetched = await self.get_chat_meta(migrated_to)
                    if fetched is not None:
                        meta[migrated_to] = fetched
        return info

    def _extract_dialog_reconcile_info(self, dialogs: Any) -> dict[str, Any]:
        migrations: dict[str, str] = {}
        meta: dict[str, dict[str, str]] = {}
        username_to_id: dict[str, str] = {}
        for dialog in dialogs or ():
            entity = getattr(dialog, "entity", None)
            if entity is None:
                continue
            is_group = bool(getattr(dialog, "is_group", False))
            is_channel = bool(getattr(dialog, "is_channel", False))
            megagroup = bool(getattr(entity, "megagroup", False))
            broadcast = bool(getattr(entity, "broadcast", False))
            if not (is_group or megagroup or broadcast):
                continue
            chat_id = _dialog_peer_id(dialog, entity, is_group, is_channel, megagroup, broadcast)
            if not chat_id:
                continue
            migrated_to = _entity_migrated_to_chat_id(entity)
            if migrated_to and migrated_to != chat_id:
                migrations[chat_id] = migrated_to
            if _is_migrated_or_deactivated_chat(entity):
                continue
            username = str(getattr(entity, "username", "") or "").strip()
            title = str(getattr(dialog, "title", "") or getattr(entity, "title", "") or chat_id).strip()
            kind = "channel" if broadcast else "group"
            meta[chat_id] = {"title": title, "username": username, "kind": kind}
            if username:
                username_to_id[username.lower()] = chat_id
        return {
            "migrations": migrations,
            "meta": meta,
            "username_to_id": username_to_id,
        }

    async def get_chat_meta(self, chat_id: str) -> dict[str, str] | None:
        if not self.client or not self.connected or not hasattr(self.client, "get_entity"):
            return None
        cleaned = str(chat_id or "").strip()
        if not cleaned:
            return None
        entity_arg: Any = int(cleaned) if _looks_like_int(cleaned) else cleaned
        try:
            entity = await asyncio.wait_for(self.client.get_entity(entity_arg), timeout=10.0)
        except Exception:
            return None
        title = str(getattr(entity, "title", "") or "").strip()
        username = str(getattr(entity, "username", "") or "").strip()
        broadcast = bool(getattr(entity, "broadcast", False))
        if not title and not username:
            return None
        return {
            "title": title or cleaned,
            "username": username,
            "kind": "channel" if broadcast else "group",
        }

    async def get_migrated_from_chat_id(self, chat_id: str) -> tuple[str, int] | None:
        """Query ChannelFull to find the basic group ID this supergroup migrated from, if any."""
        if not self.client or not self.connected:
            return None
        cleaned = str(chat_id or "").strip()
        if not cleaned.startswith("-100") or not _looks_like_int(cleaned):
            return None
        if not hasattr(self.client, "get_input_entity") or not callable(self.client):
            return None
        try:
            from telethon.tl.functions.channels import GetFullChannelRequest
        except ImportError:
            return None
        try:
            input_entity = await asyncio.wait_for(self.client.get_input_entity(int(cleaned)), timeout=15.0)
            full = await asyncio.wait_for(self.client(GetFullChannelRequest(input_entity)), timeout=15.0)
        except Exception as exc:
            logger.debug("Failed to query ChannelFull migration source: chat_id=%s err=%s", cleaned, exc)
            return None
        full_chat = getattr(full, "full_chat", None)
        raw_old = getattr(full_chat, "migrated_from_chat_id", None)
        if not raw_old:
            return None
        old_chat_id = _format_basic_group_id(raw_old)
        if not old_chat_id:
            return None
        try:
            max_id = max(0, int(getattr(full_chat, "migrated_from_max_id", 0) or 0))
        except (TypeError, ValueError):
            max_id = 0
        return old_chat_id, max_id

    async def list_targets(self) -> list[dict[str, Any]]:
        if not self.client or not self.connected:
            raise RuntimeError("Telegram client is not connected")

        selected = {str(item).strip() for item in self.config.monitored_groups if str(item).strip()}
        targets: list[dict[str, Any]] = []
        dialogs = await self.client.get_dialogs()
        migrations: dict[str, str] = self._extract_dialog_reconcile_info(dialogs)["migrations"]
        effective_selected = selected | {migrations[old_id] for old_id in selected if old_id in migrations}
        for dialog in dialogs:
            entity = dialog.entity
            if _is_migrated_or_deactivated_chat(entity):
                continue
            is_group = bool(getattr(dialog, "is_group", False))
            is_channel = bool(getattr(dialog, "is_channel", False))
            megagroup = bool(getattr(entity, "megagroup", False))
            broadcast = bool(getattr(entity, "broadcast", False))
            is_bot = bool(getattr(entity, "bot", False))
            if not (is_group or megagroup or broadcast or is_bot):
                continue

            target_id = _dialog_peer_id(dialog, entity, is_group, is_channel, megagroup, broadcast)
            username = getattr(entity, "username", "") or ""
            aliases = {target_id}
            if username:
                aliases.add(username)
                aliases.add(f"@{username}")
            targets.append(
                {
                    "id": target_id,
                    "title": getattr(dialog, "title", "") or username or target_id,
                    "username": username,
                    "kind": "bot" if is_bot else "channel" if broadcast else "group",
                    "selected": bool(effective_selected & aliases),
                }
            )
        targets.sort(key=lambda item: item["title"].lower())
        return targets

    async def send_message(self, target: str, text: str, parse_mode: str | None = None) -> Any:
        if not self.client or not self.connected:
            raise RuntimeError("Telegram client is not connected")
        entity: Any = target.strip()
        if _looks_like_int(entity):
            entity = int(entity)
        message = await self.client.send_message(entity, text, parse_mode=parse_mode)
        logger.info("Telegram message sent: target=%s text=%s", target, _preview_text(text, 120))
        return message

    async def send_file(self, target: str, path: Path, caption: str = "") -> Any:
        if not self.client or not self.connected:
            raise RuntimeError("Telegram client is not connected")
        entity: Any = target.strip()
        if _looks_like_int(entity):
            entity = int(entity)
        message = await self.client.send_file(entity, str(path), caption=caption, force_document=True)
        logger.info("Telegram file sent: target=%s file=%s", target, Path(path).name)
        return message

    async def iter_history_messages(self, target: str, *, min_id: int = 0) -> AsyncIterator[Any]:
        """Yield a chat's history oldest-first, strictly newer than ``min_id``."""
        if not self.client or not self.connected:
            raise RuntimeError("Telegram client is not connected")
        entity: Any = target.strip()
        if _looks_like_int(entity):
            entity = int(entity)
        async for message in self.client.iter_messages(
            entity,
            min_id=max(0, int(min_id)),
            reverse=True,
        ):
            yield message

    def is_programmatic_message(self, message: Any) -> bool:
        return self._programmatic_messages.is_programmatic(message)

    def _install_programmatic_message_tracking(self) -> None:
        if self.client is None:
            return
        for method_name in _TRACKED_CLIENT_METHODS:
            original = getattr(self.client, method_name, None)
            if not callable(original):
                continue

            async def tracked_call(
                *args: Any,
                __method_name: str = method_name,
                __original: Callable[..., Awaitable[Any]] = original,
                **kwargs: Any,
            ) -> Any:
                token = self._programmatic_messages.begin(__method_name, args, kwargs)
                try:
                    result = await __original(*args, **kwargs)
                except BaseException:
                    self._programmatic_messages.cancel(token)
                    raise
                self._programmatic_messages.finish(token, result)
                return result

            setattr(self.client, method_name, tracked_call)

    def update_monitored_groups(self, groups: list[str], group_meta: dict[str, Any] | None = None) -> None:
        self.config.monitored_groups = [str(item).strip() for item in groups if str(item).strip()]
        if isinstance(group_meta, dict):
            self.config.monitored_group_meta = _clean_group_meta(group_meta, self.config.monitored_groups)
        logger.info("Telegram monitored groups updated: %s selected", len(self.config.monitored_groups))

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "connected": self.connected,
            "auth_state": self.auth_state,
            "account": dict(self.account) if self.account else None,
            "session_name": self.config.session_name,
            "monitored_groups": self.config.monitored_groups,
            "last_error": self.last_error,
            "proxy_active": bool(build_telethon_proxy(self.proxy_config)),
        }

    def _monitored_group_sets(self) -> tuple[frozenset[str], frozenset[str]]:
        raw_key = tuple(str(item) for item in self.config.monitored_groups)
        if raw_key == self._monitored_cache_key:
            return self._monitored_id_set, self._monitored_username_set
        cleaned = [item.strip() for item in raw_key if item.strip()]
        id_set = frozenset(cleaned)
        username_set = frozenset(item.lstrip("@").lower() for item in cleaned if not _looks_like_int(item))
        self._monitored_cache_key = raw_key
        self._monitored_id_set = id_set
        self._monitored_username_set = username_set
        return id_set, username_set

    def _should_monitor(self, event: Any) -> bool:
        id_set, username_set = self._monitored_group_sets()
        if not id_set:
            return True
        chat_id = str(getattr(event, "chat_id", ""))
        if chat_id in id_set:
            return True
        if not username_set:
            return False
        chat = getattr(event, "chat", None) or getattr(getattr(event, "message", None), "chat", None)
        username = str(getattr(chat, "username", "") or "").strip()
        if username and username.lower() in username_set:
            return True
        return False

    def _log_monitored_message(self, event: Any, event_name: str = "message") -> None:
        message = getattr(event, "message", event)
        chat_id = getattr(event, "chat_id", getattr(message, "chat_id", ""))
        message_id = getattr(message, "id", "")
        sender_id = getattr(message, "sender_id", getattr(event, "sender_id", ""))
        text = _preview_message_text(message)
        has_media = bool(getattr(message, "media", None))
        logger.debug(
            "Monitored Telegram %s: chat_id=%s sender_id=%s message_id=%s out=%s media=%s text=%s",
            event_name,
            chat_id,
            sender_id,
            message_id,
            bool(getattr(message, "out", False)),
            has_media,
            text,
        )


def _ensure_telethon_proxy_backend() -> None:
    for module_name in ("python_socks", "socks"):
        try:
            __import__(module_name)
            return
        except ImportError:
            continue
    raise RuntimeError("启用 Telegram 代理需要安装 python-socks 依赖，请重新构建镜像或安装 requirements.txt")


async def _safe_disconnect(client: Any) -> None:
    if client is None:
        return
    disconnect = getattr(client, "disconnect", None)
    if not callable(disconnect):
        return
    try:
        result = disconnect()
        if asyncio.iscoroutine(result):
            await asyncio.wait_for(result, timeout=8.0)
    except Exception:
        pass


def _summarize_account(me: Any) -> dict[str, Any] | None:
    if me is None:
        return None
    user_id = getattr(me, "id", None)
    first_name = str(getattr(me, "first_name", "") or "").strip()
    last_name = str(getattr(me, "last_name", "") or "").strip()
    username = str(getattr(me, "username", "") or "").strip()
    is_bot = bool(getattr(me, "bot", False))
    full_name = " ".join(part for part in (first_name, last_name) if part).strip()
    display_name = full_name or (f"@{username}" if username else (str(user_id) if user_id is not None else "Telegram 账号"))
    return {
        "id": user_id,
        "username": username,
        "first_name": first_name,
        "last_name": last_name,
        "display_name": display_name,
        "is_bot": is_bot,
    }


def _expires_timestamp(expires: Any) -> float:
    if isinstance(expires, datetime):
        if expires.tzinfo is None:
            return expires.replace(tzinfo=timezone.utc).timestamp()
        return expires.timestamp()
    if isinstance(expires, (int, float)) and expires > 0:
        return float(expires)
    return time.time() + 30.0


def _is_session_password_needed_error(exc: BaseException) -> bool:
    return exc.__class__.__name__ == "SessionPasswordNeededError" or "SESSION_PASSWORD_NEEDED" in str(exc).upper()


def _is_password_invalid_error(exc: BaseException) -> bool:
    name = exc.__class__.__name__
    text = str(exc).upper()
    return name == "PasswordHashInvalidError" or "PASSWORD_HASH_INVALID" in text


async def _fetch_password_hint(client: Any) -> str:
    try:
        from telethon.tl.functions.account import GetPasswordRequest

        info = await asyncio.wait_for(client(GetPasswordRequest()), timeout=8.0)
        return str(getattr(info, "hint", "") or "").strip()
    except Exception:
        return ""


def _preview_message_text(message: Any, limit: int = 240) -> str:
    text = str(getattr(message, "raw_text", getattr(message, "message", "")) or "")
    return _preview_text(text, limit) or "[no text]"


def _preview_text(text: str, limit: int = 240) -> str:
    text = " ".join(text.split())
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _clean_group_meta(group_meta: dict[str, Any], selected_groups: list[str]) -> dict[str, dict[str, str]]:
    selected = {str(item).strip() for item in selected_groups if str(item).strip()}
    cleaned: dict[str, dict[str, str]] = {}
    for group_id in selected:
        raw = group_meta.get(group_id)
        if not isinstance(raw, dict):
            continue
        cleaned[group_id] = {
            "title": str(raw.get("title") or group_id).strip(),
            "username": str(raw.get("username") or "").strip(),
            "kind": str(raw.get("kind") or "group").strip(),
        }
    return cleaned


def _looks_like_int(value: str) -> bool:
    return value.startswith("-") and value[1:].isdigit() or value.isdigit()


def _is_basic_group_id(value: str) -> bool:
    cleaned = str(value or "").strip()
    return cleaned.startswith("-") and not cleaned.startswith("-100") and cleaned[1:].isdigit()


def _format_basic_group_id(raw: Any) -> str | None:
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        numeric = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if numeric == 0:
        return None
    if str(numeric).startswith("-100"):
        return None
    return f"-{abs(numeric)}"


def _format_channel_id(raw: Any) -> str | None:
    if isinstance(raw, bool) or raw is None:
        return None
    cleaned = str(raw).strip()
    if cleaned.startswith("-100") and cleaned[4:].isdigit():
        return cleaned
    try:
        numeric = int(cleaned)
    except (TypeError, ValueError):
        return None
    if numeric == 0:
        return None
    return f"-100{abs(numeric)}"


def _entity_migrated_to_chat_id(entity: Any) -> str | None:
    migrated_to = getattr(entity, "migrated_to", None)
    if migrated_to is None:
        return None
    channel_id = getattr(migrated_to, "channel_id", None)
    if channel_id is None:
        return None
    return _format_channel_id(channel_id)


def _is_migrated_or_deactivated_chat(entity: Any) -> bool:
    return bool(getattr(entity, "deactivated", False)) or (_entity_migrated_to_chat_id(entity) is not None)


def _operation_target(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    target = args[0] if args else kwargs.get("entity")
    return _normalise_chat_id(target)


def _operation_text(method_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> str | None:
    value: Any = None
    if method_name == "send_message":
        value = args[1] if len(args) > 1 else kwargs.get("message")
    elif method_name == "send_file":
        value = kwargs.get("caption")
    elif method_name == "edit_message":
        value = args[2] if len(args) > 2 else kwargs.get("text")
    if value is None or not isinstance(value, str):
        return None
    return value


def _message_key(message: Any) -> tuple[str, str] | None:
    chat_id = _message_chat_id(message)
    message_id = getattr(message, "id", None)
    if chat_id is None or message_id is None:
        return None
    return chat_id, str(message_id)


def _message_chat_id(message: Any) -> str | None:
    return _normalise_chat_id(getattr(message, "chat_id", None))


def _message_text(message: Any) -> str:
    return str(getattr(message, "raw_text", getattr(message, "message", "")) or "")


def _dialog_peer_id(
    dialog: Any,
    entity: Any,
    is_group: bool,
    is_channel: bool,
    megagroup: bool,
    broadcast: bool,
) -> str:
    raw = getattr(dialog, "id", None)
    if raw is None:
        raw = getattr(entity, "id", "")
    peer_id = str(raw or "").strip()
    if not peer_id:
        return ""
    if is_channel or megagroup or broadcast:
        if not peer_id.startswith("-100"):
            peer_id = f"-100{peer_id.lstrip('-')}"
    elif is_group and not peer_id.startswith("-"):
        peer_id = f"-{peer_id}"
    return peer_id


def _plain_operation_text(text: str | None, parse_mode: Any) -> str | None:
    if text is None:
        return None
    mode = str(parse_mode or "").strip().lower()
    if mode in {"html", "htm"}:
        return html.unescape(_HTML_TAG_RE.sub("", text))
    return None


def _pending_operation_matches_message(
    pending: _PendingProgrammaticOperation,
    message: Any,
    text: str,
) -> bool:
    candidates = [item for item in (pending.text, pending.plain_text) if item is not None]
    if pending.method_name == "send_file":
        if not candidates or getattr(message, "media", None) is None:
            return False
        return text in candidates
    if pending.method_name == "forward_messages":
        return False
    return bool(candidates) and text in candidates


def _normalise_chat_id(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if _looks_like_int(stripped) else None
    return None
