from __future__ import annotations

import io
import ipaddress
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from typing import Any, Iterator

ALLOWED_URL_SCHEMES = ("http", "https")
ALLOWED_PROXY_SCHEMES = ("socks5", "socks5h", "http", "https")

_DEFAULT_BYPASS_HOSTS = frozenset({"localhost", "localhost.localdomain", "host.docker.internal"})
_DEFAULT_BYPASS_SUFFIXES = (".local", ".localhost", ".internal")

_proxy_lock = threading.RLock()
_active_proxy_config: Any = None


def ensure_http_url(url: str) -> str:
    """校验外部请求 URL 仅允许 http/https，阻断 file://、gopher:// 等危险 scheme。

    私网地址默认放行（兼容局域网自建服务场景），只做 scheme/host 强校验。
    返回去除首尾空白后的 URL，非法时抛 ValueError。
    """
    candidate = str(url or "").strip()
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES:
        raise ValueError(f"不允许的 URL scheme：{parsed.scheme or '(空)'}")
    if not parsed.netloc:
        raise ValueError("URL 缺少主机名")
    return candidate


def set_active_proxy_config(proxy_config: Any) -> None:
    """设置进程内当前生效的代理配置引用（由应用启动及系统配置更新时调用）。"""
    global _active_proxy_config
    with _proxy_lock:
        _active_proxy_config = proxy_config


def get_active_proxy_config() -> Any:
    with _proxy_lock:
        return _active_proxy_config


def normalize_proxy_scheme(raw: Any) -> str:
    scheme = str(raw or "socks5").strip().lower()
    if scheme == "socks5h":
        return "socks5"
    if scheme in {"socks5", "http", "https"}:
        return scheme
    raise ValueError(f"不支持的代理协议：{raw}（仅支持 socks5、http、https）")


def parse_proxy_url(raw_url: str) -> dict[str, Any]:
    """解析 socks5:// / socks5h:// / http:// / https:// 代理地址为结构化字段。"""
    candidate = str(raw_url or "").strip()
    if not candidate:
        raise ValueError("代理地址不能为空")
    if "://" not in candidate:
        raise ValueError("代理地址必须包含协议前缀，例如 socks5://127.0.0.1:7890 或 http://127.0.0.1:7890")
    parsed = urllib.parse.urlsplit(candidate)
    raw_scheme = (parsed.scheme or "").strip().lower()
    if raw_scheme not in ALLOWED_PROXY_SCHEMES:
        raise ValueError(f"不支持的代理协议：{raw_scheme or '(空)'}（仅支持 socks5、http、https）")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("代理地址缺少主机名或 IP")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("代理端口无效，必须为 1~65535 的整数") from exc
    if port is None or not (1 <= port <= 65535):
        raise ValueError("代理地址必须指定有效端口（1~65535）")
    username = urllib.parse.unquote(parsed.username or "")
    password = urllib.parse.unquote(parsed.password or "")
    scheme = "socks5" if raw_scheme == "socks5h" else raw_scheme
    result: dict[str, Any] = {
        "scheme": scheme,
        "host": host,
        "port": int(port),
        "username": username,
        "password": password,
    }
    if raw_scheme == "socks5h":
        result["rdns"] = True
    return result


def build_proxy_url(proxy_config: Any, *, include_auth: bool = True) -> str | None:
    """构造标准代理 URL；未启用或主机/端口不合法时返回 None。"""
    if proxy_config is None or not bool(getattr(proxy_config, "enabled", False)):
        return None
    host = str(getattr(proxy_config, "host", "") or "").strip()
    if not host:
        return None
    try:
        port = int(getattr(proxy_config, "port", 0) or 0)
    except (TypeError, ValueError):
        return None
    if not (1 <= port <= 65535):
        return None
    try:
        scheme = normalize_proxy_scheme(getattr(proxy_config, "scheme", "socks5"))
    except ValueError:
        return None
    rdns = bool(getattr(proxy_config, "rdns", True))
    url_scheme = "socks5h" if scheme == "socks5" and rdns else scheme
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    username = str(getattr(proxy_config, "username", "") or "")
    password = str(getattr(proxy_config, "password", "") or "")
    auth = ""
    if include_auth and (username or password):
        encoded_user = urllib.parse.quote(username, safe="")
        encoded_pass = urllib.parse.quote(password, safe="")
        auth = f"{encoded_user}:{encoded_pass}@" if password else f"{encoded_user}@"
    return f"{url_scheme}://{auth}{host_part}:{port}"


