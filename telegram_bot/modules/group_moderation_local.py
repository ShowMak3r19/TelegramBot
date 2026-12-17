"""纯本地群组反广告识别引擎（零外部 AI 调用、零重型 ML 依赖）。

三层本地协同：
1. 文本反混淆归一化 + 已知广告文案/数字模板/贴纸指纹快筛；
2. 本地结构异常（仿数字 O、拆字穿插、零宽字符、广告昵称）与黑灰产/色情/赌博/引流组合规则打分，支持自定义黑白名单；
3. 纯 Python 字符 N-gram 朴素贝叶斯自学习分类器（基于本地封禁样本 + 正常群聊历史 + 误判反例自动训练持久化）。
"""

from __future__ import annotations

import csv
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
_ML_URL_STRIP_RE = re.compile(
    r"(?:https?://[^\s<>\"'()]+|(?:t\.me|telegram\.me)/[A-Za-z0-9_+/\-?=&#.%]+)",
    re.I,
)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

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
    r"一小时[一二三四五六七八九]千|(?:每|一)[台个单次套部](?:稳|可|能|必)?(?:赚|挣|入|拿)\d*(?:千|万|k|w|\d{3,})|"
    r"一单1结|一单结|来捡钱|能赚|想赚钱|想发财)"
)
_EARN_TAIL_RE = re.compile(
    r"(?:新人|新手|靠谱|上手|居家|闲鱼|拍|来|私聊|干|兼职|熬夜|单|稳|易学|轻松|有码|微信|收款|煮叶|主页|竹页|点券|合作|联系|头像|源头|直出|工厂)"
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
# 高确定性违禁黑产（假钞售卖/偷拍装摄像头高薪灰产/社工查档定位等，避免误伤普通新闻讨论）
_ILLICIT_STRONG_RE = re.compile(
    r"(?:一比一假钞|假钞出售|假钞直出|假钞源头|假钞工厂|源头.{0,4}假钞|品质.{0,4}假钞|高仿假钞|高仿币|"
    r"出假钞|卖假钞|买假钞|假币出售|假币直出|假币源头|免税烟|盗u|假u|黑u|trx转u|"
    r"(?:装|安|安装).{0,6}(?:摄像头|针孔|偷拍).{0,6}(?:赚|挣|给|奖|日入|日赚|千|万|k|w|\d{3,})|"
    r"(?:摄像头|针孔).{0,4}(?:一[台个次]|日|每).{0,4}(?:赚|挣|千|万|k|w|\d{3,})|"
    r"查开房|查户籍|查定位|查轨迹|定位找人|手机定位|监听定位|三网定位|代查信息|社工库)"
)
_EXACT_SHORT_SPAM = frozenset({"各种账号", "微信号出售", "收微信号", "出微信号", "一单1结", "单1结"})

_SENDER_NAME_SPAM_RE = re.compile(
    r"(?:点头像|点我头像|头像联系|主页联系|简介联系|签名联系|看简介|看我简介|看签名|看我签名|看主页|看我主页|看煮叶|看竹页|"
    r"卡号商|一手号商|假钞|假币|盗u|假u|黑u|trx转u|包养|萝莉.*御姐|约炮|红单|稳台|跑分|代收|洗米|洗钱|广告代发)"
)

# ===== 新成员入群昵称/用户名高确定性广告规则（宁漏勿错，绝不对普通或随机英文名下手） =====
_JOIN_NAME_HARD_AD_RE = re.compile(
    r"(?:看片点我|呦女视频|强奸萝莉|学生自慰|母子小马|大学生包养|学生包养|全国包养|全城包养|"
    r"萝莉学生|萝莉御姐|包养|约炮|上门服务|外围女|嫩妹空降|丝足|"
    r"洗钱|洗米|洗资|微信代收|微信收米|干代收|招代收|跑分车队|微支码|"
    r"源头卡号商|卡号商|一手号商|微信红包车|红包转账车|保司法|"
    r"转u|盗u|假u|黑u|trx转u|0手续费|能量代发|红单推荐|足球红单|百家乐|稳台|"
    r"推广bc|专业引流|广告代发|飞机全行业|一比一假钞|假钞出售|假钞|半价烟|"
    r"点头像|点我头像|看简介|看我简介|看签名|看我签名|看主页|看我主页|看煮叶|看竹页|"
    r"日入\d|日赚\d|日争\d|一天\d{3,}|一天\d+千|一天\d+k|一天一万|兼职日结)"
)
_JOIN_NAME_URL_RE = re.compile(r"(?:https?://|t\.me/|telegram\.me/)", re.I)
_JOIN_NAME_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([A-Za-z][A-Za-z0-9_]{2,31})\b")
_JOIN_NAME_SPLIT_HINT_RE = re.compile(
    r"(?:包养|学生|萝莉|御姐|代收|洗钱|洗米|赚|日入|微支|头像|简介|签名|主页|约炮|假钞|转u|红单|引流|代发)"
)
# 仅针对 @username 中极其明确的中文黑灰产/赌博/色情拼音，不拦截随机英文字母
_JOIN_USERNAME_HARD_AD_RE = re.compile(
    r"(?:jiachao|baoyang|daishou|paofen|bocai|hongdan|kanpian|luoli|yuepao|daifa|yinliu|"
    r"zhuanyu|daou|heiu|kahaoshang|daobi|zuqiu\d{3,}|baijiale|xiumi|xiqian|shoumi)",
    re.I,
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


def _is_word_char(ch: str) -> bool:
    return (
        ("\u4e00" <= ch <= "\u9fff")
        or ("0" <= ch <= "9")
        or ("a" <= ch <= "z")
        or ("A" <= ch <= "Z")
    )


def _count_obfuscation_zero_width(raw: str) -> int:
    """统计用于规避过滤的异常零宽字符数，忽略复合 Emoji 内部正常的 ZWJ(U+200D) 连接符。"""
    if not raw:
        return 0
    count = 0
    length = len(raw)
    for match in _ZERO_WIDTH_OBFUS_RE.finditer(raw):
        if match.group(0) == "\u200d":
            idx = match.start()
            prev_ch = raw[idx - 1] if idx > 0 else ""
            next_ch = raw[idx + 1] if idx + 1 < length else ""
            if prev_ch and next_ch and not _is_word_char(prev_ch) and not _is_word_char(next_ch):
                continue
        count += 1
    return count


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


def evaluate_join_profile_spam(
    *,
    display_name: str = "",
    username: str = "",
    is_scam: bool = False,
    is_fake: bool = False,
    custom_blacklist: list[str] | None = None,
    custom_whitelist: list[str] | None = None,
) -> dict[str, Any]:
    """针对新入群成员的昵称与 @用户名 做高确定性广告判定（宁漏勿错，拿不准一律放行等发消息）。"""
    raw_name = str(display_name or "").strip()
    clean_username = str(username or "").strip().lstrip("@")
    norm_name = normalize_spam_text(raw_name)
    combined_raw = " ".join(part for part in (raw_name, f"@{clean_username}" if clean_username else "") if part).strip()
    combined_norm = normalize_spam_text(combined_raw)

    # 1) 自定义正常词白名单优先豁免
    wl_hit = _match_custom_patterns(combined_raw, combined_norm, custom_whitelist or [])
    if wl_hit:
        return {
            "is_spam": False,
            "score": 0.0,
            "category": "白名单放行",
            "reason": f"命中白名单：{wl_hit}",
            "reasons": [f"命中白名单：{wl_hit}"],
            "normalized_text": norm_name,
        }

    # 2) 自定义黑名单词条（对昵称或用户名命中即高确定性）
    bl_hit = _match_custom_patterns(combined_raw, combined_norm, custom_blacklist or [])
    if bl_hit:
        return {
            "is_spam": True,
            "score": 0.96,
            "category": "入群广告昵称",
            "reason": f"入群昵称/用户名命中黑名单：{bl_hit}",
            "reasons": [f"命中黑名单规则：{bl_hit}"],
            "normalized_text": norm_name,
        }

    reasons: list[str] = []
    score = 0.0
    category = "入群广告昵称"

    # 3) Telegram 官方标记的 Scam / Fake 账号
    if is_scam or is_fake:
        flag = "Scam" if is_scam else "Fake"
        score = max(score, 0.98)
        reasons.append(f"Telegram 官方标记为 {flag} 风险账号")

    # 4) 昵称命中明确硬广告词（已反混淆归一化）
    if norm_name and _JOIN_NAME_HARD_AD_RE.search(norm_name):
        score = max(score, 0.95)
        reasons.append("昵称包含明确广告/灰产引导词")
        if re.search(r"(?:看片|呦女|萝莉|包养|约炮|上门|外围|嫩妹|丝足|自慰)", norm_name):
            category = "色情引流昵称"
        elif re.search(r"(?:洗钱|洗米|洗资|代收|跑分|微支码|转u|盗u|假u|黑u|trx|假钞)", norm_name):
            category = "洗钱/欺诈昵称"
        elif re.search(r"(?:红单|百家乐|稳台|推广bc|引流|代发|卡号商|号商)", norm_name):
            category = "引流/黑产昵称"

    # 5) 昵称夹带外链（t.me / http）或夹带他人 @引流号（排除仅把自己的 @username 写进昵称）
    if raw_name and _JOIN_NAME_URL_RE.search(raw_name):
        score = max(score, 0.94)
        reasons.append("昵称夹带站外链接/群链")
    elif raw_name:
        mentions = _JOIN_NAME_MENTION_RE.findall(raw_name)
        foreign_mentions = [m for m in mentions if not clean_username or m.lower() != clean_username.lower()]
        if foreign_mentions:
            score = max(score, 0.93)
            reasons.append(f"昵称夹带引流账号 @{foreign_mentions[0]}")

    # 6) 昵称密集拆字穿插或零宽字符伪装 + 广告词根（如 大.学/生/bao/养. / 萝-莉-学-生-御-姐）
    if raw_name and len(raw_name) <= 60:
        sep_pairs = len(_SPLIT_SEP_PAIR_RE.findall(raw_name))
        if sep_pairs >= 3 and norm_name and _JOIN_NAME_SPLIT_HINT_RE.search(norm_name):
            score = max(score, 0.94)
            reasons.append(f"昵称密集拆字伪装({sep_pairs}处)")
        zw_count = _count_obfuscation_zero_width(raw_name)
        if zw_count >= 3 and norm_name and _JOIN_NAME_SPLIT_HINT_RE.search(norm_name):
            score = max(score, 0.92)
            reasons.append(f"昵称零宽字符伪装广告词({zw_count}处)")

    # 7) @username 本身包含极其明确的中文黑灰产/色情/赌博拼音
    if clean_username and _JOIN_USERNAME_HARD_AD_RE.search(clean_username):
        score = max(score, 0.92)
        reasons.append(f"用户名 @{clean_username} 含明确广告特征")

    is_spam = score >= 0.90
    return {
        "is_spam": is_spam,
        "score": round(min(1.0, score), 4),
        "category": category if is_spam else "正常入群",
        "reason": "；".join(reasons[:3]) if reasons else "昵称与用户名无明确广告特征",
        "reasons": reasons,
        "normalized_text": norm_name,
    }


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

    # 5) 赌博 / 推广 / 黑产卖号 / 违禁黑产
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

    if _ILLICIT_STRONG_RE.search(norm):
        score += 0.72
        reasons.append("违禁黑产/假钞/灰产强特征")
        category = category or "违禁黑产"

    # 6) 昵称/转发来源/外部引用来源/名片广告信号（普通无广告词名片不强行加分，避免误杀）
    if name_norm and _SENDER_NAME_SPAM_RE.search(name_norm):
        score += 0.45
        reasons.append("发送者昵称含广告引导")
        category = category or "广告引流"
    fwd_from_norm = normalize_spam_text(str(meta.get("forward_from_name") or ""))
    if fwd_from_norm and _SENDER_NAME_SPAM_RE.search(fwd_from_norm):
        score += 0.45
        reasons.append("转发来源名称含广告引导")
        category = category or "广告引流"
    ext_from_norm = normalize_spam_text(str(meta.get("external_reply_from") or ""))
    if ext_from_norm and _SENDER_NAME_SPAM_RE.search(ext_from_norm):
        score += 0.45
        reasons.append("外部引用来源名称含广告引导")
        category = category or "外部引用广告"
    if meta.get("contact_phone") or meta.get("contact_name"):
        contact_raw_name = str(meta.get("contact_name") or "").strip()
        contact_norm = normalize_spam_text(contact_raw_name)
        contact_has_ad = bool(
            contact_norm
            and (
                _SENDER_NAME_SPAM_RE.search(contact_norm)
                or _JOIN_NAME_HARD_AD_RE.search(contact_norm)
                or _MONEY_STRONG_RE.search(contact_norm)
                or _ADULT_STRONG_RE.search(contact_norm)
                or _GAMBLE_PROMO_STRONG_RE.search(contact_norm)
                or _ILLICIT_STRONG_RE.search(contact_norm)
            )
        ) or bool(
            contact_raw_name
            and (_JOIN_NAME_URL_RE.search(contact_raw_name) or _JOIN_NAME_MENTION_RE.search(contact_raw_name))
        )
        if contact_has_ad:
            if score < 0.65:
                score = 0.65
            reasons.append("名片含违规广告特征")
            category = category or "广告名片"

    # 7) 结构抗混淆放大器（正常聊天极少出现，与业务词叠加即可直推高置信度）
    if raw and _DIGIT_O_SPOOF_RE.search(raw):
        score += 0.45
        has_obfuscation = True
        reasons.append("数字中混入字母O仿冒0")

    zw_count = _count_obfuscation_zero_width(raw)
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
    # 先剥离 URL 再切字符 N-gram，避免随机邀请码哈希污染英文字母切片，同时保留 __has_link__ 结构特征
    norm = normalize_spam_text(_ML_URL_STRIP_RE.sub(" ", raw))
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
    if _count_obfuscation_zero_width(raw) >= 3:
        _add("__zw_obfus__")
    if raw and len(raw) <= 45 and len(_SPLIT_SEP_PAIR_RE.findall(raw)) >= 2:
        _add("__split_cjk__")
    if has_links or (raw and _URL_MENTION_RE.search(raw)):
        _add("__has_link__")
    return feats


def parse_external_corpus_text(raw_content: str, *, default_source: str = "imported") -> list[dict[str, str]]:
    """解析外部导入的 CSV / JSONL 垃圾广告语料（支持 label=1/0 或 spam/ham），自动去噪与兼容脏行。"""
    text = str(raw_content or "").lstrip("\ufeff").strip()
    if not text:
        return []
    lines = text.splitlines()
    records: list[dict[str, str]] = []
    # 优先检测 JSONL
    if lines[0].lstrip().startswith("{"):
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except (TypeError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            raw_lbl = str(obj.get("label", obj.get("is_spam", ""))).strip().lower()
            raw_txt = str(obj.get("text", obj.get("content", obj.get("message", ""))) or "").strip()
            if not raw_txt:
                continue
            if raw_lbl in {"1", "true", "spam", "ad", "spam_banned"}:
                label = "spam"
            elif raw_lbl in {"0", "false", "ham", "normal", "clean"}:
                label = "ham"
            else:
                continue
            records.append(
                {
                    "label": label,
                    "text": raw_txt[:2000],
                    "source": str(obj.get("source") or default_source).strip()[:80],
                }
            )
        return records

    # CSV 解析（支持 label,text 或 text,label）
    reader = csv.reader(lines)
    header = next(reader, None)
    if header is None:
        return []
    lowered = [str(col or "").strip().lower() for col in header]
    has_header = any(col in {"label", "is_spam", "spam", "class", "text", "content", "message"} for col in lowered)
    label_idx = 0
    text_idx = 1
    if has_header:
        for idx, col in enumerate(lowered):
            if col in {"label", "is_spam", "spam", "class", "target"}:
                label_idx = idx
            elif col in {"text", "content", "message"}:
                text_idx = idx
        rows_iter: Any = reader
    else:
        rows_iter = [header, *list(reader)]

    for row in rows_iter:
        if not row:
            continue
        raw_lbl = ""
        raw_txt = ""
        if len(row) >= 2 and label_idx < len(row) and text_idx < len(row):
            raw_lbl = str(row[label_idx] or "").strip().lower()
            if text_idx == len(row) - 1 or label_idx == 0:
                raw_txt = ",".join(row[text_idx:] if label_idx == 0 else [row[text_idx]]).strip()
            else:
                raw_txt = str(row[text_idx] or "").strip()
        elif len(row) == 1 and len(row[0]) > 2 and row[0][0] in {"0", "1"}:
            # 兼容缺失逗号的脏行，如: 1"广告正文"
            raw_lbl = row[0][0]
            raw_txt = row[0][1:].strip().strip('"')
        if not raw_txt:
            continue
        if raw_lbl in {"1", "true", "spam", "ad", "spam_banned"}:
            label = "spam"
        elif raw_lbl in {"0", "false", "ham", "normal", "clean"}:
            label = "ham"
        else:
            continue
        records.append({"label": label, "text": raw_txt[:2000], "source": default_source})
    return records


def load_external_corpus_jsonl(path: Path | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按需读取本地运行时外部语料文件；文件不存在时直接返回空列表（零开销）。"""
    if path is None or not path.exists():
        return [], []
    spam_rows: list[dict[str, Any]] = []
    ham_rows: list[dict[str, Any]] = []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    for item in parse_external_corpus_text(raw, default_source="external"):
        if item["label"] == "spam":
            spam_rows.append({"text": item["text"], "weight": 1})
        else:
            ham_rows.append({"text": item["text"], "weight": 1})
    return spam_rows, ham_rows


def save_external_corpus_jsonl(path: Path, records: list[dict[str, str]]) -> tuple[int, int]:
    """将去重后的外部语料以紧凑 JSONL 写入运行数据目录，返回 (spam_count, ham_count)。"""
    seen: set[tuple[str, str]] = set()
    lines: list[str] = []
    spam_cnt = 0
    ham_cnt = 0
    for item in records:
        lbl = "spam" if item.get("label") == "spam" else "ham"
        txt = str(item.get("text") or "").strip()[:2000]
        if not txt:
            continue
        norm = normalize_spam_text(txt)
        key = (lbl, norm or txt)
        if key in seen:
            continue
        seen.add(key)
        if lbl == "spam":
            spam_cnt += 1
        else:
            ham_cnt += 1
        lines.append(
            json.dumps(
                {"label": lbl, "text": txt, "source": str(item.get("source") or "imported")[:80]},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    atomic_write_text(path, ("\n".join(lines) + ("\n" if lines else "")))
    return spam_cnt, ham_cnt


class LocalSpamBayesModel:
    """纯 Python 字符 N-gram 朴素贝叶斯自学习分类器（无任何外部依赖，毫秒级训练与推理）。"""

    def __init__(self, model_path: Path | None = None) -> None:
        self.model_path = model_path
        self.trained_at: str = ""
        self.spam_docs: int = 0
        self.ham_docs: int = 0
        self.fp_docs: int = 0
        self.external_spam_docs: int = 0
        self.external_ham_docs: int = 0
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
            "external_spam_docs": self.external_spam_docs,
            "external_ham_docs": self.external_ham_docs,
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
        *,
        external_spam_count: int = 0,
        external_ham_count: int = 0,
    ) -> dict[str, Any]:
        spam_counter: Counter[str] = Counter()
        ham_counter: Counter[str] = Counter()
        seen_spam: set[str] = set()
        seen_ham: set[str] = set()
        fp_norms: set[str] = {
            normalize_spam_text(str(raw_fp or ""))
            for raw_fp in (false_positive_texts or [])
            if str(raw_fp or "").strip()
        }
        fp_norms.discard("")
        spam_doc_count = 0
        ham_doc_count = 0
        fp_doc_count = 0

        for item in spam_samples:
            raw = str(item.get("text") or "").strip()
            if not raw:
                continue
            norm = normalize_spam_text(raw)
            if not norm or norm in seen_spam or norm in fp_norms:
                continue
            seen_spam.add(norm)
            feats = extract_local_ml_features(
                raw,
                sender_name=str(item.get("sender_name") or item.get("target_name") or ""),
                has_links=bool(item.get("extracted_links")),
            )
            if not feats:
                continue
            weight = max(1, min(10, int(item.get("weight") or 1)))
            spam_doc_count += 1
            for f in feats:
                spam_counter[f] += weight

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
            weight = max(1, min(10, int(item.get("weight") or 1)))
            ham_doc_count += 1
            for f in feats:
                ham_counter[f] += weight

        # 管理员标记的误判记录给予 8 倍正常负样本权重，确保点一次误判立刻压制外部/本地同类模式
        for raw_fp in (false_positive_texts or []):
            raw = str(raw_fp or "").strip()
            if not raw:
                continue
            feats = extract_local_ml_features(raw)
            if not feats:
                continue
            fp_doc_count += 1
            ham_doc_count += 1
            for f in feats:
                ham_counter[f] += 8

        # 当样本量较大时裁剪只出现 1 次的极低频特征，既保持精度又把模型体积压在 1MB 以内
        min_freq = 2 if (spam_doc_count + ham_doc_count) >= 1000 else 1
        kept_tokens: set[str] = set()
        for tok, cnt in spam_counter.items():
            if cnt >= min_freq or tok.startswith("__"):
                kept_tokens.add(tok)
        for tok, cnt in ham_counter.items():
            if cnt >= max(2, min_freq) or tok in kept_tokens:
                kept_tokens.add(tok)

        self.spam_counts = {tok: int(spam_counter[tok]) for tok in kept_tokens if spam_counter[tok] > 0}
        self.ham_counts = {tok: int(ham_counter[tok]) for tok in kept_tokens if ham_counter[tok] > 0}
        self.vocab_size = len(kept_tokens)
        self.spam_token_total = sum(self.spam_counts.values())
        self.ham_token_total = sum(self.ham_counts.values())
        self.spam_docs = spam_doc_count
        self.ham_docs = ham_doc_count
        self.fp_docs = fp_doc_count
        self.external_spam_docs = max(0, int(external_spam_count))
        self.external_ham_docs = max(0, int(external_ham_count))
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

        raw = str(raw_text or "").strip()
        cleaned_norm = normalize_spam_text(_ML_URL_STRIP_RE.sub(" ", raw))
        cjk_count = len(_CJK_CHAR_RE.findall(cleaned_norm))
        has_struct = any(tok.startswith("__") for tok in feats)
        # 无结构异常信号时，极短文本（< 4 字）与纯非中文文本（如 OKK！/yyds/版本号）不单独由中文 N-gram 模型出分
        if not has_struct and (len(cleaned_norm) < 4 or cjk_count == 0):
            return {"prob": 0.0, "matched_features": [], "contribution": 0.0}

        alpha = 1.0
        denom_spam = float(self.spam_token_total) + alpha * float(self.vocab_size)
        denom_ham = float(self.ham_token_total) + alpha * float(self.vocab_size)
        # 略偏保守的先验（防止正常群聊短句误判）
        log_odds = -1.2
        matched_spam_feats: list[tuple[float, str]] = []
        observed_in_vocab = 0
        cjk_observed_in_vocab = 0

        for tok in feats:
            sc = self.spam_counts.get(tok, 0)
            hc = self.ham_counts.get(tok, 0)
            if sc == 0 and hc == 0:
                continue
            observed_in_vocab += 1
            if _CJK_CHAR_RE.search(tok):
                cjk_observed_in_vocab += 1
            p_spam = (float(sc) + alpha) / denom_spam
            p_ham = (float(hc) + alpha) / denom_ham
            llr = math.log(p_spam / p_ham)
            log_odds += llr
            if llr > 0.8 and sc >= 1:
                matched_spam_feats.append((llr, tok))

        if observed_in_vocab < 2:
            return {"prob": 0.0, "matched_features": [], "contribution": 0.0}
        if not has_struct and cjk_observed_in_vocab == 0 and observed_in_vocab < 6:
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
            "version": 2,
            "trained_at": self.trained_at,
            "spam_docs": self.spam_docs,
            "ham_docs": self.ham_docs,
            "fp_docs": self.fp_docs,
            "external_spam_docs": self.external_spam_docs,
            "external_ham_docs": self.external_ham_docs,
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
        self.external_spam_docs = int(data.get("external_spam_docs") or 0)
        self.external_ham_docs = int(data.get("external_ham_docs") or 0)
        self.vocab_size = int(data.get("vocab_size") or 0)
        self.spam_token_total = int(data.get("spam_token_total") or 0)
        self.ham_token_total = int(data.get("ham_token_total") or 0)
        sc = data.get("spam_counts")
        hc = data.get("ham_counts")
        self.spam_counts = {str(k): int(v) for k, v in sc.items()} if isinstance(sc, dict) else {}
        self.ham_counts = {str(k): int(v) for k, v in hc.items()} if isinstance(hc, dict) else {}
        self.top_spam_tokens = [str(x) for x in (data.get("top_spam_tokens") or [])]
        return self.is_ready
