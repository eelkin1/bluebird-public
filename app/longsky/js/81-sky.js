/* ------------------------------------------------------------------ the live sky (#sky): light, land and data
 * What the look says is there (bb/minute/skydoc.py), under the light of that moment: the sun and the moon stand where they are. */
/** A baked square of heights (bb/land.py) made ready to read: metres in `m`, open water in `sea`. */
function lsOpenGrid(g) {
  if (!g || g.m) return g;
  const raw = atob(g.h), n = raw.length; g.m = new Float32Array(n); g.sea = new Uint8Array(n);
  for (let i = 0; i < n; i++) { const b = raw.charCodeAt(i); g.sea[i] = b ? 0 : 1; g.m[i] = b ? g.lo + g.span * ((b - 1) / 254) ** 2 : 0; }
  for (let p = 0; p < 2; p++) lsSmooth(g);
  return g;
}
function lsOpenLand(d) {
  if (!d) return d;
  lsOpenGrid(d.near); lsOpenGrid(d.wide);
  if (!d.wide.lit) { const t = d.wide.town ? atob(d.wide.town) : ""; d.wide.lit = (a) => (t.charCodeAt(a >> 3) >> (7 - (a & 7))) & 1; }
  return d;
}
/** The moon: {az, el, lit}, to about half a degree (the largest terms of its orbit). */
function lsMoonAt(t, lat, lon) {
  const R = Math.PI / 180, d = (t - Date.UTC(2000, 0, 1, 12)) / 864e5, s = (x) => Math.sin(x * R), L = 218.316 + 13.176396 * d, M = 134.963 + 13.064993 * d, F = 93.272 + 13.22935 * d, D = 297.850 + 12.190749 * d, S = 357.529 + 0.98560028 * d;
  const lam = (L + 6.289 * s(M) + 1.274 * s(2 * D - M) + 0.658 * s(2 * D) + 0.214 * s(2 * M) - 0.186 * s(S) - 0.114 * s(2 * F)) * R, bet = (5.128 * s(F) + 0.281 * s(M + F) + 0.278 * s(M - F) + 0.173 * s(2 * D - F)) * R, e = 23.439 * R;
  const ra = Math.atan2(Math.sin(lam) * Math.cos(e) - Math.tan(bet) * Math.sin(e), Math.cos(lam)), dec = Math.asin(Math.sin(bet) * Math.cos(e) + Math.cos(bet) * Math.sin(e) * Math.sin(lam)), H = (280.46062 + 360.98564737 * d + lon) * R - ra, la = lat * R;
  let el = Math.asin(Math.sin(la) * Math.sin(dec) + Math.cos(la) * Math.cos(dec) * Math.cos(H)); const az = Math.atan2(-Math.sin(H), Math.tan(dec) * Math.cos(la) - Math.sin(la) * Math.cos(H));
  el -= 0.95 * R * Math.cos(el);                          // it is near enough that where you stand matters
  const sun = (280.459 + 0.98564736 * d + 1.915 * s(S) + 0.02 * s(2 * S)) * R;
  return { az: (az / R + 360) % 360, el: el / R, lit: (1 - Math.cos(bet) * Math.cos(lam - sun)) / 2 };
}
/** The light of a moment: the same dawn, day, dusk and night colors as Today. */
function lsSkyEnv(t, lat, lon) {
  const el = sunElevation(t, lat, lon), rising = sunElevation(t + 6e5, lat, lon) > el, [zen, hor] = (rising ? lsMorning : lsEvening)(el);
  return { sun: [lsSunAz(t, lat, lon), el], moon: lsMoonAt(t, lat, lon), zen, hor, L: lsInterp(el, [-10, -1, 9], [0.03, 0.35, 1]), warm: Math.exp(-(((el - 0.5) / 5) ** 2)) };
}
/*PAGE*/
const SKY = { key: "", host: null, cv: null, world: null, data: null, looks: [], at: 0, view: null, up: null, box: null, err: "", busy: false, q: 2, gaps: [], last: 0, pass: 0, raf: 0, moved: 0, drag: null, play: 0, show: { cloud: true, rain: true }, src: "real", asked: 0, note: "" };
const SKY_PASSES = 14;
const lsSkyKey = (lat, lon) => lsLandId(lat, lon).slice(5);
function lsSkyCards() { return cardsUnder("now/sky/").map((c) => ({ card: c, p: obj(c.payload) })).filter((x) => isNum(x.p.lat) && (obj(x.p.look).near || obj(x.p.look).none)); }
/** The stored look for a spot, given as a key or a place: its own, or one centered within five miles of it. */
function lsSkyCard(at) { const s = typeof at === "string" ? lsSkyAtKey(at) : at; return !s || !isNum(s.lat) ? null : lsSkyCards().map((x) => [lsKm(x.p, s), x]).filter((x) => x[0] < 8).sort((a, b) => a[0] - b[0]).map((x) => x[1])[0] || null; }
function lsSkyAtKey(key) { const m = /^(\d{4,5})([ns])(\d{4,5})([ew])$/.exec(key); return m ? { lat: +m[1] / 100 * (m[2] === "n" ? 1 : -1), lon: +m[3] / 100 * (m[4] === "e" ? 1 : -1) } : null; }
function lsSkySpot(key) {
  const w = here(), c = key ? lsSkyCard(key) : null;
  if (c && lsSkyKey(c.p.lat, c.p.lon) === key) return { lat: c.p.lat, lon: c.p.lon, tz: c.p.tz, name: str(c.p.place) };
  if (!key || (isNum(w.lat) && lsSkyKey(w.lat, w.lon) === key)) return isNum(w.lat) ? { lat: w.lat, lon: w.lon, tz: w.tz || ET, name: str(w.name || w.place) } : null;
  for (const p of model.plans()) { const s = lsPlanSpot(p, null); if (s && isNum(s.lat) && lsSkyKey(s.lat, s.lon) === key) return { lat: s.lat, lon: s.lon, tz: s.tz || ET, name: str(s.name || planTitle(p)) }; }
  const s = lsSkyAtKey(key); return s && Object.assign(s, { tz: ET, name: "this spot" });
}
/** A fresh look from the alert server through its connector; null when the connector isn't there or doesn't answer. */
const SKY_SERVER = "Bluebird sky", SKY_EVERY = 5 * 60000;
async function lsSkyAsk(spot) {
  const mcp = claudeRuntime() ? await claude.use("mcp") : null; if (!mcp) return null;
  let p = null;
  try { p = toolPayload(await mcp.callTool(SKY_SERVER, "look_at_sky", { lat: spot.lat, lon: spot.lon, tz: spot.tz, place: spot.name, form: "picture" }, { cache: false })); } catch (e) { console.warn("live sky", e && (e.code || e.message)); return null; }
  if (typeof p === "string") { try { p = JSON.parse(p); } catch (e) { return null; } }
  return p && p.kind === "sky" ? p : null;
}
async function lsSkyDoc(id) { try { const d = await state.db.collection("scenes").doc(id).get(); return d && d.exists ? JSON.parse(JSON.stringify(d.data())) : null; } catch (e) { return null; } }

