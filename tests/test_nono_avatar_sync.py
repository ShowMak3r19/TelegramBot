from __future__ import annotations

import asyncio
import http.server
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from telegram_bot.app import TelegramBotApplication
from telegram_bot.config import AppConfig, NonoAvatarSyncConfig
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.nono_avatar_sync import NonoAvatarSyncModule
from telegram_bot.shared.nono_api import NonoApiError, NonoClient, pick_best_mystery_candidate


class FakeNonoClient:
    def __init__(
        self,
        *,
        actors: list[dict[str, Any]],
        candidates: dict[str, list[dict[str, Any]]],
        audit_sources: dict[str, tuple[str, str]] | None = None,
        sync_fails: bool = False,
        fail_apply_ids: set[str] | None = None,
    ) -> None:
        self.actors = actors
        self.candidates = candidates
        self.audit_sources = dict(audit_sources or {})
        self.sync_fails = sync_fails
        self.fail_apply_ids = set(fail_apply_ids or set())
        self.logged_in = False
        self.closed = False
        self.sync_calls = 0
        self.wait_calls: list[str] = []
        self.applied: list[tuple[str, str, str]] = []

    def login(self) -> dict[str, Any]:
        self.logged_in = True
        return {"ok": True}

    def close(self) -> None:
        self.closed = True

    def trigger_actor_sync(self) -> str:
        self.sync_calls += 1
        if self.sync_fails:
            raise NonoApiError("emby offline")
        return "job-sync-1"

    def wait_job(self, job_id: str, **_: Any) -> dict[str, Any]:
        self.wait_calls.append(job_id)
        return {"id": job_id, "status": "completed"}

    def list_actors(self) -> list[dict[str, Any]]:
        return list(self.actors)

    def list_latest_avatar_audit_sources(self) -> dict[str, tuple[str, str]]:
        return dict(self.audit_sources)

    def get_mystery_candidates(self, actor_id: str) -> list[dict[str, Any]]:
        return list(self.candidates.get(actor_id, []))

    def apply_avatar(self, actor_id: str, url: str, *, source: str = "mystery") -> dict[str, Any]:
        if actor_id in self.fail_apply_ids:
            raise NonoApiError("upload error")
        self.applied.append((actor_id, source, url))
        return {"ok": True}


def _make_module(
    tmp_path: Path,
    client_factory: Any,
    **overrides: Any,
) -> NonoAvatarSyncModule:
    cfg = NonoAvatarSyncConfig(
        base_url="http://127.0.0.1:9597",
        username="admin",
        password="secret",
        request_delay_seconds=0.0,
        state_store=str(tmp_path / "nono_state.json"),
        **overrides,
    )
    card = ModuleCard(
        id="nono_avatar_sync",
        name="NONO 头像同步",
        description="test",
        category="automation",
        enabled=True,
    )
    return NonoAvatarSyncModule(card, cfg, tmp_path, client_factory=client_factory, sleep_fn=lambda _: None)


def test_pick_best_mystery_candidate_prefers_primary_name_then_resolution_then_publisher() -> None:
    cands = [
        {"label": "旧艺名", "width": 2000, "height": 2000, "publisher_number": 1, "url": "https://img/old.jpg"},
        {"label": "三崎なな", "width": 800, "height": 1000, "publisher_number": 2, "url": "https://img/low.jpg"},
        {"label": "三崎なな", "width": 1200, "height": 1500, "publisher_number": 3, "url": "https://img/hi-pub3.jpg"},
        {"label": "三崎なな", "width": 1200, "height": 1500, "publisher_number": 1, "url": "https://img/hi-pub1.jpg"},
    ]
    best, idx = pick_best_mystery_candidate("三崎なな", cands)
    assert idx == 3
    assert best["url"] == "https://img/hi-pub1.jpg"


