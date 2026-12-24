const SOURCE_WORD = { wn3: "WeatherNext", baseline: "Computer models (Bluebird's mix)", nbm: "National Blend of Models", members: "Each computer model on its own" };
const PLACE_WORD = { KRDU: "Raleigh-Durham", KBOS: "Boston", KVILLE: "K-ville", KEWR: "Newark" };
const KIND_WORD = { temp_min: "lows", temp_max: "highs", precip: "rain", snow: "snow" };
const SEASON_WORD = { DJF: "winter", MAM: "spring", JJA: "summer", SON: "autumn" };
function seasonNow(tz) { const m = +ymdIn(tz).slice(5, 7); return ["DJF", "DJF", "MAM", "MAM", "MAM", "JJA", "JJA", "JJA", "SON", "SON", "SON", "DJF"][m - 1]; }
const fmtSkill = (v) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(2);

const SC_PAGES = { questions: "Your questions", calls: "Final calls", timing: "Timing", warnings: "Warnings", models: "Which model to trust", team: "The team",
  misses: "What it got wrong", kville: "K-ville nights", how: "How this is scored" };
const TILE_PAGE = { questions: "questions", days: "models", words: "timing", watch: "warnings" };
const scCard = () => payload("scorecard/proof/latest");
const scSummary = () => obj(scCard().summary);
const scJudgment = (id) => arr(scSummary().judgments).find((j) => j && j.id === id) || null;
const scFold = (title, note, ...body) => h("details.card.fold.sc-fold", h("summary", h("span", title, note ? h("span.small", note) : null), icon("chevron", 16)), h("div.fold-body", ...body));
const scList = (...rows) => h("div.card.sc-list", ...rows);

/** The judgment's small picture: a dot an answer, how the final calls split, how full the team's count is. Never the only place a number is. */
function scPicture(j) {
  if (arr(j.marks).length) return h("span.sc-dots", { "aria-hidden": "true" }, ...j.marks.slice(-24).map((m) => h("i." + (SC_MARK[m] || SC_MARK.even).tone)));
  if (isNum(j.closer) && j.closer + j.same + j.further) return h("span.sc-split", { "aria-hidden": "true" }, ...[["green", j.closer], ["none", j.same], ["red", j.further]].map(([t, n]) => (n ? h("i." + t, { style: { flexGrow: n } }) : null)));
  const m = /^(\d+) of (\d+)$/.exec(str(j.num));
  if (!m || +m[2] < 2) return null;
  if (+m[2] > 24) return h("span.sc-fill", { "aria-hidden": "true" }, h("i", { style: { width: Math.max(2, 100 * m[1] / m[2]) + "%" } }));
  return h("span.sc-dots", { "aria-hidden": "true" }, ...Array.from({ length: +m[2] }, (_, i) => h("i." + (i < +m[1] ? "green" : "red"))));
}
const SC_MARK = { right: { tone: "green", word: "Right" }, wrong: { tone: "red", word: "Wrong" }, even: { tone: "none", word: "Too close to call" }, skipped: { tone: "none", word: "Not counted" } };

function scRow(j) {
  return h("a.sc-j", { href: "#scorecard-" + j.id, "data-judge": j.id }, h("span.sc-text", h("span.sc-label", h("i.sc-dot." + (str(j.tone) || "none"), { "aria-hidden": "true" }), str(j.label)), h("span.sc-verdict", str(j.short) || str(j.verdict)), scPicture(j), str(j.evidence) ? h("span.sc-why", str(j.evidence)) : null),
    str(j.num) ? h("span.sc-num", h("b", str(j.num)), h("span", str(j.unit).replace(/ checked$/, ""))) : null, icon("chevron", 16));
}
/** The judgments; a card written before them (or a failed one) gives its older lines the same way, so the way in never goes. */
function scRows() {
  const js = arr(scSummary().judgments).filter((j) => j && SC_PAGES[j.id]);
  if (js.length) return js;
  const said = new Map(arr(scCard().tiles).filter((t) => t && TILE_PAGE[t.id]).map((t) => [TILE_PAGE[t.id], str(t.line)]));
  return [["questions", str(payload("scorecard/cases/latest").line)], ["timing", ""], ["warnings", ""], ["models", "How each one has done"], ["team", str(payload("scorecard/records/latest").lead) || "What each one has done"]]
    .map(([id, line]) => ({ id, label: SC_PAGES[id], verdict: said.get(id) || line, tone: "none" })).filter((r) => r.verdict);
}
function scMore() {
  const n = isNum(scCard().miss_count) ? scCard().miss_count : arr(scCard().misses).length;
  const link = (id, note) => h("a.sc-more", { href: "#scorecard-" + id, "data-more": id }, h("span", SC_PAGES[id]), note ? h("span.small", note) : null, icon("chevron", 16));
  return [link("misses", n ? String(n) : "None yet"), arr(payload("kville/track/record").lines).length || obj(payload("scorecard/kville/reliability").backtest).nights ? link("kville") : null, link("how")];
}

