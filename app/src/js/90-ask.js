const PAGE_ACTIONS = BluebirdAssist.ACTIONS.concat([
  { name: "new_plan", description: "Save a new plan Bluebird should watch: a trip, drive, flight or outing, with its place, dates and what Owner wants from the weather. Needs dates.",
    inputSchema: { type: "object", properties: { place: { type: "string" }, start: { type: "string", description: "first day, e.g. Sat 2 Jan" },
      end: { type: "string", description: "last day, if more than one" }, want: { type: "string", description: "what he wants, e.g. fresh snow, no rain" } }, required: ["place", "start"] } },
  { name: "watch_place", description: "Start or stop watching the weather at a town, with no dates (\"watch Aspen\", \"stop watching Aspen\").",
    inputSchema: { type: "object", properties: { place: { type: "string", description: "the town, with its state if he gave it" }, stop: { type: "boolean", description: "true to stop watching it" } }, required: ["place"] } },
  { name: "set_where", description: "He says where he is right now (\"I'm in Denver\", \"I'm in Aspen until Sunday\"), or that Bluebird should go back to his calendar for it. Not for a stay that hasn't started: that is new_plan.",
    inputSchema: { type: "object", properties: { place: { type: "string", description: "the town, with its state if he gave it" }, until: { type: "string", description: "his last day there, if he said" }, calendar: { type: "boolean", description: "true to go back to his calendar" } } } },
  { name: "open_hours", description: "Show the hour-by-hour chart (temperature, rain or snow, wind, cloud) for a town, anywhere. Only when he asks for a chart or the hourly forecast itself, not for a weather question.",
    inputSchema: { type: "object", properties: { place: { type: "string", description: "the town, with its state or country if he gave it" } }, required: ["place"] } },
  { name: "open_knows", description: "Open 'What Bluebird knows': everything Bluebird keeps about Owner (places, plans, preferences, what he said).",
    inputSchema: { type: "object", properties: {} } },
  { name: "open_room", description: "Open the desk room of a briefing: every seat's answer and how the number was made.",
    inputSchema: { type: "object", properties: { case: { type: "string" } } } },
]);
/** Run at once when decided in the page without Claude: nothing to confirm. */
const AUTO_RUN = new Set(["open_tab", "open_knows", "open_hours"]);
/** "Chat with X", "make X and Y argue", "have the Chief grill X": answered in the conversation by those forecasters. */
const DESK_KINDS = { seat_chat: "chat", argue: "argue", cross_examine: "cross" };
const RECHECK_CONFIRM = "About 40 minutes. The team re-checks on fresh data.";

async function sampleOrNull() {
  if (!claudeRuntime()) return null;
  if (state.sample !== undefined) return state.sample;
  try { state.sample = await Promise.race([claude.use("sample"), new Promise((r) => setTimeout(() => r(null), 5000))]); }
  catch (e) { state.sample = null; }
  return state.sample;
}
/** The case a desk action is about: named, else the one on screen, else the newest briefing with a desk room. */
function caseFor(named) {
  const n = str(named).toLowerCase().replace(/[^a-z0-9-]/g, "");
  if (n && model.room(n)) return n;
  const r = state.route;
  if (r && r.arg && model.room(r.arg)) return r.arg;
  const b = model.briefings().find((x) => model.room(x.id));
  return b ? b.id : "";
}
/** The briefing on screen (its case), or "" when the screen isn't about one. */
function caseOnScreen() {
  const r = state.route;
  return r && ["briefing", "room"].includes(r.sub) && r.arg && model.room(r.arg) ? r.arg : "";
}
function seatWord(id) { return id === "chief" ? "Chief" : (SHORT_NAME[id] ? (["red-team", "wildcard"].includes(id) ? SHORT_NAME[id] : SHORT_NAME[id] + " Analyst") : id); }

/** What a command the bar understood says: a title, a line under it, and the Confirm label (empty: nothing to run). */
function understoodWords(route, text) {
  const r = route || {}, args = obj(r.args);
  let title = "", sub = "", confirm = "";
  switch (r.action) {
    case "open_tab": title = "Open " + cap(str(args.tab) === "kville" ? "K-ville" : str(args.tab)); confirm = "Open"; break;
    case "open_briefing": case "open_room": {
      const c = caseFor(args.case), b = c ? model.briefing(c) : model.briefings()[0];
      title = (r.action === "open_room" ? "Open the desk room: " : "Open the briefing: ") + (b ? cap(b.question) : "newest");
      confirm = "Open"; break;
    }
    case "open_hours": title = "Hour by hour in " + str(args.place); confirm = "Open"; break;
    case "open_knows": title = "Open What Bluebird knows"; confirm = "Open"; break;
    case "new_plan": title = "New plan: " + [str(args.place), [str(args.start), str(args.end)].filter(Boolean).join(" to ")].filter(Boolean).join(", ");
      sub = str(args.want) ? "You want " + str(args.want).replace(/^(you want|i want)\s+/i, "") + "." : "Bluebird watches the weather for it."; confirm = "Save"; break;
    case "watch_place": title = (args.stop ? "Stop watching " : "Watch ") + str(args.place);
      sub = args.stop ? "Applies with Undo." : "Bluebird checks its weather every day, until you say stop. Applies with Undo."; confirm = args.stop ? "Stop watching" : "Watch"; break;
    case "set_where": title = args.calendar || !str(args.place) ? "Follow your calendar again" : "You're in " + str(args.place) + (str(args.until) ? " until " + str(args.until) : "");
      sub = "Quiet hours, “today” and your alerts follow it. Applies with Undo."; confirm = "Set"; break;
    case "undo": { const u = lastUndo(); title = u ? "Undo: " + str(u.undo.label) : "Nothing to undo right now"; confirm = u ? "Undo" : ""; break; }
    case "set_want": title = "Tell the desk what you want: " + (args.prefer === "no" ? "no " : "") + str(args.what); sub = "Applies with Undo."; confirm = "Send"; break;
    case "forget": title = "Forget: " + str(args.fact); sub = "Applies with Undo."; confirm = "Send"; break;
    case "pause_pushes": title = args.on ? "Turn pushes back on" : "Pause pushes"; sub = "Applies with Undo."; confirm = "Send"; break;
    case "kville_tap": title = "K-ville taps stay on the K-ville tab"; sub = "So the number only ever moves from its own buttons."; confirm = "Open K-ville controls"; break;
    default: title = str(r.action);
  }
  return { title, sub, confirm, ok: !!confirm };
}

