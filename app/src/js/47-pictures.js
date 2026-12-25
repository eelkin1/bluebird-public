/* ------------------------------------------------------------------ The pictures behind the numbers (step 4 V4)
 * Three pictures, drawn from what bb.pictures writes; nothing here works out a chance of its own:
 *   chanceLine     how a chance moved over the days Bluebird tracked it (watch cards' `picture`, a plan's `series`)
 *   campRows      what each computer model says, one row each, ten of its futures as dots
 *   VIEWS.hours    hour by hour for a place (#hours-<place>), from its now/<place>/hours card
 * Everything redraws in the page with the tap. Handlers find their picture from the event (morph keeps old nodes). */
const PIC_Q = {
  high_k: { label: "High", unit: "°", of: kToF, tick: 10 },
  low_k: { label: "Low", unit: "°", of: kToF, tick: 10 },
  precip_m: { label: "Rain", unit: " in", of: (m) => m / 0.0254, tick: 0, name: "rain and melted snow" },
  snow_m: { label: "Snow", unit: " in", of: (m) => m / 0.0254, tick: 0 },
  gust_ms: { label: "Gusts", unit: " mph", of: msToMph, tick: 10 },
};
const CENTRE = { noaa: "American", ecmwf: "European", canada: "Canadian", google: "WeatherNext" };
const pic = { span: "2d", q: "", day: "", split: {} };
/** Does a value count toward the chance? Cold is a low at or below its line; the rest are at or past it. */
const reaches = (q, v, line) => (q === "low_k" ? v <= line + 1e-9 : v >= line - 1e-9);
const wide = () => window.matchMedia("(min-width: 900px)").matches;
const HOUR = 3600e3;

/** "0.4", "12", "31": a value as its picture shows it. */
function picNum(q, v) {
  const x = PIC_Q[q].of(v);
  if (PIC_Q[q].tick) return String(round(x));
  return x < 0.05 ? "0" : x < 10 ? x.toFixed(1).replace(/\.0$/, "") : String(Math.round(x));
}
function svgText(x, y, text, cls, anchor) { const t = svgEl("text", { x, y, class: cls || "tick", "text-anchor": anchor || "middle" }); t.textContent = text; return t; }
function pathOf(pts, step) {
  return pts.map((p, i) => (i === 0 ? "M" : step ? "H" + p[0].toFixed(1) + " V" : "L") + (i === 0 || !step ? p[0].toFixed(1) + " " : "") + p[1].toFixed(1)).join(" ");
}
function scrubber(svg, marks, rest) {
  const move = (ev) => {
    const box = ev.currentTarget, s = box.querySelector("svg"), r = s.getBoundingClientRect(), W = s.viewBox.baseVal.width;
    const x = (ev.clientX - r.left) / r.width * W;
    const m = marks.reduce((a, b) => (Math.abs(b.x - x) < Math.abs(a.x - x) ? b : a), marks[0]);
    const c = s.querySelector(".cursor");
    c.setAttribute("x1", m.x); c.setAttribute("x2", m.x); c.classList.add("on");
    box.querySelector(".pic-say").textContent = m.say;
  };
  const leave = (ev) => { if (ev.pointerType !== "mouse") return; const box = ev.currentTarget; box.querySelector(".cursor").classList.remove("on"); box.querySelector(".pic-say").textContent = rest; };
  return h("div.pic", { onpointerdown: move, onpointermove: move, onpointerleave: leave }, h("p.pic-say", { "aria-live": "off" }, rest), svg);
}

