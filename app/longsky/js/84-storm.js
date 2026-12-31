// ------------------------------------------------------------------ Storms (#storm): every coming storm, one at a time, and the ways it could go
const ST = { key: "", there: "", pick: null, turn: 0, host: null, cv: null, world: null, doc: null, ready: null, err: "", busy: false, way: 0, model: 0, dots: false, goal: null, from: 0, to: 0, play: false, again: false, raf: 0, last: 0, touched: 0, v: null, aim: null, labels: [], el: {}, chart: null };
const ST_RATE = 3.6;                       // hours of the storm in a second of playing
/** The spots with storms ahead: {card, storms, p}, `p` being the one to open first: the soonest that brings the spot weather, or else the soonest. */
function lsStormCards() {
  return cardsUnder("now/storm/").map((c) => { const q = obj(c.payload), { more, ...first } = q;
    const storms = q.none || !isNum(q.lat) ? [] : [first, ...arr(more).map((m) => ({ key: q.key, place: q.place, lat: q.lat, lon: q.lon, tz: q.tz, map: q.map, ...m }))].map(({ at, ...m }) => (at ? { ...m, map: at.map, tz: at.tz, there: str(at.place) } : m)).filter((p) => arr(p.ways).length && Date.parse(p.hide_after_utc) > Date.now());
    return { card: c, storms, p: storms.find((p) => p.matters !== false) || storms[0] }; }).filter((x) => x.p);
}
const lsStormPass = (p) => Date.parse(obj(p.storm).pass_utc);
/** The storms for a spot: by its key, or the one within five miles of a place. */
function lsStormFor(at) {
  if (typeof at === "string") return lsStormCards().find((x) => x.p.key === at) || null;
  return !at || !isNum(at.lat) ? null : lsStormCards().map((x) => [lsKm(x.p, at), x]).filter((x) => x[0] < 8).sort((a, b) => a[0] - b[0]).map((x) => x[1])[0] || null;
}
const lsStormThere = (p, before) => (p && p.there ? before + p.there.split(",")[0] : "");
/** The way in, on Today. */
function lsStormNote() {
  const s = lsStormFor(here()); if (!s || s.p.matters === false) return null;
  const n = s.p.early ? 1 : s.p.ways.length, day = zoned(new Date(obj(s.p.storm).pass_utc), s.p.tz, { weekday: "long" });
  return h("a.ls-note.ls-stormnote", { href: "#storm" }, `${day}'s storm${lsStormThere(s.p, " in ")}: ${n < 2 ? "see it on the map" : ["", "", "two", "three", "four"][n] + (s.p.there ? " ways" : " ways it could go")}`, icon("chevron", 16));
}
function lsStormQuiet() {
  const s = lsStormFor(here()); if (!s || s.p.matters !== false) return null;
  return h("div.ls-item", h("div", h("div.q", zoned(new Date(obj(s.p.storm).pass_utc), s.p.tz, { weekday: "long" }) + "'s storm" + lsStormThere(s.p, " in ")), h("div.small", "Few model runs bring you rain or wind from it."), h("a.link-ish", { href: "#storm" }, "See it on the map")));
}

function lsStormLeave() {
  cancelAnimationFrame(ST.raf); if (ST.world) { try { ST.world.destroy(); } catch (e) { /* gone */ } }
  Object.assign(ST, { key: "", pick: null, turn: ST.turn + 1, host: null, cv: null, world: null, doc: null, ready: null, err: "", busy: false, way: 0, model: 0, dots: false, more: null, goal: null, play: false, again: false, raf: 0, last: 0, v: null, aim: null, labels: [], el: {}, chart: null });
}
const lsStormColumnLeave = columnLeave;
columnLeave = function (r) { lsStormColumnLeave(r); if (ST.key && !(r && r.sub === "storm" && (r.arg || "here") === ST.key)) lsStormLeave(); };

/** Reads a storm and builds its picture; the one on show stays until this one is ready, then they cross over. */
async function lsStormOpen(key, p) {
  const turn = ++ST.turn, mine = () => ST.key === key && ST.turn === turn, there = lsStormThere(p, ""), old = ST.doc && { cv: ST.cv, world: ST.world }, host = lsStormHost(), began = performance.now();
  ST.busy = true; ST.err = ""; if (old && host) host.classList.add("st-swap");
  try {
    const [doc, map] = await Promise.all([loadScene(obj(p.index)), lsSkyDoc(str(p.map)), lsThree().catch(() => null)]); if (!mine()) return;
    if (old) await new Promise((f) => setTimeout(f, Math.max(0, 260 - (performance.now() - began)))); if (!mine()) return;      // the words have faded out by now
    cancelAnimationFrame(ST.raf); Object.assign(ST, { raf: 0, last: 0, world: null, cv: null, doc: null, ready: null, goal: null, play: false, again: false, labels: [], el: {}, chart: null, warm: false, blown: null });
    ST.doc = doc; ST.p = p; ST.more = null; ST.model = 0; ST.there = there; ST.way = doc.ways.reduce((a, w, i) => (w.pct > doc.ways[a].pct ? i : a), 0); const t0 = Date.parse(doc.start_utc); ST.from = (Date.parse(doc.window_utc[0]) - t0) / HOUR; ST.to = (Date.parse(doc.window_utc[1]) - t0) / HOUR;
    const now = (Date.now() - t0) / HOUR, pass = (i) => (isNum(doc.ways[i].hour) ? doc.ways[i].hour : (ST.from + ST.to) / 2);
    const views = doc.ways.length * lsStormModels(doc).length; ST.v = { view: Array.from({ length: views }, (_, i) => +(i === ST.way)), dots: 0, h: lsClamp(Math.max(pass(ST.way) - 6, now), ST.from, ST.to), yaw: 0, tilt: 0, pace: 0, air: 1, hu: 0, wu: Array(views).fill(0) }; ST.aim = { yaw: 0, tilt: 0 }; ST.touched = performance.now();
    try {
      if (window.THREE && window.BBStorm && map) {
        ST.ready = window.BBStorm.prepare(doc); ST.cv = h("canvas.st-cv", { "aria-hidden": "true" });
        const mids = ST.ready.views.filter((v) => v.mid && !v.model).map((v) => window.BBStorm.at(v.mid.t, pass(v.way))), mean = (k) => mids.reduce((a, m) => a + m[k], 0) / Math.max(1, mids.length);
        ST.look = [lsClamp(mean("x") * 0.006, -2.5, 2.5), lsClamp(-mean("y") * 0.006, -2.5, 2.5)];
        ST.world = window.BBStorm.world(ST.cv, ST.ready, map, { small: !lsWide(), lat: doc.lat, south: doc.lat < 0, from: ST.from }); ST.map = map;
      }
    } catch (e) { console.warn("storm table", e); ST.world = null; }
  } catch (e) { if (mine()) { ST.err = (e && e.message) || "The storm couldn't open."; if (old) Object.assign(ST, { doc: null, world: null, cv: null }); } } finally {
    if (mine()) { ST.busy = false; render(false); lsStormFill(); if (old) lsStormCross(old); } else if (old && old.world && ST.world !== old.world && !old.cv.isConnected) { try { old.world.destroy(); } catch (e) { /* gone */ } }
  }
}
/** The new picture fades in over the old one, and the words after it. */
function lsStormCross(old) {
  const host = lsStormHost(); if (!host) return; const cv = ST.cv; if (old.cv && cv && ST.world) { cv.classList.add("st-new"); cv.before(old.cv); void cv.offsetWidth; cv.classList.remove("st-new"); } else if (old.cv) old.cv.remove();
  host.classList.remove("st-swap"); setTimeout(() => { if (old.cv) old.cv.remove(); if (old.world) try { old.world.destroy(); } catch (e) { /* gone */ } }, 750);
}

