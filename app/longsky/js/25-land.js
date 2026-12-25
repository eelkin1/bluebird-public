const LSG = { docs: new Map(), pics: new Map(), queue: [], busy: false, three: null, gl: null };
const LS_THREE = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js";   // the same file the 3D sky loads
const lsLandId = (lat, lon) => "land-" + String(Math.round(Math.abs(lat) * 100)).padStart(4, "0") + (lat >= 0 ? "n" : "s") + String(Math.round(Math.abs(lon) * 100)).padStart(4, "0") + (lon >= 0 ? "e" : "w");

function lsThree() {
  if (window.THREE) return Promise.resolve();
  return LSG.three || (LSG.three = new Promise((ok, no) => { const s = document.createElement("script"); s.src = LS_THREE; s.async = true; s.onload = ok; s.onerror = () => no(new Error("three.js did not load")); document.head.append(s); }));
}
/** The app has looked and this place has no land yet: its picture is still to come. */
const lsLandless = (at) => { const d = at && LSG.docs.get(lsLandId(at.lat, at.lon)); return !!(d && !d.near && d.tries) && !LSG.off; };
/** A place's land, once it has arrived; asks for it the first time. */
function lsLand(lat, lon) {
  const id = lsLandId(lat, lon), have = LSG.docs.get(id);
  if ((have && !(have.none && Date.now() - have.none > (have.tries < 10 ? 55000 : HOUR))) || !state.db) return have && have.near ? have : null;      // a new place's land comes within a minute or two of its plan, or with the hourly run
  const tries = (have && have.tries) || 0; LSG.docs.set(id, { waiting: true, tries });
  state.db.collection("scenes").doc(id).get().then((d) => {
    const raw0 = d && d.exists ? obj(d.data()) : null, v = raw0 && raw0.kind === "land" ? Object.assign({}, raw0, { near: Object.assign({}, raw0.near), wide: Object.assign({}, raw0.wide) }) : null;      // the database's own copy is frozen
    if (!v) { LSG.docs.set(id, { none: Date.now(), tries: tries + 1 }); if (!tries) lsSoon(() => render(false)); if (tries < 9) setTimeout(() => lsLand(lat, lon), 60000); return; }
    for (const k of ["near", "wide"]) {
      const g = v[k], raw = atob(g.h), n = raw.length; g.m = new Float32Array(n); g.sea = new Uint8Array(n);
      for (let i = 0; i < n; i++) { const b = raw.charCodeAt(i); g.sea[i] = b ? 0 : 1; g.m[i] = b ? g.lo + g.span * ((b - 1) / 254) ** 2 : 0; }
      for (let p = 0; p < 2; p++) lsSmooth(g);
    }
    const t = v.wide.town ? atob(v.wide.town) : ""; v.wide.lit = (a) => (t.charCodeAt(a >> 3) >> (7 - (a & 7))) & 1;   // charCodeAt past the end is NaN, and NaN >> n is 0
    LSG.docs.set(id, Object.assign(v, { id })); LSW.key2 = ""; lsSoon(() => render(false));
  }).catch(() => { LSG.docs.delete(id); });
  return null;
}
function lsSmooth(g) {
  const { n, m, sea } = g, q = m.slice(), sh = g.lo + Math.min(1.5, g.span * 0.05);
  for (let j = 1; j < n - 1; j++) for (let i = 1; i < n - 1; i++) { const a = j * n + i; if (sea[a]) continue; let t = 0; for (const d of [-n - 1, -n, -n + 1, -1, 0, 1, n - 1, n, n + 1]) t += sea[a + d] ? sh : q[a + d]; m[a] = t / 9; }
}
/** Where the sun is, degrees from north. */
function lsSunAz(t, lat, lon) {
  const e = sunElevation(t, lat, lon) * Math.PI / 180, la = lat * Math.PI / 180, d = (t - Date.UTC(2000, 0, 1, 12)) / 864e5, g = (357.529 + 0.98560028 * d) * Math.PI / 180;
  const L = (280.459 + 0.98564736 * d + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)) * Math.PI / 180, dec = Math.asin(Math.sin(23.439 * Math.PI / 180) * Math.sin(L));
  const c = lsClamp((Math.sin(dec) - Math.sin(e) * Math.sin(la)) / Math.max(1e-6, Math.cos(e) * Math.cos(la)), -1, 1), az = Math.acos(c) * 180 / Math.PI;
  return sunElevation(t + 60000, lat, lon) > sunElevation(t, lat, lon) ? az : 360 - az;
}

