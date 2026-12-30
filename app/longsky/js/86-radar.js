const RAD = { on: false, host: null, cv: null, doc: null, map: null, pics: [], grid: null, grids: null, at: 0, view: null, play: 0, raf: 0, timer: 0, asked: 0, asked1: false, err: "", note: "", say: null, art: null, marks: [], pick: 0, glide: 0, under: 0, ahead: 0 };
/** Rain from light to violent, then snow: each step's color stands further from the dark ground than the one before. */
const RAD_RAIN = ["#2c7a4b", "#35a853", "#7ccb3f", "#e6dc3a", "#f7b32b", "#f27a24", "#e23b30", "#d63fc0"], RAD_SNOW = ["#3f6fc4", "#5a95e8", "#86bdf7", "#b5d8fd", "#dcecff", "#ffffff", "#e3c9ff", "#c79bff"];
const RAD_LEVEL = { rain: ["light", "light", "light", "moderate", "moderate", "moderate", "heavy", "heavy"], snow: ["light", "light", "moderate", "moderate", "heavy", "heavy", "heavy", "heavy"] };
const RAD_FRAME = 160, RAD_HOLD = 1500, RAD_THEN = 520, RAD_EVERY = 4 * 60000;

/** The last hour from the alert server, through its connector: {radar doc} | {none} | {wait}; null when it doesn't answer. */
async function lsRadarAsk() {
  const mcp = claudeRuntime() ? await claude.use("mcp") : null; if (!mcp) return null;
  let p = null;
  try { p = toolPayload(await mcp.callTool(SKY_SERVER, "look_at_sky", { form: "radar" }, { cache: false })); } catch (e) { console.warn("radar", e && (e.code || e.message)); return null; }
  if (typeof p === "string") { try { p = JSON.parse(p); } catch (e) { return null; } }
  return p && p.kind === "radar" ? (p.none || p.wait ? p : { radar: p }) : null;
}
const lsRadarHere = () => { const w = here(); return isNum(w.lat) && w.lat > 20 && w.lat < 55 && w.lon > -130 && w.lon < -60; };

function lsRadarLeave() {
  clearTimeout(RAD.play); clearInterval(RAD.timer); cancelAnimationFrame(RAD.raf); cancelAnimationFrame(RAD.glide);
  Object.assign(RAD, { on: false, host: null, cv: null, doc: null, map: null, pics: [], grid: null, grids: null, at: 0, view: null, play: 0, raf: 0, timer: 0, asked: 0, asked1: false, err: "", note: "", say: null, art: null, marks: [], pick: 0, glide: 0, free: null }); TEAM.hour = false; SMALL.full = false; SMALL.home = true; lsEyeLeave(); lsDeepLeave(); lsShotLeave(); lsAheadLeave();
}
const lsRadarColumnLeave = columnLeave;
columnLeave = function (r) { lsRadarColumnLeave(r); if (RAD.on && !(r && r.sub === "radar")) lsRadarLeave(); };

