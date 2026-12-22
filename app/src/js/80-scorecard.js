const SOURCE_WORD = { wn3: "WeatherNext", baseline: "Computer models (Bluebird's mix)", nbm: "National Blend of Models", members: "Each computer model on its own" };
const PLACE_WORD = { KRDU: "Raleigh-Durham", KBOS: "Boston", KVILLE: "K-ville", KEWR: "Newark" };
const KIND_WORD = { temp_min: "lows", temp_max: "highs", precip: "rain", snow: "snow" };
const SEASON_WORD = { DJF: "winter", MAM: "spring", JJA: "summer", SON: "autumn" };
function seasonNow(tz) { const m = +ymdIn(tz).slice(5, 7); return ["DJF", "DJF", "MAM", "MAM", "MAM", "JJA", "JJA", "JJA", "SON", "SON", "SON", "DJF"][m - 1]; }
const fmtSkill = (v) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(2);

const SC_TABS = [["questions", "Questions"], ["forecasts", "Forecasts"], ["words", "Words"], ["watch", "Watch"], ["team", "Team"]];
const TILE_TAB = { questions: "questions", days: "forecasts", words: "words", watch: "watch" };

VIEWS.scorecard = () => {
  const tz = model.where().tz, proof = payload("scorecard/proof/latest");
  const tab = SC_TABS.some(([id]) => id === state.scTab) ? state.scTab : "questions";
  const root = h("div.scorecard");
  root.append(masthead("How Bluebird is doing", clock(nowDate(), tz)));
  root.append(h("div.between.title-row", h("h1.title-xl", "Scorecard"), h("span.sc-owl", bird("owl", 44))));
  const go = (id, jump) => {                 // the selected part survives a redraw (step 1 F2 1.3)
    state.scTab = id; render(false);
    if (jump) { const t = document.getElementById("sc-tabs"); if (t) t.scrollIntoView({ behavior: "smooth", block: "start" }); }
  };
  if (arr(proof.tiles).length) {
    root.append(h("div.card.proof", ...proof.tiles.filter((t) => t && str(t.line)).map((t) =>
      h("button.proof-row", { type: "button", "data-tile": str(t.id), onclick: () => go(TILE_TAB[t.id] || "questions", true) },
        h("span.proof-text", h("span.eyebrow", str(t.label)), h("span.proof-line.serif", str(t.line)), t.early ? h("span.small", "Only a few days so far.") : null),
        icon("chevron", 16)))));
    root.append(missList(proof));
  }
  root.append(h("div.segctl.q5", { id: "sc-tabs", role: "tablist", "aria-label": "Scorecard" }, ...SC_TABS.map(([id, label]) =>
    h("button", { type: "button", role: "tab", "data-to": id, "aria-selected": String(tab === id), "aria-current": tab === id ? "true" : null, onclick: () => go(id) }, label))));
  const body = { questions: questionsPart, forecasts: () => forecastsPart(proof, tz), words: () => wordsPart(obj(proof.words)), watch: () => watchPart(obj(proof.watch)),
    team: seatReport }[tab]();
  root.append(h("div.sc-body", { role: "tabpanel", "data-tab": tab }, body));
  const use = model.usage();
  if (use) root.append(h("p.small.sc-use", use));
  setTimeout(focusAsked, 0);
  return root;
};

/** What it got wrong, newest first: what was said, what happened, and how the official forecast did when one was saved. */
function missList(proof) {
  const list = arr(proof.misses).filter((m) => m && str(m.said)), n = isNum(proof.miss_count) ? proof.miss_count : list.length;
  const box = h("div.sc-misses", sect(1, "What it got wrong"));
  if (!list.length) { box.append(h("p.empty", "Nothing yet.")); return box; }
  const row = (m) => h("div.miss", h("div.small", str(m.day)), h("div.miss-said", plainPlaces(m.said)), h("p", h("strong", str(m.happened)), str(m.official) ? " " + m.official : ""));
  const card = h("div.card.miss-card", ...list.slice(0, 3).map(row));
  if (list.length > 3) card.append(h("details.earlier", h("summary", h("span", (list.length - 3) + " more"), icon("chevron", 14)), ...list.slice(3).map(row)));
  if (n > list.length) card.append(h("p.small", "The newest " + list.length + " of " + n + "."));
  box.append(card);
  return box;
}

