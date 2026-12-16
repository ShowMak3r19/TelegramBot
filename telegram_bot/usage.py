from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from telegram_bot.shared.ai_responses import extract_usage_counts

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _ParsedUsageRow:
    ts: float
    year: int
    day_bucket: str
    md_bucket: str
    hm_bucket: str
    success: bool
    model: str
    feature: str
    latency_ms: int
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_tokens: int
    reasoning_tokens: int


class _UsageFileCache:
    """增量缓存 ai_usage.jsonl 解析结果，避免每次查询重读整文件。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[int, int, int, list[_ParsedUsageRow]]] = {}

    def load(self, path: Path, fallback_now: float) -> list[_ParsedUsageRow]:
        try:
            stat = path.stat()
        except OSError:
            return []
        key = str(path.resolve())
        ino = int(getattr(stat, "st_ino", 0))
        size = int(stat.st_size)
        mtime_ns = int(stat.st_mtime_ns)

        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                c_ino, c_size, c_mtime_ns, c_rows = cached
                if c_ino == ino and c_size == size and c_mtime_ns == mtime_ns:
                    return list(c_rows)
                if c_ino == ino and size > c_size:
                    appended = _parse_usage_lines(path, fallback_now, start_offset=c_size)
                    merged = [*c_rows, *appended]
                    self._entries[key] = (ino, size, mtime_ns, merged)
                    return list(merged)

        rows = _parse_usage_lines(path, fallback_now, start_offset=0)
        with self._lock:
            if len(self._entries) >= 8:
                self._entries.clear()
            self._entries[key] = (ino, size, mtime_ns, rows)
        return list(rows)


_USAGE_CACHE = _UsageFileCache()


def _parse_usage_lines(path: Path, fallback_now: float, *, start_offset: int = 0) -> list[_ParsedUsageRow]:
    rows: list[_ParsedUsageRow] = []
    with path.open("rb") as fp:
        if start_offset > 0:
            fp.seek(start_offset)
        for raw_line in fp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            ts = float(item.get("ts") or fallback_now)
            lt = time.localtime(ts)
            input_tokens = _int(item.get("input_tokens") or item.get("prompt_tokens"))
            output_tokens = _int(item.get("output_tokens") or item.get("completion_tokens"))
            total_tokens = _int(item.get("total_tokens")) or input_tokens + output_tokens
            rows.append(
                _ParsedUsageRow(
                    ts=ts,
                    year=lt.tm_year,
                    day_bucket=f"{lt.tm_year:04d}-{lt.tm_mon:02d}-{lt.tm_mday:02d}",
                    md_bucket=f"{lt.tm_mon:02d}-{lt.tm_mday:02d}",
                    hm_bucket=f"{lt.tm_hour:02d}:{lt.tm_min:02d}",
                    success=bool(item.get("success", True)),
                    model=str(item.get("model") or "unknown"),
                    feature=str(item.get("feature") or "unknown"),
                    latency_ms=_int(item.get("latency_ms")),
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=total_tokens,
                    cached_tokens=_int(item.get("cached_tokens")),
                    reasoning_tokens=_int(item.get("reasoning_tokens")),
                )
            )
    return rows


def build_ai_usage_stats(path: Path, range_key: str = "today") -> dict[str, Any]:
    normalized = range_key if range_key in {"today", "7d", "30d", "all"} else "today"
    now = time.time()
    start_ts = _range_start(normalized, now)
    all_rows = _USAGE_CACHE.load(path, now)
    items = [row for row in all_rows if start_ts is None or row.ts >= start_ts]

    summary = {
        "requests": 0,
        "success": 0,
        "failed": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "total_latency_ms": 0,
        "avg_latency_ms": 0,
        "success_rate": 0,
        "rpm": 0,
        "tpm": 0,
    }
    models: dict[str, dict[str, Any]] = {}
    features: dict[str, dict[str, Any]] = {}
    series: dict[str, dict[str, Any]] = {}

    effective_start = start_ts
    if effective_start is None and items:
        effective_start = min(item.ts for item in items)
    span_years = len({item.year for item in items}) > 1 if items else False
    include_year = span_years or normalized == "all"

    for item in items:
        bucket_key = (
            item.hm_bucket
            if normalized == "today"
            else (item.day_bucket if include_year else item.md_bucket)
        )

        _add_row(
            summary,
            item.success,
            item.latency_ms,
            item.input_tokens,
            item.output_tokens,
            item.total_tokens,
            item.cached_tokens,
            item.reasoning_tokens,
        )
        _add_row(
            models.setdefault(item.model, _empty_row({"model": item.model})),
            item.success,
            item.latency_ms,
            item.input_tokens,
            item.output_tokens,
            item.total_tokens,
            item.cached_tokens,
            item.reasoning_tokens,
        )
        _add_row(
            features.setdefault(item.feature, _empty_row({"feature": item.feature})),
            item.success,
            item.latency_ms,
            item.input_tokens,
            item.output_tokens,
            item.total_tokens,
            item.cached_tokens,
            item.reasoning_tokens,
        )
        bucket = series.setdefault(bucket_key, {"bucket": bucket_key, "requests": 0, "total_tokens": 0})
        bucket["requests"] += 1
        bucket["total_tokens"] += item.total_tokens

    _finish_row(summary, now, effective_start)
    for row in models.values():
        _finish_row(row, now, effective_start)
    for row in features.values():
        _finish_row(row, now, effective_start)

    return {
        "range": normalized,
        "summary": summary,
        "series": sorted(series.values(), key=lambda row: row["bucket"]),
        "models": sorted(models.values(), key=lambda row: row["total_tokens"], reverse=True),
        "features": sorted(features.values(), key=lambda row: row["total_tokens"], reverse=True),
    }


def _empty_row(extra: dict[str, Any]) -> dict[str, Any]:
    row = {
        "requests": 0,
        "success": 0,
        "failed": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "total_latency_ms": 0,
        "avg_latency_ms": 0,
        "success_rate": 0,
        "rpm": 0,
        "tpm": 0,
    }
    row.update(extra)
    return row


def _add_row(
    row: dict[str, Any],
    success: bool,
    latency: int,
    input_tokens: int,
    output_tokens: int,
    total_tokens: int,
    cached_tokens: int,
    reasoning_tokens: int,
) -> None:
    row["requests"] += 1
    row["success" if success else "failed"] += 1
    row["input_tokens"] += input_tokens
    row["output_tokens"] += output_tokens
    row["total_tokens"] += total_tokens
    row["cached_tokens"] += cached_tokens
    row["reasoning_tokens"] += reasoning_tokens
    row["total_latency_ms"] += latency


def _finish_row(row: dict[str, Any], now: float, start_ts: float | None) -> None:
    requests = max(int(row.get("requests") or 0), 0)
    if requests:
        row["avg_latency_ms"] = round(row["total_latency_ms"] / requests)
        row["success_rate"] = round((row["success"] / requests) * 100, 1)
    minutes = max(((now - (start_ts or now)) / 60), 1)
    row["rpm"] = round(row["requests"] / minutes, 2)
    row["tpm"] = round(row["total_tokens"] / minutes, 2)


def _range_start(range_key: str, now: float) -> float | None:
    if range_key == "today":
        local = time.localtime(now)
        return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, local.tm_wday, local.tm_yday, local.tm_isdst))
    if range_key == "7d":
        return now - 7 * 86400
    if range_key == "30d":
        return now - 30 * 86400
    return None


def _bucket_key(ts: float, range_key: str, *, include_year: bool = False) -> str:
    if range_key == "today":
        fmt = "%H:%M"
    elif include_year:
        fmt = "%Y-%m-%d"
    else:
        fmt = "%m-%d"
    return time.strftime(fmt, time.localtime(ts))


def record_ai_usage(
    usage_path: Path,
    *,
    feature: str,
    provider: str,
    model: str,
    success: bool,
    started_at: float,
    source: Any = None,
    error: str = "",
) -> None:
    """统一追加一条 AI 调用统计记录到 ai_usage.jsonl。"""
    now = time.time()
    record: dict[str, Any] = {
        "ts": now,
        "iso_time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
        "day": time.strftime("%Y-%m-%d", time.localtime(now)),
        "feature": feature or "unknown",
        "provider": provider or "unknown",
        "model": model or "unknown",
        "success": bool(success),
        "latency_ms": int(max(0, (time.monotonic() - started_at) * 1000)),
        **extract_usage_counts(source),
    }
    if error:
        record["error"] = str(error)[:800]
    try:
        usage_path.parent.mkdir(parents=True, exist_ok=True)
        with usage_path.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    except OSError:
        logger.exception("Failed to write AI usage stats: feature=%s", feature or "unknown")


def _int(value: Any) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0
