(function () {
"use strict";
const THREE_URL = "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js";
let threeP = null;
function loadThree() {
  if (window.THREE) return Promise.resolve();
  if (!threeP) threeP = new Promise((res, rej) => {
    const s = document.createElement("script");
    s.src = THREE_URL; s.async = true;
    s.onload = () => res(); s.onerror = () => { threeP = null; rej(new Error("The 3D library didn't load.")); };
    document.head.appendChild(s);
  });
  return threeP;
}
/** el("div.a.b", {attr}, ...children): children are nodes or text (never markup). */
function el(spec, ...kids) {
  const [tag, ...cls] = String(spec).split(".");
  const n = document.createElement(tag || "div");
  if (cls.length) n.className = cls.join(" ");
  if (kids.length && kids[0] && typeof kids[0] === "object" && !(kids[0] instanceof Node) && !Array.isArray(kids[0])) {
    const a = kids.shift();
    for (const k in a) { if (k === "text") n.textContent = a[k]; else if (a[k] != null) n.setAttribute(k, a[k]); }
  }
  for (const k of kids.flat()) if (k != null && k !== false) n.append(k instanceof Node ? k : String(k));
  return n;
}
function btn(label, attrs) { return el("button", Object.assign({ type: "button" }, attrs || {}), label); }

/** The view's frame: hour line, stage (canvas, hud, layer box, tags), controls, add-on switches, legend. */
function skeleton(root, title) {
  const tabs = el("div.tabs", { "data-id": "tabs", role: "group", "aria-label": "Views" },
    btn("Realistic", { "data-v": "real", "aria-pressed": "true" }), btn("Cloud layers", { "data-v": "layers", "aria-pressed": "false" }));
  const stage = el("div.stage", { "data-id": "stage" },
    el("canvas", { "data-id": "c", "aria-label": title }),
    el("div.hud", el("span", { "data-id": "hudL" }), el("span", { "data-id": "hudR" })),
    el("div.layers", { "data-id": "layers", role: "group", "aria-label": "Cloud layers" }),
    el("div.tags", { "data-id": "tags" }));
  const bar = el("div.bar",
    btn("‹", { "data-id": "prev", "aria-label": "Previous hour" }), btn("▶", { "data-id": "play", "aria-label": "Play" }),
    btn("›", { "data-id": "next", "aria-label": "Next hour" }),
    el("input", { type: "range", "data-id": "hour", min: "0", max: "0", value: "0", step: "1", "aria-label": "Forecast hour" }),
    el("span.when", { "data-id": "when" }));
  const fadeNote = el("p.fadenote", { "data-id": "fadenote", hidden: "", "aria-live": "polite" });
  const bar2 = el("div.bar",
    el("span.seg", { "data-id": "area" }, btn("Your spot", { "data-a": "local", "aria-pressed": "true" }), btn("Wider area", { "data-a": "region", "aria-pressed": "false" })),
    btn("Cut through the middle", { "data-id": "cut", "aria-pressed": "false" }));
  const ADD = [["wind", "Wind"], ["freeze", "Rain/snow line"], ["radar", "Radar"], ["temp", "Temperature"], ["snow", "Snow on the ground"],
    ["ltng", "Lightning"], ["places", "Towns and roads"]];
  const addons = el("div.addons", { "data-id": "addons", role: "group", "aria-label": "Layers" },
    ADD.map(([k, l]) => btn(l, { "data-k": k, "aria-pressed": "false" })));
  root.replaceChildren(el("p.speed", { "data-id": "speed", hidden: "" }), tabs,
    el("div.nogl", { "data-id": "nogl" }, "This screen can't draw the 3D view."), stage, bar, fadeNote, bar2, addons,
    el("div.legend", { "data-id": "legend" }), el("p.dim.small", { "data-id": "ground", hidden: "" }, "This place's own land and water are still being drawn. They show here by themselves."), el("p.dim.small", { "data-id": "src" }, "Loading the model data…"));
}

async function mount(root, scene0, opts) {
  opts = opts || {};
  opts.t0 = performance.now();          // the speed check's "first picture in" counts from here (three.js load included)
  root.classList.add("c3d");
  skeleton(root, opts.title || "3D view of the sky over your spot");
  try { await loadThree(); } catch (e) {
    root.querySelector('[data-id="nogl"]').style.display = "block"; root.querySelector('[data-id="stage"]').style.display = "none";
    throw e;
  }
  return inner(root, scene0, opts);
}

function inner(root, scene0, opts) {
const $ = (id) => root.querySelector(`[data-id="${id}"]`);
const $$ = (id, sel) => Array.from(($(id) || root).querySelectorAll(sel));
const TZ = opts.tz || "America/New_York";
const TZL = opts.tzLabel != null ? opts.tzLabel : " ET";
const cleanup = [];
let dead = false, raf = 0;
const scenes = { local: scene0, region: opts.wider || null }, lands = Object.assign({ local: null, region: null }, opts.land);
const NZ = 60, ZTOP = 12000;          // volume texture: 60 layers, 0 to 12 km (the highest level drawn, 200 hPa, is near 11.8)
const CELL = 3;                        // km
const LOW = 2000, MID = 6000;          // cloud layer bounds, m
const GAP = 2.5;                       // km of empty space between the decks in the layers view
let S, R, scene, camera, renderer, clock, vol, terrain, pin, planes, precip = [], texCache = [];
let view = "real", EX = 5, HS = 1, EXD = 5, light = "day", cut = false, area = "local";
const on = { wind: false, freeze: false, radar: false, temp: false, snow: false, ltng: false, places: false };
let over, radarCache = [];
let cur = 0, from = 0, fade = 1, playing = false, lastStep = 0;
const orbit = { yaw: -0.75, pitch: 0.34, dist: 205, ty: -0.75, tp: 0.34, td: 205, idle: 0, vy: 0, vp: 0 };
const fmt = (iso, o) => new Date(iso.replace("Z", ":00Z")).toLocaleString("en-US", Object.assign({ timeZone: TZ }, o));

function b64(s) { const b = atob(s), u = new Uint8Array(b.length); for (let i = 0; i < b.length; i++) u[i] = b.charCodeAt(i); return u; }

/* -------- data: one frame's native voxels, then a regular volume for the GPU -------- */
const RH_CLOUD = 95;                    // % over ice: snow in air this humid is inside the cloud; drier than this it is falling
function native(fi) {
  const F = S.frames[fi];
  if (F.grid) return F;
  const rec = (S.volume_format || S.format) === "bluebird-scene-2" ? 8 : 7;
  const u = b64(F.vox_b64), dv = new DataView(u.buffer), n = u.length / rec;
  const nx = S.nx, ny = S.ny, nl = S.levels_hpa.length, g = new Uint8Array(nx * ny * nl * 4);
  const rhB = Math.round(RH_CLOUD * 2.54);
  F.vidx = new Uint32Array(n);
  for (let i = 0; i < n; i++) {
    const idx = dv.getUint32(i * rec, true), c = u[i * rec + 4], sn = u[i * rec + 5], r = u[i * rec + 6];
    F.vidx[i] = idx;
    const wet = rec === 8 ? u[i * rec + 7] >= rhB : true;
    g[idx * 4] = Math.max(c, wet ? sn : 0);          // what you'd see as cloud
    g[idx * 4 + 1] = wet ? 0 : sn;                   // snow falling through clearer air
    g[idx * 4 + 2] = r; g[idx * 4 + 3] = sn;         // rain; all snow (for the flakes)
  }
  F.grid = g;
  // HRRR's own cloud cover (bb.look3d.pack_cover: 4 bits a cell, only levels that have any): thin cloud with no weight
  if (F.cover && F.cover.levels) {
    const cv = b64(F.cover.b64), size = (nx * ny + 1) >> 1;
    F.veil = new Uint8Array(nx * ny * nl);
    F.cover.levels.forEach((k, n) => { for (let i = 0; i < nx * ny; i++) { const b = cv[n * size + (i >> 1)]; F.veil[k * nx * ny + i] = 17 * (i & 1 ? b & 15 : b >> 4); } });
  }
  // cloud cover by layer: each column's share is 1 with cloud >= 1e-5 kg/kg anywhere in the layer, else the model's own
  // largest cover there; the layer's number is the average over the columns
  const q1e5 = Math.round(1 + 254 * (Math.log10(1e-5) - Math.log10(S.quant.floor)) / (Math.log10(S.quant.top) - Math.log10(S.quant.floor)));
  const H = F.level_height_m, cnt = [0, 0, 0];
  for (let r = 0; r < ny; r++) for (let c = 0; c < nx; c++) {
    const has = [0, 0, 0];
    for (let k = 0; k < nl; k++) { const i = (k * ny + r) * nx + c, l = H[k] < LOW ? 0 : H[k] < MID ? 1 : 2;
      has[l] = Math.max(has[l], g[i * 4] >= q1e5 ? 1 : F.veil ? F.veil[i] / 255 : 0); }
    has.forEach((h, i) => { cnt[i] += h; });
  }
  F.pct = cnt.map((x) => Math.round(100 * x / (nx * ny)));
  return F;
}
function volumeTex(fi) {
  if (texCache[fi]) return texCache[fi];
  const F = native(fi), g = F.grid, H = F.level_height_m, nx = S.nx, ny = S.ny, nl = H.length;
  const d = new Uint8Array(nx * ny * NZ * 4);
  for (let z = 0; z < NZ; z++) {
    const h = (z + 0.5) / NZ * ZTOP;
    let k = 0, best = 1e9;                       // the model level nearest this height (no blending between levels)
    for (let j = 0; j < nl; j++) { const e = Math.abs(H[j] - h); if (e < best) { best = e; k = j; } }
    if (best > 900) k = -1;                      // above or below the levels the model gives
    for (let r = 0; r < ny; r++) for (let c = 0; c < nx; c++) {
      const o = ((z * ny + r) * nx + c) * 4;
      if (k < 0 || S.terrain[r * nx + c] > h) continue;
      const i = ((k * ny + r) * nx + c) * 4;
      d[o] = g[i]; d[o + 1] = g[i + 1]; d[o + 2] = g[i + 2]; d[o + 3] = F.veil ? F.veil[i >> 2] : 0;
    }
  }
  const t = new THREE.DataTexture3D(d, nx, ny, NZ);
  t.format = THREE.RGBAFormat; t.type = THREE.UnsignedByteType;
  t.minFilter = t.magFilter = THREE.LinearFilter; t.wrapS = t.wrapT = t.wrapR = THREE.ClampToEdgeWrapping;
  t.unpackAlignment = 1; t.needsUpdate = true;
  return (texCache[fi] = t);
}
function terrainTex() {
  const L = terrain.userData.TV;
  if (L.land) {                                  // the real ground hides what is behind it, and the box runs half a cell past the outer cells
    const n = 128, q = new Uint8Array(n * n);
    for (let j = 0; j < n; j++) for (let i = 0; i < n; i++) q[j * n + i] = Math.max(0, Math.min(255, Math.round(groundAt((i + 0.5) / n * S.nx - 0.5, (j + 0.5) / n * S.ny - 0.5) / 2000 * 255)));
    const tx = new THREE.DataTexture(q, n, n, THREE.RedFormat, THREE.UnsignedByteType);
    tx.minFilter = tx.magFilter = THREE.LinearFilter; tx.needsUpdate = true; return tx;
  }
  const nx = S.nx, ny = S.ny, d = new Uint8Array(nx * ny);
  for (let i = 0; i < nx * ny; i++) d[i] = Math.max(0, Math.min(255, Math.round(S.terrain[i] / 2000 * 255)));
  const t = new THREE.DataTexture(d, nx, ny, THREE.RedFormat, THREE.UnsignedByteType);
  t.minFilter = t.magFilter = THREE.LinearFilter; t.needsUpdate = true; return t;
}

/* -------- the volume shader: raymarched clouds with sun shadows, snow and rain haze -------- */
const VS = `
out vec3 vW;
void main(){ vec4 w = modelMatrix * vec4(position,1.0); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`;
const FS = `
precision highp float; precision highp sampler3D;
in vec3 vW;
uniform sampler3D A; uniform sampler3D B; uniform sampler2D T; uniform sampler3D RA; uniform sampler3D RB;
uniform float radarOn, cloudFade; uniform vec4 flash;
uniform float mixAB, ex, ztop, time, steps, cutOn, mode;
uniform vec3 bmin, bmax, sunDir, sunCol, skyCol, groundCol, layerOn;
uniform vec3 lowCol, midCol, highCol; uniform float gap;
float hash(vec3 p){ p = fract(p*0.3183099+0.1); p *= 17.0; return fract(p.x*p.y*p.z*(p.x+p.y+p.z)); }
float noise(vec3 x){ vec3 i=floor(x), f=fract(x); f=f*f*(3.0-2.0*f);
  return mix(mix(mix(hash(i),hash(i+vec3(1,0,0)),f.x),mix(hash(i+vec3(0,1,0)),hash(i+vec3(1,1,0)),f.x),f.y),
             mix(mix(hash(i+vec3(0,0,1)),hash(i+vec3(1,0,1)),f.x),mix(hash(i+vec3(0,1,1)),hash(i+vec3(1,1,1)),f.x),f.y),f.z); }
float fbm(vec3 p){ float a=0.5, s=0.0; for(int i=0;i<4;i++){ s+=a*noise(p); p*=2.03; a*=0.5; } return s; }
float realY(float y){   // display height -> true stretched height; the layers view lifts middle and high apart by "gap"
  if (gap <= 0.0) return y;
  float l = ${LOW / 1000}.0*ex, m = ${MID / 1000}.0*ex, g = gap*ex;
  if (y < l) return y; if (y < l + g) return -1.0; if (y < m + g) return y - g; if (y < m + 2.0*g) return -1.0; return y - 2.0*g; }
vec3 uvw(vec3 p){ return vec3((p.x-bmin.x)/(bmax.x-bmin.x), (bmax.z-p.z)/(bmax.z-bmin.z), realY(p.y)/(ztop*ex)); }
vec4 field(vec3 p){ vec3 t = uvw(p); vec4 b = texture(B,t); return mixAB > 0.999 ? b : mix(texture(A,t), b, mixAB); }
float amt(float q){ return q > 0.002 ? (q*255.0-1.0)/254.0 : 0.0; }       // 0..1 on the stored log scale
float ground(vec3 p){ vec3 t = uvw(p); return texture(T, t.xy).r * 2.0 * ex; }   // km, stretched
float hreal(vec3 p){ return realY(p.y)/ex; }                                   // km, true height
float cloudD(vec3 p, vec4 f, bool detail){
  if (realY(p.y) < 0.0) return 0.0;
  float a = amt(f.r);
  float d = smoothstep(0.15, 0.75, a), v = smoothstep(0.08, 0.95, f.a);
  if (d <= 0.0 && v <= 0.0) return 0.0;
  if (d > 0.0) {
    float n = detail ? fbm(vec3(p.x*0.32, hreal(p)*1.1, p.z*0.32) + vec3(time*0.03, 0.0, time*0.02)) : 0.55;
    d = clamp(d * (0.55 + 0.8*n) - 0.22, 0.0, 1.0);
  }
  if (v > 0.0 && d < 0.1) {   // thin cloud: the model has cover but no weight, so a faint streaky veil
    float w = detail ? fbm(vec3(p.x*0.10 + p.z*0.05, hreal(p)*0.9, p.z*0.42 - p.x*0.12) + vec3(time*0.02, 0.0, 0.0)) : 0.5;
    d = max(d, v * (mode > 0.5 ? 0.05 : 0.03) * smoothstep(0.22, 0.72, w) * 1.6);
  }
  if (mode > 0.5) { float h = hreal(p)*1000.0;
    float on = h < ${LOW}.0 ? layerOn.x : (h < ${MID}.0 ? layerOn.y : layerOn.z); d *= on; }
  return d;
}
float precipD(vec4 f, vec3 p){   // falling snow and rain as curtains: streaky noise sliding down at a fall speed
  float sa = smoothstep(0.15, 0.7, amt(f.g)), ra = smoothstep(0.15, 0.7, amt(f.b));
  if (sa + ra < 0.001) return 0.0;
  float yy = hreal(p);
  float cs = noise(vec3(p.x*0.9, yy*0.9 + time*0.55, p.z*0.9)) * noise(vec3(p.x*0.35 + 3.1, yy*0.3 + time*0.25, p.z*0.35));
  float cr = noise(vec3(p.x*1.4, yy*0.5 + time*2.4, p.z*1.4));
  return sa*(0.015 + 0.11*cs) + ra*(0.012 + 0.08*cr);
}
vec3 radarCol(float z){   // dBZ -> the usual radar colours
  if (z < 15.0) return mix(vec3(0.55,0.75,0.95), vec3(0.25,0.55,0.95), (z-5.0)/10.0);
  if (z < 30.0) return mix(vec3(0.15,0.80,0.35), vec3(0.05,0.55,0.15), (z-15.0)/15.0);
  if (z < 40.0) return mix(vec3(0.98,0.90,0.10), vec3(1.0,0.60,0.05), (z-30.0)/10.0);
  if (z < 50.0) return mix(vec3(1.0,0.20,0.10), vec3(0.75,0.0,0.05), (z-40.0)/10.0);
  return vec3(0.85,0.10,0.85); }
float radarZ(vec3 p){ vec3 t = uvw(p); float b = mix(texture(RA,t).r, texture(RB,t).r, mixAB)*255.0; return b < 0.5 ? -99.0 : b*0.5 - 10.0; }
vec3 layerTint(vec3 p){ float h = hreal(p)*1000.0; return h < ${LOW}.0 ? lowCol : (h < ${MID}.0 ? midCol : highCol); }
out vec4 outC;
void main(){
  vec3 ro = cameraPosition, rd = normalize(vW - cameraPosition);
  vec3 bmx = bmax; if (cutOn > 0.5) bmx.z = min(bmx.z, 0.0);
  vec3 t0 = (bmin - ro)/rd, t1 = (bmx - ro)/rd; vec3 tn = min(t0,t1), tf = max(t0,t1);
  float a = max(max(tn.x,tn.y),max(tn.z,0.0)), b = min(min(tf.x,tf.y),tf.z);
  if (b <= a) discard;
  float n = floor(steps), dt = (b-a)/n;
  float j = fract(52.9829189*fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));   // interleaved gradient noise, steady
  vec3 col = vec3(0.0); float tr = 1.0;
  for (float i = 0.0; i < 160.0; i++) {
    if (i >= n || tr < 0.02) break;
    vec3 p = ro + rd*(a + (i + j)*dt);
    if (p.y < ground(p)) break;                                      // the hills hide what is behind them
    vec4 f = field(p);
    if (radarOn > 0.5) {                                             // radar: glowing colour where the echo is
      float z = radarZ(p);
      if (z > 8.0) {
        float e = clamp((z - 8.0)/32.0, 0.0, 1.0);
        float ar = (0.015 + 1.6*e*e)*dt;
        float aR = exp(-ar);
        col += tr*(1.0 - aR)*radarCol(z)*1.15; tr *= aR;
      }
    }
    float c = cloudD(p, f, true)*cloudFade, s = mode > 0.5 ? 0.0 : precipD(f, p)*cloudFade;
    float dens = c*1.6 + s;
    if (dens < 0.001) continue;
    // light: a few steps toward the sun through the cloud
    float sh = 0.0; vec3 q = p;
    for (int k = 0; k < 5; k++) { q += sunDir*(1.5 + float(k)*1.5); vec4 g = field(q); sh += (cloudD(q, g, false)*1.6 + (mode > 0.5 ? 0.0 : precipD(g, q)))*(1.5 + float(k)*1.5); }
    float lightT = exp(-sh*0.75);
    float powder = 1.0 - exp(-dens*4.0);
    vec3 base = mode > 0.5 ? layerTint(p) : vec3(1.0);
    float hgt = clamp(hreal(p)/9.0, 0.0, 1.0);
    vec3 amb = mix(groundCol, skyCol, 0.35 + 0.65*hgt);
    vec3 lit = base*(sunCol*lightT*(0.35 + 0.8*powder) + amb*(0.35 + 0.45*hgt));
    if (s > c) lit = mix(lit, base*(amb*0.9 + sunCol*0.25*lightT), 0.6);   // falling snow/rain: a soft grey veil
    if (flash.w > 0.0) { vec3 dq = p - flash.xyz; lit += vec3(0.85,0.88,1.0)*flash.w*6.0*exp(-dot(dq,dq)/(9.0*ex)); }
    float ext = dens*dt*(mode > 0.5 ? 0.35 : 0.55);
    float aT = exp(-ext);
    col += tr*(1.0 - aT)*lit; tr *= aT;
  }
  outC = vec4(col, 1.0 - tr);
}`;

/* -------- falling snow and rain: instanced quads stretched along their motion (motion blur) -------- */
const PVS = `
attribute vec4 a;   // x, z, phase, kind (0 snow, 1 rain)
attribute vec4 b;   // top km, bottom km, size, seed
uniform float time, ex, cutOn, aspect, resH;
varying vec2 vUv; varying float vKind; varying float vA; varying float vDepth;
vec3 at(float t){
  float range = max(b.x - b.y, 0.05);
  float per = a.w > 0.5 ? range/7.0 : range/0.9 + 2.0;               // rain ~7 km/s on screen, snow drifts
  float f = fract(a.z + t/per);
  vec3 p = vec3(a.x, (b.x - f*range)*ex, a.y);
  if (a.w < 0.5) {                                                    // flakes wander and flutter
    float s = b.w*6.283;
    p.x += sin(t*0.7 + s)*0.45 + sin(t*2.3 + s*3.0)*0.12;
    p.z += cos(t*0.6 + s*1.7)*0.45 + cos(t*1.9 + s*2.0)*0.12;
  }
  return p;
}
void main(){
  float range = max(b.x - b.y, 0.05);
  float per = a.w > 0.5 ? range/7.0 : range/0.9 + 2.0;
  float f = fract(a.z + time/per);
  vec3 p0 = at(time), p1 = at(time - (a.w > 0.5 ? 0.045 : 0.12));    // where it was a moment ago: the blur
  vec4 c0 = projectionMatrix*modelViewMatrix*vec4(p0,1.0), c1 = projectionMatrix*modelViewMatrix*vec4(p1,1.0);
  vec2 s0 = c0.xy/c0.w, s1 = c1.xy/c1.w;
  vec2 d = (s1 - s0)*vec2(aspect, 1.0); float L = length(d);
  vec2 dir = L > 1e-5 ? d/L : vec2(0.0, 1.0); vec2 nrm = vec2(-dir.y, dir.x);
  float w0 = b.z*projectionMatrix[1][1]/c0.w, wmin = 1.3/resH;       // world size seen from here, at least ~1 px
  float w = max(w0, wmin); float thin = clamp(w0/wmin, 0.4, 1.0);
  vec2 off = nrm*position.x*w + dir*position.y*(max(L, w*1.4));
  off.x /= aspect;
  gl_Position = vec4(c0.xy + off*c0.w, c0.z, c0.w);
  vUv = position.xy; vKind = a.w; vDepth = c0.w;
  float edge = smoothstep(0.0, 0.08, f)*(1.0 - smoothstep(0.9, 1.0, f));    // fade in under the cloud, out at the ground
  vA = thin*edge*((cutOn > 0.5 && p0.z > 0.0) ? 0.0 : 1.0);
}`;
const PFS = `
uniform float opacity; uniform vec3 tint;
varying vec2 vUv; varying float vKind; varying float vA; varying float vDepth;
void main(){
  float across = exp(-vUv.x*vUv.x*4.0);
  float along = smoothstep(0.0, 0.25, vUv.y)*(1.0 - smoothstep(0.6, 1.0, vUv.y));
  float a = across*along*vA*opacity*(vKind > 0.5 ? 0.45 : 0.75);
  a *= clamp(1.4 - vDepth/420.0, 0.35, 1.0);
  if (a < 0.004) discard;
  vec3 c = vKind > 0.5 ? vec3(0.70, 0.78, 0.90) : vec3(0.93, 0.95, 0.98);
  gl_FragColor = vec4(c*tint, a);
}`;
const QUAD = (() => { const g = new THREE.InstancedBufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute([-1, 0, 0, 1, 0, 0, -1, 1, 0, 1, 1, 0], 3)); g.setIndex([0, 1, 2, 2, 1, 3]); return g; })();
function precipFor(fi) {
  const F = native(fi), g = F.grid, H = F.level_height_m, nx = S.nx, ny = S.ny, nl = H.length;
  const am = (q) => q ? (q - 1) / 254 : 0;
  const A = [], B = [];
  let seed = 1 + fi * 7919; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const budget = matchMedia("(max-width: 700px)").matches ? 0.55 : 1;
  for (let r = 0; r < ny; r++) for (let c = 0; c < nx; c++) {
    const gr = S.terrain[r * nx + c];
    let lo = -1, hi = -1, firstAbove = -1, base = -1;
    for (let k = 0; k < nl; k++) {
      if (H[k] <= gr) continue;
      if (firstAbove < 0) firstAbove = k;
      const i = ((k * ny + r) * nx + c) * 4, v = Math.max(am(g[i + 3]), am(g[i + 2]));
      if (v > 0.25) { if (lo < 0) lo = k; hi = k; }
      if (base < 0 && g[i] >= 90) base = k;
    }
    if (lo < 0) continue;
    const i0 = ((lo * ny + r) * nx + c) * 4, sa = am(g[i0 + 3]), ra = am(g[i0 + 2]);
    const reaches = lo === firstAbove;
    const n = Math.round(Math.pow(Math.max(sa, ra), 1.6) * (reaches ? 80 : 24) * budget);   // more flakes where the model has more
    const bottom = reaches ? Math.max(0, terrain.userData.TV.land ? groundAt(c, r) : gr) / 1000 : H[lo] / 1000;
    const tp = Math.max(bottom + 0.3, (base >= 0 ? Math.min(H[base], H[hi]) : H[hi]) / 1000);
    const rain = ra > sa ? 1 : 0;
    for (let m = 0; m < n; m++) {
      const big = rnd();
      A.push((c - (nx - 1) / 2 + rnd() - 0.5) * CELL, -(r - (ny - 1) / 2 + rnd() - 0.5) * CELL, rnd(), rain);
      B.push(tp, bottom, (rain ? 0.07 : 0.2) * (0.5 + 1.1 * big * big * big), rnd());
    }
  }
  const geo = QUAD.clone(); geo.instanceCount = A.length / 4;
  geo.setAttribute("a", new THREE.InstancedBufferAttribute(new Float32Array(A), 4));
  geo.setAttribute("b", new THREE.InstancedBufferAttribute(new Float32Array(B), 4));
  const mat = new THREE.ShaderMaterial({ vertexShader: PVS, fragmentShader: PFS, transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: { time: { value: 0 }, ex: { value: EXD }, cutOn: { value: 0 }, aspect: { value: 1 }, resH: { value: 600 }, opacity: { value: 0 }, tint: { value: new THREE.Color(1, 1, 1) } } });
  const m = new THREE.Mesh(geo, mat); m.frustumCulled = false; m.renderOrder = 1;
  return m;
}

/* -------- ground: the place's real land and water, cut out like the plans' floating islands -------- */
/** Where a grid position is on Earth: HRRR's own map projection (Lambert, 38.5 N, 97.5 W), from the box's middle cell. */
function gridToEarth() {
  const RAD = Math.PI / 180, n = Math.sin(38.5 * RAD), R = 6371.229, t = (la) => Math.pow(Math.tan(Math.PI / 4 + la * RAD / 2), n), F = R * Math.cos(38.5 * RAD) * t(38.5) / n;
  const p = S.place, la0 = p.grid_lat != null ? p.grid_lat : p.lat, lo0 = p.grid_lon != null ? p.grid_lon : p.lon;
  const rho0 = F / t(la0), th0 = n * (lo0 + 97.5) * RAD, x0 = rho0 * Math.sin(th0), y0 = -rho0 * Math.cos(th0), km = S.dx_m / 1000, mc = Math.floor(S.nx / 2), mr = Math.floor(S.ny / 2);
  return (c, r) => { const x = x0 + (c - mc) * km, y = y0 + (r - mr) * km; return [2 * Math.atan(Math.pow(F / Math.hypot(x, y), 1 / n)) / RAD - 90, Math.atan2(x, -y) / n / RAD - 97.5]; };
}
function buildLand(land) {
  const lin = (hex) => new THREE.Color(hex).convertSRGBToLinear(), smooth = THREE.MathUtils.smoothstep;
  const SUB = Math.max(4, Math.round(252 / S.nx)), W = S.nx * SUB + 1, Hh = S.ny * SUB + 1, at = gridToEarth(), cf = (c) => c / SUB - 0.5;      // out to the outer cells' edges, where the cloud ends
  const h = new Float32Array(W * Hh), sea = new Float32Array(W * Hh), pos = new Float32Array(W * Hh * 3), col = new Float32Array(W * Hh * 3), idx = [];
  let lo = 1e9, hi = -1e9;
  for (let r = 0; r < Hh; r++) for (let c = 0; c < W; c++) {
    const i = r * W + c, q = land(...at(cf(c), cf(r))) || [0, 1];
    sea[i] = q[1]; h[i] = q[0] * (1 - q[1]); if (q[1] < 0.5) { lo = Math.min(lo, h[i]); hi = Math.max(hi, h[i]); }
    pos.set([(cf(c) - (S.nx - 1) / 2) * CELL, h[i] / 1000, -(cf(r) - (S.ny - 1) / 2) * CELL], i * 3);
  }
  groundAt = (c, r) => { const u = Math.max(0, Math.min(W - 1.001, (c + 0.5) * SUB)), v = Math.max(0, Math.min(Hh - 1.001, (r + 0.5) * SUB)), i = u | 0, j = v | 0, a = u - i, b = v - j, k = j * W + i;
    return (h[k] * (1 - a) + h[k + 1] * a) * (1 - b) + (h[k + W] * (1 - a) + h[k + W + 1] * a) * b; };
  const low = lin("#8f9468"), high = lin("#c2b088"), wood = lin("#53683f"), rock = lin("#94794a"), water = lin("#3a80bf"), shoal = lin("#62b0d6"), step = CELL * HS * 1000 / SUB, rise = Math.max(120, (hi - lo) * 0.8), k = new THREE.Color();
  const dot = (i, j) => { const q = Math.sin(i * 127.1 + j * 311.7) * 43758.5453; return q - Math.floor(q); }, ease = (t) => t * t * (3 - 2 * t);
  const spots = (x, y) => { const i = Math.floor(x), j = Math.floor(y), u = ease(x - i), v = ease(y - j); return (dot(i, j) * (1 - u) + dot(i + 1, j) * u) * (1 - v) + (dot(i, j + 1) * (1 - u) + dot(i + 1, j + 1) * u) * v; };
  const TV = { W, Hh, SUB, land: true, sea, off: 0.5, trees: new Float32Array(W * Hh) };
  for (let r = 0; r < Hh; r++) for (let c = 0; c < W; c++) {
    const i = r * W + c, x = cf(c), y = cf(r), slope = Math.hypot(h[r * W + Math.min(W - 1, c + 1)] - h[r * W + Math.max(0, c - 1)], h[Math.min(Hh - 1, r + 1) * W + c] - h[Math.max(0, r - 1) * W + c]) / (2 * step);
    const trees = smooth(0.5 * spots(x * 0.83 + 3, y * 0.83) + 0.3 * spots(x * 2.1, y * 2.1 + 7) + 0.2 * spots(x * 4.7 + 1, y * 4.7), 0.36, 0.64) * 0.7;      // where the woods stand is a drawing
    TV.trees[i] = trees;
    k.copy(low).lerp(high, Math.min(1, (h[i] - lo) / rise)).lerp(wood, trees).lerp(rock, Math.min(0.6, Math.max(0, slope * 2.2 - 0.25)));
    let near = 0; if (sea[i] > 0.5) for (const [a, b] of [[5, 0], [-5, 0], [0, 5], [0, -5]]) near += 1 - sea[Math.max(0, Math.min(Hh - 1, r + b)) * W + Math.max(0, Math.min(W - 1, c + a))];
    k.lerp(water.clone().lerp(shoal, Math.min(0.8, near * 0.3)), smooth(sea[i], 0.3, 0.7));
    const v = 1 + (((i * 7919) % 101) / 101 - 0.5) * 0.05; col.set([k.r * v, k.g * v, k.b * v], i * 3);
  }
  for (let r = 0; r < Hh - 1; r++) for (let c = 0; c < W - 1; c++) { const a = r * W + c, b = a + 1, d = a + W, e = d + 1; idx.push(a, b, d, b, e, d); }
  const geom = (p, q, ix) => { const g = new THREE.BufferGeometry(); g.setIndex(ix); g.setAttribute("position", new THREE.Float32BufferAttribute(p, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(q, 3)); g.computeVertexNormals(); return g; };
  const mesh = new THREE.Mesh(geom(pos, col, idx), new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, metalness: 0, side: THREE.DoubleSide }));
  // the cut sides in layers of earth (water where the cut runs through the sea), and the ragged underside
  const side = new THREE.Group(), strata = ["#8a7156", "#75604a", "#614e3d", "#4f4033"].map(lin), deep = lin("#235f9c"), half = S.nx * CELL / 2, base = -0.05 * half / EXD, solid = (o) => new THREE.MeshStandardMaterial(Object.assign({ vertexColors: true, roughness: 1, side: THREE.DoubleSide }, o));
  const edge = (ids) => { const p = [], q = [], ix = [], R = 8; ids.forEach((i, n) => {
    for (let j = 0; j <= R; j++) { const y = pos[i * 3 + 1] + (base - pos[i * 3 + 1]) * j / R, s = sea[i] > 0.5 && j < 3 ? deep : strata[Math.min(3, j >> 1)]; p.push(pos[i * 3], y, pos[i * 3 + 2]); q.push(s.r, s.g, s.b); if (n && j) { const a = n * (R + 1) + j, b = a - R - 1; ix.push(b - 1, b, a - 1, a - 1, b, a); } } });
    side.add(new THREE.Mesh(geom(p, q, ix), solid())); };
  const line = (n, f) => Array.from({ length: n }, (_, i) => f(i));
  edge(line(W, (c) => c)); edge(line(W, (c) => (Hh - 1) * W + c)); edge(line(Hh, (r) => r * W)); edge(line(Hh, (r) => r * W + W - 1));
  const K = 90, up = [], uc = [], ui = [];
  for (let j = 0; j <= K; j++) for (let i = 0; i <= K; i++) {
    const u = i / K * 2 - 1, v = j / K * 2 - 1, x = u * 5, z = v * 5, e = 1 - Math.max(Math.abs(u), Math.abs(v));
    const a = 0.5 + 0.5 * Math.sin(x * 2.3 + Math.sin(z * 1.9) * 1.5) * Math.cos(z * 2.7 + Math.sin(x * 1.4)), b = 0.5 + 0.5 * Math.sin(x * 6.1 + z * 3.3) * Math.cos(z * 7.3 - x * 2), d = e <= 0 ? 0 : e ** 0.4 * (0.62 + 0.38 * a) + 0.08 * b * Math.min(1, e * 6);
    up.push(u * half, base - d * 0.42 * half / EXD, v * half); const s = strata[Math.min(3, 1 + Math.floor(d * 3))], w = 0.8 + 0.35 * b; uc.push(s.r * w, s.g * w, s.b * w);
    if (i && j) { const q = j * (K + 1) + i; ui.push(q - K - 2, q - 1, q - K - 1, q - K - 1, q - 1, q); }
  }
  side.add(new THREE.Mesh(geom(up, uc, ui), solid({ flatShading: true })));
  const grp = new THREE.Group(); grp.add(mesh, side); grp.userData = { mesh, TV, base: Float32Array.from(col) }; return grp;
}

/* -------- without that land yet: the model's own coarse hills, a slab edge -------- */
function buildTerrain() {
  const nx = S.nx, ny = S.ny, T = S.terrain, SUB = 4;
  const H = (c, r) => T[Math.max(0, Math.min(ny - 1, r)) * nx + Math.max(0, Math.min(nx - 1, c))];
  const cr = (p0, p1, p2, p3, t) => 0.5 * (2 * p1 + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t * t + (-p0 + 3 * p1 - 3 * p2 + p3) * t * t * t);
  const hAt = (cf, rf) => { const c = Math.floor(cf), r = Math.floor(rf), u = cf - c, v = rf - r, row = [];
    for (let j = -1; j <= 2; j++) row.push(cr(H(c - 1, r + j), H(c, r + j), H(c + 1, r + j), H(c + 2, r + j), u));
    return cr(row[0], row[1], row[2], row[3], v); };
  const vn = (x, y) => { const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return s - Math.floor(s); };
  const sn = (x, y) => { const i = Math.floor(x), j = Math.floor(y), u = x - i, v = y - j, f = (t) => t * t * (3 - 2 * t);
    return (vn(i, j) * (1 - f(u)) + vn(i + 1, j) * f(u)) * (1 - f(v)) + (vn(i, j + 1) * (1 - f(u)) + vn(i + 1, j + 1) * f(u)) * f(v); };
  groundAt = (cf, rf) => hAt(cf, rf) + 45 * (sn(cf * 1.7, rf * 1.7) - 0.5) + 20 * (sn(cf * 4.1 + 9, rf * 4.1) - 0.5);
  const W = (nx - 1) * SUB + 1, Hh = (ny - 1) * SUB + 1, pos = [], col = [], idx = [], hs = new Float32Array(W * Hh);
  const TV = { W, Hh, SUB, trees: new Float32Array(W * Hh), rock: new Float32Array(W * Hh) };
  for (let r = 0; r < Hh; r++) for (let c = 0; c < W; c++) {
    const cf = c / SUB, rf = r / SUB;
    let h = hAt(cf, rf) + 45 * (sn(cf * 1.7, rf * 1.7) - 0.5) + 20 * (sn(cf * 4.1 + 9, rf * 4.1) - 0.5);   // decoration under 3 km
    hs[r * W + c] = h;
    pos.push((cf - (nx - 1) / 2) * CELL, h / 1000, -(rf - (ny - 1) / 2) * CELL);
  }
  const lo = S.terrain_min_m, hi = S.terrain_max_m, forest = new THREE.Color(0x2f3b33), rock = new THREE.Color(0x6b6f74), snow = new THREE.Color(0xf4f7fb);
  for (let r = 0; r < Hh; r++) for (let c = 0; c < W; c++) {
    const h = hs[r * W + c], gx = (hs[r * W + Math.min(W - 1, c + 1)] - hs[r * W + Math.max(0, c - 1)]) / (2 * CELL * 1000 / SUB);
    const gy = (hs[Math.min(Hh - 1, r + 1) * W + c] - hs[Math.max(0, r - 1) * W + c]) / (2 * CELL * 1000 / SUB), slope = Math.hypot(gx, gy);
    const t = (h - lo) / (hi - lo), trees = Math.min(1, Math.max(0, 0.55 + slope * 9 - t * 0.5 + (sn(c * 0.9, r * 0.9) - 0.5) * 0.7));
    const rk = Math.min(0.35, Math.max(0, slope * 3 - 0.25));
    TV.trees[r * W + c] = trees; TV.rock[r * W + c] = rk;
    const k = snow.clone().lerp(forest, trees * 0.55).lerp(rock, rk);
    col.push(...k.toArray());
  }
  for (let r = 0; r < Hh - 1; r++) for (let c = 0; c < W - 1; c++) { const a = r * W + c, b = a + 1, d = a + W, e = d + 1; idx.push(a, d, b, b, d, e); }
  const g = new THREE.BufferGeometry(); g.setIndex(idx);
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3)); g.computeVertexNormals();
  const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.9, metalness: 0, side: THREE.DoubleSide }));
  const side = new THREE.Group(), base = -1.5;
  const edge = (pts) => { const sg = new THREE.BufferGeometry(), v = [], ix = [];
    pts.forEach(([x, y, z], i) => { v.push(x, y, z, x, base, z); if (i) ix.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i, 2 * i - 1, 2 * i + 1); });
    sg.setAttribute("position", new THREE.Float32BufferAttribute(v, 3)); sg.setIndex(ix); sg.computeVertexNormals();
    return new THREE.Mesh(sg, new THREE.MeshStandardMaterial({ color: 0x1d2430, roughness: 1, side: THREE.DoubleSide })); };
  const P = (c, r) => [pos[(r * W + c) * 3], pos[(r * W + c) * 3 + 1], pos[(r * W + c) * 3 + 2]];
  [Array.from({ length: W }, (_, c) => P(c, 0)), Array.from({ length: W }, (_, c) => P(c, Hh - 1)),
   Array.from({ length: Hh }, (_, r) => P(0, r)), Array.from({ length: Hh }, (_, r) => P(W - 1, r))].forEach((e) => side.add(edge(e)));
  const grp = new THREE.Group(); grp.add(mesh, side); grp.userData = { mesh, TV, base: Float32Array.from(col) }; return grp;
}
let groundAt = () => 0;
function homeCell() { const h = (S.places || []).find((p) => p.kind === "home"); return h ? [h.c, h.r] : [(S.nx - 1) / 2, (S.ny - 1) / 2]; }
function cellXZ(c, r) { return [(c - (S.nx - 1) / 2) * CELL, -(r - (S.ny - 1) / 2) * CELL]; }
function buildPin() {
  const [c, r] = homeCell(), h = groundAt(c, r) / 1000, grp = new THREE.Group();
  const [px, pz] = cellXZ(c, r); grp.position.x = px; grp.position.z = pz;
  const m = (color) => new THREE.MeshBasicMaterial({ color, depthTest: false, transparent: true, fog: false });      // seen through the cloud, as on the plans' islands
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.18, 1, 8), m(0xffffff)); pole.position.y = 3;
  const head = new THREE.Mesh(new THREE.SphereGeometry(1.1, 20, 14), m(new THREE.Color("#ff5a2a").convertSRGBToLinear())); head.name = "head"; head.renderOrder = 99; pole.renderOrder = 98;
  grp.add(pole, head); grp.userData.h = h; return grp;
}
function layerPlanes() {
  const grp = new THREE.Group(), W = S.nx * CELL;
  [[LOW, "2 km"], [MID, "6 km"]].forEach(([h, label]) => {
    const g = new THREE.EdgesGeometry(new THREE.PlaneGeometry(W, W)); g.rotateX(-Math.PI / 2);
    const l = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.35 }));
    l.userData.h = h; grp.add(l);
    const cv = document.createElement("canvas"); cv.width = 512; cv.height = 64; const x = cv.getContext("2d");
    x.font = "500 30px Inter, system-ui, sans-serif"; x.fillStyle = "rgba(255,255,255,.9)"; x.fillText(label, 8, 42);
    const sp = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(cv), transparent: true, depthTest: false }));
    sp.scale.set(40, 5, 1); sp.userData.h = h; sp.userData.label = true; grp.add(sp);
  });
  return grp;
}

