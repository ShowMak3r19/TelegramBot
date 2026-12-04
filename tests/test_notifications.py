from __future__ import annotations

import asyncio
import json
import logging
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig, CheckinTaskConfig
from telegram_bot.shared.contracts import HandlerResult


def _make_app(tmp_dir: str) -> TelegramBotApplication:
    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0
    cfg.telegram.enabled = False
    cfg.modules.ai_reply = False
    cfg.modules.ai_image = False
    cfg.modules.ai_decrypt = False
    cfg.modules.red_packet = False
    cfg.modules.send_red_packet = False
    cfg.modules.gif = False
    cfg.modules.checkin = False
    cfg.modules.auto_forward = False
    cfg.modules.word_cloud = False
    cfg.modules.user_profile = False
    cfg.modules.quote = False
    cfg.modules.chat_games = False
    cfg.modules.magnet_import = False
    cfg.modules.rex_widget_sync = False
    cfg.modules.nono_avatar_sync = False
    config_path = Path(tmp_dir) / "config.json"
    app = TelegramBotApplication(cfg, config_path, Path(tmp_dir))
    app.service_state = "running"
    return app


def test_clean_app_has_zero_notifications() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)
        snap = app.notifications_snapshot()
        assert snap["total_count"] == 0
        assert snap["unread_count"] == 0
        assert snap["items"] == []


