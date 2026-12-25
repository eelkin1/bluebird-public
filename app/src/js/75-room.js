/* ------------------------------------------------------------------ The forecasters' debate (#room-<case>)
 * The chain first: one number, from the models through each forecaster to the Chief. Everyone's notes are folded under it:
 * who worked the case and what each said: the seats perched on a wire (gut number or "no move"), the seats not on
 * this case, "How X% became Y%" drawn from the card's path steps, then one card per seat (memo summary, moves with
 * the Chief's and the Red Team's verdicts, evidence) and the Chief's own card. Every number is from desk/<case>/<run>.
 */
const DEBATERS = ["local-analyst", "ensemble-analyst", "mesoscale-analyst", "observations-analyst", "red-team", "wildcard"];
const SHORT_NAME = { "local-analyst": "Local", "ensemble-analyst": "Ensemble", "mesoscale-analyst": "Mesoscale",
  "observations-analyst": "Observations", "red-team": "Red Team", wildcard: "Wildcard", chief: "Chief" };
const SEAT_WORD = { "mesoscale-analyst": "Storm-scale forecaster", "observations-analyst": "Observations forecaster", "local-analyst": "Local forecaster",
  "ensemble-analyst": "Ensemble forecaster", "red-team": "Red Team", wildcard: "Wildcard" };
const EVIDENCE_WORD = { observed: "Observed", model: "Model", judgment: "Judgment", history: "History", expert: "Expert" };

function leadEvent(room) { const e = arr(room.events)[0]; return e ? str(e.event) : ""; }
function seatGut(s, ev) { const g = arr(s.gut).find((x) => x && x.event === ev) || arr(s.gut)[0]; return g && isNum(g.pct) ? g.pct : null; }
function redVerdict(room) {
  const v = str(room.red_team && room.red_team.verdict);
  const m = /^Verdict:\s*([A-Za-z-]+)/.exec(v);
  return m ? m[1].toLowerCase() : "";
}
/** The tag under a bird on the wire. */
function wireTag(s, room) {
  if (!s.filed) return { text: "didn't file", tone: "amber" };
  if (s.seat === "red-team") { const v = redVerdict(room); return { text: v ? "says " + v : "challenged", tone: "blue" }; }
  const g = seatGut(s, leadEvent(room));
  if (arr(s.moves).length) return { text: g != null ? "gut " + g + "%" : "moved", tone: "rust" };
  return { text: "no move", tone: "blue" };
}

/** The number they argued about: the first one a forecaster moved, else the first anyone put a number on, else the first. */
function arguedEvent(room) {
  const evs = arr(room.events).filter((e) => e && e.event && isNum(e.team_pct)), any = (f) => evs.find((e) => arr(room.seats).some((s) => arr(s[f]).some((x) => x && x.event === e.event)));
  return any("moves") || any("gut") || evs[0] || null;
}
/** A forecaster's number, with what it is the chance of (the first event, the one their notes put a number on). */
const seatFigure = (room, v, id) => h("div.brow-fig", figure(v + "%", "s"), h("div.small.fig-of", chanceOf(arr(room.events).find((e) => e && e.event === id) || (id ? null : arr(room.events)[0]))));
/** Which arguments moved the number, and what each was worth alone: "Radiational decoupling, 75% on its own." */
function movers(room, ev) {
  return arr(room.seats).flatMap((s) => arr(obj(s).moves)).filter((m) => m && m.event === ev.event && m.accepted && isNum(m.alone_pct))
    .map((m) => (str(m.mechanism) || str(m.code)) + ", " + m.alone_pct + "% on its own.").join(" ");
}
/** The debate about one number as a chain (step 4 Q4, item 2.9): where the models started, each forecaster's own estimate
 * with an arrow against it and one line, what the Chief did. A name opens that forecaster's notes. Numbers are the card's. */