def test_incremental_scan_adopts_baseline_replaces_new_and_updates_when_url_changes(tmp_path: Path) -> None:
    actors = [
        {"id": "1", "name": "ActorA"},  # 已有 mystery 审计记录 -> 首轮建基线不上传
        {"id": "2", "name": "ActorB"},  # 新演员无审计记录 -> 首轮立刻替换
        {"id": "3", "name": "ActorC"},  # 审计记录最近是 tmdb -> 首轮替换
        {"id": "4", "name": "ActorD"},  # 无神秘分享候选 -> 跳过
    ]
    url_a_v1 = "https://cdn.example/images/aaa111.jpg"
    url_a_v2 = "https://cdn.example/images/aaa222.jpg"
    url_b = "https://cdn.example/images/bbb111.jpg"
    url_c = "https://cdn.example/images/ccc111.jpg"
    url_d_new = "https://cdn.example/images/ddd111.jpg"

    cands_round1 = {
        "1": [{"source": "mystery", "label": "ActorA", "width": 1000, "height": 1200, "publisher_number": 1, "url": url_a_v1}],
        "2": [{"source": "mystery", "label": "ActorB", "width": 900, "height": 1100, "publisher_number": 1, "url": url_b}],
        "3": [{"source": "mystery", "label": "ActorC", "width": 800, "height": 1000, "publisher_number": 1, "url": url_c}],
        "4": [],
    }
    client1 = FakeNonoClient(
        actors=actors,
        candidates=cands_round1,
        audit_sources={"1": ("mystery", "2026-12-01T04:50:00Z"), "3": ("tmdb", "2026-11-20T00:00:00Z")},
    )
    clients = [client1]
    module = _make_module(tmp_path, lambda _cfg: clients.pop(0))

    res1 = asyncio.run(module.run_once(dry_run=False, force=False))
    assert res1["status"] == "completed"
    assert client1.logged_in is True
    assert client1.closed is True
    assert client1.sync_calls == 1
    assert client1.wait_calls == ["job-sync-1"]
    assert res1["stats"]["baselined"] == 1
    assert res1["stats"]["replaced"] == 2
    assert res1["stats"]["updated"] == 0
    assert res1["stats"]["no_mystery"] == 1
    assert [aid for aid, _, _ in client1.applied] == ["2", "3"]
    assert module.card.metrics["tracked"] == 3

    # 第二轮：ActorA 上游更新了图片 sha256（URL 变了），ActorD 新出现候选，ActorB/C 无变化
    cands_round2 = {
        "1": [{"source": "mystery", "label": "ActorA", "width": 1400, "height": 1800, "publisher_number": 1, "url": url_a_v2}],
        "2": [{"source": "mystery", "label": "ActorB", "width": 900, "height": 1100, "publisher_number": 1, "url": url_b}],
        "3": [{"source": "mystery", "label": "ActorC", "width": 800, "height": 1000, "publisher_number": 1, "url": url_c}],
        "4": [{"source": "mystery", "label": "ActorD", "width": 1000, "height": 1000, "publisher_number": 1, "url": url_d_new}],
    }
    client2 = FakeNonoClient(actors=actors, candidates=cands_round2)
    clients.append(client2)

    res2 = asyncio.run(module.run_once(dry_run=False, force=False))
    assert res2["status"] == "completed"
    assert res2["stats"]["updated"] == 1
    assert res2["stats"]["replaced"] == 1
    assert res2["stats"]["unchanged"] == 2
    assert client2.applied == [("1", "mystery", url_a_v2), ("4", "mystery", url_d_new)]
    assert module.card.metrics["tracked"] == 4
    assert module.card.metrics["replaced"] == 3
    assert module.card.metrics["updated"] == 1


def test_dry_run_is_readonly_and_force_reapplies_all(tmp_path: Path) -> None:
    actors = [
        {"id": "1", "name": "ActorA"},
        {"id": "2", "name": "ActorB"},
    ]
    cands = {
        "1": [{"source": "mystery", "label": "ActorA", "width": 1000, "height": 1200, "publisher_number": 1, "url": "https://cdn.example/1.jpg"}],
        "2": [{"source": "mystery", "label": "ActorB", "width": 1000, "height": 1200, "publisher_number": 1, "url": "https://cdn.example/2.jpg"}],
    }
    client_dry = FakeNonoClient(
        actors=actors,
        candidates=cands,
        audit_sources={"1": ("mystery", "2026-12-01T04:50:00Z")},
    )
    client_force = FakeNonoClient(actors=actors, candidates=cands)
    clients = [client_dry, client_force]
    module = _make_module(tmp_path, lambda _cfg: clients.pop(0))

    dry_res = asyncio.run(module.run_once(dry_run=True, force=False))
    assert dry_res["status"] == "dry_run"
    assert client_dry.sync_calls == 0
    assert client_dry.applied == []
    assert dry_res["stats"]["would_baseline"] == 1
    assert dry_res["stats"]["would_replace"] == 1
    assert module.card.metrics["tracked"] == 0  # 预览不写入本地跟踪状态

    force_res = asyncio.run(module.run_once(dry_run=False, force=True))
    assert force_res["status"] == "completed"
    assert len(client_force.applied) == 2
    assert module.card.metrics["tracked"] == 2


def test_sync_failure_falls_back_to_existing_actor_list(tmp_path: Path) -> None:
    client = FakeNonoClient(
        actors=[{"id": "9", "name": "NewActor"}],
        candidates={"9": [{"source": "mystery", "label": "NewActor", "width": 800, "height": 800, "publisher_number": 1, "url": "https://cdn.example/9.jpg"}]},
        sync_fails=True,
    )
    module = _make_module(tmp_path, lambda _cfg: client)
    res = asyncio.run(module.run_once())
    assert res["status"] == "completed"
    assert res["stats"]["replaced"] == 1
    assert "同步 Emby 失败" in res["detail"]


