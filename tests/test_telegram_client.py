from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from datetime import datetime, timedelta, timezone
from telegram_bot.config import ProxyConfig, TelegramConfig
from telegram_bot.telegram.client import ProgrammaticMessageTracker, TelegramAdapter, render_qr_svg_data_url


def test_programmatic_tracker_covers_event_before_send_returns() -> None:
    tracker = ProgrammaticMessageTracker()
    token = tracker.begin("send_message", (-1001, "自动消息"), {})
    outgoing = SimpleNamespace(chat_id=-1001, id=21, raw_text="自动消息")

    assert tracker.is_programmatic(outgoing) is True

    tracker.finish(token, outgoing)

    assert tracker.is_programmatic(outgoing) is True


def test_pending_media_send_without_caption_waits_for_result_id() -> None:
    tracker = ProgrammaticMessageTracker()
    token = tracker.begin("send_file", (-1001, object()), {})

    manual_text = SimpleNamespace(chat_id=-1001, id=22, raw_text="本人消息", media=None)
    automatic_media = SimpleNamespace(chat_id=-1001, id=23, raw_text="", media=object())

    assert tracker.is_programmatic(manual_text) is False
    assert tracker.is_programmatic(automatic_media) is False

    tracker.finish(token, automatic_media)

    assert tracker.is_programmatic(automatic_media) is True


def test_pending_forward_does_not_overmatch_manual_forward() -> None:
    tracker = ProgrammaticMessageTracker()
    tracker.begin("forward_messages", (-1001, object()), {})
    manual_forward = SimpleNamespace(
        chat_id=-1001,
        id=24,
        raw_text="本人转发",
        fwd_from=object(),
    )

    assert tracker.is_programmatic(manual_forward) is False


def test_telegram_adapter_wraps_direct_client_sends_from_feature_modules(tmp_path: Path) -> None:
    class FakeTelegramClient:
        async def send_message(self, chat_id: int, text: str) -> object:
            return SimpleNamespace(chat_id=chat_id, id=31, raw_text=text)

    async def callback(event: object) -> None:
        return None

    adapter = TelegramAdapter(TelegramConfig(), tmp_path, callback)
    adapter.client = FakeTelegramClient()
    adapter._install_programmatic_message_tracking()

    sent = asyncio.run(adapter.client.send_message(-1001, "其他模块消息"))

    assert adapter.is_programmatic_message(sent) is True


