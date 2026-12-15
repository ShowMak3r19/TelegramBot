from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot.config import AppConfig
from telegram_bot.modules import create_default_registry


def _module_view_map(app_js: str) -> dict[str, str]:
    match = re.search(r"const moduleViewMap = \{(?P<body>.*?)\};", app_js, re.S)
    assert match is not None, "moduleViewMap is missing from admin app.js"
    return dict(re.findall(r"([a-zA-Z0-9_]+):\s*\"([^\"]+)\"", match.group("body")))


def test_admin_sidebar_covers_registered_feature_modules() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")

    registered_module_ids = {card["id"] for card in create_default_registry(AppConfig()).cards()}
    module_views = _module_view_map(app_js)

    missing_view_mapping = sorted(registered_module_ids - set(module_views))
    assert missing_view_mapping == []

    missing_nav_items = [
        module_id
        for module_id in sorted(registered_module_ids)
        if f'data-view="{module_views[module_id]}"' not in index_html
    ]
    assert missing_nav_items == []

    missing_sections = [
        module_id
        for module_id in sorted(registered_module_ids)
        if f'id="{module_views[module_id]}"' not in index_html
    ]
    assert missing_sections == []


def test_user_profile_admin_view_has_navigation_config_and_privacy_copy() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")

    assert 'user_profile: "moduleUserProfile"' in app_js
    assert 'moduleUserProfile: "user_profile"' in app_js
    assert 'moduleUserProfile: ["群友画像"' in app_js
    assert 'data-view="moduleUserProfile"' in index_html
    assert 'id="moduleUserProfile"' in index_html
    assert 'data-icon="user_profile"' in index_html
    assert 'id="userProfileSettingsForm"' in index_html
    assert 'id="saveUserProfileConfig"' in index_html
    assert "fillUserProfileSettings" in app_js
    assert "/fx all" in index_html
    assert "/fx local" in index_html
    assert '["/profile", "/fx", ".fx", "画像", "用户画像"]' in app_js
    assert "collectUserProfileSettings" in app_js
    assert "saveUserProfileConfig" in app_js
    assert "不在本地建立持久用户档案" in index_html
    assert "不推断敏感属性" in index_html
    for field in (
        "command_prefixes",
        "default_sample_size",
        "min_sample_size",
        "max_sample_size",
        "min_required_samples",
        "timeout_seconds",
        "max_tokens",
        "style_prompt",
    ):
        assert f'name="{field}"' in index_html
    assert "命令会原地改为“分析中”" in index_html


def test_ai_provider_forms_offer_chat_completions_channel() -> None:
    index_html = (ROOT / "telegram_bot" / "admin" / "static" / "index.html").read_text(encoding="utf-8")

    assert index_html.count('value="openai-compatible-chat"') == 2
    assert index_html.count("OpenAI-Compatible（Chat Completions）") == 2
    assert index_html.count('value="xai-imagine"') == 1
    assert index_html.count("xAI-Compatible（Imagine Images）") == 1

    app_js = (ROOT / "telegram_bot" / "admin" / "static" / "app.js").read_text(encoding="utf-8")
    assert "normalizeProviderType(providerName, provider.provider_type)" in app_js
    assert '["xai", "xai-compatible", "xai-imagine", "grok-imagine"]' in app_js