// ---- getting it ready
async function lsRadarOpen() {
  const host = RAD.host, mine = () => RAD.host === host;
  try {
    for (let i = 0; ; i++) {
      const r = await lsRadarAsk(); if (!mine()) return;
      if (r && r.radar) { await lsRadarTake(r.radar, mine); break; }
      if (r && r.none) throw new Error("The national radar covers the lower 48 states, and this place is outside it.");
      if (!r || i >= 30) throw new Error("The radar isn't coming in right now. Please try again in a few minutes.");
      RAD.note = "Getting the last scans. This takes up to a minute."; lsRadarWords();
      await new Promise((ok) => setTimeout(ok, 4000)); if (!mine()) return;
    }
    RAD.timer = setInterval(() => {
      if (document.hidden || !mine()) return; lsRadarWords();
      if (Date.now() - RAD.asked >= RAD_EVERY - 5000) { RAD.asked = Date.now(); lsRadarAsk().then((r) => (r && r.radar && mine() && r.radar.at.at(-1) > RAD.doc.at.at(-1) ? lsRadarTake(r.radar, mine) : null)).catch(() => {}); }
    }, 30000);
  } catch (e) { if (mine()) { RAD.err = (e && e.message) || "The radar couldn't open."; RAD.note = ""; lsRadarWords(); } }
}
async function lsRadarTake(doc, mine) {
  const raw = Uint8Array.from(atob(doc.gz), (c) => c.charCodeAt(0)), size = doc.nx * doc.ny;
  const all = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer());
  if (!doc.at.length || all.length !== size * doc.at.length) throw new Error("The radar came in broken. Please try again.");
  const same = RAD.map && Math.abs(RAD.map.lat - doc.lat) < 0.02 && Math.abs(RAD.map.lon - doc.lon) < 0.02, map = same ? RAD.map : await lsSkyDoc("map-" + lsSkyKey(doc.lat, doc.lon)).catch(() => null); if (!mine()) return;
  const paint = new Uint32Array(256), px = (hex, a) => (a << 24 | parseInt(hex.slice(5, 7), 16) << 16 | parseInt(hex.slice(3, 5), 16) << 8 | parseInt(hex.slice(1, 3), 16)) >>> 0;
  paint[1] = px("#0a0f1c", 150); for (let i = 0; i < 8; i++) { paint[2 + 2 * i] = px(RAD_RAIN[i], 235); paint[3 + 2 * i] = px(RAD_SNOW[i], 235); }
  const pics = doc.at.map((t, i) => {
    const cv = h("canvas", { width: doc.nx, height: doc.ny }), g = cv.getContext("2d"), img = g.createImageData(doc.nx, doc.ny), out = new Uint32Array(img.data.buffer);
    for (let j = 0, from = i * size; j < size; j++) out[j] = paint[all[from + j]];
    g.putImageData(img, 0, 0); return cv;
  });
  const was = lsAheadNow() ? lsAheadNow().at : "", last = !RAD.doc || RAD.at >= RAD.pics.length - 1, seen = RAD.doc && RAD.doc.at[RAD.at], first = !RAD.doc;
  Object.assign(RAD, { doc, pics, grid: all.subarray(size * (doc.at.length - 1)), grids: (i) => all.subarray(size * i, size * (i + 1)), map, art: map && !same ? lsRadarPaths(map) : RAD.art, asked: Date.now(), note: "", say: null });
  RAD.at = last ? pics.length - 1 : Math.max(0, doc.at.indexOf(seen)); RAD.say = lsRadarSays(doc, RAD.grid); lsTeamTake(doc);
  if (first) RAD.view = { x: (doc.lon - doc.west) / doc.cell, y: (doc.north - doc.lat) / doc.cell, z: 1 };
  lsRadarWords(); lsRadarSoon(); lsAheadTrim(was); lsDeepGet(); lsAheadGet(); lsCallLoad(); lsCallGrade(); lsTeamAsk(); lsEyeOffer();
  if (first && pics.length > 1 && !matchMedia("(prefers-reduced-motion: reduce)").matches) lsRadarPlay(true);
}
/** The land's shapes as paths, in cells of the radar's grid. */
function lsRadarPaths(m) {
  const out = {};
  for (const k of ["land", "lakes", "lines", "roads"]) {
    const s = atob(m[k].p), v = new DataView(Uint8Array.from(s, (c) => c.charCodeAt(0)).buffer), p = new Path2D(); let at = 0;
    for (const n of m[k].n) { for (let i = 0; i < n; i++, at += 4) p[i ? "lineTo" : "moveTo"](v.getInt16(at, true) / m.fine, v.getInt16(at + 2, true) / m.fine); if (k === "land" || k === "lakes") p.closePath(); }
    out[k] = p;
  }
  return out;
}

