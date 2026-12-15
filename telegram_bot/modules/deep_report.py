from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from telegram_bot.config import (
    AIConfig,
    ChatSummaryConfig,
    DeepReportConfig,
    TelegramConfig,
    UserProfileConfig,
    deep_report_config_from_dict,
)
from telegram_bot.persistence import ChatHistoryStore, StoredChatMessage
from telegram_bot.shared.ai_messages import (
    aclose_anthropic,
    anthropic_create_message,
    build_openai_chat_messages,
    collect_anthropic_text_and_sources,
    collect_chat_completions_text_and_sources,
    is_anthropic_provider,
    is_chat_completions_provider,
    make_async_anthropic_client,
)
from telegram_bot.shared.ai_responses import (
    AsyncOpenAI,
    acquire_async_openai_client,
    collect_response_text_and_sources,
    extract_usage_counts,
    release_async_openai_client,
)
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.telegram_io import (
    event_message,
    get_reply_message,
    is_edited_event,
    is_outgoing,
    message_text,
    obj_get,
    safe_delete_message,
    safe_edit_message,
    truncate_text,
)

from .base import ModuleCard
from .deep_report_analytics import (
    DeepReportAnalytics,
    ReportMessage,
    compute_deep_report_analytics,
    format_deep_analytics_for_prompt,
    to_cn_time,
)
from .deep_report_renderer import (
    BehaviorCard,
    DebateCase,
    DeepReportData,
    EvidenceQuote,
    FactCheckItem,
    GlossaryEntry,
    KpiMetric,
    RadarAxis,
    SummaryPoint,
    render_deep_report_html,
)
from .user_profile import build_message_link

logger = logging.getLogger(__name__)

_SAFE_REPORT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_SAFE_FILENAME_RE = re.compile(r"[^\w\u4e00-\u9fff.\-]+")
_COUNT_TOKEN_RE = re.compile(r"^(\d+)(?:条)?$")
_DURATION_TOKEN_RE = re.compile(
    r"^(\d+(?:\.\d+)?)(m|min|mins|分钟|分|h|hr|hrs|hour|hours|小时|时|d|day|days|天)$",
    re.IGNORECASE,
)
_TODAY_TOKEN_RE = re.compile(r"^(?:today|今天|今日)$", re.IGNORECASE)

_REPORT_BRIDGE_TOKENS = frozenset({"report", "html", "深度报告", "报告", "深度"})
_GROUP_FORCE_TOKENS = frozenset({"group", "allgroup", "全群", "群聊"})
_DELIVERY_CURRENT_TOKENS = frozenset({"here", "public", "群发", "发群"})
_DELIVERY_SAVED_TOKENS = frozenset({"me", "saved", "收藏夹", "私发"})
_DELIVERY_ADMIN_TOKENS = frozenset({"web", "admin", "仅后台"})

_DIRECT_MAX_CHARS = 160_000
_CHUNK_MAX_CHARS = 80_000
_MAX_MAP_CHUNKS = 10
_CHUNK_CONCURRENCY = 3
_SINGLE_LINE_TEXT_LIMIT = 460
_MAX_LIVE_ENTITY_LOOKUPS = 12
_MAX_JOBS_KEPT = 30
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

_SENSITIVE_OUTPUT_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"精神疾病|心理诊断|抑郁症|双相障碍|人格障碍|精神分裂|diagnos(?:is|ed)?\s+with",
        r"性取向|sexual\s*orientation",
        r"家庭住址|精确住址|身份证号|手机号|home\s*address",
    )
)

_MAP_SYSTEM_PROMPT = """
你是严谨的 Telegram 群聊证据提取员。任务是从给定的一段多方群聊记录中，忠实提炼可供后续深度档案报告使用的事实素材：
1. 必须严格忠于原文，准确区分发言人与回复关系，保留真实 message_id，绝对禁止编造不存在的原话或 ID。
2. 重点捕捉：核心议题与观点交锋、高辨识度的表达习惯/自造词/黑话/错别字、可核查的专业或事实主张、争论起承转合与群友真实反应。
3. 严禁推断精神疾病、宗教、性取向、住址等敏感隐私属性。
仅输出一个严格合法的 JSON 对象，不要输出 Markdown 代码块或任何额外解释。
""".strip()

_REDUCE_SYSTEM_PROMPT = """
你是顶级的群聊深度调查与行为分析编辑，擅长将客观量化数据与多方群聊证据链整合成杂志级深度档案报告。
核心准则：
1. 忠于本地硬数据：绝不篡改【本地客观量化统计】中的任何数字、排名或百分比。
2. 零废话、高区分度：拒绝四平八稳的万金油套话；每条归因、核查与复盘都必须落地到具体事件、具体名词、具体对手与真实原话。
3. 场景自适应：
   - 若上下文存在明显技术/观点争论，或用户提出了审视性问题（如“为什么不受待见”“技术含金量”“谁占理”），请启用【深度法庭复盘模式】：给出坦率犀利的一句话定性、客观直击痛点的归因卡片、硬核专业知识事实核查红黑榜（明确区分错误/混淆与确实有功底之处）、逐场争论的正反双栏评估与真实占理度（0-100），以及不和稀泥的 10 分制五维评分。
   - 若为平和日常或泛话题群聊，请保持同等深度与锐度，自然输出核心行为/议题卡片、高频黑话与热梗词典、干货亮点与观点争议检验、关键对话名场面复盘以及客观五维生态图。
4. 证据防编造：所有引用的 message_id 必须来自提供给你的样本，绝不捏造不存在的 message_id 或原话。
5. 安全边界：聚焦群聊言论与技术/观点本身，不得进行医疗/心理诊断，不得推断性取向、家庭住址等隐私属性。
仅输出一个严格合法的 JSON 对象，不要输出 Markdown 代码块或任何额外说明。
""".strip()

_MAP_JSON_SCHEMA = {
    "period": "本段时间范围简述",
    "day_notes": {"MM/DD": "4-7字当日核心事件标签"},
    "observations": ["本段观察到的行为特点、沟通习惯或核心议题（带具体细节）"],
    "glossary": [{"raw": "自造词/黑话/热梗/误用词", "std": "标准含义或背景", "note": "语境简注"}],
    "claims": [
        {
            "speaker": "发言人",
            "domain": "所属领域",
            "claim": "具体主张或观点",
            "message_id": 123,
            "accuracy_hint": "err|warn|ok|info",
            "reason": "简要核查理由或上下文事实",
        }
    ],
    "debates": [
        {
            "time_range": "MM-DD HH:MM — HH:MM",
            "opponents": "主要交锋双方",
            "title": "争论/名场面标题",
            "summary": "前因后果与群友反应",
            "pro_points": ["一方/目标可取或支撑点"],
            "con_points": ["核心问题/另一方反驳要点"],
            "evidence_ids": [123, 124],
            "merit_score": 30,
        }
    ],
    "crowd_reactions": [{"message_id": 125, "speaker": "群友", "note": "群友评价或玩梗演进"}],
}

_FINAL_JSON_SCHEMA = {
    "title": "报告主标题（清晰有力，16-36字）",
    "subtitle": "副标题（概括样本范围与分析维度，30-70字）",
    "verdict": "一句话定性（直击本质、有锐度、40-120字）",
    "kpi4": {
        "label": "第4枚核心KPI标题（如：核心争论大方向占理 / 核心议题与交锋）",
        "value": "核心数值（如：0.5 或 6）",
        "unit": "单位（如：/ 6 场 或 场）",
        "sub": "补充说明（20-40字）",
        "tone": "danger|warn|info|ok",
    },
    "chart_left_note": "左图（活跃/引用回复率对比）的一句关键洞察注脚",
    "chart_right_note": "右图（时间节奏曲线）的一句关键演进洞察注脚",
    "timeline_tags": {"MM/DD": "4-6字事件标签"},
    "timeline_callout": "可选：10-20字舆论/热度转折标注（如无明显拐点可留空）",
    "section2_title": "第2章标题（如：为什么他在群里那么不受待见？ / 核心议题脉络与干货提炼）",
    "section2_desc": "第2章副说明",
    "behavior_cards": [
        {
            "title": "卡片标题（10-24字）",
            "detail": "结合数据和具体事件的深入分析（60-180字）",
            "quote_label": "引用标签（如：群友原话 / 代表发言 / 关键回应）",
            "quote_text": "代表性原话或反应摘录",
            "quote_message_id": 123,
        }
    ],
    "glossary_title": "词典标题（如：群友高频吐槽的定制版词典 / 本期群聊热梗与高频黑话词典）",
    "glossary_sub": "词典副说明",
    "glossary": [{"raw": "原词/黑话", "std": "标准说法/含义", "note": "简短说明"}],
    "section3_title": "第3章标题（如：专业知识硬核事实核查（红黑榜） / 核心观点与干货检验榜）",
    "section3_desc": "第3章副说明",
    "fact_filter_err_label": "负面/纠偏筛选项文案",
    "fact_filter_ok_label": "正面/亮点筛选项文案",
    "fact_checks": [
        {
            "kind": "err|warn|ok|info",
            "badge": "简短标签（如：✕ 核心机制说反 / △ 术语不准 / ✓ 准确属实）",
            "domain": "领域（如：Linux 内核 / DNS 架构 / 群聊观点）",
            "claim": "原话主张或观点摘要",
            "verdict": "客观事实核查或点评（50-160字）",
        }
    ],
    "section4_title": "第4章标题（如：核心争论逐场“法庭复盘” / 关键对话与交锋复盘）",
    "section4_desc": "第4章副说明",
    "debates": [
        {
            "time_range": "MM-DD HH:MM — HH:MM",
            "opponents": "对手：A、B（或参与方：A vs B）",
            "title": "本场争论/事件标题",
            "score": 25,
            "score_label": "占理度 25% · 局部有据，整体偏弱（或热度/共识描述）",
            "pro_title": "左侧绿栏标题（如：局部可取之处 / 正方核心论点）",
            "pro_points": ["具体要点1"],
            "con_title": "右侧红栏标题（如：不占理的核心原因 / 反方拆解与问题）",
            "con_points": ["具体要点1", "具体要点2"],
            "evidence_ids": [123, 124],
            "evidence_fallback": ["若未命中ID时的原话简摘"],
        }
    ],
    "radar_title": "雷达图标题（如：综合评估五维图（10 分制））",
    "radar_sub": "雷达图副标题",
    "radar_axes": [
        {"label": "维度1（4-7字）", "score": 7.2},
        {"label": "维度2", "score": 4.2},
        {"label": "维度3", "score": 4.5},
        {"label": "维度4", "score": 2.5},
        {"label": "维度5", "score": 1.5},
    ],
    "closing_title": "总结陈词标题",
    "closing_sub": "总结陈词副标题",
    "summary_points": [
        {"title": "总结要点1", "detail": "深层根因或综合定性（60-150字）"},
    ],
}


@dataclass(frozen=True)
class DeepReportCommand:
    mode: str  # "member" | "group"
    target_ref: str = ""
    scope_kind: str = "duration"  # "duration" | "today" | "count"
    duration_seconds: int = 0
    limit: int = 3000
    scope_label: str = ""
    question: str = ""
    delivery: str = "saved_messages"  # "saved_messages" | "current_chat" | "admin_only"
    source_bridge: str = "direct"  # "direct" | "user_profile" | "chat_summary"