function chainFor(room, ev) {
  const path = arr(room.path).find((p) => p && p.event === ev.event), steps = path ? arr(path.steps).filter((s) => isNum(s.pct)) : [];
  if (!steps.length || !isNum(ev.team_pct)) return null;
  const base = steps[0].pct, final = ev.team_pct, silent = [];
  const node = (cls, pct, who, line, note) => h("li.c-node." + cls, h("span.c-pct", pct), h("div", who, line ? h("div.small", line) : null, note ? h("div.small.c-note", note) : null));
  const ol = h("ol.chain", node("base", base + "%", h("b", "Computer models"), "Where the forecasters start"));
  for (const s of arr(room.seats).filter((x) => x && DEBATERS.includes(x.seat))) {
    const g = arr(s.gut).find((x) => x && x.event === ev.event && isNum(x.pct)), m = arr(s.moves).find((x) => x && x.event === ev.event);
    if (!g && !m && !(s.seat === "red-team" && s.filed)) { silent.push(SEAT_WORD[s.seat]); continue; }
    const dir = !g || g.pct === base ? "same" : g.pct < base ? "down" : "up";
    const name = h("button.c-who", { type: "button", "data-open-seat": s.seat, "aria-label": SEAT_WORD[s.seat] + ": open their notes" }, SEAT_WORD[s.seat],
      dir === "same" ? null : h("span.c-arrow", { "aria-hidden": "true" }, dir === "down" ? "↓" : "↑"));
    const why = m && !m.accepted ? str(m.reason) : "";
    ol.append(node(dir, g ? g.pct + "%" : "·", name, firstSentences(s.memo_summary, 1),
      m ? (m.accepted ? "Asked for a change; it went in." : "Asked for a change; it was turned down" + (why ? ": " + why : ".")) : ""));
  }
  const dec = arr(obj(room.chief).decisions).filter((d) => d && d.event === ev.event), took = dec.filter((d) => d.accepted).length;
  ol.append(node("final", final + "%", h("b", "Chief, the final number"), final === base
    ? took ? "Took " + took + " of " + dec.length + " changes; the number came out the same." : dec.length ? "Kept the models' number." : "Kept the models' number: nobody asked for a change."
    : "Took " + took + " of " + dec.length + (dec.length === 1 ? " change." : " changes."),
    [movers(room, ev), steps.some((s) => s.kind === "cap") ? "The limit on how far the team can move a number set it at " + final + "%." : ""].filter(Boolean).join(" ")));
  return h("div.chain-box", ol, silent.length ? h("p.small", "No number of their own on this: " + silent.join(", ") + ".") : null);
}
VIEWS.room = (id) => {
  const room = model.room(id), b = model.briefing(id);
  const root = h("div.room");
  root.append(h("div.between.room-top", h("a.back", { href: "#briefing-" + id }, "‹ Briefing"), outcomeTag(id)));
  if (!room) { root.append(h("p.empty", "The forecasters' debate for this case isn't here yet. It appears when they publish the briefing.")); return root; }
  const tz = model.where().tz, lead = arguedEvent(room), chain = lead && chainFor(room, lead);
  root.append(h("div.eyebrow", "The forecasters' debate · briefed " + dayLabel(room.issued_utc || (b && b.issued), tz) + (room.night_desk ? " · overnight" : "")));
  root.append(h("h1.b-title.serif", plainPlaces(cap(str(room.question))) || id));
  const paths = roomPaths(room), mainPath = lead && arr(room.path).find((p) => p && p.event === lead.event);
  if (chain) {
    root.append(h("p.chain-q", plainPlaces(cap(str(lead.wording)))));
    const steps = arr(mainPath.steps).filter((s) => isNum(s.pct));
    if (steps.length > 2) root.append(pathChart(steps));
    root.append(chain);
  }
  root.append(roomActions(id, room));
  const keep = new Set(requestsShown().map((r) => r.id));
  const mine = requestRows().filter((r) => ((r.target && r.target.case === id) || r.case === id) && (r.status === "done" || keep.has(r.id)));
  if (mine.length) root.append(sect(1, "Your requests"), h("div.card.req-box", ...mine.slice(0, 5).map(requestRow)));

  const list = h("div.seat-list");
  for (const s of arr(room.seats)) list.append(seatCard(s, room, id));
  list.append(chiefCard(room, b));
  const others = paths.filter((p) => !chain || p !== mainPath);
  root.append(h("details.fold.card.notes", { id: "room-notes", open: chain ? null : "" }, h("summary", h("span.serif", "Everyone's notes"), icon("chevron", 16)),
    h("div.fold-body", wireScene(room), ...others.map((p) => pathSection(p, 0)), list)));
  return root;
};
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-open-seat]"), f = $("room-notes");
  if (!b || !f) return;
  f.open = true; f.__user = true;
  const c = f.querySelector('.seat-card[data-seat="' + b.dataset.openSeat + '"]');
  if (c) c.scrollIntoView({ block: "center" });
});

