from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from telegram_bot.admin.server import AdminServer
from telegram_bot.admin.update_checker import (
    ImageUpdateChecker,
    UpdateCheckError,
    compare_versions,
    merge_changelog_with_remote,
    parse_image_reference,
    parse_semver,
)
from telegram_bot.config import AppConfig


def _make_mock_ghcr_http(
    *,
    revision: str = "abcdef1234567890abcdef1234567890abcdef12",
    label_version: str = "",
    created: str = "2026-12-04T12:30:00Z",
    remote_changelog: str | None = None,
    remote_init_py: str | None = None,
    changelog_error: str | None = None,
    ghcr_error: str | None = None,
):
    requested_urls: list[str] = []

    def fake_http_get(url: str, *, headers: dict[str, str] | None = None, timeout: float = 12.0):
        requested_urls.append(url)
        if ghcr_error and "ghcr.io" in url:
            raise UpdateCheckError(ghcr_error)
        if url.startswith("https://ghcr.io/token?"):
            return json.dumps({"token": "anon-token"}).encode("utf-8"), {}
        if url.endswith("/manifests/latest"):
            index = {
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [
                    {
                        "digest": "sha256:att000",
                        "mediaType": "application/vnd.oci.image.manifest.v1+json",
                        "platform": {"os": "unknown", "architecture": "unknown"},
                        "annotations": {"vnd.docker.reference.type": "attestation-manifest"},
                    },
                    {
                        "digest": "sha256:amd64manifest",
                        "mediaType": "application/vnd.oci.image.manifest.v1+json",
                        "platform": {"os": "linux", "architecture": "amd64"},
                    },
                    {
                        "digest": "sha256:arm64manifest",
                        "mediaType": "application/vnd.oci.image.manifest.v1+json",
                        "platform": {"os": "linux", "architecture": "arm64"},
                    },
                ],
            }
            return json.dumps(index).encode("utf-8"), {
                "docker-content-digest": "sha256:indexdigest123456"
            }
        if url.endswith("/manifests/sha256:amd64manifest") or url.endswith("/manifests/sha256:arm64manifest"):
            manifest = {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"digest": "sha256:configblob789"},
            }
            return json.dumps(manifest).encode("utf-8"), {}
        if url.endswith("/blobs/sha256:configblob789"):
            labels: dict[str, str] = {
                "org.opencontainers.image.source": "https://github.com/ShowMak3r19/TelegramBot",
                "org.opencontainers.image.created": created,
                "org.opencontainers.image.version": "latest",
            }
            if revision:
                labels["org.opencontainers.image.revision"] = revision
            if label_version:
                labels["org.telebot.version"] = label_version
            blob = {"created": created, "config": {"Labels": labels}}
            return json.dumps(blob).encode("utf-8"), {}
        if url.endswith("/CHANGELOG.md"):
            if changelog_error:
                raise UpdateCheckError(changelog_error)
            if remote_changelog is None:
                raise UpdateCheckError("远端服务返回 HTTP 404")
            return remote_changelog.encode("utf-8"), {}
        if url.endswith("/telegram_bot/__init__.py"):
            if remote_init_py is None:
                raise UpdateCheckError("远端服务返回 HTTP 404")
            return remote_init_py.encode("utf-8"), {}
        raise AssertionError(f"Unexpected URL requested: {url}")

    return fake_http_get, requested_urls


def test_semver_parsing_and_comparison() -> None:
    assert parse_semver("1.4.4") is not None
    assert parse_semver("v1.4.4") == parse_semver("1.4.4")
    assert parse_semver("latest") is None
    assert compare_versions("1.10.0", "1.9.9") == 1
    assert compare_versions("v1.4.4", "1.4.4") == 0
    assert compare_versions("1.4.3", "1.4.4") == -1
    assert compare_versions("1.5.0", "1.5.0-beta.1") == 1
    assert compare_versions("1.5.0-beta.2", "1.5.0-beta.1") == 1


