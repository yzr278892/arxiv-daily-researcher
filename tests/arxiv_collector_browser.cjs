"use strict";

// Dedicated arXiv settings checks using a synthetic WebUI fixture.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const { execFileSync } = require("node:child_process");
const { chromium } = require("playwright");
const root = path.resolve(__dirname, "../src/modern_webui");
const version = fs.readFileSync(path.resolve(root, "../../VERSION"), "utf8").trim();
const contactAddress = ["adr-browser", "example.invalid"].join("@");
const catalogue = JSON.parse(execFileSync("python3", ["-c", "import ast,json,sys,pathlib; m=ast.parse(pathlib.Path(sys.argv[1]).read_text()); n=next(n for n in m.body if isinstance(n,ast.AnnAssign) and getattr(n.target,'id','')=='_TRANSLATIONS'); print(json.dumps(ast.literal_eval(n.value)))", path.join(root, "catalogue.py")], {encoding:"utf8"}));
const caps = (role) => ({ configure:role!=="guest", manage_env:["owner","advanced"].includes(role), manage_roles:role==="owner", manage_accounts:["owner","advanced"].includes(role), create_accounts:role!=="guest", download_config:role!=="guest" });
const server = http.createServer((req,res) => {
  const name = req.url === "/" ? "index.html" : path.basename(new URL(req.url,"http://localhost").pathname);
  if (!["index.html","app.js","app-en.js","app.css","icon.svg","favicon-32.png"].includes(name)) return res.writeHead(404).end();
  res.setHeader("Content-Type", name.endsWith("js")?"application/javascript":name.endsWith("css")?"text/css":name.endsWith("html")?"text/html":"image/svg+xml");
  res.end(fs.readFileSync(path.join(root,"static",name)));
});
(async () => {
  await new Promise(resolve => server.listen(0,"127.0.0.1",resolve));
  const browser = await chromium.launch({headless:true});
  try {
    for (const role of ["owner","advanced","user","guest"]) {
      const page = await browser.newPage({viewport:{width:1440,height:1000}});
      const errors=[]; let env={}, configured=false; const saves=[];
      page.on("pageerror",e=>errors.push(e.message));
      let config = {enabled_sources:["arxiv"],domains:["quant-ph"],primary_keywords:["synthetic"],daily_max_papers_per_run:5};
      const settings=()=>({config,env,secrets:{ARXIV_COLLECTOR_TOKEN:configured},builtin_sources:[],current_version:version});
      await page.route("**/api/**",async route=>{
        const endpoint=new URL(route.request().url()).pathname;
        let value={};
        if(endpoint==="/api/auth/status") value={enabled:true,configured:true,authenticated:true,username:"researcher",role,capabilities:caps(role)};
        else if(endpoint==="/api/i18n") value={items:catalogue};
        else if(endpoint==="/api/settings") {
          if (route.request().method() === "PUT") {
            const body = route.request().postDataJSON();
            saves.push(body);
            config = { ...config, ...body.config };
            env = { ...env, ...body.env };
            if (typeof env.ARXIV_COLLECTOR_ENABLED === "boolean") {
              env.ARXIV_COLLECTOR_ENABLED = String(env.ARXIV_COLLECTOR_ENABLED);
            }
            configured = Boolean(env.ARXIV_COLLECTOR_TOKEN) || configured;
            delete env.ARXIV_COLLECTOR_TOKEN;
          }
          value=settings();
        }
        await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(value)});
      });
      await page.goto(`http://127.0.0.1:${server.address().port}/#configuration/data_sources`);
      const card = page.locator('[data-card-id="data_sources:arxiv-collector"]');
      const arxivToggle = page.locator("#source-arxiv");
      const contact = page.locator('[data-field="arxiv_contact_email"]');
      const saveHint = page.locator('[data-card-id="data_sources:arXiv"] [data-save-hint]');
      if(role==="guest") { await page.locator("#app").waitFor(); assert.equal(await card.count(),0); assert.equal(await contact.count(),0); await page.close(); continue; }
      await contact.waitFor();
      assert(await contact.isEditable());
      assert.equal(await contact.getAttribute("type"), "email");
      assert.equal(await contact.inputValue(), "");
      if(role==="user") { assert.equal(await card.count(),0); await page.close(); continue; }
      const toggle = card.locator('[data-field="ARXIV_COLLECTOR_ENABLED"]');
      const token = card.locator('[data-field="ARXIV_COLLECTOR_TOKEN"]');
      const url = card.locator('[data-field="ARXIV_COLLECTOR_URL"]');
      const save = async () => {
        await page.locator("#save-button").click();
        await page.waitForFunction(() => !document.querySelector("#save-button").disabled);
      };
      assert(await card.isVisible());
      assert.equal(await toggle.isChecked(), false);
      assert.equal(await url.isVisible(), false);
      assert.equal(await token.isVisible(), false);
      assert.equal(await url.inputValue(), "");
      if(process.env.ADR_ARXIV_SCREENSHOT_DIR && role==="owner") {
        fs.mkdirSync(process.env.ADR_ARXIV_SCREENSHOT_DIR,{recursive:true});
        for(const language of ["zh-CN","en"]) {
          if(await page.locator("html").getAttribute("lang")!==language) await page.locator("#language-button").click();
          await page.locator(`html[lang="${language}"]`).waitFor();
          await page.evaluate(()=>document.fonts.ready);
          await page.screenshot({path:path.join(process.env.ADR_ARXIV_SCREENSHOT_DIR,`arxiv-local-${language}-1440.png`),fullPage:true,animations:"disabled"});
        }
      }
      await contact.fill(contactAddress);
      await saveHint.waitFor({ state: "visible" });
      await arxivToggle.uncheck();
      await contact.waitFor({ state: "hidden" });
      assert(await card.isVisible());
      await toggle.check();
      await url.waitFor({ state: "visible" });
      assert.equal(await card.locator(".field-help, .hint-text").count(), 0);
      assert.equal(await token.getAttribute("placeholder"),
        await page.locator("html").getAttribute("lang") === "en" ? "Enter token" : "输入令牌");
      await arxivToggle.check();
      assert.equal(await contact.inputValue(), contactAddress);
      await url.fill("https://collector.example.com");
      await token.fill("synthetic-collector-token-0123456789abcdef");
      await save();
      await page.waitForFunction(()=>document.querySelector('[data-field="ARXIV_COLLECTOR_TOKEN"]').value==="");
      await saveHint.waitFor({ state: "hidden" });
      assert.equal(saves.at(-1).config.arxiv_contact_email, contactAddress);
      assert.equal(saves.at(-1).env.ARXIV_COLLECTOR_ENABLED, true);
      assert.equal(saves.at(-1).env.ARXIV_COLLECTOR_TOKEN,"synthetic-collector-token-0123456789abcdef");
      assert(!(await page.locator("body").innerText()).includes("synthetic-collector-token"));
      await toggle.uncheck();
      await url.waitFor({ state: "hidden" });
      await save();
      assert.deepEqual(saves.at(-1).env, { ARXIV_COLLECTOR_ENABLED: false });
      await page.reload();
      await toggle.waitFor();
      assert.equal(await toggle.isChecked(), false);
      assert.equal(await url.isVisible(), false);
      assert.equal(await contact.inputValue(), contactAddress);
      await contact.fill("");
      await toggle.check();
      assert.equal(await url.inputValue(), "https://collector.example.com");
      assert.equal(await token.inputValue(), "");
      await save();
      assert.deepEqual(saves.at(-1).env, { ARXIV_COLLECTOR_ENABLED: true });
      assert.equal(saves.at(-1).config.arxiv_contact_email, "");
      // Older dotenv files infer the enabled state from the existing URL.
      delete env.ARXIV_COLLECTOR_ENABLED;
      await page.reload();
      await toggle.waitFor();
      assert(await toggle.isChecked());
      assert(await url.isVisible());
      for(const language of ["zh-CN","en"]) {
        await page.setViewportSize({width:1440,height:1000});
        if(await page.locator("html").getAttribute("lang")!==language) await page.locator("#language-button").click();
        await card.getByRole("heading", { name: language === "en" ? "Shared arXiv Collector" : "共享 arXiv 采集服务" }).waitFor();
        const contactField = contact.locator("..");
        const label = language === "en" ? "arXiv contact email (optional)" : "arXiv 联系邮箱（可选）";
        const help = language === "en"
          ? "Only direct arXiv API queries send this address. The shared arXiv collector uses its own contact setting."
          : "仅在直接查询 arXiv 时发送此邮箱。共享 arXiv 采集服务使用自己的联系邮箱设置。";
        await page.getByLabel(label).waitFor();
        await contactField.getByText(help, {exact:true}).waitFor();
        for(const width of [1440,390]) {
          await page.setViewportSize({width,height:1000});
          assert(await contact.isVisible());
          assert.equal(await contact.inputValue(), "");
          assert.equal(await token.inputValue(),"");
          assert((await page.evaluate(()=>document.documentElement.scrollWidth))<=width);
          if(process.env.ADR_ARXIV_SCREENSHOT_DIR && role==="owner") {
            fs.mkdirSync(process.env.ADR_ARXIV_SCREENSHOT_DIR,{recursive:true});
            await page.waitForFunction(()=>!document.querySelector("#toast").children.length);
            await page.evaluate(()=>document.fonts.ready);
            await page.screenshot({path:path.join(process.env.ADR_ARXIV_SCREENSHOT_DIR,`arxiv-collector-${language}-${width}.png`),fullPage:true});
          }
        }
      }
      assert.deepEqual(errors,[]); await page.close();
    }
    console.log("arXiv settings browser checks passed: contact email and collector persistence, toggles, legacy defaults, role boundaries, bilingual desktop/mobile layout.");
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1}).finally(()=>server.close());
