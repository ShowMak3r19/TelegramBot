from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig, ChatHistoryConfig, GroupModerationConfig
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.group_moderation import (
    GroupModerationModule,
    parse_moderation_command,
)
from telegram_bot.persistence import ChatHistoryStore


class FakeMessage:
    def __init__(
        self,
        *,
        msg_id: int,
        chat_id: int,
        text: str = "",
        out: bool = False,
        sender_id: int | None = None,
        sender: Any = None,
        from_id: Any = None,
        reply_message: Any = None,
        chat: Any = None,
        date: datetime | None = None,
        entities: list[Any] | None = None,
        media: Any = None,
        photo: Any = None,
        fwd_from: Any = None,
        buttons: Any = None,
        grouped_id: int | None = None,
    ) -> None:
        self.id = msg_id
        self.chat_id = chat_id
        self.raw_text = text
        self.text = text
        self.message = text
        self.out = out
        self.sender_id = sender_id
        self.sender = sender
        self.from_id = from_id
        self._reply = reply_message
        self.is_reply = reply_message is not None
        self.chat = chat
        self.date = date or datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc)
        self.entities = entities or []
        self.media = media
        self.photo = photo
        self.fwd_from = fwd_from
        self.buttons = buttons
        self.grouped_id = grouped_id
        self.edits: list[str] = []
        self.deleted = False

    async def get_reply_message(self) -> Any:
        return self._reply

    async def get_sender(self) -> Any:
        return self.sender

    async def get_chat(self) -> Any:
        return self.chat

    async def edit(self, text: str, **kwargs: Any) -> None:
        self.edits.append(text)
        self.raw_text = text
        self.text = text

    async def delete(self) -> None:
        self.deleted = True


class FakeEvent:
    def __init__(
        self,
        message: FakeMessage,
        client: Any,
        *,
        chat: Any = None,
        is_group: bool = True,
        is_private: bool = False,
    ) -> None:
        self.message = message
        self.client = client
        self.chat = chat or message.chat
        self.chat_id = message.chat_id
        self.out = message.out
        self.is_group = is_group
        self.is_private = is_private

    async def get_chat(self) -> Any:
        return self.chat


class FakeTelegramClient:
    def __init__(
        self,
        *,
        me_id: int = 10001,
        entities: dict[Any, Any] | None = None,
        permissions: dict[int, Any] | None = None,
        history_messages: list[Any] | None = None,
    ) -> None:
        self.me = SimpleNamespace(id=me_id, first_name="AdminMe", username="admin_me")
        self.entities = dict(entities or {})
        self.permissions = dict(permissions or {})
        self.history_messages = list(history_messages or [])
        self.ops: list[tuple[str, Any]] = []

    async def get_me(self) -> Any:
        return self.me

    async def get_entity(self, target: Any) -> Any:
        if target in self.entities:
            return self.entities[target]
        if str(target) in self.entities:
            return self.entities[str(target)]
        raise ValueError(f"Cannot find any entity corresponding to {target}")

    async def get_permissions(self, chat: Any, user: Any) -> Any:
        uid = getattr(user, "id", user)
        if uid in self.permissions:
            return self.permissions[uid]
        if uid == self.me.id:
            return SimpleNamespace(is_creator=False, is_admin=True, ban_users=True, delete_messages=True)
        return SimpleNamespace(is_creator=False, is_admin=False, ban_users=False, delete_messages=False)

    async def iter_messages(self, chat: Any, *, from_user: Any = None, limit: int = 100):
        self.ops.append(("iter_messages", {"from_user": getattr(from_user, "id", from_user), "limit": limit}))
        for msg in self.history_messages[:limit]:
            yield msg

    async def report_spam(self, chat: Any, participant: Any, ids: list[int]) -> None:
        self.ops.append(("report_spam", {"ids": list(ids)}))

    async def edit_permissions(self, chat: Any, user: Any, **kwargs: Any) -> None:
        self.ops.append(("edit_permissions", {"user": getattr(user, "id", user), "kwargs": dict(kwargs)}))

    async def kick_participant(self, chat: Any, user: Any) -> None:
        self.ops.append(("kick_participant", {"user": getattr(user, "id", user)}))

    async def delete_messages(self, chat: Any, ids: list[int], revoke: bool = True) -> None:
        self.ops.append(("delete_messages", {"ids": list(ids), "revoke": revoke}))

    async def delete_participant_history(self, chat: Any, participant: Any) -> None:
        self.ops.append(("delete_participant_history", {"participant": getattr(participant, "id", participant)}))