// ---- the kinds of light and weather a picture is drawn for
const LS_LIGHT = (() => {
  const day = { lo: "#96936c", hi: "#bdac84", wood: "#64704f", wood2: "#8d8159", wn: "#3677b4", wf: "#9cc6e8", haze: "#cfe2f3", sky: "#bcd6ff", ground: "#6a5c48", hemi: 0.75, sunc: "#fff1da", sun: 1.8, up: 38, f0: 30, f1: 80, tower: "#dfe3ea" };
  return { day,
    dusk: { ...day, lo: "#7f8a50", hi: "#ad9a62", wood: "#4f6a3c", wood2: "#6f7d42", wn: "#4a6fb4", wf: "#e59a8a", haze: "#f3a581", sky: "#a9b2f0", hemi: 0.8, sunc: "#ffae74", sun: 2.1, up: 16 },
    dawn: { ...day, lo: "#87905c", hi: "#b5a273", wood: "#546b45", wood2: "#758049", wn: "#5a7fbe", wf: "#e8b49c", haze: "#f6c3a0", sky: "#b4c4f4", hemi: 0.8, sunc: "#ffc494", sun: 1.9, up: 15 },
    night: { ...day, lo: "#4b5468", hi: "#5f6a80", wood: "#363f52", wood2: "#444b5c", wn: "#1b2f56", wf: "#293f6e", haze: "#2a4176", sky: "#93a0c4", ground: "#141b30", sunc: "#a8c2ff", sun: 0.95, up: 42, tower: "#8b93a8" },
    cloud: { ...day, lo: "#83835f", hi: "#a3966f", wood: "#55644a", wood2: "#7a7353", wn: "#5b7f9f", wf: "#b4c6d6", haze: "#cfdbe7", sky: "#d5e2f2", hemi: 0.95, sun: 0.75, sunc: "#ffffff" },
    wet: { ...day, lo: "#5f6a5c", hi: "#76755f", wood: "#46554c", wood2: "#5d6152", wn: "#2f4d69", wf: "#5a7490", haze: "#5d738d", sky: "#9db3cd", hemi: 1.05, sun: 0.45, sunc: "#c4d4ea", f0: 20, f1: 62, tower: "#aab3bf" },
    nightwet: { ...day, lo: "#39425a", hi: "#475169", wood: "#2a3245", wood2: "#343c50", wn: "#16243f", wf: "#1f2f50", haze: "#22304d", sky: "#7683a4", ground: "#11172a", sunc: "#8ea6d8", sun: 0.5, hemi: 0.8, up: 42, f0: 20, f1: 62, tower: "#6c748a" } };
})();
const LS_SNOW = { lo: "#e4ebf5", hi: "#ffffff", wood: "#3b5a4d", wood2: "#4d6a5b", wn: "#7fa3c6", wf: "#b9cfe4" };
/** How much of each kind of light there is at a moment: [[name, share], ...], most first. */
function lsLights(m, rising) {
  const night = lsInterp(m.el, [-9, -2], [1, 0]), low = lsInterp(m.el, [-9, -2, 3, 12], [0, 1, 1, 0]), wet = lsClamp(Math.max(m.rain, m.snow * 0.6) * 1.2, 0, 1), grey = lsClamp((m.cloud - 0.4) / 0.4, 0, 1) * (1 - wet), day = Math.max(0, 1 - night - low);
  const w = { night: night * (1 - wet), nightwet: night * wet, [rising ? "dawn" : "dusk"]: low * (1 - wet) * (1 - 0.6 * grey), day: day * (1 - wet) * (1 - grey), cloud: day * grey + low * 0.6 * grey, wet: (low + day) * wet };
  const out = Object.entries(w).filter((x) => x[1] > 0.02).sort((a, b) => b[1] - a[1]), sum = out.reduce((a, x) => a + x[1], 0) || 1;
  return out.map(([k, v]) => [k, v / sum]);
}

