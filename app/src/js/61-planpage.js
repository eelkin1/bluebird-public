Object.assign(model, {
  plan(id) { return model.plans().find((p) => p.id === id) || null; },
  planPage(plan) {
    const c = card("trips/" + plan.id + "/page");
    if (!c || plan.updating || plan.adding || Date.now() - Date.parse(c.issued_utc) > 36 * HOUR) return null;
    const p = obj(c.payload), now = Date.now();
    const spots = arr(p.spots).map((s) => Object.assign({}, s, { alerts: arr(s.alerts).filter((a) => !a.ends_utc || Date.parse(a.ends_utc) > now),
      days: arr(s.days).filter((d) => d.date >= ymdIn(str(s.tz) || ET)) }));
    return { spots, judgement: p.judgement && str(p.judgement.headline) ? p.judgement : null, flight: isNum(obj(obj(p.flight).p).late60) || str(obj(p.flight).none) ? p.flight : null, card: c };
  },
  /** The hour-by-hour chart nearest a spot (its own, or a place within 3 km); else the station the plan's odds are for. */
  hoursAt(spot, plan) {
    const far = (p) => Math.hypot(p.lat - spot.lat, (p.lon - spot.lon) * Math.cos(spot.lat * Math.PI / 180)) * 111;
    const own = isNum(spot.lat) ? model.hoursAll().filter((p) => far(p) <= 3).sort((a, b) => far(a) - far(b))[0] : null;
    return own || (plan.type === "flight" ? null : model.hours(str(plan.chart)));
  },
  /** Briefings about a plan: the ones filed under it (bb.subjects), newest first. */
  planBriefings(plan) {
    const all = obj(payload("ops/briefings/subjects").subjects);
    const of = (b) => { const s = [obj(all[b.id]), obj(b.subject)].find((x) => str(x.plan)); return s ? [s.plan].concat(arr(s.plans)) : [str(obj(b.subject).id)]; };
    return model.briefings().filter((b) => b.id === str(plan.case) || of(b).includes(plan.id));
  },
  planQuestions(plan) {
    const all = obj(payload("ops/briefings/subjects").subjects), keep = new Set(requestsShown().map((r) => r.id));
    const about = (r) => [obj(all[r.id.replace(/^q-/, "chat-")])].some((s) => [s.plan].concat(arr(s.plans)).includes(plan.id)) || r.text.startsWith("About my plan " + planTitle(plan) + ":");
    return requestRows().filter((r) => !r.case && about(r) && (r.status === "done" || keep.has(r.id)));
  },
});
const TONE_OF = { calm: "green", heads_up: "amber", alert: "red" };
const alertTone = (a) => (/warning/i.test(str(a.event)) ? "red" : "amber");
const tempOf = (k) => (isNum(k) ? round(kToF(k)) + "°" : "–");
/** The day's worst of day and night for one number. */
const dayMax = (d, k) => { const v = [d.day, d.night].map((x) => obj(x)[k]).filter(isNum); return v.length ? Math.max(...v) : null; };
/** "97% rain": the chance, named for what the forecast says would fall. */
function dayWet(d) {
  const p = dayMax(d, "pop"), w = (str(obj(d.day).words) + " " + str(obj(d.night).words)).toLowerCase(), ice = /freezing (rain|drizzle)|sleet|\bice\b|wintry/.test(w), snow = /snow|flurr|blizzard/.test(w), rain = /rain|shower|drizzle|storm/.test(w.replace(/snow showers?/g, ""));
  return isNum(p) ? pct(p) + "% " + (ice ? "rain, snow or ice" : snow && rain ? "rain or snow" : snow ? "snow" : rain ? "rain" : "rain or snow") : "";
}
const dayWords = (d) => str(obj(d.day).words) || str(obj(d.night).words);

