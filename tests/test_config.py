from __future__ import annotations

from pathlib import Path

from telegram_bot.config import AppConfig


def test_config_file_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    AppConfig.ensure_file(path)

    config = AppConfig.load(path)
    config.telegram.monitored_groups = ["-1001", "-1002"]
    config.telegram.monitored_group_meta = {
        "-1001": {"title": "主群", "username": "main", "kind": "group"},
        "-1002": {"title": "抽奖频道", "username": "lottery", "kind": "channel"},
    }
    config.save(path)

    loaded = AppConfig.load(path)
    assert loaded.telegram.monitored_groups == ["-1001", "-1002"]
    assert loaded.telegram.monitored_group_meta["-1001"]["title"] == "主群"
    assert loaded.telegram.monitored_group_meta["-1002"]["kind"] == "channel"


def test_ai_provider_type_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = AppConfig()
    config.ai.reply_provider.provider_type = "claude"
    config.ai.image_provider.provider_type = "openai-compatible"
    config.save(path)

    loaded = AppConfig.load(path)

    assert loaded.ai.reply_provider.provider_type == "claude"
    assert loaded.ai.image_provider.provider_type == "openai-compatible"


def test_send_red_packet_minimums_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = AppConfig()
    config.send_red_packet.min_packet_amount = 2
    config.send_red_packet.strict_min_packet_amount = 101
    config.send_red_packet.strict_min_packet_group_ids = ["-1000000000001"]
    config.save(path)

    loaded = AppConfig.load(path)

    assert loaded.send_red_packet.min_packet_amount == 2
    assert loaded.send_red_packet.strict_min_packet_amount == 101
    assert loaded.send_red_packet.strict_min_packet_group_ids == ["-1000000000001"]


def test_chat_games_config_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = AppConfig()
    config.modules.chat_games = True
    config.chat_games.lucky_word.words = ["咖啡"]
    config.chat_games.emoji_riddle.reward_text = "+250"
    config.chat_games.garbled_decode.command_prefixes = ["/decode"]
    config.save(path)

    loaded = AppConfig.load(path)

    assert loaded.modules.chat_games is True
    assert loaded.chat_games.lucky_word.words == ["咖啡"]
    assert loaded.chat_games.emoji_riddle.reward_text == "+250"
    assert loaded.chat_games.garbled_decode.command_prefixes == ["/decode"]


def test_user_profile_config_roundtrip_and_clamps(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = AppConfig.from_dict(
        {
            "modules": {"user_profile": True},
            "user_profile": {
                "command_prefixes": ["/who"],
                "default_sample_size": 999,
                "min_sample_size": 5,
                "max_sample_size": 120,
                "min_required_samples": 4,
                "timeout_seconds": 900,
                "max_tokens": 99999,
                "style_prompt": "温和但有梳理感",
            },
        }
    )
    config.save(path)

    loaded = AppConfig.load(path)

    assert loaded.modules.user_profile is True
    assert loaded.user_profile.command_prefixes == ["/who"]
    assert loaded.user_profile.default_sample_size == 120
    assert loaded.user_profile.max_sample_size == 120
    assert loaded.user_profile.min_required_samples == 4
    assert loaded.user_profile.timeout_seconds == 600
    assert loaded.user_profile.max_tokens == 12000
    assert loaded.user_profile.style_prompt == "温和但有梳理感"


def test_user_profile_sample_limit_supports_two_thousand() -> None:
    config = AppConfig.from_dict(
        {
            "user_profile": {
                "default_sample_size": 9999,
                "max_sample_size": 9999,
            }
        }
    )

    assert config.user_profile.default_sample_size == 2000
    assert config.user_profile.max_sample_size == 2000


def test_chat_history_config_roundtrip_and_clamps(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = AppConfig.from_dict(
        {
            "chat_history": {
                "enabled": True,
                "database_path": "runtime/custom/chat.sqlite3",
                "max_text_length": 999999,
                "backfill_enabled": True,
                "backfill_batch_size": 999999,
            }
        }
    )
    config.save(path)

    loaded = AppConfig.load(path)

    assert loaded.chat_history.enabled is True
    assert loaded.chat_history.database_path == "runtime/custom/chat.sqlite3"
    assert loaded.chat_history.max_text_length == 65536
    assert loaded.chat_history.backfill_enabled is True
    assert loaded.chat_history.backfill_batch_size == 5000


def test_user_profile_defaults_include_fx_all_aliases() -> None:
    config = AppConfig()

    assert "/fx" in config.user_profile.command_prefixes
    assert ".fx" in config.user_profile.command_prefixes
    assert "毒舌" in config.user_profile.style_prompt
    assert "适度夸张" in config.user_profile.style_prompt


def test_runtime_version_ignores_stale_config_version_and_matches_changelog(tmp_path: Path) -> None:
    from telegram_bot import __version__
    from telegram_bot.app import TelegramBotApplication

    config = AppConfig.from_dict({"version": "0.0.1-stale"})
    assert AppConfig().version == __version__

    app = TelegramBotApplication(config, tmp_path / "config.json", project_root=tmp_path)
    try:
        assert app.status_snapshot()["project"]["version"] == __version__
        exported = app.export_modules_config(["user_profile"])
        assert exported["project"]["version"] == __version__
    finally:
        app.chat_history.close()

    changelog_path = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
    assert changelog_path.is_file()
    assert f"v{__version__}" in changelog_path.read_text(encoding="utf-8")


def test_proxy_config_roundtrip_masking_and_env_override(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    config = AppConfig.from_dict(
        {
            "proxy": {
                "enabled": True,
                "scheme": "socks5h",
                "host": "proxy.example.com",
                "port": 10808,
                "username": "alice",
                "password": "super-secret-password",
                "apply_to_telegram": True,
                "apply_to_http": True,
                "no_proxy": [".cn", "api.deepseek.com"],
            }
        }
    )
    config.save(path)

    loaded = AppConfig.load(path)
    assert loaded.proxy.enabled is True
    assert loaded.proxy.scheme == "socks5"
    assert loaded.proxy.rdns is True
    assert loaded.proxy.host == "proxy.example.com"
    assert loaded.proxy.port == 10808
    assert loaded.proxy.username == "alice"
    assert loaded.proxy.password == "super-secret-password"
    assert loaded.proxy.apply_to_http is True
    assert loaded.proxy.no_proxy == [".cn", "api.deepseek.com"]
    assert loaded.public_dict()["proxy"]["password"] != "super-secret-password"
    assert "***" in loaded.public_dict()["proxy"]["password"]

    monkeypatch.setenv("TGBOT_PROXY_URL", "http://bob:envpass@127.0.0.1:7891")
    monkeypatch.setenv("TGBOT_PROXY_APPLY_TO_HTTP", "false")
    monkeypatch.setenv("TGBOT_PROXY_NO_PROXY", "a.example.com, b.example.com")
    env_loaded = AppConfig.load(path)
    assert env_loaded.proxy.enabled is True
    assert env_loaded.proxy.scheme == "http"
    assert env_loaded.proxy.host == "127.0.0.1"
    assert env_loaded.proxy.port == 7891
    assert env_loaded.proxy.username == "bob"
    assert env_loaded.proxy.password == "envpass"
    assert env_loaded.proxy.apply_to_http is False
    assert env_loaded.proxy.no_proxy == ["a.example.com", "b.example.com"]