// ---- which storm
function lsStormPicked(x) { const near = ST.pick == null ? null : x.storms.map((p) => [Math.abs(lsStormPass(p) - ST.pick), p]).sort((a, b) => a[0] - b[0])[0]; return near && near[0] < 24 * HOUR ? near[1] : x.p; }
function lsStormChoose(p) { if (Math.abs(lsStormPass(p) - ST.pick) < 1000 && !ST.err) return; ST.pick = lsStormPass(p); lsStormPick(lsStormFor(ST.key === "here" ? here() : ST.key)); lsStormOpen(ST.key, p); }
/** The buttons at the top, one for each storm ahead. */
function lsStormPick(x) {
  const nav = ST.host && ST.host.querySelector(".st-pick"); if (!nav || !x) return; const on = lsStormPicked(x), day = (p, o) => zoned(new Date(obj(p.storm).pass_utc), p.tz, o), date = (p) => day(p, { weekday: "short" }) + ", " + day(p, { month: "short" }) + " " + day(p, { day: "numeric" });
  const words = x.storms.map((p) => [date(p), x.storms.filter((q) => date(q) === date(p)).length > 1 ? day(p, { hour: "numeric" }) : p.early ? "Early look" : p.ways.length < 2 ? "One way" : ["", "", "Two", "Three", "Four"][p.ways.length] + " ways", String(p === on)]), said = JSON.stringify(words);
  if (nav.dataset.said !== said) { nav.dataset.said = said; const had = nav.contains(document.activeElement) && [...nav.children].indexOf(document.activeElement), left = nav.scrollLeft; nav.replaceChildren(...x.storms.map((p, i) => h("button", { type: "button", "aria-pressed": words[i][2], onclick: () => lsStormChoose(p) }, h("b", words[i][0]), h("small", words[i][1])))); nav.scrollLeft = left; if (had !== false && nav.children[had]) nav.children[had].focus(); }
}

