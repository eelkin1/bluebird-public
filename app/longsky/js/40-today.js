/* ------------------------------------------------------------------ Today: the week as one sky
 * Phone: headline and now at the top, then each day in its place down the sky, alerts as ribbons as long as they last,
 * and the plans where the ground ends. Mac: the same week from left to right. One look, one tap for the rest. */
const lsYmd = (t, tz) => ymdIn(tz, typeof t === "number" ? t : Date.parse(t));
const lsWeekday = (ymd) => new Intl.DateTimeFormat("en-US", { timeZone: "UTC", weekday: "long" }).format(new Date(ymd + "T12:00:00Z"));
/** The moment it is `hour` o'clock on a local day (DST-safe: found from that day's own midnight). */
function lsAt(ymd, hour, tz) {
  let t = Date.parse(ymd + "T12:00:00Z");
  for (let i = 0; i < 3; i++) { const m = localMinutes(t, tz), d = lsYmd(t, tz); t += (hour * 60 - m.mins) * 60000 + (Date.parse(ymd) - Date.parse(d)); }
  return t;
}
const lsKm = kmBetween;

/** The plan's weather for one stay, if a plan covers it: its days, alerts and judgement (trips/<id>/page). */
function lsStayPage(stay) {
  for (const plan of model.plans().filter((p) => !p.ended)) {
    const pg = model.planPage(plan), s = pg && pg.spots.filter((x) => isNum(x.lat) && lsKm(x, stay) < SAME_TOWN_KM)[0];
    if (s && Date.parse(plan.start) <= (stay.until || Infinity) && Date.parse(plan.start) <= stay.from + HOUR) return { plan, spot: s, judgement: pg.judgement };
  }
  return null;
}
const lsStayLocal = (stay) => BluebirdAssist.localFor({ lat: stay.lat, lon: stay.lon, name: stay.place }, allCards());
function lsWeek() {
  const parts = [];
  for (const stay of staysAhead()) { const p = model.hoursFor(stay); if (!p) break; parts.push({ from: stay.from, until: stay.until || Infinity, stay, p }); }
  if (!parts.length) return null;
  const key = parts.map((x) => [x.p.place, x.p.card.issued_utc, x.until, x.p.steps.length].join()).join("|");
  if (lsWeek.key === key) return lsWeek.got;
  const first = parts[0].p, steps = parts.flatMap((x, i) => x.p.steps.filter((s) => { const t = Date.parse(s[0]); return (!i || t > x.from) && t <= x.until; }));
  lsWeek.key = key; lsWeek.got = steps.length < 4 ? null : Object.assign({}, first, { steps, parts });
  return lsWeek.got;
}
/** The stretch of the week a moment falls in; a plain chart is all one stretch. */
const lsPart = (p, t) => (p.parts ? p.parts.find((x) => t < x.until) || p.parts[p.parts.length - 1] : { p, stay: p, from: 0, until: Infinity });