function questionsPart() {
  const cases = payload("scorecard/cases/latest"), root = h("div");
  if (str(cases.line)) root.append(h("p.sc-lead.serif", str(cases.line)));
  const all = arr(cases.cases).filter((c) => c && c.case);
  const list = all.filter((c) => !c.auto), autos = all.filter((c) => c.auto);
  if (!list.length) root.append(quiet("No question has been scored yet. Each one is scored once its window ends.", "owl"));
  root.append(h("div.stack", ...list.map(caseScoreCard)));
  const trips = tripReceipts(arr(payload("scorecard/proof/latest").trips));
  if (trips) root.append(trips);
  const late = unscoredList("Not scored yet", arr(cases.waiting), waitLine);
  const never = unscoredList("Can't be scored", arr(cases.unscored), (u) => str(u.why));
  if (late) root.append(late);
  if (never) root.append(never);
  if (autos.length) root.append(h("details.card.fold.sc-auto", h("summary", h("span", "The morning briefings, scored (" + autos.length + ")"), icon("chevron", 16)),
    h("div.stack.fold-body", ...autos.map(caseScoreCard),
      isNum(cases.auto_unscored) && cases.auto_unscored ? h("p.small", cases.auto_unscored + " more morning forecasts couldn't be checked against any record.") : null)));
  const note = [str(cases.note), str(payload("scorecard/proof/latest").note)].filter(Boolean).join(" ");
  if (note) root.append(h("p.small.sc-note", note));
  return root;
}

/** Finished trips: what was said, what was measured. The full receipt is on the trip under Plans. */
function tripReceipts(list) {
  if (!list.length) return null;
  return h("div.card.watch-list.sc-trips", h("div.eyebrow", "Your trips"), ...list.map((t) => h("div.sc-trip", { "data-plan": str(t.plan) }, h("strong", str(t.title)),
    ...arr(t.rows).map((r) => h("p", "Said " + r.pct + (r.one_day ? "% on the likeliest day for " : "% for ") + str(r.what) + ". " + (r.happened === null ? "No report came in." : "It got " + str(r.measured) + "."))),
    !arr(t.rows).length ? h("p", "No rough weather was forecast and none was measured.") : null, t.complete ? null : h("p.small", "Still waiting on a report."))));
}

