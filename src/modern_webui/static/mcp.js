const TOOL_GROUPS = {
  config: ["配置", "Configuration"],
  reports: ["报告", "Reports"],
  papers: ["论文", "Papers"],
  database: ["数据库", "Database"],
  tasks: ["任务", "Tasks"],
  other: ["其他", "Other"],
};

export function mountMcpPanel(host, model, {
  api, language, isCurrent, escapeHtml, formatTime, section, toast, clearMcpSecret, writeClipboardText, selectCopyText,
}) {
  const text = (zh, en) => language === "en" ? en : zh;
  const el = (selector) => host.querySelector(selector);
  const esc = escapeHtml;
  const statusPath = `/api/mcp/status?lang=${language}`;
  const endpoint = new URL(model.endpoint || "/mcp", window.location.origin);
  const owner = model.owner === true;
  const tools = model.tools || [];
  const scopes = model.scopes || [];
  const scopeLabels = new Map(scopes.map(({ id, label }) => [id, label]));
  const scopeRequirements = new Map(scopes.map(({ id, requires = [] }) => [id, requires]));
  let tokens = model.tokens || [];
  let enabled = model.enabled === true;
  let tokenBusy = false;
  let issuedId = null;

  const service = section(text("MCP 服务", "MCP service"), `
    ${owner || enabled ? "" : `<p class="info-box mcp-notice">${text("MCP 已关闭，请联系管理员开启。", "MCP is off. Ask the administrator to turn it on.")}</p>`}
    <div class="mcp-endpoint">
      <span class="mcp-field-label">${text("连接地址", "Server URL")}</span>
      <div class="mcp-copy-row"><code id="mcp-endpoint" tabindex="0">${esc(endpoint.href)}</code>
        <button class="secondary-button" type="button" data-mcp-copy="mcp-endpoint">${text("复制地址", "Copy URL")}</button></div>
    </div>`, {
    className: "mcp-service-card",
    actions: owner ? `
      <label class="toggle-field compact-toggle">
        <input id="mcp-service-toggle" type="checkbox" role="switch" aria-label="${text("MCP 服务", "MCP service")}">
        <i aria-hidden="true"></i>
      </label>` : "",
  });

  const groups = new Map(Object.keys(TOOL_GROUPS).map((group) => [group, []]));
  for (const tool of tools) {
    (groups.get(tool.group) || groups.get("other")).push(tool);
  }
  const toolGroups = Array.from(groups).filter(([, group]) => group.length).map(([id, group]) => {
    const title = text(...TOOL_GROUPS[id]);
    return `<section class="mcp-tool-group" aria-labelledby="mcp-group-${id}">
      <h3 id="mcp-group-${id}">${title}</h3>
      <div class="mcp-capsules">${group.map((tool) => `
        <details class="mcp-tool" id="mcp-tool-${esc(tool.name)}" name="mcp-tools-${id}">
          <summary>${esc(tool.title)}</summary>
          <p class="mcp-tool-description">${esc(tool.description)}</p>
        </details>
      `).join("")}</div>
    </section>`;
  }).join("");
  const toolCard = section(text("工具", "Tools"),
    toolGroups ? `<div class="mcp-tool-groups">${toolGroups}</div>`
      : `<p class="empty-state">${text("暂无可查看的工具。", "There are no tools to show.")}</p>`);

  const tokenCard = section(text("访问令牌", "Access tokens"), `
    <form id="mcp-token-form" hidden autocomplete="off">
      <fieldset id="mcp-token-fields" class="mcp-token-fields">
        <div class="mcp-token-fields-row">
          <label class="form-field"><span>${text("令牌名称", "Token label")}</span><input name="label" required maxlength="80"></label>
          <label class="form-field"><span>${text("有效期（天）", "Expires in days")}</span><input name="expires_in_days" type="number" min="1" max="365" step="1" value="30" required></label>
          <label class="toggle-field compact-toggle mcp-token-permanent">
            <span>${text("永久有效", "Never expires")}</span>
            <input name="permanent" type="checkbox" role="switch"><i aria-hidden="true"></i>
          </label>
        </div>
        <fieldset class="mcp-scope-fields">
          <legend>${text("权限", "Permissions")}</legend>
          <div class="mcp-scopes">${scopes.map(({ id, label }) => `
            <label class="permission-capsule mcp-scope">
              <input type="checkbox" name="scope" value="${esc(id)}" checked>
              <span>${esc(label)}</span>
            </label>`).join("")}</div>
        </fieldset>
        <button class="primary-button" type="submit">${text("创建令牌", "Create token")}</button>
      </fieldset>
      <p id="mcp-token-form-error" class="error-message" role="alert" hidden></p>
    </form>
    <div id="mcp-token-list"></div>
    <button class="secondary-button" id="mcp-token-retry" type="button" hidden>${text("重试读取令牌列表", "Retry loading tokens")}</button>`, {
    actions: `<button class="primary-button" id="mcp-token-open" type="button" aria-expanded="false" aria-controls="mcp-token-form">${text("签发令牌", "Issue token")}</button>`,
  });

  host.innerHTML = service + toolCard + tokenCard;

  const serviceToggle = el("#mcp-service-toggle");
  if (serviceToggle) {
    serviceToggle.checked = enabled;
    serviceToggle.addEventListener("change", async () => {
      serviceToggle.disabled = true;
      try {
        const result = await api("/api/mcp/settings", { method: "POST", body: { enabled: serviceToggle.checked } });
        if (!isCurrent()) return;
        enabled = result.enabled === true;
        toast(enabled ? text("MCP 已开启。", "MCP enabled.") : text("MCP 已关闭。", "MCP disabled."));
      } catch (error) {
        if (isCurrent() && !error.sessionExpired) toast(text("无法更新 MCP 状态。", "Could not update the MCP service."), "error");
      } finally {
        if (isCurrent()) {
          serviceToggle.checked = enabled;
          serviceToggle.disabled = false;
        }
      }
    });
  }
  const openForm = el("#mcp-token-open");
  const form = el("#mcp-token-form");
  const fields = el("#mcp-token-fields");
  const errorNode = el("#mcp-token-form-error");
  const list = el("#mcp-token-list");
  const retry = el("#mcp-token-retry");
  const permanent = form.elements.permanent;
  const expiry = form.elements.expires_in_days;
  const scopeInputs = [...form.querySelectorAll("[name=scope]")];
  const reveal = document.createElement("div");
  reveal.id = "mcp-token-reveal";
  reveal.className = "mcp-token-reveal";
  reveal.hidden = true;
  reveal.innerHTML = `
    <label class="mcp-field-label" for="mcp-issued-token" tabindex="-1">${text("请复制并保存令牌。明文只显示一次。", "Copy and save this token. Its value is shown only once.")}</label>
    <div class="mcp-copy-row">
      <input id="mcp-issued-token" type="text" readonly spellcheck="false" autocomplete="off">
      <button class="secondary-button" type="button" data-mcp-copy="mcp-issued-token">${text("复制令牌", "Copy token")}</button>
      <button class="secondary-button" id="mcp-token-done" type="button">${text("完成", "Done")}</button>
    </div>`;
  const issuedSecret = reveal.querySelector("#mcp-issued-token");
  host.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-mcp-copy]");
    if (!button) return;
    const node = el(`#${button.dataset.mcpCopy}`);
    const isInput = node instanceof HTMLInputElement;
    const value = isInput ? node.value : node.textContent;
    if (!value) return;
    const canCopy = () => isCurrent() && (!isInput || (!reveal.hidden && node.value === value));
    if (await writeClipboardText(value, canCopy)) {
      if (isCurrent()) toast(text("已复制。", "Copied."));
    } else if (canCopy()) {
      selectCopyText(node);
      toast(text("已选中文本，请手动复制。", "Text selected. Copy it manually."), "error");
    }
  });

  function updateExpiry() {
    expiry.disabled = permanent.checked;
  }
  permanent.addEventListener("change", updateExpiry);

  function drawTokens(openIssued = false) {
    const expanded = new Set(Array.from(list.querySelectorAll(".mcp-token-info[open]"), (row) => row.dataset.tokenId));
    const scrollTop = list.firstElementChild?.scrollTop || 0;
    const focused = reveal.contains(document.activeElement) ? document.activeElement : null;
    if (openIssued) expanded.add(issuedId);
    list.innerHTML = tokens.length ? `<ul class="mcp-tokens">${tokens.map((token) => {
      const neverExpires = token.expires_at === null;
      const expired = !neverExpires && Date.parse(token.expires_at) <= Date.now();
      const status = `<span class="mcp-access${expired ? " is-expired" : ""}">${expired ? text("已过期", "Expired") : text("有效", "Active")}</span>`;
      const dates = [
        [text("签发时间", "Issued"), formatTime(token.created_at)],
        [text("到期时间", "Expires"), neverExpires ? text("永久有效", "Never expires") : formatTime(token.expires_at)],
        [text("最近使用", "Last used"), token.last_used_at ? formatTime(token.last_used_at) : text("尚未使用", "Never used")],
      ];
      return `<li class="mcp-token">
        <details class="mcp-token-info" data-token-id="${esc(token.id)}"${expanded.has(token.id) ? " open" : ""}>
          <summary class="mcp-token-summary">
            <strong>${esc(token.label)}</strong>
            <span class="mcp-token-scopes">${(token.scopes || []).filter((id) => scopeLabels.has(id)).map((id) => `<span class="mcp-access">${esc(scopeLabels.get(id))}</span>`).join("")}</span>
          </summary>
          <dl class="mcp-token-dates">
            <div><dt>${text("状态", "Status")}</dt><dd>${status}</dd></div>
            ${dates.map(([label, value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("")}
          </dl>
        </details>
        <button class="danger-button" type="button" data-mcp-revoke="${esc(token.id)}"${tokenBusy ? " disabled" : ""}
          aria-label="${esc(text(`撤销令牌 ${token.label}`, `Revoke token ${token.label}`))}">${text("撤销", "Revoke")}</button>
      </li>`;
    }).join("")}</ul>` : `<p class="empty-state">${text("暂无访问令牌。", "No access tokens yet.")}</p>`;
    if (!reveal.hidden) {
      const issuedRow = list.querySelector(`[data-token-id="${CSS.escape(issuedId)}"]`);
      issuedRow.append(reveal);
    }
    list.firstElementChild.scrollTop = openIssued ? 0 : scrollTop;
    focused?.focus({ preventScroll: true });
  }

  function setBusy(busy) {
    tokenBusy = busy;
    openForm.disabled = busy;
    fields.disabled = busy;
    retry.disabled = busy;
    list.querySelectorAll("[data-mcp-revoke]").forEach((button) => { button.disabled = busy; });
  }

  async function reloadTokens() {
    try {
      const updated = await api(statusPath);
      if (!isCurrent()) return;
      if (!Array.isArray(updated.tokens)) throw new Error("Missing token list");
      const issuedRow = updated.tokens.find(({ id }) => id === issuedId);
      if (!reveal.hidden && !issuedRow) throw new Error("Issued token missing from the token list");
      // Keep the reveal in view when another session issued tokens at the same time.
      tokens = reveal.hidden ? updated.tokens : [issuedRow, ...updated.tokens.filter(({ id }) => id !== issuedId)];
      drawTokens();
      retry.hidden = true;
    } catch (error) {
      if (!isCurrent() || error.sessionExpired) return;
      retry.hidden = false;
      toast(text("无法读取令牌列表。", "Could not load the access tokens."), "error");
    }
  }

  function showForm(open) {
    form.hidden = !open;
    openForm.setAttribute("aria-expanded", String(open));
    openForm.textContent = open ? text("收起表单", "Close form") : text("签发令牌", "Issue token");
    if (open) form.elements.label.focus();
  }

  function showFormError(message = "") {
    errorNode.textContent = message;
    errorNode.hidden = !message;
  }

  drawTokens();
  openForm.addEventListener("click", () => showForm(form.hidden));
  form.addEventListener("input", () => showFormError());
  form.addEventListener("change", (event) => {
    const input = event.target;
    if (input.name !== "scope") return;
    const selected = scopeRequirements.get(input.value);
    for (const option of scopeInputs) {
      const related = input.checked ? selected.includes(option.value) : scopeRequirements.get(option.value).includes(input.value);
      if (related) option.checked = input.checked;
    }
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (tokenBusy) return;
    const values = new FormData(form);
    const label = values.get("label").trim();
    const selected = values.getAll("scope");
    if (!label) {
      showFormError(text("请填写令牌名称。", "Enter a label for the token."));
      form.elements.label.focus();
      return;
    }
    if (!selected.length) {
      showFormError(text("请选择至少一项权限。", "Select at least one permission."));
      form.querySelector("[name=scope]")?.focus();
      return;
    }
    showFormError();
    setBusy(true);
    const expiresInDays = permanent.checked ? null : Number(values.get("expires_in_days"));
    const exposure = new AbortController();
    window.addEventListener("pagehide", () => exposure.abort(), { once: true, signal: exposure.signal });
    try {
      const { token, id } = await api("/api/mcp/tokens", { method: "POST", body: {
        label, scopes: selected, expires_in_days: expiresInDays,
      } });
      if (!isCurrent() || exposure.signal.aborted) return;
      if (typeof id !== "string" || !id || typeof token !== "string" || !token) throw new Error("Invalid issued token");
      const issuedAt = Date.now();
      // The issue response has the secret and ID only. Show it immediately,
      // then use the server's metadata as soon as it is available.
      tokens = [{
        id, label, scopes: selected.sort(),
        created_at: new Date(issuedAt).toISOString(),
        expires_at: expiresInDays === null ? null : new Date(issuedAt + expiresInDays * 86400000).toISOString(),
        last_used_at: null,
      }, ...tokens.filter((item) => item.id !== id)];
      form.reset();
      updateExpiry();
      showForm(false);
      issuedId = id;
      reveal.hidden = false;
      issuedSecret.value = token;
      drawTokens(true);
      reveal.querySelector("label").focus();
      await reloadTokens();
    } catch (error) {
      if (isCurrent() && !error.sessionExpired) {
        showFormError([400, 403].includes(error.status) ? error.message : text("签发令牌失败，请重试。", "Could not issue the token. Try again."));
      }
    } finally {
      exposure.abort();
      if (isCurrent()) setBusy(false);
    }
  });
  reveal.querySelector("#mcp-token-done").addEventListener("click", () => {
    clearMcpSecret();
    reveal.parentElement?.querySelector("summary").focus({ preventScroll: true });
  });
  list.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-mcp-revoke]");
    if (!button || tokenBusy) return;
    const id = button.dataset.mcpRevoke;
    const token = tokens.find((item) => item.id === id);
    if (!token || !window.confirm(text(`撤销令牌「${token.label}」？`, `Revoke the token “${token.label}”?`))) return;
    setBusy(true);
    try {
      await api(`/api/mcp/tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (!isCurrent()) return;
      if (id === issuedId) {
        clearMcpSecret();
        issuedId = null;
      }
      tokens = tokens.filter((item) => item.id !== id);
      drawTokens();
      toast(text("令牌已撤销。", "Token revoked."));
    } catch (error) {
      if (isCurrent() && !error.sessionExpired) toast(text("撤销令牌失败，请重试。", "Could not revoke the token. Try again."), "error");
    } finally {
      if (isCurrent()) setBusy(false);
    }
  });
  retry.addEventListener("click", async () => {
    setBusy(true);
    await reloadTokens();
    if (isCurrent()) setBusy(false);
  });
}
