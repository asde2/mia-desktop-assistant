import { createWardrobe, createEffects, createWhale, DYE_GLSL, dyeFor, setDye } from './outfits.js';
import * as T from 'three';
import { GLTFLoader } from './vendor/loaders/GLTFLoader.js';
import { DRACOLoader } from './vendor/loaders/DRACOLoader.js';

const smooth = T.MathUtils.smoothstep;
const clamp = T.MathUtils.clamp;

let dx = 0, dy = 0;
const JOY_RADIUS = 68;
const joyEl = document.getElementById('joy');
const joyRay = document.getElementById('joy-ray');
const joyKnob = document.getElementById('joy-knob');
let touchOriginX = 0, touchOriginY = 0, joyActive = false;

function showJoy(ox, oy) {
  joyActive = true;
  touchOriginX = ox;
  touchOriginY = oy;
  joyEl.style.transform = `translate3d(${ox}px, ${oy}px, 0)`;
  joyRay.setAttribute('x2', '0');
  joyRay.setAttribute('y2', '0');
  joyKnob.setAttribute('cx', '0');
  joyKnob.setAttribute('cy', '0');
  joyEl.classList.add('active');
}
function updateJoy(vx, vy) {
  const len = Math.hypot(vx, vy);
  const k = len > JOY_RADIUS ? JOY_RADIUS / len : 1;
  const kx = vx * k, ky = vy * k;
  joyRay.setAttribute('x2', kx.toFixed(1));
  joyRay.setAttribute('y2', ky.toFixed(1));
  joyKnob.setAttribute('cx', kx.toFixed(1));
  joyKnob.setAttribute('cy', ky.toFixed(1));
}
function hideJoy() {
  joyActive = false;
  joyEl.classList.remove('active');
}

const DEFAULT_AZIMUTH = 0;
const DEFAULT_ELEVATION = 0.14;
const DEFAULT_ZOOM = 1.0;
const CAM_DIST = 1020;
const TARGET_Y = 145;

let targetAzimuth = DEFAULT_AZIMUTH, azimuth = DEFAULT_AZIMUTH;
let targetElevation = DEFAULT_ELEVATION, elevation = DEFAULT_ELEVATION;
let targetZoom = DEFAULT_ZOOM, zoom = DEFAULT_ZOOM;

const pointers = new Map();
const TAP_MS = 320, TAP_PX = 18, DBL_MS = 420, DBL_PX = 56;
let pendingTap = null;
let pick = () => null;
let moveMouse = () => {};
let lookX = 0, lookY = 0, hoverAzimuth = 0;
let expression = '', started = 0, until = 0, turnSide = 1;

// Wireframe Radial Emote Wheel (opened by double-click / double-tap on character)
const wheelEl = document.getElementById('wheel');
const wheelSectors = document.getElementById('wheel-sectors');
const WHEEL_ITEMS = [
  // Top (-90deg): happy (^ ^)
  { id: 'happy', icon: 'M-10 1 Q-6 -6 -2 1 M2 1 Q6 -6 10 1 M-4 7 Q0 11 4 7' },
  // Top-right (-18deg): shy (/// blush)
  { id: 'shy', icon: 'M-10 4 L-6 -4 M-4 4 L0 -4 M2 4 L6 -4 M8 4 L12 -4' },
  // Bottom-right (+54deg): pout (>< glare + )( mouth)
  { id: 'pout', icon: 'M-10 -4 L-3 -1 M10 -4 L3 -1 M-3 5 Q-1 7 -3 9 M3 5 Q1 7 3 9' },
  // Bottom-left (+126deg): cry (teardrop)
  { id: 'cry', icon: 'M0 -10 Q8 0 6 6 A6 6 0 1 1 -6 6 Q-8 0 0 -10 Z' },
  // Top-left (+198deg): shock (!)
  { id: 'shock', icon: 'M0 -9 L0 2 M0 7 A1.2 1.2 0 1 0 0.01 7 Z' }
];
let wheelOpen = false;
{
  const NS = 'http://www.w3.org/2000/svg';
  const R1 = 28, R2 = 92, RM = 60;
  WHEEL_ITEMS.forEach((item, i) => {
    const a0 = (-Math.PI / 2 - Math.PI / 5) + i * (Math.PI * 2 / 5);
    const a1 = a0 + (Math.PI * 2 / 5);
    const am = (a0 + a1) / 2;
    const x0i = Math.cos(a0) * R1, y0i = Math.sin(a0) * R1;
    const x0o = Math.cos(a0) * R2, y0o = Math.sin(a0) * R2;
    const x1o = Math.cos(a1) * R2, y1o = Math.sin(a1) * R2;
    const x1i = Math.cos(a1) * R1, y1i = Math.sin(a1) * R1;
    const path = document.createElementNS(NS, 'path');
    path.setAttribute('class', 'w-sector');
    path.dataset.expr = item.id;
    path.setAttribute('d', `M${x0i.toFixed(1)} ${y0i.toFixed(1)} L${x0o.toFixed(1)} ${y0o.toFixed(1)} A${R2} ${R2} 0 0 1 ${x1o.toFixed(1)} ${y1o.toFixed(1)} L${x1i.toFixed(1)} ${y1i.toFixed(1)} A${R1} ${R1} 0 0 0 ${x0i.toFixed(1)} ${y0i.toFixed(1)} Z`);
    const icon = document.createElementNS(NS, 'path');
    icon.setAttribute('class', 'w-icon');
    icon.setAttribute('d', item.icon);
    icon.setAttribute('transform', `translate(${(Math.cos(am) * RM).toFixed(1)} ${(Math.sin(am) * RM).toFixed(1)})`);
    wheelSectors.append(path, icon);
  });
}
function openWheel(x, y) {
  const cx = clamp(x, 112, innerWidth - 112);
  const cy = clamp(y, 112, innerHeight - 112);
  wheelOpen = true;
  resetVector();
  wheelEl.style.transform = `translate3d(${cx}px, ${cy}px, 0) scale(1)`;
  wheelEl.querySelectorAll('.w-sector').forEach(el => el.classList.toggle('sel', el.dataset.expr === expression));
  wheelEl.classList.add('open');
}
function closeWheel() {
  if (!wheelOpen) return;
  wheelOpen = false;
  wheelEl.classList.remove('open');
  wheelEl.style.transform = 'translate3d(-999px, -999px, 0) scale(.86)';
}
wheelEl.addEventListener('pointerdown', e => {
  e.stopPropagation();
  const tgt = e.target.closest('[data-expr]');
  if (tgt) {
    const id = tgt.dataset.expr;
    if (id) {
      if (id === 'shy') turnSide = 1;
      react(id, performance.now(), 6000);
    } else {
      react('', performance.now(), 0);
    }
  }
  closeWheel();
});

