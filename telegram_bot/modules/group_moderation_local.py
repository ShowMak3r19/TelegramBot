"""纯本地群组反广告识别引擎（零外部 AI 调用、零重型 ML 依赖）。

三层本地协同：
1. 文本反混淆归一化 + 已知广告文案/数字模板/贴纸指纹快筛；
2. 本地结构异常（仿数字 O、拆字穿插、零宽字符、广告昵称）与黑灰产/色情/赌博/引流组合规则打分，支持自定义黑白名单；
3. 纯 Python 字符 N-gram 朴素贝叶斯自学习分类器（基于本地封禁样本 + 正常群聊历史 + 误判反例自动训练持久化）。
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from telegram_bot.shared.telegram_io import atomic_write_text

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u00ad\ufe0e\ufe0f\u20e3]")
_ZERO_WIDTH_OBFUS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff\u00ad]")
_DIGIT_O_LOOKALIKE_RE = re.compile(r"(?<=\d)[oO]+|[oO]+(?=\d)")
_DIGIT_O_SPOOF_RE = re.compile(r"(?<![a-zA-Z])\d{1,3}[oO0]*[oO][oO0]*(?![a-zA-Z0-9])")
_COMPACT_KEEP_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")
_DIGIT_RUN_RE = re.compile(r"\d+")
_SPLIT_CJK_RE = re.compile(r"[\u4e00-\u9fff](?:[\s./\-—_·*|•▪,;+]{1,3}[\u4e00-\u9fff]){2,}")
_SPLIT_SEP_PAIR_RE = re.compile(r"(?<=[\u4e00-\u9fff])[./\-—_·*|•▪,;+](?=[\u4e00-\u9fff])")
_URL_MENTION_RE = re.compile(
    r"(?:https?://|t\.me/|telegram\.me/|(?<![A-Za-z0-9_])@[A-Za-z][A-Za-z0-9_]{3,31}\b)",
    re.I,
)

# 常见广告反过滤形近字/繁简/大写数字折叠表（仅用于内部匹配，不改展示原文）
_HOMOGLYPH_TRANS = str.maketrans(
    {
        "仟": "千",
        "萬": "万",
        "壹": "1",
        "贰": "2",
        "貳": "2",
        "叁": "3",
        "參": "3",
        "曰": "日",
        "摑": "国",
        "國": "国",
        "萊": "来",
        "來": "来",
        "昭": "照",
        "頭": "头",
        "學": "学",
        "養": "养",
        "賬": "账",
        "號": "号",
        "錢": "钱",
        "賺": "赚",
        "掙": "挣",
        "穩": "稳",
        "網": "网",
        "碼": "码",
        "資": "资",
        "單": "单",
        "結": "结",
        "絡": "络",
        "聯": "联",
        "繫": "系",
        "點": "点",
        "進": "进",
        "領": "领",
        "紅": "红",
        "發": "发",
        "專": "专",
        "業": "业",
        "務": "务",
        "廣": "广",
        "誠": "诚",
        "測": "测",
        "試": "试",
        "開": "开",
        "費": "费",
        "虛": "虚",
        "擬": "拟",
        "煙": "烟",
        "爭": "争",
        "幹": "干",
        "備": "备",
        "認": "认",
        "證": "证",
        "實": "实",
        "體": "体",
        "價": "价",
        "優": "优",
        "質": "质",
        "無": "无",
        "門": "门",
        "檻": "槛",
        "輕": "轻",
        "鬆": "松",
        "轉": "转",
        "換": "换",
        "匯": "汇",
        "買": "买",
        "賣": "卖",
        "樂": "乐",
        "娛": "娱",
        "購": "购",
        "額": "额",
        "幣": "币",
        "収": "收",
        "诰": "告",
        "誥": "告",
        "車": "车",
        "隊": "队",
        "貼": "贴",
        "險": "险",
        "銀": "银",
        "蓋": "盖",
        "準": "准",
        "對": "对",
        "給": "给",
        "幫": "帮",
        "秘": "米",
    }
)

# ===== 内置黑灰产/色情/赌博/引流意图匹配规则（作用于反混淆后的归一化文本） =====
_MONEY_STRONG_RE = re.compile(
    r"(?:洗钱|洗米|洗资|微信代收|微信收米|干代收|招代收|微支码|跑分车队|下浮回u|白资代收|收米代收|"
    r"微信红包车|红包转账车|招车队|招马车|保司法|支付渠道交流群|拿码收钱|有码就行|收款码来|收款码的来)"
)
_MONEY_HEAD_RE = re.compile(r"(?:代收|收米|收钱|收款|日争|风kou|小灰|跑分|回u|洗米|洗钱|收码|zfb)")
_MONEY_TAIL_RE = re.compile(
    r"(?:日入|日赚|日结|日争|每日挣|一天|一单|靠谱|新人|新手|上手|居家|熬夜|\d+千|\d+k|\d+w|\d{3,4}|稳|一万|两万|三千|五千|六千|七千|八千|九千)"
)
_EARN_HEAD_RE = re.compile(
    r"(?:日入\d|日赚\d|日结|日争\d|每日挣\d|一天\d{3,}|一天\d+千|一天\d+k|一天\d+w|一天一万|一天[三五六七八九]千|"
    r"一小时[一二三四五六七八九]千|一单1结|一单结|来捡钱|能赚|想赚钱|想发财)"
)
_EARN_TAIL_RE = re.compile(
    r"(?:新人|新手|靠谱|上手|居家|闲鱼|拍|来|私聊|干|兼职|熬夜|单|稳|易学|轻松|有码|微信|收款|煮叶|主页|竹页|点券|合作)"
)

_ADULT_STRONG_RE = re.compile(
    r"(?:大学生包养|学生包养|全国包养|全城包养|同城约炮|上门服务|萝莉学生|空降嫩妹|包养学生|包养支持认证|直盘空降色|看片点我|呦女视频)"
)
_ADULT_HEAD_RE = re.compile(r"(?:包养|约炮|外围|嫩妹|萝莉|御姐|空降色)")
_ADULT_TAIL_RE = re.compile(r"(?:学生|认证|全国|同城|上门|点头像|私聊|vx|微信|妹|红包车|转账车|看简介|看签名)")

_GAMBLE_PROMO_STRONG_RE = re.compile(
    r"(?:红单推荐|足球红单|百家乐|稳台|推广bc|专业引流|海外投流|虚拟支付卡|半价烟|"
    r"源头卡号商|熬夜搞老外|想翻深来|想翻身来|飞机全行业|全行业广告代发|精准优质裙|全天投放|招微信红包)"
)
_GAMBLE_PROMO_HEAD_RE = re.compile(r"(?:红单|菠菜|盘口|引流|投流|各种账号|微信号|企业微信|广诰|广告代发|车队|渠道手)")
_GAMBLE_PROMO_TAIL_RE = re.compile(
    r"(?:进群|领红包|渠道|合作|测试|大群|开卡|公众号|出售|收购|靠谱|私聊|交流群|点我头像|全覆盖|投放|tme)"
)
_EXACT_SHORT_SPAM = frozenset({"各种账号", "微信号出售", "收微信号", "出微信号", "一单1结", "单1结"})

_SENDER_NAME_SPAM_RE = re.compile(
    r"(?:点头像|点我头像|看简介|看我简介|看签名|卡号商|包养|萝莉.*御姐|约炮|红单|稳台|跑分|代收|洗米|广告代发)"
)


def normalize_spam_text(text: str) -> str:
    """对广告文案做反混淆归一化（NFKC、去零宽/标点/表情、键帽数字、仿 0 字母、形近繁简折叠）。"""
    raw = str(text or "").strip()
    if not raw:
        return ""
    norm = unicodedata.normalize("NFKC", raw)
    norm = _ZERO_WIDTH_RE.sub("", norm)
    norm = norm.translate(_HOMOGLYPH_TRANS)
    for _ in range(2):
        norm = _DIGIT_O_LOOKALIKE_RE.sub(lambda m: "0" * len(m.group(0)), norm)
    parts = _COMPACT_KEEP_RE.findall(norm.lower())
    return "".join(parts)


def spam_text_template(normalized: str) -> str:
    """将归一化文本中的连续数字抽象为 #，匹配“日入8500 / 日入6000”等换数字模板广告。"""
    if not normalized:
        return ""
    return _DIGIT_RUN_RE.sub("#", normalized)