// ---- the page's pieces: made once, then only their words change, so a redraw never touches the picture
const lsStormHost = () => { if (!ST.host || !ST.host.isConnected) ST.host = document.querySelector('.st-stage[data-keep="storm-' + ST.key + '"]') || ST.host; return ST.host; };
function lsStormFill() {
  const host = lsStormHost(); if (!host || !host.isConnected) return;
  const sheet = host.querySelector(".st-sheet"), D = ST.doc;
  if (!D) { host.querySelectorAll(".st-key").forEach((k) => k.remove()); sheet.replaceChildren(h("h1", ST.err ? "The next storm" : "Setting up the map…"), h("p.st-sub", ST.err)); return; }
  const E = ST.el = {}, W = D.ways;
  E.ways = h("div.st-ways", { role: "group", "aria-label": "Ways the storm could go"}, ...W.map((w, i) => { const bar = h("i"); bar.style.setProperty("--w", w.pct + "%"); return h("button", { type: "button", onclick: () => { ST.way = i; lsStormSay(); } }, h("b", w.pct + "%"), h("small", w.short), bar); }));
  E.ways.style.setProperty("--n", W.length);
  const M = lsStormModels(D); E.models = M.length > 1 ? h("div.st-models", { role: "group", "aria-label": "Which model" }, ...M.map((m, i) => h("button", { type: "button", onclick: () => lsStormModel(i) }, h("b", m ? ST_MODEL[m.model] : `All ${M.length - 1}`), h("small", m ? lsStormSays(D, m) : "Blended")))) : null;
  const F = D.early ? null : D.far, was = D.was && ["", "One way", "Two ways", "Three ways", "Four ways"][W.length] + " now. There " + (D.was === 1 ? "was one" : "were " + ["", "", "two", "three", "four"][D.was]) + " in the update before.", far = F && (F.pct ? `In about ${F.pct}% of runs it never comes near.` : `It never comes near in ${F.runs === 1 ? "one run" : F.runs + " runs"}.`);
  E.far = far || was ? h("p.st-far", [far, was].filter(Boolean).join(" ")) : null; E.h1 = h("h1"); E.sub = h("p.st-sub"); E.sum = h("div.st-sum"); E.wait = h("p.st-wait", { role: "status", hidden: "" }); E.team = h("button.st-team", { type: "button", "aria-haspopup": "dialog", hidden: "", onclick: lsStormTeamSheet }); E.when = h("strong"); E.note = h("span"); E.go = h("button.st-go", { type: "button", onclick: lsStormPlay });
  E.tl = h("div.st-tl", { role: "slider", tabindex: "0", "aria-label": "Time", "aria-valuemin": "0", "aria-valuemax": String(Math.round(ST.to - ST.from)) });
  sheet.replaceChildren(...(E.models ? [E.models] : []), ...(W.length > 1 ? [E.ways] : []), ...(E.far ? [E.far] : []), E.h1, E.sub, E.sum, E.wait, E.team, ...lsStormTrend(), h("div.st-time", h("div.st-head", E.when, E.note), E.go, E.tl), creditLine());
  const seek = (e) => { const r = E.tl.getBoundingClientRect(); lsStormSeek(ST.from + lsClamp((e.clientX - r.left) / r.width, 0, 1) * (ST.to - ST.from)); }; let held = false;
  E.tl.addEventListener("pointerdown", (e) => { held = true; try { E.tl.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } seek(e); }); E.tl.addEventListener("pointermove", (e) => { if (held) seek(e); });
  for (const k of ["pointerup", "pointercancel"]) E.tl.addEventListener(k, () => { held = false; });
  E.tl.addEventListener("keydown", (e) => { const d = { ArrowRight: 3, ArrowLeft: -3 }[e.key]; if (d) { e.preventDefault(); lsStormSeek((ST.goal == null ? ST.v.h : ST.goal) + d); } });
  if (ST.world) lsStormMount(host); else host.querySelector(".st-lab").replaceChildren(h("p.st-nomap", "This device can't draw the map right now, so here it is in words."));
  lsStormSay(); lsStormSize();
  lsStormPick(lsStormFor(ST.key === "here" ? here() : ST.key)); if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (ST.doc === D) lsStormSize(); });
}
const lsStormIn = (m) => { const x = m / 0.0254; return x < 0.05 ? "0" : x.toFixed(1); };
const lsStormRuns = (D) => D.ways.reduce((a, w) => a + w.runs, 0) + (D.far ? D.far.runs : 0);