// ------------------------------------------------------------------ 1. a chance over time
/** points: [[at_utc, 0-1 | null], ...], a point where it changed; null: not tracked from there to the next one. */
function chanceLine(points, endUtc, tz, what) {
  const pts = arr(points).filter((p) => Array.isArray(p) && isFinite(Date.parse(p[0])) && (p[1] === null || isNum(p[1]))).map((p) => [Date.parse(p[0]), p[1]]);
  const real = pts.filter((p) => p[1] != null);
  const last = pts[pts.length - 1];
  if (real.length < 2 || !last || last[1] == null || real.every((p) => pct(p[1]) < 5)) return null;      // a line along the floor says nothing
  const W = wide() ? 560 : 326, H = 132, L = 38, R = 38, T = 10, B = 22;
  const t0 = pts[0][0], t1 = Math.max(Date.parse(endUtc) || 0, last[0], t0 + HOUR);
  const x = (t) => L + (t - t0) / (t1 - t0) * (W - L - R), y = (p) => T + (1 - p) * (H - T - B);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart chance", role: "img",
    "aria-label": `${what}: ${pct(real[0][1])}% on ${dayLabel(new Date(real[0][0]), tz)}, ${pct(last[1])}% now` });
  for (const p of [0, 0.5, 1]) svg.append(svgEl("line", { x1: L, x2: W - R, y1: y(p), y2: y(p), class: p ? "grid" : "axis" }), svgText(L - 6, y(p) + 4, p * 100 + (p === 1 ? "%" : ""), "tick", "end"));
  dayTicks(t0, t1, tz, x, W - L - R).forEach((d) => svg.append(svgText(d.x, H - 5, d.label)));
  let run = [];
  const draw = (to) => { if (run.length) svg.append(svgEl("path", { d: pathOf(run, true) + " H" + x(to).toFixed(1), class: "ln" })); run = []; };
  for (const [t, p] of pts) { if (p == null) draw(t); else run.push([x(t), y(p)]); }
  draw(t1);
  svg.append(svgEl("line", { class: "cursor", y1: T, y2: H - B, x1: 0, x2: 0 }), svgEl("circle", { cx: x(t1), cy: y(last[1]), r: 4, class: "end" }), svgText(x(t1) + 8, y(last[1]) + 4, pct(last[1]) + "%", "val", "start"));
  // the reading at each change, and through the flat stretches between
  const marks = [];
  for (let i = 0; i < 60; i++) {
    const t = t0 + (t1 - t0) * i / 59, p = pts.filter((q) => q[0] <= t).pop() || pts[0];
    marks.push({ x: x(t), say: p[1] == null ? when(new Date(t), tz) + ": not tracked" : pct(p[1]) + "% on " + zoned(new Date(t), tz, { weekday: "short", day: "numeric", month: "short" }) + ", " + clock(new Date(t), tz) });
  }
  const a = pct(real[0][1]), b = pct(last[1]), gap = pts.some((p) => p[1] == null);
  return h("figure.pic-fig", h("div.pic-h", what), scrubber(svg, marks, a === b ? `${b}% now, the same as on ${dayLabel(new Date(real[0][0]), tz)}` : `From ${a}% on ${dayLabel(new Date(real[0][0]), tz)} to ${b}% now`),
    gap ? h("p.small", "The gap is a stretch Bluebird wasn't tracking it.") : null);
}
/** Local midnights between two times, thinned so the labels never touch: [{t, x, label}]. */
function dayTicks(t0, t1, tz, x, room) {
  const days = [];
  for (let t = t0; t < t1 + HOUR; t += HOUR) { const d = ymdOf(new Date(t), tz); if (!days.length || days[days.length - 1].d !== d) days.push({ d, t }); }
  const mids = days.slice(1), each = Math.max(1, Math.ceil(mids.length * 44 / Math.max(1, room)));
  return mids.filter((_, i) => i % each === 0).map((m) => ({ t: m.t, x: x(m.t), label: zoned(new Date(m.t), tz, { weekday: "short", day: "numeric" }).replace(",", "") }));
}

// ------------------------------------------------------------------ 2. how far the models disagree
/** rows: [{label, vals: [one or ten values, SI], sub}] on one scale. Values that land together are one bigger dot with
 * their count. `line` (SI) is the amount the chance is about: dots at or past it are filled. */
