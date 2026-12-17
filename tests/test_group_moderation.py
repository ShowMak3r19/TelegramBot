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
from telegram_bot.config import AppConfig, ChatHistoryConfig, GroupModerationConfig, TelegramConfig
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.group_moderation import (
    GroupModerationModule,
    normalize_spam_text,
    parse_moderation_command,
    spam_text_template,
)
from telegram_bot.modules.group_moderation_local import (
    LocalSpamBayesModel,
    evaluate_join_profile_spam,
    evaluate_local_rules,
    extract_local_ml_features,
)
from telegram_bot.persistence import ChatHistoryStore
from telegram_bot.telegram.client import TelegramAdapter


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
        sticker: Any = None,
        contact: Any = None,
        reply_to: Any = None,
        reply_to_chat: Any = None,
        reply_to_sender: Any = None,
        web_preview: Any = None,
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
        self.is_reply = reply_message is not None or reply_to is not None
        self.reply_to = reply_to
        self.reply_to_chat = reply_to_chat
        self.reply_to_sender = reply_to_sender
        self.web_preview = web_preview
        self.chat = chat
        self.date = date or datetime(2026, 12, 8, 10, 0, 0, tzinfo=timezone.utc)
        self.entities = entities or []
        self.media = media
        self.photo = photo
        self.fwd_from = fwd_from
        self.buttons = buttons
        self.grouped_id = grouped_id
        self.sticker = sticker
        self.contact = contact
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

    async def send_message(self, chat: Any, text: str, parse_mode: str | None = None) -> FakeMessage:
        self.ops.append(("send_message", {"text": text, "parse_mode": parse_mode}))
        return FakeMessage(msg_id=9000 + len(self.ops), chat_id=getattr(chat, "id", 0), text=text, out=True, chat=chat)


def _make_module(
    tmp_path: Path,
    *,
    chat_history: ChatHistoryStore | None = None,
    **overrides: Any,
) -> GroupModerationModule:
    defaults: dict[str, Any] = {
        "database_path": str(tmp_path / "group_moderation.sqlite3"),
        "local_model_path": str(tmp_path / "group_moderation_local_model.json"),
        "feedback_delete_after_seconds": 0,
        "warn_message_delete_after_seconds": 0,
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


def test_normalize_spam_text_and_local_rules_zero_false_positive() -> None:
    n1 = normalize_spam_text("小额洗米 一天850o")
    n2 = normalize_spam_text("小额洗米 一天6OOO")
    assert n1 == "小额洗米一天8500"
    assert n2 == "小额洗米一天6000"
    assert spam_text_template(n1) == spam_text_template(n2) == "小额洗米一天#"
    assert normalize_spam_text("大.学.生.包.养❤️") == "大学生包养"
    assert normalize_spam_text("各/种账/号") == "各种账号"
    assert normalize_spam_text("曰争8仟/靠谱  新.人.也能干") == "日争8千靠谱新人也能干"
    assert parse_moderation_command("/unwarn @demo", ["/kick"], ["/unkick"], ["/unwarn"]) == {
        "action": "unwarn",
        "prefix": "/unwarn",
        "args": "@demo",
    }

    # 真实变形广告均被纯本地规则高分捕获
    assert evaluate_local_rules("小额洗米 一天6OOO")["score"] >= 0.85
    assert evaluate_local_rules("大.学.生.包.养❤️", sender_name="萝-莉-学-生-御-姐 ｛点·頭·像｝")["score"] >= 0.85
    assert evaluate_local_rules("半价烟万人交流大群")["score"] >= 0.55
    assert evaluate_local_rules("主\ufeff页\ufeff必\ufeff过\u200b支\u200c付\u200c渠\u200b道\u200d交\u200d流\ufeff群")["score"] >= 0.55

    # 正常 Emby / 技术聊天零误伤
    for normal_msg in (
        "风控怕了，现在1线程10冷却 慢慢单库扫",
        "授权问题找谁处理",
        "兄弟们，这个填什么呀",
        "1080p 蓝光原盘播放很流畅",
        "谢谢大佬，等我试试",
    ):
        assert evaluate_local_rules(normal_msg)["score"] < 0.55

    # 自定义白名单优先生效，自定义黑名单立即高分
    wl = evaluate_local_rules("半价烟万人交流大群", custom_whitelist=["半价烟"])
    assert wl["whitelisted"] is True and wl["score"] == 0.0
    bl = evaluate_local_rules("私聊买内部脚本", custom_blacklist=["re:私聊买.*脚本"])
    assert bl["blacklisted"] is True and bl["score"] >= 0.85


def test_auto_moderation_observe_mode_records_without_acting(tmp_path: Path) -> None:
    chat_id = -1001122334455
    chat = SimpleNamespace(id=1122334455, title="影视交流群", megagroup=True)
    spammer = SimpleNamespace(id=91000001, first_name="New", last_name="Ad", username="new_ad_bot")
    client = FakeTelegramClient(entities={spammer.id: spammer, chat_id: chat})
    module = _make_module(tmp_path, auto_moderation_mode="observe")

    msg = FakeMessage(
        msg_id=501,
        chat_id=chat_id,
        text="微信代收 一天8k",
        sender_id=spammer.id,
        sender=spammer,
        chat=chat,
    )
    res = asyncio.run(module.handle_message(FakeEvent(msg, client, chat=chat)))
    assert res.status == "ignored"
    assert client.ops == []
    assert msg.deleted is False
    counts = module.store.counts()
    assert counts["auto_observe"] == 1
    assert counts["auto_warn"] == 0
    assert counts["auto_ban"] == 0
    page = module.query_actions(filter_key="observe")
    assert page["filtered_total"] == 1
    assert page["items"][0]["action"] == "auto_observe"
    assert page["items"][0]["category"] == "洗钱代收"
    assert page["items"][0]["detector"] == "local_rule"
    module.store.close()


def test_auto_moderation_warn_escalation_and_7day_window(tmp_path: Path) -> None:
    chat_id = -1002233445566
    chat = SimpleNamespace(id=2233445566, title="Emby 交流群", megagroup=True)
    spammer = SimpleNamespace(id=92000001, first_name="Spammer", username="sp_user")
    client = FakeTelegramClient(entities={spammer.id: spammer, chat_id: chat})
    module = _make_module(
        tmp_path,
        auto_moderation_mode="enforce",
        warn_limit=2,
        warn_window_days=7,
        warn_score_threshold=0.55,
        direct_ban_score_threshold=0.85,
    )

    # 插入一条远超 7 天的过期警告，不应计入 7 天窗口
    module.store.record_warning(
        {
            "created_at": "2026-12-01 00:00:00",
            "created_ts": 1.0,
            "chat_id": str(chat_id),
            "target_id": str(spammer.id),
            "message_id": 1,
            "message_text": "old ad",
        }
    )

    # 第 1 次中等风险违规（score 0.55~0.84）：删消息 + 警告 1/2
    m1 = FakeMessage(msg_id=601, chat_id=chat_id, text="有闲鱼就来捡钱", sender_id=spammer.id, sender=spammer, chat=chat)
    res1 = asyncio.run(module.handle_message(FakeEvent(m1, client, chat=chat)))
    assert res1.status == "handled"
    assert any(op[0] == "delete_messages" and op[1]["ids"] == [601] for op in client.ops)
    assert any(op[0] == "send_message" and "1/2" in op[1]["text"] for op in client.ops)
    assert not any(op[0] == "edit_permissions" for op in client.ops)

    # 第 2 次中等风险违规：删消息 + 警告 2/2
    client.ops.clear()
    m2 = FakeMessage(msg_id=602, chat_id=chat_id, text="海外投流虚拟支付卡0开卡费", sender_id=spammer.id, sender=spammer, chat=chat)
    res2 = asyncio.run(module.handle_message(FakeEvent(m2, client, chat=chat)))
    assert res2.status == "handled"
    assert any(op[0] == "send_message" and "2/2" in op[1]["text"] for op in client.ops)
    assert not any(op[0] == "edit_permissions" for op in client.ops)

    # 第 3 次违规（7 天内已满 2 次警告）：直接自动封禁 + 清空历史
    client.ops.clear()
    client.history_messages = [m2]
    m3 = FakeMessage(msg_id=603, chat_id=chat_id, text="半价烟万人交流大群", sender_id=spammer.id, sender=spammer, chat=chat)
    res3 = asyncio.run(module.handle_message(FakeEvent(m3, client, chat=chat)))
    assert res3.status == "handled"
    assert any(op[0] == "edit_permissions" and op[1]["kwargs"] == {"view_messages": False} for op in client.ops)
    assert any(op[0] == "delete_participant_history" for op in client.ops)
    assert any(op[0] == "send_message" and "已自动封禁并清理" in op[1]["text"] for op in client.ops)

    counts = module.store.counts()
    assert counts["auto_warn"] == 2
    assert counts["auto_ban"] == 1
    assert counts["kick"] == 1
    module.store.close()


def test_auto_moderation_fingerprint_sticker_and_burst_direct_ban(tmp_path: Path) -> None:
    chat_id = -1003344556677
    chat = SimpleNamespace(id=3344556677, title="交流群", megagroup=True)
    s1 = SimpleNamespace(id=93000001, first_name="Ad1", username="ad1")
    s2 = SimpleNamespace(id=93000002, first_name="Ad2", username="ad2")
    s3 = SimpleNamespace(id=93000003, first_name="Ad3", username="ad3")
    s4 = SimpleNamespace(id=93000004, first_name="Ad4", username="ad4")
    s5 = SimpleNamespace(id=93000005, first_name="Ad5", username="ad5")
    s6 = SimpleNamespace(id=93000006, first_name="Ad6", username="ad6")
    client = FakeTelegramClient(entities={s1.id: s1, s2.id: s2, s3.id: s3, s4.id: s4, s5.id: s5, s6.id: s6, chat_id: chat})
    module = _make_module(
        tmp_path,
        auto_moderation_mode="enforce",
        direct_ban_high_confidence=True,
        warn_score_threshold=0.55,
        direct_ban_score_threshold=0.85,
    )

    # 1) 先人工封禁一个发 "小额洗米 一天850o" 和一个发广告贴纸的账号
    ad_text_msg = FakeMessage(msg_id=10, chat_id=chat_id, text="小额洗米 一天850o", sender_id=s1.id, sender=s1, chat=chat)
    cmd1 = FakeMessage(msg_id=11, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=ad_text_msg, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(cmd1, client, chat=chat)))

    sticker_doc = SimpleNamespace(
        id=777888999,
        attributes=[SimpleNamespace(alt="💰", stickerset=SimpleNamespace(id=555, short_name="ad_pack"))],
    )
    ad_sticker_msg = FakeMessage(msg_id=12, chat_id=chat_id, text="", sender_id=s2.id, sender=s2, chat=chat, sticker=sticker_doc)
    cmd2 = FakeMessage(msg_id=13, chat_id=chat_id, text="/kick", out=True, sender_id=10001, reply_message=ad_sticker_msg, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(cmd2, client, chat=chat)))

    # 2) 新账号发数字变体 "小额洗米 一天6OOO" -> 命中模板指纹直接封禁
    client.ops.clear()
    m_variant = FakeMessage(msg_id=20, chat_id=chat_id, text="小额洗米 一天6OOO", sender_id=s3.id, sender=s3, chat=chat)
    res_v = asyncio.run(module.handle_message(FakeEvent(m_variant, client, chat=chat)))
    assert res_v.status == "handled"
    assert any(op[0] == "edit_permissions" and op[1]["user"] == s3.id for op in client.ops)
    assert module.store.latest_action()["detector"] == "fingerprint"

    # 3) 新账号发同一张广告贴纸 -> 命中贴纸指纹直接封禁
    client.ops.clear()
    m_stk = FakeMessage(msg_id=21, chat_id=chat_id, text="", sender_id=s4.id, sender=s4, chat=chat, sticker=sticker_doc)
    res_s = asyncio.run(module.handle_message(FakeEvent(m_stk, client, chat=chat)))
    assert res_s.status == "handled"
    assert any(op[0] == "edit_permissions" and op[1]["user"] == s4.id for op in client.ops)
    assert module.store.latest_action()["detector"] == "sticker_fingerprint"

    # 4) 多号短时间复读同一句中等风险广告：第 1 个号警告，第 2 个号升级为 local_burst 高确定性直接封禁
    client.ops.clear()
    m_burst1 = FakeMessage(msg_id=30, chat_id=chat_id, text="半价烟万人交流大群私聊", sender_id=s5.id, sender=s5, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(m_burst1, client, chat=chat)))
    assert not any(op[0] == "edit_permissions" for op in client.ops)

    client.ops.clear()
    m_burst2 = FakeMessage(msg_id=31, chat_id=chat_id, text="半价烟万人交流大群私聊", sender_id=s6.id, sender=s6, chat=chat)
    res_b2 = asyncio.run(module.handle_message(FakeEvent(m_burst2, client, chat=chat)))
    assert res_b2.status == "handled"
    assert any(op[0] == "edit_permissions" and op[1]["user"] == s6.id for op in client.ops)
    latest = module.store.latest_action()
    assert latest is not None and latest["detector"] == "local_burst"
    module.store.close()