function react(name, now = performance.now(), duration) {
  expression = name;
  started = now;
  const def = { shock: 600, pout: 3500, cry: 3500, happy: 1800, shy: 3000 }[name] || 0;
  until = now + (duration !== undefined ? duration : def);
}
function advance(now) {
  if (expression === 'shock' && now >= until) react('pout', until);
  if (expression && now >= until) react('', now);
}
function resetVector() { dx = dy = lookX = lookY = 0; hideJoy(); }
function resetCamera() {
  targetAzimuth = DEFAULT_AZIMUTH;
  targetElevation = DEFAULT_ELEVATION;
  targetZoom = DEFAULT_ZOOM;
  resetVector();
}
function clearTap() {
  clearTimeout(pendingTap?.timer);
  pendingTap = null;
}
function nearCharacter(x, y) {
  const rx = Math.min(innerWidth, innerHeight) * 0.24 * clamp(zoom, 0.7, 2.2);
  const ry = Math.min(innerWidth, innerHeight) * 0.34 * clamp(zoom, 0.7, 2.2);
  const nx = (x - innerWidth / 2) / rx;
  const ny = (y - innerHeight / 2) / ry;
  return nx * nx + ny * ny <= 1;
}
function tap(p, time) {
  // A double tap owns both contacts. Double-tap on/near character opens the radial emote wheel; empty edge resets camera.
  if (pendingTap && pendingTap.type === p.type && time - pendingTap.time < DBL_MS &&
      Math.hypot(p.x - pendingTap.x, p.y - pendingTap.y) < DBL_PX) {
    const onChar = !!(p.hit || pendingTap.hit || nearCharacter(p.x, p.y));
    clearTap();
    if (onChar) openWheel(p.x, p.y);
    else resetCamera();
    return;
  }
  if (pendingTap) pendingTap.fire();
  const wasPouting = expression === 'pout';
  const fire = () => {
    clearTap();
    if (!p.hit) return;
    if (wasPouting) react('cry');
    else if (p.hit === 'face') {
      turnSide = p.x < innerWidth / 2 ? 1 : -1;
      react('shy');
    } else if (p.hit === 'body') react('shock');
  };
  pendingTap = { ...p, time, fire, timer: setTimeout(fire, DBL_MS) };
}

function pinch(move) {
  const [a, b] = [...pointers.values()];
  const dist = Math.hypot(b.x - a.x, b.y - a.y);
  const midX = (a.x + b.x) / 2, midY = (a.y + b.y) / 2;
  if (move) {
    if (pinch.dist > 10) targetZoom = clamp(targetZoom * dist / pinch.dist, 0.5, 3);
    targetAzimuth -= (midX - pinch.x) * 0.008;
    targetElevation = clamp(targetElevation + (midY - pinch.y) * 0.006, 0.04, 1.32);
  }
  Object.assign(pinch, { dist, x: midX, y: midY });
}

window.addEventListener('pointerdown', e => {
  if (e.button !== 0) return;
  if (wheelOpen) { closeWheel(); return; }
  const { clientX: x, clientY: y, pointerType: type } = e;
  const hit = pointers.size ? null : pick(x, y);
  if (type === 'mouse' && hit) dx = dy = 0;
  const p = { x, y, type, hit, ox: x, oy: y, time: e.timeStamp,
    travel: 0, mode: 'pending', low: x, high: x, lastX: x, lastY: y };
  pointers.set(e.pointerId, p);
  if (e.isTrusted) e.target.setPointerCapture(e.pointerId);
  if (pointers.size > 1) {
    for (const q of pointers.values()) q.mode = 'pinch';
    clearTap();
    resetVector();
    pinch(false);
  } else if (type !== 'mouse') {
    resetVector();
    showJoy(x, y);
  }
});

function drag(p) {
  p.mode = 'drag';
  if (p.type === 'mouse') {
    targetAzimuth -= (p.x - p.lastX) * 0.0075;
    targetElevation = clamp(targetElevation + (p.y - p.lastY) * 0.006, 0.04, 1.32);
    p.lastX = p.x;
    p.lastY = p.y;
  } else {
    dx = p.x - touchOriginX;
    dy = p.y - touchOriginY;
    updateJoy(dx, dy);
  }
}