function campRows(rows, q, line, opts) {
  const o = obj(opts), have = rows.filter((r) => arr(r.vals).some(isNum));
  if (!have.length) return null;
  const Q = PIC_Q[q], W = wide() ? 560 : 326, pad = 16, f = (v) => Q.of(v), all = have.flatMap((r) => r.vals.filter(isNum)).map(f).concat(isNum(line) ? [f(line)] : []);
  let lo = Q.tick ? Math.floor((Math.min(...all) - 1) / 5) * 5 : 0, hi = Q.tick ? Math.ceil((Math.max(...all) + 1) / 5) * 5 : Math.max(1, Math.ceil(Math.max(...all)));
  const x = (v) => pad + (f(v) - lo) / (hi - lo) * (W - 2 * pad), rowH = 26;
  const box = h("div.models");
  for (const r of have) {
    const vals = r.vals.filter(isNum).sort((a, b) => a - b), many = vals.length > 1, bins = [];
    for (const v of vals) { const b = bins[bins.length - 1], on = isNum(line) ? reaches(q, v, line) : true; if (b && x(v) - b.at < 7 && b.on === on) b.vs.push(v); else bins.push({ at: x(v), vs: [v], on }); }
    const center = (b) => b.vs.reduce((s, v) => s + x(v), 0) / b.vs.length, size = (b) => (b.vs.length > 1 ? Math.max(6, Math.min(11, 3.7 * Math.sqrt(b.vs.length))) : 3.7);
    for (let i = 1; i < bins.length; i++) {            // two that would cover each other's number are one
      const a = bins[i - 1], b = bins[i];
      if (a.on === b.on && a.vs.length + b.vs.length > 2 && center(b) - center(a) < size(a) + size(b) - 2) { a.vs.push(...b.vs); bins.splice(i, 1); i = Math.max(0, i - 2); }
    }
    const svg = svgEl("svg", { viewBox: `0 0 ${W} ${rowH}`, class: "chart mrow", "aria-hidden": "true" });
    svg.append(svgEl("line", { x1: pad, x2: W - pad, y1: rowH / 2, y2: rowH / 2, class: "grid" }));
    if (isNum(line)) svg.append(svgEl("line", { x1: x(line), x2: x(line), y1: 0, y2: rowH, class: "want" }));
    const counts = [];
    for (const b of bins) {
      const cx = center(b), n = b.vs.length;
      if (!many) { svg.append(svgEl("rect", { x: cx - 4, y: rowH / 2 - 4, width: 8, height: 8, transform: `rotate(45 ${cx} ${rowH / 2})`, class: "one" })); continue; }
      svg.append(svgEl("circle", { cx, cy: rowH / 2, r: size(b), class: b.on ? "on" : "off" }));
      if (n > 1) counts.push(svgText(cx, rowH / 2 + 3.6, String(n), "n" + (b.on ? " on" : "")));
    }
    svg.append(...counts);          // over every dot, so a neighbor never covers one
    const mid = vals[Math.floor(vals.length / 2)], say = many ? `${picNum(q, vals[0])} to ${picNum(q, vals[vals.length - 1])}${Q.unit}, middle ${picNum(q, mid)}` : picNum(q, mid) + Q.unit;
    box.append(h("div.mr", { role: "group", "aria-label": r.label + ": " + say }, h("div.between.mr-l", h("span", r.label), h("span.small.tabnum", many && isNum(line) ? `${vals.filter((v) => reaches(q, v, line)).length} of ${vals.length} reach it` : say)), svg));
  }
  const ax = svgEl("svg", { viewBox: `0 0 ${W} 16`, class: "chart", "aria-hidden": "true" });
  const n = wide() ? 6 : 4, steps = [0.25, 0.5, 1, 2, 5, 10, 20, 50], step = steps.find((s) => (hi - lo) / s <= n + 1) || 100;
  for (let v = lo; v <= hi + 1e-9; v += step) ax.append(svgText(pad + (v - lo) / (hi - lo) * (W - 2 * pad), 12, String(+v.toFixed(2)) + (v + step > hi + 1e-9 ? Q.unit : ""), "tick", v + step > hi + 1e-9 && Q.unit.length > 1 ? "end" : "middle"));
  box.append(ax);
  if (o.note !== false) box.append(h("p.small", (have.some((r) => r.vals.length > 1) ? "Each dot is one of ten evenly spread futures from that model; a number is how many landed together. " : "")
    + (have.some((r) => r.vals.length === 1) ? "A diamond is a model that runs once. " : "") + (isNum(line) ? `The dashed line is ${picNum(q, line)}${Q.unit}.` : "")));
  return box;
}
/** The rows for one day of a place's hours card. */
function dayRows(p, date, q) {
  const d = arr(p.days).find((x) => x.date === date);
  return !d ? [] : arr(p.models).map((m) => { const v = obj(obj(d.models)[m.id])[q]; return { label: m.label, beside: m.beside === true, vals: Array.isArray(v) ? v : isNum(v) ? [v] : [] }; }).filter((r) => r.vals.length);
}
/** What to know about a model shown beside the others and counted in nothing (bb.pictures `beside`), for this quantity. */
function besideNote(p, q) {
  const m = arr(p.models).find((x) => x.beside);
  if (!m) return null;
  const say = arr(m.lacks).includes(q) ? `${m.label} doesn't forecast ${PIC_Q[q].label.toLowerCase()}.`
    : (q === "high_k" || q === "low_k") && m.every_h > 3 ? `${m.label} gives a reading only every ${m.every_h} hours, so its ${q === "high_k" ? "highs can sit a little low" : "lows can sit a little high"}.` : "";
  return say ? h("p.small.beside", say) : null;
}
/** Under a trip's 20 dots: the same futures, split by the centre they came from. */
function splitDots(plan) {
  const d = obj(plan.dots), by = arr(d.by_model).filter((m) => m && arr(m.dots_m).length > 1);
  if (by.length < 2) return null;
  const id = str(plan.id), on = !!pic.split[id];
  return h("div.split", h("button.link", { type: "button", "aria-expanded": String(on), onclick: () => { pic.split[id] = !pic.split[id]; render(false); } }, on ? "Hide what each model says" : "What each model says"),
    on ? campRows(by.map((m) => ({ label: CENTRE[m.centre] || str(m.centre), vals: m.dots_m })), "snow_m", d.line_m) : null,
    on && by.some((m) => m.beside) ? h("p.small", "WeatherNext is Google's model. It's here to compare, and isn't in the chance or the 20 dots above.") : null);
}
const WHOSE = {
  nbm: (n) => `The ${n}% is the National Blend, which mixes many models and corrects them against past weather.`,
  gefs: (n) => `The ${n}% is the American model alone, counted from all of its futures.`,
  ensembles: (n) => `The ${n}% counts every future of the big models together, with equal shares.`,
  "ensembles+nbm": (n) => `The ${n}% is half the National Blend, which corrects many models against past weather, and half the big models together.`,
};
const LEAN = { rain: ["wetter", "drier"], wind: ["windier", "calmer"], cold: ["colder", "milder"], snow: ["snowier", "less snowy"], snow_major: ["snowier", "less snowy"] };
/** Between the number and the model rows: whose number it is, and why the rows can differ from it. */
function whyDiffer(p, pc, rows, why) {
  const whose = pc != null && WHOSE[p.whose] ? WHOSE[p.whose](pc) + " " : "", vals = rows.filter((r) => r.vals.length > 1), lean = LEAN[p.group];
  const share = isNum(p.line) && vals.length ? 100 * vals.reduce((s, r) => s + r.vals.filter((v) => reaches(p.quantity, v, p.line)).length / r.vals.length, 0) / vals.length : null;
  const gap = share == null || pc == null || !lean ? 0 : share - pc;
  return whose + `Below ${rows.length === 1 ? "is one raw model" : "are raw models"}, uncorrected.`
    + (Math.abs(gap) >= 20 ? ` Right now they lean ${lean[gap > 0 ? 0 : 1]}.` : "")
    + (p.days > 1 ? " Both are for the likeliest day, " + dateLabel(p.date) + "." : "")
    + (/American ensemble/.test(why) ? " The American row is a separate copy, perhaps of another run, so it can differ from the American number above." : "")
    + (rows.some((r) => r.beside) ? " WeatherNext is here to compare and isn't counted in the chance." : "");
}
/** A watched event, opened: its number, how it got there, and what each model says about its biggest day. */
function openCase(x) {
  const tz = ET, p = obj(x.pic), place = model.hours(str(p.place)), date = str(p.date), body = h("div.stack.case");
  if (x.pct != null) body.append(h("div", figure(x.pct + "%", "", "blue"), h("p", plainPlaces(x.why))));
  else body.append(h("p", plainPlaces(x.why)));
  const ln = chanceLine(p.history, x.card.issued_utc, tz, "The chance over time");
  if (ln) body.append(ln);
  const q = str(p.quantity), rows = place && PIC_Q[q] ? dayRows(place, date, q) : [], mr = rows.length ? campRows(rows, q, isNum(p.line) ? p.line : null) : null;
  if (mr) body.append(h("div", h("div.pic-h", "What each model says, " + dateLabel(date)), h("p.why-differ", whyDiffer(p, x.pct, rows, str(x.why))), mr, besideNote(place, q)));
  if (place) body.append(h("a.btn.block", { href: "#hours-" + place.place, onclick: () => closeSheet() }, "Hour by hour"));
  openSheet(plainPlaces(x.title), body);
}

