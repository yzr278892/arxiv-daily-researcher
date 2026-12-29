"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

// Intercept the entire origin, including the static assets. The browser never
// connects to a deployment, and the README images use a reserved example host.
const origin = "https://example.org";
const staticRoot = path.resolve(__dirname, "../src/modern_webui/static");
function readCatalogue(file, key) {
  return JSON.parse(execFileSync("python3", ["-c", `
import ast, json, pathlib, sys
module = ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
for node in module.body:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    if any(getattr(target, "id", "") == sys.argv[2] for target in targets):
        print(json.dumps(ast.literal_eval(node.value)))
        break
`, path.resolve(staticRoot, "..", file), key], { encoding: "utf8" }));
}
const catalogue = readCatalogue("catalogue.py", "_TRANSLATIONS");
const toolText = readCatalogue("mcp_gateway.py", "_TOOL_TEXT");
const staticTypes = {
  "index.html": "text/html", "app.js": "text/javascript", "app-en.js": "text/javascript",
  "mcp.js": "text/javascript", "app.css": "text/css", "icon.svg": "image/svg+xml",
  "favicon-32.png": "image/png",
};
const tools = [
  ["get_config_schema", "config:read", "config"],
  ["get_config", "config:read", "config"],
  ["preview_config_changes", "config:write", "config"],
  ["apply_config_changes", "config:write", "config", true],
  ["list_reports", "reports:read", "reports"],
  ["search_reports", "reports:read", "reports"],
  ["read_report", "reports:read", "reports"],
  ["search_papers", "papers:read", "papers"],
  ["get_paper", "papers:read", "papers"],
  ["list_datasets", "papers:read|stats:read", "database"],
  ["query_dataset", "papers:read|stats:read", "database"],
  ["update_paper", "data:write", "papers", true],
  ["set_paper_preference", "papers:preference", "papers", true],
  ["rescore_paper", "papers:rescore", "papers", true],
  ["get_rescore_status", "papers:rescore", "papers"],
  ["run_daily_research", "tasks:run", "tasks", true],
  ["run_past_daily", "tasks:run", "tasks", true],
  ["resume_past_daily", "tasks:run", "tasks", true],
  ["run_trend_research", "tasks:run", "tasks", true],
  ["run_history_maintenance", "tasks:run", "tasks", true],
  ["run_zotero_keyword_sync", "tasks:run", "tasks", true],
  ["list_tasks", "tasks:read", "tasks"],
  ["get_task_status", "tasks:read", "tasks"],
  ["retry_history_task", "tasks:run", "tasks", true],
  ["stop_task", "tasks:run", "tasks", true],
].map(([name, scope, group, write = false]) => ({ name, scope, group, write }));
const scopes = [
  ["config:read", "读取配置", "Read settings", "按 WebUI 分类查看可用的设置。", "Read settings by WebUI category."],
  ["config:write", "修改配置", "Change settings", "预览并保存获准的设置。", "Preview and save permitted settings.", ["config:read"]],
  ["reports:read", "读取报告", "Read reports", "检索归档并读取报告内容。", "Search and read archived reports."],
  ["papers:read", "读取论文", "Read papers", "检索论文、分析和报告交付记录。", "Read papers, analyses and delivery records."],
  ["stats:read", "读取统计", "Read statistics", "提取研究运行和模型用量。", "Query research runs and model usage."],
  ["papers:preference", "修改收藏", "Change favorites", "更新指定论文的收藏或阅读偏好。", "Update the favorite or reading preference for a selected paper.", ["papers:read"]],
  ["data:write", "修改论文数据", "Edit paper data", "更正获准的论文题录或更新收藏。", "Correct supported paper metadata or update favorites.", ["papers:read", "papers:preference"]],
  ["papers:rescore", "重新评分", "Rescore papers", "为指定论文排队重评并查看结果。", "Queue rescoring for a selected paper and check the result.", ["papers:read"]],
  ["tasks:read", "查看任务", "Read tasks", "查询 Worker 队列和任务执行结果。", "Check the Worker queue and task results."],
  ["tasks:run", "运行任务", "Run tasks", "启动 WebUI 支持的后台任务，并可续跑、重试或停止相应任务。", "Start Worker tasks from WebUI workflows, or resume, retry, or stop eligible tasks.", ["tasks:read"]],
].map(([id, zh, en, detailZh, detailEn, requires = []]) => ({
  id, requires, labels: { zh, en }, descriptions: { zh: detailZh, en: detailEn },
}));
const scopeIds = scopes.map(({ id }) => id);
const scopeRequirements = new Map(scopes.map(({ id, requires }) => [id, requires]));
const tokenValue = "synthetic-display-only-token";

function scopesForRole(role) {
  return role === "user" ? scopes.filter(({ id }) => id !== "data:write") : scopes;
}

function toolsForRole(role) {
  return role === "user" ? tools.filter(({ scope }) => scope !== "data:write") : tools;
}

function tokenRow(id, label, scopes, last_used_at = null, expires_at = "2027-01-15T09:00:00Z") {
  return {
    id, label, scopes, created_at: "2026-12-02T09:00:00Z",
    expires_at, last_used_at,
  };
}

