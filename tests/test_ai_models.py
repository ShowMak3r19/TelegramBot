from __future__ import annotations

import io
import json
import socket
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from telegram_bot.admin.server import AdminServer
from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AIProviderConfig, AppConfig
from telegram_bot.shared import ai_models

ROOT = Path(__file__).resolve().parents[1]


class _FakeResponse:
    def __init__(self, payload: Any, *, raw_bytes: bytes | None = None) -> None:
        self._data = raw_bytes if raw_bytes is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self, amt: int = -1) -> bytes:
        return self._data if amt < 0 else self._data[:amt]


def _make_http_error(url: str, code: int, body: dict[str, Any] | str = "") -> urllib.error.HTTPError:
    raw = body.encode("utf-8") if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode("utf-8")
    return urllib.error.HTTPError(url=url, code=code, msg="HTTP Error", hdrs=None, fp=io.BytesIO(raw))  # type: ignore[arg-type]


def test_normalize_provider_base_url_and_candidates() -> None:
    assert ai_models.normalize_provider_base_url("", "openai") == ("https://api.openai.com/v1", True)
    assert ai_models.normalize_provider_base_url("", "claude") == ("https://api.anthropic.com", True)
    assert ai_models.normalize_provider_base_url("", "xai-imagine") == ("https://api.x.ai/v1", True)
    assert ai_models.normalize_provider_base_url("https://relay.example.com/v1/chat/completions", "openai-compatible-chat") == (
        "https://relay.example.com/v1",
        False,
    )
    assert ai_models.normalize_provider_base_url("https://relay.example.com/v1/responses/", "openai-compatible") == (
        "https://relay.example.com/v1",
        False,
    )

    assert ai_models.build_models_candidate_urls("https://relay.example.com", "openai-compatible") == [
        "https://relay.example.com/models",
        "https://relay.example.com/v1/models",
    ]
    assert ai_models.build_models_candidate_urls("https://relay.example.com/v1", "openai-compatible") == [
        "https://relay.example.com/v1/models",
    ]
    assert ai_models.build_models_candidate_urls("https://api.anthropic.com", "claude") == [
        "https://api.anthropic.com/v1/models",
        "https://api.anthropic.com/models",
    ]
    assert ai_models.build_models_candidate_urls("https://relay.example.com/v1", "claude") == [
        "https://relay.example.com/v1/models",
    ]

    with pytest.raises(ValueError):
        ai_models.normalize_provider_base_url("file:///etc/passwd", "openai-compatible")


def test_parse_models_payload_supports_multiple_schemas() -> None:
    parsed_openai = ai_models.parse_models_payload(
        {
            "object": "list",
            "data": [
                {"id": "gpt-5.5", "owned_by": "openai"},
                {"id": "gpt-4o", "owned_by": "openai"},
                {"id": "gpt-5.5", "owned_by": "dup"},
            ],
        }
    )
    assert parsed_openai == [
        {"id": "gpt-4o", "owned_by": "openai"},
        {"id": "gpt-5.5", "owned_by": "openai"},
    ]

    parsed_anthropic = ai_models.parse_models_payload(
        {
            "data": [
                {"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"},
            ]
        }
    )
    assert parsed_anthropic == [{"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"}]

    parsed_gemini = ai_models.parse_models_payload(
        {
            "models": [
                {"name": "models/gemini-2.5-pro", "displayName": "Gemini 2.5 Pro"},
            ]
        }
    )
    assert parsed_gemini == [{"id": "gemini-2.5-pro", "display_name": "Gemini 2.5 Pro"}]

    parsed_list = ai_models.parse_models_payload(["z-model", "a-model"])
    assert parsed_list == [{"id": "a-model"}, {"id": "z-model"}]


