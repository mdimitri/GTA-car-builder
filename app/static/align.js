// Setting the camera of a photo by hand: the 3D mesh under the see-through cutout.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { h, api, action, toast, help } from './util.js';

const DEG = Math.PI / 180;
const MASK_SIDE = 256; // pixels of the long side for the live overlap figure

// The camera of app/lowpoly/camera.py. params: yaw, pitch, roll, ln distance (radii), ln scale, cx, cy.
// Here it is edited as: angles, field of view along the long side, size, and the position of the centre.
const toControls = ([yaw, pitch, roll, logDistance, logScale, cx, cy]) => ({
  yaw: ((yaw / DEG) % 360 + 360) % 360, pitch: pitch / DEG, roll: roll / DEG,
  fov: (2 * Math.atan(1 / (2 * Math.exp(logScale + logDistance)))) / DEG,
  size: Math.exp(logScale), x: cx, y: cy,
});
const toParams = (c) => {
  // changing the field of view moves the camera so that the car keeps its size on the photo
  const distance = 1 / (2 * c.size * Math.tan((c.fov * DEG) / 2));
  return [c.yaw * DEG, c.pitch * DEG, c.roll * DEG, Math.log(Math.min(60, Math.max(1.6, distance))), Math.log(c.size), c.x, c.y];
};

const CONTROLS = [
  ['yaw', 'Turn (yaw)', 0, 360, 0.2, '°', 'Walk around the car.'],
  ['pitch', 'Tilt (pitch)', -45, 70, 0.2, '°', 'Camera higher or lower.'],
  ['roll', 'Roll', -28, 28, 0.2, '°', 'Rotate the picture.'],
  ['fov', 'Field of view', 2, 70, 0.2, '°', 'Strength of the perspective: small is a long lens far away, large a wide lens close up. The car keeps its size.'],
  ['size', 'Size', 0.05, 1.5, 0.001, '', 'How large the car appears.'],
  ['x', 'Left / right', -0.2, 1.2, 0.001, '', 'Position across the picture.'],
  ['y', 'Up / down', -0.2, 1.2, 0.001, '', 'Position down the picture.'],
];

