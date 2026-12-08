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

// The one workflow from photo to game model. The first two steps are on the vehicle page, the rest on the game model's.
export const WORKFLOW = [['photos', 'Photo and cutout'], ['shape', 'Shape'], ['size', 'Size and wheels'], ['parts', 'Mark parts'],
  ['build', 'Build and refine'], ['export', 'Colours and export']];
export const workflowNav = (state, current, pick) => stepsNav(
  WORKFLOW.map(([key, label]) => ({ key, label, ...state[key] })), current, pick);

// What the current step is for, what to do next and when it is done.
export function guide(key, { purpose, next, done, optional }) {
  const number = WORKFLOW.findIndex(([name]) => name === key);
  const row = (label, text) => (text ? [h('dt', {}, label), h('dd', {}, text)] : null);
  return h('section', { class: 'guide' },
    h('h2', {}, `Step ${number + 1} of ${WORKFLOW.length}: ${WORKFLOW[number][1]}`,
      optional ? h('span', { class: 'badge' }, 'optional') : null),
    h('dl', {}, row('What for', purpose), row('Do now', next), row('Done when', done)));
}

// How the 3D views draw; kept while the app is open, so every page shows meshes the same way.
const drawing = { show: 'shaded', look: 'original', facets: false, light: { on: false, direction: 45, height: 35, power: 1, spin: false },
  game: { hour: 13, colour: '', blink: 'off', plates: true } };
const LOOK_NAMES = [['original', 'as it is'], ['clay', 'clay'], ['gloss', 'glossy paint'], ['zebra', 'zebra stripes'],
  ['checker', 'checker'], ['normals', 'direction colours'], ['faces', 'inside-out check'], ['parts', 'part colours (builds)']];

// the part tags of a build (game.PARTS), each in a colour of its own
export const PART_COLOURS = {
  body: '#b8bec8', roof: '#d9dde3', door_line: '#7f1d1d', handle: '#0e7490', mirror: '#c026d3', mirror_glass: '#f0abfc',
  windscreen: '#1d4ed8', rear_window: '#60a5fa', side_window: '#38bdf8', bumper: '#1f2937', skirt: '#854d0e', arch_trim: '#4d7c0f', window_trim: '#0f766e',
  plate: '#facc15', grille: '#475569', trim: '#7c3aed', underside: '#111111', wiper: '#dc2626', exhaust: '#a8a29e',
  headlight: '#fde68a', taillight: '#ef4444', indicator: '#f97316', side_indicator: '#fb923c', tyre: '#27272a', rim: '#10b981',
};

// the game's CAR_COLORS
const CAR_COLOURS = ['be2828', '2850aa', 'e6e6e8', '1e1e22', '96989e', 'd7be28', '287846', 'c86e28', '6e2882',
  '5a96aa', '8c6446', 'aaaa78', 'de6c1c', '7a1426', '167e80', '68a6dc', '96c030', '6c308c', 'ccb892', '68482e', '162050',
  '92ccb2', 'e86c62', '6e763a', 'be9c4c', '444852', 'da80aa', 'e8debe', 'f0be14', '145a36', '708eb0', '4c6e5c', '682a36',
  '826c52', 'e2d4b2', '364456', '9eb1ae', '507088', '985234', '56623a'].map((hex) => `#${hex}`);

// Controls of the game preview: time of day, car colour, blinkers and plates.
function gameTools(changed) {
  const clock = (hour) => `${String(Math.floor(hour)).padStart(2, '0')}:${String(Math.round((hour % 1) * 60)).padStart(2, '0')}`;
  const time = h('input', { type: 'range', min: 0, max: 23.75, step: 0.25, value: drawing.game.hour });
  const shown = h('span', { class: 'muted' }, clock(drawing.game.hour));
  time.addEventListener('input', () => {
    drawing.game.hour = Number(time.value);
    shown.textContent = clock(drawing.game.hour);
    changed();
  });
  const blink = h('select', {}, [['off', 'off'], ['left', 'left'], ['right', 'right'], ['both', 'both']].map(
    ([key, label]) => h('option', { value: key }, label)));
  blink.value = drawing.game.blink;
  blink.addEventListener('change', () => { drawing.game.blink = blink.value; changed(); });
  const plates = h('input', { type: 'checkbox', checked: drawing.game.plates });
  plates.addEventListener('change', () => { drawing.game.plates = plates.checked; changed(); });
  const swatches = h('div', { class: 'swatches' });
  const pick = (colour) => {
    drawing.game.colour = colour;
    [...swatches.children].forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.colour === colour)));
    changed();
  };
  for (const colour of ['', ...CAR_COLOURS]) {
    swatches.append(h('button', { 'data-colour': colour, style: colour ? `background:${colour}` : '', 'aria-label': colour || 'own paint',
      'aria-pressed': String(drawing.game.colour === colour), onclick: () => pick(colour) }, colour ? '' : 'own'));
  }
  return h('div', { class: 'game-tools' },
    h('div', { class: 'row tight' }, h('strong', {}, 'As in the game'),
      help("The game's car shading, sun and night by the hour, its number plates, lamp glows at night and blinkers. "
        + 'Not shown: its optional surface textures, wear, dents and service liveries. Light moves the sun. '
        + 'Surface "as it is" must be chosen.'),
      h('label', {}, 'Time', time, shown), h('label', {}, 'Blinkers', blink), h('label', {}, plates, 'plates')),
    h('div', { class: 'row tight' }, h('span', { class: 'muted' }, 'Car colour (the game picks one of these)')), swatches);
}