// ---- what the newest scan says, in words
/** What falls at the place, or the nearest that does: {kind, level, km, toward}. A lone cell is often a bird or a wind farm, so four together count. */
function lsRadarSays(d, g) {
  const X = Math.round((d.lon - d.west) / d.cell - 0.5), Y = Math.round((d.north - d.lat) / d.cell - 0.5), wide = Math.cos(d.lat * Math.PI / 180) * d.cell * 111.195, tall = d.cell * 111.195;
  const at = (x, y) => (x < 0 || y < 0 || x >= d.nx || y >= d.ny ? 1 : g[y * d.nx + x]);
  const real = (x, y) => { let n = 0; for (let b = -1; b < 2; b++) for (let a = -1; a < 2; a++) if (at(x + a, y + b) > 1) n++; return n >= 4; };
  if (at(X, Y) === 1) return { unseen: true };
  let best = null;
  for (let y = 1; y < d.ny - 1; y++) for (let x = 1; x < d.nx - 1; x++) {
    const v = g[y * d.nx + x]; if (v < 2) continue;
    const e = (x - X) * wide, n = (Y - y) * tall, km = Math.hypot(e, n); if (best && km >= best.km || !real(x, y)) continue;
    best = { km, e, n, kind: v & 1 ? "snow" : "rain", level: (v >> 1) - 1 };
  }
  if (!best) return { none: Math.min(d.ny / 2 * tall, d.nx / 2 * wide) };
  best.toward = ["north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest"][Math.round((Math.atan2(best.e, best.n) * 180 / Math.PI + 360) / 45) % 8];
  return best;
}
function lsRadarLine() {
  const s = RAD.say, d = RAD.doc, town = str(d.place).split(",")[0], miles = (km) => Math.max(1, Math.round(km / 1.609344));
  if (s.unseen) return "The radar doesn't see " + town + " right now.";
  if (s.none) return "Nothing is falling within " + Math.floor(miles(s.none) / 10) * 10 + " miles of " + town + ".";
  if (s.km < 3) return cap(RAD_LEVEL[s.kind][s.level]) + " " + s.kind + " over " + town + ".";
  const m = miles(s.km); return "The nearest " + s.kind + " is " + m + (m === 1 ? " mile " : " miles ") + s.toward + " of " + town + ".";
}
function lsRadarWords() {
  const host = RAD.host; if (!host) return;
  const d = RAD.doc, words = host.querySelector(".sk-words"), pill = host.querySelector(".sk-pill"), bar = host.querySelector(".rd-bar"), age = d && (Date.now() - Date.parse(d.at.at(-1))) / 60000, m = d && model.minuteStrip();
  bar.hidden = !d;
  const p = d && lsAheadNow();
  words.replaceChildren(h("h1", RAD.err || (p ? lsAheadLine(p) : d ? lsRadarLine() : RAD.note || "Getting the radar…")), p ? h("p", h("span.rd-tag", "Forecast"), " made from the " + clock(AHEAD.doc.scan, d.tz) + " scan") : d && m && m.line ? h("p", str(m.line)) : "", d && age > 12 ? h("p", "This scan is " + Math.round(age) + " minutes old. Newer ones aren't coming in.") : "");
  pill.replaceChildren(d ? h("button.sk-btn.rd-about", { type: "button", "aria-haspopup": "dialog", "aria-label": "What this shows", onclick: lsRadarAbout }, h("span", "What this shows")) : "");
  if (d) { lsRadarTime(); lsTeamCard(); }
}
function lsRadarTime() {
  const d = RAD.doc, p = lsAheadNow(), t = Date.parse(p ? p.at : d.at[RAD.at]), when = clock(new Date(t).toISOString(), d.tz), ago = Math.round((Date.parse(d.at.at(-1)) - t) / 60000), slide = RAD.host.querySelector(".rd-bar input"), say = p ? lsAheadIn(p.at) : ago ? ago + " min earlier" : "newest scan";
  const stops = lsAheadStops(), lo = stops[0], hi = stops[stops.length - 1]; slide.min = lo; slide.max = hi; slide.value = stops[lsRadarAt()]; slide.setAttribute("aria-valuetext", when + ", " + say + (p ? ", forecast" : "")); slide.disabled = stops.length < 2;
  slide.parentNode.style.setProperty("--now", hi > lo ? String(-lo / (hi - lo)) : "1"); const bar = slide.closest(".rd-bar"); bar.classList.toggle("rd-more", hi > 0); bar.classList.toggle("rd-then", !!p);
  RAD.host.querySelector(".rd-time").replaceChildren(h("b", when), h("span", say));
}
/** Where the slider stands, counted over the scans and then the times ahead. */
const lsRadarAt = () => (RAD.ahead ? RAD.pics.length - 1 + RAD.ahead : RAD.at), lsRadarEnd = () => RAD.pics.length - 1 + AHEAD.pics.length;
/** The slider was moved to a minute: the nearest stop, and never the one it already stands on, or a key press would do nothing. */
function lsRadarSlide(v) {
  const stops = lsAheadStops(), at = lsRadarAt(); let k = 0; stops.forEach((m, i) => { if (Math.abs(m - v) < Math.abs(stops[k] - v)) k = i; });
  if (k === at && Math.abs(v - stops[at]) === 1) k = lsClamp(at + Math.sign(v - stops[at]), 0, stops.length - 1); lsRadarPlay(false); lsRadarStep(k);
}
function lsRadarAbout() {
  const d = RAD.doc, key = (list, what) => h("div.rd-key", h("b", what), h("span.rd-ramp", { "aria-hidden": "true" }, ...list.map((c) => h("i", { style: { background: c } }))), h("small", "Light"), h("small", "Heavy"));
  const mins = Math.round((Date.parse(d.at.at(-1)) - Date.parse(d.at[0])) / 60000);
  openSheet("The radar map", h("div.stack", key(RAD_RAIN, "Rain"), key(RAD_SNOW, "Snow"),
    h("p", "The last " + mins + " minutes of the national weather radar" + (mins < 50 ? ". It grows to an hour while you use Bluebird" : "") + ". Every picture is a real scan, about 4 minutes apart."),
    AHEAD.pics.length ? h("p", "Past the Now mark it is a forecast, a picture every 15 minutes. Code makes it from how the last hour moved, grew and faded, and from NOAA's storm model, with rules learned from " + num0(AHEAD.doc.learned) + " past storm maps. It can show rain forming or dying, but single storms are hard to place more than about an hour ahead.") : "",
    d.marks ? h("p", "The rings, arrows, times and every figure come from code, which follows the rain from scan to scan. An arrow is where something goes if it keeps its course. Breaks in the rain are the least sure. " + str(TEAM_SAYS.about)) : "",
    h("p", "Light snow on radar can dry up before it lands. Sleet and freezing rain show as rain, so check the forecast when it's near freezing. Dark gray is where the radar can't see."),
    h("p.small", "Radar: NOAA. Coasts and roads: Natural Earth. Towns: GeoNames.")));
}

