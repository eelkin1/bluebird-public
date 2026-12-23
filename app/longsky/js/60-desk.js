bird = (name, size, flip) => { const n = lsBird(name, size); if (flip) n.style.transform = "scaleX(-1)"; return n; };

// ------------------------------------------------------------------ the perches
/** Where each drawing's feet are (share of its height and width); the swift has none and flies at its number. */
const LS_FEET = { wren: [0.87, 0.53], crow: [0.865, 0.55], heron: [0.955, 0.53], starling: [0.865, 0.57], magpie: [0.8, 0.57], hawk: [0.875, 0.57], owl: [0.89, 0.5], cardinal: [0.85, 0.57], bluebird: [0.86, 0.45] };
/** The forecasters with their own number on one event: [{seat, name, pct}], by the live page's rules. */
function lsLanded(room, ev) {
  return arr(room.seats).filter((s) => s && DEBATERS.includes(s.seat)).map((s) => { const g = arr(s.gut).find((x) => x && x.event === ev.event && isNum(x.pct)); return g ? { seat: s.seat, pct: g.pct } : null; }).filter(Boolean);
}
/** Height is the number. The models' answer and ours are lines right across; each bird sits at its own. */
function lsPerches(room, ev) {
  const birds = lsLanded(room, ev), path = arr(room.path).find((p) => p && p.event === ev.event), steps = path ? arr(path.steps).filter((s) => isNum(s.pct)) : [];
  if (!birds.length || !isNum(ev.team_pct)) return null;
  const models = steps.length ? steps[0].pct : null, ours = ev.team_pct, all = birds.map((b) => b.pct).concat(ours, models == null ? [] : models), few = birds.length < 5;
  const min = Math.min(...all), max = Math.max(...all), step = max - min <= 12 ? 5 : max - min <= 45 ? 10 : 25;
  const lo = Math.max(0, Math.min(max - 2 * step, Math.floor((min - 1) / step) * step)), hi = Math.min(100, Math.max(lo + 2 * step, Math.ceil((max + 0.1) / step) * step));
  const W = 350, x0 = 46, size = few ? 82 : 60, H = 330, top = 28 + (max >= hi - step / 2 ? size * 0.75 : 30), bot = H - 50, Y = (v) => bot - (v - lo) / (hi - lo) * (bot - top), X = (i) => x0 + (W - x0) * (i + 0.5) / birds.length;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "ls-perches", role: "img", "aria-label": "Computer models " + (models == null ? "not given" : models + "%") + ", our answer " + ours + "%. " + birds.map((b) => SEAT_WORD[b.seat] + " " + b.pct + "%").join(", ") });
  const put = (tag, at, words) => { const n = svgEl(tag, at); if (words != null) n.textContent = words; svg.append(n); return n; };
  for (let v = lo; v <= hi; v += step) { put("line", { x1: x0, x2: W, y1: Y(v), y2: Y(v), class: "grid" }); put("text", { x: x0 - 8, y: Y(v) + 4.5, "text-anchor": "end", class: "tick" }, v + "%"); }
  const same = models === ours, lines = same ? [["ours", ours, "Computer models, and our answer: " + ours + "%"]] : [["ours", ours, "Our answer: " + ours + "%"]].concat(models == null ? [] : [["models", models, "Computer models: " + models + "%"]]);
  lines.sort((a, b) => b[1] - a[1]);
  // the words go above the upper line and below the lower one, so they never meet however close the two are
  const words = lines.map(([kind, v, text], i) => { put("line", { x1: x0, x2: W, y1: Y(v), y2: Y(v), class: "own " + kind }); return [kind, i && lines.length > 1 ? Y(v) + 19 : Y(v) - 9, text]; });
  birds.sort((a, b) => b.pct - a.pct).forEach((b, i) => {
    const name = SEAT_BIRD[b.seat] || "bluebird", f = LS_FEET[name], s = name === "heron" ? size * 1.12 : size, x = X(i), y = Y(b.pct), d = lsBird(name, s);
    if (f) put("path", { d: `M${x - s * 0.4} ${y + 1}q${s * 0.4} 5 ${s * 0.8} 0`, class: "branch" });
    d.setAttribute("x", x - s * (f ? f[1] : 0.5)); d.setAttribute("y", y - s * (f ? f[0] : 0.6)); d.setAttribute("width", s); d.setAttribute("height", s); svg.append(d);
    put("text", { x, y: y + (f ? 22 : s * 0.3 + 16), "text-anchor": "middle", class: "v" }, b.pct + "%"); if (few) put("text", { x, y: y + (f ? 38 : s * 0.3 + 32), "text-anchor": "middle", class: "who" }, SHORT_WORD[b.seat]);
  });
  for (const [kind, y, text] of words) put("text", { x: W, y, "text-anchor": "end", class: "own " + kind }, text);
  return svg;
}
const SHORT_WORD = { "local-analyst": "Local", "ensemble-analyst": "Ensemble", "mesoscale-analyst": "Storm-scale", "observations-analyst": "Observer", "red-team": "Red Team", wildcard: "Wildcard" };
/** The perches and, under them, each forecaster's number and first line. A row opens that forecaster's notes. */
function lsWhereLanded(b, room) {
  const ev = arguedEvent(room), art_ = ev ? lsPerches(room, ev) : null, seats = arr(room.seats).filter((s) => s && DEBATERS.includes(s.seat));
  if (!seats.length) return null;
  const pcts = new Map(ev ? lsLanded(room, ev).map((x) => [x.seat, x.pct]) : []), order = seats.slice().sort((x, y) => (pcts.get(y.seat) ?? -1) - (pcts.get(x.seat) ?? -1));
  return lsSec(art_ ? "Where each forecaster landed" : "What each forecaster said", art_ ? h("p.muted", plainPlaces(cap(str(ev.wording))) + ". The higher the perch, the surer they are.") : null, art_,
    h("div.ls-list.ls-seats", ...order.map((s) => h("a.ls-item", { href: "#room-" + b.id, "aria-label": SEAT_WORD[s.seat] + ": open the notes" }, lsBird(SEAT_BIRD[s.seat], 46),
      h("div", h("div.q", SEAT_WORD[s.seat]), h("div.small", s.filed ? firstSentences(s.memo_summary, 1) : "Didn't finish on this run.")), pcts.has(s.seat) ? h("b.pc", pcts.get(s.seat) + "%") : null, icon("chevron", 18)))),
    h("div.ls-two", h("a.btn", { href: "#room-" + b.id }, "Everyone's notes"), h("a.btn.primary", { href: "#team-" + b.id }, "Talk to the team")));
}
wireScene = (room) => { const on = new Set(arr(room.seats).map((s) => s && s.seat)), away = DEBATERS.filter((s) => !on.has(s)); return away.length ? h("p.small", "Not on this case: " + away.map((s) => SHORT_WORD[s]).join(", ") + ".") : null; };

