"use strict";

// Browser-only contract smoke. Every API response is synthetic; the script
// never points a browser at the owner's mounted data or live WebUI.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

const staticRoot = path.resolve(__dirname, "../src/modern_webui/static");
// Read the static catalogues without importing the runtime application.
const { catalogueTranslations, logKindLabels } = JSON.parse(execFileSync("python3", ["-c", `
import ast, json, pathlib, sys
catalogue, backend = (ast.parse(pathlib.Path(file).read_text(encoding="utf-8")) for file in sys.argv[1:])
translations = next(node.value for node in catalogue.body if isinstance(node, ast.AnnAssign) and node.target.id == "_TRANSLATIONS")
log_labels = next(node.value for node in backend.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "_LOG_KIND_LABELS" for target in node.targets))
print(json.dumps({"catalogueTranslations": ast.literal_eval(translations), "logKindLabels": ast.literal_eval(log_labels)}))
`, path.resolve(__dirname, "../src/modern_webui/catalogue.py"), path.resolve(__dirname, "../src/modern_webui/backend.py")], { encoding: "utf8" }));
const llmTranslations = Object.fromEntries(Object.entries(catalogueTranslations).filter(([key]) => key.startsWith("llm_")));
const reports = [
  { id: "r1", name: "ARXIV_Report_2026-09-25_08-00-00.html", label: "2026-09-25 · 08:00", source: "arxiv", source_label: "arXiv", type: "daily", date: "2026-09-25", modified_at: "2026-09-25T08:00:00", size_bytes: 300 },
  { id: "r2", name: "ARXIV_Report_2026-09-24_08-00-00.html", label: "2026-09-24 · 08:00", source: "arxiv", source_label: "arXiv", type: "daily", date: "2026-09-24", modified_at: "2026-09-24T08:00:00", size_bytes: 300 },
];
const supplements = [
  { id: "s1", name: "Supplement_Report_2026-09-25_08-00-00.html", label: "2026-09-25 · 08:00", source: "arxiv", source_label: "arXiv", type: "supplement", date: "2026-09-25", modified_at: "2026-09-25T08:00:00", size_bytes: 300 },
  { id: "s2", name: "Supplement_Report_2026-09-24_08-00-00.html", label: "2026-09-24 · 08:00", source: "arxiv", source_label: "arXiv", type: "supplement", date: "2026-09-24", modified_at: "2026-09-24T08:00:00", size_bytes: 300 },
];
const logs = [
  { id: "l1", name: "run-one.log", category: "run", modified_at: "2026-09-25T08:00:00", size_bytes: 120 },
  { id: "l2", name: "run-two.log", category: "run", modified_at: "2026-09-24T08:00:00", size_bytes: 110 },
];

function logDirectoryFixture(items, params) {
  const offset = Number(params.get("offset") || 0);
  const limit = Number(params.get("limit"));
  const category = params.get("category");
  const kind = params.get("kind");
  const rows = items.map((item) => {
    const stem = path.basename(item.name).replace(/\.log(?:\.\d.*)?$/, "").toLowerCase();
    const kinds = Object.keys(logKindLabels[item.category] || {}).sort((a, b) => b.length - a.length);
    const matched = kinds.find((id) => stem === id || stem.startsWith(id + "_"));
    return { ...item, kind: matched || (item.category === "system" ? "" : "uncategorized") };
  });
  const page = (rows) => ({ items: rows.slice(offset, offset + limit), total: rows.length, offset, limit });
  if (params.get("grouped") === "1") return {
    groups: Object.fromEntries(["system", "run", "other"].map((key) => {
      const files = rows.filter((item) => item.category === key);
      return [key, { ...page(files), kinds: Object.entries(logKindLabels[key] || {}).map(([id, label]) => ({ id, label })) }];
    })),
    selected: rows.find((item) => item.id === params.get("selected")) || null,
    latest: rows.find((item) => item.category !== "system") || null,
  };
  return page(rows.filter((item) => item.category === category && (!kind || item.kind === kind)));
}

function logContentFixture(raw, version = "0".repeat(32)) {
  return { version, bytes: Buffer.from(raw), rows: raw.match(/[^\r\n]*(?:\r\n|[\r\n])|[^\r\n]+$/g) || [] };
}

function serveLogFixture(route, params, { version, bytes, rows }) {
  assert.equal(params.get("view"), "chunk");
  if (params.has("version") && params.get("version") !== version) {
    return route.fulfill({ status: 409, json: { detail: "Synthetic log changed." } });
  }
  const blockSize = 256 * 1024;
  const rowLimit = 160;
  if (params.has("block")) {
    const offset = Number(params.get("block")) * blockSize;
    return route.fulfill({ contentType: "application/octet-stream", body: bytes.subarray(offset, offset + blockSize) });
  }
  if (params.has("before")) return route.fulfill({ json: { traceback: false } });
  const start = Math.max(0, rows.length - rowLimit);
  const indexes = params.has("lines") ? params.get("lines").split(",").map(Number) : rows.slice(start).map((_, index) => start + index).reverse();
  assert(indexes.length <= rowLimit);
  let remaining = blockSize;
  const selected = [];
  for (const index of indexes) {
    const size = Buffer.byteLength(rows[index]);
    if (size > remaining) break;
    selected.push([index, rows[index]]);
    remaining -= size;
  }
  if (!params.has("lines")) selected.reverse();
  return route.fulfill({ json: { version, size: bytes.length, total: rows.length, block_size: blockSize, row_limit: rowLimit, rows: selected } });
}

function serveStatic(request, response) {
  const requested = new URL(request.url, "http://localhost").pathname;
  const name = requested === "/" ? "index.html" : requested.startsWith("/assets/") ? requested.slice("/assets/".length) : "";
  const file = name ? path.resolve(staticRoot, name) : "";
  if (!file.startsWith(staticRoot + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    response.writeHead(404).end("Not found");
    return;
  }
  const contentType = name.endsWith(".js") ? "text/javascript" : name.endsWith(".css") ? "text/css" : name.endsWith(".svg") ? "image/svg+xml" : name.endsWith(".png") ? "image/png" : name.endsWith(".woff2") ? "font/woff2" : "text/html";
  const headers = { "Content-Type": contentType };
  if (name.startsWith("vendor/katex/")) headers["Access-Control-Allow-Origin"] = "*";
  response.writeHead(200, headers);
  fs.createReadStream(file).pipe(response);
}

async function setSelectValue(page, selector, value) {
  await page.locator(selector).evaluate((select, nextValue) => {
    select.value = nextValue;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  }, value);
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function contrastRatio(foreground, background) {
  const luminance = (hex) => hex.trim().slice(1).match(/../g)
    .map((channel) => parseInt(channel, 16) / 255)
    .map((channel) => channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4)
    .reduce((sum, channel, index) => sum + channel * [.2126, .7152, .0722][index], 0);
  const values = [luminance(foreground), luminance(background)];
  return (Math.max(...values) + .05) / (Math.min(...values) + .05);
}

function roleCapabilities(role) {
  return { configure: role !== "guest", manage_env: ["owner", "advanced"].includes(role), manage_roles: role === "owner", manage_accounts: ["owner", "advanced"].includes(role), create_accounts: role !== "guest", download_config: role !== "guest" };
}

async function assertPageSizeControl(scope, language, selectedSize) {
  const control = scope.locator(".page-size-control");
  const name = language === "en" ? "Rows per page" : "每页";
  await control.waitFor({ state: "visible" });
  assert.equal(await scope.getByRole("group", { name, exact: true }).and(control).count(), 1);
  const buttons = control.getByRole("button");
  assert.deepEqual(await buttons.allTextContents(), ["5", "10", "20"]);
  assert.deepEqual(await buttons.evaluateAll((nodes) => nodes.map((button) => [
    Number(button.dataset.pageSize), button.getAttribute("aria-pressed"),
  ])), [5, 10, 20].map((size) => [size, String(size === selectedSize)]));
  const tops = await buttons.evaluateAll((nodes) => nodes.map((button) => button.getBoundingClientRect().top));
  assert(Math.max(...tops) - Math.min(...tops) <= 1, "Page size choices must stay on one row");
  assert.equal(await scope.locator(".pager select").count(), 0);

  const navigation = scope.locator(".pager-navigation");
  assert.match(await navigation.locator(".pager-summary").textContent(), /\d[^·]*·\D*\d/);
  const labels = language === "en" ? ["Previous", "Next"] : ["上一页", "下一页"];
  const arrows = await navigation.locator(".pager-arrows > button.pager-arrow").evaluateAll((nodes) => nodes.map((button) => {
    const { width, height, top } = button.getBoundingClientRect();
    const icon = button.querySelector('svg[aria-hidden="true"]')?.getBoundingClientRect();
    return { name: button.getAttribute("aria-label"), title: button.title, text: button.textContent.trim(), width, height, top, icon: icon?.width > 0 && icon.height > 0 };
  }));
  assert.deepEqual(arrows.map(({ name, title, text, icon }) => ({ name, title, text, icon })), labels.map((label) => ({ name: label, title: label, text: "", icon: true })));
  assert(arrows.every(({ width, height }) => width >= 32 && height >= 32 && Math.abs(width - height) <= 1), "Pager arrows need square hit areas");
  assert(Math.abs(arrows[0].width - arrows[1].width) <= 1 && Math.abs(arrows[0].top - arrows[1].top) <= 1, "Pager arrows must share one row and equal widths");
}

async function assertNativeTable(wrapper, { columns, label = "Table", scroll = false } = {}) {
  const table = wrapper.locator("table").first();
  await table.waitFor({ state: "visible" });
  const structure = await table.evaluate((node) => {
    const headers = Array.from(node.tHead.rows[0].cells);
    const row = Array.from(node.tBodies[0].rows).find((item) => item.cells.length === headers.length && Array.from(item.cells).every((cell) => cell.colSpan === 1));
    const bounds = (cell) => { const rect = cell.getBoundingClientRect(); return { left: rect.left, right: rect.right }; };
    return {
      table: getComputedStyle(node).display, head: getComputedStyle(node.tHead).display,
      body: getComputedStyle(node.tBodies[0]).display, row: row && getComputedStyle(row).display,
      headers: headers.map(bounds), cells: row ? Array.from(row.cells, bounds) : [],
    };
  });
  assert.equal(structure.table, "table", `${label} must keep its table layout`);
  assert.equal(structure.head, "table-header-group", `${label} must retain visible column headers`);
  assert.equal(structure.body, "table-row-group", `${label} must retain table rows`);
  if (columns) assert.equal(structure.headers.length, columns, `${label} column count`);
  if (structure.cells.length) {
    assert.equal(structure.row, "table-row");
    structure.cells.forEach((cell, index) => {
      assert(Math.abs(cell.left - structure.headers[index].left) <= 1 && Math.abs(cell.right - structure.headers[index].right) <= 1, `${label} column ${index + 1} must align with its header`);
    });
  }
  assert.equal(await table.locator(".table-cell-label:visible").count(), 0, `${label} must not repeat headers as card labels`);
  if (!scroll) return;
  await wrapper.evaluate((node) => { (node.querySelector(":scope > .table-scroll") || node).scrollLeft = 0; });
  const before = await wrapper.evaluate((node) => {
    const scroller = node.querySelector(":scope > .table-scroll") || node;
    const first = node.querySelector("th").getBoundingClientRect();
    const pager = node.querySelector(".pager")?.getBoundingClientRect();
    return { first: first.left, pager: pager ? { left: pager.left, width: pager.width } : null, content: scroller.scrollWidth, width: scroller.clientWidth, overflow: getComputedStyle(scroller).overflowX };
  });
  assert(before.content > before.width + 1, `${label} must have real horizontal content to inspect`);
  assert(["auto", "scroll"].includes(before.overflow), `${label} must use a native horizontal scrollbar`);
  await wrapper.evaluate((node) => { const scroller = node.querySelector(":scope > .table-scroll") || node; scroller.scrollLeft = scroller.scrollWidth; });
  const after = await wrapper.evaluate((node) => {
    const scroller = node.querySelector(":scope > .table-scroll") || node;
    const rect = node.getBoundingClientRect();
    const first = node.querySelector("th").getBoundingClientRect();
    const last = node.querySelector("thead tr").lastElementChild.getBoundingClientRect();
    const pager = node.querySelector(".pager")?.getBoundingClientRect();
    const controls = Array.from(node.querySelectorAll(".pager button"), (control) => { const box = control.getBoundingClientRect(); return { left: box.left, right: box.right }; });
    return { scroll: scroller.scrollLeft, left: rect.left, right: rect.right, first: first.left, last: { left: last.left, right: last.right }, pager: pager ? { left: pager.left, right: pager.right, width: pager.width } : null, controls };
  });
  assert(after.scroll > 0 && after.first < before.first, `${label} content must actually move horizontally`);
  assert(after.last.right <= after.right + 1 && after.last.right > after.left, `${label} last column must be reachable`);
  if (before.pager) {
    assert(Math.abs(after.pager.left - before.pager.left) <= 1, `${label} pagination must stay in the visible width while scrolling`);
    assert(after.pager.width <= before.width + 1 && after.pager.left >= after.left - 1 && after.pager.right <= after.right + 1, `${label} pagination must fit the scroll viewport`);
    assert(after.controls.every((control) => control.left >= after.left - 1 && control.right <= after.right + 1), `${label} pagination controls must all remain reachable`);
  }
  await wrapper.evaluate((node) => { (node.querySelector(":scope > .table-scroll") || node).scrollLeft = 0; });
}

async function assertNativeScrollColumns(wrapper) {
  const layout = await wrapper.evaluate((node) => {
    const header = node.querySelector(".native-scroll-table-header");
    const row = node.querySelector(".native-scroll-table-row");
    const positions = (parent) => Array.from(parent.children, (cell) => { const rect = cell.getBoundingClientRect(); return { left: rect.left, right: rect.right }; });
    return { display: getComputedStyle(header).display, headers: positions(header), cells: row ? positions(row) : [] };
  });
  assert.equal(layout.display, "grid", "Native scrolling lists must retain their column layout");
  layout.cells.forEach((cell, index) => assert(Math.abs(cell.left - layout.headers[index].left) <= 1 && Math.abs(cell.right - layout.headers[index].right) <= 1, `Native scrolling list column ${index + 1} must align with its header`));
  if (layout.headers.length > 1) assert(layout.headers[1].left >= layout.headers[0].right - 1, "Native scrolling headers must remain side by side");
}

async function assertDropdownGutter(menu, label, expectOverflow = false) {
  await menu.waitFor({ state: "visible" });
  const layout = await menu.evaluate((list) => {
    const style = getComputedStyle(list);
    const last = list.lastElementChild;
    const initialScroll = list.scrollTop;
    const overflowing = list.scrollHeight > list.clientHeight;
    if (overflowing) list.scrollTop = list.scrollHeight;
    const bounds = list.getBoundingClientRect();
    const lastOption = last.getBoundingClientRect();
    const result = {
      gutter: style.scrollbarGutter,
      scrollbar: style.scrollbarWidth,
      overflowing,
      rightGap: bounds.right - parseFloat(style.borderRightWidth) - lastOption.right,
      reachesEnd: list.scrollTop > 0 && lastOption.bottom <= bounds.bottom,
    };
    list.scrollTop = initialScroll;
    return result;
  });
  assert.equal(layout.gutter, "auto", `${label} must reserve space only for a visible scrollbar`);
  assert.notEqual(layout.scrollbar, "none", `${label} must keep its native scrollbar`);
  assert.equal(layout.overflowing, expectOverflow, label);
  if (expectOverflow) assert(layout.reachesEnd, `${label} must scroll to the last option`);
  else assert(Math.abs(layout.rightGap) <= 1, `${label} options must reach the right border`);
}

async function assertReachable(control, label) {
  const bounds = await control.evaluate((node) => {
    const box = node.getBoundingClientRect();
    const centerX = box.left + box.width / 2;
    const centerY = box.top + box.height / 2;
    // Near-edge midpoints stay inside the control when its popover has rounded corners.
    const points = [[centerX, centerY], [box.right - 3, centerY], [centerX, box.bottom - 3]];
    const missed = points.filter(([x, y]) => !node.contains(document.elementFromPoint(x, y)));
    return { left: box.left, right: box.right, top: box.top, bottom: box.bottom, width: innerWidth, height: innerHeight, missed };
  });
  assert(bounds.left >= -1 && bounds.right <= bounds.width + 1 && bounds.top >= -1 && bounds.bottom <= bounds.height + 1 && bounds.missed.length === 0, `${label} must be visible and clickable without table clipping: ${JSON.stringify(bounds)}`);
}

async function assertSidebarTools(page) {
  assert.equal(await page.locator("#version-label, .brand-toggle-chevron, .brand-collapse-icon").count(), 0, "The sidebar brand should omit its old subtitle and decorative chevron");
  const brand = await page.locator("#brand-toggle").evaluate((button) => {
    const box = button.getBoundingClientRect();
    const title = button.querySelector("strong").getBoundingClientRect();
    return { label: button.getAttribute("aria-label"), tooltip: button.title, expanded: button.getAttribute("aria-expanded"), controls: button.getAttribute("aria-controls"), fits: title.left >= box.left && title.right <= box.right && title.top >= box.top && title.bottom <= box.bottom };
  });
  assert(brand.label && brand.tooltip === brand.label, "The brand toggle should retain its accessible tooltip without a chevron");
  assert.equal(brand.expanded, "true"); assert.equal(brand.controls, "sidebar-content"); assert.equal(brand.fits, true);
  assert.deepEqual(await page.locator(".sidebar-actions-group").evaluateAll((groups) => groups.map((group) => parseFloat(getComputedStyle(group).borderTopWidth))), [0, 0], "Sidebar button groups should retain spacing without separator lines");
  const controls = await page.locator(".appearance-actions > button").evaluateAll((buttons) => buttons.map((button) => {
    const box = button.getBoundingClientRect();
    const text = button.querySelector(".sidebar-tool-label");
    const labelBox = text?.getBoundingClientRect();
    return { id: button.id, label: button.getAttribute("aria-label"), title: button.getAttribute("title"), icons: button.querySelectorAll("svg").length, hiddenLabel: labelBox && labelBox.width <= 1 && labelBox.height <= 1, visible: box.width > 0 && box.height > 0, left: box.left, right: box.right, top: box.top, viewport: innerWidth };
  }));
  assert.deepEqual(controls.map((item) => item.id), ["theme-button", "palette-button", "glass-button", "language-button"]);
  for (const control of controls) {
    assert.equal(control.icons, 1, `${control.id} needs one visible icon`);
    assert(control.label && control.title === control.label, `${control.id} needs matching tooltip and accessible name`);
    if (control.visible) assert.equal(control.hiddenLabel, true, `${control.id} must keep its text visually hidden`);
  }
  const visible = controls.filter((item) => item.visible);
  assert.equal(visible.length, 4);
  visible.forEach((control, index) => {
    assert(Math.abs(control.top - visible[0].top) <= 1, "Sidebar icon buttons must stay in one row");
    assert(control.left >= 0 && control.right <= control.viewport, "Sidebar icon buttons must fit the viewport");
    if (index) assert(control.left >= visible[index - 1].right, "Sidebar icon buttons must not overlap");
  });
  const logout = await page.locator("#sidebar-user-card #logout-button").evaluate((button) => {
    const box = button.getBoundingClientRect();
    const text = button.querySelector(".sidebar-tool-label");
    const labelBox = text?.getBoundingClientRect();
    return { label: button.getAttribute("aria-label"), title: button.getAttribute("title"), icons: button.querySelectorAll("svg").length, hiddenLabel: labelBox && labelBox.width <= 1 && labelBox.height <= 1, visible: box.width > 0 && box.height > 0, left: box.left, right: box.right, viewport: innerWidth };
  });
  assert.equal(logout.icons, 1, "logout-button needs one visible icon");
  assert(logout.label && logout.title === logout.label, "logout-button needs matching tooltip and accessible name");
  assert.equal(logout.visible, true, "logout-button must remain visible inside the user identity card");
  assert.equal(logout.hiddenLabel, true, "logout-button must keep its text visually hidden");
  assert(logout.left >= 0 && logout.right <= logout.viewport, "logout-button must fit the viewport");
}

async function recordPageAnimations(page) {
  await page.evaluate(() => {
    window.__nativeElementAnimate ||= Element.prototype.animate;
    window.__pageAnimations = [];
    Element.prototype.animate = function (keyframes, options) {
      window.__pageAnimations.push({ id: this.id, duration: typeof options === "number" ? options : options?.duration, keyframes, scrollY: window.scrollY });
      return window.__nativeElementAnimate.call(this, keyframes, options);
    };
  });
}

// Navigation owns its requests and document position even while data is pending.
async function runNavigationTransitionChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 950 } });
  const failures = [];
  const requests = [];
  const gates = new Map();
  const activeGates = new Set();
  const destination = process.env.ADR_NAVIGATION_SCREENSHOT_DIR;
  if (destination) { assert(path.resolve(destination).startsWith("/tmp/")); fs.mkdirSync(destination, { recursive: true }); }
  let config = { research_context: "Synthetic navigation research", primary_keywords: ["quantum sensing"], daily_max_papers_per_run: 5, score_strategy: "core_relevance_v2", proxy_enabled: false, use_manual_keyword_library: true, notifications_enabled: true };
  const settings = () => ({ config: { ...config }, env: {}, secrets: {}, builtin_sources: [], current_version: "5.0" });
  const holdNext = (endpoint, method = "GET", payload, status = 200) => {
    const gate = { started: deferred(), release: deferred(), finished: deferred(), payload, status };
    gates.set(`${method} ${endpoint}`, gate);
    activeGates.add(gate);
    return gate;
  };
  const frames = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const settled = async () => {
    await frames();
    await page.evaluate(async () => {
      const targets = [document.querySelector("#page-root"), document.querySelector(".top-tab-indicator"), document.querySelector("#save-button")];
      await Promise.all(targets.flatMap((node) => node?.getAnimations() || []).map((animation) => animation.finished.catch(() => {})));
    });
    await frames();
  };
  const capture = async (name) => {
    if (!destination) return;
    await page.waitForFunction(() => !Array.from(document.querySelectorAll(".toast")).some((node) => node.getClientRects().length));
    await page.mouse.move(0, 0);
    await page.screenshot({ path: path.join(destination, name), animations: "disabled" });
  };
  page.on("pageerror", (error) => failures.push(error.message));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) { failures.push(`Unexpected external request: ${url.origin}`); return route.abort(); }
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const method = route.request().method();
    requests.push({ endpoint, method });
    const key = `${method} ${endpoint}`;
    const gate = gates.get(key);
    let payload;
    if (endpoint === "/api/auth/status") payload = { enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") };
    else if (endpoint === "/api/i18n") payload = { items: catalogueTranslations };
    else if (endpoint === "/api/version") payload = { current_version: "5.0", latest_version: "5.0", update_available: false, checked: false };
    else if (endpoint === "/api/settings") {
      if (method === "PUT" && (!gate || gate.status < 400)) config = { ...config, ...route.request().postDataJSON().config };
      payload = settings();
    } else if (endpoint === "/api/keyword-library/status") payload = { manual: { available: true, items: 1, terms: 1 }, reference: { available: false, items: 0, terms: 0 }, zotero: { available: false, items: 0, terms: 0 } };
    else if (endpoint.startsWith("/api/status/")) payload = { can_start: true, is_active: false, task: { state: "idle" }, queue: { pending: 0, retry: 0 }, backfill: { pending: 0, running: 0, completed: 0, failed: 0 } };
    else if (endpoint === "/api/trend/templates") payload = { items: [] };
    else if (endpoint === "/api/accounts") payload = { enabled: true, role: "owner", is_owner: true, capabilities: roleCapabilities("owner"), items: [{ username: "researcher", role_code: "owner", role: "管理员", is_owner: true, current: true }] };
    else { failures.push(`Unexpected navigation request: ${method} ${endpoint}`); payload = {}; }
    if (gate) { gates.delete(key); gate.started.resolve(); await gate.release.promise; payload = gate.payload || payload; }
    try { await route.fulfill({ status: gate?.status || 200, contentType: "application/json", body: JSON.stringify(payload) }); }
    finally { gate?.finished.resolve(); activeGates.delete(gate); }
  });
  const assertIndicator = async () => {
    await settled();
    const layout = await page.evaluate(() => {
      const active = document.querySelector('.top-tab[aria-selected="true"]');
      const indicator = document.querySelector(".top-tab-indicator");
      const tab = active.getBoundingClientRect();
      const marker = indicator.getBoundingClientRect();
      const tabs = document.querySelector("#top-tabs").getBoundingClientRect();
      const style = getComputedStyle(indicator);
      const motion = indicator._motion;
      return { tab: { left: tab.left, right: tab.right, width: tab.width }, marker: { left: marker.left, right: marker.right, width: marker.width }, tabs: { left: tabs.left, right: tabs.right }, hidden: indicator.getAttribute("aria-hidden"), focusable: Array.from(document.querySelectorAll(".top-tab")).filter((node) => node.tabIndex === 0).map((node) => node.dataset.page), active: active.dataset.page, overflow: document.documentElement.scrollWidth > innerWidth + 1, duration: Math.max(...style.transitionDuration.split(",").map(parseFloat)), motion: motion && { state: motion.playState, duration: motion.effect.getTiming().duration, frames: motion.effect.getKeyframes() }, reduced: matchMedia("(prefers-reduced-motion: reduce)").matches };
    });
    assert.equal(layout.hidden, "true", "The decorative tab marker must be hidden from assistive technology");
    assert(Math.abs(layout.marker.left - layout.tab.left) <= 1 && Math.abs(layout.marker.width - layout.tab.width) <= 1, `The marker must follow the active tab: ${JSON.stringify(layout)}`);
    assert(layout.tab.left >= layout.tabs.left - 1 && layout.tab.right <= layout.tabs.right + 1, "The active tab must remain reachable in the scrolling track");
    assert.deepEqual(layout.focusable, [layout.active], "The tablist needs one keyboard entry point");
    assert.equal(layout.overflow, false);
    assert(layout.duration <= 0.00001, "The marker must not animate layout width through CSS transitions");
    if (layout.reduced) assert(!layout.motion || layout.motion.state !== "running", "Reduced motion must disable the marker's movement");
    else if (layout.motion) {
      assert.equal(layout.motion.duration, 220);
      assert(layout.motion.frames.every((frame) => "transform" in frame && !("width" in frame) && !("left" in frame)), "The persistent marker must glide using transform-only keyframes");
    }
  };
  const waitForHeaderPinning = async (stuck) => {
    const result = await page.waitForFunction((expected) => {
      const shell = document.querySelector(".top-tabs-shell");
      const frame = shell.querySelector(".top-tabs-frame"), bounds = frame.getBoundingClientRect();
      const style = getComputedStyle(frame), active = frame.querySelector(".top-tab.is-active").getBoundingClientRect();
      const corners = [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomLeftRadius, style.borderBottomRightRadius].map(parseFloat);
      const masked = getComputedStyle(shell).backgroundColor === getComputedStyle(document.body).backgroundColor;
      const bottomEdge = style.boxShadow !== "none";
      // Read position, observer state and styles together: a class seen in an
      // earlier task can still belong to the previous scroll position.
      if (shell.classList.contains("is-stuck") !== expected) return false;
      if (expected) {
        if (scrollY <= 0 || document.querySelector(".top-tabs-sentinel").getBoundingClientRect().bottom > 1 || bounds.top !== 0 || !corners.every((radius) => radius > 0 && radius === corners[0]) || !masked || !bottomEdge) return false;
      } else if (scrollY !== 0 || corners[0] <= 0 || corners[0] !== corners[1] || corners.slice(2).some((radius) => radius !== 0) || masked || bottomEdge) return false;
      return { top: bounds.top, height: bounds.height, width: bounds.width, corners, masked,
        ownsCorners: [[bounds.left + 1, bounds.top + 1], [bounds.right - 1, bounds.bottom - 1]].every(([x, y]) => shell.contains(document.elementFromPoint(x, y))),
        buttonFits: active.top > bounds.top && active.bottom < bounds.bottom, bottomEdge };
    }, stuck);
    try { return await result.jsonValue(); } finally { await result.dispose(); }
  };
  const assertJoinedHeader = async () => {
    await page.evaluate(() => window.scrollTo(0, 0));
    await waitForHeaderPinning(false);
    await assertIndicator();
    const layout = await page.evaluate(() => {
      const bounds = (node) => { const rect = node.getBoundingClientRect(); return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, width: rect.width, height: rect.height }; };
      const tabs = document.querySelector("#top-tabs");
      const frame = tabs.closest(".top-tabs-frame");
      const root = document.querySelector("#page-root");
      const header = root.querySelector(".page-header");
      const title = header.querySelector("h1");
      const descriptions = Array.from(header.querySelectorAll(".page-description"), (node) => {
        const range = document.createRange();
        range.selectNodeContents(node);
        return { ...bounds(node), text: node.innerText.trim(), lines: range.getClientRects().length, fits: node.scrollWidth <= node.clientWidth + 1 };
      });
      const marker = document.querySelector(".top-tab-indicator");
      const markerStyle = getComputedStyle(marker);
      const tabsStyle = getComputedStyle(tabs);
      const frameStyle = getComputedStyle(frame);
      const headerStyle = getComputedStyle(header);
      const activeStyle = getComputedStyle(document.querySelector('.top-tab[aria-selected="true"]'));
      const trackStyle = getComputedStyle(document.querySelector(".top-tabs-track"));
      const corners = (style) => [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomRightRadius, style.borderBottomLeftRadius].map(parseFloat);
      const refreshBorders = Array.from(root.querySelectorAll(".refresh-row"), (node) => { const style = getComputedStyle(node); return [style.borderTopWidth, style.borderBottomWidth].map(parseFloat); });
      const glow = (node) => {
        const box = bounds(node), host = getComputedStyle(node), style = getComputedStyle(node, "::after");
        return { image: style.backgroundImage, width: parseFloat(style.width), height: parseFloat(style.height), radius: style.borderRadius, content: style.content, x: box.right - parseFloat(host.borderRightWidth) - parseFloat(style.right) - parseFloat(style.width), y: box.top + parseFloat(host.borderTopWidth) + parseFloat(style.top) };
      };
      return { tabs: bounds(tabs), frame: bounds(frame), frameScroll: [frame.scrollLeft, frame.scrollTop], root: bounds(root), header: bounds(header), title: bounds(title), titleText: title.textContent.trim(), titleHidden: title.hidden || title.getAttribute("aria-hidden") === "true" || getComputedStyle(title).display === "none", descriptions, viewport: innerWidth, language: document.documentElement.lang, page: state.page, marker: bounds(marker), markerCorners: corners(markerStyle), tabsCorners: corners(frameStyle), headerCorners: corners(headerStyle), seamBorders: [tabsStyle.borderBottomWidth, headerStyle.borderTopWidth].map(parseFloat), markerBackground: markerStyle.backgroundColor, tabsBackground: tabsStyle.backgroundColor, frameBackground: frameStyle.backgroundColor, headerBackground: headerStyle.backgroundColor, glow: { frame: glow(frame), header: glow(header) }, activeBackground: activeStyle.backgroundColor, activeShadow: activeStyle.boxShadow, trackBorder: [trackStyle.borderTopWidth, trackStyle.borderBottomWidth].map(parseFloat), trackLine: getComputedStyle(document.querySelector(".top-tabs-track"), "::before").content, refreshBorders, scrollY };
    });
    assert.equal(layout.scrollY, 0, "Joined header geometry is measured at the document's top");
    for (const part of [layout.frame, layout.root, layout.header]) assert(Math.abs(part.left - layout.tabs.left) <= 1 && Math.abs(part.right - layout.tabs.right) <= 1, `Tabs and header must share their horizontal edges: ${JSON.stringify(layout)}`);
    assert(Math.abs(layout.frame.top - layout.tabs.top) <= 1 && Math.abs(layout.frame.height - layout.tabs.height) <= 1, "The fixed frame must fit the scrolling tab strip");
    assert.deepEqual(layout.frameScroll, [0, 0], "Keyboard focus and tab scrolling must never scroll the decorative outer frame");
    assert(Math.abs(layout.tabs.bottom - layout.header.top) <= 1, `The tabs must join the header without a vertical gap: ${JSON.stringify(layout)}`);
    assert(layout.tabsCorners[0] > 0 && layout.tabsCorners[0] === layout.tabsCorners[1] && layout.tabsCorners.slice(2).every((radius) => radius === 0), "The outer card must round only the tabs' top corners");
    assert(layout.headerCorners.slice(0, 2).every((radius) => radius === 0) && layout.headerCorners.slice(2).every((radius) => radius === layout.tabsCorners[0]), "The header must complete the same rounded outer card");
    assert(layout.seamBorders.every((width) => width === 0), "The joined card must not draw an internal seam");
    assert.equal(layout.frameBackground, layout.headerBackground, "The tab frame and header should share one card surface");
    assert.equal(layout.tabsBackground, "rgba(0, 0, 0, 0)", "The scrolling tabs must leave the frame's original glow visible");
    assert.equal((layout.glow.frame.image.match(/radial-gradient\(/g) || []).length, 3, "The top frame must render the three-colour watercolor wash");
    assert.equal(layout.glow.frame.image, layout.glow.header.image, "Both card regions must display the same watercolor gradients");
    for (const glow of Object.values(layout.glow)) {
      assert(Math.abs(glow.width - layout.frame.width) <= 1, "Watercolor wash should span the full header width without circular clipping");
      assert(glow.height > layout.frame.height, "Watercolor wash should extend across both the tabs and header");
      assert.equal(glow.radius, "0px"); assert.equal(glow.content, '\"\"');
    }
    assert(Math.abs(layout.glow.frame.x - layout.glow.header.x) <= 1 && Math.abs(layout.glow.frame.y - layout.glow.header.y) <= 1, `The watercolor wash must stay aligned across the whole card, including after horizontal tab scrolling: ${JSON.stringify(layout.glow)}`);
    assert(layout.markerCorners.every((radius) => radius > 0), "The selected tab must have a rounded capsule on all four corners");
    assert.notEqual(layout.markerBackground, layout.headerBackground, "The inner selected capsule must remain distinct from its card");
    assert(layout.marker.top > layout.tabs.top && layout.marker.bottom <= layout.tabs.bottom + 1, "The selected capsule must fit inside the outer card");
    assert.equal(layout.activeBackground, "rgba(0, 0, 0, 0)", "The selected tab control must not cover the persistent marker with a separate button background");
    assert.equal(layout.activeShadow, "none", "The selected tab must not retain a separate button shadow");
    assert(layout.trackBorder.every((width) => width === 0), "The track must not retain an independent capsule frame");
    assert(["none", "normal"].includes(layout.trackLine), "The inner track must not draw the old folder baseline");
    assert(layout.refreshBorders.flat().every((width) => width === 0), "Refresh controls must not retain separator borders");
    assert(layout.titleText && !layout.titleHidden, "The page title must remain available to assistive technology");
    assert(layout.title.width <= 1 && layout.title.height <= 1, "The semantic title must not duplicate the visual tab heading");
    assert.equal(layout.descriptions.length, 1, "The joined header must contain one page description");
    const [description] = layout.descriptions;
    assert(description.text && description.text !== layout.titleText && description.lines > 0, "The page description must be visible and describe the page");
    assert(description.fits && description.left >= layout.header.left && description.right <= layout.header.right
      && description.top >= layout.header.top && description.bottom <= layout.header.bottom, "The page description must fit inside the joined header");
    if (layout.viewport === 320 && layout.language === "en" && layout.page === "notifications") {
      assert(description.lines > 1, "The English notifications description must wrap at narrow widths");
    }
    assert.equal(await page.getByRole("heading", { level: 1 }).count(), 1);
  };
  const assertSkeleton = async (selector = "#page-root .loading-skeleton") => {
    const skeleton = page.locator(selector).first();
    await skeleton.waitFor();
    assert.match(await skeleton.innerText(), /读取|加载|Loading|Reading/i, "Loading content must retain a readable status");
    assert.equal(await skeleton.getByRole("status").count(), 1, "Loading progress must have a readable status region");
    assert(await skeleton.locator('[aria-hidden="true"]').count() > 0, "Skeleton shapes must be decorative");
    assert.equal(await skeleton.evaluate((node) => node.classList.contains("loading")), true);
    return skeleton;
  };
  const assertPinnedHeader = async () => {
    const before = await page.locator(".top-tabs-shell").boundingBox();
    await page.evaluate(() => {
      const shell = document.querySelector(".top-tabs-shell");
      window.scrollTo(0, window.scrollY + shell.getBoundingClientRect().top + 150);
    });
    const pinned = await waitForHeaderPinning(true);
    assert.equal(pinned.top, 0, "The tab strip must remain pinned to the viewport top");
    assert.equal(pinned.height, before.height, "Pinning must not resize the tab strip or move page content");
    assert.equal(pinned.width, before.width);
    assert(pinned.corners.every((radius) => radius > 0 && radius === pinned.corners[0]), `Pinned tabs must round all four corners: ${JSON.stringify(pinned)}`);
    assert(pinned.masked && pinned.ownsCorners, "Scrolling page content must not show through the pinned strip's corners");
    assert(pinned.buttonFits && pinned.bottomEdge, "The pinned card must retain its bottom edge without clipping its controls");
    return async () => {
      await assertJoinedHeader();
    };
  };
  const assertUnchangedSelectKeepsFocus = async (selector) => {
    const select = page.locator(selector);
    const wrapper = select.locator("..");
    await wrapper.locator("summary").click();
    await wrapper.locator('[data-pretty-index="0"]').focus();
    const unchanged = await select.evaluate(async (node) => {
      const host = node.closest(".pretty-select");
      const options = Array.from(host.querySelectorAll('[data-pretty-index]'));
      const focused = document.activeElement;
      const value = node.value;
      refreshPrettySelect(node);
      applyLocale(host);
      refreshPrettySelect(node);
      await Promise.resolve();
      return { sameOptions: options.every((option, index) => option === host.querySelectorAll('[data-pretty-index]')[index]), sameFocus: document.activeElement === focused, sameValue: node.value === value };
    });
    assert.deepEqual(unchanged, { sameOptions: true, sameFocus: true, sameValue: true }, "Refreshing unchanged select options must preserve their DOM, focus, and value");
    await page.keyboard.press("Escape");
  };
  const assertQueuedPinningTransitions = async () => {
    for (const finalPinned of [true, false]) {
      await page.evaluate((pinned) => window.scrollTo(0, pinned ? scrollY + document.querySelector(".top-tabs-shell").getBoundingClientRect().top + 150 : 0), finalPinned);
      await waitForHeaderPinning(finalPinned);
      await page.evaluate(() => { window.__pinningDelivery.hold = true; window.__pinningDelivery.entries = []; });
      // Queue real viewport crossings in both directions before delivering
      // one observer task, as can happen when rendering outpaces its callback.
      for (const pinned of [!finalPinned, finalPinned]) {
        const count = await page.evaluate((nextPinned) => {
          const delivery = window.__pinningDelivery;
          const target = nextPinned ? scrollY + document.querySelector(".top-tabs-shell").getBoundingClientRect().top + 150 : 0;
          window.scrollTo(0, target);
          return delivery.entries.length + 1;
        }, pinned);
        await page.waitForFunction((minimum) => window.__pinningDelivery.entries.length >= minimum, count);
      }
      const final = await page.evaluate(() => {
        const delivery = window.__pinningDelivery;
        const entries = delivery.entries.splice(0);
        delivery.hold = false;
        delivery.callback(entries, delivery.observer);
        const shell = document.querySelector(".top-tabs-shell");
        const style = getComputedStyle(shell.querySelector(".top-tabs-frame"));
        return { intersections: entries.map((entry) => entry.isIntersecting), stuck: shell.classList.contains("is-stuck"),
          scrollY, sentinelTop: document.querySelector(".top-tabs-sentinel").getBoundingClientRect().top,
          corners: [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomLeftRadius, style.borderBottomRightRadius].map(parseFloat),
          masked: getComputedStyle(shell).backgroundColor === getComputedStyle(document.body).backgroundColor };
      });
      assert.deepEqual(final.intersections, [finalPinned, !finalPinned], "The regression must deliver both actual viewport crossings in one ordered batch");
      assert.equal(final.stuck, finalPinned, `The last observed position must determine pinning: ${JSON.stringify(final)}`);
      assert.equal(final.masked, finalPinned);
      assert.deepEqual(final.corners, finalPinned ? [18, 18, 18, 18] : [18, 18, 0, 0]);
      await waitForHeaderPinning(finalPinned);
    }
    console.log("Pinned header observer passed (both directions of queued viewport crossings, rounded corners and masking).");
  };
  try {
    await page.addInitScript(() => {
      const NativeObserver = window.IntersectionObserver;
      const delivery = window.__pinningDelivery = { hold: false, entries: [] };
      window.IntersectionObserver = class extends NativeObserver {
        constructor(callback, options) {
          super((entries, observer) => {
            if (!entries.some((entry) => entry.target.matches(".top-tabs-sentinel"))) return callback(entries, observer);
            delivery.callback = callback;
            delivery.observer = observer;
            if (delivery.hold) delivery.entries.push(...entries);
            else callback(entries, observer);
          }, options);
        }
      };
    });
    await page.goto(`${base}/#configuration/advanced`);
    await page.locator('[data-field="pdf_parser_mode"]').waitFor();
    await settled();
    await assertJoinedHeader();
    const restoreInitialHeader = await assertPinnedHeader();
    await assertQueuedPinningTransitions();
    await restoreInitialHeader();
    await page.evaluate(() => {
      window.__tabTrack = document.querySelector(".top-tabs-track");
      window.__tabIndicator = document.querySelector(".top-tab-indicator");
      window.__tabNodes = Array.from(document.querySelectorAll(".top-tab"));
      const bounds = document.querySelector("#page-root").getBoundingClientRect();
      window.__navigationHorizontal = { left: bounds.left, width: bounds.width };
      window.scrollTo(0, 1600);
    });
    await frames();
    assert(await page.evaluate(() => scrollY > 1000), "The transition must start from a genuinely scrolled long page");
    await recordPageAnimations(page);
    await page.evaluate(() => {
      window.__navigationFrames = [];
      window.__sampleNavigation = true;
      const sample = () => {
        if (!window.__sampleNavigation) return;
        const root = document.querySelector("#page-root").getBoundingClientRect();
        const header = document.querySelector(".page-header")?.getBoundingClientRect();
        const tabs = document.querySelector("#top-tabs").getBoundingClientRect();
        window.__navigationFrames.push({ page: state.page, scrollY, rootY: root.y, rootX: root.x, rootWidth: root.width, headerX: header?.x, headerY: header?.y, tabsX: tabs.x, tabsWidth: tabs.width, viewport: innerWidth });
        requestAnimationFrame(sample);
      };
      requestAnimationFrame(sample);
    });
    const scoring = holdNext("/api/keyword-library/status");
    await page.evaluate(() => {
      window.__pageAnimationReads = 0;
      window.__nativeGetAnimations = Element.prototype.getAnimations;
      Element.prototype.getAnimations = function (...args) {
        if (this.id === "page-root") window.__pageAnimationReads += 1;
        return window.__nativeGetAnimations.apply(this, args);
      };
    });
    await page.locator('[data-page="scoring"]').click();
    await scoring.started.promise;
    await assertSkeleton("#keyword-library-sources .loading-skeleton");
    assert.equal(await page.evaluate(() => scrollY), 0, "Navigation must reset scroll before its response arrives");
    const pendingAnimations = await page.evaluate(() => window.__pageAnimations.filter((item) => item.id === "page-root"));
    assert.equal(pendingAnimations.length, 1, "The shell should fade in while data is still pending");
    assert.equal(pendingAnimations[0].duration, 150);
    assert.equal(pendingAnimations[0].scrollY, 0);
    assert.deepEqual(pendingAnimations[0].keyframes.map((frame) => frame.opacity), [.9, 1], "The entrance should use a gentle opacity change");
    assert(pendingAnimations[0].keyframes.every((frame) => "opacity" in frame && !("transform" in frame)), "Page entrance must change opacity without moving the layout");
    const animationReads = await page.evaluate(() => { Element.prototype.getAnimations = window.__nativeGetAnimations; return window.__pageAnimationReads; });
    assert.equal(animationReads, 0, "Navigation must not query page animations and force outgoing-page styles to flush");
    await page.waitForFunction(() => window.__navigationFrames.filter((row) => row.page === "scoring").length >= 3);
    const markerAnimations = await page.evaluate(() => window.__pageAnimations.filter((item) => item.id === "" && item.keyframes.some((frame) => String(frame.transform).includes("scaleX"))));
    assert(markerAnimations.length > 0 && markerAnimations.every((animation) => animation.duration === 220 && animation.keyframes.every((frame) => "transform" in frame && !("width" in frame))), "A real tab click must animate the persistent capsule through transforms");
    await capture("navigation-loading-zh.png");
    scoring.release.resolve(); await scoring.finished.promise;
    await page.locator('[data-field="use_manual_keyword_library"]').waitFor();
    await settled();
    const geometry = await page.evaluate(() => { window.__sampleNavigation = false; return window.__navigationFrames.filter((row) => row.page === "scoring"); });
    assert(geometry.length >= 3);
    assert(geometry.every((row) => row.scrollY === 0 && Math.abs(row.headerY - geometry[0].headerY) <= 1 && Math.abs(row.rootY - geometry[0].rootY) <= 1 && row.rootWidth === geometry[0].rootWidth && row.viewport === geometry[0].viewport), `Pending and completed content must keep the header and viewport stable: ${JSON.stringify(geometry)}`);
    const outgoing = await page.evaluate(() => window.__navigationHorizontal);
    assert(geometry.every((row) => Math.abs(row.rootX - outgoing.left) <= 1 && Math.abs(row.headerX - outgoing.left) <= 1 && Math.abs(row.tabsX - outgoing.left) <= 1 && Math.abs(row.rootWidth - outgoing.width) <= 1 && Math.abs(row.tabsWidth - outgoing.width) <= 1), "Changing long pages must keep navigation and header horizontal geometry stable");
    assert.equal(await page.evaluate(() => window.__pageAnimations.filter((item) => item.id === "page-root").length), 1, "Finishing a request must not replay the whole-page animation");
    assert.equal(await page.evaluate(() => window.__tabTrack === document.querySelector(".top-tabs-track") && window.__tabIndicator === document.querySelector(".top-tab-indicator") && window.__tabNodes.every((node, index) => node === document.querySelectorAll(".top-tab")[index])), true, "Same-group navigation must reuse the track, marker, and tab controls");
    assert.equal(await page.locator("#page-root > .section-card").first().evaluate((node) => getComputedStyle(node).contentVisibility), "visible", "Page cards must not estimate their height while switching tabs");
    await assertJoinedHeader();
    await assertUnchangedSelectKeepsFocus('[data-field="score_strategy"]');

    // Exercise both real cancellation and a late response whose transport could
    // no longer be cancelled; neither may replace the current DOM or settings.
    for (const uncancellable of [false, true]) {
      const oldContext = await page.evaluate(() => state.settings.config.research_context);
      const stale = holdNext("/api/settings", "GET", { ...settings(), config: { ...config, research_context: "Stale navigation response" } });
      if (uncancellable) await page.evaluate(() => {
        const nativeFetch = window.fetch;
        window.fetch = function (input, options = {}) {
          if (String(input) === "/api/settings") { window.fetch = nativeFetch; return nativeFetch.call(this, input, { ...options, signal: undefined }); }
          return nativeFetch.call(this, input, options);
        };
      });
      await page.locator('[data-page="advanced"]').click();
      await stale.started.promise;
      await assertSkeleton();
      const shortShell = await page.evaluate(() => {
        const tabs = document.querySelector("#top-tabs").getBoundingClientRect();
        const header = document.querySelector(".page-header").getBoundingClientRect();
        return { tabsX: tabs.x, headerX: header.x, width: header.width, scrollable: document.documentElement.scrollHeight > innerHeight };
      });
      assert.equal(shortShell.scrollable, false, "The delayed advanced request must exercise a genuinely short page shell");
      assert(Math.abs(shortShell.tabsX - outgoing.left) <= 1 && Math.abs(shortShell.headerX - outgoing.left) <= 1 && Math.abs(shortShell.width - outgoing.width) <= 1, "Removing the document scrollbar for a short shell must not shift the joined header sideways");
      assert.match(await page.locator(".page-header h1").innerText(), /高级设置/);
      const aborted = uncancellable ? null : page.waitForEvent("requestfailed", { predicate: (request) => new URL(request.url()).pathname === "/api/settings" });
      await page.locator('[data-page="notifications"]').click();
      if (aborted) await aborted;
      await settled();
      stale.release.resolve(); await stale.finished.promise; await frames();
      assert.equal(await page.locator(".page-header h1").innerText(), "通知");
      assert.equal(await page.locator('[data-field="pdf_parser_mode"]').count(), 0, "An old advanced renderer must not overwrite the newly selected page");
      assert.equal(await page.evaluate(() => state.settings.config.research_context), oldContext, "A superseded settings read must not mutate shared settings");
    }

    await recordPageAnimations(page);
    const noOp = await page.evaluate(() => { window.__noOpHeader = document.querySelector(".page-header"); return state.renderToken; });
    const requestCount = requests.length;
    await page.locator('[data-page="notifications"]').click();
    await page.locator('[data-group="configuration"]').click();
    await frames();
    assert.equal(await page.evaluate(() => state.renderToken), noOp, "Clicking the active tab or group must not start another render");
    assert.equal(await page.evaluate(() => window.__noOpHeader === document.querySelector(".page-header")), true);
    assert.equal(requests.length, requestCount);
    assert.equal(await page.evaluate(() => window.__pageAnimations.length), 0);

    await page.locator('[data-group="run"]').click();
    await page.locator("#daily-status-content").waitFor();
    const selectedGroup = page.locator('#group-navigation .group-button.is-active');
    assert.equal(await selectedGroup.getAttribute("data-group"), "run");
    assert.equal(await selectedGroup.evaluate((node) => getComputedStyle(node, "::before").content), "none");
    for (const [key, expected] of [
      ["End", "keyword_tracker"], ["ArrowLeft", "trend_tasks"], ["Home", "daily_research"],
      ["ArrowLeft", "keyword_tracker"], ["ArrowRight", "daily_research"], ["ArrowRight", "past_daily"],
    ]) {
      await page.locator('.top-tab[aria-selected="true"]').press(key);
      await page.waitForFunction((expected) => document.querySelector('.top-tab[aria-selected="true"]')?.dataset.page === expected, expected);
      assert.equal(await page.evaluate(() => document.activeElement.dataset.page), expected, `${key} should move focus with selection`);
      await assertJoinedHeader();
    }

    await page.locator('[data-group="configuration"]').click();
    const context = page.locator('[data-field="research_context"]');
    await context.waitFor();
    const buttonPaint = () => page.locator("#save-button").evaluate((button) => {
      const reference = document.createElement("button"); reference.className = "primary-button"; reference.style.visibility = "hidden"; document.body.append(reference);
      const paint = (node) => { const style = getComputedStyle(node); return [style.backgroundColor, style.backgroundImage, style.color]; };
      const value = { save: paint(button), primary: paint(reference) }; reference.remove(); return value;
    });
    const appearances = [
      ["light", null], ["dark", "#theme-button"], ["blue-dark", "#palette-button"], ["blue", "#theme-button"],
      ["yellow", "#palette-button"], ["yellow-dark", "#theme-button"],
    ];
    for (const [theme, control] of appearances) {
      if (control) await page.locator(control).click();
      assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
      await page.mouse.move(0, 0); await settled();
      await assertJoinedHeader();
      const clean = await buttonPaint();
      assert.notDeepEqual(clean.save, clean.primary, "A clean save button should use the neutral treatment");
      await context.fill(`Synthetic ${theme} navigation notes`);
      await settled();
      assert.equal(await page.locator("#save-button").evaluate((node) => node.classList.contains("has-unsaved")), true);
      const dirty = await buttonPaint();
      assert.deepEqual(dirty.save, dirty.primary, "Unsaved settings should use the current theme's primary treatment");
      if (theme === "light") await capture("navigation-dirty-zh.png");
      if (theme === "light") {
        const savedContext = config.research_context;
        const failedSave = holdNext("/api/settings", "PUT", { detail: "Synthetic save unavailable" }, 503);
        await page.locator("#save-button").click(); await failedSave.started.promise;
        failedSave.release.resolve(); await failedSave.finished.promise;
        await page.locator(".toast.error", { hasText: "Synthetic save unavailable" }).waitFor();
        await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("is-busy"));
        await frames();
        assert.equal(await context.inputValue(), `Synthetic ${theme} navigation notes`);
        assert.equal(config.research_context, savedContext, "A failed save must not acknowledge pending changes");
        assert.equal(await page.locator("#save-button").evaluate((node) => node.classList.contains("has-unsaved")), true);
        assert.deepEqual(failures, [], "An actual Save click must report failure without an unhandled rejection");
      }
      const saving = holdNext("/api/settings", "PUT");
      await page.locator("#save-button").click(); await saving.started.promise;
      assert.equal(await page.locator("#save-button").isDisabled(), true);
      assert.equal(await page.locator("#save-button").evaluate((node) => node.classList.contains("is-busy")), true);
      assert.match(await page.locator("#save-button").innerText(), /保存中|Saving/);
      saving.release.resolve(); await saving.finished.promise;
      await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("has-unsaved"));
    }
    await page.locator("#palette-button").click();
    await page.locator("#theme-button").click();
    await page.locator('[data-page="advanced"]').click();
    await page.locator('[data-field="pdf_parser_mode"]').waitFor(); await settled();
    await page.evaluate(() => window.scrollTo(0, 600)); await frames();
    await recordPageAnimations(page);
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "en");
    await page.locator('[data-field="pdf_parser_mode"]').waitFor(); await settled();
    assert.equal(await page.evaluate(() => scrollY), 600, "Language changes must preserve the reader's position");
    assert.equal(await page.evaluate(() => window.__pageAnimations.filter((item) => item.id === "page-root").length), 0, "preserveScroll renders must not animate");
    await assertUnchangedSelectKeepsFocus('[data-field="pdf_parser_mode"]');

    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.locator('[data-page="notifications"]').click();
    await settled(); await recordPageAnimations(page);
    const reduced = holdNext("/api/settings");
    await page.locator('[data-page="advanced"]').click(); await reduced.started.promise;
    const skeleton = await assertSkeleton();
    const shimmer = await skeleton.evaluate((node) => [node, ...node.querySelectorAll("*")].flatMap((item) => [null, "::before", "::after"].map((pseudo) => {
      const style = getComputedStyle(item, pseudo); return { name: style.animationName, duration: parseFloat(style.animationDuration) };
    })));
    assert(shimmer.every((style) => style.name === "none" || style.duration <= 0.00001), "Reduced motion must disable skeleton shimmer");
    assert.equal(await page.evaluate(() => window.__pageAnimations.filter((item) => item.id === "page-root").length), 0);
    await capture("navigation-loading-en.png");
    reduced.release.resolve(); await reduced.finished.promise;
    await page.locator('[data-field="pdf_parser_mode"]').waitFor();
    for (const language of ["en", "zh-CN"]) {
      await page.setViewportSize({ width: 1440, height: 950 });
      await page.waitForFunction(() => !document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
      if (await page.locator("html").getAttribute("lang") !== language) {
        await page.locator("#language-button").click();
        await page.waitForFunction((language) => document.documentElement.lang === language, language);
        await settled();
      }
      await page.locator('[data-page="notifications"]').click();
      await settled();
      for (const [theme, control] of appearances) {
        await page.setViewportSize({ width: 1440, height: 950 });
        await page.waitForFunction(() => !document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
        if (control) await page.locator(control).click();
        assert.equal(await page.locator("html").getAttribute("data-theme"), theme);
        if (theme === "blue") {
          const label = language === "en" ? "Pale yellow theme" : "淡黄色主题";
          assert.equal(await page.locator("#palette-button").getAttribute("aria-label"), label);
          assert.equal(await page.locator("#palette-button").getAttribute("title"), label);
        }
        for (const width of [1440, 390, 320]) {
          await page.setViewportSize({ width, height: 950 }); await frames();
          await assertJoinedHeader();
          if (width === 320) {
            const scroller = await page.locator("#top-tabs").evaluate((node) => { node.scrollLeft = 0; return { content: node.scrollWidth, width: node.clientWidth, overflow: getComputedStyle(node).overflowX }; });
            assert(scroller.content > scroller.width && ["auto", "scroll"].includes(scroller.overflow), "Narrow tabs need a real native horizontal scroll area");
            await page.locator('[data-page="advanced"]').click();
            await page.locator('[data-field="pdf_parser_mode"]').waitFor();
            assert(await page.locator("#top-tabs").evaluate((node) => node.scrollLeft > 0), "An offscreen inactive tab must remain reachable by scrolling");
            await assertJoinedHeader();
            await page.locator('[data-page="notifications"]').click(); await settled();
          } else await capture(`navigation-${theme === "light" ? "clean" : theme}-${language}-${width}.png`);
          const restoreHeader = await assertPinnedHeader();
          if (width !== 320) await capture(`navigation-pinned-${theme}-${language}-${width}.png`);
          await restoreHeader();
        }
      }
      await page.setViewportSize({ width: 1440, height: 950 });
      await page.waitForFunction(() => !document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
      await page.locator("#palette-button").click();
      await page.locator("#theme-button").click();
    }
    await page.setViewportSize({ width: 320, height: 950 }); await frames();
    const mobileToken = await page.evaluate(() => state.renderToken);
    await page.locator("#brand-toggle").click();
    await page.locator("#group-navigation").waitFor({ state: "visible" });
    await page.locator('[data-group="configuration"]').click();
    await page.waitForFunction(() => document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
    assert.equal(await page.evaluate(() => state.renderToken), mobileToken, "Closing the mobile sidebar through the active group must not redraw content");

    await page.setViewportSize({ width: 1440, height: 950 });
    await page.goto(`${base}/#configuration/advanced`);
    const firstInput = page.locator('[data-field="retry_max_attempts"]');
    await firstInput.waitFor();
    const glassSwitch = page.locator("#glass-button");
    const settingsLayout = () => page.locator("#page-root").evaluate((root) => {
      const settings = root.querySelectorAll(".section-card, .form-grid, .form-field, .form-field > input, .toggle-field");
      return [...settings].filter((node) => node.getClientRects().length).map((node) => {
        const { left, top, width, height } = node.getBoundingClientRect();
        const { borderTop, borderBottom } = getComputedStyle(node);
        return { bounds: [left + scrollX, top + scrollY, width, height], borders: [borderTop, borderBottom] };
      });
    });
    const pagePaint = () => page.evaluate(() => {
      const secondary = getComputedStyle(document.querySelector("#reload-button"));
      const card = getComputedStyle(document.querySelector("#page-root .section-card"));
      const toggle = getComputedStyle(document.querySelector(".toggle-field i"));
      const tabs = getComputedStyle(document.querySelector(".top-tabs-frame"), "::after");
      const indicator = getComputedStyle(document.querySelector(".top-tab-indicator"));
      return [secondary.backgroundImage, card.backgroundImage, toggle.backgroundImage,
        tabs.backgroundImage, indicator.backgroundImage, secondary.backgroundColor, card.boxShadow];
    });
    assert.equal(await glassSwitch.getAttribute("aria-label"), "液态玻璃");
    assert.equal(await glassSwitch.getAttribute("aria-pressed"), "true");
    await page.mouse.move(0, 0);
    await settled();
    const glassLayout = await settingsLayout();
    const glassPaint = await pagePaint();
    assert.deepEqual(glassPaint.slice(0, 3), ["none", "none", "none"]);
    assert.match(glassPaint[3], /radial-gradient/);
    assert.match(glassPaint[4], /linear-gradient/);
    assert.match(glassPaint[5], /^rgba\(/);

    await glassSwitch.press("Space");
    await page.mouse.move(0, 0);
    await settled();
    assert.equal(await glassSwitch.getAttribute("aria-pressed"), "false");
    assert.equal(await page.locator("html").getAttribute("data-glass"), "off");
    const flatPaint = await pagePaint();
    assert.deepEqual(flatPaint.slice(0, 5), glassPaint.slice(0, 5));
    assert.match(flatPaint[5], /^rgb\(/);
    assert.notEqual(flatPaint[6], glassPaint[6]);
    assert.deepEqual(await settingsLayout(), glassLayout, "Desktop forms and dividers must share one layout across appearance modes");
    await glassSwitch.evaluate((button) => button.blur());
    await page.setViewportSize({ width: 1440, height: 870 });
    await capture("appearance-flat-zh.png");

    await page.locator("#theme-button").click();
    await page.locator("#language-button").click();
    await page.locator('html[lang="en"]').waitFor({ state: "attached" });
    await page.reload();
    await firstInput.waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    assert.equal(await page.locator("html").getAttribute("data-glass"), "off");
    assert.equal(await glassSwitch.getAttribute("aria-label"), "Liquid glass");
    assert.equal(await glassSwitch.getAttribute("aria-pressed"), "false");
    await page.locator("#theme-button").click();
    await capture("appearance-flat-en.png");

    await page.goto(`${base}/#run/past_daily`);
    const actionRow = page.locator(".action-row:has(#past-status-refresh)");
    await actionRow.waitFor();
    const actionLayout = () => actionRow.evaluate((row) => {
      const bounds = row.getBoundingClientRect();
      return Array.from(row.querySelectorAll("button"), (button) => {
        const { left, top, width, height } = button.getBoundingClientRect();
        return [left - bounds.left, top - bounds.top, width, height];
      });
    });
    const flatActions = await actionLayout();
    await glassSwitch.press("Space");
    await settled();
    assert.deepEqual(await actionLayout(), flatActions, "Action buttons must keep their positions and dimensions");
    await glassSwitch.press("Space");
    await page.goto(`${base}/#configuration/advanced`);
    await firstInput.waitFor();

    await page.setViewportSize({ width: 320, height: 950 });
    await frames();
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    if (!(await glassSwitch.isVisible())) await page.locator("#brand-toggle").click();
    await assertSidebarTools(page);
    await settled();
    const mobileLayout = await settingsLayout();
    await glassSwitch.click();
    await settled();
    assert.equal(await glassSwitch.getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator("html").getAttribute("data-glass"), "on");
    assert.deepEqual(await settingsLayout(), mobileLayout, "Narrow screens must share the same layout and dividers");
    assert.deepEqual(failures, []);
    console.log("Navigation and appearance passed (scroll, keyboard, save states, solid colors, and the persistent glass toggle).");
  } finally {
    activeGates.forEach((gate) => gate.release.resolve());
    await page.close();
  }
}

// Account-role contracts use their own browser and API state, with no runtime files.
async function runAccountRoleChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const failures = [];
  const requests = [];
  const accountFailures = new Map();
  const accountGates = new Map();
  const destination = process.env.ADR_ACCOUNTS_SCREENSHOT_DIR;
  if (destination) { assert(path.resolve(destination).startsWith("/tmp/")); fs.mkdirSync(destination, { recursive: true }); }
  let role = "owner";
  let authenticated = true;
  let authEnabled = true;
  let configured = true;
  let omitCapabilities = false;
  let guestRegistration = true;
  let username = "admin";
  const users = [
    { username: "admin", role_code: "owner" },
    { username: "researcher", role_code: "advanced" },
    { username: "writer", role_code: "user" },
    { username: "reader", role_code: "guest" },
  ];
  const passwords = new Map(users.filter((item) => item.role_code !== "guest").map((item) => [item.username, "synthetic-password"]));
  const fixtureConfig = {
    research_context: "Synthetic quantum sensor research", primary_keywords: ["quantum sensing"],
    daily_research_db_path: "data/daily_research/daily_research.db", notifications_enabled: true, notify_email_enabled: true,
    llm_workspace: { version: 1, api_providers: [{ id: "api_openai", name: "OpenAI", base_url: "https://api.openai.com/v1", models: ["gpt-4o-mini"] }], subscription_models: {}, roles: { cheap: { auth_mode: "api_key", provider_id: "api_openai", model: "gpt-4o-mini" }, smart: { auth_mode: "api_key", provider_id: "api_openai", model: "gpt-4o-mini" } } },
  };
  const roleNames = { owner: "管理员", advanced: "高级用户", user: "普通用户", guest: "访客" };
  const auth = () => ({ enabled: authEnabled, configured, authenticated, username, role, guest_registration: guestRegistration, ...(omitCapabilities ? {} : { capabilities: authEnabled ? roleCapabilities(role) : { configure: true, manage_env: true, manage_roles: false, manage_accounts: false, create_accounts: false, download_config: false } }) });
  const settings = () => ({ config: role === "guest" ? {} : fixtureConfig, env: roleCapabilities(role).manage_env ? { SMTP_HOST: "smtp.example.test" } : {}, secrets: {}, current_version: "5.0", permissions: { role, capabilities: roleCapabilities(role) } });
  const json = (route, value, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(value) });
  page.on("pageerror", (error) => failures.push(error.message));
  await page.route("**/api/**", async (route) => {
    const endpoint = new URL(route.request().url()).pathname;
    const method = route.request().method();
    const isImport = endpoint === "/api/backups/import";
    const body = method === "GET" || isImport ? undefined : route.request().postDataJSON();
    requests.push({ endpoint, method, body, role });
    if (isImport) return json(route, { imported: true, item: { name: decodeURIComponent(route.request().headers()["x-file-name"]) } });
    if (endpoint === "/api/auth/status") return json(route, auth());
    if (endpoint === "/api/i18n") return json(route, { items: llmTranslations });
    if (endpoint === "/api/auth/register") {
      username = body.username; role = "guest"; authenticated = true;
      users.push({ username, role_code: role });
      return json(route, auth());
    }
    if (endpoint === "/api/auth/login") {
      const user = users.find((item) => item.username === body.username);
      if (!user || (user.role_code !== "guest" && body.password !== passwords.get(user.username))) return json(route, { detail: "用户名或密码错误。" }, 401);
      username = user.username; role = user.role_code; authenticated = true;
      return json(route, auth());
    }
    if (endpoint === "/api/settings") return json(route, settings());
    if (endpoint === "/api/accounts") return json(route, { ...auth(), is_owner: role === "owner", items: users.filter((item) => role === "owner" || (role === "advanced" && item.role_code !== "owner")).map((item) => ({ ...item, role: roleNames[item.role_code], is_owner: item.role_code === "owner", current: item.username === username })) });
    if (endpoint.startsWith("/api/accounts/")) {
      const gate = accountGates.get(endpoint);
      if (gate) await gate.promise;
      if (accountFailures.has(endpoint)) {
        const message = accountFailures.get(endpoint);
        accountFailures.delete(endpoint);
        return json(route, { detail: message }, 403);
      }
      if (endpoint === "/api/accounts/add") {
        if (users.some((item) => item.username === body.username)) return json(route, { detail: "该用户名已经存在。" }, 409);
        users.push({ username: body.username, role_code: body.role });
        if (body.role !== "guest") passwords.set(body.username, body.password);
      } else if (endpoint === "/api/accounts/role") {
        users.find((item) => item.username === body.username).role_code = body.role;
        if (body.role === "guest") passwords.delete(body.username);
        else if (body.new_password) passwords.set(body.username, body.new_password);
      } else if (endpoint === "/api/accounts/delete") {
        const index = users.findIndex((item) => item.username === body.username);
        if (index >= 0) users.splice(index, 1);
        passwords.delete(body.username);
      } else if (endpoint === "/api/accounts/reset") {
        passwords.set(body.username, body.new_password);
      } else if (endpoint === "/api/accounts/change-password") {
        if (passwords.get(username) !== body.current_password) return json(route, { detail: "当前密码不正确。" }, 403);
        passwords.set(username, body.new_password);
        authenticated = false;
      } else failures.push(`Unexpected account mutation: ${endpoint}`);
      return json(route, { ok: true });
    }
    if (endpoint === "/api/configuration/export") return route.fulfill({ status: 200, contentType: "application/zip", body: Buffer.from("UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA==", "base64") });
    if (endpoint === "/api/backups" || endpoint === "/api/backups/create") return json(route, { items: [], created: true, filename: "synthetic.db.gz" });
    if (endpoint === "/api/version") return json(route, { current_version: "5.0", checked: true });
    if (endpoint === "/api/reports") return json(route, { daily: reports, trend: [], other: [] });
    if (/^\/api\/reports\/r[12]\/papers$/.test(endpoint)) return json(route, { items: [{ source: "arxiv", paper_id: "2609.00001", title: "Synthetic report", preference: "none" }] });
    if (/^\/api\/reports\/r[12]\/file$/.test(endpoint)) return route.fulfill({ status: 200, contentType: "text/html", body: '<!doctype html><div class="card pass"><div class="field"><h3>Synthetic report</h3><p>Synthetic research results.</p></div></div>' });
    if (endpoint === "/api/favorites") return json(route, { available: true, counts: { like: 1 }, liked: [{ title: "Synthetic report", paper_id: "2609.00001", source: "arxiv", preference: "like" }], authors: [], keywords: [] });
    if (endpoint === "/api/analytics") return json(route, { available: true, summary: { runs: 0, total: 0 }, series: [], heatmap_daily: [], models: [] });
    if (endpoint === "/api/subscriptions/status") return json(route, { accounts: [], active: null });
    if (endpoint === "/api/keywords/reference") return json(route, { items: [] });
    failures.push(`Unexpected role API: ${endpoint}`);
    return json(route, {});
  });
  let navigationId = 0;
  const go = async (route) => {
    await page.goto(`${base}/?role-check=${++navigationId}#${route}`);
    await page.locator("#app").waitFor({ state: "visible", timeout: 10000 }).catch(async (error) => { throw new Error(`${error.message}\n${await page.locator("body").innerText()}\n${failures.join("; ")}`); });
    await page.locator("#page-root .section-card").first().waitFor();
  };
  const accountPage = async () => { await go("configuration/accounts"); await page.locator(".account-permissions").waitFor(); };
  const countRequests = (endpoint) => requests.filter((item) => item.endpoint === endpoint).length;
  const waitForAccountResponse = (endpoint) => page.waitForResponse((response) => new URL(response.url()).pathname === endpoint && response.request().method() === "POST");
  const rowName = (name) => page.locator(`[data-account-name="${name}"]`);
  const rowRole = (name) => page.locator(`select[data-account-role="${name}"]`);
  const menu = (name) => page.locator(`details[data-account-menu="${name}"]`);
  const assertEditorFollows = async (name) => {
    const editor = page.locator("tr#account-inline-editor");
    await editor.waitFor({ state: "visible" });
    assert.equal(await editor.evaluate((node) => node.previousElementSibling?.querySelector("[data-account-name]")?.dataset.accountName), name, "The editor must appear immediately after its account row");
  };
  const openMenu = async (name) => {
    if (!await menu(name).evaluate((node) => node.open)) await menu(name).locator("summary").click();
    await menu(name).locator(".account-menu-options").waitFor({ state: "visible" });
    assert.equal(await menu(name).evaluate((node) => node.open), true);
  };
  const openAction = async (name, action) => {
    await openMenu(name);
    await menu(name).locator(`[data-account-action="${action}"][data-username="${name}"]`).click();
    await assertEditorFollows(name);
  };
  const cancelForm = async (id) => {
    await page.locator(`${id} [data-account-cancel]`).click();
    await page.locator(id).waitFor({ state: "hidden" });
  };
  const rememberAccountHeader = () => page.evaluate(() => { window.__accountHeader = document.querySelector(".page-header"); });
  const assertSameAccountHeader = async () => assert.equal(await page.evaluate(() => window.__accountHeader === document.querySelector(".page-header") && window.__accountHeader.isConnected), true, "Account actions must retain the page header without a full-page refresh");
  const assertPermissionCards = async (currentRole) => {
    const expected = {
      view_reports: true, search_favorites: true, view_usage: true, appearance: true,
      configure: currentRole !== "guest", run_tasks: currentRole !== "guest", create_accounts: currentRole !== "guest", download_config: currentRole !== "guest", change_password: currentRole !== "guest",
      manage_env: ["owner", "advanced"].includes(currentRole), manage_accounts: ["owner", "advanced"].includes(currentRole), download_env: ["owner", "advanced"].includes(currentRole),
      create_privileged: currentRole === "owner", manage_roles: currentRole === "owner",
    };
    const permissions = page.locator(".account-permissions");
    const { language, gridFits, cards } = await permissions.evaluate((list) => ({
      language: document.documentElement.lang,
      gridFits: getComputedStyle(list).display === "grid" && list.scrollWidth <= list.clientWidth + 1,
      cards: Array.from(list.querySelectorAll(".account-permission"), (node) => {
        const [name, status] = node.children;
        const style = getComputedStyle(node);
        const corners = [style.borderTopLeftRadius, style.borderTopRightRadius, style.borderBottomLeftRadius, style.borderBottomRightRadius];
        const { height } = node.getBoundingClientRect();
        return {
          key: node.dataset.permission, allowed: node.dataset.allowed,
          listItem: node.matches("li.permission-capsule:not([aria-label], [aria-labelledby], [tabindex], [contenteditable])"),
          textSpans: node.children.length === 2 && name.matches("span") && status.matches("span.account-permission-status") &&
            [name, status].every((span) => !span.childElementCount && !span.matches("[role], [tabindex], [contenteditable]")),
          nameVisible: Boolean(name?.textContent.trim() && name.checkVisibility({ visibilityProperty: true }) && name.getBoundingClientRect().height > 1),
          statusText: status?.textContent.trim(),
          statusClipped: status?.checkVisibility({ visibilityProperty: true }) && status.getAttribute("aria-hidden") !== "true" &&
            status.offsetWidth <= 1 && status.offsetHeight <= 1 && getComputedStyle(status).overflow === "hidden",
          cursor: style.cursor,
          rounded: corners.every((radius) => parseFloat(radius) >= height / 2),
          colors: [style.color, style.backgroundColor, style.borderTopColor].join(" "),
        };
      }),
    }));
    assert.equal(gridFits, true, "Permission capsules must fit their grid");
    assert.equal(cards.length, 14, "Each permission needs one capsule");
    assert.equal(await permissions.getByRole("listitem").count(), cards.length, "Permissions must be exposed as list items");
    assert.deepEqual(cards.map((card) => card.key), ["manage_roles", "create_privileged", "manage_env", "download_env", "manage_accounts", "configure", "run_tasks", "download_config", "create_accounts", "change_password", "view_reports", "search_favorites", "view_usage", "appearance"], "Permission capsules must keep the requested order for every role");
    assert.deepEqual(Object.fromEntries(cards.map((card) => [card.key, card.allowed])), Object.fromEntries(Object.entries(expected).map(([key, allowed]) => [key, String(allowed)])), `Permission matrix for ${currentRole}`);
    const [available, unavailable] = language === "en" ? ["Available", "Unavailable"] : ["可用", "无权限"];
    const unavailableColors = new Set(cards.filter((card) => !expected[card.key]).map((card) => card.colors));
    for (const card of cards) {
      const allowed = expected[card.key];
      const label = `${currentRole}/${language}/${card.key}`;
      assert(card.listItem && card.textSpans, `${label} must be a read-only list item with two plain text spans`);
      assert(card.nameVisible && card.statusClipped, `${label} needs a visible name and a screen-reader-only status`);
      assert.equal(card.statusText, allowed ? available : unavailable, `${label} localized status`);
      assert(card.cursor === "default" && card.rounded, `${label} must be a fully rounded capsule with a default cursor`);
      if (allowed) assert(!unavailableColors.has(card.colors), `${label} must look distinct from unavailable permissions`);
    }
    assert.equal(await page.locator(".account-role-descriptions").count(), 0);
  };
  const submitOnceWhilePending = async (formSelector, endpoint) => {
    const gate = deferred();
    accountGates.set(endpoint, gate);
    const before = countRequests(endpoint);
    const request = page.waitForRequest((request) => new URL(request.url()).pathname === endpoint && request.method() === "POST");
    await page.locator(`${formSelector} button[type="submit"]`).click();
    await request;
    assert.equal(await page.locator(`${formSelector} button[type="submit"]`).isDisabled(), true);
    await page.locator(formSelector).evaluate((form) => form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    await page.waitForTimeout(50);
    assert.equal(countRequests(endpoint), before + 1, "An in-flight account action must not submit twice");
    const response = waitForAccountResponse(endpoint);
    accountGates.delete(endpoint);
    gate.resolve();
    await response;
  };
  try {
    for (const currentRole of ["owner", "advanced", "user", "guest"]) {
      role = currentRole;
      username = users.find((item) => item.role_code === role).username;
      await accountPage();
      await assertPermissionCards(currentRole);
      await assertSidebarTools(page);
      const managesAccounts = ["owner", "advanced"].includes(role);
      assert.equal(await page.locator("#accounts-content .accounts-table").count(), managesAccounts ? 1 : 0, "Only account managers may see an account list");
      assert.equal(await rowName("admin").count(), role === "owner" ? 1 : 0, "Advanced users must not see the administrator row");
      if (managesAccounts) {
        await assertNativeTable(page.locator("#accounts-content .table-wrap"), { columns: 3, label: "Accounts" });
        assert.deepEqual(await page.locator("#accounts-content th").allInnerTexts(), ["用户名", "角色", "操作"]);
        assert.equal(await page.locator("#account-add-toggle").evaluate((button) => Boolean(button.closest("tr"))), true, "Manager actions remain inside the table");
        const menuBorders = await page.locator(".account-menu > summary").evaluateAll((summaries) => summaries.map((summary) => ["Top", "Right", "Bottom", "Left"].map((side) => parseFloat(getComputedStyle(summary)[`border${side}Width`]))));
        assert(menuBorders.every((widths) => widths.every((width) => width === 0)), "Three-dot account buttons must be borderless");
      } else {
        assert.equal(await page.locator("[data-account-name],[data-account-role],[data-account-menu]").count(), 0);
      }
      assert.equal(await page.locator("#account-add-toggle").count(), role === "guest" ? 0 : 1);
      assert.equal(await page.locator("#account-own-password-toggle").count(), role === "user" ? 1 : 0);
      assert.equal(await page.locator("#own-password-form:visible,#reset-account-form:visible,#delete-account-form:visible,#role-account-form:visible,#add-account-form:visible").count(), 0);
      assert.equal(await page.locator("select[data-account-role]").count() > 0, role === "owner");
      assert.equal(await rowRole("admin").count(), 0, "The unique administrator role cannot be edited");
      const actions = await page.locator(".account-menu [data-account-action]").evaluateAll((buttons) => buttons.map((button) => ({ name: button.dataset.username, action: button.dataset.accountAction })));
      assert.equal(actions.some((item) => item.action === "password" && item.name === username), managesAccounts);
      assert.equal(actions.some((item) => item.action === "password" && item.name !== username), false);
      assert.equal(actions.some((item) => item.action === "reset"), ["owner", "advanced"].includes(role));
      assert.equal(actions.some((item) => item.action === "reset" && item.name === username), false);
      assert.equal(actions.some((item) => item.action === "delete"), ["owner", "advanced"].includes(role));
      assert.equal(actions.some((item) => item.action === "delete" && item.name === username), false);
      assert.equal(actions.some((item) => ["reset", "delete"].includes(item.action) && item.name === "admin"), false);
      assert.equal(actions.some((item) => item.action === "reset" && item.name === "reader"), false);
      if (role !== "guest") {
        await page.locator("#account-add-toggle").click();
        await page.locator("#add-account-form").waitFor({ state: "visible" });
        assert.equal(await page.locator("#account-inline-editor").evaluate((node) => node.tagName), managesAccounts ? "TR" : "DIV");
        assert.equal(await page.locator('#add-account-form select[name="role"]').count(), role === "owner" ? 1 : 0);
        await page.locator('#add-account-form input[name="username"]').fill(`guest_${role}`);
        await rememberAccountHeader();
        if (role === "user") {
          const addsBeforeCancel = countRequests("/api/accounts/add");
          await cancelForm("#add-account-form");
          assert.equal(countRequests("/api/accounts/add"), addsBeforeCancel);
          await page.locator("#account-add-toggle").click();
          await page.locator('#add-account-form input[name="username"]').fill(`guest_${role}`);
          accountFailures.set("/api/accounts/add", "暂时无法创建访客账户。");
          const failedAdd = waitForAccountResponse("/api/accounts/add");
          await page.locator('#add-account-form button[type="submit"]').click();
          await failedAdd;
          await page.waitForFunction(() => !document.querySelector('#add-account-form button[type="submit"]').disabled);
          assert.equal(await page.locator('#add-account-form input[name="username"]').inputValue(), "guest_user");
          await submitOnceWhilePending("#add-account-form", "/api/accounts/add");
        } else {
          await page.locator('#add-account-form button[type="submit"]').click();
          await rowName(`guest_${role}`).waitFor();
        }
        await page.locator("#add-account-form").waitFor({ state: "hidden" });
        if (role === "user") assert.equal(await page.locator("#accounts-content .accounts-table,[data-account-name],[data-account-role],[data-account-menu]").count(), 0, "Creating a guest must not reveal a list or insert the new guest for ordinary users");
        await assertSameAccountHeader();
        const added = requests.findLast((item) => item.endpoint === "/api/accounts/add");
        assert.deepEqual(added.body, { username: `guest_${role}`, role: "guest" });
        if (role === "user") {
          await page.locator("#account-own-password-toggle").click();
          await page.locator("div#account-inline-editor #own-password-form").waitFor({ state: "visible" });
          const passwordsBeforeCancel = countRequests("/api/accounts/change-password");
          await cancelForm("#own-password-form");
          assert.equal(countRequests("/api/accounts/change-password"), passwordsBeforeCancel);
          await page.locator("#account-own-password-toggle").click();
          await page.locator('#own-password-form input[name="current_password"]').fill("incorrect-password");
          await page.locator('#own-password-form input[name="new_password"]').fill("synthetic-user-password");
          await page.locator('#own-password-form input[name="password_confirmation"]').fill("synthetic-user-password");
          const failedPassword = waitForAccountResponse("/api/accounts/change-password");
          await page.locator('#own-password-form button[type="submit"]').click();
          await failedPassword;
          await page.waitForFunction(() => !document.querySelector('#own-password-form button[type="submit"]').disabled);
          assert.equal(await page.locator('#own-password-form input[name="new_password"]').inputValue(), "synthetic-user-password");
          await page.locator('#own-password-form input[name="current_password"]').fill("synthetic-password");
          await submitOnceWhilePending("#own-password-form", "/api/accounts/change-password");
          await page.locator("#login-form").waitFor({ state: "visible" });
          await page.locator("#login-username").fill("writer");
          await page.locator("#login-password").fill("synthetic-user-password");
          await page.locator('#login-form button[type="submit"]').click();
          await page.locator("#app").waitFor({ state: "visible" });
          await accountPage();
          assert.equal(await page.locator("[data-account-name],[data-account-menu]").count(), 0);
        }
        if (role === "advanced") {
          await go("configuration/notifications");
          assert(await page.locator('[data-scope="env"]:enabled').count() > 0);
          assert(await page.locator('[data-test-notification]:enabled').count() > 0);
        }
        await go("system/backup_sync");
        await page.locator("#config-export").waitFor();
        const description = await page.locator('#config-export').locator('..').innerText();
        assert(description.includes(".env"));
        if (role === "user") {
          assert(description.includes("不包含 .env"));
          assert.equal(await page.locator('[data-webdav]:enabled').count(), 0);
          await page.locator('[data-field="webdav_enabled"]').check();
          assert.equal(await page.locator('[data-field="webdav_sync_mode"]').isEnabled(), true);
          assert.equal(await page.locator('[data-field="webdav_sync_configs"]').isEnabled(), true);
          assert.equal(await page.locator('[data-scope="env"]:enabled,[data-webdav]:enabled').count(), 0);
          await page.locator("#backup-create").click();
          await page.waitForFunction(() => document.querySelector('.toast.success'));
          assert.equal(Object.hasOwn(requests.findLast((item) => item.endpoint === "/api/backups/create").body, "env"), false);
        }
        await page.locator("#config-export").click();
        if (destination && ["owner", "user"].includes(role)) await page.locator('#config-export').locator('..').screenshot({ path: path.join(destination, `configuration-export-${role}.png`), animations: "disabled" });
        await page.locator("#config-export-password").fill("synthetic-password");
        const download = page.waitForEvent("download");
        await page.locator("#config-export-confirm").click();
        await download;
        const exported = requests.findLast((item) => item.endpoint === "/api/configuration/export");
        assert.deepEqual(exported.body, { username, password: "synthetic-password" });
        assert.equal(await page.locator("#config-export-password").inputValue(), "");
      }
    }
    // Guest local refreshes and direct hashes retain the read-only boundary.
    await go("system/backup_sync");
    await page.locator(".report-frame").waitFor();
    assert(page.url().endsWith("#content/reports"));
    assert.equal(await page.locator("#config-export").count(), 0);
    for (const id of ["save-button", "reload-button", "restart-worker-button"]) assert.equal(await page.locator(`#${id}`).isVisible(), false);
    assert.equal(await page.locator('[data-group="run"]').count(), 0);
    assert.equal(await page.frameLocator(".report-frame").locator(".adr-report-mark-btn,.adr-report-zotero-btn").count(), 0);
    await page.locator("#reports-refresh").click();
    await page.locator(".report-frame").waitFor();
    assert.equal(await page.frameLocator(".report-frame").locator(".adr-report-mark-btn,.adr-report-zotero-btn").count(), 0);
    await go("content/favorites");
    assert.equal(await page.locator("#favorite-collect-qualified,[data-field]").count(), 0);
    assert.equal(await page.getByRole("link", { name: "Synthetic report", exact: true }).count(), 1);
    await page.locator("#theme-button").click();
    await page.locator("#palette-button").click();
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "en");
    assert.equal(await page.locator("#favorite-collect-qualified,[data-field]").count(), 0);
    assert.equal(await page.evaluate(() => localStorage.getItem("adr-modern-theme")), "blue-dark");
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");
    await go("system/analytics");
    await page.locator(".analytics-statistics-card").waitFor();
    assert.equal(await page.locator("#analytics-import-history").count(), 0);
    const analyticsRefresh = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/analytics");
    await page.locator('[data-analytics-range="30d"]').click();
    await analyticsRefresh;
    await page.waitForFunction(() => !document.querySelector('#analytics-content').classList.contains('is-refreshing'));
    assert.equal(await page.locator("#analytics-import-history").count(), 0);
    assert.equal(requests.filter((item) => item.role === "guest" && item.method !== "GET").length, 0);

    // Configuration remains editable for ordinary users; all environment and
    // LLM controls stay disabled, including custom controls outside field().
    role = "user"; username = "writer";
    const subscriptionsBefore = requests.filter((item) => item.endpoint.startsWith("/api/subscriptions/")).length;
    await go("configuration/api");
    assert.equal(await page.locator('#page-root input:enabled,#page-root select:enabled,#page-root textarea:enabled,#page-root button:enabled').count(), 0);
    assert.equal(requests.filter((item) => item.endpoint.startsWith("/api/subscriptions/")).length, subscriptionsBefore);
    await page.locator("#save-button").click();
    await page.waitForFunction(() => !document.querySelector('#save-button').disabled);
    assert.equal(await page.locator('#page-root input:enabled,#page-root select:enabled,#page-root textarea:enabled,#page-root button:enabled').count(), 0);
    await go("configuration/notifications");
    assert.equal(await page.locator('[data-scope="env"]:enabled,[data-test-notification]:enabled').count(), 0);
    assert(await page.locator('[data-scope="config"]:enabled').count() > 0);
    await page.locator('[data-field="notify_email_enabled"]').uncheck();
    const saved = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/settings" && request.method() === "PUT");
    await page.locator("#save-button").click();
    const savedBody = (await saved).postDataJSON();
    assert.equal(Object.hasOwn(savedBody, "env"), false);
    assert.equal(Object.hasOwn(savedBody, "clear_env"), false);
    assert.equal(Object.hasOwn(savedBody.config, "llm_workspace"), false);
    assert.equal(savedBody.config.notify_email_enabled, false);

    // Row menus expose only the chosen operation and close on outside clicks
    // and Escape. Current-account password changes also use a row action.
    role = "owner"; username = "admin";
    await accountPage();
    await openMenu("admin");
    await page.locator(".account-current-role").click();
    assert.equal(await menu("admin").evaluate((node) => node.open), false);
    await openMenu("admin");
    await page.keyboard.press("Escape");
    assert.equal(await menu("admin").evaluate((node) => node.open), false);
    await openMenu("admin");
    await openMenu("writer");
    assert.equal(await menu("admin").evaluate((node) => node.open), false);
    await page.keyboard.press("Escape");
    await openAction("admin", "password");
    await page.locator("#own-password-form").waitFor({ state: "visible" });
    assert.equal(await page.locator('#own-password-form input[name="current_password"]').isVisible(), true);
    const passwordsBeforeOwnerCancel = countRequests("/api/accounts/change-password");
    await cancelForm("#own-password-form");
    assert.equal(countRequests("/api/accounts/change-password"), passwordsBeforeOwnerCancel);

    // A guest promotion is a row-local form. Cancellation restores the old
    // selection; a failed request retains entered passwords and rolls it back.
    const beforeRoleChanges = countRequests("/api/accounts/role");
    await setSelectValue(page, 'select[data-account-role="reader"]', "user");
    await page.locator("#role-account-form").waitFor({ state: "visible" });
    await assertEditorFollows("reader");
    assert.equal(await page.locator('#role-account-form input[name="username"]').inputValue(), "reader");
    assert.equal(await page.locator('#role-account-form input[name="role"]').inputValue(), "user");
    await cancelForm("#role-account-form");
    assert.equal(await rowRole("reader").inputValue(), "guest");
    assert.equal(countRequests("/api/accounts/role"), beforeRoleChanges);
    await setSelectValue(page, 'select[data-account-role="reader"]', "user");
    await page.locator('#role-account-form button[type="submit"]').click();
    assert.equal(countRequests("/api/accounts/role"), beforeRoleChanges, "Promotion without a password must fail browser validation");
    await page.locator('#role-account-form input[name="new_password"]').fill("synthetic-password");
    await page.locator('#role-account-form input[name="password_confirmation"]').fill("synthetic-password");
    accountFailures.set("/api/accounts/role", "当前账户没有执行此操作的权限。");
    const failedPromotion = waitForAccountResponse("/api/accounts/role");
    await page.locator('#role-account-form button[type="submit"]').click();
    await failedPromotion;
    await page.waitForFunction(() => !document.querySelector('#role-account-form button[type="submit"]').disabled);
    assert.equal(await rowRole("reader").inputValue(), "guest");
    assert.equal(await page.locator('#role-account-form input[name="new_password"]').inputValue(), "synthetic-password");
    assert.equal(await page.locator('#role-account-form input[name="password_confirmation"]').inputValue(), "synthetic-password");
    await rememberAccountHeader();
    await submitOnceWhilePending("#role-account-form", "/api/accounts/role");
    await page.locator("#role-account-form").waitFor({ state: "hidden" });
    assert.equal(await rowRole("reader").inputValue(), "user");
    assert.deepEqual(requests.findLast((item) => item.endpoint === "/api/accounts/role").body, { username: "reader", role: "user", new_password: "synthetic-password", password_confirmation: "synthetic-password" });
    await assertSameAccountHeader();

    // Password-bearing roles change directly from the role column. Errors
    // restore the original value; success updates the row without a form.
    accountFailures.set("/api/accounts/role", "当前账户没有执行此操作的权限。");
    const failedRole = waitForAccountResponse("/api/accounts/role");
    await setSelectValue(page, 'select[data-account-role="writer"]', "advanced");
    await failedRole;
    await page.waitForFunction(() => document.querySelector('select[data-account-role="writer"]').value === "user");
    assert.equal(await page.locator("#role-account-form:visible").count(), 0);
    const changedRole = waitForAccountResponse("/api/accounts/role");
    await setSelectValue(page, 'select[data-account-role="writer"]', "advanced");
    await changedRole;
    await page.waitForFunction(() => !document.querySelector('select[data-account-role="writer"]').disabled);
    assert.equal(await rowRole("writer").inputValue(), "advanced");
    assert.deepEqual(requests.findLast((item) => item.endpoint === "/api/accounts/role").body, { username: "writer", role: "advanced" });
    await assertSameAccountHeader();

    // Creating an advanced account preserves inputs on failure, prevents a
    // second pending submission, and lands on the new account's table page.
    await page.locator("#account-add-toggle").click();
    await setSelectValue(page, '#add-account-form select[name="role"]', "advanced");
    await page.locator('#add-account-form input[name="username"]').fill("writer");
    await page.locator('#add-account-form input[name="password"]').fill("synthetic-password");
    await page.locator('#add-account-form input[name="password_confirmation"]').fill("synthetic-password");
    const rejectedAdd = waitForAccountResponse("/api/accounts/add");
    await page.locator('#add-account-form button[type="submit"]').click();
    assert.equal((await rejectedAdd).status(), 409);
    await page.waitForFunction(() => !document.querySelector('#add-account-form button[type="submit"]').disabled);
    assert.equal(await page.locator('#add-account-form input[name="username"]').inputValue(), "writer");
    assert.equal(await page.locator('#add-account-form input[name="password"]').inputValue(), "synthetic-password");
    assert.equal(await page.locator('#add-account-form select[name="role"]').inputValue(), "advanced");
    await page.locator('#add-account-form input[name="username"]').fill("research_assistant");
    await submitOnceWhilePending("#add-account-form", "/api/accounts/add");
    await rowName("research_assistant").waitFor();
    assert.equal(await rowName("admin").count(), 0, "Adding a row past the first page must navigate to its page");
    await assertSameAccountHeader();

    // Paging closes an unsubmitted row editor without making a request, and
    // newly drawn rows retain their reset and delete interactions.
    const resetsBeforePaging = countRequests("/api/accounts/reset");
    await openAction("research_assistant", "reset");
    await page.locator('#reset-account-form input[name="new_password"]').fill("discard-on-pagination");
    await page.locator('#accounts-content [data-table-prev]').click();
    assert.equal(await page.locator("#reset-account-form:visible").count(), 0);
    assert.equal(countRequests("/api/accounts/reset"), resetsBeforePaging);
    await rowName("writer").waitFor();
    await openAction("writer", "reset");
    await page.locator("#reset-account-form").waitFor({ state: "visible" });
    assert.equal(await page.locator('#reset-account-form input[name="username"]').inputValue(), "writer");
    await page.locator('#reset-account-form input[name="new_password"]').fill("synthetic-reset-password");
    await page.locator('#reset-account-form input[name="password_confirmation"]').fill("synthetic-reset-password");
    accountFailures.set("/api/accounts/reset", "当前账户没有执行此操作的权限。");
    const rejectedReset = waitForAccountResponse("/api/accounts/reset");
    await page.locator('#reset-account-form button[type="submit"]').click();
    await rejectedReset;
    await page.waitForFunction(() => !document.querySelector('#reset-account-form button[type="submit"]').disabled);
    assert.equal(await page.locator('#reset-account-form input[name="new_password"]').inputValue(), "synthetic-reset-password");
    await submitOnceWhilePending("#reset-account-form", "/api/accounts/reset");
    await page.locator("#reset-account-form").waitFor({ state: "hidden" });
    assert.equal(passwords.get("writer"), "synthetic-reset-password");
    await page.locator('#accounts-content [data-table-next]').click();
    await rowName("research_assistant").waitFor();
    const deletesBefore = countRequests("/api/accounts/delete");
    await openAction("research_assistant", "delete");
    await page.locator("#delete-account-form").waitFor({ state: "visible" });
    assert.equal(await page.locator('#delete-account-form input[name="username"]').inputValue(), "research_assistant");
    assert.equal(await page.locator('#delete-account-form input[name="confirmed"]').inputValue(), "true");
    await cancelForm("#delete-account-form");
    assert.equal(countRequests("/api/accounts/delete"), deletesBefore);
    await openAction("research_assistant", "delete");
    accountFailures.set("/api/accounts/delete", "当前账户没有执行此操作的权限。");
    const rejectedDelete = waitForAccountResponse("/api/accounts/delete");
    await page.locator('#delete-account-form button[type="submit"]').click();
    await rejectedDelete;
    await page.waitForFunction(() => !document.querySelector('#delete-account-form button[type="submit"]').disabled);
    assert.equal(await rowName("research_assistant").isVisible(), true);
    await submitOnceWhilePending("#delete-account-form", "/api/accounts/delete");
    await rowName("research_assistant").waitFor({ state: "hidden" });
    assert.equal(users.some((item) => item.username === "research_assistant"), false);
    await assertSameAccountHeader();

    // Changing the current password reports failure without discarding input,
    // then succeeds and asks the browser to authenticate with the new password.
    await page.locator('#accounts-content [data-table-prev]').click();
    await openAction("admin", "password");
    await page.locator('#own-password-form input[name="current_password"]').fill("incorrect-password");
    await page.locator('#own-password-form input[name="new_password"]').fill("synthetic-new-password");
    await page.locator('#own-password-form input[name="password_confirmation"]').fill("synthetic-new-password");
    const rejectedOwn = waitForAccountResponse("/api/accounts/change-password");
    await page.locator('#own-password-form button[type="submit"]').click();
    await rejectedOwn;
    await page.waitForFunction(() => !document.querySelector('#own-password-form button[type="submit"]').disabled);
    assert.equal(await page.locator('#own-password-form input[name="new_password"]').inputValue(), "synthetic-new-password");
    await page.locator('#own-password-form input[name="current_password"]').fill("synthetic-password");
    await submitOnceWhilePending("#own-password-form", "/api/accounts/change-password");
    await page.locator("#login-form").waitFor({ state: "visible" });
    await page.locator("#login-username").fill("admin");
    await page.locator("#login-password").fill("synthetic-new-password");
    await page.locator('#login-form button[type="submit"]').click();
    await page.locator("#app").waitFor({ state: "visible" });

    // Missing capability data must never infer administrator access.
    omitCapabilities = true;
    await go("configuration/api");
    assert(page.url().endsWith("#content/reports"));
    assert.equal(await page.locator("#save-button").isVisible(), false);
    omitCapabilities = false;

    // Intranet mode has no configuration export, while local backup controls
    // still bind and complete normally without an export form in the DOM.
    authEnabled = false;
    await go("system/backup_sync");
    await page.locator('#backup-list .empty-cell').waitFor();
    assert.equal(await page.locator('#config-export').count(), 0);
    const localBackup = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/backups/create");
    await page.locator('#backup-create').click();
    await localBackup;
    const backupInput = page.locator("#backup-file");
    assert.deepEqual((await backupInput.getAttribute("accept")).split(","), [".zip", ".gz", ".db", ".sqlite", ".sqlite3"]);
    const backupBytes = Buffer.from("SQLite format 3\0");
    for (const filename of ["legacy.sqlite", "历史备份.sqlite3"]) {
      const upload = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/backups/import");
      const chooser = page.waitForEvent("filechooser");
      await page.locator("#backup-import").click();
      await (await chooser).setFiles({ name: filename, mimeType: "application/octet-stream", buffer: backupBytes });
      const request = await upload;
      assert.equal(request.headers()["x-file-name"], encodeURIComponent(filename));
      assert.deepEqual(request.postDataBuffer(), backupBytes);
      await page.locator(".toast").filter({ hasText: filename }).waitFor({ state: "visible" });
      await page.waitForFunction(() => !document.querySelector("#backup-import").disabled);
    }
    assert(!requests.some(({ endpoint }) => endpoint === "/api/backups/restore"), "Importing must not restore the current database");
    authEnabled = true;

    // Registration has no password fields; first-run setup still requires one.
    authenticated = false; configured = false;
    await page.goto(base);
    await page.locator("#setup-form").waitFor({ state: "visible" });
    assert.equal(await page.locator("#setup-password").getAttribute("required"), "");
    assert.equal(await page.locator("#setup-token").count(), 1);
    assert.equal(await page.locator("#auth-mode-toggle").isVisible(), false);
    configured = true;
    guestRegistration = false;
    await page.reload();
    await page.locator("#login-form").waitFor({ state: "visible" });
    assert.equal(await page.locator("#auth-mode-toggle").isVisible(), false, "Disabled public registration must not expose a browser entry");
    guestRegistration = true;
    await page.reload();
    await page.locator("#login-form").waitFor({ state: "visible" });
    assert.equal(await page.locator("#login-password").getAttribute("required"), null);
    await page.locator("#auth-mode-toggle").click();
    await page.locator("#register-form").waitFor({ state: "visible" });
    assert.equal(await page.locator('#register-form input[type="password"]').count(), 0);
    await page.locator("#register-username").fill("visitor");
    await page.locator('#register-form button[type="submit"]').click();
    await page.locator("#app").waitFor({ state: "visible" });
    assert.deepEqual(requests.findLast((item) => item.endpoint === "/api/auth/register").body, { username: "visitor" });
    assert(page.url().endsWith("#content/reports"));
    authenticated = false;
    await page.reload();
    await page.locator("#login-form").waitFor({ state: "visible" });
    await page.locator("#login-username").fill("visitor");
    await page.locator('#login-form button[type="submit"]').click();
    await page.locator("#app").waitFor({ state: "visible" });
    assert.equal(requests.findLast((item) => item.endpoint === "/api/auth/login").body.password, "");

    // The account page and registration copy remain readable in four themes,
    // both languages, and a 320px viewport. All data remains synthetic.
    role = "owner"; username = "admin";
    for (const language of ["zh", "en"]) {
      for (const theme of ["light", "dark", "blue", "blue-dark"]) {
        for (const width of [1280, 320]) {
          await page.setViewportSize({ width, height: 900 });
          await page.evaluate(({ language, theme }) => { localStorage.setItem("adr-modern-language", language); localStorage.setItem("adr-modern-theme", theme); }, { language, theme });
          await accountPage();
          await assertPermissionCards(role);
          const accounts = page.locator("#accounts-content");
          await assertPageSizeControl(accounts, language, 5);
          const dimensions = await page.evaluate(() => ({ width: document.documentElement.scrollWidth, viewport: innerWidth }));
          assert(dimensions.width <= dimensions.viewport + 1, `Account page overflow: ${JSON.stringify({ language, theme, ...dimensions })}`);
          if (language === "en") { const copy = await page.locator("#accounts-content").innerText(); assert(!/[\u4e00-\u9fff]/.test(copy), `Account copy must be fully localized: ${copy}`); }
          if (language === "en") assert(!/[\u4e00-\u9fff]/.test(await page.locator(".account-permissions").innerText()), "Permission capsules must be fully localized");
          if (width === 1280) await assertSidebarTools(page);
          if (width === 320) {
            if (theme === "light") {
              await page.locator("#brand-toggle").click();
              await page.locator("#sidebar-actions").waitFor({ state: "visible" });
              await assertSidebarTools(page);
              await page.locator("#brand-toggle").click();
            }
            await assertNativeTable(page.locator("#accounts-content .table-wrap"), { columns: 3, label: `Accounts ${language}/${theme}`, scroll: true });
            await openMenu("admin");
            const menuBounds = await menu("admin").locator('.account-menu-options').boundingBox();
            assert(menuBounds && menuBounds.x >= -1 && menuBounds.x + menuBounds.width <= width + 1, `Account menu must fit the narrow viewport: ${JSON.stringify({ language, theme, menuBounds })}`);
            await assertReachable(menu("admin").locator('[data-account-action="password"]'), "Current password menu action");
            await page.keyboard.press("ArrowDown");
            assert.equal(await page.locator('[data-account-action="password"][data-username="admin"]').evaluate((button) => button === document.activeElement), true);
            await page.keyboard.press("Escape");
            assert.equal(await menu("admin").evaluate((node) => node.open), false);
            await openAction("admin", "password");
            const editorWidth = await page.evaluate(() => document.documentElement.scrollWidth);
            assert(editorWidth <= width + 1, `Account editor overflows ${language}/${theme}: ${editorWidth}`);
            if (language === "en") assert(!/[\u4e00-\u9fff]/.test(await page.locator("#own-password-form").innerText()), "Row editor labels must be localized");
            await cancelForm("#own-password-form");
            const roleSelect = rowRole("guest_owner");
            const roleDropdown = roleSelect.locator("..").locator(".pretty-select-dropdown");
            await roleDropdown.locator("summary").click();
            await roleDropdown.locator('[role="listbox"]').waitFor({ state: "visible" });
            await assertDropdownGutter(roleDropdown.locator(".pretty-select-options"), "Account role dropdown");
            for (const option of await roleDropdown.locator('[role="option"]').all()) await assertReachable(option, "Account role option");
            const userIndex = await roleSelect.evaluate((select) => Array.from(select.options).findIndex((option) => option.value === "user"));
            await roleDropdown.locator(`[data-pretty-index="${userIndex}"]`).click();
            await assertEditorFollows("guest_owner");
            await cancelForm("#role-account-form");
            assert.equal(await roleSelect.inputValue(), "guest");
            await page.locator('#accounts-content [data-table-next]').click();
            await rowName("guest_advanced").waitFor();
            await assertNativeTable(page.locator("#accounts-content .table-wrap"), { columns: 3, label: "Accounts after pagination", scroll: true });
            await openMenu("guest_advanced");
            await assertReachable(menu("guest_advanced").locator('[data-account-action="delete"]'), "Last-page delete action");
            await page.keyboard.press("Escape");
            await page.locator('#accounts-content [data-table-prev]').click();
            await rowName("admin").waitFor();
            await accounts.locator('.page-size-control [data-page-size="10"]').click();
            await rowName("guest_advanced").waitFor();
            await assertPageSizeControl(accounts, language, 10);
            assert.equal(await page.locator('#accounts-content [data-table-next]').isDisabled(), true);
            await accounts.locator('.page-size-control [data-page-size="5"]').click();
            await rowName("guest_advanced").waitFor({ state: "hidden" });
            await page.locator('#accounts-content [data-table-next]').click();
            await rowName("guest_advanced").waitFor();
            const twentyRows = accounts.locator('.page-size-control [data-page-size="20"]');
            await twentyRows.press("Enter");
            await rowName("admin").waitFor();
            await assertPageSizeControl(accounts, language, 20);
            assert.equal(await twentyRows.evaluate((button) => button === document.activeElement), true);
            assert.equal(await accounts.locator("[data-table-prev]").isDisabled(), true);
            await assertNativeTable(accounts.locator(".table-wrap"), { columns: 3, label: "Accounts with 20 rows per page", scroll: true });
            await accounts.locator('.page-size-control [data-page-size="5"]').click();
          }
          if (destination && (theme === "light" || theme === "blue-dark") && width === 1280) {
            await page.screenshot({ path: path.join(destination, `accounts-${language}-${theme}.png`), fullPage: true, animations: "disabled" });
            if (theme === "light") {
              await page.setViewportSize({ width: 1280, height: 1000 });
              await page.screenshot({ path: path.join(destination, `accounts-${language}-light-cover.png`), fullPage: false, animations: "disabled" });
            }
          }
          for (const [otherRole, otherName] of [["advanced", "researcher"], ["user", "writer"], ["guest", "visitor"]]) {
            role = otherRole; username = otherName;
            await accountPage();
            await assertPermissionCards(role);
            assert.equal(await page.locator("#accounts-content .accounts-table").count(), role === "advanced" ? 1 : 0);
            assert.equal(await rowName("admin").count(), 0);
            const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1);
            assert.equal(overflow, false, `${role} account page must fit ${width}px in ${language}/${theme}`);
            if (role === "user") {
              await page.locator("#account-own-password-toggle").click();
              await page.locator("div#account-inline-editor #own-password-form").waitFor({ state: "visible" });
              if (language === "en") assert(!/[\u4e00-\u9fff]/.test(await page.locator("#own-password-form").innerText()));
              await cancelForm("#own-password-form");
            }
            role = "owner"; username = "admin";
          }
        }
      }
    }
    authenticated = false;
    await page.goto(base);
    await page.locator("#login-form").waitFor({ state: "visible" });
    await page.locator("#auth-mode-toggle").click();
    await page.locator("#register-form").waitFor({ state: "visible" });
    assert(!/[\u4e00-\u9fff]/.test(await page.locator("#auth").innerText()), "Guest registration must be fully localized");
    if (destination) {
      await page.setViewportSize({ width: 1280, height: 900 });
      for (const language of ["zh", "en"]) {
        await page.evaluate((language) => { localStorage.setItem("adr-modern-language", language); localStorage.setItem("adr-modern-theme", "light"); }, language);
        await page.reload();
        await page.locator("#login-form").waitFor({ state: "visible" });
        await page.locator("#auth-mode-toggle").click();
        await page.locator("#register-form").waitFor({ state: "visible" });
        await page.screenshot({ path: path.join(destination, `guest-register-${language}.png`), animations: "disabled" });
      }
    }
    assert.deepEqual(failures, []);
    console.log("Account roles passed (registration, four roles, permissions, promotion, exports, themes, and narrow screens).");
  } finally {
    for (const gate of accountGates.values()) gate.resolve();
    await page.close();
  }
}

async function runProxyScopeChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const failures = [];
  const saves = [];
  const destination = process.env.ADR_UI_SUPPLEMENTAL_SCREENSHOT_DIR;
  if (destination) { assert(path.resolve(destination).startsWith("/tmp/")); fs.mkdirSync(destination, { recursive: true }); }
  const alwaysAvailable = ["proxy_arxiv", "proxy_huggingface_papers", "proxy_llm_api", "proxy_update_check"];
  const credentialScopes = {
    OPENALEX_API_KEY: "proxy_openalex", SEMANTIC_SCHOLAR_API_KEY: "proxy_semantic_scholar", ZOTERO_API_KEY: "proxy_zotero", WEBDAV_PASSWORD: "proxy_webdav",
    WECHAT_WEBHOOK_URL: "proxy_notifications", DINGTALK_WEBHOOK_URL: "proxy_notifications", TELEGRAM_BOT_TOKEN: "proxy_notifications", SLACK_WEBHOOK_URL: "proxy_notifications", GENERIC_WEBHOOK_URL: "proxy_notifications",
  };
  const hiddenScopes = [...new Set(Object.values(credentialScopes))];
  let configuredSecrets = {};
  let config = {
    proxy_enabled: true, proxy_arxiv: true, proxy_huggingface_papers: false, proxy_llm_api: false, proxy_update_check: false,
    ...Object.fromEntries(hiddenScopes.map((key) => [key, true])),
    notifications_enabled: true, notify_telegram_enabled: true, notify_generic_webhook_enabled: true, webdav_enabled: true,
    daily_max_papers_per_run: 5, daily_run_time: "08:00",
    llm_workspace: { version: 1, api_providers: [{ id: "api_openai", name: "OpenAI", base_url: "https://api.openai.com/v1", models: ["gpt-4o-mini"] }], subscription_models: {}, roles: { cheap: { auth_mode: "api_key", provider_id: "api_openai", model: "gpt-4o-mini" }, smart: { auth_mode: "api_key", provider_id: "api_openai", model: "gpt-4o-mini" } } },
  };
  const settings = () => ({ config, env: { ENABLE_OPENALEX: "true", ENABLE_SEMANTIC_SCHOLAR: "true" }, secrets: configuredSecrets, current_version: "5.0" });
  page.on("pageerror", (error) => failures.push(error.message));
  await page.route("**/api/**", async (route) => {
    const endpoint = new URL(route.request().url()).pathname;
    const json = (value) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(value) });
    if (endpoint === "/api/auth/status") return json({ enabled: true, authenticated: true, configured: true, username: "proxy_manager", role: "advanced", capabilities: roleCapabilities("advanced") });
    if (endpoint === "/api/i18n") return json({ items: llmTranslations });
    if (endpoint === "/api/settings") {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON();
        saves.push(body);
        config = { ...config, ...body.config };
        for (const [key, value] of Object.entries(body.env || {})) if (credentialScopes[key] && String(value).trim()) configuredSecrets[key] = true;
        for (const key of body.clear_env || []) delete configuredSecrets[key];
      }
      return json(settings());
    }
    if (endpoint === "/api/version") return json({ current_version: "5.0", checked: true });
    if (endpoint === "/api/subscriptions/status") return json({ providers: {}, accounts: [], active: null });
    if (endpoint === "/api/backups") return json({ items: [] });
    if (endpoint === "/api/status/daily") return json({ can_start: true, is_active: false, task: { state: "succeeded", label: "每日研究", phase: "已完成", total: 5, current: 5, started_at: "2026-11-08T08:00:00", counters: { registered: 5, scored: 5, analyzed: 3, completed: 5, failed: 0 } }, queue: { pending: 0, retry: 0 } });
    if (endpoint === "/api/accounts") return json({ enabled: true, username: "proxy_manager", role: "advanced", capabilities: roleCapabilities("advanced"), items: ["proxy_manager", "researcher", "writer", "reader", "visitor", "guest_reader"].map((username, index) => ({ username, role_code: index < 2 ? "advanced" : index === 2 ? "user" : "guest", is_owner: false, current: index === 0 })) });
    failures.push(`Unexpected proxy API: ${endpoint}`);
    return json({});
  });
  const go = async (route, selector) => {
    await page.goto(`${base}/#${route}`);
    await page.locator(selector).waitFor({ state: "visible" });
    await page.evaluate(() => Promise.all(document.querySelector("#page-root").getAnimations().map((animation) => animation.finished.catch(() => {}))));
  };
  const scopeEditor = () => page.locator("#proxy-scope-editor");
  const values = () => scopeEditor().locator("[data-tag-value]").evaluateAll((buttons) => buttons.map((button) => button.dataset.tagValue).sort());
  const selected = () => scopeEditor().locator('[data-tag-remove="proxy-scope"]').evaluateAll((buttons) => buttons.map((button) => button.dataset.tagValue).sort());
  const expectChoices = async (...extra) => assert.deepEqual(await values(), [...alwaysAvailable, ...extra].sort());
  const add = async (value) => {
    await scopeEditor().locator('[data-tag-selector="proxy-scope"] summary').scrollIntoViewIfNeeded();
    await page.evaluate(() => new Promise(requestAnimationFrame));
    await scopeEditor().locator('[data-tag-selector="proxy-scope"] summary').click();
    await scopeEditor().locator(`[data-tag-add="proxy-scope"][data-tag-value="${value}"]`).click();
    await scopeEditor().locator(`[data-tag-remove="proxy-scope"][data-tag-value="${value}"]`).waitFor();
  };
  const remove = async (value) => {
    await scopeEditor().locator(`[data-tag-remove="proxy-scope"][data-tag-value="${value}"]`).click();
    await scopeEditor().locator(`[data-tag-remove="proxy-scope"][data-tag-value="${value}"]`).waitFor({ state: "hidden" });
  };
  const save = async () => {
    const response = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/settings" && response.request().method() === "PUT");
    await page.locator("#save-button").click();
    await response;
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("has-unsaved"));
    return saves.at(-1);
  };
  const reload = async () => {
    const loaded = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/settings" && response.request().method() === "GET");
    if (await page.locator("#save-button").evaluate((button) => button.classList.contains("has-unsaved"))) {
      page.once("dialog", (dialog) => dialog.accept());
    }
    await page.locator("#reload-button").click();
    await loaded;
    await page.waitForFunction(() => !document.querySelector("#save-button").classList.contains("has-unsaved"));
    await scopeEditor().waitFor();
    await page.waitForLoadState("networkidle");
  };
  try {
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices();
    assert.deepEqual(await selected(), ["proxy_arxiv"]);
    for (const key of [...alwaysAvailable, ...hiddenScopes]) assert.equal(await page.locator(`[data-field="${key}"]`).count(), 0, "Proxy scopes use chips instead of individual checkboxes");
    await page.evaluate(() => { window.__proxyHeader = document.querySelector(".page-header"); });
    await add("proxy_huggingface_papers");
    await remove("proxy_arxiv");
    assert.equal(await page.locator('#save-button').evaluate((button) => button.classList.contains("has-unsaved")), true);
    assert.equal(await page.locator('[data-card-id="advanced:网络代理设置"] [data-save-hint]').isVisible(), true);
    assert.equal(await page.evaluate(() => window.__proxyHeader === document.querySelector(".page-header")), true, "Chip edits must preserve the page header");
    const saved = await save();
    assert.equal(saved.config.proxy_huggingface_papers, true);
    assert.equal(saved.config.proxy_arxiv, false);
    for (const key of hiddenScopes) {
      assert.equal(Object.hasOwn(saved.config, key), false, `Hidden ${key} must be excluded from the patch`);
      assert.equal(config[key], true, `Hidden ${key} must preserve its saved value`);
    }
    assert.equal(Object.hasOwn(saved.config, "proxy_scope"), false, "Scope chips must save the existing boolean contract");
    await reload();
    await expectChoices();
    assert.deepEqual(await selected(), ["proxy_huggingface_papers"]);

    // Each supported saved credential independently enables its service;
    // notification scope accepts any one webhook or Telegram bot token.
    for (const [key, scope] of Object.entries(credentialScopes)) {
      configuredSecrets = { [key]: true };
      await reload();
      await expectChoices(scope);
      assert((await selected()).includes(scope));
    }
    configuredSecrets = {};
    await reload();
    await expectChoices();

    // Unsaved credentials become available across real page navigation;
    // discarding a new secret hides it without changing saved proxy flags.
    await go("configuration/api", '[data-field="ZOTERO_API_KEY"]');
    for (const key of ["OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "ZOTERO_API_KEY"]) await page.locator(`[data-field="${key}"]`).fill("synthetic-proxy-key");
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices("proxy_openalex", "proxy_semantic_scholar", "proxy_zotero");
    assert.equal(saves.length, 1, "New draft credentials must not be saved implicitly");
    await go("configuration/api", '[data-field="ZOTERO_API_KEY"]');
    for (const key of ["OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "ZOTERO_API_KEY"]) {
      const input = page.locator(`[data-field="${key}"]`);
      // Secret controls are blank after navigation; make an actual edit
      // before erasing so the browser emits the clearing input event.
      await input.fill("synthetic-discarded-key");
      await input.fill("");
    }
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices();

    await go("configuration/api", '[data-field="ZOTERO_API_KEY"]');
    await page.locator('[data-field="ZOTERO_API_KEY"]').fill("synthetic-proxy-key");
    configuredSecrets = { ZOTERO_API_KEY: true };
    // There is no credential-delete control in this UI. Seed only the
    // pending-clear state to verify it wins over both saved and draft keys.
    await page.evaluate(() => { state.draft.clearEnv.add("ZOTERO_API_KEY"); });
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices();
    await page.evaluate(() => { state.draft.clearEnv.delete("ZOTERO_API_KEY"); });
    configuredSecrets = {};
    await save();
    await reload();
    await expectChoices("proxy_zotero");
    await go("configuration/api", '[data-field="ZOTERO_API_KEY"]');
    await page.locator('[data-field="ZOTERO_API_KEY"]').fill("");
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices("proxy_zotero");

    await go("configuration/notifications", '[data-field="GENERIC_WEBHOOK_URL"]');
    await page.locator('[data-field="GENERIC_WEBHOOK_URL"]').fill("https://notifications.example.test/synthetic");
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices("proxy_zotero", "proxy_notifications");
    await go("configuration/notifications", '[data-field="GENERIC_WEBHOOK_URL"]');
    await page.locator('[data-field="GENERIC_WEBHOOK_URL"]').fill("https://notifications.example.test/discarded");
    await page.locator('[data-field="GENERIC_WEBHOOK_URL"]').fill("");
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices("proxy_zotero");
    await go("configuration/notifications", '[data-field="TELEGRAM_BOT_TOKEN"]');
    await page.locator('[data-field="TELEGRAM_BOT_TOKEN"]').fill("synthetic-telegram-token");
    await go("system/backup_sync", '[data-field="WEBDAV_PASSWORD"]');
    await page.locator('[data-field="WEBDAV_PASSWORD"]').fill("synthetic-webdav-password");
    await go("configuration/advanced", "#proxy-scope-editor");
    await expectChoices("proxy_zotero", "proxy_notifications", "proxy_webdav");
    await save();
    await reload();
    await expectChoices("proxy_zotero", "proxy_notifications", "proxy_webdav");

    for (const language of ["zh-CN", "en"]) {
      await page.setViewportSize({ width: 1280, height: 900 });
      await page.waitForFunction(() => !document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
      if (await page.locator("html").getAttribute("lang") !== language) {
        await page.locator("#language-button").click();
        await page.waitForFunction((language) => document.documentElement.lang === language, language).catch(async (error) => {
          const diagnostic = await page.evaluate(() => ({ language: document.documentElement.lang, stateLanguage: state.language, page: state.page, translationsLoaded: state.translationsLoaded, button: document.querySelector("#language-button").outerHTML, content: document.querySelector("#page-root").innerText.slice(0, 500) }));
          throw new Error(`${error.message}\n${JSON.stringify({ diagnostic, failures })}`);
        });
        await scopeEditor().waitFor();
      }
      for (const width of [1280, 320]) {
        await page.setViewportSize({ width, height: 900 });
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `Proxy scopes must fit ${language}/${width}px`);
        if (language === "en") assert(!/[\u4e00-\u9fff]/.test(await scopeEditor().innerText()));
        await add("proxy_arxiv");
        await remove("proxy_arxiv");
        await remove("proxy_webdav");
        await add("proxy_webdav");
        assert.equal(await page.locator('[data-card-id="advanced:网络代理设置"] [data-save-hint]').isVisible(), true);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `Proxy chip edits must fit ${language}/${width}px`);
      }
    }
    await page.setViewportSize({ width: 1280, height: 900 });
    await save();
    for (const key of hiddenScopes) assert.equal(config[key], true, `Proxy edits must not clear hidden ${key}`);
    if (destination) {
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.waitForFunction(() => !Array.from(document.querySelectorAll(".toast")).some((element) => element.getClientRects().length));
      for (const language of ["zh-CN", "en"]) {
        await page.setViewportSize({ width: 1440, height: 1000 });
        if (await page.locator("html").getAttribute("lang") !== language) {
          await page.locator("#language-button").click();
          await page.waitForFunction((language) => document.documentElement.lang === language, language);
        }
        const suffix = language === "en" ? "en" : "zh";
        // A tall capture viewport leaves room below the final settings card
        // for the menu, so the crop includes only the scope editor.
        await page.setViewportSize({ width: 1440, height: 5000 });
        await go("configuration/advanced", "#proxy-scope-editor");
        await scopeEditor().scrollIntoViewIfNeeded();
        await scopeEditor().locator('[data-tag-selector="proxy-scope"] summary').click();
        await scopeEditor().locator('[role="listbox"]').waitFor({ state: "visible" });
        const clip = await scopeEditor().evaluate((node) => {
          const box = node.getBoundingClientRect();
          const menu = node.querySelector('[role="listbox"]').getBoundingClientRect();
          const left = Math.max(0, Math.min(box.left, menu.left) - 16);
          const top = Math.max(0, Math.min(box.top, menu.top) - 16);
          return { x: left, y: top, width: Math.min(innerWidth, Math.max(box.right, menu.right) + 16) - left, height: Math.min(innerHeight, Math.max(box.bottom, menu.bottom) + 16) - top };
        });
        assert.equal(await page.locator('input[type="password"]').evaluateAll((inputs) => inputs.some((input) => input.value)), false);
        await page.screenshot({ path: path.join(destination, `proxy-scope-${suffix}.png`), clip, animations: "disabled" });
        await page.keyboard.press("Escape");
        await page.setViewportSize({ width: 1440, height: 950 });
        await go("run/daily_research", "#daily-status-content progress");
        await page.evaluate(() => window.scrollTo(0, 0));
        await assertSidebarTools(page);
        await page.screenshot({ path: path.join(destination, `desktop-overview-${suffix}.png`), fullPage: false, animations: "disabled" });
        await page.setViewportSize({ width: 390, height: 900 });
        await go("configuration/accounts", "#accounts-content .accounts-table");
        await assertNativeTable(page.locator("#accounts-content .table-wrap"), { columns: 3, label: `390px account screenshot ${suffix}`, scroll: true });
        await page.locator("#accounts-content .section-card").last().screenshot({ path: path.join(destination, `mobile-table-${suffix}.png`), animations: "disabled" });
      }
      console.log("Supplemental screenshots captured: bilingual proxy scopes, desktop overview, and 390px tables.");
    }
    assert.deepEqual(failures, []);
    console.log("Proxy scopes passed (chips, dirty state, boolean persistence, credential visibility, drafts, pending clears, languages, and narrow screens).");
  } finally {
    await page.close();
  }
}

// These interactions use their real controls and synthetic network responses.
// Keep this small suite independently runnable while retaining full-smoke coverage.
async function runInputLogFeedbackChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const failures = [];
  const requests = [];
  const saves = [];
  const destination = process.env.ADR_INPUT_LOG_SCREENSHOT_DIR;
  if (destination) { assert(path.resolve(destination).startsWith("/tmp/")); fs.mkdirSync(destination, { recursive: true }); }
  let role = "owner";
  let authenticated = true;
  let saveGate = null;
  let searchSourceGate = null;
  let logGate = null;
  let saveError = false;
  let logRevision = 0;
  let captureLogs = false;
  const rotated = { id: "rotated", name: "system.log.2026-11-14", category: "system", modified_at: "2026-11-14T08:04:00", size_bytes: 8900 };
  const screenshotArchives = Array.from({ length: 44 }, (_, index) => ({
    ...rotated, id: `rotated-${index}`, name: `system.log.${index + 1}`,
  }));
  const screenshotLogs = [
    { ...logs[0], name: "daily_20261114_080000.log" },
    { ...logs[1], name: "daily_retry_20261113.log" },
    rotated, ...screenshotArchives,
    ...["notifications", "update", "webdav", "zotero"].map((prefix) => ({
      ...logs[0], id: prefix, category: "other", name: `${prefix}_20261114.log`,
    })),
  ];
  const activeGates = new Set();
  const providers = ["api_openai", "api_gateway"];
  const providerKeys = providers.map((id) => `LLM_PROVIDER_${id.toUpperCase()}__API_KEY`);
  const thirdParty = { OPENALEX_API_KEY: "openalex", SEMANTIC_SCHOLAR_API_KEY: "semantic_scholar", ZOTERO_API_KEY: "zotero", MINERU_API_KEY: "mineru" };
  const secrets = Object.fromEntries([...providerKeys, ...Object.keys(thirdParty)].map((key) => [key, true]));
  let config = {
    research_context: "Synthetic interaction research", daily_max_papers_per_run: 5, pdf_parser_mode: "mineru",
    notifications_enabled: true, notify_email_enabled: true, webdav_enabled: true,
    llm_workspace: {
      version: 1, api_providers: providers.map((id, index) => ({ id, name: index ? "Research Gateway" : "OpenAI", base_url: `https://provider-${index}.example.test/v1`, models: ["fixture-model"] })),
      subscription_models: {}, roles: { cheap: { auth_mode: "api_key", provider_id: providers[0], model: "fixture-model" }, smart: { auth_mode: "api_key", provider_id: providers[1], model: "fixture-model" } },
    },
  };
  const logContent = (id) => [
    ...Array.from({ length: 140 }, (_, index) => `2026-11-14 08:${String(Math.floor(index / 60)).padStart(2, "0")}:${String(index % 60).padStart(2, "0")} INFO Synthetic progress ${index + 1}/140`),
    ...Array.from({ length: captureLogs ? 0 : 49_850 }, (_, index) => `INFO Synthetic archive stage ${index + 1}`),
    "2026-11-14 08:03:00 | INFO     | fixture | Synthetic task started (mentions ERROR and Traceback)",
    "2026-11-14T08:03:01.456Z WARN Synthetic retry scheduled",
    "2026-11-14 08:03:02 [WARNING] Synthetic optional source unavailable",
    "2026-11-14 08:03:03,125 [fixture] ERROR: Synthetic step failed (mentions INFO)",
    "CRITICAL: Synthetic task stopped",
    "2026-11-14 08:03:04 INFO Synthetic dense tokens " + "2026-11-14T08:03:04Z INFO DEBUG WARN ERROR ".repeat(35),
    "Traceback (most recent call last):",
    ...(captureLogs ? ["  SyntheticSourceError: optional source temporarily unavailable", "2026-11-14 08:03:04 INFO Retry completed; task resumed"] : [
      '  SyntheticError: <script>window.__logExecuted=true</script>',
      '  <img src="invalid" onerror="window.__logExecuted=true"> & <literal> "quoted"',
      "配置已保存。\t刷新最新日志\t关闭",
    ]),
    `2026-11-14 08:03:05 INFO Synthetic ${id} revision ${logRevision} complete`,
  ].join("\r\n") + "\n";
  const logFixtures = new Map();
  const settings = () => ({ config, env: { ENABLE_OPENALEX: "true", ENABLE_SEMANTIC_SCHOLAR_TLDR: "true" }, secrets, builtin_sources: [], current_version: "5.0" });
  page.on("pageerror", (error) => failures.push(error.message));
  await page.context().route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) { failures.push(`Unexpected external request: ${url.origin}`); return route.abort(); }
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const method = route.request().method();
    const body = method === "GET" ? null : route.request().postDataJSON();
    requests.push({ endpoint, method, body, query: Object.fromEntries(url.searchParams) });
    let payload;
    let status = 200;
    if (endpoint === "/api/auth/status") payload = { enabled: true, configured: true, authenticated, username: authenticated ? "fixture_user" : "", role, capabilities: roleCapabilities(role) };
    else if (endpoint === "/api/i18n") payload = { items: catalogueTranslations };
    else if (endpoint === "/api/settings") {
      if (method === "PUT") {
        saves.push(body);
        const gate = saveGate; saveGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; activeGates.delete(gate); }
        if (saveError) { status = 503; payload = { detail: "Synthetic save unavailable" }; }
        else {
          config = { ...config, ...body.config };
          for (const [key, value] of Object.entries(body.env || {})) if (value) secrets[key] = true;
        }
      }
      payload ||= settings();
    } else if (endpoint === "/api/version") payload = { current_version: "5.0", checked: true, update_available: false };
    else if (endpoint === "/api/subscriptions/status") payload = { providers: {}, accounts: [], active: null };
    else if (endpoint === "/api/llm/providers/models") payload = { models: [{ id: "fixture-model", display_name: "Fixture model" }] };
    else if (endpoint.startsWith("/api/connections/")) payload = { ok: true, message: "Synthetic connection succeeded" };
    else if (endpoint === "/api/backups") payload = { items: [] };
    else if (endpoint === "/api/papers") {
      const gate = url.searchParams.has("sources_only") && searchSourceGate;
      if (gate) {
        searchSourceGate = null;
        gate.started.resolve();
        await gate.release.promise;
        activeGates.delete(gate);
      }
      if (url.searchParams.get("query") === "Synthetic folded paper") {
        payload = { available: true, sources: ["arxiv"], summary: true, total: 1, items: [
          { entity_id: "folded-entity", source: "arxiv", paper_id: "fixture-paper", title: "Synthetic folded paper", total_score: 0, is_qualified: false },
        ] };
      } else if (url.searchParams.get("query") === "Synthetic paged papers") {
        const offset = Number(url.searchParams.get("offset"));
        const limit = Number(url.searchParams.get("limit"));
        const items = Array.from({ length: 21 }, (_, index) => ({
          source: "arxiv", paper_id: `paged-${index + 1}`, title: `Synthetic paper ${index + 1}`,
        }));
        payload = { available: true, sources: ["arxiv"], summary: true, total: items.length, items: items.slice(offset, offset + limit) };
      } else {
        payload = { available: true, sources: gate ? ["outdated_fixture"] : ["arxiv"], items: [], total: 0 };
      }
    } else if (endpoint === "/api/papers/folded-entity") {
      assert.equal(url.searchParams.get("source"), "arxiv");
      assert.equal(url.searchParams.get("paper_id"), "fixture-paper");
      if (requests.filter((item) => item.endpoint === endpoint).length === 1) {
        status = 503;
        payload = { detail: "Synthetic details unavailable" };
      } else {
        payload = { authors: ["Fixture Author"], variants: [{ source: "arxiv", analysis: { value: "Synthetic analysis" } }] };
      }
    }
    else if (endpoint === "/api/logs") payload = logDirectoryFixture(captureLogs ? screenshotLogs : logs, url.searchParams);
    else if (/^\/api\/logs\/(l[12]|rotated)$/.test(endpoint)) {
      const gate = !url.searchParams.has("version") && logGate;
      if (gate) {
        logGate = null;
        gate.started.resolve();
        await gate.release.promise;
        activeGates.delete(gate);
      }
      try {
        const key = `${captureLogs}:${logRevision}:${endpoint}`;
        if (!logFixtures.has(key)) {
          logFixtures.set(key, logContentFixture(logContent(endpoint.split("/").at(-1)), logRevision.toString(16).padStart(32, "0")));
        }
        return await serveLogFixture(route, url.searchParams, logFixtures.get(key));
      } catch (error) {
        if (!gate) throw error;
      }
      return;
    }
    else { failures.push(`Unexpected interaction request: ${method} ${endpoint}`); payload = {}; }
    await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });
  });
  const frames = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const settleScreenshot = async () => {
    await page.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all(document.querySelector("#app").getAnimations({ subtree: true })
        .filter((animation) => animation.effect.getTiming().iterations !== Infinity)
        .map((animation) => animation.finished.catch(() => {})));
    });
    await frames();
    await page.mouse.move(0, 0);
  };
  const go = async (route, selector) => {
    await page.goto(`${base}/#${route}`);
    await page.locator(selector).waitFor({ state: "visible" });
    await frames();
  };
  const requestCount = (endpoint) => requests.filter((item) => item.endpoint === endpoint).length;
  const lastBody = (endpoint) => requests.filter((item) => item.endpoint === endpoint).at(-1)?.body;
  const clickRequest = async (selector, endpoint) => {
    const response = page.waitForResponse((response) => new URL(response.url()).pathname === endpoint);
    await page.locator(selector).click(); await response; await frames();
    return lastBody(endpoint);
  };
  const save = async () => {
    await clickRequest("#save-button", "/api/settings");
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
    return saves.at(-1);
  };
  const shortcut = (options = {}) => page.evaluate((options) => {
    const event = new KeyboardEvent("keydown", { key: "s", code: "KeyS", ctrlKey: true, bubbles: true, cancelable: true, ...options });
    (document.activeElement || document).dispatchEvent(event);
    return event.defaultPrevented;
  }, options);
  const assertBottom = async () => {
    await page.waitForFunction(() => {
      const node = document.querySelector("pre.log-viewer");
      return node?.getAttribute("aria-busy") === "false" && node.scrollHeight > node.clientHeight
        && node.scrollHeight - node.clientHeight - node.scrollTop <= 2;
    });
  };
  const assertVisibleTail = async (id = captureLogs ? rotated.id : "l1") => {
    await assertBottom();
    const lines = logContent(id).match(/[^\r\n]*(?:\r\n|[\r\n]|$)/g).filter((line) => line.length);
    const rendered = await page.locator("pre.log-viewer").evaluate((node) => ({
      text: node.textContent,
      rows: [...node.querySelectorAll(".log-line")].map((row) => Number(row.dataset.line)),
    }));
    assert(rendered.rows.length > 0 && rendered.rows.length < 140, "Only viewport rows and a small buffer should be mounted");
    assert.equal(rendered.rows.at(-1), lines.length, "The final physical row must be rendered at the bottom");
    assert.equal(rendered.text, lines.slice(rendered.rows[0] - 1).join(""), "Rendered log text and line endings must remain byte-for-byte unchanged");
    assert.equal(await page.locator("pre.log-viewer script, pre.log-viewer img, pre.log-viewer literal").count(), 0, "Log markup must render only as text");
    assert.equal(await page.evaluate(() => Boolean(window.__logExecuted)), false);
    const marks = await page.locator("pre.log-viewer").evaluate((viewer) => [...viewer.querySelectorAll("span")].map((node) => ({
      text: node.textContent, color: getComputedStyle(node).color, parentColor: getComputedStyle(node.parentElement).color,
    })));
    for (const token of ["INFO", "WARN", "WARNING", "ERROR", "CRITICAL", "Traceback"]) {
      assert(marks.some((mark) => mark.text.includes(token) && mark.color !== mark.parentColor), `${token} should have a visible log highlight`);
    }
    assert(marks.some((mark) => mark.text.includes("2026-11-14") && mark.color !== mark.parentColor), "Log timestamps should have a visible highlight");
  };
  try {
    await go("configuration/api", "#llm-providers");
    const expectedKeys = {};
    for (const [index, id] of providers.entries()) {
      const card = page.locator(`[data-llm-provider="${id}"]`);
      if (!await card.evaluate((node) => node.open)) await card.locator("summary").click();
      const input = card.locator("[data-provider-key]");
      const expected = `fixture ${index} internal space`;
      expectedKeys[providerKeys[index]] = expected;
      await input.fill(` \t${expected}\u00a0 `);
      await input.blur();
      assert.equal(await input.inputValue(), expected, "Provider key input should trim outer whitespace only");
      const catalogue = await clickRequest(`[data-llm-provider="${id}"] [data-provider-fetch]`, "/api/llm/providers/models");
      assert.equal(catalogue.api_key, expected); assert.equal(catalogue.provider_id, id);
      const selectedRole = index ? "smart" : "cheap";
      const tested = await clickRequest(`[data-test-llm="${selectedRole}"]`, `/api/connections/${selectedRole}_llm`);
      assert.equal(tested.api_key, expected); assert.equal(tested.provider_id, id);
    }
    for (const [key, service] of Object.entries(thirdParty)) {
      const expected = `fixture ${service} internal space`;
      expectedKeys[key] = expected;
      const input = page.locator(`[data-field="${key}"]`);
      await input.fill(` \t${expected}\u00a0 `); await input.blur();
      assert.equal(await input.inputValue(), expected, `${key} input should trim outer whitespace only`);
      const button = service === "zotero" ? "[data-test-zotero]" : service === "mineru" ? "[data-test-mineru]" : `[data-test-third="${service}"]`;
      assert.equal((await clickRequest(button, `/api/connections/${service}`)).api_key, expected);
    }
    await go("configuration/notifications", '[data-field="SMTP_PASSWORD"]');
    const ordinaryPassword = "  fixture password with spaces  ";
    await page.locator('[data-field="SMTP_PASSWORD"]').fill(ordinaryPassword);
    await page.locator('[data-field="SMTP_PASSWORD"]').blur();
    assert.equal(await page.locator('[data-field="SMTP_PASSWORD"]').inputValue(), ordinaryPassword);
    await go("system/backup_sync", '[data-field="WEBDAV_PASSWORD"]');
    await page.locator('[data-field="WEBDAV_PASSWORD"]').fill(ordinaryPassword);
    const saved = await save();
    for (const [key, expected] of Object.entries(expectedKeys)) assert.equal(saved.env[key], expected, `${key} save payload should preserve its trimmed draft across navigation`);
    for (const key of ["SMTP_PASSWORD", "WEBDAV_PASSWORD"]) assert.equal(saved.env[key], ordinaryPassword, `${key} must retain leading and trailing spaces`);

    await go("configuration/api", "#llm-providers");
    for (const id of providers) {
      const card = page.locator(`[data-llm-provider="${id}"]`);
      if (!await card.evaluate((node) => node.open)) await card.locator("summary").click();
      await card.locator("[data-provider-key]").fill(" \t\u00a0 ");
      await card.locator("[data-provider-key]").blur();
      assert.equal(await card.locator("[data-provider-key]").inputValue(), "");
      assert.equal((await clickRequest(`[data-llm-provider="${id}"] [data-provider-fetch]`, "/api/llm/providers/models")).api_key, undefined, "Blank provider draft should fall back to the saved key");
    }
    for (const key of Object.keys(thirdParty)) {
      await page.locator(`[data-field="${key}"]`).fill(" \t\u00a0 ");
      await page.locator(`[data-field="${key}"]`).blur();
    }
    const blankSaved = await save();
    for (const key of Object.keys(expectedKeys)) {
      assert(!blankSaved.env[key], `${key} blank input must not replace the saved key`);
      assert(!(blankSaved.clear_env || []).includes(key), `${key} blank input must not clear the saved key`);
    }
    console.log("Input/log feedback: API key boundaries and unchanged password values passed.");

    await go("configuration/keywords", '[data-field="research_context"]');
    const research = page.locator('[data-field="research_context"]');
    for (const modifier of [{ ctrlKey: true, metaKey: false }, { ctrlKey: false, metaKey: true }]) {
      await research.fill("Synthetic keyboard draft");
      const before = saves.length;
      assert.equal(await shortcut({ ...modifier, repeat: true }), true, "Held save shortcut should suppress the browser dialog");
      await frames(); assert.equal(saves.length, before, "A repeated keydown alone must not submit settings");
      const gate = { started: deferred(), release: deferred() }; saveGate = gate; activeGates.add(gate);
      assert.equal(await shortcut(modifier), true, "Save shortcut should prevent the browser save dialog");
      await gate.started.promise;
      assert.equal(saves.length, before + 1); assert.equal(saves.at(-1).config.research_context, "Synthetic keyboard draft");
      await research.fill("Synthetic draft edited while saving");
      assert.equal(await shortcut(modifier), true);
      assert.equal(await shortcut({ ...modifier, repeat: true }), true);
      await frames(); assert.equal(saves.length, before + 1, "Pending save should accept only one request");
      gate.release.resolve();
      await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
      assert.equal(await research.inputValue(), "Synthetic draft edited while saving");
      assert.equal(await page.locator("#save-button").evaluate((node) => node.classList.contains("has-unsaved")), true);
      assert.equal((await save()).config.research_context, "Synthetic draft edited while saving");
    }
    saveError = true;
    await research.fill("Synthetic retry draft");
    const failedSave = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/settings" && response.status() === 503);
    await shortcut(); await failedSave;
    await page.locator(".toast.error", { hasText: "Synthetic save unavailable" }).waitFor();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
    assert.equal(await research.inputValue(), "Synthetic retry draft");
    assert.equal(await page.locator("#save-button").evaluate((node) => node.classList.contains("has-unsaved")), true);
    saveError = false; await save();

    const catalog = { started: deferred(), release: deferred() };
    searchSourceGate = catalog;
    activeGates.add(catalog);
    await go("content/paper_search", "#search-query");
    await catalog.started.promise;
    const searchBefore = requestCount("/api/papers");
    assert.equal(requests.filter((item) => item.endpoint === "/api/papers").at(-1).query.sources_only, "1");
    await page.locator("#search-query").fill("Synthetic quantum search");
    await page.locator("#search-from").fill("2026-08-01");
    await page.locator("#search-score").fill("0");
    await page.locator("#search-query").dispatchEvent("keydown", { key: "Enter", code: "Enter", isComposing: true, bubbles: true, cancelable: true });
    await frames(); assert.equal(requestCount("/api/papers"), searchBefore, "IME confirmation must not execute a search");
    const searched = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/papers" && new URL(response.url()).searchParams.get("query") === "Synthetic quantum search");
    await page.locator("#search-query").press("Enter"); await searched;
    assert.equal(requestCount("/api/papers"), searchBefore + 1);
    assert.equal(requests.filter((item) => item.endpoint === "/api/papers").at(-1).query.query, "Synthetic quantum search");
    assert.equal(requests.at(-1).query.completed_from, "2026-08-01");
    assert.equal(requests.at(-1).query.min_score, "0");
    await page.locator("#search-source option[value=arxiv]").waitFor({ state: "attached" });
    await setSelectValue(page, "#search-source", "arxiv");
    await clickRequest("#search-run", "/api/papers");
    assert.equal(requests.at(-1).query.source, "arxiv");
    const catalogResponse = page.waitForResponse((response) => new URL(response.url()).searchParams.has("sources_only"));
    await page.locator("#search-query").fill("Unsubmitted draft");
    catalog.release.resolve();
    await catalogResponse; await frames();
    assert.equal(await page.locator("#search-source").inputValue(), "arxiv");
    assert.equal(await page.locator("#search-source option[value=outdated_fixture]").count(), 0);
    assert.equal(await page.locator("#search-query").inputValue(), "Unsubmitted draft");
    await page.locator("#search-results .empty-state").waitFor();
    console.log("Input/log feedback: save shortcuts, concurrent drafts, failure recovery, and search while sources load passed.");

    await go("system/logs", "pre.log-viewer");
    const revisitBefore = requestCount("/api/papers");
    await go("content/paper_search", "#search-query");
    await page.locator("#search-source option[value=arxiv]").waitFor({ state: "attached" });
    assert.equal(requestCount("/api/papers"), revisitBefore + 1, "Reopening an executed search should reuse its response for sources");
    assert.equal(requests.filter((item) => item.endpoint === "/api/papers").at(-1).query.query, "Synthetic quantum search");
    await page.locator("#search-query").fill("Synthetic folded paper");
    await clickRequest("#search-run", "/api/papers");
    assert.equal(requests.at(-1).query.summary, "1");
    const paper = page.locator("#search-results .paper-card");
    await paper.waitFor();
    assert.equal(await page.locator("#search-results .page-size-control").count(), 0);
    const detailEndpoint = "/api/papers/folded-entity";
    assert.equal(requestCount(detailEndpoint), 0, "Collapsed papers must not fetch stored analyses");
    assert.equal(await paper.locator(".paper-variant").count(), 0);
    await paper.locator(":scope > summary").click();
    await paper.getByRole("alert").waitFor();
    assert.equal(await paper.getByRole("alert").textContent(), "Synthetic details unavailable");
    await paper.locator(".paper-content button").click();
    await paper.locator(".paper-analysis").waitFor();
    assert.equal(await paper.locator(".paper-content").getByText("Fixture Author", { exact: false }).count(), 1);
    await paper.locator(":scope > summary").click();
    await paper.locator(":scope > summary").click();
    await frames();
    assert.equal(requestCount(detailEndpoint), 2, "Reopening must reuse the loaded details");
    await page.locator("#search-query").fill("Synthetic paged papers");
    await clickRequest("#search-run", "/api/papers");
    const searchPager = page.locator("#search-results .pager");
    const previous = searchPager.locator("#search-prev");
    const next = searchPager.locator("#search-next");
    await next.waitFor();
    assert.equal(await previous.isDisabled(), true);
    assert.equal(await next.getAttribute("aria-label"), "下一页");
    assert.equal(await next.locator("svg").count(), 1);
    await next.press("Enter");
    await page.locator("#search-results .paper-card summary", { hasText: "Synthetic paper 21" }).waitFor();
    assert.equal(await next.isDisabled(), true);
    assert.equal(requests.at(-1).query.offset, "20");
    await previous.click();
    await page.locator("#search-results .paper-card").nth(19).waitFor();
    assert.equal(requests.at(-1).query.offset, "0");
    const openStarted = await page.evaluate(() => performance.now());
    await go("system/logs", "pre.log-viewer");
    await assertBottom();
    const openElapsed = await page.evaluate((start) => Math.round(performance.now() - start), openStarted);
    await assertVisibleTail();
    const logViewer = page.locator("pre.log-viewer");
    const rows = logViewer.locator(".log-line");
    const dense = rows.filter({ hasText: "Synthetic dense tokens" });
    assert.equal(await page.locator("#logs-workspace .pager").count(), 0);
    assert.equal(await dense.locator(".log-timestamp, .log-level").count(), 5);
    assert(await dense.evaluate((row) => row.offsetHeight > 2 * row.previousElementSibling.offsetHeight), "Long rows must wrap in the viewport");
    await logViewer.evaluate((node) => { node.scrollTop = node.scrollHeight / 2; });
    await logViewer.locator('.log-line[data-line="25000"]').waitFor();
    assert((await rows.count()) < 140);
    const topRowNumber = () => logViewer.evaluate((node) => {
      const top = node.getBoundingClientRect().top;
      return [...node.querySelectorAll(".log-line")].find((row) => row.getBoundingClientRect().bottom > top)?.dataset.line;
    });
    const middle = await topRowNumber();
    await page.setViewportSize({ width: 390, height: 844 });
    await frames();
    assert.equal(await topRowNumber(), middle, "Wrapping after resize must preserve the visible line");
    await page.setViewportSize({ width: 1440, height: 1000 });
    await logViewer.evaluate((node) => { node.scrollTop = 0; });
    await logViewer.locator('.log-line[data-line="1"]').waitFor();
    assert.match(await rows.first().textContent(), /progress 1\/140/);
    await page.evaluate(() => {
      Object.defineProperty(navigator.clipboard, "writeText", { configurable: true, value: async (value) => { window.fixtureClipboardText = value; } });
    });
    await page.locator("#log-copy").click();
    await page.waitForFunction((value) => window.fixtureClipboardText === value, logContent("l1"));
    const logQuery = page.locator("#log-filter-query");
    const filtered = async () => page.locator('pre.log-viewer[aria-busy="false"]').waitFor({ state: "attached" });
    const filterStarted = await logQuery.evaluate((node) => {
      const start = performance.now();
      node.value = "Synthetic archive";
      node.dispatchEvent(new Event("input", { bubbles: true }));
      return start;
    });
    await filtered();
    const elapsed = await page.evaluate((start) => Math.round(performance.now() - start), filterStarted);
    await rows.filter({ hasText: "Synthetic archive stage 1" }).first().waitFor();
    assert((await rows.count()) < 140);
    console.log(`Log viewport: opened 50,001 lines in ${openElapsed} ms and produced 49,850 filter matches in ${elapsed} ms.`);
    await logQuery.evaluate((node) => {
      node.value = "Synthetic archive stage";
      node.dispatchEvent(new Event("input", { bubbles: true }));
      node.value = "Synthetic pro";
      node.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await filtered();
    await rows.filter({ hasText: "Synthetic progress 1/140" }).waitFor();
    await page.evaluate(() => {
      const viewer = document.querySelector("pre.log-viewer");
      viewer.scrollTop = 100;
    });
    await frames();
    await logViewer.evaluate((viewer) => { window.fixtureFirstLogLine = viewer.querySelector(".log-line"); });
    await logQuery.fill("Synthetic progress");
    await filtered();
    assert.equal(await logViewer.evaluate((viewer) => viewer.querySelector(".log-line") === window.fixtureFirstLogLine && viewer.scrollTop === 100), true, "Identical matches should keep the existing log rows and scroll position");
    await logQuery.fill("progress 140/140");
    await filtered();
    assert.equal(await rows.count(), 1);
    assert.equal(await rows.getAttribute("data-line"), "140");
    await page.locator("#log-copy").click();
    await page.waitForFunction((value) => window.fixtureClipboardText === value, logContent("l1").split(/\r\n/)[139]);
    await logQuery.fill("");
    await page.locator('[data-log-level="ERROR"]').click();
    await filtered();
    const traces = logViewer.locator(".log-line.is-error");
    assert.equal(await traces.filter({ hasText: "Traceback (" }).count(), 1);
    assert.equal(await traces.filter({ hasText: "SyntheticError:" }).count(), 1);
    assert.equal(await rows.filter({ hasText: "Synthetic task started" }).count(), 0);
    assert.equal(await rows.filter({ hasText: "Synthetic dense tokens" }).count(), 0);
    await page.locator("#log-copy").click();
    const tail = logContent("l1").split(/\r\n/).slice(-11);
    await page.waitForFunction((value) => window.fixtureClipboardText === value, [...tail.slice(3, 5), ...tail.slice(6, 9)].join("\n"));
    await logQuery.fill("SyntheticError:");
    await filtered();
    assert.equal(await traces.count(), 1, "Filtered traceback body rows should keep their error styling");
    await logQuery.fill("No matching log row");
    await page.locator(".log-filter-empty").waitFor({ state: "visible" });
    await page.locator('[data-log-level="INFO"]').click();
    await logQuery.fill("Synthetic step failed");
    await filtered();
    assert.equal(await page.locator(".log-filter-empty").isVisible(), true);
    await page.locator('[data-log-level="WARN"]').click();
    await logQuery.fill("");
    await filtered();
    assert.deepEqual(await rows.allTextContents(), tail.slice(1, 3));
    await logQuery.fill("");
    await page.locator('[data-log-level="ALL"]').click();
    await filtered();
    await page.locator("pre.log-viewer").evaluate((node) => { node.scrollTop = 0; });
    assert.equal(await page.locator("pre.log-viewer").evaluate((node) => node.scrollTop), 0);
    await page.locator("#log-scroll-bottom").click(); await assertVisibleTail();
    logRevision += 1;
    await clickRequest("#log-refresh-latest", "/api/logs/l1");
    await assertVisibleTail();
    await page.locator('[data-scroll-select="log-run-select"] summary').click();
    await page.locator('[data-log-select-option][data-log-id="l2"]').click();
    await page.waitForFunction(() => document.querySelector("pre.log-viewer")?.textContent.includes("Synthetic l2"));
    await assertVisibleTail("l2");
    await clickRequest("#log-refresh-latest", "/api/logs/l1");
    await assertVisibleTail();

    const worker = page.workers().find((item) => new URL(item.url()).pathname === "/assets/log-worker.js");
    assert(worker);
    const terminated = new Promise((resolve) => worker.once("close", resolve));
    const slowLog = { started: deferred(), release: deferred() };
    activeGates.add(slowLog);
    logGate = slowLog;
    const aborted = page.waitForEvent("requestfailed", { predicate: (request) => new URL(request.url()).pathname === "/api/logs/l2" });
    const runLogs = page.locator('[data-scroll-select="log-run-select"]');
    await runLogs.locator("summary").click();
    await runLogs.locator('[data-log-id="l2"]').click();
    await slowLog.started.promise;
    await terminated;
    await go("content/paper_search", "#search-query");
    await aborted;
    slowLog.release.resolve();
    await go("system/logs", "pre.log-viewer");
    await assertVisibleTail("l2");
    await page.locator("#log-close").click();
    await logViewer.waitFor({ state: "detached" });
    await runLogs.locator("summary").click();
    await runLogs.locator('[data-log-id="l1"]').click();
    await assertVisibleTail();

    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "en");
    await page.locator("pre.log-viewer").waitFor();
    await assertVisibleTail();
    if (destination) {
      captureLogs = true;
      await clickRequest("#log-refresh-latest", "/api/logs/l1");
      await page.locator('[data-scroll-select="log-system-select"] summary').click();
      await page.locator('[data-log-id="rotated"]').click();
    }
    for (const language of ["zh-CN", "en"]) {
      await page.setViewportSize({ width: 1440, height: 1000 });
      if (await page.locator("html").getAttribute("lang") !== language) {
        await page.locator("#language-button").click();
        await page.waitForFunction((value) => document.documentElement.lang === value, language);
        await page.locator("pre.log-viewer").waitFor();
      }
      await assertVisibleTail();
      await page.locator("#log-scroll-bottom").click();
      await assertBottom();
      const actionNames = language === "en"
        ? ["Copy", "Refresh latest log", "Scroll to bottom", "Close"]
        : ["复制", "刷新最新日志", "滚动到底部", "关闭"];
      assert.deepEqual(await page.locator(".log-term-btn").evaluateAll(buttons => buttons.map(button => [
        button.getAttribute("aria-label"), button.title, button.textContent.trim(),
        button.querySelector("svg")?.getAttribute("aria-hidden"),
      ])), actionNames.map(name => [name, name, "", "true"]));
      const selectedCategory = captureLogs ? "system" : "run";
      const selectedLogLabel = await page.locator(`[data-scroll-select="log-${selectedCategory}-select"] summary > span`).textContent();
      const timestamp = captureLogs
        ? (language === "en" ? "11/14/2026, 08:04:00" : "2026/11/14 08:04:00")
        : (language === "en" ? "09/25/2026, 08:00:00" : "2026/09/25 08:00:00");
      assert(selectedLogLabel.includes(timestamp), "Log selectors must keep a complete localized timestamp");
      await settleScreenshot();
      await assertSidebarTools(page);
      await page.locator("#brand-toggle").click();
      assert.equal(await page.locator("#brand-toggle").getAttribute("aria-expanded"), "false");
      await page.locator("#brand-toggle").click();
      await page.locator(".brand-copy").waitFor({ state: "visible" });
      await page.locator("#theme-button").click();
      await assertVisibleTail();
      await page.locator("#theme-button").click();
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 1000 }); await frames();
        if (width === 390) {
          if (await page.locator("#brand-toggle").getAttribute("aria-expanded") !== "true") await page.locator("#brand-toggle").click();
          await settleScreenshot();
          await assertSidebarTools(page);
          await page.locator("#brand-toggle").click();
          assert.equal(await page.locator("#brand-toggle").getAttribute("aria-expanded"), "false");
        }
        await page.locator("#log-scroll-bottom").click(); await assertBottom();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `Log controls must fit ${language}/${width}px`);
        if (destination) {
          await page.locator("#toast").evaluate((node) => node.replaceChildren());
          await page.evaluate(() => window.scrollTo(0, 0));
          await settleScreenshot();
          await page.screenshot({ path: path.join(destination, `logs-${language}-${width}.png`), animations: "disabled", fullPage: true });
          if (width === 1440) {
            const suffix = language === "en" ? "_en" : "";
            await page.setViewportSize({ width, height: 1650 });
            await page.evaluate(() => window.scrollTo(0, 0));
            await frames();
            await page.locator("#logs-workspace").screenshot({ path: path.join(destination, `webui_logs${suffix}.png`), animations: "disabled" });
            await page.setViewportSize({ width, height: 1000 });
          }
        }
      }
    }
    console.log("Input/log feedback: raw highlighted logs, latest/manual scrolling, bilingual themes, and 390px layout passed.");

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.emulateMedia({ reducedMotion: "no-preference" });
    const toastPaint = await page.evaluate(() => {
      document.querySelector("#toast").replaceChildren();
      toast("Synthetic success", "success"); toast("Synthetic error", "error");
      return [...document.querySelectorAll(".toast")].map((node) => ({
        type: node.className, text: node.textContent, icons: node.querySelectorAll("svg").length,
        hiddenIcon: node.querySelector("svg")?.closest('[aria-hidden="true"]') !== null,
        icon: node.querySelector("svg")?.innerHTML,
        animations: node.getAnimations().map((animation) => ({ duration: animation.effect.getTiming().duration, frames: animation.effect.getKeyframes() })),
      }));
    });
    for (const item of toastPaint) {
      assert.equal(item.icons, 1); assert.equal(item.hiddenIcon, true);
      const fading = item.animations.filter((animation) => animation.frames.some((frame) => Number(frame.opacity) === 0));
      assert(fading.some((animation) => {
        const full = animation.frames.find((frame) => Number(frame.opacity) === 1);
        const entering = full && full.computedOffset * animation.duration;
        return Number(animation.frames[0].opacity) === 0 && entering > 0 && entering <= 400;
      }), "Toasts should briefly fade in");
      assert(fading.some((animation) => {
        const full = animation.frames.findLast((frame) => Number(frame.opacity) === 1);
        const leaving = full && (1 - full.computedOffset) * animation.duration;
        return Number(animation.frames.at(-1).opacity) === 0 && leaving > 0 && leaving <= 400;
      }), "Toasts should briefly fade out at the end of their lifetime");
    }
    assert.notEqual(toastPaint[0].icon, toastPaint[1].icon, "Success and error need distinct status icons");
    await page.evaluate(() => { toast("Synthetic older", "success"); toast('<img src="invalid" onerror="window.__toastExecuted=true"> Synthetic latest', "error"); });
    assert.equal(await page.locator("#toast > .toast").count(), 3);
    assert.equal(await page.locator("#toast > .toast").first().textContent(), "Synthetic error");
    assert.equal(await page.locator("#toast img").count(), 0);
    assert.equal(await page.evaluate(() => Boolean(window.__toastExecuted)), false);
    await page.waitForTimeout(3800);
    assert.equal(await page.locator("#toast > .toast").count(), 3, "Toasts should retain the existing 4.2-second lifetime");
    await page.waitForFunction(() => document.querySelector("#toast").childElementCount === 0, null, { timeout: 1200 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    assert.equal(await page.evaluate(() => { toast("Synthetic reduced motion", "success"); return document.querySelector("#toast .toast").getAnimations().length; }), 0, "Reduced motion should disable toast animation");
    if (destination) {
      for (const language of ["zh-CN", "en"]) {
        await page.setViewportSize({ width: 1440, height: 1000 });
        if (await page.locator("html").getAttribute("lang") !== language) {
          await page.locator("#language-button").click();
          await page.waitForFunction((value) => document.documentElement.lang === value, language);
          await page.locator("pre.log-viewer").waitFor();
        }
        for (const width of [1440, 390]) {
          await page.setViewportSize({ width, height: 1000 });
          await page.locator("#log-scroll-bottom").click(); await assertBottom();
          await page.evaluate(() => window.scrollTo(0, 0));
          await settleScreenshot();
          await page.evaluate((language) => {
            document.querySelector("#toast").replaceChildren();
            toast(language === "en" ? "Settings saved." : "配置已保存。", "success");
            toast(language === "en" ? "Source temporarily unavailable. Retry the task." : "数据源暂时不可用，请重试任务。", "error");
          }, language);
          await page.screenshot({ path: path.join(destination, `toast-status-preview-${language}-${width}.png`), animations: "disabled" });
        }
      }
      await page.setViewportSize({ width: 1440, height: 1000 });
      await go("configuration/keywords", '[data-field="research_context"]');
      for (const language of ["zh-CN", "en"]) {
        if (await page.locator("html").getAttribute("lang") !== language) {
          await page.locator("#language-button").click();
          await page.waitForFunction((value) => document.documentElement.lang === value, language);
        }
        await page.locator('[data-field="research_context"]').fill(language === "en"
          ? "Research focus: quantum sensing, photonic measurements, and robust calibration methods."
          : "研究方向：量子传感、光子测量与稳健的标定方法。");
        await page.locator("#toast").evaluate((node) => node.replaceChildren());
        await save();
        await page.locator("#toast > .toast.success").waitFor();
        assert.equal(await page.locator("#toast > .toast").count(), 1, "The documentation capture should show only the real save confirmation");
        await page.evaluate(() => window.scrollTo(0, 0));
        await settleScreenshot();
        await page.screenshot({ path: path.join(destination, `save-feedback-${language}-1440.png`), animations: "disabled" });
      }
    }

    await page.setViewportSize({ width: 1440, height: 1000 });
    await go("configuration/keywords", '[data-field="research_context"]');
    role = "user";
    await page.reload(); await page.locator('[data-field="research_context"]').waitFor();
    await page.locator('[data-field="research_context"]').fill("Synthetic ordinary-user keyboard draft");
    const userSaved = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/settings" && response.request().method() === "PUT");
    assert.equal(await shortcut(), true); await userSaved;
    assert.equal(saves.at(-1).config.research_context, "Synthetic ordinary-user keyboard draft", "Configure permission should enable shortcuts for ordinary users too");

    // A guest and a logged-out browser may have the global handler, but must
    // never submit configuration through a hidden or unauthorized save control.
    await go("content/paper_search", "#search-query");
    role = "guest";
    await page.reload(); await page.locator("#search-query").waitFor();
    const guestSaves = saves.length;
    await shortcut(); await shortcut({ ctrlKey: false, metaKey: true }); await frames();
    assert.equal(saves.length, guestSaves);
    authenticated = false;
    await page.reload(); await page.locator("#login-form").waitFor({ state: "visible" });
    await page.locator("#login-password").fill(ordinaryPassword);
    assert.equal(await page.locator("#login-password").inputValue(), ordinaryPassword);
    await shortcut(); await shortcut({ ctrlKey: false, metaKey: true }); await frames();
    assert.equal(saves.length, guestSaves, "Login-page shortcuts must not submit configuration");
    assert.deepEqual(failures, []);
    console.log("Input/log feedback passed (API key trimming, unmodified passwords, save shortcuts and drafts, search Enter/IME, raw highlighted logs and scrolling, toast icons/lifetime/reduced motion, guest/login boundaries).");
  } finally {
    for (const gate of activeGates) gate.release.resolve();
    await page.close();
  }
}

async function runLogInsecureClipboardChecks(browser) {
  const page = await browser.newPage();
  const origin = "http://logs.example.test";
  const assets = new Set(["index.html", "app.js", "app-en.js", "app.css", "log-viewer.js", "log-worker.js", "icon.svg", "favicon-32.png"]);
  const archived = { id: "rotated", name: "system.log.2026-11-14", category: "system", modified_at: "2026-11-14T08:04:00", size_bytes: 150 };
  const raw = "INFO Synthetic archived entry\r\nWARN Synthetic one\rINFO Synthetic in between\nWARNING Synthetic two\r\n";
  const filtered = "WARN Synthetic one\nWARNING Synthetic two";
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem("adr-modern-language", "en");
    window.addEventListener("copy", (event) => {
      window.fixtureClipboardText = event.clipboardData.getData("text/plain");
    });
  });
  await page.context().route("**/*", (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    const filename = url.pathname === "/" ? "index.html" : url.pathname.slice("/assets/".length);
    if (assets.has(filename)) return route.fulfill({ path: path.join(staticRoot, filename) });
    const json = (body) => route.fulfill({ json: body });
    if (url.pathname === "/api/auth/status") {
      return json({ enabled: true, configured: true, authenticated: true, username: "fixture_user", role: "owner", capabilities: roleCapabilities("owner") });
    }
    if (url.pathname === "/api/i18n") return json({ items: catalogueTranslations });
    if (url.pathname === "/api/logs") return json(logDirectoryFixture([logs[0], archived], url.searchParams));
    if (url.pathname.startsWith("/api/logs/")) {
      return serveLogFixture(route, url.searchParams, logContentFixture(url.pathname.endsWith("/rotated") ? raw : "INFO Synthetic active log"));
    }
    return json({});
  });
  try {
    await page.goto(`${origin}/#system/logs`);
    assert.deepEqual(await page.evaluate(() => [window.isSecureContext, typeof navigator.clipboard]), [false, "undefined"]);
    await page.locator('[data-scroll-select="log-system-select"] summary').click();
    await page.locator('[data-log-id="rotated"]').click();
    const viewer = page.locator(".log-viewer");
    await viewer.getByText("Synthetic archived entry", { exact: false }).waitFor();
    const copy = page.getByRole("button", { name: "Copy", exact: true });
    await copy.click();
    await page.waitForFunction((value) => window.fixtureClipboardText === value, raw);
    await page.getByRole("button", { name: "WARN", exact: true }).click();
    await copy.click();
    await page.waitForFunction((value) => window.fixtureClipboardText === value, filtered);
    await page.locator("#toast").getByText("Log copied.", { exact: true }).last().waitFor();
    assert.equal(await page.locator(".clipboard-copy-buffer").count(), 0, "Copy must remove the temporary text field");

    await page.evaluate(() => { document.execCommand = () => false; });
    await copy.click();
    const manual = page.getByRole("textbox", { name: "Copy log manually" });
    await manual.waitFor();
    assert.equal(await manual.inputValue(), filtered);
    assert(await manual.evaluate((node) => node === document.activeElement && node.selectionStart === 0 && node.selectionEnd === node.value.length));
    await page.locator("#toast").getByText("Text selected. Copy it manually.", { exact: true }).waitFor();
    await page.locator("#log-filter-query").fill("Synthetic one");
    await manual.waitFor({ state: "hidden" });
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
  console.log("Log clipboard: rotated logs and exact filtered text copied on an insecure HTTP origin. Manual selection passed when copying was denied.");
}

async function runLargeLogViewportChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const total = 1_700_003;
  const middle = Math.floor(total / 2);
  const id = logs[0].id;
  const requests = [];
  const errors = [];
  let fixture = logContentFixture("INFO first row\r\n" + "INFO\n".repeat(middle - 1)
    + "ERROR middle needle 雪\r" + "INFO\n".repeat(total - middle - 2) + "WARN last needle");
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem("adr-modern-language", "en"));
  await page.context().route("**/api/**", (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    const json = (value) => route.fulfill({ json: value });
    if (url.pathname === "/api/auth/status") {
      return json({ enabled: true, configured: true, authenticated: true, role: "owner", capabilities: roleCapabilities("owner") });
    }
    if (url.pathname === "/api/i18n") return json({ items: catalogueTranslations });
    if (url.pathname === "/api/logs") return json(logDirectoryFixture([logs[0]], url.searchParams));
    if (url.pathname === `/api/logs/${id}`) {
      requests.push(Object.fromEntries(url.searchParams));
      return serveLogFixture(route, url.searchParams, fixture);
    }
    return json({});
  });
  try {
    const viewer = page.locator(".log-viewer");
    const rows = viewer.locator(".log-line[data-line]");
    await page.goto(`${base}/#system/logs`);
    await rows.filter({ hasText: "WARN last needle" }).waitFor();
    assert.deepEqual(requests, [{ view: "chunk" }]);
    assert((await viewer.evaluate((node) => node.scrollHeight)) <= 8_000_100, "The scroll surface must stay below Chromium's layout limit");
    assert.equal(await rows.last().getAttribute("data-line"), String(total));
    assert((await rows.count()) < 140);

    await viewer.evaluate((node) => { node.scrollTop = (node.scrollHeight - node.clientHeight) / 2; });
    await page.waitForFunction((middle) => {
      const rows = document.querySelectorAll(".log-line[data-line]");
      return Math.abs(Number(rows[0]?.dataset.line) - middle) < 200;
    }, middle);
    assert((await rows.count()) < 140);
    await viewer.press("Home");
    await viewer.locator('.log-line[data-line="1"]').waitFor();
    assert.match(await rows.first().textContent(), /first row/);
    assert(requests.length <= 5 && requests.every((item) => item.view === "chunk" && item.block === undefined), "Opening and jumping should request only visible rows");

    const scanStart = requests.length;
    await page.locator("#log-filter-query").fill("needle");
    await viewer.locator('.log-line.is-error', { hasText: "middle needle 雪" }).waitFor();
    assert.deepEqual(await rows.evaluateAll((nodes) => nodes.map((row) => Number(row.dataset.line))), [middle + 1, total]);
    assert.deepEqual(requests.slice(scanStart).filter((item) => item.block !== undefined).map(({ block }) => Number(block)),
      Array.from({ length: Math.ceil(fixture.bytes.length / (256 * 1024)) }, (_, index) => index));

    fixture = { ...fixture, version: "1".repeat(32) };
    await page.locator("#log-filter-query").fill("");
    await viewer.evaluate((node) => { node.scrollTop = node.scrollHeight / 4; });
    await page.getByText("The log changed. Reload it to continue.", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Retry", exact: true }).click();
    await rows.filter({ hasText: "WARN last needle" }).waitFor();
    assert.deepEqual(errors, []);
    console.log("Large logs: Chromium opened the tail of 1,700,003 rows, sought through bounded windows, searched every byte block, and recovered a changed revision.");
  } finally {
    await page.close();
  }
}

async function runReportMathChecks(browser, base) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const external = [];
  const releasePapers = deferred();
  let paperRequests = 0;
  let preferenceWrites = 0;
  let role = "owner";
  let failDirectory = false;
  const links = {
    "arxiv-abstract": "https://arxiv.org/abs/2601.00001v2",
    "arxiv-pdf": "https://arxiv.org/pdf/hep-th/9901001v3",
  };
  const cdn = "https://cdn.jsdelivr.net/npm/katex@0.16.9/dist/";
  const archived = `<!doctype html><html><head>
    <link rel="stylesheet" href="${cdn}katex.min.css" crossorigin="anonymous">
    <script defer src="${cdn}katex.min.js" crossorigin="anonymous"></script>
    <script defer src="${cdn}contrib/auto-render.min.js" crossorigin="anonymous"
      onload="renderMathInElement(document.body, {delimiters: [{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}]})"></script>
    </head><body>` + String.raw`
    <div class="card pass"><div class="field">Synthetic report paper</div></div>
    <details open id="translation"><summary>摘要翻译</summary>
      <p>衰变 \(\Lambda_b^0\to J/\psi(\to\mu^+\mu^-)\)。
      \[\begin{matrix}a &amp; b \\ c &amp; d\end{matrix}\]
      \\(\rho_{AB}\\) \\[x^2\\] $\lambda_1$ $$\sqrt{2}$$</p>
    </details><pre id="literal">\(\rho\)</pre>
    <a id="arxiv-abstract" href="http://export.arxiv.org/abs/2601.00001v2" target="_blank" rel="noopener noreferrer">arXiv abstract</a>
    <a id="arxiv-pdf" href="https://www.arxiv.org/pdf/hep-th/9901001v3.pdf#page=2" target="_blank" rel="noopener noreferrer">arXiv PDF</a>
    <button id="archived-inline" onclick="document.body.dataset.inlineScript = '1'">Inline</button>
    <a id="archived-js" href="javascript:document.body.dataset.urlScript = '1'">Script URL</a>
    <script>
      document.body.dataset.archivedScript = "1";
      window.addEventListener("DOMContentLoaded", () => {
        const source = [...document.scripts].map((node) => node.textContent).find((text) => text.includes("function wireReportPaperControls"));
        const token = source?.match(/\)\("([^"]+)"\);$/)?.[1];
        if (!token) return;
        const channel = new MessageChannel();
        window.parent.postMessage({ type: "adr-report-controls-ready", token }, "*", [channel.port2]);
        channel.port1.postMessage({ type: "adr-report-mark", source: "arxiv", paper_id: "2601.00001", preference: "dislike" });
      });
    </script>
    </body></html>`;
  try {
    await page.context().route("**/*", async (route) => {
      const target = new URL(route.request().url());
      if (target.origin === base) return route.continue();
      target.hash = "";
      if (Object.values(links).includes(target.href)) {
        assert.equal(route.request().headers().referer, undefined);
        return route.fulfill({ contentType: "text/html", body: "<p>arXiv paper</p>" });
      }
      external.push(route.request().url());
      return route.abort();
    });
    await page.context().route(`${base}/api/**`, async (route) => {
      const endpoint = new URL(route.request().url()).pathname;
      if (endpoint === "/api/reports/r1/file") return route.fulfill({ contentType: "text/html", body: archived });
      if (endpoint === "/api/reports/r1/detail") return route.fulfill({ json: reports[0] });
      if (endpoint === "/api/reports" && failDirectory) {
        return route.fulfill({ status: 503, json: { detail: "Synthetic archive unavailable" } });
      }
      if (endpoint === "/api/reports/r1/papers") {
        paperRequests += 1;
        await releasePapers.promise;
        return route.fulfill({ json: { items: [
          { source: "arxiv", paper_id: "2601.00001", title: "Synthetic report paper", preference: "none" },
        ] } });
      }
      if (endpoint === "/api/preferences" && route.request().method() === "PUT") {
        preferenceWrites += 1;
        const { paper_id, preference } = route.request().postDataJSON();
        assert.equal(paper_id, "2601.00001");
        return route.fulfill({ json: { preference } });
      }
      const payload = {
        "/api/auth/status": { enabled: true, configured: true, authenticated: true, role, capabilities: roleCapabilities(role) },
        "/api/settings": { config: {}, env: {}, secrets: {}, builtin_sources: [] },
        "/api/version": { current_version: "5.0", checked: true },
        "/api/i18n": { items: catalogueTranslations },
        "/api/reports": { daily: reports.slice(0, 1), trend: [], other: [] },
      }[endpoint];
      return route.fulfill({ status: payload ? 200 : 404, json: payload ?? {} });
    });
    const standaloneUrl = `${base}/reports/r1`;
    await page.context().route(standaloneUrl, (route) => route.fulfill({
      contentType: "text/html",
      headers: { "Content-Security-Policy": "sandbox" },
      body: "<!doctype html><title>Synthetic report</title><h1>Synthetic standalone report</h1><details><summary>Paper abstract</summary><p>Synthetic results</p></details>",
    }));
    const papersRequested = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/reports/r1/papers");
    await page.goto(`${base}/#content/reports`);
    await papersRequested;
    const preview = page.frameLocator(".report-frame");
    const translation = preview.locator("#translation");
    await translation.locator(".katex").first().waitFor({ timeout: 5000 });
    assert.equal(await translation.locator(".katex").count(), 6);
    assert.equal(await preview.locator(".adr-report-mark-btn").count(), 0, "Report content must be visible while paper controls are still loading");
    assert.equal(await translation.locator(".katex-display").count(), 3);
    assert.equal(await translation.locator(".katex-error").count(), 0);
    assert.equal(await preview.locator("#literal").textContent(), String.raw`\(\rho\)`);
    assert.equal(await preview.locator("body").getAttribute("data-archived-script"), null, "Archived scripts must never execute");
    assert.equal(await preview.locator("#archived-inline").getAttribute("onclick"), null);
    assert.equal(await preview.locator("#archived-js").getAttribute("href"), null);
    await preview.locator("#archived-inline").click();
    assert.equal(await preview.locator("body").getAttribute("data-inline-script"), null);
    assert.equal(preferenceWrites, 0, "An archived script must not forge the paper control bridge");
    const loadedFonts = await translation.evaluate(async (element) => {
      const fonts = element.ownerDocument.fonts;
      await fonts.ready;
      return [...fonts].filter((font) => font.status === "loaded" && font.family.includes("KaTeX")).length;
    });
    assert(loadedFonts > 0, "The sandbox must be able to load the WebUI's KaTeX fonts");
    assert.deepEqual(external, [], "Report math must render without contacting the CDN");
    assert.equal(await page.locator(".report-frame").getAttribute("sandbox"), "allow-scripts allow-popups");
    assert.equal(await preview.locator("body").evaluate(() => window.origin), "null");
    await page.evaluate(() => {
      for (const input of [
        "/abs/2601.00001v2",
        "https://arxiv.org.evil.test/abs/2601.00001v2",
        "https://arxiv.org@evil.test/abs/2601.00001v2",
        "https://arxiv.org:444/abs/2601.00001v2",
        "https://arxiv.org/abs/2601.00001v0",
        "https://arxiv.org/abs/2601.00001.pdf",
        "https://arxiv.org/abs/",
        "https://arxiv.org/pdf/not-a-paper",
        "https://arxiv.org/api/query?max_results=1",
        "javascript:void(0)",
      ]) {
        if (reportArxivUrl(input) !== null) throw new Error("Rejected arXiv link accepted: " + input);
      }
    });
    for (const [id, href] of Object.entries(links)) {
      const newPage = page.context().waitForEvent("page");
      await preview.locator("#" + id).click();
      const paper = await newPage;
      try {
        await paper.getByText("arXiv paper", { exact: true }).waitFor();
        assert.equal(paper.url(), href + (id === "arxiv-pdf" ? "#page=2" : ""));
        assert.deepEqual(await paper.evaluate(() => ({
          hasOpener: window.opener !== null,
          origin: window.origin,
          hasStorage: localStorage !== null,
        })), { hasOpener: false, origin: "https://arxiv.org", hasStorage: true });
      } finally {
        await paper.close();
      }
    }
    assert.deepEqual(external, [], "A report tab may request only its verified arXiv destination");
    await translation.locator("summary").click();
    assert.equal(await translation.getAttribute("open"), null);
    releasePapers.resolve();
    const like = preview.locator('.adr-report-mark-btn[data-preference="like"]');
    await like.waitFor();
    assert.equal(await translation.getAttribute("open"), null, "Adding paper controls must preserve the report's reading state");
    const existingFrame = await page.locator(".report-frame").elementHandle();
    failDirectory = true;
    await page.locator("#reports-refresh").click();
    await page.locator("#toast").getByText("Synthetic archive unavailable").waitFor();
    assert.equal(await existingFrame.evaluate((frame) => frame.isConnected), true);
    assert.equal(await translation.getAttribute("open"), null);
    failDirectory = false;
    const preferenceSave = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/preferences");
    await like.click();
    assert.equal((await preferenceSave).status(), 200);
    await page.locator("#toast > .toast.success").waitFor();
    assert.equal(preferenceWrites, 1, "Only the application-owned paper control may save a preference");

    const openReportLink = page.locator("#report-open-window");
    assert.equal(await openReportLink.getAttribute("href"), "/reports/r1");
    const openReport = page.context().waitForEvent("page");
    await openReportLink.click();
    const reportPage = await openReport;
    try {
      await reportPage.getByRole("heading", { name: "Synthetic standalone report" }).waitFor();
      assert.equal(reportPage.url(), standaloneUrl);
      assert.equal(reportPage.frames().length, 1);
      assert.equal(await reportPage.locator("#page-root").count(), 0);
      assert.equal(await reportPage.evaluate(() => window.opener), null);
      await reportPage.getByText("Paper abstract", { exact: true }).click();
      await reportPage.getByText("Synthetic results", { exact: true }).waitFor();
    } finally {
      await reportPage.close();
    }

    const viewer = await page.context().newPage();
    try {
      await viewer.goto(`${base}/#content/reports/r1`);
      const reading = viewer.frameLocator(".report-frame");
      await reading.locator("#translation .katex").first().waitFor();
      assert.equal(viewer.url(), `${base}/#content/reports/r1`);
      assert.equal(await viewer.evaluate(() => window.opener), null);
      assert.equal(await reading.locator("#translation .katex").count(), 6);
      assert.equal(await reading.locator("body").getAttribute("data-archived-script"), null);
      assert.equal(await reading.locator("#archived-inline").getAttribute("onclick"), null);
      const viewerLike = reading.locator('.adr-report-mark-btn[data-preference="like"]');
      await viewerLike.waitFor();
      const saved = viewer.waitForResponse((response) => new URL(response.url()).pathname === "/api/preferences");
      await viewerLike.click();
      assert.equal((await saved).status(), 200);
      assert.equal(preferenceWrites, 2);
      const openPaper = viewer.context().waitForEvent("page");
      await reading.locator("#arxiv-abstract").click();
      const paper = await openPaper;
      try {
        await paper.getByText("arXiv paper", { exact: true }).waitFor();
        assert.equal(paper.url(), links["arxiv-abstract"]);
        assert.equal(await paper.evaluate(() => window.opener), null);
      } finally {
        await paper.close();
      }
      role = "guest";
      await viewer.reload();
      await reading.locator("#translation .katex").first().waitFor();
      assert.equal(await reading.locator(".adr-report-mark-btn").count(), 0);
    } finally {
      await viewer.close();
    }

    role = "guest";
    await page.reload();
    await translation.locator(".katex").first().waitFor({ timeout: 8000 });
    assert.equal(paperRequests, 2, "Guests never need the paper controls request");
    assert.equal(await preview.locator(".adr-report-mark-btn").count(), 0);
    console.log("Archived reports preserve the in-app preview and open as standalone HTML in a new tab.");
  } finally {
    releasePapers.resolve();
    await context.close();
  }
}

async function runReportPaperControlChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const failures = [];
  const writes = [];
  const paperRequests = [];
  const releaseV2Papers = deferred();
  let role = "owner";
  let zoteroKey = true;
  let zoteroDestination = "FIXTURE1";
  let failPapers = false;
  let preferencesOffline = false;
  const paper = (index, title, cardIndex, options = {}) => {
    const id = `2601.9900${index}`;
    return {
      source: "arxiv", paper_id: `${id}v2`, title, canonical_id: id, version: 2,
      authors: ["Test Author"], categories: ["quant-ph"], preference: "none",
      url: `https://arxiv.org/abs/${id}v2`, card_index: cardIndex, ...options,
    };
  };
  const short = paper(1, "3.14 GHz synthetic calibration", 1, { preference: "dislike" });
  const long = paper(2, "Synthetic calibration with drift", 0);
  const math = paper(3, String.raw`Synthetic matrix \(x^2\) response`, 2, { url: "" });
  // The two equal titles occupy swapped positions in the metadata. The URL
  // must take precedence over the index when the index points to a different link.
  const firstTwin = paper(4, "Synthetic baseline", 4);
  const secondTwin = paper(5, "Synthetic baseline", 3);
  const publisher = {
    card_token: "card-" + "a".repeat(64), card_index: 7, source: "prl",
    title: "An experimental result below the threshold", url: "https://publisher.example.test/papers/123",
  };
  const entries = [short, long, math, secondTwin, firstTwin, publisher];
  const cards = {
    calibration: long, short, math, "baseline-a": firstTwin, "baseline-b": secondTwin,
    repeated: long, unmatched: { title: "Unmatched fixture" }, publisher,
  };
  const trend = { ...reports[0], id: "t1", name: "Synthetic_trend.html", type: "trend" };
  const archive = (reportId) => {
    const v2 = reportId === "r2";
    const rows = reportId === "t1" ? [["calibration", long]] : Object.entries(cards);
    const style = v2 ? "<head><style>body { background: var(--r-bg, #f5f8f3); }</style></head>" : "";
    const attributes = v2 ? ` data-report-template='v2' data-theme='dark' data-glass='off'` : "";
    return `<!doctype html><html${attributes}>${style}<body data-fixture-report="${reportId}">
      ${reportId === "t1" ? '<div class="trend-card"><h3>Trend analysis</h3></div>' : ""}
      ${rows.map(([name, entry], index) => {
        const text = `${index + 1}. ${entry.title}`;
        const title = `<div class="card-title">${entry.url ? `<a href="${entry.url}">${text}</a>` : text}</div>`;
        const details = '<p>The related entry is Synthetic calibration.</p>';
        const head = v2 && name !== "short" ? `<div class="card-head">${title}</div>` : title;
        const body = !v2 && name !== "short" ? `<div class="field">${details}</div>` : details;
        const revision = v2 && name === "calibration"
          ? '<div class="nr-meta-row"><span class="nr-revision-pill" data-revision-full="Previously v1" title="Previously v1"><strong>v1</strong><span>2026-01-01</span></span></div>' : "";
        return `<div id="${name}" class="card ${name === "short" || name === "publisher" ? "fail" : "pass"}">${head}${revision}${body}</div>`;
      }).join("")}
    </body></html>`;
  };
  const preview = page.frameLocator(".report-frame");
  const card = (name) => preview.locator(`#${name}`);
  const mark = (name, preference) => card(name).locator(`[data-preference="${preference}"]`);
  const star = (name) => card(name).locator(".adr-report-star-btn");
  const waitForReport = (id) => preview.locator(`body[data-fixture-report="${id}"] .card`).first().waitFor();
  const waitForResponse = (endpoint, method) => page.waitForResponse((response) =>
    new URL(response.url()).pathname === endpoint && response.request().method() === method);
  const assertMark = async (name, preference) => {
    const bar = card(name).locator(`.adr-report-mark-bar[data-current="${preference}"]`);
    await bar.waitFor();
    await bar.locator('.adr-report-mark-btn:not([aria-disabled="true"])').first().waitFor();
    for (const value of ["like", "dislike"]) {
      assert.equal(await mark(name, value).getAttribute("aria-pressed"), String(value === preference));
    }
  };
  const markPaper = async (name, button, preference) => {
    const { url, card_index, ...entry } = cards[name];
    const before = writes.length;
    const response = waitForResponse("/api/preferences", "PUT");
    await (button === "star" ? star(name) : mark(name, button)).click();
    assert.equal((await response).status(), 200);
    await assertMark(name, preference);
    assert.deepEqual(writes.slice(before), [{ body: { ...entry, preference }, endpoint: "/api/preferences" }]);
  };
  const savePaper = async (name, reportId) => {
    const { source, paper_id, card_token } = cards[name];
    const identity = card_token ? { card_token } : { source, paper_id };
    const before = writes.length;
    const inactive = await paint(star(name));
    assert.equal(inactive.fill, "none");
    const response = waitForResponse("/api/zotero/save-report-paper", "POST");
    await star(name).click();
    assert.equal((await response).status(), 200);
    await card(name).getByRole("button", { name: "Saved to Zotero" }).waitFor();
    assert.equal(await star(name).isDisabled(), true);
    const saved = await paint(star(name));
    assert.equal(saved.fill, "rgb(246, 195, 64)", "Saved stars fill with yellow");
    assert.notEqual(saved.background, inactive.background, "Saved buttons are highlighted");
    assert.deepEqual(writes.slice(before), [{ body: { report_token: reportId, ...identity }, endpoint: "/api/zotero/save-report-paper" }]);
  };
  const paint = (button) => button.evaluate((node) => ({
    fill: getComputedStyle(node.querySelector("svg path")).fill,
    background: getComputedStyle(node).backgroundColor,
  }));
  const assertUnavailable = async (button, label, reason) => {
    const described = button.and(preview.getByRole("button", { name: `${label} · ${reason}`, exact: true }));
    await described.waitFor();
    assert.equal(await described.getAttribute("title"), `${label} · ${reason}`);
    assert.equal(await described.isDisabled(), true);
    await described.evaluate((node) => node.click());
  };
  try {
    page.on("pageerror", (error) => failures.push(error.message));
    await page.addInitScript(() => {
      if (window === window.top) {
        localStorage.setItem("adr-modern-language", "en");
        localStorage.setItem("adr-modern-theme", "yellow");
      }
    });
    await page.context().route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== base) {
        failures.push(`Unexpected external report request: ${url.origin}`);
        return route.abort();
      }
      const endpoint = url.pathname;
      if (!endpoint.startsWith("/api/")) return route.continue();
      const report = /^\/api\/reports\/(r1|r2|t1)\/(file|papers|detail)$/.exec(endpoint);
      if (report) {
        const [, id, action] = report;
        if (action === "file") return route.fulfill({ contentType: "text/html", body: archive(id) });
        if (action === "detail") return route.fulfill({ json: [...reports, trend].find((row) => row.id === id) });
        paperRequests.push(id);
        if (failPapers) return route.fulfill({ status: 503, json: { detail: "Fixture metadata unavailable" } });
        if (id === "r2") await releaseV2Papers.promise;
        const items = id === "t1" ? [long] : entries;
        return route.fulfill({ json: {
          items: preferencesOffline ? items.map((entry) => entry.paper_id ? { ...entry, preference: null } : entry) : items,
        } });
      }
      if ((endpoint === "/api/preferences" && request.method() === "PUT")
          || (endpoint === "/api/zotero/save-report-paper" && request.method() === "POST")) {
        const body = request.postDataJSON();
        writes.push({ endpoint, body });
        return route.fulfill({ json: body.preference ? { preference: body.preference } : { pdf_attached: true } });
      }
      const payload = {
        "/api/auth/status": { enabled: true, configured: true, authenticated: true, role, capabilities: roleCapabilities(role) },
        "/api/settings": { config: { zotero_save_collection_key: zoteroDestination }, env: {}, secrets: { ZOTERO_API_KEY: zoteroKey }, builtin_sources: [] },
        "/api/i18n": { items: catalogueTranslations },
        "/api/version": { current_version: "5.0", checked: true },
        "/api/reports": { daily: reports, trend: [trend], other: [] },
      }[endpoint];
      if (!payload) failures.push(`Unexpected report API: ${request.method()} ${endpoint}`);
      return route.fulfill({ status: payload ? 200 : 404, json: payload ?? {} });
    });
    await page.goto(`${base}/#content/reports`);
    for (const reportId of ["r1", "r2"]) {
      const v2 = reportId === "r2";
      if (v2) {
        await page.locator('[data-scroll-select="daily:arxiv"] summary').click();
        await page.locator('[data-report-id="r2"]').click();
      }
      await waitForReport(reportId);
      if (v2) {
        await card("math").locator(".card-title .katex").waitFor();
        const body = preview.locator("body");
        const background = () => body.evaluate((node) => getComputedStyle(node).backgroundColor);
        assert.equal(await preview.locator("html").getAttribute("data-theme"), "yellow");
        assert.equal(await background(), "rgb(250, 244, 226)");
        await page.locator("#theme-button").click();
        await preview.locator('html[data-theme="yellow-dark"]').waitFor({ state: "attached" });
        assert.equal(await background(), "rgb(25, 23, 17)");
        await page.locator("#theme-button").click();
        await preview.locator('html[data-theme="yellow"]').waitFor({ state: "attached" });
        assert.equal(await preview.locator(".adr-report-mark-bar").count(), 0);
        releaseV2Papers.resolve();
        const revision = preview.locator(".nr-revision-pill");
        assert.equal(await revision.isVisible(), true);
        assert.equal(await revision.locator("strong").innerText(), "v1");
        assert.equal(await revision.locator("span").innerText(), "2026-01-01");
        assert.equal(await revision.getAttribute("title"), null);
      } else {
        assert.equal(await preview.locator("html").getAttribute("data-theme"), null);
      }
      await card("unmatched").locator(".adr-report-mark-bar").waitFor();
      const actionAppearance = () => mark("calibration", "like").evaluate((button) => {
        const { backgroundColor, backgroundImage, boxShadow } = getComputedStyle(button);
        return { backgroundColor, backgroundImage, boxShadow };
      });
      const glass = await actionAppearance();
      assert.equal(glass.backgroundImage, "none");
      await page.locator("#glass-button").click();
      await preview.locator('html[data-glass="off"]').waitFor({ state: "attached" });
      const plain = await actionAppearance();
      assert.equal(plain.backgroundImage, "none");
      assert.notEqual(plain.backgroundColor, glass.backgroundColor);
      assert.notEqual(plain.boxShadow, glass.boxShadow);
      await page.locator("#glass-button").click();
      await preview.locator('html[data-glass="on"]').waitFor({ state: "attached" });
      for (const [name, entry] of Object.entries(cards)) {
        const actions = card(name).locator(".adr-report-mark-bar");
        assert.equal(await actions.count(), 1);
        assert.equal(await actions.evaluate((node) => node.parentElement.className),
          name === "short" ? "card fail" : v2 ? "card-head" : "field");
        assert.equal(await actions.getAttribute("data-paper-id"), entry.paper_id || null);
        assert.equal(await actions.getByRole("button").count(), 3);
        if (entry.paper_id) {
          assert.equal(await actions.getByRole("button", { name: "Like", exact: true }).isEnabled(), true);
          assert.equal(await actions.getByRole("button", { name: "Not interested", exact: true }).isEnabled(), true);
          assert.equal(await actions.getByRole("button", { name: "Save to Zotero", exact: true }).isEnabled(), true);
        }
      }
      const unmatched = "This card could not be matched to a paper.";
      await assertUnavailable(mark("unmatched", "like"), "Like", unmatched);
      await assertUnavailable(mark("unmatched", "dislike"), "Not interested", unmatched);
      await assertUnavailable(star("unmatched"), "Save to Zotero", unmatched);
      const missingId = "A paper identifier is required to record preferences.";
      await assertUnavailable(mark("publisher", "like"), "Like", missingId);
      await assertUnavailable(mark("publisher", "dislike"), "Not interested", missingId);
      await savePaper("publisher", reportId);
      await assertMark("short", "dislike");

      const defaultLike = v2 ? await paint(mark("calibration", "like")) : null;
      const defaultDislike = v2 ? await paint(mark("calibration", "dislike")) : null;
      for (const name of ["calibration", "short", "math", "baseline-a", "baseline-b"]) {
        await markPaper(name, "like", "like");
        if (name === "calibration") {
          await assertMark("repeated", "like");
          if (v2) {
            await page.mouse.move(0, 0);
            const active = await paint(mark(name, "like"));
            assert.match(active.fill, /^rgb\(/, "The selected Like icon must have a solid fill");
            assert.notEqual(active.background, defaultLike.background);
          }
        }
        const target = name === "calibration" ? "repeated" : name;
        await markPaper(target, "dislike", "dislike");
        if (name === "calibration") {
          await assertMark(name, "dislike");
          if (v2) {
            await page.mouse.move(0, 0);
            const active = await paint(mark(name, "dislike"));
            assert.match(active.fill, /^rgb\(/, "The selected Not interested icon must have a solid fill");
            const [red, green, blue] = (active.fill.match(/\d+/g) || []).map(Number);
            assert(red > green && red > blue, `The selected Not interested icon must have a solid red fill, got ${active.fill}`);
            assert.notEqual(active.background, defaultDislike.background);
            assert.equal((await paint(mark(name, "like"))).fill, "none");
          }
          await markPaper(target, "dislike", "none");
          await assertMark(name, "none");
        }
        await savePaper(target, reportId);
        if (name === "calibration") {
          await card(name).getByRole("button", { name: "Saved to Zotero" }).waitFor();
          assert.equal(await star(name).isDisabled(), true);
        }
      }
    }

    const trendPicker = page.locator('[data-scroll-select="trend:arxiv"]');
    await trendPicker.locator("summary").click();
    await trendPicker.locator('[data-report-id="t1"]').click();
    await waitForReport("t1");
    await page.locator("#reports-preview").click();
    assert.equal(await preview.locator(".trend-card .adr-report-mark-bar").count(), 0);
    await markPaper("calibration", "like", "like");
    await savePaper("calibration", "t1");

    for (const [reportId, key, destination] of [
      ["r1", false, "FIXTURE1"],
      ["r2", true, ""],
    ]) {
      zoteroKey = key;
      zoteroDestination = destination;
      await page.goto(`${base}/#content/reports/${reportId}`);
      await page.reload();
      await waitForReport(reportId);
      const favorite = star("short").and(card("short").getByRole("button", { name: "Favorite paper", exact: true }));
      await favorite.waitFor();
      assert.equal(await favorite.isEnabled(), true, "A below-threshold paper can be favorited without Zotero");
      assert.equal(await favorite.getAttribute("aria-pressed"), "false");
      const inactive = await paint(favorite);
      await markPaper("short", "star", "like");
      assert.equal(await favorite.getAttribute("aria-pressed"), "true");
      const active = await paint(favorite);
      assert.equal(active.fill, "rgb(246, 195, 64)");
      assert.notEqual(active.background, inactive.background);
      await markPaper("short", "star", "none");
      assert.equal(await favorite.getAttribute("aria-pressed"), "false");
      await markPaper("short", "like", "like");
      assert.equal(await favorite.getAttribute("aria-pressed"), "true");
    }

    const writesBeforeUnavailable = writes.length;
    preferencesOffline = true;
    zoteroDestination = "FIXTURE1";
    await page.goto(`${base}/#content/reports`);
    await page.reload();
    await waitForReport("r1");
    const unavailablePreferences = "Paper preferences are temporarily unavailable. Refresh the report to retry.";
    await assertUnavailable(mark("calibration", "like"), "Like", unavailablePreferences);
    await assertUnavailable(mark("calibration", "dislike"), "Not interested", unavailablePreferences);
    assert.equal(await star("calibration").isEnabled(), true);
    preferencesOffline = false;
    await page.locator("#reports-refresh").click();
    await waitForReport("r1");
    await card("calibration").getByRole("button", { name: "Like", exact: true }).waitFor();

    failPapers = true;
    await page.locator("#reports-refresh").click();
    await waitForReport("r1");
    const failed = "Paper actions could not load. Refresh the report to retry.";
    await assertUnavailable(mark("calibration", "like"), "Like", failed);
    await assertUnavailable(mark("calibration", "dislike"), "Not interested", failed);
    await assertUnavailable(star("calibration"), "Save to Zotero", failed);
    failPapers = false;
    await page.locator("#reports-refresh").click();
    await waitForReport("r1");
    await card("calibration").getByRole("button", { name: "Like", exact: true }).waitFor();

    role = "guest";
    zoteroDestination = "FIXTURE1";
    const requestsBeforeGuest = paperRequests.length;
    await page.reload();
    await waitForReport("r1");
    await card("math").locator(".katex").waitFor();
    assert.equal(await preview.locator(".adr-report-mark-bar").count(), 0);
    assert.equal(paperRequests.length, requestsBeforeGuest);
    assert.equal(writes.length, writesBeforeUnavailable);
    assert.deepEqual(failures, []);
    console.log("Report paper controls passed (v1 and v2 layouts, paper identity, active icons, Zotero, archive revision, Trend, and guest access).");
  } finally {
    releaseV2Papers.resolve();
    await page.close();
  }
}

async function runDiagnosticsTableChecks(browser, base) {
  const destination = process.env.ADR_DIAGNOSTICS_SCREENSHOT_DIR;
  if (destination) {
    assert(path.resolve(destination).startsWith("/tmp/"), "Screenshots must stay in a disposable test directory");
    fs.mkdirSync(destination, { recursive: true });
  }
  for (const language of ["zh", "en"]) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 920 }, timezoneId: "Asia/Shanghai", reducedMotion: "reduce" });
    const errors = [];
    const healthRelease = deferred();
    const diagnosticRequests = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const issue = language === "en"
      ? "arXiv returned an incomplete metadata page during the date-range scan. The worker saved the request and scan window. After the cooldown, the worker can continue the same run and verify the remaining pages."
      : "arXiv 在日期区间扫描中返回了不完整的分页数据。工作进程已保存待重试请求和扫描窗口。冷却结束后，可以继续原任务并重新核对各页的论文数量和版本。";
    const runs = [
      { run_kind: "daily", status: "running", started_at: "2026-01-22T08:06:10", total_papers: 32 },
      { run_kind: "backfill", status: "failed", started_at: "2026-01-21T08:05:00", completed_at: "2026-01-21T08:05:23", total_papers: 0, error_summary: issue },
      { run_kind: "daily", status: "completed", started_at: "2026-01-21T08:00:00", completed_at: "2026-01-21T08:04:00", total_papers: 48 },
      { run_kind: "daily", status: "completed", started_at: "2026-01-20T08:00:00", completed_at: "2026-01-20T08:06:00", total_papers: 105 },
      { run_kind: "backfill", status: "completed", started_at: "2026-01-19T08:06:00", completed_at: "2026-01-19T08:08:00", total_papers: 16 },
      { run_kind: "daily", status: "failed", started_at: "2026-01-18T08:00:00", completed_at: "2026-01-18T08:00:15", total_papers: 0, error_summary: "A".repeat(240) },
    ];
    const modelHealth = [
      { model: "research-model", roles: ["cheap"], auth_mode: "api_key", provider_name: "Example API", connection_status: "current", connection_fingerprint: "b1d4ab1b4ab1".padEnd(64, "0"), last_event_at: "2026-01-22T08:06:10", last_status: "succeeded", succeeded_in_window: 23, events_in_window: 23, success_rate: 1 },
      { model: "research-model", roles: ["cheap"], auth_mode: "api_key", provider_name: "Example API", connection_status: "historical", connection_fingerprint: "5fa2c5fa2c5f".padEnd(64, "0"), last_event_at: "2026-01-21T08:05:00", last_status: "failed", succeeded_in_window: 2, events_in_window: 3, success_rate: 2 / 3, last_error_at: "2026-01-21T08:05:00", last_error: "HTTP 503" },
      { model: "research-model", roles: ["smart"], auth_mode: "subscription", provider_id: "openai_siwc", connection_status: "current", connection_fingerprint: "a2ef9a2ef9a2".padEnd(64, "0"), last_event_at: "2026-01-20T08:06:00", last_status: "succeeded", succeeded_in_window: 5, events_in_window: 5, success_rate: 1 },
      { model: "research-model", roles: ["smart"], connection_status: "unattributed", last_event_at: "2026-01-19T08:06:00", last_status: "succeeded", succeeded_in_window: 4, events_in_window: 4, success_rate: 1 },
    ];
    await page.addInitScript((language) => localStorage.setItem("adr-modern-language", language), language);
    await page.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.origin !== base) return route.abort();
      if (!url.pathname.startsWith("/api/")) return route.continue();
      if (url.pathname === "/api/diagnostics") {
        const sections = url.searchParams.getAll("section");
        const days = url.searchParams.get("days");
        const limit = Number(url.searchParams.get("run_limit"));
        const offset = Number(url.searchParams.get("run_offset"));
        const pagination = sections.includes("runs") ? { limit, offset } : {};
        diagnosticRequests.push({ days, sections, ...pagination });
        if (sections.includes("llm") && sections.includes("sources")) await healthRelease.promise;
        const data = { runs: runs.slice(offset, offset + limit), llm: modelHealth, sources: [] };
        const json = Object.fromEntries(sections.map((key) => [key, data[key]]));
        if (sections.includes("runs")) json.runs_pagination = { total: runs.length, ...pagination };
        return route.fulfill({ json });
      }
      const payload = {
        "/api/auth/status": { enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") },
        "/api/settings": { config: {}, env: {}, secrets: {}, builtin_sources: [], current_version: "5.0" },
        "/api/version": { current_version: "5.0", checked: false },
        "/api/i18n": { items: catalogueTranslations },
      }[url.pathname];
      return route.fulfill({ status: payload ? 200 : 404, json: payload ?? {} });
    });
    const panel = page.locator("#diagnostics-runs-panel");
    const wrapper = panel.locator(".table-wrap");
    const llmPanel = page.locator("#diagnostics-llm-panel");
    const sourcesPanel = page.locator("#diagnostics-sources-panel");
    const cellLines = (cells) => cells.evaluateAll((nodes) => nodes.map((cell) => {
      const range = document.createRange();
      range.selectNodeContents(cell);
      return new Set(Array.from(range.getClientRects()).filter((rect) => rect.width > 0).map((rect) => Math.round(rect.top))).size;
    }));
    try {
      await page.goto(`${base}/#system/diagnostics`);
      await wrapper.locator("tbody tr").nth(4).waitFor({ timeout: 8000 });
      const rangeLabel = language === "en" ? "View range" : "查看范围";
      const runsRange = panel.getByRole("group", { name: rangeLabel, exact: true });
      const expectedRanges = language === "en" ? ["3 days", "7 days", "14 days", "30 days", "All"] : ["近 3 天", "近 7 天", "近 14 天", "近 30 天", "全部"];
      assert.deepEqual(await runsRange.getByRole("button").allTextContents(), expectedRanges);
      assert.equal(await runsRange.getByRole("button", { name: expectedRanges[1], pressed: true }).count(), 1);
      assert.equal(await panel.locator(".range-control-label, .hint-text").count(), 0);
      assert.equal(await llmPanel.locator("table").count(), 0, "Task runs must render before the delayed health response");
      assert.equal(await sourcesPanel.locator("table").count(), 0);
      healthRelease.resolve();
      await llmPanel.locator("table").waitFor();
      await sourcesPanel.locator("table").waitFor();
      for (const target of [llmPanel, sourcesPanel]) {
        assert.equal(await target.locator(".range-control-label:visible").innerText(), rangeLabel);
      }
      assert.equal(await sourcesPanel.locator(".page-size-control").count(), 0);
      const llmWrapper = llmPanel.locator(".table-wrap");
      const providerTitle = language === "en" ? "Provider" : "供应商";
      assert.equal(await llmWrapper.locator("th").nth(1).innerText(), providerTitle);
      const providerCells = llmWrapper.locator("tbody tr td:nth-child(2)");
      const currentConnection = language === "en" ? "Current connection" : "当前连接";
      const historicalConnection = language === "en" ? "Historical connection" : "历史连接";
      assert.deepEqual(await providerCells.allInnerTexts(), [
        `Example API\n${currentConnection} · b1d4ab1b4ab1`,
        `Example API\n${historicalConnection} · 5fa2c5fa2c5f`,
        `${language === "en" ? "ChatGPT subscription" : "ChatGPT 订阅"}\n${currentConnection} · a2ef9a2ef9a2`,
        language === "en" ? "Historical (provider unknown)" : "历史记录（供应商未知）",
      ]);
      assert.deepEqual(diagnosticRequests.map(({ days, sections }) => [days, sections.join(",")].join(":")).sort(), [
        "7:llm,sources", "7:runs",
      ]);
      assert.deepEqual(diagnosticRequests.find(({ sections }) => sections.includes("runs")), {
        days: "7", sections: ["runs"], limit: 5, offset: 0,
      });
      await page.evaluate(() => document.fonts.ready);
      const expectedIssueHeading = language === "en" ? "Issue summary" : "问题摘要";
      assert.equal(await wrapper.locator("th").last().innerText(), expectedIssueHeading);
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 920 });
        await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
        const label = `Diagnostics ${language}/${width}px`;
        await assertNativeTable(wrapper, { columns: 6, label, scroll: width === 390 });
        await assertNativeTable(llmWrapper, { columns: 8, label: `LLM health ${language}/${width}px`, scroll: width === 390 });
        await assertPageSizeControl(wrapper, language, 5);
        const shortColumns = await cellLines(wrapper.locator("th, tbody td:not(:last-child)"));
        assert(shortColumns.every((lines) => lines === 1), `${label} headers and task data must use one line: ${shortColumns}`);
        const issueLines = await cellLines(wrapper.locator("tbody tr:nth-child(2) td:last-child"));
        assert(issueLines[0] > 1, `${label} issue must wrap`);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `${label} must scroll only inside the table`);
        if (destination && width === 1440) {
          const file = language === "en" ? "webui_run_diagnostics_en.png" : "webui_run_diagnostics.png";
          await llmPanel.screenshot({ path: path.join(destination, file), animations: "disabled" });
        }
      }
      await wrapper.locator('[data-diagnostics-offset="5"]').click();
      await page.waitForFunction(() =>
        document.querySelector("#diagnostics-runs-panel tbody td:last-child")?.innerText === "A".repeat(240),
        null, { timeout: 8000 });
      assert.deepEqual(diagnosticRequests.at(-1), { days: "7", sections: ["runs"], limit: 5, offset: 5 });
      const longIssue = wrapper.locator("tbody td:last-child");
      assert.equal(await longIssue.innerText(), "A".repeat(240));
      assert((await cellLines(longIssue))[0] > 1, "Diagnostics must wrap a long unbroken issue");
      assert(await longIssue.evaluate((cell) => cell.scrollWidth <= cell.clientWidth + 1), "Long issue text must fit its column");
      await wrapper.locator('[data-diagnostics-offset="0"]').click();
      await wrapper.locator("tbody tr").nth(4).waitFor();
      assert.deepEqual(diagnosticRequests.at(-1), { days: "7", sections: ["runs"], limit: 5, offset: 0 });
      await wrapper.locator('[data-page-size="10"]').click();
      await wrapper.locator("tbody tr").nth(5).waitFor();
      await assertPageSizeControl(wrapper, language, 10);
      assert.deepEqual(diagnosticRequests.at(-1), { days: "7", sections: ["runs"], limit: 10, offset: 0 });
      for (const [key, target] of [["runs", panel], ["llm", llmPanel], ["sources", sourcesPanel]]) {
        const rangeButton = target.locator('[data-diagnostics-range-value="14"]');
        await rangeButton.click();
        await target.locator('[data-diagnostics-range-value="14"][aria-pressed="true"]').waitFor();
        assert.deepEqual(diagnosticRequests.at(-1), {
          days: "14", sections: [key], ...(key === "runs" ? { limit: 10, offset: 0 } : {}),
        });
      }
      assert.equal(diagnosticRequests.length, 8, "Each pagination or range change must fetch only its own section");
      assert.deepEqual(errors, []);
    } finally {
      healthRelease.resolve();
      await page.close();
    }
  }
  console.log("Run Diagnostics displays provider connections and wraps issue summaries at desktop and mobile widths in Chinese and English.");
}

async function runListPaginationChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const pageErrors = [];
  const listRequests = [];
  const failNext = new Set();
  const firstLogSnapshot = "a".repeat(32);
  const secondLogSnapshot = "b".repeat(32);
  let logSnapshot = firstLogSnapshot;
  const staleLogFilter = { arrived: deferred(), reply: deferred(), finished: deferred() };
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const favorites = Array.from({ length: 43 }, (_, index) => ({
    source: "arxiv", paper_id: `2501.${String(index).padStart(5, "0")}`, title: `Favorite ${String(index).padStart(3, "0")}`,
    updated_at: `2026-01-01T00:${String(index % 60).padStart(2, "0")}:00`, preference: "like", url: "",
  }));
  const dailyLogs = Array.from({ length: 510 }, (_, index) => ({
    id: `log-${index}`, name: index === 509 ? "daily_retry_20261208.log" : `daily_${String(index).padStart(3, "0")}.log`,
    category: "run",
    modified_at: "2026-01-01T00:00:00", size_bytes: 100,
  }));
  const similarLogs = [
    { ...dailyLogs[0], id: "system", category: "system", name: "system.log.2" },
    { ...dailyLogs[0], id: "notifications", category: "other", name: "notifications_20261208.log" },
    { ...dailyLogs[0], id: "webdav", category: "other", name: "archive/webdav_20261208.log.2" },
    { ...dailyLogs[0], id: "custom", category: "other", name: "archive/custom_20261208.log" },
  ];
  const newLog = { ...dailyLogs[0], id: "manual", name: "manual_20261208_180001.log" };
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const json = (payload, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });
    if (endpoint === "/api/auth/status") return json({ enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
    if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
    if (endpoint === "/api/settings") return json({ config: {}, env: {}, secrets: {}, builtin_sources: [] });
    if (endpoint === "/api/version") return json({ current_version: "5.0", checked: false });
    if (endpoint === "/api/favorites") {
      const { offset, limit } = Object.fromEntries(url.searchParams);
      listRequests.push(["favorites", offset, limit]);
      if (failNext.delete("favorites")) return json({ detail: "Synthetic favorites failure" }, 500);
      const liked = favorites.slice(Number(offset), Number(offset) + Number(limit));
      return json({ available: true, counts: { like: favorites.length, dislike: 0 }, liked, liked_total: favorites.length, liked_offset: Number(offset), liked_limit: Number(limit), authors: [], keywords: [] });
    }
    if (endpoint === "/api/logs") {
      assert.equal(url.searchParams.get("limit"), "40");
      listRequests.push(["logs", Object.fromEntries(url.searchParams)]);
      if (failNext.delete("logs")) return json({ detail: "Synthetic logs failure" }, 500);
      const params = new URLSearchParams(url.searchParams);
      const logs = [...dailyLogs, ...similarLogs];
      if (logSnapshot === secondLogSnapshot) logs.push(newLog);
      if (params.get("grouped") === "1") {
        const directory = logDirectoryFixture(logs, params);
        for (const group of Object.values(directory.groups)) group.snapshot = logSnapshot;
        return json(directory);
      }
      const reset = params.get("snapshot") !== logSnapshot;
      if (reset) params.set("offset", "0");
      const logPage = { ...logDirectoryFixture(logs, params), snapshot: logSnapshot, snapshot_reset: reset };
      if (params.get("kind") === "daily") {
        staleLogFilter.arrived.resolve();
        await staleLogFilter.reply.promise;
        await json(logPage).catch(() => {});
        staleLogFilter.finished.resolve();
        return;
      }
      return json(logPage);
    }
    if (endpoint.startsWith("/api/logs/")) {
      return serveLogFixture(route, url.searchParams, logContentFixture(`INFO Archive entry ${endpoint.split("/").at(-1)}`));
    }
    return json({});
  });
  const favoriteRegion = page.locator("#favorite-papers-region");
  const previousFavoritePage = favoriteRegion.locator("#favorite-page-prev");
  const nextFavoritePage = favoriteRegion.locator("#favorite-page-next");
  const assertFavoritePage = async (offset, limit, language = "zh") => {
    const end = Math.min(offset + limit, favorites.length);
    await favoriteRegion.getByRole("link", { name: favorites[offset].title, exact: true }).waitFor();
    assert.equal(await favoriteRegion.locator("tbody tr").count(), end - offset);
    assert.match(await favoriteRegion.locator(".pager-summary").textContent(), new RegExp(`${offset + 1}–${end}[^·]*·.*${favorites.length}`));
    assert.deepEqual(listRequests.at(-1), ["favorites", String(offset), String(limit)]);
    await assertPageSizeControl(favoriteRegion, language, limit);
    assert.equal(await previousFavoritePage.isDisabled(), offset === 0);
    assert.equal(await nextFavoritePage.isDisabled(), end === favorites.length);
  };

  await page.goto(base);
  await page.locator('[data-group="content"]').click();
  await page.locator('[data-page="favorites"]').click();
  await assertFavoritePage(0, 5);
  await nextFavoritePage.press("Enter");
  await assertFavoritePage(5, 5);
  assert.equal(await favoriteRegion.count(), 1, "Paging must replace the region instead of nesting a duplicate id");
  assert.equal(await nextFavoritePage.count(), 1);
  await favoriteRegion.locator('.page-size-control [data-page-size="10"]').click();
  await assertFavoritePage(0, 10);
  await nextFavoritePage.click();
  await assertFavoritePage(10, 10);
  await favoriteRegion.locator('.page-size-control [data-page-size="20"]').click();
  await assertFavoritePage(0, 20);
  await nextFavoritePage.click();
  await assertFavoritePage(20, 20);
  await nextFavoritePage.click();
  await assertFavoritePage(40, 20);
  assert.equal(await page.locator("#favorite-collect-qualified").count(), 1, "Paging must retain the settings card");

  failNext.add("favorites");
  await previousFavoritePage.click();
  await page.locator("#favorite-page-retry").waitFor();
  assert.match(await favoriteRegion.innerText(), /Synthetic favorites failure/);
  assert.deepEqual(listRequests.at(-1), ["favorites", "20", "20"]);
  await page.locator("#favorite-page-retry").click();
  await assertFavoritePage(20, 20);
  assert.deepEqual(listRequests.slice(-2), [["favorites", "20", "20"], ["favorites", "20", "20"]], "Retry must reload the failed page with the same page size");

  await page.locator("#language-button").click();
  await page.locator('html[lang="en"]').waitFor();
  await page.setViewportSize({ width: 390, height: 844 });
  await assertFavoritePage(20, 20, "en");
  await assertNativeTable(favoriteRegion.locator(".table-wrap"), { columns: 4, label: "Favorites", scroll: true });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true, "The favorites pager must not overflow a 390px viewport");
  await previousFavoritePage.click();
  await assertFavoritePage(0, 20, "en");
  await favoriteRegion.locator('.page-size-control [data-page-size="5"]').click();
  await assertFavoritePage(0, 5, "en");
  await page.setViewportSize({ width: 1280, height: 900 });

  await page.locator('[data-group="system"]').click();
  await page.locator('[data-page="logs"]').click();
  await page.locator(".log-viewer").waitFor();
  assert.equal(await page.locator("#logs-workspace .pager").count(), 0);
  assert.equal(await page.locator(".log-selector-grid").getByRole("searchbox").count(), 0);
  assert.equal(await page.locator(".log-selector-grid [data-log-page-status]:visible").count(), 0);
  const runLogs = page.locator('[data-scroll-select="log-run-select"]');
  const runGroup = page.locator('[data-log-category="run"]');
  const otherGroup = page.locator('[data-log-category="other"]');
  const systemGroup = page.locator('[data-log-category="system"]');
  const runToggle = runGroup.locator("[data-log-category-toggle]");
  const otherToggle = otherGroup.locator("[data-log-category-toggle]");
  const runFilterPanel = runGroup.locator("[data-log-kind-filters]");
  const otherFilterPanel = otherGroup.locator("[data-log-kind-filters]");
  const assertEqualLogCards = async () => {
    const sizes = await page.locator(".log-select-field").evaluateAll((cards) => cards.map((card) => {
      const { width, height } = card.getBoundingClientRect();
      return [width, height];
    }));
    assert.equal(sizes.length, 3);
    assert(sizes.every(([width, height]) => Math.abs(width - sizes[0][0]) < 1 && Math.abs(height - sizes[0][1]) < 1));
  };
  assert.equal(await systemGroup.locator(".segmented-control").count(), 0);
  assert.equal(await systemGroup.locator("[data-log-category-toggle]").count(), 0);
  await systemGroup.locator('[data-scroll-select="log-system-select"]').waitFor();
  assert.equal(await runToggle.getAttribute("aria-expanded"), "false");
  assert.equal(await otherToggle.getAttribute("aria-expanded"), "false");
  assert.equal(await runFilterPanel.isVisible(), false);
  assert.equal(await otherFilterPanel.isVisible(), false);
  await assertEqualLogCards();
  const closedListRequests = listRequests.length;
  await runGroup.getByRole("button", { name: "Run Logs", exact: true }).press("Enter");
  await runFilterPanel.waitFor();
  assert.equal(await runToggle.getAttribute("aria-expanded"), "true");
  assert.equal(await runToggle.getAttribute("aria-controls"), await runFilterPanel.getAttribute("id"));
  assert.equal(await otherFilterPanel.isVisible(), false);
  assert.equal(listRequests.length, closedListRequests);
  await assertEqualLogCards();
  const waitForLogPage = (category, offset, kind = "") => page.waitForFunction(({ category, offset, kind }) => {
    const field = document.querySelector(`[data-log-category="${category}"]`);
    return field?.logPage?.offset === offset && field.logPage.kind === kind && !field.hasAttribute("aria-busy");
  }, { category, offset, kind });
  const runFilters = runGroup.getByRole("group", { name: "Filter by filename prefix" });
  assert.equal(await runFilters.evaluate((node) => node.classList.contains("segmented-control")), true);
  assert.deepEqual(
    await runFilters.getByRole("button").evaluateAll((items) => items.map((item) => item.dataset.logKind)),
    ["", ...Object.keys(logKindLabels.run)],
  );
  assert.equal(await runFilters.getByRole("button", { name: "All", exact: true }).getAttribute("aria-pressed"), "true");
  await runFilters.getByRole("button", { name: "Manual runs", exact: true }).click();
  await waitForLogPage("run", 0, "manual");
  await runGroup.getByText("No log files", { exact: true }).waitFor();
  await runFilters.getByRole("button", { name: "All", exact: true }).click();
  await waitForLogPage("run", 0);
  await runGroup.getByRole("button", { name: "Next page" }).click();
  await waitForLogPage("run", 40);
  assert.deepEqual(listRequests.at(-1), ["logs", { category: "run", offset: "40", limit: "40", snapshot: firstLogSnapshot }]);
  await runLogs.locator("summary").click();
  await runLogs.locator('[data-log-id="log-40"]').click();
  await page.waitForFunction(() => document.querySelector(".log-viewer")?.textContent.includes("Archive entry log-40"));
  await runGroup.getByRole("button", { name: "Previous page" }).click();
  await waitForLogPage("run", 0);
  assert.equal(await runLogs.getAttribute("data-selected-id"), "log-40");

  await runFilters.getByRole("button", { name: /^daily research$/i }).click();
  await staleLogFilter.arrived.promise;
  await runFilters.getByRole("button", { name: "Daily retries", exact: true }).press("Enter");
  await waitForLogPage("run", 0, "daily_retry");
  staleLogFilter.reply.resolve();
  await staleLogFilter.finished.promise;
  assert.equal(await runFilters.locator('.segmented-button.is-active[data-log-kind="daily_retry"]').getAttribute("aria-pressed"), "true");
  assert.equal(await runGroup.locator("[data-log-page-footer]").isVisible(), false);
  assert.equal(await runLogs.getAttribute("data-selected-id"), "");
  assert.match(await page.locator(".log-viewer").textContent(), /Archive entry log-40/);
  await runLogs.locator("summary").click();
  await runLogs.locator('[data-log-id="log-509"]').waitFor();
  assert.deepEqual(await runLogs.getByRole("option").evaluateAll((items) => items.map((item) => item.dataset.logId)), ["log-509"]);
  await runLogs.locator('[data-log-id="log-509"]').click();
  await page.waitForFunction(() => document.querySelector(".log-viewer")?.textContent.includes("Archive entry log-509"));
  assert.equal(await runLogs.getAttribute("data-selected-id"), "log-509");
  const retryPageRequest = ["logs", { category: "run", kind: "daily_retry", offset: "0", limit: "40", snapshot: firstLogSnapshot }];
  assert.deepEqual(listRequests.at(-1), retryPageRequest);
  await runToggle.click();
  assert.equal(await runFilterPanel.isVisible(), false);
  assert.equal(await runToggle.getAttribute("aria-expanded"), "false");
  assert.equal(await runLogs.getAttribute("data-selected-id"), "log-509");
  await assertEqualLogCards();
  await runToggle.press("Space");
  assert.equal(await runFilters.getByRole("button", { name: "Daily retries", exact: true }).getAttribute("aria-pressed"), "true");
  await page.locator("#language-button").click();
  await page.locator('html[lang="zh-CN"]').waitFor();
  await waitForLogPage("run", 0, "daily_retry");
  await page.waitForFunction(() => document.querySelector(".log-viewer")?.textContent.includes("Archive entry log-509"));
  assert.equal(await runLogs.getAttribute("data-selected-id"), "log-509");
  assert.deepEqual(listRequests.slice(-2), [["logs", { grouped: "1", limit: "40", selected: "log-509" }], retryPageRequest]);

  const otherFilters = otherGroup.getByRole("group", { name: "按文件名前缀筛选" });
  await page.setViewportSize({ width: 390, height: 844 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true);
  await runToggle.click();
  await assertEqualLogCards();
  await runToggle.click();
  await otherGroup.getByRole("button", { name: "其他日志", exact: true }).click();
  assert.equal(await runFilterPanel.isVisible(), true);
  assert.equal(await otherToggle.getAttribute("aria-expanded"), "true");
  assert.deepEqual(await otherFilters.getByRole("button").allTextContents(), ["全部", ...Object.values(logKindLabels.other)]);
  await otherFilters.getByRole("button", { name: "WebDAV", exact: true }).click();
  await waitForLogPage("other", 0, "webdav");
  await otherGroup.locator("summary").click();
  await otherGroup.getByRole("option").first().waitFor();
  assert.deepEqual(await otherGroup.getByRole("option").evaluateAll((items) => items.map((item) => item.dataset.logId)), ["webdav"]);
  assert.equal(await runGroup.getByRole("button", { name: "日报重试" }).getAttribute("aria-pressed"), "true");
  await otherFilters.getByRole("button", { name: "未归类", exact: true }).click();
  await waitForLogPage("other", 0, "uncategorized");
  await otherGroup.locator("summary").click();
  await otherGroup.getByRole("option").first().waitFor();
  assert.deepEqual(await otherGroup.getByRole("option").evaluateAll((items) => items.map((item) => item.dataset.logId)), ["custom"]);
  await otherFilters.getByRole("button", { name: "全部", exact: true }).click();
  await waitForLogPage("other", 0);
  await runGroup.getByRole("button", { name: "全部", exact: true }).click();
  await waitForLogPage("run", 0);
  await page.setViewportSize({ width: 1280, height: 900 });

  logSnapshot = secondLogSnapshot;
  await runGroup.locator("[data-log-page-next]").click();
  await page.getByText("日志目录已刷新，已返回第一页。").waitFor();
  await waitForLogPage("run", 0);
  assert.equal(await runLogs.getAttribute("data-selected-id"), "log-509");
  await runGroup.locator("[data-log-page-next]").click();
  await waitForLogPage("run", 40);
  assert.equal(listRequests.at(-1)[1].snapshot, secondLogSnapshot);
  await runGroup.locator("[data-log-page-prev]").click();
  await waitForLogPage("run", 0);
  await runGroup.getByRole("button", { name: "手动运行", exact: true }).click();
  await waitForLogPage("run", 0, "manual");
  await runLogs.locator("summary").click();
  await runLogs.locator('[data-log-id="manual"]').waitFor();

  failNext.add("logs");
  await page.locator("#log-refresh-latest").click();
  await page.locator("#logs-retry").waitFor();
  assert.match(await page.locator("#logs-workspace").innerText(), /Synthetic logs failure/);
  await page.locator("#logs-retry").click();
  await page.waitForFunction(() => document.querySelector(".log-viewer")?.textContent === "INFO Archive entry log-0");
  await waitForLogPage("run", 0, "manual");
  assert.deepEqual(listRequests.slice(-3), [
    ...Array(2).fill(["logs", { grouped: "1", limit: "40", refresh: "1" }]),
    ["logs", { category: "run", kind: "manual", offset: "0", limit: "40", snapshot: secondLogSnapshot }],
  ]);
  assert.equal(await runToggle.getAttribute("aria-expanded"), "true");

  assert.deepEqual(pageErrors, []);
  await page.close();
  console.log("Favorites recover after errors. Equal-sized log cards start collapsed, retain their filters across refreshes, and page through the full archive.");
}

async function runConfigurationDraftChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce" });
  const stored = {
    research_context: "Stored research context", primary_keywords: ["Stored keyword"],
    llm_workspace: { version: 1, api_providers: [
      { id: "api_a", name: "Stored A", base_url: "https://a.example.test/v1", models: ["stored-a"] },
      { id: "api_b", name: "Stored B", base_url: "https://b.example.test/v1", models: ["stored-b"] },
    ], subscription_models: {}, roles: {} },
  };
  const settings = () => ({ config: stored, env: {}, secrets: {}, config_revision: "fixture-settings-revision" });
  let account = "fixture_owner";
  let reloads = 0;
  let role = "owner";
  let gate = null;
  const reload = { started: deferred(), release: deferred() };
  const workspaceReload = { started: deferred(), release: deferred() };
  const failures = [];
  page.on("pageerror", (error) => failures.push(error.message));
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const endpoint = new URL(request.url()).pathname;
    const authority = `${account}-${role}`;
    if (endpoint === "/api/auth/status") return route.fulfill({ json: {
      enabled: true, configured: true, authenticated: true, username: account, role,
      settings_authority: authority, capabilities: roleCapabilities(role), settings: settings(),
    } });
    if (endpoint === "/api/auth/login") {
      account = request.postDataJSON().username;
      return route.fulfill({ json: { ok: true } });
    }
    if (endpoint === "/api/synthetic-expire") return route.fulfill({ status: 401, json: { detail: "Synthetic session expired" } });
    if (endpoint === "/api/settings") {
      assert.equal(request.headers()["x-adr-settings-authority"], authority);
      if (request.method() === "GET") {
        reloads += 1;
        if (gate) {
          gate.started.resolve();
          await gate.release.promise;
          gate = null;
        }
      } else Object.assign(stored, request.postDataJSON().config);
      return route.fulfill({ json: settings() });
    }
    return route.fulfill({ json: {} });
  });
  const research = page.locator('[data-field="research_context"]');
  const keywords = page.locator("#primary-keyword-editor");
  const waitForValue = (locator, value) => locator.evaluate((input, expected) => {
    if (input.value !== expected) throw new Error(`Expected "${expected}", got "${input.value}"`);
  }, value);
  const expire = async () => {
    await page.evaluate(() => api("/api/synthetic-expire").catch(() => {}));
    await page.locator("#login-username").waitFor();
    assert.equal(await research.count(), 0);
  };
  const login = async (username) => {
    await page.locator("#login-username").fill(username);
    await page.locator("#login-password").fill("synthetic-password");
    await page.locator('#login-form button[type="submit"]').click();
    await research.waitFor();
  };

  try {
    await page.goto(`${base}/#configuration/keywords`);
    await research.fill("Pending research context");
    await keywords.locator("#primary-keyword-editor-name").fill("Pending keyword");
    await keywords.locator("[data-weighted-entry-add]").click();
    page.once("dialog", (dialog) => dialog.dismiss());
    await page.locator("#reload-button").click();
    assert.equal(reloads, 0);
    await keywords.getByText("Pending keyword", { exact: true }).waitFor();

    gate = reload;
    page.once("dialog", (dialog) => dialog.accept());
    await page.locator("#reload-button").click();
    await reload.started.promise;
    await research.fill("Changed while reloading");
    await research.fill("Pending research context");
    stored.primary_keywords = ["New stored keyword"];
    reload.release.resolve();
    await page.locator("#reload-button:enabled").waitFor();
    await waitForValue(research, "Pending research context");
    await keywords.getByText("New stored keyword", { exact: true }).waitFor();
    assert.equal(await keywords.getByText("Pending keyword", { exact: true }).count(), 0);
    assert.equal(await page.locator("#save-button.has-unsaved").count(), 1);

    await expire();
    await login("fixture_owner");
    await waitForValue(research, "Pending research context");
    await page.evaluate(() => {
      state.draft.env.ZOTERO_API_KEY = "synthetic-unsaved-key";
      markConfigurationDirty();
    });
    await expire();
    role = "advanced";
    await login("fixture_advanced");
    await waitForValue(research, "Stored research context");
    assert.deepEqual(await page.evaluate(() => Object.keys(state.draft.env)), []);
    assert.equal(await page.locator("#save-button.has-unsaved").count(), 0);

    await research.fill("Pending advanced edit");
    await expire();
    role = "user";
    await login("fixture_advanced");
    await waitForValue(research, "Stored research context");
    assert.equal(await page.locator("#save-button.has-unsaved").count(), 0);

    await expire();
    role = "owner";
    await login("fixture_owner");
    await page.goto(`${base}/#configuration/api`);
    const a = page.locator('[data-llm-provider="api_a"]');
    const b = page.locator('[data-llm-provider="api_b"]');
    for (const card of [a, b]) {
      await card.waitFor();
      if (await card.getAttribute("open") === null) await card.locator(":scope > summary").click();
    }
    const addModel = async (card, name) => {
      const query = card.locator("[data-model-query]");
      await query.fill(name);
      await query.press("Enter");
    };
    await a.locator("[data-provider-name]").fill("Discarded name");
    await addModel(b, "discarded-model");
    gate = workspaceReload;
    page.once("dialog", (dialog) => dialog.accept());
    await page.locator("#reload-button").click();
    await workspaceReload.started.promise;
    await b.locator("[data-provider-name]").fill("Later name");
    await addModel(b, "later-model");
    stored.llm_workspace.api_providers[1].base_url = "https://updated.example.test/v1";
    stored.llm_workspace.api_providers[1].models.push("stored-later");
    workspaceReload.release.resolve();
    await page.locator("#reload-button:enabled").waitFor();
    await waitForValue(a.locator("[data-provider-name]"), "Stored A");
    await waitForValue(b.locator("[data-provider-name]"), "Later name");
    await waitForValue(b.locator("[data-provider-url]"), "https://updated.example.test/v1");
    await page.locator("#save-button.has-unsaved").click();
    await page.locator("#save-button:enabled:not(.has-unsaved)").waitFor();
    assert.equal(stored.llm_workspace.api_providers[0].name, "Stored A");
    assert.deepEqual(stored.llm_workspace.api_providers[1].models, ["stored-b", "stored-later", "later-model"]);
    assert.deepEqual(failures, []);
  } finally {
    reload.release.resolve();
    workspaceReload.release.resolve();
    await page.close();
  }
  console.log("Draft authority and configuration reload passed, including provider edits and model selections rebased onto saved settings.");
}

async function runRequestOrderingChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const status = (label, isActive = false) => ({
    can_start: !isActive, is_active: isActive, task: { state: isActive ? "running" : "succeeded", label },
    queue: { pending: 0, retry: 0 },
  });
  const holdNext = new Map();
  const pageErrors = [];
  let username = "fixture_owner";
  const settings = { config: {}, env: {}, secrets: {} };
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.route("**/api/**", async (route) => {
    const endpoint = new URL(route.request().url()).pathname;
    const held = holdNext.get(endpoint);
    if (held) {
      holdNext.delete(endpoint);
      held.started.resolve();
      await held.release.promise;
      return route.fulfill({ status: held.code, json: held.data }).catch(() => {});
    }
    if (endpoint === "/api/auth/login") {
      username = route.request().postDataJSON().username;
      return route.fulfill({ json: { ok: true } });
    }
    if (endpoint === "/api/auth/status") return route.fulfill({ json: {
      enabled: true, configured: true, authenticated: true, username, role: "owner",
      capabilities: roleCapabilities("owner"), settings,
    } });
    if (endpoint.startsWith("/api/status/")) return route.fulfill({ json: status("Current synthetic task") });
    if (endpoint === "/api/trend/templates") return route.fulfill({ json: { items: [] } });
    if (endpoint === "/api/reports") return route.fulfill({ json: { daily: reports, trend: [], other: [] } });
    if (endpoint.endsWith("/file")) {
      return username === "fixture_owner"
        ? route.fulfill({ status: 401, json: { detail: "Synthetic session expired" } })
        : route.fulfill({ contentType: "text/html", body: "<p>Synthetic report</p>" });
    }
    return route.fulfill({ json: {} });
  });
  const hold = (endpoint, data, code = 200) => {
    const request = { started: deferred(), release: deferred(), data, code };
    holdNext.set(endpoint, request);
    return request;
  };
  try {
    await page.goto(`${base}/#run/daily_research`);
    for (const kind of ["daily", "trend"]) {
      if (kind === "trend") await page.locator('[data-page="trend_tasks"]').click();
      const refresh = page.locator(`[data-refresh-status="${kind}"]`);
      const host = page.locator(`#${kind}-status-content`);
      await host.getByText("Current synthetic task").waitFor();
      const old = hold(`/api/status/${kind}`, status("Obsolete synthetic task", true));
      try {
        await refresh.click();
        await old.started.promise;
        await Promise.all([
          page.waitForResponse((response) => new URL(response.url()).pathname === `/api/status/${kind}`),
          refresh.click(),
        ]);
        old.release.resolve();
        await page.waitForFunction((kind) => !state.timers.has(kind), kind);
        await page.waitForTimeout(100);
        assert.match(await host.innerText(), /Current synthetic task/);
        assert.equal(await page.evaluate((kind) => state.timers.has(kind), kind), false);
      } finally {
        old.release.resolve();
      }
    }

    const oldSession = hold("/api/synthetic-session", { detail: "Old session expired" }, 401);
    try {
      await page.evaluate(() => {
        window.oldSessionResponse = api("/api/synthetic-session", { method: "GET" }).catch((error) => error.name);
      });
      await oldSession.started.promise;
      await page.locator('[data-group="content"]').click();
      await page.locator("#login-username").waitFor({ state: "visible" });
      await page.locator("#login-username").fill("fixture_other");
      await page.locator("#login-password").fill("synthetic-password");
      await page.locator('#login-form button[type="submit"]').click();
      await page.locator(".report-frame").waitFor();
      oldSession.release.resolve();
      assert.equal(await page.evaluate(() => window.oldSessionResponse), "AbortError");
      assert.equal(await page.evaluate(() => state.auth.username), "fixture_other");
      assert.equal(await page.locator("#app").isVisible(), true);
    } finally {
      oldSession.release.resolve();
    }
    assert.deepEqual(pageErrors, []);
  } finally {
    await page.close();
  }
  console.log("Current task status and sign-in survive delayed responses. Report HTML shares the authentication flow.");
}

async function runReportAbortChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const pageErrors = [];
  let releaseFirst;
  const firstGate = new Promise((resolve) => { releaseFirst = resolve; });
  page.on("pageerror", (error) => pageErrors.push(error.message));
  let signalFirstRequest;
  const firstRequest = new Promise((resolve) => { signalFirstRequest = resolve; });
  const rows = ["daily-0", "daily-1"].map((id, index) => ({
    id, name: `Report_${index}.html`, label: `Synthetic ${index}`, source: "arxiv",
    source_label: "arXiv", type: "daily", modified_at: "2026-01-01T00:00:00",
    size_bytes: 100, metadata: null,
  }));
  let failReportDirectory = false;
  await page.addInitScript(() => {
    if (window.top !== window) return;
    window.fixtureClosedReportPorts = 0;
    window.fixtureReportParses = [0, 0];
    const parse = DOMParser.prototype.parseFromString;
    DOMParser.prototype.parseFromString = function (html, mime) {
      const fixture = /<h1>Synthetic ([01])<\/h1>/.exec(html);
      if (fixture) window.fixtureReportParses[Number(fixture[1])] += 1;
      return parse.call(this, html, mime);
    };
    const close = MessagePort.prototype.close;
    MessagePort.prototype.close = function (...args) {
      window.fixtureClosedReportPorts += 1;
      return close.apply(this, args);
    };
    window.addEventListener("message", (event) => {
      if (event.data?.type === "adr-report-controls-ready") window.fixtureReadyReportFrame = event.source;
    });
  });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const json = (payload) => route.fulfill({ contentType: "application/json", body: JSON.stringify(payload) });
    if (endpoint === "/api/auth/status") return json({ enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
    if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
    if (endpoint === "/api/settings") return json({ config: {}, env: {}, secrets: {}, builtin_sources: [] });
    if (endpoint === "/api/status/daily") return json({ can_start: true, is_active: false, task: { state: "idle" }, queue: { pending: 0, retry: 0 }, backfill: { pending: 0, running: 0, completed: 0, failed: 0 } });
    if (endpoint === "/api/version") return json({ current_version: "5.0", checked: false });
    if (endpoint === "/api/reports") {
      if (failReportDirectory) return route.fulfill({ status: 503, json: { detail: "Synthetic report directory failure" } });
      return json({ daily: rows, trend: [], other: [] });
    }
    if (endpoint.endsWith("/papers")) return json({ items: [] });
    if (endpoint.endsWith("/file")) {
      if (endpoint.includes("daily-0")) {
        signalFirstRequest();
        await firstGate;
      }
      const index = endpoint.includes("daily-0") ? 0 : 1;
      try {
        return await route.fulfill({ contentType: "text/html", body: `<!doctype html><html><body><h1>Synthetic ${index}</h1></body></html>` });
      } catch { /* The aborted request can no longer accept a response. */ }
    }
    return json({});
  });

  await page.goto(base);
  await page.locator('[data-group="content"]').click();
  await page.locator('[data-page="reports"]').click();
  await firstRequest;
  await page.waitForFunction(() => document.querySelector("#report-preview"));
  const aborted = page.waitForEvent("requestfailed", { predicate: (request) => new URL(request.url()).pathname === "/api/reports/daily-0/file" });
  await page.locator('[data-scroll-select="daily:arxiv"] summary').click();
  await page.locator('[data-report-id="daily-1"]').click();
  await aborted;
  await page.frameLocator(".report-frame").locator("h1").waitFor();
  assert.equal(await page.frameLocator(".report-frame").locator("h1").textContent(), "Synthetic 1");
  assert.equal(await page.evaluate(() => REPORT_HTML_CACHE.has("daily-0")), false, "An aborted body must not enter the cache");

  releaseFirst();
  await page.waitForTimeout(80);
  assert.equal(await page.evaluate(() => REPORT_HTML_CACHE.has("daily-0")), false);
  assert.equal(await page.evaluate(() => REPORT_HTML_CACHE.has("daily-1")), true);
  assert.match(await page.locator(".report-file-info").textContent(), /Report_1\.html/);
  const toolbar = page.locator(".report-preview-actions");
  const previous = toolbar.getByRole("button", { name: "上一份报告" });
  const next = toolbar.getByRole("button", { name: "下一份报告" });
  const immersive = toolbar.getByRole("button", { name: "沉浸宽屏阅读" });
  assert.equal((await toolbar.innerText()).trim(), "");
  assert.equal(await toolbar.locator("svg[aria-hidden='true']").count(), 4);
  assert.equal(await previous.isDisabled(), true);
  assert.equal(await next.isEnabled(), true);

  const expandIcon = await immersive.locator("path").getAttribute("d");
  await immersive.click();
  assert.equal(await immersive.getAttribute("aria-pressed"), "true");
  assert.equal(await immersive.getAttribute("title"), "退出沉浸阅读");
  assert.notEqual(await immersive.locator("path").getAttribute("d"), expandIcon);
  await page.keyboard.press("Escape");
  assert.equal(await immersive.getAttribute("aria-pressed"), "false");
  assert.equal(await immersive.locator("path").getAttribute("d"), expandIcon);

  await next.click();
  await page.frameLocator(".report-frame").getByRole("heading", { name: "Synthetic 0" }).waitFor();
  await previous.click();
  await page.frameLocator(".report-frame").getByRole("heading", { name: "Synthetic 1" }).waitFor();
  await next.click();
  await page.frameLocator(".report-frame").getByRole("heading", { name: "Synthetic 0" }).waitFor();
  assert.deepEqual(await page.evaluate(() => window.fixtureReportParses), [1, 1], "Revisited reports reuse sanitized markup");
  await page.locator("#language-button").click();
  await page.setViewportSize({ width: 390, height: 800 });
  const englishNext = toolbar.getByRole("button", { name: "Next Report", exact: true });
  await englishNext.waitFor();
  assert.equal(await englishNext.isDisabled(), true);
  assert.equal(await toolbar.getByRole("button", { name: "Previous Report" }).isEnabled(), true);
  const englishImmersive = toolbar.getByRole("button", { name: "Immersive reading" });
  await englishImmersive.click();
  assert.equal(await englishImmersive.getAttribute("title"), "Exit immersive reading");
  assert.equal((await toolbar.innerText()).trim(), "");
  const bounds = await toolbar.locator("button, a").evaluateAll((controls) =>
    controls.map((control) => {
      const { x, y, width } = control.getBoundingClientRect();
      return { x, y, width };
    }),
  );
  assert.equal(bounds.length, 4);
  assert(bounds.every(({ x, y, width }) => width >= 36 && Math.abs(y - bounds[0].y) <= 2 && x >= 0 && x + width <= 390));
  await englishImmersive.click();
  assert.equal(await englishImmersive.getAttribute("title"), "Immersive reading");
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.waitForFunction(() => window.fixtureReadyReportFrame === document.querySelector(".report-frame")?.contentWindow);
  const closedBefore = await page.evaluate(() => {
    window.fixtureActiveReport = state.reportActionAbortController;
    return window.fixtureClosedReportPorts;
  });
  failReportDirectory = true;
  await page.locator("#language-button").click();
  await page.locator("#page-retry").waitFor();
  assert.equal(await page.locator(".report-frame").count(), 0);
  assert.deepEqual(await page.evaluate(() => [window.fixtureActiveReport.signal.aborted, window.fixtureClosedReportPorts]), [true, closedBefore + 1]);
  failReportDirectory = false;
  await page.locator("#page-retry").click();
  await page.frameLocator(".report-frame").getByRole("heading", { name: "Synthetic 0" }).waitFor();
  assert.deepEqual(pageErrors, []);
  console.log("Report navigation cancels stale requests, closes replaced preview ports, and preserves bilingual controls across viewports.");
}

async function runAnalyticsUnitChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1080 }, timezoneId: "UTC", reducedMotion: "reduce" });
  const destination = process.env.ADR_ANALYTICS_SCREENSHOT_DIR;
  if (destination) fs.mkdirSync(destination, { recursive: true });
  const requests = [];
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const series = Array.from({ length: 7 }, (_, index) => {
    const prompt = [165_000, 210_000, 135_000, 185_000, 210_000, 155_000, 190_000][index];
    const cached_prompt = [25_000, 35_000, 40_000, 30_000, 45_000, 55_000, 20_000][index];
    const completion = index === 0 ? 7 : index * 1_500;
    return { bucket: `2026-06-0${index + 1}`, prompt, cached_prompt, completion, total: prompt + cached_prompt + completion, runs: 1 };
  });
  const summary = Object.fromEntries(["prompt", "cached_prompt", "completion", "total", "runs"]
    .map((key) => [key, series.reduce((sum, row) => sum + row[key], 0)]));
  const modelNames = ["sample-general", "sample-reasoning", "sample-economy", "sample-review", "sample-fast", "sample-archive"];
  const models = modelNames.map((model, index) => ({ model, ...series[index] }));
  const olderMonth = { bucket: "2023-02", prompt: 800_000, cached_prompt: 100_000, completion: 100_000, total: 1_000_000, runs: 2 };
  const allSeries = [olderMonth, { ...summary, bucket: "2026-06" }];
  const allSummary = Object.fromEntries(Object.keys(summary).map((key) => [key, summary[key] + olderMonth[key]]));
  await page.clock.setFixedTime(new Date("2026-06-07T12:00:00Z"));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    if (url.pathname === "/api/auth/status") return route.fulfill({ json: {
      enabled: true, configured: true, authenticated: true, username: "demo-researcher", role: "owner", capabilities: roleCapabilities("owner"),
    } });
    if (url.pathname === "/api/i18n") return route.fulfill({ json: { items: catalogueTranslations } });
    if (url.pathname === "/api/analytics") {
      requests.push(Object.fromEntries(url.searchParams));
      const showAll = url.searchParams.get("range") === "all";
      return route.fulfill({ json: {
        available: true,
        summary: showAll ? allSummary : summary,
        series: showAll ? allSeries : series,
        models: showAll ? [{ model: "sample-legacy", ...olderMonth }, ...models] : models,
        window: showAll
          ? { range: "all", start: null, end: null, bucket: "month" }
          : { start: "2026-06-01T00:00:00", end: "2026-06-08T00:00:00", bucket: "day" },
        heatmap_daily: series.map((row) => ({ date: row.bucket, total: row.total, runs: row.runs })),
      } });
    }
    return route.fulfill({ json: {} });
  });
  const unit = (value) => page.locator(`[data-analytics-unit="${value}"]`);
  const range = (value) => page.locator(`[data-analytics-range="${value}"]`);
  const apply = page.locator("#analytics-custom-apply");
  const totals = page.locator(".usage-kpi-card.is-total strong");
  const runs = page.locator(".usage-kpi-card.is-runs strong");
  const axes = page.locator(".trend-y-labels span");
  const table = page.locator("#analytics-models");
  const trendTip = page.locator(".trend-hit[data-chart-tip*='06-01']").first();
  const heatTip = page.locator(".heat-cell[data-chart-tip^='2026-06-01']").first();
  const cacheRate = page.locator(".usage-kpi-ratio");
  const assertFits = async (width) => {
    await page.setViewportSize({ width, height: 900 });
    assert(await page.evaluate(() => {
      const chart = document.querySelector(".trend-chart").getBoundingClientRect();
      const plot = document.querySelector(".trend-plot svg").getBoundingClientRect();
      return document.documentElement.scrollWidth <= innerWidth + 1
        && Array.from(document.querySelectorAll(".trend-y-labels span")).every((label) => {
          const rect = label.getBoundingClientRect();
          return rect.left >= chart.left && rect.right <= plot.left;
        });
    }), `Token controls and plot labels must fit a ${width}px screen`);
  };
  try {
    await page.goto(`${base}/#system/analytics`);
    await totals.waitFor();
    assert.deepEqual(await page.getByRole("group", { name: "Token 显示单位" }).getByRole("button").allTextContents(), ["完整", "k", "m"]);
    assert.equal(await unit("full").getAttribute("aria-pressed"), "true");
    assert.equal(await totals.textContent(), summary.total.toLocaleString("zh-CN"));
    assert.equal(await table.locator("tbody tr").first().locator("td").last().textContent(), `总 Token${series[0].total.toLocaleString("zh-CN")}`);
    assert.match(await axes.first().textContent(), /500,000/);
    const startRate = await cacheRate.textContent();
    await unit("k").click();
    assert.equal(await totals.textContent(), `${(summary.total / 1000).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}k`);
    assert.match(await trendTip.getAttribute("data-chart-tip"), /0\.007k/);
    assert.match(await heatTip.getAttribute("data-chart-tip"), /190\.01k/);
    assert.match(await axes.first().textContent(), /500k/);
    await unit("m").press("Space");
    assert.equal(await unit("m").getAttribute("aria-pressed"), "true");
    assert.match(await totals.textContent(), /1\.53m/);
    assert.match(await trendTip.getAttribute("data-chart-tip"), /0\.000007m/);
    assert.match(await heatTip.getAttribute("data-chart-tip"), /0\.19m/);
    assert.match(await axes.first().textContent(), /0\.5m/);
    assert.equal(await runs.textContent(), "7");
    assert.equal(await cacheRate.textContent(), startRate);
    assert.equal(requests.length, 1, "Changing display units keeps the loaded data");
    await table.locator("[data-table-next]").click();
    await range("custom").click();
    await apply.waitFor({ state: "visible" });
    await page.locator("#analytics-from").fill("2026-06-02");
    await page.locator("#analytics-to").fill("2026-06-04");
    await unit("k").click();
    assert.equal(requests.length, 2);
    assert.equal(await table.locator("tbody tr").first().locator("td").first().textContent(), "模型sample-archive");
    assert.equal(await page.locator("#analytics-from").inputValue(), "2026-06-02");
    assert.equal(await page.locator("#analytics-to").inputValue(), "2026-06-04");
    await apply.click();
    await page.waitForFunction(() => !document.querySelector("#analytics-content").hasAttribute("aria-busy"));
    assert.deepEqual(requests.at(-1), { range: "custom", date_from: "2026-06-02", date_to: "2026-06-04" });
    await table.locator("[data-table-prev]").click();
    for (const [language, suffix, groupName, fullName] of [
      ["zh", "", "Token 显示单位", "完整"], ["en", "_en", "Token display unit", "Full"],
    ]) {
      await page.setViewportSize({ width: 1440, height: 1080 });
      if (language === "en") {
        await unit("k").click();
        await page.locator("#language-button").click();
        await page.getByRole("group", { name: groupName }).waitFor();
        assert.equal(await unit("k").getAttribute("aria-pressed"), "true");
      }
      await unit("full").click();
      assert.equal(await unit("full").textContent(), fullName);
      assert.deepEqual(await page.locator(".analytics-ranges button").evaluateAll((buttons) =>
        buttons.slice(-3).map((button) => button.dataset.analyticsRange)), ["1y", "all", "custom"]);
      assert.equal(await range("all").textContent(), language === "zh" ? "全部" : "All");
      assert.equal(await page.locator(".analytics-ranges button").evaluateAll((buttons) =>
        new Set(buttons.map((button) => button.getBoundingClientRect().top)).size), 1);
      const rangeRequests = requests.length;
      await range("all").click();
      await page.locator('[data-analytics-range="all"][aria-pressed="true"]:enabled').waitFor();
      assert.deepEqual(requests.at(-1), { range: "all" });
      assert.equal(await apply.count(), 0);
      assert.equal(await totals.textContent(), allSummary.total.toLocaleString("en-US"));
      assert.equal(await runs.textContent(), "9");
      assert.match(await table.locator("tbody tr").first().locator("td").first().textContent(), /sample-legacy$/);
      assert.deepEqual(await page.locator(".trend-labels span").allTextContents(), ["2023-02", "2026-06"]);
      assert.match(await page.locator('.trend-hit[data-chart-tip^="2023-02"]').getAttribute("data-chart-tip"), /1,000,000/);
      for (const width of [390, 320]) await assertFits(width);
      await page.setViewportSize({ width: 1440, height: 1080 });
      await range("7d").click();
      await page.waitForFunction(() => document.querySelector('[data-analytics-range="7d"][aria-pressed="true"]')?.disabled === false);
      assert.equal(requests.length, rangeRequests + 2);
      if (destination) {
        if (language === "zh") {
          await page.locator("#palette-button").click();
          await page.locator("#palette-button").click();
        }
        assert.equal(await page.locator("html").getAttribute("data-theme"), "yellow");
        const previous = table.locator("[data-table-prev]");
        if (await previous.isEnabled()) await previous.click();
        await page.setViewportSize({ width: 1440, height: 1600 });
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.evaluate(() => document.fonts.ready);
        await page.mouse.move(0, 0);
        await page.locator(".analytics-statistics-card").screenshot({ path: path.join(destination, `webui_analytics_v4${suffix}.png`) });
      }
    }
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
  console.log("Usage Statistics supports all-time totals and monthly trends, with local token unit switching in cards, charts, and model rows.");
}

async function runReportPaginationChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, reducedMotion: "reduce" });
  const screenshotDir = process.env.ADR_REPORT_DIRECTORY_SCREENSHOT_DIR;
  const pageErrors = [];
  const settings = { config: {}, env: {}, secrets: {}, builtin_sources: [] };
  const directoryRequests = [];
  const pageOffsets = [];
  const fileRequests = [];
  let emptyDirectory = false;
  let failKeywordPreview = false;
  let nextDirectoryRequest = null;
  page.on("pageerror", (error) => pageErrors.push(error.message));
  const rows = Array.from({ length: 225 }, (_, index) => {
    const timestamp = new Date(Date.UTC(2026, 8, 25, 8, -index)).toISOString().slice(0, 19);
    return {
      id: `daily-${index}`, name: `Report_${String(index).padStart(3, "0")}.html`,
      label: timestamp.replace("T", " "), source: "arxiv", source_label: "arXiv",
      type: "daily", date: timestamp.slice(0, 10), modified_at: timestamp, size_bytes: 100,
    };
  });
  const otherSource = { ...rows[0], id: "extra-0", name: "Other_000.html", label: "Other source", source: "openalex", source_label: "OpenAlex" };
  const trendReport = { ...rows[0], id: "trend-0", name: "Trend_Report_2026-09-25.html", label: "2026-03-10 → 2026-09-25", type: "trend", source: "quantum-sensing", source_label: "quantum-sensing" };
  const keywordReports = [
    { id: "k1", name: "Keyword_Trend_2026-09-25.html", label: "2026-09-25", source: "keyword_trend", type: "keyword_trend", date: "2026-09-25", modified_at: "2026-09-25T08:00:00", size_bytes: 300 },
    { id: "k2", name: "Keyword_Trend_2026-09-24.html", label: "2026-09-24", source: "keyword_trend", type: "keyword_trend", date: "2026-09-24", modified_at: "2026-09-24T08:00:00", size_bytes: 300 },
  ];
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const json = (payload) => route.fulfill({ json: payload });
    if (endpoint === "/api/auth/status") return json({ enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
    if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
    if (endpoint === "/api/settings") {
      if (request.method() === "PUT") Object.assign(settings.config, request.postDataJSON().config);
      return json(settings);
    }
    if (endpoint === "/api/version") return json({ current_version: "5.0", checked: false });
    if (endpoint === "/api/reports") {
      const group = url.searchParams.get("group");
      const selected = url.searchParams.get("selected");
      const showExtra = url.searchParams.get("non_arxiv") === "1";
      const index = rows.findIndex((row) => row.id === selected);
      const selection = index >= 0
        ? { item: rows[index], previous: rows[index + 1] || null, next: rows[index - 1] || null }
        : (showExtra && selected === otherSource.id ? { item: otherSource, previous: null, next: null } : null);
      if (group) {
        assert.equal(group, "daily:arxiv");
        const cursor = url.searchParams.get("cursor");
        assert(cursor && !url.searchParams.has("offset"));
        const offset = rows.findIndex((row) => cursor === row.id) + 1;
        pageOffsets.push(offset);
        const end = offset + 100;
        return json({
          items: rows.slice(offset, end), total: rows.length, offset,
          next_cursor: end < rows.length ? rows[end - 1].id : null,
        });
      }
      if (selected && url.searchParams.get("paged") !== "1") return json(selection);
      assert.equal(url.searchParams.get("paged"), "1");
      const count = settings.config.report_preload_enabled === false ? 1 : settings.config.report_preload_count ?? 50;
      directoryRequests.push({ count, refresh: url.searchParams.has("refresh") });
      if (nextDirectoryRequest) {
        const { arrived, reply } = nextDirectoryRequest;
        nextDirectoryRequest = null;
        arrived.resolve();
        await reply.promise;
        return route.fulfill({ status: 503, json: { detail: "Stale directory failure" } }).catch(() => {});
      }
      if (emptyDirectory) return json({ daily: [], trend: [], other: [] });
      return json({
        daily: [...rows.slice(0, count), ...(showExtra ? [otherSource] : [])], trend: [trendReport], other: [...supplements, ...keywordReports], selection,
        category_totals: { daily: rows.length + Number(showExtra), trend: 1, other: supplements.length + keywordReports.length },
        group_totals: { "daily:arxiv": rows.length, ...(showExtra ? { "daily:openalex": 1 } : {}) },
        group_cursors: { "daily:arxiv": rows[count - 1].id },
      });
    }
    if (endpoint.endsWith("/papers")) return json({ items: [] });
    if (endpoint.endsWith("/file")) {
      fileRequests.push(endpoint);
      if (failKeywordPreview && endpoint === "/api/reports/k1/file") {
        failKeywordPreview = false;
        return route.fulfill({ status: 503, json: { detail: "Temporary report error" } });
      }
      return route.fulfill({ contentType: "text/html", body: "<!doctype html><html><head><title>Synthetic report</title></head><body><p>Archived synthetic report body</p></body></html>" });
    }
    return json({});
  });

  const go = (route) => page.goto(`${base}/#${route}`);
  const dropdown = page.locator('[data-scroll-select="daily:arxiv"]');
  const summary = dropdown.locator("summary");
  const options = dropdown.getByRole("listbox");
  const waitForCount = (count) => page.waitForFunction((value) => (
    document.querySelectorAll('[data-scroll-select="daily:arxiv"] [role="option"]').length === value
  ), count);
  const waitForReport = (number) => page.waitForFunction((id) => (
    document.querySelector(".report-file-info")?.textContent.includes(`Report_${id}.html`)
  ), number);
  const previous = page.getByRole("button", { name: "上一份报告" });
  const next = page.getByRole("button", { name: "下一份报告" });
  const refresh = page.locator("#reports-refresh");
  const preview = page.locator("#reports-preview");
  const archive = page.locator("#reports-directory > .section-card").first();
  const toggle = page.locator('[data-field="report_preload_enabled"]');
  const count = page.locator('[data-field="report_preload_count"]');
  const save = async () => {
    await page.locator("#save-button").click();
    await page.locator("#save-button.has-unsaved").waitFor({ state: "detached" });
  };
  const assertOtherReportLabels = async (headings) => {
    for (const [heading, reports] of headings) {
      const { type, source } = reports[0];
      const picker = page.locator(`[data-scroll-select="${type}:${source}"]`);
      const title = picker.locator("..").locator(".report-select-heading > span");
      assert.equal(await title.textContent(), heading);
      const summary = picker.locator("summary");
      assert.equal(await summary.textContent(), reports[0].label);
      const options = picker.locator("[data-report-select-option]");
      assert.equal(await options.count(), 0);
      await summary.click();
      await options.first().waitFor();
      assert.deepEqual(await options.allTextContents(), reports.map((report) => report.label));
      await summary.click();
      await options.first().waitFor({ state: "hidden" });
    }
  };
  const captureDirectory = async (name) => {
    if (!screenshotDir) return;
    const destination = path.resolve(screenshotDir);
    assert(destination.startsWith("/tmp/"), "README screenshots must stay in a disposable test directory");
    fs.mkdirSync(destination, { recursive: true });
    const viewport = page.viewportSize();
    await page.setViewportSize({ width: 1600, height: 1100 });
    await page.evaluate(() => document.fonts.ready);
    await page.mouse.move(0, 0);
    await archive.screenshot({ path: path.join(destination, name), animations: "disabled" });
    await page.setViewportSize(viewport);
  };

  try {
    await go("content/reports");
    await waitForReport("000");
    assert.equal(await page.locator("[data-report-more]").count(), 0);
    assert.equal(await page.locator(".report-group-count").first().textContent(), "225");
    assert.equal(await page.locator("#reports-directory .report-count").first().textContent(), "225 份报告");
    assert.deepEqual(directoryRequests, [{ count: 50, refresh: false }]);
    assert.deepEqual(await archive.locator(".report-directory-actions button").allInnerTexts(), ["刷新", "预览"]);
    assert.equal(await archive.getByRole("button", { name: "预览", exact: true }).count(), 1);
    assert.equal(await archive.locator(".report-picker").getByRole("button", { name: "预览", exact: true }).count(), 0);
    await captureDirectory("webui_report_directory.png");
    await assertOtherReportLabels([["补充报告 · arXiv", supplements], ["关键词趋势", keywordReports]]);

    await summary.click();
    await waitForCount(50);
    assert.deepEqual(pageOffsets, []);
    await options.evaluate((menu) => { menu.scrollTop = menu.scrollHeight; });
    await waitForCount(150);
    await options.evaluate((menu) => { menu.scrollTop = menu.scrollHeight; });
    await waitForCount(225);
    assert.deepEqual(pageOffsets, [50, 150]);
    assert.deepEqual(fileRequests, ["/api/reports/daily-0/file"], "Loading directory pages does not fetch archived HTML");
    assert.deepEqual(await dropdown.getByRole("option").evaluateAll((items) => items.map((item) => item.dataset.reportId)), rows.map((row) => row.id));
    await dropdown.getByRole("option", { name: rows[224].label }).click();
    await waitForReport("224");
    assert(await previous.isDisabled());
    const reportRequests = fileRequests.length;
    await preview.press("Enter");
    assert.equal(await page.locator("#report-preview h2:focus").count(), 1);
    await page.waitForFunction(() => {
      const top = document.querySelector("#report-preview").getBoundingClientRect().top;
      const tabsBottom = document.querySelector(".top-tabs-shell").getBoundingClientRect().bottom;
      return top >= tabsBottom - 1 && top <= tabsBottom + 16;
    });
    await waitForReport("224");
    assert.equal(fileRequests.length, reportRequests);
    await page.evaluate(() => window.scrollTo(0, 0));

    await refresh.click();
    await waitForReport("224");
    assert.deepEqual(directoryRequests.at(-1), { count: 50, refresh: true });
    assert.equal(await summary.innerText(), rows[224].label);
    assert(await previous.isDisabled());
    await next.click();
    await waitForReport("223");
    await next.click();
    await waitForReport("222");
    await page.locator("#language-button").click();
    await page.locator('html[lang="en"]').waitFor();
    await waitForReport("222");
    await page.locator("#reports-directory .report-count", { hasText: "225 reports" }).waitFor();
    assert.equal(await page.locator(".report-group-count").first().textContent(), "225");
    assert.deepEqual(await archive.locator(".report-directory-actions button").allInnerTexts(), ["Refresh", "Preview"]);
    await captureDirectory("webui_report_directory_en.png");
    await assertOtherReportLabels([["Supplement Report · arXiv", supplements], ["Keyword Trend", keywordReports]]);
    await page.locator("#language-button").click();
    await page.locator('html[lang="zh-CN"]').waitFor();
    await waitForReport("222");

    const filter = page.locator("#report-non-arxiv");
    await filter.check();
    const otherDropdown = page.locator('[data-scroll-select="daily:openalex"]');
    await otherDropdown.waitFor();
    await waitForReport("222");
    await otherDropdown.locator("summary").click();
    await otherDropdown.getByRole("option", { name: "Other source" }).click();
    await page.locator(".report-file-info", { hasText: "Other_000.html" }).waitFor();
    await filter.uncheck();
    await waitForReport("000");

    await go("configuration/advanced");
    await count.waitFor();
    assert(await toggle.isChecked());
    assert.equal(await count.inputValue(), "50");
    await count.fill("12");
    await toggle.uncheck();
    await count.waitFor({ state: "hidden" });
    await save();
    assert.equal(settings.config.report_preload_enabled, false);
    assert.equal(settings.config.report_preload_count, 12);

    await go("content/reports");
    await waitForReport("000");
    assert.deepEqual(directoryRequests.at(-1), { count: 1, refresh: false });
    await previous.click();
    await waitForReport("001");
    assert.equal(pageOffsets.at(-1), 1);
    await next.click();
    await waitForReport("000");

    await refresh.click();
    await page.waitForFunction(() => !document.querySelector('[data-scroll-select="daily:arxiv"]')?.dataset.optionsLoaded
      && !document.querySelector('#reports-directory')?.hasAttribute("aria-busy"));
    const requestCount = pageOffsets.length;
    await summary.focus();
    await summary.press("Enter");
    await waitForCount(101);
    assert.deepEqual(pageOffsets.slice(requestCount), [1]);
    await dropdown.getByRole("option", { name: rows[1].label }).press("Enter");
    await waitForReport("001");

    await go("configuration/advanced");
    await toggle.waitFor();
    assert(!(await toggle.isChecked()));
    assert(!(await count.isVisible()));
    await toggle.check();
    assert.equal(await count.inputValue(), "12");
    await save();
    await go("content/reports");
    await summary.click();
    await waitForCount(12);
    assert.deepEqual(directoryRequests.at(-1), { count: 12, refresh: false });

    await dropdown.getByRole("option", { name: rows[3].label }).click();
    await waitForReport("003");
    const pending = { arrived: deferred(), reply: deferred() };
    nextDirectoryRequest = pending;
    try {
      await filter.check();
      await pending.arrived.promise;
      assert.equal(await page.locator("#reports-directory").getAttribute("aria-busy"), "true");
      await summary.click();
      await dropdown.getByRole("option", { name: rows[4].label }).click();
      await waitForReport("004");
      await filter.uncheck();
      await page.waitForFunction(() => !document.querySelector("#reports-directory").hasAttribute("aria-busy"));
      pending.reply.resolve();
      assert(!(await filter.isChecked()));
      await waitForReport("004");
      assert.equal(await page.locator("#toast").getByText("Stale directory failure").count(), 0);
    } finally {
      pending.reply.resolve();
    }

    await page.setViewportSize({ width: 390, height: 844 });
    const [refreshBox, previewBox] = await Promise.all([refresh.boundingBox(), preview.boundingBox()]);
    assert(refreshBox.x + refreshBox.width <= previewBox.x && refreshBox.y === previewBox.y);
    assert(previewBox.x + previewBox.width <= 390);
    const keywordPicker = page.locator('[data-scroll-select="keyword_trend:keyword_trend"]');
    failKeywordPreview = true;
    await keywordPicker.locator("summary").click();
    await keywordPicker.getByRole("option", { name: keywordReports[0].label }).click();
    await page.locator("#report-preview .error-message").waitFor();
    await preview.click();
    await page.locator(".report-file-info", { hasText: keywordReports[0].name }).waitFor();
    assert.deepEqual(fileRequests.slice(-2), ["/api/reports/k1/file", "/api/reports/k1/file"]);

    emptyDirectory = true;
    await refresh.click();
    await page.locator("#reports-preview:disabled").waitFor();
    assert(await refresh.isEnabled());
    assert.equal(await page.locator("#report-preview").count(), 0);
    assert.deepEqual(pageErrors, []);
  } finally {
    await page.close();
  }
  console.log("Report archive actions work on desktop and mobile, and older selections survive refresh and pagination.");
}

async function runStartupStateChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  const pageErrors = [];
  const requests = [];
  let settingsStatus = 503;
  let statusStatus = 200;
  let authenticated = true;
  page.on("pageerror", (error) => pageErrors.push(error.message));
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    requests.push(endpoint);
    const json = (payload, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(payload) });
    if (endpoint === "/api/auth/status") return json({ enabled: true, configured: true, authenticated, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
    if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
    if (endpoint === "/api/settings") return settingsStatus === 200
      ? json({ config: {}, env: {}, secrets: {}, builtin_sources: [] })
      : json({ detail: "Settings temporarily unavailable" }, settingsStatus);
    if (endpoint === "/api/status/daily") return statusStatus === 200
      ? json({ can_start: true, is_active: false, task: { state: "idle" }, queue: { pending: 0, retry: 0 }, backfill: { pending: 0, running: 0, completed: 0, failed: 0 } })
      : json({ detail: "Session expired" }, statusStatus);
    if (endpoint === "/api/version") return json({ current_version: "5.0", latest_version: "5.0", update_available: false, checked: false });
    if (endpoint === "/api/auth/login") { authenticated = true; return json({ ok: true }); }
    return json({});
  });

  await page.goto(base);
  await page.locator("#auth-retry").waitFor({ state: "visible" });
  assert.equal(await page.locator("#setup-form").isVisible(), false, "A 503 must not offer first-run setup");
  assert.equal(await page.locator("#skip-auth-button").isVisible(), false, "A 503 must not offer disabling login");
  assert.match(await page.locator("#auth-title").textContent(), /无法加载/);

  settingsStatus = 200;
  await page.locator("#auth-retry").click();
  await page.locator("#app").waitFor({ state: "visible" });
  await page.locator("#auth").waitFor({ state: "hidden" });

  statusStatus = 401;
  await page.locator('[data-refresh-status="daily"]').click();
  await page.locator("#login-form").waitFor({ state: "visible" });
  await page.locator("#app").waitFor({ state: "hidden" });
  assert.equal(await page.evaluate(() => state.timers.size), 0, "Session expiry must clear all polling");
  assert.equal(await page.evaluate(() => state.auth.authenticated), false);
  await page.evaluate(() => {
    window.stalePollRan = false;
    scheduleRefresh("stale-poll", () => { window.stalePollRan = true; }, 10);
  });
  await page.waitForTimeout(60);
  assert.equal(await page.evaluate(() => window.stalePollRan), false, "An in-flight old request must not restart polling");
  await page.locator("#toast .toast.error").waitFor();

  statusStatus = 200;
  await page.locator("#login-username").fill("researcher");
  await page.locator("#login-password").fill("secret");
  await page.locator("#login-form button[type=submit]").click();
  await page.locator("#app").waitFor({ state: "visible" });
  assert.equal(await page.evaluate(() => state.auth.authenticated), true);

  const blockedStorage = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  blockedStorage.on("pageerror", (error) => pageErrors.push(error.message));
  await blockedStorage.addInitScript(() => {
    Object.defineProperty(window, "localStorage", { configurable: true, get() { throw new DOMException("Storage disabled", "SecurityError"); } });
  });
  await blockedStorage.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) return route.abort();
    if (!url.pathname.startsWith("/api/")) return route.continue();
    const endpoint = url.pathname;
    const json = (payload) => route.fulfill({ contentType: "application/json", body: JSON.stringify(payload) });
    if (endpoint === "/api/auth/status") return json({ enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
    if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
    if (endpoint === "/api/settings") return json({ config: {}, env: {}, secrets: {}, builtin_sources: [] });
    if (endpoint === "/api/version") return json({ current_version: "5.0", checked: false });
    return json({});
  });
  await blockedStorage.goto(base);
  await blockedStorage.locator("#app").waitFor({ state: "visible" });
  await blockedStorage.locator("#theme-button").click();
  assert.equal(await blockedStorage.locator("html").getAttribute("data-theme"), "dark");
  assert.deepEqual(pageErrors, [], "Restricted storage and startup errors must not produce uncaught exceptions");
  console.log("Startup retry, session expiry, and restricted-storage paths are safe.");
}



async function runPortraitChecks(browser, base) {
  const layouts = [
    { language: "en", hasTouch: true, isMobile: true, width: 320, height: 640 },
    { language: "zh", hasTouch: true, isMobile: true, width: 393, height: 800 },
    { language: "en", hasTouch: false, isMobile: false, width: 400, height: 850 },
  ];
  for (const { language, hasTouch, isMobile, width, height } of layouts) {
    const context = await browser.newContext({
      viewport: { width: 920, height: 540 },
      isMobile, hasTouch, reducedMotion: "reduce",
    });
    try {
      const page = await context.newPage();
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      await page.addInitScript((language) => {
        if (window === window.top) localStorage.setItem("adr-modern-language", language);
      }, language);
      await page.route("**/api/**", async (route) => {
        const url = new URL(route.request().url());
        const endpoint = url.pathname;
        const json = (body) => route.fulfill({ json: body });
        if (endpoint === "/api/auth/status") {
          return json({ enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner") });
        }
        if (endpoint === "/api/i18n") return json({ items: catalogueTranslations });
        if (endpoint === "/api/settings") return json({ config: {}, env: {}, secrets: {}, current_version: "5.0" });
        if (endpoint === "/api/logs") return json(logDirectoryFixture(logs, url.searchParams));
        if (endpoint.startsWith("/api/logs/")) {
          return serveLogFixture(route, url.searchParams, logContentFixture("INFO Fixture started\nWARN Fixture paused\n"));
        }
        if (endpoint === "/api/reports") return json({ daily: reports, trend: [], other: supplements });
        if (endpoint.endsWith("/file")) {
          return route.fulfill({
            contentType: "text/html",
            body: '<!doctype html><html><meta name="viewport" content="width=device-width, initial-scale=1"><article class="card pass"><h1>Fixture report</h1></article></html>',
          });
        }
        if (endpoint.endsWith("/papers")) return json({ items: [] });
        return json({});
      });
      const fitsScreen = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1);
      await page.goto(base + "/#system/logs");
      const log = page.locator(".log-viewer");
      const brand = page.locator("#brand-toggle");
      await log.waitFor();
      const warnFilter = page.locator('[data-log-level="WARN"]');
      await warnFilter.click();
      await page.setViewportSize({ width, height });
      await page.waitForFunction(() => document.querySelector("#brand-toggle").getAttribute("aria-expanded") === "false");
      await page.locator('.log-viewer[aria-busy="false"]').waitFor();
      assert(await fitsScreen(), "Logs must fit the portrait window");
      assert.equal(await warnFilter.getAttribute("aria-pressed"), "true");
      assert.match(await log.innerText(), /Fixture paused/);
      assert.doesNotMatch(await log.innerText(), /Fixture started/, "Log filters must survive rotation");
      await brand.click();
      await page.waitForFunction(() => {
        const navigation = document.querySelector("#group-navigation").getBoundingClientRect();
        const active = document.querySelector("#group-navigation .is-active").getBoundingClientRect();
        return active.left >= navigation.left - 1 && active.right <= navigation.right + 1;
      }, null, { timeout: 3000 });
      if (hasTouch) {
        const logAction = await page.locator("#log-copy").boundingBox();
        assert(logAction?.width >= 44 && logAction?.height >= 44, "Log actions need full-size touch targets");
      }

      await page.locator('[data-group="content"]').click();
      const report = page.locator(".report-frame");
      await page.frameLocator(".report-frame").getByText("Fixture report").waitFor();
      assert(await fitsScreen(), "Reports must fit the portrait window");
      const immersive = page.locator("#report-immersive-toggle");
      if (hasTouch) {
        const reportAction = await immersive.boundingBox();
        assert(reportAction?.width >= 44 && reportAction?.height >= 44, "Report actions need full-size touch targets");
      }
      await immersive.click();
      const frame = await report.elementHandle();
      await page.setViewportSize({ width: 920, height: 220 });
      await page.waitForFunction(() => innerWidth >= 900 && innerHeight <= 220);
      assert.equal(await immersive.getAttribute("aria-pressed"), "true");
      assert(await frame.evaluate((node) => node.isConnected), "The open report must survive rotation");
      const shortPreview = await report.evaluate((node) => {
        const panel = node.closest(".report-preview-card");
        return { frameHeight: node.clientHeight, canScroll: panel.scrollHeight > panel.clientHeight };
      });
      assert(shortPreview.frameHeight >= 130, "Immersive reading needs usable space in a short viewport");
      assert(shortPreview.canScroll, "Immersive reading tools and report should scroll in a short viewport");
      await page.setViewportSize({ width, height });
      assert.equal(await immersive.getAttribute("aria-pressed"), "true");
      await immersive.click();
      assert(await fitsScreen(), "Reports must fit after leaving immersive reading");

      await page.goto(base + "/#system/backup_sync");
      for (const { key, region, name } of [
        { key: "webdav_enabled", region: "#webdav-dependent", name: language === "en" ? "Enable WebDAV Sync" : "启用 WebDAV 同步" },
        { key: "backup_enabled", region: "#local-backup-settings", name: language === "en" ? "Enable automatic backup" : "启用自动备份" },
      ]) {
        const toggle = page.getByRole("checkbox", { name, exact: true });
        assert.equal(await toggle.getAttribute("data-field"), key);
        const layout = await toggle.evaluate((input) => {
          const header = input.closest(".section-heading");
          const heading = header.querySelector("h2").getBoundingClientRect();
          const control = input.getBoundingClientRect();
          return {
            aligned: Math.abs(heading.top + heading.height / 2 - control.top - control.height / 2) <= 1,
            rightAligned: Math.abs(header.getBoundingClientRect().right - control.right) <= 1,
            width: control.width,
            height: control.height,
          };
        });
        assert(layout.aligned && layout.rightAligned, `${name} must share its card's title row`);
        assert(layout.width >= 44 && layout.height >= 44, `${name} must have a full-size touch target`);
        const settings = page.locator(region);
        const initiallyEnabled = await toggle.isChecked();
        await toggle.press("Space");
        assert.equal(await settings.isVisible(), !initiallyEnabled, `${name} must work with the keyboard`);
        assert(await toggle.locator("xpath=ancestor::section[@data-card-id][1]").locator("[data-save-hint]").isVisible());
        assert(await page.locator("#backup-create").isVisible(), "Manual backup remains available");
        await toggle.click();
        assert.equal(await settings.isVisible(), initiallyEnabled, `${name} must work with the pointer`);
        assert(await fitsScreen(), `${name} must fit the portrait window`);
      }
      assert.deepEqual(errors, []);
    } finally {
      await context.close();
    }
  }
  console.log("Portrait layouts preserve log filters, report previews, and backup switch interactions.");
}

async function runSettingDisclosureChecks(browser, base) {
  const layouts = [
    { viewport: { width: 1280, height: 960 }, language: "zh" },
    { viewport: { width: 390, height: 840 }, language: "en" },
  ];
  const cases = [
    ["system/backup_sync", "webdav_enabled", ["#webdav-dependent"], "#backup-create"],
    ["system/backup_sync", "backup_enabled", ["#local-backup-settings"], "#backup-create"],
    ["configuration/advanced", "concurrency_enabled", ["#concurrency-settings"]],
    ["configuration/advanced", "report_preload_enabled", ["#report-preload-settings"]],
    ["configuration/advanced", "llm_request_pool_enabled", ["#llm-request-pool-settings"]],
    ["configuration/advanced", "proxy_enabled", ["#proxy-dependent"]],
    ["configuration/notifications", "notifications_enabled", ["#notification-settings", "#notification-channels"]],
    ["configuration/zotero", "zotero_keywords_enabled", ["#zotero-sync-settings", "#zotero-keyword-sync"], "#zotero-keyword-library"],
    ["configuration/data_sources", "#source-arxiv", ["#arxiv-source-settings"]],
    ["configuration/data_sources", "#extra-enabled", ["#extra-source-settings"]],
    ["configuration/keywords", "enable_reference_extraction", ["#reference-extraction-dependent"]],
    ["configuration/scoring", "enable_author_bonus", ["#author-bonus-entry-region"]],
    ["configuration/api", "#openalex-enabled", ["#openalex-dependent"]],
    ["configuration/api", "#semantic-enabled", ["#semantic-dependent"]],
    ["run/trend_tasks", "trend_generate_tldr", ["#trend-tldr-dependent"]],
    ["run/keyword_tracker", "keyword_tracker_enabled", ["#keyword-tracker-dependent", "#keyword-normalization-card"]],
    ["run/keyword_tracker", "keyword_normalization_enabled", ["#keyword-normalization-dependent"], "#keyword-normalization-card > .section-card"],
    ["run/keyword_tracker", "keyword_report_enabled", ["#keyword-report-frequency"]],
  ];
  for (const { viewport, language } of layouts) {
    const page = await browser.newPage({ viewport, reducedMotion: "reduce" });
    const errors = [];
    const config = {
      concurrency_enabled: false, concurrency_workers: 2, llm_request_pool_enabled: false,
      keyword_tracker_enabled: true, keyword_normalization_enabled: false, keyword_report_enabled: false,
      keyword_trend_default_days: 45,
      enabled_sources: [], zotero_keywords_enabled: false, zotero_auto_sync_enabled: true,
      extra_source_definitions: Array.from({ length: 21 }, (_, index) => ({
        type: "openalex_journal", code: `synthetic_journal_${index + 1}`, display_name: `Journal ${index + 1}`,
        full_name: `Synthetic Journal ${index + 1}`, issn: ["1234-5679"],
      })),
      notifications_enabled: false, notify_email_enabled: true,
      webdav_enabled: false, backup_enabled: false, trend_generate_tldr: false,
      enable_html_report: false, enable_markdown_report: false, html_report_template_v2: false,
    };
    const env = { ENABLE_OPENALEX: "true", ENABLE_SEMANTIC_SCHOLAR_TLDR: "false", SMTP_HOST: "smtp.example.test" };
    const settings = () => ({ config, env, secrets: { ZOTERO_API_KEY: true },
      builtin_sources: [{ code: "prl", display_name: "Physical Review Letters" }], current_version: "5.0" });
    const saves = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript((language) => localStorage.setItem("adr-modern-language", language), language);
    await page.route("**/api/**", (route) => {
      const request = route.request();
      const endpoint = new URL(request.url()).pathname;
      if (endpoint === "/api/auth/status") {
        return route.fulfill({ json: { enabled: true, configured: true, authenticated: true,
          username: "researcher", role: "owner", capabilities: roleCapabilities("owner") } });
      }
      if (endpoint === "/api/i18n") return route.fulfill({ json: { items: catalogueTranslations } });
      if (endpoint === "/api/settings") {
        if (request.method() === "PUT") {
          const body = request.postDataJSON();
          saves.push(body);
          Object.assign(config, body.config);
          Object.assign(env, body.env);
        }
        return route.fulfill({ json: settings() });
      }
      return route.fulfill({ json: { items: [], tasks: [], templates: [] } });
    });
    const field = (key) => page.locator(`[data-field="${key}"]`);
    const go = (route) => page.goto(`${base}/#${route}`, { waitUntil: "domcontentloaded" });
    const assertPanels = async (panels, visible) => {
      for (const selector of panels) {
        await page.locator(selector).waitFor({ state: "attached" });
        assert.equal(await page.locator(selector).isVisible(), visible, `${selector} visibility`);
      }
    };
    try {
      for (const [route, key, panels, independent] of cases) {
        await go(route);
        const toggle = key.startsWith("#") ? page.locator(key) : field(key);
        await toggle.waitFor();
        const original = await toggle.isChecked();
        await assertPanels(panels, original);
        await toggle.press("Space");
        await assertPanels(panels, !original);
        if (independent) assert(await page.locator(independent).isVisible(), independent);
        await toggle.press("Space");
        await assertPanels(panels, original);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), route);
      }

      await go("run/daily_research");
      const html = field("enable_html_report");
      const markdown = field("enable_markdown_report");
      const htmlOptions = "#daily-html-report-settings";
      const reportOptions = "#daily-report-options";
      await html.waitFor();
      await assertPanels([htmlOptions, reportOptions], false);
      await markdown.press("Space");
      await assertPanels([htmlOptions], false);
      await assertPanels([reportOptions], true);
      await html.press("Space");
      await markdown.press("Space");
      await assertPanels([htmlOptions, reportOptions], true);
      await html.press("Space");
      await assertPanels([htmlOptions, reportOptions], false);

      await go("configuration/data_sources");
      const extra = page.locator("#extra-enabled");
      await extra.press("Space");
      const customSources = page.locator(".paged-items-host");
      const sourceRows = customSources.locator(".list-row");
      await assertPageSizeControl(customSources, language, 5);
      assert.equal(await sourceRows.count(), 5);
      await customSources.locator('.page-size-control [data-page-size="10"]').click();
      await assertPageSizeControl(customSources, language, 10);
      assert.equal(await sourceRows.count(), 10);
      await customSources.locator("[data-table-next]").click();
      assert.equal(await sourceRows.first().locator("strong").innerText(), "Journal 11");
      await customSources.locator('.page-size-control [data-page-size="20"]').press("Space");
      await assertPageSizeControl(customSources, language, 20);
      assert.equal(await sourceRows.count(), 20);
      assert.equal(await sourceRows.first().locator("strong").innerText(), "Journal 1");
      assert.equal(await customSources.locator("[data-table-prev]").isDisabled(), true);
      assert.equal(await customSources.locator("[data-table-next]").isEnabled(), true);
      const sourceToRemove = sourceRows.filter({ has: page.getByText("Journal 16", { exact: true }) });
      await sourceToRemove.locator("[data-remove-custom]").click();
      assert.equal(await sourceToRemove.count(), 0);
      assert.equal(await sourceRows.last().locator("strong").innerText(), "Journal 21");
      const journalCode = page.locator("#custom-code");
      await journalCode.fill("demo_journal");
      await extra.press("Space");
      await assertPanels(["#extra-source-settings"], false);
      await extra.press("Space");
      assert.equal(await journalCode.inputValue(), "demo_journal");
      await page.locator('[data-tag-selector="extra-builtins"] summary').click();
      await page.locator('[data-tag-add="extra-builtins"][data-tag-value="prl"]').click();
      await assertPageSizeControl(customSources, language, 20);
      assert.equal(await sourceRows.count(), 20);
      await extra.press("Space");
      await assertPanels(["#extra-source-settings"], false);

      await go("configuration/notifications");
      const notifications = field("notifications_enabled");
      await notifications.check();
      await field("SMTP_HOST").fill("mail.example.test");
      await notifications.uncheck();
      assert(await page.locator('[data-card-id="notifications:通知设置"] [data-save-hint]').isVisible());

      await go("run/keyword_tracker");
      const trackerTab = page.locator('#tab-keyword_tracker[aria-selected="true"]');
      await trackerTab.waitFor();
      assert.equal(await trackerTab.innerText(), language === "en" ? "Keyword Trend Tracking" : "关键词趋势追踪");
      const customDays = field("keyword_trend_default_days_custom");
      assert.equal(await customDays.inputValue(), "45");
      await customDays.fill("52");
      assert(await customDays.locator("xpath=ancestor::section[@data-card-id][1]").locator("[data-save-hint]").isVisible());
      const normalization = field("keyword_normalization_enabled");
      assert.equal(await normalization.locator("xpath=ancestor::section[@data-card-id][1]").getAttribute("data-card-id"), "keyword_tracker:AI 归一化");
      await normalization.press("Space");
      const batchSize = field("keyword_normalization_batch_size");
      await batchSize.fill("35");
      await normalization.press("Space");
      await assertPanels(["#keyword-normalization-dependent"], false);
      await normalization.press("Space");
      assert.equal(await batchSize.inputValue(), "35");

      await go("configuration/advanced");
      const concurrency = field("concurrency_enabled");
      await concurrency.check();
      assert.equal(await field("keyword_tracker_enabled").count(), 0);
      await field("concurrency_workers").fill("4");
      await concurrency.uncheck();
      assert.equal(saves.length, 0, "Changing visibility must not save configuration");
      const save = page.locator("#save-button");
      if (!(await save.isVisible())) await page.locator("#brand-toggle").click();
      await save.click();
      await page.locator("#save-button:not(.has-unsaved)").waitFor();
      assert.equal(saves.length, 1);
      assert.equal(saves[0].config.concurrency_enabled, false);
      assert.equal(saves[0].config.concurrency_workers, 4);
      assert.equal(saves[0].config.keyword_trend_default_days, 52);
      assert.equal(saves[0].config.keyword_trend_default_days_custom, undefined);
      assert.equal(saves[0].config.keyword_normalization_enabled, true);
      assert.equal(saves[0].config.keyword_normalization_batch_size, 35);
      assert.equal(saves[0].config.notifications_enabled, false);
      assert.equal(saves[0].config.extra_sources_enabled, false);
      assert.equal(saves[0].config.extra_source_prl_selected, true);
      assert.equal(saves[0].config.extra_source_definitions.length, 20);
      assert.equal(saves[0].config.extra_source_definitions.some((source) => source.code === "synthetic_journal_16"), false);
      assert(!saves[0].config.enabled_sources.includes("prl"));
      assert.equal(saves[0].env.SMTP_HOST, "mail.example.test");
      await page.reload();
      await concurrency.waitFor();
      await assertPanels(["#concurrency-settings"], false);
      await concurrency.check();
      assert.equal(await field("concurrency_workers").inputValue(), "4");
      await go("run/keyword_tracker");
      assert.equal(await customDays.inputValue(), "52");
      const daysSelector = '[data-field="keyword_trend_default_days_ui"]';
      await setSelectValue(page, daysSelector, "30");
      await assertPanels(["#keyword-trend-custom-days"], false);
      await setSelectValue(page, daysSelector, "custom");
      await assertPanels(["#keyword-trend-custom-days"], true);
      assert.equal(await customDays.inputValue(), "52");
      await go("configuration/notifications");
      await notifications.waitFor();
      await assertPanels(["#notification-channels"], false);
      await notifications.check();
      assert.equal(await field("SMTP_HOST").inputValue(), "mail.example.test");
      await go("configuration/data_sources");
      await extra.waitFor();
      await assertPanels(["#extra-source-settings"], false);
      await extra.press("Space");
      assert(await page.locator('[data-tag-remove="extra-builtins"][data-tag-value="prl"]').isVisible());
      assert.deepEqual(errors, []);
    } finally {
      await page.close();
    }
  }
  console.log("Settings collapse immediately and retain edits across reopening and saving on desktop and mobile.");
}

async function runTrendTemplateChecks(browser, base) {
  const page = await browser.newPage({ viewport: { width: 390, height: 850 }, reducedMotion: "reduce" });
  const errors = [];
  const preset = { name: "综合分析", text: "Built-in analysis.", default: true, builtin: true };
  let templates = [preset, { name: "Evidence review", text: "Review the evidence." }];
  let config = { trend_analysis_prompt: "Keep the earlier custom prompt." };
  const writes = [];
  const starts = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const method = request.method();
    const endpoint = new URL(request.url()).pathname;
    if (endpoint === "/api/auth/status") return route.fulfill({ json: {
      enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner", capabilities: roleCapabilities("owner"),
    } });
    if (endpoint === "/api/i18n") return route.fulfill({ json: { items: catalogueTranslations } });
    if (endpoint === "/api/settings") {
      if (method === "PUT") config = { ...config, ...request.postDataJSON().config };
      return route.fulfill({ json: { config, env: {}, current_version: "5.0" } });
    }
    if (endpoint === "/api/trend/templates") {
      if (method === "PUT") {
        const body = request.postDataJSON();
        writes.push(body);
        if (body.name !== body.previous_name && templates.some((item) => item.name === body.name)) {
          return route.fulfill({ status: 400, json: { detail: "该模板名称已存在。" } });
        }
        const item = templates.find((item) => item.name === body.previous_name);
        const saved = { ...item, name: body.name, text: body.text, overridden: Boolean(item?.builtin) };
        templates = templates.filter((item) => item.name !== body.previous_name);
        if (saved.builtin) templates.unshift(saved);
        else templates.push(saved);
      }
      return route.fulfill({ json: { items: templates } });
    }
    if (endpoint === "/api/trend/templates/delete") {
      const { name } = request.postDataJSON();
      templates = templates.flatMap((item) => item.name !== name ? [item] : item.builtin ? [preset] : []);
      return route.fulfill({ json: { items: templates } });
    }
    if (endpoint === "/api/status/trend") return route.fulfill({ json: { can_start: true, task: { state: "idle" } } });
    if (endpoint === "/api/tasks/trend_research") starts.push(request.postDataJSON());
    return route.fulfill({ json: {} });
  });
  const card = (name) => page.locator(`[data-trend-template-card="${name}"]`);
  const summary = (name) => card(name).locator("summary");
  const selector = "#trend-template";
  const language = page.locator("#language-button");
  const custom = page.locator("#trend-template-text");
  try {
    await page.goto(`${base}/#run/trend_tasks`);
    await summary("").waitFor();
    const initialBounds = await Promise.all(["综合分析", "Evidence review", ""].map((name) => summary(name).boundingBox()));
    assert(initialBounds.every((bounds) => bounds.width === initialBounds[0].width && bounds.height === initialBounds[0].height));
    assert.equal(await page.locator(".trend-template-card[open]").count(), 0);
    assert.equal(await custom.inputValue(), "Keep the earlier custom prompt.");
    await summary("Evidence review").press("Enter");
    await card("Evidence review").locator("textarea").fill("Edited evidence prompt.");
    await summary("").click();
    await card("").locator('[name="name"]').fill("Evidence review");
    await card("").locator("textarea").fill("A duplicate name must preserve this draft.");
    await card("").locator('[type="submit"]').click();
    await page.getByText("该模板名称已存在。", { exact: true }).waitFor();
    if (!(await language.isVisible())) await page.locator("#brand-toggle").click();
    await language.click();
    await page.locator('html[lang="en"]').waitFor();
    await card("").locator("textarea").waitFor();
    assert.equal(await card("").locator("textarea").inputValue(), "A duplicate name must preserve this draft.");
    assert.equal(await card("Evidence review").locator("textarea").inputValue(), "Edited evidence prompt.");
    assert.equal(await card("").locator('[type="submit"]').innerText(), "Add template");
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    await card("").locator('[name="name"]').fill("New review");
    await card("").locator('[type="submit"]').click();
    await summary("New review").waitFor();
    assert.equal(await page.locator(selector).inputValue(), "", "Adding a template must leave the independent selection alone");
    assert.equal(await custom.inputValue(), "Keep the earlier custom prompt.");

    await setSelectValue(page, selector, "Evidence review");
    await card("Evidence review").locator('[name="name"]').fill("Revised review");
    await card("Evidence review").locator('[type="submit"]').click();
    await summary("Revised review").waitFor();
    assert.equal(await page.locator(selector).inputValue(), "Revised review");
    assert.deepEqual(writes.at(-1), { previous_name: "Evidence review", name: "Revised review", text: "Edited evidence prompt." });
    assert.equal(await custom.isVisible(), false);
    await page.locator("#trend-keywords").fill("metrology");
    const started = page.waitForResponse((response) => new URL(response.url()).pathname === "/api/tasks/trend_research");
    await page.locator("#trend-start").click();
    await started;
    assert.equal(starts.at(-1)?.args.analysis_prompt, "Edited evidence prompt.");

    const saveSettings = page.locator("#save-button");
    if (!(await saveSettings.isVisible())) await page.locator("#brand-toggle").click();
    await saveSettings.click();
    await page.locator("#save-button:not(.is-busy):not(.has-unsaved)").waitFor();
    await page.reload();
    await summary("Revised review").waitFor();
    assert.equal(config.trend_analysis_prompt, "Edited evidence prompt.");
    assert.equal(await page.locator(selector).inputValue(), "Revised review");
    await summary("综合分析").click();
    assert.equal(await card("综合分析").locator('[name="name"]').isEditable(), false);
    await card("综合分析").locator("textarea").fill("Local version of the built-in prompt.");
    await card("综合分析").locator('[type="submit"]').click();
    const restore = card("综合分析").getByRole("button", { name: "Restore built-in template" });
    await restore.waitFor();
    page.once("dialog", (dialog) => dialog.accept());
    await restore.click();
    await restore.waitFor({ state: "detached" });
    await summary("Revised review").click();
    page.once("dialog", (dialog) => dialog.accept());
    await card("Revised review").getByRole("button", { name: "Delete", exact: true }).click();
    await summary("Revised review").waitFor({ state: "detached" });
    assert.equal(await page.locator(selector).inputValue(), "综合分析", "Deleting the selected template falls back to the built-in default");
    assert.deepEqual(errors, []);
  } finally {
    await page.close();
  }
  console.log("Trend templates expand in equal-height cards and support adding, editing, selecting, restoring, and deleting.");
}

async function runWebDAVChecks(browser, base) {
  const destination = process.env.ADR_WEBDAV_SCREENSHOT_DIR;
  if (destination) fs.mkdirSync(destination, { recursive: true });
  for (const language of ["zh", "en"]) {
    const page = await browser.newPage({ viewport: { width: 1280, height: 1020 }, reducedMotion: "reduce" });
    try {
      await page.addInitScript((locale) => localStorage.setItem("adr-modern-language", locale), language);
      const requests = [];
      const config = {
        webdav_enabled: true,
        webdav_sync_mode: "scheduled",
        webdav_cron_schedule: "0 9 * * mon",
        webdav_sync_reports: true,
        webdav_sync_history: true,
      };
      let role = "owner";
      const details = {
        "configs/config.json": { status: "restored" },
        "data/daily_research/daily_research.db": { status: "restored" },
        "data/reports/": { status: "restored" },
        "data/keywords/": { status: "missing" },
      };
      await page.route("**/api/**", async (route) => {
        const endpoint = new URL(route.request().url()).pathname;
        const respond = (value) => route.fulfill({ json: value });
        if (endpoint === "/api/settings") {
          if (route.request().method() === "PUT") Object.assign(config, route.request().postDataJSON().config);
          return respond({ config, env: {}, secrets: {}, current_version: "5.0" });
        }
        if (endpoint === "/api/i18n") return respond({ items: catalogueTranslations });
        if (endpoint === "/api/auth/status") return respond({
          enabled: true, authenticated: true, configured: true, username: "researcher", role,
          capabilities: roleCapabilities(role),
        });
        if (endpoint === "/api/webdav") {
          const operation = route.request().postDataJSON().operation;
          requests.push(operation);
          if (operation === "upload") {
            return respond({ ok: false, result: { success: 0, total: 4, error_code: "backup_too_large" } });
          }
          return respond({ ok: true, result: { success: 3, total: 4, details } });
        }
        return respond({ items: [] });
      });
      await page.goto(`${base}/#system/backup_sync`);
      const expression = page.locator('[data-field="webdav_cron_schedule"]');
      const dailyTime = page.locator("#webdav-scheduled-time");
      const schedule = page.locator("#webdav-schedule-field");
      const saveSchedule = async (expected) => {
        const save = page.locator("#save-button");
        if (!(await save.isVisible())) await page.locator("#brand-toggle").click();
        await save.and(page.locator(".has-unsaved")).waitFor();
        const response = page.waitForResponse((reply) =>
          new URL(reply.url()).pathname === "/api/settings" && reply.request().method() === "PUT"
        );
        await save.click();
        const request = (await response).request();
        assert.equal(request.postDataJSON().config.webdav_cron_schedule, expected);
        await page.waitForFunction(() => {
          const button = document.querySelector("#save-button");
          return !button.disabled && !button.classList.contains("has-unsaved");
        });
        await page.reload();
        await schedule.waitFor();
      };
      await schedule.getByText(language === "en" ? "Cron expression" : "Cron 表达式", { exact: false }).waitFor();
      assert.equal(await expression.inputValue(), "0 9 * * mon");
      assert.equal(await dailyTime.count(), 0);

      const result = page.locator("#webdav-result");
      const download = page.locator('[data-webdav="download"]');
      await download.waitFor();
      assert.deepEqual(await page.locator("[data-webdav]").evaluateAll((buttons) =>
        buttons.map((button) => button.dataset.webdav)), ["test", "upload", "download", "download_legacy"]);
      assert.equal(await page.locator('[data-field="webdav_report_days"]').count(), 0);
      await download.click();
      await result.getByText(language === "en" ? "Restored 3 of 4 items." : "已恢复 3/4 项。", { exact: false }).waitFor();
      const legacy = page.getByRole("button", { name: language === "en" ? "Download legacy backup" : "下载旧版备份" });
      await legacy.click();
      await legacy.isEnabled();
      await page.waitForFunction(() => document.querySelector('#webdav-result').classList.contains("success"));
      assert.deepEqual(requests, ["download", "download_legacy"]);
      if (destination) {
        const card = result.locator("xpath=ancestor::section[1]");
        assert(await card.locator('[data-scope="env"]').evaluateAll((inputs) => inputs.every((input) => !input.value)));
        await card.screenshot({
          path: path.join(destination, `webdav-restore-${language}.png`), animations: "disabled",
        });
      }
      await page.locator('[data-webdav="upload"]').click();
      await result.getByText(language === "en" ? "Backup size limit exceeded" : "备份超过容量上限", { exact: false }).waitFor();
      assert.deepEqual(requests, ["download", "download_legacy", "upload"]);

      await page.setViewportSize({ width: 390, height: 844 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      const mode = page.locator('[data-field="webdav_sync_mode"]').locator("..").locator(".pretty-select-dropdown");
      await mode.locator("summary").click();
      await mode.getByRole("option", { name: language === "en" ? "Manual" : "手动", exact: true }).click();
      await schedule.waitFor({ state: "hidden" });
      await mode.locator("summary").click();
      await mode.getByRole("option", { name: language === "en" ? "Scheduled" : "定时", exact: true }).click();
      await schedule.waitFor();
      assert.equal(await expression.inputValue(), "0 9 * * mon");
      await expression.fill("0 10 * * mon");
      await saveSchedule("0 10 * * mon");
      assert.equal(await expression.inputValue(), "0 10 * * mon");
      const complex = "*/15 8-18 * jan,jun mon-fri";
      await expression.fill(complex);
      await saveSchedule(complex);
      assert.equal(await expression.inputValue(), complex);

      role = "user";
      await page.reload();
      await expression.waitFor();
      assert.equal(await expression.isEnabled(), true);
      assert.equal(await page.locator('[data-scope="env"]:enabled,[data-webdav]:enabled').count(), 0);

      await expression.fill("0 23 * * *");
      await saveSchedule("0 23 * * *");
      assert.equal(await expression.count(), 0);
      assert.equal(await dailyTime.inputValue(), "23:00");
      await schedule.getByText(language === "en" ? "Daily sync time" : "每日同步时间").waitFor();
      await dailyTime.fill("21:15");
      await saveSchedule("15 21 * * *");
      assert.equal(await dailyTime.inputValue(), "21:15");
    } finally {
      await page.close();
    }
  }
  console.log("WebDAV restore and schedule checks passed in Chinese and English.");
}

async function main() {
  const server = http.createServer(serveStatic);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  let browser;
  try {
    const reportPreviewOptions = process.env.ADR_BROWSER_REPORT_MATH_ONLY
      ? { ignoreDefaultArgs: ["--disable-popup-blocking"] }
      : {};
    browser = await chromium.launch({ headless: true, ...reportPreviewOptions });
    if (process.env.ADR_BROWSER_WEBDAV_ONLY) { await runWebDAVChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_LIST_PAGE_ONLY) { await runListPaginationChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_DRAFT_ONLY) { await runConfigurationDraftChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_REQUEST_ORDER_ONLY) { await runRequestOrderingChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_REPORT_ABORT_ONLY) { await runReportAbortChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_REPORT_PAGE_ONLY) { await runReportPaginationChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_STARTUP_ONLY) { await runStartupStateChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_REPORT_MATH_ONLY) { await runReportMathChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_REPORT_CONTROLS_ONLY) { await runReportPaperControlChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_DIAGNOSTICS_ONLY) { await runDiagnosticsTableChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_ANALYTICS_ONLY) { await runAnalyticsUnitChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_INPUT_LOG_ONLY) {
      await runInputLogFeedbackChecks(browser, base);
      await runLogInsecureClipboardChecks(browser);
      await runLargeLogViewportChecks(browser, base);
      return;
    }
    if (process.env.ADR_BROWSER_SETTINGS_ONLY) { await runSettingDisclosureChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_PORTRAIT_ONLY) { await runPortraitChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_NAVIGATION_ONLY) { await runNavigationTransitionChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_TREND_TEMPLATES_ONLY) { await runTrendTemplateChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_ROLE_ONLY) { await runAccountRoleChecks(browser, base); return; }
    if (process.env.ADR_BROWSER_PROXY_ONLY) { await runProxyScopeChecks(browser, base); return; }
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    const pageErrors = [];
    const paperRequests = [];
    const configurationExports = [];
    const subscriptionCompletions = [];
    const retryAuthorizationUrl = "https://auth.openai.com/api/accounts/authorize?state=synthetic-retry";
    let subscriptionCompletionFails = true;
    let subscriptionCompletionGate = null;
    let subscriptionAuthorizationFails = false;
    let subscriptionAuthorizationGate = null;
    let subscriptionStatusFails = false;
    let subscriptionStatusGate = null;
    const subscriptionStatusRequests = [];
    let smokeAuthEnabled = false;
    let zoteroErrorMode = false;
    let zoteroLibraryFixture = "multiple";
    let zoteroScreenshotFixture = false;
    let zoteroKeyConfigured = false;
    let currentConfig = {
      notifications_enabled: true,
      zotero_library_kind: "user", zotero_library_id: "123", zotero_collection_keys: ["ROOT0001"], zotero_save_collection_key: "",
      zotero_keywords_enabled: true, zotero_auto_sync_enabled: false, zotero_sync_frequency: "weekly", zotero_max_terms_per_item: 12,
      use_manual_keyword_library: true, use_reference_keyword_library: true, use_zotero_keyword_library: true,
      primary_keywords: ["quantum sensing"],
      daily_max_papers_per_run: 5,
      pdf_parser_mode: "mineru",
      llm_workspace: {
        version: 1,
        api_providers: [
          { id: "api_openai", name: "OpenAI", base_url: "https://api.openai.com/v1", models: ["gpt-4o-mini", "gpt-4o", "shared/Model:v1"] },
          { id: "api_gateway", name: "Research Gateway", base_url: "https://llm.example.test/v1", models: ["research/model.v1", "shared/Model:v1"] },
        ],
        subscription_models: { c1: ["gpt6luna"], c2: ["gpt-5.5-mini"] },
        roles: {
          cheap: { auth_mode: "api_key", provider_id: "api_openai", model: "gpt-4o-mini" },
          smart: { auth_mode: "api_key", provider_id: "api_gateway", model: "research/model.v1" },
        },
      },
    };
    const currentEnv = {
      CHEAP_LLM__BASE_URL: "https://api.openai.com/v1", SMART_LLM__BASE_URL: "https://llm.example.test/v1",
      CHEAP_LLM__TEMPERATURE: "", SMART_LLM__TEMPERATURE: "",
      CHEAP_LLM__PARAMETER_MODE: "", SMART_LLM__PARAMETER_MODE: "",
      CHEAP_LLM__REASONING_EFFORT: "", SMART_LLM__REASONING_EFFORT: "",
    };
    const configuredLlmSecrets = { LLM_PROVIDER_API_OPENAI__API_KEY: true, LLM_PROVIDER_API_GATEWAY__API_KEY: true };
    const settingsSaves = [];
    let settingsSaveGate = null;
    const holdNextSettingsSave = () => {
      settingsSaveGate = { started: deferred(), release: deferred() };
      return settingsSaveGate;
    };
    const zoteroConnectionTests = [];
    const llmConnectionTests = [];
    let llmConnectionGate = null;
    let llmConnectionError = false;
    const providerModelRequests = [];
    const subscriptionModelRequests = [];
    let providerModelGate = null;
    let providerModelError = false;
    let subscriptionModelGate = null;
    let subscriptionModelError = false;
    const holdProviderModels = (models) => (providerModelGate = { started: deferred(), release: deferred(), models });
    const holdSubscriptionModels = (models) => (subscriptionModelGate = { started: deferred(), release: deferred(), models });
    const trendStarts = [];
    let trendStatus = { can_start: true, is_active: false, task: { state: "idle", label: "趋势研究" } };
    const dailyStarts = [];
    let dailyStatus = { can_start: true, is_active: false, task: { state: "idle", label: "每日研究" }, queue: { pending: 0, retry: 0 } };
    let pastStatus = {
      can_start: true, is_active: false, task: { state: "idle", label: "过去日报" },
      backfill: { pending: 1, running: 0, completed: 2, failed: 0, next_date: "2026-09-25" },
    };
    const historyStarts = [];
    const historyRows = [];
    let historySources = { nature: 3, arxiv: 12, openalex: 4, international_journal_of_quantum_information: 1 };
    let failHistoryStart = false;
    const subscriptionAuthorizations = [];
    const subscriptionSelections = [];
    const subscriptionDisconnections = [];
    const subscriptionProviders = { openai_siwc: { label: 'ChatGPT', implemented: true } };
    let authorizationPageOpened = false;
    const subscriptionAccounts = [
      { provider: 'openai_siwc', client_id: "c1", label: "Research account", registration_label: "Work", connected: true, authorized: true, active: true },
      { provider: 'openai_siwc', client_id: "c2", label: "Backup account", registration_label: "Backup", connected: true, authorized: true, active: false },
    ];
    const zoteroSavedPapers = [];
    const zoteroMetadataRequests = { libraries: [], collections: [] };
    const zoteroKeywordSyncRequests = [];
    const zoteroKeywordLibraryRequests = [];
    const keywordSourceAvailability = {
      manual: { available: true, items: 2, terms: 0 },
      reference: { available: true, items: 1, terms: 2 },
      zotero: { available: true, items: 2, terms: 4 },
    };
    let zoteroKeywordSyncStatus = { state: "idle" };
    page.on("pageerror", (error) => pageErrors.push(error.message));
    await page.context().route("**/api/**", async (route) => {
      const url = new URL(route.request().url());
      const endpoint = url.pathname;
      if (url.hostname === "auth.openai.com") {
        authorizationPageOpened = true;
        await route.fulfill({ status: 200, contentType: "text/html", body: "<title>OAuth fixture</title>" });
        return;
      }
      let payload;
      if (endpoint === "/api/auth/status") payload = { enabled: smokeAuthEnabled, authenticated: true, configured: smokeAuthEnabled, username: "smoke", role: "owner", capabilities: { ...roleCapabilities("owner"), download_config: smokeAuthEnabled } };
      else if (endpoint === "/api/backups") payload = { items: [] };
      else if (endpoint === "/api/configuration/export") {
        const submitted = route.request().postDataJSON();
        configurationExports.push({ method: route.request().method(), url: route.request().url(), ...submitted });
        if (submitted?.username !== "smoke" || submitted?.password !== "synthetic-export-password") {
          await route.fulfill({ status: 403, contentType: "application/json", body: JSON.stringify({ detail: "当前登录账户的用户名或密码不正确。" }) });
        } else {
          await route.fulfill({ status: 200, contentType: "application/zip", body: Buffer.from("UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA==", "base64") });
        }
        return;
      }
      else if (endpoint === "/api/accounts") payload = {
        enabled: true,
        is_owner: true, role: "owner", capabilities: roleCapabilities("owner"),
        items: ["owner", "alpha", "beta", "gamma", "delta", "epsilon"].map((name, index) => ({
          username: index === 1 ? "research-admin-with-a-long-name@example.test" : `${name}@example.test`,
          role: index === 0 ? "管理员" : "高级用户",
          role_code: index === 0 ? "owner" : "advanced",
          is_owner: index === 0,
          current: index === 0,
        })),
      };
      else if (endpoint === "/api/analytics") {
        const seriesRow = (bucket, index) => ({
          bucket, prompt: 1200 + index * 170, cached_prompt: 800 + index * 110,
          completion: 320 + index * 45, total: 2320 + index * 325, runs: 1,
        });
        payload = {
          available: true,
          summary: { prompt: 123456, cached_prompt: 234567, completion: 34567, total: 392390, runs: 12 },
          window: { start: "2026-11-01T00:00:00", end: "2026-11-08T00:00:00", bucket: "day" },
          series: Array.from({ length: 7 }, (_, index) => seriesRow(`2026-11-0${index + 1}`, index)),
          models: ["gpt-5.5", "gpt-5.5-mini", "research-model-with-a-long-name", "gpt-5.1", "gpt-5", "gpt-4.1"].map((model, index) => ({
            model, prompt: 10000 + index * 700, cached_prompt: 8000 + index * 500,
            completion: 1500 + index * 90, total: 19500 + index * 1290,
          })),
          heatmap_daily: [{ date: "2026-11-05", prompt: 1200, cached_prompt: 800, completion: 320, total: 2320, runs: 1 }],
        };
        if (url.searchParams.get("range") === "24h") {
          payload.window = { start: "2026-11-06T00:00:00", end: "2026-11-07T00:00:00", bucket: "hour" };
          payload.series = Array.from({ length: 24 }, (_, index) => seriesRow(`2026-11-06T${String(index).padStart(2, "0")}`, index));
        } else if (url.searchParams.get("range") === "1y") {
          payload.window = { start: "2026-01-01T00:00:00", end: "2027-01-01T00:00:00", bucket: "day" };
          payload.series = Array.from({ length: 12 }, (_, index) => seriesRow(`2026-${String(index + 1).padStart(2, "0")}-01`, index));
        }
      }
      else if (endpoint === "/api/favorites") {
        const offset = Number(url.searchParams.get("offset") || 0);
        const limit = Number(url.searchParams.get("limit") || 5);
        const liked = [
          "Activating entanglement and EPR steering from continuous-variable resources using witness-based measures",
          "Third-Order Local Randomized Measurements for Finite-size Entanglement Certification",
          "Absolute Schmidt number: characterization, detection and resource-theoretic quantification",
          "Harnessing nonconvex quantum correlations of entangled qubits",
          "Factorized Boolean representations for efficient quantum synthesis",
          "A compact research paper with a deliberately extended title for responsive table verification",
        ].map((title, index) => ({
          title, updated_at: `2026-11-0${6 - Math.floor(index / 3)}T12:00:00Z`,
          source: index === 3 ? "prl" : "arxiv", paper_id: index === 3 ? "https://doi.org/10.1103/85vr-bgys" : `2611.0000${index + 1}v1`,
          url: index === 3 ? "https://doi.org/10.1103/85vr-bgys" : `https://arxiv.org/abs/2611.0000${index + 1}`,
        }));
        payload = {
          available: true, counts: { like: liked.length, dislike: 1 },
          liked: liked.slice(offset, offset + limit), liked_total: liked.length, liked_offset: offset, liked_limit: limit,
          authors: [{ name: "Alice Smith", count: 4 }],
          keywords: [{ keyword: "quantum sensing", count: 5 }],
        };
      }
      else if (endpoint === "/api/settings") {
        if (route.request().method() === "PUT") {
          const submitted = route.request().postDataJSON();
          settingsSaves.push(submitted);
          if (submitted.env.ZOTERO_API_KEY) zoteroKeyConfigured = true;
          Object.entries(submitted.env).forEach(([key, value]) => {
            if (key.startsWith("LLM_PROVIDER_") && key.endsWith("__API_KEY")) configuredLlmSecrets[key] = Boolean(value);
            else if (!key.endsWith("API_KEY")) currentEnv[key] = value;
          });
          currentConfig = { ...currentConfig, ...submitted.config };
          const gate = settingsSaveGate;
          settingsSaveGate = null;
          if (gate) {
            gate.started.resolve();
            await gate.release.promise;
          }
        }
        payload = {
          config: currentConfig,
          env: currentEnv,
          secrets: { ZOTERO_API_KEY: zoteroKeyConfigured, CHEAP_LLM__API_KEY: true, ...configuredLlmSecrets },
          builtin_sources: [], current_version: "5.0",
        };
      }
      else if (endpoint === "/api/version") payload = { current_version: "5.0", latest_version: "5.0", update_available: false, checked: false };
      else if (endpoint === "/api/subscriptions/status") {
        subscriptionStatusRequests.push(route.request().method());
        const gate = subscriptionStatusGate; subscriptionStatusGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; }
        if (subscriptionStatusFails) {
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Synthetic subscription status unavailable" }) }); return;
        }
        payload = { providers: subscriptionProviders, accounts: subscriptionAccounts, active: subscriptionAccounts.find((account) => account.active), local_browser_login_available: false };
      }
      else if (endpoint === "/api/subscriptions/select") {
        const submitted = route.request().postDataJSON();
        subscriptionSelections.push(submitted);
        subscriptionAccounts.forEach((account) => { account.active = account.client_id === submitted.client_id; });
        payload = { ok: true };
      }
      else if (endpoint === "/api/subscriptions/disconnect") {
        const submitted = route.request().postDataJSON();
        subscriptionDisconnections.push(submitted);
        const account = subscriptionAccounts.find((account) => account.client_id === submitted.client_id);
        assert(account, 'A card must identify the account it disconnects');
        account.connected = false;
        payload = { remote_revoked: true };
      }
      else if (endpoint === "/api/subscriptions/models") {
        const clientId = url.searchParams.get("client_id");
        subscriptionModelRequests.push(clientId);
        const gate = subscriptionModelGate; subscriptionModelGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; }
        if (subscriptionModelError) {
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Synthetic catalogue unavailable" }) }); return;
        }
        payload = { client_id: clientId, models: gate?.models || (clientId === "c1"
          ? [{ slug: "gpt6luna", display_name: "Research model" }, { slug: "gpt-5.5", display_name: "GPT-5.5" }, { slug: "vendor/sub-alias", display_name: "Subscription alias" }]
          : [{ slug: "gpt-5.5-mini", display_name: "GPT-5.5 mini" }]) };
      }
      else if (endpoint === "/api/llm/providers/models") {
        const submitted = route.request().postDataJSON(); providerModelRequests.push(submitted);
        const gate = providerModelGate; providerModelGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; }
        if (providerModelError) {
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: typeof providerModelError === "string" ? providerModelError : "Synthetic catalogue unavailable" }) }); return;
        }
        payload = { models: gate?.models || [{ id: "research/model.v1", display_name: "Research model" }, { id: "vendor/model-alias", display_name: "Model alias" }, ...Array.from({ length: 90 }, (_, index) => ({ id: `catalogue/model-${index}`, display_name: `Model ${index}` }))] };
      }
      else if (endpoint === "/api/subscriptions/authorize/start") {
        subscriptionAuthorizations.push(route.request().postDataJSON());
        const gate = subscriptionAuthorizationGate; subscriptionAuthorizationGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; }
        if (subscriptionAuthorizationFails) {
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Synthetic authorization unavailable" }) }); return;
        }
        payload = { authorization_url: "https://auth.openai.com/api/accounts/authorize?state=synthetic", callback_mode: "manual", expires_in: 300 };
      }
      else if (endpoint === "/api/subscriptions/authorize/complete") {
        subscriptionCompletions.push(route.request().postDataJSON());
        const gate = subscriptionCompletionGate; subscriptionCompletionGate = null;
        if (gate) { gate.started.resolve(); await gate.release.promise; }
        if (subscriptionCompletionFails) {
          await route.fulfill({ status: 400, json: {
            detail: "OpenAI 拒绝了本次登录的一次性授权码。",
            attempt_finished: true,
            retry_authorization_url: retryAuthorizationUrl,
          } });
          return;
        }
        payload = { ok: true };
      }
      else if (["/api/connections/cheap_llm", "/api/connections/smart_llm"].includes(endpoint)) {
        const submitted = route.request().postDataJSON();
        llmConnectionTests.push(submitted);
        if (llmConnectionGate) await llmConnectionGate;
        payload = llmConnectionError
          ? { ok: false, message: "ChatGPT subscription usage service is temporarily unavailable." }
          : { ok: true, message: submitted.auth_mode === "subscription"
            ? "ChatGPT subscription inference check completed successfully."
            : `Inference check completed successfully. Model: ${submitted.model}` };
      }
      else if (endpoint === "/api/i18n") payload = { items: llmTranslations };
      else if (endpoint === "/api/status/daily") payload = dailyStatus;
      else if (endpoint === "/api/tasks/daily_research") {
        dailyStarts.push(route.request().postDataJSON());
        dailyStatus = {
          can_start: false, is_active: true, can_stop: true, stop_kind: "daily",
          task: { state: "running", label: "每日研究", phase: "扫描数据源", current: 0, total: 10,
            started_at: "2026-11-08T08:00:00Z", counters: { registered: 10, scored: 0, analyzed: 0, completed: 0, failed: 0 } },
          queue: { pending: 2, retry: 0 },
          relevant_locks: [{ name: "daily_research.lock", pid: 5317 }],
          live_log: { name: "daily_research_demo.log", content: "INFO | Scanning sources", truncated: true },
        };
        payload = { queued: true, mode: "daily_research" };
      }
      else if (endpoint === "/api/status/trend") payload = trendStatus;
      else if (endpoint === "/api/trend/templates") payload = { items: [] };
      else if (endpoint === "/api/tasks/trend_research") {
        trendStarts.push(route.request().postDataJSON());
        trendStatus = { can_start: false, is_active: true, task: { state: "running", label: "趋势研究" } };
        payload = { queued: true, mode: "trend_research" };
      }
      else if (endpoint === "/api/status/past") payload = pastStatus;
      else if (endpoint === "/api/history") payload = {
        status: { is_active: false }, tasks: historyRows,
        last_import: {
          reports_scanned: 18, cards_found: 21, cards_selected: 20, delivered_ledger_rows: 20,
          backlog_queued: 0, missing_cards: 0, missing_tldr: 2, missing_translation: 1,
          missing_analysis: 3, full_repair_enabled: true, finished_at: "2026-09-26T12:00:00Z",
          source_breakdown: historySources,
        },
      };
      else if (endpoint === "/api/tasks/history_maintenance") {
        const request = route.request();
        const args = request.postDataJSON().args;
        const requestId = "composed-history";
        historyStarts.push({ method: request.method(), args });
        if (failHistoryStart) {
          await route.fulfill({ status: 503, json: { detail: "Synthetic history task unavailable" } });
          return;
        }
        historyRows.push({
          request_id: requestId, mode: "history_maintenance", state: "queued",
          created_at: "2026-11-08T09:30:00Z", args,
          steps: args.steps.map((key) => ({ key, state: "pending" })),
        });
        payload = { queued: true, mode: "history_maintenance", request_id: requestId };
      }
      else if (endpoint === "/api/connections/zotero") {
        zoteroConnectionTests.push(route.request().postDataJSON());
        payload = { ok: true, message: "Zotero 连接正常。" };
      }
      else if (endpoint === "/api/zotero/libraries") {
        zoteroMetadataRequests.libraries.push(Object.fromEntries(url.searchParams));
        payload = { items: zoteroLibraryFixture === "single"
          ? [{ kind: "user", id: "123", name: "My Library", can_write: false }]
          : [{ kind: "user", id: "123", name: "My Library", can_write: false }, { kind: "group", id: "7", name: "Research Group", can_write: true }] };
      }
      else if (endpoint === "/api/keyword-library/status") payload = keywordSourceAvailability;
      else if (endpoint === "/api/zotero/keyword-library") {
        zoteroKeywordLibraryRequests.push(url.searchParams.toString());
        if (url.searchParams.get("q") === "slow") await new Promise((resolve) => setTimeout(resolve, 120));
        const authorOnly = url.searchParams.get("term_type") === "author";
        const query = url.searchParams.get("q") || "";
        const page = Number(url.searchParams.get("page") || 1);
        const pageSize = Number(url.searchParams.get("page_size") || 50);
        const row = (term, termType, itemKey, itemTitle, weight) => ({ term, term_type: termType, weight, items: 1, observed_at: "2026-09-26T12:00:00Z", source: "zotero", scope_key: "user:123:ROOT0001", item_key: itemKey, item_title: itemTitle });
        const library = [
          row("quantum sensing", "keyword", "item:FIXTURE01", "Compact quantum sensors for low-field measurements", 0.9),
          row("adaptive beamforming", "keyword", "item:FIXTURE02", "Adaptive beamforming in compact arrays", 0.82),
          row("Alice Smith", "author", "item:FIXTURE03", "Laboratory methods for quantum devices", 0.88),
          row("spectral estimation", "keyword", "item:FIXTURE04", "Spectral estimation for low-power sensors", 0.76),
          row("coherent detection", "keyword", "item:FIXTURE08", "Coherent detection with compact receivers", 0.81),
          row("quantum measurement", "keyword", "item:FIXTURE06", "Quantum measurement in compact systems", 0.86),
          row("sensor fusion", "keyword", "item:FIXTURE09", "Sensor fusion for distributed measurements", 0.79),
          row("photon counting", "keyword", "item:FIXTURE10", "Photon-counting methods in field sensors", 0.72),
          row("noise resilience", "keyword", "item:FIXTURE11", "Noise-resilient quantum metrology", 0.8),
          row("interferometry", "keyword", "item:FIXTURE12", "Interferometry for portable measurement systems", 0.84),
          row("sparse reconstruction", "keyword", "item:FIXTURE13", "Sparse reconstruction from sensor arrays", 0.7),
          ...Array.from({ length: 10 }, (_, index) => row(`Fixture keyword ${index + 1}`, "keyword", `item:KEYWORD${index + 1}`, `Synthetic Paper ${index + 1}`, 0.7)),
        ];
        let matches = library;
        if (query === "slow") matches = [row("stale response", "keyword", "item:FIXTURE07", "A deliberately delayed search result", 0.4)];
        else if (query) matches = [authorOnly ? library[2] : row("Alice Chen", "keyword", "item:FIXTURE05", "Recent work from Alice Chen's group", 0.84)];
        const items = matches.slice((page - 1) * pageSize, page * pageSize);
        payload = { items, total: matches.length, page, page_size: pageSize, pages: Math.max(1, Math.ceil(matches.length / pageSize)) };
      }
      else if (endpoint === "/api/zotero/sync/status") payload = zoteroKeywordSyncStatus;
      else if (endpoint === "/api/tasks/zotero_keyword_sync") {
        zoteroKeywordSyncRequests.push(route.request().postDataJSON());
        zoteroKeywordSyncStatus = { state: "running", request_id: "zks1", created_at: "2026-09-26T12:00:00Z", started_at: "2026-09-26T12:00:01Z", updated_at: "2026-09-26T12:00:03Z", error_summary: null, progress: { phase: "extract", collections: 1, papers_total: 2, papers_reextracted: 0, papers_reused: 1, terms_total: 0 }, result_summary: "已复用 1 篇文献，重新提取 0/1 篇文献" };
        payload = { queued: true, request_id: "zks1", mode: "zotero_keyword_sync" };
      }
      else if (endpoint === "/api/zotero/collections") {
        zoteroMetadataRequests.collections.push(Object.fromEntries(url.searchParams));
        if (zoteroErrorMode) {
          await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Zotero 返回 HTTP 503，请稍后重试。" }) });
          return;
        }
        const groupLibrary = url.searchParams.get("kind") === "group";
        payload = { items: groupLibrary
          ? [{ key: "GROUP001", name: "Group Reading", parent: "" }, { key: "GROUP002", name: "Group Theory", parent: "GROUP001" }]
          : zoteroScreenshotFixture
            ? [
                { key: "ROOT0001", name: "Reading", parent: "" },
                { key: "CHILD001", name: "Theory", parent: "ROOT0001" },
                { key: "CHILD002", name: "Methods", parent: "ROOT0001" },
              ]
            : [
              { key: "ROOT0001", name: "Reading", parent: "" },
              { key: "CHILD001", name: "Theory", parent: "ROOT0001" },
              { key: "GRAND001", name: "Methods", parent: "CHILD001" },
              { key: "ORPHAN01", name: "Orphan collection", parent: "MISSING01" },
              { key: "CYCLE001", name: "Cycle A", parent: "CYCLE002" },
              { key: "CYCLE002", name: "Cycle B", parent: "CYCLE001" },
            ] };
      }
      else if (endpoint === "/api/zotero/save-report-paper") {
        zoteroSavedPapers.push(route.request().postDataJSON());
        payload = { ok: true, item_key: "ZOTERO01", duplicate: false, collection_key: "ROOT0001", collection_name: "Reading", pdf_attached: true, pdf_message: "" };
      }
      else if (endpoint === "/api/papers") {
        paperRequests.push(url.searchParams.toString());
        payload = { available: true, sources: ["arxiv"], total: url.searchParams.has("query") || url.searchParams.has("min_score") ? 1 : 0,
          items: url.searchParams.has("query") || url.searchParams.has("min_score") ? [{ entity_id: "p1", paper_id: "p1", source: "arxiv", sources: ["arxiv"], title: "Unscored fixture paper", total_score: null, is_qualified: null, authors: [], variants: [] }] : [] };
        if (url.searchParams.get("query") === "status-fixtures") {
          payload.total = 3;
          payload.items = [
            { paper_id: "qualified", source: "arxiv", title: "Qualified fixture paper", total_score: 8, is_qualified: true, preference: "like" },
            { paper_id: "rejected", source: "arxiv", title: "Rejected fixture paper", total_score: 2, is_qualified: false, preference: "dislike" },
            { paper_id: "unscored", source: "arxiv", title: "Unscored fixture paper", total_score: null, is_qualified: null },
          ];
        }
      } else if (endpoint === "/api/reports") payload = { daily: reports, trend: [], other: supplements };
      else if (/^\/api\/reports\/[rs][12]\/papers$/.test(endpoint)) payload = { items: [{ source: "arxiv", paper_id: "2609.00001", title: "Low-field calibration for compact quantum sensors", preference: "none" }] };
      else if (/^\/api\/reports\/[rs][12]\/file$/.test(endpoint)) {
        await route.fulfill({ status: 200, contentType: "text/html", body: '<!doctype html><html><head><meta charset="utf-8"><style>body{margin:20px;background:#f8fafc;font:16px/1.5 system-ui,sans-serif;color:#253248}.card.pass{max-width:880px;margin:18px auto;padding:18px 22px;border:1px solid #d8e2ec;border-radius:14px;background:#fff}.field{min-height:105px;padding:12px 0 0 16px;border-left:3px solid #4c8567}.fixture-paper h3{margin:0 0 7px;font-size:20px}.fixture-paper p{margin:0 0 7px;color:#526176}.fixture-paper small{color:#718096}</style></head><body><div class="card pass"><div class="field"><div class="fixture-paper"><h3>Low-field calibration for compact quantum sensors</h3><p>We evaluate a compact sensor with simulated low-field measurements.</p><small>arXiv · 2609.00001</small></div></div></div></body></html>' });
        return;
      } else if (endpoint === "/api/logs") payload = logDirectoryFixture(logs, url.searchParams);
      else if (/^\/api\/logs\/l[12]$/.test(endpoint)) return serveLogFixture(route, url.searchParams, logContentFixture("Fixture log"));
      else throw new Error(`Unexpected browser smoke request: ${endpoint}`);
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload) });
    });

    const assertNoEmoji = async (selector = "#page-root") => {
      const text = await page.locator(selector).innerText();
      assert(!/\p{Extended_Pictographic}/u.test(text), `${selector} contains emoji: ${text}`);
    };
    const assertReadableChart = async () => {
      const chart = await page.locator(".trend-chart").evaluate((element) => {
        const bounds = element.getBoundingClientRect();
        const labels = Array.from(element.querySelectorAll(".trend-legend span, .trend-y-labels span, .trend-labels span"))
          .filter((label) => label.getClientRects().length && getComputedStyle(label).display !== "none")
          .map((label) => {
            const rect = label.getBoundingClientRect();
            return { text: label.textContent, font: parseFloat(getComputedStyle(label).fontSize), height: rect.height, left: rect.left, right: rect.right };
          });
        const dates = Array.from(element.querySelectorAll(".trend-labels span"))
          .filter((label) => getComputedStyle(label).display !== "none")
          .map((label) => label.getBoundingClientRect());
        return {
          labels, left: bounds.left, right: bounds.right,
          datesOverlap: dates.some((rect, index) => index > 0 && rect.left < dates[index - 1].right),
        };
      });
      assert(chart.labels.length >= 10);
      for (const label of chart.labels) {
        assert(label.font >= 12 && label.height >= 11.5, `Chart text is too small: ${JSON.stringify(label)}`);
        assert(label.left >= chart.left - 1 && label.right <= chart.right + 1, `Chart label is clipped: ${JSON.stringify(label)}`);
      }
      assert.equal(chart.datesOverlap, false);
    };

    await page.goto(`${base}/#content/paper_search`);
    await page.locator("#search-score").waitFor();
    await assertNoEmoji();
    assert.equal(await page.locator("#search-score").getAttribute("min"), null);
    await page.locator("#search-score").fill("0");
    await page.locator("#search-run").click();
    await page.locator(".score-pill").waitFor();
    assert.equal((await page.locator(".score-pill").textContent()).trim(), "—");
    assert(paperRequests.some((query) => new URLSearchParams(query).get("min_score") === "0"));
    await page.locator("#search-query").fill("status-fixtures");
    await page.locator("#search-run").click();
    await page.waitForFunction(() => document.querySelectorAll(".paper-card").length === 3);
    assert.deepEqual(await page.locator(".paper-status").allTextContents(), ["已通过", "已收藏", "未通过", "不喜欢", "未评分"]);
    await assertNoEmoji();
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.querySelector(".paper-status")?.textContent === "Qualified");
    assert.deepEqual(await page.locator(".paper-status").allTextContents(), ["Qualified", "Favorited", "Not qualified", "Disliked", "Unscored"]);
    await page.locator("#theme-button").click();
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    assert.equal(await page.locator(".paper-status:visible").count(), 5);
    await assertNoEmoji();
    await page.setViewportSize({ width: 1280, height: 900 });
    await page.locator("#theme-button").click();
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.querySelector(".paper-status")?.textContent === "已通过");
    assert.equal(await page.locator(".group-icon svg").count(), 4);
    assert.equal(await page.locator(".page-header .eyebrow").count(), 0);
    assert(!/\p{Extended_Pictographic}/u.test(await page.locator("#top-tabs").innerText()));
    assert(!/\p{Extended_Pictographic}/u.test((await page.locator(".section-heading h2").allInnerTexts()).join(" ")));
    assert.equal(await page.locator(".page-header").evaluate((element) => getComputedStyle(element).animationName), "none");
    assert.equal(await page.locator("#page-root > .section-card").first().evaluate((element) => getComputedStyle(element).contentVisibility), "visible");

    await recordPageAnimations(page);
    await page.goto(`${base}/#run/daily_research`);
    await page.locator("#daily-status-content").waitFor();
    await page.waitForFunction(() => window.__pageAnimations.some((animation) => animation.id === "page-root"));
    const pageAnimations = await page.evaluate(() => window.__pageAnimations.filter((animation) => animation.id === "page-root"));
    assert.equal(pageAnimations.length, 1, "A page navigation should animate its shell once");
    assert.equal(pageAnimations[0].duration, 150, "Page entrance motion should remain brief");
    assert(pageAnimations[0].keyframes.every((frame) => "opacity" in frame && !("transform" in frame)), "Page entrance must not shift content vertically");
    assert.equal(await page.locator('.page-header [data-start-task="daily_research"]').count(), 1);
    assert.equal(await page.locator("#page-root > .section-card").first().locator("#daily-status-content").count(), 1);
    assert(!(await page.locator(".section-heading h2").allTextContents()).includes("每日研究"));
    assert.equal(await page.locator('[data-field="daily_max_papers_per_run"]').inputValue(), "5");
    await page.evaluate(() => {
      window.dailyHeader = document.querySelector(".page-header");
      window.dailyLimit = document.querySelector('[data-field="daily_max_papers_per_run"]');
    });
    await page.locator('[data-start-task="daily_research"]').click();
    await page.waitForFunction(() => document.querySelector('[data-start-task="daily_research"]').disabled);
    assert.deepEqual(dailyStarts, [{ args: {} }]);
    assert.equal(await page.locator("#daily-launch .hint-text").count(), 0);
    await page.locator("#daily-status-content .status-line", { hasText: "扫描数据源" }).waitFor();
    const dailyCard = page.locator("#daily-status-content");
    const liveLog = dailyCard.locator(".live-log");
    const runLocks = dailyCard.locator(".task-phase-details .task-lock-inline");
    assert.equal(await dailyCard.getByRole("progressbar").getAttribute("value"), "0");
    assert.equal(await dailyCard.locator(".status-dot.running").count(), 1);
    assert.equal(await dailyCard.getByRole("button", { name: "停止当前任务" }).getAttribute("data-stop-task"), "daily");
    assert.equal((await liveLog.locator("summary").innerText()).replace(/\s+/g, " ").trim(), "日志预览 daily_research_demo.log");
    assert.equal((await runLocks.innerText()).trim(), "PID 5317");
    assert.equal(await runLocks.getAttribute("title"), "运行锁 · daily_research.lock (PID 5317)");
    assert.equal(await dailyCard.locator("details").count(), 1);
    assert.equal(await liveLog.locator("pre").isVisible(), false);
    await liveLog.locator("summary").press("Enter");
    await liveLog.locator("pre").waitFor();
    dailyStatus = { ...dailyStatus, task: { ...dailyStatus.task, current: 1 },
      live_log: { ...dailyStatus.live_log, content: "INFO | First paper scanned" } };
    await dailyCard.evaluate((card) => {
      card.querySelector("[data-refresh-status]").click();
      card.querySelector(".live-log pre").focus();
    });
    await liveLog.locator("pre", { hasText: "First paper scanned" }).waitFor();
    assert.equal(await liveLog.locator("pre").evaluate((element) => element === document.activeElement), true);
    assert.equal(await runLocks.isVisible(), true);
    assert.equal(await dailyCard.getByRole("progressbar").getAttribute("value"), "1");
    await liveLog.locator("summary").press("Enter");
    dailyStatus.task.current = 2;
    dailyStatus.active_locks = [...dailyStatus.relevant_locks, { name: "trend_research.lock", pid: 5318 }];
    await dailyCard.getByRole("button", { name: "刷新状态" }).click();
    await dailyCard.locator('progress[value="2"]').waitFor();
    assert.equal(await liveLog.locator("pre").isVisible(), false);
    assert.equal((await runLocks.innerText()).trim(), "PID 5317, 5318");
    assert.deepEqual(await page.locator("#daily-queue-content .metric-card strong").allTextContents(), ["2", "0"]);
    assert.equal(await page.evaluate(() => window.dailyHeader === document.querySelector(".page-header")
      && window.dailyLimit === document.querySelector('[data-field="daily_max_papers_per_run"]')), true);
    assert.equal(await page.evaluate(() => window.__pageAnimations.filter((animation) => animation.id === "page-root").length), 1, "Local status updates must not repeat page entrance motion");
    await page.setViewportSize({ width: 280, height: 960 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    await page.setViewportSize({ width: 1280, height: 900 });
    dailyStatus = { can_start: true, is_active: false, task: { state: "idle", label: "每日研究" }, queue: dailyStatus.queue };
    await page.locator('[data-refresh-status="daily"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-start-task="daily_research"]').disabled);
    assert.equal(await dailyCard.locator(".task-lock-inline").count(), 0);
    assert.deepEqual(await dailyCard.locator(".task-status-name h3").allInnerTexts(), ["空闲"]);
    assert.equal(await dailyCard.locator(".eyebrow, .status-dot").count(), 0);
    assert.equal(await dailyCard.getByRole("button", { name: "刷新状态" }).isVisible(), true);
    assert.equal(await page.locator("#daily-launch .hint-text").count(), 0);
    assert.equal(await page.locator('[data-field="daily_max_papers_per_run"]').inputValue(), "5");
    for (const language of ["zh-CN", "en"]) {
      if (await page.locator("html").getAttribute("lang") !== language) await page.locator("#language-button").click();
      await page.waitForFunction((expected) => document.querySelector(".page-header h1")?.textContent === expected, language === "en" ? "Daily Research" : "每日研究");
      // A locale change restores the reader's scroll position after the status
      // request finishes. Wait for that render before measuring the unpinned header.
      await page.locator("#daily-status-content").waitFor();
      await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.deepEqual(await page.locator(".page-header .page-description").allInnerTexts(), [language === "en"
        ? "Scan, filter, analyse, and generate reports." : "扫描、筛选、分析并生成报告。"]);
      for (const width of [280, 390, 896, 1440]) {
        await page.setViewportSize({ width, height: 960 });
        await page.evaluate(() => window.scrollTo({ top: 0, left: 0, behavior: "instant" }));
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const header = await page.locator(".page-header").evaluate(async (element) => {
          // A released button may still be scaled by its press transition.
          // Measure settled geometry without relaxing the 44px touch target.
          const animations = element.getAnimations({ subtree: true }).filter((animation) =>
            animation.playState === 'running' && Number.isFinite(animation.effect?.getComputedTiming().endTime));
          await Promise.allSettled(animations.map((animation) => animation.finished));
          const bounds = element.getBoundingClientRect();
          const button = element.querySelector('[data-start-task="daily_research"]').getBoundingClientRect();
          const description = element.querySelector(".page-description").getBoundingClientRect();
          const tabs = document.querySelector("#top-tabs").getBoundingClientRect();
          return {
            left: bounds.left, right: bounds.right, top: bounds.top, bottom: bounds.bottom,
            tabsLeft: tabs.left, tabsRight: tabs.right, tabsBottom: tabs.bottom,
            buttonLeft: button.left, buttonRight: button.right, buttonTop: button.top,
            buttonBottom: button.bottom, buttonHeight: button.height,
            descriptionLeft: description.left, descriptionRight: description.right,
            descriptionTop: description.top, descriptionBottom: description.bottom,
            scrollY,
          };
        });
        assert.equal(header.scrollY, 0, "Measure the connected daily header at the top of the page");
        assert(header.buttonLeft >= header.left && header.buttonRight <= header.right && header.buttonHeight >= 44);
        assert(Math.abs(header.tabsLeft - header.left) <= 1 && Math.abs(header.tabsRight - header.right) <= 1 && Math.abs(header.tabsBottom - header.top) <= 1, `Daily actions must remain in the connected folder body: ${JSON.stringify(header)}`);
        assert(header.buttonTop >= header.top && header.buttonBottom <= header.bottom, "Daily actions must fit vertically inside the header");
        assert(header.descriptionLeft >= header.left && header.descriptionRight <= header.right
          && header.descriptionTop >= header.top && header.descriptionBottom <= header.bottom, "The daily description must fit inside the header");
        if (width === 1440) assert(header.descriptionRight <= header.buttonLeft && header.descriptionBottom > header.buttonTop,
          "On desktop the daily description must sit to the left of the action in the same row");
        if (width === 280) assert(header.descriptionBottom <= header.buttonTop, "At narrow widths the description and action must stack");
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
        if (process.env.ADR_LAYOUT_SCREENSHOT_DIR && [390, 1440].includes(width)) {
          fs.mkdirSync(process.env.ADR_LAYOUT_SCREENSHOT_DIR, { recursive: true });
          await page.screenshot({ animations: "disabled", fullPage: true, path: path.join(process.env.ADR_LAYOUT_SCREENSHOT_DIR, `daily-header-${language}-${width}.png`) });
        }
      }
    }
    dailyStatus = { ...dailyStatus, task: { state: "failed", label: "每日研究", detail: "论文分析输入（正文 24,000 字符）超过当前模型或网关的输入容量。请使用支持更长上下文的模型，或调整网关请求上限后重试。" } };
    await page.locator('[data-refresh-status="daily"]').click();
    await page.locator("#daily-status-content .issue-box", { hasText: "exceeds the model or gateway input capacity" }).waitFor();
    assert(!/[\u4e00-\u9fff]/.test(await page.locator("#daily-status-content .issue-box").innerText()));
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");
    await page.locator("#daily-status-content .issue-box", { hasText: "更长上下文" }).waitFor();
    dailyStatus = { ...dailyStatus, task: { state: "idle", label: "每日研究" } };
    await page.locator('[data-refresh-status="daily"]').click();
    await page.waitForFunction(() => !document.querySelector("#daily-status-content .issue-box"));
    await page.setViewportSize({ width: 1280, height: 900 });

    await page.goto(`${base}/#run/past_daily`);
    await page.locator("#past-status-refresh").waitFor();
    await assertNoEmoji();
    const pastQueueBar = page.getByRole("progressbar", { name: "队列处理进度" });
    assert.equal(await pastQueueBar.getAttribute("value"), "2");
    assert.equal(await pastQueueBar.getAttribute("max"), "3");
    assert.equal(await page.locator("#past-task-status progress").count(), 0);
    await page.evaluate(() => { window.pastDailyCard = document.querySelector("#past-daily-content .section-card"); });
    pastStatus = {
      can_start: false, is_active: true,
      task: { state: "running", label: "过去日报", phase: "评分筛选", current: 1, total: 5 },
      backfill: { pending: 0, running: 1, completed: 2, failed: 0, active_date: "2026-09-25" },
    };
    await page.locator("#past-status-refresh").click();
    const pastProgress = page.locator("#past-task-status").getByRole("progressbar", { name: "当前进度" });
    await pastProgress.waitFor();
    assert.equal(await pastProgress.getAttribute("value"), "1");
    assert.equal(await pastProgress.getAttribute("max"), "5");
    const pastDate = page.locator("#backfill-from");
    await pastDate.fill("2026-09-24");
    await pastDate.focus();
    await page.evaluate(() => { window.pastDateInput = document.querySelector("#backfill-from"); });
    pastStatus = { ...pastStatus, task: { ...pastStatus.task, current: 3 } };
    await page.locator('#past-task-status progress[value="3"]').waitFor();
    assert.equal(await page.evaluate(() => window.pastDailyCard === document.querySelector("#past-daily-content .section-card")), true);
    assert.equal(await pastDate.inputValue(), "2026-09-24");
    assert.equal(await pastDate.evaluate((input) => input === window.pastDateInput && input === document.activeElement), true);
    pastStatus = {
      can_start: true, is_active: false, task: { state: "idle", label: "过去日报" },
      backfill: { pending: 0, running: 0, completed: 2, failed: 1 },
    };
    await page.locator("#past-status-refresh").click();
    await pastProgress.waitFor({ state: "detached" });
    assert.equal(await pastQueueBar.getAttribute("value"), "3");
    assert.equal(await pastQueueBar.locator("..").getAttribute("data-progress-state"), "partial");

    await page.goto(`${base}/#content/reports`);
    await page.locator('[data-scroll-select="daily:arxiv"]').waitFor();
    const highlightedReportCategory = page.locator(".report-picker.is-selected");
    assert.deepEqual(await highlightedReportCategory.locator("[data-scroll-select]").evaluateAll(nodes => nodes.map(node => node.dataset.scrollSelect)), ["daily:arxiv"]);
    assert.equal(await page.locator("[data-report-select-option]").count(), 0);
    const reportSummary = page.locator('[data-scroll-select="daily:arxiv"] summary');
    await reportSummary.focus();
    await page.keyboard.press("ArrowDown");
    await page.locator("[data-report-select-option]").first().waitFor();
    assert.equal(await page.locator("[data-report-select-option]").count(), 2);
    await assertDropdownGutter(page.locator('[data-scroll-select="daily:arxiv"] .scroll-select-options'), "Report dropdown");
    assert.equal(await reportSummary.getAttribute("aria-expanded"), "true");
    assert.equal(await page.locator('[data-report-id="r1"]').evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press("End");
    assert.equal(await page.locator('[data-report-id="r2"]').evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press("Enter");
    await page.locator(".report-file-info", { hasText: reports[1].name }).waitFor();
    assert.equal(await reportSummary.evaluate((element) => element === document.activeElement), true);
    assert.equal(await reportSummary.getAttribute("aria-expanded"), "false");
    await page.locator('[data-scroll-select="supplement:arxiv"] summary').click();
    await page.locator('[data-report-id="s2"]').click();
    await page.locator(".report-file-info", { hasText: supplements[1].name }).waitFor();
    assert.deepEqual(await highlightedReportCategory.locator("[data-scroll-select]").evaluateAll(nodes => nodes.map(node => node.dataset.scrollSelect)), ["supplement:arxiv"]);
    await assertNoEmoji();
    assert.equal(await page.locator('[data-scroll-select="supplement:arxiv"] summary').textContent(), supplements[1].label);

    await page.goto(`${base}/#system/logs`);
    await page.locator('[data-scroll-select="log-run-select"]').waitFor();
    await assertNoEmoji();
    assert.equal(await page.locator("[data-log-select-option]").count(), 0);
    const logSummary = page.locator('[data-scroll-select="log-run-select"] summary');
    await logSummary.focus();
    await page.keyboard.press("Enter");
    await page.locator("[data-log-select-option]").first().waitFor();
    assert.equal(await page.locator("[data-log-select-option]").count(), 2);
    await page.keyboard.press("ArrowDown");
    assert.equal(await page.locator('[data-log-id="l2"]').evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press("Escape");
    assert.equal(await logSummary.evaluate((element) => element === document.activeElement), true);
    assert.equal(await logSummary.getAttribute("aria-expanded"), "false");
    await page.locator(".log-content", { hasText: logs[0].name }).waitFor();
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("End");
    await page.keyboard.press("Space");
    await page.locator(".log-content", { hasText: logs[1].name }).waitFor();
    assert.equal(await logSummary.evaluate((element) => element === document.activeElement), true);

    await page.goto(`${base}/#configuration/api`);
    // Public settings returns empty strings for optional env values. Their
    // displayed defaults must agree with the inference request; keep zero.
    const assertLlmParameterDefaults = async (temperature) => {
      const actual = [];
      for (const [role, prefix] of [["cheap", "CHEAP_LLM"], ["smart", "SMART_LLM"]]) {
        const values = {
          role,
          mode: await page.locator(`[data-field="${prefix}__PARAMETER_MODE"]`).inputValue(),
          effort: await page.locator(`[data-field="${prefix}__REASONING_EFFORT"]`).inputValue(),
          slider: await page.locator(`[data-field="${prefix}__TEMPERATURE"]`).inputValue(),
          badge: await page.locator(`[data-range-output="env:${prefix}__TEMPERATURE"]`).textContent(),
        };
        await page.locator(`[data-test-llm="${role}"]`).click();
        await page.locator(`#${role}-test-result.success`).waitFor();
        const submitted = llmConnectionTests.at(-1);
        actual.push({ ...values, request: {
          parameter_mode: submitted.parameter_mode,
          reasoning_effort: submitted.reasoning_effort,
          temperature: submitted.temperature,
        } });
      }
      assert.deepEqual(actual, ["cheap", "smart"].map((role) => ({
        role, mode: "auto", effort: "medium", slider: String(temperature), badge: String(temperature),
        request: { parameter_mode: "auto", reasoning_effort: "medium", temperature },
      })));
    };
    await assertLlmParameterDefaults(0.3);
    currentEnv.CHEAP_LLM__TEMPERATURE = currentEnv.SMART_LLM__TEMPERATURE = "0";
    await page.reload();
    await assertLlmParameterDefaults(0);
    currentEnv.CHEAP_LLM__TEMPERATURE = currentEnv.SMART_LLM__TEMPERATURE = "";
    await page.reload();
    await page.locator('[data-llm-model-card="cheap"]').waitFor();

    const llmCardSelector = '[data-card-id="api:LLM 模型与授权"]';
    const llmCard = page.locator(llmCardSelector);
    const providerCard = (id, scope = page) => scope.locator(`[data-llm-provider="${id}"]`);
    const gateway = providerCard("api_gateway");
    const openai = providerCard("api_openai");
    const roleModel = (role) => `[data-llm-role-model="${role}"]`;
    const roleSource = (role) => `[data-llm-role-source="${role}"]`;
    const chooseApiModel = async (role, id, model) => {
      if (await page.locator(roleSource(role)).inputValue() !== `api:${id}`)
        await setSelectValue(page, roleSource(role), `api:${id}`);
      await setSelectValue(page, roleModel(role), model);
    };
    const selectedModel = (host, model) => host.locator(`[data-model-selected] [data-model-remove][data-model-id="${model}"]`);
    const modelOption = (host, model) => host.locator(`[data-model-options] [data-model-option][data-model-id="${model}"]`);
    const providerSummary = (card) => card.locator(":scope > summary");
    const assertProviderCollapsed = async (card, name) => {
      const summary = providerSummary(card);
      await summary.waitFor();
      assert.equal(await card.getAttribute("open"), null, `${name} must be collapsed`);
      assert.deepEqual(await summary.locator(":scope > *").allTextContents(), [name]);
      assert.equal((await summary.innerText()).trim(), name);
      const controls = card.locator(":is([data-provider-name], [data-provider-url], [data-provider-key], [data-model-query], [data-provider-fetch], [data-provider-delete]):visible");
      assert.equal(await controls.count(), 0, `${name} editor and delete action must be hidden while closed`);
    };
    const ensureProviderOpen = async (host) => {
      if (!(await host.evaluate((node) => node.open))) await providerSummary(host).click();
    };
    const gatewayDelete = gateway.locator('.llm-provider-body [data-provider-delete]');
    const addModel = async (host, model, method = "enter") => {
      const query = host.locator('[data-model-query]');
      await query.fill(model);
      if (method === "click") await modelOption(host, model).click();
      else await query.press("Enter");
      await selectedModel(host, model.trim()).waitFor({ state: "attached" });
      assert.equal(await query.inputValue(), "");
      assert.equal(await query.getAttribute("aria-expanded"), "false");
    };
    const assertRawRoleModels = async (role, expected) => {
      const options = await page.locator(`${roleModel(role)} option`).evaluateAll((rows) => rows
        .filter((row) => row.value).map((row) => ({ value: row.value, label: row.label })));
      assert.deepEqual(options.map((row) => row.value).sort(), [...expected].sort());
      options.forEach((row) => assert.equal(row.label, row.value));
      const rendered = await page.locator(roleModel(role)).evaluate((select) =>
        Array.from(select.parentElement.querySelectorAll('.pretty-select-options [data-pretty-index]'))
          .map((button) => ({ value: select.options[Number(button.dataset.prettyIndex)].value, label: button.textContent }))
          .filter((row) => row.value));
      assert.deepEqual(rendered.map((row) => row.value).sort(), [...expected].sort());
      rendered.forEach((row) => assert.equal(row.label, row.value));
    };
    await page.waitForFunction(() => document.querySelectorAll('[data-subscription-account]').length === 2);
    assert.equal(await page.locator('#subscription-account-picker, #subscription-auth-badge, #subscription-refresh, [data-subscription-current]').count(), 0);
    assert.equal(await page.locator('[data-subscription-account="c1"]').getAttribute('aria-current'), 'true');
    assert.equal(await page.locator('[data-subscription-account="c1"] .llm-subscription-account-status, .llm-subscription-account-name small').count(), 0);
    assert.equal(await page.locator('#subscription-connection-state').isVisible(), false);
    assert.equal(await page.locator('#subscription-callback').isVisible(), false);
    assert.equal(await page.locator('#subscription-callback summary, #subscription-callback label').count(), 0);
    assert.equal(await page.locator('[data-subscription-account="c1"] #subscription-model-picker').count(), 1);
    assert.equal(await page.locator('[data-subscription-account="c2"] [data-subscription-select]').count(), 1);
    assert.deepEqual(await page.locator('#subscription-provider-select option').allTextContents(), ['ChatGPT']);

    // Each card refreshes status through the read-only endpoint. It must not
    // select an inactive account, request models, or call inference.
    const statusReadsBeforeRefresh = subscriptionStatusRequests.length;
    const inferenceCallsBeforeRefresh = llmConnectionTests.length;
    const slowStatus = subscriptionStatusGate = { started: deferred(), release: deferred() };
    await page.locator('[data-subscription-refresh="c2"]').click();
    await slowStatus.started.promise;
    assert.match(await page.locator('[data-subscription-result="c2"]').innerText(), /正在刷新账户/);
    assert.equal(await page.locator('[data-subscription-refresh="c2"]').isDisabled(), true);
    assert.equal(await page.locator('[data-subscription-result="c1"]').isVisible(), false);
    slowStatus.release.resolve();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c2"]').disabled);
    assert.deepEqual(subscriptionStatusRequests.slice(statusReadsBeforeRefresh), ['GET']);
    assert.deepEqual(subscriptionSelections, []);
    assert.deepEqual(subscriptionDisconnections, []);
    assert.deepEqual(subscriptionModelRequests, []);
    assert.equal(llmConnectionTests.length, inferenceCallsBeforeRefresh);
    assert.equal(subscriptionAccounts[0].active, true);
    assert.equal(await page.locator('[data-subscription-account="c1"]').getAttribute('aria-current'), 'true');
    assert.match(await page.locator('[data-subscription-result="c2"]').innerText(), /账户状态已刷新/);
    subscriptionStatusFails = true;
    await page.locator('[data-subscription-refresh="c2"]').click();
    await page.locator('[data-subscription-result="c2"].error').waitFor();
    assert.equal(await page.locator('[data-subscription-refresh="c2"]').isDisabled(), false);
    assert.equal(await page.locator('#subscription-connection-state').isVisible(), true);
    subscriptionStatusFails = false;
    await page.locator('[data-subscription-refresh="c2"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c2"]').disabled);
    assert.equal(await page.locator('#subscription-connection-state').isVisible(), false);
    assert.equal(await page.locator('[data-subscription-result="c2"].error').count(), 0);

    // A future implemented provider may return its own accounts. Browsing its
    // cards must not switch the account used by model roles or expose other cards.
    subscriptionProviders.fixture_subscription = { label: 'Fixture subscription', implemented: true };
    subscriptionAccounts.push({ provider: 'fixture_subscription', client_id: 'future1', label: 'Future account', connected: true, authorized: true, active: false });
    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.waitForFunction(() => document.querySelector('#subscription-provider-select')?.options.length === 2);
    await setSelectValue(page, '#subscription-provider-select', 'fixture_subscription');
    assert.deepEqual(await page.locator('[data-subscription-account]').evaluateAll((cards) => cards.map((card) => card.dataset.subscriptionAccount)), ['future1']);
    assert.equal(await page.locator('#subscription-model-picker').count(), 0);
    assert.equal(await page.locator('#subscription-chatgpt-help').isVisible(), false);
    assert.equal(await page.locator('#subscription-authorize').isDisabled(), true);
    assert.equal(subscriptionSelections.length, 0);
    await setSelectValue(page, '#subscription-provider-select', 'openai_siwc');
    assert.deepEqual(await page.locator('[data-subscription-account]').evaluateAll((cards) => cards.map((card) => card.dataset.subscriptionAccount)), ['c1', 'c2']);
    assert.equal(await page.locator('[data-subscription-account="c1"] #subscription-model-picker').count(), 1);
    delete subscriptionProviders.fixture_subscription;
    subscriptionAccounts.pop();
    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c1"]').disabled);

    // Disconnecting an inactive card names that registration and leaves the
    // current account and its models available.
    page.once('dialog', (dialog) => dialog.accept());
    await page.locator('[data-subscription-disconnect="c2"]').click();
    await page.locator('[data-subscription-account="c2"] .llm-subscription-account-status', { hasText: '需要重新授权' }).waitFor();
    assert.deepEqual(subscriptionDisconnections, [{ client_id: 'c2' }]);
    assert.equal(subscriptionAccounts[0].active, true);
    assert.equal(subscriptionAccounts[0].connected, true);
    assert.equal(await page.locator('[data-subscription-account="c1"] #subscription-fetch-models').isDisabled(), false);
    subscriptionAccounts[1].connected = true;
    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.locator('[data-subscription-disconnect="c2"]').waitFor();
    assert.equal(await page.locator('[data-api-tab], [data-llm-role-auth], [data-llm-advanced], .llm-role-number').count(), 0);
    assert.equal(await page.locator('[data-api-panel]:visible').count(), 3);
    assert.equal(await page.locator('[data-api-panel][role="tabpanel"]').count(), 0);
    assert.equal(await page.locator('[data-model-picker] input[type="checkbox"], [data-model-manual], [data-model-count], .llm-in-use').count(), 0);
    assert.equal(providerModelRequests.length, 0);
    assert.equal(subscriptionModelRequests.length, 0);
    await assertProviderCollapsed(openai, "OpenAI");
    await assertProviderCollapsed(gateway, "Research Gateway");
    await providerSummary(gateway).press("Tab");
    assert.equal(await gateway.evaluate((card) => card.contains(document.activeElement)), false, "Tab must skip a collapsed provider's controls");
    await providerSummary(gateway).press("Space");
    await gateway.locator('[data-provider-name]').waitFor();
    assert.equal(await gatewayDelete.isVisible(), true);
    await assertProviderCollapsed(openai, "OpenAI");
    assert.equal(await openai.locator('[data-provider-url]').inputValue(), "https://api.openai.com/v1");
    assert.equal(await gateway.locator('[data-provider-url]').inputValue(), "https://llm.example.test/v1");
    assert.equal(await page.locator('#llm-api-key').count(), 0);
    assert.deepEqual(await page.locator("#llm-api-provider option").allTextContents(), ["OpenAI", "DeepSeek", "自定义 OpenAI 兼容服务"]);
    assert.equal(await page.locator(roleSource("cheap")).inputValue(), "api:api_openai");
    assert.equal(await page.locator(roleSource("smart")).inputValue(), "api:api_gateway");
    await assertRawRoleModels("cheap", ["gpt-4o-mini", "gpt-4o", "shared/Model:v1"]);
    await assertRawRoleModels("smart", ["research/model.v1", "shared/Model:v1"]);

    // An identical model ID in two services does not identify the same role
    // selection. Each source owns its remembered choice and inference URL.
    await setSelectValue(page, roleModel("cheap"), "shared/Model:v1");
    await setSelectValue(page, roleSource("cheap"), "api:api_gateway");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "");
    await assertRawRoleModels("cheap", ["research/model.v1", "shared/Model:v1"]);
    await setSelectValue(page, roleModel("cheap"), "shared/Model:v1");
    await page.locator('[data-test-llm="cheap"]').click();
    await page.locator('#cheap-test-result.success').waitFor();
    assert.equal(llmConnectionTests.at(-1).provider_id, "api_gateway");
    assert.equal(llmConnectionTests.at(-1).model, "shared/Model:v1");
    assert.equal(llmConnectionTests.at(-1).base_url, "https://llm.example.test/v1");
    await setSelectValue(page, roleSource("cheap"), "api:api_openai");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "shared/Model:v1");
    await setSelectValue(page, roleModel("cheap"), "gpt-4o-mini");
    await setSelectValue(page, roleSource("cheap"), "api:api_gateway");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "shared/Model:v1");
    await setSelectValue(page, roleSource("cheap"), "api:api_openai");
    await selectedModel(gateway, "shared/Model:v1").click();
    assert.equal(await selectedModel(gateway, "shared/Model:v1").count(), 0);
    await setSelectValue(page, roleSource("cheap"), "api:api_gateway");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "");
    await setSelectValue(page, roleSource("cheap"), "");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "");
    const testsBeforeEmptySource = llmConnectionTests.length;
    if (!(await page.locator('[data-test-llm="cheap"]').isDisabled())) {
      await page.locator('[data-test-llm="cheap"]').click();
      await page.locator('#cheap-test-result.error').waitFor();
    }
    assert.equal(llmConnectionTests.length, testsBeforeEmptySource);
    await chooseApiModel("cheap", "api_openai", "gpt-4o-mini");
    assert.equal(providerModelRequests.length, 0);
    assert.equal(subscriptionModelRequests.length, 0);
    assert.equal(await page.locator("#cheap-reasoning-fields").isVisible(), true);
    assert.equal(await page.locator("#cheap-temperature-fields").isVisible(), true);
    const effortDropdown = page.locator('[data-field="CHEAP_LLM__REASONING_EFFORT"]').locator("xpath=..").locator("details");
    await effortDropdown.locator("summary").focus();
    await page.keyboard.press("End");
    await page.waitForFunction(() => document.activeElement.textContent === "max");
    assert.equal(await effortDropdown.locator(".pretty-select-options").evaluate((list) => {
      const outer = list.getBoundingClientRect(); const active = document.activeElement.getBoundingClientRect();
      return active.top >= outer.top && active.bottom <= outer.bottom + 1;
    }), true);
    await page.keyboard.press("Escape");
    assert.equal(await page.locator('[data-field="CHEAP_LLM__REASONING_EFFORT"]').inputValue(), "medium");
    await setSelectValue(page, '[data-field="SMART_LLM__PARAMETER_MODE"]', "reasoning");
    await setSelectValue(page, '[data-field="CHEAP_LLM__PARAMETER_MODE"]', "temperature");
    assert.equal(await page.locator("#smart-temperature-fields").isVisible(), false);
    assert.equal(await page.locator("#cheap-reasoning-fields").isVisible(), false);
    await gateway.locator('[data-provider-name]').fill("Research Gateway draft");
    await gateway.locator('[data-provider-url]').fill("https://gateway.example.test/v1");
    await gateway.locator('[data-provider-key]').fill("synthetic-smart-key");
    await providerSummary(gateway).press("Enter");
    await assertProviderCollapsed(gateway, "Research Gateway draft");
    await providerSummary(gateway).click();
    assert.equal(await gateway.locator('[data-provider-name]').inputValue(), "Research Gateway draft");
    assert.equal(await gateway.locator('[data-provider-url]').inputValue(), "https://gateway.example.test/v1");
    assert.equal(await gateway.locator('[data-provider-key]').inputValue(), "synthetic-smart-key");
    await gateway.locator('[data-provider-name]').fill("Research Gateway");
    assert.equal(await page.locator(".llm-provider-add + #llm-providers").count(), 1);
    assert.equal(await openai.locator('[data-provider-url]').inputValue(), "https://api.openai.com/v1");
    await gateway.locator('[data-provider-fetch]').click();
    await page.waitForFunction(() => !document.querySelector('[data-llm-provider="api_gateway"] [data-provider-fetch]').disabled);
    const gatewayQuery = gateway.locator('[data-model-query]');
    assert.equal(await gatewayQuery.getAttribute('role'), 'combobox');
    const modelArrow = await gateway.locator('[data-model-toggle] .dropdown-chevron').evaluate((node) => {
      const box = node.getBoundingClientRect(); return { width: box.width, height: box.height };
    });
    assert(modelArrow.width >= 7 && modelArrow.height >= 7, `The model dropdown indicator collapsed: ${JSON.stringify(modelArrow)}`);
    await gatewayQuery.click();
    await modelOption(gateway, "vendor/model-alias").waitFor();
    assert.equal(await gateway.locator('[data-model-options]').getAttribute('role'), 'listbox');
    assert.equal(providerModelRequests.at(-1).provider_id, "api_gateway");
    assert.equal(providerModelRequests.at(-1).api_key, "synthetic-smart-key");
    assert.equal(providerModelRequests.at(-1).base_url, "https://gateway.example.test/v1");
    assert.equal(await gateway.locator('[data-model-options]').evaluate((list) => list.scrollHeight > list.clientHeight), true);
    await gatewayQuery.press('Escape');
    assert.equal(await gatewayQuery.getAttribute('aria-expanded'), 'false');
    await gatewayQuery.click();
    const beforeComboEdit = await gatewayQuery.evaluate((input) => {
      window.apiRoleBeforeComboEdit = document.querySelector('[data-llm-model-card="cheap"]');
      return { scrollY: window.scrollY, top: input.getBoundingClientRect().top };
    });
    await gatewayQuery.fill("catalogue/model-89");
    const afterComboEdit = await gatewayQuery.evaluate((input) => ({
      scrollY: window.scrollY, top: input.getBoundingClientRect().top,
      rolePreserved: window.apiRoleBeforeComboEdit === document.querySelector('[data-llm-model-card="cheap"]'),
    }));
    assert.equal(afterComboEdit.rolePreserved, true);
    assert(Math.abs(afterComboEdit.scrollY - beforeComboEdit.scrollY) <= 2, 'Searching a model must keep page scroll stable');
    assert(Math.abs(afterComboEdit.top - beforeComboEdit.top) <= 2, 'Opening or filtering a model list must not move the input');
    await modelOption(gateway, "catalogue/model-89").waitFor();
    await assertDropdownGutter(gateway.locator(".llm-model-options"), "Filtered model dropdown");
    await gatewayQuery.press('ArrowDown');
    assert.equal(await gatewayQuery.evaluate((input) => document.getElementById(input.getAttribute('aria-activedescendant'))?.dataset.modelId), 'catalogue/model-89');
    await gatewayQuery.press('Enter');
    await selectedModel(gateway, "catalogue/model-89").waitFor({ state: 'attached' });
    assert.equal(await gatewayQuery.inputValue(), '');
    assert.equal(await gatewayQuery.getAttribute('aria-expanded'), 'false');
    await selectedModel(gateway, "catalogue/model-89").click();
    assert.equal(await selectedModel(gateway, "catalogue/model-89").count(), 0);
    await gatewayQuery.fill("vendor/");
    assert.equal(await gateway.locator('[data-model-option]:not([data-model-create])').count(), 1);
    await gatewayQuery.press('Tab');
    assert.equal(await gatewayQuery.getAttribute('aria-expanded'), 'false');
    await gatewayQuery.fill('Draft/Input-Composition');
    await gatewayQuery.dispatchEvent('keydown', { key: 'Enter', code: 'Enter', isComposing: true });
    assert.equal(await selectedModel(gateway, 'Draft/Input-Composition').count(), 0);
    assert.equal(await gatewayQuery.inputValue(), 'Draft/Input-Composition');
    await addModel(gateway, "vendor/model-alias", "click");
    await addModel(gateway, "vendor/model-alias");
    assert.equal(await selectedModel(gateway, "vendor/model-alias").count(), 1);
    await chooseApiModel("smart", "api_gateway", "vendor/model-alias");
    if (!(await selectedModel(gateway, "vendor/model-alias").isDisabled())) {
      await selectedModel(gateway, "vendor/model-alias").click();
      assert.match(await gateway.locator('[data-model-status]').innerText(), /高成本模型.*更换模型/);
    }
    assert.equal(await selectedModel(gateway, "vendor/model-alias").count(), 1);
    assert.equal(await page.locator(roleModel("smart")).inputValue(), "vendor/model-alias");
    await gatewayDelete.click();
    assert.match(await gateway.locator('[data-model-status]').innerText(), /高成本模型.*更换模型/);
    assert.equal(await gateway.count(), 1);
    assert.equal(await gateway.evaluate((node) => node.open), true);
    await gatewayQuery.fill("");
    await gatewayQuery.press('Escape');
    const beforeFailedCatalogue = await page.evaluate(() => [...state.draft.config.llm_workspace.api_providers.find((provider) => provider.id === "api_gateway").models]);
    providerModelError = true;
    await gateway.locator('[data-provider-fetch]').click();
    await gateway.locator('[data-model-status].error').waitFor();
    assert.deepEqual(await page.evaluate(() => state.draft.config.llm_workspace.api_providers.find((provider) => provider.id === "api_gateway").models), beforeFailedCatalogue);
    providerModelError = false;
    const manualDuringFetch = holdProviderModels([{ id: 'catalogue/refreshed-model' }]);
    await gateway.locator('[data-provider-fetch]').click(); await manualDuringFetch.started.promise;
    await addModel(gateway, 'Draft/Model:DuringFetch');
    manualDuringFetch.release.resolve();
    await page.waitForFunction(() => !document.querySelector('[data-llm-provider="api_gateway"] [data-provider-fetch]').disabled);
    assert.equal(await selectedModel(gateway, 'Draft/Model:DuringFetch').count(), 1);
    assert.equal(await selectedModel(gateway, 'vendor/model-alias').count(), 1);
    await selectedModel(gateway, 'Draft/Model:DuringFetch').click();
    const staleUrl = holdProviderModels([{ id: "stale/url-result", display_name: "Old URL result" }]);
    await gateway.locator('[data-provider-fetch]').click();
    await staleUrl.started.promise;
    await gateway.locator('[data-provider-url]').fill("https://gateway-next.example.test/v1");
    staleUrl.release.resolve();
    await page.waitForTimeout(80);
    assert.equal(await gateway.locator('[data-model-id="stale/url-result"]').count(), 0);
    assert.equal(await selectedModel(gateway, "vendor/model-alias").count(), 1);
    const staleKey = holdProviderModels([{ id: "stale/key-result", display_name: "Old key result" }]);
    await gateway.locator('[data-provider-fetch]').click();
    await staleKey.started.promise;
    await gateway.locator('[data-provider-key]').fill("synthetic-smart-key-next");
    staleKey.release.resolve();
    await page.waitForTimeout(80);
    assert.equal(await gateway.locator('[data-model-id="stale/key-result"]').count(), 0);
    await page.locator('[data-test-llm="smart"]').click();
    await page.locator('#smart-test-result.success').waitFor();
    assert.equal(llmConnectionTests.at(-1).provider_id, "api_gateway");
    assert.equal(llmConnectionTests.at(-1).model, "vendor/model-alias");
    assert.equal(llmConnectionTests.at(-1).api_key, "synthetic-smart-key-next");
    assert.equal(llmConnectionTests.at(-1).base_url, "https://gateway-next.example.test/v1");
    assert.equal(llmConnectionTests.at(-1).parameter_mode, "reasoning");
    assert.equal(llmConnectionTests.at(-1).reasoning_effort, "medium");

    // The provider preset remains keyboard accessible. A disabled preset
    // is skipped without changing the selection on Escape or Tab.
    const presetSelect = page.locator("#llm-api-provider");
    const presetDropdown = presetSelect.locator("xpath=..").locator("details");
    const presetSummary = presetDropdown.locator("summary");
    assert.equal(await presetSelect.getAttribute("aria-hidden"), "true");
    assert.equal(await presetSummary.getAttribute("role"), "combobox");
    await presetSelect.evaluate((select) => { select.options[1].disabled = true; });
    await page.waitForFunction(() => document.querySelector('#llm-api-provider').closest('.pretty-select').querySelector('[data-pretty-index="1"]').disabled);
    await presetSummary.focus(); await page.keyboard.press("Home"); await page.keyboard.press("ArrowDown");
    assert.equal(await presetDropdown.locator('[data-pretty-index="2"]').evaluate((node) => node === document.activeElement), true);
    await page.keyboard.press("Escape");
    assert.equal(await presetSelect.inputValue(), "openai");
    assert.equal(await presetSummary.evaluate((node) => node === document.activeElement), true);
    await page.keyboard.press("End"); await page.keyboard.press("Enter");
    assert.equal(await presetSelect.inputValue(), "custom");
    await presetSelect.evaluate((select) => { select.options[1].disabled = false; });
    await page.locator('#llm-provider-add').click();
    const added = page.locator('[data-llm-provider]').last();
    const addedId = await added.getAttribute('data-llm-provider');
    assert.match(addedId, /^api_[0-9a-f]{32}$/);
    await assertProviderCollapsed(added, "自定义供应商");
    assert.equal(await providerSummary(added).evaluate((node) => node === document.activeElement), true);
    await providerSummary(added).press("Enter");
    await added.locator('[data-provider-name]').fill("Custom service");
    await added.locator('[data-provider-url]').fill("https://custom.example.test/v1");
    await added.locator('[data-provider-key]').fill("synthetic-new-provider-key");
    await addModel(added, "  Team/Model-Alias:Preview  ");
    await chooseApiModel("cheap", addedId, "Team/Model-Alias:Preview");
    await page.locator('[data-test-llm="cheap"]').click();
    await page.locator('#cheap-test-result.success').waitFor();
    assert.equal(llmConnectionTests.at(-1).provider_id, addedId);
    assert.equal(llmConnectionTests.at(-1).api_key, "synthetic-new-provider-key");
    assert.equal(llmConnectionTests.at(-1).model, "Team/Model-Alias:Preview");
    await chooseApiModel("cheap", "api_openai", "gpt-4o-mini");
    const deletedRequest = holdProviderModels([{ id: "deleted/provider-result" }]);
    await added.locator('[data-provider-fetch]').click(); await deletedRequest.started.promise;
    await added.locator('[data-provider-delete]').click(); deletedRequest.release.resolve();
    await page.waitForTimeout(80);
    assert.equal(await providerCard(addedId).count(), 0);
    assert.equal(await page.evaluate((id) => Object.hasOwn(state.draft.env, `LLM_PROVIDER_${id.toUpperCase()}__API_KEY`), addedId), false);
    assert.equal(await page.evaluate(() => state.draft.clearEnv.size), 0);

    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c1"]').disabled);
    assert.equal(subscriptionModelRequests.length, 0);
    assert.equal(await page.locator('#subscription-connection-state').isVisible(), false);
    await setSelectValue(page, roleSource("cheap"), "subscription");
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "");
    await setSelectValue(page, roleModel("cheap"), "gpt6luna");
    assert.equal(await page.locator(roleSource("cheap")).inputValue(), "subscription");
    assert.equal(await page.locator('#cheap-temperature-fields').isVisible(), false);
    await page.locator('#subscription-fetch-models').click();
    await page.waitForFunction(() => !document.querySelector('#subscription-fetch-models').disabled);
    const subscriptionPicker = page.locator('#subscription-model-picker');
    await subscriptionPicker.locator('[data-model-query]').click();
    await modelOption(subscriptionPicker, "vendor/sub-alias").waitFor();
    assert.deepEqual(subscriptionModelRequests, ["c1"]);
    await addModel(subscriptionPicker, "vendor/sub-alias", "click");
    assert.equal(await page.locator(`${roleModel("cheap")} option`).evaluateAll((options) => options.some((option) => option.value === "gpt-5.5")), false);
    await subscriptionPicker.locator('[data-model-query]').fill("Org/Subscription-Alias:Preview");
    assert.notEqual(await modelOption(subscriptionPicker, "Org/Subscription-Alias:Preview").getAttribute('data-model-create'), null);
    await addModel(subscriptionPicker, "Org/Subscription-Alias:Preview", "click");
    await assertRawRoleModels("cheap", ["gpt6luna", "vendor/sub-alias", "Org/Subscription-Alias:Preview"]);
    await selectedModel(subscriptionPicker, "Org/Subscription-Alias:Preview").click();
    assert.equal(await selectedModel(subscriptionPicker, "Org/Subscription-Alias:Preview").count(), 0);
    subscriptionModelError = true;
    await page.locator('#subscription-fetch-models').click();
    await page.locator('#subscription-model-picker [data-model-status].error').waitFor();
    assert.equal(await selectedModel(subscriptionPicker, "vendor/sub-alias").count(), 1);
    subscriptionModelError = false;
    const staleAccount = holdSubscriptionModels([{ slug: "stale/account-a-result" }]);
    await page.locator('#subscription-fetch-models').click(); await staleAccount.started.promise;
    await page.locator('[data-subscription-select="c2"]').click();
    await page.waitForFunction(() => document.querySelector('#subscription-model-picker > div')?.dataset.modelOwner === 'c2');
    staleAccount.release.resolve(); await page.waitForTimeout(80);
    assert.equal(await page.locator('#subscription-model-picker [data-model-id="stale/account-a-result"]').count(), 0);
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "gpt6luna");
    // Clicking an account card scrolls the role warning outside the viewport.
    // Bring it back into view before reading content-visibility-rendered text.
    await page.locator('[data-llm-role-problem="cheap"]').evaluate((node) => node.scrollIntoView({ block: 'center', behavior: 'instant' }));
    await page.waitForFunction(() => document.querySelector('[data-llm-role-problem="cheap"]')?.innerText);
    assert.match(await page.locator('[data-llm-role-problem="cheap"]').innerText(), /重新选择/);
    await setSelectValue(page, roleModel("cheap"), "gpt-5.5-mini");
    if (!(await selectedModel(subscriptionPicker, "gpt-5.5-mini").isDisabled())) await selectedModel(subscriptionPicker, "gpt-5.5-mini").click();
    assert.equal(await selectedModel(subscriptionPicker, "gpt-5.5-mini").count(), 1);
    await page.locator('[data-subscription-select="c1"]').click();
    await page.waitForFunction(() => document.querySelector('#subscription-model-picker > div')?.dataset.modelOwner === 'c1');
    await setSelectValue(page, roleModel("cheap"), "gpt6luna");

    // Returning to an account while its old request is pending must not let
    // that response end a newer fetch or enable duplicate catalogue requests.
    const retiredAccountRequest = holdSubscriptionModels([{ slug: "retired/account-request" }]);
    await page.locator('#subscription-fetch-models').click(); await retiredAccountRequest.started.promise;
    await page.locator('[data-subscription-select="c2"]').click();
    await page.waitForFunction(() => document.querySelector('#subscription-model-picker > div')?.dataset.modelOwner === 'c2');
    await page.locator('[data-subscription-select="c1"]').click();
    await page.waitForFunction(() => document.querySelector('#subscription-model-picker > div')?.dataset.modelOwner === 'c1');
    const currentAccountRequest = holdSubscriptionModels([{ slug: "gpt6luna" }, { slug: "vendor/sub-alias" }, { slug: "current/account-request" }]);
    await page.locator('#subscription-fetch-models').click(); await currentAccountRequest.started.promise;
    const retiredResponse = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/subscriptions/models');
    retiredAccountRequest.release.resolve();
    await (await retiredResponse).finished();
    await page.waitForTimeout(80);
    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c1"]').disabled);
    assert.equal(await page.locator('#subscription-fetch-models').isDisabled(), true);
    assert.match(await page.locator('#subscription-model-picker [data-model-status]').innerText(), /正在获取模型/);
    assert.equal(await page.locator('#subscription-model-picker [data-model-id="retired/account-request"]').count(), 0);
    currentAccountRequest.release.resolve();
    await page.waitForFunction(() => !document.querySelector('#subscription-fetch-models').disabled);
    await subscriptionPicker.locator('[data-model-query]').click();
    await modelOption(subscriptionPicker, "current/account-request").waitFor();
    await subscriptionPicker.locator('[data-model-query]').press('Escape');
    assert.equal(await page.locator('#subscription-fetch-models').isDisabled(), false);

    await setSelectValue(page, '[data-field="CHEAP_LLM__REASONING_EFFORT"]', "high");
    const inferenceGate = deferred(); llmConnectionGate = inferenceGate.promise;
    const subscriptionRequest = page.waitForRequest((request) => new URL(request.url()).pathname === "/api/connections/cheap_llm");
    await page.locator('[data-test-llm="cheap"]').click(); await subscriptionRequest;
    assert.equal(await page.locator('[data-test-llm="cheap"]').isDisabled(), true);
    inferenceGate.resolve(); llmConnectionGate = null;
    await page.locator('#cheap-test-result.success').waitFor();
    assert.equal(llmConnectionTests.at(-1).subscription_account_id, "c1");
    assert.equal(llmConnectionTests.at(-1).model, "gpt6luna");
    assert.equal(llmConnectionTests.at(-1).auth_mode, "subscription");
    assert.equal(llmConnectionTests.at(-1).parameter_mode, "temperature");
    assert.equal(llmConnectionTests.at(-1).reasoning_effort, "high");
    llmConnectionError = true;
    await page.locator('[data-test-llm="cheap"]').click(); await page.locator('#cheap-test-result.error').waitFor();
    assert.match(await page.locator('#cheap-test-result').innerText(), /订阅用量服务暂时不可用/);
    await page.locator('#language-button').click();
    await page.locator('[data-test-llm="cheap"]').click(); await page.locator('#cheap-test-result.error').waitFor();
    assert.equal(await page.locator('#cheap-test-result').innerText(), "ChatGPT subscription usage service is temporarily unavailable.");
    assert(!/[\u4e00-\u9fff]/.test(await page.locator('#page-root').innerText()));
    for (const [message, expected] of [
      ["获取模型失败：请检查该供应商的密钥和访问权限。", "Could not fetch models. Check this provider's API key and access permissions."],
      ["获取模型失败（HTTP 502），请稍后重试。", "Could not fetch models (HTTP 502). Try again later."],
    ]) {
      providerModelError = message;
      await gateway.locator('[data-provider-fetch]').click();
      await page.waitForFunction((text) => document.querySelector('[data-llm-provider="api_gateway"] [data-model-status]')?.textContent.includes(text), expected);
      assert(!/[\u4e00-\u9fff]/.test(await gateway.locator('[data-model-status]').innerText()));
      assert.equal(await selectedModel(gateway, "vendor/model-alias").count(), 1);
    }
    providerModelError = false;
    llmConnectionError = false;
    await page.locator('#language-button').click();
    await page.locator('#save-button').click();
    await page.waitForFunction(() => !document.querySelector('#save-button').classList.contains('has-unsaved'));
    const savedLlm = settingsSaves.at(-1);
    assert.equal(savedLlm.config.llm_workspace.roles.cheap.auth_mode, "subscription");
    assert.equal(savedLlm.config.llm_workspace.roles.smart.provider_id, "api_gateway");
    assert.equal(savedLlm.config.llm_workspace.roles.smart.model, "vendor/model-alias");
    assert.equal(savedLlm.config.llm_workspace.api_providers[0].base_url, "https://api.openai.com/v1");
    assert.equal(await gateway.locator('[data-provider-url]').inputValue(), "https://gateway-next.example.test/v1");
    assert.equal(savedLlm.env.LLM_PROVIDER_API_GATEWAY__API_KEY, "synthetic-smart-key-next");
    assert.equal(savedLlm.env.CHEAP_LLM__PARAMETER_MODE, "temperature");
    assert.equal(savedLlm.env.SMART_LLM__PARAMETER_MODE, "reasoning");
    assert.equal(await gateway.locator('[data-provider-key]').inputValue(), "");
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 0);

    // A successful save must acknowledge only the submitted draft. Continue
    // editing while its response is held, then verify navigation and a second
    // save retain the later choice instead of silently reverting it.
    await page.goto(`${base}/#content/favorites`);
    const autoFavorite = page.locator('[data-field="auto_favorite_qualified_papers"]');
    await autoFavorite.uncheck();
    const configSave = holdNextSettingsSave();
    await page.locator("#save-button").click();
    await configSave.started.promise;
    await autoFavorite.check();
    configSave.release.resolve();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
    assert.equal(currentConfig.auto_favorite_qualified_papers, false);
    assert.equal(await autoFavorite.isChecked(), true);
    assert.equal(await page.locator("#save-button").evaluate((button) => button.classList.contains("has-unsaved")), true);
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 1);
    await page.goto(`${base}/#configuration/scoring`);
    await page.locator('[data-field="score_strategy"]').waitFor();
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 0);
    await page.goto(`${base}/#content/favorites`);
    assert.equal(await autoFavorite.isChecked(), true);
    await page.locator("#save-button").click();
    await page.waitForFunction(() => !document.querySelector("#save-button").classList.contains("has-unsaved"));
    assert.equal(currentConfig.auto_favorite_qualified_papers, true);
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 0);

    // A provider key and the nested workspace must retain later edits while
    // an earlier save is pending, including after navigating away and back.
    await page.goto(`${base}/#configuration/api`);
    await assertProviderCollapsed(gateway, "Research Gateway");
    await ensureProviderOpen(gateway);
    await gateway.locator('[data-provider-key]').fill("synthetic-submitted-key");
    const credentialSave = holdNextSettingsSave();
    await page.locator('#save-button').click(); await credentialSave.started.promise;
    await gateway.locator('[data-provider-key]').fill("synthetic-pending-key");
    await addModel(gateway, "pending/model-alias");
    await chooseApiModel("smart", "api_gateway", "pending/model-alias");
    await gateway.locator('[data-provider-name]').fill("Research Gateway");
    credentialSave.release.resolve();
    await page.waitForFunction(() => !document.querySelector('#save-button').disabled);
    assert.equal(await gateway.locator('[data-provider-key]').inputValue(), "synthetic-pending-key");
    assert.equal(await page.locator('#save-button').evaluate((button) => button.classList.contains('has-unsaved')), true);
    await page.goto(`${base}/#configuration/scoring`);
    await page.locator('[data-field="score_strategy"]').waitFor();
    await page.goto(`${base}/#configuration/api`);
    await assertProviderCollapsed(gateway, "Research Gateway");
    await ensureProviderOpen(gateway);
    assert.equal(await gateway.locator('[data-provider-key]').inputValue(), "synthetic-pending-key");
    assert.equal(await page.locator(roleSource("smart")).inputValue(), "api:api_gateway");
    assert.equal(await page.locator(roleModel("smart")).inputValue(), "pending/model-alias");
    await page.locator('#save-button').click();
    await page.waitForFunction(() => !document.querySelector('#save-button').classList.contains('has-unsaved'));
    assert.equal(settingsSaves.at(-1).env.LLM_PROVIDER_API_GATEWAY__API_KEY, "synthetic-pending-key");
    assert.equal(settingsSaves.at(-1).config.llm_workspace.roles.smart.model, "pending/model-alias");
    assert.equal(await gateway.locator('[data-provider-key]').inputValue(), "");

    // An API-only installation has no subscription registration. Its provider
    // controls remain usable without displaying empty account actions.
    const connectedAccounts = subscriptionAccounts.map((account) => ({ ...account }));
    const catalogueCallsBeforeDisconnected = subscriptionModelRequests.length;
    subscriptionAccounts.splice(0);
    await page.reload();
    await page.locator('#subscription-connection-state', { hasText: /尚未连接/ }).waitFor();
    assert.equal(await page.locator('#subscription-authorize').isDisabled(), false);
    assert.equal(await page.locator(roleSource('smart')).inputValue(), 'api:api_gateway');
    if (await page.locator('#subscription-fetch-models').count()) assert.equal(await page.locator('#subscription-fetch-models').isDisabled(), true);
    assert.equal(await page.locator('[data-subscription-refresh]').count(), 0);
    assert.equal(await page.locator('#subscription-callback').isVisible(), false);
    assert.equal(subscriptionModelRequests.length, catalogueCallsBeforeDisconnected);
    const firstLoginPopupEvent = page.waitForEvent('popup');
    await page.locator('#subscription-authorize').click();
    const firstLoginPopup = await firstLoginPopupEvent;
    await firstLoginPopup.waitForURL(/auth\.openai\.com/);
    assert.deepEqual(subscriptionAuthorizations.at(-1), { new_account: false, language: "zh" });
    await page.locator('#subscription-callback').waitFor({ state: 'visible' });
    await firstLoginPopup.close();
    subscriptionAccounts.push(...connectedAccounts);
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll('[data-subscription-account]').length === 2);

    // A legacy subscription model is associated with the first known account
    // locally, and remains unsaved until the user explicitly saves settings.
    const savedWorkspace = JSON.parse(JSON.stringify(currentConfig.llm_workspace));
    currentConfig.llm_workspace = { ...JSON.parse(JSON.stringify(savedWorkspace)), subscription_models: {}, roles: { ...savedWorkspace.roles, cheap: { auth_mode: "subscription", provider_id: "", model: "legacy/model-alias" } } };
    const directoryCallsBeforeLegacy = subscriptionModelRequests.length;
    await page.reload();
    await page.waitForFunction(() => state.draft.config.llm_workspace?.subscription_models?.c1?.includes('legacy/model-alias'));
    assert.deepEqual(currentConfig.llm_workspace.subscription_models, {});
    assert.equal(subscriptionModelRequests.length, directoryCallsBeforeLegacy);
    assert.equal(await page.locator(roleModel("cheap")).inputValue(), "legacy/model-alias");
    currentConfig.llm_workspace = savedWorkspace;
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll('[data-subscription-account]').length === 2);

    // Exercise the actual editable combo in portrait layouts. Keep the
    // catalogue synthetic while checking keyboard, pointer and geometry.
    const apiArtifacts = process.env.ADR_API_WORKSPACE_ARTIFACTS
      ? path.resolve(process.env.ADR_API_WORKSPACE_ARTIFACTS) : null;
    if (apiArtifacts) {
      assert(apiArtifacts.startsWith('/tmp/'), 'API screenshots must stay in a disposable test directory');
      fs.mkdirSync(apiArtifacts, { recursive: true });
    }
    const settleApiLayout = () => page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const assertLlmCardLayout = async (context, stacked) => {
      assert.equal(await llmCard.locator(':scope > .section-heading h2').isVisible(), true, `${context} model card heading must be visible`);
      assert.equal(await llmCard.locator(':scope > .llm-workspace-hint').isVisible(), true, `${context} model card hint must be visible`);
      const layout = await llmCard.evaluate((card) => {
        const outer = card.getBoundingClientRect();
        const style = getComputedStyle(card);
        const providerStyle = getComputedStyle(document.querySelector('.llm-providers-section'));
        const panels = Array.from(card.querySelectorAll(':scope > .llm-model-grid > [data-llm-model-card]'), (panel) => {
          const { left, right, top, bottom, width, height } = panel.getBoundingClientRect();
          return { role: panel.dataset.llmModelCard, left, right, top, bottom,
            fits: width > 0 && height > 0 && left > outer.left && right < outer.right
              && top > outer.top && bottom < outer.bottom && panel.scrollWidth <= panel.clientWidth + 1 };
        });
        return { panels, sharedSurface: card.classList.contains('section-card')
          && ['backgroundColor', 'borderTopWidth', 'borderTopColor', 'borderRadius', 'boxShadow']
            .every((property) => style[property] === providerStyle[property]) };
      });
      assert(layout.sharedSurface, `${context} models must use the shared section card surface`);
      assert.deepEqual(layout.panels.map((panel) => panel.role), ['cheap', 'smart'], `${context} both model panels must be inside the card`);
      assert(layout.panels.every((panel) => panel.fits), `${context} model panels must fit inside the card: ${JSON.stringify(layout.panels)}`);
      const [cheap, smart] = layout.panels;
      if (stacked) {
        assert(Math.abs(cheap.left - smart.left) <= 1 && smart.top >= cheap.bottom, `${context} model panels must stack`);
      } else {
        assert(Math.abs(cheap.top - smart.top) <= 1 && smart.left >= cheap.right, `${context} model panels must sit side by side`);
      }
    };
    const assertApiServiceGaps = async (context) => {
      const serviceLayout = await page.locator('#api-third-party').evaluate((host) => {
        const cards = Array.from(host.children);
        const bounds = cards.map((card) => card.getBoundingClientRect());
        return { cards: cards.length, directCards: cards.every((card) => card.classList.contains('section-card')),
          gap: parseFloat(getComputedStyle(host).rowGap),
          gaps: bounds.slice(1).map((card, index) => card.top - bounds[index].bottom) };
      });
      assert.equal(serviceLayout.cards, 3, `${context} must include third-party sources, Zotero, and MinerU`);
      assert.equal(serviceLayout.directCards, true, `${context} has an empty divider in the card grid`);
      serviceLayout.gaps.forEach((gap) => assert(Math.abs(gap - serviceLayout.gap) <= 1,
        `${context} service card spacing differs from its grid: ${JSON.stringify(serviceLayout)}`));
      assert(serviceLayout.gap >= 18 && serviceLayout.gap <= 26, `${context} service card spacing is excessive or missing`);
    };
    const setApiAppearance = async (language, theme) => {
      await page.setViewportSize({ width: 1280, height: 1000 });
      await settleApiLayout();
      if (!(await page.locator('#language-button').isVisible())) await page.locator('#brand-toggle').click();
      if ((await page.locator('html').getAttribute('lang')).startsWith('en') !== (language === 'en'))
        await page.locator('#language-button').click();
      await page.waitForFunction((expected) => document.documentElement.lang.startsWith('en') === (expected === 'en'), language);
      const paletteOf = (value) => value === 'dark' ? 'light' : value.replace(/-dark$/, '');
      for (let step = 0; step < 2; step += 1) {
        if (paletteOf(await page.locator('html').getAttribute('data-theme')) === paletteOf(theme)) break;
        await page.locator('#palette-button').click();
      }
      if ((await page.locator('html').getAttribute('data-theme')).endsWith('dark') !== theme.endsWith('dark'))
        await page.locator('#theme-button').click();
      await settleApiLayout();
      assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
    };
    const positionAboveViewportBottom = async (locator) => {
      await locator.evaluate((node) => window.scrollBy(0, node.getBoundingClientRect().top - (innerHeight - 110)));
      await settleApiLayout();
    };
    const assertApiDropdownBounds = async (locator, context) => {
      await locator.waitFor({ state: 'visible' });
      await settleApiLayout();
      const bounds = await locator.evaluate((node) => {
        const box = node.getBoundingClientRect();
        return { left: box.left, right: box.right, top: box.top, bottom: box.bottom,
          width: innerWidth, height: innerHeight, content: node.scrollWidth, client: node.clientWidth };
      });
      assert(bounds.left >= -1 && bounds.right <= bounds.width + 1 && bounds.top >= -1 && bounds.bottom <= bounds.height + 1,
        `${context} dropdown escapes viewport: ${JSON.stringify(bounds)}`);
      assert(bounds.content <= bounds.client + 1, `${context} dropdown scrolls horizontally: ${JSON.stringify(bounds)}`);
      return bounds;
    };
    const touchSession = await page.context().newCDPSession(page);
    const tapApiElement = async (locator) => {
      await locator.scrollIntoViewIfNeeded();
      const box = await locator.boundingBox();
      assert(box && box.width && box.height, 'Touch target must be visible');
      await touchSession.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: box.x + box.width / 2, y: box.y + box.height / 2 }] });
      await touchSession.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    };
    const longModelId = `Research/模型-🧪${'LongModel'.repeat(20)}:Preview`;
    await ensureProviderOpen(gateway);
    await addModel(gateway, longModelId);
    await chooseApiModel("smart", "api_gateway", longModelId);
    const expectedSmartModels = await page.locator(`${roleModel('smart')} option`).evaluateAll((rows) => rows.filter((row) => row.value).map((row) => row.value));
    const apiLayoutResults = [];
    await touchSession.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
    try {
      for (const language of ['zh', 'en']) {
        for (const theme of ['light', 'dark', 'blue', 'blue-dark']) {
          await setApiAppearance(language, theme);
          await assertLlmCardLayout(`${language}/${theme}/desktop`, false);
          await assertApiServiceGaps(`${language}/${theme}/desktop`);
          // Model IDs are user data. Switching the interface language must
          // preserve even IDs that contain words from the UI catalogue.
          await assertRawRoleModels('smart', expectedSmartModels);
          assert.equal(await selectedModel(gateway, longModelId).evaluate((button) => button.previousElementSibling.textContent), longModelId);
          assert.equal(await selectedModel(gateway, longModelId).getAttribute('aria-label'), `${language === 'en' ? 'Remove' : '移除'} ${longModelId}`);
          assert.equal(await page.locator(roleModel('smart')).locator('xpath=..').locator('details > summary > span').textContent(), longModelId);
          for (const viewport of [{ width: 360, height: 800 }, { width: 390, height: 844 }, { width: 768, height: 1024 }]) {
            await page.setViewportSize(viewport);
            await settleApiLayout();
            if ((await page.locator('#brand-toggle').getAttribute('aria-expanded')) === 'true') await page.locator('#brand-toggle').click();
            await settleApiLayout();
            const context = `${language}/${theme}/${viewport.width}x${viewport.height}`;
            const documentWidth = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: innerWidth }));
            assert(documentWidth.document <= documentWidth.viewport + 1, `${context} API page overflows: ${JSON.stringify(documentWidth)}`);
            assert.equal(await page.locator('[data-api-panel]:visible').count(), 3);
            await assertLlmCardLayout(context, true);
            await assertApiServiceGaps(context);
            const subscriptionCardsGap = await page.evaluate(() =>
              document.querySelector('#subscription-accounts').getBoundingClientRect().top
              - document.querySelector('.llm-subscription-actions').getBoundingClientRect().bottom);
            assert(subscriptionCardsGap >= 18, `${context} subscription cards are too close to the buttons`);
            const accountCards = page.locator('[data-subscription-account]');
            assert.equal(await accountCards.count(), 2);
            for (const card of await accountCards.all()) {
              await card.scrollIntoViewIfNeeded();
              const layout = await card.evaluate((node) => {
                const bounds = node.getBoundingClientRect();
                return Array.from(node.querySelectorAll('.llm-subscription-account-heading, .llm-subscription-account-actions > button, .llm-subscription-account-toolbar > button')).every((item) => {
                  const rect = item.getBoundingClientRect();
                  return rect.left >= bounds.left && rect.right <= bounds.right;
                });
              });
              assert(layout, `${context} subscription card controls overflow`);
              const refreshButton = await card.locator('[data-subscription-refresh]').boundingBox();
              const disconnectButton = await card.locator('[data-subscription-disconnect]').boundingBox();
              assert(Math.abs(refreshButton.y - disconnectButton.y) <= 1, `${context} refresh and disconnect must share a row: ${JSON.stringify({ refreshButton, disconnectButton })}`);
              assert(refreshButton.height >= 44 && disconnectButton.height >= 44, `${context} account actions need usable touch targets`);
            }
            assert.equal(await page.locator('[data-subscription-account="c1"]').getAttribute('aria-current'), 'true');
            assert.equal(await page.locator('[data-subscription-current]').count(), 0);
            assert.equal(await page.locator('#subscription-connection-state').isVisible(), false);
            assert.equal(await page.locator('#subscription-callback').isVisible(), false);
            assert.equal(await page.locator('[data-subscription-select="c2"]').textContent(), language === 'en' ? 'Use this account' : '设为当前账户');

            const modelDropdown = page.locator(roleModel('smart')).locator('xpath=..').locator('details');
            await positionAboveViewportBottom(modelDropdown.locator('summary'));
            await modelDropdown.locator('summary').click();
            await assertApiDropdownBounds(modelDropdown.locator('.pretty-select-options'), `${context}/role`);
            await page.keyboard.press('Escape');

            await ensureProviderOpen(gateway);
            if (theme === 'light' && viewport.width === 360) {
              await providerSummary(gateway).click();
              await assertProviderCollapsed(gateway, 'Research Gateway');
              await tapApiElement(providerSummary(gateway));
              await gatewayDelete.waitFor();
              assert.equal(await gatewayDelete.textContent(), language === 'en' ? 'Delete provider' : '删除供应商');
              const action = await gatewayDelete.evaluate((button) => {
                const bounds = button.getBoundingClientRect();
                return { height: bounds.height, right: bounds.right, rowRight: button.parentElement.getBoundingClientRect().right, viewport: innerWidth };
              });
              assert(action.height >= 44 && Math.abs(action.right - action.rowRight) <= 1 && action.right <= action.viewport + 1,
                `${context} delete action must fit at the end of its row: ${JSON.stringify(action)}`);
            }
            await gateway.locator('[data-provider-fetch]').click();
            await page.waitForFunction(() => !document.querySelector('[data-llm-provider="api_gateway"] [data-provider-fetch]').disabled);
            const query = gateway.locator('[data-model-query]');
            await query.fill('catalogue/');
            await query.press('Escape');
            await positionAboveViewportBottom(query);
            await tapApiElement(query);
            const bounds = await assertApiDropdownBounds(gateway.locator('[data-model-options]'), `${context}/catalogue`);
            assert.equal(await gateway.locator('[data-model-options]').evaluate((node) => node.scrollHeight > node.clientHeight && ['auto', 'scroll'].includes(getComputedStyle(node).overflowY)), true);
            if (apiArtifacts) await page.screenshot({ animations: 'disabled', path: path.join(apiArtifacts, `api_combo_${language}_${theme}_${viewport.width}x${viewport.height}.png`) });
            await query.press('Escape');

            const touchModel = `Touch/模型:🧪${viewport.width}`;
            await tapApiElement(query);
            await query.fill(touchModel);
            await assertApiDropdownBounds(gateway.locator('[data-model-options]'), `${context}/custom`);
            await page.evaluate(() => {
              window.apiTouchPointer = null;
              document.addEventListener('pointerdown', (event) => { window.apiTouchPointer = event.pointerType; }, { once: true, capture: true });
              window.apiRoleBeforeTouch = document.querySelector('[data-llm-model-card="smart"]');
            });
            assert.notEqual(await modelOption(gateway, touchModel).getAttribute('data-model-create'), null);
            assert.equal(await modelOption(gateway, touchModel).textContent(), language === 'en' ? `Add “${touchModel}”` : `添加“${touchModel}”`);
            await tapApiElement(modelOption(gateway, touchModel));
            await selectedModel(gateway, touchModel).waitFor({ state: 'attached' });
            assert.equal(await selectedModel(gateway, touchModel).getAttribute('aria-label'), `${language === 'en' ? 'Remove' : '移除'} ${touchModel}`);
            assert.equal(await selectedModel(gateway, touchModel).evaluate((button) => button.previousElementSibling.textContent), touchModel);
            assert.equal(await query.inputValue(), '');
            assert.equal(await query.getAttribute('aria-expanded'), 'false');
            assert.equal(await page.evaluate(() => window.apiTouchPointer), 'touch');
            assert.equal(await page.evaluate(() => window.apiRoleBeforeTouch === document.querySelector('[data-llm-model-card="smart"]')), true);
            await tapApiElement(selectedModel(gateway, touchModel));
            assert.equal(await selectedModel(gateway, touchModel).count(), 0);
            apiLayoutResults.push({ language, theme, ...viewport, dropdown: bounds, touch: true });
          }
        }
      }
    } finally {
      await touchSession.send('Emulation.setTouchEmulationEnabled', { enabled: false, maxTouchPoints: 1 });
      await touchSession.detach();
    }
    if (apiArtifacts) fs.writeFileSync(path.join(apiArtifacts, 'api-layout-results.json'), JSON.stringify(apiLayoutResults, null, 2));
    await setApiAppearance('zh', 'light');
    await chooseApiModel("smart", "api_gateway", "pending/model-alias");
    await selectedModel(gateway, longModelId).click();
    await page.locator('#save-button').click();
    await page.waitForFunction(() => !document.querySelector('#save-button').classList.contains('has-unsaved'));

    if (process.env.ADR_API_WORKSPACE_ARTIFACTS) {
      const destination = path.resolve(process.env.ADR_API_WORKSPACE_ARTIFACTS);
      assert(destination.startsWith('/tmp/'), 'API screenshots must stay in a disposable test directory');
      fs.mkdirSync(destination, { recursive: true });
      const captureApi = async (name, selector = null) => {
        await page.locator('#toast').evaluate((node) => node.replaceChildren());
        await page.evaluate(() => document.fonts.ready);
        await page.setViewportSize({ width: 1440, height: 1000 });
        if (selector) {
          const target = page.locator(selector);
          const box = await target.boundingBox();
          await page.setViewportSize({ width: 1440, height: Math.max(1000, Math.ceil(box.height) + 220) });
          await target.evaluate((node) => window.scrollTo(0, window.scrollY + node.getBoundingClientRect().top - 110));
          await target.screenshot({ animations: 'disabled', path: path.join(destination, name) });
        } else {
          await page.evaluate(() => window.scrollTo(0, 0));
          await page.screenshot({ animations: 'disabled', path: path.join(destination, name) });
        }
      };
      await captureApi('api_workspace_zh.png');
      await captureApi('api_providers_zh.png', '[data-card-id="api:llm-providers"]');
      await page.locator('#subscription-fetch-models').click();
      await page.waitForFunction(() => !document.querySelector('#subscription-fetch-models').disabled);
      await selectedModel(subscriptionPicker, "vendor/sub-alias").waitFor({ state: 'attached' });
      await captureApi('api_subscription_zh.png', '[data-card-id="api:llm-subscription"]');
      await captureApi('api_services_zh.png', '#api-third-party');
      await page.locator('#language-button').click();
      await captureApi('api_workspace_en.png');
      await page.setViewportSize({ width: 390, height: 844 });
      await page.evaluate(() => window.scrollTo(0, 0));
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.screenshot({ animations: 'disabled', path: path.join(destination, 'api_workspace_en_mobile.png') });
      await page.setViewportSize({ width: 1440, height: 1000 });
      await page.locator('#language-button').click();
      await page.locator('#theme-button').click();
      await captureApi('api_workspace_dark.png');
      await page.locator('#theme-button').click();
      await page.setViewportSize({ width: 1280, height: 900 });
    }
    assert.equal(await page.locator('#subscription-callback').isVisible(), false);
    subscriptionAuthorizationFails = true;
    const startGate = subscriptionAuthorizationGate = { started: deferred(), release: deferred() };
    const failedPopupOpened = page.waitForEvent('popup');
    await page.locator('#subscription-authorize').click();
    const failedAuthorizationPopup = await failedPopupOpened;
    await startGate.started.promise;
    assert.equal(await page.locator('#subscription-callback').isVisible(), true);
    assert.equal(await page.locator('#subscription-callback-url').isDisabled(), true);
    assert.match(await page.locator('#subscription-callback-result').innerText(), /正在打开授权页面/);
    startGate.release.resolve();
    await page.locator('#subscription-callback-result.error').waitFor();
    await page.waitForFunction(() => !document.querySelector('#subscription-authorize').disabled);
    assert.equal(await page.locator('#subscription-authorization-link').getAttribute('href'), null);
    assert.equal(await page.locator('#subscription-callback-submit').isDisabled(), true);
    if (!failedAuthorizationPopup.isClosed()) await failedAuthorizationPopup.close();
    subscriptionAuthorizationFails = false;
    const popupOpened = page.waitForEvent('popup');
    await page.locator('#subscription-authorize').click();
    const authorizationPopup = await popupOpened;
    await authorizationPopup.waitForURL(/auth\.openai\.com/);
    assert.equal(authorizationPageOpened, true);
    assert.deepEqual(subscriptionAuthorizations.at(-1), { new_account: true, language: "zh" });
    assert(page.url().startsWith(base), 'Keep the remote panel available while authorizing in another tab');
    await authorizationPopup.close();
    assert.equal(await page.locator('#subscription-callback-url').isVisible(), true);
    assert.equal(await page.locator('#subscription-callback-result').textContent(), '');
    assert.equal(await page.locator('#subscription-callback-result.error').count(), 0);
    const authorizationHref = await page.locator('#subscription-authorization-link').getAttribute('href');
    await page.locator('#language-button').click();
    await page.locator('#subscription-callback-heading', { hasText: 'Paste the callback URL to finish sign-in' }).waitFor();
    assert.match(await page.locator('#subscription-callback-help').textContent(), /127\.0\.0\.1/);
    assert.equal(await page.locator('#subscription-callback').isVisible(), true);
    assert.equal(await page.locator('#subscription-authorization-link').getAttribute('href'), authorizationHref);
    assert.equal(await page.locator('#subscription-callback-url').getAttribute('aria-label'), 'Full callback URL');
    await page.locator('[data-subscription-refresh="c2"]').click();
    await page.waitForFunction(() => !document.querySelector('[data-subscription-refresh="c2"]').disabled);
    assert.equal(await page.locator('#subscription-callback').isVisible(), true);
    assert.equal(await page.locator('#subscription-authorization-link').getAttribute('href'), authorizationHref);
    const syntheticCallback = 'http://127.0.0.1:8501/auth/callback?state=synthetic&code=synthetic-once';
    const failedCompletion = subscriptionCompletionGate = { started: deferred(), release: deferred() };
    await page.locator('#subscription-callback-url').fill(syntheticCallback);
    await page.locator('#subscription-callback-submit').click();
    await failedCompletion.started.promise;
    assert.match(await page.locator('#subscription-callback-result').innerText(), /Completing sign-in/);
    assert.equal(await page.locator('#subscription-callback-submit').isDisabled(), true);
    assert.equal(await page.locator('#subscription-callback-url').inputValue(), '');
    await page.locator('#language-button').click();
    await page.locator('#subscription-callback-heading', { hasText: '粘贴回调地址完成授权' }).waitFor();
    assert.equal(await page.locator('#subscription-callback-submit').isDisabled(), true);
    assert.match(await page.locator('#subscription-callback-result').textContent(), /正在完成授权/);
    failedCompletion.release.resolve();
    await page.locator('#subscription-callback-result.error').waitFor();
    assert.equal(await page.locator('#subscription-callback-url').inputValue(), '');
    assert.equal(await page.locator('#subscription-callback-url').isDisabled(), true);
    assert.equal(await page.locator('#subscription-callback').isVisible(), true);
    assert.match(await page.locator('#subscription-callback-result').textContent(), /一次性授权码/);
    const retryLink = page.locator('#subscription-authorization-link');
    assert.equal(await retryLink.getAttribute('href'), retryAuthorizationUrl);
    await page.locator('#language-button').click();
    await page.locator('#subscription-callback-result', { hasText: 'OpenAI rejected the one-time ChatGPT sign-in code.' }).waitFor();
    assert.equal(await retryLink.textContent(), "Reopen the OpenAI authorization page");
    const retryPopupOpened = page.waitForEvent('popup');
    await retryLink.click();
    const retryPopup = await retryPopupOpened;
    await retryPopup.waitForURL(retryAuthorizationUrl);
    await retryPopup.close();
    assert.equal(await page.locator('#subscription-callback-url').isDisabled(), false);
    await page.locator('#language-button').click();
    subscriptionCompletionFails = false;
    const freshCallback = 'http://127.0.0.1:8501/auth/callback?state=synthetic-retry&code=synthetic-fresh';
    await page.locator('#subscription-callback-url').fill(freshCallback);
    await page.locator('#subscription-callback-submit').click();
    await page.locator('#subscription-callback').waitFor({ state: 'hidden' });
    assert.equal(await page.locator('#subscription-callback-url').inputValue(), '');
    assert.equal(await page.locator('#subscription-callback-result').textContent(), '');
    assert.equal(await page.locator('#subscription-callback-result.error').count(), 0);
    assert.equal(await page.locator('#subscription-authorization-link').getAttribute('href'), null);
    assert.deepEqual(subscriptionCompletions, [{ callback_url: syntheticCallback }, { callback_url: freshCallback }]);
    assert.equal(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]).includes('synthetic-once')), false);

    // A disconnected current card can start a fresh authorization after the
    // successful flow, without reviving the old completion message.
    subscriptionAccounts[0].connected = false;
    await page.locator('[data-subscription-refresh="c1"]').click();
    await page.locator('[data-subscription-reauthorize="c1"]').waitFor();
    assert.equal(await page.locator('#subscription-callback').isVisible(), false);
    const reauthorizePopupOpened = page.waitForEvent('popup');
    await page.locator('[data-subscription-reauthorize="c1"]').click();
    const reauthorizePopup = await reauthorizePopupOpened;
    await reauthorizePopup.waitForURL(/auth\.openai\.com/);
    await reauthorizePopup.close();
    assert.deepEqual(subscriptionAuthorizations.at(-1), { new_account: false, language: "zh" });
    await page.waitForFunction(() => !document.querySelector('#subscription-callback-submit').disabled);
    assert.equal(await page.locator('#subscription-callback-result').textContent(), '');
    subscriptionAccounts[0].connected = true;
    await page.locator('#subscription-callback-url').fill(syntheticCallback);
    await page.locator('#subscription-callback-submit').click();
    await page.locator('#subscription-callback').waitFor({ state: 'hidden' });
    await page.goto(`${base}/#system/backup_sync`);
    await page.locator('#backup-list .empty-cell').waitFor();
    assert.equal(await page.locator('#config-export').count(), 0);
    smokeAuthEnabled = true;
    await page.reload();
    await page.locator('#config-export').click();
    assert.equal(await page.locator('#config-export-username').inputValue(), 'smoke');
    await page.locator('#config-export-password').fill('synthetic-cancelled-password');
    await page.locator('#config-export-cancel').click();
    assert.equal(await page.locator('#config-export-password').inputValue(), '');
    assert.equal(configurationExports.length, 0);
    await page.locator('#config-export').click();
    await page.locator('#config-export-password').fill('incorrect-password');
    await page.locator('#config-export-confirm').click();
    await page.locator('#config-export-result.error').waitFor();
    assert.equal(await page.locator('#config-export-password').inputValue(), '');
    assert.equal(await page.locator('#config-export-form').isVisible(), true);
    await page.locator('#config-export-password').fill('synthetic-export-password');
    const downloadedConfiguration = page.waitForEvent('download');
    await page.locator('#config-export-confirm').click();
    assert.equal((await downloadedConfiguration).suggestedFilename(), 'arxiv_researcher_config.zip');
    await page.locator('#config-export-form').waitFor({ state: 'hidden' });
    assert.equal(await page.locator('#config-export-password').inputValue(), '');
    assert(configurationExports.every((item) => item.method === 'POST' && !item.url.includes('?')));
    assert.equal(configurationExports.at(-1).username, 'smoke');
    assert.equal(configurationExports.at(-1).password, 'synthetic-export-password');
    assert.equal(await page.evaluate(() => JSON.stringify(localStorage).includes('synthetic-export-password')), false);
    smokeAuthEnabled = false;
    await page.goto(`${base}/#configuration/notifications`);
    const emailCard = page.locator('[data-card-id="notifications:channel:notify_email_enabled"]');
    const emailSettings = emailCard.locator("details");
    const emailSummary = emailSettings.locator("summary");
    const emailToggle = emailCard.locator('[data-field="notify_email_enabled"]');
    await emailCard.waitFor();
    assert.equal(await emailSummary.getAttribute("aria-disabled"), "true");
    await emailSummary.click({ force: true });
    assert.equal(await emailSettings.getAttribute("open"), null);
    const disabledBackground = await emailCard.evaluate(card => getComputedStyle(card).backgroundColor);
    await emailCard.locator("label.toggle-field").first().click();
    assert.equal(await emailToggle.isChecked(), true);
    assert.equal(await emailSettings.getAttribute("open"), null, "The header switch leaves settings collapsed");
    assert.notEqual(await emailCard.evaluate(card => getComputedStyle(card).backgroundColor), disabledBackground);
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 1);
    assert.equal(await emailCard.locator('[data-save-hint]').isVisible(), true);
    assert.equal(await page.locator('[data-card-id="notifications:通知渠道"] > [data-save-hint]').isVisible(), false);
    await emailSummary.click();
    const smtpHost = emailCard.locator('[data-field="SMTP_HOST"]');
    assert.equal(await smtpHost.isVisible(), true);
    assert.equal(await emailToggle.isChecked(), true);
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 1);
    await smtpHost.fill("smtp.example.test");
    await emailToggle.uncheck();
    assert.equal(await emailSettings.getAttribute("open"), null);
    assert.equal(await smtpHost.isVisible(), false);
    await emailToggle.check();
    await emailSummary.click();
    assert.equal(await smtpHost.inputValue(), "smtp.example.test");
    page.once("dialog", (dialog) => dialog.accept());
    await page.locator("#reload-button").click();
    await page.waitForFunction(() => !document.querySelector("#save-button").classList.contains("has-unsaved"));
    assert.equal(await page.locator('[data-save-hint]:visible').count(), 0);
    await page.goto(`${base}/#configuration/data_sources`);
    const arxivToggle = page.locator("label.toggle-field", { has: page.locator("#source-arxiv") });
    const arxivInitiallyEnabled = await page.locator("#source-arxiv").isChecked();
    await arxivToggle.click();
    await page.locator("#save-button").click();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("has-unsaved"));
    assert.equal(currentConfig.enabled_sources.includes("arxiv"), !arxivInitiallyEnabled);
    await arxivToggle.click();
    assert.equal(await page.locator("#source-arxiv").isChecked(), arxivInitiallyEnabled);
    await page.locator("#save-button").click();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("has-unsaved"));
    assert.equal(currentConfig.enabled_sources.includes("arxiv"), arxivInitiallyEnabled);

    // Source controls use their own model, so also preserve edits made while
    // a previous source selection is still being acknowledged by the server.
    await arxivToggle.click();
    const sourceSave = holdNextSettingsSave();
    await page.locator("#save-button").click();
    await sourceSave.started.promise;
    await arxivToggle.click();
    sourceSave.release.resolve();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
    assert.equal(currentConfig.enabled_sources.includes("arxiv"), !arxivInitiallyEnabled);
    assert.equal(await page.locator("#source-arxiv").isChecked(), arxivInitiallyEnabled);
    assert.equal(await page.locator('[data-card-id="data_sources:arXiv"] [data-save-hint]').isVisible(), true);
    await page.locator("#save-button").click();
    await page.waitForFunction(() => !document.querySelector("#save-button").disabled && !document.querySelector("#save-button").classList.contains("has-unsaved"));
    assert.equal(currentConfig.enabled_sources.includes("arxiv"), arxivInitiallyEnabled);
    await page.locator("label.toggle-field", { has: page.locator("#source-arxiv") }).click();
    assert.equal(await page.locator('[data-card-id="data_sources:arXiv"] [data-save-hint]').isVisible(), true);
    assert.equal(await page.locator('[data-card-id="data_sources:额外数据源"] [data-save-hint]').isVisible(), false);
    await page.goto(`${base}/#configuration/keywords`);
    await page.locator("#primary-keyword-editor-name").fill("fixture keyword");
    await page.locator('[data-weighted-entry-add="primary-keyword-editor"]').click();
    assert.equal(await page.locator('[data-card-id="keywords:主关键词"] [data-save-hint]').isVisible(), true);
    assert.equal(await page.locator('[data-card-id="keywords:参考文献 PDF 关键词提取"] [data-save-hint]').isVisible(), false);

    assert.equal(await page.locator("#mobile-menu-button").count(), 0);
    await page.locator("#brand-toggle").click();
    assert.equal(await page.locator("#app").evaluate((element) => element.classList.contains("is-sidebar-collapsed")), true);
    assert.equal(await page.locator(".brand-copy").isVisible(), false);
    assert.equal(await page.locator(".group-icon").first().isVisible(), true);
    await page.waitForFunction(() => parseFloat(getComputedStyle(document.querySelector(".app-shell")).gridTemplateColumns) === 80);
    await page.locator("#brand-toggle").click();
    assert.equal(await page.locator("#brand-toggle").getAttribute("aria-expanded"), "true");
    await page.locator(".brand-copy").waitFor({ state: "visible" });

    // A failed trend exposes retry without recreating or clearing the inputs.
    await page.goto(`${base}/#run/trend_tasks`);
    await page.locator("#trend-start").waitFor();
    assert.equal(await page.locator("#trend-start").textContent(), "开始运行");
    const trendCategorySummary = page.locator('[data-tag-selector="trend-categories"] summary');
    await trendCategorySummary.focus();
    await page.keyboard.press("End");
    await assertDropdownGutter(page.locator('[data-tag-selector="trend-categories"] .tag-select-options'), "arXiv category dropdown", true);
    assert.equal(await page.locator('[data-tag-selector="trend-categories"] .tag-select-options').evaluate((element) => {
      const list = element.getBoundingClientRect();
      const active = document.activeElement.getBoundingClientRect();
      return active.top >= list.top && active.bottom <= list.bottom + 1;
    }), true);
    await page.keyboard.press("Escape");
    await page.keyboard.press("Home");
    const trendCategory = await page.locator('[data-tag-add="trend-categories"]:focus').getAttribute("data-tag-value");
    await page.keyboard.press("Space");
    assert.equal(await page.locator('[data-tag-remove="trend-categories"]').count(), 1);
    assert.equal(await trendCategorySummary.evaluate((element) => element === document.activeElement), true);
    await page.locator('[data-tag-remove="trend-categories"]').focus();
    await page.keyboard.press("Enter");
    assert.equal(await page.locator('[data-tag-remove="trend-categories"]').count(), 0);
    assert.equal(await trendCategorySummary.evaluate((element) => element === document.activeElement), true);
    await page.keyboard.press("Home");
    await page.keyboard.press("Enter");
    assert.equal(await trendCategorySummary.evaluate((element) => element === document.activeElement), true);
    await page.locator("#trend-keywords").fill('"quantum sensing" metrology');
    await page.locator("#trend-from").fill("2026-10-01");
    await page.locator("#trend-to").fill("2026-10-06");
    await setSelectValue(page, "#trend-sort", "descending");
    await page.locator("#trend-max-results").fill("10");
    await page.locator("#trend-template-text").fill("Compare the methods in the supplied papers.");
    await page.evaluate(() => { window.trendKeywords = document.querySelector("#trend-keywords"); });
    await page.locator("#trend-start").click();
    await page.waitForFunction(() => document.querySelector("#trend-start").disabled);
    const trendProgress = page.locator("#trend-status-content").getByRole("progressbar", { name: "当前进度" });
    await trendProgress.waitFor();
    assert.equal(await trendProgress.getAttribute("value"), null);
    assert.equal(trendStarts.length, 1);
    assert.deepEqual(trendStarts[0].args, {
      keywords: ["quantum sensing", "metrology"], date_from: "2026-10-01", date_to: "2026-10-06",
      categories: [trendCategory], sort_order: "descending", max_results: 10,
      analysis_prompt: "Compare the methods in the supplied papers.",
    });
    trendStatus = {
      can_start: true, is_active: false,
      task: { state: "failed", label: "趋势研究", detail: "Trend analysis unavailable; a partial report was saved." },
    };
    await page.locator('[data-refresh-status="trend"]').click();
    await page.waitForFunction(() => document.querySelector("#trend-start").textContent === "重试");
    assert.equal(await page.evaluate(() => window.trendKeywords === document.querySelector("#trend-keywords")), true);
    assert.equal(await page.locator("#trend-keywords").inputValue(), '"quantum sensing" metrology');
    assert.match(await page.locator("#trend-status-content .issue-box").textContent(), /partial report was saved/);
    trendStatus = { ...trendStatus, can_start: false };
    await page.locator('[data-refresh-status="trend"]').click();
    await page.waitForFunction(() => document.querySelector("#trend-start").disabled);
    assert.equal(await page.locator("#trend-start").textContent(), "重试");
    trendStatus = { ...trendStatus, can_start: true };
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.querySelector("#trend-start")?.textContent === "Retry");
    assert.equal(await page.locator("#trend-keywords").inputValue(), '"quantum sensing" metrology');
    await page.locator("#trend-start").click();
    await page.waitForFunction(() => document.querySelector("#trend-start").disabled);
    assert.equal(trendStarts.length, 2);
    assert.deepEqual(trendStarts[1], trendStarts[0]);
    assert.equal(await page.locator("#trend-start").textContent(), "Start Run");
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");

    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "en");
    assert.equal(await page.locator("#language-button").getAttribute("aria-label"), "中文");
    assert.equal(await page.locator("#language-button svg").count(), 1);
    for (const route of ["run/daily_research", "run/past_daily", "configuration/keywords", "configuration/scoring", "configuration/api", "configuration/advanced", "system/history_tasks"]) {
      await page.goto(`${base}/#${route}`);
      await page.locator("#page-root .section-card:visible").first().waitFor();
      await page.waitForLoadState("networkidle");
      await page.waitForFunction(() => !Array.from(document.querySelectorAll("#page-root .loading")).some((element) => element.getClientRects().length));
      const text = await page.locator("#page-root").innerText();
      assert(!/[\u4e00-\u9fff]/.test(text), `${route} contains untranslated Chinese copy: ${text}`);
      await assertNoEmoji();
      if (route === "system/history_tasks") {
        const recordsCard = page.locator(".history-records-card");
        const openForm = recordsCard.getByRole("button", { name: "Create a History Maintenance Task", exact: true });
        const records = recordsCard.locator("#history-task-records");
        const taskActions = records.locator(".history-record-more + .history-task-actions");
        const emptyMessage = taskActions.locator("[data-history-empty]");
        const addRow = taskActions.locator(".history-task-entry");
        const status = page.locator("#history-status-content");
        const form = records.locator("#history-task-form");
        const create = form.locator("#history-create-task");
        const repair = form.locator('[data-history-step="history_data_repair"]');
        const conversion = form.locator('[data-history-step="history_html_template_convert"]');
        const disclosure = form.locator('[data-history-config="history_html_template_convert"]');
        const template = form.locator('.history-step:has([data-history-step="history_html_template_convert"]) select[name="target_version"]');
        const templateDropdown = template.locator("..").locator(".pretty-select-dropdown");
        const paperLimit = form.locator('input[name="max_papers_per_step"]');
        const runMode = form.locator('select[name="run_mode"]');
        const windowStart = form.locator('input[name="time_window_start"]');
        const windowEnd = form.locator('input[name="time_window_end"]');
        assert.equal(await addRow.locator("[data-history-empty] + #history-open-task-form.add-row-button").count(), 1);
        assert.equal(await openForm.locator('[aria-hidden="true"]').textContent(), "＋");
        assert.equal(await openForm.locator(".dropdown-chevron").count(), 0);
        assert(await openForm.evaluate((button) => {
          const parent = button.parentElement;
          const style = getComputedStyle(parent);
          const contentWidth = parent.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
          const textBounds = button.previousElementSibling.getBoundingClientRect();
          const bounds = button.getBoundingClientRect();
          return bounds.top > textBounds.bottom && Math.abs(bounds.width - contentWidth) < 1
            && getComputedStyle(button).borderTopStyle === "dashed";
        }), "The empty-state add button must span the row below the message");
        await openForm.evaluate((button) => { window.historyCreateButton = button; });
        assert.equal(await openForm.getAttribute("aria-expanded"), "false");
        assert.equal(await openForm.getAttribute("aria-controls"), "history-task-creation");
        assert.equal(await form.isVisible(), false);
        assert.equal(await records.isVisible(), true);
        assert.equal(await status.isVisible(), true);
        await openForm.press("Enter");
        await form.waitFor();
        assert.equal(await taskActions.locator(".history-task-entry + #history-task-creation > #history-task-form").count(), 1);
        assert.equal(await openForm.getAttribute("aria-expanded"), "true");
        assert.equal(await openForm.evaluate((element) => element === document.activeElement), true);
        await page.keyboard.press("Tab");
        assert.equal(await form.locator('[data-history-step="legacy_import"]').evaluate((input) => input === document.activeElement), true);
        assert.equal(await page.getByRole("button", { name: "Close form", exact: true }).count(), 0);
        assert.doesNotMatch(await form.innerText(), /[\u4e00-\u9fff]/);
        assert.equal(await create.isDisabled(), true);
        assert.equal(await disclosure.isDisabled(), true);
        assert.equal(await templateDropdown.isVisible(), false);
        await conversion.check();
        await disclosure.press("Enter");
        assert.equal(await disclosure.getAttribute("aria-expanded"), "true");
        assert.equal(await template.inputValue(), "v2");
        await templateDropdown.locator("summary").click();
        await templateDropdown.getByRole("option", { name: "v1", exact: true }).click();
        await conversion.uncheck();
        assert.equal(await disclosure.isDisabled(), true);
        assert.equal(await disclosure.getAttribute("aria-expanded"), "false");
        assert.equal(await templateDropdown.isVisible(), false);
        await conversion.check();
        await disclosure.click();
        assert.equal(await template.inputValue(), "v1");
        await repair.check();
        await paperLimit.fill("5");
        const schedule = runMode.locator("..").locator(".pretty-select-dropdown");
        await schedule.locator("summary").click();
        await schedule.getByRole("option", { name: "Run in a time window" }).click();
        await windowStart.fill("22:00");
        await windowEnd.fill("06:00");

        await openForm.press("Space");
        await form.waitFor({ state: "hidden" });
        assert.equal(await openForm.getAttribute("aria-expanded"), "false");
        assert.equal(await openForm.evaluate((element) => element === document.activeElement), true);
        assert.equal(await form.isVisible(), false);
        await openForm.click();
        assert.equal(await conversion.isChecked(), true);
        assert.equal(await repair.isChecked(), true);
        assert.equal(await template.inputValue(), "v1");
        assert.equal(await paperLimit.inputValue(), "5");
        assert.equal(await runMode.inputValue(), "time_window");
        assert.equal(await windowStart.inputValue(), "22:00");
        assert.equal(await windowEnd.inputValue(), "06:00");

        const historyStart = {
          method: "POST",
          args: {
            steps: ["history_data_repair", "history_html_template_convert"],
            run_mode: "time_window", time_window_start: "22:00", time_window_end: "06:00",
            max_papers_per_step: 5, target_version: "v1",
          },
        };
        const savesBefore = settingsSaves.length;
        failHistoryStart = true;
        await create.click();
        await page.locator(".toast.error", { hasText: "Synthetic history task unavailable" }).waitFor();
        assert.equal(await form.isVisible(), true);
        assert.equal(await openForm.getAttribute("aria-expanded"), "true");
        assert.equal(await records.isVisible(), true);
        assert.equal(await status.isVisible(), true);
        assert.equal(await records.locator("[data-history-task-id]").count(), 0);
        failHistoryStart = false;
        await create.click();
        const record = page.locator('[data-history-task-id="composed-history"]');
        const recordContent = record.locator(".history-record-content");
        const recordSummary = record.locator("summary");
        await recordContent.waitFor();
        assert.deepEqual(historyStarts, [historyStart, historyStart], "Retry must submit the same draft");
        assert.equal(await form.isVisible(), false);
        assert.equal(await emptyMessage.isVisible(), false);
        assert.equal(await openForm.evaluate((button) => button === window.historyCreateButton && button === document.activeElement), true);
        assert.equal(await addRow.locator("#history-open-task-form").isVisible(), true);
        assert.equal(await openForm.getAttribute("aria-expanded"), "false");
        assert.equal(settingsSaves.length, savesBefore, "Task parameters must not save global settings");
        assert.equal(await page.locator("[data-history-task-id]").count(), 1);
        assert.deepEqual(await record.locator(".history-record-step > :first-child").allInnerTexts(), [
          "Repair Historical Data", "Convert HTML report templates",
        ]);
        assert.deepEqual(await record.locator(".history-record-params dd").allInnerTexts(), ["22:00–06:00", "5", "v1"]);
        assert.equal(await record.locator(".history-record-section-heading span").innerText(), "0 of 2 complete");
        const stepBars = record.locator(".history-record-steps").getByRole("progressbar");
        const stepCompletion = record.getByRole("progressbar", { name: "Step completion progress" });
        const secondStep = stepBars.nth(1);
        assert.deepEqual(await stepBars.evaluateAll((bars) => bars.map((bar) => bar.value)), [0, 0]);
        assert.equal(await stepCompletion.getAttribute("value"), "0");
        await openForm.click();
        assert.equal(await create.isDisabled(), true);
        assert.equal(await conversion.isChecked(), false);
        assert.equal(await repair.isChecked(), false);
        assert.equal(await template.inputValue(), "v2");
        assert.equal(await runMode.inputValue(), "idle");
        await repair.check();
        await paperLimit.fill("10");
        const autoRefresh = page.locator("#history-auto-refresh");
        await autoRefresh.uncheck();
        Object.assign(historyRows[0], { state: "running", progress: "转换 HTML 报告模板 · 2/2",
          started_at: "2026-11-08T09:30:01Z",
          steps: historyRows[0].steps.map((step, index) => ({ ...step, state: index === 0 ? "succeeded" : "running" })),
        });
        await autoRefresh.check();
        await record.locator('li[aria-current="step"] progress:indeterminate').waitFor();
        assert.equal(await secondStep.getAttribute("value"), null);
        assert.equal(await stepCompletion.getAttribute("value"), "1");
        assert.equal(await stepCompletion.getAttribute("max"), "2");
        await autoRefresh.uncheck();
        historyRows[0].progress += " · 2/5";
        Object.assign(historyRows[0].steps[1], {
          progress_counts: { current: 2, total: 5 },
          progress_phase: "转换 HTML 报告模板 · 转换 demo-report.html → v1",
        });
        await autoRefresh.check();
        await record.locator('li[aria-current="step"] progress[value="2"]').waitFor();
        assert.equal(await secondStep.getAttribute("max"), "5");
        assert.equal(await record.locator('li[aria-current="step"] .history-record-progress').innerText(), "Converting demo-report.html → v1");
        assert.equal(await record.locator(".history-record-content > .history-record-progress").count(), 0);
        await autoRefresh.uncheck();
        Object.assign(historyRows[0], { state: "succeeded", progress: "2/2",
          started_at: "2026-11-08T09:30:01Z", completed_at: "2026-11-08T09:31:00Z",
          steps: historyRows[0].steps.map(({ key }) => ({ key, state: "succeeded" })),
        });
        await autoRefresh.check();
        await recordSummary.locator('[data-history-state="succeeded"]').waitFor();
        assert.equal(await paperLimit.inputValue(), "10");
        assert.equal(await record.locator(".history-record-section-heading span").innerText(), "2 of 2 complete");
        assert.deepEqual(await stepBars.evaluateAll((bars) => bars.map((bar) => bar.position)), [1, 1]);
        assert.equal(await record.locator(".history-record-progress").count(), 0);
        assert.deepEqual(await record.locator(".history-record-times time").evaluateAll((times) => times.map((time) => time.dateTime)),
          ["2026-11-08T09:30:01Z", "2026-11-08T09:31:00Z"]);
        const results = page.getByRole("region", { name: "Recent maintenance results" });
        await results.locator(".history-result-metrics").waitFor();
        assert.equal(await results.locator("summary, time").count(), 0);
        assert.deepEqual(await results.locator(".history-result-metrics dd").allTextContents(), ["18", "20", "20", "0"]);
        const sourceTable = results.getByRole("table", { name: "Source breakdown" });
        const sourceRows = sourceTable.locator("tbody tr");
        const pie = results.locator(".source-breakdown-pie");
        const pieGradient = () => pie.evaluate((element) => getComputedStyle(element).backgroundImage);
        const pieSwatches = () => sourceRows.locator(".source-breakdown-swatch").evaluateAll((swatches) =>
          swatches.map((swatch) => getComputedStyle(swatch).backgroundColor));
        assert.deepEqual(await sourceTable.getByRole("columnheader").allTextContents(), ["Source", "Count", "Share"]);
        assert.deepEqual(await sourceRows.evaluateAll((rows) => rows.map((row) => Array.from(row.cells, (cell) => cell.innerText.trim()))), [
          ["arxiv", "12", "60%"], ["openalex", "4", "20%"], ["nature", "3", "15%"],
          ["international_journal_of_quantum_information", "1", "5%"],
        ]);
        const lightGradient = await pieGradient();
        assert.match(lightGradient, /^conic-gradient\(/);
        assert.deepEqual(lightGradient.match(/\d+(?:\.\d+)?%/g), ["0%", "60%", "60%", "80%", "80%", "95%", "95%", "100%"]);
        const lightSwatches = await pieSwatches();
        assert.equal(new Set(lightSwatches).size, 4);
        assert(lightSwatches.every((color) => lightGradient.includes(color)), "Every legend color must match a pie slice");
        await page.locator("#theme-button").click();
        const darkGradient = await pieGradient();
        const darkSwatches = await pieSwatches();
        assert.notDeepEqual(lightSwatches, darkSwatches);
        assert(darkSwatches.every((color) => darkGradient.includes(color)));
        await page.locator("#theme-button").click();

        const columns = record.locator(".history-record-columns");
        const columnCount = () => columns.evaluate((element) => getComputedStyle(element).gridTemplateColumns.split(" ").length);
        assert.equal(await columnCount(), 2);
        for (const width of [390, 280]) {
          await page.setViewportSize({ width, height: 900 });
          assert.equal(await columnCount(), 1);
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
          assert(await sourceRows.evaluateAll((rows) => rows.every((row) =>
            Array.from(row.cells).every((cell) => cell.scrollWidth <= cell.clientWidth + 1))),
          "Source names, counts, and shares must fit inside their columns on narrow screens");
          assert((await pie.boundingBox()).y < (await sourceTable.boundingBox()).y, "The pie must stack above its legend on narrow screens");
          await recordSummary.press("Enter");
          await recordContent.waitFor({ state: "hidden" });
          await recordSummary.press("Enter");
          await recordContent.waitFor();
        }
        assert.equal(await results.locator(".history-result-metrics").evaluate((value) => getComputedStyle(value).gridTemplateColumns.split(" ").length), 2);
        await page.setViewportSize({ width: 1440, height: 900 });

        const initialHistorySources = historySources;
        const refreshSources = async (sources) => {
          await autoRefresh.uncheck();
          historySources = sources;
          await autoRefresh.check();
        };
        await refreshSources({ arxiv: 0, nature: 0 });
        await sourceTable.getByRole("row", { name: "arxiv 0 0%" }).waitFor();
        assert.equal(await pie.count(), 0);
        await refreshSources({});
        await sourceTable.waitFor({ state: "detached" });
        await refreshSources({ arxiv: 5, nature: 0 });
        await sourceTable.getByRole("row", { name: "arxiv 5 100%" }).waitFor();
        assert.deepEqual((await pieGradient()).match(/\d+(?:\.\d+)?%/g), ["0%", "100%"]);
        await refreshSources({ arxiv: 10000, ...Object.fromEntries(Array.from({ length: 15 }, (_, index) => [`source-${index + 1}`, 1])) });
        await sourceTable.getByRole("rowheader", { name: "source-15", exact: true }).waitFor();
        assert.equal(new Set(await pieSwatches()).size, 16);
        assert.equal(await sourceRows.filter({ hasText: "<0.1%" }).count(), 15);
        await refreshSources(initialHistorySources);
        await sourceTable.getByRole("row", { name: "arxiv 12 60%" }).waitFor();
      }
    }
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");

    await page.goto(`${base}/#configuration/scoring`);
    await page.locator(".field-help").first().waitFor();
    for (const [button, expected] of [
      ["#theme-button", "dark"], ["#palette-button", "blue-dark"], ["#theme-button", "blue"],
      ["#palette-button", "yellow"], ["#theme-button", "yellow-dark"], ["#theme-button", "yellow"], ["#palette-button", "light"],
    ]) {
      await page.locator(button).click();
      assert.equal(await page.locator("html").getAttribute("data-theme"), expected);
      assert.equal(await page.evaluate(() => localStorage.getItem("adr-modern-theme")), expected);
      const palette = await page.evaluate(() => {
        const style = getComputedStyle(document.documentElement);
        return Object.fromEntries(["--muted", "--muted-light", "--canvas", "--card", "--card-soft", "--soft"].map((key) => [key, style.getPropertyValue(key)]));
      });
      for (const textColor of ["--muted", "--muted-light"]) {
        for (const surface of ["--canvas", "--card", "--card-soft", "--soft"]) {
          const contrast = contrastRatio(palette[textColor], palette[surface]);
          assert(contrast >= 4.5, `${expected} ${textColor} on ${surface} has insufficient small-text contrast: ${contrast.toFixed(2)}:1`);
        }
      }
      if (process.env.ADR_LAYOUT_SCREENSHOT_DIR) {
        fs.mkdirSync(process.env.ADR_LAYOUT_SCREENSHOT_DIR, { recursive: true });
        await page.locator("#page-root > .section-card").first().screenshot({ animations: "disabled", path: path.join(process.env.ADR_LAYOUT_SCREENSHOT_DIR, `theme-${expected}-scoring.png`) });
      }
      if (["light", "blue", "yellow"].includes(expected)) {
        const colors = await page.evaluate(() => ({
          canvas: getComputedStyle(document.body).backgroundColor,
          card: getComputedStyle(document.querySelector(".section-card")).backgroundColor,
          sidebar: getComputedStyle(document.querySelector(".sidebar")).backgroundColor,
        }));
        assert.notEqual(colors.canvas, colors.card);
        assert.equal(colors.sidebar, colors.card);
      }
    }
    await page.evaluate(() => localStorage.setItem("adr-modern-theme", "blue-dark"));
    await page.goto(`${base}/?appearance=review#content/reports`);
    await page.locator('[data-scroll-select="daily:arxiv"]').waitFor();
    assert.equal(await page.locator("html").getAttribute("data-theme"), "blue-dark");
    assert.equal(await page.locator('meta[name="theme-color"]').getAttribute("content"), "#101820");

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${base}/#content/paper_search`);
    await page.locator("#search-score").waitFor();
    await page.waitForFunction(() => document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
    assert.equal(await page.locator("#brand-toggle").isVisible(), true);
    await page.locator(".brand-copy").waitFor({ state: "visible" });
    assert.equal(await page.locator("#group-navigation").isVisible(), false);
    assert.equal(await page.locator("#sidebar-actions").isVisible(), false);
    await page.locator("#brand-toggle").click();
    assert.equal(await page.locator("#brand-toggle").getAttribute("aria-expanded"), "true");
    await page.locator("#group-navigation").waitFor({ state: "visible" });
    await page.locator("#save-button").waitFor({ state: "visible" });
    await assertSidebarTools(page);
    await page.locator("#theme-button").click();
    assert.equal(await page.locator("html").getAttribute("data-theme"), "blue");
    await page.locator('[data-group="content"]').click();
    await page.waitForFunction(() => document.querySelector("#app").classList.contains("is-sidebar-collapsed"));
    assert.equal(await page.locator("#sidebar-actions").isVisible(), false);

    await page.goto(`${base}/#run/past_daily`);
    await page.locator(".metric-grid").waitFor();
    assert.equal(await page.locator(".metric-grid").evaluate((element) => getComputedStyle(element).gridTemplateColumns.split(" ").length), 2);
    await page.goto(`${base}/#configuration/api`);
    await page.locator('[data-llm-role-model="cheap"]').waitFor({ state: 'attached' });
    assert.equal(await page.locator(".llm-model-grid").evaluate((element) => getComputedStyle(element).gridTemplateColumns.split(" ").length), 1);
    await page.waitForFunction(() => {
      const container = document.querySelector("#top-tabs");
      const active = document.querySelector(".top-tab.is-active");
      const bounds = container.getBoundingClientRect();
      const tab = active.getBoundingClientRect();
      return tab.left >= bounds.left - 1 && tab.right <= bounds.right + 1;
    });
    for (const width of [390, 360, 320]) {
      await page.setViewportSize({ width, height: 844 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    }
    const sweepWidths = [280, 300, 320, 347, 390, 433, 479, 521, 569, 617, 659, 701, 743, 787, 819, 821, 853, 896, 947, 989, 1021, 1087, 1151, 1440];
    for (const route of ["run/daily_research", "configuration/api", "configuration/zotero", "content/reports", "system/history_tasks", "configuration/accounts", "system/analytics", "content/favorites"]) {
      await page.goto(`${base}/#${route}`);
      await page.locator(".page-header h1").waitFor();
      await page.waitForLoadState("networkidle");
      if (route === "system/history_tasks") {
        const openForm = page.getByRole("button", { name: "创建历史维护任务", exact: true });
        assert.equal(await page.locator("#history-task-form").isVisible(), false);
        await openForm.click();
        await page.locator("#history-task-form").waitFor();
        assert.equal(await openForm.getAttribute("aria-expanded"), "true");
        assert.deepEqual(await page.getByRole("table", { name: "来源分布" }).getByRole("columnheader").allTextContents(), ["来源", "数量", "占比"]);
      }
      for (const width of sweepWidths) {
        await page.setViewportSize({ width, height: 1024 });
        await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const layout = await page.evaluate(() => ({
          document: document.documentElement.scrollWidth,
          viewport: window.innerWidth,
          overflow: Array.from(document.querySelectorAll(".trend-chart, .analytics-statistics-card, .analytics-statistics-block, .analytics-range-control, .segmented-control, .history-task-entry, .history-form-layout, .history-step"))
            .filter((element) => element.scrollWidth > element.clientWidth + 1)
            .map((element) => ({ className: element.className, content: element.scrollWidth, viewport: element.clientWidth })),
        }));
        assert(layout.document <= layout.viewport + 1, `${route} overflows ${width}px viewport: ${JSON.stringify(layout)}`);
        assert.deepEqual(layout.overflow, [], `${route} has unintended horizontal scrolling outside tables at ${width}px`);
        if (width <= 820) {
          assert.equal(await page.locator("#app").evaluate((element) => getComputedStyle(element).display), "block");
        }
        if ([280, 320, 390, 896, 1440].includes(width)) {
          for (const wrapper of await page.locator(".table-wrap").all()) {
            await assertNativeTable(wrapper, { label: `${route} at ${width}px`, scroll: width === 320 });
          }
          for (const wrapper of await page.locator(".native-scroll-table").all()) await assertNativeScrollColumns(wrapper);
        }
        if (route === "configuration/accounts" && width === 320) {
          assert.equal(await page.locator("#accounts-content th").count(), 3);
          assert.equal(await page.locator("#accounts-content .pager").count(), 1);
        }
        if (route === "system/analytics") await assertReadableChart();
        if (route === "content/favorites" && [390, 1440].includes(width)) {
          const favoriteRegion = page.locator("#favorite-papers-region");
          assert.equal(await favoriteRegion.locator(".source-badge").count(), 5);
          await assertPageSizeControl(favoriteRegion, await page.locator("html").getAttribute("lang"), 5);
        }
        const captureLayout = (route === "system/analytics" && [390, 896].includes(width))
          || (route === "content/favorites" && [390, 1440].includes(width));
        if (process.env.ADR_LAYOUT_SCREENSHOT_DIR && captureLayout) {
          fs.mkdirSync(process.env.ADR_LAYOUT_SCREENSHOT_DIR, { recursive: true });
          await page.screenshot({
            animations: "disabled", fullPage: true,
            path: path.join(process.env.ADR_LAYOUT_SCREENSHOT_DIR, `${route.replace("/", "-")}-${width}.png`),
          });
        }
      }
    }
    await page.goto(`${base}/#system/analytics`);
    await page.locator(".trend-chart").waitFor();
    for (const language of ["zh-CN", "en"]) {
      await page.setViewportSize({ width: 1280, height: 960 });
      if (await page.locator("html").getAttribute("lang") !== language) {
        await page.locator("#language-button").click();
        await page.waitForFunction((expected) => document.documentElement.lang === expected, language);
        await page.locator(".trend-chart").waitFor();
      }
      for (const range of ["24h", "1y"]) {
        await page.locator(`[data-analytics-range="${range}"]`).click();
        await page.waitForFunction((expected) => !document.querySelector("#analytics-content").hasAttribute("aria-busy")
          && document.querySelector(".trend-labels span")?.textContent === expected, range === "24h" ? "11-06 00" : "2026-01");
        for (const width of [280, 390, 896]) {
          await page.setViewportSize({ width, height: 960 });
          await assertReadableChart();
          assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
          if (process.env.ADR_LAYOUT_SCREENSHOT_DIR && width === 390) {
            await page.locator(".trend-chart").screenshot({ animations: "disabled", path: path.join(process.env.ADR_LAYOUT_SCREENSHOT_DIR, `token-chart-${language}-${range}-${width}.png`) });
          }
        }
      }
    }
    await page.setViewportSize({ width: 1440, height: 960 });
    await page.locator("#language-button").click();
    await page.waitForFunction(() => document.documentElement.lang === "zh-CN");
    assert.equal(await page.locator(".group-icon svg").count(), 4);
    assert.deepEqual(pageErrors, []);
    await page.setViewportSize({ width: 1440, height: 960 });
    await page.goto(`${base}/#configuration/api`);
    await page.locator(".section-heading h2", { hasText: "第三方论文来源 API" }).waitFor();
    assert.equal(await page.locator('[data-page="zotero"]').count(), 0);
    const zoteroApiCard = page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "Zotero 文库 API" }) });
    assert.equal(await zoteroApiCard.count(), 1);
    assert.equal(await zoteroApiCard.locator('[data-field="ZOTERO_API_KEY"]').locator("xpath=..").locator(".field-help").count(), 0);
    assert.equal(await zoteroApiCard.locator('[data-field="ZOTERO_API_KEY"][data-scope="env"]').count(), 1);
    await zoteroApiCard.locator('[data-field="ZOTERO_API_KEY"]').fill("example-test-key");
    await zoteroApiCard.locator('[data-test-zotero]').click();
    await zoteroApiCard.locator('#zotero-test-result', { hasText: 'Zotero 连接正常。' }).waitFor();
    assert.equal(zoteroConnectionTests.at(-1)?.api_key, 'example-test-key');
    assert.match(await zoteroApiCard.locator('a[href="https://www.zotero.org/settings/keys/new"]').textContent(), /Zotero/);
    await page.locator("#save-button").click();
    await page.waitForFunction(() => document.querySelector('[data-field="ZOTERO_API_KEY"]')?.value === "");
    assert.equal(settingsSaves.at(-1)?.env?.ZOTERO_API_KEY, "example-test-key");
    assert.equal(await zoteroApiCard.locator('[data-field="ZOTERO_API_KEY"]').inputValue(), "");
    assert.match(await zoteroApiCard.locator('[data-field="ZOTERO_API_KEY"]').getAttribute("placeholder"), /已配置/);
    await page.locator('[data-page="zotero"]').waitFor();
    assert.equal((await page.locator('[data-page="zotero"]').textContent()).trim(), "Zotero");
    if (process.env.ADR_CAPTURE_ZOTERO_SCREENSHOTS === "1") {
      if (await page.locator("html").getAttribute("data-theme") === "blue") {
        await page.locator("#palette-button").click();
        await page.locator("#palette-button").click();
      }
      await page.locator("#toast").evaluate((element) => element.replaceChildren());
      await page.addStyleTag({ content: ".top-tabs, .top-tabs-frame { position: static !important; }" });
      await page.locator("#api-third-party").screenshot({ animations: "disabled", path: path.join(staticRoot, "../../../assets/webui_api_semantic_v4.png") });
    }
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    await page.waitForFunction(() => window.scrollY > 0);
    await page.goto(`${base}/#configuration/scoring`);
    await page.locator('[data-field="use_manual_keyword_library"]').waitFor();
    await page.waitForFunction(() => window.scrollY === 0);
    assert.equal(await page.locator('[data-field="use_manual_keyword_library"]').count(), 1);
    assert.equal(await page.locator('[data-field="use_reference_keyword_library"]').count(), 1);
    assert.equal(await page.locator('[data-field="use_zotero_keyword_library"]').count(), 1);
    assert.match(await page.locator('[data-field="use_zotero_keyword_library"]').locator("xpath=..").textContent(), /不影响资格或及格分/);
    assert(!/0 terms available|当前 0 个词条/.test(await page.locator('[data-field="use_manual_keyword_library"]').locator("xpath=..").textContent()));
    if (process.env.ADR_CAPTURE_ZOTERO_SCREENSHOTS === "1") {
      await page.locator("#toast").evaluate((element) => element.replaceChildren());
      await page.screenshot({ animations: "disabled", path: path.join(staticRoot, "../../../assets/webui_scoring_v4.png"), fullPage: true });
    }
    keywordSourceAvailability.reference.available = false;
    await page.locator("#keyword-source-status-refresh").click();
    await page.waitForFunction(() => document.querySelector('[data-field="use_reference_keyword_library"]') === null);
    assert.equal(await page.locator('[data-field="use_manual_keyword_library"]').count(), 1);
    assert.equal(await page.locator('[data-field="use_zotero_keyword_library"]').count(), 1);
    keywordSourceAvailability.reference.available = true;
    await page.locator("#keyword-source-status-refresh").click();
    await page.locator('[data-field="use_reference_keyword_library"]').waitFor();
    await page.goto(`${base}/#configuration/zotero`);
    assert.equal(await page.locator('[data-field="ZOTERO_API_KEY"]').count(), 0);
    await page.locator(".page-header h1").waitFor();
    await assertNoEmoji();
    assert.equal((await page.locator(".page-header h1").textContent()).trim(), "Zotero");
    assert.equal(await page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "文库连接" }) }).count(), 0);
    assert.equal(await page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "同步范围" }) }).count(), 1);
    assert.equal(await page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "旧版偏好信号" }) }).count(), 0);
    assert(!/旧版偏好信号|预览同步|确认导入偏好|清除已导入偏好/.test(await page.locator("#page-root").innerText()));
    await page.locator('[data-zotero-collection="ROOT0001"]').waitFor();
    assert.deepEqual(zoteroMetadataRequests.libraries.at(-1), {});
    assert.deepEqual(zoteroMetadataRequests.collections.at(-1), { kind: "user", library_id: "123" });
    await page.locator("#zotero-load").click();
    await page.waitForFunction(() => !document.querySelector("#zotero-load").disabled
      && document.querySelector('[data-zotero-collection="ROOT0001"]'));
    assert.deepEqual(zoteroMetadataRequests.collections.at(-1), { kind: "user", library_id: "123", refresh: "true" });
    assert.equal(await page.locator("#zotero-library").inputValue(), "user:123");
    assert.equal(await page.locator("#zotero-library option").count(), 2);
    assert(await page.locator("#zotero-library-field").isVisible());
    assert.equal(await page.locator('[data-field="zotero_library_id"]').count(), 0);
    const collectionRoot = page.locator('[data-zotero-collection-node="ROOT0001"]');
    const collectionChild = page.locator('[data-zotero-collection-node="CHILD001"]');
    assert(await collectionRoot.locator('[data-zotero-collection="ROOT0001"]').isChecked());
    assert.equal(await collectionChild.isVisible(), false);
    assert(await page.locator('[data-zotero-collection-node="ORPHAN01"]').isVisible());
    assert(await page.locator('[data-zotero-collection-node="CYCLE002"]').isVisible());
    assert.match(await page.locator(".section-card", { has: page.locator(".section-heading h2", { hasText: "同步范围" }) }).innerText(), /勾选父文件夹会包含其子文件夹/);
    assert.match(await page.locator('[data-card-id="zotero:报告收藏"]').innerText(), /仅在报告中点击「收入 Zotero」时写入/);
    const rootToggle = collectionRoot.locator(":scope > .zotero-collection-row [data-zotero-collection-toggle]");
    await rootToggle.click();
    assert.equal(await rootToggle.getAttribute("aria-expanded"), "true");
    assert(await collectionChild.isVisible());
    const childToggle = collectionChild.locator(":scope > .zotero-collection-row [data-zotero-collection-toggle]");
    await childToggle.click();
    assert(await page.locator('[data-zotero-collection-node="GRAND001"]').isVisible());
    await collectionChild.locator('[data-zotero-collection="CHILD001"]').check();
    await childToggle.click();
    assert.equal(await page.locator('[data-zotero-collection-node="GRAND001"]').isVisible(), false);
    await rootToggle.click();
    assert.equal(await collectionChild.isVisible(), false);
    assert.match(await collectionRoot.locator(":scope > .zotero-collection-row [data-selected-descendants]").innerText(), /1 个已选子文件夹/);
    assert(await collectionRoot.locator('[data-zotero-collection="ROOT0001"]').isChecked());
    await page.locator("#zotero-library").selectOption("group:7");
    await page.locator('[data-zotero-collection="GROUP001"]').waitFor();
    assert.deepEqual(zoteroMetadataRequests.collections.at(-1), { kind: "group", library_id: "7" });
    assert.equal(await page.locator("#zotero-library").inputValue(), "group:7");
    assert(await page.locator('[data-zotero-collection="GROUP002"]').isHidden());
    await page.locator("#zotero-library").selectOption("user:123");
    await page.locator('[data-zotero-collection="ROOT0001"]').waitFor();
    await page.locator('[data-zotero-collection="ROOT0001"]').check();
    await page.locator("#zotero-save-collection").selectOption("ROOT0001");
    await page.locator("#save-button").click();
    await page.waitForFunction(() => document.querySelector("#save-button")?.classList.contains("has-unsaved") === false);
    assert.equal(settingsSaves.at(-1)?.config?.zotero_save_collection_key, "ROOT0001");
    assert.deepEqual(settingsSaves.at(-1)?.config?.zotero_collection_keys, ["ROOT0001"]);
    zoteroScreenshotFixture = true;
    zoteroLibraryFixture = "single";
    await page.locator("#zotero-refresh-libraries").click();
    await page.locator("#zotero-library-summary").waitFor({ state: "visible" });
    assert(await page.locator("#zotero-library-summary").isVisible());
    assert.match(await page.locator("#zotero-library-summary").innerText(), /个人文库/);
    assert.equal(await page.locator("#zotero-library-field").isVisible(), false);
    assert.equal(await page.locator("#zotero-library").inputValue(), "user:123");
    await page.waitForFunction(() => document.querySelector("#zotero-refresh-libraries")?.disabled === false
      && document.querySelector('[data-zotero-collection="CHILD002"]'));
    assert.deepEqual(zoteroMetadataRequests.libraries.at(-1), { refresh: "true" });
    assert.deepEqual(zoteroMetadataRequests.collections.at(-1), { kind: "user", library_id: "123" });
    const screenshotRoot = page.locator('[data-zotero-collection-node="ROOT0001"]');
    const screenshotRootToggle = screenshotRoot.locator(":scope > .zotero-collection-row [data-zotero-collection-toggle]");
    await screenshotRootToggle.click();
    await page.locator('[data-zotero-collection="CHILD001"]').waitFor({ state: "visible" });
    await page.locator('[data-zotero-collection="CHILD002"]').waitFor({ state: "visible" });
    assert.equal(await page.locator('[data-zotero-collection-node="GRAND001"]').count(), 0);
    if (process.env.ADR_CAPTURE_ZOTERO_SCREENSHOTS === "1") {
      await page.locator("#toast").evaluate((element) => element.replaceChildren());
      const scopeCard = page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "同步范围" }) });
      await scopeCard.screenshot({ animations: "disabled", path: path.join(staticRoot, "../../../assets/webui_zotero_scope_v4.png") });
    }
    await screenshotRootToggle.click();
    assert.equal(await page.locator('[data-zotero-collection="CHILD001"]').isVisible(), false);
    zoteroScreenshotFixture = false;
    zoteroLibraryFixture = "multiple";
    await page.locator("#zotero-refresh-libraries").click();
    await page.waitForFunction(() => !document.querySelector("#zotero-library-field")?.hidden
      && Array.from(document.querySelector("#zotero-library")?.options || []).some((option) => option.value === "group:7"));
    await page.locator("#zotero-keyword-sync").waitFor();
    await page.locator("#zotero-keyword-library .table-wrap tbody tr").first().waitFor();
    const zoteroKeywordCard = page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "Zotero 关键词库" }) });
    assert.equal(await zoteroKeywordCard.count(), 1);
    const zoteroReadLimit = page.locator('[data-field="zotero_max_papers_per_sync"]');
    assert.equal(await zoteroReadLimit.inputValue(), '100');
    assert.equal(await zoteroReadLimit.getAttribute('min'), '1');
    assert.equal(await zoteroReadLimit.getAttribute('max'), '2000');
    assert.equal(await zoteroReadLimit.getAttribute('step'), '1');
    for (const value of ['0', '2001', '1.5']) {
      await zoteroReadLimit.fill(value);
      assert.equal(await zoteroReadLimit.evaluate((input) => input.checkValidity()), false);
    }
    await zoteroReadLimit.fill('37');
    assert.equal(await zoteroKeywordCard.locator('[data-save-hint]').isVisible(), true);
    await page.locator('#save-button').click();
    await page.waitForFunction(() => !document.querySelector('#save-button').classList.contains('has-unsaved'));
    assert.equal(settingsSaves.at(-1).config.zotero_max_papers_per_sync, 37);
    assert.equal(currentConfig.zotero_max_terms_per_item, 12);
    assert.equal(currentConfig.daily_max_papers_per_run, 5);
    await page.reload();
    await page.waitForFunction(() => document.querySelector('[data-field="zotero_max_papers_per_sync"]')?.value === '37');
    await page.locator('#zotero-keyword-library .table-wrap tbody tr').first().waitFor();
    const zoteroKeywordLibrary = page.locator("#zotero-keyword-library");
    const zoteroRows = zoteroKeywordLibrary.locator("tbody tr");
    const zoteroPage = async (pageNumber, pageSize, firstTerm, rowCount = pageSize) => {
      await zoteroRows.first().filter({ hasText: firstTerm }).waitFor();
      await zoteroKeywordLibrary.locator(`.page-size-control [data-page-size="${pageSize}"][aria-pressed="true"]`).waitFor();
      const query = new URLSearchParams(zoteroKeywordLibraryRequests.at(-1));
      assert.equal(query.get("page"), String(pageNumber));
      assert.equal(query.get("page_size"), String(pageSize));
      assert.equal(await zoteroRows.count(), rowCount);
      await assertPageSizeControl(zoteroKeywordLibrary, "zh", pageSize);
    };
    assert.equal(await zoteroKeywordCard.locator('[data-save-hint]').isVisible(), false);
    assert.equal(await page.locator("#zotero-keyword-library .native-scroll-table").count(), 0);
    assert.equal(await page.locator("#zotero-keyword-library .table-wrap table").count(), 1);
    assert.equal(await page.locator("#zotero-keyword-library .table-wrap .pager").count(), 1);
    await zoteroPage(1, 5, "quantum sensing");
    await page.evaluate(() => { window.zoteroKeywordTable = document.querySelector("#zotero-keyword-library .table-wrap"); });
    await page.locator("#zotero-keyword-refresh").click();
    await page.waitForFunction(() => !document.querySelector("#zotero-keyword-library")?.hasAttribute("aria-busy"));
    await page.waitForFunction(() => document.querySelector("#zotero-keyword-refresh")?.disabled === false);
    assert.equal(await page.evaluate(() => window.zoteroKeywordTable === document.querySelector("#zotero-keyword-library .table-wrap")), true);
    await page.locator("#zotero-keyword-sync").click();
    await page.locator("#zotero-keyword-sync-status", { hasText: "1 / 2 篇文献" }).waitFor();
    const zoteroProgress = page.locator("#zotero-keyword-sync-status").getByRole("progressbar");
    assert.equal(await zoteroProgress.getAttribute("value"), "1");
    assert.equal(await zoteroProgress.getAttribute("max"), "2");
    assert.match(await page.locator("#zotero-keyword-sync-status").innerText(), /已复用 1 篇文献，重新提取 0\/1 篇文献/);
    await page.locator("#language-button").click();
    await page.locator("#zotero-keyword-sync-status", { hasText: "Reused 1 papers, re-extracted 0/1 papers" }).waitFor();
    assert(!/[\u4e00-\u9fff]/.test(await page.locator("#zotero-keyword-sync-status").innerText()));
    zoteroKeywordSyncStatus = { ...zoteroKeywordSyncStatus, state: "failed", error_summary: "Zotero 关键词提取模型调用失败。 已缓存 1 篇文献的提取结果，重试将继续处理剩余文献。" };
    await page.locator("#zotero-sync-refresh").click();
    await page.locator("#zotero-keyword-sync-status .issue-box", { hasText: "Retry to continue with the remaining papers." }).waitFor();
    assert(!/[\u4e00-\u9fff]/.test(await page.locator("#zotero-keyword-sync-status .issue-box").innerText()));
    zoteroKeywordSyncStatus = {
      ...zoteroKeywordSyncStatus, state: "interrupted",
      progress: { ...zoteroKeywordSyncStatus.progress, phase: "interrupted" },
      error_summary: "Zotero 关键词同步已中断；旧关键词库和已完成的提取缓存已保留，可重新同步继续处理。",
    };
    await page.locator("#zotero-sync-refresh").click();
    await page.locator("#zotero-keyword-sync-status", { hasText: "Sync interrupted" }).waitFor();
    assert.match(await page.locator("#zotero-keyword-sync-status").innerText(), /Start another sync to continue/);
    assert.equal(await zoteroProgress.getAttribute("value"), "1");
    assert.equal(await zoteroProgress.locator("..").getAttribute("data-progress-state"), "interrupted");
    assert.equal(await page.locator("#zotero-keyword-sync").isEnabled(), true);
    await page.locator("#language-button").click();
    await page.locator("#zotero-keyword-sync-status", { hasText: "同步已中断" }).waitFor();
    assert.match(await page.locator("#zotero-keyword-sync-status").innerText(), /1 \/ 2 篇文献/);
    assert.deepEqual(zoteroKeywordSyncRequests.at(-1), { args: {} });
    assert(zoteroKeywordLibraryRequests.some((query) => new URLSearchParams(query).get("source") === "zotero"));
    zoteroKeywordSyncStatus = { state: "succeeded", request_id: "zks1", created_at: "2026-09-26T12:00:00Z", started_at: "2026-09-26T12:00:01Z", updated_at: "2026-09-26T12:00:05Z", finished_at: "2026-09-26T12:00:05Z", error_summary: "", progress: { phase: "completed", collections: 1, papers_total: 2, papers_reextracted: 1, papers_reused: 1, terms_total: 4 }, result_summary: "1 个文件夹，2 篇文献，4 个词条，1 篇重新提取，1 篇复用" };
    await page.locator("#zotero-sync-refresh").click();
    await page.locator("#zotero-keyword-sync-status .status-dot.succeeded").waitFor();
    assert.match(await page.locator("#zotero-keyword-sync-status").innerText(), /1 个文件夹.*2 篇文献.*4 个词条/);
    assert.match(await page.locator("#zotero-keyword-sync-status").innerText(), /2 \/ 2 篇文献/);
    assert.equal(await zoteroProgress.evaluate((bar) => bar.position), 1);
    const fullZoteroSyncStatus = zoteroKeywordSyncStatus;
    zoteroKeywordSyncStatus = { ...fullZoteroSyncStatus, result_summary: '本次限量同步完成：1 个文件夹，2 篇文献，4 个词条，1 篇重新提取，1 篇复用。已达本次读取上限（37 篇）；未读取的旧文献已保留。可提高上限或缩小文件夹范围后再次同步。' };
    await page.locator('#zotero-sync-refresh').click();
    await page.locator('#zotero-keyword-sync-status', { hasText: '本次限量同步完成' }).waitFor();
    await page.locator('#language-button').click();
    await page.locator('#zotero-keyword-sync-status', { hasText: 'Limited sync completed' }).waitFor();
    const limitedSyncText = await page.locator('#zotero-keyword-sync-status').innerText();
    assert.match(limitedSyncText, /per-sync read limit \(37 papers\)/);
    assert.match(limitedSyncText, /unread papers are preserved/);
    assert(!/[\u4e00-\u9fff]/.test(limitedSyncText), limitedSyncText);
    assert.match(await zoteroReadLimit.locator('xpath=..').innerText(), /Maximum papers to read/);
    await page.setViewportSize({ width: 390, height: 844 });
    assert.equal(await zoteroReadLimit.inputValue(), '37');
    const zoteroLimitLayout = await zoteroReadLimit.evaluate((input) => {
      const box = input.getBoundingClientRect();
      return { left: box.left, right: box.right, width: innerWidth, documentWidth: document.documentElement.scrollWidth };
    });
    assert(zoteroLimitLayout.left >= 0 && zoteroLimitLayout.right <= zoteroLimitLayout.width);
    assert(zoteroLimitLayout.documentWidth <= zoteroLimitLayout.width + 1);
    await assertPageSizeControl(zoteroKeywordLibrary, "en", 5);
    await page.setViewportSize({ width: 1440, height: 960 });
    await page.locator('#language-button').click();
    await page.locator('#zotero-keyword-sync-status', { hasText: '本次限量同步完成' }).waitFor();
    zoteroKeywordSyncStatus = fullZoteroSyncStatus;
    await page.locator('#zotero-sync-refresh').click();
    await page.waitForFunction(() => !document.querySelector('#zotero-keyword-sync-status')?.textContent.includes('限量同步'));
    if (process.env.ADR_CAPTURE_ZOTERO_SCREENSHOTS === "1") {
      await page.locator("#toast").evaluate((element) => element.replaceChildren());
      await zoteroKeywordCard.screenshot({ animations: "disabled", path: path.join(staticRoot, "../../../assets/webui_zotero_keywords_v4.png") });
    }
    const zoteroNext = zoteroKeywordLibrary.locator("[data-zotero-keyword-page='2']");
    const zoteroPrevious = zoteroKeywordLibrary.locator("[data-zotero-keyword-page='1']");
    await zoteroNext.click();
    await zoteroPage(2, 5, "quantum measurement");
    await zoteroKeywordLibrary.locator('.page-size-control [data-page-size="10"]').click();
    await zoteroPage(1, 10, "quantum sensing");
    await zoteroNext.click();
    await zoteroPage(2, 10, "sparse reconstruction");
    await zoteroKeywordLibrary.locator('.page-size-control [data-page-size="20"]').click();
    await zoteroPage(1, 20, "quantum sensing");
    await zoteroNext.click();
    await zoteroPage(2, 20, "Fixture keyword 10", 1);
    assert.equal(await zoteroKeywordLibrary.locator("[data-zotero-keyword-page='3']").isDisabled(), true);
    await zoteroPrevious.click();
    await zoteroPage(1, 20, "quantum sensing");
    await zoteroNext.click();
    await zoteroPage(2, 20, "Fixture keyword 10", 1);
    await page.locator("#zotero-keyword-query").fill("slow");
    await page.locator("#zotero-keyword-search-form").locator("button[type='submit']").click();
    await page.locator("#zotero-keyword-query").fill("Alice");
    await page.locator("#zotero-keyword-search-form").locator("button[type='submit']").click();
    await page.waitForFunction(() => document.querySelector("#zotero-keyword-library tbody tr")?.textContent.includes("Alice Chen"));
    await page.waitForTimeout(180);
    assert.match(await page.locator("#zotero-keyword-library tbody tr").first().innerText(), /Alice Chen/);
    assert(!/stale response/.test(await page.locator("#zotero-keyword-library tbody tr").first().innerText()));
    let keywordQuery = new URLSearchParams(zoteroKeywordLibraryRequests.at(-1));
    assert.equal(keywordQuery.get("q"), "Alice");
    assert.equal(keywordQuery.get("page"), "1");
    assert.equal(keywordQuery.get("page_size"), "20");
    await assertPageSizeControl(zoteroKeywordLibrary, "zh", 20);
    await page.locator("#zotero-keyword-type").selectOption("author");
    await page.waitForFunction(() => document.querySelector("#zotero-keyword-library tbody tr")?.textContent.includes("Alice Smith"));
    keywordQuery = new URLSearchParams(zoteroKeywordLibraryRequests.at(-1));
    assert.equal(keywordQuery.get("term_type"), "author");
    assert.equal(keywordQuery.get("q"), "Alice");
    await page.goto(`${base}/#content/reports`);
    await page.locator('[data-scroll-select="supplement:arxiv"] summary').click();
    await page.locator('[data-report-id="s2"]').click();
    await page.locator(".report-file-info", { hasText: supplements[1].name }).waitFor();
    const iframe = page.frameLocator(".report-frame");
    await iframe.locator(".adr-report-zotero-btn").waitFor();
    assert.equal(await iframe.locator(".adr-report-zotero-btn svg").count(), 1);
    assert.match(await iframe.locator(".card.pass").innerText(), /Low-field calibration for compact quantum sensors[\s\S]*simulated low-field measurements/);
    assert.equal(await iframe.locator(".adr-report-mark-btn").count(), 2);
    assert.equal(await iframe.locator(".adr-report-mark-btn svg").count(), 2);
    assert(!/\p{Extended_Pictographic}/u.test(await iframe.locator("body").innerText()));
    await assertNoEmoji();
    if (process.env.ADR_CAPTURE_ZOTERO_SCREENSHOTS === "1") {
      await page.locator("#toast").evaluate((element) => element.replaceChildren());
      await iframe.locator(".card.pass").screenshot({ animations: "disabled", path: path.join(staticRoot, "../../../assets/webui_zotero_report_v4.png") });
    }
    await iframe.locator(".adr-report-zotero-btn").click();
    const zoteroSaveToast = page.locator(".toast.success", { hasText: /PDF 附件已附加|PDF attachment added/ }).last();
    await zoteroSaveToast.waitFor();
    assert.match(await zoteroSaveToast.textContent(), /Zotero.*(条目已保存|Item saved).*(PDF 附件已附加|PDF attachment added)/);
    assert.deepEqual(zoteroSavedPapers.at(-1), { report_token: "s2", source: "arxiv", paper_id: "2609.00001" });
    assert.equal(await iframe.locator(".adr-report-zotero-btn").isDisabled(), true);
    await page.goto(`${base}/#configuration/zotero`);
    await page.locator("#language-button").click();
    await page.locator(".page-header h1", { hasText: "Zotero" }).waitFor();
    // The title and localized heading can precede the asynchronous directory
    // response. Check the completed collection view rather than its placeholder.
    await page.locator(".section-heading h2", { hasText: /^Sync scope$/ }).waitFor();
    await page.locator('#zotero-collections [data-zotero-collection]').first().waitFor();
    const zoteroEnglishText = await page.locator("#page-root").innerText();
    assert(!/[\u4e00-\u9fff]/.test(zoteroEnglishText), zoteroEnglishText);
    assert(!/Legacy Preference Signals|Preview sync|Confirm preference import|Clear imported preferences/.test(zoteroEnglishText));
    await page.goto(`${base}/#configuration/scoring`);
    await page.locator(".section-heading h2", { hasText: "Keyword library sources" }).waitFor();
    const scoringEnglishText = await page.locator("#page-root").innerText();
    assert(!/[\u4e00-\u9fff]/.test(scoringEnglishText), scoringEnglishText);
    await page.goto(`${base}/#configuration/api`);
    await page.locator(".section-heading h2", { hasText: "Third-party paper source APIs" }).waitFor();
    assert(!/[\u4e00-\u9fff]/.test(await page.locator("#api-third-party").innerText()));
    const llmEnglishText = await llmCard.innerText();
    assert(!/[\u4e00-\u9fff]/.test(llmEnglishText), llmEnglishText);
    const zoteroApiCardEnglish = page.locator("section.section-card", { has: page.locator(".section-heading h2", { hasText: "Zotero Library API" }) });
    assert(!/[\u4e00-\u9fff]/.test(await zoteroApiCardEnglish.innerText()));
    assert(!/[\u4e00-\u9fff]/.test(await page.locator('[data-field="ZOTERO_API_KEY"]').getAttribute("placeholder")));
    await page.goto(`${base}/#content/reports`);
    assert.equal(await iframe.locator(".adr-report-zotero-btn").getAttribute("title"), "Save to Zotero");
    await page.goto(`${base}/#configuration/zotero`);
    zoteroErrorMode = true;
    await page.locator("#zotero-load").click();
    await page.locator(".toast.error", { hasText: "Zotero returned HTTP 503" }).last().waitFor();
    assert(!/[\u4e00-\u9fff]/.test(await page.locator(".toast.error").last().textContent()));
    zoteroErrorMode = false;
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(`${base}/#configuration/api`);
    await page.locator('[data-field="ZOTERO_API_KEY"]').waitFor();
    const apiMobileWidth = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: window.innerWidth }));
    assert(apiMobileWidth.document <= apiMobileWidth.viewport + 1, `API page overflows a narrow screen: ${JSON.stringify(apiMobileWidth)}`);
    await page.goto(`${base}/#configuration/zotero`);
    await page.locator("#zotero-load").waitFor();
    await page.locator("#zotero-keyword-library .table-wrap table").waitFor();
    const mobileWidth = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: window.innerWidth }));
    assert(mobileWidth.document <= mobileWidth.viewport + 1, `Zotero page overflows a narrow screen: ${JSON.stringify(mobileWidth)}`);
    await assertNativeTable(page.locator(".zotero-keyword-table"), { columns: 5, label: "Zotero keyword library", scroll: true });
    assert(!/[\u4e00-\u9fff]/.test((await page.locator(".zotero-keyword-table th").allInnerTexts()).join(" ")));
    await page.goto(`${base}/#configuration/scoring`);
    await page.locator('[data-field="use_zotero_keyword_library"]').waitFor();
    const scoringMobileWidth = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: window.innerWidth }));
    assert(scoringMobileWidth.document <= scoringMobileWidth.viewport + 1, `Scoring page overflows a narrow screen: ${JSON.stringify(scoringMobileWidth)}`);
    await page.goto(`${base}/#content/reports`);
    await iframe.locator(".adr-report-zotero-btn").waitFor();
    assert.equal(await iframe.locator(".adr-report-zotero-btn svg").count(), 1);
    const mobileReportWidth = await page.evaluate(() => ({ document: document.documentElement.scrollWidth, viewport: window.innerWidth }));
    assert(mobileReportWidth.document <= mobileReportWidth.viewport + 1, `Report page overflows a narrow screen: ${JSON.stringify(mobileReportWidth)}`);
    const mobileFrameWidth = await iframe.locator("html").evaluate((element) => ({ document: element.scrollWidth, viewport: element.clientWidth }));
    assert(mobileFrameWidth.document <= mobileFrameWidth.viewport + 1, `Report content overflows its narrow frame: ${JSON.stringify(mobileFrameWidth)}`);
    await page.emulateMedia({ reducedMotion: "reduce" });
    await recordPageAnimations(page);
    await page.goto(`${base}/#content/paper_search`);
    await page.locator("#search-score").waitFor();
    const reducedMotionDuration = await page.locator(".page-header").evaluate((element) => {
      const value = getComputedStyle(element).animationDuration;
      return value.endsWith("ms") ? parseFloat(value) : parseFloat(value) * 1000;
    });
    assert(reducedMotionDuration <= 0.011);
    assert.equal(await page.evaluate(() => window.__pageAnimations.filter((animation) => animation.id === "page-root").length), 0, "Reduced motion must skip animated page entrance");
    assert.deepEqual(pageErrors, []);
    if (process.env.ADR_README_SCREENSHOT_DIR) {
      // Opt-in documentation captures reuse this smoke's synthetic API layer.
      // A fresh document keeps interaction-test aliases, credentials and errors out
      // of published screenshots. No application CSS or markup is replaced.
      const destination = path.resolve(process.env.ADR_README_SCREENSHOT_DIR);
      assert(destination.startsWith('/tmp/'), 'README screenshots must stay in a disposable test directory');
      fs.mkdirSync(destination, { recursive: true });
      const capturePage = page;
      const captureErrors = [];
      capturePage.on('pageerror', (error) => captureErrors.push(error.message));
      await capturePage.addInitScript(() => {
        localStorage.clear();
        localStorage.setItem('adr-modern-language', 'zh');
        localStorage.setItem('adr-modern-theme', 'light');
      });
      await capturePage.emulateMedia({ reducedMotion: 'reduce' });
      const screenshotConfig = {
        daily_max_papers_per_run: 5, daily_run_time: '08:00',
        score_strategy: 'core_relevance_v2', core_relevance_threshold: 6,
        core_keyword_min_score: 7, reference_ranking_weight: 0.25, max_score_per_keyword: 10,
        primary_keywords: ['quantum sensing', 'sensor fusion'],
        use_manual_keyword_library: true, use_reference_keyword_library: true, use_zotero_keyword_library: true,
        zotero_library_kind: 'user', zotero_library_id: '123', zotero_collection_keys: ['ROOT0001'],
        zotero_save_collection_key: 'ROOT0001', zotero_keywords_enabled: true,
        zotero_auto_sync_enabled: true, zotero_sync_frequency: 'weekly', zotero_max_terms_per_item: 12, zotero_max_papers_per_sync: 100,
        legacy_import_full_repair_enabled: true, history_maintenance_max_papers_per_run: 5,
        history_maintenance_run_mode: 'idle',
        llm_workspace: {
          version: 1,
          api_providers: [
            { id: 'api_openai', name: 'OpenAI', base_url: 'https://api.example.com/v1', models: ['gpt-5.5-mini', 'gpt-5.5'] },
            { id: 'api_gateway', name: 'Research Gateway', base_url: 'https://llm.example.com/v1', models: ['research-model'] },
          ],
          subscription_models: { c1: ['gpt-5.5', 'gpt-5.5-mini'] },
          roles: {
            cheap: { auth_mode: 'api_key', provider_id: 'api_openai', model: 'gpt-5.5-mini' },
            smart: { auth_mode: 'subscription', provider_id: '', model: 'gpt-5.5' },
          },
        },
      };
      const captureJson = (route, payload) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(payload) });
      await capturePage.route('**/api/i18n', (route) => captureJson(route, { items: catalogueTranslations }));
      await capturePage.route('**/api/settings', (route) => captureJson(route, {
        config: screenshotConfig, env: {}, secrets: { ZOTERO_API_KEY: true }, builtin_sources: [], current_version: '5.0',
      }));
      await capturePage.route('**/api/auth/status', (route) => captureJson(route, {
        enabled: true, authenticated: true, configured: true, username: 'researcher', role: 'owner', capabilities: roleCapabilities('owner'),
      }));
      const screenshotAccount = { provider: 'openai_siwc', client_id: 'c1', label: 'Research account', registration_label: '', connected: true, authorized: true, active: true };
      await capturePage.route('**/api/subscriptions/status', (route) => captureJson(route, {
        accounts: [screenshotAccount, { provider: 'openai_siwc', client_id: 'c2', label: 'Reading account', registration_label: '', connected: true, authorized: true, active: false }], active: screenshotAccount, local_browser_login_available: false,
      }));
      await capturePage.route('**/api/status/daily', (route) => captureJson(route, {
        can_start: false, is_active: true, can_stop: true, stop_kind: 'daily',
        task: { state: 'running', label: '每日研究', phase: '评分筛选', total: 5, current: 3,
          started_at: '2026-11-08T08:00:00', counters: { registered: 5, scored: 3, analyzed: 2, completed: 2, failed: 0 } },
        queue: { pending: 0, retry: 0 },
        relevant_locks: [{ name: 'daily_research.lock', pid: 5317 }],
        live_log: { name: 'daily_research_demo.log', content: '08:00:00 | INFO | Scanning arXiv\n08:00:06 | INFO | Registered 5 papers\n08:00:12 | INFO | Scored 3 of 5 papers' },
      }));
      await capturePage.route('**/api/history', (route) => captureJson(route, {
        status: { is_active: true, task: {
          state: 'running', label: 'HTML 报告模板转换', phase: '转换 HTML 报告模板', started_at: '2026-11-08T09:00:00',
          current: 2, total: 5,
        } },
        tasks: [{
          request_id: 'history-demo', mode: 'history_maintenance', state: 'running',
          created_at: '2026-11-08T08:59:00', started_at: '2026-11-08T09:00:00',
          progress: '转换 HTML 报告模板 · 2/2 · 2/5', args: { steps: ['history_data_repair', 'history_html_template_convert'],
            run_mode: 'idle', max_papers_per_step: 20, target_version: 'v2' },
          steps: [
            { key: 'history_data_repair', state: 'succeeded' },
            {
              key: 'history_html_template_convert', state: 'running', progress_counts: { current: 2, total: 5 },
              progress_phase: '转换 HTML 报告模板 · 转换 demo-report.html → v2',
            },
          ],
        }],
        last_import: { reports_scanned: 4, cards_found: 20, cards_selected: 20, delivered_ledger_rows: 20,
          backlog_queued: 0, missing_cards: 0, missing_tldr: 0, missing_translation: 0, missing_analysis: 0,
          full_repair_enabled: true, finished_at: '2026-11-08T08:30:00', source_breakdown: { arxiv: 12, openalex: 4, nature: 3, quantum: 1 } },
        last_url_repair: { scanned_files: 3, changed_files: 1, changed_links: 2, finished_at: '2026-11-08T08:35:00', issues: [] },
      }));
      await capturePage.route('**/api/zotero/sync/status', (route) => captureJson(route, {
        state: 'succeeded', request_id: 'demo-sync', started_at: '2026-11-08T09:00:00', finished_at: '2026-11-08T09:00:05',
        progress: { phase: 'completed', collections: 1, papers_total: 4, papers_reextracted: 1, papers_reused: 3, terms_total: 4 },
        result_summary: '1 个文件夹，4 篇文献，4 个词条，1 篇重新提取，3 篇复用',
      }));
      await capturePage.route('**/api/zotero/keyword-library?*', async (route) => {
        const items = [
          ['quantum sensing', 'keyword', 'Compact sensors for low-field measurements', 0.9],
          ['sensor fusion', 'keyword', 'Distributed sensor fusion methods', 0.85],
          ['Alice Smith', 'author', 'Laboratory methods for quantum devices', 0.88],
          ['spectral estimation', 'keyword', 'Spectral estimation for portable sensors', 0.76],
        ].map(([term, term_type, item_title, weight], index) => ({ term, term_type, item_title, weight,
          items: 1, observed_at: '2026-11-08T09:00:00', source: 'zotero', scope_key: 'user:123:ROOT0001', item_key: `item:DEMO000${index + 1}` }));
        const pageSize = Number(new URL(route.request().url()).searchParams.get("page_size"));
        await captureJson(route, { items, total: items.length, page: 1, page_size: pageSize, pages: 1 });
      });
      await capturePage.route('**/api/analytics?*', async (route) => {
        const series = Array.from({ length: 7 }, (_, index) => ({ bucket: `2026-11-0${index + 1}`,
          prompt: 12000 + index * 1200, cached_prompt: 6000 + index * 900,
          completion: 3200 + index * 250, total: 21200 + index * 2350, runs: 1 }));
        const summary = Object.fromEntries(['prompt', 'cached_prompt', 'completion', 'total', 'runs']
          .map((key) => [key, series.reduce((total, row) => total + row[key], 0)]));
        await captureJson(route, { available: true, summary,
          window: { start: '2026-11-01T00:00:00', end: '2026-11-08T00:00:00', bucket: 'day' }, series,
          heatmap_daily: series.map(({ bucket, ...usage }) => ({ date: bucket, ...usage })),
          models: ['gpt-5.5-mini', 'gpt-5.5'].map((model, index) => ({ model,
            ...Object.fromEntries(['prompt', 'cached_prompt', 'completion', 'total'].map((key) => [key, summary[key] * (index ? 0.6 : 0.4)])) })),
        });
      });
      await capturePage.route('**/*', (route) => {
        if (new URL(route.request().url()).origin !== base) return route.abort();
        return route.fallback();
      });
      const captures = [];
      const capture = async (name, selector) => {
        await capturePage.setViewportSize({ width: 1440, height: 1100 });
        const target = capturePage.locator(selector);
        await target.scrollIntoViewIfNeeded();
        await capturePage.evaluate(() => document.fonts.ready);
        await capturePage.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        let bounds = await target.boundingBox();
        await capturePage.setViewportSize({ width: 1440, height: Math.max(1100, Math.ceil(bounds.height) + 240) });
        await target.evaluate((node) => window.scrollTo(0, window.scrollY + node.getBoundingClientRect().top - 120));
        await capturePage.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        const credentials = await capturePage.locator('input[type="password"], #subscription-callback-url').evaluateAll((inputs) => inputs.some((input) => input.value));
        assert.equal(credentials, false, 'Published screenshots must never contain entered credentials or callback URLs');
        const visibleText = await target.innerText();
        assert(!/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}|\/home\/|192\.168\.|10\.[0-9]+\.|172\.(1[6-9]|2[0-9]|3[01])\./i.test(visibleText), 'Screenshot contains private deployment details');
        bounds = await target.boundingBox();
        if (selector === '#page-root') {
          bounds = await target.evaluate((node) => {
            const first = document.querySelector('#top-tabs').getBoundingClientRect();
            const last = node.lastElementChild.getBoundingClientRect();
            return { x: first.x, y: first.y, width: first.width, height: last.bottom - first.top };
          });
        }
        const scrollY = await capturePage.evaluate(() => window.scrollY);
        const clip = { x: Math.max(0, Math.floor(bounds.x) - 16), y: Math.max(0, Math.floor(bounds.y + scrollY) - 16),
          width: Math.ceil(bounds.width) + 32, height: Math.ceil(bounds.height) + 32 };
        await capturePage.mouse.move(0, 0);
        await capturePage.screenshot({ animations: 'disabled', fullPage: true, path: path.join(destination, name), clip });
        captures.push({ name, width: clip.width, height: clip.height });
      };
      const captureProviders = async (name) => {
        const example = providerCard('api_gateway', capturePage);
        await assertProviderCollapsed(providerCard('api_openai', capturePage), 'OpenAI');
        await assertProviderCollapsed(example, 'Research Gateway');
        await providerSummary(example).click();
        await example.locator('[data-provider-delete]').waitFor();
        await capture(name, '[data-card-id="api:llm-providers"]');
      };
      const captureSubscription = async (name) => {
        // Keep the original tab focused while capturing the manual form.
        await capturePage.evaluate(() => { window.open = () => ({ closed: false, location: { replace() {} } }); });
        await capturePage.locator('#subscription-authorize').click();
        await capturePage.waitForFunction(() => !document.querySelector('#subscription-callback-submit').disabled, null, { timeout: 5000 });
        await capture(name, '[data-card-id="api:llm-subscription"]');
      };
      const captureHistory = async (name) => {
        await capturePage.goto(`${base}/#system/history_tasks`);
        await capturePage.locator('#history-open-task-form').click();
        const form = capturePage.locator('#history-task-form');
        await form.locator('[data-history-step="history_data_repair"]').check();
        await form.locator('[data-history-step="history_html_template_convert"]').check();
        await form.locator('[data-history-config="history_html_template_convert"]').click();
        await form.locator('input[name="max_papers_per_step"]').fill('20');
        await capturePage.locator('[data-history-task-id="history-demo"] > summary').click();
        await capture(name, '#page-root');
      };
      const captureAnalytics = async (name) => {
        await capturePage.goto(`${base}/#system/analytics`);
        await capturePage.locator('.trend-chart').waitFor();
        const paletteButton = capturePage.locator('#palette-button');
        await paletteButton.click();
        await paletteButton.click();
        assert.equal(await capturePage.locator('html').getAttribute('data-theme'), 'yellow');
        await capture(name, '#page-root');
        await paletteButton.click();
      };
      try {
        await capturePage.goto(`${base}/?readme-capture=1#run/daily_research`);
        await capturePage.locator('#daily-status-content progress').waitFor();
        await capture('webui_daily_push_v4.png', '#page-root');
        await capturePage.goto(`${base}/#configuration/scoring`);
        await capturePage.locator('[data-field="use_zotero_keyword_library"]').waitFor();
        await capture('webui_scoring_v4.png', '#page-root > .section-card:first-of-type');
        await capturePage.goto(`${base}/#configuration/advanced`);
        await capturePage.locator('#report-preload-settings').waitFor();
        await capture('webui_report_preload.png', '[data-card-id="advanced:报告预加载"]');
        await capturePage.goto(`${base}/#configuration/api`);
        await capturePage.locator('[data-subscription-account="c1"][aria-current="true"]').waitFor();
        await capture('webui_model_options.png', llmCardSelector);
        await captureProviders('webui_api_providers.png');
        assert.equal(await capturePage.locator('#subscription-callback').isVisible(), false);
        await captureSubscription('webui_api_subscription.png');
        await capturePage.goto(`${base}/#configuration/zotero`);
        await capturePage.locator('#zotero-keyword-library tbody tr').first().waitFor();
        await capturePage.locator('#zotero-keyword-sync-status .status-counters').first().waitFor();
        await capture('webui_zotero_keywords_v4.png', '[data-card-id="zotero:Zotero 关键词库"]');
        await captureAnalytics('webui_analytics_v4.png');
        await captureHistory('webui_history_import_v4.png');
        await capturePage.goto(`${base}/#system/backup_sync`);
        await capturePage.locator('#config-export').click();
        await capturePage.locator('#config-export-form').waitFor({ state: 'visible' });
        await capture('webui_configuration_export.png', '[data-card-id="backup_sync:配置导出"]');
        await capturePage.locator('#language-button').click();
        await capturePage.waitForFunction(() => document.documentElement.lang === 'en');
        await capturePage.goto(`${base}/#run/daily_research`);
        await capturePage.locator('#daily-status-content progress').waitFor();
        await capture('webui_daily_push_v4_en.png', '#page-root');
        await capturePage.goto(`${base}/#configuration/scoring`);
        await capturePage.locator('[data-field="use_zotero_keyword_library"]').waitFor();
        await capture('webui_scoring_v4_en.png', '#page-root > .section-card:first-of-type');
        await capturePage.goto(`${base}/#configuration/advanced`);
        await capturePage.locator('#report-preload-settings').waitFor();
        await capture('webui_report_preload_en.png', '[data-card-id="advanced:报告预加载"]');
        await capturePage.goto(`${base}/#configuration/api`);
        await capturePage.locator('[data-subscription-account="c1"][aria-current="true"]').waitFor();
        await capture('webui_model_options_en.png', llmCardSelector);
        await captureProviders('webui_api_providers_en.png');
        await captureSubscription('webui_api_subscription_en.png');
        await captureAnalytics('webui_analytics_v4_en.png');
        await capturePage.goto(`${base}/#configuration/zotero`);
        await capturePage.getByRole('heading', { name: 'Zotero Keyword Library' }).waitFor();
        await capturePage.locator('#zotero-keyword-library tbody tr').first().waitFor();
        await capturePage.locator('#zotero-keyword-sync-status .status-counters').first().waitFor();
        await capture('webui_zotero_keywords_v4_en.png', '[data-card-id="zotero:Zotero 关键词库"]');
        await captureHistory('webui_history_import_v4_en.png');
        assert.deepEqual(captureErrors, []);
        fs.writeFileSync(path.join(destination, 'readme-captures.json'), JSON.stringify(captures, null, 2));
        console.log(`README screenshots captured: ${captures.length} synthetic views.`);
      } finally {
        await capturePage.close();
      }
    }
    await runDiagnosticsTableChecks(browser, base);
    await runAnalyticsUnitChecks(browser, base);
    await runInputLogFeedbackChecks(browser, base);
    await runLogInsecureClipboardChecks(browser);
    await runLargeLogViewportChecks(browser, base);
    await runNavigationTransitionChecks(browser, base);
    await runProxyScopeChecks(browser, base);
    await runReportMathChecks(browser, base);
    await runReportPaperControlChecks(browser, base);
    await runReportPaginationChecks(browser, base);
    await runListPaginationChecks(browser, base);
    await runConfigurationDraftChecks(browser, base);
    await runRequestOrderingChecks(browser, base);
    await runAccountRoleChecks(browser, base);
    await runPortraitChecks(browser, base);
    await runSettingDisclosureChecks(browser, base);
    await runTrendTemplateChecks(browser, base);
    await runWebDAVChecks(browser, base);
    console.log("WebUI browser smoke passed (search, reports, logs, visual states, mobile, Zotero).");
  } finally {
    if (browser) await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