/** Every day the sky shows: its words, high and low, and the numbers that matter that day. Each number names its source. */
function lsDays(p) {
  const tz = p.tz, { t0, t1 } = lsSpan(p), top = model.top(), used = new Set(), days = [], stays = staysAhead(), has = new Map();
  const about = (stay) => { if (!has.has(stay)) has.set(stay, { page: lsStayPage(stay), local: lsStayLocal(stay), chart: model.hoursFor(stay) }); return has.get(stay); };
  const items = (top ? top.items : []).map((item) => ({ item, on: lsDayNamed(item.text) })), today = lsYmd(t0, tz), watch = model.watch().filter((x) => (x.level === "heads_up" || x.level === "watching") && x.pic && x.pic.date && x.pct != null);
  for (let ymd = today; lsAt(ymd, 9, tz) < t1; ymd = lsYmd(lsAt(ymd, 12, tz) + 24 * HOUR, tz)) {
    const stay = stayOn(ymd, stays), { page, local, chart } = about(stay), rows = [chart && chart.place, stay.screen, stay.plan_id].filter(Boolean);
    const steps = chart ? chart.steps.filter((s) => lsYmd(s[0], tz) === ymd) : [], name = lsWeekday(ymd), d = { ymd, name, steps, big: [], stay, page, chart, rows, town: townOf(stay.place), moved: townOf(stay.place) !== townOf(stays[0].place), watch: watch.filter((x) => x.pic.date === ymd && rows.includes(str(x.pic.place))) };
    const own = page && page.spot.days.find((x) => x.date === ymd), per = local ? arr(obj(local.payload).periods).filter((x) => lsYmd(x.start_utc, tz) === ymd) : [];
    const gusts = own ? [own.day, own.night].map((x) => obj(x).gust_ms).filter(isNum) : [], pops = own ? [own.day, own.night].map((x) => obj(x).pop).filter(isNum) : per.map((x) => parseInt(x.chance, 10) / 100).filter(isNum);
    const k = (key) => (own && isNum(own[key]) ? own[key] : per.map((x) => x[key]).find(isNum));
    d.high = k("high_k"); d.low = k("low_k"); d.gust = gusts.length ? Math.max(...gusts) : null; d.pop = pops.length ? Math.max(...pops) : null;
    d.from = own || per.length ? str(own ? "National Weather Service" : obj(local.payload).source) || "The town's forecast" : "Computer models";
    if (!isNum(d.high) && steps.length > 5) d.high = Math.max(...steps.map((s) => s[1][1]));
    if (!isNum(d.low) && steps.length > 5) d.low = Math.min(...steps.map((s) => s[1][1]));
    if (d.gust == null && steps.length) d.gustModels = Math.max(...steps.map((s) => s[2][1]));
    d.words = own ? [own.day, own.night].map((x) => str(obj(x).text)).filter(Boolean) : per.map((x) => str(x.words)).filter(Boolean);
    d.judged = page && page.judgement ? arr(page.judgement.points).filter((x) => arr(x.keys).some((q) => String(q).endsWith(":day:" + ymd))).map((x) => str(x.text)) : [];
    // the Editor's own line about this day, by the day it names first
    d.lines = items.filter((x) => x.on === name || (x.on === "tomorrow" && days.length === 1) || (x.on === "today" && ymd === today)).map((x) => x.item);
    d.lines.forEach((x) => used.add(x));
    const before = days.length ? days[days.length - 1].text : "", fresh = d.judged.find((x) => x !== before);      // a line about two days is said once
    d.text = d.lines.length ? d.lines[0].text : fresh || (d.words[0] || "").split(/(?<=\.)\s/).slice(0, 2).join(" ") || lsStepWords(steps);
    const L = LS_FACTS.lead, big = d.big, snow = d.watch.find((x) => /snow/.test(str(x.pic.group)) && x.pct >= L.snow_probability * 100);
    if (d.gust != null && d.gust >= L.gust_ms) big.push({ n: String(Math.round(msToMph(d.gust))), u: "mph gusts" });
    if (snow) big.push({ n: snow.pct + "%", u: "chance of " + snow.of.replace(/ in a day$/, "") });
    if (d.pop != null && d.pop >= L.precip_probability) big.push({ n: Math.round(d.pop * 100) + "%", u: "chance of " + lsFalls(own ? [own.day, own.night].map((x) => ({ words: obj(x).words, pop: obj(x).pop })) : per.map((x) => ({ words: x.short, pop: parseInt(x.chance, 10) / 100 })), L.precip_probability, d.high) });
    if (isNum(d.high) && d.high >= L.high_k) big.push({ n: lsF(d.high) + "°", u: "high" });
    if (isNum(d.low) && d.low <= L.low_k) big.push({ n: lsF(d.low) + "°", u: "low" });
    if (!big.length && isNum(d.high)) big.push({ n: lsF(d.high) + "°", u: "high", plain: true });
    if (steps.length || own || per.length) days.push(d);
  }
  // a line that names no day goes with the day its figures name, on that day's page; no day at all, or one past the sky: under the headline
  days.lede = [];
  for (const { item, on } of items) {
    if (used.has(item)) continue;
    const figs = arr(item.figures).join(" "), at = on ? [] : days.map((d) => figs.search(new RegExp("\\b" + d.name.slice(0, 3) + "(" + d.name.slice(3) + ")?\\b"))), first = Math.min(...at.filter((n) => n >= 0)), d = days[at.indexOf(first)];
    if (d) d.more = (d.more || []).concat(item); else days.lede.push(item);
  }
  return days;
}
/** What a day's chance is of, from the short words of the day and of the night that reach it, by the plan pages' own rule (bb/planpage.py `_falls`):
 * "rain", "snow", "rain or snow", or "rain, snow or ice". When the words name nothing that falls, the day's high decides, if it can. */
