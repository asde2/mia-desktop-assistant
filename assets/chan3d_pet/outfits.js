// Мия 4.1: гардероб и эффекты. Всё нарисовано примитивами, без внешних файлов.
import * as T from 'three';

const INK = 0x191c3b;
const VERT = `varying vec3 vN; uniform float grow;
void main(){ vN = normalize(normalMatrix * normal);
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position + normal * grow, 1.0); }`;
const TOON = `varying vec3 vN; uniform vec3 color; uniform vec3 shade; uniform float alpha;
void main(){ float l = dot(normalize(vN), vec3(-.38,.81,.44));
  gl_FragColor = vec4(color * mix(shade, vec3(1.0), smoothstep(.03,.09,l)), alpha);
  #include <colorspace_fragment>
}`;
const FLAT = `uniform vec3 color; void main(){ gl_FragColor = vec4(color, 1.0);
  #include <colorspace_fragment>
}`;

const ink = new T.ShaderMaterial({
  vertexShader: VERT, fragmentShader: FLAT, side: T.BackSide,
  uniforms: { color: { value: new T.Color(INK) }, grow: { value: 1.5 } }
});
const paint = (hex, alpha = 1) => new T.ShaderMaterial({
  vertexShader: VERT, fragmentShader: TOON, transparent: alpha < 1, depthWrite: alpha >= 1,
  uniforms: {
    color: { value: new T.Color(hex) }, shade: { value: new T.Color(0.62, 0.64, 0.84) },
    alpha: { value: alpha }, grow: { value: 0 }
  }
});

function part(group, geometry, material, place, outline = true) {
  const mesh = new T.Mesh(geometry, material);
  if (place) place(mesh);
  if (outline) mesh.add(new T.Mesh(geometry, ink));
  group.add(mesh);
  return mesh;
}
const ball = r => new T.SphereGeometry(r, 24, 16);
const ring = (r, w, arc = Math.PI * 2) => new T.TorusGeometry(r, w, 14, 48, arc);

// Мягкий колпак: труба вдоль кривой с сужением к кончику.
function hood(points, radii) {
  const curve = new T.CatmullRomCurve3(points.map(p => new T.Vector3(...p)));
  const rows = 26, cols = 32, pos = [], idx = [];
  for (let i = 0; i <= rows; i++) {
    const t = i / rows, c = curve.getPoint(t), dir = curve.getTangent(t);
    const q = new T.Quaternion().setFromUnitVectors(new T.Vector3(0, 1, 0), dir);
    const k = t * (radii.length - 1), a = Math.min(radii.length - 2, Math.floor(k));
    const r = T.MathUtils.lerp(radii[a], radii[a + 1], k - a);
    for (let j = 0; j <= cols; j++) {
      const f = j / cols * Math.PI * 2;
      const v = new T.Vector3(Math.cos(f) * r, 0, -Math.sin(f) * r).applyQuaternion(q).add(c);
      pos.push(v.x, v.y, v.z);
    }
  }
  for (let i = 0; i < rows; i++) for (let j = 0; j < cols; j++) {
    const a = i * (cols + 1) + j, b = a + cols + 1;
    idx.push(a, a + 1, b, b, a + 1, b + 1);
  }
  const g = new T.BufferGeometry();
  g.setAttribute('position', new T.Float32BufferAttribute(pos, 3));
  g.setIndex(idx);
  g.computeVertexNormals();
  return g;
}

function star(r, depth) {
  const s = new T.Shape();
  for (let i = 0; i < 10; i++) {
    const a = Math.PI / 2 + i * Math.PI / 5, k = i % 2 ? r * 0.45 : r;
    s[i ? 'lineTo' : 'moveTo'](Math.cos(a) * k, Math.sin(a) * k);
  }
  s.closePath();
  return new T.ExtrudeGeometry(s, { depth, bevelEnabled: false });
}

