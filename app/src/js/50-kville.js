/* ------------------------------------------------------------------ K-ville tab
 * Tonight's number first (kville/grace/night1, code's words), the evening ladder's newest update, the grace tap,
 * the week, the track record. Rare controls live in the Controls sheet. Every tap below builds exactly the same
 * document as the v1 page (level 2.5 code, ported; app/tests/taps.test.js compares both pages' writes). */
const byId = (id) => card(id);

// ---- constants checked against config by bb/tests (test_nowtab, test_heartbeat_page, test_appstate, test_prefs)
const CATCHUP = { from: "07:12", until: "18:00", firstNight: "2027-01-10", lastNight: "2027-02-06" };
const CONTROLS = { pauseHours: 24, stripDays: 7, stripStartHour: 6, tentingDefault: true };
const SURVEY = {"version": 1, "act_at": {"options": [0.1, 0.25, 0.5, 0.75], "questions": {"drive": "Would you move a drive at this chance of snowy or icy roads on the route?", "flight": "Would you rebook a flight at this chance of a weather delay of 2 hours or more, or a cancellation?", "train": "Would you change a train trip at this chance of a weather disruption?", "outdoor_event": "Would you move or skip an outdoor event at this chance of rain or thunder during it?", "trip": "Would you change a trip at this chance of a significant storm at the destination?"}}, "swap_margin": {"options": [10, 20, 30], "question": "Would you swap K-ville nights for a night with this many points better odds of grace?"}, "home_by": {"options": ["00:00", "01:00", "02:00", "03:00"], "question": "If grace is called by this time, you go home. Which time?"}};
const SHIFT_NEXT = { off: "day", day: "night", night: "off" };
const SHIFT_LABEL = { off: "Off", day: "Day", night: "Night" };

// ---- v1 helpers, unchanged
function etParts(ms) {
  const f = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23", weekday: "short" });
  const o = {}; for (const p of f.formatToParts(new Date(ms))) o[p.type] = p.value;
  return o;
}
const et = (isoStr, withDay) => {
  const d = new Date(isoStr);
  if (isNaN(d)) return "?";
  const opts = { timeZone: "America/New_York", hour: "numeric", minute: "2-digit" };
  if (withDay) Object.assign(opts, { weekday: "short" });
  return d.toLocaleString("en-US", opts).replace(" AM", " am").replace(" PM", " pm");
};
/** Step 1 F2 1.4: night 1's card is for a night that has already passed (after noon the next day, before the
 * evening run writes the new one): say "Last night", never "Tonight". */
function kvPast(t) { return !!(t && str(t.night_date) && str(t.night_date) < ymd(nightOf(nowDate()))); }
function nightOf(d) {
  // the evening date in Durham (ET): before noon belongs to the previous evening
  const p = etParts(d.getTime());
  const base = new Date(Date.UTC(+p.year, +p.month - 1, +p.day));
  if (Number(p.hour) < 12) base.setUTCDate(base.getUTCDate() - 1);
  return base;
}
const ymd = (u) => u.toISOString().slice(0, 10);
function readingTime(hhmm, now) {
  const [h2, m] = hhmm.split(":").map(Number);
  const d = new Date(now); d.setHours(h2, m, 0, 0);
  if (d.getTime() > now.getTime() + 60000) d.setDate(d.getDate() - 1);
  return d;
}
const hhmm = (d) => String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
const newId = (kind, tapped) => kind + "-" + tapped.replace(/[-:TZ]/g, "").toLowerCase() + "-" + Math.random().toString(36).slice(2, 6);
const latest = (kind) => state.taps.filter((t) => t.kind === kind)
  .sort((a, b) => (str(a.tapped_utc) + str(a.tap_id)).localeCompare(str(b.tapped_utc) + str(b.tap_id))).pop();
