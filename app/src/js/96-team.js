const TEAM_KEEP = 40;
const TEAM_SENT = "Checking fresh numbers: about 3 minutes. You can leave; you'll get a push.";
const FULL_LABEL = "Get a full briefing (about 40 minutes, you'll get a push)";
const FULL_SENT = "Asked for a full briefing: about 40 minutes. You'll get a push when it's ready.";
const ONE_CLAUDE = "Instant answer: one Claude voicing the forecasters' notes";
const TEAM_STARTERS = { case: ["Is this changing?", "What would change your mind?", "What's the worst case?"],
  general: ["Anything I should watch this week?", "How's the weather where I'm headed?", "Will it snow in Boston this weekend?"] };

function teamKey() { return "team|one"; }
function teamThread() {
  if (!state.teamThreads) state.teamThreads = new Map();
  const key = teamKey();
  if (!state.teamThreads.has(key)) {
    let th = null;
    try { th = JSON.parse(store.get(key) || "null"); } catch (e) { th = null; }
    if (!th || typeof th !== "object" || !/^t-[a-z0-9]{6,40}$/.test(str(th.id)) || !Array.isArray(th.turns)) th = { id: newThreadId(), turns: [] };
    th.turns = th.turns.filter((t) => t && t.who && t.who !== "typing");
    th.busy = false;
    th.saved_utc = str(th.saved_utc);
    state.teamThreads.set(key, th);
  }
  return state.teamThreads.get(key);
}
function newThreadId() { return "t-" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36); }
function teamSave() {
  const th = teamThread();
  th.turns = th.turns.slice(-TEAM_KEEP);
  th.saved_utc = iso(nowDate());
  const turns = th.turns.filter((t) => t.who !== "typing");
  store.set(teamKey(), JSON.stringify({ id: th.id, turns, saved_utc: th.saved_utc }));
  if (!state.db || BB_PREVIEW) return;
  const doc = { talk_id: "one", thread_id: th.id, turns, saved_utc: th.saved_utc,
    device: window.matchMedia("(min-width: 900px)").matches ? "desktop" : "phone" };
  Promise.resolve().then(() => state.db.collection("talk").doc("one").set(doc)).catch(() => {});
}
/** The shared copy from the `talk` collection: taken when it is newer than this device's and nothing is in flight. */
function teamTake(docs) {
  const d = arr(docs).find((x) => x && x.talk_id === "one");
  const th = teamThread();
  const legacy = !th.saved_utc && th.turns.length > 0;   // kept on this device before the shared copy existed
  if (!d || !/^t-[a-z0-9]{6,40}$/.test(str(d.thread_id)) || !Array.isArray(d.turns)) {
    if (legacy && !th.busy) teamSave();                    // first device to open: copy its conversation up
    return false;
  }
  if (th.busy || !(legacy || str(d.saved_utc) > str(th.saved_utc))) return false;
  const shared = d.turns.filter((t) => t && t.who && t.who !== "typing");
  const seen = new Set(shared.map((t) => t.who + "|" + str(t.text)));
  const mine = legacy ? th.turns.filter((t) => !seen.has(t.who + "|" + str(t.text))) : [];
  th.id = d.thread_id; th.turns = mine.concat(shared).slice(-TEAM_KEEP); th.saved_utc = str(d.saved_utc);
  if (mine.length) teamSave();                             // the older local turns join the shared copy once
  else store.set(teamKey(), JSON.stringify({ id: th.id, turns: th.turns, saved_utc: th.saved_utc }));
  return true;
}
function aboutOf(th, t) {
  const i = th.turns.indexOf(t);
  for (let j = i; j >= 0; j--) if (th.turns[j].who === "owner") return str(th.turns[j].about);
  return "";
}
/** The code reply for an escalated message, as a request row (sending, sent, working, done, failed) or null. */
function teamReply(t) { return t.req ? requestRows().find((r) => r.id === t.req) || null : null; }
function teamHistory(th) {
  const out = [];
  for (const t of th.turns) {
    if (t.who === "owner") out.push({ who: "owner", name: "Owner", text: t.text });
    else if (t.text) out.push({ who: t.who, name: t.name || seatWord(t.who), text: t.text });
    const r = teamReply(t);
    const ch = r && r.status === "done" ? obj(obj(r.reply).chat) : null;
    for (const x of arr(ch && ch.turns)) out.push({ who: str(x.seat), name: str(x.name), text: str(x.text) });
  }
  return out.slice(-8);
}
function teamSeatsFor(room) { return room ? teamSeats(room) : ["ensemble-analyst", "local-analyst", "observations-analyst", "red-team"]; }