const ST_MODEL = { ecmwf: "European", gefs: "American", geps: "Canadian" };
/** What can be picked: null for all of them, then each model; only null when the storm comes from one. */
const lsStormModels = (D) => [null, ...(arr(D.models).length > 1 ? D.models : [])];
/** Where a way goes, in two words: "Out to sea". */
const lsStormGoes = (w) => { const x = str(w.short).split(", ")[0].replace(/^To the /, ""); return x[0].toUpperCase() + x.slice(1); };
/** What a model says by itself, under its name: the way most of its runs go. */
const lsStormSays = (D, m) => {
  if (m.most === "far") return "Never near"; if (m.most == null) return "Split"; if (D.ways.length < 2) return `${D.ways[0].by[m.model].runs} of ${m.runs}`;
  const w = D.ways[m.most], alike = D.ways.filter((q) => q !== w && lsStormGoes(q) === lsStormGoes(w)); if (!alike.length) return lsStormGoes(w);
  const [day, part] = str(w.short).split(", ").pop().split(" "); return alike.some((q) => str(q.short).split(", ").pop().split(" ")[0] === day) ? part[0].toUpperCase() + part.slice(1) : zoned(new Date(w.pass_utc), D.tz, { weekday: "long" });
};
const lsStormView = () => ST.model * ST.doc.ways.length + ST.way;
/** The way on show as the model picked has it: how many of its runs, their numbers and their cone. */
function lsStormPart(i) { const w = ST.doc.ways[i], m = lsStormModels(ST.doc)[ST.model]; return m ? obj(obj(w.by)[m.model]) : w; }
/** Picks a model, and the way most of its runs go: that is what it says. */
function lsStormModel(i) {
  const D = ST.doc, m = lsStormModels(D)[i]; ST.model = i;
  if (m) { const n = D.ways.map((w) => obj(obj(w.by)[m.model]).runs || 0); ST.way = n.reduce((a, x, k) => (x > n[a] ? k : a), 0); lsStormMore(); }
  lsStormSay();
}
function lsStormBare() {
  const v = ST.ready && ST.world && ST.ready.views[lsStormView()]; if (!v || !v.mid) return "";
  if (v.wx) return ST.v.h > v.wx.to ? "This run ends here, so the map has no rain after it." : "";
  return ST.more === "asked" ? "Getting this model's rain for the map…" : "This map's rain isn't in yet. That doesn't mean it's dry.";
}
function lsStormWait() { const e = ST.el.wait, said = e ? lsStormBare() : ""; if (e && e.textContent !== said) { e.textContent = said; e.hidden = !said; } }
function lsStormMore() {
  const p = ST.p, doc = ST.doc, turn = ST.turn; if (ST.more || !ST.world || !obj(p.model_index).parts) return; ST.more = "asked";
  loadScene(p.model_index).then((q) => { if (ST.doc !== doc || ST.turn !== turn) return; window.BBStorm.weather(ST.ready, q, performance.now()); ST.more = "in"; lsStormWait(); lsStormWake(true); }).catch(() => { if (ST.doc === doc) { ST.more = null; lsStormWait(); } });
}
/** The words and numbers of the way on show. */
function lsStormSay() {
  const D = ST.doc, E = ST.el, w = D.ways[ST.way], M = lsStormModels(D), m = M[ST.model], part = lsStormPart(ST.way), q = obj(part.here), n = lsStormRuns(D), k = arr(D.model_runs).length, who = m && ST_MODEL[m.model], cell = (b, t, k) => h("div", h("b", b), k ? h("i." + k) : null, t);
  if (E.models) [...E.models.children].forEach((b, i) => b.setAttribute("aria-pressed", String(i === ST.model)));
  E.ways.classList.toggle("st-count", !!m);
  [...E.ways.children].forEach((b, i) => { const x = lsStormPart(i).runs || 0; b.setAttribute("aria-pressed", String(i === ST.way)); b.firstChild.textContent = m ? `${x} of ${m.runs}` : D.ways[i].pct + "%"; b.lastChild.style.setProperty("--w", (m ? 100 * x / m.runs : D.ways[i].pct) + "%"); });
  const spot = ST.there || "you", few = m && (part.runs || 0) < 5, only = k === 1 && ST_MODEL[D.model_runs[0].model];
  E.h1.textContent = w.name;
  // on a phone the button above already names the way and the map needs the room, so the line under it is short there
  const runs = m ? (part.runs ? `${few ? "Only " : ""}${part.runs} of the ${who} model's ${m.runs} runs ${part.runs === 1 ? "goes" : "go"} this way.` : `None of the ${who} model's ${m.runs} runs go this way.`)
    : D.early ? `${w.runs} of ${n} ${only ? only + " " : ""}model runs bring a storm near ${spot} around then.` : `${w.runs} of ${n} ${k > 1 ? "" : only + " "}runs go this way.`;
  E.sub.replaceChildren(...(ST.there ? [h("span.st-mac", `For ${ST.there}, where your plans put you by then. `)] : []), runs, D.early ? " It's too early for odds." : "", ...(!m && !D.early && k > 1 ? [h("span.st-mac", ` The ${k === 2 ? "two" : "three"} models are blended, each counting ${k === 2 ? "half" : "a third"}.`)] : []));
  E.sum.replaceChildren(...[q.rain ? cell(lsStormIn(q.rain.p50) + " in", `rain, ${lsStormIn(q.rain.p10)} to ${lsStormIn(q.rain.p90)}`, "kr") : null, q.gust ? cell(5 * Math.round(q.gust.p50 / 0.44704 / 5) + " mph", "top gust") : null, q.snow && !D.early ? cell(Math.round(q.snow.share * 100) + "%", "chance of 1 in snow", "ks") : null].filter(Boolean));
  if (!E.sum.childNodes.length) E.sum.append(h("div", few ? `Too few ${who} runs to say what it would bring.` : "This way's rain and wind haven't come in yet."));
  E.note.textContent = q.six ? "Rain every 6 hours" : "";
  lsStormWait(); lsStormKey(); lsStormTeamRow();
  E.go.replaceChildren(icon(ST.play ? "stop" : "play", 20)); E.go.setAttribute("aria-label", ST.play ? "Stop" : "Play"); lsStormWake(true);
}
/** The key on the map: what the cone is and how many runs keep to it. A tap shows each run as a dot. */
function lsStormKey() {
  const E = ST.el; if (!E.key) return; const part = lsStormPart(ST.way), c = part.cone, m = lsStormModels(ST.doc)[ST.model], n = part.runs || 0, who = m ? ST_MODEL[m.model] + " " : "";
  const [a, b] = c ? ["Where the center could go", `${c.inside} of ${c.of} runs stay inside. ` + (ST.dots ? "Hide the runs" : "Show the runs")]
    : !n ? [`No ${who}runs go this way`, ""] : n < 5 ? [n === 1 ? `Only one ${who}run goes this way` : `Only ${n} ${who}runs go this way`, "Too few to draw a cone"] : ["These runs are too far apart for a cone", "Each dot is one run"];
  E.key.hidden = !m && c === undefined;          // a table made before there were cones
  E.key.firstChild.hidden = !c; E.key.disabled = !c; E.key.setAttribute("aria-pressed", String(!!c && ST.dots)); E.key.lastChild.replaceChildren(h("b", a), ...(b ? [h("small", b)] : [])); ST.keyBox = E.key.getBoundingClientRect();
}

// ---- the team's take (now/stormteam/<spot>, bb/stormteam.py): two forecasters' words on this storm, and the way each expects
/** How each model's own storm has moved from run to run (85-stormtrend.js, when it is there): a row on the panel, or its words in the sheet. */
function lsStormTrend(sheet) { try { const n = typeof stormTrend === "function" && ST.p ? stormTrend(ST.p, !!sheet) : null; return n ? [n] : []; } catch (e) { console.warn("storm trend", e); return []; } }
/** What the team said of the storm on show, unless it has moved to another time since. */
function lsStormTeam() {
  const x = lsStormFor(ST.key === "here" ? here() : ST.key), c = x && obj(payload("now/stormteam/" + x.p.key)); if (!c || !ST.doc) return null;
  const at = lsStormPass(ST.doc), s = arr(c.storms).find((q) => Math.abs(Date.parse(q.pass_utc) - at) <= 15 * HOUR && q.early === !!ST.doc.early && arr(q.takes).length);
  return s ? { s, c } : null;
}
const lsStormPickName = (s, t) => (isNum(t.pick) && s.ways[t.pick] ? str(s.ways[t.pick].name) : "");
/** One line on the sheet: who agrees on what. A tap opens their words. */
function lsStormTeamRow() {
  const E = ST.el, got = lsStormTeam(); if (!E.team) return; E.team.hidden = !got; if (!got) return;
  const names = got.s.takes.map((t) => lsStormPickName(got.s, t)).filter(Boolean), one = new Set(names).size === 1;
  const said = !names.length ? "What to make of it this far out" : one ? "Expects: " + names[0] : "They're split: see what each expects"; if (E.team.dataset.said === said) return; E.team.dataset.said = said;
  E.team.replaceChildren(h("span.st-birds", { "aria-hidden": "true" }, ...got.s.takes.map((t) => lsBird(SEAT_BIRD[t.seat], 30))), h("span", h("b", "The team's take"), h("small", said)), icon("chevron", 16));
}
function lsStormTeamSheet() {
  const got = lsStormTeam(); if (!got) return; const { s, c } = got, D = ST.doc, fav = Math.max(...D.ways.map((w) => w.pct)), top = D.ways.filter((w) => w.pct === fav);
  openSheet("The team's take", h("div.stack",
    ...s.takes.map((t) => { const p = lsStormPickName(s, t); return h("section.st-take", h("div.st-who", lsBird(SEAT_BIRD[t.seat], 44), h("div", h("strong", str(t.name)), p ? h("div.small", `Expects: ${p}` + ({ "toss-up": " (a toss-up)", leaning: " (leaning)", confident: " (confident)" }[t.sure] || "")) : null)), h("p", str(t.take)), h("p.st-watch", h("b", "What to watch: "), str(t.watch))); }),
    h("p.small", (D.early ? "It's too early for them to pick a way. " : (top.length === 1 ? `Most model runs: ${top[0].name}, ${top[0].pct}%. ` : "") + "Their picks are checked once the storm has passed, on the Scorecard. ") + `Written ${zoned(new Date(c.made_utc), D.tz, { weekday: "long" })}, ${lsShortTime(Date.parse(c.made_utc), D.tz)}.`)));
}
function lsStormPlay() { if (!ST.play && ST.v.h >= ST.to - 0.5) { ST.goal = ST.from; ST.again = true; } else { ST.play = !ST.play; ST.goal = null; ST.again = false; } lsStormSay(); }
function lsStormSeek(t) { const was = ST.play; ST.play = ST.again = false; ST.goal = lsClamp(t, ST.from, ST.to); if (was) lsStormSay(); else lsStormWake(true); }