function outcomeTag(id) {
  const parts = scoredParts(id);
  if (!parts.length) return null;
  const w = scoredWord(parts), one = parts.length === 1 ? parts[0] : {}, said = isNum(one.team_pct) ? one.team_pct : one.quick_pct;
  return h("span.tag." + (w.happened ? "tone-red" : "tone-green"), w.word + (isNum(said) ? " · we said " + said + "%" : ""));
}

/** The seats on a sagging wire; the Chief on the pole; absent debaters in a strip underneath. */
function wireScene(room) {
  const seats = arr(room.seats).filter((s) => s && s.seat);
  const crowded = seats.length >= 5;
  const scene = h("div.wire-scene" + (crowded ? ".crowded" : ""), { role: "img", "aria-label": "Seats on this case: " + seats.map((s) => s.name).join(", ") });
  const svg = svgEl("svg", { class: "wire", viewBox: "0 0 100 60", preserveAspectRatio: "none", "aria-hidden": "true" });
  // Two strands from the left edge to the pole at 88%, sagging in the middle.
  svg.append(svgEl("path", { d: "M0 24 Q44 50 88 24", class: "strand" }), svgEl("path", { d: "M0 28 Q44 56 88 28", class: "strand thin" }));
  svg.append(svgEl("rect", { x: 87, y: 22, width: 2, height: 38, class: "pole" }), svgEl("rect", { x: 84, y: 22, width: 8, height: 1.4, class: "pole" }));
  scene.append(svg);
  const curveY = (t) => (1 - t) * (1 - t) * 24 + 2 * t * (1 - t) * 50 + t * t * 24; // viewBox units, height 60
  seats.forEach((s, i) => {
    const t = (i + 1) / (seats.length + 1);
    const x = 88 * t, y = curveY(t) / 60 * 100;
    const tag = wireTag(s, room);
    scene.append(h("div.perch" + (s.filed ? "" : ".absent"), { style: { left: x + "%", top: y + "%" }, "data-seat": s.seat },
      h("div.perch-bird", bird(SEAT_BIRD[s.seat] || "bluebird", 46, i % 2 === 1)),
      h("div.perch-name", SHORT_NAME[s.seat] || s.name),
      h("span.tag.tone-" + tag.tone, tag.text)));
  });
  scene.append(h("div.perch.chief", { style: { left: "88%", top: "40%" } }, h("div.perch-label", "Chief"), h("div.perch-bird", bird("bluebird", 50, true))));
  const here = new Set(seats.map((s) => s.seat));
  const away = DEBATERS.filter((s) => !here.has(s));
  if (away.length) {
    const strip = h("div.away", h("span.small", "Not on this case"));
    for (const s of away) strip.append(h("span.away-bird", { title: SHORT_NAME[s] }, bird(SEAT_BIRD[s], 24)));
    scene.append(strip);
  }
  if (!crowded) return scene;
  const legend = h("ol.wire-legend");
  seats.forEach((s, i) => {
    const tag = wireTag(s, room);
    legend.append(h("li" + (s.filed ? "" : ".absent"), { "data-seat": s.seat }, h("span.wl-bird", bird(SEAT_BIRD[s.seat] || "bluebird", 26, i % 2 === 1)),
      h("span.wl-name", SHORT_NAME[s.seat] || s.name), h("span.tag.tone-" + tag.tone, tag.text)));
  });
  return h("div.wire-wrap", scene, legend);
}

