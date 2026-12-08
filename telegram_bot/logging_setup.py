from __future__ import annotations

import logging
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import LogConfig


class RecentLogBuffer(logging.Handler):
    def __init__(self, capacity: int = 300) -> None:
        super().__init__()
        self.capacity = max(1, int(capacity))
        self.records: deque[dict[str, str]] = deque(maxlen=self.capacity)

    def emit(self, record: logging.LogRecord) -> None:
        item = {
            "time": datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S"),
            "level": record.levelname,
            "name": record.name,
            "message": record.getMessage(),
        }
        self.records.append(item)

    def tail(self, limit: int = 100) -> list[dict[str, str]]:
        count = max(0, int(limit or 0))
        if not count:
            return []
        self.acquire()
        try:
            items = list(self.records)
            return items[-count:]
        finally:
            self.release()


def configure_logging(config: LogConfig, project_root: Path) -> RecentLogBuffer:
    log_dir = _resolve_path(project_root, config.dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(getattr(logging, config.level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )

    file_path = log_dir / config.file_name
    backup_count = max(config.max_files - 1, 0)
    file_handler = RotatingFileHandler(
        file_path,
        maxBytes=config.max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root.addHandler(console_handler)

    recent = RecentLogBuffer()
    recent.setFormatter(formatter)
    root.addHandler(recent)

    logging.getLogger(__name__).info(
        "Logging ready: path=%s max_bytes=%s max_files=%s",
        file_path,
        config.max_bytes,
        config.max_files,
    )
    return recent


def shutdown_logging() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()


def list_log_files(config: LogConfig, project_root: Path) -> list[dict[str, object]]:
    log_dir = _resolve_path(project_root, config.dir)
    if not log_dir.exists():
        return []
    files = sorted(
        [path for path in log_dir.iterdir() if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return [
        {
            "name": path.name,
            "size": path.stat().st_size,
            "modified": path.stat().st_mtime,
        }
        for path in files[: config.max_files]
    ]


def read_log_tail(config: LogConfig, project_root: Path, name: str, lines: int = 300) -> str:
    log_dir = _resolve_path(project_root, config.dir)
    path = (log_dir / name).resolve()
    if log_dir.resolve() not in path.parents and path != log_dir.resolve():
        raise ValueError("Invalid log file path")
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(name)
    count = max(0, min(int(lines or 0), 10_000))
    if not count:
        return ""
    chunk_size = 65_536
    with path.open("rb") as fp:
        fp.seek(0, 2)
        remaining = fp.tell()
        if remaining == 0:
            return ""
        chunks: list[bytes] = []
        newline_count = 0
        while remaining > 0 and newline_count <= count:
            read_size = min(chunk_size, remaining)
            remaining -= read_size
            fp.seek(remaining)
            block = fp.read(read_size)
            chunks.append(block)
            newline_count += block.count(b"\n")
    raw = b"".join(reversed(chunks)).decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return "".join(raw.splitlines(keepends=True)[-count:])


def _resolve_path(project_root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return project_root / path