def test_local_self_learning_bayes_model_training_and_prediction(tmp_path: Path) -> None:
    model_path = tmp_path / "local_model.json"
    model = LocalSpamBayesModel(model_path)
    spam_samples = [
        {"text": "小额洗米 一天850o"},
        {"text": "微信代收 日入6OOO"},
        {"text": "干代收 靠谱新人一天8千"},
        {"text": "大学生包养支持认证"},
        {"text": "足球红单推荐百家乐稳台"},
        {"text": "源头卡号商 各种账号出售"},
        {"text": "熬夜搞老外 轻松易学日结"},
        {"text": "收钱 日赚3oo0"},
    ]
    ham_samples = [
        {"text": f"Emby 刮削影视库怎么设置第 {i} 步，风控限速怎么调冷却"}
        for i in range(1, 25)
    ]
    meta = model.train(spam_samples, ham_samples)
    assert meta["ready"] is True
    assert meta["spam_docs"] == 8
    assert meta["ham_docs"] == 24
    assert model_path.exists()

    # 重载后保持同样判断能力
    reloaded = LocalSpamBayesModel(model_path)
    assert reloaded.is_ready is True
    spam_pred = reloaded.predict("新人微信代收 一天750o")
    ham_pred = reloaded.predict("请问 Emby 刮削库风控怎么调冷却")
    assert spam_pred["prob"] > ham_pred["prob"]
    assert spam_pred["prob"] >= 0.70
    assert ham_pred["prob"] < 0.50


def test_auto_moderation_trusts_old_members_and_warn_only_never_bans(tmp_path: Path) -> None:
    chat_history = ChatHistoryStore(
        ChatHistoryConfig(enabled=True, database_path=str(tmp_path / "chat_history.sqlite3")),
        tmp_path,
    )
    chat_id = -1004455667788
    chat = SimpleNamespace(id=4455667788, title="老群", megagroup=True)
    veteran = SimpleNamespace(id=81000001, first_name="老群友", username="veteran_user")
    newbie = SimpleNamespace(id=81000002, first_name="新账号", username="newbie_user")
    for idx in range(1, 12):
        chat_history.record_event(
            FakeMessage(msg_id=idx, chat_id=chat_id, text=f"正常讨论 Emby {idx}", sender_id=veteran.id, chat=chat)
        )

    client = FakeTelegramClient(entities={veteran.id: veteran, newbie.id: newbie, chat_id: chat})
    module = _make_module(
        tmp_path,
        chat_history=chat_history,
        auto_moderation_mode="warn_only",
        trusted_min_history_messages=10,
        warn_limit=1,
    )

    # 老群友即使发含广告词的讨论也直接跳过免审
    vet_msg = FakeMessage(msg_id=100, chat_id=chat_id, text="有人在群里发小额洗米一天6OOO的广告", sender_id=veteran.id, sender=veteran, chat=chat)
    res_v = asyncio.run(module.handle_message(FakeEvent(vet_msg, client, chat=chat)))
    assert res_v.status == "ignored"
    assert client.ops == []

    # warn_only 模式下即使高风险且超警告上限也只删消息+警告，不封禁
    for mid, ad_txt in ((101, "小额洗米 一天6OOO"), (102, "大.学.生.包.养❤️")):
        m = FakeMessage(msg_id=mid, chat_id=chat_id, text=ad_txt, sender_id=newbie.id, sender=newbie, chat=chat)
        res = asyncio.run(module.handle_message(FakeEvent(m, client, chat=chat)))
        assert res.status == "handled"
    assert not any(op[0] == "edit_permissions" for op in client.ops)
    assert module.store.counts()["auto_warn"] == 2
    assert module.store.counts()["auto_ban"] == 0
    chat_history.close()
    module.store.close()