function teamBubble(seat, name, text, foot) {
  const side = seat === "chief" ? "left" : (["red-team", "wildcard", "local-analyst"].includes(seat) ? "right" : "left");
  return h("div.turn." + side, h("div.disc.s", bird(SEAT_BIRD[seat] || "bluebird", 24, side === "right")),
    h("div.bubble.seat." + side, { "data-seat": seat },
      h("div.b-who", h("span.eyebrow." + (seat === "chief" ? "blue" : "rust"), SHORT_NAME[seat] || name || seatWord(seat))),
      h("p", text), foot ? h("p.small.b-via", foot) : null));
}
function typingBubble(line) {
  return h("div.turn.left.speaking", h("div.disc.s", bird("bluebird", 24)),
    h("div.bubble.seat.left", h("p.typing", h("i"), h("i"), h("i")), line ? h("p.small.b-via", line) : null));
}

function teamCodePart(t, log) {
  const r = teamReply(t);
  if (!r) { if (t.need) log.append(h("p.small.team-note", "Needs code: " + t.need)); return; }
  if (requestOpen(r)) {
    const step = arr(r.steps).length ? str(arr(r.steps)[arr(r.steps).length - 1].text) : "";
    log.append(typingBubble((r.mode === "full" ? "Full briefing asked for · about 40 min · you'll get a push" : str(t.getting) ? "Getting the forecast for " + str(t.getting) : t.change ? "Changing your plan" : "Checking fresh numbers") + (r.mode === "full" ? "" : step ? " · " + step : " · about 3 min · you can leave")));
    return;
  }
  if (r.status === "overdue") {
    log.append(h("div.card.tone.tone-amber.team-err", h("p", DIDNT_COME_BACK.replace(/\.$/, "")),
      h("button.btn.small-btn", { type: "button", onclick: () => r.mode === "full" ? retryRequest(r, { sentText: FULL_SENT }) : teamEscalate(aboutOf(teamThread(), t), t, true) }, "Try again")));
    return;
  }
  if (r.status === "failed") {
    log.append(h("div.card.tone.tone-amber.team-err", h("p", "The code answer didn't come back" + (r.error ? ": " + r.error : ".")),
      h("button.btn.small-btn", { type: "button", onclick: () => r.mode === "full" ? retryRequest(r, { sentText: FULL_SENT }) : teamEscalate(aboutOf(teamThread(), t), t, true) }, "Try again")));
    return;
  }
  const rp = obj(r.reply), ch = obj(rp.chat);
  markAnswersSeen([r.id]);
  const turns = arr(ch.turns);
  const ran = arr(ch.ran).map((x) => str(x.cmd)).filter(Boolean);
  if (!turns.length && r.answer) log.append(teamBubble("chief", "Chief", r.answer.replace(/\*\*/g, ""), "Code answer"));
  turns.forEach((x, i) => log.append(teamBubble(str(x.seat), str(x.name), str(x.text),
    i === turns.length - 1 ? (ran.length ? "Ran " + ran.join(", ") : "Checked by code") : null)));
  const fu = ch.followup && typeof ch.followup === "object" ? ch.followup : null;
  const acts = replyActions(r);
  if (acts.length) log.append(h("div.team-recheck", ...acts));
  if (str(ch.recheck)) log.append(h("div.team-recheck", h("p.small", "The whole team would add: " + str(ch.recheck)),
    fullButton("followup:" + r.id, fu ? Object.assign({}, fu) : null, str(rp.request_text) || t.text)));

}

/** The one "Get a full briefing" button. fu: a re-check request on a case (the desk's follow-up), else a full ask. */
function fullButton(key, fu, text) {
  const done = (store.get("bb-acted") || "").split(" ").includes(key);
  return h("button.btn.small-btn.full-btn", { type: "button", disabled: done ? true : null, onclick: (e) => {
    store.set("bb-acted", ((store.get("bb-acted") || "") + " " + key).slice(-600));
    e.currentTarget.disabled = true;
    e.currentTarget.textContent = "Full briefing asked for";
    sendRequest(fu ? { req: Object.assign(fu, { id: str(fu.id) || requestId(), sent_utc: iso(nowDate()) }), sentText: FULL_SENT }
      : { text, mode: "full", sentText: FULL_SENT });
  } }, done ? "Full briefing asked for" : FULL_LABEL);
}
/** A command the bar understood: what it will do, one Confirm, and "Not right" (then it is answered as a question). */
function understoodTurn(t, th) {
  const r = t.route || {}, done = t.state === "confirmed", no = t.state === "declined";
  const box = h("div.bubble.seat.left.understood-turn", { "data-action": str(r.action) },
    h("div.b-who", h("span.eyebrow.blue", "Bluebird understood")), h("p", str(t.title)), t.sub ? h("p.small", str(t.sub)) : null);
  if (!done && !no) box.append(h("div.u-row",
    h("button.btn.primary.small-btn.u-confirm", { type: "button", onclick: () => { t.state = "confirmed"; teamSave(); confirmRoute(t); render(false); } }, str(t.confirm) || "Confirm"),
    h("button.btn.small-btn.u-no", { type: "button", onclick: () => {
      t.state = "declined"; teamSave();
      if (r.action === "new_plan") { th.turns.push({ who: "chief", kind: "note", text: "Not saved. Type the plan again the way you want it: place, dates, and what you want." }); teamSave(); render(false); return; }
      answerTurn(aboutOf(th, t), th.turns[th.turns.indexOf(t) - 1]); } }, "Not right")));
  else box.append(h("p.small.b-via", done ? (r.action === "new_plan" ? "Saved" : "Confirmed") : r.action === "new_plan" ? "Not saved" : "Answered as a question instead"));
  return h("div.turn.left", h("div.disc.s", bird("bluebird", 24)), box);
}
function confirmRoute(t) { runAction(t.route, t.text); }