// Координаты головы: y=0 подбородок, ~138 макушка, лицо смотрит в +z.
const HEAD = {
  santa(g) {
    part(g, hood([[0, 104, -22], [2, 142, -23], [24, 174, -22], [62, 172, -14], [82, 142, -4]], [82, 72, 44, 21, 9]), paint(0xe23b4e));
    part(g, ring(80, 12), paint(0xffffff), m => { m.position.set(0, 106, -22); m.rotation.x = Math.PI / 2 - 0.1; });
    part(g, ball(15), paint(0xffffff), m => m.position.set(84, 134, -2));
  },
  nightcap(g) {
    part(g, hood([[0, 102, -20], [0, 142, -22], [-24, 176, -22], [-64, 170, -14], [-90, 130, -4]], [84, 76, 46, 21, 8]), paint(0x7f9cf5));
    part(g, ring(80, 9), paint(0xdfe7ff), m => { m.position.set(0, 106, -22); m.rotation.x = Math.PI / 2 - 0.1; });
    part(g, star(17, 6), paint(0xffd95a), m => m.position.set(-90, 108, -4));
  },
  wizard(g) {
    part(g, new T.CylinderGeometry(112, 116, 7, 48), paint(0x4a3a9c), m => { m.position.set(0, 112, -22); m.rotation.x = -0.1; });
    part(g, hood([[0, 112, -22], [2, 150, -26], [10, 186, -30], [34, 206, -30]], [70, 46, 22, 5]), paint(0x5b48bd));
    part(g, ring(69, 6), paint(0xffd95a), m => { m.position.set(0, 121, -23); m.rotation.x = Math.PI / 2 - 0.1; });
    part(g, star(17, 4), paint(0xffe27a), m => { m.position.set(-6, 146, 24); m.rotation.x = -0.5; });
  },
  crown(g) {
    const gold = paint(0xffc83d);
    part(g, new T.CylinderGeometry(46, 42, 20, 40, 1, false), gold, m => m.position.set(0, 146, -20));
    for (let i = 0; i < 7; i++) {
      const a = i / 7 * Math.PI * 2 + Math.PI / 2;
      part(g, new T.ConeGeometry(11, 27, 4), gold, m => m.position.set(Math.cos(a) * 38, 167, -20 + Math.sin(a) * 38));
      part(g, ball(5.5), paint(i % 2 ? 0xff5d7a : 0x59b7ff), m => m.position.set(Math.cos(a) * 39, 183, -20 + Math.sin(a) * 39));
    }
  },
  gradcap(g) {
    const navy = paint(0x2b3566);
    part(g, new T.CylinderGeometry(62, 72, 32, 40), navy, m => m.position.set(0, 132, -22));
    part(g, new T.BoxGeometry(150, 7, 150), navy, m => { m.position.set(0, 152, -22); m.rotation.set(0.12, Math.PI / 4, 0); });
    part(g, ball(6), paint(0xffd95a), m => m.position.set(0, 158, -22));
    part(g, new T.CylinderGeometry(1.8, 1.8, 70, 8), paint(0xffd95a), m => { m.position.set(34, 156, 6); m.rotation.set(Math.PI / 2 - 0.1, 0, -0.9); }, false);
    part(g, new T.CylinderGeometry(3, 7, 30, 10), paint(0xffd95a), m => m.position.set(66, 134, 30));
  },
  glasses(g) {
    const rim = paint(0x3a3f7a);
    for (const x of [-31, 31]) {
      part(g, ring(24, 2.6), rim, m => { m.position.set(x, 42, 60); m.scale.y = 0.94; }, false);
      part(g, new T.CircleGeometry(23, 40), paint(0xbfe3ff, 0.22), m => { m.position.set(x, 42, 59); m.scale.y = 0.94; }, false);
      part(g, new T.CylinderGeometry(2.2, 2.2, 66, 8), rim, m => { m.position.set(x < 0 ? -60 : 60, 46, 28); m.rotation.x = Math.PI / 2; m.rotation.z = x < 0 ? -0.18 : 0.18; }, false);
    }
    part(g, ring(8, 2.4, Math.PI), rim, m => m.position.set(0, 43, 60), false);
  },
  headphones(g) {
    part(g, ring(94, 7, Math.PI), paint(0xf4f6ff), m => { m.position.set(0, 56, -20); m.scale.y = 1.02; });
    for (const x of [-94, 94]) {
      part(g, new T.CylinderGeometry(26, 26, 20, 32), paint(0x4d6bff), m => { m.position.set(x, 50, -14); m.rotation.z = Math.PI / 2; });
      part(g, new T.CylinderGeometry(15, 15, 5, 32), paint(0xbfd0ff), m => { m.position.set(x * 1.13, 50, -14); m.rotation.z = Math.PI / 2; });
    }
  },
  flower(g) {
    const at = new T.Group();
    at.position.set(-62, 104, 38);
    at.rotation.set(-0.25, -0.6, 0.2);
    g.add(at);
    for (let i = 0; i < 6; i++) {
      const a = i / 6 * Math.PI * 2;
      part(at, ball(13), paint(0xff9ec4), m => { m.position.set(Math.cos(a) * 16, Math.sin(a) * 16, 0); m.scale.set(1.15, 0.8, 0.45); m.rotation.z = a; });
    }
    part(at, ball(9), paint(0xffe27a), m => m.position.set(0, 0, 6));
  },
  bow(g) {
    const at = new T.Group();
    at.position.set(56, 118, 26);
    at.rotation.set(-0.3, 0.45, -0.35);
    g.add(at);
    for (const s of [-1, 1]) part(at, ball(20), paint(0xff5d7a), m => { m.position.set(s * 22, 0, 0); m.scale.set(1.15, 0.8, 0.5); m.rotation.z = s * 0.35; });
    part(at, ball(9.5), paint(0xd93a5a), m => m.position.z = 5);
  }
};