/** Ask for a picture; null until it is drawn. `make` draws it into a canvas, one picture a turn so nothing stutters. */
function lsPicture(key, make) {
  const p = LSG.pics.get(key);
  if (p) { p.used = Date.now(); return p.cv; }
  if (!LSG.queue.some((q) => q.key === key)) LSG.queue.push({ key, make });
  if (!LSG.busy && !LSG.off) { LSG.busy = true; lsThree().then(() => setTimeout(lsDrawNext, 30)).catch((e) => { LSG.off = true; LSG.busy = false; console.warn("no 3D land:", e.message); }); }
  return null;
}
function lsDrawNext() {
  const q = LSG.queue.shift();
  if (!q) { LSG.busy = false; return; }
  try { const t = performance.now(), cv = q.make(); LSG.pics.set(q.key, { cv, used: Date.now(), ms: Math.round(performance.now() - t) }); }
  catch (e) { LSG.off = true; LSG.busy = false; LSG.queue.length = 0; console.warn("no 3D land:", e.message); return; }
  if (LSG.pics.size > 26 + 12 * (LSW.p && LSW.p.parts ? LSW.p.parts.length - 1 : 0)) { const old = [...LSG.pics].sort((a, b) => a[1].used - b[1].used)[0]; LSG.pics.delete(old[0]); }
  lsLandReady();
  setTimeout(lsDrawNext, 30);
}
function lsRenderer(w, hh) {
  const T = window.THREE;
  if (!LSG.gl) { LSG.gl = new T.WebGLRenderer({ alpha: true, antialias: true, preserveDrawingBuffer: true }); LSG.gl.shadowMap.enabled = true; LSG.gl.shadowMap.type = T.PCFSoftShadowMap; LSG.gl.outputEncoding = T.sRGBEncoding; LSG.gl.toneMapping = T.ACESFilmicToneMapping; LSG.gl.toneMappingExposure = 1.05; LSG.gl.setPixelRatio(1); }
  LSG.gl.setSize(w, hh, false); LSG.gl.setClearColor(0, 0);
  return LSG.gl;
}
function lsShoot(scene, cam, w, hh) {
  const gl = lsRenderer(w, hh); gl.render(scene, cam);
  const cv = document.createElement("canvas"); cv.width = w; cv.height = hh; cv.getContext("2d").drawImage(gl.domElement, 0, 0);
  scene.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); if (o.dispose && o.isInstancedMesh) o.dispose(); if (o.shadow && o.shadow.map) o.shadow.map.dispose(); });
  return cv;
}
const lsTone = (hex) => new window.THREE.Color(hex).convertSRGBToLinear();
/** The pin that marks the place: a white stem and an orange ball, seen through anything in front of it. */
function lsPin(scene, x, y, z, s) {
  const T = window.THREE, top = (o) => Object.assign(new T.MeshStandardMaterial(Object.assign({ roughness: 0.35, depthTest: false, transparent: true, fog: false }, o)));
  const stem = new T.Mesh(new T.CylinderGeometry(s * 0.13, s * 0.13, s * 3.4, 12), top({ color: 0xffffff, emissive: 0xffffff, emissiveIntensity: 0.35 })), ball = new T.Mesh(new T.SphereGeometry(s, 28, 28), top({ color: lsTone("#ff5a2a"), emissive: lsTone("#ff5a2a"), emissiveIntensity: 0.45 }));
  stem.position.set(x, y + s * 1.7, z); ball.position.set(x, y + s * 3.7, z); stem.renderOrder = 98; ball.renderOrder = 99; scene.add(stem, ball);
}

