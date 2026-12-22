const GROUP_WORD = { snow: "1 in+ snow", snow_major: "4 in+ snow", ice_hi: "ice", wind: "strong wind", rain: "rain", cold: "cold", heat: "heat" };
const gword = (g) => GROUP_WORD[g] || String(g).replace(/_/g, " ");

function svgEl(tag, attrs) { const n = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, String(v)); return n; }
/** A small trend line of 0-1 values over time, drawn at a fixed size; the last point marked. */
function spark(points, tone) {
  const pts = arr(points).filter((p) => isNum(p.value) && isFinite(Date.parse(p.at_utc)));
  if (pts.length < 2) return null;
  const W = 120, H = 32, t0 = Date.parse(pts[0].at_utc), t1 = Date.parse(pts[pts.length - 1].at_utc) || t0 + 1;
  const max = Math.max(0.05, ...pts.map((p) => p.value));
  const xy = pts.map((p) => [4 + (W - 8) * (Date.parse(p.at_utc) - t0) / Math.max(1, t1 - t0), H - 4 - (H - 8) * p.value / max]);
  const s = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "spark", "aria-hidden": "true" });
  s.append(svgEl("path", { d: "M" + xy.map((q) => q[0].toFixed(1) + " " + q[1].toFixed(1)).join(" L"), fill: "none", stroke: `var(--${tone || "blue"})`, "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round" }));
  const last = xy[xy.length - 1];
  s.append(svgEl("circle", { cx: last[0], cy: last[1], r: 3, fill: `var(--${tone || "blue"})` }));
  return s;
}
function wantLine(want) {
  if (!want) return null;
  const w = str(want.what);
  return want.prefer === "no" ? "you want no " + w : "you want " + w;
}
function planWhen(plan) {
  const s = ymdOf(plan.start, ET), e = ymdOf(plan.end, ET);
  if (!s) return "";
  return s === e || !e ? dateLabel(s) : dateLabel(s) + " – " + dateLabel(e);
}
function meterBar(meter) {
  const lvl = { low: 12, watch: 50, high: 88 }[meter.level];
  const box = h("div.meter", { role: "img", "aria-label": str(meter.label) + " Level: " + str(meter.level) + "." },
    h("div.between", h("span.small", plainPlaces(meter.label)), h("span.eyebrow." + ({ low: "green", watch: "amber", high: "red" }[meter.level] || ""), str(meter.level))),
    h("div.meter-bar", lvl == null ? null : h("span.knob", { style: { left: lvl + "%" } })));
  return box;
}
/** Each day's lines for every group a plan watches (flights watch several). */
function dayGroups(plan) {
  const groups = arr(plan.want && plan.want.groups);
  const list = h("div.dgroups");
  for (const d of arr(plan.days)) {
    const gs = (groups.length ? groups : Object.keys(d).filter((k) => k !== "date")).filter((g) => d[g] && isNum(d[g].p));
    if (!gs.length) continue;
    list.append(h("div.dg", h("span.small", dateLabel(d.date)),
      h("div.tags", ...gs.map((g) => h("span.tag." + (pct(d[g].p) >= 20 ? "tone-amber" : "tone-green"), gword(g) + " " + pct(d[g].p) + "%" + (d[g].untested ? " · untested" : ""))))));
  }
  return list.children.length ? list : null;
}
const inchesOf = (m) => { const v = m / 0.0254; return v < 0.1 ? "0" : v < 10 ? v.toFixed(1).replace(/\.0$/, "") : String(Math.round(v)); };
function twentyDots(d) {
  const vals = arr(d && d.dots_m).filter(isNum);
  if (vals.length !== 20 || !isNum(d.line_m)) return null;
  const maxIn = Math.max(2, Math.ceil(Math.max(...vals, d.line_m) / 0.0254));
  const W = 320, H = 78, pad = 14, x = (m) => pad + (m / 0.0254) / maxIn * (W - 2 * pad);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "dots20", role: "img",
    "aria-label": `${d.at_or_above} of 20 futures give ${inchesOf(d.line_m)} in or more over the stay` });
  const used = new Map();     // dots that land on one spot stack, so none hides another
  for (const m of vals) {
    const cx = Math.round(x(m)), key = Math.round(cx / 9), k = used.get(key) || 0; used.set(key, k + 1);
    svg.append(svgEl("circle", { cx, cy: Math.max(6, H - 26 - k * 10), r: 4.2, class: m >= d.line_m - 1e-9 ? "on" : "off" }));
  }
  const lx = x(d.line_m);
  svg.append(svgEl("line", { x1: lx, x2: lx, y1: 4, y2: H - 18, class: "line" }));
  for (let i = 0; i <= maxIn; i += maxIn > 8 ? 2 : 1) {
    const t = svgEl("text", { x: x(i * 0.0254), y: H - 3, class: "tick", "text-anchor": "middle" }); t.textContent = i + (i === maxIn ? " in" : "");
    svg.append(t);
  }
  const fam = { noaa: "American", ecmwf: "European", canada: "Canadian" };
  const names = arr(d.families).map((f) => fam[f] || f);
  return h("figure.dots-fig", svg,
    h("figcaption", h("b", `${d.at_or_above} of 20 futures`), ` give ${inchesOf(d.line_m)} in or more over the whole stay. The middle ones give ${inchesOf(vals[9])} to ${inchesOf(vals[10])} in; as little as ${inchesOf(vals[0])}, as much as ${inchesOf(vals[19])}.`),
    h("p.small.dots-src", "Each dot is one computer-model future" + (names.length ? " (" + names.join(", ").replace(/, ([^,]*)$/, " and $1") + " in equal shares)" : "") + "; the dashed line is your inch."));
}

