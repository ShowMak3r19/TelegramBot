from __future__ import annotations

import asyncio
import json
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot.admin import AdminServer
from telegram_bot.config import (
    AIConfig,
    AIProviderConfig,
    AppConfig,
    ChatHistoryConfig,
    ChatSummaryConfig,
    DeepReportConfig,
    TelegramConfig,
    UserProfileConfig,
    deep_report_config_from_dict,
)
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.deep_report import (
    DeepReportModule,
    DeepReportStore,
    build_report_filename,
    build_telegram_caption,
    extract_deep_report_command,
    normalize_deep_report_data,
    parse_report_json,
    validate_report_id,
)
from telegram_bot.modules.deep_report_analytics import (
    ReportMessage,
    compute_deep_report_analytics,
    format_deep_analytics_for_prompt,
)
from telegram_bot.modules.deep_report_renderer import render_deep_report_html
from telegram_bot.modules.registry import create_default_registry
from telegram_bot.persistence import ChatHistoryStore


def _make_sample_messages() -> list[ReportMessage]:
    base = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
    rows: list[ReportMessage] = []
    specs = [
        (1, 100, "Alice", "alice_dev", 0, "大家家庭用什么 DNS 分流方案？"),
        (2, 200, "Bob", "bob_net", 2, "我用 mosdns 搭配国内分流表，很稳", 1),
        (3, 300, "TargetUser", "target_u", 5, "？", None),
        (4, 300, "TargetUser", "target_u", 6, "花里胡哨，垃圾得一批，直接域名反转抗 ddns 就行", None),
        (5, 200, "Bob", "bob_net", 7, "家用内网 DNS 抗啥 DDoS，而且你是怎么做到回复不审题的", 4),
        (6, 100, "Alice", "alice_dev", 8, "笑死，立正听大佬训话了，@target_u 说半天没说清原理", 5),
        (7, 300, "TargetUser", "target_u", 10, "eBPF 主要是提前拉入用户态处理，自己去学网计", None),
        (8, 200, "Bob", "bob_net", 11, "eBPF XDP 明明是内核驱动层就地处理，你说反了", 7),
        (9, 400, "Carol", "carol_ops", 1440, "今天聊聊 RouterOS 的 FastPath 和 FastTrack", None),
        (10, 300, "TargetUser", "target_u", 1442, "FP 是地基，FT 是软件实现，开了 PBR 就吃不到", 9),
        (11, 400, "Carol", "carol_ops", 1444, "这个确实准确属实", 10),
        (12, 100, "Alice", "alice_dev", 1450, "不过 Agent Harness 包含提示词、上下文、工具、循环四层", None),
        (13, 300, "TargetUser", "target_u", 1455, "马鞍四个层级没错，起手 60 个工具非常费 Token", None),
        (14, 200, "Bob", "bob_net", 1458, "你这双标太乐子了，又嫌别人爱拽词", 13),
        (15, 500, "Dave", "dave_x", 2880, "今天群里又讨论 WireGuard 抗封锁吗", None),
        (16, 300, "TargetUser", "target_u", 2882, "谁跟你说 WG 容易被墙的", None),
        (17, 500, "Dave", "dave_x", 2884, "原生 WG 特征固定，跨国直连很容易被 QoS", 16),
        (18, 200, "Bob", "bob_net", 2886, "每次都是拿特例否定普遍事实", 17),
    ]
    for item in specs:
        mid, sid, name, uname, offset_min, text = item[:6]
        reply_to = item[6] if len(item) > 6 else None
        rows.append(
            ReportMessage(
                message_id=mid,
                sender_id=sid,
                sender_name=name,
                sender_username=uname,
                sent_at=base + timedelta(minutes=offset_min),
                text=text,
                reply_to_message_id=reply_to,
                link=f"https://t.me/c/123456/{mid}",
            )
        )
    return rows


