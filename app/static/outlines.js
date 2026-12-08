// The outline editor: windows, screens, lamps, plates, bumpers, trim and door lines on three views.
import { h, api, toast, when } from './util.js';
import { s, stage } from './draw.js';

const KINDS = { // kind: [views it may be drawn in, colour, label]
  window: [['side'], '#1f6feb', 'Side window'],
  screen: [['front', 'rear'], '#1f6feb', 'Windscreen / rear window'],
  lamp: [['side', 'front', 'rear'], '#d97706', 'Lamp'],
  plate: [['front', 'rear'], '#6b7280', 'Number plate'],
  bumper: [['side', 'front', 'rear'], '#111827', 'Bumper'],
  trim: [['side', 'front', 'rear'], '#7c3aed', 'Dark trim'],
  door_line: [['side'], '#b42318', 'Door line'],
};
const VIEW_NAMES = { side: 'Right side', front: 'Front', rear: 'Rear' };
const SNAP = 0.01;

const copy = (value) => JSON.parse(JSON.stringify(value));
const isLine = (shape) => shape.kind === 'door_line';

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
  const viewBar = h('div', { class: 'row' });
  const toolBar = h('div', { class: 'row' });
  const holder = h('div', {});
  const status = h('span', { class: 'muted' });
  const notes = h('div', {});
  const versions = h('select', {});
  let canvas = null;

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
    if (!from.length) return;
    to.push(copy(spec));
    spec = from.pop();
    selected = -1;
    corner = -1;
    draft = null;
    changed();
  }

  function snap([u, v], event) {
    if (event && event.altKey) return [u, v];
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
    if (!shape) return;
    remember();
    if (corner >= 0 && shape.points.length > (isLine(shape) ? 2 : 3)) shape.points.splice(corner, 1);
    else { spec.shapes.splice(selected, 1); selected = -1; }
    corner = -1;
    changed();
  }

  const path = (points, closed) => points.map(([u, v], i) => `${i ? 'L' : 'M'}${u} ${-v}`).join('') + (closed ? 'Z' : '');

  function draw() {
    if (!canvas) return;
    const px = canvas.pixel();
    const items = [];
    spec.shapes.forEach((shape, index) => {
      if (shape.view !== view) return;
      const colour = KINDS[shape.kind][1];
      const line = isLine(shape);
      if (view !== 'side') {
        items.push(s('path', { d: path(shape.points.map(([u, v]) => [-u, v]), !line), class: 'ghost', stroke: colour }));
      }
      const body = s('path', { d: path(shape.points, !line), class: `shape${index === selected ? ' selected' : ''}`, stroke: colour, fill: line ? 'none' : colour });
      body.dataset.shape = index;
      items.push(body);
      if (index === selected) {
        shape.points.forEach(([u, v], i) => {
          const dot = s('circle', { cx: u, cy: -v, r: px * (i === corner ? 7 : 5), class: 'handle', stroke: colour });
          dot.dataset.shape = index;
          dot.dataset.corner = i;
          items.push(dot);
        });
      }
    });
    if (draft) {
      const all = pointer ? [...draft, pointer] : draft;
      items.push(s('path', { d: path(all, false), class: 'draft' }));
      draft.forEach(([u, v]) => items.push(s('circle', { cx: u, cy: -v, r: px * 4, class: 'handle', stroke: '#111' })));
    }
    canvas.layer.replaceChildren(...items);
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
    shape.points.splice(best[1] + 1, 0, point);
    corner = best[1] + 1;
    changed();
  }

  function pointerDown(event) {
    if (event.button !== 0) return;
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
      if (corner >= 0) shape.points[corner] = snap(now, e);
      else shape.points = original.map(([u, v]) => snap([u + now[0] - raw[0], v + now[1] - raw[1]], e));
      draw();
    };
    const up = () => {
      canvas.svg.removeEventListener('pointermove', move);
      canvas.svg.removeEventListener('pointerup', up);
      if (moved) { remember(before); changed(); }
    };
    canvas.svg.addEventListener('pointermove', move);
    canvas.svg.addEventListener('pointerup', up);
    return undefined;
  }

  function keyDown(event) {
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
    canvas = stage(model.id, view, model.info.views[view], model.stamp);
    canvas.onZoom(draw);
    canvas.svg.addEventListener('pointerdown', pointerDown);
    canvas.svg.addEventListener('pointermove', (event) => {
      if (!draft) return;
      pointer = snap(canvas.at(event), event);
      draw();
    });
    canvas.svg.addEventListener('dblclick', (event) => {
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
    if (!versions.value) return;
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

  listVersions(model.spec_versions);
  showNotes(model.spec_warnings);
  root.append(
    viewBar, toolBar,
    h('p', { class: 'muted' }, 'Pick a kind, click the corners, then click the first corner (or press Enter) to close. '
      + 'In Select mode drag shapes or corners, double-click an edge to add a corner, Delete removes. '
      + 'Mouse wheel zooms, right-drag pans, Alt turns snapping off. In front and rear views, draw on one half; it is mirrored.'),
    holder,
    h('div', { class: 'row' },
      h('button', { onclick: () => step(undo, redo) }, 'Undo'), h('button', { onclick: () => step(redo, undo) }, 'Redo'),
      h('button', { onclick: remove }, 'Delete selected'), versions, status),
    notes);
  bars();
  open();
  return {
    root,
    // resolves once everything drawn so far is stored
    flush: () => (timer ? save() : saving),
    redraw: draw,
  };
}
