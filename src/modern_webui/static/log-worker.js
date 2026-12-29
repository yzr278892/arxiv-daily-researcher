const LEVELS = { INFO: 1, WARN: 2, WARNING: 2, ERROR: 4, CRITICAL: 4, FATAL: 4 };
const RECORD_HEADER = /^(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s+)?(?:\|\s*([A-Z]+)\s*\||\[([A-Z]+)\](?:\s|$)|(?:\[[^\]]+\]\s+)?([A-Z]+)(?:[\s:]|$))/;
const TRACEBACK_HEADER = /^\s*(?:\+\s+Exception Group )?Traceback \(most recent call last\):\s*$/;
const TRACEBACK_CONTINUATION = /^(?:\s+\S|[\w.]+(?::|$)|During handling of the above exception,|The above exception was the direct cause)/;

export function logLine(raw) {
  let end = raw.length;
  if (raw[end - 1] === "\n") end -= 1;
  if (raw[end - 1] === "\r") end -= 1;
  return raw.slice(0, end);
}

export function describeLogLine(line) {
  const header = RECORD_HEADER.exec(line);
  if (header) return { level: LEVELS[header[1] || header[2] || header[3]] || 0, traceback: false };
  if (TRACEBACK_HEADER.test(line)) return { level: LEVELS.ERROR, traceback: true };
  const continuation = TRACEBACK_CONTINUATION.test(line);
  return { level: 0, continuation, traceback: continuation || !line.trim() ? null : false };
}

export function logLevel(record, inTraceback) {
  return record.continuation && inTraceback ? LEVELS.ERROR : record.level;
}

export function logStyle(level) {
  return level === LEVELS.ERROR ? 2 : level === LEVELS.WARN ? 1 : 0;
}

export async function readLogBlock(url, version, block, signal) {
  const params = new URLSearchParams({ view: "chunk", version, block });
  const response = await fetch(`${url}?${params}`, { signal });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return new Uint8Array(await response.arrayBuffer());
}

async function* logTextBlocks(url, { version, size, block_size: blockSize }, signal) {
  const decoder = new TextDecoder();
  for (let offset = 0; offset < size; offset += blockSize) {
    const last = offset + blockSize >= size;
    const bytes = await readLogBlock(url, version, offset / blockSize, signal);
    if (bytes.length !== Math.min(blockSize, size - offset)) throw new Error();
    yield { text: decoder.decode(bytes, { stream: !last }), last };
  }
}

async function scanLog({ url, file, source, copy, level, query }, signal) {
  const needle = query.trim().toLowerCase();
  const mask = LEVELS[level] || 0;
  if (copy && !mask && !needle) {
    if (source !== undefined) return { text: source };
    const parts = [];
    for await (const { text } of logTextBlocks(url, file, signal)) parts.push(text);
    return { text: parts.join("") };
  }

  const Indexes = file.total > 0xFFFFFFFF ? Float64Array : Uint32Array;
  let matches = copy ? null : new Indexes(Math.min(1024, file.total));
  let styles = copy ? null : new Uint8Array(matches.length);
  const copied = copy ? [] : null;
  const breaks = /\r\n|[\r\n]/g;
  const lineParts = [];
  let count = 0;
  let index = 0;
  let inTraceback = false;
  let skipLF = false;

  function scanLine(line) {
    if (index >= file.total) throw new Error();
    const record = describeLogLine(line);
    const actual = logLevel(record, inTraceback);
    inTraceback = record.traceback ?? inTraceback;
    if ((!mask || actual === mask) && (!needle || line.toLowerCase().includes(needle))) {
      if (copy) copied.push(line);
      else {
        if (count === matches.length) {
          const length = Math.min(file.total, Math.max(1024, count * 2));
          const nextMatches = new Indexes(length);
          const nextStyles = new Uint8Array(length);
          nextMatches.set(matches);
          nextStyles.set(styles);
          matches = nextMatches;
          styles = nextStyles;
        }
        matches[count] = index;
        styles[count++] = logStyle(actual);
      }
    }
    index += 1;
  }

  function scanBlock({ text, last }) {
    if (text.length) {
      let start = skipLF && text.startsWith("\n") ? 1 : 0;
      skipLF = false;
      breaks.lastIndex = start;
      for (let ending; (ending = breaks.exec(text));) {
        const part = text.slice(start, ending.index);
        if (lineParts.length) {
          lineParts.push(part);
          scanLine(lineParts.join(""));
          lineParts.length = 0;
        } else {
          scanLine(part);
        }
        start = breaks.lastIndex;
        skipLF = start === text.length && ending[0] === "\r";
      }
      if (start < text.length) lineParts.push(text.slice(start));
    }
    if (last && lineParts.length) scanLine(lineParts.join(""));
  }

  if (source !== undefined) scanBlock({ text: source, last: true });
  else {
    for await (const block of logTextBlocks(url, file, signal)) scanBlock(block);
  }
  if (index !== file.total) throw new Error();
  if (copy) return { text: copied.join("\n") };
  return count === matches.length ? { matches, styles } : { matches: matches.slice(0, count), styles: styles.slice(0, count) };
}

if (typeof WorkerGlobalScope !== "undefined" && self instanceof WorkerGlobalScope) {
  let active;
  self.addEventListener("message", async ({ data }) => {
    active?.abort();
    if (data.cancel) return;
    const controller = active = new AbortController();
    try {
      const result = await scanLog(data, controller.signal);
      if (!controller.signal.aborted) {
        const transfer = result.matches ? [result.matches.buffer, result.styles.buffer] : [];
        self.postMessage({ request: data.request, ...result }, transfer);
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        self.postMessage({ request: data.request, error: { message: error.message, status: error.status } });
      }
    }
  });
}