function forecastsPart(proof, tz) {
  const root = h("div"), pick = SEASON_WORD[state.scSeason] ? state.scSeason : seasonNow(tz);
  root.append(h("div.chips.sc-seasons", { role: "group", "aria-label": "Season" }, ...Object.entries(SEASON_WORD).map(([id, w]) =>
    h("button.chip", { type: "button", "data-season": id, "aria-pressed": String(pick === id), onclick: () => { state.scSeason = id; render(false); } }, cap(w)))));
  const live = arr(proof.seasons).filter((s) => s && str(s.label).toLowerCase().startsWith(SEASON_WORD[pick]));
  if (!live.length) root.append(h("p.empty", "Bluebird hasn't forecast " + (pick === "SON" ? "an " : "a ") + SEASON_WORD[pick] + " yet. Below is how the models did in a past one."));
  for (const s of live) {
    root.append(h("div.sc-season", h("h2.title-m", str(s.label)), str(s.questions) ? h("p", "Your questions: " + s.questions) : null));
    if (s.board) root.append(boardCard(s.board));
  }
  const arch = archiveCards(tz, pick);
  if (arch.length) {
    root.append(sect(2, "A past " + SEASON_WORD[pick]), h("div.stack", ...arch));
  }
  const kv = pick === "DJF" ? kvilleReplay() : null;
  if (kv) root.append(h("div.stack.sc-kv", kv));
  return root;
}
/** The daily scoreboard: how far each forecaster's highs and lows were off, the Weather Service's miss on the same days as a tick. */
function boardCard(b) {
  const card = h("div.card.board", h("div.eyebrow", "Highs and lows, how far off"), h("p.small", str(b.line) + (b.early ? " Too few to rank anyone." : "")));
  const top = Math.max(1, ...arr(b.leads).flatMap((l) => arr(l.temps).flatMap((t) => [t.off_f, t.beside_f || 0])));
  const table = (l) => {
    const box = h("div.board-lead", { "data-lead": str(l.id) }), bars = h("div.bars");
    for (const t of arr(l.temps)) {
      const track = h("span.bar-track", h("span.bar-fill", { style: { width: Math.max(1, 100 * t.off_f / top) + "%" } }));
      if (isNum(t.beside_f)) track.append(h("span.nws-tick", { style: { left: 100 * t.beside_f / top + "%" }, title: "Weather Service, same days" }));
      bars.append(h("div.bar-row" + (t.who === "nws" ? ".base" : ""), h("span.bar-name", str(t.name)), track, h("span.bar-v", str(t.off)),
        h("span.small.board-sub", [t.n + (t.n === 1 ? " forecast" : " forecasts"), str(t.closer), str(t.range)].filter(Boolean).join(" · "))));
    }
    if (bars.childNodes.length) box.append(bars);
    for (const [what, w] of [["rain", "Rain"], ["snow", "Snow"]]) {
      const rows = arr(l.wet).filter((x) => x.what === what);
      if (!rows.length) continue;
      box.append(h("div.board-wet", h("div.eyebrow", w + " days called"), ...rows.map((x) => h("div.between", h("span", str(x.name)),
        h("span.small", (x.days ? "caught " + x.caught + " of " + x.days : "none came") + ", " + x.false_alarms + (x.false_alarms === 1 ? " false alarm" : " false alarms"))))));
    }
    return box;
  };
  arr(b.leads).forEach((l, i) => card.append(i === 0 ? h("div", h("h3.board-h", str(l.label)), table(l))
    : h("details.earlier", h("summary", h("span", str(l.label)), icon("chevron", 14)), table(l))));
  if (arr(b.leads).some((l) => arr(l.temps).some((t) => isNum(t.beside_f)))) card.append(h("p.small", h("span.nws-key"), " The Weather Service on the same days."));
  return card;
}

/** The briefings' own sentences against the record. */
function wordsPart(w) {
  const root = h("div");
  if (!arr(w.kinds).length && !str(w.moves)) { root.append(quiet("No sentence has been checked yet. Each one is checked once its hours are over.", "owl")); return root; }
  root.append(h("p.sc-lead.serif", str(w.line)));
  if (arr(w.kinds).length) root.append(h("div.card.word-kinds", ...w.kinds.map((k) => h("div.between", h("span", str(k.label), str(k.off) ? h("div.small", str(k.off)) : null), h("strong", k.right + " of " + k.n)))));
  if (str(w.moves)) root.append(h("div.card.word-moves", h("div.eyebrow", "How far the odds move"), h("p", str(w.moves))));
  if (arr(w.quotes).length) root.append(sect(2, "Sentence by sentence"), h("div.card.word-quotes", ...arr(w.quotes).map((q) => h("div.miss", h("div.between", h("span.small", str(q.day)), h("span.tag." + (q.right ? "tone-green" : "tone-red"), q.right ? "Held up" : "Wrong")),
    h("div.miss-said", "“" + plainPlaces(q.quote) + "”"), h("p", str(q.found)),
    model.briefing(str(q.case)) ? h("a.small-link", { href: "#briefing-" + q.case }, "Open the briefing ›") : null))));
  const votes = str(payload("scorecard/proof/latest").votes);
  if (votes) root.append(h("p.sc-votes", votes));
  return root;
}

/** The daily watch: Heads-ups that came to nothing, and rough weather it never warned of. */
function watchPart(w) {
  const root = h("div");
  if (!str(w.line)) { root.append(quiet("Nothing to grade yet.", "owl")); return root; }
  root.append(h("p.sc-lead.serif", str(w.line)));
  if (str(w.caught)) root.append(h("p", str(w.caught)));
  const tone = (u) => (u.came === true ? "tone-green" : u.came === false ? "tone-red" : "tone-blue");
  if (arr(w.heads_ups).length) root.append(h("div.card.watch-list", h("div.eyebrow", "Heads-ups sent"), ...w.heads_ups.map((u) =>
    h("div.between", h("span", cap(str(u.what)) + ", " + plainPlaces(u.place), h("div.small", "Sent " + str(u.day))), h("span.tag." + tone(u), str(u.state))))));
  if (arr(w.missed).length) root.append(h("div.card.watch-list", h("div.eyebrow", "Came with no warning"), ...w.missed.map((m) =>
    h("div.between", h("span", cap(str(m.what)) + ", " + plainPlaces(m.place)), h("span.small", str(m.day))))));
  if (arr(w.winters).length) root.append(sect(2, "The last two winters, replayed"), h("div.card.watch-list", h("p.small", "Durham's warning lines were chosen on these same winters, so real life may be a little worse."), ...w.winters.map((x) => h("div", h("strong", str(x.name)), h("p", str(x.line))))));
  return root;
}