export async function alignPage(jobId, { show, onCleanup, current }) {
  const info = await api(`jobs/${jobId}/camera`);
  if (!current()) return;
  const fitted = info.camera;
  const { width, height, centre, radius } = fitted;
  const back = h('a', { class: 'back', href: `#/vehicle/${info.vehicle_id}` }, '← vehicle');

  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera();
  camera.add(new THREE.DirectionalLight(0xffffff, 1.6));
  scene.add(camera, new THREE.HemisphereLight(0xdfe8ff, 0x303030, 1.4));
  const material = new THREE.MeshStandardMaterial({ color: 0x8d97a6, roughness: 0.7, side: THREE.DoubleSide });
  const flat = new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide });
  const factor = MASK_SIDE / Math.max(width, height);
  const target = new THREE.WebGLRenderTarget(Math.round(width * factor), Math.round(height * factor));
  const pixels = new Uint8Array(target.width * target.height * 4);
  let model = null;
  let mask = null; // the cutout at the small size: true where the car is

  const photo = h('img', { src: `/api/cutouts/${info.cutout_id}/image`, alt: 'cutout photo', draggable: 'false' });
  const stageBox = h('div', { class: 'align-stage', style: `aspect-ratio:${width} / ${height}; max-width:calc(75vh * ${width / height})` },
    renderer.domElement, photo);
  const match = h('b', {}, '…');
  let values = toControls(fitted.params);

  function place() {
    const [yaw, pitch, roll, logDistance, logScale, cx, cy] = toParams(values);
    const toward = new THREE.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), Math.cos(yaw) * Math.cos(pitch));
    const right = new THREE.Vector3(Math.cos(yaw), 0, -Math.sin(yaw));
    const up = new THREE.Vector3().crossVectors(toward, right);
    const rolledRight = right.clone().multiplyScalar(Math.cos(roll)).addScaledVector(up, Math.sin(roll));
    const rolledUp = up.clone().multiplyScalar(Math.cos(roll)).addScaledVector(right, -Math.sin(roll));
    const distance = Math.exp(logDistance) * radius;
    camera.position.fromArray(centre).addScaledVector(toward, distance);
    camera.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(rolledRight, rolledUp, toward));
    camera.updateMatrixWorld();
    const focal = Math.max(width, height) * Math.exp(logScale + logDistance); // pixels of the photo
    const near = Math.max(distance - 2 * radius, distance / 100);
    const far = distance + 2 * radius;
    camera.projectionMatrix.set(
      (2 * focal) / width, 0, 1 - 2 * cx, 0,
      0, (2 * focal) / height, 2 * cy - 1, 0,
      0, 0, -(far + near) / (far - near), (-2 * far * near) / (far - near),
      0, 0, -1, 0);
    camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
  }

  // the overlap (intersection over union) of the mesh outline and the cutout, as the app scores it
  function overlap() {
    if (!model || !mask) return;
    model.traverse((node) => { if (node.isMesh) node.material = flat; });
    renderer.setRenderTarget(target);
    renderer.render(scene, camera);
    renderer.readRenderTargetPixels(target, 0, 0, target.width, target.height, pixels);
    renderer.setRenderTarget(null);
    model.traverse((node) => { if (node.isMesh) node.material = material; });
    let both = 0;
    let either = 0;
    for (let row = 0; row < target.height; row += 1) {
      for (let column = 0; column < target.width; column += 1) {
        const mesh = pixels[4 * ((target.height - 1 - row) * target.width + column) + 3] > 127; // rows come bottom up
        const car = mask[row * target.width + column];
        if (mesh && car) both += 1;
        if (mesh || car) either += 1;
      }
    }
    match.textContent = either ? (both / either).toFixed(3) : '0';
  }

  let waiting = false;
  function draw() {
    if (waiting) return;
    waiting = true;
    requestAnimationFrame(() => {
      waiting = false;
      const w = stageBox.clientWidth;
      if (!w || !model) return;
      renderer.setSize(w, Math.round((w * height) / width), false);
      place();
      overlap();
      renderer.render(scene, camera);
    });
  }

  const inputs = {};
  const write = () => CONTROLS.forEach(([key, , , , step]) => {
    const [range, exact] = inputs[key];
    range.value = values[key];
    if (document.activeElement !== exact) exact.value = Number(values[key].toFixed(step < 0.01 ? 3 : 1));
  });
  const set = (changes) => {
    values = { ...values, ...changes };
    CONTROLS.forEach(([key, , low, high]) => {
      values[key] = key === 'yaw' ? ((values[key] % 360) + 360) % 360 : Math.min(high, Math.max(low, values[key]));
    });
    write();
    draw();
  };
  const sliders = CONTROLS.map(([key, label, low, high, step, unit, tipText]) => {
    const range = h('input', { type: 'range', min: low, max: high, step });
    const exact = h('input', { type: 'number', class: 'exact', min: low, max: high, step });
    range.addEventListener('input', () => set({ [key]: Number(range.value) }));
    exact.addEventListener('change', () => { if (exact.value !== '') set({ [key]: Number(exact.value) }); });
    inputs[key] = [range, exact];
    return h('div', { class: 'align-control' }, h('span', {}, label, ' ', help(tipText)),
      h('span', { class: 'slider' }, range, exact, h('span', { class: 'unit' }, unit)));
  });

  const opacity = h('input', { type: 'range', min: 0, max: 1, step: 0.05, value: 0.55 });
  const showOpacity = () => { photo.style.opacity = opacity.value; };
  opacity.addEventListener('input', showOpacity);
  showOpacity();

  // drag turns and tilts, right drag (or Shift) moves, the wheel changes the size
  stageBox.addEventListener('contextmenu', (event) => event.preventDefault());
  stageBox.addEventListener('wheel', (event) => {
    event.preventDefault();
    set({ size: values.size * (event.deltaY > 0 ? 1 / 1.02 : 1.02) });
  }, { passive: false });
  stageBox.addEventListener('pointerdown', (event) => {
    event.preventDefault();
    const start = { x: event.clientX, y: event.clientY, values: { ...values } };
    const moving = event.button !== 0 || event.shiftKey;
    const fine = event.altKey ? 0.2 : 1;
    stageBox.setPointerCapture(event.pointerId);
    const move = (e) => {
      const dx = (e.clientX - start.x) * fine;
      const dy = (e.clientY - start.y) * fine;
      if (moving) set({ x: start.values.x + dx / stageBox.clientWidth, y: start.values.y + dy / stageBox.clientHeight });
      else set({ yaw: start.values.yaw - dx * 0.25, pitch: start.values.pitch + dy * 0.25 });
    };
    const up = () => { stageBox.removeEventListener('pointermove', move); stageBox.removeEventListener('pointerup', up); };
    stageBox.addEventListener('pointermove', move);
    stageBox.addEventListener('pointerup', up);
  });

  const note = h('div', { class: 'muted' }, fitted.manual ? 'The stored camera was set by hand.' : `The stored camera is the automatic fit (IoU ${fitted.iou}).`);
  const refine = h('button', { onclick: action(async () => {
    note.textContent = 'Refining from here (up to a minute)…';
    const result = await api(`jobs/${jobId}/camera`, { method: 'POST', json: { params: toParams(values), action: 'refine' } });
    set(toControls(result.camera.params));
    note.textContent = `Refined to IoU ${result.camera.iou}. Press Save to keep it.`;
  }) }, 'Refine from here');
  const save = h('button', { class: 'primary', onclick: action(async () => {
    note.textContent = 'Saving and scoring…';
    const result = await api(`jobs/${jobId}/camera`, { method: 'POST', json: { params: toParams(values), action: 'save' } });
    note.textContent = `Saved: IoU ${result.camera.iou}, score ${result.score.total}.`;
    toast('Camera saved.');
  }) }, 'Save this camera');
  const reset = h('button', { onclick: () => set(toControls(fitted.params)) }, 'Reset');

  show(h('div', { class: 'row page-head' }, back, h('h1', {}, `Align the camera by hand: mesh #${jobId}`)),
    h('div', { class: 'align-page' },
      h('div', { class: 'panel' }, stageBox,
        h('div', { class: 'muted' }, 'Drag to turn and tilt, right-drag or Shift-drag to move, mouse wheel to resize; hold Alt for fine steps.')),
      h('div', { class: 'panel' }, h('div', {}, 'Overlap with the cutout (IoU): ', match),
        h('div', { class: 'align-control' }, h('span', {}, 'Photo visibility'), h('span', { class: 'slider' }, opacity)),
        sliders,
        h('div', { class: 'row actions' }, save, refine, reset), note,
        h('p', { class: 'muted' }, 'The saved camera is used for the ranking, for finding which way the car faces and for taking colours from the photo. "Score again" on the vehicle page returns to the automatic fit.'))));
  write();

  const observer = new ResizeObserver(draw);
  observer.observe(stageBox);
  onCleanup(() => {
    observer.disconnect();
    model?.traverse((node) => { if (node.isMesh) node.geometry.dispose(); });
    material.dispose();
    flat.dispose();
    target.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
  });

  const picture = new Image();
  picture.onload = () => {
    const canvas = h('canvas', { width: target.width, height: target.height });
    const pen = canvas.getContext('2d', { willReadFrequently: true });
    pen.drawImage(picture, 0, 0, target.width, target.height);
    const data = pen.getImageData(0, 0, target.width, target.height).data;
    mask = Array.from({ length: target.width * target.height }, (_, i) => data[4 * i + 3] > 127);
    draw();
  };
  picture.src = photo.src;
  try {
    const gltf = await new GLTFLoader().loadAsync(`/api/jobs/${jobId}/model.glb`);
    if (!current()) return;
    model = gltf.scene;
    model.traverse((node) => {
      if (!node.isMesh) return;
      node.geometry.computeVertexNormals();
      node.material = material;
    });
    scene.add(model);
    draw();
  } catch (error) {
    toast(`Could not show the mesh: ${error.message}`, true);
  }
}
