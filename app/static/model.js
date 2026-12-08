// The game model page, steps 3 to 6: size and wheels, mark parts, build and refine, colours and export.
import { h, api, action, toast, when, help, field, workflowNav, guide, viewerTools, erase } from './util.js';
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
// the wheel values in the order and groups they are shown
const WHEEL_GROUPS = [
  ['Front wheels', [['front_x', 'Position (m ahead of centre)'], ['front_y', 'Hub height (m)'], ['radius', 'Radius (m)']]],
  ['Rear wheels', [['rear_x', 'Position (negative = behind)'], ['rear_y', 'Hub height (m)'], ['rear_radius', 'Radius (m)']]],
  ['Both', [['z', 'Wheel centre from the middle (m)'], ['width', 'Tyre width (m)']]],
  ['What gets cut off the body', [['cut_scale', 'Opening size (x radius)'], ['cut_depth', 'Cut depth inward (m)']]],
];
const WHEELS = WHEEL_GROUPS.flatMap(([, items]) => items);
const WHEEL_TIPS = {
  front_x: 'Dragging the front circle sideways changes this.', rear_x: 'Dragging the rear circle sideways changes this.',
  front_y: 'Height of the wheel centre above the ground. Drag the circle up or down. Normally equal to the radius.',
  rear_y: 'Height of the wheel centre above the ground. Drag the circle up or down. Normally equal to the radius.',
  radius: 'Half the diameter of the tyre. Drag the square on the circle.', rear_radius: 'Half the diameter of the tyre. Drag the square on the circle.',
  z: "Sideways distance from the car's centre line to the middle of a tyre. Increase it if the wheels sit too deep in the body.",
  width: 'Width of the tyre.',
  cut_scale: 'Size of the opening cut into the body, as a multiple of the radius. Raise it if bits of the old tyre remain; lower it if the cut eats into the wing.',
  cut_depth: 'How far past the inner side of the tyre the cut reaches. Raise it if old wheel parts remain inside.',
};
// the colour stops of the heat map, as in app/lowpoly/error.py
const HEAT = 'linear-gradient(to right, rgb(44,82,190), rgb(30,170,200), rgb(80,190,80), rgb(240,210,50), rgb(210,40,40))';
const STEPS = ['size', 'parts', 'build', 'export'];
// what one can do to a build in "Build and refine"
const WORK = [['check', 'Check the result', 'Look at the newest build and its error heat map, change build settings and compare builds.'],
  ['parts', 'Fix parts on the car', 'Move windows, lamps and other parts on the low-poly car, or segment it and find them again.'],
  ['paint', 'Paint detail', 'Paint where the next build should spend more or fewer triangles.']];
const lastStep = new Map(); // model id -> the step last looked at