VIEWS.scorecard = () => {
  const s = scSummary(), rows = scRows(), root = h("div.scorecard");
  root.append(masthead("How Bluebird is doing", clock(nowDate(), model.where().tz)), h("div.between.title-row", h("h1.title-xl", "Scorecard"), h("span.sc-owl", bird("owl", 44))));
  if (str(s.headline)) root.append(h("p.sc-head.serif", str(s.headline)));
  if (str(s.sub)) root.append(h("p.sc-sub", str(s.sub)));
  if (!rows.some((r) => r.id === "questions")) root.append(quiet("Nothing has been scored yet. Each forecast is scored once its time is up.", "owl"));
  root.append(h("div.card.sc-js", ...rows.map(scRow)), h("div.card.sc-mores", ...scMore()));
  return root;
};

/** One judgment's page: the verdict again, then its short list; the data is in folds. */
VIEWS.score = (id) => {
  const page = SC_PAGES[id] ? id : "how", j = scJudgment(page), root = h("div.scorecard.sc-page", { "data-page": page });
  root.append(h("a.back", { href: "#scorecard" }, icon("back", 18), "Scorecard"), h("h1.title-xl", SC_PAGES[page]));
  if (j) root.append(h("div.sc-top", h("div", h("p.sc-head.serif", str(j.verdict)), str(j.evidence) ? h("p.sc-sub", str(j.evidence)) : null), str(j.num) ? h("span.sc-num", h("b", str(j.num)), h("span", str(j.unit))) : null));
  root.append(h("div.sc-body", ...({ questions: questionsPart, calls: callsPart, timing: () => wordsPart(obj(scCard().words)), warnings: () => watchPart(obj(scCard().watch)), models: modelsPart, team: teamPart,
    misses: missPart, kville: () => [kvilleReplay() || quiet("No nights to show yet.", "owl")], how: howPart }[page]()).flat().filter(Boolean)));
  setTimeout(focusAsked, 0);
  return root;
};

/** What it got wrong, newest first: what was said, what happened, and how the official forecast did when one was saved. */
function missPart() {
  const proof = scCard(), list = arr(proof.misses).filter((m) => m && str(m.said)), n = isNum(proof.miss_count) ? proof.miss_count : list.length;
  if (!list.length) return [quiet("Nothing yet.", "owl")];
  const row = (m) => h("div.miss", h("div.small", str(m.day)), h("div.miss-said", plainPlaces(m.said)), h("p", h("strong", str(m.happened)), str(m.official) ? " " + m.official : ""));
  return [h("div.card.miss-card", ...list.slice(0, 8).map(row)), list.length > 8 ? scFold("Older ones", String(list.length - 8), ...list.slice(8).map(row)) : null,
    n > list.length ? h("p.small", "The newest " + list.length + " of " + n + ".") : null];
}

/** One scored event as a line: the question, which part of it, `said` (what was said and what happened) and a mark. A tap opens
 * everyone's numbers for it. A morning briefing asks the same thing every day, so its line is the event itself. */
