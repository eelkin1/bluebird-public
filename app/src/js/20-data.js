/* ------------------------------------------------------------------ data layer: one adapter over v1 and v2 cards
 * Views ask `model.*` for what they show; nothing else reads card payloads directly for shared things. Every
 * number on screen comes from a card: the page only rounds by the desk's display rule and converts SI to °F/mph/in.
 * v2 cards (contract v2, level R1) win; until go-live the v1 cards fill any gap (now/<plan>/trip, now/plans/next). */
const WMO = [
  [[0], "clear"], [[1], "mostly clear"], [[2], "partly cloudy"], [[3], "overcast"], [[45, 48], "fog"],
  [[51, 53, 55, 56, 57], "drizzle"], [[61, 63, 65], "rain"], [[66, 67], "freezing rain"], [[71, 73, 75, 77], "snow"],
  [[80, 81, 82], "showers"], [[85, 86], "snow showers"], [[95, 96, 99], "thunderstorms"],
];
const wmoWord = (code) => { for (const [codes, w] of WMO) if (codes.includes(code)) return w; return ""; };
const METAR_COVER = { SKC: "clear", CLR: "clear", NSC: "clear", CAVOK: "clear", FEW: "mostly clear", SCT: "partly cloudy", BKN: "mostly cloudy", OVC: "overcast", VV: "fog" };
const precipKind = (code) => ([71, 73, 75, 77, 85, 86].includes(code) ? "Snow" : [66, 67, 56, 57].includes(code) ? "Ice" : [95, 96, 99].includes(code) ? "Storms" : "Rain");

/** Step 1 F2 1.4: a card is off the screen once it is past its own expiry (hide_after_utc), once every day it is
 * about has passed (payload.last, a local date), or once its writer has moved on without it: more than a day past
 * its own "newer due" time while the same writer family (`family`, e.g. "trips/") has written newer cards since. A
 * writer that stops altogether leaves its cards up, marked old, so nothing vanishes silently. */
const EXPIRED_GRACE_MS = 24 * 3600e3;
function expired(c, now, today, family) {
  const p = obj(c && c.payload);
  if (p.hide_after_utc && Date.parse(p.hide_after_utc) < now) return true;
  if (/^\d{4}-\d{2}-\d{2}$/.test(str(p.last)) && str(p.last) < today) return true;
  const st = Date.parse(c && c.stale_after_utc);
  if (!family || !isFinite(st) || now <= st + EXPIRED_GRACE_MS) return false;
  return cardsUnder(family).some((o) => Date.parse(o.issued_utc) > st);
}