def _make_module(tmp_path: Path, *, chat_history: ChatHistoryStore | None = None, **overrides: Any) -> GroupModerationModule:
    defaults: dict[str, Any] = {
        "database_path": str(tmp_path / "group_moderation.sqlite3"),
        "feedback_delete_after_seconds": 0,
    }
    defaults.update(overrides)
    cfg = GroupModerationConfig(**defaults)
    card = ModuleCard(id="group_moderation", name="群组管理", description="", category="automation", enabled=True)
    return GroupModerationModule(card, cfg, project_root=tmp_path, chat_history=chat_history)


def test_parse_moderation_command_strict_matching() -> None:
    assert parse_moderation_command("/kick", ["/kick"], ["/unkick"]) == {
        "action": "kick",
        "prefix": "/kick",
        "args": "",
    }
    assert parse_moderation_command("/KICK  刷屏广告", ["/kick"], ["/unkick"]) == {
        "action": "kick",
        "prefix": "/kick",
        "args": "刷屏广告",
    }
    assert parse_moderation_command("/unkick @spammer", ["/kick"], ["/unkick"]) == {
        "action": "unkick",
        "prefix": "/unkick",
        "args": "@spammer",
    }
    assert parse_moderation_command("/kickoff 活动开始", ["/kick"], ["/unkick"]) is None
    assert parse_moderation_command("普通聊天提到 /kick 不会触发", ["/kick"], ["/unkick"]) is None