// ---- drawing it
function lsRadarSoon() { if (!RAD.raf && RAD.cv) RAD.raf = requestAnimationFrame(lsRadarDraw); }
/** Pixels to a cell: across, and down (a degree of longitude is shorter than one of latitude). The view stays inside the map, but its foot may rise above the card that covers it. */
function lsRadarFit(W, H) {
  const d = RAD.doc, v = RAD.view, tall = 1 / Math.cos(d.lat * Math.PI / 180), least = Math.max(W / d.nx, H / (d.ny * tall)); v.z = lsClamp(v.z, lsTeamLeast(W, H), 8);
  const sx = least * v.z, sy = sx * tall; u = RAD.free || { l: 0, r: 0, t: 0, b: 0 }; v.x = lsClamp(v.x, (W / 2 - u.l) / sx, d.nx - (W / 2 - u.r) / sx); v.y = lsClamp(v.y, (H / 2 - u.t) / sy, d.ny - (H / 2 - Math.max(RAD.under, u.b)) / sy);
  return { sx, sy, ox: W / 2 - v.x * sx, oy: H / 2 - v.y * sy };
}
function lsRadarDraw() {
  RAD.raf = 0; const cv = RAD.cv, d = RAD.doc; if (!cv || !d || !cv.isConnected) return;
  const W = cv.clientWidth, H = cv.clientHeight, dpr = Math.min(devicePixelRatio || 1, 2); if (!W || !H) return;
  if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) { cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr); }
  const g = cv.getContext("2d"), f = lsRadarFit(W, H), p = lsAheadNow(); lsRadarPaint(g, W, H, dpr, f, RAD.at, p && p.cv);
  const taken = lsTeamDraw(g, W, H, f); if (lsSmall()) taken.push(...lsSmallTaken()); lsRadarNames(g, W, H, f, taken); lsEyeOver(g, f); lsShotOver(g, f);
}
/** The land and one scan on it, without a word: on the screen, and in the pictures Claude is shown (89-radareye.js). */
function lsRadarPaint(g, W, H, dpr, { sx, sy, ox, oy }, i, pic) {
  const d = RAD.doc, m = RAD.map, A = RAD.art, flat = () => g.setTransform(dpr, 0, 0, dpr, 0, 0);
  const land = () => { const kx = m.cell / d.cell, px = (m.west - d.west) / d.cell, py = (d.north - m.north) / d.cell; g.setTransform(dpr * sx * kx, 0, 0, dpr * sy * kx, dpr * (ox + px * sx), dpr * (oy + py * sy)); };
  const line = (p, color, width) => { g.strokeStyle = color; g.lineWidth = width / sx; g.stroke(p); };
  flat(); g.fillStyle = m ? "#0f1b33" : "#1b2947"; g.fillRect(0, 0, W, H); g.lineJoin = g.lineCap = "round";
  if (A) { land(); g.fillStyle = "#22304f"; g.fill(A.land); g.fillStyle = "#0f1b33"; g.fill(A.lakes); line(A.roads, "rgba(150,170,214,.3)", 1); }
  flat(); g.imageSmoothingEnabled = true; g.imageSmoothingQuality = "high"; const fade = lsDeepFade(); if (fade) { g.globalAlpha = fade; g.drawImage(pic || RAD.pics[i], ox, oy, d.nx * sx, d.ny * sy); g.globalAlpha = 1; } lsDeepOver(g, ox, oy, d.nx * sx, d.ny * sy);
  if (A) { land(); line(A.land, "rgba(214,226,255,.55)", 1.1); line(A.lakes, "rgba(214,226,255,.35)", 0.8); line(A.lines, "rgba(255,255,255,.5)", 1.3); }
  flat();
}
/** `taken`: the boxes the team's own labels stand in; a town's name never covers one. */
function lsRadarNames(g, W, H, { sx, sy, ox, oy }, taken) {
  const d = RAD.doc, m = RAD.map, x0 = (d.lon - d.west) / d.cell * sx + ox, y0 = (d.north - d.lat) / d.cell * sy + oy, home = str(d.place).split(",")[0];
  const free = (b) => taken.every((t) => b[0] > t[2] + 8 || b[2] < t[0] - 8 || b[1] > t[3] + 6 || b[3] < t[1] - 6), most = lsClamp(Math.round(W * H / 24000), 12, 40); let n = 0;
  g.textBaseline = "middle"; g.lineJoin = "round";
  g.font = "700 15px " + LS_RAD_FONT(); const hw = g.measureText(home).width; taken.push([x0 - 9, y0 - 9, x0 + 16 + hw, y0 + 9]);
  g.font = "600 13px " + LS_RAD_FONT(); g.textAlign = "left";
  for (const [name, tx, ty] of m ? m.towns : []) {
    const x = (m.west - d.west) / d.cell * sx + tx * m.cell / d.cell * sx + ox, y = (d.north - m.north) / d.cell * sy + ty * m.cell / d.cell * sy + oy; if (x < 8 || y < 8 || x > W - 60 || y > H - 8 || name === home) continue;
    const b = [x - 4, y - 8, x + 9 + g.measureText(name).width, y + 8]; if (b[2] > W - 4 || !free(b)) continue; taken.push(b);
    g.fillStyle = "#fff"; g.beginPath(); g.arc(x, y, 2.2, 0, 7); g.fill(); g.strokeStyle = "rgba(10,18,38,.85)"; g.lineWidth = 3.5; g.strokeText(name, x + 7, y); g.fillStyle = "#eef3ff"; g.fillText(name, x + 7, y);
    if (++n >= most) break;
  }
  g.fillStyle = "#fff"; g.strokeStyle = "#0a1a42"; g.lineWidth = 3; g.beginPath(); g.arc(x0, y0, 7, 0, 7); g.stroke(); g.fill(); g.fillStyle = "#1f5fd6"; g.beginPath(); g.arc(x0, y0, 4, 0, 7); g.fill();
  g.font = "700 15px " + LS_RAD_FONT(); g.lineWidth = 4; g.strokeStyle = "rgba(10,18,38,.9)"; g.strokeText(home, x0 + 13, y0); g.fillStyle = "#fff"; g.fillText(home, x0 + 13, y0);
}
const LS_RAD_FONT = () => getComputedStyle(document.body).fontFamily || "sans-serif";

