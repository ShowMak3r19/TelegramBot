"""Docker 镜像更新检查器：以 GHCR 最新已发布镜像为准检测更新并拉取对应 commit 更新日志。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from telegram_bot import __version__
from telegram_bot.admin.changelog import load_changelog, parse_changelog
from telegram_bot.shared.net import urlopen_with_proxy

logger = logging.getLogger(__name__)

DEFAULT_UPDATE_IMAGE = "ghcr.io/showmak3r19/telegrambot:latest"
DEFAULT_UPDATE_REPO = "ShowMak3r19/TelegramBot"
DEFAULT_CHECK_INTERVAL_SECONDS = 6 * 3600
DEFAULT_STARTUP_DELAY_SECONDS = 15.0
DEFAULT_UPGRADE_COMMAND = "docker compose pull && docker compose up -d"

_SEMVER_RE = re.compile(
    r"^[vV]?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:-(?P<prerelease>[0-9A-Za-z.-]+))?"
    r"(?:\+[0-9A-Za-z.-]+)?$"
)
_REVISION_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_INIT_VERSION_RE = re.compile(r'__version__\s*=\s*["\']([^"\']+)["\']')
_MANIFEST_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
_USER_AGENT = "Telebot-UpdateChecker/1.0"
_MAX_REMOTE_CHANGELOG_BYTES = 2 * 1024 * 1024


class UpdateCheckError(RuntimeError):
    """远端镜像检查失败时的友好异常。"""


def parse_semver(raw: str | None) -> tuple[int, int, int, int, tuple[tuple[int, int | str], ...]] | None:
    """解析语义化版本号用于严格排序与比较；非合法 semver 返回 None。"""
    text = str(raw or "").strip()
    match = _SEMVER_RE.fullmatch(text)
    if not match:
        return None
    major = int(match.group("major"))
    minor = int(match.group("minor"))
    patch = int(match.group("patch"))
    prerelease = match.group("prerelease")
    if not prerelease:
        return (major, minor, patch, 1, ())
    parts: list[tuple[int, int | str]] = []
    for token in prerelease.split("."):
        if token.isdigit():
            parts.append((0, int(token)))
        else:
            parts.append((1, token.lower()))
    return (major, minor, patch, 0, tuple(parts))


def compare_versions(left: str | None, right: str | None) -> int:
    """比较两个语义化版本号：left > right 返回 1，相等返回 0，否则返回 -1。"""
    parsed_left = parse_semver(left)
    parsed_right = parse_semver(right)
    if parsed_left is None or parsed_right is None:
        return 0
    if parsed_left > parsed_right:
        return 1
    if parsed_left < parsed_right:
        return -1
    return 0


def parse_image_reference(image_ref: str) -> tuple[str, str, str]:
    """解析镜像引用为 (registry, repository, tag)，默认按 ghcr.io + latest 处理。"""
    cleaned = str(image_ref or "").strip() or DEFAULT_UPDATE_IMAGE
    if "@" in cleaned:
        cleaned = cleaned.split("@", 1)[0]
    first_slash = cleaned.find("/")
    if first_slash > 0 and ("." in cleaned[:first_slash] or ":" in cleaned[:first_slash]):
        registry = cleaned[:first_slash].lower()
        remainder = cleaned[first_slash + 1 :]
    else:
        registry = "ghcr.io"
        remainder = cleaned
    last_colon = remainder.rfind(":")
    last_slash = remainder.rfind("/")
    if last_colon > last_slash:
        repository = remainder[:last_colon].strip("/").lower()
        tag = remainder[last_colon + 1 :].strip() or "latest"
    else:
        repository = remainder.strip("/").lower()
        tag = "latest"
    if not repository:
        raise UpdateCheckError(f"无效的镜像名称：{image_ref!r}")
    return registry, repository, tag


def _runtime_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        return "amd64"
    if machine in {"aarch64", "arm64"}:
        return "arm64"
    return "amd64"


def _extract_repo_from_source(source_url: str, fallback_repo: str) -> str:
    candidate = str(source_url or "").strip()
    if candidate:
        parsed = urllib.parse.urlparse(candidate)
        if parsed.netloc.lower() in {"github.com", "www.github.com"}:
            parts = [seg for seg in parsed.path.strip("/").split("/") if seg]
            if len(parts) >= 2:
                owner = parts[0]
                repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
                slug = f"{owner}/{repo}"
                if _REPO_RE.fullmatch(slug):
                    return slug
    cleaned_fallback = str(fallback_repo or DEFAULT_UPDATE_REPO).strip().strip("/")
    return cleaned_fallback if _REPO_RE.fullmatch(cleaned_fallback) else DEFAULT_UPDATE_REPO


def _http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 12.0,
    max_bytes: int = _MAX_REMOTE_CHANGELOG_BYTES,
) -> tuple[bytes, dict[str, str]]:
    req_headers = {"User-Agent": _USER_AGENT}
    if headers:
        req_headers.update(headers)
    request = urllib.request.Request(url, headers=req_headers, method="GET")
    try:
        with urlopen_with_proxy(request, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise UpdateCheckError("远端响应体积超出限制")
            resp_headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            return raw, resp_headers
    except urllib.error.HTTPError as exc:
        raise UpdateCheckError(f"远端服务返回 HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise UpdateCheckError(f"无法连接远端服务：{reason}") from exc
    except TimeoutError as exc:
        raise UpdateCheckError("连接远端镜像仓库超时") from exc
    except OSError as exc:
        raise UpdateCheckError(f"网络请求失败：{exc}") from exc


def _select_platform_manifest(manifests: list[dict[str, Any]], preferred_arch: str) -> dict[str, Any] | None:
    valid: list[dict[str, Any]] = []
    for item in manifests:
        if not isinstance(item, dict) or not item.get("digest"):
            continue
        plat = item.get("platform") or {}
        os_name = str(plat.get("os") or "").lower()
        arch = str(plat.get("architecture") or "").lower()
        if os_name == "unknown" or arch == "unknown":
            continue
        if (item.get("annotations") or {}).get("vnd.docker.reference.type") == "attestation-manifest":
            continue
        valid.append(item)
    for item in valid:
        plat = item.get("platform") or {}
        if str(plat.get("os") or "").lower() == "linux" and str(plat.get("architecture") or "").lower() == preferred_arch:
            return item
    for item in valid:
        plat = item.get("platform") or {}
        if str(plat.get("os") or "").lower() == "linux" and str(plat.get("architecture") or "").lower() == "amd64":
            return item
    return valid[0] if valid else None


def fetch_ghcr_image_metadata(
    image_ref: str = DEFAULT_UPDATE_IMAGE,
    *,
    timeout: float = 12.0,
    preferred_arch: str | None = None,
    http_get: Callable[..., tuple[bytes, dict[str, str]]] = _http_get_bytes,
) -> dict[str, Any]:
    """查询 GHCR 指定镜像标签的最新清单与 OCI Labels（免鉴权公开镜像）。"""
    registry, repository, tag = parse_image_reference(image_ref)
    if registry != "ghcr.io":
        raise UpdateCheckError(f"当前仅支持检查 ghcr.io 镜像，暂不支持 {registry}")

    token_url = f"https://ghcr.io/token?scope={urllib.parse.quote(f'repository:{repository}:pull', safe=':')}"
    token_raw, _ = http_get(token_url, timeout=timeout)
    try:
        token_data = json.loads(token_raw.decode("utf-8"))
        token = str(token_data.get("token") or "").strip()
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateCheckError("解析 GHCR 令牌失败") from exc
    if not token:
        raise UpdateCheckError("GHCR 未返回有效访问令牌")

    auth_headers = {"Authorization": f"Bearer {token}"}
    manifest_url = f"https://ghcr.io/v2/{repository}/manifests/{urllib.parse.quote(tag, safe='')}"
    manifest_raw, manifest_headers = http_get(
        manifest_url,
        headers={**auth_headers, "Accept": _MANIFEST_ACCEPT},
        timeout=timeout,
    )
    try:
        manifest_doc = json.loads(manifest_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateCheckError("解析 GHCR 镜像清单失败") from exc

    image_digest = str(manifest_headers.get("docker-content-digest") or "").strip()
    target_manifest = manifest_doc
    if isinstance(manifest_doc.get("manifests"), list):
        chosen = _select_platform_manifest(manifest_doc["manifests"], preferred_arch or _runtime_arch())
        if chosen is None:
            raise UpdateCheckError("未在镜像索引中找到可用的平台清单")
        plat_digest = str(chosen["digest"])
        plat_accept = str(chosen.get("mediaType") or _MANIFEST_ACCEPT)
        plat_raw, _ = http_get(
            f"https://ghcr.io/v2/{repository}/manifests/{urllib.parse.quote(plat_digest, safe=':')}",
            headers={**auth_headers, "Accept": plat_accept},
            timeout=timeout,
        )
        try:
            target_manifest = json.loads(plat_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateCheckError("解析平台镜像清单失败") from exc

    config_digest = str((target_manifest.get("config") or {}).get("digest") or "").strip()
    if not config_digest:
        raise UpdateCheckError("镜像清单缺少 config 摘要")

    config_raw, _ = http_get(
        f"https://ghcr.io/v2/{repository}/blobs/{urllib.parse.quote(config_digest, safe=':')}",
        headers=auth_headers,
        timeout=timeout,
    )
    try:
        config_doc = json.loads(config_raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateCheckError("解析镜像配置元数据失败") from exc

    labels = (config_doc.get("config") or {}).get("Labels") or {}
    if not isinstance(labels, dict):
        labels = {}

    revision = str(labels.get("org.opencontainers.image.revision") or "").strip()
    if revision and not _REVISION_RE.fullmatch(revision):
        revision = ""

    raw_label_version = (
        str(labels.get("org.telebot.version") or "").strip()
        or str(labels.get("org.opencontainers.image.version") or "").strip()
    )
    label_version = raw_label_version.lstrip("vV") if parse_semver(raw_label_version) else ""

    created = str(labels.get("org.opencontainers.image.created") or config_doc.get("created") or "").strip()
    source_url = str(labels.get("org.opencontainers.image.source") or "").strip()

    return {
        "image": f"{registry}/{repository}:{tag}",
        "digest": image_digest,
        "revision": revision,
        "label_version": label_version,
        "created": created,
        "source_url": source_url,
    }


def fetch_commit_changelog(
    repo: str,
    revision: str,
    *,
    timeout: float = 12.0,
    http_get: Callable[..., tuple[bytes, dict[str, str]]] = _http_get_bytes,
) -> dict[str, Any]:
    """按精确的镜像构建 commit SHA 拉取对应的 CHANGELOG.md 并解析。"""
    if not _REPO_RE.fullmatch(repo):
        raise UpdateCheckError(f"非法的仓库路径：{repo!r}")
    if not _REVISION_RE.fullmatch(revision):
        raise UpdateCheckError("最新镜像未附带有效的源码提交标识，无法拉取更新日志")
    url = f"https://raw.githubusercontent.com/{repo}/{revision}/CHANGELOG.md"
    raw, _ = http_get(url, timeout=timeout)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UpdateCheckError("远端更新日志编码异常") from exc
    return parse_changelog(text)


def fetch_commit_init_version(
    repo: str,
    revision: str,
    *,
    timeout: float = 12.0,
    http_get: Callable[..., tuple[bytes, dict[str, str]]] = _http_get_bytes,
) -> str:
    """兜底读取镜像 commit 对应的 telegram_bot/__init__.py 中的 __version__。"""
    if not _REPO_RE.fullmatch(repo) or not _REVISION_RE.fullmatch(revision):
        return ""
    url = f"https://raw.githubusercontent.com/{repo}/{revision}/telegram_bot/__init__.py"
    try:
        raw, _ = http_get(url, timeout=timeout)
        match = _INIT_VERSION_RE.search(raw.decode("utf-8", errors="ignore"))
        if match and parse_semver(match.group(1)):
            return match.group(1).strip().lstrip("vV")
    except UpdateCheckError:
        return ""
    return ""


def merge_changelog_with_remote(
    local_payload: dict[str, Any],
    remote_releases: list[dict[str, Any]] | None,
    *,
    current_version: str,
) -> dict[str, Any]:
    """将远端高于当前运行版本的更新日志无缝合并置顶，并标记 is_update / is_current。"""
    cur = str(current_version or local_payload.get("current_version") or "").strip().lstrip("vV")
    local_releases = list(local_payload.get("releases") or [])
    merged_by_version: dict[str, dict[str, Any]] = {}
    order_fallback: list[dict[str, Any]] = []

    def _add(entry: dict[str, Any], *, from_remote: bool) -> None:
        ver = str(entry.get("version") or "").strip().lstrip("vV")
        cloned = {
            **entry,
            "version": ver,
            "tag": str(entry.get("tag") or (f"v{ver}" if ver else "")),
            "is_current": bool(cur and ver and compare_versions(ver, cur) == 0),
            "is_update": bool(cur and ver and compare_versions(ver, cur) > 0),
            "source": "remote" if from_remote else "local",
        }
        if not ver:
            order_fallback.append(cloned)
            return
        # 远端新版本优先；同版本若本地已有则保留本地避免无谓波动，高于当前版本则取远端
        if ver not in merged_by_version or (from_remote and cloned["is_update"]):
            merged_by_version[ver] = cloned

    for rel in local_releases:
        if isinstance(rel, dict):
            _add(rel, from_remote=False)

    has_remote_updates = False
    for rel in remote_releases or []:
        if not isinstance(rel, dict):
            continue
        ver = str(rel.get("version") or "").strip().lstrip("vV")
        if cur and ver and compare_versions(ver, cur) > 0:
            has_remote_updates = True
            _add(rel, from_remote=True)
        elif not local_releases:
            _add(rel, from_remote=True)

    sorted_releases = sorted(
        merged_by_version.values(),
        key=lambda item: parse_semver(item.get("version")) or (0, 0, 0, 0, ()),
        reverse=True,
    )
    sorted_releases.extend(order_fallback)

    return {
        **local_payload,
        "current_version": cur,
        "current_tag": f"v{cur}" if cur else "",
        "releases": sorted_releases,
        "total_versions": len(sorted_releases),
        "raw_available": bool(local_payload.get("raw_available")) or bool(sorted_releases),
        "source": "remote+local" if has_remote_updates else "local",
    }


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, value))


class ImageUpdateChecker:
    """定时与按需检查 GHCR 镜像更新，并缓存远端新版本更新日志。"""

    def __init__(
        self,
        *,
        project_root: Path | None = None,
        current_version: str | None = None,
        image_ref: str | None = None,
        repo: str | None = None,
        interval_seconds: int | None = None,
        startup_delay_seconds: float = DEFAULT_STARTUP_DELAY_SECONDS,
        enabled: bool | None = None,
        timeout: float = 12.0,
        http_get: Callable[..., tuple[bytes, dict[str, str]]] = _http_get_bytes,
    ) -> None:
        self.project_root = Path(project_root) if project_root is not None else None
        self.current_version = str(current_version or __version__).strip().lstrip("vV")
        self.image_ref = str(image_ref or os.getenv("TGBOT_UPDATE_IMAGE") or DEFAULT_UPDATE_IMAGE).strip()
        self.repo = str(repo or os.getenv("TGBOT_UPDATE_REPO") or DEFAULT_UPDATE_REPO).strip()
        self.interval_seconds = (
            int(interval_seconds)
            if interval_seconds is not None
            else _env_int("TGBOT_UPDATE_CHECK_INTERVAL_SECONDS", DEFAULT_CHECK_INTERVAL_SECONDS, minimum=300, maximum=7 * 86400)
        )
        self.startup_delay_seconds = max(0.0, float(startup_delay_seconds))
        self.enabled = _env_bool("TGBOT_UPDATE_CHECK_ENABLED", True) if enabled is None else bool(enabled)
        self.timeout = max(3.0, float(timeout))
        self._http_get = http_get

        self._state_lock = threading.RLock()
        self._check_lock = threading.Lock()
        self._task: asyncio.Task[Any] | None = None
        self._remote_releases: list[dict[str, Any]] = []
        self._state: dict[str, Any] = {
            "enabled": self.enabled,
            "status": "idle",  # idle | checking | up_to_date | update_available | error
            "checking": False,
            "update_available": False,
            "current_version": self.current_version,
            "current_tag": f"v{self.current_version}" if self.current_version else "",
            "latest_version": "",
            "latest_tag": "",
            "newer_count": 0,
            "image": self.image_ref,
            "image_digest": "",
            "image_revision": "",
            "image_created": "",
            "source_url": f"https://github.com/{self.repo}",
            "upgrade_command": DEFAULT_UPGRADE_COMMAND,
            "checked_at": "",
            "error": "",
            "interval_seconds": self.interval_seconds,
        }

    def start(self) -> None:
        if not self.enabled:
            logger.info("Docker image update auto-check is disabled by configuration")
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = loop.create_task(self._background_loop(), name="image-update-checker")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _background_loop(self) -> None:
        try:
            if self.startup_delay_seconds > 0:
                await asyncio.sleep(self.startup_delay_seconds)
            while True:
                try:
                    await asyncio.to_thread(self.check_now)
                except Exception:
                    logger.debug("Scheduled image update check raised unexpected error", exc_info=True)
                await asyncio.sleep(self.interval_seconds)
        except asyncio.CancelledError:
            raise

    def snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._state)

    def changelog_payload(self, project_root: Path | None = None) -> dict[str, Any]:
        root = project_root if project_root is not None else self.project_root
        local_payload = load_changelog(root, current_version=self.current_version)
        with self._state_lock:
            remote_releases = list(self._remote_releases)
            update_info = dict(self._state)
        merged = merge_changelog_with_remote(
            local_payload,
            remote_releases,
            current_version=self.current_version,
        )
        merged["update"] = update_info
        return merged

    def check_now(self) -> dict[str, Any]:
        """同步执行一次 GHCR 镜像更新检查（串行去重，失败时保留最后有效提示并记录错误信息）。"""
        with self._check_lock:
            with self._state_lock:
                self._state["checking"] = True
                if self._state["status"] == "idle":
                    self._state["status"] = "checking"
                self._state["error"] = ""

            checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            try:
                meta = fetch_ghcr_image_metadata(
                    self.image_ref,
                    timeout=self.timeout,
                    http_get=self._http_get,
                )
                repo_slug = _extract_repo_from_source(meta.get("source_url", ""), self.repo)
                source_url = meta.get("source_url") or f"https://github.com/{repo_slug}"
                revision = str(meta.get("revision") or "")
                label_version = str(meta.get("label_version") or "")

                remote_releases: list[dict[str, Any]] = []
                latest_version = label_version
                changelog_error = ""

                # 当镜像已带清晰版本标签且不高于当前版本时，免去额外的 GitHub 文件拉取
                need_remote_changelog = (
                    not label_version
                    or compare_versions(label_version, self.current_version) > 0
                )
                if need_remote_changelog:
                    if not revision:
                        if not label_version:
                            raise UpdateCheckError("最新镜像缺少源码提交标识与版本标签，无法确认版本")
                    else:
                        try:
                            parsed_remote = fetch_commit_changelog(
                                repo_slug,
                                revision,
                                timeout=self.timeout,
                                http_get=self._http_get,
                            )
                            remote_releases = list(parsed_remote.get("releases") or [])
                        except UpdateCheckError as exc:
                            changelog_error = str(exc)
                            if not label_version:
                                latest_version = fetch_commit_init_version(
                                    repo_slug,
                                    revision,
                                    timeout=self.timeout,
                                    http_get=self._http_get,
                                )
                                if not latest_version:
                                    raise
                        if not latest_version:
                            if remote_releases and parse_semver(remote_releases[0].get("version")):
                                latest_version = str(remote_releases[0]["version"]).strip().lstrip("vV")
                            else:
                                latest_version = fetch_commit_init_version(
                                    repo_slug,
                                    revision,
                                    timeout=self.timeout,
                                    http_get=self._http_get,
                                )

                if not latest_version:
                    raise UpdateCheckError("未能从最新镜像元数据解析出语义化版本号")

                is_newer = compare_versions(latest_version, self.current_version) > 0
                newer_releases = [
                    rel
                    for rel in remote_releases
                    if compare_versions(rel.get("version"), self.current_version) > 0
                ]
                newer_count = len(newer_releases) if newer_releases else (1 if is_newer else 0)

                with self._state_lock:
                    self._remote_releases = newer_releases if is_newer else []
                    self._state.update(
                        {
                            "status": "update_available" if is_newer else "up_to_date",
                            "checking": False,
                            "update_available": is_newer,
                            "current_version": self.current_version,
                            "current_tag": f"v{self.current_version}" if self.current_version else "",
                            "latest_version": latest_version,
                            "latest_tag": f"v{latest_version}",
                            "newer_count": newer_count,
                            "image": meta.get("image") or self.image_ref,
                            "image_digest": meta.get("digest") or "",
                            "image_revision": revision,
                            "image_created": meta.get("created") or "",
                            "source_url": source_url,
                            "checked_at": checked_at,
                            "error": f"已发现新镜像，但拉取更新日志失败：{changelog_error}" if (is_newer and changelog_error) else "",
                        }
                    )
                    result = dict(self._state)

                if is_newer:
                    logger.info(
                        "New Docker image available: v%s (current v%s, revision %s)",
                        latest_version,
                        self.current_version,
                        revision[:7] if revision else "-",
                    )
                else:
                    logger.debug(
                        "Docker image is up to date: current v%s, latest v%s",
                        self.current_version,
                        latest_version,
                    )
                return result
            except UpdateCheckError as exc:
                logger.warning("Docker image update check failed: %s", exc)
                with self._state_lock:
                    self._state["checking"] = False
                    self._state["checked_at"] = checked_at
                    self._state["error"] = str(exc)
                    if not self._state["update_available"]:
                        self._state["status"] = "error"
                    return dict(self._state)
            except Exception as exc:
                logger.warning("Unexpected error while checking Docker image update: %s", exc)
                with self._state_lock:
                    self._state["checking"] = False
                    self._state["checked_at"] = checked_at
                    self._state["error"] = f"检查更新时发生异常：{exc}"
                    if not self._state["update_available"]:
                        self._state["status"] = "error"
                    return dict(self._state)