def test_kick_captures_all_spam_messages_before_deleting_and_persists_audit(tmp_path: Path) -> None:
    chat_history = ChatHistoryStore(
        ChatHistoryConfig(enabled=True, database_path=str(tmp_path / "chat_history.sqlite3")),
        tmp_path,
    )
    chat_id = -1001234567890
    spammer = SimpleNamespace(
        id=998877,
        first_name="广告",
        last_name="一号",
        username="ad_spammer",
        bot=False,
        scam=True,
        fake=False,
    )
    chat = SimpleNamespace(id=1234567890, title="测试大群", username="test_supergroup", megagroup=True)

    # 本地历史表里有一条更早的广告发言，验证自动合并去重
    local_old_msg = FakeMessage(
        msg_id=50,
        chat_id=chat_id,
        text="加我电报 t.me/old_ad_channel 领福利",
        sender_id=spammer.id,
        chat=chat,
    )
    chat_history.record_event(local_old_msg)

    trigger_msg = FakeMessage(
        msg_id=101,
        chat_id=chat_id,
        text="点击领取高返利 @promo_bot",
        sender_id=spammer.id,
        sender=spammer,
        chat=chat,
        photo=object(),
        entities=[SimpleNamespace(url="https://spam.example.com/hidden")],
        fwd_from=SimpleNamespace(from_name="广告广播频道"),
        buttons=[[SimpleNamespace(url="https://t.me/promo_join")]],
        grouped_id=777,
    )
    other_live_msg = FakeMessage(
        msg_id=102,
        chat_id=chat_id,
        text="第二张广告图说明 https://ad2.example.org/go",
        sender_id=spammer.id,
        sender=spammer,
        chat=chat,
        grouped_id=777,
    )

    client = FakeTelegramClient(
        entities={spammer.id: spammer, "@ad_spammer": spammer, chat_id: chat},
        history_messages=[trigger_msg, other_live_msg],
    )
    module = _make_module(tmp_path, chat_history=chat_history, report_spam=False)

    cmd_msg = FakeMessage(
        msg_id=200,
        chat_id=chat_id,
        text="/kick 币圈引流广告",
        out=True,
        sender_id=10001,
        reply_message=trigger_msg,
        chat=chat,
    )
    result = asyncio.run(module.handle_message(FakeEvent(cmd_msg, client, chat=chat)))
    assert result.status == "handled"
    assert cmd_msg.deleted is True
    assert cmd_msg.edits == []  # feedback_delete_after_seconds=0 时静默秒删

    op_names = [name for name, _ in client.ops]
    assert op_names == ["iter_messages", "edit_permissions", "delete_messages", "delete_participant_history"]
    assert "report_spam" not in op_names
    assert client.ops[1][1]["kwargs"] == {"view_messages": False}
    assert set(client.ops[2][1]["ids"]) == {101, 102}

    page = module.query_actions(page=1, page_size=20)
    assert page["total"] == 1
    assert page["counts"]["kick"] == 1
    assert page["counts"]["spam_messages"] == 3
    item = page["items"][0]
    assert item["target_id"] == "998877"
    assert item["target_username"] == "ad_spammer"
    assert item["target_is_scam"] is True
    assert item["reason"] == "币圈引流广告"
    assert item["deleted_all_history"] is True
    assert item["reported_spam"] is False
    assert item["captured_message_count"] == 3

    # 验证跨发言内容检索（搜本地补全的那条广告链接也能找到这条封禁记录）
    search_hit = module.query_actions(query="old_ad_channel")
    assert search_hit["filtered_total"] == 1

    detail = module.get_action_detail(item["id"])
    assert detail is not None
    msgs = detail["messages"]
    assert len(msgs) == 3
    trigger_saved = next(m for m in msgs if m["message_id"] == 101)
    assert trigger_saved["is_trigger"] is True
    assert trigger_saved["media_type"] == "photo"
    assert trigger_saved["is_forward"] is True
    assert trigger_saved["forward_from"] == "广告广播频道"
    assert "https://spam.example.com/hidden" in trigger_saved["extracted_links"]
    assert "https://t.me/promo_join" in trigger_saved["extracted_links"]
    assert "@promo_bot" in trigger_saved["extracted_links"]

    # 验证导出训练样本格式
    samples = module.export_spam_samples()
    assert len(samples) == 3
    assert all(sample["label"] == "spam_banned" for sample in samples)
    chat_history.close()


def test_kick_with_report_spam_enabled_reports_before_deletion(tmp_path: Path) -> None:
    chat_id = -1002222333344
    chat = SimpleNamespace(id=2222333344, title="测试群", megagroup=True)
    spammer = SimpleNamespace(id=888111, first_name="Spam", username="spam888")
    ad = FakeMessage(msg_id=15, chat_id=chat_id, text="低价代充", sender_id=spammer.id, sender=spammer, chat=chat)
    client = FakeTelegramClient(entities={spammer.id: spammer, chat_id: chat}, history_messages=[ad])
    module = _make_module(tmp_path, report_spam=True, feedback_delete_after_seconds=3)

    cmd = FakeMessage(msg_id=16, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=ad, chat=chat)

    async def _run() -> None:
        res = await module.handle_message(FakeEvent(cmd, client, chat=chat))
        assert res.status == "handled"
        await module.stop()

    asyncio.run(_run())
    op_names = [name for name, _ in client.ops]
    assert op_names.index("report_spam") < op_names.index("delete_messages")
    assert cmd.edits and "已删除并封禁" in cmd.edits[-1]


