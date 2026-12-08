from __future__ import annotations

import gzip
import http.server
import json
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw

from telegram_bot.admin.server import AdminServer
from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig, ChatHistoryConfig, LogConfig
from telegram_bot.logging_setup import read_log_tail
from telegram_bot.modules.word_cloud import find_word_cloud_font, layout_words, overlaps
from telegram_bot.persistence import ChatHistoryStore
from telegram_bot.shared.magnetboard_api import (
    clear_magnetboard_caches,
    export_csv_sync,
)
from telegram_bot.usage import build_ai_usage_stats


def _msg_event(
    text: str,
    *,
    chat_id: int = -100123456,
    message_id: int = 1,
    sender_id: int = 42,
    date: datetime | None = None,
    edit_date: datetime | None = None,
) -> SimpleNamespace:
    msg = SimpleNamespace(
        id=message_id,
        chat_id=chat_id,
        sender_id=sender_id,
        raw_text=text,
        message=text,
        date=date or datetime(2026, 12, 1, tzinfo=timezone.utc),
        edit_date=edit_date,
        reply_to_msg_id=None,
        out=False,
        media=None,
    )
    return SimpleNamespace(message=msg, chat_id=chat_id, sender_id=sender_id)


def test_chat_history_uses_index_order_and_skips_new_empty_writes(tmp_path: Path) -> None:
    db_path = tmp_path / "chat.sqlite3"
    store = ChatHistoryStore(ChatHistoryConfig(database_path=str(db_path)), tmp_path)

    # 非编辑空消息不会触发建库或无效写盘
    assert store.should_archive_event(_msg_event("", message_id=1)) is False
    assert store.record_event(_msg_event("", message_id=1)) is False
    assert not db_path.exists()

    base = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    for i in range(1, 6):
        assert store.record_event(_msg_event(f"msg {i}", message_id=i, date=base + timedelta(minutes=i))) is True

    # 验证查询计划直接命中复合索引，不产生 TEMP B-TREE 排序
    conn = store._connect_read()
    plan_rows = conn.execute(
        """
        EXPLAIN QUERY PLAN
        SELECT chat_id, message_id, sender_id, sent_at, edited_at, text, is_outgoing, reply_to_message_id
        FROM chat_messages
        WHERE chat_id = ? AND sender_id = ?
        ORDER BY sent_at DESC, message_id DESC
        LIMIT 3
        """,
        (-100123456, 42),
    ).fetchall()
    plan_text = " ".join(str(row) for row in plan_rows)
    assert "idx_chat_messages_sender_time" in plan_text
    assert "TEMP B-TREE" not in plan_text

    recent = store.get_user_messages(-100123456, 42, limit=3)
    assert [m.message_id for m in recent] == [3, 4, 5]
    store.close()


