// Correcting the parts on a low-poly build in the 3D view: their outlines lie on the car, and the points of the chosen
// one can be dragged. The outlines themselves belong to the outline editor; this only shows them and reports moves.
//
// A point of an outline is (u, v) of one drawing view: side u = x, v = y; front and rear u = distance from the middle
// (z), v = y. On the 3D car the other half is a mirror image, so the handles go to the half you are looking at.
import * as THREE from 'three';

const NOT_MIRRORED = ['wiper', 'exhaust'];
const OUTWARD = { side: [0, 0, 1], front: [1, 0, 0], rear: [-1, 0, 0] };
const SNAP = 0.045; // metres: how near a corner of the mesh must be to take the point

// handlers: select(index, corner), begin() -> what to undo to, move([{ index, points }]), end(before),
//           insert(index, after, point), remove(), undo(), redo()
// The square handles stretch the chosen element, or all elements of its part, keeping the opposite corner.
export function createParts3d({ scene, camera, dom, controls, body }, handlers) {
  const group = new THREE.Group();
  scene.add(group);
  const ray = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const dotGeometry = new THREE.SphereGeometry(1, 16, 12);
  const boxGeometry = new THREE.BoxGeometry(1.7, 1.7, 1.7);
  const isHandle = (node) => node.geometry === dotGeometry || node.geometry === boxGeometry;
  let state = { shapes: [], selected: -1, corner: -1, busy: false, moving: [] };
  let snapping = true;
  let drag = null;
  let pressed = null; // where the button went down, to tell a click from turning the view
  let half = 1;       // the side of the car the camera is on
  let corners = null; // vertices of the body, for snapping
  let baseline = null; // { key, triangles } of the chosen element when it was chosen
  let tally = null;

  const meshes = () => {
    const found = [];
    const root = body();
    if (root) root.traverse((node) => { if (node.isMesh) found.push(node); });
    return found;
  };

  function meshCorners() {
    if (corners) return corners;
    corners = [];
    for (const mesh of meshes()) {
      const at = mesh.geometry.attributes.position;
      for (let i = 0; i < at.count; i += 1) corners.push(new THREE.Vector3().fromBufferAttribute(at, i).applyMatrix4(mesh.matrixWorld));
    }
    return corners;
  }

  const signOf = (shape) => (NOT_MIRRORED.includes(shape.kind) ? 1 : half);

  // The place on the car of a point of a view: the first surface met coming straight from outside.
  function onCar(shape, [u, v]) {
    const out = new THREE.Vector3(...OUTWARD[shape.view]);
    let from;
    if (shape.view === 'side') {
      out.z *= half;
      from = new THREE.Vector3(u, v, 0);
    } else {
      from = new THREE.Vector3(0, v, u * signOf(shape));
    }
    ray.set(from.clone().addScaledVector(out, 12), out.clone().negate());
    const hit = ray.intersectObjects(meshes(), false)[0];
    // off the silhouette: keep it near the car all the same
    const point = hit ? hit.point : from.clone().addScaledVector(out, shape.view === 'side' ? 0.8 : 2);
    return point.addScaledVector(out, 0.012);
  }

  function clear() {
    for (const child of [...group.children]) {
      group.remove(child);
      if (!isHandle(child)) child.geometry.dispose();
      child.material.dispose();
    }
  }

  // the box around the elements that move together, in view coordinates
  function bounds(indices) {
    const points = indices.flatMap((i) => state.shapes[i]?.points || []);
    const us = points.map((p) => p[0]);
    const vs = points.map((p) => p[1]);
    return { u0: Math.min(...us), u1: Math.max(...us), v0: Math.min(...vs), v1: Math.max(...vs) };
  }

  function handle(geometry, at, colour, data) {
    const node = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color: colour, depthTest: false, transparent: true }));
    node.position.copy(at);
    Object.assign(node.userData, data);
    node.renderOrder = 4;
    const edge = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ color: 0x10141a, side: THREE.BackSide, depthTest: false, transparent: true }));
    edge.position.copy(at);
    edge.userData.rim = true;
    edge.renderOrder = 3;
    group.add(node, edge);
  }

  function draw() {
    clear();
    showTriangles();
    state.shapes.forEach((shape, index) => {
      const chosen = index === state.selected;
      const along = !chosen && state.moving.includes(index); // moves with the chosen one
      const closed = shape.kind !== 'door_line';
      const points = closed ? [...shape.points, shape.points[0]] : shape.points;
      const line = [];
      for (let i = 0; i + 1 < points.length; i += 1) {
        const [a, b] = [points[i], points[i + 1]];
        const pieces = Math.max(1, Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / 0.06));
        for (let k = 0; k <= pieces; k += 1) {
          line.push(onCar(shape, [a[0] + ((b[0] - a[0]) * k) / pieces, a[1] + ((b[1] - a[1]) * k) / pieces]));
        }
      }
      const drawn = new THREE.Line(new THREE.BufferGeometry().setFromPoints(line), new THREE.LineBasicMaterial({
        color: chosen ? 0xff2d95 : (along ? 0xff8ac4 : (shape.source ? 0x0b63ce : 0x1c2026)), depthTest: !(chosen || along), transparent: true }));
      drawn.renderOrder = chosen || along ? 3 : 1;
      group.add(drawn);
      if (!chosen) return;
      shape.points.forEach((point, corner) => {
        handle(dotGeometry, onCar(shape, point), corner === state.corner ? 0xff2d95 : 0xffffff, { corner });
      });
      if (shape.kind === 'door_line') return;
      const { u0, u1, v0, v1 } = bounds(state.moving);
      const [du, dv] = [0.05, 0.04]; // outside the outline, clear of its points
      [[u0 - du, v0 - dv], [u1 + du, v0 - dv], [u1 + du, v1 + dv], [u0 - du, v1 + dv]].forEach(([u, v], grip) => {
        handle(boxGeometry, onCar(shape, [shape.view === 'side' ? u : Math.max(0, u), v]), 0xff8ac4, { grip });
      });
    });
    size();
  }

  // handles keep their size on screen whatever the zoom
  function size() {
    for (const node of group.children) {
      if (!isHandle(node)) continue;
      const radius = camera.position.distanceTo(node.position) * 0.0058;
      node.scale.setScalar(node.userData.rim ? radius * 1.35 : radius);
    }
  }

  function aim(event) {
    const box = dom.getBoundingClientRect();
    pointer.set(((event.clientX - box.left) / box.width) * 2 - 1, -((event.clientY - box.top) / box.height) * 2 + 1);
    ray.setFromCamera(pointer, camera);
  }

  // The pointer as a point of the shape's view: on the car where it faces that view, else on the view's own plane.
  function viewPoint(event, shape, anchor) {
    aim(event);
    const hit = ray.intersectObjects(meshes(), false)[0];
    const out = new THREE.Vector3(...OUTWARD[shape.view]);
    const facing = hit && Math.abs(hit.face.normal.clone().transformDirection(hit.object.matrixWorld).dot(out)) > 0.15;
    let place = facing ? hit.point.clone() : null;
    if (!place) {
      const plane = new THREE.Plane().setFromNormalAndCoplanarPoint(
        shape.view === 'side' ? new THREE.Vector3(0, 0, 1) : new THREE.Vector3(1, 0, 0), anchor);
      place = ray.ray.intersectPlane(plane, new THREE.Vector3());
    }
    if (!place) return null;
    if (facing && snapping && !event.altKey) {
      let best = SNAP;
      let found = null;
      for (const corner of meshCorners()) {
        const d = corner.distanceTo(place);
        if (d < best) { best = d; found = corner; }
      }
      if (found) place = found.clone();
    }
    const u = shape.view === 'side' ? place.x : Math.abs(place.z);
    return [Number(u.toFixed(3)), Number(place.y.toFixed(3))];
  }

  const inside = ([u, v], points) => {
    let odd = false;
    points.forEach(([au, av], i) => {
      const [bu, bv] = points[(i + 1) % points.length];
      if ((av > v) !== (bv > v) && u < au + ((v - av) / (bv - av)) * (bu - au)) odd = !odd;
    });
    return odd;
  };
  const toEdge = ([u, v], [au, av], [bu, bv]) => {
    const t = Math.max(0, Math.min(1, ((u - au) * (bu - au) + (v - av) * (bv - av)) / ((bu - au) ** 2 + (bv - av) ** 2 || 1)));
    return Math.hypot(u - au - t * (bu - au), v - av - t * (bv - av));
  };
  const nearestEdge = (point, shape) => {
    const count = shape.points.length - (shape.kind === 'door_line' ? 1 : 0);
    let best = [Infinity, -1];
    for (let i = 0; i < count; i += 1) {
      const d = toEdge(point, shape.points[i], shape.points[(i + 1) % shape.points.length]);
      if (d < best[0]) best = [d, i];
    }
    return best;
  };

  // which view a spot of the car belongs to, and its (u, v) there
  function spot(event) {
    aim(event);
    const hit = ray.intersectObjects(meshes(), false)[0];
    if (!hit) return null;
    const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
    const view = Math.abs(normal.z) > Math.abs(normal.x) ? 'side' : (hit.point.x >= 0 ? 'front' : 'rear');
    return { view, point: [view === 'side' ? hit.point.x : Math.abs(hit.point.z), hit.point.y], hit: hit.point };
  }

  // the smallest outline under the pointer, so that a handle on a door can be picked
  function pick(event) {
    const at = spot(event);
    if (!at) return -1;
    let best = -1;
    let area = Infinity;
    state.shapes.forEach((shape, index) => {
      if (shape.view !== at.view) return;
      const hit = shape.kind === 'door_line' ? nearestEdge(at.point, shape)[0] < 0.045 : inside(at.point, shape.points);
      if (!hit) return;
      const us = shape.points.map((p) => p[0]);
      const vs = shape.points.map((p) => p[1]);
      const size_ = shape.kind === 'door_line' ? 0 : (Math.max(...us) - Math.min(...us)) * (Math.max(...vs) - Math.min(...vs));
      if (size_ < area) { area = size_; best = index; }
    });
    return best;
  }

  function cornerAt(event) {
    aim(event);
    const hit = ray.intersectObjects(group.children.filter((c) => c.userData.corner !== undefined), false)[0];
    return hit ? hit.object.userData.corner : -1;
  }

  function gripAt(event) {
    aim(event);
    const hit = ray.intersectObjects(group.children.filter((c) => c.userData.grip !== undefined), false)[0];
    return hit ? hit.object.userData.grip : -1;
  }

  const rounded = (value) => Number(value.toFixed(3));

  function down(event) {
    if (event.button !== 0 || state.busy) return;
    dom.focus({ preventScroll: true });
    pressed = [event.clientX, event.clientY];
    const shape = state.shapes[state.selected];
    if (!shape) return;
    const corner = cornerAt(event);
    const grip = corner >= 0 ? -1 : gripAt(event);
    const at = corner >= 0 || grip >= 0 ? null : spot(event);
    const whole = at && at.view === shape.view && state.moving.some((i) => {
      const other = state.shapes[i];
      return other.kind === 'door_line' ? nearestEdge(at.point, other)[0] < 0.045 : inside(at.point, other.points);
    });
    if (corner < 0 && grip < 0 && !whole) return;
    controls.enabled = false; // this press moves the outline, not the view
    dom.setPointerCapture(event.pointerId);
    if (corner >= 0) handlers.select(state.selected, corner);
    const originals = state.moving.map((index) => ({ index, points: state.shapes[index].points.map((p) => [...p]) }));
    drag = { corner, grip, box: bounds(state.moving), start: at && at.point, originals, anchor: onCar(shape, shape.points[Math.max(0, corner)]), before: handlers.begin(), moved: false };
  }

  function move(event) {
    if (!drag) return;
    if (!drag.moved && Math.hypot(event.clientX - pressed[0], event.clientY - pressed[1]) < 3) return;
    const shape = state.shapes[state.selected];
    if (!shape) return;
    const now = viewPoint(event, shape, drag.anchor);
    if (!now) return;
    drag.moved = true;
    if (drag.corner >= 0) {
      handlers.move([{ index: state.selected, points: shape.points.map((p, i) => (i === drag.corner ? now : p)) }]);
    } else if (drag.grip >= 0) {
      // the corner opposite the dragged one stays where it is
      const { u0, u1, v0, v1 } = drag.box;
      const left = drag.grip === 0 || drag.grip === 3;
      const low = drag.grip < 2;
      const [fixedU, fixedV] = [left ? u1 : u0, low ? v1 : v0];
      const ku = u1 > u0 ? Math.max(0.08, (now[0] - fixedU) / ((left ? u0 : u1) - fixedU)) : 1;
      const kv = v1 > v0 ? Math.max(0.08, (now[1] - fixedV) / ((low ? v0 : v1) - fixedV)) : 1;
      handlers.move(drag.originals.map(({ index, points }) => ({ index,
        points: points.map(([u, v]) => [rounded(fixedU + (u - fixedU) * ku), rounded(fixedV + (v - fixedV) * kv)]) })));
    } else {
      handlers.move(drag.originals.map(({ index, points }) => ({ index,
        points: points.map(([u, v]) => [rounded(u + now[0] - drag.start[0]), rounded(v + now[1] - drag.start[1])]) })));
    }
  }

  function up(event) {
    const clicked = pressed && Math.hypot(event.clientX - pressed[0], event.clientY - pressed[1]) < 4;
    pressed = null;
    if (drag) {
      const { moved, before, corner, grip } = drag;
      drag = null;
      controls.enabled = true;
      if (moved) handlers.end(before);
      else if (corner < 0 && grip < 0) handlers.select(pick(event), -1);
      return;
    }
    if (clicked && !state.busy && event.button === 0) handlers.select(pick(event), -1);
  }

  function double(event) {
    const shape = state.shapes[state.selected];
    if (!shape || state.busy || cornerAt(event) >= 0 || gripAt(event) >= 0) return;
    const point = viewPoint(event, shape, onCar(shape, shape.points[0]));
    if (!point) return;
    const [distance, after] = nearestEdge(point, shape);
    if (after >= 0 && distance < 0.12) handlers.insert(state.selected, after, point);
  }

  function key(event) {
    const name = event.key.toLowerCase();
    if (name === 'delete' || name === 'backspace') handlers.remove();
    else if (name === 'escape') handlers.select(-1, -1);
    else if ((event.ctrlKey || event.metaKey) && name === 'z') (event.shiftKey ? handlers.redo : handlers.undo)();
    else if ((event.ctrlKey || event.metaKey) && name === 'y') handlers.redo();
    else return;
    event.preventDefault();
  }

  function turned() {
    const side = camera.position.z >= 0 ? 1 : -1;
    if (side !== half) { half = side; draw(); } else size();
  }

  dom.tabIndex = 0;
  // before the orbit controls' own listeners, so that they can be switched off for this press
  dom.addEventListener('pointerdown', down, { capture: true });
  dom.addEventListener('pointermove', move);
  dom.addEventListener('pointerup', up);
  dom.addEventListener('dblclick', double);
  dom.addEventListener('keydown', key);
  controls.addEventListener('change', turned);
  half = camera.position.z >= 0 ? 1 : -1;

  // The triangles of the car with their middle inside the given elements, seen from their view: id -> corners, normal.
  function membership(indices) {
    const chosen = indices.map((i) => state.shapes[i]).filter((s) => s && s.kind !== 'door_line');
    const found = new Map();
    const [a, b, c, centre, normal, edge] = [0, 1, 2, 3, 4, 5].map(() => new THREE.Vector3());
    (chosen.length ? meshes() : []).forEach((mesh, number) => {
      const at = mesh.geometry.attributes.position;
      const order = mesh.geometry.index;
      for (let i = 0; i < (order ? order.count : at.count); i += 3) {
        [a, b, c].forEach((corner, k) => corner.fromBufferAttribute(at, order ? order.getX(i + k) : i + k).applyMatrix4(mesh.matrixWorld));
        normal.subVectors(b, a).cross(edge.subVectors(c, a)).normalize();
        centre.copy(a).add(b).add(c).divideScalar(3);
        const hit = chosen.some((shape) => {
          if (shape.view === 'side') return normal.z * half > 0.2 && centre.z * half > 0 && inside([centre.x, centre.y], shape.points);
          const way = shape.view === 'front' ? 1 : -1;
          return normal.x * way > 0.2 && centre.x * way > 0 && inside([Math.abs(centre.z), centre.y], shape.points)
            && (NOT_MIRRORED.includes(shape.kind) || centre.z * half >= 0);
        });
        if (hit) found.set(`${number}:${i}`, { corners: [a.clone(), b.clone(), c.clone()], normal: normal.clone() });
      }
    });
    return found;
  }

  // The edges of the chosen element's triangles on the car. Against what it had when it was chosen: green for added
  // ones, red for removed ones, pink for the rest.
  function showTriangles() {
    tally = null;
    const shape = state.shapes[state.selected];
    if (!shape || shape.kind === 'door_line') { baseline = null; return; }
    const now = membership(state.moving);
    const key = `${half} ${state.selected} ${state.moving.join()}`;
    if (baseline?.key !== key) baseline = { key, triangles: now };
    const sets = {
      kept: [...now].filter(([id]) => baseline.triangles.has(id)),
      added: [...now].filter(([id]) => !baseline.triangles.has(id)),
      removed: [...baseline.triangles].filter(([id]) => !now.has(id)),
    };
    tally = { count: now.size, added: sets.added.length, removed: sets.removed.length };
    for (const [name, colour] of [['kept', 0xff2d95], ['removed', 0xd11a1a], ['added', 0x0f9d3a]]) {
      const points = [];
      for (const [, { corners: own, normal }] of sets[name]) {
        const [a, b, c] = own.map((p) => p.clone().addScaledVector(normal, 0.004));
        points.push(a, b, b, c, c, a);
      }
      if (!points.length) continue;
      const lines = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(points),
        new THREE.LineBasicMaterial({ color: colour, transparent: true, opacity: name === 'kept' ? 0.65 : 1 }));
      lines.renderOrder = 2;
      group.add(lines);
    }
  }

  return {
    // { shapes, selected, corner, busy, moving: indices that move and resize together }
    set(next) {
      state = { ...next, moving: next.moving || [] };
      draw();
    },
    // { count, added, removed } of the chosen element's triangles, or null
    tally: () => tally,
    snap(on) { snapping = on; },
    // the mesh was loaded anew
    refit() {
      corners = null;
      baseline = null; // other triangles now
      half = camera.position.z >= 0 ? 1 : -1;
      draw();
    },
    dispose() {
      dom.removeEventListener('pointerdown', down, { capture: true });
      dom.removeEventListener('pointermove', move);
      dom.removeEventListener('pointerup', up);
      dom.removeEventListener('dblclick', double);
      dom.removeEventListener('keydown', key);
      controls.removeEventListener('change', turned);
      controls.enabled = true;
      clear();
      dotGeometry.dispose();
      boxGeometry.dispose();
      scene.remove(group);
    },
  };
}