function tentingNow() { const t = latest("tenting_season"); return t ? !!t.value : CONTROLS.tentingDefault; }
function pausedUntil() {
  const t = latest("pause_pushes");
  if (!t || !t.value) return null;
  const until = Date.parse(t.tapped_utc) + CONTROLS.pauseHours * 3600000;
  return until > Date.now() ? until : null;
}
function stripDays() {
  const p = etParts(Date.now()), out = [];
  const base = new Date(Date.UTC(+p.year, +p.month - 1, +p.day));
  if (Number(p.hour) < CONTROLS.stripStartHour) base.setUTCDate(base.getUTCDate() - 1);  // still last night
  for (let i = 0; i < CONTROLS.stripDays; i++) { const d = new Date(base); d.setUTCDate(d.getUTCDate() + i); out.push(d); }
  return out;
}
function shiftOf(day) {
  const t = state.taps.filter((x) => x.kind === "shift" && x.day === day)
    .sort((a, b) => (str(a.tapped_utc) + str(a.tap_id)).localeCompare(str(b.tapped_utc) + str(b.tap_id))).pop();
  return t ? t.shift : "off";
}
const acked = (t) => { const ack = byId("ops/taps/ack"); return !!(t && ack && ack.payload && Array.isArray(ack.payload.tap_ids) && ack.payload.tap_ids.includes(t.tap_id)); };

/** Write one tap; the message stays with its status line across redraws. */
async function saveTap(db, doc, status, msg) {
  const id = status && status.id;
  try {
    await db.collection("taps").doc(doc.tap_id).set(doc);
    if (id) state.msgs[id] = msg; if (status) status.textContent = msg;
    return true;
  } catch (e) {
    const t = "Not saved (" + (e && e.code ? e.code : "error") + "). Try again.";
    if (id) state.msgs[id] = t; if (status) status.textContent = t;
    return false;
  }
}
state.msgs = {};
state.graceOpen = false;

// ---- morning catch-up (section 19 "Outcomes"): in season, from 07:12 ET, if last night has no grace tap
function catchupNight() {
  const p = etParts(Date.now()), hm = p.hour + ":" + p.minute;
  if (hm < CATCHUP.from || hm >= CATCHUP.until) return null;
  const d = new Date(Date.UTC(+p.year, +p.month - 1, +p.day)); d.setUTCDate(d.getUTCDate() - 1);
  const night = ymd(d);
  if (night < CATCHUP.firstNight || night > CATCHUP.lastNight || !tentingNow()) return null;
  const answered = state.taps.some((t) => (t.kind === "grace" || t.kind === "unknown") &&
    (Array.isArray(t.nights) ? t.nights.includes(night) : ymd(nightOf(new Date(t.tapped_utc))) === night));
  return answered ? null : night;
}
function renderCatchup(box) {
  const night = catchupNight();
  if (!night) return;
  const c = h("article.card.tone.tone-blue.catchup", { id: "catchup" },
    h("div.eyebrow", "Last night · " + dateLabel(night)),
    h("h3.title-m", "Was grace called?"),
    h("p.small", "Your tap is the only record Bluebird gets."));
  const t = h("input", { type: "time", id: "catchup-time" });
  c.append(h("div.row-f", h("label", "Posted at (if grace)", t)));
  const ch = h("div.choices");
  for (const [id, txt] of [["catchup-grace", "Grace"], ["catchup-no", "No grace"], ["catchup-unknown", "Don't know"]])
    ch.append(h("button.choice", { type: "button", id, "data-night": night }, txt));
  c.append(ch, h("span.small", { id: "catchup-status", "data-msg": "" }));
  box.append(c);
}
async function catchupTap(b) {
  if (!state.db) return;
  const status = $("catchup-status");
  const night = b.dataset.night, now = new Date(), tapped_utc = iso(now);
  let doc;
  if (b.id === "catchup-grace") {
    const v = $("catchup-time").value;
    if (!v) { status.textContent = "Enter roughly when it was posted, then tap Grace."; return; }
    // the posted time belongs to that night: evening times on its date, early-morning times on the next
    const [hh, m] = v.split(":").map(Number);
    const local = new Date(night + "T00:00:00"); local.setHours(hh, m, 0, 0);
    if (hh < 12) local.setDate(local.getDate() + 1);
    const called = local > now ? now : local;
    doc = { tap_id: newId("grace", tapped_utc), kind: "grace", value: true, tapped_utc: tapped_utc, called_utc: iso(called), nights: [night] };
  } else if (b.id === "catchup-no") {
    doc = { tap_id: newId("grace", tapped_utc), kind: "grace", value: false, tapped_utc: tapped_utc, nights: [night] };
  } else {
    doc = { tap_id: newId("unknown", tapped_utc), kind: "unknown", value: true, tapped_utc: tapped_utc, nights: [night] };
  }
  b.disabled = true;
  await saveTap(state.db, doc, status, "Saved.");
  b.disabled = false;
}