def build_telethon_proxy(proxy_config: Any) -> dict[str, Any] | None:
    """构造 Telethon TelegramClient(..., proxy=...) 兼容字典（支持 python-socks 与 PySocks）。"""
    if proxy_config is None or not bool(getattr(proxy_config, "enabled", False)):
        return None
    if not bool(getattr(proxy_config, "apply_to_telegram", True)):
        return None
    host = str(getattr(proxy_config, "host", "") or "").strip()
    if not host:
        return None
    try:
        port = int(getattr(proxy_config, "port", 0) or 0)
    except (TypeError, ValueError):
        return None
    if not (1 <= port <= 65535):
        return None
    try:
        scheme = normalize_proxy_scheme(getattr(proxy_config, "scheme", "socks5"))
    except ValueError:
        return None
    # Telethon 仅识别 socks5 / socks4 / http（HTTPS 代理同样通过 HTTP CONNECT 隧道握手）。
    proxy_type = "socks5" if scheme == "socks5" else "http"
    payload: dict[str, Any] = {
        "proxy_type": proxy_type,
        "addr": host,
        "port": port,
        "rdns": bool(getattr(proxy_config, "rdns", True)),
    }
    username = str(getattr(proxy_config, "username", "") or "")
    password = str(getattr(proxy_config, "password", "") or "")
    if username:
        payload["username"] = username
    if password:
        payload["password"] = password
    return payload


def is_private_or_loopback_host(host: str) -> bool:
    """判断主机名是否为本机或局域网私网地址，用于外部 HTTP 代理默认直连绕过。"""
    cleaned = str(host or "").strip().strip("[]").rstrip(".").lower()
    if not cleaned:
        return True
    if cleaned in _DEFAULT_BYPASS_HOSTS or cleaned.endswith(_DEFAULT_BYPASS_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified)


