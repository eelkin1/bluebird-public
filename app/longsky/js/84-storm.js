// ------------------------------------------------------------------ the Storm Table (#storm): the next storm, and the ways it could go
const ST = { key: "", host: null, cv: null, world: null, doc: null, ready: null, err: "", busy: false, way: 0, goal: null, from: 0, to: 0, play: false, again: false, raf: 0, last: 0, touched: 0, v: null, aim: null, labels: [], el: {}, chart: null };
const ST_RATE = 3.6;                       // hours of the storm in a second of playing
function lsStormCards() { return cardsUnder("now/storm/").map((c) => ({ card: c, p: obj(c.payload) })).filter((x) => isNum(x.p.lat) && !x.p.none && arr(x.p.ways).length && Date.parse(x.p.hide_after_utc) > Date.now()); }
/** The storm for a spot: by its key, or the one within five miles of a place. */
function lsStormFor(at) {
  if (typeof at === "string") return lsStormCards().find((x) => x.p.key === at) || null;
  return !at || !isNum(at.lat) ? null : lsStormCards().map((x) => [lsKm(x.p, at), x]).filter((x) => x[0] < 8).sort((a, b) => a[0] - b[0]).map((x) => x[1])[0] || null;
}
/** The way in, on Today. */
function lsStormNote() {
  const s = lsStormFor(here()); if (!s || s.p.matters === false) return null;
  const n = s.p.ways.length, day = zoned(new Date(obj(s.p.storm).pass_utc), s.p.tz, { weekday: "long" });
  return h("a.ls-note.ls-stormnote", { href: "#storm" }, `${day}'s storm: ${n < 2 ? "see it on the map" : ["", "", "two", "three", "four"][n] + " ways it could go"}`, icon("chevron", 16));
}
function lsStormQuiet() {
  const s = lsStormFor(here()); if (!s || s.p.matters !== false) return null;
  return h("div.ls-item", h("div", h("div.q", zoned(new Date(obj(s.p.storm).pass_utc), s.p.tz, { weekday: "long" }) + "'s storm"), h("div.small", "Few model runs bring you rain or wind from it."), h("a.link-ish", { href: "#storm" }, "See it on the map")));
}

function lsStormLeave() {
  cancelAnimationFrame(ST.raf); if (ST.world) { try { ST.world.destroy(); } catch (e) { /* gone */ } }
  Object.assign(ST, { key: "", host: null, cv: null, world: null, doc: null, ready: null, err: "", busy: false, way: 0, goal: null, play: false, again: false, raf: 0, last: 0, v: null, aim: null, labels: [], el: {}, chart: null });
}
const lsStormColumnLeave = columnLeave;
columnLeave = function (r) { lsStormColumnLeave(r); if (ST.key && !(r && r.sub === "storm" && (r.arg || "here") === ST.key)) lsStormLeave(); };

async function lsStormOpen(key, s) {
  ST.busy = true; const mine = () => ST.key === key;
  try {
    const [doc, map] = await Promise.all([loadScene(obj(s.p.index)), lsSkyDoc(str(s.p.map)), lsThree().catch(() => null)]); if (!mine()) return;
    ST.doc = doc; ST.way = doc.ways.reduce((a, w, i) => (w.pct > doc.ways[a].pct ? i : a), 0); const t0 = Date.parse(doc.start_utc); ST.from = (Date.parse(doc.window_utc[0]) - t0) / HOUR; ST.to = (Date.parse(doc.window_utc[1]) - t0) / HOUR;
    const now = (Date.now() - t0) / HOUR, pass = (i) => (isNum(doc.ways[i].hour) ? doc.ways[i].hour : (ST.from + ST.to) / 2);
    ST.v = { way: doc.ways.map((_, i) => +(i === ST.way)), h: lsClamp(Math.max(pass(ST.way) - 6, now), ST.from, ST.to), yaw: 0, tilt: 0, pace: 0, air: 1, hu: 0, wu: doc.ways.map(() => 0) }; ST.aim = { yaw: 0, tilt: 0 }; ST.touched = performance.now();
    try {
      if (window.THREE && window.BBStorm && map) {
        ST.ready = window.BBStorm.prepare(doc); ST.cv = h("canvas.st-cv", { "aria-hidden": "true" });
        const mids = ST.ready.ways.filter((w) => w.mid).map((w, i) => window.BBStorm.at(w.mid, pass(i))), mean = (k) => mids.reduce((a, m) => a + m[k], 0) / Math.max(1, mids.length);
        ST.look = [lsClamp(mean("x") * 0.006, -2.5, 2.5), lsClamp(-mean("y") * 0.006, -2.5, 2.5)];
        ST.world = window.BBStorm.world(ST.cv, ST.ready, map, { small: !lsWide(), lat: doc.lat, south: doc.lat < 0, from: ST.from }); ST.map = map;
      }
    } catch (e) { console.warn("storm table", e); ST.world = null; }
  } catch (e) { if (mine()) ST.err = (e && e.message) || "The storm couldn't open."; } finally { if (mine()) { ST.busy = false; render(false); lsStormFill(); } }
}