// ---- the preference survey (Plan E14): shown until one of this version is saved
const survey = { answers: { act_at: {} } };
const pctLabel = (p) => Math.round(p * 100) + "%";   // step 2 L1 0.4: percentages, not "1 in X"
const timeLabel = (t) => ({ "00:00": "midnight", "01:00": "1 am", "02:00": "2 am", "03:00": "3 am" })[t] || t;
function surveyDone() { return state.taps.some((t) => t.kind === "survey" && t.survey_version === SURVEY.version); }
function surveyComplete() {
  const a = survey.answers;
  return Object.keys(SURVEY.act_at.questions).every((k) => a.act_at[k] != null) && a.swap_margin != null && a.home_by != null;
}
function surveyQuestion(text, key, sub, options, label) {
  const ch = h("div.choices");
  for (const o of options) {
    const cur = sub ? survey.answers[key][sub] : survey.answers[key];
    ch.append(h("button.choice", { type: "button", "aria-pressed": String(cur === o), "data-survey": JSON.stringify([key, sub, o]) }, label(o)));
  }
  return h("div.stack", { style: { gap: "6px" } }, h("span", text), ch);
}
function renderSurvey(box, force) {
  // force: Settings' "Change alert levels" (step 2 L1 2.5a) shows the questions again after a save
  if ((surveyDone() && !force) || !state.ready) return;
  const c = h("article.card.reading", { id: "survey" }, h("h3.title-m", "When should Bluebird tell you to act?"),
    h("p.small", "Pick the lowest chance at which you would act. Answers set your thresholds; you can change them later by typing it."));
  for (const [k, text] of Object.entries(SURVEY.act_at.questions)) c.append(surveyQuestion(text, "act_at", k, SURVEY.act_at.options, pctLabel));
  c.append(surveyQuestion(SURVEY.swap_margin.question, "swap_margin", null, SURVEY.swap_margin.options, (o) => o + " points"));
  c.append(surveyQuestion(SURVEY.home_by.question, "home_by", null, SURVEY.home_by.options, timeLabel));
  c.append(h("button.btn.primary", { type: "button", id: "survey-save", disabled: !surveyComplete() }, "Save my answers"),
    h("span.small", { id: "survey-status", "data-msg": "" }, surveyComplete() ? "" : "Answer every question to save."));
  box.append(c);
}
async function surveyClick(b) {
  if (b.dataset.survey) {
    const [key, sub, o] = JSON.parse(b.dataset.survey);
    if (sub) survey.answers[key][sub] = o; else survey.answers[key] = o;
    render(false);
    return;
  }
  if (b.id === "survey-save" && state.db && surveyComplete()) {
    const tapped_utc = iso(new Date());
    b.disabled = true;
    await saveTap(state.db, { tap_id: newId("survey", tapped_utc), kind: "survey", value: true, tapped_utc: tapped_utc,
      answers: survey.answers, survey_version: SURVEY.version }, $("survey-status"), "Saved.");
    b.disabled = false;
  }
}

