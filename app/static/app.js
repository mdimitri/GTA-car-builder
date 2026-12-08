import { h, api, action, toast, safeLink, when, report, help, field, workflowNav, guide, viewerTools, erase } from './util.js';
import { openEditor } from './editor.js';
import { modelPage } from './model.js';
import { startStatus } from './status.js';

const main = document.getElementById('main');
const IMAGE = /\.(jpe?g|png|webp|bmp|tiff?|gif)$/i;
let cleanup = [];          // run when the page changes
let generation = 0;        // lets late async work notice it is stale
const search = { q: '', next: {}, items: [], picked: new Set(), more: false, skipped: 0 };
const vary = { steps: null, guidance: null }; // ranges of "Vary"; null uses the Settings values
const DECODERS = { standard: 'Standard', flashvdm: 'FlashVDM' };

const show = (...children) => main.replaceChildren(...children.flat().filter(Boolean));

function poll(fn, ms = 2000) {
  const mine = generation;
  let timer = null;
  const tick = async () => {
    try { await fn(); } catch (error) { console.warn(error); report(`background refresh: ${error.message}`, { stack: error.stack }); }
    if (mine === generation) timer = setTimeout(tick, ms);
  };
  timer = setTimeout(tick, ms);
  cleanup.push(() => clearTimeout(timer));
}

// ---------------------------------------------------------------- shared pieces

function licenceLine(item) {
  return h('div', {},
    item.licence
      ? h('span', { class: 'badge' }, item.licence)
      : h('span', { class: 'badge bad' }, 'Licence unknown'),
    ' ',
    item.author ? `by ${item.author}` : h('span', { class: 'warn' }, 'author unknown'));
}

function jobStatus(job) {
  return h('div', {},
    h('span', { class: `badge state-${job.state}` }, job.state),
    job.state === 'running' ? [' ', job.stage || '', ' ', job.progress != null
      ? [h('progress', { max: 100, value: job.progress }), ` ${job.progress}%`] : '',
    job.started_at ? ` · ${Math.max(0, Math.round(Date.now() / 1000 - job.started_at))} s` : ''] : '',
    job.preview ? h('div', { class: 'muted' }, `live preview: ${job.preview.label}`) : null,
    job.state === 'failed' ? h('div', { class: 'bad' }, `${job.error_class}: ${job.error}`) : null,
    job.state === 'queued' && job.error ? h('div', { class: 'warn' }, `${job.error} It will run again.`) : null);
}

const summary = (job) => `seed ${job.params.seed} · ${job.params.steps} steps · guidance ${job.params.guidance ?? 5}`
  + ` · grid ${job.params.octree} · ${DECODERS[job.params.decoder || 'standard']}`
  + (job.params.variation ? ` · variation of #${job.params.variation.of_job}` : '');

function scoreCell(job, refresh) {
  if (job.state !== 'succeeded') return '';
  const score = job.score;
  const run = h('button', { onclick: action(async () => {
    run.textContent = 'Fitting the camera…';
    try {
      await api(`jobs/${job.id}/score`, { method: 'POST', json: {} });
      await refresh();
    } finally { run.textContent = score ? 'Score again' : 'Fit camera and score'; }
  }) }, score ? 'Score again' : 'Fit camera and score');
  if (!score) return h('div', {}, h('div', { class: 'muted' }, 'not scored yet'), run);
  return h('div', {},
    h('div', {}, job.best ? h('span', { class: 'badge state-succeeded' }, 'best') : null, job.best ? ' ' : '', h('b', {}, `score ${score.total}`)),
    h('div', { class: 'muted' }, `silhouette IoU ${score.iou} · mirror ${score.mirror_mm} mm · wheels ${score.wheel_mm} mm`),
    score.iou < 0.9 ? h('div', { class: 'warn' }, 'Poor match with the photo. Press "Score again"; if it stays low, open the picture below and check the cutout and the shape.') : null,
    h('a', { href: `/api/jobs/${job.id}/overlay.jpg?s=${score.overlay.slice(0, 8)}`, target: '_blank', title: 'The photo with the fitted silhouette' },
      h('img', { class: 'overlay-thumb', src: `/api/jobs/${job.id}/overlay.jpg?s=${score.overlay.slice(0, 8)}`, alt: 'photo with the fitted silhouette' })),
    h('div', { class: 'row' }, run, h('a', { href: `#/align/${job.id}`, title: 'Rotate the mesh and set the field of view over the see-through photo' }, 'Align by hand…')));
}

// main: this is the mesh the page recommends going on with, so its button is the highlighted one.
function jobButtons(job, refresh, view, existing = null, main = true) {
  const post = (path, json) => action(async () => { await api(path, { method: 'POST', json }); await refresh(); });
  return h('div', { class: 'row actions' },
    job.state === 'succeeded' ? h('button', { class: main ? 'primary' : '', onclick: action(async () => {
      if (!existing) toast('Preparing the mesh; this takes about 20 seconds the first time.');
      const model = existing || await api('models', { method: 'POST', json: { job_id: job.id } });
      location.hash = `#/model/${model.id}`;
    }) }, existing ? 'Open game model →' : 'Make game model →') : null,
    job.state === 'succeeded' && view ? h('button', { onclick: () => view(job) }, 'View 3D') : null,
    ['queued', 'running'].includes(job.state) ? h('button', { onclick: post(`jobs/${job.id}/cancel`) }, 'Cancel') : null,
    ['failed', 'cancelled'].includes(job.state) ? h('button', { onclick: post(`jobs/${job.id}/retry`) }, 'Retry') : null,
    h('button', { 'data-tip': 'Same settings, new random seed', onclick: post('jobs', { cutout_id: job.cutout_id,
      steps: job.params.steps, octree: job.params.octree, guidance: job.params.guidance, decoder: job.params.decoder,
      random_seed: true }) }, 'Re-roll seed'),
    h('button', { 'data-tip': 'New seed, with steps and guidance moved a little', onclick: action(async () => {
      const json = {};
      if (vary.steps !== null) json.steps_range = vary.steps;
      if (vary.guidance !== null) json.guidance_range = vary.guidance;
      const made = await api(`jobs/${job.id}/vary`, { method: 'POST', json });
      toast(`Queued job ${made.id}: ${made.params.steps} steps, guidance ${made.params.guidance}.`);
      await refresh();
    }) }, 'Vary'),
    h('a', { href: `#/job/${job.id}` }, 'details'),
    h('a', { href: `#/logs?file=jobs/job-${job.id}.log` }, 'log'),
    ['queued', 'running'].includes(job.state) ? null : h('button', { class: 'quiet danger push', onclick: action(async () => {
      const what = job.state === 'succeeded' ? `mesh #${job.id}, with its game model and builds if it has any` : `job #${job.id}`;
      if (!await erase(`jobs/${job.id}`, `Delete ${what}?`)) return;
      if (location.hash.startsWith('#/job/')) location.hash = `#/vehicle/${job.vehicle_id}`;
      else route();
    }) }, 'Delete'));
}