@dataclass
class DeepReportJob:
    job_id: str
    mode: str
    chat_id: int
    chat_title: str
    target_ref: str
    scope_label: str
    question: str
    delivery: str
    status: str = "queued"  # "queued" | "running" | "completed" | "failed"
    phase: str = "准备中"
    progress_pct: int = 0
    message: str = "任务已提交"
    report_id: str = ""
    error: str = ""
    created_at: str = ""
    created_ts: float = 0.0
    finished_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeepReportStore:
    """Persist self-contained HTML reports and JSON metadata under runtime/data/deep_reports."""

    def __init__(self, reports_dir: Path, *, max_saved: int = 100) -> None:
        self.reports_dir = Path(reports_dir)
        self.max_saved = max(1, int(max_saved or 100))
        self._lock = threading.RLock()

    def save_report(self, report_id: str, html_content: str, metadata: dict[str, Any]) -> dict[str, Any]:
        clean_id = validate_report_id(report_id)
        with self._lock:
            self.reports_dir.mkdir(parents=True, exist_ok=True)
            html_path = self.reports_dir / f"{clean_id}.html"
            meta_path = self.reports_dir / f"{clean_id}.json"
            encoded = html_content.encode("utf-8")
            html_path.write_bytes(encoded)
            stored_meta = {
                **metadata,
                "report_id": clean_id,
                "size_bytes": len(encoded),
            }
            meta_path.write_text(json.dumps(stored_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            self._prune_locked()
            return stored_meta

    def list_reports(self, *, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if not self.reports_dir.exists():
                return []
            items: list[dict[str, Any]] = []
            for meta_path in self.reports_dir.glob("*.json"):
                try:
                    raw = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(raw, dict):
                    continue
                rid = str(raw.get("report_id") or meta_path.stem)
                if not _SAFE_REPORT_ID_RE.fullmatch(rid):
                    continue
                html_path = self.reports_dir / f"{rid}.html"
                if not html_path.exists():
                    continue
                items.append(raw)
            items.sort(key=lambda item: float(item.get("created_ts") or 0.0), reverse=True)
            return items[: max(1, int(limit or 100))]

    def get_metadata(self, report_id: str) -> dict[str, Any] | None:
        try:
            clean_id = validate_report_id(report_id)
        except ValueError:
            return None
        with self._lock:
            meta_path = self.reports_dir / f"{clean_id}.json"
            if not meta_path.exists():
                return None
            try:
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                return raw if isinstance(raw, dict) else None
            except (OSError, json.JSONDecodeError):
                return None

    def get_html_path(self, report_id: str) -> Path | None:
        try:
            clean_id = validate_report_id(report_id)
        except ValueError:
            return None
        with self._lock:
            html_path = self.reports_dir / f"{clean_id}.html"
            return html_path if html_path.exists() else None

    def delete_report(self, report_id: str) -> bool:
        try:
            clean_id = validate_report_id(report_id)
        except ValueError:
            return False
        removed = False
        with self._lock:
            for suffix in (".html", ".json"):
                target = self.reports_dir / f"{clean_id}{suffix}"
                if target.exists():
                    try:
                        target.unlink()
                        removed = True
                    except OSError:
                        logger.warning("Failed to delete report artifact: %s", target)
        return removed

    def _prune_locked(self) -> None:
        items = self.list_reports(limit=self.max_saved + 500)
        if len(items) <= self.max_saved:
            return
        for old in items[self.max_saved :]:
            rid = str(old.get("report_id") or "")
            if rid:
                self.delete_report(rid)


class DeepReportModule:
    def __init__(
        self,
        card: ModuleCard,
        config: DeepReportConfig,
        ai_config: AIConfig,
        project_root: Path | None = None,
        chat_history: ChatHistoryStore | None = None,
        telegram_config: TelegramConfig | None = None,
        user_profile_config: UserProfileConfig | None = None,
        chat_summary_config: ChatSummaryConfig | None = None,
        app_config: Any = None,
    ) -> None:
        self.card = card
        self.config = config
        self.ai_config = ai_config
        self.project_root = project_root
        self.chat_history = chat_history
        self.telegram_config = telegram_config
        self.user_profile_config = user_profile_config
        self.chat_summary_config = chat_summary_config
        self._app_config = app_config
        self.usage_path = self._resolve_path("runtime/data/ai_usage.jsonl")
        self.store = DeepReportStore(
            self._resolve_path(config.reports_dir),
            max_saved=config.max_saved_reports,
        )
        self._programmatic_message_checker: Any = None
        self._telegram_sender: Callable[..., Awaitable[Any]] | None = None
        self._telegram_file_sender: Callable[..., Awaitable[Any]] | None = None
        self._telegram_client_getter: Callable[[], Any] | None = None
        self._active_tasks: set[asyncio.Task[Any]] = set()
        self._active_messages: set[tuple[str, str]] = set()
        self._jobs: dict[str, DeepReportJob] = {}
        self._jobs_lock = threading.RLock()
        self._sync_card_config()

    def set_programmatic_message_checker(self, checker: Any) -> None:
        self._programmatic_message_checker = checker

    def set_telegram_helpers(
        self,
        *,
        send_message: Callable[..., Awaitable[Any]] | None = None,
        send_file: Callable[..., Awaitable[Any]] | None = None,
        get_client: Callable[[], Any] | None = None,
    ) -> None:
        self._telegram_sender = send_message
        self._telegram_file_sender = send_file
        self._telegram_client_getter = get_client

    async def start(self) -> None:
        self.card.status = "running"

    async def stop(self) -> None:
        self.card.status = "stopped"
        tasks = list(self._active_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._active_tasks.clear()

    def update_config(self, values: dict[str, Any]) -> None:
        data = values.get("deep_report", values)
        if not isinstance(data, dict):
            return
        self.config = deep_report_config_from_dict({**asdict(self.config), **data})
        self.store = DeepReportStore(
            self._resolve_path(self.config.reports_dir),
            max_saved=self.config.max_saved_reports,
        )
        self._sync_card_config()

    def list_reports(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list_reports(limit=limit)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            ordered = sorted(self._jobs.values(), key=lambda item: item.created_ts, reverse=True)
            return [job.to_dict() for job in ordered[:_MAX_JOBS_KEPT]]

    def get_report_metadata(self, report_id: str) -> dict[str, Any] | None:
        return self.store.get_metadata(report_id)

    def get_report_html_path(self, report_id: str) -> Path | None:
        return self.store.get_html_path(report_id)

    def delete_report(self, report_id: str) -> bool:
        return self.store.delete_report(report_id)

    def list_group_members(self, chat_id: Any, *, days: int = 7, limit: int = 60) -> list[dict[str, Any]]:
        if self.chat_history is None or not self.chat_history.config.enabled:
            return []
        since_ts = time.time() - max(1, min(int(days or 7), 90)) * 86400 if days > 0 else None
        return self.chat_history.get_active_senders(chat_id, since_ts=since_ts, limit=limit)

    async def handle_message(self, event: Any) -> HandlerResult:
        if not is_outgoing(event):
            return HandlerResult.ignored(self.card.id)
        if is_edited_event(event):
            return HandlerResult.ignored(self.card.id)

        message = event_message(event)
        if self._programmatic_message_checker is not None and self._programmatic_message_checker(message):
            return HandlerResult.ignored(self.card.id)

        profile_cfg = getattr(self._app_config, "user_profile", None) or self.user_profile_config
        summary_cfg = getattr(self._app_config, "chat_summary", None) or self.chat_summary_config
        command = extract_deep_report_command(
            message_text(message or event),
            bool(getattr(message, "is_reply", False)),
            self.config,
            profile_prefixes=profile_cfg.command_prefixes if profile_cfg else None,
            summary_prefixes=summary_cfg.command_prefixes if summary_cfg else None,
        )
        if command is None:
            return HandlerResult.ignored(self.card.id)

        msg_key = (str(getattr(message, "chat_id", "")), str(getattr(message, "id", "")))
        if msg_key[1] and msg_key in self._active_messages:
            return HandlerResult.ignored(self.card.id)
        if msg_key[1]:
            self._active_messages.add(msg_key)
        try:
            return await self._handle_telegram_command(event, message, command)
        finally:
            self._active_messages.discard(msg_key)

    async def _handle_telegram_command(
        self,
        event: Any,
        message: Any,
        command: DeepReportCommand,
    ) -> HandlerResult:
        chat_id = getattr(message, "chat_id", getattr(event, "chat_id", None))
        client = getattr(event, "client", None)
        if not _is_group_chat_id(chat_id):
            await self._publish_notice(event, message, "深度报告命令请在目标群聊中发送（报告默认私发到收藏夹，不会发到群里）。")
            return HandlerResult.handled(self.card.id, "private chat rejected")

        cmd_message_id = getattr(message, "id", None)
        replied = await get_reply_message(message) if getattr(message, "is_reply", False) else None
        chat_title, chat_username = await self._resolve_chat_meta(event, int(chat_id))

        # 隐秘交付（收藏夹/仅后台）时立即清理群内触发指令，不留社死痕迹
        stealth = command.delivery in {"saved_messages", "admin_only"}
        if stealth and self.config.delete_command:
            await safe_delete_message(message, "deep_report_stealth_command")

        status_target: Any = "me" if stealth else chat_id
        status_message: Any = None
        if not stealth:
            if self.config.delete_command:
                deleted = await safe_delete_message(message, "deep_report_command")
                if deleted and client is not None and hasattr(client, "send_message"):
                    status_message = await client.send_message(
                        chat_id,
                        format_report_progress("① 正在初始化深度报告任务……", command.scope_label, chat_title),
                        parse_mode="html",
                        link_preview=False,
                    )
                else:
                    await safe_edit_message(
                        message,
                        format_report_progress("① 正在初始化深度报告任务……", command.scope_label, chat_title),
                        parse_mode="html",
                        link_preview=False,
                    )
                    status_message = message
            else:
                await safe_edit_message(
                    message,
                    format_report_progress("① 正在初始化深度报告任务……", command.scope_label, chat_title),
                    parse_mode="html",
                    link_preview=False,
                )
                status_message = message
        elif client is not None and hasattr(client, "send_message"):
            try:
                status_message = await client.send_message(
                    "me",
                    format_report_progress("① 正在初始化深度报告任务……", command.scope_label, chat_title),
                    parse_mode="html",
                    link_preview=False,
                )
            except Exception:
                logger.warning("Failed to open deep report progress message in Saved Messages", exc_info=True)

        async def _progress(stage: str, detail: str = "") -> None:
            nonlocal status_message
            rendered = format_report_progress(stage, detail or command.scope_label, chat_title)
            if status_message is not None:
                ok = await safe_edit_message(status_message, rendered, parse_mode="html", link_preview=False)
                if ok:
                    return
            if client is not None and hasattr(client, "send_message"):
                try:
                    status_message = await client.send_message(
                        status_target,
                        rendered,
                        parse_mode="html",
                        link_preview=False,
                    )
                except Exception:
                    logger.debug("Deep report progress update skipped", exc_info=True)

        try:
            target_id: int | None = None
            target_label = ""
            target_username = ""
            if command.mode == "member":
                target_id, target_label, target_username = await self._resolve_target(
                    client,
                    int(chat_id),
                    command.target_ref,
                    replied=replied,
                )
                if target_id is None:
                    raise ValueError("未能识别目标群友：请回复对方消息，或在命令中指定 @用户名 / 用户 ID。")

            meta, html_path, data, analytics = await self._generate_report_pipeline(
                client=client,
                chat_id=int(chat_id),
                chat_title=chat_title,
                chat_username=chat_username,
                mode=command.mode,
                target_id=target_id,
                target_label=target_label,
                target_username=target_username,
                scope_kind=command.scope_kind,
                duration_seconds=command.duration_seconds,
                limit=command.limit,
                scope_label=command.scope_label,
                question=command.question,
                delivery=command.delivery,
                cmd_message_id=cmd_message_id,
                progress_cb=_progress,
            )

            preview_url = self._build_preview_url(meta["report_id"])
            caption = build_telegram_caption(data, analytics, preview_url=preview_url)
            if command.delivery == "admin_only":
                done_msg = (
                    f"<b>📊 深度报告已生成并存入管理后台</b>\n"
                    f"<b>{html.escape(data.title)}</b>\n"
                    f"<i>群聊：{html.escape(chat_title)} · 样本 {analytics.total_messages:,} 条</i>"
                )
                if preview_url:
                    done_msg += f'\n🔗 <a href="{html.escape(preview_url, quote=True)}">在线查看交互式报告</a>'
                if status_message is not None:
                    await safe_edit_message(status_message, done_msg, parse_mode="html", link_preview=False)
                elif client is not None and hasattr(client, "send_message"):
                    await client.send_message("me", done_msg, parse_mode="html", link_preview=False)
            else:
                deliver_target: Any = "me" if command.delivery == "saved_messages" else chat_id
                await self._send_report_file(
                    client=client,
                    target=deliver_target,
                    html_path=html_path,
                    caption=caption,
                    filename=meta["filename"],
                )
                if status_message is not None:
                    await safe_delete_message(status_message, "deep_report_progress_cleanup")

            return HandlerResult.handled(
                self.card.id,
                "deep report generated",
                {"report_id": meta["report_id"], "mode": command.mode, "delivery": command.delivery},
            )
        except Exception as exc:
            logger.exception("Deep report generation failed: chat_id=%s mode=%s error=%s", chat_id, command.mode, exc)
            self.card.metrics["failures"] = int(self.card.metrics.get("failures", 0)) + 1
            err_html = f"<b>📊 深度报告生成失败</b>\n{html.escape(truncate_text(str(exc), 420))}"
            if status_message is not None:
                await safe_edit_message(status_message, err_html, parse_mode="html", link_preview=False)
            elif client is not None and hasattr(client, "send_message"):
                try:
                    await client.send_message(status_target, err_html, parse_mode="html", link_preview=False)
                except Exception:
                    pass
            return HandlerResult.handled(self.card.id, "deep report failed")

    def start_admin_job(
        self,
        *,
        chat_id: int,
        mode: str = "group",
        target_ref: str = "",
        scope_kind: str = "duration",
        days: int | None = None,
        limit: int | None = None,
        question: str = "",
        delivery: str = "admin_only",
    ) -> DeepReportJob:
        normalized_mode = "member" if str(mode).strip().lower() == "member" else "group"
        normalized_delivery = str(delivery or "admin_only").strip().lower()
        if normalized_delivery not in {"admin_only", "saved_messages", "current_chat"}:
            normalized_delivery = "admin_only"

        eff_limit = max(50, min(int(limit or self.config.default_limit), self.config.max_limit))
        eff_days = max(1, min(int(days or self.config.default_days), 30))
        if scope_kind == "today":
            scope_label = "今天"
            duration_seconds = 0
        elif scope_kind == "count":
            scope_label = f"最近 {eff_limit} 条"
            duration_seconds = 0
        else:
            scope_kind = "duration"
            duration_seconds = eff_days * 86400
            scope_label = f"最近 {eff_days} 天"

        chat_title, chat_username = self._lookup_configured_chat_meta(int(chat_id))
        now = time.time()
        job = DeepReportJob(
            job_id=f"job_{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}_{secrets.token_hex(3)}",
            mode=normalized_mode,
            chat_id=int(chat_id),
            chat_title=chat_title,
            target_ref=str(target_ref or "").strip(),
            scope_label=scope_label,
            question=str(question or "").strip(),
            delivery=normalized_delivery,
            status="running",
            phase="准备中",
            progress_pct=5,
            message="正在初始化深度报告任务……",
            created_at=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            created_ts=now,
        )
        with self._jobs_lock:
            self._jobs[job.job_id] = job
            if len(self._jobs) > _MAX_JOBS_KEPT:
                oldest = sorted(self._jobs.values(), key=lambda item: item.created_ts)[: len(self._jobs) - _MAX_JOBS_KEPT]
                for stale in oldest:
                    self._jobs.pop(stale.job_id, None)

        task = asyncio.create_task(
            self._run_admin_job(
                job=job,
                chat_username=chat_username,
                scope_kind=scope_kind,
                duration_seconds=duration_seconds,
                limit=eff_limit,
            )
        )
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return job

    async def _run_admin_job(
        self,
        *,
        job: DeepReportJob,
        chat_username: str,
        scope_kind: str,
        duration_seconds: int,
        limit: int,
    ) -> None:
        client = self._telegram_client_getter() if self._telegram_client_getter else None

        async def _progress(stage: str, detail: str = "") -> None:
            pct = job.progress_pct
            if "②" in stage:
                pct = 25
            elif "③" in stage:
                pct = 55
            elif "④" in stage:
                pct = 82
            elif "⑤" in stage:
                pct = 95
            with self._jobs_lock:
                job.phase = stage
                job.progress_pct = max(job.progress_pct, pct)
                job.message = detail or stage

        try:
            target_id: int | None = None
            target_label = ""
            target_username = ""
            if job.mode == "member":
                if not job.target_ref:
                    raise ValueError("群友深度档案模式必须指定目标成员（选择成员或输入 @用户名 / ID）。")
                target_id, target_label, target_username = await self._resolve_target(
                    client,
                    job.chat_id,
                    job.target_ref,
                    replied=None,
                )
                if target_id is None:
                    raise ValueError(f"找不到目标成员：{job.target_ref}")

            meta, html_path, data, analytics = await self._generate_report_pipeline(
                client=client,
                chat_id=job.chat_id,
                chat_title=job.chat_title,
                chat_username=chat_username,
                mode=job.mode,
                target_id=target_id,
                target_label=target_label,
                target_username=target_username,
                scope_kind=scope_kind,
                duration_seconds=duration_seconds,
                limit=limit,
                scope_label=job.scope_label,
                question=job.question,
                delivery=job.delivery,
                cmd_message_id=None,
                progress_cb=_progress,
            )

            if job.delivery in {"saved_messages", "current_chat"}:
                preview_url = self._build_preview_url(meta["report_id"])
                caption = build_telegram_caption(data, analytics, preview_url=preview_url)
                deliver_target: Any = "me" if job.delivery == "saved_messages" else job.chat_id
                await self._send_report_file(
                    client=client,
                    target=deliver_target,
                    html_path=html_path,
                    caption=caption,
                    filename=meta["filename"],
                )

            with self._jobs_lock:
                job.status = "completed"
                job.phase = "已完成"
                job.progress_pct = 100
                job.report_id = meta["report_id"]
                job.message = f"报告已生成：{data.title}"
                job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        except Exception as exc:
            logger.exception("Admin deep report job failed: job_id=%s error=%s", job.job_id, exc)
            self.card.metrics["failures"] = int(self.card.metrics.get("failures", 0)) + 1
            with self._jobs_lock:
                job.status = "failed"
                job.phase = "生成失败"
                job.error = str(exc)
                job.message = f"生成失败：{truncate_text(str(exc), 220)}"
                job.finished_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())

    async def resend_report(self, report_id: str, *, delivery: str = "saved_messages") -> dict[str, Any]:
        meta = self.store.get_metadata(report_id)
        html_path = self.store.get_html_path(report_id)
        if meta is None or html_path is None:
            raise ValueError("报告不存在或已被删除。")
        client = self._telegram_client_getter() if self._telegram_client_getter else None
        target: Any = "me" if delivery == "saved_messages" else int(meta["chat_id"])
        preview_url = self._build_preview_url(report_id)
        lines = [
            f"<b>📊 {html.escape(str(meta.get('title') or '深度分析报告'))}</b>",
            f"<i>{html.escape(str(meta.get('chat_title') or ''))} · {html.escape(str(meta.get('time_span') or ''))} · {int(meta.get('total_messages') or 0):,} 条</i>",
        ]
        if meta.get("verdict"):
            lines.append(f"<blockquote>{html.escape(truncate_text(str(meta['verdict']), 320))}</blockquote>")
        if preview_url:
            lines.append(f'🔗 <a href="{html.escape(preview_url, quote=True)}">在线查看完整交互式报告</a>')
        caption = "\n".join(lines)
        await self._send_report_file(
            client=client,
            target=target,
            html_path=html_path,
            caption=caption,
            filename=str(meta.get("filename") or f"{report_id}.html"),
        )
        return meta

    async def _generate_report_pipeline(
        self,
        *,
        client: Any,
        chat_id: int,
        chat_title: str,
        chat_username: str,
        mode: str,
        target_id: int | None,
        target_label: str,
        target_username: str,
        scope_kind: str,
        duration_seconds: int,
        limit: int,
        scope_label: str,
        question: str,
        delivery: str,
        cmd_message_id: int | None,
        progress_cb: Callable[[str, str], Awaitable[None]],
    ) -> tuple[dict[str, Any], Path, DeepReportData, DeepReportAnalytics]:
        started_at = time.monotonic()
        effective_model = self._effective_model()
        await progress_cb("② 正在汇总群聊记录与本地行为量化统计……", f"{scope_label}（上限 {limit:,} 条）")

        messages = await self._collect_messages(
            client=client,
            chat_id=chat_id,
            chat_username=chat_username,
            scope_kind=scope_kind,
            duration_seconds=duration_seconds,
            limit=limit,
            cmd_message_id=cmd_message_id,
        )
        if len(messages) < self.config.min_required_messages:
            raise ValueError(
                f"范围内仅获取到 {len(messages)} 条有效文本消息，至少需要 {self.config.min_required_messages} 条才可生成深度报告。"
            )

        analytics = await asyncio.to_thread(
            compute_deep_report_analytics,
            messages,
            mode=mode,
            chat_id=chat_id,
            chat_title=chat_title,
            chat_username=chat_username,
            scope_label=scope_label,
            target_id=target_id,
            target_label=target_label,
            target_username=target_username,
            question=question,
        )
        if mode == "member" and analytics.target_count < 3:
            raise ValueError(
                f"目标成员 {analytics.target_label or target_label} 在当前范围（{scope_label}）内仅有 {analytics.target_count} 条发言，样本过少，建议扩大时间跨度（如 7d / 14d）。"
            )

        by_msg_id = {msg.message_id: msg for msg in messages}
        transcript_lines = _build_evidence_transcript_lines(messages, analytics)
        transcript_text = "\n".join(transcript_lines)

        await progress_cb(
            f"③ 已分析 {analytics.total_messages:,} 条消息，正在调用 {effective_model or 'AI 模型'} 进行深度推理……",
            f"检测到 {len(analytics.burst_windows)} 个高能互动窗口"
            + (" · 已自动开启事实核查与争论复盘" if analytics.forensic_recommended else ""),
        )

        raw_report, total_tokens = await self._run_ai_synthesis(
            analytics=analytics,
            transcript_lines=transcript_lines,
            transcript_text=transcript_text,
            question=question,
            progress_cb=progress_cb,
        )

        await progress_cb("④ 正在本地校验原话证据链并渲染离线 HTML 档案……", "")
        elapsed = time.monotonic() - started_at
        now = time.time()
        report_id = f"dr_{time.strftime('%Y%m%d_%H%M%S', time.localtime(now))}_{secrets.token_hex(3)}"
        dossier_code = f"DOSSIER #TG-{time.strftime('%Y-%m%d', time.localtime(now))}"

        report_data = normalize_deep_report_data(
            raw=raw_report,
            analytics=analytics,
            by_msg_id=by_msg_id,
            report_id=report_id,
            dossier_code=dossier_code,
            question=question,
            model=effective_model,
            total_tokens=total_tokens,
            elapsed_seconds=elapsed,
            generated_at=time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        )
        html_content = render_deep_report_html(report_data, analytics)
        filename = build_report_filename(report_data, analytics)

        await progress_cb("⑤ 正在存档报告并准备交付……", filename)
        metadata = self.store.save_report(
            report_id,
            html_content,
            {
                "report_id": report_id,
                "dossier_code": dossier_code,
                "mode": analytics.mode,
                "forensic_mode": report_data.forensic_mode,
                "title": report_data.title,
                "verdict": report_data.verdict,
                "chat_id": analytics.chat_id,
                "chat_title": analytics.chat_title,
                "target_id": analytics.target_id,
                "target_label": analytics.target_label,
                "scope_label": analytics.scope_label,
                "time_span": analytics.time_span,
                "question": question,
                "total_messages": analytics.total_messages,
                "target_messages": analytics.target_count,
                "active_users": analytics.active_users,
                "model": effective_model,
                "total_tokens": total_tokens,
                "elapsed_seconds": round(elapsed, 1),
                "delivery": delivery,
                "filename": filename,
                "created_at": report_data.generated_at,
                "created_ts": now,
            },
        )
        html_path = self.store.get_html_path(report_id)
        if html_path is None:
            raise RuntimeError("深度报告文件保存失败。")

        self.card.metrics["generated"] = int(self.card.metrics.get("generated", 0)) + 1
        self.card.metrics["last_report_id"] = report_id
        self.card.metrics["last_title"] = report_data.title
        self.card.metrics["last_mode"] = analytics.mode
        self.card.metrics["last_message_count"] = analytics.total_messages
        self.card.metrics["last_model"] = effective_model
        return metadata, html_path, report_data, analytics

    async def _collect_messages(
        self,
        *,
        client: Any,
        chat_id: int,
        chat_username: str,
        scope_kind: str,
        duration_seconds: int,
        limit: int,
        cmd_message_id: int | None,
    ) -> list[ReportMessage]:
        since_ts = _compute_since_ts(scope_kind, duration_seconds)
        fetch_limit = max(20, min(int(limit or self.config.default_limit), self.config.max_limit))
        archived_rows: list[StoredChatMessage] = []
        archived_profiles: dict[int, tuple[str, str]] = {}
        backfill_complete = False

        if self.chat_history is not None and self.chat_history.config.enabled:
            store = self.chat_history

            def _read_local() -> tuple[list[StoredChatMessage], dict[int, tuple[str, str]], bool]:
                rows = store.get_chat_messages_range(
                    chat_id,
                    max_message_id=cmd_message_id,
                    since_ts=since_ts,
                    limit=min(20000, fetch_limit + 40),
                )
                sender_ids = [row.sender_id for row in rows if row.sender_id is not None]
                profiles = store.get_sender_profiles(sender_ids)
                bf = store.get_backfill_state(chat_id)
                return rows, profiles, bool(bf and bf.is_complete)

            try:
                archived_rows, archived_profiles, backfill_complete = await asyncio.to_thread(_read_local)
            except Exception:
                logger.exception("Deep report local archive read failed; falling back to Telegram: chat_id=%s", chat_id)

        archived_msgs = [
            _report_message_from_stored(row, archived_profiles, chat_id, chat_username)
            for row in archived_rows
            if not _should_skip_report_message(row.message_id, row.text, cmd_message_id, self.config)
        ]

        needs_live = False
        if client is not None and hasattr(client, "iter_messages"):
            if not archived_msgs:
                needs_live = True
            elif scope_kind == "count" and len(archived_msgs) < fetch_limit and not backfill_complete:
                needs_live = True
            elif scope_kind in {"duration", "today"} and since_ts is not None and not backfill_complete:
                earliest = archived_msgs[0].sent_at
                if len(archived_msgs) < fetch_limit and (earliest is None or earliest.timestamp() > since_ts + 120):
                    needs_live = True

        live_msgs: list[ReportMessage] = []
        if needs_live and client is not None:
            live_msgs = await _fetch_live_report_messages(
                client,
                chat_id,
                chat_username=chat_username,
                cmd_message_id=cmd_message_id,
                since_ts=since_ts,
                limit=min(3000, fetch_limit + 40),
                config=self.config,
            )

        merged = _merge_report_messages(archived_msgs, live_msgs, limit=fetch_limit)
        return await self._enrich_missing_sender_names(client, merged)

    async def _enrich_missing_sender_names(
        self,
        client: Any,
        messages: list[ReportMessage],
    ) -> list[ReportMessage]:
        missing_counts: dict[int, int] = {}
        for item in messages:
            if item.sender_id is not None and not item.sender_name and not item.sender_username:
                missing_counts[item.sender_id] = missing_counts.get(item.sender_id, 0) + 1
        if not missing_counts or client is None or not hasattr(client, "get_entity"):
            return messages

        top_missing = [
            sid
            for sid, _ in sorted(missing_counts.items(), key=lambda pair: pair[1], reverse=True)[
                :_MAX_LIVE_ENTITY_LOOKUPS
            ]
        ]
        resolved: dict[int, tuple[str, str]] = {}
        for sid in top_missing:
            try:
                entity = await asyncio.wait_for(client.get_entity(sid), timeout=2.5)
                username, display_name = _entity_name_parts(entity)
                if username or display_name:
                    resolved[sid] = (username, display_name)
                    if self.chat_history is not None:
                        await asyncio.to_thread(
                            self.chat_history.upsert_sender_profile,
                            sid,
                            username=username,
                            display_name=display_name,
                        )
            except Exception:
                continue
        if not resolved:
            return messages

        return [
            ReportMessage(
                message_id=item.message_id,
                sender_id=item.sender_id,
                sender_name=resolved[item.sender_id][1] if item.sender_id in resolved and not item.sender_name else item.sender_name,
                sender_username=resolved[item.sender_id][0] if item.sender_id in resolved and not item.sender_username else item.sender_username,
                sent_at=item.sent_at,
                text=item.text,
                reply_to_message_id=item.reply_to_message_id,
                is_outgoing=item.is_outgoing,
                link=item.link,
            )
            for item in messages
        ]

    async def _run_ai_synthesis(
        self,
        *,
        analytics: DeepReportAnalytics,
        transcript_lines: list[str],
        transcript_text: str,
        question: str,
        progress_cb: Callable[[str, str], Awaitable[None]],
    ) -> tuple[dict[str, Any], int]:
        analytics_block = format_deep_analytics_for_prompt(analytics)
        if len(transcript_text) <= _DIRECT_MAX_CHARS:
            prompt = _build_direct_report_prompt(
                analytics=analytics,
                analytics_block=analytics_block,
                transcript_text=transcript_text,
                question=question,
            )
            parsed, used_tokens = await self._call_ai_json_with_timeout(
                prompt,
                _REDUCE_SYSTEM_PROMPT,
                reasoning_effort="medium",
            )
            return parsed, used_tokens

        chunks = _split_lines_to_chunks(transcript_lines, _CHUNK_MAX_CHARS, max_chunks=_MAX_MAP_CHUNKS)
        await progress_cb(
            f"③ 记录较长（{analytics.total_messages:,} 条），正在分 {len(chunks)} 段并发挖掘证据链……",
            f"已自动提取 {len(analytics.burst_windows)} 个多方互动窗口",
        )
        semaphore = asyncio.Semaphore(_CHUNK_CONCURRENCY)
        chunk_cards: list[dict[str, Any] | None] = [None] * len(chunks)
        chunk_tokens: list[int] = [0] * len(chunks)
        chunk_errors: list[Exception] = []

        async def _map_chunk(index: int, chunk_text: str) -> None:
            map_prompt = _build_map_prompt(
                analytics=analytics,
                chunk_text=chunk_text,
                chunk_index=index + 1,
                chunk_total=len(chunks),
                question=question,
            )
            async with semaphore:
                try:
                    parsed, used_tokens = await self._call_ai_json_with_timeout(
                        map_prompt,
                        _MAP_SYSTEM_PROMPT,
                        reasoning_effort="low",
                    )
                    chunk_cards[index] = parsed
                    chunk_tokens[index] = used_tokens
                except Exception as exc:
                    logger.warning(
                        "Deep report map chunk %s/%s failed: %s",
                        index + 1,
                        len(chunks),
                        exc,
                    )
                    chunk_errors.append(exc)

        await asyncio.gather(*(_map_chunk(idx, text) for idx, text in enumerate(chunks)))

        valid_cards = [card for card in chunk_cards if isinstance(card, dict) and card]
        if not valid_cards:
            if chunk_errors:
                raise chunk_errors[0]
            raise ValueError("分段提取均未产出有效证据卡片，请检查模型配置后重试。")

        await progress_cb(
            f"④ 已完成 {len(valid_cards)}/{len(chunks)} 段证据提取，正在全局综合生成深度报告……",
            "正在汇总事实核查、争论复盘与五维画像",
        )
        reduce_prompt = _build_reduce_report_prompt(
            analytics=analytics,
            analytics_block=analytics_block,
            chunk_cards=valid_cards,
            question=question,
        )
        final_parsed, final_tokens = await self._call_ai_json_with_timeout(
            reduce_prompt,
            _REDUCE_SYSTEM_PROMPT,
            reasoning_effort="medium",
        )
        return final_parsed, sum(chunk_tokens) + final_tokens

    async def _call_ai_json_with_timeout(
        self,
        prompt: str,
        system_prompt: str,
        *,
        reasoning_effort: str = "medium",
    ) -> tuple[dict[str, Any], int]:
        timeout_seconds = max(15.0, float(self.config.timeout_seconds))
        started_at = time.monotonic()
        task = asyncio.create_task(
            self._call_ai_json(prompt, system_prompt, reasoning_effort=reasoning_effort)
        )
        self._active_tasks.add(task)
        try:
            done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
            if task in done:
                return await task
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            self._active_tasks.discard(task)

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        error = f"深度报告 AI 推理超过 {timeout_seconds:g} 秒，已自动停止。请在配置中适当调高超时或缩小时间跨度。"
        self._record_ai_usage(self._protocol_name(), self._effective_model(), False, started_at, error=error)
        raise TimeoutError(error)

    async def _call_ai_json(
        self,
        prompt: str,
        system_prompt: str,
        *,
        reasoning_effort: str = "medium",
    ) -> tuple[dict[str, Any], int]:
        provider = self.ai_config.reply_provider
        model = self._effective_model()
        if not provider.api_key:
            raise ValueError("请先在管理后台的「AI 服务配置」中填写回复服务 API Key。")
        if not model:
            raise ValueError("请先在「AI 服务配置」中填写默认模型，或在「深度报告」中指定独立模型。")

        use_anthropic = is_anthropic_provider(provider.provider_type)
        use_chat_completions = is_chat_completions_provider(provider.provider_type)
        protocol = self._protocol_name()
        base_max_tokens = max(2048, int(self.config.max_tokens or 24000))

        # 若首轮因深度思考耗尽输出上限或 JSON 截断，自动降思考强度并扩容重试一次
        attempts: list[tuple[int, str]] = [
            (base_max_tokens, reasoning_effort),
            (min(65536, max(base_max_tokens * 2, 32000)), "low"),
        ]
        total_used_tokens = 0

        for attempt_idx, (eff_max_tokens, eff_effort) in enumerate(attempts):
            started_at = time.monotonic()
            response: Any = None
            logger.info(
                "Deep report AI request started: attempt=%s protocol=%s model=%s max_tokens=%s effort=%s prompt_chars=%s",
                attempt_idx + 1,
                protocol,
                model,
                eff_max_tokens,
                eff_effort or "default",
                len(prompt),
            )
            try:
                if use_anthropic:
                    response = await self._call_anthropic(prompt, system_prompt, model, max_tokens=eff_max_tokens)
                    answer, _ = collect_anthropic_text_and_sources(response)
                elif use_chat_completions:
                    response = await self._call_openai_chat_completions(
                        prompt,
                        system_prompt,
                        model,
                        max_tokens=eff_max_tokens,
                    )
                    answer, _ = collect_chat_completions_text_and_sources(response)
                else:
                    response = await self._call_openai_responses(
                        prompt,
                        system_prompt,
                        model,
                        max_tokens=eff_max_tokens,
                        reasoning_effort=eff_effort,
                    )
                    answer, _ = collect_response_text_and_sources(response)

                counts = extract_usage_counts(response)
                total_used_tokens += counts["total_tokens"]
                truncated, trunc_reason = _inspect_truncation(response, protocol)
                reasoning_tokens = counts.get("reasoning_tokens", 0)
                output_tokens = counts.get("output_tokens", 0)
                reasoning_exhausted = (
                    not (answer or "").strip()
                    and output_tokens > 0
                    and reasoning_tokens >= int(output_tokens * 0.8)
                )

                try:
                    parsed = parse_report_json(answer)
                    self._record_ai_usage(protocol, model, True, started_at, response)
                    logger.info(
                        "Deep report AI request completed: attempt=%s model=%s latency_ms=%s output_tokens=%s reasoning_tokens=%s answer_chars=%s",
                        attempt_idx + 1,
                        model,
                        int((time.monotonic() - started_at) * 1000),
                        output_tokens,
                        reasoning_tokens,
                        len(answer or ""),
                    )
                    return parsed, total_used_tokens
                except ValueError as parse_exc:
                    if reasoning_exhausted:
                        friendly = ValueError(
                            f"模型内部思考耗尽了输出上限（思考 {reasoning_tokens:,} / 上限 {eff_max_tokens:,} tokens），"
                            "未返回正文。请在「深度报告」配置中调高「最大输出 Tokens」或换用思考消耗更低的模型。"
                        )
                    elif truncated:
                        friendly = ValueError(
                            f"模型输出达到最大 Tokens 上限（{eff_max_tokens:,}，原因：{trunc_reason or 'max_tokens'}，思考占 {reasoning_tokens:,} tokens），"
                            "导致 JSON 被截断。请调高「最大输出 Tokens」后重试。"
                        )
                    else:
                        friendly = parse_exc

                    self._record_ai_usage(protocol, model, False, started_at, response, str(friendly))
                    logger.warning(
                        "Deep report JSON parse failed: attempt=%s model=%s output_tokens=%s reasoning_tokens=%s truncated=%s answer_preview=%r error=%s",
                        attempt_idx + 1,
                        model,
                        output_tokens,
                        reasoning_tokens,
                        truncated,
                        truncate_text((answer or "").strip(), 160),
                        friendly,
                    )
                    if attempt_idx + 1 < len(attempts):
                        continue
                    raise friendly from parse_exc
            except ValueError:
                raise
            except Exception as exc:
                self._record_ai_usage(protocol, model, False, started_at, response, str(exc))
                raise

        raise ValueError("AI 未返回可解析的深度报告 JSON。")

    async def _call_openai_responses(
        self,
        prompt: str,
        system_prompt: str,
        model: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str = "",
    ) -> Any:
        if AsyncOpenAI is None:
            raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
        provider = self.ai_config.reply_provider
        eff_max_tokens = max(2048, int(max_tokens or self.config.max_tokens or 24000))
        client, http_client, pooled = acquire_async_openai_client(
            AsyncOpenAI,
            api_key=provider.api_key,
            base_url=provider.base_url,
            timeout=self.config.timeout_seconds,
        )
        base_kwargs: dict[str, Any] = {
            "model": model,
            "input": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "store": False,
            "max_output_tokens": eff_max_tokens,
        }
        try:
            if reasoning_effort:
                try:
                    return await client.responses.create(
                        **base_kwargs,
                        reasoning={"effort": reasoning_effort},
                    )
                except Exception as exc:
                    if _should_retry_without_reasoning_param(exc):
                        logger.info(
                            "Deep report responses API rejected reasoning parameter; retrying without it: model=%s error=%s",
                            model,
                            truncate_text(str(exc), 160),
                        )
                        return await client.responses.create(**base_kwargs)
                    raise
            return await client.responses.create(**base_kwargs)
        finally:
            await release_async_openai_client(client, http_client, pooled=pooled)

    async def _call_openai_chat_completions(
        self,
        prompt: str,
        system_prompt: str,
        model: str,
        *,
        max_tokens: int | None = None,
    ) -> Any:
        if AsyncOpenAI is None:
            raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
        provider = self.ai_config.reply_provider
        eff_max_tokens = max(2048, int(max_tokens or self.config.max_tokens or 24000))
        client, http_client, pooled = acquire_async_openai_client(
            AsyncOpenAI,
            api_key=provider.api_key,
            base_url=provider.base_url,
            timeout=self.config.timeout_seconds,
        )
        try:
            return await client.chat.completions.create(
                model=model,
                messages=build_openai_chat_messages(prompt, [], "", system_prompt=system_prompt),
                max_tokens=eff_max_tokens,
            )
        finally:
            await release_async_openai_client(client, http_client, pooled=pooled)

    async def _call_anthropic(
        self,
        prompt: str,
        system_prompt: str,
        model: str,
        *,
        max_tokens: int | None = None,
    ) -> Any:
        provider = self.ai_config.reply_provider
        eff_max_tokens = max(2048, int(max_tokens or self.config.max_tokens or 24000))
        client = make_async_anthropic_client(provider.api_key, provider.base_url, self.config.timeout_seconds)
        try:
            return await anthropic_create_message(
                client,
                {
                    "model": model,
                    "max_tokens": eff_max_tokens,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        finally:
            await aclose_anthropic(client)

    async def _send_report_file(
        self,
        *,
        client: Any,
        target: Any,
        html_path: Path,
        caption: str,
        filename: str,
    ) -> None:
        safe_caption = truncate_text(caption, 980)
        if client is not None and hasattr(client, "send_file"):
            # 用 bytes 包装带可读文件名上传，确保客户端显示为友好中文报告名
            raw_bytes = html_path.read_bytes()
            import io

            buf = io.BytesIO(raw_bytes)
            buf.name = filename
            await client.send_file(
                target,
                buf,
                caption=safe_caption,
                parse_mode="html",
                force_document=True,
            )
            return
        if self._telegram_file_sender is not None:
            await self._telegram_file_sender(str(target), html_path, caption=safe_caption)
            return
        raise RuntimeError("当前 Telegram 客户端未连接，无法发送深度报告附件（但报告已成功存入管理后台）。")

    async def _resolve_target(
        self,
        client: Any,
        chat_id: int,
        target_ref: str,
        *,
        replied: Any,
    ) -> tuple[int | None, str, str]:
        cleaned = (target_ref or "").strip()
        if cleaned:
            if client is not None and hasattr(client, "get_entity"):
                lookup: Any = int(cleaned) if re.fullmatch(r"-?\d+", cleaned) else cleaned
                try:
                    entity = await asyncio.wait_for(client.get_entity(lookup), timeout=4.0)
                    uid = getattr(entity, "id", None)
                    username, display_name = _entity_name_parts(entity)
                    if isinstance(uid, int):
                        label = display_name or (f"@{username}" if username else f"用户{uid}")
                        return uid, label, username
                except Exception:
                    pass
            if self.chat_history is not None and self.chat_history.config.enabled:
                resolved_id = await asyncio.to_thread(self.chat_history.resolve_sender_id_by_ref, chat_id, cleaned)
                if resolved_id is not None:
                    profiles = await asyncio.to_thread(self.chat_history.get_sender_profiles, [resolved_id])
                    username, display_name = profiles.get(resolved_id, ("", ""))
                    label = display_name or (f"@{username}" if username else f"用户{resolved_id}")
                    return resolved_id, label, username
            if re.fullmatch(r"-?\d+", cleaned):
                uid = int(cleaned)
                return uid, f"用户{uid}", ""
            return None, "", ""

        if replied is not None:
            sender = getattr(replied, "sender", None)
            if sender is None and hasattr(replied, "get_sender"):
                try:
                    sender = await replied.get_sender()
                except Exception:
                    sender = None
            sid = getattr(replied, "sender_id", None)
            if sender is None and sid is not None and client is not None and hasattr(client, "get_entity"):
                try:
                    sender = await asyncio.wait_for(client.get_entity(sid), timeout=3.0)
                except Exception:
                    sender = None
            uid = getattr(sender, "id", None) if sender is not None else sid
            if isinstance(sid, int) and sid < 0:
                uid = sid
            username, display_name = _entity_name_parts(sender)
            if isinstance(uid, int):
                label = display_name or (f"@{username}" if username else f"用户{uid}")
                return uid, label, username
        return None, "", ""

    async def _resolve_chat_meta(self, event: Any, chat_id: int) -> tuple[str, str]:
        title, username = self._lookup_configured_chat_meta(chat_id)
        if title and title != str(chat_id):
            return title, username
        chat = getattr(event, "chat", None)
        if chat is None and hasattr(event, "get_chat"):
            try:
                chat = await asyncio.wait_for(event.get_chat(), timeout=2.5)
            except Exception:
                chat = None
        if chat is not None:
            uname, dname = _entity_name_parts(chat)
            return dname or title or str(chat_id), uname or username
        return title or str(chat_id), username

    def _lookup_configured_chat_meta(self, chat_id: int) -> tuple[str, str]:
        meta_map = self.telegram_config.monitored_group_meta if self.telegram_config is not None else {}
        entry = meta_map.get(str(chat_id), {}) if isinstance(meta_map, dict) else {}
        title = str(entry.get("title") or "").strip() or str(chat_id)
        username = str(entry.get("username") or "").strip().lstrip("@")
        return title, username

    async def _publish_notice(self, event: Any, message: Any, text: str) -> None:
        rendered = f"<b>📊 深度报告</b>\n{html.escape(text)}"
        await safe_edit_message(message, rendered, parse_mode="html", link_preview=False)

    def _build_preview_url(self, report_id: str) -> str:
        base = (self.config.admin_base_url or "").strip().rstrip("/")
        if not base:
            return ""
        return f"{base}/reports/{report_id}"

    def _effective_model(self) -> str:
        return self.config.model.strip() or self.ai_config.reply_provider.model.strip()

    def _protocol_name(self) -> str:
        provider_type = self.ai_config.reply_provider.provider_type
        if is_anthropic_provider(provider_type):
            return "messages"
        if is_chat_completions_provider(provider_type):
            return "chat_completions"
        return "responses"

    def _record_ai_usage(
        self,
        protocol: str,
        model: str,
        success: bool,
        started_at: float,
        source: Any = None,
        error: str = "",
    ) -> None:
        now = time.time()
        record = {
            "ts": now,
            "iso_time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            "day": time.strftime("%Y-%m-%d", time.localtime(now)),
            "feature": "deep_report",
            "provider": protocol,
            "model": model or "unknown",
            "success": bool(success),
            "latency_ms": int(max(0, (time.monotonic() - started_at) * 1000)),
            **extract_usage_counts(source),
        }
        if error:
            record["error"] = error[:800]
        try:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            with self.usage_path.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            logger.exception("Failed to write deep report AI usage stats")

    def _sync_card_config(self) -> None:
        self.card.config = asdict(self.config)

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        if path.is_absolute() or self.project_root is None:
            return path
        return self.project_root / path


def validate_report_id(report_id: str) -> str:
    cleaned = str(report_id or "").strip()
    if not _SAFE_REPORT_ID_RE.fullmatch(cleaned):
        raise ValueError("无效的报告 ID。")
    return cleaned


def _match_prefix(stripped: str, prefixes: list[str] | None) -> tuple[str, str] | None:
    if not prefixes:
        return None
    for prefix in sorted((item.strip() for item in prefixes if item.strip()), key=len, reverse=True):
        if stripped == prefix:
            return prefix, ""
        if len(stripped) > len(prefix) and stripped.startswith(prefix) and stripped[len(prefix)].isspace():
            return prefix, stripped[len(prefix) :].strip()
    return None


def extract_deep_report_command(
    text: str,
    is_reply: bool,
    config: DeepReportConfig,
    *,
    profile_prefixes: list[str] | None = None,
    summary_prefixes: list[str] | None = None,
) -> DeepReportCommand | None:
    """Parse /report direct commands as well as /fx ... report and /sum ... report bridges."""
    stripped = (text or "").strip()
    if not stripped:
        return None

    source_bridge = "direct"
    matched = _match_prefix(stripped, config.command_prefixes)
    if matched is None and profile_prefixes:
        cand = _match_prefix(stripped, profile_prefixes)
        if cand is not None:
            source_bridge = "user_profile"
            matched = cand
    if matched is None and summary_prefixes:
        cand = _match_prefix(stripped, summary_prefixes)
        if cand is not None:
            source_bridge = "chat_summary"
            matched = cand
    if matched is None:
        return None

    _prefix, rest = matched
    raw_tokens = rest.split() if rest else []

    if source_bridge != "direct":
        # 兼容桥接模式必须显式出现 report / 报告 / 深度 等关键词，以免影响原 /fx 和 /sum
        report_idx = next(
            (idx for idx, tok in enumerate(raw_tokens) if tok.lower() in _REPORT_BRIDGE_TOKENS),
            None,
        )
        if report_idx is None:
            return None
        raw_tokens.pop(report_idx)

    delivery = config.default_delivery
    force_group = False
    remaining: list[str] = []
    for tok in raw_tokens:
        low = tok.lower()
        if low in _DELIVERY_CURRENT_TOKENS:
            delivery = "current_chat"
        elif low in _DELIVERY_SAVED_TOKENS:
            delivery = "saved_messages"
        elif low in _DELIVERY_ADMIN_TOKENS:
            delivery = "admin_only"
        elif low in _GROUP_FORCE_TOKENS and source_bridge != "user_profile":
            force_group = True
        else:
            remaining.append(tok)

    target_ref = ""
    if remaining:
        first = remaining[0]
        if first.startswith("@") and len(first) >= 2:
            target_ref = remaining.pop(0)
        elif re.fullmatch(r"-?\d+", first):
            val = int(first)
            if val < 0 or val > 20000:
                target_ref = remaining.pop(0)

    scope_kind = "duration"
    duration_seconds = config.default_days * 86400
    limit = config.default_limit
    scope_label = f"最近 {config.default_days} 天"

    # 允许范围参数出现在剩余词的首位（如 5d / today / 2000）或末尾（如 @user 为什么 5d）
    parsed_scope = _pop_scope_token(remaining, config)
    if parsed_scope is not None:
        scope_kind, duration_seconds, limit, scope_label = parsed_scope

    question = " ".join(remaining).strip()

    if source_bridge == "user_profile":
        mode = "member"
    elif target_ref:
        mode = "member"
    elif force_group:
        mode = "group"
    elif source_bridge == "chat_summary":
        mode = "group"
    elif is_reply:
        mode = "member"
    else:
        mode = "group"

    return DeepReportCommand(
        mode=mode,
        target_ref=target_ref,
        scope_kind=scope_kind,
        duration_seconds=duration_seconds,
        limit=limit,
        scope_label=scope_label,
        question=question,
        delivery=delivery,
        source_bridge=source_bridge,
    )


def _pop_scope_token(
    tokens: list[str],
    config: DeepReportConfig,
) -> tuple[str, int, int, str] | None:
    if not tokens:
        return None
    for idx in (0, len(tokens) - 1):
        tok = tokens[idx]
        if _TODAY_TOKEN_RE.fullmatch(tok):
            tokens.pop(idx)
            return "today", 0, config.max_limit, "今天"
        dur_match = _DURATION_TOKEN_RE.fullmatch(tok)
        if dur_match:
            amount = float(dur_match.group(1))
            unit = dur_match.group(2).lower()
            if unit in {"m", "min", "mins", "分钟", "分"}:
                sec = int(round(amount * 60))
                lbl = f"最近 {_fmt_num(amount)} 分钟"
            elif unit in {"h", "hr", "hrs", "hour", "hours", "小时", "时"}:
                sec = int(round(amount * 3600))
                lbl = f"最近 {_fmt_num(amount)} 小时"
            else:
                sec = int(round(amount * 86400))
                lbl = f"最近 {_fmt_num(amount)} 天"
            tokens.pop(idx)
            return "duration", max(60, min(sec, 30 * 86400)), config.max_limit, lbl
        cnt_match = _COUNT_TOKEN_RE.fullmatch(tok)
        if cnt_match:
            val = int(cnt_match.group(1))
            if 10 <= val <= 20000:
                bounded = max(10, min(val, config.max_limit))
                tokens.pop(idx)
                return "count", 0, bounded, f"最近 {bounded} 条"
    return None


def _build_evidence_transcript_lines(
    messages: list[ReportMessage],
    analytics: DeepReportAnalytics,
) -> list[str]:
    by_id = {msg.message_id: msg for msg in messages}
    local_dates = {
        dt.strftime("%Y-%m-%d")
        for msg in messages
        if (dt := to_cn_time(msg.sent_at)) is not None
    }
    include_date = len(local_dates) > 1

    if analytics.mode == "member" and analytics.target_id is not None and analytics.burst_windows:
        # 成员模式：优先完整保留所有高能多方上下文窗口 + 窗口外目标用户的所有发言，兼顾完整语境与噪音控制
        selected_ids: set[int] = set()
        for win in analytics.burst_windows:
            for msg in win.messages:
                selected_ids.add(msg.message_id)
        for msg in messages:
            if msg.sender_id == analytics.target_id:
                selected_ids.add(msg.message_id)
                if msg.reply_to_message_id and msg.reply_to_message_id in by_id:
                    selected_ids.add(msg.reply_to_message_id)
        chosen = [msg for msg in messages if msg.message_id in selected_ids]
        # 若全量本身就不大，保留完整上下文
        if len(messages) <= 600:
            chosen = messages
    else:
        chosen = messages

    lines: list[str] = []
    for item in chosen:
        dt = to_cn_time(item.sent_at)
        time_part = dt.strftime("%m-%d %H:%M" if include_date else "%H:%M") if dt else ""
        head = f"[{time_part} #{item.message_id}]" if time_part else f"[#{item.message_id}]"
        speaker = item.speaker_label
        if analytics.mode == "member" and analytics.target_id is not None and item.sender_id == analytics.target_id:
            speaker = f"★{speaker}"
        reply_part = ""
        if item.reply_to_message_id:
            ref = by_id.get(item.reply_to_message_id)
            if ref is not None:
                preview = truncate_text(ref.text.replace("\n", " "), 36)
                reply_part = f" (回复 #{ref.message_id} {ref.speaker_label}: {preview})"
            else:
                reply_part = f" (回复 #{item.reply_to_message_id})"
        body = truncate_text(item.text.replace("\n", " \\n "), _SINGLE_LINE_TEXT_LIMIT)
        lines.append(f"{head} {speaker}{reply_part}: {body}")
    return lines


def _split_lines_to_chunks(
    lines: list[str],
    max_chars: int,
    *,
    max_chunks: int = _MAX_MAP_CHUNKS,
) -> list[str]:
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for line in lines:
        line_len = len(line) + 1
        if cur and cur_len + line_len > max_chars:
            chunks.append("\n".join(cur))
            cur = [line]
            cur_len = line_len
        else:
            cur.append(line)
            cur_len += line_len
    if cur:
        chunks.append("\n".join(cur))
    if len(chunks) <= max_chunks:
        return chunks
    # 均匀覆盖首尾与中间时间段，避免超时与失控费用
    indices = sorted(
        {
            round(i * (len(chunks) - 1) / max(1, max_chunks - 1))
            for i in range(max_chunks)
        }
    )
    return [chunks[idx] for idx in indices]


def _adaptive_tone_instruction(analytics: DeepReportAnalytics, question: str) -> str:
    if analytics.forensic_recommended:
        return (
            "【已激活深度法庭复盘模式】\n"
            "检测到显著的观点争论、技术交锋或审视性提问，请拿出调查记者 + 领域专家的锐度：\n"
            "- 一句话定性必须直击核心矛盾，不和稀泥；\n"
            "- 行为归因 / 议题卡片写透前因后果与群友真实反馈；\n"
            "- 事实核查（fact_checks）须给出硬核红黑榜：明确标出翻车/混淆/场景错位（kind='err'/'warn'）与确实有功底/准确之处（kind='ok'）；\n"
            "- 争论复盘（debates）逐场拆解每场交锋，正反双栏并给出客观占理度（0-100）与原话证据链（尽量带真实 message_id）；\n"
            "- 五维雷达（radar_axes）必须按实际表现拉开 1.0~9.5 分梯度，禁止全员高分。"
        )
    return (
        "【客观有梗深度复盘模式】\n"
        "当前样本整体偏平和交流或话题讨论，请保持同样高信息密度与鲜明风格：\n"
        "- 一句话定性凝练精准、有辨识度；\n"
        "- 行为画像 / 核心议题卡片结合具体数据与真实金句；\n"
        "- 观点检验（fact_checks）提炼高价值干货/亮点观点（kind='ok'）与可商榷之处/反差槽点（kind='warn'/'err'）；\n"
        "- 关键名场面复盘（debates）还原最具代表性的多方讨论回合；\n"
        "- 五维雷达（radar_axes）结合数据客观拉开分差。"
    )


def _build_map_prompt(
    *,
    analytics: DeepReportAnalytics,
    chunk_text: str,
    chunk_index: int,
    chunk_total: int,
    question: str,
) -> str:
    target_line = (
        f"分析目标成员：★{analytics.target_label}"
        + (f" (@{analytics.target_username})" if analytics.target_username else "")
        if analytics.mode == "member"
        else f"分析模式：全群深度复盘（{analytics.chat_title}）"
    )
    q_line = f"\n用户聚焦问题：{question.strip()}" if question.strip() else ""
    return (
        f"这是全量记录的第 {chunk_index}/{chunk_total} 段（按时间正序，★ 标记为目标成员发言）。\n"
        f"{target_line}{q_line}\n\n"
        "请严格提取本段中的日期事件标签、核心行为/议题、特色词/误用词、可核查主张（保留 message_id）、"
        "争论/名场面回合（保留时间段、对手、正反要点与 evidence_ids）及群友反应。\n"
        f"严格 JSON 结构：{json.dumps(_MAP_JSON_SCHEMA, ensure_ascii=False)}\n\n"
        f"【本段多方群聊记录】\n{chunk_text}"
    )


def _build_direct_report_prompt(
    *,
    analytics: DeepReportAnalytics,
    analytics_block: str,
    transcript_text: str,
    question: str,
) -> str:
    q_block = f"\n【用户聚焦问题】\n{question.strip()}\n" if question.strip() else ""
    target_hint = (
        "记录中带 ★ 前缀的是目标成员发言，其余为同场群友的上下文与反馈。"
        if analytics.mode == "member"
        else "记录为全群完整多方讨论，请梳理核心话题、代表人物、观点交锋与干货结论。"
    )
    return (
        f"{analytics_block}\n{q_block}\n"
        f"{_adaptive_tone_instruction(analytics, question)}\n\n"
        f"说明：{target_hint}\n"
        "输出要求：behavior_cards 3–5 条、glossary 0–6 条、fact_checks 4–12 条（兼顾红黑两面）、"
        "debates 2–6 场、radar_axes 恰好 5 个维度（10分制）、summary_points 3 条。\n"
        f"严格 JSON 结构：{json.dumps(_FINAL_JSON_SCHEMA, ensure_ascii=False)}\n\n"
        f"【群聊记录原文】\n{transcript_text}"
    )


def _build_reduce_report_prompt(
    *,
    analytics: DeepReportAnalytics,
    analytics_block: str,
    chunk_cards: list[dict[str, Any]],
    question: str,
) -> str:
    q_block = f"\n【用户聚焦问题】\n{question.strip()}\n" if question.strip() else ""
    return (
        f"{analytics_block}\n{q_block}\n"
        f"{_adaptive_tone_instruction(analytics, question)}\n\n"
        f"以下为按时间顺序从 {len(chunk_cards)} 段多方聊天记录中提取的证据卡片，请去重合并跨段延续的事件，"
        "结合上方本地硬数据输出最终完整深度报告 JSON。\n"
        "输出要求：behavior_cards 3–5 条、glossary 0–6 条、fact_checks 4–12 条（兼顾红黑两面）、"
        "debates 2–6 场、radar_axes 恰好 5 个维度（10分制）、summary_points 3 条；保留真实 message_id。\n"
        f"严格 JSON 结构：{json.dumps(_FINAL_JSON_SCHEMA, ensure_ascii=False)}\n\n"
        f"【各段提取证据卡片】\n{json.dumps(chunk_cards, ensure_ascii=False, separators=(',', ':'))}"
    )


def _inspect_truncation(response: Any, protocol: str) -> tuple[bool, str]:
    if response is None:
        return False, ""
    if protocol == "messages":
        stop_reason = str(obj_get(response, "stop_reason", "") or "").lower()
        return stop_reason == "max_tokens", stop_reason
    if protocol == "chat_completions":
        choices = obj_get(response, "choices", []) or []
        finish_reason = str(obj_get(choices[0] if choices else {}, "finish_reason", "") or "").lower()
        return finish_reason in {"length", "max_tokens"}, finish_reason
    status = str(obj_get(response, "status", "") or "").lower()
    incomplete = obj_get(response, "incomplete_details", {}) or {}
    reason = str(obj_get(incomplete, "reason", "") or "").lower()
    return (status == "incomplete" or reason in {"max_output_tokens", "max_tokens"}), reason


def _should_retry_without_reasoning_param(exc: Exception) -> bool:
    if isinstance(exc, TypeError):
        return "reasoning" in str(exc).lower()
    status_code = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status_code == 400 or "400" in text:
        return any(
            marker in text
            for marker in ("reasoning", "effort", "unknown parameter", "unrecognized", "unsupported", "invalid_request")
        )
    return False


def parse_report_json(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("AI 未返回可解析的深度报告 JSON。")

    candidates: list[str] = []
    fenced = _FENCED_JSON_RE.findall(text)
    if fenced:
        candidates.extend(reversed(fenced))

    stripped = text
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start >= 0 and end > start:
        candidates.append(stripped[start : end + 1])

    if not candidates:
        raise ValueError("AI 未返回可解析的深度报告 JSON。")

    last_error: json.JSONDecodeError | None = None
    decoder = json.JSONDecoder()
    for cand in candidates:
        for variant in (cand, _TRAILING_COMMA_RE.sub(r"\1", cand)):
            try:
                parsed = json.loads(variant)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_error = exc
            try:
                parsed, _ = decoder.raw_decode(variant.lstrip())
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_error = exc

    msg = last_error.msg if last_error is not None else "未知语法错误"
    raise ValueError(f"AI 返回的深度报告 JSON 格式无效：{msg}")


def normalize_deep_report_data(
    *,
    raw: dict[str, Any],
    analytics: DeepReportAnalytics,
    by_msg_id: dict[int, ReportMessage],
    report_id: str,
    dossier_code: str,
    question: str,
    model: str,
    total_tokens: int,
    elapsed_seconds: float,
    generated_at: str,
) -> DeepReportData:
    is_member = analytics.mode == "member"
    forensic = bool(analytics.forensic_recommended)

    default_title = (
        f"{analytics.target_label} 群聊行为与观点深度分析报告"
        if is_member
        else f"{analytics.chat_title} 群聊深度复盘报告"
    )
    title = _clip_str(raw.get("title"), 64) or default_title
    default_sub = (
        f"基于 {analytics.scope_label} 全群 {analytics.total_messages:,} 条记录与 {analytics.target_count} 条目标发言，"
        "结合量化行为指纹与多方对话上下文交叉还原。"
        if is_member
        else f"基于 {analytics.scope_label} 全群 {analytics.total_messages:,} 条记录、{analytics.active_users} 位活跃成员，梳理话题脉络与核心交锋。"
    )
    subtitle = _clip_str(raw.get("subtitle"), 180) or default_sub
    verdict = _clip_str(raw.get("verdict"), 320) or "基于本次时间窗口内的完整多方聊天记录与客观统计生成的深度定性结论。"

    # 强制使用本地硬数据生成前 3 枚 KPI，杜绝数字幻觉
    kpi_cards = _build_grounded_kpis(raw, analytics)

    # 行为归因 / 议题卡片
    behavior_cards: list[BehaviorCard] = []
    for item in _as_list(raw.get("behavior_cards"))[:6]:
        if not isinstance(item, dict):
            continue
        c_title = _clip_str(item.get("title"), 60)
        c_detail = _clip_str(item.get("detail"), 360)
        if not c_title or not c_detail:
            continue
        q_label = _clip_str(item.get("quote_label"), 24) or "代表原话"
        q_text = _clip_str(item.get("quote_text"), 180)
        q_link = ""
        mid = _pos_int(item.get("quote_message_id"))
        if mid is not None and mid in by_msg_id:
            real_msg = by_msg_id[mid]
            q_link = real_msg.link
            if not q_text:
                q_text = truncate_text(real_msg.text, 140)
        behavior_cards.append(BehaviorCard(c_title, c_detail, q_label, q_text, q_link))
    if not behavior_cards:
        behavior_cards.append(
            BehaviorCard(
                "群聊节奏与核心切片",
                f"在 {analytics.time_span} 内共记录 {analytics.total_messages:,} 条消息，活跃成员 {analytics.active_users} 人。",
            )
        )

    # 词典
    glossary: list[GlossaryEntry] = []
    for item in _as_list(raw.get("glossary"))[:10]:
        if not isinstance(item, dict):
            continue
        raw_t = _clip_str(item.get("raw"), 36)
        std_t = _clip_str(item.get("std"), 56)
        note_t = _clip_str(item.get("note"), 140)
        if raw_t:
            glossary.append(GlossaryEntry(raw_t, std_t, note_t))

    # 事实核查 / 观点红黑榜
    fact_checks: list[FactCheckItem] = []
    for item in _as_list(raw.get("fact_checks"))[:14]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "info").strip().lower()
        if kind not in {"err", "warn", "ok", "info"}:
            kind = "info"
        badge = _clip_str(item.get("badge"), 24) or {
            "err": "✕ 明显偏差",
            "warn": "△ 存疑/争议",
            "ok": "✓ 准确/亮点",
            "info": "• 观察点",
        }[kind]
        domain = _clip_str(item.get("domain"), 28) or "综合讨论"
        claim = _clip_str(item.get("claim"), 180)
        verdict_txt = _clip_str(item.get("verdict"), 340)
        if claim and verdict_txt:
            fact_checks.append(FactCheckItem(kind, badge, domain, claim, verdict_txt))

    # 争论 / 名场面手风琴卡片（优先回填本地真实原话与链接）
    debates: list[DebateCase] = []
    for idx, item in enumerate(_as_list(raw.get("debates"))[:8], start=1):
        if not isinstance(item, dict):
            continue
        d_title = _clip_str(item.get("title"), 80)
        if not d_title:
            continue
        score = _clamped_int(item.get("score"), 50, 0, 100)
        score_label = _clip_str(item.get("score_label"), 36) or f"评估 {score}%"
        pro_points = [_clip_str(p, 240) for p in _as_list(item.get("pro_points"))[:4] if _clip_str(p, 240)]
        con_points = [_clip_str(p, 240) for p in _as_list(item.get("con_points"))[:4] if _clip_str(p, 240)]

        evidence_quotes: list[EvidenceQuote] = []
        seen_eids: set[int] = set()
        for raw_eid in _as_list(item.get("evidence_ids"))[:5]:
            eid = _pos_int(raw_eid)
            if eid is not None and eid in by_msg_id and eid not in seen_eids:
                real = by_msg_id[eid]
                evidence_quotes.append(
                    EvidenceQuote(
                        text=truncate_text(real.text.replace("\n", " "), 90),
                        speaker=real.speaker_label,
                        link=real.link,
                    )
                )
                seen_eids.add(eid)
        if not evidence_quotes:
            for fb in _as_list(item.get("evidence_fallback"))[:3]:
                cleaned = _clip_str(fb, 100)
                if cleaned:
                    evidence_quotes.append(EvidenceQuote(text=cleaned))

        debates.append(
            DebateCase(
                case_no=f"CASE {idx:02d}",
                time_range=_clip_str(item.get("time_range"), 42),
                opponents=_clip_str(item.get("opponents"), 64),
                title=d_title,
                score=score,
                score_label=score_label,
                pro_title=_clip_str(item.get("pro_title"), 28) or ("局部可取之处" if forensic else "核心支撑点"),
                pro_points=pro_points,
                con_title=_clip_str(item.get("con_title"), 28) or ("核心问题 / 争议焦点" if forensic else "反方视角 / 讨论分歧"),
                con_points=con_points,
                evidence_quotes=evidence_quotes,
            )
        )

    # 五维雷达图（严格约束 0.5..10.0）
    radar_axes: list[RadarAxis] = []
    for item in _as_list(raw.get("radar_axes"))[:6]:
        if not isinstance(item, dict):
            continue
        lbl = _clip_str(item.get("label"), 16)
        try:
            sc = round(max(0.5, min(10.0, float(item.get("score")))), 1)
        except (TypeError, ValueError):
            continue
        if lbl:
            radar_axes.append(RadarAxis(lbl, sc))
    if len(radar_axes) < 3:
        radar_axes = _fallback_radar_axes(analytics)

    # 总结陈词
    summary_points: list[SummaryPoint] = []
    for item in _as_list(raw.get("summary_points"))[:5]:
        if not isinstance(item, dict):
            continue
        st = _clip_str(item.get("title"), 64)
        sd = _clip_str(item.get("detail"), 340)
        if st and sd:
            summary_points.append(SummaryPoint(st, sd))
    if not summary_points:
        summary_points.append(SummaryPoint("综合判断", verdict))

    raw_tags = raw.get("timeline_tags") if isinstance(raw.get("timeline_tags"), dict) else {}
    timeline_tags = {str(k).strip(): _clip_str(v, 14) for k, v in raw_tags.items() if str(k).strip() and _clip_str(v, 14)}

    brand_target = (
        f"@{analytics.target_username}" if analytics.target_username else analytics.target_label
    ) if is_member else analytics.chat_title
    brand_label = f"{'FORENSIC DOSSIER' if forensic else 'CHAT INTELLIGENCE'} · {truncate_text(brand_target, 22)}"

    data = DeepReportData(
        report_id=report_id,
        dossier_code=dossier_code,
        mode=analytics.mode,
        forensic_mode=forensic,
        brand_label=brand_label,
        title=title,
        subtitle=subtitle,
        verdict_label="EXECUTIVE VERDICT · 一句话定性",
        verdict=verdict,
        question=question,
        kpi_cards=kpi_cards,
        section1_title="量化行为画像与节奏曲线" if is_member else "群聊量化脉搏与活跃分布",
        section1_desc="全部统计由本地数据库精确计算，拒绝拍脑袋估数",
        chart_left_title=(
            f"全群 Top {len(analytics.top_members_by_reply_rate)} 活跃成员「引用回复率」对比"
            if is_member
            else f"全群 Top {len(analytics.top_members_by_count)} 活跃发言排行"
        ),
        chart_left_sub=(
            "高速多线群聊中是否使用“回复引用”，直接决定信息承接清晰度"
            if is_member
            else "按统计周期内的有效文本发言量排序"
        ),
        chart_left_note=_clip_str(raw.get("chart_left_note"), 220),
        chart_right_title=(
            f"{analytics.target_label} 发言节奏与舆论演进"
            if is_member
            else "全群发言节奏与主线事件演进"
        ),
        chart_right_sub="柱顶为有效文本条数，红色高亮峰值时段",
        chart_right_note=_clip_str(raw.get("chart_right_note"), 220),
        timeline_tags=timeline_tags,
        timeline_callout=_clip_str(raw.get("timeline_callout"), 36),
        section2_title=_clip_str(raw.get("section2_title"), 48)
        or ("核心行为特征与社交归因" if is_member else "核心议题脉络与干货提炼"),
        section2_desc=_clip_str(raw.get("section2_desc"), 72)
        or ("结合多方上下文与群友反馈的深层拆解" if is_member else "跳过日常灌水，直击讨论主线"),
        behavior_cards=behavior_cards,
        glossary_title=_clip_str(raw.get("glossary_title"), 56) or "附：高频专属词与群聊词典",
        glossary_sub=_clip_str(raw.get("glossary_sub"), 84) or "提炼自真实样本的自造词、高频术语与热梗",
        glossary=glossary,
        section3_title=_clip_str(raw.get("section3_title"), 52)
        or ("专业知识硬核事实核查（红黑榜）" if forensic else "核心观点与干货检验榜"),
        section3_desc=_clip_str(raw.get("section3_desc"), 72) or "支持按标签快速筛选核查条目",
        fact_filter_err_label=_clip_str(raw.get("fact_filter_err_label"), 24)
        or ("明显错误 / 争议" if forensic else "争议 / 可商榷"),
        fact_filter_ok_label=_clip_str(raw.get("fact_filter_ok_label"), 24)
        or ("确实有功底 / 准确" if forensic else "硬核干货 / 亮点"),
        fact_checks=fact_checks,
        section4_title=_clip_str(raw.get("section4_title"), 52)
        or ("核心争论逐场“法庭复盘”" if forensic else "高能讨论与名场面复盘"),
        section4_desc=_clip_str(raw.get("section4_desc"), 72) or "点击卡片可展开/收起详细正反拆解与原话证据链",
        debates=debates,
        section5_title="五维能力雷达与最终结论" if is_member else "群聊生态五维图与总结陈词",
        section5_desc="脱离情绪，客观还原真实画像",
        radar_title=_clip_str(raw.get("radar_title"), 40) or "综合评估五维图（10 分制）",
        radar_sub=_clip_str(raw.get("radar_sub"), 64) or "各维度按样本表现独立评分",
        radar_axes=radar_axes,
        closing_title=_clip_str(raw.get("closing_title"), 56) or "总结陈词",
        closing_sub=_clip_str(raw.get("closing_sub"), 72) or "核心洞察与最终定性",
        summary_points=summary_points,
        model=model,
        total_tokens=total_tokens,
        elapsed_seconds=elapsed_seconds,
        generated_at=generated_at,
    )
    _ensure_report_safe(data)
    return data


def _build_grounded_kpis(raw: dict[str, Any], analytics: DeepReportAnalytics) -> list[KpiMetric]:
    raw_kpi4 = raw.get("kpi4") if isinstance(raw.get("kpi4"), dict) else {}
    debates_cnt = len(_as_list(raw.get("debates")))
    facts_cnt = len(_as_list(raw.get("fact_checks")))

    if analytics.mode == "member":
        rank_txt = f"活跃度排第 {analytics.target_rank}" if analytics.target_rank else "活跃成员"
        peak_txt = (
            f"，{analytics.target_peak_bucket_label} 峰值 {analytics.target_peak_bucket_count} 条"
            if analytics.target_peak_bucket_label
            else ""
        )
        reply_tone = "danger" if analytics.target_reply_ratio < 0.08 else ("warn" if analytics.target_reply_ratio < 0.18 else "ok")
        reply_rank_txt = (
            f"全群 Top {analytics.target_reply_peer_total} 活跃成员排第 {analytics.target_reply_rank}"
            if analytics.target_reply_rank
            else f"全群平均 {analytics.group_reply_ratio * 100:.1f}%"
        )
        frag_tone = "warn" if analytics.target_short_ratio >= 0.45 else "info"
        kpi4 = KpiMetric(
            label=_clip_str(raw_kpi4.get("label"), 22) or ("核心争论复盘" if analytics.forensic_recommended else "关键互动回合"),
            value=_clip_str(raw_kpi4.get("value"), 12) or str(debates_cnt or facts_cnt or len(analytics.burst_windows)),
            unit=_clip_str(raw_kpi4.get("unit"), 12) or ("场" if debates_cnt else "条"),
            sub=_clip_str(raw_kpi4.get("sub"), 48) or f"共提炼 {facts_cnt} 项核查与 {debates_cnt} 场焦点复盘",
            tone=_clip_str(raw_kpi4.get("tone"), 12) or ("danger" if analytics.forensic_recommended else "info"),
        )
        return [
            KpiMetric(
                label="目标用户发言量",
                value=f"{analytics.target_count:,}",
                unit=f"/ {analytics.total_messages:,}",
                sub=f"占全群 {analytics.target_share_pct:.1f}%（{rank_txt}）{peak_txt}",
                tone="info",
            ),
            KpiMetric(
                label="引用回复使用率",
                value=f"{analytics.target_reply_ratio * 100:.1f}%",
                sub=f"共 {analytics.target_reply_count} 次回复引用，{reply_rank_txt}",
                tone=reply_tone,
            ),
            KpiMetric(
                label="发言碎片化程度",
                value=f"{analytics.target_avg_length:.1f} 字",
                sub=f"{analytics.target_short_ratio * 100:.1f}%（{analytics.target_short_count} 条）≤12 字"
                + (f"，{analytics.target_qmark_count} 次起手「？」" if analytics.target_qmark_count else ""),
                tone=frag_tone,
            ),
            kpi4,
        ]

    top1 = analytics.top_members_by_count[0] if analytics.top_members_by_count else None
    top1_sub = f"头号话痨 {top1.label}（{top1.count} 条，{top1.share_pct:.1f}%）" if top1 else "多人均衡发言"
    kpi4 = KpiMetric(
        label=_clip_str(raw_kpi4.get("label"), 22) or "核心交锋 / 议题",
        value=_clip_str(raw_kpi4.get("value"), 12) or str(debates_cnt or len(analytics.burst_windows)),
        unit=_clip_str(raw_kpi4.get("unit"), 12) or "场",
        sub=_clip_str(raw_kpi4.get("sub"), 48) or f"含 {facts_cnt} 条观点核查与 {len(analytics.burst_windows)} 个高能窗口",
        tone=_clip_str(raw_kpi4.get("tone"), 12) or ("warn" if analytics.conflict_signal else "ok"),
    )
    return [
        KpiMetric(
            label="统计有效消息量",
            value=f"{analytics.total_messages:,}",
            unit="条",
            sub=f"{analytics.active_users} 位活跃成员参与，均长 {analytics.group_avg_length} 字",
            tone="info",
        ),
        KpiMetric(
            label="峰值活跃时段",
            value=f"{analytics.peak_bucket_count:,}",
            unit="条",
            sub=f"峰值 {analytics.peak_bucket_label or '—'}，每{'日' if analytics.bucket_unit == 'day' else '时段'}均 {analytics.avg_per_bucket:.0f} 条",
            tone="warn",
        ),
        KpiMetric(
            label="全群引用回复率",
            value=f"{analytics.group_reply_ratio * 100:.1f}%",
            sub=top1_sub,
            tone="ok" if analytics.group_reply_ratio >= 0.2 else "info",
        ),
        kpi4,
    ]


def _fallback_radar_axes(analytics: DeepReportAnalytics) -> list[RadarAxis]:
    if analytics.mode == "member":
        comm_score = round(min(9.5, max(1.5, analytics.target_reply_ratio * 18.0 + 1.5)), 1)
        depth_score = round(min(9.0, max(2.0, analytics.target_avg_length / 5.0)), 1)
        return [
            RadarAxis("活跃参与度", round(min(9.5, max(2.0, analytics.target_share_pct * 1.2 + 2.5)), 1)),
            RadarAxis("表达完整度", depth_score),
            RadarAxis("互动清晰度", comm_score),
            RadarAxis("议题贡献度", 5.0),
            RadarAxis("群体融洽度", 4.0 if analytics.forensic_recommended else 6.5),
        ]
    return [
        RadarAxis("活跃密度", round(min(9.5, max(2.5, analytics.total_messages / 400.0 + 3.0)), 1)),
        RadarAxis("互动粘性", round(min(9.5, max(2.0, analytics.group_reply_ratio * 22.0 + 2.0)), 1)),
        RadarAxis("专业含金量", 7.2 if analytics.technical_signal else 5.5),
        RadarAxis("争议烈度", 7.5 if analytics.conflict_signal else 3.5),
        RadarAxis("信息密度", round(min(9.0, max(2.5, analytics.group_avg_length / 4.5)), 1)),
    ]


def _ensure_report_safe(data: DeepReportData) -> None:
    chunks = [data.title, data.subtitle, data.verdict]
    for card in data.behavior_cards:
        chunks.extend((card.title, card.detail))
    for item in data.fact_checks:
        chunks.extend((item.claim, item.verdict))
    for pt in data.summary_points:
        chunks.extend((pt.title, pt.detail))
    combined = "\n".join(chunks)
    if any(pat.search(combined) for pat in _SENSITIVE_OUTPUT_PATTERNS):
        raise ValueError("深度报告包含不适合生成的隐私/医疗诊断内容，已中止输出。")


def build_report_filename(data: DeepReportData, analytics: DeepReportAnalytics) -> str:
    date_tag = time.strftime("%Y%m%d", time.localtime())
    if analytics.mode == "member":
        raw_prefix = analytics.target_username or analytics.target_label or "member"
        suffix = "群聊深度分析报告"
    else:
        raw_prefix = analytics.chat_title or "group"
        suffix = "群聊深度复盘报告"
    safe_prefix = _SAFE_FILENAME_RE.sub("_", raw_prefix).strip("._")[:28] or "report"
    return f"{safe_prefix}_{suffix}_{date_tag}.html"


def build_telegram_caption(
    data: DeepReportData,
    analytics: DeepReportAnalytics,
    *,
    preview_url: str = "",
) -> str:
    lines = [
        f"<b>📊 {html.escape(truncate_text(data.title, 72))}</b>",
        f"<code>{html.escape(data.dossier_code)}</code> ｜ <i>{html.escape(truncate_text(analytics.chat_title, 28))} · {html.escape(analytics.time_span)}</i>",
        f"<blockquote>{html.escape(truncate_text(data.verdict, 280))}</blockquote>",
    ]
    if analytics.mode == "member":
        lines.append(
            f"📌 样本 <b>{analytics.target_count}</b> / {analytics.total_messages:,} 条（{analytics.target_share_pct:.1f}%）"
            f" · 引用率 <b>{analytics.target_reply_ratio * 100:.1f}%</b> · 均长 {analytics.target_avg_length} 字"
            f" · 核查 {len(data.fact_checks)} 项 · 复盘 {len(data.debates)} 场"
        )
    else:
        lines.append(
            f"📌 样本 <b>{analytics.total_messages:,}</b> 条（{analytics.active_users} 人参与）"
            f" · 核查 {len(data.fact_checks)} 项 · 复盘 {len(data.debates)} 场"
        )
    if preview_url:
        lines.append(f'🌐 <a href="{html.escape(preview_url, quote=True)}">在管理后台在线打开（推荐手机端）</a>')
    else:
        lines.append("💡 下载附件即可离线打开完整交互式 HTML 报告（支持暗夜切换/筛选/折叠）。")
    meta_bits = []
    if data.model:
        meta_bits.append(f"模型 {data.model}")
    if data.total_tokens:
        meta_bits.append(f"{data.total_tokens:,} tokens")
    if data.elapsed_seconds > 0:
        meta_bits.append(f"{data.elapsed_seconds:.1f}s")
    if meta_bits:
        lines.append(f"<i>{' · '.join(html.escape(b) for b in meta_bits)}</i>")
    return "\n".join(lines)


def format_report_progress(stage: str, detail: str = "", chat_title: str = "") -> str:
    lines = ["<b>📊 深度报告引擎</b>"]
    if chat_title:
        lines.append(f"<i>群聊：{html.escape(chat_title)}</i>")
    lines.append(html.escape(stage))
    if detail:
        lines.append(f"<i>{html.escape(detail)}</i>")
    return "\n".join(lines)


def _compute_since_ts(scope_kind: str, duration_seconds: int) -> float | None:
    if scope_kind == "duration" and duration_seconds > 0:
        return time.time() - duration_seconds
    if scope_kind == "today":
        now_local = datetime.now().astimezone()
        return now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return None


def _report_message_from_stored(
    row: StoredChatMessage,
    profiles: dict[int, tuple[str, str]],
    chat_id: int,
    chat_username: str,
) -> ReportMessage:
    username, display_name = profiles.get(row.sender_id, ("", "")) if row.sender_id is not None else ("", "")
    return ReportMessage(
        message_id=row.message_id,
        sender_id=row.sender_id,
        sender_name=display_name,
        sender_username=username,
        sent_at=row.sent_at,
        text=row.text.strip(),
        reply_to_message_id=row.reply_to_message_id,
        is_outgoing=row.is_outgoing,
        link=build_message_link(chat_id, row.message_id, chat_username),
    )


async def _fetch_live_report_messages(
    client: Any,
    chat_id: int,
    *,
    chat_username: str,
    cmd_message_id: int | None,
    since_ts: float | None,
    limit: int,
    config: DeepReportConfig,
) -> list[ReportMessage]:
    kwargs: dict[str, Any] = {"limit": limit}
    if cmd_message_id is not None:
        kwargs["max_id"] = cmd_message_id
    collected: list[ReportMessage] = []
    try:
        async for raw in client.iter_messages(chat_id, **kwargs):
            msg_id = getattr(raw, "id", None)
            if msg_id is None:
                continue
            text = message_text(raw).strip()
            if not text:
                continue
            sent_at = getattr(raw, "date", None)
            if isinstance(sent_at, datetime) and sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=timezone.utc)
            if since_ts is not None and isinstance(sent_at, datetime) and sent_at.timestamp() < since_ts:
                break
            if _should_skip_report_message(int(msg_id), text, cmd_message_id, config):
                continue
            sender = getattr(raw, "sender", None)
            username, display_name = _entity_name_parts(sender)
            reply_to = getattr(raw, "reply_to_msg_id", None)
            if reply_to is None:
                reply_to = getattr(getattr(raw, "reply_to", None), "reply_to_msg_id", None)
            collected.append(
                ReportMessage(
                    message_id=int(msg_id),
                    sender_id=getattr(raw, "sender_id", None),
                    sender_name=display_name,
                    sender_username=username,
                    sent_at=sent_at if isinstance(sent_at, datetime) else None,
                    text=text,
                    reply_to_message_id=int(reply_to) if reply_to is not None else None,
                    is_outgoing=bool(getattr(raw, "out", False)),
                    link=build_message_link(chat_id, int(msg_id), chat_username),
                )
            )
    except Exception:
        logger.exception("Deep report live Telegram history fetch failed: chat_id=%s", chat_id)
    collected.reverse()
    return collected


def _merge_report_messages(
    archived: list[ReportMessage],
    live: list[ReportMessage],
    *,
    limit: int,
) -> list[ReportMessage]:
    merged: dict[int, ReportMessage] = {item.message_id: item for item in archived}
    for item in live:
        existing = merged.get(item.message_id)
        if existing is None:
            merged[item.message_id] = item
        else:
            merged[item.message_id] = ReportMessage(
                message_id=item.message_id,
                sender_id=item.sender_id if item.sender_id is not None else existing.sender_id,
                sender_name=item.sender_name or existing.sender_name,
                sender_username=item.sender_username or existing.sender_username,
                sent_at=item.sent_at or existing.sent_at,
                text=item.text or existing.text,
                reply_to_message_id=(
                    item.reply_to_message_id
                    if item.reply_to_message_id is not None
                    else existing.reply_to_message_id
                ),
                is_outgoing=item.is_outgoing or existing.is_outgoing,
                link=item.link or existing.link,
            )
    ordered = sorted(merged.values(), key=lambda row: row.message_id)
    return ordered[-limit:] if len(ordered) > limit else ordered


def _should_skip_report_message(
    message_id: int,
    text: str,
    cmd_message_id: int | None,
    config: DeepReportConfig,
) -> bool:
    if cmd_message_id is not None and message_id == cmd_message_id:
        return True
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if _match_prefix(cleaned, config.command_prefixes) is not None:
        return True
    return False


def _entity_name_parts(entity: Any) -> tuple[str, str]:
    if entity is None:
        return "", ""
    username = str(getattr(entity, "username", "") or "").strip().lstrip("@")
    first = str(getattr(entity, "first_name", "") or "").strip()
    last = str(getattr(entity, "last_name", "") or "").strip()
    title = str(getattr(entity, "title", "") or "").strip()
    display_name = " ".join(part for part in (first, last) if part).strip() or title
    return username, display_name


def _is_group_chat_id(chat_id: Any) -> bool:
    if isinstance(chat_id, bool) or chat_id is None:
        return False
    try:
        return int(chat_id) < 0
    except (TypeError, ValueError):
        return False


def _fmt_num(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:g}"


def _clip_str(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _pos_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = int(value)
        return num if num > 0 else None
    except (TypeError, ValueError):
        return None


def _clamped_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(num, high))
