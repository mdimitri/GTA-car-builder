// A car drawn the way the game (mdimitri/Skopje-242) draws it: its car shader (src/gl3d.py CAR_VS / CAR_FS and
// gloss_frame), sun and night (src/sunshadow.py, src/clock.py), and the plates, lamp glows and blinkers it adds itself
// (src/livery.py, src/night.py, src/render.py). Not drawn: generated surface textures, wear, dents, liveries.
import * as THREE from 'three';

const GLASS = [36, 48, 62];
const SHADE_MAX = 1.07;
const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
const unit = (v) => { const n = Math.hypot(...v) || 1; return v.map((x) => x / n); };
const clamp = (x, low = 0, high = 1) => Math.max(low, Math.min(high, x));

// ---------------------------------------------------------------- the sky and the light at an hour
const LAT = THREE.MathUtils.degToRad(41.9973);
const DECL = THREE.MathUtils.degToRad(18);
const DARK = [[0, 1], [5, 1], [6.5, 0.45], [7.5, 0], [17.5, 0], [18.5, 0.3], [20, 0.85], [21, 1], [24, 1]];
const SUN_COLOURS = [[-2, [1, 0.34, 0.12]], [3.5, [1, 0.48, 0.18]], [10, [1, 0.68, 0.34]], [20, [1, 0.85, 0.64]],
  [36, [1, 0.96, 0.88]], [58, [1, 0.99, 0.96]]];

function darkness(hour) {
  for (let i = 1; i < DARK.length; i += 1) {
    const [h0, d0] = DARK[i - 1];
    const [h1, d1] = DARK[i];
    if (hour <= h1) return d0 + (d1 - d0) * clamp((hour - h0) / (h1 - h0));
  }
  return 1;
}

// world axes of the game: x east, y up, z south; the car in the view heads east
function sunAt(hour) {
  const turn = THREE.MathUtils.degToRad(15 * (hour - 13));
  const se = Math.sin(LAT) * Math.sin(DECL) + Math.cos(LAT) * Math.cos(DECL) * Math.cos(turn);
  const e = Math.asin(clamp(se, -1, 1));
  const ce = Math.cos(e);
  const az = Math.atan2((-Math.cos(DECL) * Math.sin(turn)) / ce, (Math.sin(DECL) - se * Math.sin(LAT)) / (ce * Math.cos(LAT)));
  const shown = Math.max(e, THREE.MathUtils.degToRad(7));
  return { towards: [Math.cos(shown) * Math.sin(az), Math.sin(shown), -Math.cos(shown) * Math.cos(az)], elevation: e };
}

function sunColour(degrees) {
  if (degrees <= SUN_COLOURS[0][0]) return SUN_COLOURS[0][1];
  for (let i = 1; i < SUN_COLOURS.length; i += 1) {
    const [d0, c0] = SUN_COLOURS[i - 1];
    const [d1, c1] = SUN_COLOURS[i];
    if (degrees <= d1) {
      const t = (degrees - d0) / (d1 - d0);
      return mix(c0, c1, t * t * (3 - 2 * t));
    }
  }
  return SUN_COLOURS[SUN_COLOURS.length - 1][1];
}

// lamp: { on, direction, height } of the viewer's Light button, which then stands in for the sun
export function skyAt(hour, lamp) {
  const { towards, elevation } = sunAt(hour);
  const dark = darkness(hour);
  let sun = towards;
  if (lamp && lamp.on) {
    const around = THREE.MathUtils.degToRad(lamp.direction);
    const high = THREE.MathUtils.degToRad(lamp.height);
    sun = [Math.cos(high) * Math.cos(around), Math.sin(high), Math.cos(high) * Math.sin(around)];
  }
  const low = 1 - Math.min(1, Math.max(0, sun[1]) / 0.35);
  const sunc = sunColour(THREE.MathUtils.radToDeg(elevation));
  const zenith = mix(mix([0.36, 0.55, 0.82], [0.28, 0.30, 0.50], low), [0.03, 0.05, 0.10], dark);
  const horizon = mix(mix([0.76, 0.84, 0.92], [sunc[0], sunc[1] * 0.92, sunc[2] * 0.85], low), [0.10, 0.12, 0.18], dark);
  const warm = clamp((THREE.MathUtils.degToRad(26) - elevation) / THREE.MathUtils.degToRad(24)) * 0.44 * Math.max(0, 1 - dark * 0.9);
  const day = sunc.map((v) => 1 + (v - 1) * warm);
  const night = [175, 160, 100].map((v) => 1 - (dark * v) / 255);
  return {
    dark, zenith, horizon,
    ground: mix([0.33, 0.32, 0.30], [0.05, 0.05, 0.06], dark),
    light: dark < 0.5 || (lamp && lamp.on) ? sun : unit([0.35, 0.75, -0.55]),
    colour: mix(sunc, [0.55, 0.62, 0.80], dark),
    strength: dark < 0.5 ? 1 - dark : 0.35 * dark,
    tint: mix(day, night, clamp(dark)), // the game multiplies the whole picture by this
  };
}

