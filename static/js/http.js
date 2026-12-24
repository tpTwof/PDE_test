/* ==========================================================================
   HTTP 与 SSE 通信层
   ========================================================================== */

import { API_BASE, formatErrorText } from './shared.js';

let unauthorizedHandler = null;

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = typeof handler === 'function' ? handler : null;
}

function handleUnauthorized(notice) {
  if (unauthorizedHandler) {
    unauthorizedHandler(notice);
  }
}

export async function parseJsonSafe(res) {
  const text = await res.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

export async function apiFetch(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: 'same-origin',
    ...options,
  });

  if (res.status === 401) {
    if (!options.skipAuthRedirect) {
      handleUnauthorized('登录已失效，请重新登录');
    }
    const errBody = await parseJsonSafe(res);
    const err = new Error(formatErrorText(errBody, '未登录或会话过期'));
    err.status = 401;
    err.body = errBody;
    throw err;
  }

  if (res.status === 204) {
    return { status: 204, data: null };
  }

  const data = await parseJsonSafe(res);
  if (!res.ok) {
    const err = new Error(formatErrorText(data, `请求失败（HTTP ${res.status}）`));
    err.status = res.status;
    err.body = data;
    throw err;
  }

  return { status: res.status, data };
}

export function parseSseEventBlock(rawBlock) {
  const lines = rawBlock.split(/\r?\n/);
  let eventName = 'message';
  const dataLines = [];

  for (const line of lines) {
    if (!line || line.startsWith(':')) continue;
    const colonIdx = line.indexOf(':');
    let field = line;
    let value = '';
    if (colonIdx !== -1) {
      field = line.slice(0, colonIdx);
      value = line.slice(colonIdx + 1);
      if (value.startsWith(' ')) value = value.slice(1);
    }
    if (field === 'event') {
      eventName = value.trim();
    } else if (field === 'data') {
      dataLines.push(value);
    }
  }

  if (dataLines.length === 0) return null;
  return { event: eventName, data: dataLines.join('\n') };
}

export async function streamChatRequest(payload, { signal, onEvent } = {}) {
  const res = await fetch(`${API_BASE}/chat/stream`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(payload),
    signal,
  });

  if (res.status === 401) {
    handleUnauthorized('登录已失效，请重新登录');
    return { ok: false, status: 401, unauthorized: true };
  }

  if (!res.ok) {
    const errBody = await parseJsonSafe(res);
    return { ok: false, status: res.status, errBody };
  }

  if (!res.body) {
    return { ok: false, status: res.status, unsupportedStream: true };
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      buffer += decoder.decode();
      break;
    }
    buffer += decoder.decode(value, { stream: true });

    let match;
    const sepRegex = /\r?\n\r?\n/;
    while ((match = sepRegex.exec(buffer)) !== null) {
      const rawEvent = buffer.slice(0, match.index);
      buffer = buffer.slice(match.index + match[0].length);
      const parsedEvt = parseSseEventBlock(rawEvent);
      if (onEvent) onEvent(parsedEvt);
    }
  }

  if (buffer.trim() && onEvent) {
    onEvent(parseSseEventBlock(buffer));
  }

  return { ok: true, status: res.status };
}