function move(p, e) {
  p.x = e.clientX;
  p.y = e.clientY;
  const vy = Math.abs(p.y - p.oy);
  p.travel = Math.max(p.travel, Math.hypot(p.x - p.ox, vy));
  if (pointers.size >= 2) return pinch(true);
  if (p.mode === 'pinch' || p.travel < TAP_PX) return;

  if (p.mode === 'pat') {
    if (vy < 40 && Math.abs(p.x - p.ox) < 108) {
      if (expression === 'happy') until = performance.now() + 1800;
      else react('happy');
    }
    return;
  }
  if (p.mode === 'pending' && p.hit === 'crown' && vy < 24 && vy < 0.7 * p.travel && e.timeStamp - p.time < 650) {
    // Buffer only a short horizontal stroke. Commit one-way motion to orbit/joystick.
    p.low = Math.min(p.low, p.x);
    p.high = Math.max(p.high, p.x);
    if (p.high - p.low <= 82) {
      const reverse = (p.high - p.ox >= 15 && p.high - p.x >= 10) ||
        (p.ox - p.low >= 15 && p.x - p.low >= 10);
      if (reverse) {
        p.mode = 'pat';
        clearTap();
        resetVector();
        react('happy');
      } else if (!p.timer) {
        p.timer = setTimeout(() => { if (p.mode === 'pending') drag(p); }, 400);
      }
      return;
    }
  }
  drag(p);
}

window.addEventListener('pointermove', e => {
  const p = pointers.get(e.pointerId);
  if (p) move(p, e);
  else if (!pointers.size && e.pointerType === 'mouse') moveMouse(e.clientX, e.clientY);
});

function releasePointer(e) {
  const p = pointers.get(e.pointerId);
  if (!p) return;
  if (e.type === 'pointerup' && p.mode !== 'pinch') {
    move(p, e);
    if (p.mode === 'pending' && p.travel < TAP_PX && e.timeStamp - p.time < TAP_MS) {
      tap(p, e.timeStamp);
    } else if (p.mode === 'pending' && p.travel >= TAP_PX) drag(p);
  }
  clearTimeout(p.timer);
  pointers.delete(e.pointerId);
  if (pointers.size >= 2) pinch(false);
  if (p.type !== 'mouse' && !pointers.size) resetVector();
}
function cancelAll() {
  clearTap();
  for (const p of pointers.values()) clearTimeout(p.timer);
  pointers.clear();
  resetVector();
}
window.addEventListener('pointerup', releasePointer);
window.addEventListener('pointercancel', releasePointer);
window.addEventListener('blur', cancelAll);
document.addEventListener('visibilitychange', cancelAll);
document.documentElement.addEventListener('pointerleave', e => {
  if (e.pointerType === 'mouse' && !pointers.size) resetVector();
});
window.addEventListener('wheel', e => {
  e.preventDefault();
  targetZoom = clamp(targetZoom * Math.exp(-e.deltaY * 0.0012), 0.5, 3);
}, { passive: false });
// Touch browsers may synthesize a second mouse double-click after our tap window.
window.addEventListener('dblclick', e => {
  if (e.sourceCapabilities?.firesTouchEvents || pendingTap?.type === 'touch') return;
  clearTap();
  const hit = pick(e.clientX, e.clientY);
  if (hit || nearCharacter(e.clientX, e.clientY)) openWheel(e.clientX, e.clientY);
  else resetCamera();
});
window.addEventListener('contextmenu', e => e.preventDefault());

// Split the merged Draco mesh into small bind-space batches for picking only.
// Rigid parts follow their exact bone. Flowing hair uses the dominant joint.
function createPicker(model, camera, head) {
  const ray = new T.Raycaster();
  const batches = [];
  const v = new T.Vector3();
  model.traverse(mesh => {
    if (!mesh.isSkinnedMesh || mesh.material.name === '191c3b') return;
    const { index, attributes: { position, skinIndex, skinWeight } } = mesh.geometry;
    const groups = new Map();
    for (let i = 0; i < index.count; i += 3) {
      const a = index.getX(i);
      const joint = skinWeight.getY(a) > skinWeight.getX(a) ? skinIndex.getY(a) : skinIndex.getX(a);
      v.fromBufferAttribute(position, a);
      const key = joint + 32 * (Math.floor(v.x / 32) + 16 * Math.floor(v.y / 32));
      let batch = groups.get(key);
      if (!batch) {
        batch = { joint, indices: [], box: new T.Box3() };
        groups.set(key, batch);
      }
      for (let j = i; j < i + 3; j++) {
        const k = index.getX(j);
        batch.indices.push(k);
        batch.box.expandByPoint(v.fromBufferAttribute(position, k));
      }
    }
    for (const { joint, indices, box } of groups.values()) {
      const g = new T.BufferGeometry();
      g.setAttribute('position', position);
      g.setIndex(indices);
      g.boundingBox = box;
      g.boundingSphere = box.getBoundingSphere(new T.Sphere());
      const part = new T.Mesh(g, mesh.material);
      const bone = mesh.skeleton.bones[joint];
      const inverse = mesh.skeleton.boneInverses[joint].clone().multiply(mesh.bindMatrix);
      batches.push({ part, bone, inverse, mesh });
    }
  });
  return (x, y) => {
    ray.setFromCamera({ x: 2 * x / innerWidth - 1, y: 1 - 2 * y / innerHeight }, camera);
    const hits = [];
    let closest = Infinity, zone = null;
    for (const { part, bone, inverse, mesh } of batches) {
      if (!mesh.visible) continue;
      part.matrixWorld.multiplyMatrices(bone.matrixWorld, inverse);
      hits.length = 0;
      part.raycast(ray, hits);
      for (const hit of hits) {
        if (hit.distance >= closest) continue;
        closest = hit.distance;
        const height = bone.worldToLocal(hit.point).y;
        if (['face', 'Eyelashes'].includes(mesh.material.name)) zone = 'face';
        else if (bone.name === 'Sprout' || (bone === head && height > 65)) zone = 'crown';
        else if (['Body', 'Skirt', 'Tail'].includes(bone.name)) zone = 'body';
        else zone = 'other';
      }
    }
    return zone;
  };
}