/** The landscape from behind the place, looking the way bb/land.py chose. look: {light, snow, az}. */
function lsLandscape(doc, look, w, hh) {
  const T = window.THREE, g = doc.wide, { n, km, m, sea } = g, L = Object.assign({}, LS_LIGHT[look.light], look.snow ? LS_SNOW : null), S = new T.Scene(), V = (x, y, z) => new T.Vector3(x, y, z);
  const f = doc.face * Math.PI / 180, dx = Math.sin(f), dz = -Math.cos(f), at = (along, side) => [dx * along - dz * side, dz * along + dx * side], wide = w / hh > 1.6;
  const tall = lsClamp(1.05 / (g.span / 1000), 1.6, 6.5) / 1000, idx = (x, z) => { const i = Math.round((x / km + 0.5) * (n - 1)), j = Math.round((z / km + 0.5) * (n - 1)); return i < 0 || j < 0 || i >= n || j >= n ? -1 : j * n + i; };
  const [px, pz] = at(-doc.ahead_km, 0), here = idx(px, pz), base = Math.max(g.lo, 0), Y = (a) => (a < 0 ? 0 : sea[a] ? -0.12 : (m[a] - base) * tall + 0.02), back = wide ? 18 : 15.6;
  const c = at(-doc.ahead_km - back, 0.7), aim = at(-doc.ahead_km + 8.9, wide ? 1 : 0.7);
  let near = 0; for (let k = 0; k <= 10; k++) for (const s of [-3, 0, 3]) { const [x, z] = at(-doc.ahead_km - back + k * 1.3, s); near = Math.max(near, Y(idx(x, z))); }
  const cy = Math.max(9.2 + Y(here) * 0.8, near + 3.5), cam = new T.PerspectiveCamera(wide ? 20 : 33.4, w / hh, 0.5, 300);
  cam.position.set(c[0], cy, c[1]); cam.lookAt(aim[0], cy - 10.9 + (wide ? 2 : 0), aim[1]);
  const geo = new T.PlaneGeometry(km, km, n - 1, n - 1); geo.rotateX(-Math.PI / 2);
  const p = geo.attributes.position, col = new Float32Array(n * n * 4), lo = lsTone(L.lo), hi = lsTone(L.hi), wn = lsTone(L.wn), wf = lsTone(L.wf), wood = lsTone(L.wood);
  for (let a = 0; a < n * n; a++) {
    p.setY(a, Y(a));
    const d = Math.hypot(p.getX(a) - c[0], p.getZ(a) - c[1]), i = a % n, j = (a / n) | 0;
    const q = sea[a] ? wn.clone().lerp(wf, lsClamp((d - 18) / 32, 0, 1)) : lo.clone().lerp(hi, lsClamp((m[a] - base) / Math.max(95, g.span * 0.7), 0, 1));
    if (!sea[a] && !look.snow) q.lerp(wood, 0.55 * Math.max(0, 0.15 + 0.5 * Math.sin(i * 0.31 + Math.sin(j * 0.17) * 2) * Math.cos(j * 0.27 + Math.sin(i * 0.12) * 2)));
    const k = 1 + (((a * 7919) % 101) / 101 - 0.5) * 0.05; col.set([q.r * k, q.g * k, q.b * k, 1 - lsClamp((d - 36) / 22, 0, 1)], a * 4);
  }
  geo.setAttribute("color", new T.BufferAttribute(col, 4)); geo.computeVertexNormals();
  const ground = new T.Mesh(geo, new T.MeshStandardMaterial({ vertexColors: true, roughness: 0.95, transparent: true })); ground.castShadow = ground.receiveShadow = true; S.add(ground);
  S.fog = new T.Fog(lsTone(L.haze), L.f0, L.f1); S.add(new T.HemisphereLight(lsTone(L.sky), lsTone(L.ground), L.hemi));
  const az = look.az * Math.PI / 180, up = L.up * Math.PI / 180, sun = new T.DirectionalLight(lsTone(L.sunc), L.sun); sun.position.set(aim[0] + Math.sin(az) * Math.cos(up) * 55, Math.sin(up) * 55, aim[1] - Math.cos(az) * Math.cos(up) * 55); sun.target.position.set(aim[0], 0, aim[1]);
  sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); Object.assign(sun.shadow.camera, { left: -36, right: 36, top: 36, bottom: -36, near: 1, far: 140 }); sun.shadow.radius = 3; sun.shadow.normalBias = 0.14; S.add(sun, sun.target);
  // woods: thicker near by, none above the tree line (which drops toward the poles)
  const treeline = Math.max(150, 3900 - 52 * Math.abs(doc.lat)), rnd = lsRandom(77), ball = new T.IcosahedronGeometry(1, 1), many = wide ? 17000 : 12000, M = new T.Matrix4(), Q = new T.Quaternion();
  const woods = [L.wood, L.wood2].map((h2) => new T.InstancedMesh(ball, new T.MeshStandardMaterial({ color: lsTone(h2), roughness: 1 }), many)), count = [0, 0];
  for (let t = 0; t < many * 5 && count[0] + count[1] < many; t++) {
    const r = 4.5 + rnd() * rnd() * 32, a = (rnd() - 0.5) * (wide ? 1.5 : 0.85), [x, z] = at(-doc.ahead_km - back + Math.cos(a) * r, 0.7 + Math.sin(a) * r), k = idx(x, z);
    if (k < 0 || sea[k] || m[k] > treeline) continue;
    if (Math.sin(x * 2.1 + Math.sin(z * 1.7) * 1.4) * Math.cos(z * 1.9 + Math.sin(x * 1.3)) + 0.25 * Math.sin(x * 7) * Math.cos(z * 6) < -0.02 + rnd() * 0.3) continue;
    const s = (0.07 + 0.07 * rnd()) * 0.86 * (1 + r / 40), which = rnd() < 0.55 ? 0 : 1; woods[which].setMatrixAt(count[which]++, M.compose(V(x, Y(k) + s * 0.55, z), Q, V(s, s * 1.05, s)));
  }
  woods.forEach((o, i) => { o.count = count[i]; o.castShadow = o.receiveShadow = true; S.add(o); });
  const cLat = doc.lat + doc.ahead_km / 111.2 * Math.cos(f), cLon = doc.lon + doc.ahead_km / 111.2 * Math.sin(f) / Math.cos(doc.lat * Math.PI / 180), box = new T.BoxGeometry(1, 1, 1);
  for (const [la, lo2, high] of arr(doc.towers)) { const x = (lo2 - cLon) * 111.2 * Math.cos(cLat * Math.PI / 180), z = -(la - cLat) * 111.2, k = idx(x, z), o = new T.Mesh(box, new T.MeshStandardMaterial({ color: lsTone(L.tower), roughness: 0.6, emissive: lsTone("#ffd28a"), emissiveIntensity: look.light.startsWith("night") ? 0.16 : 0 })), y = high * 0.0062; o.scale.set(0.3, y, 0.3); o.position.set(x, Math.max(0, Y(k)) + y / 2, z); o.castShadow = true; S.add(o); }
  if (look.light.startsWith("night")) lsTownLights(S, doc, g, idx, Y, [px, pz], w / (wide ? 1500 : 390), rnd);
  if (!wide || look.pin) lsPin(S, px, Math.max(0, Y(here)), pz, 0.42);      // on the Mac the plans stand where it would
  return lsShoot(S, cam, w, hh);
}