def should_bypass_proxy(target_url: str, no_proxy: list[str] | tuple[str, ...] | None = None) -> bool:
    """判断目标 URL 是否应绕过 HTTP 代理（默认绕过本机/局域网私网及用户自定义 no_proxy）。"""
    candidate = str(target_url or "").strip()
    if not candidate:
        return False
    parsed = urllib.parse.urlsplit(candidate if "://" in candidate else f"https://{candidate}")
    host = (parsed.hostname or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return False
    if is_private_or_loopback_host(host):
        return True
    host_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        host_ip = ipaddress.ip_address(host)
    except ValueError:
        host_ip = None

    for raw_rule in no_proxy or ():
        rule = str(raw_rule or "").strip().lower()
        if not rule:
            continue
        if rule == "*":
            return True
        if "/" in rule and host_ip is not None:
            try:
                if host_ip in ipaddress.ip_network(rule, strict=False):
                    return True
            except ValueError:
                pass
            continue
        rule_host = rule
        if "://" in rule_host:
            rule_host = (urllib.parse.urlsplit(rule_host).hostname or "").strip().lower()
        elif ":" in rule_host and not rule_host.startswith("["):
            parts = rule_host.rsplit(":", 1)
            if parts[1].isdigit():
                rule_host = parts[0]
        rule_host = rule_host.strip("[]").rstrip(".")
        if not rule_host:
            continue
        if rule_host.startswith("."):
            bare = rule_host.lstrip(".")
            if host == bare or host.endswith(rule_host):
                return True
        elif host == rule_host or host.endswith(f".{rule_host}"):
            return True
    return False


def resolve_http_proxy_url(target_url: str, proxy_config: Any = None) -> str | None:
    """解析目标外部 HTTP 请求应使用的代理 URL；未启用 HTTP 代理或命中绕过规则时返回 None。"""
    cfg = proxy_config if proxy_config is not None else get_active_proxy_config()
    if cfg is None or not bool(getattr(cfg, "enabled", False)):
        return None
    if not bool(getattr(cfg, "apply_to_http", False)):
        return None
    if should_bypass_proxy(target_url, getattr(cfg, "no_proxy", None)):
        return None
    return build_proxy_url(cfg)


def make_httpx_async_client(
    target_url: str,
    *,
    timeout: Any = None,
    proxy_config: Any = None,
    follow_redirects: bool = True,
) -> Any | None:
    """仅当外部 HTTP 代理对 target_url 生效时返回带代理的 httpx.AsyncClient，否则返回 None。"""
    proxy_url = resolve_http_proxy_url(target_url, proxy_config=proxy_config)
    if not proxy_url:
        return None
    import httpx

    kwargs: dict[str, Any] = {"proxy": proxy_url, "follow_redirects": follow_redirects}
    if timeout is not None:
        kwargs["timeout"] = timeout
    try:
        return httpx.AsyncClient(**kwargs)
    except ImportError as exc:
        raise RuntimeError(f"使用 SOCKS 代理需要安装 socksio 依赖：{exc}") from exc


def make_httpx_sync_client(
    target_url: str,
    *,
    timeout: Any = None,
    proxy_config: Any = None,
    follow_redirects: bool = True,
) -> Any | None:
    """仅当外部 HTTP 代理对 target_url 生效时返回带代理的 httpx.Client，否则返回 None。"""
    proxy_url = resolve_http_proxy_url(target_url, proxy_config=proxy_config)
    if not proxy_url:
        return None
    import httpx

    kwargs: dict[str, Any] = {"proxy": proxy_url, "follow_redirects": follow_redirects}
    if timeout is not None:
        kwargs["timeout"] = timeout
    try:
        return httpx.Client(**kwargs)
    except ImportError as exc:
        raise RuntimeError(f"使用 SOCKS 代理需要安装 socksio 依赖：{exc}") from exc


class _HttpxUrlopenResponse:
    """把 httpx.Response 包装为与 urllib.request.urlopen 兼容的只读响应对象。"""

    def __init__(self, response: Any) -> None:
        self._response = response
        self._stream = io.BytesIO(response.content)
        self.status = response.status_code
        self.code = response.status_code
        self.headers = response.headers

    def read(self, amt: int = -1) -> bytes:
        return self._stream.read(amt)

    def getcode(self) -> int:
        return int(self.status)

    def __enter__(self) -> "_HttpxUrlopenResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        self._stream.close()


@contextmanager
def urlopen_with_proxy(
    request: urllib.request.Request | str,
    *,
    timeout: float = 30.0,
    proxy_config: Any = None,
) -> Iterator[Any]:
    """支持系统代理配置（含 SOCKS5 与 HTTP）的 urlopen 封装。

    当系统 HTTP 代理未启用或目标命中绕过规则时，直接透传 urllib.request.urlopen，
    保持与既有透明代理、环境变量及单元测试 100% 一致。
    """
    url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
    proxy_url = resolve_http_proxy_url(url, proxy_config=proxy_config)
    if not proxy_url:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response
        return

    import httpx

    if isinstance(request, urllib.request.Request):
        method = request.get_method()
        headers = dict(request.header_items())
        content = request.data
    else:
        method = "GET"
        headers = {}
        content = None

    try:
        with httpx.Client(proxy=proxy_url, timeout=timeout, follow_redirects=True) as client:
            response = client.request(method, url, headers=headers, content=content)
    except ImportError as exc:
        raise RuntimeError(f"使用 SOCKS 代理需要安装 socksio 依赖：{exc}") from exc

    if response.status_code >= 400:
        raise urllib.error.HTTPError(
            url=url,
            code=response.status_code,
            msg=response.reason_phrase or "HTTP Error",
            hdrs=response.headers,  # type: ignore[arg-type]
            fp=io.BytesIO(response.content),
        )
    wrapped = _HttpxUrlopenResponse(response)
    try:
        yield wrapped
    finally:
        wrapped._stream.close()


def test_proxy_connectivity(proxy_config: Any, *, timeout: float = 8.0) -> dict[str, Any]:
    """检测代理服务器 TCP 连通性与通过代理访问 Telegram API 的端到端可达性。"""
    host = str(getattr(proxy_config, "host", "") or "").strip()
    try:
        port = int(getattr(proxy_config, "port", 0) or 0)
    except (TypeError, ValueError):
        port = 0
    if not host or not (1 <= port <= 65535):
        return {
            "ok": False,
            "tcp_ok": False,
            "telegram_ok": False,
            "latency_ms": None,
            "detail": "请先填写有效的代理主机和端口（1~65535）",
        }
    try:
        scheme = normalize_proxy_scheme(getattr(proxy_config, "scheme", "socks5"))
    except ValueError as exc:
        return {
            "ok": False,
            "tcp_ok": False,
            "telegram_ok": False,
            "latency_ms": None,
            "detail": str(exc),
        }

    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=min(timeout, 5.0)):
            pass
    except OSError as exc:
        return {
            "ok": False,
            "tcp_ok": False,
            "telegram_ok": False,
            "latency_ms": None,
            "detail": f"无法连接代理端口 {host}:{port}：{exc}",
        }
    tcp_ms = int((time.monotonic() - started) * 1000)

    # 构造临时启用对象以便在未打开开关前也能测试目标代理
    class _TempProxy:
        enabled = True
        rdns = bool(getattr(proxy_config, "rdns", True))
        username = str(getattr(proxy_config, "username", "") or "")
        password = str(getattr(proxy_config, "password", "") or "")

    temp = _TempProxy()
    temp.scheme = scheme  # type: ignore[attr-defined]
    temp.host = host  # type: ignore[attr-defined]
    temp.port = port  # type: ignore[attr-defined]
    proxy_url = build_proxy_url(temp)
    if not proxy_url:
        return {
            "ok": False,
            "tcp_ok": True,
            "telegram_ok": False,
            "latency_ms": tcp_ms,
            "detail": "代理地址格式无效",
        }

    probe_started = time.monotonic()
    try:
        import httpx

        with httpx.Client(
            proxy=proxy_url,
            timeout=httpx.Timeout(timeout, connect=min(timeout, 6.0)),
            follow_redirects=False,
        ) as client:
            resp = client.get("https://api.telegram.org")
        probe_ms = int((time.monotonic() - probe_started) * 1000)
        return {
            "ok": True,
            "tcp_ok": True,
            "telegram_ok": True,
            "latency_ms": probe_ms,
            "tcp_latency_ms": tcp_ms,
            "status_code": resp.status_code,
            "detail": f"代理可用，经 {scheme.upper()} 连通 api.telegram.org（HTTP {resp.status_code}，耗时 {probe_ms} ms）",
        }
    except ImportError as exc:
        return {
            "ok": False,
            "tcp_ok": True,
            "telegram_ok": False,
            "latency_ms": tcp_ms,
            "detail": f"代理端口可达（{tcp_ms} ms），但缺少代理客户端依赖：{exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "tcp_ok": True,
            "telegram_ok": False,
            "latency_ms": tcp_ms,
            "detail": f"代理端口可达（{tcp_ms} ms），但经代理访问 Telegram 失败：{exc}",
        }
