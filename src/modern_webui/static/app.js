const NAVIGATION = [
  { id: "run", label: "运行", pages: [
    ["daily_research", "每日研究"],
    ["past_daily", "过去日报"],
    ["trend_tasks", "趋势任务"],
    ["keyword_tracker", "关键词趋势追踪"],
  ] },
  { id: "content", label: "内容", pages: [
    ["reports", "报告"],
    ["favorites", "收藏"],
    ["paper_search", "检索"],
  ] },
  { id: "configuration", label: "配置", pages: [
    ["keywords", "关键词"],
    ["data_sources", "数据源"],
    ["scoring", "评分"],
    ["zotero", "Zotero"],
    ["api", "API"],
    ["notifications", "通知"],
    ["advanced", "高级设置"],
    ["accounts", "账户"],
  ] },
  { id: "system", label: "系统", pages: [
    ["backup_sync", "备份与同步"],
    ["history_tasks", "历史维护"],
    ["diagnostics", "运行诊断"],
    ["analytics", "用量统计"],
    ["mcp", "MCP"],
    ["logs", "日志"],
  ] },
];

const GROUP_ICONS = Object.freeze({
  run: '<circle cx="12" cy="12" r="8.5"></circle><path d="m10 8.8 5 3.2-5 3.2Z"></path>',
  content: '<path d="M7 3.5h7l4 4V20H7Z"></path><path d="M14 3.5V8h4M10 12h5M10 15.5h5"></path>',
  configuration: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6"></path>',
  system: '<rect x="4" y="4" width="16" height="6" rx="2"></rect><rect x="4" y="14" width="16" height="6" rx="2"></rect><path d="M8 7h.01M8 17h.01M12 7h5M12 17h5"></path>',
});

function navigationIcon(group) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${GROUP_ICONS[group] || GROUP_ICONS.run}</svg>`;
}

const PAGE_HEADERS = {
  daily_research: { title: "每日研究", description: "扫描、筛选、分析并生成报告。" },
  past_daily: { title: "过去日报", description: "按日期范围排队，逐日生成报告。" },
  trend_tasks: { title: "趋势任务", description: "对指定关键词和时间段执行独立趋势研究。" },
  keyword_tracker: { title: "关键词趋势追踪", description: "配置关键词归一化、趋势图和报告频率。" },
  reports: { title: "报告查看", description: "浏览日报、趋势研究报告、关键词趋势报告和补充报告。" },
  favorites: { title: "收藏", description: "查看已标记论文、作者偏好和关键词偏好。" },
  paper_search: { title: "论文检索", description: "检索已处理的论文及其来源变体。" },
  keywords: { title: "关键词", description: "设置研究背景、主关键词和参考文献关键词提取。" },
  data_sources: { title: "数据源", description: "管理内置 arXiv 与额外数据来源。" },
  scoring: { title: "评分", description: "控制论文资格判定、排序与作者偏好。" },
  zotero: { title: "Zotero", description: "同步 Zotero 关键词并选择论文保存的目标文件夹。" },
  api: { title: "API 配置", description: "配置 LLM、PDF 解析和第三方数据服务。" },
  notifications: { title: "通知", description: "配置任务完成和阶段级异常通知。" },
  advanced: { title: "高级设置", description: "调整解析、并发、重试、代理和持久化行为。" },
  accounts: { title: "账户管理", description: "管理本地面板账户、角色与密码。" },
  backup_sync: { title: "备份与同步", description: "导出配置、设置 WebDAV 同步并管理本地 SQLite 备份。" },
  history_tasks: { title: "历史维护", description: "导入旧版本历史、补全缺失字段并扫描遗漏论文。" },
  diagnostics: { title: "运行诊断", description: "查看研究任务的运行记录和 LLM、数据源健康状态。" },
  analytics: { title: "用量统计", description: "查看已记录的 LLM Token 使用情况。" },
  mcp: { title: "MCP", description: "管理 MCP 客户端对研究数据和工具的访问。" },
  logs: { title: "运行日志", description: "按任务类型查看运行日志。" },
};

const FALLBACK_ARXIV_CATEGORIES = [
  "quant-ph", "hep-th", "hep-ex", "hep-lat", "gr-qc", "astro-ph", "cond-mat", "physics", "math-ph", "cs.AI", "cs.LG", "stat.ML",
];
const BUILTIN_SOURCES = [
  ["prl", "PRL"], ["pra", "PRA"], ["prb", "PRB"], ["prc", "PRC"], ["prd", "PRD"], ["pre", "PRE"], ["prx", "PRX"], ["prxq", "PRX Quantum"], ["rmp", "RMP"], ["jcap", "JCAP"],
  ["nature", "Nature"], ["nature_physics", "Nature Physics"], ["nature_communications", "Nature Communications"], ["nature_astronomy", "Nature Astronomy"], ["science", "Science"], ["science_advances", "Science Advances"], ["science_bulletin", "Science Bulletin"], ["npj_quantum_information", "npj Quantum Information"], ["quantum", "Quantum"], ["new_journal_of_physics", "New Journal of Physics"], ["huggingface_papers", "Hugging Face Papers"],
];

const THEME_PALETTES = [
  { light: "light", dark: "dark", label: ["绿色主题", "Green theme"] },
  { light: "blue", dark: "blue-dark", label: ["浅蓝主题", "Blue theme"] },
  { light: "yellow", dark: "yellow-dark", label: ["淡黄色主题", "Pale yellow theme"] },
];
const THEME_VALUES = THEME_PALETTES.flatMap(({ light, dark }) => [light, dark]);
function readStoredValue(key) {
  try { return window.localStorage.getItem(key); }
  catch { return null; }
}
function writeStoredValue(key, value) {
  try { window.localStorage.setItem(key, value); }
  catch { /* Preferences remain usable when site storage is disabled. */ }
}
const storedTheme = readStoredValue("adr-modern-theme");
const storedLanguage = readStoredValue("adr-modern-language") === "en" ? "en" : "zh";

const frontendAssetQuery = new URL(document.currentScript.src).search;

const state = {
  auth: null,
  sessionGeneration: 0,
  settings: null,
  versionStatus: null,
  versionCheckedAt: 0,
  versionRequest: null,
  versionGeneration: 0,
  draft: configurationDraft(),
  draftAuthority: null,
  configurationOperation: null,
  group: "run",
  page: "daily_research",
  tables: {},
  pagedRenderers: new Map(),
  localRequestVersions: new Map(),
  timers: new Map(),
  pageData: {},
  reportViewerId: "",
  renderToken: 0,
  pageRequestController: null,
  language: storedLanguage,
  theme: THEME_VALUES.includes(storedTheme) ? storedTheme : "light",
  glass: readStoredValue("adr-modern-glass") === "off" ? "off" : "on",
  configurationDirty: false,
  configurationRevision: 0,
  configurationBaseRevision: undefined,
  dirtyCardIds: new Set(),
  dirtyCardRevisions: new Map(),
  translationIndex: new Map(),
  modernTranslations: {},
  dynamicTranslations: {},
  translationFragments: [],
  localizedTextCache: new Map(),
  translationsLoaded: false,
  translationsPromise: null,
  // Chinese is the authored UI language. Until English has been selected,
  // walking every newly-rendered DOM node merely returns the source text and
  // makes large local refreshes feel needlessly sluggish.
  hasUsedEnglish: storedLanguage === "en",
  originalText: new WeakMap(),
  originalAttributes: new WeakMap(),
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function rebuildTranslationLookup() {
  // Prefer the shared catalogue where it supplies a translation, then retain
  // the modern-only entries.  Keeping the fragments sorted once avoids an
  // O(catalogue) scan for every text node during a status refresh.
  const pairs = new Map([
    ...Object.entries(state.modernTranslations),
    ...Object.entries(state.dynamicTranslations),
  ]);
  state.translationIndex.forEach((english, chinese) => pairs.set(chinese, english));
  state.translationFragments = Array.from(pairs.entries())
    .filter(([chinese, english]) => /[\u4e00-\u9fff]/.test(chinese) && english && chinese !== english)
    .sort(([left], [right]) => right.length - left.length);
  state.localizedTextCache.clear();
}

function translateEmbeddedText(text, translate) {
  // Text without authored Chinese cannot match the fragment table, and that
  // table holds hundreds of entries.  Timestamps, numbers and identifiers
  // reach this function on every English refresh, so rule them out first.
  if (!/[\u4e00-\u9fff]/.test(text)) return "";
  if (!state.translationFragments.length) rebuildTranslationLookup();
  let result = text.replace(/获取模型失败（HTTP (\d{3})），请稍后重试。/g, "Could not fetch models (HTTP $1). Try again later.");
  for (const [chinese, english] of state.translationFragments) {
    if (result.includes(chinese)) result = result.replaceAll(chinese, english);
  }
  // A few compatibility strings differ only by punctuation from their shared
  // catalogue entry.  Once every Chinese wording has been replaced, use
  // English punctuation too rather than leaving a visually mixed sentence.
  if (result !== text && !/[\u4e00-\u9fff]/.test(result)) {
    result = result
      .replaceAll("。", ".")
      .replaceAll("，", ", ")
      .replaceAll("；", "; ")
      .replaceAll("：", ": ")
      .replaceAll("（", " (")
      .replaceAll("）", ")");
  }
  return result === text ? "" : result;
}

const EMOJI_PATTERN = /\p{Extended_Pictographic}|\uFE0F/u;
const EMOJI_GLOBAL_PATTERN = /\p{Extended_Pictographic}|\uFE0F/gu;
const stripEmojis = (value) => String(value ?? "").replace(EMOJI_GLOBAL_PATTERN, "");

function stripEmojiFromRoot(root = document) {
  const rootNode = root === document ? document.documentElement : root;
  if (!rootNode) return;
  if (rootNode !== document.documentElement && !EMOJI_PATTERN.test(rootNode.textContent || "")) return;
  const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!EMOJI_PATTERN.test(node.nodeValue || "") || node.parentElement?.closest('script, style, textarea, [translate="no"]')) {
        return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  nodes.forEach((node) => { node.nodeValue = stripEmojis(node.nodeValue); });
  const elements = [];
  if (rootNode instanceof Element && rootNode.matches("[placeholder], [title], [aria-label]")) elements.push(rootNode);
  elements.push(...$$('[placeholder], [title], [aria-label]', rootNode));
  elements.forEach((element) => {
    if (element.closest('[translate="no"]')) return;
    ["placeholder", "title", "aria-label"].forEach((attribute) => {
      if (!element.hasAttribute(attribute)) return;
      const value = element.getAttribute(attribute) || "";
      if (EMOJI_PATTERN.test(value)) element.setAttribute(attribute, stripEmojis(value));
    });
  });
}

function localizedString(value) {
  const source = String(value ?? "");
  if (state.language !== "en") return stripEmojis(source);
  const cached = state.localizedTextCache.get(source);
  if (cached !== undefined) return cached;
  const leading = source.match(/^\s*/)?.[0] || "";
  const trailing = source.match(/\s*$/)?.[0] || "";
  const core = source.slice(leading.length, source.length - trailing.length);
  const translate = (text) => (
    state.translationIndex.get(text)
    || state.modernTranslations[text]
    || state.dynamicTranslations[text]
    || ""
  );
  let translated = translate(core);
  // Section headings are rendered as an icon followed by wording in one text
  // node (for example "🧮 评价策略").  The shared catalogue stores the
  // wording without its presentational icon, so retain that prefix while
  // translating the semantic portion.
  if (!translated) {
    const decorated = core.match(/^(\S+\s+)(.+)$/u);
    if (decorated) {
      const suffix = translate(decorated[2]);
      if (suffix) translated = `${decorated[1]}${suffix}`;
    }
  }
  if (!translated) translated = translateEmbeddedText(core, translate);
  const result = `${leading}${translated || core}${trailing}`;
  // Long-lived sessions translate task details and error messages that embed
  // changing values and never repeat, so keep the map bounded.  Clearing it
  // wholesale is cheap: the cache only saves the fragment scan for wording
  // that actually recurs.
  if (state.localizedTextCache.size >= 2000) state.localizedTextCache.clear();
  const localizedResult = stripEmojis(result);
  state.localizedTextCache.set(source, localizedResult);
  return localizedResult;
}

function localizedError(error, fallback = "请求未完成。") {
  // API responses, connection checks, and worker summaries can all surface
  // after the initial page render. Keep those messages in the active UI
  // language too, while preserving unknown non-Chinese server text.
  return localizedString(error?.message || fallback);
}

function localizeRoot(root = document) {
  const rootNode = root === document ? document.documentElement : root;
  if (!rootNode) return;
  const walker = document.createTreeWalker(rootNode, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      const parent = node.parentElement;
      if (!parent || !node.nodeValue?.trim() || parent.closest('script, style, pre, code, textarea, [translate="no"]')) {
        return NodeFilter.FILTER_REJECT;
      }
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  nodes.forEach((node) => {
    if (!state.originalText.has(node)) state.originalText.set(node, node.nodeValue || "");
    const translated = localizedString(state.originalText.get(node));
    if (node.nodeValue !== translated) node.nodeValue = translated;
  });
  const elements = [];
  if (rootNode instanceof Element && rootNode.matches("[placeholder], [title], [aria-label]")) elements.push(rootNode);
  elements.push(...$$('[placeholder], [title], [aria-label]', rootNode));
  elements.forEach((element) => {
    if (element.closest('[translate="no"]')) return;
    let originals = state.originalAttributes.get(element);
    if (!originals) {
      originals = new Map();
      state.originalAttributes.set(element, originals);
    }
    ["placeholder", "title", "aria-label"].forEach((attribute) => {
      if (!element.hasAttribute(attribute)) return;
      if (!originals.has(attribute)) originals.set(attribute, element.getAttribute(attribute) || "");
      const translated = localizedString(originals.get(attribute));
      if (element.getAttribute(attribute) !== translated) element.setAttribute(attribute, translated);
    });
  });
  const language = state.language === "en" ? "en" : "zh-CN";
  if (document.documentElement.lang !== language) document.documentElement.lang = language;
}

function setSidebarToolLabel(selector, label) {
  const button = $(selector);
  if (!button) return;
  if (button.title !== label) button.title = label;
  if (button.getAttribute("aria-label") !== label) button.setAttribute("aria-label", label);
  const text = button.querySelector(".sidebar-tool-label");
  if (text && text.textContent !== label) text.textContent = label;
}

function renderLanguageButton() {
  setSidebarToolLabel("#language-button", state.language === "en" ? "中文" : "English");
}

const THEME_META = {
  light: { color: "#f4f7f2" },
  dark: { color: "#12150f" },
  blue: { color: "#eef3f8" },
  "blue-dark": { color: "#101820" },
  yellow: { color: "#f5efd9" },
  "yellow-dark": { color: "#191711" },
};
const isDarkTheme = (theme) => theme.endsWith("dark");

function themePaletteIndex(theme) {
  return THEME_PALETTES.findIndex(({ light, dark }) => theme === light || theme === dark);
}

function nextThemePalette(theme) {
  return THEME_PALETTES[(themePaletteIndex(theme) + 1) % THEME_PALETTES.length];
}

function syncReportAppearance(frame) {
  const { theme, glass } = state;
  frame.contentWindow?.postMessage({ type: "adr-report-theme", theme, glass }, "*");
}

function applyAppearance() {
  const { theme, glass } = state;
  document.documentElement.dataset.theme = theme;
  document.documentElement.dataset.glass = glass;
  document.documentElement.style.colorScheme = isDarkTheme(theme) ? "dark" : "light";
  $("meta[name='theme-color']")?.setAttribute("content", THEME_META[theme].color);
  // 两个按钮分别展示点击后切换到的明暗和色系。
  setSidebarToolLabel("#theme-button", isDarkTheme(theme) ? localeText("浅色模式", "Light mode") : localeText("深色模式", "Dark mode"));
  setSidebarToolLabel("#palette-button", localeText(...nextThemePalette(theme).label));
  setSidebarToolLabel("#glass-button", localeText("液态玻璃", "Liquid glass"));
  $("#glass-button").setAttribute("aria-pressed", String(glass === "on"));
  $$(".report-frame").forEach(syncReportAppearance);
}

function toggleTheme() {
  const { light, dark } = THEME_PALETTES[themePaletteIndex(state.theme)];
  state.theme = isDarkTheme(state.theme) ? light : dark;
  writeStoredValue("adr-modern-theme", state.theme);
  applyAppearance();
}

function togglePalette() {
  const { light, dark } = nextThemePalette(state.theme);
  state.theme = isDarkTheme(state.theme) ? dark : light;
  writeStoredValue("adr-modern-theme", state.theme);
  applyAppearance();
}

function toggleGlass() {
  state.glass = state.glass === "on" ? "off" : "on";
  writeStoredValue("adr-modern-glass", state.glass);
  applyAppearance();
}

function applyLocale(root = document) {
  applyPermissions(root);
  // Translate the original wording first, then remove decorative emoji from
  // the current rendering without changing the localization source cache.
  if (state.language === "en" || state.hasUsedEnglish) localizeRoot(root);
  else document.documentElement.lang = "zh-CN";
  stripEmojiFromRoot(root);
  renderLanguageButton();
  if (root === document) renderSidebarUser();
}

function localeText(chinese, english) {
  return state.language === "en" ? english : chinese;
}

function pageNumberLabel(page, pages) {
  return localeText(`第 ${page} / ${pages} 页`, `Page ${page} / ${pages}`);
}

function pagerCountLabel(total) {
  const count = formatNumber(total);
  return localeText(`共 ${count} 条`, `${count} item${total === 1 ? "" : "s"}`);
}

function reportCountLabel(count) {
  return state.language === "en" ? `${count} report${count === 1 ? "" : "s"}` : `${count} 份报告`;
}

function loadTranslations() {
  if (state.translationsLoaded) return Promise.resolve();
  if (state.translationsPromise) return state.translationsPromise;
  state.translationsPromise = Promise.allSettled([
    import(`/assets/app-en.js${frontendAssetQuery}`),
    api("/api/i18n", { method: "GET", credentials: "omit" }),
  ]).then(([modern, shared]) => {
    if (modern.status === "fulfilled") {
      state.modernTranslations = modern.value.MODERN_EN_TRANSLATIONS;
      state.dynamicTranslations = modern.value.DYNAMIC_EN_TRANSLATIONS;
    }
    if (shared.status === "fulfilled") {
      const items = shared.value?.items;
      const entries = items && typeof items === "object" ? Object.values(items) : [];
      state.translationIndex = new Map(entries
        .filter((entry) => entry && typeof entry.zh === "string" && typeof entry.en === "string")
        .map((entry) => [entry.zh, entry.en]));
    }
    rebuildTranslationLookup();
    state.translationsLoaded = modern.status === "fulfilled" && shared.status === "fulfilled";
  }).finally(() => { state.translationsPromise = null; });
  return state.translationsPromise;
}

async function toggleLanguage() {
  const nextLanguage = state.language === "en" ? "zh" : "en";
  const button = $("#language-button");
  if (nextLanguage === "en" && !state.translationsLoaded) {
    // Use both catalogues when available and retain whichever one loaded
    // if a request fails. Chinese screens never fetch English on their own.
    if (button) button.disabled = true;
    try {
      await loadTranslations();
    } finally {
      if (button) button.disabled = false;
    }
  }
  state.language = nextLanguage;
  if (nextLanguage === "en") state.hasUsedEnglish = true;
  writeStoredValue("adr-modern-language", state.language);
  renderNavigation();
  if (!state.auth?.authenticated) {
    showAuth(state.auth || { enabled: true, configured: false });
  } else {
    // Some controls are assembled from localeText() while rendering (for
    // example pagers). Re-render the active page so switching back to
    // Chinese cannot leave those dynamic English strings behind.
    await renderPage({ preserveScroll: true });
  }
  applyLocale(document);
  renderVersionStatus();
  updateConfigurationDirtyIndicator();
  applyAppearance();
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  }[character]));
}

function escapeAttribute(value) { return escapeHtml(value); }

function safeExternalUrl(value) {
  try {
    const url = new URL(String(value || ""));
    if (url.protocol !== "https:" && url.protocol !== "http:") return null;
    // Rendered paper links should use TLS; download/service URLs are handled
    // separately by the backend and keep their configured scheme.
    if (url.protocol === "http:") url.protocol = "https:";
    return url.href;
  } catch (_) {
    return null;
  }
}

// Constructing an ``Intl`` formatter is expensive, and tables, heat maps and
// cards used to build one per cell.  Keep one bundle per locale for the
// session; switching the language simply selects the other bundle.
const LOCALE_FORMATTERS = new Map();

function localeFormatters() {
  const locale = state.language === "en" ? "en-US" : "zh-CN";
  let cached = LOCALE_FORMATTERS.get(locale);
  if (!cached) {
    cached = {
      dateTime: new Intl.DateTimeFormat(locale, {
        year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
      }),
      number: new Intl.NumberFormat(locale),
      percent: new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 }),
      monthShort: new Intl.DateTimeFormat(locale, { month: "short" }),
    };
    LOCALE_FORMATTERS.set(locale, cached);
  }
  return cached;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value).replace("T", " ").slice(0, 19);
  return localeFormatters().dateTime.format(date);
}

function formatNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? localeFormatters().number.format(number) : "—";
}

function formatPercent(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${(number * 100).toFixed(1)}%` : "—";
}

function formatBytes(bytes) {
  const size = Number(bytes);
  if (!Number.isFinite(size) || size < 0) return "—";
  if (size >= 1048576) return `${(size / 1048576).toFixed(1)} MB`;
  if (size >= 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${Math.round(size)} B`;
}

function relativeLocalDateKey(offsetDays = 0) {
  // Date inputs represent an operator's local calendar day.  ISO timestamps
  // are UTC, so slicing ``toISOString()`` made "today" and "yesterday"
  // one day early for users east of UTC before their local morning.
  const date = new Date();
  date.setHours(12, 0, 0, 0);
  date.setDate(date.getDate() + Number(offsetDays || 0));
  return localDateKey(date);
}

function pageGroup(page) {
  return NAVIGATION.find((group) => group.pages.some(([id]) => id === page));
}

function configValue(key, fallback = "") {
  return state.draft.config[key] ?? state.settings?.config?.[key] ?? fallback;
}

function configurationDraft() {
  let revision = 0;
  const revisions = { config: new Map(), env: new Map() };
  const track = (scope) => new Proxy({}, {
    set(target, key, value) {
      revisions[scope].set(key, ++revision);
      return Reflect.set(target, key, value);
    },
    deleteProperty(target, key) {
      revisions[scope].set(key, ++revision);
      return Reflect.deleteProperty(target, key);
    },
  });
  return {
    config: track("config"), env: track("env"), clearEnv: new Set(), revisions,
    reloadLlmEdits: null, get revision() { return revision; },
  };
}

function resetConfigurationDraft() {
  state.draft = configurationDraft();
  state.configurationDirty = false;
  state.configurationBaseRevision = undefined;
  state.dirtyCardIds.clear();
  state.dirtyCardRevisions.clear();
  dirtyIndicatorCardCount = null;
}

function configurationSnapshot() {
  return {
    draft: JSON.parse(JSON.stringify({ config: state.draft.config, env: state.draft.env, clearEnv: [...state.draft.clearEnv] })),
    revision: state.configurationRevision,
    editRevision: state.draft.revision,
  };
}

function hasConfigurationDraft() {
  return Object.keys(state.draft.config).length > 0
    || Object.keys(state.draft.env).length > 0
    || state.draft.clearEnv.size > 0;
}

function hasUnsavedConfiguration() {
  return state.configurationDirty || hasConfigurationDraft();
}

// Typing in a settings form calls this on every keystroke, and the update
// queries the whole document for save hints.  The indicator only changes when
// the dirty flag itself (or the active language) changes.
let dirtyIndicatorState = null;
let dirtyIndicatorLanguage = null;
let dirtyIndicatorCardCount = null;

function updateSaveButtonLabel(button, dirty) {
  if (!button) return;
  button.textContent = button.classList.contains("is-busy")
    ? localeText("保存中…", "Saving…")
    : dirty
      ? localeText("保存所有更改 · 有未保存修改", "Save All Changes · Unsaved")
      : localeText("保存所有更改", "Save All Changes");
}

function setConfigurationOperation(operation) {
  state.configurationOperation = operation;
  const saveButton = $("#save-button");
  $("#reload-button").disabled = Boolean(operation);
  saveButton.disabled = Boolean(operation);
  saveButton.classList.toggle("is-busy", operation === "save");
  updateSaveButtonLabel(saveButton, hasUnsavedConfiguration());
}

function updateConfigurationDirtyIndicator() {
  const dirty = hasUnsavedConfiguration();
  if (dirtyIndicatorState === dirty && dirtyIndicatorLanguage === state.language
    && dirtyIndicatorCardCount === state.dirtyCardIds.size) return;
  dirtyIndicatorState = dirty;
  dirtyIndicatorLanguage = state.language;
  dirtyIndicatorCardCount = state.dirtyCardIds.size;
  const saveButton = $("#save-button");
  if (saveButton) {
    saveButton.classList.toggle("has-unsaved", dirty);
    updateSaveButtonLabel(saveButton, dirty);
  }
  const status = $("#file-status");
  if (status) {
    const message = !can("configure") ? localeText("只读访问", "Read-only access") : dirty
      ? localeText("配置有未保存修改", "Configuration has unsaved changes")
      : "";
    status.textContent = message;
    status.hidden = !message;
  }
  $$('[data-save-hint]').forEach((item) => {
    item.hidden = !dirty || !state.dirtyCardIds.has(item.closest('[data-card-id]')?.dataset.cardId);
  });
}

function markConfigurationDirty(origin = document.activeElement) {
  if (!state.configurationDirty) state.configurationBaseRevision = state.settings?.config_revision;
  state.configurationRevision += 1;
  const cardId = origin?.closest?.('[data-card-id]')?.dataset.cardId;
  if (cardId) {
    state.dirtyCardIds.add(cardId);
    state.dirtyCardRevisions.set(cardId, state.configurationRevision);
  }
  state.configurationDirty = true;
  updateConfigurationDirtyIndicator();
}

function envValue(key, fallback = "") {
  const value = state.draft.env[key] ?? state.settings?.env?.[key] ?? fallback;
  // The settings API represents unset optional environment values as "".
  // Use the control's default while preserving explicit zero/false values.
  return value === "" ? fallback : value;
}

function booleanValue(value, fallback = false) {
  // Environment values come from .env as strings.  In particular, the
  // string "false" must not render as a checked switch just because it is a
  // non-empty JavaScript value.  Blank optional env values retain each
  // control's documented default, matching the Streamlit collectors.
  if (value === undefined || value === null || value === "") return Boolean(fallback);
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0;
  return ["1", "true", "yes", "on"].includes(String(value).trim().toLowerCase());
}

function secretConfigured(key) {
  return Boolean(state.settings?.secrets?.[key]);
}

function arxivCategories() {
  const supplied = state.settings?.arxiv_categories;
  if (Array.isArray(supplied) && supplied.length) {
    return supplied
      .filter((item) => item && typeof item.code === "string")
      .map((item) => ({ code: item.code, label: String(item.label || item.code) }));
  }
  // The fallback keeps an already-loaded offline page usable while the
  // settings request is still pending.  Normal deployments receive the full
  // shared catalog from the backend above.
  return FALLBACK_ARXIV_CATEGORIES.map((code) => ({ code, label: code }));
}

function handleSessionExpired() {
  if (!state.auth?.authenticated || !state.auth?.enabled) return false;
  state.sessionGeneration += 1;
  state.auth = { ...state.auth, authenticated: false, capabilities: {} };
  clearTimers();
  state.renderToken += 1;
  state.pageRequestController?.abort();
  state.pageRequestController = null;
  state.reportActionAbortController?.abort();
  state.reportActionAbortController = null;
  clearReportHtmlCache();
  clearMcpSecret();
  closeLlmModelPicker();
  releasePrettySelectObservers($("#page-root"));
  $("#page-root").replaceChildren();
  state.settings = null;
  setConfigurationOperation(null);
  showAuth(state.auth);
  toast("会话已失效，请重新登录。", "error");
  return true;
}

async function api(path, options = {}) {
  if (state.auth?.authenticated && !can("configure") && !["GET", "HEAD"].includes((options.method || "GET").toUpperCase()) && !path.startsWith("/api/auth/")) {
    throw new Error(localeText("当前账户无权执行此操作。", "Your account cannot perform this action."));
  }
  const headers = { ...(options.headers || {}) };
  if (path === "/api/settings" && state.auth?.settings_authority) {
    headers["X-ADR-Settings-Authority"] = state.auth.settings_authority;
  }
  if (options.body && typeof options.body !== "string" && !(options.body instanceof Blob)) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.body);
  }
  const requestOptions = { credentials: "same-origin", ...options, headers };
  // Page-local reads are never useful after navigation.  Cancelling them
  // releases the browser connection and prevents a slow previous page from
  // competing with the page the operator has already opened.  Mutating
  // actions always provide a method/body and deliberately keep running.
  if (!requestOptions.signal && !requestOptions.method && !requestOptions.body) {
    requestOptions.signal = state.pageRequestController?.signal;
  }
  const generation = state.sessionGeneration;
  const assertCurrentRequest = () => {
    requestOptions.signal?.throwIfAborted();
    if (generation !== state.sessionGeneration) throw new DOMException("Session changed", "AbortError");
  };
  const response = await fetch(path, requestOptions).catch((error) => {
    assertCurrentRequest();
    throw error;
  });
  assertCurrentRequest();
  if (response.status === 204) return null;
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await response.json().catch(() => ({})) : await response.text();
  assertCurrentRequest();
  if (!response.ok) {
    const detail = typeof payload === "object" ? payload.detail : payload;
    const authRoute = /^\/api\/auth\/(?:login|register|setup|status)(?:\?|$)/.test(path);
    const sessionExpired = response.status === 401 && !authRoute && handleSessionExpired();
    const error = new Error(localizedString(detail || "请求未完成。"));
    error.status = response.status;
    error.sessionExpired = sessionExpired;
    error.payload = payload;
    throw error;
  }
  return payload;
}

function toast(text, type = "success") {
  const stack = $("#toast");
  if (!stack) return;
  // One shared node used to overwrite itself: a burst of polling errors could
  // hide a "saved" confirmation entirely.  Stack the newest few instead.
  const node = document.createElement("div");
  const failed = type === "error";
  node.className = `toast ${failed ? "error" : "success"}`;
  node.innerHTML = `<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${failed ? '<circle cx="12" cy="12" r="9"></circle><path d="M12 7v6m0 4h.01"></path>' : '<path d="m5 12 4 4L19 6"></path>'}</svg><span class="toast-message"></span>`;
  node.lastElementChild.textContent = localizedString(text);
  stack.appendChild(node);
  while (stack.children.length > 3) stack.firstElementChild?.remove();
  window.setTimeout(() => node.remove(), 4200);
}

function selectCopyText(node, preventScroll = false) {
  node.focus({ preventScroll });
  if (node instanceof HTMLInputElement || node instanceof HTMLTextAreaElement) {
    node.select();
    return;
  }
  const selection = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(node);
  selection.removeAllRanges();
  selection.addRange(range);
}

async function writeClipboardText(value, isCurrent) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch { /* Try copying the selection when the Clipboard API is blocked. */ }
  if (!isCurrent()) return false;

  const previousFocus = document.activeElement;
  const buffer = document.createElement("textarea");
  buffer.className = "clipboard-copy-buffer";
  buffer.readOnly = true;
  buffer.tabIndex = -1;
  buffer.value = value;
  // A textarea normalizes newlines. Write the original string to the event.
  buffer.addEventListener("copy", (event) => {
    if (!event.clipboardData) return;
    event.clipboardData.setData("text/plain", value);
    event.preventDefault();
  });
  document.body.append(buffer);
  try {
    selectCopyText(buffer, true);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    buffer.remove();
    previousFocus?.focus({ preventScroll: true });
  }
}

function isAbortError(error) {
  return error?.name === "AbortError";
}

function runLocalRefresh(promise) {
  Promise.resolve(promise).catch((error) => {
    if (!isAbortError(error) && !error.sessionExpired) toast(localizedError(error), "error");
  });
}

function beginLocalRequest(name) {
  const next = Number(state.localRequestVersions.get(name) || 0) + 1;
  state.localRequestVersions.set(name, next);
  return next;
}

function isCurrentLocalRequest(name, version) {
  return state.localRequestVersions.get(name) === version;
}

function replaceMarkupIfChanged(host, markup) {
  if (!host || host._adrMarkup === markup) return false;
  host.innerHTML = markup;
  host._adrMarkup = markup;
  return true;
}

function rememberMarkup(host, markup) {
  if (host) host._adrMarkup = markup;
}

function loadingSkeleton(message, kind = "rows", id = "") {
  const shape = kind === "chart"
    ? '<div class="skeleton-chart"><i></i><i></i><i></i><i></i><i></i><i></i><i></i></div>'
    : '<span class="skeleton-line"></span><span class="skeleton-line"></span><span class="skeleton-line"></span><span class="skeleton-line"></span>';
  return `<div${id ? ` id="${escapeAttribute(id)}"` : ""} class="loading loading-skeleton skeleton-${kind}"><span class="skeleton-status" role="status">${escapeHtml(localizedString(message))}</span><div class="skeleton-shapes" aria-hidden="true"><span class="skeleton-heading"></span>${shape}</div></div>`;
}

function beginFragmentRefresh(host, message) {
  if (!host) return false;
  const hasRenderedContent = Boolean(host.firstElementChild && !host.firstElementChild.classList.contains("loading"));
  host.classList.add("refresh-region");
  if (hasRenderedContent) {
    host.classList.add("is-refreshing");
    host.setAttribute("aria-busy", "true");
  } else {
    host.innerHTML = loadingSkeleton(message);
    applyLocale(host);
  }
  return hasRenderedContent;
}

function finishFragmentRefresh(host) {
  if (!host) return;
  host.classList.remove("is-refreshing");
  host.removeAttribute("aria-busy");
}

function clearTimers() {
  for (const timer of state.timers.values()) window.clearTimeout(timer);
  state.timers.clear();
}

function scheduleRefresh(key, callback, milliseconds = 5000) {
  if (state.auth?.enabled && !state.auth.authenticated) return;
  window.clearTimeout(state.timers.get(key));
  // An in-flight poll can finish after visibilitychange cleared the timers.
  // Do not let that response restart background polling in a hidden tab.
  if (document.hidden) {
    state.timers.delete(key);
    return;
  }
  state.timers.set(key, window.setTimeout(callback, milliseconds));
}

function setLocation() {
  const report = state.page === "reports" && state.reportViewerId ? `/${state.reportViewerId}` : "";
  const target = `${state.group}/${state.page}${report}`;
  if (window.location.hash.slice(1) !== target) window.history.replaceState(null, "", `#${target}`);
}

function readLocation() {
  const [group, page, reportId, extra] = window.location.hash.slice(1).split("/");
  const candidate = NAVIGATION.find((item) => item.id === group && item.pages.some(([id]) => id === page));
  if (candidate) {
    state.group = group;
    state.page = page;
    state.reportViewerId = page === "reports" && !extra && /^[A-Za-z0-9_-]{1,2048}$/.test(reportId || "")
      ? reportId
      : "";
  }
}

function setSidebarCollapsed(collapsed) {
  const app = $("#app");
  const toggle = $("#brand-toggle");
  const isCollapsed = Boolean(collapsed);
  app.classList.toggle("is-sidebar-collapsed", isCollapsed);
  const label = localeText(isCollapsed ? "展开侧边栏" : "折叠侧边栏", isCollapsed ? "Expand sidebar" : "Collapse sidebar");
  toggle.setAttribute("aria-expanded", String(!isCollapsed));
  toggle.setAttribute("aria-label", label);
  toggle.title = label;
  if (!isCollapsed && window.innerWidth <= 820) {
    requestAnimationFrame(() => centerActiveNavigationItem($("#group-navigation"), ".group-button.is-active"));
  }
}

function centerActiveNavigationItem(container, selector) {
  const active = $(selector, container);
  if (!active || container.scrollWidth <= container.clientWidth) return;
  const activeRect = active.getBoundingClientRect();
  const containerRect = container.getBoundingClientRect();
  container.scrollLeft += activeRect.left - containerRect.left - (container.clientWidth - activeRect.width) / 2;
}

let tabPositionFrame = 0;
function positionTabIndicator() {
  cancelAnimationFrame(tabPositionFrame);
  // Measure after navigation and page writes together. Reading offsets in
  // the click handler lays out the outgoing page immediately before removal.
  tabPositionFrame = requestAnimationFrame(() => {
    const tabs = $("#top-tabs");
    const track = $(".top-tabs-track", tabs);
    const active = $(".top-tab.is-active", tabs);
    const indicator = $(".top-tab-indicator", tabs);
    if (!track || !active || !indicator) return;
    const width = active.offsetWidth;
    const left = active.offsetLeft;
    if (!width || (indicator._target?.width === width && indicator._target?.left === left)) return;
    const previous = indicator._target ? indicator.getBoundingClientRect() : null;
    const previousLeft = previous ? previous.left - track.getBoundingClientRect().left : left;
    indicator._motion?.cancel();
    indicator.style.width = `${width}px`;
    indicator.style.transform = `translateX(${left}px)`;
    indicator._target = { width, left };
    track.classList.add("is-positioned");
    // A transform-only FLIP preserves the current visual position even when
    // a second click interrupts the glide, without animating layout width.
    if (previous && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
      indicator._motion = indicator.animate([
        { transform: `translateX(${previousLeft}px) scaleX(${previous.width / width})` },
        { transform: `translateX(${left}px) scaleX(1)` },
      ], { duration: 220, easing: "cubic-bezier(.22, 1, .36, 1)" });
    }
  });
}

const GUEST_PAGES = new Set(["reports", "favorites", "paper_search", "analytics", "accounts"]);
const ACCOUNT_ROLES = ["guest", "user", "advanced"];

function can(capability) {
  // A missing capability never upgrades a legacy or incomplete response.
  return state.auth?.capabilities?.[capability] === true;
}

function accountRole() { return state.auth?.role || "guest"; }

function accountRoleLabel(role) {
  return ({ owner: "管理员", advanced: "高级用户", user: "普通用户", guest: "访客" })[role] || "访客";
}

function canVisitPage(page) {
  if (page === "mcp") {
    return state.auth?.enabled === true && state.auth.authenticated === true
      && Boolean(state.auth.username) && can("configure");
  }
  return can("configure") || GUEST_PAGES.has(page);
}

function ensureAllowedPage() {
  if (!canVisitPage(state.page)) {
    state.group = "content";
    state.page = "reports";
  }
}

function renderSidebarUser() {
  const avatar = $("#sidebar-user-avatar");
  const nameNode = $("#sidebar-user-name");
  const roleNode = $("#sidebar-user-role");
  if (!avatar || !nameNode || !roleNode) return;
  const auth = state.auth || {};
  const hasAccount = Boolean(auth.enabled && auth.username);
  const displayName = hasAccount ? String(auth.username) : localeText("本地模式", "Local mode");
  const roleText = hasAccount
    ? localizedString(accountRoleLabel(accountRole()))
    : localeText("免登录内网", "Trusted intranet");
  avatar.textContent = (displayName.trim().charAt(0) || "A").toUpperCase();
  nameNode.textContent = displayName;
  nameNode.title = displayName;
  roleNode.textContent = roleText;
}

function applyPermissions(root = document) {
  const configurable = can("configure");
  $("#save-button").hidden = !configurable;
  $("#reload-button").hidden = !configurable;
  $("#restart-worker-button").hidden = !configurable;
  const configActions = $(".configuration-actions");
  if (configActions) configActions.hidden = !configurable;
  if (!can("manage_env")) {
    $$('[data-scope="env"], [data-webdav], [data-test-notification], [data-test-mineru], [data-test-third], [data-test-zotero]', root).forEach((control) => { if (!control.disabled) control.disabled = true; });
    // This configuration derives environment credentials, so even model names
    // and provider selections share the stronger permission boundary.
    if (state.page === "api") $$('input, select, textarea, button', $("#page-root")).forEach((control) => { if (!control.disabled) control.disabled = true; });
  }
  if (!can("configure")) $$('[data-field]', root).forEach((control) => { if (!control.disabled) control.disabled = true; });
}

function visiblePages(group) {
  return group.pages.filter(([id]) => canVisitPage(id) && (id !== "zotero" || secretConfigured("ZOTERO_API_KEY")));
}

function renderNavigation() {
  ensureAllowedPage();
  if (state.page === "zotero" && !secretConfigured("ZOTERO_API_KEY")) {
    state.group = "configuration";
    state.page = "api";
    setLocation();
  }
  const navigation = $("#group-navigation");
  const groups = NAVIGATION.filter((group) => visiblePages(group).length);
  const groupKey = groups.map((group) => group.id).join(",");
  if (navigation.dataset.groups !== groupKey) {
    navigation.dataset.groups = groupKey;
    navigation.innerHTML = groups.map((group) => `
    <button class="group-button ${group.id === state.group ? "is-active" : ""}" data-group="${group.id}" title="${escapeHtml(group.label)}">
      <span class="group-icon">${navigationIcon(group.id)}</span>
      <span>${escapeHtml(group.label)}</span>
    </button>
    `).join("");
  }
  $$("[data-group]", navigation).forEach((button) => button.classList.toggle("is-active", button.dataset.group === state.group));
  const current = pageGroup(state.page) || NAVIGATION[0];
  const tabs = $("#top-tabs");
  const pages = visiblePages(current);
  const pageKey = pages.map(([id]) => id).join(",");
  if (tabs.dataset.pages !== pageKey) {
    tabs.dataset.pages = pageKey;
    tabs.innerHTML = `<div class="top-tabs-track"><span class="top-tab-indicator" aria-hidden="true"></span>${pages.map(([id, label]) => `
      <button class="top-tab" id="tab-${id}" data-page="${id}" role="tab" aria-controls="page-root">${escapeHtml(label)}</button>
    `).join("")}</div>`;
  }
  $$("[data-page]", tabs).forEach((button) => {
    const selected = button.dataset.page === state.page;
    button.classList.toggle("is-active", selected);
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
  });
  $("#page-root").setAttribute("aria-labelledby", `tab-${state.page}`);
  navigation.onclick = (event) => {
    const button = event.target.closest("[data-group]");
    if (!button) return;
    if (window.innerWidth <= 820) setSidebarCollapsed(true);
    if (button.dataset.group === state.group) return;
    const group = NAVIGATION.find((item) => item.id === button.dataset.group);
    state.group = group.id;
    state.page = visiblePages(group)[0][0];
    renderNavigation();
    renderPage();
  };
  tabs.onclick = (event) => {
    const button = event.target.closest("[data-page]");
    if (!button || button.dataset.page === state.page) return;
    state.page = button.dataset.page;
    state.group = pageGroup(state.page).id;
    renderNavigation();
    renderPage();
  };
  tabs.onkeydown = (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const buttons = $$("[data-page]", tabs);
    const currentIndex = buttons.indexOf(event.target);
    if (currentIndex < 0) return;
    event.preventDefault();
    const index = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
      : (currentIndex + (event.key === "ArrowRight" ? 1 : -1) + buttons.length) % buttons.length;
    buttons[index].focus({ preventScroll: true });
    buttons[index].click();
  };
  applyLocale(navigation);
  applyLocale($("#top-tabs"));
  positionTabIndicator();
  window.requestAnimationFrame(() => {
    if (window.innerWidth > 820) return;
    centerActiveNavigationItem(navigation, ".group-button.is-active");
    centerActiveNavigationItem($("#top-tabs"), ".top-tab.is-active");
  });
}

function pageHeader(actions = "") {
  const { title = "", description } = PAGE_HEADERS[state.page] || {};
  return `<header class="page-header${actions ? " has-actions" : ""}">
    <h1>${escapeHtml(title)}</h1>${description ? `<p class="page-description">${escapeHtml(description)}</p>` : ""}${actions}
  </header>`;
}

function section(title, body, options = {}) {
  const cardId = `${state.page}:${options.id || title}`;
  const configurationHint = options.saveHint === false
    || (pageGroup(state.page)?.id !== "configuration" && options.saveHint !== true)
    ? ""
    : `<p class="save-hint" data-save-hint ${state.dirtyCardIds.has(cardId) ? "" : "hidden"}>有未保存修改</p>`;
  const headingExtra = options.actions
    ? `<div class="section-heading-actions">${options.actions}</div>`
    : (options.toggle || (options.hint ? `<p>${escapeHtml(options.hint)}</p>` : ""));
  const headingClass = options.actions ? " has-actions" : options.toggle ? " has-toggle" : "";
  return `<section class="section-card ${options.className || ""}" data-card-id="${escapeAttribute(cardId)}"><div class="section-heading${headingClass}"><h2>${escapeHtml(title)}</h2>${headingExtra}</div>${body}${configurationHint}</section>`;
}

function divider() { return '<div class="section-divider"></div>'; }

function defaultSecretPlaceholder(key, placeholder = "") {
  if (placeholder) return placeholder;
  const name = String(key || "").toUpperCase();
  if (name.includes("WEBHOOK") || name.endsWith("_URL")) return "请输入 Webhook URL";
  if (name.includes("API_KEY")) return "请输入 API Key";
  if (name.includes("PASSWORD") || name.includes("PASSWD")) return "请输入密码";
  if (name.includes("TOKEN")) return "请输入 Token";
  if (name.includes("SECRET")) return "请输入签名密钥";
  return "请输入内容";
}

function toggleField(label, attributes, { compact = false, hint = "", controls = "", panelId = "" } = {}) {
  const target = controls ? ` aria-controls="${escapeAttribute(controls)}"` : "";
  const panel = panelId ? ` id="${escapeAttribute(panelId)}" hidden` : "";
  if (compact) {
    const name = escapeAttribute(label);
    return `<label class="toggle-field compact-toggle"${panel}><input type="checkbox" ${attributes}${target} aria-label="${name}" title="${name}"/><i aria-hidden="true"></i></label>`;
  }
  return `<label class="toggle-field"${panel}><span>${escapeHtml(label)}${hint}</span><input type="checkbox" ${attributes}${target}/><i aria-hidden="true"></i></label>`;
}

function field(options) {
  const {
    label, key, type = "text", scope = "config", fallback = "", help = "", min, max, step,
    // Page renderers historically use ``choices``.  Accept ``options`` as
    // well so the shared control remains clear for future callers rather
    // than silently rendering an empty select element.
    choices: suppliedChoices, options: optionChoices,
    placeholder = "", rows = 4, required = false, compact = false, controls = "", panelId = "",
  } = options;
  const choices = Array.isArray(suppliedChoices)
    ? suppliedChoices
    : (Array.isArray(optionChoices) ? optionChoices : []);
  const value = scope === "env" ? envValue(key, fallback) : configValue(key, fallback);
  const data = `data-field="${escapeAttribute(key)}" data-scope="${scope}" ${!can("configure") || (scope === "env" && !can("manage_env")) ? "disabled" : ""}`;
  const hint = help ? `<span class="field-help">${escapeHtml(help)}</span>` : "";
  if (type === "checkbox") {
    return toggleField(label, `${data} ${booleanValue(value, fallback) ? "checked" : ""}`, { compact, hint, controls, panelId });
  }
  if (type === "textarea" || type === "lines") {
    const transform = type === "lines" ? ' data-transform="lines"' : "";
    const text = Array.isArray(value) ? value.join("\n") : String(value ?? "");
    return `<label class="form-field"><span>${escapeHtml(label)}${hint}</span><textarea ${data}${transform} rows="${rows}" placeholder="${escapeAttribute(placeholder)}">${escapeHtml(text)}</textarea></label>`;
  }
  if (type === "select" || type === "multiselect") {
    const multiple = type === "multiselect" ? " multiple" : "";
    const current = Array.isArray(value) ? value.map(String) : [String(value ?? "")];
    return `<label class="form-field"><span>${escapeHtml(label)}${hint}</span><select ${data}${multiple}>${choices.map((choice) => {
      const item = typeof choice === "object" ? choice : { value: choice, label: choice };
      return `<option value="${escapeAttribute(item.value)}" ${current.includes(String(item.value)) ? "selected" : ""}>${escapeHtml(item.label)}</option>`;
    }).join("")}</select></label>`;
  }
  if (type === "secret") {
    const configured = secretConfigured(key);
    const emptySecretPlaceholder = defaultSecretPlaceholder(key, placeholder);
    return `<label class="form-field"><span>${escapeHtml(label)}${hint}</span><input type="password" ${data} data-secret="1" autocomplete="new-password" placeholder="${configured ? "已配置；留空则保持不变" : emptySecretPlaceholder}" /></label>`;
  }
  if (type === "range") {
    const rangeKey = `${scope}:${key}`;
    return `<label class="form-field range-field"><span class="range-heading"><span>${escapeHtml(label)}${hint}</span><output data-range-output="${escapeAttribute(rangeKey)}">${escapeHtml(value)}</output></span><input type="range" ${data} data-range-key="${escapeAttribute(rangeKey)}" min="${min ?? ""}" max="${max ?? ""}" step="${step ?? "1"}" value="${escapeAttribute(value)}" /></label>`;
  }
  const numeric = type === "number" || type === "range";
  const attrs = `${numeric ? ` min="${min ?? ""}" max="${max ?? ""}" step="${step ?? "1"}"` : ""}${required ? " required" : ""}`;
  return `<label class="form-field"><span>${escapeHtml(label)}${hint}</span><input type="${type === "range" ? "range" : type}" ${data}${attrs} value="${escapeAttribute(value)}" placeholder="${escapeAttribute(placeholder)}" /></label>`;
}

function updateRangeFill(element) {
  const min = element.min === "" ? 0 : Number(element.min);
  const max = element.max === "" ? 100 : Number(element.max);
  const value = Number(element.value);
  const ratio = Number.isFinite(min) && Number.isFinite(max) && max > min && Number.isFinite(value)
    ? (value - min) / (max - min)
    : 0;
  const percent = Math.min(100, Math.max(0, Math.round(ratio * 100)));
  element.style.setProperty("--range-fill", `${percent}%`);
}

function bindFields(root = document) {
  $$("[data-field]", root).forEach((element) => {
    const eventName = element.type === "checkbox" || element.tagName === "SELECT" ? "change" : "input";
    if (element.type === "range") updateRangeFill(element);
    element.addEventListener(eventName, () => {
      const scope = element.dataset.scope || "config";
      if (!can("configure") || (scope === "env" && !can("manage_env"))) return;
      const key = element.dataset.field;
      let value;
      if (element.type === "checkbox") value = element.checked;
      else if (element.multiple) value = Array.from(element.selectedOptions).map((item) => item.value);
      else if (element.type === "number" || element.type === "range") value = element.value === "" ? 0 : Number(element.value);
      else value = element.value;
      if (scope === "env" && /(?:^|_)API_KEY$/.test(key)) {
        // Only API keys have whitespace-free edges; passwords may contain spaces.
        value = String(value).trim();
        if (element.value !== value) {
          const leading = element.value.length - element.value.trimStart().length;
          const start = element.selectionStart, end = element.selectionEnd;
          element.value = value;
          if (start !== null && end !== null) element.setSelectionRange(Math.max(0, start - leading), Math.max(0, end - leading));
        }
      }
      if (element.dataset.transform === "lines") value = String(value).split(/\r?\n/).map((item) => item.trim()).filter(Boolean);
      if (scope === "env") {
        if (element.dataset.secret && !value) delete state.draft.env[key];
        else state.draft.env[key] = value;
      } else {
        state.draft.config[key] = value;
      }
      markConfigurationDirty(element);
      if (element.type === "range") {
        const output = $$('[data-range-output]', root)
          .find((item) => item.dataset.rangeOutput === element.dataset.rangeKey);
        // ``HTMLOutputElement.value`` is not rendered consistently by all
        // engines.  Updating the text node keeps the value visible in the
        // browser as the slider moves.
        if (output) output.textContent = element.value;
        updateRangeFill(element);
      }
    });
  });
}

/* ============================ 美化单选下拉框 ============================
 * 原生 <select> 保留在 DOM 中：取值、表单校验、data-field 绑定与 change
 * 事件全部维持原契约；视觉上换成与 arXiv 分类选择器一致的 details 面板。
 * 动态重写选项（innerHTML / insertAdjacentHTML）由 MutationObserver 同步；
 * 直接给 select.value 赋值的少数路径需要手动调用 refreshPrettySelect。 */
let listboxSequence = 0;
const TABLE_ACTION_ICON = '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>';

// A table can scroll without clipping its controls. Popovers stay in the
// original DOM (and retain delegated events) while painting above the scroller.
function bindTableDropdown(dropdown, panel) {
  if (!dropdown.closest(".table-wrap, #proxy-scope-editor") || !panel.showPopover || dropdown._syncTableDropdown) return;
  panel.setAttribute("popover", "manual");
  panel.classList.add("table-dropdown-panel");
  const summary = $("summary", dropdown);
  let listening = false;
  let anchor;
  const close = () => { dropdown.open = false; sync(); };
  const scroll = (event) => {
    if (panel.contains(event.target)) return;
    const rect = summary.getBoundingClientRect();
    if (rect.left !== anchor.left || rect.top !== anchor.top) close();
  };
  const sync = () => {
    if (dropdown.open && dropdown.isConnected) {
      if (!panel.matches(":popover-open")) panel.showPopover();
      const rect = summary.getBoundingClientRect();
      anchor = rect;
      const width = Math.min(Math.max(rect.width, 190), window.innerWidth - 24);
      const below = window.innerHeight - rect.bottom - 18;
      const above = rect.top - 18;
      const upward = below < Math.min(panel.scrollHeight, 160) && above > below;
      panel.style.width = `${width}px`;
      panel.style.maxHeight = `${Math.max(48, Math.min(280, upward ? above : below))}px`;
      panel.style.left = `${Math.max(12, Math.min(dropdown.classList.contains("table-action-menu") ? rect.right - width : rect.left, window.innerWidth - width - 12))}px`;
      panel.style.top = `${Math.max(12, upward ? rect.top - panel.offsetHeight - 6 : rect.bottom + 6)}px`;
      if (!listening) {
        window.addEventListener("scroll", scroll, true);
        window.addEventListener("resize", close);
        listening = true;
      }
    } else {
      if (panel.matches(":popover-open")) panel.hidePopover();
      window.removeEventListener("scroll", scroll, true);
      window.removeEventListener("resize", close);
      listening = false;
    }
  };
  dropdown._syncTableDropdown = sync;
  dropdown._releaseTableDropdown = close;
  dropdown.addEventListener("toggle", sync);
}

function bindTableActionMenus(host, isBusy) {
  host.addEventListener("toggle", (event) => {
    const menu = event.target;
    if (!menu.matches?.(".table-action-menu")) return;
    if (isBusy()) menu.open = false;
    const summary = $("summary", menu);
    summary.setAttribute("aria-expanded", String(menu.open));
    if (!menu.open) return;
    $$(".table-action-menu[open]", host).forEach((other) => {
      if (other !== menu) other.open = false;
    });
    if (menu._syncTableDropdown) {
      menu._syncTableDropdown();
    } else {
      const rect = summary.getBoundingClientRect();
      const height = $(".table-action-options", menu).scrollHeight;
      menu.classList.toggle("opens-upward", window.innerHeight - rect.bottom < height && rect.top > height);
    }
  }, true);
  host.addEventListener("focusout", (event) => {
    const menu = event.target.closest?.(".table-action-menu");
    if (menu && !menu.contains(event.relatedTarget)) menu.open = false;
  });
  host.addEventListener("keydown", (event) => {
    const menu = event.target.closest?.(".table-action-menu");
    if (!menu) return;
    if (event.key === "Escape" && menu.open) {
      event.preventDefault();
      menu.open = false;
      $("summary", menu).focus({ preventScroll: true });
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) || isBusy()) return;
    event.preventDefault();
    menu.open = true;
    menu._syncTableDropdown?.();
    const items = $$("button:not(:disabled), a[href]", menu);
    const index = items.indexOf(document.activeElement);
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
      : Math.max(0, Math.min(items.length - 1, index + (event.key === "ArrowUp" ? -1 : 1)));
    items[next]?.focus({ preventScroll: true });
  });
}

function bindListboxDropdown(dropdown, { populate = () => {}, disabled = () => false } = {}) {
  if (!dropdown || dropdown._listboxReady) return;
  dropdown._listboxReady = true;
  const summary = $("summary", dropdown);
  const listbox = $('[role="listbox"]', dropdown);
  const id = `adr-listbox-${++listboxSequence}`;
  summary.id ||= `${id}-control`;
  listbox.id ||= id;
  summary.setAttribute("role", "combobox");
  summary.setAttribute("aria-haspopup", "listbox");
  summary.setAttribute("aria-controls", listbox.id);
  const label = dropdown.closest(".form-field, .report-select-field, .log-select-field")?.querySelector(":scope > span");
  if (label) {
    label.id ||= `${id}-label`;
    summary.setAttribute("aria-labelledby", label.id);
    listbox.setAttribute("aria-labelledby", label.id);
  } else {
    listbox.setAttribute("aria-labelledby", summary.id);
  }
  const sync = () => {
    if (disabled()) dropdown.open = false;
    summary.tabIndex = disabled() ? -1 : 0;
    summary.setAttribute("aria-disabled", String(disabled()));
    summary.setAttribute("aria-expanded", String(dropdown.open));
    dropdown._syncTableDropdown?.();
  };
  dropdown._syncListboxState = sync;
  const close = (restoreFocus = false) => {
    dropdown.open = false;
    sync();
    if (restoreFocus && summary.isConnected && !disabled()) summary.focus({ preventScroll: true });
  };
  dropdown.addEventListener("toggle", () => {
    if (dropdown.open && !disabled()) populate();
    sync();
  });
  dropdown.addEventListener("focusout", (event) => {
    if (!dropdown.contains(event.relatedTarget)) close();
  });
  dropdown.addEventListener("click", (event) => {
    if (disabled()) { event.preventDefault(); close(); return; }
    if (event.target.closest?.('[role="option"]')) close(true);
  });
  dropdown.addEventListener("keydown", (event) => {
    if (disabled() || event.ctrlKey || event.metaKey || event.altKey) return;
    const key = event.key;
    if (key === "Escape" && dropdown.open) {
      event.preventDefault(); close(true); return;
    }
    if (key === "Tab") { close(dropdown.open); return; }
    const fromSummary = summary.contains(event.target);
    const activate = key === "Enter" || key === " ";
    if (activate && !fromSummary) {
      const option = event.target.closest?.('[role="option"]');
      if (option && !option.disabled) {
        event.preventDefault();
        close(true);
        option.click();
      }
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(key) && !(activate && fromSummary)) return;
    event.preventDefault();
    dropdown.open = true;
    // Reports and logs populate their options only when opened, including
    // when the first interaction is a key rather than a pointer click.
    populate();
    sync();
    const options = $$('[role="option"]:not(:disabled):not([hidden])', listbox);
    if (!options.length) return;
    const active = options.indexOf(document.activeElement);
    const selected = options.findIndex((option) => option.getAttribute("aria-selected") === "true");
    let index = active;
    if (key === "Home") index = 0;
    else if (key === "End") index = options.length - 1;
    else if (active < 0) index = selected >= 0 ? selected : key === "ArrowUp" ? options.length - 1 : 0;
    else if (key === "ArrowDown") index = Math.min(options.length - 1, active + 1);
    else if (key === "ArrowUp") index = Math.max(0, active - 1);
    options[index].focus({ preventScroll: true });
    options[index].scrollIntoView({ block: "nearest" });
  });
  sync();
}

function refreshPrettySelect(select) {
  const wrapper = select.closest?.(".pretty-select");
  if (!wrapper) return;
  const dropdown = $(".pretty-select-dropdown", wrapper);
  const optionsHost = $(".pretty-select-options", dropdown);
  const options = Array.from(select.options);
  // Cache the rendered wording: applyLocale also translates native options,
  // which must not make an unchanged list rebuild on its next refresh.
  const labels = options.map((option) => option.closest('[translate="no"]') ? option.label : localizedString(option.label));
  const selectedIndex = select.selectedIndex;
  const focusedIndex = dropdown.contains(document.activeElement) ? document.activeElement.dataset.prettyIndex : undefined;
  const selectedLabel = $("summary > span", dropdown);
  const label = selectedIndex >= 0 ? labels[selectedIndex] : "—";
  const labelChanged = selectedLabel.textContent !== label;
  if (labelChanged) selectedLabel.textContent = label;
  // User-defined names and model IDs are data, including when they contain
  // words that also appear in the interface translation catalogue.
  if (selectedIndex >= 0 && options[selectedIndex].closest('[translate="no"]')) selectedLabel.setAttribute("translate", "no");
  else selectedLabel.removeAttribute("translate");
  // Provider/role updates can refresh the same control several times. Keep
  // unchanged option nodes and focus instead of rebuilding a closed list.
  const markup = options.map((option, index) => {
    const disabled = option.disabled || option.closest("optgroup")?.disabled;
    return `<button type="button" role="option" tabindex="-1" data-pretty-index="${index}" aria-selected="${index === selectedIndex ? "true" : "false"}" class="${index === selectedIndex ? "is-selected" : ""}" ${option.closest('[translate="no"]') ? 'translate="no"' : ""} ${disabled ? "disabled" : ""} ${option.hidden ? "hidden" : ""}>${escapeHtml(labels[index])}</button>`;
  }).join("");
  const optionsChanged = optionsHost._sourceMarkup !== markup;
  if (optionsChanged) {
    optionsHost.innerHTML = markup;
    optionsHost._sourceMarkup = markup;
  }
  wrapper.classList.toggle("is-disabled", Boolean(select.disabled));
  if (select.disabled) dropdown.open = false;
  dropdown._syncListboxState?.();
  if (optionsChanged && dropdown.open && focusedIndex !== undefined) {
    const focused = $(`[data-pretty-index="${focusedIndex}"]:not(:disabled):not([hidden])`, optionsHost);
    (focused || $("summary", dropdown)).focus({ preventScroll: true });
  }
  if (labelChanged || optionsChanged || wrapper._language !== state.language) {
    applyLocale(wrapper);
    wrapper._language = state.language;
  }
}

function decorateSelect(select) {
  if (select.dataset.prettyReady) {
    refreshPrettySelect(select);
    return;
  }
  select.dataset.prettyReady = "1";
  select.classList.add("pretty-select-native");
  select.tabIndex = -1;
  select.setAttribute("aria-hidden", "true");
  // 包装器必须是 <div>：<span> 会命中 .form-field > span 的 flex 规则，
  // 让内部 details 收缩成内容宽度而不是撑满表单栅格。
  const wrapper = document.createElement("div");
  wrapper.className = "pretty-select";
  select.parentNode.insertBefore(wrapper, select);
  wrapper.appendChild(select);
  const dropdown = document.createElement("details");
  dropdown.className = "pretty-select-dropdown";
  dropdown.innerHTML = `<summary><span></span><i class="dropdown-chevron" aria-hidden="true"></i></summary><div class="pretty-select-options" role="listbox"></div>`;
  wrapper.appendChild(dropdown);
  const optionsHost = $(".pretty-select-options", dropdown);
  bindTableDropdown(dropdown, optionsHost);
  bindListboxDropdown(dropdown, { disabled: () => select.disabled });
  select.addEventListener("focus", () => {
    if (!select.disabled) $("summary", dropdown).focus({ preventScroll: true });
  });
  dropdown.addEventListener("toggle", () => {
    if (select.disabled) dropdown.open = false;
    if (!dropdown.open) {
      dropdown.classList.remove("opens-upward");
      optionsHost.style.maxHeight = "";
      return;
    }
    if (dropdown._syncTableDropdown) { dropdown._syncTableDropdown(); return; }
    optionsHost.style.maxHeight = "";
    const summaryRect = $("summary", dropdown).getBoundingClientRect();
    const desiredHeight = Math.min(246, Math.max(optionsHost.scrollHeight, optionsHost.children.length * 40));
    const spaceBelow = window.innerHeight - summaryRect.bottom - 12;
    const spaceAbove = summaryRect.top - 12;
    const openUpward = spaceBelow < Math.min(desiredHeight, 160) && spaceAbove > spaceBelow;
    dropdown.classList.toggle("opens-upward", openUpward);
    const availableHeight = Math.max(120, openUpward ? spaceAbove : spaceBelow);
    optionsHost.style.maxHeight = `${Math.min(246, availableHeight)}px`;
    const selected = optionsHost.contains(document.activeElement) ? document.activeElement : $("[aria-selected='true']", optionsHost);
    if (selected) {
      optionsHost.scrollTop = Math.max(0, selected.offsetTop - (optionsHost.clientHeight - selected.offsetHeight) / 2);
    }
  });
  // 选项列表整体重写，因此用事件委托而不是每个选项按钮各绑一个监听器。
  optionsHost.addEventListener("click", (event) => {
    const button = event.target?.closest?.("button[data-pretty-index]");
    if (!button || !optionsHost.contains(button) || button.disabled || select.disabled) return;
    dropdown.open = false;
    $("summary", dropdown).focus({ preventScroll: true });
    select.selectedIndex = Number(button.dataset.prettyIndex);
    select.dispatchEvent(new Event("change", { bubbles: true }));
    refreshPrettySelect(select);
  });
  // 选项被脚本整体重写时（例如服务商预设、模板列表刷新）保持面板同步。
  const observer = new MutationObserver(() => refreshPrettySelect(select));
  observer.observe(select, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled", "hidden", "selected", "label"] });
  select._prettyObserver = observer;
  refreshPrettySelect(select);
}

function decorateNativeSelects(root = document) {
  $$("select:not([multiple]):not(.pretty-select-native)", root).forEach(decorateSelect);
  $$(".table-action-menu", root).forEach((menu) => bindTableDropdown(menu, $(".table-action-options", menu)));
}

function releasePrettySelectObservers(root = document) {
  // The page's selects are about to be discarded.  Detaching their observers
  // keeps the intent explicit instead of relying on the DOM replacement to
  // make the whole select/observer cycle unreachable.
  $$("select.pretty-select-native", root).forEach((select) => {
    select._prettyObserver?.disconnect?.();
    delete select._prettyObserver;
  });
  $$(".pretty-select-dropdown, .table-action-menu, .tag-select-dropdown", root).forEach((dropdown) => dropdown._releaseTableDropdown?.());
}

function tableId(key) { return `${state.page}:${key}`; }

const PAGE_SIZES = [5, 10, 20];
const DEFAULT_PAGE_SIZE = PAGE_SIZES[0];
const NAVIGATION_ARROWS = Object.freeze({
  previous: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 12H5m7-7-7 7 7 7"></path></svg>',
  next: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14m-7-7 7 7-7 7"></path></svg>',
});

function tableScroll(content) {
  return `<div class="table-scroll" tabindex="0" role="region" aria-label="${escapeAttribute(localeText("表格，可横向滚动", "Table, scroll horizontally"))}">${content}</div>`;
}

function pageSizeControl(size) {
  const label = escapeHtml(localeText("每页", "Rows per page"));
  const buttons = PAGE_SIZES.map((value) => {
    const active = value === size;
    return `<button type="button" class="segmented-button${active ? " is-active" : ""}" data-page-size="${value}" aria-pressed="${active}">${value}</button>`;
  }).join("");
  return `<div class="page-size-control" role="group" aria-label="${label}"><span aria-hidden="true">${label}</span><div class="segmented-control">${buttons}</div></div>`;
}

function bindPageSize(host, changeSize) {
  $(".page-size-control", host)?.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-page-size]");
    if (!button || button.getAttribute("aria-pressed") === "true") return;
    const size = Number(button.dataset.pageSize);
    const restoreFocus = document.activeElement === button;
    await changeSize(size);
    if (restoreFocus && document.activeElement === document.body) {
      $(`[data-page-size="${size}"][aria-pressed="true"]`, host)?.focus({ preventScroll: true });
    }
  });
}

function pagerMarkup({ position, detail, previous, next, size, table }) {
  const controls = [
    ["previous", localeText("上一页", "Previous"), previous],
    ["next", localeText("下一页", "Next"), next],
  ];
  const arrows = controls.map(([direction, name, { attribute, value, disabled }]) => {
    const label = escapeAttribute(name);
    return `<button type="button" class="pager-arrow" ${attribute}="${escapeAttribute(value)}" aria-label="${label}" title="${label}" ${disabled ? "disabled" : ""}>${NAVIGATION_ARROWS[direction]}</button>`;
  }).join("");
  return `<div class="pager"${table ? ` data-table-size="${escapeAttribute(table)}"` : ""}>
    ${size ? pageSizeControl(size) : ""}
    <div class="pager-navigation">
      <span class="pager-summary"><strong>${escapeHtml(position)}</strong> <span aria-hidden="true">·</span> <span>${escapeHtml(detail)}</span></span>
      <div class="pager-arrows">${arrows}</div>
    </div>
  </div>`;
}

function localPager(id, entry, pages, total) {
  return pagerMarkup({
    size: entry.size, table: id,
    position: pageNumberLabel(entry.page + 1, pages), detail: pagerCountLabel(total),
    previous: { attribute: "data-table-prev", value: id, disabled: entry.page === 0 },
    next: { attribute: "data-table-next", value: id, disabled: entry.page >= pages - 1 },
  });
}

function tableMarkup(columns, rows, { empty = "暂无数据", trailingRows = "", pager = "" } = {}) {
  const head = columns.map((column) => `<th>${escapeHtml(column.label)}</th>`).join("");
  const body = rows.length ? rows.map((row) => `<tr>${columns.map((column) => `<td><span class="table-cell-label">${escapeHtml(column.label)}</span>${column.html ? column.html(row) : escapeHtml(column.value ? column.value(row) : row[column.key] ?? "—")}</td>`).join("")}</tr>`).join("") : `<tr><td class="empty-cell" colspan="${columns.length}">${escapeHtml(empty)}</td></tr>`;
  return `<div class="table-wrap">${tableScroll(`<table><thead><tr>${head}</tr></thead><tbody>${body}${trailingRows}</tbody></table>`)}${pager}</div>`;
}

function pagedTableMarkup(id, columns, rows, options = {}) {
  const entry = state.tables[id] || { size: DEFAULT_PAGE_SIZE, page: 0 };
  state.tables[id] = entry;
  const size = entry.size;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  entry.page = Math.min(entry.page, pages - 1);
  const visible = rows.slice(entry.page * size, (entry.page + 1) * size);
  // An empty collection has nothing to page through.  Leaving the disabled
  // page controls below an empty-state message made maintenance and
  // diagnostic cards look like unfinished forms rather than a clear empty
  // result.  Keep headers when they provide context, but show paging only
  // once there are real rows to inspect.
  const pager = rows.length ? localPager(id, entry, pages, rows.length) : "";
  return tableMarkup(columns, visible, { ...options, pager });
}

function pagedTable(key, columns, rows, options = {}) {
  const id = tableId(key);
  state.pagedRenderers.set(id, () => pagedTableMarkup(id, columns, rows, options));
  return `<div data-paged-host="${escapeAttribute(id)}">${pagedTableMarkup(id, columns, rows, options)}</div>`;
}

function nativeScrollTable(columns, rows, options = {}) {
  // Use this for compact, inspection-oriented lists.  Pagination makes it
  // unnecessarily hard to compare a small preference/cache list, while an
  // internal native scrollbar keeps the page height stable once it grows.
  const visibleRows = Math.max(1, Number(options.visibleRows || 10));
  const template = `repeat(${Math.max(1, columns.length)}, minmax(0, 1fr))`;
  const header = columns.map((column) => `<span role="columnheader">${escapeHtml(column.label)}</span>`).join("");
  const content = rows.length
    ? rows.map((row) => `<div class="native-scroll-table-row" role="row">${columns.map((column) => {
      const value = column.value ? column.value(row) : row[column.key] ?? "—";
      return `<span role="cell">${escapeHtml(value)}</span>`;
    }).join("")}</div>`).join("")
    : `<p class="empty-state native-scroll-empty">${escapeHtml(options.empty || "暂无数据")}</p>`;
  return `<div class="native-scroll-table" role="table" style="--native-scroll-columns:${escapeAttribute(template)};--native-scroll-visible-rows:${visibleRows}"><div class="native-scroll-table-header" role="row">${header}</div><div class="native-scroll-table-body">${content}</div></div>`;
}

function bindPagers(root = document) {
  $$("[data-table-size]", root).forEach((pager) => {
    const id = pager.dataset.tableSize;
    const item = state.tables[id];
    bindPageSize(pager.closest("[data-paged-host]"), (size) => {
      item.size = size;
      item.page = 0;
      refreshPagedHost(id, root);
    });
  });
  $$('[data-table-prev]', root).forEach((element) => element.addEventListener("click", () => {
    const item = state.tables[element.dataset.tablePrev];
    if (!item) return;
    item.page -= 1;
    refreshPagedHost(element.dataset.tablePrev);
  }));
  $$('[data-table-next]', root).forEach((element) => element.addEventListener("click", () => {
    const item = state.tables[element.dataset.tableNext];
    if (!item) return;
    item.page += 1;
    refreshPagedHost(element.dataset.tableNext);
  }));
}

function refreshPagedHost(id, root = document) {
  const render = state.pagedRenderers.get(id);
  const host = $$('[data-paged-host]', root).find((item) => item.dataset.pagedHost === id)
    || $$('[data-paged-host]').find((item) => item.dataset.pagedHost === id);
  if (!render || !host) return false;
  releasePrettySelectObservers(host);
  host.innerHTML = render();
  bindPagers(host);
  decorateNativeSelects(host);
  applyLocale(host);
  return true;
}

function triggerNotice(status) {
  const trigger = status?.trigger;
  if (!trigger?.stale) return "";
  const english = state.language === "en";
  const age = Number(trigger.age_seconds);
  const ageText = Number.isFinite(age)
    ? (english ? `Waiting for ${Math.max(0, Math.floor(age))} seconds` : `已等待 ${Math.max(0, Math.floor(age))} 秒`)
    : (english ? "Waiting beyond the normal hand-off time" : "已等待超过正常接手时间");
  const title = english ? "⚠️ Worker has not claimed the request" : "⚠️ 工作进程未接手请求";
  if (trigger.can_clear) {
    const description = english
      ? `${ageText}, with no active task. Clear the stale local request before starting again.`
      : `${ageText}，且没有运行中的任务。可以清除本地过期请求后重新开始。`;
    return `<div class="issue-box trigger-notice"><strong>${escapeHtml(title)}</strong><p>${escapeHtml(description)}</p><button class="secondary-button compact-button" data-clear-stale-triggers="1">${english ? "Clear stale requests" : "清除过期请求"}</button></div>`;
  }
  const description = english
    ? `${ageText}, with no active task. In Docker, keep the request and inspect or restart the research container.`
    : `${ageText}，且没有运行中的任务。Docker 部署请保留请求，并检查或重启研究容器。`;
  return `<div class="issue-box trigger-notice"><strong>${escapeHtml(title)}</strong><p>${escapeHtml(description)}</p></div>`;
}

const TASK_STATUS_ICONS = Object.freeze({
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"></rect>',
  log: '<path d="M13 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9Zm0 0v6h6M8 13h8m-8 4h6"></path>',
  lock: '<rect x="5" y="10" width="14" height="11" rx="2"></rect><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 4v3"></path>',
  history: '<path d="M3 12a9 9 0 1 1 2.6 6.4M3 5v7h7m2-4v4l3 2"></path>',
});

function taskStatusIcon(name) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${TASK_STATUS_ICONS[name]}</svg>`;
}

function taskStatusLocks(status) {
  const relevantLocks = Array.isArray(status.relevant_locks) ? status.relevant_locks : [];
  const relevantNames = new Set(relevantLocks.map((lock) => String(lock.name || "")));
  const relatedLocks = (Array.isArray(status.active_locks) ? status.active_locks : []).filter((lock) => !relevantNames.has(String(lock.name || "")));
  const locks = [...relevantLocks, ...relatedLocks];
  if (!locks.length) return "";
  const pids = [...new Set(locks.map((lock) => lock.pid).filter(Boolean))];
  const label = localeText("运行锁", "Run locks");
  const files = locks.map((lock) => `${lock.name || "—"}${lock.pid ? ` (PID ${lock.pid})` : ""}`).join(" · ");
  const description = escapeAttribute(`${label} · ${files}`);
  return `<span class="task-lock-inline" role="img" aria-label="${description}" title="${description}">
    ${taskStatusIcon("lock")}<span aria-hidden="true">${pids.length ? `PID ${escapeHtml(pids.join(", "))}` : label}</span>
  </span>`;
}

function taskProgressMarkup(label, counts, taskState, { showCount = true, always = false, unit = "" } = {}) {
  const total = Number(counts?.total);
  const current = Number(counts?.current);
  const measured = counts?.current != null && Number.isFinite(current) && Number.isFinite(total) && total > 0;
  const value = measured ? Math.max(0, Math.min(current, total)) : 0;
  let attributes;
  if (measured) attributes = `max="${total}" value="${value}"`;
  else if (taskState === "running" || taskState === "starting") attributes = "";
  else if (taskState === "queued" || (always && taskState === "pending")) attributes = 'max="1" value="0"';
  else if (always && taskState === "succeeded") attributes = 'max="1" value="1"';
  else if (!always) return "";
  const bar = attributes === undefined
    ? '<span class="task-progress-track" aria-hidden="true"></span>'
    : `<progress ${attributes} aria-label="${escapeAttribute(label)}"></progress>`;
  const count = showCount && measured
    ? `<span class="task-progress-count" aria-hidden="true"><strong>${formatNumber(value)}</strong> / ${formatNumber(total)}${escapeHtml(unit)}</span>`
    : "";
  return `<div class="task-progress" data-progress-state="${escapeAttribute(taskState)}">${bar}${count}</div>`;
}

function statusCard(status, options) {
  const task = status.task || {};
  const taskState = String(task.state || "");
  const idle = taskState === "idle";
  const stateLabel = {
    idle: localeText("空闲", "Idle"),
    stale: localeText("已过期", "Expired"),
    deferred: localeText("等待重试", "Waiting to retry"),
  }[taskState] || (taskState ? historyTaskStateLabel(taskState) : "");
  const taskName = idle ? stateLabel : localizedString(task.label || stateLabel || localeText("正在读取状态", "Loading status"));
  const phaseLabel = localizedString(task.phase || "");
  const phase = !idle && phaseLabel !== stateLabel && phaseLabel !== taskName ? phaseLabel : "";
  const started = task.started_at ? `<p class="task-start-time">${localeText("开始于", "Started")}
    <time datetime="${escapeAttribute(task.started_at)}">${escapeHtml(formatTime(task.started_at))}</time></p>` : "";
  const locks = taskStatusLocks(status);
  const phaseLine = phase || started ? `<div class="status-line task-status-phase">
    ${phase || locks ? `<div class="task-phase-details">${phase ? `<strong>${escapeHtml(phase)}</strong>` : ""}${locks}</div>` : ""}
    ${started}</div>` : "";
  const progress = taskProgressMarkup(localeText("当前进度", "Progress"), task, taskState);
  const counters = task.counters && typeof task.counters === "object" ? task.counters : null;
  const counts = counters ? `<dl class="task-status-counts" aria-label="${localeText("论文处理计数", "Paper counts")}">${[
    [localeText("登记", "Registered"), "registered"],
    [localeText("评分", "Scored"), "scored"],
    [localeText("分析", "Analysed"), "analyzed"],
    [localeText("完成", "Completed"), "completed"],
    [localeText("失败", "Failed"), "failed"],
  ].map(([label, key]) => `<div><dt>${label}</dt><dd${key === "failed" && Number(counters[key]) > 0 ? ' class="task-failure-count"' : ""}>${formatNumber(counters[key])}</dd></div>`).join("")}</dl>` : "";
  const log = status.live_log;
  const liveLog = log?.content ? `<details class="live-log task-status-disclosure">
    <summary>${taskStatusIcon("log")}<span class="task-disclosure-heading"><strong>${localeText("日志预览", "Log preview")}</strong>
      ${log.name ? `<span translate="no">${escapeHtml(log.name)}</span>` : ""}</span><i class="dropdown-chevron" aria-hidden="true"></i>
    </summary>
    <pre tabindex="0" translate="no" aria-label="${localeText("运行日志", "Run log")}">${escapeHtml(log.content)}</pre>
  </details>` : "";
  const stopLabel = escapeAttribute(localeText("停止当前任务", "Stop current task"));
  const stop = status.can_stop && options.allowStop !== false
    ? `<button type="button" class="danger-button task-status-tool" data-stop-task="${escapeAttribute(status.stop_kind || options.kind)}" aria-label="${stopLabel}" title="${stopLabel}">${taskStatusIcon("stop")}</button>`
    : "";
  const refreshLabel = escapeAttribute(localeText("刷新状态", "Refresh status"));
  const refresh = `<button type="button" class="secondary-button task-status-tool" data-refresh-status="${escapeAttribute(options.kind)}" aria-label="${refreshLabel}" title="${refreshLabel}">${LOG_TERMINAL_ICONS.refresh}</button>`;
  const retryTime = task.next_retry_at && formatTime(task.next_retry_at);
  const retry = retryTime ? `<p class="hint-text">${escapeHtml(localeText(
    `下次重试时间 ${retryTime}`, `Next retry at ${retryTime}`
  ))}</p>` : "";
  return `<div class="status-card task-status-card">
    <header class="task-status-header">
      <div>${idle ? "" : `<p class="eyebrow">${localeText("当前任务", "Current task")}</p>`}
        <div class="task-status-name"><h3>${escapeHtml(taskName)}</h3>
          ${idle ? "" : `<span class="task-status-state ${escapeAttribute(taskState)}"><i class="status-dot ${escapeAttribute(taskState)}" aria-hidden="true"></i>${stateLabel !== taskName ? escapeHtml(stateLabel) : ""}</span>`}
          ${phaseLine ? "" : locks}
        </div>
      </div>
      <div class="task-status-actions">${refresh}${stop}</div>
    </header>
    ${phaseLine}
    ${progress}${counts}${retry}${triggerNotice(status)}
    ${task.detail ? `<p class="issue-box">${escapeHtml(localizedString(task.detail))}</p>` : ""}
    ${liveLog}
  </div>`;
}

function replaceTaskStatus(host, markup) {
  if (host._adrMarkup === markup) return;
  const focus = document.activeElement;
  const focusedControl = host.contains(focus) && [
    "[data-refresh-status]", "[data-stop-task]", "[data-clear-stale-triggers]",
    ".live-log > summary", ".live-log pre",
  ].find((selector) => focus.matches(selector));
  const log = $(".live-log[open] pre", host);
  const logScrollTop = log?.scrollTop || 0;
  const logAtEnd = log && log.scrollHeight > log.clientHeight && log.scrollHeight - log.clientHeight - logScrollTop < 2;

  replaceMarkupIfChanged(host, markup);
  const updatedDetails = $(".live-log", host);
  if (log && updatedDetails) {
    updatedDetails.open = true;
    const updatedLog = $("pre", updatedDetails);
    updatedLog.scrollTop = logAtEnd ? updatedLog.scrollHeight : logScrollTop;
  }
  if (focusedControl) ($(focusedControl, host) || $("[data-refresh-status]", host))?.focus({ preventScroll: true });
  bindCommon(host);
  applyLocale(host);
}

function metrics(items) {
  return `<div class="metric-grid">${items.map((item) => `<article class="metric-card"><p>${escapeHtml(item.label)}</p><strong>${escapeHtml(item.value)}</strong>${item.help ? `<span>${escapeHtml(item.help)}</span>` : ""}</article>`).join("")}</div>`;
}

async function fetchStatus(kind) { return api(`/api/status/${encodeURIComponent(kind)}`); }

function dailyLaunch(status, pending = false) {
  return `<button class="primary-button" data-start-task="daily_research" ${status.can_start && !pending ? "" : "disabled"}>开始每日研究</button>`;
}

function dailyQueue(status) {
  return metrics([
    { label: "待处理论文", value: formatNumber(status.queue?.pending) },
    { label: "待重试论文", value: formatNumber(status.queue?.retry) },
  ]);
}

function updateDailyStatus(root, status) {
  const launch = $("#daily-launch", root);
  const statusHost = $("#daily-status-content", root);
  const queue = $("#daily-queue-content", root);
  if (!launch || !statusHost || !queue) return false;
  const launchChanged = replaceMarkupIfChanged(launch, dailyLaunch(status));
  replaceTaskStatus(statusHost, statusCard(status, { kind: "daily" }));
  const queueChanged = replaceMarkupIfChanged(queue, dailyQueue(status));
  // Polling while an active task is waiting on a remote API often returns the
  // same state.  Do not rebuild or relocalize an unchanged card every five
  // seconds; the settings form, focus and scroll position remain untouched.
  if (launchChanged) {
    bindCommon(launch);
    applyLocale(launch);
  }
  if (queueChanged) applyLocale(queue);
  return true;
}

async function refreshDailyStatus() {
  const root = $("#page-root");
  if (state.page !== "daily_research" || !$("#daily-status-content", root)) return;
  const token = state.renderToken;
  const version = beginLocalRequest("daily-status");
  const isCurrent = () => state.page === "daily_research" && token === state.renderToken
    && isCurrentLocalRequest("daily-status", version);
  try {
    const status = await fetchStatus("daily");
    if (!isCurrent() || !updateDailyStatus(root, status)) return;
    state.pageData.dailyTaskActive = Boolean(status.is_active);
    if (status.is_active && state.pageData.dailyAutoRefresh !== false) {
      scheduleRefresh("daily", refreshDailyStatus, 5000);
    }
  } catch (error) {
    if (isAbortError(error) || error.sessionExpired || !isCurrent()) return;
    // Preserve the usable page and settings form if a transient status read
    // fails; the manual refresh button or a retry can recover it.
    toast(localeText(`状态刷新失败：${error.message}`, `Status refresh failed: ${localizedError(error)}`), "error");
    // A single failed read must not end polling while work is running.  Retry
    // on a slower cadence so a busy or just-restarted worker is picked up again
    // without hammering the panel on every miss.
    if (state.pageData.dailyTaskActive && state.pageData.dailyAutoRefresh !== false) {
      scheduleRefresh("daily", refreshDailyStatus, 15000);
    }
  }
}

async function renderDaily(token, { dailyStatus } = {}) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader(`<div id="daily-launch">${dailyLaunch({ can_start: true }, true)}</div>`)}${loadingSkeleton("正在读取每日研究状态…")}`;
  if (dailyStatus && !document.hidden) {
    // Let the shell and its selected tab paint before laying out the full form.
    // The timeout also lets startup finish if the tab goes into the background.
    await new Promise((resolve) => {
      const frame = window.requestAnimationFrame(() => {
        window.clearTimeout(timeout);
        window.setTimeout(resolve, 0);
      });
      const timeout = window.setTimeout(() => {
        window.cancelAnimationFrame(frame);
        resolve();
      }, 75);
    });
  }
  const status = dailyStatus ?? await fetchStatus("daily");
  if (token !== state.renderToken) return;
  const autoRefresh = state.pageData.dailyAutoRefresh !== false;
  state.pageData.dailyTaskActive = Boolean(status.is_active);
  const launchMarkup = dailyLaunch(status);
  const statusMarkup = statusCard(status, { kind: "daily" });
  const queueMarkup = dailyQueue(status);
  root.innerHTML = `${pageHeader(`<div id="daily-launch">${launchMarkup}</div>`)}${section("状态面板", `<label class="toggle-field refresh-row"><span>状态自动刷新</span><input id="daily-auto-refresh" type="checkbox" ${autoRefresh ? "checked" : ""}/><i aria-hidden="true"></i></label><div id="daily-status-content" class="task-status-region">${statusMarkup}</div>${divider()}<h3>每日研究队列</h3><div id="daily-queue-content">${queueMarkup}</div>`, { icon: "📊" })}${divider()}${renderDailySettings()}`;
  bindCommon(root);
  rememberMarkup($("#daily-launch", root), launchMarkup);
  rememberMarkup($("#daily-status-content", root), statusMarkup);
  rememberMarkup($("#daily-queue-content", root), queueMarkup);
  $("#daily-auto-refresh", root)?.addEventListener("change", (event) => {
    state.pageData.dailyAutoRefresh = event.target.checked;
    if (!event.target.checked) window.clearTimeout(state.timers.get("daily"));
    // Re-read the live state instead of the snapshot captured at render time:
    // a task started elsewhere must resume polling when this switch is enabled.
    else void refreshDailyStatus();
  });
  if (status.is_active && autoRefresh) scheduleRefresh("daily", refreshDailyStatus, 5000);
}

function renderDailySettings() {
  const reports = [
    field({ label: "生成 HTML 报告", key: "enable_html_report", type: "checkbox", fallback: true, controls: "daily-html-report-settings daily-report-options" }),
    field({ label: "使用新版 HTML 报告模板 v2", key: "html_report_template_v2", type: "checkbox", fallback: true, panelId: "daily-html-report-settings" }),
    field({ label: "生成 Markdown 报告", key: "enable_markdown_report", type: "checkbox", fallback: true, controls: "daily-report-options" }),
    field({ label: "报告包含全部论文", key: "include_all_in_report", type: "checkbox", fallback: true, panelId: "daily-report-options" }),
  ].join("");
  const schedule = [
    field({ label: "本次最多处理论文数（0 不限）", key: "daily_max_papers_per_run", type: "number", min: 0, max: 100000, step: 1, fallback: 200 }),
    field({ label: "每日运行时间", key: "daily_run_time", type: "time", fallback: "12:00" }),
  ].join("");
  return section("每日研究设置", `<div class="form-grid two">${reports}</div><div class="form-grid two">${schedule}</div>`, { icon: "⚙️", saveHint: true });
}

function compactTaskNotice(status) {
  const task = status?.task || {};
  if (status?.is_active) return `<div class="info-box past-task-notice">
    <p>${escapeHtml(localizedString(task.label || "任务"))}${task.phase ? ` · ${escapeHtml(localizedString(task.phase))}` : ""}</p>
    ${taskProgressMarkup(localeText("当前进度", "Progress"), task, task.state || "")}
  </div>`;
  if (["failed", "rejected", "interrupted", "skipped_busy", "deferred"].includes(task.state)) return `<p class="issue-box">${escapeHtml(localizedString(task.label || "上次任务未完成"))}${task.detail ? `${localeText("：", ": ")}${escapeHtml(localizedString(task.detail))}` : ""}</p>`;
  return "";
}

function pastDailyMarkup(values, yesterday) {
  return `${section("过去日报", `<div class="form-grid two">
    <label class="form-field"><span>开始日期</span><input id="backfill-from" type="date" min="1991-01-01" max="${yesterday}" value="${escapeAttribute(values.from)}" /></label>
    <label class="form-field"><span>结束日期</span><input id="backfill-to" type="date" min="1991-01-01" max="${yesterday}" value="${escapeAttribute(values.to)}" /></label>
    </div><div class="action-row"><button id="backfill-start" class="primary-button" disabled>开始运行</button><button id="backfill-resume" class="secondary-button" disabled>${localeText("继续待处理队列", "Resume pending queue")}</button><button id="past-status-refresh" class="secondary-button">刷新状态</button></div><div id="past-task-status"></div>`, { icon: "🗓" })}${divider()}${section("过去日报队列", '<div id="past-queue-status"></div>', { icon: "📋" })}`;
}

function pastDailyQueueMarkup(queue) {
  const failed = Number(queue.failed || 0);
  const current = Number(queue.completed || 0) + failed;
  const total = current + Number(queue.pending || 0) + Number(queue.running || 0);
  if (total <= 0) return '<p class="empty-state">当前没有过去日报任务。</p>';
  const progress = taskProgressMarkup(localeText("队列处理进度", "Queue processing progress"), { current, total }, failed ? "partial" : "");
  return `${metrics([
    { label: "等待中", value: formatNumber(queue.pending), help: queue.next_date ? localeText(`下一日期：${queue.next_date}`, `Next date: ${queue.next_date}`) : "" },
    { label: "运行中", value: formatNumber(queue.running), help: queue.active_date ? localeText(`当前日期：${queue.active_date}`, `Current date: ${queue.active_date}`) : "" },
    { label: "已完成", value: formatNumber(queue.completed) },
    { label: "失败", value: formatNumber(queue.failed), help: localizedString(queue.first_error || "") },
  ])}${progress}`;
}

function pastDailyTaskMarkup(status, queue) {
  const cooldown = queue.next_retry_at && new Date(queue.next_retry_at).getTime() > Date.now()
    ? `<p class="info-box" id="backfill-cooldown">${escapeHtml(localeText(`来源冷却中，可在 ${formatTime(queue.next_retry_at)} 后继续待处理队列。`, `Source cooling down. Resume the pending queue after ${formatTime(queue.next_retry_at)}.`))}</p>` : "";
  return `${cooldown}${triggerNotice(status)}${compactTaskNotice(status)}`;
}

function bindPastDaily(root, values, token) {
  $("#backfill-from", root)?.addEventListener("change", (event) => { state.pageData.past = { ...(state.pageData.past || values), from: event.target.value }; });
  $("#backfill-to", root)?.addEventListener("change", (event) => { state.pageData.past = { ...(state.pageData.past || values), to: event.target.value }; });
  $("#past-status-refresh", root)?.addEventListener("click", () => runLocalRefresh(refreshPastDailyContent(root, token)));
  $("#backfill-resume", root)?.addEventListener("click", async () => {
    try { await api("/api/tasks/backfill_run", { method: "POST", body: { args: { resume_pending: true } } }); toast(localeText("已请求继续待处理队列。", "Pending queue resume requested.")); await refreshPastDailyContent(root, token); } catch (error) { toast(localizedError(error), "error"); }
  });
  $("#backfill-start", root)?.addEventListener("click", async () => {
    const from = $("#backfill-from").value; const to = $("#backfill-to").value;
    if (!from || !to || from > to) return toast("请填写有效的开始和结束日期。", "error");
    try { await api("/api/tasks/backfill_run", { method: "POST", body: { args: { date_from: from, date_to: to } } }); toast("过去日报已加入队列。 "); await refreshPastDailyContent(root, token); } catch (error) { toast(localizedError(error), "error"); }
  });
}

async function refreshPastDailyContent(root = $("#page-root"), token = state.renderToken, background = false) {
  const host = $("#past-daily-content", root);
  if (!host || token !== state.renderToken || state.page !== "past_daily") return;
  const requestVersion = beginLocalRequest("past-daily-content");
  const isCurrent = () => token === state.renderToken && state.page === "past_daily"
    && isCurrentLocalRequest("past-daily-content", requestVersion);
  const poll = () => refreshPastDailyContent(root, token, true);
  if (!background) beginFragmentRefresh(host, "正在读取过去日报队列…");
  try {
    const status = await fetchStatus("past");
    if (!isCurrent()) return;
    const yesterday = relativeLocalDateKey(-1);
    if (!$("#past-task-status", host)) {
      const values = state.pageData.past || { from: yesterday, to: yesterday };
      host.innerHTML = pastDailyMarkup(values, yesterday);
      bindPastDaily(root, values, token);
      bindCommon(host);
      applyLocale(host);
    }
    for (const input of $$('#backfill-from, #backfill-to', host)) {
      if (input.max !== yesterday) input.max = yesterday;
    }
    const queue = status.backfill || {};
    const taskHost = $("#past-task-status", host);
    const queueHost = $("#past-queue-status", host);
    if (replaceMarkupIfChanged(taskHost, pastDailyTaskMarkup(status, queue))) {
      bindCommon(taskHost);
      applyLocale(taskHost);
    }
    if (replaceMarkupIfChanged(queueHost, pastDailyQueueMarkup(queue))) applyLocale(queueHost);
    $("#backfill-start", host).disabled = !status.can_start;
    $("#backfill-resume", host).disabled = !status.can_start || status.is_active || Number(queue.pending || 0) + Number(queue.running || 0) === 0;
    if (status.is_active) scheduleRefresh("past", poll);
    else window.clearTimeout(state.timers.get("past"));
  } catch (error) {
    if (!background) throw error;
    if (isCurrent() && !isAbortError(error) && !error.sessionExpired) scheduleRefresh("past", poll, 15000);
  } finally {
    if (isCurrent()) finishFragmentRefresh(host);
  }
}

async function renderPastDaily(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="past-daily-content">${loadingSkeleton("正在读取过去日报队列…")}</div>`;
  await refreshPastDailyContent(root, token);
}

function trendTemplateDisplayName(item) {
  // Built-in template identifiers are application-provided UI data. Custom
  // names remain exactly as entered by the operator, but built-ins should not
  // leave Chinese options or read-only values in an English interface.
  if (item?.builtin) return localizedString(item.name);
  return String(item?.name || "");
}

const BUILTIN_TREND_TEMPLATE_ENGLISH_TEXT = Object.freeze({
  "综合分析": `Write a comprehensive trend analysis of the following paper set in Markdown. Include these five sections:

## 1. Active Topics
Identify 3–5 main research subfields. For each, list representative papers (identifier and title) and assess activity (high/medium/low) and direction (rising/stable/declining).

## 2. Evolution Over Time
Split the period into earlier and later stages. Summarize shifts in research focus and note turning points and representative papers.

## 3. Key Researchers
List the five researchers with the most papers and their main directions. Briefly describe the principal collaboration groups.

## 4. Gaps and Opportunities
Identify less-covered directions and two or three promising cross-disciplinary opportunities.

## 5. Methodological Trends
List the five most common methods and identify emerging methods.

Requirements:
- Base the analysis only on the supplied paper data; do not cite external papers.
- Keep each section concise and clear.
- Include paper identifiers when referring to papers.`,
  "研究脉络综述": `Based on the papers collected in this run, write a trend review for researchers.

Use this structure: research questions and scope; key advances by theme or timeline; representative methods and results; relationships between approaches; known limitations; and questions worth tracking next. Use only information verifiable in the supplied papers. State clearly when evidence is insufficient; do not add unreported experimental results, conclusions, or citations.`,
  "方法与证据比较": `Compare the methods and strength of evidence used in these papers to help researchers judge the maturity of each approach.

For every method class, explain the core problem addressed; theoretical, experimental, or data evidence used; key strengths and limitations; reproducibility or validation conditions; and what can and cannot be compared directly across papers. End with a concise comparative conclusion. Use only the supplied paper information and do not infer unreported metrics.`,
  "前沿机会与风险": `Extract the research opportunities, technical bottlenecks, and potential risks reflected by these papers.

First summarize consensus and disagreement, then separate near-term testable questions from medium- and long-term directions. For every opportunity or risk, state the supporting paper evidence, dependencies, and uncertainty. End with no more than five priorities to track. Do not present speculation as fact or add application prospects unsupported by the papers.`,
});

function trendTemplateDisplayText(item) {
  // An overridden built-in template is user-owned content and must remain
  // untouched. Only the unchanged built-in prompts have a translated UI
  // representation; selecting or starting one in English therefore sends the
  // same intent in English without rewriting any saved custom prompt.
  if (state.language === "en" && item?.builtin && !item.overridden) {
    return BUILTIN_TREND_TEMPLATE_ENGLISH_TEXT[item.name] || String(item.text || "");
  }
  return String(item?.text || "");
}

function trendFormValues(templates) {
  const stored = state.pageData.trend;
  const config = configValue;
  const configuredPrompt = String(config("trend_analysis_prompt", "") || "");
  const selectionIsDraft = stored && Object.hasOwn(state.draft.config, "trend_analysis_prompt")
    && stored.analysis_prompt === configuredPrompt
    && (!stored.template || templates.some((item) => item.name === stored.template));
  const matchingTemplate = configuredPrompt
    ? templates.find((item) => item.text === configuredPrompt
      || (item.builtin && !item.overridden && BUILTIN_TREND_TEMPLATE_ENGLISH_TEXT[item.name] === configuredPrompt))
    : templates.find((item) => item.default) || templates.find((item) => item.builtin);
  return {
    keywords: stored?.keywords ?? "",
    date_from: stored?.date_from ?? relativeLocalDateKey(-Number(config("trend_default_date_range_days", 365))),
    date_to: stored?.date_to ?? relativeLocalDateKey(0), categories: stored?.categories ?? [],
    max_results: config("trend_max_results", 500), sort_order: config("trend_sort_order", "ascending"),
    template: selectionIsDraft ? stored.template : matchingTemplate?.name || "",
    custom_prompt: selectionIsDraft ? stored.custom_prompt : matchingTemplate ? "" : configuredPrompt,
    analysis_prompt: !selectionIsDraft && matchingTemplate ? trendTemplateDisplayText(matchingTemplate) : configuredPrompt,
  };
}

function trendTemplateOptions(templates, selected) {
  const entries = templates.map((item) => {
    const label = trendTemplateDisplayName(item);
    const suffix = item.default ? localeText("（默认内置）", " (built-in default)")
      : item.builtin ? localeText("（内置）", " (built-in)") : "";
    return `<option value="${escapeAttribute(item.name)}" ${item.name === selected ? "selected" : ""} translate="no">${escapeHtml(label + suffix)}</option>`;
  });
  return `<option value="">自定义提示词</option>${entries.join("")}`;
}

function trendTemplateCards(templates, drafts, openCards) {
  return [...templates, null].map((item) => {
    const key = item?.name || "";
    const draft = drafts.get(key);
    const title = item ? trendTemplateDisplayName(item) : "添加模板";
    const name = draft?.name ?? (item ? trendTemplateDisplayName(item) : "");
    const text = draft?.text ?? trendTemplateDisplayText(item);
    const kind = item?.default ? "默认内置" : item?.builtin ? "内置" : "";
    const submit = item ? "保存模板" : "添加模板";
    const remove = item && (!item.builtin || item.overridden)
      ? `<button type="button" class="secondary-button" data-trend-template-remove>${item.builtin ? "恢复内置模板" : "删除模板"}</button>`
      : "";
    return `<details class="trend-template-card${item ? "" : " trend-template-card-add"}" data-trend-template-card="${escapeAttribute(key)}" ${openCards.has(key) ? "open" : ""}>
      <summary>${item ? "" : '<span class="trend-template-plus" aria-hidden="true">+</span>'}<span class="trend-template-title" ${item ? 'translate="no"' : ""}>${escapeHtml(title)}</span>${kind ? `<span class="trend-template-kind">${kind}</span>` : ""}</summary>
      <form class="trend-template-card-body">
        <label class="form-field"><span>模板名称</span><input name="name" maxlength="120" required ${item?.builtin ? "readonly" : ""} value="${escapeAttribute(name)}" /></label>
        <label class="form-field"><span>模板内容</span><textarea name="text" rows="8" maxlength="8000" required>${escapeHtml(text)}</textarea></label>
        <div class="action-row"><button type="submit" class="primary-button">${submit}</button>${remove}</div>
      </form>
    </details>`;
  }).join("");
}

function renderTrendForm(templates, values, templateCards) {
  const config = configValue;
  const categoryChoices = arxivCategories().map((item) => ({ value: item.code, label: item.label }));
  const outputFormats = Array.isArray(config("trend_output_formats", ["markdown", "html"]))
    ? config("trend_output_formats", ["markdown", "html"])
    : ["markdown", "html"];
  const outputField = (key, format, label) => {
    const enabled = state.draft.config[key] ?? outputFormats.includes(format);
    return `<label class="toggle-field"><span>${escapeHtml(label)}</span><input type="checkbox" data-field="${escapeAttribute(key)}" data-scope="config" ${enabled ? "checked" : ""}/><i></i></label>`;
  };
  const templateEditor = `<div class="trend-template-library">
    <label class="form-field trend-template-picker"><span>使用模板</span><select id="trend-template">${trendTemplateOptions(templates, values.template)}</select></label>
    <label class="form-field" id="trend-template-custom" ${values.template ? "hidden" : ""}><span>自定义提示词</span><textarea id="trend-template-text" rows="4" maxlength="8000" placeholder="填写趋势研究的深度分析要求">${escapeHtml(values.custom_prompt)}</textarea></label>
    <fieldset id="trend-template-cards" class="trend-template-list" aria-label="综合分析模板">${templateCards}</fieldset>
  </div>`;
  const tldrSettings = `${field({ label: "为每篇趋势论文生成 TL;DR", key: "trend_generate_tldr", type: "checkbox", fallback: true, help: "关闭后仅保留标题、摘要和综合分析。", controls: "trend-tldr-dependent" })}<div id="trend-tldr-dependent" class="trend-dependent-fields" hidden>${field({ label: "TL;DR 批大小", key: "trend_tldr_batch_size", type: "number", min: 1, max: 50, fallback: 10 })}</div>`;
  const analysisSettings = `<h3>综合分析模板</h3>${templateEditor}`;
  return {
    run: `<label class="form-field"><span>研究关键词</span><input id="trend-keywords" value="${escapeAttribute(values.keywords)}" placeholder="例如 quantum error correction" /></label>`,
    parameters: `<div class="form-grid two"><label class="form-field"><span>开始日期</span><input id="trend-from" type="date" value="${escapeAttribute(values.date_from)}" /></label><label class="form-field"><span>结束日期</span><input id="trend-to" type="date" value="${escapeAttribute(values.date_to)}" /></label></div><div id="trend-categories-host">${tagMultiSelect({ id: "trend-categories", label: "arXiv 分类（可选）", selected: values.categories, choices: categoryChoices, addLabel: localeText("添加分类", "Add category"), emptyLabel: localeText("不限制 arXiv 分类", "No arXiv category limit") })}</div>`,
    configuration: `<div class="form-grid two"><label class="form-field"><span>排序</span><select id="trend-sort"><option value="ascending" ${values.sort_order === "ascending" ? "selected" : ""}>由早到晚</option><option value="descending" ${values.sort_order === "descending" ? "selected" : ""}>由晚到早</option></select></label><label class="form-field"><span>最多结果数</span><input id="trend-max-results" type="number" min="10" max="5000" value="${escapeAttribute(values.max_results)}" /></label>${field({ label: "默认日期范围（天）", key: "trend_default_date_range_days", type: "number", min: 30, max: 3650, fallback: 365 })}${field({ label: "报告位置", key: "trend_report_position", type: "select", choices: [{ value: "beginning", label: "报告开头" }, { value: "end", label: "报告末尾" }], fallback: "end" })}</div><div class="trend-settings-block">${tldrSettings}</div><h3>输出格式</h3><div class="form-grid two">${outputField("trend_output_md", "markdown", "输出 Markdown")}${outputField("trend_output_html", "html", "输出 HTML")}</div>${analysisSettings}`,
  };
}

function parseTrendKeywords(value) {
  const source = String(value || "").trim();
  if (!source) return [];
  const words = [];
  let current = "";
  let quote = "";
  let escaping = false;
  for (const character of source) {
    if (escaping) {
      current += character;
      escaping = false;
      continue;
    }
    if (character === "\\") {
      escaping = true;
      continue;
    }
    if (quote) {
      if (character === quote) quote = "";
      else current += character;
      continue;
    }
    if (character === "\"" || character === "'") {
      quote = character;
      continue;
    }
    if (/\s/.test(character)) {
      if (current) {
        words.push(current);
        current = "";
      }
      continue;
    }
    current += character;
  }
  if (escaping || quote) throw new Error("关键词中的引号或转义符不完整。");
  if (current) words.push(current);
  return words;
}

function trendLaunch(status) {
  const label = status.task?.state === "failed" ? "重试" : "开始运行";
  return `<div class="action-row"><button id="trend-start" class="primary-button" ${status.can_start ? "" : "disabled"}>${label}</button></div>`;
}

async function renderTrend(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}${loadingSkeleton("正在读取趋势任务状态…")}`;
  const readTemplates = async () => {
    await state.trendTemplateMutation?.catch(() => {});
    return token === state.renderToken ? api("/api/trend/templates") : null;
  };
  const [status, templateData] = await Promise.all([fetchStatus("trend"), readTemplates()]);
  if (token !== state.renderToken) return;
  let templates = Array.isArray(templateData.items) ? templateData.items : [];
  const values = trendFormValues(templates);
  const templateDrafts = state.pageData.trendTemplateDrafts ||= new Map();
  const openTemplateCards = state.pageData.trendTemplateOpen ||= new Set();
  const form = renderTrendForm(templates, values, trendTemplateCards(templates, templateDrafts, openTemplateCards));
  const launchMarkup = trendLaunch(status);
  const statusMarkup = statusCard(status, { kind: "trend" });
  state.pageData.trendTaskActive = Boolean(status.is_active);
  root.innerHTML = `${pageHeader()}${section("趋势研究", `${form.run}<div id="trend-launch">${launchMarkup}</div><div id="trend-status-content" class="task-status-region">${statusMarkup}</div>`, { icon: "📈" })}${divider()}${section("分析参数", form.parameters, { icon: "🔍" })}${divider()}${section("趋势研究配置", form.configuration, { icon: "⚙️", saveHint: true })}`;
  bindCommon(root);
  rememberMarkup($("#trend-launch", root), launchMarkup);
  rememberMarkup($("#trend-status-content", root), statusMarkup);
  if (status.is_active) scheduleRefresh("trend", () => refreshTrendStatus(), 5000);
  const templateSelector = $("#trend-template", root);
  const customPromptField = $("#trend-template-custom", root);
  const customPrompt = $("#trend-template-text", customPromptField);
  const templateCards = $("#trend-template-cards", root);
  const preserveTrend = () => {
    const activeTemplate = templates.find((item) => item.name === templateSelector.value);
    state.pageData.trend = {
      keywords: $("#trend-keywords").value, date_from: $("#trend-from").value, date_to: $("#trend-to").value,
      categories: [...(state.pageData.trend || values).categories], sort_order: $("#trend-sort").value,
      max_results: Number($("#trend-max-results").value), template: templateSelector.value,
      custom_prompt: customPrompt.value, analysis_prompt: activeTemplate ? trendTemplateDisplayText(activeTemplate) : customPrompt.value,
    };
  };
  const updateTrendPrompt = (event) => {
    preserveTrend();
    state.draft.config.trend_analysis_prompt = state.pageData.trend.analysis_prompt;
    markConfigurationDirty(event.target);
  };
  templateSelector.addEventListener("change", (event) => {
    customPromptField.hidden = Boolean(templateSelector.value);
    updateTrendPrompt(event);
  });
  customPrompt.addEventListener("input", updateTrendPrompt);
  templateCards.addEventListener("toggle", ({ target }) => {
    if (!templateCards.contains(target) || !target.matches("[data-trend-template-card]")) return;
    if (target.open) openTemplateCards.add(target.dataset.trendTemplateCard);
    else openTemplateCards.delete(target.dataset.trendTemplateCard);
  }, true);
  templateCards.addEventListener("input", ({ target }) => {
    const card = target.closest("[data-trend-template-card]");
    const draft = templateDrafts.get(card.dataset.trendTemplateCard) || {};
    draft[target.name] = target.value;
    templateDrafts.set(card.dataset.trendTemplateCard, draft);
  });
  const changeTemplateLibrary = async ({ previousName, name, text, remove = false }) => {
    if (state.trendTemplateMutation) return;
    const previousSettings = state.settings;
    const path = remove ? "/api/trend/templates/delete" : "/api/trend/templates";
    const body = remove ? { name: previousName } : { previous_name: previousName, name, text };
    templateCards.disabled = true;
    templateCards.setAttribute("aria-busy", "true");
    const pending = api(path, { method: remove ? "POST" : "PUT", body });
    state.trendTemplateMutation = pending;
    try {
      const result = await pending;
      templates = Array.isArray(result.items) ? result.items : templates;
      templateDrafts.delete(previousName);
      openTemplateCards.delete(previousName);
      const remainingName = remove ? previousName : name;
      const remaining = templates.find((item) => item.name === remainingName);
      if (remaining) openTemplateCards.add(remainingName);
      const wasSelected = Boolean(previousName) && templateSelector.value === previousName;
      const selected = wasSelected
        ? remaining?.name || templates.find((item) => item.default)?.name || ""
        : templateSelector.value;
      if (token === state.renderToken) {
        templateSelector.innerHTML = trendTemplateOptions(templates, selected);
        refreshPrettySelect(templateSelector);
        customPromptField.hidden = Boolean(selected);
        if (wasSelected) updateTrendPrompt({ target: templateSelector });
        templateCards.innerHTML = trendTemplateCards(templates, templateDrafts, openTemplateCards);
        applyLocale(templateCards);
        const remainingCard = $$("[data-trend-template-card]", templateCards)
          .find((card) => card.dataset.trendTemplateCard === (remaining?.name || ""));
        $("summary", remainingCard)?.focus({ preventScroll: true });
      } else if (wasSelected && state.settings === previousSettings && state.pageData.trend?.template === previousName) {
        const selectedTemplate = templates.find((item) => item.name === selected);
        state.pageData.trend.template = selected;
        state.pageData.trend.analysis_prompt = selectedTemplate
          ? trendTemplateDisplayText(selectedTemplate) : state.pageData.trend.custom_prompt;
        state.draft.config.trend_analysis_prompt = state.pageData.trend.analysis_prompt;
        markConfigurationDirty(templateSelector);
      }
      toast(remove ? (remaining ? "已恢复内置提示词模板。" : "提示词模板已删除。") : "提示词模板已保存。", "success");
    } catch (error) {
      toast(localizedError(error), "error");
    } finally {
      state.trendTemplateMutation = null;
      templateCards.disabled = false;
      templateCards.removeAttribute("aria-busy");
    }
  };
  templateCards.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const previousName = form.closest("[data-trend-template-card]").dataset.trendTemplateCard;
    const builtin = templates.find((item) => item.name === previousName && item.builtin);
    const name = builtin?.name ?? form.elements.namedItem("name").value.trim();
    const text = form.elements.namedItem("text").value.trim();
    void changeTemplateLibrary({ previousName, name, text });
  });
  templateCards.addEventListener("click", (event) => {
    const button = event.target.closest("[data-trend-template-remove]");
    if (!button) return;
    const previousName = button.closest("[data-trend-template-card]").dataset.trendTemplateCard;
    const item = templates.find((candidate) => candidate.name === previousName);
    if (!item) return;
    const name = trendTemplateDisplayName(item);
    const confirmation = item.builtin
      ? localeText(`确认恢复提示词模板“${name}”？`, `Restore the built-in prompt template “${name}”?`)
      : localeText(`确认删除提示词模板“${name}”？`, `Delete prompt template “${name}”?`);
    if (window.confirm(confirmation)) void changeTemplateLibrary({ previousName, remove: true });
  });
  const trendCategoryChoices = () => arxivCategories().map((item) => ({ value: item.code, label: item.label }));
  const renderTrendCategories = () => {
    const host = $("#trend-categories-host", root);
    if (!host) return;
    const selected = state.pageData.trend?.categories || [];
    host.innerHTML = tagMultiSelect({
      id: "trend-categories",
      label: "arXiv 分类（可选）",
      selected,
      choices: trendCategoryChoices(),
      addLabel: localeText("添加分类", "Add category"),
      emptyLabel: localeText("不限制 arXiv 分类", "No arXiv category limit"),
    });
    bindTrendCategories();
    applyLocale(host);
  };
  const bindTrendCategories = () => bindTagSelector(root, "trend-categories", (value) => {
    preserveTrend();
    if (!value || state.pageData.trend.categories.includes(value)) return;
    state.pageData.trend.categories.push(value);
    renderTrendCategories();
  }, (value) => {
    preserveTrend();
    state.pageData.trend.categories = state.pageData.trend.categories.filter((item) => item !== value);
    renderTrendCategories();
  });
  // 首次渲染也要绑定一次，否则“添加分类”面板里的选项点击没有反应。
  bindTrendCategories();
  ["#trend-keywords", "#trend-from", "#trend-to"].forEach((selector) => $(selector)?.addEventListener("change", preserveTrend));
  $("#trend-sort", root).addEventListener("change", (event) => {
    state.draft.config.trend_sort_order = event.target.value;
    markConfigurationDirty(event.target);
  });
  $("#trend-max-results", root).addEventListener("input", (event) => {
    const maxResults = Number(event.target.value);
    if (!Number.isFinite(maxResults)) return;
    state.draft.config.trend_max_results = Math.max(10, Math.min(5000, Math.round(maxResults)));
    markConfigurationDirty(event.target);
  });
  $("#trend-keywords")?.addEventListener("input", preserveTrend);
  const startTrend = async () => {
    preserveTrend(); const values = state.pageData.trend;
    if (!values.keywords.trim()) return toast("请填写至少一个研究关键词。", "error");
    if (!values.date_from || !values.date_to || values.date_from > values.date_to) return toast("请填写有效的日期范围。", "error");
    let keywords;
    try {
      keywords = parseTrendKeywords(values.keywords);
    } catch (error) {
      toast(error.message, "error");
      return;
    }
    try {
      await api("/api/tasks/trend_research", { method: "POST", body: { args: { keywords, date_from: values.date_from, date_to: values.date_to, categories: values.categories, sort_order: values.sort_order, max_results: values.max_results, analysis_prompt: values.analysis_prompt.trim() } } });
      toast("趋势任务已加入队列。 "); await refreshTrendStatus(root, token);
    } catch (error) { toast(error.message, "error"); }
  };
  root._trendStartHandler = startTrend;
  const trendStartButton = $("#trend-start", root);
  trendStartButton?.addEventListener("click", startTrend);
  if (trendStartButton) trendStartButton._adrTrendStartHandler = startTrend;
}

function updateTrendStatus(root, status) {
  const launch = $("#trend-launch", root);
  const statusHost = $("#trend-status-content", root);
  if (!launch || !statusHost) return false;
  const launchChanged = replaceMarkupIfChanged(launch, trendLaunch(status));
  replaceTaskStatus(statusHost, statusCard(status, { kind: "trend" }));
  if (launchChanged) applyLocale(launch);
  return true;
}

async function refreshTrendStatus(root = $("#page-root"), token = state.renderToken) {
  if (state.page !== "trend_tasks" || token !== state.renderToken || !$("#trend-status-content", root)) return;
  const version = beginLocalRequest("trend-status");
  const isCurrent = () => state.page === "trend_tasks" && token === state.renderToken
    && isCurrentLocalRequest("trend-status", version);
  try {
    const status = await fetchStatus("trend");
    if (!isCurrent() || !updateTrendStatus(root, status)) return;
    state.pageData.trendTaskActive = Boolean(status.is_active);
    // A running trend job keeps its progress card and launch button current
    // without forcing the operator to leave and re-enter the page.
    if (status.is_active) scheduleRefresh("trend", () => refreshTrendStatus(), 5000);
    // The run button is replaced with the status fragment above.  Rebind its
    // existing submit handler through a click relay rather than reconstructing
    // the analysis form or discarding its in-progress values.
    const start = root._trendStartHandler;
    const startButton = $("#trend-start", root);
    if (typeof start === "function" && startButton?._adrTrendStartHandler !== start) {
      startButton?.addEventListener("click", start);
      if (startButton) startButton._adrTrendStartHandler = start;
    }
  } catch (error) {
    if (!isAbortError(error) && !error.sessionExpired && isCurrent()) {
      toast(localeText(`状态刷新失败：${error.message}`, `Status refresh failed: ${localizedError(error)}`), "error");
      if (state.pageData.trendTaskActive) {
        scheduleRefresh("trend", () => refreshTrendStatus(), 15000);
      }
    }
  }
}

function reportTypeLabel(type) {
  return ({
    daily: localeText("每日研究", "Daily Research"),
    trend: localeText("趋势研究", "Trend Research"),
    keyword_trend: localeText("关键词趋势", "Keyword Trend"),
    supplement: localeText("补充报告", "Supplement Report"),
  })[type] || type;
}

function reportGroupKey(type, source) {
  return `${type}:${source}`;
}

const REPORT_PRELOAD_DEFAULT = 50;
const REPORT_PRELOAD_MAX = 500;
const SCROLL_SELECT_MODELS = new Map();

function scrollSelect({ id, rows, selected, selectedItem, label, placeholder = "—", optionAttribute, valueAttribute }) {
  if (!rows.length) {
    return `<div class="scroll-select is-empty" aria-disabled="true"><span>${escapeHtml(placeholder)}</span></div>`;
  }
  SCROLL_SELECT_MODELS.set(id, { rows, label, optionAttribute, valueAttribute });
  const active = selectedItem || rows.find((item) => item.id === selected);
  const selectedLabel = active ? label(active) : placeholder;
  return `<details class="scroll-select" data-scroll-select="${escapeAttribute(id)}" data-selected-id="${escapeAttribute(selected || "")}"><summary><span>${escapeHtml(selectedLabel)}</span><i class="dropdown-chevron" aria-hidden="true"></i></summary><div class="scroll-select-options" role="listbox"></div></details>`;
}

function scrollSelectOptions(selector, model, rows) {
  const { scrollSelect: id, selectedId } = selector.dataset;
  return rows.map((item) => {
    const selected = item.id === selectedId;
    return `<button type="button" role="option" tabindex="-1" aria-selected="${selected}"${selected ? ' class="is-selected"' : ""} ${escapeAttribute(model.optionAttribute)}="${escapeAttribute(id)}" ${escapeAttribute(model.valueAttribute)}="${escapeAttribute(item.id)}">${escapeHtml(model.label(item))}</button>`;
  }).join("");
}

function bindScrollSelects(root) {
  $$('[data-scroll-select]', root).forEach((selector) => bindListboxDropdown(selector, { populate: () => {
    if (selector.dataset.optionsLoaded) return;
    const model = SCROLL_SELECT_MODELS.get(selector.dataset.scrollSelect);
    if (!model) return;
    $(".scroll-select-options", selector).innerHTML = scrollSelectOptions(selector, model, model.rows);
    selector.dataset.optionsLoaded = "1";
    applyLocale(selector);
  } }));
}

function reportPicker(title, icon, category, rows, selected, totals = {}) {
  const groups = new Map();
  rows.forEach((row) => {
    const source = String(row.source || "unknown");
    const groupKey = reportGroupKey(row.type, source);
    if (!groups.has(groupKey)) groups.set(groupKey, []);
    groups.get(groupKey).push(row);
  });
  const selectedGroup = selected ? reportGroupKey(selected.type, selected.source) : "";
  const active = groups.has(selectedGroup);
  const selections = state.pageData.reportSelections || {};
  const body = [...groups.entries()].sort(([, leftRows], [, rightRows]) => {
    const left = `${reportTypeLabel(leftRows[0].type)}:${leftRows[0].source_label || leftRows[0].source}`;
    const right = `${reportTypeLabel(rightRows[0].type)}:${rightRows[0].source_label || rightRows[0].source}`;
    return left.localeCompare(right);
  }).map(([groupKey, groupRows]) => {
    const saved = selections[groupKey];
    const selectedItem = groupKey === selectedGroup ? selected : null;
    const selectedHere = selectedItem?.id || (groupRows.some((item) => item.id === saved) ? saved : groupRows[0].id);
    const reportType = String(groupRows[0].type || "");
    const baseSourceLabel = reportType === "keyword_trend"
      ? reportTypeLabel(reportType)
      : String(groupRows[0].source_label || groupRows[0].source || "unknown");
    const sourceLabel = category === "other" && reportType !== "keyword_trend"
      ? `${reportTypeLabel(reportType)} · ${baseSourceLabel}`
      : baseSourceLabel;
    const total = formatNumber(Number(totals.group_totals?.[groupKey] ?? groupRows.length));
    return `<div class="report-picker-group">
      <div class="report-select-field">
        <span class="report-select-heading"><span>${escapeHtml(sourceLabel)}</span> <small class="report-group-count">${escapeHtml(total)}</small></span>
        ${scrollSelect({ id: groupKey, rows: groupRows, selected: selectedHere, selectedItem, label: (item) => item.label, optionAttribute: "data-report-select-option", valueAttribute: "data-report-id" })}
      </div>
    </div>`;
  }).join("");
  const count = reportCountLabel(Number(totals.category_totals?.[category] ?? rows.length));
  return `<div class="report-picker${active ? " is-selected" : ""}">
    <div class="report-picker-heading">
      <h3>${escapeHtml(icon)} ${escapeHtml(title)}</h3>
      <span class="report-count">${count}</span>
    </div>${body}
  </div>`;
}

function findAdjacentDailyReport(report, rows, relation) {
  if (!report?.id) return null;
  // ``list_reports`` returns each source newest first. A calendar day is
  // not a report identity: daily and supplement workflows can create several
  // independent batches on the same day. Move through actual report rows so
  // every batch remains reachable.
  const sameSource = rows.filter((item) => item.source === report.source);
  const current = sameSource.findIndex((item) => item.id === report.id);
  if (current < 0) return null;
  const offset = relation === "previous" ? 1 : -1;
  return sameSource[current + offset] || null;
}

function reportInfoHtml(report) {
  const metadata = report.type === "trend" && report.metadata && Object.keys(report.metadata).length
    ? `<details class="report-metadata"><summary>报告元数据</summary><div class="metric-grid compact-metrics">${report.metadata.keyword !== undefined ? `<div class="metric-card"><p>关键词</p><strong>${escapeHtml(report.metadata.keyword)}</strong></div>` : ""}${report.metadata.date_from && report.metadata.date_to ? `<div class="metric-card"><p>时间范围</p><strong>${escapeHtml(report.metadata.date_from)} → ${escapeHtml(report.metadata.date_to)}</strong></div>` : ""}${report.metadata.total_papers !== undefined ? `<div class="metric-card"><p>论文数量</p><strong>${escapeHtml(report.metadata.total_papers)}</strong></div>` : ""}</div></details>`
    : "";
  return `<div class="report-file-info report-preview-file">
    <div class="report-preview-identity">
      <div class="report-preview-labels">
        <strong>${escapeHtml(reportTypeLabel(report.type))}</strong>
        ${report.source_label || report.source ? `<span translate="no">${escapeHtml(report.source_label || report.source)}</span>` : ""}
      </div>
      <code class="report-preview-filename" translate="no">${escapeHtml(report.name)}</code>
    </div>
    <dl class="report-preview-file-stats">
      <div><dt>文件大小</dt><dd>${escapeHtml(formatBytes(report.size_bytes ?? NaN))}</dd></div>
      <div><dt>修改时间</dt><dd><time datetime="${escapeAttribute(report.modified_at || "")}">${escapeHtml(formatTime(report.modified_at))}</time></dd></div>
    </dl>
  </div>${metadata}`;
}

// Report preview sanitization & iframe builders live in /assets/report-preview.js.

// Previous/next navigation can reuse the sanitized report and math assets.
// Each preview adds its current theme and control channel to that markup.
const REPORT_HTML_CACHE = new Map();
const REPORT_HTML_CACHE_LIMIT = 2;
const REPORT_HTML_CACHE_MAX_CHARS = 4 * 1024 * 1024;
const REPORT_HTML_CACHE_TTL_MS = 90_000;

function clearReportHtmlCache() {
  REPORT_HTML_CACHE.clear();
}

async function fetchReportHtml(reportId, reportSignal) {
  const now = Date.now();
  const cached = REPORT_HTML_CACHE.get(reportId);
  if (cached && now - cached.fetchedAt < REPORT_HTML_CACHE_TTL_MS) {
    REPORT_HTML_CACHE.delete(reportId);
    REPORT_HTML_CACHE.set(reportId, cached);
    return cached.html;
  }
  if (cached) REPORT_HTML_CACHE.delete(reportId);
  const signals = [state.pageRequestController?.signal, reportSignal].filter(Boolean);
  const signal = signals.length ? AbortSignal.any(signals) : undefined;
  const rawHtml = await api(`/api/reports/${encodeURIComponent(reportId)}/file`, { signal });
  signal?.throwIfAborted();
  const html = buildReportMathHtml(rawHtml);
  if (html.length <= REPORT_HTML_CACHE_MAX_CHARS) {
    REPORT_HTML_CACHE.set(reportId, { html, fetchedAt: Date.now() });
    while (REPORT_HTML_CACHE.size > REPORT_HTML_CACHE_LIMIT) {
      REPORT_HTML_CACHE.delete(REPORT_HTML_CACHE.keys().next().value);
    }
  }
  return html;
}

function reportDirectoryMarkup(reports, selected, showNonArxiv) {
  const otherReports = Array.isArray(reports.other) ? reports.other : [];
  const toolbar = `<div class="toolbar">
    <label class="toggle-field"><span>显示非 arXiv 来源报告</span><input id="report-non-arxiv" type="checkbox" ${showNonArxiv ? "checked" : ""}/><i></i></label>
    <div class="report-directory-actions">
      <button id="reports-refresh" type="button" class="secondary-button">${localeText("刷新", "Refresh")}</button>
      <button id="reports-preview" type="button" class="secondary-button" ${selected ? 'aria-controls="report-preview"' : "disabled"}>${localeText("预览", "Preview")}</button>
    </div>
  </div>`;
  const browser = section("报告浏览", `${toolbar}<div class="report-grid">
    ${reportPicker(localeText("每日研究", "Daily Research"), "📅", "daily", reports.daily, selected, reports)}
    ${reportPicker(localeText("趋势研究", "Trend Research"), "🔬", "trend", reports.trend, selected, reports)}
    ${reportPicker(localeText("其他报告", "Other Reports"), "🗂", "other", otherReports, selected, reports)}
  </div>`, { icon: "📚" });
  return `${browser}${selected ? loadingSkeleton("正在加载报告预览…", "report", "report-preview") : ""}`;
}

function updateReportPickerSelection(root, report) {
  const groupKey = reportGroupKey(report.type, report.source);
  $$('[data-report-select-option]', root).forEach((option) => {
    if (option.dataset.reportSelectOption !== groupKey) return;
    const active = option.dataset.reportId === report.id;
    option.setAttribute("aria-selected", String(active));
    option.classList.toggle("is-selected", active);
  });
  const selector = $$('[data-scroll-select]', root).find((item) => item.dataset.scrollSelect === groupKey);
  const currentPicker = selector?.closest(".report-picker");
  $$(".report-picker", root).forEach((card) => card.classList.toggle("is-selected", card === currentPicker));
  if (selector) {
    const label = $("summary > span", selector);
    const model = SCROLL_SELECT_MODELS.get(groupKey);
    if (label) label.textContent = model?.label(report) || report.label;
    selector.dataset.selectedId = report.id;
    selector.open = false;
  }
}

function bindReportGroupPaging(directory, reports, all, showNonArxiv, signal) {
  const pagers = new Map();
  for (const selector of $$('[data-scroll-select]', directory)) {
    const groupKey = selector.dataset.scrollSelect;
    const model = SCROLL_SELECT_MODELS.get(groupKey);
    const category = groupKey.startsWith("daily:") ? "daily" : (groupKey.startsWith("trend:") ? "trend" : "other");
    const options = $(".scroll-select-options", selector);
    options.dataset.loadingLabel = localeText("正在读取报告…", "Loading reports…");
    let offset = model.rows.length;
    let total = Number(reports.group_totals?.[groupKey] ?? offset);
    const supportsCursor = Boolean(reports.group_cursors);
    let cursor = reports.group_cursors?.[groupKey] || null;
    let pending = null;
    const hasMore = () => !signal.aborted && (supportsCursor ? Boolean(cursor) : offset < total);

    const load = () => {
      if (pending || !hasMore()) return pending;
      const query = new URLSearchParams({ non_arxiv: showNonArxiv ? "1" : "0", group: groupKey });
      if (cursor) query.set("cursor", cursor);
      else query.set("offset", offset);
      options.setAttribute("aria-busy", "true");
      pending = api(`/api/reports?${query}`, { signal }).then((result) => {
        if (signal.aborted) return;
        const items = Array.isArray(result.items) ? result.items : [];
        if (supportsCursor) {
          cursor = result.next_cursor || null;
        } else {
          offset += items.length;
          total = items.length ? Number(result.total ?? total) : offset;
        }

        // A rewritten report can move to a new position within the archive.
        const known = new Set(model.rows.map((row) => row.id));
        const added = items.filter((item) => {
          if (known.has(item.id)) return false;
          known.add(item.id);
          return true;
        });
        model.rows.push(...added);
        reports[category].push(...added);
        all.push(...added);
        if (added.length && selector.dataset.optionsLoaded) {
          const fragment = document.createRange().createContextualFragment(scrollSelectOptions(selector, model, added));
          applyLocale(fragment);
          options.append(fragment);
        }
      }).finally(() => {
        options.removeAttribute("aria-busy");
        pending = null;
      });
      return pending;
    };

    const loadNearEnd = () => {
      if (!selector.open || !hasMore() || pending) return;
      const remaining = options.scrollHeight - options.clientHeight - options.scrollTop;
      if (remaining <= options.clientHeight / 2) runLocalRefresh(load());
    };
    selector.addEventListener("toggle", loadNearEnd, { signal });
    options.addEventListener("scroll", loadNearEnd, { passive: true, signal });
    pagers.set(groupKey, { hasMore, load });
  }
  return pagers;
}

function bindReportDirectory(root, reports, token, showNonArxiv, signal) {
  const all = [...reports.daily, ...reports.trend, ...(reports.other || [])];
  const directory = $("#reports-directory", root);
  bindScrollSelects(directory);
  const pagers = bindReportGroupPaging(directory, reports, all, showNonArxiv, signal);
  const retained = new Map();
  const retain = (report) => retained.set(reportGroupKey(report.type, report.source), report);
  if (reports.selection) retain(reports.selection.item);
  const find = (id) => all.find((item) => item.id === id) || [...retained.values()].find((item) => item.id === id);
  const previewReport = (report) => {
    const readSelection = all.some((row) => row.id === report.id) ? null : (previewSignal) => (
      reports.selection?.item.id === report.id
        ? reports.selection
        : api(reportSelectionUrl(report.id, showNonArxiv), { signal: previewSignal })
    );
    return loadReportPreview(
      report, reports, token, chooseReport, pagers.get(reportGroupKey(report.type, report.source)), readSelection,
    );
  };
  const chooseReport = (report) => {
    if (signal.aborted || !report) return;
    if (!all.some((row) => row.id === report.id)) retain(report);
    state.pageData.selectedReport = report.id;
    state.pageData.reportSelections[reportGroupKey(report.type, report.source)] = report.id;
    state.reportActionAbortController?.abort();
    state.reportActionAbortController = null;
    updateReportPickerSelection(root, report);
    const preview = $("#report-preview", root);
    if (preview) preview.outerHTML = loadingSkeleton("正在加载报告预览…", "report", "report-preview");
    else directory.insertAdjacentHTML("beforeend", loadingSkeleton("正在加载报告预览…", "report", "report-preview"));
    void previewReport(report);
  };
  $("#report-non-arxiv", root)?.addEventListener("change", (event) => {
    runLocalRefresh(refreshReportsDirectory(root, token, { showNonArxiv: event.target.checked }));
  }, { signal });
  $("#reports-refresh", root)?.addEventListener("click", () => {
    const showNonArxiv = Boolean($("#report-non-arxiv", root)?.checked);
    runLocalRefresh(refreshReportsDirectory(root, token, { showNonArxiv, forceRefresh: true }));
  }, { signal });
  directory.addEventListener("click", (event) => {
    const button = event.target.closest?.('[data-report-select-option]');
    if (button && directory.contains(button)) chooseReport(find(button.dataset.reportId));
  }, { signal });
  $("#reports-preview", directory).addEventListener("click", () => {
    let preview = $("#report-preview", directory);
    if (!preview || $(".error-message", preview)) {
      chooseReport(find(state.pageData.selectedReport));
      preview = $("#report-preview", directory);
    }
    if (!preview) return;
    const heading = $(".section-heading h2", preview) || preview;
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    preview.scrollIntoView({ block: "start" });
  }, { signal });
  return previewReport;
}

function reportSelectionUrl(id, showNonArxiv) {
  return `/api/reports?${new URLSearchParams({ selected: id, non_arxiv: showNonArxiv ? "1" : "0" })}`;
}

async function refreshReportsDirectory(root, token, {
  showNonArxiv = Boolean(state.pageData.showNonArxiv), forceRefresh = false,
} = {}) {
  const host = $("#reports-directory", root);
  if (!host) return;
  host._reportRefreshController?.abort();
  const controller = new AbortController();
  host._reportRefreshController = controller;
  const signal = AbortSignal.any([state.pageRequestController.signal, controller.signal]);
  const isCurrent = () => !signal.aborted && host.isConnected && token === state.renderToken;
  beginFragmentRefresh(host, "正在读取报告目录…");
  try {
    const requested = state.pageData.selectedReport || "";
    const query = new URLSearchParams({ non_arxiv: showNonArxiv ? "1" : "0", paged: "1" });
    if (requested) query.set("selected", requested);
    if (forceRefresh) query.set("refresh", "1");
    const reports = await api(`/api/reports?${query}`, { signal });
    if (!isCurrent()) return;
    const all = [...reports.daily, ...reports.trend, ...(reports.other || [])];
    let checked = requested;
    let selection = reports.selection;
    // The existing directory stays usable during a refresh. Honor a choice
    // made in it while the replacement directory was in flight.
    while (state.pageData.selectedReport && state.pageData.selectedReport !== checked) {
      checked = state.pageData.selectedReport;
      if (all.some((item) => item.id === checked)) break;
      selection = await api(reportSelectionUrl(checked, showNonArxiv), { signal });
      if (!isCurrent()) return;
    }
    const selectedId = state.pageData.selectedReport;
    reports.selection = selection?.item.id === selectedId ? selection : null;
    const report = all.find((item) => item.id === selectedId) || reports.selection?.item || all[0];
    if (forceRefresh) clearReportHtmlCache();
    state.reportActionAbortController?.abort();
    state.reportActionAbortController = null;
    state.pageData.showNonArxiv = showNonArxiv;
    state.pageData.selectedReport = report?.id || "";
    if (!state.pageData.reportSelections) state.pageData.reportSelections = {};
    host._reportPagingController?.abort();
    host._reportPagingController = new AbortController();
    const pagingSignal = AbortSignal.any([state.pageRequestController.signal, host._reportPagingController.signal]);
    SCROLL_SELECT_MODELS.clear();
    host.innerHTML = reportDirectoryMarkup(reports, report, showNonArxiv);
    bindCommon(host);
    const previewReport = bindReportDirectory(root, reports, token, showNonArxiv, pagingSignal);
    applyLocale(host);
    // The directory is usable as soon as its metadata arrives.  Load the
    // selected report independently so a large HTML preview never freezes
    // the picker or its current scroll position.
    finishFragmentRefresh(host);
    if (report) await previewReport(report);
    else {
      state.pageData.reportImmersive = false;
      document.body.classList.remove("has-immersive-report");
    }
  } catch (error) {
    if (!isCurrent()) return;
    const filter = $("#report-non-arxiv", root);
    if (filter) filter.checked = Boolean(state.pageData.showNonArxiv);
    throw error;
  } finally {
    if (isCurrent()) finishFragmentRefresh(host);
  }
}

async function renderReports(token) {
  const root = $("#page-root");
  if (state.reportViewerId) {
    root.innerHTML = `${pageHeader()}${loadingSkeleton("正在加载报告预览…", "report", "report-preview")}`;
    const report = await api(`/api/reports/${encodeURIComponent(state.reportViewerId)}/detail`);
    if (token !== state.renderToken) return;
    state.pageData.selectedReport = report.id;
    await loadReportPreview(report, null, token);
    return;
  }
  root.innerHTML = `${pageHeader()}<div id="reports-directory">${loadingSkeleton("正在读取报告目录…")}</div>`;
  await refreshReportsDirectory(root, token);
}

function reportZoteroUnavailable() {
  if (!secretConfigured("ZOTERO_API_KEY")) {
    return localeText("请先配置 Zotero API Key。", "Configure a Zotero API key first.");
  }
  if (!state.settings?.config?.zotero_save_collection_key) {
    return localeText("请先在 Zotero 页面选择保存目标文件夹。", "Choose a destination collection on the Zotero page first.");
  }
  return "";
}

async function handleReportPaperAction(port, action, report, papers) {
  const paper = papers.find((item) => action.card_token
    ? item.card_token === action.card_token
    : item.paper_id && item.source === action.source && item.paper_id === action.paper_id);
  if (!paper) return;
  if (action.type === "adr-report-zotero-save") {
    const identity = paper.card_token ? { card_token: paper.card_token } : { source: paper.source, paper_id: paper.paper_id };
    const reply = (saved, title = "", unavailable = "") => port.postMessage({ type: "adr-report-zotero-state", ...identity, saved, title, unavailable });
    const unavailable = reportZoteroUnavailable();
    if (unavailable) {
      reply(false, "", unavailable);
      toast(unavailable, "error");
      return;
    }
    try {
      const result = await api("/api/zotero/save-report-paper", { method: "POST", body: { report_token: report.id, ...identity } });
      reply(true, localeText("已收入 Zotero", "Saved to Zotero"));
      const itemState = result.duplicate
        ? localeText("条目已存在", "Item already existed")
        : localeText("条目已保存", "Item saved");
      const collection = result.collection_name || result.collection_key || "Zotero";
      const itemKey = result.item_key ? ` (${result.item_key})` : "";
      const pdfState = result.pdf_attached
        ? localeText("PDF 附件已附加", "PDF attachment added")
        : localeText("PDF 附件未附加", "PDF attachment not added");
      const pdfMessage = result.pdf_message ? ` · ${localizedString(result.pdf_message)}` : "";
      toast(`${localeText("Zotero：论文条目：", "Zotero: paper item: ")}${itemState} · ${collection}${itemKey}；${pdfState}${pdfMessage}`, result.pdf_attached ? "success" : "error");
    } catch (error) {
      reply(false);
      toast(localizedError(error), "error");
    }
    return;
  }
  if (action.type !== "adr-report-mark" || !paper.paper_id) return;
  if (!["like", "dislike", "none"].includes(action.preference)) return;
  const { source, paper_id, canonical_id, version, title, authors, categories } = paper;
  try {
    const saved = await api("/api/preferences", {
      method: "PUT", body: { source, paper_id, canonical_id, version, title, authors, categories, preference: action.preference },
    });
    paper.preference = saved.preference;
    port.postMessage({ type: "adr-report-mark-state", source, paper_id, preference: saved.preference });
    toast("论文偏好已保存。 ");
  } catch (error) {
    port.postMessage({ type: "adr-report-mark-state", source, paper_id, preference: paper.preference || "none" });
    toast(localizedError(error), "error");
  }
}

const REPORT_PREVIEW_ICONS = Object.freeze({
  ...NAVIGATION_ARROWS,
  expand: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"></path></svg>',
  compress: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 14h6v6M20 10h-6V4M14 10l7-7M10 14l-7 7"></path></svg>',
  external: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14 21 3"></path></svg>',
});

async function loadReportPreview(report, reports, token, chooseReport, pager, readSelection) {
  const preview = $("#report-preview");
  if (!preview) return;
  const requestVersion = beginLocalRequest("report-preview");
  state.reportActionAbortController?.abort();
  const reportActionController = new AbortController();
  state.reportActionAbortController = reportActionController;
  const { signal } = reportActionController;
  signal.addEventListener("abort", () => {
    if (state.page !== "reports") {
      state.pageData.reportImmersive = false;
      document.body.classList.remove("has-immersive-report");
    }
  }, { once: true });
  const isCurrent = () => !signal.aborted && preview.isConnected && token === state.renderToken
    && state.pageData.selectedReport === report.id && isCurrentLocalRequest("report-preview", requestVersion);
  try {
    const needsControls = can("configure") && ["daily", "supplement", "trend"].includes(report.type);
    const htmlRequest = fetchReportHtml(report.id, signal);
    const papersRequest = needsControls
      ? api(`/api/reports/${encodeURIComponent(report.id)}/papers`, { signal }).catch(() => null)
      : null;
    const [html, selection] = await Promise.all([htmlRequest, readSelection?.(signal)]);
    if (!isCurrent()) return;

    const adjacent = (direction) => readSelection ? selection?.[direction] : findAdjacentDailyReport(
      report,
      report.type === "daily" ? reports.daily : (reports.other || []).filter((item) => item.type === "supplement"),
      direction,
    );
    const navButtons = reports && ["daily", "supplement"].includes(report.type)
      ? `
        <button type="button" class="secondary-button report-tool-btn report-tool-icon-only"
          data-report-nav="previous" title="上一份报告" aria-label="上一份报告"
          ${adjacent("previous") || (!readSelection && pager?.hasMore()) ? "" : "disabled"}>${REPORT_PREVIEW_ICONS.previous}</button>
        <button type="button" class="secondary-button report-tool-btn report-tool-icon-only"
          data-report-nav="next" title="下一份报告" aria-label="下一份报告"
          ${adjacent("next") ? "" : "disabled"}>${REPORT_PREVIEW_ICONS.next}</button>
      `
      : "";
    const isImmersive = Boolean(state.pageData.reportImmersive);
    const immersiveTitle = isImmersive ? "退出沉浸阅读" : "沉浸宽屏阅读";
    const immersiveButton = `<button type="button" id="report-immersive-toggle"
      class="secondary-button report-tool-btn report-tool-icon-only${isImmersive ? " is-active" : ""}"
      aria-pressed="${isImmersive}" aria-label="沉浸宽屏阅读" title="${immersiveTitle}">${isImmersive ? REPORT_PREVIEW_ICONS.compress : REPORT_PREVIEW_ICONS.expand}</button>`;
    const viewerLink = reports
      ? `<a id="report-open-window" class="secondary-button report-tool-btn report-tool-icon-only" href="/reports/${encodeURIComponent(report.id)}" target="_blank" rel="noopener noreferrer" title="新窗口打开" aria-label="新窗口打开">${REPORT_PREVIEW_ICONS.external}</a>`
      : `<a class="secondary-button report-tool-btn" href="/#content/reports">${localeText("报告浏览", "Report Browser")}</a>`;
    const previewActions = `<div class="report-preview-actions">${navButtons}${immersiveButton}${viewerLink}</div>`;
    // ``#report-preview`` starts as a loading placeholder.  Drop that class
    // once real content arrives; retaining it wraps the full preview card in
    // a second, oversized dashed border.
    preview.className = "report-preview-host";
    preview.innerHTML = section(
      "报告预览",
      `${reportInfoHtml(report)}<iframe class="report-frame" sandbox="allow-scripts allow-popups" referrerpolicy="no-referrer" title="报告预览"></iframe>`,
      { className: `report-preview-card${isImmersive ? " is-immersive" : ""}`, actions: previewActions },
    );
    document.body.classList.toggle("has-immersive-report", isImmersive);
    const card = $(".report-preview-card", preview);
    const immersiveToggle = $("#report-immersive-toggle", preview);
    const setImmersive = (nextState) => {
      const enabled = Boolean(nextState);
      state.pageData.reportImmersive = enabled;
      card?.classList.toggle("is-immersive", enabled);
      document.body.classList.toggle("has-immersive-report", enabled);
      if (immersiveToggle) {
        immersiveToggle.classList.toggle("is-active", enabled);
        immersiveToggle.setAttribute("aria-pressed", String(enabled));
        const tip = enabled ? "退出沉浸阅读" : "沉浸宽屏阅读";
        state.originalAttributes.get(immersiveToggle)?.set("title", tip);
        immersiveToggle.title = localizedString(tip);
        immersiveToggle.innerHTML = enabled ? REPORT_PREVIEW_ICONS.compress : REPORT_PREVIEW_ICONS.expand;
      }
    };
    immersiveToggle?.addEventListener("click", () => setImmersive(!state.pageData.reportImmersive));
    window.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.pageData.reportImmersive) setImmersive(false);
    }, { signal });
    const frame = $(".report-frame", preview);
    async function navigateReport(button) {
      const direction = button.dataset.reportNav;
      let target = adjacent(direction);
      if (!target && direction === "previous" && !readSelection && pager?.hasMore()) {
        button.disabled = true;
        try {
          await pager.load();
        } finally {
          target = adjacent(direction);
          button.disabled = !target && !pager.hasMore();
        }
      }
      if (target && isCurrent()) chooseReport(target);
    }
    $$('[data-report-nav]', preview).forEach((button) => button.addEventListener("click", () => runLocalRefresh(navigateReport(button))));
    applyLocale(preview);
    // The sandbox has an opaque origin. Authenticate its ready message and
    // send paper data on a port tied to the original report document.
    let controlsToken = needsControls ? crypto.getRandomValues(new Uint32Array(4)).join("-") : "";
    window.addEventListener("message", async (event) => {
      if (!isCurrent() || event.source !== frame.contentWindow || event.origin !== "null") return;
      const action = event.data || {};
      if (action.type === "adr-report-open-arxiv") {
        if (navigator.userActivation?.isActive === false) return;
        const url = reportArxivUrl(action.url);
        if (url) window.open(url, "_blank", "noopener,noreferrer");
        return;
      }
      const [port] = event.ports;
      if (action.type !== "adr-report-controls-ready" || !port || !controlsToken || action.token !== controlsToken) return;
      controlsToken = "";
      signal.addEventListener("abort", () => port.close(), { once: true });
      const response = await papersRequest;
      const papers = Array.isArray(response?.items)
        ? response.items.filter((paper) => paper?.source && (paper.paper_id || paper.card_token))
        : [];
      if (!isCurrent()) {
        port.close();
        return;
      }
      port.onmessage = ({ data }) => {
        if (data && isCurrent() && can("configure")) void handleReportPaperAction(port, data, report, papers);
      };
      port.postMessage({
        candidates: papers.map(({ title, url, card_index, source, paper_id, card_token, preference }) => (
          { title, url, card_index, source, paper_id, card_token, preference }
        )),
        labels: {
          favorite: localeText("收藏论文", "Favorite paper"),
          like: localeText("喜欢", "Like"),
          dislike: localeText("不感兴趣", "Not interested"),
          zotero: localeText("收入 Zotero", "Save to Zotero"),
          preferenceUnavailable: localeText("缺少记录偏好所需的论文标识。", "A paper identifier is required to record preferences."),
          preferenceReadFailed: localeText("暂时无法读取偏好，请刷新报告后重试。", "Paper preferences are temporarily unavailable. Refresh the report to retry."),
          unavailable: response
            ? localeText("无法识别这张卡片的论文。", "This card could not be matched to a paper.")
            : localeText("论文操作加载失败，请刷新报告。", "Paper actions could not load. Refresh the report to retry."),
        },
        zoteroAvailable: !reportZoteroUnavailable(),
      });
    }, { signal });
    frame.addEventListener("load", () => syncReportAppearance(frame), { signal });
    frame.srcdoc = buildReportPreviewHtml(html, controlsToken);
  } catch (error) {
    if (!isCurrent() || isAbortError(error)) return;
    reportActionController.abort();
    state.pageData.reportImmersive = false;
    document.body.classList.remove("has-immersive-report");
    preview.className = "report-preview-host";
    preview.innerHTML = section("报告预览", `<p class="error-message">${escapeHtml(localizedError(error))}</p>`);
    applyLocale(preview);
  }
}

function favoritePaperTitle(row) {
  const fallback = String(row.source || "").toLowerCase() === "arxiv" && row.paper_id
    ? `https://arxiv.org/abs/${row.paper_id}`
    : null;
  const url = safeExternalUrl(row.url) || fallback;
  return url
    ? `<a href="${escapeAttribute(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(row.title || row.paper_id)}</a>`
    : escapeHtml(row.title || row.paper_id);
}

// Inner content of #favorite-papers-region. The region itself is rendered by
// renderFavorites() so that paging replaces its content instead of nesting a
// second element with the same id.
function favoritePapersMarkup(data, limit) {
  const likedRows = Array.isArray(data.liked) ? data.liked : [];
  const pager = remotePager({
    total: Number(data.liked_total ?? data.counts?.like ?? likedRows.length), offset: Number(data.liked_offset ?? 0),
    count: likedRows.length, limit, prevId: "favorite-page-prev", nextId: "favorite-page-next",
  });
  let list = '<p class="empty-state">暂无收藏论文。</p>';
  if (likedRows.length) {
    const columns = [
      { label: "收藏时间", value: (row) => formatTime(row.updated_at) },
      { label: "论文", html: favoritePaperTitle },
      { label: "来源", html: (row) => `<span class="source-badge">${escapeHtml(row.source || "—")}</span>` },
      { label: "论文标识", html: (row) => `<code class="paper-identifier">${escapeHtml(row.paper_id || "—")}</code>` },
    ];
    const head = columns.map((column) => `<th>${escapeHtml(column.label)}</th>`).join("");
    const body = likedRows.map((row) => `<tr>${columns.map((column) => `<td><span class="table-cell-label">${escapeHtml(column.label)}</span>${column.html ? column.html(row) : escapeHtml(column.value(row))}</td>`).join("")}</tr>`).join("");
    // Same card structure as pagedTableMarkup() so the favourite-specific
    // column, link and narrow-width rules in app.css keep applying.
    list = `<div class="favorite-papers-table"><div class="table-wrap">${tableScroll(`<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`)}${pager}</div></div>`;
  }
  return list;
}

async function loadFavoritePage(root, token, offset, limit) {
  const host = $("#favorite-papers-region", root);
  if (!host) return;
  const isCurrent = () => host.isConnected && token === state.renderToken && state.page === "favorites";
  host.innerHTML = loadingSkeleton("正在读取收藏论文…", "table");
  applyLocale(host);
  try {
    const data = await api(`/api/favorites?offset=${offset}&limit=${limit}`);
    if (!isCurrent()) return;
    state.pageData.favoriteOffset = Number(data.liked_offset ?? offset);
    state.pageData.favoritePageSize = limit;
    host.innerHTML = favoritePapersMarkup(data, limit);
    bindFavoritePaperPager(root, token, limit);
    applyLocale(host);
  } catch (error) {
    if (!isCurrent() || isAbortError(error) || error.sessionExpired) return;
    host.innerHTML = `<p class="error-message">${escapeHtml(localizedError(error))}</p><div class="action-row"><button id="favorite-page-retry" type="button" class="secondary-button compact-button">重试</button></div>`;
    $("#favorite-page-retry", host)?.addEventListener("click", () => loadFavoritePage(root, token, offset, limit));
    applyLocale(host);
  }
}

function bindFavoritePaperPager(root, token, limit) {
  const host = $("#favorite-papers-region", root);
  if (!host) return;
  const offset = Number(state.pageData.favoriteOffset || 0);
  bindPageSize(host, (size) => loadFavoritePage(root, token, 0, size));
  $("#favorite-page-prev", host)?.addEventListener("click", () => loadFavoritePage(root, token, Math.max(0, offset - limit), limit));
  $("#favorite-page-next", host)?.addEventListener("click", () => loadFavoritePage(root, token, offset + limit, limit));
}

async function renderFavorites(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}${loadingSkeleton("正在读取收藏数据…")}`;
  const offset = Math.max(0, Number(state.pageData.favoriteOffset || 0));
  const limit = state.pageData.favoritePageSize || DEFAULT_PAGE_SIZE;
  const data = await api(`/api/favorites?offset=${offset}&limit=${limit}`);
  if (token !== state.renderToken) return;
  state.pageData.favoriteOffset = Number(data.liked_offset ?? offset);
  const settingsCard = favoritesSettingsCard();
  if (!data.available) {
    root.innerHTML = `${pageHeader()}${section("收藏", '<p class="empty-state">SQLite 数据库尚未创建；运行一次每日研究或导入历史后即可查看。</p>', { icon: "⭐" })}${divider()}${settingsCard}`;
  } else {
    const likeCount = Number(data.counts?.like || 0);
    const dislikeCount = Number(data.counts?.dislike || 0);
    if (!likeCount && !dislikeCount) {
      root.innerHTML = `${pageHeader()}${section("收藏", '<p class="empty-state">尚未标记论文。可在每日研究报告的论文卡片中标记收藏或不喜欢。</p>', { icon: "⭐" })}${divider()}${settingsCard}`;
    } else {
      root.innerHTML = `${pageHeader()}${section("收藏的论文", `${metrics([{ label: "👍 收藏", value: formatNumber(likeCount) }, { label: "👎 不喜欢", value: formatNumber(dislikeCount) }])}<div id="favorite-papers-region">${favoritePapersMarkup(data, limit)}</div>`, { icon: "⭐" })}${divider()}${section("收藏画像", `<div class="form-grid two"><div><p class="scroll-list-label">收藏作者 Top</p>${nativeScrollTable([{ label: "作者", key: "name" }, { label: "收藏次数", key: "count" }], data.authors || [], { empty: "暂无收藏作者统计", visibleRows: 10 })}</div><div><p class="scroll-list-label">收藏关键词</p>${nativeScrollTable([{ label: "关键词", key: "keyword" }, { label: "次数", key: "count" }], data.keywords || [], { empty: "暂无收藏关键词统计", visibleRows: 10 })}</div></div>`, { icon: "🧩" })}${divider()}${settingsCard}`;
    }
  }
  bindCommon(root);
  bindFavoriteActions(root);
  bindFavoritePaperPager(root, token, limit);
}

function favoritesSettingsCard() {
  if (!can("configure")) return "";
  return section("自动收藏及格论文", `<div class="action-row"><button id="favorite-collect-qualified" type="button" class="primary-button">收藏所有通过论文</button></div>`, { icon: "⚙️", saveHint: true, toggle: field({ label: "自动收藏及格论文", key: "auto_favorite_qualified_papers", type: "checkbox", fallback: true, compact: true }) });
}

function qualifiedFavoritesMessage(result) {
  const scanned = formatNumber(result.scanned);
  const added = formatNumber(result.added);
  return state.language === "en"
    ? `Scanned ${scanned} scored papers; added ${added} favorites.`
    : `已扫描 ${scanned} 篇评分论文，新增收藏 ${added} 篇。`;
}

async function collectQualifiedFavorites(button) {
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = localeText("正在扫描…", "Scanning…");
  try {
    const result = await api("/api/favorites/collect", { method: "POST", body: {} });
    toast(qualifiedFavoritesMessage(result), "success");
    if (state.page === "favorites") {
      state.pageData.favoriteOffset = 0;
      await renderFavorites(state.renderToken);
    }
  } catch (error) {
    toast(error.message, "error");
  } finally {
    if (document.body.contains(button)) {
      button.disabled = false;
      button.textContent = originalLabel;
    }
  }
}

function bindFavoriteActions(root) {
  $("#favorite-collect-qualified", root)?.addEventListener("click", (event) => {
    void collectQualifiedFavorites(event.currentTarget);
  });
}

function remotePager({ total, offset, count, limit, prevId, nextId }) {
  const totalCount = Math.max(Number(total) || 0, offset + count);
  const start = count ? offset + 1 : 0;
  const end = offset + count;
  const range = `${formatNumber(start)}–${formatNumber(end)}`;
  return pagerMarkup({
    size: limit, position: localeText(`第 ${range} 条`, `Showing ${range}`), detail: pagerCountLabel(totalCount),
    previous: { attribute: "id", value: prevId, disabled: offset <= 0 },
    next: { attribute: "id", value: nextId, disabled: end >= totalCount || !count },
  });
}

function pagedItemsMarkup(id, items, empty = "暂无数据") {
  const entry = state.tables[id] || { size: DEFAULT_PAGE_SIZE, page: 0 };
  state.tables[id] = entry;
  const pages = Math.max(1, Math.ceil(items.length / entry.size));
  entry.page = Math.min(entry.page, pages - 1);
  const visible = items.slice(entry.page * entry.size, (entry.page + 1) * entry.size);
  if (!items.length) return `<p class="empty-state">${escapeHtml(empty)}</p>`;
  return visible.join("") + localPager(id, entry, pages, items.length);
}

function pagedItems(key, items, empty = "暂无数据") {
  const id = tableId(key);
  state.pagedRenderers.set(id, () => pagedItemsMarkup(id, items, empty));
  return `<div class="paged-items-host" data-paged-host="${escapeAttribute(id)}">${pagedItemsMarkup(id, items, empty)}</div>`;
}

function searchParamsFromState() {
  const values = state.pageData.search || { query: "", source: "", completed_from: "", completed_to: "", min_score: "", liked_only: false, page: 0, size: 20 };
  state.pageData.search = values;
  const params = new URLSearchParams({ query: values.query, limit: String(values.size), offset: String(values.page * values.size) });
  if (values.source) params.set("source", values.source);
  if (values.completed_from) params.set("completed_from", values.completed_from);
  if (values.completed_to) params.set("completed_to", values.completed_to);
  if (values.min_score) params.set("min_score", values.min_score);
  if (values.liked_only) params.set("liked_only", "true");
  params.set("summary", "1");
  return params;
}

function sourceVariantCard(variant) {
  const statuses = [
    variant.strategy_id ? localeText(`策略：${variant.strategy_id}`, `Strategy: ${variant.strategy_id}`) : "",
    variant.score_status ? localeText(`评分：${variant.score_status}`, `Scoring: ${variant.score_status}`) : "",
    variant.translation_status ? localeText(`翻译：${variant.translation_status}`, `Translation: ${variant.translation_status}`) : "",
    variant.analysis_status ? localeText(`分析：${variant.analysis_status}`, `Analysis: ${variant.analysis_status}`) : "",
  ].filter(Boolean).join(" · ");
  const url = safeExternalUrl(variant.url);
  const pdfUrl = safeExternalUrl(variant.pdf_url);
  const analysis = variant.analysis && typeof variant.analysis === "object" && Object.keys(variant.analysis).length
    ? `<details class="paper-analysis"><summary>深度分析</summary><pre>${escapeHtml(JSON.stringify(variant.analysis, null, 2))}</pre></details>`
    : "";
  return `<article class="paper-variant"><h4>${escapeHtml(variant.source || "—")} · ${escapeHtml(formatTime(variant.completed_at) || localeText("未完成", "Incomplete"))}</h4>${statuses ? `<p class="muted">${escapeHtml(statuses)}</p>` : ""}${variant.tldr ? `<p><strong>TL;DR：</strong>${escapeHtml(variant.tldr)}</p>` : ""}${variant.abstract_cn ? `<p><strong>中文摘要：</strong>${escapeHtml(variant.abstract_cn)}</p>` : ""}${variant.extracted_keywords?.length ? `<p><strong>关键词：</strong>${escapeHtml(variant.extracted_keywords.join(" · "))}</p>` : ""}${analysis}${variant.last_error ? `<p class="error-message">${escapeHtml(localeText("问题：", "Issue: "))}${escapeHtml(variant.last_error)}</p>` : ""}${url || pdfUrl ? `<p>${url ? `<a href="${escapeAttribute(url)}" target="_blank" rel="noopener noreferrer">论文页面</a>` : ""}${url && pdfUrl ? " · " : ""}${pdfUrl ? `<a href="${escapeAttribute(pdfUrl)}" target="_blank" rel="noopener noreferrer">PDF</a>` : ""}</p>` : ""}${variant.report_path ? `<p class="muted">${escapeHtml(localeText("报告路径：", "Report path: "))}${escapeHtml(variant.report_path)}</p>` : ""}</article>`;
}

function paperDetailsMarkup(item) {
  const url = safeExternalUrl(item.url);
  const pdfUrl = safeExternalUrl(item.pdf_url);
  const variants = (item.variants || []).map(sourceVariantCard).join("");
  return `${item.authors?.length ? `<p><strong>作者：</strong>${escapeHtml(item.authors.slice(0, 12).join(", "))}</p>` : ""}${item.tldr ? `<p><strong>TL;DR：</strong>${escapeHtml(item.tldr)}</p>` : ""}${(item.merged_keywords || item.extracted_keywords)?.length ? `<p><strong>合并关键词：</strong>${escapeHtml((item.merged_keywords || item.extracted_keywords).join(" · "))}</p>` : ""}${item.categories?.length ? `<p class="muted">${escapeHtml(localeText("分类：", "Categories: "))}${escapeHtml(item.categories.join(" "))}</p>` : ""}${url || pdfUrl ? `<p>${url ? `<a href="${escapeAttribute(url)}" target="_blank" rel="noopener noreferrer">arXiv / 论文页面</a>` : ""}${url && pdfUrl ? " ｜ " : ""}${pdfUrl ? `<a href="${escapeAttribute(pdfUrl)}" target="_blank" rel="noopener noreferrer">PDF</a>` : ""}</p>` : ""}${variants ? `<div class="paper-variants"><h3>来源变体</h3>${variants}</div>` : ""}`;
}

function paperCard(item, summaryOnly) {
  const score = item.total_score !== null && item.total_score !== undefined && item.total_score !== "" && Number.isFinite(Number(item.total_score)) ? Number(item.total_score).toFixed(1) : "—";
  const qualification = item.is_qualified === true
    ? localeText("已通过", "Qualified")
    : item.is_qualified === false
      ? localeText("未通过", "Not qualified")
      : localeText("未评分", "Unscored");
  const preference = item.preference === "like"
    ? localeText("已收藏", "Favorited")
    : item.preference === "dislike" ? localeText("不喜欢", "Disliked") : "";
  const badges = `<span class="paper-status${item.is_qualified === true ? " is-positive" : ""}">${escapeHtml(qualification)}</span>${preference ? `<span class="paper-status${item.preference === "like" ? " is-positive" : ""}">${escapeHtml(preference)}</span>` : ""}`;
  const sources = (item.sources || [item.source]).filter(Boolean).join(", ");
  const metadata = [
    localeText(`来源：${sources || "—"}`, `Source: ${sources || "—"}`),
    localeText(`完成：${formatTime(item.completed_at) || "—"}`, `Completed: ${formatTime(item.completed_at) || "—"}`),
    item.published_date ? localeText(`发布：${item.published_date}`, `Published: ${item.published_date}`) : "",
    item.strategy_id ? localeText(`策略：${item.strategy_id}`, `Strategy: ${item.strategy_id}`) : "",
  ].filter(Boolean).join(" ｜ ");
  return `<details class="paper-card"><summary><span class="score-pill">${score}</span><strong>${escapeHtml(item.title)}</strong><small class="paper-statuses">${badges}</small><small>${escapeHtml(metadata)}</small></summary><div class="paper-content">${summaryOnly ? "" : paperDetailsMarkup(item)}</div></details>`;
}

function bindPaperDetail(card, item) {
  const content = $(".paper-content", card);
  const query = new URLSearchParams({ source: item.source || "", paper_id: item.paper_id || "" });
  const endpoint = `/api/papers/${encodeURIComponent(item.entity_id)}?${query}`;
  let loading = false;
  let loaded = false;
  async function load() {
    if (!card.open || loading || loaded) return;
    loading = true;
    content.innerHTML = '<p class="muted" role="status">正在读取论文详情…</p>';
    applyLocale(content);
    try {
      const detail = await api(endpoint);
      if (!card.isConnected) return;
      content.innerHTML = paperDetailsMarkup(detail);
      loaded = true;
    } catch (error) {
      if (!card.isConnected || isAbortError(error) || error.sessionExpired) return;
      const retry = error.status === 404 ? "" : '<button type="button" class="secondary-button compact-button">重试</button>';
      content.innerHTML = `<p class="error-message" role="alert">${escapeHtml(localizedError(error))}</p>${retry}`;
      $("button", content)?.addEventListener("click", load);
    } finally {
      loading = false;
    }
    applyLocale(content);
  }
  card.addEventListener("toggle", load);
}

const PAPER_SEARCH_UNAVAILABLE = '<p class="info-box">SQLite 数据库尚未创建；运行一次每日研究或导入历史后即可检索。</p>';

function setPaperSearchSources(select, sources) {
  if (!Array.isArray(sources)) return;
  const selected = select.value;
  const options = [...sources];
  if (selected && !options.includes(selected)) options.unshift(selected);
  if (select.options.length === options.length + 1
      && options.every((source, index) => source === select.options[index + 1].value)) return;
  select.replaceChildren(select.options[0], ...options.map((source) => new Option(source, source)));
  select.value = selected;
}

async function renderPaperSearch(token) {
  const root = $("#page-root");
  const values = state.pageData.search || { query: "", source: "", completed_from: "", completed_to: "", min_score: "", liked_only: false, page: 0, size: 20 };
  const selectedSource = values.source ? `<option value="${escapeAttribute(values.source)}" selected>${escapeHtml(values.source)}</option>` : "";
  root.innerHTML = `${pageHeader()}${section("检索条件", `<div class="form-grid two"><label class="form-field"><span>关键词</span><input id="search-query" value="${escapeAttribute(values.query)}" placeholder="标题、摘要、TL;DR 或关键词" /></label><label class="form-field"><span>来源</span><select id="search-source"><option value="">全部来源</option>${selectedSource}</select></label><label class="form-field"><span>完成日期开始</span><input id="search-from" type="date" value="${escapeAttribute(values.completed_from)}" /></label><label class="form-field"><span>完成日期结束</span><input id="search-to" type="date" value="${escapeAttribute(values.completed_to)}" /></label><label class="form-field"><span>最低分数</span><input id="search-score" type="number" step="0.5" value="${escapeAttribute(values.min_score)}" /></label><label class="toggle-field"><span>仅收藏论文</span><input id="search-liked" type="checkbox" ${values.liked_only ? "checked" : ""}/><i></i></label></div><div class="action-row"><button id="search-run" class="primary-button">搜索</button></div>`, { icon: "🔍" })}<div id="search-results"></div>`;
  const sourceSelect = $("#search-source", root);
  const target = $("#search-results", root);
  const button = $("#search-run", root);
  decorateNativeSelects(root);
  button.addEventListener("click", () => {
    state.pageData.search = { ...values, query: $("#search-query").value, source: sourceSelect.value, completed_from: $("#search-from").value, completed_to: $("#search-to").value, min_score: $("#search-score").value, liked_only: $("#search-liked").checked, page: 0, size: values.size, executed: true };
    void loadSearchResults(token);
  });
  $("#search-query", root).addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!event.repeat) button.click();
  });
  if (values.executed) return loadSearchResults(token);

  const sourcesVersion = beginLocalRequest("search-sources");
  try {
    const result = await api("/api/papers?sources_only=1");
    if (token !== state.renderToken || !isCurrentLocalRequest("search-sources", sourcesVersion)) return;
    if (result.available) setPaperSearchSources(sourceSelect, result.sources);
    else if (!state.pageData.search?.executed) {
      target.innerHTML = PAPER_SEARCH_UNAVAILABLE;
      applyLocale(target);
    }
  } catch (error) {
    if (token !== state.renderToken || state.pageData.search?.executed) return;
    target.innerHTML = `<p class="error-message">${escapeHtml(error.message)}</p>`;
    applyLocale(target);
  }
}

async function loadSearchResults(token) {
  const target = $("#search-results"); if (!target) return;
  // Rapid page/search clicks issue overlapping requests; only the newest one
  // may write the result list, otherwise an earlier response can replace a
  // later page while the pager state has already moved on.
  const requestVersion = beginLocalRequest("search-results");
  target.innerHTML = loadingSkeleton("正在检索 SQLite 历史库…");
  applyLocale(target);
  try {
    const values = state.pageData.search;
    const result = await api(`/api/papers?${searchParamsFromState()}`);
    if (token !== state.renderToken || !isCurrentLocalRequest("search-results", requestVersion)) return;
    if (!result.available) {
      target.innerHTML = PAPER_SEARCH_UNAVAILABLE;
      applyLocale(target);
      return result;
    }
    beginLocalRequest("search-sources");
    setPaperSearchSources($("#search-source"), result.sources);
    const pages = Math.max(1, Math.ceil(result.total / values.size));
    const pager = pages > 1 ? pagerMarkup({
      position: pageNumberLabel(values.page + 1, pages),
      detail: localeText(`每页 ${values.size} 篇`, `${values.size} papers per page`),
      previous: { attribute: "id", value: "search-prev", disabled: values.page === 0 },
      next: { attribute: "id", value: "search-next", disabled: values.page >= pages - 1 },
    }) : "";
    const resultTitle = localeText(`检索结果（共 ${result.total} 篇匹配）`, `Search results (${result.total} matches)`);
    const items = result.items || [];
    const summaryOnly = result.summary === true;
    target.innerHTML = section(resultTitle, `${items.length ? items.map((item) => paperCard(item, summaryOnly)).join("") : '<p class="empty-state">没有匹配的论文。</p>'}${pager}`);
    if (summaryOnly) {
      $$(".paper-card", target).forEach((card, index) => bindPaperDetail(card, items[index]));
    }
    applyLocale(target);
    $("#search-prev")?.addEventListener("click", () => { values.page -= 1; loadSearchResults(token); });
    $("#search-next")?.addEventListener("click", () => { values.page += 1; loadSearchResults(token); });
    return result;
  } catch (error) {
    if (token !== state.renderToken || !isCurrentLocalRequest("search-results", requestVersion)) return;
    target.innerHTML = `<p class="error-message">${escapeHtml(error.message)}</p>`;
    applyLocale(target);
  }
}

function weightedEntries(configKey, legacyNamesKey, legacyValueKey, nameKey, valueKey, fallbackValue) {
  const supplied = configValue(configKey, null);
  if (Array.isArray(supplied)) {
    return supplied
      .filter((item) => item && typeof item === "object" && String(item[nameKey] || "").trim())
      .map((item) => ({ [nameKey]: String(item[nameKey]).trim(), [valueKey]: Number(item[valueKey]) }));
  }
  const names = configValue(legacyNamesKey, []);
  const sharedValue = Number(configValue(legacyValueKey, fallbackValue));
  return Array.isArray(names)
    ? names.filter((name) => String(name || "").trim()).map((name) => ({ [nameKey]: String(name).trim(), [valueKey]: sharedValue }))
    : [];
}

function weightedEntryEditor({ id, entries, nameKey, valueKey, nameLabel, valueLabel, placeholder, min = 0, max = 1, step = 0.05, addLabel = "添加" }) {
  const localizedName = localizedString(nameLabel);
  const listAriaLabel = localeText(`${nameLabel}列表`, `${localizedName} list`);
  const emptyLabel = state.language === "en"
    ? (nameLabel === "关键词" ? "No keywords added" : nameLabel === "作者" ? "No authors added" : `No ${localizedName.toLowerCase()} entries added`)
    : `${nameLabel}尚未添加`;
  const cards = entries.length
    ? entries.map((entry, index) => `<span class="weighted-entry-card"><span>${escapeHtml(entry[nameKey])}</span><small>${escapeHtml(Number(entry[valueKey]).toFixed(2))}</small><button type="button" data-weighted-entry-remove="${escapeAttribute(id)}" data-weighted-entry-index="${index}" aria-label="${escapeAttribute(localeText(`移除 ${entry[nameKey]}`, `Remove ${entry[nameKey]}`))}">×</button></span>`).join("")
    : `<span class="tag-select-placeholder">${escapeHtml(emptyLabel)}</span>`;
  return `<div id="${escapeAttribute(id)}" class="weighted-entry-editor"><div class="weighted-entry-box" aria-label="${escapeAttribute(listAriaLabel)}"><div class="weighted-entry-cards">${cards}</div></div><div class="weighted-entry-add"><label class="form-field"><span>${escapeHtml(nameLabel)}</span><input id="${escapeAttribute(id)}-name" maxlength="500" placeholder="${escapeAttribute(placeholder)}" /></label><label class="form-field narrow-number-field"><span>${escapeHtml(valueLabel)}</span><input id="${escapeAttribute(id)}-value" type="number" min="${min}" max="${max}" step="${step}" value="${escapeAttribute(step === 0.05 ? 1 : 5)}" /></label><button type="button" class="secondary-button" data-weighted-entry-add="${escapeAttribute(id)}">${escapeHtml(addLabel)}</button></div></div>`;
}

function replaceWeightedEntryEditor(root, options) {
  const host = $(`#${options.id}`, root);
  if (!host) return;
  host.outerHTML = weightedEntryEditor(options);
  bindWeightedEntryEditor(root, options);
  applyLocale($(`#${options.id}`, root));
}

function bindWeightedEntryEditor(root, options) {
  const { id, configKey, legacyNamesKey, legacyValueKey, nameKey, valueKey, fallbackValue, min = 0, max = 1 } = options;
  const currentEntries = () => weightedEntries(configKey, legacyNamesKey, legacyValueKey, nameKey, valueKey, fallbackValue);
  const persist = (entries) => {
    state.draft.config[configKey] = entries;
    state.draft.config[legacyNamesKey] = entries.map((entry) => entry[nameKey]);
    markConfigurationDirty();
  };
  $(`[data-weighted-entry-add="${id}"]`, root)?.addEventListener("click", () => {
    const name = String($(`#${id}-name`, root)?.value || "").trim();
    const numericValue = Number($(`#${id}-value`, root)?.value);
    const localizedName = localizedString(options.nameLabel).toLowerCase();
    const localizedValue = localizedString(options.valueLabel);
    if (!name) return toast(localeText(`请填写${options.nameLabel}。`, `Enter ${localizedName}.`), "error");
    if (!Number.isFinite(numericValue) || numericValue < min || numericValue > max) {
      return toast(localeText(
        `${options.valueLabel}必须在 ${min}–${max} 之间。`,
        `${localizedValue} must be between ${min} and ${max}.`,
      ), "error");
    }
    const entries = currentEntries();
    if (entries.some((entry) => entry[nameKey].localeCompare(name, undefined, { sensitivity: "accent" }) === 0)) {
      return toast(localeText(`${options.nameLabel}已存在。`, `${localizedName} already exists.`), "error");
    }
    entries.push({ [nameKey]: name, [valueKey]: numericValue });
    persist(entries);
    replaceWeightedEntryEditor(root, { ...options, entries });
  });
  $$(`[data-weighted-entry-remove="${id}"]`, root).forEach((button) => button.addEventListener("click", () => {
    const index = Number(button.dataset.weightedEntryIndex);
    const entries = currentEntries();
    if (!Number.isInteger(index) || index < 0 || index >= entries.length) return;
    entries.splice(index, 1);
    persist(entries);
    replaceWeightedEntryEditor(root, { ...options, entries });
  }));
}

function primaryKeywordEditor() {
  const entries = weightedEntries("primary_keyword_entries", "primary_keywords", "primary_keyword_weight", "keyword", "weight", 1);
  return {
    id: "primary-keyword-editor",
    entries,
    configKey: "primary_keyword_entries",
    legacyNamesKey: "primary_keywords",
    legacyValueKey: "primary_keyword_weight",
    nameKey: "keyword",
    valueKey: "weight",
    nameLabel: "关键词",
    valueLabel: "权重（0–1）",
    placeholder: "例如 quantum sensing",
    min: 0,
    max: 1,
    step: 0.05,
    addLabel: "添加关键词",
  };
}

function negativeKeywordEditor() {
  return {
    id: "negative-keyword-editor",
    entries: weightedEntries("negative_keyword_entries", "negative_keywords", "negative_keyword_weight", "keyword", "weight", 1),
    configKey: "negative_keyword_entries",
    legacyNamesKey: "negative_keywords",
    legacyValueKey: "negative_keyword_weight",
    nameKey: "keyword",
    valueKey: "weight",
    nameLabel: "关键词",
    valueLabel: "扣分权重（0–1）",
    placeholder: "例如 quantum communication",
    min: 0,
    max: 1,
    step: 0.05,
    addLabel: "添加不关注关键词",
  };
}

async function renderKeywords(token) {
  const root = $("#page-root");
  const context = escapeHtml(String(configValue("research_context", "") || ""));
  const editor = primaryKeywordEditor();
  const penaltiesEnabled = configValue("score_strategy", "core_relevance_v2") === "weighted_keyword_with_penalties_v1";
  const negativeEditor = penaltiesEnabled ? negativeKeywordEditor() : null;
  const negativeKeywordsSection = negativeEditor
    ? `${divider()}${section("不关注关键词", weightedEntryEditor(negativeEditor), { hint: "相关度越高，扣分越多；不计入及格线。" })}`
    : "";
  root.innerHTML = `${pageHeader()}${section("研究背景", `<label class="form-field"><textarea data-field="research_context" data-scope="config" aria-label="研究背景" rows="6" placeholder="描述你的研究问题、方法与关注方向">${context}</textarea></label>`)}${divider()}${section("主关键词", `${weightedEntryEditor(editor)}`, { hint: "参与资格判定与排序。单词条权重为 0–1。" })}${negativeKeywordsSection}${divider()}${renderReferenceExtraction()}`;
  bindCommon(root);
  bindWeightedEntryEditor(root, editor);
  if (negativeEditor) bindWeightedEntryEditor(root, negativeEditor);
  const referenceToggle = $('[data-field="enable_reference_extraction"]', root);
  referenceToggle?.addEventListener("change", (event) => {
    if (event.target.checked) loadExtractedKeywords(root, token);
  });
  if (booleanValue(configValue("enable_reference_extraction", false), false)) loadExtractedKeywords(root, token);
}

async function loadExtractedKeywords(root, token) {
  const host = $("#extracted-keywords", root);
  if (host) host.innerHTML = loadingSkeleton("正在读取已提取关键词…");
  try {
    const result = await api("/api/extracted-keywords");
    if (token !== state.renderToken || !booleanValue(configValue("enable_reference_extraction", false), false)) return;
    if (host) {
      host.innerHTML = extractedKeywordList(result.items || []);
      bindPagers(host);
      applyLocale(host);
    }
  } catch (error) { /* cache visibility should not prevent configuration */ }
}

function extractedKeywordList(items) {
  if (!items.length) return '<p class="empty-state">尚未提取关键词。</p>';
  const count = formatNumber(items.length);
  const countLabel = localeText(`已提取 ${count} 个关键词`, `${count} extracted keywords`);
  return `<div class="extracted-keywords-table"><p class="hint-text">${escapeHtml(countLabel)}</p>${pagedTable("reference-extracted-keywords", [
    { label: "关键词", value: (row) => row.keyword || "—" },
    { label: "权重", value: (row) => {
      const weight = Number(row.weight);
      return Number.isFinite(weight) ? weight.toFixed(2) : "—";
    } },
  ], items, { empty: "尚未提取关键词。" })}</div>`;
}

function renderReferenceExtraction() {
  const fields = `<div class="reference-extraction-fields"><div class="form-grid two">${field({ label: "最多关键词数量", key: "max_reference_keywords", type: "number", min: 1, max: 50, fallback: 10 })}${field({ label: "相似度阈值", key: "similarity_threshold", type: "range", min: 0, max: 1, step: 0.05, fallback: 0.75 })}</div><div class="form-grid three">${weightField("高重要度", "high", 1, 3)}${weightField("中重要度", "medium", 0.2, 5)}${weightField("低重要度", "low", 0.1, 2)}</div><div id="extracted-keywords">${loadingSkeleton("正在读取已提取关键词…")}</div></div>`;
  const content = `<p class="hint-text">关闭时保留缓存。</p><div id="reference-extraction-dependent" hidden>${fields}</div>`;
  return section("参考文献 PDF 关键词提取", content, {
    toggle: field({ label: "启用参考文献关键词提取", key: "enable_reference_extraction", type: "checkbox", fallback: false, compact: true, controls: "reference-extraction-dependent" }),
  });
}

function weightField(label, level, defaultWeight, defaultCount) {
  return `<div class="mini-card"><h3>${escapeHtml(label)}</h3>${field({ label: "权重", key: `ref_weight_${level}`, type: "number", min: 0, max: 5, step: 0.1, fallback: defaultWeight })}${field({ label: "数量", key: `ref_count_${level}`, type: "number", min: 0, max: 20, fallback: defaultCount })}</div>`;
}

function sourceFormValues() {
  const configuredDefinitions = configValue("extra_source_definitions", []);
  const definitions = Array.isArray(configuredDefinitions) ? configuredDefinitions : [];
  const builtins = state.settings.builtin_sources || [];
  const builtinCodes = new Set(builtins.map((item) => item.code));
  const configuredSources = configValue("enabled_sources", []);
  const enabledSources = Array.isArray(configuredSources) ? configuredSources : [];
  const domains = configValue("domains", ["quant-ph"]);
  const prlSelected = configValue("extra_source_prl_selected", enabledSources.includes("prl"));
  return {
    arxiv: enabledSources.includes("arxiv"),
    domains: Array.isArray(domains) ? [...domains] : ["quant-ph"],
    extraEnabled: Boolean(configValue("extra_sources_enabled", false)),
    builtins: builtins.filter((item) => item.code === "prl" ? prlSelected : definitions.some((definition) => definition.code === item.code)).map((item) => item.code),
    custom: definitions.filter((definition) => !builtinCodes.has(definition.code)),
  };
}

function sourceDefinition(code) {
  return (state.settings.builtin_sources || []).find((item) => item.code === code);
}

function tagChipLabel(label) {
  // 简写保持品牌色，完整名称（“代码 · 名称”或“展示名（代码）”中的后半段）
  // 换用强调色，两类来源卡片保持同一视觉层级。
  const text = String(label);
  const dot = text.indexOf(" · ");
  if (dot > 0) {
    return `<span>${escapeHtml(text.slice(0, dot))}</span><small>${escapeHtml(text.slice(dot + 3))}</small>`;
  }
  const paren = text.match(/^(.*?)(（[^（）]+）)$/u);
  if (paren && paren[1]) {
    return `<span>${escapeHtml(paren[1])}</span><small>${escapeHtml(paren[2])}</small>`;
  }
  return `<span>${escapeHtml(text)}</span>`;
}

function tagMultiSelect({ id, label, selected, choices, addLabel, emptyLabel, help = "" }) {
  const byValue = new Map(choices.map((item) => [String(item.value), item]));
  const selectedSet = new Set(selected.map(String));
  const selectedItems = selected.map((value) => byValue.get(String(value)) || {
    value: String(value), label: String(value),
  });
  const chips = selectedItems.length
    ? selectedItems.map((item) => `<span class="source-tag">${tagChipLabel(item.label)}<button type="button" data-tag-remove="${escapeAttribute(id)}" data-tag-value="${escapeAttribute(item.value)}" aria-label="${escapeAttribute(localeText(`移除 ${item.label}`, `Remove ${item.label}`))}">×</button></span>`).join("")
    : `<span class="tag-select-placeholder">${escapeHtml(emptyLabel)}</span>`;
  const available = choices.filter((item) => !selectedSet.has(String(item.value)));
  const picker = available.length
    ? `<details class="tag-select-dropdown" data-tag-selector="${escapeAttribute(id)}"><summary><span>${escapeHtml(addLabel)}</span><i class="dropdown-chevron" aria-hidden="true"></i></summary><div class="tag-select-options" role="listbox" aria-label="${escapeAttribute(label)}">${available.map((item) => `<button type="button" role="option" tabindex="-1" aria-selected="false" data-tag-add="${escapeAttribute(id)}" data-tag-value="${escapeAttribute(item.value)}">${escapeHtml(item.label)}</button>`).join("")}</div></details>`
    : `<div class="tag-select-complete">${escapeHtml(localeText("已全部选择", "All selected"))}</div>`;
  return `<div class="form-field tag-select-field"><span>${escapeHtml(label)}${help ? `<span class="field-help">${escapeHtml(help)}</span>` : ""}</span><div class="tag-select-box"><div class="tag-select-chips">${chips}</div>${picker}</div></div>`;
}

function bindTagSelector(root, id, onAdd, onRemove) {
  const dropdown = $(`[data-tag-selector="${id}"]`, root);
  if (dropdown) bindTableDropdown(dropdown, $(".tag-select-options", dropdown));
  bindListboxDropdown(dropdown);
  const change = (event, button, callback) => {
    callback(String(button.dataset.tagValue || ""));
    if (event.detail === 0) {
      // Adding/removing a chip replaces its picker. Continue from the new
      // control instead of leaving keyboard focus on the document body.
      const next = $(`[data-tag-selector="${id}"] summary`, root) || $(`[data-tag-remove="${id}"]`, root);
      next?.focus({ preventScroll: true });
    }
  };
  $$(`[data-tag-add="${id}"]`, root).forEach((button) => button.addEventListener("click", (event) => change(event, button, onAdd)));
  $$(`[data-tag-remove="${id}"]`, root).forEach((button) => button.addEventListener("click", (event) => change(event, button, onRemove)));
}

function renderArxivCollector() {
  if (!can("manage_env")) return "";
  const configuredUrl = String(state.settings?.env?.ARXIV_COLLECTOR_URL || "").trim();
  const controls = "arxiv-collector-settings";
  const fields = [
    field({ label: localeText("采集服务地址", "Collector URL"), key: "ARXIV_COLLECTOR_URL", scope: "env",
      placeholder: "https://collector.example.com", required: true }),
    field({ label: localeText("采集服务令牌", "Collector token"), key: "ARXIV_COLLECTOR_TOKEN", scope: "env", type: "secret",
      placeholder: localeText("输入令牌", "Enter token") }),
  ].join("");
  return section(localeText("共享 arXiv 采集服务", "Shared arXiv Collector"),
    `<div id="${controls}" class="form-grid two" hidden>${fields}</div>`,
    { id: "arxiv-collector", toggle: field({ label: localeText("使用共享 arXiv 采集服务", "Use shared arXiv collector"),
      key: "ARXIV_COLLECTOR_ENABLED", scope: "env", type: "checkbox", fallback: Boolean(configuredUrl), compact: true, controls }) });
}

function renderSources() {
  const data = sourceFormValues();
  // A report directory split only has meaning when there is a real secondary
  // source.  Keeping the toggle hidden for an empty master group mirrors the
  // Streamlit panel and avoids persisting a misleading no-op setting.
  const openAlexEnabled = booleanValue(envValue("ENABLE_OPENALEX", false), false);
  const hasExtraSource = data.builtins.length > 0 || (openAlexEnabled && data.custom.length > 0);
  const builtinChoices = (state.settings.builtin_sources || []).map((item) => ({
    value: item.code,
    label: `${item.display_name}（${item.code}）`,
  }));
  const customRows = pagedItems(
    "custom-sources",
    data.custom.map((item, index) => `<div class="list-row"><span><strong>${escapeHtml(item.display_name)}</strong> · ${escapeHtml(item.code)} · ${escapeHtml(item.full_name)}${item.issn?.length ? ` · ISSN: ${escapeHtml(item.issn.join(", "))}` : ""}</span><button class="icon-danger" data-remove-custom="${index}" aria-label="移除来源">×</button></div>`),
    "暂无自定义额外来源。",
  );
  const categoryChoices = arxivCategories().map((item) => ({ value: item.code, label: item.label }));
  const customOpenAlex = openAlexEnabled
    ? `<div class="source-custom source-custom-panel"><h3>自定义 OpenAlex 期刊来源</h3>${customRows}<div class="form-grid two"><label class="form-field"><span>来源代码</span><input id="custom-code" placeholder="optica_express" /></label><label class="form-field"><span>展示名称</span><input id="custom-display" placeholder="Opt. Express" /></label><label class="form-field"><span>完整名称</span><input id="custom-full" placeholder="Optics Express" /></label><label class="form-field"><span>ISSN（逗号分隔）</span><input id="custom-issn" placeholder="1094-4087" /></label></div><div class="action-row"><button id="custom-add" class="secondary-button">添加来源</button></div></div>`
    : "";
  const sourceReportGrouping = hasExtraSource
    ? `<div class="source-report-group">${field({ label: "按数据源分类整理报告", key: "reports_by_source", type: "checkbox", fallback: true })}</div>`
    : "";
  const arxiv = section("arXiv", `<div id="arxiv-source-settings" class="advanced-settings-stack" hidden>
    ${tagMultiSelect({ id: "source-domains", label: "arXiv 分类", selected: data.domains, choices: categoryChoices, addLabel: localeText("添加分类", "Add category"), emptyLabel: localeText("尚未选择分类", "No categories selected") })}
    <div class="form-grid two">
      ${field({ label: "请求超时（秒）", key: "arxiv_fetch_timeout_seconds", type: "number", min: 30, max: 1800, fallback: 180 })}
      ${field({ label: "公告回看宽限（天）", key: "arxiv_announcement_lookback_grace_days", type: "number", min: 0, max: 30, fallback: 2 })}
    </div>
    ${field({
      label: "arXiv 联系邮箱（可选）",
      key: "arxiv_contact_email",
      type: "email",
      help: "仅在直接查询 arXiv 时发送此邮箱。共享 arXiv 采集服务使用自己的联系邮箱设置。",
    })}
  </div>`, {
    toggle: toggleField("启动 arXiv 来源", `id="source-arxiv" ${data.arxiv ? "checked" : ""}`, { compact: true, controls: "arxiv-source-settings" }),
  });
  const extraSources = section("额外数据源", `<div id="extra-source-settings" class="advanced-settings-stack" hidden>${tagMultiSelect({ id: "extra-builtins", label: "内置来源", selected: data.builtins, choices: builtinChoices, addLabel: localeText("添加内置来源", "Add built-in source"), emptyLabel: localeText("尚未选择内置来源", "No built-in sources selected") })}${sourceReportGrouping}${customOpenAlex}${data.builtins.includes("huggingface_papers") ? `<div class="form-grid two">${field({ label: "Hugging Face 可用性滞后（天）", key: "huggingface_papers_availability_lag_days", type: "number", min: 0, max: 30, fallback: 2 })}${field({ label: "回看宽限（天）", key: "huggingface_papers_lookback_grace_days", type: "number", min: 0, max: 30, fallback: 2 })}${field({ label: "请求超时（秒）", key: "huggingface_papers_request_timeout_seconds", type: "number", min: 5, max: 600, fallback: 30 })}${field({ label: "请求间隔（秒）", key: "huggingface_papers_request_interval_seconds", type: "number", min: 0, max: 60, step: 0.05, fallback: 0.25 })}</div>` : ""}</div>`, {
    toggle: toggleField("启动额外数据源", `id="extra-enabled" ${data.extraEnabled ? "checked" : ""}`, { compact: true, controls: "extra-source-settings" }),
  });
  return [arxiv, renderArxivCollector(), extraSources].filter(Boolean).join(divider());
}

function validatedCustomJournalSource(raw, data) {
  // Keep the add-button feedback as strict as the shared
  // ``validate_source_definitions`` contract used by Streamlit and by the
  // save endpoint.  This avoids the frustrating path where an operator adds
  // a visibly valid-looking journal and only discovers an ISSN typo after
  // editing unrelated settings and pressing the global Save button.
  const code = String(raw.code || "").trim().toLowerCase();
  if (!/^[a-z][a-z0-9_]{1,63}$/.test(code)) {
    throw new Error(localeText(
      "来源代码无效；只能使用小写字母、数字和下划线。",
      "Source code must use lowercase letters, numbers, and underscores only.",
    ));
  }
  if (["arxiv", "prl"].includes(code)) {
    throw new Error(localeText(
      `来源代码与内置核心来源冲突：${code}。`,
      `Source code conflicts with a built-in core source: ${code}.`,
    ));
  }
  if (data.custom.some((item) => item.code === code) || data.builtins.includes(code)) {
    throw new Error(localeText("来源代码已经存在。", "Source code already exists."));
  }
  const text = (value, label) => {
    const normalized = String(value || "").trim();
    const localizedLabel = localizedString(label);
    if (!normalized) throw new Error(localeText(`${label}不能为空。`, `${localizedLabel} is required.`));
    if (normalized.length > 200 || /[\x00-\x1F\x7F]/.test(normalized)) {
      throw new Error(localeText(`${label}包含无效字符或过长。`, `${localizedLabel} is invalid or too long.`));
    }
    return normalized;
  };
  const issn = [];
  for (const item of raw.issn || []) {
    const normalized = String(item || "").trim().toUpperCase();
    if (!/^\d{4}-\d{3}[\dX]$/.test(normalized)) {
      const value = normalized || localeText("（空）", "(blank)");
      throw new Error(localeText(`ISSN 无效：${value}。`, `Invalid ISSN: ${value}.`));
    }
    if (!issn.includes(normalized)) issn.push(normalized);
  }
  if (!issn.length) throw new Error(localeText("ISSN 至少需要填写一项。", "Enter at least one ISSN."));
  return {
    type: "openalex_journal",
    code,
    display_name: text(raw.display_name, "展示名称"),
    full_name: text(raw.full_name, "完整名称"),
    issn,
  };
}

function refreshSources(pageRoot) {
  const host = $("#sources-settings", pageRoot);
  if (!host) return;
  host.innerHTML = renderSources();
  bindCommon(host);
  bindSources(pageRoot);
  applyLocale(host);
  updateConfigurationDirtyIndicator();
}

function bindSources(pageRoot) {
  const root = $("#sources-settings", pageRoot) || pageRoot;
  const data = sourceFormValues();
  const updateDomains = () => {
    const valid = new Set(arxivCategories().map((item) => item.code));
    state.draft.config.domains = data.domains.filter((code) => valid.has(code));
    markConfigurationDirty();
    refreshSources(pageRoot);
  };
  const updateSources = (origin) => {
    const definitions = [
      ...data.builtins.filter((code) => code !== "prl").map(sourceDefinition).filter(Boolean),
      ...data.custom,
    ];
    const prlSelected = data.builtins.includes("prl");
    const enabled = data.arxiv ? ["arxiv"] : [];
    if (data.extraEnabled) {
      if (prlSelected) enabled.push("prl");
      enabled.push(...definitions.map((item) => item.code));
    }
    Object.assign(state.draft.config, {
      enabled_sources: enabled,
      extra_sources_enabled: data.extraEnabled,
      extra_source_prl_selected: prlSelected,
      extra_source_definitions: definitions,
    });
    markConfigurationDirty(origin);
  };
  $("#source-arxiv", root)?.addEventListener("change", (event) => {
    data.arxiv = event.target.checked;
    updateSources(event.target);
  });
  $("#extra-enabled", root)?.addEventListener("change", (event) => {
    data.extraEnabled = event.target.checked;
    updateSources(event.target);
  });
  bindTagSelector(root, "source-domains", (value) => {
    if (!value || data.domains.includes(value)) return;
    data.domains.push(value);
    updateDomains();
  }, (value) => { data.domains = data.domains.filter((item) => item !== value); updateDomains(); });
  const refresh = () => {
    updateSources();
    refreshSources(pageRoot);
  };
  bindTagSelector(root, "extra-builtins", (value) => {
    if (!value || data.builtins.includes(value)) return;
    data.builtins.push(value); refresh();
  }, (value) => { data.builtins = data.builtins.filter((item) => item !== value); refresh(); });
  $(".source-custom .paged-items-host", root)?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-custom]");
    if (!button) return;
    data.custom.splice(Number(button.dataset.removeCustom), 1);
    refresh();
  });
  $("#custom-add", root)?.addEventListener("click", () => {
    try {
      const candidate = validatedCustomJournalSource({
        code: $("#custom-code").value,
        display_name: $("#custom-display").value,
        full_name: $("#custom-full").value,
        issn: $("#custom-issn").value.split(","),
      }, data);
      data.custom.push(candidate);
      refresh();
    } catch (error) {
      toast(error.message, "error");
    }
  });
}

async function renderDataSources(_token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="sources-settings">${renderSources()}</div>`;
  bindCommon($("#sources-settings", root));
  bindSources(root);
}

const KEYWORD_LIBRARY_SOURCE_CONTROLS = [
  { id: "manual", label: "手填词库", key: "use_manual_keyword_library" },
  { id: "reference", label: "参考文献词库", key: "use_reference_keyword_library" },
  { id: "zotero", label: "Zotero 词库", key: "use_zotero_keyword_library", help: "只用于 Zotero 排序，不影响资格或及格分。" },
];

function keywordLibrarySourceMarkup(status) {
  const available = KEYWORD_LIBRARY_SOURCE_CONTROLS.filter((source) => {
    const row = status?.[source.id];
    if (!row || typeof row !== "object") return false;
    if (typeof row.available === "boolean") return row.available;
    return Number(row.items || 0) > 0 || Number(row.terms || 0) > 0;
  });
  const controls = available.map((source) => {
    const row = status[source.id];
    const count = Number(row.terms ?? row.term_count);
    const countHint = Number.isFinite(count) && count > 0
      ? localeText(`当前 ${formatNumber(count)} 个词条`, `${formatNumber(count)} terms available`)
      : "";
    return field({
      label: source.label,
      key: source.key,
      type: "checkbox",
      fallback: true,
      help: [source.help ? localizedString(source.help) : "", countHint].filter(Boolean).join(" "),
    });
  }).join("");
  const content = `${controls
    ? `<div class="form-grid two keyword-library-source-controls">${controls}</div>`
    : '<p class="empty-state">没有可用的关键词库来源。</p>'}<div class="action-row"><button type="button" id="keyword-source-status-refresh" class="secondary-button">刷新来源状态</button></div>`;
  return section("词库来源", content, { icon: "🗃️" });
}

async function refreshKeywordLibrarySourceSettings(token, root = $("#page-root")) {
  const host = $("#keyword-library-sources", root);
  if (!host) return;
  try {
    const status = await api("/api/keyword-library/status");
    if (token !== state.renderToken || state.page !== "scoring") return;
    host.innerHTML = keywordLibrarySourceMarkup(status);
    bindCommon(host);
    $("#keyword-source-status-refresh", host)?.addEventListener("click", () => {
      void refreshKeywordLibrarySourceSettings(token, root);
    });
    applyLocale(host);
  } catch (error) {
    if (token !== state.renderToken || state.page !== "scoring") return;
    host.innerHTML = `<p class="issue-box">${escapeHtml(localeText("词库来源状态暂时不可用。", "Keyword source availability is temporarily unavailable."))} ${escapeHtml(localizedError(error))}</p><div class="action-row"><button type="button" id="keyword-source-status-refresh" class="secondary-button">刷新来源状态</button></div>`;
    $("#keyword-source-status-refresh", host)?.addEventListener("click", () => {
      void refreshKeywordLibrarySourceSettings(token, root);
    });
    applyLocale(host);
  }
}

async function renderScoring(token) {
  const strategy = configValue("score_strategy", "core_relevance_v2");
  const authorEditor = authorBonusEditor();
  const root = $("#page-root");
  const strategyFields = (value) => `${strategyDescription(value)}${strategyQualificationNotice(value)}${renderStrategyFields(value)}${legacyFormulaPreview(value)}`;
  root.innerHTML = `${pageHeader()}${section("评价策略", `${field({ label: "评分策略", key: "score_strategy", type: "select", choices: [{ value: "core_relevance_v2", label: "核心相关性 V2（推荐）" }, { value: "legacy_weighted_keyword_v1", label: "加权关键词 V1（兼容）" }, { value: "weighted_keyword_with_penalties_v1", label: "加权关键词＋扣分 V1" }, { value: "learned_preference_v1", label: "偏好学习 V1（个性化）" }], fallback: "core_relevance_v2" })}<div id="scoring-strategy-fields">${strategyFields(strategy)}</div>`, { icon: "🧮" })}${divider()}<div id="keyword-library-sources">${loadingSkeleton("正在读取可用词库来源…")}</div>${divider()}${renderAuthorBonus(authorEditor)}`;
  bindCommon(root);
  $('[data-field="score_strategy"]', root)?.addEventListener("change", (event) => {
    const host = $("#scoring-strategy-fields", root);
    if (!host) return;
    host.innerHTML = strategyFields(event.target.value);
    bindCommon(host);
    bindLegacyFormulaPreview(host, event.target.value);
    applyLocale(host);
  });
  bindWeightedEntryEditor(root, authorEditor);
  bindLegacyFormulaPreview(root, strategy);
  await refreshKeywordLibrarySourceSettings(token, root);
  if (strategy === "learned_preference_v1") {
    try {
      const learned = await api("/api/learned-preferences");
      if (token !== state.renderToken) return;
      const host = $("#learned-library");
      const signedWeight = (row) => {
        const value = Number(row.weight);
        return Number.isFinite(value) ? `${value >= 0 ? "+" : ""}${value.toFixed(2)}` : "—";
      };
      if (host) {
        host.innerHTML = `<div class="form-grid two"><div><p class="scroll-list-label">学习关键词</p>${nativeScrollTable([{ label: "关键词", key: "term" }, { label: "权重", value: signedWeight }], learned.keywords || [], { empty: "暂无学习关键词", visibleRows: 10 })}</div><div><p class="scroll-list-label">学习作者</p>${nativeScrollTable([{ label: "作者", key: "term" }, { label: "权重", value: signedWeight }], learned.authors || [], { empty: "暂无学习作者", visibleRows: 10 })}</div></div><p class="hint-text">仅展示当前历史库中的偏好。</p>`;
        applyLocale(host);
      }
    } catch (error) { /* preference library is optional */ }
  }
}

function zoteroCollectionMarkup(collections) {
  const normalized = [];
  const byKey = new Map();
  for (const item of Array.isArray(collections) ? collections : []) {
    const key = String(item?.key || "").trim();
    if (!key || byKey.has(key)) continue;
    const node = { key, name: String(item?.name || key), parent: String(item?.parent || "").trim() };
    normalized.push(node);
    byKey.set(key, node);
  }
  if (!normalized.length) return '<p class="empty-state">尚无集合可选。</p>';

  // Orphaned and self-parented rows become roots. Break malformed cycles at
  // their final edge so every returned collection remains reachable once.
  for (const node of normalized) {
    if (!byKey.has(node.parent) || node.parent === node.key) node.parent = "";
  }
  for (const node of normalized) {
    const path = new Set();
    let cursor = node.key;
    let previous = "";
    while (cursor) {
      if (path.has(cursor)) {
        const cycleEntry = byKey.get(previous);
        if (cycleEntry) cycleEntry.parent = "";
        break;
      }
      path.add(cursor);
      previous = cursor;
      cursor = byKey.get(cursor)?.parent || "";
    }
  }

  const byParent = new Map();
  for (const node of normalized) {
    if (!byParent.has(node.parent)) byParent.set(node.parent, []);
    byParent.get(node.parent).push(node);
  }
  for (const children of byParent.values()) children.sort((a, b) => a.name.localeCompare(b.name));
  const selected = new Set(configValue("zotero_collection_keys", []));
  let branchId = 0;
  function append(parent, depth = 0) {
    return (byParent.get(parent) || []).map((node) => {
      const children = byParent.get(node.key) || [];
      const hasChildren = children.length > 0;
      const childId = hasChildren ? `zotero-collection-branch-${branchId++}` : "";
      const disclosure = hasChildren
        ? `<button type="button" class="zotero-collection-expander" data-zotero-collection-toggle aria-expanded="false" aria-controls="${childId}" aria-describedby="${childId}-selected-count" aria-label="${escapeAttribute(`${localeText("展开", "Expand")} ${node.name}`)}"><span aria-hidden="true">›</span></button>`
        : '<span class="zotero-collection-expander-placeholder" aria-hidden="true"></span>';
      const nested = hasChildren ? `<ul class="zotero-collection-children" id="${childId}" hidden>${append(node.key, depth + 1)}</ul>` : "";
      const countId = hasChildren ? ` id="${childId}-selected-count"` : "";
      return `<li class="zotero-collection-node" data-zotero-collection-node="${escapeAttribute(node.key)}"><div class="zotero-collection-row" style="--collection-depth:${Math.min(depth, 8)}">${disclosure}<label class="zotero-collection-label"><input type="checkbox" data-zotero-collection="${escapeAttribute(node.key)}" aria-label="${escapeAttribute(node.name)}" ${selected.has(node.key) ? "checked" : ""}/><span class="zotero-collection-name">${escapeHtml(node.name)}</span><small${countId} class="zotero-collection-selected-count" data-selected-descendants hidden></small></label></div>${nested}</li>`;
    }).join("");
  }
  return `<div class="zotero-collection-list"><ul class="zotero-collection-tree">${append("")}</ul></div>`;
}

function zoteroKeywordLibraryMarkup(result) {
  const rows = Array.isArray(result.items) ? result.items : [];
  const typeLabel = (row) => row.term_type === "author"
    ? localeText("作者", "Author")
    : localeText("关键词", "Keyword");
  const weightLabel = (row) => {
    const value = Number(row.weight);
    return Number.isFinite(value) ? value.toFixed(2) : "—";
  };
  const columns = [
    { label: localeText("词条", "Term"), key: "term" },
    { label: localeText("类型", "Type"), value: typeLabel },
    { label: localeText("权重", "Weight"), value: weightLabel },
    { label: localeText("来源文献", "Paper"), value: (row) => row.item_title || row.item_key || "—" },
    { label: localeText("更新时间", "Updated"), value: (row) => formatTime(row.observed_at) },
  ];
  const total = Number(result.total || 0);
  const page = Math.max(1, Number(result.page || 1));
  const pageSize = Math.max(1, Number(result.page_size || DEFAULT_PAGE_SIZE));
  const pages = Math.max(1, Number(result.pages || Math.ceil(total / pageSize)));
  const empty = total
    ? localeText("没有匹配的关键词。", "No matching keywords.")
    : localeText("关键词库尚无数据；保存配置后可开始同步。", "The keyword library is empty. Save your settings before starting a sync.");
  const head = columns.map((column) => `<th scope="col">${escapeHtml(column.label)}</th>`).join("");
  const body = rows.length
    ? rows.map((row) => `<tr>${columns.map((column) => `<td><span class="table-cell-label">${escapeHtml(column.label)}</span>${escapeHtml(column.value ? column.value(row) : row[column.key] ?? "—")}</td>`).join("")}</tr>`).join("")
    : `<tr><td class="empty-cell" colspan="${columns.length}">${escapeHtml(empty)}</td></tr>`;
  const pager = total ? pagerMarkup({
    size: pageSize, position: pageNumberLabel(page, pages), detail: pagerCountLabel(total),
    previous: { attribute: "data-zotero-keyword-page", value: page - 1, disabled: page <= 1 },
    next: { attribute: "data-zotero-keyword-page", value: page + 1, disabled: page >= pages },
  }) : "";
  return `<p class="hint-text">${escapeHtml(localeText(`共 ${formatNumber(total)} 条关键词记录。`, `${formatNumber(total)} keyword records.`))}</p><div class="table-wrap zotero-keyword-table">${tableScroll(`<table aria-label="${escapeAttribute(localeText("Zotero 关键词库", "Zotero Keyword Library"))}"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`)}${pager}</div>`;
}

function zoteroSyncResultText(result) {
  if (!result || typeof result !== "object") return "";
  if (result.skipped) return localeText("本次同步已跳过。", "This sync was skipped.");
  return localeText(
    `读取 ${formatNumber(result.items)} 篇文献 · 重新提取 ${formatNumber(result.extracted)} 篇 · 更新 ${formatNumber(result.terms)} 个词条`,
    `Read ${formatNumber(result.items)} papers · re-extracted ${formatNumber(result.extracted)} · updated ${formatNumber(result.terms)} terms`,
  );
}

function zoteroSyncProgressText(progress) {
  if (!progress || typeof progress !== "object") return "";
  const phase = String(progress.phase || "");
  const phaseLabel = {
    connect: localeText("正在读取 Zotero 文库", "Reading the Zotero library"),
    extract: localeText("正在提取关键词", "Extracting keywords"),
    completed: localeText("同步完成", "Sync completed"),
    interrupted: localeText("同步已中断", "Sync interrupted"),
  }[phase] || "";
  const details = [];
  const collections = Number(progress.collections);
  const terms = Number(progress.terms_total);
  if (Number.isFinite(collections) && collections > 0) {
    details.push(localeText(`${formatNumber(collections)} 个文件夹`, `${formatNumber(collections)} collections`));
  }
  if (Number.isFinite(terms) && terms > 0) {
    details.push(localeText(`${formatNumber(terms)} 个词条`, `${formatNumber(terms)} terms`));
  }
  return [phaseLabel, ...details].filter(Boolean).join(" · ");
}

function zoteroKeywordSyncMarkup(status) {
  const taskState = String(status?.state || "idle");
  if (taskState === "idle") return `<div class="status-card"><p class="empty-state">尚无 Zotero 关键词同步记录。</p></div>`;
  const label = historyTaskStateLabel(taskState);
  const timestamps = [
    status.started_at ? `${localeText("开始：", "Started: ")}${formatTime(status.started_at)}` : "",
    status.finished_at ? `${localeText("结束：", "Finished: ")}${formatTime(status.finished_at)}` : "",
  ].filter(Boolean).join(" · ");
  const details = zoteroSyncProgressText(status.progress);
  const sync = status.progress || {};
  const bar = taskProgressMarkup(localeText("文献处理进度", "Paper processing progress"), {
    current: Number(sync.papers_reextracted || 0) + Number(sync.papers_reused || 0),
    total: sync.papers_total,
  }, taskState, { unit: localeText(" 篇文献", " papers") });
  const result = status.result_summary
    ? localizedString(status.result_summary)
    : zoteroSyncResultText(status.result);
  const problem = status.error_summary ? `<p class="issue-box">${escapeHtml(localizedString(status.error_summary))}</p>` : "";
  return `<div class="status-card"><div class="status-line"><i class="status-dot ${escapeAttribute(taskState)}"></i><div><p class="eyebrow">${escapeHtml(localeText("Zotero 关键词同步", "Zotero keyword sync"))}</p><h3>${escapeHtml(label)}</h3><p class="muted">${escapeHtml(status.request_id ? `${localeText("任务 ID：", "Task ID: ")}${status.request_id}` : "")}</p></div></div>
    ${timestamps ? `<p class="hint-text">${escapeHtml(timestamps)}</p>` : ""}
    ${details ? `<p class="status-counters">${escapeHtml(details)}</p>` : ""}${bar}
    ${result ? `<p class="status-counters">${escapeHtml(result)}</p>` : ""}${problem}</div>`;
}

async function refreshZoteroKeywordSyncStatus(root = $("#page-root"), token = state.renderToken) {
  const host = $("#zotero-keyword-sync-status", root);
  if (!host) return;
  const requestVersion = beginLocalRequest("zotero-sync-status");
  const isCurrent = () => token === state.renderToken && state.page === "zotero"
    && isCurrentLocalRequest("zotero-sync-status", requestVersion);
  try {
    const status = await api("/api/zotero/sync/status");
    if (!isCurrent()) return;
    if (replaceMarkupIfChanged(host, zoteroKeywordSyncMarkup(status))) applyLocale(host);
    const active = ["queued", "starting", "running"].includes(String(status?.state || ""));
    host.dataset.active = String(active);
    const syncButton = $("#zotero-keyword-sync", root);
    const extractionEnabled = booleanValue(configValue("zotero_keywords_enabled", true), true);
    if (syncButton) syncButton.disabled = active || !extractionEnabled;
    if (status?.state === "succeeded" && status.request_id
      && state.pageData.zoteroKeywordRefreshedRequest !== status.request_id) {
      state.pageData.zoteroKeywordRefreshedRequest = status.request_id;
      $("#zotero-keyword-refresh", root)?.click();
    }
    if (active) scheduleRefresh("zotero-keyword-sync", () => refreshZoteroKeywordSyncStatus(root, token), 5000);
    else window.clearTimeout(state.timers.get("zotero-keyword-sync"));
  } catch (error) {
    if (!isCurrent()) return;
    const markup = `<p class="issue-box">${escapeHtml(localeText("Zotero 关键词同步状态暂时不可用。", "Zotero keyword sync status is temporarily unavailable."))} ${escapeHtml(localizedError(error))}</p>`;
    if (replaceMarkupIfChanged(host, markup)) applyLocale(host);
  }
}

async function renderZotero(token) {
  const root = $("#page-root");
  root.innerHTML = [
    pageHeader(),
    section("同步范围", `<p class="hint-text">勾选父文件夹会包含其子文件夹。</p><div class="zotero-library-control"><label id="zotero-library-field" class="form-field"><span>文库</span><select id="zotero-library"><option value="">正在读取文库…</option></select></label><p id="zotero-library-summary" class="zotero-library-summary" hidden></p></div><div id="zotero-collections"><p class="empty-state">正在读取文件夹…</p></div><div class="action-row"><button class="secondary-button" id="zotero-refresh-libraries">刷新文库</button><button class="secondary-button" id="zotero-load">刷新文件夹</button></div>`),
    section("Zotero 关键词库", `<p class="hint-text">关闭同步时保留词库。</p><div id="zotero-sync-settings" class="advanced-settings-stack" hidden>${field({ label: "每周自动同步", key: "zotero_auto_sync_enabled", type: "checkbox", fallback: false, help: "每周一增量同步；仅变更文献调用低成本 LLM。" })}${field({ label: "最大读取论文数量", key: "zotero_max_papers_per_sync", type: "number", min: 1, max: 2000, step: 1, fallback: 100, help: "手动与每周同步共用，独立于每日研究上限；范围为 1–2000。" })}${field({ label: "每篇文献关键词上限", key: "zotero_max_terms_per_item", type: "number", min: 1, max: 50, fallback: 12 })}<p class="hint-text">达到上限后保留未读取的旧关键词。</p></div><div class="action-row"><button type="button" class="primary-button" id="zotero-keyword-sync" hidden>立即同步</button><button type="button" class="secondary-button" id="zotero-sync-refresh">刷新状态</button></div><div id="zotero-keyword-sync-status" class="task-status-region">${loadingSkeleton("正在读取同步任务状态…")}</div><div class="zotero-keyword-library-toolbar"><form id="zotero-keyword-search-form" class="zotero-keyword-search"><label class="form-field"><span>搜索关键词</span><input id="zotero-keyword-query" type="search" maxlength="200" placeholder="输入关键词" /></label><label class="form-field"><span>词条类型</span><select id="zotero-keyword-type"><option value="">全部</option><option value="keyword">关键词</option><option value="author">作者</option></select></label><button type="submit" class="secondary-button">搜索</button><button type="button" class="secondary-button" id="zotero-keyword-refresh">刷新词库</button></form></div><div id="zotero-keyword-library">${loadingSkeleton("正在读取 Zotero 关键词库…")}</div>`, {
      toggle: field({ label: "启用 Zotero 关键词提取", key: "zotero_keywords_enabled", type: "checkbox", fallback: true, compact: true, controls: "zotero-sync-settings zotero-keyword-sync" }),
    }),
    section("报告收藏", `<p class="hint-text">仅在报告中点击「收入 Zotero」时写入。</p><label class="form-field"><span>保存目标文件夹</span><select id="zotero-save-collection"><option value="">不保存到 Zotero</option></select></label>`),
  ].join(divider());
  bindCommon(root);
  const librarySelect = $("#zotero-library", root);
  const libraryField = $("#zotero-library-field", root);
  const librarySummary = $("#zotero-library-summary", root);
  const saveCollectionSelect = $("#zotero-save-collection", root);
  const collectionHost = $("#zotero-collections", root);
  let keywordPage = 1;
  let keywordPageSize = state.pageData.zoteroKeywordPageSize || DEFAULT_PAGE_SIZE;
  let keywordQuery = "";
  let keywordType = "";
  const keywordExtractionField = $('[data-field="zotero_keywords_enabled"]', root);
  const updateKeywordSyncControls = () => {
    const enabled = Boolean(keywordExtractionField?.checked);
    const active = $("#zotero-keyword-sync-status", root)?.dataset.active === "true";
    const syncButton = $("#zotero-keyword-sync", root);
    if (syncButton) syncButton.disabled = active || !enabled;
  };
  keywordExtractionField?.addEventListener("change", updateKeywordSyncControls);
  updateKeywordSyncControls();
  function requireSaved() {
    if (hasUnsavedConfiguration()) { toast(localeText("请先保存设置。", "Save settings first."), "error"); return false; }
    return true;
  }
  let libraries = [];
  let collectionRequestId = 0;
  let keywordRequestId = 0;
  function refreshSelectedCollectionCounts() {
    $$('[data-zotero-collection-node]', collectionHost).forEach((node) => {
      const toggle = node.querySelector(":scope > .zotero-collection-row [data-zotero-collection-toggle]");
      const badge = node.querySelector(":scope > .zotero-collection-row [data-selected-descendants]");
      if (!toggle || !badge) return;
      const key = node.dataset.zoteroCollectionNode;
      const count = $$('[data-zotero-collection]:checked', node)
        .filter((checkbox) => checkbox.dataset.zoteroCollection !== key).length;
      const collapsed = toggle.getAttribute("aria-expanded") !== "true";
      badge.hidden = !collapsed || count === 0;
      badge.textContent = count ? localeText(`${count} 个已选子文件夹`, `${count} selected subcollections`) : "";
      if (count) badge.setAttribute("aria-label", localeText(`${count} 个已选子文件夹已折叠隐藏`, `${count} selected subcollections are hidden`));
      else badge.removeAttribute("aria-label");
    });
  }
  function refreshSaveCollectionOptions() {
    const selected = $$('[data-zotero-collection]:checked', collectionHost);
    const current = String(configValue("zotero_save_collection_key", "") || "");
    saveCollectionSelect.innerHTML = `<option value="">${escapeHtml(localeText("不保存到 Zotero", "No destination selected"))}</option>${selected.map((item) => `<option value="${escapeAttribute(item.dataset.zoteroCollection)}">${escapeHtml($(".zotero-collection-name", item.closest("label"))?.textContent || item.dataset.zoteroCollection)}</option>`).join("")}`;
    if (selected.some((item) => item.dataset.zoteroCollection === current)) saveCollectionSelect.value = current;
    else if (current) {
      state.draft.config.zotero_save_collection_key = "";
      markConfigurationDirty(saveCollectionSelect);
    }
    refreshPrettySelect(saveCollectionSelect);
  }
  saveCollectionSelect.addEventListener("change", () => {
    state.draft.config.zotero_save_collection_key = saveCollectionSelect.value;
    markConfigurationDirty(saveCollectionSelect);
  });
  async function loadCollections(forceRefresh = false) {
    const library = libraries.find((item) => `${item.kind}:${item.id}` === librarySelect.value);
    if (!library) return;
    const libraryKey = `${library.kind}:${library.id}`;
    const requestId = ++collectionRequestId;
    const button = $("#zotero-load", root);
    button.disabled = true;
    collectionHost.innerHTML = '<p class="empty-state">正在读取文件夹…</p>';
    try {
      const result = await api(`/api/zotero/collections?kind=${encodeURIComponent(library.kind)}&library_id=${encodeURIComponent(library.id)}${forceRefresh ? "&refresh=true" : ""}`);
      if (token !== state.renderToken || librarySelect.value !== libraryKey || requestId !== collectionRequestId) return;
      collectionHost.innerHTML = zoteroCollectionMarkup(result.items || []);
      $$('[data-zotero-collection]', collectionHost).forEach((checkbox) => checkbox.addEventListener("change", () => {
        state.draft.config.zotero_collection_keys = $$('[data-zotero-collection]:checked', collectionHost).map((item) => item.dataset.zoteroCollection);
        markConfigurationDirty(checkbox);
        refreshSelectedCollectionCounts();
        refreshSaveCollectionOptions();
      }));
      $$('[data-zotero-collection-toggle]', collectionHost).forEach((toggle) => toggle.addEventListener("click", () => {
        const expanded = toggle.getAttribute("aria-expanded") !== "true";
        const branch = document.getElementById(toggle.getAttribute("aria-controls"));
        if (!branch) return;
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.setAttribute("aria-label", `${localeText(expanded ? "折叠" : "展开", expanded ? "Collapse" : "Expand")} ${$(".zotero-collection-name", toggle.closest(".zotero-collection-row"))?.textContent || ""}`);
        toggle.classList.toggle("is-expanded", expanded);
        branch.hidden = !expanded;
        refreshSelectedCollectionCounts();
      }));
      refreshSelectedCollectionCounts();
      refreshSaveCollectionOptions();
      applyLocale(collectionHost);
      if (forceRefresh) toast(localeText("集合已读取。", "Collections loaded."), "success");
    } catch (error) {
      if (token === state.renderToken && librarySelect.value === libraryKey && requestId === collectionRequestId) {
        collectionHost.innerHTML = `<p class="issue-box">${escapeHtml(localizedError(error))}</p>`;
        applyLocale(collectionHost);
        toast(localizedError(error), "error");
      }
    } finally {
      if (requestId === collectionRequestId) button.disabled = false;
    }
  }
  async function loadLibraries(forceRefresh = false) {
    const button = $("#zotero-refresh-libraries", root);
    button.disabled = true;
    try {
      const result = await api(`/api/zotero/libraries${forceRefresh ? "?refresh=true" : ""}`);
      if (token !== state.renderToken) return;
      libraries = (result.items || []).filter((item) => ["user", "group"].includes(item.kind) && /^\d+$/.test(String(item.id)));
      const current = `${configValue("zotero_library_kind", "user")}:${configValue("zotero_library_id", "")}`;
      const selected = libraries.find((item) => `${item.kind}:${item.id}` === current) || libraries[0];
      librarySelect.innerHTML = libraries.map((item) => `<option value="${escapeAttribute(`${item.kind}:${item.id}`)}">${escapeHtml(item.kind === "user" ? localeText("个人文库", "My Library") : item.name)}</option>`).join("");
      if (!selected) {
        librarySelect.innerHTML = '<option value="">文库读取失败</option>';
        libraryField.hidden = false;
        librarySummary.hidden = true;
        collectionHost.innerHTML = '<p class="empty-state">尚无集合可选。</p>';
      } else {
        librarySelect.value = `${selected.kind}:${selected.id}`;
        const singlePersonalLibrary = libraries.length === 1 && selected.kind === "user";
        libraryField.hidden = singlePersonalLibrary;
        librarySummary.hidden = !singlePersonalLibrary;
        librarySummary.textContent = singlePersonalLibrary
          ? localeText("个人文库", "My Library")
          : "";
        if (current !== librarySelect.value) {
          state.draft.config.zotero_library_kind = selected.kind;
          state.draft.config.zotero_library_id = selected.id;
          state.draft.config.zotero_collection_keys = [];
          state.draft.config.zotero_save_collection_key = "";
          markConfigurationDirty();
        }
        await loadCollections();
      }
      refreshPrettySelect(librarySelect);
      applyLocale(root);
    } catch (error) {
      if (token !== state.renderToken) return;
      librarySelect.innerHTML = '<option value="">文库读取失败</option>';
      collectionHost.innerHTML = `<p class="issue-box">${escapeHtml(localizedError(error))}</p>`;
      refreshPrettySelect(librarySelect);
      applyLocale(collectionHost);
      toast(localizedError(error), "error");
    } finally { button.disabled = false; }
  }
  librarySelect.addEventListener("change", () => {
    const selected = libraries.find((item) => `${item.kind}:${item.id}` === librarySelect.value);
    if (!selected) return;
    state.draft.config.zotero_library_kind = selected.kind;
    state.draft.config.zotero_library_id = selected.id;
    state.draft.config.zotero_collection_keys = [];
    state.draft.config.zotero_save_collection_key = "";
    markConfigurationDirty();
    void loadCollections();
  });
  $("#zotero-load", root).addEventListener("click", () => loadCollections(true));
  $("#zotero-refresh-libraries", root).addEventListener("click", () => loadLibraries(true));
  async function loadKeywordLibrary() {
    const host = $("#zotero-keyword-library", root);
    const refreshButton = $("#zotero-keyword-refresh", root);
    if (!host) return;
    const requestId = ++keywordRequestId;
    beginFragmentRefresh(host, "正在读取 Zotero 关键词库…");
    if (refreshButton) refreshButton.disabled = true;
    const params = new URLSearchParams({ source: "zotero", page: String(keywordPage), page_size: String(keywordPageSize) });
    if (keywordType) params.set("term_type", keywordType);
    if (keywordQuery) params.set("q", keywordQuery);
    try {
      const result = await api(`/api/zotero/keyword-library?${params.toString()}`);
      if (token !== state.renderToken || state.page !== "zotero" || requestId !== keywordRequestId) return;
      if (replaceMarkupIfChanged(host, zoteroKeywordLibraryMarkup(result))) {
        bindPageSize(host, (size) => {
          keywordPageSize = size;
          state.pageData.zoteroKeywordPageSize = size;
          keywordPage = 1;
          return loadKeywordLibrary();
        });
        $$('[data-zotero-keyword-page]', host).forEach((button) => button.addEventListener("click", () => {
          keywordPage = Math.max(1, Number(button.dataset.zoteroKeywordPage) || 1);
          void loadKeywordLibrary();
        }));
        applyLocale(host);
      }
    } catch (error) {
      if (token !== state.renderToken || state.page !== "zotero" || requestId !== keywordRequestId) return;
      if (replaceMarkupIfChanged(host, `<p class="issue-box">${escapeHtml(localeText("关键词库读取失败。", "Could not load the keyword library."))} ${escapeHtml(localizedError(error))}</p>`)) applyLocale(host);
    } finally {
      if (requestId === keywordRequestId) {
        finishFragmentRefresh(host);
        if (refreshButton) refreshButton.disabled = false;
      }
    }
  }
  $("#zotero-keyword-search-form", root).addEventListener("submit", (event) => {
    event.preventDefault();
    keywordQuery = String($("#zotero-keyword-query", root).value || "").trim().slice(0, 200);
    keywordType = String($("#zotero-keyword-type", root).value || "");
    keywordPage = 1;
    void loadKeywordLibrary();
  });
  $("#zotero-keyword-type", root).addEventListener("change", (event) => {
    keywordType = String(event.target.value || "");
    keywordPage = 1;
    void loadKeywordLibrary();
  });
  $("#zotero-keyword-refresh", root).addEventListener("click", () => { void loadKeywordLibrary(); });
  $("#zotero-keyword-sync", root).addEventListener("click", async (event) => {
    if (!requireSaved()) return;
    if (!(configValue("zotero_collection_keys", []) || []).length) {
      toast(localeText("请先选择至少一个 Zotero 文件夹。", "Select at least one Zotero collection first."), "error");
      return;
    }
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = localeText("正在排队 Zotero 关键词同步…", "Queueing the Zotero keyword sync…");
    try {
      const result = await api("/api/tasks/zotero_keyword_sync", { method: "POST", body: { args: {} } });
      toast(result.already_active
        ? localeText("Zotero 关键词同步已在队列中或正在运行。", "A Zotero keyword sync is already queued or running.")
        : localeText("Zotero 关键词同步已加入队列。", "Zotero keyword sync queued."), "success");
      await refreshZoteroKeywordSyncStatus(root, token);
    } catch (error) {
      toast(localizedError(error), "error");
      button.disabled = false;
    } finally {
      button.textContent = localeText("立即同步", "Sync now");
    }
  });
  $("#zotero-sync-refresh", root).addEventListener("click", () => {
    void refreshZoteroKeywordSyncStatus(root, token);
  });
  void loadKeywordLibrary();
  void refreshZoteroKeywordSyncStatus(root, token);
  await loadLibraries();
}

function strategyDescription(strategy) {
  const descriptions = {
    core_relevance_v2: "主关键词的加权平均相关度和至少一个强匹配共同决定推荐资格；参考词和作者加分只影响合格论文排序。",
    legacy_weighted_keyword_v1: "主关键词、参考关键词与作者加分按权重累计，达到及格线即推荐；这些信号同时影响资格与排序。",
    weighted_keyword_with_penalties_v1: "在加权关键词 V1 上增加不关注关键词扣分；及格线只由加分项决定。",
    learned_preference_v1: "在加权关键词 V1 上叠加经限幅和衰减的学习偏好；学习项会影响资格与排序。",
  };
  return `<p class="info-box">${escapeHtml(descriptions[strategy] || descriptions.core_relevance_v2)}</p>`;
}

function strategyQualificationNotice(strategy) {
  if (strategy !== "core_relevance_v2") return "";
  const primary = configValue("primary_keywords", []);
  const hasPrimary = Array.isArray(primary) ? primary.some((item) => String(item || "").trim()) : Boolean(String(primary || "").trim());
  if (hasPrimary) return "";
  return configValue("enable_reference_extraction", false)
    ? '<p class="info-box">尚未配置主要关键词。此次运行会先从参考文献 PDF 提取可用关键词；提取到的关键词将临时作为核心集合。若没有可用 PDF 或提取结果为空，运行会给出明确提示。</p>'
    : '<p class="issue-box">尚未配置主要关键词，且参考文献关键词提取未启用。运行无法开始；请添加主要关键词，或启用参考文献关键词提取并提供参考 PDF。</p>';
}

function renderStrategyFields(strategy) {
  const maxKeywordScore = Math.max(1, Number(configValue("max_score_per_keyword", 10)) || 10);
  if (strategy === "core_relevance_v2") return `<div class="form-grid three">${field({ label: "核心相关性门槛", key: "core_relevance_threshold", type: "number", min: 0, max: maxKeywordScore, step: 0.5, fallback: 6 })}${field({ label: "核心词强匹配门槛", key: "core_keyword_min_score", type: "number", min: 0, max: maxKeywordScore, step: 0.5, fallback: 7 })}${field({ label: "参考词排序系数", key: "reference_ranking_weight", type: "number", min: 0, max: 5, step: 0.05, fallback: 0.25, help: "仅影响已合格论文的排序，不参与是否推荐。" })}</div>${field({ label: "每个关键词最高得分", key: "max_score_per_keyword", type: "number", min: 1, max: 100, fallback: 10 })}`;
  if (strategy === "learned_preference_v1") return `<div class="form-grid two">${field({ label: "学习权重衰减系数", key: "learned_weight_dampening", type: "number", min: 0, max: 1, step: 0.05, fallback: 0.5 })}${field({ label: "学习单项限幅", key: "learned_term_weight_cap", type: "number", min: 0.1, max: 10, step: 0.1, fallback: 2 })}</div>${legacyStrategyFields()}<div id="learned-library">${loadingSkeleton("正在读取偏好词库…")}</div>`;
  return legacyStrategyFields();
}

function legacyStrategyFields() { return `<div class="form-grid three">${field({ label: "基础分", key: "passing_score_base", type: "number", min: 0, max: 100, step: 0.5, fallback: 5 })}${field({ label: "权重系数", key: "passing_score_weight_coefficient", type: "number", min: 0, max: 20, step: 0.5, fallback: 3 })}${field({ label: "每个关键词最高得分", key: "max_score_per_keyword", type: "number", min: 1, max: 100, fallback: 10 })}</div>`; }

function legacyFormulaMarkup(count, totalWeight, base, coefficient) {
  const passing = base + coefficient * totalWeight;
  const hasReferenceExtraction = configValue("enable_reference_extraction", false) === true;
  if (state.language === "en") {
    const noun = count === 1 ? "primary keyword" : "primary keywords";
    const referenceNote = hasReferenceExtraction ? " Extracted reference keywords may raise the actual passing score." : "";
    return `With ${count} ${noun} at a total weight of ${totalWeight.toFixed(2)}: base passing score = ${base} + ${coefficient} × ${totalWeight.toFixed(2)} = <strong>${passing.toFixed(1)}</strong>.${referenceNote}`;
  }
  const referenceNote = hasReferenceExtraction ? " 参考关键词提取后，实际及格分可能增加。" : "";
  return `共 ${count} 个主关键词，总权重 ${totalWeight.toFixed(2)}：基准及格分 = ${base} + ${coefficient} × ${totalWeight.toFixed(2)} = <strong>${passing.toFixed(1)}</strong>。${referenceNote}`;
}

function legacyFormulaPreview(strategy) {
  if (strategy === "core_relevance_v2") return "";
  const primary = weightedEntries("primary_keyword_entries", "primary_keywords", "primary_keyword_weight", "keyword", "weight", 1);
  const count = primary.length;
  const totalWeight = primary.reduce((sum, entry) => sum + (Number.isFinite(Number(entry.weight)) ? Number(entry.weight) : 0), 0);
  const base = Number(configValue("passing_score_base", 5));
  const coefficient = Number(configValue("passing_score_weight_coefficient", 3));
  // Keep the number formatting and interactive preview identical in both
  // languages.  The legacy policy is one of the few UI messages assembled
  // from live form values, so the generic static catalogue cannot translate
  // it after rendering.
  return `<p id="legacy-formula-preview" class="info-box">${legacyFormulaMarkup(count, totalWeight, Number.isFinite(base) ? base : 5, Number.isFinite(coefficient) ? coefficient : 3)}</p>`;
}

function bindLegacyFormulaPreview(root, strategy) {
  if (strategy === "core_relevance_v2") return;
  const preview = $("#legacy-formula-preview", root);
  if (!preview) return;
  const update = () => {
    const primary = weightedEntries("primary_keyword_entries", "primary_keywords", "primary_keyword_weight", "keyword", "weight", 1);
    const count = primary.length;
    const totalWeight = primary.reduce((sum, entry) => sum + (Number.isFinite(Number(entry.weight)) ? Number(entry.weight) : 0), 0);
    const baseField = $('[data-field="passing_score_base"]', root);
    const coefficientField = $('[data-field="passing_score_weight_coefficient"]', root);
    const base = Number(baseField?.value ?? configValue("passing_score_base", 5));
    const coefficient = Number(coefficientField?.value ?? configValue("passing_score_weight_coefficient", 3));
    const normalizedBase = Number.isFinite(base) ? base : 5;
    const normalizedCoefficient = Number.isFinite(coefficient) ? coefficient : 3;
    preview.innerHTML = legacyFormulaMarkup(
      count, totalWeight, normalizedBase, normalizedCoefficient,
    );
  };
  $$('[data-field="passing_score_base"], [data-field="passing_score_weight_coefficient"]', root).forEach((element) => element.addEventListener("input", update));
}

function authorBonusEditor() {
  const entries = weightedEntries("author_bonus_entries", "expert_authors", "author_bonus_points", "author", "points", 5);
  return {
    id: "author-bonus-editor",
    entries,
    configKey: "author_bonus_entries",
    legacyNamesKey: "expert_authors",
    legacyValueKey: "author_bonus_points",
    nameKey: "author",
    valueKey: "points",
    nameLabel: "作者",
    valueLabel: "加分",
    placeholder: "例如 Alice Smith",
    min: 0,
    max: 50,
    step: 0.5,
    addLabel: "添加作者",
  };
}

function renderAuthorBonus(editor = authorBonusEditor()) {
  return section("作者加分", `<p class="hint-text">核心相关性 V2 中，作者加分仅影响合格论文排序。</p><div id="author-bonus-entry-region" hidden>${weightedEntryEditor(editor)}</div>`, {
    toggle: field({ label: "启用作者加分", key: "enable_author_bonus", type: "checkbox", fallback: false, compact: true, controls: "author-bonus-entry-region" }),
  });
}


function mineruSection() {
  const selected = configValue("pdf_parser_mode", "pymupdf") === "mineru";
  if (!selected) return "";
  return section("MinerU PDF 解析 API", `<p class="hint-text">Token 有效期 3 个月；连接测试可查看额度和到期时间。</p>${field({ label: "MinerU API Key", key: "MINERU_API_KEY", scope: "env", type: "secret" })}<div class="action-row"><a href="https://mineru.net/apiManage/apiKey" target="_blank" rel="noreferrer">打开 MinerU API 控制面板 ↗</a><button class="secondary-button" data-test-mineru="1">测试连接</button><span id="mineru-test-result" class="inline-result"></span></div>`);
}

function thirdPartySection() {
  // Environment values are text.  Use the shared boolean parser rather than
  // treating every value except the literal string "false" as enabled: older
  // hand-written .env files commonly use 0, no, or off as well.  This matches
  // the Streamlit panel's _env_toggle behaviour and keeps the hidden fields
  // consistent with what the worker will actually call.
  const openAlexEnabled = booleanValue(envValue("ENABLE_OPENALEX"), true);
  const semanticEnabled = booleanValue(envValue("ENABLE_SEMANTIC_SCHOLAR_TLDR"), true);
  const openAlexFields = `<p class="hint-text">API Key 可将每日额度提升至匿名额度的 10 倍，并支持用量查询。</p>${field({ label: "OpenAlex API Key", key: "OPENALEX_API_KEY", scope: "env", type: "secret" })}<div class="action-row"><a href="https://openalex.org/settings/api" target="_blank" rel="noreferrer">打开 OpenAlex API 控制台 ↗</a><button class="secondary-button" data-test-third="openalex">测试 OpenAlex 连接</button><span id="openalex-test-result" class="inline-result"></span></div>`;
  const semanticFields = `<p class="hint-text">匿名额度共享；API Key 默认每秒 1 次，应用会自动限速。</p>${field({ label: "将 TL;DR 翻译为中文", key: "TRANSLATE_SEMANTIC_SCHOLAR_TLDR", scope: "env", type: "checkbox", fallback: true })}${field({ label: "Semantic Scholar API Key", key: "SEMANTIC_SCHOLAR_API_KEY", scope: "env", type: "secret" })}<div class="action-row"><a href="https://www.semanticscholar.org/product/api#api-key-form" target="_blank" rel="noreferrer">打开 Semantic Scholar API 申请页 ↗</a><button class="secondary-button" data-test-third="semantic_scholar">测试 Semantic Scholar 连接</button><span id="semantic_scholar-test-result" class="inline-result"></span></div>`;
  const content = [
    `<div class="subsection"><div class="card-heading-row"><h3>OpenAlex</h3>${toggleField("启用 OpenAlex 来源", `id="openalex-enabled" ${openAlexEnabled ? "checked" : ""}`, { compact: true, controls: "openalex-dependent" })}</div><div id="openalex-dependent" ${openAlexEnabled ? "" : "hidden"}>${openAlexFields}</div></div>`,
    `<div class="subsection"><div class="card-heading-row"><h3>Semantic Scholar</h3>${toggleField("启用 Semantic Scholar TL;DR 增强", `id="semantic-enabled" ${semanticEnabled ? "checked" : ""}`, { compact: true, controls: "semantic-dependent" })}</div><div id="semantic-dependent" ${semanticEnabled ? "" : "hidden"}>${semanticFields}</div></div>`,
  ].join("");
  return section("第三方论文来源 API", content);
}

function zoteroApiSection() {
  return section("Zotero 文库 API", `${field({ label: "Zotero API Key", key: "ZOTERO_API_KEY", scope: "env", type: "secret" })}<div class="action-row"><a href="https://www.zotero.org/settings/keys/new" target="_blank" rel="noreferrer">创建 Zotero API Key ↗</a><button class="secondary-button" data-test-zotero="1">测试 Zotero 连接</button><span id="zotero-test-result" class="inline-result"></span></div>`);
}

const LLM_ROLES = Object.freeze([
  { id: "cheap", prefix: "CHEAP_LLM", label: "低成本模型", hint: "用于评分、关键词等高频任务。" },
  { id: "smart", prefix: "SMART_LLM", label: "高成本模型", hint: "用于深度分析等高质量任务。" },
]);

const LLM_API_PRESETS = Object.freeze([
  { id: "openai", label: "OpenAI", baseUrl: "https://api.openai.com/v1" },
  { id: "deepseek", label: "DeepSeek", baseUrl: "https://api.deepseek.com/v1" },
  { id: "custom", label: "自定义 OpenAI 兼容服务", baseUrl: "" },
]);
const LLM_SELECTED_MODEL_LIMIT = 100;

function llmWorkspace() {
  const value = configValue("llm_workspace", null);
  if (value && typeof value === "object") return value;
  // The server supplies the legacy compatibility view. Keep an incomplete
  // response usable without inventing provider credentials in the browser.
  return { version: 1, api_providers: [], subscription_models: {}, roles: Object.fromEntries(LLM_ROLES.map((meta) => [meta.id, {
    auth_mode: String(envValue(`${meta.prefix}__AUTH_MODE`, "api_key")), provider_id: "", model: String(envValue(`${meta.prefix}__MODEL_NAME`, "")),
  }])) };
}

function llmRole(role, workspace = llmWorkspace()) {
  return workspace.roles?.[role] || { auth_mode: "api_key", provider_id: "", model: "" };
}

function copyLlmWorkspace() {
  const next = JSON.parse(JSON.stringify(llmWorkspace()));
  next.api_providers ||= [];
  next.subscription_models ||= {};
  next.roles ||= {};
  return next;
}

function editLlmWorkspace(update, origin) {
  if (!can("manage_env")) return;
  const next = copyLlmWorkspace();
  if (update(next) === false) return;
  state.draft.config.llm_workspace = next;
  state.draft.reloadLlmEdits?.push(update);
  markConfigurationDirty(origin);
}

function llmProvider(id, workspace = llmWorkspace()) {
  return (workspace.api_providers || []).find((item) => item.id === id);
}

function llmProviderKey(id) { return `LLM_PROVIDER_${String(id).toUpperCase()}__API_KEY`; }
function llmProviderTitle(name) { return String(name ?? "").trim() || localeText("未命名供应商", "Unnamed provider"); }
function llmRoleLabel(role) { return role === "cheap" ? localeText("低成本模型", "Low-cost model") : localeText("高成本模型", "High-cost model"); }

function llmUi() {
  if (!state.pageData.llmUi) {
    const workspace = llmWorkspace();
    state.pageData.llmUi = {
      token: state.renderToken, providers: new Map(), subscriptions: new Map(),
      activeAccount: null, accounts: [], accountReady: false, accountChanging: false, roleMemory: {},
      subscriptionProvider: "openai_siwc", subscriptionProviders: [{ id: "openai_siwc", label: "ChatGPT" }],
      legacyModels: Object.keys(workspace.subscription_models || {}).length ? []
        : LLM_ROLES.filter((meta) => workspace.roles?.[meta.id]?.auth_mode === "subscription")
          .map((meta) => workspace.roles[meta.id].model).filter(Boolean),
    };
  }
  return state.pageData.llmUi;
}

function llmModelListState(kind, id) {
  const map = kind === "provider" ? llmUi().providers : llmUi().subscriptions;
  if (!map.has(id)) map.set(id, { models: [], query: "", limit: 80, loaded: false, loading: false, version: 0, message: "", error: false, open: false });
  return map.get(id);
}

function llmSelectedModels(kind, id, workspace = llmWorkspace()) {
  return kind === "provider" ? (llmProvider(id, workspace)?.models || []) : (workspace.subscription_models?.[id] || []);
}

function llmModelUsers(kind, id, model = null) {
  return LLM_ROLES.filter((meta) => {
    const role = llmRole(meta.id);
    const usesSource = kind === "provider"
      ? role.auth_mode === "api_key" && role.provider_id === id
      : role.auth_mode === "subscription" && llmUi().activeAccount?.client_id === id;
    return usesSource && (model === null || role.model === model);
  });
}

function llmUsageMessage(users) {
  const names = users.map((meta) => llmRoleLabel(meta.id)).join(localeText("、", ", "));
  return localeText(`${names}正在使用，请先为该角色更换模型。`, `${names} is using this selection. Choose another model for that role first.`);
}

function llmRoleSource(role) {
  return role.auth_mode === "subscription" ? "subscription" : role.provider_id ? `api:${role.provider_id}` : "";
}

function llmSourceOptions(roleId) {
  const value = llmRoleSource(llmRole(roleId));
  const providers = llmWorkspace().api_providers || [];
  const missing = value.startsWith("api:") && !providers.some((provider) => value === `api:${provider.id}`);
  return `<option value="">${escapeHtml(localeText("请选择来源", "Choose a source"))}</option>`
    + (missing ? `<option value="${escapeAttribute(value)}" selected disabled>${localeText("供应商已移除", "Provider removed")}</option>` : "")
    + providers.map((provider) => `<option translate="no" value="api:${escapeAttribute(provider.id)}" ${value === `api:${provider.id}` ? "selected" : ""}>${escapeHtml(provider.name)}</option>`).join("")
    + `<option value="subscription" ${value === "subscription" ? "selected" : ""}>${localeText("ChatGPT 订阅（仅推理等级）", "ChatGPT subscription (reasoning effort only)")}</option>`;
}

function llmModelSelection(roleId) {
  const role = llmRole(roleId);
  const workspace = llmWorkspace();
  const subscription = role.auth_mode === "subscription";
  const active = llmUi().activeAccount;
  const models = subscription ? (workspace.subscription_models?.[active?.client_id] || []) : (llmProvider(role.provider_id)?.models || []);
  const selected = String(role.model || "");
  const matching = models.includes(selected);
  let problem = "";
  if (!subscription && !role.provider_id) problem = localeText("请先选择来源，再选择模型。", "Choose a source, then a model.");
  else if (subscription && llmUi().accountChanging) problem = localeText("正在切换账户，请稍候。", "Switching accounts. Please wait.");
  else if (selected && !matching) problem = subscription
    ? localeText("当前模型不在此账户的常用模型中，请重新选择。", "This model is not selected for the current account. Choose a model again.")
    : localeText("当前模型不在供应商的已选模型中，请重新选择。", "This model is not selected for its provider. Choose a model again.");
  else if (!models.length) problem = subscription
    ? localeText("先在下方当前订阅账户的卡片中添加模型。", "Add models in the current subscription account card below first.")
    : localeText("先在下方对应供应商中添加模型。", "Add models to this provider below first.");
  const options = `<option value="" disabled hidden ${selected ? "" : "selected"}>${escapeHtml(localeText("请选择模型", "Choose a model"))}</option>`
    + (selected && !matching ? `<option translate="no" value="${escapeAttribute(selected)}" selected disabled>${escapeHtml(selected)}</option>` : "")
    + models.map((model) => `<option translate="no" value="${escapeAttribute(model)}" ${model === selected ? "selected" : ""}>${escapeHtml(model)}</option>`).join("");
  return { options, problem, hasModels: models.length > 0, valid: Boolean(selected && matching && !(subscription && llmUi().accountChanging)), subscription };
}

function llmModelCard(meta) {
  const selected = llmModelSelection(meta.id);
  return `<article class="llm-model-card" data-llm-model-card="${meta.id}">
    <div class="llm-model-heading"><div><h3>${escapeHtml(meta.label)}</h3><p>${escapeHtml(meta.hint)}</p></div></div>
    <div class="llm-role-selectors">
      <label class="form-field"><span>${localeText("来源", "Source")}</span><select data-llm-role-source="${meta.id}">${llmSourceOptions(meta.id)}</select></label>
      <label class="form-field"><span>${localeText("模型", "Model")}</span><select data-llm-role-model="${meta.id}" ${selected.hasModels ? "" : "disabled"}>${selected.options}</select></label>
    </div>
    <p class="llm-role-problem" data-llm-role-problem="${meta.id}" ${selected.problem ? "" : "hidden"}>${escapeHtml(selected.problem)}</p>
    <div class="llm-parameters"><div class="form-grid two llm-parameter-grid">
      ${field({ label: "参数模式", key: `${meta.prefix}__PARAMETER_MODE`, scope: "env", type: "select", fallback: "auto", choices: [{ value: "auto", label: "自动（优先温度，不支持时用推理等级）" }, { value: "reasoning", label: "推理等级" }, { value: "temperature", label: "温度" }] })}
      <div id="${meta.id}-reasoning-fields">${field({ label: "推理等级", key: `${meta.prefix}__REASONING_EFFORT`, scope: "env", type: "select", fallback: "medium", choices: ["none", "minimal", "low", "medium", "high", "xhigh", "max"] })}</div>
      <div id="${meta.id}-temperature-fields">${field({ label: "温度", key: `${meta.prefix}__TEMPERATURE`, scope: "env", type: "range", min: 0, max: 2, step: 0.1, fallback: 0.3 })}</div>
    </div></div>
    <div class="action-row llm-test-row"><button type="button" class="secondary-button" data-test-llm="${meta.id}">${localeText("测试模型", "Test model")}</button><span id="${meta.id}-test-result" class="inline-result" role="status"></span></div>
  </article>`;
}

function llmWorkspaceSection() {
  return section("LLM 模型与授权", `<p class="hint-text llm-workspace-hint">${localeText("保存后，新任务使用所选模型。模型测试会发送一次简短推理请求，消耗少量 API 用量或订阅额度。", "New tasks use your selected models after saving. Model tests send a short inference request and consume a small amount of API usage or subscription allowance.")}</p><div class="llm-model-grid">${LLM_ROLES.map(llmModelCard).join("")}</div>`, { className: "llm-workspace" });
}

function syncLlmParameterFields(root, meta) {
  const mode = String(envValue(`${meta.prefix}__PARAMETER_MODE`, "auto"));
  const subscription = llmRole(meta.id).auth_mode === "subscription";
  $(`#${meta.id}-reasoning-fields`, root).hidden = !subscription && mode === "temperature";
  $(`#${meta.id}-temperature-fields`, root).hidden = subscription || mode === "reasoning";
}

function refreshLlmRoleChoices(root) {
  LLM_ROLES.forEach((meta) => {
    const select = $(`[data-llm-role-model="${meta.id}"]`, root);
    if (!select) return;
    const selection = llmModelSelection(meta.id);
    const source = $(`[data-llm-role-source="${meta.id}"]`, root);
    source.innerHTML = llmSourceOptions(meta.id);
    refreshPrettySelect(source);
    select.innerHTML = selection.options;
    select.disabled = !selection.hasModels;
    refreshPrettySelect(select);
    const problem = $(`[data-llm-role-problem="${meta.id}"]`, root);
    problem.textContent = selection.problem;
    problem.hidden = !selection.problem;
    syncLlmParameterFields(root, meta);
  });
}

let openLlmModelPicker = null;
let llmModelPositionFrame = 0;

function llmModelPicker(kind, id) {
  const entry = llmModelListState(kind, id);
  const controlId = `llm-model-picker-${++listboxSequence}`;
  return `<div class="llm-model-picker" data-model-picker="${kind}" data-model-owner="${escapeAttribute(id)}">
    <div class="llm-model-toolbar"><div class="form-field"><span id="${controlId}-label">${localeText("添加模型", "Add model")}</span>
      <div class="llm-model-combobox" data-model-combobox>
        <input data-model-query role="combobox" aria-autocomplete="list" aria-haspopup="listbox" aria-expanded="false" aria-controls="${controlId}-options" aria-labelledby="${controlId}-label" autocomplete="off" spellcheck="false" maxlength="256" value="${escapeAttribute(entry.query)}" placeholder="${localeText("选择模型，或输入模型名称后回车添加", "Choose a model or enter its ID and press Enter")}" />
        <button type="button" class="llm-model-toggle" data-model-toggle aria-label="${localeText("展开模型列表", "Open model list")}" aria-controls="${controlId}-options" aria-expanded="false"><i class="dropdown-chevron" aria-hidden="true"></i></button>
        <div class="llm-model-options" data-model-options id="${controlId}-options" role="listbox" aria-labelledby="${controlId}-label" hidden></div>
      </div></div><button type="button" class="secondary-button" ${kind === "provider" ? "data-provider-fetch" : 'id="subscription-fetch-models" disabled'}>${localeText("获取模型", "Fetch models")}</button></div>
    <p class="inline-result llm-catalogue-status" data-model-status role="status"></p><div class="llm-selected-models" data-model-selected role="list" aria-label="${localeText("已添加模型", "Added models")}"></div>
  </div>`;
}

function closeLlmModelPicker(picker = openLlmModelPicker) {
  if (!picker) return;
  $('[data-model-options]', picker).hidden = true;
  const input = $('[data-model-query]', picker);
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
  $('[data-model-toggle]', picker).setAttribute("aria-expanded", "false");
  $('[data-model-combobox]', picker).classList.remove("is-open", "opens-upward");
  if (openLlmModelPicker === picker) openLlmModelPicker = null;
}

function positionLlmModelPicker(picker) {
  if (!picker?.isConnected || $('[data-model-options]', picker).hidden) return;
  const combo = $('[data-model-combobox]', picker);
  const options = $('[data-model-options]', picker);
  const rect = $('[data-model-query]', picker).getBoundingClientRect();
  const viewport = window.visualViewport;
  const top = viewport?.offsetTop || 0;
  const bottom = top + (viewport?.height || window.innerHeight);
  const below = Math.max(0, bottom - rect.bottom - 12);
  const above = Math.max(0, rect.top - top - 12);
  const upward = below < Math.min(240, options.scrollHeight) && above > below;
  combo.classList.toggle("opens-upward", upward);
  options.style.maxHeight = `${Math.min(264, upward ? above : below)}px`;
  options.style.width = `${Math.max(rect.width, Math.min(picker.getBoundingClientRect().right, window.innerWidth - 12) - rect.left)}px`;
}

function scheduleLlmModelPosition() {
  if (!openLlmModelPicker?.isConnected || llmModelPositionFrame) return;
  llmModelPositionFrame = requestAnimationFrame(() => {
    llmModelPositionFrame = 0;
    positionLlmModelPicker(openLlmModelPicker);
  });
}

function showLlmModelPicker(picker) {
  const input = $('[data-model-query]', picker);
  if (input.disabled) return;
  if (openLlmModelPicker && openLlmModelPicker !== picker) closeLlmModelPicker();
  openLlmModelPicker = picker;
  $('[data-model-combobox]', picker).classList.add("is-open");
  $('[data-model-options]', picker).hidden = false;
  input.setAttribute("aria-expanded", "true");
  $('[data-model-toggle]', picker).setAttribute("aria-expanded", "true");
  positionLlmModelPicker(picker);
}

function llmModelEditingAllowed(kind, id) {
  if (!can("manage_env")) return false;
  const ui = llmUi();
  return kind === "provider" || Boolean(id && ui.accountReady && !ui.accountChanging && !ui.storageError && ui.activeAccount?.client_id === id);
}

function renderLlmModelOptions(picker) {
  if (!picker) return;
  const kind = picker.dataset.modelPicker;
  const id = picker.dataset.modelOwner;
  const entry = llmModelListState(kind, id);
  const selected = llmSelectedModels(kind, id);
  const selectedSet = new Set(selected);
  const query = entry.query.trim();
  const search = query.toLocaleLowerCase();
  const filtered = entry.models.filter((item) => !selectedSet.has(item.id) && `${item.id} ${item.display_name}`.toLocaleLowerCase().includes(search));
  const list = $('[data-model-options]', picker);
  const scrollTop = list.scrollTop;
  const activeModel = $('[data-model-option][aria-selected="true"]', list)?.dataset.modelId;
  const canCreate = validLlmModelId(query) && !selectedSet.has(query) && !entry.models.some((item) => item.id === query);
  const choices = filtered.slice(0, entry.limit).map((item, index) => `<button type="button" role="option" tabindex="-1" translate="no" id="${list.id}-${index}" aria-selected="false" data-model-option data-model-id="${escapeAttribute(item.id)}">${escapeHtml(item.id)}</button>`);
  if (canCreate) choices.push(`<button type="button" role="option" tabindex="-1" translate="no" id="${list.id}-create" aria-selected="false" data-model-option data-model-create data-model-id="${escapeAttribute(query)}">${escapeHtml(localeText(`添加“${query}”`, `Add “${query}”`))}</button>`);
  if (filtered.length > entry.limit) choices.push(`<button type="button" role="option" tabindex="-1" id="${list.id}-more" aria-selected="false" data-model-more>${localeText("显示更多模型", "Show more models")}</button>`);
  list.innerHTML = choices.join("") || `<p class="empty-state">${escapeHtml(selectedSet.has(query) ? localeText("该模型已添加。", "This model is already added.") : entry.loading ? localeText("正在获取模型…", "Fetching models…") : query ? localeText("没有匹配的模型，可输入完整模型名称添加。", "No matching models. Enter a complete model ID to add it.") : localeText("获取模型后选择，或输入模型名称添加。", "Fetch models to choose one, or type a model ID to add it."))}</p>`;
  list.scrollTop = scrollTop;
  const input = $('[data-model-query]', picker);
  const active = $$('[data-model-option]', list).find((option) => option.dataset.modelId === activeModel);
  if (active) { active.setAttribute("aria-selected", "true"); input.setAttribute("aria-activedescendant", active.id); }
  else input.removeAttribute("aria-activedescendant");
  const allowed = llmModelEditingAllowed(kind, id);
  input.disabled = $('[data-model-toggle]', picker).disabled = !allowed;
  const selectedList = $('[data-model-selected]', picker);
  // Keep selected rows and scroll state stable while filtering the catalogue.
  const selectedSignature = JSON.stringify([selected, allowed, state.language]);
  if (selectedList._adrSelectedModelSignature !== selectedSignature) {
    const selectedScroll = selectedList.scrollTop;
    selectedList.innerHTML = selected.map((model) => `<div class="llm-selected-model" role="listitem" translate="no"><span>${escapeHtml(model)}</span><button type="button" class="icon-danger" data-model-remove data-model-id="${escapeAttribute(model)}" aria-label="${escapeAttribute(localeText(`移除 ${model}`, `Remove ${model}`))}" ${allowed ? "" : "disabled"}>×</button></div>`).join("");
    selectedList.hidden = !selected.length;
    selectedList.scrollTop = selectedScroll;
    selectedList._adrSelectedModelSignature = selectedSignature;
  }
  const message = $('[data-model-status]', picker);
  message.textContent = entry.loading ? localeText("正在获取模型…", "Fetching models…")
    : typeof entry.message === "function" ? entry.message() : localizedString(entry.message);
  message.className = `inline-result llm-catalogue-status${entry.error ? " error" : ""}`;
  const fetchButton = $('[data-provider-fetch], #subscription-fetch-models', picker);
  fetchButton.disabled = entry.loading || !allowed || (kind === "subscription" && !(llmUi().activeAccount?.connected && llmUi().activeAccount?.authorized));
  if (!allowed) closeLlmModelPicker(picker);
  else positionLlmModelPicker(picker);
}

function llmProviderCard(provider) {
  const entry = llmModelListState("provider", provider.id);
  const key = llmProviderKey(provider.id);
  const placeholder = secretConfigured(key) ? localeText("已配置；留空则保持不变", "Configured; leave blank to keep it") : localeText("请输入 API Key", "Enter API key");
  return `<details class="llm-provider-card" data-llm-provider="${escapeAttribute(provider.id)}" ${entry.open ? "open" : ""}><summary><strong class="llm-provider-title" data-provider-title translate="no">${escapeHtml(llmProviderTitle(provider.name))}</strong></summary><div class="llm-provider-body">
    <div class="form-grid two"><label class="form-field"><span>${localeText("供应商名称", "Provider name")}</span><input data-provider-name maxlength="80" value="${escapeAttribute(provider.name)}" /></label><label class="form-field"><span>Base URL</span><input data-provider-url type="url" maxlength="2048" value="${escapeAttribute(provider.base_url)}" placeholder="https://api.example.com/v1" /></label></div>
    <div class="llm-provider-credentials"><label class="form-field"><span>API Key</span><input type="password" data-provider-key data-field="${escapeAttribute(key)}" data-scope="env" data-secret="1" autocomplete="new-password" value="${escapeAttribute(state.draft.env[key] || "")}" placeholder="${escapeAttribute(placeholder)}" /></label></div>
    ${llmModelPicker("provider", provider.id)}
    <div class="action-row llm-provider-actions"><button type="button" class="danger-button compact-button" data-provider-delete>${localeText("删除供应商", "Delete provider")}</button></div>
  </div></details>`;
}

function llmProvidersSection() {
  const providers = llmWorkspace().api_providers || [];
  return section(localeText("API 供应商", "API Providers"), `<div class="llm-provider-add"><label class="form-field"><span>${localeText("添加供应商", "Add a provider")}</span><select id="llm-api-provider">${LLM_API_PRESETS.map((preset) => `<option value="${preset.id}">${escapeHtml(preset.id === "custom" ? localeText(preset.label, "Custom OpenAI-compatible service") : preset.label)}</option>`).join("")}</select></label><button type="button" class="primary-button" id="llm-provider-add">${localeText("添加供应商", "Add provider")}</button></div><div id="llm-providers">${providers.map(llmProviderCard).join("")}</div><p id="llm-providers-empty" class="empty-state" ${providers.length ? "hidden" : ""}>${localeText("尚未添加 API 供应商。", "No API providers added yet.")}</p>`, { id: "llm-providers", className: "llm-providers-section" });
}

function subscriptionCallbackPanel() {
  return `<section id="subscription-callback" class="subscription-callback" aria-labelledby="subscription-callback-heading" hidden>
    <h3 id="subscription-callback-heading"></h3>
    <p id="subscription-callback-help" class="hint-text"></p>
    <a id="subscription-authorization-link" target="_blank" rel="noopener noreferrer" hidden></a>
    <form id="subscription-callback-form">
      <div class="form-field"><input id="subscription-callback-url" type="url" autocomplete="off" spellcheck="false" maxlength="18000" required aria-label="${escapeAttribute(localeText("完整回调地址", "Full callback URL"))}" aria-describedby="subscription-callback-help" placeholder="${escapeAttribute(localeText("粘贴授权后地址栏中的完整地址", "Paste the full address shown after authorization"))}" /></div>
      <div class="action-row"><button id="subscription-callback-submit" class="primary-button" type="submit">${localeText("完成授权", "Complete sign-in")}</button><span id="subscription-callback-result" class="inline-result" role="status" aria-live="polite"></span></div>
    </form>
  </section>`;
}

function subscriptionAuthorizationState() {
  // Keep the pending UI through locale changes within this page. Callback
  // codes are never retained in this state or browser storage.
  return llmUi().authorization ||= { visible: false, starting: false, completing: false, url: "", retryUrl: "", callbackMode: "", error: "" };
}

function renderSubscriptionCallback(root) {
  const panel = $('#subscription-callback', root);
  if (!panel) return;
  const authorization = subscriptionAuthorizationState();
  panel.hidden = !authorization.visible;
  const busy = authorization.starting || authorization.completing;
  const canSubmit = Boolean(authorization.url);
  const manual = authorization.callbackMode === "manual";
  $('#subscription-callback-heading', panel).textContent = authorization.retryUrl
    ? localeText("重新授权 ChatGPT", "Retry ChatGPT sign-in")
    : manual ? localeText("粘贴回调地址完成授权", "Paste the callback URL to finish sign-in")
    : localeText("回调页面打不开？在此完成授权", "Callback page unavailable? Complete sign-in here");
  const help = $('#subscription-callback-help', panel);
  help.hidden = !busy && !canSubmit;
  help.textContent = manual
    ? localeText("OpenAI 会跳回当前设备的 127.0.0.1。请在 5 分钟内复制地址栏中的完整地址，回到发起授权的面板提交。", "OpenAI returns to 127.0.0.1 on this device. Copy the full address and submit it in the panel that started sign-in within 5 minutes.")
    : localeText("若回调页面打不开，请在 5 分钟内复制地址栏中的完整地址，回到发起授权的面板提交。", "If the callback page cannot open, copy its full address and submit it in the panel that started sign-in within 5 minutes.");
  const link = $('#subscription-authorization-link', panel);
  const linkUrl = authorization.retryUrl || authorization.url;
  link.hidden = !linkUrl;
  if (linkUrl) link.href = linkUrl;
  else link.removeAttribute("href");
  link.textContent = authorization.retryUrl
    ? localeText("重新打开 OpenAI 授权页面", "Reopen the OpenAI authorization page")
    : localeText("打开 OpenAI 授权页面", "Open the OpenAI authorization page");
  const submit = $('#subscription-callback-submit', panel);
  submit.disabled = busy || !canSubmit;
  submit.hidden = !busy && !canSubmit;
  const input = $('#subscription-callback-url', panel);
  input.disabled = submit.disabled;
  input.closest(".form-field").hidden = submit.hidden;
  if (!authorization.visible) input.value = "";
  const result = $('#subscription-callback-result', panel);
  result.className = `inline-result${authorization.error ? " error" : ""}`;
  result.textContent = authorization.starting ? localeText("正在打开授权页面…", "Opening the authorization page…")
    : authorization.completing ? localeText("正在完成授权…", "Completing sign-in…") : localizedString(authorization.error);
}

function llmSubscriptionDetails() {
  return section(localeText("订阅账户", "Subscription Accounts"), `<div id="llm-subscription-auth">
    <p class="hint-text llm-subscription-intro">${localeText("两档模型共用当前账户，常用模型按账户保存。", "Both model roles use the current account. Model selections are saved per account.")}</p>
    <div class="llm-subscription-toolbar"><label class="form-field"><span>${localeText("订阅服务", "Subscription service")}</span><select id="subscription-provider-select"><option value="openai_siwc">ChatGPT</option></select></label>
      <div class="action-row llm-subscription-actions"><button class="primary-button" id="subscription-authorize" type="button" disabled>${localeText("授权 ChatGPT", "Authorize ChatGPT")}</button></div>
    </div><p id="subscription-connection-state" class="hint-text" role="status">${localeText("正在读取授权状态…", "Loading authorization status…")}</p>
    <div id="subscription-accounts" class="llm-subscription-accounts"></div>
    <div id="subscription-chatgpt-help">${subscriptionCallbackPanel()}<p class="hint-text"><a href="https://chatgpt.com/#settings" target="_blank" rel="noreferrer">${localeText("ChatGPT 设置与额度", "ChatGPT settings and usage")} ↗</a></p></div>
  </div>`, { id: "llm-subscription" });
}

function llmSubscriptionProvider(account) { return account?.provider || "openai_siwc"; }

function renderLlmSubscriptionAccounts(root) {
  const ui = llmUi();
  const host = $('#subscription-accounts', root);
  const accounts = ui.accounts.filter((account) => llmSubscriptionProvider(account) === ui.subscriptionProvider);
  const activeId = ui.activeAccount?.client_id;
  const signature = JSON.stringify([state.language, ui.subscriptionProvider, activeId, accounts]);
  if (host._adrAccountsSignature !== signature) {
    const previousPicker = $('#subscription-model-picker', host);
    const visibleActive = accounts.find((account) => account.client_id === activeId);
    if (previousPicker && previousPicker.firstElementChild?.dataset.modelOwner !== visibleActive?.client_id) closeLlmModelPicker(previousPicker.firstElementChild);
    host.innerHTML = accounts.map((account) => {
      const id = escapeAttribute(account.client_id);
      const current = account.client_id === activeId;
      const connected = account.connected && account.authorized;
      return `<article class="llm-subscription-account${current ? " is-current" : ""}" data-subscription-account="${id}" data-subscription-provider="${escapeAttribute(llmSubscriptionProvider(account))}" ${current ? 'aria-current="true"' : ""} aria-labelledby="subscription-account-name-${id}">
        <div class="llm-subscription-account-heading"><div class="llm-subscription-account-name"><h3 id="subscription-account-name-${id}" translate="no">${escapeHtml(account.label || "ChatGPT")}</h3></div><div class="action-row llm-subscription-account-toolbar"><button type="button" class="secondary-button" data-subscription-refresh="${id}">${localeText("刷新账户", "Refresh account")}</button>${account.connected ? `<button type="button" class="danger-button" data-subscription-disconnect="${id}">${localeText("断开账户", "Disconnect account")}</button>` : ""}</div></div>
        ${connected ? "" : `<p class="hint-text llm-subscription-account-status">${localeText("需要重新授权", "Reauthorization needed")}</p>`}
        <p class="inline-result llm-subscription-account-result" data-subscription-result="${id}" role="status" aria-live="polite" hidden></p>
        <div class="action-row llm-subscription-account-actions">${!current ? `<button type="button" class="secondary-button" data-subscription-select="${id}">${localeText("设为当前账户", "Use this account")}</button>` : !connected && ui.subscriptionProvider === "openai_siwc" ? `<button type="button" class="primary-button" data-subscription-reauthorize="${id}">${localeText("重新授权", "Reauthorize")}</button>` : ""}</div>
        ${current ? '<div id="subscription-model-picker"></div>' : ""}
      </article>`;
    }).join("");
    const picker = $('#subscription-model-picker', host);
    if (picker && previousPicker?.firstElementChild?.dataset.modelOwner === visibleActive?.client_id) picker.replaceWith(previousPicker);
    host._adrAccountsSignature = signature;
    applyLocale(host);
  }
  const disabled = !ui.accountReady || ui.accountChanging || ui.storageError;
  $$('[data-subscription-select], [data-subscription-disconnect], [data-subscription-reauthorize]', host).forEach((button) => { button.disabled = Boolean(disabled); });
  const authorization = subscriptionAuthorizationState();
  if (authorization.starting || authorization.completing) $$('[data-subscription-reauthorize]', host).forEach((button) => { button.disabled = true; });
  const refresh = ui.accountRefresh;
  $$('[data-subscription-refresh]', host).forEach((button) => { button.disabled = Boolean(ui.accountChanging || refresh?.loading); });
  $$('[data-subscription-result]', host).forEach((result) => {
    const selected = refresh?.id === result.dataset.subscriptionResult;
    result.textContent = selected ? refresh.loading ? localeText("正在刷新账户…", "Refreshing account…")
      : refresh.error ? localizedString(refresh.error) : localeText("账户状态已刷新。", "Account status refreshed.") : "";
    result.className = `inline-result llm-subscription-account-result${selected && refresh.error ? " error" : ""}`;
    result.hidden = !result.textContent;
  });
  host.hidden = !accounts.length;
  refreshLlmSubscriptionPicker(root);
}

function renderLlmSubscriptionControls(root) {
  const ui = llmUi();
  const accounts = ui.accounts.filter((account) => llmSubscriptionProvider(account) === ui.subscriptionProvider);
  const active = accounts.find((account) => account.client_id === ui.activeAccount?.client_id);
  const service = ui.subscriptionProviders.find((provider) => provider.id === ui.subscriptionProvider);
  const valid = active?.connected && active?.authorized;
  const authorize = $('#subscription-authorize', root);
  const authorization = subscriptionAuthorizationState();
  authorize.disabled = !ui.accountReady || ui.accountChanging || ui.storageError || authorization.starting || authorization.completing || ui.subscriptionProvider !== "openai_siwc";
  authorize.dataset.newAccount = String(accounts.length > 0);
  authorize.textContent = accounts.length ? localeText("添加账户", "Add account") : localeText(`授权 ${service?.label || "ChatGPT"}`, `Authorize ${service?.label || "ChatGPT"}`);
  $('#subscription-chatgpt-help', root).hidden = ui.subscriptionProvider !== "openai_siwc";
  const target = $('#subscription-connection-state', root);
  if (ui.storageError) target.textContent = localeText("授权存储不可用或权限不安全，请检查本地订阅凭据目录。", "Credential storage is unavailable or insecure. Check the local subscription credential directory.");
  else if (ui.accountChanging) target.textContent = localeText("正在更新账户，请稍候…", "Updating the account. Please wait…");
  else if (ui.statusError) target.textContent = localeText("无法读取授权状态：", "Could not read authorization status: ") + localizedString(ui.statusError);
  else if (ui.accountReady) target.textContent = valid
    ? ""
    : active ? localeText(`账户 ${active.label || service?.label} 需要重新授权。`, `Account ${active.label || service?.label} needs reauthorization.`)
    : accounts.length ? localeText("请选择要使用的账户卡片。", "Choose an account card to use.")
    : localeText(`尚未连接 ${service?.label || "ChatGPT"} 账户。`, `No ${service?.label || "ChatGPT"} account connected.`);
  target.hidden = !target.textContent;
  renderLlmSubscriptionAccounts(root);
  renderSubscriptionCallback(root);
}

function llmPicker(root, kind, id) {
  return $$('[data-model-picker]', root).find((picker) => picker.dataset.modelPicker === kind && picker.dataset.modelOwner === id);
}

function refreshLlmSelections(root) {
  refreshLlmRoleChoices(root);
  $$('[data-model-picker]', root).forEach(renderLlmModelOptions);
}

function invalidateLlmTest(root, role) {
  beginLocalRequest(`llm-test-${role}`);
  const result = $(`#${role}-test-result`, root);
  if (result) { result.textContent = ""; result.className = "inline-result"; }
  const button = $(`[data-test-llm="${role}"]`, root);
  if (button) button.disabled = false;
}

function invalidateLlmProvider(root, id) {
  const entry = llmModelListState("provider", id);
  entry.version += 1; entry.models = []; entry.loading = false; entry.loaded = false;
  entry.message = () => localeText("配置已变更，可重新获取模型。已选模型保持不变。", "Configuration changed. Fetch the catalogue again; selected models are retained.");
  entry.error = false;
  const card = $$('[data-llm-provider]', root).find((item) => item.dataset.llmProvider === id);
  if (card) $('[data-provider-fetch]', card).disabled = false;
  llmModelUsers("provider", id).forEach((meta) => invalidateLlmTest(root, meta.id));
  renderLlmModelOptions(llmPicker(root, "provider", id));
}

function setLlmSelectedModel(root, kind, id, model, checked, origin) {
  if (!llmModelEditingAllowed(kind, id)) return false;
  const entry = llmModelListState(kind, id);
  const users = llmModelUsers(kind, id, model);
  const selected = llmSelectedModels(kind, id);
  if (checked && selected.includes(model)) return true;
  if (!checked && users.length) { entry.message = () => llmUsageMessage(users); entry.error = true; renderLlmModelOptions(llmPicker(root, kind, id)); return false; }
  if (checked && !selected.includes(model) && selected.length >= LLM_SELECTED_MODEL_LIMIT) {
    entry.message = () => localeText("每个供应商或账户最多选择 100 个常用模型。", "Select at most 100 models for each provider or account."); entry.error = true;
    renderLlmModelOptions(llmPicker(root, kind, id)); return false;
  }
  const activeAccountId = llmUi().activeAccount?.client_id;
  editLlmWorkspace((workspace) => {
    const provider = kind === "provider" ? llmProvider(id, workspace) : null;
    if (kind === "provider" && !provider) return false;
    const current = llmSelectedModels(kind, id, workspace);
    if (checked && !current.includes(model) && current.length >= LLM_SELECTED_MODEL_LIMIT) return false;
    if (!checked && Object.values(workspace.roles).some((role) => role.model === model && (provider
      ? role.auth_mode === "api_key" && role.provider_id === id
      : role.auth_mode === "subscription" && activeAccountId === id))) return false;
    const models = checked ? [...new Set([...current, model])] : current.filter((item) => item !== model);
    if (provider) provider.models = models;
    else workspace.subscription_models[id] = models;
  }, origin);
  entry.message = ""; entry.error = false;
  refreshLlmSelections(root);
  return true;
}

function validLlmModelId(value) { return typeof value === "string" && Boolean(value.trim()) && value.length <= 256 && !/[\u0000-\u001f\u007f]/.test(value); }

function bindLlmModelPicker(root, picker) {
  const kind = picker.dataset.modelPicker;
  const id = picker.dataset.modelOwner;
  const input = $('[data-model-query]', picker);
  const list = $('[data-model-options]', picker);
  const combo = $('[data-model-combobox]', picker);
  const activate = (option) => {
    $$('[role="option"]', list).forEach((item) => item.setAttribute("aria-selected", String(item === option)));
    if (!option) { input.removeAttribute("aria-activedescendant"); return; }
    input.setAttribute("aria-activedescendant", option.id);
    const bounds = list.getBoundingClientRect();
    const row = option.getBoundingClientRect();
    if (row.top < bounds.top) list.scrollTop -= bounds.top - row.top;
    else if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom;
  };
  const add = (model) => {
    if (!validLlmModelId(model)) {
      const entry = llmModelListState(kind, id);
      entry.message = () => localeText("请输入有效模型名称（最多 256 字符，不含控制字符）。", "Enter a valid model ID, up to 256 characters with no control characters."); entry.error = true;
      renderLlmModelOptions(picker); return;
    }
    if (setLlmSelectedModel(root, kind, id, model, true, input)) {
      input.value = "";
      llmModelListState(kind, id).query = "";
      closeLlmModelPicker(picker);
      renderLlmModelOptions(picker);
    }
  };
  input.addEventListener("input", (event) => {
    const entry = llmModelListState(kind, id); entry.query = event.target.value; entry.limit = 80;
    activate(null); list.scrollTop = 0;
    renderLlmModelOptions(picker); showLlmModelPicker(picker);
  });
  input.addEventListener("click", () => showLlmModelPicker(picker));
  input.addEventListener("keydown", (event) => {
    if (event.isComposing || event.keyCode === 229 || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Escape") { event.preventDefault(); closeLlmModelPicker(picker); return; }
    if (event.key === "Tab") { closeLlmModelPicker(picker); return; }
    if (event.key === "Enter") {
      event.preventDefault();
      const active = !list.hidden && $('[role="option"][aria-selected="true"]', list);
      if (active) active.click();
      else add(input.value.trim());
      return;
    }
    if (!["ArrowDown", "ArrowUp"].includes(event.key)) return;
    event.preventDefault(); showLlmModelPicker(picker);
    const options = $$('[role="option"]', list);
    if (!options.length) return;
    const index = options.findIndex((option) => option.getAttribute("aria-selected") === "true");
    const next = index < 0 ? (event.key === "ArrowUp" ? options.length - 1 : 0)
      : Math.max(0, Math.min(options.length - 1, index + (event.key === "ArrowDown" ? 1 : -1)));
    activate(options[next]);
  });
  $('[data-model-toggle]', picker).addEventListener("click", (event) => {
    event.preventDefault();
    input.focus({ preventScroll: true });
    if (list.hidden) showLlmModelPicker(picker);
    else closeLlmModelPicker(picker);
  });
  combo.addEventListener("focusout", (event) => {
    if (!combo.contains(event.relatedTarget)) closeLlmModelPicker(picker);
  });
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    const option = event.target.closest('[data-model-option], [data-model-more]');
    if (!option || !llmModelEditingAllowed(kind, id)) return;
    input.focus({ preventScroll: true });
    if (option.hasAttribute("data-model-more")) {
      const previous = llmModelListState(kind, id).limit;
      llmModelListState(kind, id).limit += 80;
      renderLlmModelOptions(picker);
      activate($$('[data-model-option]:not([data-model-create])', list)[previous]);
    } else add(option.dataset.modelId);
  });
  $('[data-model-selected]', picker).addEventListener("click", (event) => {
    const button = event.target.closest('[data-model-remove]');
    if (!button) return;
    setLlmSelectedModel(root, kind, id, button.dataset.modelId, false, button);
    if (event.detail === 0) input.focus({ preventScroll: true });
  });
  $('[data-provider-fetch], #subscription-fetch-models', picker).addEventListener("click", () => {
    closeLlmModelPicker(picker);
    if (kind === "provider") void fetchLlmProviderModels(root, id);
    else void fetchLlmSubscriptionModels(root);
  });
  renderLlmModelOptions(picker);
}

function llmProviderFingerprint(provider) {
  return JSON.stringify([provider?.base_url, state.draft.env[llmProviderKey(provider?.id)], secretConfigured(llmProviderKey(provider?.id))]);
}

async function fetchLlmProviderModels(root, id) {
  const ui = llmUi(); const token = ui.token;
  const provider = llmProvider(id); if (!provider) return;
  const entry = llmModelListState("provider", id);
  if (entry.loading) return;
  const card = $$('[data-llm-provider]', root).find((item) => item.dataset.llmProvider === id);
  const button = $('[data-provider-fetch]', card);
  const version = ++entry.version;
  const fingerprint = llmProviderFingerprint(provider);
  const ownsRequest = () => state.page === "api" && state.pageData.llmUi === ui && ui.token === token && ui.providers.get(id) === entry && entry.version === version && Boolean(llmProvider(id));
  const isCurrent = () => ownsRequest() && llmProviderFingerprint(llmProvider(id)) === fingerprint;
  entry.loading = true; entry.error = false; button.disabled = true; renderLlmModelOptions(llmPicker(root, "provider", id));
  try {
    const url = new URL(provider.base_url);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash || provider.base_url.length > 2048) throw new Error(localeText("请填写有效的 HTTP(S) Base URL，不含账户、查询参数或片段。", "Enter an HTTP(S) base URL without credentials, query parameters or a fragment."));
    const data = await api("/api/llm/providers/models", { method: "POST", body: { provider_id: id, base_url: provider.base_url, api_key: state.draft.env[llmProviderKey(id)] || undefined } });
    if (!isCurrent()) return;
    const seen = new Set();
    entry.models = (Array.isArray(data.models) ? data.models : []).slice(0, 5000).filter((item) => validLlmModelId(item?.id) && !seen.has(item.id) && seen.add(item.id)).map((item) => ({ id: item.id, display_name: String(item.display_name || item.id) }));
    entry.loaded = true; entry.limit = 80;
    entry.message = () => localeText(`已读取 ${entry.models.length} 个模型，可在下拉框中选择添加。`, `Loaded ${entry.models.length} models. Choose models from the dropdown to add them.`)
      + (data.truncated ? localeText(" 目录较大，仅显示前 5000 个；其他模型可手动添加。", " The catalogue is limited to 5,000 entries; add other models manually.") : "");
  } catch (error) {
    if (!isCurrent()) return;
    entry.error = true; entry.message = () => localeText("获取模型失败，已选模型保持不变：", "Could not fetch models; selected models are retained: ") + localizedError(error);
  } finally {
    if (ownsRequest()) { entry.loading = false; button.disabled = false; renderLlmModelOptions(llmPicker(root, "provider", id)); }
  }
}

function bindLlmProvider(root, card) {
  const id = card.dataset.llmProvider;
  card.addEventListener("toggle", () => { if (llmProvider(id)) llmModelListState("provider", id).open = card.open; });
  $('[data-provider-name]', card).addEventListener("input", (event) => {
    const { value } = event.target;
    editLlmWorkspace((workspace) => {
      const provider = llmProvider(id, workspace);
      if (!provider) return false;
      provider.name = value;
    }, event.target);
    $('[data-provider-title]', card).textContent = llmProviderTitle(value);
    refreshLlmRoleChoices(root);
  });
  $('[data-provider-url]', card).addEventListener("input", (event) => {
    const { value } = event.target;
    editLlmWorkspace((workspace) => {
      const provider = llmProvider(id, workspace);
      if (!provider) return false;
      provider.base_url = value;
    }, event.target);
    invalidateLlmProvider(root, id);
  });
  $('[data-provider-key]', card).addEventListener("input", () => invalidateLlmProvider(root, id));
  $('[data-provider-delete]', card).addEventListener("click", (event) => {
    const users = llmModelUsers("provider", id);
    if (users.length) {
      const entry = llmModelListState("provider", id); entry.error = true; entry.message = () => llmUsageMessage(users);
      renderLlmModelOptions(llmPicker(root, "provider", id)); return;
    }
    editLlmWorkspace((workspace) => {
      if (!llmProvider(id, workspace) || Object.values(workspace.roles).some(
        (role) => role.auth_mode === "api_key" && role.provider_id === id,
      )) return false;
      workspace.api_providers = workspace.api_providers.filter((item) => item.id !== id);
    }, event.target);
    delete state.draft.env[llmProviderKey(id)];
    closeLlmModelPicker($('[data-model-picker]', card));
    llmUi().providers.delete(id); releasePrettySelectObservers(card); card.remove();
    $('#llm-providers-empty', root).hidden = Boolean(llmWorkspace().api_providers.length);
    refreshLlmSelections(root);
  });
  bindLlmModelPicker(root, $('[data-model-picker]', card));
}

function refreshLlmAfterSave(root) {
  $$('[data-llm-provider]', root).forEach((card) => {
    const provider = llmProvider(card.dataset.llmProvider); if (!provider) return;
    $('[data-provider-name]', card).value = provider.name;
    $('[data-provider-url]', card).value = provider.base_url;
    $('[data-provider-title]', card).textContent = llmProviderTitle(provider.name);
    const key = llmProviderKey(provider.id);
    $('[data-provider-key]', card).value = String(state.draft.env[key] || "");
    $('[data-provider-key]', card).placeholder = secretConfigured(key) ? localeText("已配置；留空则保持不变", "Configured; leave blank to keep it") : localeText("请输入 API Key", "Enter API key");
  });
  refreshLlmSelections(root);
}

function refreshLlmSubscriptionPicker(root) {
  const host = $('#subscription-model-picker', root);
  if (!host) return;
  const active = llmUi().activeAccount;
  const id = active?.client_id || "";
  if (host.firstElementChild?.dataset.modelOwner !== id) {
    if (host.firstElementChild) closeLlmModelPicker(host.firstElementChild);
    host.innerHTML = llmModelPicker("subscription", id);
    bindLlmModelPicker(root, host.firstElementChild);
  } else renderLlmModelOptions(host.firstElementChild);
}

async function refreshChatGPTSubscriptionControls(root, accountId = "") {
  const ui = llmUi(); const token = ui.token;
  const version = beginLocalRequest("subscription-controls");
  const isCurrent = () => state.page === "api" && state.pageData.llmUi === ui && ui.token === token && isCurrentLocalRequest("subscription-controls", version);
  const refresh = accountId ? { id: accountId, loading: true, error: "" } : null;
  if (refresh) { ui.accountRefresh = refresh; renderLlmSubscriptionControls(root); }
  try {
    const status = await api("/api/subscriptions/status");
    if (!isCurrent()) return;
    const previous = ui.activeAccount?.client_id;
    ui.accounts = Array.isArray(status.accounts) ? status.accounts : [];
    ui.activeAccount = status.active || null; ui.accountReady = true; ui.storageError = Boolean(status.storage_error); ui.statusError = "";
    const providers = Object.entries(status.providers || {}).filter(([, value]) => value?.implemented === true)
      .map(([id, value]) => ({ id, label: id === "openai_siwc" ? "ChatGPT" : String(value.label || id) }));
    ui.subscriptionProviders = providers.length ? providers : [{ id: "openai_siwc", label: "ChatGPT" }];
    if (!ui.subscriptionProviders.some((provider) => provider.id === ui.subscriptionProvider)) ui.subscriptionProvider = ui.subscriptionProviders[0].id;
    const providerSelect = $('#subscription-provider-select', root);
    providerSelect.replaceChildren(...ui.subscriptionProviders.map((provider) => new Option(provider.label, provider.id, false, provider.id === ui.subscriptionProvider)));
    refreshPrettySelect(providerSelect);
    const active = ui.activeAccount;
    const valid = Boolean(active?.connected && active?.authorized && !status.storage_error);
    if (valid && ui.legacyModels.length && !Object.keys(llmWorkspace().subscription_models || {}).length) {
      const models = [...new Set(ui.legacyModels)].filter(validLlmModelId).slice(0, 100);
      editLlmWorkspace((workspace) => {
        if (Object.keys(workspace.subscription_models).length) return false;
        workspace.subscription_models[active.client_id] = models;
      }, $('#llm-subscription-auth', root));
      ui.legacyModels = [];
    }
    if (previous !== active?.client_id) LLM_ROLES.filter((meta) => llmRole(meta.id).auth_mode === "subscription").forEach((meta) => invalidateLlmTest(root, meta.id));
    renderLlmSubscriptionControls(root); refreshLlmSelections(root);
  } catch (error) {
    if (!isCurrent()) return;
    ui.statusError = localizedError(error);
    if (refresh) refresh.error = ui.statusError;
    ui.accountReady = false;
    renderLlmSubscriptionControls(root);
  } finally {
    if (refresh) {
      refresh.loading = false;
      if (isCurrent()) renderLlmSubscriptionControls(root);
    }
  }
}

async function fetchLlmSubscriptionModels(root) {
  const ui = llmUi(); const token = ui.token;
  const active = ui.activeAccount;
  if (!active?.client_id || !active.connected || !active.authorized || ui.accountChanging) return;
  const id = active.client_id; const entry = llmModelListState("subscription", id);
  if (entry.loading) return;
  const version = ++entry.version; const button = $('#subscription-fetch-models', root);
  const ownsRequest = () => state.page === "api" && state.pageData.llmUi === ui && ui.token === token && ui.subscriptions.get(id) === entry && entry.version === version;
  const isCurrent = () => ownsRequest() && ui.activeAccount?.client_id === id && !ui.accountChanging;
  entry.loading = true; entry.error = false; button.disabled = true; renderLlmModelOptions(llmPicker(root, "subscription", id));
  try {
    const data = await api(`/api/subscriptions/models?client_id=${encodeURIComponent(id)}`);
    if (!isCurrent()) return;
    if (data.client_id !== id) throw new Error(localeText("账户已变化，请重新获取模型。", "The account changed. Fetch its models again."));
    const seen = new Set();
    entry.models = (Array.isArray(data.models) ? data.models : []).slice(0, 5000).filter((item) => validLlmModelId(item?.slug) && !seen.has(item.slug) && seen.add(item.slug)).map((item) => ({ id: item.slug, display_name: String(item.display_name || item.slug) }));
    entry.loaded = true; entry.limit = 80;
    entry.message = () => localeText(`已读取 ${entry.models.length} 个模型，可在下拉框中选择添加。`, `Loaded ${entry.models.length} models. Choose models from the dropdown to add them.`);
  } catch (error) {
    if (!isCurrent()) return;
    entry.error = true; entry.message = () => localeText("获取模型失败，原有选择已保留：", "Could not fetch models; your selections are retained: ") + localizedError(error);
  } finally {
    if (ownsRequest()) {
      entry.loading = false;
      if (isCurrent()) { button.disabled = false; renderLlmModelOptions(llmPicker(root, "subscription", id)); }
    }
  }
}

function bindLlmWorkspace(root) {
  LLM_ROLES.forEach((meta) => {
    syncLlmParameterFields(root, meta);
    $('[data-llm-role-source="' + meta.id + '"]', root).addEventListener("change", (event) => {
      const current = llmRole(meta.id); const source = event.target.value;
      const memory = llmUi().roleMemory[meta.id] ||= {};
      memory[llmRoleSource(current)] = current.model;
      const subscription = source === "subscription";
      const providerId = source.startsWith("api:") ? source.slice(4) : "";
      const accountId = llmUi().activeAccount?.client_id;
      const previousModel = memory[source];
      editLlmWorkspace((workspace) => {
        if (providerId && !llmProvider(providerId, workspace)) return false;
        const models = llmSelectedModels(subscription ? "subscription" : "provider", subscription ? accountId : providerId, workspace);
        const model = models.includes(previousModel) ? previousModel : "";
        workspace.roles[meta.id] = { auth_mode: subscription ? "subscription" : "api_key", provider_id: providerId, model };
      }, event.target);
      invalidateLlmTest(root, meta.id); refreshLlmSelections(root);
    });
    $('[data-llm-role-model="' + meta.id + '"]', root).addEventListener("change", (event) => {
      const source = llmRoleSource(llmRole(meta.id));
      const accountId = llmUi().activeAccount?.client_id;
      const { value } = event.target;
      editLlmWorkspace((workspace) => {
        const role = llmRole(meta.id, workspace);
        const subscription = role.auth_mode === "subscription";
        const models = llmSelectedModels(subscription ? "subscription" : "provider", subscription ? accountId : role.provider_id, workspace);
        if (llmRoleSource(role) !== source || (value && !models.includes(value))) return false;
        workspace.roles[meta.id] = { ...role, model: value };
      }, event.target);
      invalidateLlmTest(root, meta.id); refreshLlmSelections(root);
    });
    ["PARAMETER_MODE", "REASONING_EFFORT", "TEMPERATURE"].forEach((key) => {
      const input = $(`[data-field="${meta.prefix}__${key}"]`, root);
      input?.addEventListener(input.type === "range" ? "input" : "change", () => { syncLlmParameterFields(root, meta); invalidateLlmTest(root, meta.id); });
    });
    $('[data-test-llm="' + meta.id + '"]', root).addEventListener("click", (event) => { void testLlm(meta.id, `${meta.id}-test-result`, event.currentTarget); });
  });
  $$('[data-llm-provider]', root).forEach((card) => bindLlmProvider(root, card));
  $('#llm-provider-add', root).addEventListener("click", (event) => {
    if ((llmWorkspace().api_providers || []).length >= 32) return toast(localeText("最多添加 32 个 API 供应商。", "Add at most 32 API providers."), "error");
    const preset = LLM_API_PRESETS.find((item) => item.id === $('#llm-api-provider', root).value) || LLM_API_PRESETS[2];
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const id = `api_${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
    const provider = { id, name: preset.id === "custom" ? localeText("自定义供应商", "Custom provider") : preset.label, base_url: preset.baseUrl, models: [] };
    editLlmWorkspace((workspace) => {
      if (workspace.api_providers.length >= 32 || llmProvider(id, workspace)) return false;
      workspace.api_providers.push(provider);
    }, event.target);
    const host = $('#llm-providers', root); host.insertAdjacentHTML("beforeend", llmProviderCard(provider));
    const card = host.lastElementChild; bindCommon(card); bindLlmProvider(root, card); applyLocale(card);
    $('#llm-providers-empty', root).hidden = true;
    refreshLlmRoleChoices(root);
    $("summary", card).focus({ preventScroll: true }); card.scrollIntoView({ block: "nearest" });
  });
}

async function renderApiWorkspace(token) {
  const root = $("#page-root"); const ui = llmUi();
  ui.token = token;
  for (const entry of [...ui.providers.values(), ...ui.subscriptions.values()]) { entry.version += 1; entry.loading = false; }
  root.innerHTML = `${pageHeader()}${llmWorkspaceSection()}<div class="api-service-panel" id="api-panel-providers" data-api-panel="providers">${llmProvidersSection()}</div><div class="api-service-panel" id="api-panel-subscription" data-api-panel="subscription">${llmSubscriptionDetails()}</div><div class="api-service-panel" id="api-panel-services" data-api-panel="services"><div id="api-third-party">${thirdPartySection()}${zoteroApiSection()}${mineruSection()}</div></div>`;
  bindCommon(root);
  if (!can("manage_env")) {
    root.insertAdjacentHTML("afterbegin", '<p class="info-box permission-notice">环境凭据与 LLM 工作区仅管理员和高级用户可修改。</p>');
    $('#subscription-connection-state', root).textContent = localeText("订阅身份仅管理员和高级用户可查看和管理。", "Only administrators and advanced users can view and manage subscription identities.");
    $('#subscription-chatgpt-help', root).hidden = true;
    applyPermissions(root);
    return;
  }
  bindLlmWorkspace(root);
  runLocalRefresh(refreshChatGPTSubscriptionControls(root));
  renderSubscriptionCallback(root);
  const isSubscriptionPage = () => state.page === "api" && state.pageData.llmUi === ui;
  const trustedAuthorizationUrl = (value) => {
    const url = String(value || "");
    return url.startsWith("https://auth.openai.com/api/accounts/authorize?") ? url : "";
  };
  async function beginLocalChatGPTSignIn(newAccount) {
    const authorization = subscriptionAuthorizationState();
    if (authorization.starting || authorization.completing) return;
    // Open during the click event so browser popup blockers can permit it.
    // Keep this panel available for NAS users whose loopback redirect cannot open.
    const popup = window.open("about:blank", "_blank");
    if (popup) popup.opener = null;
    Object.assign(authorization, { visible: true, starting: true, completing: false, url: "", retryUrl: "", callbackMode: "", error: "" });
    $('#subscription-callback-url', root).value = "";
    renderLlmSubscriptionControls(root);
    try {
      const result = await api("/api/subscriptions/authorize/start", { method: "POST", body: { new_account: newAccount === true, language: state.language } });
      const url = trustedAuthorizationUrl(result.authorization_url);
      if (!url) throw new Error("授权入口来源不正确，已停止跳转。");
      authorization.url = url;
      authorization.callbackMode = result.callback_mode;
      if (popup && !popup.closed) popup.location.replace(url);
      else toast(localeText("浏览器未打开新页面，请点击面板中的 OpenAI 授权链接。", "The browser did not open a new page. Use the OpenAI authorization link in this panel."));
    } catch (error) {
      if (popup && !popup.closed) popup.close();
      authorization.error = localizedError(error);
    } finally {
      authorization.starting = false;
      if (isSubscriptionPage()) renderLlmSubscriptionControls(root);
    }
  }
  $('#subscription-authorization-link', root).addEventListener("click", () => {
    const authorization = subscriptionAuthorizationState();
    if (!authorization.retryUrl) return;
    Object.assign(authorization, { url: authorization.retryUrl, retryUrl: "", error: "" });
    renderSubscriptionCallback(root);
  });
  $('#subscription-callback-form', root).addEventListener("submit", async (event) => {
    event.preventDefault();
    const authorization = subscriptionAuthorizationState();
    if (authorization.starting || authorization.completing || !authorization.url) return;
    const callbackInput = $('#subscription-callback-url', root);
    const callbackUrl = callbackInput.value.trim(); callbackInput.value = "";
    authorization.completing = true; authorization.error = "";
    renderLlmSubscriptionControls(root);
    try {
      await api("/api/subscriptions/authorize/complete", { method: "POST", body: { callback_url: callbackUrl } });
      Object.assign(authorization, { visible: false, completing: false, url: "", retryUrl: "", error: "" });
      if (isSubscriptionPage()) {
        renderSubscriptionCallback(root);
        await refreshChatGPTSubscriptionControls(root);
        toast(localeText("ChatGPT 授权已完成，可以获取模型并保存设置。", "ChatGPT is connected. Fetch models and save your settings."));
      }
    } catch (error) {
      authorization.error = error.payload?.detail || localizedError(error);
      if (error.payload?.attempt_finished) {
        authorization.url = "";
        authorization.retryUrl = trustedAuthorizationUrl(error.payload.retry_authorization_url);
        if (!authorization.retryUrl) {
          authorization.error += " " + localeText("请重新发起授权。", "Start authorization again.");
        }
      }
    } finally {
      authorization.completing = false;
      if (isSubscriptionPage()) {
        renderLlmSubscriptionControls(root);
        const input = $('#subscription-callback-url', root);
        input.value = "";
        if (authorization.retryUrl) $('#subscription-authorization-link', root).focus({ preventScroll: true });
        else if (authorization.error && !input.disabled) input.focus({ preventScroll: true });
      }
    }
  });
  $('#subscription-authorize', root).addEventListener("click", (event) => {
    const button = event.currentTarget; const newAccount = button.dataset.newAccount === "true"; button.disabled = true;
    runLocalRefresh(beginLocalChatGPTSignIn(newAccount).finally(() => { if (root.isConnected && state.pageData.llmUi === ui) renderLlmSubscriptionControls(root); }));
  });
  $('#subscription-provider-select', root).addEventListener("change", (event) => {
    ui.subscriptionProvider = event.target.value;
    renderLlmSubscriptionControls(root);
  });
  $('#subscription-accounts', root).addEventListener("click", async (event) => {
    const button = event.target.closest('[data-subscription-select], [data-subscription-disconnect], [data-subscription-reauthorize], [data-subscription-refresh]');
    if (!button || button.disabled || ui.accountChanging) return;
    const card = button.closest('[data-subscription-account]');
    const id = card.dataset.subscriptionAccount;
    const account = ui.accounts.find((item) => item.client_id === id && llmSubscriptionProvider(item) === ui.subscriptionProvider);
    if (!account) return;
    if (button.hasAttribute('data-subscription-refresh')) {
      runLocalRefresh(refreshChatGPTSubscriptionControls(root, id));
      return;
    }
    if (button.hasAttribute('data-subscription-reauthorize')) {
      if (id !== ui.activeAccount?.client_id || ui.subscriptionProvider !== "openai_siwc") return;
      button.disabled = true;
      runLocalRefresh(beginLocalChatGPTSignIn(false).finally(() => { if (root.isConnected && state.pageData.llmUi === ui) renderLlmSubscriptionControls(root); }));
      return;
    }
    const disconnect = button.hasAttribute('data-subscription-disconnect');
    if (disconnect && !window.confirm(localeText(`断开账户 ${account.label || "ChatGPT"} 的订阅授权？`, `Disconnect the subscription authorization for ${account.label || "ChatGPT"}?`))) return;
    ui.accountChanging = true;
    beginLocalRequest("subscription-controls");
    for (const entry of ui.subscriptions.values()) { entry.version += 1; entry.loading = false; }
    renderLlmSubscriptionControls(root); refreshLlmRoleChoices(root);
    try {
      const result = await api(`/api/subscriptions/${disconnect ? "disconnect" : "select"}`, { method: "POST", body: { client_id: id } });
      if (disconnect && !result.remote_revoked) toast("本地令牌已清除，但远端撤销未确认，请同时在 ChatGPT 设置中断开授权。", "error");
    } catch (error) { toast(localizedError(error), "error"); }
    finally {
      ui.accountChanging = false;
      if (state.page === "api" && state.pageData.llmUi === ui && ui.token === token) await refreshChatGPTSubscriptionControls(root);
    }
  });
  $("[data-test-mineru]", root)?.addEventListener("click", () => testConnection("mineru", { api_key: state.draft.env.MINERU_API_KEY }, "mineru-test-result"));
  const thirdPartyKeys = { openalex: "OPENALEX_API_KEY", semantic_scholar: "SEMANTIC_SCHOLAR_API_KEY" };
  $$("[data-test-third]", root).forEach((button) => button.addEventListener("click", () => testConnection(button.dataset.testThird, { api_key: state.draft.env[thirdPartyKeys[button.dataset.testThird]] }, `${button.dataset.testThird}-test-result`)));
  $("[data-test-zotero]", root)?.addEventListener("click", () => testConnection("zotero", { api_key: state.draft.env.ZOTERO_API_KEY }, "zotero-test-result"));
  const bindThirdPartyToggle = (selector, key) => $(selector, root)?.addEventListener("change", (event) => {
    state.draft.env[key] = event.target.checked ? "true" : "false";
    markConfigurationDirty(event.target);
  });
  bindThirdPartyToggle("#openalex-enabled", "ENABLE_OPENALEX");
  bindThirdPartyToggle("#semantic-enabled", "ENABLE_SEMANTIC_SCHOLAR_TLDR");
}

function llmTestPayload(role) {
  const meta = LLM_ROLES.find((item) => item.id === role);
  const selected = llmRole(role);
  const shared = { model: selected.model, auth_mode: selected.auth_mode, parameter_mode: envValue(`${meta.prefix}__PARAMETER_MODE`, "auto"), reasoning_effort: envValue(`${meta.prefix}__REASONING_EFFORT`, "medium"), temperature: Number(envValue(`${meta.prefix}__TEMPERATURE`, 0.3)) };
  if (selected.auth_mode === "subscription") return { ...shared, subscription_provider: "openai_siwc", subscription_account_id: llmUi().activeAccount?.client_id };
  const provider = llmProvider(selected.provider_id);
  return { ...shared, provider_id: provider?.id, base_url: provider?.base_url, api_key: provider ? state.draft.env[llmProviderKey(provider.id)] : undefined };
}

async function testLlm(role, resultId = `${role}-test-result`, button = null) {
  if (button?.disabled) return;
  const ui = llmUi(); const token = ui.token;
  const version = beginLocalRequest(`llm-test-${role}`); const payload = llmTestPayload(role);
  const signature = JSON.stringify(payload);
  const result = $('#' + resultId);
  const isCurrent = () => state.page === "api" && state.pageData.llmUi === ui && ui.token === token && isCurrentLocalRequest(`llm-test-${role}`, version) && JSON.stringify(llmTestPayload(role)) === signature;
  if (button) button.disabled = true;
  if (result) { result.textContent = localeText("正在测试…", "Testing…"); result.className = "inline-result"; }
  try {
    if (!llmModelSelection(role).valid) throw new Error(localeText("请先为该角色选择一个常用模型。", "Select a model for this role first."));
    if (payload.auth_mode === "subscription" && (!ui.activeAccount?.connected || !ui.activeAccount?.authorized)) throw new Error(localeText("请先连接并授权 ChatGPT 账户。", "Connect and authorize a ChatGPT account first."));
    const response = await api(`/api/connections/${role}_llm`, { method: "POST", body: payload });
    if (result && isCurrent()) { result.textContent = localizedConnectionMessage(response.message || (response.ok ? localeText("连接正常", "Connection successful") : localeText("连接失败", "Connection failed"))); result.className = `inline-result ${response.ok ? "success" : "error"}`; }
  } catch (error) {
    if (result && isCurrent()) { result.textContent = localizedConnectionMessage(error.message); result.className = "inline-result error"; }
  } finally {
    if (button?.isConnected && isCurrentLocalRequest(`llm-test-${role}`, version)) button.disabled = false;
  }
}

function localizedConnectionMessage(value) {
  const message = String(value || "");
  if (state.language === "en") return localizedString(message);
  const translations = {
    "ChatGPT subscription inference check completed successfully.": "ChatGPT 订阅推理测试通过。",
    "ChatGPT subscription inference did not return the expected JSON object.": "ChatGPT 订阅推理测试未返回预期的 JSON 对象。",
    "API Key, Base URL, and Model Name are all required.": "请填写 API Key、Base URL 和模型名称。",
    "ChatGPT consent is unavailable or expired. Authorize locally first.": "ChatGPT 授权不可用或已过期，请先重新授权。",
    "ChatGPT authorization expired; sign in again.": "ChatGPT 授权已过期，请重新登录授权。",
    "ChatGPT subscription usage service is temporarily unavailable.": "ChatGPT 订阅用量服务暂时不可用，请稍后重试。",
    "ChatGPT inference temporarily unavailable.": "ChatGPT 推理服务暂时不可用，请稍后重试。",
    "ChatGPT subscription app quota reached. View ChatGPT Settings > Usage.": "ChatGPT 订阅应用额度已用尽，请查看 ChatGPT 设置中的用量。",
    "ChatGPT subscription usage limit reached; see Settings > Usage.": "ChatGPT 订阅额度已用尽，请查看设置中的用量。",
    "ChatGPT plan app limit reached for this worker run. Check ChatGPT Settings > Usage.": "本次运行已达到 ChatGPT 订阅应用额度限制，请查看 ChatGPT 设置中的用量。",
    "SIWC stream ended before response.completed.": "ChatGPT 订阅响应在完成前中断，请重试。",
    "SIWC inference was incomplete.": "ChatGPT 订阅推理未完整完成，请重试。",
    "SIWC completed without output text.": "ChatGPT 订阅推理未返回文本。",
    "ChatGPT subscription inference failed; check provider status.": "ChatGPT 订阅推理失败，请检查服务状态。",
  };
  if (translations[message]) return translations[message];
  const success = message.match(/^Inference check completed successfully\. Model: (.+)$/);
  if (success) return `推理测试通过。模型：${success[1]}`;
  if (message.startsWith("Connection failed: ")) return `连接失败：${localizedConnectionMessage(message.slice(19))}`;
  return localizedString(message);
}

async function testConnection(kind, payload, resultId) {
  const result = $("#" + resultId);
  if (result) { result.textContent = localeText("正在测试…", "Testing…"); result.className = "inline-result"; }
  try {
    const response = await api(`/api/connections/${encodeURIComponent(kind)}`, { method: "POST", body: payload });
    if (result) {
      result.textContent = localizedConnectionMessage(response.message || (response.ok
        ? localeText("连接正常", "Connection successful")
        : localeText("连接失败", "Connection failed")));
      result.className = `inline-result ${response.ok ? "success" : "error"}`;
    }
  } catch (error) { if (result) { result.textContent = localizedConnectionMessage(error.message); result.className = "inline-result error"; } else toast(localizedConnectionMessage(error.message), "error"); }
}

const CHANNEL_ICONS = Object.freeze({
  email: '<rect x="3" y="5" width="18" height="14" rx="2"></rect><path d="m3 7 9 6 9-6"></path>',
  wechat_work: '<path d="M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8v.5Z"></path>',
  dingtalk: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"></path><path d="M13.73 21a2 2 0 0 1-3.46 0"></path>',
  telegram: '<path d="m22 2-7 20-4-9-9-4Z"></path><path d="M22 2 11 13"></path>',
  slack: '<path d="M4 9h16M4 15h16M10 3 8 21M16 3l-2 18"></path>',
  generic: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>',
});

function notificationChannelIcon(channelId) {
  return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${CHANNEL_ICONS[channelId] || CHANNEL_ICONS.generic}</svg>`;
}

function renderNotifications() {
  const testAction = (channel) => `<div class="action-row notification-test-action"><button type="button" class="secondary-button" data-test-notification="${escapeAttribute(channel)}">发送测试通知</button><span id="notification-test-${escapeAttribute(channel)}" class="inline-result"></span></div>`;
  const channel = (key, label, channelId, fields) => {
    const localizedLabel = state.language === "en" ? localizedString(label) : label;
    const enabledLabel = localeText(`启用${label}`, `Enable ${localizedLabel}`);
    const enabled = booleanValue(configValue(key, false), false);
    const cardId = `${state.page}:channel:${key}`;
    const toggle = field({ label: enabledLabel, key, type: "checkbox", fallback: false, compact: true });
    return `<div class="channel-card" data-card-id="${escapeAttribute(cardId)}">
      <div class="channel-switch">${toggle}</div>
      <details ${enabled ? "open" : ""}>
        <summary>
          <span class="channel-title"><span class="channel-icon">${notificationChannelIcon(channelId)}</span><span class="channel-name">${escapeHtml(localizedLabel)}</span></span>
          <span class="save-hint" data-save-hint ${state.dirtyCardIds.has(cardId) ? "" : "hidden"}>有未保存修改</span>
        </summary>
        <div class="channel-body">${fields}${testAction(channelId)}</div>
      </details>
    </div>`;
  };
  const emailFields = `<div class="form-grid three">${field({ label: "SMTP 主机", key: "SMTP_HOST", scope: "env" })}${field({ label: "端口", key: "SMTP_PORT", scope: "env", type: "number", min: 1, max: 65535, fallback: 587 })}${field({ label: "使用 TLS", key: "SMTP_USE_TLS", scope: "env", type: "checkbox", fallback: true })}${field({ label: "用户名", key: "SMTP_USER", scope: "env" })}${field({ label: "密码", key: "SMTP_PASSWORD", scope: "env", type: "secret" })}${field({ label: "发件人", key: "SMTP_FROM", scope: "env" })}${field({ label: "收件人（逗号分隔）", key: "SMTP_TO", scope: "env" })}</div>`;
  const mainBody = `<div class="form-grid two">${field({ label: "通知中展示论文数量", key: "notification_top_n", type: "number", min: 1, max: 50, fallback: 5 })}</div><div class="form-grid three">${field({ label: "任务成功通知", key: "notify_on_success", type: "checkbox", fallback: true })}${field({ label: "任务失败通知", key: "notify_on_failure", type: "checkbox", fallback: true })}${field({ label: "附加报告文件", key: "notify_attach_reports", type: "checkbox", fallback: false })}</div>`;
  const channels = section("通知渠道", `${channel("notify_email_enabled", "邮件", "email", emailFields)}${channel("notify_wechat_enabled", "企业微信", "wechat_work", field({ label: "Webhook URL", key: "WECHAT_WEBHOOK_URL", scope: "env", type: "secret" }))}${channel("notify_dingtalk_enabled", "钉钉", "dingtalk", `${field({ label: "Webhook URL", key: "DINGTALK_WEBHOOK_URL", scope: "env", type: "secret" })}${field({ label: "签名密钥（可选）", key: "DINGTALK_SECRET", scope: "env", type: "secret" })}`)}${channel("notify_telegram_enabled", "Telegram", "telegram", `<div class="form-grid two">${field({ label: "Bot Token", key: "TELEGRAM_BOT_TOKEN", scope: "env", type: "secret" })}${field({ label: "Chat ID", key: "TELEGRAM_CHAT_ID", scope: "env" })}</div>`)}${channel("notify_slack_enabled", "Slack", "slack", field({ label: "Webhook URL", key: "SLACK_WEBHOOK_URL", scope: "env", type: "secret" }))}${channel("notify_generic_webhook_enabled", "通用 Webhook", "generic", field({ label: "Webhook URL", key: "GENERIC_WEBHOOK_URL", scope: "env", type: "secret" }))}`, { icon: "📣" });
  const settings = section("通知设置", `<div id="notification-settings" class="advanced-settings-stack" hidden>${mainBody}</div>`, {
    toggle: field({ label: "启用通知", key: "notifications_enabled", type: "checkbox", fallback: false, compact: true, controls: "notification-settings notification-channels" }),
  });
  return `${settings}<div id="notification-channels" hidden>${channels}</div>`;
}

function notificationTestPayload(channel) {
  const fields = {
    email: ["SMTP_HOST", "SMTP_PORT", "SMTP_USE_TLS", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO"],
    wechat_work: ["WECHAT_WEBHOOK_URL"],
    dingtalk: ["DINGTALK_WEBHOOK_URL", "DINGTALK_SECRET"],
    telegram: ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"],
    slack: ["SLACK_WEBHOOK_URL"],
    generic: ["GENERIC_WEBHOOK_URL"],
  };
  return Object.fromEntries((fields[channel] || []).map((key) => [key, envValue(key)]));
}

async function sendNotificationTest(button) {
  const channel = button.dataset.testNotification;
  const result = $(`#notification-test-${channel}`);
  const originalLabel = button.textContent;
  button.disabled = true;
  if (result) { result.textContent = localeText("正在发送…", "Sending…"); result.className = "inline-result"; }
  try {
    const response = await api(`/api/notifications/${encodeURIComponent(channel)}/test`, {
      method: "POST",
      body: notificationTestPayload(channel),
    });
    if (result) { result.textContent = response.ok ? localeText("测试通知已发送。", "Test notification sent.") : localizedString(response.message || ""); result.className = `inline-result ${response.ok ? "success" : "error"}`; }
  } catch (error) {
    if (result) { result.textContent = localizedError(error); result.className = "inline-result error"; }
    else toast(localizedError(error), "error");
  } finally {
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

async function renderNotificationsPage(_token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}${renderNotifications()}`;
  bindCommon(root);
  $$(".channel-card", root).forEach((card) => {
    const toggle = $(".channel-switch input", card);
    const details = $("details", card);
    const summary = $("summary", details);
    const syncDisclosure = () => {
      summary.setAttribute("aria-disabled", String(!toggle.checked));
      summary.tabIndex = toggle.checked ? 0 : -1;
      if (!toggle.checked) details.open = false;
    };
    summary.addEventListener("click", (event) => {
      if (!toggle.checked) event.preventDefault();
    });
    toggle.addEventListener("change", syncDisclosure);
    syncDisclosure();
  });
  $$('[data-test-notification]', root).forEach((button) => button.addEventListener("click", () => void sendNotificationTest(button)));
}

function normalizeProxyNoProxyEntries(value) {
  const supplied = Array.isArray(value) ? value : [value];
  const seen = new Set();
  return supplied
    .flatMap((item) => String(item ?? "").split(/[\r\n,]+/))
    .map((item) => item.trim())
    .filter((item) => {
      if (!item) return false;
      const identity = item.toLowerCase();
      if (seen.has(identity)) return false;
      seen.add(identity);
      return true;
    });
}

function proxyNoProxyEntries() {
  const savedEntries = configValue("proxy_no_proxy_entries", null);
  if (Array.isArray(savedEntries)) return normalizeProxyNoProxyEntries(savedEntries);
  const stored = configValue("proxy_no_proxy_ui", configValue("proxy_no_proxy", "localhost,127.0.0.1"));
  return normalizeProxyNoProxyEntries(stored);
}

function proxyNoProxyEditor() {
  const entries = proxyNoProxyEntries();
  const cards = entries.length
    ? entries.map((entry, index) => `<span class="weighted-entry-card proxy-no-proxy-card"><span>${escapeHtml(entry)}</span><button type="button" data-proxy-no-proxy-remove="${index}" aria-label="${escapeAttribute(localeText(`移除 ${entry}`, `Remove ${entry}`))}">×</button></span>`).join("")
    : '<span class="tag-select-placeholder">暂无不使用代理的地址。</span>';
  return `<div id="proxy-no-proxy-editor" class="form-field proxy-no-proxy-field"><span>不使用代理的地址<span class="field-help">添加主机名、IP 地址或内网网段。</span></span><div class="weighted-entry-editor"><div class="weighted-entry-box"><div class="weighted-entry-cards">${cards}</div></div><div class="proxy-no-proxy-add"><label class="form-field"><span>地址</span><input id="proxy-no-proxy-input" maxlength="500" placeholder="localhost" /></label><button type="button" class="secondary-button" data-proxy-no-proxy-add>添加地址</button></div></div></div>`;
}

function replaceProxyNoProxyEditor(root) {
  const host = $("#proxy-no-proxy-editor", root);
  if (!host) return;
  host.outerHTML = proxyNoProxyEditor();
  bindProxyNoProxyEditor(root);
  applyLocale($("#proxy-no-proxy-editor", root));
}

function bindProxyNoProxyEditor(root) {
  const add = () => {
    const input = $("#proxy-no-proxy-input", root);
    const supplied = normalizeProxyNoProxyEntries(input?.value || "");
    if (!supplied.length) return toast(localeText("请填写至少一个地址。", "Enter at least one address."), "error");
    const entries = proxyNoProxyEntries();
    const known = new Set(entries.map((item) => item.toLowerCase()));
    const additions = supplied.filter((item) => !known.has(item.toLowerCase()));
    if (!additions.length) return toast(localeText("地址已存在。", "Address already exists."), "error");
    state.draft.config.proxy_no_proxy_entries = [...entries, ...additions];
    delete state.draft.config.proxy_no_proxy_ui;
    markConfigurationDirty();
    replaceProxyNoProxyEditor(root);
    $("#proxy-no-proxy-input", root)?.focus();
  };
  $("[data-proxy-no-proxy-add]", root)?.addEventListener("click", add);
  $("#proxy-no-proxy-input", root)?.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    add();
  });
  $$('[data-proxy-no-proxy-remove]', root).forEach((button) => button.addEventListener("click", () => {
    const index = Number(button.dataset.proxyNoProxyRemove);
    const entries = proxyNoProxyEntries();
    if (!Number.isInteger(index) || index < 0 || index >= entries.length) return;
    entries.splice(index, 1);
    state.draft.config.proxy_no_proxy_entries = entries;
    delete state.draft.config.proxy_no_proxy_ui;
    markConfigurationDirty();
    replaceProxyNoProxyEditor(root);
  }));
}

function proxyScopeChoices() {
  const configured = (key) => !state.draft.clearEnv.has(key)
    && (Boolean(String(state.draft.env[key] || "").trim()) || secretConfigured(key));
  const notifications = ["WECHAT_WEBHOOK_URL", "DINGTALK_WEBHOOK_URL", "TELEGRAM_BOT_TOKEN", "SLACK_WEBHOOK_URL", "GENERIC_WEBHOOK_URL"].some(configured);
  // LLM routing also covers subscription sign-in and keyless local endpoints.
  return [
    { value: "proxy_arxiv", label: "ArXiv API", fallback: true },
    { value: "proxy_openalex", label: "OpenAlex API", available: configured("OPENALEX_API_KEY") },
    { value: "proxy_huggingface_papers", label: "Hugging Face Papers API" },
    { value: "proxy_semantic_scholar", label: "Semantic Scholar API", available: configured("SEMANTIC_SCHOLAR_API_KEY") },
    { value: "proxy_zotero", label: "Zotero API", available: configured("ZOTERO_API_KEY") },
    { value: "proxy_llm_api", label: "LLM API" },
    { value: "proxy_notifications", label: localeText("通知 Webhook", "Notification Webhooks"), available: notifications },
    { value: "proxy_webdav", label: localeText("WebDAV 同步", "WebDAV Sync"), fallback: true, available: configured("WEBDAV_PASSWORD") },
    { value: "proxy_update_check", label: localeText("检查更新", "Update Check") },
  ].filter((item) => item.available !== false);
}

function proxyScopeEditor() {
  const choices = proxyScopeChoices();
  return `<div id="proxy-scope-editor">${tagMultiSelect({
    id: "proxy-scope", label: localeText("代理范围", "Proxy Scope"), choices,
    selected: choices.filter((item) => booleanValue(configValue(item.value, Boolean(item.fallback)))).map((item) => item.value),
    addLabel: localeText("添加服务", "Add service"),
    emptyLabel: localeText("尚未选择代理服务", "No services selected"),
    help: localeText("未配置凭据的可选服务会隐藏。", "Optional services without credentials are hidden."),
  })}</div>`;
}

function bindProxyScopeEditor(root) {
  const change = (value, enabled) => {
    if (!can("configure") || !proxyScopeChoices().some((item) => item.value === value)) return;
    const host = $("#proxy-scope-editor", root);
    state.draft.config[value] = enabled;
    markConfigurationDirty(host);
    releasePrettySelectObservers(host);
    host.outerHTML = proxyScopeEditor();
    bindProxyScopeEditor(root);
    applyLocale($("#proxy-scope-editor", root));
  };
  bindTagSelector(root, "proxy-scope", (value) => change(value, true), (value) => change(value, false));
}

function renderProxySettings() {
  const fields = `<div class="proxy-settings-stack">${field({ label: "代理地址", key: "proxy_url", fallback: "", placeholder: "http://127.0.0.1:7890", help: "支持 HTTP 和 SOCKS5 代理。" })}${proxyNoProxyEditor()}</div>`;
  const dependent = `${fields}${divider()}${proxyScopeEditor()}`;
  return section("网络代理设置", `<div id="proxy-dependent" hidden>${dependent}</div>`, { icon: "🌐", toggle: field({ label: "启用网络代理", key: "proxy_enabled", type: "checkbox", fallback: false, compact: true, controls: "proxy-dependent" }) });
}

function keywordTrendDefaultDaysFields() {
  const presets = [7, 14, 30, 90, 365];
  const savedDays = Math.max(1, Math.round(Number(configValue("keyword_trend_default_days", 30)) || 30));
  const savedChoice = presets.includes(savedDays) ? String(savedDays) : "custom";
  const choice = String(configValue("keyword_trend_default_days_ui", savedChoice));
  const options = presets.map((value) => ({ value: String(value), label: `${value} ${localeText("天", "days")}` }));
  options.push({ value: "custom", label: localeText("自定义", "Custom") });
  const select = field({
    label: "默认趋势视图天数",
    key: "keyword_trend_default_days_ui",
    type: "select",
    choices: options,
    fallback: savedChoice,
  });
  return `${select}<div id="keyword-trend-custom-days" ${choice === "custom" ? "" : "hidden"}>${field({
    label: localeText("自定义趋势视图天数", "Custom trend view days"),
    key: "keyword_trend_default_days_custom",
    type: "number",
    min: 1,
    step: 1,
    fallback: savedDays,
  })}</div>`;
}

function renderKeywordTracker() {
  const root = $("#page-root");
  const settings = `<div id="keyword-tracker-dependent" class="advanced-settings-stack" hidden>
    ${keywordTrendDefaultDaysFields()}
    <div class="form-grid two">
      ${field({ label: "柱状图 Top-N", key: "keyword_chart_top_n", type: "number", min: 5, max: 50, fallback: 15 })}
      ${field({ label: "趋势图 Top-N", key: "keyword_trend_top_n", type: "number", min: 3, max: 20, fallback: 5 })}
    </div>
    ${field({ label: "启用趋势报告", key: "keyword_report_enabled", type: "checkbox", fallback: true, controls: "keyword-report-frequency" })}
    <div id="keyword-report-frequency" hidden>
      ${field({
        label: "报告频率", key: "keyword_report_frequency", type: "select", fallback: "weekly",
        choices: [
          { value: "daily", label: localeText("每日", "Daily") },
          { value: "weekly", label: localeText("每周", "Weekly") },
          { value: "monthly", label: localeText("每月", "Monthly") },
          { value: "always", label: localeText("每次运行", "Every run") },
        ],
      })}
    </div>
  </div>`;
  const normalization = section("AI 归一化", `<div id="keyword-normalization-dependent" class="form-grid two" hidden>
    ${field({ label: "归一化批次大小", key: "keyword_normalization_batch_size", type: "number", min: 5, max: 100, fallback: 25 })}
    ${field({
      label: "归一化使用的 LLM", key: "keyword_normalization_llm_role", type: "select", fallback: "cheap",
      choices: [{ value: "cheap", label: "低成本 LLM" }, { value: "smart", label: "高性能 LLM" }],
    })}
  </div>`, {
    saveHint: true,
    toggle: field({ label: "AI 归一化", key: "keyword_normalization_enabled", type: "checkbox", fallback: true, compact: true, controls: "keyword-normalization-dependent" }),
  });
  const tracker = section("关键词趋势追踪", settings, {
    className: "advanced-settings-card",
    saveHint: true,
    toggle: field({ label: "启用关键词追踪", key: "keyword_tracker_enabled", type: "checkbox", fallback: true, compact: true,
      controls: "keyword-tracker-dependent keyword-normalization-card",
    }),
  });
  root.innerHTML = `${pageHeader()}${tracker}<div id="keyword-normalization-card" hidden>${divider()}${normalization}</div>`;
  bindCommon(root);
  const customDays = $("#keyword-trend-custom-days", root);
  $('[data-field="keyword_trend_default_days_ui"]', root).addEventListener("change", (event) => {
    customDays.hidden = event.currentTarget.value !== "custom";
    if (!customDays.hidden) applyLocale(customDays);
  });
}

function renderAdvanced() {
  const mineru = configValue("pdf_parser_mode", "pymupdf") === "mineru";
  const downloadLimit = Math.max(1, Math.floor(Number(configValue("pdf_download_max_bytes", 52428800)) / 1048576));
  const pdfParser = section("PDF 解析器", `<div class="advanced-settings-stack">${[
    field({ label: "解析器模式", key: "pdf_parser_mode", type: "select", choices: [{ value: "pymupdf", label: "pymupdf（本地，无需网络）" }, { value: "mineru", label: "mineru（云端 API，质量更高）" }], fallback: "pymupdf" }),
    `<div id="mineru-model-version" ${mineru ? "" : "hidden"}>${field({ label: "MinerU 模型版本", key: "mineru_model_version", type: "select", choices: [{ value: "pipeline", label: "pipeline（速度快）" }, { value: "vlm", label: "vlm（更精准，消耗更多配额）" }], fallback: "pipeline" })}</div>`,
    field({ label: "PDF 下载大小上限（MB）", key: "pdf_download_max_mb_ui", type: "number", min: 1, max: 1024, fallback: downloadLimit, help: "深度分析下载的单个 PDF 上限；超限或非 PDF 响应会保留论文供后续重试。" }),
  ].join("")}</div>`, { icon: "📄", className: "advanced-settings-card" });
  const concurrency = section("并发设置", `<div id="concurrency-settings" class="form-grid two" hidden>${field({ label: "工作线程数", key: "concurrency_workers", type: "number", min: 1, max: 10, fallback: 3, help: "推荐：3–5，过高可能触发速率限制。" })}</div>`, { icon: "⚡", toggle: field({ label: "启用并发处理", key: "concurrency_enabled", type: "checkbox", fallback: false, compact: true, controls: "concurrency-settings" }) });
  const requestPool = section("LLM 请求池", `<div id="llm-request-pool-settings" hidden><p class="hint-text">所有任务共用此限额。</p><div class="form-grid two">${field({ label: "每分钟请求数", key: "llm_requests_per_minute", type: "number", min: 1, max: 600, fallback: 30 })}${field({ label: "慢等待日志阈值（秒）", key: "llm_request_pool_log_slow_wait_seconds", type: "number", min: 0, max: 120, step: 0.5, fallback: 5 })}</div></div>`, { icon: "🚦", toggle: field({ label: "启用 LLM 请求池", key: "llm_request_pool_enabled", type: "checkbox", fallback: true, compact: true, controls: "llm-request-pool-settings" }) });
  const persistenceMeta = state.settings?.persistence || {};
  const persistenceSize = persistenceMeta.exists
    ? formatBytes(persistenceMeta.size_bytes)
    : localeText("尚未创建", "not created yet");
  const persistence = section("每日研究持久化", `<p class="hint-text">保存论文级评分与分析进度，用于断点续跑和失败恢复。</p>${field({ label: "启用每日深度分析", key: "daily_enable_deep_analysis", type: "checkbox", fallback: true })}${field({ label: "持久化数据库路径", key: "daily_research_db_path", fallback: "data/daily_research/daily_research.db" })}<p class="db-size-line">${escapeHtml(localeText("当前 SQLite 大小：", "Current SQLite size: "))}<strong>${escapeHtml(persistenceSize)}</strong></p>`, { icon: "💾" });
  const featureToggles = section("功能开关", `${field({ label: "Token 用量追踪", key: "token_tracking_enabled", type: "checkbox", fallback: true })}${field({ label: "检查新版本并通知", key: "auto_update_enabled", type: "checkbox", fallback: true, help: "只检查 GitHub Release，不自动更新；发现新版本时通过已启用渠道通知，未送达会重试。" })}`, { icon: "📊" });
  const retryAndLogs = section("重试与日志", `<div class="form-grid three">${field({ label: "最大重试次数", key: "retry_max_attempts", type: "number", min: 1, max: 10, fallback: 3 })}${field({ label: "最短等待（秒）", key: "retry_min_wait", type: "number", min: 1, max: 60, fallback: 2 })}${field({ label: "最长等待（秒）", key: "retry_max_wait", type: "number", min: 5, max: 300, fallback: 30 })}</div>${field({ label: "运行锁超龄告警阈值（小时）", key: "run_lock_max_age_hours", type: "number", min: 1, max: 168, fallback: 12, help: "同类任务超过该时长会告警并跳过，不会自动终止进程。" })}<div class="form-grid two">${field({ label: "日志轮转方式", key: "log_rotation_type", type: "select", choices: [{ value: "time", label: "time" }, { value: "size", label: "size" }], fallback: "time" })}${field({ label: "日志保留天数", key: "log_keep_days", type: "number", min: 1, max: 365, fallback: 30 })}</div>`, { icon: "♻️" });
  const reportPreload = section("报告预加载", `<div id="report-preload-settings" class="form-grid two" hidden>${field({
    label: "每组预加载份数", key: "report_preload_count", type: "number", min: 1, max: REPORT_PRELOAD_MAX, fallback: REPORT_PRELOAD_DEFAULT,
  })}</div>`, { toggle: field({
    label: "启用报告预加载", key: "report_preload_enabled", type: "checkbox", fallback: true, compact: true, controls: "report-preload-settings",
  }) });
  return [pdfParser, concurrency, requestPool, persistence, reportPreload, featureToggles, retryAndLogs, renderProxySettings()].join(divider());
}

function bindAdvancedInteractions(root) {
  $('[data-field="pdf_parser_mode"]', root)?.addEventListener("change", (event) => {
    const host = $("#mineru-model-version", root);
    if (!host) return;
    host.hidden = event.currentTarget.value !== "mineru";
    if (!host.hidden) applyLocale(host);
  });
  bindProxyNoProxyEditor(root);
  bindProxyScopeEditor(root);
}

async function renderAdvancedPage(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}${loadingSkeleton(localeText("正在读取高级设置…", "Loading advanced settings…"))}`;
  // 持久化区块展示的是 SQLite 实时大小；打开页面时刷新一次设置，
  // 让数值反映任务刚写入后的真实占用。未保存的草稿覆盖仍然优先。
  const previousSettings = state.settings;
  try {
    const settings = await api("/api/settings");
    if (token !== state.renderToken) return;
    if (state.settings === previousSettings) state.settings = settings;
  } catch (error) {
    if (isAbortError(error)) return;
    // 读取失败时沿用已缓存设置，页面保持可用。
  }
  if (token !== state.renderToken) return;
  root.innerHTML = `${pageHeader()}${renderAdvanced()}`;
  bindCommon(root);
  bindAdvancedInteractions(root);
}

function webdavDailyTime(cron) {
  const daily = /^\s*(\d+)\s+(\d+)\s+\*\s+\*\s+\*\s*$/.exec(cron);
  if (!daily) return null;
  const minute = Number(daily[1]);
  const hour = Number(daily[2]);
  if (minute > 59 || hour > 23) return null;
  return `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

function webdavOperationMessage(operation, payload) {
  if (operation === "test") return payload.ok
    ? localeText("连接与目录权限正常。", "Connection and directory permissions are valid.")
    : localeText("连接或目录权限验证失败。", "Connection or directory-permission validation failed.");
  const summary = payload.result || {};
  const success = Number(summary.success || 0);
  const total = Number(summary.total || 0);
  if (summary.error_code === "backup_too_large") {
    return localeText(
      "备份超过容量上限（单文件 512 MiB，合计 2 GiB）。上传可改用新的远程目录，恢复可缩小同步范围。",
      "Backup size limit exceeded (512 MiB per file, 2 GiB total). Use a fresh remote directory for uploads or select fewer scopes for restore."
    );
  }
  if (summary.error_code === "backup_object_unavailable") {
    return localeText(
      "远端备份文件已丢失或损坏。请补回本地副本后重试，或使用新的远程目录。",
      "A backup file is missing or damaged on the server. Restore the local copy and retry, or use a new remote directory."
    );
  }
  if (summary.error_code === "backup_lock_unavailable") {
    return localeText(
      "更新现有备份需要 WebDAV 服务支持强 ETag 或 LOCK。已保留远端备份。",
      "Updating an existing backup requires strong ETags or LOCK support. The remote backup was preserved."
    );
  }
  if (total === 0) return localeText("请选择同步范围。", "Select a sync scope.");

  const notes = [];
  if (summary.details) {
    const itemsWith = (status) => Object.entries(summary.details).filter(([, item]) => item.status === status);
    const missing = itemsWith("missing").map(([path]) => path);
    const withheld = itemsWith("not_applied").map(([path]) => path);
    const failed = itemsWith("failed").map(([path, item]) => {
      const httpStatus = String(item.error || "").match(/HTTP \d{3}/)?.[0];
      if (httpStatus) return `${path} (${httpStatus})`;
      if (/Timeout/.test(item.error)) return `${path} (${localeText("连接超时", "timed out")})`;
      return path;
    });
    if (missing.length) notes.push(localeText(`远程缺失 ${missing.join("、")}。`, `Missing on the server ${missing.join(", ")}.`));
    if (withheld.length) notes.push(localeText(`未应用 ${withheld.join("、")}。`, `Left unchanged ${withheld.join(", ")}.`));
    if (failed.length) notes.push(localeText(`恢复失败 ${failed.join("、")}。详情请查看 WebDAV 日志。`, `Restore failed for ${failed.join(", ")}. See the WebDAV logs for details.`));
    const count = localeText(`已恢复 ${success}/${total} 项。`, `Restored ${success} of ${total} items.`);
    return [count, ...notes].join(" ");
  }

  const failed = Object.entries(summary.results || {}).filter(([, ok]) => !ok).map(([path]) => path);
  if (failed.length) notes.push(localeText(`上传失败 ${failed.join("、")}。`, `Upload failed for ${failed.join(", ")}.`));
  const count = localeText(`已同步 ${success}/${total} 项。`, `Synced ${success} of ${total} items.`);
  return [count, ...notes].join(" ");
}

function localBackupMessage(result) {
  const english = state.language === "en";
  if (!result?.created) {
    const reason = localizedString(result?.reason || localeText("未知原因", "Unknown reason"));
    return english ? `Backup was not created: ${reason}` : `未创建备份：${reason}`;
  }
  if (result.upload_error) return english
    ? `Local backup created; WebDAV upload failed: ${result.upload_error}`
    : `本地备份已创建；WebDAV 上传失败：${result.upload_error}`;
  if (result.uploaded) return english
    ? `Local backup created and uploaded incrementally: ${result.name}`
    : `本地备份已创建并已增量上传：${result.name}`;
  if (result.skipped_reason === "content_unchanged") return english
    ? `Local backup created; WebDAV data was unchanged, so upload was skipped: ${result.name}`
    : `本地备份已创建；WebDAV 数据未变化，已跳过上传：${result.name}`;
  if (result.webdav_skipped === "credentials_incomplete") return english
    ? `Local backup created; WebDAV credentials are incomplete: ${result.name}`
    : `本地备份已创建；WebDAV 凭据尚未配置完整：${result.name}`;
  return english ? `Local backup created: ${result.name}` : `已创建本地备份：${result.name}`;
}

function restoreBackupMessage(result) {
  const source = String(result?.name || result?.source_member || localeText("备份文件", "backup file"));
  const archived = String(result?.archived_previous || "").trim();
  if (!archived) return state.language === "en"
    ? `Restored: ${source}. No previous database needed archiving.`
    : `已恢复：${source}。当前没有需要归档的旧数据库。`;
  // The archive has already been placed in the local backup directory. Show
  // its filename rather than leaking an absolute host/container path.
  const name = archived.split(/[\\/]/).filter(Boolean).pop() || archived;
  return state.language === "en"
    ? `Restored: ${source}. Previous database archived as: ${name}`
    : `已恢复：${source}。此前数据库已归档为：${name}`;
}

function webdavOperationDraft() {
  const configKeys = [
    "webdav_enabled", "webdav_remote_path", "webdav_sync_configs",
    "webdav_sync_history", "webdav_sync_keywords", "webdav_sync_reports",
    "proxy_enabled", "proxy_webdav", "proxy_url",
  ];
  const config = Object.fromEntries(configKeys.map((key) => [key, configValue(key)]));
  const env = {
    WEBDAV_URL: envValue("WEBDAV_URL"),
    WEBDAV_USERNAME: envValue("WEBDAV_USERNAME"),
  };
  // A blank password input deliberately means "keep the saved password".
  // Only include an entered replacement in this non-persistent operation.
  if (state.draft.env.WEBDAV_PASSWORD) env.WEBDAV_PASSWORD = state.draft.env.WEBDAV_PASSWORD;
  return { config, env };
}

function localBackupDraft() {
  if (!can("manage_env")) return {};
  const draft = webdavOperationDraft();
  draft.config.backup_local_retention_days = configValue("backup_local_retention_days", 7);
  draft.config.backup_local_same_day_max_count = configValue("backup_local_same_day_max_count", 0);
  return draft;
}

function configurationExportSection() {
  if (!can("download_config")) return "";
  const canExport = Boolean(state.auth?.enabled && state.auth?.authenticated);
  const description = can("manage_env")
    ? localeText("导出当前 config.json 与 .env，ZIP 包含凭据。请使用当前登录账户确认，并妥善保存导出的文件。", "Export config.json and .env as a ZIP containing credentials. Confirm with your signed-in account and keep the downloaded file private.")
    : localeText("导出当前 config.json，不包含 .env。文件可能包含业务配置中的凭据，请使用当前登录账户确认并妥善保存。", "Export config.json without .env. Research settings may contain credentials; confirm with your signed-in account and keep the file private.");
  return section("配置导出", `<p class="hint-text">${description}</p><button id="config-export" type="button" class="secondary-button" aria-expanded="false" aria-controls="config-export-form" ${canExport ? "" : "disabled"}>${localeText("导出配置", "Export configuration")}</button>${canExport ? "" : `<p class="hint-text">${localeText("启用身份验证并登录后才能导出配置。", "Enable authentication and sign in to export configuration.")}</p>`}<form id="config-export-form" class="configuration-export-form" hidden><div class="form-grid two"><label class="form-field"><span>${localeText("当前登录账户", "Signed-in account")}</span><input id="config-export-username" name="export_username" autocomplete="username" maxlength="64" required value="${escapeAttribute(state.auth?.username || "")}" /></label><label class="form-field"><span>${localeText("当前密码", "Current password")}</span><input id="config-export-password" name="export_password" type="password" autocomplete="current-password" maxlength="512" required /></label></div><div class="action-row"><button id="config-export-confirm" type="submit" class="primary-button">${localeText("验证并下载 ZIP", "Verify and download ZIP")}</button><button id="config-export-cancel" type="button" class="secondary-button">${localeText("取消", "Cancel")}</button><span id="config-export-result" class="inline-result" role="status" aria-live="polite"></span></div></form>`, { icon: "📦" });
}

function webdavSettings() {
  const database = configValue("daily_research_db_path", "data/daily_research/daily_research.db").split("/").pop();
  const historyLabel = localeText(`历史数据（${database}）`, `Historical data (${database})`);
  const scheduled = configValue("webdav_sync_mode", "after_report") === "scheduled";
  const cron = configValue("webdav_cron_schedule", "0 23 * * *");
  const dailyTime = webdavDailyTime(cron);
  const disabled = can("configure") ? "" : "disabled";
  const scheduleControl = dailyTime === null
    ? `<span>Cron 表达式<span class="field-help">例如每周一 09:00 填写 0 9 * * mon。</span></span>
       <input type="text" data-field="webdav_cron_schedule" data-scope="config" value="${escapeAttribute(cron)}" spellcheck="false" autocapitalize="none" ${disabled} />`
    : `<span>每日同步时间</span><input id="webdav-scheduled-time" type="time" value="${escapeAttribute(dailyTime)}" ${disabled} />`;
  const webdavDependent = `
    <div class="form-grid two">
      ${field({ label: "WebDAV URL", key: "WEBDAV_URL", scope: "env", placeholder: "https://dav.example.com/dav/" })}
      ${field({ label: "用户名", key: "WEBDAV_USERNAME", scope: "env" })}
      ${field({ label: "密码", key: "WEBDAV_PASSWORD", scope: "env", type: "secret" })}
    </div>
    <div class="action-row">
      <button class="secondary-button" data-webdav="test">测试连接</button>
      <button class="secondary-button" data-webdav="upload">上传</button>
      <button class="secondary-button" data-webdav="download">下载</button>
      <button class="secondary-button" data-webdav="download_legacy">${localeText("下载旧版备份", "Download legacy backup")}</button>
      <span id="webdav-result" class="inline-result" role="status"></span>
    </div>
    <h3>⚙️ 同步设置</h3>
    <div class="form-grid two">
      ${field({ label: "远程目录", key: "webdav_remote_path", fallback: "/arxiv-daily-researcher/" })}
      ${field({ label: "同步时机", key: "webdav_sync_mode", type: "select", choices: [{ value: "manual", label: "手动" }, { value: "scheduled", label: "定时" }, { value: "after_report", label: "报告完成后" }], fallback: "after_report" })}
      <label id="webdav-schedule-field" class="form-field" ${scheduled ? "" : "hidden"}>${scheduleControl}</label>
    </div>
    <h3>📂 同步范围</h3>
    <div class="form-grid two">
      ${field({ label: "配置文件", key: "webdav_sync_configs", type: "checkbox", fallback: true })}
      ${field({ label: historyLabel, key: "webdav_sync_history", type: "checkbox", fallback: true })}
      ${field({ label: "关键词数据", key: "webdav_sync_keywords", type: "checkbox", fallback: true })}
      ${field({ label: "报告文件", key: "webdav_sync_reports", type: "checkbox", fallback: false })}
    </div>`;
  const localBackupSettings = `<div id="local-backup-settings" class="form-grid two" hidden>${field({ label: "本地保存天数（0 永久保存）", key: "backup_local_retention_days", type: "number", min: 0, fallback: 7 })}${field({ label: "当天最多数量（0 不限）", key: "backup_local_same_day_max_count", type: "number", min: 0, fallback: 0 })}</div>`;
  const configExport = configurationExportSection();
  const webdavCard = section("WebDAV", `<div id="webdav-dependent" hidden>${webdavDependent}</div>`, {
    saveHint: true,
    toggle: field({ label: "启用 WebDAV 同步", key: "webdav_enabled", type: "checkbox", fallback: false, compact: true, controls: "webdav-dependent" }),
  });
  const backupCard = section("本地备份", `<p class="hint-text">启用 WebDAV 后，快照会增量镜像到远端。</p>${localBackupSettings}
    <div class="action-row backup-toolbar">
      <button id="backup-import" type="button" class="secondary-button">导入备份</button>
      <input id="backup-file" type="file" accept=".zip,.gz,.db,.sqlite,.sqlite3" hidden />
      <button id="backup-create" type="button" class="primary-button">${localeText("生成备份", "Create backup")}</button>
      <span id="backup-result" class="inline-result" role="status"></span>
    </div>
    <div id="backup-list" class="backup-table">${loadingSkeleton("正在读取备份列表…")}</div>`, {
    saveHint: true,
    toggle: field({ label: "启用自动备份", key: "backup_enabled", type: "checkbox", fallback: true, compact: true, controls: "local-backup-settings" }),
  });
  return [configExport, webdavCard, backupCard].filter(Boolean).join(divider());
}

async function renderBackupSync(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}${webdavSettings()}`;
  bindCommon(root);
  if (!can("manage_env")) {
    $("#webdav-dependent", root).insertAdjacentHTML("beforeend", `<p class="hint-text">${localeText("连接凭据与手动 WebDAV 操作需要高级用户或管理员权限；自动流程可使用已保存配置。", "Connection credentials and manual WebDAV actions require an advanced user or administrator. Automated workflows can use the saved settings.")}</p>`);
  }
  const scheduleField = $("#webdav-schedule-field", root);
  $('[data-field="webdav_sync_mode"]', root)?.addEventListener("change", (event) => {
    scheduleField.hidden = event.target.value !== "scheduled";
  });
  $("#webdav-scheduled-time", root)?.addEventListener("change", (event) => {
    if (!can("configure")) return;
    const input = event.target;
    if (!input.value) {
      input.value = webdavDailyTime(configValue("webdav_cron_schedule", "0 23 * * *")) ?? "";
      return;
    }
    const [hour, minute] = input.value.split(":").map(Number);
    state.draft.config.webdav_cron_schedule = `${minute} ${hour} * * *`;
    markConfigurationDirty(input);
  });
  const exportForm = $("#config-export-form", root);
  const exportButton = $("#config-export", root);
  const exportPassword = $("#config-export-password", root);
  const exportResult = $("#config-export-result", root);
  const closeExportForm = () => {
    exportForm.reset(); exportForm.hidden = true;
    exportButton.setAttribute("aria-expanded", "false");
    exportButton.focus({ preventScroll: true });
  };
  exportButton?.addEventListener("click", () => {
    exportForm.hidden = false; exportResult.textContent = "";
    exportButton.setAttribute("aria-expanded", "true");
    exportPassword.focus({ preventScroll: true });
  });
  $("#config-export-cancel", root)?.addEventListener("click", closeExportForm);
  exportForm?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = JSON.stringify({ username: $("#config-export-username", root).value, password: exportPassword.value });
    exportPassword.value = "";
    const submit = $("#config-export-confirm", root); submit.disabled = true;
    exportResult.className = "inline-result";
    exportResult.textContent = localeText("正在验证并准备下载…", "Verifying and preparing the download…");
    try {
      const response = await fetch("/api/configuration/export", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json" }, body,
      });
      if (!response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.detail || localeText("配置导出失败，请重试。", "Configuration export failed. Please retry."));
      }
      const url = URL.createObjectURL(await response.blob());
      const download = document.createElement("a"); download.href = url; download.download = "arxiv_researcher_config.zip";
      document.body.append(download); download.click(); download.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      closeExportForm();
      toast(localeText("配置 ZIP 已准备下载，请妥善保存其中的凭据。", "Your configuration ZIP is ready to download. Keep its credentials private."));
    } catch (error) {
      exportResult.className = "inline-result error";
      exportResult.textContent = localizedString(error.message);
      if (!exportForm.hidden) exportPassword.focus({ preventScroll: true });
    } finally { submit.disabled = false; exportPassword.value = ""; }
  });
  const webdavButtons = $$("[data-webdav]", root);
  webdavButtons.forEach((button) => button.addEventListener("click", async () => {
    const enabledButtons = webdavButtons.filter((control) => !control.disabled);
    const message = $("#webdav-result", root);
    message.textContent = localeText("WebDAV 操作进行中…", "WebDAV operation in progress…");
    message.className = "inline-result";
    enabledButtons.forEach((control) => { control.disabled = true; });
    try {
      const operation = button.dataset.webdav;
      const result = await api("/api/webdav", { method: "POST", body: { operation, ...webdavOperationDraft() } });
      message.textContent = webdavOperationMessage(operation, result);
      const status = result.ok
        ? (operation === "test" || result.result?.success ? "success" : "")
        : "error";
      message.className = `inline-result ${status}`;
    } catch (error) {
      message.textContent = error.message;
      message.className = "inline-result error";
    } finally {
      enabledButtons.forEach((control) => { control.disabled = false; });
    }
  }));
  bindLocalBackupActions(root, token);
  await refreshBackupList(root, token);
}

function backupRowMenu({ name }) {
  const label = localeText(`备份操作 ${name}`, `Backup actions for ${name}`);
  return `<details class="backup-menu table-action-menu" data-backup-name="${escapeAttribute(name)}">
    <summary aria-label="${escapeAttribute(label)}" aria-expanded="false">${TABLE_ACTION_ICON}</summary>
    <div class="table-action-options">
      <button type="button" data-backup-action="rename">${localeText("重命名", "Rename")}</button>
      <button type="button" data-backup-action="restore">${localeText("使用该备份恢复", "Restore this backup")}</button>
      <a data-backup-action="export" href="/api/backups/${encodeURIComponent(name)}/export" download>${localeText("导出备份", "Export backup")}</a>
      <button type="button" data-backup-action="delete" class="table-action-danger">${localeText("删除", "Delete")}</button>
    </div>
  </details>`;
}

function bindLocalBackupActions(root, token) {
  const host = $("#backup-list", root);
  const create = $("#backup-create", root);
  const importButton = $("#backup-import", root);
  const fileInput = $("#backup-file", root);
  const result = $("#backup-result", root);
  let busy = false;
  const current = () => token === state.renderToken && state.page === "backup_sync" && host.isConnected;
  const focusBackup = (name) => {
    const menu = $$(".backup-menu", host).find((item) => item.dataset.backupName === name);
    return menu ? $("summary", menu) : importButton;
  };
  const change = async ({ path, options, pending, complete, focus, feedback = result }) => {
    if (busy) return;
    busy = true;
    create.disabled = importButton.disabled = true;
    host.setAttribute("aria-busy", "true");
    feedback.classList.remove("error");
    feedback.textContent = pending;
    let target;
    try {
      const response = await api(path, options);
      if (!current()) return;
      feedback.textContent = "";
      complete(response);
      await refreshBackupList(root, token);
      target = focus?.(response);
    } catch (error) {
      if (current() && !isAbortError(error) && !error.sessionExpired) {
        feedback.classList.add("error");
        feedback.textContent = localizedError(error);
        if (feedback === result && path !== "/api/backups/import") toast(error.message, "error");
      }
    } finally {
      busy = false;
      create.disabled = importButton.disabled = false;
      host.removeAttribute("aria-busy");
      if (current() && target?.isConnected) target.focus({ preventScroll: true });
    }
  };
  create.addEventListener("click", () => change({
    path: "/api/backups/create",
    options: { method: "POST", body: localBackupDraft() },
    pending: localeText("正在生成备份…", "Creating backup…"),
    complete: (data) => toast(localBackupMessage(data), data.created && !data.upload_error ? "success" : "error"),
    focus: () => create,
  }));
  importButton.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    fileInput.value = "";
    if (!file) return;
    void change({
      path: "/api/backups/import",
      options: { method: "POST", body: file, headers: { "X-File-Name": encodeURIComponent(file.name) } },
      pending: localeText("正在导入备份…", "Importing backup…"),
      complete: (data) => toast(localeText(`已导入备份 ${data.item.name}`, `Backup imported: ${data.item.name}`)),
      focus: (data) => focusBackup(data.item.name),
    });
  });
  bindTableActionMenus(host, () => busy);
  host.addEventListener("click", (event) => {
    if (!busy) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
  host.addEventListener("click", (event) => {
    if (event.target.closest?.("[data-backup-rename-cancel]")) {
      const editor = $("#backup-rename-row", host);
      const name = $("form", editor).dataset.backupName;
      editor.remove();
      focusBackup(name).focus({ preventScroll: true });
      return;
    }
    const control = event.target.closest?.("[data-backup-action]");
    if (!control) return;
    const action = control.dataset.backupAction;
    const menu = control.closest(".backup-menu");
    const name = menu.dataset.backupName;
    const path = `/api/backups/${encodeURIComponent(name)}`;
    menu.open = false;
    $("summary", menu).focus({ preventScroll: true });
    if (action === "export") return;
    result.textContent = "";
    if (action === "rename") {
      $("#backup-rename-row", host)?.remove();
      menu.closest("tr").insertAdjacentHTML("afterend", `<tr id="backup-rename-row"><td colspan="4">
        <form class="stack-form compact-form backup-rename-form" data-backup-name="${escapeAttribute(name)}">
          <label class="form-field"><span>${localeText("新文件名", "New filename")}</span>
            <input name="name" value="${escapeAttribute(name)}" autocomplete="off" spellcheck="false" required />
          </label>
          <div class="action-row">
            <button type="submit" class="primary-button">${localeText("保存名称", "Save name")}</button>
            <button type="button" class="secondary-button" data-backup-rename-cancel>${localeText("取消", "Cancel")}</button>
            <span class="inline-result" role="status"></span>
          </div>
        </form>
      </td></tr>`);
      const editor = $("#backup-rename-row", host);
      applyLocale(editor);
      const input = $('input[name="name"]', editor);
      const suffix = name.match(/(?:\.(?:db|sqlite3?))?\.gz$|\.(?:db|zip|sqlite3?)$/i)?.[0] || "";
      input.focus();
      input.setSelectionRange(0, name.length - suffix.length);
      return;
    }
    if (action === "restore" && window.confirm(localeText(
      `使用「${name}」恢复数据库？当前数据库会先归档，再由该备份替换。`,
      `Restore the database from “${name}”? The current database will be archived and replaced.`,
    ))) {
      void change({
        path: `${path}/restore`, options: { method: "POST" },
        pending: localeText("正在恢复数据库…", "Restoring database…"),
        complete: (data) => toast(restoreBackupMessage(data)),
        focus: () => focusBackup(name),
      });
    }
    if (action === "delete" && window.confirm(localeText(
      `永久删除本地备份「${name}」？`, `Permanently delete the local backup “${name}”?`,
    ))) {
      void change({
        path, options: { method: "DELETE" },
        pending: localeText("正在删除备份…", "Deleting backup…"),
        complete: () => toast(localeText(`已删除备份 ${name}`, `Backup deleted: ${name}`)),
        focus: () => $(".backup-menu summary", host) || importButton,
      });
    }
  });
  host.addEventListener("submit", async (event) => {
    const form = event.target.closest?.(".backup-rename-form");
    if (!form) return;
    event.preventDefault();
    if (busy) return;
    const original = form.dataset.backupName;
    const name = form.elements.name.value.trim();
    if (name === original) {
      $("[data-backup-rename-cancel]", form).click();
      return;
    }
    const submit = $('button[type="submit"]', form);
    submit.disabled = true;
    await change({
      path: `/api/backups/${encodeURIComponent(original)}`, options: { method: "PATCH", body: { name } },
      pending: localeText("正在重命名备份…", "Renaming backup…"),
      complete: (data) => toast(localeText(`备份已重命名为 ${data.item.name}`, `Backup renamed to ${data.item.name}`)),
      focus: (data) => focusBackup(data.item.name),
      feedback: $(".inline-result", form),
    });
    submit.disabled = false;
  });
}

async function refreshBackupList(root = $("#page-root"), token = state.renderToken) {
  const version = beginLocalRequest("backup-list");
  const current = () => token === state.renderToken && state.page === "backup_sync" && isCurrentLocalRequest("backup-list", version);
  try {
    const backups = await api("/api/backups");
    if (!current()) return;
    const host = $("#backup-list", root);
    if (!host) return;
    releasePrettySelectObservers(host);
    host.innerHTML = pagedTable("backups", [
      { label: "文件名", html: (row) => `<span translate="no">${escapeHtml(row.name)}</span>` },
      { label: "大小", value: (row) => formatBytes(row.size_bytes) },
      { label: "时间", value: (row) => formatTime(row.modified_at) },
      { label: "操作", html: backupRowMenu },
    ], backups.items || [], { empty: "暂无本地备份" });
    bindPagers(host);
    decorateNativeSelects(host);
    applyLocale(host);
  } catch (error) {
    const host = $("#backup-list", root);
    if (host && current() && !isAbortError(error) && !error.sessionExpired) {
      releasePrettySelectObservers(host);
      host.innerHTML = `<p class="error-message">${escapeHtml(error.message)}</p>`;
    }
  }
}

function historySourceBreakdown(sourceBreakdown) {
  if (!sourceBreakdown || typeof sourceBreakdown !== "object") return "";
  const sources = Object.entries(sourceBreakdown)
    .map(([name, value]) => ({ name, value: Number(value) }))
    .filter(({ name, value }) => name && Number.isFinite(value) && value >= 0)
    .sort((left, right) => right.value - left.value || left.name.localeCompare(right.name));
  if (!sources.length) return "";

  const palette = [
    "var(--series-prompt)", "var(--series-cached)", "var(--series-completion)",
    "hsl(11 55% var(--source-color-lightness))", "hsl(271 43% var(--source-color-lightness))",
    "hsl(181 49% var(--source-color-lightness))", "hsl(322 43% var(--source-color-lightness))",
    "hsl(31 58% var(--source-color-lightness))",
  ];
  const sourceTotal = sources.reduce((total, { value }) => total + value, 0);
  const percent = localeFormatters().percent;
  const stops = [];
  let cumulative = 0;
  const rows = sources.map(({ name, value }, index) => {
    // Space additional hues by the golden angle to keep neighboring slices distinct.
    const hue = (93 + (index - palette.length) * 137.508) % 360;
    const color = palette[index] || `hsl(${hue} 45% var(--source-color-lightness))`;
    if (value > 0) {
      const start = (cumulative / sourceTotal) * 100;
      cumulative += value;
      const end = (cumulative / sourceTotal) * 100;
      stops.push(`${color} ${start}%`, `${color} ${end}%`);
    }
    const share = sourceTotal > 0 ? value / sourceTotal : 0;
    const shareLabel = share > 0 && share < 0.001 ? `&lt;${percent.format(0.001)}` : percent.format(share);
    return `<tr class="source-breakdown-item">
      <th scope="row"><span class="source-breakdown-name">
        <i class="source-breakdown-swatch" style="--source-color:${color}" aria-hidden="true"></i><span>${escapeHtml(name)}</span>
      </span></th>
      <td>${formatNumber(value)}</td><td>${shareLabel}</td>
    </tr>`;
  }).join("");
  const pie = stops.length
    ? `<div class="source-breakdown-pie" style="--source-pie:conic-gradient(${stops.join(", ")})" aria-hidden="true"></div>`
    : "";
  return `<figure class="source-breakdown">
    <figcaption class="source-breakdown-title" id="history-sources-title">${localeText("来源分布", "Source breakdown")}</figcaption>
    <div class="source-breakdown-layout">
      ${pie}
      <table class="source-breakdown-list" aria-labelledby="history-sources-title">
        <thead><tr><th scope="col">${localeText("来源", "Source")}</th><th scope="col">${localeText("数量", "Count")}</th><th scope="col">${localeText("占比", "Share")}</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  </figure>`;
}

function importSummary(summary) {
  const missingParts = [
    [localeText("报告卡", "report cards"), "missing_cards"], ["TL;DR", "missing_tldr"],
    [localeText("翻译", "translations"), "missing_translation"], [localeText("分析", "analyses"), "missing_analysis"],
  ].map(([label, key]) => [label, Number(summary[key] || 0)]).filter(([, value]) => value > 0);
  const missing = missingParts.length
    ? `<p class="issue-box">${localeText("待补全：", "Missing data: ")}${missingParts.map(([label, value]) => `${escapeHtml(label)} ${formatNumber(value)}`).join(" · ")}</p>`
    : "";
  const counts = [
    [localeText("扫描报告", "Reports scanned"), summary.reports_scanned],
    [localeText("导入论文卡", "Paper cards imported"), summary.cards_selected ?? summary.cards_found],
    [localeText("写入投递记录", "Delivery records written"), summary.delivered_ledger_rows],
    [localeText("补充任务", "Supplement tasks"), summary.backlog_queued],
  ];
  return `<dl class="history-result-metrics">${counts.map(([label, value]) =>
    `<div><dt>${label}</dt><dd>${formatNumber(value ?? 0)}</dd></div>`).join("")}</dl>${missing}${historySourceBreakdown(summary.source_breakdown)}`;
}

function historyTaskStateLabel(value) {
  const labels = {
    pending: localeText("待运行", "Not started"),
    queued: localeText("等待中", "Pending"),
    starting: localeText("正在接手", "Being claimed"),
    running: localeText("运行中", "Running"),
    succeeded: localeText("已完成", "Completed"),
    partial: localeText("部分完成", "Partially completed"),
    failed: localeText("失败", "Failed"),
    rejected: localeText("已拒绝", "Rejected"),
    interrupted: localeText("已中断", "Interrupted"),
    skipped_busy: localeText("因互斥跳过", "Skipped due to mutual exclusion"),
  };
  return labels[String(value || "")] || String(value || "—");
}

function historyTasks(data) {
  return Array.isArray(data?.tasks) ? data.tasks : [];
}

function historyIsLive(data) {
  return Boolean(data?.status?.is_active) || historyTasks(data).some((task) => ["queued", "starting", "running"].includes(task.state));
}

const HISTORY_STEP_LABELS = {
  legacy_import: "读取旧历史",
  history_data_repair: "补全历史数据",
  legacy_supplement: "生成旧历史补充报告",
  history_omission_scan: "扫描历史遗漏",
  history_url_repair: "修复历史链接",
  supplement_report_migration: "迁移已有补充报告",
  history_html_template_convert: "转换 HTML 报告模板",
};
const HISTORY_LIMIT_STEPS = new Set(["history_data_repair", "legacy_supplement", "history_omission_scan"]);
const HISTORY_VISIBLE_TASKS = 5;

function historyStepCard(key, parameters = "") {
  const label = HISTORY_STEP_LABELS[key];
  const checkbox = `<input type="checkbox" data-history-step="${key}"${parameters ? ` aria-labelledby="history-label-${key}"` : ""} />`;
  if (!parameters) return `<label class="history-step history-step-choice">${checkbox}<span>${label}</span></label>`;
  return `<div class="history-step">
    <div class="history-step-heading">
      <label class="history-step-checkbox">${checkbox}</label>
      <button type="button" class="history-step-disclosure" data-history-config="${key}"
        aria-expanded="false" aria-controls="history-config-${key}" disabled>
        <span id="history-label-${key}">${label}</span><i class="dropdown-chevron" aria-hidden="true"></i>
      </button>
    </div>
    <div class="history-step-parameters" id="history-config-${key}" hidden>${parameters}</div>
  </div>`;
}

function historyTaskForm() {
  const config = state.settings?.config ?? {};
  const timed = config.history_maintenance_run_mode === "time_window";
  const limit = escapeAttribute(config.history_maintenance_max_papers_per_run ?? 200);
  const start = escapeAttribute(config.history_maintenance_time_window_start ?? "00:00");
  const end = escapeAttribute(config.history_maintenance_time_window_end ?? "06:00");
  const importParameters = `<label class="form-field"><span>导入范围</span><select name="import_scope" disabled>
    <option value="html">旧 HTML 报告</option><option value="all">HTML、JSON 和关键词</option>
  </select></label>
  <label class="history-step-extra" id="history-supplement-field" hidden>
    <input type="checkbox" data-history-step="legacy_supplement" disabled />
    <span>为缺少报告的论文生成补充报告</span>
  </label>`;
  const templateParameters = `<label class="form-field"><span>目标模板</span><select name="target_version" disabled>
    <option value="v2">v2</option><option value="v1">v1</option>
  </select></label>`;
  return `<form id="history-task-form" aria-label="创建历史维护任务">
    <div class="history-form-layout">
      <fieldset>
        <legend>维护项目</legend>
        <div class="history-step-groups">
          <div class="history-step-group" role="group" aria-labelledby="history-data-heading">
            <h3 id="history-data-heading">历史数据</h3>
            ${historyStepCard("legacy_import", importParameters)}
            ${historyStepCard("history_data_repair")}
            ${historyStepCard("history_omission_scan")}
          </div>
          <div class="history-step-group" role="group" aria-labelledby="history-report-heading">
            <h3 id="history-report-heading">报告文件</h3>
            ${historyStepCard("history_url_repair")}
            ${historyStepCard("supplement_report_migration")}
            ${historyStepCard("history_html_template_convert", templateParameters)}
          </div>
        </div>
      </fieldset>
      <fieldset class="history-run-fields">
        <legend>运行设置</legend>
        <div class="history-run-options">
          <label class="form-field"><span>运行方式</span>
            <select name="run_mode"><option value="idle">闲时运行</option><option value="time_window" ${timed ? "selected" : ""}>指定时间段运行</option></select>
          </label>
          <label class="form-field" id="history-paper-limit-field" hidden>
            <span>每步论文上限 <small class="history-limit-note" id="history-limit-note">0 不限</small></span>
            <input name="max_papers_per_step" type="number" min="0" step="1" value="${limit}" aria-describedby="history-limit-note" required disabled />
          </label>
        </div>
        <div id="history-time-window" class="history-window-fields" ${timed ? "" : "hidden"}>
          <label class="form-field"><span>指定时段开始</span><input name="time_window_start" type="time" value="${start}" required ${timed ? "" : "disabled"} /></label>
          <label class="form-field"><span>指定时段结束</span><input name="time_window_end" type="time" value="${end}" required ${timed ? "" : "disabled"} /></label>
        </div>
      </fieldset>
    </div>
    <div class="history-form-submit"><button id="history-create-task" class="primary-button" type="submit" disabled>创建任务</button></div>
  </form>`;
}

function historyUrlRepairSummary(summary) {
  const scanned = Number(summary.scanned_files || 0);
  const changedFiles = Number(summary.changed_files || 0);
  const changedLinks = Number(summary.changed_links || 0);
  const issues = Array.isArray(summary.issues) ? summary.issues.length : 0;
  return `<p class="hint-text">${localeText(
    `扫描 ${scanned} 份报告，修改 ${changedFiles} 份，修复 ${changedLinks} 个链接。`,
    `Scanned ${scanned} reports, changed ${changedFiles}, and repaired ${changedLinks} links.`
  )}</p>${issues ? `<p class="hint-text">${localeText(`问题 ${issues} 个`, `Issues: ${issues}`)}</p>` : ""}`;
}

function historyTemplateConvertSummary(summary) {
  const target = String(summary.target_version || "v2");
  const scanned = Number(summary.scanned_files || 0);
  const converted = Number(summary.converted_files || 0);
  const unchanged = Number(summary.unchanged_files || 0);
  const skipped = Number(summary.skipped_files || 0);
  const issues = Array.isArray(summary.issues) ? summary.issues.length : 0;
  const skipNote = skipped ? localeText(`，跳过 ${skipped} 份`, `, skipped ${skipped}`) : "";
  return `<p class="hint-text">${escapeHtml(localeText(
    `目标模板 ${target}，扫描 ${scanned} 份，转换 ${converted} 份，已是目标模板 ${unchanged} 份${skipNote}。`,
    `Target template ${target}. Scanned ${scanned} reports, converted ${converted}, already matched ${unchanged}${skipNote}.`
  ))}</p>${issues ? `<p class="hint-text">${localeText(`问题 ${issues} 个`, `Issues: ${issues}`)}</p>` : ""}`;
}

function historyResultsMarkup(data) {
  const importLabel = data?.last_url_repair || data?.last_template_convert
    ? localeText("旧历史导入", "Legacy history import")
    : "";
  const results = [
    data?.last_import?.finished_at && [importLabel, importSummary(data.last_import)],
    data?.last_url_repair && [localeText("历史链接修复", "History link repair"), historyUrlRepairSummary(data.last_url_repair)],
    data?.last_template_convert && [localeText("HTML 模板转换", "HTML template conversion"), historyTemplateConvertSummary(data.last_template_convert)],
  ].filter(Boolean);
  if (!results.length) return "";
  return `<section class="history-diagnostics" aria-labelledby="history-results-title">
    <h3 id="history-results-title">${localeText("最近维护结果", "Recent maintenance results")}</h3>
    ${results.map(([label, markup]) => `<div class="history-result">${label ? `<h4>${label}</h4>` : ""}${markup}</div>`).join("")}
  </section>`;
}

function historyTaskProgressText(value) {
  if (state.language !== "en") return localizedString(value);
  const clock = /^等待 (\d{2}:\d{2}–\d{2}:\d{2}) 时段及后端空闲$/.exec(value);
  if (clock) return `Waiting for ${clock[1]} and an idle worker`;
  return value.split(" · ").map((part) => localizedString(part)
    .replace(/^检查 /, "Checking ")
    .replace(/^已处理 /, "Processed ")
    .replace(/^转换 (?=.+ → v[12]$)/, "Converting ")
    .replace(/ 元数据不可用，已保留待重试$/, ": metadata unavailable. Waiting for retry.")
  ).join(" · ");
}

function historyTaskIssueText(value) {
  const remaining = /^(已达到论文上限，)?剩余 (\d+) 篇待处理。?$/.exec(value);
  if (state.language !== "en" || !remaining) return localizedString(value);
  const count = Number(remaining[2]);
  return `${remaining[1] ? "Paper limit reached. " : ""}${formatNumber(count)} ${count === 1 ? "paper" : "papers"} remaining.`;
}

function historyTaskRecord(row) {
  const args = row.args || {};
  const grouped = row.mode === "history_maintenance";
  const steps = Array.isArray(row.steps) && row.steps.length
    ? row.steps
    : (Array.isArray(args.steps) ? args.steps.map((key) => ({ key, state: "pending" })) : []);
  const taskIssue = row.issue && !steps.some((step) => step.issue && (
    row.issue === step.issue || row.issue === `${step.label} · ${step.issue}`
  )) ? historyTaskIssueText(row.issue) : "";
  const taskLabel = grouped ? localeText("历史维护任务", "History maintenance task") : localizedString(row.label || row.mode);
  const fields = [];
  if (grouped) {
    const runMode = args.run_mode === "time_window"
      ? `${args.time_window_start}–${args.time_window_end}`
      : "闲时运行";
    fields.push(["运行方式", runMode]);
    if (typeof args.max_papers_per_step === "number") {
      fields.push(["每步论文上限", args.max_papers_per_step === 0 ? "不限" : formatNumber(args.max_papers_per_step)]);
    }
    if (args.import_scope) fields.push(["导入范围", args.import_scope === "all" ? "HTML、JSON 和关键词" : "旧 HTML 报告"]);
  }
  if (args.target_version) fields.push(["目标模板", args.target_version]);
  const done = steps.filter((step) => step.state === "succeeded").length;
  const stepCount = localeText(`完成 ${done} / ${steps.length} 步`, `${done} of ${steps.length} complete`);
  const liveStep = steps.some((step) => step.state === "running");
  const countSuffix = row.progress_counts ? ` · ${row.progress_counts.current}/${row.progress_counts.total}` : "";
  let phase = liveStep ? "" : (row.progress || "");
  if (steps.length && phase === `${done}/${steps.length}`) phase = "";
  if (countSuffix && phase.endsWith(countSuffix)) phase = phase.slice(0, -countSuffix.length);
  const progress = phase
    ? `<p class="history-record-progress">${escapeHtml(historyTaskProgressText(phase))}</p>`
    : "";
  const progressBar = steps.length ? "" : taskProgressMarkup(
    localeText("当前进度", "Progress"), row.progress_counts, row.state || ""
  );
  const stepsMarkup = steps.length ? `<section>
    <div class="history-record-section-heading"><h3>执行顺序</h3><span>${stepCount}</span></div>
    ${taskProgressMarkup(localeText("子任务完成进度", "Step completion progress"), { current: done, total: steps.length }, row.state, { showCount: false })}
    <ol class="history-record-steps" role="list">${steps.map((step, index) => {
      const stepName = HISTORY_STEP_LABELS[step.key] || step.label || step.key;
      const label = localizedString(stepName);
      const phaseParts = step.progress_phase ? step.progress_phase.split(" · ") : [];
      if (phaseParts[0] === stepName) phaseParts.shift();
      const stepProgress = taskProgressMarkup(localeText(`${label}进度`, `Progress for ${label}`), step.progress_counts, step.state, { always: true });
      return `<li${step.state === "running" ? ' aria-current="step"' : ""}>
        <span class="history-step-number" aria-hidden="true" data-history-state="${escapeAttribute(step.state)}">${index + 1}</span>
        <div>
          <div class="history-record-step"><span>${escapeHtml(label)}</span>
            ${step.state && !(row.state === "queued" && step.state === "pending")
              ? `<span class="history-record-state" data-history-state="${escapeAttribute(step.state)}">${escapeHtml(historyTaskStateLabel(step.state))}</span>`
              : ""}
          </div>
          ${phaseParts.length ? `<p class="history-record-progress">${escapeHtml(historyTaskProgressText(phaseParts.join(" · ")))}</p>` : ""}
          ${stepProgress}
          ${step.issue ? `<p class="history-record-issue">${escapeHtml(historyTaskIssueText(step.issue))}</p>` : ""}
        </div>
      </li>`;
    }).join("")}</ol>
  </section>` : "";
  const paramsMarkup = fields.length ? `<section><h3>任务参数</h3>
    <dl class="history-record-params">${fields.map(([name, value]) =>
      `<div><dt>${name}</dt><dd>${escapeHtml(localizedString(value))}</dd></div>`).join("")}</dl>
  </section>` : "";
  const times = [["开始时间", row.started_at], ["完成时间", row.completed_at]].filter(([, value]) => value);
  const timesMarkup = times.length ? `<dl class="history-record-times">${times.map(([label, value]) =>
    `<div><dt>${label}</dt><dd><time datetime="${escapeAttribute(value)}">${escapeHtml(formatTime(value))}</time></dd></div>`).join("")}</dl>` : "";
  const retry = row.retryable ? `<button class="secondary-button compact-button" type="button" data-history-retry="${escapeAttribute(row.request_id)}">重试</button>` : "";
  return `<summary>
    <span class="history-record-icon">${taskStatusIcon("history")}</span>
    <span class="history-record-title">
      <strong>${escapeHtml(taskLabel)}</strong>
      <span class="history-record-meta">
        ${row.created_at ? `<time class="history-record-date" datetime="${escapeAttribute(row.created_at)}">${escapeHtml(formatTime(row.created_at))}</time>` : ""}
        <span class="history-record-state" data-history-state="${escapeAttribute(row.state)}">${escapeHtml(historyTaskStateLabel(row.state))}</span>
      </span>
    </span>
    <i class="dropdown-chevron" aria-hidden="true"></i>
  </summary>
  <div class="history-record-content">
    ${progress}${progressBar}
    ${stepsMarkup || paramsMarkup ? `<div class="history-record-columns">${stepsMarkup}${paramsMarkup}</div>` : ""}
    ${taskIssue ? `<p class="history-record-issue">${escapeHtml(taskIssue)}</p>` : ""}
    ${timesMarkup || retry ? `<div class="history-record-footer">${timesMarkup}${retry}</div>` : ""}
  </div>`;
}

function renderHistoryTaskRecords(host, rows) {
  const limit = Number(host.dataset.historyLimit || HISTORY_VISIBLE_TASKS);
  const list = $("#history-task-list", host);
  const existing = new Map(Array.from(list.children, (detail) => [detail.dataset.historyTaskId, detail]));
  const newRequest = state.pageData.historyNewRequest;
  const recent = [...rows].sort((left, right) => String(right.created_at || "").localeCompare(String(left.created_at || "")));
  let next = list.firstElementChild;
  for (const row of recent.slice(0, limit)) {
    const detail = existing.get(row.request_id) || document.createElement("details");
    const active = detail.contains(document.activeElement) ? document.activeElement : null;
    const retryFocused = active?.hasAttribute("data-history-retry");
    detail.className = "history-record";
    detail.dataset.historyTaskId = row.request_id;
    if (replaceMarkupIfChanged(detail, historyTaskRecord(row))) {
      applyLocale(detail);
      if (active) ((retryFocused && $("[data-history-retry]", detail)) || $("summary", detail)).focus({ preventScroll: true });
    }
    if (detail !== next) list.insertBefore(detail, next);
    next = detail.nextElementSibling;
    if (row.request_id === newRequest) {
      detail.open = true;
      state.pageData.historyNewRequest = null;
    }
    existing.delete(row.request_id);
  }
  existing.forEach((detail) => detail.remove());
  const entry = $(".history-task-entry", host);
  const isEmpty = recent.length === 0;
  $("[data-history-empty]", entry).hidden = !isEmpty;
  entry.classList.toggle("empty-state", isEmpty);
  $("[data-history-more]", host).hidden = recent.length <= limit;
  host._historyRows = rows;
}

function bindHistoryTaskForm(root) {
  const openButton = $("#history-open-task-form", root);
  const creationCard = $("#history-task-creation", root);
  const form = $("#history-task-form", root);
  const submit = $("#history-create-task", form);
  const visibleWindow = $("#history-time-window", form);
  const limitField = $("#history-paper-limit-field", form);
  const supplementField = $("#history-supplement-field", form);
  const settings = form.elements;
  const stepInputs = new Map($$("[data-history-step]", form).map((input) => [input.dataset.historyStep, input]));
  const disclosures = $$("[data-history-config]", form).map((button) => ({
    button,
    input: stepInputs.get(button.dataset.historyConfig),
    panel: document.getElementById(button.getAttribute("aria-controls")),
  }));
  let submitting = false;

  function showForm(open) {
    creationCard.hidden = !open;
    openButton.setAttribute("aria-expanded", String(open));
  }

  openButton.addEventListener("click", () => showForm(creationCard.hidden));

  function setExpanded(disclosure, expanded) {
    disclosure.panel.hidden = !expanded;
    disclosure.button.setAttribute("aria-expanded", String(expanded));
  }

  for (const disclosure of disclosures) {
    disclosure.button.addEventListener("click", () => setExpanded(disclosure, disclosure.panel.hidden));
  }

  function selectedSteps() {
    return Object.keys(HISTORY_STEP_LABELS).filter((key) => {
      const input = stepInputs.get(key);
      return input.checked && !input.disabled;
    });
  }

  function syncFields() {
    for (const disclosure of disclosures) {
      disclosure.button.disabled = !disclosure.input.checked;
      if (!disclosure.input.checked) setExpanded(disclosure, false);
    }
    settings.import_scope.disabled = !stepInputs.get("legacy_import").checked;
    settings.target_version.disabled = !stepInputs.get("history_html_template_convert").checked;
    supplementField.hidden = stepInputs.get("legacy_supplement").disabled =
      settings.import_scope.disabled || settings.import_scope.value !== "all";
    const steps = selectedSteps();
    limitField.hidden = settings.max_papers_per_step.disabled = !steps.some((step) => HISTORY_LIMIT_STEPS.has(step));
    visibleWindow.hidden = settings.time_window_start.disabled = settings.time_window_end.disabled =
      settings.run_mode.value !== "time_window";
    submit.disabled = submitting || !steps.length;
  }

  form.addEventListener("change", syncFields);
  form.addEventListener("input", (event) => {
    if (event.target.type === "time") settings.time_window_end.setCustomValidity("");
    if (event.target === settings.max_papers_per_step) settings.max_papers_per_step.setCustomValidity("");
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const steps = selectedSteps();
    if (submitting || !steps.length) return;
    const args = { steps, run_mode: settings.run_mode.value };
    if (args.run_mode === "time_window") {
      args.time_window_start = settings.time_window_start.value;
      args.time_window_end = settings.time_window_end.value;
      if (args.time_window_start === args.time_window_end) {
        settings.time_window_end.setCustomValidity(localizedString("开始和结束时间不能相同。"));
        settings.time_window_end.reportValidity();
        return;
      }
    }
    if (!settings.max_papers_per_step.disabled) {
      args.max_papers_per_step = settings.max_papers_per_step.valueAsNumber;
      if (!Number.isSafeInteger(args.max_papers_per_step)) {
        settings.max_papers_per_step.setCustomValidity(localizedString("请输入有效的论文上限。"));
        settings.max_papers_per_step.reportValidity();
        return;
      }
    }
    if (!settings.import_scope.disabled) args.import_scope = settings.import_scope.value;
    if (!settings.target_version.disabled) args.target_version = settings.target_version.value;
    submitting = true;
    syncFields();
    try {
      const result = await api("/api/tasks/history_maintenance", { method: "POST", body: { args } });
      state.pageData.historyNewRequest = result.request_id;
      if (form.isConnected) {
        const focused = document.activeElement;
        const moveFocus = !creationCard.hidden && (creationCard.contains(focused) || focused === document.body);
        form.reset();
        settings.time_window_end.setCustomValidity("");
        settings.max_papers_per_step.setCustomValidity("");
        syncFields();
        $$("select", form).forEach(refreshPrettySelect);
        showForm(false);
        if (moveFocus) openButton.focus({ preventScroll: true });
      }
      toast("历史维护任务已加入队列。", "success");
      await refreshHistoryStatus();
    } catch (error) {
      if (!error.sessionExpired) toast(error.message, "error");
    } finally {
      submitting = false;
      syncFields();
    }
  });
  syncFields();
}

function bindHistoryTaskRecords(host) {
  const retrying = new Set();
  host.addEventListener("click", async (event) => {
    if (event.target.closest("[data-history-more]")) {
      host.dataset.historyLimit = Number(host.dataset.historyLimit || HISTORY_VISIBLE_TASKS) + HISTORY_VISIBLE_TASKS;
      renderHistoryTaskRecords(host, host._historyRows);
      return;
    }
    const button = event.target.closest("[data-history-retry]");
    if (!button) return;
    const requestId = button.dataset.historyRetry;
    if (retrying.has(requestId)) return;
    retrying.add(requestId);
    button.disabled = true;
    try {
      const result = await api(`/api/history/${encodeURIComponent(requestId)}/retry`, { method: "POST", body: {} });
      state.pageData.historyNewRequest = result.request_id;
      toast("历史维护任务已重新加入队列。", "success");
      await refreshHistoryStatus();
    } catch (error) {
      if (!error.sessionExpired) toast(error.message, "error");
    } finally {
      retrying.delete(requestId);
      button.disabled = false;
    }
  });
}

function updateHistoryStatus(root, data) {
  const status = $("#history-status-content", root);
  const results = $("#history-results-content", root);
  const records = $("#history-task-records", root);
  if (!status || !results || !records) return false;
  // Keep editable form nodes and opened task details outside the live status replacement.
  renderHistoryTaskRecords(records, historyTasks(data));
  replaceTaskStatus(status, statusCard(data?.status || {}, { kind: "history", allowStop: false }));
  if (replaceMarkupIfChanged(results, historyResultsMarkup(data))) applyLocale(results);
  return true;
}

async function refreshHistoryStatus() {
  if (state.page !== "history_tasks") return;
  const token = state.renderToken;
  const requestVersion = beginLocalRequest("history-status");
  const root = $("#page-root");
  const isCurrent = () => token === state.renderToken && isCurrentLocalRequest("history-status", requestVersion);
  try {
    const data = await api("/api/history");
    if (!isCurrent() || !updateHistoryStatus(root, data)) return;
    state.pageData.historyTaskActive = historyIsLive(data);
    if (state.pageData.historyTaskActive && state.pageData.historyAutoRefresh !== false) {
      scheduleRefresh("history", refreshHistoryStatus, 5000);
    }
  } catch (error) {
    if (!isAbortError(error) && !error.sessionExpired && isCurrent()) {
      toast(localeText(`历史状态刷新失败：${error.message}`, `History status refresh failed: ${localizedError(error)}`), "error");
      if (state.pageData.historyTaskActive && state.pageData.historyAutoRefresh !== false) {
        scheduleRefresh("history", refreshHistoryStatus, 15000);
      }
    }
  }
}

async function renderHistory(token) {
  const root = $("#page-root");
  const header = pageHeader();
  root.innerHTML = header + loadingSkeleton("正在读取历史维护状态…");
  const data = await api("/api/history");
  if (token !== state.renderToken) return;
  const autoRefresh = state.pageData.historyAutoRefresh !== false;
  state.pageData.historyTaskActive = historyIsLive(data);
  const records = `<div id="history-task-records">
    <div id="history-task-list" class="history-task-list"></div>
    <div class="history-record-more"><button class="secondary-button compact-button" type="button" data-history-more hidden>显示更多</button></div>
    <div class="history-task-actions">
      <div class="history-task-entry empty-state">
        <p data-history-empty>暂无历史维护任务。</p>
        <button id="history-open-task-form" class="add-row-button" type="button" aria-expanded="false" aria-controls="history-task-creation">
          <span aria-hidden="true">＋</span><span>创建历史维护任务</span>
        </button>
      </div>
      <div id="history-task-creation" class="history-task-creation" hidden>${historyTaskForm()}</div>
    </div>
  </div>`;
  const toggle = `<label class="toggle-field"><span>状态自动刷新</span><input id="history-auto-refresh" type="checkbox" ${autoRefresh ? "checked" : ""} /><i aria-hidden="true"></i></label>`;
  const statusMarkup = statusCard(data?.status || {}, { kind: "history", allowStop: false });
  const resultsMarkup = historyResultsMarkup(data);
  root.innerHTML = header
    + section("已创建的任务", records, { className: "history-records-card" })
    + section("状态面板", `<div id="history-status-content" class="task-status-region">${statusMarkup}</div>
      <div id="history-results-content">${resultsMarkup}</div>`, { toggle });
  bindCommon(root);
  bindHistoryTaskForm(root);
  const recordsHost = $("#history-task-records", root);
  bindHistoryTaskRecords(recordsHost);
  renderHistoryTaskRecords(recordsHost, historyTasks(data));
  rememberMarkup($("#history-status-content", root), statusMarkup);
  rememberMarkup($("#history-results-content", root), resultsMarkup);
  $("#history-auto-refresh", root).addEventListener("change", (event) => {
    state.pageData.historyAutoRefresh = event.target.checked;
    if (!event.target.checked) window.clearTimeout(state.timers.get("history"));
    else void refreshHistoryStatus();
  });
  if (state.pageData.historyTaskActive && autoRefresh) scheduleRefresh("history", refreshHistoryStatus, 5000);
}

function healthStatusLabel(status) {
  return String(status || "").toLowerCase() === "succeeded"
    ? localeText("成功", "Succeeded")
    : localeText("失败", "Failed");
}

function diagnosticRunStatusLabel(status) {
  const labels = {
    completed: localeText("已完成", "Completed"),
    failed: localeText("失败", "Failed"),
    interrupted: localeText("已中断", "Interrupted"),
    running: localeText("运行中", "Running"),
  };
  return labels[String(status || "").toLowerCase()] || localeText("未知", "Unknown");
}

function diagnosticTaskKindLabel(kind) {
  const labels = {
    daily: localeText("每日研究", "Daily Research"),
    daily_research: localeText("每日研究", "Daily Research"),
    backfill: localeText("过去日报", "Past Daily Reports"),
    backfill_run: localeText("过去日报", "Past Daily Reports"),
    history_import: localeText("旧历史导入", "Legacy History Import"),
    legacy_history_import: localeText("旧历史导入", "Legacy History Import"),
    history_data_repair: localeText("历史数据补全", "Historical Data Repair"),
    history_omission_scan: localeText("历史遗漏扫描", "Historical Omission Scan"),
    supplement: localeText("补充报告", "Supplement Report"),
    trend_research: localeText("趋势研究", "Trend Research"),
  };
  return labels[String(kind || "").toLowerCase()] || String(kind || "—");
}

function healthFailureDetail(row) {
  if (!row?.last_error) return "—";
  const timestamp = formatTime(row.last_error_at);
  const detail = localizedString(row.last_error);
  return timestamp === "—" ? detail : `${timestamp} · ${detail}`;
}

function healthSuccessRate(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${Math.round(number * 100)}%` : "—";
}

function diagnosticStatusPill(status, label) {
  const normalized = String(status || "").toLowerCase();
  const tone = ["completed", "succeeded"].includes(normalized)
    ? "success"
    : normalized === "running"
      ? "running"
      : ["failed", "error"].includes(normalized)
        ? "danger"
        : "neutral";
  return `<span class="status-pill is-${tone}">${escapeHtml(label)}</span>`;
}

function llmHealthProvider(row) {
  if (!row.auth_mode) return escapeHtml(localeText("历史记录（供应商未知）", "Historical (provider unknown)"));
  const provider = row.auth_mode === "subscription"
    ? localeText("ChatGPT 订阅", "ChatGPT subscription")
    : row.provider_name || row.provider_id || localeText("API 密钥", "API key");
  const status = {
    current: localeText("当前连接", "Current connection"),
    historical: localeText("历史连接", "Historical connection"),
    unattributed: localeText("连接未知", "Connection unknown"),
    unverified: localeText("当前配置不可用", "Current settings unavailable"),
  }[row.connection_status];
  const detail = [status, String(row.connection_fingerprint || "").slice(0, 12)].filter(Boolean).join(" · ");
  return `<span translate="no">${escapeHtml(provider)}</span>${detail ? `<small>${escapeHtml(detail)}</small>` : ""}`;
}

function healthTable(key, kind, rows) {
  if (kind === "llm") return pagedTable(key, [
    { label: "模型", key: "model" },
    { label: localeText("供应商", "Provider"), html: llmHealthProvider },
    { label: "用途", value: (row) => (row.roles || []).map((role) => ({
      cheap: localeText("低成本 LLM", "Low-Cost LLM"), smart: localeText("高性能 LLM", "High-Performance LLM"),
    })[String(role).toLowerCase()] || role).join(" / ") || "—" },
    { label: "最近调用", value: (row) => formatTime(row.last_event_at) },
    { label: "最新状态", html: (row) => diagnosticStatusPill(row.last_status, healthStatusLabel(row.last_status)) },
    { label: "成功/调用", value: (row) => `${formatNumber(row.succeeded_in_window)}/${formatNumber(row.events_in_window)}` },
    { label: "成功率", value: (row) => healthSuccessRate(row.success_rate) },
    { label: "最近失败信息（已脱敏）", value: healthFailureDetail },
  ], rows, { empty: "所选范围内没有 LLM 调用记录。" });
  return pagedTable(key, [
    { label: "来源", value: (row) => localizedString(row.name || row.source) },
    { label: "最近请求", value: (row) => formatTime(row.last_event_at) },
    { label: "最新状态", html: (row) => diagnosticStatusPill(row.last_status, healthStatusLabel(row.last_status)) },
    { label: "最近任务", value: (row) => diagnosticTaskKindLabel(row.last_task_kind) },
    { label: "成功/请求", value: (row) => `${formatNumber(row.succeeded)}/${formatNumber(row.events)}` },
    { label: "成功率", value: (row) => healthSuccessRate(row.success_rate) },
    { label: "最近新增", value: (row) => Number.isInteger(row.last_new_candidates) ? formatNumber(row.last_new_candidates) : "—" },
    { label: "最近失败信息（已脱敏）", value: healthFailureDetail },
  ], rows, { empty: "所选范围内没有数据源请求记录。" });
}

function diagnosticsRangeControl(id, value, { showLabel = true } = {}) {
  // 与“用量统计”一致的分段选择条：点击即切换范围，不再使用下拉框。
  const choices = [["3", "近 3 天"], ["7", "近 7 天"], ["14", "近 14 天"], ["30", "近 30 天"], ["all", "全部"]];
  const buttons = choices.map(([optionValue, label]) => `<button type="button" class="segmented-button ${value === optionValue ? "is-active" : ""}" data-diagnostics-range-value="${optionValue}" aria-pressed="${value === optionValue}">${escapeHtml(label)}</button>`).join("");
  const label = showLabel ? '<span class="range-control-label">查看范围</span>' : "";
  return `<div class="diagnostics-range-control">${label}<div class="segmented-control" role="group" aria-label="查看范围" data-diagnostics-range="${escapeAttribute(id)}">${buttons}</div></div>`;
}

function diagnosticsRanges() {
  return { runs: "7", llm: "7", sources: "7", ...(state.pageData.diagnosticsRanges || {}) };
}

function diagnosticsRunTable(rows, pagination) {
  const columns = [
    { label: "任务", value: (row) => diagnosticTaskKindLabel(row.run_kind) },
    { label: "状态", html: (row) => diagnosticStatusPill(row.status, diagnosticRunStatusLabel(row.status)) },
    { label: "开始时间", value: (row) => formatTime(row.started_at) },
    { label: "完成时间", value: (row) => formatTime(row.completed_at) },
    { label: "论文数", key: "total_papers" },
    { label: "问题摘要", value: (row) => localizedString(row.error_summary || "—") },
  ];
  const empty = "尚无每日研究或过去日报运行记录。";
  if (!pagination) return pagedTable("operational-runs", columns, rows, { empty });
  const { total, offset, limit } = pagination;
  const pager = rows.length ? pagerMarkup({
    size: limit,
    position: pageNumberLabel(Math.floor(offset / limit) + 1, Math.ceil(total / limit)),
    detail: pagerCountLabel(total),
    previous: { attribute: "data-diagnostics-offset", value: Math.max(0, offset - limit), disabled: offset === 0 },
    next: { attribute: "data-diagnostics-offset", value: offset + limit, disabled: offset + rows.length >= total },
  }) : "";
  return tableMarkup(columns, rows, { empty, pager });
}

function diagnosticsPanelMarkup(key, data, days) {
  if (key === "runs") {
    return section("运行诊断", `${diagnosticsRangeControl("diagnostics-range", days, { showLabel: false })}${diagnosticsRunTable(data.runs || [], data.runs_pagination)}`, { icon: "🩺" });
  }
  if (key === "llm") {
    return section("LLM 健康", `${diagnosticsRangeControl("llm-range", days)}<p class="hint-text">统计包含历史维护任务。</p>${healthTable("llm-health", "llm", data.llm || [])}`, { icon: "🧠" });
  }
  return section("数据源健康", `${diagnosticsRangeControl("source-range", days)}<p class="hint-text">统计包含历史维护任务。</p>${healthTable("source-health", "source", data.sources || [])}`, { icon: "🌐" });
}

const DIAGNOSTICS_CONTROLS = { runs: "diagnostics-range", llm: "llm-range", sources: "source-range" };

function diagnosticsRunsPage() {
  return state.pageData.diagnosticsRunsPage || { offset: 0, limit: DEFAULT_PAGE_SIZE };
}

function fetchDiagnosticsSections(days, sections, runPage = diagnosticsRunsPage()) {
  const params = new URLSearchParams({ days });
  sections.forEach((key) => params.append("section", key));
  if (sections.includes("runs")) {
    params.set("run_limit", runPage.limit);
    params.set("run_offset", runPage.offset);
  }
  return api(`/api/diagnostics?${params}`);
}

function bindDiagnosticsPanel(root, key, token, pagination) {
  const refresh = (options) => refreshDiagnosticsPanel($("#page-root"), key, token, options);
  $$(`[data-diagnostics-range="${DIAGNOSTICS_CONTROLS[key]}"] .segmented-button`, root).forEach((button) => {
    button.addEventListener("click", () => {
      void refresh({
        days: button.dataset.diagnosticsRangeValue,
        runPage: { ...diagnosticsRunsPage(), offset: 0 },
      });
    });
  });
  if (!pagination) return;
  bindPageSize(root, (limit) => refresh({ runPage: { offset: 0, limit } }));
  $$("[data-diagnostics-offset]", root).forEach((button) => {
    button.addEventListener("click", () => {
      void refresh({ runPage: { offset: Number(button.dataset.diagnosticsOffset), limit: pagination.limit } });
    });
  });
}

async function refreshDiagnosticsPanel(root, key, token, {
  sharedRequest = null, days = diagnosticsRanges()[key], runPage = diagnosticsRunsPage(),
} = {}) {
  const panel = $(`#diagnostics-${key}-panel`, root);
  if (!panel) return;
  const requestKey = `diagnostics-${key}-panel`;
  const requestVersion = beginLocalRequest(requestKey);
  const isCurrent = () => token === state.renderToken && state.page === "diagnostics"
    && isCurrentLocalRequest(requestKey, requestVersion);
  const hasContent = beginFragmentRefresh(panel, "正在读取运行诊断…");
  try {
    const data = await (sharedRequest || fetchDiagnosticsSections(days, [key], runPage));
    if (!isCurrent()) return;
    state.pageData.diagnosticsRanges = { ...diagnosticsRanges(), [key]: days };
    if (key === "runs" && data.runs_pagination) state.pageData.diagnosticsRunsPage = data.runs_pagination;
    panel.innerHTML = diagnosticsPanelMarkup(key, data, days);
    bindCommon(panel);
    bindDiagnosticsPanel(panel, key, token, data.runs_pagination);
    applyLocale(panel);
  } catch (error) {
    if (!isCurrent() || isAbortError(error)) return;
    if (hasContent) {
      toast(localizedError(error), "error");
      return;
    }
    panel.innerHTML = `<section class="section-card"><p class="error-message">${escapeHtml(localizedError(error))}</p><button type="button" class="secondary-button">重试</button></section>`;
    $("button", panel).addEventListener("click", () => {
      panel.innerHTML = loadingSkeleton("正在读取运行诊断…");
      void refreshDiagnosticsPanel(root, key, token, { days, runPage });
    });
    applyLocale(panel);
  } finally {
    if (isCurrent()) finishFragmentRefresh(panel);
  }
}

async function renderDiagnostics(token) {
  const root = $("#page-root");
  const panels = Object.keys(DIAGNOSTICS_CONTROLS).map((key) => `<div id="diagnostics-${key}-panel">${loadingSkeleton("正在读取运行诊断…")}</div>`);
  root.innerHTML = `${pageHeader()}<div id="diagnostics-content">${panels.join(divider())}</div>`;
  const ranges = diagnosticsRanges();
  // The run table can render while health aggregates are still loading.
  // Health panels with equal ranges share one request.
  const groups = [["runs"], ...(ranges.llm === ranges.sources ? [["llm", "sources"]] : [["llm"], ["sources"]])];
  await Promise.all(groups.flatMap((keys) => {
    const request = fetchDiagnosticsSections(ranges[keys[0]], keys);
    return keys.map((key) => refreshDiagnosticsPanel(root, key, token, { sharedRequest: request }));
  }));
}

function localDateKey(value) {
  const date = value instanceof Date ? value : new Date(value);
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

const ANALYTICS_TOKEN_UNIT_KEY = "adr-modern-token-unit";
const ANALYTICS_TOKEN_SCALES = { k: 1_000, m: 1_000_000 };
let analyticsTokenUnit = readStoredValue(ANALYTICS_TOKEN_UNIT_KEY);
if (!Object.hasOwn(ANALYTICS_TOKEN_SCALES, analyticsTokenUnit)) analyticsTokenUnit = "full";

function formatUsageTokens(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "—";
  if (analyticsTokenUnit === "full") return formatNumber(number);
  const scaled = number / ANALYTICS_TOKEN_SCALES[analyticsTokenUnit];
  const magnitude = Math.abs(scaled);
  const text = magnitude > 0 && magnitude < .01
    ? scaled.toFixed(Math.min(9, 1 - Math.floor(Math.log10(magnitude)))).replace(/0+$/, "")
    : formatNumber(Number(scaled.toFixed(2)));
  return `${text}${analyticsTokenUnit}`;
}

function tokenHeatmap(rows) {
  // Keep the same Monday-to-Sunday calendar layout as Streamlit's activity
  // view.  A simple uninterrupted cell sequence looked compact, but made it
  // much harder to associate a spike with a real weekday or month.
  const values = new Map((rows || []).map((row) => [String(row.date || ""), {
    total: Number(row.total || 0), runs: Number(row.runs || 0),
  }]));
  const today = new Date();
  const firstDay = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 364);
  const start = new Date(firstDay);
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7));
  const weeks = Math.floor((today - start) / 86400000 / 7) + 1;
  let maximum = 0;
  for (let offset = 0; offset < 365; offset += 1) {
    const day = new Date(firstDay.getFullYear(), firstDay.getMonth(), firstDay.getDate() + offset);
    maximum = Math.max(maximum, values.get(localDateKey(day))?.total || 0);
  }
  const levelFor = (total) => {
    if (!total || !maximum) return 0;
    const ratio = total / maximum;
    if (ratio <= .25) return 1;
    if (ratio <= .5) return 2;
    if (ratio <= .75) return 3;
    return 4;
  };
  const weekdayLabels = state.language === "en" ? ["Mon", "", "Wed", "", "Fri", "", "Sun"] : ["周一", "", "周三", "", "周五", "", "周日"];
  const monthCells = [];
  let previousMonth = -1;
  for (let week = 0; week < weeks; week += 1) {
    const weekStart = new Date(start.getFullYear(), start.getMonth(), start.getDate() + week * 7);
    const month = weekStart.getMonth();
    const monthLabel = state.language === "en"
      ? localeFormatters().monthShort.format(weekStart)
      : `${month + 1}月`;
    monthCells.push(`<th>${month !== previousMonth ? monthLabel : ""}</th>`);
    previousMonth = month;
  }
  const calendarRows = weekdayLabels.map((label, weekday) => {
    const cells = [];
    for (let week = 0; week < weeks; week += 1) {
      const day = new Date(start.getFullYear(), start.getMonth(), start.getDate() + week * 7 + weekday);
      const key = localDateKey(day);
      const record = values.get(key) || { total: 0, runs: 0 };
      const title = record.total
        ? (state.language === "en"
          ? `${key} · ${formatUsageTokens(record.total)} tokens · ${formatNumber(record.runs)} run${record.runs === 1 ? "" : "s"}`
          : `${key} · ${formatUsageTokens(record.total)} Token · ${formatNumber(record.runs)} 次运行`)
        : `${key} · ${localeText("暂无用量记录", "No usage recorded")}`;
      cells.push(`<td><i class="heat-cell level-${levelFor(record.total)}" data-chart-tip="${escapeAttribute(title)}" title="${escapeAttribute(title)}"></i></td>`);
    }
    return `<tr><th class="heat-weekday">${label}</th>${cells.join("")}</tr>`;
  }).join("");
  return `<div class="heatmap-wrap"><div class="chart-tooltip" hidden aria-hidden="true"></div><div class="heatmap-calendar" aria-label="${localeText("近一年 Token 使用热力图", "Token usage heatmap for the past year")}"><table><thead><tr><th></th>${monthCells.join("")}</tr></thead><tbody>${calendarRows}</tbody></table></div><div class="heatmap-legend"><span>${localeText("少", "Low")}</span><i class="heat-cell level-0"></i><i class="heat-cell level-1"></i><i class="heat-cell level-2"></i><i class="heat-cell level-3"></i><i class="heat-cell level-4"></i><span>${localeText("多", "High")}</span></div></div>`;
}

function analyticsBucketKey(date, bucket) {
  const day = localDateKey(date);
  if (bucket !== "hour") return day;
  return `${day}T${String(date.getHours()).padStart(2, "0")}`;
}

function analyticsSeriesRows(rows, window) {
  const supplied = (rows || []).filter((row) => row && (row.bucket || row.date));
  if (!supplied.length || window?.bucket === "month") return supplied;
  const bucket = window?.bucket === "hour" ? "hour" : "day";
  const byBucket = new Map(supplied.map((row) => [String(row.bucket || row.date), row]));
  const start = new Date(String(window?.start || ""));
  const end = new Date(String(window?.end || ""));
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || start >= end) {
    return supplied.slice().sort((left, right) => String(left.bucket || left.date).localeCompare(String(right.bucket || right.date)));
  }
  const values = [];
  const cursor = new Date(start);
  if (bucket === "hour") cursor.setMinutes(0, 0, 0);
  else cursor.setHours(0, 0, 0, 0);
  for (let guard = 0; cursor < end && guard < 9000; guard += 1) {
    const key = analyticsBucketKey(cursor, bucket);
    const row = byBucket.get(key) || {};
    values.push({
      bucket: key,
      prompt: Number(row.prompt || 0),
      cached_prompt: Number(row.cached_prompt || 0),
      completion: Number(row.completion || 0),
      total: Number(row.total || 0),
      runs: Number(row.runs || 0),
    });
    if (bucket === "hour") cursor.setHours(cursor.getHours() + 1);
    else cursor.setDate(cursor.getDate() + 1);
  }
  return values;
}

function analyticsBucketLabel(value, bucket) {
  const text = String(value || "");
  if (bucket === "hour") return text.slice(5).replace("T", " ");
  return text.slice(5);
}

function analyticsMonthlyRows(values) {
  // 超过约四个月的日粒度数据按自然月聚合，保证柱状图在近一年范围内依然可读。
  const months = new Map();
  values.forEach((row) => {
    const key = String(row.bucket || "").slice(0, 7);
    if (!key) return;
    const entry = months.get(key) || { bucket: key, prompt: 0, cached_prompt: 0, completion: 0, total: 0, runs: 0 };
    entry.prompt += Number(row.prompt || 0);
    entry.cached_prompt += Number(row.cached_prompt || 0);
    entry.completion += Number(row.completion || 0);
    entry.total += Number(row.total || 0);
    entry.runs += Number(row.runs || 0);
    months.set(key, entry);
  });
  return Array.from(months.values()).sort((left, right) => left.bucket.localeCompare(right.bucket));
}

function tokenTrendChart(rows, window) {
  const values = analyticsSeriesRows(rows, window);
  if (!values.length) return '<p class="empty-state">所选范围内没有 Token 使用记录。</p>';
  const bucketType = window?.bucket || "day";
  const groupByMonth = bucketType === "day" && values.length > 120;
  const series = groupByMonth ? analyticsMonthlyRows(values) : values;
  const monthly = bucketType === "month" || groupByMonth;
  const labelFor = (bucket) => monthly ? String(bucket || "") : analyticsBucketLabel(bucket, bucketType);
  const seriesKeys = ["prompt", "cached_prompt", "completion"];
  const componentLabel = (key) => key === "prompt"
    ? localeText("普通输入", "Non-cached input")
    : key === "cached_prompt"
      ? localeText("缓存输入", "Cached input")
      : localeText("输出", "Output");
  const width = 840; const height = 220;
  const stackTotal = (row) => Number(row.prompt || 0) + Number(row.cached_prompt || 0) + Number(row.completion || 0);
  const rawMax = Math.max(0, ...series.map(stackTotal));
  const niceCeiling = (value) => {
    if (value <= 0) return 1;
    const exponent = Math.floor(Math.log10(value));
    const scale = 10 ** exponent;
    const normalized = value / scale;
    const step = [1, 2, 5, 10].find((item) => normalized <= item) || 10;
    return step * scale;
  };
  const maximum = niceCeiling(rawMax * 1.05);
  const band = width / series.length;
  const barWidth = Math.min(band * .62, 46);
  const x = (index) => band * (index + .5);
  const y = (value) => height * (1 - value / maximum);
  const unit = state.language === "en" ? "tokens" : "Token";
  const bars = series.map((row, index) => {
    const total = stackTotal(row);
    let accumulated = 0;
    const segments = seriesKeys.map((key) => {
      const value = Number(row[key] || 0);
      if (value <= 0) return "";
      const segmentTop = y(accumulated + value);
      const segmentHeight = y(accumulated) - segmentTop;
      accumulated += value;
      const title = `${labelFor(row.bucket)} · ${componentLabel(key)} ${formatUsageTokens(value)} ${unit} · ${localeText("合计", "Total")} ${formatUsageTokens(total)}`;
      return `<rect class="trend-bar ${key}" x="${(x(index) - barWidth / 2).toFixed(1)}" y="${segmentTop.toFixed(1)}" width="${barWidth.toFixed(1)}" height="${Math.max(segmentHeight, 0).toFixed(1)}"><title>${escapeHtml(title)}</title></rect>`;
    }).join("");
    const columnTip = total > 0
      ? `${labelFor(row.bucket)} · ${localeText("合计", "Total")} ${formatUsageTokens(total)} ${unit}\n${componentLabel("prompt")} ${formatUsageTokens(row.prompt)} · ${componentLabel("cached_prompt")} ${formatUsageTokens(row.cached_prompt)} · ${componentLabel("completion")} ${formatUsageTokens(row.completion)}`
      : `${labelFor(row.bucket)} · ${localeText("暂无用量记录", "No usage recorded")}`;
    const hitX = (index * band).toFixed(1);
    const hitRect = `<rect class="trend-hit" x="${hitX}" y="0" width="${band.toFixed(1)}" height="${height}" data-chart-tip="${escapeAttribute(columnTip)}"></rect>`;
    if (segments) {
      // Clip only the outside top corners; stacked segments keep their exact
      // heights and square joins, including a very short top segment.
      const left = x(index) - barWidth / 2;
      const right = left + barWidth;
      const top = y(total);
      const radius = Math.min(3, barWidth / 2, (height - top) / 2);
      const outline = `M${left},${height}V${top + radius}Q${left},${top} ${left + radius},${top}H${right - radius}Q${right},${top} ${right},${top + radius}V${height}Z`;
      return `<g class="trend-bar-group" data-chart-tip="${escapeAttribute(columnTip)}"><defs><clipPath id="trend-column-${index}"><path d="${outline}" /></clipPath></defs>${hitRect}<g clip-path="url(#trend-column-${index})">${segments}</g></g>`;
    }
    return `<g class="trend-bar-group" data-chart-tip="${escapeAttribute(columnTip)}">${hitRect}<rect class="trend-bar prompt" x="${(x(index) - barWidth / 2).toFixed(1)}" y="${(y(0) - 1).toFixed(1)}" width="${barWidth.toFixed(1)}" height="1" opacity="0"><title>${escapeHtml(`${labelFor(row.bucket)} · ${localeText("暂无用量记录", "No usage recorded")}`)}</title></rect></g>`;
  }).join("");
  const ticks = Array.from({ length: 5 }, (_, index) => maximum * index / 4);
  const grid = ticks.map((value) => `<line x1="0" x2="${width}" y1="${y(value).toFixed(1)}" y2="${y(value).toFixed(1)}"/>`).join("");
  const tickLabels = ticks.slice().reverse().map((value) => `<span>${escapeHtml(formatUsageTokens(value))}</span>`).join("");
  const labelCount = series.length <= 7 ? series.length : Math.min(6, series.length);
  const labels = Array.from({ length: labelCount }, (_, index) => labelCount === 1 ? 0 : Math.round(index * (series.length - 1) / (labelCount - 1)));
  const labelText = labels.map((index) => `<span style="--label-position:${(x(index) / width * 100).toFixed(2)}%">${escapeHtml(labelFor(series[index].bucket))}</span>`).join("");
  const legendMarkup = seriesKeys.map((key) => `<span><i class="${key}" aria-hidden="true"></i>${escapeHtml(componentLabel(key))}</span>`).join("");
  // Only the plotted shapes scale. HTML labels retain their font size and
  // the legend wraps naturally in both languages on a narrow screen.
  const labelEdge = monthly ? 26 : bucketType === "hour" ? 30 : 19;
  return `<div class="trend-chart"><div class="trend-legend">${legendMarkup}</div><div class="trend-plot" style="--label-edge:${labelEdge}px"><div class="chart-tooltip" hidden aria-hidden="true"></div><div class="trend-y-labels">${tickLabels}</div><svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" role="img" aria-label="${escapeAttribute(localeText("Token 使用量柱状图", "Token usage bar chart"))}"><g class="trend-grid">${grid}</g><g class="trend-bars">${bars}</g></svg><div class="trend-labels">${labelText}</div></div></div>`;
}

function analyticsRangeControl(values) {
  const choices = [
    ["24h", "24 小时内"], ["today", "当天"], ["3d", "3 天"],
    ["7d", "7 天"], ["14d", "14 天"], ["30d", "30 天"], ["1y", "近一年"],
    ["all", "全部"], ["custom", "自定义时间段"],
  ];
  const ranges = choices.map(([value, label]) => `<button type="button" class="segmented-button ${values.range === value ? "is-active" : ""}" data-analytics-range="${value}" aria-pressed="${values.range === value}">${label}</button>`).join("");
  const units = [["full", localeText("完整", "Full")], ["k", "k"], ["m", "m"]].map(([value, label]) =>
    `<button type="button" class="segmented-button ${analyticsTokenUnit === value ? "is-active" : ""}" data-analytics-unit="${value}" aria-pressed="${analyticsTokenUnit === value}">${label}</button>`).join("");
  return `<div class="analytics-range-control"><div class="analytics-control-bar"><div class="segmented-control analytics-ranges" role="group" aria-label="时间段">${ranges}</div><div class="segmented-control analytics-token-units" role="group" aria-label="${localeText("Token 显示单位", "Token display unit")}">${units}</div></div>${values.range === "custom" ? `<div class="form-grid two analytics-custom-range"><label class="form-field"><span>开始日期</span><input id="analytics-from" type="date" value="${escapeAttribute(values.date_from)}" /></label><label class="form-field"><span>结束日期</span><input id="analytics-to" type="date" value="${escapeAttribute(values.date_to)}" /></label></div><div class="action-row analytics-custom-action"><button id="analytics-custom-apply" type="button" class="secondary-button">应用时间段</button></div>` : ""}</div>`;
}

function usageSummaryTable(summary) {
  const prompt = Number(summary.prompt || 0);
  const cached = Number(summary.cached_prompt || 0);
  const totalInput = prompt + cached;
  const cacheRate = totalInput > 0 ? formatPercent(cached / totalInput) : "";
  const cards = [
    { label: localeText("普通输入 Token", "Non-cached input tokens"), value: formatUsageTokens(summary.prompt), tone: "prompt" },
    { label: localeText("缓存输入 Token", "Cached input tokens"), value: formatUsageTokens(summary.cached_prompt), tone: "cached", badge: cacheRate },
    { label: localeText("输出 Token", "Output tokens"), value: formatUsageTokens(summary.completion), tone: "completion" },
    { label: localeText("合计 Token", "Total tokens"), value: formatUsageTokens(summary.total), tone: "total" },
    { label: localeText("涉及运行", "Runs"), value: formatNumber(summary.runs), tone: "runs" },
  ];
  return `<div class="usage-summary-grid">${cards.map((item) => `<article class="usage-kpi-card is-${item.tone}"><p>${escapeHtml(item.label)}</p><div class="usage-kpi-value"><strong>${escapeHtml(item.value)}</strong>${item.badge ? `<span class="usage-kpi-ratio">${escapeHtml(item.badge)}</span>` : ""}</div></article>`).join("")}</div>`;
}

function bindAnalyticsTooltips(host) {
  $$(".trend-plot, .heatmap-wrap", host).forEach((container) => {
    if (container.dataset.tipBound === "1") return;
    container.dataset.tipBound = "1";
    const tooltip = $(".chart-tooltip", container);
    if (!tooltip) return;
    const hide = () => { tooltip.hidden = true; };
    const show = (target) => {
      const text = target?.dataset?.chartTip;
      if (!text) return hide();
      const lines = text.split("\n");
      tooltip.replaceChildren();
      lines.forEach((line, index) => {
        const row = document.createElement(index === 0 ? "strong" : "span");
        row.textContent = line;
        tooltip.appendChild(row);
      });
      tooltip.hidden = false;
      const box = container.getBoundingClientRect();
      const rect = target.getBoundingClientRect();
      const tipBox = tooltip.getBoundingClientRect();
      const center = rect.left - box.left + rect.width / 2;
      const clampedX = Math.max(tipBox.width / 2 + 4, Math.min(box.width - tipBox.width / 2 - 4, center));
      const top = container.classList.contains("heatmap-wrap")
        ? Math.max(4, rect.top - box.top - tipBox.height - 8)
        : 6;
      tooltip.style.left = `${clampedX}px`;
      tooltip.style.top = `${top}px`;
    };
    container.addEventListener("pointerover", (event) => {
      const target = event.target?.closest?.("[data-chart-tip]");
      if (target && container.contains(target)) show(target);
    });
    container.addEventListener("pointerleave", hide);
  });
}

function analyticsFragments(data) {
  const summary = data.summary || { prompt: 0, cached_prompt: 0, completion: 0, total: 0, runs: 0 };
  const hasUsage = Boolean(data.available && ((data.series || []).length || Number(summary.runs) > 0));
  const usage = hasUsage
    ? usageSummaryTable(summary)
    : '<p class="empty-state">所选时间段内暂无用量数据。</p>';
  const trend = hasUsage
    ? tokenTrendChart(data.series || [], data.window || {})
    : '<p class="empty-state">所选时间段内没有可绘制的 Token 使用趋势。</p>';
  const heatmap = (data.heatmap_daily || []).length
    ? tokenHeatmap(data.heatmap_daily || [])
    : '<p class="report-empty-state">暂无历史 Token 使用记录。</p>';
  const modelTable = pagedTable("analytics-models", [
    { label: localeText("模型", "Model"), key: "model" },
    { label: localeText("普通输入 Token", "Non-cached input tokens"), value: (row) => formatUsageTokens(row.prompt) },
    { label: localeText("缓存输入 Token", "Cached input tokens"), value: (row) => formatUsageTokens(row.cached_prompt) },
    { label: localeText("输出 Token", "Output tokens"), value: (row) => formatUsageTokens(row.completion) },
    { label: localeText("总 Token", "Total tokens"), value: (row) => formatUsageTokens(row.total) },
  ], data.models || [], { empty: localeText("所选时间段内暂无模型使用记录。", "No model usage records in the selected range.") });
  return {
    heatmap,
    summary: usage,
    trend,
    models: modelTable,
  };
}

function analyticsMarkup(fragments, controls) {
  const importAction = can("configure") ? `<div class="analytics-history-import"><button id="analytics-import-history" type="button" class="secondary-button">${localeText("导入历史报告 Token 用量", "Import Historical Report Token Usage")}</button></div>` : "";
  return `<section class="section-card analytics-statistics-card"><div id="analytics-heatmap">${fragments.heatmap}</div><div class="analytics-statistics-block"><div id="analytics-controls">${controls}</div><div id="analytics-summary">${fragments.summary}</div></div><div id="analytics-trend" class="analytics-statistics-block trend-chart-block">${fragments.trend}</div><div id="analytics-models" class="analytics-statistics-block">${fragments.models}</div>${importAction}</section>`;
}

function updateAnalyticsFragments(host, fragments) {
  const changed = Object.keys(fragments).filter((key) => replaceMarkupIfChanged($(`#analytics-${key}`, host), fragments[key]));
  if (changed.includes("models")) bindPagers($("#analytics-models", host));
  if (changed.includes("heatmap") || changed.includes("trend")) bindAnalyticsTooltips(host);
  changed.forEach((key) => applyLocale($(`#analytics-${key}`, host)));
}

function historicalTokenImportMessage(result) {
  const imported = Number(result?.imported || 0);
  const updated = Number(result?.updated || 0);
  const alreadyRecorded = Number(result?.already_recorded || 0);
  const unchanged = Number(result?.unchanged || 0);
  const conflicted = Number(result?.conflicted || 0);
  const unreadable = Number(result?.unreadable || 0);
  const applied = imported + updated;
  const issues = conflicted + unreadable;
  if (state.language === "en") {
    if (!applied && !issues) {
      return alreadyRecorded || unchanged
        ? "Historical report usage is already recorded."
        : "No historical report usage is available to import.";
    }
    const parts = [];
    if (imported) parts.push(`Imported ${imported} historical report${imported === 1 ? "" : "s"}`);
    if (updated) parts.push(`Updated ${updated} historical report${updated === 1 ? "" : "s"}`);
    if (issues) parts.push(`${issues} report${issues === 1 ? " needs" : "s need"} review`);
    return `${parts.join("; ")}.`;
  }
  if (!applied && !issues) {
    return alreadyRecorded || unchanged ? "历史报告用量已记录。" : "没有可导入的历史报告用量。";
  }
  const parts = [];
  if (imported) parts.push(`已导入 ${imported} 份`);
  if (updated) parts.push(`已更新 ${updated} 份`);
  if (issues) parts.push(`${issues} 份报告需要检查`);
  return `${parts.join("；")}历史报告用量。`;
}

function bindAnalyticsControls(host, root, token, values) {
  $$('[data-analytics-range]', host).forEach((button) => button.addEventListener("click", () => {
    state.pageData.analytics = { ...values, range: button.dataset.analyticsRange };
    runLocalRefresh(refreshAnalyticsContent(root, token));
  }));
  $("#analytics-custom-apply", host)?.addEventListener("click", () => {
    const dateFrom = $("#analytics-from", host).value;
    const dateTo = $("#analytics-to", host).value;
    if (!dateFrom || !dateTo || dateFrom > dateTo) {
      toast("请填写有效的开始和结束日期。", "error");
      return;
    }
    state.pageData.analytics = { ...values, date_from: dateFrom, date_to: dateTo };
    runLocalRefresh(refreshAnalyticsContent(root, token));
  });
  $("#analytics-import-history", host)?.addEventListener("click", async (buttonEvent) => {
    const button = buttonEvent.currentTarget;
    if (button.disabled) return;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = localeText("正在导入…", "Importing…");
    try {
      const result = await api("/api/analytics/import-history", { method: "POST", body: {} });
      if (token !== state.renderToken || state.page !== "analytics") return;
      const applied = Number(result.imported || 0) + Number(result.updated || 0);
      const issues = Number(result.conflicted || 0) + Number(result.unreadable || 0);
      toast(historicalTokenImportMessage(result), issues && !applied ? "error" : "success");
      await refreshAnalyticsContent(root, token);
    } catch (error) {
      if (!isAbortError(error)) toast(localizedError(error), "error");
    } finally {
      if (token === state.renderToken && state.page === "analytics") {
        button.disabled = false;
        button.textContent = label;
      }
    }
  });
}

async function refreshAnalyticsContent(root = $("#page-root"), token = state.renderToken) {
  const host = $("#analytics-content", root);
  if (!host) return;
  host.classList.add("refresh-region");
  const requestVersion = beginLocalRequest("analytics-content");
  const hasRenderedContent = Boolean($(".analytics-statistics-card", host));
  const fallback = { range: "7d", date_from: relativeLocalDateKey(-6), date_to: relativeLocalDateKey(0) };
  const values = { ...fallback, ...(state.pageData.analytics || {}) };
  const params = new URLSearchParams({ range: values.range });
  if (values.range === "custom") {
    params.set("date_from", values.date_from);
    params.set("date_to", values.date_to);
  }
  if (hasRenderedContent) {
    host.classList.add("is-refreshing");
    host.setAttribute("aria-busy", "true");
    $$('[data-analytics-range], #analytics-custom-apply, #analytics-import-history', host).forEach((button) => { button.disabled = true; });
  } else {
    host.innerHTML = loadingSkeleton("正在读取 Token 使用记录…", "chart");
    applyLocale(host);
  }
  try {
    const data = await api(`/api/analytics?${params.toString()}`);
    if (token !== state.renderToken || state.page !== "analytics" || !isCurrentLocalRequest("analytics-content", requestVersion)) return;
    const fragments = analyticsFragments(data);
    const controls = analyticsRangeControl(values);
    if (!hasRenderedContent) {
      host.innerHTML = analyticsMarkup(fragments, controls);
      bindCommon(host);
      bindAnalyticsControls(host, root, token, values);
      bindAnalyticsTooltips(host);
      Object.keys(fragments).forEach((key) => rememberMarkup($(`#analytics-${key}`, host), fragments[key]));
      rememberMarkup($("#analytics-controls", host), controls);
      applyLocale(host);
    } else {
      const region = $("#analytics-controls", host);
      if (replaceMarkupIfChanged(region, controls)) {
        bindAnalyticsControls(region, root, token, values);
        applyLocale(region);
      }
      updateAnalyticsFragments(host, fragments);
    }
    const region = $("#analytics-controls", host);
    region.onclick = (event) => {
      const button = event.target.closest("[data-analytics-unit]");
      if (!button || button.dataset.analyticsUnit === analyticsTokenUnit) return;
      analyticsTokenUnit = button.dataset.analyticsUnit;
      writeStoredValue(ANALYTICS_TOKEN_UNIT_KEY, analyticsTokenUnit);
      $$("[data-analytics-unit]", region).forEach((option) => {
        const on = option === button;
        option.classList.toggle("is-active", on);
        option.setAttribute("aria-pressed", String(on));
      });
      rememberMarkup(region, analyticsRangeControl(values));
      updateAnalyticsFragments(host, analyticsFragments(data));
    };
  } finally {
    if (token === state.renderToken && state.page === "analytics" && isCurrentLocalRequest("analytics-content", requestVersion)) {
      host.classList.remove("is-refreshing");
      host.removeAttribute("aria-busy");
      $$('[data-analytics-range], #analytics-custom-apply, #analytics-import-history', host).forEach((button) => { button.disabled = false; });
    }
  }
}

async function renderAnalytics(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="analytics-content">${loadingSkeleton("正在读取 Token 使用记录…", "chart")}</div>`;
  await refreshAnalyticsContent(root, token);
}

function logLabel(item) {
  return `${item.name}  [${formatTime(item.modified_at)}  ${Math.round(Number(item.size_bytes) / 1024)} KB]`;
}

const LOG_TERMINAL_ICONS = Object.freeze({
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"></circle><path d="m20 20-3.5-3.5"></path></svg>',
  copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>',
  refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 0 1 15.74-5.96L21 8m0-5v5h-5M21 12a9 9 0 0 1-15.74 5.96L3 16m0 5v-5h5"></path></svg>',
  bottom: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M5 21h14"></path></svg>',
  close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"></path></svg>',
});

const LOG_DIRECTORY_PAGE_SIZE = 40;

function logWorkspaceMarkup() {
  const titles = {
    system: localeText("系统日志", "System Logs"),
    run: localeText("运行日志", "Run Logs"),
    other: localeText("其他日志", "Other Logs"),
  };
  const filterLabel = localeText("按文件名前缀筛选", "Filter by filename prefix");
  const prev = localeText("上一页", "Previous page");
  const next = localeText("下一页", "Next page");
  const categories = Object.entries(titles).map(([category, title]) => {
    const filterId = `log-${category}-kinds`;
    const heading = category === "system"
      ? `<span class="log-selector-heading">${escapeHtml(title)}</span>`
      : `<button type="button" class="log-selector-heading log-category-toggle" data-log-category-toggle aria-controls="${filterId}" aria-expanded="false">${escapeHtml(title)}<i class="dropdown-chevron" aria-hidden="true"></i></button>
        <div id="${filterId}" class="segmented-control log-directory-filters" data-log-kind-filters role="group" aria-label="${escapeAttribute(filterLabel)}" hidden></div>`;
    return `<div class="log-select-field" data-log-category="${category}">
      ${heading}
      <div data-log-options></div>
      <div class="log-directory-page" data-log-page-footer hidden>
        <span class="log-directory-status" role="status" data-log-page-status hidden></span>
        <button type="button" class="secondary-button compact-button" data-log-page-retry hidden>${localeText("重试", "Retry")}</button>
        <div class="pager-arrows" data-log-page-arrows hidden>
          <button type="button" class="pager-arrow" data-log-page-prev aria-label="${escapeAttribute(prev)}" title="${escapeAttribute(prev)}">${NAVIGATION_ARROWS.previous}</button>
          <button type="button" class="pager-arrow" data-log-page-next aria-label="${escapeAttribute(next)}" title="${escapeAttribute(next)}">${NAVIGATION_ARROWS.next}</button>
        </div>
      </div>
    </div>`;
  }).join("");
  return `<section class="section-card log-selector-card"><div class="log-selector-grid">${categories}</div></section><div id="log-content-region"></div>`;
}

function selectedLogForField(field) {
  const selected = state.pageData.selectedLog;
  const kind = field.logPage?.kind;
  return selected?.category === field.dataset.logCategory && (!kind || selected.kind === kind) ? selected : null;
}

function updateLogSelectorSelection(root) {
  $$('[data-log-category]', root).forEach((field) => {
    const selected = selectedLogForField(field);
    const readingHere = state.pageData.selectedLog?.category === field.dataset.logCategory;
    field.classList.toggle("is-selected", readingHere && !state.pageData.logClosed);
    const picker = $(".scroll-select", field);
    if (!picker) return;
    $("summary > span, .scroll-select.is-empty > span", field).textContent = selected ? logLabel(selected) : "—";
    if (picker.matches("[data-scroll-select]")) {
      picker.dataset.selectedId = selected?.id || "";
      $$('[data-log-select-option]', picker).forEach((option) => {
        const chosen = option.dataset.logId === picker.dataset.selectedId;
        option.setAttribute("aria-selected", String(chosen));
        option.classList.toggle("is-selected", chosen);
      });
    }
  });
}

async function loadSelectedLog(root, item, token) {
  const host = $("#log-content-region", root);
  if (!host) return;
  const requestVersion = beginLocalRequest("log-content");
  host.logRequest?.abort();
  if (!item || state.pageData.logClosed) {
    updateLogSelectorSelection(root);
    host.logRequest = null;
    host.replaceChildren();
    return;
  }
  const request = new AbortController();
  const selected = item.id;
  host.logRequest = request;
  const isCurrent = () => !request.signal.aborted && host.isConnected && token === state.renderToken && state.page === "logs"
    && state.pageData.selectedLog?.id === selected && isCurrentLocalRequest("log-content", requestVersion);
  state.pageRequestController?.signal.addEventListener("abort", () => request.abort(), { once: true, signal: request.signal });
  const showLogError = (error) => {
    if (!isCurrent() || isAbortError(error) || error.sessionExpired) return;
    const message = error.status === 409
      ? localeText("日志已更改，请重新读取。", "The log changed. Reload it to continue.") : localizedError(error);
    request.abort();
    host.logRequest = null;
    host.innerHTML = `<section class="section-card"><p class="error-message">${escapeHtml(message)}</p><div class="action-row"><button type="button" class="secondary-button compact-button">重试</button></div></section>`;
    $("button", host)?.addEventListener("click", () => loadSelectedLog(root, item, token));
    applyLocale(host);
  };
  host.innerHTML = loadingSkeleton("正在读取日志内容…", "log");
  applyLocale(host);
  const url = `/api/logs/${encodeURIComponent(selected)}`;
  try {
    const [file, { mountLogViewer }] = await Promise.all([
      api(`${url}?view=chunk`, { signal: request.signal }),
      import(`/assets/log-viewer.js${frontendAssetQuery}`),
    ]);
    if (!isCurrent()) return;
    const fileInfo = `<strong>${escapeHtml(item.name)}</strong> · ${Math.round(Number(item.size_bytes) / 1024)} KB · ${localeText("修改时间：", "Modified: ")}${escapeHtml(formatTime(item.modified_at))}`;
    const actionButtons = [
      ["log-copy", LOG_TERMINAL_ICONS.copy, localeText("复制", "Copy")],
      ["log-refresh-latest", LOG_TERMINAL_ICONS.refresh, localeText("刷新最新日志", "Refresh latest log")],
      ["log-scroll-bottom", LOG_TERMINAL_ICONS.bottom, localeText("滚动到底部", "Scroll to bottom")],
      ["log-close", LOG_TERMINAL_ICONS.close, localeText("关闭", "Close")],
    ].map(([id, icon, label]) => {
      const name = escapeAttribute(label);
      return `<button id="${id}" type="button" class="log-term-btn" aria-label="${name}" title="${name}">${icon}</button>`;
    }).join("");
    host.innerHTML = `<section class="log-content log-terminal"><div class="log-terminal-bar"><div class="log-terminal-title"><span class="log-terminal-dot" aria-hidden="true"></span><p class="report-file-info">${fileInfo}</p></div><div class="log-level-filters" role="group" aria-label="${escapeAttribute(localeText("日志级别筛选", "Filter log level"))}"><button type="button" class="log-filter-btn is-active" data-log-level="ALL" aria-pressed="true">${localeText("全部", "All")}</button><button type="button" class="log-filter-btn" data-log-level="INFO" aria-pressed="false" translate="no">INFO</button><button type="button" class="log-filter-btn" data-log-level="WARN" aria-pressed="false" translate="no">WARN</button><button type="button" class="log-filter-btn" data-log-level="ERROR" aria-pressed="false" translate="no">ERROR</button></div></div><div class="log-terminal-filterbar"><label class="log-search-box">${LOG_TERMINAL_ICONS.search}<input id="log-filter-query" class="log-filter-input" type="search" placeholder="${escapeAttribute(localeText("筛选日志关键词…", "Filter log lines…"))}" aria-label="${escapeAttribute(localeText("筛选日志", "Filter logs"))}" /></label><div class="action-row">${actionButtons}</div></div><pre class="log-viewer" tabindex="0" translate="no" aria-label="${localeText("日志内容", "Log content")}"></pre><p class="log-filter-empty" hidden>${escapeHtml(localeText("没有匹配该条件的日志行", "No log lines match the current filter."))}</p><textarea class="log-copy-fallback" rows="5" readonly spellcheck="false" translate="no" aria-label="${escapeAttribute(localeText("手动复制日志", "Copy log manually"))}" hidden></textarea></section>`;
    mountLogViewer(host, file, {
      url,
      signal: request.signal,
      readChunk: (params, signal) => api(`${url}?${new URLSearchParams({ view: "chunk", version: file.version, ...params })}`, { signal }),
      onCopy: async (text, hasCurrentFilter) => {
        const canCopy = () => isCurrent() && hasCurrentFilter();
        const copied = await writeClipboardText(text, canCopy);
        if (!canCopy()) return;
        const fallback = $(".log-copy-fallback", host);
        fallback.hidden = copied;
        fallback.value = copied ? "" : text;
        if (copied) {
          toast(localeText("日志已复制。", "Log copied."));
        } else {
          selectCopyText(fallback);
          toast(localeText("已选中文本，请手动复制。", "Text selected. Copy it manually."), "error");
        }
      },
      onError: (error) => {
        if (!isCurrent() || error?.sessionExpired || (error?.status === 401 && handleSessionExpired())) return;
        showLogError(error?.message ? error : new Error(localeText("无法处理日志，请重试。", "Could not process the log. Please retry.")));
      },
    });
    $("#log-refresh-latest", host)?.addEventListener("click", () => runLocalRefresh(refreshLogsWorkspace(root, token, { latest: true })));
    $("#log-close", host)?.addEventListener("click", () => {
      state.pageData.logClosed = true;
      loadSelectedLog(root, item, token);
    });
    applyLocale(host);
  } catch (error) {
    showLogError(error);
  }
}

function bindLogCategory(field, initialPage, workspaceSignal) {
  const category = field.dataset.logCategory;
  const filters = $("[data-log-kind-filters]", field);
  const options = $("[data-log-options]", field);
  const footer = $("[data-log-page-footer]", field);
  const status = $("[data-log-page-status]", field);
  const arrows = $("[data-log-page-arrows]", field);
  const prev = $("[data-log-page-prev]", field);
  const next = $("[data-log-page-next]", field);
  const retry = $("[data-log-page-retry]", field);
  const logViews = state.pageData.logDirectoryViews ||= {};
  const view = logViews[category] ||= { kind: "", offset: 0 };
  let controller;
  const render = (page, kind = view.kind) => {
    field.logPage = { ...page, kind };
    const selected = selectedLogForField(field);
    options.innerHTML = scrollSelect({
      id: `log-${category}-select`, rows: page.items, selected: selected?.id, selectedItem: selected,
      label: logLabel, placeholder: selected ? logLabel(selected) : "—",
      optionAttribute: "data-log-select-option", valueAttribute: "data-log-id",
    });
    bindScrollSelects(field);
    const readingHere = state.pageData.selectedLog?.category === category;
    field.classList.toggle("is-selected", readingHere && !state.pageData.logClosed);
    const end = page.offset + page.items.length;
    status.textContent = page.total ? "" : localeText("没有日志文件", "No log files");
    status.hidden = Boolean(page.total);
    arrows.hidden = page.offset === 0 && end >= page.total;
    prev.disabled = page.offset <= 0;
    next.disabled = end >= page.total;
    retry.hidden = true;
    footer.hidden = status.hidden && arrows.hidden;
  };
  const load = async (offset) => {
    controller?.abort();
    controller = new AbortController();
    const signal = AbortSignal.any([workspaceSignal, controller.signal]);
    view.offset = offset;
    const query = new URLSearchParams({ category, offset, limit: LOG_DIRECTORY_PAGE_SIZE });
    if (view.kind) query.set("kind", view.kind);
    if (field.logPage.snapshot) query.set("snapshot", field.logPage.snapshot);
    field.setAttribute("aria-busy", "true");
    options.inert = true;
    status.hidden = true;
    prev.disabled = true;
    next.disabled = true;
    retry.hidden = true;
    footer.hidden = arrows.hidden;
    try {
      const page = await api(`/api/logs?${query}`, { signal });
      if (signal.aborted) return;
      if (page.snapshot_reset) {
        toast(localeText("日志目录已刷新，已返回第一页。", "The log directory was refreshed. Returned to the first page."));
      } else if (offset > 0 && offset >= page.total) {
        return load(Math.max(0, Math.floor((page.total - 1) / page.limit) * page.limit));
      }
      view.offset = page.offset;
      render(page);
    } catch (error) {
      if (isAbortError(error) || error.sessionExpired || signal.aborted) return;
      status.textContent = localizedError(error);
      status.hidden = false;
      retry.hidden = false;
      footer.hidden = false;
    } finally {
      if (!signal.aborted) {
        field.removeAttribute("aria-busy");
        options.inert = field.logPage.kind !== view.kind;
      }
    }
  };
  if (filters) {
    const toggle = $("[data-log-category-toggle]", field);
    const showFilters = (expanded) => {
      view.expanded = expanded;
      filters.hidden = !expanded;
      toggle.setAttribute("aria-expanded", String(expanded));
    };
    showFilters(Boolean(view.expanded));
    toggle.addEventListener("click", () => showFilters(filters.hidden));
    filters.innerHTML = [{ id: "", label: "全部" }, ...initialPage.kinds].map(({ id, label }) => {
      const active = id === view.kind;
      return `<button type="button" class="segmented-button${active ? " is-active" : ""}" data-log-kind="${escapeAttribute(id)}" aria-pressed="${active}">${escapeHtml(localizedString(label))}</button>`;
    }).join("");
    filters.addEventListener("click", (event) => {
      const button = event.target.closest?.("[data-log-kind]");
      if (!button || button.dataset.logKind === view.kind) return;
      view.kind = button.dataset.logKind;
      $$("[data-log-kind]", filters).forEach((option) => {
        const active = option === button;
        option.classList.toggle("is-active", active);
        option.setAttribute("aria-pressed", String(active));
      });
      void load(0);
    });
  }
  prev.addEventListener("click", () => { void load(Math.max(0, field.logPage.offset - field.logPage.limit)); });
  next.addEventListener("click", () => { void load(field.logPage.offset + field.logPage.limit); });
  retry.addEventListener("click", () => { void load(view.offset); });
  render(initialPage, "");
  if (view.kind || view.offset) void load(view.offset);
}

function bindLogWorkspace(root, groups, token, signal) {
  const workspace = $("#logs-workspace", root);
  $$('[data-log-category]', workspace).forEach((field) => bindLogCategory(field, groups[field.dataset.logCategory], signal));
  workspace.addEventListener("click", (event) => {
    const button = event.target.closest?.('[data-log-select-option]');
    if (!button || !workspace.contains(button)) return;
    const item = button.closest('[data-log-category]').logPage.items.find((row) => row.id === button.dataset.logId);
    if (!item) return;
    state.pageData.selectedLog = item;
    state.pageData.logClosed = false;
    updateLogSelectorSelection(root);
    loadSelectedLog(root, item, token);
  }, { signal });
}

async function refreshLogsWorkspace(root = $("#page-root"), token = state.renderToken, options = {}) {
  const host = $("#logs-workspace", root);
  if (!host) return;
  const requestVersion = beginLocalRequest("logs-workspace");
  host.logDirectoryRequest?.abort();
  host.logDirectoryRequest = new AbortController();
  const signal = AbortSignal.any([state.pageRequestController.signal, host.logDirectoryRequest.signal]);
  const isCurrent = () => !signal.aborted && token === state.renderToken && state.page === "logs"
    && isCurrentLocalRequest("logs-workspace", requestVersion);
  $("#log-content-region", host)?.logRequest?.abort();
  host.innerHTML = loadingSkeleton("正在读取日志列表…");
  applyLocale(host);
  let data;
  try {
    const query = new URLSearchParams({ grouped: "1", limit: LOG_DIRECTORY_PAGE_SIZE });
    if (options.latest) query.set("refresh", "1");
    else if (state.pageData.selectedLog) query.set("selected", state.pageData.selectedLog.id);
    data = await api(`/api/logs?${query}`, { signal });
  } catch (error) {
    if (!isCurrent() || isAbortError(error) || error.sessionExpired) return;
    host.innerHTML = `<section class="section-card"><p class="error-message">${escapeHtml(localizedError(error))}</p><div class="action-row"><button id="logs-retry" type="button" class="secondary-button compact-button">重试</button></div></section>`;
    $("#logs-retry", host)?.addEventListener("click", () => runLocalRefresh(refreshLogsWorkspace(root, token, options)));
    applyLocale(host);
    return;
  }
  if (!isCurrent()) return;
  const selected = data.selected || data.latest;
  state.pageData.selectedLog = selected;
  if (options.latest) state.pageData.logClosed = false;
  SCROLL_SELECT_MODELS.clear();
  host.innerHTML = logWorkspaceMarkup();
  bindLogWorkspace(root, data.groups, token, signal);
  applyLocale(host);
  await loadSelectedLog(root, selected, token);
}

async function renderLogs(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="logs-workspace">${loadingSkeleton("正在读取日志列表…")}</div>`;
  await refreshLogsWorkspace(root, token);
}

function clearMcpSecret() {
  const input = $("#mcp-issued-token");
  if (input) input.value = "";
  const reveal = $("#mcp-token-reveal");
  if (reveal) reveal.hidden = true;
}

async function renderMcp(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="mcp-panel" class="mcp-page" translate="no">${loadingSkeleton(localeText("正在读取 MCP 状态…", "Loading MCP status…"))}</div>`;
  const host = $("#mcp-panel", root);
  const language = state.language;
  const isCurrent = () => token === state.renderToken && state.page === "mcp";
  const [panel, status] = await Promise.all([
    import(`/assets/mcp.js${frontendAssetQuery}`),
    api(`/api/mcp/status?lang=${language}`),
  ]);
  if (!isCurrent()) return;
  panel.mountMcpPanel(host, status, {
    api, language, isCurrent, escapeHtml, formatTime, section, toast, clearMcpSecret, writeClipboardText, selectCopyText,
  });
}

function accountPasswordFields({ current = false, prefix = "new_" } = {}) {
  const password = prefix === "new_" ? "新密码" : "密码";
  const confirmation = prefix === "new_" ? "确认新密码" : "确认密码";
  return `${current ? '<label>当前密码<input name="current_password" type="password" autocomplete="current-password" required /></label>' : ""}<label>${password}<input name="${prefix}password" type="password" autocomplete="new-password" minlength="6" maxlength="512" required /></label><label>${confirmation}<input name="password_confirmation" type="password" autocomplete="new-password" minlength="6" maxlength="512" required /></label>`;
}

function accountRoleOptions(selected = "guest") {
  return ACCOUNT_ROLES.map((role) => `<option value="${role}" ${role === selected ? "selected" : ""}>${accountRoleLabel(role)}</option>`).join("");
}

function accountRowActions(row) {
  const actions = [];
  if (row.current && row.role_code !== "guest") actions.push(["password", "修改我的密码"]);
  const canManageTarget = can("manage_accounts") && !row.is_owner && !row.current
    && (can("manage_roles") || row.role_code !== "advanced");
  if (canManageTarget) {
    if (row.role_code !== "guest") actions.push(["reset", "重置账户密码"]);
    actions.push(["delete", "删除账户"]);
  }
  return actions;
}

function accountsContent(data) {
  if (!data.enabled) {
    return section("账户管理", '<p class="info-box">当前已跳过登录，仅建议在可信内网使用。可在 .env 设置 WEBUI_AUTH_ENABLED=true 后重新启用账户验证。</p>', { icon: "👤" });
  }
  const ownRole = can("configure") ? data.role || accountRole() : "guest";
  // Highest required role first: owner, advanced, user, then guest.
  const permissions = [
    ["manage_roles", "分配账户角色", "Assign account roles", can("manage_roles")],
    ["create_privileged", "创建普通或高级用户", "Create users or advanced users", can("manage_roles")],
    ["manage_env", "查看与修改环境凭据", "View and edit credentials", can("manage_env")],
    ["download_env", "验证密码后下载环境配置", "Download .env after password verification", can("download_config") && can("manage_env")],
    ["manage_accounts", "管理非管理员账户", "Manage non-administrator accounts", can("manage_accounts")],
    ["configure", "修改业务配置", "Edit research settings", can("configure")],
    ["run_tasks", "运行任务", "Run tasks", can("configure")],
    ["download_config", "验证密码后下载业务配置", "Download config after password verification", can("download_config")],
    ["create_accounts", "创建访客账户", "Create guest accounts", can("create_accounts")],
    ["change_password", "修改自己的密码", "Change own password", ownRole !== "guest"],
    ["view_reports", "查看报告", "View reports", true],
    ["search_favorites", "检索与查看收藏", "Search and view favorites", true],
    ["view_usage", "查看用量统计", "View usage", true],
    ["appearance", "切换主题与语言", "Change theme and language", true],
  ];
  const permissionItems = permissions.map(([key, zh, en, allowed]) => `
    <li class="permission-capsule account-permission" data-permission="${key}" data-allowed="${allowed}">
      <span>${localeText(zh, en)}</span>
      <span class="account-permission-status">${allowed ? localeText("可用", "Available") : localeText("无权限", "Unavailable")}</span>
    </li>`).join("");
  const permissionCard = section("账户权限", `
    <p class="account-current-role"><span>当前角色</span><strong>${accountRoleLabel(ownRole)}</strong></p>
    <ul class="account-permissions" role="list" translate="no">${permissionItems}</ul>
  `, { icon: "🔐", saveHint: false });
  if (!can("manage_accounts")) {
    if (ownRole === "guest") return permissionCard;
    const actions = `<div class="account-personal-actions"><button id="account-own-password-toggle" class="secondary-button" type="button" aria-expanded="false" aria-controls="account-inline-editor">修改我的密码</button>${can("create_accounts") ? '<button id="account-add-toggle" class="secondary-button" type="button" aria-expanded="false" aria-controls="account-inline-editor">新增账户</button>' : ""}</div>`;
    return `${permissionCard}${divider()}${section("账户操作", actions, { icon: "👤", saveHint: false })}`;
  }
  const visibleAccounts = (data.items || []).filter((row) => can("manage_roles") || !row.is_owner);
  const table = pagedTable("accounts", [
    { label: "用户名", html: (row) => `<span translate="no" data-account-name="${escapeAttribute(row.username)}">${escapeHtml(row.username)}</span>` },
    { label: "角色", html: (row) => can("manage_roles") && !row.is_owner
      ? `<select data-account-role="${escapeAttribute(row.username)}" data-saved-role="${escapeAttribute(row.role_code)}" aria-label="${escapeAttribute(localeText("修改角色", "Change role"))}">${accountRoleOptions(row.role_code)}</select>`
      : `<span class="account-role-label">${accountRoleLabel(row.role_code)}</span>` },
    { label: "操作", html: (row) => {
      const actions = accountRowActions(row);
      return actions.length ? `<details class="account-menu table-action-menu" data-account-menu="${escapeAttribute(row.username)}"><summary aria-label="${escapeAttribute(localeText("账户操作", "Account actions"))}" aria-expanded="false">${TABLE_ACTION_ICON}</summary><div class="account-menu-options table-action-options">${actions.map(([action, label]) => `<button type="button" data-account-action="${action}" data-username="${escapeAttribute(row.username)}" ${action === "delete" ? 'class="table-action-danger"' : ""}>${label}</button>`).join("")}</div></details>` : "—";
    } },
  ], visibleAccounts, {
    empty: "暂无账户",
    trailingRows: can("create_accounts") ? '<tr class="account-add-row"><td colspan="3"><button id="account-add-toggle" class="account-add-button add-row-button" type="button" aria-expanded="false" aria-controls="account-inline-editor"><span aria-hidden="true">＋</span><span>新增账户</span></button></td></tr>' : "",
  });
  return `${permissionCard}${divider()}${section("账户列表", `<div class="accounts-table">${table}</div>`, { icon: "👥", saveHint: false })}`;
}

function bindAccountRoleFields(form) {
  if (!form) return;
  const role = $('[name="role"]', form);
  const update = () => {
    const required = role.value !== "guest";
    const fields = $('.account-password-fields', form);
    fields.hidden = !required;
    $$('input', fields).forEach((input) => {
      input.required = required;
      input.disabled = !required;
      if (!required) input.value = "";
    });
  };
  role.addEventListener("change", update);
  update();
}

function closeAccountEditor(host, restoreFocus = false) {
  const editor = $("#account-inline-editor", host);
  const trigger = editor?._trigger;
  if (editor) { releasePrettySelectObservers(editor); editor.remove(); }
  $$('[data-account-role]', host).forEach((select) => {
    select.value = select.dataset.savedRole;
    refreshPrettySelect(select);
  });
  $("#account-add-toggle", host)?.setAttribute("aria-expanded", "false");
  $("#account-own-password-toggle", host)?.setAttribute("aria-expanded", "false");
  if (restoreFocus && trigger?.isConnected) {
    const focusTarget = trigger.matches("select") ? $("summary", trigger.closest(".pretty-select")) : trigger;
    focusTarget?.focus({ preventScroll: true });
  }
}

function openAccountEditor(host, action, row, trigger, role) {
  closeAccountEditor(host);
  $$('.account-menu[open]', host).forEach((menu) => { menu.open = false; });
  const titles = { add: "新增账户", role: "修改角色", password: "修改我的密码", reset: "重置账户密码", delete: "删除账户" };
  const buttons = { add: "新增账户", role: "保存角色", password: "保存密码", reset: "重置密码", delete: "删除账户" };
  const ids = { add: "add-account-form", role: "role-account-form", password: "own-password-form", reset: "reset-account-form", delete: "delete-account-form" };
  let fields = row ? `<input type="hidden" name="username" value="${escapeAttribute(row.username)}" /><p class="account-editor-target" translate="no">${escapeHtml(row.username)}</p>` : "";
  if (action === "add") {
    fields = `<label>用户名<input name="username" autocomplete="off" minlength="3" maxlength="64" required /></label>${can("manage_roles") ? `<label>角色<select name="role">${accountRoleOptions()}</select></label>` : '<input type="hidden" name="role" value="guest" /><p class="hint-text">访客账户不使用密码。</p>'}<div class="account-password-fields stack-form" hidden>${accountPasswordFields({ prefix: "" })}</div>`;
    trigger.setAttribute("aria-expanded", "true");
  } else if (action === "role") {
    trigger.value = role;
    refreshPrettySelect(trigger);
    fields += `<input type="hidden" name="role" value="${escapeAttribute(role)}" /><p class="hint-text">${accountRoleLabel(role)}</p><p class="hint-text">访客升级为普通用户或高级用户时，必须同时设置新密码。</p>${accountPasswordFields()}`;
  } else if (action === "delete") {
    fields += `<input type="hidden" name="confirmed" value="true" /><p class="hint-text">${localeText("确认删除此账户？删除后，该账户将无法继续登录。", "Delete this account? It will no longer be able to sign in.")}</p>`;
  } else {
    fields += accountPasswordFields({ current: action === "password" });
    if (trigger.id === "account-own-password-toggle") trigger.setAttribute("aria-expanded", "true");
  }
  const form = `<form id="${ids[action]}" data-account-form="${action}" class="stack-form compact-form account-editor"><h3>${titles[action]}</h3>${fields}<div class="account-editor-buttons"><button class="${action === "delete" ? "danger" : "primary"}-button" type="submit">${buttons[action]}</button><button class="secondary-button" type="button" data-account-cancel>${localeText("取消", "Cancel")}</button></div><p class="account-form-status hint-text" role="status" aria-live="polite" hidden></p></form>`;
  const tableRow = trigger.closest("tr");
  if (tableRow) tableRow.insertAdjacentHTML("afterend", `<tr id="account-inline-editor" class="account-editor-row"><td colspan="3">${form}</td></tr>`);
  else $(".account-personal-actions", host).insertAdjacentHTML("afterend", `<div id="account-inline-editor" class="account-personal-editor">${form}</div>`);
  const editor = $("#account-inline-editor", host);
  editor._trigger = trigger;
  bindAccountRoleFields($("#add-account-form", editor));
  decorateNativeSelects(editor);
  applyLocale(editor);
  $(action === "delete" ? '[data-account-cancel]' : 'input:not([type="hidden"]):not(:disabled)', editor)?.focus({ preventScroll: true });
  editor.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function bindAccounts(root, token) {
  const host = $("#accounts-content", root);
  if (host._accountsBound) return;
  host._accountsBound = true;
  const current = () => token === state.renderToken && host.isConnected;
  const findRow = (username) => host._accountData?.items?.find((item) => item.username === username);
  // Lock this workspace during a mutation so paging or a second action cannot
  // discard its result or submit the same account operation twice.
  const setBusy = (busy) => {
    host._accountBusy = busy;
    host.setAttribute("aria-busy", String(busy));
    if (busy) {
      host._accountEnabled = $$('button:not(:disabled), input:not(:disabled), select:not(:disabled)', host);
      host._accountEnabled.forEach((control) => { control.disabled = true; });
    } else {
      (host._accountEnabled || []).forEach((control) => { control.disabled = false; });
      host._accountEnabled = [];
    }
  };
  host.addEventListener("click", (event) => {
    if (host._accountBusy) { event.preventDefault(); event.stopImmediatePropagation(); }
  }, true);
  host.addEventListener("click", (event) => {
    const button = event.target.closest?.('button');
    if (!button) return;
    if (button.hasAttribute("data-account-cancel")) { closeAccountEditor(host, true); return; }
    if (button.id === "account-add-toggle" && can("create_accounts")) {
      if ($("#add-account-form", host)) closeAccountEditor(host, true);
      else openAccountEditor(host, "add", null, button);
    }
    if (button.id === "account-own-password-toggle" && accountRole() !== "guest") {
      if ($("#own-password-form", host)) closeAccountEditor(host, true);
      else openAccountEditor(host, "password", { username: host._accountData.actor || state.auth.username }, button);
    }
    const row = findRow(button.dataset.username);
    const action = button.dataset.accountAction;
    if (row && accountRowActions(row).some(([allowed]) => allowed === action)) {
      openAccountEditor(host, action, row, $("summary", button.closest(".account-menu")));
    }
  });
  bindTableActionMenus(host, () => host._accountBusy);
  const mutate = async (action, payload, form, select) => {
    if (host._accountBusy) return;
    const endpoints = { add: "add", role: "role", password: "change-password", reset: "reset", delete: "delete" };
    const messages = { add: "账户已创建。", role: "账户角色已更新。", password: "密码已修改，请使用新密码重新登录。", reset: "账户密码已重置。", delete: "账户已删除。" };
    const status = form && $('.account-form-status', form);
    if (status) { status.hidden = false; status.classList.remove("is-error"); status.textContent = localeText("正在保存…", "Saving…"); }
    setBusy(true);
    try {
      await api(`/api/accounts/${endpoints[action]}`, { method: "POST", body: payload });
    } catch (error) {
      if (current()) {
        if (select) { select.value = select.dataset.savedRole; refreshPrettySelect(select); }
        if (status) { status.textContent = localizedString(error.message); status.classList.add("is-error"); }
        toast(error.message, "error");
      }
      setBusy(false);
      return;
    }
    if (!current()) { setBusy(false); return; }
    toast(messages[action], "success");
    if (action === "password" || (action === "delete" && payload.username === state.auth?.username)) {
      clearTimers();
      window.setTimeout(() => window.location.reload(), 600);
      return;
    }
    // Reflect an accepted mutation even if the follow-up list request fails.
    const data = host._accountData;
    if (action === "add" && can("manage_accounts")) data.items.push({ username: payload.username.trim(), role_code: payload.role, is_owner: false, current: false });
    if (action === "delete") data.items = data.items.filter((item) => item.username !== payload.username);
    if (action === "role") { const row = findRow(payload.username); if (row) row.role_code = payload.role; }
    setBusy(false);
    closeAccountEditor(host);
    if (action === "reset") return;
    drawAccountsContent(host, data, action === "add" ? payload.username.trim() : "");
    setBusy(true);
    try { await refreshAccountsContent(root, token, action === "add" ? payload.username.trim() : ""); }
    catch (error) { if (current()) toast(error.message, "error"); }
    finally { setBusy(false); }
  };
  host.addEventListener("change", (event) => {
    const select = event.target.closest?.('[data-account-role]');
    if (!select) return;
    const row = findRow(select.dataset.accountRole);
    const role = select.value;
    if (host._accountBusy || !can("manage_roles") || !row || row.is_owner) return;
    closeAccountEditor(host);
    if (role === row.role_code) return;
    select.value = role;
    refreshPrettySelect(select);
    if (row.role_code === "guest" && role !== "guest") openAccountEditor(host, "role", row, select, role);
    else void mutate("role", { username: row.username, role }, null, select);
  });
  host.addEventListener("submit", (event) => {
    const form = event.target.closest?.('[data-account-form]');
    if (!form) return;
    event.preventDefault();
    if (host._accountBusy || !form.reportValidity()) return;
    const payload = Object.fromEntries(new FormData(form).entries());
    const select = $$('[data-account-role]', host).find((item) => item.dataset.accountRole === payload.username);
    void mutate(form.dataset.accountForm, payload, form, select);
  });
}

function drawAccountsContent(host, data, revealUsername = "") {
  host._accountData = data;
  if (revealUsername) {
    const entry = state.tables[tableId("accounts")] || { size: DEFAULT_PAGE_SIZE, page: 0 };
    const index = (data.items || []).findIndex((item) => item.username === revealUsername);
    if (index >= 0) entry.page = Math.floor(index / entry.size);
    state.tables[tableId("accounts")] = entry;
  }
  releasePrettySelectObservers(host);
  host.innerHTML = accountsContent(data);
  bindCommon(host);
  applyLocale(host);
}

async function refreshAccountsContent(root = $("#page-root"), token = state.renderToken, revealUsername = "") {
  const host = $("#accounts-content", root);
  if (!host) return;
  const requestVersion = beginLocalRequest("accounts-content");
  const data = await api("/api/accounts");
  if (token !== state.renderToken || state.page !== "accounts" || !isCurrentLocalRequest("accounts-content", requestVersion)) return;
  drawAccountsContent(host, data, revealUsername);
  bindAccounts(root, token);
}

async function renderAccounts(token) {
  const root = $("#page-root");
  root.innerHTML = `${pageHeader()}<div id="accounts-content">${loadingSkeleton("正在读取账户列表…")}</div>`;
  await refreshAccountsContent(root, token);
}

function normalizeForSave() {
  const config = { ...state.draft.config };
  if (Object.prototype.hasOwnProperty.call(config, "proxy_no_proxy_entries")) {
    config.proxy_no_proxy = normalizeProxyNoProxyEntries(config.proxy_no_proxy_entries).join(",");
    delete config.proxy_no_proxy_entries;
    delete config.proxy_no_proxy_ui;
  } else if (Object.prototype.hasOwnProperty.call(config, "proxy_no_proxy_ui")) {
    config.proxy_no_proxy = normalizeProxyNoProxyEntries(config.proxy_no_proxy_ui).join(",");
    delete config.proxy_no_proxy_ui;
  }
  // UI-only helpers map back to the stable config.json contract.
  if (Object.prototype.hasOwnProperty.call(config, "pdf_download_max_mb_ui")) {
    config.pdf_download_max_bytes = Math.max(1, Number(config.pdf_download_max_mb_ui) || 50) * 1024 * 1024;
    delete config.pdf_download_max_mb_ui;
  }
  if (Object.hasOwn(config, "keyword_trend_default_days_ui") || Object.hasOwn(config, "keyword_trend_default_days_custom")) {
    const choice = config.keyword_trend_default_days_ui ?? "custom";
    const rawDays = choice === "custom"
      ? Number(config.keyword_trend_default_days_custom ?? state.settings?.config?.keyword_trend_default_days ?? 30)
      : Number(choice);
    config.keyword_trend_default_days = Math.max(1, Math.round(Number.isFinite(rawDays) ? rawDays : 30));
    delete config.keyword_trend_default_days_ui;
    delete config.keyword_trend_default_days_custom;
  }
  if (config.extra_sources_enabled && !config.extra_source_prl_selected && !config.extra_source_definitions?.length) {
    // An enabled extra-source group with no selected journals is a no-op.
    config.extra_sources_enabled = false;
  }
  if (Object.prototype.hasOwnProperty.call(config, "trend_output_html") || Object.prototype.hasOwnProperty.call(config, "trend_output_md")) {
    const storedFormats = configValue("trend_output_formats");
    const configuredFormats = Array.isArray(storedFormats) ? storedFormats : ["markdown", "html"];
    const formats = [];
    const markdownEnabled = Object.prototype.hasOwnProperty.call(config, "trend_output_md")
      ? config.trend_output_md === true
      : configuredFormats.includes("markdown");
    const htmlEnabled = Object.prototype.hasOwnProperty.call(config, "trend_output_html")
      ? config.trend_output_html === true
      : configuredFormats.includes("html");
    if (markdownEnabled) formats.push("markdown");
    if (htmlEnabled) formats.push("html");
    config.trend_output_formats = formats;
    delete config.trend_output_html;
    delete config.trend_output_md;
  }
  if (["score_strategy", "core_relevance_threshold", "core_keyword_min_score", "reference_ranking_weight",
    "learned_weight_dampening", "learned_term_weight_cap"].some((key) => Object.hasOwn(config, key))) {
    config.score_strategy_explicit = true;
  }
  if (!can("manage_env")) delete config.llm_workspace;
  return config;
}

function clearSubmittedConfiguration(snapshot, reloadLlmEdits = []) {
  // Save and Reload acknowledge the same set of edits captured when they
  // started. An input may have been edited again, even to the same value.
  for (const scope of ["config", "env"]) {
    for (const key of Object.keys(snapshot.draft[scope])) {
      if ((state.draft.revisions[scope].get(key) ?? 0) <= snapshot.editRevision) {
        delete state.draft[scope][key];
        state.draft.revisions[scope].delete(key);
      }
    }
  }
  snapshot.draft.clearEnv.forEach((key) => {
    if ((state.draft.revisions.env.get(key) ?? 0) <= snapshot.editRevision) state.draft.clearEnv.delete(key);
  });
  if (reloadLlmEdits.length) {
    // Apply only the edits made while reloading to the newly saved workspace.
    // The live draft still contains the earlier changes confirmed discarded.
    delete state.draft.config.llm_workspace;
    const workspace = copyLlmWorkspace();
    let changed = false;
    for (const edit of reloadLlmEdits) {
      if (edit(workspace) !== false) changed = true;
    }
    if (changed) state.draft.config.llm_workspace = workspace;
    else state.draft.revisions.config.delete("llm_workspace");
  }
  state.configurationDirty = hasConfigurationDraft();
  state.configurationBaseRevision = state.configurationDirty ? state.settings.config_revision : undefined;
  for (const [cardId, revision] of state.dirtyCardRevisions) {
    if (revision <= snapshot.revision || !hasUnsavedConfiguration()) {
      state.dirtyCardIds.delete(cardId);
      state.dirtyCardRevisions.delete(cardId);
    }
  }
  // The set can contain different cards while retaining the same size.
  dirtyIndicatorCardCount = null;
}

async function saveAll(showMessage = true) {
  if (!state.settings || !can("configure") || state.configurationOperation) return null;
  const generation = state.sessionGeneration;
  setConfigurationOperation("save");
  try {
    const snapshot = configurationSnapshot();
    const submittedEnv = snapshot.draft.env;
    const body = { config: normalizeForSave() };
    const baseRevision = state.configurationDirty ? state.configurationBaseRevision : state.settings.config_revision;
    if (typeof baseRevision === "string") body.expected_revision = baseRevision;
    if (can("manage_env")) Object.assign(body, { env: submittedEnv, clear_env: snapshot.draft.clearEnv });
    const result = await api("/api/settings", { method: "PUT", body });
    if (generation !== state.sessionGeneration) return null;
    applySettings(result);
    renderNavigation();
    void refreshVersionStatus();
    clearSubmittedConfiguration(snapshot);
    // A successfully saved credential must not remain in a live input.  Hide
    // it immediately and show the same clear, localized replacement hint the
    // operator sees after a page reload.
    $$('[data-secret]').forEach((input) => {
      const key = input.dataset.field;
      if (!Object.prototype.hasOwnProperty.call(submittedEnv, key) || !secretConfigured(key)
        || Object.prototype.hasOwnProperty.call(state.draft.env, key)) return;
      input.value = "";
      input.placeholder = localizedString("已配置；留空则保持不变");
    });
    if (state.page === "api" && can("manage_env")) {
      refreshLlmAfterSave($("#page-root"));
    }
    updateConfigurationDirtyIndicator();
    if (showMessage) toast("配置已保存。", "success");
    return result;
  } catch (error) {
    if (showMessage && !isAbortError(error) && !error.sessionExpired) toast(error.status === 409 ? localeText(
      "配置已在其他会话中更新。请记录未保存的更改，重新加载配置后再编辑。",
      "Settings changed in another session. Note your unsaved changes, reload the configuration, and edit again.",
    ) : error.message, "error");
    throw error;
  } finally {
    if (generation === state.sessionGeneration) setConfigurationOperation(null);
  }
}

async function refreshActiveTaskPanels() {
  const root = $("#page-root");
  if (state.page === "daily_research") return refreshDailyStatus();
  if (state.page === "past_daily") return refreshPastDailyContent(root);
  if (state.page === "trend_tasks") return refreshTrendStatus(root);
  if (state.page === "history_tasks") return refreshHistoryStatus();
  if (state.page === "zotero") return refreshZoteroKeywordSyncStatus(root);
  return undefined;
}

function autoRefreshEnabledForPage() {
  if (state.page === "daily_research") return state.pageData.dailyAutoRefresh !== false;
  if (state.page === "history_tasks") return state.pageData.historyAutoRefresh !== false;
  return true;
}

function renderVersionStatus() {
  const current = String(state.settings?.current_version || state.versionStatus?.current_version || "unknown");
  const currentLabel = current === "unknown" ? localeText("未知", "unknown") : `v${current.replace(/^v/i, "")}`;
  $("#current-version").textContent = currentLabel;

  const link = $("#version-update");
  const status = state.versionStatus;
  link.hidden = true;
  if (!booleanValue(state.settings?.config?.auto_update_enabled, true)) return;
  if (!status?.update_available || !status.release_url) return;
  try {
    const url = new URL(status.release_url);
    if (url.origin !== "https://github.com" || !/^\/yzr278892\/arxiv-daily-researcher\/releases\/tag\/[^/]+$/.test(url.pathname)) return;
    const latest = `v${String(status.latest_version || "").replace(/^v/i, "")}`;
    link.href = url.href;
    link.textContent = localeText(`发现新版本 ${latest}`, `Update available: ${latest}`);
    link.hidden = false;
  } catch (_) {
    // An invalid URL should never create a misleading or unsafe update link.
  }
}

async function refreshVersionStatus() {
  if (!state.settings || !state.auth?.authenticated || document.hidden) return;
  if (!booleanValue(state.settings?.config?.auto_update_enabled, true)) return;
  if (state.versionRequest) return state.versionRequest;
  const interval = state.versionStatus?.checked ? 6 * 60 * 60 * 1000 : 10 * 60 * 1000;
  if (Date.now() - state.versionCheckedAt < interval) return;
  const generation = state.versionGeneration;
  const request = api("/api/version", { method: "GET" })
    .then((status) => { if (generation === state.versionGeneration) { state.versionStatus = status; renderVersionStatus(); } })
    .catch(() => { /* Keep the packaged version visible when GitHub is unavailable. */ })
    .finally(() => { if (generation === state.versionGeneration) { state.versionCheckedAt = Date.now(); state.versionRequest = null; } });
  state.versionRequest = request;
  return request;
}

// A hidden tab does not need five-second progress updates, and every poll makes
// the server read the ledger and tail a log file.  Pause the timers while the
// page is hidden and refresh once when the operator returns.
function handleVisibilityChange() {
  if (document.hidden) {
    clearTimers();
    return;
  }
  void refreshVersionStatus();
  if (!autoRefreshEnabledForPage()) return;
  runLocalRefresh(refreshActiveTaskPanels());
}

function bindTogglePanels(root) {
  const controlsByPanel = new Map();
  $$('input[type="checkbox"][aria-controls]', root).forEach((toggle) => {
    for (const id of toggle.getAttribute("aria-controls").split(/\s+/)) {
      if (!controlsByPanel.has(id)) controlsByPanel.set(id, []);
      controlsByPanel.get(id).push(toggle);
    }
  });
  for (const [id, controls] of controlsByPanel) {
    const panel = document.getElementById(id);
    if (!panel) continue;
    const update = () => { panel.hidden = !controls.some((toggle) => toggle.checked); };
    controls.forEach((toggle) => toggle.addEventListener("change", update));
    update();
  }
}

function bindCommon(root = document) {
  bindFields(root);
  bindTogglePanels(root);
  bindPagers(root);
  decorateNativeSelects(root);
  $$('[data-refresh-status]', root).forEach((button) => button.addEventListener("click", () => runLocalRefresh(refreshActiveTaskPanels())));
  $$('[data-start-task]', root).forEach((button) => button.addEventListener("click", async () => {
    try { await api(`/api/tasks/${encodeURIComponent(button.dataset.startTask)}`, { method: "POST", body: { args: {} } }); toast("任务已加入队列。", "success"); await refreshActiveTaskPanels(); } catch (error) { toast(error.message, "error"); }
  }));
  $$('[data-stop-task]', root).forEach((button) => button.addEventListener("click", async () => {
    if (!window.confirm("确认停止当前任务？已完成的阶段会保留，未完成论文将留队等待重试。")) return;
    try { await api("/api/tasks/stop", { method: "POST", body: { kind: button.dataset.stopTask } }); toast("已发送停止请求。", "success"); await refreshActiveTaskPanels(); } catch (error) { toast(error.message, "error"); }
  }));
  $$('[data-clear-stale-triggers]', root).forEach((button) => button.addEventListener("click", async () => {
    if (!window.confirm("确认清除所有本地过期任务请求？未被工作进程接手的任务需要重新提交。")) return;
    try {
      const result = await api("/api/triggers/stale", { method: "POST", body: {} });
      const removed = Number(result.removed || 0);
      toast(localeText(`已清除 ${removed} 个过期请求。`, `Cleared ${removed} stale requests.`), "success");
      await refreshActiveTaskPanels();
    } catch (error) { toast(error.message, "error"); }
  }));
}

const PAGE_RENDERERS = {
  daily_research: renderDaily,
  past_daily: renderPastDaily,
  trend_tasks: renderTrend,
  keyword_tracker: renderKeywordTracker,
  reports: renderReports,
  favorites: renderFavorites,
  paper_search: renderPaperSearch,
  keywords: renderKeywords,
  data_sources: renderDataSources,
  scoring: renderScoring,
  zotero: renderZotero,
  api: renderApiWorkspace,
  notifications: renderNotificationsPage,
  advanced: renderAdvancedPage,
  accounts: renderAccounts,
  backup_sync: renderBackupSync,
  history_tasks: renderHistory,
  diagnostics: renderDiagnostics,
  analytics: renderAnalytics,
  mcp: renderMcp,
  logs: renderLogs,
};

let pageTransition = null;
async function renderPage(options = {}) {
  clearMcpSecret();
  ensureAllowedPage();
  const preserveScroll = Boolean(options.preserveScroll);
  const pageRoot = $("#page-root");
  pageTransition?.cancel();
  const scrollTop = preserveScroll ? window.scrollY : 0;
  // Reset before replacing a long page. Waiting for the response lets the
  // browser clamp the old scroll position to each intermediate page height.
  if (!preserveScroll) window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  // A page render owns all of its GET requests.  Abort the prior owner before
  // changing views so a slow SQLite read, report list, or status poll cannot
  // keep consuming the browser connection after the operator has moved on.
  state.pageRequestController?.abort();
  state.pageRequestController = new AbortController();
  clearTimers();
  clearReportHtmlCache();
  SCROLL_SELECT_MODELS.clear();
  closeLlmModelPicker();
  releasePrettySelectObservers($("#page-root"));
  state.pagedRenderers.clear();
  if (state.page !== "api") state.pageData.llmUi = undefined;
  if (state.page !== "reports") {
    state.reportViewerId = "";
    state.pageData.reportImmersive = false;
  }
  // A full render replaces the iframe even when the active page stays Reports.
  state.reportActionAbortController?.abort();
  state.reportActionAbortController = null;
  document.body.classList.remove("has-immersive-report");
  setLocation();
  const token = ++state.renderToken;
  const renderer = PAGE_RENDERERS[state.page] || renderDaily;
  try {
    const rendered = renderer(token, options);
    applyLocale(pageRoot);
    if (!preserveScroll && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      pageTransition = pageRoot.animate([{ opacity: .9 }, { opacity: 1 }], { duration: 150, easing: "ease-out" });
    }
    await rendered;
    if (token === state.renderToken) {
      applyLocale($("#page-root"));
      updateConfigurationDirtyIndicator();
      if (preserveScroll) {
        window.requestAnimationFrame(() => {
          if (token === state.renderToken) window.scrollTo({ top: scrollTop, left: 0, behavior: "instant" });
        });
      }
    }
  } catch (error) {
    if (token === state.renderToken) {
      $("#page-root").innerHTML = `${pageHeader()}<section class="section-card"><p class="error-message">${escapeHtml(error.message)}</p><button class="secondary-button" id="page-retry">重试</button></section>`;
      $("#page-retry")?.addEventListener("click", renderPage);
      applyLocale($("#page-root"));
    }
  }
}

function showApp() {
  $("#auth").hidden = true;
  $("#app").hidden = false;
  renderNavigation();
  renderSidebarUser();
  updateConfigurationDirtyIndicator();
  applyLocale(document);
  renderVersionStatus();
  applyAppearance();
  void refreshVersionStatus();
}

function showStartupError(error) {
  clearTimers();
  state.pageRequestController?.abort();
  state.pageRequestController = null;
  $("#app").hidden = true;
  $("#auth").hidden = false;
  $("#setup-form").hidden = true;
  $("#login-form").hidden = true;
  $("#register-form").hidden = true;
  $("#auth-mode-toggle").hidden = true;
  $("#auth-title").textContent = "面板暂时无法加载";
  const hint = $("#auth-hint");
  hint.textContent = "账户或配置读取失败，请稍后重试。";
  hint.hidden = false;
  $("#auth-error").textContent = error.message;
  $("#auth-retry").hidden = false;
  applyLocale(document);
}

function showAuth(auth, mode = "login") {
  $("#app").hidden = true;
  $("#auth").hidden = false;
  $("#auth-error").textContent = "";
  const setup = $("#setup-form");
  const login = $("#login-form");
  const register = $("#register-form");
  const toggle = $("#auth-mode-toggle");
  const hint = $("#auth-hint");
  hint.hidden = auth.enabled;
  hint.textContent = auth.enabled ? "" : "登录验证已关闭，正在进入面板。";
  setup.hidden = true; login.hidden = true; register.hidden = true; toggle.hidden = true;
  $("#auth-retry").hidden = true;
  if (!auth.enabled) {
    $("#auth-title").textContent = "内网模式";
  } else if (!auth.configured) {
    $("#auth-title").textContent = "初始化管理员账户";
    setup.hidden = false;
  } else {
    const registrationEnabled = auth.guest_registration !== false;
    const registering = mode === "register" && registrationEnabled;
    $("#auth-title").textContent = registering ? "注册访客账户" : "登录管理面板";
    login.hidden = registering; register.hidden = !registering; toggle.hidden = !registrationEnabled;
    toggle.textContent = registering ? "返回登录" : "注册访客账户";
    toggle.dataset.mode = registering ? "login" : "register";
    $("#login-password").value = "";
  }
  applyLocale(document);
}

async function registerSubmit(event) {
  event.preventDefault();
  const button = $('button[type="submit"]', event.currentTarget);
  button.disabled = true;
  try {
    await api("/api/auth/register", { method: "POST", body: { username: $("#register-username").value } });
    await requestSession().then(showSession);
  } catch (error) { $("#auth-error").textContent = error.message; }
  finally { button.disabled = false; }
}

function applySettings(settings) {
  state.settings = settings;
  state.versionStatus = null;
  state.versionCheckedAt = 0;
  state.versionGeneration += 1;
  state.versionRequest = null;
  renderVersionStatus();
}

async function reloadConfiguration() {
  if (!state.settings || !can("configure") || state.configurationOperation) return;
  if (hasUnsavedConfiguration() && !window.confirm(localeText(
    "重新加载已保存的配置并放弃当前未保存的更改？",
    "Reload saved settings and discard the current unsaved changes?",
  ))) return;
  const generation = state.sessionGeneration;
  const snapshot = configurationSnapshot();
  const trend = state.pageData.trend;
  const draft = state.draft;
  draft.reloadLlmEdits = [];
  setConfigurationOperation("reload");
  try {
    const settings = await api("/api/settings", { method: "GET" });
    if (generation !== state.sessionGeneration) return;
    applySettings(settings);
    clearSubmittedConfiguration(snapshot, draft.reloadLlmEdits);
    draft.reloadLlmEdits = null;
    if (state.pageData.trend === trend) state.pageData.trend = undefined;
    updateConfigurationDirtyIndicator();
    toast("配置已重新加载。", "success");
    renderNavigation();
    await renderPage({ preserveScroll: true });
  } catch (error) {
    if (!isAbortError(error) && !error.sessionExpired) toast(error.message, "error");
  } finally {
    draft.reloadLlmEdits = null;
    if (generation === state.sessionGeneration) setConfigurationOperation(null);
  }
}

function requestSession() {
  const bootstrap = state.page === "daily_research" ? "daily" : "settings";
  return api("/api/auth/status", { headers: { "X-ADR-Bootstrap": bootstrap } });
}

async function showSession({ settings, daily_status: dailyStatus, ...auth }) {
  const generation = ++state.sessionGeneration;
  clearReportHtmlCache();
  state.auth = auth;
  if (!auth.authenticated) {
    showAuth(auth);
    return;
  }
  const authority = JSON.stringify([
    auth.enabled, auth.username, auth.role, auth.settings_authority,
    Object.keys(auth.capabilities || {}).filter((key) => auth.capabilities[key] === true).sort(),
  ]);
  if (authority !== state.draftAuthority) {
    state.draftAuthority = authority;
    resetConfigurationDraft();
    state.pageData = {};
    state.tables = {};
  }
  const current = settings || await api("/api/settings");
  if (generation !== state.sessionGeneration) return;
  applySettings(current);
  setConfigurationOperation(null);
  showApp();
  await renderPage({ dailyStatus });
}

async function loginSubmit(event) {
  event.preventDefault();
  try {
    await api("/api/auth/login", { method: "POST", body: { username: $("#login-username").value, password: $("#login-password").value } });
    $("#login-password").value = "";
    await requestSession().then(showSession);
  } catch (error) { $("#auth-error").textContent = error.message; }
}

async function setupSubmit(event) {
  event.preventDefault();
  try {
    await api("/api/auth/setup", { method: "POST", body: { username: $("#setup-username").value, password: $("#setup-password").value, password_confirmation: $("#setup-password-confirmation").value, setup_token: $("#setup-token").value } });
    $("#setup-token").value = "";
    await requestSession().then(showSession);
  } catch (error) { $("#auth-error").textContent = error.message; }
}

async function skipAuth() {
  if (!window.confirm("确认跳过登录？仅建议在可信内网使用。")) return;
  try {
    await api("/api/auth/setup", { method: "POST", body: { action: "skip", setup_token: $("#setup-token").value } });
    $("#setup-token").value = "";
    await requestSession().then(showSession);
  } catch (error) { $("#auth-error").textContent = error.message; }
}

async function logout() {
  state.sessionGeneration += 1;
  state.renderToken += 1;
  clearMcpSecret();
  await api("/api/auth/logout", { method: "POST", body: {} }).catch(() => null);
  clearTimers(); window.location.reload();
}

function handleSaveShortcut(event) {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.key.toLowerCase() !== "s"
    || event.isComposing || event.keyCode === 229) return;
  const button = $("#save-button");
  if (!state.settings || !can("configure") || $("#app").hidden || !button || button.hidden) return;
  event.preventDefault();
  // Route through the same button as pointer input, including its busy state
  // and error handling. Holding the shortcut must not send repeated saves.
  if (!event.repeat && !button.disabled) button.click();
}

async function initialize() {
  readLocation();
  setSidebarCollapsed(window.innerWidth <= 820);
  window.matchMedia("(max-width: 820px)").addEventListener("change", (event) => setSidebarCollapsed(event.matches));
  $("#brand-toggle").addEventListener("click", () => {
    setSidebarCollapsed(!$("#app").classList.contains("is-sidebar-collapsed"));
  });
  $("#login-form").addEventListener("submit", loginSubmit);
  $("#auth-retry").addEventListener("click", () => window.location.reload());
  $("#setup-form").addEventListener("submit", setupSubmit);
  $("#register-form").addEventListener("submit", registerSubmit);
  $("#auth-mode-toggle").addEventListener("click", (event) => showAuth(state.auth, event.currentTarget.dataset.mode));
  $("#skip-auth-button").addEventListener("click", skipAuth);
  $("#language-button").addEventListener("click", () => { void toggleLanguage(); });
  $("#theme-button").addEventListener("click", toggleTheme);
  $("#palette-button").addEventListener("click", togglePalette);
  $("#glass-button").addEventListener("click", toggleGlass);
  $("#logout-button").addEventListener("click", logout);
  // saveAll reports failures in a toast and retains the draft. Consume the
  // rejection here; callers that chain further actions still need it thrown.
  $("#save-button").addEventListener("click", () => { void saveAll(true).catch(() => {}); });
  window.addEventListener("keydown", handleSaveShortcut);
  $("#reload-button").addEventListener("click", reloadConfiguration);
  $("#restart-worker-button").addEventListener("click", async (event) => {
    if (!window.confirm("确认请求重启研究容器？重启会等正在运行的任务完成。")) return;
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await api("/api/system/restart-worker", { method: "POST", body: {} });
      toast("已请求重启研究容器。运行中的任务完成后会自动重启。", "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
    }
  });
  window.addEventListener("hashchange", () => {
    readLocation();
    if (state.auth?.authenticated) {
      renderNavigation();
      renderPage();
    }
  });
  window.addEventListener("pagehide", clearMcpSecret);
  document.addEventListener("visibilitychange", handleVisibilityChange);
  // 与原生下拉一致：点击面板外部时收起所有展开的自定义下拉。
  document.addEventListener("click", (event) => {
    $$(".pretty-select-dropdown[open], .tag-select-dropdown[open], .scroll-select[open], .table-action-menu[open]").forEach((dropdown) => {
      if (!dropdown.contains(event.target)) dropdown.open = false;
    });
    if (openLlmModelPicker && !$('[data-model-combobox]', openLlmModelPicker).contains(event.target)) closeLlmModelPicker();
  });
  window.addEventListener("resize", scheduleLlmModelPosition);
  // Observe the natural tab position instead of measuring layout on every scroll.
  new IntersectionObserver((entries) => {
    // Several crossings can arrive in one task; only the latest position
    // describes whether the native sticky strip is currently pinned.
    const entry = entries[entries.length - 1];
    $(".top-tabs-shell").classList.toggle("is-stuck", !entry.isIntersecting && entry.boundingClientRect.top < 1);
  }, { rootMargin: "-1px 0px 0px 0px" }).observe($(".top-tabs-sentinel"));
  new ResizeObserver(() => {
    positionTabIndicator();
    centerActiveNavigationItem($("#top-tabs"), ".top-tab.is-active");
  }).observe($("#top-tabs"));
  document.fonts.ready.then(positionTabIndicator);
  document.addEventListener("scroll", scheduleLlmModelPosition, { capture: true, passive: true });
  window.visualViewport?.addEventListener("resize", scheduleLlmModelPosition);
  window.visualViewport?.addEventListener("scroll", scheduleLlmModelPosition);
  try {
    applyAppearance();
    // English loads its catalogues while the authenticated data is in flight.
    const authRequest = requestSession();
    const translations = state.language === "en" ? loadTranslations() : null;
    const [session] = await Promise.all([authRequest, translations]);
    await showSession(session);
  } catch (error) {
    if (!error.sessionExpired) showStartupError(error);
  }
}

initialize();