/** Delete several jobs one after another; queued and running ones are never in the list. */
async function eraseJobs(jobs, question) {
  if (!jobs.length) { toast('Nothing to delete.'); return; }
  if (!confirm(`${question}\n\nThis cannot be undone. Exported models stay.`)) return;
  for (const job of jobs) await api(`jobs/${job.id}`, { method: 'DELETE' });
  toast(`Deleted ${jobs.length}.`);
  route();
}
const failed = (jobs) => jobs.filter((j) => ['failed', 'cancelled'].includes(j.state));

// The viewer is loaded only when first needed. With a placeholder the panel is there from the start.
function viewerPanel(placeholder = '') {
  const title = h('h2', {}, '3D view');
  const box = h('div', { class: 'viewer' });
  const links = h('div', { class: 'row' });
  const empty = h('p', { class: 'muted' }, placeholder);
  let viewer = null;
  const panel = h('div', { class: 'panel' }, title, empty, box, viewerTools(() => viewer, 'z'), links);
  panel.hidden = !placeholder;
  const mine = generation;
  cleanup.push(() => viewer && viewer.dispose());
  return {
    panel,
    shown: null,
    previewed: '',
    async preview(job) {
      const key = `${job.id}:${job.preview.number}`;
      if (key === this.previewed) return;
      this.previewed = key;
      panel.hidden = false;
      empty.hidden = true;
      title.textContent = `Live preview, job ${job.id}: ${job.preview.label} (coarse)`;
      links.replaceChildren();
      await this.load(`/api/jobs/${job.id}/preview.glb?n=${job.preview.number}`, job.id, true);
    },
    async view(job) {
      panel.hidden = false;
      empty.hidden = true;
      this.shown = job.id;
      title.textContent = `Mesh #${job.id}, seed ${job.params.seed}`;
      links.replaceChildren(
        h('a', { href: `/api/jobs/${job.id}/model.glb` }, 'Download GLB'),
        h('a', { href: `/api/jobs/${job.id}/manifest.json`, target: '_blank' }, 'Run manifest'));
      await this.load(`/api/jobs/${job.id}/model.glb`, job.id, false);
    },
    async load(url, key, quiet) {
      try {
        if (!viewer) {
          const { createViewer } = await import('./viewer.js');
          if (mine !== generation) return;
          viewer = viewer || createViewer(box);
          panel.querySelector('.viewer-tools').apply(viewer);
        }
        await viewer.load(url, { key });
      } catch (error) {
        if (!quiet) toast(`Could not show the mesh: ${error.message}`, true);
      }
    },
  };
}

// ---------------------------------------------------------------- uploads

async function entryFiles(entry, out) {
  if (entry.isFile) {
    out.push(await new Promise((resolve, reject) => entry.file(resolve, reject)));
    return;
  }
  const reader = entry.createReader();
  for (;;) { // readEntries returns at most 100 at a time
    const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!batch.length) break;
    for (const child of batch) await entryFiles(child, out);
  }
}

async function upload(files, { folder, vehicleId, name, onePerImage }, status) {
  const images = files.filter((f) => IMAGE.test(f.name) || (!folder && f.type.startsWith('image/')));
  if (!images.length) throw new Error('No image files there.');
  if (images.length > 200) throw new Error(`That is ${images.length} images; add at most 200 at a time.`);
  let target = vehicleId ?? null;
  const touched = new Set();
  const rejected = [];
  let added = 0;
  for (let i = 0; i < images.length; i += 8) {
    status.textContent = `Adding ${i + 1}–${Math.min(i + 8, images.length)} of ${images.length}…`;
    const form = new FormData();
    images.slice(i, i + 8).forEach((f) => form.append('files', f, f.name));
    if (target !== null) form.append('vehicle_id', target);
    form.append('name', name || '');
    form.append('source_kind', folder ? 'folder' : 'upload');
    form.append('one_per_image', onePerImage ? 'true' : 'false');
    const result = await api('upload', { method: 'POST', form });
    added += result.added.length;
    rejected.push(...result.rejected);
    result.vehicle_ids.forEach((id) => touched.add(id));
    if (!onePerImage && target === null && result.vehicle_ids.length) [target] = result.vehicle_ids;
  }
  status.textContent = '';
  rejected.slice(0, 5).forEach((r) => toast(`${r.file}: ${r.reason}`, true));
  if (rejected.length > 5) toast(`…and ${rejected.length - 5} more files were rejected.`, true);
  if (added) toast(`Added ${added} photo(s).`);
  return [...touched];
}

function dropZone({ vehicleId, done }) {
  const name = h('input', { placeholder: 'Vehicle name (optional)', maxlength: 120 });
  const each = h('input', { type: 'checkbox' });
  const status = h('div', { class: 'muted' });
  const send = async (files, folder) => {
    const ids = await upload(files, { folder, vehicleId, name: name.value, onePerImage: !vehicleId && each.checked }, status);
    done(ids);
  };
  const picker = (folder) => {
    const input = h('input', { type: 'file', accept: folder ? null : 'image/*', webkitdirectory: folder, multiple: !folder, hidden: true });
    input.addEventListener('change', action(async () => { await send([...input.files], folder); input.value = ''; }));
    return input;
  };
  const one = picker(false);
  const dir = picker(true);
  const zone = h('div', { class: 'drop' },
    h('p', {}, 'Drop an image, several images or a folder here'),
    h('div', { class: 'row', style: 'justify-content:center' },
      h('button', { onclick: () => one.click() }, 'Choose image…'),
      h('button', { onclick: () => dir.click() }, 'Choose folder…'),
      vehicleId ? null : name,
      vehicleId ? null : h('label', {}, each, 'one vehicle per image')),
    one, dir, status);
  zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('over'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('over'));
  zone.addEventListener('drop', action(async (event) => {
    event.preventDefault();
    zone.classList.remove('over');
    const entries = [...event.dataTransfer.items].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    const plain = [...event.dataTransfer.files];
    const folder = entries.some((e) => e.isDirectory);
    let files = plain;
    if (folder) {
      files = [];
      for (const entry of entries) await entryFiles(entry, files);
    }
    await send(files, folder);
  }));
  return zone;
}

