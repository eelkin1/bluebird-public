const CHAT_KEEP = 120;                   // turns kept, over all chats
const CHAT_RESUME_MS = 10 * 60e3;        // on the phone, opening a screen from the chat closes it; coming back soon after picks it up
const CHAT = { open: false, id: "", about: null, earlier: false, picking: false, busy: "", with: null, left: 0, hint: "", drawn: "", more: new Set() };

// ------------------------------------------------------------------ what is kept
function newThreadId() { return "t-" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36); }
const newChatId = () => "c-" + Math.random().toString(36).slice(2, 8) + Date.now().toString(36);
/** Turns from before chats were separate: a new chat after two quiet hours, and only the words (their buttons are long done). */
function tidyTurns(turns) {
  let chat = "", last = 0;
  return arr(turns).filter((t) => t && t.who && t.who !== "typing").map((t) => {
    if (str(t.chat)) return t;
    const at = Date.parse(t.at);
    if (t.who === "owner" && (!chat || at - last > 2 * HOUR)) chat = "c-" + (str(t.at).replace(/\D/g, "") || "old");
    if (at) last = at;
    if (t.kind === "understood") return t.state === "confirmed" ? { who: "chief", text: str(t.title), chat: chat || "c-old" } : null;
    return Object.assign({}, t, { chat: chat || "c-old" });
  }).filter(Boolean);
}
function chatStore() {
  if (!state.talk) {
    let th = null;
    try { th = JSON.parse(store.get("team|one") || "null"); } catch (e) { th = null; }
    if (!th || typeof th !== "object" || !/^t-[a-z0-9]{6,40}$/.test(str(th.id))) th = { id: newThreadId(), turns: [] };
    state.talk = { id: th.id, turns: tidyTurns(th.turns), saved_utc: str(th.saved_utc) };
  }
  return state.talk;
}
function chatSave() {
  const th = chatStore();
  th.turns = th.turns.slice(-CHAT_KEEP);
  th.saved_utc = iso(nowDate());
  store.set("team|one", JSON.stringify({ id: th.id, turns: th.turns, saved_utc: th.saved_utc }));
  if (!state.db || BB_PREVIEW) return;
  const doc = { talk_id: "one", thread_id: th.id, turns: JSON.parse(JSON.stringify(th.turns)), saved_utc: th.saved_utc, device: wide() ? "desktop" : "phone" };
  Promise.resolve().then(() => state.db.collection("talk").doc("one").set(doc)).catch(() => {});
}
/** The shared copy from the `talk` collection: taken when it is newer than this device's and nothing is in flight. */
function chatTake(docs) {
  const d = arr(docs).find((x) => x && x.talk_id === "one"), th = chatStore();
  const legacy = !th.saved_utc && th.turns.length > 0;   // kept on this device before the shared copy existed
  if (!d || !/^t-[a-z0-9]{6,40}$/.test(str(d.thread_id)) || !Array.isArray(d.turns)) {
    if (legacy && !CHAT.busy) chatSave();                // first device to open: copy its chats up
    return false;
  }
  if (CHAT.busy || !(legacy || str(d.saved_utc) > th.saved_utc)) return false;
  const shared = tidyTurns(d.turns), seen = new Set(shared.map((t) => t.who + "|" + str(t.text)));
  const mine = legacy ? th.turns.filter((t) => !seen.has(t.who + "|" + str(t.text))) : [];
  Object.assign(th, { id: d.thread_id, turns: mine.concat(shared).slice(-CHAT_KEEP), saved_utc: str(d.saved_utc) });
  if (mine.length) chatSave();
  else store.set("team|one", JSON.stringify({ id: th.id, turns: th.turns, saved_utc: th.saved_utc }));
  return true;
}
const chatTurns = (id) => chatStore().turns.filter((t) => t.chat === id);
/** Every request a turn started: the desk's answer to it, and the things it did. */
const turnReqs = (t) => [str(t.req)].concat(arr(t.acts).map((a) => str(a.req))).filter(Boolean);
/** Is this request's result on screen in the open chat? */
function chatShows(req) { return CHAT.open && !CHAT.earlier && chatTurns(CHAT.id).some((t) => turnReqs(t).includes(req)); }
/** A request sent again has a new id; the turn that started it follows. */
function chatFollow(was, now) {
  const turns = chatStore().turns.filter((t) => turnReqs(t).includes(was));
  for (const t of turns) { if (t.req === was) t.req = now; for (const a of arr(t.acts)) if (a.req === was) a.req = now; }
  if (turns.length) chatSave();
}
const rowOf = (req) => (req ? requestRows().find((r) => r.id === req) || null : null);
/** The chat whose numbers are still on their way, or came back and haven't been read. */
function chatWaiting() {
  const cut = nowDate().getTime() - 24 * HOUR;
  const t = chatStore().turns.filter((x) => x.req && Date.parse(x.at) > cut).reverse().find((x) => { const r = rowOf(x.req); return r && (requestOpen(r) || !answerSeen(r.id)); });
  return t ? t.chat : "";
}
/** The chance of each day the desk worked out: [{place, what, days: [{day, night, pct, temp_f, sure}]}]. */
const deskDays = (r) => arr(obj(obj(r && r.reply).chat).days).filter((g) => g && arr(g.days).length > 1);
/** The desk's words for a turn that needed fresh numbers, once they are in: [{who, text}]. `full`: with every day's chance, for Claude. */
function deskWords(t, full) {
  const r = rowOf(t.req);
  if (!r || r.status !== "done") return [];
  const turns = arr(obj(obj(r.reply).chat).turns).map((x) => ({ who: BluebirdAssist.SPEAKERS.includes(x.seat) ? x.seat : "chief", text: str(x.text) })).filter((x) => x.text);
  const each = deskDays(r).map((g) => `The chance of ${g.what} in ${g.place}, ${g.days[0].night ? "night by night" : "day by day"}:\n` + g.days.map((d) => `${dateLabel(d.day)}${d.night ? " night" : ""}, ${g.place}: ${d.pct}%` + (isNum(d.temp_f) ? ` (${d.night ? "low" : "high"} about ${d.temp_f}°F)` : "")).join("\n"));
  if (turns.length && each.length && full) turns[turns.length - 1].text += "\n" + each.join("\n");
  return turns.length ? turns : r.answer ? [{ who: "chief", text: r.answer.replace(/\*\*/g, "") }] : [];
}
/** A chat as {who, text}, with what was done and what the desk found, the way Claude reads it back. */
function chatHistory(turns) {
  const out = [];
  for (const t of turns) {
    const link = arr(t.links)[0];
    if (str(t.text)) out.push({ who: t.who, text: t.text + (link ? `\n[${link.label}](#${link.to})` : "") });
    for (const a of arr(t.acts)) out.push({ who: "chief", text: `(Done: ${a.did}${a.undone ? "; he undid it" : ""}.)` });
    out.push(...deskWords(t, true));
  }
  return out;
}

