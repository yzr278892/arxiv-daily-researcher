/* Archived report preview sanitization, KaTeX asset loading, and iframe control bridge.
 * Loaded before app.js; functions are shared in the browser global scope.
 */
"use strict";

function appendReportMarkup(rawHtml, markup, closingTag) {
  const source = String(rawHtml || "");
  const pattern = new RegExp(`</${closingTag}\\s*>`, "i");
  return pattern.test(source)
    ? source.replace(pattern, () => `${markup}</${closingTag}>`)
    : `${source}${markup}`;
}

const REPORT_DANGEROUS_ELEMENTS = [
  "script", "iframe", "frame", "frameset", "object", "embed", "base",
  "meta[http-equiv]", "meta[name='referrer' i]", "applet", "template", "link",
  "animate", "set", "animatemotion", "animatetransform", "handler", "foreignobject", "maction",
].join(", ");

const REPORT_URL_ATTRIBUTES = new Set([
  "href", "xlink:href", "src", "action", "poster", "data", "background", "cite", "longdesc",
]);

function isSafeReportUrl(rawValue, { allowImageData = false } = {}) {
  const normalized = String(rawValue || "").replace(/[\u0000-\u001f\u007f]+/g, "").trim();
  if (!normalized || normalized.startsWith("#")) return true;
  if (allowImageData && /^data:image\/(?:png|jpeg|jpg|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(normalized)) {
    return true;
  }
  const schemeMatch = /^([a-z][a-z0-9+.-]*):/i.exec(normalized);
  if (!schemeMatch) {
    // Allow relative paths (but reject protocol-relative //evil.example).
    return !normalized.startsWith("//");
  }
  const scheme = schemeMatch[1].toLowerCase();
  if (allowImageData) return scheme === "http" || scheme === "https";
  return scheme === "http" || scheme === "https" || scheme === "mailto";
}

function isSafeReportSrcset(rawValue) {
  let rest = String(rawValue || "").trim();
  if (!rest) return false;
  const candidatePattern = /^((?:data:[^,\s]+,[^\s,]+|[^\s,]+))(?:\s+(?:\d+(?:\.\d+)?[wx]))?\s*(?:,\s*|$)/i;
  while (rest) {
    const match = candidatePattern.exec(rest);
    if (!match) return false;
    if (!isSafeReportUrl(match[1], { allowImageData: true })) return false;
    rest = rest.slice(match[0].length);
  }
  return true;
}

function isSafeInlineStyle(rawValue) {
  const cleaned = String(rawValue || "").replace(/[\u0000-\u001f\u007f]+/g, "");
  if (/(?:expression\s*\(|javascript:|vbscript:|@import|behavior\s*:|-moz-binding)/i.test(cleaned)) {
    return false;
  }
  const urls = cleaned.matchAll(/url\s*\(\s*(?:"([^"]*)"|'([^']*)'|([^)]*))\s*\)/gi);
  for (const match of urls) {
    const target = (match[1] ?? match[2] ?? match[3] ?? "").trim();
    if (target && !isSafeReportUrl(target, { allowImageData: true })) return false;
  }
  return true;
}

function sanitizeArchivedReportHtml(rawHtml) {
  // DOMParser creates an inert document. Archived reports may come from an
  // import or backup, so none of their executable content can share the
  // control bridge's realm, even though the iframe has an opaque origin.
  const document = new DOMParser().parseFromString(String(rawHtml || ""), "text/html");
  document.querySelectorAll(REPORT_DANGEROUS_ELEMENTS).forEach((node) => node.remove());
  document.querySelectorAll("style").forEach((styleNode) => {
    const css = String(styleNode.textContent || "");
    if (/@import|expression\s*\(|javascript:|vbscript:/i.test(css)) {
      styleNode.textContent = css
        .replace(/@import\b[^;\n]*;?/gi, "")
        .replace(/expression\s*\([^)]*\)/gi, "")
        .replace(/(?:javascript|vbscript):/gi, "");
    }
  });
  document.querySelectorAll(".nr-revision-pill[title]").forEach((node) => node.removeAttribute("title"));
  document.querySelectorAll("*").forEach((element) => {
    const tag = element.tagName.toLowerCase();
    for (const attribute of Array.from(element.attributes)) {
      const name = attribute.name.toLowerCase();
      if (
        name.startsWith("on")
        || name === "srcdoc"
        || name === "formaction"
        || name === "xlink:actuate"
        || name === "xlink:show"
        || name === "dynsrc"
        || name === "lowsrc"
      ) {
        element.removeAttribute(attribute.name);
      } else if (name === "srcset") {
        if (!isSafeReportSrcset(attribute.value)) element.removeAttribute(attribute.name);
      } else if (name === "style") {
        if (!isSafeInlineStyle(attribute.value)) element.removeAttribute(attribute.name);
      } else if (REPORT_URL_ATTRIBUTES.has(name)) {
        const allowImageData = name === "src" && (tag === "img" || tag === "source");
        if (!isSafeReportUrl(attribute.value, { allowImageData })) {
          element.removeAttribute(attribute.name);
        }
      }
    }
  });
  return `<!doctype html>${document.documentElement.outerHTML}`;
}

function buildReportMathHtml(rawHtml) {
  // Replace the report generator's old KaTeX resources and delimiter
  // settings after removing every archived script and inline event handler.
  const sanitized = sanitizeArchivedReportHtml(rawHtml);
  const resourceTags = /<link\b(?:[^"'<>]|"[^"]*"|'[^']*')*>/gi;
  const katexResource = /(?:^|\/)(?:katex(?:\.min)?\.(?:js|css)|contrib\/auto-render(?:\.min)?\.js)(?:[?#].*)?$/i;
  const html = sanitized.replace(resourceTags, (tag) => {
    const attribute = /\s(?:src|href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i.exec(tag);
    const url = attribute?.[1] ?? attribute?.[2] ?? attribute?.[3] ?? "";
    return katexResource.test(url) ? "" : tag;
  });
  if (!/\\[([]|\$\$|\$[^\s$<][^$\n<]{0,4096}\$/.test(html)) return html;

  const assets = new URL("/assets/", window.location.origin);
  const vendor = "vendor/katex/0.19.1/";
  const asset = (name) => escapeAttribute(new URL(name, assets).href);
  const style = `<link rel="stylesheet" href="${asset(vendor + "katex.min.css")}" crossorigin="anonymous">`;
  const scripts = [vendor + "katex.min.js", vendor + "contrib/auto-render.min.js", "report-preview-math.js"]
    .map((name) => `<script defer src="${asset(name)}"></script>`)
    .join("");
  return appendReportMarkup(html, style + scripts, "head");
}

function reportArxivUrl(href) {
  if (typeof href !== "string" || href.length > 2048) return null;
  try {
    const url = new URL(href);
    if (!["http:", "https:"].includes(url.protocol)
        || !["arxiv.org", "www.arxiv.org", "export.arxiv.org"].includes(url.hostname)
        || url.username || url.password || url.port) return null;
    const match = /^\/(abs|pdf)\/(\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*\/\d{7})(v[1-9]\d*)?(\.pdf)?\/?$/i.exec(url.pathname);
    if (!match) return null;
    const [, view, paperId, version, extension] = match;
    const page = view.toLowerCase();
    if (extension && page !== "pdf") return null;
    return `https://arxiv.org/${page}/${paperId}${version?.toLowerCase() || ""}${url.hash}`;
  } catch (_) {
    return null;
  }
}

function wireReportArxivLinks(normalizeUrl) {
  function handleLink(event) {
    if (!event.isTrusted || event.defaultPrevented || event.button > 1) return;
    const anchor = event.target?.closest?.("a[href]");
    const url = normalizeUrl(anchor?.getAttribute("href"));
    if (!url) return;
    event.preventDefault();
    window.parent.postMessage({ type: "adr-report-open-arxiv", url }, "*");
  }
  document.addEventListener("click", handleLink);
  document.addEventListener("auxclick", handleLink);
}

function wireReportThemeSync(allowed) {
  window.addEventListener("message", (event) => {
    if (event.source !== window.parent) return;
    const data = event.data || {};
    if (data.type !== "adr-report-theme") return;
    const { dataset } = document.documentElement;
    if (data.glass === "on" || data.glass === "off") dataset.glass = data.glass;
    if (dataset.reportTemplate === "v2" && allowed.includes(data.theme)) dataset.theme = data.theme;
  });
}

function wireReportPaperControls(token) {
  const channel = new MessageChannel();
  const port = channel.port1;
  const normalize = (value) => String(value || "").normalize().replace(/\s+/g, " ").trim().toLowerCase();
  const paperKey = ({ source, paper_id, card_token }) => card_token || JSON.stringify([source, paper_id]);
  const isV2 = document.documentElement.dataset.reportTemplate === "v2";
  const icons = {
    star: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8-6.2-3.2L5.8 21 7 14.2l-5-4.9 6.9-1L12 2Z"/></svg>',
    like: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 10v12M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/></svg>',
    dislike: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 14V2M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/></svg>',
  };

  document.querySelectorAll(".revision-label").forEach((node) => {
    const text = normalize(node.textContent);
    if (/^v\d+$/.test(text) || text === "↻ 重试") node.remove();
  });
  // Capture the title and link before deferred KaTeX rendering rewrites title text.
  const cards = [...document.querySelectorAll(".card.pass,.card.fail")].map((card) => {
    const heading = card.querySelector(".card-title") || card.querySelector("h3,h4");
    const link = heading?.matches("a[href]") ? heading : heading?.querySelector("a[href]");
    const title = (link || heading || card.querySelector(".field"))?.cloneNode(true);
    title?.querySelectorAll(".badge,.revision-label").forEach((node) => node.remove());
    return {
      card,
      title: normalize(title?.textContent).replace(/^[0-9]+\.\s+/, ""),
      url: link?.getAttribute("href")?.trim() || "",
    };
  });

  function setPreference(bar, value) {
    const preference = value === "like" || value === "dislike" ? value : "none";
    bar.dataset.current = preference;
    bar.querySelectorAll(".adr-report-mark-btn").forEach((item) => {
      const active = (item.dataset.preference || "like") === preference;
      item.classList.toggle("active", active);
      item.setAttribute("aria-pressed", String(active));
    });
  }

  port.onmessage = ({ data: { candidates, labels, zoteroAvailable } }) => {
    const byIndex = new Map();
    const byUrl = new Map();
    const byTitle = new Map();
    const groups = new Map();
    const mounted = new Map();

    function register(map, key, paper) {
      if (!map.has(key)) map.set(key, paper);
      else {
        const known = map.get(key);
        if (known && paperKey(known) !== paperKey(paper)) map.set(key, null);
      }
    }

    candidates.forEach((paper) => {
      if (Number.isInteger(paper.card_index)) register(byIndex, paper.card_index, paper);
      if (paper.url) register(byUrl, paper.url, paper);
      if (paper.title) register(byTitle, normalize(paper.title), paper);
    });

    function findPaper(title, url, index) {
      const atIndex = byIndex.get(index);
      // A separately fetched report may have been rewritten. Confirm its card
      // with the link or title before using its position or falling back by key.
      const agrees = (paper) => {
        if (typeof paper.url === "string" && paper.url !== url) return false;
        const paperTitle = normalize(paper.title);
        return title && paperTitle ? title === paperTitle : Boolean(url && paper.url === url);
      };
      if (atIndex && agrees(atIndex)) return atIndex;
      const byLink = byUrl.get(url);
      if (byLink && agrees(byLink)) return byLink;
      const named = byTitle.get(title);
      return named && agrees(named) ? named : null;
    }

    function buttonLabel(button, label, unavailable) {
      const description = unavailable ? `${label} · ${unavailable}` : label;
      button.title = description;
      button.setAttribute("aria-label", description);
    }

    cards.forEach(({ card, title, url }, index) => {
      const paper = findPaper(title, url, index);
      const bar = document.createElement("div");
      bar.className = "adr-report-mark-bar";
      if (paper) {
        const key = paperKey(paper);
        if (!groups.has(key)) groups.set(key, { paper, bars: [], marking: false });
        const group = groups.get(key);
        group.bars.push(bar);
        mounted.set(bar, group);
        bar.dataset.source = paper.source;
        if (paper.paper_id) bar.dataset.paperId = paper.paper_id;
      }
      const unavailable = paper ? "" : labels.unavailable;
      let preferenceUnavailable = unavailable;
      if (paper?.card_token) preferenceUnavailable = labels.preferenceUnavailable;
      if (paper?.preference === null) preferenceUnavailable = labels.preferenceReadFailed;
      const star = document.createElement("button");
      star.type = "button";
      star.className = zoteroAvailable
        ? "adr-report-star-btn adr-report-zotero-btn"
        : "adr-report-star-btn adr-report-mark-btn";
      const starUnavailable = zoteroAvailable ? unavailable : preferenceUnavailable;
      star.disabled = Boolean(starUnavailable);
      star.innerHTML = icons.star;
      buttonLabel(star, zoteroAvailable ? labels.zotero : labels.favorite, starUnavailable);
      bar.append(star);

      for (const preference of ["like", "dislike"]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "adr-report-mark-btn";
        button.dataset.preference = preference;
        button.disabled = Boolean(preferenceUnavailable);
        buttonLabel(button, labels[preference], preferenceUnavailable);
        button.innerHTML = icons[preference];
        bar.append(button);
      }
      setPreference(bar, paper?.preference);
      const header = isV2 ? card.querySelector(".card-head") : null;
      const field = isV2 ? null : card.querySelector(".field");
      if (header) header.append(bar);
      else {
        bar.dataset.layout = field ? "legacy" : "fallback";
        (field || card).prepend(bar);
      }
    });

    port.onmessage = ({ data }) => {
      const group = groups.get(paperKey(data));
      if (!group) return;
      if (data.type === "adr-report-mark-state") {
        group.marking = false;
        group.bars.forEach((bar) => {
          setPreference(bar, data.preference);
          bar.querySelectorAll(".adr-report-mark-btn").forEach((button) => button.removeAttribute("aria-disabled"));
        });
      } else if (data.type === "adr-report-zotero-state") {
        group.bars.forEach((bar) => {
          const button = bar.querySelector(".adr-report-zotero-btn");
          button.disabled = Boolean(data.saved || data.unavailable);
          button.classList.toggle("active", Boolean(data.saved));
          buttonLabel(button, data.title || labels.zotero, data.unavailable);
        });
      }
    };
    document.addEventListener("click", (event) => {
      const item = event.target?.closest?.(".adr-report-mark-btn,.adr-report-zotero-btn");
      if (!item || item.disabled) return;
      const bar = item.closest(".adr-report-mark-bar");
      const group = mounted.get(bar);
      if (!group) return;
      event.preventDefault();
      const { source, paper_id, card_token } = group.paper;
      const identity = card_token ? { card_token } : { source, paper_id };
      if (item.matches(".adr-report-zotero-btn")) {
        group.bars.forEach((entry) => { entry.querySelector(".adr-report-zotero-btn").disabled = true; });
        port.postMessage({ type: "adr-report-zotero-save", ...identity });
        return;
      }
      if (group.marking) return;
      group.marking = true;
      const mark = item.dataset.preference || "like";
      const preference = mark === bar.dataset.current ? "none" : mark;
      group.bars.forEach((entry) => {
        setPreference(entry, preference);
        entry.querySelectorAll(".adr-report-mark-btn").forEach((button) => button.setAttribute("aria-disabled", "true"));
      });
      port.postMessage({ type: "adr-report-mark", ...identity, preference });
    });
  };
  // The port belongs to this document, even if the iframe later navigates.
  window.parent.postMessage({ type: "adr-report-controls-ready", token }, "*", [channel.port2]);
}

// Archived v2 reports embed the stylesheet available when they were generated.
const REPORT_YELLOW_THEME_STYLES = `
  :root[data-theme="yellow"] {
    color-scheme: light;
    --r-bg: #faf4e2;
    --r-surface: #fffdf7;
    --r-surface-soft: #fbf6e6;
    --r-surface-hover: #f4edd8;
    --r-border: #e9dfc5;
    --r-border-strong: #d9caa6;
    --r-text: #2b2418;
    --r-text-sec: #503e25;
    --r-muted: #65563d;
    --r-brand: #765615;
    --r-brand-strong: #624615;
    --r-brand-soft: #f7eac5;
    --r-brand-line: #dbc686;
    --r-shadow: 0 1px 2px rgba(68, 50, 25, .05), 0 4px 14px -6px rgba(68, 50, 25, .08);
  }
  :root[data-theme="yellow-dark"] {
    color-scheme: dark;
    --r-bg: #191711;
    --r-surface: #272218;
    --r-surface-soft: #2e281d;
    --r-surface-hover: #332d20;
    --r-border: #3a3225;
    --r-border-strong: #554832;
    --r-text: #f5ebd5;
    --r-text-sec: #e0d0ad;
    --r-muted: #bcad8e;
    --r-brand: #e3bf6b;
    --r-brand-strong: #f2d897;
    --r-brand-soft: rgba(227, 191, 107, .14);
    --r-brand-line: rgba(227, 191, 107, .36);
    --r-blue: #8dc2e8;
    --r-blue-soft: rgba(99, 166, 218, .15);
    --r-blue-line: rgba(99, 166, 218, .32);
    --r-blue-text: #c6e0f5;
    --r-pass: #6fd197;
    --r-pass-soft: rgba(111, 209, 151, .12);
    --r-pass-line: rgba(111, 209, 151, .3);
    --r-fail: #ea917f;
    --r-fail-soft: rgba(234, 145, 127, .12);
    --r-fail-line: rgba(234, 145, 127, .3);
    --r-amber: #e2b85b;
    --r-amber-soft: rgba(226, 184, 91, .11);
    --r-amber-line: rgba(226, 184, 91, .28);
    --r-shadow: 0 2px 10px rgba(0, 0, 0, .28);
  }
  :root[data-theme="yellow-dark"] .nr-heat-tile:is(.is-mid, .is-high) { color: #fff; }
`;

const REPORT_PAPER_CONTROL_STYLES = `
  .adr-report-mark-bar {
    --adr-control-fill: var(--r-surface-soft, #fafafa);
    --adr-control-highlight: rgba(255, 255, 255, .8);
    display: flex; flex: 0 0 auto; flex-wrap: wrap; align-items: center; gap: 5px;
  }
  @supports (color: color-mix(in srgb, white, transparent)) {
    :root:not([data-glass="off"]) .adr-report-mark-bar {
      --adr-control-fill: color-mix(in srgb, var(--r-surface-soft, #fafafa) 88%, transparent);
    }
  }
  :root[data-theme$="dark"] .adr-report-mark-bar {
    --adr-control-highlight: rgba(235, 251, 254, .16);
  }
  :root[data-report-template="v2"][data-theme="yellow-dark"] .adr-report-mark-bar {
    --adr-control-highlight: rgba(255, 237, 190, .16);
  }
  :root[data-glass="off"] .adr-report-mark-bar {
    --adr-control-highlight: transparent;
  }
  .adr-report-mark-bar[data-layout="legacy"] { float: right; margin-inline-start: 12px; margin-bottom: 4px; }
  .adr-report-mark-bar[data-layout="fallback"] { justify-content: flex-end; margin-bottom: 8px; }
  .card-head:has(> .adr-report-mark-bar) { display: flex; flex-wrap: wrap; align-items: flex-start; gap: 10px; }
  .card-head:has(> .adr-report-mark-bar) > .card-title { min-width: 0; flex: 1 1 9rem; overflow-wrap: anywhere; }
  .adr-report-mark-bar > button {
    display: inline-flex; align-items: center; justify-content: center; min-width: 29px; min-height: 26px;
    padding: 4px 7px; border: 1px solid var(--r-border-strong, #c4c4c4); border-radius: 8px;
    background: var(--adr-control-fill);
    box-shadow: inset 0 1px 0 var(--adr-control-highlight);
    color: var(--r-muted, #526256);
    cursor: pointer; font: inherit; font-size: 13px; line-height: 1;
  }
  :root[data-report-template="v2"] .adr-report-mark-bar > button { min-height: 29px; }
  .adr-report-mark-bar > button:not(:disabled):hover { border-color: var(--r-brand-line, #b3d2bd); background-color: var(--r-brand-soft, #eaf5ee); }
  .adr-report-mark-bar > button:focus-visible { outline: 2px solid var(--r-brand, #3d7957); outline-offset: 2px; }
  .adr-report-mark-bar > button:disabled:not(.active) { opacity: .55; cursor: not-allowed; }
  .adr-report-mark-bar > button.active[data-preference="like"] {
    color: var(--r-pass, #167a48); border-color: var(--r-pass-line, #add7be); background-color: var(--r-pass-soft, #e4f4eb);
  }
  .adr-report-mark-bar > button.active[data-preference="dislike"] {
    color: var(--r-fail, #b93830); border-color: var(--r-fail-line, #e7b6b0); background-color: var(--r-fail-soft, #fbeae8);
  }
  .adr-report-mark-bar > button.active svg { fill: currentColor; }
  .adr-report-mark-bar > button.adr-report-star-btn.active {
    color: #885700; border-color: #d8ab4d; background-color: #fff0bf;
  }
  .adr-report-mark-bar > button.adr-report-star-btn.active:disabled { cursor: default; }
  .adr-report-mark-bar > button.adr-report-star-btn.active svg { fill: #f6c340; }
  :root[data-theme$="dark"] .adr-report-mark-bar > button.adr-report-star-btn.active {
    color: #ffe18a; border-color: #986a25; background-color: #49351a;
  }
`;

function generateReportScriptNonce() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function buildReportPreviewHtml(preparedHtml, controlsToken) {
  const origin = window.location.origin;
  const { theme, glass } = state;
  const scriptNonce = generateReportScriptNonce();
  const policy = `default-src 'none'; script-src 'nonce-${scriptNonce}' ${origin}; style-src 'unsafe-inline' ${origin}; font-src ${origin}; img-src data: https: http:; connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'`;
  const csp = `<meta http-equiv="Content-Security-Policy" content="${escapeAttribute(policy)}">`;
  const links = `<script nonce="${scriptNonce}">(${wireReportArxivLinks.toString()})(${reportArxivUrl.toString()});(${wireReportThemeSync.toString()})(${JSON.stringify(THEME_VALUES)});</script>`;
  let html = appendReportMarkup(preparedHtml, csp + links, "head");
  const v2Header = /<html\b([^>]*\bdata-report-template=["']v2["'][^>]*)>/i;
  const isV2 = v2Header.test(html);
  html = html.replace(/<html\b([^>]*)>/i, (_tag, attrs) => {
    const cleaned = attrs.replace(/\s+data-glass=(?:"[^"]*"|'[^']*')/gi, "");
    const appearance = isV2 ? ` data-theme="${escapeAttribute(theme)}"` : "";
    const attributes = isV2 ? cleaned.replace(/\s+data-theme=(?:"[^"]*"|'[^']*')/gi, "") : cleaned;
    return `<html${attributes}${appearance} data-glass="${glass}">`;
  });
  if (isV2) {
    html = appendReportMarkup(html, `<style>${REPORT_YELLOW_THEME_STYLES}</style>`, "head");
  }
  if (!controlsToken) return html;
  html = appendReportMarkup(html, `<style id="adr-report-mark-style">${REPORT_PAPER_CONTROL_STYLES}</style>`, "head");
  const controls = `<script nonce="${scriptNonce}">(${wireReportPaperControls.toString()})(${JSON.stringify(controlsToken)});</script>`;
  return appendReportMarkup(html, controls, "body");
}