// ---------------------------------------------------------------- home

async function homePage() {
  const vehicles = await api('vehicles');
  const query = h('input', { placeholder: 'Make and model of a car', size: 36, maxlength: 200 });
  const add = h('div', { class: 'cols' },
    h('div', { class: 'panel' }, h('h2', {}, 'Add your own photos ', help('Photos you add have no licence record until you fill one in.')),
      dropZone({ done: (ids) => (ids.length === 1 ? (location.hash = `#/vehicle/${ids[0]}`) : route()) })),
    h('form', { class: 'panel', onsubmit: (e) => { e.preventDefault(); location.hash = `#/search?q=${encodeURIComponent(query.value)}`; } },
      h('h2', {}, 'Or find free photos ', help('Wikimedia Commons and Openverse, free licences only.')),
      h('div', { class: 'row' }, query, h('button', { class: 'primary' }, 'Search'))));
  show(
    h('p', { class: 'intro' }, 'Six steps: photo and cutout → shape → size and wheels → mark parts → build and refine → colours and export.'),
    vehicles.length ? h('h1', {}, 'Vehicles') : null,
    vehicles.length ? h('div', { class: 'grid' }, vehicles.map((v) => h('a', { class: 'tile', href: `#/vehicle/${v.id}` },
      v.cover ? h('img', { src: `/api/photos/${v.cover}/image?kind=thumb`, alt: '' }) : h('img', { alt: '' }),
      h('div', { class: 'info' }, h('b', {}, v.name), h('div', { class: 'muted' },
        `${v.photos} photo(s) · ${v.meshes} mesh(es)${v.active ? ` · ${v.active} in queue` : ''}`))))) : null,
    h('h1', {}, vehicles.length ? 'New vehicle' : 'Start your first vehicle'),
    add);
}

// ---------------------------------------------------------------- search

async function searchPage(params) {
  const vehicles = await api('vehicles');
  const wanted = params.get('q') || search.q;
  const query = h('input', { value: wanted, placeholder: 'Make and model of a car', size: 36, maxlength: 200 });
  const grid = h('div', { class: 'grid' });
  const note = h('div', { class: 'muted' });
  const more = h('button', { onclick: action(() => fetchPage()) }, 'Refresh: fetch more');
  const count = h('span', { class: 'muted' });
  const name = h('input', { placeholder: 'New vehicle name', maxlength: 120, value: wanted });
  const target = h('select', {}, h('option', { value: '' }, 'a new vehicle'),
    vehicles.map((v) => h('option', { value: v.id }, v.name)));
  target.addEventListener('change', () => { name.hidden = target.value !== ''; });
  const add = h('button', { class: 'primary', onclick: action(async () => {
    count.textContent = 'Downloading…';
    try {
      const result = await api('import', { method: 'POST', json: {
        keys: [...search.picked], name: name.value || search.q,
        vehicle_id: target.value ? Number(target.value) : null } });
      result.rejected.forEach((r) => toast(`${r.file}: ${r.reason}`, true));
      if (result.added.length) {
        search.picked.clear();
        location.hash = `#/vehicle/${result.vehicle_id}`;
      }
    } finally { marks(); }
  }) }, 'Add selected');

  function marks() {
    count.textContent = `${search.picked.size} selected`;
    add.disabled = !search.picked.size;
    more.hidden = !search.more;
  }
  function tile(item) {
    const el = h('div', { class: `tile pick${search.picked.has(item.key) ? ' selected' : ''}`, tabindex: 0, role: 'button' },
      h('img', { src: item.thumb_url, alt: item.title, loading: 'lazy', referrerpolicy: 'no-referrer' }),
      h('div', { class: 'info' }, h('div', {}, item.title), licenceLine(item),
        h('div', { class: 'muted' }, item.source === 'commons' ? 'Wikimedia Commons' : 'Openverse',
          item.width ? ` · ${item.width}×${item.height}` : '', ' · ', safeLink(item.page_url, 'source page') || 'no source page')));
    const toggle = (event) => {
      if (event.target.closest('a')) return;
      if (search.picked.has(item.key)) search.picked.delete(item.key); else search.picked.add(item.key);
      el.classList.toggle('selected', search.picked.has(item.key));
      marks();
    };
    el.addEventListener('click', toggle);
    el.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(e); } });
    return el;
  }

  async function fetchPage() {
    const q = search.q;
    note.textContent = 'Searching…';
    more.disabled = true;
    const params = new URLSearchParams({ q, ...Object.fromEntries(Object.entries(search.next).map(([s, p]) => [`${s}_page`, p])) });
    const result = await api(`search?${params}`).finally(() => { note.textContent = ''; more.disabled = false; });
    if (q !== search.q) return;
    const seen = new Set(search.items.map((i) => i.key));
    const fresh = result.items.filter((i) => !seen.has(i.key));
    search.items.push(...fresh);
    grid.append(...fresh.map(tile));
    search.next = result.next;
    search.more = result.has_more;
    search.skipped += result.skipped;
    for (const [source, error] of Object.entries(result.errors)) toast(`${source}: ${error}`, true);
    note.textContent = `${search.items.length} photo(s) free to use.`
      + (search.skipped ? ` ${search.skipped} other result(s) left out: no licence information or not a free licence.` : '');
    marks();
  }

  const start = action(async () => {
    const q = query.value.trim();
    if (!q) return;
    Object.assign(search, { q, next: {}, items: [], more: false, skipped: 0 });
    search.picked.clear();
    grid.replaceChildren();
    name.value = q;
    marks();
    await fetchPage();
  });

  show(
    h('form', { class: 'panel row', onsubmit: (e) => { e.preventDefault(); start(); } }, query, h('button', { class: 'primary' }, 'Search')),
    h('p', { class: 'muted' }, 'Wikimedia Commons and Openverse; CC0, CC BY, CC BY-SA and public domain only. Licence data comes from those services: check the source page when it matters.'),
    h('div', { class: 'panel row' }, count, h('span', {}, 'add to'), target, name, add),
    note, grid, h('div', { class: 'row' }, more));
  marks();
  if (wanted && wanted !== search.q) await start();
  else { grid.append(...search.items.map(tile)); marks(); }
}

