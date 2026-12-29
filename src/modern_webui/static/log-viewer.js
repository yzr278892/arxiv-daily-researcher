const LOG_HIGHLIGHTS = [
  ["log-timestamp", /\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?)?\b/],
  ["log-level log-level-info", /\bINFO\b/],
  ["log-level log-level-debug", /\b(?:DEBUG|TRACE)\b/],
  ["log-level log-level-warning", /\b(?:WARNING|WARN)\b/],
  ["log-level log-level-error", /\b(?:ERROR|CRITICAL|FATAL|Traceback)\b/],
];
const ROW_STYLES = ["", " is-warn", " is-error"];

function appendLogTokens(container, lineText) {
  // A repeated token family needs only one color marker on the line.
  const tokens = [];
  for (const [className, pattern] of LOG_HIGHLIGHTS) {
    const match = pattern.exec(lineText);
    if (match) tokens.push({ index: match.index, value: match[0], className });
  }
  tokens.sort((a, b) => a.index - b.index);
  let offset = 0;
  for (const { index, value, className } of tokens) {
    if (index > offset) container.appendChild(document.createTextNode(lineText.slice(offset, index)));
    const token = document.createElement("span");
    token.className = className;
    token.textContent = value;
    container.appendChild(token);
    offset = index + value.length;
  }
  if (offset < lineText.length) container.appendChild(document.createTextNode(lineText.slice(offset)));
}

