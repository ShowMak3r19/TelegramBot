from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from telegram_bot.config import AIConfig, AIImageConfig, AIProviderConfig, AIReplyConfig, AppConfig
from telegram_bot.modules.ai_image import AIImageModule
from telegram_bot.modules.base import ModuleCard
from telegram_bot.shared import ai_client, ai_messages
from telegram_bot.shared.ai_client import (
    ai_service_label,
    inspect_ai_truncation,
    invoke_ai,
    resolve_ai_protocol,
    should_retry_without_reasoning_param,
)
from telegram_bot.usage import record_ai_usage

TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7Z0sQAAAAASUVORK5CYII="
)


class _BadRequestError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def test_protocol_and_service_label_resolution() -> None:
    assert resolve_ai_protocol("openai") == "responses"
    assert resolve_ai_protocol("openai-compatible") == "responses"
    assert resolve_ai_protocol("openai-compatible-chat") == "chat_completions"
    assert resolve_ai_protocol("claude") == "messages"
    assert resolve_ai_protocol("anthropic") == "messages"

    assert ai_service_label("openai") == "OpenAI Responses"
    assert ai_service_label("openai-compatible-chat") == "OpenAI Chat Completions"
    assert ai_service_label("claude") == "Anthropic Messages"


def test_invoke_ai_responses_retries_without_reasoning_on_400() -> None:
    calls: list[dict[str, Any]] = []

    class FakeResponses:
        async def create(self, **kwargs: Any) -> SimpleNamespace:
            calls.append(dict(kwargs))
            if "reasoning" in kwargs:
                raise _BadRequestError("400 unknown parameter: reasoning")
            return SimpleNamespace(
                status="completed",
                output_text="降级成功",
                usage=SimpleNamespace(input_tokens=12, output_tokens=8, total_tokens=20),
            )

    class FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.responses = FakeResponses()

        async def close(self) -> None:
            pass

    provider = AIProviderConfig(provider_type="openai-compatible", api_key="sk-test", model="custom-model")
    result = asyncio.run(
        invoke_ai(
            provider,
            prompt="hello",
            reasoning_effort="medium",
            reasoning_summary=True,
            openai_client_cls=FakeOpenAI,
        )
    )

    assert len(calls) == 2
    assert calls[0]["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert "reasoning" not in calls[1]
    assert "temperature" not in calls[0]
    assert "text" not in calls[0]
    assert result.text == "降级成功"
    assert result.usage["total_tokens"] == 20


def test_invoke_ai_chat_completions_retries_without_reasoning_effort_on_400() -> None:
    calls: list[dict[str, Any]] = []

    class FakeCompletions:
        async def create(self, **kwargs: Any) -> SimpleNamespace:
            calls.append(dict(kwargs))
            if "reasoning_effort" in kwargs:
                raise _BadRequestError("400 unsupported parameter: reasoning_effort")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="聊天回答"), finish_reason="length")],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            )

    class FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def close(self) -> None:
            pass

    provider = AIProviderConfig(provider_type="openai-compatible-chat", api_key="sk-test", model="any-chat-model")
    result = asyncio.run(
        invoke_ai(
            provider,
            prompt="hello",
            reasoning_effort="high",
            openai_client_cls=FakeOpenAI,
        )
    )

    assert len(calls) == 2
    assert calls[0]["reasoning_effort"] == "high"
    assert "reasoning_effort" not in calls[1]
    assert "temperature" not in calls[0]
    assert result.text == "聊天回答"
    assert result.truncated is True
    assert result.truncation_reason == "length"


def test_anthropic_create_message_retries_without_thinking_on_400() -> None:
    calls: list[dict[str, Any]] = []

    class FakeStream:
        def __init__(self, kwargs: dict[str, Any]) -> None:
            self._kwargs = kwargs

        async def __aenter__(self) -> "FakeStream":
            if "thinking" in self._kwargs:
                raise _BadRequestError("400 invalid_request_error: thinking is not supported for this model")
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
            pass

        async def get_final_message(self) -> dict[str, Any]:
            return {
                "content": [{"type": "text", "text": "Claude 回退成功"}],
                "usage": {"input_tokens": 9, "output_tokens": 6},
                "stop_reason": "end_turn",
            }

    class FakeMessages:
        def stream(self, **kwargs: Any) -> FakeStream:
            calls.append(dict(kwargs))
            return FakeStream(kwargs)

    fake_client = SimpleNamespace(messages=FakeMessages())
    original_factory = ai_client.make_async_anthropic_client
    try:
        ai_client.make_async_anthropic_client = lambda api_key, base_url, timeout: fake_client
        provider = AIProviderConfig(provider_type="claude", api_key="sk-ant", model="claude-haiku-test")
        result = asyncio.run(
            invoke_ai(
                provider,
                prompt="hi",
                reasoning_effort="high",
                reasoning_summary=True,
            )
        )
    finally:
        ai_client.make_async_anthropic_client = original_factory

    assert len(calls) == 2
    assert "thinking" in calls[0] and "output_config" in calls[0]
    assert "thinking" not in calls[1] and "output_config" not in calls[1]
    assert "temperature" not in calls[0]
    assert result.text == "Claude 回退成功"
    assert result.usage["total_tokens"] == 15