function lsFalls(parts, lead, high) {
  const kinds = new Set();
  for (const x of parts) {
    if (!isNum(x.pop) || x.pop < lead) continue;
    let w = str(x.words).toLowerCase().replace(/(snow|rain|thunder)\s?(?:showers|shower|storms?)/g, "$1");
    for (const [k, re] of [["snow", /blizzard/g], ["ice", /freezing (?:rain|drizzle)|sleet|\bice\b|wintry/g], ["rain", /thunder|t-?storm/g], ["snow", /snow|flurr/g], ["rain", /rain|shower|drizzle/g]]) { const left = w.replace(re, " "); if (left !== w) kinds.add(k); w = left; }
  }
  const rain = kinds.has("rain"), snow = kinds.has("snow");
  return kinds.has("ice") ? "rain, snow or ice" : rain !== snow ? (snow ? "snow" : "rain") : rain || !isNum(high) || (high >= 273 && high < 278) ? "rain or snow" : high < 273 ? "snow" : "rain";
}
/** The day a sentence is about: the first it names. "This morning" counts only when it names no other ("likelier than it did this morning"). */
function lsDayNamed(text) {
  const m = /\b(?:(monday|tuesday|wednesday|thursday|friday|saturday|sunday)|(tomorrow)|today|tonight|this (?:afternoon|evening))\b/i.exec(text);
  return m ? (m[1] ? cap(m[1].toLowerCase()) : m[2] ? "tomorrow" : "today") : /\bthis morning\b/i.test(text) ? "today" : null;
}
function lsStepWords(steps) {
  if (!steps.length) return "";
  const r = Math.max(...steps.map((s) => s[4] || 0)), s = Math.max(...steps.map((x) => x[5] || 0)), c = steps.reduce((a, x) => a + x[3], 0) / steps.length;
  return (s >= 0.3 ? "Snow in " + Math.round(s * 100) + "% of the model runs." : r >= 0.3 ? "Rain in " + Math.round(r * 100) + "% of the model runs." : c > 70 ? "Cloudy, and mostly dry in the models." : c > 35 ? "Some cloud, and mostly dry in the models." : "Mostly clear and dry in the models.");
}
function lsAlerts() {
  return staysAhead().flatMap((stay, i) => lsStayAlerts(stay).map((a) => Object.assign(a, { stay, place: i ? townOf(stay.place) : "", from: a.on && Math.max(a.on, stay.from), to: Math.min(a.off || Infinity, stay.until || Infinity) }))
    .filter((a) => (a.on ? a.from < a.to : !i)));
}
function lsStayAlerts(stay) {
  const page = lsStayPage(stay), local = lsStayLocal(stay), src = page ? page.spot.alerts : local ? arr(obj(local.payload).alerts) : [];
  return src.map((a) => { const ev = str(a.event); return { spot: page ? page.spot : { tz: stay.tz, name: stay.place }, event: ev, on: Date.parse(a.onset_utc) || null, off: Date.parse(a.ends_utc) || null, tone: /warning/i.test(ev) ? "red" : /flood|snow|winter|ice|storm/i.test(ev) ? "amber" : "blue",
    icon: /flood/i.test(ev) ? "flood" : /wind|gale/i.test(ev) ? "wind" : /snow|winter|blizzard/i.test(ev) ? "snow" : /cold|freez|frost|chill/i.test(ev) ? "cold" : "alert", raw: a }; });
}
const lsShortTime = (t, tz) => clock(new Date(t).toISOString(), tz).replace(":00", "");
const lsAlertName = (a) => a.event + (a.place ? " in " + a.place : "");
function lsAlertWords(a, tz) {
  if (!a.on || a.on < Date.now()) return a.off ? lsAlertName(a) + " until " + lsShortTime(a.off, tz) + " " + lsWeekday(lsYmd(a.off, tz)).slice(0, 3) : lsAlertName(a);
  return lsAlertName(a) + " from " + lsShortTime(a.on, tz);
}

function lsAlertSpan(a, tz) {
  if (!a.off) return lsAlertName(a);
  const now = a.on <= Date.now(), d0 = lsYmd(a.on, tz), d1 = lsYmd(a.off, tz), end = lsShortTime(a.off, tz) + " " + lsWeekday(d1).slice(0, 3);
  return lsAlertName(a) + (now ? " until " + end : ", " + lsShortTime(a.on, tz) + (d0 === d1 ? "" : " " + lsWeekday(d0).slice(0, 3)) + " to " + end);
}