def test_telegram_adapter_iterates_history_oldest_first_after_checkpoint(tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    class FakeTelegramClient:
        async def iter_messages(self, entity: int, **kwargs: object):
            captured["entity"] = entity
            captured["kwargs"] = kwargs
            for message_id in (11, 12):
                yield SimpleNamespace(id=message_id)

    async def callback(event: object) -> None:
        return None

    async def collect() -> list[int]:
        adapter = TelegramAdapter(TelegramConfig(), tmp_path, callback)
        adapter.client = FakeTelegramClient()
        adapter.connected = True
        return [
            message.id
            async for message in adapter.iter_history_messages("-100123", min_id=10)
        ]

    assert asyncio.run(collect()) == [11, 12]
    assert captured["entity"] == -100123
    assert captured["kwargs"] == {"min_id": 10, "reverse": True}


def test_watchdog_reconnects_dropped_client_and_notifies_listeners(tmp_path: Path) -> None:
    class FakeClient:
        def __init__(self) -> None:
            self.up = False
            self.connect_calls = 0

        def is_connected(self) -> bool:
            return self.up

        async def connect(self) -> None:
            self.connect_calls += 1
            if self.connect_calls >= 2:  # 第一次重连失败，第二次成功
                self.up = True
            else:
                raise ConnectionError("network down")

        async def disconnect(self) -> None:
            self.up = False

    async def scenario() -> None:
        adapter = TelegramAdapter(TelegramConfig(), tmp_path, lambda event: asyncio.sleep(0))
        adapter.client = FakeClient()
        adapter.connected = True
        adapter.watchdog_interval = 0.01
        calls: list[str] = []
        adapter.add_reconnect_listener(lambda: calls.append("sync"))

        async def async_listener() -> None:
            calls.append("async")

        adapter.add_reconnect_listener(async_listener)
        adapter._watchdog_task = asyncio.create_task(adapter._watchdog())
        for _ in range(100):
            await asyncio.sleep(0.01)
            if calls:
                break
        assert adapter.connected is True
        assert adapter.client.connect_calls == 2
        assert calls == ["sync", "async"]
        await adapter.stop()
        assert adapter._watchdog_task is None

    asyncio.run(scenario())


def test_render_qr_svg_data_url_produces_offline_svg() -> None:
    data_url = render_qr_svg_data_url("tg://login?token=demo-token-123")
    assert data_url.startswith("data:image/svg+xml;base64,")


def test_start_nonblocking_when_session_unauthorized_and_passes_proxy(tmp_path: Path) -> None:
    created: list[dict[str, object]] = []

    class FakeUnauthorizedClient:
        def __init__(self, session_path: str, api_id: int, api_hash: str, proxy=None) -> None:
            created.append({"session": session_path, "api_id": api_id, "api_hash": api_hash, "proxy": proxy})
            self.disconnected = False

        async def connect(self) -> None:
            return None

        async def is_user_authorized(self) -> bool:
            return False

        async def start(self, *args, **kwargs) -> None:
            raise AssertionError("Must not call blocking interactive client.start()")

        async def disconnect(self) -> None:
            self.disconnected = True

    async def scenario() -> None:
        cfg = TelegramConfig(enabled=True, api_id=12345, api_hash="abcdef123456")
        proxy = ProxyConfig(enabled=True, scheme="socks5", host="127.0.0.1", port=7890)
        adapter = TelegramAdapter(cfg, tmp_path, lambda event: asyncio.sleep(0), proxy_config=proxy)
        adapter._client_factory = FakeUnauthorizedClient
        await adapter.start()
        assert adapter.connected is False
        assert adapter.auth_state == "needs_login"
        assert adapter.status()["proxy_active"] is True
        assert created[0]["proxy"] == {
            "proxy_type": "socks5",
            "addr": "127.0.0.1",
            "port": 7890,
            "rdns": True,
        }

    asyncio.run(scenario())


def test_qr_login_success_and_logout(tmp_path: Path) -> None:
    class FakeQRLogin:
        def __init__(self, done_event: asyncio.Event) -> None:
            self._done = done_event
            self.url = "tg://login?token=abc123"
            self.expires = datetime.now(timezone.utc) + timedelta(seconds=30)

        async def wait(self, timeout=None) -> object:
            await self._done.wait()
            return SimpleNamespace(id=777, first_name="Alice", username="alice_tg", bot=False)

    class FakeClient:
        def __init__(self, done_event: asyncio.Event) -> None:
            self._done = done_event
            self.logged_out = False
            self._connected = False

        def is_connected(self) -> bool:
            return self._connected

        async def connect(self) -> None:
            self._connected = True

        async def disconnect(self) -> None:
            self._connected = False

        async def is_user_authorized(self) -> bool:
            return False

        async def qr_login(self) -> FakeQRLogin:
            return FakeQRLogin(self._done)

        async def get_me(self) -> object:
            return SimpleNamespace(id=777, first_name="Alice", last_name="", username="alice_tg", bot=False)

        async def log_out(self) -> None:
            self.logged_out = True

    async def scenario() -> None:
        done_event = asyncio.Event()
        fake_client = FakeClient(done_event)
        authorized_hits: list[str] = []
        cfg = TelegramConfig(enabled=True, api_id=12345, api_hash="abcdef123456")
        adapter = TelegramAdapter(cfg, tmp_path, lambda event: asyncio.sleep(0))
        adapter._client_factory = lambda *args, **kwargs: fake_client
        adapter.add_authorized_listener(lambda: authorized_hits.append("ok"))

        # 预置伪 session 文件以验证 logout 清理
        session_file = tmp_path / "sessions" / "telegram_bot.session"
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_bytes(b"fake-session")

        started = await adapter.start_qr_login()
        assert started["state"] == "pending"
        assert started["qr_image"].startswith("data:image/svg+xml;base64,")

        done_event.set()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if adapter.qr_login_status()["state"] == "authorized":
                break
        status = adapter.qr_login_status()
        assert status["state"] == "authorized"
        assert status["connected"] is True
        assert status["account"]["username"] == "alice_tg"
        assert authorized_hits == ["ok"]

        logged_out = await adapter.logout()
        assert fake_client.logged_out is True
        assert logged_out["connected"] is False
        assert logged_out["account"] is None
        assert not session_file.exists()

    asyncio.run(scenario())


def test_qr_login_2fa_password_flow(tmp_path: Path) -> None:
    class SessionPasswordNeededError(Exception):
        pass

    class PasswordHashInvalidError(Exception):
        pass

    class FakeQRLogin:
        url = "tg://login?token=2fa-token"
        expires = datetime.now(timezone.utc) + timedelta(seconds=30)

        async def wait(self, timeout=None) -> object:
            raise SessionPasswordNeededError("SESSION_PASSWORD_NEEDED")

    class Fake2FAClient:
        def __init__(self) -> None:
            self._connected = False

        def is_connected(self) -> bool:
            return self._connected

        async def connect(self) -> None:
            self._connected = True

        async def disconnect(self) -> None:
            self._connected = False

        async def is_user_authorized(self) -> bool:
            return False

        async def qr_login(self) -> FakeQRLogin:
            return FakeQRLogin()

        async def sign_in(self, *, password: str) -> object:
            if password != "correct-2fa":
                raise PasswordHashInvalidError("PASSWORD_HASH_INVALID")
            return SimpleNamespace(id=888, first_name="Bob", username="bob2fa", bot=False)

        async def get_me(self) -> object:
            return SimpleNamespace(id=888, first_name="Bob", last_name="", username="bob2fa", bot=False)

    async def scenario() -> None:
        fake_client = Fake2FAClient()
        cfg = TelegramConfig(enabled=True, api_id=12345, api_hash="abcdef123456")
        adapter = TelegramAdapter(cfg, tmp_path, lambda event: asyncio.sleep(0))
        adapter._client_factory = lambda *args, **kwargs: fake_client

        await adapter.start_qr_login()
        for _ in range(50):
            await asyncio.sleep(0.01)
            if adapter.qr_login_status()["state"] == "password_required":
                break
        assert adapter.qr_login_status()["state"] == "password_required"

        wrong_raised = False
        try:
            await adapter.submit_2fa_password("wrong")
        except ValueError:
            wrong_raised = True
        assert wrong_raised is True
        assert adapter.qr_login_status()["state"] == "password_required"

        done = await adapter.submit_2fa_password("correct-2fa")
        assert done["state"] == "authorized"
        assert done["connected"] is True
        assert done["account"]["username"] == "bob2fa"
        await adapter.stop()

    asyncio.run(scenario())


def test_raw_migration_events_deduplicate_and_trigger_callback(tmp_path: Path) -> None:
    class MessageActionChatMigrateTo:
        def __init__(self, channel_id: int) -> None:
            self.channel_id = channel_id

    class MessageActionChannelMigrateFrom:
        def __init__(self, title: str, chat_id: int) -> None:
            self.title = title
            self.chat_id = chat_id

    captured: list[tuple[str, str, str]] = []

    async def on_migration(old_id: str, new_id: str, title: str) -> None:
        captured.append((old_id, new_id, title))

    adapter = TelegramAdapter(
        TelegramConfig(monitored_groups=["-500111222"]),
        tmp_path,
        lambda event: asyncio.sleep(0),
        chat_migration_callback=on_migration,
    )

    update_to = SimpleNamespace(
        message=SimpleNamespace(
            peer_id=SimpleNamespace(chat_id=500111222),
            action=MessageActionChatMigrateTo(9998887776),
        )
    )
    update_from = SimpleNamespace(
        message=SimpleNamespace(
            peer_id=SimpleNamespace(channel_id=9998887776),
            action=MessageActionChannelMigrateFrom("Old Title", 500111222),
        )
    )

    async def scenario() -> None:
        await adapter._handle_raw_update(update_to)
        await adapter._handle_raw_update(update_from)

    asyncio.run(scenario())
    assert captured == [("-500111222", "-1009998887776", "")]


def test_chat_action_new_title_updates_monitored_group_meta(tmp_path: Path) -> None:
    updates: list[tuple[str, str, str]] = []

    async def on_meta(chat_id: str, title: str, username: str) -> None:
        updates.append((chat_id, title, username))

    cfg = TelegramConfig(
        monitored_groups=["-100123456"],
        monitored_group_meta={"-100123456": {"title": "旧群名", "username": "old_user", "kind": "group"}},
    )
    adapter = TelegramAdapter(
        cfg,
        tmp_path,
        lambda event: asyncio.sleep(0),
        chat_meta_update_callback=on_meta,
    )
    rename_event = SimpleNamespace(
        chat_id=-100123456,
        new_title="新群名",
        user_joined=False,
        user_added=False,
        chat=SimpleNamespace(username="new_user"),
    )

    asyncio.run(adapter._handle_chat_action_event(rename_event))

    assert cfg.monitored_group_meta["-100123456"] == {
        "title": "新群名",
        "username": "new_user",
        "kind": "group",
    }
    assert updates == [("-100123456", "新群名", "new_user")]


def test_list_groups_skips_migrated_basic_group_and_marks_target_selected(tmp_path: Path) -> None:
    dialogs = [
        SimpleNamespace(
            id=-5001,
            title="旧普通群",
            is_group=True,
            is_channel=False,
            entity=SimpleNamespace(
                id=5001,
                megagroup=False,
                broadcast=False,
                deactivated=True,
                migrated_to=SimpleNamespace(channel_id=9001),
                username="",
            ),
        ),
        SimpleNamespace(
            id=-1009001,
            title="升级后的超级群",
            is_group=True,
            is_channel=True,
            entity=SimpleNamespace(
                id=9001,
                megagroup=True,
                broadcast=False,
                deactivated=False,
                migrated_to=None,
                username="upgraded_chat",
            ),
        ),
    ]

    class FakeClient:
        async def get_dialogs(self):
            return dialogs

    cfg = TelegramConfig(monitored_groups=["-5001"])
    adapter = TelegramAdapter(cfg, tmp_path, lambda event: asyncio.sleep(0))
    adapter.client = FakeClient()
    adapter.connected = True

    groups, reconcile = asyncio.run(adapter.list_groups_with_reconcile_info())
    assert [g["id"] for g in groups] == ["-1009001"]
    assert groups[0]["selected"] is True
    assert groups[0]["title"] == "升级后的超级群"
    assert reconcile["migrations"] == {"-5001": "-1009001"}


def test_application_reconcile_and_realtime_migration_updates_all_group_configs(tmp_path: Path) -> None:
    from telegram_bot.app import TelegramBotApplication
    from telegram_bot.config import AppConfig, CheckinTaskConfig

    config = AppConfig()
    config.chat_history.database_path = str(tmp_path / "chat-history.sqlite3")
    config.telegram.monitored_groups = ["-5001", "-1009001", "@sample_group"]
    config.telegram.monitored_group_meta = {
        "-5001": {"title": "旧普通群", "username": "", "kind": "group"},
        "-1009001": {"title": "旧名字", "username": "", "kind": "group"},
    }
    config.group_moderation.allowed_groups = ["-5001"]
    config.send_red_packet.strict_min_packet_group_ids = ["-5001"]
    config.magnet_import.watch_chats = ["-5001"]
    config.checkin.tasks = [CheckinTaskConfig(id="t1", name="签到", target="-5001", target_title="旧普通群")]

    config_path = tmp_path / "config.json"
    app = TelegramBotApplication(config, config_path, project_root=tmp_path)
    app.telegram.connected = True

    async def fake_inspect() -> dict[str, object]:
        return {
            "migrations": {"-5001": "-1009001"},
            "meta": {
                "-1009001": {"title": "升级改名群", "username": "", "kind": "group"},
                "-1008888": {"title": "样例群", "username": "sample_group", "kind": "group"},
            },
            "username_to_id": {"sample_group": "-1008888"},
        }

    app.telegram.inspect_reconcile_info = fake_inspect  # type: ignore[method-assign]

    changed = asyncio.run(app.reconcile_monitored_groups(trigger_backfill=False))
    assert changed is True
    assert config.telegram.monitored_groups == ["-1009001", "-1008888"]
    assert "-5001" not in config.telegram.monitored_group_meta
    assert config.telegram.monitored_group_meta["-1009001"]["title"] == "升级改名群"
    assert config.telegram.monitored_group_meta["-1008888"]["title"] == "样例群"
    assert config.group_moderation.allowed_groups == ["-1009001"]
    assert config.send_red_packet.strict_min_packet_group_ids == ["-1009001"]
    assert config.magnet_import.watch_chats == ["-1009001"]
    assert config.checkin.tasks[0].target == "-1009001"
    assert config.checkin.tasks[0].target_title == "升级改名群"
    assert app.chat_history.get_migrated_from_chat_ids(-1009001) == [-5001]
    assert config_path.exists()
    app.chat_history.close()