def test_parse_image_reference_variants() -> None:
    assert parse_image_reference("ghcr.io/ShowMak3r19/TelegramBot:latest") == (
        "ghcr.io",
        "showmak3r19/telegrambot",
        "latest",
    )
    assert parse_image_reference("ghcr.io/showmak3r19/telegrambot") == (
        "ghcr.io",
        "showmak3r19/telegrambot",
        "latest",
    )
    assert parse_image_reference("ghcr.io/showmak3r19/telegrambot:v1.5.0@sha256:abc") == (
        "ghcr.io",
        "showmak3r19/telegrambot",
        "v1.5.0",
    )


def test_checker_skips_remote_changelog_when_label_version_is_up_to_date(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# 更新日志\n\n## v1.4.4 (2026-12-04)\n- 当前版本\n",
        encoding="utf-8",
    )
    http_get, urls = _make_mock_ghcr_http(label_version="1.4.4")
    checker = ImageUpdateChecker(
        project_root=tmp_path,
        current_version="1.4.4",
        http_get=http_get,
    )
    status = checker.check_now()
    assert status["status"] == "up_to_date"
    assert status["update_available"] is False
    assert status["latest_version"] == "1.4.4"
    assert status["latest_tag"] == "v1.4.4"
    assert status["newer_count"] == 0
    assert status["error"] == ""
    assert not any("raw.githubusercontent.com" in u for u in urls)


def test_checker_detects_new_image_by_revision_and_merges_remote_changelog(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# 更新日志\n\n## v1.4.4 (2026-12-04)\n\n### 当前\n- 本地已有记录\n\n## v1.4.3 (2026-12-04)\n- 旧版本\n",
        encoding="utf-8",
    )
    remote_md = """# 更新日志

## v1.5.0 (2026-12-06)

### 重大新功能
- **自动更新预览**：支持更多功能。

## v1.4.5 (2026-12-05)

### 修复
- 修复若干边界问题。

## v1.4.4 (2026-12-04)

### 当前
- 本地已有记录
"""
    rev = "11223344556677889900aabbccddeeff00112233"
    http_get, urls = _make_mock_ghcr_http(
        revision=rev,
        label_version="",  # 兼容旧镜像没有 org.telebot.version 标签
        remote_changelog=remote_md,
    )
    checker = ImageUpdateChecker(
        project_root=tmp_path,
        current_version="1.4.4",
        http_get=http_get,
    )
    status = checker.check_now()
    assert status["status"] == "update_available"
    assert status["update_available"] is True
    assert status["latest_version"] == "1.5.0"
    assert status["latest_tag"] == "v1.5.0"
    assert status["newer_count"] == 2
    assert status["image_revision"] == rev
    assert f"https://raw.githubusercontent.com/ShowMak3r19/TelegramBot/{rev}/CHANGELOG.md" in urls
    assert not any("/main/" in u for u in urls)

    payload = checker.changelog_payload(tmp_path)
    assert payload["source"] == "remote+local"
    assert [rel["version"] for rel in payload["releases"]] == ["1.5.0", "1.4.5", "1.4.4", "1.4.3"]
    assert payload["releases"][0]["is_update"] is True
    assert payload["releases"][1]["is_update"] is True
    assert payload["releases"][2]["is_current"] is True
    assert payload["releases"][2]["is_update"] is False
    assert payload["releases"][3]["is_current"] is False
    assert payload["update"]["update_available"] is True


