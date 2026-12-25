const LSW = { t: 0, moments: null, key: "", span: null };
(function buildWorld() {
  const cv = (id) => h("canvas", { id, "aria-hidden": "true" });
  LSW.sky = cv("ls-sky"); LSW.fx = cv("ls-fx"); LSW.land = cv("ls-land"); LSW.air = cv("ls-air");
  LSW.bird = h("div", { id: "ls-bird", "aria-hidden": "true" }, h("div.bob", lsBird("flying")));
  LSW.flag = h("div", { id: "ls-flag", "aria-hidden": "true" });
  LSW.beam = h("div", { id: "ls-beam", "aria-hidden": "true" });
  LSW.root = h("div", { id: "ls-world" }, LSW.sky, LSW.fx);
  LSW.front = h("div", { id: "ls-front" }, LSW.land, LSW.beam, LSW.bird, LSW.flag, LSW.air);    // phone: the words sink behind the land
  document.body.insertBefore(LSW.root, $("app")); document.body.insertBefore(LSW.front, $("app"));
})();

/** The stretch of the week on show: from now to the last step, at most LS_FACTS.sky.hours. */
function lsSpan(p) { const t0 = Date.now(); return { t0, t1: Math.min(Date.parse(p.steps[p.steps.length - 1][0]), t0 + LS_FACTS.sky.hours * HOUR) }; }

/** Paint the week if anything it is made of changed. geo: {w, h, top, px} (phone: rows below `top` are px an hour) or {w, h, px, across}. */
function lsPaintWorld(p, geo) {
  const key = [p.place, p.card.issued_utc, p === lsWeek.got ? lsWeek.key : "", Math.floor(Date.now() / 6e5), Object.values(geo).join()].join("|");
  if (LSW.key === key) return;
  LSW.key = key; LSW.span = lsSpan(p); LSW.p = p; LSW.geo = geo;
  const { t0 } = LSW.span, across = geo.across, q = across ? 0.4 : 0.42, w = Math.round(geo.w * q), hh = Math.round(geo.h * q);
  const at = across ? (x) => t0 + x / geo.px * HOUR : (y) => t0 + Math.max(0, (y - geo.top) / geo.px) * HOUR;
  const row = lsPaint(LSW.sky, p, w, hh, { across, blob: 170 * q, soften: Math.round(3.4 * geo.px * q), t: (i) => at(i / q),
    mix: (i) => { const y = i / q; return y < geo.top ? (y / geo.top) ** 1.5 : 1 - 0.45 * lsClamp((y - geo.top) / (geo.px * 1.6), 0, 1); } });
  for (const m of row) { m.hush = 1; m.fall = 1; }
  const dens = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(12e6 / (geo.w * geo.h)));
  lsWeatherLayer(LSW.fx, p, geo.w, geo.h, dens, across
    ? (x, y) => { const m = row[Math.min(w - 1, Math.floor(x * q))]; m.hush = Math.max(0, 1 - y / geo.h * 1.3); m.fall = y / geo.h > 0.34 ? 1 : 0; return m; }
    : (x, y) => { const m = row[Math.min(hh - 1, Math.floor(y * q))]; m.hush = y > geo.top + geo.px * 1.3 ? 1 : 0; return m; });
  for (const c of [LSW.sky, LSW.fx]) { c.style.width = geo.w + "px"; c.style.height = geo.h + "px"; }
}

/** White ground only where snow has fallen or is more likely than not: more than half the runs had snow by then, and it stayed cold. */
function lsSnowOn(week, t) {
  const p = lsPart(week, t).p; let on = !!p.snow_on_ground;
  for (const s of p.steps) { if (Date.parse(s[0]) > t) break; if ((s[5] || 0) > 0.5) on = true; else if (s[1][1] > 276.5 || (s[4] || 0) > 0.5) on = false; }
  return on;
}
function lsLandAt(t) { const x = lsPart(LSW.p, t).p; return lsLand(x.lat, x.lon) || lsLand(LSW.p.lat, LSW.p.lon); }
/** The pictures a moment needs, with how much of each; a picture not drawn yet is asked for and left out. Around a move the two towns'
 * land melts into each other over `LS_MOVE_H` hours each side. */
