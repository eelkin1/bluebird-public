/* ------------------------------------------------------------------ every page behind the sky
 * One shape for all of them: a painted top with the place's own weather, its name and the few numbers that matter, then a
 * plain sheet with everything else. The words, numbers, charts and buttons come from the live view of the same page
 * (app/src/js), taken as it is and set in the new type, so nothing it says can go missing here. Mac: small things (a day,
 * hour by hour) open in a panel beside the sky; plans, briefings and the Scorecard use the whole window. */

/** The blocks of a live view, grouped under their headings: [{title, nodes}]; what comes before the first heading has no title. */
function lsSections(nodes) {
  const out = [{ title: "", nodes: [] }];
  for (const n of nodes) {
    if (!n || n.nodeType !== 1) continue;
    if (n.classList.contains("sect")) out.push({ title: n.querySelector("h2").textContent, nodes: [...n.children].filter((c) => !/^(H2|SPAN)$/.test(c.tagName)) }); else out[out.length - 1].nodes.push(n);
  }
  return out.filter((s) => s.nodes.length || s.title);
}
const lsSec = (title, ...nodes) => { const got = nodes.flat(Infinity).filter(Boolean); return got.length ? h("section.ls-sec", title ? h("h2", title) : null, ...got) : null; };
/** A live view's nodes without the parts the new top already shows. */
function lsBody(node, drop) { for (const n of node.querySelectorAll(drop.split(",").map((s) => ":scope > " + s.trim()).join(","))) n.remove(); return lsSections([...node.children]).map((s) => lsSec(s.title, s.nodes)); }
const lsRow = (k, v, note) => (v == null || v === "" ? null : h("div.ls-row", h("div", k, note ? h("div.note", note) : null), h("b", v)));
const lsRows = (...rows) => { const r = rows.flat().filter(Boolean); return r.length ? h("div.ls-rows", ...r) : null; };

/** The painted top. sky: {p, t} the place's hourly steps and the moment to paint; land: also its real ground below; campus: K-ville's, with West Campus on it. */
function lsHero(o) {
  const key = lsArtKey(o.sky);
  return h("header.ls-hero" + (o.cls || ""), h("canvas.ls-hero-sky", { "data-art": key, "aria-hidden": "true" }), o.land ? h("canvas.ls-hero-land" + (o.campus ? ".campus" : ""), { "data-land": o.land, "data-art": key, "aria-hidden": "true" }) : null,
    h("div.ls-hero-top", o.back ? h("a.ls-back", { href: o.back[0] }, icon("back", 22), o.back[1]) : lsWide() ? null : lsBrand(), o.menu || (o.back || lsWide() ? null : lsStatusButton())),
    h("div.ls-hero-main", h("div", o.kind ? h("div.kind", o.kind) : null, h("h1", o.title), o.sub ? h("p.sub", o.sub) : null, o.say ? h("p.say", o.say) : null,
      arr(o.nums).length ? h("div.ls-nums", ...o.nums.slice(0, 3).map((b) => h("span", h("b", b.n), b.u))) : null, o.extra || null), o.art || null));
}
/** A page: phone, the top and the sheet under it; Mac, a panel beside the sky, or the top as the left column and the sheet beside it. */
function lsPage(name, hero, body, kind) {
  const strip = lsLiveStrip(), sheet = h("div.ls-sheet", strip, ...body.filter(Boolean));
  if (kind === "panel" && lsWide()) { const sky = VIEWS.dashboard(); if (sky.classList.contains("wide")) { sky.classList.add("has-panel"); sky.append(h("aside.ls-panel", { "data-page": name, role: "region", "aria-label": hero.querySelector("h1").textContent }, hero, sheet)); return sky; } }
  return h("div.ls-page.pg-" + name + (kind === "panel" ? ".narrow" : ""), hero, sheet);
}
// A request on its way shows inside the sheet, not above the picture.
const lsLiveStrip = workStrip;
workStrip = () => null;