/** Step 3 C2 (study A1, "times as a band ... the earliest-reasonable start marked"): when snow falls over the stay
 * (bb.dots.band_pooled, the three ensembles in equal shares). Each 3-hour slot is shaded by the share of futures
 * with snow falling; a mark sits at the earliest reasonable start (1 future in 10 has started by then). Times in ET. */
function startBand(d) {
  const b = arr(d && d.band).filter((x) => x && x.start_utc && x.end_utc && isNum(x.share));
  if (!b.length) return null;
  const t0 = Date.parse(b[0].start_utc), t1 = Date.parse(b[b.length - 1].end_utc), span = t1 - t0;
  if (!(span > 0)) return null;
  const at = (iso) => (Date.parse(iso) - t0) / span * 100;
  const bar = h("div.band-bar");
  for (const w of b) if (w.share > 0) bar.append(h("span", { style: { left: at(w.start_utc) + "%", width: (at(w.end_utc) - at(w.start_utc)) + "%", opacity: String(0.15 + 0.85 * Math.min(1, w.share)) } }));
  if (d.earliest_utc) bar.append(h("i.band-mark", { style: { left: at(d.earliest_utc) + "%" }, title: "Earliest reasonable start" }));
  const t = (iso) => shortWhen(iso, ET);
  const share = isNum(d.snow_share) ? Math.round(d.snow_share * 10) : null;
  let say;
  if (!d.earliest_utc) say = "Few futures have any snow falling during the stay.";
  else if (d.likely_utc) say = `Earliest reasonable start ${t(d.earliest_utc)} ET; most futures have snow falling by ${t(d.likely_utc)} ET.`;
  else say = `Earliest reasonable start ${t(d.earliest_utc)} ET. Snow falls at some point in ${share} of 10 futures, so there's no most likely start.`;
  return h("div.band", h("p.band-l", h("b", "When it starts. "), say), bar,
    h("div.band-ticks", h("span", t(b[0].start_utc) + " ET"), h("span", t(b[b.length - 1].end_utc) + " ET")),
    h("p.small.dots-src", "The stronger the blue, the more futures have snow falling then; the orange mark is the earliest reasonable start."));
}

/** Step 3 3.1: the trip's one answer (bb.answers), the same figure the push, the Dashboard and the conversation give:
 * already rounded once by code (`shown`), never re-rounded here. */
