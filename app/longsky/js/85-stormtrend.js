// ------------------------------------------------------------------ How each model has moved: a coming storm, run by run (bb/stormtrend.py)
const STR_INK = { ecmwf: "eu", gfs: "us", geps: "ca" };
const lsTrMi = (km) => { const m = Math.abs(km) / 1.609344; return m < 25 ? Math.round(m / 5) * 5 : Math.round(m / 10) * 10; };
/** This storm's runs, matched by when it passes. */
function lsTrend(storm) {
  const at = Date.parse(obj(storm.storm).pass_utc), s = arr(obj(payload("now/stormtrend/" + str(storm.key))).storms).map((q) => [Math.abs(Date.parse(q.pass_utc) - at), q]).filter((q) => q[0] <= 15 * HOUR).sort((a, b) => a[0] - b[0])[0];
  return s && arr(s[1].models).some((m) => arr(m.runs).length > 1) ? s[1] : null;
}
const lsTrWhere = (s) => (lsStormThere({ there: str(s.place) }, ""));
/** What one model did: where its newest run has the storm, and how far that is from its run two days before. */
function lsTrSay(m) {
  const r = m.runs[m.runs.length - 1], v = obj(m.moved); if (!r || r.none) return ["No storm close by", "in its newest run"];
  const mi = lsTrMi(r.km), d = isNum(v.km) ? lsTrMi(v.km) : null;
  return [mi < 25 ? "Right over you" : `${mi} miles ${r.toward}`, d === null ? "Its first runs that reach this storm" : v.across ? "It has crossed to the other side of you" : d < 40 ? "Hardly moved" : `${d} miles ${v.km < 0 ? "closer" : "farther"}`, v.since_utc];
}
function lsTrHead(s) {
  const ms = arr(s.models).filter((m) => isNum(obj(m.moved).km)), far = (m) => lsTrMi(m.moved.km) >= 40, near = ms.filter((m) => far(m) && m.moved.km < 0), off = ms.filter((m) => far(m) && m.moved.km > 0), gap = obj(s.spread).km, who = (a) => (a.length === 3 ? "All three models have" : a.map((m, i) => (i ? "" : "The ") + m.label).join(" and ") + (a.length > 1 ? " models have" : " model has"));
  const move = near.length && off.length ? "The models are moving opposite ways" : near.length ? who(near) + " moved it closer" : off.length ? who(off) + " moved it farther away" : ms.length ? "The models have hardly moved it" : "The first runs that reach this storm";
  return [move, isNum(gap) ? `Their newest runs pass ${lsTrMi(gap)} miles apart` + (gap <= 110 ? ", close to agreeing" : "") : ""];
}
/** The row on the storm's panel. "What this shows" (`sheet`) doesn't repeat it. */
function stormTrend(storm, sheet) {
  const s = sheet ? null : lsTrend(storm); if (!s) return null;
  return h("button.st-team.st-trend", { type: "button", "aria-haspopup": "dialog", onclick: () => lsTrendSheet(storm) }, h("span.tr-ic", { "aria-hidden": "true" }, icon("storms", 22)), h("span", h("b", "How each model has moved"), h("small", lsTrHead(s)[0])), icon("chevron", 16));
}
function lsTrendChart(s) {
  const W = Math.min(560, (lsWide() ? 480 : window.innerWidth - 40)), H = 270, L = 48, R = 82, T = 26, B = 26, all = arr(s.models).flatMap((m) => m.runs), got = all.filter((r) => !r.none), t = (r) => Date.parse(r.run_utc);
  const x0 = Math.min(...all.map(t)), x1 = Math.max(...all.map(t)), mi = (r) => r.side / 1.609344, hi = Math.max(120, ...got.map(mi)), lo = Math.min(-60, ...got.map(mi)), pad = (hi - lo) * 0.06, X = (v) => L + (v - x0) / Math.max(1, x1 - x0) * (W - L - R), Y = (v) => T + (hi + pad - v) / (hi - lo + 2 * pad) * (H - T - B);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart tr-chart", role: "img", "aria-label": "Where each model's runs of the last days take the storm past you. " + arr(s.models).map((m) => m.label + ": " + lsTrSay(m)[0]).join(". ") });
  const put = (tag, a, text) => { const e = svgEl(tag, a); if (text != null) e.textContent = text; svg.append(e); return e; };
  const step = [50, 100, 200, 400].find((k) => (hi - lo) / k <= 6) || 400;
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) if (v && Math.abs(Y(v) - Y(0)) > 14) { put("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v), class: "g" }); put("text", { x: L - 8, y: Y(v) + 4, class: "ax", "text-anchor": "end" }, Math.abs(v) + " mi"); }
  put("line", { x1: L, x2: W - R, y1: Y(0), y2: Y(0), class: "you" }); put("text", { x: L - 8, y: Y(0) + 4, class: "youl", "text-anchor": "end" }, "You");
  const side = (f) => { const c = {}; got.filter(f).forEach((r) => { c[r.toward] = (c[r.toward] || 0) + 1; }); return Object.keys(c).sort((a, b) => c[b] - c[a])[0]; }, up = side((r) => r.side > 40), down = side((r) => r.side < -40);
  if (up) put("text", { x: L, y: 12, class: "sd" }, "Passes " + up); if (down) put("text", { x: W - R, y: H - B - 5, class: "sd", "text-anchor": "end" }, "Passes " + down);
  let last = ""; for (let d = x0; d <= x1; d += 12 * HOUR) { const day = lsYmd(d, s.tz); if (day !== last && X(d) < W - R - 14) { last = day; put("text", { x: X(d), y: H - 6, class: "ax" }, lsWeekday(day).slice(0, 3)); } }
  const ends = [];
  arr(s.models).forEach((m) => { const c = STR_INK[m.model] || "eu"; let run = []; const flush = () => { if (run.length > 1) put("polyline", { points: run.map((r) => X(t(r)).toFixed(1) + "," + Y(mi(r)).toFixed(1)).join(" "), class: "ln " + c }); run = []; };
    m.runs.forEach((r) => { if (r.none) flush(); else run.push(r); }); flush();
    const live = m.runs.filter((r) => !r.none); live.forEach((r, i) => { put("circle", { cx: X(t(r)), cy: Y(mi(r)), r: i === live.length - 1 ? 5.5 : 4, class: "pt " + c }); });
    if (live.length) ends.push({ m, y: Y(mi(live[live.length - 1])) }); });
  ends.sort((a, b) => a.y - b.y).forEach((e, i) => { if (i) e.y = Math.max(e.y, ends[i - 1].y + 18); }); for (let i = ends.length - 1, m = H - B - 2; i >= 0; i--) { ends[i].y = Math.min(ends[i].y, m); m = ends[i].y - 18; }
  ends.forEach((e) => { put("circle", { cx: W - R + 10, cy: e.y, r: 4, class: "pt " + STR_INK[e.m.model] }); put("text", { x: W - R + 18, y: e.y + 4.5, class: "nm" }, e.m.label); });
  // a touch anywhere reads the nearest run
  const tip = h("p.tr-tip", { "aria-live": "polite" }, "Tap a dot to read that run."), ring = put("circle", { r: 9, class: "ring", visibility: "hidden" });
  const read = (ev) => { const b = svg.getBoundingClientRect(), x = (ev.clientX - b.left) * W / b.width, y = (ev.clientY - b.top) * H / b.height; let best = null; arr(s.models).forEach((m) => m.runs.forEach((r) => { if (r.none) return; const d = Math.hypot(X(t(r)) - x, Y(mi(r)) - y); if (!best || d < best.d) best = { d, m, r }; })); if (!best) return;
    ring.setAttribute("cx", X(t(best.r))); ring.setAttribute("cy", Y(mi(best.r))); ring.setAttribute("visibility", "visible"); const p = Date.parse(best.r.pass_utc);
    tip.textContent = `${best.m.label} run from ${zoned(new Date(t(best.r)), s.tz, { weekday: "long" })}, ${lsShortTime(t(best.r), s.tz)}: ${lsTrMi(best.r.km) < 25 ? "right over you" : lsTrMi(best.r.km) + " miles " + best.r.toward}, ${zoned(new Date(p), s.tz, { weekday: "long" })} around ${lsShortTime(p, s.tz)}.`; };
  svg.addEventListener("pointerdown", read); svg.addEventListener("pointermove", (ev) => { if (ev.pointerType === "mouse") read(ev); });
  return h("div.tr-wrap", svg, tip);
}
const STR_CALL = { closest: ["Closest", { ecmwf: "the European model", gfs: "the American model", geps: "the Canadian model" }], shift: ["Next day's runs", { closer: "move closer", farther: "move farther away", same: "stay about the same" }], back_snow: ["American snow behind the storm", { "too much": "too much", "about right": "about right", "too little": "too little" }] };
function lsTrendSheet(storm) {
  const s = lsTrend(storm); if (!s) return; const [move, gap] = lsTrHead(s), rec = obj(obj(payload("now/stormtrend/" + str(storm.key))).record), there = lsTrWhere(s), at = Date.parse(s.pass_utc);
  const team = arr(obj(payload("now/stormteam/" + str(storm.key))).storms).find((q) => Math.abs(Date.parse(q.pass_utc) - at) <= 15 * HOUR), calls = arr(obj(team).takes).filter((t) => t.models);
  openSheet("How each model has moved", h("div.stack.tr-sheet",
    h("p", h("strong", move + "."), gap ? " " + gap + "." : ""), lsTrendChart(s),
    lsRows(...s.models.map((m) => { const [a, b, since] = lsTrSay(m); return lsRow(h("span.tr-k", h("i." + (STR_INK[m.model] || "eu")), m.label), a, b + (since && !/Hardly|No storm/.test(b) ? " than " + zoned(new Date(since), s.tz, { weekday: "long" }) + "'s run" : "")); })),
    calls.length ? h("div", h("h3.title-s", "What the forecasters expect"), ...calls.map((t) => h("p", h("strong", str(t.name) + ". "), Object.keys(STR_CALL).filter((k) => t.models[k]).map((k) => STR_CALL[k][0] + ": " + STR_CALL[k][1][t.models[k]]).join(". ") + "."))) : null,
    arr(rec.models).length ? h("p", `Past record: ${rec.day} days ahead, over ${rec.storms} storms, ` + rec.models.map((m, i) => (i ? "the " : "the ") + m.label + (i ? " " : " model was off by ") + lsTrMi(m.km) + (i ? "" : " miles on average")).join(" and ") + ". ", h("a.link-ish", { href: "#scorecard-storms", onclick: closeSheet }, "See the grades")) : null,
    h("p.small", `Each dot is one run of a model, by the day it was made. Its height is how far from ${there || "you"} that run brings the storm's center at its closest. This is each model's main run, so it can differ from the ways above, which count all the runs. For Canada it is the main run of its ensemble. A gap means that run had no storm within about 700 miles.`)));
}