// ------------------------------------------------------------------ pieces both layouts use
function lsStatusButton() {
  const s = healthLine(), t = model.top();
  const word = !state.ready ? "Loading" : s.st !== "green" ? s.line : t && t.stale ? "Updated " + shortWhen(lastUpdated(), model.where().tz) : "Up to date";
  return h("button.ls-pill", { type: "button", "data-state": s.st, "aria-haspopup": "dialog", onclick: () => openStatus() }, s.st === "green" ? null : h("span.ls-dot." + s.st), word);
}
const lsBrand = () => h("a.ls-brand", { href: "#dashboard", "aria-label": "Bluebird, today" }, lsBird("bluebird", 40), h("span", "Bluebird"));
function lsNow() {
  const wx = model.weatherNow(), m = model.minuteStrip(), hr = model.hoursHere();
  if (!wx) return null;
  const sky = cap([wx.sky || "Reported", "in", str(wx.place).split(",")[0]].join(" ")) + ".";
  return h("a.ls-now", { href: hr ? "#hours-" + hr.place : "#dashboard", "aria-label": `Right now: ${wx.temp}, ${sky}${m ? " " + m.line : ""}` }, h("span.big", wx.temp), h("span.say", sky), m ? h("span.say", str(m.line).replace(/ (am|pm)\b/g, "\u00a0$1")) : null, wx.stale ? h("span.say", "This reading is old.") : null);
}
function lsSkyWindow() {
  const w = here(), c = columnFor({ place: w.place, lat: w.lat, lon: w.lon });
  return c ? h("a.ls-orb", { href: "#column-" + c.p.key }, h("span.eye", icon("sky", 40)), h("span.lb", "3D sky")) : null;
}
function lsBig(b, first) { return h("span.ls-big" + (first ? ".lead" : ""), h("b", b.n), h("span", b.u)); }
function lsDayBlock(d, i, wide) {
  const evening = i === 0 && localMinutes(Date.now(), LSW.p ? LSW.p.tz : ET).mins >= 15 * 60, hilo = [isNum(d.high) && !evening ? "High " + lsF(d.high) + "°" : "", isNum(d.low) ? (isNum(d.high) && !evening ? "low " : "Low ") + lsF(d.low) + "°" : ""].filter(Boolean).join(", ");
  const big = d.big.filter((b) => !b.plain), show = big.slice(0, wide ? 1 : 2);
  return h("a.ls-day", { href: "#day-" + d.ymd, "data-ymd": d.ymd, "data-town": d.town, "aria-label": (evening ? "Tonight" : i === 0 ? "Today" : d.name) + (d.moved ? " in " + d.town : "") + ". " + d.text },
    h("h2", evening ? "Tonight" : i === 0 ? "Today" : d.name, icon("chevron", 20)), d.moved ? h("span.ls-in", "In " + d.town) : null, wide ? show.map((b, j) => lsBig(b, j === 0)) : null, h("p", d.text), hilo ? h("p.hilo", hilo) : null, wide ? null : show.map((b, j) => lsBig(b, j === 0)));
}
/** Give every day's sentence at most n lines, ending at a whole sentence where one fits. -> the tallest day, px */
function lsDayLines(week, blocks, n) {
  const ps = blocks.map((b) => b.querySelector("p:not(.hilo)")), cut = (p) => p.scrollHeight > p.clientHeight + 1;
  week.style.setProperty("--day-lines", n || 1); week.classList.toggle("bare", !n);
  for (const p of ps) p.textContent = p.dataset.full = p.dataset.full || p.textContent;
  for (const p of ps.filter(cut)) {
    const says = p.dataset.full.match(/[^.!?]+[.!?]+(?=\s|$)\s*/g) || [];
    while (says.length > 1 && cut(p)) { says.pop(); p.textContent = says.join("").trim(); }
    if (cut(p)) p.textContent = p.dataset.full;
  }
  return Math.max(...blocks.map((b) => b.offsetHeight));
}
function lsMarks(p) {
  const says = LSW.says || new Map(), fits = (ymd, k, up) => { const own = says.get(ymd), v = own && (up ? own.high : own.low); return !isNum(v) || Math.abs(v - k) <= LS_FACTS.sky.label_gap_k; };
  const { t0, t1 } = lsSpan(p), out = [], by = new Map();
  for (const s of p.steps) { const t = Date.parse(s[0]); if (t < t0 + 3 * HOUR || t > t1) continue; const k = lsYmd(t, p.tz); by.set(k, (by.get(k) || []).concat([[t, s[1][1]]])); }
  const whole = [...by].filter(([, v]) => v.length >= 4);
  for (const [ymd, v] of whole) {
    const hi = v.reduce((a, b) => (b[1] > a[1] ? b : a)), lo = v.reduce((a, b) => (b[1] < a[1] ? b : a));
    if (fits(ymd, hi[1], true)) out.push(Object.assign(hi, { up: true }));
    if (Math.abs(lo[0] - hi[0]) >= 5 * HOUR && fits(ymd, lo[1], false)) out.push(lo);
  }
  out.sort((a, b) => a[0] - b[0]);
  const kept = out.filter((m, i) => !i || m[0] - out[i - 1][0] >= 5 * HOUR);
  return new Set(kept.map((m) => lsYmd(m[0], p.tz))).size * 2 < whole.length ? [] : kept;
}
function lsLine(p, x, y, down, w, hh, halo) {
  const { t0, t1 } = lsSpan(p), wx = model.weatherNow(), first = lsInterp(t0, p.steps.map((s) => Date.parse(s[0])), p.steps.map((s) => s[1][1]));
  const pts = [[t0, first]].concat(p.steps.filter((s) => { const t = Date.parse(s[0]); return t > t0 && t <= t1; }).map((s) => [Date.parse(s[0]), s[1][1]]));
  const at = ([t, k]) => (down ? [x(k), y(t)] : [x(t), y(k)]).map((v) => v.toFixed(1)).join(" "), d = "M" + pts.map(at).join("L");
  const svg = svgEl("svg", { width: w, height: hh, viewBox: `0 0 ${w} ${hh}`, class: "ls-line", role: "img", "aria-label": "Temperature through the week: " + lsMarks(p).map((m) => lsF(m[1]) + "° " + lsWeekday(lsYmd(m[0], p.tz))).join(", ") });
  if (halo) svg.append(svgEl("path", { d, fill: "none", stroke: "#17305f", "stroke-width": 8, "stroke-linejoin": "round", opacity: 0.32 }));
  svg.append(svgEl("path", { d, fill: "none", stroke: "#fff", "stroke-width": down ? 3 : 3.5, "stroke-linejoin": "round", "stroke-linecap": "round" }));
  for (const m of lsMarks(p)) {
    if (!down && (x(m[0]) > w - 40 || x(m[0]) < 40)) continue;
    const [cx, cy] = at(m).split(" ").map(Number), g = svgEl("g", { class: "pt", "data-at": down ? cy : cx });
    const t = svgEl("text", down ? { x: cx - 13, y: cy + 6, "text-anchor": "end" } : { x: cx, y: cy + (m.up ? -16 : 30), "text-anchor": "middle" });
    t.textContent = lsF(m[1]) + "°"; g.append(svgEl("circle", { cx, cy, r: 6 }), t); svg.append(g);
  }
  return svg;
}
function lsRange(p) { const { t1 } = lsSpan(p), v = p.steps.filter((s) => Date.parse(s[0]) <= t1).map((s) => s[1][1]), lo = Math.min(...v), hi = Math.max(...v), pad = Math.max(0, 8 - (hi - lo)) / 2; return [lo - pad, hi + pad]; }

