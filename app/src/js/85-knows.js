const SOURCE_SHORT = { calendar: "Calendar", chat: "You said", app: "You said", tap: "You tapped" };
const WHERE_SOURCE = { home: "from your timeline", trip: "on a trip in your plans", manual: "set by you", flight: "in the air" };

function knowsSource(it, tz) {
  const src = str(it.source);
  let s = SOURCE_SHORT[src] || (/^Owner/.test(src) ? "You said" : /calendar/i.test(src) ? "Calendar" : cap(src.replace(/ \(.*\)$/, "")));
  if (it.since) s += " · " + dateLabel(ymdOf(it.since, tz));
  return s;
}
function knowsFilter(items) {
  const q = str(state.knowsQuery).trim().toLowerCase();
  return q ? items.filter((it) => str(it.text).toLowerCase().includes(q) || str(it.source).toLowerCase().includes(q)) : items;
}

function knowsRow(it, group) {
  const tz = model.where().tz;
  const btns = h("div.k-btns");
  const id = str(it.fact_id), ch = str(it.change_id);
  if (group === "plans" && id && it.kind === "plan") {
    btns.append(h("button.btn.small-btn", { type: "button", "data-act": "drop", onclick: () => removePlan(id, str(it.text)) }, "Drop plan"));
  } else if (group === "prefs" || group === "said") {
    if (it.kind === "setting_pending" && ch) btns.append(h("button.btn.primary.small-btn", { type: "button", "data-act": "confirm",
      onclick: () => sendRequest({ action: "confirm", change_id: ch, text: "Confirm: " + str(it.text), sentText: "Confirmed." }) }, "Confirm"));
    if (/^s-/.test(ch)) btns.append(h("button.btn.small-btn", { type: "button", "data-act": "undo",
      onclick: () => sendRequest({ action: "undo", change_id: ch, text: "Undo: " + str(it.text), sentText: "Undo sent." }) }, "Undo"));
    if (id) btns.append(h("button.btn.small-btn", { type: "button", "data-act": "forget",
      onclick: () => sendRequest({ action: "forget", fact_id: id, text: "Forget: " + str(it.text), sentText: "Sent. Bluebird forgets it, with Undo." }) }, "Forget"));
  }
  return h("div.k-row", { "data-kind": str(it.kind), "data-fact": id || null },
    h("div", h("div.k-text", plainPlaces(it.text)), h("div.small", knowsSource(it, tz) + (it.kind === "setting_pending" ? " · waiting for your yes" : ""))),
    btns.childNodes.length ? btns : null);
}

VIEWS.knows = () => {
  const w = model.where();
  const root = h("div.knows");
  root.append(h("div.between.knows-top", h("a.back", { href: "#dashboard" }, "‹ Dashboard"), h("span.eyebrow", "The record")));
  root.append(h("h1.title-xl.knows-title", "What Bluebird knows"));
  root.append(h("p.muted", "Every forecaster starts from a short version of this. Only what a question needs gets sent."));
  const search = h("input.knows-q", { type: "search", id: "knows-q", placeholder: "Find something you said…", "aria-label": "Find in what Bluebird knows",
    oninput: (ev) => { state.knowsQuery = ev.target.value; drawKnowsLists(); } });
  search.value = str(state.knowsQuery);
  root.append(h("label.knows-search", icon("search", 16), search));
  const lists = h("div", { id: "knows-lists" });
  root.append(lists);
  drawKnowsLists(lists);   // drawn with the screen, so a refresh compares like with like (1.3)
  return root;
};
/** Redraw only the lists, so typing in the search box keeps its focus. */
function drawKnowsLists(into) {
  const box = into || $("knows-lists");
  if (!box) return;
  const w = model.where();
  const out = [];
  out.push(sect(1, "Where you are"));
  const here = h("div.k-here", h("span.dot.green"), h("div", h("div.k-text", w.place + (WHERE_SOURCE[w.source] ? " · " + WHERE_SOURCE[w.source] : "")),
    w.line ? h("div.small", cap(w.line)) : null));
  out.push(here);
  const where = knowsFilter(model.knows("where"));
  if (where.length) { const l = h("div.k-list"); for (const it of where) l.append(knowsRow(it, "where")); out.push(l); }
  out.push(h("p.small", "Phone location isn't available inside the app, so this comes from your calendar, trips and flights, or from what you set in the menu under Settings."));

  const groups = [["plans", "Plans and wants", "No plans yet. Type one in the bar: “Skiing at Example Mountain on Saturday.”"],
    ["prefs", "How you want things", "Nothing yet."],
    ["said", "Everything you've said", "Nothing yet. Whatever you type in the bar or choose on a button lands here, word for word."]];
  groups.forEach(([g, title, empty], i) => {
    out.push(sect(i + 2, title));
    if (g === "said") out.push(h("p.small", "Kept forever, word for word, from the Ask bar and every button you press."));
    const taps = g === "plans" ? planTaps() : null;
    const items = knowsFilter(model.knows(g)).filter((it) => !taps || (planTap(taps, card("now/plans/asks"), str(it.fact_id)) || {}).say !== "remove");
    const l = h("div.k-list");
    for (const it of (g === "said" ? items.slice(0, 40) : items)) l.append(knowsRow(it, g));
    if (!items.length) l.append(state.knowsQuery ? h("p.empty", "Nothing matches.") : quiet(empty, g === "said" ? "cardinal" : "wren"));
    out.push(l);
  });
  box.replaceChildren(...out);
}

