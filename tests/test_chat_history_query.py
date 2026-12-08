from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import (
    AppConfig,
    ChatHistoryConfig,
    ChatHistoryQueryConfig,
    TelegramConfig,
)
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.chat_history_query import (
    ChatHistoryQueryModule,
    format_stat_message,
    parse_recall_command,
    parse_stat_command,
)
from telegram_bot.persistence import ChatHistoryStore, extract_media_placeholder
from telegram_bot.telegram.client import TelegramAdapter


class _FakeTotalList(list):
    def __init__(self, total: int) -> None:
        super().__init__()
        self.total = total


class _FakeClient:
    def __init__(
        self,
        *,
        entities: dict[Any, Any] | None = None,
        live_counts: dict[tuple[int, int], int] | None = None,
        fail_live: bool = False,
        me: Any = None,
    ) -> None:
        self.entities = dict(entities or {})
        self.live_counts = dict(live_counts or {})
        self.fail_live = fail_live
        self.me = me or SimpleNamespace(id=1000, username="my_self", first_name="我自己", last_name="")
        self.sent: list[dict[str, Any]] = []
        self.get_messages_calls: list[dict[str, Any]] = []

    async def get_me(self) -> Any:
        return self.me

    async def get_entity(self, lookup: Any) -> Any:
        if lookup in self.entities:
            return self.entities[lookup]
        if isinstance(lookup, str) and lookup.lstrip("@") in self.entities:
            return self.entities[lookup.lstrip("@")]
        raise ValueError(f"entity not found: {lookup}")

    async def get_messages(self, chat_id: int, *, from_user: Any = None, limit: int = 0) -> Any:
        self.get_messages_calls.append({"chat_id": chat_id, "from_user": from_user, "limit": limit})
        if self.fail_live:
            raise RuntimeError("RPC error")
        uid = getattr(from_user, "id", from_user)
        return _FakeTotalList(self.live_counts.get((int(chat_id), int(uid)), 0))

    async def send_message(self, target: Any, text: str, **kwargs: Any) -> Any:
        self.sent.append({"target": target, "text": text, "kwargs": kwargs})
        return SimpleNamespace(chat_id=target, id=9000 + len(self.sent), raw_text=text)


def _make_message_event(
    text: str,
    *,
    chat_id: int = -1001234567890,
    chat_title: str = "Audiences Chat 2.0",
    message_id: int = 100,
    sender_id: int = 1000,
    sender: Any = None,
    out: bool = True,
    replied: Any = None,
    client: Any = None,
    date: datetime | None = None,
    media: Any = None,
    photo: Any = None,
    sticker: Any = None,
) -> SimpleNamespace:
    deleted_flag = {"deleted": False}

    async def _delete() -> None:
        deleted_flag["deleted"] = True

    async def _get_reply_message() -> Any:
        return replied

    chat = SimpleNamespace(id=chat_id, title=chat_title, username="")
    msg = SimpleNamespace(
        id=message_id,
        chat_id=chat_id,
        sender_id=sender_id,
        sender=sender,
        raw_text=text,
        message=text,
        out=out,
        is_reply=replied is not None,
        reply_to_msg_id=getattr(replied, "id", None),
        date=date or datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc),
        edit_date=None,
        media=media,
        photo=photo,
        sticker=sticker,
        delete=_delete,
        get_reply_message=_get_reply_message,
        _deleted_flag=deleted_flag,
    )
    return SimpleNamespace(
        message=msg,
        chat_id=chat_id,
        sender_id=sender_id,
        sender=sender,
        chat=chat,
        client=client,
        out=out,
    )


def _make_module(
    tmp_path: Path,
    *,
    config: ChatHistoryQueryConfig | None = None,
    telegram_config: TelegramConfig | None = None,
) -> tuple[ChatHistoryQueryModule, ChatHistoryStore]:
    store = ChatHistoryStore(
        ChatHistoryConfig(enabled=True, database_path=str(tmp_path / "chat_history.sqlite3")),
        tmp_path,
    )
    cfg = config or ChatHistoryQueryConfig()
    card = ModuleCard(
        id="chat_history_query",
        name="聊天历史",
        description="test",
        category="media",
        enabled=True,
    )
    module = ChatHistoryQueryModule(card, cfg, tmp_path, store, telegram_config or TelegramConfig())
    return module, store