const legacyToken = tokenRow("legacy-papers", "Synthetic legacy paper grant", ["data:write", "papers:read"], null, null);

async function openPanel(browser, {
  auth = true, authenticated = true, role = "owner",
  username = auth && authenticated ? "demo-researcher" : null,
  enabled = false, tokens = [], language = "zh", theme = "light", host = origin,
  config = {},
} = {}) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1020 }, timezoneId: "UTC" });
  const errors = [];
  const requests = [];
  const settings = { config_revision: "initial-revision", config: { research_context: "Synthetic research context", ...config }, env: {}, secrets: {}, current_version: "5.0" };
  const fixture = {
    authenticated, enabled, tokens: [...tokens], settings, requests, errors, nextId: 1,
    issueError: "", serviceError: false, statusError: false, omittedTokenId: null,
  };
  const capabilities = {
    configure: authenticated && role !== "guest",
    manage_env: authenticated && (!auth || ["owner", "advanced"].includes(role)),
    manage_roles: auth && authenticated && role === "owner",
  };
  const eligible = auth && authenticated && Boolean(username) && capabilities.configure;
  const owner = eligible && role === "owner";
  const visibleScopes = scopesForRole(role);
  const visibleTools = toolsForRole(role);
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(({ language, theme }) => {
    // Apply the initial appearance only once so manual switches survive reload.
    if (!localStorage.getItem("adr-modern-language")) localStorage.setItem("adr-modern-language", language);
    if (!localStorage.getItem("adr-modern-theme")) localStorage.setItem("adr-modern-theme", theme);
  }, { language, theme });
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== host) return route.abort();
    const name = url.pathname === "/" ? "index.html" : url.pathname.slice("/assets/".length);
    if ((url.pathname === "/" || url.pathname.startsWith("/assets/")) && Object.hasOwn(staticTypes, name)) {
      return route.fulfill({ path: path.join(staticRoot, name), contentType: staticTypes[name] });
    }
    const reply = (json, status = 200) => route.fulfill({ json, status });
    const method = request.method();
    const body = request.postDataJSON();
    requests.push({ path: url.pathname, language: url.searchParams.get("lang"), method, body });
    if (url.pathname === "/api/auth/status") {
      return reply({
        enabled: auth, configured: true, authenticated: fixture.authenticated,
        username: fixture.authenticated ? username : null,
        role: auth && fixture.authenticated ? role : null, capabilities, ...(fixture.authenticated ? { settings } : {}),
      });
    }
    if (url.pathname === "/api/auth/logout" && method === "POST") {
      await fixture.logoutGate;
      fixture.authenticated = false;
      return reply({ ok: true });
    }
    if (url.pathname === "/api/i18n") return reply({ items: catalogue });
    if (url.pathname === "/api/settings") {
      if (method === "PUT") {
        if (body.expected_revision !== settings.config_revision) return reply({ detail: "Stale settings" }, 409);
        settings.config = { ...settings.config, ...body.config };
        settings.config_revision += "-updated";
      }
      return reply(settings);
    }
    if (url.pathname === "/api/mcp/status") {
      if (!eligible) return reply({ detail: "An eligible account is required" }, 403);
      if (fixture.statusError) return reply({ detail: "Synthetic status error" }, 500);
      const locale = url.searchParams.get("lang") === "en" ? "en" : "zh";
      return reply({
        enabled: fixture.enabled, endpoint: "/mcp", owner, tools: visibleTools.map((tool) => {
          const [title, description] = toolText[tool.name][locale];
          return { ...tool, title, description };
        }),
        scopes: visibleScopes.map(({ id, labels, descriptions, requires }) => ({
          id, label: labels[locale], description: descriptions[locale], requires,
        })),
        tokens: fixture.tokens.filter(({ id }) => id !== fixture.omittedTokenId).map((token) => {
          const grants = new Set(token.scopes.flatMap((id) => [id, ...scopeRequirements.get(id)]));
          const effective = visibleScopes.map(({ id }) => id).filter((id) => grants.has(id)).sort();
          return { ...token, scopes: effective };
        }),
      });
    }
    if (url.pathname === "/api/mcp/settings" && method === "POST") {
      if (!owner) return reply({ detail: "An owner account is required" }, 403);
      if (fixture.serviceError) return reply({ detail: "Synthetic service error" }, 500);
      fixture.enabled = body.enabled;
      return reply({ enabled: fixture.enabled });
    }
    if (url.pathname === "/api/mcp/tokens" && method === "POST" && eligible) {
      await fixture.issueGate;
      if (fixture.issueError) return reply({ detail: fixture.issueError }, 400);
      const id = `token-${fixture.nextId++}`;
      const label = body.label;
      fixture.tokens.unshift(tokenRow(id, label, body.scopes, null, body.expires_in_days === null ? null : undefined));
      return reply({ id, token: tokenValue });
    }
    if (url.pathname.startsWith("/api/mcp/tokens/") && method === "DELETE" && eligible) {
      const id = url.pathname.split("/").at(-1);
      fixture.tokens = fixture.tokens.filter((token) => token.id !== id);
      return reply({ ok: true });
    }
    return reply({});
  });
  await page.goto(`${host}/#system/mcp`);
  if (eligible) await page.locator("#mcp-token-open").waitFor();
  else if (authenticated) await page.locator("#page-root h1").waitFor();
  else await page.locator("#login-form").waitFor();
  return { page, fixture };
}