function lsSkyLeave() {
  cancelAnimationFrame(SKY.raf); clearInterval(SKY.play); clearInterval(SKY.timer);
  if (SKY.world) { try { SKY.world.destroy(); } catch (e) { /* gone */ } }
  Object.assign(SKY, { key: "", host: null, cv: null, world: null, data: null, looks: [], at: 0, view: null, up: null, box: null, err: "", busy: false, raf: 0, play: 0, drag: null, src: "real", note: "", tick: null, model: [], land: false });
}
const lsLiveColumnLeave = columnLeave;
columnLeave = function (r) { lsLiveColumnLeave(r); if (SKY.key && !(r && r.sub === "sky" && (r.arg || "here") === SKY.key)) lsSkyLeave(); };

async function lsSkyOpen(key, spot) {
  SKY.busy = true; const mine = () => SKY.key === key;
  try {
    const card = lsSkyCard(spot), fresh = lsSkyAsk(spot).catch(() => null);
    const look = card ? JSON.parse(JSON.stringify(card.p.look)) : await fresh; if (!mine()) return;       // the database's own copy is frozen
    if (!look) throw new Error("No look at this sky yet. The hourly update brings one for where you are, if the satellites reach it.");
    if (look.none) { SKY.data = { look }; return; }                    // the satellites don't reach there: say so
    SKY.asked = Date.now();
    const ids = [...new Set([lsSkyKey(look.lat, look.lon), lsSkyKey(spot.lat, spot.lon)])], ground = async (kind) => { for (const id of ids) { const d = await lsSkyDoc(kind + id); if (d) return d; } return null; };
    const [land, box] = await Promise.all([ground("land-"), ground("box-"), lsThree().catch(() => null)]); if (!mine()) return;
    await lsSkyTake(look, land, box, mine);
    SKY.land = !!land;
    const newer = (f) => { if (f && mine() && !f.none && !SKY.play && !SKY.drag && SKY.src === "real" && !SKY.at && (Date.parse(f.at) > Date.parse(SKY.looks[0].look.at) || arr(f.loop).length && SKY.looks.length < 2)) return lsSkyTake(f, land, box, mine); };
    if (card) fresh.then(newer).catch(() => {});
    // every minute, and on coming back to the page: the age moves on, a newer stored look is taken, and the server is asked when it is time
    SKY.tick = (back) => {
      if (document.hidden || !mine()) return;
      SKY.model = lsSkyAhead(SKY.model); if (SKY.src === "model" && !SKY.model.length) { lsSkyStop(); lsSkyShow(0, "real"); } else lsSkyWords();
      const c = lsSkyCard(spot); if (c && c.p.look.near && Date.parse(c.p.look.at) > Date.parse(SKY.looks[0].look.at)) newer(JSON.parse(JSON.stringify(c.p.look)));
      if (back || Date.now() - SKY.asked >= SKY_EVERY - 5000) { SKY.asked = Date.now(); lsSkyAsk(spot).then(newer).catch(() => {}); }
    };
    SKY.timer = setInterval(SKY.tick, 60000);
  } catch (e) { if (mine()) SKY.err = (e && e.message) || "The sky couldn't open."; } finally { if (mine()) { SKY.busy = false; render(false); lsSkyWords(); } }
}
/** The model's hours that haven't passed: the hour it is, and the ones after it. */
function lsSkyAhead(list) { return arr(list).filter((m) => Date.parse(m.look.at) >= Date.now() - 1800000); }
/** A look without its depth (the server's, until it works that out itself) borrows it from the stored look of the same sky, for as
 * long as the model's hour is near. Without one to borrow, the words say the depth is a guess. */
