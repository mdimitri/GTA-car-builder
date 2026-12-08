import { h, api, action, toast, safeLink, when, report } from './util.js';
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
    h('a', { href: `/api/jobs/${job.id}/overlay.jpg?s=${score.overlay.slice(0, 8)}`, target: '_blank', title: 'The photo with the fitted silhouette' },
      h('img', { class: 'overlay-thumb', src: `/api/jobs/${job.id}/overlay.jpg?s=${score.overlay.slice(0, 8)}`, alt: 'photo with the fitted silhouette' })),
    run);
}

function jobButtons(job, refresh, view) {
  const post = (path, json) => action(async () => { await api(path, { method: 'POST', json }); await refresh(); });
  return h('div', { class: 'row' },
    job.state === 'succeeded' && view ? h('button', { onclick: () => view(job) }, 'View 3D') : null,
    job.state === 'succeeded' ? h('button', { class: 'primary', onclick: action(async () => {
      toast('Preparing the mesh; this takes about 20 seconds the first time.');
      const model = await api('models', { method: 'POST', json: { job_id: job.id } });
      location.hash = `#/model/${model.id}`;
    }) }, 'Make game model') : null,
    ['queued', 'running'].includes(job.state) ? h('button', { onclick: post(`jobs/${job.id}/cancel`) }, 'Cancel') : null,
    ['failed', 'cancelled'].includes(job.state) ? h('button', { onclick: post(`jobs/${job.id}/retry`) }, 'Retry') : null,
    h('button', { onclick: post('jobs', { cutout_id: job.cutout_id, steps: job.params.steps, octree: job.params.octree,
      guidance: job.params.guidance, decoder: job.params.decoder, random_seed: true }) }, 'Re-roll seed'),
    h('button', { title: 'New seed, with steps and guidance moved a little', onclick: action(async () => {
      const json = {};
      if (vary.steps !== null) json.steps_range = vary.steps;
      if (vary.guidance !== null) json.guidance_range = vary.guidance;
      const made = await api(`jobs/${job.id}/vary`, { method: 'POST', json });
      toast(`Queued job ${made.id}: ${made.params.steps} steps, guidance ${made.params.guidance}.`);
      await refresh();
    }) }, 'Vary'),
    h('a', { href: `#/job/${job.id}` }, 'details'),
    h('a', { href: `#/logs?file=jobs/job-${job.id}.log` }, 'log'));
}