def test_admin_server_gzip_and_compact_status(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0
    app = TelegramBotApplication(cfg, tmp_path / "config.json", project_root=tmp_path)
    server = AdminServer(app)
    server.start()
    try:
        assert server.httpd is not None
        port = server.httpd.server_address[1]

        req_full = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/status",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req_full, timeout=5) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            assert "Accept-Encoding" in (resp.headers.get("Vary") or "")
            raw_full = resp.read()
            full_data = json.loads(gzip.decompress(raw_full).decode("utf-8"))

        req_compact = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/status?compact=1",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req_compact, timeout=5) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            raw_compact = resp.read()
            compact_data = json.loads(gzip.decompress(raw_compact).decode("utf-8"))

        assert len(full_data["history"]) >= 1
        assert compact_data["history"] == []
        assert len(compact_data["modules"]) == len(full_data["modules"])
        assert "config" not in compact_data["modules"][0]
        assert len(raw_compact) < len(raw_full)

        req_static = urllib.request.Request(
            f"http://127.0.0.1:{port}/app.js",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req_static, timeout=5) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            body = gzip.decompress(resp.read())
            assert b"refreshStatus" in body
    finally:
        server.stop()
        app.chat_history.close()


def test_ai_usage_incremental_cache_tracks_appends_and_rewrites(tmp_path: Path) -> None:
    usage_file = tmp_path / "ai_usage.jsonl"
    now = time.time()
    line1 = json.dumps({"ts": now, "model": "m1", "feature": "ai_chat", "total_tokens": 100, "success": True})
    usage_file.write_text(line1 + "\n", encoding="utf-8")

    s1 = build_ai_usage_stats(usage_file, "today")
    assert s1["summary"]["requests"] == 1
    assert s1["summary"]["total_tokens"] == 100

    # 追加新记录 -> 增量读取
    line2 = json.dumps({"ts": now + 1, "model": "m1", "feature": "ai_chat", "total_tokens": 250, "success": True})
    with usage_file.open("a", encoding="utf-8") as fp:
        fp.write(line2 + "\n")
    s2 = build_ai_usage_stats(usage_file, "today")
    assert s2["summary"]["requests"] == 2
    assert s2["summary"]["total_tokens"] == 350

    # 覆写更短文件 -> 自动全量重载
    usage_file.write_text(line1 + "\n", encoding="utf-8")
    s3 = build_ai_usage_stats(usage_file, "today")
    assert s3["summary"]["requests"] == 1
    assert s3["summary"]["total_tokens"] == 100


def test_read_log_tail_handles_multi_chunk_files(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    log_file = log_dir / "bot.log"
    lines = [f"2026-12-08 12:00:00 INFO [test] line-{idx:05d} " + ("x" * 80) + "\n" for idx in range(2000)]
    log_file.write_text("".join(lines), encoding="utf-8")

    tail = read_log_tail(LogConfig(dir="logs", file_name="bot.log"), tmp_path, "bot.log", lines=25)
    assert tail == "".join(lines[-25:])


def test_magnetboard_auth_cache_reuses_token_and_relogins_on_401() -> None:
    clear_magnetboard_caches()
    state = {"logins": 0, "valid_token": "tok-1", "fail_next_export": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if self.path == "/api/auth/login":
                state["logins"] += 1
                state["valid_token"] = f"tok-{state['logins']}"
                body = json.dumps({"success": True, "access_token": state["valid_token"]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/data/export":
                auth = self.headers.get("Authorization") or ""
                if state["fail_next_export"] or auth != f"Bearer {state['valid_token']}":
                    state["fail_next_export"] = False
                    body = json.dumps({"success": False, "detail": "expired"}).encode("utf-8")
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = b"id,title\n1,ok\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        csv1 = export_csv_sync(base, "admin", "pw", source_site="demo", timeout=5.0)
        csv2 = export_csv_sync(base, "admin", "pw", source_site="demo", timeout=5.0)
        assert "1,ok" in csv1 and "1,ok" in csv2
        assert state["logins"] == 1  # 第二次复用缓存令牌

        # 模拟服务端令牌失效返回 401 -> 自动重登并重试成功
        state["fail_next_export"] = True
        csv3 = export_csv_sync(base, "admin", "pw", source_site="demo", timeout=5.0)
        assert "1,ok" in csv3
        assert state["logins"] == 2
    finally:
        server.shutdown()
        server.server_close()
        clear_magnetboard_caches()


def test_word_cloud_fast_layout_has_zero_overlaps() -> None:
    words = [
        {"word": f"热词{i}", "count": 200 - i, "size": max(14, 68 - i // 3), "color": "#1d4ed8"}
        for i in range(120)
    ]
    img = Image.new("RGB", (960, 540), "#ffffff")
    draw = ImageDraw.Draw(img)
    placed = layout_words(draw, words, 960, 540, 32, find_word_cloud_font())
    assert len(placed) >= 15
    for idx in range(len(placed)):
        assert overlaps(placed[idx], placed[:idx]) is False
