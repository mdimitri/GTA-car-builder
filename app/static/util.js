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

// ---------------------------------------------------------------- tooltips and form pieces

// Any element with data-tip shows that text on hover or keyboard focus, always inside the window.
const bubble = h('div', { id: 'tooltip', role: 'tooltip' });
bubble.hidden = true;
document.body.append(bubble);
function showTip(event) {
  const target = event.target.closest && event.target.closest('[data-tip]');
  if (!target || !target.getAttribute('data-tip')) { bubble.hidden = true; return; }
  bubble.textContent = target.getAttribute('data-tip');
  bubble.hidden = false;
  const at = target.getBoundingClientRect();
  const left = Math.max(8, Math.min(at.left + at.width / 2 - bubble.offsetWidth / 2, window.innerWidth - bubble.offsetWidth - 8));
  const above = at.top - bubble.offsetHeight - 8;
  bubble.style.left = `${left}px`;
  bubble.style.top = `${above > 8 ? above : at.bottom + 8}px`;
}
const hideTip = () => { bubble.hidden = true; };
document.addEventListener('pointerover', showTip);
document.addEventListener('focusin', showTip);
for (const type of ['focusout', 'pointerdown', 'keydown']) document.addEventListener(type, hideTip);
window.addEventListener('scroll', hideTip, true);
window.addEventListener('hashchange', hideTip);

// A small "?" that explains the thing next to it.
export const help = (text) => (text ? h('span', { class: 'help', tabindex: 0, 'data-tip': text, 'aria-label': text }, '?') : null);

// A labelled control with its explanation.
export const field = (label, control, tipText) => h('div', { class: 'field' },
  h('div', { class: 'field-label' }, h('span', {}, label), help(tipText)), control);

// The numbered steps of a page. items: { key, label, note, done, disabled }.
export const stepsNav = (items, current, pick) => h('nav', { class: 'steps', 'aria-label': 'Steps' }, items.map((item, i) => h('button', {
  class: `step${item.key === current ? ' current' : ''}${item.done ? ' done' : ''}`,
  disabled: item.disabled,
  'aria-current': item.key === current ? 'step' : null,
  onclick: () => pick(item.key),
}, h('span', { class: 'step-number' }, item.done ? '✓' : String(i + 1)),
h('span', {}, h('b', {}, item.label), item.note ? h('small', {}, item.note) : null))));

// View buttons and the choice of shading, edges or wireframe for a 3D viewer. ahead: the axis the car's nose points along.
export function viewerTools(viewer, ahead) {
  const show = h('select', {}, [['shaded', 'shaded'], ['edges', 'shaded + edges'], ['wire', 'wireframe']]
    .map(([value, label]) => h('option', { value }, label)));
  show.addEventListener('change', () => viewer() && viewer().display(show.value));
  return h('div', { class: 'row tight viewer-tools' },
    [['iso', '3/4'], ['front', 'Front'], ['side', 'Side'], ['rear', 'Rear'], ['top', 'Top']].map(([key, label]) => h('button', {
      class: 'small', onclick: () => viewer() && viewer().look(key, ahead) }, label)),
    h('label', {}, 'Show', show),
    help('Drag to turn, mouse wheel to zoom, right button to move.'));
}

/** Ask, then DELETE; says how much disk space that freed. False if the answer was no. */
export async function erase(path, question) {
  if (!confirm(`${question}\n\nThis cannot be undone. Exported models stay.`)) return false;
  const done = await api(path, { method: 'DELETE' });
  toast(`Deleted. ${(done.bytes_freed / 1e6).toFixed(1)} MB freed.`);
  return true;
}