/** What each view brings: all models together for each way, then each model's own. */
const lsStormHeres = () => lsStormModels(ST.doc).flatMap((m) => ST.doc.ways.map((w) => (m ? obj(obj(w.by)[m.model]).here : w.here)));
/** The chart under it, which is the time slider too: the middle run's rain each six hours, and in pale the wettest tenth's. */
function lsStormChart() {
  const D = ST.doc, t = ST.el.tl, W = t.clientWidth, H = t.clientHeight, s = svgEl("svg", {}), t0 = Date.parse(D.start_utc), X = (x) => (x - ST.from) / (ST.to - ST.from) * W;
  const most = Math.max(0.1, ...lsStormHeres().flatMap((w) => arr(obj(w).six).map((r) => r[2] / 0.0254))), step = [0.1, 0.25, 0.5, 1, 2, 4].find((k) => most / k <= 2.6) || 4, top = Math.max(most, step) * 1.06, Y = (m) => H - 20 - Math.min(1, m / 0.0254 / top) * (H - 26), any = lsStormHeres().some((w) => arr(obj(w).six).length);
  if (any) for (let r = step; r <= top; r += step) { const e = svgEl("text", { x: W, y: Y(r * 0.0254) - 4, "text-anchor": "end" }); e.textContent = +r.toFixed(2) + " in"; s.append(svgEl("line", { x1: 0, x2: W, y1: Y(r * 0.0254), y2: Y(r * 0.0254), class: "g" }), e); }
  s.append(svgEl("line", { x1: 0, x2: W, y1: Y(0) + 0.5, y2: Y(0) + 0.5, class: "b" }));
  const n = Math.round((ST.to - ST.from) / 6), bars = []; for (let i = 0; i < n; i++) { const x = X(ST.from + i * 6) + 1.5, w = Math.max(1, W / n - 3), hi = svgEl("rect", { x, width: w, rx: 2, class: "hi" }), md = svgEl("rect", { x, width: w, rx: 2, class: "md" }); s.append(hi, md); bars.push([hi, md]); }
  // the days: a name where each begins, if there is room for it
  const day = (x) => lsYmd(t0 + x * HOUR, D.tz), marks = [[ST.from, 0]]; for (let x = Math.ceil(ST.from); x < ST.to; x++) if (day(x) !== day(x - 1) && x > ST.from) marks.push([x, 1]);
  marks.forEach(([x, line], i) => { const room = X(i + 1 < marks.length ? marks[i + 1][0] : ST.to) - X(x), full = lsWeekday(day(x)), e = svgEl("text", { x: X(x) + (line ? 4 : 0), y: H - 3 }); if (line) s.append(svgEl("line", { x1: X(x), x2: X(x), y1: 4, y2: H - 16, class: "d" })); if (room > 34) { e.textContent = room > full.length * 8 + 8 ? full : full.slice(0, 3); s.append(e); } });
  const head = svgEl("g", { class: "h" }); head.append(svgEl("line", { y1: 0, y2: H - 18 }), svgEl("circle", { cy: H - 20, r: 6 })); s.append(head); t.replaceChildren(s); ST.chart = { X, Y, bars, head, said: "" };
}
function lsStormTime() {
  const D = ST.doc, c = ST.chart, v = ST.v; if (!c) return; const H = c.heres || (c.heres = lsStormHeres()); c.head.setAttribute("transform", `translate(${c.X(v.h).toFixed(2)})`);
  c.bars.forEach(([hi, md], i) => { let m = 0, p = 0; v.view.forEach((k, j) => { const r = k && arr(obj(H[j]).six)[i]; if (r) { m += k * r[1]; p += k * r[2]; } }); for (const [e, x] of [[md, m], [hi, p]]) { e.setAttribute("y", c.Y(x)); e.setAttribute("height", Math.max(0, c.Y(0) - c.Y(x))); } });
  const t = Date.parse(D.start_utc) + Math.round(v.h) * HOUR, said = lsWeekday(lsYmd(t, D.tz)) + ", " + lsShortTime(t, D.tz); if (said !== c.said) { c.said = said; lsStormWait(); ST.el.when.textContent = said; ST.el.tl.setAttribute("aria-valuenow", String(Math.round(v.h - ST.from))); ST.el.tl.setAttribute("aria-valuetext", said); }
}