/* -------- light: fixed daylight, or the real sun for each hour -------- */
function sunAt(iso) {   // solar elevation/azimuth (NOAA approximation), radians
  const d = new Date(iso.replace("Z", ":00Z")), lat = S.place.lat * Math.PI / 180, lon = S.place.lon;
  const doy = (Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) - Date.UTC(d.getUTCFullYear(), 0, 0)) / 864e5;
  const g = 2 * Math.PI / 365 * (doy - 1 + (d.getUTCHours() - 12) / 24);
  const decl = 0.006918 - 0.399912 * Math.cos(g) + 0.070257 * Math.sin(g) - 0.006758 * Math.cos(2 * g) + 0.000907 * Math.sin(2 * g);
  const eqt = 229.18 * (0.000075 + 0.001868 * Math.cos(g) - 0.032077 * Math.sin(g) - 0.014615 * Math.cos(2 * g) - 0.040849 * Math.sin(2 * g));
  const tst = d.getUTCHours() * 60 + d.getUTCMinutes() + eqt + 4 * lon, ha = (tst / 4 - 180) * Math.PI / 180;
  const el = Math.asin(Math.sin(lat) * Math.sin(decl) + Math.cos(lat) * Math.cos(decl) * Math.cos(ha));
  const az = Math.atan2(Math.sin(ha), Math.cos(ha) * Math.sin(lat) - Math.tan(decl) * Math.cos(lat)) + Math.PI;
  return { el, az };
}
function lighting(fi) {
  const noon = sunAt(S.frames[0].valid_utc.slice(0, 11) + "17:00Z");   // the real sun at local midday on this date
  let el = Math.max(0.2, noon.el), az = noon.az + 0.5, sun = new THREE.Color(1.0, 0.96, 0.88), sky = new THREE.Color(0.55, 0.68, 0.88), gr = new THREE.Color(0.42, 0.44, 0.48);
  let bgTop = new THREE.Color(0x5f8fd0), bgBot = new THREE.Color(0xdfe9f5), fog = 1;
  if (light === "real") {
    const s = sunAt(S.frames[fi].valid_utc); el = s.el; az = s.az;
    const day = THREE.MathUtils.smoothstep(el, -0.10, 0.12), dawn = Math.exp(-Math.pow(el / 0.12, 2));
    sun = new THREE.Color(0.18, 0.22, 0.34).lerp(new THREE.Color(1.0, 0.95, 0.86), day).lerp(new THREE.Color(1.0, 0.62, 0.38), dawn * 0.7 * day + dawn * 0.3);
    sky = new THREE.Color(0.08, 0.10, 0.18).lerp(sky, day); gr = new THREE.Color(0.10, 0.11, 0.14).lerp(gr, day);
    bgTop = new THREE.Color(0x070b16).lerp(bgTop, day); bgBot = new THREE.Color(0x1b2436).lerp(new THREE.Color(0xf0b48a), dawn * 0.8).lerp(bgBot, day * (1 - dawn * 0.5));
    if (el < 0.05) { el = 0.55; az = 2.4; }   // under the horizon: light comes from the moon-lit sky instead
  }
  const dir = new THREE.Vector3(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)).normalize();
  return { dir, sun, sky, gr, bgTop, bgBot };
}
function setBackground(L) {
  const cv = document.createElement("canvas"); cv.width = 2; cv.height = 256; const x = cv.getContext("2d");
  const gr = x.createLinearGradient(0, 0, 0, 256); gr.addColorStop(0, "#" + L.bgTop.getHexString()); gr.addColorStop(1, "#" + L.bgBot.getHexString());
  x.fillStyle = gr; x.fillRect(0, 0, 2, 256);
  if (scene.background && scene.background.dispose) scene.background.dispose();
  scene.background = new THREE.CanvasTexture(cv);
}