function oneAnswer(a) {
  if (!a || !str(a.shown) || !isNum(a.line_m)) return null;
  const one = h("p.plan-one", h("b", a.shown), ` chance of ${inchesOf(a.line_m)} in or more over the whole stay`);
  const t = a.team_earlier;
  if (!t || !str(t.shown) || !t.at_utc || t.shown === a.shown) return one;
  return h("div", one, h("p.small", `The team said ${t.shown} at ${shortWhen(t.at_utc, ET)} ET; this is the newer models' number.`));
}

/** Step 3 C2 (study A1): what changed since yesterday (bb.wants._changed: the record about a day before against the
 * latest). Code gives the numbers; this words them. Under 5 points, 0.1 in or 1 hour counts as no change. */
function changedSince(c, lineM) {
  if (!c || !c.since_utc) return null;
  const lines = [], inch = inchesOf(isNum(lineM) ? lineM : 0.0254);
  const move = (a, b, unit) => b > a ? `up from ${a}${unit} to ${b}${unit}` : `down from ${a}${unit} to ${b}${unit}`;
  const ch = c.chance || c.best_day;
  if (ch && isNum(ch.then) && isNum(ch.now)) {
    const a = pct(ch.then), b = pct(ch.now), what = c.chance ? `Chance of ${inch} in or more over the stay` : "Best day's chance";
    if (Math.abs(b - a) >= 5) lines.push(`${what}: ${move(a, b, "%")}.`);
  }
  if (c.middle_m && isNum(c.middle_m.then) && isNum(c.middle_m.now) && Math.abs(c.middle_m.now - c.middle_m.then) >= 0.1 * 0.0254)
    lines.push(`The middle futures: ${move(inchesOf(c.middle_m.then), inchesOf(c.middle_m.now), " in")}.`.replace(/from (\S+) in to/, "from $1 to"));
  if (c.earliest_utc && c.earliest_utc.then && c.earliest_utc.now) {
    const hrs = Math.round((Date.parse(c.earliest_utc.now) - Date.parse(c.earliest_utc.then)) / 3600e3);
    if (Math.abs(hrs) >= 1) lines.push(`Earliest reasonable start: ${Math.abs(hrs)} hour${Math.abs(hrs) === 1 ? "" : "s"} ${hrs < 0 ? "earlier" : "later"}, now ${shortWhen(c.earliest_utc.now, ET)} ET.`);
  }
  if (!lines.length) lines.push("Little change.");
  return h("div.changed", h("p.small.changed-h", "Since yesterday (" + shortWhen(c.since_utc, ET) + " ET)"),
    ...lines.map((t) => h("p.changed-l", t)));
}

/** The newest briefing about this plan: its case, else one whose question names the plan's place. */
function briefingForPlan(plan) {
  const c = str(plan.case);
  if (c && model.briefing(c)) return model.briefing(c);
  const name = str(planTitle(plan)).replace(/^(Trip|Flight|Drive):\s*/i, "").split(",")[0].trim().toLowerCase();
  return name.length > 2 ? model.briefings().find((b) => b.question.toLowerCase().includes(name)) || null : null;
}
/** Review 2.3 (step 3 C2): every plan can be changed, removed (Undo comes back with the change), asked about, and
 * opened at its latest briefing, from the plan itself. Changes go to the desk the way a typed plan does. */