/** Seen on this device, or on another one (25-seen.js). */
function answerSeen(id) { return (store.get("ans-seen") || "").includes(id) || !!seenState().marks[id]; }
function markAnswersSeen(ids) {
  const add = ids.filter(Boolean).filter((i) => !answerSeen(i));
  if (!add.length) return;
  store.set("ans-seen", ((store.get("ans-seen") || "") + " " + add.join(" ")).slice(-600));
  markSeen(add);
}
function seeAnswersFor(caseId) {
  const id = str(caseId);
  if (!id) return;
  markAnswersSeen(model.replies().filter((r) => str(r.case) === id || arr(r.links).some((l) => l && str(l.id) === id) || (r.target && str(r.target.case) === id))
    .map((r) => str(r.request_id)));
}
const newsCount = (n) => n + (n === 1 ? " new message" : " new messages");
/** Where a message opens: the link of its answer, its briefing, or its tab; an answer with no link opens in a sheet. */
function newsOpen(e) {
  const r = e.reply, link = r ? arr(r.links)[0] : null;
  const href = link ? linkHash(link) : r ? null : e.case && model.briefing(e.case) ? "#briefing-" + e.case : e.tab ? "#" + e.tab.slice(4) : null;
  state.focusId = null;                                        // linkHash asked for a scroll; only a tap may
  if (href) return h("a.btn.small-btn", { href, onclick: () => { closeSheet(); linkHash(link); markSeen(e.keys); render(false); } }, "Open");
  return r ? h("button.btn.small-btn", { type: "button", onclick: () => { markSeen(e.keys); openAnswer(r); render(false); } }, "Read") : null;
}
/** All the new messages. Opening the list is seeing them, so the card goes at once. */
function openNews(all) {
  const tz = model.where().tz, list = h("ul.digest");
  for (const e of all) list.append(h("li", h("span.small", when(e.at, tz)), h("span", e.title), e.text ? h("p.small.clamp", e.text) : null,
    h("div.u-row", ...(e.reply ? replyActions(e.reply) : []), newsOpen(e))));
  openSheet(cap(newsCount(all.length)), list);
  markSeen(all.flatMap((e) => e.keys));
  render(false);
}
/** The card at the top of the Dashboard: how many new messages, and the newest one. Null when there are none. */
function newsCard() {
  const all = inbox();
  if (!all.length) return null;
  const e = all[0], more = all.length > 1;
  return h("div.card.tone.tone-green.answer-banner",
    h("div", h("div.eyebrow.green", newsCount(all.length)), h("div.q", e.title), e.text ? h("p.small.clamp", e.text) : null),
    h("div.u-row", ...(e.reply ? replyActions(e.reply) : []), newsOpen(e),
      more ? h("button.btn.small-btn", { type: "button", onclick: () => openNews(all) }, "See all") : null,
      h("button.link", { type: "button", onclick: () => { markSeen(all.flatMap((x) => x.keys)); render(false); } }, more ? "Dismiss all" : "Dismiss")));
}
/** The banner's one line (step 1 F2 1.5): the answer's bottom line only, never the question again or "The full
 * briefing is ready." (the eyebrow says that). */