/** Words that are true only on the day they were written. */
const DAYWORD = /\b(today|tonight|tomorrow|yesterday|overnight|this (morning|afternoon|evening))\b/i;
const model = {
  where() {
    const w = here();
    return { place: w.place, tz: w.tz, line: str(w.p.line), source: str(w.p.source), flight: w.p.flight || null,
      next: w.p.next || null, card: w.card, stale: isStale(w.card) };
  },

  weatherNow() {
    const c = card("now/weather/here");
    if (!c || beforeMove(c)) return null;
    const p = obj(c.payload), obs = p.obs && typeof p.obs === "object" ? p.obs : null, m = obj(p.model), cur = obj(m.current);
    const useObs = obs && !obs.old && isNum(obs.temp_c);
    const temp = useObs ? obs.temp_c : cur.temp_c;
    if (!isNum(temp)) return null;
    let sky = "";
    if (useObs && str(obs.cover)) sky = METAR_COVER[String(obs.cover).toUpperCase().slice(0, 3)] || METAR_COVER[String(obs.cover).toUpperCase()] || "";
    if (!sky && isNum(cur.code)) sky = wmoWord(cur.code);
    let rain = null;
    const tz = model.where().tz;
    const nowMs = Date.now();
    for (const hr of arr(m.hours)) {
      if (Date.parse(hr.t_utc) + 3600e3 <= nowMs) continue;   // an hour already over is not "next" (1.4: "Rain 2 pm" at 3:20 pm)
      if (isNum(hr.precip_prob) && hr.precip_prob >= 20 && (!rain || hr.precip_prob > rain.prob)) rain = { prob: hr.precip_prob, at: hr.t_utc, kind: precipKind(hr.code) };
    }
    const gust = useObs && isNum(obs.gust_ms) ? obs.gust_ms : cur.gust_ms;
    return {
      temp: deg(temp), place: str(p.place) || model.where().place, sky,
      source: str(m.source) || "Open-Meteo",
      from: useObs ? `${str(obs.name) || str(obs.station)} reading, ${isNum(obs.age_min) ? obs.age_min + " min old" : "latest"}` : "model estimate (the nearest station is old or missing)",
      modelOnly: !useObs, feels: isNum(cur.feels_c) ? deg(cur.feels_c) : null, wind: isNum(cur.wind_ms) ? mph(cur.wind_ms) : null,
      gust: isNum(gust) && msToMph(gust) >= 20 ? mph(gust) : null,
      next: rain ? { text: `${rain.kind} ${clock(rain.at, tz).replace(":00", "")} ${round(rain.prob)}%`, kind: rain.kind } : null,
      hours: arr(m.hours).map((x) => ({ at: x.t_utc, temp: isNum(x.temp_c) ? round(cToF(x.temp_c)) : null, prob: isNum(x.precip_prob) ? round(x.precip_prob) : null })),
      card: c, stale: isStale(c),
    };
  },

  /** The Dashboard's top: the editor's (or code's) headline and highlights. */
  top() {
    const c = card("now/dashboard/top");
    if (c) {
      const p = obj(c.payload);
      // The Editor sleeps from midnight to 6: words like "today" written yesterday are about the wrong day (app/widget/widget.js has the same rule)
      const tz = model.where().tz, updated = str(p.updated_utc) || c.issued_utc, past = !!Date.parse(updated) && ymdIn(tz, Date.parse(updated)) < ymdIn(tz);
      const kept = (x) => !past || !DAYWORD.test(x), first = kept(str(p.headline)) ? null : model.watch().find((x) => (x.level === "heads_up" || x.level === "watching") && x.title);
      const headline = kept(str(p.headline)) ? str(p.headline) : first ? first.title : "Nothing on watch. Today's read comes in the morning.";
      return { headline, spans: headline === str(p.headline) ? arr(p.headline_spans).filter((s) => s && typeof s.t === "string") : [],
        tone: ["calm", "heads_up", "alert"].includes(p.tone) ? p.tone : "calm",
        items: arr(p.highlights).map((x) => ({ text: str(x.text), figures: arr(x.figures).map((f) => str(f && f.text)).filter(Boolean),
          link: x.link && typeof x.link === "object" ? x.link : null })).filter((x) => x.text && kept(x.text)),
        written: arr(p.highlights).length > 0, foot: kept(str(p.foot)) ? str(p.foot) : "", by: str(p.by), updated: str(p.updated_utc) || c.issued_utc, card: c, stale: isStale(c) };
    }
    // v1: the Standing Watch summary is the closest thing to a headline
    const s = card("now/watch/summary");
    if (!s) return null;
    const p = obj(s.payload);
    return { headline: str(p.title), spans: [], tone: "calm", items: [], foot: str(p.why), by: "code", updated: s.issued_utc, card: s, stale: isStale(s) };
  },

  /** Standing Watch cases and other Now-tab cards worth a line on the Dashboard's "On watch". */
  watch() {
    const now = Date.now(), today = ymdIn(model.where().tz);
    // miss cards are now/miss/<slug> (bb/misses.py); the old now/miss-... shape is kept for any card still out there
    return cardsUnder("now/").filter((c) => /^now\/(sw-[^/]+|wn3-[^/]+|miss-[^/]+)\/watch$|^now\/miss-[^/]+\/[^/]+$|^now\/miss\/[^/]+$/.test(c.card_id))
      .filter((c) => !expired(c, now, today, "now/"))
      .map((c) => { const p = obj(c.payload); return { id: c.card_id, title: str(p.title) || str(p.verdict), why: str(p.why), level: str(p.level), kind: str(p.kind),
        // the watch card's own text states the whole percent (bb/watchcards.py), so the big figure matches it
        pct: pct(p.probability), of: str(p.probability_of), updated: str(p.updated), pic: p.picture && typeof p.picture === "object" ? p.picture : null, card: c, stale: isStale(c) }; })
      .sort((a, b) => ({ heads_up: 0, watching: 1, shown: 2, closed: 3 }[a.level] ?? 2) - ({ heads_up: 0, watching: 1, shown: 2, closed: 3 }[b.level] ?? 2));
  },

  homeSnow() {
    const now = Date.now(), today = ymdIn(model.where().tz);
    const mine = "now/home-" + str(here().p.screen) + "/watch", first = (x) => (x.card_id === mine ? 0 : 1);
    const c = cardsUnder("now/").filter((x) => /^now\/home-[^/]+\/watch$/.test(x.card_id) && !expired(x, now, today, "now/"))
      .sort((a, b) => first(a) - first(b) || str(b.issued_utc).localeCompare(str(a.issued_utc)))[0];
    if (!c) return null;
    const p = obj(c.payload);
    return { id: c.card_id, place: c.card_id.split("/")[1].replace(/^home-/, ""), title: str(p.title), why: str(p.why), updated: str(p.updated) || c.issued_utc, card: c, stale: isStale(c) };
  },

  spots() {
    const now = Date.now(), today = ymdIn(model.where().tz);
    const taps = placeTaps(), out = [];
    for (const c of cardsUnder("now/").filter((x) => /^now\/place-[^/]+\/watch$/.test(x.card_id) && !expired(x, now, today, "now/") && str(obj(x.payload).level) !== "closed")) {
      const p = obj(c.payload), id = c.card_id.split("/")[1], name = str(p.title).replace(/^Snow in /, "").replace(/, day by day$/, "");
      const t = taps.find((x) => x.id === id || (!x.id && sameTown(x.name, name)));
      if (t && t.stop && (t.open || (t.id && Date.parse(c.issued_utc) < Date.parse(t.at) + 20 * 60e3))) continue;
      out.push({ id, name, card: c, title: str(p.title), why: str(p.why), updated: str(p.updated), stale: isStale(c) });
    }
    // Undo: the town is back on the list at once; its card follows with the desk's reply, or at the latest with the next hourly run
    const seen = new Set(out.map((x) => x.id));
    for (const t of taps) {
      if (!t.id || seen.has(t.id)) continue;
      seen.add(t.id);
      if (!t.stop && now < Date.parse(t.at) + 90 * 60e3) out.push({ id: t.id, name: t.name, card: null, title: t.name, why: "Watching it again. Its numbers are on their way.", updated: "", stale: false });
    }
    return out
      .sort((a, b) => a.title.localeCompare(b.title));
  },

  /** Plans: trips/<plan>/plan (v2); before go-live, v1 now/<plan>/trip lines fill plans with no v2 card. */
  asks() {
    const c = card("now/plans/asks"), taps = planTaps();
    if (!c) return [];
    return arr(obj(c.payload).asks).filter((a) => a && str(a.plan_id) && Date.parse(a.end) > Date.now() && !["yes", "no", "remove"].includes((planTap(taps, c, a.plan_id) || {}).say));
  },
  plans() {
    const out = [], now = Date.now(), today = ymdIn(model.where().tz);
    const ac = card("now/plans/asks"), taps = planTaps(), hidden = new Set(arr(obj(ac && ac.payload).hidden));
    for (const c of cardsUnder("trips/")) {
      if (!/^trips\/[^/]+\/plan$/.test(c.card_id)) continue;
      if (expired(c, now, today, "trips/")) continue;   // a cancelled plan's card is no longer rewritten (D12)
      const p = obj(c.payload), pid = str(p.plan_id) || c.card_id.split("/")[1], t = planTap(taps, ac, pid);
      const old = t && (t.open || str(c.issued_utc) < t.at);
      if (t ? ["no", "ask", "remove"].includes(t.say) || (t.say === "yes" && old) : hidden.has(pid)) continue;
      if (t && t.say === "change" && (old || p.start !== t.start || p.end !== t.end)) { out.push(editedPlan(p, pid, t, c)); continue; }
      out.push(Object.assign({}, p, { id: str(p.plan_id) || c.card_id.split("/")[1], card: c, stale: isStale(c), v: 2 }));
    }
    const have = new Set(out.map((p) => p.id));
    for (const t of taps.values()) {
      if (have.has(t.id) || !["yes", "restore"].includes((planTap(taps, ac, t.id) || {}).say) || (/^p-/.test(t.id) && !t.open)) continue;
      const a = arr(obj(ac && ac.payload).asks).find((x) => x && x.plan_id === t.id) || {};
      have.add(t.id);
      out.push({ id: t.id, plan_id: t.id, type: str(a.type) || t.type || "plan", title: t.title, start: a.start || t.start, end: a.end || t.end, status_line: t.say === "restore" ? "Back in your plans" : "Added. Its weather is on the way",
        want: null, meter: null, days: [], series: null, ended: false, outcome: [], card: null, adding: true, stale: false, v: 2 });
    }
    for (const c of cardsUnder("now/")) {
      const m = /^now\/([^/]+)\/trip$/.exec(c.card_id);
      if (!m || have.has(m[1])) continue;
      const p = obj(c.payload);
      out.push({ id: m[1], plan_id: m[1], type: "trip", title: str(p.title), status_line: str(p.why), want: null, meter: null, days: [],
        series: null, ended: false, outcome: [], card: c, stale: isStale(c), v: 1 });
    }
    return out.sort((a, b) => str(a.start).localeCompare(str(b.start)));
  },

  /** Briefings, newest first, with what is still being worked on. */
  briefings() {
    const now = Date.now(), subjects = obj(payload("ops/briefings/subjects").subjects);
    const list = cardsUnder("briefings/").filter((c) => /^briefings\/[^/]+\/latest$/.test(c.card_id)).map((c) => {
      const p = obj(c.payload);
      const ev = arr(p.events).filter((e) => e && typeof e === "object");
      const lead = ev.find((e) => isNum(e.display_pct)) || ev[0] || null;
      return { id: str(p.case) || c.card_id.split("/")[1], question: str(p.question), bottom: str(p.bottom_line), md: str(p.briefing_md),
        subject: [p.subject, subjects[str(p.case)]].find((x) => x && str(x.id) && str(x.title)) || null,
        events: ev, lead, status: str(p.status), label: str(p.label), run: str(p.run_id), tier: str(p.tier), retry: p.retry || null,
        fallback: str(p.fallback_source), late: str(p.status) === "team_meeting" && Date.parse(p.late_after_utc) < now, follows: p.follows || null, design: arr(obj(p.design).parts).length ? p.design : null, issued: c.issued_utc, card: c, stale: false };
    });
    return list.sort((a, b) => str(b.issued).localeCompare(str(a.issued)));
  },
  /** The briefings by subject (bb.subjects): [{key, title, list}], the newest subject and the newest briefing first. One
   * with no subject joins the briefing it follows up, else it stands alone under its question. */
  briefingSubjects() {
    const all = model.briefings(), by = new Map(all.map((b) => [b.id, b])), out = new Map();
    const of = (b, seen) => { const f = b.follows && by.get(str(b.follows.case)); return b.subject || !f || seen.includes(b.id) ? b : of(f, seen.concat(b.id)); };
    for (const b of all) {
      const r = of(b, []), key = r.subject ? r.subject.id : r.id;
      if (!out.has(key)) out.set(key, { key, title: r.subject ? r.subject.title : "", list: [] });
      out.get(key).list.push(b);
    }
    return [...out.values()];
  },
  briefing(id) { return model.briefings().find((b) => b.id === id) || null; },
  /** The desk room for a case: the newest desk/<case>/<run> card. */
  room(caseId) {
    const rooms = cardsUnder("desk/" + caseId + "/").map((c) => c).sort((a, b) => str(b.issued_utc).localeCompare(str(a.issued_utc)));
    return rooms.length ? Object.assign({ card: rooms[0] }, obj(rooms[0].payload)) : null;
  },
  /** Things in flight: briefings being worked on (ops/schedule/next) and the next scheduled one. */
  schedule() {
    const p = payload("ops/schedule/next");
    const c = card("ops/schedule/next");
    const done = (x) => { const b = card("briefings/" + str(x.case) + "/latest"), since = str(x.since_utc) || str(c && c.issued_utc);
      return !!(b && obj(b.payload).status !== "team_meeting" && since && str(b.issued_utc) >= since); };
    return { next: arr(p.next).filter((x) => x && x.at_utc), working: arr(p.in_progress).filter((x) => x && !done(x)), card: c };
  },

  /** K-ville: tonight, the week, the ladder's newest update, the track record. */
  kville() {
    const nights = [];
    for (let i = 1; i <= 7; i++) { const c = card("kville/grace/night" + i); if (c) nights.push(Object.assign({ card: c, stale: isStale(c), i }, obj(c.payload))); }
    const lad = card("kville/ladder/tonight"), lp = obj(lad && lad.payload);
    const tonight = nights[0] || null;
    const ladder = lad && tonight && lp.night && lp.night === (tonight.night_date || tonight.night) ? Object.assign({ card: lad, stale: isStale(lad) }, lp) : null;
    const t = card("kville/track/record");
    return { tonight, nights, ladder, track: t ? Object.assign({ card: t }, obj(t.payload)) : null };
  },

  /** The last 48 hours of activity (now/digest/latest); what is new in it is `inbox` (25-seen.js). */
  digest() {
    const items = arr(payload("now/digest/latest").items).filter((x) => x && x.at_utc);
    return { items };
  },

  /** Desk status rows for the Dashboard and the desktop rail: each run's last time, green/amber/red. */
  deskRows() {
    const rows = [];
    const tz = model.where().tz;
    const add = (label, c, okWhen) => {
      if (!c) return rows.push({ label, at: "not yet", state: "none" });
      const late = isStale(c), ok = okWhen ? okWhen(obj(c.payload)) : true;
      rows.push({ label, at: shortWhen(c.issued_utc, tz), state: !ok ? "red" : late ? "amber" : "green", card: c });
    };
    add("Morning check", card("ops/heartbeat/hb-" + ymdIn(ET).replace(/-/g, "")) || latestUnder("ops/heartbeat/hb-"), (p) => p.status === "ok");
    add("Hourly refresh", card("now/weather/here") || card("now/watch/summary"));
    add("K-ville update", card("kville/grace/night1"), (p) => p.status !== "failed");
    add("Last push", card("now/heartbeat/pushed"), (p) => p.status === "ok");
    add("WeatherNext", card("ops/wn3/status"), (p) => p.status === "ok");
    return rows;
  },
  reliability() { return str(payload("ops/reliability/week").line); },
  usage() { return str(payload("scorecard/usage/week").line); },
  /** Request replies (replies/<id>/reply), newest first. */
  replies() {
    return cardsUnder("replies/").map((c) => Object.assign({ card: c }, obj(c.payload)))
      .sort((a, b) => str(b.received_utc || b.card.issued_utc).localeCompare(str(a.received_utc || a.card.issued_utc)));
  },
  knows(group) { return arr(payload("knows/" + group + "/list").items); },
  minuteStrip() {
    const c = card("now/minute/here");
    if (!c || isStale(c) || beforeMove(c)) return null;
    const p = obj(c.payload), t0 = Date.parse(p.at_utc);
    const bars = arr(p.minutes).filter((x) => Array.isArray(x) && isNum(x[0]) && isNum(x[1])).map((x) => ({ at: t0 + x[0] * 6e4, p: x[1] }))
      .filter((x) => x.at >= Date.now() - 6e4);
    return bars.length < 10 ? null : { place: str(p.place), line: str(p.line), kind: str(p.kind), at: str(p.at_utc), bars, card: c };
  },
  /** ops/data/status (bb.datastatus, hourly): each model's newest run held vs newest published; desk last ran. */
  dataStatus() {
    const c = card("ops/data/status");
    if (!c) return null;
    const p = obj(c.payload);
    return { all: !!p.all_current, line: str(p.line), groups: arr(p.groups), models: arr(p.models), refresh: str(p.refresh_utc),
      desk: p.desk && typeof p.desk === "object" ? p.desk : null, briefing: p.briefing && typeof p.briefing === "object" ? p.briefing : null, checked: str(p.checked_utc), stale: isStale(c), card: c };
  },
  notices() {
    const out = [], fresh = (c, days) => c && Date.now() - Date.parse(str(c.issued_utc)) < days * 864e5;
    const s = card("now/plans/suspect");
    if (fresh(s, 3)) out.push({ tone: "red", title: str(s.payload.title), why: str(s.payload.why), at: s.issued_utc, kind: "suspect" });
    for (const c of cardsUnder("ops/commit/")) if (fresh(c, 3)) out.push({ tone: "amber", title: str(c.payload.title), why: str(c.payload.why), at: c.issued_utc, kind: "commit" });
    const pn = card("now/plans/next");
    if (fresh(pn, 2)) {
      const p = obj(pn.payload), lines = str(p.why).split("\n").map((l) => l.trim()).filter(Boolean);
      if (str(p.title) === "Plans not refreshed") out.push({ tone: "amber", title: "Plans not refreshed", why: lines[0] || "", at: pn.issued_utc, kind: "plans" });
      for (const l of lines) {
        const m = /^(Plan removed \(gone from your calendar\)|Check your dates):\s*(.*)$/.exec(l);
        if (m) out.push({ tone: "amber", title: m[1], why: m[2], at: pn.issued_utc, kind: "plans" });
        else if (/more new plans wait for tomorrow/.test(l)) out.push({ tone: "blue", title: "More new plans tomorrow", why: l, at: pn.issued_utc, kind: "plans" });
      }
    }
    return out;
  },
  pack() { const p = payload("context/pack/core"); return str(p.text) ? p : null; },
};
function planTap(taps, asksCard, id) {
  const t = taps.get(id);
  return t && (t.open || !asksCard || Date.parse(asksCard.issued_utc) < Date.parse(t.at) + 20 * 60e3) ? t : null;
}
function editedPlan(p, pid, t, c) {
  const title = t.full ? t.title : str(p.title).replace(/,\s*(Mon|Tue|Wed|Thu|Fri|Sat|Sun) \d.*$/, "") + ", " + planSpan(t.start, t.end);
  return Object.assign({}, p, { id: pid, type: t.type || p.type, title, start: t.start, end: t.end, status_line: "Changed. Its weather is on the way", meter: null, days: [], hours: null,
    dots: null, band: null, changed: null, answer: null, series: null, ended: false, card: c, updating: true, stale: false, v: 2 });
}
function planSpan(start, end) {
  const s = ymdOf(start, ET), e = ymdOf(end, ET), t = (x) => clock(x, ET).replace(":00", ""), a = t(start), z = t(end);
  const day = (d) => dateLabel(d).replace(",", "");
  return s === e ? `${day(s)} ${a.slice(-2) === z.slice(-2) ? a.slice(0, -3) : a}-${z} ET` : `${day(s)} ${a} to ${day(e)} ET`;
}
function latestUnder(prefix) { return cardsUnder(prefix).sort((a, b) => str(b.issued_utc).localeCompare(str(a.issued_utc)))[0] || null; }
/** Today's date "YYYY-MM-DD" in a zone. */
function ymdIn(tz, at) {
  const p = {};
  for (const x of new Intl.DateTimeFormat("en-US", { timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(at ? new Date(at) : nowDate())) p[x.type] = x.value;
  return `${p.year}-${p.month}-${p.day}`;
}
/** "Updated 6:27 pm" plus " · old" when the card is past its stale time. */
function freshness(c, word, tz) {
  if (!c) return "";
  return (word || "Updated") + " " + when(c.issued_utc, tz || model.where().tz) + (isStale(c) ? " · old, a newer run is due" : "");
}

// for the render tests and debugging in the console; nothing in the page reads it
globalThis.BluebirdPage = { model, state, get views() { return VIEWS; }, units: { cToF, kToF, msToMph, mmToIn, pct }, skyNow, sunTimes, clock, when };