// ------------------------------------------------------------------ the screen
const lsLiveDashboard = VIEWS.dashboard;
VIEWS.dashboard = () => {
  const p = lsWeek(), top = model.top();
  if (!p) return h("div.ls-plain", lsLiveDashboard());       // no hourly numbers for here yet: the live screen, in the new frame
  const wide = lsWide(), days = lsDays(p), alerts = lsAlerts(), root = h("div.ls-today" + (wide ? ".wide" : ""), { "data-place": p.place });
  LSW.says = new Map(days.map((d) => [d.ymd, { high: d.high, low: d.low }]));
  const head = h("header.ls-head", wide ? null : h("div.ls-top", lsBrand(), lsStatusButton()), h("h1", top ? top.headline : "Reading the sky…"), days.lede.length ? h("p.ls-lede", days.lede.map((x) => x.text).join(" ")) : null, lsNow(), lsSkyWindow(), lsNotes());
  root.append(head);
  const foot = top ? str(top.foot) : "";                       // the Editor's closing line leads into the plans; on the Mac it opens the Plans page
  for (const a of alerts.filter((x) => !x.on)) head.append(h("span.ls-ribbon.flat." + a.tone, icon(a.icon, 20), a.event));
  root.append(h("div.ls-week", wide || !LSW.phone ? null : { style: { height: LSW.phone.end + "px" } }, ...days.map((d, i) => lsDayBlock(d, i, wide)), ...alerts.filter((a) => a.on).map((a, i) => h("a.ls-ribbon." + a.tone, { href: "#day-" + lsYmd(Math.max(a.from, Date.now()), p.tz), "data-on": a.from, "data-off": isFinite(a.to) ? a.to : "", "data-row": i }, h("i"), h("span", icon(a.icon, 20), wide ? h("bdi", { "data-full": lsAlertSpan(a, p.tz), "data-name": lsAlertName(a) }, lsAlertSpan(a, p.tz)) : lsAlertWords(a, p.tz)))),
    h("a.ls-linehit", { href: "#hours-" + p.place, "aria-label": "Hour by hour" })));
  const plans = model.plans().filter((x) => !x.ended), also = lsAlsoWatching(days), miss = lsMisses(), news = wide ? null : lsNewest(3);
  if (wide) root.append(h("section.ls-strip", { "aria-label": "Your plans" }, ...plans.map((x) => lsPlanItem(x, true)), lsKvilleItem(true),
    h("a.ls-rest", { href: "#plans" }, h("span", cap([miss ? "what we missed" : "", also ? "also watching" : "", "newest briefings"].filter(Boolean).join(", "))), icon("chevron", 16))));
  else root.append(h("section.ls-plans", { id: "ls-plans" }, h("h2", "Your plans"), foot ? h("p.ls-close", foot) : null, h("div.ls-isles", ...plans.map((x) => lsPlanItem(x)), lsKvilleItem()),
    also ? lsSec("Also watching", also) : null, miss ? lsSec("What we missed", miss) : null, news ? lsSec("Newest briefings", news, h("a.btn.block", { href: "#briefings" }, "All briefings")) : null,
    BB_PREVIEW ? h("p.ls-foot", "A test copy, with your real cards as they stood on " + BB_PREVIEW + ". Asking the team is off here. It times its own scrolling, so I can see how fast it runs.") : null));
  return root;
};