/** Lights where the land is built up (bb/land.py `town`), thicker nearer. The towns are real, each light is a drawing. */
function lsTownLights(scene, doc, g, idx, Y, [px, pz], dot, rnd) {
  const T = window.THREE, pos = [], col = [], half = g.km / 2, put = (x, z) => { const k = idx(x, z), e = 0.4 + 0.6 * rnd(), warm = rnd() < 0.75; pos.push(x, Math.max(0, Y(k)) + 0.16, z); col.push(e, e * (warm ? 0.72 : 0.88), e * (warm ? 0.38 : 0.85)); };
  for (let t = 0; t < 26000 && pos.length < 9000; t++) { const x = (rnd() - 0.5) * 2 * half, z = (rnd() - 0.5) * 2 * half, k = idx(x, z), d = Math.hypot(x - px, z - pz); if (k < 0 || g.sea[k] || !g.lit(k) || d > 27 || rnd() > 1.1 - d / 30) continue; put(x, z); }
  for (const [la, lo] of arr(doc.towers)) { const f = doc.face * Math.PI / 180, cLat = doc.lat + doc.ahead_km / 111.2 * Math.cos(f), cLon = doc.lon + doc.ahead_km / 111.2 * Math.sin(f) / Math.cos(doc.lat * Math.PI / 180), x = (lo - cLon) * 111.2 * Math.cos(cLat * Math.PI / 180), z = -(la - cLat) * 111.2; for (let i = 0; i < 4; i++) { const u = x + (rnd() - 0.5) * 1.6, v = z + (rnd() - 0.5) * 1.6, k = idx(u, v); if (k >= 0 && !g.sea[k]) put(u, v); } }
  for (let i = 0; i < 14; i++) { const u = px + (rnd() - 0.5) * 2.6, v = pz + (rnd() - 0.5) * 2.6, k = idx(u, v); if (k >= 0 && !g.sea[k]) put(u, v); }
  const b = new T.BufferGeometry(); b.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); b.setAttribute("color", new T.Float32BufferAttribute(col, 3));
  scene.add(new T.Points(b, new T.PointsMaterial({ size: Math.max(1.6, 2.1 * dot), sizeAttenuation: false, vertexColors: true, transparent: true, opacity: 0.9, fog: false, depthWrite: false })));
}