def _sample_ai_json() -> dict[str, Any]:
    return {
        "title": "@target_u 群聊行为与技术含金量深度分析报告",
        "subtitle": "基于多日全群对话与多方交锋上下文的交叉验证",
        "verdict": "局部实操有底子，但表达碎片化且多处核心概念说反，争论整体不占理。",
        "kpi4": {"label": "核心争论占理度", "value": "1", "unit": "/ 2 场", "sub": "ROS 准确，eBPF/DNS 翻车", "tone": "danger"},
        "chart_left_note": "目标用户引用回复率偏低，常直接空降半句引发误解。",
        "chart_right_note": "峰值集中在 DNS 与 eBPF 论战日。",
        "timeline_tags": {"12/11": "DNS大战", "12/12": "ROS与马鞍", "12/13": "WG争议"},
        "timeline_callout": "12/11 起全群转向乐子模式",
        "section2_title": "为什么他在群里那么不受待见？",
        "section2_desc": "多个沟通与认知雷区叠加",
        "behavior_cards": [
            {
                "title": "只输出不引用，制造答非所问",
                "detail": "几乎不点击回复引用，直接空降短句断言。",
                "quote_label": "群友原话",
                "quote_text": "你是怎么做到回复不审题的",
                "quote_message_id": 5,
            }
        ],
        "glossary_title": "附：高频定制词典",
        "glossary_sub": "自造词与误用术语对照",
        "glossary": [
            {"raw": "网计", "std": "标准：计网（计算机网络）", "note": "说反成网计被群友玩梗"},
            {"raw": "马鞍", "std": "标准：Agent Harness", "note": "硬直译且双标吐槽别人拽词"},
        ],
        "section3_title": "专业知识硬核事实核查（红黑榜）",
        "section3_desc": "红黑榜支持按标签快速筛选",
        "fact_filter_err_label": "明显错误 / 翻车",
        "fact_filter_ok_label": "准确 / 有功底",
        "fact_checks": [
            {
                "kind": "err",
                "badge": "✕ 核心机制说反",
                "domain": "Linux / eBPF",
                "claim": "eBPF 主要是提前拉入用户态处理",
                "verdict": "XDP/eBPF 核心优势是在内核驱动层就地处理，避免切到用户态。",
            },
            {
                "kind": "ok",
                "badge": "✓ 准确属实",
                "domain": "RouterOS",
                "claim": "FP 是地基，FT 是软件实现，开了 PBR 就吃不到",
                "verdict": "RouterOS 中 Mangle 标记策略路由确实会绕开 FastTrack。",
            },
        ],
        "section4_title": "核心争论逐场“法庭复盘”",
        "section4_desc": "点击卡片展开正反证据链",
        "debates": [
            {
                "time_range": "12-11 18:00 — 18:15",
                "opponents": "对手：Bob、Alice",
                "title": "家用 DNS 抗 DDoS 与 eBPF 机制论战",
                "score": 15,
                "score_label": "占理度 15% · 整体不占理",
                "pro_title": "局部可取之处",
                "pro_points": ["了解企业级 DNS 防护名词。"],
                "con_title": "不占理的核心原因",
                "con_points": ["把机房抗 DDoS 硬套家用内网。", "把 eBPF/XDP 处理方向说反。"],
                "evidence_ids": [4, 7, 8],
            }
        ],
        "radar_title": "综合评估五维图（10 分制）",
        "radar_sub": "实操底座尚可，沟通力严重拖后腿",
        "radar_axes": [
            {"label": "传统数通实操", "score": 7.2},
            {"label": "现代架构视野", "score": 4.2},
            {"label": "逻辑自洽度", "score": 4.5},
            {"label": "场景匹配度", "score": 2.5},
            {"label": "群聊沟通力", "score": 1.8},
        ],
        "closing_title": "总结陈词",
        "closing_sub": "三层根因叠加",
        "summary_points": [
            {"title": "处于半山腰却缺乏坦荡", "detail": "懂部分实操但拒绝承认架构盲区。"},
            {"title": "表达习惯淹没了有效观点", "detail": "即便偶有准确观点也会被姿态抵消。"},
        ],
    }