/** Put everything where its hour is. Runs after every draw and resize; reads sizes once, then writes. */
function lsLayout(tight) {
  const root = document.querySelector("#view > .ls-today, #view .ls-today"), on = !!root, p = on ? lsWeek() : null;
  document.body.dataset.ls = on ? "sky" : "page"; lsPaintArt(); LSW.root.dataset.on = LSW.front.dataset.on = on ? "1" : "";
  if (!on || !p) return;
  const W = document.documentElement.clientWidth, H = window.innerHeight, { t0, t1 } = lsSpan(p), S = LS_FACTS.sky, week = root.querySelector(".ls-week"), old = week.querySelector(".ls-line");
  if (old) old.remove();
  const plansAt = root.querySelector(".ls-strip"); if (plansAt) { plansAt.classList.toggle("tight", !!tight); plansAt.hidden = tight === "none"; }
  const [lo, hi] = lsRange(p), q = (k) => (k - lo) / (hi - lo);
  if (root.classList.contains("wide")) {
    const px = W / ((t1 - t0) / HOUR), X = (t) => (t - t0) / HOUR * px;         // the whole week fits the window, whatever its width
    const blocks = [...week.querySelectorAll(".ls-day")], pitch0 = Math.min(210, (W - 32) / blocks.length), xs = blocks.map((b, i) => Math.max(28, X(i ? lsAt(b.dataset.ymd, 7, p.tz) : t0))), rows = Math.max(1, week.querySelectorAll(".ls-ribbon").length);
    // each day starts at its own 7 am, moved over where a short day (tonight, the last one) would leave no room for its words
    for (let i = 1; i < xs.length; i++) xs[i] = Math.max(xs[i], xs[i - 1] + pitch0);
    for (let i = xs.length - 1, right = W; i >= 0; i--) right = xs[i] = Math.min(xs[i], right - pitch0);
    blocks.forEach((b, i) => Object.assign(b.style, { left: xs[i] + "px", width: Math.min(290, (i + 1 < xs.length ? xs[i + 1] : W) - xs[i] - 20) + "px" }));
    // top to bottom: the headline, the line (clear of the headline and the round window), the warnings, the days, the plans. A short window gets a flatter line.
    const box = (sel) => { const n = root.querySelector(sel); return n ? n.getBoundingClientRect() : null; }, said = [box(".ls-head h1"), box(".ls-lede"), box(".ls-now"), box(".ls-notes")].filter((b) => b && b.height), orb = box(".ls-orb"), aside = [box(".ls-newswrap")].filter((b) => b && W >= 1200)[0], strip = root.querySelector(".ls-strip:not([hidden])");
    const headB = Math.max(...said.map((b) => b.bottom)), headR = Math.max(...said.map((b) => b.right)) + 20, pitch = tight === "none" && rows > 3 ? 36 : 40, gap = H * 0.02, foot = strip ? strip.getBoundingClientRect().top + parseFloat(getComputedStyle(strip).paddingTop) : H - 24;
    const pts = p.steps.map((x) => [X(Date.parse(x[0])), q(x[1][1])]).filter(([x]) => x > -px && x < W), low = (r) => Math.max(H * 0.47, ...pts.map(([x, k]) => (x < headR ? headB + 84 : aside && x > aside.left - 24 && x < aside.right + 24 ? aside.bottom + 52 : orb && x > orb.left - 24 ? orb.bottom + 52 : 124) + k * r));
    // the days' sentences get as many lines as leave the line room to rise and fall: two at least, and fewer only once the plans have given up their place
    let floor = 0; for (let n = 6; n >= (strip ? 2 : 0); n--) { floor = foot - lsDayLines(week, blocks, n) - pitch * rows - gap - 30; if (low(60) <= floor) break; }
    let r = H * 0.16; while (r > (strip ? 34 : 16) && low(r) > floor) r -= 4;
    if (low(r) > floor && strip) return lsLayout(tight ? "none" : true);       // no room even so (three warnings, a small window): the plans take less, then wait on their own tab
    const y0 = low(r), Y = (k) => y0 - q(k) * r;
    lsPaintWorld(p, { w: W, h: H, px, across: 1 }); LSW.X = X; LSW.Y = Y; LSW.px = px; LSW.W = W; LSW.H = H;
    week.prepend(lsLine(p, X, Y, false, W, H, false));
    for (const a of week.querySelectorAll(".ls-ribbon")) { const x0 = Math.max(0, Math.min(X(+a.dataset.on), W - 230)), x1 = Math.min(W, X(+a.dataset.off || t1)); Object.assign(a.style, { left: x0 + "px", width: Math.max(44, x1 - x0) + "px", top: y0 + gap + 2 + pitch * +a.dataset.row + "px" }); const t = a.querySelector("bdi"); t.textContent = t.dataset.full; if (t.scrollWidth > t.clientWidth) t.textContent = t.dataset.name; }      // its times are a tap away on a bar too short for them
    for (const b of blocks) b.style.top = y0 + gap + pitch * rows + 14 + "px";
    lsSizeAir(W, H); lsScrub(LSW.t && LSW.t >= t0 && LSW.t < t1 ? LSW.t : t0);
    return;
  }
  // phone
  const px = S.phone_px_per_hour, head = root.querySelector(".ls-head"), ref = Math.round(Math.max(H * 0.5, H - 389)), topY = Math.max(ref + 50, head.offsetHeight + 60), y = (t) => topY + (t - t0) / HOUR * px, end = y(t1);
  const X = (k) => W * (0.675 + 0.225 * q(k));
  LSW.phone = { W, H, ref, topY, px, end, X, t0, t1, landH: H - ref + 50 };
  lsPaintWorld(p, { w: W, h: Math.round(end), top: topY, px });
  // white words on a bright cloud: the brightest patch behind the heading says how much blue goes between them
  let lit = 0; for (let i = 0; i < 10; i++) for (let j = 0; j < 4; j++) lit = Math.max(lit, lsShade(LSW.sky, j / 4, i / 10 * head.offsetHeight / end, 1 / 4, head.offsetHeight / 10 / end));
  root.style.setProperty("--head-h", head.offsetHeight + "px"); root.style.setProperty("--head-shade", lsClamp((lit - 105) / Math.max(1, lit - 45), 0, 0.75).toFixed(2));
  week.style.height = end + "px";
  week.prepend(lsLine(p, X, y, true, W, Math.round(end), true));
  week.querySelector(".ls-linehit").style.cssText = `left:${W * 0.66}px;width:${W * 0.34}px;top:${topY}px;height:${end - topY}px`;
  // the words: each at its hour, nudged down where two would touch
  const items = [];
  for (const b of week.querySelectorAll(".ls-day")) { const first = b === week.querySelector(".ls-day"); items.push([b, first ? topY + 90 : y(lsAt(b.dataset.ymd, 8, p.tz)), b.offsetHeight]); }
  for (const a of week.querySelectorAll(".ls-ribbon")) { const from = Math.max(t0, +a.dataset.on), to = Math.min(t1, +a.dataset.off || t1), bar = a.querySelector("i"); items.push([a, y(from), 40]); a.dataset.y0 = y(from); a.dataset.y1 = y(to); bar.style.height = y(to) - y(from) + "px"; bar.style.left = 14 + 11 * +a.dataset.row + "px"; }
  items.sort((a, b) => a[1] - b[1]);
  let floor = 0;
  const put = items.map(([n, want, hh]) => { const at = Math.max(want, floor); floor = at + hh + 16; return [n, at, hh]; });
  let ceil = end - 24;                                  // and none runs past the week's end into the plans below
  for (let i = put.length - 1; i >= 0 && put[i][1] + put[i][2] > ceil; i--) { put[i][1] = Math.max(topY, ceil - put[i][2]); ceil = put[i][1] - 16; }
  const total = Math.round(end), shade = put.map(([n, at, hh]) => (n.classList.contains("ls-day") ? Math.max(...[0, 1, 2].map((j) => lsShade(LSW.sky, 0.1, (at + hh * j / 3) / total, 0.5, hh / 3 / total))) : 0));
  put.forEach(([n, at], i) => { n.style.top = at + "px"; const bar = n.querySelector("i"); if (bar) bar.style.top = n.dataset.y0 - at + "px"; if (n.classList.contains("ls-day")) n.dataset.ink = shade[i] > 158 ? "dark" : shade[i] > 95 ? "mid" : "light"; });
  lsSizeAir(W, H); lsScroll();
}
function lsScroll() {
  const g = LSW.phone;
  if (!g || LSW.root.dataset.on !== "1" || lsWide()) return;
  const s = window.scrollY, past = Math.max(0, s + g.H - 60 - g.end), t = lsClamp(g.t0 + (s + g.ref - g.topY) / g.px * HOUR, g.t0, g.t1);
  LSW.near = lsClamp(1 - past / 90, 0, 1);
  LSW.land.style.cssText = `width:${g.W}px;height:${g.landH}px;top:${g.H - g.landH}px;transform:translateY(${past}px)`;
  lsAtMoment(t, g.W, g.landH); lsAhead(g.W, g.landH);
  LSW.bird.style.transform = `translate(${Math.min(g.X(lsMoment(LSW.p, t).temp + 0) - 42, LSW.W - 84)}px,${g.ref - 42 - past * 1.2}px)`;
  LSW.flag.style.transform = `translate(${Math.min(g.W * 0.42, g.W - 20 - LSW.flag.offsetWidth)}px,${g.H - 232 + past}px)`;
  LSW.bird.style.opacity = LSW.flag.style.opacity = LSW.near;
  for (const pt of document.querySelectorAll(".ls-line .pt")) pt.style.opacity = Math.abs(+pt.dataset.at - (s + g.ref)) < 44 ? 0 : 1;
}
/** Mac: fly the bird to a moment. */
function lsScrub(t) {
  const p = LSW.p; if (!p || !LSW.X) return;
  t = lsClamp(t, LSW.span.t0, LSW.span.t1);
  LSW.near = 1; const lh = Math.round(LSW.H * 0.37);
  LSW.land.style.cssText = `width:${LSW.W}px;height:${lh}px;top:${LSW.H - lh}px`;
  lsAtMoment(t, LSW.W, lh); lsAhead(LSW.W, lh);
  const x = LSW.X(t), y = LSW.Y(LSW.now.temp);
  LSW.bird.style.transform = `translate(${lsClamp(x, 52, LSW.W - 52) - 46}px,${y - 92}px)`; LSW.bird.style.opacity = LSW.flag.style.opacity = 1;
  const fw = LSW.flag.offsetWidth, fx = x + 56 + fw > LSW.W - 20 ? x - 56 - fw : x + 56;      // beside the bird, and above the line wherever the line climbs past it
  let top = y - 24; for (let i = 0; i <= 6; i++) top = Math.min(top, LSW.Y(lsMoment(p, lsClamp(LSW.span.t0 + (fx + fw * i / 6) / LSW.px * HOUR, LSW.span.t0, LSW.span.t1)).temp) - 10);
  LSW.flag.style.transform = `translate(${fx}px,${top - 42}px)`;
  LSW.beam.style.cssText = `left:${x - 1}px;top:${y + 8}px;height:${LSW.H - y - 120}px`;
  for (const pt of document.querySelectorAll(".ls-line .pt")) pt.style.opacity = Math.abs(+pt.dataset.at - x) < 62 ? 0 : 1;
}
function lsAhead(w, hh) {
  const p = LSW.p, key = [LSW.key, w, hh].join();
  if (!lsLandAt(LSW.span.t0) || lsWide() || LSW.ahead === key) return;   // the Mac paints the whole week at once
  LSW.ahead = key; const keep = LSW.t, was = LSW.now;
  for (let t = LSW.span.t0; t < LSW.span.t1; t += HOUR) { LSW.t = t; lsDrawLand(lsMoment(p, t), w, hh); }
  LSW.t = keep; LSW.now = was; LSW.land.dataset.key = ""; lsDrawLand(was, w, hh);
}
let lsTick = 0; const lsWaiting = new Map();
const lsSoon = (f, kind) => { lsWaiting.set(kind || "draw", f); if (!lsTick) lsTick = requestAnimationFrame(() => { lsTick = 0; const all = [...lsWaiting.values()]; lsWaiting.clear(); for (const g of all) g(); }); };
window.addEventListener("scroll", () => lsSoon(lsScroll, "move"), { passive: true });
window.addEventListener("resize", () => lsSoon(() => render(false)));
document.addEventListener("pointermove", (e) => { if (lsWide() && LSW.root.dataset.on === "1" && LSW.X && e.pointerType === "mouse" && !e.target.closest("#rail,#top,#sheet,.ls-panel")) lsSoon(() => lsScrub(LSW.span.t0 + e.clientX / LSW.px * HOUR), "move"); });
