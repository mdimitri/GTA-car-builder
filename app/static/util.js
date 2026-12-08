// Small helpers. All text goes into the page as text nodes, never as HTML.
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else if (key === 'value') el.value = value;
    else if (key === 'checked') el.checked = value;
    else el.setAttribute(key, value === true ? '' : value);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

// Browser-side problems go into the same log as everything else.
export function report(message, { level = 'error', stack = '' } = {}) {
  fetch('/api/clientlog', {
    method: 'POST',
    headers: { 'X-VB': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify({ level, message: String(message), stack: String(stack || ''), page: location.hash }),
  }).catch(() => {}); // the app is gone: nothing left to write to
}
window.addEventListener('error', (e) => report(`${e.message} at ${e.filename}:${e.lineno}:${e.colno}`, { stack: e.error && e.error.stack }));
window.addEventListener('unhandledrejection', (e) => report(`unhandled rejection: ${e.reason}`, { stack: e.reason && e.reason.stack }));

export function toast(message, error = false) {
  if (error) report(`shown to the user: ${message}`);
  const box = h('div', { class: error ? 'error' : '' }, message);
  document.getElementById('toast').append(box);
  setTimeout(() => box.remove(), error ? 9000 : 4000);
}

export async function api(path, { method = 'GET', json, form } = {}) {
  const headers = { 'X-VB': '1' };
  let body = form;
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(json);
  }
  let response;
  try {
    response = await fetch('/api/' + path, { method, headers, body });
  } catch (error) {
    report(`${method} /api/${path} got no answer: ${error.message}`);
    throw new Error('The app is not answering. Is the run.bat window still open?');
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && typeof data.detail === 'string' ? data.detail : `request failed (${response.status})`;
    report(`${method} /api/${path} -> ${response.status}: ${detail}`);
    throw new Error(detail);
  }
  return data;
}

// Run an action from a button, showing errors instead of losing them.
export function action(fn) {
  return async (event) => {
    const button = event && event.currentTarget instanceof HTMLButtonElement ? event.currentTarget : null;
    if (button) button.disabled = true;
    try {
      await fn(event);
    } catch (error) {
      toast(error.message, true);
    } finally {
      if (button) button.disabled = false;
    }
  };
}

export const safeLink = (url, text) => (url && /^https?:\/\//i.test(url)
  ? h('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, text) : null);

export const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : '');