VIEWS.team = (c) => {
  const about = c && model.room(c) ? c : "";
  state.talkAbout = about;
  const th = teamThread();
  const room = about ? model.room(about) : null;
  const root = h("div.talk.team", { "data-thread": th.id });
  const back = about ? h("a.back", { href: "#briefing-" + about }, "‹ Briefing") : h("a.back", { href: "#dashboard" }, "‹ Today");
  root.append(h("div.between.talk-top", back,
    th.turns.length ? h("button.link.team-new", { type: "button", onclick: () => { th.id = newThreadId(); th.turns = []; teamSave(); render(false); } }, "New conversation") : null));
  const faces = h("div.team-faces");
  for (const s of ["chief"].concat(teamSeatsFor(room))) faces.append(h("span.disc.s", { title: seatWord(s) }, bird(SEAT_BIRD[s] || "bluebird", 26)));
  root.append(h("div.team-head", faces, h("h1.serif.chat-name", "Ask Bluebird"),
    h("p.small.one-claude", ONE_CLAUDE + ". When it needs a fresh number, Bluebird checks the latest computer models and the answer lands here.")));
  if (about) root.append(h("div.chips", h("span.chip.about", "About: " + cap(str(room.question)),
    h("button", { type: "button", "aria-label": "Clear the subject", onclick: () => go("team") }, "×"))));
  const log = h("div.talk-log");
  if (!th.turns.length) {
    const chips = h("div.chips.team-starters");
    for (const q of TEAM_STARTERS[room ? "case" : "general"]) chips.append(h("button.chip", { type: "button", onclick: () => convoSend(about, q) }, q));
    log.append(h("p.small.talk-empty", "Ask anything, tell it about a plan, or ask for a full briefing."), chips);
  }
  let lastAnswer = -1;
  th.turns.forEach((t, i) => { if (t.who !== "owner" && t.who !== "typing" && t.kind !== "understood" && t.kind !== "note") lastAnswer = i; });
  th.turns.forEach((t, i) => {
    if (t.who === "owner") { log.append(h("div.bubble.me", h("p", t.text))); teamCodePart(t, log); return; }
    if (t.who === "typing") { log.append(typingBubble("")); return; }
    if (t.kind === "understood") { log.append(understoodTurn(t, th)); return; }
    if (t.kind === "note") { log.append(teamBubble("chief", "Bluebird", t.text, null)); return; }
    const more = th.turns[i + 1] && th.turns[i + 1].via === "instant";   // the label once, under the exchange's last line
    log.append(teamBubble(t.who, t.name, t.text, t.via === "instant" && !more ? "Instant · one Claude voicing the forecasters' notes" : null));
    if (i === lastAnswer && t.full) log.append(h("div.team-recheck", fullButton("full:" + th.id + ":" + i, null, str(t.q))));
  });
  root.append(log);
  return root;
};