def count_letters_or_cjk(value: str) -> int:
    return sum(1 for ch in value if ("\u4e00" <= ch <= "\u9fff") or ("a" <= ch <= "z"))


def _match_custom_patterns(raw: str, normalized: str, patterns: list[str]) -> str:
    if not patterns:
        return ""
    raw_low = raw.lower()
    for pat in patterns:
        cleaned = str(pat or "").strip()
        if not cleaned:
            continue
        if cleaned.lower().startswith("re:"):
            expr = cleaned[3:].strip()
            if not expr:
                continue
            try:
                if re.search(expr, raw, re.I) or (normalized and re.search(expr, normalized, re.I)):
                    return cleaned
            except re.error:
                continue
        else:
            p_low = cleaned.lower()
            p_norm = normalize_spam_text(cleaned)
            if p_low in raw_low or (p_norm and p_norm in normalized):
                return cleaned
    return ""


def evaluate_local_rules(
    raw_text: str,
    *,
    sender_name: str = "",
    links: list[str] | None = None,
    raw_meta: dict[str, Any] | None = None,
    custom_blacklist: list[str] | None = None,
    custom_whitelist: list[str] | None = None,
) -> dict[str, Any]:
    """纯本地反混淆特征与黑灰产意图打分（零网络、零外部 AI）。"""
    raw = str(raw_text or "").strip()
    norm = normalize_spam_text(raw)
    name_norm = normalize_spam_text(sender_name)
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    extracted_links = links or []

    # 1) 自定义正常词白名单：命中直接放行
    wl_hit = _match_custom_patterns(raw, norm, custom_whitelist or [])
    if wl_hit:
        return {
            "score": 0.0,
            "whitelisted": True,
            "whitelist_hit": wl_hit,
            "blacklisted": False,
            "category": "白名单放行",
            "reasons": [f"命中白名单：{wl_hit}"],
            "normalized_text": norm,
            "has_obfuscation": False,
        }

    # 2) 自定义黑名单词条/正则
    bl_hit = _match_custom_patterns(raw, norm, custom_blacklist or [])
    if bl_hit:
        return {
            "score": 0.92,
            "whitelisted": False,
            "whitelist_hit": "",
            "blacklisted": True,
            "category": "自定义黑名单",
            "reasons": [f"命中黑名单规则：{bl_hit}"],
            "normalized_text": norm,
            "has_obfuscation": False,
        }

    score = 0.0
    reasons: list[str] = []
    category = ""
    has_obfuscation = False

    # 3) 洗钱 / 跑分 / 代收
    if _MONEY_STRONG_RE.search(norm):
        score += 0.68
        reasons.append("洗钱/代收强特征")
        category = category or "洗钱代收"
    elif _MONEY_HEAD_RE.search(norm) and _MONEY_TAIL_RE.search(norm):
        score += 0.62
        reasons.append("灰产代收收益组合")
        category = category or "洗钱代收"
    elif _EARN_HEAD_RE.search(norm) and _EARN_TAIL_RE.search(norm):
        score += 0.56
        reasons.append("高薪兼职/日赚引流")
        category = category or "灰产广告"

    # 4) 色情 / 包养 / 约炮
    if _ADULT_STRONG_RE.search(norm):
        score += 0.72
        reasons.append("色情/包养强特征")
        category = category or "色情引流"
    elif _ADULT_HEAD_RE.search(norm) and _ADULT_TAIL_RE.search(norm):
        score += 0.58
        reasons.append("色情引流组合")
        category = category or "色情引流"

    # 5) 赌博 / 推广 / 黑产卖号
    if _GAMBLE_PROMO_STRONG_RE.search(norm):
        score += 0.68
        reasons.append("赌博/引流/黑产强特征")
        category = category or "赌博引流"
    elif _GAMBLE_PROMO_HEAD_RE.search(norm) and _GAMBLE_PROMO_TAIL_RE.search(norm):
        score += 0.58
        reasons.append("推广/卖号组合")
        category = category or "灰产卖号"
    elif norm in _EXACT_SHORT_SPAM:
        score += 0.62
        reasons.append("黑产短广告")
        category = category or "灰产卖号"

    # 6) 昵称/名片广告信号
    if name_norm and _SENDER_NAME_SPAM_RE.search(name_norm):
        score += 0.45
        reasons.append("发送者昵称含广告引导")
        category = category or "广告引流"
    if meta.get("contact_phone") or meta.get("contact_name"):
        contact_norm = normalize_spam_text(f"{meta.get('contact_name', '')} {meta.get('contact_phone', '')}")
        if _SENDER_NAME_SPAM_RE.search(contact_norm) or _MONEY_STRONG_RE.search(contact_norm) or _ADULT_STRONG_RE.search(contact_norm):
            score += 0.65
            reasons.append("名片含违规广告特征")
            category = category or "广告名片"
        else:
            score += 0.30
            reasons.append("新账号发送联系人名片")
            category = category or "广告名片"

    # 7) 结构抗混淆放大器（正常聊天极少出现，与业务词叠加即可直推高置信度）
    if raw and _DIGIT_O_SPOOF_RE.search(raw):
        score += 0.45
        has_obfuscation = True
        reasons.append("数字中混入字母O仿冒0")

    zw_count = len(_ZERO_WIDTH_OBFUS_RE.findall(raw))
    if zw_count >= 3:
        score += 0.42
        has_obfuscation = True
        reasons.append(f"含异常零宽隐藏字符({zw_count}处)")

    sep_pairs = len(_SPLIT_SEP_PAIR_RE.findall(raw))
    if raw and len(raw) <= 45 and sep_pairs >= 2:
        score += 0.35 if sep_pairs == 2 else 0.50
        has_obfuscation = True
        reasons.append(f"汉字间密集拆字({sep_pairs}处)")
    elif raw and len(raw) <= 30 and _SPLIT_CJK_RE.search(raw) and sep_pairs >= 1:
        score += 0.25
        has_obfuscation = True
        reasons.append("疑似拆字混淆")

    if extracted_links or (raw and _URL_MENTION_RE.search(raw)):
        score += 0.15
        reasons.append("含外链或@引流")

    return {
        "score": round(min(1.0, score), 4),
        "whitelisted": False,
        "whitelist_hit": "",
        "blacklisted": False,
        "category": category or "广告推广",
        "reasons": reasons,
        "normalized_text": norm,
        "has_obfuscation": has_obfuscation,
    }