function openPlanMenu(plan) {
  const t = planTitle(plan), b = briefingForPlan(plan);
  openSheet(t, h("div.menu-list",
    menuRow("Change", "Dates, place or what you want: type it in the conversation", () => {
      closeSheet(); go("team"); setTimeout(() => { const i = $("ask-input"); i.value = "Change my plan " + t + ": "; i.focus(); }, 60); }),
    menuRow("Remove", "Bluebird stops watching it; Undo comes back with the change", () => {
      closeSheet(); sendRequest({ text: "Drop this plan: " + t + " (plan " + str(plan.id) + ")", mode: "known", sentText: "Removing " + t + ". Undo shows here when it's done." }); }),
    menuRow("Ask about this trip", "Opens the conversation" + (b && model.room(b.id) ? " about its latest briefing" : ""), () => {
      closeSheet(); openTeam(b && model.room(b.id) ? b.id : "", ""); setTimeout(() => { const i = $("ask-input"); if (!b || !model.room(b.id)) i.value = "About my plan " + t + ": "; i.focus(); }, 60); }),
    b ? menuRow("Open the latest briefing", dayLabel(b.issued, model.where().tz), null, "#briefing-" + b.id) : null));
}
function planCard(plan) {
  const tone = planTone(plan), kind = plan.type === "flight" ? "Flight" : plan.type === "trip" ? "Trip" : cap(str(plan.type) || "Plan");
  const f = plan.type === "flight" ? flightParts(plan) : null;
  const c = h("article.card.plan", { "data-focus": plan.id },
    h("div.between", h("span.small", [kind, f && f.flight, planWhen(plan)].filter(Boolean).join(" · ")),
      str(plan.status_line) ? h("span.tag.tone-" + tone, plan.status_line) : null),
    h("div.between.plan-top", h("h2.title-l.plan-t", planTitle(plan)),
      h("button.icon-btn.plan-menu", { type: "button", "aria-label": "Plan menu: " + planTitle(plan), onclick: (ev) => { ev.preventDefault(); openPlanMenu(plan); } }, icon("dots", 22))));
  const sub = [plan.type === "trip" ? str(plan.title).replace(/^Trip:\s*/, "").split(",").slice(0, 2).join(",") : "", wantLine(plan.want)].filter(Boolean);
  if (sub.length) c.append(h("p.small.plan-sub", sub.join(" · ")));
  if (f) {
    c.append(h("div.route",
      h("div", h("div.small", "Departs " + dateLabel(ymdOf(plan.start, ET))), f.fromCode ? h("div.code", f.fromCode) : h("div.code.word", f.from || "—"), h("div.small", f.fromCode ? f.from : "")),
      h("div.route-line", h("span.dash"), icon("plane", 18), h("span.dash")),
      h("div.r", h("div.small", "Lands " + clock(plan.end, ET) + " ET"), h("div.code", f.toCode || "—"), h("div.small", f.to))));
    if (plan.meter) c.append(meterBar(plan.meter));
    const dg = dayGroups(plan);
    if (dg) c.append(dg);
  } else if (arr(plan.days).length) {
    const one = oneAnswer(plan.answer);
    if (one) c.append(one);
    c.append(dayBars(plan, { big: true }));
    const dots = twentyDots(plan.dots);
    if (dots) c.append(dots);
    const band = startBand(plan.band);
    if (band) c.append(band);
    const chg = changedSince(plan.changed, plan.dots && plan.dots.line_m);
    if (chg) c.append(chg);
    if (arr(plan.days).some((d) => Object.values(d).some((x) => x && x.untested))) c.append(h("p.small", "Untested here: the snow line hasn't been checked against this place's history yet."));
  }
  const sp = plan.series ? spark(plan.series.points, tone === "rust" ? "rust" : "blue") : null;
  if (sp) c.append(h("div.trend", sp, h("span.small", "Last 7 days: " + str(plan.series.what))));
  if (plan.v === 1 && str(plan.status_line)) c.append(h("p", plan.status_line));
  const col = columnLink({ case: str(plan.case) || str(plan.id), place: str(plan.place) });   // V1: the Column for this plan
  if (col) c.append(col);
  c.append(h("p.small", freshness(plan.card) + (plan.stale ? "" : "")));
  return c;
}
function pastCard(plan) {
  const c = h("article.card.plan.past", { "data-focus": plan.id }, h("div.between", h("span.small", planWhen(plan)), h("span.tag.tone-green", "Ended")),
    h("h3.title-m", planTitle(plan)));
  const days = new Map(arr(plan.days).map((d) => [d.date, d]));
  const rows = h("div.stack", { style: { gap: "6px", marginTop: "8px" } });
  for (const o of arr(plan.outcome)) {
    const d = days.get(o.date), said = d && d[o.group] && isNum(d[o.group].p) ? pct(d[o.group].p) + "%" : "–";
    rows.append(h("div.between", h("span", dateLabel(o.date) + " · " + gword(o.group)), h("span.small", "We said " + said + " · " + (o.happened === true ? "it happened" : o.happened === false ? "it didn't" : "not known yet"))));
  }
  if (rows.children.length) c.append(rows);
  // How it turned out (bb/receipt.py): what we said, when, and what happened, in code's own words
  const rc = plan.receipt && typeof plan.receipt === "object" ? plan.receipt : null;
  if (rc && arr(rc.lines).length) {
    const box = h("div.receipt.stack", { style: { gap: "6px", marginTop: "10px" } }, h("div.eyebrow", str(rc.title) || "How it turned out"));
    for (const l of arr(rc.lines)) if (str(l)) box.append(h("p", str(l)));
    if (rc.complete === false) box.append(h("p.small", "Still waiting on a snow report; this fills in when it arrives."));
    c.append(box);
  }
  return c;
}