/** "Forecast made 3 days ahead" (36 h or more, in days) or "Forecast made about 10 hours ahead". */
function leadWords(hrs) {
  if (hrs <= 0) return "Forecast made just after the time window opened";
  if (hrs >= 36) { const d = Math.round(hrs / 24); return "Forecast made " + d + " days ahead"; }
  const n = Math.max(1, Math.round(hrs));
  return "Forecast made about " + n + (n === 1 ? " hour" : " hours") + " ahead";
}
/** The scored verdict in plain words (older cards say "baseline"; config/words.yaml). */
function plainVerdict(v) { return str(v).replace(/^same as/, "the same as").replace(/\bthe baseline\b/g, "the computer models"); }

/** The outcome in words. "Not so far" when another part of the same question is still running. */
function outcomeWord(c) { return c.happened ? "It happened" : arr(c.still_open).length ? "Not so far" : "It didn't happen"; }
function waitLine(w) {
  const t = Date.parse(w.ends_utc);
  if (w.over) return "Over. Waiting for the official record.";
  return isNaN(t) ? "Not over yet." : "Not over until the end of " + dateLabel(ymdOf(new Date(t - 6e4), ET)) + ".";
}
/** Questions with no score, one block per question and a line per part: what we said and why it isn't scored. */
function unscoredList(title, list, why) {
  const rows = list.filter((u) => u && str(u.question));
  if (!rows.length) return null;
  const by = new Map();
  for (const u of rows) { const k = str(u.case) || str(u.question); by.set(k, (by.get(k) || []).concat([u])); }
  const card = h("div.card.sc-open", { "data-kind": title }, h("div.eyebrow", title));
  for (const us of by.values()) {
    const u0 = us[0], q = h("div.sc-open-q", h("div.serif", cap(str(u0.question))));
    if (u0.times_asked > 1) q.append(h("p.small", "You asked this " + u0.times_asked + " times. The newest answer counts."));
    for (const u of us) {
      if (str(u.wording)) q.append(h("p.small", plainPlaces(u.wording)));
      q.append(h("p.sc-open-why", [isNum(u.pct) ? "We said " + u.pct + "%." : "", str(u.measured) ? str(u.measured) + "." : "", why(u)].filter(Boolean).join(" ")));
    }
    if (arr(u0.follow_ups).length) q.append(h("p.small", "You also asked: " + u0.follow_ups.map((t) => "“" + str(t) + "”").join(" ")));
    card.append(q);
  }
  return card;
}

