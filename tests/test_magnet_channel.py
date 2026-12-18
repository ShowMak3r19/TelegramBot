from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from telegram_bot.config import MagnetImportConfig, magnet_import_config_from_dict
from telegram_bot.modules.base import ModuleCard
from telegram_bot.modules.magnet_channel_export import select_source_rows
from telegram_bot.modules.magnet_import import MagnetImportModule
from telegram_bot.shared.magnet_post_parser import extract_code, format_size, parse_magnet_post
from telegram_bot.shared.magnetboard_api import CSV_COLUMNS

CHANNEL = "-1000000000005"
ED2K = "ed2k://|file|www.98T.la@mide307_restored.mp4|8754846010|BA2E92C0F1F9719532448EED72DF6DF2|h=SHBW3R4QRRYL6HPCA34FISIUEHMO57A3|/"
POST = f"MIDE-307 奴隷人妻拍賣會 沖田杏梨\n\n這裡是有錢資產家們聚集的秘密俱樂部\n\n{ED2K}"


class CsvImporter:
    def __init__(self, error: Exception | None = None) -> None:
        self.rows: list[list[dict[str, str]]] = []
        self.error = error

    def __call__(self, base_url, username, password, file_path, file_name, **kwargs):
        self.kwargs = kwargs
        text = Path(file_path).read_text(encoding="utf-8")
        reader = csv.DictReader(io.StringIO(text))
        assert reader.fieldnames == [*CSV_COLUMNS, "forum_name"]
        rows = list(reader)
        self.rows.append(rows)
        if self.error:
            raise self.error
        return {"success": True, "data": {"imported_records": len(rows), "skipped_records": 0, "error_records": 0}}


def post_for(message_id: int) -> str:
    """每条消息一个不同的文件 hash，避免被文件去重拦下。"""
    return POST.replace("BA2E92C0F1F9719532448EED72DF6DF2", f"{message_id:032X}")


def make_message(message_id: int, text: str | None = None, chat_id: str = CHANNEL):
    return SimpleNamespace(
        id=message_id,
        chat_id=int(chat_id),
        message=post_for(message_id) if text is None else text,
        date=datetime(2026, 10, 24, 10, 17, 43, tzinfo=timezone.utc),
        document=None,
    )


def fake_enricher(base_url, username, password, rows, *, exclude_source):
    for row in rows:
        if row["code"] == "MIDE-307":
            row["cover_url"] = "https://img/mide307.jpg"
            row["images"] = json.dumps(["https://img/mide307.jpg"])
    return {"local": 1, "javdb": 0, "missing": 0}


def make_module(
    tmp_path: Path,
    importer,
    enricher=fake_enricher,
    exporter=None,
    deleter=None,
    record_deleter=None,
    auto_pusher=None,
    **overrides,
) -> MagnetImportModule:
    defaults = {"api_password": "secret", "channel_enabled": True, "channel_chat": CHANNEL, "channel_url_prefix": "https://t.me/example_channel", "channel_source_site": "sample", "channel_forum_id": "ExampleForum", "channel_forum_type": "ExampleForum", "channel_export_chat": "-1000000000002", "channel_export_source_site": "sample"}
    config = MagnetImportConfig(**{**defaults, **overrides})
    kwargs = {}
    if auto_pusher is not None:
        kwargs["auto_pusher"] = auto_pusher
    return MagnetImportModule(
        ModuleCard("magnet_import", "magnet", "", "automation", enabled=True),
        config,
        tmp_path,
        importer=importer,
        enricher=enricher,
        exporter=exporter or (lambda *args, **kwargs: ""),
        deleter=deleter or (lambda *args, **kwargs: 0),
        record_deleter=record_deleter or (lambda *args, **kwargs: 0),
        **kwargs,
    )


def history_of(messages):
    calls: list[int] = []

    async def reader(chat, *, min_id: int = 0):
        calls.append(min_id)
        for message in messages:
            if message.id > min_id:
                yield message

    reader.calls = calls
    return reader


def test_parse_post_extracts_code_title_links_and_size() -> None:
    post = parse_magnet_post(POST)
    assert post is not None
    assert post.code == "MIDE-307"
    assert post.title == "MIDE-307 奴隷人妻拍賣會 沖田杏梨"
    assert post.content == "這裡是有錢資產家們聚集的秘密俱樂部"
    assert post.links == [ED2K]
    assert format_size(post.size_bytes) == "8.15 GB"
    assert parse_magnet_post("纯文字没有链接") is None


def test_code_normalization_matches_magnetboard() -> None:
    assert extract_code("259LUXU-1835 ラグジュTV") == "LUXU-1835"
    assert extract_code("200GANA-3397 タイトル") == "GANA-3397"
    assert extract_code("FC2-PPV-4969013 タイトル") == "FC2PPV-4969013"
    assert extract_code("IPZZ-456(蓝光Remux)_restored") == "IPZZ-456"
    assert extract_code("www.98T.la@[LTX]ssni056.HD_restored.mp4", allow_compact=True) == "SSNI-056"
    assert extract_code("[myfans] 無題.mp4", allow_compact=True) == ""


def test_link_only_post_falls_back_to_file_name_and_keeps_multiple_links() -> None:
    post = parse_magnet_post("ed2k://|file|www.98T.la@390JAC-068_LTX.mp4|9099769089|4C311FEAE0C0EEE66F770C5A49ABCDEF|/")
    assert post is not None and post.code == "JAC-068"
    two = parse_magnet_post(
        "WAAA-192 标题\n\ned2k://|file|WAAA-192-LTX.mp4|1|6BBC5B2475993EA025FBCF07F68AA9D7|/\n\n"
        "magnet:?xt=urn:btih:c648167e0b621ce6d38892183f6381d3d5a4c76d"
    )
    assert two is not None and len(two.links) == 2


def test_config_parsing_for_channel_fields() -> None:
    parsed = magnet_import_config_from_dict({"channel_enabled": True, "channel_url_prefix": "https://t.me/x/", "channel_batch_size": 1})
    assert parsed.channel_enabled is True
    assert parsed.channel_url_prefix == "https://t.me/x"
    assert parsed.channel_batch_size == 10
    assert MagnetImportConfig().channel_enabled is False


def test_live_message_imports_one_row_with_mapped_fields(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer)

    async def run():
        result = await module.handle_message(SimpleNamespace(message=make_message(539, text=POST), chat_id=int(CHANNEL)))
        await module.wait_idle()
        return result

    result = asyncio.run(run())
    assert result.status == "handled"
    row = importer.rows[0][0]
    assert row["url"] == "https://t.me/example_channel/539"
    assert row["code"] == "MIDE-307"
    assert json.loads(row["magnets"]) == [ED2K]
    assert row["size"] == "8.15 GB"
    assert row["source_site"] == "sample"
    assert row["forum_type"] == "ExampleForum"
    assert row["magnet_hash"] == "ba2e92c0f1f9719532448eed72df6df2"  # momo 口径：文件 MD4
    assert row["published_at"] == "2026-10-24 18:17:43"
    assert row["id"] == "539"
    assert row["is_uncensored"] == "True"
    assert row["cover_url"] == "https://img/mide307.jpg"
    assert json.loads(row["images"]) == ["https://img/mide307.jpg"]
    assert module.card.metrics["channel"]["last_message_id"] == 539
    assert module.card.metrics["channel"]["imported"] == 1
    assert not list(tmp_path.joinpath("runtime/tmp/magnet_import").glob("*.csv"))