// ---- grace tap (addendum 3.5-3.6, JC-23)
function renderGrace() {
  if (!$("grace-now")) return;
  const tonight = ymd(nightOf(new Date()));
  const mine = state.taps.filter((t) => (t.kind === "grace" || t.kind === "not_yet"))
    .sort((a, b) => str(b.tapped_utc).localeCompare(str(a.tapped_utc)));
  const g = mine.find((t) => t.kind === "grace" && (Array.isArray(t.nights) ? t.nights.includes(tonight) : ymd(nightOf(new Date(t.tapped_utc))) === tonight));
  const n = mine.find((t) => t.kind === "not_yet" && ymd(nightOf(new Date(t.tapped_utc))) === tonight);
  let line = "";
  if (g && g.value) line = "Grace tapped at " + et(g.called_utc || g.tapped_utc) + (g.until_utc ? " (until " + et(g.until_utc, true) + ")" : "");
  else if (g) line = "No grace tapped at " + et(g.tapped_utc);
  else if (n) line = "Nothing announced as of " + et(n.tapped_utc);
  const ack = byId("ops/taps/ack"), shown = g || n;
  if (line && shown) line += acked(shown) ? " · filed by a run at " + et(ack.issued_utc, true) : " · saved, not yet filed";
  $("grace-now").textContent = line;
  $("grace-details").hidden = !state.graceOpen;
  $("grace-yes").setAttribute("aria-pressed", String(state.graceOpen));
  $("grace-yes").setAttribute("aria-expanded", String(state.graceOpen));
  for (const id of ["grace-yes", "grace-no", "grace-notyet", "grace-save"]) $(id).disabled = !state.db;
}
function graceTimes(now) {
  const called = $("grace-called").value ? readingTime($("grace-called").value, now) : now;
  let until = null;
  if ($("grace-until").value) {
    const [hh, m] = $("grace-until").value.split(":").map(Number);
    until = new Date(called); until.setHours(hh, m, 0, 0);
    while (until <= called) until.setDate(until.getDate() + 1);
  }
  return { called, until };
}
async function graceClick(b) {
  const db = state.db;
  if (!db) return;
  if (b.id === "grace-yes") {
    state.graceOpen = !state.graceOpen;
    renderGrace();
    if (state.graceOpen && !$("grace-called").value) $("grace-called").value = hhmm(new Date());
    return;
  }
  if (b.id === "grace-save") {
    const now = new Date(), tapped_utc = iso(now), { called, until } = graceTimes(now);
    const first = nightOf(called), nights = [];
    for (let i = 0; i < Number($("grace-nights").value); i++) { const d = new Date(first); d.setUTCDate(d.getUTCDate() + i); nights.push(ymd(d)); }
    const doc = { tap_id: newId("grace", tapped_utc), kind: "grace", value: true, tapped_utc: tapped_utc, called_utc: iso(called), nights: nights };
    if (until) doc.until_utc = iso(until);
    if ($("grace-reason").value) doc.reason = $("grace-reason").value;
    b.disabled = true;
    const ok = await saveTap(db, doc, $("grace-status"), "Saved: grace from " + et(doc.called_utc) + (until ? " until " + et(doc.until_utc, true) : "") + ", " + nights.length + " night" + (nights.length > 1 ? "s" : "") + ".");
    b.disabled = false;
    if (ok) { state.graceOpen = false; for (const id of ["grace-called", "grace-until"]) { if ($(id)) $(id).value = ""; delete keptValues[id]; } renderGrace(); }
    return;
  }
  if (b.id === "grace-no") {
    const now = new Date(), tapped_utc = iso(now);
    const doc = { tap_id: newId("grace", tapped_utc), kind: "grace", value: false, tapped_utc: tapped_utc, nights: [ymd(nightOf(now))] };
    await saveTap(db, doc, $("grace-status"), "Saved: no grace for the night of " + doc.nights[0] + ".");
    return;
  }
  if (b.id === "grace-notyet") {
    const now = new Date(), tapped_utc = iso(now);
    await saveTap(db, { tap_id: newId("notyet", tapped_utc), kind: "not_yet", value: true, tapped_utc: tapped_utc }, $("grace-status"), "Saved: nothing announced as of " + et(tapped_utc) + ".");
  }
}