// ------------------------------------------------------------------ 3. hour by hour
Object.assign(model, {
  /** now/<place>/hours, or null when there is none or it is too old to draw. */
  hours(place) {
    const c = place && card("now/" + place + "/hours");
    if (!c || expired(c, Date.now(), "", null) || Date.now() - Date.parse(c.issued_utc) > 36 * HOUR) return null;
    const p = obj(c.payload), steps = arr(p.steps).filter((s) => Array.isArray(s) && Date.parse(s[0]) >= Date.now());
    return steps.length < 4 ? null : Object.assign({}, p, { steps, card: c, title: plainPlaces(p.name) || str(p.place) });
  },
  hoursAll() {
    return cardsUnder("now/").filter((c) => /^now\/[^/]+\/hours$/.test(c.card_id)).map((c) => model.hours(c.card_id.split("/")[1])).filter(Boolean)
      .sort((a, b) => /^at-/.test(a.place) - /^at-/.test(b.place) || a.title.localeCompare(b.title));
  },
  hoursHere() { return model.hoursFor(staysAhead()[0]); },
  /** The chart for one stay (staysAhead): the screen's own row for it, its trip's, else the nearest in the same town. */
  hoursFor(s) {
    const mine = model.hours(s.screen) || model.hours(s.plan_id);
    if (mine) return mine;
    if (!isNum(s.lat) || !isNum(s.lon)) return null;
    return model.hoursAll().filter((p) => kmBetween(s, p) <= SAME_TOWN_KM).sort((a, b) => kmBetween(s, a) - kmBetween(s, b))[0] || null;
  },
});
/** Straight to a place's chart if there is one, else ask code to draw it; the screen opens either way. */
function openHours(name) {
  const want = str(name).trim().replace(/[()]/g, "").slice(0, 80);
  if (!want) { const x = model.hoursHere() || model.hoursAll()[0]; go(x ? "hours-" + x.place : "hours-none"); return; }
  const split = (s) => str(s).toLowerCase().split(",").map((x) => x.trim()), [town, st] = split(want);
  const hit = model.hoursAll().find((p) => { const [a, b] = split(p.title); return st ? a === town && st === b : a === town || (/^k[a-z0-9]{3}$/.test(p.place) && a.startsWith(town + " ")); });     // "Boston" is Boston Logan
  if (hit) { go("hours-" + hit.place); return; }
  const req = makeRequest({ text: "Hour by hour chart: " + want, mode: "known" });
  sendRequest({ req, quiet: true });
  if (!BB_PREVIEW) go("hours-" + req.id);
}
/** "Hour by hour" for a place on a card, when it has a chart. */
function hoursLink(place) { const p = model.hours(place); return p ? h("a.link-ish.hours-link", { href: "#hours-" + p.place }, "Hour by hour") : null; }
function seriesWords(plan) {
  const g = gword(planGroup(plan)), what = str(obj(plan.series).what);
  return what === "whole stay" ? `Chance of ${g} over the stay, day by day` : `Best day's chance of ${g}, over time`;
}
const hourWord = (t, tz) => clock(new Date(t), tz).replace(":00", "");