def test_command_parsing_unified_and_bridges() -> None:
    cfg = DeepReportConfig()
    profile_prefixes = UserProfileConfig().command_prefixes
    summary_prefixes = ChatSummaryConfig().command_prefixes

    # 1. Direct unified commands
    cmd = extract_deep_report_command("/report @alice 5d 为什么不受待见", False, cfg)
    assert cmd is not None
    assert cmd.mode == "member"
    assert cmd.target_ref == "@alice"
    assert cmd.scope_kind == "duration"
    assert cmd.duration_seconds == 5 * 86400
    assert cmd.question == "为什么不受待见"
    assert cmd.delivery == "saved_messages"

    cmd_reply = extract_deep_report_command("/report 3d 群发", True, cfg)
    assert cmd_reply is not None
    assert cmd_reply.mode == "member"
    assert cmd_reply.delivery == "current_chat"
    assert cmd_reply.duration_seconds == 3 * 86400

    cmd_group = extract_deep_report_command("/report today 复盘争论", False, cfg)
    assert cmd_group is not None
    assert cmd_group.mode == "group"
    assert cmd_group.scope_kind == "today"
    assert cmd_group.question == "复盘争论"

    cmd_count = extract_deep_report_command("/report 5000 here", False, cfg)
    assert cmd_count is not None
    assert cmd_count.mode == "group"
    assert cmd_count.scope_kind == "count"
    assert cmd_count.limit == 5000
    assert cmd_count.delivery == "current_chat"

    # 2. Compatibility bridges for /fx and /sum
    fx_bridge = extract_deep_report_command(
        "/fx @alice 5d report 技术含金量",
        False,
        cfg,
        profile_prefixes=profile_prefixes,
        summary_prefixes=summary_prefixes,
    )
    assert fx_bridge is not None
    assert fx_bridge.source_bridge == "user_profile"
    assert fx_bridge.mode == "member"
    assert fx_bridge.target_ref == "@alice"
    assert fx_bridge.question == "技术含金量"

    sum_bridge = extract_deep_report_command(
        "/sum 3d 报告 谁占理 群发",
        False,
        cfg,
        profile_prefixes=profile_prefixes,
        summary_prefixes=summary_prefixes,
    )
    assert sum_bridge is not None
    assert sum_bridge.source_bridge == "chat_summary"
    assert sum_bridge.mode == "group"
    assert sum_bridge.delivery == "current_chat"
    assert sum_bridge.question == "谁占理"

    # 3. Non-report /fx and /sum MUST NOT be intercepted
    assert (
        extract_deep_report_command(
            "/fx @alice 100",
            False,
            cfg,
            profile_prefixes=profile_prefixes,
            summary_prefixes=summary_prefixes,
        )
        is None
    )
    assert (
        extract_deep_report_command(
            "/sum 300 刚才聊了什么",
            False,
            cfg,
            profile_prefixes=profile_prefixes,
            summary_prefixes=summary_prefixes,
        )
        is None
    )