function lsSkyDeep(l, s) {
  const o = obj(l.over), thick = isNum(o.cover) && o.cover >= 0.6 && o.thick >= 4, w = obj(l.words); if (!l.near || l.under || w.guess) return l;
  if (s && s.under && lsKm(s, l) < 8 && Math.abs(Date.parse(s.under.valid) - Date.parse(l.at)) <= 6e6) {
    const g = str(obj(s.words).guess), said = thick && /^Estimated below:/.test(g) ? g : null;
    return Object.assign({}, l, { under: s.under, far_under: s.far_under, lent: { at: s.at, near: s.near, far: s.far }, low: s.low ? l.low : null, words: said ? Object.assign({}, w, { guess: said }) : l.words });
  }
  return thick ? Object.assign({}, l, { words: Object.assign({}, w, { guess: "The satellite can't see below the cloud's top, so its depth here is a rough guess." }) }) : l;
}
/** Put a look on screen, and get its last hour and the model's version ready to step through. */
async function lsSkyTake(look, land, box, mine) {
  const kept = lsSkyCard(look), stored = kept && kept.p.look; look = lsSkyDeep(look, stored);
  const snow = lsSkySnow(look), opened = await window.BBSky.prepare(look, land && lsOpenLand(land), box && lsOpenGrid(box), snow); if (!mine()) return;
  SKY.data = opened;
  const looks = [{ look, d: opened, env: lsSkyEnv(Date.parse(look.at), look.lat, look.lon) }];
  for (const f of arr(look.loop)) { const l = lsSkyDeep(Object.assign({}, look, { rain: null, low: null, over: null, words: null, missing: [], under: null, far_under: null, lent: null }, f, { photo: null, model: null, loop: null, past: true }), stored), d = await window.BBSky.prepare(l, land, box, snow); looks.push({ look: l, d, env: lsSkyEnv(Date.parse(f.at), look.lat, look.lon) }); }
  const m = obj(look.model), model = [];
  for (const f of arr(m.frames)) { const l = Object.assign({}, look, { photo: null, low: null, rain: null, far: null, under: null, far_under: null, lent: null, missing: [] }, f), d = await window.BBSky.prepare(l, land, box, snow); model.push({ look: l, d, env: lsSkyEnv(Date.parse(f.at), look.lat, look.lon) }); }
  if (!mine()) return;
  looks.sort((a, b) => Date.parse(b.look.at) - Date.parse(a.look.at)); SKY.looks = looks; SKY.model = lsSkyAhead(model); SKY.at = 0;
  if (!SKY.up) { SKY.up = { box: false, yaw: lsSkyFace(look, looks[0].env, land), pitch: 0.36, fov: 66 }; SKY.box = { box: true, yaw: 0.6, pitch: 0.5, fov: 36, dist: 300, lift: 14, stretch: 3 }; SKY.view = store.get("sky-view") === "box" ? SKY.box : SKY.up; }
  if (SKY.world) { lsSkyShow(0, "real"); render(false); return; }
  try { if (window.THREE && window.BBSky) { SKY.cv = h("canvas.sk-cv", { "aria-hidden": "true" }); SKY.world = window.BBSky.world(SKY.cv, opened, looks[0].env, { css: innerWidth, steps: 80 }); } } catch (e) { console.warn("live sky", e); SKY.world = null; }
  if (SKY.world) lsSkyMount(); else SKY.note = "This device can't draw the picture, so here it is in words.";
  render(false); lsSkyWords(); lsSkySoon(true);
}
/** White ground only where the model's own snow cover says so; without it, by the app's own rule (lsSnowOn). */
function lsSkySnow(look) { if (isNum(look.snow_ground_pct)) return look.snow_ground_pct >= 50; const s = lsSkyAt(null, Date.parse(look.at), { lat: look.lat, lon: look.lon, tz: look.tz, name: look.place }); const p = LSW.p && Math.abs(LSW.p.lat - look.lat) < 0.2 && Math.abs(LSW.p.lon - look.lon) < 0.2 ? LSW.p : s.p; try { return !!lsSnowOn(p, Date.now()); } catch (e) { return false; } }
function lsSkyFace(look, env, land) { const R = Math.PI / 180; if (env.sun[1] > -4 && env.sun[1] < 50) return (env.sun[0] - 12) * R; if (env.sun[1] <= -4 && env.moon.el > 5 && env.moon.el < 50) return (env.moon.az - 12) * R; return (land ? land.face : 180) * R; }