// ------------------------------------------------------------------ what Claude reads: the app's own screens, as words
function nodeWords(node) {
  let out = "";
  const walk = (n) => {
    if (n.nodeType === 3) { out += n.data; return; }
    if (n.nodeType !== 1) return;
    const tag = n.tagName.toUpperCase(), day = n.dataset && /^\d{4}-\d\d-\d\d$/.test(str(n.dataset.day)) ? dateLabel(n.dataset.day) : "";
    if (n.dataset && n.dataset.say && !day) { out += "\n" + n.dataset.say + "\n"; return; }
    if (day && !/^(BUTTON|INPUT)$/.test(tag)) {
      const was = out, at = n.closest("[data-place]");
      out = str(n.dataset.say); if (!out) n.childNodes.forEach(walk);
      const said = tidyLines(out).split("\n").filter((l) => l && l !== day);
      out = was + (said.length ? "\n" + day + (at ? ", " + at.dataset.place : "") + (n.dataset.of ? ", " + n.dataset.of : "") + ": " + said.join("; ") + "\n" : "");
      return;
    }
    if (/^(BUTTON|INPUT|SELECT|TEXTAREA|SCRIPT|STYLE|CANVAS)$/.test(tag)) return;
    if (tag === "SVG") { const l = n.getAttribute("aria-label"); if (l) out += "\n" + l + "\n"; return; }
    const block = !/^(SPAN|B|I|EM|STRONG|SMALL|A)$/.test(tag);
    out += block ? "\n" : " ";
    n.childNodes.forEach(walk);
    if (block) out += "\n";
  };
  walk(node);
  return tidyLines(out);
}
const tidyLines = (t) => t.replace(/[ \t]+/g, " ").replace(/ ?\n[\n ]*/g, "\n").replace(/(\d)\n%/g, "$1%").trim();
/** Lines that start with a weekday alone ("Mon: high 46°F", "Thu 10 am: 62°"), with its date and the town they are for. */
function datedLines(text, place) {
  const tz = model.where().tz, days = {};
  for (let i = 6; i >= 0; i--) { const l = dateLabel(ymdIn(tz, Date.now() + i * 24 * HOUR)); days[l.slice(0, 3)] = l; }
  return text.replace(/^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)( \d{1,2} [ap]m)?: /gm, (m, d, at) => `${days[d]}${at || ""}, ${place}: `);
}
/** A place's next hours in words: every hour for two days where the hourly model reaches, then each step. */
function hoursWords(p, hours) {
  const now = Date.now(), end = now + hours * HOUR, hr = hourRows(p).filter((r) => r.t >= now - HOUR && r.t <= end);
  return hourWords(hourSteps(p).filter((s) => s.t <= end + 3 * HOUR), hr.length >= 12 ? hr : [], p.tz).words
    .map((w) => `${dateLabel(ymdIn(p.tz, w.t))} ${hourWord(w.t, p.tz)}, ${p.title}: ${w.say.replace(/^[^:]*: /, "")}`).join("\n");
}
function townDay(s, ymd) {
  const plan = s.plan_id ? model.plan(s.plan_id) : null, pg = plan && model.planPage(plan), spot = pg && pg.spots[0], d = spot && arr(spot.days).find((x) => x.date === ymd), tz = str(s.tz) || ET, bits = [];
  const part = (k, x) => (x && (str(x.words) || isNum(x.pop)) ? `${k}: ` + [str(x.words), dayWet({ day: x }).replace("% ", "% chance of "), isNum(x.gust_ms) ? "gusts " + round(msToMph(x.gust_ms)) + " mph" : isNum(x.wind_ms) ? "wind " + round(msToMph(x.wind_ms)) + " mph" : "", str(x.amount).replace(/^New /, "")].filter(Boolean).join(", ") : "");
  const left = s.until && ymdIn(tz, s.until) === ymd && Number(zoned(new Date(s.until), tz, { hour: "2-digit", hourCycle: "h23" })) < 18;      // gone before evening: that night is the next town's
  if (d) bits.push(`high ${tempOf(d.high_k)}` + (left ? "" : `, low that night ${tempOf(d.low_k)}`), part("day", d.day), left ? "" : part("night", d.night));
  else {
    const c = BluebirdAssist.localFor({ name: s.place, lat: s.lat, lon: s.lon }, allCards());
    for (const x of c ? arr(c.payload.periods) : []) if (str(x.start_utc) && ymdOf(x.start_utc, tz) === ymd && Date.parse(x.end_utc) > Date.now() && !(left && !isNum(x.high_k))) bits.push(`${str(x.name)}: ${str(x.words)}`);
  }
  if (!bits.some(Boolean)) return "";
  const odds = plan && arr(plan.days).find((x) => x.date === ymd), over = arr(spot && spot.alerts).filter((a) => (!a.onset_utc || ymdOf(a.onset_utc, tz) <= ymd) && (!a.ends_utc || ymdOf(a.ends_utc, tz) >= ymd));
  const say = odds ? Object.keys(odds).filter((g) => g !== "date" && obj(odds[g]).p != null && isNum(odds[g].p)).map((g) => gword(g) + " " + pct(odds[g].p) + "%") : [];
  if (say.length) bits.push("the chance of " + say.join(", of "));
  for (const a of over) bits.push(str(a.event) + (a.ends_utc ? " until " + shortWhen(a.ends_utc, tz) : ""));
  return bits.filter(Boolean).join("; ");
}
function whereDays() {
  const w = here(), known = arr(w.p.stays).length > 0, stays = known ? staysAhead() : [], tz = w.tz, today = ymdIn(tz), out = [];
  let far = null;                                                  // days past any forecast, one line a town
  const flush = () => { if (far) out.push(`${far.from === far.to ? far.from : far.from + " to " + far.to}: in ${far.place}. No daily forecast on hand.`); far = null; };
  for (let i = 0; stays.length && i < 14; i++) {
    const ymd = ymdIn(tz, Date.now() + i * 24 * HOUR), mine = stays.filter((s) => ymdIn(s.tz, s.from) <= ymd && (!s.until || ymdIn(s.tz, s.until - 6 * HOUR) >= ymd));      // gone by 6 am: that day isn't spent there
    for (const s of mine) {
      const z = s.tz, moves = [mine.length > 1 && ymdIn(z, s.from) === ymd && ymd !== today ? "from " + hourWord(s.from, z) : "", s.until && ymdIn(z, s.until) === ymd ? "until " + hourWord(s.until, z) : ""].filter(Boolean).join(" ");
      const say = townDay(s, ymd), at = str(s.place) + (moves ? " " + moves : ""), label = dateLabel(ymd);
      if (!say && !moves) { if (far && far.place === at) far.to = label; else { flush(); far = { from: label, to: label, place: at }; } continue; }
      flush();
      out.push(`${label}${[" (today)", " (tomorrow)"][i] || ""}: in ${at}: ${say || "no daily forecast on hand"}.`.replace(/\.\.$/, "."));
    }
  }
  flush();
  const late = model.plans().filter((p) => !p.ended && (p.adding || p.updating)).map((p) => `${planTitle(p)}, ${planWhen(p)}`);
  if (out.length && late.length) out.push("Just added or changed, not in this list yet: " + late.join("; ") + ".");
  return out.join("\n");
}
/** What the forecasters said of one storm (now/stormteam/<spot>), and the way each expects. */
function stormTakes(p, s) {
  const at = Date.parse(obj(s.storm).pass_utc), t = arr(obj(payload("now/stormteam/" + str(p.key))).storms).find((q) => Math.abs(Date.parse(q.pass_utc) - at) <= 15 * HOUR && !!q.early === !!s.early);
  return arr(obj(t).takes).map((k) => `\n- ${str(k.name)}: ${str(k.take)}` + (isNum(k.pick) && arr(t.ways)[k.pick] ? ` (expects "${str(t.ways[k.pick].name)}"${str(k.sure) ? ", " + k.sure : ""})` : "")).join("");
}
/** The coming storms, from their cards (the Storms screen itself is a moving picture). */
function stormWords() {
  return cardsUnder("now/storm/").map((c) => obj(c.payload)).filter((p) => !p.none).map((p) => [p].concat(arr(p.more)).filter((s) => arr(s.ways).length && Date.parse(s.hide_after_utc) > Date.now())
    .map((s) => `${str(obj(s.at).place) ? str(s.at.place) + " (where his plans put him by then)" : str(p.place)}, storm passing about ${when(obj(s.storm).pass_utc, str(obj(s.at).tz) || str(p.tz) || ET)}${s.matters === false ? " (few runs bring it to him)" : ""}${s.early ? " (far off: its odds are untested)" : ""}. The ways it could go:\n`
      + s.ways.map((w) => `- ${w.name}: ${w.pct}% of the model runs. ${str(w.means)}`).join("\n") + stormTakes(p, s)).join("\n")).filter(Boolean).join("\n");
}
/** One screen by its link name: {id, title, text()}, or null when there is no such screen. */
function screenOf(id) {
  const r = parseHash("#" + id), a = r.arg;
  if (hashOf(r) !== id) return null;
  const view = (name) => () => nodeWords(PLAIN_VIEWS[name](a));
  switch (r.sub) {
    case null: return { id, title: { dashboard: "Today", kville: "K-ville" }[r.tab] || cap(r.tab), text: view(r.tab) };
    case "knows": return { id, title: "What Bluebird knows about him", text: view("knows") };
    case "storm": return stormWords() ? { id, title: "Storms: each coming storm and the ways it could go", text: stormWords } : null;
    case "score": return SC_PAGES[a] ? { id, title: "Scorecard: " + SC_PAGES[a], text: view("score") } : null;
    case "plan": { const p = model.plan(a); return p && { id, title: "The page of his plan: " + planTitle(p), text: () => datedLines(view("plan")(), planTitle(p)) }; }
    case "briefing": { const b = model.briefing(a); return b && { id, title: "Briefing, " + when(b.issued, model.where().tz) + ": " + str(b.question), text: view("briefing") }; }
    case "room": { const b = model.room(a); return b && { id, title: "What each forecaster said: " + str(b.question), text: view("room") }; }
    case "hours": { const p = model.hours(a); return p && { id, title: "Hour by hour in " + p.title, text: () => hoursWords(p, 240) }; }
    case "radar": return VIEWS.radar ? { id, title: "The radar map of the last hour", text: () => lsTeamWords() || "(a picture)" } : null;
    default: return VIEWS[r.sub] && !a ? { id, title: cap(r.sub), text: () => "(a picture)" } : null;
  }
}
/** The screens in front of Claude for every message, and the names of the rest. */
function screensNow() {
  const live = model.plans().filter((p) => !p.ended), brief = model.briefings(), mine = model.hoursHere(), soon = Date.now() + 48 * HOUR;
  const full = ["dashboard"].concat(mine ? ["hours-" + mine.place] : [], live.map((p) => "plan-" + p.id), "storm", brief.slice(0, 1).map((b) => "briefing-" + b.id), "kville");
  const on = hashOf(state.route), about = CHAT.about ? CHAT.about.id : "";
  for (const x of [about, on]) if (x && !full.includes(x) && screenOf(x)) full.push(x);
  const screens = full.map(screenOf).filter(Boolean).map((s) => { let text = ""; try { text = s.text(); } catch (e) { console.warn("chat: screen", s.id, e); }
    return { id: s.id, title: s.title, text: s.id === "hours-" + (mine || {}).place ? hoursWords(mine, 48) : text.slice(0, 9000) }; }).filter((s) => s.text);
  // an hourly chart for a plan that starts within two days, on its own page's words
  for (const p of live) { const c = Date.parse(p.start) < soon && p.spot ? model.hoursAt(p.spot, p) : null, s = c && c !== mine && !(mine && c.place === mine.place) && screens.find((x) => x.id === "plan-" + p.id); if (s) s.text += "\nHour by hour in " + c.title + " (#hours-" + c.place + "):\n" + hoursWords(c, 48); }
  const has = new Set(screens.map((s) => s.id));
  const towns = cardsUnder("now/").filter((c) => /^now\/[^/]+\/local$/.test(c.card_id)).map((c) => BluebirdAssist.localFor({ name: str(obj(c.payload).name), lat: obj(c.payload).lat, lon: obj(c.payload).lon }, [c]))
    .filter((c) => c && !live.some((p) => p.spot && BluebirdAssist.localFor(Object.assign({ name: str(p.spot.name) }, p.spot), [c])));
  if (towns.length) screens.push({ id: "dashboard", title: "Other towns with a fresh forecast (no screen of their own)", text: towns.map((c) => BluebirdAssist.localText(c.payload, str(c.payload.tz) || model.where().tz)).join("\n\n") });
  // sun, fog, humidity, tides, the past week: the town's own card in words (bb.plainwx), for the simple questions no screen shows
  const stays = staysAhead(), known = cardsUnder("now/").filter((c) => /^now\/[^/]+\/local$/.test(c.card_id) && str(obj(c.payload).plain)).map((c) => ({ c: c.payload, at: stays.findIndex((q) => BluebirdAssist.localFor({ name: q.place, lat: q.lat, lon: q.lon }, [c])) }));
  for (const k of known.sort((a, b) => (a.at < 0 ? 99 : a.at) - (b.at < 0 ? 99 : b.at)).slice(0, 3)) screens.push({ id: "dashboard", title: "More about the weather in " + str(k.c.name) + " (no screen shows this)", text: str(k.c.plain) });
  const more = ["plans", "briefings", "scorecard", "knows"].concat(brief.slice(1, 9).map((b) => "briefing-" + b.id), brief.slice(0, 4).map((b) => "room-" + b.id), model.hoursAll().map((p) => "hours-" + p.place),
    Object.keys(SC_PAGES).map((p) => "scorecard-" + p), model.plans().filter((p) => p.ended).slice(0, 4).map((p) => "plan-" + p.id)).filter((id) => !has.has(id)).map(screenOf).filter(Boolean).map((s) => ({ id: s.id, title: s.title }));
  return { screens, more };
}
const packWords = (t) => t.split("\n").filter((l) => !/\bbb\.[a-z]+|^\.\.\. cut to fit/.test(l)).join("\n").replace(/\n+[^\n]+:\s*$/, "").trim();
/** Everything the Chief reads before a message (BluebirdAssist.chiefBrief). */
function chatContext() {
  const w = model.where(), tz = w.tz, now = nowDate(), s = screensNow(), on = screenOf(hashOf(state.route)) || { id: hashOf(state.route), title: viewTitle(state.route) };
  const old = chatStore().turns.filter((t) => t.chat !== CHAT.id && t.text).slice(-16).map((t) => (t.who === "owner" ? (t.at ? dayLabel(t.at, tz) + ", " : "") + "Owner: " : "You: ") + t.text.slice(0, 220));
  const open = requestsShown().filter((r) => requestOpen(r) && !isPlaceTap(r.text)).map((r) => (r.mode === "full" || r.mode === "live" ? "a full briefing" : "an answer") + " on “" + r.text.slice(0, 120) + "”");
  return Object.assign(s, {
    now: `It is ${zoned(now, tz, { weekday: "long", day: "numeric", month: "long", year: "numeric" })}, ${clock(now, tz)}, in ${w.place}, where he is${w.line ? ` (${w.line})` : ""}. Plans are in Eastern time.${daysInWords(10) ? " Which town each day belongs to: " + daysInWords(10) + ". Speak of a day's weather for that day's town." : ""}`,
    days: whereDays(), device: wide() ? "Mac" : "phone", onScreen: { id: on.id, title: on.title }, about: CHAT.about ? `${CHAT.about.label} (#${CHAT.about.id})` : "",
    pack: packWords(str(obj(model.pack()).text)), earlier: old.join("\n"), working: open.length ? "Already on its way to him: " + open.join("; ") + "." : "", speaking: speakingNotes() });
}