/* -------- scene -------- */
let sunL, hemi, rt, comp, volScale = 0.6;
const volScene = new THREE.Scene(), compScene = new THREE.Scene(), compCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
function build() {
  renderer = new THREE.WebGLRenderer({ canvas: $("c"), antialias: true, powerPreference: "high-performance" });
  if (!renderer.capabilities.isWebGL2) throw new Error("no webgl2");
  renderer.setPixelRatio(Math.min(devicePixelRatio, 1.75));
  renderer.outputEncoding = THREE.sRGBEncoding; renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.82;
  scene = new THREE.Scene(); scene.fog = new THREE.FogExp2(0xdfe7f2, 0.0016); camera = new THREE.PerspectiveCamera(42, 1, 0.5, 3000); clock = new THREE.Clock();
  over = new THREE.Scene();
  sunL = new THREE.DirectionalLight(0xffffff, 1.6); hemi = new THREE.HemisphereLight(0xbcd2f0, 0x3a3f48, 0.55);
  scene.add(sunL, hemi);
  const box = new THREE.BoxGeometry(1, 1, 1);
  vol = new THREE.Mesh(box, new THREE.ShaderMaterial({
    glslVersion: THREE.GLSL3, vertexShader: VS, fragmentShader: FS, transparent: true, depthWrite: false, depthTest: false, side: THREE.BackSide,
    uniforms: { A: { value: null }, B: { value: null }, T: { value: null }, RA: { value: null }, RB: { value: null }, radarOn: { value: 0 }, cloudFade: { value: 1 },
      flash: { value: new THREE.Vector4(0, 0, 0, 0) }, mixAB: { value: 1 }, ex: { value: EXD }, ztop: { value: ZTOP / 1000 },
      time: { value: 0 }, steps: { value: 96 }, cutOn: { value: 0 }, mode: { value: 0 },
      bmin: { value: new THREE.Vector3() }, bmax: { value: new THREE.Vector3() },
      sunDir: { value: new THREE.Vector3() }, sunCol: { value: new THREE.Color() }, skyCol: { value: new THREE.Color() }, groundCol: { value: new THREE.Color() },
      layerOn: { value: new THREE.Vector3(1, 1, 1) }, lowCol: { value: new THREE.Color(0.62, 0.70, 0.86) }, midCol: { value: new THREE.Color(1.0, 1.0, 1.0) },
      highCol: { value: new THREE.Color(0.66, 0.92, 1.0) }, gap: { value: 0 } } }));
  vol.renderOrder = 2; vol.frustumCulled = false; vol.material.blending = THREE.NoBlending; volScene.add(vol);
  rt = new THREE.WebGLRenderTarget(4, 4, { minFilter: THREE.LinearFilter, magFilter: THREE.LinearFilter });
  comp = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({ uniforms: { M: { value: rt.texture } }, depthTest: false, depthWrite: false,
    transparent: true, blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor,
    vertexShader: "varying vec2 v; void main(){ v = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }",
    fragmentShader: "uniform sampler2D M; varying vec2 v; void main(){ gl_FragColor = texture2D(M, v); }" }));
  comp.frustumCulled = false; compScene.add(comp);
}
function buildScene() {   // everything that depends on the area: rebuilt when switching between 150 km and New England
  [terrain, pin, planes, A_roads].forEach((o) => o && scene.remove(o));
  if (terrain) terrain.traverse((o) => { if (o.geometry) { o.geometry.dispose(); o.material.dispose(); } });
  precip.forEach((p) => p && (scene.remove(p), p.geometry.dispose(), p.material.dispose()));
  over.clear(); texCache.forEach((t) => t && t.dispose()); radarCache.forEach((t) => t && t.dispose()); texCache = []; radarCache = [];
  HS = S.dx_m / 3000; EXD = EX / HS;
  terrain = lands[area] ? buildLand(lands[area]) : buildTerrain(); scene.add(terrain);
  $("stage").dataset.land = lands[area] ? "real" : "plain"; $("ground").hidden = !!lands[area] || !opts.land;
  if (lands[area]) $("stage").dataset.water = Math.round(100 * terrain.userData.TV.sea.reduce((t, x) => t + (x > 0.5), 0) / terrain.userData.TV.sea.length);      // % of the ground that is water
  pin = buildPin(); over.add(pin);      // `over` is drawn after the cloud
  planes = layerPlanes(); planes.visible = view === "layers"; scene.add(planes);
  const half = (S.nx / 2) * CELL, u = vol.material.uniforms;
  if (u.T.value) u.T.value.dispose();
  u.T.value = terrainTex(); u.bmin.value.set(-half, 0, -half); u.bmax.value.set(half, ZTOP / 1000 * EXD, half);
  precip = S.frames.map(() => null);
  buildAddons();
  cur = 0; from = 0;
  applyStretch(); applyLight(); show(0); applyAddons();
}
function precipObj(fi) { if (!precip[fi]) { precip[fi] = precipFor(fi); precip[fi].visible = false; scene.add(precip[fi]); } return precip[fi]; }
function applyStretch() {
  const g = view === "layers" ? GAP : 0;
  const half = (S.nx / 2) * CELL, top = (ZTOP / 1000 + 2 * g) * EXD;
  vol.scale.set(2 * half, top, 2 * half); vol.position.set(0, top / 2, 0);
  vol.material.uniforms.ex.value = EXD; vol.material.uniforms.bmax.value.y = top;
  terrain.scale.y = EXD; if (A_roads) A_roads.scale.y = EXD; pin.scale.y = 1; pin.children[0].scale.y = 6 + 0; pin.position.y = pin.userData.h * EXD;
  pin.getObjectByName("head").position.y = 6.6;
  precip.forEach((p) => p && (p.material.uniforms.ex.value = EXD));
  planes.children.forEach((o) => { const y = (o.userData.h / 1000 + (o.userData.h === LOW ? 0.5 : 1.5) * g) * EXD;
    o.position.y = y; if (o.userData.label) o.position.set(-(S.nx / 2) * CELL + 20, y + 2.5, (S.nx / 2) * CELL); });
}
function applyLight() {
  const L = lighting(cur), u = vol.material.uniforms;
  u.sunDir.value.copy(L.dir); u.sunCol.value.copy(L.sun).multiplyScalar(1.0); u.skyCol.value.copy(L.sky); u.groundCol.value.copy(L.gr);
  sunL.position.copy(L.dir).multiplyScalar(300); sunL.color.copy(L.sun); sunL.intensity = 1.5 * Math.max(0.15, L.dir.y);
  hemi.color.copy(L.sky); hemi.groundColor.copy(L.gr);
  precip.forEach((p) => p && p.material.uniforms.tint.value.copy(L.sky).lerp(new THREE.Color(1, 1, 1), 0.7));
  setBackground(L);
}
function show(fi, glide) {
  const now = !glide;
  fi = Math.max(0, Math.min(S.frames.length - 1, fi));
  if (fi === cur && !now) return;
  from = now ? fi : cur; cur = fi; fade = now ? 1 : 0;
  const u = vol.material.uniforms; u.A.value = volumeTex(from); u.B.value = volumeTex(cur); u.mixAB.value = fade;
  precipObj(cur).visible = true; precipObj(from).visible = true;
  $("hour").value = cur; hud(); fadeNote(); if (light === "real") applyLight();
  if (opts.onHour) { try { opts.onHour(cur, S.frames[cur], S); } catch (e) { console.warn("column panel failed", String(e && e.stack || e)); } }
  if (A_ready) onHour();
}
function fadeNote() {
  const n = $("fadenote"); if (!n) return;
  $("stage").dataset.exact = String(fade >= 1);    // "true" = the picture is one model hour, not a blend
  if (!playing || fade >= 1) { n.hidden = true; n.textContent = ""; return; }
  const t = fmt(native(cur).valid_utc, { weekday: "short", hour: "numeric", minute: "2-digit" });
  n.textContent = `Playing: fading to the next model hour (${t}). In-between pictures are a blend, not model output. Tap ‹ or › to see one hour exactly.`;
  n.hidden = false;
}
function hud() {
  const F = native(cur);
  const t = fmt(F.valid_utc, { weekday: "short", hour: "numeric", minute: "2-digit" });
  $("when").textContent = t;
  $("hudL").replaceChildren(el("b", `${t}${TZL}`), el("br"), `Model hour ${F.fh} of the ${fmt(S.cycle_utc, { hour: "numeric" })} run`);
  $("hudR").textContent = view === "layers" ? `Low · middle · high, pulled apart (heights ×${EX}, plus gaps)` : `Heights stretched ×${EX}`;
  if (view === "layers") {
    const c = F.pct, rows = [["low", "Low (below 2 km)", "#9fb3db"], ["mid", "Middle (2–6 km)", "#ffffff"], ["high", "High (above 6 km)", "#a8ebff"]];
    $("layers").replaceChildren(...rows.map(([k, l, col], i) => { const x = el("input", { type: "checkbox" }); x.dataset.k = i; x.checked = !!layerState[i];
      const sw = el("i"); sw.style.background = col; return el("label", x, sw, l, el("span.pc", F.veil || c[i] ? `${c[i]}%` : "none thick")); }));
    $("layers").querySelectorAll("input").forEach((x) => x.onchange = () => { layerState[+x.dataset.k] = x.checked ? 1 : 0; vol.material.uniforms.layerOn.value.set(...layerState); });
  }
}
const layerState = [1, 1, 1];
function setView(v) {
  const wasLayers = view === "layers"; view = v; $$("tabs", "button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.v === v)));
  const L = v === "layers";
  vol.material.uniforms.mode.value = L ? 1 : 0; planes.visible = L; $("layers").style.display = L ? "flex" : "none";
  vol.material.uniforms.gap.value = L ? GAP : 0; applyStretch();
  if (L !== wasLayers) orbit.td = Math.max(60, Math.min(520, orbit.td * (L ? 1.3 : 1 / 1.3)));      // room for the pulled-apart decks
  precip.forEach((p) => p && (p.userData.hide = L));
  hud();
}


/* ======== add-on layers (round 4). Every number comes from the scene file; the page only draws and converts units. ======== */
let A_ready = false, A_roads = null, A_wind = null, A_freeze = [], A_temp = null, A_tags = [], A_roadTags = [], sliceDir = "we";
const TF = (b) => b / 2 - 80;                                       // temperature byte -> °C (scene temp_formula)
const DBZ = (b) => (b ? b / 2 - 10 : null);                         // radar byte -> dBZ (scene radar_formula)
const MPH = 2.23694, IN = 1 / 25.4;
function u16(s) { const u = b64(s); return new Uint16Array(u.buffer, u.byteOffset, u.length / 2); }
function ex_(fi) {
  const F = S.frames[fi];
  if (!F.x) { const w = b64(F.wind.b64);
    F.x = { freeze: u16(F.freeze_m_b64), depth: u16(F.snow_depth_mm_b64), fall: u16(F.snowfall_mm_b64), ltng: u16(F.lightning_b64),
      wind: new Int8Array(w.buffer, w.byteOffset, w.length), tsl: b64(F.tslice_b64), dbz: b64(F.dbz_b64) }; }
  return F.x;
}
function nearestLevel(H, h) { let k = 0, best = 1e9; for (let j = 0; j < H.length; j++) { const e = Math.abs(H[j] - h); if (e < best) { best = e; k = j; } } return best > 900 ? -1 : k; }

/* radar: the model's simulated reflectivity in a second 3D texture, drawn by the cloud shader in radar colours */
function radarTex(fi) {
  if (radarCache[fi]) return radarCache[fi];
  const F = native(fi), x = ex_(fi), H = F.level_height_m, nx = S.nx, ny = S.ny, nl = H.length, g = new Uint8Array(nx * ny * nl);
  for (let i = 0; i < F.vidx.length; i++) g[F.vidx[i]] = x.dbz[i];
  const d = new Uint8Array(nx * ny * NZ * 4);
  for (let z = 0; z < NZ; z++) {
    const h = (z + 0.5) / NZ * ZTOP, k = nearestLevel(H, h); if (k < 0) continue;
    for (let r = 0; r < ny; r++) for (let c = 0; c < nx; c++) {
      if (S.terrain[r * nx + c] > h) continue;
      d[((z * ny + r) * nx + c) * 4] = g[(k * ny + r) * nx + c];
    }
  }
  const t = new THREE.DataTexture3D(d, nx, ny, NZ); t.format = THREE.RGBAFormat; t.type = THREE.UnsignedByteType;
  t.minFilter = t.magFilter = THREE.LinearFilter; t.unpackAlignment = 1; t.needsUpdate = true;
  return (radarCache[fi] = t);
}

/* rain/snow line: the model's 0 °C height as a glassy sheet, shown only where it sits above the ground */
const FZ_VS = `attribute float a; uniform float ex; varying float vA; varying vec3 vN; varying vec3 vP;
void main(){ vA = a; vec3 p = vec3(position.x, position.y*ex, position.z); vec4 w = modelMatrix*vec4(p,1.0); vP = w.xyz;
  gl_Position = projectionMatrix*viewMatrix*w; }`;
const FZ_FS = `uniform float opacity, time; varying float vA; varying vec3 vP;
void main(){ float rip = 0.5 + 0.5*sin(vP.x*0.9 + vP.z*0.7 + time*1.4);
  float edge = 1.0 - smoothstep(0.0, max(fwidth(vA), 1e-3)*1.6, abs(vA - 0.5));   // where the 0 °C level meets the ground
  float a = (smoothstep(0.3, 0.7, vA)*(0.20 + 0.10*rip) + edge*0.95)*opacity;
  if (a < 0.01) discard; gl_FragColor = vec4(mix(mix(vec3(0.35,0.80,1.0), vec3(0.85,1.0,1.0), rip*0.4), vec3(1.0), edge), a); }`;
function freezeMesh(fi) {
  if (A_freeze[fi]) return A_freeze[fi];
  const x = ex_(fi), nx = S.nx, ny = S.ny, pos = [], al = [], idx = [];
  for (let r = 0; r < ny; r++) for (let c = 0; c < nx; c++) {
    const f = x.freeze[r * nx + c], g = S.terrain[r * nx + c], [px, pz] = cellXZ(c, r);
    const above = f > g + 30;
    pos.push(px, (above ? f : g) / 1000 + 0.01, pz); al.push(above ? 1 : 0);
  }
  for (let r = 0; r < ny - 1; r++) for (let c = 0; c < nx - 1; c++) { const a = r * nx + c, b = a + 1, d = a + nx, e = d + 1; idx.push(a, d, b, b, d, e); }
  const g = new THREE.BufferGeometry(); g.setIndex(idx);
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("a", new THREE.Float32BufferAttribute(al, 1));
  const m = new THREE.Mesh(g, new THREE.ShaderMaterial({ vertexShader: FZ_VS, fragmentShader: FZ_FS, transparent: true, depthWrite: false, side: THREE.DoubleSide, extensions: { derivatives: true },
    uniforms: { ex: { value: EXD }, opacity: { value: 0 }, time: { value: 0 } } }));
  m.renderOrder = 3; m.visible = false; over.add(m);
  return (A_freeze[fi] = m);
}

let A_rings = [];
function spotRings(fi) {
  if (A_rings[fi] !== undefined) return A_rings[fi];
  const col = (S.frames[fi] || {}).column, fz = col && col.why ? col.why.freezing_m || [] : [];
  if (!fz.length) return (A_rings[fi] = null);
  const [hc, hr] = homeCell().map(Math.round), g0 = S.terrain[hr * S.nx + hc] + 2, [px, pz] = cellXZ(hc, hr);
  const grp = new THREE.Group();
  fz.forEach((z) => {
    const ring = new THREE.Mesh(new THREE.RingGeometry(CELL * 0.9, CELL * 1.35, 40),
      new THREE.MeshBasicMaterial({ color: 0xbff4ff, transparent: true, opacity: 0.95, side: THREE.DoubleSide, depthTest: false }));
    ring.rotation.x = -Math.PI / 2; ring.position.set(px, (g0 + z) / 1000, pz); ring.userData.h = (g0 + z) / 1000; grp.add(ring);
  });
  grp.renderOrder = 6; grp.visible = false; over.add(grp);
  return (A_rings[fi] = grp);
}

/* temperature: a vertical slice through the middle, coloured by the model's temperature, with the 0 °C line bright */
const TS_VS = `attribute float tc; uniform float ex; varying float vT;
void main(){ vT = tc; gl_Position = projectionMatrix*modelViewMatrix*vec4(position.x, position.y*ex, position.z, 1.0); }`;
const TS_FS = `uniform float opacity; varying float vT;
vec3 ramp(float t){
  if (t < -40.0) return vec3(0.45,0.25,0.70);
  if (t < -20.0) return mix(vec3(0.45,0.25,0.70), vec3(0.20,0.45,0.95), (t+40.0)/20.0);
  if (t < -5.0) return mix(vec3(0.20,0.45,0.95), vec3(0.55,0.85,1.0), (t+20.0)/15.0);
  if (t < 0.0) return mix(vec3(0.55,0.85,1.0), vec3(0.92,0.97,1.0), (t+5.0)/5.0);
  if (t < 5.0) return mix(vec3(1.0,0.85,0.55), vec3(1.0,0.55,0.25), t/5.0);
  return mix(vec3(1.0,0.55,0.25), vec3(0.85,0.15,0.15), clamp((t-5.0)/15.0,0.0,1.0)); }
void main(){
  float t = vT, w = max(fwidth(t), 1e-3);
  vec3 c = ramp(t);
  float iso = 1.0 - smoothstep(0.5, 1.5, abs(fract(t/10.0 + 0.5) - 0.5)*10.0/w);
  float zero = 1.0 - smoothstep(1.0, 2.5, abs(t)/w);
  c = mix(c, c*0.6, iso*0.8); c = mix(c, vec3(1.0,1.0,0.35), zero);
  gl_FragColor = vec4(c, opacity*(0.85 + 0.15*zero)); }`;
function tempMesh(fi, dir) {   // vertices sit on the model's own levels; colours blend between them
  const key = "m" + dir, F = S.frames[fi]; if (F[key]) return F[key];
  const x = ex_(fi), H = F.level_height_m, nl = H.length, n = dir === "we" ? S.nx : S.ny, off = dir === "we" ? 0 : nl * S.nx;
  const pos = [], tc = [], idx = [];
  for (let k = 0; k < nl; k++) for (let i = 0; i < n; i++) {
    const a = (i - (n - 1) / 2) * CELL;
    if (dir === "we") pos.push(a, H[k] / 1000, 0); else pos.push(0, H[k] / 1000, -a);
    tc.push(TF(x.tsl[off + k * n + i]));
  }
  for (let k = 0; k < nl - 1; k++) for (let i = 0; i < n - 1; i++) { const a = k * n + i, b = a + 1, c = a + n, d = c + 1; idx.push(a, b, c, c, b, d); }
  const g = new THREE.BufferGeometry(); g.setIndex(idx);
  g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("tc", new THREE.Float32BufferAttribute(tc, 1));
  const m = new THREE.Mesh(g, new THREE.ShaderMaterial({ vertexShader: TS_VS, fragmentShader: TS_FS, transparent: true, side: THREE.DoubleSide, depthWrite: false,
    extensions: { derivatives: true }, uniforms: { ex: { value: EXD }, opacity: { value: 0 } } }));
  m.renderOrder = 4; m.visible = false; m.frustumCulled = false; A_temp.add(m);
  return (F[key] = m);
}
/* wind: glowing streaks carried by the model's wind at four heights, much faster than real so you can see the flow */
const WIND_HPA = [850, 700, 500, 300];
const W_VS = `attribute vec3 h; attribute vec3 tl; attribute vec4 col; uniform float aspect, resH; varying vec4 vC; varying vec2 vUv;
void main(){
  vec4 c0 = projectionMatrix*modelViewMatrix*vec4(h,1.0), c1 = projectionMatrix*modelViewMatrix*vec4(tl,1.0);
  vec2 s0 = c0.xy/c0.w, s1 = c1.xy/c1.w; vec2 d = (s1 - s0)*vec2(aspect,1.0); float L = length(d);
  vec2 dir = L > 1e-5 ? d/L : vec2(0.0,1.0); vec2 nrm = vec2(-dir.y, dir.x);
  float w = 2.4/resH; vec2 off = nrm*position.x*w + dir*position.y*max(L, w); off.x /= aspect;
  gl_Position = vec4(c0.xy + off*c0.w, c0.z, c0.w); vC = col; vUv = position.xy; }`;
const W_FS = `varying vec4 vC; varying vec2 vUv;
void main(){ float a = exp(-vUv.x*vUv.x*3.0)*(1.0 - vUv.y)*vC.a; if (a < 0.01) discard; gl_FragColor = vec4(vC.rgb, a); }`;
function speedCol(v) {   // m/s
  const st = [[0, [0.75, 0.85, 1.0]], [10, [0.45, 0.9, 1.0]], [25, [0.55, 1.0, 0.55]], [40, [1.0, 0.85, 0.3]], [55, [1.0, 0.45, 0.35]], [70, [1.0, 0.35, 0.9]]];
  for (let i = 1; i < st.length; i++) if (v < st[i][0]) { const t = (v - st[i - 1][0]) / (st[i][0] - st[i - 1][0]); return st[i - 1][1].map((a, j) => a + (st[i][1][j] - a) * t); }
  return st.at(-1)[1];
}
function buildWind() {
  const N = matchMedia("(max-width: 700px)").matches ? 1300 : 2400;
  const g = QUAD.clone(); g.instanceCount = N;
  const H = new Float32Array(N * 3), TL = new Float32Array(N * 3), C = new Float32Array(N * 4);
  g.setAttribute("h", new THREE.InstancedBufferAttribute(H, 3)); g.setAttribute("tl", new THREE.InstancedBufferAttribute(TL, 3)); g.setAttribute("col", new THREE.InstancedBufferAttribute(C, 4));
  const m = new THREE.Mesh(g, new THREE.ShaderMaterial({ vertexShader: W_VS, fragmentShader: W_FS, transparent: true, depthWrite: false, side: THREE.DoubleSide,
    uniforms: { aspect: { value: 1 }, resH: { value: 600 } } }));
  m.frustumCulled = false; m.renderOrder = 5; m.visible = false;
  const P = { N, x: new Float32Array(N), z: new Float32Array(N), li: new Uint8Array(N), age: new Float32Array(N), life: new Float32Array(N), H, TL, C };
  m.userData = P; over.add(m);
  for (let i = 0; i < N; i++) spawn(P, i, true);
  return m;
}
function windLevels() { const F = S.frames[cur]; return WIND_HPA.map((p) => F.wind.levels.indexOf(S.levels_hpa.indexOf(p))).filter((i) => i >= 0); }
function spawn(P, i, first) {
  const half = (S.nx - 1) / 2 * CELL, L = windLevels();
  P.x[i] = (Math.random() * 2 - 1) * half; P.z[i] = (Math.random() * 2 - 1) * half; P.li[i] = L[Math.floor(Math.random() * L.length)];
  P.life[i] = 3 + Math.random() * 4; P.age[i] = first ? Math.random() * P.life[i] : 0;
}
function windAt(F, li, x, z) {
  const W = F.wind, c = Math.round((x / CELL + (S.nx - 1) / 2) / W.step), r = Math.round((-z / CELL + (S.ny - 1) / 2) / W.step);
  if (c < 0 || r < 0 || c >= W.nx || r >= W.ny) return null;
  const o = ((li * W.ny + r) * W.nx + c) * 2, w = ex_(cur).wind; return [w[o], w[o + 1], r * W.step, c * W.step];
}
function stepWind(dt) {
  const P = A_wind.userData, F = S.frames[cur], KW = 0.8 / HS, half = (S.nx - 1) / 2 * CELL;
  for (let i = 0; i < P.N; i++) {
    P.age[i] += dt;
    let w = windAt(F, P.li[i], P.x[i], P.z[i]);
    const k = F.wind.levels[P.li[i]], hgt = F.level_height_m[k];
    if (!w || P.age[i] > P.life[i] || Math.abs(P.x[i]) > half || Math.abs(P.z[i]) > half || S.terrain[w[2] * S.nx + w[3]] > hgt) { spawn(P, i, false); w = windAt(F, P.li[i], P.x[i], P.z[i]); if (!w) continue; }
    P.x[i] += w[0] * KW * dt; P.z[i] -= w[1] * KW * dt;
    const y = F.level_height_m[F.wind.levels[P.li[i]]] / 1000 * EXD, sp = Math.hypot(w[0], w[1]);
    const tail = 0.12 + Math.min(0.5, sp * 0.012);
    P.H[i * 3] = P.x[i]; P.H[i * 3 + 1] = y; P.H[i * 3 + 2] = P.z[i];
    P.TL[i * 3] = P.x[i] - w[0] * KW * tail; P.TL[i * 3 + 1] = y; P.TL[i * 3 + 2] = P.z[i] + w[1] * KW * tail;
    const a = Math.min(1, P.age[i] / 0.6, (P.life[i] - P.age[i]) / 0.8), col = speedCol(sp);
    P.C[i * 4] = col[0]; P.C[i * 4 + 1] = col[1]; P.C[i * 4 + 2] = col[2]; P.C[i * 4 + 3] = Math.max(0, a) * 0.9;
  }
  const g = A_wind.geometry; g.attributes.h.needsUpdate = g.attributes.tl.needsUpdate = g.attributes.col.needsUpdate = true;
}

/* snow on the ground: the model's snow depth paints the hills; bare ground shows through where there is none */
const BARE = new THREE.Color(0x6f6450), SNOWC = new THREE.Color(0xf4f7fb), FOREST = new THREE.Color(0x2f3b33), ROCK = new THREE.Color(0x6b6f74);
function paintSnow() {
  const { mesh, TV, base } = terrain.userData, col = mesh.geometry.attributes.color;
  if (!on.snow) { col.array.set(base); col.needsUpdate = true; return; }
  const x = ex_(cur), k = new THREE.Color();
  for (let r = 0; r < TV.Hh; r++) for (let c = 0; c < TV.W; c++) {
    const i = r * TV.W + c, o = TV.off || 0, cf = Math.max(0, Math.min(S.nx - 1, c / TV.SUB - o)), rf = Math.max(0, Math.min(S.ny - 1, r / TV.SUB - o)), c0 = Math.min(S.nx - 2, Math.floor(cf)), r0 = Math.min(S.ny - 2, Math.floor(rf)), u = cf - c0, v = rf - r0;
    const D = (cc, rr) => x.depth[rr * S.nx + cc];   // blended between the model's cells for the picture only
    const dm = ((D(c0, r0) * (1 - u) + D(c0 + 1, r0) * u) * (1 - v) + (D(c0, r0 + 1) * (1 - u) + D(c0 + 1, r0 + 1) * u) * v) / 1000, cover = Math.min(1, dm / 0.08);
    if (TV.land) k.fromArray(base, i * 3).lerp(SNOWC, TV.sea[i] > 0.5 ? 0 : cover * (1 - 0.4 * TV.trees[i]));      // snow lies on land, thinner under trees
    else k.copy(BARE).lerp(SNOWC, cover).lerp(FOREST, TV.trees[i] * (0.55 + 0.25 * (1 - cover))).lerp(ROCK, TV.rock[i]);
    col.array[i * 3] = k.r; col.array[i * 3 + 1] = k.g; col.array[i * 3 + 2] = k.b;
  }
  col.needsUpdate = true;
}

/* towns, peaks and roads */
function buildRoads() {
  const grp = new THREE.Group(), w = HS > 1 ? 0.9 : 0.45, mat = new THREE.MeshBasicMaterial({ color: 0xf2c14e, polygonOffset: true, polygonOffsetFactor: -2, side: THREE.DoubleSide, fog: true });
  const best = {};
  (S.roads || []).forEach((rd) => {
    const P = rd.pts.map(([c, r]) => { const [x, z] = cellXZ(c, r); return [x, groundAt(c, r) / 1000 + 0.035, z]; });
    const v = [], ix = [];
    for (let i = 0; i < P.length; i++) {
      const a = P[Math.max(0, i - 1)], b = P[Math.min(P.length - 1, i + 1)], dx = b[0] - a[0], dz = b[2] - a[2], L = Math.hypot(dx, dz) || 1;
      const nx_ = -dz / L * w / 2, nz_ = dx / L * w / 2;
      v.push(P[i][0] + nx_, P[i][1], P[i][2] + nz_, P[i][0] - nx_, P[i][1], P[i][2] - nz_);
      if (i) ix.push(2 * i - 2, 2 * i - 1, 2 * i, 2 * i, 2 * i - 1, 2 * i + 1);
    }
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(v, 3)); g.setIndex(ix);
    grp.add(new THREE.Mesh(g, mat));
    if (!best[rd.name] || rd.pts.length > best[rd.name].pts.length) best[rd.name] = rd;
  });
  grp.userData.labels = Object.values(best).filter((rd) => rd.pts.length > 6).map((rd) => { const [c, r] = rd.pts[rd.pts.length >> 1]; return { name: rd.name, c, r }; });
  return grp;
}
function buildTags() {
  const box = $("tags"); box.replaceChildren();
  const mk = (cls, text, c, r, lift, pri) => { const e = document.createElement("div"); e.className = "tag " + cls; e.textContent = text; e.style.display = "none"; box.appendChild(e); return { e, c, r, lift, pri }; };
  const t = (S.places || []).map((p) => {
    const label = p.kind === "peak" ? `${p.name} · ${Math.round(p.h_m * 3.28084).toLocaleString()} ft` : p.name;
    const pri = p.kind === "home" ? 0 : p.kind === "peak" ? 1 : p.kind === "city" ? 1 + p.rank / 10 : 2;
    return mk(p.kind, label, p.c, p.r, 0.25, pri);
  });
  const rl = (A_roads ? A_roads.userData.labels : []).map((l) => mk("road", l.name, l.c, l.r, 0.3, 3));
  return t.concat(rl).sort((a, b) => a.pri - b.pri);
}
const _v = new THREE.Vector3();
function placeTags() {
  const st = $("stage"), W = st.clientWidth, H = st.clientHeight, taken = [];
  A_tags.forEach((t) => {
    if (!on.places) { t.e.style.display = "none"; return; }
    const [x, z] = cellXZ(t.c, t.r); _v.set(x, (groundAt(t.c, t.r) / 1000) * EXD + t.lift, z).project(camera);
    if (_v.z > 1 || Math.abs(_v.x) > 1.05 || Math.abs(_v.y) > 1.05) { t.e.style.display = "none"; return; }
    const px = (_v.x + 1) / 2 * W, py = (1 - _v.y) / 2 * H, w = t.e.textContent.length * 7 + 10, h = 18;
    const r = [px - w / 2, py - h, px + w / 2, py];
    if (taken.some((q) => r[0] < q[2] && r[2] > q[0] && r[1] < q[3] && r[3] > q[1])) { t.e.style.display = "none"; return; }
    taken.push(r); t.e.style.display = "block"; t.e.style.left = px + "px"; t.e.style.top = py + "px";
  });
}