async function convoSend(c, text) {
  const th = teamThread();
  if (th.busy || !str(text).trim()) return;
  const turn = { who: "owner", text: str(text).trim(), at: iso(nowDate()), about: c || "" };
  th.turns.push(turn);
  if (BluebirdAssist.suggestMode(turn.text) === "full" && /\b(full briefing|brief me|whole team|convene)\b/i.test(turn.text)) {
    const req = makeRequest({ text: turn.text, mode: "full" });
    turn.req = req.id;
    th.turns.push({ who: "chief", kind: "note", text: FULL_SENT });
    teamSave();
    sendRequest({ req, sentText: FULL_SENT });
    render(false);
    return;
  }
  if (/^change my plan\b/i.test(turn.text)) {
    turn.change = true;
    turn.need = "change the plan as he says, then tell him about the weather there if he asks";
    teamEscalate(turn.about || c, turn, false, teamHistory(th).filter((x) => x.text !== turn.text));
    render(false);
    return;
  }
  let route = BluebirdAssist.localRoute(turn.text, PAGE_ACTIONS);
  if (route) route.via = "local";
  else {
    th.busy = true;
    const typing = { who: "typing" };
    th.turns.push(typing);
    render(false);
    const sample = await sampleOrNull();
    try { route = await BluebirdAssist.routeIntent(turn.text, PAGE_ACTIONS, model.pack(), sample ? { sample } : {}); } catch (e) { route = null; }
    th.turns.splice(th.turns.indexOf(typing), 1);
    th.busy = false;
  }
  if (route && route.action && DESK_KINDS[route.action]) {
    // "Make X and Y argue", "chat with X", "have the Chief grill X": those forecasters answer here (13 doors to 1).
    const args = obj(route.args), kind = DESK_KINDS[route.action];
    turn.seats = (kind === "argue" ? arr(args.seats).map(str) : [str(args.seat)]).filter((x) => BluebirdAssist.TEAM_SPEAKERS.includes(x) && x !== "chief");
    turn.kind = kind;
    const named = str(args.case) && model.room(str(args.case)) ? str(args.case) : "";
    if (named && !turn.about) turn.about = named;
    teamSave();
    await answerTurn(turn.about || c, turn);
    return;
  }
  if (route && route.action) {
    if (route.via === "local" && AUTO_RUN.has(route.action)) { th.turns.splice(th.turns.indexOf(turn), 1); teamSave(); runAction(route); return; }
    const w = understoodWords(route, turn.text);
    th.turns.push({ who: "chief", kind: "understood", route, text: turn.text, title: w.title, sub: w.sub, confirm: w.confirm });
    teamSave();
    render(false);
    return;
  }
  await answerTurn(c, turn);
}
/** The instant answer, then code if it needs a fresh number. */
async function answerTurn(c, turn) {
  const room = c ? model.room(c) : null;
  const th = teamThread();
  if (th.busy || !turn) return;
  const history = teamHistory(th).filter((x) => x.text !== turn.text);
  th.busy = true;
  const typing = { who: "typing" };
  th.turns.push(typing);
  render(false);
  const sample = await sampleOrNull();
  let res = { status: "need_code", turns: [], need_code: "" };
  if (sample) {
    res = await BluebirdAssist.teamTurn(turn.text, sample, { room, cards: allCards(), pack: model.pack(), tz: model.where().tz, history,
      seats: arr(turn.seats), kind: str(turn.kind) });
  }
  th.turns.splice(th.turns.indexOf(typing), 1);
  const at = th.turns.length;
  const said = res.turns.map((x) => ({ who: x.seat, name: x.name, text: x.text, via: "instant" }));
  if (said.length && res.full && res.status === "ok") Object.assign(said[said.length - 1], { full: true, q: turn.text });
  th.turns.splice(at, 0, ...said);
  if (arr(res.forecast).length) turn.forecast = res.forecast;
  if (res.place) turn.place = res.place;
  turn.getting = str(res.getting);
  if (res.status === "ok" && arr(turn.forecast).length) requestSaveInstant(turn);
  if (res.status !== "ok") {
    turn.need = res.need_code || (sample ? "answer this with code" : "instant answers need the Claude app");
    if (!arr(turn.seats).length) turn.seats = res.turns.map((x) => x.seat).filter((s) => s !== "chief");
    teamEscalate(c, turn, false, history.concat(res.turns.map((x) => ({ who: x.seat, name: x.name, text: x.text }))));
  }
  th.busy = false;
  teamSave();
  render(false);
}
/** Kept for callers of the old team chat: a message is the conversation's. */
function teamSend(c, text) { return convoSend(c, text); }
function teamEscalate(c, turn, again, history) {
  const room = c ? model.room(c) : null;
  const th = teamThread();
  const req = BluebirdAssist.chatRequest(turn.text, th.id, history || teamHistory(th), turn.need, room, turn.seats && turn.seats.length ? turn.seats : null,
    { forecast: arr(turn.forecast), place: turn.place && typeof turn.place === "object" ? turn.place : null });
  turn.req = req.id;
  teamSave();
  sendRequest({ req, sentText: TEAM_SENT });
  if (again) render(false);
}
function openTeam(c, text) {
  closeSheet();
  const k = c && model.room(c) ? c : "";
  go(k ? "team-" + k : "team");
  if (text && str(text).trim()) setTimeout(() => convoSend(k, str(text)), 0);
}