function lsStormMount(host) {
  if (ST.cv.parentNode !== host) host.prepend(ST.cv);
  const lab = host.querySelector(".st-lab"), B = window.BBStorm, K = 0.01; lab.replaceChildren(); ST.labels = [];
  const add = (cls, x, y, long, short, rank) => { const e = h("span." + cls, long); lab.append(e); const o = { e, x, y, long, short: short || long, rank, op: 0 }; ST.labels.push(o); return o; };
  for (const m of [100, 200, 300]) { const a = -28 * Math.PI / 180; add("st-ring", Math.cos(a) * m * B.MI, Math.sin(a) * m * B.MI, m + " mi", "", 0.5); }
  for (const [n, x, y] of arr(ST.map.cities)) add("st-city", x, y, n, "", 1.5);
  for (const [n, s, x, y, r] of arr(ST.map.names)) add("st-state", x, y, n, s, r);
  ST.labels.sort((a, b) => a.rank - b.rank);
  const E = ST.el; E.home = h("span.st-home", str(ST.doc.place).split(",")[0] || "You"); E.L = h("b.st-L", "L"); E.p = h("strong"); E.d = h("span"); E.low = h("div.st-low", E.p, E.d); lab.append(E.home, E.L, E.low);
  host.stormShows = () => ST.v && ST.ready && { view: [...ST.v.view], dots: ST.v.dots, cones: ST.ready.views.map((v) => !!v.off), wet: ST.ready.views.map((v) => !!v.wx) };      // for the tests
  host.querySelectorAll(".st-key").forEach((k) => k.remove()); E.key = h("button.st-key", { type: "button", onclick: () => { ST.dots = !ST.dots; lsStormKey(); lsStormWake(true); } }, h("i"), h("span")); host.append(E.key);
  if (host.dataset.ready) return; host.dataset.ready = "1"; let d = null;
  // the panel can grow after it was measured (another way's words, a late take): the storm's label keeps clear of where it is now
  if (window.ResizeObserver) new ResizeObserver(() => { const s = ST.sheet && host.querySelector(".st-sheet"); if (s && Math.abs(s.getBoundingClientRect().top - ST.sheet.top) > 1) lsStormSize(); }).observe(host.querySelector(".st-sheet"));
  host.addEventListener("pointerdown", (e) => { if (!ST.world || e.target.closest("button, a, .st-sheet")) return; d = [e.clientX, e.clientY, ST.aim.yaw, ST.aim.tilt]; try { host.setPointerCapture(e.pointerId); } catch (x) { /* a test's pointer */ } });
  host.addEventListener("pointermove", (e) => { if (!d) return; ST.aim.yaw = lsClamp(d[2] - (e.clientX - d[0]) * 0.004, -0.9, 0.9); ST.aim.tilt = lsClamp(d[3] + (e.clientY - d[1]) * 0.003, -0.35, 0.45); lsStormWake(true); });
  for (const k of ["pointerup", "pointercancel"]) host.addEventListener(k, () => { d = null; });
  host.addEventListener("keydown", (e) => { const s = e.target === host && { ArrowLeft: [0.12, 0], ArrowRight: [-0.12, 0], ArrowUp: [0, 0.1], ArrowDown: [0, -0.1] }[e.key]; if (s) { e.preventDefault(); ST.aim.yaw = lsClamp(ST.aim.yaw + s[0], -0.9, 0.9); ST.aim.tilt = lsClamp(ST.aim.tilt + s[1], -0.35, 0.45); lsStormWake(true); } });
}
function lsStormSize() {
  const host = lsStormHost(); if (!ST.doc || !host || !host.isConnected) return; const wide = lsWide(), box = (s) => { const n = host.querySelector(s); return n && n.getBoundingClientRect(); };
  for (const o of ST.labels) { const t = wide ? o.long : o.short; if (o.e.textContent !== t) o.e.textContent = t; o.w = o.e.offsetWidth; o.h = o.e.offsetHeight; }
  const E = ST.el; if (E.home) { E.hw = E.home.offsetWidth; E.hh = E.home.offsetHeight; E.lw = E.low.offsetWidth; E.lh = E.low.offsetHeight; }
  ST.sheet = box(".st-sheet"); ST.bar = box(".st-top"); if (E.key) { E.key.style.bottom = wide ? "" : `${Math.round(host.getBoundingClientRect().bottom - ST.sheet.top + 10)}px`; ST.keyBox = box(".st-key"); } lsStormChart(); lsStormWake(false);
}
/** The model step nearest the time on show, from the run's own path: the L glides, its label never says a number no model gave. */
function lsStormReal() { const m = ST.ready.views[lsStormView()].mid, t = m ? m.real : []; return t.length ? t.reduce((a, q) => (Math.abs(q[0] - ST.v.h) < Math.abs(a[0] - ST.v.h) ? q : a)) : null; }
/** Put the words over the picture. Two that would touch: the one that matters more stays, and the other fades. */
function lsStormLabels(s, dt, W, H) {
  const E = ST.el, B = window.BBStorm, put = (e, x, y) => { e.style.transform = `translate(${x.toFixed(2)}px,${y.toFixed(2)}px) translate(-50%,-50%)`; }, wide = lsWide(), top = wide ? H : ST.sheet.top, taken = [], [hx, hy] = ST.world.where(0, 0);
  put(E.home, hx - E.hw / 2 - 13, hy - 3); taken.push([hx - E.hw / 2 - 13, hy - 3, E.hw + 30, E.hh + 8]);
  if (ST.keyBox && ST.keyBox.height) { const k = ST.keyBox; taken.push([k.left + k.width / 2, k.top + k.height / 2, k.width + 10, k.height + 8]); }
  const [lx, ly] = ST.world.where(s.x, s.y), q = lsStormReal(), mi = q ? Math.hypot(q[1], q[2]) / B.MI : 0, t1 = q ? `${Math.round(q[3])} mb at ${lsShortTime(Date.parse(ST.doc.start_utc) + q[0] * HOUR, ST.doc.tz)}` : "", t2 = !q ? "" : mi < 12 ? "over " + (ST.there || "you") : `${Math.round(mi / 5) * 5} mi ${LS_ROSE[(Math.round(Math.atan2(q[1], q[2]) * 4 / Math.PI) + 8) % 8]} of ${ST.there || "you"}`;
  if (E.p.textContent !== t1) E.p.textContent = t1; if (E.d.textContent !== t2) E.d.textContent = t2;
  // beside the L, on whichever side has room; it slides across rather than jumps
  E.at = E.at == null ? 1 : E.at; const wants = E.want === -1 ? (lx + E.lw + 60 < W ? 1 : -1) : (lx + E.lw + 30 > W && lx > E.lw + 40 ? -1 : 1); E.want = wants;
  if (dt) { const e = Math.exp(-7 * dt), d = E.at - wants, c = (E.au || 0) + 7 * d; E.at = wants + (d + c * dt) * e; E.au = ((E.au || 0) - 7 * c * dt) * e; } else { E.at = wants; E.au = 0; }
  const kb = ST.keyBox && ST.keyBox.height ? ST.keyBox : null, floor = Math.min(top, kb ? kb.top : H), hid = kb && lx > kb.left - 8 && lx < kb.right + 8 && ly > kb.top - 14 && ly < kb.bottom + 14;
  const cx = lsClamp(lx + E.at * (E.lw / 2 + 22), E.lw / 2 + 8, W - E.lw / 2 - 8), cy = lsClamp(ly + E.lh * 0.45, ST.bar.bottom + E.lh / 2 + 4, floor - E.lh / 2 - 8), under = wide && lx < ST.sheet.right + 16 && ly > ST.sheet.top - 16, gone = lx < -50 || lx > W + 50 || ly < ST.bar.bottom - 50 || ly > top + 30, on = under || gone || hid ? 0 : s.on; E.on = E.on == null || !dt ? on : on + (E.on - on) * Math.exp(-dt * 5);
  const mx = hx - E.hw / 2 - 13, my = hy - 3, near = Math.abs(cx - mx) < (E.lw + E.hw) / 2 + 24 && Math.abs(cy - my) < (E.lh + E.hh) / 2 + 6, room = (E.lh + E.hh) / 2 + 6, up = my - room, goal = !near ? 0 : (cy < my || my + room > floor - E.lh / 2 - 4) && up - E.lh / 2 > ST.bar.bottom ? up - cy : my + room - cy;
  E.dy = dt ? goal + ((E.dy || 0) - goal) * Math.exp(-dt * 6) : goal; put(E.L, lx, ly); put(E.low, cx, cy + E.dy); E.L.style.opacity = E.low.style.opacity = E.on.toFixed(3); if (s.on > 0.1) taken.push([cx, cy + E.dy, E.lw + 8, E.lh + 8]);
  let fading = Math.abs(E.on - on) > 0.01 || Math.abs(E.at - wants) > 0.004 || Math.abs(E.au) > 0.02 || Math.abs(E.dy - goal) > 0.3;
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
  const view = lsStormView(); v.dots = to(v.dots, +ST.dots, 6); v.view = v.view.map((x, i) => { const q = spring(x, v.wu[i], +(i === view), 4.6, 0.0008); v.wu[i] = q[1]; return q[0]; }); v.yaw = to(v.yaw, ST.aim.yaw, 10); v.tilt = to(v.tilt, ST.aim.tilt, 10);
  if (ST.play) { v.pace = 1 + (v.pace - 1) * Math.exp(-dt * 3); v.h += dt * ST_RATE * v.pace; move = true; if (v.h >= ST.to) { v.h = ST.to; ST.play = false; v.pace = 0; lsStormSay(); } }
  else if (ST.goal != null) { v.pace = 0; [v.h, v.hu] = spring(v.h, v.hu, ST.goal, ST.again ? 5 : 9, 0.002); if (Math.abs(v.h - ST.goal) < (ST.again ? 0.15 : 0.001)) { v.hu = 0; ST.goal = null; if (ST.again) { ST.again = false; ST.play = true; lsStormSay(); } } }
  else if (v.pace > 0.01) { v.pace *= Math.exp(-dt * 6); v.h = Math.min(ST.to, v.h + dt * ST_RATE * v.pace); move = true; }        // it coasts to a stop
  const rest = ST_STILL.matches || (performance.now() - ST.touched > ST_REST && !ST.play); v.air = to(v.air, rest ? 0 : 1, 1.5);
  if (ST.world) {
    const W = host.clientWidth, H = host.clientHeight; if (!W || !H) return; const wide = lsWide(), s = ST.world.show(v.view, v.h, v.dots, t); if (s.busy) move = true;
    if (v.air) { if (first && !ST.warm) for (let i = 0; i < 60; i++) ST.world.blow(1 / 30); ST.warm = true; ST.world.blow(dt * v.air); move = true; }
    const spot = ST_STILL.matches && v.h + "/" + view; if (spot && spot !== ST.blown) { ST.blown = ST.cv.dataset.air = spot; for (let i = 0; i < 40; i++) ST.world.blow(1 / 30); }
    ST.world.draw({ yaw: v.yaw, tilt: v.tilt, x: ST.look[0], z: ST.look[1], pitch: wide ? 56 : 60, dist: wide ? 38 : 60, dx: wide ? -W * 0.13 : 0, dy: wide ? 0 : (H - ST.sheet.top) / 2 - 14 }, W, H, Math.min(devicePixelRatio || 1, 2));
    if (lsStormLabels(s, dt, W, H)) move = true; ST.cv.dataset.drawn = "1";
  }
  lsStormTime(); if (move && !ST.raf) ST.raf = requestAnimationFrame(lsStormFrame);
}
window.addEventListener("resize", () => { if (ST.doc) lsStormSize(); }); document.addEventListener("visibilitychange", () => { if (ST.doc) lsStormWake(true); });

