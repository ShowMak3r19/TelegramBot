from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from telegram_bot.config import NonoAvatarSyncConfig, nono_avatar_sync_config_from_dict
from telegram_bot.modules.checkin import (
    build_sent_key,
    describe_cron_schedule,
    due_checkin_cron,
    validate_cron_schedule,
)
from telegram_bot.shared.contracts import HandlerResult
from telegram_bot.shared.nono_api import NonoClient, pick_best_mystery_candidate
from telegram_bot.shared.telegram_io import atomic_write_text

from .base import ModuleCard

logger = logging.getLogger(__name__)

ClientFactory = Callable[[NonoAvatarSyncConfig], Any]
_HISTORY_LIMIT = 50
_SCHEDULER_TICK_SECONDS = 15.0
_SAVE_EVERY_ACTORS = 25
_SAMPLE_LIMIT = 15
_CANDIDATE_FETCH_WORKERS = 4
_CANDIDATE_PREFETCH_BATCH = 16


def _default_client(config: NonoAvatarSyncConfig) -> NonoClient:
    return NonoClient(
        config.base_url,
        config.username,
        config.password,
        timeout=config.request_timeout_seconds,
        bypass_proxy=config.bypass_proxy,
    )


def _describe_scan_cron(schedule: str) -> tuple[str, bool]:
    try:
        text = describe_cron_schedule(schedule).replace("发送", "扫描")
        return text, True
    except ValueError as exc:
        return str(exc), False


