/* ------------------------------------------------------------------ K-ville's island and page: Duke's West Campus
 * LS_CAMPUS (app/longsky/campus/duke-west.json, baked by bake.py beside it) holds the real footprints, streets, paths, fields,
 * ground and tree cover. lsIsland stands it on the same floating block, in the same weather, as any other place. Where things are and how
 * tall the trees and the Chapel are is real; roofs, colors, tents and most building heights are drawing, stretched upward a little. */
const LS_STRETCH = 1.5;      // up against across
const LS_DUKE = { stone: "#a2937a", stone2: "#8f8371", slate: "#6b6a70", modern: "#a08a76", modern2: "#b3aca0", flat: "#a9a8a4", chapel: "#b7a88c", lead: "#6d7678", cameron: "#c2c5c6", seats: "#6f86b8",
  grass: "#7f8f55", woods: "#5f6444", quad: "#8fa05c", lawn: "#93ab5a", field: "#6f9a4c", turf: "#4f8a45", clay: "#b9845a", track: "#a65a44", court: "#4a7aa0", lot: "#808285", street: "#6c6e73", path: "#cdbf9f", water: "#4d7ea3" };
const LS_DUKE_SNOW = { slate: "#e6ecf4", flat: "#eef2f8", lead: "#e2e8f0", cameron: "#f2f5fa", seats: "#dfe6f1", grass: "#e6ecf5", woods: "#ccd6e2", quad: "#eff3f9", lawn: "#eef3f9", field: "#edf2f8", turf: "#e9eff6", clay: "#e4e4e6", track: "#dcdadd", court: "#dfe7f0", lot: "#c9ced6", street: "#a9afb9", path: "#cfd3d8", water: "#7fa3c6" };

/** The block's ground in the shape lsIsland reads, unpacked once. */
function lsCampusDoc() {
  if (LSG.campus !== undefined) return LSG.campus;
  try {
    const c = LS_CAMPUS, raw = atob(c.h), m = new Float32Array(raw.length); for (let i = 0; i < m.length; i++) m[i] = c.lo + c.span * raw.charCodeAt(i) / 255;
    const t = atob(c.trees), trees = []; for (let i = 0; i + 2 < t.length; i += 3) { const v = t.charCodeAt(i) << 16 | t.charCodeAt(i + 1) << 8 | t.charCodeAt(i + 2); trees.push([(v >> 14) / 1023 * 10 - 5, ((v >> 4) & 1023) / 1023 * 10 - 5, 4 + (v & 15) * 2]); }
    LSG.campus = { id: "campus", lat: 36, campus: { c, trees }, near: { n: c.n, km: c.m / 1000, lo: c.lo, span: c.span, m, sea: new Uint8Array(m.length) } };
  } catch (e) { LSG.campus = null; console.warn("no campus:", e.message); }
  return LSG.campus;
}
const lsCampusColors = (look) => Object.assign({}, LS_DUKE, look.snow ? LS_DUKE_SNOW : null);