/** The floating island. look: {light, snow, az, cloud 0-1, rain 0-1, flakes 0-1, gust m/s, still: too far off for odds}. */
function lsIsland(doc, look, w, hh) {
  const T = window.THREE, duke = doc.campus, g = doc.near, { n, m, sea } = g, L = Object.assign({}, LS_LIGHT[look.light], look.snow ? LS_SNOW : null, look.still ? { lo: "#c4c9d2", hi: "#dfe2e8", wn: "#9fb0c4", sunc: "#ffffff", sun: 1.3, hemi: 0.8 } : null), S = new T.Scene(), rnd = lsRandom(7), size = 10, V = (x, y, z) => new T.Vector3(x, y, z);
  const base = Math.max(g.lo, 0), tall = size / g.km / 1000 * (duke ? LS_STRETCH : lsClamp(1.35 / (g.span / 1000), 1.4, 9)), e = (i) => i / (n - 1) * size - size / 2, Y = (i, j) => { const a = lsClamp(j, 0, n - 1) * n + lsClamp(i, 0, n - 1); return sea[a] ? -0.03 : (m[a] - base) * tall; };
  const cam = new T.PerspectiveCamera(22, w / hh, 0.1, 200), az = 33 * Math.PI / 180, el = (duke ? 24 : 15) * Math.PI / 180, D = duke ? 29.5 * Math.max(1, 1.36 / (w / hh)) : 28.5 * Math.max(1, 1.22 / (w / hh)), eye = duke ? 0.35 : 0.75; cam.position.set(Math.sin(az) * Math.cos(el) * D, Math.sin(el) * D + eye, Math.cos(az) * Math.cos(el) * D); cam.lookAt(0, eye, 0);
  S.add(new T.HemisphereLight(lsTone(L.sky), lsTone(look.light === "night" ? "#1a2036" : "#8a7458"), L.hemi));
  const sa = look.az * Math.PI / 180, sun = new T.DirectionalLight(lsTone(L.sunc), duke ? Math.max(1.1, L.sun) : L.sun), up = Math.max(30, L.up) * Math.PI / 180; sun.position.set(Math.sin(sa) * Math.cos(up) * 22, Math.sin(up) * 22, -Math.cos(sa) * Math.cos(up) * 22); sun.castShadow = true; sun.shadow.mapSize.set(2048, 2048); Object.assign(sun.shadow.camera, { left: -10, right: 10, top: 10, bottom: -10, far: 60 }); sun.shadow.radius = 5; sun.shadow.bias = -0.0006; sun.shadow.normalBias = 0.03; if (duke) { const fine = w > 1100 ? 4096 : 2048; sun.shadow.mapSize.set(fine, fine); Object.assign(sun.shadow.camera, { left: -7.5, right: 7.5, top: 7.5, bottom: -7.5 }); sun.shadow.radius = 2; sun.shadow.bias = fine > 2048 ? -0.0022 : -0.0035; sun.shadow.normalBias = 0; } S.add(sun);
  const geo = new T.PlaneGeometry(size, size, n - 1, n - 1); geo.rotateX(-Math.PI / 2);
  const p = geo.attributes.position, col = new Float32Array(p.count * 3), lo = lsTone(L.lo), hi = lsTone(L.hi), wet = lsTone(L.wn), rock = lsTone(look.still ? "#cdd1d9" : look.snow ? "#c3cfdf" : "#94794a"), top = Math.max(0.4, g.span * tall * 0.75);
  for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) {
    const k = j * n + i, y = Y(i, j), slope = Math.hypot(Y(i + 1, j) - Y(i - 1, j), Y(i, j + 1) - Y(i, j - 1)) / (2 * size / n); p.setY(k, y);
    const q = sea[k] ? wet.clone() : lo.clone().lerp(hi, lsClamp(y / top, 0, 1)); if (!sea[k] && slope > 0.45) q.lerp(rock, Math.min(1, slope - 0.45)); const v = 1 + (rnd() - 0.5) * 0.05; col.set([q.r * v, q.g * v, q.b * v], k * 3);
  }
  geo.setAttribute("color", new T.BufferAttribute(col, 3)); geo.computeVertexNormals(); const ground = new T.Mesh(geo, duke ? lsCampusGround(look, L) : new T.MeshStandardMaterial({ vertexColors: true, roughness: 0.92 })); ground.castShadow = ground.receiveShadow = true; S.add(ground);
  // the cut sides and the ragged underside
  const strata = (look.still ? ["#b4bac6", "#a6adba", "#99a0ae", "#8c93a2"] : look.light.startsWith("night") ? ["#4d5a78", "#414d69", "#36415a", "#2c354b"] : look.snow ? ["#8b8f9c", "#737785", "#5f6371", "#4d5160"] : ["#7a6650", "#6a5644", "#594739", "#4b3c31"]).map(lsTone), depth = 0.35, R = 6;
  const side = (f, flip) => { const v = [], c2 = [], ix = []; for (let i = 0; i < n; i++) { const [x, z, ii, jj] = f(i), t = Math.max(-0.03, Y(ii, jj)); for (let q = 0; q <= R; q++) { v.push(x, t + (-depth - t) * (q / R), z); const s = strata[Math.min(3, Math.floor(q / R * 4))]; c2.push(s.r, s.g, s.b); } }
    for (let i = 0; i < n - 1; i++) for (let q = 0; q < R; q++) { const a = i * (R + 1) + q, b = a + R + 1; flip ? ix.push(a, b, a + 1, b, b + 1, a + 1) : ix.push(a, a + 1, b, b, a + 1, b + 1); }
    const G = new T.BufferGeometry(); G.setAttribute("position", new T.Float32BufferAttribute(v, 3)); G.setAttribute("color", new T.Float32BufferAttribute(c2, 3)); G.setIndex(ix); G.computeVertexNormals(); S.add(new T.Mesh(G, new T.MeshStandardMaterial({ vertexColors: true, roughness: 1, side: T.DoubleSide }))); };
  side((i) => [e(i), size / 2, i, n - 1]); side((i) => [size / 2, e(i), n - 1, i], true);
  const K = 90, under = new T.PlaneGeometry(size, size, K, K); under.rotateX(-Math.PI / 2); const uq = under.attributes.position, uc = new Float32Array(uq.count * 3);
  for (let k = 0; k < uq.count; k++) { const x = uq.getX(k), z = uq.getZ(k), e2 = 1 - Math.max(Math.abs(x), Math.abs(z)) / 5, a = 0.5 + 0.5 * Math.sin(x * 2.3 + Math.sin(z * 1.9) * 1.5) * Math.cos(z * 2.7 + Math.sin(x * 1.4)), b = 0.5 + 0.5 * Math.sin(x * 6.1 + z * 3.3) * Math.cos(z * 7.3 - x * 2), d = e2 <= 0 ? 0 : e2 ** 0.28 * 2.9 * (0.62 + 0.38 * a) + 0.22 * b * Math.min(1, e2 * 6);
    uq.setY(k, -depth - d); const c = strata[Math.min(3, 1 + Math.floor(d / 2.9 * 4))], v = 0.8 + 0.35 * b; uc.set([c.r * v, c.g * v, c.b * v], k * 3); }
  under.setAttribute("color", new T.BufferAttribute(uc, 3)); under.computeVertexNormals(); S.add(new T.Mesh(under, new T.MeshStandardMaterial({ vertexColors: true, roughness: 1, flatShading: true, side: T.DoubleSide })));
  const M = new T.Matrix4(), Q = new T.Quaternion(), treeline = Math.max(150, 3900 - 52 * Math.abs(doc.lat));
  const near = (x, z) => { const u = lsClamp((x + 5) / 10, 0, 0.9999) * (n - 1), v = lsClamp((z + 5) / 10, 0, 0.9999) * (n - 1), i = u | 0, j = v | 0, a = u - i, b = v - j; return (Y(i, j) * (1 - a) + Y(i + 1, j) * a) * (1 - b) + (Y(i, j + 1) * (1 - a) + Y(i + 1, j + 1) * a) * b; };
  const spot = duke ? lsCampusStand(S, look, near, tall, lsCampusLight(L)) : [0, 0];
  if (!look.still && !duke) {
    const cone = new T.ConeGeometry(0.05, 0.18, 6), many = 4200; cone.translate(0, 0.09, 0); const trees = new T.InstancedMesh(cone, new T.MeshStandardMaterial({ color: lsTone(look.snow ? "#37564b" : L.wood), roughness: 1 }), many); let c = 0;
    for (let t = 0; t < many * 8 && c < many; t++) { const i = (rnd() * n) | 0, j = (rnd() * n) | 0, k = j * n + i; if (sea[k] || m[k] > treeline || Math.sin(i * 0.16 + 3) * Math.cos(j * 0.14) + Math.sin(i * 0.07 - j * 0.1) < 0) continue; const s = 0.7 + rnd() * 0.7; trees.setMatrixAt(c++, M.compose(V(e(i) + (rnd() - 0.5) * 0.08, Y(i, j) - 0.01, e(j) + (rnd() - 0.5) * 0.08), Q, V(s, s, s))); }
    trees.count = c; trees.castShadow = trees.receiveShadow = true; S.add(trees);
  }
  const puffs = [], top2 = Math.max(3.3, g.span * tall + 1.7), puff = (x, y, z, s, k) => { for (let i = 0; i < k * 3; i++) { const a = rnd() * 6.28, d = Math.sqrt(rnd()) * s * 1.3, f = 1 - d / (s * 1.35), q = s * (0.16 + 0.34 * rnd()) * (0.55 + 0.65 * f); puffs.push([lsClamp(x + Math.cos(a) * d * 1.25, -4.7, 4.7), y + q * 0.35 + rnd() * f * s * 0.62, lsClamp(z + Math.sin(a) * d * 0.85, -4.7, 4.7), q]); } };
  if (!look.still && look.cloud > 0.12) { if (look.cloud < 0.4) { puff(2.4, top2 + 0.7, -2.3, 0.75, 13); puff(-3, top2 + 1, 1.5, 0.5, 10); } else { const k = look.rain > 0.4 ? 8 : 6; for (let i = 0; i < k; i++) for (let j = 0; j < k; j++) if (rnd() < look.cloud * 1.05) puff((i + 0.5 + (rnd() - 0.5) * 0.7) / k * 9.4 - 4.7, top2 + (rnd() - 0.5) * 0.25, (j + 0.5 + (rnd() - 0.5) * 0.7) / k * 9.4 - 4.7, size / k * 0.62 * (0.8 + rnd() * 0.5), 9); } }
  if (duke && look.cloud >= 0.4) puffs.splice(0, puffs.length, ...puffs.filter((q) => q[0] * Math.sin(az) + q[2] * Math.cos(az) < 0.8));      // seen from higher up, so the near clouds are left off: they would hide the tents
  if (puffs.length) { const c = lsTone(look.light.startsWith("night") ? "#5d6f9c" : look.rain > 0.4 ? "#66768f" : look.light === "dusk" || look.light === "dawn" ? "#ffe3d2" : "#eef2f8"), I = new T.InstancedMesh(new T.IcosahedronGeometry(1, 3), new T.MeshStandardMaterial({ color: c, roughness: 1, emissive: c, emissiveIntensity: look.rain > 0.4 ? 0.12 : 0.22 }), puffs.length); puffs.forEach((q, i) => I.setMatrixAt(i, M.compose(V(q[0], q[1], q[2]), Q, V(q[3], q[3] * 0.8, q[3])))); I.castShadow = !duke; I.receiveShadow = true; S.add(I); }
  if (look.rain > 0.1 && look.rain >= look.flakes) {
    const many = Math.round((duke ? 2600 : 9000) * look.rain), I = new T.InstancedMesh(new T.CylinderGeometry(0.01, 0.01, 1, 3), new T.MeshBasicMaterial({ color: lsTone("#b4d6ff"), transparent: true, opacity: duke ? 0.45 : 0.6 }), many), lean = Math.min(0.75, look.gust * 2.237 / 74), q2 = new T.Quaternion().setFromUnitVectors(V(0, -1, 0), V(-0.12, -1, -lean).normalize()); let c = 0;
    for (let i = 0; i < many; i++) { const y = rnd() * (top2 + 0.2), l = 0.42 * (0.5 + rnd()), x = (rnd() - 0.5) * 9.6, z = (rnd() - 0.5) * 9.6; if (y - l / 2 < Y(Math.round((x + 5) / 10 * (n - 1)), Math.round((z + 5) / 10 * (n - 1)))) continue; I.setMatrixAt(c++, M.compose(V(x, y, z), q2, V(1, l, 1))); }
    I.count = c; S.add(I);
  } else if (look.flakes > 0.1) {
    const many = Math.round(1400 * look.flakes), I = new T.InstancedMesh(new T.IcosahedronGeometry(0.032, 1), new T.MeshBasicMaterial({ color: 0xffffff }), many);
    for (let i = 0; i < many; i++) { const s = 0.6 + rnd(); I.setMatrixAt(i, M.compose(V((rnd() - 0.5) * 9.6, 0.4 + rnd() * (top2 - 0.3), (rnd() - 0.5) * 9.6), Q, V(s, s, s))); } S.add(I);
  }
  if (look.tents && !duke) for (let i = 0; i < 26; i++) { const x = 0.75 + (rnd() - 0.5) * 1.5, z = 0.75 + (rnd() - 0.5) * 1.3, tent = new T.Mesh(new T.ConeGeometry(0.13, 0.2, 4), new T.MeshStandardMaterial({ color: lsTone(i % 3 ? "#2f63d6" : "#f2f5fb"), roughness: 0.7 })); tent.position.set(x, Y(Math.round((x + 5) / 10 * (n - 1)), Math.round((z + 5) / 10 * (n - 1))) + 0.1, z); tent.rotation.y = rnd() * 1.6; tent.castShadow = true; S.add(tent); }
  lsPin(S, spot[0], Math.max(0, near(...spot)), spot[1], duke && w > 400 ? 0.13 : 0.2);
  return lsShoot(S, cam, w, hh);
}