const BODY = {
  scarf(g) {
    const red = paint(0xe23b4e), white = paint(0xffffff);
    part(g, ring(39, 12), red, m => { m.position.set(0, -15, 0); m.rotation.x = Math.PI / 2 + 0.12; m.scale.set(1, 1.05, 1); });
    part(g, new T.BoxGeometry(21, 46, 8), red, m => { m.position.set(19, -42, 48); m.rotation.set(-0.12, 0.2, 0.1); });
    part(g, new T.BoxGeometry(22, 7, 9), white, m => { m.position.set(20.5, -53, 49.5); m.rotation.set(-0.12, 0.2, 0.1); }, false);
  }
};

export const NAMES = [...Object.keys(HEAD), ...Object.keys(BODY)];

// Под этими шапками её хохолок прячется, иначе он протыкает ткань.
const COVERS = ['santa', 'nightcap', 'wizard', 'crown', 'gradcap'];

export function createWardrobe(head) {
  const made = {}, sprout = head.getObjectByName('Sprout');
  return names => {
    if (sprout) sprout.scale.setScalar(names.some(n => COVERS.includes(n)) ? 0.001 : 1);
    for (const name of NAMES) {
      const on = names.includes(name);
      if (on && !made[name]) {
        // Шарф держится на шее, то есть у подбородка: двигается вместе с головой.
        made[name] = new T.Group();
        (HEAD[name] || BODY[name])(made[name]);
        head.add(made[name]);
      }
      if (made[name]) made[name].visible = on;
    }
  };
}

