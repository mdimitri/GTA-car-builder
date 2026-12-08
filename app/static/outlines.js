// The outline editor: windows, lamps, plates, bumpers and the other parts on three views, found or drawn.
import { h, api, action, toast, when, help } from './util.js';
import { s, stage } from './draw.js';

const KINDS = { // kind: [views it may be drawn in, colour, label]
  window: [['side'], '#1f6feb', 'Side window'],
  screen: [['front', 'rear'], '#1f6feb', 'Windscreen / rear window'],
  lamp: [['side', 'front', 'rear'], '#d97706', 'Lamp'],
  indicator: [['side', 'front', 'rear'], '#ff9614', 'Indicator'],
  plate: [['front', 'rear'], '#6b7280', 'Number plate'],
  bumper: [['side', 'front', 'rear'], '#111827', 'Bumper'],
  trim: [['side', 'front', 'rear'], '#7c3aed', 'Dark trim'],
  arch_trim: [['side'], '#4d7c0f', 'Wheel arch trim'],
  window_trim: [['side'], '#0f766e', 'Window strip'],
  door_line: [['side'], '#b42318', 'Door line'],
  grille: [['front', 'rear'], '#475569', 'Grille'],
  skirt: [['side'], '#854d0e', 'Side skirt'],
  handle: [['side'], '#0e7490', 'Door handle'],
  mirror: [['side'], '#c026d3', 'Door mirror'],
  wiper: [['front', 'rear'], '#dc2626', 'Wipers'],
  exhaust: [['rear'], '#78716c', 'Exhaust'],
};
// Parts the build adds as small shapes of their own: placed and sized by the box around the outline.
const ADDED = ['handle', 'mirror', 'wiper', 'exhaust'];
const ONE_SIDED = ['wiper', 'exhaust']; // not mirrored to the other half
const SOURCES = { photo: 'found in the photo', shape: 'taken from the shape', typical: 'guessed: the usual place' };
// Ready-made elements: starting shapes sized to the car, to be dragged and resized into place.
// L length, H height, W half width of the body; side view u = forward, front and rear u = right of centre.
const box = (u0, v0, u1, v1) => [[u0, v0], [u1, v0], [u1, v1], [u0, v1]];
// a band over a wheel whose hub is about one radius above the ground
const archBand = (x, hub, inner, outer) => {
  const arc = (radius) => Array.from({ length: 9 }, (_, i) => {
    const a = ((8 + i * 20.5) * Math.PI) / 180;
    return [x + radius * Math.cos(a), hub + radius * Math.sin(a)];
  });
  return [...arc(outer), ...arc(inner).reverse()];
};
const READY = {
  side: [
    ['window', 'Front side window', ({ L, H }) => [[[-0.02 * L, 0.63 * H], [0.17 * L, 0.63 * H], [0.07 * L, 0.86 * H], [-0.02 * L, 0.86 * H]]]],
    ['window', 'Rear side window', ({ L, H }) => [[[-0.27 * L, 0.63 * H], [-0.05 * L, 0.63 * H], [-0.05 * L, 0.86 * H], [-0.23 * L, 0.86 * H]]]],
    ['bumper', 'Bumper ends', ({ L, H }) => [box(0.39 * L, 0.24 * H, 0.52 * L, 0.37 * H), box(-0.52 * L, 0.24 * H, -0.39 * L, 0.37 * H)]],
    ['indicator', 'Side indicator', ({ L, H }) => [box(0.36 * L, 0.44 * H, 0.39 * L, 0.47 * H)]],
    ['trim', 'Sill strip', ({ H, rear, front, r }) => [box(rear + 1.25 * r, 0.17 * H, front - 1.25 * r, 0.23 * H)]],
    ['arch_trim', 'Wheel arch trim', ({ front, rear, r }) => [front, rear].map((x) => archBand(x, r, r * 1.18, r * 1.18 + 0.055))],
    ['window_trim', 'Window strip', ({ L, H }) => [box(-0.27 * L, 0.605 * H, 0.17 * L, 0.625 * H)]],
    ['door_line', 'Door lines', ({ L, H }) => [[[0.17 * L, 0.62 * H], [0.17 * L, 0.24 * H]], [[-0.05 * L, 0.62 * H], [-0.05 * L, 0.24 * H]]]],
    ['handle', 'Door handle', ({ L, H }) => [box(-0.04 * L, 0.54 * H, -0.04 * L + 0.15, 0.54 * H + 0.036)]],
    ['mirror', 'Door mirror', ({ L, H }) => [box(0.16 * L, 0.63 * H, 0.16 * L + 0.16, 0.63 * H + 0.11)]],
    ['skirt', 'Side skirt', ({ H, rear, front, r }) => [box(rear + 1.15 * r, 0.13 * H, front - 1.15 * r, 0.23 * H)]],
  ],
  front: [
    ['screen', 'Windscreen', ({ H, W }) => [[[0, 0.65 * H], [0.84 * W, 0.65 * H], [0.74 * W, 0.89 * H], [0, 0.89 * H]]]],
    ['lamp', 'Headlamps', ({ H, W }) => [box(0.5 * W, 0.41 * H, 0.82 * W, 0.5 * H)]],
    ['indicator', 'Front indicators', ({ H, W }) => [box(0.83 * W, 0.41 * H, 0.92 * W, 0.5 * H)]],
    ['grille', 'Grille', ({ H, W }) => [box(0, 0.41 * H, 0.45 * W, 0.49 * H)]],
    ['wiper', 'Wipers', ({ H, W }) => [box(0.05, 0.66 * H, 0.65 * W, 0.66 * H + 0.07)]],
    ['bumper', 'Bumper', ({ H, W }) => [box(0, 0.24 * H, 1.02 * W, 0.37 * H)]],
    ['plate', 'Number plate', ({ H }) => [box(0, 0.25 * H, 0.26, 0.25 * H + 0.11)]],
  ],
  rear: [
    ['screen', 'Rear window', ({ H, W }) => [[[0, 0.66 * H], [0.78 * W, 0.66 * H], [0.7 * W, 0.86 * H], [0, 0.86 * H]]]],
    ['lamp', 'Tail lamps', ({ H, W }) => [box(0.62 * W, 0.44 * H, 0.9 * W, 0.58 * H)]],
    ['indicator', 'Rear indicators', ({ H, W }) => [box(0.62 * W, 0.37 * H, 0.9 * W, 0.435 * H)]],
    ['bumper', 'Bumper', ({ H, W }) => [box(0, 0.24 * H, 1.02 * W, 0.37 * H)]],
    ['plate', 'Number plate', ({ H }) => [box(0, 0.42 * H, 0.26, 0.42 * H + 0.11)]],
    ['wiper', 'Rear wiper', ({ H, W }) => [box(0.05, 0.67 * H, 0.5 * W, 0.67 * H + 0.06)]],
    ['exhaust', 'Exhaust', ({ H, W }) => [box(0.5 * W, 0.2 * H, 0.5 * W + 0.08, 0.2 * H + 0.07)]],
  ],
};
// The colours of the built model, for showing the outlines on the 3D car (as in app/lowpoly/build.py).
const BUILT = { window: '#202b38', screen: '#202b38', indicator: '#ff9614', plate: '#cdd0d4', bumper: '#26282c', trim: '#383a3e', arch_trim: '#2c2e32', window_trim: '#1e2024', door_line: '#4a4e55',
  grille: '#181a1e', skirt: '#2c2e32', handle: '#555a62', mirror: '#8d97a6', wiper: '#16171a', exhaust: '#606266' };