def test_analytics_and_offline_html_renderer_member_and_group() -> None:
    messages = _make_sample_messages()
    by_id = {m.message_id: m for m in messages}

    member_analytics = compute_deep_report_analytics(
        messages,
        mode="member",
        chat_id=-100123456,
        chat_title="技术折腾群",
        scope_label="最近 3 天",
        target_id=300,
        target_label="TargetUser",
        target_username="target_u",
        question="为什么不受待见",
    )
    assert member_analytics.total_messages == 18
    assert member_analytics.target_count == 6
    assert member_analytics.target_reply_count == 1
    assert member_analytics.target_qmark_count == 1
    assert member_analytics.conflict_signal is True
    assert member_analytics.technical_signal is True
    assert member_analytics.forensic_recommended is True
    assert len(member_analytics.timeline_buckets) == 3
    assert len(member_analytics.burst_windows) >= 1
    assert any(row.is_target for row in member_analytics.top_members_by_reply_rate)
    assert "本地客观量化统计" in format_deep_analytics_for_prompt(member_analytics)

    # Inject XSS probe to guarantee strict HTML escaping
    raw = _sample_ai_json()
    raw["verdict"] = '测试 <script>alert("xss")</script> 结论'
    report_data = normalize_deep_report_data(
        raw=raw,
        analytics=member_analytics,
        by_msg_id=by_id,
        report_id="dr_20261215_120000_abcdef",
        dossier_code="DOSSIER #TG-20261215",
        question="为什么不受待见",
        model="gpt-5.4",
        total_tokens=12345,
        elapsed_seconds=18.5,
        generated_at="2026-12-15 18:00:00",
    )
    rendered = render_deep_report_html(report_data, member_analytics)
    assert "<!DOCTYPE html>" in rendered
    assert "<script>alert(" not in rendered
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in rendered
    assert "SELF-CONTAINED OFFLINE HTML · ZERO EXTERNAL CDN" in rendered
    assert "https://cdn." not in rendered
    assert 'id="themeToggle"' in rendered
    assert 'id="factFilters"' in rendered
    assert 'id="expandAllBtn"' in rendered
    assert "https://t.me/c/123456/4" in rendered
    assert "<polygon points=" in rendered

    caption = build_telegram_caption(report_data, member_analytics, preview_url="https://bot.example.com/reports/dr_1")
    assert "https://bot.example.com/reports/dr_1" in caption
    assert "DOSSIER #TG-20261215" in caption
    assert build_report_filename(report_data, member_analytics).endswith(".html")

    # Group mode smoke check
    group_analytics = compute_deep_report_analytics(
        messages,
        mode="group",
        chat_id=-100123456,
        chat_title="技术折腾群",
        scope_label="最近 3 天",
    )
    group_data = normalize_deep_report_data(
        raw=_sample_ai_json(),
        analytics=group_analytics,
        by_msg_id=by_id,
        report_id="dr_20261215_120001_123456",
        dossier_code="DOSSIER #TG-20261215",
        question="",
        model="gpt-5.4",
        total_tokens=9876,
        elapsed_seconds=12.0,
        generated_at="2026-12-15 18:00:00",
    )
    group_html = render_deep_report_html(group_data, group_analytics)
    assert "全群 Top" in group_html
    assert "统计有效消息量" in group_html


def test_store_persistence_and_path_traversal_guard(tmp_path: Path) -> None:
    store = DeepReportStore(tmp_path / "reports", max_saved=2)
    for idx in range(3):
        rid = f"dr_20261215_12000{idx}_aa{idx}bb{idx}"
        store.save_report(
            rid,
            f"<html><body>report {idx}</body></html>",
            {"title": f"报告 {idx}", "created_ts": 1000.0 + idx, "filename": f"r{idx}.html"},
        )
    listed = store.list_reports()
    assert len(listed) == 2
    assert listed[0]["title"] == "报告 2"
    assert listed[1]["title"] == "报告 1"
    assert store.get_html_path("../etc/passwd") is None
    assert store.delete_report("../etc/passwd") is False
    try:
        validate_report_id("../bad")
        assert False, "expected ValueError"
    except ValueError:
        pass
    assert store.delete_report(listed[0]["report_id"]) is True
    assert len(store.list_reports()) == 1


class _StubMessage:
    def __init__(self, msg_id: int, chat_id: int, text: str, *, out: bool = True, replied: Any = None) -> None:
        self.id = msg_id
        self.chat_id = chat_id
        self.raw_text = text
        self.message = text
        self.out = out
        self.is_reply = replied is not None
        self._replied = replied
        self.deleted = False
        self.edits: list[str] = []

    async def get_reply_message(self) -> Any:
        return self._replied

    async def delete(self) -> None:
        self.deleted = True

    async def edit(self, text: str, **kwargs: Any) -> None:
        self.edits.append(text)