def extract_local_ml_features(
    raw_text: str,
    *,
    sender_name: str = "",
    has_links: bool = False,
) -> list[str]:
    """提取字符 2-gram / 3-gram 与结构伪装特征（纯 Python，无需分词库）。"""
    raw = str(raw_text or "").strip()
    norm = normalize_spam_text(raw)
    tmpl = spam_text_template(norm)
    feats: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        if token and token not in seen:
            seen.add(token)
            feats.append(token)

    # 基于换数字模板提取字符 2-gram 与 3-gram（让 8500 / 6000 共享特征）
    base = tmpl[:240]
    n = len(base)
    for i in range(max(0, n - 1)):
        _add("2:" + base[i : i + 2])
    for i in range(max(0, n - 2)):
        _add("3:" + base[i : i + 3])

    # 昵称特征（只取含中文的 2-gram，避免普通英文名噪点）
    name_norm = normalize_spam_text(sender_name)[:32]
    if any("\u4e00" <= ch <= "\u9fff" for ch in name_norm):
        for i in range(max(0, len(name_norm) - 1)):
            _add("n2:" + name_norm[i : i + 2])

    # 结构特征
    if raw and _DIGIT_O_SPOOF_RE.search(raw):
        _add("__o_spoof__")
    if len(_ZERO_WIDTH_OBFUS_RE.findall(raw)) >= 3:
        _add("__zw_obfus__")
    if raw and len(raw) <= 45 and len(_SPLIT_SEP_PAIR_RE.findall(raw)) >= 2:
        _add("__split_cjk__")
    if has_links or (raw and _URL_MENTION_RE.search(raw)):
        _add("__has_link__")
    return feats