const LAMPS = { front: '#fffad6', rear: '#de1622', side: '#ff9614' };
const ORDER = ['skirt', 'arch_trim', 'bumper', 'trim', 'window_trim', 'door_line', 'grille', 'plate', 'lamp', 'indicator', 'window', 'screen',
  'handle', 'mirror', 'wiper', 'exhaust']; // later wins

// { side: [{ colour, points }], front, rear } for the 3D viewer; a door line becomes thin strips.
// distinct: every kind in its outline colour, to tell the parts apart; else in the colours of the built model
export function elementsOf(spec, distinct = false) {
  const out = { side: [], front: [], rear: [] };
  [...spec.shapes].sort((a, b) => ORDER.indexOf(a.kind) - ORDER.indexOf(b.kind)).forEach((shape) => {
    const colour = distinct ? KINDS[shape.kind][1] : (shape.kind === 'lamp' ? LAMPS[shape.view] : BUILT[shape.kind]);
    if (shape.kind !== 'door_line') { out[shape.view].push({ colour, points: shape.points }); return; }
    shape.points.slice(1).forEach(([bu, bv], i) => {
      const [au, av] = shape.points[i];
      const length = Math.hypot(bu - au, bv - av) || 1;
      const nu = (-(bv - av) / length) * 0.01;
      const nv = ((bu - au) / length) * 0.01;
      out[shape.view].push({ colour, points: [[au + nu, av + nv], [bu + nu, bv + nv], [bu - nu, bv - nv], [au - nu, av - nv]] });
    });
  });
  return out;
}