// ------------------------------------------------------------ частицы поверх сцены
export function createEffects() {
  const canvas = document.createElement('canvas');
  canvas.style.cssText = 'position:fixed;inset:0;width:100vw;height:100vh;pointer-events:none;background:transparent';
  document.body.appendChild(canvas);
  const c = canvas.getContext('2d');
  let bits = [], kind = '', until = 0, last = 0, budget = 0, clean = true;
  const R = Math.random;
  const COLORS = ['#ff5d7a', '#ffd95a', '#59b7ff', '#7be08a', '#b18cff'];
  const spawn = {
    snow: (w, h) => ({ x: R() * w, y: -8, vx: 0, vy: 26 + R() * 26, r: 1.6 + R() * 2.6, life: 14, spin: R() * 6 }),
    hearts: (w, h) => ({ x: w * (0.3 + R() * 0.4), y: h * (0.42 + R() * 0.1), vx: 0, vy: -42 - R() * 26, r: 6 + R() * 6, life: 1.9, spin: R() * 6 }),
    zzz: (w, h) => ({ x: w * 0.68, y: h * 0.3, vx: 9, vy: -17, r: 11 + R() * 5, life: 3.2, spin: R() * 6 }),
    notes: (w, h) => ({ x: w * (R() < 0.5 ? 0.14 + R() * 0.1 : 0.76 + R() * 0.1), y: h * 0.62, vx: 0, vy: -48, r: 15 + R() * 6, life: 2.3, spin: R() * 6, t: R() < 0.5 ? '♪' : '♫', col: COLORS[R() * 5 | 0] }),
    confetti: (w, h) => ({ x: w / 2, y: h * 0.42, vx: (R() - 0.5) * 300, vy: -150 - R() * 170, g: 330, r: 3 + R() * 3, life: 2.4, spin: R() * 6, col: COLORS[R() * 5 | 0] }),
    stars: (w, h) => ({ x: w * (0.12 + R() * 0.76), y: h * (0.12 + R() * 0.5), vx: 0, vy: -4, r: 4 + R() * 5, life: 1.2, spin: 0 })
  };
  const RATE = { snow: 11, hearts: 7, zzz: 0.9, notes: 3, confetti: 150, stars: 7 };

  function draw(b, k) {
    const fade = Math.min(1, b.age * 5, (b.life - b.age) * 2.2);
    c.globalAlpha = Math.max(0, fade);
    c.lineWidth = 1.4;
    c.strokeStyle = '#191c3b';
    if (k === 'snow') {
      c.fillStyle = '#ffffff'; c.beginPath(); c.arc(b.x + Math.sin(b.age * 1.4 + b.spin) * 9, b.y, b.r, 0, 7); c.fill();
      c.lineWidth = 0.6; c.strokeStyle = '#9db4e8'; c.stroke();
    } else if (k === 'hearts') {
      const x = b.x + Math.sin(b.age * 4 + b.spin) * 6, r = b.r;
      c.fillStyle = '#ff6f91'; c.beginPath(); c.moveTo(x, b.y + r);
      c.bezierCurveTo(x - r * 1.7, b.y - r * 0.2, x - r * 0.8, b.y - r * 1.4, x, b.y - r * 0.4);
      c.bezierCurveTo(x + r * 0.8, b.y - r * 1.4, x + r * 1.7, b.y - r * 0.2, x, b.y + r); c.fill(); c.stroke();
    } else if (k === 'zzz' || k === 'notes') {
      const text = b.t || 'z', x = b.x + Math.sin(b.age * 3 + b.spin) * 5;
      c.font = `900 ${b.r + (k === 'zzz' ? b.age * 4 : 0)}px "Segoe UI", sans-serif`;
      c.lineWidth = 3; c.strokeStyle = '#ffffff'; c.strokeText(text, x, b.y);
      c.fillStyle = b.col || '#4d6bff'; c.fillText(text, x, b.y);
    } else if (k === 'confetti') {
      c.save(); c.translate(b.x, b.y); c.rotate(b.spin + b.age * 7); c.fillStyle = b.col;
      c.fillRect(-b.r, -b.r * 0.6 * Math.abs(Math.cos(b.age * 9)), b.r * 2, b.r * 1.2 * Math.abs(Math.cos(b.age * 9)) + 0.6); c.restore();
    } else {
      const r = b.r * Math.sin(Math.PI * Math.min(1, b.age / b.life));
      c.fillStyle = '#ffe27a'; c.beginPath();
      for (let i = 0; i < 8; i++) { const a = i * Math.PI / 4, q = i % 2 ? r * 0.32 : r; c.lineTo(b.x + Math.cos(a) * q, b.y + Math.sin(a) * q); }
      c.closePath(); c.fill(); c.lineWidth = 0.8; c.stroke();
    }
  }
  return {
    start(name, ms) {
      const next = spawn[name] ? name : '';
      if (next !== kind) bits = [];
      kind = next; until = performance.now() + ms; budget = kind ? 1 : 0;
    },
    step(now) {
      const dt = Math.min(0.1, (now - (last || now)) / 1000); last = now;
      if (!kind && !bits.length) {
        if (!clean) { c.clearRect(0, 0, canvas.width, canvas.height); clean = true; }
        return;
      }
      const w = innerWidth, h = innerHeight, d = Math.min(devicePixelRatio, 2);
      if (canvas.width !== Math.round(w * d) || canvas.height !== Math.round(h * d)) { canvas.width = Math.round(w * d); canvas.height = Math.round(h * d); }
      c.setTransform(d, 0, 0, d, 0, 0); c.clearRect(0, 0, w, h); clean = false;
      if (now < until) for (budget += dt * RATE[kind]; budget >= 1 && bits.length < 90; budget--) bits.push({ age: 0, k: kind, ...spawn[kind](w, h) });
      else if (!bits.length) kind = '';
      bits = bits.filter(b => (b.age += dt) < b.life && b.y < h + 12);
      for (const b of bits) { b.vy += (b.g || 0) * dt; b.x += b.vx * dt; b.y += b.vy * dt; draw(b, b.k); }
      c.globalAlpha = 1;
    }
  };
}