async function checkTools(page, language, role = "owner") {
  const expected = toolsForRole(role);
  const capsules = page.locator("details.mcp-tool");
  assert.equal(await capsules.count(), expected.length);
  assert.equal(await page.locator("#mcp-group-tasks").textContent(), language === "en" ? "Tasks" : "任务");
  for (const { name } of expected) {
    const [title, description] = toolText[name][language];
    const capsule = page.locator(`#mcp-tool-${name}`);
    assert.deepEqual(await capsule.evaluate((node) => Array.from(node.children, (child) => child.localName)), ["summary", "p"]);
    assert.equal(await capsule.locator("> summary").textContent(), title);
    const detail = capsule.locator("> p");
    assert.equal(await detail.textContent(), description);
    assert.equal(await capsule.getAttribute("open"), null);
    assert.equal(await detail.isVisible(), false);
  }
  const markersHidden = await capsules.locator("> summary").evaluateAll((summaries) => summaries.every((summary) =>
    getComputedStyle(summary).listStyleType === "none" && ["::before", "::after"].every((pseudo) =>
      ["none", "normal"].includes(getComputedStyle(summary, pseudo).content))));
  assert(markersHidden);
  await checkToolGroupLayout(page, 4);
}

async function checkToolGroupLayout(page, columns) {
  const groups = await page.locator(".mcp-tool-group").evaluateAll((elements) => elements.map((group) => {
    const { x, y, width, height } = group.getBoundingClientRect();
    return { id: group.getAttribute("aria-labelledby"), x, y, width, height };
  }));
  assert.deepEqual(groups.map(({ id }) => id), [
    "mcp-group-config", "mcp-group-reports", "mcp-group-papers", "mcp-group-database", "mcp-group-tasks",
  ]);
  const cards = groups.slice(0, -1);
  const rows = [...new Set(cards.map(({ y }) => y))];
  assert.equal(new Set(cards.map(({ x }) => x)).size, columns);
  assert.deepEqual(rows.map((y) => cards.filter((card) => card.y === y).length), Array(cards.length / columns).fill(columns));
  for (const [index, card] of cards.entries()) {
    assert(Math.abs(card.width - cards[0].width) < 1);
    assert.equal(card.x, cards[index % columns].x);
    assert.equal(card.height, cards[index - index % columns].height);
  }

  const tasks = groups.at(-1);
  assert.equal(tasks.x, cards[0].x);
  assert(Math.abs(tasks.x + tasks.width - Math.max(...cards.map((card) => card.x + card.width))) < 1);
  assert(tasks.y > Math.max(...cards.map((card) => card.y + card.height)));

  const capsules = await page.locator('[aria-labelledby="mcp-group-tasks"] .mcp-tool').evaluateAll((items) =>
    items.map((item) => {
      const { x, y } = item.getBoundingClientRect();
      return { x, y };
    }));
  assert.equal(capsules.length, tools.filter(({ group }) => group === "tasks").length);
  assert.equal(new Set(capsules.map(({ x }) => x)).size, columns);
  const capsuleRows = [...new Set(capsules.map(({ y }) => y))];
  const capsuleRowSizes = Array.from({ length: Math.ceil(capsules.length / columns) }, (_, row) =>
    Math.min(columns, capsules.length - row * columns));
  assert.deepEqual(capsuleRows.map((y) => capsules.filter((item) => item.y === y).length), capsuleRowSizes);
}

async function checkToolDisclosure(page) {
  const preview = page.locator("#mcp-tool-preview_config_changes");
  const summary = preview.locator("> summary");
  const detail = preview.locator("> p");
  const neighbor = page.locator("#mcp-tool-get_config_schema");
  const otherGroup = page.locator("#mcp-tool-list_reports");
  const collapsed = await preview.boundingBox();
  const neighborBefore = await neighbor.boundingBox();
  await summary.press("Enter");
  assert(await summary.evaluate((node) => node.matches(":focus-visible")));
  await detail.waitFor();
  const expanded = await preview.boundingBox();
  const description = await detail.boundingBox();
  assert.equal(expanded.width, collapsed.width);
  assert(expanded.height > collapsed.height);
  assert(description.y >= expanded.y + collapsed.height - 1);
  assert(description.y + description.height <= expanded.y + expanded.height);
  assert.deepEqual(await neighbor.boundingBox(), neighborBefore);
  await otherGroup.locator("> summary").click();
  assert.equal(await page.locator(".mcp-tool[open]").count(), 2);
  await neighbor.locator("> summary").click();
  await detail.waitFor({ state: "hidden" });
  assert.equal(await neighbor.getAttribute("open"), "");
  assert.equal(await otherGroup.getAttribute("open"), "");
  await neighbor.locator("> summary").press("Space");
  assert.equal(await neighbor.getAttribute("open"), null);
  await otherGroup.locator("> summary").press("Space");
  assert.equal(await page.locator(".mcp-tool[open]").count(), 0);
}

function selectedScopes(form) {
  return form.locator("[name=scope]:checked").evaluateAll((inputs) => inputs.map((input) => input.value));
}