class _StubClient:
    def __init__(self) -> None:
        self.sent_messages: list[tuple[Any, str]] = []
        self.sent_files: list[tuple[Any, str, str, bytes]] = []

    async def send_message(self, target: Any, text: str, **kwargs: Any) -> _StubMessage:
        self.sent_messages.append((target, text))
        return _StubMessage(9000 + len(self.sent_messages), -1, text)

    async def send_file(self, target: Any, file_obj: Any, **kwargs: Any) -> _StubMessage:
        name = getattr(file_obj, "name", str(file_obj))
        data = file_obj.read() if hasattr(file_obj, "read") else Path(file_obj).read_bytes()
        self.sent_files.append((target, name, str(kwargs.get("caption") or ""), data))
        return _StubMessage(9500 + len(self.sent_files), -1, str(kwargs.get("caption") or ""))

    async def get_entity(self, lookup: Any) -> Any:
        if str(lookup).lstrip("@").lower() == "target_u" or lookup == 300:
            return SimpleNamespace(id=300, username="target_u", first_name="TargetUser", last_name="")
        raise ValueError("not found")


def test_module_stealth_delivery_to_saved_messages_and_admin_endpoints(tmp_path: Path) -> None:
    chat_id = -100123456
    history = ChatHistoryStore(
        ChatHistoryConfig(enabled=True, database_path=str(tmp_path / "chat.sqlite3")),
        tmp_path,
    )
    for msg in _make_sample_messages():
        fake_evt = SimpleNamespace(
            chat_id=chat_id,
            sender_id=msg.sender_id,
            sender=SimpleNamespace(
                id=msg.sender_id,
                username=msg.sender_username,
                first_name=msg.sender_name,
                last_name="",
            ),
            message=SimpleNamespace(
                id=msg.message_id,
                chat_id=chat_id,
                sender_id=msg.sender_id,
                raw_text=msg.text,
                date=msg.sent_at,
                edit_date=None,
                out=False,
                reply_to_msg_id=msg.reply_to_message_id,
            ),
        )
        history.record_event(fake_evt)

    # Active senders helper check
    senders = history.get_active_senders(chat_id, since_ts=None, limit=10)
    assert len(senders) >= 4
    assert senders[0]["sender_id"] == 300
    assert history.resolve_sender_id_by_ref(chat_id, "@target_u") == 300

    cfg = DeepReportConfig(
        min_required_messages=5,
        reports_dir=str(tmp_path / "deep_reports"),
        default_delivery="saved_messages",
        delete_command=True,
    )
    ai_cfg = AIConfig(reply_provider=AIProviderConfig(enabled=True, api_key="sk-test", model="gpt-5.4"))
    tg_cfg = TelegramConfig(monitored_group_meta={str(chat_id): {"title": "测试技术群", "username": ""}})
    module = DeepReportModule(
        ModuleCard(id="deep_report", name="深度报告", description="desc", category="ai", enabled=True),
        cfg,
        ai_cfg,
        project_root=tmp_path,
        chat_history=history,
        telegram_config=tg_cfg,
        user_profile_config=UserProfileConfig(),
        chat_summary_config=ChatSummaryConfig(),
    )

    async def _fake_ai_json(prompt: str, system_prompt: str, **kwargs: Any) -> tuple[dict[str, Any], int]:
        return _sample_ai_json(), 4321

    module._call_ai_json_with_timeout = _fake_ai_json  # type: ignore[method-assign]

    client = _StubClient()
    cmd_msg = _StubMessage(999, chat_id, "/report @target_u 30d 为什么不受待见", out=True)
    event = SimpleNamespace(chat_id=chat_id, message=cmd_msg, out=True, client=client)

    result = asyncio.run(module.handle_message(event))
    assert result.status == "handled"
    # Command was deleted from the public group (zero trace)
    assert cmd_msg.deleted is True
    # Offline HTML delivered to Saved Messages ("me")
    assert len(client.sent_files) == 1
    target_peer, fname, caption, payload = client.sent_files[0]
    assert target_peer == "me"
    assert fname.endswith(".html")
    assert b"<!DOCTYPE html>" in payload
    assert "测试技术群" in caption

    reports = module.list_reports()
    assert len(reports) == 1
    rid = reports[0]["report_id"]

    # Verify AdminServer GET /reports/<id> and /api/modules/deep_report/reports
    app_stub = SimpleNamespace(
        config=AppConfig(),
        project_root=tmp_path,
        modules=create_default_registry(AppConfig(), project_root=tmp_path, chat_history=history),
        list_deep_reports=lambda limit=100: {"ok": True, "reports": module.list_reports(limit=limit), "jobs": []},
        get_deep_report_file=lambda report_id: (
            (p, module.get_report_metadata(report_id) or {})
            if (p := module.get_report_html_path(report_id)) is not None
            else None
        ),
        delete_deep_report=lambda report_id: {"ok": module.delete_report(report_id)},
        list_deep_report_group_members=lambda cid, days=7, limit=60: {
            "ok": True,
            "members": module.list_group_members(cid, days=days, limit=limit),
        },
    )
    app_stub.config.admin.host = "127.0.0.1"
    app_stub.config.admin.port = 0
    app_stub.config.admin.auth_enabled = False
    server = AdminServer(app_stub)
    server.start()
    try:
        port = server.httpd.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/modules/deep_report/reports") as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data["ok"] is True
            assert len(data["reports"]) == 1
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/modules/deep_report/members?chat_id={chat_id}&days=30") as resp:
            mdata = json.loads(resp.read().decode("utf-8"))
            assert mdata["ok"] is True
            assert any(item["sender_id"] == 300 for item in mdata["members"])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/reports/{rid}") as resp:
            html_body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "<!DOCTYPE html>" in html_body
            assert "核心争论逐场" in html_body
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/reports/{rid}?download=1") as resp:
            cd = resp.headers.get("Content-Disposition", "")
            assert "attachment;" in cd

        # Also test admin async job creation & completion
        async def _run_job() -> Any:
            job = module.start_admin_job(
                chat_id=chat_id,
                mode="group",
                scope_kind="count",
                limit=500,
                question="复盘群聊争论",
                delivery="admin_only",
            )
            for _ in range(50):
                if job.status in {"completed", "failed"}:
                    break
                await asyncio.sleep(0.02)
            return job

        job = asyncio.run(_run_job())
        assert job.status == "completed"
        assert job.report_id
        assert module.get_report_html_path(job.report_id) is not None
    finally:
        server.stop()
        history.close()