/** The paths worth drawing: every event whose number moved off the baseline, else the first event. */
function roomPaths(room) {
  const ps = arr(room.path).filter((p) => p && arr(p.steps).length >= 2);
  const moved = ps.filter((p) => arr(p.steps).some((s) => s.kind !== "baseline" && s.kind !== "team") || p.steps[0].pct !== p.steps[p.steps.length - 1].pct);
  return moved.length ? moved : ps.slice(0, 1);
}
function pathSection(p, n) {
  const steps = arr(p.steps).filter((s) => isNum(s.pct));
  const first = steps[0], last = steps[steps.length - 1];
  const moved = first.pct !== last.pct || steps.length > 2;
  const title = !moved ? "Why it stayed at " + first.pct + "%" : first.pct === last.pct ? "How " + first.pct + "% stayed " + last.pct + "%" : "How " + first.pct + "% became " + last.pct + "%";
  const box = h("div.path-box");
  box.append(n ? sect(n, title) : h("h3.path-t.serif", title));
  box.append(pathChart(steps));
  const lines = h("ol.path-steps");
  for (const s of steps) lines.append(h("li", { "data-kind": s.kind }, h("span.ps-dot"), h("span", str(s.label)), h("span.ps-v", s.pct + "%")));
  box.append(lines);
  if (!moved) box.append(h("p.small", "No seat moved the number, so the team's number is the models' baseline."));
  if (str(p.wording)) box.append(h("p.small.path-w", plainPlaces(p.wording)));  // no "E1: " (step 1 F2 1.2)
  return box;
}
/** Baseline dot (blue), each move dashed up or down to its number alone (rust), the cap back down, the team dot (ink). */
function pathChart(steps) {
  const W = 340, H = 130, padX = 22, top = 26, bot = 100;
  const max = Math.max(10, ...steps.map((s) => s.pct)) * 1.15;
  const x = (i) => padX + (W - 2 * padX) * (steps.length === 1 ? 0.5 : i / (steps.length - 1));
  const y = (v) => bot - (bot - top) * v / max;
  const svg = svgEl("svg", { class: "path-chart", viewBox: `0 0 ${W} ${H}`, role: "img",
    "aria-label": steps.map((s) => s.label + " " + s.pct + "%").join(", ") });
  svg.append(svgEl("line", { x1: 0, x2: W, y1: bot, y2: bot, class: "axis" }));
  for (let i = 1; i < steps.length; i++) {
    const s = steps[i];
    svg.append(svgEl("line", { x1: x(i - 1), y1: y(steps[i - 1].pct), x2: x(i), y2: y(s.pct), class: "seg seg-" + s.kind }));
  }
  steps.forEach((s, i) => {
    svg.append(svgEl("circle", { cx: x(i), cy: y(s.pct), r: s.kind === "team" || s.kind === "baseline" ? 5.5 : 4.5, class: "pt pt-" + s.kind }));
    const t = svgEl("text", { x: x(i), y: s.kind === "move" ? y(s.pct) - 10 : bot + 18, class: "pv pv-" + s.kind, "text-anchor": "middle" });
    t.textContent = s.pct + "%";
    svg.append(t);
  });
  return svg;
}

/** One way in (13 doors to 1): the conversation about this briefing; name forecasters there to hear from them. */
function roomActions(id, room) {
  return h("div.acts", h("button.act.primary", { type: "button", onclick: () => openChat({ about: aboutOf("room-" + id) }) }, icon("chat", 18), h("span", "Ask about this")));
}