function planKind(plan) { return plan.type === "flight" ? "Flight" : plan.type === "trip" ? "Trip" : cap(str(plan.type).replace(/_/g, " ") || "Plan"); }
/** When it is: a movie or a dinner by its hours, a trip or a flight by its days. */
const planDay = (plan) => (plan.type === "trip" || plan.type === "flight" ? "" : (/\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d.*$/.exec(str(plan.title)) || [""])[0]) || planWhen(plan);
function planMenuButton(plan) {
  return /^p-/.test(plan.id) ? null : h("button.icon-btn.plan-menu", { type: "button", "aria-label": "Plan menu: " + planTitle(plan), onclick: () => openPlanMenu(plan) }, icon("dots", 22));
}

// ------------------------------------------------------------------ in the list
function planCard(plan) {
  const pg = model.planPage(plan), f = plan.type === "flight" ? flightParts(plan) : null, j = pg && pg.judgement;
  const c = h("article.card.plan.plan-card", { "data-focus": plan.id },
    h("div.between.plan-top", h("div", h("div.small", [planKind(plan), f && f.flight, planDay(plan)].filter(Boolean).join(" · ")),
      h("h2.title-l.plan-t", h("a.plan-open", { href: "#plan-" + plan.id }, planTitle(plan)))), planMenuButton(plan)));
  const names = pg ? [...new Map(pg.spots.flatMap((s) => s.alerts).map((a) => [a.event, a])).values()] : [];
  if (names.length) c.append(h("div.tags", ...names.map((a) => h("span.tag.tone-" + alertTone(a), a.event))));
  if (j) c.append(h("p.plan-say.serif", j.headline));
  else if (str(plan.status_line)) c.append(h("p.plan-say.serif", plan.status_line));
  if (j && pg.spots.some((s) => s.days.length) && plan.want && str(plan.status_line) && plan.status_line !== j.headline) c.append(h("p.small.plan-want-line", plan.status_line));
  const days = pg && !f ? obj(pg.spots[0]).days : [];
  if (arr(days).length) c.append(h("div.plan-strip", ...days.slice(0, 6).map((d) => h("div", h("b", dateLabel(d.date).split(" ")[0].replace(",", "")),
    h("span", tempOf(d.high_k) + " / " + tempOf(d.low_k)), h("span.small", dayWet(d))))));
  if (plan.card && !plan.updating) c.append(h("p.small", freshness(pg ? pg.card : plan.card)));
  return c;
}

