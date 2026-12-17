from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig, ChatHistoryConfig
from telegram_bot.jobs import ChatHistoryBackfillJob
from telegram_bot.persistence import ChatHistoryStore


def _event(
    text: str,
    *,
    chat_id: int = -1001234567890,
    message_id: int = 1,
    sender_id: int = 88,
    date: datetime | None = None,
    edit_date: datetime | None = None,
    media: object | None = None,
) -> SimpleNamespace:
    message = SimpleNamespace(
        id=message_id,
        chat_id=chat_id,
        sender_id=sender_id,
        raw_text=text,
        message=text,
        date=date or datetime(2026, 7, 28, tzinfo=timezone.utc),
        edit_date=edit_date,
        reply_to_msg_id=None,
        out=False,
        media=media,
    )
    return SimpleNamespace(message=message, chat_id=chat_id, sender_id=sender_id)


def test_chat_history_records_text_only_and_skips_media_without_caption(tmp_path: Path) -> None:
    database_path = tmp_path / "chat-history.sqlite3"
    store = ChatHistoryStore(ChatHistoryConfig(database_path=str(database_path)), tmp_path)

    assert store.record_event(_event("一条普通消息", message_id=1)) is True
    assert store.record_event(_event("", message_id=2, media=object())) is False
    assert store.record_event(_event("图片说明文字", message_id=3, media=object())) is True

    messages = store.get_user_messages(-1001234567890, 88, 20)
    assert [message.message_id for message in messages] == [1, 3]
    assert [message.text for message in messages] == ["一条普通消息", "图片说明文字"]
    store.close()

    with closing(sqlite3.connect(database_path)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(chat_messages)")}
        count = connection.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
    assert count == 2
    assert not ({"blob", "media", "file", "file_path", "binary"} & columns)


def test_chat_history_edit_upserts_and_empty_edit_removes_text(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    sent_at = datetime(2026, 7, 28, 12, 0, tzinfo=timezone.utc)

    store.record_event(_event("初稿", message_id=7, date=sent_at))
    store.record_event(
        _event(
            "修订稿",
            message_id=7,
            date=sent_at,
            edit_date=sent_at + timedelta(minutes=1),
        )
    )

    messages = store.get_user_messages(-1001234567890, 88, 20)
    assert len(messages) == 1
    assert messages[0].text == "修订稿"
    assert messages[0].edited_at == sent_at + timedelta(minutes=1)

    store.record_event(_event("", message_id=7, date=sent_at, edit_date=sent_at + timedelta(minutes=2)))
    assert store.get_user_messages(-1001234567890, 88, 20) == []
    store.close()


def test_chat_history_queries_by_chat_sender_and_recent_limit(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    base = datetime(2026, 7, 28, 12, 0, tzinfo=timezone.utc)
    for message_id in range(1, 6):
        store.record_event(
            _event(
                f"消息 {message_id}",
                message_id=message_id,
                date=base + timedelta(minutes=message_id),
            )
        )
    store.record_event(_event("其他发送者", message_id=6, sender_id=99))
    store.record_event(_event("其他群", chat_id=-1009999999999, message_id=7))

    messages = store.get_user_messages(-1001234567890, 88, 3)

    assert [message.message_id for message in messages] == [3, 4, 5]
    assert [message.text for message in messages] == ["消息 3", "消息 4", "消息 5"]
    store.close()


def test_chat_history_batch_write_and_unlimited_user_query(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    events = [_event(f"消息 {message_id}", message_id=message_id) for message_id in range(1, 5202)]

    assert store.record_events(events) == 5201
    messages = store.get_user_messages(-1001234567890, 88, None)

    assert len(messages) == 5201
    assert messages[0].message_id == 1
    assert messages[-1].message_id == 5201
    store.close()


def test_chat_history_queries_one_sender_across_chats_without_message_id_collisions(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    store.record_event(_event("群一", chat_id=-1001, message_id=7, sender_id=88))
    store.record_event(_event("群二", chat_id=-1002, message_id=7, sender_id=88))
    store.record_event(_event("其他用户", chat_id=-1002, message_id=8, sender_id=99))

    messages = store.get_user_messages_across_chats([-1001, -1002], 88)

    assert [(item.chat_id, item.message_id, item.text) for item in messages] == [
        (-1002, 7, "群二"),
        (-1001, 7, "群一"),
    ]
    store.close()


def test_history_backfill_resumes_from_sqlite_checkpoint(tmp_path: Path) -> None:
    chat_id = "-1001234567890"
    history = [
        _event("第一条", message_id=1).message,
        _event("", message_id=2, media=object()).message,
        _event("第三条", message_id=3).message,
    ]

    class FakeTelegram:
        connected = True

        def __init__(self) -> None:
            self.min_ids: list[int] = []

        async def iter_history_messages(self, target: str, *, min_id: int = 0):
            assert target == chat_id
            self.min_ids.append(min_id)
            for message in history:
                if message.id > min_id:
                    yield message

    async def run_backfills() -> tuple[FakeTelegram, ChatHistoryStore]:
        telegram = FakeTelegram()
        config = ChatHistoryConfig(
            database_path=str(tmp_path / "chat-history.sqlite3"),
            backfill_enabled=True,
            backfill_batch_size=2,
        )
        store = ChatHistoryStore(config, tmp_path)
        telegram_config = AppConfig().telegram
        telegram_config.monitored_groups = [chat_id]
        job = ChatHistoryBackfillJob(config, telegram_config, telegram, store)

        await job.start()
        assert job._task is not None
        await job._task

        state = store.get_backfill_state(chat_id)
        assert state is not None
        assert state.is_complete is True
        assert state.last_message_id == 3
        assert state.scanned_messages == 3
        assert state.stored_messages == 2

        history.append(_event("第四条", message_id=4).message)
        await job.start()
        assert job._task is not None
        await job._task
        return telegram, store

    telegram, store = asyncio.run(run_backfills())

    assert telegram.min_ids == [0, 3]
    assert [item.message_id for item in store.get_user_messages(chat_id, 88, None)] == [1, 3, 4]
    state = store.get_backfill_state(chat_id)
    assert state is not None
    assert state.is_complete is True
    assert state.last_message_id == 4
    store.close()


def test_application_archives_monitored_event_before_module_dispatch(tmp_path: Path) -> None:
    config = AppConfig()
    config.chat_history.database_path = str(tmp_path / "chat-history.sqlite3")
    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    event = _event("需要长期保存的聊天", message_id=42)

    asyncio.run(app._on_telegram_message(event))

    messages = app.chat_history.get_user_messages(-1001234567890, 88, 10)
    assert [message.message_id for message in messages] == [42]
    assert messages[0].text == "需要长期保存的聊天"
    app.chat_history.close()


def test_disabled_chat_history_does_not_create_database(tmp_path: Path) -> None:
    database_path = tmp_path / "chat-history.sqlite3"
    store = ChatHistoryStore(
        ChatHistoryConfig(enabled=False, database_path=str(database_path)),
        tmp_path,
    )

    assert store.record_event(_event("不应保存", message_id=1)) is False
    assert store.get_user_messages(-1001234567890, 88, 10) == []
    store.close()

    assert database_path.exists() is False


def test_close_prevents_waiting_writer_from_reopening_database(tmp_path: Path) -> None:
    database_path = tmp_path / "chat-history.sqlite3"
    store = ChatHistoryStore(ChatHistoryConfig(database_path=str(database_path)), tmp_path)
    store.record_event(_event("关闭前", message_id=1))
    text_read = threading.Event()

    class WaitingMessage:
        id = 2
        chat_id = -1001234567890
        sender_id = 88
        date = datetime(2026, 7, 28, tzinfo=timezone.utc)
        edit_date = None
        reply_to_msg_id = None
        out = False

        @property
        def raw_text(self) -> str:
            text_read.set()
            return "关闭后不应写入"

    event = SimpleNamespace(message=WaitingMessage(), chat_id=-1001234567890, sender_id=88)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with store._lock:
            pending_write = executor.submit(store.record_event, event)
            assert text_read.wait(timeout=1)
            store.close()
        assert pending_write.result(timeout=1) is False

    with closing(sqlite3.connect(database_path)) as connection:
        rows = connection.execute("SELECT message_id, text FROM chat_messages ORDER BY message_id").fetchall()
    assert rows == [(1, "关闭前")]


def test_archive_initialization_failure_does_not_block_module_dispatch(tmp_path: Path) -> None:
    blocked_parent = tmp_path / "not-a-directory"
    blocked_parent.write_text("占位文件", encoding="utf-8")
    config = AppConfig()
    config.chat_history.database_path = str(blocked_parent / "chat-history.sqlite3")
    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    dispatched: list[object] = []

    async def dispatch_message(event: object) -> list[object]:
        dispatched.append(event)
        return []

    app.modules.dispatch_message = dispatch_message  # type: ignore[method-assign]
    event = _event("归档失败也要继续分发", message_id=9)

    with patch("telegram_bot.app.logger.exception"):
        asyncio.run(app._on_telegram_message(event))

    assert dispatched == [event]
    assert app.metrics.messages_seen == 1
    app.chat_history.close()


def test_chat_history_recent_messages_and_batch_lookup_by_ids(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    for message_id in range(1, 7):
        store.record_event(_event(f"群A消息 {message_id}", chat_id=-1001, message_id=message_id, sender_id=10 + message_id % 2))
    store.record_event(_event("群B消息 2", chat_id=-1002, message_id=2, sender_id=99))

    recent = store.get_recent_chat_messages(-1001, limit=3)
    assert [item.message_id for item in recent] == [4, 5, 6]
    assert [item.text for item in recent] == ["群A消息 4", "群A消息 5", "群A消息 6"]

    found = store.get_messages_by_ids(-1001, [2, 5, 999, 2])
    assert sorted(found) == [2, 5]
    assert found[2].text == "群A消息 2"
    assert found[5].text == "群A消息 5"
    store.close()


def test_chat_migrations_link_queries_and_keep_chronological_order(tmp_path: Path) -> None:
    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    old_chat = -500111222
    new_chat = -1009998887776
    base = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    # 迁移前普通群消息 ID 更大（全局编号），但时间更早
    store.record_events(
        [
            SimpleNamespace(
                id=119455,
                chat_id=old_chat,
                sender_id=101,
                sender=SimpleNamespace(id=101, username="alice", first_name="Alice", last_name=""),
                raw_text="迁移前第一条",
                message="迁移前第一条",
                date=base,
                edit_date=None,
                reply_to_msg_id=None,
                out=False,
            ),
            SimpleNamespace(
                id=119457,
                chat_id=old_chat,
                sender_id=102,
                sender=SimpleNamespace(id=102, username="bob", first_name="Bob", last_name=""),
                raw_text="迁移前第二条",
                message="迁移前第二条",
                date=base + timedelta(minutes=1),
                edit_date=None,
                reply_to_msg_id=None,
                out=False,
            ),
        ],
        fallback_chat_id=old_chat,
    )
    # 迁移后超级群消息 ID 从 1 重新起算，时间更晚
    store.record_event(_event("迁移后第一条", chat_id=new_chat, message_id=2, sender_id=101, date=base + timedelta(hours=1)))
    store.record_event(_event("迁移后第二条", chat_id=new_chat, message_id=3, sender_id=101, date=base + timedelta(hours=2)))
    assert store.record_chat_migration(old_chat, new_chat, migrated_from_max_id=119458) is True

    assert store.get_migrated_from_chat_ids(new_chat) == [old_chat]
    assert store.resolve_canonical_chat_id(old_chat) == new_chat
    assert store.count_user_messages(new_chat, 101) == 3
    assert store.count_user_messages_across_chats([new_chat], 101) == {new_chat: 3}

    user_msgs = store.get_user_messages(new_chat, 101, None)
    assert [(m.chat_id, m.message_id, m.text) for m in user_msgs] == [
        (old_chat, 119455, "迁移前第一条"),
        (new_chat, 2, "迁移后第一条"),
        (new_chat, 3, "迁移后第二条"),
    ]

    recent = store.get_recent_chat_messages(new_chat, limit=3)
    assert [(m.chat_id, m.message_id) for m in recent] == [
        (old_chat, 119457),
        (new_chat, 2),
        (new_chat, 3),
    ]

    # 范围查询（带新群 max_message_id）仍能无缝拼接迁移前消息，不被新群 max_message_id 过滤
    ranged = store.get_chat_messages_range(new_chat, max_message_id=3, limit=10)
    assert [(m.chat_id, m.message_id) for m in ranged] == [
        (old_chat, 119455),
        (old_chat, 119457),
        (new_chat, 2),
    ]

    # 指定 min_message_id（from_reply）仅查当前超级群
    from_reply = store.get_chat_messages_range(new_chat, min_message_id=2, limit=10)
    assert [(m.chat_id, m.message_id) for m in from_reply] == [(new_chat, 2), (new_chat, 3)]

    # 发言人资料也随批量回填同步入库，且跨迁移可解析
    assert store.resolve_sender_id_by_ref(new_chat, "bob") == 102
    active = store.get_active_senders(new_chat, limit=10)
    assert [item["sender_id"] for item in active] == [101, 102]
    assert active[0]["count"] == 3
    store.close()


def test_history_backfill_imports_pre_migration_group_and_reruns_when_queued(tmp_path: Path) -> None:
    old_chat = "-500111222"
    new_chat = "-1009998887776"
    extra_chat = "-1009999999999"
    base = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
    histories = {
        old_chat: [
            _event("旧群历史1", chat_id=int(old_chat), message_id=100, sender_id=11, date=base).message,
            _event("旧群历史2", chat_id=int(old_chat), message_id=101, sender_id=11, date=base + timedelta(minutes=1)).message,
        ],
        new_chat: [
            _event("新群消息1", chat_id=int(new_chat), message_id=2, sender_id=11, date=base + timedelta(hours=1)).message,
        ],
        extra_chat: [
            _event("追加群消息", chat_id=int(extra_chat), message_id=5, sender_id=22, date=base + timedelta(hours=2)).message,
        ],
    }

    class FakeTelegram:
        connected = True

        def __init__(self) -> None:
            self.calls: list[tuple[str, int]] = []
            self.in_new_chat = asyncio.Event()
            self.allow_finish = asyncio.Event()

        async def get_migrated_from_chat_id(self, chat_id: str) -> tuple[str, int] | None:
            if chat_id == new_chat:
                return old_chat, 102
            return None

        async def iter_history_messages(self, target: str, *, min_id: int = 0):
            self.calls.append((target, min_id))
            if target == new_chat:
                self.in_new_chat.set()
                await self.allow_finish.wait()
            for msg in histories.get(target, []):
                if msg.id > min_id:
                    yield msg

    async def scenario() -> ChatHistoryStore:
        telegram = FakeTelegram()
        config = ChatHistoryConfig(
            database_path=str(tmp_path / "chat-history.sqlite3"),
            backfill_enabled=True,
            backfill_batch_size=10,
        )
        store = ChatHistoryStore(config, tmp_path)
        tg_config = AppConfig().telegram
        tg_config.monitored_groups = [new_chat]
        job = ChatHistoryBackfillJob(config, tg_config, telegram, store)

        await job.start()
        await asyncio.wait_for(telegram.in_new_chat.wait(), timeout=2.0)
        # 在回填运行期间新增监听群并触发 start()，应自动排队追加回填
        tg_config.monitored_groups.append(extra_chat)
        await job.start()
        telegram.allow_finish.set()
        assert job._task is not None
        await job._task
        return store

    store = asyncio.run(scenario())
    assert store.get_migrated_from_chat_ids(new_chat) == [int(old_chat)]
    assert store.count_user_messages(new_chat, 11) == 3
    assert store.count_user_messages(extra_chat, 22) == 1
    assert store.get_backfill_state(old_chat).is_complete is True  # type: ignore[union-attr]
    assert store.get_backfill_state(new_chat).is_complete is True  # type: ignore[union-attr]
    assert store.get_backfill_state(extra_chat).is_complete is True  # type: ignore[union-attr]
    store.close()


def test_chat_summary_deep_report_and_user_profile_handle_migrated_chat_history(tmp_path: Path) -> None:
    from telegram_bot.modules.chat_summary import SummaryMessage, _merge_messages
    from telegram_bot.modules.deep_report import _merge_report_messages
    from telegram_bot.modules.deep_report_analytics import ReportMessage
    from telegram_bot.modules.user_profile import (
        ProfileChatScope,
        collect_archived_profile_samples,
        collect_archived_profile_samples_across_chats,
        merge_profile_samples,
    )

    old_chat = -500111222
    new_chat = -1009998887776
    t0 = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 12, 17, 11, 0, tzinfo=timezone.utc)

    store = ChatHistoryStore(
        ChatHistoryConfig(database_path=str(tmp_path / "chat-history.sqlite3")),
        tmp_path,
    )
    store.record_event(_event("旧群消息", chat_id=old_chat, message_id=119457, sender_id=88, date=t0))
    store.record_event(_event("新群消息", chat_id=new_chat, message_id=5, sender_id=88, date=t1))
    store.record_chat_migration(old_chat, new_chat)

    # chat_summary 跨迁移合并排序
    merged_summary = _merge_messages(
        [
            SummaryMessage(119457, 88, "A", "", t0, "旧群消息", chat_id=old_chat),
            SummaryMessage(5, 88, "A", "", t1, "新群消息", chat_id=new_chat),
        ],
        [],
        limit=10,
        from_reply=False,
        primary_chat_id=new_chat,
    )
    assert [(m.chat_id, m.message_id) for m in merged_summary] == [(old_chat, 119457), (new_chat, 5)]

    # deep_report 跨迁移合并排序
    merged_report = _merge_report_messages(
        [
            ReportMessage(119457, 88, "A", "", t0, "旧群消息", chat_id=old_chat),
            ReportMessage(5, 88, "A", "", t1, "新群消息", chat_id=new_chat),
        ],
        [],
        limit=10,
        primary_chat_id=new_chat,
    )
    assert [(m.chat_id, m.message_id) for m in merged_report] == [(old_chat, 119457), (new_chat, 5)]

    # user_profile 单群与跨群画像均能保留旧群消息，且旧普通群不生成错误 t.me/c 链接
    single_samples = collect_archived_profile_samples(store, new_chat, 88, 10, [])
    assert [(s.chat_id, s.raw_message_id, s.link) for s in single_samples] == [
        (old_chat, 119457, ""),
        (new_chat, 5, "https://t.me/c/9998887776/5"),
    ]
    merged_samples = merge_profile_samples(single_samples, [], 10)
    assert [(s.chat_id, s.raw_message_id) for s in merged_samples] == [(old_chat, 119457), (new_chat, 5)]

    across = collect_archived_profile_samples_across_chats(
        store,
        [ProfileChatScope(new_chat, "新群名", "")],
        88,
        [],
    )
    assert [(s.source_label, s.chat_id, s.raw_message_id, s.link) for s in across] == [
        ("新群名", old_chat, 119457, ""),
        ("新群名", new_chat, 5, "https://t.me/c/9998887776/5"),
    ]
    store.close()