def test_live_health_checks_humanize_chinese_and_apply_strict_jump_rules() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)

        # 1. Core service stopped -> actionable jump to serviceMenu
        app.service_state = "stopped"
        snap = app.notifications_snapshot()
        svc_item = next(item for item in snap["items"] if item["id"] == "live:service:stopped")
        assert svc_item["target_view"] == "dashboard"
        assert svc_item["target_section"] == "serviceMenu"
        assert svc_item["target_label"] == "前往启动服务"

        app.service_state = "running"
        assert "live:service:stopped" not in {item["id"] for item in app.notifications_snapshot()["items"]}

        # 2. Telegram needs_login -> settingsTelegramAccountCard
        app.config.telegram.enabled = True
        app.telegram.auth_state = "needs_login"
        app.telegram.connected = False
        app.telegram.last_error = "Telegram 账号尚未登录，请在「系统配置 → Telegram 账号与登录」中扫码登录"
        snap = app.notifications_snapshot()
        tg_item = next(item for item in snap["items"] if item["id"] == "live:telegram:needs_login")
        assert tg_item["severity"] == "warning"
        assert tg_item["target_view"] == "settings"
        assert tg_item["target_section"] == "settingsTelegramAccountCard"

        # 2b. Proxy error when proxy enabled -> settingsProxyCard
        app.config.proxy.enabled = True
        app.telegram.auth_state = "error"
        app.telegram.last_error = "ProxyError: socks5 connection refused"
        snap = app.notifications_snapshot()
        proxy_item = next(item for item in snap["items"] if item["id"] == "live:telegram:error")
        assert proxy_item["target_section"] == "settingsProxyCard"
        assert proxy_item["source_id"] == "proxy"
        assert "ProxyError" not in proxy_item["detail"]
        assert "代理" in proxy_item["detail"]

        # Recover Telegram
        app.telegram.connected = True
        app.telegram.auth_state = "authorized"
        app.telegram.last_error = ""
        assert app.notifications_snapshot()["total_count"] == 0

        # 3. Chat history backfill error -> plain Chinese with group name, NO confusing jump
        app.config.telegram.monitored_group_meta = {"-100009": {"title": "测试交流群"}}
        app.chat_history_backfill.last_error_chat_id = "-100009"
        app.chat_history_backfill.last_error = (
            "The channel specified is private and you lack permission to access it. "
            "(caused by GetHistoryRequest)"
        )
        snap = app.notifications_snapshot()
        bf_item = next(item for item in snap["items"] if item["id"] == "live:chat_history:backfill_error")
        assert bf_item["target_view"] == ""
        assert bf_item["target_section"] == ""
        assert bf_item["target_label"] == ""
        assert "测试交流群" in bf_item["detail"]
        assert "无访问权限" in bf_item["detail"]
        assert "GetHistoryRequest" not in bf_item["detail"]
        app.chat_history_backfill.last_error = ""
        app.chat_history_backfill.last_error_chat_id = ""

        # 4. AI provider incomplete config -> actionable jump to aiServices
        ai_reply = app.modules.get("ai_reply")
        assert ai_reply is not None
        ai_reply.card.enabled = True
        app.config.ai.reply_provider.api_key = ""
        snap = app.notifications_snapshot()
        ai_item = next(item for item in snap["items"] if item["id"] == "live:ai_services:reply_incomplete")
        assert ai_item["target_view"] == "aiServices"
        assert "API Key" in ai_item["detail"]
        ai_reply.card.enabled = False
        assert "live:ai_services:reply_incomplete" not in {item["id"] for item in app.notifications_snapshot()["items"]}

        # 5. Magnet import / Rex / NONO live failures + Chinese wording + clear_all + resurface on new failure
        magnet = app.modules.get("magnet_import")
        assert magnet is not None
        magnet.card.enabled = True
        magnet.config.api_base_url = "https://example.invalid"
        magnet.config.api_username = "demo"
        magnet.config.api_password = "secret"
        magnet.card.metrics = {
            "last": {"status": "failed", "file": "demo.csv", "detail": "HTTP 500 Internal Server Error", "at": "2026-12-04 19:00:00"},
            "channel": {"last": {"status": "failed", "detail": "401 Unauthorized", "at": "2026-12-04 19:01:00"}},
            "channel_export": {"last": {"status": "sent", "detail": "ok"}},
            "avdb": {"last": {"status": "failed", "detail": "Read timed out", "at": "2026-12-04 19:02:00"}},
        }
        snap = app.notifications_snapshot()
        m_items = {item["id"]: item for item in snap["items"] if item["source_id"] == "magnet_import"}
        assert {"live:magnet_import:csv_failed", "live:magnet_import:channel_failed", "live:magnet_import:avdb_failed"} <= set(m_items)
        assert "HTTP 500" not in m_items["live:magnet_import:csv_failed"]["detail"]
        assert "上游服务" in m_items["live:magnet_import:csv_failed"]["detail"]
        assert "认证失败" in m_items["live:magnet_import:channel_failed"]["detail"]
        assert "超时" in m_items["live:magnet_import:avdb_failed"]["detail"]
        assert all(item["target_view"] == "moduleMagnetImport" for item in m_items.values())

        # Mark live issue read -> unread drops, item stays visible
        read_snap = app.mark_notifications_read(notification_id="live:magnet_import:csv_failed")
        csv_item = next(item for item in read_snap["items"] if item["id"] == "live:magnet_import:csv_failed")
        assert csv_item["read"] is True

        # Clear all hides current live items too
        cleared_snap = app.clear_runtime_notifications()
        assert cleared_snap["total_count"] == 0
        assert cleared_snap["unread_count"] == 0

        # New failure timestamp resurfaces as unread
        magnet.card.metrics["last"]["at"] = "2026-12-04 19:05:00"
        resurfaced = next(item for item in app.notifications_snapshot()["items"] if item["id"] == "live:magnet_import:csv_failed")
        assert resurfaced["read"] is False

        # Recovery clears it automatically
        magnet.card.metrics["last"] = {"status": "imported", "file": "demo.csv", "detail": "ok", "at": "2026-12-04 19:06:00"}
        assert "live:magnet_import:csv_failed" not in {item["id"] for item in app.notifications_snapshot()["items"]}
        magnet.card.enabled = False

        # 6. Rex widget sync: configured properly produces zero config warnings; failed surfaces in Chinese
        rex = app.modules.get("rex_widget_sync")
        assert rex is not None
        rex.card.enabled = True
        rex.config.hub_base_url = "https://hub.example.invalid"
        rex.config.hub_password = "demo-password"
        rex.config.channel_chat = "-100002"
        rex.card.metrics = {"last": {"status": "added", "title": "demo.js", "detail": "ok"}, "pending_from": 0}
        assert app.notifications_snapshot()["total_count"] == 0

        rex.card.metrics = {"last": {"status": "failed", "title": "demo.js", "detail": "401 Unauthorized", "at": "2026-12-04 19:10:00"}}
        rex_item = next(item for item in app.notifications_snapshot()["items"] if item["id"] == "live:rex_widget_sync:last_failed")
        assert rex_item["target_view"] == "moduleRexWidgetSync"
        assert "认证失败" in rex_item["detail"]
        rex.card.enabled = False

        # 7. NONO avatar sync: configured properly produces zero config warnings; partial surfaces cleanly
        nono = app.modules.get("nono_avatar_sync")
        assert nono is not None
        nono.card.enabled = True
        nono.config.base_url = "https://nono.example.invalid"
        nono.config.username = "demo"
        nono.config.password = "demo-password"
        nono.card.config["schedule_valid"] = True
        nono.card.metrics = {"last": {"status": "completed", "detail": "done"}}
        assert app.notifications_snapshot()["total_count"] == 0

        nono.card.metrics = {"last": {"status": "partial", "detail": "替换 3 · 失败 2", "at": "2026-12-04 19:12:00"}}
        nono_item = next(item for item in app.notifications_snapshot()["items"] if item["id"] == "live:nono_avatar_sync:partial")
        assert nono_item["severity"] == "warning"
        assert nono_item["target_view"] == "moduleNonoAvatarSync"
        assert "失败 2" in nono_item["detail"]
        nono.card.enabled = False


