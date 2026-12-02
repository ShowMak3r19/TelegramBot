from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from telegram_bot import __version__
from telegram_bot.admin.changelog import load_changelog, parse_changelog
from telegram_bot.admin.server import AdminServer
from telegram_bot.config import AppConfig

ROOT = Path(__file__).resolve().parents[1]


def test_parse_changelog_handles_sections_bullets_and_nested_children() -> None:
    sample = """# 更新日志（Changelog）

这是简介第一行。

## v2.1.0 (2026-12-02)

### 新特性
- **弹窗支持**：新增 `GET /api/changelog` 接口。
  - 支持版本筛选
  - 支持关键词搜索

### 修复
- 修复边界问题

## v2.0.0 (2026-12-01)
- 直接挂载在版本下的条目
"""
    parsed = parse_changelog(sample)
    assert parsed["title"] == "更新日志（Changelog）"
    assert parsed["intro"] == "这是简介第一行。"
    assert len(parsed["releases"]) == 2

    first = parsed["releases"][0]
    assert first["version"] == "2.1.0"
    assert first["tag"] == "v2.1.0"
    assert first["date"] == "2026-12-02"
    assert len(first["sections"]) == 2
    assert first["sections"][0]["title"] == "新特性"
    assert first["sections"][0]["items"] == [
        {
            "text": "**弹窗支持**：新增 `GET /api/changelog` 接口。",
            "children": ["支持版本筛选", "支持关键词搜索"],
        }
    ]
    assert first["sections"][1] == {
        "title": "修复",
        "items": [{"text": "修复边界问题", "children": []}],
    }

    second = parsed["releases"][1]
    assert second["version"] == "2.0.0"
    assert second["sections"] == [
        {"title": "", "items": [{"text": "直接挂载在版本下的条目", "children": []}]}
    ]


def test_load_changelog_reads_repository_changelog_and_matches_current_version() -> None:
    payload = load_changelog(ROOT)
    assert payload["raw_available"] is True
    assert payload["current_version"] == __version__
    assert payload["current_tag"] == f"v{__version__}"
    assert payload["total_versions"] == len(payload["releases"])
    assert payload["total_versions"] >= 10
    assert payload["releases"][0]["version"] == __version__
    assert payload["releases"][0]["tag"] == f"v{__version__}"

    v011 = next((item for item in payload["releases"] if item["version"] == "0.1.1"), None)
    assert v011 is not None
    assert any(item["children"] for sec in v011["sections"] for item in sec["items"])


def test_load_changelog_handles_missing_file_gracefully(tmp_path: Path) -> None:
    payload = load_changelog(tmp_path, current_version="9.9.9", fallback_to_repo=False)
    assert payload["raw_available"] is False
    assert payload["current_version"] == "9.9.9"
    assert payload["current_tag"] == "v9.9.9"
    assert payload["releases"] == []
    assert payload["total_versions"] == 0


def test_admin_server_changelog_http_endpoint(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# 更新日志\n\n测试简介\n\n## v1.2.6 (2026-12-02)\n\n### 测试小节\n- **测试项**：说明内容\n",
        encoding="utf-8",
    )
    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0
    fake_app = SimpleNamespace(config=cfg, project_root=tmp_path)

    server = AdminServer(fake_app)
    server.start()
    try:
        assert server.httpd is not None
        port = server.httpd.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/changelog", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data["raw_available"] is True
        assert data["current_version"] == __version__
        assert data["total_versions"] == 1
        assert data["releases"][0]["tag"] == "v1.2.6"
        assert data["releases"][0]["sections"][0]["title"] == "测试小节"
    finally:
        server.stop()