// ------------------------------------------------------------------ pictures on a page, drawn after it is in place
const LS_ART = new Map(), lsDone = new WeakMap();
/** A redraw leaves a drawn picture alone while it shows the same thing (taking its size away would wipe it). */
const lsLiveMorph = morph;
morph = (a, b) => { if (a.nodeName === "CANVAS" && b.nodeName === "CANVAS" && lsDone.has(a) && a.className === b.className && ["art", "land", "isle"].every((k) => a.dataset[k] === b.dataset[k])) return; lsLiveMorph(a, b); };
/** A name for {p, t}: what a canvas needs is kept here, since the page itself holds only words. */
function lsArtKey(sky) { const s = sky || lsSkyAt(null), k = [s.p.place, s.p.lat, s.p.lon, Math.round(s.t / HOUR), s.p.card ? s.p.card.issued_utc : ""].join("|"); LS_ART.set(k, s); if (LS_ART.size > 60) LS_ART.delete(LS_ART.keys().next().value); return k; }
/** The weather to paint for a place at a moment: its hourly steps when the app has them, else calm air under its own sun. */
function lsSkyAt(p, t, spot) {
  if (p) return { p, t: lsClamp(t == null ? Date.now() : t, Date.now(), Date.parse(p.steps[p.steps.length - 1][0])) };
  const w = spot || here(), at = t == null ? Date.now() : t, step = (x) => [iso(new Date(x)), [280, 280, 280], [0, 2, 4], (spot && spot.cloud) || 25, (spot && spot.rain) || 0, (spot && spot.snow) || 0];
  return { t: at, p: { place: str(w.name || w.place), lat: isNum(w.lat) ? w.lat : 40, lon: isNum(w.lon) ? w.lon : -75, tz: w.tz || ET, steps: [step(at - 6 * HOUR), step(at + 6 * HOUR)] } };
}
function lsPaintArt() {
  const d = Math.min(window.devicePixelRatio || 1, 2);
  for (const cv of document.querySelectorAll("canvas.ls-hero-sky")) {
    const s = LS_ART.get(cv.dataset.art), w = cv.clientWidth, hh = cv.clientHeight, key = cv.dataset.art + w + "x" + hh;
    if (!s || !w || !hh || lsDone.get(cv) === key) continue;
    lsDone.set(cv, key);
    const small = document.createElement("canvas"), q = 0.4, m = lsMoment(s.p, s.t); m.hush = 1; m.fall = 1;
    lsPaint(small, s.p, Math.max(24, Math.round(w * q)), Math.max(24, Math.round(hh * q)), { blob: 120 * q, t: () => s.t, mix: (i) => (i / (hh * q)) ** 1.4 });
    const fx = document.createElement("canvas"); lsWeatherLayer(fx, s.p, w, hh, d, () => m);
    cv.width = Math.round(w * d); cv.height = Math.round(hh * d); const g = cv.getContext("2d"); g.imageSmoothingQuality = "high"; g.drawImage(small, 0, 0, cv.width, cv.height); g.drawImage(fx, 0, 0, cv.width, cv.height);
    cv.parentElement.style.setProperty("--shade", (0.1 + 0.5 * lsClamp((lsShade(small, 0, 0, 1, 1) - 70) / 130, 0, 1)).toFixed(2));      // brighter sky, more shade behind white words
  }
  for (const cv of document.querySelectorAll("canvas.ls-hero-land")) {
    const s = LS_ART.get(cv.dataset.art), [lat, lon] = cv.dataset.land.split(",").map(Number), w = cv.clientWidth, hh = cv.clientHeight, doc = LSG.off ? null : (cv.classList.contains("campus") && lsCampusDoc()) || lsLand(lat, lon);
    if (!s || !doc || !w || !hh) continue;
    const light = lsLights(lsMoment(s.p, s.t), false)[0][0], snow = cv.dataset.snow === "1" || lsSnowOn(s.p, s.t), W = Math.round(w * d), H = Math.round(hh * d), key = [doc.id, light, snow, W, H, "page"].join("|"), look = { light, snow, az: lat >= 0 ? 205 : 25 }, pic = lsPicture(key, () => (doc.campus ? lsCampusTry(() => lsCampusView(doc, look, W, H)) : lsLandscape(doc, look, W, H)));
    if (pic && lsDone.get(cv) !== key) { lsDone.set(cv, key); cv.width = W; cv.height = H; cv.getContext("2d").drawImage(pic, 0, 0); cv.dataset.on = "1"; }
  }
  for (const cv of document.querySelectorAll("canvas.ls-isle")) {
    const look = obj(LS_LOOKS.get(cv.dataset.isle)), w = cv.clientWidth, hh = cv.clientHeight, doc = LSG.off || !look.at ? null : (look.tents && lsCampusDoc()) || lsLand(look.at.lat, look.at.lon);
    if (!doc || !w || !hh) continue;
    const W = Math.round(w * d), H = Math.round(hh * d), key = ["isle", doc.id, look.key, W, H].join("|"), pic = lsPicture(key, () => (doc.campus ? lsCampusTry(() => lsIsland(doc, look, W, H)) : lsIsland(doc, look, W, H)));
    if (pic && lsDone.get(cv) !== key) { lsDone.set(cv, key); cv.width = W; cv.height = H; cv.getContext("2d").drawImage(pic, 0, 0); cv.dataset.on = "1"; }
  }
}
LS_ON_PICTURE.push(lsPaintArt);