/** How finely the clouds are drawn while the view moves, from a slow device to a fast one. The land is always drawn at every pixel. */
const SKY_FINE = [0.34, 0.42, 0.5, 0.6];
/** After a dozen moving frames: the middle gap between them says if this device keeps up. One late frame never counts, and a phone
 * that saves its battery runs at 30 a second (33 ms), which is fast enough. The first few are left out: the still picture is finishing. */
function lsSkyPace(t) {
  if (!SKY.last) { SKY.gaps = []; SKY.last = t; return; }
  SKY.gaps.push(t - SKY.last); SKY.last = t; if (SKY.gaps.length < 15) return;
  const mid = SKY.gaps.slice(3).sort((a, b) => a - b)[6]; SKY.gaps = [0, 0, 0];
  SKY.q = lsClamp(SKY.q + (mid > 42 ? -1 : mid < 20 ? 1 : 0), 0, SKY_FINE.length - 1);
}
function lsSkySoon(fresh) { if (fresh) SKY.pass = 0; if (!SKY.raf && SKY.world) SKY.raf = requestAnimationFrame(lsSkyFrame); }
function lsSkyFrame(t) {
  SKY.raf = 0; const w = SKY.world, cv = SKY.cv; if (!w || !cv || !cv.isConnected || document.hidden) return;
  const W = cv.clientWidth, H = cv.clientHeight; if (!W || !H) return lsSkySoon();
  const moving = !!SKY.drag || performance.now() < SKY.moved, dpr = Math.min(devicePixelRatio || 1, 2), k = Math.min(1, 2200 / Math.max(W * dpr, H * dpr)), pw = Math.round(W * dpr * k), ph = Math.round(H * dpr * k), most = Math.min(1, 1500 / Math.max(pw, ph));
  if (moving) lsSkyPace(t); else SKY.last = 0;
  const v = Object.assign({}, SKY.view); if (!v.box && W > H) v.fov = 52; if (v.box) v.fov = W > H ? 30 : 46;
  v.shift = W > H ? 0.02 : v.box ? 0.1 : 0.16; if (v.box) { v.lift = 7; v.dist *= W > H ? 1.12 : 1.75; }   // the picture's middle sits between the words and the buttons
  w.draw(v, pw, ph, (moving ? SKY_FINE[SKY.q] : SKY.q ? 1 : 0.75) * most, moving ? -1 : SKY.pass); lsSkyLabels(W, H, v); cv.dataset.pass = SKY.pass;
  if (moving) lsSkySoon(true); else if (++SKY.pass < SKY_PASSES) lsSkySoon();
}
const LS_ROSE = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"], LS_ROSE_WORDS = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"];
function lsSkyLabels(W, H, v) {
  const box = SKY.host && SKY.host.querySelector(".sk-labels"), w = SKY.world; if (!box) return;
  const out = [], put = (cls, p, text) => { if (p && p[0] > 0.03 && p[0] < 0.97 && p[1] > 0.02 && p[1] < 0.98) out.push(h("span." + cls, { style: { left: (p[0] * 100).toFixed(2) + "%", top: (p[1] * 100).toFixed(2) + "%" } }, text)); };
  const eye = w.cam.position, L = SKY.now().look;
  if (!v.box) {
    LS_ROSE.forEach((n, i) => { const a = i * Math.PI / 4; put(i % 2 ? "sk-dir" : "sk-dir.main", w.where(eye.x + Math.sin(a) * 50, eye.y + 1.1, eye.z - Math.cos(a) * 50), n); });
    for (const [x, y] of arr(obj(L.rain).strikes).slice(0, 3)) put("sk-bolt", w.where(x, eye.y + Math.max(2, Math.hypot(x, y) * 0.12), -y), "Lightning, " + Math.max(1, Math.round(Math.hypot(x, y) / 1.609344)) + " mi");
  } else {
    const s = v.stretch, g = w.homeKm * s; put("sk-home", w.where(0, g + 0.6, 0), str(L.place) || "You"); put("sk-dir.main", w.where(0, 0, -80), "N");
    const c = [[-75, -75], [75, -75], [75, 75], [-75, 75]].map((q) => [q, w.where(q[0], 0, q[1])]).filter((q) => q[1]).sort((a, b) => a[1][0] - b[1][0])[0];   // the leftmost corner; near the screen's edge the heights stop where they can still be read
    if (c) for (const ft of [10000, 20000, 30000, 40000]) if (ft * 0.0003048 < w.topKm + 2) { const p = w.where(c[0][0], ft * 0.0003048 * s, c[0][1]); put("sk-ht", p && [Math.max(p[0], 88 / W), p[1]], ft.toLocaleString("en-US") + " ft"); }
    if (SKY.show.rain) for (const [x, y] of arr(obj(L.rain).strikes).slice(0, 12)) put("sk-flash", w.where(x, 0.6 * s, -y), "");
  }
  box.replaceChildren(...out);
}
SKY.now = () => (SKY.src === "model" ? SKY.model : SKY.looks)[SKY.at] || SKY.looks[0];