/** The seats that can take a question to the team on a case: up to four debaters that filed, in room order. */
function teamSeats(room) {
  const seats = arr(room && room.seats).filter((s) => s && DEBATERS.includes(s.seat));
  return seats.filter((s) => s.filed).concat(seats.filter((s) => !s.filed)).map((s) => s.seat).slice(0, 4);
}

// ---- running an action
function runAction(r, text) {
  const args = obj(r.args);
  switch (r.action) {
    case "open_tab": go(str(args.tab)); break;
    case "open_knows": go("knows"); break;
    case "open_hours": openHours(str(args.place)); break;
    case "open_briefing": { const c = caseFor(args.case) || (model.briefings()[0] || {}).id; if (c) go("briefing-" + c); break; }
    case "open_room": { const c = caseFor(args.case); if (c) go("room-" + c); break; }
    case "undo": undoLast(); break;
    case "set_want": case "forget": case "pause_pushes":
      sendRequest({ text: str(text) || r.action, mode: "known", sentText: "Sent. It applies with Undo; you'll see it here." }); break;
    case "new_plan": {
      const bits = [str(args.place), [str(args.start), str(args.end)].filter(Boolean).join(" to "), str(args.want) ? "want: " + str(args.want) : ""].filter(Boolean).join("; ");
      sendRequest({ text: "Add this plan: " + (str(text) || bits) + (str(text) ? " [" + bits + "]" : ""), mode: "known",
        sentText: "Added to Plans. Its weather is on the way." });
      break;
    }
    case "watch_place":
      sendRequest({ text: (args.stop ? "Stop watching this place: " : "Watch this place, no dates: ") + str(args.place), mode: "known",
        sentText: args.stop ? "Stopping. Undo shows here when it's done." : "Adding it. It shows on Plans in a few minutes, with Undo." });
      break;
    case "set_where":
      if (args.calendar || !str(args.place)) setWhere(null);
      else sendRequest({ text: "I'm here now: " + str(args.place).replace(/[()]/g, "") + (str(args.until) ? " until " + str(args.until) : ""), mode: "known", sentText: "Finding it. It takes about a minute, with Undo." });
      break;
    case "kville_tap": go("kville"); setTimeout(() => { if (typeof openControls === "function") openControls(); }, 50); break;
    default: break;
  }
}
// ---- Undo: the newest reply that carries one
function lastUndo() { return model.replies().find((r) => r.status === "done" && r.undo && str(r.undo.change_id)) || null; }
function undoLast() {
  const u = lastUndo();
  if (!u) { toast("Nothing to undo right now."); return; }
  sendRequest({ action: "undo", change_id: str(u.undo.change_id), text: "Undo: " + str(u.undo.label), sentText: "Undo sent." });
}
/** When a reply with Undo lands (within 10 minutes), offer it once as a toast. */
function noticeUndo() {
  const u = lastUndo();
  if (!u || isPlaceTap(u.request_text)) return;
  const id = str(u.request_id), at = Date.parse(u.done_utc || u.card.issued_utc);
  if (!(Date.now() - at < 10 * 60e3) || store.get("undo-seen") === id) return;
  store.set("undo-seen", id);
  hopLogo();
  toast(str(u.undo.label) || "Done.", { label: "Undo", run: () => sendRequest({ action: "undo", change_id: str(u.undo.change_id), text: "Undo: " + str(u.undo.label), sentText: "Undo sent." }) }, "ok");
}

// ---- the bar itself, and dictation
$("ask").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const i = $("ask-input");
  const t = i.value;
  i.value = "";
  // On the conversation itself the bar sends to it.
  if (state.route.sub === "team" && t.trim()) { convoSend(state.route.arg || "", t.trim()); return; }
  i.blur();
  // Step 3 C1: everything else opens the one conversation, about the briefing on screen if there is one.
  if (!t.trim()) { openTeam(caseOnScreen(), ""); return; }
  openTeam(caseOnScreen(), t.trim());
});
async function setupDictation() {
  let d = null;
  try { d = await claude.use("dictation"); } catch (e) { d = null; }
  if (!d) return;
  const mic = $("ask-mic"), input = $("ask-input");
  let base = "";
  mic.hidden = false;
  d.onPartial(({ text }) => { input.value = (base + " " + text).trim(); });
  d.onFinal(({ text }) => { base = (base + " " + text).trim(); input.value = base; });
  d.onState(({ state: s }) => { mic.setAttribute("aria-pressed", String(s === "listening")); });
  mic.addEventListener("click", () => {
    if (mic.getAttribute("aria-pressed") === "true") { d.stop().then(() => { if (input.value.trim()) $("ask").requestSubmit(); }).catch(() => {}); return; }
    base = input.value.trim();
    d.start().catch((e) => { if (e && e.code === "not_granted") mic.hidden = true; });
  });
}
