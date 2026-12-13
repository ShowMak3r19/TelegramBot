from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot.config import AIConfig, AIProviderConfig, ChatHistoryConfig, ChatSummaryConfig
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.chat_summary import (
    ChatSummaryModule,
    extract_chat_summary_command,
    format_summary_result,
    render_markdown_to_telegram_html,
)
from telegram_bot.persistence import ChatHistoryStore
from telegram_bot.shared.telegram_io import TELEGRAM_SAFE_TEXT_LIMIT


class _FakeSender:
    def __init__(self, sender_id: int, username: str = "", first_name: str = "", last_name: str = "") -> None:
        self.id = sender_id
        self.username = username
        self.first_name = first_name
        self.last_name = last_name


class _FakeMessage:
    def __init__(
        self,
        *,
        msg_id: int,
        chat_id: int = -1001234567890,
        sender_id: int = 1001,
        text: str = "",
        out: bool = True,
        date: datetime | None = None,
        reply_to_msg_id: int | None = None,
        replied: Any = None,
        sender: Any = None,
        allow_delete: bool = True,
    ) -> None:
        self.id = msg_id
        self.chat_id = chat_id
        self.sender_id = sender_id
        self.raw_text = text
        self.message = text
        self.out = out
        self.date = date or datetime.now(timezone.utc)
        self.reply_to_msg_id = reply_to_msg_id
        self.is_reply = replied is not None or reply_to_msg_id is not None
        self._replied = replied
        self.sender = sender
        self._allow_delete = allow_delete
        self.deleted = False
        self.edits: list[str] = []

    async def get_reply_message(self) -> Any:
        return self._replied

    async def delete(self) -> None:
        if not self._allow_delete:
            raise RuntimeError("delete blocked")
        self.deleted = True

    async def edit(self, text: str, **kwargs: Any) -> None:
        self.edits.append(text)
        self.raw_text = text
        self.message = text


class _FakeClient:
    def __init__(self, live_messages: list[_FakeMessage] | None = None, entities: dict[int, Any] | None = None) -> None:
        self.live_messages = list(live_messages or [])
        self.entities = dict(entities or {})
        self.sent: list[_FakeMessage] = []
        self.iter_calls: list[dict[str, Any]] = []

    async def send_message(self, chat_id: Any, text: str, **kwargs: Any) -> _FakeMessage:
        msg = _FakeMessage(msg_id=99000 + len(self.sent) + 1, chat_id=chat_id, text=text, out=True)
        self.sent.append(msg)
        return msg

    async def iter_messages(self, chat_id: Any, **kwargs: Any):
        self.iter_calls.append({"chat_id": chat_id, **kwargs})
        max_id = kwargs.get("max_id")
        min_id = kwargs.get("min_id")
        reverse = bool(kwargs.get("reverse", False))
        limit = int(kwargs.get("limit") or 100)
        items = [m for m in self.live_messages if m.chat_id == chat_id]
        if max_id is not None:
            items = [m for m in items if m.id < max_id]
        if min_id is not None:
            items = [m for m in items if m.id > min_id]
        items.sort(key=lambda m: m.id, reverse=not reverse)
        for item in items[:limit]:
            yield item

    async def get_entity(self, entity_id: Any) -> Any:
        if entity_id in self.entities:
            return self.entities[entity_id]
        raise LookupError(f"unknown entity {entity_id}")


class _FakeEvent:
    def __init__(self, message: _FakeMessage, client: _FakeClient | None = None) -> None:
        self.message = message
        self.chat_id = message.chat_id
        self.out = message.out
        self.client = client or _FakeClient()


