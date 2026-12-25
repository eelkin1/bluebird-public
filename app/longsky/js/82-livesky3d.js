/* ------------------------------------------------------------------ the live sky, drawn (window.BBSky)
 * One small world for two views: from the ground looking up, and from outside looking at a block of sky 150 km wide.
 * What is measured comes in a `look` (bb/minute/skydoc.py): where the cloud is, its top, its underside, how thick it is to
 * light, rain, snow, strikes. By day the satellite's 0.5 km picture sharpens it. What is drawn on top is texture only: the
 * wisps and lumps smaller than the satellite can see. The brightness of a cloud follows from its measured thickness, so an
 * overcast that hides the sun is grey here too. Units are km; x east, y up, z south. Nothing here makes a number. */
window.BBSky = (() => {
  "use strict";
  const EYE = 2.3, clamp = (v, a, b) => Math.max(a, Math.min(b, v)), RAD = Math.PI / 180;
  const VERT = "out vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }";

  /** The grids of a pack, unzipped: {name: {n, d}}. */
  async function grids(p) {
    if (!p || !p.gz) return null;
    const raw = Uint8Array.from(atob(p.gz), (c) => c.charCodeAt(0));
    const buf = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()), out = {};
    let at = 0;
    for (const [k, [r, c]] of Object.entries(p.n)) { out[k] = { n: c, d: buf.subarray(at, at + r * c) }; at += r * c; }
    return out;
  }
  const blur = (a, n, r) => {
    for (let pass = 0; pass < 2; pass++) for (const step of [1, n]) {
      const b = new Float32Array(a.length), other = step === 1 ? n : 1;
      for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) { let s = 0, w = 0; for (let k = -r; k <= r; k++) { const q = j + k; if (q < 0 || q >= n) continue; s += a[i * other + q * step]; w++; } b[i * other + j * step] = s / w; }
      a = b;
    }
    return a;
  };
  /** One layer of cloud on a square, ready for smooth reading: top, underside, thickness, cover. High and low cloud are kept
   * apart (`pick` says which cells are this layer's), so a veil at 30,000 ft beside low cloud never turns into a curtain between
   * them. By day the picture's own detail sharpens the thickness. */
  function deck(T, g, pick, photo, wide) {
    const n = g.top.n, m = photo && photo.red.n === 2 * n - 1 ? photo.red.n : n, up = (m - 1) / (n - 1), mine = Uint8Array.from(g.top.d, (v) => (v && pick(v) ? 1 : 0));
    let have = mine, top = Float32Array.from(g.top.d), base = Float32Array.from(g.base.d), tk = Float32Array.from(g.thick.d, (v, i) => (mine[i] ? v : 0));
    const cover = blur(Float32Array.from(mine), n, wide ? 4 : 1);      // `wide`: from the model's 3 km cells, so its edges are no sharper than that
    for (let s = 0; s < (wide ? 10 : 6); s++) {                       // a cloud's edge keeps its height and thickness: the cells beside it borrow them, and cover alone fades it out
      const t2 = top.slice(), b2 = base.slice(), k2 = tk.slice(), h2 = have.slice();
      for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) { const a = j * n + i; if (have[a]) continue; let c = 0, t = 0, b = 0, k = 0; for (const [dj, di] of [[0, 1], [0, -1], [1, 0], [-1, 0]]) { const y = j + dj, x = i + di, q = y * n + x; if (x < 0 || y < 0 || x >= n || y >= n || !have[q]) continue; c++; t += top[q]; b += base[q]; k += tk[q]; } if (c) { t2[a] = t / c; b2[a] = b / c; k2[a] = k / c; h2[a] = 1; } }
      top = t2; base = b2; tk = k2; have = h2;
    }
    let mean = 0, nn = 0, mb = 0; for (let i = 0; i < n * n; i++) if (mine[i]) { mean += top[i]; mb += base[i]; nn++; }
    for (let i = 0; i < n * n; i++) if (!have[i]) { top[i] = nn ? mean / nn : 1; base[i] = nn ? mb / nn : 0; }
    const deep = Float32Array.from(top, (v, i) => v - base[i]); if (wide) for (let i = 0; i < n * n; i++) if (deep[i] < 6.4) { top[i] += 6.4 - deep[i]; deep[i] = 6.4; }      // drawn at least 450 m deep: thinner than that breaks into scraps
    top = blur(top, n, wide ? 5 : 3); const thin = blur(deep, n, wide ? 5 : 2); tk = blur(tk, n, 1);
    let detail = null;
    if (m === 2 * n - 1) { const lin = Float32Array.from(photo.red.d, (v) => (v / 255) ** 2 * 1.2), soft = blur(lin, m, 4); detail = lin.map((v, i) => clamp((v + 0.02) / (soft[i] + 0.02), 0.4, 2)); }
    const out = new Uint8Array(m * m * 4), read = (a, x, y) => { const i = Math.min(n - 2, x | 0), j = Math.min(n - 2, y | 0), u = x - i, v = y - j, o = j * n + i; return (a[o] * (1 - u) + a[o + 1] * u) * (1 - v) + (a[o + n] * (1 - u) + a[o + n + 1] * u) * v; };
    for (let j = 0; j < m; j++) for (let i = 0; i < m; i++) {
      const x = i / up, y = j / up, o = (j * m + i) * 4, t = read(top, x, y);
      out[o] = t; out[o + 1] = clamp((t - read(thin, x, y)), 0, 255);
      out[o + 2] = clamp(read(tk, x, y) + (detail ? 38 * Math.log2(detail[j * m + i]) * clamp(read(tk, x, y) / 90, 0.25, 1) : 0), 0, 255); out[o + 3] = 255 * read(cover, x, y);
    }
    const t = smooth(new T.DataTexture(out, m, m, T.RGBAFormat), T); t.any = nn > 0; return t;
  }
  /** The cloud below the high tops, in two sheets the size of the satellite's own: `mid` and `low`. Where the satellite's cloud is
   * itself low it is `mid`. `u` holds up to two estimated layers per cell (bb/minute/skyunder.py) on a coarser grid. */
  function sheets(g, u, cut) {
    const n = g.top.n, one = () => ({ top: { n, d: new Uint8Array(n * n) }, base: { n, d: new Uint8Array(n * n) }, thick: { n, d: new Uint8Array(n * n) } }), mid = one(), low = one(), m = u ? u.top.n : 0; let any = false;
    const put = (s, i, src, k, end) => { if (src === u && src["base" + end].d[k] >= g.top.d[i]) return; s.top.d[i] = Math.min(src["top" + end].d[k], g.top.d[i]); s.base.d[i] = src["base" + end].d[k]; s.thick.d[i] = src["thick" + end].d[k]; };
    for (let j = 0, i = 0; j < n; j++) for (let x = 0; x < n; x++, i++) {
      const own = g.top.d[i] && g.top.d[i] <= cut; if (own) put(mid, i, g, i, ""); if (!u || !g.top.d[i]) continue;
      const k = Math.round(j / (n - 1) * (m - 1)) * m + Math.round(x / (n - 1) * (m - 1)), a = u.top.d[k], b = u.top2.d[k]; if (!a) continue;
      if (own) { put(low, i, u, k, ""); any = true; } else if (b) { put(mid, i, u, k, ""); put(low, i, u, k, "2"); any = true; } else if (u.base.d[k] < cut * 0.45) { put(low, i, u, k, ""); any = true; } else put(mid, i, u, k, "");
    }
    return { mid, low: any ? low : null };
  }
  const smooth = (t, T) => { t.minFilter = t.magFilter = T.LinearFilter; t.wrapS = t.wrapT = T.ClampToEdgeWrapping; t.generateMipmaps = false; t.needsUpdate = true; return t; };
  function rainTexture(T, g) {
    const n = g ? g.dbz.n : 2, out = new Uint8Array(n * n * 4);
    if (g) { const z = blur(Float32Array.from(g.dbz.d), n, 1); for (let i = 0; i < n * n; i++) { out[i * 4] = z[i]; out[i * 4 + 1] = g.snow.d[i] ? 255 : 0; out[i * 4 + 2] = g.top ? g.top.d[i] : 0; out[i * 4 + 3] = 255; } }
    return smooth(new T.DataTexture(out, n, n, T.RGBAFormat), T);
  }
  /** Tiling lumps (r) and finer lumps (g), 32 a side. */
  function noise3(T) {
    const N = 32, out = new Uint8Array(N ** 3 * 4), rnd = lsRandom(11);
    const cells = (c) => { const p = Array.from({ length: c ** 3 }, () => [rnd(), rnd(), rnd()]), w = (v) => (v + c) % c;
      return (x, y, z) => { const X = x * c, Y = y * c, Z = z * c, i = Math.floor(X), j = Math.floor(Y), k = Math.floor(Z); let d = 9; for (let a = -1; a < 2; a++) for (let b = -1; b < 2; b++) for (let e = -1; e < 2; e++) { const q = p[(w(i + a) * c + w(j + b)) * c + w(k + e)], u = i + a + q[0] - X, v = j + b + q[1] - Y, s = k + e + q[2] - Z; d = Math.min(d, u * u + v * v + s * s); } return 1 - Math.min(1, Math.sqrt(d)); }; };
    const a = cells(4), b = cells(8), c = cells(14);
    for (let z = 0, o = 0; z < N; z++) for (let y = 0; y < N; y++) for (let x = 0; x < N; x++, o += 4) { const u = x / N, v = y / N, s = z / N, p = b(u, v, s), q = c(u, v, s); out[o] = 255 * (0.6 * a(u, v, s) + 0.4 * p); out[o + 1] = 255 * (0.55 * p + 0.45 * q); }
    for (const ch of [0, 1]) { const v = []; for (let i = ch; i < out.length; i += 4) v.push(out[i]); v.sort((p, q) => p - q); const lut = new Uint8Array(256); for (let i = 0, j = 0; i < 256; i++) { while (j < v.length && v[j] <= i) j++; lut[i] = 255 * j / v.length; } for (let i = ch; i < out.length; i += 4) out[i] = lut[out[i]]; }      // to even shares
    const t = new T.DataTexture3D(out, N, N, N); t.format = T.RGBAFormat; t.type = T.UnsignedByteType; t.minFilter = t.magFilter = T.LinearFilter; t.wrapS = t.wrapT = t.wrapR = T.RepeatWrapping; t.unpackAlignment = 1; t.needsUpdate = true;
    return t;
  }

  const LAND_FRAG = `precision highp float; in vec3 vP; in vec3 vN; in vec4 vC; out vec4 o;
    uniform vec3 uSun, uSunC, uSky, uGround, uHaze, uEye; uniform float uFog, uNight, uEX; uniform sampler2D uCloud, uCloudB; uniform float uHalf, uShade;
    void main(){ vec3 n = normalize(vN); float d = max(0., dot(n, uSun)); vec2 at = (vP.xz + uSun.xz / max(.2, uSun.y) * 2.5) / (2. * uHalf) + .5; vec4 c = texture(uCloud, at), b = texture(uCloudB, at);
      float tau = (exp(c.b * log(161.)) - 1.) * c.a + (exp(b.b * log(161.)) - 1.) * b.a, sh = 1. - uShade * (1. - 1. / (1. + .25 * tau));
      vec3 col = vC.rgb * (uSky * (.55 + .45 * n.y) + uGround * .3 * (1. - n.y) + uSunC * d * sh); col += vC.a * vec3(1., .74, .38) * uNight;
      float f = 1. - exp(-length(vP - uEye) * uFog); o = vec4(mix(col, uHaze, f * f * .96), 1.); }`;
  function landMesh(T, docs, stretch, U) {
    const S = 260, radii = [0]; for (let r = 0.12; r < 106; r *= 1.075) radii.push(r); radii.push(107);
    const { near, wide, box, home } = docs, R = radii.length, pos = new Float32Array(R * S * 3), col = new Float32Array(R * S * 4), put = [];
    const read = (g, u, v) => { const x = u * (g.n - 1), y = v * (g.n - 1), i = Math.min(g.n - 2, x | 0), j = Math.min(g.n - 2, y | 0), a = x - i, b = y - j, o = j * g.n + i, m = g.m; return (m[o] * (1 - a) + m[o + 1] * a) * (1 - b) + (m[o + g.n] * (1 - a) + m[o + g.n + 1] * a) * b; };
    const cell = (g, u, v) => Math.round(v * (g.n - 1)) * g.n + Math.round(u * (g.n - 1));
    const f = (wide ? docs.face : 0) * RAD, ax = wide ? Math.sin(f) * docs.ahead : 0, az = wide ? -Math.cos(f) * docs.ahead : 0;
    const at = (x, z) => {
      const q = near && Math.max(Math.abs(x), Math.abs(z)) < near.km / 2 ? [near, x / near.km + 0.5, z / near.km + 0.5] : wide && Math.max(Math.abs(x - ax), Math.abs(z - az)) < wide.km / 2 ? [wide, (x - ax) / wide.km + 0.5, (z - az) / wide.km + 0.5] : box ? [box, clamp(x / box.km + 0.5, 0, 1), clamp(z / box.km + 0.5, 0, 1)] : null;
      if (!q) return { h: home, sea: false, lit: false };
      const k = cell(q[0], q[1], q[2]), w = wide && Math.max(Math.abs(x - ax), Math.abs(z - az)) < wide.km / 2 ? cell(wide, (x - ax) / wide.km + 0.5, (z - az) / wide.km + 0.5) : -1;
      return { h: read(q[0], q[1], q[2]), sea: !!q[0].sea[k], lit: w >= 0 && !!wide.lit(w) };
    };
    const lo = [0.52, 0.56, 0.36], hi = [0.7, 0.63, 0.47], wood = [0.31, 0.41, 0.26], sea = [0.22, 0.37, 0.5], white = [0.93, 0.95, 0.99], span = Math.max(120, docs.span || 300);
    const lump = lsRandom(3), P = Array.from({ length: 7 }, () => [lump() * 6.28, 0.05 + 0.5 * lump() ** 2, lump() * 6.28]);
    const paint = (x, z, pos, col, k) => {
      const g = at(x, z); pos.set([x, g.sea ? 0 : g.h / 1000, z], k * 3);
      const e = clamp((g.h - docs.lo) / span, 0, 1), t = clamp(0.5 + P.reduce((s, [a, f, o]) => s + Math.sin((x * Math.cos(a) + z * Math.sin(a)) * f + o + Math.sin(z * 0.11 + a) * 2), 0) * 0.13, 0, 1);
      let c = g.sea ? sea : lo.map((v, i) => (v + (hi[i] - v) * e) * (1 - 0.55 * t) + wood[i] * 0.55 * t); if (docs.snow && !g.sea) c = white.map((v, i) => v * (1 - 0.35 * t) + wood[i] * 0.35 * t);
      const j = g.sea ? 1 : 0.97 + 0.06 * (((k * 7919) % 101) / 101); col.set([c[0] * j, c[1] * j, c[2] * j, 0], k * 4); return g;
    };
    for (let r = 0, k = 0; r < R; r++) for (let q = 0; q < S; q++, k++) {
      const a = q / S * 2 * Math.PI, far = Math.min(radii[r], 75 / Math.max(Math.abs(Math.sin(a)), Math.abs(Math.cos(a)))), x = Math.sin(a) * far, z = -Math.cos(a) * far, g = paint(x, z, pos, col, k);
      if (g.lit && !g.sea && radii[r] > 0.5 && radii[r] < 60) put.push([x, pos[k * 3 + 1], z]);
    }
    const mk = (pos, col, ix) => { const geo = new T.BufferGeometry(); geo.setAttribute("position", new T.BufferAttribute(pos, 3)); geo.setAttribute("tone", new T.BufferAttribute(col, 4)); geo.setIndex(ix); geo.computeVertexNormals(); const m = new T.Mesh(geo, mat); m.frustumCulled = false; return m; };
    const ix = []; for (let r = 0; r < R - 1; r++) for (let s = 0; s < S; s++) { const a = r * S + s, b = r * S + (s + 1) % S, c = a + S, d = b + S; ix.push(a, b, c, b, d, c); }
    const mat = new T.ShaderMaterial({ glslVersion: T.GLSL3, uniforms: U, side: T.DoubleSide, vertexShader: `in vec4 tone; out vec3 vP; out vec3 vN; out vec4 vC; uniform float uEX, uLandY;
      void main(){ vec3 p = position; vN = normalize(vec3(normal.x * uEX, normal.y, normal.z * uEX)); p.y = p.y * uEX + uLandY; vP = p; vC = tone; gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.); }`, fragmentShader: LAND_FRAG });
    const mesh = mk(pos, col, ix), Q = 241, p2 = new Float32Array(Q * Q * 3), c2 = new Float32Array(Q * Q * 4), i2 = [];
    for (let j = 0, k = 0; j < Q; j++) for (let i = 0; i < Q; i++, k++) { const x = (i / (Q - 1) - 0.5) * 150, z = (j / (Q - 1) - 0.5) * 150; paint(x, z, p2, c2, k); if (i < Q - 1 && j < Q - 1) i2.push(k, k + Q, k + 1, k + 1, k + Q, k + Q + 1); }
    const block = mk(p2, c2, i2);
    return { mesh, block, at, lit: put, ax, az };
  }

  const SKY_HEAD = `precision highp float; precision highp sampler3D; in vec2 vUv; out vec4 o;
    uniform sampler2D uLand, uDepth, uNearA, uNearB, uFarA, uFarB, uNearC, uFarC, uRain; uniform sampler3D uNoise;
    uniform mat4 uInv; uniform vec3 uEye, uSun, uMoon, uZen, uHor, uSunC, uCloudN, uWarmC;
    uniform float uHalf, uFarHalf, uTopKm, uLogT, uStretch, uCloudY, uL, uWarm, uBox, uLow, uLowBase, uVis, uMoonLit, uShowCloud, uShowRain, uLoTop, uLoBase, uHasFar, uHasC, uTown, uTurn, uCoarse; uniform vec2 uWind;
    float h12(vec2 p){ vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
    float h13(vec3 q){ q = fract(q * .1031); q += dot(q, q.zyx + 31.32); return fract((q.x + q.y) * q.z); }
    void columns(vec2 p, out vec4 a, out vec4 b, out float e){ float m = max(abs(p.x), abs(p.y)); vec2 u = p / (2. * uHalf) + .5, v = p / (2. * uFarHalf) + .5; a = texture(uNearA, u); b = texture(uNearB, u); e = 1.;
      if (uHasFar > .5 && m > uHalf - 8.) { float q = smoothstep(uHalf - 8., uHalf, m); a = mix(a, texture(uFarA, v), q); b = mix(b, texture(uFarB, v), q); e = 1. - smoothstep(uFarHalf * .75, uFarHalf, m); }
      if (uBox > .5) e = 1. - smoothstep(uHalf - 1., uHalf - .2, m); }
    // the lowest cloud, under the other two
    vec4 lowest(vec2 p){ if (uHasC < .5) return vec4(0.); float m = max(abs(p.x), abs(p.y)); vec4 c = m < uHalf ? texture(uNearC, p / (2. * uHalf) + .5) : vec4(0.); if (uHasFar > .5 && m > uHalf - 8.) c = mix(c, texture(uFarC, p / (2. * uFarHalf) + .5), smoothstep(uHalf - 8., uHalf, m)); return c; }
    vec3 sky(vec3 d){ float up = clamp(d.y, 0., 1.); vec3 c = mix(uHor, uZen, 1. - pow(1. - up, 2.4)); float s = max(0., dot(d, uSun)), on = smoothstep(-.12, .05, uSun.y);
      c = mix(c, vec3(1., .985, .95), on * uL * (.16 * pow(s, 6.) + .3 * pow(s, 60.)));
      c = mix(c, uWarmC, uWarm * .8 * exp(-up * 6.) * pow(dot(normalize(vec3(d.x, 0., d.z) + 1e-5), normalize(vec3(uSun.x, 0., uSun.z) + 1e-5)) * .5 + .5, 2.)); return c; }
    vec3 lamps(vec3 d){ vec3 c = vec3(0.); float s = dot(d, uSun); if (uSun.y > -.02) c += mix(vec3(1., .72, .42), vec3(1., .97, .88), smoothstep(0., .3, uSun.y)) * (smoothstep(.99976, .99988, s) * 6. + pow(max(0., s), 700.) * .8 + pow(max(0., s), 90.) * .16);
      float n = smoothstep(.3, 1., 1. - uL);
      if (n > 0.) { vec3 g = d * 46., id = floor(g); float r = h13(id); if (r > .86) { vec3 q = fract(g) - .5 - .5 * (vec3(h13(id + 1.7), h13(id + 4.1), h13(id + 8.3)) - .5); float b = h13(id + 12.9), far = length(cross(q, d)); c += mix(vec3(.78, .86, 1.), vec3(1., .93, .82), h13(id + 5.)) * n * (.22 + 1.3 * b * b * b * b) * (1. - smoothstep(.0, .045 + .06 * b * b, far)); }
        float md = dot(d, uMoon); if (uMoon.y > -.02 && md > .8) { vec3 mu = normalize(cross(uMoon, vec3(0., 1., 0.))), mv = cross(mu, uMoon); vec2 m = vec2(dot(d, mu), dot(d, mv)) / .014; float rr = length(m); vec3 sn = vec3(m, sqrt(max(0., 1. - rr * rr))); float ph = acos(clamp(2. * uMoonLit - 1., -1., 1.)); vec2 sd = normalize(vec2(dot(uSun, mu), dot(uSun, mv)) + 1e-5); vec3 sl = vec3(sd * sin(ph), cos(ph));
          c += n * vec3(1., .97, .9) * ((1. - smoothstep(.95, 1.03, rr)) * (.04 + 1.1 * smoothstep(-.06, .25, dot(sn, sl)) * (.86 + .14 * texture(uNoise, vec3(m * .35, .2)).r)) + uMoonLit * (.2 * exp(-rr * .45) + .07 * exp(-rr * .09))); } }
      return c; }`;
  // The clouds alone: their light, and in alpha how much of what is behind them comes through.
  const FRAG = SKY_HEAD + `
    // one layer at a point: how much it dims light per km, its color, and how far to the layer if the point is outside it
    float layer(vec4 k, float e, vec3 p, vec3 rd, float real, float wide, float g, float jit, float over, out vec3 col, out float gap, out float th, out float x){
      float top = k.r * uTopKm, base = min(k.g * uTopKm, top - .15); th = top - base; x = (p.y - base) / th; col = vec3(0.); float cov = k.a * e;
      if (cov < .02) { gap = 1e3; return 0.; } gap = p.y > top ? p.y - top : p.y < base ? base - p.y : 0.; if (gap > 0.) return 0.;
      float tau = exp(k.b * uLogT) - 1., high = smoothstep(4.5, 7., base), thick = smoothstep(4., 30., tau); vec2 w = uWind;
      // lumps no bigger than the satellite's own pixels, so on average the thickness stays the measured one
      vec2 pr = mat2(.82, .57, -.57, .82) * p.xz; vec3 q = mix(uBox > .5 ? vec3(p.x, p.y * 1.5, p.z) * .043 + .22 * texture(uNoise, vec3(p.xz * .0113, .4)).rgr : vec3(p.x, p.y * 1.5, p.z) * .14, uBox > .5 ? vec3(dot(p.xz, w) * .013, p.y * .08, dot(p.xz, vec2(-w.y, w.x)) * .037) + .3 * texture(uNoise, vec3(p.xz * .0091, .7)).rgr : vec3(dot(p.xz, w) * .034, p.y * .12, dot(p.xz, vec2(-w.y, w.x)) * .15), high); q += .16 * (texture(uNoise, q * .9 + .37).rgr - .5);
      vec2 a = texture(uNoise, q).rg, b = texture(uNoise, uBox > .5 ? mix(vec3(pr.x, p.y * 1.5, pr.y) * .117, vec3(dot(p.xz, w) * .031, p.y * .1, dot(p.xz, vec2(-w.y, w.x)) * .083) + .25 * texture(uNoise, vec3(pr * .017, .1)).grg, high) : q * 2.3 + .2).rg; float n = a.r * .42 + a.g * .26 + b.r * .2 + b.g * .12 - .5, fade = exp(-wide * .22);
      float edge = smoothstep(1. - cov, 1.35 - cov, .32 + .7 * (n + .5)), body = smoothstep(0., .2, x - .12 * a.g) * (1. - smoothstep(.75, 1., x + .25 * (a.r - .5)));
      float m = mix(1., clamp(1. + n * mix(3.2, 2.8, thick), .1, 3.), .35 + .65 * fade), sig = tau / th * edge * body * m * 1.3;
      float above = tau * (1. - x) * mix(m, 1., .4) + over, dif = 1. / (1. + .1 * above), dir = exp(-above / max(.2, uSun.y) * .5), day = smoothstep(-.1, .16, uSun.y);
      float bx = uBox > .5 ? .84 : 1.; float ph = .3 + .035 / pow(1.5 - 1.42 * g, 1.5); vec3 lit = uSunC * day * (min(1.3, ph) * dir * .6 + .66 * dif) + mix(uHor, vec3(.76, .84, .96), .6) * (.08 + .24 * dif); lit *= bx;
      lit = mix(lit, uWarmC * (.4 + .65 * dif), uWarm * .55); vec3 ng = uCloudN * (.45 + .4 * dif + 1.1 * uMoonLit * max(0., uMoon.y) * dif) + uTown * vec3(.2, .13, .07) * exp(-base * .7) * exp(-length(p.xz) * .03);
      col = mix(ng, lit, uL); return sig; }
    void main(){
      vec4 a = uInv * vec4(vUv * 2. - 1., 1., 1.); vec3 far = a.xyz / a.w, d = normalize(far - uEye); float z = texture(uDepth, vUv).r, tEnd = 1e5;
      if (uBox > .5 && z < 1.) { vec4 b = uInv * vec4(vUv * 2. - 1., z * 2. - 1., 1.); tEnd = length(b.xyz / b.w - uEye); }
      // into the clouds' own space, where a km up is a km
      vec3 ro = vec3(uEye.x, (uEye.y - uCloudY) / uStretch, uEye.z), rd = vec3(d.x, d.y / uStretch, d.z); float real = length(rd), t0 = 0., t1 = tEnd;
      float hiY = uLoTop + .1, loY = uShowRain > .5 ? -.2 : uLoBase - .1; if (uLow > .0) loY = min(loY, uLowBase - .1);
      if (abs(rd.y) > 1e-5) { float p = (hiY - ro.y) / rd.y, q = (loY - ro.y) / rd.y; t0 = max(t0, min(p, q)); t1 = min(t1, max(p, q)); } else if (ro.y > hiY || ro.y < loY) t1 = -1.;
      float edge = uBox > .5 ? uHalf : uFarHalf; vec2 inv = 1. / (d.xz + 1e-7), e0 = (-edge - ro.xz) * inv, e1 = (edge - ro.xz) * inv; t0 = max(t0, max(min(e0.x, e1.x), min(e0.y, e1.y))); t1 = min(t1, min(max(e0.x, e1.x), max(e0.y, e1.y)));
      float T = 1.; vec3 C = vec3(0.); float hd = length(rd.xz), vs = max(1e-4, abs(rd.y)), g = dot(d, uSun), t = t0 + .001, jit = fract(52.9829 * fract(dot(gl_FragCoord.xy, vec2(.06711056, .00583715))) + uTurn);
      if (t1 > t0) for (int i = 0; i < STEPS; i++) {
        if (t >= t1 || T < .012) break;
        vec3 p = ro + rd * t; vec4 ka, kb; float e, ga = 1e3, gb = 1e3, gc = 1e3, tha = 1., thb = 1., thc = 1., xa, xb, xc; columns(p.xz, ka, kb, e); e *= uShowCloud; float tb = (exp(kb.b * uLogT) - 1.) * kb.a, ta = (exp(ka.b * uLogT) - 1.) * ka.a, dim = uBox > .5 ? .08 : 1.;
        float wide = uBox > .5 ? 1. : hd * t * .02; vec3 ca, cb, cc = vec3(0.); float sa = layer(ka, e, p, rd, real, wide, g, jit, tb * dim, ca, ga, tha, xa), sb = layer(kb, e, p, rd, real, wide, g, jit, 0., cb, gb, thb, xb), sc = 0.; if (uHasC > .5) sc = layer(lowest(p.xz), e, p, rd, real, wide, g, jit, (ta + tb) * dim, cc, gc, thc, xc); float sig = sa + sb + sc; vec3 add = sig > 0. ? (ca * sa + cb * sb + cc * sc) / sig : vec3(0.);
        if (sig > 0. && uL > .1) { vec2 su = normalize(uSun.xz + 1e-5); float up = max(.12, uSun.y) / max(.2, length(uSun.xz)), sh = 0.; for (int j = 0; j < 2; j++) { float r = j == 0 ? 1.6 : 5.; vec4 na, nb; float ne; columns(p.xz + su * r, na, nb, ne); float hi = p.y + r * up; sh += .5 * max(na.a * smoothstep(0., .9, na.r * uTopKm - hi) * step(na.g * uTopKm, hi) * smoothstep(.1, .5, na.b), nb.a * smoothstep(0., 1.4, nb.r * uTopKm - hi) * step(nb.g * uTopKm, hi) * smoothstep(.2, .6, nb.b)); } add *= 1. - (uBox > .5 ? .42 : .25) * sh; }
        float s = (1.2 + wide) / max(.05, hd); if (ga <= 0.) s = min(s, min(tha / 8. / vs, (.3 + wide * .5) / max(.05, hd))); else s = min(s, max(ga, .05) / vs + .01); if (gb <= 0.) s = min(s, min(thb / 8. / vs, (.4 + wide * .5) / max(.05, hd))); else s = min(s, max(gb, .05) / vs + .01); if (uHasC > .5) { if (gc <= 0.) s = min(s, min(thc / 8. / vs, (.3 + wide * .5) / max(.05, hd))); else s = min(s, max(gc, .05) / vs + .01); }
        if (uLow > 0.) { float x = (p.y - uLowBase) / .4; if (x > 0. && x < 1. && max(abs(p.x), abs(p.z)) < 26.) { s = min(s, min(.07 / vs, .5 / max(.05, hd))); float n = texture(uNoise, vec3(p.x, p.y * 1.5, p.z) * .06 + .11).r * .62 + texture(uNoise, p * .23).g * .38, on = smoothstep(0., .14, n - (1.02 - .8 * uLow)) * smoothstep(0., .2, x) * (1. - smoothstep(.4, 1., x)); if (on > 0.) { float q = 12. * on; add = mix(add, mix(uCloudN * .7, mix(uSunC, vec3(.8, .85, .95), .5) * (.62 + .36 * x), uL), q / (q + sig)); sig += q; } } else { float gl = x < 0. ? -x * .4 : (x - 1.) * .4; s = min(s, max(gl, .05) / vs + .01); } }
        if (uShowRain > .5 && max(abs(p.x), abs(p.z)) < uHalf - .5) { vec4 r = texture(uRain, p.xz / (2. * uHalf) + .5); float z2 = r.r * 85., rt = r.b > .01 ? r.b * uTopKm : 3.; if (z2 > 5. && p.y < rt) { float st = texture(uNoise, vec3(p.x * .4, p.y * .04, p.z * .4)).g, q = pow(z2 / 45., 1.7) * (uBox > .5 ? .3 : .13) * (.5 + st) * (1. - smoothstep(rt - .8, rt, p.y)); s = min(s, .8 / max(.05, real)); vec3 rc = uBox > .5 ? mix(mix(vec3(.45, .7, .98), vec3(.14, .3, .85), smoothstep(18., 42., z2)), vec3(.97, .98, 1.), r.g) * (.4 + .6 * uL) : mix(uCloudN * .8, mix(uHor, vec3(.6, .66, .74), .5) * .7, uL); if (uBox > .5 && r.g < .5) rc = mix(rc, vec3(.95, .36, .3), smoothstep(45., 55., z2)); add = mix(add, rc, q / (q + sig + 1e-4)); sig += q; } }
        s = max(s, .015) * uCoarse * (i == 0 ? jit : .55 + .9 * fract(jit + float(i) * .61803)); s = min(s, t1 - t + .001);
        if (sig > 0.) { float a2 = 1. - exp(-sig * s * real), hz = uBox > .5 ? 0. : 1. - exp(-t * hd / uVis); add = mix(add, sky(d), hz * .9); C += T * a2 * add; T *= 1. - a2; }
        t += s;
      }
      o = vec4(C, T); }`;
  // The last pass, at every pixel: the land or the sky behind, the clouds over it, the sun, moon and stars.
  const LAST = SKY_HEAD + `
    uniform sampler2D uClouds; uniform float uKeep;
    void main(){
      vec4 a = uInv * vec4(vUv * 2. - 1., 1., 1.); vec3 d = normalize(a.xyz / a.w - uEye); float z = texture(uDepth, vUv).r; vec4 k = texture(uClouds, vUv); if (uBox < .5 && z < 1.) k = vec4(0., 0., 0., 1.);
      vec3 back = z < 1. ? texture(uLand, vUv).rgb : sky(uBox > .5 ? normalize(vec3(d.x, .25 + .5 * vUv.y, d.z)) : d);
      vec3 c = k.rgb + k.a * back; if (uBox < .5 && z >= 1.) c += pow(k.a, 1.3) * lamps(d); c = mix(c, 1. - exp(-(c - .8) * 5.) * .2, step(.8, c)); c = min(c, 1.);
      if (uBox < .5 && z >= 1.) c = mix(c, uHor, .55 * exp(-max(0., d.y) * 24.));
      c += (h12(gl_FragCoord.xy) - .5) / 170.; o = vec4(c, 1.); }`;
  // While the view moves: each frame's clouds are few and grainy, so they are laid over the frames before, moved to where the
  // same piece of cloud stands now. What no longer fits its surroundings is pulled back to them, so nothing drags a ghost.
  const CARRY = SKY_HEAD + `
    uniform sampler2D uClouds, uBefore; uniform mat4 uPrev; uniform vec2 uPx; uniform float uKeep;
    void main(){
      vec4 a = uInv * vec4(vUv * 2. - 1., 1., 1.); vec3 d = normalize(a.xyz / a.w - uEye); float t = 100.;
      if (uBox > .5) { vec2 inv = 1. / (d.xz + 1e-7), e0 = (-uHalf - uEye.xz) * inv, e1 = (uHalf - uEye.xz) * inv; float y = 1. / min(-1e-4, d.y), t0 = max(max(min(e0.x, e1.x), min(e0.y, e1.y)), (uLoTop * uStretch - uEye.y) * y), t1 = min(min(max(e0.x, e1.x), max(e0.y, e1.y)), -uEye.y * y); t = max(t1, 1.);
        if (t1 > t0) for (int i = 0; i < 20; i++) { float q = mix(t0, t1, (float(i) + .5) / 20.); vec3 p = uEye + d * q; vec4 ka, kb; float e; columns(p.xz, ka, kb, e); float h = p.y / uStretch; if ((ka.a > .3 && h < ka.r * uTopKm && h > ka.g * uTopKm) || (kb.a > .3 && h < kb.r * uTopKm && h > kb.g * uTopKm)) { t = q; break; } } }
      vec4 now = vec4(0.), m = vec4(0.), m2 = vec4(0.); float w = 0.;
      for (int j = -1; j <= 1; j++) for (int i = -1; i <= 1; i++) { vec4 c = texture(uClouds, vUv + vec2(i, j) * uPx); float g = exp(-.9 * float(i * i + j * j)); now += c * g; w += g; m += c; m2 += c * c; }
      now /= w; m /= 9.; vec4 sd = sqrt(max(vec4(0.), m2 / 9. - m * m)) * 1.25 + .01;
      vec4 b = uPrev * vec4(uEye + d * t, 1.); vec2 u = b.xy / b.w * .5 + .5; float keep = b.w > 0. && all(greaterThan(u, vec2(0.))) && all(lessThan(u, vec2(1.))) ? uKeep : 0.;
      o = mix(now, clamp(texture(uBefore, u), m - sd, m + sd), keep); }`;

  /** A look the server sent without its depth takes the undersides of a stored look of the same sky, where both see thick cloud. */
  function lend(g, s) {
    if (!g || !s) return; const n = g.top.n, m = s.top.n, thick = 80;            // the byte of the optical depth the satellite sees through
    for (let j = 0, i = 0; j < n; j++) for (let x = 0; x < n; x++, i++) { const k = Math.round(j / (n - 1) * (m - 1)) * m + Math.round(x / (n - 1) * (m - 1)); if (g.top.d[i] && s.top.d[k] && g.thick.d[i] >= thick && s.thick.d[k] >= thick) g.base.d[i] = Math.min(g.base.d[i], s.base.d[k]); }
  }
  function prepare(look, land, box, snow) {
    const lent = look.lent || {};
    return Promise.all([grids(look.near), grids(look.far), grids(look.photo), look.rain && look.rain.gz ? grids(look.rain) : null, grids(look.under), grids(look.far_under), grids(lent.near), grids(lent.far)]).then(([near, far, photo, rain, under, farUnder, a, b]) => (lend(near, a), lend(far, b), { look, near, far, photo, rain, under, farUnder, land, box, snow }));
  }

  /** Build the world in `cv`. env(): {sun: [azimuth, height], moon: {az, el, lit}, zen, hor, L, warm} for the look's moment. */
  function world(cv, data, env, o) {
    const T = window.THREE, gl = new T.WebGLRenderer({ canvas: cv, alpha: false, antialias: false, preserveDrawingBuffer: true, powerPreference: "high-performance" });
    if (!gl.capabilities.isWebGL2) { gl.dispose(); throw new Error("no WebGL2"); }
    gl.setPixelRatio(1); gl.autoClear = false;
    const { land, box } = data, dir = (az, el) => new T.Vector3(Math.sin(az * RAD) * Math.cos(el * RAD), Math.sin(el * RAD), -Math.cos(az * RAD) * Math.cos(el * RAD)), V = (a) => new T.Vector3(a[0] / 255, a[1] / 255, a[2] / 255);
    const look = data.look, topKm = look.top_max_m / 1000, V3 = () => ({ value: new T.Vector3() }), N1 = (v) => ({ value: v || 0 });
    const docs = { near: land && land.near, wide: land && land.wide, box, face: land ? land.face : 0, ahead: land ? land.ahead_km : 0, home: 0, lo: 0, span: 300, snow: data.snow };
    if (docs.wide) { docs.lo = Math.max(0, docs.wide.lo); docs.span = docs.wide.span; } else if (box) { docs.lo = Math.max(0, box.lo); docs.span = box.span; }
    const U = { uSun: V3(), uSunC: V3(), uSky: V3(), uGround: V3(), uHaze: V3(), uEye: V3(), uFog: N1(0.03), uNight: N1(), uEX: N1(4), uLandY: N1(), uCloud: { value: null }, uCloudB: { value: null }, uHalf: N1(look.near.half_km), uShade: N1() };
    const G = landMesh(T, docs, 4, U), scene = new T.Scene(), homeM = G.at(0, 0).h, homeKm = homeM / 1000; scene.add(G.mesh); scene.add(G.block);
    // woods, buildings and lights: the towns, their towers and the tree line are real, each tree and lamp is a drawing
    const plain = `in vec4 tone; out vec3 vP; out vec3 vN; out vec4 vC; uniform float uEX, uLandY; void main(){ vec3 p = position; vec4 q = instanceMatrix * vec4(p, 1.); vec3 b = vec3(instanceMatrix[3]); q.y = b.y * uEX + uLandY + (q.y - b.y); vP = q.xyz; vN = normalize(normal); vC = vec4(instanceColor, 0.); gl_Position = projectionMatrix * viewMatrix * vec4(q.xyz, 1.); }`;
    const near = new T.Group(); scene.add(near);
    const many = (geo, rows) => { const m = new T.InstancedMesh(geo, new T.ShaderMaterial({ glslVersion: T.GLSL3, uniforms: U, vertexShader: plain, fragmentShader: LAND_FRAG }), rows.length), M = new T.Matrix4(), q = new T.Quaternion(); geo.setAttribute("tone", new T.BufferAttribute(new Float32Array(geo.attributes.position.count * 4), 4)); rows.forEach(([x, y, z, sx, sy, c], i) => { m.setMatrixAt(i, M.compose(new T.Vector3(x, y, z), q, new T.Vector3(sx, sy, sx))); m.setColorAt(i, new T.Color(c[0], c[1], c[2])); }); m.frustumCulled = false; near.add(m); return m; };
    const rnd = lsRandom(5), trees = [], line = Math.max(150, 3900 - 52 * Math.abs(look.lat));
    for (let i = 0; i < 60000 && trees.length < 15000; i++) { const r = 1.2 + 24 * rnd() ** 1.5, a = rnd() * 2 * Math.PI, x = Math.sin(a) * r, z = Math.cos(a) * r, g = G.at(x, z); if (g.sea || g.h > line || Math.sin(x * 2.1 + Math.sin(z * 1.7) * 1.4) * Math.cos(z * 1.9 + Math.sin(x * 1.3)) < -0.15 + rnd() * 0.5) continue; const s = (0.055 + 0.05 * rnd()) * (0.8 + r / 22), c = data.snow ? [0.42, 0.5, 0.45] : rnd() < 0.55 ? [0.27, 0.38, 0.23] : [0.4, 0.42, 0.24]; trees.push([x, g.h / 1000, z, s, s * 1.15, c.map((v) => v * (0.85 + 0.3 * rnd()))]); }
    if (trees.length) many(new T.IcosahedronGeometry(1, 1), trees);
    const cLat = look.lat, towers = arr(land && land.towers).map(([la, lo, high]) => [(lo - look.lon) * 111.2 * Math.cos(cLat * RAD), -(la - cLat) * 111.2, high]).filter((q) => Math.hypot(q[0], q[1]) > 0.8);
    if (towers.length) many(new T.BoxGeometry(1, 1, 1), towers.map(([x, z, high]) => { const g = G.at(x, z), y = high * 0.0052; const c = 0.62 + 0.25 * rnd(); return [x, Math.max(0, g.h) / 1000, z, 0.09 + 0.05 * rnd(), y * 2, [c * 0.93, c * 0.97, c * 1.04]]; }));
    {
      const pos = [], tone = [], put = (x, y, z, s) => { const w = rnd() < 0.75, v = 0.35 + 0.65 * rnd(); pos.push(x, y, z); tone.push(v * s, v * s * (w ? 0.74 : 0.9), v * s * (w ? 0.4 : 0.86)); };
      for (let i = 0; i < G.lit.length * 3 && pos.length < 27000; i++) { const p = G.lit[(rnd() * G.lit.length) | 0], j = 0.03 * Math.hypot(p[0], p[2]) + 0.04; put(p[0] + (rnd() - 0.5) * j, p[1], p[2] + (rnd() - 0.5) * j, 1); }
      for (const [x, z, high] of towers) for (let i = 0; i < 9; i++) put(x + (rnd() - 0.5) * 0.18, Math.max(0, G.at(x, z).h) / 1000 + high * 0.0052 * rnd() / 4, z, 1.2);
      const b = new T.BufferGeometry(); b.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); b.setAttribute("tone", new T.Float32BufferAttribute(tone, 3));
      const pts = new T.Points(b, new T.ShaderMaterial({ glslVersion: T.GLSL3, transparent: true, depthWrite: false, blending: T.AdditiveBlending, uniforms: Object.assign({ uDot: { value: 2 } }, U), vertexShader: "in vec3 tone; out vec3 vT; uniform float uEX, uLandY, uDot, uFog, uNight; uniform vec3 uEye; void main(){ vec3 p = position; p.y = p.y * uEX + uLandY + .025; vT = tone * uNight * exp(-length(p - uEye) * uFog * .8); gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.); gl_PointSize = uDot; }", fragmentShader: "precision highp float; in vec3 vT; out vec4 o; void main(){ float d = length(gl_PointCoord - .5); o = vec4(vT * (1. - smoothstep(.1, .5, d)), 1.); }" }));
      pts.frustumCulled = false; scene.add(pts); G.pts = pts;
    }
    // the block's cut sides, so it stands in the sky like the plans' islands
    const rim = [], rt = [], ri = [], half = 75, N = 100; let q0 = 0;
    for (const [ux, uz, vx, vz] of [[-1, 1, 1, 0], [1, 1, 0, -1], [1, -1, -1, 0], [-1, -1, 0, 1]]) { for (let i = 0; i <= N; i++) { const x = ux * half + vx * i / N * 2 * half, z = uz * half + vz * i / N * 2 * half, g = G.at(x * 0.999, z * 0.999), y = g.sea ? 0 : Math.max(0, g.h) / 1000; for (const [yy, c] of [[y, [0.5, 0.4, 0.28]], [-0.35, [0.42, 0.33, 0.24]], [-1.5 - 0.25 * Math.sin(i * 0.9) * Math.sin(i * 0.37), [0.27, 0.22, 0.18]]]) { rim.push(x, yy, z); rt.push(...(g.sea && yy > -0.3 ? [0.18, 0.31, 0.43] : c), 0); } } for (let i = 0; i < N; i++) for (const k of [0, 1]) { const a = q0 + i * 3 + k; ri.push(a, a + 1, a + 3, a + 1, a + 4, a + 3); } q0 += (N + 1) * 3; }
    const rg = new T.BufferGeometry(); rg.setAttribute("position", new T.Float32BufferAttribute(rim, 3)); rg.setAttribute("tone", new T.Float32BufferAttribute(rt, 4)); rg.setIndex(ri); rg.computeVertexNormals(); const skirt = new T.Mesh(rg, G.mesh.material); skirt.frustumCulled = false; scene.add(skirt);
    const quad = new T.Mesh(new T.PlaneGeometry(2, 2), null), flat = new T.Scene(), ortho = new T.Camera(); quad.frustumCulled = false; flat.add(quad);
    const P = { uLand: { value: null }, uDepth: { value: null }, uNearA: { value: null }, uNearB: { value: null }, uFarA: { value: null }, uFarB: { value: null }, uNearC: { value: null }, uFarC: { value: null }, uHasC: N1(), uRain: { value: null }, uNoise: { value: noise3(T) }, uInv: { value: new T.Matrix4() }, uWind: { value: new T.Vector2() },
      uEye: V3(), uSun: V3(), uMoon: V3(), uZen: V3(), uHor: V3(), uSunC: V3(), uCloudN: { value: V([62, 80, 122]) }, uWarmC: { value: V([255, 176, 128]) }, uHalf: N1(1), uFarHalf: N1(1), uHasFar: N1(), uTopKm: N1(topKm), uLogT: N1(Math.log(1 + look.thick_max)), uStretch: N1(1), uCloudY: N1(), uL: N1(), uWarm: N1(), uBox: N1(), uLow: N1(), uLowBase: N1(), uVis: N1(), uMoonLit: N1(), uShowCloud: N1(1), uTurn: N1(), uCoarse: N1(1), uClouds: { value: null }, uBefore: { value: null }, uPrev: { value: new T.Matrix4() }, uPx: { value: new T.Vector2() }, uKeep: N1(), uShowRain: N1(), uLoTop: N1(), uLoBase: N1(), uTown: N1(G.lit.length ? 1 : 0) };
    const kept = new Map(), show1 = { cloud: true, rain: true }; const NONE = rainTexture(T, null); let now = null, carried = false, turns = 0, held = false;
    /** Put a moment's sky and light over the land: {look, near, far, photo, rain} and its env. A moment already opened costs nothing. */
    function use(d, e) {
      let k = kept.get(d);
      if (!k) {
        let hi = 0.5, lo = 18; for (const g of [d.near, d.far]) if (g) for (let i = 0; i < g.top.d.length; i++) if (g.top.d[i]) { hi = Math.max(hi, g.top.d[i] / 255 * topKm); lo = Math.min(lo, g.base.d[i] / 255 * topKm); }
        if (d.rain && d.rain.top) for (const v of d.rain.top.d) hi = Math.max(hi, v / 255 * topKm); if (d.rain) hi = Math.max(hi, 3);
        const cut = 5.5 / topKm * 255, all = () => true, highish = (v) => v > cut, near2 = sheets(d.near, d.under, cut), far2 = d.far ? sheets(d.far, d.farUnder, cut) : near2, a = deck(T, near2.mid, all, d.under ? null : d.photo, !!d.under), b = deck(T, d.near, highish, d.photo), c = near2.low && deck(T, near2.low, all, null, true);
        for (const g of [near2.mid, near2.low, far2.mid, far2.low]) if (g) for (let i = 0; i < g.top.d.length; i++) if (g.top.d[i]) lo = Math.min(lo, g.base.d[i] / 255 * topKm);
        k = { a, b, c, fa: d.far ? deck(T, far2.mid, all) : a, fb: d.far ? deck(T, d.far, highish) : b, fc: d.far ? far2.low && deck(T, far2.low, all) : c, rain: rainTexture(T, d.rain), hi, lo }; kept.set(d, k);
        if (kept.size > 40) { const [o, q] = kept.entries().next().value; kept.delete(o); for (const t of new Set([q.a, q.b, q.c, q.fa, q.fb, q.fc, q.rain])) if (t) t.dispose(); }
      }
      now = d; const L = d.look, sun = dir(e.sun[0], e.sun[1]), sunC = V(lsMix([255, 190, 140], [255, 250, 240], clamp((e.sun[1] - 1) / 14, 0, 1))), wind = L.wind || [0.94, -0.34], set = (o, v) => { for (const q in v) o[q].value = v[q]; };
      set(U, { uSun: sun.y > 0.05 ? sun : (e.moon.el > 5 ? dir(e.moon.az, e.moon.el) : dir(200, 45)), uSunC: sunC.clone().multiplyScalar(0.85 * clamp(e.L * 1.2 - 0.1, 0.05, 1)), uSky: V(lsMix(e.zen, [225, 235, 255], 0.45)).multiplyScalar(0.3 + 0.45 * e.L), uGround: V([120, 104, 80]).multiplyScalar(e.L), uHaze: V(e.hor), uNight: clamp((1 - e.L - 0.3) / 0.5, 0, 1), uCloud: k.a, uCloudB: k.b, uShade: clamp(e.L * 1.3 - 0.2, 0, 0.8) });
      set(P, { uNearA: k.a, uNearB: k.b, uFarA: k.fa, uFarB: k.fb, uNearC: k.c || NONE, uFarC: k.fc || NONE, uHasC: k.c || k.fc ? 1 : 0, uRain: k.rain, uSun: sun, uMoon: dir(e.moon.az, e.moon.el), uZen: V(e.zen), uHor: V(e.hor), uSunC: sunC, uHalf: L.near.half_km, uFarHalf: d.far ? L.far.half_km : L.near.half_km, uHasFar: d.far ? 1 : 0, uL: e.L, uWarm: e.warm, uVis: clamp((L.vis_m || 30000) / 1000 * 3.2, 6, 110), uMoonLit: e.moon.lit * (e.moon.el > 0 ? 1 : 0), uLoTop: Math.max(k.hi, L.low ? L.low.base_m / 1000 + 0.5 : 0), uLoBase: k.lo });
      P.uWind.value.set(wind[0], wind[1]); layers();
    }
    /** What to draw: {cloud, rain}. */
    function layers(o) { Object.assign(show1, o || {}); P.uShowCloud.value = show1.cloud ? 1 : 0; P.uShowRain.value = show1.rain && now && now.rain ? 1 : 0; P.uLow.value = show1.cloud && now && now.look.low ? now.look.low.share : 0; P.uLowBase.value = now && now.look.low ? now.look.low.base_m / 1000 : 0; U.uShade.value = show1.cloud ? Math.max(0.001, U.uShade.value) : 0; }
    use(data, env);
    const pass2d = (frag, more) => new T.ShaderMaterial(Object.assign({ glslVersion: T.GLSL3, uniforms: P, vertexShader: VERT, fragmentShader: frag, depthTest: false, depthWrite: false }, more));
    const mat = pass2d(FRAG.replace("STEPS", String(o.steps || 90))), last = pass2d(LAST), carry = pass2d(CARRY);
    const show = { value: null }, copy = pass2d("precision highp float; in vec2 vUv; out vec4 o; uniform sampler2D t; void main(){ o = texture(t, vUv); }", { uniforms: { t: show } });
    const mixIn = pass2d(LAST.replace("o = vec4(c, 1.); }", "o = vec4(c, uKeep); }"), { transparent: true, blending: T.CustomBlending, blendSrc: T.SrcAlphaFactor, blendDst: T.OneMinusSrcAlphaFactor });
    const cam = new T.PerspectiveCamera(60, 1, 0.05, 900), fine = !!(gl.getContext().getExtension("EXT_color_buffer_float") || gl.getContext().getExtension("EXT_color_buffer_half_float"));
    const RT = {}, soft = { minFilter: T.LinearFilter, magFilter: T.LinearFilter, depthBuffer: false, type: fine ? T.HalfFloatType : T.UnsignedByteType };
    /** The picture kept under `name`, at this size; made anew only when the size changes. */
    const sheet = (name, w, hh, opt) => { const r = RT[name]; if (r && r.width === w && r.height === hh) return r; if (r) { if (r.depthTexture) r.depthTexture.dispose(); r.dispose(); } return (RT[name] = new T.WebGLRenderTarget(w, hh, opt ? opt() : soft)); };
    const paint = (material, to) => { quad.material = material; gl.setRenderTarget(to); gl.render(flat, ortho); }, halton = (b, n) => { let f = 1, r = 0; for (let i = n; i; i = Math.floor(i / b)) { f /= b; r += f * (i % b); } return r; };
    /** view: {box, yaw, pitch, fov, dist, stretch}; w, hh in real pixels; q: how finely the clouds are drawn (1 is every pixel;
     * the land, its edges, the sun and the stars always are).
     * pass: below 0 while the view moves. While it rests, passes 0, 1, 2 ... each look through slightly different points, and the
     * picture is their mean; after a movement the first few are kept back, so the picture never turns grainy as it stops. */
    function draw(view, w, hh, q, pass) {
      const moving = pass < 0; pass = moving ? 0 : pass || 0;
      if (cv.width !== w || cv.height !== hh) { gl.setSize(w, hh, false); held = false; }
      cam.aspect = w / hh; cam.fov = view.fov; const boxed = view.box;
      const ex = boxed ? view.stretch : 3.2, eyeY = homeKm * ex + EYE;
      if (boxed) { const c = Math.cos(view.pitch), s = view.dist; cam.position.set(Math.sin(view.yaw) * c * s, Math.sin(view.pitch) * s + view.lift, Math.cos(view.yaw) * c * s); cam.lookAt(0, view.lift, 0); cam.near = 2; }
      else { cam.position.set(0, eyeY, 0); const c = Math.cos(view.pitch); cam.lookAt(Math.sin(view.yaw) * c, eyeY + Math.sin(view.pitch), -Math.cos(view.yaw) * c); cam.near = 0.05; }
      const aim = (x, y) => { cam.setViewOffset(w, hh, x, (view.shift || 0) * hh + y, w, hh); cam.updateProjectionMatrix(); cam.updateMatrixWorld(); P.uInv.value.copy(cam.matrixWorld).multiply(cam.projectionMatrixInverse); };
      aim(pass ? halton(2, pass) - 0.5 : 0, pass ? halton(3, pass) - 0.5 : 0);
      U.uEX.value = ex; U.uEye.value.copy(cam.position); U.uFog.value = boxed ? 0 : 0.034; near.visible = G.mesh.visible = !boxed; G.block.visible = !!boxed; skirt.visible = !!boxed; if (G.pts) G.pts.material.uniforms.uDot.value = (boxed ? 1.1 : 2.1) * Math.max(1, w / (o.css || w));
      if ((P.uBox.value > 0.5) !== !!boxed) carried = false;
      P.uBox.value = boxed ? 1 : 0; P.uStretch.value = boxed ? view.stretch : 1; P.uCloudY.value = boxed ? 0 : eyeY - homeKm; P.uEye.value.copy(cam.position);
      const land1 = sheet("land", w, hh, () => ({ minFilter: T.LinearFilter, magFilter: T.LinearFilter, depthTexture: new T.DepthTexture(w, hh, T.UnsignedIntType) })), cw = Math.max(2, Math.round(w * (q || 1))), ch = Math.max(2, Math.round(hh * (q || 1)));
      P.uLand.value = land1.texture; P.uDepth.value = land1.depthTexture;
      gl.setRenderTarget(land1); const hz = P.uHor.value; gl.setClearColor(new T.Color(hz.x, hz.y, hz.z), 1); gl.clear(); gl.render(scene, cam);
      if (moving) {
        turns = turns % 16 + 1; const raw = sheet("rough", cw, ch), f = Math.min(1, 1200 / Math.max(w, hh)), a = turns % 2 ? "carryA" : "carryB", b = turns % 2 ? "carryB" : "carryA", hw = Math.round(w * f), hh2 = Math.round(hh * f), to = sheet(a, hw, hh2), from = carried === "rest" ? RT.clouds : sheet(b, hw, hh2);   // the first frame of a movement builds on the picture at rest
        aim((halton(2, turns) - 0.5) / q, (halton(3, turns) - 0.5) / q); P.uTurn.value = turns * 0.61803; P.uCoarse.value = 1.3; paint(mat, raw);
        aim(0, 0); P.uClouds.value = raw.texture; P.uBefore.value = from.texture; P.uPx.value.set(1 / cw, 1 / ch); P.uKeep.value = carried ? 0.86 : 0; paint(carry, to);
        P.uPrev.value.copy(cam.projectionMatrix).multiply(cam.matrixWorldInverse); P.uClouds.value = to.texture; paint(last, null); P.uClouds.value = P.uBefore.value = null; carried = "turn"; held = true; return;
      }
      const fineRT = sheet("clouds", cw, ch), sum = sheet("sum", w, hh); P.uTurn.value = pass * 0.61803; P.uCoarse.value = 1; paint(mat, fineRT);
      P.uClouds.value = fineRT.texture; P.uKeep.value = 1 / (pass + 1); paint(mixIn, sum); P.uClouds.value = null; P.uPrev.value.copy(cam.projectionMatrix).multiply(cam.matrixWorldInverse); carried = "rest";
      if (held && pass < 4) return;
      held = false; show.value = sum.texture; paint(copy, null);
    }
    const where = (x, y, z) => { const p = new T.Vector3(x, y, z).project(cam); return p.z > 1 || p.z < -1 ? null : [p.x / 2 + 0.5, 0.5 - p.y / 2]; };
    return { draw, use, layers, where, cam, land: G, homeKm, uniforms: P, get topKm() { return kept.get(now).hi; }, destroy() { gl.dispose(); gl.forceContextLoss && gl.forceContextLoss(); for (const r of Object.values(RT)) r.dispose(); } };
  }
  return { prepare, world, grids };
})();