// ---------------------------------------------------------------- vehicle

const TIPS = {
  rembg: 'Which neural network removes the background. isnet-general-use is a good first choice; try another if parts of the car are lost.',
  fill: 'Treat holes inside the car (see-through windows) as part of it, so the shape gets solid glass.',
  seed: 'The random start of the shape. The same cutout and settings with another seed give another guess at the unseen parts.',
  steps: 'Diffusion steps. More takes longer and can be cleaner; 50 is the usual value.',
  guidance: 'How closely the shape follows the photo. 5 is usual; higher follows more strictly and can look harsher.',
  grid: 'Resolution of the mesh grid. 384 or more keeps small features; higher needs more time and memory.',
  decoder: 'How the volume is turned into a surface. FlashVDM is much faster; Standard is the original. Compare them on your car.',
  vary: '"Vary" on a mesh queues a new one with a new seed and with steps and guidance moved within these ranges.',
};
const chosenTab = new Map(); // vehicle id -> the tab last looked at

async function vehiclePage(id, params) {
  const vehicle = await api(`vehicles/${id}`);
  const { settings, rembg_models: models, octree_choices: octrees, decoder_choices: decoders } = await api('settings');
  let gameModels = await api(`vehicles/${id}/models`);
  const viewer = viewerPanel('Pick a finished mesh to look at it here.');
  const jobsBox = h('div', {});
  const stepBar = h('div', {});
  const body = h('div', {});
  const cutouts = new Map(vehicle.photos.map((p) => [p.id, p.cutouts[0] || null]));
  let jobs = vehicle.jobs;
  const wanted = ['photos', 'shape'].includes(params.get('step')) ? params.get('step') : null;
  let tab = wanted || chosenTab.get(id) || (jobs.length ? 'shape' : 'photos');
  let source = null; // the photo a new shape is made from
  let known = '';
  let drawn = '';
  let guided = '';
  let generate = null; // the "Generate shape" button
  const guideBox = h('div', {});

  // the generation fields keep their values while the tabs are switched
  const seed = h('input', { type: 'number', value: settings.seed, min: 0, max: 4294967295 });
  const steps = h('input', { type: 'number', value: settings.steps, min: 1, max: 200 });
  const octree = h('select', {}, octrees.map((o) => h('option', { value: o }, o)));
  octree.value = settings.octree;
  const guidance = h('input', { type: 'number', value: settings.guidance, min: 1, max: 20, step: 0.1 });
  const decoder = h('select', {}, decoders.map((d) => h('option', { value: d }, DECODERS[d])));
  decoder.value = settings.decoder;
  const stepsRange = h('input', { type: 'number', min: 0, max: 50, value: vary.steps ?? settings.vary_steps });
  const guidanceRange = h('input', { type: 'number', min: 0, max: 5, step: 0.1, value: vary.guidance ?? settings.vary_guidance });
  stepsRange.addEventListener('change', () => { vary.steps = Number(stepsRange.value); });
  guidanceRange.addEventListener('change', () => { vary.guidance = Number(guidanceRange.value); });

  const done = () => jobs.filter((j) => j.state === 'succeeded');

  async function openModel(step) {
    if (gameModels.length) { location.hash = `#/model/${gameModels[0].id}${step ? `?step=${step}` : ''}`; return; }
    const best = done()[0];
    if (!best) { toast('Generate a shape first; the game model is made from a finished mesh.'); return; }
    toast('Preparing the best mesh; this takes about 20 seconds.');
    const model = await api('models', { method: 'POST', json: { job_id: best.id } });
    location.hash = `#/model/${model.id}`;
  }

  function drawSteps() {
    const later = (note) => ({ note: gameModels.length ? note : 'needs a game model', disabled: !gameModels.length });
    stepBar.replaceChildren(workflowNav({
      photos: { note: `${vehicle.photos.length} photo(s)`, done: [...cutouts.values()].some(Boolean) },
      shape: { note: `${done().length} finished mesh(es)`, done: done().length > 0 },
      size: { note: gameModels.length ? 'open the game model' : (done().length ? 'starts from the best mesh' : 'needs a mesh'),
        disabled: !gameModels.length && !done().length },
      parts: later('optional'),
      build: later('open'),
      export: later('open'),
    }, tab, action(async (key) => {
      if (key === 'photos' || key === 'shape') go(key);
      else await openModel(key);
    })));
  }

  function drawGuide() {
    guideBox.replaceChildren(guide(tab, tab === 'photos' ? {
      purpose: 'The shape is made from one photo with the background removed. A front three-quarter view with the whole car visible works best.',
      next: [...cutouts.values()].some(Boolean) ? 'Check the cutout (fix leftovers with Erase / restore), then press "Next: make the shape".'
        : 'Add a photo if there is none, then press "Remove the background".',
      done: 'a cutout shows the whole car and nothing else.',
    } : {
      purpose: 'A 3D mesh is generated from the cutout. It is the detailed source that the low-poly car is made from.',
      next: done().length ? 'Look at the finished meshes (best score first) and press "Make game model" on the one you like. Not convinced: Re-roll seed or Vary.'
        : (jobs.some((j) => ['queued', 'running'].includes(j.state)) ? 'Wait for the running job; the bar at the bottom shows its progress.'
          : 'Press "Generate shape".'),
      done: 'one mesh looks right. Score again and Align by hand are optional; a good camera fit helps finding parts and colours later.',
    }));
  }

  function go(key) {
    tab = key;
    chosenTab.set(id, key);
    history.replaceState(null, '', `#/vehicle/${id}?step=${key}`);
    render();
    window.scrollTo(0, 0);
  }

  // ------------------------------------------------ photos and cutouts
  function photoPanel(photo) {
    const box = h('div', {});
    const model = h('select', {}, models.map((m) => h('option', { value: m }, m)));
    model.value = settings.rembg_model;
    const fill = h('input', { type: 'checkbox', checked: true });

    function drawCutout() {
      const current = cutouts.get(photo.id);
      const editorBox = h('div', {});
      const cut = h('button', { class: current ? '' : 'primary', onclick: action(async () => {
        box.replaceChildren(h('p', { class: 'muted' }, 'Removing the background…'));
        try {
          cutouts.set(photo.id, await api(`photos/${photo.id}/cutout`, { method: 'POST', json: { rembg_model: model.value, fill_holes: fill.checked } }));
        } finally { drawCutout(); drawSteps(); drawGuide(); }
      }) }, current ? 'Cut out again' : 'Remove the background');
      box.replaceChildren(...[
        h('h2', {}, 'Cutout'),
        current ? h('img', { class: 'preview checker', src: `/api/cutouts/${current.id}/image`, alt: 'cutout' })
          : h('div', { class: 'placeholder' }, 'No cutout yet'),
        current ? h('div', { class: 'muted' }, `${current.rembg_model}${current.ops.length ? ` · ${current.ops.length} manual edit(s)` : ''}`) : null,
        ...(current ? current.warnings.map((w) => h('div', { class: 'warn' }, w)) : []),
        h('div', { class: 'row actions' }, h('label', {}, 'Network', model), help(TIPS.rembg),
          h('label', {}, fill, 'fill see-through windows'), help(TIPS.fill)),
        h('div', { class: 'row actions' }, cut,
          current ? h('button', { 'data-tip': 'Paint away leftovers or bring back lost parts', onclick: action(async () => {
            editorBox.replaceChildren(await openEditor(photo, cutouts.get(photo.id), (saved) => { cutouts.set(photo.id, saved); drawCutout(); }));
          }) }, 'Erase / restore…') : null,
          current ? h('button', { class: 'primary', onclick: () => { source = photo.id; go('shape'); } }, 'Next: make the shape →') : null,
          current ? h('button', { class: 'quiet danger', 'data-tip': 'Throw the cutout away; the photo stays', onclick: action(async () => {
            if (await erase(`photos/${photo.id}/cutouts`, 'Delete the cutout of this photo? Meshes already made from it are kept.')) route();
          }) }, 'Delete cutout') : null),
        editorBox,
      ].filter(Boolean));
    }
    drawCutout();

    const record = () => {
      const fixed = ['commons', 'openverse'].includes(photo.source_kind);
      const lines = [licenceLine(photo),
        h('div', { class: 'muted' }, `${photo.source_kind}${photo.filename ? ` · ${photo.filename}` : ''} · ${photo.width}×${photo.height} `,
          safeLink(photo.source_url, 'source page'), ' ', safeLink(photo.licence_url, 'licence text'))];
      if (!fixed) {
        const author = h('input', { placeholder: 'Author', value: photo.author || '' });
        const licence = h('input', { placeholder: 'Licence', value: photo.licence || '' });
        const url = h('input', { placeholder: 'Source address (https://…)', value: photo.source_url || '' });
        lines.push(h('details', {}, h('summary', {}, 'Record author and licence'), h('div', { class: 'row' }, author, licence, url,
          h('button', { onclick: action(async () => {
            await api(`photos/${photo.id}`, { method: 'PATCH', json: { author: author.value, licence: licence.value, source_url: url.value } });
            route();
          }) }, 'Save'))));
      }
      return lines;
    };

    return h('div', { class: 'panel' }, h('div', { class: 'cols' },
      h('div', {},
        h('h2', {}, 'Photo'),
        h('img', { class: 'preview', src: `/api/photos/${photo.id}/image`, alt: photo.title || photo.filename || 'photo' }),
        record(),
        ...photo.warnings.map((w) => h('div', { class: 'warn' }, w)),
        photoButtons(photo)),
      box));
  }

  function photoButtons(photo) {
    const made = jobs.filter((j) => j.photo_id === photo.id).length;
    const button = (label, path, question) => h('button', { class: 'quiet danger', onclick: action(async () => {
      if (await erase(path, question)) route();
    }) }, label);
    if (!made) return h('div', { class: 'row actions' }, button('Delete photo', `photos/${photo.id}`, 'Delete this photo and its cutout?'));
    return h('div', { class: 'row actions' },
      h('button', { class: 'quiet', 'data-tip': 'The photo leaves this page; its meshes stay', onclick: action(async () => {
        if (!confirm('Hide this photo? Its meshes are kept.')) return;
        await api(`photos/${photo.id}`, { method: 'DELETE' });
        route();
      }) }, 'Hide photo'),
      button(`Delete photo and its ${made} mesh job(s)`, `photos/${photo.id}?with_meshes=true`,
        `Delete this photo with its cutout, ${made} mesh job(s) and their game models and builds?`));
  }

  function photosTab() {
    const add = h('details', { class: 'panel' }, h('summary', {}, 'Add more photos'),
      dropZone({ vehicleId: Number(id), done: () => route() }),
      h('p', {}, h('a', { href: `#/search?q=${encodeURIComponent(vehicle.name)}` }, 'Search for free photos of this car')));
    add.open = !vehicle.photos.length;
    body.replaceChildren(...vehicle.photos.map(photoPanel), add);
  }

  // ------------------------------------------------ shapes
  function newShapePanel() {
    const usable = vehicle.photos.filter((p) => cutouts.get(p.id));
    if (!usable.length) {
      return h('div', { class: 'panel' }, h('h2', {}, 'New shape'),
        h('p', { class: 'muted' }, 'A photo needs a cutout first.'),
        h('button', { class: 'primary', onclick: () => go('photos') }, '← To photos and cutouts'));
    }
    if (!usable.some((p) => p.id === source)) source = usable[0].id;
    const picker = h('div', { class: 'row' });
    const draw = () => picker.replaceChildren(...usable.map((p) => h('button', {
      class: `pick-cutout${p.id === source ? ' on' : ''}`, 'data-tip': p.filename || p.title || `photo ${p.id}`,
      'aria-pressed': String(p.id === source), onclick: () => { source = p.id; draw(); },
    }, h('img', { class: 'checker', src: `/api/cutouts/${cutouts.get(p.id).id}/image`, alt: `cutout of ${p.filename || p.id}` }))));
    draw();
    const dice = h('button', { 'data-tip': 'A random seed', onclick: () => { seed.value = Math.floor(Math.random() * 2147483647); } }, '⚄');
    return h('div', { class: 'panel' }, h('h2', {}, 'New shape'),
      usable.length > 1 ? picker : null,
      h('div', { class: 'fields' },
        field('Seed', h('span', { class: 'row tight' }, seed, dice), TIPS.seed),
        field('Steps', steps, TIPS.steps),
        field('Guidance', guidance, TIPS.guidance),
        field('Mesh grid', octree, TIPS.grid),
        field('Volume decoder', decoder, TIPS.decoder)),
      h('div', { class: 'row actions' },
        generate = h('button', { class: `big${done().length ? '' : ' primary'}`, onclick: action(async () => {
          const result = await api('jobs', { method: 'POST', json: {
            cutout_id: cutouts.get(source).id, seed: Number(seed.value), steps: Number(steps.value),
            octree: Number(octree.value), guidance: Number(guidance.value), decoder: decoder.value } });
          toast(result.created ? `Queued job ${result.id}.` : `Job ${result.id} with these settings is already waiting.`);
          await refreshJobs();
        }) }, 'Generate shape'),
        h('span', { class: 'muted' }, 'About 5 minutes. Progress shows at the bottom of the window.')),
      h('details', {}, h('summary', {}, 'Range of "Vary"'),
        h('div', { class: 'fields' }, field('Steps ±', stepsRange, TIPS.vary), field('Guidance ±', guidanceRange, TIPS.vary))),
      h('p', { class: 'muted' }, 'VRAM cap, time limit and live previews are in ', h('a', { href: '#/settings' }, 'Settings'), '.'));
  }

  // the mesh to go on with: the one that has a game model, else the best finished one
  const mainJob = () => done().find((j) => gameModels.some((m) => m.job_id === j.id)) || done()[0];

  function jobCard(job) {
    const existing = gameModels.find((m) => m.job_id === job.id);
    return h('div', { class: `card${viewer.shown === job.id ? ' chosen' : ''}` },
      h('div', { class: 'row' }, h('b', {}, `Mesh #${job.id}`),
        job.best ? h('span', { class: 'badge state-succeeded', 'data-tip': 'Highest score among the meshes of this photo' }, 'best') : null,
        existing ? h('span', { class: 'badge' }, 'has a game model') : null,
        h('span', { class: 'push muted' }, when(job.created_at))),
      h('div', { class: 'muted' }, summary(job)),
      jobStatus(job),
      scoreCell(job, () => refreshJobs()),
      jobButtons(job, () => refreshJobs(), (j) => { viewer.view(j); drawn = ''; refreshJobs(jobs); }, existing, job.id === mainJob()?.id));
  }

  async function refreshJobs(given) {
    jobs = given || (await api(`vehicles/${id}`)).jobs;
    const finished = done();
    const key = finished.map((j) => j.id).sort().join();
    if (key !== known && finished.length) viewer.view(finished[0]);
    if (key !== known) {
      drawSteps();
      generate?.classList.toggle('primary', !finished.length);
    }
    known = key;
    const state = jobs.map((j) => `${j.id}${j.state}`).join();
    if (state !== guided) { guided = state; drawGuide(); }
    // redraw only on a change, so that pictures do not flicker and buttons stay put
    const now = JSON.stringify([jobs, viewer.shown]);
    if (now !== drawn || jobs.some((j) => j.state === 'running')) {
      drawn = now;
      jobsBox.replaceChildren(...(jobs.length ? jobs.map(jobCard) : [h('p', { class: 'muted' }, 'No meshes yet.')]));
    }
    const live = jobs.find((j) => j.preview);
    if (live) viewer.preview(live);
  }

  function shapeTab() {
    body.replaceChildren(h('div', { class: 'split' },
      h('div', {}, newShapePanel(),
        h('div', { class: 'panel' }, h('h2', {}, 'Meshes ', help('Queued and running first, then finished meshes with the best score first. '
          + 'The score compares the mesh outline with the photo and checks symmetry and wheel shape.')), jobsBox,
          h('div', { class: 'row actions' },
            h('button', { class: 'quiet danger', onclick: action(() => eraseJobs(failed(jobs), `Delete ${failed(jobs).length} failed and cancelled job(s)?`)) }, 'Clear failed and cancelled'),
            h('button', { class: 'quiet danger', onclick: action(() => {
              const idle = jobs.filter((j) => !['queued', 'running'].includes(j.state));
              return eraseJobs(idle, `Delete all ${idle.length} mesh job(s) of this vehicle, with their game models and builds?`);
            }) }, 'Delete all meshes')))),
      h('div', { class: 'sticky' }, viewer.panel)));
  }

  function render() {
    drawSteps();
    drawGuide();
    if (tab === 'photos') photosTab();
    else shapeTab();
  }

  const title = h('input', { class: 'title', value: vehicle.name, maxlength: 120, 'aria-label': 'Vehicle name', 'data-tip': 'The name; edit it here' });
  title.addEventListener('change', action(async () => {
    await api(`vehicles/${id}`, { method: 'PATCH', json: { name: title.value } });
    toast('Renamed.');
  }));
  show(
    h('div', { class: 'row page-head' }, title,
      h('button', { class: 'quiet danger push', onclick: action(async () => {
        if (await erase(`vehicles/${id}`, `Delete "${vehicle.name}" with all its photos, meshes, game models and builds?`)) location.hash = '#/';
      }) }, 'Delete vehicle')),
    stepBar, guideBox, body);
  render();
  await refreshJobs(vehicle.jobs);
  poll(async () => {
    gameModels = await api(`vehicles/${id}/models`);
    await refreshJobs();
  });
}