def test_parse_stat_and_recall_commands() -> None:
    cfg = ChatHistoryQueryConfig()

    assert parse_stat_command("/stat", cfg) == parse_stat_command("/STAT", cfg)
    assert parse_stat_command("/status", cfg) is None
    assert parse_stat_command("发言统计 好像不对", cfg) is None

    cmd = parse_stat_command("/tj @Fang_zuming live all", cfg)
    assert cmd is not None
    assert cmd.target_ref == "@Fang_zuming"
    assert cmd.force_live is True
    assert cmd.all_groups is True

    rcmd = parse_recall_command("/recall 5", cfg)
    assert rcmd is not None
    assert rcmd.limit == 5
    assert rcmd.target_ref == ""

    rcmd_user = parse_recall_command("查撤回 @Fang_zuming 3 me", cfg)
    assert rcmd_user is not None
    assert rcmd_user.target_ref == "@Fang_zuming"
    assert rcmd_user.limit == 3
    assert rcmd_user.delivery_override == "saved"

    rcmd_uid = parse_recall_command("/ch 123456789 2 here", cfg)
    assert rcmd_uid is not None
    assert rcmd_uid.target_ref == "123456789"
    assert rcmd_uid.limit == 2
    assert rcmd_uid.delivery_override == "group"

    assert parse_recall_command("查撤回 今天怎么了", cfg) is None


def test_stat_reply_uses_local_when_backfill_complete_and_live_when_incomplete(tmp_path: Path) -> None:
    module, store = _make_module(tmp_path)
    chat_id = -1001234567890
    target_user = SimpleNamespace(id=777, username="Fang_zuming", first_name="Fang", last_name="")
    replied = SimpleNamespace(id=50, sender_id=777, sender=target_user, raw_text="你好")

    for i in range(1, 6):
        store.record_event(
            _make_message_event(
                f"历史消息 {i}",
                chat_id=chat_id,
                message_id=i,
                sender_id=777,
                sender=target_user,
                out=False,
            )
        )

    client = _FakeClient(
        entities={"Fang_zuming": target_user, 777: target_user},
        live_counts={(chat_id, 777): 29092},
    )

    # 未回填完成：自动降级为现查，删除原指令，单独发送且不传 reply_to
    ev1 = _make_message_event("/stat", chat_id=chat_id, message_id=201, replied=replied, client=client)
    res1 = asyncio.run(module.handle_message(ev1))
    assert res1.status == "handled"
    assert ev1.message._deleted_flag["deleted"] is True
    assert len(client.sent) == 1
    assert "reply_to" not in client.sent[0]["kwargs"]
    assert client.sent[0]["kwargs"].get("parse_mode") == "html"
    assert client.sent[0]["target"] == chat_id
    assert client.sent[0]["text"] == (
        "<b>发言统计</b>\n"
        "<blockquote><b>@Fang_zuming</b>\n"
        "Audiences Chat 2.0 · <code>29,092</code> 条\n"
        "来源：现查</blockquote>"
    )

    # 标记该群回填完成后：优先走本地缓存
    store.mark_backfill_complete(chat_id, 100)
    ev2 = _make_message_event("/stat", chat_id=chat_id, message_id=202, replied=replied, client=client)
    res2 = asyncio.run(module.handle_message(ev2))
    assert res2.status == "handled"
    assert client.sent[1]["text"] == (
        "<b>发言统计</b>\n"
        "<blockquote><b>@Fang_zuming</b>\n"
        "Audiences Chat 2.0 · <code>5</code> 条\n"
        "来源：缓存</blockquote>"
    )

    # 带 live 参数时强制现查
    ev3 = _make_message_event("/stat @Fang_zuming live", chat_id=chat_id, message_id=203, client=client)
    res3 = asyncio.run(module.handle_message(ev3))
    assert res3.status == "handled"
    assert client.sent[2]["text"] == (
        "<b>发言统计</b>\n"
        "<blockquote><b>@Fang_zuming</b>\n"
        "Audiences Chat 2.0 · <code>29,092</code> 条\n"
        "来源：现查</blockquote>"
    )
    store.close()


def test_stat_all_groups_aggregates_local_and_live(tmp_path: Path) -> None:
    tg_cfg = TelegramConfig(
        monitored_groups=["-1001", "-1002"],
        monitored_group_meta={
            "-1001": {"title": "群一", "username": "", "kind": "group"},
            "-1002": {"title": "群二", "username": "", "kind": "group"},
        },
    )
    module, store = _make_module(tmp_path, telegram_config=tg_cfg)
    target = SimpleNamespace(id=555, username="alice", first_name="Alice", last_name="")
    for i in range(1, 4):
        store.record_event(_make_message_event(f"msg {i}", chat_id=-1001, message_id=i, sender_id=555, sender=target, out=False))
    store.mark_backfill_complete(-1001, 10)

    client = _FakeClient(
        entities={"alice": target, 555: target},
        live_counts={(-1002, 555): 12},
    )
    ev = _make_message_event("/stat @alice all", chat_id=-1001, chat_title="群一", message_id=300, client=client)
    res = asyncio.run(module.handle_message(ev))
    assert res.status == "handled"
    assert client.sent[0]["text"] == format_stat_message(
        user_label="@alice",
        entries=[("群二", 12), ("群一", 3)],
        source_label="缓存 + 现查",
        include_total=True,
    )
    assert "<b>发言统计 · 跨群汇总</b>" in client.sent[0]["text"]
    assert "来源：缓存 + 现查" in client.sent[0]["text"]
    store.close()