/** What the hours say, one line each, in the chart's own words: {words [{t, say}], icy}. The hourly model's rows first (`hr`), then the steps after them. */
function hourWords(st, hr, tz) {
  const near = (t) => st.reduce((a, b) => (Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a), st[0]);
  const cover = (t) => st.find((s) => s.t >= t) || st[st.length - 1];          // the block those hours belong to
  const icy = (s) => s.wet >= 0.05 && s.sn < s.wet * 0.75 && s.tk[1] <= 273.15;      // wet, not mostly snow, at or below freezing
  const wetWord = (s) => pct(s.wet) + "% " + (s.wet > 0 && s.sn >= s.wet * 0.75 ? "snow" : s.sn <= s.wet * 0.25 ? "rain" : "rain or snow") + (icy(s) ? " (could be ice)" : "");
  const say = (t, r) => {
    const s = near(t), T = (v) => round(kToF(v)) + "°", head = zoned(new Date(t), tz, { weekday: "short" }) + " " + hourWord(t, tz) + ": ";
    if (r) return head + [T(r.k), wetWord(cover(t)), r.snow >= 0.00127 ? inchesOf(r.snow) + " in of snow that hour" : r.rain >= 0.00127 ? "rain falling" : "", isNum(r.g) ? "gusts " + round(msToMph(r.g)) + " mph" : ""].filter(Boolean).join(", ");
    return head + [`${T(s.tk[1])} (${T(s.tk[0])} to ${T(s.tk[2])})`, wetWord(s), s.g ? "gusts " + round(msToMph(s.g[1])) + " mph" : ""].filter(Boolean).join(", ");
  };
  const last = hr.length ? hr[hr.length - 1].t : -Infinity;
  return { icy, words: hr.map((r) => ({ t: r.t, say: say(r.t, r) })).concat(st.filter((s) => s.t > last).map((s) => ({ t: s.t, say: say(s.t) }))) };
}
const hourSteps = (p) => p.steps.map((s) => ({ t: Date.parse(s[0]), tk: s[1], g: s[2], cl: s[3], wet: s[4], sn: s[5] }));
const hourRows = (p) => (p.hourly ? arr(p.hourly.rows).map((r) => ({ t: Date.parse(r[0]), k: r[1], g: r[2], cl: r[3], rain: r[4], snow: r[5] })) : []);

/** The stacked picture: temperature, chance of rain or snow, gusts, cloud, on one time axis. `span`: "2d" and "7d" run from
 *  now; "day" is one day, any day, exactly the steps it is given, with the clock under it as in "2d". */