const seatNames = (seats) => seats.map((s) => (s === "chief" ? "the Chief" : /^(red-team|wildcard)$/.test(s) ? "the " + SEAT_WORD[s] : "the " + SEAT_WORD[s])).join(" and ");
function roomHere() {
  const a = CHAT.about && /^(briefing|room)-/.test(CHAT.about.id) ? CHAT.about.id.replace(/^\w+-/, "") : "", b = [a, caseOnScreen()].find((id) => id && model.room(id));
  return b ? model.room(b) : null;
}
/** The briefing a forecaster talks from: that one, else the newest they met on. */
function roomNow() { const b = roomHere() ? null : model.briefings().find((x) => model.room(x.id)); return b ? model.room(b.id) : roomHere(); }
function speakingNotes() {
  if (!CHAT.with) return null;
  const room = roomNow();
  const notes = CHAT.with.map((s) => `${seatNames([s])}: you are ${BluebirdAssist.ROLES[s]}.\n${(room && BluebirdAssist.seatBrief(room, s)) || "(no notes from a recent briefing)"}`).join("\n\n");
  return { names: seatNames(CHAT.with), notes: notes + (CHAT.with.length > 1 ? "\n\nLet each speak in turn, starting its line with its name and a colon, and answer the other." : "") };
}
function setSpeaker(seats) {
  const s = arr(seats).map(str).filter((x) => x !== "chief" && BluebirdAssist.SPEAKERS.includes(x)).slice(0, 3);
  CHAT.with = s.length ? s : null;
  return CHAT.with;
}