def test_checker_reports_update_even_when_remote_changelog_fetch_fails(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text("# 更新日志\n\n## v1.4.4 (2026-12-04)\n- 本地\n", encoding="utf-8")
    http_get, _ = _make_mock_ghcr_http(
        label_version="1.5.0",
        changelog_error="连接 raw.githubusercontent.com 超时",
    )
    checker = ImageUpdateChecker(
        project_root=tmp_path,
        current_version="1.4.4",
        http_get=http_get,
    )
    status = checker.check_now()
    assert status["status"] == "update_available"
    assert status["update_available"] is True
    assert status["latest_version"] == "1.5.0"
    assert "拉取更新日志失败" in status["error"]


def test_checker_strictly_uses_ghcr_without_falling_back_to_main(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text("# 更新日志\n\n## v1.4.4 (2026-12-04)\n- 本地\n", encoding="utf-8")
    http_get, urls = _make_mock_ghcr_http(ghcr_error="无法连接 ghcr.io")
    checker = ImageUpdateChecker(
        project_root=tmp_path,
        current_version="1.4.4",
        http_get=http_get,
    )
    status = checker.check_now()
    assert status["status"] == "error"
    assert status["update_available"] is False
    assert "ghcr.io" in status["error"]
    assert not any("raw.githubusercontent.com" in u for u in urls)


def test_merge_changelog_deduplicates_and_orders_by_semver() -> None:
    local = {
        "current_version": "1.4.4",
        "current_tag": "v1.4.4",
        "title": "更新日志",
        "intro": "",
        "releases": [
            {"version": "1.4.4", "tag": "v1.4.4", "date": "2026-12-04", "sections": []},
            {"version": "1.4.3", "tag": "v1.4.3", "date": "2026-12-04", "sections": []},
        ],
        "total_versions": 2,
        "raw_available": True,
    }
    remote = [
        {"version": "1.10.0", "tag": "v1.10.0", "date": "2026-12-10", "sections": []},
        {"version": "1.4.4", "tag": "v1.4.4", "date": "2026-12-04", "sections": []},
    ]
    merged = merge_changelog_with_remote(local, remote, current_version="1.4.4")
    assert [r["version"] for r in merged["releases"]] == ["1.10.0", "1.4.4", "1.4.3"]
    assert merged["releases"][0]["is_update"] is True
    assert merged["releases"][1]["is_current"] is True


def test_admin_server_update_check_and_changelog_endpoints(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# 更新日志\n\n## v1.4.4 (2026-12-04)\n- 当前运行版本\n",
        encoding="utf-8",
    )
    remote_md = "# 更新日志\n\n## v1.5.1 (2026-12-05)\n\n### 新增\n- 远端新镜像特性\n\n## v1.4.4 (2026-12-04)\n- 当前运行版本\n"
    http_get, _ = _make_mock_ghcr_http(label_version="1.5.1", remote_changelog=remote_md)
    checker = ImageUpdateChecker(
        project_root=tmp_path,
        current_version="1.4.4",
        http_get=http_get,
    )

    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0

    def check_image_update() -> dict[str, Any]:
        upd = checker.check_now()
        return {
            "ok": not bool(upd.get("error")),
            "update": upd,
            "changelog": checker.changelog_payload(tmp_path),
        }

    fake_app = SimpleNamespace(
        config=cfg,
        project_root=tmp_path,
        update_status_snapshot=checker.snapshot,
        changelog_snapshot=lambda: checker.changelog_payload(tmp_path),
        check_image_update=check_image_update,
        status_snapshot=lambda: {"project": {"version": "1.4.4"}, "update": checker.snapshot()},
    )

    server = AdminServer(fake_app)
    server.start()
    try:
        assert server.httpd is not None
        port = server.httpd.server_address[1]

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/update/status", timeout=5) as resp:
            assert resp.status == 200
            initial = json.loads(resp.read().decode("utf-8"))
        assert initial["status"] == "idle"
        assert initial["update_available"] is False

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/update/check",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            checked = json.loads(resp.read().decode("utf-8"))
        assert checked["ok"] is True
        assert checked["update"]["update_available"] is True
        assert checked["update"]["latest_tag"] == "v1.5.1"
        assert checked["changelog"]["releases"][0]["tag"] == "v1.5.1"
        assert checked["changelog"]["releases"][0]["is_update"] is True

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/changelog", timeout=5) as resp:
            assert resp.status == 200
            cl = json.loads(resp.read().decode("utf-8"))
        assert cl["source"] == "remote+local"
        assert [r["tag"] for r in cl["releases"]] == ["v1.5.1", "v1.4.4"]
        assert cl["update"]["latest_tag"] == "v1.5.1"
    finally:
        server.stop()