// ---- Controls sheet: shifts, pause, tenting, reading box, test tap, run strip
function renderControls() {
  const box = $("strip");
  if (!box) return;
  const wd = new Intl.DateTimeFormat("en-US", { weekday: "short", timeZone: "UTC" });
  box.replaceChildren(...stripDays().map((d) => {
    const day = ymd(d), sh = shiftOf(day);
    return h("button", { type: "button", "data-day": day, "data-shift": sh, disabled: !state.ready || !state.db,
      "aria-label": wd.format(d) + " " + d.getUTCDate() + ": " + SHIFT_LABEL[sh] },
      h("span", wd.format(d)), h("span", String(d.getUTCDate())), h("span.s", SHIFT_LABEL[sh]));
  }));
  const until = pausedUntil();   // pause and the tenting switch moved to Settings (step 2 L1 0.4); shown here as a line
  for (const id of ["reading-save", "tap-test"]) if ($(id)) $(id).disabled = !state.db;
  const lastShift = latest("shift"), ack = byId("ops/taps/ack");
  const parts = [];
  if (until) parts.push("Notifications paused until " + et(new Date(until).toISOString(), true) + " (Settings).");
  if (lastShift) parts.push(acked(lastShift) ? "Shifts filed by a run at " + et(ack.issued_utc, true) + "." : "Last shift change saved, not yet filed.");
  if (!state.msgs["controls-status"]) $("controls-status").textContent = parts.join(" ");
}
function renderReadings() {
  const list = $("reading-list");
  if (!list) return;
  const mine = state.taps.filter((t) => t.kind === "reading").sort((a, b) => str(b.read_utc).localeCompare(str(a.read_utc)));
  list.replaceChildren(...mine.slice(0, 4).map((t) => h("li", et(t.read_utc, true) + " · " + t.app_f + "°F · " + str(t.location) + (acked(t) ? " · filed" : " · saved"))));
  if (!$("reading-time").value) $("reading-time").value = hhmm(new Date());
  try { const loc = localStorage.getItem("bb-reading-location"); if (loc && !keptValues["reading-location"]) $("reading-location").value = loc; } catch (e) {}
}
function renderTaps() {
  const status = $("tap-status");
  if (!status || state.msgs["tap-status"]) return;
  const mine = state.taps.filter((t) => t.kind === "test").sort((a, b) => str(b.tapped_utc).localeCompare(str(a.tapped_utc)));
  if (!mine.length) { status.textContent = state.ready ? "No test taps yet." : ""; return; }
  const last = mine[0], ack = byId("ops/taps/ack");
  status.textContent = "Last test tap " + et(last.tapped_utc, true) + (acked(last) ? " · a run saw it at " + et(ack.issued_utc) : " · no run has read it yet");
}
function renderControlsSheet() { renderControls(); renderReadings(); renderTaps(); restoreMsgs($("sheet")); }
function openControls() {
  const body = document.getElementById("tpl-controls").content.cloneNode(true);
  openSheet("Controls", body);
  renderControlsSheet();
  state.sheetRefresh = renderControlsSheet;
}
async function controlsClick(b) {
  const db = state.db;
  if (!db) return;
  if (b.dataset.day) {
    const tapped_utc = iso(new Date()), next = SHIFT_NEXT[b.dataset.shift] || "day";
    b.disabled = true;
    await saveTap(db, { tap_id: newId("shift", tapped_utc), kind: "shift", value: true, tapped_utc: tapped_utc, day: b.dataset.day, shift: next },
      $("controls-status"), b.dataset.day + ": " + SHIFT_LABEL[next] + " saved.");
    b.disabled = false;
    return;
  }
  if (b.id === "pause") {
    const tapped_utc = iso(new Date()), pause = !pausedUntil();
    await saveTap(db, { tap_id: newId("pause", tapped_utc), kind: "pause_pushes", value: pause, tapped_utc: tapped_utc },
      $("controls-status"), pause ? "Pushes paused for " + CONTROLS.pauseHours + " h." : "Pushes back on.");
    renderControls();
    return;
  }
  if (b.id === "tenting") {
    const tapped_utc = iso(new Date()), next = !tentingNow();
    await saveTap(db, { tap_id: newId("season", tapped_utc), kind: "tenting_season", value: next, tapped_utc: tapped_utc },
      $("controls-status"), next ? "Saved: tenting this season." : "Saved: not tenting this season.");
    return;
  }
  if (b.id === "reading-save") {
    const btn = b, status = $("reading-status");
    const raw = $("reading-f").value.trim();
    if (!/^-?\d{1,3}$/.test(raw)) { status.textContent = "Type the whole number the app shows, like 34."; return; }
    const app_f = Number(raw);
    if (app_f < -30 || app_f > 100) { status.textContent = app_f + "°F looks like a typo. Check and try again."; return; }
    if (!$("reading-time").value) $("reading-time").value = hhmm(new Date());
    const now = new Date();
    const read_utc = iso(readingTime($("reading-time").value, now)), tapped_utc = iso(now);
    const location = $("reading-location").value;
    const id = "reading-" + tapped_utc.replace(/[-:TZ]/g, "").toLowerCase() + "-" + Math.random().toString(36).slice(2, 6);
    btn.disabled = true;
    try {
      await db.collection("taps").doc(id).set({ tap_id: id, kind: "reading", value: true, tapped_utc: tapped_utc, read_utc: read_utc, app_f: app_f, location: location });
      try { localStorage.setItem("bb-reading-location", location); } catch (e) {}
      state.msgs["reading-status"] = status.textContent = "Saved " + app_f + "°F at " + et(read_utc, true) + ".";
      $("reading-f").value = ""; $("reading-time").value = "";
      delete keptValues["reading-f"]; delete keptValues["reading-time"];
      renderReadings();
    } catch (e) {
      status.textContent = "Not saved (" + (e && e.code ? e.code : "error") + "). Try again.";
    } finally { btn.disabled = false; }
    return;
  }
  if (b.id === "tap-test") {
    b.disabled = true;
    const t = new Date();
    const isoT = t.toISOString().replace(/\.\d{3}Z$/, "Z");
    const id = "test-" + isoT.replace(/[-:TZ]/g, "").toLowerCase() + "-" + Math.random().toString(36).slice(2, 6);
    try {
      await db.collection("taps").doc(id).set({ tap_id: id, kind: "test", value: true, tapped_utc: isoT });
      state.msgs["tap-status"] = $("tap-status").textContent = "Test tap saved " + et(isoT, true) + " · no run has read it yet";
    } catch (e) {
      $("tap-status").textContent = "Tap not saved (" + (e && e.code ? e.code : "error") + "). Try again.";
    } finally { b.disabled = false; }
  }
}
function restoreMsgs(root) {
  for (const n of (root || document).querySelectorAll("[data-msg]")) if (state.msgs[n.id]) n.textContent = state.msgs[n.id];
}
// one delegated listener for every K-ville and survey button (they are redrawn with the data)
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("button");
  if (!b || b.disabled) return;
  if (b.closest("#catchup")) catchupTap(b);
  else if (b.closest("#survey")) surveyClick(b);
  else if (b.closest("#grace-box")) graceClick(b);
  else if (b.closest(".controls")) controlsClick(b);
});

