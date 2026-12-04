from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig


def _http_json(base_url: str, path: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return exc.code, payload


def _start_loop_in_thread() -> tuple[asyncio.AbstractEventLoop, threading.Thread]:
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    ready.wait(timeout=5)
    return loop, thread


def test_admin_settings_and_qr_proxy_endpoints(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.json"
    config = AppConfig()
    config.admin.host = "127.0.0.1"
    config.admin.port = 0
    config.save(config_path)

    app = TelegramBotApplication(config, config_path, project_root=tmp_path)
    loop, loop_thread = _start_loop_in_thread()
    app.loop = loop
    app.service_state = "running"

    class FakeQRLogin:
        url = "tg://login?token=admin-test-token"
        expires = datetime.now(timezone.utc) + timedelta(seconds=30)

        def __init__(self, event: asyncio.Event) -> None:
            self._event = event

        async def wait(self, timeout=None) -> object:
            await self._event.wait()
            return SimpleNamespace(id=555, first_name="Tester", username="tester_tg", bot=False)

    scan_event_holder: list[asyncio.Event] = []
    created_proxies: list[object] = []

    class FakeClient:
        def __init__(self, session_path: str, api_id: int, api_hash: str, proxy=None) -> None:
            created_proxies.append(proxy)
            self._connected = False
            self._authed = False

        def is_connected(self) -> bool:
            return self._connected

        async def connect(self) -> None:
            self._connected = True

        async def disconnect(self) -> None:
            self._connected = False

        async def is_user_authorized(self) -> bool:
            return self._authed

        async def qr_login(self) -> FakeQRLogin:
            ev = asyncio.Event()
            scan_event_holder.append(ev)
            return FakeQRLogin(ev)

        async def get_me(self) -> object:
            return SimpleNamespace(id=555, first_name="Tester", last_name="", username="tester_tg", bot=False)

        async def log_out(self) -> None:
            self._authed = False

    app.telegram._client_factory = FakeClient
    monkeypatch.setattr(
        "telegram_bot.app.test_proxy_connectivity",
        lambda candidate: {
            "ok": True,
            "tcp_ok": True,
            "telegram_ok": True,
            "latency_ms": 42,
            "detail": f"代理可用 {candidate.scheme}://{candidate.host}:{candidate.port}",
        },
    )

    app.admin.start()
    assert app.admin.httpd is not None
    port = app.admin.httpd.server_address[1]
    base_url = f"http://127.0.0.1:{port}"

    try:
        # 1. GET /api/settings exposes telegram/proxy metadata
        code, settings = _http_json(base_url, "/api/settings")
        assert code == 200
        assert settings["telegram"]["has_api_hash"] is False
        assert settings["proxy"]["enabled"] is False
        assert settings["proxy"]["has_password"] is False

        # 2. Invalid session_name or port rejected with 400
        code, bad_resp = _http_json(base_url, "/api/settings", "PUT", {"telegram": {"session_name": "../escape"}})
        assert code == 400
        assert bad_resp["ok"] is False

        code, bad_proxy = _http_json(
            base_url,
            "/api/settings",
            "PUT",
            {"proxy": {"enabled": True, "scheme": "socks5", "host": "127.0.0.1", "port": 70000}},
        )
        assert code == 400
        assert bad_proxy["ok"] is False

        # 3. Save Telegram credentials & Proxy settings via PUT /api/settings
        code, saved = _http_json(
            base_url,
            "/api/settings",
            "PUT",
            {
                "telegram": {"enabled": True, "api_id": 123456, "api_hash": "hash-secret-9999"},
                "proxy": {
                    "enabled": True,
                    "scheme": "socks5",
                    "host": "127.0.0.1",
                    "port": 7890,
                    "username": "u1",
                    "password": "proxy-secret-password",
                    "apply_to_telegram": True,
                    "apply_to_http": False,
                    "no_proxy": [".cn"],
                },
            },
        )
        assert code == 200
        assert saved["ok"] is True
        assert saved["reconnected"] is True
        assert saved["settings"]["telegram"]["has_api_hash"] is True
        assert saved["settings"]["telegram"]["api_hash"] != "hash-secret-9999"
        assert saved["settings"]["proxy"]["has_password"] is True
        assert saved["settings"]["proxy"]["password"] != "proxy-secret-password"
        assert saved["telegram"]["auth_state"] == "needs_login"
        assert created_proxies[-1] == {
            "proxy_type": "socks5",
            "addr": "127.0.0.1",
            "port": 7890,
            "rdns": True,
            "username": "u1",
            "password": "proxy-secret-password",
        }

        # 4. Saving again with blank password preserves saved proxy password
        code, kept = _http_json(
            base_url,
            "/api/settings",
            "PUT",
            {"proxy": {"enabled": True, "scheme": "socks5", "host": "127.0.0.1", "port": 7890, "password": ""}},
        )
        assert code == 200
        assert app.config.proxy.password == "proxy-secret-password"
        assert kept["settings"]["proxy"]["has_password"] is True

        # 5. Proxy test endpoint uses submitted values + saved secret
        code, probe = _http_json(
            base_url,
            "/api/proxy/test",
            "POST",
            {"proxy": {"scheme": "http", "host": "127.0.0.1", "port": 7891}},
        )
        assert code == 200
        assert probe["ok"] is True
        assert "http://127.0.0.1:7891" in probe["detail"]

        # 6. QR start -> poll -> scan -> authorized -> logout
        code, started = _http_json(base_url, "/api/telegram/qr/start", "POST", {})
        assert code == 200
        assert started["ok"] is True
        assert started["state"] == "pending"
        assert started["qr_image"].startswith("data:image/svg+xml;base64,")

        loop.call_soon_threadsafe(scan_event_holder[0].set)
        final_status = {}
        for _ in range(50):
            code, final_status = _http_json(base_url, "/api/telegram/qr/status")
            assert code == 200
            if final_status["state"] == "authorized":
                break
            threading.Event().wait(0.02)
        assert final_status["state"] == "authorized"
        assert final_status["connected"] is True
        assert final_status["account"]["username"] == "tester_tg"

        code, logged_out = _http_json(base_url, "/api/telegram/logout", "POST", {})
        assert code == 200
        assert logged_out["ok"] is True
        assert logged_out["telegram"]["connected"] is False

        # 7. Module config export excludes proxy & telegram
        exported = app.export_modules_config(["user_profile"])
        assert "proxy" in exported["excluded"]
        assert "telegram" in exported["excluded"]
    finally:
        fut = asyncio.run_coroutine_threadsafe(app.telegram.stop(), loop)
        fut.result(timeout=5)
        app.admin.stop()
        app.chat_history.close()
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=5)
        loop.close()