def test_kick_blocks_admins_self_and_anonymous_group_admin(tmp_path: Path) -> None:
    chat_id = -1005556667778
    chat = SimpleNamespace(id=5556667778, title="管理群", megagroup=True)
    admin_user = SimpleNamespace(id=20002, first_name="副群主")
    client = FakeTelegramClient(
        me_id=10001,
        entities={admin_user.id: admin_user, chat_id: chat},
        permissions={admin_user.id: SimpleNamespace(is_creator=False, is_admin=True, ban_users=True)},
    )
    module = _make_module(tmp_path)

    # 1) 不能封管理员
    admin_msg = FakeMessage(msg_id=10, chat_id=chat_id, text="公告", sender_id=admin_user.id, sender=admin_user, chat=chat)
    cmd1 = FakeMessage(msg_id=11, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=admin_msg, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(cmd1, client, chat=chat)))
    assert not any(op[0] == "edit_permissions" for op in client.ops)
    assert any("管理员" in edit for edit in cmd1.edits)
    assert module.store.counts()["spam_messages"] == 0
    assert module.store.counts()["failed"] == 1

    # 2) 不能封匿名群管理员
    anon_msg = FakeMessage(msg_id=12, chat_id=chat_id, text="匿名通知", sender_id=chat_id, sender=None, chat=chat)
    cmd2 = FakeMessage(msg_id=13, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=anon_msg, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(cmd2, client, chat=chat)))
    assert any("匿名群管理员" in edit for edit in cmd2.edits)

    # 3) 不能封自己
    self_msg = FakeMessage(msg_id=14, chat_id=chat_id, text="我的发言", sender_id=10001, sender=client.me, chat=chat)
    cmd3 = FakeMessage(msg_id=15, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=self_msg, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(cmd3, client, chat=chat)))
    assert any("自己" in edit for edit in cmd3.edits)


def test_kick_supports_channel_sender_and_group_whitelist(tmp_path: Path) -> None:
    allowed_chat_id = -1007778889990
    other_chat_id = -1001112223334
    allowed_chat = SimpleNamespace(id=7778889990, title="白名单群", megagroup=True)
    other_chat = SimpleNamespace(id=1112223334, title="非白名单群", megagroup=True)
    channel_sender = SimpleNamespace(id=99001122, title="垃圾广告频道", username="bad_ad_ch", broadcast=True)
    peer_channel = SimpleNamespace(channel_id=99001122)

    client = FakeTelegramClient(entities={-10099001122: channel_sender})
    module = _make_module(tmp_path, allowed_groups=[str(allowed_chat_id)])

    # 不在白名单的群忽略
    other_ad = FakeMessage(msg_id=1, chat_id=other_chat_id, text="ad", sender_id=99001122, sender=channel_sender, from_id=peer_channel, chat=other_chat)
    cmd_ignored = FakeMessage(msg_id=2, chat_id=other_chat_id, text="/kick", out=True, sender_id=10001, reply_message=other_ad, chat=other_chat)
    res_ignored = asyncio.run(module.handle_message(FakeEvent(cmd_ignored, client, chat=other_chat)))
    assert res_ignored.status == "ignored"

    # 在白名单的群允许封禁频道马甲
    allowed_ad = FakeMessage(msg_id=3, chat_id=allowed_chat_id, text="频道马甲发广告", sender_id=-10099001122, sender=channel_sender, from_id=peer_channel, chat=allowed_chat)
    cmd_ok = FakeMessage(msg_id=4, chat_id=allowed_chat_id, text="/kick", out=True, sender_id=10001, reply_message=allowed_ad, chat=allowed_chat)
    res_ok = asyncio.run(module.handle_message(FakeEvent(cmd_ok, client, chat=allowed_chat)))
    assert res_ok.status == "handled"
    item = module.query_actions()["items"][0]
    assert item["target_kind"] == "channel"
    assert item["target_id"] == "-10099001122"
    assert item["target_name"] == "垃圾广告频道"


def test_unkick_command_and_recent_kick_hint(tmp_path: Path) -> None:
    chat_id = -1003334445556
    chat = SimpleNamespace(id=3334445556, title="解封测试群", megagroup=True)
    user = SimpleNamespace(id=654321, first_name="误封群友", username="mistake_user")
    ad = FakeMessage(msg_id=30, chat_id=chat_id, text="测试发言", sender_id=user.id, sender=user, chat=chat)
    client = FakeTelegramClient(entities={user.id: user, "@mistake_user": user, chat_id: chat}, history_messages=[ad])
    module = _make_module(tmp_path)

    kick_cmd = FakeMessage(msg_id=31, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=ad, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(kick_cmd, client, chat=chat)))

    # 无参数 /unkick 给出最近封禁对象提示
    hint_cmd = FakeMessage(msg_id=32, chat_id=chat_id, text="/unkick", out=True, sender_id=10001, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(hint_cmd, client, chat=chat)))
    assert hint_cmd.edits and "/unkick 654321" in hint_cmd.edits[-1]

    # 按 ID 解封
    client.ops.clear()
    unkick_cmd = FakeMessage(msg_id=33, chat_id=chat_id, text="/unkick 654321 手滑误封", out=True, sender_id=10001, chat=chat)
    res = asyncio.run(module.handle_message(FakeEvent(unkick_cmd, client, chat=chat)))
    assert res.status == "handled"
    assert client.ops == [("edit_permissions", {"user": 654321, "kwargs": {"view_messages": True}})]

    counts = module.store.counts()
    assert counts["kick"] == 1
    assert counts["unkick"] == 1


