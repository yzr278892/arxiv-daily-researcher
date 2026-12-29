"use strict";

// Isolated queue controls: serve static assets and synthesize every API response.
// Do not import application configuration or connect to a running WebUI.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");

const staticRoot = path.resolve(__dirname, "../src/modern_webui/static");
const catalogue = JSON.parse(execFileSync("python3", ["-c", `
import ast, json, pathlib, sys
module = ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
node = next(node for node in module.body if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "_TRANSLATIONS")
print(json.dumps(ast.literal_eval(node.value)))
`, path.resolve(__dirname, "../src/modern_webui/catalogue.py")], { encoding: "utf8" }));

const now = Math.floor(Date.now() / 1000) * 1000;
const retryAt = new Date(now + 3600 * 1000).toISOString();
const dateBefore = (days) => new Date(now - days * 86400 * 1000).toISOString().slice(0, 10);
const pendingDates = [dateBefore(7), dateBefore(6), dateBefore(5)];
const pendingStatus = () => ({
  can_start: true, is_active: false, task: { state: "idle", label: "过去日报" },
  backfill: {
    pending: 3, running: 0, completed: 2, failed: 0,
    next_date: pendingDates[0], next_retry_at: retryAt,
  },
});

const server = http.createServer((request, response) => {
  const requested = new URL(request.url, "http://localhost").pathname;
  const name = requested === "/" ? "index.html" : requested.startsWith("/assets/") ? path.basename(requested) : "";
  if (!["index.html", "app.js", "app.css", "icon.svg", "favicon-32.png"].includes(name)) {
    response.writeHead(404).end();
    return;
  }
  const type = name.endsWith(".js") ? "text/javascript" : name.endsWith(".css") ? "text/css" : name.endsWith(".svg") ? "image/svg+xml" : name.endsWith(".png") ? "image/png" : "text/html";
  response.writeHead(200, { "Content-Type": type });
  response.end(fs.readFileSync(path.join(staticRoot, name)));
});

async function settled(page) {
  await page.waitForFunction(() => {
    const host = document.querySelector("#past-daily-content");
    return host && !host.classList.contains("is-refreshing") && document.querySelector("#backfill-resume");
  });
}

async function refresh(page) {
  const response = page.waitForResponse((item) => new URL(item.url()).pathname === "/api/status/past");
  await page.locator("#past-status-refresh").click();
  await response;
  await settled(page);
}

async function assertMetrics(page, values) {
  assert.deepEqual(await page.locator("#past-daily-content .metric-card strong").allTextContents(), values.map(String));
}