function lsSkyMount() {
  const host = document.querySelector('.sk-stage[data-keep="sky-' + SKY.key + '"]') || SKY.host; SKY.host = host; if (!host || !SKY.cv) return;
  const old = host.querySelector("canvas"); if (old) old.replaceWith(SKY.cv); else host.prepend(SKY.cv);
  if (host.dataset.ready) return; host.dataset.ready = "1"; const fingers = new Map(); let pinch = 0;
  const turn = (dx, dy) => { const v = SKY.view, per = v.box ? 0.006 : (v.fov * Math.PI / 180) / host.clientHeight; if (v.box) { v.yaw -= dx * per; v.pitch = lsClamp(v.pitch + dy * per, 0.06, 1.45); } else { v.yaw -= dx * per; v.pitch = lsClamp(v.pitch + dy * per, 0.02, 1.45); } SKY.moved = performance.now() + 140; lsSkySoon(true); };
  const zoom = (f) => { const v = SKY.view; if (v.box) v.dist = lsClamp(v.dist * f, 130, 420); else v.fov = lsClamp(v.fov * f, 24, 84); SKY.moved = performance.now() + 140; lsSkySoon(true); };
  host.addEventListener("pointerdown", (e) => { if (e.target.closest("button, a")) return; fingers.set(e.pointerId, [e.clientX, e.clientY]); try { host.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } SKY.drag = true; });
  host.addEventListener("pointermove", (e) => { const p = fingers.get(e.pointerId); if (!p) return; const dx = e.clientX - p[0], dy = e.clientY - p[1]; fingers.set(e.pointerId, [e.clientX, e.clientY]); if (fingers.size === 2) { const [a, b] = [...fingers.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]); if (pinch) zoom(pinch / d); pinch = d; } else turn(dx, dy); });
  const up = (e) => { fingers.delete(e.pointerId); pinch = 0; if (!fingers.size) { SKY.drag = null; SKY.moved = performance.now() + 60; lsSkySoon(true); } };
  host.addEventListener("pointerup", up); host.addEventListener("pointercancel", up);
  host.addEventListener("wheel", (e) => { e.preventDefault(); zoom(Math.exp(lsClamp(e.deltaY, -60, 60) * 0.004)); }, { passive: false });
  host.addEventListener("keydown", (e) => { const s = { ArrowLeft: [40, 0], ArrowRight: [-40, 0], ArrowUp: [0, 40], ArrowDown: [0, -40] }[e.key]; if (s) { e.preventDefault(); turn(...s); } else if (e.key === "+" || e.key === "=") zoom(0.9); else if (e.key === "-") zoom(1.1); });
}
window.addEventListener("resize", () => lsSkySoon(true)); document.addEventListener("visibilitychange", () => { lsSkySoon(); if (SKY.tick) SKY.tick(true); });

