/* ------------------------------------------------------------------ shared parts: section heads, figures, mini cards */
const TONES = ["rust", "blue", "amber", "green"];
const two = (n) => String(n).padStart(2, "0");

function sect(n, title, extra) {
  return h("div.sect", h("span.n", two(n)), h("span.ln"), h("h2", title), h("span.ln"), extra || null);
}
/** A code-written figure ("19%", "30°F", "20 → 50%", "1 in 5"): the number large, its unit small. Text, never markup. */
function figure(text, size, tone) {
  const t = str(text).trim();
  const m = /^(.*?)(-?\d+(?:\.\d+)?)\s?(%|°F|°|mph|in|")?$/.exec(t);
  const n = h("span.num" + (size ? "." + size : "") + (tone ? "." + tone : ""));
  if (m && (m[1] === "" || /[→>]\s*$/.test(m[1]))) {
    if (m[1]) n.append(h("span.pre", m[1]));
    n.append(m[2]);
    if (m[3]) n.append(h("span.u", m[3]));
  } else n.append(h("span.word", t));
  return n;
}
/** True when the text is one short number the big figure style can show (59%, 43°F, 62 → 32). */
function isNumberFigure(text) {
  const t = str(text).trim();
  const m = /^(.*?)(-?\d+(?:\.\d+)?)\s?(%|°F|°|mph|in|")?$/.exec(t);
  return !!m && t.length <= 12 && (m[1] === "" || /[→>]\s*$/.test(m[1]));
}
/** "19%" from a 0-1 probability by the display rule; "–" when missing. */
function pctFigure(p, size, tone) { const v = pct(p); return v == null ? h("span.num" + (size ? "." + size : ""), "–") : figure(v + "%", size, tone); }

/** Each seat's bird (the desk room, chat, the conference table). */
const SEAT_BIRD = { chief: "bluebird", "local-analyst": "wren", "ensemble-analyst": "starling", "mesoscale-analyst": "swift",
  "observations-analyst": "heron", "red-team": "crow", wildcard: "magpie", scout: "hawk", "standards-editor": "cardinal", scorekeeper: "owl" };
/** Route a card link {tab, id} to a hash. */
function linkHash(link) {
  if (!link) return null;
  const tab = str(link.tab).toLowerCase(), id = str(link.id).toLowerCase().replace(/[^a-z0-9-]/g, "");
  if (tab === "briefings" && id) return "#briefing-" + id;
  if ((tab === "trips" || tab === "plans") && id) return "#plan-" + id;
  if (tab === "desk" && id) return "#room-" + id;
  if (tab === "hours" && id) return "#hours-" + id;
  if (TABS.includes(tab)) { if (id) state.focusId = id; return "#" + tab; }
  return null;
}
/** After a view draws, scroll the element a link asked for into view and flash it. */
function focusAsked() {
  const id = state.focusId;
  if (!id) return;
  state.focusId = null;
  const n = document.querySelector(`[data-focus="${CSS.escape(id)}"]`);
  if (n) { n.scrollIntoView({ block: "center" }); n.classList.add("flash"); setTimeout(() => n.classList.remove("flash"), 1600); }
}

// ------------------------------------------------------------------ plans in short (Dashboard "On watch")
function planGroup(plan) { return arr(plan.want && plan.want.groups)[0] || Object.keys(obj(arr(plan.days)[0])).find((k) => k !== "date") || null; }
/** The plan's dates in ET (calendar days it touches), so days with no forecast yet show as "—". */
function planDates(plan) {
  const out = [];
  const s = Date.parse(plan.start), e = Date.parse(plan.end);
  if (!isFinite(s) || !isFinite(e) || e < s) return arr(plan.days).map((d) => d.date);
  const fmt = (t) => ymdOf(new Date(t), ET);
  for (let t = s; out.length < 10; t += 864e5) { const d = fmt(t); if (!out.includes(d)) out.push(d); if (d === fmt(e)) break; }
  for (const d of arr(plan.days)) if (!out.includes(d.date)) out.push(d.date);
  return out.sort();
}
const snowTrip = (plan) => plan.type === "trip" && obj(plan.want).prefer === "yes";
function dayBars(plan, opts) {
  const g = planGroup(plan), want = plan.want, days = new Map(arr(plan.days).map((d) => [d.date, d]));
  const dates = planDates(plan);
  const vals = dates.map((d) => { const x = days.get(d); const v = x && g && x[g] && isNum(x[g].p) ? x[g].p : null; return { d, v, untested: !!(x && g && x[g] && x[g].untested) }; });
  const best = Math.max(...vals.map((x) => (x.v == null ? -1 : x.v)));
  const box = h("div.daybars" + (opts && opts.big ? ".big" : ""), { role: "list" });
  for (const x of vals) {
    const p = x.v == null ? null : pct(x.v);
    const good = want && want.prefer === "yes" ? x.v != null && x.v === best && p > 0 : want && want.prefer === "no" ? x.v != null && p >= 20 : false;
    const tone = good ? (want.prefer === "yes" ? "rust" : "red") : "blue";
    const label = dateLabel(x.d).split(" ")[0];
    const big = !!(opts && opts.big);
    const bar = h("div.bar-wrap", p == null ? h("span.bar.none") : h("span.bar", { style: big ? { width: Math.max(3, Math.min(100, p)) + "%" } : { height: Math.max(3, Math.min(100, p)) + "%" }, "data-tone": tone }));
    const val = p == null ? h("span.v", "—") : h("span.v", { "data-tone": good ? tone : "" }, p + "%");
    const lab = h("span.d", big ? dateLabel(x.d).toUpperCase() : label.toUpperCase());
    box.append(h("div.col", { role: "listitem", "data-day": x.d, "data-place": planTitle(plan), "data-say": "chance of " + gword(g) + " " + (p == null ? "not out yet" : p + "%"), "aria-label": `${dateLabel(x.d)}: ${p == null ? "no forecast yet" : p + "%"}` }, ...(big ? [val, bar, lab] : [bar, val, lab])));
  }
  return box;
}
function planTone(plan) {
  if (plan.ended) return "green";
  if (plan.meter && plan.meter.level) return { low: "green", watch: "amber", high: "red" }[plan.meter.level] || "blue";
  return plan.want ? "rust" : "blue";
}
function flightParts(plan) {
  const t = str(plan.title).replace(/^Flight:\s*/, "");
  const m = /^(.*?)(?:\s+to\s+(.*?))?,\s*(.*)$/.exec(t) || [];
  const code = (s) => (/\(([A-Z]{4})\)/.exec(str(s)) || [])[1] || "";
  const name = (s) => str(s).replace(/\s*\([A-Z]{4}\)\s*/, "").replace(/ airport$/i, "").trim();
  const to = m[2] ? m[2] : m[1], from = m[2] ? m[1] : "";
  const w = model.where();
  const nx = w.next && w.next.what === "flight" && Date.parse(w.next.at_utc) === Date.parse(plan.start) ? w.next : null;
  const fromName = name(from) || (nx ? w.place : "");
  return { from: fromName, fromCode: code(from).replace(/^K/, ""), to: name(to), toCode: code(to).replace(/^K/, ""),
    when: str(m[3]), flight: nx ? str(nx.flight) : "" };
}
function planTitle(plan) {
  if (plan.type === "flight") { const f = flightParts(plan); return (f.from ? f.from + " → " : "To ") + f.to; }
  return str(plan.title).replace(/^Trip:\s*/, "").replace(/,\s*(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b.*$/, "") || "Plan";
}
function miniPlan(plan) {
  const tone = planTone(plan);
  const head = h("div.between", h("h3.title-m", planTitle(plan)), str(plan.status_line) ? h("span.tag.tone-" + tone, plan.status_line) : null);
  const c = h("a.card.mini-plan", { href: "#plan-" + plan.id, "data-focus": plan.id }, head);
  if (plan.type === "flight") {
    const f = flightParts(plan);
    c.append(h("div.flight-line.small", h("span", [f.flight, dateLabel(ymdOf(plan.start, ET))].filter(Boolean).join(" · ")),
      h("span.dash"), icon("plane", 14), h("span.dash"), h("span", "Lands " + clock(plan.end, ET) + " ET")));
    if (plan.meter && str(plan.meter.label)) c.append(h("p.small", plainPlaces(plan.meter.label)));
  } else if (plan.type !== "trip") {
    c.append(...hoursLines(plan));
  } else if (!snowTrip(plan)) {
    const g = dayGroups(plan);
    if (g) c.append(h("p.small", CHANCE_KEY), g);
  } else if (arr(plan.days).length) {
    c.append(h("p.small", "Chance of " + gword(planGroup(plan)) + " each day"), dayBars(plan));
  }
  if (plan.stale) c.append(h("p.stale-note", freshness(plan.card)));
  return c;
}
function miniKville(k) {
  const t = k.tonight;
  if (!t) return null;
  const c = h("a.card.mini-kv", { href: "#kville" },
    h("div.between", h("h3.title-m", "K-ville"), h("span.link-ish", (kvPast(t) ? "Last night" : "Tonight") + " ›")));
  const big = t.status === "gap" ? h("span.num.m", "–") : figure((t.display_pct ?? t.number_a_pct) + "%", "m");
  const bars = h("div.weekbars", { "aria-hidden": "true" });
  for (const n of k.nights.slice(1)) {
    const v = n.status === "gap" ? null : (n.display_pct ?? n.number_a_pct);
    bars.append(h("div.col", h("div.bar-wrap", v == null ? h("span.bar.none") : h("span.bar", { style: { height: Math.max(4, v) + "%" }, "data-tone": v >= 50 ? "rust" : "blue" })),
      h("span.d", str(n.night).split(" ")[0].toUpperCase().slice(0, 3))));
  }
  c.append(h("div.row.kv-row", h("div", big, h("div.small", kvPast(t) ? "grace last night" : "grace tonight")), bars));
  if (t.stale) c.append(h("p.stale-note", freshness(t.card)));
  return c;
}
function chanceOf(e) {
  if (!e) return "";
  const own = str(e.what), t = own || plainPlaces(str(e.wording)).replace(/\s*\([^)]*\)/g, "").trim();
  // a wording that is a whole sentence ("Raleigh-Durham airport records 1 inch ...") reads on from "chance"
  const said = !own && /\b(records|is|falls|drops|gets|sees|stays|reaches|goes|dips)\b/.test(t);
  const cut = (own || said ? t : t.replace(/\s+(?:at|in|during|across|near|over|by|on|from|through|between|before|after|for)\s.*$/i, "")).replace(/[.?,]+$/, "");
  return cut ? "chance " + (said ? "" : "of ") + cut.replace(/^(An?|Any|Gusts?|Rain|Snow|Measurable|Freezing|More|Thunderstorms?|Low|High|The)\b/, (w) => w.toLowerCase()) : "";
}
/** A briefing as one row: question, date and status, the lead number and what it is the chance of. */
function briefRow(g) {
  const b = g.list[0];
  const lead = b.lead && isNum(b.lead.display_pct) ? b.lead.display_pct : null;
  const sub = [dayLabel(b.issued, model.where().tz)];
  if (b.status === "partial") sub.push("partial");
  if (b.status === "team_unfinished") sub.push("code's answer");
  if (b.status === "team_meeting") sub.push(b.late ? "team not finished" : "team still meeting");
  return h("a.brow", { href: "#briefing-" + b.id },
    h("div", h("div.q", g.title || plainPlaces(cap(b.question)) || b.id), h("div.small", sub.join(" · "))),
    h("div.brow-fig", lead == null ? h("span.num.s", "–") : figure(lead + "%", "s"), lead == null ? null : h("div.small.fig-of", chanceOf(b.lead))));
}
function deskList(rows) {
  const ul = h("ul.desk-rows");
  for (const r of rows) ul.append(h("li", h("span.dot-s", { "data-state": r.state }), h("span", r.label), h("span.at", r.at)));
  return ul;
}
/** The first n sentences of a memo, without a leading "Verdict: adjust." */
const firstSentences = (t, n) => { const s = str(t).replace(/\*\*/g, "").replace(/\s+/g, " ").trim().replace(/^Verdict:\s*\w[\w-]*\.\s+/, "");
  const all = (s.match(/.+?[.!?…](?=\s+[A-Z0-9"“]|$)/g) || [s]);
  while (n < all.length && all.slice(0, n).join(" ").split(" ").length < 4) n++;      // "Held." alone says nothing
  return all.slice(0, n).join(" "); };