function meteogram(p, span) {
  const tz = p.tz, now = Date.now(), byClock = span === "2d" || span === "day", end = span === "2d" ? now + 48 * HOUR : Infinity;
  const st = hourSteps(p).filter((s) => s.t <= end + 3 * HOUR);
  const hr = byClock ? hourRows(p).filter((r) => r.t >= now - HOUR && r.t <= end) : [];
  const hourly = hr.length >= 12;
  const W = wide() ? 640 : 326, L = 34, R = 10, t0 = Math.min(st[0].t - 3 * HOUR, hourly ? hr[0].t : Infinity), t1 = st[st.length - 1].t;
  const x = (t) => L + (t - t0) / (t1 - t0) * (W - L - R);
  // each picture has its own name, its own room and its own hours, so it reads by itself
  const P = { t: [54, 130], w: [246, 78], g: [386, 78], c: [526, 16] }, H = 566, panels = Object.values(P);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "chart meteo", role: "img", "aria-label": "Hour by hour in " + p.title + ": temperature, chance of rain or snow, wind gusts and cloud" });
  // days: a line at each local midnight, its name at the top
  const mids = dayTicks(t0, t1, tz, x, 1e9);
  for (const m of mids) for (const [top, ht] of panels) svg.append(svgEl("line", { x1: m.x, x2: m.x, y1: top, y2: top + ht, class: "day" }));
  const edges = [t0].concat(mids.map((m) => m.t), [t1]);
  for (let i = 0; i < edges.length - 1; i++) if (x(edges[i + 1]) - x(edges[i]) > 38) svg.append(svgText((x(edges[i]) + x(edges[i + 1])) / 2, 10, zoned(new Date((edges[i] + edges[i + 1]) / 2), tz, { weekday: "short", day: "numeric" }).replace(",", ""), "dayname"));
  const every = byClock ? 6 : 12;
  for (let t = Math.ceil(t0 / HOUR) * HOUR; t <= t1; t += HOUR) {
    const hh = +zoned(new Date(t), tz, { hour: "2-digit", hourCycle: "h23" });
    if (hh % every === 0 && (byClock || hh === 12) && x(t) > L + 8 && x(t) < W - R - 8) {
      const day = !byClock || hh === 0, word = day ? zoned(new Date(t), tz, { weekday: "short" }) : hourWord(t, tz).replace(/ ([ap])m$/, "$1");      // midnight is named for the day it starts
      for (const [top, ht] of panels) svg.append(svgText(x(t), top + ht + 16, word, day ? "dayname" : ""));
    }
  }
  const band = (pts, y) => svgEl("path", { class: "band", d: "M" + pts.map((q) => x(q.t).toFixed(1) + " " + y(q.v[2]).toFixed(1)).join(" L") + " L" + pts.slice().reverse().map((q) => x(q.t).toFixed(1) + " " + y(q.v[0]).toFixed(1)).join(" L") + " Z" });
  const line = (pts, y, cls) => svgEl("path", { class: cls, d: pathOf(pts.map((q) => [x(q.t), y(q.v)])) });
  const scale = ([top, ht], vals, by) => {
    const lo = Math.floor(Math.min(...vals) / by) * by, hi = Math.max(lo + by, Math.ceil(Math.max(...vals) / by) * by);
    return { lo, hi, y: (v) => top + (1 - (v - lo) / (hi - lo)) * ht };
  };
  const grid = (s, by, unit) => { for (let v = s.lo; v <= s.hi + 1e-9; v += by) svg.append(svgEl("line", { x1: L, x2: W - R, y1: s.y(v), y2: s.y(v), class: "grid" }), svgText(L - 5, s.y(v) + 4, v + unit, "tick", "end")); };
  // temperature
  const tb = st.map((s) => ({ t: s.t, v: s.tk.map(kToF) })), th = hr.map((r) => ({ t: r.t, v: kToF(r.k) }));
  const tv = tb.flatMap((q) => q.v).concat(th.map((q) => q.v)), tby = Math.max(...tv) - Math.min(...tv) > 50 ? 20 : 10, ts = scale(P.t, tv, tby);
  grid(ts, tby, "°");
  svg.append(band(tb, ts.y));
  if (ts.lo < 32 && ts.hi > 32) svg.append(svgEl("line", { x1: L, x2: W - R, y1: ts.y(32), y2: ts.y(32), class: "freeze" }));
  svg.append(hourly ? line(th, ts.y, "ln hrrr") : line(tb.map((q) => ({ t: q.t, v: q.v[1] })), ts.y, "ln"));
  if (ts.lo < 32 && ts.hi > 32) {                                                  // named at the end where the temperature is farther from it
    const off = (q) => Math.min(...q.map((s) => Math.abs(s.v[1] - 32))), n = Math.ceil(tb.length / 6), left = off(tb.slice(0, n)) > off(tb.slice(-n));
    svg.append(svgText(left ? L + 2 : W - R - 2, ts.y(32) - 4, "freezing", "tick halo", left ? "start" : "end"));
  }
  // rain or snow: a bar for each step, over the hours it covers
  const yw = (v) => P.w[0] + (1 - v) * P.w[1];
  for (const v of [0, 0.5, 1]) svg.append(svgEl("line", { x1: L, x2: W - R, y1: yw(v), y2: yw(v), class: v ? "grid" : "axis" }), svgText(L - 5, yw(v) + 4, v * 100 + (v === 1 ? "%" : ""), "tick", "end"));
  st.forEach((s, i) => {
    const from = Math.max(t0, i ? st[i - 1].t : s.t - 3 * HOUR), a = x(from) + 0.75, w = Math.max(1, x(s.t) - x(from) - 1.5);
    const bar = (v0, v1, cls) => { if (v1 - v0 > 0.004) svg.append(svgEl("rect", { x: a.toFixed(1), y: yw(v1).toFixed(1), width: w.toFixed(1), height: (yw(v0) - yw(v1)).toFixed(1), class: cls })); };
    bar(0, s.sn, "snow"); bar(s.sn, s.wet, "rain");
  });
  // gusts
  const gb = st.filter((s) => s.g).map((s) => ({ t: s.t, v: s.g.map(msToMph) })), gh = hr.filter((r) => isNum(r.g)).map((r) => ({ t: r.t, v: msToMph(r.g) }));
  if (gb.length > 1) {
    const gv = gb.flatMap((q) => q.v).concat(gh.map((q) => q.v), [0, 20]), gby = Math.max(...gv) > 40 ? 20 : 10, gs = scale(P.g, gv, gby);
    grid(gs, gby, "");
    svg.append(band(gb, gs.y), hourly && gh.length > 1 ? line(gh, gs.y, "ln hrrr") : line(gb.map((q) => ({ t: q.t, v: q.v[1] })), gs.y, "ln"));
  }
  // cloud: a strip, darker for more
  svg.append(svgEl("rect", { x: L, y: P.c[0], width: W - L - R, height: P.c[1], class: "sky" }));
  const last = hourly ? hr[hr.length - 1].t : -Infinity, steps = st.map((s, i) => ({ t: s.t, from: Math.max(last, i ? st[i - 1].t : s.t - 3 * HOUR), c: s.cl })).filter((c) => c.t > last);
  const cloud = (hourly ? hr.map((r, i) => ({ t: r.t, from: i ? hr[i - 1].t : r.t - HOUR, c: r.cl })) : []).concat(steps);      // where HRRR's hours end, the models' own steps go on
  for (const c of cloud) if (isNum(c.c) && x(c.t) > L) { const a = Math.max(L, x(c.from)); svg.append(svgEl("rect", { x: a.toFixed(1), y: P.c[0], width: Math.max(0, x(c.t) - a).toFixed(1), height: P.c[1], class: "cloud", opacity: (c.c / 100 * 0.75).toFixed(2) })); }
  for (const [[top], words] of [[P.t, "Temperature, °F"], [P.w, "Chance of rain or snow"], [P.g, "Wind gusts, mph"], [P.c, "Cloud (darker is cloudier)"]]) svg.append(svgText(0, top - 14, words, "ptitle", "start"));
  svg.append(svgEl("line", { class: "cursor", y1: P.t[0], y2: P.c[0] + P.c[1], x1: 0, x2: 0 }));

  const hw = hourWords(st, hourly ? hr : [], tz), marks = hw.words.map((w) => ({ x: x(w.t), say: w.say }));
  const first = marks.find((m) => m.x >= x(Math.max(now, t0))) || marks[0];
  return { node: scrubber(svg, marks, first.say), hourly, snow: st.some((s) => s.sn >= 0.02), ice: st.some(hw.icy) };
}