// ---- the tab
function cap(s) { s = str(s); return s ? s[0].toUpperCase() + s.slice(1) : s; }
function tonightCard(k) {
  const p = k.tonight;
  const box = h("div.kv-tonight");
  if (!p) { box.append(h("p.empty", "No K-ville number yet. The 4:22 pm run writes it.")); return box; }
  if (p.status === "gap") {
    box.append(h("div.kv-big", h("span.num.xl", "–"), h("div", h("h2.title-m", "No number tonight"))), h("p", str(p.reason)));
    return box;
  }
  const pctV = p.display_pct ?? p.number_a_pct;
  const tone = pctV >= 50 ? "rust" : "";
  box.append(h("div.kv-big", figure(pctV + "%", "xl", tone),
    h("div", h("h2.title-m", cap(p.word)), h("p.small", str(p.event_line) || "Chance grace is in effect at your shift start"),
      h("div.tags", str(p.confidence) ? h("span.tag.tone-" + ({ high: "green", medium: "amber", low: "amber" }[p.confidence] || "blue"), "Confidence " + p.confidence) : null,
        p.may_move ? h("span.tag.tone-amber", "May move") : null))));
  if (str(p.why)) box.append(h("p.kv-freq", p.why));
  if (str(p.changed)) box.append(h("p.kv-changed", p.changed));
  if (str(p.paths_note)) box.append(h("p.small.flag", p.paths_note));
  if (str(p.offset_note)) box.append(h("p.small.kv-offset", p.offset_note));   // step 2 L1 0.2
  return box;
}
/** "How this number was made": every other line code writes for tonight, kept one tap away. */
function tonightDetails(k) {
  const p = k.tonight;
  if (!p || p.status === "gap") return null;
  const lines = [];
  if (str(p.paths_source)) lines.push(p.paths_source);
  if (typeof p.number_b_pct === "number") lines.push((str(p.number_b_title) ? cap(p.number_b_title) : "Late call after a night check") + ": " + p.number_b_pct + "%" + (str(p.number_b_line) ? " (" + p.number_b_line + ")" : "") + ". " + str(p.number_b_note));
  if (str(p.programmed)) lines.push(p.programmed);
  if (str(p.night1_model_note)) lines.push(p.night1_model_note);
  if (p.wn3 && str(p.wn3.text)) lines.push(p.wn3.text + (str(p.wn3.credit) ? " " + p.wn3.credit + "." : ""));
  if (str(p.nws_note)) lines.push(p.nws_note);
  if (str(p.learning)) lines.push(p.learning);
  if (str(p.standing_fact)) lines.push(p.standing_fact);
  lines.push("Counts as " + str(p.threshold_copy) + ".");
  const d = h("details.card.kv-more", h("summary", "How tonight's number was made"));
  for (const l of lines) d.append(h("p.small", l));
  d.append(h("p.small", freshness(p.card, "Updated", ET) + (arr(p.card.model_runs).length ? " · " + arr(p.card.model_runs).map((r) => str(r && r.model)).filter(Boolean).join(", ") : "")));
  return d;
}
function ladderLine(k) {
  const q = k.ladder;
  if (!q) return null;
  const c = h("div.card.ladder");
  if (str(q.rehearsal)) c.append(h("span.tag.tone-blue", q.rehearsal));
  if (q.status === "failed") c.append(h("p.small.flag", str(q.text)));
  else {
    c.append(h("p.ladder-t", str(q.text)), h("p.small", [cap(q.word), str(q.model)].filter(Boolean).join(" · ")));
    if (str(q.desk)) c.append(h("p.small", q.desk));
    if (str(q.why)) c.append(h("p.small", q.why));
    if (str(q.initcheck)) c.append(h("p.small", q.initcheck));
    if (arr(q.partial).length) c.append(h("p.small.flag", "Partial: " + arr(q.partial).map(str).join("; ")));
  }
  if (str(q.reminder)) c.append(h("p.small", q.reminder));
  c.append(h("p.small", str(q.next_update)));
  return c;
}
function weekRows(k) {
  const rows = k.nights.slice(1);
  if (!rows.length) return null;
  const list = h("div.week");
  for (const p of rows) {
    const v = p.status === "gap" ? null : (p.display_pct ?? p.number_a_pct);
    const tone = v != null && v >= 50 ? "rust" : "blue";
    list.append(h("div.wrow", { "aria-label": `${str(p.night)}: ${v == null ? "no number" : v + "%, " + str(p.word)}` },
      h("span.wd", str(p.night).replace(/ (Dec|Jan|Feb|Mar|Nov)$/, "")),
      h("span.track", v == null ? null : h("span.fill", { style: { width: Math.max(1.5, v) + "%" }, "data-tone": tone })),
      v == null ? h("span.num.s", "–") : figure(v + "%", "s", tone === "rust" ? "rust" : "")));
  }
  const notes = h("div.stack", { style: { gap: "6px", marginTop: "12px" } });
  for (const p of rows) if (str(p.changed)) notes.append(h("p.small", str(p.night) + ": " + p.changed));
  const noted = rows.find((p) => str(p.paths_note));
  if (noted) notes.append(h("p.small.flag", str(noted.paths_note_short) + ": " + noted.paths_note));
  const may = rows.filter((p) => p.may_move).map((p) => str(p.night).split(" ")[0]);
  if (may.length) notes.append(h("p.small", "May move: " + may.join(", ") + ". Nights 4 to 7 are to the nearest 10."));
  return h("div", list, notes);
}
function trackRecord(k) {
  const t = k.track;
  if (!t) return null;
  const stats = h("div.kv-stats");
  for (const l of arr(t.lines).slice(0, 2)) {
    const m = /said (.+?):.*?(\d+) of (\d+)/i.exec(str(l));
    if (m) stats.append(h("div.card.stat", h("div.small", "Said " + m[1]), h("div.num.m." + (stats.children.length ? "rust" : "blue"), m[2] + "/" + m[3]), h("div.small", "nights it froze")));
  }
  const box = h("div", stats.children.length ? stats : null);
  for (const l of arr(t.lines).slice(stats.children.length)) box.append(h("p.small", str(l)));
  box.append(h("p.small", [str(t.title), str(t.standing)].filter(Boolean).join(" · ")));
  return box;
}