def test_recall_captures_text_and_media_stubs_and_ignores_self_deletes(tmp_path: Path) -> None:
    module, store = _make_module(tmp_path)
    chat_id = -1002222222222
    alice = SimpleNamespace(id=101, username="alice", first_name="Alice", last_name="")
    bob = SimpleNamespace(id=202, username="", first_name="Bob", last_name="Lee")
    base_dt = datetime(2026, 12, 8, 6, 0, tzinfo=timezone.utc)

    # 1. 他人文字消息
    store.record_event(
        _make_message_event(
            "悄悄说一句 <script>alert(1)</script>",
            chat_id=chat_id,
            message_id=10,
            sender_id=101,
            sender=alice,
            out=False,
            date=base_dt,
        )
    )
    # 2. 他人纯图片消息（无文字，仅记类型占位）
    media_ev = _make_message_event(
        "",
        chat_id=chat_id,
        message_id=11,
        sender_id=202,
        sender=bob,
        out=False,
        date=base_dt + timedelta(seconds=10),
        media=SimpleNamespace(),
        photo=object(),
    )
    assert extract_media_placeholder(media_ev.message) == "[图片]"
    assert store.record_media_stub(media_ev) is True
    # 3. 本账号发出的指令消息（后续被自动删除，不应污染防撤回记录）
    store.record_event(
        _make_message_event(
            "/recall",
            chat_id=chat_id,
            message_id=12,
            sender_id=1000,
            out=True,
            date=base_dt + timedelta(seconds=20),
        )
    )

    deleted_event = SimpleNamespace(chat_id=chat_id, deleted_ids=[10, 11, 12])
    captured_count = asyncio.run(module.handle_deleted_event(deleted_event))
    assert captured_count == 2

    # 原始 chat_messages 中的文字依然完整留存
    assert store.count_user_messages(chat_id, 101) == 1

    client = _FakeClient(entities={"alice": alice, 101: alice, 202: bob})

    # 默认查最近 1 条（群内最新撤回）：发到当前群时隐藏群名，短内容不折叠
    ev_q1 = _make_message_event("/recall", chat_id=chat_id, chat_title="测试群", message_id=20, client=client)
    res_q1 = asyncio.run(module.handle_message(ev_q1))
    assert res_q1.status == "handled"
    assert ev_q1.message._deleted_flag["deleted"] is True
    assert client.sent[0]["target"] == chat_id
    assert "reply_to" not in client.sent[0]["kwargs"]
    assert client.sent[0]["text"].startswith("<b>撤回消息</b>\n<blockquote>")
    assert "测试群" not in client.sent[0]["text"]
    assert "<i>[图片]（未保存媒体文件）</i>" in client.sent[0]["text"]
    assert "Bob Lee" in client.sent[0]["text"]

    # 查最近 2 条并单次私发到收藏夹：显示群名，确认 HTML 转义生效且无嵌套 blockquote
    ev_q2 = _make_message_event("/recall 2 me", chat_id=chat_id, chat_title="测试群", message_id=21, client=client)
    res_q2 = asyncio.run(module.handle_message(ev_q2))
    assert res_q2.status == "handled"
    assert client.sent[1]["target"] == "me"
    assert "<b>最近撤回 · 测试群（2 条）</b>" in client.sent[1]["text"]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in client.sent[1]["text"]
    assert "@alice" in client.sent[1]["text"]
    assert client.sent[1]["text"].count("</blockquote>") == 2

    # 按人过滤（通过 @username）
    ev_q3 = _make_message_event("/recall @alice", chat_id=chat_id, chat_title="测试群", message_id=22, client=client)
    res_q3 = asyncio.run(module.handle_message(ev_q3))
    assert res_q3.status == "handled"
    assert client.sent[2]["target"] == chat_id
    assert "@alice" in client.sent[2]["text"]
    assert "Bob Lee" not in client.sent[2]["text"]

    # 配置为默认私发收藏夹：单条也显示来源群名
    module.update_config({"recall_delivery": "saved"})
    ev_q4 = _make_message_event("/ch", chat_id=chat_id, chat_title="测试群", message_id=23, client=client)
    res_q4 = asyncio.run(module.handle_message(ev_q4))
    assert res_q4.status == "handled"
    assert client.sent[3]["target"] == "me"
    assert client.sent[3]["text"].startswith("<b>撤回消息 · 测试群</b>\n<blockquote>")

    # 长文本单条自动折叠；3 条及以上多条撤回自动折叠
    long_text = "第一行\n第二行\n第三行\n第四行，用于触发自动折叠测试"
    store.record_event(
        _make_message_event(
            long_text,
            chat_id=chat_id,
            message_id=13,
            sender_id=101,
            sender=alice,
            out=False,
            date=base_dt + timedelta(seconds=30),
        )
    )
    assert asyncio.run(module.handle_deleted_event(SimpleNamespace(chat_id=chat_id, deleted_ids=[13]))) == 1
    ev_q5 = _make_message_event("/recall here", chat_id=chat_id, chat_title="测试群", message_id=24, client=client)
    asyncio.run(module.handle_message(ev_q5))
    assert "<blockquote expandable>" in client.sent[4]["text"]
    assert client.sent[4]["text"].count("<blockquote") == 1

    ev_q6 = _make_message_event("/recall 3 here", chat_id=chat_id, chat_title="测试群", message_id=25, client=client)
    asyncio.run(module.handle_message(ev_q6))
    assert client.sent[5]["text"].count("<blockquote expandable>") == 3
    store.close()


