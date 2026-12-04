from __future__ import annotations

import urllib.request

from telegram_bot.config import ProxyConfig
from telegram_bot.shared.net import (
    build_proxy_url,
    build_telethon_proxy,
    ensure_http_url,
    parse_proxy_url,
    resolve_http_proxy_url,
    set_active_proxy_config,
    should_bypass_proxy,
    urlopen_with_proxy,
)


def test_ensure_http_url_allows_http_and_https() -> None:
    assert ensure_http_url("https://api.openai.com/v1") == "https://api.openai.com/v1"
    # 私网地址放行（局域网自建服务场景）
    assert ensure_http_url("http://192.168.1.10:8080/v1") == "http://192.168.1.10:8080/v1"
    assert ensure_http_url("  https://example.com/x  ") == "https://example.com/x"


def test_ensure_http_url_rejects_dangerous_schemes() -> None:
    for bad in ("file:///etc/passwd", "gopher://x", "ftp://h/x", "data:text/plain,x", ""):
        raised = False
        try:
            ensure_http_url(bad)
        except ValueError:
            raised = True
        assert raised, f"expected rejection for {bad!r}"


def test_ensure_http_url_requires_host() -> None:
    raised = False
    try:
        ensure_http_url("http://")
    except ValueError:
        raised = True
    assert raised


def test_parse_and_build_proxy_urls() -> None:
    parsed = parse_proxy_url("socks5h://u%40name:p%3Ass@proxy.example.com:1080")
    assert parsed == {
        "scheme": "socks5",
        "host": "proxy.example.com",
        "port": 1080,
        "username": "u@name",
        "password": "p:ss",
        "rdns": True,
    }
    cfg = ProxyConfig(enabled=True, **parsed)
    assert build_proxy_url(cfg) == "socks5h://u%40name:p%3Ass@proxy.example.com:1080"
    assert build_telethon_proxy(cfg) == {
        "proxy_type": "socks5",
        "addr": "proxy.example.com",
        "port": 1080,
        "rdns": True,
        "username": "u@name",
        "password": "p:ss",
    }

    https_cfg = ProxyConfig(enabled=True, scheme="https", host="127.0.0.1", port=7890)
    assert build_telethon_proxy(https_cfg) == {
        "proxy_type": "http",
        "addr": "127.0.0.1",
        "port": 7890,
        "rdns": True,
    }

    disabled_cfg = ProxyConfig(enabled=False, scheme="socks5", host="127.0.0.1", port=7890)
    assert build_proxy_url(disabled_cfg) is None
    assert build_telethon_proxy(disabled_cfg) is None

    tg_off_cfg = ProxyConfig(enabled=True, scheme="socks5", host="127.0.0.1", port=7890, apply_to_telegram=False)
    assert build_telethon_proxy(tg_off_cfg) is None


def test_parse_proxy_url_rejects_invalid_inputs() -> None:
    for bad in ("", "127.0.0.1:7890", "ftp://127.0.0.1:7890", "socks5://127.0.0.1", "http://:7890", "http://host:99999"):
        raised = False
        try:
            parse_proxy_url(bad)
        except ValueError:
            raised = True
        assert raised, f"expected rejection for {bad!r}"


def test_should_bypass_proxy_and_http_resolution() -> None:
    assert should_bypass_proxy("http://127.0.0.1:8022/api") is True
    assert should_bypass_proxy("http://localhost:8088") is True
    assert should_bypass_proxy("http://192.168.1.20:3000") is True
    assert should_bypass_proxy("http://10.0.0.5:8080") is True
    assert should_bypass_proxy("http://172.16.8.1:8080") is True
    assert should_bypass_proxy("http://nas.local:5000") is True
    assert should_bypass_proxy("http://host.docker.internal:7890") is True
    assert should_bypass_proxy("https://api.openai.com/v1") is False
    assert should_bypass_proxy("https://api.deepseek.com/v1", [".deepseek.com"]) is True
    assert should_bypass_proxy("https://sub.example.cn/api", ["example.cn"]) is True
    assert should_bypass_proxy("https://100.64.1.2/api", ["100.64.0.0/10"]) is True

    cfg = ProxyConfig(
        enabled=True,
        scheme="http",
        host="127.0.0.1",
        port=7890,
        apply_to_http=True,
        no_proxy=["api.deepseek.com"],
    )
    assert resolve_http_proxy_url("https://api.openai.com/v1", cfg) == "http://127.0.0.1:7890"
    assert resolve_http_proxy_url("https://api.deepseek.com/v1", cfg) is None
    assert resolve_http_proxy_url("http://192.168.1.10:8022/api", cfg) is None

    cfg.apply_to_http = False
    assert resolve_http_proxy_url("https://api.openai.com/v1", cfg) is None


def test_urlopen_with_proxy_falls_back_to_stdlib_when_disabled(monkeypatch) -> None:
    called: list[str] = []

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def read(self, amt=-1):
            return b"ok"

    def fake_urlopen(req, timeout=None):
        called.append(req.full_url if isinstance(req, urllib.request.Request) else str(req))
        return FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    set_active_proxy_config(ProxyConfig(enabled=False))
    try:
        with urlopen_with_proxy("https://api.openai.com/v1", timeout=5.0) as resp:
            assert resp.read() == b"ok"
    finally:
        set_active_proxy_config(None)
    assert called == ["https://api.openai.com/v1"]