def test_fetch_ai_models_openai_fallback_to_v1(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_requests: list[tuple[str, dict[str, str]]] = []

    @contextmanager
    def fake_urlopen(req: urllib.request.Request, *, timeout: float = 30.0):
        seen_requests.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
        if req.full_url == "https://relay.example.com/models":
            raise _make_http_error(req.full_url, 404, {"error": {"message": "not found"}})
        yield _FakeResponse({"data": [{"id": "gpt-5.4", "owned_by": "openai"}, {"id": "claude-opus-4", "owned_by": "anthropic"}]})

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", fake_urlopen)
    result = ai_models.fetch_ai_models(
        provider_type="openai-compatible",
        base_url="https://relay.example.com",
        api_key="sk-test-token",
    )

    assert result["ok"] is True
    assert result["count"] == 2
    assert result["endpoint"] == "https://relay.example.com/v1/models"
    assert [m["id"] for m in result["models"]] == ["claude-opus-4", "gpt-5.4"]
    assert seen_requests[0][0] == "https://relay.example.com/models"
    assert seen_requests[1][0] == "https://relay.example.com/v1/models"
    assert seen_requests[1][1]["authorization"] == "Bearer sk-test-token"


def test_fetch_ai_models_anthropic_pagination_and_bearer_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    @contextmanager
    def fake_urlopen(req: urllib.request.Request, *, timeout: float = 30.0):
        headers = {k.lower(): v for k, v in req.header_items()}
        calls.append((req.full_url, headers))
        if "x-api-key" in headers:
            raise _make_http_error(req.full_url, 401, {"error": {"message": "use bearer"}})
        if "after_id=claude-1" in req.full_url:
            yield _FakeResponse({"data": [{"id": "claude-2", "display_name": "Claude 2"}], "has_more": False})
        else:
            yield _FakeResponse(
                {
                    "data": [{"id": "claude-1", "display_name": "Claude 1"}],
                    "has_more": True,
                    "last_id": "claude-1",
                }
            )

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", fake_urlopen)
    result = ai_models.fetch_ai_models(
        provider_type="claude",
        base_url="https://claude-relay.example.com",
        api_key="sk-ant-proxy",
    )

    assert result["ok"] is True
    assert [m["id"] for m in result["models"]] == ["claude-1", "claude-2"]
    assert len(calls) == 3
    assert calls[0][1]["x-api-key"] == "sk-ant-proxy"
    assert calls[0][1]["anthropic-version"] == "2023-06-01"
    assert calls[1][1]["authorization"] == "Bearer sk-ant-proxy"
    assert "after_id=claude-1" in calls[2][0]


def test_fetch_ai_models_handles_missing_key_local_url_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    # 官方默认地址未填 Key 直接拒绝，不发网络请求
    def should_not_run(*args: Any, **kwargs: Any):
        raise AssertionError("should not issue network call")

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", should_not_run)
    missing = ai_models.fetch_ai_models(provider_type="openai", base_url="", api_key="")
    assert missing["ok"] is False
    assert "API Key" in missing["error"]

    # 自定义/本地网关允许无 Key 拉取（如 Ollama / vLLM）
    captured_headers: list[dict[str, str]] = []

    @contextmanager
    def fake_local(req: urllib.request.Request, *, timeout: float = 30.0):
        captured_headers.append({k.lower(): v for k, v in req.header_items()})
        yield _FakeResponse({"data": [{"id": "qwen3:32b"}]})

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", fake_local)
    local_res = ai_models.fetch_ai_models(
        provider_type="openai-compatible-chat",
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
    )
    assert local_res["ok"] is True
    assert local_res["models"] == [{"id": "qwen3:32b"}]
    assert "authorization" not in captured_headers[0]

    # 上游报错回显 Key 时自动脱敏
    @contextmanager
    def fake_401(req: urllib.request.Request, *, timeout: float = 30.0):
        raise _make_http_error(req.full_url, 401, {"error": {"message": "invalid token sk-super-secret-123"}})

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", fake_401)
    auth_err = ai_models.fetch_ai_models(
        provider_type="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-super-secret-123",
    )
    assert auth_err["ok"] is False
    assert "sk-super-secret-123" not in auth_err["error"]
    assert "401" in auth_err["error"]

    # 超时转为清晰中文提示
    @contextmanager
    def fake_timeout(req: urllib.request.Request, *, timeout: float = 30.0):
        raise socket.timeout("timed out")

    monkeypatch.setattr(ai_models, "urlopen_with_proxy", fake_timeout)
    timeout_res = ai_models.fetch_ai_models(
        provider_type="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
    )
    assert timeout_res["ok"] is False
    assert "超时" in timeout_res["error"]


def test_app_fetch_ai_models_resolves_saved_and_fallback_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AppConfig()
    cfg.ai.reply_provider = AIProviderConfig(
        name="reply",
        provider_type="openai-compatible",
        base_url="https://reply.example.com/v1",
        api_key="sk-saved-reply",
        model="gpt-5.4",
        enabled=True,
    )
    cfg.ai.image_provider = AIProviderConfig(
        name="image",
        provider_type="openai-compatible",
        base_url="",
        api_key="",
        model="gpt-image-2",
        enabled=True,
    )
    config_path = tmp_path / "config.json"
    cfg.save(config_path)
    app = TelegramBotApplication(cfg, config_path, project_root=tmp_path)

    captured: list[dict[str, str]] = []

    def fake_fetch(*, provider_type: str, base_url: str, api_key: str, timeout: float = 15.0) -> dict[str, Any]:
        captured.append({"provider_type": provider_type, "base_url": base_url, "api_key": api_key})
        return {"ok": True, "models": [{"id": "demo-model"}], "count": 1}

    monkeypatch.setattr("telegram_bot.app.fetch_provider_ai_models", fake_fetch)

    # 1. reply_provider 表单留空 api_key 时沿用已保存 Key，且支持未保存的新 base_url
    res1 = app.fetch_ai_models(
        {
            "provider": "reply_provider",
            "provider_type": "claude",
            "base_url": "https://unsaved.example.com",
            "api_key": "",
        }
    )
    assert res1["ok"] is True
    assert captured[-1] == {
        "provider_type": "claude",
        "base_url": "https://unsaved.example.com",
        "api_key": "sk-saved-reply",
    }

    # 2. image_provider 留空 base_url / api_key 时优先沿用表单回传的 reply fallback，否则沿用已保存 reply 配置
    res2 = app.fetch_ai_models(
        {
            "provider": "image_provider",
            "provider_type": "xai-imagine",
            "base_url": "",
            "api_key": "",
            "fallback_base_url": "https://unsaved-reply.example.com/v1",
            "fallback_api_key": "sk-unsaved-reply",
        }
    )
    assert res2["ok"] is True
    assert captured[-1] == {
        "provider_type": "xai-imagine",
        "base_url": "https://unsaved-reply.example.com/v1",
        "api_key": "sk-unsaved-reply",
    }

    res3 = app.fetch_ai_models(
        {
            "provider": "image_provider",
            "provider_type": "openai",
            "base_url": "",
            "api_key": "",
        }
    )
    assert res3["ok"] is True
    assert captured[-1] == {
        "provider_type": "openai",
        "base_url": "https://reply.example.com/v1",
        "api_key": "sk-saved-reply",
    }

    with pytest.raises(ValueError):
        app.fetch_ai_models({"provider": "unknown_provider"})


def test_admin_server_ai_models_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0
    cfg.admin.username = "admin"
    cfg.admin.password = "secret"
    config_path = tmp_path / "config.json"
    cfg.save(config_path)
    app = TelegramBotApplication(cfg, config_path, project_root=tmp_path)

    monkeypatch.setattr(
        app,
        "fetch_ai_models",
        lambda body: {
            "ok": True,
            "models": [{"id": "gpt-5.5", "owned_by": "openai"}],
            "count": 1,
            "provider": body.get("provider"),
        },
    )

    server = AdminServer(app)
    server.start()
    try:
        assert server.httpd is not None
        port = server.httpd.server_address[1]
        base = f"http://127.0.0.1:{port}"

        # 未鉴权请求被拦截
        unauth_req = urllib.request.Request(
            f"{base}/api/ai/models",
            data=b'{"provider":"reply_provider"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(unauth_req, timeout=5)
        assert exc_info.value.code == 401

        # 鉴权通过后正常返回模型列表
        import base64

        token = base64.b64encode(b"admin:secret").decode("ascii")
        auth_req = urllib.request.Request(
            f"{base}/api/ai/models",
            data=json.dumps({"provider": "reply_provider", "provider_type": "openai"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Basic {token}",
                "Origin": base,
            },
            method="POST",
        )
        with urllib.request.urlopen(auth_req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["models"] == [{"id": "gpt-5.5", "owned_by": "openai"}]
        assert data["provider"] == "reply_provider"
    finally:
        server.stop()


def test_admin_ai_services_model_picker_wiring() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")

    assert 'data-model-picker="reply_provider"' in index_html
    assert 'data-model-picker="image_provider"' in index_html
    assert index_html.count("data-fetch-models") == 2
    assert index_html.count('data-model-panel data-no-dirty') == 2
    assert 'data-model-search data-no-dirty' in index_html
    assert '"/api/ai/models"' in app_js
    assert "initAiModelPickers();" in app_js
    assert ".model-picker-panel" in styles_css