// ------------------------------------------------------------ Мия 4.2: краска
// [оттенок 0..1, сколько цвета, яркость]; null — родной цвет текстуры.
const HAIR = {
  pink: [0.94, 0.78, 1.22], lilac: [0.76, 0.75, 1.15], mint: [0.45, 0.72, 1.12], red: [0.995, 1.1, 1.05],
  blonde: [0.115, 0.85, 1.55], silver: [0.62, 0.16, 1.5], black: [0.66, 0.35, 0.42], green: [0.36, 0.85, 0.95], orange: [0.055, 1.1, 1.3]
};
const DRESS = {
  pink: [0.94, 0.62, 3.1], lilac: [0.76, 0.6, 2.6], mint: [0.45, 0.65, 2.4], red: [0.985, 1.1, 2.4],
  blonde: [0.12, 0.8, 3.2], silver: [0.62, 0.1, 3.2], black: [0.66, 0.2, 0.6], green: [0.38, 0.85, 1.9], orange: [0.06, 1.05, 3.0]
};
const EYES = {
  pink: [0.93, 0.8, 1.1], lilac: [0.77, 0.85, 1.05], mint: [0.47, 0.9, 1.0], red: [0.99, 1.0, 1.0],
  blonde: [0.12, 1.0, 1.1], silver: [0.6, 0.2, 1.05], black: [0.66, 0.3, 0.6], green: [0.37, 0.95, 0.95], orange: [0.07, 1.05, 1.05]
};
const native = () => ({ value: new T.Vector4(0, 1, 1, 0) });
const dyes = { hair: native(), dress: native(), eyes: native() };
const ROLE = {
  wave: 'hair', lock: 'hair', fin: 'hair', '71aff1': 'hair',
  silk: 'dress', '27294c': 'dress', '343d73': 'dress',
  face: 'eyes'
};
export const DYE_GLSL = `uniform vec4 dye;
vec3 dyed(vec3 lin){
  if (dye.w < 0.5) return lin;
  vec3 c = pow(max(lin, 0.0), vec3(1.0 / 2.2));
  float hi = max(c.r, max(c.g, c.b)), lo = min(c.r, min(c.g, c.b));
  float s = clamp((hi - lo) / max(hi, 1e-4) * dye.y, 0.0, 1.0), v = clamp(hi * dye.z, 0.0, 1.0);
  vec3 k = abs(fract(vec3(dye.x) + vec3(0.0, 2.0 / 3.0, 1.0 / 3.0)) * 6.0 - 3.0) - 1.0;
  return pow(v * mix(vec3(1.0), clamp(k, 0.0, 1.0), s), vec3(2.2));
}
`;
export const dyeFor = name => dyes[ROLE[name]] || null;
export function setDye(list) {
  const want = Object.fromEntries(String(list || '').split(',').filter(Boolean).map(p => p.split('-')));
  for (const [role, table] of [['hair', HAIR], ['dress', DRESS], ['eyes', EYES]]) {
    const c = table[want[role]];
    dyes[role].value.set(...(c || [0, 1, 1]), c ? 1 : 0);
  }
}