// ------------------------------------------------------------------ the list, one briefing, the debate
const lsLiveBriefings = VIEWS.briefings, lsLiveBriefing = VIEWS.briefing, lsLiveRoom = VIEWS.room, lsLiveTeam = VIEWS.team;
/** The list of briefings from the live screen; `on` is the one open beside it on the Mac. */
function lsBriefingList(on) {
  const node = lsLiveBriefings(); for (const n of node.querySelectorAll(":scope > .masthead, :scope > .title-row")) n.remove();
  const next = node.querySelector(":scope > .next-line"); if (next) next.remove();
  const box = h("div.ls-briefs", next ? h("p.next", next.textContent) : null, ...lsSections([...node.children]).map((s) => lsSec(s.title === "This week" ? "" : s.title, s.nodes)));
  for (const a of box.querySelectorAll('a[href="#briefing-' + on + '"]')) { a.setAttribute("aria-current", "true"); const f = a.closest("details"); if (f) f.open = true; }
  return box;
}
const lsListPage = (id, sheet, cls) => h("div.ls-page.pg-briefing" + (cls || ""), lsHero({ title: "Briefings", extra: lsBriefingList(id), sky: lsSkyAt(null) }), sheet);
VIEWS.briefings = () => {
  if (!lsWide()) return h("div.ls-plansview.ls-listview", h("div.ls-top", lsBrand(), lsStatusButton()), h("h1", "Briefings"), lsBriefingList());
  const s = model.briefingSubjects(), first = s.length ? s[0].list[0].id : null;
  return first ? VIEWS.briefing(first) : lsListPage("", h("div.ls-sheet", quiet("No briefings yet. Ask the forecasters anything, or wait for the next scheduled one.", "bluebird")));
};
VIEWS.briefing = (id) => {
  const b = model.briefing(id), node = lsLiveBriefing(id), tz = model.where().tz, wide = lsWide();
  if (!b) return wide ? lsListPage(id, h("div.ls-sheet", ...lsBody(node, ".back"))) : lsPage("briefing", lsHero({ back: ["#briefings", "Briefings"], title: "Briefing" }), lsBody(node, ".back"));
  const meta = node.querySelector(".b-meta"), tags = [...meta.querySelectorAll(".tag")].map((n) => n.textContent), title = node.querySelector("h1").textContent, room = model.room(id), teaser = node.querySelector(".teaser"), landed = room ? lsWhereLanded(b, room) : null;
  if (teaser) { if (landed) teaser.replaceWith(landed); }
  const kind = [cap(dayLabel(b.issued, tz)) + ", " + clock(b.issued, tz)].concat(tags).join(" · "), lead = b.lead && isNum(b.lead.display_pct) ? [{ n: b.lead.display_pct + "%", u: str(b.lead.word) }] : null;
  for (const n of node.querySelectorAll(".odds-w")) if (n.textContent.length > 90) n.classList.add("long");
  const body = lsBody(node, ".back, .b-meta, h1").filter(Boolean);
  if (body[0]) body[0].classList.add("first");
  if (wide) return lsListPage(id, h("div.ls-sheet", h("header.ls-sheet-top", h("h2", title), h("p.muted", kind)), lsLiveStrip(), ...body));
  return lsPage("briefing", lsHero({ back: ["#briefings", "Briefings"], kind, title, nums: lead, sky: lsSkyAt(null, Date.parse(b.issued)) }), body);
};
VIEWS.room = (id) => {
  const room = model.room(id), b = model.briefing(id), node = lsLiveRoom(id), tz = model.where().tz;
  if (!room) return lsPage("room", lsHero({ back: ["#briefing-" + id, "Briefing"], title: "The forecasters" }), lsBody(node, ".room-top"));
  const ev = arguedEvent(room), art_ = ev ? lsPerches(room, ev) : null, title = node.querySelector("h1").textContent, out = outcomeTag(id), chart = node.querySelector(":scope > .path-chart");
  if (chart && art_) chart.remove();                              // the perches say the same thing with the birds on it; the chain under them keeps every step
  for (const w of node.querySelectorAll(".c-who[data-open-seat]")) w.prepend(lsBird(SEAT_BIRD[w.dataset.openSeat], 34));
  const q = node.querySelector(":scope > .chain-q"), notes = node.querySelector("#room-notes"), noon = lsAt(ymdOf(room.issued_utc || (b && b.issued) || iso(nowDate()), here().tz), 11, here().tz); if (q && art_) q.remove();
  if (notes && lsWide()) notes.open = true;                       // there is room for them beside the birds
  const act = node.querySelector(":scope > .acts .act"); if (act) act.className = "btn primary";
  const body = lsBody(node, ".room-top, .eyebrow, h1");
  if (body[0]) body[0].classList.add("long");
  const sheet = lsPage("room", lsHero({ back: ["#briefing-" + id, "Briefing"], kind: "The forecasters' debate, " + dayLabel(room.issued_utc || (b && b.issued), tz) + (room.night_desk ? ", overnight" : ""), title, cls: ".birds", extra: h("div", out, art_ ? h("p.ls-perch-q", plainPlaces(cap(str(ev.wording))) + ". The higher the perch, the surer they are.") : null, art_), sky: lsSkyAt(null, noon) }), body);
  return sheet;
};
VIEWS.team = (c) => {
  const node = lsLiveTeam(c), top = node.querySelector(".talk-top"), again = top.querySelector(".team-new"), about = node.querySelector(":scope > .chips .about"), faces = node.querySelector(".team-faces"), one = node.querySelector(".one-claude"), back = top.querySelector(".back");
  const page = lsPage("team", lsHero({ back: [back.getAttribute("href"), back.textContent.replace(/^‹ /, "")], menu: again, title: "Ask Bluebird", say: null, sub: one ? one.textContent : null, extra: h("div", faces, about) }), [h("section.ls-sec", ...node.querySelectorAll(":scope > .talk-log"))]);
  page.dataset.thread = node.dataset.thread; page.classList.add("talk", "team");
  return page;
};