function seatCard(s, room, id) {
  const ev = leadEvent(room);
  const g = seatGut(s, ev);
  const tags = h("div.tags");
  if (!s.filed) tags.append(h("span.tag.tone-amber", "Didn't file"));
  const moves = arr(s.moves);
  if (s.filed && s.seat !== "red-team" && !moves.length) tags.append(h("span.tag.tone-blue", "No move"));
  for (const m of moves) {
    tags.append(h("span.tag." + (m.accepted ? "tone-green" : "tone-red"), m.accepted ? "Accepted" : "Overruled"));
    if (m.capped) tags.append(h("span.tag.tone-rust", "Scaled back by cap"));
    if (str(m.verdict)) tags.append(h("span.tag.tone-blue", "Red Team: " + str(m.verdict)));
  }
  if (s.seat === "red-team" && redVerdict(room)) tags.append(h("span.tag.tone-blue", "Verdict: " + redVerdict(room)));
  for (const d of arr(s.dissent)) if (isNum(d.gut_pct) && isNum(d.team_pct)) tags.append(h("span.tag.tone-rust", "Dissents: " + d.gut_pct + "% vs team " + d.team_pct + "%"));
  const body = h("div.seat-body",
    h("div.between", h("div.seat-name", str(s.name)), g != null ? seatFigure(room, g, (arr(s.gut).find((x) => x && x.event === leadEvent(room)) || arr(s.gut)[0]).event) : null),
    h("p.seat-memo", str(s.memo_summary) || (s.filed ? "" : "This seat didn't file a memo on this run.")));
  for (const m of moves) {
    body.append(h("div.move", h("span.move-mech", str(m.mechanism) || str(m.code)),
      h("span.small", [str(m.size), isNum(m.alone_pct) ? "alone " + m.alone_pct + "%" : "", str(m.target)].filter(Boolean).join(" · ")),
      str(m.about) ? h("span.small", str(m.about)) : null,
      !m.accepted && str(m.reason) ? h("span.small", "Chief: " + str(m.reason)) : null));
  }
  if (tags.childNodes.length) body.append(tags);
  const evid = arr(s.evidence);
  if (evid.length || arr(s.what_would_change).length || arr(s.gaps).length) {
    const fold = h("details.ev-fold", h("summary", "Evidence" + (evid.length ? " (" + evid.length + ")" : ""), icon("chevron", 14)));
    const chips = h("div.ev-list");
    for (const e of evid) chips.append(h("div.ev", h("span.ev-kind.k-" + str(e.kind), EVIDENCE_WORD[e.kind] || cap(str(e.kind))), h("span", str(e.text))));
    fold.append(chips);
    if (arr(s.what_would_change).length) fold.append(h("div.ev-sub", h("div.eyebrow", "What would change my mind"), ...arr(s.what_would_change).map((t) => h("p", str(t)))));
    if (arr(s.gaps).length) fold.append(h("div.ev-sub", h("div.eyebrow.amber", "What I couldn't check"), ...arr(s.gaps).map((t) => h("p.small", str(t)))));
    body.append(fold);
  }
  return h("div.seat-card" + (s.filed ? "" : ".absent"), { "data-seat": s.seat }, h("div.disc", bird(SEAT_BIRD[s.seat] || "bluebird", 34)), body);
}

function chiefCard(room, b) {
  const ch = obj(room.chief);
  const dec = arr(ch.decisions);
  const acc = dec.filter((d) => d.accepted).length, over = dec.length - acc;
  const team = arr(room.events)[0] && isNum(room.events[0].team_pct) ? room.events[0].team_pct : null;
  const lines = [];
  if (dec.length) lines.push("Kept " + acc + " of " + dec.length + " moves" + (over ? ", overruled " + over : "") + ".");
  else lines.push("No moves to weigh, so the team number is the models' baseline.");
  for (const n of arr(ch.notes)) lines.push(str(n));
  const body = h("div.seat-body",
    h("div.between", h("div.seat-name", "Chief"), team != null ? seatFigure(room, team) : null),
    ...lines.map((t) => h("p.seat-memo", t)));
  for (const d of dec.filter((x) => !x.accepted)) body.append(h("p.small", "Overruled " + (SHORT_NAME[d.seat] || d.seat) + ": " + str(d.reason)));
  body.append(h("div.tags", h("span.tag.tone-blue", b ? "Wrote the briefing" : "Ran the desk")));
  return h("div.seat-card.chief", { "data-seat": "chief" }, h("div.disc", bird("bluebird", 34)), body);
}
