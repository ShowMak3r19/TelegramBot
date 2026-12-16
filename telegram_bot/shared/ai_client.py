"""统一三协议（OpenAI Responses / Chat Completions / Anthropic Messages）AI 调用层。

集中封装：
1. 协议识别与服务展示名；
2. 统一消息/多模态图片负载构造（不传递 temperature 或 text.verbosity）；
3. 思考强度参数下发与上游拒收时的自动剥离降级重试；
4. 响应正文、思考摘要、参考来源、截断状态与 Token 用量统一解析。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from telegram_bot.config import AIProviderConfig
from telegram_bot.shared.ai_messages import (
    aclose_anthropic,
    anthropic_create_message,
    anthropic_image_block,
    build_openai_chat_messages,
    collect_anthropic_text_and_sources,
    collect_anthropic_thinking,
    collect_chat_completions_reasoning,
    collect_chat_completions_text_and_sources,
    is_anthropic_provider,
    is_chat_completions_provider,
    make_async_anthropic_client,
    map_anthropic_effort,
)
from telegram_bot.shared.ai_responses import (
    AsyncOpenAI as _DEFAULT_ASYNC_OPENAI,
    acquire_async_openai_client,
    build_token_stats,
    collect_reasoning_summary,
    collect_response_text_and_sources,
    extract_usage_counts,
    release_async_openai_client,
)
from telegram_bot.shared.telegram_io import obj_get, truncate_text

logger = logging.getLogger(__name__)

_UNSET = object()


@dataclass(frozen=True, slots=True)
class AIInvokeResult:
    protocol: str
    model: str
    text: str
    reasoning: str
    sources: list[tuple[str, str]]
    truncated: bool
    truncation_reason: str
    usage: dict[str, int]
    token_stats: str
    raw_response: Any


def resolve_ai_protocol(provider_type: str | None) -> str:
    if is_anthropic_provider(provider_type):
        return "messages"
    if is_chat_completions_provider(provider_type):
        return "chat_completions"
    return "responses"


def ai_service_label(provider_type: str | None) -> str:
    protocol = resolve_ai_protocol(provider_type)
    if protocol == "messages":
        return "Anthropic Messages"
    if protocol == "chat_completions":
        return "OpenAI Chat Completions"
    return "OpenAI Responses"


def normalize_reasoning_effort(reasoning_effort: str | None) -> str:
    value = str(reasoning_effort or "").strip().lower()
    if not value or value == "none":
        return ""
    return value


def should_retry_without_reasoning_param(exc: Exception) -> bool:
    """判断异常是否由上游或 SDK 不支持思考强度参数引起。"""
    if isinstance(exc, TypeError):
        lower = str(exc).lower()
        return any(k in lower for k in ("reasoning", "thinking", "output_config", "unexpected keyword"))
    status_code = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if status_code in (400, 422) or "400" in text or "422" in text:
        return any(
            marker in text
            for marker in (
                "reasoning",
                "effort",
                "thinking",
                "output_config",
                "unknown parameter",
                "unrecognized",
                "unsupported",
                "invalid_request",
                "extra_forbidden",
                "not permitted",
            )
        )
    return False


def inspect_ai_truncation(response: Any, protocol: str) -> tuple[bool, str]:
    if response is None:
        return False, ""
    if protocol == "messages":
        stop_reason = str(obj_get(response, "stop_reason", "") or "").strip().lower()
        return stop_reason == "max_tokens", stop_reason
    if protocol == "chat_completions":
        choices = obj_get(response, "choices", []) or []
        finish_reason = str(obj_get(choices[0] if choices else {}, "finish_reason", "") or "").strip().lower()
        return finish_reason in {"length", "max_tokens"}, finish_reason
    status = str(obj_get(response, "status", "") or "").strip().lower()
    incomplete = obj_get(response, "incomplete_details", {}) or {}
    reason = str(obj_get(incomplete, "reason", "") or "").strip().lower()
    return (status == "incomplete" or reason in {"max_output_tokens", "max_tokens"}), reason


def parse_ai_response(response: Any, protocol: str, model: str) -> AIInvokeResult:
    if protocol == "messages":
        text, sources = collect_anthropic_text_and_sources(response)
        reasoning = collect_anthropic_thinking(response)
    elif protocol == "chat_completions":
        text, sources = collect_chat_completions_text_and_sources(response)
        reasoning = collect_chat_completions_reasoning(response)
    else:
        text, sources = collect_response_text_and_sources(response)
        reasoning = collect_reasoning_summary(response)
    truncated, truncation_reason = inspect_ai_truncation(response, protocol)
    return AIInvokeResult(
        protocol=protocol,
        model=model,
        text=text,
        reasoning=reasoning,
        sources=sources,
        truncated=truncated,
        truncation_reason=truncation_reason,
        usage=extract_usage_counts(response),
        token_stats=build_token_stats(response),
        raw_response=response,
    )


def build_responses_input(
    prompt: str,
    *,
    developer_prompt: str = "",
    system_prompt: str = "",
    image_inputs: list[dict[str, str]] | None = None,
    image_detail: str = "original",
    label_images: bool = True,
    structured_user_content: bool = False,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if developer_prompt.strip():
        items.append({"role": "developer", "content": developer_prompt.strip()})
    if system_prompt.strip():
        items.append({"role": "system", "content": system_prompt.strip()})

    images = list(image_inputs or [])
    if not images and not structured_user_content:
        items.append({"role": "user", "content": prompt})
        return items

    user_content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
    for index, image_input in enumerate(images, start=1):
        image_url = image_input.get("url", "")
        if not image_url:
            continue
        if label_images:
            label = image_input.get("label") or f"图{index}"
            user_content.append({"type": "input_text", "text": f"{label}如下。用户如果提到图{index}，请按这个顺序对应。"})
        image_part: dict[str, Any] = {"type": "input_image", "image_url": image_url}
        if image_detail:
            image_part["detail"] = image_detail
        user_content.append(image_part)
    items.append({"role": "user", "content": user_content})
    return items


def build_anthropic_user_content(
    prompt: str,
    image_inputs: list[dict[str, str]] | None = None,
    *,
    label_images: bool = True,
) -> str | list[dict[str, Any]]:
    images = list(image_inputs or [])
    if not images:
        return prompt
    user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for index, image_input in enumerate(images, start=1):
        image_block = anthropic_image_block(image_input.get("url", ""))
        if image_block is None:
            continue
        if label_images:
            label = image_input.get("label") or f"图{index}"
            user_content.append({"type": "text", "text": f"{label}如下。用户如果提到图{index}，请按这个顺序对应。"})
        user_content.append(image_block)
    return user_content


async def call_openai_responses(
    provider: AIProviderConfig,
    *,
    prompt: str,
    model: str = "",
    developer_prompt: str = "",
    system_prompt: str = "",
    image_inputs: list[dict[str, str]] | None = None,
    image_detail: str = "original",
    label_images: bool = True,
    structured_user_content: bool = False,
    max_tokens: int = 4096,
    timeout_seconds: float = 120.0,
    reasoning_effort: str = "",
    reasoning_summary: bool = False,
    web_search: bool = False,
    openai_client_cls: Any = _UNSET,
) -> Any:
    client_cls = _DEFAULT_ASYNC_OPENAI if openai_client_cls is _UNSET else openai_client_cls
    if client_cls is None:
        raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
    effective_model = (model or provider.model or "").strip()

    base_kwargs: dict[str, Any] = {
        "model": effective_model,
        "input": build_responses_input(
            prompt,
            developer_prompt=developer_prompt,
            system_prompt=system_prompt,
            image_inputs=image_inputs,
            image_detail=image_detail,
            label_images=label_images,
            structured_user_content=structured_user_content,
        ),
        "store": False,
        "max_output_tokens": max_tokens,
    }
    if web_search:
        base_kwargs["tools"] = [{"type": "web_search"}]
        base_kwargs["include"] = ["web_search_call.action.sources"]

    eff = normalize_reasoning_effort(reasoning_effort)
    request_kwargs = dict(base_kwargs)
    if eff:
        reasoning_payload: dict[str, Any] = {"effort": eff}
        if reasoning_summary:
            reasoning_payload["summary"] = "auto"
        request_kwargs["reasoning"] = reasoning_payload

    client, http_client, pooled = acquire_async_openai_client(
        client_cls,
        api_key=provider.api_key,
        base_url=provider.base_url,
        timeout=timeout_seconds,
    )
    try:
        try:
            return await client.responses.create(**request_kwargs)
        except Exception as exc:
            if "reasoning" in request_kwargs and should_retry_without_reasoning_param(exc):
                logger.info(
                    "Responses API rejected reasoning parameter; retrying without it: model=%s error=%s",
                    effective_model,
                    truncate_text(str(exc), 160),
                )
                return await client.responses.create(**base_kwargs)
            raise
    finally:
        await release_async_openai_client(client, http_client, pooled=pooled)


async def call_openai_chat_completions(
    provider: AIProviderConfig,
    *,
    prompt: str,
    model: str = "",
    developer_prompt: str = "",
    system_prompt: str = "",
    image_inputs: list[dict[str, str]] | None = None,
    image_detail: str = "",
    label_images: bool = True,
    max_tokens: int = 4096,
    timeout_seconds: float = 120.0,
    reasoning_effort: str = "",
    openai_client_cls: Any = _UNSET,
) -> Any:
    client_cls = _DEFAULT_ASYNC_OPENAI if openai_client_cls is _UNSET else openai_client_cls
    if client_cls is None:
        raise RuntimeError("缺少 openai 依赖，请重新安装 requirements.txt。")
    effective_model = (model or provider.model or "").strip()

    base_kwargs: dict[str, Any] = {
        "model": effective_model,
        "messages": build_openai_chat_messages(
            prompt,
            list(image_inputs or []),
            image_detail,
            developer_prompt=developer_prompt,
            system_prompt=system_prompt,
            label_images=label_images,
        ),
        "max_tokens": max_tokens,
    }
    eff = normalize_reasoning_effort(reasoning_effort)
    request_kwargs = dict(base_kwargs)
    if eff:
        request_kwargs["reasoning_effort"] = eff

    client, http_client, pooled = acquire_async_openai_client(
        client_cls,
        api_key=provider.api_key,
        base_url=provider.base_url,
        timeout=timeout_seconds,
    )
    try:
        try:
            return await client.chat.completions.create(**request_kwargs)
        except Exception as exc:
            if "reasoning_effort" in request_kwargs and should_retry_without_reasoning_param(exc):
                logger.info(
                    "Chat Completions API rejected reasoning_effort; retrying without it: model=%s error=%s",
                    effective_model,
                    truncate_text(str(exc), 160),
                )
                return await client.chat.completions.create(**base_kwargs)
            raise
    finally:
        await release_async_openai_client(client, http_client, pooled=pooled)


async def call_anthropic_messages(
    provider: AIProviderConfig,
    *,
    prompt: str,
    model: str = "",
    developer_prompt: str = "",
    system_prompt: str = "",
    image_inputs: list[dict[str, str]] | None = None,
    label_images: bool = True,
    max_tokens: int = 4096,
    timeout_seconds: float = 120.0,
    reasoning_effort: str = "",
    reasoning_summary: bool = False,
    web_search: bool = False,
) -> Any:
    effective_model = (model or provider.model or "").strip()
    system_parts = [part.strip() for part in (developer_prompt, system_prompt) if part and part.strip()]
    request_kwargs: dict[str, Any] = {
        "model": effective_model,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "user",
                "content": build_anthropic_user_content(prompt, image_inputs, label_images=label_images),
            }
        ],
    }
    if system_parts:
        request_kwargs["system"] = "\n\n".join(system_parts)
    if web_search:
        request_kwargs["tools"] = [{"type": "web_search_20260209", "name": "web_search"}]

    eff = normalize_reasoning_effort(reasoning_effort)
    if eff:
        thinking_payload: dict[str, Any] = {"type": "adaptive"}
        if reasoning_summary:
            thinking_payload["display"] = "summarized"
        request_kwargs["thinking"] = thinking_payload
        mapped = map_anthropic_effort(eff)
        if mapped:
            request_kwargs["output_config"] = {"effort": mapped}

    client = make_async_anthropic_client(provider.api_key, provider.base_url, timeout_seconds)
    try:
        return await anthropic_create_message(client, request_kwargs)
    finally:
        await aclose_anthropic(client)


async def invoke_ai(
    provider: AIProviderConfig,
    *,
    prompt: str,
    model: str = "",
    developer_prompt: str = "",
    system_prompt: str = "",
    image_inputs: list[dict[str, str]] | None = None,
    image_detail: str = "original",
    label_images: bool = True,
    structured_user_content: bool = False,
    max_tokens: int = 4096,
    timeout_seconds: float = 120.0,
    reasoning_effort: str = "",
    reasoning_summary: bool = False,
    web_search: bool = False,
    protocol_override: str = "",
    openai_client_cls: Any = _UNSET,
    missing_key_message: str = "AI 功能未配置 api_key，请在管理后台或 config.json 中配置。",
    missing_model_message: str = "AI 功能未配置 model，请在管理后台或 config.json 中配置。",
) -> AIInvokeResult:
    effective_model = (model or provider.model or "").strip()
    if not (provider.api_key or "").strip():
        raise ValueError(missing_key_message)
    if not effective_model:
        raise ValueError(missing_model_message)

    protocol = protocol_override or resolve_ai_protocol(provider.provider_type)
    if protocol == "messages":
        response = await call_anthropic_messages(
            provider,
            prompt=prompt,
            model=effective_model,
            developer_prompt=developer_prompt,
            system_prompt=system_prompt,
            image_inputs=image_inputs,
            label_images=label_images,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            reasoning_effort=reasoning_effort,
            reasoning_summary=reasoning_summary,
            web_search=web_search,
        )
    elif protocol == "chat_completions":
        response = await call_openai_chat_completions(
            provider,
            prompt=prompt,
            model=effective_model,
            developer_prompt=developer_prompt,
            system_prompt=system_prompt,
            image_inputs=image_inputs,
            image_detail=image_detail,
            label_images=label_images,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            reasoning_effort=reasoning_effort,
            openai_client_cls=openai_client_cls,
        )
    else:
        response = await call_openai_responses(
            provider,
            prompt=prompt,
            model=effective_model,
            developer_prompt=developer_prompt,
            system_prompt=system_prompt,
            image_inputs=image_inputs,
            image_detail=image_detail,
            label_images=label_images,
            structured_user_content=structured_user_content,
            max_tokens=max_tokens,
            timeout_seconds=timeout_seconds,
            reasoning_effort=reasoning_effort,
            reasoning_summary=reasoning_summary,
            web_search=web_search,
            openai_client_cls=openai_client_cls,
        )
    return parse_ai_response(response, protocol, effective_model)