def test_deep_report_config_clamping() -> None:
    cfg = deep_report_config_from_dict(
        {
            "default_days": 999,
            "max_limit": 999999,
            "default_delivery": "invalid",
            "timeout_seconds": 5,
            "max_tokens": 500,
            "admin_base_url": "https://bot.example.com/",
        }
    )
    assert cfg.default_days == 30
    assert cfg.max_limit == 20000
    assert cfg.default_delivery == "saved_messages"
    assert cfg.timeout_seconds == 15.0
    assert cfg.max_tokens == 2048
    assert cfg.admin_base_url == "https://bot.example.com"
    assert deep_report_config_from_dict({"max_tokens": 90000}).max_tokens == 65536


def test_parse_report_json_tolerates_prose_fences_and_trailing_commas() -> None:
    raw = '分析完毕，以下为结构化结果：\n```json\n{"title": "测试", "items": [1, 2,],}\n```\n注：以上仅供参考。'
    parsed = parse_report_json(raw)
    assert parsed["title"] == "测试"
    assert parsed["items"] == [1, 2]


def test_reasoning_exhaustion_triggers_auto_retry_and_succeeds(tmp_path: Path) -> None:
    cfg = DeepReportConfig(max_tokens=10000, reports_dir=str(tmp_path / "reports"))
    ai_cfg = AIConfig(reply_provider=AIProviderConfig(enabled=True, api_key="sk-test", model="claude-opus-test"))
    module = DeepReportModule(
        ModuleCard(id="deep_report", name="深度报告", description="desc", category="ai", enabled=True),
        cfg,
        ai_cfg,
        project_root=tmp_path,
    )
    calls: list[tuple[int | None, str]] = []

    async def _fake_responses(
        prompt: str,
        system_prompt: str,
        model: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str = "",
    ) -> dict[str, Any]:
        calls.append((max_tokens, reasoning_effort))
        if len(calls) == 1:
            return {
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output_text": "",
                "usage": {
                    "input_tokens": 5000,
                    "output_tokens": 10000,
                    "total_tokens": 15000,
                    "output_tokens_details": {"reasoning_tokens": 10000},
                },
            }
        return {
            "status": "completed",
            "output_text": json.dumps({"title": "重试成功", "verdict": "OK"}, ensure_ascii=False),
            "usage": {
                "input_tokens": 5000,
                "output_tokens": 2200,
                "total_tokens": 7200,
                "output_tokens_details": {"reasoning_tokens": 800},
            },
        }

    module._call_openai_responses = _fake_responses  # type: ignore[method-assign]
    parsed, total_tokens = asyncio.run(module._call_ai_json("prompt", "sys", reasoning_effort="medium"))
    assert parsed["title"] == "重试成功"
    assert total_tokens == 22200
    assert calls == [(10000, "medium"), (32000, "low")]