def _make_module(
    tmp_path: Path,
    *,
    config: ChatSummaryConfig | None = None,
    ai_config: AIConfig | None = None,
    store: ChatHistoryStore | None = None,
) -> ChatSummaryModule:
    cfg = config or ChatSummaryConfig()
    ai_cfg = ai_config or AIConfig(
        reply_provider=AIProviderConfig(
            name="default",
            provider_type="openai",
            base_url="https://api.example.com/v1",
            api_key="sk-test-key",
            model="gpt-5.4",
            enabled=True,
        )
    )
    card = ModuleCard(id="chat_summary", name="群聊分析", description="test", category="ai", enabled=True)
    return ChatSummaryModule(card, cfg, ai_cfg, project_root=tmp_path, chat_history=store)


def test_extract_chat_summary_command_variants() -> None:
    cfg = ChatSummaryConfig(default_limit=200, min_limit=10, max_limit=2000)

    # 默认总结
    cmd = extract_chat_summary_command("/sum", False, cfg)
    assert cmd is not None
    assert cmd.scope_kind == "count"
    assert cmd.limit == 200
    assert cmd.question == ""
    assert cmd.explicit_scope is False

    # 中文前缀防误触：紧跟文字不应触发，必须独立或接空白
    assert extract_chat_summary_command("总结一下刚才的讨论", False, cfg) is None
    assert extract_chat_summary_command("分析得很有道理", False, cfg) is None
    assert extract_chat_summary_command("帮我总结一下", False, cfg) is None
    zh_cmd = extract_chat_summary_command("总结 300 大家在吵什么？", False, cfg)
    assert zh_cmd is not None
    assert zh_cmd.scope_kind == "count"
    assert zh_cmd.limit == 300
    assert zh_cmd.question == "大家在吵什么？"

    # 带“条”后缀与夹逼上限
    cmd_tiao = extract_chat_summary_command("/zj 5000条 看看技术观点", False, cfg)
    assert cmd_tiao is not None
    assert cmd_tiao.limit == 2000
    assert cmd_tiao.question == "看看技术观点"

    cmd_space_tiao = extract_chat_summary_command("/sum 5 条 测试下限", False, cfg)
    assert cmd_space_tiao is not None
    assert cmd_space_tiao.limit == 10
    assert cmd_space_tiao.question == "测试下限"

    # 时间窗：小时/分钟/天/今天
    cmd_h = extract_chat_summary_command("/sum 2h 甲同学和乙同学聊了啥", False, cfg)
    assert cmd_h is not None
    assert cmd_h.scope_kind == "duration"
    assert cmd_h.duration_seconds == 7200
    assert cmd_h.question == "甲同学和乙同学聊了啥"

    cmd_m = extract_chat_summary_command("分析 30分钟", False, cfg)
    assert cmd_m is not None
    assert cmd_m.scope_kind == "duration"
    assert cmd_m.duration_seconds == 1800
    assert cmd_m.question == ""

    cmd_today = extract_chat_summary_command("/sum today 总结亮点", False, cfg)
    assert cmd_today is not None
    assert cmd_today.scope_kind == "today"
    assert cmd_today.question == "总结亮点"

    # 数字开头的自然语言问题不应被误判为条数
    cmd_year = extract_chat_summary_command("/sum 2026年大家推荐了哪些路由器？", False, cfg)
    assert cmd_year is not None
    assert cmd_year.scope_kind == "count"
    assert cmd_year.limit == 200
    assert cmd_year.explicit_scope is False
    assert cmd_year.question == "2026年大家推荐了哪些路由器？"

    # 回复某条消息
    cmd_reply = extract_chat_summary_command("/sum 这段争论的核心分歧", True, cfg)
    assert cmd_reply is not None
    assert cmd_reply.scope_kind == "from_reply"
    assert cmd_reply.question == "这段争论的核心分歧"

    # 回复消息同时显式给条数：保持显式条数并标记 explicit_scope=True
    cmd_reply_explicit = extract_chat_summary_command("/sum 400 围绕这条大家怎么看", True, cfg)
    assert cmd_reply_explicit is not None
    assert cmd_reply_explicit.scope_kind == "count"
    assert cmd_reply_explicit.limit == 400
    assert cmd_reply_explicit.explicit_scope is True