function chartKey(m) {
  const k = (cls, words) => h("span.key", h("i." + cls), words);
  return h("div.keys.small", k("k-ln" + (m.hourly ? ".hrrr" : ""), m.hourly ? "HRRR, the hourly model" : "Middle of the models"), k("k-band", "Range of the models"), k("k-rain", "Rain"), m.snow ? k("k-snow", "Snow") : null);
}
function segment(cls, options, value, pick) {
  return h("div.segctl." + cls, { role: "group" }, ...options.map(([v, label]) => h("button", { type: "button", "aria-current": String(v === value), onclick: () => { pick(v); render(false); } }, label)));
}
function placeChips(cur) {
  return h("div.chips.hour-places", ...model.hoursAll().map((p) => h("a.chip" + (p.place === cur ? ".on" : ""), { href: "#hours-" + p.place, "aria-current": p.place === cur ? "true" : null }, p.title)),
    h("button.chip", { type: "button", onclick: () => openChat({ hint: "Which town?", draft: "Hour by hour in " }) }, "Another place…"));
}
function modelDay(p) {
  const days = arr(p.days).filter((d) => d.date >= ymdIn(p.tz) && arr(p.models).some((m) => m.ensemble && obj(d.models)[m.id])).slice(0, 7);
  if (!days.length) return null;
  const day = days.some((d) => d.date === pic.day) ? pic.day : (days.find((d) => !d.partial) || days[0]).date;
  const snowy = days.some((d) => Object.values(obj(d.models)).some((m) => Math.max(...[].concat(obj(m).snow_m ?? 0)) >= 0.0025));
  const qs = Object.keys(PIC_Q).filter((q) => q !== "snow_m" || snowy), q = qs.includes(pic.q) ? pic.q : "high_k";
  const part = (days.find((d) => d.date === day) || {}).partial;
  return h("section.model-day", { "data-day": day, "data-place": p.title, "data-of": "the day's " + PIC_Q[q].label.toLowerCase() + ", model by model" }, h("h2.title-m", "What each model says"),
    h("div.segctl.q" + qs.length, { role: "group", "aria-label": "Show" }, ...qs.map((k) => h("button", { type: "button", "aria-current": String(k === q), onclick: () => { pic.q = k; render(false); } }, PIC_Q[k].label))),
    h("div.chips.day-chips", ...days.map((d) => h("button.chip" + (d.date === day ? ".on" : ""), { type: "button", "aria-pressed": String(d.date === day), onclick: () => { pic.day = d.date; render(false); } }, dateLabel(d.date).split(" ").slice(0, 2).join(" ").replace(",", "")))),
    h("p.small.day-of", dateLabel(day) + (part ? ", what is left of the day" : "") + (PIC_Q[q].name ? ": " + PIC_Q[q].name : "")),
    campRows(dayRows(p, day, q), q, null), besideNote(p, q));
}
/** What the chart is made of and how old it is, in one line. */
function hoursFrom(p) {
  const ens = arr(p.models).filter((m) => m.ensemble), missing = Object.values(CENTRE).filter((c) => !ens.some((m) => m.label === c));
  const pool = ens.filter((m) => !m.beside), side = ens.find((m) => m.beside), run = pool.map((m) => m.run_utc).sort()[0];
  return "From the " + pool.map((m) => m.label).join(", ").replace(/, ([^,]*)$/, " and $1") + " models, equal shares; the oldest run is from " + when(run, p.tz).replace(":00", "") + (missing.length ? ". The " + missing.join(" and ") + " model hasn't come in" : "") + "."
    + (side ? ` ${side.label} is Google's model, shown only to compare; its run is from ${when(side.run_utc, p.tz).replace(":00", "")}.` : "")
    + (p.hourly ? "" : " The hourly line for the next two days is missing right now.") + " Times are local to " + p.title + ".";
}
VIEWS.hours = (id) => {
  const root = h("div.hours-view", h("a.back", { href: "#dashboard" }, "‹ Today"));
  let p = model.hours(id);
  if (!p && /^q-/.test(str(id))) {
    const r = requestRows().find((x) => x.id === id), link = r && r.links.find((l) => l.tab === "hours"), name = r ? r.text.replace(/^Hour by hour chart: /, "") : "";
    p = link ? model.hours(link.id) : null;
    if (!p) {
      const bad = !r || r.status === "failed" || r.status === "overdue" || r.status === "done";
      root.append(h("h1.title-xl", cap(name) || "Hour by hour"), h("div.card.drawing", bad ? h("p", (r && (r.answer || r.error)) || "That chart is gone. Ask for it again.")
        : h("div.row", h("span.spinner", { "aria-label": "working" }), h("p", "Drawing it from fresh model runs. It takes about a minute and shows here by itself."))),
        bad && name ? h("button.btn", { type: "button", onclick: () => openHours(name) }, "Try again") : null, placeChips(""));
      return root;
    }
  }
  if (!p) {
    root.append(h("h1.title-xl", "Hour by hour"), h("p.empty", id === "none" || !model.hoursAll().length ? "No charts yet. They fill in with the next hourly update." : "No chart for this place right now. Pick another:"), placeChips(""));
    return root;
  }
  const wx = model.weatherNow(), isHere = wx && (model.hoursHere() || {}).place === p.place, m = meteogram(p, pic.span);
  root.append(h("h1.title-xl", p.title), placeChips(p.place));
  if (isHere) root.append(h("p.hours-now", h("b", wx.temp), " now" + (wx.sky ? ", " + wx.sky : ""), h("span.small", [wx.feels ? "feels like " + wx.feels : "", wx.wind ? "wind " + wx.wind : "", wx.gust ? "gusts " + wx.gust : ""].filter(Boolean).map((s) => " · " + s).join(""))));
  root.append(segment("two", [["2d", "Next 2 days"], ["6d", "6 days"]], pic.span, (v) => { pic.span = v; }),
    h("div.card.meteo-card", chartKey(m), m.node, h("p.small", "The real temperature can land outside the range; the models aren't corrected for this spot."
      + (m.ice ? " Ice isn't shown apart: rain at or below freezing could be ice." : ""))));
  const md = modelDay(p);
  if (md) root.append(h("div.card", md));
  root.append(h("p.small.hours-from", hoursFrom(p)));
  return root;
};