function createLogViewport(viewer, total, { renderRows, signal }) {
  const windowRows = document.createElement("span");
  windowRows.className = "log-rows";
  viewer.append(windowRows);

  // Chromium caps individual element heights. Keep the rendered rows at
  // their native heights and scale only the space for rows outside the window.
  const maxContentHeight = 8_000_000;
  let count = 0;
  let rowHeight = 0;
  let paddingTop = 0;
  let paddingBottom = 0;
  let width = 0;
  let height = 0;
  let firstRendered = -1;
  let endRendered = -1;
  let pinnedToBottom = false;
  let windowStart = 0;
  let windowEnd = 0;
  let scale = 1;
  const measurements = new Map();
  const heightDeltas = new Map();

  function resetMeasurements() {
    measurements.clear();
    heightDeltas.clear();
    firstRendered = -1;
  }

  function leastBit(index) {
    const low = index >>> 0;
    return low ? (low & -low) >>> 0 : leastBit(index / 0x100000000) * 0x100000000;
  }

  // Each unseen row starts at one line. A sparse Fenwick tree records the
  // differences for wrapped rows that the browser has measured.
  function offsetOf(index) {
    let offset = index * rowHeight;
    for (let node = index; node > 0; node -= leastBit(node)) {
      offset += heightDeltas.get(node) || 0;
    }
    return offset;
  }

  function rowAt(offset) {
    let first = 0;
    let end = count - 1;
    while (first < end) {
      const middle = Math.floor((first + end) / 2);
      if (offsetOf(middle + 1) > offset) end = middle;
      else first = middle + 1;
    }
    return first;
  }

  function measureRow(index, actualHeight) {
    const delta = actualHeight - (measurements.get(index) || rowHeight);
    if (!delta) return;
    measurements.set(index, actualHeight);
    for (let node = index + 1; node <= count; node += leastBit(node)) {
      heightDeltas.set(node, (heightDeltas.get(node) || 0) + delta);
    }
  }

  function measureLayout() {
    width = viewer.clientWidth;
    height = viewer.clientHeight;
    const computed = getComputedStyle(viewer);
    paddingTop = Number.parseFloat(computed.paddingTop);
    paddingBottom = Number.parseFloat(computed.paddingBottom);
    const sample = document.createElement("span");
    sample.className = "log-line";
    sample.textContent = "M";
    windowRows.append(sample);
    rowHeight = sample.getBoundingClientRect().height;
    sample.remove();
  }

  function physicalOffset(logical) {
    return logical < windowStart
      ? logical * scale
      : windowStart * scale + Math.min(logical, windowEnd) - windowStart + Math.max(0, logical - windowEnd) * scale;
  }

  function logicalOffset(physical) {
    const start = windowStart * scale;
    const end = start + windowEnd - windowStart;
    if (physical < start) return physical / scale;
    return windowStart + Math.min(physical, end) - start + Math.max(0, physical - end) / scale;
  }

  function scrollPosition() {
    return Math.max(0, paddingTop + logicalOffset(viewer.scrollTop - paddingTop));
  }

  function visibleAnchor(position) {
    const top = position - paddingTop;
    const index = rowAt(top);
    return { index, offset: top - offsetOf(index) };
  }

  function renderWindow(position, bottom, anchor = null) {
    if (!count || !height) {
      windowRows.replaceChildren();
      windowRows.style.removeProperty("padding-block");
      return;
    }
    const maxScroll = Math.max(0, offsetOf(count) + paddingTop + paddingBottom - height);
    const top = (bottom ? maxScroll : Math.min(position, maxScroll)) - paddingTop;
    const overscan = height;
    const hasWindow = firstRendered !== -1
      && (firstRendered === 0 || offsetOf(firstRendered) <= top - overscan / 2)
      && (endRendered === count || offsetOf(endRendered) >= top + height + overscan / 2);
    if (!hasWindow) {
      const start = rowAt(top - overscan);
      const end = rowAt(top + height + overscan) + 1;
      const { fragment, rows } = renderRows(start, end);
      anchor ||= visibleAnchor(top + paddingTop);
      rows.forEach((row, index) => {
        if (!row.dataset.line && measurements.has(start + index)) row.style.minHeight = `${measurements.get(start + index)}px`;
      });
      windowRows.replaceChildren(fragment);
      rows.forEach((row, index) => {
        if (row.dataset.line) measureRow(start + index, row.getBoundingClientRect().height);
      });
      windowStart = offsetOf(start);
      windowEnd = offsetOf(end);
      const outside = windowStart + offsetOf(count) - windowEnd;
      scale = outside > 0 ? Math.min(1, Math.max(1, maxContentHeight - (windowEnd - windowStart)) / outside) : 1;
      windowRows.style.paddingBlock = `${windowStart * scale}px ${(offsetOf(count) - windowEnd) * scale}px`;
      firstRendered = start;
      endRendered = end;
      const limit = offsetOf(anchor.index + 1) - offsetOf(anchor.index) - 1;
      position = paddingTop + offsetOf(anchor.index) + Math.min(anchor.offset, limit);
    }

    const scrollTop = position > 0 ? paddingTop + physicalOffset(position - paddingTop) : 0;
    viewer.scrollTop = bottom ? viewer.scrollHeight : scrollTop;
    pinnedToBottom = viewer.scrollHeight - viewer.clientHeight - viewer.scrollTop <= 2;
  }

  let frame = 0;
  viewer.addEventListener("scroll", () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      const bottom = viewer.scrollHeight - viewer.clientHeight - viewer.scrollTop <= 2;
      renderWindow(scrollPosition(), bottom);
    });
  }, { signal, passive: true });
  viewer.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || event.altKey || event.metaKey || event.shiftKey) return;
    switch (event.key) {
      case "Home":
        renderWindow(0, false);
        break;
      case "End":
        renderWindow(scrollPosition(), true);
        break;
      case "PageUp":
        renderWindow(Math.max(0, scrollPosition() - height), false);
        break;
      case "PageDown":
        renderWindow(scrollPosition() + height, false);
        break;
      default:
        return;
    }
    event.preventDefault();
  }, { signal });
  const observer = new ResizeObserver(() => {
    if (!count || viewer.hidden || (width === viewer.clientWidth && height === viewer.clientHeight)) return;
    const anchor = visibleAnchor(scrollPosition());
    measureLayout();
    resetMeasurements();
    const position = paddingTop + offsetOf(anchor.index) + Math.min(anchor.offset, rowHeight - 1);
    renderWindow(position, pinnedToBottom, anchor);
  });
  observer.observe(viewer);
  signal.addEventListener("abort", () => {
    observer.disconnect();
    cancelAnimationFrame(frame);
  }, { once: true });

  return {
    setMatches(matches, bottom) {
      const position = scrollPosition();
      count = matches ? matches.length : total;
      if (!viewer.hidden && (width !== viewer.clientWidth || height !== viewer.clientHeight)) measureLayout();
      resetMeasurements();
      renderWindow(position, bottom);
    },
    refresh() {
      const position = scrollPosition();
      firstRendered = -1;
      renderWindow(position, pinnedToBottom);
    },
    scrollToBottom() { renderWindow(scrollPosition(), true); },
  };
}

