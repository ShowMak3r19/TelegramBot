"""NONO 演员头像库 HTTP 接口客户端与神秘分享候选优选工具。

基于 NONO Web API：
- POST /api/auth/login                          → 建立会话与 nono_csrf Cookie
- POST /api/auth/logout                         → 清理会话，避免残留设备记录
- POST /api/actors/sync                         → 触发从 Emby 同步演员库，返回后台任务 ID
- GET  /api/jobs/{job_id}                       → 轮询后台任务状态
- GET  /api/actors                              → 分页拉取演员列表
- GET  /api/audit/records?action=update_avatar  → 查询头像更新审计记录
- GET  /api/actors/{id}/candidates?source=mystery → 查询神秘分享候选
- POST /api/actors/{id}/avatar                  → 应用候选图片并同步到 Emby

同步调用，请在 asyncio.to_thread 中使用。
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
from typing import Any, Callable

import httpx

from telegram_bot.shared.net import ensure_http_url, resolve_http_proxy_url


class NonoApiError(RuntimeError):
    pass


def normalize_actor_name(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").strip()).casefold()


def pick_best_mystery_candidate(
    actor_name: str,
    candidates: list[dict[str, Any]],
) -> tuple[dict[str, Any], int]:
    """按固定策略选出最佳神秘分享候选：
    1. 优先匹配演员当前主名（先精确 strip 匹配，再忽略空白/大小写归一化匹配）
    2. 同级选分辨率（width * height）最高者
    3. 其次选正数 publisher_number 较小者，再按原始顺序
    """
    if not candidates:
        raise ValueError("candidates must not be empty")
    primary_exact = (actor_name or "").strip()
    primary_norm = normalize_actor_name(actor_name)

    def sort_key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, int, int, int]:
        idx, cand = item
        label = str(cand.get("label") or "").strip()
        exact_match = 1 if (label and label == primary_exact) else 0
        norm_match = 1 if (label and normalize_actor_name(label) == primary_norm) else 0
        width = _safe_int(cand.get("width"))
        height = _safe_int(cand.get("height"))
        area = max(0, width) * max(0, height)
        pub_num = _safe_int(cand.get("publisher_number"))
        pub_rank = -pub_num if pub_num > 0 else -999_999
        return (exact_match, norm_match, area, pub_rank, -idx)

    best_idx, best = max(enumerate(candidates), key=sort_key)
    return best, best_idx


class NonoClient:
    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        timeout: float = 45.0,
        bypass_proxy: bool = True,
    ) -> None:
        self.base_url = ensure_http_url(base_url).rstrip("/")
        self._username = str(username or "").strip()
        self._password = str(password or "")
        self.timeout = max(5.0, float(timeout))
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self.timeout, connect=15.0),
            "follow_redirects": True,
            "trust_env": not bypass_proxy,
            "limits": httpx.Limits(max_connections=12, max_keepalive_connections=8),
        }
        if not bypass_proxy:
            proxy_url = resolve_http_proxy_url(self.base_url)
            if proxy_url:
                client_kwargs["proxy"] = proxy_url
        self._client = httpx.Client(**client_kwargs)
        self._auth_lock = threading.Lock()
        self._authed = False

    def __enter__(self) -> "NonoClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            if self._authed:
                self.logout()
        finally:
            try:
                self._client.close()
            except Exception:
                pass

    def _csrf_token(self) -> str:
        raw = self._client.cookies.get("nono_csrf")
        if raw:
            return urllib.parse.unquote(str(raw))
        jar = getattr(self._client.cookies, "jar", None)
        if jar is not None:
            for cookie in jar:
                if cookie.name == "nono_csrf":
                    return urllib.parse.unquote(cookie.value or "")
        return ""

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        retries: int = 3,
        auth: bool = True,
    ) -> dict[str, Any]:
        if auth and not self._authed:
            with self._auth_lock:
                if not self._authed:
                    self.login()
        url = f"{self.base_url}{path}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        verb = method.upper()
        last_err: Exception | None = None
        attempts = max(1, int(retries))
        for attempt in range(1, attempts + 1):
            req_headers = dict(headers)
            if verb not in {"GET", "HEAD", "OPTIONS"}:
                csrf = self._csrf_token()
                if csrf:
                    req_headers["X-CSRF-Token"] = csrf
            try:
                resp = self._client.request(verb, url, content=data, headers=req_headers)
                if resp.status_code >= 400:
                    raw = resp.text
                    msg = raw[:300]
                    try:
                        payload = json.loads(raw)
                        err = payload.get("error") if isinstance(payload, dict) and isinstance(payload.get("error"), dict) else {}
                        parsed_msg = f"{err.get('code', '')} {err.get('message', '')}".strip()
                        if parsed_msg:
                            msg = parsed_msg
                    except Exception:
                        pass
                    last_err = NonoApiError(f"NONO HTTP {resp.status_code}：{msg or resp.reason_phrase}")
                    if resp.status_code in {429, 500, 502, 503, 504} and attempt < attempts:
                        time.sleep(min(10.0, 1.5 * attempt))
                        continue
                    raise last_err
                raw = resp.text
                parsed = json.loads(raw) if raw else {}
                if not isinstance(parsed, dict):
                    raise NonoApiError(f"NONO {verb} {path} 返回格式异常")
                if not parsed.get("ok"):
                    err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
                    code = str(err.get("code") or "").strip()
                    message = str(err.get("message") or "接口返回失败").strip()
                    raise NonoApiError(f"NONO API 错误：{f'{code} ' if code else ''}{message}")
                return parsed
            except NonoApiError:
                raise
            except (httpx.HTTPError, TimeoutError, ConnectionError, OSError) as exc:
                last_err = NonoApiError(f"NONO 网络请求失败：{exc}")
                if attempt < attempts:
                    time.sleep(min(10.0, 1.5 * attempt))
                    continue
                raise last_err from exc
            except ValueError as exc:
                raise NonoApiError(f"NONO {verb} {path} 返回非 JSON") from exc
        assert last_err is not None
        raise last_err

    def login(self) -> dict[str, Any]:
        if not self._username or not self._password:
            raise NonoApiError("未配置 NONO 登录账号或密码")
        resp = self.request(
            "POST",
            "/api/auth/login",
            {"username": self._username, "password": self._password},
            retries=1,
            auth=False,
        )
        self._authed = True
        return resp

    def logout(self) -> None:
        if not self._authed:
            return
        try:
            self.request("POST", "/api/auth/logout", {}, retries=1, auth=False)
        except Exception:
            pass
        finally:
            self._authed = False

    def trigger_actor_sync(self) -> str:
        resp = self.request("POST", "/api/actors/sync", {}, retries=2)
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        job_id = str(data.get("id") or "").strip()
        if not job_id:
            raise NonoApiError("NONO 演员同步未返回任务 ID")
        return job_id

    def get_job(self, job_id: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(str(job_id), safe="")
        resp = self.request("GET", f"/api/jobs/{quoted}", retries=2)
        data = resp.get("data")
        return data if isinstance(data, dict) else {}

    def wait_job(
        self,
        job_id: str,
        *,
        timeout: float = 300.0,
        poll_interval: float = 2.0,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(5.0, float(timeout))
        interval = max(0.2, float(poll_interval))
        while True:
            if cancel_check is not None and cancel_check():
                raise NonoApiError("任务已取消")
            job = self.get_job(job_id)
            status = str(job.get("status") or "").lower()
            if status == "completed":
                return job
            if status in {"failed", "cancelled", "interrupted"}:
                detail = str(job.get("message") or job.get("error") or status)
                raise NonoApiError(f"NONO 同步任务未完成（{status}）：{detail}")
            if time.monotonic() >= deadline:
                raise NonoApiError(f"等待 NONO 同步任务超时（>{int(timeout)}s）")
            time.sleep(min(interval, max(0.1, deadline - time.monotonic())))

    def list_actors(self, *, page_size: int = 100) -> list[dict[str, Any]]:
        actors: list[dict[str, Any]] = []
        seen: set[str] = set()
        page = 1
        total: int | None = None
        while True:
            qs = urllib.parse.urlencode(
                {
                    "q": "",
                    "missing": "false",
                    "sort": "name",
                    "page": str(page),
                    "page_size": str(page_size),
                }
            )
            resp = self.request("GET", f"/api/actors?{qs}")
            batch = resp.get("data") if isinstance(resp.get("data"), list) else []
            meta = resp.get("meta") if isinstance(resp.get("meta"), dict) else {}
            if total is None and meta.get("total") is not None:
                total = _safe_int(meta.get("total"))
            if not batch:
                break
            added = 0
            for item in batch:
                if not isinstance(item, dict):
                    continue
                actor_id = str(item.get("id") or "").strip()
                if actor_id and actor_id not in seen:
                    seen.add(actor_id)
                    actors.append(item)
                    added += 1
            if added == 0:
                break
            if total is not None and len(actors) >= total:
                break
            page += 1
        return actors

    def list_latest_avatar_audit_sources(self, *, max_pages: int = 200) -> dict[str, tuple[str, str]]:
        """返回每个演员最近一次 update_avatar 审计记录的 (source, created_at)。"""
        latest: dict[str, tuple[str, str]] = {}
        before_id: Any = None
        for _ in range(max(1, int(max_pages))):
            params = {"action": "update_avatar", "limit": "50"}
            if before_id is not None:
                params["before_id"] = str(before_id)
            qs = urllib.parse.urlencode(params)
            resp = self.request("GET", f"/api/audit/records?{qs}")
            rows = resp.get("data") if isinstance(resp.get("data"), list) else []
            meta = resp.get("meta") if isinstance(resp.get("meta"), dict) else {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                target_id = str(row.get("target_id") or "").strip()
                if not target_id or target_id in latest:
                    continue
                detail = row.get("detail")
                if isinstance(detail, str):
                    try:
                        detail = json.loads(detail)
                    except Exception:
                        detail = {}
                if not isinstance(detail, dict):
                    detail = {}
                source = str(detail.get("source") or "").strip().lower()
                created_at = str(row.get("created_at") or "").strip()
                latest[target_id] = (source, created_at)
            if not meta.get("has_more") or not meta.get("next_before_id"):
                break
            before_id = meta["next_before_id"]
        return latest

    def get_mystery_candidates(self, actor_id: str) -> list[dict[str, Any]]:
        quoted = urllib.parse.quote(str(actor_id), safe="")
        resp = self.request("GET", f"/api/actors/{quoted}/candidates?source=mystery")
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        errors = data.get("errors") if isinstance(data.get("errors"), dict) else {}
        if errors.get("mystery"):
            raise NonoApiError(f"神秘分享候选查询失败：{errors['mystery']}")
        candidates_map = data.get("candidates") if isinstance(data.get("candidates"), dict) else {}
        raw = candidates_map.get("mystery")
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict) and str(item.get("url") or "").strip()]

    def apply_avatar(self, actor_id: str, url: str, *, source: str = "mystery") -> dict[str, Any]:
        quoted = urllib.parse.quote(str(actor_id), safe="")
        return self.request(
            "POST",
            f"/api/actors/{quoted}/avatar",
            {"source": str(source or "mystery"), "url": str(url)},
            retries=3,
        )


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
