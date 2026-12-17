from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from .user_profile_analytics import (
    TZ_CN,
    classify_message_noise,
    extract_catchphrases,
    extract_distinctive_terms,
)

_QUESTION_START_OR_ONLY_RE = re.compile(r"^\s*[?？]+(?:\s|$|[?？!！。，,.])")
_QUESTION_ANY_RE = re.compile(r"[?？]|(?:吗|么|呢|咋样|怎么弄|怎么办|靠谱吗|好用吗|求问|请问|有人用过|有没有)[!！。.~～]*$")
_CLASH_RE = re.compile(
    r"不审题|答非所问|花里胡哨|垃圾|胡扯|瞎说|搞笑|双标|扯淡|懂不懂|重学|重新学|谁跟你说|"
    r"凭什么|笑死|乐子|绷不住|典中典|指点江山|训话|抬杠|杠精|说反了|搞错了|张冠李戴|"
    r"根本不是|完全错|别误导|不懂装懂|自相矛盾|翻车|打脸|急了|破防|没看懂|逻辑",
    re.IGNORECASE,
)
_TECH_TERM_RE = re.compile(
    r"\b(?:dns|bgp|ros|routeros|ebpf|xdp|dpi|tun|tproxy|dpdk|linux|kernel|docker|nginx|"
    r"tcp|udp|http|https|ipv4|ipv6|wireguard|wg|proxy|socks|vpn|ddos|ddns|nat|pbr|mangle|"
    r"api|llm|agent|mcp|prompt|token|harness|python|rust|go|golang|js|ts|sql|sqlite|redis|"
    r"pve|nas|gpu|cpu|ram|ssd|nvme|openwrt|mihomo|sing-box|clash|mosdns|knot|adguard)\b",
    re.IGNORECASE,
)
_CRITICAL_QUESTION_RE = re.compile(
    r"不受待见|讨厌|反感|嫌弃|占理|谁对|谁错|对错|翻车|含金量|水平|懂不懂|真懂|装懂|"
    r"争论|吵架|对线|复盘|审视|核查|打假|双标|槽点|毛病|问题在哪|评评理|公正|客观评价",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ReportMessage:
    message_id: int
    sender_id: int | None
    sender_name: str
    sender_username: str
    sent_at: datetime | None
    text: str
    reply_to_message_id: int | None = None
    is_outgoing: bool = False
    link: str = ""
    chat_id: int | None = None

    @property
    def speaker_label(self) -> str:
        if self.sender_name:
            return self.sender_name
        if self.sender_username:
            return f"@{self.sender_username}"
        if self.is_outgoing:
            return "我"
        if self.sender_id is not None:
            return f"用户{self.sender_id}"
        return "未知成员"

    @property
    def speaker_full_label(self) -> str:
        if self.sender_name and self.sender_username:
            return f"{self.sender_name}(@{self.sender_username})"
        return self.speaker_label


@dataclass(frozen=True)
class MemberMetricRow:
    sender_id: int | None
    label: str
    username: str
    count: int
    share_pct: float
    reply_count: int
    reply_ratio: float
    avg_length: float
    short_ratio: float
    question_ratio: float
    is_target: bool = False


@dataclass(frozen=True)
class TimelineBucket:
    key: str
    label: str
    total_count: int
    target_count: int
    target_share_pct: float
    is_partial: bool = False


@dataclass(frozen=True)
class BurstWindow:
    index: int
    start_idx: int
    end_idx: int
    start_time: str
    end_time: str
    time_span: str
    messages: list[ReportMessage]
    target_count: int
    mention_count: int
    reply_density: float
    clash_hits: int
    participants: list[str]
    score: float


@dataclass(frozen=True)
class DeepReportAnalytics:
    mode: str  # "member" | "group"
    chat_id: int
    chat_title: str
    chat_username: str
    scope_label: str
    time_span: str
    total_messages: int
    clean_messages: int
    active_users: int
    group_reply_ratio: float
    group_avg_length: float
    avg_per_bucket: float
    bucket_unit: str  # "day" | "slot"
    peak_bucket_label: str
    peak_bucket_count: int
    target_id: int | None = None
    target_label: str = ""
    target_username: str = ""
    target_count: int = 0
    target_share_pct: float = 0.0
    target_rank: int | None = None
    target_reply_count: int = 0
    target_reply_ratio: float = 0.0
    target_reply_rank: int | None = None
    target_reply_peer_total: int = 0
    target_avg_length: float = 0.0
    target_median_length: float = 0.0
    target_short_count: int = 0
    target_short_ratio: float = 0.0
    target_qmark_count: int = 0
    target_peak_bucket_label: str = ""
    target_peak_bucket_count: int = 0
    top_members_by_count: list[MemberMetricRow] = field(default_factory=list)
    top_members_by_reply_rate: list[MemberMetricRow] = field(default_factory=list)
    timeline_buckets: list[TimelineBucket] = field(default_factory=list)
    distinctive_terms: list[str] = field(default_factory=list)
    catchphrases: list[str] = field(default_factory=list)
    top_interlocutors: list[tuple[str, int]] = field(default_factory=list)
    burst_windows: list[BurstWindow] = field(default_factory=list)
    clash_message_count: int = 0
    tech_message_count: int = 0
    conflict_signal: bool = False
    technical_signal: bool = False
    forensic_recommended: bool = False
    # 预留视觉识图扩展位（本版纯文本分析恒为空）
    vision_candidate_ids: list[int] = field(default_factory=list)


def to_cn_time(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).astimezone(TZ_CN)
    return dt.astimezone(TZ_CN)


def _median(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def format_report_time_span(messages: Sequence[ReportMessage]) -> str:
    dated = [to_cn_time(item.sent_at) for item in messages]
    valid = [dt for dt in dated if dt is not None]
    if not valid:
        return "时间未知"
    start = min(valid)
    end = max(valid)
    if start.date() == end.date():
        return f"{start.strftime('%Y-%m-%d %H:%M')} — {end.strftime('%H:%M')}"
    return f"{start.strftime('%Y-%m-%d %H:%M')} — {end.strftime('%Y-%m-%d %H:%M')}"


def is_critical_question(question: str) -> bool:
    return bool(_CRITICAL_QUESTION_RE.search(question or ""))


def compute_deep_report_analytics(
    messages: Sequence[ReportMessage],
    *,
    mode: str,
    chat_id: int,
    chat_title: str,
    chat_username: str = "",
    scope_label: str = "",
    target_id: int | None = None,
    target_label: str = "",
    target_username: str = "",
    question: str = "",
) -> DeepReportAnalytics:
    """Compute objective quantitative metrics and multi-party event windows (0 LLM tokens)."""
    total_messages = len(messages)
    time_span = format_report_time_span(messages)

    per_sender: dict[int | None, list[ReportMessage]] = defaultdict(list)
    sender_names: dict[int, str] = {}
    sender_usernames: dict[int, str] = {}
    clean_texts: list[str] = []
    group_reply_count = 0
    clash_count = 0
    tech_count = 0
    by_msg_id: dict[int, ReportMessage] = {}

    for msg in messages:
        by_msg_id[msg.message_id] = msg
        if msg.reply_to_message_id is not None:
            group_reply_count += 1
        if msg.sender_id is not None:
            per_sender[msg.sender_id].append(msg)
            if msg.sender_name and not sender_names.get(msg.sender_id):
                sender_names[msg.sender_id] = msg.sender_name
            if msg.sender_username and not sender_usernames.get(msg.sender_id):
                sender_usernames[msg.sender_id] = msg.sender_username
        text = msg.text.strip()
        if text:
            if classify_message_noise(text) == "":
                clean_texts.append(text)
            if _CLASH_RE.search(text):
                clash_count += 1
            if _TECH_TERM_RE.search(text):
                tech_count += 1

    all_lengths = [len(msg.text.strip()) for msg in messages if msg.text.strip()]
    group_avg_length = round(sum(all_lengths) / len(all_lengths), 1) if all_lengths else 0.0
    group_reply_ratio = group_reply_count / total_messages if total_messages else 0.0

    # 汇总所有活跃成员指标
    member_rows: list[MemberMetricRow] = []
    for sid, sender_msgs in per_sender.items():
        if sid is None:
            continue
        count = len(sender_msgs)
        rep_cnt = sum(1 for item in sender_msgs if item.reply_to_message_id is not None)
        texts = [item.text.strip() for item in sender_msgs if item.text.strip()]
        avg_len = round(sum(len(t) for t in texts) / len(texts), 1) if texts else 0.0
        short_ratio = sum(1 for t in texts if len(t) <= 12) / len(texts) if texts else 0.0
        q_ratio = sum(1 for t in texts if _QUESTION_ANY_RE.search(t)) / len(texts) if texts else 0.0
        uname = sender_usernames.get(sid, "")
        dname = sender_names.get(sid, "")
        label = dname or (f"@{uname}" if uname else f"用户{sid}")
        if target_id is not None and sid == target_id and target_label and not dname:
            label = target_label
        member_rows.append(
            MemberMetricRow(
                sender_id=sid,
                label=label,
                username=uname,
                count=count,
                share_pct=round(count / max(total_messages, 1) * 100.0, 1),
                reply_count=rep_cnt,
                reply_ratio=rep_cnt / count if count else 0.0,
                avg_length=avg_len,
                short_ratio=short_ratio,
                question_ratio=q_ratio,
                is_target=(target_id is not None and sid == target_id),
            )
        )

    member_rows.sort(key=lambda row: (-row.count, -row.reply_ratio, row.label))
    active_users = len(member_rows)
    top_by_count = member_rows[:12]

    # Top 12 活跃成员引用回复率对比（member 模式始终确保目标在榜内）
    reply_compare_pool = list(top_by_count)
    target_row: MemberMetricRow | None = next((row for row in member_rows if row.is_target), None)
    if mode == "member" and target_row is not None and all(row.sender_id != target_id for row in reply_compare_pool):
        if len(reply_compare_pool) >= 12:
            reply_compare_pool = [*reply_compare_pool[:11], target_row]
        else:
            reply_compare_pool.append(target_row)
    top_by_reply = sorted(reply_compare_pool, key=lambda row: (-row.reply_ratio, -row.count, row.label))

    # 目标用户专属指标
    resolved_target_label = target_label
    resolved_target_username = target_username.lstrip("@")
    target_msgs = per_sender.get(target_id, []) if target_id is not None else []
    if target_id is not None:
        if not resolved_target_username:
            resolved_target_username = sender_usernames.get(target_id, "")
        if not resolved_target_label:
            resolved_target_label = (
                sender_names.get(target_id)
                or (f"@{resolved_target_username}" if resolved_target_username else f"用户{target_id}")
            )

    target_count = len(target_msgs)
    target_share_pct = round(target_count / max(total_messages, 1) * 100.0, 1) if target_count else 0.0
    target_rank = next((idx for idx, row in enumerate(member_rows, start=1) if row.is_target), None)
    target_reply_count = sum(1 for item in target_msgs if item.reply_to_message_id is not None)
    target_reply_ratio = target_reply_count / target_count if target_count else 0.0
    target_reply_rank = next((idx for idx, row in enumerate(top_by_reply, start=1) if row.is_target), None)
    target_reply_peer_total = len(top_by_reply)

    target_texts = [item.text.strip() for item in target_msgs if item.text.strip()]
    target_lengths = [len(t) for t in target_texts]
    target_avg_length = round(sum(target_lengths) / len(target_lengths), 1) if target_lengths else 0.0
    target_median_length = round(_median([float(x) for x in target_lengths]), 1) if target_lengths else 0.0
    target_short_count = sum(1 for x in target_lengths if x <= 12)
    target_short_ratio = target_short_count / len(target_lengths) if target_lengths else 0.0
    target_qmark_count = sum(1 for t in target_texts if _QUESTION_START_OR_ONLY_RE.search(t))

    # 时间线分桶（多日按天，单日按时段槽）
    timeline_buckets, bucket_unit = _build_timeline_buckets(messages, target_id=target_id)
    avg_per_bucket = (
        round(sum(b.total_count for b in timeline_buckets) / len(timeline_buckets), 1)
        if timeline_buckets
        else 0.0
    )
    peak_bucket = max(timeline_buckets, key=lambda b: b.total_count) if timeline_buckets else None
    peak_bucket_label = peak_bucket.label if peak_bucket else ""
    peak_bucket_count = peak_bucket.total_count if peak_bucket else 0

    target_peak_bucket = (
        max(timeline_buckets, key=lambda b: b.target_count)
        if (timeline_buckets and mode == "member" and target_count > 0)
        else None
    )
    target_peak_bucket_label = target_peak_bucket.label if target_peak_bucket else ""
    target_peak_bucket_count = target_peak_bucket.target_count if target_peak_bucket else 0

    # 专属词与口头禅
    if mode == "member" and target_id is not None:
        user_clean_texts = [t for t in target_texts if classify_message_noise(t) == ""]
        bg_clean_texts = [
            msg.text.strip()
            for msg in messages
            if msg.sender_id != target_id and msg.text.strip() and classify_message_noise(msg.text.strip()) == ""
        ]
        distinctive_terms = extract_distinctive_terms(user_clean_texts, bg_clean_texts or None, top_k=10)
        catchphrases = extract_catchphrases(user_clean_texts, bg_clean_texts or None, top_k=6)
    else:
        distinctive_terms = extract_distinctive_terms(clean_texts, None, top_k=12)
        catchphrases = extract_catchphrases(clean_texts, None, top_k=6)

    # 互动对手 / 高频互动成员（即使对方引用率极低，也通过相邻楼层共现识别对手！）
    top_interlocutors = _compute_interlocutors(
        messages,
        by_msg_id=by_msg_id,
        mode=mode,
        target_id=target_id,
        sender_names=sender_names,
        sender_usernames=sender_usernames,
    )

    # 爆发窗口提取（核心：给 AI 提供多方完整上下文）
    burst_windows = extract_event_windows(
        messages,
        mode=mode,
        target_id=target_id,
        target_label=resolved_target_label,
        target_username=resolved_target_username,
        by_msg_id=by_msg_id,
    )

    clash_ratio = clash_count / max(total_messages, 1)
    tech_ratio = tech_count / max(total_messages, 1)
    max_window_clash = max((w.clash_hits for w in burst_windows), default=0)
    conflict_signal = clash_count >= 6 or clash_ratio >= 0.015 or max_window_clash >= 3
    technical_signal = tech_count >= 8 or tech_ratio >= 0.02
    forensic_recommended = bool(conflict_signal or is_critical_question(question))

    return DeepReportAnalytics(
        mode=mode,
        chat_id=chat_id,
        chat_title=chat_title or str(chat_id),
        chat_username=chat_username.strip().lstrip("@"),
        scope_label=scope_label,
        time_span=time_span,
        total_messages=total_messages,
        clean_messages=len(clean_texts),
        active_users=active_users,
        group_reply_ratio=group_reply_ratio,
        group_avg_length=group_avg_length,
        avg_per_bucket=avg_per_bucket,
        bucket_unit=bucket_unit,
        peak_bucket_label=peak_bucket_label,
        peak_bucket_count=peak_bucket_count,
        target_id=target_id,
        target_label=resolved_target_label,
        target_username=resolved_target_username,
        target_count=target_count,
        target_share_pct=target_share_pct,
        target_rank=target_rank,
        target_reply_count=target_reply_count,
        target_reply_ratio=target_reply_ratio,
        target_reply_rank=target_reply_rank,
        target_reply_peer_total=target_reply_peer_total,
        target_avg_length=target_avg_length,
        target_median_length=target_median_length,
        target_short_count=target_short_count,
        target_short_ratio=target_short_ratio,
        target_qmark_count=target_qmark_count,
        target_peak_bucket_label=target_peak_bucket_label,
        target_peak_bucket_count=target_peak_bucket_count,
        top_members_by_count=top_by_count,
        top_members_by_reply_rate=top_by_reply,
        timeline_buckets=timeline_buckets,
        distinctive_terms=distinctive_terms,
        catchphrases=catchphrases,
        top_interlocutors=top_interlocutors,
        burst_windows=burst_windows,
        clash_message_count=clash_count,
        tech_message_count=tech_count,
        conflict_signal=conflict_signal,
        technical_signal=technical_signal,
        forensic_recommended=forensic_recommended,
        vision_candidate_ids=[],
    )


def _build_timeline_buckets(
    messages: Sequence[ReportMessage],
    *,
    target_id: int | None,
) -> tuple[list[TimelineBucket], str]:
    dated_items: list[tuple[datetime, ReportMessage]] = []
    for msg in messages:
        dt = to_cn_time(msg.sent_at)
        if dt is not None:
            dated_items.append((dt, msg))
    if not dated_items:
        return [], "day"

    dated_items.sort(key=lambda pair: pair[0])
    distinct_days = sorted({dt.date() for dt, _ in dated_items})
    last_dt = dated_items[-1][0]

    if len(distinct_days) >= 2:
        start_day = distinct_days[0]
        end_day = distinct_days[-1]
        span_days = (end_day - start_day).days + 1
        # 如果跨度 <= 12 天，逐日补全空天；否则按有消息的最近 12 天或等宽窗口聚合
        totals: Counter[str] = Counter()
        targets: Counter[str] = Counter()
        for dt, msg in dated_items:
            key = dt.strftime("%Y-%m-%d")
            totals[key] += 1
            if target_id is not None and msg.sender_id == target_id:
                targets[key] += 1

        if span_days <= 12:
            day_keys = [
                (start_day + timedelta(days=offset)).strftime("%Y-%m-%d")
                for offset in range(span_days)
            ]
        else:
            day_keys = sorted(totals.keys())[-12:]

        buckets: list[TimelineBucket] = []
        for idx, key in enumerate(day_keys):
            total_c = totals.get(key, 0)
            target_c = targets.get(key, 0)
            is_last_partial = idx == len(day_keys) - 1 and last_dt.hour < 22
            label = key[5:].replace("-", "/") + ("*" if is_last_partial else "")
            buckets.append(
                TimelineBucket(
                    key=key,
                    label=label,
                    total_count=total_c,
                    target_count=target_c,
                    target_share_pct=round(target_c / max(total_c, 1) * 100.0, 1) if total_c else 0.0,
                    is_partial=is_last_partial,
                )
            )
        return buckets, "day"

    # 单日跨度：按 3 小时分槽（00-03 ... 21-24），只保留有活动范围的连续槽位
    slot_totals: Counter[int] = Counter()
    slot_targets: Counter[int] = Counter()
    for dt, msg in dated_items:
        slot = dt.hour // 3
        slot_totals[slot] += 1
        if target_id is not None and msg.sender_id == target_id:
            slot_targets[slot] += 1

    min_slot = min(slot_totals)
    max_slot = max(slot_totals)
    buckets = []
    for slot in range(min_slot, max_slot + 1):
        start_h = slot * 3
        end_h = min(24, start_h + 3)
        total_c = slot_totals.get(slot, 0)
        target_c = slot_targets.get(slot, 0)
        buckets.append(
            TimelineBucket(
                key=f"{start_h:02d}-{end_h:02d}",
                label=f"{start_h:02d}-{end_h:02d}h",
                total_count=total_c,
                target_count=target_c,
                target_share_pct=round(target_c / max(total_c, 1) * 100.0, 1) if total_c else 0.0,
            )
        )
    return buckets, "slot"


def _compute_interlocutors(
    messages: Sequence[ReportMessage],
    *,
    by_msg_id: dict[int, ReportMessage],
    mode: str,
    target_id: int | None,
    sender_names: dict[int, str],
    sender_usernames: dict[int, str],
) -> list[tuple[str, int]]:
    def _name(sid: int) -> str:
        return sender_names.get(sid) or (f"@{sender_usernames[sid]}" if sender_usernames.get(sid) else f"用户{sid}")

    if mode == "member" and target_id is not None:
        scores: Counter[int] = Counter()
        for idx, msg in enumerate(messages):
            if msg.sender_id == target_id:
                if msg.reply_to_message_id and msg.reply_to_message_id in by_msg_id:
                    parent = by_msg_id[msg.reply_to_message_id]
                    if parent.sender_id is not None and parent.sender_id != target_id:
                        scores[parent.sender_id] += 4
                # 相邻 4 条同讨论流共现加权（捕捉不点回复的隐性对线）
                for neighbor in messages[max(0, idx - 3) : min(len(messages), idx + 4)]:
                    if neighbor.sender_id is not None and neighbor.sender_id != target_id:
                        if _within_minutes(msg.sent_at, neighbor.sent_at, 8):
                            scores[neighbor.sender_id] += 1
            elif msg.reply_to_message_id and msg.reply_to_message_id in by_msg_id:
                parent = by_msg_id[msg.reply_to_message_id]
                if parent.sender_id == target_id and msg.sender_id is not None:
                    scores[msg.sender_id] += 4
        return [(_name(sid), cnt) for sid, cnt in scores.most_common(6) if cnt >= 2]

    # group mode: 最活跃的互相回复组合
    pair_counts: Counter[tuple[int, int]] = Counter()
    for msg in messages:
        if msg.sender_id is None or msg.reply_to_message_id is None:
            continue
        parent = by_msg_id.get(msg.reply_to_message_id)
        if parent is None or parent.sender_id is None or parent.sender_id == msg.sender_id:
            continue
        a, b = sorted((msg.sender_id, parent.sender_id))
        pair_counts[(a, b)] += 1
    return [(f"{_name(a)} ↔ {_name(b)}", cnt) for (a, b), cnt in pair_counts.most_common(5) if cnt >= 2]


def _within_minutes(a: datetime | None, b: datetime | None, minutes: float) -> bool:
    if a is None or b is None:
        return True
    dt_a = to_cn_time(a)
    dt_b = to_cn_time(b)
    if dt_a is None or dt_b is None:
        return True
    return abs((dt_a - dt_b).total_seconds()) <= minutes * 60.0


def _build_target_mention_tokens(target_label: str, target_username: str) -> list[str]:
    tokens: list[str] = []
    uname = (target_username or "").strip().lstrip("@").lower()
    if len(uname) >= 3:
        tokens.append(uname)
        tokens.append("@" + uname)
    cleaned_label = re.sub(r"\(@[^)]+\)", "", target_label or "").strip().lower()
    if len(cleaned_label) >= 2:
        tokens.append(cleaned_label)
    for part in re.split(r"[\s·•_/\-|]+", cleaned_label):
        if len(part) >= 3 and part not in tokens:
            tokens.append(part)
    return list(dict.fromkeys(tokens))


def extract_event_windows(
    messages: Sequence[ReportMessage],
    *,
    mode: str,
    target_id: int | None = None,
    target_label: str = "",
    target_username: str = "",
    by_msg_id: dict[int, ReportMessage] | None = None,
    max_windows: int = 8,
) -> list[BurstWindow]:
    """Identify high-signal multi-party discussion / clash windows with surrounding context."""
    total = len(messages)
    if total == 0:
        return []
    lookup = by_msg_id if by_msg_id is not None else {msg.message_id: msg for msg in messages}

    if mode == "member" and target_id is not None:
        mention_tokens = _build_target_mention_tokens(target_label, target_username)
        anchor_indices: list[tuple[int, str]] = []
        for idx, msg in enumerate(messages):
            if msg.sender_id == target_id:
                anchor_indices.append((idx, "target"))
                continue
            if msg.reply_to_message_id and msg.reply_to_message_id in lookup:
                if lookup[msg.reply_to_message_id].sender_id == target_id:
                    anchor_indices.append((idx, "reply"))
                    continue
            if mention_tokens:
                lower_text = msg.text.lower()
                if any(tok in lower_text for tok in mention_tokens):
                    anchor_indices.append((idx, "mention"))

        if not anchor_indices:
            return []

        # 将相近锚点聚类为连续互动事件，再向前后扩展上下文窗口
        clusters: list[tuple[int, int, int, int]] = []  # start, end, target_cnt, mention_cnt
        cur_start = anchor_indices[0][0]
        cur_end = anchor_indices[0][0]
        cur_t = 1 if anchor_indices[0][1] == "target" else 0
        cur_m = 0 if anchor_indices[0][1] == "target" else 1
        for idx, kind in anchor_indices[1:]:
            prev_msg = messages[cur_end]
            cur_msg = messages[idx]
            close_in_index = (idx - cur_end) <= 18
            close_in_time = _within_minutes(prev_msg.sent_at, cur_msg.sent_at, 15.0)
            if close_in_index and close_in_time and (idx - cur_start) <= 180:
                cur_end = idx
                if kind == "target":
                    cur_t += 1
                else:
                    cur_m += 1
            else:
                clusters.append((cur_start, cur_end, cur_t, cur_m))
                cur_start = idx
                cur_end = idx
                cur_t = 1 if kind == "target" else 0
                cur_m = 0 if kind == "target" else 1
        clusters.append((cur_start, cur_end, cur_t, cur_m))

        # 前后各扩展多方上下文，并合并重叠区间
        expanded: list[list[int]] = []
        for start, end, t_cnt, m_cnt in clusters:
            pad_start = max(0, start - 8)
            pad_end = min(total - 1, end + 12)
            if expanded and pad_start <= expanded[-1][1] + 2 and (pad_end - expanded[-1][0]) <= 240:
                expanded[-1][1] = max(expanded[-1][1], pad_end)
                expanded[-1][2] += t_cnt
                expanded[-1][3] += m_cnt
            else:
                expanded.append([pad_start, pad_end, t_cnt, m_cnt])

        candidates: list[BurstWindow] = []
        for w_start, w_end, t_cnt, m_cnt in expanded:
            window_msgs = list(messages[w_start : w_end + 1])
            candidates.append(
                _build_burst_window(
                    window_msgs,
                    start_idx=w_start,
                    end_idx=w_end,
                    target_id=target_id,
                    target_count=t_cnt,
                    mention_count=m_cnt,
                )
            )
    else:
        # group mode: 按时间断裂（>20 分钟）或单段超过 120 条切分讨论回合，挑选高密/高互动回合
        segments: list[tuple[int, int]] = []
        seg_start = 0
        for idx in range(1, total):
            gap_break = not _within_minutes(messages[idx - 1].sent_at, messages[idx].sent_at, 20.0)
            too_long = (idx - seg_start) >= 120
            if gap_break or too_long:
                if idx - seg_start >= 6:
                    segments.append((seg_start, idx - 1))
                seg_start = idx
        if total - seg_start >= 6:
            segments.append((seg_start, total - 1))
        if not segments:
            segments = [(0, total - 1)]

        candidates = [
            _build_burst_window(
                list(messages[s : e + 1]),
                start_idx=s,
                end_idx=e,
                target_id=None,
                target_count=0,
                mention_count=0,
            )
            for s, e in segments
        ]

    # 按信号得分挑出最具代表性的窗口，再按时间正序排列
    top_scored = sorted(candidates, key=lambda w: (-w.score, w.start_idx))[:max_windows]
    top_scored.sort(key=lambda w: w.start_idx)
    return [
        BurstWindow(
            index=idx,
            start_idx=w.start_idx,
            end_idx=w.end_idx,
            start_time=w.start_time,
            end_time=w.end_time,
            time_span=w.time_span,
            messages=w.messages,
            target_count=w.target_count,
            mention_count=w.mention_count,
            reply_density=w.reply_density,
            clash_hits=w.clash_hits,
            participants=w.participants,
            score=w.score,
        )
        for idx, w in enumerate(top_scored, start=1)
    ]


def _build_burst_window(
    window_msgs: list[ReportMessage],
    *,
    start_idx: int,
    end_idx: int,
    target_id: int | None,
    target_count: int,
    mention_count: int,
) -> BurstWindow:
    speaker_counts: Counter[str] = Counter()
    reply_hits = 0
    clash_hits = 0
    tech_hits = 0
    for msg in window_msgs:
        speaker_counts[msg.speaker_label] += 1
        if msg.reply_to_message_id is not None:
            reply_hits += 1
        if _CLASH_RE.search(msg.text):
            clash_hits += 1
        if _TECH_TERM_RE.search(msg.text):
            tech_hits += 1

    count = max(len(window_msgs), 1)
    reply_density = reply_hits / count
    participants = [name for name, _ in speaker_counts.most_common(6)]
    first_dt = to_cn_time(window_msgs[0].sent_at)
    last_dt = to_cn_time(window_msgs[-1].sent_at)
    start_time = first_dt.strftime("%m-%d %H:%M") if first_dt else ""
    end_time = last_dt.strftime("%H:%M") if (first_dt and last_dt and first_dt.date() == last_dt.date()) else (
        last_dt.strftime("%m-%d %H:%M") if last_dt else ""
    )
    time_span = f"{start_time} — {end_time}" if start_time and end_time else (start_time or "时段未知")

    if target_id is not None:
        score = (
            target_count * 3.5
            + mention_count * 2.5
            + clash_hits * 3.0
            + tech_hits * 1.2
            + len(participants) * 1.5
            + reply_density * 8.0
            + min(len(window_msgs), 160) * 0.15
        )
    else:
        score = (
            min(len(window_msgs), 140) * 0.45
            + len(participants) * 3.0
            + reply_density * 18.0
            + clash_hits * 4.0
            + tech_hits * 1.5
        )
    return BurstWindow(
        index=0,
        start_idx=start_idx,
        end_idx=end_idx,
        start_time=start_time,
        end_time=end_time,
        time_span=time_span,
        messages=window_msgs,
        target_count=target_count,
        mention_count=mention_count,
        reply_density=reply_density,
        clash_hits=clash_hits,
        participants=participants,
        score=round(score, 2),
    )


def format_deep_analytics_for_prompt(analytics: DeepReportAnalytics) -> str:
    """Serialize objective local stats into a dense factual block for LLM prompts."""
    lines = [
        "【本地客观量化统计（100% 精确硬数据，分析与总结时请优先引用，严禁篡改或编造数字）】",
        f"- 分析模式：{'单人深度档案（member）' if analytics.mode == 'member' else '全群深度复盘（group）'}",
        f"- 群聊：{analytics.chat_title}｜范围：{analytics.scope_label}｜时间跨度：{analytics.time_span}",
        f"- 全群消息总量：{analytics.total_messages:,} 条（活跃发言成员 {analytics.active_users} 人，全群平均引用回复率 {analytics.group_reply_ratio * 100:.1f}%，平均字数 {analytics.group_avg_length} 字）",
    ]
    if analytics.mode == "member" and analytics.target_id is not None:
        rank_note = f"，活跃度全群第 {analytics.target_rank}" if analytics.target_rank else ""
        reply_rank_note = (
            f"（全群 Top {analytics.target_reply_peer_total} 活跃成员中排第 {analytics.target_reply_rank}）"
            if analytics.target_reply_rank
            else ""
        )
        lines.extend(
            [
                f"- 目标用户：{analytics.target_label}"
                + (f" (@{analytics.target_username})" if analytics.target_username else ""),
                f"- 目标发言量：{analytics.target_count} / {analytics.total_messages:,} 条（占全群 {analytics.target_share_pct:.1f}%{rank_note}）",
                f"- 目标引用回复率：{analytics.target_reply_ratio * 100:.1f}%（共 {analytics.target_reply_count} 次引用回复）{reply_rank_note}",
                f"- 目标碎片化程度：平均 {analytics.target_avg_length} 字（中位 {analytics.target_median_length} 字），≤12 字短句占 {analytics.target_short_ratio * 100:.1f}%（{analytics.target_short_count} 条），单发或起手「？」{analytics.target_qmark_count} 次",
            ]
        )
        if analytics.target_peak_bucket_label:
            lines.append(f"- 目标发言峰值：{analytics.target_peak_bucket_label} 单段 {analytics.target_peak_bucket_count} 条")

    if analytics.top_members_by_reply_rate:
        if analytics.mode == "member":
            rank_str = "、".join(
                f"{row.label}({row.reply_ratio * 100:.1f}%, {row.count}条{' [目标]' if row.is_target else ''})"
                for row in analytics.top_members_by_reply_rate[:12]
            )
            lines.append(f"- 全群 Top {len(analytics.top_members_by_reply_rate)} 活跃成员引用回复率排行：{rank_str}")
        else:
            rank_str = "、".join(
                f"{row.label}({row.count}条/{row.share_pct:.1f}%, 引用率{row.reply_ratio * 100:.1f}%)"
                for row in analytics.top_members_by_count[:12]
            )
            lines.append(f"- 全群 Top {len(analytics.top_members_by_count)} 活跃发言排行：{rank_str}")

    if analytics.timeline_buckets:
        if analytics.mode == "member":
            bucket_str = " ｜ ".join(
                f"{b.label}: 目标{b.target_count}条/全群{b.total_count}条({b.target_share_pct:.1f}%)"
                for b in analytics.timeline_buckets
            )
        else:
            bucket_str = " ｜ ".join(f"{b.label}: {b.total_count}条" for b in analytics.timeline_buckets)
        lines.append(f"- 时间节奏分布：{bucket_str}")

    if analytics.distinctive_terms:
        lines.append("- 高频专属/领域关键词：" + "、".join(analytics.distinctive_terms))
    if analytics.catchphrases:
        lines.append("- 惯用短句/口头禅：" + "、".join(f"「{p}」" for p in analytics.catchphrases))
    if analytics.top_interlocutors:
        label = "高频同场/互动对象" if analytics.mode == "member" else "高频互动组合"
        lines.append(f"- {label}：" + "、".join(f"{name}({cnt})" for name, cnt in analytics.top_interlocutors))

    if analytics.burst_windows:
        win_desc = "；".join(
            f"窗口{w.index}({w.time_span}, {len(w.messages)}条"
            + (f", 目标{w.target_count}条" if analytics.mode == "member" else "")
            + f", 参与:{'/'.join(w.participants[:4])})"
            for w in analytics.burst_windows[:8]
        )
        lines.append(f"- 自动识别的高能互动窗口：{win_desc}")

    signals: list[str] = []
    if analytics.conflict_signal:
        signals.append(f"检测到明显争议/对抗信号（冲突词命中 {analytics.clash_message_count} 条）")
    if analytics.technical_signal:
        signals.append(f"检测到较高专业/技术讨论密度（技术术语命中 {analytics.tech_message_count} 条）")
    if signals:
        lines.append("- 语境检测信号：" + "；".join(signals))

    return "\n".join(lines)