def test_ai_image_describe_reference_uses_unified_client_without_temperature(tmp_path: Path) -> None:
    captured: list[dict[str, Any]] = []

    class FakeResponses:
        async def create(self, **kwargs: Any) -> SimpleNamespace:
            captured.append(dict(kwargs))
            return SimpleNamespace(
                status="completed",
                output_text="主体是一只白色小猫",
                usage=SimpleNamespace(input_tokens=100, output_tokens=20, total_tokens=120),
            )

    class FakeOpenAI:
        def __init__(self, **kwargs: Any) -> None:
            self.responses = FakeResponses()

        async def close(self) -> None:
            pass

    config = AIConfig(
        reply_provider=AIProviderConfig(
            provider_type="openai",
            base_url="https://api.example.test/v1",
            api_key="sk-reply",
            model="gpt-4o-vision",
            enabled=True,
        ),
        image=AIImageConfig(output_dir=str(tmp_path)),
    )
    module = AIImageModule(ModuleCard("ai_image", "AI Image", "", "ai", enabled=True), config, tmp_path)
    ref_img = tmp_path / "ref.png"
    ref_img.write_bytes(TINY_PNG)

    original_openai = ai_client._DEFAULT_ASYNC_OPENAI
    try:
        ai_client._DEFAULT_ASYNC_OPENAI = FakeOpenAI
        description = asyncio.run(module._call_ai_describe_reference_image(ref_img, "改成赛博朋克风格"))
    finally:
        ai_client._DEFAULT_ASYNC_OPENAI = original_openai

    assert description == "主体是一只白色小猫"
    assert len(captured) == 1
    assert "temperature" not in captured[0]
    assert captured[0]["max_output_tokens"] == 800
    usage_lines = (tmp_path / "runtime/data/ai_usage.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(usage_lines) == 1
    entry = json.loads(usage_lines[0])
    assert entry["feature"] == "reference_image_understanding"
    assert entry["provider"] == "responses"
    assert entry["total_tokens"] == 120


def test_legacy_config_with_removed_temperature_and_verbosity_loads_cleanly() -> None:
    raw = AppConfig.defaults_dict()
    raw["ai"]["reply"]["temperature"] = 0.7
    raw["ai"]["reply"]["text_verbosity"] = "high"

    cfg = AppConfig.from_dict(raw)
    assert not hasattr(cfg.ai.reply, "temperature")
    assert not hasattr(cfg.ai.reply, "text_verbosity")
    assert cfg.ai.reply.reasoning_summary is True


def test_record_ai_usage_and_truncation_helpers(tmp_path: Path) -> None:
    usage_file = tmp_path / "usage" / "ai_usage.jsonl"
    record_ai_usage(
        usage_file,
        feature="unit_test",
        provider="responses",
        model="m-test",
        success=True,
        started_at=time.monotonic() - 0.05,
        source={"usage": {"input_tokens": 3, "output_tokens": 7, "total_tokens": 10}},
    )
    rows = [json.loads(line) for line in usage_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 1
    assert rows[0]["feature"] == "unit_test"
    assert rows[0]["total_tokens"] == 10

    assert inspect_ai_truncation({"stop_reason": "max_tokens"}, "messages") == (True, "max_tokens")
    assert inspect_ai_truncation({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}, "responses") == (
        True,
        "max_output_tokens",
    )
    assert should_retry_without_reasoning_param(TypeError("unexpected keyword argument 'reasoning'")) is True
    assert should_retry_without_reasoning_param(RuntimeError("network down")) is False
    assert ai_messages._is_anthropic_advanced_param_error(_BadRequestError("400 unknown field output_config")) is True