// ------------------------------------------------------------------ what it can do: tools that run here, in the page
function doAct(turn, act, send) {
  const req = send ? makeRequest(Object.assign({ mode: "known" }, send)) : null;
  if (send && send.chat) req.chat = send.chat;
  turn.acts = arr(turn.acts).concat([Object.assign({ id: "a-" + Math.random().toString(36).slice(2, 9) }, act, req ? { req: req.id } : {})]);
  chatSave();
  if (req) sendRequest({ req, quiet: true });
  return "Done, and he sees it with an Undo button: " + act.did + ".";
}
const planWords = (p) => `${planTitle(p)}, ${planWhen(p)}`;
const T = (props, need) => ({ type: "object", properties: props, required: need || [] });
const S = (description) => ({ type: "string", description });
const ASKS = { type: "array", description: "What he wants to know, as lines code can work out: any snow is over 0.1, any rain over 0.01, a freeze is low 32.", items: T({ what: { type: "string", enum: ["snow", "rain", "low", "high", "gust", "thunder"] },
  over: { type: "number", description: "the line, in inches, °F or mph" }, from: S("first local day, YYYY-MM-DD"), to: S("last local day, YYYY-MM-DD"),
  place: S("only when these days are in another town than `place`: that town, with its state"), lat: { type: "number" }, lon: { type: "number" } }, ["what", "from", "to"]) };