def test_group_moderation_config_and_admin_http_endpoints(tmp_path: Path) -> None:
    config = AppConfig()
    config.admin.host = "127.0.0.1"
    config.admin.port = 0
    config.group_moderation.database_path = str(tmp_path / "mod_api.sqlite3")
    config_path = tmp_path / "config.json"
    app = TelegramBotApplication(config, config_path, project_root=tmp_path)

    updated = app.update_module(
        "group_moderation",
        {
            "enabled": True,
            "config": {
                "kick_command_prefixes": ["/kick", "/ban"],
                "unkick_command_prefixes": ["/unkick"],
                "allowed_groups": ["-100999888777"],
                "delete_all_messages": True,
                "report_spam": False,
                "feedback_delete_after_seconds": 5,
                "capture_history_limit": 200,
            },
        },
    )
    assert updated is not None
    assert updated["enabled"] is True
    assert app.config.group_moderation.kick_command_prefixes == ["/kick", "/ban"]

    module = app.modules.get("group_moderation")
    assert module is not None
    action_id = module.store.record_action(
        {
            "created_at": "2026-12-08 11:00:00",
            "action": "kick",
            "status": "success",
            "source": "command",
            "chat_id": "-100999888777",
            "chat_title": "示例群",
            "target_id": "424242",
            "target_kind": "user",
            "target_name": "广告测试号",
            "target_username": "demo_ad",
            "trigger_message_id": 88,
            "trigger_text": "兼职刷单 t.me/demo_spam",
            "deleted_all_history": True,
        },
        [
            {
                "captured_at": "2026-12-08 11:00:00",
                "chat_id": "-100999888777",
                "chat_title": "示例群",
                "target_id": "424242",
                "target_name": "广告测试号",
                "target_username": "demo_ad",
                "message_id": 88,
                "message_date": "2026-12-08 10:59:55",
                "is_trigger": True,
                "text": "兼职刷单 t.me/demo_spam",
                "media_type": "none",
                "has_media": False,
                "extracted_links": ["t.me/demo_spam"],
            }
        ],
    )

    app.admin.start()
    try:
        port = app.admin.httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        with urllib.request.urlopen(f"{base}/api/modules/group_moderation/actions?page=1&page_size=20&filter=kick&q=demo_spam") as resp:
            actions_data = json.loads(resp.read().decode("utf-8"))
        assert actions_data["filtered_total"] == 1
        assert actions_data["items"][0]["id"] == action_id

        with urllib.request.urlopen(f"{base}/api/modules/group_moderation/actions/{action_id}/messages") as resp:
            detail_data = json.loads(resp.read().decode("utf-8"))
        assert detail_data["ok"] is True
        assert len(detail_data["messages"]) == 1
        assert detail_data["messages"][0]["extracted_links"] == ["t.me/demo_spam"]

        with urllib.request.urlopen(f"{base}/api/modules/group_moderation/samples/export?format=jsonl") as resp:
            jsonl_body = resp.read().decode("utf-8").strip().splitlines()
        assert len(jsonl_body) == 1
        parsed_line = json.loads(jsonl_body[0])
        assert parsed_line["label"] == "spam_banned"
        assert parsed_line["text"] == "兼职刷单 t.me/demo_spam"
    finally:
        app.admin.stop()
        module.store.close()