function scoredRow(c, all, said, tone, word) {
  const part = plainPlaces(c.wording).split(/: | \((?:the Standing|midnight|7 pm|8 am)/)[0].replace(/\.$/, ""), own = c.auto && part;
  return h("details.sc-q", { "data-case": c.case }, h("summary", h("div", h("div.q", own ? part : cap(str(c.question))), !own && part && all.some((x) => x !== c && x.case === c.case) ? h("div.sc-part", part) : null, h("div.small", said)),
    h("span.tag.tone-" + (tone === "none" ? "blue" : tone), word), icon("chevron", 16)), caseScoreCard(c));
}
/** Every question: what was said, what happened, right or wrong. */
function questionRow(c, i, all) {
  const m = SC_MARK[c.mark] || { tone: "none", word: outcomeWord(c) }, pct = isNum(c.team_pct) ? c.team_pct : c.quick_pct;
  return scoredRow(c, all, (isNum(pct) ? "Said " + pct + "%. " : "") + (str(c.measured) || outcomeWord(c)) + ".", m.tone, m.word);
}
function questionsPart() {
  const cases = payload("scorecard/cases/latest"), all = arr(cases.cases).filter((c) => c && c.case), list = all.filter((c) => !c.auto), autos = all.filter((c) => c.auto), root = [];
  root.push(list.length ? scList(...list.map(questionRow)) : quiet("No question has been scored yet. Each one is scored once its window ends.", "owl"));
  const waiting = unscoredList("Not scored yet", arr(cases.waiting), waitLine), never = unscoredList("Can't be scored", arr(cases.unscored), (u) => str(u.why)), trips = tripReceipts(arr(scCard().trips));
  const count = (rows) => String(new Set(rows.map((u) => str(u.case) || str(u.question))).size);
  if (waiting) root.push(scFold("Not scored yet", count(arr(cases.waiting)), waiting));
  if (trips) root.push(scFold("Your trips", String(arr(scCard().trips).length), trips));
  if (autos.length) root.push(scFold("The morning briefings", String(autos.length), scList(...autos.map(questionRow)),
    isNum(cases.auto_unscored) && cases.auto_unscored ? h("p.small", cases.auto_unscored + " more morning forecasts couldn't be checked against any record.") : null));
  if (never) root.push(scFold("Can't be scored", count(arr(cases.unscored)), never));
  const seasons = arr(scCard().seasons).filter((s) => s && str(s.questions));
  if (seasons.length > 1) root.push(scFold("Season by season", null, ...seasons.map((s) => h("div.sc-season", h("strong", str(s.label)), h("p", str(s.questions))))));
  return root;
}

/** The final number on each scored event beside the computers' starting number, and how the Chief's calls add up. */
function callsPart() {
  const j = obj(scJudgment("calls")), rows = arr(payload("scorecard/cases/latest").cases).filter((c) => c && str(c.verdict)), root = [];
  if (isNum(j.closer)) root.push(h("div.card.sc-tally", scPicture(j), h("div.sc-key", ...[["green", "Closer", j.closer], ["none", "The same", j.same], ["red", "Further off", j.further]].map(([t, w, n]) => h("span", h("i.sc-dot." + t, { "aria-hidden": "true" }), w + " ", h("b", String(n)))))));
  const word = (v) => (/^closer/.test(v) ? ["green", "Closer"] : /^further/.test(v) ? ["red", "Further off"] : ["none", "The same"]);
  root.push(rows.length ? scList(...rows.map((c) => scoredRow(c, rows, "Bluebird " + c.team_pct + "%, computers " + c.baseline_pct + "%. " + outcomeWord(c) + ".", ...word(c.verdict)))) : quiet("No final call has been scored yet.", "owl"));
  const roles = arr(payload("scorecard/records/latest").roles), chief = roles.find((r) => r.id === "chief"), arguing = roles.find((r) => r.id === "arguing");
  if (chief) root.push(scFold("Every forecast, updates included", null, ...arr(chief.lines).map((l) => h("p", str(l)))));
  if (arguing) root.push(scFold(str(arguing.name), arguing.early ? "Too few to judge" : null, h("p.small", str(arguing.job)), ...arr(arguing.lines).map((l) => h("p", str(l)))));
  return root;
}

/** Every model, closest first, for one place and season; a tap opens its highs, lows and lean. Then this winter's live scores. */
function modelsPart() {
  const m = obj(scSummary().models), tz = model.where().tz, root = [];
  const place = obj(m.cells)[state.scPlace] ? state.scPlace : m.place, season = obj(obj(m.cells)[place])[state.scSeason] ? state.scSeason : str(m.season) || seasonNow(tz), x = obj(obj(obj(m.cells)[place])[season]);
  const chips = (label, key, rows, on) => h("div.chips.sc-seasons", { role: "group", "aria-label": label }, ...rows.map((r) => h("button.chip", { type: "button", ["data-" + key]: r.id, "aria-pressed": String(r.id === on), onclick: () => { state[key === "place" ? "scPlace" : "scSeason"] = r.id; render(false); } }, r.name)));
  if (arr(x.models).length) {
    const top = Math.max(...x.models.map((r) => r.off_f));
    root.push(h("div.sc-pick", chips("Place", "place", arr(m.places), place), chips("Season", "season", arr(m.seasons), season)), h("p.sc-lead.serif", str(x.line)),
      scList(...x.models.map((r, i) => h("details.sc-q.sc-model", { "data-model": r.id }, h("summary", h("div", h("div.between", h("span.q", (i + 1) + ". " + str(r.name)), h("span.sc-off", str(r.off))), h("span.bar-track", h("span.bar-fill" + (i ? "" : ".best"), { style: { width: 100 * r.off_f / top + "%" } }))), icon("chevron", 16)),
        h("div.sc-facts", h("div.between", h("span", "Highs, typical miss"), h("strong", str(r.highs))), h("div.between", h("span", "Lows, typical miss"), h("strong", str(r.lows))), h("p", str(r.lean)), h("p.small", str(r.near)))))),
      h("p", str(x.best)), h("p.small.sc-note", str(m.caution)));
  } else root.push(quiet("The models' record isn't here yet.", "owl"));
  const days = arr(scCard().tiles).find((t) => t && t.id === "days"), word = SEASON_WORD[season], live = arr(scCard().seasons).filter((s) => s && s.board && (!word || str(s.label).toLowerCase().startsWith(word)));
  for (const s of live) root.push(scFold(str(s.label) + ", live", s.board.days + (s.board.days === 1 ? " day" : " days") + (s.board.early ? ", too few to rank" : ""), s === arr(scCard().seasons)[0] && days ? h("p", str(days.line)) : null, boardCard(s.board)));
  const arch = archiveCards(tz, word ? season : null);
  if (arch.length) root.push(scFold("Against the usual weather for the date", null, h("div.stack", ...arch)));
  const others = arr(payload("scorecard/records/latest").others);
  if (others.length) root.push(scFold("Everyone on record", String(others.length), ...others.map((o) => h("div.rec-cell", h("strong", str(o.name)), h("div.small", [str(o.line), str(o.beside)].filter(Boolean).join(" "))))));
  if (str(m.how)) root.push(scFold("How the models are scored", null, h("p", str(m.how))));
  return root;
}

function howPart() {
  const r = payload("scorecard/records/latest"), cases = payload("scorecard/cases/latest"), use = model.usage();
  const secs = [["The record", [str(r.record)]], ["Right or wrong", [str(cases.line), str(cases.note), str(scCard().note)]], ["Judging the team", [str(r.why), str(r.note), str(payload("scorecard/seats/report").note)]], ["Judging the models", [str(obj(scSummary().models).how), str(obj(scSummary().models).caution)]], ["What it costs to run", [str(use)]]];
  return secs.map(([t, ls]) => [t, ls.filter(Boolean)]).filter(([, ls]) => ls.length).flatMap(([t, ls], i) => [sect(i + 1, t), h("div.card.sc-how", ...ls.map((l) => h("p" + (t === "What it costs to run" ? ".sc-use" : ""), l)))]);
}

/** Finished trips: what was said, what was measured. The full receipt is on the trip under Plans. */
function tripReceipts(list) {
  if (!list.length) return null;
  return h("div.card.watch-list.sc-trips", h("div.eyebrow", "Your trips"), ...list.map((t) => h("div.sc-trip", { "data-plan": str(t.plan) }, h("strong", str(t.title)),
    ...arr(t.rows).map((r) => h("p", "Said " + r.pct + (r.one_day ? "% on the likeliest day for " : "% for ") + str(r.what) + ". " + (r.happened === null ? "No report came in." : "It got " + str(r.measured) + "."))),
    !arr(t.rows).length ? h("p", "No rough weather was forecast and none was measured.") : null, t.complete ? null : h("p.small", "Still waiting on a report."))));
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
  const root = [];
  if (!arr(w.kinds).length && !str(w.moves)) return [quiet("No sentence has been checked yet. Each one is checked once its hours are over.", "owl")];
  if (arr(w.kinds).length) root.push(h("div.card.word-kinds", ...w.kinds.map((k) => h("div.between", h("span", str(k.label), str(k.off) ? h("div.small", str(k.off)) : null), h("strong", k.right + " of " + k.n)))));
  if (arr(w.quotes).length) root.push(scFold("Sentence by sentence", String(arr(w.quotes).length), str(w.line) ? h("p.small", str(w.line)) : null, h("div.card.word-quotes", ...arr(w.quotes).map((q) => h("div.miss", h("div.between", h("span.small", str(q.day)), h("span.tag." + (q.right ? "tone-green" : "tone-red"), q.right ? "Held up" : "Wrong")),
    h("div.miss-said", "“" + plainPlaces(q.quote) + "”"), h("p", str(q.found)),
    model.briefing(str(q.case)) ? h("a.small-link", { href: "#briefing-" + q.case }, "Open the briefing ›") : null)))));
  if (str(w.moves)) root.push(scFold("How far the odds move", null, h("p.word-moves", str(w.moves))));
  const votes = str(scCard().votes);
  if (votes) root.push(h("p.sc-votes", votes));
  return root;
}

/** The daily watch: Heads-ups that came to nothing, and rough weather it never warned of. */
function watchPart(w) {
  const root = [];
  if (!str(w.line)) return [quiet("Nothing to grade yet.", "owl")];
  root.push(h("p", str(w.line) + (str(w.caught) ? " " + w.caught : "")));
  const tone = (u) => (u.came === true ? "tone-green" : u.came === false ? "tone-red" : "tone-blue");
  if (arr(w.missed).length) root.push(h("div.card.watch-list", h("div.eyebrow", "Came with no warning"), ...w.missed.map((m) =>
    h("div.between", h("span", cap(str(m.what)) + ", " + plainPlaces(m.place)), h("span.small", str(m.day))))));
  if (arr(w.heads_ups).length) root.push(h("div.card.watch-list", h("div.eyebrow", "Heads-ups sent"), ...w.heads_ups.map((u) =>
    h("div.between", h("span", cap(str(u.what)) + ", " + plainPlaces(u.place), h("div.small", "Sent " + str(u.day))), h("span.tag." + tone(u), str(u.state))))));
  if (arr(w.winters).length) root.push(scFold("Two past winters, replayed", null, h("div.card.watch-list", ...w.winters.map((x) => h("div", h("strong", str(x.name)), h("p", str(x.line)))), h("p.small", "Durham's warning lines were chosen on these same winters, so real life may be a little worse."))));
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

/** One place or kind of weather: a line a forecaster once it has a result; before that, one line a count. */
function recCell(who) {
  const out = who.filter((w) => str(w.result)).map((w) => h("div.between", h("span", str(w.name)), h("span.small", str(w.result) + " " + w.stretches + " checked"))), rest = who.filter((w) => !str(w.result));
  for (const n of [...new Set(rest.map((w) => w.stretches))]) out.push(h("div.small", n + " checked: " + rest.filter((w) => w.stretches === n).map((w) => str(w.name)).join(", ") + "."));
  return out.length ? out : [h("div.small", "None checked yet.")];
}

/** Each member: what it has done so far and how full its count is; a tap opens its record. No one is ranked before the count is
 * full (bb.recordcard, ops/prereg/forecaster-records.md). Then the cuts, the cost and each one's work in the briefings. */
function teamPart() {
  const r = payload("scorecard/records/latest"), team = arr(scSummary().team), by = new Map(arr(r.forecasters).map((f) => [f.who, f])), roles = new Map(arr(r.roles).map((x) => [x.id, x])), seats = new Map(arr(payload("scorecard/seats/report").seats).map((s) => [s.seat, s]));
  if (!arr(r.forecasters).length) return [seatReport()];
  const list = team.length ? team : arr(r.forecasters).map((f) => ({ who: f.who, name: f.name, did: str(f.line), stretches: f.stretches, needs: f.needs, shown: f.shown })), root = [];
  root.push(h("div.card.sc-list.sc-team", ...list.map((t) => {
    const f = obj(by.get(t.who)), role = roles.get(t.who), seat = seats.get(t.who), full = isNum(t.needs) && t.needs > 0;
    return h("details.sc-q", { "data-who": str(t.who) }, h("summary", h("span.sc-ring" + (full ? "" : ".none"), { style: "--p: " + (full ? Math.min(100, 100 * t.stretches / t.needs) : 0) + "%" }, bird(SEAT_BIRD[t.who] || "bluebird", 38)),
      h("div", h("div.q", str(t.name)), h("div.small", str(t.result) || str(t.did))), full && !t.shown ? h("span.small.sc-count", t.stretches + " of " + t.needs) : null, icon("chevron", 16)),
    h("div.sc-facts", str(t.job) ? h("p", str(t.job)) : null,
      ...arr(f.results).map((x) => h("p", str(x))),
      ...arr(f.strengths).map((x) => h("div.rec-strength", h("div.between", h("strong", str(x.what)), h("span.tag." + (x.state === "held up" ? "tone-green" : x.state === "early sign" ? "tone-blue" : "tone-red"), cap(str(x.state)))), h("div.small", str(x.line)))),
      str(f.echo) ? h("p", str(f.echo)) : null, t.who === "chief" ? h("p.small", "Counting every update of each forecast:") : null, ...(role ? arr(role.lines).map((l) => h("p", str(l))) : []), role && role.early ? h("p.small", "Too few to judge.") : null,
      str(f.line) ? h("p.small", [str(f.line), str(f.model)].filter(Boolean).join(" ")) : null, seat ? h("p.small", seatFacts(seat)) : null));
  })), h("p.small.sc-note", "The ring fills as each one is checked. " + str(r.why)));
  const extra = [...seats.values()].filter((x) => !list.some((t) => t.who === x.seat));
  if (extra.length) root.push(scFold("Also at work", String(extra.length), ...extra.map((x) => h("div.rec-cell", h("strong", str(x.name)), h("div.small", seatFacts(x))))));
  const cuts = arr(r.cuts).filter((c) => arr(c.rows).length), cut = cuts.find((c) => c.id === state.scCut) || cuts[0];
  if (cut) root.push(scFold("By place, weather and days ahead", null, h("div.chips.sc-seasons", { role: "group", "aria-label": "Compare by" }, ...cuts.map((c) =>
    h("button.chip", { type: "button", "data-cut": str(c.id), "aria-pressed": String(c === cut), onclick: () => { state.scCut = c.id; render(false); } }, str(c.title)))),
    h("div.card.watch-list.rec-cut", h("p.small", "Stretches of weather checked so far. " + (arr(r.forecasters).some((f) => f.shown) ? "" : "Results show once there are enough.")),
      ...cut.rows.map((x) => h("div.rec-cell", { "data-value": str(x.id) }, h("div.between", h("span", h("strong", str(x.label)), str(x.places) ? h("div.small", str(x.places)) : null), h("span.small", x.waiting ? x.waiting + (x.waiting === 1 ? " answer" : " answers") + " waiting" : "")),
        ...recCell(arr(x.who)))))));
  const arguing = roles.get("arguing"), cost = obj(r.cost);
  if (arguing) root.push(scFold(str(arguing.name), arguing.early ? "Too few to judge" : null, h("p.small", str(arguing.job)), ...arr(arguing.lines).map((l) => h("p", str(l)))));
  if (str(cost.line)) root.push(scFold("What each one costs", null, h("div.rec-cost", h("p", str(cost.line)), ...arr(cost.rows).map((c) =>
    h("div.between", h("span", str(c.name)), h("span.small", c.share_pct + "% of the usage" + (isNum(c.minutes) ? ", " + c.minutes + (c.minutes === 1 ? " minute" : " minutes") : "")))))));
  return root;
}
function seatFacts(s) {
  const out = ["Worked " + s.runs + (s.runs === 1 ? " run." : " runs.")];
  if (s.moves) out.push("Proposed " + s.moves + (s.moves === 1 ? " change" : " changes") + ": the Chief kept " + s.kept + " and overruled " + s.overruled + ".");
  if (s.stands || s.challenged) out.push("The Red Team let " + s.stands + " stand and challenged " + s.challenged + ".");
  return out.join(" ");
}

function seatReport() {
  const r = payload("scorecard/seats/report");
  const seats = arr(r.seats).filter((s) => s && s.seat);
  const box = h("div.seat-report");
  if (!seats.length) { box.append(h("p.empty", "No seat has worked a scored run yet.")); return box; }
  for (const s of seats) {
    box.append(h("div.sr-row", { "data-seat": s.seat }, h("div.disc", bird(SEAT_BIRD[s.seat] || "bluebird", 34)),
      h("div.sr-body",
        h("span.seat-name", str(s.name)),
        h("div.small", seatFacts(s)))));
  }
  if (str(r.note)) box.append(h("p.small.sc-note", str(r.note)));
  return box;
}