def test_checkin_send_failure_humanizes_chinese_and_clears_on_success() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)
        checkin = app.modules.get("checkin")
        assert checkin is not None
        checkin.card.enabled = True
        checkin.config.tasks = [
            CheckinTaskConfig(id="t1", name="每日签到", target="-100001", message="/sign", cron="0 9 * * *", enabled=True)
        ]

        should_fail = True

        async def fake_sender(target: str, message: str) -> None:
            if should_fail:
                raise RuntimeError("PeerIdInvalid")

        checkin.set_sender(fake_sender)
        now = datetime(2026, 12, 4, 9, 0, 5).astimezone()
        asyncio.run(checkin._tick(now))

        snap = app.notifications_snapshot()
        item = next(entry for entry in snap["items"] if entry["id"] == "live:checkin:send_failed")
        assert item["target_view"] == "moduleCheckin"
        assert "PeerIdInvalid" not in item["detail"]
        assert "每日签到" in item["detail"]
        assert "不可达" in item["detail"]

        should_fail = False
        asyncio.run(checkin._tick(now))
        assert "live:checkin:send_failed" not in {entry["id"] for entry in app.notifications_snapshot()["items"]}


def test_runtime_incidents_dedupe_chinese_wording_selective_jump_and_log_handler() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)
        ai_reply = app.modules.get("ai_reply")
        assert ai_reply is not None
        ai_reply.card.enabled = True
        app.config.ai.reply_provider.base_url = "https://api.example.invalid/v1"
        app.config.ai.reply_provider.api_key = "sk-test"
        app.config.ai.reply_provider.model = "gpt-test"

        # Rate limit -> Chinese wording, deduplicated, no confusing jump
        first = app.notifications.record_module_error("ai_reply", "HTTP 429 rate limit exceeded req=123456")
        second = app.notifications.record_module_error("ai_reply", "HTTP 429 rate limit exceeded req=987654")
        assert first is not None and second is not None
        assert first["id"] == second["id"]

        snap = app.notifications_snapshot()
        assert snap["runtime_count"] == 1
        item = snap["items"][0]
        assert item["count"] == 2
        assert item["target_view"] == ""
        assert "频率限制" in item["detail"]
        assert "HTTP 429" not in item["detail"]

        # Auth error on AI module -> jumps directly to aiServices
        auth_err = app.notifications.record_module_error("ai_reply", "HTTP 401 invalid_api_key")
        assert auth_err is not None
        assert auth_err["target_view"] == "aiServices"
        assert "认证失败" in auth_err["detail"]

        # Mark all read & recurrence flips unread back
        snap = app.mark_notifications_read(mark_all=True)
        assert snap["unread_count"] == 0
        app.notifications.record_module_error("ai_reply", "HTTP 429 rate limit exceeded req=555555")
        snap = app.notifications_snapshot()
        assert snap["unread_count"] == 1

        # Dismiss removes runtime incident
        app.dismiss_notification(first["id"])
        app.dismiss_notification(auth_err["id"])
        assert app.notifications_snapshot()["total_count"] == 0

        # Error log handler produces plain Chinese without raw English exception text
        quote_mod = app.modules.get("quote")
        assert quote_mod is not None
        quote_mod.card.enabled = True
        quote_mod.config.api_url = "https://quote.example.invalid/generate"

        quote_logger = logging.getLogger("telegram_bot.modules.quote")
        quote_logger.addHandler(app.notifications.log_handler)
        try:
            try:
                raise ConnectionError("Connection refused by upstream")
            except ConnectionError:
                quote_logger.exception("保存贴纸包失败")
        finally:
            quote_logger.removeHandler(app.notifications.log_handler)

        snap = app.notifications_snapshot()
        quote_item = next(entry for entry in snap["items"] if entry["source_id"] == "quote")
        assert quote_item["target_view"] == ""
        assert "网络连接失败" in quote_item["detail"]
        assert "Connection refused" not in quote_item["detail"]

        cleared = app.clear_runtime_notifications()
        assert cleared["total_count"] == 0