/* lightning: flashes inside the cloud where the model has lightning (none tonight) */
let flashT = 0, flashNext = 1;
function stepLightning(dt, t) {
  const u = vol.material.uniforms.flash.value;
  u.w = Math.max(0, u.w - dt * 5);
  if (!on.ltng || S.frames[cur].lightning_max <= 0) return;
  flashT += dt; if (flashT < flashNext) return;
  flashT = 0; flashNext = 0.3 + Math.random() * 1.6;
  const x = ex_(cur).ltng, cells = []; for (let i = 0; i < x.length; i++) if (x[i] > 0) cells.push(i);
  if (!cells.length) return;
  const i = cells[Math.floor(Math.random() * cells.length)], [px, pz] = cellXZ(i % S.nx, Math.floor(i / S.nx));
  u.set(px, 5 * EXD, pz, 0.6 + Math.min(1, x[i] / 100));
}

/* one place to build, switch and update them */
function buildAddons() {
  A_ready = false; A_freeze = []; A_rings.forEach((g) => g && over.remove(g)); A_rings = [];
  if (A_roads) scene.remove(A_roads);
  A_roads = buildRoads(); scene.add(A_roads);
  A_wind = buildWind(); A_temp = new THREE.Group(); over.add(A_temp); A_tags = buildTags();
  S.frames.forEach((F) => { delete F.mwe; delete F.msn; });
  const anyL = S.frames.some((F) => F.lightning_max > 0), b = $$("addons", 'button[data-k="ltng"]')[0];
  b.disabled = !anyL; b.title = anyL ? "" : "HRRR has no lightning anywhere in this area tonight";
  if (!anyL) on.ltng = false;
  A_ready = true;
}
function applyAddons() {
  $$("addons", "button").forEach((b) => b.setAttribute("aria-pressed", String(!!on[b.dataset.k])));
  const u = vol.material.uniforms;
  u.radarOn.value = on.radar ? 1 : 0;
  u.cloudFade.value = on.radar ? 0.12 : on.temp ? 0.55 : 1;
  A_wind.visible = on.wind; A_temp.visible = on.temp; A_roads.visible = on.places;
  paintSnow(); onHour();
}
function onHour() {
  const u = vol.material.uniforms;
  if (on.radar) { u.RA.value = radarTex(from); u.RB.value = radarTex(cur); }
  else if (!u.RA.value) { u.RA.value = u.RB.value = radarTex(0); }
  A_temp.children.forEach((m) => (m.visible = false));
  if (on.temp) { tempMesh(cur, sliceDir).visible = true; tempMesh(from, sliceDir).visible = true; }
  A_freeze.forEach((m) => m && (m.visible = false));
  A_rings.forEach((g) => g && (g.visible = false));
  if (on.freeze) { freezeMesh(cur).visible = true; freezeMesh(from).visible = true; const rg = spotRings(cur); if (rg) rg.visible = true; }
  if (on.snow) paintSnow();
  legend();
}
function updateAddons(dt, t) {
  if (!A_ready) return;
  const k = fade * fade * (3 - 2 * fade);
  if (on.wind) { stepWind(STILL ? 0.016 : dt); A_wind.material.uniforms.aspect.value = camera.aspect; A_wind.material.uniforms.resH.value = renderer.domElement.height; }
  if (on.temp) A_temp.children.forEach((m) => { if (!m.visible) return; m.material.uniforms.ex.value = EXD;
    m.material.uniforms.opacity.value = 0.9 * (m === tempMesh(cur, sliceDir) ? k : 1 - k); });
  A_rings.forEach((g) => g && g.visible && g.children.forEach((o) => { o.position.y = o.userData.h * EXD; }));
  A_freeze.forEach((m, i) => { if (!m || !m.visible) return; const uu = m.material.uniforms;
    uu.ex.value = EXD; uu.time.value = t; uu.opacity.value = i === cur ? k : i === from ? 1 - k : 0; });
  stepLightning(dt, t);
  placeTags();
}
function legend() {
  const out = [], F = S.frames[cur], x = ex_(cur), [hc, hr] = homeCell().map(Math.round), hi = hr * S.nx + hc;
  const home = S.place.name;
  const ramp = (stops) => { const s = el("span.ramp"); s.style.background = `linear-gradient(90deg,${stops})`; return s; };
  const row = (...k) => el("div.row", ...k), txt = (...k) => el("div.txt", ...k);
  if (on.wind) {
    const at = windLevels().map((li) => { const w = windAt(F, li, ...cellXZ(hc, hr)); if (!w) return "";
      const sp = Math.hypot(w[0], w[1]) * MPH, dir = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(((Math.atan2(-w[0], -w[1]) * 180 / Math.PI) + 360) % 360 / 45) % 8];
      const ft = Math.round(F.level_height_m[F.wind.levels[li]] * 3.28084 / 1000) * 1000; return `${ft.toLocaleString()} ft: ${Math.round(sp)} mph from the ${dir}`; }).filter(Boolean);
    out.push(row(el("b", "Wind"), ramp("#bfd9ff,#73e6ff 15%,#8cff8c 35%,#ffd94d 57%,#ff7359 78%,#ff59e6"), el("span", "calm → 150 mph")),
      txt(`Over ${home}: ${at.join(" · ")}. Streaks move about ${Math.round(800 / HS)} times faster than the real wind.`));
  }
  if (on.freeze) {
    let n = 0, m = 0; for (let i = 0; i < x.freeze.length; i++) if (x.freeze[i] > S.terrain[i] + 30) { n++; m = Math.max(m, x.freeze[i]); }
    const share = Math.round(100 * n / x.freeze.length), fz = x.freeze[hi], gr = S.terrain[hi];
    out.push(txt(el("b", "Rain/snow line"), `: The glassy sheet is HRRR's lowest 0 °C (32 °F) level; where it's gone, it's below freezing all the way down. The air can cross 32 °F more than once (a warm layer aloft): the bright rings over ${home} mark every crossing in the spot's own column (wet-bulb), ${(() => { const c = (S.frames[cur] || {}).column, z = c && c.why ? c.why.freezing_m || [] : []; return z.length ? z.length + " this hour, at " + z.map((v) => Math.round(v * 3.28084 / 100) * 100).map((v) => v.toLocaleString() + " ft").join(", ") + " above the ground" : "none this hour"; })()}. This hour it's above the ground over ${n && !share ? "less than 1" : share}% of the area${n ? `, up to ${Math.round(m * 3.28084).toLocaleString()} ft` : ""}. Over ${home}: ${fz > gr + 30 ? `${Math.round(fz * 3.28084).toLocaleString()} ft, above the ground` : "below freezing to the ground"}.`));
  }
  if (on.radar) {
    const chk = (S.radar_check || []).find((c) => c.fh === F.fh) || {};
    out.push(row(el("b", "Radar"), ramp("#8cbff2 0%,#4080f2 15%,#26cc59 30%,#0d8c26 45%,#fae61a 60%,#ff9a0d 70%,#ff3319 80%,#bf000d 90%,#d91ad9"), el("span", "light → heavy (10 to 55+ dBZ)")),
      txt(`Simulated from the model's own snow, rain and graupel, lined up with HRRR's own radar (shifted ${S.radar_offset_db} dB). This hour, ${chk.same_echo_share != null ? Math.round(chk.same_echo_share * 100) + "% of the columns with an echo agree with HRRR's radar on where it is" : "no echo to compare"}.`));
  }
  if (on.temp) {
    const n = sliceDir === "we" ? S.nx : S.ny, off = sliceDir === "we" ? 0 : S.levels_hpa.length * S.nx; let lo = 99, hiT = -99;
    for (let i = 0; i < S.levels_hpa.length * n; i++) { const v = TF(x.tsl[off + i]); lo = Math.min(lo, v); hiT = Math.max(hiT, v); }
    const f = (c) => `${Math.round(c * 9 / 5 + 32)} °F`;
    const bw = el("button.lk", "west–east"), bn = el("button.lk", "south–north");
    bw.onclick = () => { sliceDir = "we"; onHour(); }; bn.onclick = () => { sliceDir = "sn"; onHour(); };
    out.push(row(el("b", "Temperature"), ramp("#7340b3,#3373f2 25%,#8cd9ff 42%,#ebf7ff 50%,#ffd98c 52%,#ff8c40 65%,#d92626"), el("span", `${f(-40)} → ${f(15)}`)),
      txt("A slice through the middle of the area, ", bw, " or ", bn, `. Thin lines every 10 °C; the bright yellow line is 0 °C (32 °F). This hour the slice runs from ${f(lo)} to ${f(hiT)}${hiT > 0 ? ": the warm part above freezing is where snow would melt" : ""}.`));
  }
  if (on.snow) {
    const d = x.depth[hi] / 1000, nw = Math.max(0, (x.fall[hi] - ex_(0).fall[hi]) / 1000);
    out.push(txt(el("b", "Snow on the ground"), `: White where the model has snow on the ground, brown where it's bare. ${home}: ${(d * 1000 * IN).toFixed(1)} in on the ground, ${(nw * 1000 * IN).toFixed(1)} in of new snow since ${fmt(S.frames[0].valid_utc, { weekday: "short", hour: "numeric" })}.`));
  }
  if (on.places && S.places_source) out.push(txt(el("b", "Towns and roads"), `: Towns, peaks, Interstates and US highways (${S.places_source}).`));
  if (!S.frames.some((G) => G.lightning_max > 0)) out.push(txt("Lightning: none in this scene. HRRR has no lightning anywhere in the area, so the switch is off; it flashes inside the cloud on storms that have it."));
  $("legend").replaceChildren(...out);
}