// ---------------------------------------------------------------- jobs

async function jobsPage() {
  const box = h('div', { class: 'panel' });
  const filter = h('select', {}, ['all', 'queued', 'running', 'succeeded', 'failed', 'cancelled'].map((s) => h('option', { value: s }, s)));
  async function refresh() {
    const jobs = (await api('jobs')).filter((j) => filter.value === 'all' || j.state === filter.value);
    box.replaceChildren(jobs.length ? h('table', {},
      h('tr', {}, ['Job', 'Vehicle', 'Settings', 'Status', 'Created', 'Duration', ''].map((t) => h('th', {}, t))),
      jobs.map((job) => h('tr', {},
        h('td', {}, h('a', { href: `#/job/${job.id}` }, `#${job.id}`)),
        h('td', {}, h('a', { href: `#/vehicle/${job.vehicle_id}` }, job.vehicle_name)),
        h('td', {}, summary(job)), h('td', {}, jobStatus(job)), h('td', {}, when(job.created_at)),
        h('td', {}, job.state === 'succeeded' ? `${Math.round(job.finished_at - job.started_at)} s` : ''),
        h('td', {}, jobButtons(job, refresh)))))
      : h('p', { class: 'muted' }, 'No jobs.'));
  }
  filter.addEventListener('change', action(refresh));
  show(h('h1', {}, 'Job history'), h('div', { class: 'row' }, h('label', {}, 'Show', filter),
    h('button', { class: 'quiet danger push', onclick: action(async () => {
      const gone = failed(await api('jobs'));
      await eraseJobs(gone, `Delete ${gone.length} failed and cancelled job(s)?`);
    }) }, 'Clear failed and cancelled')), box);
  await refresh();
  poll(refresh);
}

