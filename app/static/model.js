// The game model page: size and wheels, outlines, build and export.
import { h, api, action, toast, when } from './util.js';
import { s, stage } from './draw.js';
import { outlineEditor } from './outlines.js';

const DIMS = [['length', 'Length (m)'], ['width', 'Width without door mirrors (m)'], ['height', 'Height (m)'],
  ['wheel_radius', 'Wheel radius (m)'], ['wheel_width', 'Wheel width (m)']];
const WHEELS = [['front_x', 'Front axle (m ahead of centre)'], ['rear_x', 'Rear axle (negative = behind)'],
  ['z', 'Wheel centre from the middle (m)'], ['radius', 'Radius (m)'], ['width', 'Width (m)']];

export async function modelPage(id, { show, onCleanup, current }) {
  let model = await api(`models/${id}`);
  const { settings } = await api('settings');
  if (!current()) return;
  model.stamp = Date.now();
  let tab = 'size';
  let editor = null;
  let viewer = null;
  let shownUrl = '';

  const viewerBox = h('div', { class: 'viewer' });
  const viewerTitle = h('h2', {}, '3D view');
  const viewerPanel = h('div', { class: 'panel' }, viewerTitle, viewerBox);
  const body = h('div', {});
  const tabs = h('div', { class: 'row tabs' });
  onCleanup(() => { if (viewer) viewer.dispose(); if (editor) editor.flush(); });

  async function view3d(url, title, { guides = false, flat = false } = {}) {
    viewerTitle.textContent = title;
    if (!viewer) {
      const { createViewer } = await import('./viewer.js');
      if (!current()) return;
      viewer = viewer || createViewer(viewerBox);
    }
    viewer.guides(guides ? { dims: model.align.dims, wheels: model.wheels } : null);
    if (url === shownUrl) return;
    shownUrl = url;
    try {
      await viewer.load(url, { key: 'model', flat, fit: true });
    } catch (error) {
      shownUrl = '';
      toast(`Could not show the mesh: ${error.message}`, true);
    }
  }
  const showPrepared = () => view3d(`/api/models/${id}/view.glb?s=${model.stamp}`,
    'Prepared mesh with the size box and wheel positions (front is toward +X, red axis)', { guides: true, flat: true });

  // ------------------------------------------------ size and wheels
  function sizeTab() {
    const dims = Object.fromEntries(DIMS.map(([key]) => [key, h('input', { type: 'number', step: 0.01, value: model.align.dims[key] })]));
    const flip = h('input', { type: 'checkbox', checked: model.align.front_flip });
    const side = h('select', {}, h('option', { value: 1 }, 'right half'), h('option', { value: -1 }, 'left half'));
    side.value = model.align.side;
    const fit = h('select', {}, h('option', { value: 'box' }, 'stretch to all three sizes'), h('option', { value: 'length' }, 'keep proportions, match length'));
    fit.value = model.align.fit;

    const apply = h('button', { class: 'primary', onclick: action(async () => {
      apply.textContent = 'Preparing the mesh (about 20 s)…';
      try {
        model = await api(`models/${id}/align`, { method: 'PUT', json: {
          dims: Object.fromEntries(DIMS.map(([key]) => [key, Number(dims[key].value)])),
          front_flip: flip.checked, side: Number(side.value), fit: fit.value } });
        model.stamp = Date.now();
        editor = null;
        render();
      } finally { apply.textContent = 'Apply size and orientation'; }
    }) }, 'Apply size and orientation');

    const inputs = Object.fromEntries(WHEELS.map(([key]) => [key, h('input', { type: 'number', step: 0.01, value: model.wheels[key] })]));
    const canvas = stage(id, 'side', model.info.views.side, model.stamp);

    function drawWheels() {
      const w = model.wheels;
      canvas.layer.replaceChildren(...['front_x', 'rear_x'].flatMap((key) => {
        const circle = s('circle', { cx: w[key], cy: -w.radius, r: w.radius, class: 'wheel' });
        const hub = s('circle', { cx: w[key], cy: -w.radius, r: canvas.pixel() * 7, class: 'handle', stroke: '#d1242f' });
        hub.dataset.axle = key;
        circle.dataset.axle = key;
        return [circle, hub];
      }));
      WHEELS.forEach(([key]) => { if (document.activeElement !== inputs[key]) inputs[key].value = Number(model.wheels[key].toFixed(3)); });
      if (viewer) viewer.guides({ dims: model.align.dims, wheels: model.wheels });
    }
    async function saveWheels(previous) {
      try {
        model = { ...(await api(`models/${id}/wheels`, { method: 'PUT', json: model.wheels })), stamp: model.stamp };
      } catch (error) {
        model.wheels = previous;
        toast(error.message, true);
      }
      drawWheels();
    }
    canvas.onZoom(drawWheels);
    canvas.svg.addEventListener('pointerdown', (event) => {
      const key = event.target.dataset && event.target.dataset.axle;
      if (!key || event.button !== 0) return;
      const previous = { ...model.wheels };
      const offset = canvas.at(event)[0] - model.wheels[key];
      canvas.svg.setPointerCapture(event.pointerId);
      const move = (e) => {
        model.wheels = { ...model.wheels, [key]: Number((canvas.at(e)[0] - offset).toFixed(3)) };
        drawWheels();
      };
      const up = () => {
        canvas.svg.removeEventListener('pointermove', move);
        canvas.svg.removeEventListener('pointerup', up);
        saveWheels(previous);
      };
      canvas.svg.addEventListener('pointermove', move);
      canvas.svg.addEventListener('pointerup', up);
    });
    WHEELS.forEach(([key]) => inputs[key].addEventListener('change', () => {
      const previous = { ...model.wheels };
      model.wheels = { ...model.wheels, [key]: Number(inputs[key].value) };
      saveWheels(previous);
    }));

    const info = model.info;
    body.replaceChildren(
      h('div', { class: 'panel' }, h('h2', {}, 'Size and orientation'),
        h('p', { class: 'muted' }, 'Type the real measurements of the vehicle. If its nose points left in the side view below, tick the swap box. The kept half is mirrored to make the other one, so choose the half your photo showed.'),
        h('div', { class: 'form' },
          DIMS.map(([key, label]) => [h('span', {}, label), h('span', {}, dims[key])]),
          h('span', {}, 'Front and back are swapped'), h('span', {}, flip),
          h('span', {}, 'Half to keep'), h('span', {}, side),
          h('span', {}, 'Fit'), h('span', {}, fit)),
        h('p', {}, apply),
        h('div', { class: 'muted' }, `Now ${info.extents[0]} × ${info.extents[2]} × ${info.extents[1]} m (L × W × H); `
          + `straightened by ${info.yaw_degrees}° and ${info.shift_mm} mm.`)),
      h('div', { class: 'panel' }, h('h2', {}, 'Wheels'),
        h('p', { class: 'muted' }, 'Drag the red circles onto the wheels in the picture (right side view), or type the values.'),
        canvas.svg,
        h('div', { class: 'form' }, WHEELS.map(([key, label]) => [h('span', {}, label), h('span', {}, inputs[key])]))));
    drawWheels();
    requestAnimationFrame(drawWheels);
    showPrepared();
  }

  // ------------------------------------------------ outlines
  function outlinesTab() {
    editor = editor || outlineEditor(model, (spec) => { model.spec = spec; });
    body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Windows, lamps, bumpers and lines'), editor.root));
    requestAnimationFrame(editor.redraw);
    showPrepared();
  }

  // ------------------------------------------------ build and export
  function reportBlock(build) {
    const r = build.report;
    return h('div', {},
      h('div', {}, h('span', { class: `badge ${r.passed ? 'state-succeeded' : 'state-failed'}` }, r.passed ? 'checks passed' : 'checks failed'),
        ` ${r.triangles_total} triangles (target ${r.target}, limit ${r.limit}) · body ${r.triangles.body}, each wheel ${r.triangles.wheel_fl}`),
      h('div', { class: 'muted' }, `mirror mismatches ${r.mirror_mismatches} · stray glass ${r.stray_glass}`
        + Object.entries(r.coverage).map(([v, c]) => ` · ${v}: spill ${c.spill_percent} %, gap ${c.gap_percent} %`).join('')),
      r.failures.map((t) => h('div', { class: 'bad' }, t)),
      r.warnings.map((t) => h('div', { class: 'warn' }, t)));
  }

  function buildTab(chosen = null) {
    const paint = h('input', { type: 'color', value: settings.profile.paint });
    const target = h('input', { type: 'number', value: settings.profile.target_triangles, min: 800, max: settings.profile.triangle_limit, step: 100 });
    const build = chosen || model.builds[0] || null;
    const button = h('button', { class: 'primary', onclick: action(async () => {
      button.textContent = 'Building…';
      try {
        if (editor) await editor.flush();
        const made = await api(`models/${id}/build`, { method: 'POST', json: { paint: paint.value, target: Number(target.value) } });
        model = { ...(await api(`models/${id}`)), stamp: model.stamp };
        if (current()) buildTab(made);
      } finally { button.textContent = 'Build low-poly model'; }
    }) }, 'Build low-poly model');

    const name = h('input', { value: model.vehicle_name, maxlength: 120, size: 32 });
    const done = h('div', {});
    const send = async (extra) => {
      const result = await api(`builds/${build.id}/export`, { method: 'POST', json: { name: name.value, ...extra } });
      done.replaceChildren(h('p', {}, `Exported to ${result.folder}:`), h('ul', {}, result.files.map((f) => h('li', {}, f))));
    };
    const exportButton = h('button', { class: 'primary', onclick: action(async () => {
      const extra = {};
      if (!build.report.passed) {
        if (!confirm('This build did not pass its checks. Export it anyway?')) return;
        extra.allow_failed = true;
      }
      try {
        await send(extra);
      } catch (error) {
        if (!/already exported/.test(error.message) || !confirm(`${error.message}. Replace it?`)) throw error;
        await send({ ...extra, replace: true });
      }
    }) }, 'Export');

    body.replaceChildren(...[
      h('div', { class: 'panel row' }, h('label', {}, 'Paint', paint), h('label', {}, 'Triangle target', target), button,
        model.spec.shapes.length ? null : h('span', { class: 'warn' }, 'No outlines drawn: the model will be all paint.')),
      build ? h('div', { class: 'panel' }, h('h2', {}, `Build ${build.id}`),
        h('img', { class: 'preview', src: `/api/builds/${build.id}/preview.jpg`, alt: 'two views of the built model' }),
        reportBlock(build),
        h('div', { class: 'row' }, h('a', { href: `/api/builds/${build.id}/model.glb` }, 'Download GLB'),
          h('a', { href: `/api/builds/${build.id}/manifest.json`, target: '_blank' }, 'Build record')),
        h('div', { class: 'row' }, h('label', {}, 'Export name', name), exportButton),
        h('div', { class: 'muted' }, 'Writes the model, a preview, a provenance file, index.json and CREDITS.md to the export folder set in Settings.'),
        done) : null,
      model.builds.length > 1 ? h('div', { class: 'panel' }, h('h2', {}, 'Earlier builds'), h('table', {},
        model.builds.map((b) => h('tr', {}, h('td', {}, `#${b.id}`), h('td', {}, when(b.created_at)),
          h('td', {}, `${b.report.triangles_total} triangles, ${b.report.passed ? 'passed' : 'failed'}`),
          h('td', {}, h('button', { onclick: () => buildTab(b) }, 'Show')))))) : null,
    ].filter(Boolean));
    if (build) view3d(`/api/builds/${build.id}/model.glb`, `3D view: build ${build.id}`);
    else showPrepared();
  }

  function render() {
    const names = [['size', '1. Size and wheels'], ['outlines', '2. Outlines'], ['build', '3. Build and export']];
    tabs.replaceChildren(...names.map(([key, label]) => h('button', {
      class: key === tab ? 'on' : '',
      onclick: action(async () => {
        if (editor) await editor.flush();
        tab = key;
        render();
      }),
    }, label)));
    ({ size: sizeTab, outlines: outlinesTab, build: () => buildTab() })[tab]();
  }

  show(
    h('div', { class: 'row' }, h('h1', {}, `Game model: ${model.vehicle_name}`),
      h('a', { href: `#/vehicle/${model.vehicle_id}` }, 'vehicle'), h('a', { href: `#/job/${model.job_id}` }, 'shape job'),
      h('a', { href: `#/logs?file=jobs/model-${id}.log` }, 'log')),
    tabs, body, viewerPanel);
  render();
}