export async function modelPage(id, { show, onCleanup, current, step }) {
  let model = await api(`models/${id}`);
  const { settings } = await api('settings');
  if (!current()) return;
  model.stamp = Date.now();
  // open where the work is: the step asked for or last seen, else as far as this model has come
  let tab = STEPS.includes(step) ? step : (lastStep.get(id) || (model.builds.length ? 'build' : (model.spec.shapes.length ? 'parts' : 'size')));
  let editor = null;
  let viewer = null;
  let shownUrl = '';
  let work = 'check';   // in "Build and refine": 'check', 'parts' or 'paint'
  let round = 0;        // the newest drawing of the page body; late answers for an older one are dropped
  let chosenId = null;  // the build looked at and exported; null is the newest
  let building = false;
  let exported = false;
  let exportButton = null;
  let nextParts = null; // redraws the button at the foot of "Mark parts"
  let stopWatching = null;
  let savingSliders = Promise.resolve();
  let savingPaint = Promise.resolve();

  const viewerBox = h('div', { class: 'viewer' });
  const viewerTitle = h('h2', {}, '3D view');
  const legend = h('div', { class: 'legend' });
  legend.hidden = true;
  let surfaceChanged = () => {};
  const tools = viewerTools(() => viewer, 'x', { onSurface: () => surfaceChanged() });
  const viewerPanel = h('div', { class: 'panel' }, viewerTitle, viewerBox, legend, tools);
  const body = h('div', {});
  const tabs = h('div', {});
  const guideBox = h('div', {});
  const bar = h('div', { class: 'panel build-bar' });
  bar.hidden = true;
  const watchBar = new ResizeObserver(() => document.body.style.setProperty('--bar-height', `${bar.offsetHeight}px`));
  watchBar.observe(bar);
  const layout = h('div', {}, body, h('div', { class: 'sticky' }, viewerPanel));
  onCleanup(() => { watchBar.disconnect(); if (viewer) viewer.dispose(); if (editor) editor.flush(); });

  const reload = async () => { model = { ...(await api(`models/${id}`)), stamp: model.stamp }; };

  async function ensureViewer() {
    if (!viewer) {
      const { createViewer } = await import('./viewer.js');
      if (!current()) return false;
      viewer = viewer || createViewer(viewerBox);
      viewerPanel.querySelector('.viewer-tools').apply(viewer);
    }
    return true;
  }

  async function view3d(url, title, { guides = false, flat = false, unlit = false, elements = false, plain = false } = {}) {
    viewerTitle.textContent = title;
    if (!(await ensureViewer())) return;
    viewer.guides(guides ? { dims: model.align.dims, wheels: model.wheels } : null);
    viewer.elements(elements ? elementsOf(model.spec) : null, model.info.views);
    if (`${url}${plain}` === shownUrl) return;
    shownUrl = `${url}${plain}`;
    try {
      await viewer.load(url, { key: 'model', flat, fit: true, unlit, plain });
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
    const apply = alignButton('Apply size and orientation', '', {});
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
    const below = h('input', { type: 'checkbox' });
    const find = h('button', { onclick: action(async () => {
      model = { ...(await api(`models/${id}/wheels/fit`, { method: 'POST', json: {} })), stamp: model.stamp };
      drawWheels();
      drawSteps();
    }) }, 'Find wheels automatically');

    // what is cut away around one hub, drawn dashed (round, or straight down below the hub)
    const cutPath = (x, y, reach, below) => (below
      ? `M${x - reach} 0L${x - reach} ${-y}A${reach} ${reach} 0 0 1 ${x + reach} ${-y}L${x + reach} 0`
      : `M${x - reach} ${-y}A${reach} ${reach} 0 1 1 ${x + reach} ${-y}A${reach} ${reach} 0 1 1 ${x - reach} ${-y}`);
    const ENDS = [['front_x', 'front_y', 'radius'], ['rear_x', 'rear_y', 'rear_radius']];

    function drawWheels() {
      const w = model.wheels;
      const px = canvas.pixel();
      canvas.layer.replaceChildren(...ENDS.flatMap(([kx, ky, kr], end) => {
        const x = w[kx];
        const y = w[ky];
        const r = w[kr];
        const opening = s('path', { d: cutPath(x, y, r * w.cut_scale, w.cut_below), class: 'cut-line' });
        const circle = s('circle', { cx: x, cy: -y, r, class: 'wheel' });
        const hub = s('circle', { cx: x, cy: -y, r: px * 6, class: 'handle', stroke: '#d1242f' });
        const grip = s('rect', { x: x + r * 0.707 - px * 7, y: -y - r * 0.707 - px * 7, width: px * 14, height: px * 14, class: 'handle grip', stroke: '#d1242f' });
        circle.dataset.axle = end;
        hub.dataset.axle = end;
        grip.dataset.size = end;
        return [opening, circle, hub, grip];
      }));
      WHEELS.forEach(([key]) => { if (document.activeElement !== inputs[key]) inputs[key].value = Number(Number(w[key]).toFixed(3)); });
      below.checked = Boolean(w.cut_below);
      if (viewer && tab === 'size') viewer.guides({ dims: model.align.dims, wheels: w });
    }
    async function saveWheels(previous) {
      try {
        model = { ...(await api(`models/${id}/wheels`, { method: 'PUT', json: model.wheels })), stamp: model.stamp };
        drawSteps();
      } catch (error) {
        model.wheels = previous;
        toast(error.message, true);
      }
      drawWheels();
    }
    canvas.onZoom(drawWheels);
    canvas.svg.addEventListener('pointerdown', (event) => {
      const data = event.target.dataset || {};
      const end = data.axle ?? data.size;
      if (end === undefined || event.button !== 0) return;
      const [kx, ky, kr] = ENDS[Number(end)];
      const previous = { ...model.wheels };
      const [u0, v0] = canvas.at(event);
      canvas.svg.setPointerCapture(event.pointerId);
      const round = (value) => Number(value.toFixed(3));
      const move = (e) => {
        const [u, v] = canvas.at(e);
        if (data.size !== undefined) { // the square: the radius is the distance from the hub
          model.wheels = { ...model.wheels, [kr]: round(Math.max(0.1, Math.hypot(u - previous[kx], v - previous[ky]))) };
        } else {
          model.wheels = { ...model.wheels, [kx]: round(previous[kx] + u - u0), [ky]: round(Math.max(0.05, previous[ky] + v - v0)) };
        }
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
    below.addEventListener('change', () => {
      const previous = { ...model.wheels };
      model.wheels = { ...model.wheels, cut_below: below.checked ? 1 : 0 };
      saveWheels(previous);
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
        h('p', { class: 'muted' }, 'Drag a circle to move it (sideways and up or down), drag its square to change the radius. The dashed line, and the red areas on the 3D view, are what gets cut off. Saved when you let go.'),
        canvas.svg,
        h('div', { class: 'row actions' }, find, h('label', {}, below, 'also cut everything straight below the hubs'),
          help('Use it if scraps of tyre or mud flaps stay hanging under the opening.')),
        WHEEL_GROUPS.map(([title, items]) => h('div', {}, h('h3', {}, title),
          h('div', { class: 'fields' }, items.map(([key, label]) => field(label, inputs[key], WHEEL_TIPS[key])))))),
      nextButton('parts', 'Next: mark the parts →', !wrong));
    // changed sizes do nothing until applied, so then "Apply" is the thing to press
    const nextOn = body.querySelector('.row.next button');
    [...Object.values(dims), turn, side, fit].forEach((control) => control.addEventListener('input', () => {
      apply.classList.add('primary');
      nextOn.classList.remove('primary');
    }));
    drawWheels();
    requestAnimationFrame(drawWheels);
    showPrepared();
  }

  // ------------------------------------------------ outlines
  function getEditor() {
    editor = editor || outlineEditor(model, (spec) => {
      model.spec = spec;
      drawSteps();
      if (viewer && tab === 'parts') viewer.elements(elementsOf(spec), model.info.views);
      if (tab === 'parts') {
        drawGuide();
        nextParts?.();
      }
      refreshChanges();
    });
    return editor;
  }

  function partsTab() {
    getEditor();
    const foot = h('div', {});
    nextParts = () => foot.replaceChildren(model.spec.shapes.length
      ? nextButton('build', 'Next: build the model →')
      : nextButton('build', 'Skip: build without parts (all paint) →', false));
    nextParts();
    body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Windows, lamps, bumpers and lines'), editor.root), foot);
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

  // Painting inside "Build and refine": paint, rebuild (in the bar above), look at the error, paint again.
  function showBrush(panel) {
    const drawnIn = round;
    const mine = () => drawnIn === round && work === 'paint' && tab === 'build' && current();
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
    // ---- the error of the newest build, as a guide for the brush (Surface: error heat map)
    let errors = null;
    let beforeSuggestion = null;
    const errorNote = h('div', { class: 'muted' });
    const errorLegend = h('div', {});
    const showError = h('input', { type: 'checkbox', checked: tools.surface() === 'error' && model.builds.length > 0 });
    const latest = model.builds[0];
    const loadErrors = async () => {
      errors = errors || await api(`models/${id}/errormap`);
      return errors;
    };
    const drawError = () => {
      if (!handle || !mine()) return;
      handle.heat(showError.checked ? errors : null);
      errorLegend.replaceChildren(...(showError.checked && errors ? [
        h('div', { class: 'legend-bar', style: `background:${HEAT}` }),
        h('div', { class: 'legend-ticks' }, [0, 0.25, 0.5, 0.75, 1].map((t) => h('span', {}, `${+(t * errors.scale_mm).toFixed(1)}${t === 1 ? '+ mm' : ' mm'}`))),
        h('div', { class: 'muted' }, `How far build ${errors.build} is from the detailed mesh. Grey is cut away for the wheels or flattened under the car. Purple: painted "more detail"; white: "less".`),
      ] : []));
    };
    const refreshError = action(async () => {
      try {
        if (showError.checked) await loadErrors();
      } catch (error) {
        showError.checked = false;
        throw error;
      }
      drawError();
    });
    showError.addEventListener('change', () => {
      tools.setSurface(showError.checked ? 'error' : 'original');
      refreshError();
    });
    surfaceChanged = () => {
      showError.checked = tools.surface() === 'error' && model.builds.length > 0;
      refreshError();
    };
    const undoSuggestion = h('button', { onclick: () => { handle.set(beforeSuggestion); undoSuggestion.hidden = true; } }, 'Undo the suggestion');
    undoSuggestion.hidden = true;
    const suggest = h('button', { onclick: action(async () => {
      if (!handle) return;
      const data = await loadErrors();
      showError.checked = true;
      tools.setSurface('error');
      // "more" from the worst third upwards, full from the worst 3 %; areas painted "less" are left alone
      const sorted = data.mm.filter((mm) => mm >= 0).sort((a, b) => a - b);
      const at = (share) => sorted[Math.min(sorted.length - 1, Math.floor(share * sorted.length))];
      const low = at(0.7);
      const high = Math.max(at(0.97), low + 1);
      beforeSuggestion = handle.weights();
      let count = 0;
      const next = beforeSuggestion.map((w, i) => {
        const wanted = Math.max(0, Math.min(1, (data.mm[i] - low) / (high - low)));
        if (w < 0 || wanted <= w || wanted < 0.05) return w;
        count += 1;
        return wanted;
      });
      handle.set(next);
      drawError();
      undoSuggestion.hidden = false;
      errorNote.textContent = `Painted "more detail" on ${count} vertices that are more than ${low.toFixed(1)} mm off. Rebuild to see the effect.`;
    }) }, 'Paint where the error is high');

    panel.replaceChildren(
      h('p', { class: 'muted' }, 'Paint on the 3D view: left button paints, right button turns, wheel zooms. Both sides are painted together. '
        + 'The next build spends more triangles on red areas and fewer on blue ones; "Detail brush effect" in the build settings '
        + '(under Check the result) sets how much.'),
      h('div', { class: 'row' }, modes, wipe, status),
      h('div', { class: 'row' }, h('label', {}, 'Radius', brush.radius.root), h('label', {}, 'Strength', brush.strength.root)),
      latest
        ? h('div', { class: 'row actions' }, h('label', {}, showError, 'show the error heat map'), suggest, undoSuggestion,
          help('Shows where the low-poly model strays from the detailed mesh (the same as Surface: error heat map under the 3D view). Paint those places yourself, or let the button do it and correct the result.'))
        : h('div', { class: 'muted' }, 'Build once to get an error heat map that shows where detail is missing.'),
      errorLegend, errorNote,
      ...(model.painting_outdated ? [h('div', { class: 'warn' }, 'Earlier painting belongs to another size or orientation and is not used.')] : []));
    legend.hidden = true;
    viewerTitle.textContent = 'Detail brush on the prepared mesh';
    shownUrl = '';
    (async () => {
      await savingPaint;
      const data = await api(`models/${id}/paintmesh`);
      if (!(await ensureViewer()) || !mine()) return;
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
              await refreshChanges();
            } catch (error) {
              status.textContent = 'Not saved.';
              toast(`Could not save the painting: ${error.message}`, true);
            }
          });
        },
      });
      refreshError();
    })().catch((error) => toast(error.message, true));
  }

  // ------------------------------------------------ build and refine, colours and export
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
    const map = tools.surface() === 'error' && build.report.error;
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
      const flag = p.kind === 'flag';
      const box = flag ? h('input', { type: 'checkbox', checked: Boolean(model.build_values[p.name]) }) : null;
      const control = flag ? { root: box, input: box } : slider(p.min, p.max, p.step, model.build_values[p.name], p.unit);
      control.input.addEventListener('change', () => {
        const value = flag ? Number(control.input.checked) : Number(control.input.value);
        model.build_values[p.name] = value;
        note.textContent = 'Saving…';
        savingSliders = savingSliders.then(async () => {
          try {
            const saved = await api(`models/${id}/settings`, { method: 'PUT', json: { build: { [p.name]: value } } });
            note.textContent = 'Saved with this model.';
            model.changes = saved.changes;
            drawBar();
            drawSteps();
          } catch (error) {
            note.textContent = 'Not saved.';
            toast(error.message, true);
          }
        });
      });
      if (!groups.has(p.group)) groups.set(p.group, []);
      groups.get(p.group).push(h('span', {}, p.label, ' ', help(p.help)), h('span', {}, control.root,
        h('span', { class: 'muted default' }, `default ${flag ? (model.build_defaults[p.name] ? 'on' : 'off') : model.build_defaults[p.name]}`)));
    }
    const reset = h('button', { onclick: action(async () => {
      await savingSliders;
      model = { ...(await api(`models/${id}/settings`, { method: 'PUT', json: { reset_build: true } })), stamp: model.stamp };
      drawBar();
      drawSteps();
      refresh();
    }) }, 'Reset to defaults');
    const details = h('details', { class: 'panel' }, h('summary', {}, 'Build settings (optional)'),
      [...groups].map(([name, rows], i) => {
        const group = h('details', { class: 'group' }, h('summary', {}, name), h('div', { class: 'form wide' }, rows));
        group.open = sliderPanel.groups?.[name] ?? i === 0;
        group.addEventListener('toggle', () => { sliderPanel.groups = { ...sliderPanel.groups, [name]: group.open }; });
        return group;
      }),
      h('div', { class: 'row actions' }, reset, note));
    details.open = sliderPanel.open === true;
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
      drawBar();
      drawSteps();
      drawGuide();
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
      toast('Colour saved; rebuild to put it on the model.');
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
          h('button', { onclick: action(() => use({ paint: result.paint, roof: result.roof, trim: result.trim })) }, 'Use all')),
          h('div', { class: 'muted' }, `${result.roof ? '' : 'No differently coloured roof found. '}${result.trim ? '' : 'No dark lower trim found. '}`
            + `${result.outlines_drawn ? '' : 'Mark the windows first (step 4) for cleaner colours.'}`));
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

  const chosenBuild = () => model.builds.find((b) => b.id === chosenId) || model.builds[0] || null;

  function deleteBuild(build, label = 'Delete this build') {
    return h('button', { class: 'quiet danger', onclick: action(async () => {
      if (!await erase(`builds/${build.id}`, `Delete build #${build.id}?`)) return;
      await reload();
      chosenId = null;
      render();
    }) }, label);
  }

  function showInCheck(build) {
    chosenId = build.id;
    work = 'check';
    render();
  }

  function compareTable(chosen) {
    return h('table', {},
      h('tr', {}, ['Build', 'Preview', 'Triangles', 'Error mean / max', 'Settings that differ from the defaults', ''].map((t) => h('th', {}, t))),
      model.builds.map((b) => h('tr', { class: chosen && b.id === chosen.id ? 'chosen' : '' },
        h('td', {}, `#${b.id}`, h('div', { class: 'muted' }, when(b.created_at)), b.options.variation ? h('span', { class: 'badge' }, 'variation') : null),
        h('td', {}, h('img', { class: 'thumb', src: `/api/builds/${b.id}/preview.jpg`, alt: '', loading: 'lazy' })),
        h('td', {}, `${b.report.triangles_total}`, h('div', { class: b.report.passed ? 'muted' : 'bad' }, b.report.passed ? 'passed' : 'failed')),
        h('td', {}, b.report.error ? `${b.report.error.mean_mm} / ${b.report.error.max_mm} mm` : '–'),
        h('td', { class: 'muted' }, changedSettings(b)),
        h('td', {}, h('div', { class: 'row' },
          h('button', { 'data-tip': 'Look at this build; it is also the one "Colours and export" offers', onclick: () => showInCheck(b) }, 'Show'),
          h('button', { 'data-tip': 'Put the settings of this build into the sliders', onclick: action(async () => {
            const values = Object.fromEntries(model.build_params.filter((p) => b.options[p.name] !== undefined).map((p) => [p.name, b.options[p.name]]));
            model = { ...(await api(`models/${id}/settings`, { method: 'PUT', json: { build: values } })), stamp: model.stamp };
            showInCheck(b);
          }) }, 'Use settings'),
          deleteBuild(b, 'Delete'))))));
  }

  // ------------------------------------------------ the one build button, and what the newest build lacks
  async function runBuild(extra = {}) {
    if (building) return;
    building = true;
    drawBar();
    try {
      if (editor) await editor.flush();
      await savingSliders;
      await savingPaint;
      const made = await api(`models/${id}/build`, { method: 'POST', json: extra });
      await reload();
      chosenId = made.id;
      exported = false;
      if (work === 'parts') work = 'check'; // look at what the corrected parts gave
      building = false;
      if (current() && (tab === 'build' || tab === 'export')) render();
      else if (current()) drawSteps();
    } finally {
      building = false;
      if (current()) drawBar();
    }
  }

  async function refreshChanges() {
    try {
      model.changes = (await api(`models/${id}/changes`)).changes;
    } catch (error) {
      console.warn(error);
      return;
    }
    if (!current()) return;
    drawBar();
    drawSteps();
    if (tab === 'build' || tab === 'export') drawGuide();
  }

  // Steps 5 and 6 share this bar: the same button in the same place builds and rebuilds.
  function drawBar() {
    bar.hidden = tab !== 'build' && tab !== 'export';
    if (bar.hidden) return;
    const latest = model.builds[0];
    const stale = latest ? model.changes : [];
    const needed = !latest || stale.length > 0;
    const button = h('button', { class: `big${needed ? ' primary' : ''}`, disabled: building,
      'data-tip': 'Makes a new low-poly model from the size, wheels, parts, painted detail, settings and colours as they are now. Every build is kept.',
      onclick: action(() => runBuild()) }, building ? 'Building…' : (latest ? 'Rebuild low-poly model' : 'Build low-poly model'));
    const state = h('div', { class: 'state' },
      h('div', {}, latest ? `Newest: build ${latest.id}, ${latest.report.triangles_total} triangles, checks ${latest.report.passed ? 'passed' : 'failed'}`
        + (latest.report.error ? `, mean error ${latest.report.error.mean_mm} mm` : '') : 'Not built yet.'),
      latest ? h('div', { class: stale.length ? 'warn' : 'muted' }, stale.length
        ? `Changed since that build: ${stale.join(', ')}. Rebuild to see it.` : 'It includes all your changes; no rebuild needed.') : null,
      model.spec.shapes.length ? null : h('div', { class: 'warn' }, 'No parts marked (step 4): the model will be all paint.'),
      model.painted_vertices ? h('div', { class: 'muted' }, `A build uses ${model.painted_vertices} painted vertices.`) : null);
    const modes = h('div', { class: 'row segmented modes' }, WORK.map(([key, label, tipText]) => h('button', {
      class: key === work ? 'on' : '', 'aria-pressed': String(key === work), 'data-tip': tipText,
      disabled: key === 'parts' && !latest,
      onclick: action(async () => {
        await savingPaint;
        if (editor) await editor.flush();
        work = key;
        if (key !== 'check') chosenId = null; // parts and painting work on the newest build
        render();
      }),
    }, label)), h('span', { class: 'muted' }, 'Repeat: check, fix parts or paint, rebuild.'));
    const onward = tab === 'build' && !needed && work === 'check'
      ? h('button', { class: 'primary', onclick: () => go('export') }, 'Next: colours and export →') : null;
    bar.replaceChildren(h('div', { class: 'row' }, button, state, onward), ...(tab === 'build' ? [modes] : []));
    exportButton?.classList.toggle('primary', !needed);
  }

  // ------------------------------------------------ correcting parts on the low-poly model
  function stopCorrecting() {
    if (stopWatching) stopWatching();
    stopWatching = null;
    if (viewer) viewer.partsEditor(null);
  }

  async function showCorrecting(build, panel) {
    const drawnIn = round;
    const mine = () => drawnIn === round && work === 'parts' && tab === 'build' && current();
    const parts = getEditor();
    await view3d(`/api/builds/${build.id}/model.glb`, `Parts on build ${build.id}: click one, then drag its points`,
      { flat: true, elements: true, plain: true });
    if (!viewer || !mine()) return;
    const on3d = viewer.partsEditor({
      select: parts.select, begin: parts.begin, move: parts.move, end: parts.end, insert: parts.insert,
      remove: parts.remove, undo: parts.undo, redo: parts.redo,
    });

    const summary = h('div', {});
    const chosen = h('div', {});
    const list = h('select', {});
    list.addEventListener('change', () => parts.select(Number(list.value)));
    let shown = '';
    let painted = '';
    const triangles = h('span', { class: 'muted' });
    const coloured = h('input', { type: 'checkbox', checked: true });
    const update = () => {
      const { shapes, selected, corner, busy, problems } = parts.state();
      const moving = parts.moving(selected);
      on3d.set({ shapes, selected, corner, busy, moving });
      const now = JSON.stringify([shapes, coloured.checked, selected, moving]);
      if (now !== painted) {
        painted = now;
        viewer.elements(elementsOf({ shapes }, coloured.checked, moving), model.info.views);
        const tally = on3d.tally();
        triangles.textContent = !tally ? '' : `About ${tally.count} triangles of this build on the side shown`
          + (tally.added || tally.removed ? ` (${tally.added} added, ${tally.removed} removed since you chose it).` : '.');
      }
      const text = JSON.stringify([selected, busy, problems, moving, shapes.map((s2) => [s2.kind, s2.view, s2.group, s2.source, s2.confidence])]);
      if (text === shown) return; // not on every move of a point: that would eat clicks
      shown = text;
      const open = shapes.map((s2, i) => i).filter((i) => shapes[i].source);
      const guesses = open.filter((i) => shapes[i].source === 'typical');
      summary.replaceChildren(
        h('div', { class: 'row tight' },
          h('span', {}, busy ? 'Finding parts…' : `${shapes.length} parts, ${open.length} to check (${guesses.length} guessed).`),
          open.length ? h('button', { class: 'small', onclick: () => parts.accept(open) }, 'Accept all') : null,
          guesses.length ? h('button', { class: 'small', onclick: () => parts.drop(guesses) }, 'Remove the guesses') : null),
        ...problems.map((p) => h('div', { class: 'warn' }, p)));
      list.replaceChildren(h('option', { value: -1 }, 'choose a part…'),
        ...shapes.map((s2, i) => h('option', { value: i }, `${i + 1}. ${parts.describe(i)}`)));
      list.value = selected;
      chosen.replaceChildren(...(shapes[selected] ? [
        h('div', { class: 'row tight' }, h('b', {}, parts.describe(selected)),
          shapes[selected].source ? h('button', { class: 'small', onclick: () => parts.accept([selected]) }, 'Looks right') : null,
          h('button', { class: 'small', onclick: () => parts.remove() }, 'Remove'), triangles),
        parts.groupBar()].filter(Boolean) : []));
    };

    coloured.addEventListener('change', () => update());
    const snap = h('input', { type: 'checkbox', checked: true });
    snap.addEventListener('change', () => on3d.snap(snap.checked));
    panel.replaceChildren(
      h('div', { class: 'row' },
        model.segmentation_missing
          ? h('button', { onclick: action(() => parts.findParts(false)) }, 'Find parts automatically')
          : h('button', { 'data-tip': 'Runs the part finder and also segments the newest build. It uses the graphics card and takes a few minutes the first time for each build.',
            onclick: action(() => parts.findParts(true)) }, 'Segment this car and find parts'),
        model.segmentation_missing ? help(`Segmentation of the low-poly triangles is not installed (${model.segmentation_missing}); run setup.ps1 -Parts.`)
          : h('button', { onclick: action(() => parts.findParts(false)) }, 'Find without segmenting'),
        h('button', { onclick: parts.undo }, 'Undo'), h('button', { onclick: parts.redo }, 'Redo')),
      parts.tuningPanel(!model.segmentation_missing),
      summary,
      h('div', { class: 'row' }, h('label', {}, 'Part', list), h('label', {}, snap, 'snap to the corners of the mesh'),
        h('label', {}, coloured, 'a colour for each kind of part')),
      chosen,
      h('ul', { class: 'muted' },
        h('li', {}, 'Click a part on the car (or choose it above), then drag a white point; drag inside it to move all of it.'),
        h('li', {}, 'Drag a pink square to make it larger or smaller: the triangles inside the outline belong to it.'),
        h('li', {}, 'Its triangles are edged in pink; as you change it, newly taken ones turn green and given-up ones red.'),
        h('li', {}, 'A lamp made of several pieces: "Add element to this part" or "Join with another"; they then move together.'),
        h('li', {}, 'Double-click near an edge to add a point; Delete removes the point or the part; hold Alt to place freely.'),
        h('li', {}, 'Drag anywhere else to turn the car. Changes are saved by themselves; rebuild to cut them into the model.'),
        h('li', {}, 'What should be where comes from the detailed mesh and the photo; segmentation then fits it to the low-poly triangles.')),
      h('p', { class: 'muted' }, 'These are the same parts as in step 4. Press "Rebuild low-poly model" above to cut the changes into the model.'));
    if (stopWatching) stopWatching();
    stopWatching = parts.watch(update);
    update();
  }

  // ------------------------------------------------ step 5: build and refine
  function checkPanels(build) {
    const amount = h('input', { type: 'number', value: settings.vary_build, min: 0, max: 0.5, step: 0.05 });
    const vary = h('button', { 'data-tip': 'Build again with the settings moved a little; every build is kept',
      onclick: action(() => runBuild({ variation: { amount: Number(amount.value) } })) }, 'Build variation');
    let heat = null;
    if (build) {
      if (build.report.error) {
        heat = h('input', { type: 'checkbox', checked: tools.surface() === 'error' });
        heat.addEventListener('change', () => { tools.setSurface(heat.checked ? 'error' : 'original'); showBuild(build); });
      }
      surfaceChanged = () => {
        if (heat) heat.checked = tools.surface() === 'error';
        showBuild(build);
      };
    }
    return [
      build ? h('div', { class: 'panel' },
        h('h2', {}, `Build ${build.id}`, build.id === model.builds[0].id ? '' : ` (older; the newest is ${model.builds[0].id})`),
        heat ? h('div', { class: 'row' }, h('label', {}, heat, 'show the error heat map'),
          help('Colours the car by how far it strays from the detailed mesh. The same as Surface: error heat map under the 3D view.')) : null,
        h('img', { class: 'preview', src: `/api/builds/${build.id}/preview.jpg`, alt: 'two views of the built model' }),
        build.report.game ? null : h('div', { class: 'warn' }, 'Made before builds followed the game’s file layout: the game cannot read it. Build again.'),
        reportBlock(build),
        h('div', { class: 'row actions' }, deleteBuild(build),
          model.builds.length > 1 ? h('button', { class: 'quiet danger', onclick: action(async () => {
            if (!await erase(`models/${id}/builds`, `Delete every build of this game model (${model.builds.length} shown)?`)) return;
            await reload();
            chosenId = null;
            render();
          }) }, 'Delete all builds') : null))
        : h('div', { class: 'panel' }, h('p', { class: 'muted' }, 'The result appears here after the first build. '
          + 'You may paint detail before it, but it is easier afterwards, with the error heat map.')),
      sliderPanel(() => render()),
      h('div', { class: 'panel' }, h('h2', {}, 'Variations and earlier builds'),
        h('div', { class: 'row' }, vary, h('label', {}, '±', amount), help('Build variation moves the surface settings by up to this share.')),
        model.builds.length > 1 ? compareTable(build) : null),
    ];
  }

  function buildTab() {
    const build = chosenBuild();
    if (work === 'parts' && !build) work = 'check';
    layout.className = work === 'check' ? 'split' : 'split correcting';
    if (work === 'paint') {
      const inner = h('div', {});
      body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Detail brush'), inner));
      showBrush(inner); // draws its own mesh
    } else if (work === 'parts') {
      const inner = h('div', {});
      body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Parts on the low-poly car'), inner));
      showCorrecting(model.builds[0], inner).catch((error) => toast(error.message, true));
    } else {
      body.replaceChildren(...checkPanels(build).filter(Boolean));
      if (build) showBuild(build);
      else showPrepared();
    }
  }

  // ------------------------------------------------ step 6: colours and export
  function exportTab() {
    const build = chosenBuild();
    layout.className = 'split';
    if (!build) {
      body.replaceChildren(colourPanel(), h('div', { class: 'panel' }, h('h2', {}, 'Export'),
        h('p', { class: 'muted' }, 'Nothing to export yet: press "Build low-poly model" above.')));
      showPrepared();
      return;
    }
    const which = h('select', {}, model.builds.map((b, i) => h('option', { value: b.id },
      `build ${b.id}${i ? '' : ' (newest)'} · ${b.report.triangles_total} triangles · ${b.report.passed ? 'passed' : 'failed'}`)));
    which.value = build.id;
    which.addEventListener('change', () => { chosenId = Number(which.value); render(); });
    const name = h('input', { value: model.vehicle_name, maxlength: 120, size: 32 });
    const done = h('div', {});
    const send = async (extra) => {
      const result = await api(`builds/${build.id}/export`, { method: 'POST', json: { name: name.value, ...extra } });
      done.replaceChildren(h('p', {}, `Exported to ${result.folder}:`), h('ul', {}, result.files.map((f) => h('li', {}, f))));
      exported = true;
      drawSteps();
    };
    exportButton = h('button', { class: `big${model.changes.length ? '' : ' primary'}`, onclick: action(async () => {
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
    body.replaceChildren(colourPanel(), h('div', { class: 'panel' }, h('h2', {}, 'Export'),
      h('div', { class: 'row' }, h('label', {}, 'Build', which),
        help('The newest build is the usual choice. Changed colours and other changes are in a build only after rebuilding.')),
      h('img', { class: 'preview', src: `/api/builds/${build.id}/preview.jpg`, alt: 'two views of the built model' }),
      build.report.game ? null : h('div', { class: 'warn' }, 'Made before builds followed the game’s file layout: the game cannot read it. Build again.'),
      reportBlock(build),
      h('div', { class: 'row actions' }, h('a', { href: `/api/builds/${build.id}/model.glb` }, 'Download GLB'),
        h('a', { href: `/api/builds/${build.id}/manifest.json`, target: '_blank' }, 'Build record')),
      h('div', { class: 'row actions' }, h('label', {}, 'Export name', name), exportButton),
      h('div', { class: 'muted' }, 'Writes the model, a preview, a provenance file, index.json and CREDITS.md to the export folder set in Settings.'),
      done));
    surfaceChanged = () => showBuild(build);
    showBuild(build);
  }

  // ------------------------------------------------ steps
  const go = action(async (key) => {
    if (editor) await editor.flush();
    await savingPaint;
    if (key === 'photos' || key === 'shape') {
      location.hash = `#/vehicle/${model.vehicle_id}?step=${key}`;
      return;
    }
    tab = key;
    render();
    window.scrollTo(0, 0);
  });
  function nextButton(key, label, main = true) {
    return h('div', { class: 'row next' }, h('button', { class: main ? 'primary' : '', onclick: () => go(key) }, label));
  }

  function drawGuide() {
    const open = model.spec.shapes.filter((shape) => shape.source).length;
    const latest = model.builds[0];
    let text;
    if (tab === 'size') {
      text = {
        purpose: 'The car gets its real size, and you show where the build puts its clean wheels.',
        next: 'Type the measurements and press Apply if you changed them. Check that the side view shows the car from the side, nose to the right, and that the red circles sit on the tyres.',
        done: 'size, direction and wheel circles are right.',
      };
    } else if (tab === 'parts') {
      let next = 'Add or move anything still missing, then go on to build.';
      if (!model.spec.shapes.length) next = 'Press "Find parts automatically", or place them yourself with the Add and Draw buttons.';
      else if (open) next = `Check the ${open} proposal(s) in all three views: move them, press "Looks right", or remove them.`;
      text = {
        optional: true,
        purpose: 'Say where windows, lamps, plates, bumpers and trim are. Without them the whole car is paint.',
        next,
        done: 'the parts you care about are marked. Segmenting needs a built car, so it comes in step 5 under "Fix parts on the car".',
      };
    } else if (tab === 'build') {
      let next = 'Turn the car and look at the error heat map. Wrong windows or lamps: "Fix parts on the car". Shape lost somewhere: "Paint detail". Happy: go on to export.';
      if (!latest) next = 'Press "Build low-poly model" below.';
      else if (work === 'parts') next = 'Click a part on the car and drag its points, or segment and find parts again. Then press Rebuild.';
      else if (work === 'paint') next = 'Paint "more detail" where the error is high (or let the button suggest it). Then press Rebuild.';
      else if (model.changes.length) next = 'Press "Rebuild low-poly model" below to see your changes.';
      text = {
        purpose: 'Make the low-poly car, then improve it as often as you like. Fixing parts and painting detail are optional.',
        next,
        done: 'the newest build includes all your changes, passes its checks and looks right to you.',
      };
    } else {
      let next = 'Pick other colours if you like (that needs a rebuild), then press Export.';
      if (!latest) next = 'Press "Build low-poly model" below first.';
      else if (model.changes.length) next = 'Press "Rebuild low-poly model" so that the model includes your changes, then Export.';
      text = {
        purpose: 'Choose the colours and write the finished model to the export folder.',
        next,
        done: 'the export lists its files. Changing colours is optional.',
      };
    }
    guideBox.replaceChildren(guide(tab, text));
  }

  function render() {
    if (!current()) return; // a late answer after the page was left
    stopCorrecting();
    round += 1;
    if (tab !== 'build') work = 'check';
    surfaceChanged = () => {};
    exportButton = null;
    nextParts = null;
    lastStep.set(id, tab);
    history.replaceState(null, '', `#/model/${id}?step=${tab}`);
    drawSteps();
    drawGuide();
    drawBar();
    legend.hidden = true;
    // outlines need the whole width; the other steps have their controls beside the 3D view
    layout.className = tab === 'parts' ? 'stacked' : 'split';
    ({ size: sizeTab, parts: partsTab, build: buildTab, export: exportTab })[tab]();
  }

  function drawSteps() {
    const count = model.spec.shapes.length;
    const open = model.spec.shapes.filter((shape) => shape.source).length;
    const latest = model.builds[0];
    const stale = Boolean(latest && model.changes.length);
    tabs.replaceChildren(workflowNav({
      photos: { note: 'on the vehicle page', done: true },
      shape: { note: `mesh #${model.job_id}`, done: true },
      size: { note: `${model.align.dims.length} m long`, done: Boolean(latest) },
      parts: { note: count ? `${count} shape(s)${open ? `, ${open} to check` : ''}` : 'optional, none yet', done: count > 0 && !open },
      build: { note: latest ? (stale ? 'rebuild needed' : `build ${latest.id} up to date`) : 'not built', done: Boolean(latest) && !stale },
      export: { note: exported && !stale ? 'exported' : 'finish here', done: exported && !stale },
    }, tab, go));
  }

  show(
    h('div', { class: 'row page-head' }, h('a', { class: 'back', href: `#/vehicle/${model.vehicle_id}` }, '← vehicle'),
      h('h1', {}, `Game model: ${model.vehicle_name}`),
      h('a', { class: 'push', href: `#/job/${model.job_id}` }, 'shape job'),
      h('a', { href: `#/align/${model.job_id}`, 'data-tip': 'Set the camera of the photo by hand; finding parts, orientation and photo colours use it' }, 'align camera'),
      h('a', { href: `#/logs?file=jobs/model-${id}.log` }, 'log'),
      h('button', { class: 'quiet danger', 'data-tip': 'Size, wheels, outlines, painting and builds. The shape mesh stays.', onclick: action(async () => {
        if (await erase(`models/${id}`, 'Delete this game model with its outlines, painted detail and builds? The shape mesh is kept.')) {
          location.hash = `#/vehicle/${model.vehicle_id}`;
        }
      }) }, 'Delete game model')),
    tabs, guideBox, bar, layout);
  render();
}
