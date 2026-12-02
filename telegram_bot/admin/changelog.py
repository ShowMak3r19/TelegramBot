from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from telegram_bot import __version__

_RELEASE_HEADING_RE = re.compile(
    r"^##\s+(?P<tag>[vV]?(?P<version>\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?))"
    r"(?:\s*[\(（]\s*(?P<date>[^)）]+?)\s*[\)）])?"
    r"(?:\s*[—–-]\s*(?P<suffix>.+))?\s*$"
)
_BULLET_RE = re.compile(r"^(?P<indent>[ \t]*)[-*+]\s+(?P<text>.+?)\s*$")
_PARSE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def _package_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def resolve_changelog_path(
    project_root: Path | None = None,
    *,
    fallback_to_repo: bool = True,
) -> Path | None:
    candidates: list[Path] = []
    if project_root is not None:
        candidates.append(Path(project_root) / "CHANGELOG.md")
    if fallback_to_repo:
        repo_candidate = _package_repo_root() / "CHANGELOG.md"
        if repo_candidate not in candidates:
            candidates.append(repo_candidate)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def parse_changelog(markdown_text: str) -> dict[str, Any]:
    title = ""
    intro_lines: list[str] = []
    releases: list[dict[str, Any]] = []

    current_release: dict[str, Any] | None = None
    current_section: dict[str, Any] | None = None
    current_item: dict[str, Any] | None = None
    top_indent: int | None = None

    def ensure_section() -> dict[str, Any]:
        nonlocal current_section
        assert current_release is not None
        if current_section is None:
            current_section = {"title": "", "items": []}
            current_release["sections"].append(current_section)
        return current_section

    for raw_line in markdown_text.lstrip("\ufeff").splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()

        release_match = _RELEASE_HEADING_RE.match(stripped)
        if release_match:
            version = release_match.group("version").strip()
            date = (release_match.group("date") or "").strip()
            suffix = (release_match.group("suffix") or "").strip()
            current_release = {
                "version": version,
                "tag": f"v{version}",
                "date": date,
                "sections": [],
            }
            releases.append(current_release)
            current_section = None
            current_item = None
            top_indent = None
            if suffix:
                current_section = {"title": suffix, "items": []}
                current_release["sections"].append(current_section)
            continue

        if current_release is None:
            if not title and stripped.startswith("# "):
                title = stripped[2:].strip()
            elif stripped:
                intro_lines.append(stripped)
            continue

        if stripped.startswith("### "):
            current_section = {"title": stripped[4:].strip(), "items": []}
            current_release["sections"].append(current_section)
            current_item = None
            top_indent = None
            continue

        bullet_match = _BULLET_RE.match(line)
        if bullet_match:
            indent_len = len(bullet_match.group("indent").replace("\t", "  "))
            text = bullet_match.group("text").strip()
            section = ensure_section()
            if current_item is not None and top_indent is not None and indent_len > top_indent:
                current_item["children"].append(text)
            else:
                current_item = {"text": text, "children": []}
                top_indent = indent_len
                section["items"].append(current_item)
            continue

        if not stripped:
            continue

        section = ensure_section()
        if current_item is not None:
            if current_item["children"]:
                current_item["children"][-1] = f"{current_item['children'][-1]} {stripped}"
            else:
                current_item["text"] = f"{current_item['text']} {stripped}"
        else:
            current_item = {"text": stripped, "children": []}
            top_indent = 0
            section["items"].append(current_item)

    return {
        "title": title or "更新日志",
        "intro": " ".join(intro_lines).strip(),
        "releases": releases,
    }


def load_changelog(
    project_root: Path | None = None,
    *,
    current_version: str | None = None,
    fallback_to_repo: bool = True,
) -> dict[str, Any]:
    ver = str(current_version or __version__).strip().lstrip("vV")
    path = resolve_changelog_path(project_root, fallback_to_repo=fallback_to_repo)
    if path is None:
        return {
            "current_version": ver,
            "current_tag": f"v{ver}" if ver else "",
            "title": "更新日志",
            "intro": "",
            "releases": [],
            "total_versions": 0,
            "raw_available": False,
        }

    stat = path.stat()
    cache_key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    parsed = _PARSE_CACHE.get(cache_key)
    if parsed is None:
        parsed = parse_changelog(path.read_text(encoding="utf-8"))
        if len(_PARSE_CACHE) >= 16:
            _PARSE_CACHE.clear()
        _PARSE_CACHE[cache_key] = parsed

    releases = parsed["releases"]
    return {
        "current_version": ver,
        "current_tag": f"v{ver}" if ver else "",
        "title": parsed["title"],
        "intro": parsed["intro"],
        "releases": releases,
        "total_versions": len(releases),
        "raw_available": True,
    }