async function checkScopeCapsules(form, language, role = "owner") {
  const expected = scopesForRole(role);
  assert.equal(await form.locator("[name=scope]").count(), expected.length);
  assert.deepEqual(await selectedScopes(form), expected.map(({ id }) => id));
  for (const { id, labels } of expected) {
    const label = labels[language];
    const input = form.getByRole("checkbox", { name: label, exact: true });
    assert(await input.isEnabled());
    assert.equal(await input.getAttribute("value"), id);
    const visual = await input.evaluate((node) => ({
      text: node.parentElement.textContent.trim(),
      inputOpacity: getComputedStyle(node).opacity,
    }));
    assert.deepEqual(visual, { text: label, inputOpacity: "0" });
  }
}

function legacyScopeLabels(page) {
  return page.locator('[data-token-id="legacy-papers"] .mcp-token-scopes .mcp-access').allTextContents();
}

async function checkNarrowLayout(page) {
  for (const [width, columns] of [[1100, 2], [760, 2], [390, 1], [320, 1]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForFunction(() => document.documentElement.scrollWidth <= window.innerWidth);
    await checkToolGroupLayout(page, columns);
    const overflow = await page.locator(".mcp-tool, .mcp-tool[open] > p, .mcp-scope, .mcp-token-reveal:not([hidden])").evaluateAll((items) =>
      items.some((item) => {
        const { left, right } = item.getBoundingClientRect();
        return left < 0 || right > window.innerWidth + 1 || item.scrollWidth > item.clientWidth + 1;
      }));
    assert.equal(overflow, false, `MCP controls overflow at ${width}px`);
  }
}

async function checkOwner(browser) {
  const { page, fixture } = await openPanel(browser, { tokens: [legacyToken] });
  try {
    const serviceToggle = page.getByRole("switch", { name: "MCP 服务" });
    const toast = page.locator("#toast");
    const secret = page.locator("#mcp-issued-token");
    const form = page.locator("#mcp-token-form");
    const expiry = form.locator("[name=expires_in_days]");
    const permanent = form.locator("[name=permanent]");
    const byScope = (scope) => form.locator(`[name=scope][value="${scope}"]`);
    const target = page.locator("#mcp-tool-preview_config_changes");
    const taskTool = page.locator("#mcp-tool-run_daily_research");
    const status = () => fixture.requests.filter((request) => request.path === "/api/mcp/status").at(-1);
    await page.locator("#tab-mcp + #tab-logs").waitFor();
    assert.equal(status().language, "zh");
    assert.equal(await page.locator(".mcp-service-card .status-pill").count(), 0);
    assert.equal(await page.locator(".mcp-service-card .section-heading-actions input").count(), 1);
    assert.equal(await serviceToggle.isChecked(), false);
    assert.equal(await page.locator("#mcp-endpoint").textContent(), `${origin}/mcp`);
    assert(await page.getByRole("button", { name: "复制地址" }).isVisible());
    assert.equal(await page.getByText("Codex 配置", { exact: true }).count(), 0);
    await checkTools(page, "zh");
    assert.deepEqual(await legacyScopeLabels(page), ["修改论文数据", "修改收藏", "读取论文"]);
    await checkToolDisclosure(page);

    await page.locator(".mcp-service-card .toggle-field").click();
    await toast.locator(".success").getByText("MCP 已开启。", { exact: true }).waitFor();
    assert(await serviceToggle.isChecked());
    await serviceToggle.press("Space");
    await toast.locator(".success").getByText("MCP 已关闭。", { exact: true }).waitFor();
    assert.equal(await serviceToggle.isChecked(), false);
    assert.deepEqual(fixture.requests.filter(({ path }) => path === "/api/mcp/settings").map(({ body }) => body), [
      { enabled: true }, { enabled: false },
    ]);

    fixture.serviceError = true;
    await serviceToggle.press("Space");
    await toast.locator(".error").getByText("无法更新 MCP 状态。", { exact: true }).waitFor();
    assert.equal(await serviceToggle.isChecked(), false);
    assert(await serviceToggle.isEnabled());
    fixture.serviceError = false;

    // Issuing/revoking stays available while the MCP transport is disabled.
    await page.locator("#mcp-token-open").click();
    await checkScopeCapsules(form, "zh");
    await target.locator("> summary").press("Enter");
    await taskTool.locator("> summary").press("Enter");
    await taskTool.locator("> p").waitFor();
    await checkNarrowLayout(page);
    await page.setViewportSize({ width: 1440, height: 1020 });
    await taskTool.locator("> summary").press("Enter");
    await form.locator("[name=label]").fill("Synthetic workflow");
    assert.equal(await expiry.inputValue(), "30");
    assert.equal(await permanent.isChecked(), false);
    await expiry.fill("45");
    await permanent.press("Space");
    assert(await expiry.isDisabled());
    await permanent.press("Space");
    assert(await expiry.isEnabled());
    assert.equal(await expiry.inputValue(), "45");

    const configRead = byScope("config:read");
    const configWrite = byScope("config:write");
    const configLabel = configRead.locator("..");
    const selectedBackground = await configLabel.evaluate((label) => getComputedStyle(label).backgroundColor);
    await permanent.focus();
    await page.keyboard.press("Tab");
    assert(await configRead.evaluate((input) => input === document.activeElement && input.matches(":focus-visible")));
    assert.equal(await configLabel.evaluate((label) => getComputedStyle(label).outlineStyle), "solid");
    await page.keyboard.press("Space");
    assert.equal(await configRead.isChecked(), false);
    assert.equal(await configWrite.isChecked(), false);
    assert.notEqual(await configLabel.evaluate((label) => getComputedStyle(label).backgroundColor), selectedBackground);
    await configWrite.locator("..").click();
    assert(await configRead.isChecked());
    assert(await configWrite.isChecked());
    assert.equal(await configLabel.evaluate((label) => getComputedStyle(label).backgroundColor), selectedBackground);
    await configWrite.uncheck();
    assert(await configRead.isChecked());

    const taskRead = byScope("tasks:read");
    const taskRun = byScope("tasks:run");
    await taskRead.uncheck();
    assert.equal(await taskRun.isChecked(), false);
    await taskRun.check();
    assert(await taskRead.isChecked());

    for (const id of scopeIds) await byScope(id).uncheck();
    await form.locator("[type=submit]").click();
    await page.getByText("请选择至少一项权限。", { exact: true }).waitFor();
    assert.equal(fixture.requests.filter(({ path }) => path === "/api/mcp/tokens").length, 0);
    await byScope("reports:read").check();
    await configWrite.check();
    fixture.statusError = true;
    await form.locator("[type=submit]").click();
    const timedRow = page.locator('[data-token-id="token-1"]');
    const timedSummary = timedRow.locator("summary");
    const timedReveal = timedRow.locator("> #mcp-token-reveal");
    await timedReveal.waitFor();
    assert.equal(await timedRow.getAttribute("open"), "");
    assert.equal(await secret.count(), 1);
    assert.equal(await page.locator('[data-token-id="legacy-papers"]').getAttribute("open"), null);
    const secretInput = await secret.elementHandle();
    assert.deepEqual(fixture.requests.filter((entry) => entry.path === "/api/mcp/tokens").at(-1).body, {
      label: "Synthetic workflow", scopes: ["config:read", "config:write", "reports:read"], expires_in_days: 45,
    });
    assert.equal(await secret.inputValue(), tokenValue);
    assert.equal(await secret.getAttribute("value"), null);
    assert.equal(await page.evaluate((value) => [
      document.documentElement.innerHTML, document.cookie, JSON.stringify(localStorage), JSON.stringify(sessionStorage),
    ].some((content) => content.includes(value)), tokenValue), false);

    const retry = page.locator("#mcp-token-retry");
    await retry.waitFor();
    let copied;
    await page.exposeFunction("captureClipboardWrite", (value) => { copied = value; });
    await page.evaluate(() => Object.defineProperty(navigator.clipboard, "writeText", { value: window.captureClipboardWrite }));
    await timedReveal.getByRole("button", { name: "复制令牌", exact: true }).click();
    await toast.getByText("已复制。", { exact: true }).waitFor();
    assert.equal(copied, tokenValue);

    fixture.statusError = false;
    fixture.omittedTokenId = "token-1";
    await retry.click();
    await page.waitForFunction(() => !document.querySelector("#mcp-token-retry").disabled);
    assert(await retry.isVisible());
    assert(await secret.isVisible());
    assert.equal(await secret.inputValue(), tokenValue);
    fixture.omittedTokenId = null;
    fixture.tokens.find(({ id }) => id === "token-1").last_used_at = "2026-12-03T09:15:00Z";
    fixture.tokens.reverse();
    await retry.click();
    await retry.waitFor({ state: "hidden" });
    assert(await secretInput.evaluate((input) => input === document.querySelector("#mcp-issued-token")));
    assert.equal(await secret.inputValue(), tokenValue);
    assert.equal(await page.locator(".mcp-token-info").first().getAttribute("data-token-id"), "token-1");
    assert.equal(await timedRow.getByText("尚未使用", { exact: true }).count(), 0);

    await timedReveal.getByRole("button", { name: "完成", exact: true }).click();
    await secret.waitFor({ state: "hidden" });
    assert.equal(await secret.inputValue(), "");
    assert(await timedRow.locator("dl").isVisible());
    await page.locator("#mcp-token-open").click();
    assert.deepEqual(await selectedScopes(form), scopeIds);
    assert.equal(await form.locator("[name=label]").inputValue(), "");
    assert.equal(await expiry.inputValue(), "30");
    await page.reload();
    await serviceToggle.waitFor();
    await page.getByText("Synthetic workflow", { exact: true }).waitFor();
    assert.equal(await secret.count(), 0);
    assert(await timedSummary.getByText("读取报告").isVisible());
    await timedRow.locator("dl").waitFor({ state: "hidden" });
    assert(["none", "normal"].includes(await timedSummary.evaluate((node) => getComputedStyle(node, "::after").content)));
    await timedSummary.press("Enter");
    assert.equal(await timedRow.locator("dl").isVisible(), true);
    assert.match(await timedRow.locator("dl").innerText(), /签发时间.*到期时间.*最近使用/s);
    const revoke = page.locator("[data-mcp-revoke=token-1]");
    page.once("dialog", (dialog) => dialog.dismiss());
    await revoke.click();
    assert(await revoke.isVisible());
    assert.equal(await timedRow.locator("dl").isVisible(), true);
    page.once("dialog", (dialog) => dialog.accept());
    await revoke.click();
    await revoke.waitFor({ state: "detached" });
    assert(fixture.requests.some((request) => request.path === "/api/mcp/tokens/token-1" && request.method === "DELETE"));

    await page.locator("#language-button").click();
    await page.getByRole("heading", { name: "MCP service" }).waitFor();
    assert.equal(status().language, "en");
    assert.equal(await page.getByRole("switch", { name: "MCP service" }).isChecked(), false);
    await checkTools(page, "en");
    assert.deepEqual(await legacyScopeLabels(page), ["Edit paper data", "Change favorites", "Read papers"]);
    await target.locator("> summary").click();
    assert(await target.locator("> p").isVisible());
    assert(await page.getByRole("button", { name: "Copy URL" }).isVisible());
    assert.equal(await page.getByText("Codex configuration", { exact: true }).count(), 0);
    await page.locator("#theme-button").click();
    await page.locator("#mcp-token-open").click();
    await checkScopeCapsules(form, "en");
    await form.locator("[name=label]").fill("Second synthetic workflow");
    await form.getByRole("switch", { name: "Never expires" }).press("Space");
    assert(await expiry.isDisabled());
    const paperRead = byScope("papers:read");
    const preference = byScope("papers:preference");
    const dataWrite = byScope("data:write");
    const rescore = byScope("papers:rescore");
    await paperRead.uncheck();
    for (const dependent of [preference, dataWrite, rescore]) assert.equal(await dependent.isChecked(), false);
    await dataWrite.check();
    assert(await paperRead.isChecked());
    assert(await preference.isChecked());
    assert.equal(await rescore.isChecked(), false);
    await preference.uncheck();
    assert.equal(await dataWrite.isChecked(), false);
    assert(await paperRead.isChecked());
    await dataWrite.check();
    await dataWrite.uncheck();
    assert(await paperRead.isChecked());
    assert(await preference.isChecked());
    for (const id of scopeIds) await byScope(id).uncheck();
    await rescore.check();
    assert(await paperRead.isChecked());
    fixture.issueError = "有效令牌已达到 32 个，请撤销一个后再签发。";
    await form.locator("[type=submit]").click();
    await page.getByText("There are 32 active tokens. Revoke one before issuing another.").waitFor();
    assert(await rescore.isChecked());
    fixture.issueError = "";

    await checkNarrowLayout(page);
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await form.locator("[type=submit]").click();
    const permanentRow = page.locator('[data-token-id="token-2"]');
    const permanentReveal = permanentRow.locator("> #mcp-token-reveal");
    await permanentReveal.waitFor();
    assert(await permanentReveal.getByRole("button", { name: "Copy token", exact: true }).isVisible());
    assert(await permanentReveal.getByRole("button", { name: "Done", exact: true }).isVisible());
    await checkNarrowLayout(page);
    assert.deepEqual(fixture.requests.filter((entry) => entry.path === "/api/mcp/tokens").at(-1).body, {
      label: "Second synthetic workflow", scopes: ["papers:read", "papers:rescore"], expires_in_days: null,
    });
    const permanentSummary = permanentRow.locator("summary");
    assert(await permanentRow.getByText("Never expires", { exact: true }).isVisible());
    assert(await permanentRow.getByText("Active", { exact: true }).isVisible());
    await permanentSummary.press("Space");
    assert.equal(await permanentRow.locator("dl").isVisible(), false);
    assert.equal(await secret.isVisible(), false);
    await permanentSummary.press("Enter");
    assert.equal(await secret.inputValue(), tokenValue);
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
    await secret.waitFor({ state: "hidden" });
    assert.equal(await secret.inputValue(), "");

    // A stale ordinary WebUI save should preserve the draft and tell the
    // operator to reload. Later saves use the revision the server just returned.
    await page.setViewportSize({ width: 1440, height: 1020 });
    await page.goto(`${origin}/#configuration/keywords`);
    const context = page.locator("[data-field=research_context]");
    await context.fill("Draft research context");
    fixture.settings.config = { research_context: "Changed through MCP" };
    fixture.settings.config_revision = "changed-through-mcp";
    await page.locator("#save-button").click();
    await page.getByText("Settings changed in another session.", { exact: false }).waitFor();
    assert.equal(await context.inputValue(), "Draft research context");
    const writes = () => fixture.requests.filter((request) => request.path === "/api/settings" && request.method === "PUT");
    assert.equal(writes().at(-1).body.expected_revision, "initial-revision");
    page.once("dialog", (dialog) => dialog.accept());
    await page.locator("#reload-button").click();
    await page.waitForFunction(() => document.querySelector("[data-field=research_context]")?.value === "Changed through MCP");
    for (const revision of ["changed-through-mcp", "changed-through-mcp-updated"]) {
      await context.fill(`Save with ${revision}`);
      await page.locator("#save-button").click();
      await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
      assert.equal(writes().at(-1).body.expected_revision, revision);
    }
    assert.deepEqual(fixture.errors, []);
  } finally {
    await page.close();
  }
}

async function checkSourceSettingsConflicts(browser) {
  const { page, fixture } = await openPanel(browser, {
    language: "en", config: { domains: ["quant-ph"], enabled_sources: ["arxiv"], proxy_enabled: false },
  });
  const go = async (tab) => {
    await page.evaluate((path) => { location.hash = path; }, `configuration/${tab}`);
    await page.locator(`#tab-${tab}[aria-selected="true"]`).waitFor();
  };
  const domain = (value) => page.locator(`[data-tag-remove="source-domains"][data-tag-value="${value}"]`);
  const writes = () => fixture.requests.filter((item) => item.path === "/api/settings" && item.method === "PUT");
  try {
    await go("data_sources");
    await domain("quant-ph").waitFor();

    // The Advanced page refreshes the settings revision after sources change
    // externally. Merely visiting sources must leave them out of this save.
    fixture.settings.config.domains = ["cs.AI"];
    fixture.settings.config_revision = "first-mcp-save";
    await go("advanced");
    await page.locator("[data-field=proxy_enabled]").check();
    await page.locator("#save-button").click();
    await page.locator("#save-button:not(.has-unsaved)").waitFor();
    assert.deepEqual(writes().at(-1).body.config, { proxy_enabled: true });
    assert.equal(writes().at(-1).body.expected_revision, "first-mcp-save");
    assert.deepEqual(fixture.settings.config.domains, ["cs.AI"]);

    await go("data_sources");
    await domain("cs.AI").click();
    fixture.settings.config.domains = ["cs.LG"];
    fixture.settings.config_revision = "second-mcp-save";
    await go("advanced");
    await page.locator("[data-field=proxy_enabled]").waitFor();
    await page.keyboard.press("Control+s");
    await page.getByText("Settings changed in another session.", { exact: false }).waitFor();
    assert.deepEqual(writes().at(-1).body.config, { domains: [] });
    assert.equal(writes().at(-1).body.expected_revision, "first-mcp-save-updated");
    assert.deepEqual(fixture.settings.config.domains, ["cs.LG"]);

    await go("data_sources");
    await page.locator('[data-tag-selector="source-domains"]').waitFor();
    assert.equal(await domain("cs.LG").count(), 0);
    page.once("dialog", (dialog) => dialog.accept());
    await page.locator("#reload-button").click();
    await domain("cs.LG").waitFor();
    assert.deepEqual(fixture.errors, []);
  } finally {
    await page.close();
  }
}

async function checkRevealCleanup(browser) {
  const { page, fixture } = await openPanel(browser);
  const open = page.locator("#mcp-token-open");
  const form = page.locator("#mcp-token-form");
  const secret = page.locator("#mcp-issued-token");
  const row = (label) => page.locator(".mcp-token-info").filter({ has: page.getByText(label, { exact: true }) });
  async function submit(label) {
    await open.click();
    await form.locator("[name=label]").fill(label);
    await form.locator("[type=submit]").click();
  }
  async function issue(label) {
    await submit(label);
    const input = row(label).locator("#mcp-issued-token");
    await input.waitFor();
    return input.elementHandle();
  }
  const checkCleared = async (input) => {
    assert.equal(await input.evaluate((node) => node.value), "");
    assert.equal(await secret.isVisible(), false);
  };
  try {
    await issue("First demo token");
    const afterLocale = await issue("Second demo token");
    assert.equal(await row("First demo token").locator("#mcp-token-reveal").count(), 0);
    assert.equal(await secret.count(), 1);
    await page.locator("#language-button").click();
    await page.getByRole("heading", { name: "MCP service" }).waitFor();
    await checkCleared(afterLocale);

    const afterNavigation = await issue("Navigation demo token");
    await page.goto(`${origin}/#configuration/keywords`);
    await page.locator("[data-field=research_context]").waitFor();
    await checkCleared(afterNavigation);
    await page.goto(`${origin}/#system/mcp`);
    await issue("Reload demo token");
    await page.reload();
    await row("Reload demo token").waitFor();
    assert.equal(await row("Reload demo token").getAttribute("open"), null);
    assert.equal(await secret.count(), 0);

    let finishIssue;
    fixture.issueGate = new Promise((resolve) => { finishIssue = resolve; });
    await Promise.all([
      page.waitForRequest((request) => request.method() === "POST" && new URL(request.url()).pathname === "/api/mcp/tokens"),
      submit("Pending demo token"),
    ]);
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide", { persisted: true })));
    finishIssue();
    await page.waitForFunction(() => !document.querySelector("#mcp-token-open").disabled);
    assert.equal(await secret.count(), 0);
    await open.click();

    const afterLogout = await issue("Logout demo token");
    let finishLogout;
    fixture.logoutGate = new Promise((resolve) => { finishLogout = resolve; });
    await page.locator("#logout-button").click();
    await checkCleared(afterLogout);
    finishLogout();
    await page.locator("#login-form").waitFor();
    assert.deepEqual(fixture.errors, []);
  } finally {
    await page.close();
  }
}

async function checkAccess(browser) {
  for (const options of [{ auth: false }, { role: "guest" }, { authenticated: false }]) {
    const { page, fixture } = await openPanel(browser, options);
    try {
      assert.equal(await page.locator("#mcp-panel").count(), 0);
      if (options.authenticated !== false) {
        await page.locator('#group-navigation [data-group="system"]').click();
        await page.locator("#tab-analytics").waitFor();
      }
      assert.equal(await page.locator("#tab-mcp").count(), 0);
      assert.equal(fixture.requests.some(({ path }) => path === "/api/mcp/status"), false);
      assert.deepEqual(fixture.errors, []);
    } finally {
      await page.close();
    }
  }

  for (const role of ["advanced", "user"]) {
    const enabled = role === "advanced";
    const { page, fixture } = await openPanel(browser, { role, enabled, tokens: [legacyToken] });
    try {
      await page.locator("#tab-mcp + #tab-logs").waitFor();
      assert.equal(await page.locator("#mcp-service-toggle, #mcp-service-state").count(), 0);
      assert.equal(await page.locator(".mcp-notice").isVisible(), !enabled);
      await checkTools(page, "zh", role);
      const expectedBadges = role === "user" ? ["修改收藏", "读取论文"] : ["修改论文数据", "修改收藏", "读取论文"];
      assert.deepEqual(await legacyScopeLabels(page), expectedBadges);
      await page.locator("#mcp-token-open").click();
      const form = page.locator("#mcp-token-form");
      await checkScopeCapsules(form, "zh", role);
      let expectedScopes = scopeIds;
      if (role === "user") {
        for (const { id } of scopesForRole(role)) await form.locator(`[name=scope][value="${id}"]`).uncheck();
        await form.getByRole("checkbox", { name: "修改收藏", exact: true }).check();
        await form.getByRole("checkbox", { name: "运行任务", exact: true }).check();
        expectedScopes = ["papers:read", "papers:preference", "tasks:read", "tasks:run"];
      }
      await form.locator("[name=label]").fill("Synthetic role token");
      await form.locator("[type=submit]").click();
      const reveal = page.locator('[data-token-id="token-1"][open] > #mcp-token-reveal');
      await reveal.waitFor();
      const input = await reveal.locator("input").elementHandle();
      assert.deepEqual(fixture.requests.find(({ path }) => path === "/api/mcp/tokens").body.scopes, expectedScopes);
      if (role === "user") await page.locator("#mcp-token-done").click();
      const revoke = page.getByRole("button", { name: "撤销令牌 Synthetic role token" });
      page.once("dialog", (dialog) => dialog.accept());
      await revoke.click();
      await revoke.waitFor({ state: "detached" });
      assert.equal(await input.evaluate((node) => node.value), "");
      assert.deepEqual(fixture.errors, []);
    } finally {
      await page.close();
    }
  }
}

async function captureReadme(browser, directory) {
  fs.mkdirSync(directory, { recursive: true });
  for (const [language, suffix, labels] of [
    ["zh", "", ["报告阅读", "论文整理"]],
    ["en", "_en", ["Report reader", "Paper curation"]],
  ]) {
    const { page } = await openPanel(browser, {
      enabled: true, language,
      tokens: [
        tokenRow("report", labels[0], ["reports:read"], "2026-12-02T11:35:00Z", null),
        tokenRow("papers", labels[1], ["papers:read", "data:write"]),
      ],
    });
    try {
      await page.locator("#mcp-tool-run_daily_research > summary").click();
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: path.join(directory, `webui_mcp${suffix}.png`), fullPage: true, animations: "disabled" });
      await page.locator("#mcp-token-open").click();
      const form = page.locator("#mcp-token-form");
      await form.locator("[name=label]").fill(language === "en" ? "Configuration assistant" : "配置助手");
      await form.locator("[name=permanent]").press("Space");
      await page.evaluate(() => document.activeElement.blur());
      await page.mouse.move(0, 0);
      const tokenCard = page.locator(".section-card").filter({ has: form });
      await tokenCard.screenshot({ path: path.join(directory, `webui_mcp_tokens${suffix}.png`), animations: "disabled" });
      for (const id of scopeIds.filter((scope) => !scope.startsWith("config:"))) {
        await form.locator(`[name=scope][value="${id}"]`).uncheck();
      }
      await form.locator("[type=submit]").click();
      await page.locator('[data-token-id="token-1"][open] > #mcp-token-reveal').waitFor();
      await page.waitForFunction(() => !document.querySelector("#mcp-token-open").disabled);
      await page.evaluate(() => document.activeElement.blur());
      await page.mouse.move(0, 0);
      await tokenCard.screenshot({ path: path.join(directory, `webui_mcp_token_reveal${suffix}.png`), animations: "disabled" });
    } finally {
      await page.close();
    }
  }
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    await checkOwner(browser);
    await checkSourceSettingsConflicts(browser);
    await checkRevealCleanup(browser);
    await checkAccess(browser);
    if (process.env.ADR_MCP_SCREENSHOT_DIR) await captureReadme(browser, process.env.ADR_MCP_SCREENSHOT_DIR);
    console.log("MCP browser checks passed (inline token reveal, cleanup, permissions, service controls, settings conflicts, bilingual layouts).");
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