// ------------------------------------------------------------ Мия 4.2: китёнок
export function createWhale(scene, camera) {
  const pet = new T.Group(), skin = paint(0x5f97ff), belly = paint(0xf4f8ff), dark = paint(INK);
  part(pet, ball(17), skin, m => m.scale.set(1.28, 0.92, 0.98));
  part(pet, ball(15.6), belly, m => { m.position.set(2.4, -3.6, 0); m.scale.set(1.22, 0.8, 0.98); }, false);
  const tail = new T.Group();
  tail.position.set(-19, 2, 0);
  pet.add(tail);
  part(tail, new T.ConeGeometry(7.5, 19, 20), skin, m => { m.position.set(-5, 1, 0); m.rotation.z = 1.35; });
  for (const s of [-1, 1]) part(tail, ball(7), skin, m => { m.position.set(-15, 5, s * 6.5); m.scale.set(0.8, 0.38, 1.25); m.rotation.set(-s * 0.35, s * 0.55, 0); });
  const fins = [-1, 1].map(s => {
    const fin = new T.Group();
    fin.position.set(1, -6, s * 14);
    pet.add(fin);
    part(fin, ball(6.5), skin, m => { m.position.z = s * 4; m.scale.set(0.8, 0.3, 1.3); });
    return fin;
  });
  const eyes = [-1, 1].map(s => {
    const eye = new T.Group();
    eye.position.set(14.5, 1.5, s * 10.5);
    pet.add(eye);
    part(eye, ball(2.7), dark, null, false);
    part(eye, ball(1), belly, m => m.position.set(1.6, 1.2, s * 1.2), false);
    part(pet, ball(2.4), paint(0xffa9c0), m => { m.position.set(14.6, -3.6, s * 10.6); m.scale.set(0.7, 0.55, 0.9); }, false);
    return eye;
  });
  const drops = Array.from({ length: 6 }, () => part(pet, ball(1.8), paint(0x9fd4ff), null, false));
  pet.visible = false;
  scene.add(pet);

  let shown = false, scale = 0, side = 1, from = 1, moveAt = -1e9, nextMove = 0, trick = '', trickAt = 0, spoutAt = 0, last = 0;
  const ease = u => u * u * (3 - 2 * u), at = new T.Vector3(), right = new T.Vector3();
  return {
    show(on) { shown = on; },
    trick(name) { trick = name; trickAt = performance.now(); },
    step(now, asleep, headPos) {
      const dt = Math.min(0.1, (now - (last || now)) / 1000); last = now;
      scale += ((shown ? 1 : 0) - scale) * (1 - Math.exp(-5 * dt));
      pet.visible = scale > 0.02;
      if (!pet.visible) return;
      const t = now / 1000;
      if (now > nextMove && !asleep) {
        if (nextMove) { from = side; side = -side; moveAt = now; }
        nextMove = now + 14000 + Math.random() * 16000;
      }
      const u = Math.min(1, (now - moveAt) / 2600), go = ease(Math.max(0, u));
      const x = T.MathUtils.lerp(from, side, go), pass = Math.sin(Math.PI * go);
      if (asleep) {
        // Засыпает у неё под боком.
        at.set(side * 118, 28 + Math.sin(t * 1.5) * 1.5, 40);
      } else {
        at.set(x * 132, headPos.y + 72 + Math.sin(t * 1.7) * 7 + pass * 34, 30 - pass * 150);
      }
      const k = 1 - Math.exp(-(asleep ? 2 : 9) * dt);
      right.set(1, 0, 0).applyQuaternion(camera.quaternion);
      const target = new T.Vector3().addScaledVector(right, at.x).add(new T.Vector3(0, at.y, at.z));
      pet.position.lerp(target, pet.userData.placed ? k : 1);
      pet.userData.placed = true;
      // В полёте смотрит по ходу, иначе носиком к ней.
      const facing = pass > 0.05 ? (side > from ? 0.35 : Math.PI - 0.35) : (side > 0 ? Math.PI + 0.75 : -0.75);
      let turn = facing - pet.rotation.y;
      turn = Math.atan2(Math.sin(turn), Math.cos(turn));
      pet.rotation.y += turn * (1 - Math.exp(-5 * dt));
      pet.rotation.z = asleep ? 0 : Math.sin(t * 1.7 + 1) * 0.1;
      const tu = (now - trickAt) / 1300;
      pet.rotation.x = 0;
      if (trick === 'flip' && tu < 1) pet.rotation.z += Math.PI * 2 * ease(tu);
      else if (trick) trick = '';
      pet.scale.setScalar(scale * (asleep ? 0.92 : 1));
      tail.rotation.z = Math.sin(t * (pass > 0.05 ? 11 : 4)) * 0.22;
      fins.forEach((f, i) => { f.rotation.x = (i ? 1 : -1) * (0.25 + Math.sin(t * 4) * 0.25); });
      const blink = asleep || (t % 4.3) < 0.13;
      eyes.forEach(e => e.scale.set(1, blink ? 0.12 : 1, 1));
      if (now - spoutAt > 11000 || (tu < 0.05 && trick)) spoutAt = now;
      const su = (now - spoutAt) / 1000;
      drops.forEach((d, i) => {
        const q = su - i * 0.05;
        d.visible = !asleep && q > 0 && q < 0.9;
        const a = i / drops.length * Math.PI * 2;
        d.position.set(4 + Math.cos(a) * 9 * q, 15 + 42 * q - 52 * q * q, Math.sin(a) * 9 * q);
      });
    }
  };
}