function makeCircleLine(radius, segments, color, opacity, dashed = false) {
  const pts = [];
  for (let i = 0; i <= segments; i++) {
    const a = (i / segments) * Math.PI * 2;
    pts.push(new T.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
  }
  const geo = new T.BufferGeometry().setFromPoints(pts);
  const mat = dashed
    ? new T.LineDashedMaterial({ color, transparent: true, opacity, dashSize: 7, gapSize: 6, depthWrite: false })
    : new T.LineBasicMaterial({ color, transparent: true, opacity, depthWrite: false });
  const line = new T.Line(geo, mat);
  if (dashed) line.computeLineDistances();
  return line;
}

async function main() {
  const canvas = document.getElementById('view');
  const renderer = new T.WebGLRenderer({ canvas, alpha: true, premultipliedAlpha: true, antialias: true });
  renderer.setClearColor(0x000000, 0);

  const scene = new T.Scene();
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 1, 4000);

  const offset = new T.Vector2();
  const floor = new T.Mesh(
    new T.PlaneGeometry(3600, 3600),
    new T.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      side: T.DoubleSide,
      uniforms: { offset: { value: offset } },
      vertexShader: `
        varying vec3 wp;
        void main() {
          vec4 w = modelMatrix * vec4(position, 1.);
          wp = w.xyz;
          gl_Position = projectionMatrix * viewMatrix * w;
        }`,
      fragmentShader: `
        varying vec3 wp;
        uniform vec2 offset;
        void main() {
          vec2 uv = wp.xz / 72. + offset;
          vec2 fw = max(fwidth(uv), vec2(.00001));
          vec2 g = abs(fract(uv - .5) - .5) / fw;
          float minor = 1. - smoothstep(.35, 1.35, min(g.x, g.y));
          vec2 uvM = uv * .25;
          vec2 gM = abs(fract(uvM - .5) - .5) / max(fwidth(uvM), vec2(.00001));
          float major = 1. - smoothstep(.35, 1.35, min(gM.x, gM.y));
          float dist = length(wp.xz);
          float fade = 1. - smoothstep(420., 1350., dist);
          float a = max(minor * .11, major * .22) * fade;
          if (a < .002) discard;
          gl_FragColor = vec4(.10, .12, .22, a);
        }`
    })
  );
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = -0.2;
  floor.renderOrder = -10;
  if (!window.__petMode) scene.add(floor);

  const shadow = new T.Mesh(
    new T.CircleGeometry(84, 64),
    new T.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      vertexShader: 'varying vec2 v; void main(){ v = position.xy / 84.; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.); }',
      fragmentShader: 'varying vec2 v; void main(){ gl_FragColor = vec4(.10, .12, .22, .12 * (1. - smoothstep(.35, 1., length(v)))); }'
    })
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.1;
  scene.add(shadow);

  const reticle = new T.Group();
  reticle.position.y = 0.6;
  reticle.add(makeCircleLine(34, 48, 0x191c3b, 0.16, true));
  reticle.add(makeCircleLine(105, 72, 0x191c3b, 0.18, false));
  reticle.add(makeCircleLine(178, 96, 0x191c3b, 0.14, true));

  const tickPts = [];
  for (let i = 0; i < 4; i++) {
    const a = (i * Math.PI) / 2;
    const c = Math.cos(a), s = Math.sin(a);
    tickPts.push(new T.Vector3(c * 170, 0, s * 170), new T.Vector3(c * 190, 0, s * 190));
  }
  reticle.add(new T.LineSegments(
    new T.BufferGeometry().setFromPoints(tickPts),
    new T.LineBasicMaterial({ color: 0x191c3b, transparent: true, opacity: 0.28, depthWrite: false })
  ));
  if (!window.__petMode) scene.add(reticle);

  const vecGroup = new T.Group();
  vecGroup.position.y = 1.2;
  const rayGeo = new T.BufferGeometry().setFromPoints([new T.Vector3(0, 0, 0), new T.Vector3(0, 0, 1)]);
  const rayMat = new T.LineBasicMaterial({ color: 0x2658d4, transparent: true, opacity: 0.0, depthWrite: false });
  const rayLine = new T.Line(rayGeo, rayMat);
  vecGroup.add(rayLine);

  const arrowGeo = new T.BufferGeometry().setFromPoints([
    new T.Vector3(-9, 0, -14),
    new T.Vector3(0, 0, 0),
    new T.Vector3(9, 0, -14)
  ]);
  const arrowMat = new T.LineBasicMaterial({ color: 0x2658d4, transparent: true, opacity: 0.0, depthWrite: false });
  const arrowHead = new T.Line(arrowGeo, arrowMat);
  vecGroup.add(arrowHead);

  const tipRing = makeCircleLine(8, 24, 0x2658d4, 0.0, false);
  vecGroup.add(tipRing);
  if (!window.__petMode) scene.add(vecGroup);

  const loaderWire = new T.LineSegments(
    new T.WireframeGeometry(new T.IcosahedronGeometry(62, 1)),
    new T.LineBasicMaterial({ color: 0x191c3b, transparent: true, opacity: 0.25 })
  );
  loaderWire.position.set(0, TARGET_Y, 0);
  scene.add(loaderWire);

  function updateCamera() {
    const h = Math.max(460, innerHeight < 620 ? 490 : 0, (innerHeight / innerWidth) * 280);
    const w = (h * innerWidth) / innerHeight;
    Object.assign(camera, { left: -w / 2, right: w / 2, top: h / 2, bottom: -h / 2, zoom: zoom * (window.__petZoom || 1.0) });
    camera.updateProjectionMatrix();

    const horiz = CAM_DIST * Math.cos(elevation);
    camera.position.set(
      Math.sin(azimuth) * horiz,
      TARGET_Y + Math.sin(elevation) * CAM_DIST,
      Math.cos(azimuth) * horiz
    );
    camera.lookAt(0, TARGET_Y, 0);
  }

  function resize() {
    renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    renderer.setSize(innerWidth, innerHeight, false);
    updateCamera();
  }
  window.addEventListener('resize', resize);
  resize();

  const loaderEl = document.getElementById('loader');
  const loaderArc = document.getElementById('loader-arc');
  const loaderPct = document.getElementById('loader-pct');
  const loaderRetry = document.getElementById('loader-retry');
  const ARC_LEN = 2 * Math.PI * 54;
  const EXPECTED_BYTES = 3252440;

  function setProgress(ratio) {
    const p = clamp(ratio, 0, 1);
    if (loaderArc) loaderArc.style.strokeDashoffset = (ARC_LEN * (1 - p)).toFixed(2);
    if (loaderPct) loaderPct.textContent = `${Math.round(p * 100)}%`;
  }

  function getModelUrls() {
    const localUrl = './deepseek-locomotion.glb?v=expr5big';
    const host = location.hostname;
    if (!host || host === 'localhost' || host === '127.0.0.1' || !host.endsWith('github.io')) {
      return [localUrl];
    }
    const jsdMirror = 'https://cdn.jsdmirror.com/gh/banipest/deepseek-chan-3d@main/docs/deepseek-locomotion.glb';
    const jsDelivr = 'https://cdn.jsdelivr.net/gh/banipest/deepseek-chan-3d@main/docs/deepseek-locomotion.glb';
    const langs = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || '']).map(s => String(s).toLowerCase());
    const preferCn = langs.some(l => l === 'zh' || l.startsWith('zh-cn') || l.startsWith('zh-hans'));
    return preferCn ? [jsdMirror, localUrl, jsDelivr] : [localUrl, jsDelivr, jsdMirror];
  }

  async function fetchBufferWithProgress(url, timeoutMs = 8000) {
    const ctrl = new AbortController();
    let timer = setTimeout(() => ctrl.abort(), timeoutMs);
    const resetTimer = (ms) => { clearTimeout(timer); timer = setTimeout(() => ctrl.abort(), ms); };
    try {
      const res = await fetch(url, { signal: ctrl.signal, mode: 'cors' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const total = Number(res.headers.get('content-length')) || EXPECTED_BYTES;
      if (!res.body || !res.body.getReader) {
        resetTimer(25000);
        const buf = await res.arrayBuffer();
        setProgress(0.95);
        return buf;
      }
      const reader = res.body.getReader();
      const chunks = [];
      let loaded = 0;
      while (true) {
        resetTimer(12000);
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        loaded += value.byteLength;
        setProgress(Math.min(0.95, loaded / total));
      }
      const out = new Uint8Array(loaded);
      let off = 0;
      for (const c of chunks) { out.set(c, off); off += c.byteLength; }
      return out.buffer;
    } finally {
      clearTimeout(timer);
    }
  }

  async function loadModelWithFallback(loader) {
    const urls = getModelUrls();
    let lastErr;
    for (const url of urls) {
      try {
        setProgress(0);
        const buffer = await fetchBufferWithProgress(url);
        const gltf = await loader.parseAsync(buffer, './');
        setProgress(1);
        return gltf;
      } catch (err) {
        lastErr = err;
        console.warn('[model-load] fallback from', url, err?.message || err);
      }
    }
    throw lastErr || new Error('Failed to load model');
  }

  let loading = true;
  renderer.setAnimationLoop(now => {
    if (!loading) return;
    loaderWire.rotation.y = now * 0.0012;
    loaderWire.rotation.x = now * 0.0007;
    renderer.render(scene, camera);
  });

  const loader = new GLTFLoader();
  const draco = new DRACOLoader();
  draco.setDecoderPath('./vendor/draco/');
  loader.setDRACOLoader(draco);

  let gltf;
  while (!gltf) {
    try {
      if (loaderEl) loaderEl.classList.remove('error');
      gltf = await loadModelWithFallback(loader);
    } catch (err) {
      console.error('[model-load] all sources failed:', err);
      if (loaderEl) loaderEl.classList.add('error');
      await new Promise(resolve => loaderRetry?.addEventListener('click', resolve, { once: true }));
    }
  }
  draco.dispose();

  loading = false;
  if (loaderEl) loaderEl.classList.add('done');
  scene.remove(loaderWire);
  loaderWire.geometry.dispose();
  loaderWire.material.dispose();

  const model = gltf.scene;
  scene.add(model);

  const faces = {};
  await Promise.all(Object.entries(gltf.parser.json.extras).map(async ([name, index]) => {
    const map = await gltf.parser.loadImageSource(index, gltf.parser.textureLoader);
    map.colorSpace = T.SRGBColorSpace;
    map.flipY = false;
    map.name = name;
    faces[name] = map;
  }));
  const lids = faces.lids;
  let face, baseMap, lashes;

  const blink = model.getObjectByName('Blink');
  const amount = { value: 0 };
  const gaze = { value: new T.Vector2(0, 0) };

  model.traverse(o => {
    if (!o.isMesh) return;
    const m = o.material, name = m.name;
    m.side = T.FrontSide;
    if (name === 'face') { face = m; baseMap = m.map; }
    if (name === 'Eyelashes') { lashes = o; return; }
    if (name === '191c3b') return;
    m.customProgramCacheKey = () => name;
    m.onBeforeCompile = shader => {
      const dye = dyeFor(name);
      if (dye) shader.uniforms.dye = dye;
      if (name === 'face') {
        Object.assign(shader.uniforms, { lids: { value: lids }, blink: amount, gaze });
        shader.fragmentShader = DYE_GLSL + 'uniform sampler2D lids; uniform float blink; uniform vec2 gaze;\n' + shader.fragmentShader.replace(
          '#include <map_fragment>',
          `vec2 fuv = vMapUv;
          vec4 baseCol = texture2D(map, fuv, -0.42);
          float ax = abs(fuv.x - 0.5);
          float inEyeX = step(0.103, ax) * step(ax, 0.345);
          float inEyeY = step(0.478, fuv.y) * step(fuv.y, 0.719);
          float inEye = inEyeX * inEyeY;
          if (inEye > 0.5 && blink < 0.99 && dot(gaze,gaze) > 0.000001) {
            float topMask = smoothstep(0.476, 0.502, fuv.y);
            float sideMask = smoothstep(0.350, 0.328, ax) * smoothstep(0.098, 0.120, ax);
            float botMask = smoothstep(0.724, 0.704, fuv.y);
            float mask = topMask * sideMask * botMask;
            vec2 off = gaze * vec2(0.025, 0.018) * mask;
            vec2 suv = fuv - off;
            float sx = clamp(abs(suv.x - 0.5), 0.110, 0.338);
            suv.x = 0.5 + sign(suv.x - 0.5) * sx;
            suv.y = clamp(suv.y, 0.484, 0.714);
            vec4 eyeCol = texture2D(map, suv, -0.42);
            baseCol = mix(baseCol, eyeCol, mask);
          }
          // Красим только радужку: в области глаз синее, остальное лицо не трогаем.
          if (inEye > 0.5) baseCol.rgb = mix(baseCol.rgb, dyed(baseCol.rgb), smoothstep(0.02, 0.10, baseCol.b - baseCol.r));
          diffuseColor *= mix(baseCol, texture2D(lids, fuv), blink);`
        );
        return;
      }
      const hair = ['wave', 'lock'].includes(name);
      const tint = ['fff1e8', 'fffaff', 'bib', 'lace'].includes(name) ? 'vec3(.86,.78,.89)' : 'vec3(.64,.66,.84)';
      shader.vertexShader = 'varying vec3 toonNormal;\n' + shader.vertexShader.replace(
        '#include <defaultnormal_vertex>',
        '#include <defaultnormal_vertex>\n toonNormal=transformedNormal;'
      );
      shader.fragmentShader = (dye ? DYE_GLSL : '') + 'varying vec3 toonNormal;\n' + shader.fragmentShader.replace(
        '#include <map_fragment>',
        `#include <map_fragment>
        ${dye ? 'diffuseColor.rgb = dyed(diffuseColor.rgb);' : ''}
        float lightAmount=dot(normalize(toonNormal),vec3(-.38,.81,.44));
        diffuseColor.rgb*=mix(${tint},vec3(1.),${hair ? 'smoothstep(-.65,.5,lightAmount)' : 'step(.065,lightAmount)'});`
      );
    };
  });

  const mixer = new T.AnimationMixer(model);
  const [idle, walk, run] = ['Idle', 'Walk', 'Run'].map(name =>
    mixer.clipAction(T.AnimationClip.findByName(gltf.animations, name)).play()
  );

  const head = blink.parent;
  const body = model.getObjectByName('Body');
  const tail = model.getObjectByName('Tail');
  const arms = [model.getObjectByName('Arm1'), model.getObjectByName('Arm-1')];
  const bones = [head, body, tail, ...arms];
  const gesture = { name: '', started: 0, until: 0 };
  let talk = 0, talkTarget = 0, talkStamp = 0;
  const rest = bones.map(b => b.quaternion.clone());
  const bodyPos = body.position.clone();
  const cross = new T.BufferGeometry().setFromPoints([
    new T.Vector3(-1, 0, 0), new T.Vector3(1, 0, 0),
    new T.Vector3(0, -1, 0), new T.Vector3(0, 1, 0)
  ]);
  const sparkOrigin = new T.Vector3();
  const sparks = Array.from({ length: 4 }, () => {
    const line = new T.LineSegments(cross, new T.LineBasicMaterial({
      color: 0x2658d4, transparent: true, depthWrite: false
    }));
    scene.add(line);
    return line;
  });

  // Жесты Мии 4.0: движение без смены лица, поверх обычной анимации.
  function pose(now) {
    advance(now);
    if (gesture.name && now >= gesture.until) gesture.name = '';
    const gt = (now - gesture.started) / 1000;
    const g = gesture.name ? smooth(gt, 0, 0.35) * smooth((gesture.until - now) / 1000, 0, 0.45) : 0;
    talk += (talkTarget - talk) * 0.35;
    if (now - talkStamp > 400) talkTarget = 0;
    if (talk > 0.01) {
      // Речь: кивки и покачивание в такт громкости голоса.
      head.rotation.x += 0.075 * talk * Math.sin(now * 0.011) + 0.035 * talk;
      head.rotation.z += 0.045 * talk * Math.sin(now * 0.0043);
      body.position.y += 1.6 * talk;
      if (tail) tail.rotation.y += 0.12 * talk * Math.sin(now * 0.006);
    }
    if (g > 0) {
      if (gesture.name === 'nod') {
        head.rotation.x += g * 0.17 * Math.sin(gt * 9);
      } else if (gesture.name === 'shake') {
        head.rotation.y += g * 0.24 * Math.sin(gt * 10);
      } else if (gesture.name === 'think') {
        head.rotation.z += g * 0.13;
        head.rotation.x -= g * (0.09 + 0.02 * Math.sin(gt * 1.7));
        head.rotation.y += g * 0.12 * Math.sin(gt * 0.9);
      } else if (gesture.name === 'comfort') {
        head.rotation.z -= g * 0.11;
        head.rotation.x += g * 0.07;
        body.rotation.z += g * 0.03 * Math.sin(gt * 1.6);
      } else if (gesture.name === 'bow') {
        const b = Math.sin(Math.PI * clamp(gt / 1.8, 0, 1));
        body.rotation.x += 0.24 * b;
        head.rotation.x += 0.2 * b;
      } else if (gesture.name === 'wave') {
        arms[0].rotation.x -= g * (2.3 + 0.3 * Math.sin(gt * 11));
        head.rotation.z += g * 0.07 * Math.sin(gt * 5);
      } else if (gesture.name === 'dance') {
        const beat = gt * Math.PI * 2 * 1.9;
        body.position.y += g * 7 * Math.abs(Math.sin(beat / 2));
        body.rotation.z += g * 0.13 * Math.sin(beat / 2);
        head.rotation.z -= g * 0.16 * Math.sin(beat / 2);
        arms[0].rotation.x -= g * (1.7 + 0.7 * Math.sin(beat));
        arms[1].rotation.x -= g * (1.7 - 0.7 * Math.sin(beat));
        if (tail) tail.rotation.y += g * 0.4 * Math.sin(beat);
        model.rotation.y += g * 0.35 * Math.sin(beat / 4);
      } else if (gesture.name === 'sleep') {
        const breath = Math.sin(gt * 1.5);
        head.rotation.x += g * (0.3 + 0.025 * breath);
        head.rotation.z += g * 0.09;
        body.position.y -= g * (2.5 - 1.2 * breath);
      }
    }
    const t = (now - started) / 1000;
    const fade = smooth(t, 0, 0.16) * smooth((until - now) / 1000, 0, 0.32);
    const nod = Math.sin(t * 7);
    if (expression === 'happy') {
      head.rotation.z += fade * (0.105 + 0.04 * nod);
      head.rotation.x += fade * (0.055 + 0.065 * nod);
      tail.rotation.y += fade * 0.36 * Math.sin(t * 9);
      tail.rotation.x += fade * 0.14 * nod;
    } else if (expression === 'shy') {
      head.rotation.y += turnSide * 0.26 * fade;
      head.rotation.x += 0.075 * fade;
      head.rotation.z -= turnSide * 0.04 * fade;
    } else if (expression === 'shock') {
      const recoil = Math.sin(12 * t) * Math.exp(-6 * t);
      body.position.y += 8 * recoil;
      body.rotation.x -= 0.12 * recoil;
      head.rotation.x -= 0.19 * recoil;
      tail.rotation.x -= 0.35 * recoil;
    } else if (expression === 'pout') {
      head.rotation.x += 0.045 * fade;
      head.rotation.z -= 0.035 * fade;
    } else if (expression === 'cry') {
      const sniff = Math.pow(Math.max(0, Math.sin(10 * t)), 4);
      body.position.y -= (3.6 - sniff) * fade;
      body.rotation.x += 0.06 * fade;
      head.rotation.x += (0.055 - 0.04 * sniff) * fade;
      head.rotation.z += 0.022 * Math.sin(12 * t) * fade;
    }
    if (expression === 'happy') head.getWorldPosition(sparkOrigin);
    for (let i = 0; i < sparks.length; i++) {
      const spark = sparks[i], u = (t - i * 0.115) / 0.88;
      spark.visible = expression === 'happy' && u > 0 && u < 1;
      if (!spark.visible) continue;
      const side = i % 2 ? 1 : -1;
      spark.position.set(side * (82 + 14 * u - 18 * (i >> 1)), 84 + 29 * u + 30 * (i >> 1), 92);
      spark.position.applyQuaternion(camera.quaternion).add(sparkOrigin);
      spark.quaternion.copy(camera.quaternion);
      spark.scale.setScalar((i % 3 ? 5 : 7) * Math.sin(Math.PI * u));
      spark.material.opacity = 0.75 * Math.sin(Math.PI * u);
    }
    face.map = faces[expression] || baseMap;
    amount.value = expression ? 0 : clamp(blink.position.x, 0, 1);
    lashes.visible = !expression && amount.value < 0.35;
    if (expression) gaze.value.set(0, 0);
    if (gesture.name === 'sleep' && !expression) {
      amount.value = Math.max(amount.value, g);
      lashes.visible = amount.value < 0.35;
      gaze.value.set(0, 0);
    }
    if (gesture.name === 'think' && !expression) gaze.value.set(0.35 * g, -0.6 * g);
  }
  const wear = createWardrobe(head), effects = createEffects();
  const whale = createWhale(scene, camera), whaleHead = new T.Vector3();
  window.__petWhale = (on, trick) => { whale.show(!!on); if (trick) whale.trick(trick); };
  window.__petDye = setDye;
  window.__petWear = list => wear(String(list || '').split(','));
  window.__petEffect = (name, ms) => effects.start(name, ms);
  window.__petReact = (name, ms) => {
    if (name && gesture.name !== 'dance') gesture.name = '';
    if (name === 'shy') turnSide = Math.random() < 0.5 ? 1 : -1;
    react(name, performance.now(), ms);
  };
  window.__petGesture = (name, ms) => {
    const now = performance.now();
    gesture.name = name;
    gesture.started = now;
    gesture.until = now + ms;
  };
  window.__petTalk = level => {
    talkTarget = clamp(level, 0, 1);
    talkStamp = performance.now();
  };

  pick = createPicker(model, camera, head);
  window.__petMove = (x, y) => moveMouse(x, y);
  moveMouse = (x, y) => {
    hoverAzimuth = azimuth;
    lookX = x - innerWidth / 2;
    lookY = y - innerHeight / 2;
    // Keep a hovered cheek still and available for tapping.
    if (pick(x, y)) dx = dy = 0;
    else { dx = lookX; dy = lookY; }
  };

  let previous = performance.now(), strength = 0, phase = 0, yaw = 0, target = 0;
  let gazeX = 0, gazeY = 0, headYaw = 0, headPitch = 0;

  function frame(now) {
    const dt = Math.min(0.25, (now - previous) / 1000);
    previous = now;

    const camEase = 1 - Math.exp(-12 * dt);
    azimuth += (targetAzimuth - azimuth) * camEase;
    elevation += (targetElevation - elevation) * camEase;
    zoom += (targetZoom - zoom) * camEase;
    updateCamera();

    const r = Math.hypot(dx, dy);
    const radius = joyActive ? JOY_RADIUS : Math.min(innerWidth, innerHeight) * 0.47;
    const dead = joyActive ? 0.16 : 0.10;
    const input = clamp((r / radius - dead) / (1 - dead), 0, 1);
    if (input > 0) target = (joyActive ? azimuth : hoverAzimuth) + Math.atan2(dx, dy);

    strength += (input - strength) * (1 - Math.exp(-10 * dt));
    if (!input && strength < 0.002) target = 0;

    const gap = target - yaw;
    const turnDelta = Math.atan2(Math.sin(gap), Math.cos(gap));
    yaw += turnDelta * (1 - Math.exp(-9 * dt));
    model.rotation.y = yaw;

    const moving = smooth(strength, 0, 0.19);
    const running = smooth(strength, 0.51, 0.77);
    const rate = 0.58 + 0.83 * strength;
    const cycles = rate * T.MathUtils.lerp(1 / walk.getClip().duration, 1 / run.getClip().duration, running);
    phase = (phase + dt * cycles) % 1;

    idle.setEffectiveWeight(1 - moving);
    walk.setEffectiveWeight(moving * (1 - running));
    run.setEffectiveWeight(moving * running);
    for (const action of [walk, run]) {
      action.paused = true;
      action.time = phase * action.getClip().duration;
    }

    // Undo procedural offsets even when the mixer skips an unchanged key.
    bones.forEach((bone, i) => bone.quaternion.copy(rest[i]));
    body.position.copy(bodyPos);
    mixer.update(dt);
    bones.forEach((bone, i) => rest[i].copy(bone.quaternion));
    bodyPos.copy(body.position);

    const gazeScaleX = joyActive ? JOY_RADIUS : Math.max(1, innerWidth * 0.42);
    const gazeScaleY = joyActive ? JOY_RADIUS : Math.max(1, innerHeight * 0.42);
    const nx = clamp((joyActive ? dx : lookX) / gazeScaleX, -1, 1);
    const ny = clamp((joyActive ? dy : lookY) / gazeScaleY, -1, 1);
    const hasPointer = (nx !== 0 || ny !== 0);
    const idleLookX = hasPointer ? nx : 0;
    const idleLookY = hasPointer ? ny : 0;
    const moveLeadX = clamp(turnDelta * 0.9, -0.75, 0.75);
    const moveLeadY = clamp(ny * 0.35, -0.4, 0.4);

    const tgtGazeX = T.MathUtils.lerp(idleLookX, moveLeadX, moving);
    const tgtGazeY = T.MathUtils.lerp(idleLookY, moveLeadY, moving);
    const gazeEase = 1 - Math.exp(-14 * dt);
    gazeX += (tgtGazeX - gazeX) * gazeEase;
    gazeY += (tgtGazeY - gazeY) * gazeEase;
    gaze.value.set(gazeX, gazeY);

    const tgtHeadYaw = T.MathUtils.lerp(idleLookX * 0.34, moveLeadX * 0.28, moving);
    const tgtHeadPitch = T.MathUtils.lerp(idleLookY * 0.18, moveLeadY * 0.12, moving);
    const headEase = 1 - Math.exp(-8 * dt);
    headYaw += (tgtHeadYaw - headYaw) * headEase;
    headPitch += (tgtHeadPitch - headPitch) * headEase;
    head.rotation.y += headYaw;
    head.rotation.x += headPitch;
    pose(now);

    const distance = (dt * cycles * moving * (68 + 72 * running)) / 72;
    offset.x += distance * Math.sin(yaw);
    offset.y += distance * Math.cos(yaw);

    const len = 34 + strength * 144;
    const vis = smooth(strength, 0.01, 0.12);
    vecGroup.rotation.y = yaw;
    rayLine.scale.set(1, 1, len);
    arrowHead.position.set(0, 0, len);
    tipRing.position.set(0, 0, len);
    tipRing.scale.setScalar(0.85 + 0.45 * running);
    rayMat.opacity = 0.55 * vis;
    arrowMat.opacity = 0.75 * vis;
    tipRing.material.opacity = 0.45 * vis;

    whale.step(now, gesture.name === 'sleep', head.getWorldPosition(whaleHead));
    renderer.render(scene, camera);
    effects.step(now);
  }

  renderer.setAnimationLoop(frame);
}

main().catch(console.error);
