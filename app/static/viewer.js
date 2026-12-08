// GLB viewer for the untextured shape meshes, the error heat map and the detail brush.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { createLooks } from './looks.js';
import { createGameLook } from './gamelook.js';
import { createParts3d } from './parts3d.js';
import { PART_COLOURS } from './util.js';

export function createViewer(container) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe9edf2);
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100);
  const headlight = new THREE.DirectionalLight(0xffffff, 1.6); // travels with the camera
  camera.add(headlight);
  const ambient = new THREE.HemisphereLight(0xdfe8ff, 0x303030, 1.4);
  const sun = new THREE.DirectionalLight(0xfff4e6, 2.6); // stays put while the view turns
  sun.visible = false;
  scene.add(camera, ambient, sun);
  const controls = new OrbitControls(camera, renderer.domElement);
  const usualButtons = { ...controls.mouseButtons };
  const material = new THREE.MeshStandardMaterial({ color: 0x8d97a6, roughness: 0.7, metalness: 0.05, side: THREE.DoubleSide });
  let model = null;
  let alive = true;
  let request = 0;
  let mode = 'shaded'; // 'shaded', 'edges' (shaded with the triangles drawn on top) or 'wire'
  const edgeMaterial = new THREE.LineBasicMaterial({ color: 0x10141a, transparent: true, opacity: 0.55 });

  // ---------------------------------------------------------------- surfaces and the movable light
  const looks = createLooks(renderer);
  const lookMaterials = Object.values(looks.materials);
  const partMaterials = new Map(); // part name -> flat colour, for the "part colours" surface
  const isLook = (surface) => lookMaterials.includes(surface) || [...partMaterials.values()].includes(surface);
  function partMaterial(name) {
    if (!name) return undefined; // a mesh without part tags keeps its own surface
    if (!partMaterials.has(name)) {
      partMaterials.set(name, new THREE.MeshStandardMaterial({
        color: PART_COLOURS[name] || '#ff00ff', roughness: 0.8, metalness: 0, side: THREE.DoubleSide }));
    }
    return partMaterials.get(name);
  }
  let look = 'original';
  let facets = false;
  let lamp = { on: false, direction: 45, height: 35, power: 1, spin: false };
  const BACKGROUND = scene.background.clone();
  const gameLook = createGameLook(scene); // for builds in the game's file layout
  let toldGame = () => {};

  function eachSurface(fn) {
    if (model) model.traverse((node) => { if (node.isMesh) fn(node); });
  }

  // the chosen surface replaces the mesh's own material, which is kept to be put back; not while painting
  function applyLook() {
    if (painting || (parts && look === 'parts')) return; // while correcting parts their outlines must show
    eachSurface((node) => {
      // the part tag is a glTF primitive's "extras", which the loader keeps on the geometry
      const wanted = look === 'parts' ? partMaterial(node.geometry.userData.part) : looks.materials[look];
      const replaced = isLook(node.material);
      if (wanted) {
        if (!replaced) node.userData.own = node.material;
        node.material = wanted;
      } else if (replaced) node.material = node.userData.own;
    });
    applyFacets();
  }

  function applyFacets() {
    eachSurface((node) => {
      const surface = node.material;
      if (!surface.isMeshStandardMaterial && !surface.isMeshNormalMaterial) return;
      surface.userData.smooth ??= !surface.flatShading;
      const flat = facets || !surface.userData.smooth;
      if (Boolean(surface.flatShading) !== flat) {
        surface.flatShading = flat;
        surface.needsUpdate = true;
      }
    });
  }

  function placeSun() {
    const around = THREE.MathUtils.degToRad(lamp.direction);
    const high = THREE.MathUtils.degToRad(lamp.height);
    sun.position.set(Math.cos(high) * Math.cos(around), Math.sin(high), Math.cos(high) * Math.sin(around)).multiplyScalar(10);
    looks.turnRoom(-around);
  }

  function applyMode() {
    if (!model) return;
    const meshes = [];
    model.traverse((node) => { if (node.isMesh) meshes.push(node); });
    for (const node of meshes) {
      const surface = node.material;
      surface.wireframe = mode === 'wire';
      surface.polygonOffset = mode === 'edges'; // pushes the surface back so that the lines stay visible
      surface.polygonOffsetFactor = 1;
      surface.polygonOffsetUnits = 1;
      let lines = node.getObjectByName('edges');
      if (mode === 'edges' && !lines) {
        lines = new THREE.LineSegments(new THREE.WireframeGeometry(node.geometry), edgeMaterial);
        lines.name = 'edges';
        lines.raycast = () => {}; // the detail brush aims at the surface
        node.add(lines);
      }
      if (lines) lines.visible = mode === 'edges';
    }
  }

  // ---------------------------------------------------------------- outlines shown on the prepared mesh
  // One picture per drawing view, looked up in the shader by the direction a surface faces.
  const sheets = ['side', 'front', 'rear'].map(() => {
    const canvas = document.createElement('canvas');
    canvas.width = 1024;
    canvas.height = 512;
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    return { canvas, texture, bounds: new THREE.Vector4(0, 0, 1, 1) };
  });
  const decalled = material.clone();
  decalled.onBeforeCompile = (shader) => {
    ['Side', 'Front', 'Rear'].forEach((name, i) => {
      shader.uniforms[`map${name}`] = { value: sheets[i].texture };
      shader.uniforms[`box${name}`] = { value: sheets[i].bounds };
    });
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vAt; varying vec3 vFacing;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvAt = position; vFacing = normal;');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
        varying vec3 vAt; varying vec3 vFacing;
        uniform sampler2D mapSide, mapFront, mapRear; uniform vec4 boxSide, boxFront, boxRear;
        vec4 sheet(sampler2D map, vec4 box, vec2 at) {
          vec2 uv = (at - box.xy) / (box.zw - box.xy);
          if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) return vec4(0.0);
          return texture2D(map, uv);
        }`)
      .replace('#include <color_fragment>', `#include <color_fragment>
        vec3 way = normalize(vFacing);
        vec4 mark = vec4(0.0);
        if (abs(way.z) > 0.2) mark = sheet(mapSide, boxSide, vAt.xy);
        vec4 other = vec4(0.0);
        if (way.x > 0.2 && vAt.x > 0.0) other = sheet(mapFront, boxFront, vec2(abs(vAt.z), vAt.y));
        if (way.x < -0.2 && vAt.x < 0.0) other = sheet(mapRear, boxRear, vec2(abs(vAt.z), vAt.y));
        if (other.a > 0.5 && (mark.a < 0.5 || abs(way.x) > abs(way.z))) mark = other;
        if (mark.a > 0.5) diffuseColor.rgb = mark.rgb;`);
  };
  let showElements = false;
  let parts = null; // the editor of parts on a build
  // only the body carries outlines: a wheel's own coordinates would pick up marks meant for elsewhere
  const bodyNode = () => model && (model.getObjectByName('body') || model);
  const isBody = (node) => {
    const root = bodyNode();
    for (let at = node; at; at = at.parent) if (at === root) return true;
    return false;
  };

  // what the build cuts away around the wheels, tinted red (the same rule as cut_wheels in align.py)
  const cut = {
    front: { value: new THREE.Vector3() }, rear: { value: new THREE.Vector3() },
    inner: { value: 0 }, below: { value: 0 },
  };
  const cutting = material.clone();
  cutting.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, { cutFront: cut.front, cutRear: cut.rear, cutInner: cut.inner, cutBelow: cut.below });
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vAt;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvAt = position;');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', `#include <common>
        varying vec3 vAt; uniform vec3 cutFront, cutRear; uniform float cutInner, cutBelow;
        bool inCut(vec3 axle) {
          vec2 d = vAt.xy - axle.xy;
          if (cutBelow > 0.5) d.y = max(d.y, 0.0);
          return length(d) < axle.z;
        }`)
      .replace('#include <color_fragment>', `#include <color_fragment>
        if (abs(vAt.z) > cutInner && (inCut(cutFront) || inCut(cutRear))) diffuseColor.rgb = vec3(0.75, 0.05, 0.04);`);
  };
  let showCut = false;

  function applyElements() {
    if (!model || !model.userData.flat) return;
    model.traverse((node) => {
      if (node.isMesh) node.material = showElements && isBody(node) ? decalled : (showCut ? cutting : material);
    });
    applyLook();
    applyMode();
  }

  function clear() {
    if (!model) return;
    scene.remove(model);
    model.traverse((node) => {
      if (!node.isMesh) return;
      if (isLook(node.material)) node.material = node.userData.own;
      node.geometry.dispose();
      const lines = node.getObjectByName('edges');
      if (lines) lines.geometry.dispose();
      if (![material, decalled, cutting].includes(node.material)) node.material.dispose();
    });
    model = null;
    gameLook.leave();
    toldGame(false);
  }

  function resize() {
    const { clientWidth: w, clientHeight: h } = container;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = '100%';
    renderer.domElement.style.height = '100%';
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();

  let before = 0;
  renderer.setAnimationLoop((time) => {
    const passed = Math.min(0.1, (time - before) / 1000);
    before = time;
    if (!container.isConnected) return;
    if (lamp.on && lamp.spin) {
      lamp.direction = (lamp.direction + 40 * passed) % 360;
      placeSun();
    }
    controls.update();
    scene.background.copy(BACKGROUND);
    gameLook.frame(time / 1000, camera, lamp, look === 'original' && mode !== 'wire' && !painting, scene.background);
    renderer.render(scene, camera);
  });

  let framed = null; // which job the camera was set for: previews and the result share one view
  let guideGroup = null;

  function clearGuides() {
    if (!guideGroup) return;
    scene.remove(guideGroup);
    guideGroup.traverse((node) => { if (node.geometry) node.geometry.dispose(); if (node.material) node.material.dispose(); });
    guideGroup = null;
  }

  function frame(object, key, fit) {
    const centre = new THREE.Vector3();
    let radius = 1.2;
    if (fit) {
      const bounds = new THREE.Box3().setFromObject(object);
      bounds.getCenter(centre);
      radius = bounds.getSize(new THREE.Vector3()).length() / 2;
    }
    if (key !== undefined && key === framed) return;
    framed = key;
    const distance = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2));
    // front 3/4 view: shape meshes face +Z, game models face +X; up is +Y
    camera.position.set(0.7, 0.35, 0.7).normalize().multiplyScalar(distance).add(centre);
    camera.near = distance / 100;
    camera.far = distance * 10;
    camera.updateProjectionMatrix();
    controls.target.copy(centre);
  }

  // ---------------------------------------------------------------- the detail brush
  let painting = null; // { half vertices, weights, geometry, brush(), changed() }
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const cursorGeometry = new THREE.SphereGeometry(1, 24, 16);
  const cursorMaterial = new THREE.MeshBasicMaterial({ color: 0x1c2026, wireframe: true, transparent: true, opacity: 0.18 });
  const cursors = [new THREE.Mesh(cursorGeometry, cursorMaterial), new THREE.Mesh(cursorGeometry, cursorMaterial)];
  cursors.forEach((c) => { c.visible = false; scene.add(c); });
  const srgb = (r, g, b) => new THREE.Color().setRGB(r, g, b, THREE.SRGBColorSpace);
  const NEUTRAL = srgb(0.66, 0.69, 0.74);
  const MORE = srgb(0.86, 0.24, 0.08);
  const LESS = srgb(0.1, 0.38, 0.85);

  // the colour stops of the error heat map, as in app/lowpoly/error.py; painted areas are tinted purple or white
  const HEAT_STOPS = [[44, 82, 190], [30, 170, 200], [80, 190, 80], [240, 210, 50], [210, 40, 40]]
    .map(([r, g, b]) => srgb(r / 255, g / 255, b / 255));
  const HEAT_MORE = srgb(0.55, 0.1, 0.75);
  const HEAT_LESS = srgb(0.96, 0.96, 0.96);
  const HEAT_NONE = srgb(0.45, 0.46, 0.48);

  function recolour(indices) {
    const { weights, count, geometry, heat } = painting;
    const colours = geometry.attributes.color;
    const colour = new THREE.Color();
    for (const i of indices) {
      const w = weights[i];
      if (heat) {
        const mm = heat.mm[i];
        if (mm < 0) colour.copy(HEAT_NONE);
        else {
          const t = Math.min(1, mm / heat.scale_mm) * (HEAT_STOPS.length - 1);
          const low = Math.min(HEAT_STOPS.length - 2, Math.floor(t));
          colour.copy(HEAT_STOPS[low]).lerp(HEAT_STOPS[low + 1], t - low);
        }
        if (w) colour.lerp(w > 0 ? HEAT_MORE : HEAT_LESS, 0.2 + 0.35 * Math.min(1, Math.abs(w))); // the error shows through
      } else colour.copy(NEUTRAL).lerp(w > 0 ? MORE : LESS, Math.min(1, Math.abs(w)));
      colours.setXYZ(i, colour.r, colour.g, colour.b);
      colours.setXYZ(i + count, colour.r, colour.g, colour.b); // the mirrored half shows the same
    }
    colours.needsUpdate = true;
  }

  function hit(event) {
    const box = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - box.left) / box.width) * 2 - 1, -((event.clientY - box.top) / box.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const found = raycaster.intersectObject(model, true);
    return found.length ? found[0].point : null;
  }

  function showCursor(point) {
    const { radius } = painting.brush();
    cursors.forEach((cursor, side) => {
      cursor.visible = Boolean(point);
      if (!point) return;
      cursor.position.set(point.x, point.y, side ? -point.z : point.z);
      cursor.scale.setScalar(radius);
    });
  }

  function stamp(point) {
    const { mode, radius, strength } = painting.brush();
    const { half, weights, count } = painting;
    const z = Math.abs(point.z); // painting either side paints both
    const touched = [];
    for (let i = 0; i < count; i += 1) {
      const dx = half[3 * i] - point.x;
      const dy = half[3 * i + 1] - point.y;
      const dz = half[3 * i + 2] - z;
      const squared = dx * dx + dy * dy + dz * dz;
      if (squared >= radius * radius) continue;
      const falloff = Math.min(1, 2 * (1 - Math.sqrt(squared) / radius)); // full in the inner half
      const before = weights[i];
      if (mode === 'more') weights[i] = Math.max(before, strength * falloff);
      else if (mode === 'less') weights[i] = Math.min(before, -strength * falloff);
      else weights[i] = before * (1 - strength * falloff);
      if (Math.abs(weights[i]) < 0.02) weights[i] = 0;
      if (weights[i] !== before) touched.push(i);
    }
    if (touched.length) {
      recolour(touched);
      painting.dirty = true;
    }
  }

  let stroking = false;
  const move = (event) => {
    if (!painting) return;
    const point = hit(event);
    showCursor(point);
    if (stroking && point) stamp(point);
  };
  const down = (event) => {
    if (!painting || event.button !== 0) return;
    const point = hit(event);
    if (!point) return;
    stroking = true;
    renderer.domElement.setPointerCapture(event.pointerId);
    stamp(point);
  };
  const up = () => {
    if (!stroking) return;
    stroking = false;
    if (painting && painting.dirty) {
      painting.dirty = false;
      painting.changed(painting.weights);
    }
  };
  renderer.domElement.addEventListener('pointermove', move);
  renderer.domElement.addEventListener('pointerdown', down);
  renderer.domElement.addEventListener('pointerup', up);
  renderer.domElement.addEventListener('pointerleave', () => cursors.forEach((c) => { c.visible = false; }));

  function stopPainting() {
    if (!painting) return;
    up();
    painting = null;
    stroking = false;
    cursors.forEach((c) => { c.visible = false; });
    controls.mouseButtons = { ...usualButtons };
  }

  return {
    // The size box, wheel outlines and axes of a game model (x forward, y up, z right). null removes them.
    guides(data) {
      clearGuides();
      showCut = Boolean(data);
      if (data) {
        const w = data.wheels;
        cut.front.value.set(w.front_x, w.front_y, w.radius * w.cut_scale);
        cut.rear.value.set(w.rear_x, w.rear_y, w.rear_radius * w.cut_scale);
        cut.inner.value = w.z - w.width / 2 - w.cut_depth;
        cut.below.value = w.cut_below;
      }
      applyElements();
      if (!data) return;
      const { length, width, height } = data.dims;
      guideGroup = new THREE.Group();
      guideGroup.add(new THREE.Box3Helper(new THREE.Box3(
        new THREE.Vector3(-length / 2, 0, -width / 2), new THREE.Vector3(length / 2, height, width / 2)), 0x1f6feb));
      const w = data.wheels;
      for (const [x, y, radius] of [[w.front_x, w.front_y, w.radius], [w.rear_x, w.rear_y, w.rear_radius]]) {
        for (const z of [-w.z, w.z]) {
          const cylinder = new THREE.CylinderGeometry(radius, radius, w.width, 20);
          cylinder.rotateX(Math.PI / 2);
          const lines = new THREE.LineSegments(new THREE.EdgesGeometry(cylinder, 15), new THREE.LineBasicMaterial({ color: 0xd1242f, depthTest: false }));
          cylinder.dispose();
          lines.position.set(x, y, z);
          guideGroup.add(lines);
        }
      }
      const axes = new THREE.AxesHelper(0.5);
      axes.position.set(length / 2 + 0.1, 0, 0);
      guideGroup.add(axes, new THREE.GridHelper(8, 16, 0xaab2bd, 0xcdd3da));
      scene.add(guideGroup);
    },
    // Shape meshes live in a box of about +-1 around the origin, so they are never re-centred:
    // a growing preview stays in place and the camera is only set when the key changes.
    // unlit shows the vertex colours exactly (the heat map); plain shows a build in one grey, not as in the game.
    async load(url, { key, flat = true, fit = false, unlit = false, plain = false } = {}) {
      const mine = ++request;
      const gltf = await new GLTFLoader().loadAsync(url);
      if (!alive || mine !== request) return;
      stopPainting();
      clear();
      model = gltf.scene;
      const info = gltf.asset?.extras;
      const asGame = !unlit && !plain && info?.format === 'game';
      if (asGame) gameLook.dress(model, info);
      model.traverse((node) => {
        if (!node.isMesh) return;
        if (unlit) {
          node.material.dispose();
          node.material = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide });
        } else if (flat && !asGame) {
          node.geometry.computeVertexNormals();
          node.material = material;
        }
      });
      model.userData.flat = flat && !unlit && !asGame;
      model.traverse((node) => { if (node.isMesh && !node.geometry.attributes.normal) node.geometry.computeVertexNormals(); });
      looks.fit(model);
      applyElements();
      applyLook();
      applyMode();
      scene.add(model);
      frame(model, key, fit);
      toldGame(asGame);
      if (parts) {
        model.updateMatrixWorld(true);
        parts.refit();
      }
    },
    // data: { vertices, faces (flat arrays of the half mesh), weights }. brush() -> { mode, radius, strength }.
    // changed(weights) is called after every stroke. Left button paints, right button turns the view.
    paint(data, { brush, changed, key }) {
      request += 1; // a mesh still loading must not replace the one being painted
      stopPainting();
      clear();
      const count = data.vertices.length / 3;
      const positions = new Float32Array(count * 6);
      positions.set(data.vertices);
      for (let i = 0; i < count; i += 1) {
        positions.set([data.vertices[3 * i], data.vertices[3 * i + 1], -data.vertices[3 * i + 2]], 3 * (count + i));
      }
      const indices = new Uint32Array(data.faces.length * 2);
      indices.set(data.faces);
      for (let i = 0; i < data.faces.length; i += 3) {
        indices.set([data.faces[i] + count, data.faces[i + 2] + count, data.faces[i + 1] + count], data.faces.length + i);
      }
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      geometry.setAttribute('color', new THREE.BufferAttribute(new Float32Array(count * 6), 3));
      geometry.setIndex(new THREE.BufferAttribute(indices, 1));
      geometry.computeVertexNormals();
      model = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
        vertexColors: true, flatShading: true, roughness: 0.75, metalness: 0.02, side: THREE.DoubleSide }));
      applyMode();
      scene.add(model);
      painting = { half: data.vertices, weights: Array.from(data.weights), count, geometry, brush, changed, dirty: false };
      recolour(painting.weights.keys());
      controls.mouseButtons = { LEFT: null, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
      frame(model, key, true);
      return {
        // { mm: per vertex (-1 = cut away), scale_mm } colours the mesh by the error; null shows the painting alone
        heat(data2) {
          if (!painting) return;
          painting.heat = data2;
          recolour(painting.weights.keys());
        },
        weights: () => (painting ? Array.from(painting.weights) : []),
        set(weights) {
          if (!painting) return;
          painting.weights = Array.from(weights);
          recolour(painting.weights.keys());
          painting.changed(painting.weights);
        },
        clear() {
          if (!painting) return;
          painting.weights.fill(0);
          recolour(painting.weights.keys());
          painting.changed(painting.weights);
        },
      };
    },
    // Editing parts on the shown build: handlers as parts3d.js says, or null to end. Returns the editor.
    partsEditor(handlers) {
      if (!handlers) {
        if (parts) parts.dispose();
        parts = null;
      } else if (!parts) {
        parts = createParts3d({ scene, camera, dom: renderer.domElement, controls, body: bodyNode }, handlers);
      }
      return parts;
    },
    // 'shaded', 'edges' or 'wire'
    display(wanted) {
      mode = wanted;
      applyMode();
    },
    // a key of createLooks().materials or 'original'; facets shows every triangle flat
    surface(wanted, flat) {
      look = wanted;
      facets = flat;
      applyLook();
      applyMode();
    },
    // { hour, colour, blink, plates }; shown(true or false) is told whether a model drawn as in the game is in the view
    game(wanted, shown) {
      gameLook.set(wanted);
      toldGame = shown;
      shown(gameLook.active());
    },
    // { on, direction (degrees around), height (degrees up), power, spin }
    light(wanted) {
      lamp = { ...wanted, direction: wanted.spin && lamp.spin ? lamp.direction : wanted.direction };
      sun.visible = lamp.on;
      headlight.visible = !lamp.on;
      ambient.intensity = lamp.on ? 0.45 : 1.4;
      sun.intensity = 2.6 * lamp.power;
      placeSun();
    },
    // items: { side: [{ colour, points }], front: [...], rear: [...] } drawn onto the prepared mesh, with the
    // bounds of each drawing view; null shows the plain mesh again.
    elements(items, views) {
      showElements = Boolean(items);
      if (items) {
        ['side', 'front', 'rear'].forEach((name, i) => {
          const { canvas, texture, bounds } = sheets[i];
          const [u0, v0, u1, v1] = views[name];
          bounds.set(u0, v0, u1, v1);
          const pen = canvas.getContext('2d');
          pen.clearRect(0, 0, canvas.width, canvas.height);
          for (const { colour, edge, points } of items[name]) {
            pen.beginPath();
            points.forEach(([u, v], k) => {
              const x = ((u - u0) / (u1 - u0)) * canvas.width;
              const y = ((v1 - v) / (v1 - v0)) * canvas.height;
              if (k) pen.lineTo(x, y); else pen.moveTo(x, y);
            });
            pen.closePath();
            pen.fillStyle = colour;
            pen.fill();
            if (edge) {
              pen.strokeStyle = edge;
              pen.lineWidth = 3;
              pen.stroke();
            }
          }
          texture.needsUpdate = true;
        });
      }
      applyElements();
    },
    // A standard view at the present distance. ahead: "x" for game models, "z" for shape meshes.
    look(name, ahead = 'x') {
      const front = ahead === 'x' ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(0, 0, 1);
      const up = new THREE.Vector3(0, 1, 0);
      const right = new THREE.Vector3().crossVectors(front, up);
      const way = {
        front: front.clone(), rear: front.clone().negate(), side: right.clone(),
        top: up.clone().addScaledVector(front, -0.001),
        iso: front.clone().add(right).addScaledVector(up, 0.5),
      }[name];
      const distance = camera.position.distanceTo(controls.target);
      camera.position.copy(way.normalize().multiplyScalar(distance).add(controls.target));
      controls.update();
    },
    dispose() {
      if (parts) parts.dispose();
      parts = null;
      stopPainting();
      alive = false;
      observer.disconnect();
      renderer.setAnimationLoop(null);
      clear();
      clearGuides();
      controls.dispose();
      looks.dispose();
      partMaterials.forEach((m) => m.dispose());
      gameLook.dispose();
      material.dispose();
      decalled.dispose();
      cutting.dispose();
      edgeMaterial.dispose();
      sheets.forEach((sheet) => sheet.texture.dispose());
      cursorGeometry.dispose();
      cursorMaterial.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    },
  };
}