// ---- playing it, and moving it about
function lsRadarStep(i) {
  const n = RAD.pics.length, k = lsClamp(i - n + 1, 0, AHEAD.pics.length), turn = !!k !== !!RAD.ahead || k !== RAD.ahead; if (k && !RAD.ahead) lsAheadClear();
  RAD.at = Math.min(i, n - 1); RAD.ahead = k; if (turn) lsRadarWords(); else lsRadarTime(); lsRadarSoon();
}
function lsRadarPlay(on) {
  clearTimeout(RAD.play); RAD.play = 0; const b = RAD.host.querySelector(".rd-play");
  b.replaceChildren(icon(on ? "stop" : "play", 22)); b.setAttribute("aria-label", on ? "Stop" : "Play the last hour"); RAD.host.classList.toggle("rd-playing", !!on); if (!on) return;
  const wait = () => (lsRadarAt() >= lsRadarEnd() ? RAD_HOLD : RAD.ahead ? RAD_THEN : RAD.at >= RAD.pics.length - 1 ? 700 : RAD_FRAME);
  const turn = () => { if (!RAD.host || !RAD.host.isConnected) { RAD.play = 0; return; } if (!document.hidden) lsRadarStep(lsRadarAt() >= lsRadarEnd() ? 0 : lsRadarAt() + 1); RAD.play = setTimeout(turn, wait()); };
  RAD.play = setTimeout(turn, Math.min(wait(), 700));
}
function lsRadarZoom(k, px, py) {
  if (!RAD.doc) return; const W = RAD.cv.clientWidth, H = RAD.cv.clientHeight, a = lsRadarFit(W, H), x = isNum(px) ? px : W / 2, y = isNum(py) ? py : H / 2, cx = (x - a.ox) / a.sx, cy = (y - a.oy) / a.sy;
  RAD.view.z = lsClamp(RAD.view.z * k, lsTeamLeast(W, H), 8); const b = lsRadarFit(W, H); SMALL.home = false; RAD.view.x = cx + (W / 2 - x) / b.sx; RAD.view.y = cy + (H / 2 - y) / b.sy; lsRadarSoon();
}
function lsRadarMove(dx, dy) { if (!RAD.doc) return; const f = lsRadarFit(RAD.cv.clientWidth, RAD.cv.clientHeight); SMALL.home = false; RAD.view.x -= dx / f.sx; RAD.view.y -= dy / f.sy; lsRadarSoon(); }
function lsRadarHost() {
  const cv = h("canvas.sk-cv", { "aria-hidden": "true" }), fingers = new Map(), stay = "button, a, input, .rd-bar, .rd-card"; let pinch = 0, tap = null;
  const slide = h("input", { type: "range", min: 0, max: 1, step: 1, value: 0, "aria-label": "Time on the map", oninput: () => lsRadarSlide(+slide.value) });
  const host = h("div.sk-stage.rd-stage", { id: "rd-stage", "data-keep": "radar", tabindex: "0", role: "application", "aria-label": "The radar map. Drag to move it; the arrow keys, plus and minus work too." }, cv,
    h("div.sk-top", h("a.ls-back", { href: "#dashboard" }, icon("back", 22), h("span", "Today")), h("div.sk-pill")), h("div.sk-words", { "aria-live": "polite" }, h("h1", "Getting the radar…")),
    h("div.rd-foot", h("div.rd-zoom", lsEyeButton(), lsShotButton(), lsDeepPick(), lsSmallChat(), h("button", { type: "button", "aria-label": "Zoom in", onclick: () => lsRadarZoom(1.6) }, "+"), h("button", { type: "button", "aria-label": "Zoom out", onclick: () => lsRadarZoom(1 / 1.6) }, "−")), lsTeamSwipe(h("div.rd-card", { hidden: "", "aria-live": "polite" })),
    h("div.rd-bar", { hidden: "" }, h("button.rd-play", { type: "button", "aria-label": "Play the last hour", onclick: () => lsRadarPlay(!RAD.play) }, icon("play", 22)), h("div.rd-slide", slide, h("i.rd-now", { "aria-hidden": "true" }, "Now")), h("div.rd-time"))));
  host.addEventListener("pointerdown", (e) => { if (e.target.closest(stay)) return; fingers.set(e.pointerId, [e.clientX, e.clientY]); tap = fingers.size === 1 ? [e.clientX, e.clientY] : null; if (lsEyePen("down", e, fingers.size)) tap = null; cancelAnimationFrame(RAD.glide); try { host.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } });
  host.addEventListener("pointermove", (e) => {
    const p = fingers.get(e.pointerId); if (!p) return; const n = fingers.size; fingers.set(e.pointerId, [e.clientX, e.clientY]);
    if (lsEyePen("move", e, n)) return;
    lsRadarMove((e.clientX - p[0]) / n, (e.clientY - p[1]) / n);
    if (n === 2) { const [a, b] = [...fingers.values()], far = Math.hypot(a[0] - b[0], a[1] - b[1]); if (pinch) lsRadarZoom(far / pinch, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2); pinch = far; }
  });
  const up = (e) => { if (fingers.has(e.pointerId) && lsEyePen("up", e, fingers.size)) tap = null; if (tap && e.type === "pointerup" && fingers.has(e.pointerId) && Math.hypot(e.clientX - tap[0], e.clientY - tap[1]) < 8) lsTeamTap(e.clientX, e.clientY); tap = null; fingers.delete(e.pointerId); pinch = 0; }; host.addEventListener("pointerup", up); host.addEventListener("pointercancel", up);
  host.addEventListener("wheel", (e) => { e.preventDefault(); lsRadarZoom(Math.exp(-lsClamp(e.deltaY, -60, 60) * 0.005), e.clientX, e.clientY); }, { passive: false });
  host.addEventListener("keydown", (e) => {
    if (lsTeamKey(e) || e.target !== host) return; if (e.key === "Escape" && !EYE.step && lsTeamOn()) { lsTeamPick(0); return; } if (e.key === "Escape" && EYE.step) { lsEyeStop(); return; } const by = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key];
    if (by) lsRadarMove(...by); else if (e.key === "+" || e.key === "=") lsRadarZoom(1.6); else if (e.key === "-") lsRadarZoom(1 / 1.6); else if (e.key === " " && RAD.doc) lsRadarPlay(!RAD.play); else return; e.preventDefault();
  });
  new ResizeObserver(lsRadarSoon).observe(host);
  return Object.assign(RAD, { on: true, host, cv }).host;
}
VIEWS.radar = () => {
  if (!RAD.on) { lsRadarHost(); setTimeout(lsRadarOpen, 0); }
  return h("div.pg-sky.pg-radar", RAD.host);
};
/** The way in: a small pill under Today's header, wherever the national radar reaches. */
const lsRadarNotes = lsNotes;
lsNotes = function () {
  const was = lsRadarNotes(); if (!lsRadarHere()) return was;
  const pill = h("a.ls-note.ls-radarnote", { href: "#radar" }, icon("rain", 20), "Radar map", icon("chevron", 16)); if (!was) return h("div.ls-notes", pill); was.append(pill); return was;
};