// ------------------------------------------------------------------ a plan's island and its numbers
const LS_LOOKS = new Map();
/** Where a plan is: its page's own spot (a flight's landing end), the plan's spot, or the position in its id. */
function lsPlanSpot(plan, pg) {
  const spots = pg ? pg.spots : [], s = spots.find((x) => x.role === "to" && isNum(x.lat)) || spots.find((x) => isNum(x.lat)) || (obj(plan.spot).lat != null ? plan.spot : null);
  if (s) return s;
  const m = /-(\d{4,5})([ns])(\d{4,5})([ew])$/.exec(str(plan.id));
  return m ? { lat: +m[1] / 100 * (m[2] === "n" ? 1 : -1), lon: +m[3] / 100 * (m[4] === "e" ? 1 : -1), name: planTitle(plan), tz: ET } : null;
}
/** The day of a plan that matters most, and its numbers, by the same order Today uses (config/longsky.yaml `lead`). */
function lsPlanLead(plan, pg) {
  const L = LS_FACTS.lead, spot = lsPlanSpot(plan, pg), days = spot ? arr(spot.days) : [], today = ymdIn(ET), word = (d) => (d.date === today ? "today" : lsWeekday(d.date)), nums = [];
  let day = null; const put = (d, n, u) => { day = day || d; nums.push({ n, u }); }, top = (f) => days.map((d) => [d, f(d)]).filter((x) => isNum(x[1])).sort((a, b) => b[1] - a[1])[0];
  const late = obj(obj(obj(pg).flight).p).late60; if (isNum(late)) nums.push({ n: latePct(late), u: "chance of landing an hour late or worse" });
  const gust = top((d) => dayMax(d, "gust_ms")), wet = top((d) => dayMax(d, "pop")), hot = top((d) => d.high_k), cold = top((d) => (isNum(d.low_k) ? -d.low_k : null)), a = plan.answer;
  if (gust && gust[1] >= L.gust_ms) put(gust[0], String(round(msToMph(gust[1]))), "mph gusts " + word(gust[0]));
  if (a && str(a.shown) && isNum(a.line_m) && obj(plan.want).prefer === "yes" && isNum(a.p) && a.p >= L.snow_probability) nums.push({ n: a.shown, u: "chance of " + inchesOf(a.line_m) + " in or more of snow" });
  if (wet && wet[1] >= L.precip_probability) put(wet[0], pct(wet[1]) + "%", "chance of " + (dayWet(wet[0]).replace(/^\d+% /, "") || "rain") + " " + word(wet[0]));
  if (cold && -cold[1] <= L.low_k) put(cold[0], tempOf(-cold[1]), cold[0].date === today ? "low tonight" : "low " + word(cold[0]));
  if (hot && (hot[1] >= L.high_k || !nums.length)) put(hot[0], tempOf(hot[1]), "high " + word(hot[0]));
  const start = Date.parse(plan.start), left = Math.round((Date.parse(ymdOf(plan.start, ET)) - Date.parse(today)) / 864e5);
  if (!nums.length && start > Date.now() && isNum(left)) nums.push({ n: String(left), u: left === 1 ? "day away" : "days away" });
  return { nums, day: day || days[0] || null, spot };
}
/** What the island shows: the plan's own forecast on the day that matters most; plain grey ground when it is too far off for one. */
function lsPlanLook(plan) {
  const pg = model.planPage(plan), lead = lsPlanLead(plan, pg), spot = lead.spot, p = spot && !plan.ended ? model.hoursAt(spot, Object.assign({}, plan, { chart: "" })) : null;
  if (!spot) return null;
  const tz = str(spot.tz) || ET, first = Math.max(Date.now(), Date.parse(plan.start) || 0), last = p ? Date.parse(p.steps[p.steps.length - 1][0]) : 0, t = lead.day ? Math.max(first, lsAt(lead.day.date, 13, tz)) : lsAt(ymdIn(tz, first), 13, tz);
  const held = obj(plan.want).what === "snow" && isNum(obj(plan.answer).p) && plan.answer.p > 0.5 && Date.parse(plan.start) < Date.now();
  let m = null, snow = held;
  if (p && first < last) { const at = Math.min(t, last), around = [-6, -3, 0, 3, 6].map((x) => lsMoment(p, lsClamp(at + x * HOUR, Date.now(), last))); m = Object.assign({}, around[2], { rain: Math.max(...around.map((x) => x.rain)), snow: Math.max(...around.map((x) => x.snow)), gust: Math.max(...around.map((x) => x.gust)) }); snow = held || lsSnowOn(p, at); }
  else if (lead.day) { const w = dayWords(lead.day).toLowerCase(), pop = dayMax(lead.day, "pop") || 0, sn = /snow|flurr/.test(w); m = { el: 40, cloud: /mostly cloudy|overcast|^cloudy|rain|snow/.test(w) ? 0.8 : /partly/.test(w) ? 0.35 : /sunny|clear/.test(w) ? 0.1 : 0.4, rain: sn ? 0 : pop, snow: sn ? pop : 0, gust: dayMax(lead.day, "gust_ms") || 3 }; }
  if (!m) m = lsTownLook(spot, plan);
  const q = (v) => Math.round(v * 5) / 5, look = m ? { light: m.rain > 0.5 ? "wet" : m.cloud > 0.75 ? "cloud" : "day", snow, cloud: q(Math.max(m.cloud, m.rain, m.snow)), rain: q(m.rain), flakes: q(m.snow), gust: Math.round(m.gust / 4) * 4 } : { light: "day", still: true, snow: false, cloud: 0, rain: 0, flakes: 0, gust: 0 };
  Object.assign(look, { az: spot.lat >= 0 ? 205 : 25, at: { lat: spot.lat, lon: spot.lon }, tents: /k-?ville/i.test(str(plan.id)) }); look.key = JSON.stringify(look);
  LS_LOOKS.set(plan.id, look);
  return look;
}
/** No page and no hourly chart: the town's own daily forecast (now/<place>/local) for the first daytime of the plan it reaches. */
function lsTownLook(spot, plan) {
  const c = BluebirdAssist.localFor({ lat: spot.lat, lon: spot.lon, name: str(spot.name) }, allCards()), from = Math.max(Date.now(), Date.parse(plan.start) || 0), x = c ? arr(obj(c.payload).periods).find((y) => Date.parse(y.end_utc) > from && isNum(y.high_k) && Date.parse(y.start_utc) < Date.parse(plan.end)) : null;
  if (!x) return null;
  const w = str(x.short || x.words).toLowerCase(), n = parseInt(x.chance, 10) / 100 || 0, sn = /snow|flurr/.test(w);
  return { cloud: /mostly cloudy|overcast|^cloudy|rain|snow/.test(w) ? 0.8 : /partly|mostly sunny|mostly clear/.test(w) ? 0.35 : /sunny|clear/.test(w) ? 0.1 : 0.4, rain: sn ? 0 : n, snow: sn ? n : 0, gust: 3 };
}
const lsIsle = (plan) => { const l = lsPlanLook(plan); return l ? h("canvas.ls-isle", { "data-isle": plan.id, "aria-hidden": "true" }) : null; };
function lsPlanSay(plan, pg) { return (pg && pg.judgement && pg.judgement.headline) || str(plan.status_line); }
function lsPlanKind(plan) {
  const f = plan.type === "flight" ? flightParts(plan) : null, a = Date.parse(plan.start), b = (Date.parse(plan.end) || a) - 1000, today = ymdIn(ET), e = isNaN(b) ? today : ymdOf(iso(new Date(b)), ET), near = (Date.parse(e) - Date.parse(today)) / 864e5;
  if (plan.type === "trip" && a <= Date.now() && b > Date.now()) return "Trip, " + (e === today ? "until tonight" : "now to " + (near < 6 ? lsWeekday(e) : dateLabel(e)));
  return [planKind(plan) + (f && f.flight ? " " + f.flight : ""), planDay(plan)].filter(Boolean).join(", ");
}
/** One plan the desk half filled in must never take the others with it: it shows as its plain card. */
function lsPlanItem(plan, small) { try { return lsPlanIsland(plan, small); } catch (e) { console.error("plan island", plan.id, e); return small ? null : planCard(plan); } }
function lsPlanIsland(plan, small) {
  const pg = model.planPage(plan), lead = lsPlanLead(plan, pg), names = pg ? [...new Map(pg.spots.flatMap((s) => s.alerts).map((a) => [a.event, a])).values()] : [];
  return h("article.ls-plan" + (small ? ".small" : ""), { "data-focus": plan.id }, h("a.cover", { href: "#plan-" + plan.id, "aria-label": planTitle(plan) }), lsIsle(plan) || h("div.ls-isle"), !small && lsLandless(lsPlanSpot(plan, pg)) ? h("p.ls-wait", "Drawing this place's island. It shows here by itself.") : null,
    h("div.w", h("div.kind", lsPlanKind(plan)), h("h3", planTitle(plan)), names.length && !small ? h("div.tags", ...names.map((a) => h("span.tag.tone-" + alertTone(a), a.event))) : null, h("p", lsPlanSay(plan, pg)),
      !small && pg && pg.judgement && plan.want && str(plan.status_line) && plan.status_line !== pg.judgement.headline ? h("p.also", plan.status_line) : null),
    lead.nums.length && !small ? h("div.n", h("b", lead.nums[0].n), h("span", lead.nums[0].u)) : null, small ? null : planMenuButton(plan));
}
/** K-ville as one more island: the likeliest night to look at. */
function lsKvillePlan() { const s = obj(LS_FACTS.kville); return { id: "kville", type: "season", title: "K-ville", spot: { lat: s.lat, lon: s.lon, tz: ET, name: "K-ville" }, start: iso(nowDate()), end: iso(new Date(Date.now() + 7 * 864e5)), days: [] }; }
const lsNightPct = (n) => (n && n.status !== "gap" ? n.display_pct ?? n.number_a_pct : null);
function lsKvilleBest() { const k = model.kville(), v = k.nights.filter((n) => isNum(lsNightPct(n)) && !kvPast(n)).sort((a, b) => lsNightPct(b) - lsNightPct(a))[0]; return v ? { n: lsNightPct(v), day: v.night_date ? lsWeekday(v.night_date) : str(v.night) } : null; }
function lsKvilleItem(small) {
  const best = lsKvilleBest(), say = !best ? "No numbers yet." : small ? best.day + " looks likeliest, " + best.n + "%" : best.day + " is the night to look at so far.";      // always here: it is the door to K-ville's page
  return h("article.ls-plan" + (small ? ".small" : ""), h("a.cover", { href: "#kville", "aria-label": "K-ville" }), lsIsle(lsKvillePlan()), h("div.w", h("div.kind", tentingNow() ? "Durham, tenting season" : "Durham"), h("h3", "K-ville"), h("p", say)), small || !best ? null : h("div.n", h("b", best.n + "%"), h("span", "chance of grace " + best.day)));
}