/* -------- motion: eased orbit, gentle drift, fades between real hours -------- */
let quality = 96, fpsT = 0, fpsN = 0;
let STILL = false;
function loop() {
  if (dead) return;
  if (!STILL) raf = requestAnimationFrame(loop);
  const dt = STILL ? 0 : Math.min(clock.getDelta(), 0.1), t = STILL ? 3 : clock.elapsedTime;
  const st = $("stage"), w = st.clientWidth, h = st.clientHeight;
  if (renderer.domElement.width !== Math.round(w * renderer.getPixelRatio()) || renderer.domElement.height !== Math.round(h * renderer.getPixelRatio())) {
    renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); }
  orbit.idle += dt; if (orbit.idle > 5 && !dragging) orbit.ty += dt * 0.035 * Math.min(1, (orbit.idle - 5) / 3);
  if (!dragging && !STILL) { orbit.ty += orbit.vy * dt; orbit.tp = Math.max(0.08, Math.min(1.45, orbit.tp + orbit.vp * dt));
    const damp = Math.exp(-dt * 3.2); orbit.vy *= damp; orbit.vp *= damp; }
  const k = STILL ? 1 : 1 - Math.exp(-dt * 4.5);
  orbit.yaw += (orbit.ty - orbit.yaw) * k; orbit.pitch += (orbit.tp - orbit.pitch) * k; orbit.dist += (orbit.td - orbit.dist) * k;
  const cy = Math.sin(orbit.pitch) * orbit.dist, cr = Math.cos(orbit.pitch) * orbit.dist;
  camera.position.set(cr * Math.sin(orbit.yaw), cy + 8, cr * Math.cos(orbit.yaw)); lookY += ((view === "layers" ? 5.2 : 3.2) - lookY) * k; camera.lookAt(0, lookY * EXD, 0);   // high enough that cloud near 12 km stays in the frame
  if (playing && t - lastStep > 2.6) { lastStep = t; show(cur + 1 >= S.frames.length ? 0 : cur + 1, true); }
  if (fade < 1) { fade = Math.min(1, fade + dt / 1.5); vol.material.uniforms.mixAB.value = fade * fade * (3 - 2 * fade); if (fade >= 1) fadeNote(); }
  precip.forEach((p, i) => { if (!p) return;
    const target = p.userData.hide ? 0 : i === cur ? fade : i === from ? 1 - fade : 0;
    const pu = p.material.uniforms; pu.aspect.value = camera.aspect; pu.resH.value = renderer.domElement.height;
    pu.opacity.value = target * target * (3 - 2 * target); pu.time.value = t; p.material.uniforms.cutOn.value = cut ? 1 : 0; p.visible = target > 0.01; });
  const u = vol.material.uniforms; u.time.value = t; u.cutOn.value = cut ? 1 : 0; u.steps.value = quality;
  pin.getObjectByName("head").scale.setScalar(1 + 0.08 * Math.sin(t * 2.4));
  planes.children.forEach((o) => { if (o.userData.label) o.quaternion.copy(camera.quaternion); });
  const bw = renderer.domElement.width, bh = renderer.domElement.height, vw = Math.max(64, Math.round(bw * volScale)), vh = Math.max(64, Math.round(bh * volScale));
  if (rt.width !== vw || rt.height !== vh) rt.setSize(vw, vh);
  renderer.setRenderTarget(rt); renderer.setClearColor(0x000000, 0); renderer.clear(); renderer.render(volScene, camera);
  renderer.setRenderTarget(null); renderer.autoClear = true; renderer.render(scene, camera);
  renderer.autoClear = false; renderer.render(compScene, compCam);
  updateAddons(dt, t); renderer.render(over, camera); renderer.autoClear = true;
  fpsN++; fpsT += dt;
  if (opts.speed) speedTick(dt);
  if (fpsT > 2 && t < 14) { const fps = fpsN / fpsT; fpsN = 0; fpsT = 0;   // keep it smooth: trade detail for frame rate
    if (fps < 26 && volScale > 0.4) volScale -= 0.1; else if (fps < 26 && quality > 48) quality -= 16;
    else if (fps < 26 && renderer.getPixelRatio() > 1) renderer.setPixelRatio(Math.max(1, renderer.getPixelRatio() - 0.25));
    else if (fps > 50 && volScale < 0.9) volScale += 0.1; else if (fps > 50 && quality < 128) quality += 16; }
}
// The preview's speed check (V1 "done when": 30+ fps on a phone, 60 on a laptop, first picture under 3 s)
// After 20 s it hands the numbers to the page (opts.onSpeed), which saves them, so nobody has to read them off the screen.
let spN = 0, spT = 0, firstMs = null, spWin = [], spSent = false;
function speedTick(dt) {
  const sp = $("speed");
  if (firstMs === null) { firstMs = performance.now() - opts.t0; sp.hidden = false; }
  spN++; spT += dt;
  if (spT >= 2) {
    const fps = Math.round(spN / spT); spWin.push(fps);
    sp.textContent = `Speed check: ${fps} frames a second · first picture in ${(firstMs / 1000).toFixed(1)} s` + (spSent ? " · saved" : "");
    spN = 0; spT = 0;
    if (!spSent && spWin.length >= 10 && opts.onSpeed) {
      spSent = true; const w = spWin.slice().sort((a, b) => a - b);
      try { opts.onSpeed({ fps_median: w[w.length >> 1], fps_low: w[0], fps_high: w[w.length - 1], first_picture_s: +(firstMs / 1000).toFixed(2),
        width_px: innerWidth, height_px: innerHeight, pixel_ratio: devicePixelRatio, quality, vol_scale: +volScale.toFixed(2) }); } catch (e) { /* the line still shows */ }
    }
  }
}
let lookY = 3.2, dragging = false, touched = false;      // touched: the person picked an hour (or pressed Play), so the page leaves it alone
function controls() {
  const st = $("stage"); let last = null, pinch = null;
  const pts = new Map();
  st.addEventListener("pointerdown", (e) => { st.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]); dragging = true; orbit.idle = 0; orbit.vy = orbit.vp = 0; last = [e.clientX, e.clientY, performance.now()]; });
  st.addEventListener("pointermove", (e) => {
    if (!pts.has(e.pointerId)) return; pts.set(e.pointerId, [e.clientX, e.clientY]); orbit.idle = 0;
    if (pts.size === 2) { const [a, b] = [...pts.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]);
      if (pinch) orbit.td = Math.max(60, Math.min(520, orbit.td * pinch / d)); pinch = d; return; }
    if (!last) return;
    const now = performance.now(), dtm = Math.max(8, now - (last[2] || now - 16)) / 1000;
    const dy = -(e.clientX - last[0]) * 0.006, dp = (e.clientY - last[1]) * 0.005;
    orbit.ty += dy; orbit.tp = Math.max(0.08, Math.min(1.45, orbit.tp + dp));
    orbit.vy = orbit.vy * 0.6 + 0.4 * dy / dtm; orbit.vp = orbit.vp * 0.6 + 0.4 * dp / dtm; last = [e.clientX, e.clientY, now];
  });
  const up = (e) => { pts.delete(e.pointerId); if (pts.size < 2) pinch = null; if (!pts.size) { dragging = false; if (last && performance.now() - last[2] > 80) orbit.vy = orbit.vp = 0; last = null; } else last = [...pts.values()][0]; };
  st.addEventListener("pointerup", up); st.addEventListener("pointercancel", up);
  st.addEventListener("wheel", (e) => { e.preventDefault(); orbit.idle = 0; orbit.td = Math.max(60, Math.min(520, orbit.td * Math.exp(e.deltaY * 0.001))); }, { passive: false });
  // stopping Play or stepping by hand snaps to the exact model hour (no blend left on screen)
  const stop = () => { touched = true; playing = false; $("play").textContent = "▶"; $("play").setAttribute("aria-label", "Play"); };
  $("prev").onclick = () => { stop(); show(cur - 1); };
  $("next").onclick = () => { stop(); show(cur + 1); };
  $("play").onclick = () => { if (playing) { stop(); show(cur); return; }
    touched = true; playing = true; $("play").textContent = "❚❚"; $("play").setAttribute("aria-label", "Pause"); lastStep = clock.elapsedTime - 1.0; };
  $("hour").oninput = () => { stop(); show(+$("hour").value); };
  $$("tabs", "button").forEach((b) => b.onclick = () => setView(b.dataset.v));
  $$("area", "button").forEach((b) => b.onclick = () => setArea(b.dataset.a));
  $$("addons", "button").forEach((b) => b.onclick = () => { on[b.dataset.k] = !on[b.dataset.k]; applyAddons(); });
  $("cut").onclick = () => { cut = !cut; $("cut").setAttribute("aria-pressed", String(cut)); };
  const onKey = (e) => { if (/^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "") && document.activeElement.type !== "range") return;
    if (e.key === "ArrowRight") $("next").click(); if (e.key === "ArrowLeft") $("prev").click(); };
  addEventListener("keydown", onKey); cleanup.push(() => removeEventListener("keydown", onKey));
}