def test_channel_ignored_when_disabled_or_no_links(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer, channel_enabled=False)
    event = SimpleNamespace(message=make_message(1), chat_id=int(CHANNEL))
    assert asyncio.run(module.handle_message(event)).status == "ignored"
    module = make_module(tmp_path, importer)
    event = SimpleNamespace(message=make_message(2, text="公告"), chat_id=int(CHANNEL))
    assert asyncio.run(module.handle_message(event)).status == "ignored"
    assert importer.rows == []


def test_startup_catch_up_resumes_from_last_message_and_batches(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer, channel_batch_size=10)
    messages = [make_message(i) for i in range(1, 26)] + [make_message(26, text="无链接")]
    module.set_history_reader(history_of(messages))

    async def run(target):
        await target.start()
        await target.wait_idle()
        await target.stop()

    asyncio.run(run(module))
    assert [len(batch) for batch in importer.rows] == [10, 10, 5]
    assert module.card.metrics["channel"]["last_message_id"] == 25

    # 重启后只补拉 25 之后的消息
    importer2 = CsvImporter()
    reader = history_of(messages + [make_message(30)])
    restarted = make_module(tmp_path, importer2, channel_batch_size=10)
    restarted.set_history_reader(reader)
    asyncio.run(run(restarted))
    assert reader.calls == [25]
    assert [row["url"] for row in importer2.rows[0]] == ["https://t.me/example_channel/30"]