// ---- the page's pieces: made once, then only their words change, so a redraw never touches the picture
const lsStormHost = () => { if (!ST.host || !ST.host.isConnected) ST.host = document.querySelector('.st-stage[data-keep="storm-' + ST.key + '"]') || ST.host; return ST.host; };
function lsStormFill() {
  const host = lsStormHost(); if (!host || !host.isConnected) return;
  const sheet = host.querySelector(".st-sheet"), D = ST.doc;
  if (!D) { sheet.replaceChildren(h("h1", ST.err ? "The next storm" : "Setting up the map…"), h("p.st-sub", ST.err)); return; }
  const E = ST.el = {}, W = D.ways;
  E.ways = h("div.st-ways", { role: "group", "aria-label": "Ways the storm could go"}, ...W.map((w, i) => { const bar = h("i"); bar.style.setProperty("--w", w.pct + "%"); return h("button", { type: "button", onclick: () => { ST.way = i; lsStormSay(); } }, h("b", w.pct + "%"), h("small", w.short), bar); }));
  E.ways.style.setProperty("--n", W.length);
  const F = D.far, was = D.was && ["", "One way", "Two ways", "Three ways", "Four ways"][W.length] + " now. There " + (D.was === 1 ? "was one" : "were " + ["", "", "two", "three", "four"][D.was]) + " in the update before.", far = F && (F.pct ? `In about ${F.pct}% of runs it never comes near.` : `It never comes near in ${F.runs === 1 ? "one run" : F.runs + " runs"}.`);
  E.far = far || was ? h("p.st-far", [far, was].filter(Boolean).join(" ")) : null; E.h1 = h("h1"); E.sub = h("p.st-sub"); E.sum = h("div.st-sum"); E.when = h("strong"); E.note = h("span"); E.go = h("button.st-go", { type: "button", onclick: lsStormPlay });
  E.tl = h("div.st-tl", { role: "slider", tabindex: "0", "aria-label": "Time", "aria-valuemin": "0", "aria-valuemax": String(Math.round(ST.to - ST.from)) });
  sheet.replaceChildren(...(W.length > 1 ? [E.ways] : []), ...(E.far ? [E.far] : []), E.h1, E.sub, E.sum, h("div.st-time", h("div.st-head", E.when, E.note), E.go, E.tl));
  const seek = (e) => { const r = E.tl.getBoundingClientRect(); lsStormSeek(ST.from + lsClamp((e.clientX - r.left) / r.width, 0, 1) * (ST.to - ST.from)); }; let held = false;
  E.tl.addEventListener("pointerdown", (e) => { held = true; try { E.tl.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } seek(e); }); E.tl.addEventListener("pointermove", (e) => { if (held) seek(e); });
  for (const k of ["pointerup", "pointercancel"]) E.tl.addEventListener(k, () => { held = false; });
  E.tl.addEventListener("keydown", (e) => { const d = { ArrowRight: 3, ArrowLeft: -3 }[e.key]; if (d) { e.preventDefault(); lsStormSeek((ST.goal == null ? ST.v.h : ST.goal) + d); } });
  if (ST.world) lsStormMount(host); else host.querySelector(".st-lab").replaceChildren(h("p.st-nomap", "This device can't draw the map right now, so here it is in words."));
  lsStormSay(); lsStormSize();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (ST.doc === D) lsStormSize(); });
}
const lsStormIn = (m) => { const x = m / 0.0254; return x < 0.05 ? "0" : x.toFixed(1); };
const lsStormRuns = (D) => D.ways.reduce((a, w) => a + w.runs, 0) + (D.far ? D.far.runs : 0);
/** The words and numbers of the way on show. */
function lsStormSay() {
  const D = ST.doc, E = ST.el, w = D.ways[ST.way], q = obj(w.here), n = lsStormRuns(D), k = arr(D.model_runs).length, cell = (b, t, k) => h("div", h("b", b), k ? h("i." + k) : null, t);
  [...E.ways.children].forEach((b, i) => b.setAttribute("aria-pressed", String(i === ST.way)));
  E.h1.textContent = w.name; E.sub.textContent = `${w.runs} of ${n} model runs` + (k > 1 ? `, each center counting ${["", "", "half", "a third"][k] || "the same"}.` : ".");
  E.sum.replaceChildren(...[q.rain ? cell(lsStormIn(q.rain.p50) + " in", `rain, ${lsStormIn(q.rain.p10)} to ${lsStormIn(q.rain.p90)}`, "kr") : null, q.gust ? cell(5 * Math.round(q.gust.p50 / 0.44704 / 5) + " mph", "top gust") : null, q.snow ? cell(Math.round(q.snow.share * 100) + "%", "chance of 1 in snow", "ks") : null].filter(Boolean));
  if (!E.sum.childNodes.length) E.sum.append(h("div", "This way's rain and wind haven't come in yet."));
  E.note.textContent = q.six ? "Rain every 6 hours" : "";
  E.go.replaceChildren(icon(ST.play ? "stop" : "play", 20)); E.go.setAttribute("aria-label", ST.play ? "Stop" : "Play"); lsStormWake(true);
}
function lsStormPlay() { if (!ST.play && ST.v.h >= ST.to - 0.5) { ST.goal = ST.from; ST.again = true; } else { ST.play = !ST.play; ST.goal = null; ST.again = false; } lsStormSay(); }
function lsStormSeek(t) { const was = ST.play; ST.play = ST.again = false; ST.goal = lsClamp(t, ST.from, ST.to); if (was) lsStormSay(); else lsStormWake(true); }