// View buttons, drawing style, surface and light of a 3D viewer. ahead: the axis the car's nose points along.
// The returned element has apply(viewer), to be called on a newly made viewer.
export function viewerTools(viewer, ahead, { onSurface } = {}) {
  const select = (options, value) => {
    const el = h('select', {}, options.map(([key, label]) => h('option', { value: key }, label)));
    el.value = value;
    return el;
  };
  const show = select([['shaded', 'shaded'], ['edges', 'shaded + edges'], ['wire', 'wireframe']], drawing.show);
  // the error heat map only where the page can show one
  const look = select(onSurface ? [...LOOK_NAMES, ['error', 'error heat map']] : LOOK_NAMES, drawing.look);
  if (!look.value) look.value = 'original';
  const facets = h('input', { type: 'checkbox', checked: drawing.facets });
  const light = h('button', { class: `small${drawing.light.on ? ' on' : ''}`, 'aria-pressed': String(drawing.light.on),
    'data-tip': 'A lamp that stays put while you turn the car; move it to run highlights over the surface' }, 'Light');
  const slider = (key, min, max, step = 1) => {
    const el = h('input', { type: 'range', min, max, step, value: drawing.light[key] });
    el.addEventListener('input', () => { drawing.light[key] = Number(el.value); apply(viewer()); });
    return el;
  };
  const spin = h('input', { type: 'checkbox', checked: drawing.light.spin });
  const lampRow = h('div', { class: 'row tight light-tools' },
    h('label', {}, 'Around', slider('direction', 0, 360)), h('label', {}, 'Height', slider('height', -20, 90)),
    h('label', {}, 'Strength', slider('power', 0.2, 2, 0.1)), h('label', {}, spin, 'circle the car'));
  lampRow.hidden = !drawing.light.on;

  const gameRow = gameTools(() => apply(viewer()));
  gameRow.hidden = true;
  const legend = h('div', { class: 'row tight part-legend' }, Object.entries(PART_COLOURS).map(([name, colour]) => h('span', {},
    h('span', { class: 'dot', style: `background:${colour}` }), name.replaceAll('_', ' '))));

  function apply(target) {
    legend.hidden = drawing.look !== 'parts';
    if (!target) return;
    target.display(drawing.show);
    target.surface(drawing.look, drawing.facets);
    target.light(drawing.light);
    target.game(drawing.game, (shown) => { gameRow.hidden = !shown; });
  }
  show.addEventListener('change', () => { drawing.show = show.value; apply(viewer()); });
  const chooseSurface = (value) => { drawing.look = value; look.value = value; apply(viewer()); };
  look.addEventListener('change', () => { chooseSurface(look.value); if (onSurface) onSurface(); });
  facets.addEventListener('change', () => { drawing.facets = facets.checked; apply(viewer()); });
  spin.addEventListener('change', () => { drawing.light.spin = spin.checked; apply(viewer()); });
  light.addEventListener('click', () => {
    drawing.light.on = !drawing.light.on;
    light.classList.toggle('on', drawing.light.on);
    light.setAttribute('aria-pressed', String(drawing.light.on));
    lampRow.hidden = !drawing.light.on;
    apply(viewer());
  });

  const root = h('div', { class: 'viewer-tools' },
    h('div', { class: 'row tight' },
      [['iso', '3/4'], ['front', 'Front'], ['side', 'Side'], ['rear', 'Rear'], ['top', 'Top']].map(([key, label]) => h('button', {
        class: 'small', onclick: () => viewer() && viewer().look(key, ahead) }, label)),
      help('Drag to turn, mouse wheel to zoom, right button to move.')),
    h('div', { class: 'row tight' },
      h('label', {}, 'Show', show), h('label', {}, 'Surface', look),
      help('Clay: plain shape. Glossy paint and zebra stripes: reflections wobble or break at dents and kinks. '
        + 'Checker: equal squares for comparing sizes. Direction colours: which way surfaces face. '
        + 'Inside-out check: triangles seen from their back are red. Not used while painting detail.'),
      h('label', {}, facets, 'flat facets'), light),
    lampRow,
    gameRow,
    legend);
  legend.hidden = drawing.look !== 'parts';
  root.apply = apply;
  root.surface = () => look.value;
  root.setSurface = chooseSurface;
  return root;
}

/** Ask, then DELETE; says how much disk space that freed. False if the answer was no. */
export async function erase(path, question) {
  if (!confirm(`${question}\n\nThis cannot be undone. Exported models stay.`)) return false;
  const done = await api(path, { method: 'DELETE' });
  toast(`Deleted. ${(done.bytes_freed / 1e6).toFixed(1)} MB freed.`);
  return true;
}