// ---------------------------------------------------------------- the car shader
const VERTEX = `
attribute float tag;
varying vec3 vColour; varying vec3 vWorld; varying vec3 vSmooth; varying float vTag;
void main() {
  vColour = color;
  vTag = tag;
  vec4 world = modelMatrix * vec4(position, 1.0);
  vWorld = world.xyz;
  vSmooth = mat3(modelMatrix) * normal;
  gl_Position = projectionMatrix * viewMatrix * world;
}`;

const FRAGMENT = `
varying vec3 vColour; varying vec3 vWorld; varying vec3 vSmooth; varying float vTag;
uniform vec3 multiply, tint, skyZ, skyH, grnd, lightC, lightD;
uniform float strength;
float cloudNoise(vec3 p) {
  vec3 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float n = dot(i, vec3(17.0, 59.0, 113.0));
  vec4 a = fract(sin(n + vec4(0.0, 17.0, 59.0, 76.0)) * 43758.5453);
  vec4 b = fract(sin(n + vec4(113.0, 130.0, 172.0, 189.0)) * 43758.5453);
  return mix(mix(mix(a.x, a.y, f.x), mix(a.z, a.w, f.x), f.y), mix(mix(b.x, b.y, f.x), mix(b.z, b.w, f.x), f.y), f.z);
}
vec3 reflectedSky(vec3 R) {
  if (R.y <= 0.0) return mix(skyH * 0.7, grnd, clamp(-R.y * 4.0, 0.0, 1.0));
  vec3 env = mix(skyH, skyZ, sqrt(R.y));
  vec3 p = R * vec3(6.0, 12.0, 6.0) + vec3(3.2, 0.7, 8.1);
  float clouds = cloudNoise(p) * 0.75 + cloudNoise(p * 2.03) * 0.25;
  float coverage = smoothstep(0.44, 0.60, clouds) * smoothstep(0.0, 0.16, R.y);
  return mix(env, skyH * 0.95 + lightC * (0.35 * strength), coverage);
}
void main() {
  vec3 base = vColour * multiply;
  if (vTag < 0.5) { gl_FragColor = vec4(base * tint, 1.0); return; }
  vec3 N = normalize(cross(dFdx(vWorld), dFdy(vWorld)));
  bool smoothed = dot(vSmooth, vSmooth) > 0.25;
  if (smoothed) N = dot(vSmooth, N) < 0.0 ? -normalize(vSmooth) : normalize(vSmooth);
  vec3 V = normalize(cameraPosition - vWorld);
  if (!smoothed && dot(N, V) < 0.0) N = -N;
  float nv = clamp(dot(N, V), 0.0, 1.0);
  vec3 R = reflect(-V, N);
  vec3 env = reflectedSky(R);
  float fr = pow(1.0 - nv, 5.0);
  float lit = clamp(dot(N, lightD) * 4.0, 0.0, 1.0) * strength;
  vec3 spec = lightC * (pow(max(dot(R, lightD), 0.0), 220.0) * 3.0) * lit;
  vec3 c;
  if (vTag > 1.5) {
    float r = clamp(0.38 + 0.62 * fr, 0.0, 0.95);
    c = mix(base, env, r) + spec;
  } else {
    float r = clamp(0.26 + 0.65 * fr, 0.0, 0.9);
    vec3 flake = base * lightC * pow(max(dot(N, normalize(lightD + V)), 0.0), 24.0) * 0.55 * lit;
    c = base * (1.0 - 0.35 * r) + env * r + flake + spec * 0.8;
  }
  gl_FragColor = vec4(c * tint, 1.0);
}`;