/** The chart under it, which is the time slider too: the middle run's rain each six hours, and in pale the wettest tenth's. */
function lsStormChart() {
  const D = ST.doc, t = ST.el.tl, W = t.clientWidth, H = t.clientHeight, s = svgEl("svg", {}), t0 = Date.parse(D.start_utc), X = (x) => (x - ST.from) / (ST.to - ST.from) * W;
  const most = Math.max(0.1, ...D.ways.flatMap((w) => arr(obj(w.here).six).map((r) => r[2] / 0.0254))), step = [0.1, 0.25, 0.5, 1, 2, 4].find((k) => most / k <= 2.6) || 4, top = Math.max(most, step) * 1.06, Y = (m) => H - 20 - Math.min(1, m / 0.0254 / top) * (H - 26), any = D.ways.some((w) => arr(obj(w.here).six).length);
  if (any) for (let r = step; r <= top; r += step) { const e = svgEl("text", { x: W, y: Y(r * 0.0254) - 4, "text-anchor": "end" }); e.textContent = +r.toFixed(2) + " in"; s.append(svgEl("line", { x1: 0, x2: W, y1: Y(r * 0.0254), y2: Y(r * 0.0254), class: "g" }), e); }
  s.append(svgEl("line", { x1: 0, x2: W, y1: Y(0) + 0.5, y2: Y(0) + 0.5, class: "b" }));
  const n = Math.round((ST.to - ST.from) / 6), bars = []; for (let i = 0; i < n; i++) { const x = X(ST.from + i * 6) + 1.5, w = Math.max(1, W / n - 3), hi = svgEl("rect", { x, width: w, rx: 2, class: "hi" }), md = svgEl("rect", { x, width: w, rx: 2, class: "md" }); s.append(hi, md); bars.push([hi, md]); }
  // the days: a name where each begins, if there is room for it
  const day = (x) => lsYmd(t0 + x * HOUR, D.tz), marks = [[ST.from, 0]]; for (let x = Math.ceil(ST.from); x < ST.to; x++) if (day(x) !== day(x - 1) && x > ST.from) marks.push([x, 1]);
  marks.forEach(([x, line], i) => { const room = X(i + 1 < marks.length ? marks[i + 1][0] : ST.to) - X(x), full = lsWeekday(day(x)), e = svgEl("text", { x: X(x) + (line ? 4 : 0), y: H - 3 }); if (line) s.append(svgEl("line", { x1: X(x), x2: X(x), y1: 4, y2: H - 16, class: "d" })); if (room > 34) { e.textContent = room > full.length * 8 + 8 ? full : full.slice(0, 3); s.append(e); } });
  const head = svgEl("g", { class: "h" }); head.append(svgEl("line", { y1: 0, y2: H - 18 }), svgEl("circle", { cy: H - 20, r: 6 })); s.append(head); t.replaceChildren(s); ST.chart = { X, Y, bars, head, said: "" };
}
function lsStormTime() {
  const D = ST.doc, c = ST.chart, v = ST.v; if (!c) return; c.head.setAttribute("transform", `translate(${c.X(v.h).toFixed(2)})`);
  c.bars.forEach(([hi, md], i) => { let m = 0, p = 0; v.way.forEach((k, j) => { const r = arr(obj(D.ways[j].here).six)[i]; if (r) { m += k * r[1]; p += k * r[2]; } }); for (const [e, x] of [[md, m], [hi, p]]) { e.setAttribute("y", c.Y(x)); e.setAttribute("height", Math.max(0, c.Y(0) - c.Y(x))); } });
  const t = Date.parse(D.start_utc) + Math.round(v.h) * HOUR, said = lsWeekday(lsYmd(t, D.tz)) + ", " + lsShortTime(t, D.tz); if (said !== c.said) { c.said = said; ST.el.when.textContent = said; ST.el.tl.setAttribute("aria-valuenow", String(Math.round(v.h - ST.from))); ST.el.tl.setAttribute("aria-valuetext", said); }
}

