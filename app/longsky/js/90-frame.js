/* ------------------------------------------------------------------ the frame: the tabs, the Ask bar, page titles */
const lsLiveChrome = renderChrome, lsLiveTitle = viewTitle;
kvTabShown = () => { const a = document.querySelector('#tabs a[data-tab="kville"]'); if (a) a.hidden = true; };      // K-ville lives with the plans now, in season too; its own page stays at #kville
document.querySelector('#tabs a[data-tab="dashboard"]').after(h("a", { href: "#storm", "data-tab": "storm" }, h("span.ic", { "data-icon": "storms" }), h("span.lb", "Storms"), h("span.bar")));
renderChrome = function () {
  lsLiveChrome();
  const r = state.route, own = ["storm", "public"], words = { dashboard: "Today", plans: "Plans", briefings: "Briefings", scorecard: "Scorecard" };
  for (const a of document.querySelectorAll("#tabs a")) {
    const t = a.dataset.tab; a.querySelector(".lb").textContent = words[t] || a.querySelector(".lb").textContent;
    if (own.includes(r.sub)) { if (t === r.sub) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); } else if (own.includes(t)) a.removeAttribute("aria-current");
    if (t === "plans" && (r.tab === "kville" || r.sub === "plan")) a.setAttribute("aria-current", "page");
  }
  $("ask-input").placeholder = "Ask, plan, or change anything";
  const s = lsStatusButton(); s.id = "ls-top-status"; const old = $("ls-top-status"); if (old) morph(old, s); else $("top").append(s);
  lsLayout();
  lsUnder();
  lsPublicShow();
};
/** Mac: what an open panel or the chat covers can't be reached with the keyboard either. */
function lsUnder() {
  const qs = [".ls-panel", "#chat"].map((s) => document.querySelector(s)).map((n) => n && n.getBoundingClientRect()).filter((q) => q && q.width);
  for (const n of document.querySelectorAll(".ls-today.wide .ls-day, .ls-today.wide .ls-ribbon, .ls-today.wide .ls-linehit, .ls-strip > *")) {
    const b = n.getBoundingClientRect(), x = b.left + b.width / 2, y = b.top + b.height / 2;
    n.inert = qs.some((q) => x > q.left && x < q.right && y > q.top && y < q.bottom);
  }
}
/** The credit stands at the end of the words, above the room kept for the Ask bar; on the Mac's Today, along the bottom edge.
 *  The storm map carries its own (84-storm.js); the live sky is satellite, radar and an American model, with nothing European in it. */
creditSpot = (node) => node.matches(".pg-storm, .pg-sky, .pg-public") ? null : node.matches(".ls-today.wide") ? node : [...node.querySelectorAll(".ls-sheet, .ls-plans")].pop() || node;
previewNote = () => null;                                    // the test copy says so at the foot of Today and on Status
viewTitle = function (r) { return r.sub === "sky" ? "Live sky" : r.sub === "storm" ? "Storms" : r.sub === "radar" ? "Radar" : r.sub === "public" ? "Public Dashboard" : !r.sub && r.tab === "dashboard" ? "Today" : lsLiveTitle(r); };
for (const n of document.querySelectorAll("#rail .brand .logo")) n.replaceChildren(lsBird("bluebird"));
for (const n of document.querySelectorAll("#tabs [data-icon]")) n.replaceChildren(icon(n.dataset.icon, 24));
{ const go = $("ask-send").querySelector("svg"); if (go) go.replaceWith(icon("send", 20)); }
for (const name of Object.keys(LS_CLASSIC)) {
  const mine = VIEWS[name], was = LS_CLASSIC[name]; if (mine === was) continue;
  VIEWS[name] = (arg) => { try { return mine(arg); } catch (e) { console.error("Long Sky view", name, e); return h("div.ls-plain", { "data-fell-back": name }, was(arg)); } };
}
state.route = readHash();
render(true);
if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => render(false));
if (BB_PREVIEW) window.__ls = { layout: lsLayout, redraw() { LSW.key = ""; render(false); }, world: LSW, land: LSG, idle: () => LSG.off || (!LSG.busy && !LSG.queue.length && LSG.pics.size > 0) };      // for app/longsky/shoot.js and tests

function lsClockIt() {
  const gaps = [], began = performance.now(); let last = 0, until = 0, land = 0, on = false, done = false;
  const wait = setInterval(() => { if (LSG.off || window.__ls.idle()) { land = LSG.off ? -1 : Math.round(performance.now()); clearInterval(wait); } }, 100);
  const frame = (t) => { if (last) gaps.push(t - last); last = t; if (t < until && !done) requestAnimationFrame(frame); else { on = false; last = 0; if (gaps.length > 240) save(); } };
  const move = () => { until = performance.now() + 150; if (!on && !done && state.route.tab === "dashboard" && !state.route.sub) { on = true; requestAnimationFrame(frame); } };
  function save() {
    if (done || !state.db) return; done = true;
    const s = gaps.slice().sort((a, b) => a - b), at = (q) => +s[Math.floor(q * (s.length - 1))].toFixed(1), t = iso(new Date()), id = "speed-" + t.replace(/[-:TZ.]/g, "").toLowerCase() + "-" + Math.random().toString(36).slice(2, 6);
    const tap = { tap_id: id, kind: "speed", tapped_utc: t, device: lsWide() ? "Mac" : "phone", scene: "longsky-today", frames: s.length, mid_ms: at(0.5), slow_ms: at(0.95), worst_ms: at(1), land_ms: land, width: innerWidth, dpr: devicePixelRatio, after_ms: Math.round(began) };
    Promise.resolve().then(() => state.db.collection("taps").doc(id).set(tap)).catch(() => {});
  }
  for (const k of ["scroll", "mousemove"]) window.addEventListener(k, move, { passive: true });
}
if (BB_PREVIEW) lsClockIt();