// The viewer is loaded only when first needed.
function viewerPanel() {
  const title = h('h2', {}, '3D view');
  const box = h('div', { class: 'viewer' });
  const links = h('div', { class: 'row' });
  const wire = h('input', { type: 'checkbox' });
  const panel = h('div', { class: 'panel' }, title, box, h('div', { class: 'row' }, h('label', {}, wire, 'wireframe'), links));
  panel.hidden = true;
  let viewer = null;
  wire.addEventListener('change', () => viewer && viewer.wireframe(wire.checked));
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
      title.textContent = `Live preview, job ${job.id}: ${job.preview.label} (coarse)`;
      links.replaceChildren();
      await this.load(`/api/jobs/${job.id}/preview.glb?n=${job.preview.number}`, job.id, true);
    },
    async view(job) {
      panel.hidden = false;
      this.shown = job.id;
      title.textContent = `3D view: job ${job.id}, seed ${job.params.seed}`;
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
  show(
    h('div', { class: 'panel' }, h('h2', {}, 'Add your own photos'),
      dropZone({ done: (ids) => (ids.length === 1 ? (location.hash = `#/vehicle/${ids[0]}`) : route()) }),
      h('p', { class: 'muted' }, 'Photos you add have no licence record until you fill one in.')),
    h('form', { class: 'panel row', onsubmit: (e) => { e.preventDefault(); location.hash = `#/search?q=${encodeURIComponent(query.value)}`; } },
      h('h2', {}, 'Or find free photos'), query, h('button', { class: 'primary' }, 'Search')),
    h('h1', {}, 'Vehicles'),
    vehicles.length ? h('div', { class: 'grid' }, vehicles.map((v) => h('a', { class: 'tile', href: `#/vehicle/${v.id}` },
      v.cover ? h('img', { src: `/api/photos/${v.cover}/image?kind=thumb`, alt: '' }) : h('img', { alt: '' }),
      h('div', { class: 'info' }, h('b', {}, v.name), h('div', { class: 'muted' },
        `${v.photos} photo(s) · ${v.meshes} mesh(es)${v.active ? ` · ${v.active} in queue` : ''}`)))))
      : h('p', { class: 'muted' }, 'None yet.'));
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

async function vehiclePage(id) {
  const vehicle = await api(`vehicles/${id}`);
  const { settings, rembg_models: models, octree_choices: octrees, decoder_choices: decoders } = await api('settings');
  const viewer = viewerPanel();
  const jobsBox = h('div', {});
  let known = '';
  let drawn = '';
  const stepsRange = h('input', { type: 'number', min: 0, max: 50, value: vary.steps ?? settings.vary_steps });
  const guidanceRange = h('input', { type: 'number', min: 0, max: 5, step: 0.1, value: vary.guidance ?? settings.vary_guidance });
  stepsRange.addEventListener('change', () => { vary.steps = Number(stepsRange.value); });
  guidanceRange.addEventListener('change', () => { vary.guidance = Number(guidanceRange.value); });

  async function refreshJobs(jobs) {
    jobs = jobs || (await api(`vehicles/${id}`)).jobs;
    // redraw only on a change, so that pictures do not flicker and buttons stay put
    const now = JSON.stringify(jobs);
    if (now !== drawn || jobs.some((j) => j.state === 'running')) {
      drawn = now;
      jobsBox.replaceChildren(jobs.length ? h('table', {},
        h('tr', {}, ['Job', 'Settings', 'Mesh quality (best first)', 'Status', ''].map((t) => h('th', {}, t))),
        jobs.map((job) => h('tr', {}, h('td', {}, `#${job.id}`), h('td', {}, summary(job)),
          h('td', {}, scoreCell(job, () => refreshJobs())),
          h('td', {}, jobStatus(job)), h('td', {}, jobButtons(job, () => refreshJobs(), (j) => viewer.view(j))))))
        : h('p', { class: 'muted' }, 'No shape jobs yet.'));
    }
    const live = jobs.find((j) => j.preview);
    if (live) viewer.preview(live);
    const done = jobs.filter((j) => j.state === 'succeeded');
    const key = done.map((j) => j.id).sort().join();
    if (key !== known && done.length) viewer.view(done[0]);
    known = key;
  }

  function photoPanel(photo) {
    const box = h('div', {});
    const model = h('select', {}, models.map((m) => h('option', { value: m }, m)));
    model.value = settings.rembg_model;
    const fill = h('input', { type: 'checkbox', checked: true });
    let current = photo.cutouts[0] || null;

    const seed = h('input', { type: 'number', value: settings.seed, min: 0, max: 4294967295 });
    const steps = h('input', { type: 'number', value: settings.steps, min: 1, max: 200 });
    const octree = h('select', {}, octrees.map((o) => h('option', { value: o }, o)));
    octree.value = settings.octree;
    const guidance = h('input', { type: 'number', value: settings.guidance, min: 1, max: 20, step: 0.1 });
    const decoder = h('select', {}, decoders.map((d) => h('option', { value: d }, DECODERS[d])));
    decoder.value = settings.decoder;

    function drawCutout() {
      if (!current) {
        box.replaceChildren(h('p', { class: 'muted' }, 'No cutout yet.'));
        return;
      }
      const editorBox = h('div', {});
      box.replaceChildren(
        h('img', { class: 'preview checker', src: `/api/cutouts/${current.id}/image`, alt: 'cutout' }),
        h('div', { class: 'muted' }, `${current.rembg_model}${current.ops.length ? ` · ${current.ops.length} manual edit(s)` : ''}`),
        ...current.warnings.map((w) => h('div', { class: 'warn' }, w)),
        h('div', { class: 'row' }, h('button', { onclick: action(async () => {
          editorBox.replaceChildren(await openEditor(photo, current, (saved) => { current = saved; drawCutout(); }));
        }) }, 'Erase / restore…')),
        editorBox,
        h('div', { class: 'row' }, h('label', {}, 'Seed', seed), h('label', {}, 'Steps', steps), h('label', {}, 'Grid', octree),
          h('label', {}, 'Guidance', guidance), h('label', {}, 'Volume decoder', decoder),
          h('button', { class: 'primary', onclick: action(async () => {
            const result = await api('jobs', { method: 'POST', json: {
              cutout_id: current.id, seed: Number(seed.value), steps: Number(steps.value), octree: Number(octree.value),
              guidance: Number(guidance.value), decoder: decoder.value } });
            toast(result.created ? `Queued job ${result.id}.` : `Job ${result.id} with these settings is already waiting.`);
            await refreshJobs();
          }) }, 'Generate shape')));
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
        h('img', { class: 'preview', src: `/api/photos/${photo.id}/image`, alt: photo.title || photo.filename || 'photo' }),
        record(),
        ...photo.warnings.map((w) => h('div', { class: 'warn' }, w)),
        h('div', { class: 'row' }, h('label', {}, 'Model', model), h('label', {}, fill, 'fill see-through windows'),
          h('button', { onclick: action(async () => {
            box.replaceChildren(h('p', { class: 'muted' }, 'Removing the background…'));
            try {
              current = await api(`photos/${photo.id}/cutout`, { method: 'POST', json: { rembg_model: model.value, fill_holes: fill.checked } });
            } finally { drawCutout(); }
          }) }, 'Cut out'),
          h('button', { onclick: action(async () => {
            if (!confirm('Remove this photo from the vehicle? Finished jobs are kept.')) return;
            await api(`photos/${photo.id}`, { method: 'DELETE' });
            route();
          }) }, 'Remove photo'))),
      box));
  }

  const title = h('input', { value: vehicle.name, maxlength: 120, size: 40 });
  title.addEventListener('change', action(async () => {
    await api(`vehicles/${id}`, { method: 'PATCH', json: { name: title.value } });
    toast('Renamed.');
  }));
  show(
    h('div', { class: 'row panel' }, h('label', {}, 'Vehicle', title),
      h('a', { href: `#/search?q=${encodeURIComponent(vehicle.name)}` }, 'search for more photos'),
      h('button', { style: 'margin-left:auto', onclick: action(async () => {
        if (!confirm(`Remove "${vehicle.name}" from the list?`)) return;
        await api(`vehicles/${id}`, { method: 'DELETE' });
        location.hash = '#/';
      }) }, 'Remove vehicle')),
    vehicle.photos.map(photoPanel),
    h('div', { class: 'panel' }, h('h2', {}, 'Add photos'), dropZone({ vehicleId: Number(id), done: () => route() })),
    h('div', { class: 'panel' }, h('h2', {}, 'Shape jobs'),
      h('div', { class: 'row' }, h('span', { class: 'muted' }, '"Vary" moves'), h('label', {}, 'steps by up to ±', stepsRange),
        h('label', {}, 'guidance by up to ±', guidanceRange)),
      jobsBox),
    viewer.panel);
  await refreshJobs(vehicle.jobs);
  poll(() => refreshJobs());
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
  show(h('h1', {}, 'Job history'), h('div', { class: 'row' }, h('label', {}, 'Show', filter)), box);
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
  const select = (options, value) => {
    const el = h('select', {}, options.map((o) => h('option', { value: o }, o)));
    el.value = value;
    return el;
  };
  const f = {
    port: number(s.port),
    data_folder: h('input', { value: s.data_folder, size: 50 }),
    steps: number(s.steps),
    octree: select(data.octree_choices, s.octree),
    seed: number(s.seed),
    guidance: number(s.guidance, { step: 0.1, min: 1, max: 20 }),
    decoder: select(data.decoder_choices, s.decoder),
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
    contact: h('input', { value: s.contact, size: 50, placeholder: 'empty: nothing about you is sent' }),
    export_folder: h('input', { value: s.export_folder, size: 50, placeholder: 'empty: the exports folder inside the data folder' }),
  };
  const profileLabels = {
    length: 'Default length (m)', width: 'Default width (m)', height: 'Default height (m)',
    wheel_radius: 'Default wheel radius (m)', wheel_width: 'Default wheel width (m)',
    target_triangles: 'Triangle target (whole model)', triangle_limit: 'Triangle limit',
    wheel_segments: 'Wheel sides', paint: 'Default paint',
  };
  const profile = Object.fromEntries(Object.keys(profileLabels).map((key) => [key,
    key === 'paint' ? h('input', { type: 'color', value: s.profile[key] }) : number(s.profile[key], { step: 'any' })]));
  const rows = [
    ['Port (after restart)', f.port], ['Data folder (after restart)', f.data_folder],
    ['Steps', f.steps], ['Mesh grid (octree)', f.octree], ['Seed', f.seed],
    ['Guidance scale', f.guidance], ['Volume decoder', f.decoder],
    ['"Vary": steps by up to ±', f.vary_steps], ['"Vary": guidance by up to ±', f.vary_guidance],
    ['"Build variation": settings by up to ± (share)', f.vary_build],
    ['Background removal model', f.rembg_model], ['VRAM cap (share of GPU memory)', f.vram_cap],
    ['Job time limit (minutes)', f.job_timeout_minutes],
    ['Live shape previews', f.previews],
    ['Search Wikimedia Commons', f.commons], ['Search Openverse', f.openverse],
    ['Openverse API token (optional)', f.openverse_token],
    ['Contact sent to image sites (optional)', f.contact],
    ['Export folder', f.export_folder],
  ];
  const notice = h('p', { class: 'warn' }, data.restart_needed.length ? `Restart the app to apply: ${data.restart_needed.join(', ')}.` : '');
  show(h('h1', {}, 'Settings'),
    h('form', { class: 'panel', onsubmit: action(async (event) => {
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
    h('div', { class: 'form' }, rows.map(([label, input]) => [h('span', {}, label), h('span', {}, input)])),
    h('h2', { style: 'margin-top:20px' }, 'Game model profile'),
    h('p', { class: 'muted' }, 'Fixed layout: nodes body, wheel_fl, wheel_fr, wheel_rl, wheel_rr; materials paint, glass, trim; x forward, y up, z right, metres.'),
    h('div', { class: 'form' }, Object.entries(profileLabels).map(([key, label]) => [h('span', {}, label), h('span', {}, profile[key])])),
    h('p', {}, h('button', { class: 'primary' }, 'Save')),
    notice,
    h('p', { class: 'muted' }, `Data is stored in ${data.data_path}. Changing the data folder does not move existing files.`)));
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
  generation += 1;
  cleanup.forEach((fn) => fn());
  cleanup = [];
  const [path, query] = location.hash.replace(/^#\/?/, '').split('?');
  const [page, id] = path.split('/');
  const pages = {
    '': homePage,
    search: () => searchPage(new URLSearchParams(query)),
    vehicle: () => vehiclePage(Number(id)),
    jobs: jobsPage,
    job: () => jobPage(Number(id)),
    model: () => {
      const mine = generation;
      return modelPage(Number(id), { show, onCleanup: (fn) => cleanup.push(fn), current: () => mine === generation });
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