function chatTools(turn) {
  const words = str(turn.text), findPlan = (id) => { const p = model.plan(str(id).toLowerCase().replace(/^(#?plan[-:])/, "")); if (!p) throw new Error("no such plan; the plan's id is in its screen's link, #plan-<id>"); return p; };
  return [
    { name: "look_up", reads: true, description: "Read screens of the app that aren't in front of you, by link name (briefing-..., room-... for what each forecaster said and why, hours-..., scorecard-..., knows).",
      inputSchema: T({ screens: { type: "array", items: { type: "string" } } }, ["screens"]),
      run: (a) => { const ids = arr(a.screens).map((x) => str(x).replace(/^#/, "").toLowerCase()).slice(0, 4), got = ids.map(screenOf);
        chatDoing(got.find(Boolean) ? "Reading up" : ""); return ids.map((id, i) => (got[i] ? `### ${got[i].title} (#${id})\n${got[i].text().slice(0, 24000 / ids.length)}` : `#${id}: no such screen`)).join("\n\n"); } },
    { name: "get_fresh_numbers", description: "Have the desk pull the newest model runs and work out something no screen has: a town without a forecast here, an amount, the chance for each day or night up to two weeks out (any temperature, rain, snow or gust), whether odds changed, or anything a weather app would know about any town on earth: sun, fog, humidity, feels-like, hours, tides, sea, UV, air quality, the past week, what is normal. When his days fall in two of his towns, one ask for each town. About 3 minutes; the answer lands in this chat by itself.",
      inputSchema: T({ need: S("what to work out, in a line"), place: S("the town, with its state or country"), lat: { type: "number" }, lon: { type: "number" }, asks: ASKS }, ["need"]),
      run: (a) => { if (turn.req) return "Already on its way."; const place = BluebirdAssist.placeOf({ name: a.place, lat: a.lat, lon: a.lon });
        askDesk(turn, str(a.need), place, place ? BluebirdAssist.forecastLines(arr(a.asks).map((x) => { const own = BluebirdAssist.placeOf({ name: x && x.place, lat: x && x.lat, lon: x && x.lon }) || place; return Object.assign({}, x, { place: own.name, lat: own.lat, lon: own.lon }); })) : []); return "On its way: about 3 minutes. He sees that it's coming, and it lands here."; } },
    { name: "order_full_briefing", description: "Convene the whole team for a full briefing, about 40 minutes. When he asks for one.", inputSchema: T({ about: S("what it should answer, in his words, with the place and days if the chat has them") }, ["about"]),
      run: (a) => orderBriefing(turn, str(a.about) || words) },
    { name: "add_plan", description: "Add a trip, drive, flight or outing to his plans, so its weather is watched. Also when he says where he will be on coming days.",
      inputSchema: T({ place: S("the town, with its state or country"), start: S("first day, e.g. Sat 9 March, with a time if he gave one"), end: S("last day, if more than one"), want: S("the weather he hopes for or fears, only if he said so") }, ["place", "start"]),
      run: (a) => { const dates = [str(a.start), str(a.end)].filter(Boolean).join(" to "), bits = [str(a.place), dates, str(a.want) ? "want: " + str(a.want) : ""].filter(Boolean).join("; ");
        return doAct(turn, { kind: "add", label: `${str(a.place)}, ${dates}`, doing: "Adding it to your plans", done: "In your plans", did: `added ${str(a.place)}, ${dates}, to his plans` }, { text: `Add this plan: ${words} [${bits}]` }); } },
    { name: "change_plan", description: "Change one of his plans. New times: give both start and end. Anything else (the place, what he wants from the weather): say it in `change`.",
      inputSchema: T({ plan: S("the plan's id"), start: S("Eastern, YYYY-MM-DDTHH:MM"), end: S("Eastern, YYYY-MM-DDTHH:MM"), change: S("the change in words, when it isn't only the times"), show: S("with `change`: what he reads on the card, said to him in under eight words, e.g. Ends an hour later") }, ["plan"]),
      run: (a) => { const p = findPlan(a.plan), t = str(p.title) || planTitle(p), s = etToUtc(str(a.start).slice(0, 16)), e = etToUtc(str(a.end).slice(0, 16));
        if (!str(a.change)) {
          if (!s || !e || e <= s) throw new Error("give start and end, both as YYYY-MM-DDTHH:MM, end after start");
          return doAct(turn, { kind: "time", label: `${planTitle(p)}, ${planWhen(Object.assign({}, p, { start: s, end: e }))}`, doing: "Changing it", done: "Changed", did: `moved ${planTitle(p)} to ${str(a.start)} until ${str(a.end)}`, undo: `Change the time of this plan: ${t} (plan ${p.id}) to ${p.start}/${p.end}` },
            { text: `Change the time of this plan: ${t} (plan ${p.id}) to ${s}/${e}` }); }
        return doAct(turn, { kind: "change", label: planTitle(p) + (str(a.show) ? ": " + str(a.show).slice(0, 60) : ""), doing: "Changing it", done: "Changed", did: `changed the plan ${planTitle(p)}: ${str(a.change)}` },
          { text: `Change my plan ${t} (plan ${p.id}): ${str(a.change)}${s && e ? `. New times: ${str(a.start)} to ${str(a.end)} Eastern` : ""}` }); } },
    { name: "remove_plan", description: "Take a plan off his plans.", inputSchema: T({ plan: S("the plan's id") }, ["plan"]),
      run: (a) => { const p = findPlan(a.plan), t = str(p.title) || planTitle(p); return doAct(turn, { kind: "remove", label: planWords(p), doing: "Removing it", done: "Off your plans", did: `removed ${planWords(p)} from his plans`, undo: `Put this plan back: ${t} (plan ${p.id})` },
        { text: `Remove this plan: ${t} (plan ${p.id})` }); } },
    { name: "watch_place", description: "Keep an eye on a town's weather with no dates, or stop.", inputSchema: T({ place: S("the town, with its state"), stop: { type: "boolean" } }, ["place"]),
      run: (a) => doAct(turn, { kind: "watch", label: str(a.place), doing: a.stop ? "Stopping" : "Adding it", done: a.stop ? "Not watched any more" : "Watched every day", did: (a.stop ? "stopped watching " : "started watching ") + str(a.place) },
        { text: (a.stop ? "Stop watching this place: " : "Watch this place, no dates: ") + str(a.place) }) },
    { name: "set_where", description: "He is somewhere else right now than the app thinks (a stay that hasn't started is add_plan). Or go back to following his calendar.", inputSchema: T({ place: S("the town, with its state or country"), until: S("his last day there, if he said"), calendar: { type: "boolean" } }),
      run: (a) => { const back = a.calendar || !str(a.place); return doAct(turn, { kind: "where", label: back ? "Following your calendar" : "You're in " + str(a.place) + (str(a.until) ? " until " + str(a.until) : ""), doing: "Setting it", done: "Set", did: back ? "set the app to follow his calendar" : `set where he is to ${str(a.place)}` },
        { text: back ? "Follow my calendar again" : "I'm here now: " + str(a.place).replace(/[()]/g, "") + (str(a.until) ? " until " + str(a.until) : "") }); } },
    { name: "tell_the_desk", description: "Anything else to remember, forget or set: how he likes things, what he cares about, which pushes he gets, when it stays quiet, K-ville settings. Say it in one plain sentence.", inputSchema: T({ say: S("the sentence, in his voice") }, ["say"]),
      run: (a) => doAct(turn, { kind: "tell", label: str(a.say), doing: "Saving it", done: "Saved", did: "passed on: " + str(a.say) }, { text: str(a.say) }) },
    { name: "undo_last", description: "Undo the last thing that was changed for him.", inputSchema: T({}), run: () => undoNewest() || "There is nothing to undo right now." },
    { name: "bring_in", description: "When he asks to talk with a forecaster (or have two argue): from this reply on you speak as them, until he wants the Chief back (\"chief\").",
      inputSchema: T({ seats: { type: "array", items: { type: "string", enum: BluebirdAssist.SPEAKERS } } }, ["seats"]),
      run: (a) => { const s = setSpeaker(a.seats); return s ? `You are now ${seatNames(s)}. Answer him as them, first person, short.\n\n${speakingNotes().notes}` : "You are the Chief again."; } },
    { name: "open_screen", description: "Take him to a screen now. Only when he asks to be shown or taken there.", inputSchema: T({ screen: S("a link name, e.g. scorecard or plan-...") , hourly_for: S("instead of screen: a town, for its hour-by-hour chart (works for any town)") }),
      run: (a) => { if (str(a.hourly_for)) { openHours(str(a.hourly_for)); turn.went = true; return "Opened."; } const s = screenOf(str(a.screen).replace(/^#/, "").toLowerCase()); if (!s) throw new Error("no such screen"); go(s.id); turn.went = true; return "Opened: " + s.title; } },
  ];
}
function askDesk(turn, need, place, forecast) {
  if (place) turn.place = place;
  if (arr(forecast).length) turn.forecast = forecast;
  const before = chatHistory(chatTurns(turn.chat).filter((t) => t !== turn)), room = CHAT.with ? roomNow() : roomHere();
  const req = BluebirdAssist.chatRequest(turn.text, chatStore().id, before, need, room, CHAT.with, { forecast: arr(turn.forecast), place: turn.place || null });
  turn.req = req.id;
  chatSave();
  sendRequest({ req, quiet: true });
}
function orderBriefing(turn, about) {
  const mine = chatTurns(turn.chat).filter((t) => t.who === "owner"), said = mine.filter((t) => t !== turn).slice(-4).reverse();
  const forecast = mine.slice(-4).reverse().flatMap((t) => arr(t.forecast).map((x) => Object.assign({ said: t.text.slice(0, 300) }, x))).slice(0, 4), placed = mine.slice().reverse().find((t) => t.place);
  const chat = BluebirdAssist.chatRequest(about, chatStore().id, chatHistory(chatTurns(turn.chat).filter((t) => t !== turn)), "", null, null, { forecast, place: placed ? placed.place : null }).chat;
  return doAct(turn, { kind: "briefing", label: "Full briefing", doing: "On its way: about 40 minutes. You'll get a push", done: "Ready", did: "ordered a full briefing: about 40 minutes, he gets a push" },
    { text: about || (said[0] && said[0].text) || turn.text, mode: "full", chat }).replace(" with an Undo button", "");
}

// ------------------------------------------------------------------ Undo
/** What one tap on Undo sends for something done here, or null while there is nothing to take back yet. */
function undoFor(a) {
  if (a.undone || a.kind === "briefing") return null;
  if (a.undo) return { text: a.undo };
  const r = rowOf(a.req), u = obj(r && r.undo);
  const plan = a.kind === "add" && r && r.status === "done" ? r.links.find((l) => /^(plans|trips)$/.test(str(l.tab)) && str(l.id)) : null, p = plan && model.plan(str(plan.id));
  if (plan) return { text: `Remove this plan: ${p ? str(p.title) || planTitle(p) : a.label} (plan ${plan.id})` };      // the plan leaves the page at once
  return str(u.change_id) ? { action: "undo", change_id: u.change_id, text: "Undo: " + a.label } : null;
}
function undoAct(a) {
  const u = undoFor(a);
  if (!u) return false;
  a.undone = true;
  chatSave();
  sendRequest({ req: makeRequest(Object.assign({ mode: "known" }, u)), quiet: true });
  renderChat();
  return true;
}
/** The newest thing done in this chat, else the newest change with an Undo anywhere. -> words, or "" when there is none. */
function undoNewest() {
  const a = chatTurns(CHAT.id).flatMap((t) => arr(t.acts)).reverse().find((x) => undoFor(x));
  if (a && undoAct(a)) return "Undone: " + a.label;
  const u = lastUndo();
  if (!u) return "";
  undoLast();
  return "Undone: " + str(u.request_text);
}

// ------------------------------------------------------------------ a message
function chatDoing(words) { CHAT.busy = words || CHAT.busy; renderChat(); }
async function chatSend(text) {
  const say = str(text).trim();
  if (CHAT.busy || !say) return;
  const now = BluebirdAssist.localRoute(say);
  if (now) { if (now.action === "undo") toast(undoNewest() ? "Undone." : "Nothing to undo right now.", null, "ok"); else { if (now.action === "hours") openHours(now.place); else go(now.to); if (!wide()) closeChat(); } renderChat(); return; }
  if (!CHAT.id) CHAT.id = newChatId();
  const turn = { who: "owner", text: say, at: iso(nowDate()), chat: CHAT.id };
  if (CHAT.about) turn.about = CHAT.about.id;
  chatStore().turns.push(turn);
  await chatAnswer(turn);
}
async function chatAnswer(turn) {
  const th = chatStore(), before = chatTurns(turn.chat).slice(0, chatTurns(turn.chat).indexOf(turn)), history = chatHistory(before);
  delete turn.err;
  const began = Date.now();
  CHAT.busy = "Thinking"; CHAT.id = turn.chat;
  chatSave(); renderChat(true);
  await new Promise((f) => setTimeout(f, 0));
  const sample = await sampleOrNull(), can = sample && sample.limits ? await sample.limits().catch(() => null) : null;
  let res = { status: "none" };
  if (sample && !(can && !can.tools)) res = await BluebirdAssist.chiefTurn(Object.assign(chatContext(), { text: turn.text, history, tools: chatTools(turn).slice(0, can ? can.tools.maxCount || 99 : 99), knows: (id) => !!screenOf(id) }), sample);
  const reply = (t, links) => th.turns.splice(th.turns.indexOf(turn) + 1, 0, Object.assign({ who: CHAT.with ? CHAT.with[0] : "chief", text: t, at: iso(nowDate()), chat: turn.chat }, CHAT.with && CHAT.with.length > 1 ? { seats: CHAT.with } : {}, arr(links).length ? { links } : {}));
  if (res.status === "ok") { if (res.text || res.links.length) reply(res.text, res.links); turn.took = Math.round((Date.now() - began) / 1000); if (res.again) turn.again = res.again; if (arr(res.dropped).length) turn.dropped = res.dropped; }
  else if (res.status === "error" && !arr(turn.acts).length && !turn.req) { console.warn("chat", res.error); turn.err = /rate|limit|quota/i.test(str(res.error)) ? "Claude is busy right now. Try again in a minute." : "That didn't go through."; }
  else if (!turn.req && !arr(turn.acts).length) {               // no Claude here, or a number nothing backs: the desk works it out
    if (res.status === "unbacked") reply("Let me check that on fresh numbers.");
    askDesk(turn, res.status === "unbacked" ? "the numbers for what he asked" : "answer this", turn.place, turn.forecast);
  }
  CHAT.busy = "";
  chatSave();
  render(false);
  chatScroll();
  if (turn.went && !wide()) closeChat("link");
  if (sample && res.status === "ok" && !arr(turn.acts).length) chatSort(turn, history, sample);
}
async function chatSort(turn, history, sample) {
  if (!arr(turn.forecast).length) {
    const today = zoned(nowDate(), model.where().tz, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const towns = staysAhead().map((s) => `${s.place} (${s.lat}, ${s.lon})` + (s.until ? " until " + ymdIn(s.tz, s.until) : "")).join(", then ");
    const got = await BluebirdAssist.askedLines(turn.text, history, today + (towns ? ". He is in " + towns : ""), sample);
    if (got.forecast.length) turn.forecast = got.forecast;
    if (got.place && !turn.place) turn.place = got.place;
  }
  if (arr(turn.forecast).length && !turn.req) requestSaveInstant(turn);
  if (turn.forecast || turn.place) chatSave();
}

// ------------------------------------------------------------------ opening and closing
function openChat(o) {
  const q = o || {}, was = CHAT.open;
  closeSheet();
  if (q.chat) startChat(q.chat);
  else if (q.about) startChat("", q.about);
  else if (!was) { const back = Date.now() - CHAT.left < CHAT_RESUME_MS ? CHAT.id : ""; if (q.text) startChat(""); else if (back && chatTurns(back).length) CHAT.earlier = CHAT.picking = false; else startChat(chatWaiting()); }
  CHAT.open = true; CHAT.left = 0; CHAT.hint = str(q.hint);
  const el = $("chat"), input = $("chat-input");
  if (!was) { el.hidden = false; void el.offsetWidth; }
  document.body.classList.add("chat-open");
  chatFit();
  renderChat(true);
  if (q.draft) { input.value = q.draft; chatGrow(); }
  if (!q.text && !(q.chat && !wide())) { input.focus({ preventScroll: true }); input.setSelectionRange(input.value.length, input.value.length); }
  if (q.text) chatSend(q.text);
}
/** Show one chat, or a clean one. */
function startChat(id, about) {
  const turns = id ? chatTurns(id) : [], last = turns.filter((t) => t.who !== "owner").pop(), from = str((turns.find((t) => t.about) || {}).about);
  Object.assign(CHAT, { id: id || newChatId(), earlier: false, picking: false, about: about || (from ? aboutOf(from) : null) });
  setSpeaker(last ? arr(last.seats).length ? last.seats : [last.who] : []);
}
/** What a chat is about, from the screen's link name: {id, label}. */
function aboutOf(id) {
  const [, kind, x] = /^(\w+)-(.+)$/.exec(str(id)) || [], p = kind === "plan" && model.plan(x), b = /^(briefing|room)$/.test(kind) && model.briefing(x);
  return p ? { id, label: planTitle(p) } : b ? { id: "briefing-" + x, label: "the " + (dayLabel(b.issued, model.where().tz)) + " briefing" } : null;
}
function closeChat(why) {
  if (!CHAT.open) return;
  CHAT.open = false; CHAT.left = why === "link" ? Date.now() : 0; CHAT.earlier = CHAT.picking = false;
  $("chat-input").blur();
  $("chat").hidden = true;
  document.body.classList.remove("chat-open");
  chatFit(); render(false);
}

// ------------------------------------------------------------------ drawing it
/** Claude's words: short paragraphs, **bold**, and a dash list if it ever makes one. Text only, never markup. */
function chatWords(text) {
  const rich = (s) => s.split(/(\*\*[^*]+\*\*)/).map((x) => (/^\*\*.+\*\*$/.test(x) ? h("b", x.slice(2, -2)) : x.replace(/`/g, "")));
  return str(text).split(/\n+/).filter((l) => l.trim()).map((l) => (/^\s*[-•*] /.test(l) ? h("p.li", ...rich(l.replace(/^\s*[-•*] /, ""))) : h("p", ...rich(l))));
}
function chatLink(l, turn) {
  if (l.to === "full-briefing") {
    const asked = arr(turn && turn.acts).some((a) => a.kind === "briefing");
    return asked ? null : h("button.chat-go", { type: "button", onclick: () => { orderBriefing(turn, turn.text); renderChat(true); } }, l.label, h("span.chat-t", "about 40 min"));
  }
  if (!screenOf(l.to)) return null;
  return h("a.chat-go", { href: "#" + l.to, onclick: () => { if (!wide()) closeChat("link"); } }, l.label, icon("chevron", 16));
}
const chatWait = (words) => h("p.chat-wait", { role: "status" }, h("span.chat-dots", { "aria-hidden": "true" }, h("i"), h("i"), h("i")), words);
function actRow(a) {
  const r = rowOf(a.req), bad = r && requestBad(r), open = !r || requestOpen(r), row = h("div.chat-act", { "data-act-kind": a.kind, "data-state": a.undone ? "undone" : bad ? "bad" : open ? "open" : "done" });
  const yes = !a.undone && r && !open && !bad && str(obj(r.confirm).change_id);
  const note = a.undone ? "Undone" : bad ? "Didn't go through" : open ? a.doing + (a.kind === "briefing" ? "" : ". Usually 1 to 2 minutes; you can close this.") : yes ? "Waiting for your OK" : a.done;
  row.append(h("span.chat-tick", { "aria-hidden": "true" }, a.undone || bad || yes ? null : open ? h("span.spinner") : icon("check", 16)), h("div.chat-what", h("b", a.label), h("span", note)));
  if (bad) row.append(h("button.chat-undo", { type: "button", onclick: () => { retryRequest(r, { quiet: true }); } }, "Try again"));
  else if (yes) row.append(...replyActions(r).slice(0, 1));
  else if (a.kind === "briefing" && r && r.case && model.briefing(r.case)) row.append(h("a.chat-undo", { href: "#briefing-" + r.case, onclick: () => { if (!wide()) closeChat("link"); } }, "Read it"));
  else if (undoFor(a)) row.append(h("button.chat-undo", { type: "button", onclick: () => undoAct(a) }, "Undo"));
  // the desk had something to say instead of a change: a question, or why it couldn't
  const back = r && !open && !a.undone && !a.undo && a.kind !== "briefing" && !str(obj(r.undo).change_id) && !yes ? r.links.length && a.kind === "add" ? "" : str(r.error) || answerPreview(r.reply || {}) : "";
  return back ? h("div", row, h("p.chat-said", back)) : row;
}
/** The desk's part of an answer: on its way, here, or lost. */
function deskPart(t) {
  const r = rowOf(t.req);
  if (!r) return [];
  if (requestOpen(r)) { const s = arr(r.steps), step = s.length ? str(s[s.length - 1].text) : ""; return [chatWait(h("span", step || "Checking fresh numbers", h("span.chat-t", "About 3 minutes. You can close this; you'll get a push.")))]; }
  if (requestBad(r)) return [h("p.chat-err", r.status === "overdue" ? "That one didn't come back." : "That didn't go through" + (r.error ? ": " + r.error : ".")), h("button.chat-undo", { type: "button", onclick: () => { retryRequest(r, { quiet: true }); } }, "Try again")];
  if (CHAT.open) markAnswersSeen([r.id]);
  const ch = obj(obj(r.reply).chat), acts = replyActions(r), out = deskWords(t).map((x) => chatSays(x.who, x.text)).concat(deskDays(r).map(chatDays));
  const p = t.place && model.plans().find((x) => !x.ended && x.spot && isNum(x.spot.lat) && Math.hypot(x.spot.lat - t.place.lat, x.spot.lon - t.place.lon) < 0.1);
  if (p) out.push(h("div.chat-links", chatLink({ label: "See " + planTitle(p).split(",")[0], to: "plan-" + p.id }, t)));
  if (acts.length) out.push(h("div.chat-links", ...acts));
  if (str(ch.recheck) && !arr(t.acts).some((a) => a.kind === "briefing")) out.push(h("div.chat-links", chatLink({ label: "Get a full briefing", to: "full-briefing" }, t)));
  return out;
}
/** Every day's chance under an answer to "which days ...?": a small bar each, paler where it is early to say. */
function chatDays(g) {
  const night = !!g.days[0].night, box = h("div.chat-days", { role: "list" }), early = g.days.some((d) => d.sure === "rough"), many = g.days.length > 9;      // many: no room for a % on each
  for (const d of g.days) {
    const [wd] = dateLabel(d.day).split(" "), say = `chance of ${g.what} ${d.pct}%` + (isNum(d.temp_f) ? `, ${night ? "low" : "high"} about ${d.temp_f}°F` : "");
    box.append(h("div.col", { role: "listitem", "data-day": d.day, "data-place": g.place, "data-say": say, "data-sure": str(d.sure), "aria-label": `${dateLabel(d.day)}${night ? " night" : ""}: ${say}` },
      h("span.v", d.pct + (many ? "" : "%")), h("span.track", h("span.bar", { style: { height: Math.max(2, Math.min(100, d.pct)) + "%" } })), h("span.d", wd), h("span.n", String(Number(d.day.slice(8))))));
  }
  return h("div.chat-daybox", h("p", `Chance of ${g.what} each ${night ? "night" : "day"}${many ? ", in %" : ""}, ${g.place}` + (early ? ". Paler is early to say." : "")), box);
}
/** Words from the Chief stand alone; a forecaster's carry their name. */
function chatSays(who, text) { return h("div.chat-says", { "data-seat": who }, who !== "chief" && who !== "owner" ? h("div.chat-who", bird(SEAT_BIRD[who] || "bluebird", 22), SEAT_WORD[who] || "") : null, ...chatWords(text)); }
/** A reply of Claude's: the answer at once, the rest behind More. */
function chatReply(who, t) {
  const f = CHAT.more.has(t.at) ? { text: t.text, more: "" } : BluebirdAssist.foldReply(t.text), box = chatSays(who, f.text);
  if (f.more) box.append(h("button.chat-undo.chat-more", { type: "button", "aria-expanded": "false", onclick: () => { CHAT.more.add(t.at); renderChat(); } }, "More"));
  return box;
}
function chatLog() {
  const log = h("div.chat-turns"), turns = chatTurns(CHAT.id);
  turns.forEach((t, i) => {
    if (t.who === "owner") {
      log.append(h("div.chat-me", h("p", t.text)));
      const next = turns[i + 1], said = next && next.who !== "owner";
      if (!said) log.append(...afterTurn(t));
    } else {
      if (t.text) log.append(chatReply(arr(t.seats).length > 1 ? "chief" : t.who, t));
      const mine = turns.slice(0, i).reverse().find((x) => x.who === "owner"), last = !turns[i + 1] || turns[i + 1].who === "owner", links = arr(t.links).map((l) => chatLink(l, mine || t)).filter(Boolean);
      if (links.length) log.append(h("div.chat-links", ...links));
      if (last && mine) log.append(...afterTurn(mine));
    }
  });
  if (CHAT.busy) log.append(chatWait(CHAT.busy));
  return log;
}
function afterTurn(t) {
  const out = arr(t.acts).map(actRow);
  if (t.req) out.push(...deskPart(t));
  if (t.err) out.push(h("p.chat-err", t.err), h("button.chat-undo", { type: "button", onclick: () => chatAnswer(t) }, "Try again"));
  return out;
}
function chatStarters() {
  const about = CHAT.about ? CHAT.about.id : hashOf(state.route), live = model.plans().filter((p) => !p.ended && !/^p-/.test(p.id)), next = live.find((p) => p.id === about.replace(/^plan-/, "")) || null;
  if (next) return ["When's the worst of it?", "What should I bring?", "Has it changed since yesterday?"];
  if (/^(briefing|room)-/.test(about)) return ["Is this changing?", "What would change your mind?", "What's the worst case?"];
  const place = (p) => planTitle(p).split(",")[0], trips = live.filter((p) => p.type === "trip" && Date.parse(p.end) > Date.now() + 12 * HOUR), trip = trips.find((p) => Date.parse(p.start) > Date.now()) || trips[0];
  return ["Do I need to worry about today?", trip ? "How's " + place(trip) + " looking?" : "What should I watch this week?", "I'm going to…"];
}
function chatEmpty() {
  const chips = chatStarters().map((q) => h("button.chat-chip", { type: "button", onclick: () => { if (/…$/.test(q)) { const i = $("chat-input"); i.value = q.replace("…", " "); chatGrow(); i.focus(); i.setSelectionRange(i.value.length, i.value.length); } else chatSend(q); } }, q));
  return h("div.chat-empty", h("p.chat-hi", CHAT.about ? "What do you want to know about " + CHAT.about.label + "?" : CHAT.with ? "Go ahead, ask." : "Ask me anything, or tell me your plans."), h("div.chat-chips", ...chips));
}
function chatOld() {
  const by = new Map();
  for (const t of chatStore().turns) if (t.chat !== CHAT.id || CHAT.earlier) { if (!by.has(t.chat)) by.set(t.chat, []); by.get(t.chat).push(t); }
  return [...by].map(([id, turns]) => ({ id, first: turns.find((t) => t.who === "owner"), last: turns.filter((t) => t.who !== "owner" && t.text).pop() })).filter((c) => c.first).reverse();
}
function chatEarlier() {
  const list = chatOld();
  return h("div.chat-old", h("h2", "Earlier chats"), ...list.slice(0, 30).map((c) => h("button.chat-oldrow", { type: "button", onclick: () => { startChat(c.id); renderChat(true); } },
    h("b", c.first.text), c.last ? h("span", c.last.text.replace(/\*\*/g, "")) : null, h("small", when(c.first.at, model.where().tz)))));
}
function chatPicker() {
  const room = roomNow(), on = new Set(room ? arr(room.seats).map((s) => s && s.seat) : []);
  const pick = (seats) => { setSpeaker(seats); CHAT.picking = false; renderChat(true); $("chat-input").focus({ preventScroll: true }); };
  return h("div.chat-pick", h("h2", "Who do you want to talk to?"), ...["chief"].concat(DEBATERS.filter((s) => on.has(s) || !on.size)).map((s) => h("button.chat-pickrow", { type: "button", "aria-pressed": String(s === "chief" ? !CHAT.with : !!CHAT.with && CHAT.with.includes(s)), onclick: () => pick([s]) },
    bird(SEAT_BIRD[s] || "bluebird", 38), h("span", h("b", s === "chief" ? "Chief" : SEAT_WORD[s]), h("span", cap(PICK_WORDS[s]))))));
}
const PICK_WORDS = { chief: "speaks for the whole team", "observations-analyst": "what is happening right now", "local-analyst": "the lay of the land and the local office", "ensemble-analyst": "how far the models disagree", "mesoscale-analyst": "timing, bands and rain or snow",
  "red-team": "why the forecast could be wrong", wildcard: "what nobody has thought of" };
function chatHead() {
  const w = CHAT.with, name = CHAT.earlier ? "Earlier" : w ? w.map((s) => SEAT_WORD[s]).join(" and ") : "Chief";
  const face = h("span.chat-face", { "aria-hidden": "true" }, bird(SEAT_BIRD[w ? w[0] : "chief"] || "bluebird", 44));
  return h("header.chat-head", h("span.chat-grab", { "aria-hidden": "true" }),
    CHAT.earlier || CHAT.picking ? h("button.chat-name", { type: "button", onclick: () => { CHAT.earlier = CHAT.picking = false; renderChat(true); } }, icon("back", 20), h("span", "Back"))
      : h("button.chat-name", { type: "button", "aria-label": name + ". Talk to someone else", onclick: () => { CHAT.picking = true; renderChat(true); } }, face, h("b", name), h("span.chat-down", { "aria-hidden": "true" }, icon("chevron", 15))),
    h("span.chat-tools", w && !CHAT.earlier && !CHAT.picking ? h("button.chat-top.chat-back", { type: "button", onclick: () => { setSpeaker([]); renderChat(true); } }, "Back to the Chief")
      : !CHAT.earlier && chatTurns(CHAT.id).length ? h("button.chat-top", { type: "button", onclick: () => { startChat(""); renderChat(true); $("chat-input").focus({ preventScroll: true }); } }, "New") : null,
    !CHAT.earlier && !w && chatOld().length ? h("button.chat-top", { type: "button", onclick: () => { CHAT.earlier = true; CHAT.picking = false; renderChat(true); } }, "Earlier") : null,
    h("button.chat-x", { type: "button", "aria-label": "Close", onclick: () => closeChat() }, icon("x", 20))));
}
function renderChat(fresh) {
  if (!CHAT.open) return;
  const el = $("chat"), log = $("chat-log"), end = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  const view = CHAT.earlier ? "earlier" : CHAT.picking ? "pick" : chatTurns(CHAT.id).length ? CHAT.id : "empty", node = view === "earlier" ? chatEarlier() : view === "pick" ? chatPicker() : view === "empty" ? chatEmpty() : chatLog();
  morphChildren($("chat-headbox"), [chatHead()]);
  if (CHAT.drawn !== view) log.replaceChildren(node); else morphChildren(log, [node]);
  CHAT.drawn = view;
  el.dataset.view = view === CHAT.id ? "talk" : view;
  $("chat-form").hidden = view === "earlier" || view === "pick";
  chatGrow();
  $("chat-input").placeholder = CHAT.hint || (CHAT.with ? "Ask " + seatNames(CHAT.with) + "…" : chatTurns(CHAT.id).length ? "Reply…" : "Ask, plan, or change anything");
  if (fresh || end) chatScroll(fresh);
  if (typeof lsUnder === "function") lsUnder();
}
/** The newest words in view: the end of the chat, or its start for a list. */
function chatScroll(fresh) { const log = $("chat-log"); log.scrollTop = $("chat").dataset.view === "talk" ? log.scrollHeight : fresh ? 0 : log.scrollTop; }
function chatGrow() { const i = $("chat-input"); $("chat-send").disabled = !!CHAT.busy || !i.value.trim(); i.style.height = "auto"; i.style.height = Math.min(140, i.scrollHeight) + "px"; }
/** The panel keeps clear of the phone's keyboard, and what is under it can't be reached until it closes. */
function chatFit() {
  const vv = window.visualViewport, el = $("chat"), phone = !wide();
  if (vv) { el.style.setProperty("--chat-up", Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop)) + "px"); el.style.setProperty("--chat-h", Math.round(vv.height) + "px"); }
  el.setAttribute("aria-modal", String(phone));
  $("app").inert = CHAT.open && phone;
  $("top").inert = CHAT.open && !phone;
}
/** An answer the desk worked out landed while the chat was closed: say so once. */
function noticeAnswer() {
  const t = chatStore().turns.filter((x) => x.req).pop(), r = t && rowOf(t.req);
  if (!r || r.status !== "done" || CHAT.open || answerSeen(r.id) || store.get("chat-told") === r.id || !(Date.now() - Date.parse(r.done) < 10 * 60e3)) return;
  store.set("chat-told", r.id);
  toast("Your answer is in.", { label: "Read", run: () => openChat({ chat: t.chat }) }, "ok");
}
/** The chat a request belongs to, opened; a request from elsewhere just opens the chat. */
function openChatFor(req) { const t = chatStore().turns.find((x) => turnReqs(x).includes(req)); openChat(t ? { chat: t.chat } : {}); }

document.body.append(h("div", { id: "chat", role: "dialog", "aria-label": "Chat with Bluebird", hidden: true },
  h("div.chat-scrim", { onclick: () => closeChat() }),
  h("section.chat-panel", h("div", { id: "chat-headbox" }), h("div", { id: "chat-log", "aria-live": "polite" }),
    h("form", { id: "chat-form", autocomplete: "off", onsubmit: (ev) => { ev.preventDefault(); const i = $("chat-input"), t = i.value; if (CHAT.busy || !t.trim()) return; i.value = ""; chatGrow(); chatSend(t); } },
      h("label.sr", { for: "chat-input" }, "Message Bluebird"),
      h("textarea", { id: "chat-input", rows: "1", enterkeyhint: "send", spellcheck: "true", oninput: () => chatGrow(),
        onkeydown: (ev) => { if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); $("chat-form").requestSubmit(); } } }),
      h("button.mic", { id: "chat-mic", type: "button", "aria-label": "Speak", hidden: true }, icon("mic", 19)),
      h("button.go", { id: "chat-send", type: "submit", "aria-label": "Send" }, icon("send", 20))))));
// the phone: pull the top down to close it
(function chatSwipe() {
  const panel = document.querySelector("#chat .chat-panel"); let y0 = null, dy = 0;
  $("chat-headbox").addEventListener("touchstart", (e) => { if (!wide()) { y0 = e.touches[0].clientY; dy = 0; } }, { passive: true });
  $("chat-headbox").addEventListener("touchmove", (e) => { if (y0 === null) return; dy = Math.max(0, e.touches[0].clientY - y0); panel.style.transform = dy > 6 ? `translateY(${dy}px)` : ""; }, { passive: true });
  $("chat-headbox").addEventListener("touchend", () => { if (y0 === null) return; y0 = null; panel.style.transform = ""; if (dy > 90) closeChat(); });
})();
if (window.visualViewport) for (const k of ["resize", "scroll"]) window.visualViewport.addEventListener(k, () => { if (CHAT.open) chatFit(); });
window.addEventListener("resize", () => { if (CHAT.open) chatFit(); });
/** The screens as they were before Long Sky dressed them: plain words in reading order, for screenOf. */
const PLAIN_VIEWS = Object.assign({}, VIEWS);
