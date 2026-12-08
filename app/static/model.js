// The game model page: size and wheels, outlines, detail brush, build and export.
import { h, api, action, toast, when, help, field, stepsNav, viewerTools } from './util.js';
import { s, stage } from './draw.js';
import { outlineEditor, elementsOf } from './outlines.js';

const DIMS = [['length', 'Length (m)'], ['width', 'Width without door mirrors (m)'], ['height', 'Height (m)'],
  ['wheel_radius', 'Wheel radius (m)'], ['wheel_width', 'Wheel width (m)']];
const DIM_TIPS = {
  length: 'Bumper to bumper.', width: 'The body only; door mirrors are not counted.', height: 'Ground to roof.',
  wheel_radius: 'Half the diameter of the tyre.', wheel_width: 'Width of the tyre.',
};
const TURNS = [[0, 'as it is'], [90, 'turn 90° (the side view shows the nose or tail)'], [180, 'turn 180° (the nose points left)'],
  [270, 'turn 270° (the other quarter turn)']];
const WHEELS = [['front_x', 'Front axle (m ahead of centre)'], ['rear_x', 'Rear axle (negative = behind)'],
  ['z', 'Wheel centre from the middle (m)'], ['radius', 'Radius (m)'], ['width', 'Width (m)']];
const WHEEL_TIPS = {
  front_x: 'Dragging the right circle changes this.', rear_x: 'Dragging the left circle changes this.',
  z: 'Sideways distance from the car\'s centre line to the middle of a tyre. Increase it if the wheels sit too deep in the body.',
  radius: 'Half the diameter of the tyre; the circles show it.', width: 'Width of the tyre.',
};
// the colour stops of the heat map, as in app/lowpoly/error.py
const HEAT = 'linear-gradient(to right, rgb(44,82,190), rgb(30,170,200), rgb(80,190,80), rgb(240,210,50), rgb(210,40,40))';

