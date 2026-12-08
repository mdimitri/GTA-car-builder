// The game model page: size and wheels, outlines, then build and export with the detail brush.
import { h, api, action, toast, when, help, field, stepsNav, viewerTools, erase } from './util.js';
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

export async function modelPage(id, { show, onCleanup, current }) {
  let model = await api(`models/${id}`);
  const { settings } = await api('settings');
  if (!current()) return;
  model.stamp = Date.now();
  let tab = 'size';
  let editor = null;
  let viewer = null;
  let shownUrl = '';
  let brushing = false; // painting detail on the prepared mesh, in the build step
  let brushRound = 0;   // the newest brush panel; answers for an older one are dropped
  let correcting = false; // moving parts on the low-poly model, in the build step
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
  const layout = h('div', {}, body, h('div', { class: 'sticky' }, viewerPanel));
  onCleanup(() => { if (viewer) viewer.dispose(); if (editor) editor.flush(); });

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
    const below = h('input', { type: 'checkbox' });
    const find = h('button', { onclick: action(async () => {
      model = { ...(await api(`models/${id}/wheels/fit`, { method: 'POST', json: {} })), stamp: model.stamp };
      drawWheels();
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
      nextButton('outlines', 'Next: draw the outlines →'));
    drawWheels();
    requestAnimationFrame(drawWheels);
    showPrepared();
  }

  // ------------------------------------------------ outlines
  function getEditor() {
    editor = editor || outlineEditor(model, (spec) => {
      model.spec = spec;
      drawSteps();
      if (viewer && tab === 'outlines') viewer.elements(elementsOf(spec), model.info.views);
    });
    return editor;
  }

  function outlinesTab() {
    getEditor();
    body.replaceChildren(h('div', { class: 'panel' }, h('h2', {}, 'Windows, lamps, bumpers and lines'), editor.root),
      nextButton('build', 'Next: build the model →'));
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

  // Painting inside the build step: paint, rebuild, look at the error, paint again.
  function showBrush(panel) {
    const round = ++brushRound;
    const mine = () => round === brushRound && brushing && tab === 'build' && current();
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

    const latest = model.builds[0];
    const rebuild = h('button', { class: 'primary big' }, 'Rebuild low-poly model');
    rebuild.addEventListener('click', action(async () => {
      rebuild.textContent = 'Building…';
      rebuild.disabled = true;
      try {
        if (editor) await editor.flush();
        await savingSliders;
        await savingPaint;
        await api(`models/${id}/build`, { method: 'POST', json: {} });
        await reload();
        if (mine()) buildTab(); // still painting: the error map is now that of the new build
      } finally { rebuild.textContent = 'Rebuild low-poly model'; rebuild.disabled = false; }
    }));
    // look at the result without leaving the brush
    let result = false;
    const look = h('button', {}, 'Look at the low-poly result');
    look.addEventListener('click', action(async () => {
      result = !result;
      look.textContent = result ? 'Back to painting' : 'Look at the low-poly result';
      if (result) {
        await savingPaint;
        handle = null;
        surfaceChanged = () => showBuild(latest);
        showBuild(latest);
      } else buildTab();
    }));
    look.disabled = !latest;

    panel.replaceChildren(
      h('div', { class: 'row actions' }, rebuild, look,
        h('button', { onclick: action(async () => { await savingPaint; brushing = false; buildTab(); }) }, 'Done')),
      h('div', { class: 'muted' }, latest ? `Build ${latest.id}: ${latest.report.triangles_total} triangles`
        + (latest.report.error ? `, mean error ${latest.report.error.mean_mm} mm, max ${latest.report.error.max_mm} mm` : '') : 'Not built yet.'),
      h('p', { class: 'muted' }, 'Paint on the 3D view: left button paints, right button turns, wheel zooms. Both sides are painted together. '
        + 'The next build spends more triangles on red areas and fewer on blue ones; "Detail brush effect" in the build settings sets how much.'),
      h('div', { class: 'row' }, modes, wipe, status),
      h('div', { class: 'row' }, h('label', {}, 'Radius', brush.radius.root), h('label', {}, 'Strength', brush.strength.root)),
      latest
        ? h('div', { class: 'row' }, h('label', {}, showError, 'show the error heat map'), suggest, undoSuggestion,
          help('Shows where the low-poly model strays from the detailed mesh (the same as Surface: error heat map under the 3D view). Paint those places yourself, or let the button do it and correct the result.'))
        : h('div', { class: 'muted' }, 'Rebuild once to get an error heat map that shows where detail is missing.'),
      errorLegend, errorNote,
      ...(model.painting_outdated ? [h('div', { class: 'warn' }, 'Earlier painting belongs to another size or orientation and is not used.')] : []));
    legend.hidden = true;
    viewerTitle.textContent = 'Detail brush on the prepared mesh';
    shownUrl = '';
    (async () => {
      await savingPaint;
      const data = await api(`models/${id}/paintmesh`);
      if (!(await ensureViewer()) || !mine() || result) return;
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
      refreshError();
    })().catch((error) => toast(error.message, true));
  }

  function brushPanel() {
    const panel = h('div', {});
    if (brushing) showBrush(panel);
    else {
      panel.append(h('div', { class: 'row' },
        h('button', { class: 'primary', onclick: () => { brushing = true; correcting = false; buildTab(); } }, 'Paint detail'),
        h('span', { class: 'muted' }, model.painted_vertices ? `${model.painted_vertices} vertices painted` : 'nothing painted'),
        help('Paint where the next build should spend more or fewer triangles, rebuild, check the error and paint again.')));
    }
    return h('div', { class: 'panel' }, h('h2', {}, 'Detail brush'), panel);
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
        h('span', { class: 'muted default' }, `default ${flag ? (model.build_defaults[p.name] ? 'on' : 'off') : model.build_defaults[p.name]}`)));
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

  function deleteBuild(build, label = 'Delete this build') {
    return h('button', { class: 'quiet danger', onclick: action(async () => {
      if (!await erase(`builds/${build.id}`, `Delete build #${build.id}?`)) return;
      await reload();
      buildTab();
    }) }, label);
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
          }) }, 'Use settings'),
          deleteBuild(b, 'Delete')))))));
  }

  // ------------------------------------------------ correcting parts on the low-poly model
  function stopCorrecting() {
    if (stopWatching) stopWatching();
    stopWatching = null;
    if (viewer) viewer.partsEditor(null);
  }

  async function showCorrecting(build, panel) {
    const parts = getEditor();
    await view3d(`/api/builds/${build.id}/model.glb`, `Parts on build ${build.id}: click one, then drag its points`,
      { flat: true, elements: true, plain: true });
    if (!viewer || tab !== 'build' || !correcting) return;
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
    const rebuild = h('button', { class: 'primary' }, 'Rebuild with these parts');
    rebuild.addEventListener('click', action(async () => {
      rebuild.textContent = 'Building…';
      try {
        await parts.flush();
        await savingSliders;
        await savingPaint;
        await api(`models/${id}/build`, { method: 'POST', json: {} });
        await reload();
        correcting = false;
        if (current() && tab === 'build') buildTab(model.builds[0]);
      } finally { rebuild.textContent = 'Rebuild with these parts'; }
    }));
    panel.replaceChildren(
      h('div', { class: 'row actions' },
        model.segmentation_missing
          ? h('button', { class: 'primary', onclick: action(() => parts.findParts(false)) }, 'Find parts automatically')
          : h('button', { class: 'primary', onclick: action(() => parts.findParts(true)) }, 'Segment this car and find parts'),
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
      h('div', { class: 'row actions' }, rebuild,
        h('button', { onclick: action(async () => { await parts.flush(); correcting = false; buildTab(build); }) }, 'Done')));
    if (stopWatching) stopWatching();
    stopWatching = parts.watch(update);
    update();
  }

  function correctPanel(build) {
    const panel = h('div', {});
    const start = h('button', { class: 'primary', onclick: () => { correcting = true; brushing = false; buildTab(build); } }, 'Find and correct parts on this model');
    if (correcting) showCorrecting(build, panel).catch((error) => toast(error.message, true));
    else panel.append(h('div', { class: 'row' }, start, help('Shows the windows, lamps and other parts on the low-poly car. Find them automatically, drag their points, then rebuild.')));
    return h('div', { class: 'panel' }, h('h2', {}, 'Parts'), panel);
  }

  function buildTab(chosen = null) {
    stopCorrecting();
    drawSteps();
    brushRound += 1;
    surfaceChanged = () => {};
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

    button.classList.add('big');
    layout.className = brushing || (correcting && build) ? 'split correcting' : 'split';
    body.replaceChildren(...(brushing ? [brushPanel()] : correcting && build ? [correctPanel(build)] : [
      h('div', { class: 'panel row' }, button, vary, h('label', {}, '±', amount), help('Build variation moves the surface settings by up to this share.'),
        model.painted_vertices ? h('span', { class: 'muted' }, `uses ${model.painted_vertices} painted vertices`) : null,
        model.spec.shapes.length ? null : h('span', { class: 'warn' }, 'No outlines drawn: the model will be all paint.')),
      brushPanel(),
      build ? correctPanel(build) : null,
      colourPanel(),
      sliderPanel(() => buildTab(build)),
      build ? h('div', { class: 'panel' }, h('h2', {}, `Build ${build.id}`),
        h('div', { class: 'row' }, deleteBuild(build),
          model.builds.length > 1 ? h('button', { class: 'quiet danger', onclick: action(async () => {
            if (!await erase(`models/${id}/builds`, `Delete every build of this game model (${model.builds.length} shown)?`)) return;
            await reload();
            buildTab();
          }) }, 'Delete all builds') : null),
        h('img', { class: 'preview', src: `/api/builds/${build.id}/preview.jpg`, alt: 'two views of the built model' }),
        build.report.game ? null : h('div', { class: 'warn' }, 'Made before builds followed the game’s file layout: the game cannot read it. Build again.'),
        reportBlock(build),
        build.report.error ? h('div', { class: 'muted' }, 'To see the error on the model, choose Surface: error heat map under the 3D view.') : null,
        h('div', { class: 'row' }, h('a', { href: `/api/builds/${build.id}/model.glb` }, 'Download GLB'),
          h('a', { href: `/api/builds/${build.id}/manifest.json`, target: '_blank' }, 'Build record')),
        h('div', { class: 'row' }, h('label', {}, 'Export name', name), exportButton),
        h('div', { class: 'muted' }, 'Writes the model, a preview, a provenance file, index.json and CREDITS.md to the export folder set in Settings.'),
        done) : null,
      model.builds.length > 1 ? compareTable(build) : null,
    ].filter(Boolean)));
    if (brushing) return; // the brush draws its own mesh
    if (!build) showPrepared();
    else if (!correcting) {
      surfaceChanged = () => showBuild(build);
      showBuild(build);
    }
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
    stopCorrecting();
    if (tab !== 'build') { correcting = false; brushing = false; brushRound += 1; }
    surfaceChanged = () => {};
    drawSteps();
    // size and build: controls beside the 3D view; outlines need the whole width
    layout.className = tab === 'size' || tab === 'build' ? 'split' : `stacked ${tab}`;
    legend.hidden = true;
    ({ size: sizeTab, outlines: outlinesTab, build: () => buildTab() })[tab]();
  }

  function drawSteps() {
    const count = model.spec.shapes.length;
    tabs.replaceChildren(stepsNav([
      { key: 'size', label: 'Size and wheels', note: `${model.align.dims.length} m long` },
      { key: 'outlines', label: 'Outlines', note: count ? `${count} shape(s)` : 'none yet', done: count > 0 },
      { key: 'build', label: 'Build and export', note: model.builds.length ? `${model.builds.length} build(s)` : 'not built', done: model.builds.length > 0 },
    ], tab, go));
  }

  show(
    h('div', { class: 'row page-head' }, h('a', { class: 'back', href: `#/vehicle/${model.vehicle_id}` }, '← vehicle'),
      h('h1', {}, `Game model: ${model.vehicle_name}`),
      h('a', { class: 'push', href: `#/job/${model.job_id}` }, 'shape job'),
      h('a', { href: `#/logs?file=jobs/model-${id}.log` }, 'log'),
      h('button', { class: 'quiet danger', 'data-tip': 'Size, wheels, outlines, painting and builds. The shape mesh stays.', onclick: action(async () => {
        if (await erase(`models/${id}`, 'Delete this game model with its outlines, painted detail and builds? The shape mesh is kept.')) {
          location.hash = `#/vehicle/${model.vehicle_id}`;
        }
      }) }, 'Delete game model')),
    tabs, layout);
  render();
}
