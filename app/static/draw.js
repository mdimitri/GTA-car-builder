// SVG helpers for the drawing views. Coordinates are metres: u to the right, v up (SVG y = -v).
export function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    el.setAttribute(key, value);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

// An SVG showing one backdrop view with a metre grid, wheel zoom and right-button panning.
export function stage(modelId, view, bounds, stamp) {
  const [u0, v0, u1, v1] = bounds;
  const home = { x: u0, y: -v1, w: u1 - u0, h: v1 - v0 };
  let box = { ...home };
  const grid = s('g', { class: 'grid-lines' });
  const labels = s('g', { class: 'grid-labels' });
  for (let u = Math.ceil(u0 * 4) / 4; u <= u1; u += 0.25) {
    grid.append(s('line', { x1: u, x2: u, y1: -v1, y2: -v0, class: u === 0 ? 'axis' : (Number.isInteger(u) ? 'major' : '') }));
    if (Number.isInteger(u * 2)) labels.append(s('text', { x: u + 0.01, y: -v0 - 0.02 }, `${u}`));
  }
  for (let v = Math.ceil(v0 * 4) / 4; v <= v1; v += 0.25) {
    grid.append(s('line', { x1: u0, x2: u1, y1: -v, y2: -v, class: v === 0 ? 'axis' : (Number.isInteger(v) ? 'major' : '') }));
    if (v > 0 && Number.isInteger(v * 2)) labels.append(s('text', { x: u0 + 0.01, y: -v - 0.01 }, `${v}`));
  }
  const layer = s('g');
  const svg = s('svg', { class: 'stage', tabindex: 0, style: `aspect-ratio:${home.w} / ${home.h}; width:min(100%, calc(70vh * ${home.w / home.h}))` },
    s('image', { href: `/api/models/${modelId}/views/${view}.png?s=${stamp}`, x: u0, y: -v1, width: home.w, height: home.h, preserveAspectRatio: 'none' }),
    grid, labels, layer);
  const listeners = [];
  const apply = () => {
    svg.setAttribute('viewBox', `${box.x} ${box.y} ${box.w} ${box.h}`);
    labels.style.fontSize = `${(11 * box.w) / (svg.clientWidth || 900)}px`;
    listeners.forEach((fn) => fn());
  };
  const at = (event) => {
    const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    return [point.x, -point.y];
  };
  svg.addEventListener('wheel', (event) => {
    event.preventDefault();
    const factor = event.deltaY > 0 ? 1.2 : 1 / 1.2;
    const w = Math.min(home.w, Math.max(home.w / 12, box.w * factor));
    const k = w / box.w;
    const [u, v] = at(event);
    box = { x: u - (u - box.x) * k, y: -v - (-v - box.y) * k, w, h: box.h * k };
    if (w === home.w) box = { ...home };
    apply();
  }, { passive: false });
  svg.addEventListener('contextmenu', (event) => event.preventDefault());
  svg.addEventListener('pointerdown', (event) => {
    if (event.button !== 1 && event.button !== 2) return;
    event.preventDefault();
    const start = at(event);
    svg.setPointerCapture(event.pointerId);
    const move = (e) => {
      const now = at(e);
      box = { ...box, x: box.x - (now[0] - start[0]), y: box.y + (now[1] - start[1]) };
      apply();
    };
    const up = () => { svg.removeEventListener('pointermove', move); svg.removeEventListener('pointerup', up); };
    svg.addEventListener('pointermove', move);
    svg.addEventListener('pointerup', up);
  });
  apply();
  requestAnimationFrame(apply); // once the element has its size on the page
  return {
    svg,
    layer,
    at,
    // metres per screen pixel, for handles and hit distances that keep their size when zooming
    pixel: () => box.w / (svg.clientWidth || 900),
    onZoom: (fn) => listeners.push(fn),
  };
}