const LS_MOVE_H = 1.5;
function lsLandMix(m, t, W, H) {
  const part = lsPart(LSW.p, t), out = [], gap = isFinite(part.until) ? (part.until - t) / HOUR : Infinity, back = part.from > LSW.span.t0 + 60000 ? (t - part.from) / HOUR : Infinity;
  const near = gap < LS_MOVE_H ? [part.until + 1, gap] : back < LS_MOVE_H ? [part.from - 1, back] : null, other = near ? 0.5 * (1 - near[1] / LS_MOVE_H) : 0;
  for (const [at, much] of [[t, 1 - other], near && near[0] < LSW.span.t1 ? [near[0], other] : null].filter(Boolean)) { const doc = lsLandAt(at); if (doc && much > 0) out.push(...lsTownMix(doc, m, at, W, H).map(([pic, share, k]) => [pic, share * much, k])); }
  return out;
}
function lsTownMix(doc, m, t, W, H) {
  const snow = lsSnowOn(LSW.p, t), rising = sunElevation(t + 60000, doc.lat, doc.lon) > m.el, noon = doc.lat >= 0 ? 180 : 0;
  return lsLights(m, rising).slice(0, 3).map(([light, share]) => {
    const az = light === "dusk" ? lsLowSun(doc, false) : light === "dawn" ? lsLowSun(doc, true) : light.startsWith("night") ? noon + 40 : noon + 25;
    return [lsPicture([doc.id, light, snow, W, H].join("|"), () => lsLandscape(doc, { light, snow, az }, W, H)), share, doc.id + light + snow];
  });
}
/** The Mac's strip for an hour: its light, softened by the hours on either side, so dawn is a wash and not an edge. */
function lsLandBlend(t, W, H) {
  const sum = new Map(); let all = 0;
  for (let k = -5; k <= 5; k++) { const u = lsClamp(t + k * 0.75 * HOUR, LSW.span.t0, LSW.span.t1 - 1), f = 1 + Math.cos(k / 6 * Math.PI); all += f; for (const [pic, share] of lsLandMix(lsMoment(LSW.p, u), u, W, H)) sum.set(pic, (sum.get(pic) || 0) + share * f); }
  return [...sum].map(([pic, x]) => [pic, x / all]);
}
function lsDrawLand(m, w, hh) {
  const doc = LSG.off ? null : lsLandAt(LSW.t), cv = LSW.land, d = Math.min(window.devicePixelRatio || 1, 2), W = Math.round(w * d), H = Math.round(hh * d), wide = lsWide();
  if (!doc) return lsDrawHills(m, w, hh);
  const key = wide ? [LSW.key, W, H, LSG.pics.size].join() : null;
  if (wide && cv.dataset.key === key) return;
  const at = [], step = wide ? 4 : w;
  for (let x = 0; x < w; x += step) { const t = wide ? LSW.span.t0 + (x + step / 2) / LSW.px * HOUR : LSW.t; at.push([x, wide ? lsLandBlend(t, W, H) : lsLandMix(m, t, W, H)]); }
  if (at.some((c) => !c[1].some((x) => x[0]))) return lsDrawHills(m, w, hh);
  const key2 = key || at[0][1].map((x) => x[2] + (x[0] ? 1 : 0) + Math.round(x[1] * 40)).join() + W + H + doc.id + [...LSG.pics.keys()].join();
  if (cv.dataset.key === key2) return;
  cv.dataset.key = key2; if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
  const g = cv.getContext("2d"); g.globalAlpha = 1; g.clearRect(0, 0, W, H);
  g.globalCompositeOperation = "lighter";   // a true weighted sum, clear parts included, whatever order the pictures come in
  for (const [x, mix] of at) { const a = Math.round(x * d), b = Math.min(W, Math.round((x + step) * d)) - a, all = mix.reduce((q, z) => q + (z[0] ? z[1] : 0), 0); for (const [pic, share] of mix) if (pic) { g.globalAlpha = share / all; g.drawImage(pic, a, 0, b, H, a, 0, b, H); } }
  g.globalCompositeOperation = "source-over";
  g.globalAlpha = 1;
}
const lsLowSun = (doc, morning) => { const s = computeSun(LSW.t, doc.lat, doc.lon, LSW.p.tz), t = morning ? s.sunrise : s.sunset; return isFinite(t) ? lsSunAz(t, doc.lat, doc.lon) : morning ? 90 : 270; };
function lsLandReady() {
  if (LSW.root.dataset.on === "1" && LSW.p) { LSW.land.dataset.key = ""; if (lsWide()) lsScrub(LSW.t); else lsScroll(); }
  for (const f of LS_ON_PICTURE) f();
}
const LS_ON_PICTURE = [];
function lsDrawHills(m, w, hh) {
  const cv = LSW.land, key = [w, hh, Math.round(m.el), Math.round(m.cloud * 10), Math.round(m.rain * 10), Math.round(m.snow * 10)].join();
  if (cv.dataset.key === key) return;
  cv.dataset.key = key;
  cv.width = w; cv.height = hh;
  const g = cv.getContext("2d"), dim = (0.2 + 0.8 * m.L) * (1 - 0.3 * Math.max(m.rain, m.cloud * 0.5)), rnd = lsRandom(20);
  [["#7f96a4", 0.2, 0.05, 2], ["#5f7d74", 0.33, 0.07, 1.4], ["#48694a", 0.52, 0.06, 2.3], ["#36532f", 0.74, 0.05, 1.6]].forEach(([c, top, amp, fr]) => {
    const ph = [rnd() * 6.3, rnd() * 6.3, rnd() * 6.3], col = lsMix(lsMix([10, 20, 48], lsHex(c), dim), lsHex("#ffb98c"), 0.16 * m.warm);
    g.fillStyle = `rgb(${col.map(Math.round).join()})`; g.beginPath(); g.moveTo(0, hh);
    for (let x = 0; x <= w + 4; x += 4) g.lineTo(x, hh * (top - amp * (Math.sin(x / 390 * fr * 3 + ph[0]) + 0.5 * Math.sin(x / 390 * fr * 7 + ph[1]) + 0.25 * Math.sin(x / 390 * fr * 17 + ph[2]))));
    g.lineTo(w + 4, hh); g.fill();
  });
}