def test_scheduler_tick_runs_once_per_matching_cron_minute(tmp_path: Path) -> None:
    clients = [
        FakeNonoClient(actors=[], candidates={}),
        FakeNonoClient(actors=[], candidates={}),
    ]
    module = _make_module(tmp_path, lambda _cfg: clients.pop(0), cron="30 4 * * *")
    module._running = True

    t_miss = datetime(2026, 12, 1, 4, 29, 0)
    t_hit = datetime(2026, 12, 1, 4, 30, 10)
    t_hit_again = datetime(2026, 12, 1, 4, 30, 40)

    assert asyncio.run(module._tick(t_miss)) is False
    assert asyncio.run(module._tick(t_hit)) is True
    assert asyncio.run(module._tick(t_hit_again)) is False  # 同分钟不重复触发
    assert len(clients) == 1


def test_update_config_validates_cron_and_preserves_password(tmp_path: Path) -> None:
    module = _make_module(tmp_path, lambda _cfg: FakeNonoClient(actors=[], candidates={}))
    assert module.card.config["password"] == ""
    assert module.card.config["has_password"] is True

    module.update_config({"base_url": "http://127.0.0.1:9599/", "cron": "15 5 * * *", "password": ""})
    assert module.config.base_url == "http://127.0.0.1:9599"
    assert module.config.password == "secret"
    assert module.config.cron == "15 5 * * *"
    assert "05:15" in module.card.config["schedule_description"]

    with pytest.raises(ValueError, match="Cron"):
        module.update_config({"cron": "bad cron"})


def test_nono_client_sends_csrf_and_logs_out_cleanly() -> None:
    seen: list[tuple[str, str, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 0:
                self.rfile.read(length)
            csrf = self.headers.get("X-CSRF-Token", "")
            seen.append(("POST", self.path, csrf))
            if self.path == "/api/auth/login":
                payload = json.dumps({"ok": True, "data": {"user": {"username": "admin"}}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Set-Cookie", "nono_session=abc; Path=/")
                self.send_header("Set-Cookie", "nono_csrf=tok%2B123; Path=/")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            payload = json.dumps({"ok": True, "data": {"id": "job-1"}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with NonoClient(f"http://127.0.0.1:{port}", "admin", "pw", timeout=5.0) as client:
            job_id = client.trigger_actor_sync()
            assert job_id == "job-1"
    finally:
        server.shutdown()
        server.server_close()

    assert seen == [
        ("POST", "/api/auth/login", ""),
        ("POST", "/api/actors/sync", "tok+123"),
        ("POST", "/api/auth/logout", "tok+123"),
    ]


def test_admin_scan_endpoint_returns_conflict_when_disabled_and_starts_when_enabled(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.admin.host = "127.0.0.1"
    cfg.admin.port = 0
    cfg.nono_avatar_sync.base_url = "http://127.0.0.1:9597"
    cfg.nono_avatar_sync.password = "secret"
    cfg.nono_avatar_sync.state_store = str(tmp_path / "state.json")
    app = TelegramBotApplication(cfg, tmp_path / "config.json", project_root=tmp_path)
    mod = app.modules.get("nono_avatar_sync")
    assert isinstance(mod, NonoAvatarSyncModule)
    mod._client_factory = lambda _c: FakeNonoClient(actors=[], candidates={})

    loop = asyncio.new_event_loop()
    app.loop = loop
    loop_thread = threading.Thread(target=loop.run_forever, daemon=True)
    loop_thread.start()
    app.admin.start()
    port = app.admin.httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/api/modules/nono_avatar_sync/scan"
    try:
        # 模块未启用 -> 409
        req = urllib.request.Request(url, data=b'{"dry_run": true}', headers={"Content-Type": "application/json"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req, timeout=5)
        assert exc_info.value.code == 409

        # 启用模块 -> 200
        asyncio.run_coroutine_threadsafe(mod.start(), loop).result(timeout=5)
        mod.card.enabled = True
        req2 = urllib.request.Request(url, data=b'{"dry_run": true}', headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req2, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["ok"] is True
        asyncio.run_coroutine_threadsafe(mod.wait_idle(), loop).result(timeout=5)
        assert mod.card.metrics["last"]["status"] == "dry_run"
        asyncio.run_coroutine_threadsafe(mod.stop(), loop).result(timeout=5)
    finally:
        app.admin.stop()
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=5)
        loop.close()
        app.chat_history.close()