function stopSpot(id, name) {
  sendRequest({ text: "Stop watching this place: " + name + " (" + id + ")", mode: "known", quiet: true });
  if (BB_PREVIEW) return;
  toast("Stopped watching " + name + ".", { label: "Undo", run: () => {
    sendRequest({ text: "Watch this place again: " + name + " (" + id + ")", mode: "known", quiet: true });
    toast("Watching " + name + " again.", null, "ok");
  } }, "ok");
}

function spotCard(s) {
  const name = s.name;
  return h("article.card.plan.spot", { "data-focus": s.id },
    h("div.between.plan-top", h("h2.title-l.plan-t", name),
      h("button.btn.small-btn", { type: "button", "aria-label": "Stop watching " + name, onclick: () => stopSpot(s.id, name) }, "Stop watching")),
    h("p", s.why), s.card ? h("p.small", freshness(s.card)) : null);
}

VIEWS.plans = () => {
  const plans = model.plans(), live = plans.filter((p) => !p.ended), past = plans.filter((p) => p.ended);
  const root = h("div.plans");
  root.append(masthead(live.length + " upcoming · " + live.filter((p) => p.want).length + " you care about", clock(nowDate(), model.where().tz)));
  root.append(h("div.between.plans-head", h("h1.title-xl", "Plans")));
  root.append(h("p.serif.i.hint", "To add one, type it in the bar: “Skiing at Example Mountain on Saturday, I want fresh snow.” You'll see it before it's saved."));
  const ns = model.notices().filter((n) => n.kind !== "commit");
  if (ns.length) root.append(h("div.plans-notices", h("div.eyebrow", "From this morning's plans check"), noticeList(ns, model.where().tz)));
  const list = h("div.stack");
  for (const p of live) list.append(planCard(p));
  if (!live.length) list.append(quiet("No plans yet. Tell Bluebird about one and it starts watching the weather for it.", "swift"));
  root.append(list);
  const spots = model.spots();
  root.append(sect(2, "Places you watch"));
  if (spots.length) { const sl = h("div.stack"); for (const s of spots) sl.append(spotCard(s)); root.append(sl); }
  else root.append(h("p.serif.i.hint", "No dates needed: type “watch Aspen” and Bluebird checks its weather every day until you say stop."));
  root.append(sect(3, "Past plans"));
  if (past.length) { const pl = h("div.stack"); for (const p of past) pl.append(pastCard(p)); root.append(pl); }
  else root.append(h("p.serif.i.hint", "When a plan ends it lands here with what we said, what happened, and a grade."));
  const kvl = typeof kvSeasonLine === "function" ? kvSeasonLine() : null;   // step 2 L1 0.4: out of season, one line
  if (kvl) root.append(kvl);
  setTimeout(focusAsked, 0);
  return root;
};