/** One scored question: what happened, every source's number as a bar, the desk room link. */
function caseScoreCard(c) {
  const rows = [];
  if (isNum(c.team_pct)) rows.push({ name: "The forecasters", pct: c.team_pct, cls: "team" });
  if (isNum(c.quick_pct)) rows.push({ name: c.quick_basis === "history" ? "Quick answer (past years)" : "Quick answer", pct: c.quick_pct, cls: "team" });
  if (isNum(c.baseline_pct)) rows.push({ name: "Computer models", pct: c.baseline_pct, cls: "base" });
  for (const g of arr(c.guidance)) if (g && isNum(g.pct)) rows.push({ name: str(g.name), pct: g.pct, cls: str(g.system) === "wn3" ? "wn3" : "src" });
  rows.sort((a, b) => b.pct - a.pct);
  const card = h("div.card.case-score", { "data-case": c.case });
  card.append(h("div.between", h("span.small", dateLabel(str(c.date))),
    h("span.tag." + (c.happened ? "tone-red" : "tone-green"), outcomeWord(c))));
  card.append(h("div.cs-q.serif", cap(str(c.question))));
  if (str(c.wording)) card.append(h("p.small", plainPlaces(c.wording)));
  if (isNum(c.lead_h)) card.append(h("div.eyebrow.cs-lead", leadWords(c.lead_h)));
  const bars = h("div.bars");
  for (const r of rows) {
    bars.append(h("div.bar-row." + r.cls, h("span.bar-name", r.name),
      h("span.bar-track", h("span.bar-fill", { style: { width: Math.max(0.8, r.pct) + "%" } })), h("span.bar-v", r.pct + "%")));
  }
  card.append(bars);
  const notes = [];
  if (str(c.measured)) notes.push(str(c.measured) + ".");
  if (isNum(c.quick_pct)) notes.push(c.chat ? "You asked this in the chat, so there is no full team forecast to compare."
    : "The full team never finished this one, so the quick answer is what's scored.");
  const off = obj(c.official);
  if (str(off.words)) notes.push("The official forecast said " + off.words + (off.right ? ", and was right." : ", and was wrong."));
  if (str(c.verdict)) notes.push("The forecasters were " + plainVerdict(c.verdict) + ".");
  if (c.near_miss) notes.push("A near miss: close to the line either way.");
  if (notes.length) card.append(h("p.small.cs-verdict", notes.join(" ")));
  const before = arr(c.earlier);
  if (before.length) card.append(h("p.small.cs-again", "You asked this " + (before.length + 1) + " times. Earlier: " +
    before.map((e) => (isNum(e.pct) ? e.pct + "%" : "no number given")).join(", ") + "."));
  if (arr(c.follow_ups).length) card.append(h("p.small", "You also asked: " + c.follow_ups.map((t) => "“" + str(t) + "”").join(" ")));
  for (const w of arr(c.still_open)) card.append(h("p.small.cs-open", "Still open: " + plainPlaces(w)));
  const room = model.room(c.case);
  if (room) {
    const red = str(room.red_team && room.red_team.verdict).replace(/^Verdict:\s*[A-Za-z-]+\.\s*/, "");
    const first = red.split(/(?<=\.)\s/)[0];
    if (first) card.append(h("div.cs-red", h("div.disc", bird("crow", 30)), h("p", h("strong", "Red Team, before the outcome: "), "“" + first + "”")));
    card.append(h("a.small-link.cs-link", { href: "#room-" + c.case }, "Open the forecasters' room ›"));
  }
  return card;
}

/** Skill bars for one season's archive rows (each place and kind), sources sorted best first, 90% range as a whisker. */
function archiveCards(tz, pick) {
  const a = payload("scorecard/season/archive");
  const season = pick || seasonNow(tz);
  let rows = arr(a.archive).filter((r) => r && r.season === season);
  // Raleigh-Durham first (school and K-ville), lows before highs.
  rows = rows.slice().sort((x, y) => (x.place === "KRDU" ? 0 : 1) - (y.place === "KRDU" ? 0 : 1) || str(y.kind).localeCompare(str(x.kind)));
  return rows.map((r) => {
    const src = Object.entries(obj(r.skill)).filter(([, v]) => isNum(v)).sort((x, y) => y[1] - x[1]);
    const card = h("div.card.skill", { "data-place": str(r.place), "data-kind": str(r.kind) });
    card.append(h("div.small", [(PLACE_WORD[r.place] || str(r.place)) + " " + (SEASON_WORD[r.season] || "") + " " + (KIND_WORD[r.kind] || str(r.kind)),
      "skill vs the calendar", isNum(r.days) ? r.days + " days" : ""].filter(Boolean).join(" · ")));
    const bars = h("div.bars");
    src.forEach(([k, v], i) => {
      const lo = arr(obj(r.skill_90)[k]);
      const track = h("span.bar-track", h("span.bar-fill", { style: { width: Math.max(0, Math.min(1, v)) * 100 + "%" } }));
      if (lo.length === 2 && isNum(lo[0]) && isNum(lo[1])) track.append(h("span.whisker", { style: { left: Math.max(0, lo[0]) * 100 + "%", width: Math.max(0, Math.min(1, lo[1]) - Math.max(0, lo[0])) * 100 + "%" } }));
      bars.append(h("div.bar-row.skill-row" + (i === 0 ? ".best" : ""), h("span.bar-name", SOURCE_WORD[k] || k), track, h("span.bar-v", fmtSkill(v))));
    });
    card.append(bars);
    const notes = ["0 = no better than the usual weather for the date; 1 = perfect. The thin line is the 90% range."];
    if (r.not_independent) notes.push("Not a fair check: these years were used to make the method.");
    card.append(h("p.small", notes.join(" ")));
    return card;
  });
}