class LocalSpamBayesModel:
    """纯 Python 字符 N-gram 朴素贝叶斯自学习分类器（无任何外部依赖，毫秒级训练与推理）。"""

    def __init__(self, model_path: Path | None = None) -> None:
        self.model_path = model_path
        self.trained_at: str = ""
        self.spam_docs: int = 0
        self.ham_docs: int = 0
        self.fp_docs: int = 0
        self.vocab_size: int = 0
        self.spam_token_total: int = 0
        self.ham_token_total: int = 0
        self.spam_counts: dict[str, int] = {}
        self.ham_counts: dict[str, int] = {}
        self.top_spam_tokens: list[str] = []
        if self.model_path is not None:
            self.load()

    @property
    def is_ready(self) -> bool:
        return self.spam_docs >= 5 and self.ham_docs >= 10 and self.vocab_size > 0

    def metadata(self) -> dict[str, Any]:
        return {
            "ready": self.is_ready,
            "trained_at": self.trained_at,
            "spam_docs": self.spam_docs,
            "ham_docs": self.ham_docs,
            "false_positive_docs": self.fp_docs,
            "vocab_size": self.vocab_size,
            "maturity_cap": round(self.max_score_contribution(), 2),
            "model_path": str(self.model_path) if self.model_path is not None else "",
        }

    def max_score_contribution(self) -> float:
        """按已确认去重正样本规模自适应放开模型权重，冷启动期保守防误伤、样本丰富后全面发力。"""
        if not self.is_ready:
            return 0.0
        if self.spam_docs < 30:
            return 0.35
        if self.spam_docs < 100:
            return 0.52
        return 0.68

    def train(
        self,
        spam_samples: list[dict[str, Any]],
        ham_samples: list[dict[str, Any]],
        false_positive_texts: list[str] | None = None,
    ) -> dict[str, Any]:
        spam_counter: Counter[str] = Counter()
        ham_counter: Counter[str] = Counter()
        seen_spam: set[str] = set()
        seen_ham: set[str] = set()
        spam_doc_count = 0
        ham_doc_count = 0
        fp_doc_count = 0

        for item in spam_samples:
            raw = str(item.get("text") or "").strip()
            if not raw:
                continue
            norm = normalize_spam_text(raw)
            if not norm or norm in seen_spam:
                continue
            seen_spam.add(norm)
            feats = extract_local_ml_features(
                raw,
                sender_name=str(item.get("sender_name") or item.get("target_name") or ""),
                has_links=bool(item.get("extracted_links")),
            )
            if not feats:
                continue
            spam_doc_count += 1
            for f in feats:
                spam_counter[f] += 1

        for item in ham_samples:
            raw = str(item.get("text") or "").strip()
            if not raw:
                continue
            norm = normalize_spam_text(raw)
            if not norm or norm in seen_spam or norm in seen_ham:
                continue
            seen_ham.add(norm)
            feats = extract_local_ml_features(
                raw,
                sender_name=str(item.get("sender_name") or ""),
                has_links=False,
            )
            if not feats:
                continue
            ham_doc_count += 1
            for f in feats:
                ham_counter[f] += 1

        # 管理员标记的误判记录给予 5 倍正常负样本权重，确保点一次误判立刻纠偏
        for raw_fp in (false_positive_texts or []):
            raw = str(raw_fp or "").strip()
            if not raw:
                continue
            feats = extract_local_ml_features(raw)
            if not feats:
                continue
            fp_doc_count += 1
            ham_doc_count += 5
            for f in feats:
                ham_counter[f] += 5

        # 仅保留在正样本出现或高频负样本特征，控制词表体积在 100KB 级别
        kept_tokens: set[str] = set(spam_counter.keys())
        for tok, cnt in ham_counter.items():
            if cnt >= 2 or tok in kept_tokens:
                kept_tokens.add(tok)

        self.spam_counts = {tok: int(spam_counter[tok]) for tok in kept_tokens if spam_counter[tok] > 0}
        self.ham_counts = {tok: int(ham_counter[tok]) for tok in kept_tokens if ham_counter[tok] > 0}
        self.vocab_size = len(kept_tokens)
        self.spam_token_total = sum(self.spam_counts.values())
        self.ham_token_total = sum(self.ham_counts.values())
        self.spam_docs = spam_doc_count
        self.ham_docs = ham_doc_count
        self.fp_docs = fp_doc_count
        self.trained_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.top_spam_tokens = [tok for tok, _ in spam_counter.most_common(30)]
        self.save()
        return self.metadata()

    def predict(
        self,
        raw_text: str,
        *,
        sender_name: str = "",
        has_links: bool = False,
    ) -> dict[str, Any]:
        """返回本地贝叶斯预测概率（0~1）与命中的高权重垃圾特征。"""
        if not self.is_ready:
            return {"prob": 0.0, "matched_features": [], "contribution": 0.0}
        feats = extract_local_ml_features(raw_text, sender_name=sender_name, has_links=has_links)
        if not feats:
            return {"prob": 0.0, "matched_features": [], "contribution": 0.0}

        alpha = 1.0
        denom_spam = float(self.spam_token_total) + alpha * float(self.vocab_size)
        denom_ham = float(self.ham_token_total) + alpha * float(self.vocab_size)
        # 略偏保守的先验（防止正常群聊短句误判）
        log_odds = -1.2
        matched_spam_feats: list[tuple[float, str]] = []
        observed_in_vocab = 0

        for tok in feats:
            sc = self.spam_counts.get(tok, 0)
            hc = self.ham_counts.get(tok, 0)
            if sc == 0 and hc == 0:
                continue
            observed_in_vocab += 1
            p_spam = (float(sc) + alpha) / denom_spam
            p_ham = (float(hc) + alpha) / denom_ham
            llr = math.log(p_spam / p_ham)
            log_odds += llr
            if llr > 0.8 and sc >= 1:
                matched_spam_feats.append((llr, tok))

        if observed_in_vocab < 2:
            return {"prob": 0.0, "matched_features": [], "contribution": 0.0}

        # 归一化长度，防止超长正常文本极端放大或缩小
        scale = max(1.0, math.sqrt(float(observed_in_vocab) / 6.0))
        calibrated = log_odds / scale
        if calibrated >= 20.0:
            prob = 1.0
        elif calibrated <= -20.0:
            prob = 0.0
        else:
            prob = 1.0 / (1.0 + math.exp(-calibrated))

        matched_spam_feats.sort(key=lambda item: item[0], reverse=True)
        top_feats = [tok for _, tok in matched_spam_feats[:5]]
        cap = self.max_score_contribution()
        # 仅当概率 > 0.60 才向总分贡献正向风险分，避免轻微噪声累加
        contribution = 0.0
        if prob > 0.60:
            contribution = cap * ((prob - 0.60) / 0.40)

        return {
            "prob": round(prob, 4),
            "matched_features": top_feats,
            "contribution": round(min(cap, max(0.0, contribution)), 4),
        }

    def save(self) -> None:
        if self.model_path is None:
            return
        payload = {
            "version": 1,
            "trained_at": self.trained_at,
            "spam_docs": self.spam_docs,
            "ham_docs": self.ham_docs,
            "fp_docs": self.fp_docs,
            "vocab_size": self.vocab_size,
            "spam_token_total": self.spam_token_total,
            "ham_token_total": self.ham_token_total,
            "spam_counts": self.spam_counts,
            "ham_counts": self.ham_counts,
            "top_spam_tokens": self.top_spam_tokens,
        }
        try:
            atomic_write_text(
                self.model_path,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            )
        except OSError:
            pass

    def load(self) -> bool:
        if self.model_path is None or not self.model_path.exists():
            return False
        try:
            data = json.loads(self.model_path.read_text(encoding="utf-8"))
        except Exception:
            return False
        if not isinstance(data, dict):
            return False
        self.trained_at = str(data.get("trained_at") or "")
        self.spam_docs = int(data.get("spam_docs") or 0)
        self.ham_docs = int(data.get("ham_docs") or 0)
        self.fp_docs = int(data.get("fp_docs") or 0)
        self.vocab_size = int(data.get("vocab_size") or 0)
        self.spam_token_total = int(data.get("spam_token_total") or 0)
        self.ham_token_total = int(data.get("ham_token_total") or 0)
        sc = data.get("spam_counts")
        hc = data.get("ham_counts")
        self.spam_counts = {str(k): int(v) for k, v in sc.items()} if isinstance(sc, dict) else {}
        self.ham_counts = {str(k): int(v) for k, v in hc.items()} if isinstance(hc, dict) else {}
        self.top_spam_tokens = [str(x) for x in (data.get("top_spam_tokens") or [])]
        return self.is_ready