def test_app_end_to_end_media_stub_and_deleted_callback(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.chat_history.database_path = str(tmp_path / "chat.sqlite3")
    cfg.modules.chat_history_query = True
    app = TelegramBotApplication(cfg, tmp_path / "config.json", project_root=tmp_path)
    chat_id = -1003333333333
    sender = SimpleNamespace(id=303, username="charlie", first_name="Charlie", last_name="")

    # 收到纯贴纸消息 -> 记录到 media_stubs，不写入 chat_messages
    sticker_ev = _make_message_event(
        "",
        chat_id=chat_id,
        message_id=501,
        sender_id=303,
        sender=sender,
        out=False,
        media=SimpleNamespace(),
        sticker=object(),
    )
    asyncio.run(app._on_telegram_message(sticker_ev))
    assert app.chat_history.count_user_messages(chat_id, 303) == 0

    # 模拟 Telethon 触发删除事件
    asyncio.run(app.telegram._handle_deleted_event(SimpleNamespace(chat_id=chat_id, deleted_ids=[501])))
    recalled = app.chat_history.get_recalled_messages(chat_id, limit=5)
    assert len(recalled) == 1
    assert recalled[0].content == "[贴纸]"
    assert recalled[0].sender_username == "charlie"

    # 模块配置更新持久化
    updated = app.update_module(
        "chat_history_query",
        {
            "enabled": True,
            "config": {
                "stat_command_prefixes": ["/stat", "/cnt"],
                "recall_delivery": "saved",
                "recall_default_limit": 3,
                "recall_max_limit": 15,
                "recall_retention_days": 60,
            },
        },
    )
    assert updated is not None
    assert updated["config"]["recall_delivery"] == "saved"
    assert updated["config"]["recall_default_limit"] == 3
    loaded = AppConfig.load(tmp_path / "config.json")
    assert loaded.modules.chat_history_query is True
    assert loaded.chat_history_query.stat_command_prefixes == ["/stat", "/cnt"]
    assert loaded.chat_history_query.recall_retention_days == 60
    app.chat_history.close()


def test_telegram_adapter_skips_unscoped_deleted_when_only_supergroups_monitored(tmp_path: Path) -> None:
    received: list[Any] = []

    async def on_msg(_event: Any) -> None:
        return None

    async def on_del(event: Any) -> None:
        received.append(event)

    adapter = TelegramAdapter(
        TelegramConfig(monitored_groups=["-1001234567890"]),
        tmp_path,
        on_msg,
        deleted_callback=on_del,
    )
    # 仅监控超级群时，无 chat_id 的删除事件直接忽略
    asyncio.run(adapter._handle_deleted_event(SimpleNamespace(chat_id=None, deleted_ids=[1])))
    assert received == []
    # 监控群的删除事件正常转发
    asyncio.run(adapter._handle_deleted_event(SimpleNamespace(chat_id=-1001234567890, deleted_ids=[2])))
    assert len(received) == 1
    # 未监控群的删除事件被过滤
    asyncio.run(adapter._handle_deleted_event(SimpleNamespace(chat_id=-1009999999999, deleted_ids=[3])))
    assert len(received) == 1