/** One tap away: what the odds are, which runs they come from, and what is only drawn. */
function lsStormSheet() {
  const D = ST.doc; if (!D) return; const n = lsStormRuns(D), T = D.tested, who = { ecmwf: "European", gefs: "American", geps: "Canadian" }, had = Object.keys(who).filter((k) => arr(D.model_runs).some((m) => m.model === k)).map((k) => who[k]);
  openSheet("What this shows", h("div.stack",
    h("p", "The buttons at the top are the storms the models bring within about 500 miles of you, up to a week ahead. If your plans put you somewhere else by then, it's that place that counts. One that stays farther off isn't listed, even if its wind or rain reaches you."),
    h("p", `The ${had.length > 1 ? had.slice(0, -1).join(", ") + " and " + had[had.length - 1] + " models each" : (had[0] || "") + " model"} ran this storm many times, starting from slightly different weather. Code found the storm in ${n} runs and grouped the ones that take it past you in a similar place at a similar time.`),
    D.early ? h("p", had.length === 1 ? `Only the ${had[0]} model covers it so far. Odds need at least two, so all its runs are shown together, without odds.` : "This one is more than five and a half days ahead, farther than the odds were tested. So all its runs are shown together, without odds.") : null,
    !D.ways.some((w) => w.cone) ? null : h("p", "The shaded cone is where the center of the storm could go. It is drawn from the runs that go that way, so that at least 8 in 10 of them stay inside it from end to end. Rain and wind reach well outside it."),
    T && T.band && !D.early ? h("p", `Checked on ${T.band.storms} past storm forecasts: the real center never left the cone of the way it went in ${T.band.stayed}% of them.`) : null,
    h("p", "The line down the middle is one real model run: the one that stays nearest the middle of those runs. It isn't an average or a most likely path. The L shows where that run has the storm's center at the time you pick. Tap the label on the map to see where every other run has it."),
    D.early ? null : h("p", (had.length > 1 ? "Each percentage blends the models: it is the share of runs that go that way, with each model counting equally. " : "Each percentage is the share of runs that go that way. ") + "It isn't Bluebird's own forecast."),
    arr(D.gaps).some((g) => /^ecmwf gusts: .*left out/.test(g)) ? h("p", "Wind is left out of a way that is mostly European runs. The copy of that model's gusts we get isn't up to date this far ahead. It comes back as the storm gets closer.") : null,
    lsStormModels(D).length > 1 ? h("p", "Pick one model to see what it says by itself. Its odds alone haven't been tested, so you see how many of its runs go each way instead.") : null,
    D.early ? null : h("p", "Often the runs spread out evenly. The ways are then parts of one spread, not separate tracks."),
    T && !D.early ? h("p", `Checked on ${T.storms} storm forecasts from the last two winters. Ways given ${T.middle.to}% or more came true ${T.likely.happened}% of the time, and ways given under ${T.middle.from}% came true ${T.unlikely.happened}%. Ways in between came true ${T.middle.happened}% of the time${T.middle.flat ? `, whether the number was nearer ${T.middle.from} or ${T.middle.to}. So don't read much into 30 against 40` : ""}.`) : null,
    T && !D.early ? h("p", `That check covers ${arr(T.places).join(" and ")}, October to March, with the American and European models. Anywhere else, or in summer, it is untested.`) : null,
    h("p", `The rain, wind and snow are for ${ST.there ? ST.there + ", where your plans put you by then" : "your spot"}. The first number is the middle run of that way. Eight in ten of its runs fall in the range beside it.`),
    lsRows(...arr(D.model_runs).map((r) => lsRow(who[r.model] || r.model, zoned(new Date(r.cycle_utc), D.tz, { weekday: "long" }) + ", " + lsShortTime(Date.parse(r.cycle_utc), D.tz), "run started"))),
    ...lsStormTrend(true),
    h("p.small", "On the map: the lines join places with the same air pressure, every 4 millibars. Teal is rain and purple is snow or ice, darker to lighter as it gets heavier. All of it comes from that way's middle run, every six hours. In between, the drawing glides with the storm. The moving streaks follow the wind that pressure would make.")));
}
VIEWS.storm = (key) => {
  key = str(key) || "here"; const s = lsStormFor(key === "here" ? here() : key);
  if (!s && !(ST.key === key && ST.doc)) return h("div.ls-page.st-none", h("div.ls-sheet", h("h1", "No storms ahead"), h("p", "The models don't agree on a storm coming near you in the next week. When they do, it's here, with the ways it could go."), h("p.small", "A storm whose center stays more than about 500 miles away isn't listed, even if its wind or rain reaches you.")));
  if (ST.key !== key) {
    lsStormLeave(); ST.key = key; ST.pick = lsStormPass(s.p);
    ST.host = h("div.st-stage", { "data-keep": "storm-" + key, tabindex: "0", role: "application", "aria-label": "Map of the storm. Drag or use the arrow keys to turn it." }, h("div.st-lab", { "aria-hidden": "true" }), h("div.st-top", h("a.ls-back", { href: "#dashboard" }, icon("back", 22), "Today"), h("div.st-pick", { role: "group", "aria-label": "Storms ahead" }), h("button.ls-pill", { type: "button", "aria-haspopup": "dialog", onclick: lsStormSheet }, "What this shows")), h("div.st-sheet", h("h1", "Setting up the map…")));
    lsStormOpen(key, s.p);
  }
  lsStormPick(s); if (ST.doc && ST.el.team) { const had = ST.el.team.hidden; lsStormTeamRow(); if (had !== ST.el.team.hidden) setTimeout(lsStormSize, 0); }      // their words may come after the picture
  return h("div.pg-storm", ST.host);
};