export async function modelPage(id, { show, onCleanup, current }) {
  let model = await api(`models/${id}`);
  const { settings } = await api('settings');
  if (!current()) return;
  model.stamp = Date.now();
  let tab = 'size';
  let editor = null;
  let viewer = null;
  let shownUrl = '';
  let heat = false;
  let savingSliders = Promise.resolve();
  let savingPaint = Promise.resolve();

  const viewerBox = h('div', { class: 'viewer' });
  const viewerTitle = h('h2', {}, '3D view');
  const legend = h('div', { class: 'legend' });
  legend.hidden = true;
  const viewerPanel = h('div', { class: 'panel' }, viewerTitle, viewerBox, legend, viewerTools(() => viewer, 'x'));
  const body = h('div', {});
  const tabs = h('div', {});
  const layout = h('div', {}, body, h('div', { class: 'sticky' }, viewerPanel));
  onCleanup(() => { if (viewer) viewer.dispose(); if (editor) editor.flush(); });

  const reload = async () => { model = { ...(await api(`models/${id}`)), stamp: model.stamp }; };

  async function ensureViewer() {
    if (!viewer) {
      const { createViewer } = await import('./viewer.js');
      if (!current()) return false;
      viewer = viewer || createViewer(viewerBox);
      viewer.display(viewerPanel.querySelector('.viewer-tools select').value);
    }
    return true;
  }

  async function view3d(url, title, { guides = false, flat = false, unlit = false, elements = false } = {}) {
    viewerTitle.textContent = title;
    if (!(await ensureViewer())) return;
    viewer.guides(guides ? { dims: model.align.dims, wheels: model.wheels } : null);
    viewer.elements(elements ? elementsOf(model.spec) : null, model.info.views);
    if (url === shownUrl) return;
    shownUrl = url;
    try {
      await viewer.load(url, { key: 'model', flat, fit: true, unlit });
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
    const turn = h('select', {}, TURNS.map(([value, label]) => h('option', { value }, label)));
    turn.value = ((model.align.turn || 0) + (model.align.front_flip ? 180 : 0)) % 360;
    const side = h('select', {}, h('option', { value: 1 }, 'right half'), h('option', { value: -1 }, 'left half'));
    side.value = model.align.side;
    const fit = h('select', {}, h('option', { value: 'box' }, 'stretch to all three sizes'), h('option', { value: 'length' }, 'keep proportions, match length'));
    fit.value = model.align.fit;

    const alignButton = (label, kind, choice) => {
      const button = h('button', { class: kind, onclick: action(async () => {
        button.textContent = 'Preparing the mesh (up to a minute)…';
        button.disabled = true;
        try {
          model = await api(`models/${id}/align`, { method: 'PUT', json: {
            dims: Object.fromEntries(DIMS.map(([key]) => [key, Number(dims[key].value)])),
            front_flip: false, turn: Number(turn.value), side: Number(side.value), fit: fit.value, ...choice } });
          model.stamp = Date.now();
          editor = null;
          render();
        } finally { button.textContent = label; button.disabled = false; }
      }) }, label);
      return button;
    };
    const apply = alignButton('Apply size and orientation', 'primary', {});
    const detect = alignButton('Detect orientation', '', { turn: 'auto', side: 'auto' });
    // a car is longer than it is wide; if not, it was prepared facing the wrong way
    const sideways = model.info.extents[2] > model.info.extents[0];
    // a sliver, or hardly any triangles: prepared before debris was removed from shape meshes
    const damaged = model.info.extents[2] < 0.15 * model.info.extents[0] || model.info.faces < 200;
    const wrong = sideways || damaged ? h('div', { class: 'panel' },
      h('p', { class: 'warn' }, damaged
        ? 'This mesh was prepared wrongly: most of the car is missing. Prepare it again.'
        : 'This mesh is turned sideways: it came out wider than it is long, so the pictures and wheel positions below are wrong.'),
      alignButton(damaged ? 'Prepare again' : 'Fix orientation', 'primary big', { turn: 'auto', side: 'auto', fit: 'length' })) : null;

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
      if (viewer && tab === 'size') viewer.guides({ dims: model.align.dims, wheels: model.wheels });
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
      ...(wrong ? [wrong] : []),
      h('div', { class: 'panel' }, h('h2', {}, 'Size and orientation'),
        h('p', { class: 'muted' }, 'Type the real measurements. The picture under "Wheels" must show the car from its side, nose to the right.'),
        h('div', { class: 'fields' },
          DIMS.map(([key, label]) => field(label, dims[key], DIM_TIPS[key])),
          field('Turn the mesh', turn, 'Seen from above. Use it if the side view shows the front or back of the car, or the nose points left.'),
          field('Half to keep', side, 'One half is mirrored to make the other. Choose the half your photo showed.'),
          field('Fit', fit, 'Keep proportions matches the length only; the width and height typed here are then not used. Stretch forces all three sizes and distorts the car if they do not fit its shape.')),
        h('div', { class: 'row actions' }, apply, detect),
        info.turn_from ? h('div', { class: 'muted' }, `Orientation was found from ${info.turn_from}. If the nose points left, turn it by another 180°.`) : null,
        h('div', { class: 'muted' }, `Now ${info.extents[0]} × ${info.extents[2]} × ${info.extents[1]} m (L × W × H); `
          + `straightened by ${info.yaw_degrees}° and ${info.shift_mm} mm.`)),
      h('div', { class: 'panel' }, h('h2', {}, 'Check the wheels'),
        h('p', {}, 'The build cuts the lumpy wheels off the generated mesh and puts four clean, round game wheels in their place. These two red circles tell it where.'),
        h('p', { class: 'muted' }, 'They are placed for you. If each circle covers a tyre, there is nothing to do. If not, drag it left or right onto the tyre (saved when you let go). Wrong size: change the radius below.'),
        canvas.svg,
        h('div', { class: 'fields' }, WHEELS.map(([key, label]) => field(label, inputs[key], WHEEL_TIPS[key])))),
      nextButton('outlines', 'Next: draw the outlines →'));
    drawWheels();
    requestAnimationFrame(drawWheels);
    showPrepared();
  }

  // ------------------------------------------------ outlines
  function outlinesTab() {
    editor = editor || outlineEditor(model, (spec) => {
      model.spec = spec;
      drawSteps();
      if (viewer && tab === 'outlines') viewer.elements(elementsOf(spec), model.info.views);
    });
    body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Windows, lamps, bumpers and lines'), editor.root),
      nextButton('detail', 'Next: paint where detail matters →'));
    requestAnimationFrame(editor.redraw);
    view3d(`/api/models/${id}/view.glb?s=${model.stamp}`, 'The elements on the car', { flat: true, elements: true });
  }

  // ------------------------------------------------ detail brush
  // A range with a box for the exact value; both stay in step and either can be used.
  const slider = (min, max, step, value, unit) => {
    const input = h('input', { type: 'range', min, max, step, value });
    const exact = h('input', { type: 'number', class: 'exact', min, max, step, value });
    input.addEventListener('input', () => { exact.value = Number(input.value); });
    exact.addEventListener('change', () => {
      input.value = exact.value === '' ? input.value : exact.value; // the range keeps it inside its limits
      exact.value = Number(input.value);
      input.dispatchEvent(new Event('change'));
    });
    return { input, root: h('span', { class: 'slider' }, input, exact, h('span', { class: 'unit' }, unit)) };
  };
  const brush = { mode: 'more', radius: null, strength: null };

  function detailTab() {
    brush.radius = brush.radius || slider(0.02, 0.5, 0.01, 0.12, 'm');
    brush.strength = brush.strength || slider(0.1, 1, 0.05, 1, '');
    const status = h('span', { class: 'muted' });
    const modes = h('span', { class: 'row' });
    const drawModes = () => modes.replaceChildren(...[['more', 'More detail', '#db3d14'], ['less', 'Less detail', '#1a61d9'], ['erase', 'Eraser', '#a8b0bd']]
      .map(([key, label, dot]) => h('button', { class: brush.mode === key ? 'on' : '', onclick: () => { brush.mode = key; drawModes(); } },
        h('span', { class: 'dot', style: `background:${dot}` }), label)));
    drawModes();
    let handle = null;
    const wipe = h('button', { onclick: () => { if (handle && confirm('Remove all painted detail of this model?')) handle.clear(); } }, 'Clear all');
    body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Where the triangles should go'),
      h('p', { class: 'muted' }, 'Paint on the 3D view below: left button paints, right button turns, wheel zooms. Both sides are painted together. '
        + 'The next build spends more triangles on red areas and fewer on blue ones; "Detail brush effect" in the build settings sets how much.'),
      h('div', { class: 'row' }, modes, wipe, status),
      h('div', { class: 'row' }, h('label', {}, 'Radius', brush.radius.root), h('label', {}, 'Strength', brush.strength.root)),
      model.painting_outdated ? h('div', { class: 'warn' }, 'Earlier painting belongs to another size or orientation and is not used.') : null),
      nextButton('build', 'Next: build the model →'));
    viewerTitle.textContent = 'Detail brush on the prepared mesh';
    shownUrl = '';
    (async () => {
      const data = await api(`models/${id}/paintmesh`);
      if (!(await ensureViewer()) || tab !== 'detail') return;
      viewer.guides(null);
      const count = (weights) => `${weights.filter((w) => w > 0).length} vertices more, ${weights.filter((w) => w < 0).length} less`;
      status.textContent = count(data.weights);
      handle = viewer.paint(data, {
        key: 'model',
        brush: () => ({ mode: brush.mode, radius: Number(brush.radius.input.value), strength: Number(brush.strength.input.value) }),
        changed: (weights) => {
          const snapshot = weights.map((w) => Math.round(w * 1000) / 1000);
          status.textContent = 'Saving…';
          savingPaint = savingPaint.then(async () => {
            try {
              await api(`models/${id}/weights`, { method: 'PUT', json: { half: data.half, weights: snapshot } });
              status.textContent = `Saved: ${count(snapshot)}`;
              model.painted_vertices = snapshot.filter((w) => w).length;
              model.painting_outdated = false;
              drawSteps();
            } catch (error) {
              status.textContent = 'Not saved.';
              toast(`Could not save the painting: ${error.message}`, true);
            }
          });
        },
      });
    })().catch((error) => toast(error.message, true));
  }

  // ------------------------------------------------ build and export
  function reportBlock(build) {
    const r = build.report;
    return h('div', {},
      h('div', {}, h('span', { class: `badge ${r.passed ? 'state-succeeded' : 'state-failed'}` }, r.passed ? 'checks passed' : 'checks failed'),
        ` ${r.triangles_total} triangles (target ${r.target}, limit ${r.limit}) · body ${r.triangles.body}, each wheel ${r.triangles.wheel_fl}`),
      h('div', { class: 'muted' }, `mirror mismatches ${r.mirror_mismatches} · stray glass ${r.stray_glass}`
        + Object.entries(r.coverage).map(([v, c]) => ` · ${v}: spill ${c.spill_percent} %, gap ${c.gap_percent} %`).join('')),
      r.error ? h('div', { class: 'muted' }, `distance to the prepared mesh: mean ${r.error.mean_mm} mm, max ${r.error.max_mm} mm `
        + `(model → mesh mean ${r.error.low_to_high.mean_mm}, mesh → model mean ${r.error.high_to_low.mean_mm}) · `
        + `${r.panels || 0} panels flattened · ${r.painted_vertices || 0} painted vertices used`) : null,
      r.failures.map((t) => h('div', { class: 'bad' }, t)),
      r.warnings.map((t) => h('div', { class: 'warn' }, t)));
  }

  function showBuild(build) {
    const map = heat && build.report.error;
    legend.hidden = !map;
    if (map) {
      const scale = build.report.error.scale_mm;
      legend.replaceChildren(
        h('div', { class: 'legend-bar', style: `background:${HEAT}` }),
        h('div', { class: 'legend-ticks' }, [0, 0.25, 0.5, 0.75, 1].map((t) => h('span', {}, `${+(t * scale).toFixed(1)}${t === 1 ? '+ mm' : ' mm'}`))),
        h('div', { class: 'muted' }, `Distance between the low-poly body and the prepared mesh, both directions. Mean ${build.report.error.mean_mm} mm, max ${build.report.error.max_mm} mm.`));
      view3d(`/api/builds/${build.id}/heat.glb`, `Error heat map: build ${build.id}`, { unlit: true });
    } else view3d(`/api/builds/${build.id}/model.glb`, `3D view: build ${build.id}`);
  }

  // The sliders save themselves; a build waits for that.
  function sliderPanel(refresh) {
    const note = h('span', { class: 'muted' });
    const groups = new Map();
    for (const p of model.build_params) {
      const control = slider(p.min, p.max, p.step, model.build_values[p.name], p.unit);
      control.input.addEventListener('change', () => {
        const value = Number(control.input.value);
        model.build_values[p.name] = value;
        note.textContent = 'Saving…';
        savingSliders = savingSliders.then(async () => {
          try {
            await api(`models/${id}/settings`, { method: 'PUT', json: { build: { [p.name]: value } } });
            note.textContent = 'Saved with this model.';
          } catch (error) {
            note.textContent = 'Not saved.';
            toast(error.message, true);
          }
        });
      });
      if (!groups.has(p.group)) groups.set(p.group, []);
      groups.get(p.group).push(h('span', {}, p.label, ' ', help(p.help)), h('span', {}, control.root,
        h('span', { class: 'muted default' }, `default ${model.build_defaults[p.name]}`)));
    }
    const reset = h('button', { onclick: action(async () => {
      await savingSliders;
      model = { ...(await api(`models/${id}/settings`, { method: 'PUT', json: { reset_build: true } })), stamp: model.stamp };
      refresh();
    }) }, 'Reset to defaults');
    const details = h('details', { class: 'panel' }, h('summary', {}, 'Build settings'),
      [...groups].map(([name, rows], i) => {
        const group = h('details', { class: 'group' }, h('summary', {}, name), h('div', { class: 'form wide' }, rows));
        group.open = sliderPanel.groups?.[name] ?? i === 0;
        group.addEventListener('toggle', () => { sliderPanel.groups = { ...sliderPanel.groups, [name]: group.open }; });
        return group;
      }),
      h('div', { class: 'row actions' }, reset, note));
    details.open = sliderPanel.open !== false;
    details.addEventListener('toggle', (event) => { if (event.target === details) sliderPanel.open = details.open; });
    return details;
  }

  function colourPanel() {
    const fallback = { paint: settings.profile.paint, roof: '#202226', trim: '#383a3e' };
    const names = { paint: 'Paint', roof: 'Second roof colour', trim: 'Trim and bumper colour' };
    const found = h('div', {});
    const inputs = {};
    const save = async (colours) => {
      model = { ...(await api(`models/${id}/settings`, { method: 'PUT', json: { colours } })), stamp: model.stamp };
    };
    const rows = Object.entries(names).map(([key, label]) => {
      const colour = h('input', { type: 'color', value: model.colours[key] || fallback[key] });
      const on = h('input', { type: 'checkbox', checked: key === 'paint' || Boolean(model.colours[key]) });
      on.disabled = key === 'paint';
      const store = action(async () => save({ [key]: on.checked ? colour.value : null }));
      colour.addEventListener('change', () => { on.checked = true; store(); });
      on.addEventListener('change', store);
      inputs[key] = { colour, on };
      return h('label', {}, key === 'paint' ? null : on, label, colour);
    });
    const use = async (colours) => {
      await save(colours);
      for (const [key, value] of Object.entries(colours)) {
        inputs[key].on.checked = key === 'paint' || Boolean(value);
        if (value) inputs[key].colour.value = value;
      }
      toast('Colour saved; the next build uses it.');
    };
    const detect = h('button', { onclick: action(async () => {
      found.replaceChildren(h('p', { class: 'muted' }, model.score ? 'Reading the colours from the photo…' : 'Fitting the camera first; this can take a minute…'));
      try {
        if (editor) await editor.flush();
        const result = await api(`models/${id}/colours/detect`, { method: 'POST', json: {} });
        const list = Object.keys(names).filter((key) => result[key]);
        found.replaceChildren(
          h('div', { class: 'muted' }, `From the photo (camera match IoU ${result.iou}):`),
          h('div', { class: 'row' }, list.map((key) => h('span', { class: 'swatch' },
            h('span', { class: 'chip', style: `background:${result[key]}` }), `${names[key]} ${result[key]}`,
            h('button', { onclick: action(() => use({ [key]: result[key] })) }, 'Use'))),
          h('button', { class: 'primary', onclick: action(() => use({ paint: result.paint, roof: result.roof, trim: result.trim })) }, 'Use all')),
          h('div', { class: 'muted' }, `${result.roof ? '' : 'No differently coloured roof found. '}${result.trim ? '' : 'No dark lower trim found. '}`
            + `${result.outlines_drawn ? '' : 'Draw the windows first for cleaner colours.'}`));
      } catch (error) {
        found.replaceChildren();
        throw error;
      }
    }) }, 'Take colours from the photo');
    return h('div', { class: 'panel' }, h('h2', {}, 'Colours ', help('Tick a box to give the roof or the trim its own colour. '
      + '"Take colours from the photo" only suggests; press Use to keep one.')), h('div', { class: 'row' }, rows), h('div', { class: 'row actions' }, detect), found);
  }

  function changedSettings(build) {
    const names = Object.fromEntries(model.build_params.map((p) => [p.name, p.label]));
    return Object.entries(names).filter(([key]) => build.options[key] !== undefined && build.options[key] !== model.build_defaults[key])
      .map(([key, label]) => `${label} ${build.options[key]}`).join(' · ') || 'defaults';
  }

  function compareTable(chosen) {
    return h('div', { class: 'panel' }, h('h2', {}, 'Compare builds'), h('table', {},
      h('tr', {}, ['Build', 'Preview', 'Triangles', 'Error mean / max', 'Settings that differ from the defaults', ''].map((t) => h('th', {}, t))),
      model.builds.map((b) => h('tr', { class: chosen && b.id === chosen.id ? 'chosen' : '' },
        h('td', {}, `#${b.id}`, h('div', { class: 'muted' }, when(b.created_at)), b.options.variation ? h('span', { class: 'badge' }, 'variation') : null),
        h('td', {}, h('img', { class: 'thumb', src: `/api/builds/${b.id}/preview.jpg`, alt: '', loading: 'lazy' })),
        h('td', {}, `${b.report.triangles_total}`, h('div', { class: b.report.passed ? 'muted' : 'bad' }, b.report.passed ? 'passed' : 'failed')),
        h('td', {}, b.report.error ? `${b.report.error.mean_mm} / ${b.report.error.max_mm} mm` : '–'),
        h('td', { class: 'muted' }, changedSettings(b)),
        h('td', {}, h('div', { class: 'row' },
          h('button', { onclick: () => buildTab(b) }, 'Show'),
          h('button', { title: 'Put the settings of this build into the sliders', onclick: action(async () => {
            const values = Object.fromEntries(model.build_params.filter((p) => b.options[p.name] !== undefined).map((p) => [p.name, b.options[p.name]]));
            model = { ...(await api(`models/${id}/settings`, { method: 'PUT', json: { build: values } })), stamp: model.stamp };
            buildTab(b);
          }) }, 'Use settings')))))));
  }

  function buildTab(chosen = null) {
    drawSteps();
    const build = chosen || model.builds[0] || null;
    const amount = h('input', { type: 'number', value: settings.vary_build, min: 0, max: 0.5, step: 0.05 });
    const run = (button, label, extra) => action(async () => {
      button.textContent = 'Building…';
      try {
        if (editor) await editor.flush();
        await savingSliders;
        await savingPaint;
        const made = await api(`models/${id}/build`, { method: 'POST', json: extra() });
        await reload();
        if (current() && tab === 'build') buildTab(made);
      } finally { button.textContent = label; }
    });
    const button = h('button', { class: 'primary' }, 'Build low-poly model');
    button.addEventListener('click', run(button, 'Build low-poly model', () => ({})));
    const vary = h('button', { title: 'Build again with the settings moved a little; every build is kept' }, 'Build variation');
    vary.addEventListener('click', run(vary, 'Build variation', () => ({ variation: { amount: Number(amount.value) } })));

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

    const map = h('input', { type: 'checkbox', checked: heat });
    map.addEventListener('change', () => { heat = map.checked; showBuild(build); });

    button.classList.add('big');
    body.replaceChildren(...[
      h('div', { class: 'panel row' }, button, vary, h('label', {}, '±', amount), help('Build variation moves the surface settings by up to this share.'),
        model.painted_vertices ? h('span', { class: 'muted' }, `uses ${model.painted_vertices} painted vertices`) : null,
        model.spec.shapes.length ? null : h('span', { class: 'warn' }, 'No outlines drawn: the model will be all paint.')),
      colourPanel(),
      sliderPanel(() => buildTab(build)),
      build ? h('div', { class: 'panel' }, h('h2', {}, `Build ${build.id}`),
        h('img', { class: 'preview', src: `/api/builds/${build.id}/preview.jpg`, alt: 'two views of the built model' }),
        reportBlock(build),
        build.report.error ? h('label', {}, map, 'error heat map in the 3D view (instead of the colours)') : null,
        h('div', { class: 'row' }, h('a', { href: `/api/builds/${build.id}/model.glb` }, 'Download GLB'),
          h('a', { href: `/api/builds/${build.id}/manifest.json`, target: '_blank' }, 'Build record')),
        h('div', { class: 'row' }, h('label', {}, 'Export name', name), exportButton),
        h('div', { class: 'muted' }, 'Writes the model, a preview, a provenance file, index.json and CREDITS.md to the export folder set in Settings.'),
        done) : null,
      model.builds.length > 1 ? compareTable(build) : null,
    ].filter(Boolean));
    if (build) showBuild(build);
    else showPrepared();
  }

  const go = action(async (key) => {
    if (editor) await editor.flush();
    await savingPaint;
    tab = key;
    render();
    window.scrollTo(0, 0);
  });
  function nextButton(key, label) {
    return h('div', { class: 'row next' }, h('button', { class: 'primary', onclick: () => go(key) }, label));
  }

  function render() {
    drawSteps();
    // size and build: controls beside the 3D view; outlines and brush need the whole width
    layout.className = tab === 'size' || tab === 'build' ? 'split' : `stacked ${tab}`;
    legend.hidden = true;
    ({ size: sizeTab, outlines: outlinesTab, detail: detailTab, build: () => buildTab() })[tab]();
  }

  function drawSteps() {
    const count = model.spec.shapes.length;
    tabs.replaceChildren(stepsNav([
      { key: 'size', label: 'Size and wheels', note: `${model.align.dims.length} m long` },
      { key: 'outlines', label: 'Outlines', note: count ? `${count} shape(s)` : 'none yet', done: count > 0 },
      { key: 'detail', label: 'Detail brush', note: model.painted_vertices ? 'painted' : 'optional', done: model.painted_vertices > 0 },
      { key: 'build', label: 'Build and export', note: model.builds.length ? `${model.builds.length} build(s)` : 'not built', done: model.builds.length > 0 },
    ], tab, go));
  }

  show(
    h('div', { class: 'row page-head' }, h('a', { class: 'back', href: `#/vehicle/${model.vehicle_id}` }, '← vehicle'),
      h('h1', {}, `Game model: ${model.vehicle_name}`),
      h('a', { class: 'push', href: `#/job/${model.job_id}` }, 'shape job'),
      h('a', { href: `#/logs?file=jobs/model-${id}.log` }, 'log')),
    tabs, layout);
  render();
}
