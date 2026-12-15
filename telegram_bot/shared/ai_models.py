"""AI 服务模型列表拉取工具。

统一适配 OpenAI / OpenAI-Compatible / xAI-Compatible 与 Claude / Anthropic 协议的
模型列表接口，复用系统代理设置与 URL 安全校验，并将常见上游异常转为清晰中文提示。
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from telegram_bot.shared.ai_messages import is_anthropic_provider
from telegram_bot.shared.net import ensure_http_url, urlopen_with_proxy

_XAI_PROVIDER_TYPES = frozenset({"xai", "xai-compatible", "xai-imagine", "grok-imagine"})
_DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
_DEFAULT_XAI_BASE_URL = "https://api.x.ai/v1"
_ANTHROPIC_VERSION = "2023-06-01"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_MAX_MODELS = 2000
_MAX_ANTHROPIC_PAGES = 3
_STRIP_ENDPOINT_SUFFIXES = (
    "/chat/completions",
    "/responses",
    "/messages",
    "/images/generations",
    "/images/edits",
)


def default_base_url_for_provider(provider_type: str | None) -> str:
    normalized = str(provider_type or "openai").strip().lower()
    if is_anthropic_provider(normalized):
        return _DEFAULT_ANTHROPIC_BASE_URL
    if normalized in _XAI_PROVIDER_TYPES:
        return _DEFAULT_XAI_BASE_URL
    return _DEFAULT_OPENAI_BASE_URL


def normalize_provider_base_url(base_url: str | None, provider_type: str | None) -> tuple[str, bool]:
    """规整服务地址，返回 (base_url, used_default)。"""
    raw = str(base_url or "").strip()
    if not raw:
        return default_base_url_for_provider(provider_type), True

    cleaned = raw.rstrip("/")
    lowered = cleaned.lower()
    for suffix in _STRIP_ENDPOINT_SUFFIXES:
        if lowered.endswith(suffix):
            cleaned = cleaned[: -len(suffix)].rstrip("/")
            break
    try:
        safe = ensure_http_url(cleaned)
    except ValueError as exc:
        raise ValueError("服务地址格式无效，请填写以 http:// 或 https:// 开头的完整 URL。") from exc
    return safe.rstrip("/"), False


def build_models_candidate_urls(base_url: str, provider_type: str | None) -> list[str]:
    """根据提供商类型构造候选模型列表端点（优先标准路径，必要时回退）。"""
    cleaned = base_url.rstrip("/")
    lowered = cleaned.lower()
    if lowered.endswith("/models"):
        return [cleaned]

    if is_anthropic_provider(provider_type):
        if lowered.endswith("/v1"):
            return [f"{cleaned}/models"]
        return [f"{cleaned}/v1/models", f"{cleaned}/models"]

    candidates = [f"{cleaned}/models"]
    if not lowered.endswith("/v1"):
        candidates.append(f"{cleaned}/v1/models")
    return candidates


def parse_models_payload(payload: Any) -> list[dict[str, str]]:
    """兼容 OpenAI / Anthropic / Gemini-兼容 / 自定义数组等多种模型列表返回格式。"""
    raw_items: Any = None
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        for key in ("data", "models", "items", "result"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                raw_items = candidate
                break

    if not isinstance(raw_items, list):
        raise ValueError("上游返回的数据格式无法识别，未找到模型列表字段。")

    seen: set[str] = set()
    models: list[dict[str, str]] = []
    for item in raw_items:
        model_id = ""
        display_name = ""
        owned_by = ""
        if isinstance(item, str):
            model_id = item.strip()
        elif isinstance(item, dict):
            raw_id = item.get("id")
            if raw_id is None:
                raw_id = item.get("model") or item.get("name")
            model_id = str(raw_id or "").strip()
            if model_id.startswith("models/") and not item.get("id"):
                model_id = model_id[len("models/") :].strip()
            raw_display = item.get("display_name") or item.get("displayName") or ""
            display_name = str(raw_display).strip()
            if not display_name and item.get("name") and str(item.get("name")).strip() != model_id:
                name_val = str(item.get("name")).strip()
                if not name_val.startswith("models/"):
                    display_name = name_val
            raw_owner = item.get("owned_by") or item.get("owner") or item.get("provider") or ""
            owned_by = str(raw_owner).strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        entry: dict[str, str] = {"id": model_id}
        if display_name and display_name != model_id:
            entry["display_name"] = display_name
        if owned_by:
            entry["owned_by"] = owned_by
        models.append(entry)
        if len(models) >= _MAX_MODELS:
            break

    models.sort(key=lambda item: item["id"].lower())
    return models


def fetch_ai_models(
    *,
    provider_type: str = "openai",
    base_url: str = "",
    api_key: str = "",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """从指定 AI 服务拉取可用模型列表，返回结构化结果。"""
    normalized_type = str(provider_type or "openai").strip().lower() or "openai"
    try:
        resolved_base, used_default = normalize_provider_base_url(base_url, normalized_type)
    except ValueError as exc:
        return {"ok": False, "models": [], "count": 0, "error": str(exc)}
    cleaned_key = str(api_key or "").strip()

    if used_default and not cleaned_key:
        return {
            "ok": False,
            "models": [],
            "count": 0,
            "error": "请先填写 API Key 后再拉取模型列表。",
        }

    is_anthropic = is_anthropic_provider(normalized_type)
    candidate_urls = build_models_candidate_urls(resolved_base, normalized_type)

    last_error = "拉取模型列表失败，请检查服务地址和 API Key。"
    for index, endpoint in enumerate(candidate_urls):
        has_next = index + 1 < len(candidate_urls)
        try:
            models = (
                _fetch_anthropic_models(
                    endpoint,
                    api_key=cleaned_key,
                    allow_bearer_fallback=not used_default,
                    timeout=timeout,
                )
                if is_anthropic
                else _fetch_openai_models(endpoint, api_key=cleaned_key, timeout=timeout)
            )
        except _EndpointFallbackError as exc:
            last_error = _redact_secret(str(exc), cleaned_key)
            if has_next:
                continue
            return {"ok": False, "models": [], "count": 0, "error": last_error}
        except _FetchModelsError as exc:
            return {"ok": False, "models": [], "count": 0, "error": _redact_secret(str(exc), cleaned_key)}

        if not models:
            return {
                "ok": False,
                "models": [],
                "count": 0,
                "endpoint": endpoint,
                "error": "接口已连通，但上游返回了空模型列表，请检查 Key 权限或手动输入模型名。",
            }
        return {
            "ok": True,
            "models": models,
            "count": len(models),
            "endpoint": endpoint,
        }

    return {"ok": False, "models": [], "count": 0, "error": last_error}


class _FetchModelsError(RuntimeError):
    """致命或明确原因的拉取失败，无需继续尝试其他路径。"""


class _EndpointFallbackError(_FetchModelsError):
    """端点不存在或非 JSON（如缺少 /v1 前缀），可尝试下一个候选路径。"""


def _fetch_openai_models(endpoint: str, *, api_key: str, timeout: float) -> list[dict[str, str]]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "Telebot/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = _request_json(endpoint, headers=headers, timeout=timeout)
    try:
        return parse_models_payload(payload)
    except ValueError as exc:
        raise _EndpointFallbackError(str(exc)) from exc


def _fetch_anthropic_models(
    endpoint: str,
    *,
    api_key: str,
    allow_bearer_fallback: bool,
    timeout: float,
) -> list[dict[str, str]]:
    primary_headers: dict[str, str] = {
        "Accept": "application/json",
        "anthropic-version": _ANTHROPIC_VERSION,
        "User-Agent": "Telebot/1.0",
    }
    if api_key:
        primary_headers["x-api-key"] = api_key

    headers_to_use = primary_headers
    all_items: list[Any] = []
    after_id = ""

    for page in range(_MAX_ANTHROPIC_PAGES):
        page_url = _with_query_params(endpoint, limit="1000", after_id=after_id or None)
        try:
            payload = _request_json(page_url, headers=headers_to_use, timeout=timeout)
        except _AuthModelsError:
            if page == 0 and allow_bearer_fallback and api_key and "x-api-key" in headers_to_use:
                headers_to_use = {
                    "Accept": "application/json",
                    "anthropic-version": _ANTHROPIC_VERSION,
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": "Telebot/1.0",
                }
                payload = _request_json(page_url, headers=headers_to_use, timeout=timeout)
            else:
                raise

        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            all_items.extend(payload["data"])
            has_more = bool(payload.get("has_more"))
            last_id = str(payload.get("last_id") or "").strip()
            if not has_more or not last_id or last_id == after_id or len(all_items) >= _MAX_MODELS:
                break
            after_id = last_id
        else:
            try:
                return parse_models_payload(payload)
            except ValueError as exc:
                raise _EndpointFallbackError(str(exc)) from exc

    return parse_models_payload({"data": all_items})


class _AuthModelsError(_FetchModelsError):
    """鉴权失败（HTTP 401/403）。"""


def _with_query_params(url: str, **params: str | None) -> str:
    parsed = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=False))
    for key, value in params.items():
        if value:
            query[key] = value
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(query), parsed.fragment)
    )


def _request_json(url: str, *, headers: dict[str, str], timeout: float) -> Any:
    safe_url = ensure_http_url(url)
    request = urllib.request.Request(safe_url, headers=headers, method="GET")
    try:
        with urlopen_with_proxy(request, timeout=timeout) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = _extract_http_error_detail(exc)
        code = int(getattr(exc, "code", 0) or 0)
        if code in (401, 403):
            msg = f"鉴权失败（HTTP {code}），请检查 API Key 是否有效或是否有权限拉取模型列表。"
            if detail:
                msg = f"{msg}（{detail}）"
            raise _AuthModelsError(msg) from exc
        if code in (404, 405):
            raise _EndpointFallbackError(
                f"该服务地址未找到模型列表接口（HTTP {code}），请检查 URL（通常需包含 /v1）或手动输入模型名。"
            ) from exc
        if code == 429:
            raise _FetchModelsError("上游接口请求过于频繁（HTTP 429），请稍后再试。") from exc
        if 500 <= code < 600:
            raise _FetchModelsError(f"上游服务暂时异常（HTTP {code}），请稍后再试。") from exc
        suffix = f"：{detail}" if detail else ""
        raise _FetchModelsError(f"拉取模型失败（HTTP {code}）{suffix}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise _FetchModelsError("连接 AI 服务超时，请检查 URL、网络连通性或系统代理设置。") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise _FetchModelsError("连接 AI 服务超时，请检查 URL、网络连通性或系统代理设置。") from exc
        raise _FetchModelsError(f"无法连接 AI 服务：{reason}") from exc
    except Exception as exc:
        if "timeout" in type(exc).__name__.lower():
            raise _FetchModelsError("连接 AI 服务超时，请检查 URL、网络连通性或系统代理设置。") from exc
        raise _FetchModelsError(f"拉取模型失败：{exc}") from exc

    if len(raw) > _MAX_RESPONSE_BYTES:
        raise _FetchModelsError("上游返回的模型列表体积过大，已中止解析。")
    try:
        text = raw.decode("utf-8", errors="replace").strip()
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise _EndpointFallbackError(
            "上游返回的不是有效 JSON（可能 URL 路径不正确），请检查 URL 或手动输入模型名。"
        ) from exc


def _redact_secret(text: str, secret: str) -> str:
    if not secret or secret not in text:
        return text
    return text.replace(secret, "***")


def _extract_http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read(4096)
    except Exception:
        return ""
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or "").strip()
            if msg:
                return msg[:160]
        elif isinstance(err, str) and err.strip():
            return err.strip()[:160]
        msg = str(parsed.get("message") or parsed.get("detail") or "").strip()
        if msg:
            return msg[:160]
    return ""