def test_admin_notification_http_api_and_status_embedding() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)
        app.admin.start()
        try:
            assert app.admin.httpd is not None
            port = app.admin.httpd.server_address[1]
            base = f"http://127.0.0.1:{port}"

            app.notifications.record_module_error("gif", "ffmpeg exited with code 1")

            def _get(path: str) -> dict:
                with urllib.request.urlopen(f"{base}{path}", timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            def _post(path: str, payload: dict) -> dict:
                data = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            status = _get("/api/status")
            assert status["notifications"]["unread_count"] == 1
            gif_item = status["notifications"]["items"][0]
            assert gif_item["target_view"] == ""
            assert "转码失败" in gif_item["detail"]
            assert "ffmpeg" not in gif_item["detail"]

            direct = _get("/api/notifications")
            assert direct["total_count"] == 1
            nid = direct["items"][0]["id"]

            read_resp = _post("/api/notifications/read", {"id": nid})
            assert read_resp["ok"] is True
            assert read_resp["notifications"]["unread_count"] == 0

            dismiss_resp = _post("/api/notifications/dismiss", {"id": nid})
            assert dismiss_resp["ok"] is True
            assert dismiss_resp["notifications"]["total_count"] == 0

            # Clear endpoint clears both live and runtime items
            app.chat_history_backfill.last_error = "channel specified is private"
            app.notifications.record_module_error("word_cloud", "font file missing")
            assert _get("/api/notifications")["total_count"] == 2
            clear_resp = _post("/api/notifications/clear", {})
            assert clear_resp["ok"] is True
            assert clear_resp["notifications"]["total_count"] == 0
        finally:
            app.admin.stop()


def test_dispatch_failed_result_records_chinese_notification() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = _make_app(tmp)
        rp = app.modules.get("red_packet")
        assert rp is not None
        rp.card.enabled = True

        async def failing_handle(_event: object) -> HandlerResult:
            return HandlerResult.failed("red_packet", "matched template but no passphrase was extracted")

        rp.handle_message = failing_handle  # type: ignore[method-assign]
        asyncio.run(app._on_telegram_message(object()))

        snap = app.notifications_snapshot()
        assert snap["unread_count"] == 1
        item = snap["items"][0]
        assert item["source_id"] == "red_packet"
        # Template extraction failure has clear fix action -> jump to moduleRedPacket
        assert item["target_view"] == "moduleRedPacket"
        assert "口令" in item["detail"]
        assert "matched template" not in item["detail"]
