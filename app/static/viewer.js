// GLB viewer for the untextured shape meshes.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

export function createViewer(container) {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  container.append(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe9edf2);
  const camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100);
  camera.add(new THREE.DirectionalLight(0xffffff, 1.6));
  scene.add(camera, new THREE.HemisphereLight(0xdfe8ff, 0x303030, 1.4));
  const controls = new OrbitControls(camera, renderer.domElement);
  const material = new THREE.MeshStandardMaterial({ color: 0x8d97a6, roughness: 0.7, metalness: 0.05, side: THREE.DoubleSide });
  let model = null;
  let alive = true;
  let request = 0;

  function clear() {
    if (!model) return;
    scene.remove(model);
    model.traverse((node) => {
      if (!node.isMesh) return;
      node.geometry.dispose();
      if (node.material !== material) node.material.dispose();
    });
    model = null;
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

  renderer.setAnimationLoop(() => {
    if (!container.isConnected) return;
    controls.update();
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

  return {
    // The size box, wheel outlines and axes of a game model (x forward, y up, z right). null removes them.
    guides(data) {
      clearGuides();
      if (!data) return;
      const { length, width, height } = data.dims;
      guideGroup = new THREE.Group();
      guideGroup.add(new THREE.Box3Helper(new THREE.Box3(
        new THREE.Vector3(-length / 2, 0, -width / 2), new THREE.Vector3(length / 2, height, width / 2)), 0x1f6feb));
      const w = data.wheels;
      for (const x of [w.front_x, w.rear_x]) {
        for (const z of [-w.z, w.z]) {
          const cylinder = new THREE.CylinderGeometry(w.radius, w.radius, w.width, 20);
          cylinder.rotateX(Math.PI / 2);
          const lines = new THREE.LineSegments(new THREE.EdgesGeometry(cylinder, 15), new THREE.LineBasicMaterial({ color: 0xd1242f, depthTest: false }));
          cylinder.dispose();
          lines.position.set(x, w.radius, z);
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
    async load(url, { key, flat = true, fit = false } = {}) {
      const mine = ++request;
      const gltf = await new GLTFLoader().loadAsync(url);
      if (!alive || mine !== request) return;
      clear();
      model = gltf.scene;
      model.traverse((node) => {
        if (!node.isMesh || !flat) return;
        node.geometry.computeVertexNormals();
        node.material = material;
      });
      const centre = new THREE.Vector3();
      let radius = 1.2;
      if (fit) {
        const bounds = new THREE.Box3().setFromObject(model);
        bounds.getCenter(centre);
        radius = bounds.getSize(new THREE.Vector3()).length() / 2;
      }
      scene.add(model);
      if (key !== undefined && key === framed) return;
      framed = key;
      const distance = radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2));
      // front 3/4 view: shape meshes face +Z, game models face +X; up is +Y
      camera.position.set(0.7, 0.35, 0.7).normalize().multiplyScalar(distance).add(centre);
      camera.near = distance / 100;
      camera.far = distance * 10;
      camera.updateProjectionMatrix();
      controls.target.copy(centre);
    },
    wireframe(on) { material.wireframe = on; },
    dispose() {
      alive = false;
      observer.disconnect();
      renderer.setAnimationLoop(null);
      clear();
      clearGuides();
      controls.dispose();
      material.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
    },
  };
}
