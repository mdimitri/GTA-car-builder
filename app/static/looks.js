// Surfaces for checking a mesh in the 3D view; their names in the menu are in util.js.
import * as THREE from 'three';

const standard = (extra) => new THREE.MeshStandardMaterial({ side: THREE.DoubleSide, ...extra });

// A studio of soft light strips, so that glossy paint has something to reflect.
function studio(renderer) {
  const canvas = document.createElement('canvas');
  canvas.width = 1024;
  canvas.height = 512;
  const pen = canvas.getContext('2d');
  const sky = pen.createLinearGradient(0, 0, 0, 512);
  sky.addColorStop(0, '#b9c2cf');
  sky.addColorStop(0.5, '#6c737d');
  sky.addColorStop(0.52, '#2c2f34');
  sky.addColorStop(1, '#17181b');
  pen.fillStyle = sky;
  pen.fillRect(0, 0, 1024, 512);
  pen.fillStyle = '#ffffff';
  for (let x = 40; x < 1024; x += 256) pen.fillRect(x, 70, 70, 170); // upright softboxes
  pen.fillRect(0, 40, 1024, 14); // a long strip above
  const flat = new THREE.CanvasTexture(canvas);
  flat.mapping = THREE.EquirectangularReflectionMapping;
  flat.colorSpace = THREE.SRGBColorSpace;
  const generator = new THREE.PMREMGenerator(renderer);
  const target = generator.fromEquirectangular(flat);
  flat.dispose();
  generator.dispose();
  return target;
}

export function createLooks(renderer) {
  const room = studio(renderer);
  const cell = { value: 0.05 };

  const clay = standard({ color: 0xc08a68, roughness: 0.92, metalness: 0 });
  const gloss = standard({ color: 0x9a1b1b, roughness: 0.12, metalness: 0.55, envMap: room.texture, envMapIntensity: 1.3 });

  // reflections of a row of horizontal light tubes: dents and kinks show as wobbles and breaks in the stripes
  const zebra = standard({ color: 0x808080 });
  zebra.onBeforeCompile = (shader) => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <opaque_fragment>', `
      vec3 bounced = inverseTransformDirection(reflect(-geometryViewDir, normal), viewMatrix);
      float turn = asin(clamp(bounced.y, -1.0, 1.0)) * 4.0;
      float edge = fwidth(turn) + 0.01;
      float band = smoothstep(-edge, edge, abs(fract(turn) - 0.5) - 0.25);
      outgoingLight = vec3(mix(0.03, 0.92, band));
      #include <opaque_fragment>`);
  };

  // squares of one size all over: stretched or uneven areas are easy to compare
  const checker = standard({ color: 0xffffff, roughness: 0.75, metalness: 0 });
  checker.onBeforeCompile = (shader) => {
    shader.uniforms.cell = cell;
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vPlace;')
      .replace('#include <begin_vertex>', '#include <begin_vertex>\nvPlace = (modelMatrix * vec4(position, 1.0)).xyz;');
    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vPlace; uniform float cell;')
      .replace('#include <color_fragment>', `#include <color_fragment>
        vec3 box = floor(vPlace / cell + 0.137);
        diffuseColor.rgb = mod(box.x + box.y + box.z, 2.0) < 0.5 ? vec3(0.62) : vec3(0.07, 0.16, 0.30);`);
  };

  const normals = new THREE.MeshNormalMaterial({ side: THREE.DoubleSide });

  const faces = standard({ color: 0x9aa4b1, roughness: 0.8, metalness: 0 });
  faces.onBeforeCompile = (shader) => {
    shader.fragmentShader = shader.fragmentShader.replace('#include <color_fragment>', `#include <color_fragment>
      if (!gl_FrontFacing) diffuseColor.rgb = vec3(0.8, 0.03, 0.02);`);
  };

  const materials = { clay, gloss, zebra, checker, normals, faces };
  return {
    materials,
    // squares of about a fortieth of the model, whatever its units are
    fit(object) {
      const size = new THREE.Box3().setFromObject(object).getSize(new THREE.Vector3()).length();
      if (size > 0) cell.value = size / 40;
    },
    turnRoom(angle) {
      gloss.envMapRotation.set(0, angle, 0);
    },
    dispose() {
      Object.values(materials).forEach((m) => m.dispose());
      room.dispose();
    },
  };
}