function prepScene(X) {
  if (!X.terrain) { const u = b64(X.terrain_m_b64); X.terrain = new Int16Array(u.buffer, u.byteOffset, u.length / 2); }
  return X;
}
function srcLine() {
  const km = Math.round(S.nx * S.dx_m / 1000);
  const mi = Math.round(km * 0.621371), cellMi = Math.round(3 * 0.621371 * 10) / 10;
  const size = S.dx_m > 3000 ? `about ${mi} miles across around ${S.place.name} (every ${S.dx_m / 3000}th ${cellMi}-mile model square, picked, not averaged)` : `${mi} miles across around ${S.place.name}`;
  $("src").textContent = `HRRR run of ${fmt(S.cycle_utc, { weekday: "short", hour: "numeric" })}${TZL} · ${S.frames.length} hours, ${fmt(S.frames[0].valid_utc, { weekday: "short", hour: "numeric" })} to ${fmt(S.frames.at(-1).valid_utc, { weekday: "short", hour: "numeric" })}${TZL} · ${size} · smoothed between grid points for drawing`;
}
let switching = false;
function setArea(a) {
  if (a === area || switching || !scenes[a]) return;
  switching = true;
  try {
    const keep = cur; S = prepScene(scenes[a]); area = a; fitDist();
    $$("area", "button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.a === a)));
    buildScene(); show(Math.min(keep, S.frames.length - 1)); srcLine();
    let w = 1; const warm = () => { if (!dead && w < S.frames.length && S === scenes[a]) { volumeTex(w); precipObj(w); w++; setTimeout(warm, 30); } }; warm();
  } finally { switching = false; }
}
// The camera backs off in proportion to the box: a 63 km spot fills the frame like the wider area does.
// A tall phone screen needs more distance than a wide one to keep the box's corners in view.
function fitDist() {
  const st = $("stage"), asp = st && st.clientHeight ? st.clientWidth / st.clientHeight : 1.5;
  orbit.td = Math.max(110, (asp < 1 ? 3.2 : 2.3) * Math.max(S.nx, S.ny) * CELL);
}
function start() {
  area = "local"; S = prepScene(scenes.local); fitDist(); orbit.dist = orbit.td;
  $("area").style.display = scenes.region ? "" : "none";
  $$("area", "button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.a === area)));
  srcLine(); $("hour").max = S.frames.length - 1;
  (opts.on || []).forEach((k) => { if (k in on) on[k] = true; });
  build(); buildScene(); controls();
  show(opts.hour != null ? +opts.hour : 0);   // also tells the page which hour is up
  if (opts.view) setView(opts.view);
  if (opts.still) {   // one frame for a screenshot: settle the camera, draw once, say ready
    orbit.idle = -1e9; quality = 128; volScale = 1;
    if (opts.yaw != null) orbit.ty = +opts.yaw; if (opts.pitch != null) orbit.tp = +opts.pitch; if (opts.dist != null) orbit.td = +opts.dist;
    orbit.yaw = orbit.ty; orbit.pitch = orbit.tp; orbit.dist = orbit.td;
    STILL = true; fade = 1; vol.material.uniforms.mixAB.value = 1; applyAddons();
    if (on.wind) for (let i = 0; i < 90; i++) stepWind(0.033);
    loop(); root.dataset.ready = "1"; return;
  }
  let w = 1; const warm = () => { if (!dead && w < S.frames.length) { volumeTex(w); precipObj(w); w++; setTimeout(warm, 30); } }; warm();
  loop();
}

try { start(); } catch (err) {
  console.warn("3D view failed", err); $("nogl").style.display = "block"; $("stage").style.display = "none";
}
return {
  destroy() {
    dead = true; cancelAnimationFrame(raf);
    cleanup.forEach((f) => { try { f(); } catch (e) { /* already gone */ } });
    try { texCache.forEach((t) => t && t.dispose()); radarCache.forEach((t) => t && t.dispose()); if (renderer) { renderer.dispose(); renderer.forceContextLoss(); } } catch (e) { /* already gone */ }
  },
  api: {
    get hour() { return cur; },
    get touched() { return touched; },
    show: (i) => show(i),
    /** The real ground has arrived: { local, region }. The hour and the camera stay where they are. */
    setLand(l) {
      const now = l[area] && !lands[area]; Object.assign(lands, l);
      if (!now || dead) return;
      const keep = cur; buildScene(); show(keep);
    },
    scene: () => S,
    three: () => ({ scene, over, camera, EXD, CELL, cellXZ, groundAt, homeCell }),
  },
};
}

window.BBColumn = { mount, el };
})();