def test_reasoning_exhaustion_reports_clear_chinese_reason(tmp_path: Path) -> None:
    cfg = DeepReportConfig(max_tokens=10000, reports_dir=str(tmp_path / "reports"))
    ai_cfg = AIConfig(reply_provider=AIProviderConfig(enabled=True, api_key="sk-test", model="claude-opus-test"))
    module = DeepReportModule(
        ModuleCard(id="deep_report", name="深度报告", description="desc", category="ai", enabled=True),
        cfg,
        ai_cfg,
        project_root=tmp_path,
    )

    async def _always_exhausted(*args: Any, max_tokens: int | None = None, **kwargs: Any) -> dict[str, Any]:
        cap = int(max_tokens or 10000)
        return {
            "status": "incomplete",
            "incomplete_details": {"reason": "max_output_tokens"},
            "output_text": "",
            "usage": {
                "input_tokens": 5000,
                "output_tokens": cap,
                "total_tokens": 5000 + cap,
                "output_tokens_details": {"reasoning_tokens": cap},
            },
        }

    module._call_openai_responses = _always_exhausted  # type: ignore[method-assign]
    try:
        asyncio.run(module._call_ai_json("prompt", "sys", reasoning_effort="medium"))
        assert False, "expected ValueError"
    except ValueError as exc:
        assert "内部思考耗尽" in str(exc)


def test_map_stage_partial_failure_still_completes(tmp_path: Path) -> None:
    cfg = DeepReportConfig(reports_dir=str(tmp_path / "reports"))
    ai_cfg = AIConfig(reply_provider=AIProviderConfig(enabled=True, api_key="sk-test", model="gpt-test"))
    module = DeepReportModule(
        ModuleCard(id="deep_report", name="深度报告", description="desc", category="ai", enabled=True),
        cfg,
        ai_cfg,
        project_root=tmp_path,
    )
    messages = _make_sample_messages()
    analytics = compute_deep_report_analytics(
        messages,
        mode="group",
        chat_id=-100123456,
        chat_title="测试群",
        scope_label="最近 3 天",
    )
    # 制造超过 160k 的长记录触发 3 段 Map-Reduce
    long_lines = [f"[12-11 10:00 #{i}] Alice: " + ("内容" * 180) for i in range(1, 520)]
    long_text = "\n".join(long_lines)
    assert len(long_text) > 160_000

    map_calls = 0

    async def _fake_call(prompt: str, system_prompt: str, *, reasoning_effort: str = "medium") -> tuple[dict[str, Any], int]:
        nonlocal map_calls
        if reasoning_effort == "low":
            map_calls += 1
            if map_calls == 1:
                raise ValueError("单段临时解析失败")
            return {"period": f"段{map_calls}", "observations": ["有效证据"]}, 100
        return _sample_ai_json(), 500

    module._call_ai_json_with_timeout = _fake_call  # type: ignore[method-assign]

    async def _noop(stage: str, detail: str = "") -> None:
        return None

    result, used = asyncio.run(
        module._run_ai_synthesis(
            analytics=analytics,
            transcript_lines=long_lines,
            transcript_text=long_text,
            question="",
            progress_cb=_noop,
        )
    )
    assert result["title"] == _sample_ai_json()["title"]
    assert map_calls >= 2
    assert used >= 600

