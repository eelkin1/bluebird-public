/* ------------------------------------------------------------------ Scorecard tab
 * Three parts, reachable by the segmented control: Live calls (scorecard/cases/latest: each scored question, what
 * every source said against what happened, then the questions still waiting and those that can't be scored, with why), Replays (scorecard/season/archive skill bars, K-ville backtest from
 * kville/track/record and scorecard/kville/reliability) and Seats (scorecard/seats/report). Usage line at the foot.
 * Numbers come from the cards; the page only rounds skill to two decimals and lead hours to whole hours.
 */
const SOURCE_WORD = { wn3: "WeatherNext", baseline: "Computer models (Bluebird's mix)", nbm: "National Blend of Models", members: "Each computer model on its own" };
const PLACE_WORD = { KRDU: "Raleigh-Durham", KBOS: "Boston", KVILLE: "K-ville", KEWR: "Newark" };
const KIND_WORD = { temp_min: "lows", temp_max: "highs", precip: "rain", snow: "snow" };
const SEASON_WORD = { DJF: "winter", MAM: "spring", JJA: "summer", SON: "autumn" };
function seasonNow(tz) { const m = +ymdIn(tz).slice(5, 7); return ["DJF", "DJF", "MAM", "MAM", "MAM", "JJA", "JJA", "JJA", "SON", "SON", "SON", "DJF"][m - 1]; }
const fmtSkill = (v) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(2);

VIEWS.scorecard = () => {
  const tz = model.where().tz;
  const cases = payload("scorecard/cases/latest");
  const root = h("div.scorecard");
  root.append(masthead("Ledger · live calls and replays", clock(nowDate(), tz)));
  root.append(h("div.between.title-row", h("h1.title-xl", "Scorecard"), h("span.sc-owl", bird("owl", 44))));
  const seg = h("div.segctl");
  for (const [id, label] of [["sc-live", "Live calls"], ["sc-replays", "Replays"], ["sc-seats", "Forecasters"]]) {
    seg.append(h("button", { type: "button", "data-to": id, "aria-current": (state.scTab || "sc-live") === id ? "true" : null, onclick: (ev) => {
      state.scTab = id;   // the selected part survives a redraw (step 1 F2 1.3)
      for (const b of ev.currentTarget.parentElement.children) b.removeAttribute("aria-current");  // the live row, not this render's copy
      ev.currentTarget.setAttribute("aria-current", "true");
      const t = document.getElementById(id); if (t) t.scrollIntoView({ behavior: "smooth", block: "start" });
    } }, label));
  }
  root.append(seg);
  if (str(cases.line)) root.append(h("p.sc-lead.serif", str(cases.line)));

  // Live calls
  root.append(h("div", { id: "sc-live" }, sect(1, "Live calls")));
  const all = arr(cases.cases).filter((c) => c && c.case);
  const list = all.filter((c) => !c.auto), autos = all.filter((c) => c.auto);
  if (!list.length) root.append(quiet("No question has been scored yet. Each one is scored once its window ends.", "owl"));
  const box = h("div.stack");
  for (const c of list) box.append(caseScoreCard(c));
  root.append(box);
  const late = unscoredList("Not scored yet", arr(cases.waiting), waitLine);
  const never = unscoredList("Can't be scored", arr(cases.unscored), (u) => str(u.why));
  if (late) root.append(late);
  if (never) root.append(never);
  if (autos.length) root.append(h("details.card.fold.sc-auto", h("summary", h("span", "The morning briefings, scored (" + autos.length + ")"), icon("chevron", 16)),
    h("div.stack.fold-body", ...autos.map(caseScoreCard),
      isNum(cases.auto_unscored) && cases.auto_unscored ? h("p.small", cases.auto_unscored + " more morning forecasts couldn't be checked against any record.") : null)));
  if (str(cases.note)) root.append(h("p.small.sc-note", str(cases.note)));

  // Replays
  root.append(h("div", { id: "sc-replays" }, sect(2, "Replays")));
  const rep = h("div.stack");
  const arch = archiveCards(tz);
  for (const c of arch.slice(0, 2)) rep.append(c);
  if (arch.length > 2) rep.append(h("details.card.fold.more-arch", h("summary", h("span", "More places (" + (arch.length - 2) + ")"), icon("chevron", 16)),
    h("div.stack.fold-body", ...arch.slice(2))));
  const kv = kvilleReplay();
  if (kv) rep.append(kv);
  if (!rep.childNodes.length) rep.append(h("p.empty", "Replays show here once the archive has been scored."));
  root.append(rep);

  // Seats
  root.append(h("div", { id: "sc-seats" }, sect(3, "Forecasters")));
  root.append(seatReport());
  const use = model.usage();
  if (use) root.append(h("p.small.sc-use", use));
  setTimeout(focusAsked, 0);
  return root;
};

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

/** Skill bars for this season's archive rows (each place and kind), sources sorted best first, 90% range as a whisker. */
function archiveCards(tz) {
  const a = payload("scorecard/season/archive");
  const season = seasonNow(tz);
  let rows = arr(a.archive).filter((r) => r && r.season === season);
  if (!rows.length) rows = arr(a.archive).slice(0, 2);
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