async function jobPage(id) {
  const viewer = viewerPanel();
  const head = h('div', { class: 'panel' });
  const rest = h('div', {});
  let last = '';
  async function refresh() {
    const job = await api(`jobs/${id}`);
    head.replaceChildren(
      h('h1', {}, `Job #${job.id}: `, h('a', { href: `#/vehicle/${job.vehicle_id}` }, job.vehicle_name)),
      h('p', {}, summary(job), ` · VRAM cap ${job.params.vram_cap} · attempts ${job.attempts} · ${when(job.created_at)}`),
      jobStatus(job), jobButtons(job, refresh),
      h('img', { class: 'preview checker', src: `/api/cutouts/${job.cutout_id}/image`, alt: 'input cutout', style: 'max-height:200px' }));
    const key = `${job.state}|${job.log_tail.length}`;
    if (key !== last) {
      last = key;
      const open = [...rest.querySelectorAll('details')].map((d) => d.open);
      rest.replaceChildren(
        job.manifest ? h('details', { class: 'panel' }, h('summary', {}, 'Run manifest'), h('pre', {}, JSON.stringify(job.manifest, null, 2))) : '',
        h('details', { class: 'panel' }, h('summary', {}, 'Worker log (last 200 lines)'), h('pre', {}, job.log_tail || '(empty)')));
      [...rest.querySelectorAll('details')].forEach((d, i) => { d.open = open[i] || false; });
    }
    if (job.preview) viewer.preview(job);
    if (job.state === 'succeeded' && viewer.shown !== job.id) viewer.view(job);
  }
  show(head, viewer.panel, rest);
  await refresh();
  poll(refresh);
}