// ---- moving rain and snow, only while there is some at the moment on show
const LS_DROPS = Array.from({ length: 120 }, (_, i) => [(i * 0.61803) % 1, (i * 0.37139 + 0.13 * (i % 7)) % 1, 0.7 + 0.6 * ((i * 0.733) % 1)]);
let lsClock = 0, lsLast = 0, lsAirOn = false;
function lsAir(now) {
  const dt = Math.min(0.05, (now - lsLast) / 1000); lsLast = now; lsClock += dt;
  const m = LSW.now, cv = LSW.air, g = cv.getContext("2d"), wet = m ? Math.max(m.rain, m.snow) : 0, much = LSW.root.dataset.on === "1" ? lsClamp((wet - 0.1) / 0.9, 0, 1) * (LSW.near == null ? 1 : LSW.near) : 0;
  g.clearRect(0, 0, cv.width, cv.height);
  if (much < 0.02) { lsAirOn = false; return; }
  const snow = m.snow > m.rain, W = cv.width, H = cv.height, dx = snow ? 0.1 : 0.12 + m.gust * 2.237 / 46 * 0.42, v = snow ? 0.16 : 1.1, s = W / Math.max(1, cv.clientWidth); g.lineCap = "round"; g.lineWidth = 1.1 * s;
  for (let i = 0, n = Math.round(LS_DROPS.length * much * (lsWide() ? 1.6 : 1)); i < n; i++) {
    const d = LS_DROPS[i % LS_DROPS.length], j = i >= LS_DROPS.length ? 0.37 : 0, y = ((d[1] + j + lsClock * d[2] * v) % 1.1 - 0.05) * H, x = (((d[0] + j - lsClock * d[2] * v * dx * H / W) % 1) + 1) % 1 * W;
    g.fillStyle = g.strokeStyle = `rgba(222,236,255,${(0.2 + 0.3 * (d[2] - 0.7)).toFixed(2)})`;
    g.beginPath();
    if (snow) { g.arc(x + Math.sin(lsClock + i) * 8 * s, y, 1.7 * d[2] * s, 0, 7); g.fill(); } else { const l = 22 * d[2] * s; g.moveTo(x, y); g.lineTo(x - l * dx, y + l); g.stroke(); }
  }
  if (!lsStill()) requestAnimationFrame(lsAir); else lsAirOn = false;
}
function lsAirGo() { if (!lsAirOn) { lsAirOn = true; lsLast = performance.now(); requestAnimationFrame(lsAir); } }

/** The step nearest a moment: numbers are only ever said for the steps themselves. */
function lsNear(p, t) { return p.steps.reduce((a, b) => (Math.abs(Date.parse(b[0]) - t) < Math.abs(Date.parse(a[0]) - t) ? b : a)); }
const lsF = (k) => Math.round(cToF(k - 273.15));
function lsSay(p, t) {
  const wx = model.weatherNow();
  if (t - Date.now() < 0.8 * HOUR) return wx ? "Now, " + wx.temp : "Now";
  const s = lsNear(p, t), g = msToMph(s[2][1]);
  return new Intl.DateTimeFormat("en-US", { timeZone: p.tz, weekday: "short" }).format(new Date(s[0])) + " " + clock(s[0], p.tz).replace(":00", "") + ", " + lsF(s[1][1]) + "°" + (g >= 25 ? ", gusts " + Math.round(g) : "");
}
function lsSizeAir(w, hh) { const d = Math.min(window.devicePixelRatio || 1, 2), c = LSW.air; if (c.width !== Math.round(w * d) || c.height !== Math.round(hh * d)) { c.width = Math.round(w * d); c.height = Math.round(hh * d); } }
/** Show the moment t: the land's light, the weather in the air, the flag's words. */
function lsAtMoment(t, w, landH) {
  const p = LSW.p; LSW.t = t; LSW.now = lsMoment(p, t);
  lsDrawLand(LSW.now, w, landH);
  LSW.flag.textContent = lsSay(p, t);
  lsAirGo();
}