def test_markdown_to_telegram_html_and_length_safety() -> None:
    md = (
        "### 核心结论\n"
        "- **观点 A**：支持 `**raw**` 方案 <script>alert(1)</script>\n"
        "```python\n"
        "print('<b>ok</b>')\n"
        "```\n"
    )
    rendered = render_markdown_to_telegram_html(md)
    assert "<b>核心结论</b>" in rendered
    assert "• <b>观点 A</b>：支持 <code>**raw**</code> 方案 &lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "<pre><code>print('&lt;b&gt;ok&lt;/b&gt;')</code></pre>" in rendered

    # 超长正文渲染后不应超过 Telegram 限制且保持标签完整闭合
    huge_answer = ("这是一个**重要**的讨论点 `code_a` & <tag>。\n" * 400)
    html_msg = format_summary_result(
        question="总结一下",
        answer=huge_answer,
        scope_label="最近 500 条",
        message_count=500,
        time_span="10:00~12:30",
        source_label="本地归档",
        model="gpt-5.4",
        token_stats="Tokens: 12,345",
        elapsed_seconds=4.2,
    )
    assert len(html_msg) <= TELEGRAM_SAFE_TEXT_LIMIT
    assert "<blockquote expandable>" in html_msg
    assert "</blockquote>" in html_msg

    # 短答案不折叠
    short_msg = format_summary_result(
        question="",
        answer="大家聊了路由器选型。",
        scope_label="最近 20 条",
        message_count=20,
        time_span="11:00~11:10",
        source_label="本地归档",
        model="gpt-5.4",
    )
    assert "<blockquote>" in short_msg
    assert "<blockquote expandable>" not in short_msg


def test_chat_history_store_range_and_sender_profiles(tmp_path: Path) -> None:
    store = ChatHistoryStore(ChatHistoryConfig(enabled=True, database_path="chat.sqlite3"), tmp_path)
    base = datetime(2026, 12, 13, 4, 0, tzinfo=timezone.utc)
    chat_id = -1001000000001
    try:
        for idx in range(1, 11):
            sender = _FakeSender(200 + (idx % 2), username=f"user{idx % 2}", first_name=f"群友{idx % 2}")
            msg = _FakeMessage(
                msg_id=1000 + idx,
                chat_id=chat_id,
                sender_id=sender.id,
                text=f"第 {idx} 条测试消息",
                out=(idx % 2 == 0),
                date=base + timedelta(minutes=idx * 5),
                sender=sender,
            )
            store.record_event(_FakeEvent(msg))

        # 最近 3 条（严格小于 1010）
        recent = store.get_chat_messages_range(chat_id, max_message_id=1010, limit=3)
        assert [m.message_id for m in recent] == [1007, 1008, 1009]

        # 从 1004 起点顺序往后拉取（小于 1008）
        from_reply = store.get_chat_messages_range(chat_id, min_message_id=1004, max_message_id=1008, limit=20)
        assert [m.message_id for m in from_reply] == [1004, 1005, 1006, 1007]

        # 按时间过滤
        since_ts = (base + timedelta(minutes=40)).timestamp()
        by_time = store.get_chat_messages_range(chat_id, since_ts=since_ts, limit=20)
        assert [m.message_id for m in by_time] == [1008, 1009, 1010]

        # 批量发言人资料
        profiles = store.get_sender_profiles([200, 201, 999])
        assert profiles[200] == ("user0", "群友0")
        assert profiles[201] == ("user1", "群友1")
        assert 999 not in profiles
    finally:
        store.close()