def test_send_red_packet_admin_view_uses_existing_multiline_helper() -> None:
    app_js = (ROOT / "telegram_bot" / "admin" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'setFormLines(form, "strict_min_packet_group_ids"' in app_js
    assert "setLinesValue(" not in app_js


def test_red_packet_admin_pre_click_controls_preserve_message_lines() -> None:
    app_js = (ROOT / "telegram_bot" / "admin" / "static" / "app.js").read_text(encoding="utf-8")
    detail_start = app_js.index("function showRedPacketDetail")
    detail_end = app_js.index("function newRedPacketTemplate", detail_start)
    detail_source = app_js[detail_start:detail_end]

    delay_position = detail_source.index('id="redPacketSendDelayMs"')
    messages_position = detail_source.index('id="redPacketPreClickMessages"')
    assert delay_position < messages_position
    assert 'const messageInput = document.getElementById("redPacketPreClickMessages")' in detail_source
    assert re.search(r"preClickMessages\s*=\s*splitRows\(\s*messageInput\.value\s*\)", detail_source)
    assert 'splitLines(document.getElementById("redPacketPreClickMessages").value)' not in detail_source
    assert "pre_click_messages: preClickMessages" in detail_source

    assert "send_message_before_click: false" in app_js
    assert "delay_before_click: true" in app_js
    assert "首次抢后自动发言" in app_js
    assert "发言后延迟再抢" in app_js
    assert "自动发言候选" in detail_source
    assert (
        "按钮模板首次点击不等待；开启“首次抢后自动发言”后：立即点击 → 随机发言 → 可选延迟 → 再次点击。"
        "未开启时延迟不生效。"
    ) in detail_source
    assert (
        "每行一条，首次点击后随机发送；开启延迟时，等待后再次点击。"
        "消息中的逗号会原样保留。"
    ) in detail_source

    for field in ("send_message_before_click", "delay_before_click"):
        assert f'data-field="{field}"' in app_js
        assert f'{field}: card.querySelector(\'[data-field="{field}"]\').checked' in app_js


def test_admin_topbar_branding_version_and_service_icon() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")

    assert "<strong>Telebot</strong>" in index_html
    assert 'id="sidebarVersion"' not in index_html
    assert 'id="navModulesBadge"' not in index_html
    assert 'id="openAppearanceBtn"' not in index_html
    assert 'id="topbarVersion"' in index_html
    assert 'id="serviceMenuToggle"' in index_html
    assert 'data-icon="power"' in index_html
    assert "power:" in app_js
    assert 'document.getElementById("topbarVersion")' in app_js


def test_admin_module_transfer_controls_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")

    for dom_id in (
        "openModuleExportBtn",
        "openModuleImportBtn",
        "moduleExportDialog",
        "moduleImportDialog",
        "moduleImportApplyEnabled",
        "confirmModuleExportBtn",
        "confirmModuleImportBtn",
    ):
        assert f'id="{dom_id}"' in index_html
    assert '"/api/modules/export"' in app_js
    assert '"/api/modules/import"' in app_js
    assert "initModuleTransfer" in app_js
    assert "moduleIconKey(item.id)" in app_js
    assert "moduleIcon(" not in app_js


def test_admin_badge_icons_cover_modules_and_menus() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")

    match = re.search(r"const BADGE_ICONS = \{(?P<body>.*?)\n\};", app_js, re.S)
    assert match is not None, "BADGE_ICONS is missing from admin app.js"
    badge_keys = set(re.findall(r"^\s*([a-zA-Z0-9_]+):", match.group("body"), re.M))

    registered_module_ids = {card["id"] for card in create_default_registry(AppConfig()).cards()}
    menu_icons = {
        "dashboard",
        "modules",
        "arrange",
        "settings",
        "aiServices",
        "aiUsage",
        "logs",
        "palette",
        "command",
        "spark",
    }
    required_keys = registered_module_ids | menu_icons
    missing_keys = sorted(required_keys - badge_keys)
    assert missing_keys == [], f"Missing badge icon definitions: {missing_keys}"


def test_group_moderation_admin_view_and_audit_dialog_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    ui_studio_js = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    assert 'group_moderation: "moduleGroupModeration"' in app_js
    assert 'moduleGroupModeration: "group_moderation"' in app_js
    assert 'data-view="moduleGroupModeration"' in index_html
    assert 'id="moduleGroupModeration"' in index_html
    assert 'id="groupModerationSettingsForm"' in index_html
    assert 'id="groupModerationAuditDialog"' in index_html
    assert "`/api/modules/group_moderation/actions?" in app_js
    assert '"/api/modules/group_moderation/samples/export?format=jsonl"' in app_js
    assert '"/api/modules/group_moderation/unkick"' in app_js
    assert 'id: "moduleGroupModeration"' in ui_studio_js
    assert "ui-badge-svg" in app_js


def test_admin_mobile_drawer_stacking_above_backdrop() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")

    # .app-frame 不应设置固定 z-index，避免创建低层级层叠上下文把移动侧栏压在全局遮罩下方
    app_frame_match = re.search(r"\.app-frame\s*\{(?P<body>[^}]*)\}", styles_css, re.S)
    assert app_frame_match is not None
    assert "z-index" not in app_frame_match.group("body")

    backdrop_match = re.search(r"\.sidebar-backdrop\s*\{(?P<body>[^}]*)\}", styles_css, re.S)
    assert backdrop_match is not None
    backdrop_z = re.search(r"z-index\s*:\s*(\d+)", backdrop_match.group("body"))
    assert backdrop_z is not None

    mobile_block_match = re.search(
        r"@media\s*\(max-width:\s*960px\)\s*\{(?P<body>.*?)\n\}\s*\n\s*@media\s*\(max-width:\s*640px\)",
        styles_css,
        re.S,
    )
    assert mobile_block_match is not None
    mobile_sidebar_match = re.search(r"\.sidebar\s*\{(?P<body>[^}]*)\}", mobile_block_match.group("body"), re.S)
    assert mobile_sidebar_match is not None
    sidebar_z = re.search(r"z-index\s*:\s*(\d+)", mobile_sidebar_match.group("body"))
    assert sidebar_z is not None
    assert int(sidebar_z.group(1)) > int(backdrop_z.group(1))
    assert "body.mobile-nav-open" in mobile_block_match.group("body")
    assert "setMobileNavOpen" in app_js


def test_nono_avatar_sync_admin_view_and_controls_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    assert 'nono_avatar_sync: "moduleNonoAvatarSync"' in app_js
    assert 'moduleNonoAvatarSync: "nono_avatar_sync"' in app_js
    assert 'data-view="moduleNonoAvatarSync"' in index_html
    assert 'id="moduleNonoAvatarSync"' in index_html
    assert 'id="nonoAvatarSyncSettingsForm"' in index_html
    assert 'id="nonoAvatarDryRun"' in index_html
    assert 'id="nonoAvatarIncrementalScan"' in index_html
    assert 'id="nonoAvatarForceScan"' in index_html
    assert 'id="saveNonoAvatarSyncConfig"' in index_html
    assert '"/api/modules/nono_avatar_sync/scan"' in app_js
    assert 'id: "moduleNonoAvatarSync"' in ui_studio


def test_admin_mobile_config_modal_preserves_flex_scroll_for_tab_panes() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    # 自带 .tab-pane 的配置卡片（如磁力导入、聊天小游戏）打开为弹窗时，绝不能被 display:block 覆盖 display:flex
    assert ".tab-pane.has-open-modal:not(.is-modal-open)" in styles_css
    assert re.search(r"\.tab-pane\.has-open-modal\s*\{", styles_css) is None
    assert 'cardEl.parentElement?.closest(".tab-pane")' in ui_studio
    assert 'cardEl.closest(".tab-pane")' not in ui_studio

    for selector in (".modal-card-body", ".glass-dialog-body"):
        match = re.search(re.escape(selector) + r"\s*\{(?P<body>[^}]*)\}", styles_css, re.S)
        assert match is not None, f"{selector} rule missing"
        body = match.group("body")
        assert "overflow-y: auto" in body
        assert "min-height: 0" in body
        assert "overscroll-behavior: contain" in body
        assert "-webkit-overflow-scrolling: touch" in body

    assert "html.modal-kb-open" in styles_css
    assert "visualViewport" in ui_studio


def test_magnet_import_history_button_and_modal_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")

    for dom_id in (
        "magnetImportHistoryBtn",
        "magnetImportHistoryDialog",
        "magnetImportHistoryFilter",
        "magnetImportHistorySearch",
        "magnetImportHistoryRefresh",
        "magnetImportHistoryMeta",
        "magnetImportHistoryList",
    ):
        assert f'id="{dom_id}"' in index_html

    assert 'data-proxy-click="magnetImportHistoryBtn"' in ui_studio
    assert '"magnetImportHistoryDialog"' in ui_studio
    assert "openMagnetImportHistoryDialog" in app_js
    assert "closeMagnetImportHistoryDialog" in app_js
    assert "renderMagnetImportHistoryList" in app_js
    assert '"/api/modules/magnet_import"' in app_js
    assert ".magnet-history-dialog" in styles_css
    assert ".magnet-history-list" in styles_css


def test_topbar_version_changelog_dialog_and_docker_copy_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert '<button id="topbarVersion"' in index_html
    for dom_id in (
        "changelogDialog",
        "changelogCurrentBadge",
        "changelogVersionSelect",
        "changelogSearchInput",
        "changelogRefreshBtn",
        "changelogMeta",
        "changelogList",
    ):
        assert f'id="{dom_id}"' in index_html

    assert '"changelogDialog"' in ui_studio
    assert '"/api/changelog"' in app_js
    assert "openChangelogDialog" in app_js
    assert "closeChangelogDialog" in app_js
    assert "renderChangelogDialog" in app_js
    assert ".changelog-dialog" in styles_css
    assert ".changelog-release.is-current" in styles_css
    assert "COPY CHANGELOG.md /app/CHANGELOG.md" in dockerfile


def test_dashboard_omits_host_monitor_panels() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    # 保留首页核心业务板块
    for dom_id in ("dashboardQuickEntries", "kpiTgValue", "kpiMsgValue", "dashboardQuickModules"):
        assert f'id="{dom_id}"' in index_html

    # 已移除的五个主机/系统监控板块不应再出现在首页与前端脚本中
    for removed_id in ("resourceChart", "speedChart", "deviceInfo", "hardwareInfo", "statsInfo"):
        assert f'id="{removed_id}"' not in index_html
        assert removed_id not in app_js
    for removed_title in ("资源使用趋势", "实时网络速率", "设备信息", "硬件与存储", "实时运行统计"):
        assert removed_title not in index_html
    for removed_fn in ("renderDevice", "renderHardware", "renderStats", "drawCharts", "ingestMetricHistory"):
        assert removed_fn not in app_js
    assert "drawCharts" not in ui_studio


def test_settings_hub_exposes_telegram_qr_login_and_proxy_controls() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    for dom_id in (
        "settingsTelegramAccountCard",
        "settingsProxyCard",
        "settingsTgAccountBadge",
        "settingsProxyBadge",
        "tgAccountForm",
        "tgQrStartBtn",
        "tgQrImage",
        "tgQr2faInput",
        "tgQr2faSubmitBtn",
        "tgReconnectBtn",
        "tgLogoutBtn",
        "saveTelegramAccountBtn",
        "proxyQuickUrl",
        "parseProxyUrlBtn",
        "proxySettingsForm",
        "testProxyBtn",
        "saveProxyConfigBtn",
    ):
        assert f'id="{dom_id}"' in index_html

    for endpoint in (
        "/api/telegram/qr/start",
        "/api/telegram/qr/status",
        "/api/telegram/qr/password",
        "/api/telegram/qr/cancel",
        "/api/telegram/logout",
        "/api/telegram/reconnect",
        "/api/proxy/test",
    ):
        assert f'"{endpoint}"' in app_js

    assert "telegram:" in app_js
    assert "proxy:" in app_js
    assert "openSettingsSection" in ui_studio
    assert "getActiveModalSaveBtnId" in ui_studio


def test_topbar_notification_center_and_mobile_priority_controls() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    for dom_id in (
        "topbarNotifyBtn",
        "topbarNotifyBadge",
        "notifyBackdrop",
        "notifyPanel",
        "notifySummaryBadge",
        "notifyMarkAllReadBtn",
        "notifyClearAllBtn",
        "notifyFilterBar",
        "notifyList",
        "notifyOpenLogsBtn",
    ):
        assert f'id="{dom_id}"' in index_html

    # 通知栏头部为纯图标「一键已读」「一键清空」，无多余关闭按钮
    assert 'id="notifyCloseBtn"' not in index_html
    assert 'data-icon="checkAll"' in index_html
    assert 'title="一键已读"' in index_html
    assert 'title="一键清空"' in index_html

    # 通知按钮位于顶栏右侧动作区首位，并优先于日志与日夜切换按钮
    assert index_html.index('id="topbarNotifyBtn"') < index_html.index('id="topbarLogsBtn"')
    assert index_html.index('id="topbarNotifyBtn"') < index_html.index('id="themeToggle"')

    for endpoint in (
        "/api/notifications",
        "/api/notifications/read",
        "/api/notifications/dismiss",
        "/api/notifications/clear",
    ):
        assert f'"{endpoint}"' in app_js

    assert "bell:" in app_js
    assert "checkAll:" in app_js
    assert "navigateToNotificationTarget" in app_js
    assert ".notify-item.is-clickable[data-notify-id]" in app_js
    assert "applyNotificationsData" in app_js
    assert "closeNotifyPanel" in app_js
    assert '"notifyPanel"' in ui_studio

    # 手机端（<=640px）优先保留通知图标并隐藏日间/夜间切换按钮，通知面板适配为底部抽屉
    mobile_640_blocks = [
        m.group("body")
        for m in re.finditer(r"@media\s*\(max-width:\s*640px\)\s*\{(?P<body>.*?)\n\}", styles_css, re.S)
    ]
    assert mobile_640_blocks
    assert any(re.search(r"#themeToggle\s*\{\s*display:\s*none;\s*\}", body) for body in mobile_640_blocks)
    assert any(".notify-panel" in body and ".notify-backdrop" in body for body in mobile_640_blocks)
    assert ".topbar-notify-btn" in styles_css
    assert ".notify-badge" in styles_css
    assert "is-dot-only" not in app_js
    assert "is-dot-only" not in styles_css
    assert ".notify-panel" in styles_css
    assert ".notify-sheet-handle" in styles_css


def test_magnet_channel_history_button_modal_and_momo_link_present() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio = (admin_static / "ui_studio.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")

    for dom_id in (
        "magnetChannelHistoryBtn",
        "magnetChannelHistoryDialog",
        "magnetChannelHistoryFilter",
        "magnetChannelHistorySearch",
        "magnetChannelHistorySync",
        "magnetChannelHistoryRefresh",
        "magnetChannelHistoryMeta",
        "magnetChannelHistoryList",
        "magnetChannelHistoryPagination",
    ):
        assert f'id="{dom_id}"' in index_html

    assert 'name="web_base_url"' in index_html
    assert "最近 200 条频道监控记录" not in index_html
    assert "最近 200 条频道监控记录" not in app_js
    assert 'data-proxy-click="magnetChannelHistoryBtn"' in ui_studio
    assert '"magnetChannelHistoryDialog"' in ui_studio
    assert "openMagnetChannelHistoryDialog" in app_js
    assert "closeMagnetChannelHistoryDialog" in app_js
    assert "renderMagnetChannelHistoryList" in app_js
    assert "renderMagnetChannelHistoryPagination" in app_js
    assert "fetchMagnetChannelHistoryPage" in app_js
    assert "buildChannelHistoryPageTokens" in app_js
    assert "buildMomoMovieSearchUrl" in app_js
    assert "normalizeSafeHttpUrl" in app_js
    assert "/data?search=" in app_js
    assert "/api/modules/magnet_import/channel-history?" in app_js
    assert '"/api/modules/magnet_import/channel-history/sync"' in app_js
    assert ".magnet-channel-code" in styles_css
    assert ".magnet-channel-link" in styles_css
    assert ".magnet-history-pager" in styles_css
    assert ".magnet-pager-btn" in styles_css


def test_topbar_version_update_badge_and_changelog_banner_controls() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    styles_css = (admin_static / "styles.css").read_text(encoding="utf-8")

    for dom_id in (
        "topbarVersion",
        "topbarVersionText",
        "topbarVersionBadge",
        "changelogUpdateHeaderBadge",
        "changelogUpdateBanner",
        "changelogRefreshBtn",
        "changelogRefreshLabel",
    ):
        assert f'id="{dom_id}"' in index_html

    assert '"/api/update/check"' in app_js
    assert "applyImageUpdateStatus" in app_js
    assert "renderTopbarVersionUpdateIndicator" in app_js
    assert "renderChangelogUpdateBanner" in app_js
    assert "triggerImageUpdateCheck" in app_js
    assert "copyTextWithFeedback" in app_js

    assert ".version-update-badge" in styles_css
    assert ".topbar-version-pill.has-update" in styles_css
    assert ".changelog-update-banner" in styles_css
    assert ".changelog-release.is-update" in styles_css
    assert ".changelog-badge.update" in styles_css


def test_chat_history_query_admin_view_and_bindings() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio_js = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    assert 'chat_history_query: "moduleChatHistoryQuery"' in app_js
    assert 'moduleChatHistoryQuery: "chat_history_query"' in app_js
    assert 'data-view="moduleChatHistoryQuery"' in index_html
    assert 'id="moduleChatHistoryQuery"' in index_html
    assert 'id="chatHistoryQuerySettingsForm"' in index_html
    assert 'id="saveChatHistoryQueryConfig"' in index_html
    assert "fillChatHistoryQuerySettings" in app_js
    assert "collectChatHistoryQuerySettings" in app_js
    assert "saveChatHistoryQueryConfig" in app_js
    assert 'id: "moduleChatHistoryQuery"' in ui_studio_js
    assert 'if (viewId === "moduleChatHistoryQuery")' in ui_studio_js
    for field in (
        "stat_command_prefixes",
        "recall_command_prefixes",
        "delete_command",
        "recall_delivery",
        "recall_default_limit",
        "recall_max_limit",
        "recall_retention_days",
        "recall_max_records",
        "recall_ignore_self",
        "capture_media_placeholders",
    ):
        assert f'name="{field}"' in index_html


def test_chat_summary_admin_view_and_bindings() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio_js = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    assert 'chat_summary: "moduleChatSummary"' in app_js
    assert 'moduleChatSummary: "chat_summary"' in app_js
    assert 'moduleChatSummary: ["群聊分析"' in app_js
    assert 'data-view="moduleChatSummary"' in index_html
    assert 'id="moduleChatSummary"' in index_html
    assert 'data-icon="chat_summary"' in index_html
    assert 'id="chatSummarySettingsForm"' in index_html
    assert 'id="saveChatSummaryConfig"' in index_html
    assert "fillChatSummarySettings" in app_js
    assert "collectChatSummarySettings" in app_js
    assert "saveChatSummaryConfig" in app_js
    assert 'id: "moduleChatSummary"' in ui_studio_js
    assert 'if (viewId === "moduleChatSummary")' in ui_studio_js
    for field in (
        "command_prefixes",
        "default_limit",
        "min_limit",
        "max_limit",
        "min_required_messages",
        "delete_command",
        "model",
        "timeout_seconds",
        "max_tokens",
        "system_prompt",
    ):
        assert f'name="{field}"' in index_html


def test_deep_report_admin_view_and_bindings() -> None:
    admin_static = ROOT / "telegram_bot" / "admin" / "static"
    index_html = (admin_static / "index.html").read_text(encoding="utf-8")
    app_js = (admin_static / "app.js").read_text(encoding="utf-8")
    ui_studio_js = (admin_static / "ui_studio.js").read_text(encoding="utf-8")

    assert 'deep_report: "moduleDeepReport"' in app_js
    assert 'moduleDeepReport: "deep_report"' in app_js
    assert 'moduleDeepReport: ["深度报告"' in app_js
    assert 'data-view="moduleDeepReport"' in index_html
    assert 'id="moduleDeepReport"' in index_html
    assert 'data-icon="deep_report"' in index_html
    assert 'id="deepReportSettingsForm"' in index_html
    assert 'id="deepReportGenerateForm"' in index_html
    assert 'id="saveDeepReportConfig"' in index_html
    assert "fillDeepReportSettings" in app_js
    assert "collectDeepReportSettings" in app_js
    assert "saveDeepReportConfig" in app_js
    assert 'id: "moduleDeepReport"' in ui_studio_js
    assert 'if (viewId === "moduleDeepReport")' in ui_studio_js
    for field in (
        "command_prefixes",
        "default_days",
        "default_limit",
        "max_limit",
        "min_required_messages",
        "default_delivery",
        "max_saved_reports",
        "delete_command",
        "model",
        "timeout_seconds",
        "max_tokens",
        "admin_base_url",
    ):
        assert f'name="{field}"' in index_html







def test_admin_sections_are_balanced_and_panels_belong_to_views() -> None:
    from html.parser import HTMLParser

    class SectionParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []

        def handle_starttag(self, tag, attrs):
            if tag != "section":
                return
            values = dict(attrs)
            classes = values.get("class", "").split()
            if "panel" in classes:
                assert any("view" in parent for parent in self.stack)
            self.stack.append(classes)

        def handle_endtag(self, tag):
            if tag == "section":
                assert self.stack, "Unexpected closing section"
                self.stack.pop()

    parser = SectionParser()
    parser.feed((ROOT / "telegram_bot/admin/static/index.html").read_text(encoding="utf-8"))
    assert not parser.stack
