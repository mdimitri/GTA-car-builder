// Erase / restore editor for a cutout. Strokes are sent in image pixels and applied by the server.
import { h, api, action, help } from './util.js';

const load = (src) => new Promise((resolve, reject) => {
  const image = new Image();
  image.onload = () => resolve(image);
  image.onerror = () => reject(new Error('could not load an image'));
  image.src = src;
});

export async function openEditor(photo, cutout, onSaved) {
  const [original, current] = await Promise.all([
    load(`/api/photos/${photo.id}/image`), load(`/api/cutouts/${cutout.id}/image`)]);
  const canvas = h('canvas', { class: 'editor checker', width: photo.width, height: photo.height });
  const ctx = canvas.getContext('2d');
  const strokes = [];
  let mode = 'erase';
  let tool = 'brush';
  let draft = null; // stroke being drawn
  const size = h('input', { type: 'range', min: 2, max: Math.max(20, Math.round(photo.width / 10)), value: Math.round(photo.width / 60) });
  const ghost = h('input', { type: 'checkbox', checked: true });

  function trace(stroke) {
    const colour = stroke.mode === 'erase' ? 'rgba(220,40,40,.55)' : 'rgba(30,170,70,.55)';
    ctx.fillStyle = colour;
    ctx.strokeStyle = colour;
    ctx.beginPath();
    const [first, ...rest] = stroke.points;
    if (stroke.type === 'brush' && !rest.length) {
      ctx.arc(first[0], first[1], stroke.radius, 0, 7);
      ctx.fill();
      return;
    }
    ctx.moveTo(...first);
    rest.forEach((p) => ctx.lineTo(...p));
    if (stroke.type === 'brush') {
      ctx.lineWidth = stroke.radius * 2;
      ctx.lineCap = ctx.lineJoin = 'round';
      ctx.stroke();
    } else if (stroke === draft) {
      ctx.lineWidth = Math.max(2, photo.width / 500);
      ctx.stroke();
      for (const [x, y] of stroke.points) ctx.fillRect(x - ctx.lineWidth * 2, y - ctx.lineWidth * 2, ctx.lineWidth * 4, ctx.lineWidth * 4);
    } else {
      ctx.fill();
    }
  }

  function draw() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (ghost.checked) {
      ctx.globalAlpha = 0.25;
      ctx.drawImage(original, 0, 0);
      ctx.globalAlpha = 1;
    }
    ctx.drawImage(current, 0, 0);
    strokes.forEach(trace);
    if (draft) trace(draft);
  }

  const point = (event) => {
    const rect = canvas.getBoundingClientRect();
    return [(event.clientX - rect.left) * canvas.width / rect.width,
      (event.clientY - rect.top) * canvas.height / rect.height].map((v) => Math.round(v * 10) / 10);
  };

  canvas.addEventListener('pointerdown', (event) => {
    if (tool === 'brush') {
      canvas.setPointerCapture(event.pointerId);
      draft = { mode, type: 'brush', radius: Number(size.value), points: [point(event)] };
    } else {
      if (!draft) draft = { mode, type: 'polygon', radius: 0, points: [] };
      draft.points.push(point(event));
    }
    draw();
  });
  canvas.addEventListener('pointermove', (event) => {
    if (draft && draft.type === 'brush') {
      draft.points.push(point(event));
      draw();
    }
  });
  const finishBrush = () => {
    if (draft && draft.type === 'brush') {
      strokes.push(draft);
      draft = null;
      draw();
    }
  };
  canvas.addEventListener('pointerup', finishBrush);
  canvas.addEventListener('pointercancel', finishBrush);

  function closePolygon() {
    if (draft && draft.type === 'polygon' && draft.points.length >= 3) {
      strokes.push(draft);
      draft = null;
      draw();
    }
  }

  const buttons = {};
  function choose(newMode, newTool) {
    if (newTool !== tool || newMode !== mode) draft = null;
    mode = newMode;
    tool = newTool;
    for (const [key, button] of Object.entries(buttons)) button.classList.toggle('on', key === mode || key === tool);
    draw();
  }
  buttons.erase = h('button', { onclick: () => choose('erase', tool) }, 'Erase');
  buttons.restore = h('button', { onclick: () => choose('restore', tool) }, 'Restore');
  buttons.brush = h('button', { onclick: () => choose(mode, 'brush') }, 'Brush');
  buttons.polygon = h('button', { onclick: () => choose(mode, 'polygon') }, 'Polygon');
  ghost.addEventListener('change', draw);

  async function save(ops) {
    const saved = await api(`photos/${photo.id}/cutout`, { method: 'POST', json: { base_cutout_id: cutout.id, ops } });
    root.remove();
    onSaved(saved);
  }

  const root = h('div', {},
    h('div', { class: 'row' }, buttons.erase, buttons.restore, buttons.brush, buttons.polygon,
      h('label', {}, 'Brush size', size),
      h('button', { onclick: closePolygon }, 'Close polygon'),
      h('button', { onclick: () => { if (draft) draft = null; else strokes.pop(); draw(); } }, 'Undo'),
      h('label', {}, ghost, 'show photo'),
      help('Erase removes parts of the cutout, Restore brings them back. Brush paints freely; with Polygon click the corners, then "Close polygon".')),
    canvas,
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: action(async () => { closePolygon(); await save([...cutout.ops, ...strokes]); }) }, 'Save edits'),
      cutout.ops.length ? h('button', { onclick: action(() => save([])) }, 'Discard saved edits') : null,
      h('button', { onclick: () => root.remove() }, 'Close')));
  choose('erase', 'brush');
  return root;
}