def test_chat_summary_module_end_to_end_with_local_archive_and_external_reply(tmp_path: Path) -> None:
    store = ChatHistoryStore(ChatHistoryConfig(enabled=True, database_path="chat.sqlite3"), tmp_path)
    chat_id = -1001000000002
    base = datetime(2026, 12, 13, 3, 30, tzinfo=timezone.utc)
    alice = _FakeSender(501, username="alice", first_name="甲同学")
    bob = _FakeSender(502, username="bob", first_name="乙", last_name="同学")
    try:
        # 窗口外较早的一条原消息
        old_msg = _FakeMessage(
            msg_id=900,
            chat_id=chat_id,
            sender_id=alice.id,
            text="这是较早的一条背景消息：大家别造新词",
            date=base - timedelta(hours=2),
            sender=alice,
        )
        store.record_event(_FakeEvent(old_msg))

        # 窗口内 4 条对话（第 1 条引用了窗口外 #900）
        samples = [
            (1001, bob, "分流就 IP 和域名，表外用反向匹配", 900),
            (1002, alice, "单靠双表不够准，维护成本高", 1001),
            (1003, bob, "我这边是硬件路由配合外置解析器", 1002),
            (1004, alice, "家用场景还是维护便利更重要", 1003),
        ]
        for mid, sender, text, reply_id in samples:
            store.record_event(
                _FakeEvent(
                    _FakeMessage(
                        msg_id=mid,
                        chat_id=chat_id,
                        sender_id=sender.id,
                        text=text,
                        date=base + timedelta(minutes=mid - 1000),
                        reply_to_msg_id=reply_id,
                        sender=sender,
                    )
                )
            )
        store.mark_backfill_complete(chat_id, 1004)

        cfg = ChatSummaryConfig(
            default_limit=20,
            min_limit=3,
            max_limit=200,
            min_required_messages=3,
            delete_command=True,
            model="gemini-2.5-pro",
        )
        module = _make_module(tmp_path, config=cfg, store=store)

        captured: dict[str, Any] = {}

        async def _fake_call_ai(prompt: str, system_prompt: str) -> tuple[str, int, str]:
            captured["prompt"] = prompt
            captured["system_prompt"] = system_prompt
            captured["model"] = module._effective_model()
            return "### 总结\n- **甲同学**与 **乙 同学** 在讨论家庭网络分流架构。", 1234, "Tokens: 1,234"

        module._call_ai = _fake_call_ai  # type: ignore[method-assign]

        client = _FakeClient()
        cmd_msg = _FakeMessage(
            msg_id=1005,
            chat_id=chat_id,
            sender_id=999,
            text="/sum 4 甲同学和乙同学聊了什么？",
            out=True,
            date=base + timedelta(minutes=10),
        )
        result = asyncio.run(module.handle_message(_FakeEvent(cmd_msg, client)))

        assert result.status == "handled"
        assert cmd_msg.deleted is True
        assert len(client.sent) == 1
        assert client.iter_calls == []  # 本地回填完成且满足数量，无需调 Telegram 补拉
        assert captured["model"] == "gemini-2.5-pro"
        assert "窗口外被引用原消息" in captured["prompt"]
        assert "这是较早的一条背景消息：大家别造新词" in captured["prompt"]
        assert "甲同学(@alice)" in captured["prompt"]
        assert "乙 同学(@bob)" in captured["prompt"]
        assert "甲同学和乙同学聊了什么？" in captured["prompt"]

        final_html = client.sent[0].edits[-1]
        assert "🔎 <b>群聊分析</b>" in final_html
        assert "<b>总结</b>" in final_html
        assert "gemini-2.5-pro" in final_html
        assert "本地归档" in final_html
    finally:
        store.close()