const VIEW_NAMES = { side: 'Right side', front: 'Front', rear: 'Rear' };
const SNAP = 0.01;
const CELL = 0.05; // metres; crease points are looked up in cells of this size
const crease = { radius: 8, show: false }; // kept while the page is open

const copy = (value) => JSON.parse(JSON.stringify(value));
const isLine = (shape) => shape.kind === 'door_line';
// A shape the user has changed or confirmed is theirs: finding parts again leaves it alone.
const own = (shape) => { delete shape.source; delete shape.confidence; };

export function outlineEditor(model, onSaved) {
  let spec = copy(model.spec);
  let view = 'side';
  let tool = 'select';
  let selected = -1;
  let corner = -1;
  let draft = null; // points of the shape being drawn
  let pointer = null;
  const undo = [];
  const redo = [];
  let timer = null;
  let saving = Promise.resolve();

  const root = h('div', {});
  const viewBar = h('div', { class: 'row segmented' });
  const toolBar = h('div', { class: 'row' });
  const readyBar = h('div', { class: 'row' });
  const holder = h('div', {});
  const status = h('span', { class: 'muted' });
  const notes = h('div', {});
  const versions = h('select', {});
  const found = h('div', {});     // what finding parts proposed and what is left to check
  const chosen = h('div', {});    // about the selected shape
  let problems = [];
  let busy = false;
  const watchers = new Set(); // told after every change, for the editor on the 3D model
  let canvas = null;
  let target = null; // the crease point the pointer would snap to
  const maps = {};   // view -> { cells, path } once loaded

  async function loadCreases(which) {
    if (maps[which]) return;
    maps[which] = { cells: new Map(), path: '' };
    try {
      const points = await api(`models/${model.id}/edges/${which}?s=${model.stamp}`);
      const { cells } = maps[which];
      const path = [];
      for (const [u, v] of points) {
        const key = `${Math.floor(u / CELL)},${Math.floor(v / CELL)}`;
        if (!cells.has(key)) cells.set(key, []);
        cells.get(key).push([u, v]);
        path.push(`M${u} ${-v}h0`);
      }
      maps[which].path = path.join('');
      if (which === view) draw();
    } catch (error) {
      delete maps[which];
      toast(`No crease snapping: ${error.message}`, true);
    }
  }

  // The nearest crease point within the snap radius (in screen pixels), or null.
  function nearestCrease([u, v]) {
    const map = maps[view];
    if (!map || !crease.radius || !canvas) return null;
    const reach = crease.radius * canvas.pixel();
    const span = Math.ceil(reach / CELL);
    let best = null;
    let distance = reach;
    for (let i = -span; i <= span; i += 1) {
      for (let j = -span; j <= span; j += 1) {
        for (const point of map.cells.get(`${Math.floor(u / CELL) + i},${Math.floor(v / CELL) + j}`) || []) {
          const d = Math.hypot(point[0] - u, point[1] - v);
          if (d <= distance) { distance = d; best = point; }
        }
      }
    }
    return best;
  }

  function showNotes(list) {
    notes.replaceChildren(...list.map((text) => h('div', { class: 'warn' }, text)));
  }

  function save() {
    clearTimeout(timer);
    timer = null;
    const data = copy(spec);
    saving = saving.then(async () => {
      try {
        const result = await api(`models/${model.id}/spec`, { method: 'PUT', json: data });
        status.textContent = `Saved (version ${result.spec_id ?? 'empty'}).`;
        showNotes(result.warnings);
        onSaved(data);
      } catch (error) {
        status.textContent = 'Not saved.';
        toast(`Could not save: ${error.message}`, true);
      }
    });
    return saving;
  }

  function changed() {
    status.textContent = 'Saving…';
    clearTimeout(timer);
    timer = setTimeout(save, 600);
    draw();
  }

  // call before a change, with the state to return to
  function remember(before = spec) {
    undo.push(copy(before));
    if (undo.length > 200) undo.shift();
    redo.length = 0;
  }

  function step(from, to) {
    if (busy || !from.length) return;
    to.push(copy(spec));
    spec = from.pop();
    selected = -1;
    corner = -1;
    draft = null;
    changed();
  }

  // Alt places freely; else the nearest crease (single points only), else a 1 cm grid.
  function snap([u, v], event, creases = true) {
    if (event && event.altKey) return [u, v];
    const found = creases ? nearestCrease([u, v]) : null;
    if (found) {
      return [view !== 'side' && Math.abs(found[0]) < 0.03 ? 0 : found[0], found[1]];
    }
    let a = Math.round(u / SNAP) * SNAP;
    if (view !== 'side' && Math.abs(a) < 0.03) a = 0; // symmetry line
    return [Number(a.toFixed(4)), Number((Math.round(v / SNAP) * SNAP).toFixed(4))];
  }

  function finish() {
    if (!draft) return;
    const points = draft;
    draft = null;
    // drawn on the mirrored half: bring it over to the half that is built
    if (view !== 'side' && points.every((p) => p[0] <= 0)) points.forEach((p) => { p[0] = -p[0]; });
    if (points.length >= (tool === 'door_line' ? 2 : 3)) {
      remember();
      spec.shapes.push({ kind: tool, view, points });
      selected = spec.shapes.length - 1;
      changed();
    } else {
      toast('Too few points; the shape was dropped.', true);
      draw();
    }
  }

  function remove() {
    const shape = spec.shapes[selected];
    if (busy || !shape) return;
    remember();
    if (corner >= 0 && shape.points.length > (isLine(shape) ? 2 : 3)) { shape.points.splice(corner, 1); own(shape); }
    else { spec.shapes.splice(selected, 1); selected = -1; }
    corner = -1;
    changed();
  }

  const path = (points, closed) => points.map(([u, v], i) => `${i ? 'L' : 'M'}${u} ${-v}`).join('') + (closed ? 'Z' : '');

  function draw() {
    if (!canvas) return;
    const px = canvas.pixel();
    const items = [];
    if (crease.show && maps[view]) items.push(s('path', { d: maps[view].path, class: 'creases' }));
    spec.shapes.forEach((shape, index) => {
      if (shape.view !== view) return;
      const colour = KINDS[shape.kind][1];
      const line = isLine(shape);
      if (view !== 'side' && !ONE_SIDED.includes(shape.kind)) {
        items.push(s('path', { d: path(shape.points.map(([u, v]) => [-u, v]), !line), class: 'ghost', stroke: colour }));
      }
      const body = s('path', { d: path(shape.points, !line), class: `shape${index === selected ? ' selected' : ''}${shape.source ? ` proposed ${shape.source}` : ''}`, stroke: colour, fill: line ? 'none' : colour });
      body.dataset.shape = index;
      items.push(body);
      if (index === selected) {
        shape.points.forEach(([u, v], i) => {
          const dot = s('circle', { cx: u, cy: -v, r: px * (i === corner ? 7 : 5), class: 'handle', stroke: colour });
          dot.dataset.shape = index;
          dot.dataset.corner = i;
          items.push(dot);
        });
        const { u1, v0 } = extent(shape.points);
        const grip = s('rect', { x: u1 + px * 6, y: -v0 + px * 6, width: px * 14, height: px * 14, class: 'handle grip', stroke: colour });
        grip.dataset.resize = '1';
        items.push(grip);
      }
    });
    if (draft) {
      const all = pointer ? [...draft, pointer] : draft;
      items.push(s('path', { d: path(all, false), class: 'draft' }));
      draft.forEach(([u, v]) => items.push(s('circle', { cx: u, cy: -v, r: px * 4, class: 'handle', stroke: '#111' })));
    }
    if (target) {
      const [u, v] = target;
      const r = px * 7;
      items.push(s('circle', { cx: u, cy: -v, r, class: 'snap' }),
        s('path', { d: `M${u - 1.8 * r} ${-v}h${3.6 * r}M${u} ${-v - 1.8 * r}v${3.6 * r}`, class: 'snap' }));
    }
    canvas.layer.replaceChildren(...items);
    review();
    watchers.forEach((tell) => tell());
  }

  // ---------------------------------------------------------------- parts found automatically
  const proposals = () => spec.shapes.map((shape, index) => ({ shape, index })).filter(({ shape }) => shape.source);
  let reviewed = '';

  function showShape(index) {
    const shape = spec.shapes[index];
    if (!shape) return;
    const switched = view !== shape.view;
    view = shape.view;
    selected = index;
    corner = -1;
    tool = 'select';
    draft = null;
    bars();
    if (switched) open(); else draw();
  }

  function accept(list) {
    if (busy || !list.length) return;
    remember();
    list.forEach((index) => own(spec.shapes[index]));
    changed();
  }

  function drop(list) {
    if (busy || !list.length) return;
    remember();
    spec.shapes = spec.shapes.filter((_, index) => !list.includes(index));
    selected = -1;
    corner = -1;
    changed();
  }

  function review() {
    const list = proposals();
    const now = JSON.stringify([selected, list.map(({ shape, index }) => [index, shape.source, shape.confidence]), problems]);
    if (now === reviewed) return; // rebuilding on every pointer move would eat clicks
    reviewed = now;
    const shape = spec.shapes[selected];
    chosen.replaceChildren(...(shape?.source ? [h('div', { class: 'row tight' },
      h('span', {}, h('b', {}, KINDS[shape.kind][2]), ` — ${SOURCES[shape.source]}, ${Math.round(shape.confidence * 100)}% sure. `),
      h('button', { class: 'small', onclick: () => accept([selected]) }, 'Looks right'),
      h('button', { class: 'small', onclick: remove }, 'Remove'))] : []));
    const guesses = list.filter(({ shape: s2 }) => s2.source === 'typical').map(({ index }) => index);
    const parts = [];
    if (list.length) {
      const count = (source) => list.filter(({ shape: s2 }) => s2.source === source).length;
      const unsure = [...list].sort((a, b) => a.shape.confidence - b.shape.confidence);
      parts.push(h('div', { class: 'row tight' },
        h('span', {}, h('b', {}, `${list.length} proposals to check: `),
          `${count('photo')} found in the photo, ${count('shape')} from the shape, ${count('typical')} guessed.`),
        h('button', { class: 'small', onclick: () => showShape((unsure.find(({ index }) => index > selected && spec.shapes[index].view === view) || unsure[0]).index) }, 'Show the next unsure one'),
        h('button', { class: 'small', onclick: () => accept(list.map(({ index }) => index)) }, 'Accept all'),
        guesses.length ? h('button', { class: 'small', onclick: () => drop(guesses) }, 'Remove the guesses') : null,
        help('Dashed outlines were found, dotted ones are guesses at the usual place. Move, reshape or accept one and it is yours: finding parts again keeps it. Ctrl+Z brings a removed one back.')));
    }
    parts.push(...problems.map((text) => h('div', { class: 'warn' }, text)));
    found.replaceChildren(...parts);
  }

  async function findParts() {
    if (busy) return;
    busy = true;
    draft = null;
    status.textContent = 'Finding parts… the drawing is locked until this is done.';
    watchers.forEach((tell) => tell());
    try {
      if (timer) await save(); else await saving;
      const result = await api(`models/${model.id}/parts/detect`, { method: 'POST', json: { spec } });
      busy = false;
      remember();
      spec = result.spec;
      problems = result.problems;
      selected = -1;
      corner = -1;
      changed();
      toast(`${result.added} parts proposed${result.skipped ? `; ${result.skipped} left out where you have drawn your own` : ''}. Check them in all three views.`);
    } catch (error) {
      status.textContent = '';
      throw error;
    } finally {
      busy = false;
      watchers.forEach((tell) => tell());
    }
  }

  function addReady(kind, make) {
    if (busy) return;
    const [L, H] = model.info.extents;
    const wheels = model.wheels;
    const size = { L, H, W: wheels.z + wheels.width / 2, front: wheels.front_x, rear: wheels.rear_x, r: wheels.radius };
    remember();
    for (const points of make(size)) {
      spec.shapes.push({ kind, view, points: points.map(([u, v]) => [Number(u.toFixed(3)), Number(v.toFixed(3))]) });
    }
    selected = spec.shapes.length - 1;
    corner = -1;
    tool = 'select';
    draft = null;
    bars();
    changed();
    canvas.svg.focus({ preventScroll: true });
  }

  const extent = (points) => {
    const us = points.map((p) => p[0]);
    const vs = points.map((p) => p[1]);
    return { u0: Math.min(...us), u1: Math.max(...us), v0: Math.min(...vs), v1: Math.max(...vs) };
  };

  // Drag the square handle: stretch the whole shape, keeping its upper left corner.
  function resize(event) {
    const before = copy(spec);
    const original = copy(spec.shapes[selected].points);
    const { u0, u1, v0, v1 } = extent(original);
    canvas.svg.setPointerCapture(event.pointerId);
    let moved = false;
    const move = (e) => {
      const now = canvas.at(e);
      const ku = u1 > u0 ? Math.max(0.05, (now[0] - u0) / (u1 - u0)) : 1;
      const kv = v1 > v0 ? Math.max(0.05, (v1 - now[1]) / (v1 - v0)) : 1;
      own(spec.shapes[selected]);
      spec.shapes[selected].points = original.map(([u, v]) => [Number((u0 + (u - u0) * ku).toFixed(4)), Number((v1 - (v1 - v) * kv).toFixed(4))]);
      moved = true;
      draw();
    };
    const up = () => {
      canvas.svg.removeEventListener('pointermove', move);
      canvas.svg.removeEventListener('pointerup', up);
      if (moved) { remember(before); changed(); }
    };
    canvas.svg.addEventListener('pointermove', move);
    canvas.svg.addEventListener('pointerup', up);
  }

  function insertCorner(shape, point) {
    const count = shape.points.length - (isLine(shape) ? 1 : 0);
    let best = [Infinity, -1];
    for (let i = 0; i < count; i += 1) {
      const a = shape.points[i];
      const b = shape.points[(i + 1) % shape.points.length];
      const dx = b[0] - a[0];
      const dy = b[1] - a[1];
      const t = Math.max(0, Math.min(1, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)));
      const d = Math.hypot(point[0] - a[0] - t * dx, point[1] - a[1] - t * dy);
      if (d < best[0]) best = [d, i];
    }
    if (best[1] < 0) return;
    remember();
    own(shape);
    shape.points.splice(best[1] + 1, 0, point);
    corner = best[1] + 1;
    changed();
  }

  function pointerDown(event) {
    if (busy || event.button !== 0) return;
    canvas.svg.focus({ preventScroll: true });
    const raw = canvas.at(event);
    if (tool !== 'select') {
      const point = snap(raw, event);
      if (draft && !(tool === 'door_line') && draft.length >= 3
          && Math.hypot(point[0] - draft[0][0], point[1] - draft[0][1]) < canvas.pixel() * 10) return finish();
      const last = draft && draft[draft.length - 1];
      if (!last || last[0] !== point[0] || last[1] !== point[1]) draft = [...(draft || []), point];
      return draw();
    }
    const target = event.target.dataset || {};
    if (target.resize && spec.shapes[selected]) return resize(event);
    if (target.shape === undefined) { selected = -1; corner = -1; return draw(); }
    selected = Number(target.shape);
    corner = target.corner === undefined ? -1 : Number(target.corner);
    draw();
    const before = copy(spec);
    const original = copy(spec.shapes[selected].points);
    let moved = false;
    canvas.svg.setPointerCapture(event.pointerId);
    const move = (e) => {
      const now = canvas.at(e);
      if (!moved && Math.hypot(now[0] - raw[0], now[1] - raw[1]) < canvas.pixel() * 3) return;
      moved = true;
      const shape = spec.shapes[selected];
      own(shape);
      if (corner >= 0) {
        target = e.altKey ? null : nearestCrease(now);
        shape.points[corner] = snap(now, e);
      } else shape.points = original.map(([u, v]) => snap([u + now[0] - raw[0], v + now[1] - raw[1]], e, false));
      draw();
    };
    const up = () => {
      canvas.svg.removeEventListener('pointermove', move);
      canvas.svg.removeEventListener('pointerup', up);
      target = null;
      if (moved) { remember(before); changed(); } else draw();
    };
    canvas.svg.addEventListener('pointermove', move);
    canvas.svg.addEventListener('pointerup', up);
    return undefined;
  }

  function keyDown(event) {
    if (busy) return;
    const key = event.key.toLowerCase();
    if (key === 'escape') { draft = null; selected = -1; draw(); }
    else if (key === 'enter') finish();
    else if (key === 'delete' || key === 'backspace') {
      if (draft) { draft.pop(); if (!draft.length) draft = null; draw(); } else remove();
    } else if ((event.ctrlKey || event.metaKey) && key === 'z') step(event.shiftKey ? redo : undo, event.shiftKey ? undo : redo);
    else if ((event.ctrlKey || event.metaKey) && key === 'y') step(redo, undo);
    else return;
    event.preventDefault();
  }

  function bars() {
    readyBar.replaceChildren(...READY[view].map(([kind, label, make]) => h('button', { class: 'small', onclick: () => addReady(kind, make) },
      h('span', { class: 'dot', style: `background:${KINDS[kind][1]}` }), `+ ${label}`)));
    viewBar.replaceChildren(...Object.entries(VIEW_NAMES).map(([key, name]) => h('button', {
      class: key === view ? 'on' : '', onclick: () => { view = key; tool = 'select'; draft = null; selected = -1; bars(); open(); },
    }, name)));
    toolBar.replaceChildren(
      ...[['select', 'Select / move'], ...Object.entries(KINDS).filter(([, k]) => k[0].includes(view)).map(([key, k]) => [key, k[2]])]
        .map(([key, name]) => h('button', {
          class: key === tool ? 'on' : '',
          onclick: () => { tool = key; draft = null; selected = -1; bars(); draw(); canvas.svg.focus({ preventScroll: true }); },
        }, key === 'select' ? null : h('span', { class: 'dot', style: `background:${KINDS[key][1]}` }), name)));
  }

  function open() {
    target = null;
    canvas = stage(model.id, view, model.info.views[view], model.stamp);
    loadCreases(view);
    canvas.onZoom(draw);
    canvas.svg.addEventListener('pointerdown', pointerDown);
    canvas.svg.addEventListener('pointermove', (event) => {
      if (tool === 'select') return;
      target = event.altKey ? null : nearestCrease(canvas.at(event));
      if (draft) pointer = snap(canvas.at(event), event);
      draw();
    });
    canvas.svg.addEventListener('pointerleave', () => { if (target) { target = null; draw(); } });
    canvas.svg.addEventListener('dblclick', (event) => {
      if (busy) return undefined;
      if (draft) return finish();
      const shape = spec.shapes[selected];
      if (shape && tool === 'select' && event.target.dataset.corner === undefined) insertCorner(shape, snap(canvas.at(event), event));
      return undefined;
    });
    canvas.svg.addEventListener('keydown', keyDown);
    holder.replaceChildren(canvas.svg);
    draw();
    requestAnimationFrame(draw);
  }

  function listVersions(list) {
    versions.replaceChildren(h('option', { value: '' }, 'earlier versions…'),
      ...list.map((v) => h('option', { value: v.id }, `version ${v.id} · ${when(v.created_at)}`)));
  }
  versions.addEventListener('change', async () => {
    if (busy || !versions.value) return;
    try {
      const older = await api(`models/${model.id}/specs/${versions.value}`);
      remember();
      spec = older;
      selected = -1;
      changed();
    } catch (error) { toast(error.message, true); }
  });
  versions.addEventListener('focus', async () => {
    try { listVersions((await api(`models/${model.id}`)).spec_versions); } catch { /* the list stays as it was */ }
  });

  const radius = h('input', { type: 'range', min: 0, max: 30, step: 1, value: crease.radius });
  const radiusText = h('span', { class: 'value' });
  const writeRadius = () => { radiusText.textContent = crease.radius ? `${crease.radius} px` : 'off'; };
  radius.addEventListener('input', () => { crease.radius = Number(radius.value); writeRadius(); });
  writeRadius();
  const showCreases = h('input', { type: 'checkbox', checked: crease.show });
  showCreases.addEventListener('change', () => { crease.show = showCreases.checked; draw(); });

  listVersions(model.spec_versions);
  showNotes(model.spec_warnings);
  root.append(
    h('div', { class: 'row actions' },
      h('button', { class: 'primary', onclick: action(findParts) }, 'Find parts automatically'),
      help('Proposes windows, lamps, indicators, plates, grille, bumpers, skirts, door lines, handles, mirrors, wipers and exhaust from the mesh and the photo. What you have drawn or accepted is never changed. Check every proposal: small parts and anything the photo does not show are guesses.')),
    found,
    h('div', { class: 'toolbar' }, h('span', { class: 'tool-label' }, 'View'), viewBar,
      h('span', { class: 'tool-label' }, 'Add'),
      h('div', { class: 'row' }, readyBar, help('Puts a ready-made element on the car. Drag it into place, drag the square to resize it, or drag single corners to shape it.')),
      h('span', { class: 'tool-label' }, 'Draw'), toolBar,
      h('span', { class: 'tool-label' }, 'Snap'),
      h('div', { class: 'row' }, h('label', {}, 'to creases', h('span', { class: 'slider' }, radius, radiusText)),
        help('Points jump to the nearest edge of the mesh within this distance on screen. 0 turns it off; hold Alt to place one point freely.'),
        h('label', {}, showCreases, 'show the creases'))),
    h('details', {}, h('summary', {}, 'How to draw'), h('ul', {},
      h('li', {}, 'Quickest: press an "Add" button, drag the element into place and drag the square handle to resize it.'),
      h('li', {}, 'To draw your own: pick a kind, click the corners, then click the first corner (or press Enter) to close.'),
      h('li', {}, 'In Select mode drag shapes or corners; double-click an edge to add a corner; Delete removes.'),
      h('li', {}, 'Mouse wheel zooms, right-drag pans, Ctrl+Z and Ctrl+Y undo and redo, Esc cancels.'),
      h('li', {}, 'In the front and rear views draw on one half; it is mirrored.'))),
    holder,
    chosen,
    h('div', { class: 'row' },
      h('button', { onclick: () => step(undo, redo) }, 'Undo'), h('button', { onclick: () => step(redo, undo) }, 'Redo'),
      h('button', { onclick: remove }, 'Delete selected'), versions, status),
    h('div', { class: 'muted' }, 'The 3D view below shows the elements on the car in the colours of the built model.'),
    notes);
  bars();
  open();
  return {
    root,
    // resolves once everything drawn so far is stored
    flush: () => (timer ? save() : saving),
    redraw: draw,
    // ---- for correcting parts on the 3D model: the same drawing, undo history and saving
    state: () => ({ shapes: spec.shapes, selected, corner, busy, problems }),
    watch(tell) {
      watchers.add(tell);
      return () => watchers.delete(tell);
    },
    describe(index) {
      const shape = spec.shapes[index];
      if (!shape) return '';
      return `${KINDS[shape.kind][2]}, ${shape.view}${shape.source ? ` — ${SOURCES[shape.source]}, ${Math.round(shape.confidence * 100)}% sure` : ' — yours'}`;
    },
    select(index, at = -1) {
      selected = index;
      corner = at;
      draw();
    },
    begin: () => copy(spec),
    move(index, points) {
      const shape = spec.shapes[index];
      if (!shape) return;
      own(shape);
      shape.points = points;
      draw();
    },
    end(before) {
      remember(before);
      changed();
    },
    insert(index, after, point) {
      const shape = spec.shapes[index];
      if (busy || !shape) return;
      remember();
      own(shape);
      shape.points.splice(after + 1, 0, point);
      selected = index;
      corner = after + 1;
      changed();
    },
    remove,
    accept,
    drop,
    findParts,
    undo: () => step(undo, redo),
    redo: () => step(redo, undo),
  };
}