/** Lawns, streets, paths and fields as one painted sheet for the ground. */
function lsCampusSheet(c, look, px) {
  const cv = document.createElement("canvas"), g = cv.getContext("2d"), k = px / (c.m * 2), D = lsCampusColors(look), rnd = lsRandom(21); cv.width = cv.height = px;
  const trace = (rs) => { g.beginPath(); for (const r of rs) { for (let i = 0; i < r.length; i += 2) g[i ? "lineTo" : "moveTo"](r[i] * k, r[i + 1] * k); g.closePath(); } }, box = (r) => { let best = 0, a = 0; for (let i = 0; i < r.length; i += 2) { const j = (i + 2) % r.length, x = r[j] - r[i], y = r[j + 1] - r[i + 1], l = Math.hypot(x, y); if (l > best) { best = l; a = Math.atan2(y, x); } }
    const co = Math.cos(a), si = Math.sin(a), u = [], v = []; for (let i = 0; i < r.length; i += 2) { u.push(r[i] * co + r[i + 1] * si); v.push(-r[i] * si + r[i + 1] * co); } const u0 = Math.min(...u), u1 = Math.max(...u), v0 = Math.min(...v), v1 = Math.max(...v); return { a, u0, v0, w: u1 - u0, h: v1 - v0 }; };
  g.fillStyle = D.grass; g.fillRect(0, 0, px, px);
  g.fillStyle = D.woods; g.globalAlpha = 0.35; for (const [x, z] of LSG.campus.campus.trees) { g.beginPath(); g.arc((x + 5) / 10 * px, (z + 5) / 10 * px, 6 * 2 * k, 0, 7); g.fill(); } g.globalAlpha = 1;
  for (const [kind, rs] of c.areas) {
    trace(rs); g.fillStyle = D[{ gridiron: "turf", diamond: "field" }[kind] || kind] || D.grass; g.fill("evenodd");
    if (kind === "gridiron" || kind === "field") { const b = box(rs[0]); g.save(); g.rotate(b.a); g.strokeStyle = "rgba(255,255,255,.75)"; g.lineWidth = 1.6 * k; g.strokeRect((b.u0 + 4) * k, (b.v0 + 4) * k, (b.w - 8) * k, (b.h - 8) * k);
      if (kind === "gridiron") { g.fillStyle = "#1f3f9a"; for (const u of [b.u0 + 4, b.u0 + b.w - 4 - b.w / 12]) g.fillRect(u * k, (b.v0 + 4) * k, b.w / 12 * k, (b.h - 8) * k); for (let i = 1; i < 12; i++) { const u = (b.u0 + 4 + (b.w - 8) * i / 12) * k; g.beginPath(); g.moveTo(u, (b.v0 + 4) * k); g.lineTo(u, (b.v0 + b.h - 4) * k); g.stroke(); } }
      else { g.beginPath(); g.moveTo((b.u0 + b.w / 2) * k, (b.v0 + 4) * k); g.lineTo((b.u0 + b.w / 2) * k, (b.v0 + b.h - 4) * k); g.stroke(); g.beginPath(); g.arc((b.u0 + b.w / 2) * k, (b.v0 + b.h / 2) * k, b.h * 0.13 * k, 0, 7); g.stroke(); } g.restore(); }
    if (kind === "track") { g.strokeStyle = "rgba(255,255,255,.4)"; g.lineWidth = k; g.stroke(); }
  }
  trace([c.lawn]); g.fillStyle = D.lawn; g.fill();
  g.lineCap = g.lineJoin = "round";
  for (const [w, p] of c.lines) { g.beginPath(); for (let i = 0; i < p.length; i += 2) g[i ? "lineTo" : "moveTo"](p[i] * k, p[i + 1] * k); g.lineWidth = Math.max(1, w * k); g.strokeStyle = w >= 9 ? D.street : D.path; g.stroke(); }
  g.globalAlpha = 0.05; for (let i = 0; i < 5000; i++) { g.fillStyle = rnd() < 0.5 ? "#000" : "#fff"; g.fillRect(rnd() * px, rnd() * px, 3 + rnd() * 9, 3 + rnd() * 9); } g.globalAlpha = 1;
  return cv;
}

/** The hour's light on campus colors: what it does to open ground anywhere else, against a clear day. */
function lsCampusLight(L) { const a = lsTone(L.lo), b = lsTone(L.hi), d = lsTone(LS_LIGHT.day.lo), e = lsTone(LS_LIGHT.day.hi), q = (k) => lsClamp((a[k] + b[k]) / (d[k] + e[k]), 0, 1.05); return new window.THREE.Color(q("r"), q("g"), q("b")).lerp(new window.THREE.Color(1, 1, 1), 0.35); }
function lsCampusGround(look, L) {
  const T = window.THREE, map = new T.CanvasTexture(lsCampusSheet(LSG.campus.campus.c, look, 2048)); map.encoding = T.sRGBEncoding; map.anisotropy = 8;
  const mat = new T.MeshStandardMaterial({ map, color: lsCampusLight(L), roughness: 0.94 }); mat.addEventListener("dispose", () => map.dispose()); return mat;
}

