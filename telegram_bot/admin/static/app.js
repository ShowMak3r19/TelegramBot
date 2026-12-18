const GROUP_NAME_CACHE_KEY = "telegrambot.settings.groupNameCache.v1";
const THEME_STORAGE_KEY = "telegrambot.admin.theme.v1";
const DENSITY_STORAGE_KEY = "telegrambot.admin.density.v1";
const SIDEBAR_STORAGE_KEY = "telegrambot.admin.sidebar.v1";

const state = {
  status: null,
  settings: null,
  groups: [],
  checkinTargets: [],
  modules: [],
  lastUsageData: null,
  logAutoRefresh: true,
  logAutoScroll: true,
  logWordWrap: true,
  logSourceTab: "live",
  logClearedCursor: "",
  logFilesList: [],
  logRefreshIntervalSeconds: 1,
  logsViewingFile: false,
  recentLogRecords: [],
  logFileContent: "",
  logLevelFilter: "ALL",
  logSearchQuery: "",
  activeLogFile: "",
  moduleCategoryFilter: "all",
  moduleStatusFilter: "all",
  moduleSearchQuery: "",
  groupSearchQuery: "",
  dirtyViews: new Set(),
  currentView: "dashboard",
  imageSettingsBaseline: null,
  aiModelPickers: {
    reply_provider: { models: [], loading: false, open: false, query: "", error: "", fetched: false, reqSeq: 0 },
    image_provider: { models: [], loading: false, open: false, query: "", error: "", fetched: false, reqSeq: 0 },
  },
  groupNameCache: loadGroupNameCache(),
  notifications: {
    total_count: 0,
    unread_count: 0,
    unread_error_count: 0,
    unread_warning_count: 0,
    error_count: 0,
    warning_count: 0,
    live_count: 0,
    runtime_count: 0,
    items: [],
  },
  notifyFilter: "all",
  notifyOpen: false,
  imageUpdate: null,
};

const LOG_REFRESH_INTERVAL_KEY = "telegrambot.logs.refreshIntervalSeconds.v1";
const DEFAULT_LOG_REFRESH_INTERVAL_SECONDS = 1;
const MIN_LOG_REFRESH_INTERVAL_SECONDS = 0.1;

// 24 core menu & feature module icons: minimal 2-3 shape flat-duotone geometric SVG badges
const BADGE_ICONS = {
  dashboard:
    '<rect class="ico-solid" x="3.5" y="3.5" width="7.5" height="9.5" rx="2.2"/><rect class="ico-soft" x="13" y="3.5" width="7.5" height="5.5" rx="2.2"/><rect class="ico-soft" x="3.5" y="15" width="7.5" height="5.5" rx="2.2"/><rect class="ico-solid" x="13" y="11" width="7.5" height="9.5" rx="2.2"/>',
  modules:
    '<rect class="ico-soft" x="3.5" y="3.5" width="7.4" height="7.4" rx="2.1"/><rect class="ico-soft" x="3.5" y="13.1" width="7.4" height="7.4" rx="2.1"/><rect class="ico-soft" x="13.1" y="13.1" width="7.4" height="7.4" rx="2.1"/><rect class="ico-solid" x="13.1" y="3.5" width="7.4" height="7.4" rx="2.1" transform="rotate(11 16.8 7.2)"/>',
  arrange:
    '<rect class="ico-soft" x="4" y="4.6" width="13.2" height="3.8" rx="1.9"/><rect class="ico-solid" x="6.8" y="10.1" width="13.2" height="3.8" rx="1.9"/><rect class="ico-soft" x="4" y="15.6" width="13.2" height="3.8" rx="1.9"/>',
  settings:
    '<path class="ico-soft" d="M10.4 3.4h3.2l.65 2.05c.58.18 1.12.46 1.62.82l1.95-.82 2.26 2.26-.82 1.95c.36.5.64 1.04.82 1.62l2.05.65v3.2l-2.05.65c-.18.58-.46 1.12-.82 1.62l.82 1.95-2.26 2.26-1.95-.82c-.5.36-1.04.64-1.62.82l-.65 2.05h-3.2l-.65-2.05c-.58-.18-1.12-.46-1.62-.82l-1.95.82-2.26-2.26.82-1.95c-.36-.5-.64-1.04-.82-1.62l-2.05-.65v-3.2l2.05-.65c.18-.58.46-1.12.82-1.62l-.82-1.95 2.26-2.26 1.95.82c.5-.36 1.04-.64 1.62-.82z" transform="translate(12 12) scale(0.86) translate(-12 -12)"/><circle class="ico-solid" cx="12" cy="12" r="3.4"/>',
  aiServices:
    '<path class="ico-solid" d="M10.5 3.6c.42 4.1 2.38 6.08 6.5 6.5-4.12.42-6.08 2.4-6.5 6.5-.42-4.1-2.38-6.08-6.5-6.5 4.12-.42 6.08-2.4 6.5-6.5z"/><path class="ico-soft" d="M17.8 13.6c.25 2.05 1.15 2.95 3.2 3.2-2.05.25-2.95 1.15-3.2 3.2-.25-2.05-1.15-2.95-3.2-3.2 2.05-.25 2.95-1.15 3.2-3.2z"/>',
  aiUsage:
    '<rect class="ico-soft" x="4" y="13" width="4.2" height="7" rx="2"/><rect class="ico-soft" x="9.9" y="9" width="4.2" height="11" rx="2"/><rect class="ico-solid" x="15.8" y="4.5" width="4.2" height="15.5" rx="2"/>',
  logs:
    '<rect class="ico-soft" x="3.5" y="4.5" width="17" height="15" rx="3.4"/><path class="ico-line" d="M8 9.6l3 2.4-3 2.4"/><path class="ico-line" d="M13 14.5h3.5"/>',
  palette:
    '<path class="ico-soft" d="M12 3.6a8.4 8.4 0 1 0 0 16.8h1.35a2 2 0 0 0 1.45-3.45 1.85 1.85 0 0 1 1.35-3.1h1.55a2.5 2.5 0 0 0 2.7-2.5A8.4 8.4 0 0 0 12 3.6z"/><circle class="ico-solid" cx="8.2" cy="11.2" r="1.5"/><circle class="ico-solid" cx="11.6" cy="8.2" r="1.5"/><circle class="ico-solid" cx="15.6" cy="9.4" r="1.5"/>',
  red_packet:
    '<rect class="ico-soft" x="5" y="3.4" width="14" height="17.2" rx="3"/><path class="ico-line" d="M5.6 8.3c3.8 2.6 9 2.6 12.8 0"/><circle class="ico-solid" cx="12" cy="11.5" r="2.7"/>',
  send_red_packet:
    '<rect class="ico-soft" x="4.5" y="10.2" width="15" height="10.2" rx="2.6"/><path class="ico-line" d="M5.2 11.6L12 15.4l6.8-3.8"/><path class="ico-line" d="M12 10.2V4m0 0L8.8 7.2M12 4l3.2 3.2"/>',
  chat_games:
    '<rect class="ico-soft" x="3.2" y="6.8" width="17.6" height="10.8" rx="5.2"/><path class="ico-line" d="M8.5 10.2v4M6.5 12.2h4"/><circle class="ico-solid" cx="15.2" cy="11.1" r="1.3"/><circle class="ico-solid" cx="17.5" cy="13.4" r="1.3"/>',
  ai_reply:
    '<path class="ico-soft" d="M5.6 4.8h12.8A2.6 2.6 0 0 1 21 7.4v8a2.6 2.6 0 0 1-2.6 2.6H10l-4.1 2.7a.6.6 0 0 1-.95-.48V18A2.6 2.6 0 0 1 3 15.4v-8a2.6 2.6 0 0 1 2.6-2.6z"/><path class="ico-solid" d="M12 7.4c.3 2.5 1.5 3.7 4 4-2.5.3-3.7 1.5-4 4-.3-2.5-1.5-3.7-4-4 2.5-.3 3.7-1.5 4-4z"/>',
  deep_report:
    '<rect class="ico-soft" x="3.5" y="3.5" width="17" height="17" rx="3.2"/><path class="ico-line" d="M7.2 15.8v-4.2M12 15.8V8.2M16.8 15.8v-6.2"/><circle class="ico-solid" cx="16.8" cy="6.8" r="1.5"/>',
  chat_summary:
    '<rect class="ico-soft" x="3.5" y="4" width="13.8" height="16" rx="3"/><path class="ico-line" d="M6.8 8.5h7.2M6.8 12h7.2M6.8 15.5h4.4"/><path class="ico-solid" d="M17.8 11.4c.28 2.15 1.28 3.15 3.4 3.4-2.12.25-3.12 1.25-3.4 3.4-.28-2.15-1.28-3.15-3.4-3.4 2.12-.25 3.12-1.25 3.4-3.4z"/>',
  user_profile:
    '<circle class="ico-solid" cx="10.4" cy="8.2" r="3.4"/><path class="ico-soft" d="M4.1 19.6c.7-3.4 3.1-5.4 6.3-5.4s5.6 2 6.3 5.4a1.2 1.2 0 0 1-1.18 1.4H5.28a1.2 1.2 0 0 1-1.18-1.4z"/><path class="ico-solid" d="M18.2 4.2c.22 1.6.98 2.38 2.6 2.6-1.62.22-2.38.98-2.6 2.6-.22-1.62-.98-2.38-2.6-2.6 1.62-.22 2.38-.98 2.6-2.6z"/>',
  ai_image:
    '<rect class="ico-soft" x="3.5" y="4.5" width="17" height="15" rx="3.4"/><path class="ico-solid" d="M5.5 17.5l4.4-5.2a1.2 1.2 0 0 1 1.85.05l2.1 2.55 1.4-1.6a1.1 1.1 0 0 1 1.7.06l1.55 1.94a1.4 1.4 0 0 1-1.1 2.2H5.5z"/><circle class="ico-solid" cx="15.8" cy="8.8" r="1.75"/>',
  ai_decrypt:
    '<path class="ico-line" d="M8.5 10.2V7.8a3.5 3.5 0 0 1 6.7-1.4"/><rect class="ico-soft" x="5" y="10.2" width="14" height="10" rx="3"/><circle class="ico-solid" cx="12" cy="14.6" r="1.6"/><path class="ico-line" d="M12 15.6v2"/>',
  gif:
    '<rect class="ico-soft" x="3.5" y="5" width="17" height="14" rx="3.5"/><path class="ico-solid" d="M10.4 8.9a1 1 0 0 1 1.5-.86l5 3.1a1 1 0 0 1 0 1.72l-5 3.1a1 1 0 0 1-1.5-.86z"/><path class="ico-line" d="M6.9 9.2v5.6"/>',
  word_cloud:
    '<path class="ico-soft" d="M7.2 18.5h10a4 4 0 0 0 .65-7.95 5.4 5.4 0 0 0-10.3-1.4A4.4 4.4 0 0 0 7.2 18.5z"/><rect class="ico-solid" x="7.4" y="11.2" width="7.2" height="2.2" rx="1.1"/><rect class="ico-solid" x="10.2" y="14.6" width="6.2" height="2.1" rx="1.05"/>',
  quote:
    '<rect class="ico-soft" x="3.5" y="4" width="17" height="16" rx="4"/><path class="ico-solid" d="M7.5 12.2V9.8a1.3 1.3 0 0 1 1.3-1.3h1.6a1.3 1.3 0 0 1 1.3 1.3v2.7c0 1.9-1.1 3.3-2.9 3.8l-.6-1.3c1-.4 1.5-1.1 1.6-2h-1a1.3 1.3 0 0 1-1.3-1.3zm5.8 0V9.8a1.3 1.3 0 0 1 1.3-1.3h1.6a1.3 1.3 0 0 1 1.3 1.3v2.7c0 1.9-1.1 3.3-2.9 3.8l-.6-1.3c1-.4 1.5-1.1 1.6-2h-1a1.3 1.3 0 0 1-1.3-1.3z"/>',
  checkin:
    '<rect class="ico-soft" x="4" y="5.8" width="16" height="14.4" rx="3.2"/><path class="ico-line" d="M8.5 3.8v3M15.5 3.8v3"/><path class="ico-line" d="M8.6 13.4l2.4 2.4 4.8-5.2"/>',
  auto_forward:
    '<path class="ico-soft" d="M4.2 12.2l15-6.8a.85.85 0 0 1 1.18 1.02l-3.6 12.4a.85.85 0 0 1-1.44.34l-3.1-3.3-3.6 1.7a.65.65 0 0 1-.92-.68l.45-3-3.97-1.18a.75.75 0 0 1 0-1.4z"/><path class="ico-line" d="M10.4 14.2L19 6.6"/>',
  group_moderation:
    '<path class="ico-soft" d="M12 3.2l7.4 3v5.4c0 4.6-3.1 7.9-7.4 9.2-4.3-1.3-7.4-4.6-7.4-9.2V6.2L12 3.2z"/><circle class="ico-line" cx="12" cy="11.6" r="3.4"/><path class="ico-line" d="M9.6 9.2l4.8 4.8"/>',
  chat_history_query:
    '<circle class="ico-soft" cx="12" cy="12" r="8.2"/><path class="ico-line" d="M12 7.8v4.5l3.1 1.9"/><path class="ico-line" d="M5.4 7.6V4.4h3.2"/>',
  magnet_import:
    '<path class="ico-soft" d="M6 5.2v6a6 6 0 0 0 12 0v-6h-3.6v6a2.4 2.4 0 0 1-4.8 0v-6z"/><rect class="ico-solid" x="6" y="4.5" width="3.6" height="3.2" rx="1"/><rect class="ico-solid" x="14.4" y="4.5" width="3.6" height="3.2" rx="1"/>',
  rex_widget_sync:
    '<rect class="ico-soft" x="4" y="4.2" width="9.2" height="9.2" rx="2.4"/><rect class="ico-solid" x="10.8" y="10.6" width="9.2" height="9.2" rx="2.4"/><path class="ico-line" d="M16 5.4a4.5 4.5 0 0 1 3.4 3.4M8 18.6a4.5 4.5 0 0 1-3.4-3.4"/>',
  nono_avatar_sync:
    '<circle class="ico-solid" cx="9.8" cy="8.4" r="3.2"/><path class="ico-soft" d="M3.8 19.2c.65-3.1 2.9-5 6-5s5.35 1.9 6 5a1.15 1.15 0 0 1-1.13 1.3H4.93a1.15 1.15 0 0 1-1.13-1.3z"/><path class="ico-line" d="M16 5.2a4.3 4.3 0 0 1 4.2 3.3M20.2 5.2v3.3h-3.3"/>',
  command:
    '<rect class="ico-soft" x="9" y="9" width="6" height="6" rx="1"/><path class="ico-line" d="M18 3.6a2.6 2.6 0 0 0-2.6 2.6v11.6a2.6 2.6 0 1 0 2.6-2.6H6a2.6 2.6 0 1 0 2.6 2.6V6.2A2.6 2.6 0 1 0 6 8.8h12a2.6 2.6 0 0 0 0-5.2z"/>',
  spark:
    '<path class="ico-solid" d="M12 3.5c.45 4.4 2.6 6.55 7 7-4.4.45-6.55 2.6-7 7-.45-4.4-2.6-6.55-7-7 4.4-.45 6.55-2.6 7-7z"/>',
  telegram:
    '<path class="ico-soft" d="M20.4 4.8L3.8 11.4a.85.85 0 0 0 .06 1.6l4.4 1.35 1.55 4.85a.8.8 0 0 0 1.38.28l2.45-2.6 4.1 3.05a.95.95 0 0 0 1.5-.56l2.35-13.5a.9.9 0 0 0-1.19-1.07z"/><path class="ico-line" d="M8.4 14.3L18.4 7.4"/>',
  proxy:
    '<circle class="ico-soft" cx="12" cy="12" r="8.2"/><ellipse class="ico-line" cx="12" cy="12" rx="3.8" ry="8.2"/><path class="ico-line" d="M4.2 12h15.6"/><circle class="ico-solid" cx="18.2" cy="6.2" r="2.2"/>',
};

const ICONS = {
  ...BADGE_ICONS,
  chevronUp: '<path d="m6 15 6-6 6 6"/>',
  chevronDown: '<path d="m6 9 6 6 6-6"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2.5 12h2M19.5 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20.2 14.8A8.5 8.5 0 0 1 9.2 3.8a8.5 8.5 0 1 0 11 11z"/>',
  device: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>',
  hardware: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  trend: '<path d="M3 17l5-5 4 4 9-9"/><path d="M16 7h5v5"/>',
  speed: '<path d="M12 14l4-4"/><path d="M4.6 18a9 9 0 1 1 14.8 0"/>',
  stats: '<path d="M5 19V9M12 19V5M19 19v-7"/>',
  sidebarToggle: '<rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M9 4v16"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
  logout: '<path d="M10 17l5-5-5-5"/><path d="M15 12H4"/><path d="M14 4h5a1.5 1.5 0 0 1 1.5 1.5v13A1.5 1.5 0 0 1 19 20h-5"/>',
  power: '<path d="M12 3v8"/><path d="M6.6 6.6a8 8 0 1 0 10.8 0"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
  trash: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>',
  pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
  play: '<polygon points="6 4 20 12 6 20 6 4"/>',
  wrap: '<path d="M3 6h18"/><path d="M3 12h14a3 3 0 1 1 0 6h-4"/><polyline points="15 15 12 18 15 21"/><path d="M3 18h5"/>',
  copy: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/>',
  archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>',
  sliders: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
  arrowDown: '<path d="M12 5v14"/><polyline points="19 12 12 19 5 12"/>',
  changelog: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><polyline points="14 3 14 8 19 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="13" y2="17"/>',
  bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>',
  check: '<polyline points="20 6 9 17 4 12"/>',
  checkAll: '<path d="M18 6 7 17l-5-5"/><path d="m22 10-7.5 7.5L13 16"/>',
};

const MODULE_CATEGORY_KEYS = {
  red_packet: "interactive",
  send_red_packet: "interactive",
  chat_games: "interactive",
  ai_reply: "ai",
  deep_report: "ai",
  chat_summary: "ai",
  user_profile: "ai",
  ai_image: "ai",
  ai_decrypt: "ai",
  gif: "media",
  word_cloud: "media",
  quote: "media",
  checkin: "media",
  auto_forward: "media",
  group_moderation: "media",
  chat_history_query: "media",
  magnet_import: "sync",
  rex_widget_sync: "sync",
  nono_avatar_sync: "sync",
};

const CATEGORY_LABELS = {
  interactive: "互动与红包",
  ai: "AI 能力",
  media: "媒体与效率",
  sync: "同步与导入",
};

const viewIconMap = {
  dashboard: "dashboard",
  modules: "modules",
  moduleRedPacket: "red_packet",
  moduleSendRedPacket: "send_red_packet",
  moduleAiReply: "ai_reply",
  moduleDeepReport: "deep_report",
  moduleChatSummary: "chat_summary",
  moduleUserProfile: "user_profile",
  moduleAiImage: "ai_image",
  moduleAiDecrypt: "ai_decrypt",
  moduleGif: "gif",
  moduleWordCloud: "word_cloud",
  moduleCheckin: "checkin",
  moduleAutoForward: "auto_forward",
  moduleGroupModeration: "group_moderation",
  moduleChatHistoryQuery: "chat_history_query",
  moduleMagnetImport: "magnet_import",
  moduleRexWidgetSync: "rex_widget_sync",
  moduleNonoAvatarSync: "nono_avatar_sync",
  moduleQuote: "quote",
  moduleChatGames: "chat_games",
  aiServices: "aiServices",
  aiUsage: "aiUsage",
  logs: "logs",
  settings: "settings",
  sidebarArrange: "arrange",
};
state.logRefreshIntervalSeconds = loadLogRefreshIntervalSeconds();
let logRefreshTimer = null;
let logRefreshInFlight = false;

const titles = {
  dashboard: ["仪表盘", "系统概览 · 实时监控"],
  modules: ["功能模块", "模块卡片 · 点击进入单独配置页"],
  moduleRedPacket: ["自动抢红包", "红包/抽奖模板 · 动态口令识别"],
  moduleSendRedPacket: ["发红包", "拼手气红包 · 预随机金额分配"],
  moduleAiReply: ["AI 自动回复", "群聊回复 · 触发词和模型参数"],
  moduleDeepReport: ["深度报告", "群友深度档案 · 群聊全景复盘 · 离线 HTML 报告中心"],
  moduleChatSummary: ["群聊分析", "大上下文总结 · 话题梳理 · 按问题深挖"],
  moduleUserProfile: ["群友画像", "发言样本 · 人设速写 · 原消息论据"],
  moduleAiImage: ["AI 生图", "作图命令 · 尺寸比例和发送策略"],
  moduleAiDecrypt: ["AI 解密", "红包解密游戏 · 视觉识别和答案发送"],
  moduleGif: ["GIF动图", "视频/GIF 截取 · 多格式时间识别"],
  moduleWordCloud: ["词云", "当前群热词 · 图片统计"],
  moduleCheckin: ["自动签到", "定时发送 · 群组和 Bot 签到"],
  moduleAutoForward: ["自动转发", "回复转发 · ,re 快速回传"],
  moduleGroupModeration: ["群组管理", "指令删除封禁 · 解封恢复 · 广告发言归档"],
  moduleChatHistoryQuery: ["聊天历史", "发言统计 · 防撤回捕获与查询"],
  moduleMagnetImport: ["磁力数据导入", "监听 CSV 分享 · 自动导入 MagnetBoard"],
  moduleRexWidgetSync: ["Rex 模块同步", "监听模块分享频道 · 自动更新 Hub 合集"],
  moduleNonoAvatarSync: ["NONO 头像同步", "定期扫描神秘分享库 · 新图自动更新与补齐"],
  moduleQuote: ["语录贴纸", "回复消息 · 生成语录贴纸"],
  moduleChatGames: ["聊天小游戏", "幸运词 · Emoji 图谜 · 乱码解码"],
  aiServices: ["AI 服务配置", "连接服务 · 提供商类型和模型"],
  aiUsage: ["AI 用量统计", "Token 消耗 · 模型和功能分布"],
  logs: ["日志中心", "本体运行日志 · 自动滚动与归档检索"],
  settings: ["系统配置", "连接监听 · 外观背景 · 侧边栏编排"],
  sidebarArrange: ["编排", "自定义侧边栏分组、排序与显示项"],
};

const moduleViewMap = {
  red_packet: "moduleRedPacket",
  send_red_packet: "moduleSendRedPacket",
  ai_reply: "moduleAiReply",
  deep_report: "moduleDeepReport",
  chat_summary: "moduleChatSummary",
  user_profile: "moduleUserProfile",
  ai_image: "moduleAiImage",
  ai_decrypt: "moduleAiDecrypt",
  gif: "moduleGif",
  word_cloud: "moduleWordCloud",
  checkin: "moduleCheckin",
  auto_forward: "moduleAutoForward",
  group_moderation: "moduleGroupModeration",
  chat_history_query: "moduleChatHistoryQuery",
  magnet_import: "moduleMagnetImport",
  rex_widget_sync: "moduleRexWidgetSync",
  nono_avatar_sync: "moduleNonoAvatarSync",
  quote: "moduleQuote",
  chat_games: "moduleChatGames",
};

document.querySelectorAll(".nav-item, .sub-nav-item").forEach((button) => {
  button.addEventListener("click", (event) => {
    const group = button.closest(".nav-group");
    if (button.classList.contains("nav-parent") && event.target.closest(".chevron")) {
      setGroupExpanded(group, !group.classList.contains("expanded"));
      return;
    }
    if (group) setGroupExpanded(group, true);
    showView(button.dataset.view);
  });
});

function waitForRestartAndReload() {
  const initialUptime = Number(state.status?.metrics?.uptime_seconds || 0);
  const startedAt = Date.now();
  let sawDown = false;
  const poll = async () => {
    if (Date.now() - startedAt > 25000) {
      window.location.reload();
      return;
    }
    try {
      const res = await fetch("/api/status", { cache: "no-store", credentials: "same-origin" });
      if (res.status === 401 || res.status === 403) {
        window.location.reload();
        return;
      }
      if (res.ok) {
        const data = await res.json().catch(() => null);
        const uptime = Number(data?.metrics?.uptime_seconds ?? NaN);
        if (sawDown || (Number.isFinite(uptime) && (uptime < initialUptime || (initialUptime <= 0 && uptime < 15)))) {
          window.location.reload();
          return;
        }
      }
    } catch (_err) {
      sawDown = true;
    }
    window.setTimeout(poll, 1000);
  };
  window.setTimeout(poll, 1500);
}

document.querySelectorAll("[data-service-action]").forEach((button) => {
  button.addEventListener("click", async () => {
    const action = button.dataset.serviceAction;
    closeServiceMenu();
    if (action === "stop" && !window.confirm("确认停止 Telegram 服务？停止期间所有模块将暂停运行。")) return;
    if (action === "restart" && !window.confirm("确认重启服务进程？服务将短暂中断数秒。")) return;
    try {
      await postJson(`/api/service/${action}`, {});
      if (action === "restart") {
        showToast("已触发重启，服务恢复后将自动刷新页面…", "success");
        waitForRestartAndReload();
        return;
      }
      showToast(action === "stop" ? "已发送停止指令" : "已发送启动指令", "success");
      await refreshAll();
    } catch (error) {
      showToast(`服务操作失败：${error.message}`, "error");
    }
  });
});
document.getElementById("serviceMenuToggle").addEventListener("click", (event) => {
  event.stopPropagation();
  toggleServiceMenu();
});
document.addEventListener("click", (event) => {
  if (!event.target.closest("#serviceMenu")) closeServiceMenu();
  if (
    state.notifyOpen &&
    !event.target.closest("#notifyPanel") &&
    !event.target.closest("#topbarNotifyBtn")
  ) {
    closeNotifyPanel();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if (typeof closeNotifyPanel === "function" && closeNotifyPanel()) return;
    if (typeof closeChangelogDialog === "function" && closeChangelogDialog()) return;
    if (typeof closeGroupModerationAuditDialog === "function" && closeGroupModerationAuditDialog()) return;
    if (typeof closeMagnetChannelHistoryDialog === "function" && closeMagnetChannelHistoryDialog()) return;
    if (typeof closeMagnetImportHistoryDialog === "function" && closeMagnetImportHistoryDialog()) return;
    if (window.uiStudio?.handleEscape?.()) return;
    closeServiceMenu();
    closeCommandPalette();
    closeMobileNav();
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    toggleCommandPalette();
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    const activeModalSaveId = window.uiStudio?.getActiveModalSaveBtnId?.();
    const activeView = document.querySelector(".view.active");
    const saveId = activeModalSaveId || (activeView?.id === "moduleRedPacket" ? "saveRedPacketTemplates" : activeView?.dataset?.saveBtn);
    const saveBtn = saveId ? document.getElementById(saveId) : null;
    if (saveBtn && !saveBtn.disabled) {
      event.preventDefault();
      saveBtn.click();
    }
  }
});

document.getElementById("refreshLogs").addEventListener("click", refreshLogs);
document.getElementById("autoRefreshLogs").addEventListener("change", (event) => {
  state.logAutoRefresh = event.target.checked;
  if (state.logAutoRefresh) {
    state.logSourceTab = "live";
    state.logsViewingFile = false;
    state.activeLogFile = "";
    syncLogToolbarUI();
  }
  updateLogRefreshState();
  scheduleLogRefreshLoop();
  if (state.logAutoRefresh) void refreshLogs();
});
const logRefreshIntervalInput = document.getElementById("logRefreshInterval");
if (logRefreshIntervalInput) {
  logRefreshIntervalInput.value = formatRefreshInterval(state.logRefreshIntervalSeconds);
  logRefreshIntervalInput.addEventListener("input", (event) => handleLogRefreshIntervalChange(event, false));
  logRefreshIntervalInput.addEventListener("change", (event) => handleLogRefreshIntervalChange(event, true));
}
document.getElementById("loadGroups").addEventListener("click", loadGroups);
bindSaveButton("saveGroups", saveGroups, "监听群组已保存并实时生效");
bindSaveButton("saveTelegramAccountBtn", saveTelegramAccountSettings, "Telegram 账号配置已保存");
bindSaveButton("saveProxyConfigBtn", saveProxySettings, "网络代理配置已保存");
bindSaveButton("saveAiServicesConfig", saveAiServicesConfig, "AI 服务配置已保存");
bindSaveButton("saveAiReplyConfig", saveAiReplyConfig, "AI 自动回复配置已保存");
bindSaveButton("saveDeepReportConfig", saveDeepReportConfig, "深度报告配置已保存");
bindSaveButton("saveChatSummaryConfig", saveChatSummaryConfig, "群聊分析配置已保存");
initDeepReportControls();
bindSaveButton("saveUserProfileConfig", saveUserProfileConfig, "群友画像配置已保存");
bindSaveButton("saveAiImageConfig", saveAiImageConfig, "AI 生图配置已保存");
bindSaveButton("saveAiDecryptConfig", saveAiDecryptConfig, "AI 解密配置已保存");
bindSaveButton("saveSendRedPacketConfig", saveSendRedPacketConfig, "发红包配置已保存");
bindSaveButton("saveGifConfig", saveGifConfig, "GIF 配置已保存");
bindSaveButton("saveAutoForwardConfig", saveAutoForwardConfig, "自动转发配置已保存");
bindSaveButton("saveGroupModerationConfig", saveGroupModerationConfig, "群组管理配置已保存");
bindSaveButton("saveChatHistoryQueryConfig", saveChatHistoryQueryConfig, "聊天历史配置已保存");
bindSaveButton("saveMagnetImportConfig", saveMagnetImportConfig, "磁力数据导入配置已保存");
bindSaveButton("saveRexWidgetSyncConfig", saveRexWidgetSyncConfig, "Rex 模块同步配置已保存");
bindSaveButton("saveNonoAvatarSyncConfig", saveNonoAvatarSyncConfig, "NONO 头像同步配置已保存");
bindSaveButton("saveWordCloudConfig", saveWordCloudConfig, "词云配置已保存");
bindSaveButton("saveQuoteConfig", saveQuoteConfig, "语录配置已保存");
bindSaveButton("saveChatGamesConfig", saveChatGamesConfig, "小游戏配置已保存");
document.getElementById("loadCheckinTargets").addEventListener("click", loadCheckinTargets);
document.getElementById("addCheckinTask").addEventListener("click", addCheckinTask);
document.getElementById("addDecryptTemplate").addEventListener("click", addDecryptTemplate);
document.getElementById("addSendRedPacketTemplate").addEventListener("click", addSendRedPacketTemplate);
bindSaveButton("saveCheckinConfig", saveCheckinConfig, "自动签到配置已保存并实时生效");
document.getElementById("refreshUsage").addEventListener("click", refreshAiUsage);
document.getElementById("usageRange").addEventListener("change", refreshAiUsage);
renderStaticIcons();
initSecretInputs();
initAiModelPickers();
initThemeControls();

function currentTheme() {
  const attr = document.documentElement.dataset.theme;
  if (attr === "dark" || attr === "light") return attr;
  return "dark";
}

function applyTheme(theme, persist = false) {
  const normalized = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = normalized;
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, normalized);
    } catch (_error) {}
    window.uiStudio?.onThemeChanged?.(normalized);
  }
  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) metaTheme.setAttribute("content", normalized === "dark" ? "#110e0d" : "#f7f5f5");
  const button = document.getElementById("themeToggle");
  if (button) {
    const icon = button.querySelector(".theme-icon");
    if (icon) {
      icon.dataset.icon = normalized === "dark" ? "sun" : "moon";
      icon.innerHTML = iconSvg(icon.dataset.icon);
    }
    const label = normalized === "dark" ? "切换到浅色主题" : "切换到深色主题";
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
  }
  if (state.lastUsageData) renderUsage(state.lastUsageData);
}

function initThemeControls() {
  applyTheme(currentTheme(), false);
  const button = document.getElementById("themeToggle");
  if (button) {
    button.addEventListener("click", () => {
      applyTheme(currentTheme() === "dark" ? "light" : "dark", true);
    });
  }
  const media = window.matchMedia?.("(prefers-color-scheme: dark)");
  if (media?.addEventListener) {
    media.addEventListener("change", (event) => {
      try {
        const saved = localStorage.getItem(THEME_STORAGE_KEY);
        if (saved === "dark" || saved === "light") return;
      } catch (_error) {}
      applyTheme(event.matches ? "dark" : "light", false);
    });
  }
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    if (resizeTimer) window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(() => {
      if (state.lastUsageData) renderUsage(state.lastUsageData);
    }, 120);
  });
}

function showView(viewId) {
  const view = document.getElementById(viewId);
  if (!view) return;

  state.currentView = viewId;
  closeMobileNav();
  prepareView(viewId);
  document.querySelectorAll(".view").forEach((item) => item.classList.remove("active"));
  view.classList.add("active");

  document.querySelectorAll(".nav-item, .sub-nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.view === viewId);
  });
  document.getElementById("topbarLogsBtn")?.classList.toggle("active", viewId === "logs");
  document.querySelectorAll(".nav-group").forEach((group) => {
    const ownsView = Boolean(group.querySelector(`[data-view="${viewId}"]`));
    group.classList.toggle("active", ownsView);
    if (ownsView) setGroupExpanded(group, true);
  });

  const title = titles[viewId] || titles.dashboard;
  document.getElementById("pageTitle").textContent = title[0];
  document.getElementById("pageSubtitle").textContent = title[1];
  const pageIcon = document.getElementById("pageIcon");
  if (pageIcon) pageIcon.innerHTML = iconSvg(viewIconMap[viewId] || "dashboard");

  const badge = document.getElementById("pageCategoryBadge");
  if (badge) {
    const modId = view.dataset.moduleView;
    const catKey = modId ? MODULE_CATEGORY_KEYS[modId] : null;
    if (catKey && CATEGORY_LABELS[catKey]) {
      badge.textContent = CATEGORY_LABELS[catKey];
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }

  syncDirtySaveBar();
  window.scrollTo({ top: 0, behavior: "instant" });
  window.uiStudio?.onViewShown?.(viewId);
  if (viewId === "aiUsage" && state.lastUsageData) {
    window.requestAnimationFrame(() => renderUsage(state.lastUsageData));
  }
}

function toggleServiceMenu() {
  const menu = document.getElementById("serviceMenu");
  const expanded = !menu.classList.contains("open");
  if (expanded) closeNotifyPanel();
  menu.classList.toggle("open", expanded);
  document.getElementById("serviceMenuToggle").setAttribute("aria-expanded", String(expanded));
}

function closeServiceMenu() {
  const menu = document.getElementById("serviceMenu");
  if (!menu) return;
  menu.classList.remove("open");
  document.getElementById("serviceMenuToggle")?.setAttribute("aria-expanded", "false");
}

function setGroupExpanded(group, expanded) {
  group.classList.toggle("expanded", expanded);
  const chevron = group.querySelector(".chevron");
  if (chevron) {
    chevron.dataset.icon = expanded ? "chevronUp" : "chevronDown";
    chevron.innerHTML = iconSvg(chevron.dataset.icon);
  }
}

function renderStaticIcons() {
  document.querySelectorAll("[data-icon]").forEach((target) => {
    target.innerHTML = iconSvg(target.dataset.icon);
  });
}

function moduleIconKey(moduleId) {
  return {
    red_packet: "red_packet",
    send_red_packet: "send_red_packet",
    ai_reply: "ai_reply",
    deep_report: "deep_report",
    chat_summary: "chat_summary",
    user_profile: "user_profile",
    ai_image: "ai_image",
    ai_decrypt: "ai_decrypt",
    gif: "gif",
    word_cloud: "word_cloud",
    checkin: "checkin",
    auto_forward: "auto_forward",
    group_moderation: "group_moderation",
    chat_history_query: "chat_history_query",
    magnet_import: "magnet_import",
    rex_widget_sync: "rex_widget_sync",
    nono_avatar_sync: "nono_avatar_sync",
    quote: "quote",
    chat_games: "chat_games",
  }[moduleId] || "modules";
}

function iconSvg(name) {
  const isBadge = Object.prototype.hasOwnProperty.call(BADGE_ICONS, name);
  const body = ICONS[name] || ICONS.modules;
  const cls = isBadge ? ' class="ui-badge-svg"' : "";
  return `<svg${cls} viewBox="0 0 24 24" aria-hidden="true" focusable="false">${body}</svg>`;
}

function prepareView(viewId) {
  if (viewId === "moduleRedPacket") {
    const module = findModule("red_packet");
    if (module) showRedPacketDetail(module);
  }
  if (viewId === "moduleSendRedPacket") {
    const module = findModule("send_red_packet");
    if (module) fillSendRedPacketSettings(module.config || {});
  }
  if (viewId === "moduleGif") {
    const module = findModule("gif");
    if (module) fillGifSettings(module.config || {});
  }
  if (viewId === "moduleWordCloud") {
    const module = findModule("word_cloud");
    if (module) fillWordCloudSettings(module);
  }
  if (viewId === "moduleAiReply" || viewId === "moduleAiImage" || viewId === "aiServices") {
    void refreshAi();
  }
  if (viewId === "moduleDeepReport") {
    const module = findModule("deep_report");
    if (module) fillDeepReportSettings(module);
    void refreshDeepReportWorkspace();
  }
  if (viewId === "moduleChatSummary") {
    const module = findModule("chat_summary");
    if (module) fillChatSummarySettings(module);
  }
  if (viewId === "moduleUserProfile") {
    const module = findModule("user_profile");
    if (module) fillUserProfileSettings(module);
  }
  if (viewId === "moduleAiDecrypt") {
    const module = findModule("ai_decrypt");
    if (module) fillDecryptSettings(module.config || {});
  }
  if (viewId === "moduleCheckin") {
    const module = findModule("checkin");
    if (module) showCheckinSettings(module);
  }
  if (viewId === "moduleAutoForward") {
    const module = findModule("auto_forward");
    if (module) fillAutoForwardSettings(module);
  }
  if (viewId === "moduleGroupModeration") {
    const module = findModule("group_moderation");
    if (module) fillGroupModerationSettings(module);
  }
  if (viewId === "moduleChatHistoryQuery") {
    const module = findModule("chat_history_query");
    if (module) fillChatHistoryQuerySettings(module);
  }
  if (viewId === "moduleMagnetImport") {
    const module = findModule("magnet_import");
    if (module) fillMagnetImportSettings(module);
  }
  if (viewId === "moduleRexWidgetSync") {
    const module = findModule("rex_widget_sync");
    if (module) fillRexWidgetSyncSettings(module);
  }
  if (viewId === "moduleNonoAvatarSync") {
    const module = findModule("nono_avatar_sync");
    if (module) fillNonoAvatarSyncSettings(module);
  }
  if (viewId === "moduleQuote") {
    const module = findModule("quote");
    if (module) fillQuoteSettings(module);
  }
  if (viewId === "moduleChatGames") {
    const module = findModule("chat_games");
    if (module) fillChatGamesSettings(module);
  }
  if (viewId === "logs") {
    syncLogToolbarUI();
    if (state.logSourceTab === "archive") {
      void refreshLogFiles();
    } else {
      state.logsViewingFile = false;
      updateLogRefreshState();
      void refreshLogs();
    }
  }
  if (viewId === "aiUsage") refreshAiUsage();
  window.uiStudio?.onViewDataRendered?.(viewId);
}

function bindSaveButton(id, handler, successMessage) {
  const button = document.getElementById(id);
  if (!button) return;
  button.addEventListener("click", () => {
    void withSaveFeedback(button, handler, successMessage).catch(() => {});
  });
}

async function withSaveFeedback(button, handler, successMessage = "已保存") {
  const originalText = button.textContent;
  button.disabled = true;
  button.classList.add("saving");
  button.textContent = "保存中...";
  try {
    const result = await handler();
    if (result && typeof result === "object" && result.ok === false) {
      throw new Error(result.error || "保存失败");
    }
    const ownerView = button.closest(".view")?.id || state.currentView;
    if (ownerView) clearViewDirty(ownerView);
    window.uiStudio?.onSaveSucceeded?.(ownerView, { keepModalOpen: Boolean(result?.keepModalOpen) });
    showToast(result?.toastMessage || successMessage, "success");
    return result;
  } catch (error) {
    showToast(`保存失败：${error.message}`, "error");
    throw error;
  } finally {
    button.disabled = false;
    button.classList.remove("saving");
    button.textContent = originalText;
  }
}

function showToast(message, type = "success") {
  const host = document.getElementById("toastHost");
  if (!host) return;
  const toast = document.createElement("div");
  toast.className = `toast ${type === "error" ? "error" : "success"}`;
  toast.innerHTML = `<span>${escapeHtml(message)}</span>`;
  host.appendChild(toast);
  window.setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transform = "translateY(-6px)";
    window.setTimeout(() => toast.remove(), 180);
  }, type === "error" ? 5200 : 2600);
}

let lastStatusTgRuntimeKey = "";
let lastModulesOverviewKey = "";
let lastNotificationsSig = "";

async function refreshAll() {
  await Promise.all([refreshStatus(), refreshModules(), refreshAi(), refreshAiUsage(), refreshLogs(), refreshSettings()]);
}

async function refreshStatus() {
  const data = await getJson("/api/status?compact=1");
  state.status = data;

  document.getElementById("serviceState").textContent = data.service.state;
  document.getElementById("serviceState").className = `status-pill ${data.service.state}`;

  renderDashboardKpis(data);
  if (data && data.update) {
    applyImageUpdateStatus(data.update);
  }
  if (data && data.notifications) {
    applyNotificationsData(data.notifications);
  }
}

function renderDashboardKpis(data) {
  const tg = data.telegram || {};
  const metrics = data.metrics || {};
  const project = data.project || {};
  const groupCount = Array.isArray(tg.monitored_groups) ? tg.monitored_groups.length : 0;

  const tgBadge = document.getElementById("kpiTgBadge");
  const tgValue = document.getElementById("kpiTgValue");
  const tgSub = document.getElementById("kpiTgSub");
  const connected = Boolean(tg.connected);
  const authState = String(tg.auth_state || "");
  if (tgBadge) {
    if (connected) {
      tgBadge.textContent = tg.proxy_active ? "在线 · 代理" : "在线";
      tgBadge.className = "mini-badge ok";
    } else if (authState === "needs_login") {
      tgBadge.textContent = "待扫码";
      tgBadge.className = "mini-badge warn";
    } else if (tg.enabled === false) {
      tgBadge.textContent = "已禁用";
      tgBadge.className = "mini-badge warn";
    } else if (authState === "unconfigured") {
      tgBadge.textContent = "未配置";
      tgBadge.className = "mini-badge warn";
    } else {
      tgBadge.textContent = "离线";
      tgBadge.className = "mini-badge err";
    }
  }
  if (tgValue) {
    if (connected) {
      tgValue.textContent = "已连接";
    } else if (authState === "needs_login") {
      tgValue.textContent = "待扫码登录";
    } else if (tg.enabled === false) {
      tgValue.textContent = "已禁用";
    } else {
      tgValue.textContent = "未连接";
    }
  }
  if (tgSub) {
    const accountName = tg.account?.username
      ? `@${tg.account.username}`
      : tg.account?.display_name || "";
    const parts = [
      accountName,
      groupCount ? `监听 ${groupCount} 个群组` : "监听全部可见群",
      metrics.pid ? `PID ${metrics.pid}` : "",
    ].filter(Boolean);
    tgSub.textContent = tg.last_error
      ? (authState === "needs_login" ? "点击前往系统配置扫码登录" : `异常：${tg.last_error}`)
      : parts.join(" · ");
  }

  const sidebarDot = document.getElementById("sidebarTgDot");
  const sidebarState = document.getElementById("sidebarTgState");
  const topbarVersion = document.getElementById("topbarVersion");
  if (sidebarDot) sidebarDot.className = `pulse-dot ${connected ? "online" : "offline"}`;
  if (sidebarState) {
    if (connected) {
      sidebarState.textContent = "Telegram 已连接";
    } else if (authState === "needs_login") {
      sidebarState.textContent = "Telegram 待扫码";
    } else {
      sidebarState.textContent = "Telegram 未连接";
    }
  }
  const tgRuntimeKey = JSON.stringify([
    Boolean(tg.enabled),
    connected,
    authState,
    Boolean(tg.proxy_active),
    tg.last_error || "",
    tg.account?.id || "",
    tg.account?.username || "",
    tg.account?.display_name || "",
    Array.isArray(tg.monitored_groups) ? tg.monitored_groups : [],
  ]);
  if (tgRuntimeKey !== lastStatusTgRuntimeKey) {
    lastStatusTgRuntimeKey = tgRuntimeKey;
    renderTelegramAccountRuntime(tg);
    window.uiStudio?.onSettingsUpdated?.(tg.monitored_groups || []);
  }
  if (topbarVersion) {
    const versionText = project.version ? `v${project.version}` : "v1.11.8";
    const versionTextEl = document.getElementById("topbarVersionText");
    if (versionTextEl) {
      versionTextEl.textContent = versionText;
    } else {
      topbarVersion.textContent = versionText;
    }
    const changelogBadge = document.getElementById("changelogCurrentBadge");
    if (changelogBadge) changelogBadge.textContent = `当前 ${versionText}`;
    renderTopbarVersionUpdateIndicator();
  }

  const msgValue = document.getElementById("kpiMsgValue");
  const msgSub = document.getElementById("kpiMsgSub");
  const failBadge = document.getElementById("kpiFailBadge");
  const failures = Number(metrics.failures || 0);
  if (msgValue) msgValue.textContent = formatNumber(metrics.messages_handled || 0);
  if (msgSub) msgSub.textContent = `捕获 ${formatNumber(metrics.messages_seen || 0)} 条 · 运行 ${formatDuration(metrics.uptime_seconds || 0)}`;
  if (failBadge) {
    failBadge.textContent = `${failures} 异常`;
    failBadge.className = `mini-badge ${failures > 0 ? "err" : "ok"}`;
  }

  if (Array.isArray(data.modules) && data.modules.length) {
    updateModulesOverview(data.modules);
  }
}

async function refreshModules() {
  const data = await getJson("/api/modules");
  state.modules = data.modules || [];
  updateModulesOverview(state.modules, { force: true });
  renderModuleCards();
}

function updateModulesOverview(modules, options = {}) {
  const overviewSig = modules.map((item) => `${item.id}:${item.enabled ? 1 : 0}:${item.name || ""}`).join("|");
  const changed = Boolean(options.force) || overviewSig !== lastModulesOverviewKey;
  if (!changed) {
    return;
  }
  lastModulesOverviewKey = overviewSig;

  const total = modules.length;
  const enabledCount = modules.filter((item) => item.enabled).length;

  const kpiVal = document.getElementById("kpiModulesValue");
  const kpiBar = document.getElementById("kpiModulesBar");
  const kpiSub = document.getElementById("kpiModulesSub");
  if (kpiVal) kpiVal.textContent = `${enabledCount} / ${total}`;
  if (kpiBar) kpiBar.style.width = `${total ? Math.round((enabledCount / total) * 100) : 0}%`;
  if (kpiSub) kpiSub.textContent = `${enabledCount} 个运行中 · ${Math.max(total - enabledCount, 0)} 个已停用`;

  const byId = new Map(modules.map((item) => [item.id, item]));
  document.querySelectorAll("[data-module-nav]").forEach((navItem) => {
    const mod = byId.get(navItem.dataset.moduleNav);
    navItem.classList.toggle("is-enabled", Boolean(mod?.enabled));
  });

  document.querySelectorAll("[data-module-toggle]").forEach((input) => {
    const mod = byId.get(input.dataset.moduleToggle);
    if (mod) input.checked = Boolean(mod.enabled);
  });

  const bannerStateMap = {
    send_red_packet: "sendRedPacketModuleState",
    ai_reply: "aiReplyModuleState",
    ai_image: "aiImageModuleState",
    ai_decrypt: "aiDecryptModuleState",
    gif: "gifModuleState",
  };
  Object.entries(bannerStateMap).forEach(([moduleId, elId]) => {
    const el = document.getElementById(elId);
    const mod = byId.get(moduleId);
    if (el && mod) {
      el.textContent = mod.enabled ? "模块已启用" : "模块未启用";
      el.className = `tag ${mod.enabled ? "enabled" : "disabled"}`;
    }
  });

  const quickHost = document.getElementById("dashboardQuickModules");
  if (quickHost) {
    const frag = document.createDocumentFragment();
    modules.forEach((mod) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `quick-mod-chip ${mod.enabled ? "enabled" : ""}`;
      chip.innerHTML = `
        <span class="qm-ico">${iconSvg(moduleIconKey(mod.id))}</span>
        <span class="qm-meta">
          <strong>${escapeHtml(mod.name)}</strong>
          <small>${mod.enabled ? "运行中" : "已停用"}</small>
        </span>
      `;
      chip.addEventListener("click", () => openModuleConfig(mod));
      frag.appendChild(chip);
    });
    quickHost.replaceChildren(frag);
  }
  window.uiStudio?.onModulesUpdated?.(modules);
}

function renderModuleCards() {
  const container = document.getElementById("moduleCards");
  if (!container) return;
  container.innerHTML = "";

  const query = state.moduleSearchQuery.trim().toLowerCase();
  const filtered = state.modules.filter((module) => {
    const catKey = MODULE_CATEGORY_KEYS[module.id] || "media";
    if (state.moduleCategoryFilter !== "all" && catKey !== state.moduleCategoryFilter) return false;
    if (state.moduleStatusFilter === "enabled" && !module.enabled) return false;
    if (state.moduleStatusFilter === "disabled" && module.enabled) return false;
    if (query) {
      const haystack = `${module.name} ${module.id} ${module.description || ""} ${module.category || ""}`.toLowerCase();
      if (!haystack.includes(query)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    container.innerHTML = '<div class="empty-state">当前筛选条件下没有匹配的模块。</div>';
    return;
  }

  filtered.forEach((module) => {
    const card = document.createElement("article");
    card.className = `module-card ${module.enabled ? "is-enabled" : ""}`;
    card.tabIndex = 0;
    card.role = "button";
    card.dataset.moduleId = module.id;
    const catLabel = CATEGORY_LABELS[MODULE_CATEGORY_KEYS[module.id]] || module.category || "";
    card.innerHTML = `
      <div class="module-card-head">
        <div class="module-title">
          <span class="module-icon" data-module-icon="${escapeAttr(module.id)}">${iconSvg(moduleIconKey(module.id))}</span>
          <h3>${escapeHtml(module.name)}</h3>
        </div>
        <label class="switch module-switch" title="${module.enabled ? "点击禁用模块" : "点击启用模块"}">
          <input type="checkbox" ${module.enabled ? "checked" : ""} aria-label="${escapeAttr(module.name)} 开关">
          <span></span>
        </label>
      </div>
      <p>${escapeHtml(module.description)}</p>
      <div class="module-card-foot">
        <div class="tag-row">
          <span class="tag ${module.enabled ? "enabled" : "disabled"}">${module.enabled ? "已启用" : "未启用"}</span>
          <span class="tag">${escapeHtml(catLabel || module.category)}</span>
        </div>
        <span class="module-open-hint">配置 →</span>
      </div>
    `;
    card.addEventListener("click", () => openModuleConfig(module));
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openModuleConfig(module);
      }
    });
    const switchControl = card.querySelector(".module-switch");
    const switchInput = switchControl.querySelector("input");
    switchControl.addEventListener("click", (event) => event.stopPropagation());
    switchInput.addEventListener("change", async (event) => {
      event.stopPropagation();
      const targetChecked = event.target.checked;
      event.target.disabled = true;
      try {
        await toggleModuleEnabled(module.id, targetChecked);
      } catch (error) {
        event.target.checked = !targetChecked;
        showToast(`切换模块状态失败：${error.message}`, "error");
      } finally {
        event.target.disabled = false;
      }
    });
    container.appendChild(card);
  });
}

function findModule(moduleId) {
  return state.modules.find((module) => module.id === moduleId);
}

function openModuleConfig(module) {
  const viewId = moduleViewMap[module.id];
  if (!viewId) return;
  showView(viewId);
}

async function toggleModuleEnabled(moduleId, enabled) {
  const result = await putJson(`/api/modules/${moduleId}`, { enabled });
  const index = state.modules.findIndex((module) => module.id === moduleId);
  if (index >= 0) state.modules[index] = result.module;
  await refreshModules();
  if (moduleId === "red_packet" && document.getElementById("moduleRedPacket").classList.contains("active")) {
    showRedPacketDetail(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "send_red_packet" && document.getElementById("moduleSendRedPacket").classList.contains("active")) {
    fillSendRedPacketSettings(result.module.config || {});
    document.getElementById("sendRedPacketSaveState").textContent = enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效";
  }
  if (moduleId === "ai_reply" || moduleId === "ai_image") {
    await refreshAi();
  }
  if (moduleId === "deep_report" && document.getElementById("moduleDeepReport").classList.contains("active")) {
    fillDeepReportSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "chat_summary" && document.getElementById("moduleChatSummary").classList.contains("active")) {
    fillChatSummarySettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "user_profile" && document.getElementById("moduleUserProfile").classList.contains("active")) {
    fillUserProfileSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "gif" && document.getElementById("moduleGif").classList.contains("active")) {
    fillGifSettings(result.module.config || {});
    document.getElementById("gifSaveState").textContent = enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效";
  }
  if (moduleId === "ai_decrypt" && document.getElementById("moduleAiDecrypt").classList.contains("active")) {
    fillDecryptSettings(result.module.config || {});
    document.getElementById("decryptSaveState").textContent = enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效";
  }
  if (moduleId === "checkin" && document.getElementById("moduleCheckin").classList.contains("active")) {
    showCheckinSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "auto_forward" && document.getElementById("moduleAutoForward").classList.contains("active")) {
    fillAutoForwardSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "group_moderation" && document.getElementById("moduleGroupModeration").classList.contains("active")) {
    fillGroupModerationSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "chat_history_query" && document.getElementById("moduleChatHistoryQuery").classList.contains("active")) {
    fillChatHistoryQuerySettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "magnet_import" && document.getElementById("moduleMagnetImport").classList.contains("active")) {
    fillMagnetImportSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "rex_widget_sync" && document.getElementById("moduleRexWidgetSync").classList.contains("active")) {
    fillRexWidgetSyncSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "nono_avatar_sync" && document.getElementById("moduleNonoAvatarSync").classList.contains("active")) {
    fillNonoAvatarSyncSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "word_cloud" && document.getElementById("moduleWordCloud").classList.contains("active")) {
    fillWordCloudSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "quote" && document.getElementById("moduleQuote").classList.contains("active")) {
    fillQuoteSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
  if (moduleId === "chat_games" && document.getElementById("moduleChatGames").classList.contains("active")) {
    fillChatGamesSettings(result.module, enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
  }
}

function showRedPacketDetail(module, notice = "") {
  const templates = Array.isArray(module.config?.templates) ? module.config.templates : [];
  const sendDelayMs = Number(module.config?.send_delay_ms || 0);
  const preClickMessages = Array.isArray(module.config?.pre_click_messages) ? module.config.pre_click_messages : [];
  const detail = document.getElementById("moduleRedPacketConfig");
  detail.innerHTML = `
    <div class="module-banner">
      <div class="module-banner-meta">
        <div class="banner-tags red-packet-summary">
          <span class="tag ${module.enabled ? "enabled" : "disabled"}">${module.enabled ? "模块已启用" : "模块未启用"}</span>
          <span class="tag">模板 ${templates.length} 个</span>
          <span class="tag">图片识别已停用</span>
          <span class="tag">ID 去重 48 小时</span>
          <span id="redPacketSaveState" class="hint">${escapeHtml(notice)}</span>
        </div>
      </div>
      <div class="module-actions">
        <button id="toggleModule" type="button" class="${module.enabled ? "" : "primary"}">${module.enabled ? "禁用" : "启用"}</button>
        <button id="addRedPacketTemplate" type="button">新增模板</button>
        <button id="saveRedPacketTemplates" type="button" class="primary">保存模板</button>
      </div>
    </div>
    <div class="workspace-layout">
      <div class="workspace-main">
        <section class="section-card">
          <div class="section-head">
            <div>
              <h3>发言与延迟策略</h3>
              <p class="hint">按钮模板首次点击不等待；开启“首次抢后自动发言”后：立即点击 → 随机发言 → 可选延迟 → 再次点击。未开启时延迟不生效。</p>
            </div>
          </div>
          <div class="red-packet-settings setting-form form-grid" aria-label="抢红包发送设置">
            <label class="field">
              <span>发送延迟</span>
              <span class="red-packet-delay-control">
                <input id="redPacketSendDelayMs" type="number" min="0" max="60000" step="100" value="${sendDelayMs}" aria-label="发送延迟（毫秒）">
                <small>ms</small>
              </span>
            </label>
            <label class="field wide-field">
              <span>自动发言候选</span>
              <span class="red-packet-message-control">
                <textarea id="redPacketPreClickMessages" rows="4" aria-describedby="redPacketPreClickMessagesHint" placeholder="手气不错&#10;感谢老板">${escapeHtml(preClickMessages.join("\n"))}</textarea>
                <small id="redPacketPreClickMessagesHint" class="hint">每行一条，首次点击后随机发送；开启延迟时，等待后再次点击。消息中的逗号会原样保留。</small>
              </span>
            </label>
          </div>
        </section>
        <section class="section-card">
          <div class="section-head">
            <div>
              <h3>红包与抽奖匹配模板</h3>
              <p class="hint">按模板匹配关键词、结构标记、口令定位或按钮文案，支持独立启停每条模板。</p>
            </div>
          </div>
          <div id="redPacketTemplates" class="template-list"></div>
        </section>
      </div>
      <aside class="workspace-aside">
        <section class="aside-card">
          <h4>执行策略</h4>
          <div class="gif-help">
            <span class="tag">同 ID 48 小时内不重复抢</span>
            <span class="tag">自己发出的红包自动跳过</span>
            <span class="tag">保存模板后实时生效</span>
          </div>
        </section>
      </aside>
    </div>
  `;
  const list = document.getElementById("redPacketTemplates");
  templates.forEach((template) => list.appendChild(redPacketTemplateForm(template)));
  if (!templates.length) {
    list.innerHTML = '<div class="empty-state">还没有模板。点击“新增模板”创建第一个红包或抽奖规则。</div>';
  }
  document.getElementById("toggleModule").addEventListener("click", async () => {
    try {
      const result = await putJson(`/api/modules/${module.id}`, { enabled: !module.enabled });
      await refreshModules();
      showRedPacketDetail(result.module, result.module.enabled ? "模块已启用并实时生效" : "模块已禁用并实时生效");
    } catch (error) {
      showToast(`切换模块状态失败：${error.message}`, "error");
    }
  });
  document.getElementById("addRedPacketTemplate").addEventListener("click", () => {
    const empty = list.querySelector(".empty-state");
    if (empty) empty.remove();
    const card = redPacketTemplateForm(newRedPacketTemplate());
    list.appendChild(card);
    markViewDirty("moduleRedPacket");
    window.uiStudio?.onTemplateAdded?.("moduleRedPacket", card);
  });
  const saveTemplatesButton = document.getElementById("saveRedPacketTemplates");
  saveTemplatesButton.addEventListener("click", () => {
    void withSaveFeedback(saveTemplatesButton, async () => {
      const templates = collectRedPacketTemplates();
      const messageInput = document.getElementById("redPacketPreClickMessages");
      const preClickMessages = splitRows(messageInput.value);
      if (templates.some((template) => template.send_message_before_click) && !preClickMessages.length) {
        messageInput.focus();
        throw new Error("已开启“首次抢后自动发言”，请至少配置一条首次抢后发言候选");
      }
      const payload = {
        config: {
          templates,
          send_delay_ms: Number(document.getElementById("redPacketSendDelayMs").value || 0),
          pre_click_messages: preClickMessages,
        },
      };
      const result = await putJson(`/api/modules/${module.id}`, payload);
      showRedPacketDetail(result.module, "已保存并实时生效");
      await refreshModules();
      return result;
    }, "红包模板已保存并实时生效").catch(() => {});
  });
  window.uiStudio?.onViewDataRendered?.("moduleRedPacket");
}

function newRedPacketTemplate() {
  return {
    id: `template_${Date.now()}`,
    name: "",
    enabled: true,
    trigger_keywords: ["红包"],
    id_markers: [],
    passphrase_markers: [],
    button_texts: [],
    send_message_before_click: false,
    delay_before_click: true,
  };
}

function redPacketTemplateForm(template) {
  const card = document.createElement("section");
  card.className = "template-card";
  card.dataset.templateId = template.id || `template_${Date.now()}`;
  card.innerHTML = `
    <div class="template-head red-packet-template-head">
      <div class="red-packet-template-options">
        <label class="inline-check"><input data-field="enabled" type="checkbox" ${template.enabled === false ? "" : "checked"}> 启用</label>
        <label class="inline-check"><input data-field="send_message_before_click" type="checkbox" ${template.send_message_before_click === true ? "checked" : ""}> 首次抢后自动发言</label>
        <label class="inline-check" title="仅在开启首次抢后自动发言时生效"><input data-field="delay_before_click" type="checkbox" ${template.delay_before_click !== false ? "checked" : ""}> 发言后延迟再抢</label>
      </div>
      <button class="danger" data-action="remove-template">删除</button>
    </div>
    <div class="template-fields">
      <label><span>模板名称</span><input data-field="name" type="text" value="${escapeAttr(template.name || "")}" placeholder="红包口令"></label>
      <label><span>触发关键词</span><textarea data-field="trigger_keywords" placeholder="红包&#10;抽奖">${escapeHtml((template.trigger_keywords || []).join("\n"))}</textarea></label>
      <label><span>ID/结构标记</span><textarea data-field="id_markers" placeholder="红包ID:&#10;【幸运红包】">${escapeHtml((template.id_markers || []).join("\n"))}</textarea></label>
      <label><span>口令定位标记</span><textarea data-field="passphrase_markers" placeholder="领取密令:&#10;发送下方口令领取：&#10;参与关键词：">${escapeHtml((template.passphrase_markers || []).join("\n"))}</textarea></label>
      <label><span>按钮文案</span><textarea data-field="button_texts" placeholder="抢红包&#10;立即领取">${escapeHtml((template.button_texts || []).join("\n"))}</textarea></label>
    </div>
  `;
  card.querySelector('[data-action="remove-template"]').addEventListener("click", () => {
    card.remove();
    const list = document.getElementById("redPacketTemplates");
    if (list && !list.querySelector(".template-card")) {
      list.innerHTML = '<div class="empty-state">还没有模板。点击“新增模板”创建第一个红包或抽奖规则。</div>';
    }
  });
  return card;
}

function collectRedPacketTemplates() {
  return Array.from(document.querySelectorAll("#redPacketTemplates .template-card")).map((card) => ({
    id: card.dataset.templateId,
    name: card.querySelector('[data-field="name"]').value.trim(),
    enabled: card.querySelector('[data-field="enabled"]').checked,
    send_message_before_click: card.querySelector('[data-field="send_message_before_click"]').checked,
    delay_before_click: card.querySelector('[data-field="delay_before_click"]').checked,
    trigger_keywords: splitLines(card.querySelector('[data-field="trigger_keywords"]').value),
    id_markers: splitLines(card.querySelector('[data-field="id_markers"]').value),
    passphrase_markers: splitLines(card.querySelector('[data-field="passphrase_markers"]').value),
    button_texts: splitLines(card.querySelector('[data-field="button_texts"]').value),
    passphrase: "",
  }));
}

function splitLines(value) {
  return value
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function splitRows(value) {
  return value
    .split(/\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function fillSendRedPacketSettings(settings) {
  const form = document.getElementById("sendRedPacketSettingsForm");
  if (!form) return;
  setFormValue(form, "id_length", settings.id_length || 6);
  setFormValue(form, "max_active_packets", settings.max_active_packets || 20);
  setFormValue(form, "min_packet_amount", settings.min_packet_amount || 2);
  setFormValue(form, "strict_min_packet_amount", settings.strict_min_packet_amount || 101);
  setFormLines(form, "strict_min_packet_group_ids", settings.strict_min_packet_group_ids || []);
  setFormValue(form, "state_store", settings.state_store || "runtime/data/send_red_packet_state.json");
  const list = document.getElementById("sendRedPacketTemplates");
  const templates = Array.isArray(settings.templates) ? settings.templates : [];
  list.innerHTML = "";
  templates.forEach((template) => list.appendChild(sendRedPacketTemplateForm(template)));
  if (!templates.length) {
    list.innerHTML = '<div class="empty-state">还没有发红包模板。点击“新增模板”创建第一种红包玩法。</div>';
  }
  const stateLabel = document.getElementById("sendRedPacketSaveState");
  if (stateLabel) {
    stateLabel.textContent = `当前活跃红包 ${Number(settings.active_packet_count || 0)} 个，模板 ${templates.length} 个。`;
  }
}

function newSendRedPacketTemplate() {
  return {
    id: `send_template_${Date.now()}`,
    name: "拼手气红包",
    type: "lucky_text",
    enabled: true,
    command_prefixes: ["红包", "/红包"],
    max_packet_count: 100,
  };
}

function addSendRedPacketTemplate() {
  const list = document.getElementById("sendRedPacketTemplates");
  const empty = list.querySelector(".empty-state");
  if (empty) empty.remove();
  const card = sendRedPacketTemplateForm(newSendRedPacketTemplate());
  list.appendChild(card);
  markViewDirty("moduleSendRedPacket");
  window.uiStudio?.onTemplateAdded?.("moduleSendRedPacket", card);
}

function sendRedPacketTemplateForm(template) {
  const card = document.createElement("section");
  card.className = "template-card";
  card.dataset.templateId = template.id || `send_template_${Date.now()}`;
  const templateType = template.type || "lucky_text";
  const commandFormat = templateType === "math_quiz" ? "/math 6666" : "红包 10000 10 哈哈哈";
  card.innerHTML = `
    <div class="template-head">
      <label class="inline-check"><input data-field="enabled" type="checkbox" ${template.enabled === false ? "" : "checked"}> 启用</label>
      <button class="danger" data-action="remove-send-red-packet-template">删除</button>
    </div>
    <div class="template-fields">
      <label><span>模板名称</span><input data-field="name" type="text" value="${escapeAttr(template.name || "")}" placeholder="拼手气红包"></label>
      <label><span>模板类型</span><select data-field="type"><option value="lucky_text">拼手气口令红包</option></select></label>
      <label><span>创建指令</span><textarea data-field="command_prefixes" rows="3" placeholder="红包&#10;/红包">${escapeHtml((template.command_prefixes || []).join("\n"))}</textarea></label>
      <label><span>单个红包最大数量</span><input data-field="max_packet_count" type="number" min="1" max="1000" step="1" value="${Number(template.max_packet_count || 100)}"></label>
      <label class="wide-field"><span>指令格式</span><input type="text" value="红包 10000 10 哈哈哈" disabled></label>
    </div>
  `;
  const typeSelect = card.querySelector('[data-field="type"]');
  if (typeSelect && !typeSelect.querySelector('option[value="math_quiz"]')) {
    typeSelect.append(new Option("趣味算术题", "math_quiz"));
  }
  if (typeSelect) typeSelect.value = templateType;
  const commandFormatInput = card.querySelector(".wide-field input");
  if (commandFormatInput) commandFormatInput.value = commandFormat;
  if (typeSelect) {
    typeSelect.addEventListener("change", () => {
      const input = card.querySelector(".wide-field input");
      if (input) input.value = typeSelect.value === "math_quiz" ? "/math 6666" : "红包 10000 10 哈哈哈";
    });
  }
  card.querySelector('[data-action="remove-send-red-packet-template"]').addEventListener("click", () => {
    card.remove();
    const list = document.getElementById("sendRedPacketTemplates");
    if (list && !list.querySelector(".template-card")) {
      list.innerHTML = '<div class="empty-state">还没有发红包模板。点击“新增模板”创建第一种红包玩法。</div>';
    }
  });
  return card;
}

function collectSendRedPacketTemplates() {
  return Array.from(document.querySelectorAll("#sendRedPacketTemplates .template-card")).map((card) => ({
    id: card.dataset.templateId,
    name: card.querySelector('[data-field="name"]').value.trim(),
    type: card.querySelector('[data-field="type"]').value,
    enabled: card.querySelector('[data-field="enabled"]').checked,
    command_prefixes: splitLines(card.querySelector('[data-field="command_prefixes"]').value),
    max_packet_count: Number(card.querySelector('[data-field="max_packet_count"]').value || 100),
  }));
}

function collectSendRedPacketSettings() {
  const form = document.getElementById("sendRedPacketSettingsForm");
  return {
    templates: collectSendRedPacketTemplates(),
    id_length: Number(form.elements.id_length.value || 6),
    max_active_packets: Number(form.elements.max_active_packets.value || 20),
    min_packet_amount: Number(form.elements.min_packet_amount.value || 2),
    strict_min_packet_amount: Number(form.elements.strict_min_packet_amount.value || 101),
    strict_min_packet_group_ids: splitLines(form.elements.strict_min_packet_group_ids.value),
    state_store: form.elements.state_store.value.trim() || "runtime/data/send_red_packet_state.json",
  };
}

async function saveSendRedPacketConfig() {
  const result = await putJson("/api/modules/send_red_packet", { config: collectSendRedPacketSettings() });
  const index = state.modules.findIndex((module) => module.id === "send_red_packet");
  if (index >= 0) state.modules[index] = result.module;
  document.getElementById("sendRedPacketSaveState").textContent = result.ok ? "已保存，后续发红包会使用新配置。" : "保存失败";
  fillSendRedPacketSettings(result.module.config || {});
  await refreshModules();
  return result;
}

async function refreshAi() {
  const data = await getJson("/api/ai");
  state.ai = data;
  fillProviderForm("reply_provider", data.providers.reply);
  fillProviderForm("image_provider", data.providers.image);
  fillReplySettings(data.reply || {});
  fillImageSettings(data.image || {});
  const replyKeyState = document.getElementById("replyKeyState");
  replyKeyState.textContent = data.providers.reply.has_api_key ? "已配置 Key" : "未配置 Key";
  replyKeyState.classList.toggle("configured", Boolean(data.providers.reply.has_api_key));
  const imageKeyState = document.getElementById("imageKeyState");
  imageKeyState.textContent = data.providers.image.has_api_key ? "已配置 Key" : "未配置 Key";
  imageKeyState.classList.toggle("configured", Boolean(data.providers.image.has_api_key));
  window.uiStudio?.onAiUpdated?.(data);
}

function fillProviderForm(providerName, provider) {
  const form = document.querySelector(`.service-form[data-provider="${providerName}"]`);
  const nextType = normalizeProviderType(providerName, provider.provider_type);
  const nextBaseUrl = provider.base_url || "";
  const connectionChanged = form.elements.provider_type.value !== nextType || form.elements.base_url.value !== nextBaseUrl;
  form.elements.name.value = provider.name || "";
  form.elements.provider_type.value = nextType;
  form.elements.base_url.value = nextBaseUrl;
  form.elements.api_key.value = "";
  resetSecretInput(form.elements.api_key);
  form.elements.model.value = provider.model || "";
  if (connectionChanged) {
    resetAiModelPicker(providerName);
  } else {
    renderAiModelPicker(providerName);
  }
}

function getAiModelPickerState(providerName) {
  if (!state.aiModelPickers[providerName]) {
    state.aiModelPickers[providerName] = {
      models: [],
      loading: false,
      open: false,
      query: "",
      error: "",
      fetched: false,
      reqSeq: 0,
    };
  }
  return state.aiModelPickers[providerName];
}

function resetAiModelPicker(providerName) {
  const picker = getAiModelPickerState(providerName);
  picker.reqSeq += 1;
  picker.models = [];
  picker.loading = false;
  picker.open = false;
  picker.query = "";
  picker.error = "";
  picker.fetched = false;
  const field = document.querySelector(`[data-model-picker="${providerName}"]`);
  const searchInput = field?.querySelector("[data-model-search]");
  if (searchInput) searchInput.value = "";
  renderAiModelPicker(providerName);
}

function initAiModelPickers() {
  document.querySelectorAll(".service-form[data-provider]").forEach((form) => {
    const providerName = form.dataset.provider;
    if (!providerName) return;
    form.addEventListener("submit", (event) => event.preventDefault());

    const field = form.querySelector(`[data-model-picker="${providerName}"]`);
    if (!field) return;
    const fetchBtn = field.querySelector("[data-fetch-models]");
    const toggleBtn = field.querySelector("[data-model-toggle]");
    const closeBtn = field.querySelector("[data-model-close]");
    const searchInput = field.querySelector("[data-model-search]");
    const listEl = field.querySelector("[data-model-list]");
    const modelInput = form.elements.model;

    fetchBtn?.addEventListener("click", () => {
      void fetchProviderModels(providerName);
    });

    toggleBtn?.addEventListener("click", () => {
      const picker = getAiModelPickerState(providerName);
      if (picker.loading) return;
      if (!picker.fetched || !picker.models.length) {
        void fetchProviderModels(providerName);
        return;
      }
      picker.open = !picker.open;
      renderAiModelPicker(providerName, { scrollSelected: picker.open });
    });

    closeBtn?.addEventListener("click", () => {
      const picker = getAiModelPickerState(providerName);
      picker.open = false;
      renderAiModelPicker(providerName);
    });

    searchInput?.addEventListener("input", () => {
      const picker = getAiModelPickerState(providerName);
      picker.query = searchInput.value;
      renderAiModelPicker(providerName);
    });

    searchInput?.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        const picker = getAiModelPickerState(providerName);
        picker.open = false;
        renderAiModelPicker(providerName);
        modelInput?.focus();
      } else if (event.key === "Enter") {
        event.preventDefault();
        const firstOption = listEl?.querySelector(".model-picker-option[data-model-id]");
        if (firstOption) {
          selectProviderModel(providerName, firstOption.dataset.modelId || "");
        }
      }
    });

    listEl?.addEventListener("click", (event) => {
      const option = event.target.closest(".model-picker-option[data-model-id]");
      if (!option) return;
      selectProviderModel(providerName, option.dataset.modelId || "");
    });

    modelInput?.addEventListener("input", () => {
      const picker = getAiModelPickerState(providerName);
      if (picker.open) {
        renderAiModelPicker(providerName);
      }
    });

    form.elements.provider_type?.addEventListener("change", () => {
      resetAiModelPicker(providerName);
    });
    form.elements.base_url?.addEventListener("change", () => {
      resetAiModelPicker(providerName);
    });

    renderAiModelPicker(providerName);
  });
}

function selectProviderModel(providerName, modelId) {
  const form = document.querySelector(`.service-form[data-provider="${providerName}"]`);
  const input = form?.elements?.model;
  if (!input || !modelId) return;
  const changed = input.value !== modelId;
  input.value = modelId;
  const picker = getAiModelPickerState(providerName);
  picker.open = false;
  renderAiModelPicker(providerName);
  if (changed) {
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  input.focus();
}

function filterProviderModels(models, rawQuery, currentModel) {
  const tokens = String(rawQuery || "")
    .trim()
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean);
  let matched = models;
  if (tokens.length) {
    matched = models.filter((item) => {
      const haystack = `${item.id || ""} ${item.display_name || ""} ${item.owned_by || ""}`.toLowerCase();
      return tokens.every((token) => haystack.includes(token));
    });
  }
  const active = String(currentModel || "").trim();
  if (!active || tokens.length) return matched;
  const selectedIndex = matched.findIndex((item) => item.id === active);
  if (selectedIndex <= 0) return matched;
  return [matched[selectedIndex], ...matched.slice(0, selectedIndex), ...matched.slice(selectedIndex + 1)];
}

function renderAiModelPicker(providerName, options = {}) {
  const form = document.querySelector(`.service-form[data-provider="${providerName}"]`);
  const field = form?.querySelector(`[data-model-picker="${providerName}"]`);
  if (!form || !field) return;

  const picker = getAiModelPickerState(providerName);
  const fetchBtn = field.querySelector("[data-fetch-models]");
  const toggleBtn = field.querySelector("[data-model-toggle]");
  const metaEl = field.querySelector("[data-model-meta]");
  const panel = field.querySelector("[data-model-panel]");
  const countEl = field.querySelector("[data-model-count]");
  const listEl = field.querySelector("[data-model-list]");

  if (fetchBtn) {
    fetchBtn.disabled = picker.loading;
    fetchBtn.textContent = picker.loading ? "拉取中..." : (picker.fetched ? "刷新模型" : "拉取模型");
  }
  if (toggleBtn) {
    toggleBtn.disabled = picker.loading;
    toggleBtn.classList.toggle("is-open", picker.open);
    toggleBtn.setAttribute("aria-expanded", String(picker.open));
    toggleBtn.title = picker.fetched
      ? (picker.open ? "收起模型列表" : `展开已拉取的 ${picker.models.length} 个模型`)
      : "点击拉取可选模型列表";
  }
  if (metaEl) {
    metaEl.classList.remove("is-error", "is-ready", "is-loading");
    if (picker.loading) {
      metaEl.textContent = "正在拉取模型列表…";
      metaEl.classList.add("is-loading");
    } else if (picker.error) {
      metaEl.textContent = picker.error;
      metaEl.classList.add("is-error");
    } else if (picker.fetched) {
      metaEl.textContent = `已拉取 ${picker.models.length} 个模型`;
      metaEl.classList.add("is-ready");
    } else {
      metaEl.textContent = "";
    }
  }
  if (!panel || !listEl) return;

  panel.classList.toggle("hidden", !picker.open);
  if (!picker.open) return;

  const currentModel = String(form.elements.model?.value || "").trim();
  const filtered = filterProviderModels(picker.models, picker.query, currentModel);
  if (countEl) {
    countEl.textContent = filtered.length === picker.models.length
      ? `共 ${picker.models.length} 个`
      : `${filtered.length} / ${picker.models.length}`;
  }

  if (!filtered.length) {
    listEl.innerHTML = '<div class="model-picker-empty">未匹配到相关模型，可直接在上方的输入框中手动填写。</div>';
    return;
  }

  listEl.innerHTML = filtered.map((item) => {
    const id = String(item.id || "");
    const displayName = item.display_name && item.display_name !== id ? String(item.display_name) : "";
    const owner = item.owned_by ? String(item.owned_by) : "";
    const selected = Boolean(currentModel && id === currentModel);
    return `
      <button type="button" class="model-picker-option${selected ? " is-selected" : ""}" role="option" aria-selected="${selected ? "true" : "false"}" data-model-id="${escapeAttr(id)}">
        <span class="model-picker-option-main">
          <span class="model-picker-option-id">${escapeHtml(id)}</span>
          ${displayName ? `<span class="model-picker-option-sub">${escapeHtml(displayName)}</span>` : ""}
        </span>
        <span class="model-picker-option-side">
          ${owner ? `<span class="model-picker-owner">${escapeHtml(owner)}</span>` : ""}
          ${selected ? '<span class="model-picker-check" aria-hidden="true">✓</span>' : ""}
        </span>
      </button>
    `;
  }).join("");

  if (options.scrollSelected) {
    const selectedEl = listEl.querySelector(".model-picker-option.is-selected");
    if (selectedEl) {
      selectedEl.scrollIntoView({ block: "nearest" });
    } else {
      listEl.scrollTop = 0;
    }
  }
}

async function fetchProviderModels(providerName) {
  const form = document.querySelector(`.service-form[data-provider="${providerName}"]`);
  if (!form) return;
  const picker = getAiModelPickerState(providerName);
  if (picker.loading) return;

  const seq = picker.reqSeq + 1;
  picker.reqSeq = seq;
  picker.loading = true;
  picker.error = "";
  renderAiModelPicker(providerName);

  const payload = {
    provider: providerName,
    provider_type: form.elements.provider_type.value,
    base_url: form.elements.base_url.value.trim(),
    api_key: form.elements.api_key.value.trim(),
  };
  if (providerName === "image_provider") {
    const replyForm = document.querySelector('.service-form[data-provider="reply_provider"]');
    if (replyForm) {
      payload.fallback_base_url = replyForm.elements.base_url.value.trim();
      payload.fallback_api_key = replyForm.elements.api_key.value.trim();
    }
  }

  try {
    const res = await postJson("/api/ai/models", payload);
    if (picker.reqSeq !== seq) return;
    picker.loading = false;
    if (res.ok && Array.isArray(res.models) && res.models.length) {
      picker.models = res.models;
      picker.fetched = true;
      picker.error = "";
      picker.query = "";
      picker.open = true;
      const field = form.querySelector(`[data-model-picker="${providerName}"]`);
      const searchInput = field?.querySelector("[data-model-search]");
      if (searchInput) searchInput.value = "";
      renderAiModelPicker(providerName, { scrollSelected: true });
      const panel = field?.querySelector("[data-model-panel]");
      panel?.scrollIntoView({ block: "nearest", behavior: "smooth" });
      showToast(`已拉取 ${res.models.length} 个可用模型`, "success");
    } else {
      picker.error = res.error || "未能拉取到可用模型，请检查配置或手动输入模型名";
      picker.open = false;
      renderAiModelPicker(providerName);
      showToast(picker.error, "error");
    }
  } catch (error) {
    if (picker.reqSeq !== seq) return;
    picker.loading = false;
    picker.error = error.message || "拉取模型列表失败";
    picker.open = false;
    renderAiModelPicker(providerName);
    showToast(picker.error, "error");
  } finally {
    if (picker.reqSeq === seq && picker.loading) {
      picker.loading = false;
      renderAiModelPicker(providerName);
    }
  }
}

function normalizeProviderType(providerName, providerType) {
  const normalized = String(providerType || "openai").trim().toLowerCase();
  if (
    providerName === "image_provider"
    && ["xai", "xai-compatible", "xai-imagine", "grok-imagine"].includes(normalized)
  ) {
    return "xai-imagine";
  }
  return normalized;
}

function initSecretInputs() {
  document.querySelectorAll("[data-secret-toggle]").forEach((button) => {
    button.addEventListener("mousedown", (event) => event.preventDefault());
    button.addEventListener("click", () => {
      const input = button.closest(".secret-input")?.querySelector("[data-secret-input]");
      if (!input) return;
      const visible = input.type === "text";
      input.dataset.pinned = visible ? "false" : "true";
      input.type = visible ? "password" : "text";
      button.textContent = visible ? "显示" : "隐藏";
      button.setAttribute("aria-pressed", String(!visible));
      input.focus();
    });
  });
}

function resetSecretInput(input) {
  if (!input) return;
  input.type = "password";
  input.dataset.pinned = "false";
  const button = input.closest(".secret-input")?.querySelector("[data-secret-toggle]");
  if (button) {
    button.textContent = "显示";
    button.setAttribute("aria-pressed", "false");
  }
}

function collectProviderForm(providerName) {
  const form = document.querySelector(`.service-form[data-provider="${providerName}"]`);
  const data = {
    name: form.elements.name.value.trim(),
    provider_type: form.elements.provider_type.value,
    base_url: form.elements.base_url.value.trim(),
    model: form.elements.model.value.trim(),
  };
  const apiKey = form.elements.api_key.value.trim();
  if (apiKey) data.api_key = apiKey;
  return data;
}

function fillReplySettings(settings) {
  const form = document.getElementById("replySettingsForm");
  if (!form) return;
  setFormValue(form, "system_prompt", settings.system_prompt || "");
  setFormLines(form, "command_prefixes", settings.command_prefixes);
  setFormLines(form, "wake_words", settings.wake_words);
  setFormLines(form, "reply_triggers", settings.reply_triggers);
  setFormValue(form, "context_limit", settings.context_limit ?? 6);
  setFormValue(form, "timeout_seconds", settings.timeout_seconds ?? 180);
  setFormValue(form, "max_tokens", settings.max_tokens ?? 25000);
  setFormValue(form, "reasoning_effort", settings.reasoning_effort || "none");
  setFormValue(form, "image_detail", settings.image_detail || "original");
  form.elements.web_search.checked = Boolean(settings.web_search);
  form.elements.reasoning_summary.checked = Boolean(settings.reasoning_summary);
  form.elements.message_info_enabled.checked = settings.message_info_enabled !== false;
  setFormLines(form, "message_info_command_prefixes", settings.message_info_command_prefixes || ["/msg"]);
  setFormValue(form, "settings_store", settings.settings_store || "runtime/data/ai_settings.json");
}

function collectReplySettings() {
  const form = document.getElementById("replySettingsForm");
  return {
    system_prompt: form.elements.system_prompt.value.trim(),
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    wake_words: splitLines(form.elements.wake_words.value),
    reply_triggers: splitLines(form.elements.reply_triggers.value),
    context_limit: Number(form.elements.context_limit.value || 0),
    timeout_seconds: Number(form.elements.timeout_seconds.value || 0),
    max_tokens: Number(form.elements.max_tokens.value || 0),
    reasoning_effort: form.elements.reasoning_effort.value,
    reasoning_summary: form.elements.reasoning_summary.checked,
    web_search: form.elements.web_search.checked,
    message_info_enabled: form.elements.message_info_enabled.checked,
    message_info_command_prefixes: splitLines(form.elements.message_info_command_prefixes.value),
    image_detail: form.elements.image_detail.value,
    settings_store: form.elements.settings_store.value.trim(),
  };
}

function fillImageSettings(settings) {
  const form = document.getElementById("imageSettingsForm");
  if (!form) return;
  const normalized = normalizeImageSettings(settings || {});
  state.imageSettingsBaseline = normalized;
  setFormLines(form, "command_prefixes", normalized.command_prefixes);
  setFormLines(form, "size_commands", normalized.size_commands);
  setFormLines(form, "ratio_commands", normalized.ratio_commands);
  setFormLines(form, "send_mode_commands", normalized.send_mode_commands);
  setFormLines(form, "model_commands", normalized.model_commands);
  setFormValue(form, "size", normalized.size);
  setFormValue(form, "ratio", normalized.ratio);
  setFormValue(form, "quality", normalized.quality);
  setFormValue(form, "send_mode", normalized.send_mode);
  setFormValue(form, "timeout_seconds", normalized.timeout_seconds);
  setFormValue(form, "output_dir", normalized.output_dir);
  setFormValue(form, "settings_store", normalized.settings_store);
}

function normalizeImageSettings(settings) {
  return {
    command_prefixes: Array.isArray(settings.command_prefixes) ? settings.command_prefixes : [],
    size_commands: Array.isArray(settings.size_commands) ? settings.size_commands : [],
    ratio_commands: Array.isArray(settings.ratio_commands) ? settings.ratio_commands : [],
    send_mode_commands: Array.isArray(settings.send_mode_commands) ? settings.send_mode_commands : [],
    model_commands: Array.isArray(settings.model_commands) ? settings.model_commands : [],
    size: settings.size || "1K",
    ratio: settings.ratio || "1:1",
    quality: settings.quality || "standard",
    send_mode: settings.send_mode || "auto",
    timeout_seconds: Number(settings.timeout_seconds ?? 120),
    output_dir: settings.output_dir || "runtime/data/generated_images",
    settings_store: settings.settings_store || "runtime/data/image_settings.json",
  };
}

function collectImageSettings(onlyDirty = false) {
  const form = document.getElementById("imageSettingsForm");
  const current = {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    size_commands: splitLines(form.elements.size_commands.value),
    ratio_commands: splitLines(form.elements.ratio_commands.value),
    send_mode_commands: splitLines(form.elements.send_mode_commands.value),
    model_commands: splitLines(form.elements.model_commands.value),
    size: form.elements.size.value,
    ratio: form.elements.ratio.value.trim(),
    quality: form.elements.quality.value,
    send_mode: form.elements.send_mode.value,
    timeout_seconds: Number(form.elements.timeout_seconds.value || 0),
    output_dir: form.elements.output_dir.value.trim(),
    settings_store: form.elements.settings_store.value.trim(),
  };
  if (!onlyDirty) return current;
  const baseline = state.imageSettingsBaseline || normalizeImageSettings({});
  return Object.fromEntries(
    Object.entries(current).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(baseline[key])),
  );
}

function fillGifSettings(settings) {
  const form = document.getElementById("gifSettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", settings.command_prefixes);
  setFormValue(form, "output_dir", settings.output_dir || "runtime/data/generated_gifs");
  setFormValue(form, "max_seconds", settings.max_seconds ?? 8);
  setFormValue(form, "fps", settings.fps ?? 12);
  setFormValue(form, "width", settings.width || "auto");
  setFormValue(form, "max_bytes", settings.max_bytes ?? 8388608);
}

function collectGifSettings() {
  const form = document.getElementById("gifSettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    output_dir: form.elements.output_dir.value.trim(),
    max_seconds: Number(form.elements.max_seconds.value || 0),
    fps: Number(form.elements.fps.value || 0),
    width: form.elements.width.value.trim() || "auto",
    max_bytes: Number(form.elements.max_bytes.value || 0),
  };
}

function setFormValue(form, name, value) {
  if (form.elements[name]) form.elements[name].value = value;
}

function setFormLines(form, name, value) {
  if (form.elements[name]) form.elements[name].value = Array.isArray(value) ? value.join("\n") : "";
}

async function saveAiServicesConfig() {
  const payload = {
    ai: {
      reply_provider: collectProviderForm("reply_provider"),
      image_provider: collectProviderForm("image_provider"),
    },
  };
  const result = await putJson("/api/ai", payload);
  document.getElementById("aiServiceSaveState").textContent = result.ok ? "已保存，后续 AI 请求会使用新的服务连接信息。" : "保存失败";
  await refreshAi();
  await refreshModules();
  return result;
}

async function saveAiReplyConfig() {
  const payload = {
    ai: {
      reply: collectReplySettings(),
    },
  };
  const result = await putJson("/api/ai", payload);
  document.getElementById("aiSaveState").textContent = result.ok ? "已保存，后续 AI 回复会使用新配置。" : "保存失败";
  await refreshAi();
  await refreshModules();
  return result;
}

async function saveAiImageConfig() {
  const payload = {
    ai: {
      image: collectImageSettings(true),
    },
  };
  const result = await putJson("/api/ai", payload);
  document.getElementById("imageSaveState").textContent = result.ok ? "已保存，后续 AI 生图会使用新配置。" : "保存失败";
  await refreshAi();
  await refreshModules();
  return result;
}

function fillDecryptSettings(settings) {
  const form = document.getElementById("decryptSettingsForm");
  if (!form) return;
  setFormValue(form, "timeout_seconds", settings.timeout_seconds || 120);
  setFormValue(form, "max_tokens", settings.max_tokens || 512);
  setFormValue(form, "image_detail", settings.image_detail || "original");
  setFormValue(form, "send_delay_ms", settings.send_delay_ms || 0);
  setFormValue(form, "state_store", settings.state_store || "runtime/data/ai_decrypt_claimed_ids.json");
  const list = document.getElementById("decryptTemplates");
  list.innerHTML = "";
  const templates = Array.isArray(settings.templates) ? settings.templates : [];
  templates.forEach((template) => list.appendChild(decryptTemplateForm(template)));
  if (!templates.length) {
    list.innerHTML = '<div class="empty-state">还没有解密模板。点击“新增模板”创建第一条解密规则。</div>';
  }
}

function newDecryptTemplate() {
  return {
    id: `decrypt_${Date.now()}`,
    name: "",
    enabled: true,
    trigger_keywords: ["解密红包"],
    id_markers: [],
    require_media: true,
    prompt: "",
  };
}

function addDecryptTemplate() {
  const list = document.getElementById("decryptTemplates");
  const empty = list.querySelector(".empty-state");
  if (empty) empty.remove();
  const card = decryptTemplateForm(newDecryptTemplate());
  list.appendChild(card);
  markViewDirty("moduleAiDecrypt");
  window.uiStudio?.onTemplateAdded?.("moduleAiDecrypt", card);
}

function decryptTemplateForm(template) {
  const card = document.createElement("section");
  card.className = "template-card";
  card.dataset.templateId = template.id || `decrypt_${Date.now()}`;
  card.dataset.templatePrompt = template.prompt || "";
  card.innerHTML = `
    <div class="template-head">
      <label class="inline-check"><input data-field="enabled" type="checkbox" ${template.enabled === false ? "" : "checked"}> 启用</label>
      <label class="inline-check"><input data-field="require_media" type="checkbox" ${template.require_media === false ? "" : "checked"}> 需要图片</label>
      <button class="danger" data-action="remove-decrypt-template">删除</button>
    </div>
    <div class="template-fields">
      <label><span>模板名称</span><input data-field="name" type="text" value="${escapeAttr(template.name || "")}" placeholder="九宫格骰子竞猜"></label>
      <label><span>触发关键词（全部命中）</span><textarea data-field="trigger_keywords" placeholder="九宫格骰子竞猜&#10;目标点数">${escapeHtml((template.trigger_keywords || []).join("\n"))}</textarea></label>
      <label><span>ID 标记</span><textarea data-field="id_markers" placeholder="红包ID:&#10;红包ID：">${escapeHtml((template.id_markers || []).join("\n"))}</textarea></label>
    </div>
  `;
  card.querySelector('[data-action="remove-decrypt-template"]').addEventListener("click", () => {
    card.remove();
    const list = document.getElementById("decryptTemplates");
    if (list && !list.querySelector(".template-card")) {
      list.innerHTML = '<div class="empty-state">还没有解密模板。点击“新增模板”创建第一条解密规则。</div>';
    }
  });
  return card;
}

function collectDecryptSettings() {
  const form = document.getElementById("decryptSettingsForm");
  return {
    timeout_seconds: Number(form.elements.timeout_seconds.value || 120),
    max_tokens: Number(form.elements.max_tokens.value || 512),
    image_detail: form.elements.image_detail.value,
    send_delay_ms: Number(form.elements.send_delay_ms.value || 0),
    state_store: form.elements.state_store.value.trim() || "runtime/data/ai_decrypt_claimed_ids.json",
    templates: Array.from(document.querySelectorAll("#decryptTemplates .template-card")).map((card) => ({
      id: card.dataset.templateId,
      name: card.querySelector('[data-field="name"]').value.trim(),
      enabled: card.querySelector('[data-field="enabled"]').checked,
      require_media: card.querySelector('[data-field="require_media"]').checked,
      trigger_keywords: splitRows(card.querySelector('[data-field="trigger_keywords"]').value),
      id_markers: splitRows(card.querySelector('[data-field="id_markers"]').value),
      prompt: card.dataset.templatePrompt || "",
    })),
  };
}

async function saveAiDecryptConfig() {
  const result = await putJson("/api/modules/ai_decrypt", { config: collectDecryptSettings() });
  const index = state.modules.findIndex((module) => module.id === "ai_decrypt");
  if (index >= 0) state.modules[index] = result.module;
  document.getElementById("decryptSaveState").textContent = result.ok ? "已保存，后续 AI 解密会使用新配置。" : "保存失败";
  fillDecryptSettings(result.module.config || {});
  await refreshModules();
  return result;
}

async function saveGifConfig() {
  const result = await putJson("/api/modules/gif", { config: collectGifSettings() });
  const index = state.modules.findIndex((module) => module.id === "gif");
  if (index >= 0) state.modules[index] = result.module;
  document.getElementById("gifSaveState").textContent = result.ok ? "已保存，后续 GIF 截取会使用新配置。" : "保存失败";
  fillGifSettings(result.module.config || {});
  await refreshModules();
  return result;
}

let deepReportPollTimer = null;

function fillDeepReportSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("deepReportSettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", config.command_prefixes || ["/report", "/深度报告", "深度报告"]);
  setFormValue(form, "default_days", config.default_days ?? 5);
  setFormValue(form, "default_limit", config.default_limit ?? 3000);
  setFormValue(form, "max_limit", config.max_limit ?? 10000);
  setFormValue(form, "min_required_messages", config.min_required_messages ?? 15);
  setFormValue(form, "default_delivery", config.default_delivery || "saved_messages");
  setFormValue(form, "max_saved_reports", config.max_saved_reports ?? 100);
  form.elements.delete_command.checked = config.delete_command !== false;
  setFormValue(form, "model", config.model || "");
  setFormValue(form, "timeout_seconds", config.timeout_seconds ?? 240);
  setFormValue(form, "max_tokens", config.max_tokens ?? 24000);
  setFormValue(form, "admin_base_url", config.admin_base_url || "");
  const stateTag = document.getElementById("deepReportModuleState");
  if (stateTag) {
    stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  const saveState = document.getElementById("deepReportSaveState");
  if (saveState) {
    saveState.textContent = notice || "保存后新的深度报告指令与生成任务会实时生效。";
  }
}

function collectDeepReportSettings() {
  const form = document.getElementById("deepReportSettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    default_days: Number(form.elements.default_days.value || 5),
    default_limit: Number(form.elements.default_limit.value || 3000),
    max_limit: Number(form.elements.max_limit.value || 10000),
    min_required_messages: Number(form.elements.min_required_messages.value || 15),
    default_delivery: form.elements.default_delivery.value || "saved_messages",
    max_saved_reports: Number(form.elements.max_saved_reports.value || 100),
    delete_command: Boolean(form.elements.delete_command.checked),
    model: form.elements.model.value.trim(),
    timeout_seconds: Number(form.elements.timeout_seconds.value || 240),
    max_tokens: Number(form.elements.max_tokens.value || 24000),
    admin_base_url: form.elements.admin_base_url.value.trim(),
  };
}

async function saveDeepReportConfig() {
  const result = await putJson("/api/modules/deep_report", { config: collectDeepReportSettings() });
  const index = state.modules.findIndex((module) => module.id === "deep_report");
  if (index >= 0) state.modules[index] = result.module;
  fillDeepReportSettings(result.module, result.ok ? "已保存，后续深度报告会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function initDeepReportControls() {
  const genForm = document.getElementById("deepReportGenerateForm");
  const modeSelect = document.getElementById("deepReportModeSelect");
  const scopeSelect = document.getElementById("deepReportScopeSelect");
  const chatSelect = document.getElementById("deepReportChatSelect");
  const memberSelect = document.getElementById("deepReportMemberSelect");
  const targetInput = document.getElementById("deepReportTargetInput");
  const reloadMembersBtn = document.getElementById("deepReportReloadMembers");
  const refreshListBtn = document.getElementById("deepReportRefreshList");
  const reportList = document.getElementById("deepReportList");

  const syncModeUi = () => {
    const isMember = modeSelect && modeSelect.value === "member";
    const pickerField = document.getElementById("deepReportMemberPickerField");
    const targetField = document.getElementById("deepReportTargetInputField");
    if (pickerField) pickerField.classList.toggle("is-hidden", !isMember);
    if (targetField) targetField.classList.toggle("is-hidden", !isMember);
    if (isMember && chatSelect && chatSelect.value) {
      void loadDeepReportMembers(chatSelect.value);
    }
  };

  const syncScopeUi = () => {
    const scope = scopeSelect ? scopeSelect.value : "duration";
    const daysField = document.getElementById("deepReportDaysField");
    if (daysField) daysField.classList.toggle("is-hidden", scope !== "duration");
  };

  if (modeSelect) modeSelect.addEventListener("change", syncModeUi);
  if (scopeSelect) scopeSelect.addEventListener("change", syncScopeUi);
  if (chatSelect) {
    chatSelect.addEventListener("change", () => {
      if (modeSelect && modeSelect.value === "member" && chatSelect.value) {
        void loadDeepReportMembers(chatSelect.value);
      }
    });
  }
  if (memberSelect && targetInput) {
    memberSelect.addEventListener("change", () => {
      if (memberSelect.value) targetInput.value = memberSelect.value;
    });
  }
  if (reloadMembersBtn && chatSelect) {
    reloadMembersBtn.addEventListener("click", () => {
      if (chatSelect.value) void loadDeepReportMembers(chatSelect.value);
    });
  }
  if (refreshListBtn) {
    refreshListBtn.addEventListener("click", () => {
      void refreshDeepReports();
    });
  }
  if (genForm) {
    genForm.addEventListener("submit", (event) => {
      event.preventDefault();
      void submitDeepReportGenerate();
    });
  }
  if (reportList) {
    reportList.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-dr-action]");
      if (!btn) return;
      const action = btn.dataset.drAction;
      const reportId = btn.dataset.reportId;
      if (!reportId) return;
      if (action === "resend") {
        void resendDeepReportItem(reportId, btn);
      } else if (action === "delete") {
        void deleteDeepReportItem(reportId, btn);
      }
    });
  }
  syncModeUi();
  syncScopeUi();
}

async function refreshDeepReportWorkspace() {
  populateDeepReportChatOptions();
  await refreshDeepReports();
}

function populateDeepReportChatOptions() {
  const select = document.getElementById("deepReportChatSelect");
  if (!select) return;
  const prev = select.value;
  const tg = (state.settings && state.settings.telegram) || {};
  const groups = Array.isArray(tg.monitored_groups) ? tg.monitored_groups : [];
  const metaMap = tg.monitored_group_meta || {};
  if (!groups.length) {
    select.innerHTML = '<option value="">尚未配置监听群聊（请先到「系统配置」添加群组）</option>';
    return;
  }
  select.innerHTML = groups
    .map((gid) => {
      const key = String(gid);
      const meta = metaMap[key] || {};
      const title = meta.title ? `${meta.title} (${key})` : key;
      return `<option value="${escapeHtml(key)}">${escapeHtml(title)}</option>`;
    })
    .join("");
  if (prev && groups.map(String).includes(prev)) {
    select.value = prev;
  }
  const modeSelect = document.getElementById("deepReportModeSelect");
  if (modeSelect && modeSelect.value === "member" && select.value) {
    void loadDeepReportMembers(select.value);
  }
}

async function loadDeepReportMembers(chatId) {
  const select = document.getElementById("deepReportMemberSelect");
  if (!select || !chatId) return;
  const form = document.getElementById("deepReportGenerateForm");
  const days = form && form.elements.days ? Number(form.elements.days.value || 7) : 7;
  select.innerHTML = '<option value="">正在加载该群活跃成员…</option>';
  try {
    const data = await getJson(
      `/api/modules/deep_report/members?chat_id=${encodeURIComponent(chatId)}&days=${encodeURIComponent(Math.max(days, 7))}`
    );
    const members = Array.isArray(data.members) ? data.members : [];
    if (!members.length) {
      select.innerHTML = '<option value="">本地归档暂无成员记录（可在右侧手动输入 @用户名）</option>';
      return;
    }
    select.innerHTML = [
      '<option value="">— 选择活跃成员（自动填入右侧）—</option>',
      ...members.map((item) => {
        const ref = item.username ? `@${item.username}` : String(item.sender_id);
        const text = `${item.label}${item.username ? ` (@${item.username})` : ""} · ${item.count} 条`;
        return `<option value="${escapeHtml(ref)}">${escapeHtml(text)}</option>`;
      }),
    ].join("");
  } catch (error) {
    select.innerHTML = '<option value="">加载成员失败，可手动输入 @用户名 或 ID</option>';
  }
}

async function submitDeepReportGenerate() {
  const form = document.getElementById("deepReportGenerateForm");
  const btn = document.getElementById("deepReportGenerateBtn");
  const stateEl = document.getElementById("deepReportGenerateState");
  if (!form || !btn) return;
  const chatId = form.elements.chat_id.value.trim();
  const mode = form.elements.mode.value;
  const targetRef = form.elements.target_ref ? form.elements.target_ref.value.trim() : "";
  if (!chatId) {
    showToast("请先选择目标群聊", "error");
    return;
  }
  if (mode === "member" && !targetRef) {
    showToast("群友深度档案模式请选择或输入目标成员", "error");
    return;
  }
  btn.disabled = true;
  if (stateEl) stateEl.textContent = "正在提交深度报告生成任务……";
  try {
    const payload = {
      chat_id: chatId,
      mode,
      target_ref: targetRef,
      scope_kind: form.elements.scope_kind.value,
      days: Number(form.elements.days.value || 5),
      limit: Number(form.elements.limit.value || 5000),
      question: form.elements.question.value.trim(),
      delivery: form.elements.delivery.value,
    };
    const result = await postJson("/api/modules/deep_report/generate", payload);
    if (!result.ok) {
      throw new Error(result.error || "任务启动失败");
    }
    showToast("深度报告任务已启动，正在后台分析");
    if (stateEl) stateEl.textContent = "任务已启动，下方将实时显示进度，完成后自动出现在历史报告中心。";
    await refreshDeepReports();
  } catch (error) {
    showToast(error.message || "任务启动失败", "error");
    if (stateEl) stateEl.textContent = `启动失败：${error.message || "未知错误"}`;
  } finally {
    btn.disabled = false;
  }
}

async function refreshDeepReports() {
  try {
    const data = await getJson("/api/modules/deep_report/reports?limit=100");
    renderDeepReportJobs(Array.isArray(data.jobs) ? data.jobs : []);
    renderDeepReportList(Array.isArray(data.reports) ? data.reports : []);
    const hasRunning = (data.jobs || []).some((job) => job.status === "running" || job.status === "queued");
    scheduleDeepReportPoll(hasRunning);
  } catch (error) {
    scheduleDeepReportPoll(false);
  }
}

function scheduleDeepReportPoll(active) {
  if (deepReportPollTimer) {
    clearTimeout(deepReportPollTimer);
    deepReportPollTimer = null;
  }
  const view = document.getElementById("moduleDeepReport");
  if (!active || !view || !view.classList.contains("active")) return;
  deepReportPollTimer = setTimeout(() => {
    void refreshDeepReports();
  }, 2500);
}

function renderDeepReportJobs(jobs) {
  const host = document.getElementById("deepReportJobsList");
  if (!host) return;
  const visible = jobs.slice(0, 5);
  if (!visible.length) {
    host.classList.add("is-hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("is-hidden");
  host.innerHTML = visible
    .map((job) => {
      const statusLabel = {
        running: "分析中",
        queued: "排队中",
        completed: "已完成",
        failed: "失败",
      }[job.status] || job.status;
      const modeTag = job.mode === "member" ? `群友档案 ${job.target_ref || ""}` : "全群复盘";
      const pct = Math.max(0, Math.min(100, Number(job.progress_pct || 0)));
      const previewLink =
        job.status === "completed" && job.report_id
          ? `<a class="ghost-btn" href="/reports/${encodeURIComponent(job.report_id)}" target="_blank" rel="noopener noreferrer">立即查看报告 ↗</a>`
          : "";
      return `
        <div class="dr-job-item">
          <div class="dr-job-head">
            <strong>${escapeHtml(job.chat_title || String(job.chat_id))} · ${escapeHtml(modeTag)} (${escapeHtml(job.scope_label || "")})</strong>
            <span class="tag ${job.status === "completed" ? "enabled" : job.status === "failed" ? "disabled" : ""}">${escapeHtml(statusLabel)} ${pct}%</span>
          </div>
          <div class="dr-progress-track"><div class="dr-progress-fill" style="width:${pct}%"></div></div>
          <div class="dr-job-head">
            <span class="hint">${escapeHtml(job.message || job.phase || "")}</span>
            ${previewLink}
          </div>
        </div>
      `;
    })
    .join("");
}

function renderDeepReportList(reports) {
  const host = document.getElementById("deepReportList");
  if (!host) return;
  if (!reports.length) {
    host.innerHTML = '<div class="dr-empty">暂无已生成的深度报告。可在上方表单一键生成，或在群里发送 /report 触发。</div>';
    return;
  }
  host.innerHTML = reports
    .map((item) => {
      const rid = String(item.report_id || "");
      const modeLabel = item.mode === "member" ? "群友档案" : "群聊复盘";
      const forensicTag = item.forensic_mode ? '<span class="tag enabled">法庭复盘</span>' : "";
      const sizeKb = item.size_bytes ? `${Math.max(1, Math.round(item.size_bytes / 1024))} KB` : "";
      const metaBits = [
        item.chat_title || String(item.chat_id || ""),
        item.time_span || item.scope_label || "",
        item.total_messages ? `${Number(item.total_messages).toLocaleString()} 条消息` : "",
        item.model ? `模型 ${item.model}` : "",
        item.elapsed_seconds ? `${item.elapsed_seconds}s` : "",
        sizeKb,
        item.created_at || "",
      ].filter(Boolean);
      return `
        <article class="dr-report-card">
          <div class="dr-report-top">
            <h4 class="dr-report-title">${escapeHtml(item.title || rid)}</h4>
            <div class="dr-report-badges">
              <span class="tag">${escapeHtml(modeLabel)}</span>
              ${forensicTag}
            </div>
          </div>
          ${item.verdict ? `<p class="dr-report-verdict">${escapeHtml(item.verdict)}</p>` : ""}
          <div class="dr-report-meta">${metaBits.map((b) => `<span>${escapeHtml(b)}</span>`).join("")}</div>
          <div class="dr-report-actions">
            <a class="ghost-btn" href="/reports/${encodeURIComponent(rid)}" target="_blank" rel="noopener noreferrer">在线预览 ↗</a>
            <a class="ghost-btn" href="/reports/${encodeURIComponent(rid)}?download=1">下载离线 HTML</a>
            <button type="button" class="ghost-btn" data-dr-action="resend" data-report-id="${escapeHtml(rid)}">推送收藏夹</button>
            <button type="button" class="ghost-btn danger-btn" data-dr-action="delete" data-report-id="${escapeHtml(rid)}">删除</button>
          </div>
        </article>
      `;
    })
    .join("");
}

async function resendDeepReportItem(reportId, btn) {
  btn.disabled = true;
  try {
    const res = await postJson(`/api/modules/deep_report/reports/${encodeURIComponent(reportId)}/resend`, {
      delivery: "saved_messages",
    });
    if (!res.ok) throw new Error(res.error || "推送失败");
    showToast("已重新推送离线 HTML 报告到收藏夹");
  } catch (error) {
    showToast(error.message || "推送失败", "error");
  } finally {
    btn.disabled = false;
  }
}

async function deleteDeepReportItem(reportId, btn) {
  if (!window.confirm("确定永久删除这份深度报告吗？")) return;
  btn.disabled = true;
  try {
    const res = await postJson(`/api/modules/deep_report/reports/${encodeURIComponent(reportId)}/delete`, {});
    if (!res.ok) throw new Error(res.error || "删除失败");
    showToast("报告已删除");
    await refreshDeepReports();
  } catch (error) {
    showToast(error.message || "删除失败", "error");
    btn.disabled = false;
  }
}

function fillChatSummarySettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("chatSummarySettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", config.command_prefixes || ["/sum", "/zj", "总结", "分析"]);
  setFormValue(form, "default_limit", config.default_limit ?? 200);
  setFormValue(form, "min_limit", config.min_limit ?? 10);
  setFormValue(form, "max_limit", config.max_limit ?? 2000);
  setFormValue(form, "min_required_messages", config.min_required_messages ?? 3);
  form.elements.delete_command.checked = config.delete_command !== false;
  setFormValue(form, "model", config.model || "");
  setFormValue(form, "timeout_seconds", config.timeout_seconds ?? 180);
  setFormValue(form, "max_tokens", config.max_tokens ?? 4000);
  setFormValue(form, "system_prompt", config.system_prompt || "");
  const stateTag = document.getElementById("chatSummaryModuleState");
  if (stateTag) {
    stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  const saveState = document.getElementById("chatSummarySaveState");
  if (saveState) {
    saveState.textContent = notice || "保存后新的群聊分析指令会实时生效。";
  }
}

function collectChatSummarySettings() {
  const form = document.getElementById("chatSummarySettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    default_limit: Number(form.elements.default_limit.value || 200),
    min_limit: Number(form.elements.min_limit.value || 10),
    max_limit: Number(form.elements.max_limit.value || 2000),
    min_required_messages: Number(form.elements.min_required_messages.value || 3),
    delete_command: Boolean(form.elements.delete_command.checked),
    model: form.elements.model.value.trim(),
    timeout_seconds: Number(form.elements.timeout_seconds.value || 180),
    max_tokens: Number(form.elements.max_tokens.value || 4000),
    system_prompt: form.elements.system_prompt.value.trim(),
  };
}

async function saveChatSummaryConfig() {
  const result = await putJson("/api/modules/chat_summary", { config: collectChatSummarySettings() });
  const index = state.modules.findIndex((module) => module.id === "chat_summary");
  if (index >= 0) state.modules[index] = result.module;
  fillChatSummarySettings(result.module, result.ok ? "已保存，后续群聊分析会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function fillUserProfileSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("userProfileSettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", config.command_prefixes || ["/profile", "/fx", ".fx", "画像", "用户画像"]);
  setFormValue(form, "default_sample_size", config.default_sample_size ?? 40);
  setFormValue(form, "min_sample_size", config.min_sample_size ?? 10);
  setFormValue(form, "max_sample_size", config.max_sample_size ?? 2000);
  setFormValue(form, "min_required_samples", config.min_required_samples ?? 8);
  setFormValue(form, "timeout_seconds", config.timeout_seconds ?? 180);
  setFormValue(form, "max_tokens", config.max_tokens ?? 4000);
  setFormValue(form, "style_prompt", config.style_prompt || "");
  const stateTag = document.getElementById("userProfileModuleState");
  stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
  stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  document.getElementById("userProfileSaveState").textContent = notice || "保存后新的画像命令会实时使用新配置。";
}

function collectUserProfileSettings() {
  const form = document.getElementById("userProfileSettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    default_sample_size: Number(form.elements.default_sample_size.value || 40),
    min_sample_size: Number(form.elements.min_sample_size.value || 10),
    max_sample_size: Number(form.elements.max_sample_size.value || 2000),
    min_required_samples: Number(form.elements.min_required_samples.value || 8),
    timeout_seconds: Number(form.elements.timeout_seconds.value || 180),
    max_tokens: Number(form.elements.max_tokens.value || 4000),
    style_prompt: form.elements.style_prompt.value.trim(),
  };
}

async function saveUserProfileConfig() {
  const result = await putJson("/api/modules/user_profile", { config: collectUserProfileSettings() });
  const index = state.modules.findIndex((module) => module.id === "user_profile");
  if (index >= 0) state.modules[index] = result.module;
  fillUserProfileSettings(result.module, result.ok ? "已保存，后续画像会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function fillWordCloudSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("wordCloudSettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", config.command_prefixes || ["cy", "/cy"]);
  setFormValue(form, "default_limit", config.default_limit ?? 1000);
  setFormValue(form, "min_limit", config.min_limit ?? 50);
  setFormValue(form, "max_limit", config.max_limit ?? 2000);
  setFormValue(form, "width", config.width ?? 900);
  setFormValue(form, "height", config.height ?? 640);
  setFormValue(form, "output_dir", config.output_dir || "runtime/data/generated_word_clouds");
  setFormLines(form, "ignore_command_prefixes", config.ignore_command_prefixes || ["/", ".", ","]);
  setFormLines(form, "stop_words", config.stop_words || []);
  form.elements.delete_command.checked = config.delete_command !== false;
  document.getElementById("wordCloudModuleState").textContent = module.enabled ? "模块已启用" : "模块未启用";
  document.getElementById("wordCloudModuleState").className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  document.getElementById("wordCloudSaveState").textContent = notice || "保存后新的词云命令会实时使用新配置。";
}

function collectWordCloudSettings() {
  const form = document.getElementById("wordCloudSettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    default_limit: Number(form.elements.default_limit.value || 1000),
    min_limit: Number(form.elements.min_limit.value || 50),
    max_limit: Number(form.elements.max_limit.value || 2000),
    width: Number(form.elements.width.value || 900),
    height: Number(form.elements.height.value || 640),
    output_dir: form.elements.output_dir.value.trim() || "runtime/data/generated_word_clouds",
    ignore_command_prefixes: splitRows(form.elements.ignore_command_prefixes.value),
    stop_words: splitLines(form.elements.stop_words.value),
    delete_command: form.elements.delete_command.checked,
  };
}

async function saveWordCloudConfig() {
  const result = await putJson("/api/modules/word_cloud", { config: collectWordCloudSettings() });
  const index = state.modules.findIndex((module) => module.id === "word_cloud");
  if (index >= 0) state.modules[index] = result.module;
  fillWordCloudSettings(result.module, result.ok ? "已保存，后续词云命令会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function fillQuoteSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("quoteSettingsForm");
  if (!form) return;
  setFormLines(form, "command_prefixes", config.command_prefixes || ["/q", "语录"]);
  setFormValue(form, "api_url", config.api_url || "");
  setFormValue(form, "sticker_set_short_name", config.sticker_set_short_name || "");
  setFormValue(form, "background_color", config.background_color || "#1b1429");
  setFormValue(form, "max_messages", config.max_messages ?? 5);
  setFormValue(form, "width", config.width ?? 512);
  setFormValue(form, "height", config.height ?? 768);
  setFormValue(form, "scale", config.scale ?? 2);
  setFormValue(form, "emoji_brand", config.emoji_brand || "apple");
  setFormValue(form, "timeout_seconds", config.timeout_seconds ?? 60);
  setFormValue(form, "tmp_dir", config.tmp_dir || "runtime/tmp");
  const stateTag = document.getElementById("quoteModuleState");
  if (stateTag) {
    stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  document.getElementById("quoteSaveState").textContent = notice || "保存后新的语录命令会实时使用新配置。";
}

function collectQuoteSettings() {
  const form = document.getElementById("quoteSettingsForm");
  return {
    command_prefixes: splitLines(form.elements.command_prefixes.value),
    api_url: form.elements.api_url.value.trim(),
    sticker_set_short_name: form.elements.sticker_set_short_name.value.trim(),
    background_color: form.elements.background_color.value.trim() || "#1b1429",
    max_messages: Number(form.elements.max_messages.value || 5),
    width: Number(form.elements.width.value || 512),
    height: Number(form.elements.height.value || 768),
    scale: Number(form.elements.scale.value || 2),
    emoji_brand: form.elements.emoji_brand.value.trim() || "apple",
    timeout_seconds: Number(form.elements.timeout_seconds.value || 60),
    tmp_dir: form.elements.tmp_dir.value.trim() || "runtime/tmp",
  };
}

async function saveQuoteConfig() {
  const result = await putJson("/api/modules/quote", { config: collectQuoteSettings() });
  const index = state.modules.findIndex((module) => module.id === "quote");
  if (index >= 0) state.modules[index] = result.module;
  fillQuoteSettings(result.module, result.ok ? "已保存，后续语录命令会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function fillChatGamesSettings(module, notice = "") {
  const config = module.config || {};
  const lucky = config.lucky_word || {};
  const emoji = config.emoji_riddle || {};
  const decode = config.garbled_decode || {};
  const form = document.getElementById("chatGamesSettingsForm");
  if (!form) return;

  setFormValue(form, "state_store", config.state_store || "runtime/data/chat_games_state.json");
  setFormValue(form, "output_dir", config.output_dir || "runtime/data/generated_chat_games");

  form.elements.lucky_enabled.checked = lucky.enabled !== false;
  setFormLines(form, "lucky_words", lucky.words || []);
  setFormValue(form, "lucky_reward_text", lucky.reward_text || "+100");
  setFormValue(form, "lucky_daily_limit_per_chat", lucky.daily_limit_per_chat ?? 1);
  setFormValue(form, "lucky_per_user_daily_limit", lucky.per_user_daily_limit ?? 1);
  setFormValue(form, "lucky_min_message_length", lucky.min_message_length ?? 2);
  setFormLines(form, "lucky_ignore_command_prefixes", lucky.ignore_command_prefixes || ["/", ".", ",", "+"]);

  form.elements.emoji_enabled.checked = emoji.enabled !== false;
  setFormLines(form, "emoji_command_prefixes", emoji.command_prefixes || ["/emoji", "/emojiriddle", "图谜"]);
  setFormValue(form, "emoji_duration_seconds", emoji.duration_seconds ?? 20);
  setFormValue(form, "emoji_reward_text", emoji.reward_text || "+100");
  setFormValue(form, "emoji_winner_policy", emoji.winner_policy || "first");
  form.elements.emoji_announce_answer.checked = emoji.announce_answer !== false;
  form.elements.emoji_delete_command.checked = emoji.delete_command !== false;
  setFormValue(form, "emoji_items", formatEmojiItems(emoji.items || []));

  form.elements.decode_enabled.checked = decode.enabled !== false;
  setFormLines(form, "decode_command_prefixes", decode.command_prefixes || ["/decode", "/garble", "乱码"]);
  setFormValue(form, "decode_duration_seconds", decode.duration_seconds ?? 25);
  setFormValue(form, "decode_reward_text", decode.reward_text || "+100");
  setFormValue(form, "decode_winner_policy", decode.winner_policy || "first");
  form.elements.decode_announce_answer.checked = decode.announce_answer !== false;
  form.elements.decode_delete_command.checked = decode.delete_command !== false;
  setFormLines(form, "decode_phrases", decode.phrases || []);

  const stateTag = document.getElementById("chatGamesModuleState");
  if (stateTag) {
    stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  document.getElementById("chatGamesSaveState").textContent = notice || "保存后新的小游戏请求会实时使用新配置。";
}

function formatEmojiItems(items) {
  if (!Array.isArray(items)) return "";
  return items
    .map((item) => {
      const answers = Array.isArray(item.answers) ? item.answers.join(",") : "";
      return [item.clue || "", answers, item.hint || ""].map((value) => String(value).trim()).join(" | ").replace(/\s+\|\s+$/, "");
    })
    .filter((line) => line.trim())
    .join("\n");
}

function parseEmojiItems(value) {
  return value
    .split(/\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split("|").map((part) => part.trim());
      const clue = parts[0] || "";
      const answers = (parts[1] || "")
        .split(/[,，、/]/)
        .map((answer) => answer.trim())
        .filter(Boolean);
      return { clue, answers, hint: parts.slice(2).join(" | ").trim() };
    })
    .filter((item) => item.clue && item.answers.length);
}

function collectChatGamesSettings() {
  const form = document.getElementById("chatGamesSettingsForm");
  return {
    state_store: form.elements.state_store.value.trim() || "runtime/data/chat_games_state.json",
    output_dir: form.elements.output_dir.value.trim() || "runtime/data/generated_chat_games",
    lucky_word: {
      enabled: form.elements.lucky_enabled.checked,
      words: splitLines(form.elements.lucky_words.value),
      reward_text: form.elements.lucky_reward_text.value.trim() || "+100",
      daily_limit_per_chat: Number(form.elements.lucky_daily_limit_per_chat.value || 1),
      per_user_daily_limit: Number(form.elements.lucky_per_user_daily_limit.value || 1),
      ignore_command_prefixes: splitRows(form.elements.lucky_ignore_command_prefixes.value),
      min_message_length: Number(form.elements.lucky_min_message_length.value || 2),
    },
    emoji_riddle: {
      enabled: form.elements.emoji_enabled.checked,
      command_prefixes: splitLines(form.elements.emoji_command_prefixes.value),
      duration_seconds: Number(form.elements.emoji_duration_seconds.value || 20),
      reward_text: form.elements.emoji_reward_text.value.trim() || "+100",
      winner_policy: form.elements.emoji_winner_policy.value,
      announce_answer: form.elements.emoji_announce_answer.checked,
      delete_command: form.elements.emoji_delete_command.checked,
      items: parseEmojiItems(form.elements.emoji_items.value),
    },
    garbled_decode: {
      enabled: form.elements.decode_enabled.checked,
      command_prefixes: splitLines(form.elements.decode_command_prefixes.value),
      duration_seconds: Number(form.elements.decode_duration_seconds.value || 25),
      reward_text: form.elements.decode_reward_text.value.trim() || "+100",
      winner_policy: form.elements.decode_winner_policy.value,
      announce_answer: form.elements.decode_announce_answer.checked,
      delete_command: form.elements.decode_delete_command.checked,
      phrases: splitRows(form.elements.decode_phrases.value),
    },
  };
}

async function saveChatGamesConfig() {
  const result = await putJson("/api/modules/chat_games", { config: collectChatGamesSettings() });
  const index = state.modules.findIndex((module) => module.id === "chat_games");
  if (index >= 0) state.modules[index] = result.module;
  fillChatGamesSettings(result.module, result.ok ? "已保存，后续小游戏会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

function fillAutoForwardSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("autoForwardSettingsForm");
  setFormValue(form, "command_prefixes", (config.command_prefixes || [",re"]).join("\n"));
  setFormValue(form, "copy_text_command_prefixes", (config.copy_text_command_prefixes || [",copy"]).join("\n"));
  setFormValue(form, "quote_command_prefixes", (config.quote_command_prefixes || [",quote"]).join("\n"));
  setFormValue(form, "link_command_prefixes", (config.link_command_prefixes || [",link"]).join("\n"));
  form.elements.delete_command.checked = config.delete_command !== false;
  document.getElementById("autoForwardModuleState").textContent = module.enabled ? "模块已启用" : "模块未启用";
  document.getElementById("autoForwardModuleState").className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  document.getElementById("autoForwardSaveState").textContent = notice || "保存后新的转发命令会实时使用新配置。";
}

function collectAutoForwardSettings() {
  const form = document.getElementById("autoForwardSettingsForm");
  return {
    command_prefixes: splitRows(form.elements.command_prefixes.value),
    copy_text_command_prefixes: splitRows(form.elements.copy_text_command_prefixes.value),
    quote_command_prefixes: splitRows(form.elements.quote_command_prefixes.value),
    link_command_prefixes: splitRows(form.elements.link_command_prefixes.value),
    delete_command: form.elements.delete_command.checked,
  };
}

async function saveAutoForwardConfig() {
  const result = await putJson("/api/modules/auto_forward", { config: collectAutoForwardSettings() });
  const index = state.modules.findIndex((module) => module.id === "auto_forward");
  if (index >= 0) state.modules[index] = result.module;
  fillAutoForwardSettings(result.module, result.ok ? "已保存，后续自动转发会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

const groupModerationAuditState = {
  filter: "all",
  query: "",
  page: 1,
  pageSize: 20,
  loading: false,
  error: "",
  requestSeq: 0,
  searchTimer: null,
  data: null,
  expanded: new Map(),
  loadingDetail: new Set(),
  unkickingIds: new Set(),
  markingFpIds: new Set(),
};

const GROUP_MOD_MODE_META = {
  off: { label: "自动反广告：已关闭", cls: "" },
  observe: { label: "自动反广告：观察模式", cls: "warn" },
  warn_only: { label: "自动反广告：仅删+警告", cls: "warn" },
  enforce: { label: "自动反广告：阶梯自动封禁", cls: "enabled" },
};

const GROUP_MOD_DETECTOR_LABELS = {
  manual: "人工指令",
  fingerprint: "广告指纹",
  sticker_fingerprint: "贴纸指纹",
  contact_fingerprint: "名片指纹",
  join_profile: "入群昵称/用户名",
  custom_rule: "自定义黑名单",
  local_rule: "本地规则",
  local_ml: "本地模型",
  local_hybrid: "规则+本地模型",
  local_burst: "本地+多号复读",
  ai: "历史AI记录",
  ai_burst: "历史AI复读",
};

function formatGroupModerationTarget(item) {
  const name = String(item?.target_name || "").trim();
  const username = String(item?.target_username || "").trim().replace(/^@+/, "");
  const tid = String(item?.target_id || "").trim();
  const prefix = item?.target_kind === "channel" ? "[频道马甲] " : "";
  if (name && username && name.toLowerCase() !== `@${username.toLowerCase()}`) {
    return `${prefix}${name} (@${username})`;
  }
  return `${prefix}${name || (username ? `@${username}` : tid || "未知账号")}`;
}

function applyGroupModerationSnapshot(module) {
  if (!module) return;
  const index = state.modules.findIndex((item) => item.id === "group_moderation");
  if (index >= 0) state.modules[index] = module;
  if (document.getElementById("moduleGroupModeration")?.classList.contains("active")) {
    fillGroupModerationSettings(module);
  }
}

function fillGroupModerationSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("groupModerationSettingsForm");
  if (!form) return;
  setFormValue(form, "kick_command_prefixes", (config.kick_command_prefixes || ["/kick"]).join("\n"));
  setFormValue(form, "unkick_command_prefixes", (config.unkick_command_prefixes || ["/unkick"]).join("\n"));
  setFormValue(form, "unwarn_command_prefixes", (config.unwarn_command_prefixes || ["/unwarn"]).join("\n"));
  setFormLines(form, "allowed_groups", config.allowed_groups || []);
  form.elements.delete_all_messages.checked = config.delete_all_messages !== false;
  form.elements.report_spam.checked = Boolean(config.report_spam);
  form.elements.delete_command.checked = config.delete_command !== false;
  setFormValue(form, "feedback_delete_after_seconds", config.feedback_delete_after_seconds ?? 3);
  setFormValue(form, "capture_history_limit", config.capture_history_limit ?? 100);

  const autoMode = ["off", "observe", "warn_only", "enforce"].includes(config.auto_moderation_mode)
    ? config.auto_moderation_mode
    : "off";
  setFormValue(form, "auto_moderation_mode", autoMode);
  setFormValue(form, "trusted_min_history_messages", config.trusted_min_history_messages ?? 10);
  setFormValue(form, "warn_limit", config.warn_limit ?? 2);
  setFormValue(form, "warn_window_days", config.warn_window_days ?? 7);
  setFormValue(form, "warn_message_delete_after_seconds", config.warn_message_delete_after_seconds ?? 30);
  if (form.elements.direct_ban_high_confidence) {
    form.elements.direct_ban_high_confidence.checked = config.direct_ban_high_confidence !== false;
  }
  if (form.elements.auto_kick_ad_username_on_join) {
    form.elements.auto_kick_ad_username_on_join.checked = config.auto_kick_ad_username_on_join !== false;
  }
  if (form.elements.enable_fingerprint_fast_match) {
    form.elements.enable_fingerprint_fast_match.checked = config.enable_fingerprint_fast_match !== false;
  }
  if (form.elements.enable_local_rules) {
    form.elements.enable_local_rules.checked = config.enable_local_rules !== false;
  }
  if (form.elements.enable_local_ml_model) {
    form.elements.enable_local_ml_model.checked = config.enable_local_ml_model !== false;
  }
  setFormValue(form, "warn_score_threshold", config.warn_score_threshold ?? 0.55);
  setFormValue(form, "direct_ban_score_threshold", config.direct_ban_score_threshold ?? 0.85);
  setFormValue(form, "duplicate_burst_window_seconds", config.duplicate_burst_window_seconds ?? 300);
  setFormLines(form, "custom_blacklist_keywords", config.custom_blacklist_keywords || []);
  setFormLines(form, "custom_whitelist_keywords", config.custom_whitelist_keywords || []);
  setFormLines(form, "exempt_users", config.exempt_users || []);

  const stateEl = document.getElementById("groupModerationModuleState");
  if (stateEl) {
    stateEl.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateEl.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }

  const autoModeEl = document.getElementById("groupModerationAutoMode");
  if (autoModeEl) {
    const meta = GROUP_MOD_MODE_META[autoMode] || GROUP_MOD_MODE_META.off;
    autoModeEl.textContent = meta.label;
    autoModeEl.className = `tag ${meta.cls}`.trim();
  }

  const counts = module.metrics?.counts || {};
  const countsEl = document.getElementById("groupModerationCounts");
  if (countsEl) {
    const activeKick = Number(counts.active_kick ?? counts.kick ?? 0);
    const activeWarn = Number(counts.active_warn ?? counts.auto_warn ?? 0);
    const activeObserve = Number(counts.active_observe ?? counts.auto_observe ?? 0);
    const parts = [
      `封禁 ${activeKick}`,
      `警告 ${activeWarn}`,
    ];
    if (activeObserve > 0) {
      parts.push(`观察 ${activeObserve}`);
    }
    parts.push(`样本 ${Number(counts.spam_messages || 0)} 条`);
    countsEl.textContent = parts.join(" · ");
  }

  const last = module.metrics?.last || {};
  const lastEl = document.getElementById("groupModerationLast");
  if (lastEl) {
    if (last && last.id) {
      const actionMap = {
        kick: "手动封禁",
        auto_ban: "自动封禁",
        auto_warn: "自动警告",
        auto_observe: "观察命中",
        unwarn: "撤销警告",
        unkick: "已解封",
      };
      const actionLabel = last.status === "failed" ? "失败" : (actionMap[last.action] || "已记录");
      const chatLabel = last.chat_title || last.chat_id || "未知群组";
      const targetLabel = formatGroupModerationTarget(last);
      const sampleLabel = Number(last.captured_message_count || 0) > 0 ? ` · 归档 ${last.captured_message_count} 条发言` : "";
      lastEl.textContent = `${last.created_at || ""} · [${actionLabel}] ${chatLabel} → ${targetLabel}${sampleLabel}${last.detail ? `（${last.detail}）` : ""}`;
    } else {
      lastEl.textContent = "暂无封禁、警告或观察记录";
    }
  }

  const modelMetaEl = document.getElementById("groupModerationModelMeta");
  const clearCorpusBtn = document.getElementById("groupModerationClearCorpusBtn");
  if (modelMetaEl) {
    const lm = module.metrics?.local_model || {};
    const extSpam = Number(lm.external_spam_docs || 0);
    const extHam = Number(lm.external_ham_docs || 0);
    const hasExt = extSpam > 0 || extHam > 0;
    if (clearCorpusBtn) clearCorpusBtn.classList.toggle("hidden", !hasExt);
    if (lm.ready) {
      const fpNote = Number(lm.false_positive_docs || 0) > 0 ? ` · 误判反例 ${lm.false_positive_docs} 条` : "";
      const extNote = hasExt ? `（含外部语料 ${extSpam}/${extHam}）` : "";
      const capPct = Math.round(Number(lm.maturity_cap || 0) * 100);
      modelMetaEl.textContent = `已就绪 · 去重广告 ${Number(lm.spam_docs || 0)} 条 / 正常发言 ${Number(lm.ham_docs || 0)} 条${extNote}${fpNote} · 特征 ${Number(lm.vocab_size || 0)} 项（上限权重 ${capPct}%）${lm.trained_at ? ` · 训练于 ${lm.trained_at}` : ""}`;
    } else {
      modelMetaEl.textContent = `未就绪（需至少 5 条去重广告样本与 10 条正常聊天历史，当前 ${Number(lm.spam_docs || 0)} / ${Number(lm.ham_docs || 0)}）；可点击下方按钮重训或导入语料。`;
    }
  }

  const saveState = document.getElementById("groupModerationSaveState");
  if (saveState) {
    saveState.textContent = notice || "保存后新的群组管理指令与纯本地反广告策略会实时生效。";
  }
  window.uiStudio?.refreshSummaryHub?.("moduleGroupModeration");
}

function collectGroupModerationSettings() {
  const form = document.getElementById("groupModerationSettingsForm");
  const warnTh = Math.max(0.3, Math.min(0.95, Number(form.elements.warn_score_threshold?.value ?? 0.55)));
  const directTh = Math.max(warnTh, Math.min(1.0, Number(form.elements.direct_ban_score_threshold?.value ?? 0.85)));
  return {
    kick_command_prefixes: splitRows(form.elements.kick_command_prefixes.value),
    unkick_command_prefixes: splitRows(form.elements.unkick_command_prefixes.value),
    unwarn_command_prefixes: splitRows(form.elements.unwarn_command_prefixes?.value || "/unwarn"),
    allowed_groups: splitLines(form.elements.allowed_groups.value),
    delete_all_messages: form.elements.delete_all_messages.checked,
    report_spam: form.elements.report_spam.checked,
    delete_command: form.elements.delete_command.checked,
    feedback_delete_after_seconds: Math.max(0, Math.min(60, Number(form.elements.feedback_delete_after_seconds.value || 0))),
    capture_history_limit: Math.max(1, Math.min(500, Number(form.elements.capture_history_limit.value || 100))),
    auto_moderation_mode: String(form.elements.auto_moderation_mode?.value || "off").trim(),
    trusted_min_history_messages: Math.max(0, Math.min(10000, Number(form.elements.trusted_min_history_messages?.value ?? 10))),
    warn_limit: Math.max(1, Math.min(20, Number(form.elements.warn_limit?.value ?? 2))),
    warn_window_days: Math.max(1, Math.min(365, Number(form.elements.warn_window_days?.value ?? 7))),
    warn_message_delete_after_seconds: Math.max(0, Math.min(600, Number(form.elements.warn_message_delete_after_seconds?.value ?? 30))),
    direct_ban_high_confidence: Boolean(form.elements.direct_ban_high_confidence?.checked),
    auto_kick_ad_username_on_join: Boolean(form.elements.auto_kick_ad_username_on_join?.checked),
    enable_fingerprint_fast_match: Boolean(form.elements.enable_fingerprint_fast_match?.checked),
    enable_local_rules: Boolean(form.elements.enable_local_rules?.checked),
    enable_local_ml_model: Boolean(form.elements.enable_local_ml_model?.checked),
    warn_score_threshold: Number(warnTh.toFixed(2)),
    direct_ban_score_threshold: Number(directTh.toFixed(2)),
    duplicate_burst_window_seconds: Math.max(0, Math.min(3600, Number(form.elements.duplicate_burst_window_seconds?.value ?? 300))),
    custom_blacklist_keywords: splitLines(form.elements.custom_blacklist_keywords?.value || ""),
    custom_whitelist_keywords: splitLines(form.elements.custom_whitelist_keywords?.value || ""),
    exempt_users: splitLines(form.elements.exempt_users?.value || ""),
  };
}

async function saveGroupModerationConfig() {
  const result = await putJson("/api/modules/group_moderation", { config: collectGroupModerationSettings() });
  const index = state.modules.findIndex((module) => module.id === "group_moderation");
  if (index >= 0) state.modules[index] = result.module;
  fillGroupModerationSettings(result.module, result.ok ? "已保存，后续群组管理指令会实时生效。" : "保存失败");
  await refreshModules();
  return result;
}

function fillChatHistoryQuerySettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("chatHistoryQuerySettingsForm");
  if (!form) return;
  setFormValue(form, "stat_command_prefixes", (config.stat_command_prefixes || ["/stat", "/tj", "发言统计"]).join("\n"));
  setFormValue(form, "recall_command_prefixes", (config.recall_command_prefixes || ["/recall", "/ch", "查撤回"]).join("\n"));
  form.elements.delete_command.checked = config.delete_command !== false;
  setFormValue(form, "recall_delivery", config.recall_delivery === "saved" ? "saved" : "group");
  setFormValue(form, "recall_default_limit", config.recall_default_limit ?? 1);
  setFormValue(form, "recall_max_limit", config.recall_max_limit ?? 10);
  setFormValue(form, "recall_retention_days", config.recall_retention_days ?? 30);
  setFormValue(form, "recall_max_records", config.recall_max_records ?? 5000);
  form.elements.recall_ignore_self.checked = config.recall_ignore_self !== false;
  form.elements.capture_media_placeholders.checked = config.capture_media_placeholders !== false;

  const stateEl = document.getElementById("chatHistoryQueryModuleState");
  if (stateEl) {
    stateEl.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateEl.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  const metrics = module.metrics || {};
  const metricsEl = document.getElementById("chatHistoryQueryMetrics");
  if (metricsEl) {
    const stored = Number(metrics.stored_recalled_count || 0);
    const statCount = Number(metrics.stat_queries || 0);
    const recallCount = Number(metrics.recall_queries || 0);
    metricsEl.textContent = `撤回留存 ${stored} 条 · 统计 ${statCount} 次 · 查撤回 ${recallCount} 次`;
  }
  const saveState = document.getElementById("chatHistoryQuerySaveState");
  if (saveState) {
    saveState.textContent = notice || "保存后新的发言统计与防撤回指令会实时生效。";
  }
  window.uiStudio?.refreshSummaryHub?.("moduleChatHistoryQuery");
}

function collectChatHistoryQuerySettings() {
  const form = document.getElementById("chatHistoryQuerySettingsForm");
  const maxLimit = Math.max(1, Math.min(50, Number(form.elements.recall_max_limit.value || 10)));
  const defaultLimit = Math.max(1, Math.min(maxLimit, Number(form.elements.recall_default_limit.value || 1)));
  return {
    stat_command_prefixes: splitRows(form.elements.stat_command_prefixes.value),
    recall_command_prefixes: splitRows(form.elements.recall_command_prefixes.value),
    delete_command: form.elements.delete_command.checked,
    recall_delivery: form.elements.recall_delivery.value === "saved" ? "saved" : "group",
    recall_default_limit: defaultLimit,
    recall_max_limit: maxLimit,
    recall_retention_days: Math.max(0, Math.min(3650, Number(form.elements.recall_retention_days.value ?? 30))),
    recall_max_records: Math.max(100, Math.min(50000, Number(form.elements.recall_max_records.value || 5000))),
    recall_ignore_self: form.elements.recall_ignore_self.checked,
    capture_media_placeholders: form.elements.capture_media_placeholders.checked,
  };
}

async function saveChatHistoryQueryConfig() {
  const result = await putJson("/api/modules/chat_history_query", { config: collectChatHistoryQuerySettings() });
  const index = state.modules.findIndex((module) => module.id === "chat_history_query");
  if (index >= 0) state.modules[index] = result.module;
  fillChatHistoryQuerySettings(result.module, result.ok ? "已保存，后续发言统计与防撤回指令会实时生效。" : "保存失败");
  await refreshModules();
  return result;
}

function downloadGroupModerationSamples() {
  const link = document.createElement("a");
  link.href = "/api/modules/group_moderation/samples/export?format=jsonl";
  link.download = "group-moderation-spam-samples.jsonl";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

function renderGroupModerationAuditPagination(pageData) {
  const pagerEl = document.getElementById("groupModerationAuditPagination");
  if (!pagerEl) return;
  const filteredTotal = Number(pageData?.filtered_total || 0);
  if (!pageData || filteredTotal <= 0) {
    pagerEl.classList.add("hidden");
    pagerEl.innerHTML = "";
    return;
  }
  const page = Math.max(1, Number(pageData.page || groupModerationAuditState.page || 1));
  const pageSize = Math.max(1, Number(pageData.page_size || groupModerationAuditState.pageSize || 20));
  const totalPages = Math.max(1, Number(pageData.total_pages || 1));
  const startIdx = (page - 1) * pageSize + 1;
  const endIdx = Math.min(filteredTotal, page * pageSize);
  const busy = Boolean(groupModerationAuditState.loading);
  const tokens = buildChannelHistoryPageTokens(page, totalPages);
  const sizeOptions = [20, 50, 100]
    .map((size) => `<option value="${size}"${size === pageSize ? " selected" : ""}>${size} 条/页</option>`)
    .join("");
  const pageButtonsHtml = tokens
    .map((token) => {
      if (token === "...") return `<span class="magnet-pager-ellipsis" aria-hidden="true">…</span>`;
      const isCurrent = token === page;
      return `<button type="button" class="magnet-pager-btn magnet-pager-num${isCurrent ? " active" : ""}" data-mod-page="${token}"${
        isCurrent ? ' aria-current="page"' : ""
      }${busy ? " disabled" : ""}>${token}</button>`;
    })
    .join("");

  pagerEl.classList.remove("hidden");
  pagerEl.innerHTML = `
    <div class="magnet-pager-info">
      <span class="magnet-pager-range">第 ${startIdx}–${endIdx} 条 / 共 ${filteredTotal} 条</span>
      <label class="magnet-pager-size-wrap">
        <select id="groupModerationAuditPageSize" class="magnet-pager-size" aria-label="每页显示条数"${busy ? " disabled" : ""}>
          ${sizeOptions}
        </select>
      </label>
    </div>
    <div class="magnet-pager-controls">
      <button type="button" class="magnet-pager-btn" data-mod-page="1" title="首页" aria-label="首页"${page <= 1 || busy ? " disabled" : ""}>«</button>
      <button type="button" class="magnet-pager-btn" data-mod-page="${Math.max(1, page - 1)}"${page <= 1 || busy ? " disabled" : ""}>上一页</button>
      <div class="magnet-pager-pages">${pageButtonsHtml}</div>
      <span class="magnet-pager-mobile-status">${page} / ${totalPages}</span>
      <button type="button" class="magnet-pager-btn" data-mod-page="${Math.min(totalPages, page + 1)}"${page >= totalPages || busy ? " disabled" : ""}>下一页</button>
      <button type="button" class="magnet-pager-btn" data-mod-page="${totalPages}" title="末页" aria-label="末页"${page >= totalPages || busy ? " disabled" : ""}>»</button>
      ${
        totalPages > 1
          ? `
            <form id="groupModerationAuditJumpForm" class="magnet-pager-jump">
              <input type="number" min="1" max="${totalPages}" inputmode="numeric" placeholder="页码" aria-label="跳转页码"${busy ? " disabled" : ""} />
              <button type="submit" class="magnet-pager-btn"${busy ? " disabled" : ""}>跳转</button>
            </form>
          `
          : ""
      }
    </div>
  `;
}

function renderGroupModerationMessagesDrawer(actionId) {
  if (groupModerationAuditState.loadingDetail.has(actionId)) {
    return `<div class="mod-msg-drawer"><p class="hint">正在加载该账号被归档的发言样本…</p></div>`;
  }
  const messages = groupModerationAuditState.expanded.get(actionId);
  if (!Array.isArray(messages)) return "";
  if (!messages.length) {
    return `<div class="mod-msg-drawer"><p class="hint">本次操作未采集到可展示的发言内容。</p></div>`;
  }
  const rowsHtml = messages
    .map((msg) => {
      const links = Array.isArray(msg.extracted_links) ? msg.extracted_links : [];
      const linkHtml = links.length
        ? `<div class="mod-link-chips">${links.map((lk) => `<span class="mod-link-chip">${escapeHtml(lk)}</span>`).join("")}</div>`
        : "";
      const mediaTag = msg.has_media && msg.media_type && msg.media_type !== "none"
        ? `<span class="tag">${escapeHtml(msg.media_type)}</span>`
        : "";
      const fwdTag = msg.is_forward
        ? `<span class="tag">转发${msg.forward_from ? ` · ${escapeHtml(msg.forward_from)}` : ""}</span>`
        : "";
      const extReplyTag = msg.raw_meta?.external_reply
        ? `<span class="tag warn">跨群外部引用${msg.raw_meta?.external_reply_from ? ` · ${escapeHtml(msg.raw_meta.external_reply_from)}` : ""}</span>`
        : "";
      const excludedTrainTag = msg.raw_meta?.exclude_text_from_training
        ? `<span class="tag">已排除正文训练</span>`
        : "";
      const triggerTag = msg.is_trigger ? `<span class="tag warn">触发消息</span>` : "";
      const sourceLabel =
        msg.raw_meta?.source === "local_chat_history"
          ? "本地归档补全"
          : msg.raw_meta?.source === "trigger"
            ? "被回复消息"
            : msg.raw_meta?.source === "auto_trigger"
              ? "自动识别触发"
              : "群聊抓取";
      const extraMediaParts = [];
      if (msg.raw_meta?.sticker_set_short_name) extraMediaParts.push(`贴纸包:${msg.raw_meta.sticker_set_short_name}`);
      if (msg.raw_meta?.sticker_emoji) extraMediaParts.push(`表情:${msg.raw_meta.sticker_emoji}`);
      if (msg.raw_meta?.contact_name || msg.raw_meta?.contact_phone) {
        extraMediaParts.push(`名片:${[msg.raw_meta.contact_name, msg.raw_meta.contact_phone].filter(Boolean).join(" ")}`);
      }
      const fallbackMedia = msg.has_media
        ? `[仅媒体：${msg.media_type || "media"}${extraMediaParts.length ? ` · ${extraMediaParts.join(" / ")}` : ""}]`
        : "[空文本]";
      const content = String(msg.text || "").trim() || fallbackMedia;
      const extQuoteParts = [];
      if (msg.raw_meta?.external_reply_text) extQuoteParts.push(String(msg.raw_meta.external_reply_text).trim());
      if (msg.raw_meta?.external_reply_webpage_title || msg.raw_meta?.external_reply_webpage_description) {
        extQuoteParts.push(
          [msg.raw_meta.external_reply_webpage_title, msg.raw_meta.external_reply_webpage_description]
            .filter(Boolean)
            .join(" - ")
        );
      }
      if (!extQuoteParts.length && msg.raw_meta?.external_reply_media_type) {
        extQuoteParts.push(`[引用媒体：${msg.raw_meta.external_reply_media_type}]`);
      }
      const extQuoteHtml = msg.raw_meta?.external_reply && extQuoteParts.length
        ? `<p class="mod-audit-quote">引用主体：${escapeHtml(extQuoteParts.join("\n"))}</p>`
        : "";
      return `
        <div class="mod-msg-row">
          <div class="mod-msg-meta">
            ${triggerTag}
            <span>${escapeHtml(msg.message_date || msg.captured_at || "")}</span>
            ${msg.message_id ? `<span>#${escapeHtml(String(msg.message_id))}</span>` : ""}
            ${mediaTag}
            ${fwdTag}
            ${extReplyTag}
            ${excludedTrainTag}
            <span>${escapeHtml(sourceLabel)}</span>
          </div>
          <p class="mod-msg-text">${escapeHtml(content)}</p>
          ${extQuoteHtml}
          ${linkHtml}
        </div>
      `;
    })
    .join("");
  return `<div class="mod-msg-drawer">${rowsHtml}</div>`;
}

function renderGroupModerationAuditList() {
  const listEl = document.getElementById("groupModerationAuditList");
  const metaEl = document.getElementById("groupModerationAuditMeta");
  if (!listEl || !metaEl) return;

  const pageData = groupModerationAuditState.data;
  const items = Array.isArray(pageData?.items) ? pageData.items : [];
  const counts = pageData?.counts || {};
  const totalCount = Number(pageData?.total ?? counts.all ?? 0);
  const filteredTotal = Number(pageData?.filtered_total ?? totalCount);
  const q = groupModerationAuditState.query.trim();

  const activeKick = Number(counts.active_kick ?? counts.kick ?? 0);
  const activeAutoBan = Number(counts.active_auto_ban ?? counts.auto_ban ?? 0);
  const activeWarn = Number(counts.active_warn ?? counts.auto_warn ?? 0);
  const activeObserve = Number(counts.active_observe ?? counts.auto_observe ?? 0);
  const revokedOrFp = Number(counts.revoked_or_fp ?? counts.false_positive ?? 0);

  metaEl.innerHTML = `
    <span class="tag">总流水 ${totalCount} 条</span>
    <span class="tag enabled">有效封禁 ${activeKick}${activeAutoBan ? ` (自动 ${activeAutoBan})` : ""}</span>
    <span class="tag warn">有效警告 ${activeWarn}</span>
    ${activeObserve ? `<span class="tag">观察 ${activeObserve}</span>` : ""}
    <span class="tag">已解封 ${Number(counts.unkick || 0)}</span>
    ${revokedOrFp ? `<span class="tag">误判/已撤销 ${revokedOrFp}</span>` : ""}
    ${Number(counts.failed || 0) ? `<span class="tag disabled">失败 ${Number(counts.failed || 0)}</span>` : ""}
    <span class="tag">独立封禁账号 ${Number(counts.unique_banned_targets || 0)} 个</span>
    <span class="tag enabled">已归档广告发言 ${Number(counts.spam_messages || 0)} 条</span>
  `;

  if (groupModerationAuditState.loading && !pageData) {
    listEl.innerHTML = `<div class="empty-state">正在加载审计与样本记录…</div>`;
    renderGroupModerationAuditPagination(null);
    return;
  }
  if (groupModerationAuditState.error && !items.length) {
    listEl.innerHTML = `<div class="empty-state">加载失败：${escapeHtml(groupModerationAuditState.error)}</div>`;
    renderGroupModerationAuditPagination(null);
    return;
  }
  if (!items.length) {
    const emptyMap = {
      kick: "暂无当前有效封禁记录",
      warn: "暂无当前有效警告记录",
      observe: "暂无观察命中记录",
      unkick: "暂无已解封记录",
      false_positive: "暂无误判或已撤销记录",
      failed: "暂无失败记录",
    };
    const emptyText = emptyMap[groupModerationAuditState.filter] || "暂无封禁或解封审计记录";
    listEl.innerHTML = `<div class="empty-state">${q ? `未找到包含「${escapeHtml(q)}」的记录` : emptyText}</div>`;
    renderGroupModerationAuditPagination(null);
    return;
  }

  listEl.innerHTML = items
    .map((item) => {
      const actionId = Number(item.id || 0);
      const isFailed = item.status === "failed";
      const isBan = item.action === "kick" || item.action === "auto_ban";
      const isAutoAction = item.action === "auto_ban" || item.action === "auto_warn" || item.action === "auto_observe";
      const isFp = Boolean(item.false_positive);
      const isUnkicked = isBan && !isFailed && Boolean(item.is_unkicked);
      const isWarnRevoked = item.action === "auto_warn" && !isFailed && (Boolean(item.is_revoked) || isFp);
      const isResolved = isUnkicked || isWarnRevoked || (item.action === "auto_observe" && isFp);
      const badgeMap = {
        kick: { cls: "warn", text: "删除并封禁" },
        auto_ban: { cls: "warn", text: "自动封禁" },
        auto_warn: { cls: "warn", text: "删消息并警告" },
        auto_observe: { cls: "", text: "观察命中" },
        unwarn: { cls: "enabled", text: "撤销警告" },
        unkick: { cls: "enabled", text: "已解封" },
      };
      let badgeMeta = isFailed ? { cls: "disabled", text: "执行失败" } : (badgeMap[item.action] || { cls: "", text: item.action || "记录" });
      if (isUnkicked) {
        badgeMeta = { cls: "", text: "原封禁 · 已解封" };
      } else if (isWarnRevoked) {
        badgeMeta = { cls: "", text: "原警告 · 已撤销" };
      }
      const sourceText =
        item.source === "admin_ui"
          ? "管理后台"
          : item.source === "auto_moderation"
            ? "自动反广告"
            : "群内指令";
      const targetLabel = formatGroupModerationTarget(item);
      const chatLabel = item.chat_title || item.chat_id || "未知群组";
      const msgCount = Number(item.captured_message_count || 0);
      const isExpanded = groupModerationAuditState.expanded.has(actionId) || groupModerationAuditState.loadingDetail.has(actionId);
      const unkicking = groupModerationAuditState.unkickingIds.has(actionId);
      const markingFp = groupModerationAuditState.markingFpIds.has(actionId);
      const triggerPreview = String(item.trigger_text || "").trim();
      const flags = [];
      if (isUnkicked) flags.push("已解封");
      if (isWarnRevoked && !isFp) flags.push("警告已撤销");
      if (isFp) flags.push("已标误判");
      if (item.category) flags.push(item.category);
      if (item.detector) {
        const detLabel = GROUP_MOD_DETECTOR_LABELS[item.detector] || item.detector;
        const confPct = Number(item.confidence || 0) > 0 ? ` · ${Math.round(Number(item.confidence) * 100)}%` : "";
        flags.push(`${detLabel}${confPct}`);
      }
      if (item.target_is_bot) flags.push("Bot");
      if (item.target_is_scam) flags.push("Scam");
      if (item.target_is_fake) flags.push("Fake");
      if (item.deleted_all_history) flags.push("已全清历史");
      if (item.reported_spam) flags.push("已举报垃圾");
      if (item.reason) flags.push(`备注：${item.reason}`);

      return `
        <article class="magnet-history-item mod-audit-item${isResolved ? " mod-audit-item-resolved" : ""}" data-mod-action-id="${actionId}">
          <div class="mod-audit-head">
            <div class="mod-audit-title-wrap">
              <span class="tag ${badgeMeta.cls}">${badgeMeta.text}</span>
              <span class="mod-audit-target">${escapeHtml(targetLabel)}</span>
              ${item.target_id ? `<span class="tag">ID: ${escapeHtml(item.target_id)}</span>` : ""}
              ${flags.map((f) => `<span class="tag">${escapeHtml(f)}</span>`).join("")}
            </div>
            <span class="mod-audit-sub">${escapeHtml(item.created_at || "")} · ${escapeHtml(sourceText)}</span>
          </div>
          <div class="mod-audit-sub">群组：${escapeHtml(chatLabel)}${item.chat_id ? ` (${escapeHtml(item.chat_id)})` : ""}${item.detail ? ` · ${escapeHtml(item.detail)}` : ""}</div>
          ${triggerPreview ? `<p class="mod-audit-quote">${escapeHtml(triggerPreview.length > 260 ? `${triggerPreview.slice(0, 260)}…` : triggerPreview)}</p>` : ""}
          <div class="mod-inline-actions">
            ${
              msgCount > 0
                ? `<button type="button" class="ghost-btn compact-btn" data-mod-toggle-msgs="${actionId}">${isExpanded ? `收起发言样本 (${msgCount})` : `查看全部发言样本 (${msgCount})`}</button>`
                : ""
            }
            ${
              isBan && !isFailed && !isUnkicked && item.chat_id && item.target_id
                ? `<button type="button" class="ghost-btn compact-btn" data-mod-unkick="${actionId}"${unkicking ? " disabled" : ""}>${unkicking ? "解封中…" : "一键解封"}</button>`
                : ""
            }
            ${
              isAutoAction && !isFailed && !isFp
                ? `<button type="button" class="ghost-btn compact-btn" data-mod-mark-fp="${actionId}"${markingFp ? " disabled" : ""}>${markingFp ? "处理中…" : item.action === "auto_warn" && !isWarnRevoked ? "撤销警告 / 标误判" : "标为误判"}</button>`
                : ""
            }
            ${
              item.target_id && isBan && !isUnkicked
                ? `<button type="button" class="ghost-btn compact-btn" data-mod-copy-unkick="${escapeHtml(item.target_id)}">复制 /unkick</button>`
                : ""
            }
          </div>
          ${isExpanded ? renderGroupModerationMessagesDrawer(actionId) : ""}
        </article>
      `;
    })
    .join("");

  renderGroupModerationAuditPagination(pageData);
}

async function fetchGroupModerationAuditPage({
  page = groupModerationAuditState.page,
  pageSize = groupModerationAuditState.pageSize,
  silent = false,
  scrollTop = false,
} = {}) {
  const targetPage = Math.max(1, Number(page || 1));
  const targetSize = [20, 50, 100].includes(Number(pageSize)) ? Number(pageSize) : 20;
  groupModerationAuditState.page = targetPage;
  groupModerationAuditState.pageSize = targetSize;
  const seq = ++groupModerationAuditState.requestSeq;
  groupModerationAuditState.loading = true;
  groupModerationAuditState.error = "";
  renderGroupModerationAuditList();
  try {
    const params = new URLSearchParams({
      page: String(targetPage),
      page_size: String(targetSize),
      filter: groupModerationAuditState.filter || "all",
    });
    if (groupModerationAuditState.query.trim()) {
      params.set("q", groupModerationAuditState.query.trim());
    }
    const result = await getJson(`/api/modules/group_moderation/actions?${params.toString()}`);
    if (seq !== groupModerationAuditState.requestSeq) return result;
    groupModerationAuditState.data = result;
    groupModerationAuditState.page = Number(result?.page || targetPage);
    groupModerationAuditState.pageSize = Number(result?.page_size || targetSize);
    if (scrollTop) {
      const body = document.querySelector("#groupModerationAuditDialog .glass-dialog-body");
      if (body) body.scrollTop = 0;
    }
    return result;
  } catch (error) {
    if (seq !== groupModerationAuditState.requestSeq) return null;
    groupModerationAuditState.error = error.message || "请求失败";
    if (!silent) showToast(`加载审计记录失败：${error.message}`, "error");
    return null;
  } finally {
    if (seq === groupModerationAuditState.requestSeq) {
      groupModerationAuditState.loading = false;
      renderGroupModerationAuditList();
    }
  }
}

async function toggleGroupModerationMessages(actionId) {
  if (groupModerationAuditState.expanded.has(actionId)) {
    groupModerationAuditState.expanded.delete(actionId);
    renderGroupModerationAuditList();
    return;
  }
  if (groupModerationAuditState.loadingDetail.has(actionId)) return;
  groupModerationAuditState.loadingDetail.add(actionId);
  renderGroupModerationAuditList();
  try {
    const detail = await getJson(`/api/modules/group_moderation/actions/${actionId}/messages`);
    groupModerationAuditState.expanded.set(actionId, Array.isArray(detail?.messages) ? detail.messages : []);
  } catch (error) {
    showToast(`加载发言样本失败：${error.message}`, "error");
  } finally {
    groupModerationAuditState.loadingDetail.delete(actionId);
    renderGroupModerationAuditList();
  }
}

async function triggerAdminUnkick(actionId) {
  const items = Array.isArray(groupModerationAuditState.data?.items) ? groupModerationAuditState.data.items : [];
  const record = items.find((item) => Number(item.id) === Number(actionId));
  if (!record || groupModerationAuditState.unkickingIds.has(actionId)) return;
  const label = formatGroupModerationTarget(record);
  if (!window.confirm(`确定在「${record.chat_title || record.chat_id}」中解封 ${label} 吗？`)) return;

  groupModerationAuditState.unkickingIds.add(actionId);
  renderGroupModerationAuditList();
  try {
    const res = await postJson("/api/modules/group_moderation/unkick", {
      chat_id: record.chat_id,
      target_id: record.target_id,
      target_username: record.target_username || "",
      target_name: record.target_name || "",
      target_kind: record.target_kind || "user",
      reason: `后台一键解封（关联 #${actionId}）`,
    });
    if (res?.module) applyGroupModerationSnapshot(res.module);
    if (res?.ok) {
      showToast(`已解封 ${label}`, "success");
      await fetchGroupModerationAuditPage({ page: 1, silent: true, scrollTop: true });
    } else {
      showToast(`解封失败：${res?.error || "未知错误"}`, "error");
    }
  } catch (error) {
    showToast(`解封失败：${error.message}`, "error");
  } finally {
    groupModerationAuditState.unkickingIds.delete(actionId);
    renderGroupModerationAuditList();
  }
}

async function triggerAdminMarkFalsePositive(actionId) {
  const items = Array.isArray(groupModerationAuditState.data?.items) ? groupModerationAuditState.data.items : [];
  const record = items.find((item) => Number(item.id) === Number(actionId));
  if (!record || groupModerationAuditState.markingFpIds.has(actionId)) return;
  const label = formatGroupModerationTarget(record);
  const promptText =
    record.action === "auto_warn"
      ? `确定将 ${label} 的这次自动警告标为误判并撤销该次警告吗？系统将同时把这条发言加入正常反例。`
      : `确定将 ${label} 的这条识别记录标为误判吗？系统将把这条发言加入正常反例并排除指纹匹配。`;
  if (!window.confirm(promptText)) return;

  groupModerationAuditState.markingFpIds.add(actionId);
  renderGroupModerationAuditList();
  try {
    const res = await postJson("/api/modules/group_moderation/false_positive", {
      action_id: actionId,
      reason: "后台标记误判",
    });
    if (res?.module) applyGroupModerationSnapshot(res.module);
    if (res?.ok) {
      const revoked = Number(res.revoked_warnings || 0);
      showToast(revoked > 0 ? `已标为误判并撤销 ${revoked} 条警告` : "已标为误判并更新反例", "success");
      await fetchGroupModerationAuditPage({ silent: true, scrollTop: false });
    } else {
      showToast(`标记失败：${res?.error || "未知错误"}`, "error");
    }
  } catch (error) {
    showToast(`标记失败：${error.message}`, "error");
  } finally {
    groupModerationAuditState.markingFpIds.delete(actionId);
    renderGroupModerationAuditList();
  }
}

function openGroupModerationAuditDialog() {
  const dialog = document.getElementById("groupModerationAuditDialog");
  if (!dialog) return;
  if (groupModerationAuditState.searchTimer) {
    window.clearTimeout(groupModerationAuditState.searchTimer);
    groupModerationAuditState.searchTimer = null;
  }
  groupModerationAuditState.filter = "all";
  groupModerationAuditState.query = "";
  groupModerationAuditState.page = 1;
  groupModerationAuditState.error = "";
  groupModerationAuditState.expanded.clear();
  const searchInput = document.getElementById("groupModerationAuditSearch");
  if (searchInput) searchInput.value = "";
  document.querySelectorAll("#groupModerationAuditFilter .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.modFilter === "all");
  });
  dialog.classList.remove("hidden");
  const body = dialog.querySelector(".glass-dialog-body");
  if (body) body.scrollTop = 0;
  syncMagnetHistoryScrollLock();
  renderGroupModerationAuditList();
  void fetchGroupModerationAuditPage({ page: 1, silent: true, scrollTop: true });
}

function closeGroupModerationAuditDialog() {
  const dialog = document.getElementById("groupModerationAuditDialog");
  if (!dialog || dialog.classList.contains("hidden")) return false;
  if (groupModerationAuditState.searchTimer) {
    window.clearTimeout(groupModerationAuditState.searchTimer);
    groupModerationAuditState.searchTimer = null;
  }
  dialog.classList.add("hidden");
  syncMagnetHistoryScrollLock();
  return true;
}

async function triggerRetrainGroupModerationModel() {
  const btn = document.getElementById("groupModerationRetrainBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "重训中…";
  }
  try {
    const res = await postJson("/api/modules/group_moderation/retrain", {});
    if (res?.module) applyGroupModerationSnapshot(res.module);
    if (res?.ok) {
      const lm = res.local_model || {};
      showToast(
        lm.ready
          ? `本地模型重训完成：${lm.spam_docs || 0} 条广告 / ${lm.ham_docs || 0} 条正常发言`
          : "已完成扫描，但样本量暂不足以激活本地模型",
        "success",
      );
    } else {
      showToast(`重训失败：${res?.error || "未知错误"}`, "error");
    }
  } catch (error) {
    showToast(`重训失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "一键重训本地模型";
    }
  }
}

async function triggerTestGroupModerationMessage() {
  const textEl = document.getElementById("groupModerationTestText");
  const senderEl = document.getElementById("groupModerationTestSender");
  const usernameEl = document.getElementById("groupModerationTestUsername");
  const resultEl = document.getElementById("groupModerationTestResult");
  const btn = document.getElementById("groupModerationTestBtn");
  const text = String(textEl?.value || "").trim();
  const senderName = String(senderEl?.value || "").trim();
  const username = String(usernameEl?.value || "").trim();
  if (!text && !senderName && !username) {
    showToast("请先输入测试消息内容或入群昵称/用户名", "info");
    return;
  }
  if (btn) {
    btn.disabled = true;
    btn.textContent = "识别中…";
  }
  try {
    const res = await postJson("/api/modules/group_moderation/test_message", {
      text,
      sender_name: senderName,
      username,
    });
    if (res?.ok && res.result && resultEl) {
      const r = res.result;
      const pct = Math.round(Number(r.score || 0) * 100);
      const detLabel = GROUP_MOD_DETECTOR_LABELS[r.detector] || r.detector || "本地引擎";
      const mlNote = r.ml_prob > 0 ? ` · 模型概率 ${Math.round(r.ml_prob * 100)}% (+${Math.round(r.ml_contribution * 100)}%)` : "";
      const reasonsText = Array.isArray(r.reasons) && r.reasons.length ? r.reasons.join("；") : "无异常特征";
      const joinNote =
        text && r.join_profile?.is_spam
          ? `｜入群预判：该昵称/用户名入群即可直封（${r.join_profile.reason}）`
          : "";
      resultEl.classList.remove("is-ok", "is-warn", "is-danger");
      if (r.decision === "direct_ban" || r.decision === "join_ban") {
        resultEl.classList.add("is-danger");
      } else if (r.decision === "warn") {
        resultEl.classList.add("is-warn");
      } else {
        resultEl.classList.add("is-ok");
      }
      resultEl.textContent = `判定：${r.decision_label}｜综合分 ${pct}%（${detLabel} · ${r.category}${mlNote}）｜命中：${reasonsText}${joinNote}`;
    } else if (resultEl) {
      resultEl.classList.remove("is-ok", "is-warn", "is-danger");
      resultEl.textContent = `测试失败：${res?.error || "未知错误"}`;
    }
  } catch (error) {
    if (resultEl) {
      resultEl.classList.remove("is-ok", "is-warn", "is-danger");
      resultEl.textContent = `测试失败：${error.message}`;
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "立即测试识别";
    }
  }
}

async function triggerImportGroupModerationCorpus(file) {
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) {
    showToast("语料文件不能超过 10MB", "error");
    return;
  }
  const btn = document.getElementById("groupModerationImportCorpusBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "导入重训中…";
  }
  try {
    const content = await file.text();
    const res = await postJson("/api/modules/group_moderation/import_corpus", {
      content,
      source_name: file.name || "uploaded",
      replace: false,
    });
    if (res?.module) applyGroupModerationSnapshot(res.module);
    if (res?.ok) {
      showToast(
        `已导入 ${res.imported_rows || 0} 条语料并完成本地重训（外部广告 ${res.external_spam_docs || 0} / 正常 ${res.external_ham_docs || 0}）`,
        "success",
      );
    } else {
      showToast(`导入失败：${res?.error || "未知错误"}`, "error");
    }
  } catch (error) {
    showToast(`导入失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "导入语料 (CSV/JSONL)";
    }
  }
}

async function triggerClearGroupModerationCorpus() {
  if (!window.confirm("确定清空外部导入的广告语料并仅基于本群记录重新训练模型吗？")) return;
  const btn = document.getElementById("groupModerationClearCorpusBtn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "清空中…";
  }
  try {
    const res = await postJson("/api/modules/group_moderation/clear_corpus", {});
    if (res?.module) applyGroupModerationSnapshot(res.module);
    if (res?.ok) {
      showToast("已清空外部语料并重新训练本地模型", "success");
    } else {
      showToast(`清空失败：${res?.error || "未知错误"}`, "error");
    }
  } catch (error) {
    showToast(`清空失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "清空外部语料";
    }
  }
}

document.getElementById("groupModerationAuditBtn")?.addEventListener("click", openGroupModerationAuditDialog);
document.getElementById("groupModerationAsideAuditBtn")?.addEventListener("click", openGroupModerationAuditDialog);
document.getElementById("groupModerationRetrainBtn")?.addEventListener("click", triggerRetrainGroupModerationModel);
document.getElementById("groupModerationTestBtn")?.addEventListener("click", triggerTestGroupModerationMessage);
document.getElementById("groupModerationImportCorpusBtn")?.addEventListener("click", () => {
  const input = document.getElementById("groupModerationCorpusFile");
  if (input) {
    input.value = "";
    input.click();
  }
});
document.getElementById("groupModerationCorpusFile")?.addEventListener("change", (event) => {
  const file = event.currentTarget?.files?.[0];
  if (file) void triggerImportGroupModerationCorpus(file);
});
document.getElementById("groupModerationClearCorpusBtn")?.addEventListener("click", triggerClearGroupModerationCorpus);
document.getElementById("groupModerationExportBtn")?.addEventListener("click", downloadGroupModerationSamples);
document.getElementById("groupModerationDialogExport")?.addEventListener("click", downloadGroupModerationSamples);
document.querySelectorAll("[data-close-group-moderation-audit]").forEach((el) => {
  el.addEventListener("click", () => closeGroupModerationAuditDialog());
});
document.getElementById("groupModerationAuditRefresh")?.addEventListener("click", async () => {
  try {
    const updated = await getJson("/api/modules/group_moderation");
    applyGroupModerationSnapshot(updated);
  } catch (_err) {}
  await fetchGroupModerationAuditPage({ silent: false, scrollTop: false });
});
document.getElementById("groupModerationAuditFilter")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-mod-filter]");
  if (!btn) return;
  groupModerationAuditState.filter = btn.dataset.modFilter || "all";
  groupModerationAuditState.expanded.clear();
  document.querySelectorAll("#groupModerationAuditFilter .seg-btn").forEach((item) => {
    item.classList.toggle("active", item === btn);
  });
  void fetchGroupModerationAuditPage({ page: 1, scrollTop: true });
});
document.getElementById("groupModerationAuditSearch")?.addEventListener("input", (event) => {
  groupModerationAuditState.query = event.currentTarget.value || "";
  if (groupModerationAuditState.searchTimer) {
    window.clearTimeout(groupModerationAuditState.searchTimer);
  }
  groupModerationAuditState.searchTimer = window.setTimeout(() => {
    groupModerationAuditState.searchTimer = null;
    void fetchGroupModerationAuditPage({ page: 1, scrollTop: true });
  }, 220);
});
document.getElementById("groupModerationAuditSearch")?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  if (groupModerationAuditState.searchTimer) {
    window.clearTimeout(groupModerationAuditState.searchTimer);
    groupModerationAuditState.searchTimer = null;
  }
  void fetchGroupModerationAuditPage({ page: 1, scrollTop: true });
});
document.getElementById("groupModerationAuditList")?.addEventListener("click", (event) => {
  const toggleBtn = event.target.closest("[data-mod-toggle-msgs]");
  if (toggleBtn) {
    const actionId = Number(toggleBtn.dataset.modToggleMsgs || 0);
    if (actionId > 0) void toggleGroupModerationMessages(actionId);
    return;
  }
  const unkickBtn = event.target.closest("[data-mod-unkick]");
  if (unkickBtn) {
    const actionId = Number(unkickBtn.dataset.modUnkick || 0);
    if (actionId > 0) void triggerAdminUnkick(actionId);
    return;
  }
  const fpBtn = event.target.closest("[data-mod-mark-fp]");
  if (fpBtn) {
    const actionId = Number(fpBtn.dataset.modMarkFp || 0);
    if (actionId > 0) void triggerAdminMarkFalsePositive(actionId);
    return;
  }
  const copyBtn = event.target.closest("[data-mod-copy-unkick]");
  if (copyBtn) {
    const targetId = String(copyBtn.dataset.modCopyUnkick || "").trim();
    if (!targetId) return;
    const mod = findModule("group_moderation");
    const prefix = (mod?.config?.unkick_command_prefixes || ["/unkick"])[0] || "/unkick";
    const cmd = `${prefix} ${targetId}`;
    navigator.clipboard?.writeText(cmd).then(
      () => showToast(`已复制：${cmd}`, "success"),
      () => showToast(`请手动复制：${cmd}`, "info"),
    );
  }
});
document.getElementById("groupModerationAuditPagination")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-mod-page]");
  if (!btn || btn.disabled) return;
  const targetPage = Number(btn.dataset.modPage || 1);
  if (Number.isFinite(targetPage) && targetPage >= 1) {
    void fetchGroupModerationAuditPage({ page: targetPage, scrollTop: true });
  }
});
document.getElementById("groupModerationAuditPagination")?.addEventListener("change", (event) => {
  const select = event.target.closest("#groupModerationAuditPageSize");
  if (!select) return;
  const size = Number(select.value || 20);
  void fetchGroupModerationAuditPage({ page: 1, pageSize: size, scrollTop: true });
});
document.getElementById("groupModerationAuditPagination")?.addEventListener("submit", (event) => {
  const form = event.target.closest("#groupModerationAuditJumpForm");
  if (!form) return;
  event.preventDefault();
  const input = form.querySelector("input");
  const targetPage = Number(input?.value || 0);
  if (Number.isFinite(targetPage) && targetPage >= 1) {
    void fetchGroupModerationAuditPage({ page: targetPage, scrollTop: true });
  }
});

const MAGNET_IMPORT_STATUS = {
  downloading: "下载中",
  importing: "导入中",
  imported: "导入成功",
  failed: "失败",
  skipped: "已跳过",
  cancelled: "已取消",
  scanning: "扫描中",
  running: "处理中",
  unchanged: "无更新",
};

function fillMagnetImportSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("magnetImportSettingsForm");
  if (!form) return;
  setFormLines(form, "watch_chats", config.watch_chats || []);
  setFormLines(form, "sender_usernames", config.sender_usernames || []);
  setFormLines(form, "sender_ids", config.sender_ids || []);
  setFormValue(form, "file_name_pattern", config.file_name_pattern || "^x1080x.*\\.csv$");
  setFormValue(form, "max_file_size_mb", config.max_file_size_mb ?? 2048);
  setFormValue(form, "download_retries", config.download_retries ?? 5);
  setFormValue(form, "api_base_url", config.api_base_url || "");
  setFormValue(form, "web_base_url", config.web_base_url || "");
  setFormValue(form, "api_username", config.api_username || "");
  setFormValue(form, "api_password", "");
  resetSecretInput(form.elements.api_password);
  setFormValue(form, "import_timeout_seconds", config.import_timeout_seconds ?? 1800);
  form.elements.update_existing.checked = Boolean(config.update_existing);
  form.elements.skip_duplicates.checked = config.skip_duplicates !== false;
  setFormValue(form, "reply_text", config.reply_text || "");
  setFormValue(form, "reply_delete_after_seconds", config.reply_delete_after_seconds ?? 0);
  setFormLines(form, "import_command_prefixes", config.import_command_prefixes || ["/import"]);
  form.elements.channel_enabled.checked = Boolean(config.channel_enabled);
  setFormValue(form, "channel_chat", config.channel_chat || "");
  setFormValue(form, "channel_url_prefix", config.channel_url_prefix || "");
  setFormValue(form, "channel_source_site", config.channel_source_site || "");
  setFormValue(form, "channel_forum_id", config.channel_forum_id || "");
  setFormValue(form, "channel_forum_type", config.channel_forum_type || "");
  setFormValue(form, "channel_batch_size", config.channel_batch_size ?? 500);
  form.elements.channel_enrich_images.checked = config.channel_enrich_images !== false;
  if (form.elements.channel_auto_push_subscribed_actors) {
    form.elements.channel_auto_push_subscribed_actors.checked = Boolean(config.channel_auto_push_subscribed_actors);
  }
  form.elements.channel_export_enabled.checked = Boolean(config.channel_export_enabled);
  setFormValue(form, "channel_export_chat", config.channel_export_chat || "");
  setFormValue(form, "channel_export_weekday", String(config.channel_export_weekday ?? 4));
  setFormValue(form, "channel_export_time", config.channel_export_time || "12:00");
  setFormValue(form, "channel_export_source_site", config.channel_export_source_site || "ltx");
  form.elements.avdb_enabled.checked = Boolean(config.avdb_enabled);
  setFormValue(form, "avdb_interval_hours", config.avdb_interval_hours ?? 4);
  setFormValue(form, "avdb_repo", config.avdb_repo || "");
  setFormValue(form, "avdb_asset_pattern", config.avdb_asset_pattern || "");
  setFormValue(form, "avdb_source_site", config.avdb_source_site || "ltx");
  const stateTag = document.getElementById("magnetImportModuleState");
  stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
  stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  const passwordTag = document.getElementById("magnetImportPasswordState");
  passwordTag.textContent = config.has_api_password ? "已配置密码" : "未配置密码";
  passwordTag.className = `tag ${config.has_api_password ? "enabled" : "disabled"}`;
  const metrics = module.metrics || {};
  document.getElementById("magnetImportCount").textContent = `累计导入 ${metrics.imported || 0} 次`;
  const last = metrics.last || {};
  document.getElementById("magnetImportLast").textContent = last.file
    ? `最近：${last.at || ""} ${last.file} · ${MAGNET_IMPORT_STATUS[last.status] || last.status}${last.detail ? ` · ${last.detail}` : ""}`
    : "暂无导入记录";
  const channel = metrics.channel || {};
  document.getElementById("magnetChannelCount").textContent = `频道累计新增 ${channel.imported || 0} 条`;
  const pushCountEl = document.getElementById("magnetChannelPushCount");
  if (pushCountEl) {
    const pushCount = Number(channel.pushed || 0);
    pushCountEl.textContent = config.channel_auto_push_subscribed_actors
      ? `订阅自动推送 ${pushCount} 部`
      : `订阅自动推送已关闭（累计 ${pushCount}）`;
    pushCountEl.className = `tag${config.channel_auto_push_subscribed_actors ? " enabled" : ""}`;
  }
  document.getElementById("magnetChannelCursor").textContent = `已处理到消息 #${channel.last_message_id || 0}`;
  const scanButton = document.getElementById("magnetChannelFullScan");
  scanButton.disabled = Boolean(channel.scanning) || !module.enabled || !config.channel_enabled;
  scanButton.textContent = channel.scanning ? "频道扫描中…" : "全量提取频道";
  document.getElementById("magnetChannelRebuild").disabled = scanButton.disabled;
  const exportState = metrics.channel_export || {};
  document.getElementById("magnetExportCursor").textContent = `已导出到记录 #${exportState.last_record_id || 0}`;
  const avdb = metrics.avdb || {};
  document.getElementById("magnetAvdbTag").textContent = `AVDB 版本 ${avdb.last_tag || "-"}`;
  document.getElementById("magnetAvdbCount").textContent = `AVDB 累计新增 ${avdb.imported || 0} 条`;
  document.getElementById("magnetAvdbCheck").disabled = Boolean(avdb.running) || !module.enabled;
  document.getElementById("magnetAvdbCheck").textContent = avdb.running ? "AVDB 处理中…" : "立即检查更新";
  document.getElementById("magnetAvdbRebuild").disabled = Boolean(avdb.running) || !module.enabled;
  document.getElementById("magnetAvdbUpdate").disabled = Boolean(avdb.running) || !module.enabled;
  const avdbLast = avdb.last || {};
  const avdbSchedule = config.avdb_enabled ? `每 ${config.avdb_interval_hours ?? 4} 小时检查` : "定时检查未启用";
  document.getElementById("magnetAvdbLast").textContent = avdbLast.status
    ? `AVDB：${avdbSchedule} · 最近检查 ${avdb.last_check_at || "-"} · ${avdbLast.at || ""} ${avdbLast.detail || avdbLast.status}`
    : `AVDB：${avdbSchedule} · 暂无记录`;
  document.getElementById("magnetChannelExportNow").disabled = Boolean(exportState.running) || !module.enabled;
  const exportLast = exportState.last || {};
  const exportSchedule = config.channel_export_enabled
    ? `每${["周一", "周二", "周三", "周四", "周五", "周六", "周日"][config.channel_export_weekday ?? 4]} ${config.channel_export_time || "12:00"} 有新记录时全量导出`
    : "定时导出未启用";
  document.getElementById("magnetExportLast").textContent = exportLast.status
    ? `${exportSchedule} · 最近：${exportLast.at || ""} · ${exportLast.detail || exportLast.status}`
    : `${exportSchedule} · 暂无导出记录`;
  const channelLast = channel.last || {};
  document.getElementById("magnetChannelLast").textContent = channelLast.status
    ? `频道：${channelLast.at || ""} · ${MAGNET_IMPORT_STATUS[channelLast.status] || channelLast.status}${channelLast.detail ? ` · ${channelLast.detail}` : ""}`
    : "频道来源暂无记录";
  document.getElementById("magnetImportSaveState").textContent = notice || "保存后新收到的文件会使用新配置。";
  if (!document.getElementById("magnetImportHistoryDialog")?.classList.contains("hidden")) {
    renderMagnetImportHistoryList();
  }
  if (!document.getElementById("magnetChannelHistoryDialog")?.classList.contains("hidden")) {
    const prev = magnetChannelHistoryState.data;
    const totalChanged = prev && Number(channel.history_total ?? -1) !== Number(prev.total ?? -1);
    const cursorChanged = prev && Number(channel.last_message_id ?? -1) !== Number(prev.last_message_id ?? -1);
    const pushedChanged = prev && Number(channel.pushed ?? -1) !== Number(prev.pushed ?? -1);
    if ((totalChanged || cursorChanged || pushedChanged) && !magnetChannelHistoryState.loading && !magnetChannelHistoryState.syncing) {
      void fetchMagnetChannelHistoryPage({ silent: true, scrollTop: false });
    } else {
      renderMagnetChannelHistoryList();
    }
  }
}

function collectMagnetImportSettings() {
  const form = document.getElementById("magnetImportSettingsForm");
  const data = {
    watch_chats: splitLines(form.elements.watch_chats.value),
    sender_usernames: splitLines(form.elements.sender_usernames.value).map((item) => item.replace(/^@/, "")),
    sender_ids: splitLines(form.elements.sender_ids.value),
    file_name_pattern: form.elements.file_name_pattern.value.trim(),
    max_file_size_mb: Number(form.elements.max_file_size_mb.value || 2048),
    download_retries: Number(form.elements.download_retries.value || 5),
    api_base_url: form.elements.api_base_url.value.trim(),
    web_base_url: form.elements.web_base_url.value.trim(),
    api_username: form.elements.api_username.value.trim(),
    import_timeout_seconds: Number(form.elements.import_timeout_seconds.value || 1800),
    update_existing: form.elements.update_existing.checked,
    skip_duplicates: form.elements.skip_duplicates.checked,
    reply_text: form.elements.reply_text.value.trim(),
    reply_delete_after_seconds: Number(form.elements.reply_delete_after_seconds.value || 0),
    import_command_prefixes: splitLines(form.elements.import_command_prefixes.value),
    channel_enabled: form.elements.channel_enabled.checked,
    channel_chat: form.elements.channel_chat.value.trim(),
    channel_url_prefix: form.elements.channel_url_prefix.value.trim(),
    channel_source_site: form.elements.channel_source_site.value.trim(),
    channel_forum_id: form.elements.channel_forum_id.value.trim(),
    channel_forum_type: form.elements.channel_forum_type.value.trim(),
    channel_batch_size: Number(form.elements.channel_batch_size.value || 500),
    channel_enrich_images: form.elements.channel_enrich_images.checked,
    channel_auto_push_subscribed_actors: Boolean(form.elements.channel_auto_push_subscribed_actors?.checked),
    channel_export_enabled: form.elements.channel_export_enabled.checked,
    channel_export_chat: form.elements.channel_export_chat.value.trim(),
    channel_export_weekday: Number(form.elements.channel_export_weekday.value || 4),
    channel_export_time: form.elements.channel_export_time.value || "12:00",
    channel_export_source_site: form.elements.channel_export_source_site.value.trim(),
    avdb_enabled: form.elements.avdb_enabled.checked,
    avdb_interval_hours: Number(form.elements.avdb_interval_hours.value || 4),
    avdb_repo: form.elements.avdb_repo.value.trim(),
    avdb_asset_pattern: form.elements.avdb_asset_pattern.value.trim(),
    avdb_source_site: form.elements.avdb_source_site.value.trim(),
  };
  const password = form.elements.api_password.value;
  if (password) data.api_password = password;
  return data;
}

async function saveMagnetImportConfig() {
  const result = await putJson("/api/modules/magnet_import", { config: collectMagnetImportSettings() });
  const index = state.modules.findIndex((module) => module.id === "magnet_import");
  if (index >= 0) state.modules[index] = result.module;
  fillMagnetImportSettings(result.module, result.ok ? "已保存，新收到的文件会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

async function startMagnetChannelScan(rebuild = false) {
  const source = findModule("magnet_import")?.config?.channel_source_site || "频道";
  const question = rebuild
    ? `先删除 MagnetBoard 中来源为 ${source} 的全部记录，再从频道第一条消息重新解析导入（用于修正无码标记、补封面）？记录 id 会变化。`
    : "从频道第一条消息开始全量提取并导入 MagnetBoard？已存在的记录会被跳过。";
  if (!window.confirm(question)) return;
  const notice = document.getElementById("magnetImportSaveState");
  try {
    const result = await postJson("/api/modules/magnet_import/channel-scan", { full: true, rebuild });
    const index = state.modules.findIndex((module) => module.id === "magnet_import");
    if (index >= 0 && result.module) state.modules[index] = result.module;
    if (result.module) fillMagnetImportSettings(result.module, "频道全量提取已开始，进度见上方频道状态。");
  } catch (error) {
    notice.textContent = error.message;
  }
}

async function runMagnetChannelExport() {
  if (!window.confirm("立即导出该来源的全部记录并发送到群？")) return;
  const notice = document.getElementById("magnetImportSaveState");
  const button = document.getElementById("magnetChannelExportNow");
  button.disabled = true;
  try {
    const result = await postJson("/api/modules/magnet_import/channel-export", {});
    notice.textContent = result.result?.detail || "导出完成";
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    await refreshModules();
    const module = findModule("magnet_import");
    if (module) fillMagnetImportSettings(module, notice.textContent);
  }
}

document.getElementById("magnetChannelFullScan").addEventListener("click", () => startMagnetChannelScan(false));
document.getElementById("magnetChannelRebuild").addEventListener("click", () => startMagnetChannelScan(true));
document.getElementById("magnetChannelExportNow").addEventListener("click", runMagnetChannelExport);

async function startMagnetAvdbRun(rebuild = false, updateExisting = false) {
  const source = findModule("magnet_import")?.config?.avdb_source_site || "ltx";
  const question = rebuild
    ? `先删除 MagnetBoard 中来源为 ${source} 的全部记录，再下载最新资源包重新导入？记录 id 会变化。`
    : updateExisting
      ? `下载最新资源包重新导入，并用资源包数据更新 MagnetBoard 中已有的 ${source} 记录（记录 id 不变）？`
      : "立即检查 GitHub 最新资源包并导入（版本未变化则不处理）？";
  if (!window.confirm(question)) return;
  const notice = document.getElementById("magnetImportSaveState");
  try {
    const result = await postJson("/api/modules/magnet_import/avdb-run", { force: false, rebuild, update_existing: updateExisting });
    const index = state.modules.findIndex((module) => module.id === "magnet_import");
    if (index >= 0 && result.module) state.modules[index] = result.module;
    if (result.module) fillMagnetImportSettings(result.module, "AVDB 任务已开始，进度见 AVDB 状态行（刷新页面更新）。");
  } catch (error) {
    notice.textContent = error.message;
  }
}

document.getElementById("magnetAvdbCheck").addEventListener("click", () => startMagnetAvdbRun(false));
document.getElementById("magnetAvdbRebuild").addEventListener("click", () => startMagnetAvdbRun(true));
document.getElementById("magnetAvdbUpdate").addEventListener("click", () => startMagnetAvdbRun(false, true));

const MAGNET_IMPORT_MODE_LABELS = {
  auto: "群聊自动",
  channel: "频道 CSV",
  manual: "手动 /import",
};

const magnetHistoryState = {
  status: "all",
  query: "",
  loading: false,
};

function syncMagnetHistoryScrollLock() {
  const notifySheetOpen =
    window.innerWidth <= 640 &&
    !document.getElementById("notifyPanel")?.classList.contains("hidden");
  const anyOpen =
    notifySheetOpen ||
    !document.getElementById("changelogDialog")?.classList.contains("hidden") ||
    !document.getElementById("groupModerationAuditDialog")?.classList.contains("hidden") ||
    !document.getElementById("magnetImportHistoryDialog")?.classList.contains("hidden") ||
    !document.getElementById("magnetChannelHistoryDialog")?.classList.contains("hidden") ||
    !document.getElementById("moduleExportDialog")?.classList.contains("hidden") ||
    !document.getElementById("moduleImportDialog")?.classList.contains("hidden") ||
    !document.getElementById("appearanceModal")?.classList.contains("hidden") ||
    Boolean(document.querySelector(".is-modal-open"));
  document.documentElement.classList.toggle("modal-open-body", anyOpen);
  document.body.classList.toggle("modal-open-body", anyOpen);
}

function formatMagnetImportDetail(detail) {
  const raw = String(detail || "").trim();
  if (!raw) return { stats: [], text: "" };
  if (raw.startsWith("{") && raw.endsWith("}")) {
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const data = parsed.data && typeof parsed.data === "object" ? parsed.data : parsed;
        const stats = [];
        const pickNum = (...keys) => {
          for (const key of keys) {
            if (data[key] === undefined || data[key] === null) continue;
            if (Array.isArray(data[key])) return data[key].length;
            const num = Number(data[key]);
            if (Number.isFinite(num)) return num;
          }
          return null;
        };
        const total = pickNum("total_records", "total");
        const imported = pickNum("imported_records", "posts_imported", "imported");
        const updated = pickNum("updated_records", "posts_updated", "updated");
        const skipped = pickNum("skipped_records", "posts_skipped", "skipped");
        const errors = pickNum("error_records", "errors");
        const elapsed = pickNum("processing_time");
        if (total !== null) stats.push({ label: `共 ${total} 条`, tone: "neutral" });
        if (imported !== null) stats.push({ label: `新增 ${imported}`, tone: imported > 0 ? "ok" : "neutral" });
        if (updated !== null && updated > 0) stats.push({ label: `更新 ${updated}`, tone: "accent" });
        if (skipped !== null) stats.push({ label: `跳过 ${skipped}`, tone: "neutral" });
        if (errors !== null && errors > 0) stats.push({ label: `错误 ${errors}`, tone: "err" });
        if (elapsed !== null) stats.push({ label: `耗时 ${elapsed.toFixed(1)}s`, tone: "neutral" });
        if (stats.length) return { stats, text: "" };
      }
    } catch (_err) {
      // 非 JSON 或截断的 JSON 回退到纯文本展示
    }
  }
  return { stats: [], text: raw };
}

function magnetHistoryModeLabel(item) {
  const base = MAGNET_IMPORT_MODE_LABELS[item.mode] || "自动监听";
  return item.kind === "posts" ? `${base} · 综合帖子` : base;
}

function magnetHistoryChatLabel(chatId) {
  const id = String(chatId || "").trim();
  if (!id) return "";
  if (typeof groupMetaForId === "function") {
    const meta = groupMetaForId(id);
    if (meta && meta.title && meta.title !== id) return meta.title;
  }
  return id;
}

function magnetHistoryStatusTone(status) {
  if (status === "imported") return "ok";
  if (status === "failed") return "err";
  if (status === "skipped") return "warn";
  return "muted";
}

function renderMagnetImportHistoryList() {
  const listEl = document.getElementById("magnetImportHistoryList");
  const metaEl = document.getElementById("magnetImportHistoryMeta");
  const footEl = document.getElementById("magnetImportHistoryFootHint");
  if (!listEl || !metaEl) return;

  const module = findModule("magnet_import");
  const metrics = module?.metrics || {};
  const history = Array.isArray(metrics.history) ? metrics.history : [];
  const last = metrics.last || {};
  const totalImported = Number(metrics.imported || 0);

  let okCount = 0;
  let failCount = 0;
  let skipCount = 0;
  history.forEach((item) => {
    if (item.status === "imported") okCount += 1;
    else if (item.status === "failed" || item.status === "cancelled") failCount += 1;
    else if (item.status === "skipped") skipCount += 1;
  });

  const q = magnetHistoryState.query.trim().toLowerCase();
  const filtered = history.filter((item) => {
    const st = String(item.status || "");
    if (magnetHistoryState.status === "imported" && st !== "imported") return false;
    if (magnetHistoryState.status === "failed" && st !== "failed" && st !== "cancelled") return false;
    if (magnetHistoryState.status === "skipped" && st !== "skipped") return false;
    if (!q) return true;
    const hay = [
      item.file,
      item.at,
      item.detail,
      item.chat_id,
      magnetHistoryChatLabel(item.chat_id),
      magnetHistoryModeLabel(item),
      MAGNET_IMPORT_STATUS[st] || st,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });

  metaEl.innerHTML = `
    <span class="tag enabled">累计成功 ${totalImported} 次</span>
    <span class="tag">已记录 ${history.length} 条</span>
    ${okCount ? `<span class="tag">成功 ${okCount}</span>` : ""}
    ${failCount ? `<span class="tag disabled">失败 ${failCount}</span>` : ""}
    ${skipCount ? `<span class="tag">跳过 ${skipCount}</span>` : ""}
    ${q || magnetHistoryState.status !== "all" ? `<span class="tag">当前显示 ${filtered.length} 条</span>` : ""}
  `;

  if (footEl) {
    footEl.textContent = magnetHistoryState.loading
      ? "正在从服务端同步最新导入记录…"
      : "按时间倒序保留最近 200 条 CSV 导入记录。";
  }

  const activeBanner =
    last.file && (last.status === "downloading" || last.status === "importing")
      ? `
        <div class="magnet-history-active-banner">
          <span class="magnet-history-badge accent">${escapeHtml(MAGNET_IMPORT_STATUS[last.status] || last.status)}</span>
          <strong class="magnet-history-file" title="${escapeAttr(last.file)}">${escapeHtml(last.file)}</strong>
          <span class="magnet-history-time">${escapeHtml(last.at || "")}</span>
        </div>
      `
      : "";

  if (!filtered.length) {
    const emptyMsg = history.length
      ? "没有符合当前筛选条件的导入记录。"
      : "暂无 CSV 导入记录。收到匹配的群聊 / 频道 CSV 文件或执行 /import 后会显示在这里。";
    listEl.innerHTML = `${activeBanner}<div class="empty-state">${escapeHtml(emptyMsg)}</div>`;
    return;
  }

  const rowsHtml = filtered
    .map((item) => {
      const status = String(item.status || "");
      const statusLabel = MAGNET_IMPORT_STATUS[status] || status || "未知";
      const tone = magnetHistoryStatusTone(status);
      const file = String(item.file || "未命名文件");
      const at = String(item.at || "-");
      const modeLabel = magnetHistoryModeLabel(item);
      const chatLabel = magnetHistoryChatLabel(item.chat_id);
      const msgTag = item.message_id ? `#${item.message_id}` : "";
      const parsed = formatMagnetImportDetail(item.detail);
      const statsHtml = parsed.stats.length
        ? `<div class="magnet-history-stats">${parsed.stats
            .map((s) => `<span class="magnet-history-stat ${s.tone}">${escapeHtml(s.label)}</span>`)
            .join("")}</div>`
        : "";
      const textHtml = parsed.text
        ? `<p class="magnet-history-detail ${tone === "err" ? "is-error" : ""}">${escapeHtml(parsed.text)}</p>`
        : "";
      return `
        <article class="magnet-history-item">
          <div class="magnet-history-head">
            <div class="magnet-history-title-wrap">
              <span class="magnet-history-badge ${tone}">${escapeHtml(statusLabel)}</span>
              <strong class="magnet-history-file" title="${escapeAttr(file)}">${escapeHtml(file)}</strong>
            </div>
            <time class="magnet-history-time">${escapeHtml(at)}</time>
          </div>
          <div class="magnet-history-sub">
            <span class="magnet-history-chip">${escapeHtml(modeLabel)}</span>
            ${chatLabel ? `<span class="magnet-history-chip" title="${escapeAttr(String(item.chat_id || ""))}">${escapeHtml(chatLabel)}</span>` : ""}
            ${msgTag ? `<span class="magnet-history-chip mono">${escapeHtml(msgTag)}</span>` : ""}
          </div>
          ${statsHtml}
          ${textHtml}
        </article>
      `;
    })
    .join("");

  listEl.innerHTML = `${activeBanner}${rowsHtml}`;
}

async function refreshMagnetImportHistory(silent = false) {
  const refreshBtn = document.getElementById("magnetImportHistoryRefresh");
  magnetHistoryState.loading = true;
  if (refreshBtn) refreshBtn.disabled = true;
  renderMagnetImportHistoryList();
  try {
    const updated = await getJson("/api/modules/magnet_import");
    if (updated && updated.id === "magnet_import") {
      const idx = state.modules.findIndex((item) => item.id === "magnet_import");
      if (idx >= 0) state.modules[idx] = updated;
      else state.modules.push(updated);
      if (document.getElementById("moduleMagnetImport")?.classList.contains("active")) {
        fillMagnetImportSettings(updated);
      }
    }
  } catch (error) {
    if (!silent) showToast(`刷新导入记录失败：${error.message}`, "error");
  } finally {
    magnetHistoryState.loading = false;
    if (refreshBtn) refreshBtn.disabled = false;
    renderMagnetImportHistoryList();
  }
}

function openMagnetImportHistoryDialog() {
  const dialog = document.getElementById("magnetImportHistoryDialog");
  if (!dialog) return;
  magnetHistoryState.status = "all";
  magnetHistoryState.query = "";
  const searchInput = document.getElementById("magnetImportHistorySearch");
  if (searchInput) searchInput.value = "";
  document.querySelectorAll("#magnetImportHistoryFilter .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.historyStatus === "all");
  });
  dialog.classList.remove("hidden");
  const body = dialog.querySelector(".glass-dialog-body");
  if (body) body.scrollTop = 0;
  syncMagnetHistoryScrollLock();
  renderMagnetImportHistoryList();
  void refreshMagnetImportHistory(true);
}

function closeMagnetImportHistoryDialog() {
  const dialog = document.getElementById("magnetImportHistoryDialog");
  if (!dialog || dialog.classList.contains("hidden")) return false;
  dialog.classList.add("hidden");
  syncMagnetHistoryScrollLock();
  return true;
}

document.getElementById("magnetImportHistoryBtn")?.addEventListener("click", openMagnetImportHistoryDialog);
document.querySelectorAll("[data-close-magnet-history]").forEach((el) => {
  el.addEventListener("click", () => closeMagnetImportHistoryDialog());
});
document.getElementById("magnetImportHistoryFilter")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-history-status]");
  if (!btn) return;
  magnetHistoryState.status = btn.dataset.historyStatus || "all";
  document.querySelectorAll("#magnetImportHistoryFilter .seg-btn").forEach((item) => {
    item.classList.toggle("active", item === btn);
  });
  renderMagnetImportHistoryList();
});
document.getElementById("magnetImportHistorySearch")?.addEventListener("input", (event) => {
  magnetHistoryState.query = event.currentTarget.value || "";
  renderMagnetImportHistoryList();
});
document.getElementById("magnetImportHistoryRefresh")?.addEventListener("click", () => {
  void refreshMagnetImportHistory(false);
});

const MAGNET_CHANNEL_MODE_LABELS = {
  live: "实时监听",
  catchup: "启动补漏",
  full: "全量提取",
  rebuild: "全量重建",
  backfill: "momo 历史",
};

const magnetChannelHistoryState = {
  status: "all",
  query: "",
  page: 1,
  pageSize: 20,
  loading: false,
  syncing: false,
  error: "",
  requestSeq: 0,
  searchTimer: null,
  data: null,
};

function normalizeSafeHttpUrl(raw) {
  const text = String(raw || "").trim();
  if (!text) return "";
  try {
    const parsed = new URL(text);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
    return parsed.href;
  } catch (_err) {
    return "";
  }
}

function buildMomoMovieSearchUrl(config, item) {
  const rawBase = String(config?.web_base_url || config?.api_base_url || "").trim().replace(/\/+$/, "");
  const safeBase = normalizeSafeHttpUrl(rawBase);
  if (!safeBase) return "";
  const keyword = String(item?.code || item?.title || "").trim();
  if (!keyword) return "";
  const baseNoSlash = safeBase.replace(/\/+$/, "");
  return `${baseNoSlash}/data?search=${encodeURIComponent(keyword)}`;
}

function buildChannelHistoryPageTokens(current, total) {
  const safeTotal = Math.max(1, Number(total || 1));
  const safeCurrent = Math.min(Math.max(1, Number(current || 1)), safeTotal);
  if (safeTotal <= 7) {
    return Array.from({ length: safeTotal }, (_, idx) => idx + 1);
  }
  const pages = new Set([1, safeTotal, safeCurrent]);
  if (safeCurrent <= 3) {
    pages.add(2);
    pages.add(3);
    pages.add(4);
  } else if (safeCurrent >= safeTotal - 2) {
    pages.add(safeTotal - 3);
    pages.add(safeTotal - 2);
    pages.add(safeTotal - 1);
  } else {
    pages.add(safeCurrent - 1);
    pages.add(safeCurrent + 1);
  }
  const sorted = Array.from(pages).filter((p) => p >= 1 && p <= safeTotal).sort((a, b) => a - b);
  const tokens = [];
  for (let i = 0; i < sorted.length; i += 1) {
    if (i > 0 && sorted[i] - sorted[i - 1] > 1) tokens.push("...");
    tokens.push(sorted[i]);
  }
  return tokens;
}

function renderMagnetChannelHistoryPagination(pageData) {
  const pagerEl = document.getElementById("magnetChannelHistoryPagination");
  if (!pagerEl) return;
  const filteredTotal = Number(pageData?.filtered_total || 0);
  if (!pageData || filteredTotal <= 0) {
    pagerEl.classList.add("hidden");
    pagerEl.innerHTML = "";
    return;
  }
  const page = Math.max(1, Number(pageData.page || magnetChannelHistoryState.page || 1));
  const pageSize = Math.max(1, Number(pageData.page_size || magnetChannelHistoryState.pageSize || 20));
  const totalPages = Math.max(1, Number(pageData.total_pages || 1));
  const startIdx = (page - 1) * pageSize + 1;
  const endIdx = Math.min(filteredTotal, page * pageSize);
  const busy = Boolean(magnetChannelHistoryState.loading || magnetChannelHistoryState.syncing);
  const tokens = buildChannelHistoryPageTokens(page, totalPages);
  const sizeOptions = [20, 50, 100]
    .map((size) => `<option value="${size}"${size === pageSize ? " selected" : ""}>${size} 条/页</option>`)
    .join("");
  const pageButtonsHtml = tokens
    .map((token) => {
      if (token === "...") {
        return `<span class="magnet-pager-ellipsis" aria-hidden="true">…</span>`;
      }
      const isCurrent = token === page;
      return `<button type="button" class="magnet-pager-btn magnet-pager-num${isCurrent ? " active" : ""}" data-channel-page="${token}"${
        isCurrent ? ' aria-current="page"' : ""
      }${busy ? " disabled" : ""}>${token}</button>`;
    })
    .join("");

  pagerEl.classList.remove("hidden");
  pagerEl.innerHTML = `
    <div class="magnet-pager-info">
      <span class="magnet-pager-range">第 ${startIdx}–${endIdx} 条 / 共 ${filteredTotal} 条</span>
      <label class="magnet-pager-size-wrap">
        <select id="magnetChannelHistoryPageSize" class="magnet-pager-size" aria-label="每页显示条数"${busy ? " disabled" : ""}>
          ${sizeOptions}
        </select>
      </label>
    </div>
    <div class="magnet-pager-controls">
      <button type="button" class="magnet-pager-btn" data-channel-page="1" title="首页" aria-label="首页"${page <= 1 || busy ? " disabled" : ""}>«</button>
      <button type="button" class="magnet-pager-btn" data-channel-page="${Math.max(1, page - 1)}"${page <= 1 || busy ? " disabled" : ""}>上一页</button>
      <div class="magnet-pager-pages">${pageButtonsHtml}</div>
      <span class="magnet-pager-mobile-status">${page} / ${totalPages}</span>
      <button type="button" class="magnet-pager-btn" data-channel-page="${Math.min(totalPages, page + 1)}"${page >= totalPages || busy ? " disabled" : ""}>下一页</button>
      <button type="button" class="magnet-pager-btn" data-channel-page="${totalPages}" title="末页" aria-label="末页"${page >= totalPages || busy ? " disabled" : ""}>»</button>
      ${
        totalPages > 1
          ? `
            <form id="magnetChannelHistoryJumpForm" class="magnet-pager-jump">
              <input type="number" min="1" max="${totalPages}" inputmode="numeric" placeholder="页码" aria-label="跳转页码"${busy ? " disabled" : ""} />
              <button type="submit" class="magnet-pager-btn"${busy ? " disabled" : ""}>跳转</button>
            </form>
          `
          : ""
      }
    </div>
  `;
}

function renderMagnetChannelHistoryList() {
  const listEl = document.getElementById("magnetChannelHistoryList");
  const metaEl = document.getElementById("magnetChannelHistoryMeta");
  const footEl = document.getElementById("magnetChannelHistoryFootHint");
  if (!listEl || !metaEl) return;

  const module = findModule("magnet_import");
  const config = module?.config || {};
  const channel = module?.metrics?.channel || {};
  const pageData = magnetChannelHistoryState.data;
  const items = Array.isArray(pageData?.items) ? pageData.items : [];
  const counts = pageData?.counts || channel.history_counts || {};
  const totalCount = Number(pageData?.total ?? channel.history_total ?? 0);
  const filteredTotal = Number(pageData?.filtered_total ?? totalCount);
  const currentPage = Number(pageData?.page ?? magnetChannelHistoryState.page ?? 1);
  const totalPages = Math.max(1, Number(pageData?.total_pages ?? 1));
  const last = (channel.last && Object.keys(channel.last).length ? channel.last : pageData?.last) || {};
  const scanning = Boolean(channel.scanning ?? pageData?.scanning);
  const totalImported = Number(channel.imported ?? pageData?.imported ?? 0);
  const lastMessageId = Number(channel.last_message_id ?? pageData?.last_message_id ?? 0);

  const okCount = Number(counts.imported || 0);
  const pushedCount = Number(counts.pushed || 0);
  const skipCount = Number(counts.skipped || 0);
  const failCount = Number(counts.failed || 0);
  const q = magnetChannelHistoryState.query.trim();

  metaEl.innerHTML = `
    <span class="tag enabled">频道累计新增 ${totalImported} 条</span>
    <span class="tag">已处理到 #${lastMessageId}</span>
    <span class="tag">全量记录 ${totalCount} 条</span>
    ${okCount ? `<span class="tag">成功 ${okCount}</span>` : ""}
    ${pushedCount ? `<span class="tag enabled">已推 CD2 ${pushedCount}</span>` : ""}
    ${skipCount ? `<span class="tag">跳过 ${skipCount}</span>` : ""}
    ${failCount ? `<span class="tag disabled">失败 ${failCount}</span>` : ""}
    ${q || magnetChannelHistoryState.status !== "all" ? `<span class="tag">匹配 ${filteredTotal} 条</span>` : ""}
    ${filteredTotal > 0 ? `<span class="tag">第 ${currentPage} / ${totalPages} 页</span>` : ""}
  `;

  if (footEl) {
    if (magnetChannelHistoryState.syncing) {
      footEl.textContent = "正在从 momo 全量回填历史频道导入记录，请稍候…";
    } else if (magnetChannelHistoryState.loading) {
      footEl.textContent = `正在加载第 ${magnetChannelHistoryState.page} 页频道监控记录…`;
    } else if (magnetChannelHistoryState.error) {
      footEl.textContent = `加载失败：${magnetChannelHistoryState.error}`;
    } else {
      const targetBase = String(config.web_base_url || config.api_base_url || "").trim();
      footEl.textContent = targetBase
        ? "全量保留频道监控记录（按消息倒序分页浏览）；点击条目直达 momo 搜索相关影片（需在浏览器登录 momo）。"
        : "全量保留频道监控记录（按消息倒序分页浏览）；配置 MagnetBoard / momo 地址后可点击直达影片页。";
    }
  }

  const activeBanner = scanning
    ? `
      <div class="magnet-history-active-banner">
        <span class="magnet-history-badge accent">${escapeHtml(MAGNET_IMPORT_STATUS[last.status] || "扫描中")}</span>
        <strong class="magnet-history-file">${escapeHtml(last.detail || "频道扫描进行中…")}</strong>
        <span class="magnet-history-time">${escapeHtml(last.at || "")}</span>
      </div>
    `
    : "";

  if (!items.length) {
    let emptyMsg = "暂无频道监控记录。启用频道来源后，实时监听与补漏导入的影片会显示在这里。";
    if (magnetChannelHistoryState.syncing) {
      emptyMsg = "正在从 momo 全量回填历史频道记录…";
    } else if (magnetChannelHistoryState.loading && !pageData) {
      emptyMsg = "正在加载频道监控记录…";
    } else if (magnetChannelHistoryState.error) {
      emptyMsg = `加载频道监控记录失败：${magnetChannelHistoryState.error}`;
    } else if (totalCount > 0) {
      emptyMsg = "没有符合当前筛选条件的监控记录。";
    }
    listEl.innerHTML = `${activeBanner}<div class="empty-state">${escapeHtml(emptyMsg)}</div>`;
    renderMagnetChannelHistoryPagination(pageData);
    return;
  }

  const rowsHtml = items
    .map((item) => {
      const status = String(item.status || "");
      const statusLabel = MAGNET_IMPORT_STATUS[status] || status || "未知";
      const tone = magnetHistoryStatusTone(status);
      const code = String(item.code || "").trim();
      const rawTitle = String(item.title || "").trim();
      const msgId = item.message_id ? `#${item.message_id}` : "";
      let displayTitle = rawTitle;
      if (code && rawTitle) {
        if (rawTitle.toUpperCase() === code.toUpperCase()) {
          displayTitle = "";
        } else {
          const stripped = rawTitle.replace(new RegExp(`^${escapeRegExp(code)}[\\s:：·\\-]+`, "i"), "").trim();
          if (stripped) displayTitle = stripped;
        }
      }
      if (!displayTitle && !code) {
        displayTitle = msgId ? `频道消息 ${msgId}` : "未命名帖子";
      }
      const at = String(item.at || "-");
      const modeLabel = MAGNET_CHANNEL_MODE_LABELS[item.mode] || "频道监控";
      const sizeText = String(item.size || "").trim();
      const detail = String(item.detail || "").trim();
      const pushStatus = String(item.push_status || "").trim();
      const pushActors = String(item.push_actors || "").trim();
      const pushDetail = String(item.push_detail || "").trim();
      let pushChipHtml = "";
      if (pushStatus === "pushed") {
        const label = pushActors ? `已推 CD2 · ${pushActors}` : "已推 CD2";
        pushChipHtml = `<span class="magnet-history-chip ok">${escapeHtml(label)}</span>`;
      } else if (pushStatus === "skipped" && pushActors) {
        pushChipHtml = `<span class="magnet-history-chip warn">${escapeHtml(`订阅跳过 · ${pushActors}`)}</span>`;
      } else if (pushStatus === "failed") {
        const label = pushActors ? `推 CD2 失败 · ${pushActors}` : "推 CD2 失败";
        pushChipHtml = `<span class="magnet-history-chip err">${escapeHtml(label)}</span>`;
      }
      const momoUrl = buildMomoMovieSearchUrl(config, item);
      const tgUrl = normalizeSafeHttpUrl(item.url);
      const clickableAttrs = momoUrl
        ? ` data-momo-url="${escapeAttr(momoUrl)}" tabindex="0" role="link" title="点击前往 momo 搜索 ${escapeAttr(code || rawTitle)}"`
        : "";
      const actionsHtml =
        momoUrl || tgUrl
          ? `
            <div class="magnet-channel-actions">
              <span class="magnet-channel-hint">${momoUrl ? "点击卡片直达 momo 搜索该影片" : ""}</span>
              <div class="magnet-channel-action-btns">
                ${
                  momoUrl
                    ? `<a class="magnet-channel-link is-primary" href="${escapeAttr(momoUrl)}" target="_blank" rel="noopener noreferrer" data-channel-ext-link>在 momo 查看 ↗</a>`
                    : ""
                }
                ${
                  tgUrl
                    ? `<a class="magnet-channel-link" href="${escapeAttr(tgUrl)}" target="_blank" rel="noopener noreferrer" data-channel-ext-link>Telegram 原帖 ↗</a>`
                    : ""
                }
              </div>
            </div>
          `
          : "";
      return `
        <article class="magnet-history-item${momoUrl ? " is-clickable" : ""}"${clickableAttrs}>
          <div class="magnet-history-head">
            <div class="magnet-history-title-wrap">
              <span class="magnet-history-badge ${tone}">${escapeHtml(statusLabel)}</span>
              ${code ? `<span class="magnet-channel-code">${escapeHtml(code)}</span>` : ""}
              ${displayTitle ? `<strong class="magnet-history-file magnet-history-title-text" title="${escapeAttr(rawTitle || displayTitle)}">${escapeHtml(displayTitle)}</strong>` : ""}
            </div>
            <time class="magnet-history-time">${escapeHtml(at)}</time>
          </div>
          <div class="magnet-history-sub">
            <span class="magnet-history-chip">${escapeHtml(modeLabel)}</span>
            ${msgId ? `<span class="magnet-history-chip mono">${escapeHtml(msgId)}</span>` : ""}
            ${sizeText ? `<span class="magnet-history-chip mono">${escapeHtml(sizeText)}</span>` : ""}
            ${item.is_uncensored ? `<span class="magnet-history-chip accent">无码破解</span>` : ""}
            ${pushChipHtml}
          </div>
          ${detail ? `<p class="magnet-history-detail ${tone === "err" ? "is-error" : ""}">${escapeHtml(detail)}</p>` : ""}
          ${pushDetail ? `<p class="magnet-history-detail magnet-history-push-detail${pushStatus === "failed" ? " is-error" : pushStatus === "pushed" ? " is-ok" : ""}">${escapeHtml(pushDetail)}</p>` : ""}
          ${actionsHtml}
        </article>
      `;
    })
    .join("");

  listEl.innerHTML = `${activeBanner}${rowsHtml}`;
  renderMagnetChannelHistoryPagination(pageData);
}

function applyMagnetModuleSnapshot(updated) {
  if (!updated || updated.id !== "magnet_import") return;
  const idx = state.modules.findIndex((item) => item.id === "magnet_import");
  if (idx >= 0) state.modules[idx] = updated;
  else state.modules.push(updated);
  if (document.getElementById("moduleMagnetImport")?.classList.contains("active")) {
    fillMagnetImportSettings(updated);
  }
}

function syncMagnetChannelHistoryButtons() {
  const busy = Boolean(magnetChannelHistoryState.loading || magnetChannelHistoryState.syncing);
  const refreshBtn = document.getElementById("magnetChannelHistoryRefresh");
  const syncBtn = document.getElementById("magnetChannelHistorySync");
  if (refreshBtn) refreshBtn.disabled = busy;
  if (syncBtn) {
    syncBtn.disabled = busy;
    const label = syncBtn.querySelector("span");
    if (label) label.textContent = magnetChannelHistoryState.syncing ? "同步中…" : "同步历史";
  }
}

async function fetchMagnetChannelHistoryPage({
  page = magnetChannelHistoryState.page,
  pageSize = magnetChannelHistoryState.pageSize,
  silent = false,
  scrollTop = false,
} = {}) {
  const targetPage = Math.max(1, Number(page || 1));
  const targetSize = Math.max(1, Math.min(Number(pageSize || 20), 200));
  magnetChannelHistoryState.page = targetPage;
  magnetChannelHistoryState.pageSize = targetSize;
  const seq = ++magnetChannelHistoryState.requestSeq;
  magnetChannelHistoryState.loading = true;
  magnetChannelHistoryState.error = "";
  syncMagnetChannelHistoryButtons();
  renderMagnetChannelHistoryList();
  try {
    const params = new URLSearchParams({
      page: String(targetPage),
      page_size: String(targetSize),
      status: magnetChannelHistoryState.status || "all",
    });
    if (magnetChannelHistoryState.query.trim()) {
      params.set("q", magnetChannelHistoryState.query.trim());
    }
    const result = await getJson(`/api/modules/magnet_import/channel-history?${params.toString()}`);
    if (seq !== magnetChannelHistoryState.requestSeq) return result;
    magnetChannelHistoryState.data = result;
    magnetChannelHistoryState.page = Number(result?.page || targetPage);
    magnetChannelHistoryState.pageSize = Number(result?.page_size || targetSize);
    if (scrollTop) {
      const body = document.querySelector("#magnetChannelHistoryDialog .glass-dialog-body");
      if (body) body.scrollTop = 0;
    }
    return result;
  } catch (error) {
    if (seq !== magnetChannelHistoryState.requestSeq) return null;
    magnetChannelHistoryState.error = error.message || "请求失败";
    if (!silent) showToast(`加载频道监控记录失败：${error.message}`, "error");
    return null;
  } finally {
    if (seq === magnetChannelHistoryState.requestSeq) {
      magnetChannelHistoryState.loading = false;
      syncMagnetChannelHistoryButtons();
      renderMagnetChannelHistoryList();
    }
  }
}

async function syncMagnetChannelHistory({ force = false, silent = false } = {}) {
  if (magnetChannelHistoryState.syncing) return;
  magnetChannelHistoryState.syncing = true;
  syncMagnetChannelHistoryButtons();
  renderMagnetChannelHistoryList();
  try {
    const synced = await postJson("/api/modules/magnet_import/channel-history/sync", { force: Boolean(force) });
    if (synced?.module) applyMagnetModuleSnapshot(synced.module);
    const added = Number(synced?.result?.added || 0);
    const total = Number(synced?.result?.total || 0);
    if (added > 0) {
      showToast(`已从 momo 同步回填 ${added} 条历史频道记录（共 ${total} 条）`, "success");
    } else if (force && !silent) {
      showToast(`已是最新，共 ${total} 条频道监控记录`, "info");
    }
  } catch (syncErr) {
    if (!silent) showToast(`回填历史频道记录失败：${syncErr.message}`, "error");
  } finally {
    magnetChannelHistoryState.syncing = false;
    syncMagnetChannelHistoryButtons();
  }
  await fetchMagnetChannelHistoryPage({ page: force ? 1 : magnetChannelHistoryState.page, silent: true, scrollTop: force });
}

async function refreshMagnetChannelHistory(silent = false) {
  magnetChannelHistoryState.loading = true;
  syncMagnetChannelHistoryButtons();
  renderMagnetChannelHistoryList();
  try {
    const [updated] = await Promise.all([
      getJson("/api/modules/magnet_import"),
      fetchMagnetChannelHistoryPage({ silent, scrollTop: false }),
    ]);
    applyMagnetModuleSnapshot(updated);
    const channel = updated?.metrics?.channel || {};
    const cfg = updated?.config || {};
    const canAutoBackfill =
      !channel.history_full_backfilled &&
      Boolean(cfg.has_api_password) &&
      Boolean(cfg.channel_source_site) &&
      Boolean(cfg.channel_url_prefix);
    if (canAutoBackfill && !magnetChannelHistoryState.syncing) {
      await syncMagnetChannelHistory({ force: false, silent });
    }
  } catch (error) {
    if (!silent) showToast(`刷新监控记录失败：${error.message}`, "error");
  } finally {
    magnetChannelHistoryState.loading = false;
    syncMagnetChannelHistoryButtons();
    renderMagnetChannelHistoryList();
  }
}

function openMagnetChannelHistoryDialog() {
  const dialog = document.getElementById("magnetChannelHistoryDialog");
  if (!dialog) return;
  if (magnetChannelHistoryState.searchTimer) {
    window.clearTimeout(magnetChannelHistoryState.searchTimer);
    magnetChannelHistoryState.searchTimer = null;
  }
  magnetChannelHistoryState.status = "all";
  magnetChannelHistoryState.query = "";
  magnetChannelHistoryState.page = 1;
  magnetChannelHistoryState.error = "";
  const searchInput = document.getElementById("magnetChannelHistorySearch");
  if (searchInput) searchInput.value = "";
  document.querySelectorAll("#magnetChannelHistoryFilter .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.channelHistoryStatus === "all");
  });
  dialog.classList.remove("hidden");
  const body = dialog.querySelector(".glass-dialog-body");
  if (body) body.scrollTop = 0;
  syncMagnetHistoryScrollLock();
  renderMagnetChannelHistoryList();
  void refreshMagnetChannelHistory(true);
}

function closeMagnetChannelHistoryDialog() {
  const dialog = document.getElementById("magnetChannelHistoryDialog");
  if (!dialog || dialog.classList.contains("hidden")) return false;
  if (magnetChannelHistoryState.searchTimer) {
    window.clearTimeout(magnetChannelHistoryState.searchTimer);
    magnetChannelHistoryState.searchTimer = null;
  }
  dialog.classList.add("hidden");
  syncMagnetHistoryScrollLock();
  return true;
}

function openChannelHistoryMomoTarget(card) {
  const target = normalizeSafeHttpUrl(card?.dataset?.momoUrl || "");
  if (!target) return;
  window.open(target, "_blank", "noopener,noreferrer");
}

document.getElementById("magnetChannelHistoryBtn")?.addEventListener("click", openMagnetChannelHistoryDialog);
document.querySelectorAll("[data-close-magnet-channel-history]").forEach((el) => {
  el.addEventListener("click", () => closeMagnetChannelHistoryDialog());
});
document.getElementById("magnetChannelHistoryFilter")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-channel-history-status]");
  if (!btn) return;
  magnetChannelHistoryState.status = btn.dataset.channelHistoryStatus || "all";
  document.querySelectorAll("#magnetChannelHistoryFilter .seg-btn").forEach((item) => {
    item.classList.toggle("active", item === btn);
  });
  void fetchMagnetChannelHistoryPage({ page: 1, scrollTop: true });
});
document.getElementById("magnetChannelHistorySearch")?.addEventListener("input", (event) => {
  magnetChannelHistoryState.query = event.currentTarget.value || "";
  if (magnetChannelHistoryState.searchTimer) {
    window.clearTimeout(magnetChannelHistoryState.searchTimer);
  }
  magnetChannelHistoryState.searchTimer = window.setTimeout(() => {
    magnetChannelHistoryState.searchTimer = null;
    void fetchMagnetChannelHistoryPage({ page: 1, scrollTop: true });
  }, 220);
});
document.getElementById("magnetChannelHistorySearch")?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  if (magnetChannelHistoryState.searchTimer) {
    window.clearTimeout(magnetChannelHistoryState.searchTimer);
    magnetChannelHistoryState.searchTimer = null;
  }
  void fetchMagnetChannelHistoryPage({ page: 1, scrollTop: true });
});
document.getElementById("magnetChannelHistorySync")?.addEventListener("click", () => {
  void syncMagnetChannelHistory({ force: true, silent: false });
});
document.getElementById("magnetChannelHistoryRefresh")?.addEventListener("click", () => {
  void refreshMagnetChannelHistory(false);
});
document.getElementById("magnetChannelHistoryPagination")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-channel-page]");
  if (!btn || btn.disabled) return;
  const targetPage = Number(btn.dataset.channelPage || 1);
  if (!Number.isFinite(targetPage) || targetPage < 1) return;
  if (targetPage === magnetChannelHistoryState.page && !magnetChannelHistoryState.error) return;
  void fetchMagnetChannelHistoryPage({ page: targetPage, scrollTop: true });
});
document.getElementById("magnetChannelHistoryPagination")?.addEventListener("change", (event) => {
  const select = event.target.closest("#magnetChannelHistoryPageSize");
  if (!select) return;
  const nextSize = Number(select.value || 20);
  if (!Number.isFinite(nextSize) || nextSize < 1) return;
  void fetchMagnetChannelHistoryPage({ page: 1, pageSize: nextSize, scrollTop: true });
});
document.getElementById("magnetChannelHistoryPagination")?.addEventListener("submit", (event) => {
  const form = event.target.closest("#magnetChannelHistoryJumpForm");
  if (!form) return;
  event.preventDefault();
  const input = form.querySelector("input[type='number']");
  const raw = Number(input?.value || "");
  const totalPages = Math.max(1, Number(magnetChannelHistoryState.data?.total_pages || 1));
  if (!Number.isFinite(raw) || raw < 1) return;
  const targetPage = Math.min(totalPages, Math.max(1, Math.trunc(raw)));
  void fetchMagnetChannelHistoryPage({ page: targetPage, scrollTop: true });
});
document.getElementById("magnetChannelHistoryList")?.addEventListener("click", (event) => {
  if (event.target.closest("a, button")) return;
  const selectedText = window.getSelection?.()?.toString?.().trim();
  if (selectedText) return;
  const card = event.target.closest(".magnet-history-item[data-momo-url]");
  if (!card) return;
  openChannelHistoryMomoTarget(card);
});
document.getElementById("magnetChannelHistoryList")?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  if (event.target.closest("a, button")) return;
  const card = event.target.closest(".magnet-history-item[data-momo-url]");
  if (!card) return;
  event.preventDefault();
  openChannelHistoryMomoTarget(card);
});

const changelogState = {
  data: null,
  loading: false,
  checkingUpdate: false,
  error: "",
  version: "all",
  query: "",
};

function parseSemverParts(raw) {
  const match = String(raw || "")
    .trim()
    .match(/^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/);
  if (!match) return null;
  return {
    major: Number(match[1]),
    minor: Number(match[2]),
    patch: Number(match[3]),
    prerelease: match[4] || "",
  };
}

function compareSemver(left, right) {
  const a = parseSemverParts(left);
  const b = parseSemverParts(right);
  if (!a || !b) return 0;
  if (a.major !== b.major) return a.major > b.major ? 1 : -1;
  if (a.minor !== b.minor) return a.minor > b.minor ? 1 : -1;
  if (a.patch !== b.patch) return a.patch > b.patch ? 1 : -1;
  if (!a.prerelease && b.prerelease) return 1;
  if (a.prerelease && !b.prerelease) return -1;
  if (a.prerelease === b.prerelease) return 0;
  return a.prerelease > b.prerelease ? 1 : -1;
}

function formatUpdateTimestamp(raw) {
  const text = String(raw || "").trim();
  if (!text) return "";
  const dt = new Date(text);
  if (Number.isNaN(dt.getTime())) return text;
  const pad = (n) => String(n).padStart(2, "0");
  const now = new Date();
  const sameDay =
    dt.getFullYear() === now.getFullYear() &&
    dt.getMonth() === now.getMonth() &&
    dt.getDate() === now.getDate();
  if (sameDay) {
    return `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }
  const sameYear = dt.getFullYear() === now.getFullYear();
  if (sameYear) {
    return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  }
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

function renderTopbarVersionUpdateIndicator() {
  const topbarVersion = document.getElementById("topbarVersion");
  const badge = document.getElementById("topbarVersionBadge");
  if (!topbarVersion) return;

  const project = state.status?.project || {};
  const update = state.imageUpdate || changelogState.data?.update || null;
  const versionText = project.version ? `v${project.version}` : "v1.11.8";
  const hasUpdate = Boolean(update?.update_available && update?.latest_tag);

  topbarVersion.classList.toggle("has-update", hasUpdate);
  if (badge) {
    badge.classList.toggle("hidden", !hasUpdate);
    badge.textContent = "新";
  }

  if (hasUpdate) {
    const newerCount = Number(update.newer_count || 0);
    const countHint = newerCount > 1 ? `（领先 ${newerCount} 个版本）` : "";
    topbarVersion.title = `发现新镜像 ${update.latest_tag}${countHint} · 当前 ${versionText} · 点击查看新版本更新日志`;
    topbarVersion.setAttribute(
      "aria-label",
      `当前版本 ${versionText}，发现可更新镜像 ${update.latest_tag}，点击查看更新日志`
    );
  } else {
    topbarVersion.title = `${project.name || "Telebot"} ${versionText} · 点击查看更新日志与检查镜像更新`;
    topbarVersion.setAttribute("aria-label", `当前版本 ${versionText}，点击查看更新日志`);
  }
}

function applyImageUpdateStatus(update) {
  if (!update || typeof update !== "object") return;
  const prevLatest = state.imageUpdate?.latest_version || "";
  const prevAvailable = Boolean(state.imageUpdate?.update_available);
  state.imageUpdate = { ...update };
  renderTopbarVersionUpdateIndicator();

  const nextLatest = state.imageUpdate.latest_version || "";
  const nextAvailable = Boolean(state.imageUpdate.update_available);
  const dialog = document.getElementById("changelogDialog");
  const dialogOpen = dialog && !dialog.classList.contains("hidden");
  if (prevAvailable !== nextAvailable || prevLatest !== nextLatest) {
    changelogState.data = null;
    if (dialogOpen) {
      void loadChangelogData(true);
      return;
    }
  }
  if (dialogOpen) {
    renderChangelogDialog();
  }
}

function escapeRegExp(value) {
  return String(value || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightEscapedText(rawText, query) {
  const text = String(rawText || "");
  const q = String(query || "").trim();
  if (!q) return escapeHtml(text);
  const re = new RegExp(escapeRegExp(q), "gi");
  let out = "";
  let lastIndex = 0;
  let match;
  while ((match = re.exec(text)) !== null) {
    if (match.index > lastIndex) {
      out += escapeHtml(text.slice(lastIndex, match.index));
    }
    out += `<mark class="changelog-mark">${escapeHtml(match[0])}</mark>`;
    lastIndex = match.index + match[0].length;
    if (!match[0].length) re.lastIndex += 1;
  }
  if (lastIndex < text.length) {
    out += escapeHtml(text.slice(lastIndex));
  }
  return out;
}

function formatChangelogBoldSegment(rawText, query) {
  const text = String(rawText || "");
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts
    .map((part) => {
      if (part.startsWith("**") && part.endsWith("**") && part.length > 4) {
        return `<strong>${highlightEscapedText(part.slice(2, -2), query)}</strong>`;
      }
      return highlightEscapedText(part, query);
    })
    .join("");
}

function formatChangelogInline(rawText, query = "") {
  const text = String(rawText || "");
  const parts = text.split(/(`[^`]+`)/g);
  return parts
    .map((part) => {
      if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
        return `<code class="changelog-code">${highlightEscapedText(part.slice(1, -1), query)}</code>`;
      }
      return formatChangelogBoldSegment(part, query);
    })
    .join("");
}

function syncChangelogVersionOptions(releases) {
  const select = document.getElementById("changelogVersionSelect");
  if (!select) return;
  const current = changelogState.version || "all";
  const currentVersion = String(
    changelogState.data?.current_version || state.status?.project?.version || ""
  ).replace(/^v/i, "");
  const options = [`<option value="all">全部版本 (${releases.length})</option>`];
  releases.forEach((rel) => {
    const ver = String(rel.version || "").replace(/^v/i, "");
    const tag = String(rel.tag || (ver ? `v${ver}` : ""));
    const isUpdate = Boolean(rel.is_update) || (currentVersion && ver && compareSemver(ver, currentVersion) > 0);
    const suffix = isUpdate ? "（可更新）" : "";
    const date = rel.date ? ` · ${rel.date}` : "";
    options.push(`<option value="${escapeAttr(ver || tag)}">${escapeHtml(`${tag}${suffix}${date}`)}</option>`);
  });
  select.innerHTML = options.join("");
  const valid = current === "all" || releases.some((rel) => (rel.version || rel.tag) === current);
  select.value = valid ? current : "all";
  changelogState.version = select.value;
}

function renderChangelogUpdateBanner(update, currentTag) {
  const bannerEl = document.getElementById("changelogUpdateBanner");
  const headerBadgeEl = document.getElementById("changelogUpdateHeaderBadge");
  if (!bannerEl) return;

  const hasUpdate = Boolean(update?.update_available && update?.latest_tag);
  if (headerBadgeEl) {
    headerBadgeEl.classList.toggle("hidden", !hasUpdate);
    if (hasUpdate) {
      headerBadgeEl.textContent = `可更新至 ${update.latest_tag}`;
    }
  }

  if (!hasUpdate) {
    bannerEl.classList.add("hidden");
    bannerEl.innerHTML = "";
    return;
  }

  const latestTag = String(update.latest_tag || "");
  const newerCount = Number(update.newer_count || 0);
  const createdText = formatUpdateTimestamp(update.image_created);
  const revShort = String(update.image_revision || "").slice(0, 7);
  const imageName = String(update.image || "ghcr.io/showmak3r19/telegrambot:latest");
  const upgradeCmd = String(update.upgrade_command || "docker compose pull && docker compose up -d");
  const safeSourceUrl = normalizeSafeHttpUrl(update.source_url || "");
  const detailParts = [
    `当前 ${currentTag}`,
    createdText ? `镜像发布于 ${createdText}` : "",
    revShort ? `提交 ${revShort}` : "",
  ].filter(Boolean);

  bannerEl.classList.remove("hidden");
  bannerEl.innerHTML = `
    <div class="changelog-update-banner-head">
      <div class="changelog-update-banner-title">
        <span class="changelog-update-dot" aria-hidden="true"></span>
        <strong>发现新版本镜像 ${escapeHtml(latestTag)}</strong>
        ${newerCount > 1 ? `<span class="changelog-badge update">领先 ${newerCount} 个版本</span>` : '<span class="changelog-badge update">镜像已就绪</span>'}
      </div>
      ${
        safeSourceUrl
          ? `<a class="ghost-btn compact-btn changelog-update-link" href="${escapeAttr(safeSourceUrl)}" target="_blank" rel="noopener noreferrer">查看仓库</a>`
          : ""
      }
    </div>
    <p class="changelog-update-banner-desc">
      <span>${escapeHtml(detailParts.join(" · "))}</span>
      <span class="changelog-update-image-ref">${escapeHtml(imageName)}</span>
    </p>
    <div class="changelog-upgrade-bar">
      <code class="changelog-upgrade-cmd">${escapeHtml(upgradeCmd)}</code>
      <button type="button" class="ghost-btn compact-btn changelog-copy-cmd-btn" data-copy-upgrade-cmd="${escapeAttr(upgradeCmd)}">
        <span class="nav-ico mini-ico">${iconSvg("copy")}</span>
        <span>复制升级命令</span>
      </button>
    </div>
    ${
      update.error
        ? `<div class="changelog-update-warn">${escapeHtml(update.error)}</div>`
        : ""
    }
  `;
  bannerEl.querySelector("[data-copy-upgrade-cmd]")?.addEventListener("click", (event) => {
    const cmd = event.currentTarget.getAttribute("data-copy-upgrade-cmd") || upgradeCmd;
    void copyTextWithFeedback(cmd, "已复制 Docker 升级命令");
  });
}

function renderChangelogDialog() {
  const listEl = document.getElementById("changelogList");
  const metaEl = document.getElementById("changelogMeta");
  const footEl = document.getElementById("changelogFootHint");
  const subtitleEl = document.getElementById("changelogDialogSubtitle");
  const badgeEl = document.getElementById("changelogCurrentBadge");
  const refreshBtn = document.getElementById("changelogRefreshBtn");
  const refreshLabel = document.getElementById("changelogRefreshLabel");
  if (!listEl || !metaEl) return;

  const data = changelogState.data;
  const update = state.imageUpdate || data?.update || null;
  const fallbackVersion = String(state.status?.project?.version || "1.11.8").replace(/^v/i, "");
  const currentVersion = String(data?.current_version || fallbackVersion).replace(/^v/i, "");
  const currentTag = currentVersion ? `v${currentVersion}` : "v1.11.8";
  if (badgeEl) badgeEl.textContent = `当前 ${currentTag}`;
  if (subtitleEl && data?.intro) subtitleEl.textContent = data.intro;
  if (refreshBtn) {
    refreshBtn.disabled = Boolean(changelogState.loading || changelogState.checkingUpdate);
    refreshBtn.classList.toggle("is-busy", Boolean(changelogState.checkingUpdate));
  }
  if (refreshLabel) {
    refreshLabel.textContent = changelogState.checkingUpdate ? "检查中…" : "检查更新";
  }

  renderChangelogUpdateBanner(update, currentTag);

  if (changelogState.loading && !data) {
    metaEl.innerHTML = `<span class="tag">正在加载更新日志…</span>`;
    listEl.innerHTML = `<div class="empty-state">正在读取各版本更新日志…</div>`;
    if (footEl) footEl.textContent = "正在从服务端同步更新日志…";
    return;
  }

  if (changelogState.error && !data) {
    metaEl.innerHTML = `<span class="tag disabled">加载失败</span>`;
    listEl.innerHTML = `
      <div class="empty-state">
        <div>无法加载更新日志：${escapeHtml(changelogState.error)}</div>
        <button type="button" class="ghost-btn compact-btn changelog-retry-btn" id="changelogRetryBtn">重试加载</button>
      </div>
    `;
    document.getElementById("changelogRetryBtn")?.addEventListener("click", () => {
      void loadChangelogData(true);
    });
    if (footEl) footEl.textContent = "请检查服务状态后重试。";
    return;
  }

  const releases = Array.isArray(data?.releases) ? data.releases : [];
  const q = changelogState.query.trim();
  const qLower = q.toLowerCase();
  const selectedVersion = changelogState.version || "all";

  const filtered = releases.filter((rel) => {
    if (selectedVersion !== "all" && String(rel.version || rel.tag) !== selectedVersion) {
      return false;
    }
    if (!qLower) return true;
    const parts = [rel.tag, rel.version, rel.date];
    (rel.sections || []).forEach((sec) => {
      if (sec.title) parts.push(sec.title);
      (sec.items || []).forEach((item) => {
        if (item.text) parts.push(item.text);
        (item.children || []).forEach((child) => parts.push(child));
      });
    });
    return parts.filter(Boolean).join("\n").toLowerCase().includes(qLower);
  });

  const metaTags = [
    `<span class="tag enabled">当前运行 ${escapeHtml(currentTag)}</span>`,
  ];
  if (changelogState.checkingUpdate || update?.checking) {
    metaTags.push('<span class="tag">正在检查 GHCR 镜像更新…</span>');
  } else if (update?.update_available && update?.latest_tag) {
    metaTags.push(`<span class="tag update">最新镜像 ${escapeHtml(update.latest_tag)}</span>`);
  } else if (update?.status === "up_to_date") {
    metaTags.push('<span class="tag update">已是最新镜像</span>');
  } else if (update?.status === "error" && update?.error) {
    metaTags.push(
      `<span class="tag disabled" title="${escapeAttr(update.error)}">镜像检查失败</span>`
    );
  }
  const checkedTime = formatUpdateTimestamp(update?.checked_at);
  if (checkedTime) {
    metaTags.push(`<span class="tag">检查于 ${escapeHtml(checkedTime)}</span>`);
  }
  metaTags.push(`<span class="tag">共 ${releases.length} 个版本</span>`);
  if (q || selectedVersion !== "all") {
    metaTags.push(`<span class="tag">当前显示 ${filtered.length} 个版本</span>`);
  }
  metaEl.innerHTML = metaTags.join("");

  if (footEl) {
    if (changelogState.checkingUpdate) {
      footEl.textContent = "正在查询 GHCR 最新镜像清单并同步远端更新日志…";
    } else if (changelogState.loading) {
      footEl.textContent = "正在刷新最新更新日志…";
    } else if (update?.update_available && data?.source === "remote+local") {
      footEl.textContent = `已合并远端新镜像与本地更新日志 · 共收录 ${releases.length} 个版本`;
    } else {
      footEl.textContent = `数据来源：CHANGELOG.md · 按版本号倒序共收录 ${releases.length} 个版本`;
    }
  }

  if (!releases.length) {
    const emptyMsg = data && data.raw_available === false
      ? "未找到更新日志文件（CHANGELOG.md）。"
      : "暂无可展示的版本更新记录。";
    listEl.innerHTML = `<div class="empty-state">${escapeHtml(emptyMsg)}</div>`;
    return;
  }

  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-state">没有找到符合当前筛选条件的版本记录。</div>`;
    return;
  }

  const latestVersionKey = releases[0]?.version || "";
  listEl.innerHTML = filtered
    .map((rel) => {
      const ver = String(rel.version || "").replace(/^v/i, "");
      const tag = String(rel.tag || (ver ? `v${ver}` : ""));
      const isCurrent = Boolean(
        rel.is_current || (currentVersion && ver && compareSemver(ver, currentVersion) === 0)
      );
      const isUpdate = Boolean(
        rel.is_update || (currentVersion && ver && compareSemver(ver, currentVersion) > 0)
      );
      const isLatest = Boolean(latestVersionKey && ver === latestVersionKey);
      const badges = [];
      if (isUpdate) {
        if (isLatest) {
          badges.push('<span class="changelog-badge update">最新镜像</span>');
        }
        badges.push('<span class="changelog-badge latest">可更新</span>');
      } else if (isCurrent) {
        badges.push('<span class="changelog-badge current">当前版本</span>');
      } else if (isLatest) {
        badges.push('<span class="changelog-badge latest">最新</span>');
      }

      const sectionsHtml = (rel.sections || [])
        .map((sec) => {
          const titleHtml = sec.title
            ? `<h3 class="changelog-section-title">${formatChangelogInline(sec.title, q)}</h3>`
            : "";
          const itemsHtml = (sec.items || [])
            .map((item) => {
              const subHtml = Array.isArray(item.children) && item.children.length
                ? `<ul class="changelog-subitems">${item.children
                    .map((child) => `<li>${formatChangelogInline(child, q)}</li>`)
                    .join("")}</ul>`
                : "";
              return `<li class="changelog-item"><div class="changelog-item-text">${formatChangelogInline(item.text, q)}</div>${subHtml}</li>`;
            })
            .join("");
          return `
            <div class="changelog-section">
              ${titleHtml}
              ${itemsHtml ? `<ul class="changelog-items">${itemsHtml}</ul>` : ""}
            </div>
          `;
        })
        .join("");

      const cardClasses = [
        "changelog-release",
        isCurrent ? "is-current" : "",
        isUpdate ? "is-update" : "",
      ]
        .filter(Boolean)
        .join(" ");

      return `
        <article class="${cardClasses}" data-version="${escapeAttr(ver)}">
          <div class="changelog-release-head">
            <div class="changelog-release-title">
              <span class="changelog-version-tag">${highlightEscapedText(tag, q)}</span>
              ${badges.join("")}
            </div>
            ${rel.date ? `<time class="changelog-date">${highlightEscapedText(rel.date, q)}</time>` : ""}
          </div>
          <div class="changelog-release-body">${sectionsHtml}</div>
        </article>
      `;
    })
    .join("");
}

async function loadChangelogData(forceRefresh = false) {
  if (changelogState.loading) return;
  if (changelogState.data && !forceRefresh) {
    renderChangelogDialog();
    return;
  }
  changelogState.loading = true;
  changelogState.error = "";
  renderChangelogDialog();
  try {
    const payload = await getJson("/api/changelog");
    changelogState.data = payload;
    if (payload?.update) {
      state.imageUpdate = { ...payload.update };
      renderTopbarVersionUpdateIndicator();
    }
    syncChangelogVersionOptions(Array.isArray(payload?.releases) ? payload.releases : []);
  } catch (error) {
    changelogState.error = error.message || "请求失败";
    if (forceRefresh && changelogState.data) {
      showToast(`刷新更新日志失败：${changelogState.error}`, "error");
    }
  } finally {
    changelogState.loading = false;
    renderChangelogDialog();
  }
}

async function triggerImageUpdateCheck(showFeedback = true) {
  if (changelogState.checkingUpdate) return;
  changelogState.checkingUpdate = true;
  renderChangelogDialog();
  try {
    const result = await postJson("/api/update/check", {});
    if (result?.update) {
      state.imageUpdate = { ...result.update };
      renderTopbarVersionUpdateIndicator();
    }
    if (result?.changelog) {
      changelogState.data = result.changelog;
      changelogState.error = "";
      syncChangelogVersionOptions(Array.isArray(result.changelog.releases) ? result.changelog.releases : []);
    }
    if (showFeedback && result?.update) {
      const upd = result.update;
      if (upd.update_available && upd.latest_tag) {
        const suffix = Number(upd.newer_count || 0) > 1 ? `（领先 ${upd.newer_count} 个版本）` : "";
        showToast(`发现新版本镜像 ${upd.latest_tag}${suffix}`, "success");
      } else if (upd.error) {
        showToast(`检查镜像更新失败：${upd.error}`, "error");
      } else {
        showToast(`当前已是最新镜像 ${upd.latest_tag || upd.current_tag || ""}`.trim(), "success");
      }
    }
  } catch (error) {
    if (showFeedback) {
      showToast(`检查镜像更新失败：${error.message || "请求失败"}`, "error");
    }
  } finally {
    changelogState.checkingUpdate = false;
    renderChangelogDialog();
  }
}

function openChangelogDialog() {
  const dialog = document.getElementById("changelogDialog");
  if (!dialog) return;
  changelogState.version = "all";
  changelogState.query = "";
  const searchInput = document.getElementById("changelogSearchInput");
  if (searchInput) searchInput.value = "";
  const select = document.getElementById("changelogVersionSelect");
  if (select) select.value = "all";
  dialog.classList.remove("hidden");
  const body = dialog.querySelector(".glass-dialog-body");
  if (body) body.scrollTop = 0;
  syncMagnetHistoryScrollLock();
  if (changelogState.data) {
    syncChangelogVersionOptions(Array.isArray(changelogState.data.releases) ? changelogState.data.releases : []);
    renderChangelogDialog();
  }
  void loadChangelogData(true).then(() => {
    const status = state.imageUpdate?.status || changelogState.data?.update?.status;
    if (status === "idle" && !changelogState.checkingUpdate) {
      void triggerImageUpdateCheck(false);
    }
  });
}

function closeChangelogDialog() {
  const dialog = document.getElementById("changelogDialog");
  if (!dialog || dialog.classList.contains("hidden")) return false;
  dialog.classList.add("hidden");
  syncMagnetHistoryScrollLock();
  return true;
}

document.getElementById("topbarVersion")?.addEventListener("click", openChangelogDialog);
document.querySelectorAll("[data-close-changelog]").forEach((el) => {
  el.addEventListener("click", () => closeChangelogDialog());
});
document.getElementById("changelogVersionSelect")?.addEventListener("change", (event) => {
  changelogState.version = event.currentTarget.value || "all";
  renderChangelogDialog();
  const body = document.querySelector("#changelogDialog .glass-dialog-body");
  if (body) body.scrollTop = 0;
});
document.getElementById("changelogSearchInput")?.addEventListener("input", (event) => {
  changelogState.query = event.currentTarget.value || "";
  renderChangelogDialog();
});
document.getElementById("changelogRefreshBtn")?.addEventListener("click", () => {
  void triggerImageUpdateCheck(true);
});

/* ---------- Topbar Notification Center (Adaptive Popover / Mobile Sheet) ---------- */

function isMobileNotifyViewport() {
  return window.innerWidth <= 640;
}

function normalizeNotificationPayload(payload) {
  const items = Array.isArray(payload?.items) ? payload.items : [];
  return {
    total_count: Number(payload?.total_count ?? items.length) || 0,
    unread_count: Number(payload?.unread_count ?? items.filter((item) => !item.read).length) || 0,
    unread_error_count:
      Number(payload?.unread_error_count ?? items.filter((item) => !item.read && item.severity === "error").length) || 0,
    unread_warning_count:
      Number(payload?.unread_warning_count ?? items.filter((item) => !item.read && item.severity === "warning").length) || 0,
    error_count: Number(payload?.error_count ?? items.filter((item) => item.severity === "error").length) || 0,
    warning_count: Number(payload?.warning_count ?? items.filter((item) => item.severity === "warning").length) || 0,
    live_count: Number(payload?.live_count ?? items.filter((item) => item.kind === "live").length) || 0,
    runtime_count: Number(payload?.runtime_count ?? items.filter((item) => item.kind === "runtime").length) || 0,
    items,
  };
}

function applyNotificationsData(payload) {
  const normalized = normalizeNotificationPayload(payload);
  const sig = JSON.stringify(normalized);
  state.notifications = normalized;
  if (sig === lastNotificationsSig) {
    return;
  }
  lastNotificationsSig = sig;
  renderNotificationBadge();
  if (state.notifyOpen) {
    renderNotificationPanel();
  }
}

async function refreshNotifications() {
  const data = await getJson("/api/notifications");
  applyNotificationsData(data);
  return state.notifications;
}

function renderNotificationBadge() {
  const btn = document.getElementById("topbarNotifyBtn");
  const badge = document.getElementById("topbarNotifyBadge");
  if (!btn || !badge) return;

  const info = state.notifications;
  const unread = info.unread_count;
  const total = info.total_count;
  const hasUnreadErr = info.unread_error_count > 0;
  const hasUnreadWarn = !hasUnreadErr && info.unread_warning_count > 0;

  btn.classList.toggle("has-unread-error", hasUnreadErr);
  btn.classList.toggle("has-unread-warning", hasUnreadWarn);
  btn.classList.toggle("has-active", total > 0);

  if (unread > 0) {
    badge.textContent = unread > 99 ? "99+" : String(unread);
    badge.className = `notify-badge ${hasUnreadErr ? "is-error" : "is-warning"}`;
    const label = `异常通知中心 · ${unread} 条未读异常`;
    btn.title = label;
    btn.setAttribute("aria-label", label);
  } else {
    badge.textContent = "0";
    badge.className = "notify-badge hidden";
    const label = total > 0 ? `异常通知中心 · ${total} 项已读` : "异常通知中心 · 当前运行正常";
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }
}

function formatNotifyTime(raw) {
  const text = String(raw || "").trim();
  if (!text) return "实时状态";
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  if (text.startsWith(today + " ")) {
    return text.slice(11, 16);
  }
  return text.length >= 16 ? text.slice(5, 16) : text;
}

function positionNotifyPanel() {
  const panel = document.getElementById("notifyPanel");
  const btn = document.getElementById("topbarNotifyBtn");
  const backdrop = document.getElementById("notifyBackdrop");
  if (!panel || !state.notifyOpen) return;

  const mobile = isMobileNotifyViewport();
  panel.setAttribute("aria-modal", String(mobile));
  if (backdrop) {
    backdrop.classList.toggle("hidden", !mobile);
  }
  syncMagnetHistoryScrollLock();

  if (mobile || !btn) {
    panel.style.top = "";
    panel.style.right = "";
    panel.style.left = "";
    return;
  }

  const rect = btn.getBoundingClientRect();
  const top = Math.max(12, Math.round(rect.bottom + 10));
  const right = Math.max(12, Math.round(window.innerWidth - rect.right));
  panel.style.top = `${top}px`;
  panel.style.right = `${right}px`;
  panel.style.left = "";
}

function openNotifyPanel() {
  const panel = document.getElementById("notifyPanel");
  const btn = document.getElementById("topbarNotifyBtn");
  if (!panel) return;
  closeServiceMenu();
  state.notifyOpen = true;
  panel.classList.remove("hidden");
  btn?.classList.add("active");
  btn?.setAttribute("aria-expanded", "true");
  renderNotificationPanel();
  positionNotifyPanel();
  void refreshNotifications().catch(() => {});
}

function closeNotifyPanel() {
  const panel = document.getElementById("notifyPanel");
  const backdrop = document.getElementById("notifyBackdrop");
  const btn = document.getElementById("topbarNotifyBtn");
  if (!state.notifyOpen && (!panel || panel.classList.contains("hidden"))) return false;
  state.notifyOpen = false;
  panel?.classList.add("hidden");
  backdrop?.classList.add("hidden");
  btn?.classList.remove("active");
  btn?.setAttribute("aria-expanded", "false");
  syncMagnetHistoryScrollLock();
  return true;
}

function toggleNotifyPanel() {
  if (state.notifyOpen) closeNotifyPanel();
  else openNotifyPanel();
}

function renderNotificationPanel() {
  const listEl = document.getElementById("notifyList");
  const summaryBadge = document.getElementById("notifySummaryBadge");
  const markAllBtn = document.getElementById("notifyMarkAllReadBtn");
  const clearAllBtn = document.getElementById("notifyClearAllBtn");
  const filterBar = document.getElementById("notifyFilterBar");
  const footHint = document.getElementById("notifyFootHint");
  if (!listEl) return;

  const info = state.notifications;
  const items = Array.isArray(info.items) ? info.items : [];

  if (summaryBadge) {
    if (info.unread_count > 0) {
      summaryBadge.textContent = `${info.unread_count} 条未读`;
      summaryBadge.className = `tag ${info.unread_error_count > 0 ? "notify-tag-err" : "notify-tag-warn"}`;
    } else if (info.total_count > 0) {
      summaryBadge.textContent = `${info.total_count} 项已读`;
      summaryBadge.className = "tag";
    } else {
      summaryBadge.textContent = "运行正常";
      summaryBadge.className = "tag enabled";
    }
  }

  if (markAllBtn) markAllBtn.disabled = info.unread_count <= 0;
  if (clearAllBtn) clearAllBtn.disabled = info.total_count <= 0;

  const showFilter = info.live_count > 0 && info.runtime_count > 0;
  if (!showFilter && state.notifyFilter !== "all") {
    state.notifyFilter = "all";
  }
  if (filterBar) {
    filterBar.classList.toggle("hidden", !showFilter);
    const counts = { all: info.total_count, live: info.live_count, runtime: info.runtime_count };
    filterBar.querySelectorAll("[data-filter-count]").forEach((el) => {
      el.textContent = String(counts[el.dataset.filterCount] ?? 0);
    });
    filterBar.querySelectorAll("[data-notify-filter]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.notifyFilter === state.notifyFilter);
    });
  }

  const filtered =
    state.notifyFilter === "all"
      ? items
      : items.filter((item) => item.kind === state.notifyFilter);

  const hasClickable = filtered.some((item) => Boolean(item.target_view));
  if (footHint) {
    if (!items.length) {
      footHint.textContent = "所有核心服务与已启用模块状态正常";
    } else if (hasClickable) {
      footHint.textContent = "带「→」项可点击直达处理，点击空白处关闭";
    } else {
      footHint.textContent = "仅提示异常原因，点击空白处关闭";
    }
  }

  if (!filtered.length) {
    const emptyTitle = items.length ? "当前筛选下暂无通知" : "暂无异常通知";
    const emptySub = items.length
      ? "可切换上方分类查看其余异常记录"
      : "Telegram 网关、AI 服务与各功能模块均未报告异常";
    listEl.innerHTML = `
      <div class="notify-empty">
        <span class="notify-empty-ico">${iconSvg("check")}</span>
        <strong>${escapeHtml(emptyTitle)}</strong>
        <p>${escapeHtml(emptySub)}</p>
      </div>
    `;
    return;
  }

  listEl.innerHTML = filtered
    .map((item) => {
      const severity = item.severity === "warning" ? "warning" : "error";
      const kindLabel = item.kind === "live" ? "持续异常" : "运行报错";
      const unreadCls = item.read ? "is-read" : "is-unread";
      const canJump = Boolean(item.target_view);
      const countHtml =
        Number(item.count || 1) > 1
          ? `<span class="notify-count-pill">×${Number(item.count)}</span>`
          : "";
      const actionBtnHtml = `<button type="button" class="notify-item-action" data-notify-action="dismiss" data-notify-id="${escapeAttr(item.id)}" title="清除此条通知" aria-label="清除此条通知">✕</button>`;
      const ctaHtml = canJump
        ? `<div class="notify-item-cta"><span>${escapeHtml(item.target_label || "前往处理")}</span><span aria-hidden="true">→</span></div>`
        : "";
      const timeText = formatNotifyTime(item.updated_at || item.created_at);
      return `
        <article class="notify-item is-${severity} ${unreadCls} ${canJump ? "is-clickable" : ""}" data-notify-id="${escapeAttr(item.id)}" ${canJump ? 'role="button" tabindex="0"' : ""}>
          <div class="notify-item-ico is-${severity}">
            ${iconSvg(item.icon || "modules")}
          </div>
          <div class="notify-item-body">
            <div class="notify-item-meta">
              <span class="notify-source-name">${escapeHtml(item.source_name || item.source_id || "系统")}</span>
              <span class="notify-kind-pill is-${severity}">${escapeHtml(kindLabel)}</span>
              ${countHtml}
              <time class="notify-item-time">${escapeHtml(timeText)}</time>
            </div>
            <div class="notify-item-title">
              ${item.read ? "" : '<span class="notify-unread-dot" aria-hidden="true"></span>'}
              <span>${escapeHtml(item.title || "模块异常")}</span>
            </div>
            ${item.detail ? `<p class="notify-item-detail" title="${escapeAttr(item.detail)}">${escapeHtml(item.detail)}</p>` : ""}
            ${ctaHtml}
          </div>
          ${actionBtnHtml}
        </article>
      `;
    })
    .join("");
}

function navigateToNotificationTarget(item) {
  if (!item || !item.target_view) return;
  closeNotifyPanel();

  if (!item.read) {
    item.read = true;
    applyNotificationsData({
      ...state.notifications,
      unread_count: state.notifications.items.filter((entry) => !entry.read).length,
      unread_error_count: state.notifications.items.filter((entry) => !entry.read && entry.severity === "error").length,
      unread_warning_count: state.notifications.items.filter((entry) => !entry.read && entry.severity === "warning").length,
      items: state.notifications.items,
    });
    void postJson("/api/notifications/read", { id: item.id })
      .then((res) => {
        if (res?.notifications) applyNotificationsData(res.notifications);
      })
      .catch(() => {});
  }

  const targetSection = String(item.target_section || "");
  const targetView = String(item.target_view || "");

  if (targetSection === "settingsTelegramAccountCard") {
    openTelegramLoginModal();
    return;
  }
  if (targetSection === "settingsProxyCard") {
    openProxyConfigModal();
    return;
  }
  if (targetSection === "settingsGroupsCard") {
    showView("settings");
    void refreshSettings();
    window.setTimeout(() => {
      window.uiStudio?.openSettingsSection?.("settingsGroupsCard");
    }, 20);
    return;
  }
  if (targetSection === "serviceMenu") {
    showView("dashboard");
    window.setTimeout(() => {
      const menu = document.getElementById("serviceMenu");
      if (menu && !menu.classList.contains("open")) {
        toggleServiceMenu();
      }
    }, 40);
    return;
  }
  if (targetView) {
    showView(targetView);
    if (targetView.startsWith("module")) {
      void refreshModules().catch(() => {});
    }
  }
}

document.getElementById("topbarNotifyBtn")?.addEventListener("click", (event) => {
  event.stopPropagation();
  toggleNotifyPanel();
});
document.getElementById("notifyBackdrop")?.addEventListener("click", () => {
  closeNotifyPanel();
});
document.getElementById("notifyOpenLogsBtn")?.addEventListener("click", () => {
  closeNotifyPanel();
  showView("logs");
});
document.getElementById("notifyFilterBar")?.addEventListener("click", (event) => {
  const btn = event.target.closest("[data-notify-filter]");
  if (!btn) return;
  state.notifyFilter = btn.dataset.notifyFilter || "all";
  renderNotificationPanel();
});
document.getElementById("notifyMarkAllReadBtn")?.addEventListener("click", async () => {
  if (state.notifications.unread_count <= 0) return;
  try {
    const res = await postJson("/api/notifications/read", { all: true });
    if (res?.notifications) applyNotificationsData(res.notifications);
    showToast("已全部标记为已读", "success");
  } catch (error) {
    showToast(`操作失败：${error.message}`, "error");
  }
});
document.getElementById("notifyClearAllBtn")?.addEventListener("click", async () => {
  if (state.notifications.total_count <= 0) return;
  try {
    const res = await postJson("/api/notifications/clear", {});
    if (res?.notifications) applyNotificationsData(res.notifications);
    showToast("已清空全部通知", "success");
  } catch (error) {
    showToast(`清空失败：${error.message}`, "error");
  }
});
document.getElementById("notifyList")?.addEventListener("click", async (event) => {
  const actionBtn = event.target.closest("[data-notify-action]");
  if (actionBtn) {
    event.stopPropagation();
    const id = actionBtn.dataset.notifyId;
    const action = actionBtn.dataset.notifyAction;
    if (!id) return;
    try {
      const endpoint = action === "dismiss" ? "/api/notifications/dismiss" : "/api/notifications/read";
      const res = await postJson(endpoint, { id });
      if (res?.notifications) applyNotificationsData(res.notifications);
    } catch (error) {
      showToast(`操作失败：${error.message}`, "error");
    }
    return;
  }
  const card = event.target.closest(".notify-item.is-clickable[data-notify-id]");
  if (!card) return;
  const target = (state.notifications.items || []).find((entry) => entry.id === card.dataset.notifyId);
  if (target) navigateToNotificationTarget(target);
});
document.getElementById("notifyList")?.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" && event.key !== " ") return;
  const card = event.target.closest(".notify-item.is-clickable[data-notify-id]");
  if (!card || event.target.closest("[data-notify-action]")) return;
  event.preventDefault();
  const target = (state.notifications.items || []).find((entry) => entry.id === card.dataset.notifyId);
  if (target) navigateToNotificationTarget(target);
});
window.addEventListener("resize", () => {
  if (state.notifyOpen) positionNotifyPanel();
});

const REX_WIDGET_STATUS = { added: "新增", updated: "更新", skipped: "跳过", failed: "失败", scan: "扫描" };

function fillRexWidgetSyncSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("rexWidgetSyncSettingsForm");
  if (!form) return;
  setFormValue(form, "channel_chat", config.channel_chat || "");
  setFormValue(form, "hub_base_url", config.hub_base_url || "");
  setFormValue(form, "hub_password", "");
  resetSecretInput(form.elements.hub_password);
  setFormValue(form, "collection_slug", config.collection_slug || "ExampleUser");
  setFormValue(form, "group_id", config.group_id || "");
  setFormValue(form, "file_name_pattern", config.file_name_pattern || "\\.js$");
  setFormValue(form, "exclude_name_pattern", config.exclude_name_pattern || "");
  setFormValue(form, "max_file_size_mb", config.max_file_size_mb ?? 25);
  setFormValue(form, "request_timeout_seconds", config.request_timeout_seconds ?? 120);
  form.elements.follow_links.checked = config.follow_links !== false;
  setFormLines(form, "ignore_keys", config.ignore_keys || []);
  form.elements.lock_title.checked = config.lock_title !== false;
  const stateTag = document.getElementById("rexWidgetModuleState");
  stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
  stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  const passwordTag = document.getElementById("rexWidgetPasswordState");
  passwordTag.textContent = config.has_hub_password ? "已配置密码" : "未配置密码";
  passwordTag.className = `tag ${config.has_hub_password ? "enabled" : "disabled"}`;
  const metrics = module.metrics || {};
  document.getElementById("rexWidgetCounts").textContent = `新增 ${metrics.added || 0} · 更新 ${metrics.updated || 0} · 跟踪 ${metrics.tracked || 0} 个`;
  document.getElementById("rexWidgetCursor").textContent = metrics.pending_from
    ? `已处理到 #${metrics.last_message_id || 0}（#${metrics.pending_from} 起待重试）`
    : `已处理到消息 #${metrics.last_message_id || 0}`;
  const last = metrics.last || {};
  document.getElementById("rexWidgetLast").textContent = last.status
    ? `最近：${last.at || ""} · ${REX_WIDGET_STATUS[last.status] || last.status} · ${last.title || ""} ${last.detail || ""}`
    : "暂无同步记录";
  const history = document.getElementById("rexWidgetHistory");
  history.replaceChildren(
    ...(metrics.history || []).slice(0, 12).map((item) => {
      const line = document.createElement("div");
      line.textContent = `${item.at || ""} · ${REX_WIDGET_STATUS[item.status] || item.status} · ${item.title || ""} ${item.detail || ""}`;
      return line;
    }),
  );
  const busy = Boolean(metrics.scanning) || !module.enabled;
  const fullButton = document.getElementById("rexWidgetFullScan");
  fullButton.disabled = busy;
  fullButton.textContent = metrics.scanning ? "同步中…" : "全量同步频道";
  document.getElementById("rexWidgetCatchUp").disabled = busy;
  document.getElementById("rexWidgetSyncSaveState").textContent = notice || "保存后新收到的帖子会使用新配置。";
}

function collectRexWidgetSyncSettings() {
  const form = document.getElementById("rexWidgetSyncSettingsForm");
  const data = {
    channel_chat: form.elements.channel_chat.value.trim(),
    hub_base_url: form.elements.hub_base_url.value.trim(),
    collection_slug: form.elements.collection_slug.value.trim(),
    group_id: form.elements.group_id.value.trim(),
    file_name_pattern: form.elements.file_name_pattern.value.trim(),
    exclude_name_pattern: form.elements.exclude_name_pattern.value.trim(),
    max_file_size_mb: Number(form.elements.max_file_size_mb.value || 25),
    request_timeout_seconds: Number(form.elements.request_timeout_seconds.value || 120),
    follow_links: form.elements.follow_links.checked,
    ignore_keys: splitLines(form.elements.ignore_keys.value),
    lock_title: form.elements.lock_title.checked,
  };
  const password = form.elements.hub_password.value;
  if (password) data.hub_password = password;
  return data;
}

async function saveRexWidgetSyncConfig() {
  const result = await putJson("/api/modules/rex_widget_sync", { config: collectRexWidgetSyncSettings() });
  const index = state.modules.findIndex((module) => module.id === "rex_widget_sync");
  if (index >= 0) state.modules[index] = result.module;
  fillRexWidgetSyncSettings(result.module, result.ok ? "已保存，新收到的帖子会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

async function startRexWidgetScan(full) {
  const question = full
    ? "从频道第一条帖子开始全量同步到 Hub？每个模块只取最新一版，版本不高于 Hub 已有的会跳过。"
    : "从上次处理位置补漏同步？";
  if (!window.confirm(question)) return;
  const notice = document.getElementById("rexWidgetSyncSaveState");
  try {
    const result = await postJson("/api/modules/rex_widget_sync/scan", { full });
    const index = state.modules.findIndex((module) => module.id === "rex_widget_sync");
    if (index >= 0 && result.module) state.modules[index] = result.module;
    if (result.module) fillRexWidgetSyncSettings(result.module, "同步已开始，刷新页面查看进度。");
  } catch (error) {
    notice.textContent = error.message;
  }
}

document.getElementById("rexWidgetFullScan").addEventListener("click", () => startRexWidgetScan(true));
document.getElementById("rexWidgetCatchUp").addEventListener("click", () => startRexWidgetScan(false));

const NONO_AVATAR_STATUS = {
  completed: "完成",
  partial: "部分失败",
  dry_run: "预览",
  failed: "失败",
  cancelled: "已取消",
};
let nonoAvatarPollTimer = null;

function updateNonoAvatarCronPreview() {
  const form = document.getElementById("nonoAvatarSyncSettingsForm");
  const preview = document.getElementById("nonoAvatarCronPreview");
  if (!form || !preview) return true;
  const input = form.elements.cron;
  const value = String(input?.value || "").trim() || "30 4 * * *";
  try {
    const desc = describeCronSchedule(value).replace(/发送/g, "扫描");
    preview.textContent = `当前计划：${desc}`;
    preview.className = "cron-summary valid";
    if (input) {
      input.setCustomValidity("");
      input.setAttribute("aria-invalid", "false");
    }
    return true;
  } catch (error) {
    preview.textContent = `Cron 配置有误：${error.message}`;
    preview.className = "cron-summary invalid";
    if (input) {
      input.setCustomValidity(error.message);
      input.setAttribute("aria-invalid", "true");
    }
    return false;
  }
}

function scheduleNonoAvatarPoll(running) {
  if (nonoAvatarPollTimer) {
    window.clearTimeout(nonoAvatarPollTimer);
    nonoAvatarPollTimer = null;
  }
  const section = document.getElementById("moduleNonoAvatarSync");
  if (!running || !section || !section.classList.contains("active")) return;
  nonoAvatarPollTimer = window.setTimeout(async () => {
    nonoAvatarPollTimer = null;
    if (!section.classList.contains("active")) return;
    try {
      const updated = await getJson("/api/modules/nono_avatar_sync");
      if (updated && updated.id === "nono_avatar_sync") {
        const index = state.modules.findIndex((item) => item.id === "nono_avatar_sync");
        if (index >= 0) state.modules[index] = updated;
        renderNonoAvatarRuntime(updated);
      }
    } catch (_err) {
      // 忽略单次轮询网络抖动
    }
  }, 2000);
}

function renderNonoAvatarRuntime(module) {
  const config = module.config || {};
  const metrics = module.metrics || {};
  const stateTag = document.getElementById("nonoAvatarModuleState");
  if (stateTag) {
    stateTag.textContent = module.enabled ? "模块已启用" : "模块未启用";
    stateTag.className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  }
  const passwordTag = document.getElementById("nonoAvatarPasswordState");
  if (passwordTag) {
    passwordTag.textContent = config.has_password ? "已配置密码" : "未配置密码";
    passwordTag.className = `tag ${config.has_password ? "enabled" : "disabled"}`;
  }
  const countsTag = document.getElementById("nonoAvatarCounts");
  if (countsTag) {
    countsTag.textContent = `新替换 ${metrics.replaced || 0} · 更新 ${metrics.updated || 0} · 跟踪 ${metrics.tracked || 0} 位`;
  }
  const scheduleTag = document.getElementById("nonoAvatarScheduleTag");
  if (scheduleTag) {
    const desc = config.schedule_description || config.cron || "30 4 * * *";
    scheduleTag.textContent = config.schedule_enabled === false ? "定时已暂停" : desc;
    scheduleTag.className = `tag ${config.schedule_enabled === false ? "disabled" : ""}`;
  }
  const progressEl = document.getElementById("nonoAvatarProgress");
  const progress = metrics.progress || {};
  if (progressEl) {
    if (metrics.running) {
      const ratio = progress.total ? `（${progress.current || 0}/${progress.total}）` : "";
      progressEl.textContent = `运行中：${progress.stage || "正在扫描…"}${ratio}`;
      progressEl.classList.remove("hidden");
    } else {
      progressEl.textContent = "";
      progressEl.classList.add("hidden");
    }
  }
  const last = metrics.last || {};
  const lastEl = document.getElementById("nonoAvatarLast");
  if (lastEl) {
    lastEl.textContent = last.status
      ? `最近：${last.at || ""} · ${NONO_AVATAR_STATUS[last.status] || last.status} · ${last.title || ""} · ${last.detail || ""}`
      : "暂无扫描记录";
  }
  const history = document.getElementById("nonoAvatarHistory");
  if (history) {
    history.replaceChildren(
      ...(metrics.history || []).slice(0, 12).map((item) => {
        const line = document.createElement("div");
        line.textContent = `${item.at || ""} · ${NONO_AVATAR_STATUS[item.status] || item.status} · ${item.title || ""} · ${item.detail || ""}`;
        return line;
      }),
    );
  }
  const busy = Boolean(metrics.running) || !module.enabled;
  const dryRunBtn = document.getElementById("nonoAvatarDryRun");
  const incBtn = document.getElementById("nonoAvatarIncrementalScan");
  const forceBtn = document.getElementById("nonoAvatarForceScan");
  if (dryRunBtn) dryRunBtn.disabled = busy;
  if (incBtn) {
    incBtn.disabled = busy;
    incBtn.textContent = metrics.running ? "扫描中…" : "立即增量扫描";
  }
  if (forceBtn) forceBtn.disabled = busy;
  scheduleNonoAvatarPoll(Boolean(metrics.running));
}

function fillNonoAvatarSyncSettings(module, notice = "") {
  const config = module.config || {};
  const form = document.getElementById("nonoAvatarSyncSettingsForm");
  if (!form) return;
  setFormValue(form, "base_url", config.base_url || "");
  setFormValue(form, "username", config.username || "admin");
  setFormValue(form, "password", "");
  resetSecretInput(form.elements.password);
  setFormValue(form, "cron", config.cron || "30 4 * * *");
  form.elements.schedule_enabled.checked = config.schedule_enabled !== false;
  form.elements.sync_actors_before_scan.checked = config.sync_actors_before_scan !== false;
  form.elements.bypass_proxy.checked = config.bypass_proxy !== false;
  setFormValue(form, "request_delay_seconds", config.request_delay_seconds ?? 0.3);
  setFormValue(form, "request_timeout_seconds", config.request_timeout_seconds ?? 45);
  setFormValue(form, "sync_timeout_seconds", config.sync_timeout_seconds ?? 300);
  updateNonoAvatarCronPreview();
  renderNonoAvatarRuntime(module);
  const noticeEl = document.getElementById("nonoAvatarSyncSaveState");
  if (noticeEl) noticeEl.textContent = notice || "保存后定时任务与手动扫描会实时使用新配置。";
}

function collectNonoAvatarSyncSettings() {
  const form = document.getElementById("nonoAvatarSyncSettingsForm");
  const data = {
    base_url: form.elements.base_url.value.trim(),
    username: form.elements.username.value.trim() || "admin",
    cron: form.elements.cron.value.trim() || "30 4 * * *",
    schedule_enabled: form.elements.schedule_enabled.checked,
    sync_actors_before_scan: form.elements.sync_actors_before_scan.checked,
    bypass_proxy: form.elements.bypass_proxy.checked,
    request_delay_seconds: Number(form.elements.request_delay_seconds.value || 0),
    request_timeout_seconds: Number(form.elements.request_timeout_seconds.value || 45),
    sync_timeout_seconds: Number(form.elements.sync_timeout_seconds.value || 300),
  };
  const password = form.elements.password.value;
  if (password) data.password = password;
  return data;
}

async function saveNonoAvatarSyncConfig() {
  if (!updateNonoAvatarCronPreview()) {
    throw new Error("请先修正 Cron 表达式");
  }
  const result = await putJson("/api/modules/nono_avatar_sync", { config: collectNonoAvatarSyncSettings() });
  const index = state.modules.findIndex((module) => module.id === "nono_avatar_sync");
  if (index >= 0) state.modules[index] = result.module;
  fillNonoAvatarSyncSettings(result.module, result.ok ? "已保存，定时任务与手动扫描会使用新配置。" : "保存失败");
  await refreshModules();
  return result;
}

async function startNonoAvatarScan({ dryRun = false, force = false } = {}) {
  let question = "立即执行增量扫描？将同步 Emby 演员库（若已开启），对新演员/新增候选自动替换，并在神秘分享图更新时自动覆盖。";
  if (dryRun) {
    question = "执行只读预览检测（Dry-Run）？不会修改任何头像或本地状态，仅统计可新替换与可更新数量。";
  } else if (force) {
    question = "确认执行强制全量重刷？将无视本地基线与历史记录，把所有存在神秘分享候选的演员头像重新应用一遍（耗时约数分钟）。";
  }
  if (!window.confirm(question)) return;
  const notice = document.getElementById("nonoAvatarSyncSaveState");
  try {
    const result = await postJson("/api/modules/nono_avatar_sync/scan", { dry_run: dryRun, force });
    const index = state.modules.findIndex((module) => module.id === "nono_avatar_sync");
    if (index >= 0 && result.module) state.modules[index] = result.module;
    if (result.module) {
      renderNonoAvatarRuntime(result.module);
      if (notice) notice.textContent = dryRun ? "预览检测已开始，正在自动刷新进度…" : "扫描任务已开始，正在自动刷新进度…";
    }
  } catch (error) {
    if (notice) notice.textContent = error.message;
  }
}

document.getElementById("nonoAvatarDryRun")?.addEventListener("click", () => startNonoAvatarScan({ dryRun: true }));
document.getElementById("nonoAvatarIncrementalScan")?.addEventListener("click", () => startNonoAvatarScan({ dryRun: false, force: false }));
document.getElementById("nonoAvatarForceScan")?.addEventListener("click", () => startNonoAvatarScan({ dryRun: false, force: true }));
document.querySelector('#nonoAvatarSyncSettingsForm [name="cron"]')?.addEventListener("input", updateNonoAvatarCronPreview);

const CRON_FIELD_SPECS = [
  ["分钟", 0, 59],
  ["小时", 0, 23],
  ["日期", 1, 31],
  ["月份", 1, 12],
  ["星期", 0, 7],
];
const CRON_WEEKDAY_NAMES = {
  0: "周日",
  1: "周一",
  2: "周二",
  3: "周三",
  4: "周四",
  5: "周五",
  6: "周六",
};

function legacyTimesToCron(times) {
  if (!Array.isArray(times)) return "";
  const expressions = [];
  times.forEach((value) => {
    const match = String(value || "").trim().match(/^(\d{1,2}):(\d{2})(?::\d{2})?$/);
    if (!match) return;
    const hour = Number(match[1]);
    const minute = Number(match[2]);
    if (hour > 23 || minute > 59) return;
    const expression = `${minute} ${hour} * * *`;
    if (!expressions.includes(expression)) expressions.push(expression);
  });
  return expressions.join("\n");
}

function splitCronExpressions(value) {
  return String(value || "")
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function normalizeCronSchedule(value) {
  const expressions = splitCronExpressions(value);
  if (!expressions.length) throw new Error("Cron 表达式不能为空");
  return expressions
    .map((expression, index) => {
      try {
        return parseCronExpression(expression).source;
      } catch (error) {
        const prefix = expressions.length > 1 ? `第 ${index + 1} 行 ` : "";
        throw new Error(`${prefix}${error.message}`);
      }
    })
    .join("\n");
}

function parseCronExpression(expression) {
  const source = String(expression || "").trim().split(/\s+/).filter(Boolean).join(" ");
  const fields = source ? source.split(" ") : [];
  if (fields.length !== 5) throw new Error("Cron 表达式必须包含 5 个字段（分 时 日 月 周）");
  const values = fields.map((field, index) => {
    const [label, minimum, maximum] = CRON_FIELD_SPECS[index];
    return parseCronField(field, label, minimum, maximum, index === 4);
  });
  return {
    source,
    fields,
    minute: values[0],
    hour: values[1],
    day: values[2],
    month: values[3],
    weekday: values[4],
  };
}

function parseCronField(text, label, minimum, maximum, normalizeSunday = false) {
  const values = new Set();
  for (const part of String(text || "").split(",")) {
    if (!part) throw new Error(`Cron 的${label}字段包含空项`);
    const stepParts = part.split("/");
    if (stepParts.length > 2) throw new Error(`Cron 的${label}字段步长格式无效：${part}`);
    const base = stepParts[0];
    const hasStep = stepParts.length === 2;
    const step = hasStep ? cronInteger(stepParts[1], label, "步长") : 1;
    if (step <= 0) throw new Error(`Cron 的${label}字段步长必须大于 0`);

    let start;
    let end;
    if (base === "*") {
      start = minimum;
      end = maximum;
    } else if (base.includes("-")) {
      const range = base.split("-");
      if (range.length !== 2) throw new Error(`Cron 的${label}字段范围无效：${base}`);
      start = cronInteger(range[0], label, "范围起点");
      end = cronInteger(range[1], label, "范围终点");
    } else {
      start = cronInteger(base, label, "值");
      end = hasStep ? maximum : start;
    }
    if (start < minimum || start > maximum || end < minimum || end > maximum) {
      throw new Error(`Cron 的${label}字段必须在 ${minimum}–${maximum} 之间：${part}`);
    }
    if (start > end) throw new Error(`Cron 的${label}字段范围起点不能大于终点：${part}`);
    for (let value = start; value <= end; value += step) {
      values.add(normalizeSunday && value === 7 ? 0 : value);
    }
  }
  return Array.from(values).sort((left, right) => left - right);
}

function cronInteger(value, label, kind) {
  if (!/^\d+$/.test(String(value || ""))) {
    throw new Error(`Cron 的${label}字段${kind}必须是整数：${value || "空"}`);
  }
  return Number(value);
}

function cronWildcardStep(value) {
  const match = String(value || "").match(/^\*\/(\d+)$/);
  return match ? Number(match[1]) : null;
}

function fixedCronTimes(parsed) {
  if (parsed.hour.length * parsed.minute.length > 12) return [];
  const times = [];
  parsed.hour.forEach((hour) => {
    parsed.minute.forEach((minute) => times.push(`${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`));
  });
  return times;
}

function describeCronSchedule(value) {
  return splitCronExpressions(normalizeCronSchedule(value)).map(describeCronExpression).join("；");
}

function describeCronExpression(expression) {
  const parsed = parseCronExpression(expression);
  const [minuteText, hourText, dayText, monthText, weekdayText] = parsed.fields;
  const minuteStep = cronWildcardStep(minuteText);
  if (minuteStep && [hourText, dayText, monthText, weekdayText].every((item) => item === "*")) {
    return `每隔 ${minuteStep} 分钟发送一次`;
  }
  if (parsed.source === "* * * * *") return "每分钟发送一次";

  const times = fixedCronTimes(parsed);
  const timeDescription = times.join("、");
  const dayStep = cronWildcardStep(dayText);
  if (dayStep && monthText === "*" && weekdayText === "*" && timeDescription) {
    return `每月从 1 日开始每隔 ${dayStep} 天，于 ${timeDescription} 发送`;
  }
  if (dayText === "*" && monthText === "*" && weekdayText !== "*" && timeDescription) {
    const weekdays = [1, 2, 3, 4, 5, 6, 0]
      .filter((value) => parsed.weekday.includes(value))
      .map((value) => CRON_WEEKDAY_NAMES[value])
      .join("、");
    return `每${weekdays} ${timeDescription} 发送`;
  }
  if (dayText === "*" && monthText === "*" && weekdayText === "*" && timeDescription) {
    const hourStep = cronWildcardStep(hourText);
    if (hourStep && parsed.minute.length === 1) {
      return `每隔 ${hourStep} 小时的第 ${String(parsed.minute[0]).padStart(2, "0")} 分钟发送一次`;
    }
    return `每天 ${timeDescription} 发送`;
  }
  if (dayText === "*" && monthText === "*" && weekdayText === "*" && hourText === "*" && parsed.minute.length === 1) {
    return `每小时第 ${String(parsed.minute[0]).padStart(2, "0")} 分钟发送`;
  }
  if (monthText === "*" && weekdayText === "*" && timeDescription && parsed.day.length <= 8) {
    return `每月 ${parsed.day.map((value) => `${value} 日`).join("、")} ${timeDescription} 发送`;
  }
  if (weekdayText === "*" && timeDescription && parsed.month.length <= 4 && parsed.day.length <= 4) {
    const months = parsed.month.map((value) => `${value} 月`).join("、");
    const days = parsed.day.map((value) => `${value} 日`).join("、");
    return `每年 ${months} ${days} ${timeDescription} 发送`;
  }
  return `按 Cron「${parsed.source}」执行`;
}

function updateCronSummary(card) {
  const input = card.querySelector('[data-field="cron"]');
  const summary = card.querySelector(".cron-summary");
  if (!input || !summary) return false;
  try {
    summary.textContent = `当前通知方式：${describeCronSchedule(input.value)}`;
    summary.className = "cron-summary valid";
    input.setCustomValidity("");
    input.setAttribute("aria-invalid", "false");
    return true;
  } catch (error) {
    summary.textContent = `配置有误：${error.message}`;
    summary.className = "cron-summary invalid";
    input.setCustomValidity(error.message);
    input.setAttribute("aria-invalid", "true");
    return false;
  }
}

function showCheckinSettings(module, notice = "") {
  const tasks = Array.isArray(module.config?.tasks) ? module.config.tasks : [];
  document.getElementById("checkinModuleState").textContent = module.enabled ? "模块已启用" : "模块未启用";
  document.getElementById("checkinModuleState").className = `tag ${module.enabled ? "enabled" : "disabled"}`;
  document.getElementById("checkinTaskCount").textContent = `签到 ${tasks.length} 个`;
  document.getElementById("checkinSaveState").textContent = notice || "保存后自动签到调度会实时使用新配置。";
  renderCheckinTargetOptions();
  const list = document.getElementById("checkinTasks");
  list.innerHTML = "";
  tasks.forEach((task) => list.appendChild(checkinTaskForm(task)));
  if (!tasks.length) {
    list.innerHTML = '<div class="empty-state">还没有签到任务。点击“新增签到”创建第一个定时消息。</div>';
  }
}

function addCheckinTask() {
  const list = document.getElementById("checkinTasks");
  const empty = list.querySelector(".empty-state");
  if (empty) empty.remove();
  const card = checkinTaskForm(newCheckinTask());
  list.appendChild(card);
  document.getElementById("checkinTaskCount").textContent = `签到 ${list.querySelectorAll(".template-card").length} 个`;
  markViewDirty("moduleCheckin");
  window.uiStudio?.onTemplateAdded?.("moduleCheckin", card);
}

function newCheckinTask() {
  return {
    id: `checkin_${Date.now()}`,
    name: "",
    enabled: true,
    target: "",
    target_title: "",
    cron: "0 9 * * *",
    message: "签到",
  };
}

function checkinTaskForm(task) {
  const card = document.createElement("section");
  card.className = "template-card";
  card.dataset.taskId = task.id || `checkin_${Date.now()}`;
  const schedule = String(task.cron || "").trim() || legacyTimesToCron(task.times) || "0 9 * * *";
  card.innerHTML = `
    <div class="template-head">
      <label class="inline-check"><input data-field="enabled" type="checkbox" ${task.enabled === false ? "" : "checked"}> 启用</label>
      <button class="danger" data-action="remove-checkin-task">删除</button>
    </div>
    <div class="template-fields">
      <label><span>任务名称</span><input data-field="name" type="text" value="${escapeAttr(task.name || "")}" placeholder="每日签到"></label>
      <label><span>目标群组/Bot</span><input data-field="target" list="checkinTargetOptions" type="text" value="${escapeAttr(task.target || "")}" placeholder="-100... / @bot_username"></label>
      <div class="cron-field wide-field">
        <label>
          <span>Cron 表达式</span>
          <textarea data-field="cron" rows="2" spellcheck="false" autocapitalize="off" placeholder="0 9 * * *">${escapeHtml(schedule)}</textarea>
        </label>
        <div class="cron-order">字段顺序：分　时　日　月　周；需要多个独立时间时可每行填写一条。</div>
        <div class="cron-examples" aria-label="Cron 快捷示例">
          <span>快捷填入</span>
          <button type="button" data-cron="*/30 * * * *">每 30 分钟</button>
          <button type="button" data-cron="0 9 * * *">每天 09:00</button>
          <button type="button" data-cron="0 9 */3 * *">每隔 3 天 09:00</button>
          <button type="button" data-cron="0 9 * * 1">每周一 09:00</button>
          <button type="button" data-cron="0 9 * * 1-5">工作日 09:00</button>
        </div>
        <div class="cron-summary" role="status" aria-live="polite"></div>
      </div>
      <label class="wide-field"><span>发送内容</span><textarea data-field="message" rows="3" placeholder="签到">${escapeHtml(task.message || "")}</textarea></label>
    </div>
  `;
  const cronInput = card.querySelector('[data-field="cron"]');
  cronInput.addEventListener("input", () => updateCronSummary(card));
  card.querySelectorAll("[data-cron]").forEach((button) => {
    button.addEventListener("click", () => {
      cronInput.value = button.dataset.cron;
      updateCronSummary(card);
      cronInput.focus();
    });
  });
  card.querySelector('[data-action="remove-checkin-task"]').addEventListener("click", () => {
    card.remove();
    const list = document.getElementById("checkinTasks");
    const count = list.querySelectorAll(".template-card").length;
    document.getElementById("checkinTaskCount").textContent = `签到 ${count} 个`;
    if (!count) list.innerHTML = '<div class="empty-state">还没有签到任务。点击“新增签到”创建第一个定时消息。</div>';
  });
  updateCronSummary(card);
  return card;
}

function collectCheckinSettings() {
  return {
    tasks: Array.from(document.querySelectorAll("#checkinTasks .template-card")).map((card, index) => {
      const target = card.querySelector('[data-field="target"]').value.trim();
      const targetItem = state.checkinTargets.find((item) => item.id === target || item.username === target || `@${item.username}` === target);
      const cronInput = card.querySelector('[data-field="cron"]');
      let cron;
      try {
        cron = normalizeCronSchedule(cronInput.value);
      } catch (error) {
        updateCronSummary(card);
        cronInput.focus();
        cronInput.reportValidity();
        const name = card.querySelector('[data-field="name"]').value.trim() || `第 ${index + 1} 个签到任务`;
        throw new Error(`${name}：${error.message}`);
      }
      return {
        id: card.dataset.taskId,
        name: card.querySelector('[data-field="name"]').value.trim(),
        enabled: card.querySelector('[data-field="enabled"]').checked,
        target,
        target_title: targetItem?.title || "",
        cron,
        message: card.querySelector('[data-field="message"]').value.trim(),
      };
    }),
  };
}

async function loadCheckinTargets() {
  const stateLabel = document.getElementById("checkinTargetState");
  stateLabel.textContent = "正在加载群组和 Bot...";
  try {
    const data = await getJson("/api/telegram-targets");
    state.checkinTargets = data.targets || [];
    renderCheckinTargetOptions();
    stateLabel.textContent = data.error ? `加载失败：${data.error}` : `已加载 ${state.checkinTargets.length} 个目标`;
  } catch (error) {
    stateLabel.textContent = `加载失败：${error.message}`;
  }
}

function renderCheckinTargetOptions() {
  let options = document.getElementById("checkinTargetOptions");
  if (!options) {
    options = document.createElement("datalist");
    options.id = "checkinTargetOptions";
    document.body.appendChild(options);
  }
  options.innerHTML = state.checkinTargets
    .map((item) => `<option value="${escapeAttr(item.id)}">${escapeHtml(item.title)} · ${escapeHtml(item.kind)}${item.username ? ` · @${escapeHtml(item.username)}` : ""}</option>`)
    .join("");
}

async function saveCheckinConfig() {
  const result = await putJson("/api/modules/checkin", { config: collectCheckinSettings() });
  const index = state.modules.findIndex((module) => module.id === "checkin");
  if (index >= 0) state.modules[index] = result.module;
  showCheckinSettings(result.module, result.ok ? "已保存并实时生效。" : "保存失败");
  await refreshModules();
  return result;
}

async function refreshAiUsage() {
  try {
    const range = document.getElementById("usageRange").value;
    const data = await getJson(`/api/ai/usage?range=${encodeURIComponent(range)}`);
    renderUsage(data);
  } catch (error) {
    showToast(`加载 AI 用量统计失败：${error.message}`, "error");
  }
}

function renderUsage(data) {
  state.lastUsageData = data;
  const summary = data.summary || {};
  const series = data.series || [];
  const requestSeries = series.map((item) => Number(item.requests || 0));
  const tokenSeries = series.map((item) => Number(item.total_tokens || 0));
  const kpis = [
    {
      key: "requests",
      label: "请求总数",
      value: formatNumber(summary.requests),
      sub: `<span class="dot success"></span>成功 ${formatNumber(summary.success)} <span class="dot failed"></span>失败 ${formatNumber(summary.failed)}`,
      color: chartToken("--chart-kpi-requests", "#475569"),
      fillTop: chartToken("--chart-kpi-requests-top", "rgba(71, 85, 105, 0.22)"),
      values: requestSeries,
    },
    {
      key: "tokens",
      label: "Token 总数",
      value: compactNumber(summary.total_tokens),
      sub: `输入 ${compactNumber(summary.input_tokens)} / 输出 ${compactNumber(summary.output_tokens)}`,
      color: chartToken("--chart-kpi-tokens", "#2563eb"),
      fillTop: chartToken("--chart-kpi-tokens-top", "rgba(37, 99, 235, 0.22)"),
      values: tokenSeries,
    },
    {
      key: "rpm",
      label: "RPM",
      value: Number(summary.rpm || 0).toFixed(2),
      sub: `请求总数 ${formatNumber(summary.requests)} · 平均耗时 ${formatMs(summary.avg_latency_ms)}`,
      color: chartToken("--chart-kpi-rpm", "#0b7a75"),
      fillTop: chartToken("--chart-kpi-rpm-top", "rgba(11, 122, 117, 0.24)"),
      values: requestSeries,
    },
    {
      key: "tpm",
      label: "TPM",
      value: formatUsageRate(summary.tpm),
      sub: `Token 总数 ${compactNumber(summary.total_tokens)}`,
      color: chartToken("--chart-kpi-tpm", "#c27803"),
      fillTop: chartToken("--chart-kpi-tpm-top", "rgba(194, 120, 3, 0.22)"),
      values: tokenSeries,
    },
  ];
  document.getElementById("usageKpis").innerHTML = kpis
    .map(
      (item) => `
        <article class="usage-card usage-card-${item.key}">
          <div class="usage-card-top">
            <span>${item.label}</span>
            <b></b>
          </div>
          <strong>${item.value}</strong>
          <small>${item.sub}</small>
          <canvas id="usageSpark-${item.key}" class="usage-sparkline" height="68"></canvas>
        </article>
      `,
    )
    .join("");
  kpis.forEach((item) => {
    drawUsageSparkline(`usageSpark-${item.key}`, item.values, item.color, item.fillTop);
  });
  renderUsageRows("usageModelRows", data.models || [], "model");
  renderUsageRows("usageFeatureRows", data.features || [], "feature");

  const rangeVal = document.getElementById("usageRange")?.value || "today";
  if (rangeVal === "today" || !document.getElementById("kpiAiValue")?.dataset.populated) {
    const kpiAiValue = document.getElementById("kpiAiValue");
    const kpiAiSub = document.getElementById("kpiAiSub");
    if (kpiAiValue) {
      kpiAiValue.textContent = `${compactNumber(summary.total_tokens || 0)} tok`;
      kpiAiValue.dataset.populated = "1";
    }
    if (kpiAiSub) {
      kpiAiSub.textContent = `请求 ${formatNumber(summary.requests || 0)} 次 · 平均耗时 ${formatMs(summary.avg_latency_ms || 0)}`;
    }
  }
}

function renderUsageRows(targetId, rows, labelKey) {
  const target = document.getElementById(targetId);
  if (!rows.length) {
    const colspan = labelKey === "model" ? 7 : 5;
    target.innerHTML = `<tr><td colspan="${colspan}">暂无记录</td></tr>`;
    return;
  }
  target.innerHTML = rows
    .map((row) => {
      if (labelKey === "model") {
        return `<tr><td>${escapeHtml(row.model)}</td><td>${formatNumber(row.requests)}</td><td>${formatNumber(row.total_tokens)}</td><td>${formatNumber(row.input_tokens)}</td><td>${formatNumber(row.output_tokens)}</td><td>${formatMs(row.avg_latency_ms)}</td><td>${formatRate(row.success_rate)}</td></tr>`;
      }
      return `<tr><td>${escapeHtml(row.feature)}</td><td>${formatNumber(row.requests)}</td><td>${formatNumber(row.total_tokens)}</td><td>${formatMs(row.avg_latency_ms)}</td><td>${formatRate(row.success_rate)}</td></tr>`;
    })
    .join("");
}

function drawUsageSparkline(canvasId, values, color, fillTop) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const normalized = values.length ? values : [0];
  drawLineChart(canvas, [{ values: normalized, color, fillTop }], Math.max(...normalized, 1), { compact: true });
}

let logProgrammaticScroll = false;

function logRecordKey(record) {
  if (!record || typeof record !== "object") return "";
  return `${record.time || ""}|${record.level || ""}|${record.name || ""}|${record.message || ""}`;
}

function scrollLogsToBottom(smooth = false) {
  const box = document.getElementById("liveLogs");
  if (!box) return;
  logProgrammaticScroll = true;
  if (smooth && typeof box.scrollTo === "function") {
    box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
  } else {
    box.scrollTop = box.scrollHeight;
  }
  window.setTimeout(() => {
    logProgrammaticScroll = false;
  }, 80);
  document.getElementById("logScrollBottomBtn")?.classList.add("hidden");
}

function syncLogToolbarUI() {
  const scrollBtn = document.getElementById("toggleLogAutoScrollBtn");
  if (scrollBtn) {
    const active = Boolean(state.logAutoScroll);
    scrollBtn.setAttribute("aria-pressed", String(active));
    scrollBtn.classList.toggle("is-paused", !active);
    scrollBtn.innerHTML = `<span class="nav-ico mini-ico">${iconSvg(active ? "pause" : "play")}</span><span>${active ? "暂停滚动" : "恢复滚动"}</span>`;
  }
  const wrapBtn = document.getElementById("toggleLogWrapBtn");
  if (wrapBtn) {
    const wrapped = Boolean(state.logWordWrap);
    wrapBtn.setAttribute("aria-pressed", String(wrapped));
    wrapBtn.classList.toggle("is-active", wrapped);
  }
  const box = document.getElementById("liveLogs");
  if (box) {
    box.classList.toggle("nowrap", !state.logWordWrap);
  }
  document.querySelectorAll("[data-log-tab]").forEach((tab) => {
    const isSel = tab.dataset.logTab === state.logSourceTab;
    tab.classList.toggle("active", isSel);
    tab.setAttribute("aria-selected", String(isSel));
  });
  document.getElementById("logArchiveStrip")?.classList.toggle("hidden", state.logSourceTab !== "archive");
  const titleEl = document.getElementById("logSourceTitle");
  if (titleEl) {
    titleEl.textContent = state.logsViewingFile && state.activeLogFile ? state.activeLogFile : "系统日志";
  }
}

async function switchLogTab(tab) {
  const next = tab === "archive" ? "archive" : "live";
  state.logSourceTab = next;
  if (next === "live") {
    state.logsViewingFile = false;
    state.activeLogFile = "";
    syncLogToolbarUI();
    updateLogRefreshState();
    await refreshLogs();
    return;
  }
  syncLogToolbarUI();
  await refreshLogFiles();
  if (!state.activeLogFile && state.logFilesList.length) {
    await readLogFile(state.logFilesList[0].name);
  } else if (state.activeLogFile) {
    await readLogFile(state.activeLogFile);
  } else {
    state.logsViewingFile = true;
    state.logFileContent = "";
    renderLogOutput();
    updateLogRefreshState("暂无历史日志归档文件");
  }
}

async function refreshLogs() {
  state.logClearedCursor = "";
  if (state.logSourceTab === "archive" && state.activeLogFile) {
    await readLogFile(state.activeLogFile);
    await refreshLogFiles();
    return;
  }
  state.logSourceTab = "live";
  state.logsViewingFile = false;
  state.activeLogFile = "";
  syncLogToolbarUI();
  try {
    await refreshRecentLogs();
    await refreshLogFiles();
    updateLogRefreshState();
  } catch (error) {
    showToast(`刷新日志失败：${error.message}`, "error");
  }
}

async function refreshRecentLogs() {
  const recent = await getJson("/api/logs/recent");
  state.recentLogRecords = Array.isArray(recent.records) ? recent.records : [];
  renderLogOutput();
}

function highlightLogText(text, query) {
  const safe = escapeHtml(text);
  if (!query) return safe;
  const escapedQuery = query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  try {
    return safe.replace(new RegExp(escapedQuery, "gi"), (match) => `<mark class="log-hit">${match}</mark>`);
  } catch (_e) {
    return safe;
  }
}

function renderLogOutput() {
  const box = document.getElementById("liveLogs");
  if (!box) return;
  const levelFilter = state.logLevelFilter || "ALL";
  const query = (state.logSearchQuery || "").trim();
  const queryLower = query.toLowerCase();

  let linesHtml = [];
  let totalCount = 0;
  let filteredCount = 0;

  if (state.logsViewingFile) {
    const rawLines = String(state.logFileContent || "").split(/\r?\n/).filter((l) => l.length > 0);
    totalCount = rawLines.length;
    rawLines.forEach((line) => {
      const match = line.match(/^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s+(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\s+(?:\[([^\]]+)\]\s*)?(.*)$/i);
      const lvl = match ? match[2].toUpperCase() : "";
      if (levelFilter !== "ALL") {
        if (levelFilter === "WARNING" && lvl !== "WARNING" && lvl !== "WARN") return;
        if (levelFilter === "ERROR" && lvl !== "ERROR" && lvl !== "CRITICAL") return;
        if (levelFilter !== "WARNING" && levelFilter !== "ERROR" && lvl !== levelFilter) return;
      }
      if (queryLower && !line.toLowerCase().includes(queryLower)) return;
      filteredCount += 1;
      if (match) {
        const [, ts, level, loggerName, msg] = match;
        const lvlClass = `lvl-${level.toLowerCase()}`;
        linesHtml.push(
          `<span class="log-line ${lvlClass}-row"><span class="log-ts">[${escapeHtml(ts)}]</span> <span class="log-lvl ${lvlClass}">${escapeHtml(level)}</span>${loggerName ? ` <span class="log-logger">${escapeHtml(loggerName)}:</span>` : ""} <span class="log-msg">${highlightLogText(msg, query)}</span></span>`,
        );
      } else {
        linesHtml.push(`<span class="log-line"><span class="log-msg">${highlightLogText(line, query)}</span></span>`);
      }
    });
  } else {
    let records = state.recentLogRecords || [];
    if (state.logClearedCursor) {
      let cutIdx = -1;
      for (let i = records.length - 1; i >= 0; i -= 1) {
        if (logRecordKey(records[i]) === state.logClearedCursor) {
          cutIdx = i;
          break;
        }
      }
      if (cutIdx >= 0) records = records.slice(cutIdx + 1);
    }
    totalCount = records.length;
    records.forEach((record) => {
      const level = String(record.level || "INFO").toUpperCase();
      if (levelFilter !== "ALL") {
        if (levelFilter === "WARNING" && level !== "WARNING" && level !== "WARN") return;
        if (levelFilter === "ERROR" && level !== "ERROR" && level !== "CRITICAL") return;
        if (levelFilter !== "WARNING" && levelFilter !== "ERROR" && level !== levelFilter) return;
      }
      const fullLine = `[${record.time || ""}] ${level} ${record.name || ""}: ${record.message || ""}`;
      if (queryLower && !fullLine.toLowerCase().includes(queryLower)) return;
      filteredCount += 1;
      const lvlClass = `lvl-${level.toLowerCase()}`;
      linesHtml.push(
        `<span class="log-line ${lvlClass}-row"><span class="log-ts">[${escapeHtml(record.time || "")}]</span> <span class="log-lvl ${lvlClass}">${escapeHtml(level)}</span> <span class="log-logger">${escapeHtml(record.name || "")}:</span> <span class="log-msg">${highlightLogText(record.message || "", query)}</span></span>`,
      );
    });
  }

  box.innerHTML = linesHtml.length ? linesHtml.join("") : '<span class="log-empty-hint">当前筛选条件下暂无日志输出</span>';
  const countEl = document.getElementById("logLineCount");
  if (countEl) countEl.textContent = `${filteredCount} / ${totalCount} 行`;
  if (state.logAutoScroll && !state.logsViewingFile) {
    window.requestAnimationFrame(() => scrollLogsToBottom(false));
  }
}

async function refreshLogFiles() {
  const files = await getJson("/api/logs/files");
  const list = Array.isArray(files.files) ? files.files : [];
  state.logFilesList = list;
  const countBadge = document.getElementById("logArchiveCount");
  if (countBadge) countBadge.textContent = String(list.length);

  const fileList = document.getElementById("logFiles");
  if (!fileList) return;
  fileList.innerHTML = "";
  if (!list.length) {
    fileList.innerHTML = '<div class="empty-state">暂无历史日志文件</div>';
    return;
  }
  list.forEach((file) => {
    const row = document.createElement("div");
    row.className = `log-archive-chip ${state.activeLogFile === file.name ? "active" : ""}`;
    row.innerHTML = `
      <button type="button" class="log-archive-select" data-file="${escapeAttr(file.name)}" title="${escapeAttr(file.name)}">
        <span class="log-archive-name">${escapeHtml(file.name)}</span>
        <span class="log-archive-size">${formatBytes(file.size)}</span>
      </button>
      <a class="log-archive-dl" href="/api/logs/download?file=${encodeURIComponent(file.name)}" title="下载 ${escapeAttr(file.name)}" aria-label="下载 ${escapeAttr(file.name)}">${iconSvg("download")}</a>
    `;
    row.querySelector("button")?.addEventListener("click", () => void readLogFile(file.name));
    fileList.appendChild(row);
  });
}

async function readLogFile(name) {
  try {
    const data = await getJson(`/api/logs/read?file=${encodeURIComponent(name)}&lines=800`);
    state.logSourceTab = "archive";
    state.logsViewingFile = true;
    state.activeLogFile = name;
    state.logFileContent = data.content || "";
    syncLogToolbarUI();
    renderLogOutput();
    document.querySelectorAll("#logFiles .log-archive-chip").forEach((row) => {
      row.classList.toggle("active", row.querySelector("button")?.dataset.file === name);
    });
    updateLogRefreshState(`正在查看历史归档 ${name}（最近 800 行），可点击右上角下载完整日志。`);
    window.requestAnimationFrame(() => scrollLogsToBottom(false));
  } catch (error) {
    showToast(`读取日志失败：${error.message}`, "error");
  }
}

function updateLogRefreshState(message = "") {
  const label = document.getElementById("logRefreshState");
  if (!label) return;
  if (message) {
    label.textContent = message;
    return;
  }
  const intervalText = formatRefreshInterval(state.logRefreshIntervalSeconds);
  label.textContent = state.logAutoRefresh
    ? `Telebot 本体运行日志，每 ${intervalText} 秒自动拉取。`
    : "Telebot 本体运行日志（自动拉取已暂停）。";
}

function handleLogRefreshIntervalChange(event, formatValue = true) {
  const seconds = parseRefreshInterval(event.target.value);
  if (seconds === null) return;
  state.logRefreshIntervalSeconds = seconds;
  localStorage.setItem(LOG_REFRESH_INTERVAL_KEY, String(seconds));
  if (formatValue) event.target.value = formatRefreshInterval(seconds);
  updateLogRefreshState();
  scheduleLogRefreshLoop();
}

function loadLogRefreshIntervalSeconds() {
  return parseRefreshInterval(localStorage.getItem(LOG_REFRESH_INTERVAL_KEY)) || DEFAULT_LOG_REFRESH_INTERVAL_SECONDS;
}

function parseRefreshInterval(value) {
  const seconds = Number.parseFloat(value);
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  return Math.max(MIN_LOG_REFRESH_INTERVAL_SECONDS, Math.round(seconds * 1000) / 1000);
}

function formatRefreshInterval(seconds) {
  return Number(seconds).toFixed(3).replace(/\.?0+$/, "");
}

function scheduleLogRefreshLoop() {
  if (logRefreshTimer) window.clearTimeout(logRefreshTimer);
  if (!state.logAutoRefresh) return;
  logRefreshTimer = window.setTimeout(runLogRefreshLoop, state.logRefreshIntervalSeconds * 1000);
}

async function runLogRefreshLoop() {
  const logsView = document.getElementById("logs");
  if (logsView?.classList.contains("active") && state.logAutoRefresh && !state.logsViewingFile && !logRefreshInFlight) {
    logRefreshInFlight = true;
    try {
      await refreshRecentLogs();
      updateLogRefreshState();
    } catch (error) {
      document.getElementById("logRefreshState").textContent = `自动刷新失败：${error.message}`;
    } finally {
      logRefreshInFlight = false;
    }
  }
  scheduleLogRefreshLoop();
}

async function refreshSettings() {
  const data = await getJson("/api/settings");
  state.settings = data;
  fillTelegramAccountSettings(data);
  fillProxySettings(data);
  rememberGroupNamesFromConfig(data.telegram?.monitored_group_meta || {});
  if (!state.groups.length) {
    renderGroupsFromConfig(data.telegram.monitored_groups);
  } else {
    updateGroupCount();
  }
  window.uiStudio?.onSettingsUpdated?.(data.telegram?.monitored_groups || []);
  populateDeepReportChatOptions();
}

let tgQrPollTimer = null;
let tgQrCountdownTimer = null;
let tgQrState = {
  state: "idle",
  expiresAt: 0,
  version: 0,
};

function openTelegramLoginModal() {
  showView("settings");
  void refreshSettings();
  window.setTimeout(() => {
    window.uiStudio?.openSettingsSection?.("settingsTelegramAccountCard");
  }, 20);
}

function openProxyConfigModal() {
  showView("settings");
  void refreshSettings();
  window.setTimeout(() => {
    window.uiStudio?.openSettingsSection?.("settingsProxyCard");
  }, 20);
}

function fillTelegramAccountSettings(settingsData) {
  const form = document.getElementById("tgAccountForm");
  const tg = settingsData?.telegram || {};
  if (form) {
    if (form.elements.enabled) form.elements.enabled.checked = Boolean(tg.enabled);
    if (form.elements.api_id) form.elements.api_id.value = tg.api_id != null ? String(tg.api_id) : "";
    if (form.elements.session_name) form.elements.session_name.value = tg.session_name || "telegram_bot";
    if (form.elements.api_hash) {
      form.elements.api_hash.value = "";
      form.elements.api_hash.placeholder = tg.has_api_hash ? "已配置（留空保持不变）" : "粘贴 Telegram API Hash";
      resetSecretInput(form.elements.api_hash);
    }
    if (form.elements.bot_token) {
      form.elements.bot_token.value = "";
      form.elements.bot_token.placeholder = tg.has_bot_token ? "已配置 Bot Token（留空保持不变）" : "留空表示个人账号扫码模式";
      resetSecretInput(form.elements.bot_token);
    }
  }
  const hashState = document.getElementById("tgApiHashState");
  if (hashState) hashState.textContent = tg.has_api_hash ? "· 已配置" : "· 未配置";
  const tokenState = document.getElementById("tgBotTokenState");
  if (tokenState) tokenState.textContent = tg.has_bot_token ? "· 已配置（当前为机器人模式）" : "· 未配置";
  const clearTokenWrap = document.getElementById("tgClearBotTokenWrap");
  const clearTokenCheck = document.getElementById("tgClearBotToken");
  if (clearTokenWrap) clearTokenWrap.classList.toggle("hidden", !tg.has_bot_token);
  if (clearTokenCheck) clearTokenCheck.checked = false;

  const runtime = settingsData?.telegram_runtime || state.status?.telegram || {};
  renderTelegramAccountRuntime(runtime);
}

function renderTelegramAccountRuntime(tg) {
  if (!tg || typeof tg !== "object") return;
  const pill = document.getElementById("tgAccountStatusPill");
  const nameEl = document.getElementById("tgAccountDisplayName");
  const detailEl = document.getElementById("tgAccountStatusDetail");
  const logoutBtn = document.getElementById("tgLogoutBtn");
  const qrStartBtn = document.getElementById("tgQrStartBtn");
  const connected = Boolean(tg.connected);
  const authState = String(tg.auth_state || "");
  const account = tg.account || null;

  if (pill) {
    if (connected) {
      pill.textContent = tg.proxy_active ? "已连接 · 代理中" : "已连接";
      pill.className = "summary-pill ok";
    } else if (authState === "needs_login") {
      pill.textContent = "待扫码登录";
      pill.className = "summary-pill warn";
    } else if (tg.enabled === false) {
      pill.textContent = "已禁用";
      pill.className = "summary-pill";
    } else if (authState === "unconfigured") {
      pill.textContent = "未配置凭据";
      pill.className = "summary-pill warn";
    } else {
      pill.textContent = "未连接";
      pill.className = "summary-pill err";
    }
  }
  if (nameEl) {
    if (connected && account) {
      const handle = account.username ? ` (@${account.username})` : "";
      const idText = account.id != null ? ` · ID ${account.id}` : "";
      nameEl.textContent = `${account.display_name || "Telegram 账号"}${handle}${idText}`;
    } else if (connected) {
      nameEl.textContent = "Telegram 会话已在线";
    } else if (authState === "needs_login") {
      nameEl.textContent = "尚未登录 Telegram 账号";
    } else {
      nameEl.textContent = "Telegram 未连接";
    }
  }
  if (detailEl) {
    if (connected) {
      const modeText = account?.is_bot ? "机器人会话" : "个人账号会话";
      const netText = tg.proxy_active ? "当前通过系统代理连接" : "当前直连 / 透明代理连接";
      detailEl.textContent = `${modeText} · Session: ${tg.session_name || "telegram_bot"} · ${netText}`;
    } else if (tg.last_error) {
      detailEl.textContent = tg.last_error;
    } else {
      detailEl.textContent = "配置 API ID / API Hash 后点击「生成二维码」即可扫码登录。";
    }
  }
  if (logoutBtn) {
    logoutBtn.classList.toggle("hidden", !connected);
  }
  if (qrStartBtn && tgQrState.state !== "pending" && tgQrState.state !== "password_required") {
    qrStartBtn.textContent = connected ? "重新扫码 / 切换账号" : "生成二维码";
  }
}

function collectTelegramAccountPayload() {
  const form = document.getElementById("tgAccountForm");
  if (!form) return {};
  const apiIdRaw = String(form.elements.api_id?.value || "").trim();
  const payload = {
    enabled: Boolean(form.elements.enabled?.checked),
    api_id: apiIdRaw ? Number(apiIdRaw) : null,
    session_name: String(form.elements.session_name?.value || "").trim() || "telegram_bot",
  };
  const apiHash = String(form.elements.api_hash?.value || "").trim();
  if (apiHash) payload.api_hash = apiHash;
  const clearBotToken = Boolean(document.getElementById("tgClearBotToken")?.checked);
  const botToken = String(form.elements.bot_token?.value || "").trim();
  if (clearBotToken) {
    payload.clear_bot_token = true;
  } else if (botToken) {
    payload.bot_token = botToken;
  }
  return payload;
}

async function saveTelegramAccountSettings() {
  const payload = collectTelegramAccountPayload();
  const result = await putJson("/api/settings", { telegram: payload, reconnect_telegram: true });
  state.settings = result.settings;
  if (state.status && result.telegram) {
    state.status.telegram = result.telegram;
  }
  fillTelegramAccountSettings(result.settings);
  await refreshStatus();
  const authState = result.telegram?.auth_state;
  const keepModalOpen = !result.telegram?.connected;
  let toastMessage = "Telegram 账号配置已保存";
  if (result.telegram?.connected) {
    toastMessage = "Telegram 账号配置已保存并连接上线";
  } else if (authState === "needs_login") {
    toastMessage = "凭据已保存，请点击「生成二维码」扫码登录";
  } else if (result.telegram?.last_error) {
    toastMessage = `配置已保存：${result.telegram.last_error}`;
  }
  return { ...result, keepModalOpen, toastMessage };
}

function stopTelegramQrTimers() {
  if (tgQrPollTimer) {
    window.clearInterval(tgQrPollTimer);
    tgQrPollTimer = null;
  }
  if (tgQrCountdownTimer) {
    window.clearInterval(tgQrCountdownTimer);
    tgQrCountdownTimer = null;
  }
}

function setQrFeedback(message, { isError = false, showProxyBtn = false } = {}) {
  const box = document.getElementById("tgQrFeedback");
  const textEl = document.getElementById("tgQrFeedbackText");
  const proxyBtn = document.getElementById("tgQrOpenProxyBtn");
  if (!box || !textEl) return;
  if (!message) {
    box.classList.add("hidden");
    box.classList.remove("is-error", "is-success");
    return;
  }
  textEl.textContent = message;
  box.classList.remove("hidden", "is-error", "is-success");
  box.classList.add(isError ? "is-error" : "is-success");
  if (proxyBtn) proxyBtn.classList.toggle("hidden", !showProxyBtn);
}

function updateQrCountdownText() {
  const el = document.getElementById("tgQrCountdown");
  if (!el || tgQrState.state !== "pending") return;
  const left = Math.max(0, Math.ceil(tgQrState.expiresAt - Date.now() / 1000));
  el.textContent = left > 0 ? `有效期剩余 ${left} 秒 · 等待手机扫码确认` : "二维码即将自动刷新…";
}

function renderTelegramQrView(data) {
  if (!data || typeof data !== "object") return;
  const qrState = String(data.state || "idle");
  tgQrState.state = qrState;
  tgQrState.version = Number(data.version || 0);
  if (qrState === "pending") {
    const expiresIn = Number(data.expires_in || 30);
    tgQrState.expiresAt = Date.now() / 1000 + Math.max(1, expiresIn);
  } else {
    tgQrState.expiresAt = 0;
  }

  const stage = document.getElementById("tgQrStage");
  const img = document.getElementById("tgQrImage");
  const box2fa = document.getElementById("tgQr2faBox");
  const hint2fa = document.getElementById("tgQrPasswordHint");
  const startBtn = document.getElementById("tgQrStartBtn");
  const refreshBtn = document.getElementById("tgQrRefreshBtn");
  const cancelBtn = document.getElementById("tgQrCancelBtn");

  if (qrState === "pending") {
    if (img && data.qr_image) img.src = data.qr_image;
    stage?.classList.remove("hidden");
    box2fa?.classList.add("hidden");
    startBtn?.classList.add("hidden");
    refreshBtn?.classList.remove("hidden");
    cancelBtn?.classList.remove("hidden");
    updateQrCountdownText();
    setQrFeedback("");
  } else if (qrState === "password_required") {
    stage?.classList.add("hidden");
    box2fa?.classList.remove("hidden");
    startBtn?.classList.add("hidden");
    refreshBtn?.classList.add("hidden");
    cancelBtn?.classList.remove("hidden");
    if (hint2fa) {
      hint2fa.textContent = data.password_hint
        ? `手机已确认扫码，请输入两步验证密码（提示：${data.password_hint}）。`
        : "手机已确认扫码，请输入当前 Telegram 账号的两步验证云密码。";
    }
    setQrFeedback("");
    const input = document.getElementById("tgQr2faInput");
    if (input && document.activeElement !== input) {
      window.setTimeout(() => input.focus(), 40);
    }
  } else if (qrState === "authorized") {
    stopTelegramQrTimers();
    stage?.classList.add("hidden");
    box2fa?.classList.add("hidden");
    startBtn?.classList.remove("hidden");
    refreshBtn?.classList.add("hidden");
    cancelBtn?.classList.add("hidden");
    const who = data.account?.username ? `@${data.account.username}` : data.account?.display_name || "Telegram 账号";
    setQrFeedback(`登录成功：${who} 已自动连接上线！`, { isError: false });
  } else if (qrState === "expired" || qrState === "error") {
    stopTelegramQrTimers();
    stage?.classList.add("hidden");
    box2fa?.classList.add("hidden");
    startBtn?.classList.remove("hidden");
    refreshBtn?.classList.toggle("hidden", qrState !== "expired");
    cancelBtn?.classList.add("hidden");
    const errText = data.error || (qrState === "expired" ? "二维码已过期，请重新生成" : "扫码登录失败");
    const maybeProxy = /代理|连接|timeout|timed out|refused|reset/i.test(errText);
    setQrFeedback(errText, { isError: true, showProxyBtn: maybeProxy });
  } else {
    stopTelegramQrTimers();
    stage?.classList.add("hidden");
    box2fa?.classList.add("hidden");
    startBtn?.classList.remove("hidden");
    refreshBtn?.classList.add("hidden");
    cancelBtn?.classList.add("hidden");
    setQrFeedback("");
  }
}

async function pollTelegramQrStatus() {
  try {
    const data = await getJson("/api/telegram/qr/status");
    renderTelegramQrView(data);
    if (data.state === "authorized") {
      await Promise.all([refreshStatus(), refreshSettings()]);
      showToast("Telegram 扫码登录成功，已自动上线", "success");
    }
  } catch (error) {
    stopTelegramQrTimers();
    setQrFeedback(`轮询扫码状态失败：${error.message}`, { isError: true });
  }
}

async function startTelegramQrLogin(force = false) {
  const startBtn = document.getElementById("tgQrStartBtn");
  const refreshBtn = document.getElementById("tgQrRefreshBtn");
  const activeBtn = force && refreshBtn && !refreshBtn.classList.contains("hidden") ? refreshBtn : startBtn;
  const origLabel = activeBtn?.textContent || "";
  if (activeBtn) {
    activeBtn.disabled = true;
    activeBtn.textContent = "连接中...";
  }
  setQrFeedback("");
  try {
    // 若用户刚在表单里填了 API ID / API Hash 但未先点保存，自动先保存凭据再拉取二维码。
    const formPayload = collectTelegramAccountPayload();
    const curTg = state.settings?.telegram || {};
    const hasUnsavedCreds =
      Boolean(formPayload.api_hash) ||
      Boolean(formPayload.clear_bot_token) ||
      (formPayload.api_id && formPayload.api_id !== curTg.api_id) ||
      (formPayload.session_name && formPayload.session_name !== curTg.session_name) ||
      !curTg.enabled;
    if (hasUnsavedCreds && (formPayload.api_id || curTg.api_id) && (formPayload.api_hash || curTg.has_api_hash)) {
      formPayload.enabled = true;
      const saved = await putJson("/api/settings", { telegram: formPayload, reconnect_telegram: false });
      state.settings = saved.settings;
      fillTelegramAccountSettings(saved.settings);
      clearViewDirty("settings");
    }

    const result = await postJson("/api/telegram/qr/start", { force: Boolean(force) });
    renderTelegramQrView(result);
    if (result.state === "authorized") {
      await Promise.all([refreshStatus(), refreshSettings()]);
      showToast("检测到已有登录会话，已直接连接上线", "success");
      return;
    }
    if (result.state === "pending") {
      stopTelegramQrTimers();
      tgQrPollTimer = window.setInterval(() => void pollTelegramQrStatus(), 1500);
      tgQrCountdownTimer = window.setInterval(updateQrCountdownText, 1000);
    }
  } catch (error) {
    const maybeProxy = /代理|连接|timeout|timed out|refused|reset|python-socks/i.test(error.message || "");
    setQrFeedback(error.message || "生成二维码失败", { isError: true, showProxyBtn: maybeProxy });
    showToast(`生成二维码失败：${error.message}`, "error");
  } finally {
    if (activeBtn) {
      activeBtn.disabled = false;
      activeBtn.textContent = origLabel;
    }
  }
}

async function submitTelegram2faPassword() {
  const input = document.getElementById("tgQr2faInput");
  const btn = document.getElementById("tgQr2faSubmitBtn");
  const password = String(input?.value || "");
  if (!password) {
    setQrFeedback("请输入两步验证密码", { isError: true });
    input?.focus();
    return;
  }
  const origText = btn?.textContent || "验证并登录";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "验证中...";
  }
  try {
    const result = await postJson("/api/telegram/qr/password", { password });
    if (input) {
      input.value = "";
      resetSecretInput(input);
    }
    if (result.settings) state.settings = result.settings;
    renderTelegramQrView(result);
    await Promise.all([refreshStatus(), refreshSettings()]);
    showToast("两步验证通过，Telegram 已连接上线", "success");
  } catch (error) {
    setQrFeedback(error.message || "两步验证失败", { isError: true });
    if (input) {
      input.select();
      input.focus();
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }
}

async function cancelTelegramQrLogin() {
  stopTelegramQrTimers();
  try {
    const result = await postJson("/api/telegram/qr/cancel", {});
    renderTelegramQrView(result);
  } catch {
    renderTelegramQrView({ state: "idle" });
  }
}

async function reconnectTelegramAccount() {
  const btn = document.getElementById("tgReconnectBtn");
  const orig = btn?.textContent || "重新连接";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "重连中...";
  }
  try {
    const result = await postJson("/api/telegram/reconnect", {});
    if (result.settings) state.settings = result.settings;
    if (state.status && result.telegram) state.status.telegram = result.telegram;
    await refreshStatus();
    if (result.telegram?.connected) {
      showToast("Telegram 已重新连接上线", "success");
    } else {
      showToast(result.telegram?.last_error || "Telegram 未连接", "error");
    }
  } catch (error) {
    showToast(`重新连接失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
}

async function logoutTelegramAccount() {
  if (!window.confirm("确定要退出当前 Telegram 账号吗？退出后会清理本地会话，需重新扫码登录。")) {
    return;
  }
  const btn = document.getElementById("tgLogoutBtn");
  const orig = btn?.textContent || "退出登录";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "退出中...";
  }
  try {
    stopTelegramQrTimers();
    const result = await postJson("/api/telegram/logout", {});
    if (result.settings) state.settings = result.settings;
    if (state.status && result.telegram) state.status.telegram = result.telegram;
    renderTelegramQrView({ state: "idle" });
    await Promise.all([refreshStatus(), refreshSettings()]);
    showToast("已退出当前 Telegram 账号，可重新扫码登录", "success");
  } catch (error) {
    showToast(`退出登录失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
}

window.onTelegramAccountModalClosed = () => {
  const wasActive = tgQrState.state === "pending" || tgQrState.state === "password_required";
  stopTelegramQrTimers();
  if (wasActive) {
    void postJson("/api/telegram/qr/cancel", {}).catch(() => {});
    renderTelegramQrView({ state: "idle" });
  }
};

function fillProxySettings(settingsData) {
  const form = document.getElementById("proxySettingsForm");
  const proxy = settingsData?.proxy || {};
  if (!form) return;
  if (form.elements.enabled) form.elements.enabled.checked = Boolean(proxy.enabled);
  if (form.elements.scheme) form.elements.scheme.value = proxy.scheme || "socks5";
  if (form.elements.host) form.elements.host.value = proxy.host || "";
  if (form.elements.port) form.elements.port.value = String(proxy.port || 7890);
  if (form.elements.username) form.elements.username.value = proxy.username || "";
  if (form.elements.password) {
    form.elements.password.value = "";
    form.elements.password.placeholder = proxy.has_password ? "已保存密码（留空保持不变）" : "无认证留空";
    resetSecretInput(form.elements.password);
  }
  if (form.elements.rdns) form.elements.rdns.checked = proxy.rdns !== false;
  if (form.elements.apply_to_telegram) form.elements.apply_to_telegram.checked = proxy.apply_to_telegram !== false;
  if (form.elements.apply_to_http) form.elements.apply_to_http.checked = Boolean(proxy.apply_to_http);
  if (form.elements.no_proxy) {
    form.elements.no_proxy.value = Array.isArray(proxy.no_proxy) ? proxy.no_proxy.join("\n") : "";
  }
  const pwdState = document.getElementById("proxyPasswordState");
  if (pwdState) pwdState.textContent = proxy.has_password ? "· 已配置" : "";
  const clearWrap = document.getElementById("proxyClearPasswordWrap");
  const clearCheck = document.getElementById("proxyClearPassword");
  if (clearWrap) clearWrap.classList.toggle("hidden", !proxy.has_password);
  if (clearCheck) clearCheck.checked = false;
  const quickInput = document.getElementById("proxyQuickUrl");
  if (quickInput) quickInput.value = "";
  const testResult = document.getElementById("proxyTestResult");
  if (testResult) {
    testResult.textContent = "可先测试能否经代理连通 Telegram，再点击保存生效。";
    testResult.className = "hint";
  }
}

function parseProxyQuickUrl() {
  const input = document.getElementById("proxyQuickUrl");
  const form = document.getElementById("proxySettingsForm");
  const raw = String(input?.value || "").trim();
  if (!raw || !form) {
    showToast("请先粘贴代理地址，例如 socks5://127.0.0.1:7890", "error");
    return;
  }
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    showToast("代理地址格式无效，请包含协议头（如 socks5:// 或 http://）", "error");
    return;
  }
  const rawScheme = parsed.protocol.replace(":", "").toLowerCase();
  if (!["socks5", "socks5h", "http", "https"].includes(rawScheme)) {
    showToast(`不支持的代理协议：${rawScheme}（仅支持 socks5 / http / https）`, "error");
    return;
  }
  const port = Number(parsed.port);
  if (!parsed.hostname || !Number.isInteger(port) || port < 1 || port > 65535) {
    showToast("代理地址必须包含有效主机和端口（1~65535）", "error");
    return;
  }
  form.elements.enabled.checked = true;
  form.elements.scheme.value = rawScheme === "socks5h" ? "socks5" : rawScheme;
  form.elements.host.value = parsed.hostname.replace(/^\[|\]$/g, "");
  form.elements.port.value = String(port);
  form.elements.username.value = decodeURIComponent(parsed.username || "");
  if (parsed.password) {
    form.elements.password.value = decodeURIComponent(parsed.password);
    const clearCheck = document.getElementById("proxyClearPassword");
    if (clearCheck) clearCheck.checked = false;
  }
  if (rawScheme === "socks5h" && form.elements.rdns) {
    form.elements.rdns.checked = true;
  }
  markViewDirty("settings");
  showToast(`已解析 ${form.elements.scheme.value.toUpperCase()} 代理 ${form.elements.host.value}:${port}，点击保存生效`, "success");
}

function collectProxyPayload() {
  const form = document.getElementById("proxySettingsForm");
  if (!form) return {};
  const payload = {
    enabled: Boolean(form.elements.enabled?.checked),
    scheme: String(form.elements.scheme?.value || "socks5"),
    host: String(form.elements.host?.value || "").trim(),
    port: Number(form.elements.port?.value || 7890),
    username: String(form.elements.username?.value || "").trim(),
    rdns: Boolean(form.elements.rdns?.checked),
    apply_to_telegram: Boolean(form.elements.apply_to_telegram?.checked),
    apply_to_http: Boolean(form.elements.apply_to_http?.checked),
    no_proxy: splitLines(form.elements.no_proxy?.value || ""),
  };
  const clearPassword = Boolean(document.getElementById("proxyClearPassword")?.checked);
  const password = String(form.elements.password?.value || "");
  if (clearPassword) {
    payload.clear_password = true;
  } else if (password) {
    payload.password = password;
  }
  return payload;
}

async function saveProxySettings() {
  const payload = collectProxyPayload();
  const result = await putJson("/api/settings", { proxy: payload, reconnect_telegram: true });
  state.settings = result.settings;
  if (state.status && result.telegram) {
    state.status.telegram = result.telegram;
  }
  fillProxySettings(result.settings);
  await refreshStatus();
  let toastMessage = payload.enabled ? "网络代理配置已保存" : "已关闭网络代理，恢复直连";
  if (result.reconnected) {
    toastMessage += result.telegram?.connected ? "，Telegram 已热重连上线" : "，已触发 Telegram 重连";
  }
  return { ...result, toastMessage };
}

async function testProxyConnection() {
  const btn = document.getElementById("testProxyBtn");
  const resultEl = document.getElementById("proxyTestResult");
  const orig = btn?.textContent || "测试代理连通性";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "测试中...";
  }
  if (resultEl) {
    resultEl.textContent = "正在通过代理探测 Telegram 接口连通性…";
    resultEl.className = "hint";
  }
  try {
    const payload = collectProxyPayload();
    const res = await postJson("/api/proxy/test", { proxy: payload });
    if (resultEl) {
      resultEl.textContent = res.detail || (res.ok ? "代理可用" : "代理不可用");
      resultEl.className = `hint ${res.ok ? "proxy-test-ok" : "proxy-test-err"}`;
    }
    showToast(res.ok ? "代理连通性测试通过" : `代理测试失败：${res.detail || "无法连接"}`, res.ok ? "success" : "error");
  } catch (error) {
    if (resultEl) {
      resultEl.textContent = `测试失败：${error.message}`;
      resultEl.className = "hint proxy-test-err";
    }
    showToast(`测试失败：${error.message}`, "error");
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
}

async function loadGroups() {
  const stateLabel = document.getElementById("groupLoadState");
  document.getElementById("groupList").classList.remove("collapsed");
  stateLabel.textContent = "正在加载 Telegram 群组...";
  try {
    const data = await getJson("/api/groups");
    state.groups = data.groups || [];
    rememberGroupNames(state.groups);
    renderGroupList();
    stateLabel.textContent = `已加载 ${state.groups.length} 个群组`;
  } catch (error) {
    stateLabel.textContent = `加载失败：${error.message}`;
    renderGroupsFromConfig(state.settings?.telegram?.monitored_groups || []);
  }
}

function renderGroupsFromConfig(groups) {
  const list = document.getElementById("groupList");
  list.innerHTML = "";
  if (!groups.length) {
    list.innerHTML = '<div class="empty-state">当前没有监听群组。点击“加载群组”后可以从账号可见群组中勾选。</div>';
  } else {
    groups.forEach((id) => {
      const cached = groupMetaForId(id);
      list.appendChild(groupOption({ id, title: cached.title || id, username: cached.username || "", kind: cached.kind || "configured", selected: true }));
    });
  }
  updateGroupCount();
}

function renderGroupList() {
  const list = document.getElementById("groupList");
  list.innerHTML = "";
  if (!state.groups.length) {
    list.innerHTML = '<div class="empty-state">没有加载到可选群组，请确认 Telegram 登录态可用。</div>';
    updateGroupCount();
    return;
  }
  state.groups.forEach((group) => list.appendChild(groupOption(group)));
  applyGroupSearchFilter();
  updateGroupCount();
}

function applyGroupSearchFilter() {
  const query = (state.groupSearchQuery || "").trim().toLowerCase();
  document.querySelectorAll("#groupList .group-option").forEach((card) => {
    if (!query) {
      card.classList.remove("hidden");
      return;
    }
    const text = (card.textContent || "").toLowerCase();
    card.classList.toggle("hidden", !text.includes(query));
  });
}

function groupOption(group) {
  const label = document.createElement("label");
  label.className = "group-option";
  const username = group.username ? `@${group.username}` : "无 username";
  label.innerHTML = `
    <input type="checkbox" value="${escapeHtml(group.id)}" ${group.selected ? "checked" : ""}>
    <span class="group-main">
      <strong>${escapeHtml(group.title || group.id)}</strong>
      <small>${escapeHtml(group.id)} · ${escapeHtml(username)}</small>
    </span>
    <span class="group-kind">${escapeHtml(group.kind || "group")}</span>
  `;
  label.querySelector("input").addEventListener("change", updateGroupCount);
  return label;
}

function selectedGroups() {
  return Array.from(document.querySelectorAll('#groupList input[type="checkbox"]:checked')).map((input) => input.value);
}

function updateGroupCount() {
  const groups = selectedGroups();
  setGroupCount(groups.length);
  renderSelectedGroupNames(groups);
}

function setGroupCount(count) {
  document.getElementById("groupCount").textContent = `已选择 ${count} 个群组`;
}

function renderSelectedGroupNames(groupIds = selectedGroups()) {
  const host = ensureSelectedGroupNamesHost();
  if (!host) return;
  host.innerHTML = "";
  if (!groupIds.length) {
    host.innerHTML = '<span class="hint">当前没有已选择的监听群组。</span>';
    window.uiStudio?.onSettingsUpdated?.(groupIds);
    return;
  }
  groupIds.forEach((id) => {
    const meta = groupMetaForId(id);
    const chip = document.createElement("span");
    chip.className = "selected-group-chip";
    chip.innerHTML = `<span>${escapeHtml(meta.title || id)}</span><small>${escapeHtml(id)}</small>`;
    host.appendChild(chip);
  });
  window.uiStudio?.onSettingsUpdated?.(groupIds);
}

function ensureSelectedGroupNamesHost() {
  let host = document.getElementById("selectedGroupNames");
  if (host) return host;
  const summary = document.querySelector("#settings .group-summary");
  if (!summary) return null;
  host = document.createElement("div");
  host.id = "selectedGroupNames";
  host.className = "selected-group-names";
  summary.insertAdjacentElement("afterend", host);
  return host;
}

function groupMetaForId(id) {
  const normalized = String(id || "").trim();
  const group = state.groups.find((item) => {
    const username = String(item.username || "").trim();
    return item.id === normalized || username === normalized || (username && `@${username}` === normalized);
  });
  if (group) return group;
  const configMeta = state.settings?.telegram?.monitored_group_meta?.[normalized];
  if (configMeta) return configMeta;
  return state.groupNameCache[normalized] || {};
}

function rememberGroupNames(groups) {
  let changed = false;
  groups.forEach((group) => {
    const id = String(group?.id || "").trim();
    if (!id) return;
    state.groupNameCache[id] = {
      title: String(group.title || id),
      username: String(group.username || ""),
      kind: String(group.kind || "group"),
    };
    changed = true;
  });
  if (changed) saveGroupNameCache();
}

function rememberGroupNamesFromConfig(groupMeta) {
  if (!groupMeta || typeof groupMeta !== "object") return;
  const groups = Object.entries(groupMeta).map(([id, meta]) => ({
    id,
    title: meta?.title || id,
    username: meta?.username || "",
    kind: meta?.kind || "group",
  }));
  rememberGroupNames(groups);
}

function selectedGroupMeta(groupIds) {
  return Object.fromEntries(
    groupIds.map((id) => {
      const meta = groupMetaForId(id);
      return [
        id,
        {
          title: String(meta.title || id),
          username: String(meta.username || ""),
          kind: String(meta.kind || "group"),
        },
      ];
    }),
  );
}

function loadGroupNameCache() {
  try {
    const data = JSON.parse(localStorage.getItem(GROUP_NAME_CACHE_KEY) || "{}");
    return data && typeof data === "object" && !Array.isArray(data) ? data : {};
  } catch {
    return {};
  }
}

function saveGroupNameCache() {
  try {
    localStorage.setItem(GROUP_NAME_CACHE_KEY, JSON.stringify(state.groupNameCache));
  } catch {
    // This cache only improves display labels; settings still work without it.
  }
}

async function saveGroups() {
  const groups = selectedGroups();
  const result = await putJson("/api/settings", { telegram: { monitored_groups: groups, monitored_group_meta: selectedGroupMeta(groups) } });
  state.settings = result.settings;
  rememberGroupNamesFromConfig(result.settings?.telegram?.monitored_group_meta || {});
  if (state.status?.telegram) {
    state.status.telegram.monitored_groups = groups;
  }
  setGroupCount(groups.length);
  renderSelectedGroupNames(groups);
  document.getElementById("groupList").classList.add("collapsed");
  document.getElementById("groupLoadState").textContent = "已保存并实时生效；再次点击“加载群组”可重新展开";
  await refreshStatus();
  return result;
}

function chartToken(name, fallback) {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return value || fallback;
}

function formatChartTime(ts) {
  if (!ts) return "--:--:--";
  const d = new Date(ts);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}:${String(d.getSeconds()).padStart(2, "0")}`;
}

function drawLineChart(canvas, series, maxValue, options = {}) {
  if (!canvas) return;
  const compact = Boolean(options.compact);
  const hoverIndex = Number.isInteger(options.hoverIndex) ? options.hoverIndex : -1;
  const ratio = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const width = rect.width || canvas.clientWidth || Number(canvas.getAttribute("width")) || 300;
  const height = rect.height || canvas.clientHeight || Number(canvas.getAttribute("height")) || 180;
  if (width <= 0 || height <= 0) return;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.clearRect(0, 0, width, height);

  const gridColor = chartToken("--chart-grid", "rgba(226, 238, 252, 0.07)");
  const axisColor = chartToken("--chart-axis", "#64768c");
  const ringColor = chartToken("--chart-ring", "#11161f");
  const rootFs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
  const axisFontPx = Math.max(11, Math.round(rootFs * 0.78));
  const axisFont = `500 ${axisFontPx}px ${chartToken("--font-mono", "ui-monospace, monospace")}`;
  const safeMax = Math.max(Number(maxValue) || 1, 1e-6);
  const padTop = compact ? 6 : 16;
  const padBottom = compact ? 4 : 12;
  const padRight = compact ? 2 : 12;

  let padLeft = compact ? 2 : 52;
  const steps = 3;
  const axisLabels = [];
  if (!compact && options.formatAxis) {
    ctx.save();
    ctx.font = axisFont;
    let maxLabelW = 0;
    for (let i = 0; i <= steps; i += 1) {
      const text = options.formatAxis(safeMax * (1 - i / steps));
      axisLabels.push(text);
      maxLabelW = Math.max(maxLabelW, ctx.measureText(text).width);
    }
    ctx.restore();
    padLeft = Math.max(46, Math.ceil(maxLabelW) + 16);
  }

  const plotHeight = Math.max(height - padTop - padBottom, 12);
  const plotWidth = Math.max(width - padLeft - padRight, 12);
  const baselineY = height - padBottom;

  if (!compact) {
    ctx.save();
    ctx.strokeStyle = gridColor;
    ctx.fillStyle = axisColor;
    ctx.font = axisFont;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    for (let i = 0; i <= steps; i += 1) {
      const y = Math.round(padTop + (plotHeight / steps) * i) + 0.5;
      ctx.beginPath();
      ctx.moveTo(padLeft, y);
      ctx.lineTo(width - padRight, y);
      ctx.stroke();
      if (axisLabels[i] !== undefined) {
        ctx.fillText(axisLabels[i], padLeft - 10, y);
      }
    }
    ctx.restore();
  }

  let sampleCount = 0;
  const allPoints = [];

  series.forEach((line) => {
    const raw = line.values.length > 1 ? line.values : [line.values[0] || 0, line.values[0] || 0];
    sampleCount = Math.max(sampleCount, raw.length);
    const step = plotWidth / Math.max(raw.length - 1, 1);
    const points = raw.map((value, index) => {
      const clamped = Math.max(0, Math.min(Number(value) || 0, safeMax));
      return {
        x: padLeft + index * step,
        y: baselineY - (clamped / safeMax) * plotHeight,
        rawValue: Number(value) || 0,
      };
    });
    allPoints.push({ line, points });

    const tracePath = () => {
      ctx.beginPath();
      ctx.moveTo(points[0].x, points[0].y);
      if (points.length === 2) {
        ctx.lineTo(points[1].x, points[1].y);
      } else {
        for (let i = 0; i < points.length - 1; i += 1) {
          const current = points[i];
          const next = points[i + 1];
          const midX = (current.x + next.x) / 2;
          const midY = (current.y + next.y) / 2;
          if (i === 0) ctx.lineTo(midX, midY);
          else ctx.quadraticCurveTo(current.x, current.y, midX, midY);
        }
        const last = points[points.length - 1];
        const prev = points[points.length - 2];
        ctx.quadraticCurveTo(prev.x, prev.y, last.x, last.y);
      }
    };

    tracePath();
    ctx.lineTo(points[points.length - 1].x, baselineY);
    ctx.lineTo(points[0].x, baselineY);
    ctx.closePath();
    const gradient = ctx.createLinearGradient(0, padTop, 0, baselineY);
    gradient.addColorStop(0, line.fillTop || line.fill || "rgba(20, 212, 162, 0.22)");
    gradient.addColorStop(1, line.fillBottom || "rgba(20, 212, 162, 0)");
    ctx.fillStyle = gradient;
    ctx.fill();

    tracePath();
    ctx.strokeStyle = line.color;
    ctx.lineWidth = compact ? 1.9 : 2.25;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.stroke();

    if (!compact && points.length) {
      const tail = points[points.length - 1];
      ctx.beginPath();
      ctx.arc(tail.x, tail.y, 3.8, 0, Math.PI * 2);
      ctx.fillStyle = ringColor;
      ctx.fill();
      ctx.lineWidth = 2.1;
      ctx.strokeStyle = line.color;
      ctx.stroke();
    }
  });

  if (!compact && hoverIndex >= 0 && hoverIndex < sampleCount && allPoints.length) {
    const x = allPoints[0].points[Math.min(hoverIndex, allPoints[0].points.length - 1)].x;
    ctx.save();
    ctx.strokeStyle = chartToken("--accent-border", "rgba(20, 212, 162, 0.4)");
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(Math.round(x) + 0.5, padTop);
    ctx.lineTo(Math.round(x) + 0.5, baselineY);
    ctx.stroke();
    ctx.restore();

    allPoints.forEach(({ line, points }) => {
      const pt = points[Math.min(hoverIndex, points.length - 1)];
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 4.8, 0, Math.PI * 2);
      ctx.fillStyle = ringColor;
      ctx.fill();
      ctx.lineWidth = 2.4;
      ctx.strokeStyle = line.color;
      ctx.stroke();
    });
  }

  if (!compact && options.tooltipId) {
    canvas._chartMeta = { series, maxValue, options, padLeft, plotWidth, sampleCount, width, height };
    bindChartHover(canvas);
  }
}

function bindChartHover(canvas) {
  if (canvas._hoverBound) return;
  canvas._hoverBound = true;
  canvas.addEventListener("mousemove", (event) => {
    const meta = canvas._chartMeta;
    if (!meta || meta.sampleCount < 2) return;
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const ratio = Math.max(0, Math.min(1, (x - meta.padLeft) / Math.max(meta.plotWidth, 1)));
    const idx = Math.round(ratio * (meta.sampleCount - 1));
    drawLineChart(canvas, meta.series, meta.maxValue, { ...meta.options, hoverIndex: idx });

    const tip = document.getElementById(meta.options.tooltipId);
    if (!tip) return;
    const tsList = meta.options.timestamps || [];
    const ts = tsList[Math.min(idx, tsList.length - 1)];
    tip.innerHTML = `
      <div class="chart-tooltip-time">${formatChartTime(ts)}</div>
      ${meta.series.map((s) => {
        const val = s.values[Math.min(idx, s.values.length - 1)] || 0;
        return `<div class="chart-tooltip-row"><span style="color:${s.color}">● ${escapeHtml(s.label || "")}</span><strong>${escapeHtml(s.format ? s.format(val) : String(val))}</strong></div>`;
      }).join("")}
    `;
    tip.classList.remove("hidden");
    const tipWidth = tip.offsetWidth || 160;
    const desiredLeft = x + 14 + tipWidth > rect.width ? Math.max(8, x - tipWidth - 14) : x + 14;
    tip.style.left = `${Math.round(desiredLeft)}px`;
  });
  canvas.addEventListener("mouseleave", () => {
    const meta = canvas._chartMeta;
    if (!meta) return;
    const tip = document.getElementById(meta.options.tooltipId);
    if (tip) tip.classList.add("hidden");
    drawLineChart(canvas, meta.series, meta.maxValue, { ...meta.options, hoverIndex: -1 });
  });
}

let redirectingToLogin = false;

async function getJson(url) {
  const response = await fetch(url);
  if (response.status === 401) {
    redirectToLogin();
    return new Promise(() => {});
  }
  if (!response.ok) {
    const text = await response.text();
    try {
      const data = JSON.parse(text);
      throw new Error(data.error || `${url} failed: ${response.status}`);
    } catch (error) {
      if (error instanceof SyntaxError) {
        throw new Error(text || `${url} failed: ${response.status}`);
      }
      throw error;
    }
  }
  return response.json();
}

async function putJson(url, payload) {
  const response = await fetch(url, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (response.status === 401) {
    redirectToLogin();
    return new Promise(() => {});
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `${url} failed: ${response.status}`);
  return data;
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
  });
  if (response.status === 401) {
    redirectToLogin();
    return new Promise(() => {});
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `${url} failed: ${response.status}`);
  return data;
}

function redirectToLogin() {
  if (redirectingToLogin) return;
  redirectingToLogin = true;
  window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname + window.location.search + window.location.hash)}`);
}

function formatBytes(value) {
  if (!value) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

function formatNumber(value) {
  return Number(value || 0).toLocaleString("zh-CN");
}

function compactNumber(value) {
  const number = Number(value || 0);
  if (number >= 1_000_000_000) return `${(number / 1_000_000_000).toFixed(2)}B`;
  if (number >= 1_000_000) return `${(number / 1_000_000).toFixed(2)}M`;
  if (number >= 10_000) return `${(number / 1_000).toFixed(2)}K`;
  return formatNumber(number);
}

function formatUsageRate(value) {
  const number = Number(value || 0);
  if (number >= 1000) return Math.round(number).toLocaleString("zh-CN");
  return number.toFixed(2);
}

function formatMs(value) {
  const ms = Number(value || 0);
  if (!ms) return "0 ms";
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  return `${Math.round(ms)} ms`;
}

function formatRate(value) {
  return `${Number(value || 0).toFixed(1)}%`;
}

function formatDuration(seconds) {
  const days = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (days) return `${days} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分钟`;
  return `${m} 分钟`;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function escapeAttr(value) {
  return escapeHtml(value);
}

let statusPollTimer = null;
let statusPollInFlight = false;

function scheduleStatusLoop() {
  if (statusPollTimer) window.clearTimeout(statusPollTimer);
  statusPollTimer = window.setTimeout(async () => {
    if (!statusPollInFlight && !document.hidden) {
      statusPollInFlight = true;
      try {
        await refreshStatus();
      } catch (_error) {
        // 服务重启或短暂断网时静默等待下一次轮询恢复
      } finally {
        statusPollInFlight = false;
      }
    }
    scheduleStatusLoop();
  }, 5000);
}

/* ---------- Workspace Enhancements: Rail, Density, Command Palette, Dirty Bar, Filters ---------- */

function setMobileNavOpen(open) {
  const isOpen = Boolean(open);
  document.body.classList.toggle("mobile-nav-open", isOpen);
  document.getElementById("mobileNavToggle")?.setAttribute("aria-expanded", String(isOpen));
}

function closeMobileNav() {
  setMobileNavOpen(false);
}

function applyDensity(density, persist = false) {
  const normalized = ["compact", "comfortable", "spacious"].includes(density) ? density : "comfortable";
  document.documentElement.dataset.density = normalized;
  if (persist) {
    try {
      localStorage.setItem(DENSITY_STORAGE_KEY, normalized);
    } catch (_e) {}
    window.uiStudio?.onDensityChanged?.(normalized);
  }
  document.querySelectorAll("[data-density-option]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.densityOption === normalized);
  });
  window.requestAnimationFrame(() => {
    if (state.lastUsageData) renderUsage(state.lastUsageData);
  });
}

function toggleSidebarRail() {
  const collapsed = document.documentElement.dataset.sidebar === "collapsed";
  if (collapsed) {
    delete document.documentElement.dataset.sidebar;
  } else {
    document.documentElement.dataset.sidebar = "collapsed";
  }
  try {
    localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "expanded" : "collapsed");
  } catch (_e) {}
  window.uiStudio?.onSidebarToggled?.(!collapsed);
  window.setTimeout(() => {
    if (state.lastUsageData) renderUsage(state.lastUsageData);
  }, 240);
}

function markViewDirty(viewId) {
  if (!viewId) return;
  const view = document.getElementById(viewId);
  if (!view) return;
  if (!view.dataset.saveBtn && viewId !== "moduleRedPacket") return;
  state.dirtyViews.add(viewId);
  syncDirtySaveBar();
}

function clearViewDirty(viewId) {
  if (!viewId) return;
  state.dirtyViews.delete(viewId);
  syncDirtySaveBar();
}

function syncDirtySaveBar() {
  const bar = document.getElementById("dirtySaveBar");
  if (!bar) return;
  const activeId = state.currentView || document.querySelector(".view.active")?.id;
  bar.classList.toggle("hidden", !activeId || !state.dirtyViews.has(activeId));
}

let cmdSelectedIndex = 0;
let cmdFilteredItems = [];

function buildCommandItems() {
  const items = [];
  Object.entries(titles).forEach(([viewId, [name, subtitle]]) => {
    const modEntry = Object.entries(moduleViewMap).find(([, vId]) => vId === viewId);
    const mod = modEntry ? findModule(modEntry[0]) : null;
    items.push({
      group: mod ? "功能模块" : "导航页面",
      title: name,
      subtitle,
      icon: viewIconMap[viewId] || "dashboard",
      tag: mod ? (mod.enabled ? "已启用" : "未启用") : "页面",
      keywords: `${name} ${subtitle} ${viewId} ${mod?.id || ""} ${mod?.description || ""}`.toLowerCase(),
      run: () => showView(viewId),
    });
  });

  state.modules.forEach((mod) => {
    items.push({
      group: "快捷开关",
      title: `${mod.enabled ? "停用" : "启用"}「${mod.name}」`,
      subtitle: mod.enabled ? "立即关闭该模块" : "立即开启该模块",
      icon: moduleIconKey(mod.id),
      tag: mod.enabled ? "关闭" : "开启",
      keywords: `toggle 开关 启用 停用 禁用 ${mod.name} ${mod.id}`.toLowerCase(),
      run: async () => {
        try {
          await toggleModuleEnabled(mod.id, !mod.enabled);
          showToast(`${mod.name} 已${mod.enabled ? "停用" : "启用"}`, "success");
        } catch (error) {
          showToast(`切换失败：${error.message}`, "error");
        }
      },
    });
  });

  items.push(
    {
      group: "界面与控制",
      title: "打开外观与背景设置",
      subtitle: "自定义壁纸、毛玻璃透明度、动态背景与交互",
      icon: "palette",
      tag: "外观",
      keywords: "appearance wallpaper skin glass blur bg 外观 皮肤 壁纸 背景 动态 玻璃".toLowerCase(),
      run: () => window.uiStudio?.openAppearanceModal?.(),
    },
    {
      group: "界面与控制",
      title: "打开异常通知中心",
      subtitle: "查看功能模块故障、配置告警与运行期报错并一键直达",
      icon: "bell",
      tag: "通知",
      keywords: "notifications alerts errors warnings 通知 异常 报错 故障 告警".toLowerCase(),
      run: () => openNotifyPanel(),
    },
    {
      group: "界面与控制",
      title: "查看版本更新日志",
      subtitle: "查看 Telebot 各版本的功能更新、问题修复与架构演进",
      icon: "changelog",
      tag: "版本",
      keywords: "changelog version release history update check image 更新日志 版本 历史 变更 镜像 检查更新".toLowerCase(),
      run: () => openChangelogDialog(),
    },
    {
      group: "界面与控制",
      title: currentTheme() === "dark" ? "切换为瓷白浅色主题" : "切换为暗夜深色主题",
      subtitle: "立即切换全局深浅配色",
      icon: currentTheme() === "dark" ? "sun" : "moon",
      tag: "主题",
      keywords: "theme dark light 主题 深色 浅色 暗黑".toLowerCase(),
      run: () => applyTheme(currentTheme() === "dark" ? "light" : "dark", true),
    },
    {
      group: "界面与控制",
      title: "收起 / 展开左侧导航栏",
      subtitle: "切换宽导航与图标轨模式",
      icon: "sidebarToggle",
      tag: "布局",
      keywords: "sidebar rail 侧边栏 折叠 图标".toLowerCase(),
      run: () => toggleSidebarRail(),
    },
    {
      group: "界面与控制",
      title: "刷新全部运行数据",
      subtitle: "重新拉取状态、模块、AI 用量与日志",
      icon: "trend",
      tag: "刷新",
      keywords: "refresh reload 刷新 重载 同步".toLowerCase(),
      run: () => {
        void refreshAll()
          .then(() => showToast("全部数据已刷新", "success"))
          .catch((error) => showToast(`刷新失败：${error.message}`, "error"));
      },
    },
    {
      group: "界面与控制",
      title: "密度：紧凑 / 标准 / 舒适",
      subtitle: "循环切换界面排版密度",
      icon: "settings",
      tag: "密度",
      keywords: "density compact comfortable spacious 密度 缩放 4k".toLowerCase(),
      run: () => {
        const order = ["compact", "comfortable", "spacious"];
        const curr = document.documentElement.dataset.density || "comfortable";
        const next = order[(order.indexOf(curr) + 1) % order.length];
        applyDensity(next, true);
        showToast(`界面密度已切换为：${next === "compact" ? "紧凑" : next === "spacious" ? "舒适" : "标准"}`, "success");
      },
    },
    {
      group: "系统配置",
      title: "Telegram 扫码登录与账号配置",
      subtitle: "填写 API ID / Hash、扫描二维码登录或退出切换账号",
      icon: "telegram",
      tag: "登录",
      keywords: "telegram qr login 扫码 二维码 登录 账号 2fa session".toLowerCase(),
      run: () => openTelegramLoginModal(),
    },
    {
      group: "系统配置",
      title: "网络代理配置（SOCKS5 / HTTP）",
      subtitle: "配置 Telegram 与外部 HTTP 请求代理及连通性测试",
      icon: "proxy",
      tag: "代理",
      keywords: "proxy socks5 http https 代理 透明代理 no_proxy 测试".toLowerCase(),
      run: () => openProxyConfigModal(),
    },
  );
  return items;
}

function renderCommandResults(query = "") {
  const host = document.getElementById("cmdResults");
  if (!host) return;
  const q = query.trim().toLowerCase();
  const all = buildCommandItems();
  cmdFilteredItems = q ? all.filter((item) => item.keywords.includes(q)) : all.slice(0, 26);
  cmdSelectedIndex = Math.min(cmdSelectedIndex, Math.max(cmdFilteredItems.length - 1, 0));

  if (!cmdFilteredItems.length) {
    host.innerHTML = '<div class="empty-state">没有匹配的模块或操作</div>';
    return;
  }

  let html = "";
  let lastGroup = "";
  cmdFilteredItems.forEach((item, index) => {
    if (item.group !== lastGroup) {
      html += `<div class="cmd-group-title">${escapeHtml(item.group)}</div>`;
      lastGroup = item.group;
    }
    html += `
      <button type="button" class="cmd-item ${index === cmdSelectedIndex ? "selected" : ""}" data-cmd-index="${index}" role="option">
        <span class="cmd-item-left">
          <span class="nav-ico">${iconSvg(item.icon)}</span>
          <span><span class="cmd-item-title">${escapeHtml(item.title)}</span><span class="cmd-item-sub">${escapeHtml(item.subtitle)}</span></span>
        </span>
        <span class="cmd-item-tag">${escapeHtml(item.tag)}</span>
      </button>
    `;
  });
  host.innerHTML = html;
  host.querySelectorAll("[data-cmd-index]").forEach((btn) => {
    btn.addEventListener("click", () => executeCommandItem(Number(btn.dataset.cmdIndex)));
  });
}

function executeCommandItem(index) {
  const item = cmdFilteredItems[index];
  closeCommandPalette();
  if (item?.run) item.run();
}

function openCommandPalette() {
  const modal = document.getElementById("commandPalette");
  const input = document.getElementById("cmdSearchInput");
  if (!modal || !input) return;
  closeMobileNav();
  modal.classList.remove("hidden");
  input.value = "";
  cmdSelectedIndex = 0;
  renderCommandResults("");
  window.requestAnimationFrame(() => input.focus());
}

function closeCommandPalette() {
  const modal = document.getElementById("commandPalette");
  if (modal) modal.classList.add("hidden");
}

function toggleCommandPalette() {
  const modal = document.getElementById("commandPalette");
  if (!modal) return;
  if (modal.classList.contains("hidden")) openCommandPalette();
  else closeCommandPalette();
}

async function copyTextWithFeedback(text, label = "") {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showToast(label || `已复制：${text}`, "success");
  } catch (_e) {
    showToast("复制失败，请手动选中复制", "error");
  }
}

function initWorkspaceEnhancements() {
  // Density controls
  applyDensity(document.documentElement.dataset.density || "comfortable", false);
  document.querySelectorAll("[data-density-option]").forEach((btn) => {
    btn.addEventListener("click", () => applyDensity(btn.dataset.densityOption, true));
  });

  // Sidebar rail & mobile drawer
  document.getElementById("sidebarToggle")?.addEventListener("click", toggleSidebarRail);
  document.getElementById("mobileNavToggle")?.addEventListener("click", () => {
    setMobileNavOpen(!document.body.classList.contains("mobile-nav-open"));
  });
  document.getElementById("sidebarBackdrop")?.addEventListener("click", closeMobileNav);

  // Command palette
  document.getElementById("openCommandPalette")?.addEventListener("click", openCommandPalette);
  document.getElementById("topbarSearchBtn")?.addEventListener("click", openCommandPalette);
  document.querySelectorAll("[data-close-cmd]").forEach((el) => el.addEventListener("click", closeCommandPalette));
  const cmdInput = document.getElementById("cmdSearchInput");
  if (cmdInput) {
    cmdInput.addEventListener("input", () => {
      cmdSelectedIndex = 0;
      renderCommandResults(cmdInput.value);
    });
    cmdInput.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        cmdSelectedIndex = (cmdSelectedIndex + 1) % Math.max(cmdFilteredItems.length, 1);
        renderCommandResults(cmdInput.value);
        document.querySelector("#cmdResults .cmd-item.selected")?.scrollIntoView({ block: "nearest" });
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        cmdSelectedIndex = (cmdSelectedIndex - 1 + Math.max(cmdFilteredItems.length, 1)) % Math.max(cmdFilteredItems.length, 1);
        renderCommandResults(cmdInput.value);
        document.querySelector("#cmdResults .cmd-item.selected")?.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter") {
        event.preventDefault();
        if (cmdFilteredItems.length) executeCommandItem(cmdSelectedIndex);
      }
    });
  }

  // Clickable view jumps (Dashboard KPI tiles, quick links)
  document.querySelectorAll("[data-jump-view]").forEach((el) => {
    const jump = () => showView(el.dataset.jumpView);
    el.addEventListener("click", jump);
    if (el.getAttribute("role") === "button") {
      el.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          jump();
        }
      });
    }
  });

  // Module Hub filters
  document.querySelectorAll("#moduleCategoryFilter [data-module-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.moduleCategoryFilter = btn.dataset.moduleCat || "all";
      document.querySelectorAll("#moduleCategoryFilter [data-module-cat]").forEach((b) => b.classList.toggle("active", b === btn));
      renderModuleCards();
    });
  });
  document.querySelectorAll("#moduleStatusFilter [data-module-state]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.moduleStatusFilter = btn.dataset.moduleState || "all";
      document.querySelectorAll("#moduleStatusFilter [data-module-state]").forEach((b) => b.classList.toggle("active", b === btn));
      renderModuleCards();
    });
  });
  document.getElementById("moduleSearchInput")?.addEventListener("input", (event) => {
    state.moduleSearchQuery = event.target.value || "";
    renderModuleCards();
  });

  // Heavy-module Sub-tabs
  document.querySelectorAll(".subtab-bar[data-tab-group]").forEach((bar) => {
    const group = bar.dataset.tabGroup;
    bar.querySelectorAll(".subtab-btn[data-tab-target]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tabTarget;
        bar.querySelectorAll(".subtab-btn").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(`.tab-pane[data-tab-group="${group}"]`).forEach((pane) => {
          pane.classList.toggle("active", pane.dataset.tabPane === target);
        });
      });
    });
  });

  // Inline module banner switches
  document.querySelectorAll("[data-module-toggle]").forEach((input) => {
    input.addEventListener("change", async (event) => {
      const moduleId = input.dataset.moduleToggle;
      const targetChecked = event.target.checked;
      input.disabled = true;
      try {
        await toggleModuleEnabled(moduleId, targetChecked);
        showToast(targetChecked ? "模块已启用并实时生效" : "模块已停用并实时生效", "success");
      } catch (error) {
        event.target.checked = !targetChecked;
        showToast(`切换模块状态失败：${error.message}`, "error");
      } finally {
        input.disabled = false;
      }
    });
  });

  // Copyable command tags
  document.addEventListener("click", (event) => {
    const chip = event.target.closest(".copy-cmd[data-copy]");
    if (!chip) return;
    void copyTextWithFeedback(chip.dataset.copy, `已复制指令：${chip.dataset.copy}`);
  });

  // Muvyo-style Log Center controls: tabs, level select, search, auto-scroll, wrap, download, clear, copy
  document.querySelectorAll("[data-log-tab]").forEach((tab) => {
    tab.addEventListener("click", () => void switchLogTab(tab.dataset.logTab));
  });
  document.getElementById("logLevelSelect")?.addEventListener("change", (event) => {
    state.logLevelFilter = event.target.value || "ALL";
    renderLogOutput();
  });
  document.getElementById("logSearchInput")?.addEventListener("input", (event) => {
    state.logSearchQuery = event.target.value || "";
    renderLogOutput();
  });
  document.getElementById("toggleLogAutoScrollBtn")?.addEventListener("click", () => {
    state.logAutoScroll = !state.logAutoScroll;
    syncLogToolbarUI();
    if (state.logAutoScroll) scrollLogsToBottom(true);
  });
  document.getElementById("logScrollBottomBtn")?.addEventListener("click", () => {
    state.logAutoScroll = true;
    syncLogToolbarUI();
    scrollLogsToBottom(true);
  });
  document.getElementById("liveLogs")?.addEventListener("scroll", (event) => {
    if (logProgrammaticScroll) return;
    const box = event.currentTarget;
    const distFromBottom = box.scrollHeight - (box.scrollTop + box.clientHeight);
    const bottomBtn = document.getElementById("logScrollBottomBtn");
    if (distFromBottom > 42) {
      if (state.logAutoScroll && !state.logsViewingFile) {
        state.logAutoScroll = false;
        syncLogToolbarUI();
      }
      bottomBtn?.classList.remove("hidden");
    } else if (distFromBottom <= 16) {
      bottomBtn?.classList.add("hidden");
    }
  });
  document.getElementById("toggleLogWrapBtn")?.addEventListener("click", () => {
    state.logWordWrap = !state.logWordWrap;
    syncLogToolbarUI();
  });
  document.getElementById("downloadActiveLogBtn")?.addEventListener("click", () => {
    const fileName =
      (state.logsViewingFile && state.activeLogFile) ||
      state.status?.logs?.file_name ||
      state.logFilesList?.[0]?.name ||
      "";
    if (fileName) {
      const a = document.createElement("a");
      a.href = `/api/logs/download?file=${encodeURIComponent(fileName)}`;
      a.download = fileName;
      document.body.appendChild(a);
      a.click();
      a.remove();
      return;
    }
    const text = document.getElementById("liveLogs")?.innerText || "";
    if (!text.trim()) {
      showToast("当前没有可下载的日志内容", "error");
      return;
    }
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "telegrambot.log";
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  document.getElementById("clearLogsBtn")?.addEventListener("click", () => {
    if (state.logsViewingFile) {
      state.logFileContent = "";
    } else if (state.recentLogRecords.length) {
      state.logClearedCursor = logRecordKey(state.recentLogRecords[state.recentLogRecords.length - 1]);
    }
    renderLogOutput();
    showToast("已清空当前日志视图（不影响服务端日志文件）", "success");
  });
  document.getElementById("copyLogsBtn")?.addEventListener("click", () => {
    const text = document.getElementById("liveLogs")?.innerText || "";
    if (!text.trim()) {
      showToast("当前没有可复制的日志内容", "error");
      return;
    }
    void copyTextWithFeedback(text, "已复制当前日志到剪贴板");
  });
  syncLogToolbarUI();

  // Settings group search & Telegram / Proxy quick actions
  document.getElementById("groupSearchInput")?.addEventListener("input", (event) => {
    state.groupSearchQuery = event.target.value || "";
    applyGroupSearchFilter();
  });
  document.getElementById("topbarTgStatusBtn")?.addEventListener("click", () => {
    openTelegramLoginModal();
  });
  const kpiTgCard = document.getElementById("kpiTgCard");
  if (kpiTgCard) {
    kpiTgCard.addEventListener("click", () => openTelegramLoginModal());
    kpiTgCard.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        openTelegramLoginModal();
      }
    });
  }
  document.getElementById("tgQrStartBtn")?.addEventListener("click", () => void startTelegramQrLogin(false));
  document.getElementById("tgQrRefreshBtn")?.addEventListener("click", () => void startTelegramQrLogin(true));
  document.getElementById("tgQrCancelBtn")?.addEventListener("click", () => void cancelTelegramQrLogin());
  document.getElementById("tgQr2faSubmitBtn")?.addEventListener("click", () => void submitTelegram2faPassword());
  document.getElementById("tgQr2faInput")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      void submitTelegram2faPassword();
    }
  });
  document.getElementById("tgQrOpenProxyBtn")?.addEventListener("click", () => {
    window.uiStudio?.openSettingsSection?.("settingsProxyCard");
  });
  document.getElementById("tgReconnectBtn")?.addEventListener("click", () => void reconnectTelegramAccount());
  document.getElementById("tgLogoutBtn")?.addEventListener("click", () => void logoutTelegramAccount());
  document.getElementById("parseProxyUrlBtn")?.addEventListener("click", () => parseProxyQuickUrl());
  document.getElementById("proxyQuickUrl")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      parseProxyQuickUrl();
    }
  });
  document.getElementById("testProxyBtn")?.addEventListener("click", () => void testProxyConnection());

  // Dirty form tracking & floating save bar
  document.addEventListener("input", (event) => {
    const target = event.target;
    if (!target || target.type === "search" || target.closest("#commandPalette") || target.hasAttribute("data-no-dirty") || target.closest("[data-no-dirty]")) return;
    if (target.closest("[data-module-toggle]") || target.id === "logRefreshInterval" || target.id === "autoRefreshLogs" || target.id === "usageRange") return;
    const view = target.closest(".view");
    if (view && (view.dataset.saveBtn || view.id === "moduleRedPacket")) {
      markViewDirty(view.id);
    }
  });
  document.addEventListener("change", (event) => {
    const target = event.target;
    if (!target || target.type === "search" || target.closest("#commandPalette") || target.hasAttribute("data-no-dirty") || target.closest("[data-no-dirty]")) return;
    if (target.hasAttribute("data-module-toggle") || target.id === "autoRefreshLogs" || target.id === "usageRange") return;
    const view = target.closest(".view");
    if (view && (view.dataset.saveBtn || view.id === "moduleRedPacket")) {
      markViewDirty(view.id);
    }
  });

  document.getElementById("dirtySaveBtn")?.addEventListener("click", () => {
    const activeModalSaveId = window.uiStudio?.getActiveModalSaveBtnId?.();
    const activeView = document.querySelector(".view.active");
    const saveId = activeModalSaveId || (activeView?.id === "moduleRedPacket" ? "saveRedPacketTemplates" : activeView?.dataset?.saveBtn);
    if (saveId) document.getElementById(saveId)?.click();
  });

  document.getElementById("dirtyDiscardBtn")?.addEventListener("click", () => {
    const activeId = state.currentView;
    if (!activeId) return;
    clearViewDirty(activeId);
    prepareView(activeId);
    if (activeId === "settings") void refreshSettings();
    showToast("已恢复到已保存的配置", "success");
  });

  // Auth status & logout button
  void getJson("/api/auth")
    .then((auth) => {
      const logoutBtn = document.getElementById("logoutBtn");
      if (logoutBtn && auth?.auth_enabled) {
        logoutBtn.classList.remove("hidden");
        logoutBtn.addEventListener("click", async () => {
          try {
            await postJson("/api/logout", {});
          } finally {
            window.location.assign("/login");
          }
        });
      }
    })
    .catch(() => {});

  initModuleTransfer();
}

const MODULE_TRANSFER_CATEGORY_ORDER = ["interactive", "ai", "media", "sync"];

function initModuleTransfer() {
  const exportDialog = document.getElementById("moduleExportDialog");
  const importDialog = document.getElementById("moduleImportDialog");
  if (!exportDialog || !importDialog) return;

  const exportList = document.getElementById("moduleExportList");
  const exportSummary = document.getElementById("moduleExportSummary");
  const exportConfirmBtn = document.getElementById("confirmModuleExportBtn");

  const importFileInput = document.getElementById("moduleImportFileInput");
  const importDropzone = document.getElementById("moduleImportDropzone");
  const importFileLabel = document.getElementById("moduleImportFileLabel");
  const importFileMeta = document.getElementById("moduleImportFileMeta");
  const importPreview = document.getElementById("moduleImportPreview");
  const importList = document.getElementById("moduleImportList");
  const importSummary = document.getElementById("moduleImportSummary");
  const importApplyEnabled = document.getElementById("moduleImportApplyEnabled");
  const importError = document.getElementById("moduleImportError");
  const importConfirmBtn = document.getElementById("confirmModuleImportBtn");

  const transferState = {
    importPayload: null,
    importMatchedIds: [],
  };

  function syncTransferScrollLock() {
    const notifySheetOpen =
      window.innerWidth <= 640 &&
      !document.getElementById("notifyPanel")?.classList.contains("hidden");
    const anyOpen =
      notifySheetOpen ||
      !exportDialog.classList.contains("hidden") ||
      !importDialog.classList.contains("hidden") ||
      !document.getElementById("changelogDialog")?.classList.contains("hidden") ||
      !document.getElementById("magnetImportHistoryDialog")?.classList.contains("hidden") ||
      !document.getElementById("magnetChannelHistoryDialog")?.classList.contains("hidden") ||
      !document.getElementById("appearanceModal")?.classList.contains("hidden") ||
      Boolean(document.querySelector(".is-modal-open"));
    document.documentElement.classList.toggle("modal-open-body", anyOpen);
    document.body.classList.toggle("modal-open-body", anyOpen);
  }

  function closeDialog(kind) {
    const dlg = kind === "export" ? exportDialog : importDialog;
    dlg.classList.add("hidden");
    syncTransferScrollLock();
  }

  function renderTransferGroups(container, items, checkboxName) {
    const byCat = new Map();
    MODULE_TRANSFER_CATEGORY_ORDER.forEach((cat) => byCat.set(cat, []));
    items.forEach((item) => {
      const cat = MODULE_CATEGORY_KEYS[item.id] || "sync";
      if (!byCat.has(cat)) byCat.set(cat, []);
      byCat.get(cat).push(item);
    });
    const html = [];
    byCat.forEach((list, cat) => {
      if (!list.length) return;
      const catLabel = CATEGORY_LABELS[cat] || "其他模块";
      html.push(`
        <div class="transfer-group">
          <div class="transfer-group-head">${escapeHtml(catLabel)}</div>
          <div class="transfer-grid">
            ${list.map((item) => `
              <label class="transfer-item">
                <input type="checkbox" name="${checkboxName}" value="${escapeAttr(item.id)}" ${item.checked ? "checked" : ""} />
                <span class="transfer-item-ico">${iconSvg(moduleIconKey(item.id))}</span>
                <span class="transfer-item-copy">
                  <strong>${escapeHtml(item.name)}</strong>
                  <small>${escapeHtml(item.meta || "")}</small>
                </span>
                <span class="tag ${item.badgeClass || ""}">${escapeHtml(item.badgeText || "")}</span>
              </label>
            `).join("")}
          </div>
        </div>
      `);
    });
    container.innerHTML = html.join("");
  }

  function selectedIdsIn(container) {
    return Array.from(container.querySelectorAll('input[type="checkbox"]:checked')).map((el) => el.value);
  }

  function updateExportSelectionState() {
    const total = exportList.querySelectorAll('input[type="checkbox"]').length;
    const count = selectedIdsIn(exportList).length;
    exportSummary.textContent = `已选 ${count} / ${total} 个模块`;
    exportConfirmBtn.disabled = count === 0;
  }

  function updateImportSelectionState() {
    const total = importList.querySelectorAll('input[type="checkbox"]').length;
    const count = selectedIdsIn(importList).length;
    importSummary.textContent = `已选 ${count} / ${total} 个模块`;
    importConfirmBtn.disabled = !transferState.importPayload || count === 0;
  }

  function openExportDialog() {
    const modules = Array.isArray(state.modules) ? state.modules : [];
    const items = modules.map((mod) => ({
      id: mod.id,
      name: mod.name || mod.id,
      meta: mod.id,
      checked: true,
      badgeText: mod.enabled ? "已启用" : "未启用",
      badgeClass: mod.enabled ? "enabled" : "disabled",
    }));
    renderTransferGroups(exportList, items, "export_module");
    updateExportSelectionState();
    exportDialog.classList.remove("hidden");
    const body = exportDialog.querySelector(".glass-dialog-body");
    if (body) body.scrollTop = 0;
    syncTransferScrollLock();
  }

  function resetImportDialog() {
    transferState.importPayload = null;
    transferState.importMatchedIds = [];
    importFileInput.value = "";
    importFileLabel.textContent = "点击选择或拖入功能模块配置 JSON 文件";
    importFileMeta.textContent = "仅读取功能模块配置，任何非模块配置项都会自动忽略";
    importPreview.classList.add("hidden");
    importList.innerHTML = "";
    importError.textContent = "";
    importError.classList.add("hidden");
    importApplyEnabled.checked = true;
    importConfirmBtn.disabled = true;
  }

  function showImportError(message) {
    transferState.importPayload = null;
    transferState.importMatchedIds = [];
    importPreview.classList.add("hidden");
    importError.textContent = message;
    importError.classList.remove("hidden");
    importConfirmBtn.disabled = true;
  }

  function handleImportFile(file) {
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) {
      showImportError("文件体积超过 4 MB 限制，请选择有效的功能模块配置 JSON 文件。");
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result || ""));
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
          showImportError("文件内容不是合法的 JSON 对象。");
          return;
        }
        if (parsed.format && parsed.format !== "telebot-modules-config") {
          showImportError("不支持的配置文件格式，请选择通过“导出配置”生成的 JSON 文件。");
          return;
        }
        const rawModules = parsed.modules;
        if (!rawModules || typeof rawModules !== "object" || Array.isArray(rawModules)) {
          showImportError("配置文件缺少有效的 modules 字段。");
          return;
        }
        const registeredById = new Map((state.modules || []).map((mod) => [mod.id, mod]));
        const matched = [];
        const ignoredKeys = [];
        Object.entries(rawModules).forEach(([id, entry]) => {
          const registered = registeredById.get(id);
          if (!registered || !entry || typeof entry !== "object") {
            ignoredKeys.push(id);
            return;
          }
          const hasEnabled = typeof entry.enabled === "boolean";
          matched.push({
            id,
            name: registered.name || entry.name || id,
            meta: hasEnabled
              ? `当前${registered.enabled ? "已启用" : "未启用"} → 导入${entry.enabled ? "启用" : "停用"}`
              : `当前${registered.enabled ? "已启用" : "未启用"}`,
            checked: true,
            badgeText: hasEnabled ? (entry.enabled ? "启用" : "停用") : "仅参数",
            badgeClass: hasEnabled ? (entry.enabled ? "enabled" : "disabled") : "",
          });
        });
        if (!matched.length) {
          showImportError("文件中未包含任何当前支持的功能模块配置。");
          return;
        }
        transferState.importPayload = parsed;
        transferState.importMatchedIds = matched.map((item) => item.id);
        importFileLabel.textContent = file.name;
        const metaParts = [`识别 ${matched.length} 个功能模块`];
        if (parsed.exported_at) metaParts.push(`导出于 ${String(parsed.exported_at).replace("T", " ")}`);
        if (ignoredKeys.length) metaParts.push(`已自动忽略 ${ignoredKeys.length} 项非模块/不支持键`);
        importFileMeta.textContent = metaParts.join(" · ");
        importError.classList.add("hidden");
        renderTransferGroups(importList, matched, "import_module");
        importPreview.classList.remove("hidden");
        updateImportSelectionState();
      } catch (err) {
        showImportError(`JSON 解析失败：${err.message}`);
      }
    };
    reader.onerror = () => showImportError("读取文件失败，请重试。");
    reader.readAsText(file, "utf-8");
  }

  document.getElementById("openModuleExportBtn")?.addEventListener("click", openExportDialog);
  document.getElementById("openModuleImportBtn")?.addEventListener("click", () => {
    resetImportDialog();
    importDialog.classList.remove("hidden");
    const body = importDialog.querySelector(".glass-dialog-body");
    if (body) body.scrollTop = 0;
    syncTransferScrollLock();
  });

  document.querySelectorAll("[data-close-transfer]").forEach((el) => {
    el.addEventListener("click", () => closeDialog(el.dataset.closeTransfer));
  });

  exportList.addEventListener("change", updateExportSelectionState);
  importList.addEventListener("change", updateImportSelectionState);

  document.getElementById("moduleExportSelectAll")?.addEventListener("click", () => {
    exportList.querySelectorAll('input[type="checkbox"]').forEach((el) => { el.checked = true; });
    updateExportSelectionState();
  });
  document.getElementById("moduleExportSelectEnabled")?.addEventListener("click", () => {
    const enabledSet = new Set((state.modules || []).filter((m) => m.enabled).map((m) => m.id));
    exportList.querySelectorAll('input[type="checkbox"]').forEach((el) => {
      el.checked = enabledSet.has(el.value);
    });
    updateExportSelectionState();
  });
  document.getElementById("moduleExportSelectNone")?.addEventListener("click", () => {
    exportList.querySelectorAll('input[type="checkbox"]').forEach((el) => { el.checked = false; });
    updateExportSelectionState();
  });

  document.getElementById("moduleImportSelectAll")?.addEventListener("click", () => {
    importList.querySelectorAll('input[type="checkbox"]').forEach((el) => { el.checked = true; });
    updateImportSelectionState();
  });
  document.getElementById("moduleImportSelectNone")?.addEventListener("click", () => {
    importList.querySelectorAll('input[type="checkbox"]').forEach((el) => { el.checked = false; });
    updateImportSelectionState();
  });

  const triggerPick = () => importFileInput.click();
  document.getElementById("moduleImportPickBtn")?.addEventListener("click", (event) => {
    event.stopPropagation();
    triggerPick();
  });
  importDropzone?.addEventListener("click", triggerPick);
  importDropzone?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      triggerPick();
    }
  });
  importDropzone?.addEventListener("dragover", (event) => {
    event.preventDefault();
    importDropzone.classList.add("is-dragover");
  });
  importDropzone?.addEventListener("dragleave", () => {
    importDropzone.classList.remove("is-dragover");
  });
  importDropzone?.addEventListener("drop", (event) => {
    event.preventDefault();
    importDropzone.classList.remove("is-dragover");
    const file = event.dataTransfer?.files?.[0];
    if (file) handleImportFile(file);
  });
  importFileInput?.addEventListener("change", () => {
    const file = importFileInput.files?.[0];
    if (file) handleImportFile(file);
  });

  exportConfirmBtn?.addEventListener("click", async () => {
    const selected = selectedIdsIn(exportList);
    if (!selected.length) return;
    exportConfirmBtn.disabled = true;
    try {
      const result = await postJson("/api/modules/export", { modules: selected });
      const bundle = result.export || result;
      const now = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
      const blob = new Blob([JSON.stringify(bundle, null, 2) + "\n"], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `telebot-modules-${stamp}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      closeDialog("export");
      showToast(`已导出 ${selected.length} 个功能模块配置`, "success");
    } catch (error) {
      showToast(`导出失败：${error.message}`, "error");
    } finally {
      updateExportSelectionState();
    }
  });

  importConfirmBtn?.addEventListener("click", async () => {
    const selected = selectedIdsIn(importList);
    if (!transferState.importPayload || !selected.length) return;
    importConfirmBtn.disabled = true;
    try {
      const result = await postJson("/api/modules/import", {
        data: transferState.importPayload,
        modules: selected,
        apply_enabled: Boolean(importApplyEnabled.checked),
      });
      if (Array.isArray(result.modules)) {
        state.modules = result.modules;
        updateModulesOverview(state.modules);
        renderModuleCards();
      }
      await Promise.allSettled([refreshModules(), refreshAi(), refreshStatus()]);
      closeDialog("import");
      const importedCount = Array.isArray(result.imported) ? result.imported.length : selected.length;
      showToast(`已导入 ${importedCount} 个功能模块配置（系统配置与 AI 服务未改动）`, "success");
    } catch (error) {
      showImportError(`导入失败：${error.message}`);
    } finally {
      updateImportSelectionState();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!exportDialog.classList.contains("hidden")) closeDialog("export");
    if (!importDialog.classList.contains("hidden")) closeDialog("import");
  });
}

initWorkspaceEnhancements();
refreshAll().catch((error) => showToast(`初始化加载失败：${error.message}`, "error"));
scheduleStatusLoop();
scheduleLogRefreshLoop();