function answerPreview(r) {
  const q = str(r.request_text).trim().toLowerCase();
  const paras = str(r.answer_md).split(/\n\s*\n/)
    .map((p) => p.replace(/[*_`#>]/g, "").replace(/^\s*The full briefing is ready\.?\s*/i, "").replace(/\s+/g, " ").trim())
    .map((p) => (q && p.toLowerCase().startsWith(q) ? p.slice(q.length).trim() : p)).filter(Boolean);
  return paras[0] || "";
}
/** The answer, without a "# question" heading that only repeats the sheet's title (what follows it on the same
 * line stays). */
function answerBody(r) {
  const q = str(r.request_text).trim();
  if (!q) return str(r.answer_md);
  return str(r.answer_md).split("\n").map((l) => {
    const m = /^\s*#{1,2}\s+(.*)$/.exec(l);
    if (!m || !m[1].toLowerCase().startsWith(q.toLowerCase())) return l;
    return m[1].slice(q.length).trim();
  }).join("\n");
}
function openAnswer(r) {
  markAnswersSeen([str(r.request_id)]);
  const body = h("div.stack", h("p.small", requestStatusLine(requestRows().find((x) => x.id === str(r.request_id)) || { status: "done", at: r.received_utc })),
    ...mdBlocks(answerBody(r)));
  // A quick debate's answer comes with the seats' own turns.
  if (r.debate) { const d = debateSection(r); if (d) body.append(d); }
  const acts = replyActions(r);
  if (acts.length) body.append(h("div.u-row", ...acts));
  openSheet(cap(str(r.request_text)) || "Answer", body);
}

/** The newest quick debate on this case (and kind, when given): reply cards with payload.debate. */
function latestDebate(c, kind) {
  return model.replies().find((r) => { const d = obj(r.debate); return str(d.case) === c && (!kind || str(d.kind) === kind); }) || null;
}
/**
 * A quick debate's transcript, as it lands: seat turns, the Chief's questions and close, held turns greyed,
 * the Chief's call, and the ready-made re-check when the Chief says the case needs fresh data.
 */
function debateSection(r) {
  if (!r) return null;
  const d = obj(r.debate), turns = arr(d.turns), seats = arr(d.seats);
  const failed = r.status === "failed";
  // The reply's own status wins: a finished reply never shows the debate as still typing.
  const working = !failed && r.status !== "done" && (str(d.status || r.status) === "working" || r.status === "working" || r.status === "received");
  const box = h("div.card.debate", { "data-req": str(r.request_id) });
  const said = turns.filter((t) => t.role !== "close").length;
  box.append(h("div.between", h("span.eyebrow.blue", "Quick debate"),
    h("span.small", failed ? "Didn't finish" : working ? (isNum(d.turns_total) ? said + " of " + d.turns_total + " turns" : "Starting") : "Done · " + said + (said === 1 ? " turn" : " turns"))));
  box.append(h("p.small.debate-q", "Real seats · same data · nothing re-run" + (str(r.request_text) ? " · “" + cap(str(r.request_text)) + "”" : "")));
  const log = h("div.talk-log");
  for (const t of turns) {
    const seat = str(t.seat) || "chief";
    const who = seat === "chief" ? "left" : (seats.indexOf(seat) % 2 === 1 ? "right" : "left");
    const tt = { seat, name: str(t.name), final: t.role === "close", status: t.status === "held" ? "held" : "ok", text: str(t.text) };
    const card = h("div.bubble.seat." + who + (tt.final ? ".call" : ""), { "data-seat": seat, "data-status": tt.status, "data-role": str(t.role) },
      h("div.b-who", h("span.eyebrow." + (seat === "chief" ? "blue" : "rust"), tt.final ? "Chief's call" : t.role === "question" ? "Chief asks" : (SHORT_NAME[seat] || tt.name || seat))),
      tt.status === "held" ? h("p.held", "Held back: " + tt.text) : h("p", tt.text));
    log.append(h("div.turn." + who, h("div.disc.s", bird(SEAT_BIRD[seat] || "bluebird", 24, who === "right")), card));
  }
  if (working) log.append(h("div.turn.left.speaking", h("div.disc.s", bird("bluebird", 24)), h("div.bubble.seat.left", h("p.typing", h("i"), h("i"), h("i")))));
  box.append(log);
  const call = d.chief_call && typeof d.chief_call === "object" ? d.chief_call : null;
  if (call && !turns.some((t) => t.role === "close" && str(t.text) === str(call.text))) box.append(h("div.debate-call", h("span.eyebrow.ink", "Chief's call"), h("p", str(call.text))));
  if (call && str(call.reason)) box.append(h("p.small", (call.recheck === "yes" ? "Needs fresh data: " : "No re-check needed: ") + str(call.reason)));
  const fu = d.followup && typeof d.followup === "object" ? d.followup : null;
  if (fu && call && call.recheck === "yes") {
    const key = "followup:" + str(r.request_id);
    const done = (store.get("bb-acted") || "").split(" ").includes(key);
    box.append(h("p.small.confirm-line", RECHECK_CONFIRM));
    box.append(h("button.btn.primary.debate-recheck", { type: "button", disabled: done ? true : null, onclick: (e) => {
      store.set("bb-acted", ((store.get("bb-acted") || "") + " " + key).slice(-600));
      e.currentTarget.disabled = true;
      sendRequest({ req: Object.assign({}, fu, { id: str(fu.id) || requestId(), sent_utc: iso(nowDate()) }), sentText: "Sent. About 40 minutes; the update lands on the Briefings tab." });
    } }, done ? "Re-check sent" : "Re-check with the team · about 40 min"));
  }
  if (failed && str(r.error)) box.append(h("p.req-err", str(r.error)));
  return box;
}