// ------------------------------------------------------------------ a day
SUB_TAB.day = "dashboard";
const lsLiveParse = parseHash;
parseHash = (hash) => { const m = /^#?day-(\d{4}-\d\d-\d\d)$/.exec(String(hash || "")); return m ? { tab: "dashboard", sub: "day", arg: m[1] } : lsLiveParse(hash); };
VIEWS.day = (ymd) => {
  const week = lsWeek(), days = week ? (LSW.span = LSW.span || lsSpan(week), lsDays(week)) : [], d = days.find((x) => x.ymd === ymd);
  if (!d) return lsPage("day", lsHero({ back: ["#dashboard", "Today"], title: ymd ? lsWeekday(ymd) : "That day" }), [h("p", "This day isn't on the sky any more, or its forecast hasn't come in yet.")], "panel");
  const p = d.chart || week, tz = d.stay.tz, noon = lsAt(ymd, 14, tz), sun = computeSun(noon, d.stay.lat, d.stay.lon, tz), nums = d.big.slice(), have = nums.map((b) => b.u).join(" ");
  if (isNum(d.high) && !/high/.test(have)) nums.push({ n: lsF(d.high) + "°", u: "high" }); if (isNum(d.low) && !/\blow\b/.test(have)) nums.push({ n: lsF(d.low) + "°", u: "low" });
  const wet = Math.max(...d.steps.map((s) => (s[4] || 0) + (s[5] || 0)), 0), at = d.steps.length ? Date.parse(d.steps.reduce((a, s) => ((s[4] || 0) + (s[5] || 0) > (a[4] || 0) + (a[5] || 0) ? s : a))[0]) : noon;
  const over = lsAlerts().filter((a) => a.raw && (a.on ? a.from < lsAt(ymd, 12, tz) + 12 * HOUR : townOf(a.stay.place) === d.town) && a.to > lsAt(ymd, 0, tz)), say = [...new Set(d.lines.map((x) => x.text).concat(d.judged, arr(d.more).map((x) => x.text)))], figs = [...new Set(d.lines.concat(arr(d.more)).flatMap((x) => x.figures))].filter((t) => !/^Watching:/.test(t) && !/\b(watch|advisory|warning)\b/i.test(t) && !/high \d+°F, low/.test(t));      // the rows and the warnings below say those
  const watch = model.watch().filter((x) => (x.level === "heads_up" || x.level === "watching") && x.title && (d.watch.includes(x) || (str(obj(x.pic).date) === ymd && d.rows.includes(str(x.pic.place)))));
  const nextDay = lsYmd(lsAt(ymd, 12, tz) + 24 * HOUR, tz), t0 = lsAt(ymd, 0, tz), t1 = lsAt(nextDay, 0, tz), steps = p.steps.filter((s) => { const t = Date.parse(s[0]); return t > t0 && t <= t1 + HOUR; });
  const chart = steps.length > 2 ? lsNarrow(() => meteogram(Object.assign({}, p, { steps, hourly: p.hourly && steps.length > 7 && Date.parse(steps[steps.length - 1][0]) < Date.now() + 47 * HOUR ? Object.assign({}, p.hourly, { rows: arr(p.hourly.rows).filter((r) => { const t = Date.parse(r[0]); return t >= t0 && t <= t1; }) }) : null }), "day")) : null;
  const mday = arr(p.days).filter((x) => x.date === ymd), md = mday.length ? lsNarrow(() => modelDay(Object.assign({}, p, { days: mday }))) : null;
  if (md) for (const n of md.querySelectorAll("h2, .day-chips, .day-of")) n.remove();
  const first = d.lines.length || d.judged.length ? say : [d.text].concat(say);
  return lsPage("day", lsHero({ back: ["#dashboard", "Today"], title: ymd === lsYmd(Date.now(), tz) ? "Today" : d.name, sub: d.town + ", " + zoned(new Date(noon), tz, { day: "numeric", month: "long" }), nums, sky: lsSkyAt(p, wet > 0.4 ? Math.min(noon + 5 * HOUR, Math.max(noon - 5 * HOUR, at)) : noon) }), [
    lsSec("", ...first.map((t, i) => h("p" + (i ? "" : ".lead"), t)),
      lsRows(lsRow("High", isNum(d.high) ? lsF(d.high) + "°F" : null, d.from), lsRow("Low", isNum(d.low) ? lsF(d.low) + "°F" : null, "The night after"), lsRow("Rain or snow", d.pop != null ? Math.round(d.pop * 100) + "%" : null),
        lsRow("Gusts", d.gust != null ? "up to " + Math.round(msToMph(d.gust)) + " mph" : d.gustModels != null ? "about " + Math.round(msToMph(d.gustModels)) + " mph" : null, d.gust == null && d.gustModels != null ? "The middle of the computer models" : null),
        isFinite(sun.sunrise) ? lsRow("Sunrise and sunset", clock(iso(new Date(sun.sunrise)), tz) + " and " + clock(iso(new Date(sun.sunset)), tz)) : null)),
    lsSec("", figs.length ? h("ul.ls-figs", ...figs.map((t) => h("li", t))) : null),
    over.length ? lsSec("Official warnings", ...over.flatMap((a) => [townOf(a.stay.place) === d.town ? null : h("p.small", "In " + townOf(a.stay.place) + ", before or after you move:"), alertCard(a.raw, a.spot, false)])) : null,
    watch.length ? lsSec("Bluebird is watching", h("div.ls-list", ...watch.map(lsWatchRow))) : null,
    chart ? lsSec("Hour by hour", chartKey(chart), chart.node, h("a.btn.block", { href: "#hours-" + p.place }, "The whole week")) : null,
    md ? lsSec("What each model says", md) : null,
    d.words.length ? lsSec("The full forecast", ...d.words.map((t) => h("p", t)), h("p.small", "From the " + (d.from === "National Weather Service" ? "National Weather Service" : d.from) + ".")) : null], "panel");
};
function lsWatchRow(x) {
  const inside = [h("div", h("div.q", cap(str(x.title).replace(/^Watching: /, ""))), x.why ? h("div.small", plainPlaces(x.why)) : null), x.pct == null ? null : h("b.pc", x.pct + "%")];
  return x.pic ? h("button.ls-item", { type: "button", "aria-label": x.title + (x.pct == null ? "" : ", " + x.pct + "%") + ". How it got here", onclick: () => openCase(x) }, ...inside, icon("chevron", 18)) : h("div.ls-item", ...inside);
}

// ------------------------------------------------------------------ hour by hour, a plan, the plans, K-ville
/** The live charts pick their width by the window; in a panel or a column they need the phone's, or their words shrink. */
function lsNarrow(f) { const mm = window.matchMedia; window.matchMedia = (q) => (/min-width: 900px/.test(q) ? { matches: false } : mm.call(window, q)); try { return f(); } finally { window.matchMedia = mm; } }
const lsLiveHours = VIEWS.hours, lsLivePlan = VIEWS.plan, lsLivePlans = VIEWS.plans, lsLiveKville = VIEWS.kville;
VIEWS.hours = (id) => {
  const node = lsNarrow(() => lsLiveHours(id)), p = model.hours(id), wx = model.weatherNow(), hr = model.hoursHere(), mine = wx && hr && p && hr.place === p.place, title = node.querySelector("h1").textContent;
  const mc = mine ? minuteCard(model.minuteStrip()) : null, more = mine ? h("button.btn.block", { type: "button", onclick: () => openWeather(wx) }, "The next 12 hours in numbers") : null;
  return lsPage("hours", lsHero({ back: ["#dashboard", "Today"], title, sub: "Hour by hour", nums: mine ? [{ n: wx.temp, u: "now" }].concat(wx.gust ? [{ n: String(wx.gust).replace(/\D+$/, ""), u: "mph gusts" }] : []) : null, sky: p ? lsSkyAt(p) : null }),
    [mc ? lsSec("The next two hours", mc) : null, ...lsBody(node, ".back, h1"), more ? lsSec("", more) : null], "panel");
};
VIEWS.plan = (id) => {
  const plan = model.plan(id), node = lsNarrow(() => lsLivePlan(id));
  if (!plan) return lsPage("plan", lsHero({ back: ["#plans", "Plans"], title: "Plan" }), lsBody(node, ".back, h1"));
  const pg = plan.ended ? null : model.planPage(plan), lead = lsPlanLead(plan, pg), s = lead.spot, look = plan.ended ? null : lsPlanLook(plan), p = s && !plan.ended ? model.hoursAt(s, Object.assign({}, plan, { chart: "" })) : null, tz = s && str(s.tz) || ET;
  const day = lead.day ? lsAt(lead.day.date, 14, tz) : null, sky = p ? lsSkyAt(p, day) : s ? lsSkyAt(null, lsAt(ymdIn(tz, Math.max(Date.now(), Date.parse(plan.start) || 0)), 14, tz), Object.assign({}, s, look && !look.still ? { cloud: look.cloud * 100, rain: look.rain, snow: look.flakes } : {})) : null;
  const say = lsPlanSay(plan, pg), hero = lsHero({ cls: ".tall", back: ["#plans", "Plans"], menu: planMenuButton(plan), kind: lsPlanKind(plan), title: planTitle(plan), say, nums: plan.ended ? null : lead.nums, sky, land: s && !(look && look.still) ? s.lat + "," + s.lon : null });
  if (look && look.snow) { const c = hero.querySelector(".ls-hero-land"); if (c) c.dataset.snow = "1"; }
  if (look && look.still) hero.append(lsIsle(plan));
  const h1 = node.querySelector(".judge-h"); if (h1 && h1.textContent === say) h1.remove();
  return lsPage("plan", hero, lsBody(node, ".back, .plan-top"));
};
VIEWS.plans = () => {
  const node = lsLivePlans(), live = model.plans().filter((x) => !x.ended), kv = lsKvilleItem();
  for (const n of node.querySelectorAll(":scope > .masthead, :scope > .plans-head")) n.remove();
  const kids = [...node.children], season = node.querySelector(".kv-season-line"), hint = kids.find((n) => n.matches("p.hint")), list = kids.find((n) => n.matches(".stack:not(.asks)"));
  const secs = lsSections(kids.filter((n) => n !== hint && n !== list && !n.matches(".kv-season-line"))), first = secs[0] && !secs[0].title ? secs.shift() : null, strip = lsLiveStrip();
  const hr = lsWeek(), also = lsAlsoWatching(hr ? lsDays(hr) : []), miss = lsMisses(), news = lsNewest(3);      // the Mac's Today has no foot, so what the phone keeps there is here
  return h("div.ls-plansview", lsWide() ? null : h("div.ls-top", lsBrand(), lsStatusButton()), h("h1", "Your plans"), obj(model.top()).foot ? h("p.ls-close", model.top().foot) : null, strip, first ? h("div.ls-first", ...first.nodes) : null,
    live.length ? null : quiet("No plans yet. Tell Bluebird about one and it starts watching the weather for it.", "swift"), h("div.ls-isles", ...live.map((x) => lsPlanItem(x)), kv), hint ? h("p.ls-hint", hint.textContent) : null, season,
    h("div.ls-cols", also ? lsSec("Also watching", also) : null, miss ? lsSec("What we missed", miss) : null, news ? lsSec("Newest briefings", news) : null, ...secs.map((s) => lsSec(s.title, s.nodes))));
};
VIEWS.kville = () => {
  const node = lsLiveKville(), k = model.kville(), t = k.tonight, v = lsNightPct(t), gear = node.querySelector(".gear"), best = lsKvilleBest(), s = obj(LS_FACTS.kville); if (gear) gear.remove();
  const eb = node.querySelector(":scope > .kv-eyebrow"), when_ = eb ? eb.textContent.replace(/\s*·\s*/, ", ") : ""; if (eb) eb.remove();
  const p = model.hoursAll().find((x) => lsKm(x, s) < 12);
  return lsPage("kville", lsHero({ cls: ".tall", back: ["#plans", "Plans"], menu: gear, kind: "Durham, " + (tentingNow() ? "tenting season" : "not tenting"), title: "K-ville", sub: when_, nums: [v != null ? { n: v + "%", u: "chance of grace " + (kvPast(t) ? "last night" : "tonight") } : null, best && best.n !== v ? { n: best.n + "%", u: "chance of grace " + best.day } : null].filter(Boolean), sky: p ? lsSkyAt(p) : lsSkyAt(null, null, Object.assign({ tz: ET, name: "K-ville" }, s)), land: s.lat + "," + s.lon, campus: true }), lsBody(node, ".masthead"));
};

// ------------------------------------------------------------------ under the plans on Today, and beside them on the Mac
function lsMisses() {
  const all = model.watch().filter((x) => x.kind === "miss" && x.title);
  return all.length ? h("div.ls-list", ...all.map((x) => h("details.ls-item.ls-fold", h("summary", h("div", h("div.q", plainPlaces(x.title))), icon("chevron", 18)), x.why ? h("p.small", plainPlaces(x.why)) : null))) : null;
}
function lsNewest(n) {
  const sch = model.schedule(), on = new Set(sch.working.map((x) => str(x.case))), rows = sch.working.map((x) => h("div.brow.working", h("div", h("div.q", str(x.question) || str(x.case)), h("div.small", ["The team is on it", phaseWord(x.phase)].filter(Boolean).join(" · "))), h("span.spinner", { "aria-label": "working" })))
    .concat(requestsShown().filter((r) => !on.has(r.case)).slice(0, 3).map(requestRow), model.briefingSubjects().slice(0, n).map(briefRow));
  return rows.length ? h("div.blist", ...rows) : null;
}
function lsAlsoWatching(days) {
  const shown = new Set(days.flatMap((d) => d.watch)), home = model.homeSnow(), on = new Map(days.map((d) => [d.ymd, d.rows]));
  const rest = model.watch().filter((x) => (x.level === "heads_up" || x.level === "watching") && x.title && !shown.has(x) && !(x.pic && arr(on.get(str(x.pic.date))).includes(str(x.pic.place))));
  const rows = (home ? [h("div.ls-item", { "data-card": home.id }, h("div", h("div.q", home.title), home.why ? h("div.small", home.why) : null, hoursLink(home.place)))] : []).concat(typeof lsStormQuiet === "function" ? [lsStormQuiet()].filter(Boolean) : [], rest.map(lsWatchRow));
  return rows.length ? h("div.ls-list", ...rows) : null;
}
function lsNotes() {
  const asks = model.asks(), still = stillThere(), work = lsLiveStrip(), news = newsCard(), pill = (words, body, title) => h("button.ls-note", { type: "button", onclick: () => openSheet(title, body()) }, words, icon("chevron", 16));
  const out = [typeof lsStormNote === "function" ? lsStormNote() : null, still ? pill(still.querySelector("b").textContent, () => stillThere() || h("p", "Thanks, that's saved."), "Where you are") : null,
    asks.length ? pill(asks.length === 1 ? "Add a plan? " + str(asks[0].title).replace(/^\w+:\s*/, "").split(",")[0] : asks.length + " plans to confirm", () => askList(model.asks()), "Found in your calendar") : null,
    news ? h("div.ls-newswrap", news, h("button.ls-note.ls-newspill", { type: "button", onclick: () => openNews(inbox()) }, newsCount(inbox().length), icon("chevron", 16))) : null, work];      // the pill: small Mac windows
  return out.some(Boolean) ? h("div.ls-notes", ...out) : null;
}