/** Buildings, the Chapel, the stadium, trees and tents. at(x, z): the ground's height there; up: one meter; W: the hour's light. */
function lsCampusStand(S, look, at, up, W) {
  const T = window.THREE, { c, trees } = LSG.campus.campus, D = lsCampusColors(look), rnd = lsRandom(5), night = /^night/.test(look.light), pos = [], col = [], f = 10 / (c.m * 2), X = (u) => u * f - 5, V = (x, y, z) => new T.Vector3(x, y, z);
  const tone = (hex, j) => { const q = lsTone(hex), k = 1 + (rnd() - 0.5) * (j || 0); if (look.still) { const m = (q.r + q.g + q.b) / 3 * 0.55 + 0.4; q.setRGB(m, m, m * 1.04); } return [q.r * k, q.g * k, q.b * k]; };
  const tri = (a, b, d, q) => { pos.push(...a, ...b, ...d); for (let i = 0; i < 3; i++) col.push(...q); }, quad = (a, b, d, e, q) => { tri(a, b, d, q); tri(a, d, e, q); };
  const wall = (r, lo, hi, q) => { const n = r.length / 2; for (let i = 0; i < n; i++) { const j = (i + 1) % n, a = [X(r[i * 2]), X(r[i * 2 + 1])], b = [X(r[j * 2]), X(r[j * 2 + 1])], y = typeof hi === "function" ? hi : () => hi; quad([a[0], lo, a[1]], [b[0], lo, b[1]], [b[0], y(j), b[1]], [a[0], y(i), a[1]], q); } };
  /** A flat or sloping cap over rings: ring 0 is the edge, the others are holes; high(ring, vertex) is the height. */
  const cap = (rs, high, q) => { const v2 = rs.map((r) => { const o = []; for (let i = 0; i < r.length; i += 2) o.push(new T.Vector2(X(r[i]), X(r[i + 1]))); return o; }), all = [].concat(...v2.map((r, k) => r.map((p, i) => [p.x, high(k, i), p.y]))); for (const [a, b, d] of T.ShapeUtils.triangulateShape(v2[0], v2.slice(1))) tri(all[a], all[b], all[d], q); };
  const foot = (r) => { let lo = 1e9, sum = 0; for (let i = 0; i < r.length; i += 2) { const y = at(X(r[i]), X(r[i + 1])); lo = Math.min(lo, y); sum += y; } return [lo - 0.02, sum / (r.length / 2)]; };
  const inside = (r, x, y) => { let w = false; for (let i = 0, j = r.length - 2; i < r.length; j = i, i += 2) if ((r[i + 1] > y) !== (r[j + 1] > y) && x < (r[j] - r[i]) * (y - r[i + 1]) / (r[j + 1] - r[i + 1]) + r[i]) w = !w; return w; };
  for (const b of c.blds) {
    const [lo, mid] = foot(b.r[0]), y = mid + b.h / 2 * up, stone = tone(b.k === "g" ? (rnd() < 0.5 ? D.stone : D.stone2) : b.k === "c" ? D.stone : rnd() < 0.5 ? D.modern : D.modern2, 0.1), roof = tone(b.k === "g" ? D.slate : b.k === "c" ? D.cameron : D.flat, 0.1);
    b.r.forEach((r) => wall(r, lo, y, stone));
    // a pitched roof climbs from ring to ring; what no higher ring covers is flat
    let level = [b.r], h0 = y;
    for (const [rise, ...parts] of b.t || []) { const h1 = y + rise / 2 * up, next = []; for (const rs of level) { const mine = parts.filter((p) => inside(rs[0], p[0][0], p[0][1])); cap([...rs, ...mine.map((p) => p[0])], (k) => (k < rs.length ? h0 : h1), roof); next.push(...mine); } level = next; h0 = h1; }
    for (const rs of level) cap(rs, () => h0, roof);
  }
  // Wallace Wade: seats climb away from the field
  { const r = c.bowl.r[0], far = [], [mx, my] = c.bowl.mid; for (let i = 0; i < r.length; i += 2) far.push(Math.hypot(r[i] - mx, r[i + 1] - my)); const lo = Math.min(...far), hi = Math.max(...far), [b0, b1] = foot(r), y = (i) => b1 + (2 + 15 * Math.min(1, (far[i] - lo) / (hi - lo) * 1.25)) * up; wall(r, b0, y, tone(D.modern2)); cap([r], (k, i) => y(i), tone(D.seats)); }
  // the Chapel: low aisles on its own outline, then nave, transepts and tower along its axis
  { const [fx, fy, bx, by] = c.chapel.axis, len = Math.hypot(bx - fx, by - fy), ux = (bx - fx) / len, uy = (by - fy) / len, [lo, g0] = foot(c.chapel.r[0]), lit = night ? [5.6, 4.1, 2.6] : [1, 1, 1], st = tone(D.chapel).map((v, i) => v * lit[i]), ro = tone(D.lead), dark = tone(night ? "#ffc873" : "#3d3a3c").map((v, i) => v * lit[i]), P = (a, s, h) => [X(fx + (ux * a - uy * s) * 2), g0 + h * up, X(fy + (uy * a + ux * s) * 2)];
    const block = (a0, a1, s0, s1, h0, h1, q) => { quad(P(a0, s0, h0), P(a0, s1, h0), P(a0, s1, h1), P(a0, s0, h1), q); quad(P(a1, s0, h0), P(a1, s1, h0), P(a1, s1, h1), P(a1, s0, h1), q); quad(P(a0, s0, h0), P(a1, s0, h0), P(a1, s0, h1), P(a0, s0, h1), q); quad(P(a0, s1, h0), P(a1, s1, h0), P(a1, s1, h1), P(a0, s1, h1), q); quad(P(a0, s0, h1), P(a1, s0, h1), P(a1, s1, h1), P(a0, s1, h1), q); };
    const gable = (a0, a1, s0, s1, h, r, across) => { const am = (a0 + a1) / 2, sm = (s0 + s1) / 2; if (across) { tri(P(a0, s0, h), P(a1, s0, h), P(am, s0, h + r), st); tri(P(a0, s1, h), P(a1, s1, h), P(am, s1, h + r), st); quad(P(a0, s0, h), P(a0, s1, h), P(am, s1, h + r), P(am, s0, h + r), ro); quad(P(a1, s0, h), P(a1, s1, h), P(am, s1, h + r), P(am, s0, h + r), ro); } else { tri(P(a0, s0, h), P(a0, s1, h), P(a0, sm, h + r), st); tri(P(a1, s0, h), P(a1, s1, h), P(a1, sm, h + r), st); quad(P(a0, s0, h), P(a1, s0, h), P(a1, sm, h + r), P(a0, sm, h + r), ro); quad(P(a0, s1, h), P(a1, s1, h), P(a1, sm, h + r), P(a0, sm, h + r), ro); } };
    const spike = (a, s, w, h0, h1, q) => { const t = P(a, s, h1), e = [[-w, -w], [w, -w], [w, w], [-w, w]].map(([i, j]) => P(a + i, s + j, h0)); e.forEach((p, i) => tri(p, e[(i + 1) % 4], t, q)); };
    c.chapel.r.forEach((r) => wall(r, lo, g0 + 9 * up, st)); cap(c.chapel.r, () => g0 + 9 * up, ro);
    block(12, 86, -6.2, 6.2, 8, 21, st); gable(12, 86, -6.2, 6.2, 21, 6); block(57, 69, -17, 17, 0, 20, st); gable(57, 69, -17, 17, 20, 6, true);
    for (let a = 19; a < 56; a += 6.2) for (const s of [-1, 1]) { block(a - 0.8, a + 0.8, s * 6 - 0.2, s * 9.6, 0, 15, st); spike(a, s * 9, 0.9, 15, 19, st); block(a + 2, a + 4.2, s * 6.25 - 0.05, s * 6.25 + 0.05, 11, 19, dark); }
    const w = 5.8, a0 = 2, am = a0 + w, H = c.chapel.h / 2; block(a0, a0 + 2 * w, -w, w, 0, H * 0.62, st); block(a0 + 0.5, a0 + 2 * w - 0.5, -w + 0.5, w - 0.5, H * 0.62, H * 0.86, st);
    for (const s of [-2.3, 2.3]) for (const [h0, h1] of [[0.3, 0.55], [0.65, 0.82]]) { for (const e of [a0 + (h0 > 0.6 ? 0.4 : -0.1), a0 + 2 * w - (h0 > 0.6 ? 0.4 : -0.1)]) block(e - 0.03, e + 0.03, s - 1, s + 1, H * h0, H * h1, dark); for (const e of [-1, 1]) { const y = e * (w - (h0 > 0.6 ? 0.4 : -0.1)); block(am + s - 1, am + s + 1, y - 0.03, y + 0.03, H * h0, H * h1, dark); } }
    for (const i of [-1, 1]) for (const j of [-1, 1]) { block(am + i * w - 1.2, am + i * w + 1.2, j * w - 1.2, j * w + 1.2, 0, H * 0.87, st); spike(am + i * w, j * w, 1.3, H * 0.87, H, st); } }
  const G = new T.BufferGeometry(); G.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); G.setAttribute("color", new T.Float32BufferAttribute(col, 3)); G.computeVertexNormals();
  const all = new T.Mesh(G, new T.MeshStandardMaterial({ vertexColors: true, color: W, roughness: 0.9, side: T.DoubleSide, shadowSide: T.DoubleSide })); all.castShadow = all.receiveShadow = true; S.add(all);
  // trees: mostly pines in the tall woods, mostly hardwoods (bare in winter) among the buildings
  const mon = new Date().getUTCMonth(), bare = mon < 3 || mon > 10, M = new T.Matrix4(), Q = new T.Quaternion(), pine = new T.ConeGeometry(0.42, 1, 6), leaf = new T.IcosahedronGeometry(0.5, 1); pine.translate(0, 0.5, 0); leaf.translate(0, 0.5, 0);
  const kinds = [[pine, look.snow ? "#46665a" : "#50663f"], [leaf, look.snow ? "#8f97a0" : bare ? "#7c7162" : "#6c8048"]].map(([g, hex]) => { const I = new T.InstancedMesh(g, new T.MeshStandardMaterial({ color: W, roughness: 1 }), trees.length); I.castShadow = I.receiveShadow = true; I.n = 0; I.hex = hex; S.add(I); return I; }), tint = new T.Color();
  for (const [x, z, h] of trees) { const I = kinds[rnd() < (h > 17 ? 0.78 : h > 11 ? 0.45 : 0.2) ? 0 : 1], w = (3.2 + h * 0.24) * 10 / c.m * (I === kinds[0] ? 1.15 : 1.5); I.setMatrixAt(I.n, M.compose(V(x, at(x, z) - 0.005, z), Q, V(w, h * up * (0.88 + 0.24 * rnd()) * (I === kinds[0] ? 1 : 0.78), w))); I.setColorAt(I.n++, tint.setRGB(...tone(I.hex, 0.35))); }
  for (const I of kinds) I.count = I.n;
  // K-ville: tents on the lawn in front of Card and Wilson gyms, drawn larger than life so they can be seen
  const r = c.lawn, tents = [], size = 0.075; let sx = 0, sz = 0;
  for (let t = 0; t < 3000 && tents.length < 46; t++) { const u = Math.min(...r.filter((_, i) => !(i % 2))) + rnd() * 300, v = Math.min(...r.filter((_, i) => i % 2)) + rnd() * 300, x = X(u), z = X(v); if (!inside(r, u, v) || tents.some((q) => Math.hypot(q[0] - x, q[1] - z) < size * 0.95)) continue; tents.push([x, z]); }
  tents.forEach(([x, z], i) => { const o = new T.Mesh(new T.ConeGeometry(size * 0.62, size * 0.85, 4), new T.MeshStandardMaterial({ color: lsTone(i % 3 ? "#2459e0" : "#f7f9ff"), roughness: 0.7, emissive: lsTone(i % 3 ? "#1a48c8" : "#c8d2e8"), emissiveIntensity: night ? 0.9 : 0.25, flatShading: true })); o.position.set(x, at(x, z) + size * 0.4, z); o.rotation.y = 0.5 + rnd() * 0.5; o.castShadow = true; S.add(o); sx += x / tents.length; sz += z / tents.length; });
  return [sx, sz];
}