function lsStormMount(host) {
  const old = host.querySelector("canvas"); if (old) old.replaceWith(ST.cv); else host.prepend(ST.cv);
  const lab = host.querySelector(".st-lab"), B = window.BBStorm, K = 0.01; lab.replaceChildren(); ST.labels = [];
  const add = (cls, x, y, long, short, rank) => { const e = h("span." + cls, long); lab.append(e); const o = { e, x, y, long, short: short || long, rank, op: 0 }; ST.labels.push(o); return o; };
  for (const m of [100, 200, 300]) { const a = -28 * Math.PI / 180; add("st-ring", Math.cos(a) * m * B.MI, Math.sin(a) * m * B.MI, m + " mi", "", 0.5); }
  for (const [n, x, y] of arr(ST.map.cities)) add("st-city", x, y, n, "", 1.5);
  for (const [n, s, x, y, r] of arr(ST.map.names)) add("st-state", x, y, n, s, r);
  ST.labels.sort((a, b) => a.rank - b.rank);
  const E = ST.el; E.home = h("span.st-home", str(ST.doc.place).split(",")[0] || "You"); E.L = h("b.st-L", "L"); E.p = h("strong"); E.d = h("span"); E.low = h("div.st-low", E.p, E.d); lab.append(E.home, E.L, E.low);
  if (host.dataset.ready) return; host.dataset.ready = "1"; let d = null;
  host.addEventListener("pointerdown", (e) => { if (!ST.world || e.target.closest("button, a, .st-sheet")) return; d = [e.clientX, e.clientY, ST.aim.yaw, ST.aim.tilt]; try { host.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } });
  host.addEventListener("pointermove", (e) => { if (!d) return; ST.aim.yaw = lsClamp(d[2] - (e.clientX - d[0]) * 0.004, -0.9, 0.9); ST.aim.tilt = lsClamp(d[3] + (e.clientY - d[1]) * 0.003, -0.35, 0.45); lsStormWake(true); });
  for (const k of ["pointerup", "pointercancel"]) host.addEventListener(k, () => { d = null; });
  host.addEventListener("keydown", (e) => { const s = e.target === host && { ArrowLeft: [0.12, 0], ArrowRight: [-0.12, 0], ArrowUp: [0, 0.1], ArrowDown: [0, -0.1] }[e.key]; if (s) { e.preventDefault(); ST.aim.yaw = lsClamp(ST.aim.yaw + s[0], -0.9, 0.9); ST.aim.tilt = lsClamp(ST.aim.tilt + s[1], -0.35, 0.45); lsStormWake(true); } });
}
function lsStormSize() {
  const host = lsStormHost(); if (!ST.doc || !host || !host.isConnected) return; const wide = lsWide(), box = (s) => { const n = host.querySelector(s); return n && n.getBoundingClientRect(); };
  for (const o of ST.labels) { const t = wide ? o.long : o.short; if (o.e.textContent !== t) o.e.textContent = t; o.w = o.e.offsetWidth; o.h = o.e.offsetHeight; }
  const E = ST.el; if (E.home) { E.hw = E.home.offsetWidth; E.hh = E.home.offsetHeight; E.lw = E.low.offsetWidth; E.lh = E.low.offsetHeight; }
  ST.sheet = box(".st-sheet"); ST.bar = box(".st-top"); lsStormChart(); lsStormWake(false);
}
/** The model step nearest the time on show, from the run's own path: the L glides, its label never says a number no model gave. */
function lsStormReal() { const t = arr(obj(ST.ready.ways[ST.way]).real); return t.length ? t.reduce((a, q) => (Math.abs(q[0] - ST.v.h) < Math.abs(a[0] - ST.v.h) ? q : a)) : null; }
/** Put the words over the picture. Two that would touch: the one that matters more stays, and the other fades. */
function lsStormLabels(s, dt, W, H) {
  const E = ST.el, B = window.BBStorm, put = (e, x, y) => { e.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px) translate(-50%,-50%)`; }, wide = lsWide(), top = wide ? H : ST.sheet.top, taken = [], [hx, hy] = ST.world.where(0, 0);
  put(E.home, hx - E.hw / 2 - 13, hy - 3); taken.push([hx - E.hw / 2 - 13, hy - 3, E.hw + 30, E.hh + 8]);
  const [lx, ly] = ST.world.where(s.x, s.y), q = lsStormReal(), mi = q ? Math.hypot(q[1], q[2]) / B.MI : 0, t1 = q ? `${Math.round(q[3])} mb at ${lsShortTime(Date.parse(ST.doc.start_utc) + q[0] * HOUR, ST.doc.tz)}` : "", t2 = !q ? "" : mi < 12 ? "over you" : `${Math.round(mi / 5) * 5} mi ${LS_ROSE[(Math.round(Math.atan2(q[1], q[2]) * 4 / Math.PI) + 8) % 8]} of you`;
  if (E.p.textContent !== t1) E.p.textContent = t1; if (E.d.textContent !== t2) E.d.textContent = t2;
  // beside the L, on whichever side has room; it slides across rather than jumps
  E.at = E.at == null ? 1 : E.at; const wants = E.want === -1 ? (lx + E.lw + 60 < W ? 1 : -1) : (lx + E.lw + 30 > W && lx > E.lw + 40 ? -1 : 1); E.want = wants; E.at = dt ? wants + (E.at - wants) * Math.exp(-dt * 6) : wants;
  const cx = lsClamp(lx + E.at * (E.lw / 2 + 22), E.lw / 2 + 8, W - E.lw / 2 - 8), cy = lsClamp(ly + E.lh * 0.45, ST.bar.bottom + E.lh / 2 + 4, top - E.lh / 2 - 8), under = wide && lx < ST.sheet.right + 16 && ly > ST.sheet.top - 16, on = under ? 0 : s.on; E.on = E.on == null || !dt ? on : on + (E.on - on) * Math.exp(-dt * 8);
  put(E.L, lx, ly); put(E.low, cx, cy); E.L.style.opacity = E.low.style.opacity = E.on.toFixed(3); if (s.on > 0.1) taken.push([cx, cy, E.lw + 8, E.lh + 8]);
  let fading = Math.abs(E.on - on) > 0.01 || Math.abs(E.at - wants) > 0.004;
  for (const o of ST.labels) {
    const [x, y] = ST.world.where(o.x, o.y), out = x < o.w / 2 + 4 || x > W - o.w / 2 - 4 || y < ST.bar.bottom + 8 || y > top - 14 || (wide && x - o.w / 2 < ST.sheet.right + 10 && y > ST.sheet.top - 14), hit = out || taken.some((b) => Math.abs(b[0] - x) < (b[2] + o.w) / 2 && Math.abs(b[1] - y) < (b[3] + o.h) / 2 - 2), to = hit ? 0 : 1;
    o.op = dt ? to + (o.op - to) * Math.exp(-dt * 7) : to; if (Math.abs(o.op - to) > 0.01) fading = true; put(o.e, x, y); o.e.style.opacity = o.op.toFixed(3); if (!hit) taken.push([x, y, o.w + 4, o.h]);
  }
  return fading;
}
function lsStormWake(touched) { if (touched) ST.touched = performance.now(); if (!ST.raf && ST.doc) { ST.last = 0; ST.raf = requestAnimationFrame(lsStormFrame); } }
const ST_STILL = window.matchMedia("(prefers-reduced-motion: reduce)"), ST_REST = 90000;        // the air slows to a stop when nobody has touched it for this long
function lsStormFrame(t) {
  ST.raf = 0; const host = lsStormHost(), v = ST.v; if (!ST.doc || !host || !host.isConnected) return;
  const first = !ST.last, dt = first ? 0 : Math.min(0.05, (t - ST.last) / 1000); ST.last = t; let move = first;
  const to = (a, b, s) => { const n = b + (a - b) * Math.exp(-dt * (ST_STILL.matches ? 60 : s)); if (Math.abs(n - b) < 0.0008) return b; move = true; return n; };
  // starts and stops gently (a damped spring), so a change of way or hour never lurches; [where, how fast]
  const spring = (x, u, b, k, eps) => { if (ST_STILL.matches || (Math.abs(x - b) < eps && Math.abs(u) < eps * k)) return x === b ? [b, 0] : ((move = true), [b, 0]); move = true; const e = Math.exp(-k * dt), d = x - b, c = u + k * d; return [b + (d + c * dt) * e, (u - k * c * dt) * e]; };
  v.way = v.way.map((x, i) => { const q = spring(x, v.wu[i], +(i === ST.way), 5, 0.0008); v.wu[i] = q[1]; return q[0]; }); v.yaw = to(v.yaw, ST.aim.yaw, 10); v.tilt = to(v.tilt, ST.aim.tilt, 10);
  if (ST.play) { v.pace = 1 + (v.pace - 1) * Math.exp(-dt * 3); v.h += dt * ST_RATE * v.pace; move = true; if (v.h >= ST.to) { v.h = ST.to; ST.play = false; v.pace = 0; lsStormSay(); } }
  else if (ST.goal != null) { v.pace = 0; [v.h, v.hu] = spring(v.h, v.hu, ST.goal, ST.again ? 5 : 9, 0.002); if (Math.abs(v.h - ST.goal) < (ST.again ? 0.15 : 0.001)) { v.hu = 0; ST.goal = null; if (ST.again) { ST.again = false; ST.play = true; lsStormSay(); } } }
  else if (v.pace > 0.01) { v.pace *= Math.exp(-dt * 6); v.h = Math.min(ST.to, v.h + dt * ST_RATE * v.pace); move = true; }        // it coasts to a stop
  const rest = ST_STILL.matches || (performance.now() - ST.touched > ST_REST && !ST.play); v.air = to(v.air, rest ? 0 : 1, 1.5);
  if (ST.world) {
    const W = host.clientWidth, H = host.clientHeight; if (!W || !H) return; const wide = lsWide(), s = ST.world.show(v.way, v.h);
    if (v.air) { if (first && !ST.warm) for (let i = 0; i < 60; i++) ST.world.blow(1 / 30); ST.warm = true; ST.world.blow(dt * v.air); move = true; }
    const spot = ST_STILL.matches && v.h + "/" + ST.way; if (spot && spot !== ST.blown) { ST.blown = ST.cv.dataset.air = spot; for (let i = 0; i < 40; i++) ST.world.blow(1 / 30); }
    ST.world.draw({ yaw: v.yaw, tilt: v.tilt, x: ST.look[0], z: ST.look[1], pitch: wide ? 56 : 60, dist: wide ? 35 : 44, dx: wide ? -W * 0.13 : 0, dy: wide ? 0 : (H - ST.sheet.top) / 2 - 14 }, W, H, Math.min(devicePixelRatio || 1, 2));
    if (lsStormLabels(s, dt, W, H)) move = true; ST.cv.dataset.drawn = "1";
  }
  lsStormTime(); if (move && !ST.raf) ST.raf = requestAnimationFrame(lsStormFrame);
}
window.addEventListener("resize", () => { if (ST.doc) lsStormSize(); }); document.addEventListener("visibilitychange", () => { if (ST.doc) lsStormWake(true); });

/** One tap away: what the odds are, which runs they come from, and what is only drawn. */
function lsStormSheet() {
  const D = ST.doc; if (!D) return; const n = lsStormRuns(D), T = D.tested, who = { ecmwf: "European", gefs: "American", geps: "Canadian" };
  openSheet("What this shows", h("div.stack",
    h("p", `The European, American and Canadian models each ran this storm many times, starting from slightly different weather. Code found the storm in ${n} runs and grouped the ones that take it past you in a similar place at a similar time.`),
    h("p", "Each percentage is the share of runs that go that way, with each of the three centers counting equally. It isn't Bluebird's own forecast."),
    h("p", "Often the runs spread out evenly. The ways are then parts of one spread, not separate tracks."),
    T ? h("p", `Checked on ${T.storms} storm forecasts from the last two winters. Ways given ${T.middle.to}% or more came true ${T.likely.happened}% of the time, and ways given under ${T.middle.from}% came true ${T.unlikely.happened}%. Ways in between came true ${T.middle.happened}% of the time${T.middle.flat ? `, whether the number was nearer ${T.middle.from} or ${T.middle.to}. So don't read much into 30 against 40` : ""}.`) : null,
    T ? h("p", `That check covers ${arr(T.places).join(" and ")}, October to March, with the American and European models. Anywhere else, or in summer, it is untested.`) : null,
    h("p", "The rain, wind and snow are for your spot. The first number is the middle run of that way. Eight in ten of its runs fall in the range beside it."),
    lsRows(...arr(D.model_runs).map((r) => lsRow(who[r.model] || r.model, zoned(new Date(r.cycle_utc), D.tz, { weekday: "long" }) + ", " + lsShortTime(Date.parse(r.cycle_utc), D.tz), "run started"))),
    h("p.small", "On the map: the lines join places with the same air pressure, every 4 millibars. Each dot is one run's storm. Teal is rain and purple is snow or ice, darker to lighter as it gets heavier. All of it comes from that way's middle run, every six hours. In between, the drawing glides with the storm. The moving streaks follow the wind that pressure would make.")));
}
VIEWS.storm = (key) => {
  key = str(key) || "here"; const s = lsStormFor(key === "here" ? here() : key);
  if (!s && !(ST.key === key && ST.doc)) return h("div.ls-page", h("div.ls-sheet", h("p.empty", "The models don't agree on a storm near you yet. When they do, and it matters where you are, it opens from Today. "), h("a.btn", { href: "#dashboard" }, "Back to Today")));
  if (ST.key !== key) {
    lsStormLeave(); ST.key = key;
    ST.host = h("div.st-stage", { "data-keep": "storm-" + key, tabindex: "0", role: "application", "aria-label": "Map of the next storm. Drag or use the arrow keys to turn it." }, h("div.st-lab", { "aria-hidden": "true" }), h("div.st-top", h("a.ls-back", { href: "#dashboard" }, icon("back", 22), "Today"), h("button.ls-pill", { type: "button", "aria-haspopup": "dialog", onclick: lsStormSheet }, "What this shows")), h("div.st-sheet", h("h1", "Setting up the map…")));
    lsStormOpen(key, s);
  }
  return h("div.pg-storm", ST.host);
};