// ---------------------------------------------------------------- settings

async function settingsPage() {
  const data = await api('settings');
  const s = data.settings;
  const number = (value, extra = {}) => h('input', { type: 'number', value, ...extra });
  const select = (options, value, names = {}) => {
    const el = h('select', {}, options.map((o) => h('option', { value: o }, names[o] || o)));
    el.value = value;
    return el;
  };
  const f = {
    port: number(s.port),
    data_folder: h('input', { value: s.data_folder, size: 44 }),
    steps: number(s.steps),
    octree: select(data.octree_choices, s.octree),
    seed: number(s.seed),
    guidance: number(s.guidance, { step: 0.1, min: 1, max: 20 }),
    decoder: select(data.decoder_choices, s.decoder, DECODERS),
    vary_steps: number(s.vary_steps, { min: 0, max: 50 }),
    vary_guidance: number(s.vary_guidance, { step: 0.1, min: 0, max: 5 }),
    vary_build: number(s.vary_build, { step: 0.05, min: 0, max: 0.5 }),
    rembg_model: select(data.rembg_models, s.rembg_model),
    vram_cap: number(s.vram_cap, { step: 0.01, min: 0.5, max: 1 }),
    job_timeout_minutes: number(s.job_timeout_minutes),
    commons: h('input', { type: 'checkbox', checked: s.sources.commons }),
    openverse: h('input', { type: 'checkbox', checked: s.sources.openverse }),
    openverse_token: h('input', { type: 'password', value: s.api_keys.openverse_token, autocomplete: 'off', size: 40 }),
    previews: h('input', { type: 'checkbox', checked: s.previews }),
    contact: h('input', { value: s.contact, size: 44, placeholder: 'empty: nothing about you is sent' }),
    export_folder: h('input', { value: s.export_folder, size: 44, placeholder: 'empty: the exports folder inside the data folder' }),
  };
  const profileFields = {
    length: ['Length (m)', 'Starting size of a new game model; set the real one on its first step.'],
    width: ['Width (m)', 'Without door mirrors.'],
    height: ['Height (m)', ''],
    wheel_radius: ['Wheel radius (m)', ''],
    wheel_width: ['Wheel width (m)', ''],
    target_triangles: ['Triangle target', 'Default of the build slider; counts the whole model with wheels.'],
    triangle_limit: ['Triangle limit', 'A build above this fails its checks.'],
    wheel_segments: ['Wheel sides', 'Corners of each round wheel.'],
    paint: ['Paint colour', 'Used until a model gets its own colour.'],
  };
  const profile = Object.fromEntries(Object.keys(profileFields).map((key) => [key,
    key === 'paint' ? h('input', { type: 'color', value: s.profile[key] }) : number(s.profile[key], { step: 'any' })]));

  const section = (title, rows) => h('div', { class: 'panel' }, h('h2', {}, title),
    h('div', { class: 'fields' }, rows.map(([label, input, tipText]) => field(label, input, tipText))));
  const notice = h('span', { class: 'warn' }, data.restart_needed.length ? `Restart the app to apply: ${data.restart_needed.join(', ')}.` : '');
  show(h('h1', {}, 'Settings'),
    h('form', { onsubmit: action(async (event) => {
      event.preventDefault();
      const saved = await api('settings', { method: 'PUT', json: {
        port: Number(f.port.value), data_folder: f.data_folder.value, steps: Number(f.steps.value),
        octree: Number(f.octree.value), seed: Number(f.seed.value), rembg_model: f.rembg_model.value,
        guidance: Number(f.guidance.value), decoder: f.decoder.value, vary_steps: Number(f.vary_steps.value),
        vary_guidance: Number(f.vary_guidance.value), vary_build: Number(f.vary_build.value),
        vram_cap: Number(f.vram_cap.value), job_timeout_minutes: Number(f.job_timeout_minutes.value),
        sources: { commons: f.commons.checked, openverse: f.openverse.checked },
        api_keys: { openverse_token: f.openverse_token.value }, contact: f.contact.value, previews: f.previews.checked, export_folder: f.export_folder.value,
        profile: Object.fromEntries(Object.entries(profile).map(([k, el]) => [k, k === 'paint' ? el.value : Number(el.value)])) } });
      notice.textContent = saved.restart_needed.length ? `Restart the app to apply: ${saved.restart_needed.join(', ')}.` : '';
      toast('Saved to settings.json.');
    }) },
    section('Shape generation (starting values of a new shape)', [
      ['Steps', f.steps, TIPS.steps], ['Guidance', f.guidance, TIPS.guidance], ['Mesh grid', f.octree, TIPS.grid],
      ['Seed', f.seed, TIPS.seed], ['Volume decoder', f.decoder, TIPS.decoder],
      ['Live previews', f.previews, 'Show coarse shapes while a job runs.'],
    ]),
    section('GPU limits', [
      ['VRAM cap (share)', f.vram_cap, 'Share of the GPU memory a job may use. A job that does not fit fails; nothing is lowered by itself.'],
      ['Time limit (minutes)', f.job_timeout_minutes, 'A job running longer is stopped.'],
    ]),
    section('Variations', [
      ['"Vary": steps ±', f.vary_steps, TIPS.vary], ['"Vary": guidance ±', f.vary_guidance, TIPS.vary],
      ['"Build variation" ± (share)', f.vary_build, '0.15 lets build settings move by up to 15 %.'],
    ]),
    section('Photos and search', [
      ['Background removal', f.rembg_model, TIPS.rembg], ['Search Wikimedia Commons', f.commons], ['Search Openverse', f.openverse],
      ['Openverse token', f.openverse_token, 'Optional; raises the search limits.'],
      ['Contact for image sites', f.contact, 'Optional; added to the requests sent to image sites.'],
    ]),
    section('New game models', Object.entries(profileFields).map(([key, [label, tipText]]) => [label, profile[key], tipText])),
    section('Folders and app', [
      ['Export folder', f.export_folder, 'Where "Export" writes models.'],
      ['Data folder (after restart)', f.data_folder, `Now: ${data.data_path}. Changing it does not move existing files.`],
      ['Port (after restart)', f.port],
    ]),
    h('div', { class: 'save-bar' }, h('button', { class: 'primary big' }, 'Save settings'), notice)));
}