function lsSkyShow(i, src) { if (src) SKY.src = src; SKY.at = i; const k = SKY.now(); if (SKY.world && k) { SKY.world.use(k.d, k.env); lsSkySoon(true); } lsSkyWords(); }
function lsSkyStop() { clearInterval(SKY.play); SKY.play = 0; }
/** The last hour, one real scan at a time (nothing between scans is made up); the model's hours the same way. */
function lsSkyPlay() {
  const list = SKY.src === "model" ? SKY.model : SKY.looks; if (SKY.play) { lsSkyStop(); lsSkyShow(SKY.src === "model" ? SKY.at : 0); return; } if (list.length < 2) return;
  const fwd = SKY.src === "model"; let i = fwd ? 0 : list.length - 1; lsSkyShow(i);
  SKY.play = setInterval(() => { i += fwd ? 1 : -1; if (i < 0 || i >= list.length) { lsSkyStop(); lsSkyShow(fwd ? list.length - 1 : 0); return; } lsSkyShow(i); }, fwd ? 1100 : 600); lsSkyWords();
}

// ---- words and buttons
const lsSkyAgo = (t) => { const m = Math.max(0, Math.round((Date.now() - t) / 60000)); return m < 2 ? "just now" : m < 100 ? m + " min ago" : Math.round(m / 60) + " hours ago"; };
function lsSkyPill() {
  const k = SKY.now(); if (!k) return null; const t = Date.parse(k.look.at), day = (d) => new Intl.DateTimeFormat("en-US", { timeZone: k.look.tz, weekday: "short" }).format(d), at = (day(t) === day(Date.now()) && Math.abs(Date.now() - t) < 864e5 ? "" : day(t) + " ") + clock(k.look.at, k.look.tz);
  if (SKY.src === "model") return h("span.ls-pill.sk-when", at + ", HRRR");
  return h("span.ls-pill.sk-when", SKY.at ? at : at + ", " + lsSkyAgo(t));      // always the scan's own time, so an old look never passes for now
}
function lsSkySeg(cls, label, items) { return h("div.sk-seg." + cls, { role: "group", "aria-label": label }, ...items.map(([on, text, act]) => h("button", { type: "button", "aria-pressed": String(on), onclick: act }, text))); }
/** Everything over the picture that is words: replaced in place, so the picture is never touched. */
function lsSkyWords() {
  if (SKY.host && !SKY.host.isConnected) SKY.host = document.querySelector('.sk-stage[data-keep="sky-' + SKY.key + '"]') || SKY.host;   // a redraw may have kept the first one
  const host = SKY.host, k = SKY.now(), look = k ? k.look : SKY.data && SKY.data.look; if (!host || !host.isConnected) return;
  const top = host.querySelector(".sk-words"), bar = host.querySelector(".sk-bar"), pill = host.querySelector(".sk-pill"); if (!top) return;
  const w = obj(look && look.words), more = arr(w.more);
  pill.replaceChildren(lsSkyPill() || "");
  top.replaceChildren(h("h1", SKY.err ? "Your sky" : !look ? "Looking up…" : (SKY.src === "real" && !SKY.at && Date.now() - Date.parse(look.at) > 5.4e6 ? "An old look: " + str(w.line).charAt(0).toLowerCase() + str(w.line).slice(1) : str(w.line))), SKY.err ? h("p", SKY.err) : more.length ? h("p", str(more[0])) : "", !SKY.err && w.guess ? h("p.sk-guess", str(w.guess)) : "", !SKY.err && arr(look && look.missing).includes("radar") ? h("p", "No radar right now, so rain and snow aren't drawn.") : "", !SKY.err && arr(look && look.missing).includes("airports") ? h("p", "The airports' reports didn't come, so no measured cloud heights this time.") : "", SKY.note ? h("p", SKY.note) : "");
  const boxed = SKY.view && SKY.view.box, models = arr(SKY.model).length > 0, can = (SKY.src === "model" ? SKY.model : SKY.looks).length > 1;
  const see = (v) => () => { SKY.view = v; store.set("sky-view", v.box ? "box" : "up"); lsSkySoon(true); lsSkyWords(); };
  bar.replaceChildren(...(!look ? [] : [
    SKY.world ? lsSkySeg("sk-ways", "How to look", [[!boxed, "Look up", see(SKY.up)], [boxed, "From above", see(SKY.box)]]) : null,
    models && SKY.world ? lsSkySeg("sk-src", "What to show", [[SKY.src === "real", "Real sky", () => { lsSkyStop(); lsSkyShow(0, "real"); }], [SKY.src === "model", "HRRR model", () => { lsSkyStop(); lsSkyShow(0, "model"); }]]) : null,
    h("div.sk-more", can && SKY.world ? h("button.sk-btn", { type: "button", onclick: lsSkyPlay }, icon(SKY.play ? "stop" : "play", 18), SKY.play ? "Stop" : SKY.src === "model" ? "Next hours" : "Last hour") : null, h("button.sk-btn", { type: "button", "aria-haspopup": "dialog", onclick: lsSkySheet }, "What this shows")),
  ].filter(Boolean)));
}
/** One tap away: each measured thing with where it came from, and what is only drawn. */
function lsSkySheet() {
  const k = SKY.now(), L = k ? k.look : SKY.data.look, tz = L.tz, ft = (m) => { const f = m * 3.28084; return (f >= 10000 ? Math.round(f / 1000) * 1000 : Math.round(f / 100) * 100).toLocaleString("en-US") + " ft"; }, o = obj(L.over), model = SKY.src === "model", col = columnFor({ place: L.place });
  const layers = SKY.world ? h("div.sk-layers", ...[["cloud", "Clouds"], ["rain", "Rain and snow"]].map(([id, t]) => h("button.chip", { type: "button", "aria-pressed": String(SKY.show[id]), onclick: (e) => { SKY.show[id] = !SKY.show[id]; e.currentTarget.setAttribute("aria-pressed", String(SKY.show[id])); SKY.world.layers(SKY.show); lsSkySoon(true); } }, t))) : null;
  const cover = isNum(o.cover) ? (o.cover >= 0.95 ? "All of it" : o.cover < 0.05 ? "None" : Math.round(o.cover * 100) + "%") : null;
  const near = arr(L.airports).slice(0, 4).map((a) => lsRow(str(a.name), a.clear ? "No low cloud" : arr(a.layers).map(([s, m]) => ({ FEW: "a few", SCT: "scattered", BKN: "broken", OVC: "solid", OVX: "hidden", VV: "hidden" }[s] || s) + " " + ft(m + (a.elev || 0))).join(", "), clock(a.at, tz)));
  openSheet(model ? "The HRRR model's sky" : "Your sky right now", h("div.stack",
    ...arr(obj(L.words).more).map((t) => h("p", str(t))), obj(L.words).guess ? h("p", str(L.words.guess) + (L.lent ? " Worked out at " + clock(L.lent.at, tz) + "." : "") + (L.under ? " The satellite sees only the top of a thick cloud. What stands under it comes from the HRRR model’s cloud at each height, moved to match what nearby airports measure and the rain on radar." : "")) : null,
    lsRows(lsRow("Cloud over you", cover, model ? "HRRR" : "within 3 miles"), o.top_m ? lsRow("Cloud tops", ft(o.top_m), model ? "HRRR" : "satellite") : null, model ? null : lsRow("Satellite scan", clock(L.at, tz), str(L.sat)), !model && L.rain ? lsRow("Radar scan", clock(L.rain.at, tz), "national radar") : null),
    !model && near.length ? h("h3", "Airports near you") : null, !model && near.length ? lsRows(...near) : null, layers ? h("h3", "Draw") : null, layers, col ? h("a.btn", { href: "#column-" + col.p.key, onclick: closeSheet }, "The HRRR model's sky, layer by layer") : null,
    h("p.small", model ? "This is what the HRRR model says for the hour shown, on its own 2-mile grid. Each hour is the model's own; nothing between hours is made up."
      : "Measured: where each cloud is, its top and how thick it is (satellite, every 5 minutes), its underside where an airport measured it, and rain, snow and lightning (radar and the lightning network). The satellite can't see under a thick cloud, so where no airport measured the underside, it is worked out from the thickness."),
    h("p.small", "Drawn: the shape of each wisp and lump, the trees and the lamps. " + (SKY.land ? "The hills, the water, and where" : "No land is stored for this place yet, so the hills are drawn too. Where") + " the sun and moon stand " + (SKY.land ? "are" : "is") + " real. Every height given is above sea level; the picture stretches them."), L.past ? h("p.small", "This is an earlier scan. Its cloud beyond 47 miles is the newest scan's.") : null, arr(L.missing).length ? h("p.small", "Missing from this look: " + L.missing.join(", ") + ".") : null));
}
VIEWS.sky = (key) => {
  key = str(key) || "here"; const spot = lsSkySpot(key === "here" ? "" : key);
  if (!spot) return h("div.ls-page", h("div.ls-sheet", h("p.empty", "Bluebird doesn't know this place.")));
  if (SKY.key !== key) { lsSkyLeave(); SKY.key = key; SKY.host = h("div.sk-stage", { "data-keep": "sky-" + key, tabindex: "0", role: "application", "aria-label": "The sky over " + spot.name + ". Drag to look around; arrow keys work too." }, h("div.sk-labels", { "aria-hidden": "true" }), h("div.sk-top", h("a.ls-back", { href: "#dashboard" }, icon("back", 22), "Today"), h("div.sk-pill")), h("div.sk-words", { "aria-live": "polite" }, h("h1", "Looking up…")), h("div.sk-bar")); lsSkyOpen(key, spot); }
  return h("div.pg-sky", SKY.host);
};
/** The round window on Today opens it once there is a look to show. */
const lsColumnWindow = lsSkyWindow;
lsSkyWindow = function () { const w = here(); const c = isNum(w.lat) && lsSkyCard(w); return c && c.p.look.near ? h("a.ls-orb", { href: "#sky" }, h("span.eye", icon("sky", 40)), h("span.lb", "Live sky")) : lsColumnWindow(); };