const workerUrl = new URL("./log-worker.js", import.meta.url);
workerUrl.search = new URL(import.meta.url).search;
const { describeLogLine, logLevel, logLine, logStyle, readLogBlock } = await import(workerUrl);

export function mountLogViewer(host, file, { url, signal, readChunk, onCopy, onError }) {
  const viewer = host.querySelector(".log-viewer");
  const emptyHint = host.querySelector(".log-filter-empty");
  const copy = host.querySelector("#log-copy");
  const copyFallback = host.querySelector(".log-copy-fallback");
  const bottom = host.querySelector("#log-scroll-bottom");
  const query = host.querySelector("#log-filter-query");
  const levels = host.querySelectorAll("[data-log-level]");
  viewer.style.setProperty("--log-line-gutter", `${Math.max(6, String(file.total).length)}ch`);
  const worker = new Worker(workerUrl, { type: "module" });
  const records = new Map();
  const { rows: initialRows, ...metadata } = file;
  const smallLog = initialRows.length === file.total && initialRows.every(([, raw]) => typeof raw === "string")
    ? initialRows.map(([, raw]) => raw).join("") : undefined;
  let matches;
  let styles;
  let readRequest;
  let activeLevel = "ALL";
  let request = 0;
  let filterTimer = 0;
  let activeCopy;
  let copiedText;
  let scanning = false;

  function storeRecord(index, raw) {
    const text = logLine(raw);
    records.set(index, { text, separator: raw.slice(text.length), description: describeLogLine(text) });
  }

  for (const [index, raw] of initialRows) {
    if (typeof raw === "string") storeRecord(index, raw);
  }

  async function readLongRow(start, end, signal) {
    const decoder = new TextDecoder("utf-8", { ignoreBOM: start > 0 });
    const parts = [];
    const size = file.block_size;
    while (start < end) {
      const data = await readLogBlock(url, file.version, Math.floor(start / size), signal);
      const begin = start % size;
      const length = Math.min(end - start, data.length - begin);
      if (length <= 0) throw new Error();
      start += length;
      parts.push(decoder.decode(data.subarray(begin, begin + length), { stream: start < end }));
    }
    return parts.join("");
  }

  async function readRecords(indexes, signal) {
    const results = [];
    while (results.length < indexes.length) {
      const { rows } = await readChunk({ lines: indexes.slice(results.length, results.length + file.row_limit) }, signal);
      if (!rows.length) throw new Error();
      for (const [index, raw, start, end] of rows) {
        results.push([index, raw ?? await readLongRow(start, end, signal)]);
      }
    }
    return results;
  }

  function tracebackBefore(index) {
    const first = records.get(index);
    if (first?.before !== undefined) return first.before;
    while (index > 0) {
      const prior = records.get(--index);
      if (!prior) return undefined;
      if (prior.after !== undefined) return prior.after;
      if (prior.description.traceback !== null) return prior.description.traceback;
    }
    return false;
  }

  async function loadWindow(indexes, contextIndex) {
    const key = `${indexes.join(",")}:${contextIndex}`;
    if (readRequest?.key === key) return;
    readRequest?.controller.abort();
    readRequest = null;
    if (!indexes.length && contextIndex === null) {
      updateViewerBusy();
      return;
    }

    const controller = new AbortController();
    readRequest = { key, controller };
    updateViewerBusy();
    try {
      const rows = await readRecords(indexes, controller.signal);
      if (controller.signal.aborted) return;
      for (const [index, raw] of rows) storeRecord(index, raw);
      if (contextIndex !== null) {
        const { traceback } = await readChunk({ before: contextIndex }, controller.signal);
        if (controller.signal.aborted) return;
        records.get(contextIndex).before = traceback;
      }
      readRequest = null;
      while (records.size > 640) records.delete(records.keys().next().value);
      viewport.refresh();
      updateViewerBusy();
    } catch (error) {
      if (!controller.signal.aborted) onError(error);
    }
  }

  function renderRows(start, end) {
    const fragment = document.createDocumentFragment();
    const rows = [];
    const missing = [];
    let traceback = matches ? false : tracebackBefore(start);
    let needsContext = false;
    for (let index = start; index < end; index += 1) {
      const sourceIndex = matches ? matches[index] : index;
      const record = records.get(sourceIndex);
      const row = document.createElement("span");
      row.className = "log-line";
      rows.push(row);
      fragment.append(row);
      if (!record) {
        missing.push(sourceIndex);
        traceback = undefined;
        row.setAttribute("aria-hidden", "true");
        continue;
      }

      // Refresh the recency of rows in the current virtual window.
      records.delete(sourceIndex);
      records.set(sourceIndex, record);
      if (!matches && traceback === undefined && record.description.continuation) needsContext = true;
      const style = matches ? styles[index] : logStyle(logLevel(record.description, traceback));
      traceback = record.description.traceback ?? traceback;
      if (!matches) record.after = traceback;
      row.className += ROW_STYLES[style];
      row.dataset.line = String(sourceIndex + 1);
      appendLogTokens(row, record.text);
      const separator = matches ? (index < matches.length - 1 ? "\n" : "") : record.separator;
      if (separator) fragment.append(document.createTextNode(separator));
    }
    void loadWindow(missing, !missing.length && needsContext ? start : null);
    return { fragment, rows };
  }

  const viewport = createLogViewport(viewer, file.total, { renderRows, signal });

  function updateViewerBusy() {
    viewer.setAttribute("aria-busy", String(scanning || Boolean(readRequest)));
  }

  function setBusy(busy) {
    scanning = busy;
    updateViewerBusy();
    copy.disabled = busy;
    bottom.disabled = busy;
  }

  function showResult(nextMatches, nextStyles) {
    const first = matches === undefined;
    const empty = Boolean(nextMatches && !nextMatches.length);
    const sameMatches = matches === nextMatches || (
      matches && nextMatches && matches.length === nextMatches.length
      && nextMatches.every((line, index) => line === matches[index])
    );
    emptyHint.hidden = !empty;
    viewer.hidden = empty;
    matches = nextMatches;
    styles = nextStyles;
    if (!sameMatches) viewport.setMatches(matches, first);
    setBusy(false);
  }

  function startScan(copy) {
    worker.postMessage({ request, copy, url, file: metadata, source: smallLog, level: activeLevel, query: query.value });
  }

  function filter() {
    request += 1;
    copiedText = undefined;
    activeCopy = null;
    clearTimeout(filterTimer);
    worker.postMessage({ cancel: true });
    copyFallback.hidden = true;
    copyFallback.value = "";
    if (activeLevel === "ALL" && !query.value.trim()) {
      showResult(null);
      return;
    }
    setBusy(true);
    filterTimer = setTimeout(() => startScan(false), 100);
  }

  worker.addEventListener("message", ({ data }) => {
    if (data.request !== request) return;
    if (data.error) {
      onError(data.error);
    } else if (data.text !== undefined) {
      copiedText = data.text;
      const current = activeCopy;
      activeCopy = null;
      setBusy(false);
      onCopy(copiedText, () => current === request);
    } else {
      showResult(data.matches, data.styles);
    }
  }, { signal });
  worker.addEventListener("error", (event) => {
    event.preventDefault();
    onError();
  }, { signal });
  signal.addEventListener("abort", () => {
    clearTimeout(filterTimer);
    readRequest?.controller.abort();
    worker.terminate();
  }, { once: true });

  for (const button of levels) {
    button.addEventListener("click", () => {
      activeLevel = button.dataset.logLevel;
      for (const item of levels) {
        const on = item === button;
        item.classList.toggle("is-active", on);
        item.setAttribute("aria-pressed", String(on));
      }
      filter();
    }, { signal });
  }
  query.addEventListener("input", filter, { signal });
  copy.addEventListener("click", () => {
    const current = request;
    if (copiedText !== undefined || (matches === null && smallLog !== undefined)) {
      onCopy(copiedText ?? smallLog, () => current === request);
    } else {
      activeCopy = current;
      setBusy(true);
      startScan(true);
    }
  }, { signal });
  bottom.addEventListener("click", () => viewport.scrollToBottom(), { signal });
  showResult(null);
}