(async () => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(10000);
    const errors = [], externalRequests = [], mutations = [];
    let status = pendingStatus();
    page.on("pageerror", (error) => errors.push(error.message));
    // Block any external request, including unexpected non-API requests.
    await page.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== base) {
        externalRequests.push(request.url());
        return route.abort("blockedbyclient");
      }
      if (!url.pathname.startsWith("/api/")) return route.continue();
      let payload = {};
      if (request.method() !== "GET") mutations.push({ endpoint: url.pathname, method: request.method(), body: request.postDataJSON() });
      if (url.pathname === "/api/auth/status") payload = {
        enabled: true, configured: true, authenticated: true, username: "researcher", role: "owner",
        capabilities: { configure: true, manage_env: true, manage_roles: true, manage_accounts: true, create_accounts: true, download_config: true },
      };
      else if (url.pathname === "/api/i18n") payload = { items: catalogue };
      else if (url.pathname === "/api/settings") payload = {
        config: { enabled_sources: ["arxiv"], arxiv_domains: ["quant-ph"], primary_keywords: ["synthetic"], daily_max_papers_per_run: 5 },
        env: {}, secrets: {}, builtin_sources: [], current_version: "5.0",
      };
      else if (url.pathname === "/api/status/past") payload = status;
      else if (url.pathname === "/api/tasks/backfill_run") payload = { queued: true, mode: "backfill_run" };
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(payload) });
    });

    await page.goto(`${base}/#run/past_daily`);
    await settled(page);
    for (const language of ["zh-CN", "en"]) {
      await page.setViewportSize({ width: 1440, height: 1000 });
      if (await page.locator("html").getAttribute("lang") !== language) {
        await page.locator("#language-button").click();
        await page.waitForFunction((value) => document.documentElement.lang === value, language);
        await settled(page);
      }
      for (const width of [1440, 390]) {
        await page.setViewportSize({ width, height: 1000 });
        status = pendingStatus();
        await refresh(page);
        const resume = page.locator("#backfill-resume");
        assert.equal(await resume.isEnabled(), true, `${language}/${width}: an idle pending queue must be resumable`);
        assert.equal(await resume.innerText(), language === "en" ? "Resume pending queue" : "继续待处理队列");
        await assertMetrics(page, [3, 0, 2, 0]);
        assert((await page.locator("#past-daily-content .metric-card span").first().innerText()).includes(pendingDates[0]));
        const formattedRetry = await page.evaluate(({ language, retryAt }) => new Intl.DateTimeFormat(language === "en" ? "en-US" : "zh-CN", {
          year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
        }).format(new Date(retryAt)), { language, retryAt });
        const cooldown = await page.locator("#backfill-cooldown").innerText();
        assert(cooldown.includes(formattedRetry), `${language}/${width}: cooldown must show the actual retry time`);
        assert(cooldown.includes(language === "en" ? "Source cooling down" : "来源冷却中"));
        await page.evaluate(() => document.fonts.ready);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `${language}/${width}: page overflow`);
        if (process.env.ADR_BACKFILL_SCREENSHOT_DIR) {
          // A previous language's short-lived confirmation must not cover a
          // documentation screenshot or make its text appear untranslated.
          await page.waitForFunction(() => !document.querySelector("#toast .toast"));
          fs.mkdirSync(process.env.ADR_BACKFILL_SCREENSHOT_DIR, { recursive: true });
          await page.screenshot({ path: path.join(process.env.ADR_BACKFILL_SCREENSHOT_DIR, `backfill-cooldown-${language}-${width}.png`), fullPage: true });
        }

        // Edited date inputs must not be silently sent when resuming old work.
        const from = dateBefore(3), to = dateBefore(2);
        await page.locator("#backfill-from").fill(from);
        await page.locator("#backfill-to").fill(to);
        const before = mutations.length;
        const submitted = page.waitForResponse((item) => new URL(item.url()).pathname === "/api/tasks/backfill_run" && item.request().method() === "POST");
        const refreshed = page.waitForResponse((item) => new URL(item.url()).pathname === "/api/status/past");
        await resume.click();
        await submitted;
        await refreshed;
        await settled(page);
        assert.equal(mutations.length, before + 1);
        assert.deepEqual(mutations.at(-1), { endpoint: "/api/tasks/backfill_run", method: "POST", body: { args: { resume_pending: true } } });
        assert.equal(await page.locator("#backfill-from").inputValue(), from);
        assert.equal(await page.locator("#backfill-to").inputValue(), to);
        await assertMetrics(page, [3, 0, 2, 0]);
        assert((await page.locator("#past-daily-content .metric-card span").first().innerText()).includes(pendingDates[0]));

        status = pendingStatus();
        status.backfill.next_retry_at = new Date(now - 1000).toISOString();
        await refresh(page);
        assert.equal(await resume.isEnabled(), true, `${language}/${width}: expired cooldown must remain resumable`);
        assert.equal(await page.locator("#backfill-cooldown").count(), 0);
        await assertMetrics(page, [3, 0, 2, 0]);
        if (process.env.ADR_BACKFILL_SCREENSHOT_DIR) {
          await page.waitForFunction(() => !document.querySelector("#toast").children.length);
          await page.screenshot({ path: path.join(process.env.ADR_BACKFILL_SCREENSHOT_DIR, `backfill-ready-${language}-${width}.png`), fullPage: true });
        }

        status = { ...pendingStatus(), is_active: true, task: { state: "running", label: "过去日报" } };
        await refresh(page);
        assert.equal(await resume.isDisabled(), true, `${language}/${width}: active work must disable resume`);
        status = { ...pendingStatus(), can_start: false };
        await refresh(page);
        assert.equal(await resume.isDisabled(), true, `${language}/${width}: unavailable Worker must disable resume`);
        status = { ...pendingStatus(), backfill: { pending: 0, running: 0, completed: 2, failed: 0 } };
        await refresh(page);
        assert.equal(await resume.isDisabled(), true, `${language}/${width}: completed-only queue must disable resume`);
        await assertMetrics(page, [0, 0, 2, 0]);
        assert.equal(await page.locator("#backfill-cooldown").count(), 0);
        status = { ...pendingStatus(), backfill: { pending: 0, running: 0, completed: 0, failed: 0 } };
        await refresh(page);
        assert.equal(await resume.isDisabled(), true, `${language}/${width}: empty queue must disable resume`);
        assert.equal(await page.locator("#past-daily-content .metric-card").count(), 0);
        assert.equal(await page.locator("#past-daily-content .empty-state").isVisible(), true);
      }
    }
    assert.equal(mutations.length, 4);
    assert.deepEqual(externalRequests, []);
    assert.deepEqual(errors, []);
    console.log("Backfill queue browser checks passed: resume-only request, active/empty guards, retained counters and dates, cooldown retry time, bilingual desktop/mobile layout; zero external requests.");
    await page.close();
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exitCode = 1; }).finally(() => server.close());