/** K-ville backtest: the track record's first two lines as dot arrays, then the calibration bins. */
function kvilleReplay() {
  const t = payload("kville/track/record"), rel = payload("scorecard/kville/reliability");
  if (!arr(t.lines).length && !obj(rel.backtest).nights) return null;
  const card = h("div.card.kv-replay");
  card.append(h("div.row.small", bird("bluebird", 22), h("span", "K-ville odds · " + (str(t.source) || "backtest"))));
  let used = 0;
  for (const l of arr(t.lines).slice(0, 2)) {
    const m = /said (.+?):.*?(\d+) of (\d+)/i.exec(str(l));
    if (!m) continue;
    used++;
    const yes = +m[2], all = +m[3];
    const dots = h("div.dots" + (used === 2 ? ".low" : ""), { role: "img", "aria-label": str(l) });
    for (let i = 0; i < all; i++) dots.append(h("i" + (i < yes ? ".on" : "")));
    card.append(h("p.kv-line", str(l)), dots);
  }
  for (const l of arr(t.lines).slice(used)) card.append(h("p.small.kv-more", str(l)));
  const bins = arr(obj(rel.backtest).bins).filter((b) => b && isNum(b.said_pct) && isNum(b.happened_pct));
  if (bins.length) {
    const cal = h("div.cal", h("div.eyebrow", "When we said…, it froze…"));
    for (const b of bins) {
      cal.append(h("div.cal-row" + (b.few_nights ? ".few" : ""),
        h("span.cal-l", b.from_pct + "–" + b.to_pct + "%"),
        h("span.cal-track", h("span.cal-said", { style: { left: b.said_pct + "%" } }), h("span.cal-hap", { style: { left: b.happened_pct + "%" } })),
        h("span.cal-v", b.said_pct + "% → " + b.happened_pct + "%"),
        h("span.small.cal-n", b.nights + " nights" + (b.few_nights ? " · few" : ""))));
    }
    cal.append(h("div.scale-legend", h("span", h("i.k-base"), "said"), h("span", h("i.k-team"), "froze")));
    card.append(cal);
    if (str(obj(rel.backtest).what)) card.append(h("p.small", str(obj(rel.backtest).what)));
  }
  const live = obj(rel.live);
  card.append(h("p.small", live.nights ? "Live this season: " + live.nights + " nights scored." : "No live nights scored yet this season."));
  if (str(t.standing)) card.append(h("p.small", str(t.standing)));
  return card;
}

function seatReport() {
  const r = payload("scorecard/seats/report");
  const seats = arr(r.seats).filter((s) => s && s.seat);
  const box = h("div.seat-report");
  if (!seats.length) { box.append(h("p.empty", "No seat has worked a scored run yet.")); return box; }
  for (const s of seats) {
    const g = /(\d+) of (\d+)/.exec(str(s.gut_record));
    const facts = [s.runs + (s.runs === 1 ? " run" : " runs"), s.moves + (s.moves === 1 ? " move" : " moves")];
    if (s.moves) facts.push("kept " + s.kept + ", overruled " + s.overruled);
    if (s.stands || s.challenged) facts.push("Red Team: " + s.stands + " stand, " + s.challenged + " challenged");
    box.append(h("div.sr-row", { "data-seat": s.seat }, h("div.disc", bird(SEAT_BIRD[s.seat] || "bluebird", 34)),
      h("div.sr-body",
        h("div.between", h("span.seat-name", str(s.name)), h("span.small", str(s.gut_record))),
        g ? h("div.sr-track", h("span", { style: { width: Math.min(100, 100 * g[1] / Math.max(1, g[2])) + "%" } })) : null,
        h("div.small", facts.join(" · ")))));
  }
  if (str(r.note)) box.append(h("p.small.sc-note", str(r.note)));
  return box;
}