def test_unwarn_false_positive_retrain_and_test_message_api_flow(tmp_path: Path) -> None:
    config = AppConfig()
    config.admin.host = "127.0.0.1"
    config.admin.port = 0
    config.group_moderation.database_path = str(tmp_path / "mod_fp.sqlite3")
    config.group_moderation.local_model_path = str(tmp_path / "mod_fp_model.json")
    config.group_moderation.auto_moderation_mode = "enforce"
    config.group_moderation.warn_limit = 2
    config.group_moderation.warn_message_delete_after_seconds = 0
    config.group_moderation.feedback_delete_after_seconds = 0
    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    module = app.modules.get("group_moderation")
    assert module is not None

    chat_id = -1005566778899
    chat = SimpleNamespace(id=5566778899, title="误判测试群", megagroup=True)
    user = SimpleNamespace(id=777123, first_name="普通群友", username="normal_guy")
    client = FakeTelegramClient(entities={user.id: user, "@normal_guy": user, chat_id: chat})

    m1 = FakeMessage(msg_id=10, chat_id=chat_id, text="有闲鱼就来捡钱", sender_id=user.id, sender=user, chat=chat)
    asyncio.run(module.handle_message(FakeEvent(m1, client, chat=chat)))
    assert module.store.count_active_warnings(str(chat_id), str(user.id)) == 1
    warn_action_id = module.query_actions(filter_key="warn")["items"][0]["id"]

    app.admin.start()
    try:
        port = app.admin.httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        # 1) 后台标记误判 -> 撤销警告并计入误判反例
        req = urllib.request.Request(
            f"{base}/api/modules/group_moderation/false_positive",
            data=json.dumps({"action_id": warn_action_id, "reason": "误判恢复"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            fp_res = json.loads(resp.read().decode("utf-8"))
        assert fp_res["ok"] is True
        assert fp_res["revoked_warnings"] == 1
        assert module.store.count_active_warnings(str(chat_id), str(user.id)) == 0
        assert "有闲鱼就来捡钱" in module.store.list_false_positive_texts()

        # 2) 在线测试接口：广告高分直封，正常讨论放行
        test_req = urllib.request.Request(
            f"{base}/api/modules/group_moderation/test_message",
            data=json.dumps({"text": "小额洗米 一天6OOO", "sender_name": "NewUser"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(test_req) as resp:
            test_res = json.loads(resp.read().decode("utf-8"))
        assert test_res["ok"] is True
        assert test_res["result"]["decision"] == "direct_ban"
        assert test_res["result"]["score"] >= 0.85

        clean_req = urllib.request.Request(
            f"{base}/api/modules/group_moderation/test_message",
            data=json.dumps({"text": "风控怕了，现在1线程10冷却 慢慢单库扫"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(clean_req) as resp:
            clean_res = json.loads(resp.read().decode("utf-8"))
        assert clean_res["ok"] is True
        assert clean_res["result"]["decision"] == "pass"

        # 3) 一键重训本地模型接口
        retrain_req = urllib.request.Request(
            f"{base}/api/modules/group_moderation/retrain",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(retrain_req) as resp:
            retrain_res = json.loads(resp.read().decode("utf-8"))
        assert retrain_res["ok"] is True
        assert "local_model" in retrain_res

        # 4) 群内 /unwarn 指令清除警告
        m2 = FakeMessage(msg_id=11, chat_id=chat_id, text="半价烟万人交流大群", sender_id=user.id, sender=user, chat=chat)
        asyncio.run(module.handle_message(FakeEvent(m2, client, chat=chat)))
        assert module.store.count_active_warnings(str(chat_id), str(user.id)) == 1

        unwarn_cmd = FakeMessage(msg_id=12, chat_id=chat_id, text="/unwarn @normal_guy 误判清除", out=True, sender_id=10001, chat=chat)
        res_uw = asyncio.run(module.handle_message(FakeEvent(unwarn_cmd, client, chat=chat)))
        assert res_uw.status == "handled"
        assert module.store.count_active_warnings(str(chat_id), str(user.id)) == 0
    finally:
        app.admin.stop()
        module.store.close()


def test_external_corpus_import_retrain_and_clear_endpoints(tmp_path: Path) -> None:
    config = AppConfig()
    config.admin.host = "127.0.0.1"
    config.admin.port = 0
    config.group_moderation.database_path = str(tmp_path / "mod_ext.sqlite3")
    config.group_moderation.local_model_path = str(tmp_path / "mod_ext_model.json")
    config.group_moderation.external_corpus_path = str(tmp_path / "mod_ext_corpus.jsonl")
    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    module = app.modules.get("group_moderation")
    assert module is not None
    assert module.local_model.is_ready is False

    csv_lines = ["label,text"]
    for i in range(8):
        csv_lines.append(f"1,一比一假钞出售私聊担保结算{i}")
    for i in range(15):
        csv_lines.append(f"0,今天蓝光原盘播放非常流畅请问怎么刮削{i}")
    # 包含一行缺逗号脏行验证容错解析
    csv_lines.append('1"赚钱点我主页一天四万五"')
    csv_payload = "\n".join(csv_lines)

    app.admin.start()
    try:
        port = app.admin.httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        req_imp = urllib.request.Request(
            f"{base}/api/modules/group_moderation/import_corpus",
            data=json.dumps({"content": csv_payload, "source_name": "test.csv", "replace": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_imp) as resp:
            imp_res = json.loads(resp.read().decode("utf-8"))
        assert imp_res["ok"] is True
        assert imp_res["external_spam_docs"] >= 8
        assert imp_res["external_ham_docs"] >= 15
        assert imp_res["local_model"]["ready"] is True
        assert (tmp_path / "mod_ext_corpus.jsonl").exists()

        # 外部语料训练后能够识别对应类型广告且不误伤正常语句
        pred_spam = module.local_model.predict("一比一假钞担保结算私聊")
        pred_ham = module.local_model.predict("请问蓝光原盘刮削怎么设置")
        assert pred_spam["prob"] > pred_ham["prob"]

        # 清空外部语料后立即删除文件并重训
        req_clr = urllib.request.Request(
            f"{base}/api/modules/group_moderation/clear_corpus",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_clr) as resp:
            clr_res = json.loads(resp.read().decode("utf-8"))
        assert clr_res["ok"] is True
        assert clr_res["removed"] is True
        assert not (tmp_path / "mod_ext_corpus.jsonl").exists()
        assert clr_res["local_model"]["external_spam_docs"] == 0
    finally:
        app.admin.stop()
        module.store.close()


def test_group_moderation_non_config_inputs_marked_no_dirty() -> None:
    html_text = (ROOT / "telegram_bot" / "admin" / "static" / "index.html").read_text(encoding="utf-8")
    for elem_id in (
        "groupModerationTestText",
        "groupModerationTestSender",
        "groupModerationTestUsername",
        "groupModerationCorpusFile",
    ):
        line = next((l for l in html_text.splitlines() if f'id="{elem_id}"' in l), "")
        assert line, f"missing {elem_id} in index.html"
        assert "data-no-dirty" in line, f"{elem_id} must have data-no-dirty"


def test_group_moderation_balanced_workspace_layout_and_summary_hub() -> None:
    html_text = (ROOT / "telegram_bot" / "admin" / "static" / "index.html").read_text(encoding="utf-8")
    studio_js = (ROOT / "telegram_bot" / "admin" / "static" / "ui_studio.js").read_text(encoding="utf-8")

    # 1) 表单必须使用 section-stack，避免摘要网格被 2 列 setting-form 挤成半宽
    assert '<form id="groupModerationSettingsForm" class="section-stack">' in html_text

    # 2) 本地模型与在线测试工作台位于主工作区而非拥挤的右侧栏
    mod_start = html_text.index('id="moduleGroupModeration"')
    mod_end = html_text.index('id="moduleChatHistoryQuery"', mod_start)
    mod_slice = html_text[mod_start:mod_end]
    aside_pos = mod_slice.index('<aside class="workspace-aside">')
    main_slice = mod_slice[:aside_pos]
    aside_slice = mod_slice[aside_pos:]
    assert 'class="group-mod-workbench"' in main_slice
    assert 'id="groupModerationModelMeta"' in main_slice
    assert 'id="groupModerationTestText"' in main_slice
    assert 'id="groupModerationModelMeta"' not in aside_slice
    assert 'id="groupModerationTestText"' not in aside_slice

    # 3) ui_studio.js 完整映射全部 3 个配置区块且使用 3 列摘要网格
    hub_start = studio_js.index('if (viewId === "moduleGroupModeration")')
    hub_end = studio_js.index('if (viewId === "moduleChatHistoryQuery")', hub_start)
    hub_slice = studio_js[hub_start:hub_end]
    assert "summary-card-grid cols-3" in hub_slice
    for idx in (0, 1, 2):
        assert f"sectionIdx: {idx}" in hub_slice


class FakeChatActionEvent:
    def __init__(
        self,
        *,
        chat_id: int,
        client: Any,
        users: list[Any],
        chat: Any = None,
        user_joined: bool = True,
        user_added: bool = False,
        action_message: Any = None,
        is_group: bool = True,
        is_private: bool = False,
    ) -> None:
        self.chat_id = chat_id
        self.client = client
        self.users = list(users)
        self.user = users[0] if users else None
        self.chat = chat
        self.user_joined = user_joined
        self.user_added = user_added
        self.action_message = action_message
        self.is_group = is_group
        self.is_private = is_private

    async def get_chat(self) -> Any:
        return self.chat

    async def get_users(self) -> list[Any]:
        return list(self.users)


def test_evaluate_join_profile_spam_high_certainty_only() -> None:
    ad_cases = [
        ("萝-莉-学-生-御-姐 ｛点·頭·像｝", "user123"),
        ("0.01TRX转U0手续费，联系 @trxa", "helper_01"),
        ("欧 @otrx", "other_handle"),
        ("👗👗看片点我🔥🔥", ""),
        ("源头卡号商 查当", ""),
        ("大.学/生/包/养 ｛看·我.简‘介｝", ""),
        ("主页 t.me/adchannel999", ""),
        ("普通名字", "yunfengjiachao"),
        ("普通名字", "zuqiu8888"),
    ]
    for display_name, username in ad_cases:
        res = evaluate_join_profile_spam(display_name=display_name, username=username)
        assert res["is_spam"] is True, f"expected spam for {(display_name, username)}, got {res}"
        assert res["score"] >= 0.90

    # Telegram 官方标记 scam/fake 必拦
    scam_res = evaluate_join_profile_spam(display_name="Normal Guy", is_scam=True)
    assert scam_res["is_spam"] is True

    # 自定义黑/白名单生效
    bl_res = evaluate_join_profile_spam(display_name="代充会员客服", custom_blacklist=["代充会员"])
    assert bl_res["is_spam"] is True
    wl_res = evaluate_join_profile_spam(
        display_name="看片点我测试号",
        custom_whitelist=["看片点我测试号"],
    )
    assert wl_res["is_spam"] is False

    # 普通中英文名、随机字符、本人同名 @handle 绝不误杀
    normal_cases = [
        ("Jillian Buson", "jillian_buson"),
        ("ergcxd", "ergcxd99"),
        ("小明", "xiaoming_dev"),
        ("John @john_dev", "john_dev"),
        ("影视爱好者", "emby_lover"),
        ("4K 蓝光原盘控", "bluray4k"),
    ]
    for display_name, username in normal_cases:
        res = evaluate_join_profile_spam(display_name=display_name, username=username)
        assert res["is_spam"] is False, f"unexpected false positive for {(display_name, username)}: {res}"


def test_join_chat_action_observe_warn_only_and_enforce(tmp_path: Path) -> None:
    chat_id = -100777888999
    chat = SimpleNamespace(id=chat_id, title="测试大群", username="test_join_grp", megagroup=True)
    ad_user = SimpleNamespace(
        id=910001,
        first_name="萝-莉-学-生-御-姐",
        last_name="｛点·頭·像｝",
        username="random_ad_99",
        bot=False,
        scam=False,
        fake=False,
    )
    normal_user = SimpleNamespace(
        id=910002,
        first_name="Jillian",
        last_name="Buson",
        username="jillian_b",
        bot=False,
        scam=False,
        fake=False,
    )
    veteran_ad_user = SimpleNamespace(
        id=910003,
        first_name="看片点我",
        last_name="",
        username="old_friend",
        bot=False,
        scam=False,
        fake=False,
    )

    # 1) observe / warn_only 模式仅记录观察，绝不踢人
    for mode in ("observe", "warn_only"):
        mod_obs = _make_module(
            tmp_path / f"mode_{mode}",
            allowed_groups=[str(chat_id)],
            auto_moderation_mode=mode,
            auto_kick_ad_username_on_join=True,
        )
        client = FakeTelegramClient()
        svc_msg = FakeMessage(msg_id=501, chat_id=chat_id, text="", chat=chat)
        ev = FakeChatActionEvent(chat_id=chat_id, client=client, users=[ad_user], chat=chat, action_message=svc_msg)
        try:
            res = asyncio.run(mod_obs.handle_chat_action(ev))
            assert res.status == "ignored"
            assert not [op for op in client.ops if op[0] == "edit_permissions"]
            assert not [op for op in client.ops if op[0] == "delete_messages"]
            actions = mod_obs.query_actions(page_size=10)["items"]
            assert len(actions) == 1
            assert actions[0]["action"] == "auto_observe"
            assert actions[0]["detector"] == "join_profile"
        finally:
            mod_obs.store.close()

    # 2) enforce 模式：广告昵称新人立即封禁 + 删入群消息；普通新人放行；老群友豁免；关闭开关则忽略
    history_store = ChatHistoryStore(
        ChatHistoryConfig(enabled=True, database_path=str(tmp_path / "hist_join.sqlite3")),
        project_root=tmp_path,
    )
    for idx in range(5):
        history_store.record_event(
            FakeMessage(
                msg_id=100 + idx,
                chat_id=chat_id,
                text=f"正常历史讨论 {idx}",
                sender_id=veteran_ad_user.id,
                sender=veteran_ad_user,
                chat=chat,
            )
        )
    mod_enf = _make_module(
        tmp_path / "mode_enforce",
        chat_history=history_store,
        allowed_groups=[str(chat_id)],
        auto_moderation_mode="enforce",
        auto_kick_ad_username_on_join=True,
        trusted_min_history_messages=3,
    )
    try:
        client = FakeTelegramClient()
        svc_ad = FakeMessage(msg_id=601, chat_id=chat_id, text="", chat=chat)
        res_ad = asyncio.run(
            mod_enf.handle_chat_action(
                FakeChatActionEvent(chat_id=chat_id, client=client, users=[ad_user], chat=chat, action_message=svc_ad)
            )
        )
        assert res_ad.status == "handled"
        assert any(op[0] == "edit_permissions" and op[1]["user"] == ad_user.id for op in client.ops)
        assert any(op[0] == "delete_messages" and 601 in op[1]["ids"] for op in client.ops)
        actions = mod_enf.query_actions(page_size=10)["items"]
        assert len(actions) == 1
        assert actions[0]["action"] == "auto_ban"
        assert actions[0]["detector"] == "join_profile"

        # 普通新人放行等待发消息
        client2 = FakeTelegramClient()
        res_norm = asyncio.run(
            mod_enf.handle_chat_action(
                FakeChatActionEvent(chat_id=chat_id, client=client2, users=[normal_user], chat=chat)
            )
        )
        assert res_norm.status == "ignored"
        assert not client2.ops

        # 老群友退群重进豁免
        client3 = FakeTelegramClient()
        res_vet = asyncio.run(
            mod_enf.handle_chat_action(
                FakeChatActionEvent(chat_id=chat_id, client=client3, users=[veteran_ad_user], chat=chat)
            )
        )
        assert res_vet.status == "ignored"
        assert not client3.ops

        # 关闭入群检测开关后忽略
        mod_enf.config.auto_kick_ad_username_on_join = False
        client4 = FakeTelegramClient()
        res_off = asyncio.run(
            mod_enf.handle_chat_action(
                FakeChatActionEvent(chat_id=chat_id, client=client4, users=[ad_user], chat=chat)
            )
        )
        assert res_off.status == "ignored"
        assert not client4.ops
    finally:
        mod_enf.store.close()
        history_store.close()


def test_telegram_adapter_chat_action_routing(tmp_path: Path) -> None:
    received: list[Any] = []

    async def _noop(event: Any) -> None:
        return None

    async def _on_action(event: Any) -> None:
        received.append(event)

    adapter = TelegramAdapter(
        TelegramConfig(enabled=True, monitored_groups=["-100111222"]),
        project_root=tmp_path,
        callback=_noop,
        chat_action_callback=_on_action,
    )
    ev_join = SimpleNamespace(chat_id=-100111222, user_joined=True, user_added=False)
    ev_add = SimpleNamespace(chat_id=-100111222, user_joined=False, user_added=True)
    ev_left = SimpleNamespace(chat_id=-100111222, user_joined=False, user_added=False, user_left=True)
    ev_other = SimpleNamespace(chat_id=-100999888, user_joined=True, user_added=False)

    asyncio.run(adapter._handle_chat_action_event(ev_join))
    asyncio.run(adapter._handle_chat_action_event(ev_add))
    asyncio.run(adapter._handle_chat_action_event(ev_left))
    asyncio.run(adapter._handle_chat_action_event(ev_other))

    assert received == [ev_join, ev_add]


def test_admin_test_message_endpoint_join_profile_only(tmp_path: Path) -> None:
    config = AppConfig()
    config.admin.host = "127.0.0.1"
    config.admin.port = 0
    config.group_moderation.database_path = str(tmp_path / "mod_join_api.sqlite3")
    config.group_moderation.local_model_path = str(tmp_path / "mod_join_api_model.json")
    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    module = app.modules.get("group_moderation")
    assert module is not None

    app.admin.start()
    try:
        port = app.admin.httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        req_ad = urllib.request.Request(
            f"{base}/api/modules/group_moderation/test_message",
            data=json.dumps({"text": "", "sender_name": "0.01TRX转U0手续费，联系 @trxa", "username": "u123"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ad) as resp:
            res_ad = json.loads(resp.read().decode("utf-8"))
        assert res_ad["ok"] is True
        assert res_ad["result"]["decision"] == "join_ban"
        assert res_ad["result"]["detector"] == "join_profile"

        req_ok = urllib.request.Request(
            f"{base}/api/modules/group_moderation/test_message",
            data=json.dumps({"text": "", "sender_name": "Jillian Buson", "username": "jillian_buson"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_ok) as resp:
            res_ok = json.loads(resp.read().decode("utf-8"))
        assert res_ok["ok"] is True
        assert res_ok["result"]["decision"] == "pass"
        assert res_ok["result"]["detector"] == "join_profile"
    finally:
        app.admin.stop()
        module.store.close()


def _install_fake_telethon_tl(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """在无 Telethon 依赖的本地单测环境中注入与 Telethon 1.46 同结构的 TL 类型与请求。"""
    import telegram_bot.modules.group_moderation as gm

    class InputPeerChannel:
        SUBCLASS_OF_ID = 0xC91C90B6

        def __init__(self, channel_id: int, access_hash: int) -> None:
            self.channel_id = channel_id
            self.access_hash = access_hash

    class InputPeerUser:
        SUBCLASS_OF_ID = 0xC91C90B6

        def __init__(self, user_id: int, access_hash: int) -> None:
            self.user_id = user_id
            self.access_hash = access_hash

    class InputPeerUserFromMessage:
        SUBCLASS_OF_ID = 0xC91C90B6

        def __init__(self, peer: Any, msg_id: int, user_id: int) -> None:
            self.peer = peer
            self.msg_id = msg_id
            self.user_id = user_id

    class InputUserFromMessage:
        SUBCLASS_OF_ID = 0xE669BF46

        def __init__(self, peer: Any, msg_id: int, user_id: int) -> None:
            self.peer = peer
            self.msg_id = msg_id
            self.user_id = user_id

    class InputPeerChannelFromMessage:
        SUBCLASS_OF_ID = 0xC91C90B6

        def __init__(self, peer: Any, msg_id: int, channel_id: int) -> None:
            self.peer = peer
            self.msg_id = msg_id
            self.channel_id = channel_id

    class InputChannelFromMessage:
        SUBCLASS_OF_ID = 0x40F202FD

        def __init__(self, peer: Any, msg_id: int, channel_id: int) -> None:
            self.peer = peer
            self.msg_id = msg_id
            self.channel_id = channel_id

    class User:
        def __init__(
            self,
            id: int,
            *,
            first_name: str = "",
            last_name: str = "",
            username: str = "",
            access_hash: int | None = None,
            min: bool = False,
        ) -> None:
            self.id = id
            self.first_name = first_name
            self.last_name = last_name
            self.username = username
            self.access_hash = access_hash
            self.min = min
            self.bot = False
            self.scam = False
            self.fake = False

    class ChatBannedRights:
        def __init__(self, *, until_date: Any = None, view_messages: bool = False) -> None:
            self.until_date = until_date
            self.view_messages = view_messages

    class ChannelParticipantsSearch:
        def __init__(self, q: str) -> None:
            self.q = q

    class ChannelParticipantsRecent:
        pass

    class ChannelParticipantsKicked:
        def __init__(self, q: str = "") -> None:
            self.q = q

    class GetUsersRequest:
        def __init__(self, id: list[Any]) -> None:
            self.id = id

    class GetParticipantRequest:
        def __init__(self, *, channel: Any, participant: Any) -> None:
            self.channel = channel
            self.participant = participant

    class GetChannelsRequest:
        def __init__(self, id: list[Any]) -> None:
            self.id = id

    class EditBannedRequest:
        def __init__(self, *, channel: Any, participant: Any, banned_rights: Any) -> None:
            self.channel = channel
            self.participant = participant
            self.banned_rights = banned_rights

    class DeleteParticipantHistoryRequest:
        def __init__(self, *, channel: Any, participant: Any) -> None:
            self.channel = channel
            self.participant = participant

    fake_types = SimpleNamespace(
        InputPeerChannel=InputPeerChannel,
        InputPeerUser=InputPeerUser,
        InputPeerUserFromMessage=InputPeerUserFromMessage,
        InputUserFromMessage=InputUserFromMessage,
        InputPeerChannelFromMessage=InputPeerChannelFromMessage,
        InputChannelFromMessage=InputChannelFromMessage,
        User=User,
        ChatBannedRights=ChatBannedRights,
        ChannelParticipantsSearch=ChannelParticipantsSearch,
        ChannelParticipantsRecent=ChannelParticipantsRecent,
        ChannelParticipantsKicked=ChannelParticipantsKicked,
    )
    fake_functions = SimpleNamespace(
        users=SimpleNamespace(GetUsersRequest=GetUsersRequest),
        channels=SimpleNamespace(
            GetParticipantRequest=GetParticipantRequest,
            GetChannelsRequest=GetChannelsRequest,
            EditBannedRequest=EditBannedRequest,
            DeleteParticipantHistoryRequest=DeleteParticipantHistoryRequest,
        ),
    )
    monkeypatch.setattr(gm, "tl_types", fake_types)
    monkeypatch.setattr(gm, "tl_functions", fake_functions)
    return fake_types, fake_functions


class FakeMTProtoClient:
    """模拟真实 Telethon 客户端：拒绝 min=True 实体直转，支持 *FromMessage 与成员列表回查。"""

    def __init__(
        self,
        *,
        chat_input_peer: Any,
        me_id: int = 10001,
        upgrade_user: Any = None,
        participants: list[Any] | None = None,
        fail_from_message_ban: Exception | None = None,
        always_fail_ban: Exception | None = None,
    ) -> None:
        self.me = SimpleNamespace(id=me_id, first_name="AdminMe", username="admin_me")
        self.chat_input_peer = chat_input_peer
        self.upgrade_user = upgrade_user
        self.participants = list(participants or [])
        self.fail_from_message_ban = fail_from_message_ban
        self.always_fail_ban = always_fail_ban
        self.calls: list[tuple[str, Any]] = []

    async def get_me(self) -> Any:
        return self.me

    async def get_permissions(self, chat: Any, user: Any) -> Any:
        uid = getattr(user, "id", user)
        if uid == self.me.id:
            return SimpleNamespace(is_creator=False, is_admin=True, ban_users=True, delete_messages=True)
        if getattr(user, "min", False):
            raise ValueError(f"Could not find the input entity for PeerUser(user_id={uid}) (PeerUser).")
        return SimpleNamespace(is_creator=False, is_admin=False, ban_users=False, delete_messages=False)

    async def get_input_entity(self, target: Any) -> Any:
        if getattr(target, "SUBCLASS_OF_ID", None) == 0xC91C90B6:
            return target
        if getattr(target, "megagroup", False) or str(target).startswith("-100"):
            return self.chat_input_peer
        uid = getattr(target, "id", target)
        raise ValueError(f"Could not find the input entity for PeerUser(user_id={uid}) (PeerUser).")

    async def iter_messages(self, chat: Any, *, from_user: Any = None, limit: int = 100):
        self.calls.append(("iter_messages", type(from_user).__name__))
        if False:
            yield None

    async def iter_participants(self, chat: Any, *, filter: Any = None, limit: int = 100):
        self.calls.append(("iter_participants", type(filter).__name__))
        for item in self.participants[:limit]:
            yield item

    async def delete_messages(self, chat: Any, ids: list[int], revoke: bool = True) -> None:
        self.calls.append(("delete_messages", list(ids)))

    async def __call__(self, request: Any) -> Any:
        req_name = type(request).__name__
        if req_name == "GetUsersRequest":
            self.calls.append((req_name, type(request.id[0]).__name__))
            return [self.upgrade_user] if self.upgrade_user is not None else []
        if req_name == "GetParticipantRequest":
            self.calls.append((req_name, type(request.participant).__name__))
            return SimpleNamespace(users=[])
        if req_name == "EditBannedRequest":
            part_type = type(request.participant).__name__
            self.calls.append((req_name, part_type))
            if self.always_fail_ban is not None:
                raise self.always_fail_ban
            if self.fail_from_message_ban is not None and part_type == "InputPeerUserFromMessage":
                raise self.fail_from_message_ban
            return SimpleNamespace(users=[])
        if req_name == "DeleteParticipantHistoryRequest":
            self.calls.append((req_name, type(request.participant).__name__))
            return SimpleNamespace(offset=0)
        raise AssertionError(f"Unexpected request: {req_name}")


def test_auto_ban_resolves_min_user_via_from_message_and_deletes_history_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tl_types, _ = _install_fake_telethon_tl(monkeypatch)
    chat_id = -1009876543210
    chat = SimpleNamespace(id=9876543210, title="测试超级群", username="test_sg", megagroup=True)
    chat_input = tl_types.InputPeerChannel(9876543210, 778899)
    min_spammer = tl_types.User(
        id=8811223344,
        first_name="2免.税手.机.6.折.起 e",
        username="",
        access_hash=12345,
        min=True,
    )
    full_spammer = tl_types.User(
        id=8811223344,
        first_name="2免.税手.机.6.折.起 e",
        username="",
        access_hash=999888777,
        min=False,
    )

    # 1) 通过 GetUsersRequest([InputUserFromMessage]) 升级为正式 InputPeerUser 后封禁并清空历史
    mod1 = _make_module(tmp_path / "m1", allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client1 = FakeMTProtoClient(chat_input_peer=chat_input, upgrade_user=full_spammer)
        msg1 = FakeMessage(
            msg_id=308778,
            chat_id=chat_id,
            text="小额洗米 一天6OOO",
            sender_id=min_spammer.id,
            sender=min_spammer,
            chat=chat,
        )
        res1 = asyncio.run(mod1.handle_message(FakeEvent(msg1, client1, chat=chat)))
        assert res1.status == "handled"
        assert ("GetUsersRequest", "InputUserFromMessage") in client1.calls
        assert ("EditBannedRequest", "InputPeerUser") in client1.calls
        assert ("DeleteParticipantHistoryRequest", "InputPeerUser") in client1.calls
        call_names1 = [name for name, _ in client1.calls]
        assert call_names1.index("DeleteParticipantHistoryRequest") < call_names1.index("delete_messages")
        act1 = mod1.store.latest_action()
        assert act1 is not None and act1["status"] == "success" and act1["deleted_all_history"] is True
    finally:
        mod1.store.close()

    # 2) 若 GetUsersRequest 仍无法升级为非 min 用户，则直接使用 InputPeerUserFromMessage 封禁与清空全历史
    mod2 = _make_module(tmp_path / "m2", allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client2 = FakeMTProtoClient(chat_input_peer=chat_input, upgrade_user=None)
        msg2 = FakeMessage(
            msg_id=308779,
            chat_id=chat_id,
            text="小额洗米 一天850o",
            sender_id=min_spammer.id,
            sender=min_spammer,
            chat=chat,
        )
        res2 = asyncio.run(mod2.handle_message(FakeEvent(msg2, client2, chat=chat)))
        assert res2.status == "handled"
        assert ("EditBannedRequest", "InputPeerUserFromMessage") in client2.calls
        assert ("DeleteParticipantHistoryRequest", "InputPeerUserFromMessage") in client2.calls
        call_names2 = [name for name, _ in client2.calls]
        assert call_names2.index("DeleteParticipantHistoryRequest") < call_names2.index("delete_messages")
        act2 = mod2.store.latest_action()
        assert act2 is not None and act2["status"] == "success" and act2["deleted_all_history"] is True
    finally:
        mod2.store.close()


def test_min_user_ban_falls_back_to_participant_lookup_for_message_and_join(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tl_types, _ = _install_fake_telethon_tl(monkeypatch)
    chat_id = -1009876543211
    chat = SimpleNamespace(id=9876543211, title="测试超级群", username="test_sg", megagroup=True)
    chat_input = tl_types.InputPeerChannel(9876543211, 778899)
    min_spammer = tl_types.User(
        id=8811223355,
        first_name="萝-莉-学-生-御-姐",
        last_name="｛点·頭·像｝",
        username="",
        access_hash=111,
        min=True,
    )
    full_spammer = tl_types.User(
        id=8811223355,
        first_name="萝-莉-学-生-御-姐",
        last_name="｛点·頭·像｝",
        username="",
        access_hash=555666777,
        min=False,
    )

    # 1) 触发消息被其他机器人抢删导致 InputPeerUserFromMessage 报 MessageIdInvalidError -> 自动回查群成员重试封禁
    mod1 = _make_module(tmp_path / "p1", allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client1 = FakeMTProtoClient(
            chat_input_peer=chat_input,
            upgrade_user=None,
            participants=[full_spammer],
            fail_from_message_ban=RuntimeError("MessageIdInvalidError: message deleted"),
        )
        msg1 = FakeMessage(
            msg_id=308780,
            chat_id=chat_id,
            text="小额洗米 一天92OO",
            sender_id=min_spammer.id,
            sender=min_spammer,
            chat=chat,
        )
        res1 = asyncio.run(mod1.handle_message(FakeEvent(msg1, client1, chat=chat)))
        assert res1.status == "handled"
        assert ("EditBannedRequest", "InputPeerUserFromMessage") in client1.calls
        assert ("EditBannedRequest", "InputPeerUser") in client1.calls
        assert any(name == "iter_participants" for name, _ in client1.calls)
    finally:
        mod1.store.close()

    # 2) 入群事件无入群系统消息（action_message=None）且用户为 min=True -> 通过成员列表回查并完成入群封禁
    mod2 = _make_module(
        tmp_path / "p2",
        allowed_groups=[str(chat_id)],
        auto_moderation_mode="enforce",
        auto_kick_ad_username_on_join=True,
    )
    try:
        client2 = FakeMTProtoClient(chat_input_peer=chat_input, participants=[full_spammer])
        join_ev = FakeChatActionEvent(
            chat_id=chat_id,
            client=client2,
            users=[min_spammer],
            chat=chat,
            action_message=None,
        )
        res2 = asyncio.run(mod2.handle_chat_action(join_ev))
        assert res2.status == "handled"
        assert ("EditBannedRequest", "InputPeerUser") in client2.calls
    finally:
        mod2.store.close()


def test_auto_ban_failure_deletes_trigger_message_and_humanizes_entity_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tl_types, _ = _install_fake_telethon_tl(monkeypatch)
    chat_id = -1009876543212
    chat = SimpleNamespace(id=9876543212, title="测试超级群", username="test_sg", megagroup=True)
    chat_input = tl_types.InputPeerChannel(9876543212, 778899)
    min_spammer = tl_types.User(id=8811223366, first_name="广告号", username="", min=True)

    # 1) 极端情况下封禁仍失败：兜底删除触发消息并输出中文错误提示
    mod1 = _make_module(tmp_path / "f1", allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client1 = FakeMTProtoClient(
            chat_input_peer=chat_input,
            always_fail_ban=ValueError(
                "Could not find the input entity for PeerUser(user_id=8811223366) (PeerUser)."
            ),
        )
        msg1 = FakeMessage(
            msg_id=308781,
            chat_id=chat_id,
            text="小额洗米 一天6OOO",
            sender_id=min_spammer.id,
            sender=min_spammer,
            chat=chat,
        )
        res1 = asyncio.run(mod1.handle_message(FakeEvent(msg1, client1, chat=chat)))
        assert res1.status == "failed"
        assert ("delete_messages", [308781]) in client1.calls
        act1 = mod1.store.latest_action()
        assert act1 is not None and act1["status"] == "failed"
        assert "未找到目标用户或频道马甲" in act1["detail"]
        assert "已兜底删除触发消息" in act1["detail"]
    finally:
        mod1.store.close()

    # 2) 若失败原因为目标为群主/管理员（UserAdminInvalid），绝不兜底删消息
    mod2 = _make_module(tmp_path / "f2", allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client2 = FakeMTProtoClient(
            chat_input_peer=chat_input,
            always_fail_ban=RuntimeError("UserAdminInvalidError: cannot ban admin"),
        )
        msg2 = FakeMessage(
            msg_id=308782,
            chat_id=chat_id,
            text="小额洗米 一天6OOO",
            sender_id=min_spammer.id,
            sender=min_spammer,
            chat=chat,
        )
        res2 = asyncio.run(mod2.handle_message(FakeEvent(msg2, client2, chat=chat)))
        assert res2.status == "failed"
        assert not any(name == "delete_messages" for name, _ in client2.calls)
        act2 = mod2.store.latest_action()
        assert act2 is not None and "无法操作群主或其他管理员" in act2["detail"]
        assert "已兜底删除" not in act2["detail"]
    finally:
        mod2.store.close()


def test_external_reply_ad_detected_while_normal_and_ingroup_replies_pass(tmp_path: Path) -> None:
    chat_id = -1009876543220
    chat = SimpleNamespace(id=9876543220, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()

        # 1) 广告号发 2 字掩护词“牛啊”，实际通过跨群外部引用夹带广告正文与链接 -> 直接封禁
        spammer = SimpleNamespace(id=8811223301, first_name="demo_spammer", username="")
        ext_ad_header = SimpleNamespace(
            reply_to_msg_id=130666,
            reply_to_peer_id=SimpleNamespace(channel_id=555555),
            reply_from=SimpleNamespace(from_name="靠谱渠道", from_id=None, post_author=""),
            reply_media=None,
            quote=True,
            quote_text="微信代收日赚8000，靠谱私聊",
            quote_entities=[SimpleNamespace(url="https://t.me/ad_team_demo")],
        )
        ad_msg = FakeMessage(
            msg_id=308782,
            chat_id=chat_id,
            text="牛啊",
            sender_id=spammer.id,
            sender=spammer,
            chat=chat,
            reply_to=ext_ad_header,
        )
        res_ad = asyncio.run(mod.handle_message(FakeEvent(ad_msg, client, chat=chat)))
        assert res_ad.status == "handled"
        latest = mod.store.latest_action()
        assert latest is not None
        assert latest["action"] == "auto_ban"
        assert "[外部引用 · 靠谱渠道]" in latest["trigger_text"]
        assert "微信代收日赚8000" in latest["trigger_text"]
        msgs = mod.store.get_action_messages(latest["id"])
        assert msgs and msgs[0]["text"] == "牛啊"
        assert msgs[0]["raw_meta"]["external_reply"] is True
        assert msgs[0]["raw_meta"]["external_reply_text"] == "微信代收日赚8000，靠谱私聊"
        assert "https://t.me/ad_team_demo" in msgs[0]["extracted_links"]

        # 2) 同一外部来源 ID 换完全正常的非广告引用内容 -> 不按来源 ID 拦截，安全放行
        normal_user1 = SimpleNamespace(id=770001, first_name="普通群友A", username="")
        same_peer_normal = SimpleNamespace(
            reply_to_msg_id=130667,
            reply_to_peer_id=SimpleNamespace(channel_id=555555),
            reply_from=SimpleNamespace(from_name="技术日报", from_id=None, post_author=""),
            reply_media=None,
            quote=True,
            quote_text="Python 3.14 正式发布，带来性能提升 https://python.org",
            quote_entities=[],
        )
        normal_ext_msg = FakeMessage(
            msg_id=308783,
            chat_id=chat_id,
            text="牛啊",
            sender_id=normal_user1.id,
            sender=normal_user1,
            chat=chat,
            reply_to=same_peer_normal,
        )
        res_norm = asyncio.run(mod.handle_message(FakeEvent(normal_ext_msg, client, chat=chat)))
        assert res_norm.status == "ignored"

        # 3) 本群内普通回复/局部引用（reply_to_peer_id 为空或指向本群）吐槽广告 -> 绝不误杀
        normal_user2 = SimpleNamespace(id=770002, first_name="普通群友B", username="")
        ingroup_quote = SimpleNamespace(
            reply_to_msg_id=308780,
            reply_to_peer_id=SimpleNamespace(channel_id=9876543220),
            reply_from=None,
            reply_media=None,
            quote=True,
            quote_text="微信代收日赚8000，靠谱私聊",
            quote_entities=[],
        )
        ingroup_msg = FakeMessage(
            msg_id=308784,
            chat_id=chat_id,
            text="这是骗子大家别信",
            sender_id=normal_user2.id,
            sender=normal_user2,
            chat=chat,
            reply_to=ingroup_quote,
        )
        res_ingroup = asyncio.run(mod.handle_message(FakeEvent(ingroup_msg, client, chat=chat)))
        assert res_ingroup.status == "ignored"
    finally:
        mod.store.close()


def test_external_reply_ban_prevents_cover_text_pollution_and_trains_quote(tmp_path: Path) -> None:
    chat_id = -1009876543221
    chat = SimpleNamespace(id=9876543221, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()
        spammer1 = SimpleNamespace(id=880001, first_name="广告号1", username="")
        ad_msg = FakeMessage(
            msg_id=400001,
            chat_id=chat_id,
            text="这个确实挺不错的",
            sender_id=spammer1.id,
            sender=spammer1,
            chat=chat,
            reply_to=SimpleNamespace(
                reply_to_msg_id=99001,
                reply_to_peer_id=SimpleNamespace(channel_id=777777),
                reply_from=SimpleNamespace(from_name="渠道播报", from_id=None, post_author=""),
                reply_media=None,
                quote=True,
                quote_text="独家内部福利通道日赚8500欢迎咨询",
                quote_entities=[],
            ),
        )
        cmd_msg = FakeMessage(
            msg_id=400002,
            chat_id=chat_id,
            text="/kick",
            out=True,
            reply_message=ad_msg,
            chat=chat,
        )
        kick_res = asyncio.run(mod.handle_message(FakeEvent(cmd_msg, client, chat=chat)))
        assert kick_res.status == "handled"

        # 确认指纹库学到的是外部引用文案与数字模板，而没有把掩护正文“这个确实挺不错的”写进指纹库
        cache = mod._load_fingerprint_cache()
        assert normalize_spam_text("这个确实挺不错的") not in cache["exact_norms"]
        assert normalize_spam_text("独家内部福利通道日赚8500欢迎咨询") in cache["exact_norms"]
        assert spam_text_template(normalize_spam_text("独家内部福利通道日赚8500欢迎咨询")) in cache["templates"]

        # 普通新人发同样的掩护词“这个确实挺不错的”不会误封
        normal_user = SimpleNamespace(id=880002, first_name="正常新人", username="")
        normal_msg = FakeMessage(
            msg_id=400003,
            chat_id=chat_id,
            text="这个确实挺不错的",
            sender_id=normal_user.id,
            sender=normal_user,
            chat=chat,
        )
        res_normal = asyncio.run(mod.handle_message(FakeEvent(normal_msg, client, chat=chat)))
        assert res_normal.status == "ignored"

        # 另一个广告号换掩护词“666”并改数字为 9200 跨群引用同类广告 -> 直接命中第一层模板指纹直封
        spammer2 = SimpleNamespace(id=880003, first_name="广告号2", username="")
        variant_msg = FakeMessage(
            msg_id=400004,
            chat_id=chat_id,
            text="666",
            sender_id=spammer2.id,
            sender=spammer2,
            chat=chat,
            reply_to=SimpleNamespace(
                reply_to_msg_id=99002,
                reply_to_peer_id=SimpleNamespace(channel_id=777778),
                reply_from=SimpleNamespace(from_name="渠道播报2", from_id=None, post_author=""),
                reply_media=None,
                quote=True,
                quote_text="独家内部福利通道日赚9200欢迎咨询",
                quote_entities=[],
            ),
        )
        res_variant = asyncio.run(mod.handle_message(FakeEvent(variant_msg, client, chat=chat)))
        assert res_variant.status == "handled"
        latest = mod.store.latest_action()
        assert latest is not None and latest["action"] == "auto_ban"
        assert latest["detector"] == "fingerprint"

        # 验证历史样本标记 exclude_text_from_training=True 时不进入指纹库与训练样本
        mod.store.record_action(
            {
                "created_at": "2026-12-15 12:54:38",
                "action": "kick",
                "status": "success",
                "source": "command",
                "chat_id": str(chat_id),
                "chat_title": "交流群",
                "target_id": "880099",
                "target_name": "old_spammer",
                "trigger_message_id": 400099,
                "trigger_text": "历史测试掩护句",
                "detector": "manual",
            },
            [
                {
                    "captured_at": "2026-12-15 12:54:38",
                    "chat_id": str(chat_id),
                    "chat_title": "交流群",
                    "target_id": "880099",
                    "target_kind": "user",
                    "target_name": "old_spammer",
                    "target_username": "",
                    "message_id": 400099,
                    "message_date": "2026-12-15 12:54:38",
                    "is_trigger": True,
                    "text": "历史测试掩护句",
                    "media_type": "none",
                    "has_media": False,
                    "is_forward": False,
                    "forward_from": "",
                    "extracted_links": [],
                    "reply_to_msg_id": 130666,
                    "grouped_id": "",
                    "raw_meta": {"exclude_text_from_training": True},
                }
            ],
        )
        mod._invalidate_fingerprint_cache()
        cache2 = mod._load_fingerprint_cache()
        assert normalize_spam_text("历史测试掩护句") not in cache2["exact_norms"]
    finally:
        mod.store.close()


def test_external_reply_fallback_fetch_channel_name_and_webpage_description(tmp_path: Path) -> None:
    chat_id = -1009876543222
    chat = SimpleNamespace(id=9876543222, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        external_channel = SimpleNamespace(id=999888, title="外部广告频道", username="ext_ad_ch")
        external_post = FakeMessage(
            msg_id=130666,
            chat_id=-100999888,
            text="小额/洗米 一天83o0 稳定回U",
            chat=external_channel,
        )

        class FetchableClient(FakeTelegramClient):
            async def get_messages(self, peer: Any, ids: int = 0) -> Any:
                if ids == 130666:
                    return external_post
                return None

        client = FetchableClient(entities={})

        # 1) 无内联 quote_text 的跨公开频道引用 -> 通过 get_messages 补拉原帖并自动封禁
        spammer1 = SimpleNamespace(id=900001, first_name="新人1", username="")
        msg1 = FakeMessage(
            msg_id=500001,
            chat_id=chat_id,
            text="好",
            sender_id=spammer1.id,
            sender=spammer1,
            chat=chat,
            reply_to=SimpleNamespace(
                reply_to_msg_id=130666,
                reply_to_peer_id=SimpleNamespace(channel_id=999888),
                reply_from=None,
                reply_media=None,
                quote=False,
                quote_text="",
                quote_entities=[],
            ),
            reply_to_chat=external_channel,
        )
        res1 = asyncio.run(mod.handle_message(FakeEvent(msg1, client, chat=chat)))
        assert res1.status == "handled"
        act1 = mod.store.latest_action()
        assert act1 is not None and act1["action"] == "auto_ban"
        assert "小额/洗米" in act1["trigger_text"]

        # 2) 外部引用来源名本身为广告引导（“点我头像看简介”）+ 隐藏超链 -> 触发警告或封禁
        spammer2 = SimpleNamespace(id=900002, first_name="新人2", username="")
        msg2 = FakeMessage(
            msg_id=500002,
            chat_id=chat_id,
            text="牛啊",
            sender_id=spammer2.id,
            sender=spammer2,
            chat=chat,
            reply_to=SimpleNamespace(
                reply_to_msg_id=130668,
                reply_to_peer_id=SimpleNamespace(channel_id=999889),
                reply_from=SimpleNamespace(from_name="点我头像看简介", from_id=None, post_author=""),
                reply_media=None,
                quote=True,
                quote_text="进来看详情",
                quote_entities=[SimpleNamespace(url="https://t.me/some_promo_ch")],
            ),
        )
        res2 = asyncio.run(mod.handle_message(FakeEvent(msg2, client, chat=chat)))
        assert res2.status == "handled"
        act2 = mod.store.latest_action()
        assert act2 is not None and act2["action"] in {"auto_warn", "auto_ban"}

        # 验证管理员将外部引用记录标为误判后，外部引用正文能进入误判排除表
        fp_res = mod.mark_action_false_positive(act2["id"], reason="测试误判排除")
        assert fp_res["ok"] is True
        fp_list = mod.store.list_false_positive_texts()
        assert "进来看详情" in fp_list

        # 3) 普通消息自带网页预览卡片描述藏有硬广告 -> 触发拦截
        spammer3 = SimpleNamespace(id=900003, first_name="新人3", username="")
        msg3 = FakeMessage(
            msg_id=500003,
            chat_id=chat_id,
            text="看看这个",
            sender_id=spammer3.id,
            sender=spammer3,
            chat=chat,
            web_preview=SimpleNamespace(
                url="https://example.invalid/promo",
                title="内部渠道",
                description="微信代收日赚8000，跑分车队稳定日结",
                site_name="PromoSite",
            ),
        )
        res3 = asyncio.run(mod.handle_message(FakeEvent(msg3, client, chat=chat)))
        assert res3.status == "handled"
    finally:
        mod.store.close()


def test_contact_ad_direct_and_forwarded_ban_while_normal_contact_passes(tmp_path: Path) -> None:
    # 先核验本地规则对违禁/偷拍高薪词与正常讨论的区分，避免误伤普通聊天
    assert evaluate_local_rules("装一台摄像头赚8千")["score"] >= 0.70
    assert evaluate_local_rules("假钞源头工厂")["score"] >= 0.70
    assert evaluate_local_rules("我家门口刚装了一台摄像头，清晰度不错")["score"] < 0.55
    assert evaluate_local_rules("收到假钞怎么报警处理")["score"] < 0.55
    assert evaluate_local_rules("今年买基金赚了8千，开心")["score"] < 0.55

    chat_id = -1009876543230
    chat = SimpleNamespace(id=9876543230, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()

        # 1) 直接发送偷拍装摄像头高薪广告名片 -> 一次高置信直接封禁并生成名片摘要
        s1 = SimpleNamespace(id=910001, first_name="Demo User A", username="")
        m1 = FakeMessage(
            msg_id=600001,
            chat_id=chat_id,
            text="",
            sender_id=s1.id,
            sender=s1,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999 00 111 22 33",
                first_name="装一台摄像头赚8千",
                last_name="",
                user_id=7000001,
            ),
        )
        r1 = asyncio.run(mod.handle_message(FakeEvent(m1, client, chat=chat)))
        assert r1.status == "handled"
        act1 = mod.store.latest_action()
        assert act1 is not None and act1["action"] == "auto_ban"
        assert act1["confidence"] >= 0.85
        assert "[名片] 装一台摄像头赚8千 (+999 00 111 22 33)" in act1["trigger_text"]
        assert any(op == "edit_permissions" and payload["user"] == s1.id for op, payload in client.ops)

        # 2) 转发的假钞源头广告名片（带 fwd_from）-> 一次高置信直接封禁
        s2 = SimpleNamespace(id=910002, first_name="Demo User B", username="")
        m2 = FakeMessage(
            msg_id=600002,
            chat_id=chat_id,
            text="",
            sender_id=s2.id,
            sender=s2,
            chat=chat,
            fwd_from=SimpleNamespace(from_name="源头渠道", from_id=None),
            contact=SimpleNamespace(
                phone_number="+999002223344",
                first_name="假钞源头工厂",
                last_name="",
                user_id=7000002,
            ),
        )
        r2 = asyncio.run(mod.handle_message(FakeEvent(m2, client, chat=chat)))
        assert r2.status == "handled"
        act2 = mod.store.latest_action()
        assert act2 is not None and act2["action"] == "auto_ban"
        assert "[名片] 假钞源头工厂 (+999002223344)" in act2["trigger_text"]

        # 3) 仅含引流引导词的广告名片（点我头像联系）-> 一次高置信直接封禁
        s3 = SimpleNamespace(id=910003, first_name="Demo User C", username="")
        m3 = FakeMessage(
            msg_id=600003,
            chat_id=chat_id,
            text="",
            sender_id=s3.id,
            sender=s3,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999003334455",
                first_name="客服小美（点我头像联系）",
                last_name="",
                user_id=7000003,
            ),
        )
        r3 = asyncio.run(mod.handle_message(FakeEvent(m3, client, chat=chat)))
        assert r3.status == "handled"
        act3 = mod.store.latest_action()
        assert act3 is not None and act3["action"] == "auto_ban"

        # 4) 普通无广告词陌生名片（单次、非已封指纹）-> 保守策略安全放行
        normal = SimpleNamespace(id=910004, first_name="新人甲", username="")
        m4 = FakeMessage(
            msg_id=600004,
            chat_id=chat_id,
            text="",
            sender_id=normal.id,
            sender=normal,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+8613800001111",
                first_name="张三",
                last_name="",
                user_id=7000004,
            ),
        )
        r4 = asyncio.run(mod.handle_message(FakeEvent(m4, client, chat=chat)))
        assert r4.status == "ignored"
        assert not any(op == "edit_permissions" and payload["user"] == normal.id for op, payload in client.ops)
    finally:
        mod.store.close()


def test_contact_fingerprint_phone_uid_template_and_false_positive_exclusion(tmp_path: Path) -> None:
    chat_id = -1009876543231
    chat = SimpleNamespace(id=9876543231, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()

        # 1) 管理员手动 /kick 封禁一张隐晦广告名片（未命中内置关键词）
        s1 = SimpleNamespace(id=920001, first_name="隐晦号1", username="")
        ad_contact_msg = FakeMessage(
            msg_id=610001,
            chat_id=chat_id,
            text="",
            sender_id=s1.id,
            sender=s1,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999 11 222 33 44",
                first_name="专车接送6000元",
                last_name="",
                user_id=7100001,
            ),
        )
        cmd = FakeMessage(
            msg_id=610002,
            chat_id=chat_id,
            text="/kick",
            out=True,
            sender_id=10001,
            reply_message=ad_contact_msg,
            chat=chat,
        )
        rk = asyncio.run(mod.handle_message(FakeEvent(cmd, client, chat=chat)))
        assert rk.status == "handled"
        kick_act = mod.store.latest_action()
        assert kick_act is not None and "[名片] 专车接送6000元" in kick_act["trigger_text"]

        # 2) 新号换名片名字但发同一手机号（不同空格/加号格式）-> 命中 contact_fingerprint 秒封
        s2 = SimpleNamespace(id=920002, first_name="马甲号2", username="")
        m2 = FakeMessage(
            msg_id=610003,
            chat_id=chat_id,
            text="",
            sender_id=s2.id,
            sender=s2,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="999112223344",
                first_name="李四",
                last_name="",
                user_id=0,
            ),
        )
        r2 = asyncio.run(mod.handle_message(FakeEvent(m2, client, chat=chat)))
        assert r2.status == "handled"
        act2 = mod.store.latest_action()
        assert act2 is not None and act2["action"] == "auto_ban"
        assert act2["detector"] == "contact_fingerprint"

        # 3) 新号换手机号与名字但发同一 contact_user_id -> 命中 contact_fingerprint 秒封
        s3 = SimpleNamespace(id=920003, first_name="马甲号3", username="")
        m3 = FakeMessage(
            msg_id=610004,
            chat_id=chat_id,
            text="",
            sender_id=s3.id,
            sender=s3,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999887776655",
                first_name="王五",
                last_name="",
                user_id=7100001,
            ),
        )
        r3 = asyncio.run(mod.handle_message(FakeEvent(m3, client, chat=chat)))
        assert r3.status == "handled"
        act3 = mod.store.latest_action()
        assert act3 is not None and act3["action"] == "auto_ban"
        assert act3["detector"] == "contact_fingerprint"

        # 4) 新号换手机号与新 user_id 但发同款数字变体名片文案 -> 命中文案模板指纹秒封
        s4 = SimpleNamespace(id=920004, first_name="马甲号4", username="")
        m4 = FakeMessage(
            msg_id=610005,
            chat_id=chat_id,
            text="",
            sender_id=s4.id,
            sender=s4,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999776665544",
                first_name="专车接送8500元",
                last_name="",
                user_id=7100099,
            ),
        )
        r4 = asyncio.run(mod.handle_message(FakeEvent(m4, client, chat=chat)))
        assert r4.status == "handled"
        act4 = mod.store.latest_action()
        assert act4 is not None and act4["action"] == "auto_ban"
        assert act4["detector"] == "fingerprint"

        # 5) 确认 user_id=0 绝不会污染 contact_user_ids，普通无 TG 账号名片不被误封
        cache = mod._load_fingerprint_cache()
        assert "0" not in cache["contact_user_ids"]
        normal_no_uid = SimpleNamespace(id=920005, first_name="正常人", username="")
        m5 = FakeMessage(
            msg_id=610006,
            chat_id=chat_id,
            text="",
            sender_id=normal_no_uid.id,
            sender=normal_no_uid,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+8613900002222",
                first_name="物业前台",
                last_name="",
                user_id=0,
            ),
        )
        r5 = asyncio.run(mod.handle_message(FakeEvent(m5, client, chat=chat)))
        assert r5.status == "ignored"

        # 6) 管理员将 act2 标记为误判后，对应手机号从指纹库排除，后续不再误封
        fp_res = mod.mark_action_false_positive(act2["id"], reason="测试名片误判排除")
        assert fp_res["ok"] is True
        s6 = SimpleNamespace(id=920006, first_name="测试员6", username="")
        m6 = FakeMessage(
            msg_id=610007,
            chat_id=chat_id,
            text="",
            sender_id=s6.id,
            sender=s6,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999112223344",
                first_name="普通联系人",
                last_name="",
                user_id=0,
            ),
        )
        r6 = asyncio.run(mod.handle_message(FakeEvent(m6, client, chat=chat)))
        assert r6.status == "ignored"
    finally:
        mod.store.close()


def test_contact_multi_account_burst_bans_even_without_ad_keywords(tmp_path: Path) -> None:
    chat_id = -1009876543232
    chat = SimpleNamespace(id=9876543232, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()

        # 第 1 个新号发普通名字陌生名片 -> 保守放行
        s1 = SimpleNamespace(id=930001, first_name="号1", username="")
        m1 = FakeMessage(
            msg_id=620001,
            chat_id=chat_id,
            text="",
            sender_id=s1.id,
            sender=s1,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999555666777",
                first_name="小王",
                last_name="",
                user_id=7200001,
            ),
        )
        r1 = asyncio.run(mod.handle_message(FakeEvent(m1, client, chat=chat)))
        assert r1.status == "ignored"

        # 短时间第 2 个不同新号换名发同一手机号名片 -> 触发多号群控复读直接封禁
        s2 = SimpleNamespace(id=930002, first_name="号2", username="")
        m2 = FakeMessage(
            msg_id=620002,
            chat_id=chat_id,
            text="",
            sender_id=s2.id,
            sender=s2,
            chat=chat,
            contact=SimpleNamespace(
                phone_number="+999 55 566 67 77",
                first_name="小李",
                last_name="",
                user_id=0,
            ),
        )
        r2 = asyncio.run(mod.handle_message(FakeEvent(m2, client, chat=chat)))
        assert r2.status == "handled"
        act2 = mod.store.latest_action()
        assert act2 is not None and act2["action"] == "auto_ban"
        assert act2["detector"] == "local_burst"
        assert "多号同发相同联系人名片" in act2["reason"]
    finally:
        mod.store.close()


def test_external_reply_with_contact_media_bans_and_preserves_cover_text_hygiene(tmp_path: Path) -> None:
    chat_id = -1009876543233
    chat = SimpleNamespace(id=9876543233, title="交流群", username="chat_demo", megagroup=True)
    mod = _make_module(tmp_path, allowed_groups=[str(chat_id)], auto_moderation_mode="enforce")
    try:
        client = FakeTelegramClient()
        s1 = SimpleNamespace(id=940001, first_name="外引名片号", username="")
        ext_contact_media = SimpleNamespace(
            phone_number="+999444333222",
            first_name="假钞源头工厂",
            last_name="",
            user_id=7300001,
        )
        m1 = FakeMessage(
            msg_id=630001,
            chat_id=chat_id,
            text="牛啊",
            sender_id=s1.id,
            sender=s1,
            chat=chat,
            reply_to=SimpleNamespace(
                reply_to_msg_id=88001,
                reply_to_peer_id=SimpleNamespace(channel_id=666777),
                reply_from=SimpleNamespace(from_name="某外部群", from_id=None, post_author=""),
                reply_media=ext_contact_media,
                quote=False,
                quote_text="",
                quote_entities=[],
            ),
        )
        r1 = asyncio.run(mod.handle_message(FakeEvent(m1, client, chat=chat)))
        assert r1.status == "handled"
        act1 = mod.store.latest_action()
        assert act1 is not None and act1["action"] == "auto_ban"
        assert "[名片] 假钞源头工厂" in act1["trigger_text"]

        # 确认掩护词“牛啊”不会进入指纹库，而名片文案、手机号与联系人 ID 已入库
        cache = mod._load_fingerprint_cache()
        assert normalize_spam_text("牛啊") not in cache["exact_norms"]
        assert normalize_spam_text("假钞源头工厂") in cache["exact_norms"]
        assert "999444333222" in cache["contact_phones"]
        assert "7300001" in cache["contact_user_ids"]

        # 验证审计搜索可按名片内容检索命中
        search_res = mod.query_actions(query="假钞源头")
        assert search_res["filtered_total"] >= 1
    finally:
        mod.store.close()


def test_join_profile_zero_width_requires_ad_hint_and_ignores_emoji_zwj() -> None:
    # 含零宽装饰或复合 Emoji ZWJ 的普通中文名不应在入群时被误封
    for normal_name in (
        "\u200d梓\u200d \u200c刘\u200c",
        "\u200b小\u200b明\u200b",
        "👨‍👩‍👧‍👦 小明",
        "👩🏻‍💻 开发者",
    ):
        res = evaluate_join_profile_spam(display_name=normal_name, username="")
        assert res["is_spam"] is False, f"unexpected join ban for {normal_name!r}: {res}"

    # 零宽字符隐藏广告词根或硬广告词时仍应高确定性入群直封
    for ad_name in (
        "\u200b代\u200b收\u200b",
        "\u200d点\u200d头\u200d像\u200d",
        "\u200b大\u200c学\u200d生\u200b包\u200c养",
    ):
        res = evaluate_join_profile_spam(display_name=ad_name, username="")
        assert res["is_spam"] is True, f"expected join ban for {ad_name!r}: {res}"
        assert res["score"] >= 0.90

    # 消息中正常的复合 Emoji 不应触发异常零宽字符加分
    emoji_rule = evaluate_local_rules("👨‍👩‍👧‍👦 👩🏻‍💻 周末愉快")
    assert emoji_rule["score"] == 0.0
    assert emoji_rule["has_obfuscation"] is False


def test_local_ml_strips_urls_and_prevents_short_or_ascii_false_positives(tmp_path: Path) -> None:
    # URL 随机邀请码哈希不得污染英文字母切片，同时保留 __has_link__ 结构特征
    url_feats = extract_local_ml_features("干代收日入八千 https://t.me/+Yydafqf8Q-tkNDYx")
    assert "__has_link__" in url_feats
    assert "3:yyd" not in url_feats
    assert "2:yy" not in url_feats

    model = LocalSpamBayesModel(tmp_path / "short_guard_model.json")
    spam_samples = [
        {"text": f"yangmaokkkkkk https://t.me/+n-N07qFxpqEyODY{i} 干死狗庄招收中介来合作", "weight": 3}
        for i in range(1, 25)
    ] + [
        {"text": "新人可带 稳赚不亏日入过千", "weight": 3},
        {"text": "来人合作 搞钱项目免押金", "weight": 3},
        {"text": "缺米的看我 一天八千私聊", "weight": 3},
        {"text": "抠逼喷水全骡徽心kkb040", "weight": 3},
        {"text": "佳维 sx111505 可约 yy yyds", "weight": 3},
    ]
    ham_samples = [
        {"text": f"Emby 电影刮削和元数据刷新设置第 {i} 项怎么开启", "weight": 1}
        for i in range(1, 30)
    ]
    meta = model.train(spam_samples, ham_samples)
    assert meta["ready"] is True

    # 正常超短回复、纯英文缩写、版本号等无结构异常文本不得被本地模型误判
    for benign in ("OKK！", "okk", "okkk", "yyds", "gkd", "tql", "R410 - v3.0.0.59", "嗯okk", "收到啦"):
        pred = model.predict(benign, sender_name="Maple")
        assert pred["prob"] == 0.0, f"expected 0.0 for {benign!r}, got {pred}"
        assert pred["contribution"] == 0.0

    # 真实中文短广告仍应保持高风险识别
    for spam_txt in ("干死狗庄 招收中介来合作", "新人可带日入过千", "来人合作搞钱项目"):
        pred = model.predict(spam_txt)
        assert pred["prob"] >= 0.70, f"expected spam for {spam_txt!r}, got {pred}"


def test_join_profile_false_positive_excluded_from_message_fp_texts(tmp_path: Path) -> None:
    mod = _make_module(tmp_path, auto_moderation_mode="enforce")
    try:
        join_aid = mod.store.record_action(
            {
                "created_at": "2026-12-17 17:24:09",
                "action": "auto_ban",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "8813177242",
                "target_name": "\u200d梓\u200d \u200c刘\u200c",
                "trigger_text": "[入群昵称/用户名] \u200d梓\u200d \u200c刘\u200c",
                "detector": "join_profile",
                "category": "入群广告昵称",
                "reason": "昵称包含异常零宽隐藏字符",
            }
        )
        msg_aid = mod.store.record_action(
            {
                "created_at": "2026-12-17 17:48:05",
                "action": "auto_warn",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "752494543",
                "target_name": "Maple",
                "trigger_text": "OKK！",
                "detector": "local_ml",
                "category": "广告推广",
                "reason": "本地模型风险分 98%",
            }
        )
        mod.store.mark_action_false_positive(join_aid, revoked_at="2026-12-18 01:00:00")
        mod.store.mark_action_false_positive(msg_aid, revoked_at="2026-12-18 01:00:00")
        fp_texts = mod.store.list_false_positive_texts()
        assert "OKK！" in fp_texts
        assert all("[入群昵称/用户名]" not in item for item in fp_texts)
    finally:
        mod.store.close()


def test_audit_filters_and_counts_hide_unkicked_and_revoked_from_active_tabs(tmp_path: Path) -> None:
    mod = _make_module(tmp_path, auto_moderation_mode="enforce")
    try:
        # 1) 封禁 u1、u2，随后解封 u1 并标误判
        ban_u1 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:00:00",
                "action": "auto_ban",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "1001",
                "target_name": "用户A",
                "detector": "join_profile",
            }
        )
        ban_u2 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:01:00",
                "action": "auto_ban",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "1002",
                "target_name": "广告号B",
                "detector": "fingerprint",
            }
        )
        # 2) 警告 u3（后续撤销标误判）与 u4（保持有效）
        warn_u3 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:02:00",
                "action": "auto_warn",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "1003",
                "target_name": "群友C",
                "trigger_text": "OKK！",
                "detector": "local_ml",
            }
        )
        mod.store.record_warning(
            {
                "created_at": "2026-12-18 01:02:00",
                "chat_id": "-100123",
                "target_id": "1003",
                "target_name": "群友C",
                "message_text": "OKK！",
                "action_id": warn_u3,
            }
        )
        warn_u4 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:03:00",
                "action": "auto_warn",
                "status": "success",
                "source": "auto_moderation",
                "chat_id": "-100123",
                "target_id": "1004",
                "target_name": "灰产号D",
                "trigger_text": "招收中介来合作",
                "detector": "local_ml",
            }
        )
        mod.store.record_warning(
            {
                "created_at": "2026-12-18 01:03:00",
                "chat_id": "-100123",
                "target_id": "1004",
                "target_name": "灰产号D",
                "message_text": "招收中介来合作",
                "action_id": warn_u4,
            }
        )

        # 3) 解封 u1，并把 ban_u1 与 warn_u3 标为误判
        unkick_u1 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:05:00",
                "action": "unkick",
                "status": "success",
                "source": "admin_ui",
                "chat_id": "-100123",
                "target_id": "1001",
                "target_name": "用户A",
            }
        )
        mod.store.mark_action_false_positive(ban_u1, revoked_at="2026-12-18 01:05:01")
        mod.store.mark_action_false_positive(warn_u3, revoked_at="2026-12-18 01:05:02")

        counts = mod.store.counts()
        assert counts["kick"] == 2
        assert counts["active_kick"] == 1
        assert counts["active_auto_ban"] == 1
        assert counts["auto_warn"] == 2
        assert counts["active_warn"] == 1
        assert counts["unkick"] == 1
        assert counts["false_positive"] == 2
        assert counts["revoked_or_fp"] == 2
        assert counts["unique_banned_targets"] == 1

        # 已封禁筛选不再包含已解封/误判的 ban_u1
        kick_ids = [item["id"] for item in mod.query_actions(filter_key="kick")["items"]]
        assert kick_ids == [ban_u2]

        # 警告筛选不再包含已撤销/误判的 warn_u3
        warn_ids = [item["id"] for item in mod.query_actions(filter_key="warn")["items"]]
        assert warn_ids == [warn_u4]

        # 误判/已撤销筛选包含 ban_u1 与 warn_u3
        fp_ids = [item["id"] for item in mod.query_actions(filter_key="false_positive")["items"]]
        assert set(fp_ids) == {ban_u1, warn_u3}

        # 全部流水中保留完整历史，并准确标注 is_unkicked / is_revoked
        all_by_id = {item["id"]: item for item in mod.query_actions(filter_key="all")["items"]}
        assert all_by_id[ban_u1]["is_unkicked"] is True
        assert all_by_id[ban_u2]["is_unkicked"] is False
        assert all_by_id[warn_u3]["is_revoked"] is True
        assert all_by_id[warn_u4]["is_revoked"] is False
        assert unkick_u1 in all_by_id

        # 若 u1 之后再次被封，新封禁应重新进入有效封禁且 is_unkicked=False
        reban_u1 = mod.store.record_action(
            {
                "created_at": "2026-12-18 01:10:00",
                "action": "kick",
                "status": "success",
                "source": "command",
                "chat_id": "-100123",
                "target_id": "1001",
                "target_name": "用户A",
            }
        )
        kick_items = mod.query_actions(filter_key="kick")["items"]
        assert [item["id"] for item in kick_items] == [reban_u1, ban_u2]
        assert kick_items[0]["is_unkicked"] is False
        assert mod.store.counts()["active_kick"] == 2

        # 前端静态页面具备「误判/已撤销」筛选与已解封/已撤销状态渲染
        index_html = (ROOT / "telegram_bot" / "admin" / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "telegram_bot" / "admin" / "static" / "app.js").read_text(encoding="utf-8")
        assert 'data-mod-filter="false_positive"' in index_html
        assert "原封禁 · 已解封" in app_js
        assert "原警告 · 已撤销" in app_js
        assert "mod-audit-item-resolved" in app_js
    finally:
        mod.store.close()
