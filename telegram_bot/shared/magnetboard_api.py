"""MagnetBoard（sehuatang-crawler）适配层：登录并调用「数据交换中心 → 导入数据」接口。

接口来自其前端：POST /api/auth/login（Cookie 会话）与 POST /api/data/import（multipart）。
功能模块只依赖 import_csv_sync，便于替换为直连数据库等其他实现。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from telegram_bot.shared.net import ensure_http_url

logger = logging.getLogger(__name__)

_AUTH_CACHE_TTL_SECONDS = 600.0
_SUBSCRIPTION_META_TTL_SECONDS = 60.0
_cache_lock = threading.RLock()
# (base_url, username, password) -> (headers_dict, cookies_list[(name, value, domain, path)], expires_mono)
_auth_cache: dict[tuple[str, str, str], tuple[dict[str, str], list[tuple[str, str, str, str]], float]] = {}
# (base_url, username) -> (subs_list, blacklist_dict, expires_mono)
_sub_meta_cache: dict[tuple[str, str], tuple[list[dict[str, Any]], dict[str, list[str]], float]] = {}


def clear_magnetboard_caches() -> None:
    """清空进程内 MagnetBoard 认证与订阅元数据缓存（测试或切换账号时可用）。"""
    with _cache_lock:
        _auth_cache.clear()
        _sub_meta_cache.clear()


def _is_mock_httpx_client(client: Any) -> bool:
    import httpx

    return not hasattr(client, "cookies") or isinstance(getattr(client, "_transport", None), httpx.MockTransport)


def _apply_cached_auth(client: Any, base: str, username: str, password: str) -> dict[str, str] | None:
    if _is_mock_httpx_client(client):
        return None
    key = (base, username, password)
    now = time.monotonic()
    with _cache_lock:
        entry = _auth_cache.get(key)
        if entry is None or entry[2] <= now:
            _auth_cache.pop(key, None)
            return None
        headers, cookies, _ = entry
    for name, value, domain, path in cookies:
        try:
            client.cookies.set(name, value, domain=domain, path=path)
        except Exception:
            client.cookies.set(name, value)
    return dict(headers)


def _store_cached_auth(client: Any, base: str, username: str, password: str, headers: dict[str, str]) -> None:
    if _is_mock_httpx_client(client):
        return
    cookies: list[tuple[str, str, str, str]] = []
    jar = getattr(client.cookies, "jar", None)
    if jar is not None:
        for cookie in jar:
            cookies.append((cookie.name, cookie.value or "", cookie.domain or "", cookie.path or "/"))
    with _cache_lock:
        if len(_auth_cache) >= 16:
            _auth_cache.clear()
        _auth_cache[(base, username, password)] = (
            dict(headers),
            cookies,
            time.monotonic() + _AUTH_CACHE_TTL_SECONDS,
        )


def _invalidate_cached_auth(base: str, username: str, password: str) -> None:
    with _cache_lock:
        _auth_cache.pop((base, username, password), None)


def _login_cached(client: Any, base: str, username: str, password: str) -> tuple[dict[str, str], bool]:
    """优先复用有效登录会话，返回 (headers, from_cache)。"""
    cached = _apply_cached_auth(client, base, username, password)
    if cached is not None:
        return cached, True
    headers = _login(client, base, username, password)
    _store_cached_auth(client, base, username, password, headers)
    return headers, False


def _get_subscription_meta_cached(
    client: Any,
    base: str,
    username: str,
    password: str,
    headers: dict[str, str],
) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, str]]:
    """短 TTL（60s）缓存女演员订阅列表与黑名单配置，避免连续频道消息重复分页拉取。"""
    use_cache = not _is_mock_httpx_client(client)
    cache_key = (base, username)
    if use_cache:
        now = time.monotonic()
        with _cache_lock:
            cached = _sub_meta_cache.get(cache_key)
            if cached is not None and cached[2] > now:
                return list(cached[0]), {k: list(v) for k, v in cached[1].items()}, headers
    try:
        subs = _fetch_actor_subscriptions(client, base, headers)
    except MagnetBoardError as exc:
        if "401" not in str(exc) or not use_cache:
            raise
        _invalidate_cached_auth(base, username, password)
        client.cookies.clear()
        headers = _login(client, base, username, password)
        _store_cached_auth(client, base, username, password, headers)
        subs = _fetch_actor_subscriptions(client, base, headers)
    blacklist = _fetch_subscription_blacklist(client, base, headers)
    if use_cache:
        with _cache_lock:
            if len(_sub_meta_cache) >= 16:
                _sub_meta_cache.clear()
            _sub_meta_cache[cache_key] = (
                list(subs),
                {k: list(v) for k, v in blacklist.items()},
                time.monotonic() + _SUBSCRIPTION_META_TTL_SECONDS,
            )
    return subs, blacklist, headers


class MagnetBoardError(RuntimeError):
    pass


# 与 /api/data/export 导出的表头一致；导入时 id 不能为空但会被忽略（入库使用自增 id），按 url 去重
CSV_COLUMNS = (
    "id,title,content,url,images,magnets,code,size,is_uncensored,author,forum_id,forum_type,magnet_hash,"
    "published_at,created_at,source_site,duration,resolution,format,language,subtitles,cover_url,"
    "local_cover_path,screenshot_urls,local_screenshot_paths,poster_urls,tags,categories,download_count,"
    "view_count,rating,in_emby,emby_item_id,emby_checked_at,image_download_status,image_retry_count,"
    "image_last_attempt_at,image_error_message,is_downloaded"
).split(",")
_CSV_DEFAULTS = {"images": "[]", "is_uncensored": "False", "subtitles": "False", "is_downloaded": "False"}

# 与 /api/posts/export 导出的表头一致；/api/posts/import 使用 PostgreSQL COPY，要求严格按这 20 列顺序提供
POST_CSV_COLUMNS = (
    "id,title,tid,original_url,board_name,board_id,type_id,type_name,author,author_id,"
    "published_at,preview_image,images,magnet_link,attachments,is_read,is_locked,"
    "is_downloaded,subscription_id,created_at"
).split(",")
_POST_CSV_DEFAULTS = {
    "images": "[]",
    "attachments": "[]",
    "is_read": "false",
    "is_locked": "false",
    "is_downloaded": "false",
}


def write_import_csv(rows: Iterable[dict[str, Any]], path: Path, columns: list[str] | None = None) -> int:
    """按 MagnetBoard 导出格式写 CSV，未给出的列用默认值/留空，返回行数。columns 默认为 CSV_COLUMNS。"""
    count = 0
    with Path(path).open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns or CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            data = {**_CSV_DEFAULTS, **row}
            for key in ("magnets", "images", "tags"):
                if isinstance(data.get(key), list):
                    data[key] = json.dumps(data[key], ensure_ascii=False)
            writer.writerow(data)
            count += 1
    return count


def write_posts_csv(rows: Iterable[dict[str, Any]], path: Path) -> int:
    """按 MagnetBoard 色花综合帖子导出格式（严格 20 列）写 CSV，返回行数。"""
    count = 0
    with Path(path).open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=POST_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            data = {**_POST_CSV_DEFAULTS, **row}
            for key in ("images", "attachments"):
                if isinstance(data.get(key), (list, dict)):
                    data[key] = json.dumps(data[key], ensure_ascii=False)
            writer.writerow(data)
            count += 1
    return count


def import_csv_sync(
    base_url: str,
    username: str,
    password: str,
    file_path: Path,
    file_name: str,
    *,
    update_existing: bool = False,
    skip_duplicates: bool = True,
    timeout: float = 1800.0,
) -> dict[str, Any]:
    """同步登录并上传 CSV，返回导入接口的 JSON。请在 asyncio.to_thread 中调用。

    momo v2.0.0（Go）在 /api/data/import?update_existing=true 时会按数字主键 id 执行
    ON CONFLICT(id) DO UPDATE；群聊/频道 CSV 往往携带行号、消息号或他人库 ID，
    因此 update_existing=True 时统一走服务端按 url/import_identity 合并的 /api/data/import-jobs。
    """
    if update_existing:
        return import_resource_csv_sync(
            base_url,
            username,
            password,
            file_path,
            file_name,
            update_existing=True,
            timeout=timeout,
        )

    import httpx  # openai SDK 的依赖，运行环境已安装

    base = ensure_http_url(base_url).rstrip("/")
    # 上传/导入耗时随文件大小增长，读超时放宽到 timeout；连接超时保持较短
    client_timeout = httpx.Timeout(timeout, connect=15.0)
    params = {
        "update_existing": "false",
        "skip_duplicates": "true" if skip_duplicates else "false",
    }
    with httpx.Client(timeout=client_timeout, follow_redirects=False) as client:
        headers, from_cache = _login_cached(client, base, username, password)
        with Path(file_path).open("rb") as fh:
            response = client.post(
                f"{base}/api/data/import",
                params=params,
                headers=headers,
                files={"file": (file_name, fh, "text/csv")},
            )
        if response.status_code == 401 and from_cache:
            _invalidate_cached_auth(base, username, password)
            client.cookies.clear()
            headers = _login(client, base, username, password)
            _store_cached_auth(client, base, username, password, headers)
            with Path(file_path).open("rb") as fh:
                response = client.post(
                    f"{base}/api/data/import",
                    params=params,
                    headers=headers,
                    files={"file": (file_name, fh, "text/csv")},
                )
        payload = _json_or_empty(response)
        if response.status_code >= 400 or payload.get("success") is False:
            raise MagnetBoardError(f"MagnetBoard 导入失败（{response.status_code}）：{_error_text(payload, response)}")
        return payload


def import_posts_csv_sync(
    base_url: str,
    username: str,
    password: str,
    file_path: Path,
    file_name: str,
    *,
    merge_strategy: str = "add",
    validate_data: bool = True,
    timeout: float = 1800.0,
) -> dict[str, Any]:
    """同步登录并上传色花综合帖子 CSV（POST /api/posts/import），写入独立 posts 表。请在 asyncio.to_thread 中调用。"""
    import httpx

    base = ensure_http_url(base_url).rstrip("/")
    client_timeout = httpx.Timeout(timeout, connect=15.0)
    with httpx.Client(timeout=client_timeout, follow_redirects=False) as client:
        headers, from_cache = _login_cached(client, base, username, password)
        with Path(file_path).open("rb") as fh:
            response = client.post(
                f"{base}/api/posts/import",
                params={
                    "merge_strategy": merge_strategy,
                    "validate_data": "true" if validate_data else "false",
                },
                headers=headers,
                files={"file": (file_name, fh, "text/csv")},
            )
        if response.status_code == 401 and from_cache:
            _invalidate_cached_auth(base, username, password)
            client.cookies.clear()
            headers = _login(client, base, username, password)
            _store_cached_auth(client, base, username, password, headers)
            with Path(file_path).open("rb") as fh:
                response = client.post(
                    f"{base}/api/posts/import",
                    params={
                        "merge_strategy": merge_strategy,
                        "validate_data": "true" if validate_data else "false",
                    },
                    headers=headers,
                    files={"file": (file_name, fh, "text/csv")},
                )
        payload = _json_or_empty(response)
        if response.status_code >= 400 or payload.get("success") is False:
            raise MagnetBoardError(
                f"MagnetBoard 帖子导入失败（{response.status_code}）：{_error_text(payload, response)}"
            )
        return payload


def import_resource_csv_sync(
    base_url: str,
    username: str,
    password: str,
    file_path: Path,
    file_name: str,
    *,
    update_existing: bool = False,
    timeout: float = 1800.0,
    poll_seconds: float = 2.0,
    sleep: Any = None,
) -> dict[str, Any]:
    """外部来源资源导入（2026-10-26 起的 MagnetBoard 新接口）：提交导入任务并等待完成。

    与 /api/data/import 相比：会写 forum_name 并由服务端计算 import_identity，支持 update_existing
    更新已有记录；auto_push=false 即“仅入库，不自动推送”。返回 {"success": True, "data": stats}。
    """
    import time
    import uuid

    import httpx

    wait = sleep or time.sleep
    base = ensure_http_url(base_url).rstrip("/")
    with httpx.Client(timeout=httpx.Timeout(300.0, connect=15.0), follow_redirects=False) as client:
        headers, from_cache = _login_cached(client, base, username, password)
        params = {
            "submission_key": uuid.uuid4().hex,  # 防止同一次提交被重复创建
            "update_existing": "true" if update_existing else "false",
            "auto_push": "false",
        }
        with Path(file_path).open("rb") as fh:
            response = client.post(
                f"{base}/api/data/import-jobs",
                params=params,
                headers=headers,
                files={"file": (file_name, fh, "text/csv")},
            )
        if response.status_code == 401 and from_cache:
            _invalidate_cached_auth(base, username, password)
            client.cookies.clear()
            headers = _login(client, base, username, password)
            _store_cached_auth(client, base, username, password, headers)
            with Path(file_path).open("rb") as fh:
                response = client.post(
                    f"{base}/api/data/import-jobs",
                    params=params,
                    headers=headers,
                    files={"file": (file_name, fh, "text/csv")},
                )
        job = _json_or_empty(response)
        if response.status_code >= 400 or not job.get("id"):
            raise MagnetBoardError(f"MagnetBoard 创建导入任务失败（{response.status_code}）：{_error_text(job, response)}")
        deadline = time.monotonic() + timeout
        while True:
            status = job.get("status")
            if status == "completed":
                return {"success": True, "data": job.get("stats") or {}}
            if status in {"failed", "cancelled", "canceled", "aborted", "error"}:
                stats = job.get("stats") or {}
                detail = stats.get("message") or json.dumps(stats.get("errors") or [], ensure_ascii=False)[:200]
                raise MagnetBoardError(f"MagnetBoard 导入任务{status}：{detail}")
            if time.monotonic() > deadline:
                raise MagnetBoardError(f"MagnetBoard 导入任务超时（{job.get('id')}）")
            wait(poll_seconds)
            result = client.get(f"{base}/api/data/import-jobs/{job['id']}", headers=headers)
            payload = _json_or_empty(result)
            if result.status_code >= 400 or payload.get("success") is False:
                raise MagnetBoardError(f"MagnetBoard 查询导入进度失败（{result.status_code}）：{_error_text(payload, result)}")
            # 实测直接返回任务对象；前端代码按 {success, data} 取，两种都兼容
            job = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            if not job.get("id"):
                raise MagnetBoardError("MagnetBoard 导入进度返回格式无法识别")


def enrich_images_sync(
    base_url: str,
    username: str,
    password: str,
    rows: list[dict[str, Any]],
    *,
    exclude_source: str,
    timeout: float = 30.0,
    workers: int = 4,
) -> dict[str, int]:
    """按番号给 rows 补 cover_url/images（就地修改）：先复用库内其他来源同番号记录的图，再查 JavDB 封面。

    单条查询失败只跳过该条，不影响导入。返回 {"local": n, "javdb": n, "missing": n}。
    """
    import httpx

    from concurrent.futures import ThreadPoolExecutor

    stats = {"local": 0, "javdb": 0, "missing": 0}
    base = ensure_http_url(base_url).rstrip("/")
    codes = sorted({str(row.get("code") or "").strip().upper() for row in rows} - {""})
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False) as client:
        headers, _ = _login_cached(client, base, username, password)
        # 本地按番号搜索单次约 2 秒，全量时并发查询
        if len(codes) <= 1:
            found_by_code = {code: _find_images(client, base, headers, code, exclude_source) for code in codes}
        else:
            with ThreadPoolExecutor(max_workers=max(1, min(workers, len(codes)))) as pool:
                found_by_code = dict(zip(codes, pool.map(lambda code: _find_images(client, base, headers, code, exclude_source), codes)))
        for row in rows:
            found = found_by_code.get(str(row.get("code") or "").strip().upper())
            if found is None:
                stats["missing"] += 1
                continue
            source, row["cover_url"], images = found
            row["images"] = json.dumps(images, ensure_ascii=False)
            stats[source] += 1
    return stats


def _find_images(client: Any, base: str, headers: dict[str, str], code: str, exclude_source: str) -> tuple[str, str, list[str]] | None:
    """返回 (来源 local/javdb, 封面, 图片列表)。"""
    try:
        response = client.get(f"{base}/api/magnets", params={"q": code, "page": 1, "page_size": 20}, headers=headers)
        items = ((_json_or_empty(response).get("data") or {}).get("data")) or []
        for item in items:
            if not isinstance(item, dict) or str(item.get("code") or "").upper() != code.upper():
                continue
            if item.get("source_site") == exclude_source or not item.get("cover_url"):
                continue
            images = item.get("images") if isinstance(item.get("images"), list) else []
            return "local", str(item["cover_url"]), [str(url) for url in images if url] or [str(item["cover_url"])]
    except Exception:
        logger.warning("MagnetBoard local image lookup failed for %s", code, exc_info=True)
    try:
        response = client.get(f"{base}/api/javdb/search/movies", params={"keyword": code, "limit": 5}, headers=headers)
        payload = _json_or_empty(response)
        movies = (payload.get("data") or {}).get("movies") or payload.get("movies") or []
        for movie in movies:
            if isinstance(movie, dict) and str(movie.get("number") or "").upper() == code.upper() and movie.get("cover_url"):
                return "javdb", str(movie["cover_url"]), [str(movie["cover_url"])]
    except Exception:
        logger.warning("MagnetBoard JavDB lookup failed for %s", code, exc_info=True)
    return None


def export_csv_sync(
    base_url: str,
    username: str,
    password: str,
    *,
    source_site: str,
    timeout: float = 300.0,
) -> str:
    """调用「数据交换中心 → 导出数据」，返回指定来源的 CSV 文本。"""
    import httpx

    base = ensure_http_url(base_url).rstrip("/")
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False) as client:
        headers, from_cache = _login_cached(client, base, username, password)
        response = client.post(f"{base}/api/data/export", json={"source_site": source_site}, headers=headers)
        if response.status_code == 401 and from_cache:
            _invalidate_cached_auth(base, username, password)
            client.cookies.clear()
            headers = _login(client, base, username, password)
            _store_cached_auth(client, base, username, password, headers)
            response = client.post(f"{base}/api/data/export", json={"source_site": source_site}, headers=headers)
        if response.status_code >= 400:
            raise MagnetBoardError(f"MagnetBoard 导出失败（{response.status_code}）：{_error_text(_json_or_empty(response), response)}")
        return response.content.decode("utf-8-sig")


def delete_source_records_sync(
    base_url: str,
    username: str,
    password: str,
    *,
    source_site: str,
    timeout: float = 300.0,
    chunk: int = 200,
    url_prefix: str = "",
) -> int:
    """删除某来源的全部记录（导入接口不支持更新已有记录，重建时先删后导）。返回删除条数。

    记录 id 取自导出 CSV，只删 source_site 匹配的行；给了 url_prefix 时只删 url 以它开头的行
    （频道来源，不动同来源的 AVDB 记录）。
    """
    import httpx

    if not source_site or source_site in {"sehuatang", "agaghhh"}:
        raise MagnetBoardError(f"拒绝删除来源 {source_site!r} 的记录")
    base = ensure_http_url(base_url).rstrip("/")
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False) as client:
        headers = _login(client, base, username, password)
        response = client.post(f"{base}/api/data/export", json={"source_site": source_site}, headers=headers)
        if response.status_code >= 400:
            raise MagnetBoardError(f"MagnetBoard 导出失败（{response.status_code}）")
        reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
        ids = [
            int(row["id"])
            for row in reader
            if row.get("source_site") == source_site
            and (row.get("url") or "").startswith(url_prefix)
            and str(row.get("id") or "").isdigit()
        ]
        _batch_delete(client, base, headers, ids, chunk)
        return len(ids)


def delete_records_sync(
    base_url: str,
    username: str,
    password: str,
    record_ids: list[int],
    *,
    timeout: float = 300.0,
) -> int:
    """按 MagnetBoard 记录 id 批量删除，返回请求删除的条数。"""
    import httpx

    if not record_ids:
        return 0
    base = ensure_http_url(base_url).rstrip("/")
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False) as client:
        headers = _login(client, base, username, password)
        _batch_delete(client, base, headers, [int(item) for item in record_ids], 200)
    return len(record_ids)


def _batch_delete(client: Any, base: str, headers: dict[str, str], ids: list[int], chunk: int) -> None:
    for start in range(0, len(ids), chunk):
        result = client.post(f"{base}/api/magnets/batch-delete", json={"record_ids": ids[start : start + chunk]}, headers=headers)
        payload = _json_or_empty(result)
        if result.status_code >= 400 or payload.get("success") is False:
            raise MagnetBoardError(f"MagnetBoard 批量删除失败（{result.status_code}）：{_error_text(payload, result)}")


def _login(client: Any, base: str, username: str, password: str) -> dict[str, str]:
    login = client.post(
        f"{base}/api/auth/login",
        json={"username": username, "password": password, "remember_me": False},
    )
    login_data = _json_or_empty(login)
    if login.status_code >= 400 or login_data.get("success") is False:
        raise MagnetBoardError(f"MagnetBoard 登录失败（{login.status_code}）：{_error_text(login_data, login)}")
    headers: dict[str, str] = {}
    token = login_data.get("access_token") or login_data.get("token")
    if isinstance(token, str) and token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def summarize_import_result(payload: dict[str, Any], limit: int = 300) -> str:
    """把导入接口返回压缩成一行日志/状态文本。"""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _json_or_empty(response: Any) -> dict[str, Any]:
    try:
        data = response.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {"data": data}


def _error_text(payload: dict[str, Any], response: Any) -> str:
    for key in ("detail", "message", "error"):
        value = payload.get(key)
        if isinstance(value, dict):
            nested = next((str(value.get(k) or "").strip() for k in ("message", "detail", "error", "reason") if value.get(k)), "")
            code = str(value.get("code") or "").strip()
            if nested and code and code not in nested:
                return f"{nested}（{code}）"
            if nested or code:
                return nested or code
            return json.dumps(value, ensure_ascii=False)[:200]
        if value:
            return str(value)
    return str(getattr(response, "text", "") or "")[:200] or "未知错误"


def _norm_actor_name(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _subscription_auto_push_enabled(sub: dict[str, Any]) -> bool:
    if not sub.get("enabled", True):
        return False
    if sub.get("auto_push") is False:
        return False
    filter_rules = sub.get("filter_rules")
    if isinstance(filter_rules, dict) and filter_rules.get("auto_push") is False:
        return False
    return True


def _fetch_actor_subscriptions(client: Any, base: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    """分页拉取 momo 中全部已启用且开启自动推送的女演员订阅。"""
    subs: list[dict[str, Any]] = []
    page = 1
    while page <= 50:
        response = client.get(
            f"{base}/api/javdb/subscriptions",
            params={"subscription_type": "actor", "page": page, "page_size": 100},
            headers=headers,
        )
        payload = _json_or_empty(response)
        if response.status_code >= 400 or payload.get("success") is False:
            raise MagnetBoardError(
                f"MagnetBoard 获取女演员订阅失败（{response.status_code}）：{_error_text(payload, response)}"
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        items = data.get("subscriptions") if isinstance(data.get("subscriptions"), list) else []
        for item in items:
            if isinstance(item, dict) and _subscription_auto_push_enabled(item):
                subs.append(item)
        total_pages = int(data.get("total_pages") or payload.get("total_pages") or 1)
        if page >= total_pages or not items:
            break
        page += 1
    return subs


def _fetch_subscription_blacklist(client: Any, base: str, headers: dict[str, str]) -> dict[str, list[str]]:
    """拉取 momo 订阅黑名单配置；失败时返回空黑名单，不中断主流程。"""
    empty = {
        "code_keywords": [],
        "title_keywords": [],
        "tag_names": [],
        "actor_names": [],
    }
    try:
        response = client.get(f"{base}/api/javdb/subscription-config", headers=headers)
        payload = _json_or_empty(response)
        if response.status_code >= 400 or payload.get("success") is False:
            logger.warning("MagnetBoard subscription-config lookup failed (%s)", response.status_code)
            return empty
        cfg = payload.get("config") or payload.get("data") or payload
        if not isinstance(cfg, dict):
            return empty

        def _str_list(key: str) -> list[str]:
            raw = cfg.get(key)
            if not isinstance(raw, list):
                return []
            return [str(x).strip() for x in raw if str(x or "").strip()]

        return {
            "code_keywords": _str_list("blacklist_code_keywords"),
            "title_keywords": _str_list("blacklist_title_keywords"),
            "tag_names": _str_list("blacklist_tag_names"),
            "actor_names": _str_list("blacklist_actor_names"),
        }
    except Exception:
        logger.warning("MagnetBoard subscription-config lookup failed", exc_info=True)
        return empty


def _match_code_blacklist(code: str, keywords: list[str]) -> str:
    code_upper = code.strip().upper()
    if not code_upper:
        return ""
    code_prefix = code_upper.split("-", 1)[0]
    for raw in keywords:
        kw = raw.strip().upper()
        if not kw:
            continue
        if "-" in kw:
            if code_upper.startswith(kw):
                return raw
        elif code_prefix == kw or code_upper == kw:
            return raw
    return ""


def _match_title_blacklist(title: str, keywords: list[str]) -> str:
    text = str(title or "").strip()
    if not text:
        return ""
    lowered = text.casefold()
    for raw in keywords:
        kw = raw.strip()
        if not kw:
            continue
        if kw.isascii() and kw.isalnum() and len(kw) <= 3:
            if re.search(rf"(?<![A-Za-z]){re.escape(kw)}(?![A-Za-z])", text, re.IGNORECASE):
                return raw
        elif kw.casefold() in lowered:
            return raw
    return ""


def _match_tag_blacklist(tags: Iterable[Any], blacklist_tags: list[str]) -> str:
    if not blacklist_tags:
        return ""
    blocked = {item.strip().casefold(): item for item in blacklist_tags if item.strip()}
    for tag in tags:
        name = str(tag.get("name") if isinstance(tag, dict) else tag or "").strip()
        if name and name.casefold() in blocked:
            return blocked[name.casefold()]
    return ""


def _match_actor_blacklist(actors: Iterable[Any], blacklist_actors: list[str]) -> str:
    if not blacklist_actors:
        return ""
    blocked = {_norm_actor_name(item): item for item in blacklist_actors if _norm_actor_name(item)}
    for actor in actors:
        name = str(actor.get("name") if isinstance(actor, dict) else actor or "").strip()
        norm = _norm_actor_name(name)
        if norm and norm in blocked:
            return blocked[norm]
    return ""


def _extract_badge_labels(badges: Any) -> list[str]:
    if not isinstance(badges, list):
        return []
    labels: list[str] = []
    for badge in badges:
        label = str(badge.get("label") if isinstance(badge, dict) else badge or "").strip()
        if label and label not in labels:
            labels.append(label)
    return labels


def _matching_upgrade_badge(badge_labels: Iterable[str], hints: Iterable[str]) -> str:
    cleaned_hints = [str(h or "").strip().casefold() for h in hints if str(h or "").strip()]
    if not cleaned_hints:
        return ""
    for label in badge_labels:
        low = label.casefold()
        for hint in cleaned_hints:
            if low == hint or (len(hint) >= 2 and hint in low):
                return label
    return ""


def _lookup_javdb_movie(client: Any, base: str, headers: dict[str, str], code: str) -> dict[str, Any] | None:
    """按番号查 JavDB 搜索与影片详情，返回完整影片对象（含 actors/tags/in_emby/emby_badges）。"""
    target_upper = code.strip().upper()
    target_compact = target_upper.replace("-", "")
    response = client.get(
        f"{base}/api/javdb/search/movies",
        params={"keyword": code, "limit": 5},
        headers=headers,
    )
    payload = _json_or_empty(response)
    if response.status_code >= 400 or payload.get("success") is False:
        raise MagnetBoardError(f"JavDB 搜索失败（{response.status_code}）：{_error_text(payload, response)}")
    movies = (payload.get("data") or {}).get("movies") or payload.get("movies") or []
    matched_summary: dict[str, Any] | None = None
    fallback_summary: dict[str, Any] | None = None
    for item in movies:
        if not isinstance(item, dict):
            continue
        number = str(item.get("number") or "").strip().upper()
        if number == target_upper:
            matched_summary = item
            break
        if fallback_summary is None and number.replace("-", "") == target_compact:
            fallback_summary = item
    summary = matched_summary or fallback_summary
    if summary is None:
        return None

    movie_id = str(summary.get("id") or "").strip()
    if not movie_id:
        return summary

    detail_resp = client.get(f"{base}/api/javdb/movies/{movie_id}", headers=headers)
    detail_payload = _json_or_empty(detail_resp)
    if detail_resp.status_code >= 400 or detail_payload.get("success") is False:
        raise MagnetBoardError(f"JavDB 详情获取失败（{detail_resp.status_code}）：{_error_text(detail_payload, detail_resp)}")
    data = detail_payload.get("data") if isinstance(detail_payload.get("data"), dict) else detail_payload
    movie = data.get("movie") if isinstance(data.get("movie"), dict) else data
    if not isinstance(movie, dict):
        movie = {}

    merged = dict(summary)
    merged.update(movie)
    merged["id"] = str(merged.get("id") or movie_id)
    merged["in_emby"] = bool(summary.get("in_emby") or movie.get("in_emby"))
    badges = _extract_badge_labels(summary.get("emby_badges"))
    for label in _extract_badge_labels(movie.get("emby_badges")):
        if label not in badges:
            badges.append(label)
    merged["emby_badges"] = badges
    return merged


def _lookup_imported_magnet(
    client: Any,
    base: str,
    headers: dict[str, str],
    row: dict[str, Any],
    source_site: str,
) -> dict[str, Any] | None:
    """查找刚入库的本条记录（用于获取 magnet_id、is_downloaded 与 Emby 徽章）。"""
    code = str(row.get("code") or "").strip()
    if not code:
        return None
    row_url = str(row.get("url") or "").strip()
    row_hash = str(row.get("magnet_hash") or "").strip().lower()
    raw_magnets = row.get("magnets")
    row_links = {str(x).strip() for x in raw_magnets if str(x or "").strip()} if isinstance(raw_magnets, list) else set()

    params: dict[str, Any] = {"q": code, "page": 1, "page_size": 20}
    if source_site:
        params["source_site"] = source_site
    items: list[Any] = []
    response = client.get(f"{base}/api/magnets", params=params, headers=headers)
    payload = _json_or_empty(response)
    if response.status_code < 400 and payload.get("success") is not False:
        items = ((payload.get("data") or {}).get("data")) or []
    if not items and source_site:
        fallback_resp = client.get(
            f"{base}/api/magnets",
            params={"q": code, "page": 1, "page_size": 20},
            headers=headers,
        )
        fallback_payload = _json_or_empty(fallback_resp)
        if fallback_resp.status_code < 400 and fallback_payload.get("success") is not False:
            items = ((fallback_payload.get("data") or {}).get("data")) or []
    candidates = [
        item
        for item in items
        if isinstance(item, dict) and (not source_site or str(item.get("source_site") or "") == source_site)
    ]
    if row_url:
        for item in candidates:
            if str(item.get("url") or "").strip() == row_url:
                return item
    if row_hash:
        for item in candidates:
            if str(item.get("magnet_hash") or "").strip().lower() == row_hash:
                return item
    if row_links:
        for item in candidates:
            item_links = item.get("magnets") if isinstance(item.get("magnets"), list) else []
            if any(str(link).strip() in row_links for link in item_links):
                return item
    return None


def _row_links(row: dict[str, Any]) -> list[str]:
    raw = row.get("magnets")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x or "").strip()]
        except ValueError:
            pass
        return [raw.strip()]
    return []


def auto_push_subscribed_actors_sync(
    base_url: str,
    username: str,
    password: str,
    rows: list[dict[str, Any]],
    *,
    source_site: str,
    upgrade_badge_hints: Iterable[str] = (),
    timeout: float = 45.0,
    request_delay: float = 0.25,
    sleep: Callable[[float], Any] | None = None,
) -> dict[int, dict[str, Any]]:
    """检测刚入库的频道影片是否属于 momo 已订阅女演员，命中后直推本条资源到 CD2 并同步标记已推送。

    返回 {message_id: {"status": pushed|skipped|failed|not_matched, "actor_names": [...], ...}}。
    单条失败不会中断其余行处理；请在 asyncio.to_thread 中调用。
    """
    import httpx

    wait = sleep or time.sleep
    results: dict[int, dict[str, Any]] = {}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        msg_id = int(row["id"])
        code = str(row.get("code") or "").strip()
        links = _row_links(row)
        if not code or not links:
            results[msg_id] = {
                "status": "not_matched",
                "actor_names": [],
                "reason": "无番号或链接，跳过订阅检测",
            }
            continue
        candidates.append(row)

    if not candidates:
        return results

    hints = [str(item).strip() for item in upgrade_badge_hints if str(item or "").strip()]
    base = ensure_http_url(base_url).rstrip("/")
    with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=False) as client:
        headers, _ = _login_cached(client, base, username, password)
        subs, blacklist, headers = _get_subscription_meta_cached(client, base, username, password, headers)
        if not subs:
            for row in candidates:
                results[int(row["id"])] = {
                    "status": "not_matched",
                    "actor_names": [],
                    "reason": "momo 暂无启用自动推送的女演员订阅",
                }
            return results

        by_actor_id: dict[str, dict[str, Any]] = {}
        by_actor_name: dict[str, dict[str, Any]] = {}
        for sub in subs:
            actor_id = str(sub.get("actor_id") or sub.get("target_id") or "").strip()
            if actor_id:
                by_actor_id[actor_id] = sub
            for field in ("actor_name", "actor_name_zht", "target_name"):
                norm = _norm_actor_name(sub.get(field))
                if norm and norm not in by_actor_name:
                    by_actor_name[norm] = sub

        movie_cache: dict[str, dict[str, Any] | None] = {}

        for idx, row in enumerate(candidates):
            msg_id = int(row["id"])
            code = str(row.get("code") or "").strip()
            row_title = str(row.get("title") or "").strip()
            forum_name = str(row.get("forum_name") or row.get("forum_type") or "").strip()

            blocked_code = _match_code_blacklist(code, blacklist["code_keywords"])
            if blocked_code:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": [],
                    "reason": f"命中 momo 番号黑名单（{blocked_code}），跳过推送",
                }
                continue

            blocked_title = _match_title_blacklist(row_title, blacklist["title_keywords"])
            if blocked_title:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": [],
                    "reason": f"命中 momo 标题黑名单（{blocked_title}），跳过推送",
                }
                continue

            code_key = code.upper()
            if code_key not in movie_cache:
                if idx > 0 and request_delay > 0:
                    wait(request_delay)
                try:
                    movie_cache[code_key] = _lookup_javdb_movie(client, base, headers, code)
                except Exception as exc:
                    logger.warning("JavDB movie lookup failed for %s: %s", code, exc)
                    results[msg_id] = {
                        "status": "failed",
                        "actor_names": [],
                        "reason": f"查询影片演员失败：{str(exc)[:140]}",
                    }
                    continue

            movie = movie_cache[code_key]
            if not isinstance(movie, dict):
                results[msg_id] = {
                    "status": "not_matched",
                    "actor_names": [],
                    "reason": "JavDB 未找到对应影片，跳过订阅检测",
                }
                continue

            movie_actors = movie.get("actors") if isinstance(movie.get("actors"), list) else []
            matched_subs: list[dict[str, Any]] = []
            seen_sub_ids: set[Any] = set()
            actor_names: list[str] = []
            for actor in movie_actors:
                if isinstance(actor, dict):
                    a_id = str(actor.get("id") or "").strip()
                    a_name = str(actor.get("name") or "").strip()
                else:
                    a_id = ""
                    a_name = str(actor or "").strip()
                sub = by_actor_id.get(a_id) if a_id else None
                if sub is None and a_name:
                    sub = by_actor_name.get(_norm_actor_name(a_name))
                if sub is None:
                    continue
                sub_id = sub.get("id")
                if sub_id in seen_sub_ids:
                    continue
                seen_sub_ids.add(sub_id)
                matched_subs.append(sub)
                display_name = str(
                    sub.get("actor_name_zht") or sub.get("actor_name") or sub.get("target_name") or a_name
                ).strip()
                if display_name and display_name not in actor_names:
                    actor_names.append(display_name)

            if not matched_subs:
                results[msg_id] = {
                    "status": "not_matched",
                    "actor_names": [],
                    "reason": "未命中已订阅女演员",
                }
                continue

            movie_title = str(movie.get("title") or row_title).strip()
            blocked_movie_title = _match_title_blacklist(movie_title, blacklist["title_keywords"])
            if blocked_movie_title:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "reason": f"命中 momo 标题黑名单（{blocked_movie_title}），跳过推送",
                }
                continue

            blocked_actor = _match_actor_blacklist(movie_actors, blacklist["actor_names"])
            if blocked_actor:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "reason": f"命中 momo 演员黑名单（{blocked_actor}），跳过推送",
                }
                continue

            all_tags: list[Any] = []
            if isinstance(movie.get("tags"), list):
                all_tags.extend(movie["tags"])
            if isinstance(row.get("tags"), list):
                all_tags.extend(row["tags"])
            blocked_tag = _match_tag_blacklist(all_tags, blacklist["tag_names"])
            if blocked_tag:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "reason": f"命中 momo 标签黑名单（{blocked_tag}），跳过推送",
                }
                continue

            magnet_record = _lookup_imported_magnet(client, base, headers, row, source_site)
            if isinstance(magnet_record, dict) and (
                magnet_record.get("is_downloaded") or magnet_record.get("is_pushed")
            ):
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "magnet_id": magnet_record.get("id"),
                    "reason": "本条资源在 momo 中已标记为已推送/已下载，跳过",
                }
                continue

            in_emby = bool(movie.get("in_emby") or (isinstance(magnet_record, dict) and magnet_record.get("in_emby")))
            badge_labels = _extract_badge_labels(movie.get("emby_badges"))
            if isinstance(magnet_record, dict):
                for label in _extract_badge_labels(magnet_record.get("emby_badges")):
                    if label not in badge_labels:
                        badge_labels.append(label)
            matched_badge = _matching_upgrade_badge(badge_labels, hints) if in_emby else ""
            if matched_badge:
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "magnet_id": magnet_record.get("id") if isinstance(magnet_record, dict) else None,
                    "reason": f"Emby 已有「{matched_badge}」版本，跳过重复推送",
                }
                continue

            record_links = (
                [str(x).strip() for x in magnet_record.get("magnets", []) if str(x or "").strip()]
                if isinstance(magnet_record, dict) and isinstance(magnet_record.get("magnets"), list)
                else []
            )
            magnet_url = (record_links or _row_links(row))[0]
            magnet_id = magnet_record.get("id") if isinstance(magnet_record, dict) else None
            push_title = (
                f"{code} - {row_title}"
                if code and row_title and not row_title.upper().startswith(code.upper())
                else (row_title or code)
            )
            push_body: dict[str, Any] = {
                "magnet_url": magnet_url,
                "title": push_title,
                "tags": [item for item in [forum_name, *actor_names] if item],
            }
            if isinstance(magnet_id, int):
                push_body["magnet_id"] = magnet_id

            try:
                push_resp = client.post(
                    f"{base}/api/downloader/push-magnet-to-clouddrive",
                    json=push_body,
                    headers=headers,
                )
                push_payload = _json_or_empty(push_resp)
            except Exception as exc:
                logger.warning("CD2 push request failed for %s: %s", code, exc)
                results[msg_id] = {
                    "status": "failed",
                    "actor_names": actor_names,
                    "magnet_id": magnet_id,
                    "reason": f"推送 CD2 失败：{str(exc)[:140]}",
                }
                continue

            push_status = str(push_payload.get("status") or "").strip().lower()
            if push_resp.status_code >= 400 or push_payload.get("success") is False or push_status == "failed":
                err_msg = _error_text(push_payload, push_resp)
                results[msg_id] = {
                    "status": "failed",
                    "actor_names": actor_names,
                    "magnet_id": magnet_id,
                    "reason": f"推送 CD2 失败：{err_msg[:140]}",
                }
                continue

            if push_payload.get("needs_path_selection") or push_status == "needs_path_selection":
                detail_msg = str(push_payload.get("message") or "").strip()
                reason = f"推送 CD2 需选择目录（{detail_msg[:100]}）" if detail_msg else "推送 CD2 需选择保存目录（未命中 momo 路径规则）"
                results[msg_id] = {
                    "status": "failed",
                    "actor_names": actor_names,
                    "magnet_id": magnet_id,
                    "reason": reason,
                }
                continue

            if push_payload.get("uncertain") or push_status == "uncertain":
                detail_msg = str(push_payload.get("message") or "").strip()
                reason = f"推送 CD2 结果未确认：{detail_msg[:100]}" if detail_msg else "推送 CD2 结果未确认，请人工核对"
                results[msg_id] = {
                    "status": "failed",
                    "actor_names": actor_names,
                    "magnet_id": magnet_id,
                    "reason": reason,
                }
                continue

            if push_payload.get("skipped") or push_status == "skipped":
                detail_msg = str(push_payload.get("message") or push_payload.get("reason") or "").strip()
                results[msg_id] = {
                    "status": "skipped",
                    "actor_names": actor_names,
                    "magnet_id": magnet_id,
                    "reason": detail_msg[:140] if detail_msg else "momo 已跳过推送 CD2",
                }
                continue

            push_data = push_payload.get("data") if isinstance(push_payload.get("data"), dict) else {}
            save_path = str(
                push_data.get("save_path")
                or push_data.get("target_path")
                or push_payload.get("save_path")
                or push_payload.get("target_path")
                or ""
            ).strip()

            # 推送成功后同步调用 mark-pushed 写入 momo 订阅已推送历史
            movie_id = str(movie.get("id") or "").strip()
            movie_cover_url = str(movie.get("cover_url") or row.get("cover_url") or "").strip()
            sub_ids = [sub["id"] for sub in matched_subs if sub.get("id") is not None]
            mark_pushed_ok = False
            if movie_id or code:
                mark_body: dict[str, Any] = {
                    "movie_id": movie_id or code,
                    "movie_code": code,
                    "movie_title": movie_title or row_title or code,
                }
                if movie_cover_url:
                    mark_body["movie_cover_url"] = movie_cover_url
                if sub_ids:
                    mark_body["subscription_id"] = sub_ids[0]
                try:
                    mark_resp = client.post(
                        f"{base}/api/javdb/subscriptions/mark-pushed",
                        json=mark_body,
                        headers=headers,
                    )
                    mark_payload = _json_or_empty(mark_resp)
                    mark_pushed_ok = mark_resp.status_code < 400 and mark_payload.get("success") is not False
                    if not mark_pushed_ok:
                        logger.warning(
                            "MagnetBoard mark-pushed failed for %s (%s): %s",
                            code,
                            mark_resp.status_code,
                            _error_text(mark_payload, mark_resp),
                        )
                except Exception:
                    logger.warning("MagnetBoard mark-pushed request failed for %s", code, exc_info=True)

            target_dir = save_path.rstrip("/").split("/")[-1] if save_path else "默认目录"
            upgrade_note = "（升级替换有码版）" if in_emby else ""
            mark_note = "，已标记订阅已推" if mark_pushed_ok else "（标记已推未确认）"
            results[msg_id] = {
                "status": "pushed",
                "actor_names": actor_names,
                "subscription_ids": sub_ids,
                "movie_id": movie_id,
                "magnet_id": magnet_id,
                "save_path": save_path,
                "mark_pushed_ok": mark_pushed_ok,
                "reason": f"已推 CD2 → {target_dir}{upgrade_note}{mark_note}",
            }

    return results