def test_chat_summary_falls_back_to_live_and_supports_map_reduce(tmp_path: Path, monkeypatch: Any) -> None:
    chat_id = -1001999999
    base = datetime(2026, 12, 13, 5, 0, tzinfo=timezone.utc)
    sender = _FakeSender(601, username="tester", first_name="群友甲")
    live_msgs = [
        _FakeMessage(
            msg_id=2000 + i,
            chat_id=chat_id,
            sender_id=sender.id,
            text=f"话题讨论第 {i} 条：" + ("架构细节分析" * 18),
            date=base + timedelta(seconds=i * 10),
            sender=sender,
        )
        for i in range(1, 15)
    ]
    client = _FakeClient(live_messages=live_msgs)
    module = _make_module(tmp_path, config=ChatSummaryConfig(default_limit=20, min_required_messages=3), store=None)

    # 调小直传与分片阈值以验证 Map-Reduce 分段汇总流程
    import telegram_bot.modules.chat_summary as cs_mod

    monkeypatch.setattr(cs_mod, "_DIRECT_TRANSCRIPT_MAX_CHARS", 600)
    monkeypatch.setattr(cs_mod, "_CHUNK_MAX_CHARS", 450)

    calls: list[tuple[str, str]] = []

    async def _fake_call_ai(prompt: str, system_prompt: str) -> tuple[str, int, str]:
        calls.append((prompt, system_prompt))
        if "第 " in prompt and "段（按时间正序）" in prompt:
            return "- 本段提炼要点", 300, "Tokens: 300"
        return "综合全部段落的最终总结内容。", 500, "Tokens: 500"

    module._call_ai = _fake_call_ai  # type: ignore[method-assign]

    cmd_msg = _FakeMessage(msg_id=2050, chat_id=chat_id, text="/sum", out=True, date=base + timedelta(minutes=10))
    result = asyncio.run(module.handle_message(_FakeEvent(cmd_msg, client)))

    assert result.status == "handled"
    assert len(client.iter_calls) == 1
    assert len(calls) >= 3  # 至少 2 次分片提炼 + 1 次最终汇总
    assert "分段" in client.sent[0].edits[-1]
    assert "综合全部段落的最终总结内容" in client.sent[0].edits[-1]


def test_chat_summary_ignores_incoming_and_rejects_private_chat(tmp_path: Path) -> None:
    module = _make_module(tmp_path)
    client = _FakeClient()

    # 忽略他人发送的指令
    incoming = _FakeMessage(msg_id=10, chat_id=-10012345, text="/sum", out=False)
    res_in = asyncio.run(module.handle_message(_FakeEvent(incoming, client)))
    assert res_in.status == "ignored"

    # 私聊拒绝
    private_msg = _FakeMessage(msg_id=11, chat_id=123456, text="/sum", out=True)
    res_priv = asyncio.run(module.handle_message(_FakeEvent(private_msg, client)))
    assert res_priv.status == "handled"
    assert "只能在群聊中使用" in client.sent[0].raw_text


def test_chat_summary_records_ai_usage_and_model_fallback(tmp_path: Path) -> None:
    ai_cfg = AIConfig(
        reply_provider=AIProviderConfig(
            name="chat",
            provider_type="openai-compatible-chat",
            base_url="https://api.example.com/v1",
            api_key="sk-key",
            model="gpt-5.4-default",
            enabled=True,
        )
    )
    module = _make_module(tmp_path, config=ChatSummaryConfig(model=""), ai_config=ai_cfg)
    assert module._effective_model() == "gpt-5.4-default"

    async def _fake_chat_completions(prompt: str, system_prompt: str, model: str) -> Any:
        assert model == "gpt-5.4-default"
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="分析结果正文"), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        )

    module._call_openai_chat_completions = _fake_chat_completions  # type: ignore[method-assign]
    answer, total_tokens, stats = asyncio.run(module._call_ai("测试 prompt", "系统提示"))
    assert answer == "分析结果正文"
    assert total_tokens == 150
    assert "150" in stats

    usage_lines = (tmp_path / "runtime/data/ai_usage.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(usage_lines) == 1
    entry = json.loads(usage_lines[0])
    assert entry["feature"] == "chat_summary"
    assert entry["provider"] == "chat_completions"
    assert entry["model"] == "gpt-5.4-default"
    assert entry["success"] is True
    assert entry["total_tokens"] == 150