/** A campus that fails to draw gives way to Durham's own hills. */
function lsCampusTry(draw) { try { return draw(); } catch (e) { console.warn("no campus:", e.message); LSG.campus = null; return document.createElement("canvas"); } }
/** The same campus from the air, for K-ville's own page: over the gyms to the tents, the quads and the Chapel. Past the block's edge
 * the woods are drawn on, into the haze. look: {light, snow, az, turn, back, rise, on}: the last four move the camera. */
function lsCampusView(doc, look, w, hh) {
  const T = window.THREE, { c } = doc.campus, { n, m, lo, km } = doc.near, L = Object.assign({}, LS_LIGHT[look.light], look.snow ? LS_SNOW : null), S = new T.Scene(), V = (x, y, z) => new T.Vector3(x, y, z), up = 10 / km / 1000 * LS_STRETCH, night = /^night/.test(look.light), rnd = lsRandom(9);
  const Y = (i, j) => (m[lsClamp(j, 0, n - 1) * n + lsClamp(i, 0, n - 1)] - lo) * up, at = (x, z) => { const u = lsClamp((x + 5) / 10, 0, 0.9999) * (n - 1), v = lsClamp((z + 5) / 10, 0, 0.9999) * (n - 1), i = u | 0, j = v | 0, a = u - i, b = v - j; return (Y(i, j) * (1 - a) + Y(i + 1, j) * a) * (1 - b) + (Y(i, j + 1) * (1 - a) + Y(i + 1, j + 1) * a) * b; };
  const W = lsCampusLight(L), geo = new T.PlaneGeometry(10, 10, n - 1, n - 1); geo.rotateX(-Math.PI / 2); for (let k = 0; k < n * n; k++) geo.attributes.position.setY(k, Y(k % n, (k / n) | 0)); geo.computeVertexNormals();
  const ground = new T.Mesh(geo, lsCampusGround(look, L)); ground.receiveShadow = true; S.add(ground);
  const spot = lsCampusStand(S, look, at, up, W), f = 10 / (c.m * 2), [ax, ay, bx, by] = c.chapel.axis, tx = (ax + bx) / 2 * f - 5, tz = (ay + by) / 2 * f - 5, far = Math.hypot(tx - spot[0], tz - spot[1]), dx = (tx - spot[0]) / far, dz = (tz - spot[1]) / far, y0 = at(...spot);
  const cam = new T.PerspectiveCamera(41, w / hh, 0.1, 80); { const turn = (look.turn == null ? -30 : look.turn) * Math.PI / 180, b = look.back || 2.15, ex = dx * Math.cos(turn) - dz * Math.sin(turn), ez = dx * Math.sin(turn) + dz * Math.cos(turn); cam.position.set(spot[0] - ex * b, y0 + (look.rise || 1.95), spot[1] - ez * b); cam.lookAt(spot[0] + dx * (look.on || 1.5), y0 + 0.3, spot[1] + dz * (look.on || 1.5)); }
  // the country round about, fading out before the sky
  const wide = new T.PlaneGeometry(60, 60, 120, 120), q = wide.attributes ? wide.rotateX(-Math.PI / 2).attributes.position : null, D = lsCampusColors(look), wood = lsTone(D.woods), col = new Float32Array(q.count * 4), fade = (d) => 1 - lsClamp((d - 9) / 9, 0, 1);
  for (let k = 0; k < q.count; k++) { const x = q.getX(k), z = q.getZ(k), out = Math.max(Math.abs(x), Math.abs(z)) - 5; q.setY(k, at(x, z) - (out < 0.4 ? 0.12 : 0.01)); col.set([wood.r, wood.g, wood.b, fade(Math.hypot(x - cam.position.x, z - cam.position.z))], k * 4); }
  wide.setAttribute("color", new T.BufferAttribute(col, 4)); wide.computeVertexNormals(); S.add(new T.Mesh(wide, new T.MeshStandardMaterial({ vertexColors: true, color: W, roughness: 1, transparent: true })));
  const M = new T.Matrix4(), Q = new T.Quaternion(), more = new T.InstancedMesh(new T.IcosahedronGeometry(0.1, 1), new T.MeshStandardMaterial({ roughness: 1 }), 7000); let k = 0;
  for (let t = 0; t < 40000 && k < 7000; t++) { const a = Math.atan2(dz, dx) + (rnd() - 0.5) * 1.5, r = 3 + rnd() * 13, x = cam.position.x + Math.cos(a) * r, z = cam.position.z + Math.sin(a) * r; if ((Math.abs(x) < 5.02 && Math.abs(z) < 5.02) || r > 11.5 + rnd() * 4) continue; const s = 0.8 + rnd() * 0.7; more.setColorAt(k, lsTone(look.snow ? (rnd() < 0.6 ? "#a9a8a6" : "#7d8f92") : rnd() < 0.62 ? "#8f7e68" : "#5c6f45").multiply(W)); more.setMatrixAt(k++, M.compose(V(x, at(x, z) + 0.07, z), Q, V(s, s * 1.2, s))); }
  more.count = k; S.add(more);
  S.fog = new T.Fog(lsTone(L.haze), 5.5, night ? 17 : 20); S.add(new T.HemisphereLight(lsTone(L.sky), lsTone(L.ground), L.hemi));
  const az = look.az * Math.PI / 180, el = Math.max(24, L.up) * Math.PI / 180, sun = new T.DirectionalLight(lsTone(L.sunc), Math.max(night ? 0.8 : 1, L.sun)); sun.position.set(Math.sin(az) * Math.cos(el) * 22, Math.sin(el) * 22, -Math.cos(az) * Math.cos(el) * 22); sun.castShadow = true;
  const fine = w > 1000 ? 4096 : 2048; sun.shadow.mapSize.set(fine, fine); Object.assign(sun.shadow.camera, { left: -7.5, right: 7.5, top: 7.5, bottom: -7.5, far: 60 }); sun.shadow.radius = 2; sun.shadow.bias = fine > 2048 ? -0.0022 : -0.0035; S.add(sun);
  if (night) lsCampusLamps(S, c, at, up, w, rnd);
  lsPin(S, spot[0], y0, spot[1], 0.07);
  return lsShoot(S, cam, w, hh);
}
/** Night: lamps along the paths and streets, lit windows on the walls. Where paths and buildings are is real; each light is drawn. */
function lsCampusLamps(S, c, at, up, w, rnd) {
  const T = window.THREE, dot = document.createElement("canvas"); dot.width = dot.height = 64; const dg = dot.getContext("2d"), rg = dg.createRadialGradient(32, 32, 0, 32, 32, 32); rg.addColorStop(0, "#fff"); rg.addColorStop(0.3, "rgba(255,255,255,.75)"); rg.addColorStop(1, "rgba(255,255,255,0)"); dg.fillStyle = rg; dg.fillRect(0, 0, 64, 64);
  const map = new T.CanvasTexture(dot), f = 10 / (c.m * 2), X = (u) => u * f - 5, put = (list, size, hex, o) => { const g = new T.BufferGeometry(); g.setAttribute("position", new T.Float32BufferAttribute(list, 3)); S.add(new T.Points(g, new T.PointsMaterial({ map, size, color: lsTone(hex), transparent: true, opacity: o, depthWrite: false, fog: false }))); };
  const lamps = [], win = [];
  for (const [, p] of c.lines) { let left = 20 + rnd() * 30; for (let i = 2; i < p.length; i += 2) { const ex = p[i] - p[i - 2], ey = p[i + 1] - p[i - 1], len = Math.hypot(ex, ey); for (; left < len; left += 64) { const x = X(p[i - 2] + ex * left / len), z = X(p[i - 1] + ey * left / len); lamps.push(x, at(x, z) + 4 * up, z); } left -= len; } }
  for (const b of c.blds) for (const r of b.r) for (let i = 0; i < r.length; i += 2) { const j = (i + 2) % r.length, ex = r[j] - r[i], ey = r[j + 1] - r[i + 1], len = Math.hypot(ex, ey), g = at(X(r[i]), X(r[i + 1])); for (let s = 5; s < len - 3; s += 7) for (let y = 2.5; y < b.h / 2 - 1.5; y += 3.6) { if (rnd() > (b.k === "g" ? 0.42 : 0.22)) continue; const side = 0.5; for (const e of [-side, side]) win.push(X(r[i] + ex * s / len - ey / len * e), g + y * up, X(r[i + 1] + ey * s / len + ex / len * e)); } }
  put(lamps, 0.075, "#ffe2a6", 1); put(lamps, 0.34, "#ffb65c", 0.3); put(win, 0.034, "#ffcf7d", 0.9);
}