// which surfaces the game treats as glass (2), paint (1) or neither: it goes by the colour alone
function tagOf(r, g, b, body) {
  const length = Math.hypot(r, g, b) + 1e-3;
  const near = (ref, tolerance) => (r * ref[0] + g * ref[1] + b * ref[2]) / (length * Math.hypot(...ref)) > 1 - tolerance;
  if (near(GLASS, 0.003) && length < 200) return 2;
  return near(body, 0.002) && length > 0.35 * Math.hypot(...body) ? 1 : 0;
}

function canvasTexture(width, height, draw) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  draw(canvas.getContext('2d'));
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  return texture;
}

// settings: { hour, colour ('' = the build's own), blink ('off' | 'left' | 'right' | 'both'), plates }
export function createGameLook(scene) {
  const shared = {
    tint: { value: new THREE.Vector3(1, 1, 1) }, skyZ: { value: new THREE.Vector3() }, skyH: { value: new THREE.Vector3() },
    grnd: { value: new THREE.Vector3() }, lightC: { value: new THREE.Vector3() }, lightD: { value: new THREE.Vector3(0, 1, 0) },
    strength: { value: 1 },
  };
  const plateTexture = canvasTexture(480, 112, (pen) => {
    pen.fillStyle = '#ecede8';
    pen.fillRect(0, 0, 480, 112);
    pen.fillStyle = '#1648ae';
    pen.fillRect(6, 8, 80, 96);
    pen.textAlign = 'center';
    pen.textBaseline = 'middle';
    pen.fillStyle = '#ffffff';
    pen.font = 'bold 38px sans-serif';
    pen.fillText('МК', 46, 58);
    pen.fillStyle = '#121418';
    pen.font = 'bold 66px sans-serif';
    pen.fillText('СК-123-АБ', 282, 60, 370);
  });
  const glowTexture = canvasTexture(128, 128, (pen) => {
    const spot = pen.createRadialGradient(64, 64, 0, 64, 64, 64);
    spot.addColorStop(0, 'rgba(255,255,255,1)');
    spot.addColorStop(1, 'rgba(255,255,255,0)');
    pen.fillStyle = spot;
    pen.fillRect(0, 0, 128, 128);
  });

  const extras = new THREE.Group(); // what the game adds to the model
  scene.add(extras);
  let car = null; // { model, mounts, paint, box }
  let settings = { hour: 13, colour: '', blink: 'off', plates: true };
  let glows = [];
  let blinkers = [];
  let plates = [];

  const display = (hex) => new THREE.Color().setStyle(hex, THREE.SRGBColorSpace);

  function empty() {
    extras.traverse((node) => {
      if (node.geometry && !node.isSprite) node.geometry.dispose();
      if (node.material) node.material.dispose();
    });
    extras.clear();
    glows = [];
    blinkers = [];
    plates = [];
  }

  function glow(x, y, z, size, colour, opacity, end) {
    const sprite = new THREE.Sprite(new THREE.SpriteMaterial({
      map: glowTexture, color: display(colour), opacity, transparent: true, depthTest: false, depthWrite: false,
      blending: THREE.AdditiveBlending,
    }));
    sprite.position.set(x, y, z);
    sprite.scale.set(size, size, 1);
    sprite.userData.end = end;
    extras.add(sprite);
    return sprite;
  }

  function plane(x, y, z, width, height, end, material) {
    const mesh = new THREE.Mesh(new THREE.PlaneGeometry(width, height), material);
    mesh.position.set(x, y, z);
    mesh.rotation.y = (end * Math.PI) / 2;
    extras.add(mesh);
    return mesh;
  }

  function furnish() {
    empty();
    if (!car) return;
    const { mounts, box } = car;
    for (const [end, name] of [[1, 'front'], [-1, 'rear']]) {
      const mount = mounts.plates?.[name];
      const [x, y, z, width, height] = mount
        ? [mount[0] + end * 0.006, mount[1], mount[2], Math.min(0.55, mount[3] * 0.98), Math.min(0.12, mount[4] * 0.96)]
        : [(end > 0 ? box.max.x : box.min.x) + end * 0.025, box.min.y + 0.14, 0, Math.min(0.55, (box.max.z - box.min.z) * 0.42), 0.12];
      plates.push(plane(x, y, z, width, height, end, new THREE.MeshBasicMaterial({ map: plateTexture })));

      const lamp = mounts.lamps?.[name] || [end > 0 ? box.max.x : box.min.x, box.min.y + 0.35, (box.max.z - box.min.z) * 0.33];
      for (const side of [1, -1]) {
        const front = end > 0;
        glows.push(glow(lamp[0] + end * 0.02, lamp[1], side * Math.abs(lamp[2]), front ? 0.9 : 1.2,
          front ? '#fffae6' : '#ff1414', 0, end));
        const turn = mounts.indicators?.[name];
        if (!turn) continue;
        const [tx, ty, tz, tw, th] = turn;
        blinkers.push({
          side, end,
          lens: plane(tx, ty, tz * side, tw, th, end, new THREE.MeshBasicMaterial({ color: display('#ffbf42') })),
          glow: glow(tx, ty, tz * side, Math.max(0.17, tw * 2.5), '#ffa942', 0.5, end),
        });
      }
    }
  }

  function paintCar() {
    if (!car) return;
    const body = settings.colour ? rgb(settings.colour) : car.paint;
    car.model.traverse((node) => {
      if (!node.isMesh || !node.userData.game) return;
      const material = node.userData.game;
      const multiply = node.userData.part === 'paint' ? body.map((v) => (v / 255) * SHADE_MAX) : [1, 1, 1];
      material.uniforms.multiply.value.set(...multiply);
      const colours = node.geometry.attributes.color;
      const tags = node.geometry.attributes.tag;
      for (let i = 0; i < colours.count; i += 1) {
        tags.setX(i, tagOf(colours.getX(i) * multiply[0] * 255, colours.getY(i) * multiply[1] * 255,
          colours.getZ(i) * multiply[2] * 255, body));
      }
      tags.needsUpdate = true;
    });
  }

  return {
    // gives the meshes of a game-format model the game's shader; extras: asset.extras of the file
    dress(model, info) {
      model.updateMatrixWorld(true);
      model.traverse((node) => {
        if (!node.isMesh) return;
        node.userData.part = node.material.name;
        node.material.dispose();
        node.geometry.setAttribute('tag', new THREE.BufferAttribute(new Float32Array(node.geometry.attributes.position.count), 1));
        node.material = new THREE.ShaderMaterial({
          uniforms: { ...shared, multiply: { value: new THREE.Vector3(1, 1, 1) } },
          vertexShader: VERTEX, fragmentShader: FRAGMENT, vertexColors: true, side: THREE.DoubleSide,
        });
        node.userData.game = node.material;
      });
      car = { model, mounts: info.mounts || {}, paint: info.paint, box: new THREE.Box3().setFromObject(model) };
      furnish();
      paintCar();
    },
    leave() {
      car = null;
      empty();
    },
    active: () => Boolean(car),
    set(wanted) {
      settings = { ...wanted };
      paintCar();
    },
    // once a frame; plain: the game surface is on screen (not a check surface or wireframe)
    frame(seconds, camera, lamp, plain, background) {
      extras.visible = Boolean(car) && plain;
      if (!car) return;
      const sky = skyAt(settings.hour, lamp);
      shared.tint.value.set(...sky.tint);
      shared.skyZ.value.set(...sky.zenith);
      shared.skyH.value.set(...sky.horizon);
      shared.grnd.value.set(...sky.ground);
      shared.lightC.value.set(...sky.colour);
      shared.lightD.value.set(...sky.light);
      shared.strength.value = sky.strength;
      if (plain) background.setRGB(...mix(sky.horizon, sky.ground, 0.45).map((v) => clamp(v)), THREE.SRGBColorSpace);
      const faces = (end) => (camera.position.x - (end > 0 ? car.box.max.x : car.box.min.x)) * end > 0;
      for (const plate of plates) {
        plate.visible = settings.plates;
        plate.material.color.setRGB(...sky.tint, THREE.SRGBColorSpace);
      }
      for (const sprite of glows) {
        const alpha = (150 * sky.dark * (sprite.userData.end > 0 ? 1.4 : 0.7)) / 255;
        sprite.material.opacity = Math.min(1, alpha);
        sprite.visible = alpha > 0.01 && faces(sprite.userData.end);
      }
      const on = seconds % 0.72 < 0.39;
      for (const blinker of blinkers) {
        // the car's left is -z
        const wanted = settings.blink === 'both' || settings.blink === (blinker.side < 0 ? 'left' : 'right');
        blinker.lens.visible = wanted && on;
        blinker.glow.visible = wanted && on && faces(blinker.end);
      }
    },
    dispose() {
      empty();
      scene.remove(extras);
      plateTexture.dispose();
      glowTexture.dispose();
    },
  };
}