// ------------------------------------------------------------------ on the page
function alertCard(a, s, two) {
  const t = (x) => shortWhen(x, str(s.tz) || ET);
  const when_ = [Date.parse(a.onset_utc) > Date.now() ? "From " + t(a.onset_utc) : "Now", a.ends_utc ? "until " + t(a.ends_utc) : ""].filter(Boolean).join(" ");
  return h("details.card.fold.alert-card.tone.tone-" + alertTone(a), h("summary", h("div", h("div.alert-t", a.event), h("div.small", [two ? plainPlaces(s.name) : "", when_].filter(Boolean).join(" · "))), icon("chevron", 16)),
    h("div.fold-body", ...str(a.text).split(/\n\s*\n/).filter(Boolean).map((x) => h("p", x.replace(/\s*\n\s*/g, " ").replace(/^\* /, ""))),
      str(a.do) ? h("p", h("b", "The Weather Service says: "), str(a.do).replace(/\s*\n\s*/g, " ")) : null, str(a.by) ? h("p.small", "From " + a.by + ".") : null));
}
function judgeCard(j, plan, known) {
  const c = h("section.card.judge.tone.tone-" + (known && TONE_OF[j.tone] || "blue"), h("p.judge-h.serif", j.headline));
  for (const x of arr(j.points)) c.append(h("p.judge-p", str(x.text)), ...arr(x.figures).map((t) => h("p.small.judge-f", str(t))));
  const chg = changedSince(plan.changed, plan.dots && plan.dots.line_m);
  if (chg) c.append(chg);
  if (known) c.append(h("p.small", (j.by === "editor" ? "Bluebird's judgement, written " : "Worked out from the forecast ") + when(j.written_utc, model.where().tz)));
  return c;
}
function codedDays(days) {
  const spans = new Map();                                         // "from ... to ..." -> what the code made on exactly those days
  for (const [name, part, k] of [["highs", "day", "temperature_k"], ["lows", "night", "temperature_k"], ["daytime rain chances", "day", "pop"]]) {
    const on = arr(days).filter((d) => arr(obj(d[part]).engine).includes(k));
    if (!on.length) continue;
    const a = dateLabel(on[0].date), b = dateLabel(on[on.length - 1].date), span = a === b ? "on " + a : "from " + a + " to " + b;
    spans.set(span, (spans.get(span) || []).concat(name));
  }
  if (!spans.size) return "";
  const and = (xs, sep) => (xs.length < 2 ? xs.join("") : xs.slice(0, -1).join(", ") + sep + xs[xs.length - 1]);
  return "Bluebird's own code made " + and([...spans].map(([span, what]) => "the " + and(what, " and ") + " " + span), ", and ") + ". The rest: ";
}
function dayList(s) {
  const box = h("div.card.day-list", { "data-place": plainPlaces(s.name) });
  for (const d of s.days) {
    const gust = dayMax(d, "gust_ms"), wind = dayMax(d, "wind_ms"), g = isNum(gust) ? gust : wind;
    box.append(h("details.day-row", { "data-day": d.date }, h("summary",
      h("div.dr-d", h("b", dateLabel(d.date)), h("div.small", dayWords(d))),
      h("div.dr-t.tabnum", { "data-say": `high ${tempOf(d.high_k)}, low that night ${tempOf(d.low_k)}` }, h("span", tempOf(d.high_k)), h("span.lo", tempOf(d.low_k))),
      h("div.dr-w.small.tabnum", h("div", dayWet(d)), h("div", isNum(g) ? (g === gust ? "gusts " : "wind ") + round(msToMph(g)) + " mph" : ""))),
      h("div.dr-more", ...[["Day", d.day], ["Night", d.night]].filter(([, x]) => x && str(x.text)).map(([k, x]) => h("p", h("b", k + ". "), x.text)))));
  }
  box.append(h("p.small", "The low is for the night after that day. Tap a day for the full wording. " + codedDays(s.days) + "National Weather Service" + (s.forecast_utc ? ", issued " + when(s.forecast_utc, model.where().tz) : "") + "."));
  return box;
}
function wantParts(plan, daily) {
  const c = h("div.card.plan-want"), trip = plan.type === "trip", dg = snowTrip(plan) ? null : dayGroups(plan);
  if (str(plan.status_line)) c.append(h("p.plan-status", plan.status_line));
  if (!snowTrip(plan)) {
    if (!trip) c.append(...hoursLines(plan));
    if (plan.meter) c.append(meterBar(plan.meter));
    if (dg) c.append(h("p.small", CHANCE_KEY), dg);
  } else if (arr(plan.days).length) {
    const one = oneAnswer(plan.answer), dots = twentyDots(plan.dots), band = startBand(plan.band);
    if (one) c.append(one);
    c.append(h("p.small", "Chance of " + gword(planGroup(plan)) + " each day:"), dayBars(plan, { big: true }));
    if (dots) c.append(...[dots, splitDots(plan)].filter(Boolean));
    if (band) c.append(band);
    if (arr(plan.days).some((d) => Object.values(d).some((x) => x && x.untested))) c.append(h("p.small", "Untested here: the snow line hasn't been checked against this place's history yet."));
  }
  if (daily && str(obj(plan.want).what) === "snow" && isNum(obj(plan.answer).line_m)) c.append(h("p.small", "These are chances of " + inchesOf(plan.answer.line_m) + " in or more; the chances under “Each day” are of any at all."));
  if (str(plan.measured_at)) c.append(h("p.small", "These chances are for " + plainPlaces(plan.measured_at) + ", the nearest station Bluebird checks."));
  const sr = obj(plan.series), ln = plan.card && str(sr.what) !== "share of line" ? chanceLine(arr(sr.points).map((p) => [p.at_utc, p.value ?? null]), plan.card.issued_utc, ET, seriesWords(plan)) : null;
  if (ln) c.append(ln);
  return c.childNodes.length ? c : null;
}
/** "14%", never a bare 0. To the point, not to the nearest 5 as the weather odds are: millions of flights stand behind it. */
const latePct = (p) => (p < 0.01 ? "under 1%" : Math.round(p * 100) + "%");
/** A flight's chance of running late or being cancelled (bb.flightodds), each number saying what it is a chance of, beside what is usual for it. */
function lateCard(plan, x) {
  if (!isNum(obj(x.p).late60)) return h("div.card.late", h("p", "No delay odds for this flight: " + str(x.none) + "."));
  const f = flightParts(plan), end = (role) => plainPlaces(role === "from" ? f.from : f.to), u = obj(x.usual), byFc = x.by === "forecast", c = h("div.card.late");
  c.append(h("div.late-top", h("b.late-n.tabnum", latePct(x.p.late60)), h("div", h("p", "chance of landing an hour or more late, or being cancelled"),
    h("p.small", byFc ? cap(str(x.word)) + ". This flight's usual chance at this time of year is " + latePct(u.late60) + "." : "This is the flight's usual chance at this time of year. " + (str(x.missed) ? cap(str(x.missed)) + "." : "The weather forecast doesn't reach it yet.")))));
  c.append(h("table.late-t.tabnum", h("tr", h("th", "Chance of"), h("th", "This flight"), byFc ? h("th", "Usually") : null), ...[["late30", "Landing 30 minutes late or worse"], ["late60", "Landing an hour late or worse"], ["late120", "Landing 2 hours late or worse"], ["cancel", "Being cancelled or diverted"]]
    .map(([k, t]) => h("tr", h("td", t), h("td", latePct(x.p[k])), byFc ? h("td", latePct(u[k])) : null))), h("p.small", "The three late rows count a cancelled flight as late."));
  if (byFc) {
    const say = arr(x.drivers).map((d) => h("li", h("b", end(d.at) + " around " + (d.at === "from" ? "take-off" : "landing") + ": "), d.say));
    c.append(h("h3.title-m", "What could slow it down"), say.length ? h("ul.late-why", ...say) : h("p", "Nothing in the forecast at either airport that usually slows flights."));
    const m = obj(x.moved), big = [["airline", "the weather at the airline's other airports"], ["from", "the weather at " + end("from")], ["to", "the weather at " + end("to")]].filter(([k]) => m[k] >= 0.02).sort((a, b) => m[b[0]] - m[a[0]])[0];
    if (big) c.append(h("p.small", "What adds most to the chance: " + big[1] + "."));
  }
  if (arr(x.faa).length) c.append(h("h3.title-m", "The FAA says now"), h("ul.late-why", ...x.faa.map((a) => h("li", h("b", (a.airport === x.from ? end("from") : end("to")) + ": "), [a.what, a.why ? "because of " + a.why : "", a.detail].filter(Boolean).join(", ")))), h("p.small", "The chance above doesn't count this yet."));
  else if (x.faa) c.append(h("p.small", "The FAA lists no delays at either airport right now."));
  else if (x.faa_missed) c.append(h("p.small", "The FAA's list of airport delays couldn't be read this hour."));
  if (arr(x.slots).length) c.append(h("h3.title-m", "The same trip at other times that day"), h("table.late-t.tabnum", h("tr", h("th", "Leaving around"), h("th", "An hour late or worse")), ...x.slots.map((s) => h("tr", h("td", ((s.hour + 11) % 12 + 1) + (s.hour < 12 ? " am" : " pm")), h("td", latePct(s.late60))))), h("p.small", "The same airline, at the hours it has flown this route lately. Check that it flies then on your day."));
  const ln = arr(x.trail).length > 2 ? chanceLine(x.trail.map((t) => [t.at_utc, t.late60]), x.at_utc, ET, "chance of landing an hour late or worse") : null;
  if (ln) c.append(ln);
  c.append(h("p.small", "Learned from " + str(obj(x.record).words) + ". It can't see where your plane is, or crew and repair trouble."));
  return c;
}
/** No daily forecast on the page card (abroad, or just added): the town's own from bb.localcast, when the app has it. */
function townDays(plan) { const t = townForecast(plan); return t ? h("div.card", t) : null; }
function planAsk(plan) {
  return h("button.btn.block", { type: "button", onclick: () => openChat({ about: aboutOf("plan-" + plan.id) }) }, "Ask about this " + (plan.type === "flight" ? "flight" : plan.type === "trip" ? "trip" : "plan"));
}
function planQuestionRow(r) {
  const row = requestRow(r), turn = arr(obj(obj(r.reply).chat).turns)[0], said = r.status === "done" ? str(turn && turn.text) || (r.reply ? answerPreview(r.reply) : "") : "";
  const at = row.querySelector(".req-body");
  if (said && at) at.append(h("p.small.req-said", firstSentences(said, 1)));
  return row;
}
VIEWS.plan = (id) => {
  const root = h("div.plan-page", h("a.back", { href: "#plans" }, "‹ Plans")), plan = model.plan(id);
  if (!plan) { root.append(h("h1.title-xl", "Plan"), h("p.empty", "This plan isn't in your plans any more.")); return root; }
  const f = plan.type === "flight" ? flightParts(plan) : null, pg = plan.ended ? null : model.planPage(plan);
  let n = 1;
  const add = (title, ...nodes) => { const got = nodes.flat().filter(Boolean); if (got.length) root.append(sect(n++, title), ...got); };
  root.append(h("div.between.plan-top", h("div", h("div.small", [planKind(plan), f && f.flight, planDay(plan)].filter(Boolean).join(" · ")), h("h1.title-xl", planTitle(plan))), planMenuButton(plan)));
  if (f) root.append(h("div.route",
    h("div", h("div.small", "Departs " + clock(plan.start, ET) + " ET"), f.fromCode ? h("div.code", f.fromCode) : h("div.code.word", f.from || "—"), h("div.small", f.fromCode ? f.from : "")),
    h("div.route-line", h("span.dash"), icon("plane", 18), h("span.dash")),
    h("div.r", h("div.small", "Lands " + clock(plan.end, ET) + " ET"), h("div.code", f.toCode || "—"), h("div.small", f.to))));
  if (plan.ended) {
    const past = pastParts(plan);
    add("How it went", h("div.card.plan.past", ...(past.length ? past : [h("p", str(plan.status_line) || "Over.")])));
  } else {
    // no page card yet (just added or changed): what the plan's own card holds shows, and the rest fills in
    const spots = pg ? pg.spots : [{ alerts: [], days: [], missing: [], notes: [] }];
    if (!pg) root.append(h("div.card", h("p", plan.adding || plan.updating ? str(plan.status_line) : "The forecast for this plan fills in with the next hourly update.")));
    const two = spots.length > 1, unread = spots.some((s) => arr(s.missing).includes("alerts"));
    const asOf = (part) => { const s = spots.find((x) => x[part + "_as_of"]); return s ? when(s[part + "_as_of"], model.where().tz) : ""; };
    const warn = spots.flatMap((s) => s.alerts.map((a) => alertCard(a, s, two)));
    if (warn.length || unread) root.append(h("div.stack.plan-warnings", ...warn, unread ? h("p.small", "Official warnings couldn't be checked this hour" + (asOf("alerts") ? "; these are from " + asOf("alerts") : "") + ".") : null));
    if (pg && pg.judgement) root.append(judgeCard(pg.judgement, plan, spots.some((s) => s.days.length || s.alerts.length)));
    else { const chg = changedSince(plan.changed, plan.dots && plan.dots.line_m); if (chg) root.append(h("div.card", chg)); }
    if (pg && pg.flight) add("Will it run late?", lateCard(plan, pg.flight));
    add("Each day", spots.filter((s) => s.days.length).map((s) => [two ? h("h3.title-m", plainPlaces(s.name)) : null, dayList(s)]).flat(),
      spots.some((s) => s.days.length) || plan.adding || plan.updating ? null : townDays(plan), spots.some((s) => arr(s.missing).includes("forecast")) ? h("p.small", "The daily forecast couldn't be read this hour" + (asOf("days") ? "; this one is from " + asOf("days") : "") + ".") : null,
      spots.filter((s) => s.days.length && str(s.through)).slice(0, 1).map((s) => h("p.small", "The daily forecast stops at " + dateLabel(s.through) + ". Later days fill in as they come within reach.")));
    const charts = plan.adding || plan.updating ? [] : spots.map((s) => ({ s, p: model.hoursAt(s, plan) })).filter((x, i, all) => x.p && Date.parse(plan.start) < Date.parse(x.p.steps[x.p.steps.length - 1][0]) && all.findIndex((y) => y.p && y.p.place === x.p.place) === i);
    if (charts.length) add("Hour by hour", segment("two", [["2d", "Next 2 days"], ["6d", "6 days"]], pic.span, (v) => { pic.span = v; }),
      charts.map(({ s, p }) => { const m = meteogram(p, pic.span), off = isNum(s.lat) && Math.hypot(p.lat - s.lat, p.lon - s.lon) > 0.05;
        return h("div.card.meteo-card", two || off ? h("p.pic-h", p.title + (off ? ", the nearest place with a chart" : "")) : null, chartKey(m), m.node, h("p.small", hoursFrom(p))); }));
    if (plan.want && !plan.adding && !plan.updating) add(plan.want.prefer === "yes" ? "The " + str(plan.want.what) + " you want" : plan.type === "flight" ? "Trouble for the flight" : "Trouble from the weather", wantParts(plan, spots.some((s) => s.days.length)));
    const mine = new Set(planDates(plan)), only = charts.length ? Object.assign({}, charts[0].p, { days: arr(charts[0].p.days).filter((d) => mine.has(d.date)) }) : null;
    const md = only ? modelDay(only) : null;
    if (md) { md.querySelector("h2").remove(); add("What each model says", h("div.card", md)); }
    const col = columnLink({ case: str(plan.case) || str(plan.id), place: str(plan.place) });
    if (col) add("The sky", col);
    const notes = spots.filter((s) => arr(s.notes).length);
    if (notes.length) add("From the forecast office", notes.map((s) => h("div.card.office", two ? h("div.eyebrow", plainPlaces(s.name)) : null, h("ul", ...s.notes.map((t) => h("li", str(t)))), h("p.small", "The local Weather Service office's own notes" + (s.notes_utc ? ", " + when(s.notes_utc, model.where().tz) : "") + "."))));
  }
  const bs = model.planBriefings(plan), qs = model.planQuestions(plan);
  add("Briefings about this " + (f ? "flight" : plan.type === "trip" ? "trip" : "plan"),
    bs.length ? h("div.card.blist", ...bs.slice(0, 12).map((b) => briefRow({ list: [b], title: plainPlaces(cap(b.question)) }))) : null,
    qs.length ? h("div.card.req-box", ...qs.slice(0, 6).map(planQuestionRow)) : null,
    !bs.length && !qs.length ? h("p.serif.i.hint", "None yet. Ask anything about this " + (f ? "flight" : plan.type === "trip" ? "trip" : "plan") + " and the answer is kept here.") : null,
    plan.ended ? null : planAsk(plan));
  if (!plan.ended && (pg || plan.card)) root.append(h("p.small.plan-fresh", freshness(pg ? pg.card : plan.card) + ". Bluebird checks every hour."));
  return root;
};