// ---------------------------------------------------------------- logs

async function logsPage(params) {
  const { files, folder } = await api('logs');
  const file = h('select', {}, files.map((f) => h('option', { value: f.name }, `${f.name} (${Math.ceil(f.bytes / 1024)} KB)`)));
  const wanted = params.get('file') || 'app.log';
  if (files.some((f) => f.name === wanted)) file.value = wanted;
  const filter = h('input', { placeholder: 'only lines containing…, e.g. job 3 or ERROR', size: 36 });
  const follow = h('input', { type: 'checkbox', checked: true });
  const job = h('input', { type: 'number', min: 1, placeholder: 'all' });
  const out = h('pre', { class: 'log' }, '');
  async function refresh() {
    const { lines } = await api(`logs/tail?${new URLSearchParams({ file: file.value, q: filter.value, lines: 1000 })}`);
    const text = lines.join('\n') || '(nothing)';
    if (text === out.textContent) return;
    out.textContent = text;
    if (follow.checked) out.scrollTop = out.scrollHeight;
  }
  file.addEventListener('change', action(refresh));
  filter.addEventListener('input', action(refresh));
  show(h('h1', {}, 'Logs'),
    h('div', { class: 'panel' },
      h('div', { class: 'row' }, h('label', {}, 'File', file), filter, h('label', {}, follow, 'follow the end')),
      out,
      h('div', { class: 'row' }, h('label', {}, 'Job number', job),
        h('button', { onclick: () => { location.href = `/api/logs.zip${job.value ? `?job=${Number(job.value)}` : ''}`; } }, 'Download as zip'),
        h('span', { class: 'muted' }, `Folder: ${folder}`))));
  await refresh();
  poll(() => (follow.checked ? refresh() : null), 3000);
}

// ---------------------------------------------------------------- routing

async function route() {
  const section = location.hash.replace(/^#\/?/, '').split(/[/?]/)[0];
  const home = ['', 'vehicle', 'model', 'align'].includes(section) ? '' : (section === 'job' ? 'jobs' : section);
  document.querySelectorAll('header nav a').forEach((link) => link.classList.toggle('current', link.getAttribute('href') === `#/${home}`));
  generation += 1;
  cleanup.forEach((fn) => fn());
  cleanup = [];
  const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
  const [page, id] = path.split('/');
  const pages = {
    '': homePage,
    search: () => searchPage(new URLSearchParams(query)),
    vehicle: () => vehiclePage(Number(id), new URLSearchParams(query)),
    jobs: jobsPage,
    job: () => jobPage(Number(id)),
    model: () => {
      const mine = generation;
      return modelPage(Number(id), { show, onCleanup: (fn) => cleanup.push(fn), current: () => mine === generation,
        step: new URLSearchParams(query).get('step') });
    },
    align: async () => {
      const mine = generation;
      const { alignPage } = await import('./align.js');
      return alignPage(Number(id), { show, onCleanup: (fn) => cleanup.push(fn), current: () => mine === generation });
    },
    settings: settingsPage,
    logs: () => logsPage(new URLSearchParams(query)),
  };
  try {
    await (pages[page] || homePage)();
  } catch (error) {
    report(`page ${location.hash}: ${error.message}`, { stack: error.stack });
    show(h('div', { class: 'panel bad' }, error.message));
  }
}

// A file dropped beside a drop zone must not make the browser leave the app.
for (const type of ['dragover', 'drop']) window.addEventListener(type, (e) => e.preventDefault());
window.addEventListener('hashchange', route);
api('health').then((info) => {
  if (info.engine === 'fake') document.getElementById('engine').textContent = 'test engine: meshes are boxes';
}).catch(() => {});
startStatus();
route();