class NonoAvatarSyncModule:
    """定时扫描 NONO 演员库与神秘分享候选源，自动补齐新可替换演员并随上游新图增量更新。

    判定机制：
    - 本地 state 按 actor_id 记录上次应用的神秘分享候选 url（内容寻址含图片 sha256）。
    - 首次遇到本地无记录、但 NONO 审计日志中最近一次换图来源已为 mystery 的演员时，
      直接将当前按优选策略选出的最佳候选 url 采信为本地基线，不重复上传；
    - 新演员 / 原无神秘分享候选演员一旦出现候选立即替换；
    - 已建基线或已替换的演员若最佳候选 url 发生变化（上游更新图片或出现更优候选），自动更新；
    - 支持预览检测（dry_run，纯只读）与强制全量重刷（force）。
    """

    def __init__(
        self,
        card: ModuleCard,
        config: NonoAvatarSyncConfig,
        project_root: Path | None = None,
        *,
        client_factory: ClientFactory = _default_client,
        now_provider: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.card = card
        self.config = config
        self.project_root = project_root or Path.cwd()
        self._client_factory = client_factory
        self._now_provider = now_provider or (lambda: datetime.now().astimezone())
        self._sleep_fn = sleep_fn
        self._state_lock = threading.RLock()
        self._state = self._load_state()
        self._lock = asyncio.Lock()
        self._cancel_event = threading.Event()
        self._scheduler_task: asyncio.Task[None] | None = None
        self._scan_task: asyncio.Task[None] | None = None
        self._running = False
        self._scanning = False
        self._progress: dict[str, Any] = {}
        self._sync_card_config()
        self._refresh_metrics()

    # ---- 生命周期 ----
    async def start(self) -> None:
        self._running = True
        self._cancel_event.clear()
        self.card.status = "running"
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(self._scheduler_loop(), name="nono-avatar-sync-scheduler")
        self._refresh_metrics()
        logger.info(
            "NONO avatar sync started: schedule_enabled=%s cron=%s",
            self.config.schedule_enabled,
            self.config.cron.replace("\n", "; "),
        )

    async def stop(self) -> None:
        self._running = False
        self._cancel_event.set()
        tasks = [task for task in (self._scheduler_task, self._scan_task) if task is not None]
        self._scheduler_task = None
        self._scan_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._scanning = False
        self._progress = {}
        self.card.status = "stopped"
        self._refresh_metrics()
        logger.info("NONO avatar sync stopped")

    async def wait_idle(self) -> None:
        if self._scan_task is not None:
            await asyncio.gather(self._scan_task, return_exceptions=True)

    @property
    def scanning(self) -> bool:
        return self._scanning or self._lock.locked()

    async def handle_message(self, message: Any) -> HandlerResult:
        return HandlerResult.ignored(self.card.id)

    # ---- 调度与触发 ----
    def request_scan(self, *, dry_run: bool = False, force: bool = False) -> bool:
        if not self._running or self.scanning or (self._scan_task is not None and not self._scan_task.done()):
            return False
        loop = asyncio.get_running_loop()
        self._cancel_event.clear()
        self._scanning = True
        mode_label = "预览检测" if dry_run else ("强制全量重刷" if force else "增量扫描")
        self._progress = {"stage": f"准备开始{mode_label}…", "current": 0, "total": 0}
        self._scan_task = loop.create_task(
            self.run_once(dry_run=dry_run, force=force, trigger="manual"),
            name="nono-avatar-sync-run",
        )
        self._refresh_metrics()
        return True

    async def _scheduler_loop(self) -> None:
        while True:
            try:
                await self._tick(self._now_provider())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("NONO avatar sync scheduler tick failed")
            await asyncio.sleep(_SCHEDULER_TICK_SECONDS)

    async def _tick(self, now: datetime) -> bool:
        if not self._running or not self.config.schedule_enabled:
            return False
        if not self.config.base_url.strip() or not self.config.password:
            return False
        due_time = due_checkin_cron(self.config.cron, now)
        if due_time is None:
            return False
        key = build_sent_key("nono_avatar_sync", now, due_time)
        ran_keys = self._ran_keys()
        if key in ran_keys:
            return False
        if self.scanning:
            return False
        ran_keys[key] = time.time()
        self._prune_ran_keys(now)
        self._save_state()
        await self.run_once(dry_run=False, force=False, trigger="schedule")
        return True

    async def run_once(
        self,
        *,
        dry_run: bool = False,
        force: bool = False,
        trigger: str = "manual",
    ) -> dict[str, Any]:
        if self._lock.locked():
            return {"status": "busy", "detail": "已有扫描任务在运行"}
        config_snapshot = nono_avatar_sync_config_from_dict(asdict(self.config))
        mode = "dry_run" if dry_run else ("force" if force else "incremental")
        label = "预览检测" if dry_run else ("强制全量重刷" if force else ("定时扫描" if trigger == "schedule" else "增量扫描"))
        async with self._lock:
            self._scanning = True
            self._cancel_event.clear()
            self._progress = {"stage": f"正在连接 NONO（{label}）…", "current": 0, "total": 0}
            self._refresh_metrics()
            try:
                summary = await asyncio.to_thread(
                    self._execute_scan_sync,
                    config_snapshot,
                    dry_run=dry_run,
                    force=force,
                    mode=mode,
                    label=label,
                )
            except asyncio.CancelledError:
                self._cancel_event.set()
                self._log("cancelled", label, "扫描任务已取消")
                raise
            except Exception as exc:
                logger.exception("NONO avatar %s failed", label)
                detail = str(exc)[:260]
                self._log("failed", label, detail)
                summary = {"status": "failed", "mode": mode, "detail": detail}
            finally:
                self._scanning = False
                self._progress = {}
                self._save_state()
                self._refresh_metrics()
            return summary

    # ---- 核心扫描执行（在工作线程运行） ----
    def _execute_scan_sync(
        self,
        config: NonoAvatarSyncConfig,
        *,
        dry_run: bool,
        force: bool,
        mode: str,
        label: str,
    ) -> dict[str, Any]:
        if not config.base_url.strip():
            raise RuntimeError("未配置 NONO 服务地址")
        if not config.username.strip() or not config.password:
            raise RuntimeError("未配置 NONO 登录账号或密码")

        started = time.monotonic()
        stats = {
            "total_actors": 0,
            "replaced": 0,
            "updated": 0,
            "baselined": 0,
            "would_replace": 0,
            "would_update": 0,
            "would_baseline": 0,
            "unchanged": 0,
            "no_mystery": 0,
            "errors": 0,
            "multi_candidates": 0,
        }
        samples: list[dict[str, Any]] = []
        sync_note = ""
        tracked = self._tracked_actors()

        client = self._client_factory(config)
        try:
            self._set_progress("正在登录 NONO…", 0, 0)
            client.login()

            if config.sync_actors_before_scan and not dry_run:
                self._set_progress("正在同步 Emby 演员库…", 0, 0)
                try:
                    job_id = client.trigger_actor_sync()
                    client.wait_job(
                        job_id,
                        timeout=config.sync_timeout_seconds,
                        poll_interval=2.0,
                        cancel_check=self._cancel_event.is_set,
                    )
                    sync_note = "已同步 Emby 演员库"
                except Exception as exc:
                    if self._cancel_event.is_set():
                        raise
                    sync_note = f"同步 Emby 失败（已继续扫描现有列表）：{str(exc)[:100]}"
                    logger.warning("NONO actor sync failed before scan: %s", exc)

            if self._cancel_event.is_set():
                return {"status": "cancelled", "mode": mode, "detail": "扫描已取消"}

            self._set_progress("正在拉取演员列表…", 0, 0)
            actors = client.list_actors()
            stats["total_actors"] = len(actors)

            audit_sources: dict[str, tuple[str, str]] = {}
            if not force:
                self._set_progress("正在读取历史换图审计记录…", 0, len(actors))
                audit_sources = client.list_latest_avatar_audit_sources()

            dirty_count = 0
            valid_actors: list[tuple[int, str, str]] = []
            for idx, actor in enumerate(actors, 1):
                aid = str(actor.get("id") or "").strip()
                if not aid:
                    continue
                name = str(actor.get("name") or aid)
                valid_actors.append((idx, aid, name))

            def _fetch_one(actor_id: str) -> tuple[list[dict[str, Any]] | None, Exception | None]:
                if self._cancel_event.is_set():
                    return None, None
                try:
                    return client.get_mystery_candidates(actor_id), None
                except Exception as exc:
                    return None, exc

            def _iter_fetched() -> Any:
                if len(valid_actors) <= 1:
                    for item in valid_actors:
                        cands, err = _fetch_one(item[1])
                        yield item, cands, err
                    return
                workers = min(_CANDIDATE_FETCH_WORKERS, len(valid_actors))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for start in range(0, len(valid_actors), _CANDIDATE_PREFETCH_BATCH):
                        if self._cancel_event.is_set():
                            return
                        batch = valid_actors[start : start + _CANDIDATE_PREFETCH_BATCH]
                        futures = [pool.submit(_fetch_one, item[1]) for item in batch]
                        for item, fut in zip(batch, futures):
                            if self._cancel_event.is_set():
                                for pending in futures:
                                    pending.cancel()
                                return
                            cands, err = fut.result()
                            yield item, cands, err

            for (idx, aid, name), candidates, fetch_err in _iter_fetched():
                if self._cancel_event.is_set():
                    return {"status": "cancelled", "mode": mode, "detail": f"扫描在第 {idx}/{len(actors)} 位取消"}
                self._set_progress(f"扫描 {name}", idx, len(actors))

                if fetch_err is not None:
                    stats["errors"] += 1
                    logger.warning("NONO mystery candidates failed: actor=%s (%s) err=%s", aid, name, fetch_err)
                    continue

                if not candidates:
                    stats["no_mystery"] += 1
                    continue

                if len(candidates) > 1:
                    stats["multi_candidates"] += 1

                chosen, _ = pick_best_mystery_candidate(name, candidates)
                chosen_url = str(chosen.get("url") or "").strip()
                chosen_source = str(chosen.get("source") or "mystery").strip() or "mystery"
                prev = tracked.get(aid) if isinstance(tracked.get(aid), dict) else None
                prev_url = str(prev.get("url") or "").strip() if prev else ""

                if force:
                    action = "updated" if prev_url else "replaced"
                elif prev_url:
                    if prev_url == chosen_url:
                        stats["unchanged"] += 1
                        continue
                    action = "updated"
                else:
                    audit_source, audit_at = audit_sources.get(aid, ("", ""))
                    if audit_source == "mystery":
                        if dry_run:
                            stats["would_baseline"] += 1
                        else:
                            with self._state_lock:
                                tracked[aid] = _build_actor_record(
                                    name=name,
                                    chosen=chosen,
                                    source=chosen_source,
                                    applied_at=audit_at or time.strftime("%Y-%m-%d %H:%M:%S"),
                                    baseline=True,
                                )
                            stats["baselined"] += 1
                            dirty_count += 1
                            if dirty_count >= _SAVE_EVERY_ACTORS:
                                self._save_state()
                                dirty_count = 0
                        continue
                    action = "replaced"

                if dry_run:
                    key = "would_update" if action == "updated" else "would_replace"
                    stats[key] += 1
                    if len(samples) < _SAMPLE_LIMIT:
                        samples.append(
                            {
                                "actor_id": aid,
                                "name": name,
                                "action": action,
                                "label": str(chosen.get("label") or ""),
                                "size": f"{chosen.get('width') or 0}x{chosen.get('height') or 0}",
                            }
                        )
                    continue

                try:
                    client.apply_avatar(aid, chosen_url, source=chosen_source)
                except Exception as exc:
                    stats["errors"] += 1
                    logger.warning("NONO apply avatar failed: actor=%s (%s) err=%s", aid, name, exc)
                    continue

                now_str = time.strftime("%Y-%m-%d %H:%M:%S")
                with self._state_lock:
                    tracked[aid] = _build_actor_record(
                        name=name,
                        chosen=chosen,
                        source=chosen_source,
                        applied_at=now_str,
                        baseline=False,
                    )
                    counters = self._state.setdefault("counters", {})
                    counters[action] = int(counters.get(action, 0)) + 1
                stats[action] += 1
                if len(samples) < _SAMPLE_LIMIT:
                    samples.append(
                        {
                            "actor_id": aid,
                            "name": name,
                            "action": action,
                            "label": str(chosen.get("label") or ""),
                            "size": f"{chosen.get('width') or 0}x{chosen.get('height') or 0}",
                        }
                    )
                self._save_state()
                dirty_count = 0
                if config.request_delay_seconds > 0:
                    self._sleep_fn(config.request_delay_seconds)

            if dirty_count > 0:
                self._save_state()
        finally:
            try:
                client.close()
            except Exception:
                pass

        elapsed = round(time.monotonic() - started, 1)
        detail = _format_summary_detail(stats, dry_run=dry_run, elapsed=elapsed, sync_note=sync_note, samples=samples)
        status = "dry_run" if dry_run else ("partial" if stats["errors"] > 0 else "completed")
        with self._state_lock:
            self._state["last_scan_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._state["last_stats"] = stats
        self._log(status, label, detail)
        return {
            "status": status,
            "mode": mode,
            "elapsed_seconds": elapsed,
            "stats": stats,
            "samples": samples,
            "detail": detail,
        }

    # ---- 状态与指标 ----
    def _set_progress(self, stage: str, current: int, total: int) -> None:
        self._progress = {"stage": stage, "current": current, "total": total}
        self._refresh_metrics()

    def _tracked_actors(self) -> dict[str, Any]:
        if not isinstance(self._state.get("actors"), dict):
            self._state["actors"] = {}
        return self._state["actors"]

    def _ran_keys(self) -> dict[str, float]:
        raw = self._state.get("ran_keys")
        if not isinstance(raw, dict):
            self._state["ran_keys"] = {}
            return self._state["ran_keys"]
        return raw

    def _prune_ran_keys(self, now: datetime) -> None:
        prefix = now.strftime("%Y-%m-%d")
        self._state["ran_keys"] = {
            k: v for k, v in self._ran_keys().items() if str(k).startswith(prefix)
        }

    def _log(self, status: str, title: str, detail: str) -> None:
        item = {
            "status": status,
            "title": title,
            "detail": detail,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with self._state_lock:
            history = self._state.setdefault("history", [])
            history.insert(0, item)
            del history[_HISTORY_LIMIT:]
            self._state["last"] = item
        logger.info("NONO avatar sync %s: %s · %s", status, title, detail)
        self._refresh_metrics()

    def _resolve(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.project_root / path

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._resolve(self.config.state_store).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_state(self) -> None:
        path = self._resolve(self.config.state_store)
        try:
            with self._state_lock:
                payload = json.dumps(self._state, ensure_ascii=False, indent=2)
            atomic_write_text(path, payload)
        except OSError:
            logger.warning("Failed to save NONO avatar sync state", exc_info=True)

    def _refresh_metrics(self) -> None:
        with self._state_lock:
            counters = self._state.get("counters") or {}
            tracked_count = len(self._state.get("actors") or {})
            last_scan_at = str(self._state.get("last_scan_at") or "")
            last_stats = dict(self._state.get("last_stats") or {})
            last = dict(self._state.get("last") or {})
            history = list(self._state.get("history") or [])[:20]
            replaced = int(counters.get("replaced", 0))
            updated = int(counters.get("updated", 0))
        self.card.metrics = {
            "replaced": replaced,
            "updated": updated,
            "tracked": tracked_count,
            "running": self.scanning,
            "progress": dict(self._progress),
            "last_scan_at": last_scan_at,
            "last_stats": last_stats,
            "last": last,
            "history": history,
        }

    # ---- 配置 ----
    def update_config(self, values: dict[str, Any]) -> None:
        data = values.get("nono_avatar_sync", values)
        if not isinstance(data, dict):
            return
        merged = {**asdict(self.config), **dict(data)}
        if not str(data.get("password") or ""):
            merged["password"] = self.config.password
        cron_text = str(merged.get("cron") or "").strip()
        if cron_text:
            merged["cron"] = validate_cron_schedule(cron_text)
        else:
            merged["cron"] = "30 4 * * *"
        prev_store = self.config.state_store
        self.config = nono_avatar_sync_config_from_dict(merged)
        if self.config.state_store != prev_store:
            self._state = self._load_state()
        self._sync_card_config()
        self._refresh_metrics()

    def _sync_card_config(self) -> None:
        config = asdict(self.config)
        config["password"] = ""
        config["has_password"] = bool(self.config.password)
        desc, valid = _describe_scan_cron(self.config.cron)
        config["schedule_description"] = desc
        config["schedule_valid"] = valid
        self.card.config = config


def _build_actor_record(
    *,
    name: str,
    chosen: dict[str, Any],
    source: str,
    applied_at: str,
    baseline: bool,
) -> dict[str, Any]:
    return {
        "name": name,
        "url": str(chosen.get("url") or "").strip(),
        "label": str(chosen.get("label") or "").strip(),
        "width": int(chosen.get("width") or 0),
        "height": int(chosen.get("height") or 0),
        "publisher_number": int(chosen.get("publisher_number") or 0),
        "source": source,
        "applied_at": applied_at,
        "baseline": bool(baseline),
    }


def _format_summary_detail(
    stats: dict[str, int],
    *,
    dry_run: bool,
    elapsed: float,
    sync_note: str,
    samples: list[dict[str, Any]],
) -> str:
    parts = [f"共 {stats['total_actors']} 位演员"]
    if dry_run:
        parts.append(f"可新替换 {stats['would_replace']}")
        parts.append(f"有新图可更新 {stats['would_update']}")
        if stats["would_baseline"]:
            parts.append(f"待建基线 {stats['would_baseline']}")
    else:
        parts.append(f"新替换 {stats['replaced']}")
        parts.append(f"已更新 {stats['updated']}")
        if stats["baselined"]:
            parts.append(f"建基线 {stats['baselined']}")
    parts.append(f"无变化 {stats['unchanged']}")
    parts.append(f"无神秘分享 {stats['no_mystery']}")
    if stats["errors"]:
        parts.append(f"失败 {stats['errors']}")
    parts.append(f"耗时 {elapsed}s")
    if sync_note:
        parts.append(sync_note)
    if samples:
        preview = "、".join(item["name"] for item in samples[:5])
        suffix = f" 等 {len(samples)} 位" if len(samples) > 5 else ""
        parts.append(f"变更样本：{preview}{suffix}")
    return " · ".join(parts)