def test_full_scan_starts_from_zero_and_failed_live_import_is_retried(tmp_path: Path) -> None:
    failing = CsvImporter(error=RuntimeError("down"))
    module = make_module(tmp_path, failing)
    module.channel.state.update(chat=CHANNEL, last_message_id=50)

    async def live():
        await module.handle_message(SimpleNamespace(message=make_message(51), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(live())
    assert module.card.metrics["channel"]["last"]["status"] == "failed"
    assert module.channel.state["pending_from"] == 51

    importer = CsvImporter()
    module.channel._importer = importer
    reader = history_of([make_message(i) for i in (10, 51)])
    module.set_history_reader(reader)

    async def scan(full):
        module._running = True
        assert module.request_channel_scan(full=full)
        await module.wait_idle()

    asyncio.run(scan(False))
    assert reader.calls == [50]
    assert "pending_from" not in module.channel.state
    asyncio.run(scan(True))
    assert reader.calls == [50, 0]
    assert module.card.metrics["channel"]["last"]["status"] == "imported"
    assert module.card.metrics["channel"]["scanning"] is False


def test_uncensored_markers() -> None:
    def flag(name: str) -> bool:
        post = parse_magnet_post(f"ABC-123 标题\n\ned2k://|file|{name}|1|BA2E92C0F1F9719532448EED72DF6DF2|/")
        assert post is not None
        return post.is_uncensored

    assert flag("www.98T.la@mide307_restored.mp4")
    assert flag("midv-887_restore.mp4")
    assert flag("SONE-054_LTX.mp4")
    assert flag("MIDA-824-U.mp4")
    assert flag("IPX-750_PJ.mp4")
    assert flag("IPZZ-081C(破解版)-有水印.mp4")
    assert not flag("WSA-001_wm.mp4")
    assert not flag("SOE-691-R.mp4")
    assert not flag("START-640.mp4")
    assert not flag("UNKO-001.mp4")


def test_enrichment_failure_still_imports(tmp_path: Path) -> None:
    def broken(*args, **kwargs):
        raise ConnectionError("javdb down")

    importer = CsvImporter()
    module = make_module(tmp_path, importer, enricher=broken)

    async def run():
        await module.handle_message(SimpleNamespace(message=make_message(7), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(run())
    assert importer.rows[0][0]["images"] == "[]"


def test_rebuild_deletes_source_then_reimports_from_start(tmp_path: Path) -> None:
    events: list[str] = []

    def deleter(base_url, username, password, *, source_site, url_prefix):
        events.append(f"delete:{source_site}:{url_prefix}")
        return 3

    class OrderedImporter(CsvImporter):
        def __call__(self, *args, **kwargs):
            events.append("import")
            return super().__call__(*args, **kwargs)

    importer = OrderedImporter()
    module = make_module(tmp_path, importer, deleter=deleter)
    module.channel.state.update(chat=CHANNEL, last_message_id=99)
    reader = history_of([make_message(1), make_message(2)])
    module.set_history_reader(reader)

    async def run():
        module._running = True
        assert module.request_channel_scan(full=False, rebuild=True)
        await module.wait_idle()

    asyncio.run(run())
    assert events == ["delete:sample:https://t.me/example_channel/", "import"]
    assert reader.calls == [0]
    assert module.card.metrics["channel"]["imported"] == 2
    assert "全量重建完成" in module.card.metrics["channel"]["last"]["detail"]


def test_rebuild_failure_keeps_error_and_does_not_import(tmp_path: Path) -> None:
    def deleter(*args, **kwargs):
        raise RuntimeError("delete refused")

    importer = CsvImporter()
    module = make_module(tmp_path, importer, deleter=deleter)
    module.set_history_reader(history_of([make_message(1)]))

    async def run():
        module._running = True
        module.request_channel_scan(full=True, rebuild=True)
        await module.wait_idle()

    asyncio.run(run())
    assert importer.rows == []
    assert module.card.metrics["channel"]["last"]["status"] == "failed"


EXPORT_CSV = (
    ",".join(CSV_COLUMNS)
    + "\n"
    + "\n".join(
        ",".join({"id": str(rid), "magnet_hash": f"h{rid}", "source_site": site, "title": f"T{rid}"}.get(col, "") for col in CSV_COLUMNS)
        for rid, site in ((120, "sample"), (50, "sample"), (300, "sample"), (999, "xjasna"))
    )
    + "\n"
)


def test_select_source_rows_sorted_by_record_id() -> None:
    fields, rows = select_source_rows(EXPORT_CSV, "sample")
    assert fields == CSV_COLUMNS
    assert [rid for rid, _ in rows] == [50, 120, 300]


def test_export_is_full_and_scheduled_run_skips_without_new_records(tmp_path: Path) -> None:
    sent: list[tuple[str, str, str]] = []
    export_text = [EXPORT_CSV]

    async def sender(chat, path, caption):
        sent.append((chat, Path(path).read_text(encoding="utf-8"), caption))

    module = make_module(tmp_path, CsvImporter(), exporter=lambda *args, **kwargs: export_text[0])
    module.set_file_sender(sender)
    job = module.export_job

    async def run():
        module._running = True
        manual = await module.run_channel_export()  # 后台按钮：总是发全量
        scheduled_same = await job.run_once()  # 定时：没有新记录 → 不发
        manual_again = await module.run_channel_export()  # 按钮：仍然发全量
        export_text[0] = EXPORT_CSV + ",".join(
            {"id": "400", "source_site": "sample", "title": "T400"}.get(col, "") for col in CSV_COLUMNS
        ) + "\n"
        scheduled_new = await job.run_once()  # 定时：有新记录 → 发全量
        return manual, scheduled_same, manual_again, scheduled_new

    manual, scheduled_same, manual_again, scheduled_new = asyncio.run(run())
    assert [manual["status"], scheduled_same["status"], manual_again["status"], scheduled_new["status"]] == [
        "sent", "empty", "sent", "sent"
    ]
    assert len(sent) == 3
    chat, content, caption = sent[0]
    assert chat == "-1000000000002"
    assert content.count("\n") == 4  # 表头 + 3 条 ltx，xjasna 不导出
    assert caption.startswith("sample 全量 3 条（本次新增 3 条）")
    assert sent[1][2].startswith("sample 全量 3 条（本次新增 0 条）")
    assert sent[2][1].count("\n") == 5 and sent[2][2].startswith("sample 全量 4 条（本次新增 1 条）")
    assert module.card.metrics["channel_export"]["last_record_id"] == 400
    assert not list((tmp_path / "runtime/tmp/magnet_import").glob("*.csv"))


def test_export_due_slot_window(tmp_path: Path) -> None:
    from datetime import timedelta as td

    tz = timezone(td(hours=8))
    module = make_module(tmp_path, CsvImporter(), channel_export_enabled=True)
    job = module.export_job
    friday_noon = datetime(2026, 10, 30, 12, 0, 20, tzinfo=tz)
    assert job.due_slot(friday_noon) == "2026-10-30 12:00"
    assert job.due_slot(friday_noon + td(minutes=20)) is None
    assert job.due_slot(friday_noon - td(days=1)) is None
    job.state["last_slot"] = "2026-10-30 12:00"
    assert job.due_slot(friday_noon) is None
    module.config.channel_export_enabled = False
    job.state.pop("last_slot")
    assert job.due_slot(friday_noon) is None


def export_text(records: list[tuple[int, int, str]]) -> str:
    """records: (库内 id, 消息 id, 文件 hash)。"""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for record_id, message_id, file_hash in records:
        writer.writerow({
            "id": record_id,
            "source_site": "sample",
            "url": f"https://t.me/example_channel/{message_id}",
            "magnet_hash": file_hash.lower(),
            "magnets": json.dumps([f"ed2k://|file|a.mp4|1|{file_hash}|/"]),
        })
    return out.getvalue()


def test_parse_strips_leading_symbol_and_collects_hashes() -> None:
    post = parse_magnet_post(
        "🔗 SONE-164\n\ned2k://|file| www.98T.la@SONE-164_wm.mp4 |7368231925|C0DBC9CB04BD857852978A778F7669D6|/"
    )
    assert post is not None
    assert post.title == "SONE-164" and post.code == "SONE-164"
    assert post.link_hashes == ["ed2k:c0dbc9cb04bd857852978a778f7669d6"]


def test_live_repost_of_same_file_is_skipped_keeping_earliest(tmp_path: Path) -> None:
    importer = CsvImporter()
    existing = export_text([(900, 600, "C0DBC9CB04BD857852978A778F7669D6")])
    module = make_module(tmp_path, importer, exporter=lambda *a, **k: existing)
    repost = "🔗 SONE-164\n\ned2k://|file|x.mp4|1|c0dbc9cb04bd857852978a778f7669d6|/"

    async def run():
        await module.handle_message(SimpleNamespace(message=make_message(603, text=repost), chat_id=int(CHANNEL)))
        await module.wait_idle()
        # 同一文件在新消息里第二次出现也拦下，不同文件正常导入
        await module.handle_message(SimpleNamespace(message=make_message(604), chat_id=int(CHANNEL)))
        await module.wait_idle()
        await module.handle_message(SimpleNamespace(message=make_message(605, text=post_for(604)), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(run())
    assert [row["url"] for batch in importer.rows for row in batch] == ["https://t.me/example_channel/604"]
    last = module.card.metrics["channel"]["last"]
    assert last["status"] == "skipped" and "#604" in last["detail"]
    assert module.card.metrics["channel"]["last_message_id"] == 605


def test_index_build_removes_existing_later_duplicates(tmp_path: Path) -> None:
    deleted: list[list[int]] = []
    existing = export_text([
        (10, 12, "A" * 32),
        (20, 314, "a" * 32),  # 与 #12 同文件，删
        (30, 600, "B" * 32),
        (40, 603, "B" * 32),  # 删
        (50, 601, "B" * 32),  # 删
        (60, 700, "C" * 32),
    ])
    module = make_module(
        tmp_path,
        CsvImporter(),
        exporter=lambda *a, **k: existing,
        record_deleter=lambda base, user, pw, ids: deleted.append(sorted(ids)) or len(ids),
    )
    index = asyncio.run(module.channel._ensure_index())
    assert deleted == [[20, 40, 50]]
    assert index["ed2k:" + "a" * 32] == 12 and index["ed2k:" + "b" * 32] == 600


def test_scan_batch_drops_duplicates_within_and_against_index(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer, exporter=lambda *a, **k: export_text([(1, 5, f"{5:032X}")]))
    module.set_history_reader(history_of([make_message(5), make_message(6), make_message(7, text=post_for(6))]))

    async def run():
        module._running = True
        assert module.request_channel_scan(full=True)
        await module.wait_idle()

    asyncio.run(run())
    assert [row["url"] for row in importer.rows[0]] == ["https://t.me/example_channel/5", "https://t.me/example_channel/6"]
    assert "重复帖 1" in module.card.metrics["channel"]["last"]["detail"]


LTX_POST = (
    "🎬 結婚前夜。無法忍耐初戀對象前女友巨乳誘惑 小花暖\n\n"
    "#LTX #PPPE-087 #自制 #4K #60FPS\n"
    "ed2k://|file|PPPE-087_LTX_4K.mp4|26820463637|5A7159DF6B83851AA886460FBE0BDF3F|/\n"
    "#发布_20261104_215742"
)


def test_parse_example_channel_post_takes_code_and_tags_from_hashtags() -> None:
    post = parse_magnet_post(LTX_POST)
    assert post is not None
    assert post.code == "PPPE-087"
    assert post.title == "結婚前夜。無法忍耐初戀對象前女友巨乳誘惑 小花暖"
    assert post.content == ""
    assert post.tags == ["自制", "4K", "60FPS"]
    assert post.is_uncensored is True
    # 旧版帖子标题带番号前缀、标点开头：去掉番号，保留「
    old = parse_magnet_post(
        "MIDA-837 「何でもしてアゲル」 石川澪\n\n#LTX #MIDA-837 #98T\n"
        "ed2k://|file|98T@MIDA-837-U_LTX.mp4|7418417758|4214FE4E5B36D9B6AE4D7B6B9059FB58|h=57CVJC63KAZVVUR6SESYOK5D7K7CG24L|/"
    )
    assert old.code == "MIDA-837" and old.title == "「何でもしてアゲル」 石川澪" and old.tags == ["98T"]


def test_example_channel_row_writes_tags_and_forum_name(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer)

    async def run():
        await module.handle_message(SimpleNamespace(message=make_message(2066, text=LTX_POST), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(run())
    row = importer.rows[0][0]
    assert row["url"] == "https://t.me/example_channel/2066"
    assert row["source_site"] == "sample" and row["magnet_hash"] == "5a7159df6b83851aa886460fbe0bdf3f"
    assert json.loads(row["tags"]) == ["自制", "4K", "60FPS"]
    assert row["forum_name"] == "ExampleForum"


def test_posts_matching_avdb_records_are_skipped_but_not_deleted(tmp_path: Path) -> None:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for record_id, magnet_hash, file_hash in ((5, "", "A" * 32), (6, "", "A" * 32), (7, "https://t.me/example_channel/9", "A" * 32)):
        writer.writerow({
            "id": record_id, "source_site": "sample", "url": magnet_hash,
            "magnets": json.dumps([f"ed2k://|file|a.mp4|1|{file_hash}|/"]),
        })
    deleted: list[list[int]] = []
    importer = CsvImporter()
    module = make_module(
        tmp_path,
        importer,
        exporter=lambda *a, **k: out.getvalue(),
        record_deleter=lambda base, user, pw, ids: deleted.append(sorted(ids)) or len(ids),
    )
    dup = "🎬 标题\n\n#LTX #ABC-123 #98T\ned2k://|file|x.mp4|1|" + "a" * 32 + "|/"

    async def run():
        await module.handle_message(SimpleNamespace(message=make_message(20, text=dup), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(run())
    assert importer.rows == []
    assert deleted == [[7]]  # 只删与 AVDB 重复的频道记录，AVDB 记录（含其内部重复）不动
    last = module.card.metrics["channel"]["last"]
    assert last["status"] == "skipped" and "库内已有记录" in last["detail"]


def test_channel_change_resets_progress(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer)
    module.channel.state.update(last_message_id=752, imported=637)  # 旧频道的进度（未记录 chat）
    reader = history_of([make_message(1), make_message(2)])
    module.set_history_reader(reader)

    async def run():
        await module.start()
        await module.wait_idle()
        await module.stop()

    asyncio.run(run())
    assert reader.calls == [0]
    assert module.channel.state["chat"] == CHANNEL
    assert module.card.metrics["channel"]["last_message_id"] == 2


def test_primary_file_hash_prefers_ed2k_md4_then_btih() -> None:
    from telegram_bot.shared.magnet_post_parser import normalize_magnet_hash, primary_file_hash

    ed2k = "ed2k://|file|a.mp4|1|21DB87E17D6EF61BA223DAFA8CEF69D8|/"
    magnet = "magnet:?xt=urn:btih:CE30094BD2CF37D12BD5A4A660256DB0B3936A92&dn=x"
    assert primary_file_hash(f"{magnet}\n{ed2k}") == "21db87e17d6ef61ba223dafa8cef69d8"
    assert primary_file_hash(magnet) == "ce30094bd2cf37d12bd5a4a660256db0b3936a92"
    assert primary_file_hash("") == ""
    row = {"source_site": "sample", "magnet_hash": "ltx-1", "magnets": json.dumps([ed2k])}
    assert normalize_magnet_hash(row, {"sample"}) and row["magnet_hash"] == "21db87e17d6ef61ba223dafa8cef69d8"
    other = {"source_site": "sehuatang", "magnet_hash": "1", "magnets": json.dumps([ed2k])}
    assert not normalize_magnet_hash(other, {"sample"}) and other["magnet_hash"] == "1"


def test_export_rewrites_legacy_magnet_hash(tmp_path: Path) -> None:
    sent: list[str] = []
    text = ",".join(CSV_COLUMNS) + "\n" + ",".join(
        {"id": "1", "source_site": "sample", "title": "T", "magnet_hash": "ltx-2085",
         "magnets": '"[""ed2k://|file|a.mp4|1|21DB87E17D6EF61BA223DAFA8CEF69D8|/""]"'}.get(col, "")
        for col in CSV_COLUMNS
    ) + "\n"

    async def sender(chat, path, caption):
        sent.append(Path(path).read_text(encoding="utf-8"))

    module = make_module(tmp_path, CsvImporter(), exporter=lambda *a, **k: text)
    module.set_file_sender(sender)

    async def run():
        module._running = True
        await module.run_channel_export()

    asyncio.run(run())
    row = next(csv.DictReader(io.StringIO(sent[0])))
    assert row["magnet_hash"] == "21db87e17d6ef61ba223dafa8cef69d8"


def test_channel_history_records_live_imported_skipped_and_failed(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer, web_base_url="https://momo.example.com")
    assert module.config.web_base_url == "https://momo.example.com"
    parsed_cfg = magnet_import_config_from_dict({"web_base_url": "https://momo.example.com/"})
    assert parsed_cfg.web_base_url == "https://momo.example.com"

    async def run():
        # 1) 实时导入成功
        await module.handle_message(SimpleNamespace(message=make_message(101, text=POST), chat_id=int(CHANNEL)))
        await module.wait_idle()
        # 2) 相同文件重复跳过
        await module.handle_message(SimpleNamespace(message=make_message(102, text=POST), chat_id=int(CHANNEL)))
        await module.wait_idle()
        # 3) 导入失败
        importer.error = RuntimeError("momo unreachable")
        await module.handle_message(SimpleNamespace(message=make_message(103), chat_id=int(CHANNEL)))
        await module.wait_idle()

    asyncio.run(run())
    channel_metrics = module.card.metrics["channel"]
    assert "history" not in channel_metrics
    assert channel_metrics["history_total"] == 3
    assert channel_metrics["history_counts"] == {"all": 3, "imported": 1, "skipped": 1, "failed": 1, "pushed": 0}

    page = module.query_channel_history(page=1, page_size=20)
    history = page["items"]
    assert page["total"] == 3
    assert page["filtered_total"] == 3
    assert page["total_pages"] == 1
    assert len(history) == 3
    assert [item["message_id"] for item in history] == [103, 102, 101]
    assert [item["status"] for item in history] == ["failed", "skipped", "imported"]
    assert all(item["mode"] == "live" for item in history)
    assert history[2]["code"] == "MIDE-307"
    assert history[2]["url"] == "https://t.me/example_channel/101"
    assert history[2]["size"] == "8.15 GB"
    assert history[2]["is_uncensored"] is True
    assert "文件相同" in history[1]["detail"]
    assert "momo unreachable" in history[0]["detail"]


def test_channel_history_records_full_catchup_and_supports_pagination(tmp_path: Path) -> None:
    importer = CsvImporter()
    module = make_module(tmp_path, importer, channel_batch_size=50)
    messages = [make_message(i) for i in range(1, 251)]
    # 第 251 条与第 1 条文件 hash 相同，应记为 skipped
    messages.append(make_message(251, text=post_for(1)))
    module.set_history_reader(history_of(messages))

    async def run():
        await module.start()
        await module.wait_idle()
        await module.stop()

    asyncio.run(run())
    channel_metrics = module.card.metrics["channel"]
    assert "history" not in channel_metrics
    assert channel_metrics["history_total"] == 251
    assert channel_metrics["history_counts"] == {"all": 251, "imported": 250, "skipped": 1, "failed": 0, "pushed": 0}

    p1 = module.query_channel_history(page=1, page_size=50)
    assert p1["page"] == 1
    assert p1["total_pages"] == 6
    assert len(p1["items"]) == 50
    assert p1["items"][0]["message_id"] == 251
    assert p1["items"][0]["status"] == "skipped"
    assert p1["items"][0]["mode"] == "catchup"
    assert p1["items"][1]["message_id"] == 250
    assert p1["items"][1]["status"] == "imported"
    assert p1["items"][-1]["message_id"] == 202

    p6 = module.query_channel_history(page=99, page_size=50)
    assert p6["page"] == 6
    assert [item["message_id"] for item in p6["items"]] == [1]

    skipped_only = module.query_channel_history(page=1, page_size=20, status="skipped")
    assert skipped_only["filtered_total"] == 1
    assert [item["message_id"] for item in skipped_only["items"]] == [251]

    by_msg = module.query_channel_history(page=1, page_size=20, query="#251")
    assert by_msg["filtered_total"] == 1
    assert by_msg["items"][0]["message_id"] == 251

    by_mode_label = module.query_channel_history(page=1, page_size=10, query="启动补漏")
    assert by_mode_label["filtered_total"] == 251

    # 重启模块后依然能从独立 SQLite 读取全部 251 条记录
    restarted = make_module(tmp_path, importer, channel_batch_size=50)
    assert restarted.card.metrics["channel"]["history_total"] == 251
    assert restarted.query_channel_history(page=6, page_size=50)["items"][0]["message_id"] == 1


def test_channel_history_backfills_full_momo_csv_and_ignores_non_channel_rows(tmp_path: Path) -> None:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for mid in range(1, 241):
        writer.writerow({
            "id": str(mid),
            "source_site": "sample",
            "url": f"https://t.me/example_channel/{mid}",
            "code": f"SSIS-{mid:03d}",
            "title": f"SSIS-{mid:03d} 测试影片 {mid}",
            "size": "5.20 GB",
            "is_uncensored": "True" if mid % 2 == 1 else "False",
            "created_at": f"2026-12-01 10:{mid % 60:02d}:00",
        })
    writer.writerow({
        "id": "999",
        "source_site": "sample",
        "url": "https://avdb.example/item/999",  # 同 source_site 但非频道 URL，必须排除
        "code": "AVDB-999",
        "title": "AVDB 记录",
        "created_at": "2026-12-02 10:00:00",
    })
    writer.writerow({
        "id": "1000",
        "source_site": "sehuatang",
        "url": "https://t.me/example_channel/9999",  # 其他来源必须排除
        "code": "OTHER-9999",
        "title": "其他来源",
    })
    export_calls = 0

    def fake_exporter(*args, **kwargs):
        nonlocal export_calls
        export_calls += 1
        return out.getvalue()

    module = make_module(tmp_path, CsvImporter(), exporter=fake_exporter)

    async def run():
        first = await module.sync_channel_history(force=False)
        second = await module.sync_channel_history(force=False)
        return first, second

    first, second = asyncio.run(run())
    assert first == {"status": "synced", "added": 240, "total": 240}
    assert second == {"status": "cached", "added": 0, "total": 240}
    assert export_calls == 1
    assert module.card.metrics["channel"]["history_total"] == 240
    assert module.card.metrics["channel"]["history_backfilled"] is True
    assert module.card.metrics["channel"]["history_full_backfilled"] is True

    first_page = module.query_channel_history(page=1, page_size=20)
    assert first_page["total_pages"] == 12
    assert first_page["items"][0]["message_id"] == 240
    assert first_page["items"][0]["code"] == "SSIS-240"
    assert first_page["items"][0]["mode"] == "backfill"

    last_page = module.query_channel_history(page=12, page_size=20)
    assert last_page["items"][-1]["message_id"] == 1
    assert last_page["items"][-1]["is_uncensored"] is True


def test_channel_history_migrates_legacy_state_and_backfills_missing_older_rows(tmp_path: Path) -> None:
    state_path = tmp_path / "runtime" / "data" / "magnet_import_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_history = [
        {
            "at": "2026-12-03 12:00:00",
            "message_id": 205,
            "code": "IPZZ-205",
            "title": "本地实时记录",
            "size": "6.40 GB",
            "is_uncensored": False,
            "status": "skipped",
            "mode": "live",
            "url": "https://t.me/example_channel/205",
            "detail": "与 #100 文件相同，已跳过",
        },
        {
            "at": "2026-12-03 11:00:00",
            "message_id": 204,
            "code": "SSIS-204",
            "title": "旧版回填记录",
            "size": "5.20 GB",
            "is_uncensored": True,
            "status": "imported",
            "mode": "backfill",
            "url": "https://t.me/example_channel/204",
            "detail": "已存在于 MagnetBoard（历史回填）",
        },
    ]
    state_path.write_text(
        json.dumps(
            {
                "processed": {},
                "imported": 0,
                "channel": {
                    "chat": CHANNEL,
                    "last_message_id": 205,
                    "imported": 200,
                    "history": legacy_history,
                    "history_backfilled": True,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for mid in (1, 100, 204, 205):
        writer.writerow({
            "id": str(mid),
            "source_site": "sample",
            "url": f"https://t.me/example_channel/{mid}",
            "code": f"CODE-{mid}",
            "title": f"momo 标题 {mid}",
            "size": "4.00 GB",
            "is_uncensored": "False",
            "created_at": "2026-12-01 00:00:00",
        })

    module = make_module(tmp_path, CsvImporter(), exporter=lambda *a, **k: out.getvalue())

    # 旧 state['channel']['history'] 已迁移进 SQLite 并从 JSON 清理
    saved_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert "history" not in saved_state["channel"]
    assert module.card.metrics["channel"]["history_total"] == 2
    assert module.card.metrics["channel"]["history_full_backfilled"] is False

    # 升级后首次自动同步应补回旧版 200 条上限之外的 #1 与 #100，且不覆盖已有 #205 本地 skipped 记录
    synced = asyncio.run(module.sync_channel_history(force=False))
    assert synced == {"status": "synced", "added": 2, "total": 4}
    assert module.card.metrics["channel"]["history_full_backfilled"] is True

    items = module.query_channel_history(page=1, page_size=20)["items"]
    assert [item["message_id"] for item in items] == [205, 204, 100, 1]
    assert items[0]["status"] == "skipped"
    assert items[0]["mode"] == "live"
    assert items[2]["code"] == "CODE-100"
    assert items[3]["code"] == "CODE-1"


def test_admin_channel_history_http_endpoint_pagination_and_validation(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request
    from telegram_bot.admin.server import AdminServer
    from telegram_bot.config import AdminConfig

    importer = CsvImporter()
    module = make_module(tmp_path, importer, channel_batch_size=50)
    module.set_history_reader(history_of([make_message(i) for i in range(1, 26)]))

    async def seed():
        await module.start()
        await module.wait_idle()
        await module.stop()

    asyncio.run(seed())

    fake_app = SimpleNamespace(
        config=SimpleNamespace(admin=AdminConfig(host="127.0.0.1", port=0)),
        project_root=tmp_path,
        query_magnet_channel_history=module.query_channel_history,
    )
    server = AdminServer(fake_app)
    server.start()
    try:
        assert server.httpd is not None
        port = server.httpd.server_address[1]
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/api/modules/magnet_import/channel-history?page=2&page_size=10&status=imported"
        ) as resp:
            assert resp.status == 200
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["page"] == 2
        assert payload["page_size"] == 10
        assert payload["total"] == 25
        assert payload["filtered_total"] == 25
        assert payload["total_pages"] == 3
        assert [item["message_id"] for item in payload["items"]] == list(range(15, 5, -1))

        try:
            urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/modules/magnet_import/channel-history?page=bad"
            )
            raise AssertionError("expected HTTP 400 for invalid page parameter")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        server.stop()


def test_config_parsing_for_auto_push_subscribed_actors() -> None:
    assert MagnetImportConfig().channel_auto_push_subscribed_actors is False
    assert magnet_import_config_from_dict({}).channel_auto_push_subscribed_actors is False
    assert magnet_import_config_from_dict({"channel_auto_push_subscribed_actors": True}).channel_auto_push_subscribed_actors is True


def test_live_and_catchup_auto_push_trigger_rules_and_history_filter(tmp_path: Path) -> None:
    calls: list[tuple[list[int], str, list[str]]] = []

    def fake_auto_pusher(base_url, username, password, rows, *, source_site, upgrade_badge_hints=()):
        calls.append(([int(r["id"]) for r in rows], source_site, list(upgrade_badge_hints)))
        out = {}
        for r in rows:
            mid = int(r["id"])
            if mid == 101:
                out[mid] = {
                    "status": "pushed",
                    "actor_names": ["井上もも"],
                    "reason": "已推 CD2 → BM订阅（升级替换有码版），已标记订阅已推",
                }
            elif mid == 102:
                out[mid] = {
                    "status": "skipped",
                    "actor_names": ["河北彩花"],
                    "reason": "Emby 已有同来源版本，跳过重复推送",
                }
            elif mid == 103:
                out[mid] = {
                    "status": "not_matched",
                    "actor_names": [],
                    "reason": "未命中已订阅女演员",
                }
            else:
                out[mid] = {
                    "status": "pushed",
                    "actor_names": ["桃乃木香奈"],
                    "reason": "已推 CD2 → BM订阅，已标记订阅已推",
                }
        return out

    # 1. 开关关闭时不触发自动推送
    importer_off = CsvImporter()
    mod_off = make_module(tmp_path / "off", importer_off, auto_pusher=fake_auto_pusher, channel_auto_push_subscribed_actors=False)

    async def run_off():
        await mod_off.handle_message(SimpleNamespace(message=make_message(101), chat_id=int(CHANNEL)))
        await mod_off.wait_idle()

    asyncio.run(run_off())
    assert calls == []
    assert mod_off.card.metrics["channel"]["pushed"] == 0

    # 2. 开关开启时：live 新增触发；跳过不触发；catchup (min_id > 0) 触发；full / rebuild / 首次 min_id=0 不触发
    importer_on = CsvImporter()
    mod = make_module(tmp_path / "on", importer_on, auto_pusher=fake_auto_pusher, channel_auto_push_subscribed_actors=True)

    async def run_live():
        for mid in (101, 102, 103):
            await mod.handle_message(SimpleNamespace(message=make_message(mid), chat_id=int(CHANNEL)))
        await mod.wait_idle()

    asyncio.run(run_live())
    assert len(calls) == 3
    assert mod.card.metrics["channel"]["pushed"] == 1
    assert mod.card.metrics["channel"]["history_counts"]["pushed"] == 1

    pushed_only = mod.query_channel_history(status="pushed")
    assert pushed_only["filtered_total"] == 1
    assert pushed_only["items"][0]["message_id"] == 101
    assert pushed_only["items"][0]["push_status"] == "pushed"
    assert pushed_only["items"][0]["push_actors"] == "井上もも"

    by_actor = mod.query_channel_history(query="河北彩花")
    assert by_actor["filtered_total"] == 1
    assert by_actor["items"][0]["message_id"] == 102
    assert by_actor["items"][0]["push_status"] == "skipped"

    unmatched = mod.query_channel_history(query="#103")
    assert unmatched["items"][0]["push_status"] == ""

    # catchup (已有 last_message_id=103 > 0) 触发自动推送
    calls.clear()
    mod.set_history_reader(history_of([make_message(104)]))

    async def run_catchup():
        await mod.start()
        await mod.wait_idle()
        await mod.stop()

    asyncio.run(run_catchup())
    assert [c[0] for c in calls] == [[104]]
    assert mod.card.metrics["channel"]["pushed"] == 2

    # 手动全量提取 full 与全量重建 rebuild 均不触发自动推送
    calls.clear()
    mod.set_history_reader(history_of([make_message(105)]))

    async def run_full_and_rebuild():
        await mod.start()
        await mod.wait_idle()
        calls.clear()
        assert mod.request_channel_scan(full=True, rebuild=False) is True
        await mod.wait_idle()
        assert mod.request_channel_scan(full=True, rebuild=True) is True
        await mod.wait_idle()
        await mod.stop()

    asyncio.run(run_full_and_rebuild())
    assert calls == []

    # 首次启动 min_id == 0（尚无历史游标）不触发自动推送，防止首次建库轰炸 CD2
    calls.clear()
    fresh = make_module(tmp_path / "fresh", CsvImporter(), auto_pusher=fake_auto_pusher, channel_auto_push_subscribed_actors=True)
    fresh.set_history_reader(history_of([make_message(1), make_message(2)]))

    async def run_fresh():
        await fresh.start()
        await fresh.wait_idle()
        await fresh.stop()

    asyncio.run(run_fresh())
    assert calls == []


def test_auto_push_failure_does_not_break_channel_import(tmp_path: Path) -> None:
    def broken_auto_pusher(*args, **kwargs):
        raise RuntimeError("momo temporary timeout")

    mod = make_module(
        tmp_path,
        CsvImporter(),
        auto_pusher=broken_auto_pusher,
        channel_auto_push_subscribed_actors=True,
    )

    async def run():
        await mod.handle_message(SimpleNamespace(message=make_message(201), chat_id=int(CHANNEL)))
        await mod.wait_idle()

    asyncio.run(run())
    assert mod.card.metrics["channel"]["imported"] == 1
    assert mod.card.metrics["channel"]["last_message_id"] == 201
    assert mod.card.metrics["channel"]["last"]["status"] == "imported"
    items = mod.query_channel_history()["items"]
    assert items[0]["status"] == "imported"
    assert items[0]["push_status"] == "failed"
    assert "momo temporary timeout" in items[0]["push_detail"]


def test_channel_history_sqlite_auto_migrates_legacy_schema(tmp_path: Path) -> None:
    import sqlite3
    from telegram_bot.persistence.magnet_channel_history import ChannelHistoryStore

    db_path = tmp_path / "legacy_channel_history.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE channel_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TEXT NOT NULL DEFAULT '',
            message_id INTEGER NOT NULL DEFAULT 0,
            code TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            size TEXT NOT NULL DEFAULT '',
            is_uncensored INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO channel_history (at, message_id, code, title, size, is_uncensored, status, mode, url, detail)
        VALUES ('2026-12-01 00:00:00', 88, 'MIDE-307', '旧记录', '5.00 GB', 1, 'imported', 'live', 'https://t.me/example/88', '新增 1');
        """
    )
    conn.commit()
    conn.close()

    store = ChannelHistoryStore(db_path)
    assert store.counts() == {"all": 1, "imported": 1, "skipped": 0, "failed": 0, "pushed": 0}
    updated = store.update_push_results(
        {88: {"push_status": "pushed", "push_actors": "井上もも", "push_detail": "已推 CD2 → BM订阅"}}
    )
    assert updated == 1
    assert store.counts()["pushed"] == 1
    assert store.pushed_message_ids([88, 89]) == {88}
    res = store.query(status="pushed")
    assert res["filtered_total"] == 1
    assert res["items"][0]["push_actors"] == "井上もも"


def test_auto_push_subscribed_actors_sync_protocol_and_filters(monkeypatch) -> None:
    import httpx
    from telegram_bot.shared.magnetboard_api import auto_push_subscribed_actors_sync

    pushed_requests: list[dict] = []
    marked_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        if path == "/api/auth/login":
            return httpx.Response(200, json={"success": True, "access_token": "tok"})
        if path == "/api/javdb/subscriptions":
            page = int(params.get("page", "1"))
            if page == 1:
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "page": 1,
                        "total_pages": 2,
                        "subscriptions": [
                            {"id": 422, "actor_id": "0R1n3", "actor_name": "井上もも", "enabled": True, "auto_push": True},
                            {"id": 423, "actor_id": "OFF1", "actor_name": "暂停女优", "enabled": True, "auto_push": False},
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "page": 2,
                    "total_pages": 2,
                    "subscriptions": [
                        {"id": 2, "actor_id": "EvkJ", "actor_name": "河北彩花", "enabled": True, "auto_push": True},
                    ],
                },
            )
        if path == "/api/javdb/subscription-config":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "config": {
                        "blacklist_code_keywords": ["RD", "IDBD"],
                        "blacklist_title_keywords": ["VR"],
                        "blacklist_tag_names": ["拳交"],
                        "blacklist_actor_names": ["黑名单演员"],
                    },
                },
            )
        if path == "/api/javdb/search/movies":
            kw = params.get("keyword", "").upper()
            catalog = {
                "MIRD-100": [{"id": "m100", "number": "MIRD-100", "title": "OVER THE TOP", "in_emby": True, "emby_badges": []}],
                "SONE-200": [{"id": "m200", "number": "SONE-200", "title": "已有破解版", "in_emby": True, "emby_badges": [{"label": "SampleCrack"}]}],
                "SONE-300": [{"id": "m300", "number": "SONE-300", "title": "已下载记录", "in_emby": False, "emby_badges": []}],
                "SONE-400": [{"id": "m400", "number": "SONE-400", "title": "含黑名单标签", "in_emby": False, "emby_badges": []}],
                "SONE-500": [{"id": "m500", "number": "SONE-500", "title": "未启用自动推送", "in_emby": False, "emby_badges": []}],
            }
            return httpx.Response(200, json={"success": True, "data": {"movies": catalog.get(kw, [])}})
        if path.startswith("/api/javdb/movies/"):
            mid = path.rsplit("/", 1)[-1]
            details = {
                "m100": {
                    "id": "m100",
                    "number": "MIRD-100",
                    "title": "OVER THE TOP",
                    "cover_url": "https://img/m100.jpg",
                    "actors": [{"id": "0R1n3", "name": "井上もも"}],
                    "tags": [{"id": "1", "name": "美少女"}],
                    "in_emby": True,
                    "emby_badges": [],
                },
                "m200": {
                    "id": "m200",
                    "number": "SONE-200",
                    "title": "已有破解版",
                    "actors": [{"id": "EvkJ", "name": "河北彩伽"}],
                    "tags": [],
                    "in_emby": True,
                    "emby_badges": [{"label": "SampleCrack"}],
                },
                "m300": {
                    "id": "m300",
                    "number": "SONE-300",
                    "title": "已下载记录",
                    "actors": [{"id": "0R1n3", "name": "井上もも"}],
                    "tags": [],
                    "in_emby": False,
                    "emby_badges": [],
                },
                "m400": {
                    "id": "m400",
                    "number": "SONE-400",
                    "title": "含黑名单标签",
                    "actors": [{"id": "0R1n3", "name": "井上もも"}],
                    "tags": [{"id": "9", "name": "拳交"}],
                    "in_emby": False,
                    "emby_badges": [],
                },
                "m500": {
                    "id": "m500",
                    "number": "SONE-500",
                    "title": "未启用自动推送",
                    "actors": [{"id": "OFF1", "name": "暂停女优"}],
                    "tags": [],
                    "in_emby": False,
                    "emby_badges": [],
                },
            }
            return httpx.Response(200, json={"success": True, "data": {"movie": details[mid]}})
        if path == "/api/magnets":
            q = params.get("q", "").upper()
            records = {
                "MIRD-100": [
                    {
                        "id": 9001,
                        "code": "MIRD-100",
                        "source_site": "sample",
                        "url": "https://t.me/example/1",
                        "magnet_hash": "aaa1",
                        "magnets": ["ed2k://|file|MIRD-100.mp4|1000|AAA1|/"],
                        "is_downloaded": False,
                        "in_emby": True,
                        "emby_badges": [],
                    }
                ],
                "SONE-200": [
                    {
                        "id": 9002,
                        "code": "SONE-200",
                        "source_site": "sample",
                        "url": "https://t.me/example/2",
                        "magnet_hash": "aaa2",
                        "magnets": ["ed2k://|file|SONE-200.mp4|1000|AAA2|/"],
                        "is_downloaded": False,
                        "in_emby": True,
                        "emby_badges": [{"label": "SampleCrack"}],
                    }
                ],
                "SONE-300": [
                    {
                        "id": 9003,
                        "code": "SONE-300",
                        "source_site": "sample",
                        "url": "https://t.me/example/3",
                        "magnet_hash": "aaa3",
                        "magnets": ["ed2k://|file|SONE-300.mp4|1000|AAA3|/"],
                        "is_downloaded": True,
                        "in_emby": False,
                        "emby_badges": [],
                    }
                ],
            }
            return httpx.Response(200, json={"success": True, "data": {"data": records.get(q, [])}})
        if path == "/api/downloader/push-magnet-to-clouddrive":
            body = json.loads(request.content.decode("utf-8"))
            pushed_requests.append(body)
            return httpx.Response(200, json={"success": True, "data": {"save_path": "/115open/更新媒体库/BM订阅/2026-12-05"}})
        if path == "/api/javdb/subscriptions/mark-pushed":
            body = json.loads(request.content.decode("utf-8"))
            marked_requests.append(body)
            return httpx.Response(200, json={"success": True})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)

    rows = [
        # MIRD-100：不被 RD 黑名单误伤，OVER 不被 VR 黑名单误伤；Emby 仅有有码版 -> 升级直推 CD2 + mark-pushed
        {"id": 1, "code": "MIRD-100", "title": "OVER THE TOP", "url": "https://t.me/example/1", "magnet_hash": "aaa1", "magnets": ["ed2k://|file|MIRD-100.mp4|1000|AAA1|/"], "forum_name": "SampleCrack"},
        # SONE-200：命中河北彩花（改名河北彩伽靠 actor_id 精准命中），但 Emby 已有 SampleCrack -> 跳过
        {"id": 2, "code": "SONE-200", "title": "已有破解版", "url": "https://t.me/example/2", "magnet_hash": "aaa2", "magnets": ["ed2k://|file|SONE-200.mp4|1000|AAA2|/"], "forum_name": "SampleCrack"},
        # SONE-300：本条资源在 momo 中已下载 -> 跳过
        {"id": 3, "code": "SONE-300", "title": "已下载记录", "url": "https://t.me/example/3", "magnet_hash": "aaa3", "magnets": ["ed2k://|file|SONE-300.mp4|1000|AAA3|/"], "forum_name": "SampleCrack"},
        # SONE-400：命中黑名单标签「拳交」-> 跳过
        {"id": 4, "code": "SONE-400", "title": "含黑名单标签", "url": "https://t.me/example/4", "magnet_hash": "aaa4", "magnets": ["ed2k://|file|SONE-400.mp4|1000|AAA4|/"], "forum_name": "SampleCrack"},
        # SONE-500：演员订阅关闭了 auto_push -> 未命中
        {"id": 5, "code": "SONE-500", "title": "未启用自动推送", "url": "https://t.me/example/5", "magnet_hash": "aaa5", "magnets": ["ed2k://|file|SONE-500.mp4|1000|AAA5|/"], "forum_name": "SampleCrack"},
        # RD-001：精确命中番号前缀黑名单 RD -> 跳过
        {"id": 6, "code": "RD-001", "title": "黑名单番号", "url": "https://t.me/example/6", "magnet_hash": "aaa6", "magnets": ["ed2k://|file|RD-001.mp4|1000|AAA6|/"], "forum_name": "SampleCrack"},
        # ABC-999：【VR】标题命中黑名单 VR -> 跳过
        {"id": 7, "code": "ABC-999", "title": "【VR】立体体验", "url": "https://t.me/example/7", "magnet_hash": "aaa7", "magnets": ["ed2k://|file|ABC-999.mp4|1000|AAA7|/"], "forum_name": "SampleCrack"},
    ]

    res = auto_push_subscribed_actors_sync(
        "http://127.0.0.1:8022",
        "admin",
        "secret",
        rows,
        source_site="sample",
        upgrade_badge_hints=("SampleCrack", "sample"),
        request_delay=0.0,
    )

    assert res[1]["status"] == "pushed"
    assert res[1]["actor_names"] == ["井上もも"]
    assert res[1]["mark_pushed_ok"] is True
    assert "升级替换有码版" in res[1]["reason"]

    assert len(pushed_requests) == 1
    assert pushed_requests[0]["magnet_id"] == 9001
    assert pushed_requests[0]["magnet_url"] == "ed2k://|file|MIRD-100.mp4|1000|AAA1|/"
    assert "custom_path" not in pushed_requests[0]
    assert "skip_notify" not in pushed_requests[0]

    assert len(marked_requests) == 1
    assert marked_requests[0]["movie_id"] == "m100"
    assert marked_requests[0]["movie_code"] == "MIRD-100"
    assert marked_requests[0]["subscription_id"] == 422

    assert res[2]["status"] == "skipped" and res[2]["actor_names"] == ["河北彩花"] and "SampleCrack" in res[2]["reason"]
    assert res[3]["status"] == "skipped" and "已下载" in res[3]["reason"]
    assert res[4]["status"] == "skipped" and "拳交" in res[4]["reason"]
    assert res[5]["status"] == "not_matched"
    assert res[6]["status"] == "skipped" and "RD" in res[6]["reason"]
    assert res[7]["status"] == "skipped" and "VR" in res[7]["reason"]


def test_extract_channel_history_parses_postgres_copy_boolean_flags() -> None:
    from telegram_bot.modules.magnet_channel import extract_channel_history_from_csv

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    cases = [
        (1, "t", True),
        (2, "f", False),
        (3, "T", True),
        (4, "1", True),
        (5, "True", True),
        (6, "False", False),
        (7, "", False),
    ]
    for mid, flag, _ in cases:
        writer.writerow(
            {
                "id": str(1000 + mid),
                "source_site": "sample",
                "url": f"https://t.me/example_channel/{mid}",
                "code": f"CODE-{mid}",
                "title": f"片名 {mid}",
                "size": "4.00 GB",
                "is_uncensored": flag,
                "created_at": "2026-12-18 09:00:00",
            }
        )

    items = extract_channel_history_from_csv(out.getvalue(), "sample", "https://t.me/example_channel")
    by_id = {item["message_id"]: item["is_uncensored"] for item in items}
    assert by_id == {mid: expected for mid, _, expected in cases}


def test_auto_push_handles_momo_v2_path_selection_uncertain_skipped_and_dict_detail(monkeypatch) -> None:
    import httpx
    from telegram_bot.shared.magnetboard_api import auto_push_subscribed_actors_sync

    marked_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = dict(request.url.params)
        if path == "/api/auth/login":
            return httpx.Response(200, json={"success": True})
        if path == "/api/javdb/subscriptions":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "page": 1,
                    "total_pages": 1,
                    "subscriptions": [{"id": 10, "actor_id": "A1", "actor_name": "测试女优", "enabled": True, "auto_push": True}],
                },
            )
        if path == "/api/javdb/subscription-config":
            return httpx.Response(200, json={"success": True, "config": {}})
        if path == "/api/javdb/search/movies":
            kw = params.get("keyword", "").upper()
            return httpx.Response(200, json={"success": True, "data": {"movies": [{"id": f"id-{kw}", "number": kw}]}})
        if path.startswith("/api/javdb/movies/"):
            mid = path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "movie": {
                            "id": mid,
                            "title": mid,
                            "actors": [{"id": "A1", "name": "测试女优"}],
                            "tags": [],
                            "in_emby": False,
                            "emby_badges": [],
                        }
                    },
                },
            )
        if path == "/api/magnets":
            q = params.get("q", "").upper()
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "data": [
                            {
                                "id": 500,
                                "code": q,
                                "source_site": "sample",
                                "url": f"https://t.me/example/{q}",
                                "magnets": [f"ed2k://|file|{q}.mp4|1000|AAAA|/"],
                                "is_downloaded": False,
                                "in_emby": False,
                                "emby_badges": [],
                            }
                        ]
                    },
                },
            )
        if path == "/api/downloader/push-magnet-to-clouddrive":
            body = json.loads(request.content.decode("utf-8"))
            title = body.get("title", "")
            if "CASE-409" in title:
                return httpx.Response(
                    409,
                    json={"detail": {"code": "PUSH_PATH_REQUIRED", "message": "未命中推送路径规则"}},
                )
            if "CASE-SEL" in title:
                return httpx.Response(
                    200,
                    json={"success": True, "status": "needs_path_selection", "needs_path_selection": True, "message": "请先选择目录"},
                )
            if "CASE-UNC" in title:
                return httpx.Response(
                    200,
                    json={"success": True, "uncertain": True, "message": "下载器回报超时"},
                )
            if "CASE-SKP" in title:
                return httpx.Response(
                    200,
                    json={"success": True, "skipped": True, "status": "skipped", "message": "已在下载队列"},
                )
            raise AssertionError(f"Unexpected title: {title}")
        if path == "/api/javdb/subscriptions/mark-pushed":
            marked_requests.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"success": True})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    rows = [
        {"id": 1, "code": "CASE-409", "title": "CASE-409", "url": "https://t.me/example/CASE-409", "magnets": ["ed2k://|file|CASE-409.mp4|1000|AAAA|/"]},
        {"id": 2, "code": "CASE-SEL", "title": "CASE-SEL", "url": "https://t.me/example/CASE-SEL", "magnets": ["ed2k://|file|CASE-SEL.mp4|1000|AAAA|/"]},
        {"id": 3, "code": "CASE-UNC", "title": "CASE-UNC", "url": "https://t.me/example/CASE-UNC", "magnets": ["ed2k://|file|CASE-UNC.mp4|1000|AAAA|/"]},
        {"id": 4, "code": "CASE-SKP", "title": "CASE-SKP", "url": "https://t.me/example/CASE-SKP", "magnets": ["ed2k://|file|CASE-SKP.mp4|1000|AAAA|/"]},
    ]
    res = auto_push_subscribed_actors_sync(
        "http://127.0.0.1:8022",
        "admin",
        "secret",
        rows,
        source_site="sample",
        request_delay=0.0,
    )
    assert marked_requests == []
    assert res[1]["status"] == "failed" and "未命中推送路径规则（PUSH_PATH_REQUIRED）" in res[1]["reason"]
    assert res[2]["status"] == "failed" and "需选择目录" in res[2]["reason"]
    assert res[3]["status"] == "failed" and "未确认" in res[3]["reason"]
    assert res[4]["status"] == "skipped" and "已在下载队列" in res[4]["reason"]
