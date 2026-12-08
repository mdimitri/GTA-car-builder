// The status bar at the bottom: the model worker, a progress bar per running task and the newest log lines.
import { h, report } from './util.js';

const bar = document.getElementById('statusbar');
const model = h('span', { class: 'status-model' }, 'Connecting…');
const tasks = h('div', { class: 'status-tasks' });
const lines = h('pre', { class: 'status-log' });
const toggle = h('button', { class: 'status-toggle', 'aria-expanded': 'false' }, '▲ log');
const head = h('div', { class: 'status-head', title: 'Click to show or hide the latest log lines' }, model, toggle);
lines.hidden = true;
bar.replaceChildren(lines, tasks, head);

const rows = new Map();
const kept = [];

function open(show) {
  lines.hidden = !show;
  toggle.textContent = show ? '▼ log' : '▲ log';
  toggle.setAttribute('aria-expanded', String(show));
  if (show) lines.scrollTop = lines.scrollHeight;
}
for (const part of [head, tasks]) part.addEventListener('click', () => open(lines.hidden));

function row(key) {
  if (!rows.has(key)) {
    const title = h('b', {});
    const progress = h('progress', { max: 1 });
    const text = h('span', { class: 'status-text' });
    const time = h('span', { class: 'muted status-time' });
    const root = h('div', { class: 'status-task' }, title, progress, text, time);
    rows.set(key, { root, title, progress, text, time });
    tasks.append(root);
  }
  return rows.get(key);
}

function show(state) {
  model.textContent = state.model.text;
  model.className = `status-model status-${state.model.state}`;
  const seen = new Set();
  for (const task of state.tasks) {
    seen.add(task.key);
    const item = row(task.key);
    item.title.textContent = task.title;
    item.text.textContent = task.text;
    item.root.title = task.text;
    // a progress element without a value is the moving "working" bar
    if (task.fraction === null) item.progress.removeAttribute('value');
    else item.progress.value = task.fraction;
    item.root.className = `status-task status-${task.state}`;
    const seconds = (task.state === 'running' ? state.now : task.updated) - task.started;
    const percent = task.fraction === null ? '' : `${Math.round(task.fraction * 100)} % · `;
    item.time.textContent = `${percent}${Math.max(0, Math.round(seconds))} s`;
  }
  for (const [key, item] of rows) {
    if (!seen.has(key)) {
      item.root.remove();
      rows.delete(key);
    }
  }
  if (state.lines.length) {
    const atEnd = lines.scrollHeight - lines.scrollTop - lines.clientHeight < 30;
    kept.push(...state.lines);
    kept.splice(0, Math.max(0, kept.length - 50));
    lines.textContent = kept.join('\n');
    if (atEnd) lines.scrollTop = lines.scrollHeight;
  }
}

// the page must never end underneath the bar
new ResizeObserver(() => document.body.style.setProperty('--status-height', `${bar.offsetHeight}px`)).observe(bar);

export function startStatus() {
  const source = new EventSource('/api/events');
  source.onmessage = (event) => {
    try {
      show(JSON.parse(event.data));
    } catch (error) {
      report(`status bar: ${error.message}`, { stack: error.stack });
    }
  };
  source.onopen = () => { kept.length = 0; };
  source.onerror = () => {
    model.textContent = 'The app is not answering. Is the run.bat window still open?';
    model.className = 'status-model status-failed';
  };
  // the elapsed times keep counting between events
  setInterval(async () => {
    if (!rows.size) return;
    try {
      const state = await (await fetch('/api/events?once=true')).json();
      show({ ...state, lines: [] });
    } catch { /* the stream reports a lost app */ }
  }, 1000);
}