VIEWS.kville = () => {
  const k = model.kville(), p = k.tonight;
  const root = h("div.kville", { id: "kville-panel" });
  root.append(masthead("Durham · " + (tentingNow() ? "tenting season" : "not tenting"), clock(nowDate(), ET)));
  const top = h("div");
  renderCatchup(top);   // alert levels (the survey) live in Settings since step 2 L1 0.4
  if (top.children.length) root.append(top);
  root.append(h("div.between.kv-eyebrow", h("span.eyebrow", (kvPast(p) ? "Last night · " : "Tonight · ") + (p ? dateLabel(str(p.night_date)) : dayLabel(nowDate(), ET))),
    h("button.link.gear", { type: "button", onclick: openControls, "aria-haspopup": "dialog" }, icon("gear", 16), "Controls")));
  if (!tentingNow()) root.append(h("div.card.tone.tone-amber", h("p", "You said you aren't tenting this season, so K-ville stays quiet. Change it in Settings.")));
  root.append(tonightCard(k));
  const lad = ladderLine(k);
  if (lad) root.append(lad);
  root.append(document.getElementById("tpl-grace").content.cloneNode(true));
  const det = tonightDetails(k);
  if (det) root.append(det);
  if (p && p.stale) root.append(h("p.stale-note", freshness(p.card, "Updated", ET)));
  const wk = weekRows(k);
  if (wk) root.append(sect(2, "The week"), wk);
  const tr = trackRecord(k);
  if (tr) root.append(sect(3, "Track record"), tr);
  return root;     // one "Controls" (the button by tonight's date); pause and alert levels are in Settings
};

function kvSeasonFrom() { const d = new Date(CATCHUP.firstNight + "T12:00:00Z"); d.setUTCDate(d.getUTCDate() - 7); return ymd(d); }
function kvInSeason() {
  const t = etParts(Date.now()), today = t.year + "-" + t.month + "-" + t.day;
  return tentingNow() && today >= kvSeasonFrom() && today <= CATCHUP.lastNight;
}
function kvTabShown() {
  const a = document.querySelector('#tabs a[data-tab="kville"]');
  if (a) a.hidden = !kvInSeason();
}
function kvSeasonLine() {
  if (kvInSeason()) return null;
  return h("p.small.kv-season-line", tentingNow()
    ? "K-ville's tab comes back a week before the first tenting night (" + dateLabel(CATCHUP.firstNight) + "). "
    : "K-ville is off: you said you aren't tenting this season. ",
    h("a", { href: "#kville" }, "Open K-ville"));
}
// after the view is in the page: the grace box's live parts
const kvAfter = () => { if (state.route.tab === "kville" && !state.route.sub) { renderGrace(); restoreMsgs($("view")); } };
