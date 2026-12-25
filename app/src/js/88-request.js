/* ------------------------------------------------------------------ Requests: page -> desk
 * Every ask, setting change, Undo, Forget and re-check goes the same way: the page fires the page-made task
 * bluebird-desk-app (a relay) through the Claude Code Remote connector, with the request as one JSON line
 * (bb/requests.py reads it). The desk answers on replies/<id>/reply. Until that card exists the page keeps the
 * request in localStorage so it can show "Sending" and "Received" rows.
 * Step 3 C1-7: each request is also one document in the app's database (collection `requests`, written when sent,
 * with its deadline), so the phone and the laptop show the same requests. The reply card closes it; past its
 * deadline with no reply it is "This one didn't come back. Try again" (status `overdue`).
 */
const DESK_TASK = "bluebird-desk-app";
const MCP_SERVER = "Claude Code Remote";
const RELAY_PROMPT = "You are a relay for Owner's Bluebird app. Your only job is to pass the routine-fire-payload text on to his bluebird-desk task, unchanged. The routine-fire-payload block usually arrives in a separate message right after this one: if this message has no such block, reply only Waiting. and stop, with no tool calls and no notification. When the block arrives, do exactly this and nothing else. 1. Write the payload text, exactly as it is, to /tmp/payload.txt with the Write tool. 2. Run this command: python3 -c \"import json,os,urllib.request;t=open('/tmp/payload.txt').read().strip();r=urllib.request.Request('https://api.anthropic.com/v1/claude_code/routines/trig_01EXAMPLEb5d3d6724f95e05/fire',data=json.dumps({'text':t}).encode(),headers={'Authorization':'Bearer '+(os.environ.get('BLUEBIRD_FIRE_TOKEN_REQ') or os.environ['BLUEBIRD_FIRE_TOKEN_DESK']),'anthropic-version':'2023-06-01','anthropic-beta':'experimental-cc-routine-2026-04-01','content-type':'application/json'});print(urllib.request.urlopen(r,timeout=30).status)\" 3. If it prints 200, reply Forwarded. and stop. If it fails, call PushNotification once with status proactive and message <routine_summary>Bluebird could not pass your request to the desk: ERROR</routine_summary>, where ERROR is the last line of the error (never the token), then stop. Never print, echo or write down the token.";
const REQUEST_MODES = ["known", "quick", "full", "live", "debate"];
const MODE_WORD = { known: "From what Bluebird knows", quick: "Quick run", full: "Full briefing", live: "Re-check with the team", debate: "Quick debate" };
const MODE_TIME = { known: "seconds", quick: "about 3 min", full: "about 40 min", live: "about 40 min", debate: "about 5 min" };
const REQ_FACTS = (typeof BB_FACTS !== "undefined" && BB_FACTS.requests) || { deadline_min: {}, keep_days: 14 };
const PENDING_KEY = "pending";
const PENDING_DAYS = 3;

function requestId() {
  const sent = iso(nowDate()).replace(/\D/g, "").slice(2, 12);
  return "q-" + Math.random().toString(36).slice(2, 10).replace(/[^a-z0-9]/g, "") + sent;
}

/** The fired JSON (contract: bb/requests.py parse). */
function makeRequest(o) {
  const r = { v: 1, id: o.id || requestId(), text: String(o.text || "").slice(0, 4000), door: "app",
    mode: REQUEST_MODES.includes(o.mode) ? o.mode : "known", action: o.action || "ask", sent_utc: iso(nowDate()) };
  if (o.change_id) r.change_id = o.change_id;
  if (o.fact_id) r.fact_id = o.fact_id;
  if (o.target) r.target = o.target;
  return r;
}

/** When a request should have come back: sent + its mode's minutes (config/requests.yaml). */
function deadlineOf(req) {
  const m = Number(obj(REQ_FACTS.deadline_min)[req.mode] || obj(REQ_FACTS.deadline_min).full || 90);
  return iso(new Date(Date.parse(req.sent_utc) + m * 60e3));
}
/** The request's document in the app's database (best effort: without the `requests` rule the page still works). */
function requestDocPut(req, extra) {
  if (!state.db || BB_PREVIEW) return;
  const doc = Object.assign({ request_id: req.id, text: req.text, mode: req.mode, action: req.action, door: req.door,
    sent_utc: req.sent_utc, deadline_utc: deadlineOf(req), status: "sent",
    device: window.matchMedia("(min-width: 900px)").matches ? "desktop" : "phone" }, req.target ? { target: req.target } : {}, req.change_id ? { change_id: req.change_id } : {}, req.fact_id ? { fact_id: req.fact_id } : {},
    req.chat ? { chat: req.chat } : {}, extra || {});
  Promise.resolve().then(() => state.db.collection("requests").doc(req.id).set(doc)).catch(() => {});
}
function requestSaveInstant(turn) {
  if (!state.db || BB_PREVIEW) return;
  const id = requestId();
  Promise.resolve().then(() => state.db.collection("requests").doc(id).set({ request_id: id, text: turn.text, mode: "instant", action: "ask",
    door: "app", sent_utc: iso(nowDate()), status: "answered", forecast: turn.forecast })).catch(() => {});
}
/** Request documents from every device (the `requests` collection), newest first, within keep_days. */
function requestDocs() {
  const cut = nowDate().getTime() - Number(REQ_FACTS.keep_days || 14) * 864e5;
  return arr(state.requests).filter((d) => d && d.mode !== "instant" && /^q-[a-z0-9]{6,40}$/.test(str(d.request_id)) && Date.parse(d.sent_utc) > cut);
}

// ---- pending requests (sent from this device, no reply card yet)
function pendingAll() {
  let list = [];
  try { list = JSON.parse(store.get(PENDING_KEY) || "[]"); } catch (e) { list = []; }
  const cut = nowDate().getTime() - PENDING_DAYS * 864e5;
  return arr(list).filter((x) => x && x.req && Date.parse(x.req.sent_utc) > cut);
}
function pendingSave(list) { store.set(PENDING_KEY, JSON.stringify(list.slice(-30))); }
function pendingPut(entry) { const list = pendingAll().filter((x) => x.req.id !== entry.req.id); list.push(entry); pendingSave(list); }

/** Requests to show: reply cards first, then this device's pending ones that have no card yet. */
function requestRows() {
  const replies = model.replies(), docs = new Map(requestDocs().map((d) => [d.request_id, d])), pend = new Map(pendingAll().map((p) => [p.req.id, p.req]));
  // what was sent, from the shared document or this device: a retry sends all of it again, not just the words
  const asSent = (id) => docs.get(id) || pend.get(id) || {};
  const seen = new Set(replies.map((r) => str(r.request_id)));
  const rows = replies.map((r) => ({ id: str(r.request_id), text: str(r.request_text), mode: str(r.mode), action: str(r.action),
    status: str(r.status) || "received", at: str(r.received_utc || r.card.issued_utc), eta: str(r.eta_utc), steps: arr(r.steps),
    links: arr(r.links), error: str(r.error), answer: str(r.answer_md), undo: r.undo || null, confirm: r.confirm || null,
    change_id: str(r.change_id) || str(asSent(str(r.request_id)).change_id), fact_id: str(r.fact_id) || str(asSent(str(r.request_id)).fact_id),
    sent: str(asSent(str(r.request_id)).sent_utc) || str(r.sent_utc) || str(r.received_utc), done: str(r.done_utc),
    target: r.target || null, case: str(r.case), reply: r }));
  const now = nowDate().getTime();
  // C1-8: past its deadline with no reply: it didn't come back (the reply card would have closed it)
  const late = (r, deadline) => { if (requestOpen(r) && deadline && Date.parse(deadline) < now) { r.status = "overdue"; r.bad = deadline; r.error = r.error || DIDNT_COME_BACK; } return r; };
  for (const r of rows) {
    const d = requestDocs().find((x) => x.request_id === r.id);
    // the same rule as the watchdog's push (bb/requestwatch.py overdue): a briefing the team is on (working, with its
    // case) has team_grace_hours more (the sweep finishes it well inside that); a later ETA moves the deadline.
    if (!d) continue;
    const due = str(r.eta) && Date.parse(r.eta) > Date.parse(d.deadline_utc) ? r.eta : str(d.deadline_utc);
    late(r, r.status === "working" && r.case ? iso(new Date(Date.parse(due) + Number(REQ_FACTS.team_grace_hours || 6) * 3600e3)) : due);
  }
  for (const d of requestDocs()) {
    if (seen.has(d.request_id)) continue;
    seen.add(d.request_id);
    rows.push(late({ id: d.request_id, text: str(d.text), mode: str(d.mode), action: str(d.action) || "ask", status: "sent", at: str(d.sent_utc),
      eta: "", steps: [], links: [], error: "", answer: "", undo: null, confirm: null, change_id: str(d.change_id), fact_id: str(d.fact_id), sent: str(d.sent_utc), done: "", target: d.target || null, case: "", doc: true }, str(d.deadline_utc)));
  }
  for (const p of pendingAll()) {
    if (seen.has(p.req.id)) continue;
    rows.push(late({ id: p.req.id, text: p.req.text, mode: p.req.mode, action: p.req.action, status: p.status, at: p.req.sent_utc,
      eta: "", steps: [], links: [], error: p.error || "", answer: "", undo: null, confirm: null, change_id: str(p.req.change_id), fact_id: str(p.req.fact_id), sent: p.req.sent_utc, done: "", target: p.req.target || null, case: "", local: true },
      p.status === "failed" ? "" : deadlineOf(p.req)));
  }
  return rows.sort((a, b) => b.at.localeCompare(a.at));
}
const REQUEST_ROW_HOURS = 6;      // how long one that went wrong stays on screen, from when it did
function requestBad(r) { return r.status === "failed" || r.status === "overdue"; }
function askKey(r) {
  let m = PLACE_REQ.exec(r.text);
  if (m) return "place:" + str(m[3]).split(",")[0].trim().toLowerCase();
  m = PLAN_ASK_REQ.exec(r.text);
  if (m) return "plan:" + m[3];
  if (WHERE_REQ.test(r.text)) return "where";
  return r.action + ":" + str(r.text).trim().replace(/\s+/g, " ").toLowerCase();
}
function sameAsk(a, b) {
  if (askKey(a) !== askKey(b)) return false;
  return !(a.action === b.action && ((a.change_id && b.change_id && a.change_id !== b.change_id) || (a.fact_id && b.fact_id && a.fact_id !== b.fact_id)));
}
function requestsShown() {
  const all = requestRows(), cut = nowDate().getTime() - REQUEST_ROW_HOURS * 3600e3, cleared = seenState().marks;
  const newer = (x, r) => x !== r && x.sent > r.sent && sameAsk(x, r);
  return all.filter((r) => {
    if (requestOpen(r)) return !all.some((x) => newer(x, r) && !requestBad(x) && x.mode === r.mode);
    if (!requestBad(r) || !(Date.parse(r.bad || r.done || r.at) > cut) || cleared["cleared:" + r.id]) return false;
    return !all.some((x) => newer(x, r) || (x !== r && x.status === "done" && x.done > r.sent && sameAsk(x, r)));
  });
}
/** Send a request again exactly as it was (its change, its case, its conversation), with a new id. The conversation follows. */
function retryRequest(r, o) {
  const p = pendingAll().find((x) => x.req.id === r.id), d = requestDocs().find((x) => x.request_id === r.id), was = obj(p ? p.req : d);
  const req = makeRequest({ text: str(was.text) || r.text, mode: r.mode, action: r.action, target: was.target || r.target, change_id: r.change_id, fact_id: r.fact_id });
  if (r.mode === "chat") req.mode = "chat";
  if (was.chat) req.chat = was.chat;
  chatFollow(r.id, req.id);
  return sendRequest(Object.assign({ req, sentText: "Sent again." }, o || {}));
}

const PLACE_REQ = /^(Undo: )?(Stop watching this place|Watch this place again|Watch this place, no dates): (.+?)(?: \((place-[a-z0-9-]+)\))?$/;
function placeTaps() {
  const sent = new Map(requestDocs().map((d) => [d.request_id, str(d.sent_utc)]).concat(pendingAll().map((p) => [p.req.id, p.req.sent_utc])));
  return requestRows().map((r) => {
    const m = PLACE_REQ.exec(r.text);
    if (!m || r.status === "failed" || r.status === "overdue") return null;
    const stop = m[2].startsWith("Stop") !== !!m[1];
    return { id: m[4] || "", name: m[3], stop, at: sent.get(r.id) || r.at, open: requestOpen(r) };
  }).filter(Boolean).sort((a, b) => b.at.localeCompare(a.at));
}
function sameTown(a, b) { const t = (x) => str(x).split(",")[0].trim().toLowerCase(); return !!t(a) && t(a) === t(b); }
/** The Stop watching button and its Undo: the page has already shown the result, so no strip and no second toast. */
function isPlaceTap(text) { return /^(Stop watching this place|Watch this place again): .+ \(place-[a-z0-9-]+\)$/.test(str(text)) || PLAN_ASK_REQ.test(str(text)) || /^Hour by hour chart: /.test(str(text))
  || /^(I'm here now: .+ \(where [a-z0-9-]+\)|Follow my calendar again)$/.test(str(text)); }

const PLAN_ASK_REQ = /^(Yes, add|No, skip|Ask me again about|Remove|Drop|Put|Change the time of) this plan(?: back)?: (.+) \(plan ([a-z]{2}-[a-z0-9-]+)\)(?: to (\S+Z)\/(\S+Z))?$/;
const PLAN_SAY = { "Yes, add": "yes", "No, skip": "no", "Ask me again about": "ask", Remove: "remove", Drop: "remove", Put: "restore", "Change the time of": "change" };
function planTaps() {
  const sent = new Map(requestDocs().map((d) => [d.request_id, str(d.sent_utc)]).concat(pendingAll().map((p) => [p.req.id, p.req.sent_utc])));
  const staged = new Map(model.replies().filter((r) => r.plan_change && r.confirm).map((r) => [str(r.confirm.change_id), r.plan_change]));
  const out = new Map();
  for (const r of requestRows()) {
    if (r.status === "failed" || r.status === "overdue") continue;
    const at = sent.get(r.id) || r.at, m = PLAN_ASK_REQ.exec(r.text), pc = r.action === "confirm" ? staged.get(r.change_id) : null;
    const t = m ? { id: m[3], title: m[2], say: PLAN_SAY[m[1]], start: m[4] || "", end: m[5] || "" }
      : pc ? { id: str(pc.id) || r.change_id, title: str(pc.title), say: { remove: "remove", change: "change", add: "yes" }[pc.action], start: str(pc.start), end: str(pc.end), type: str(pc.type), full: true } : null;
    const add = !t && requestOpen(r) && /^Add this plan: (?:.* \[([^\]]+)\]|(.+))$/.exec(r.text);
    if (add) {
      const [place, when] = (add[1] || add[2]).split("; ");
      out.set("p-" + r.id, { id: "p-" + r.id, say: "yes", type: "plan", title: place + (when && !/^want: /.test(when) ? ", " + when : ""), start: "", end: "", at, open: true });
    }
    if (t && (!out.has(t.id) || out.get(t.id).at < at)) out.set(t.id, Object.assign(t, { at, open: requestOpen(r) }));
  }
  return out;
}
function requestOpen(r) { return ["sending", "sent", "received", "working"].includes(r.status); }

const DIDNT_COME_BACK = "This one didn't come back. Try again.";
const STATUS_WORD = { sending: "Sending", sent: "Sent", received: "Received", working: "Working", done: "Done", failed: "Didn't go through", overdue: "Didn't come back" };
function requestStatusLine(r) {
  const parts = [STATUS_WORD[r.status] || r.status];
  if (MODE_WORD[r.mode] && r.action === "ask") parts.push(MODE_WORD[r.mode]);
  if (requestOpen(r) && r.eta) parts.push("due about " + clock(r.eta, model.where().tz));
  else if (requestOpen(r) && MODE_TIME[r.mode]) parts.push(MODE_TIME[r.mode]);
  else parts.push(ago(r.at));
  return parts.join(" · ");
}

// ---- firing
const FIRE_FIX = {
  server_not_connected: "The Claude Code Remote connector isn't connected. Turn it on in claude.ai Settings, Connectors.",
  needs_reauth: "Claude Code Remote needs signing in again (claude.ai Settings, Connectors).",
  not_in_manifest: "This page isn't allowed to send requests (the permission was declined).",
  approval_required: "This needs your OK. Send it again and choose Allow.",
  blocked_by_policy: "Sending requests isn't available to pages on this account.",
};
function fireError(e) {
  if (e && FIRE_FIX[e.code]) return FIRE_FIX[e.code];
  console.warn("request not sent", e);
  return e && e.code === "no_mcp" ? "This view can't send requests. Open Bluebird in the Claude app or on claude.ai." : "It didn't go through. Try again in a minute.";
}
function toolPayload(res) {
  let p = res && res.payload;
  if (!p) for (const c of arr(res && res.content)) if (c && c.type === "text") { try { p = JSON.parse(c.text); break; } catch (e) { /* not JSON */ } }
  return p;
}
function listOfTool(res, key) { const p = toolPayload(res); return Array.isArray(p) ? p : arr(p && (p[key] || p.data || p.items)); }

async function deskTaskId(mcp) {
  if (state.deskTask) return state.deskTask;
  const hit = listOfTool(await mcp.callTool(MCP_SERVER, "list_triggers", { limit: 100, all_in_account: true }, { cache: false }), "triggers")
    .find((t) => t && t.name === DESK_TASK);
  let id = hit ? (hit.id || hit.trigger_id) : null;
  if (!id) {
    // First use on a new account: make the relay task in the bluebird-run environment (as the test page did).
    const env = listOfTool(await mcp.callTool(MCP_SERVER, "list_environments", { limit: 100 }, { cache: false }), "environments")
      .find((e) => e && e.name === "bluebird-run");
    if (!env) throw { code: "no_env", message: "no environment named bluebird-run" };
    const made = toolPayload(await mcp.callTool(MCP_SERVER, "create_trigger", { name: DESK_TASK, prompt: RELAY_PROMPT,
      environment_id: env.environment_id || env.id, create_new_session_on_fire: true, initiation: "human_request",
      notifications: { push: true } }, { cache: false }));
    const t = obj(made && (made.trigger || made));
    id = t.id || t.trigger_id || null;
    if (!id) throw { code: "no_task", message: "setting up the request task returned no id" };
  }
  state.deskTask = id;
  return id;
}

/**
 * Send a request to the desk. o: {text, mode, action, target, change_id, fact_id, done(text)}.
 * Returns the request (with id) or null when it couldn't go.
 */
async function sendRequest(o) {
  if (BB_PREVIEW) { toast("This is the preview: requests go to the team from the live app once it goes live."); return null; }
  const req = o.req || makeRequest(o);
  pendingPut({ req, status: "sending" });
  render(false);
  try {
    const mcp = claudeRuntime() ? await claude.use("mcp") : null;
    if (!mcp) throw { code: "no_mcp", message: "this view can't send requests; open the page in the Claude app or on claude.ai" };
    const id = await deskTaskId(mcp);
    await mcp.callTool(MCP_SERVER, "fire_trigger", { trigger_id: id, text: JSON.stringify(req) }, { cache: false });
    pendingPut({ req, status: "sent" });
    requestDocPut(req);
    if (!o.quiet) toast(o.sentText || "Sent. You'll get a push when it's done.", null, "ok");
    render(false);
    return req;
  } catch (e) {
    pendingPut({ req, status: "failed", error: fireError(e) });
    const again = () => { const id = requestId(); chatFollow(req.id, id); return sendRequest(Object.assign({}, o, { id: null, req: Object.assign({}, req, { id, sent_utc: iso(nowDate()) }) })); };
    if (!chatShows(req.id)) toast(fireError(e), { label: "Try again", run: again }, "fail");      // the open chat says so on the line itself
    render(false);
    return null;
  }
}
function claudeRuntime() { return typeof claude !== "undefined" && claude && typeof claude.use === "function"; }

/**
 * Confirm and Undo from a reply card: payload.confirm / payload.undo = {change_id, label}. Any change_id works
 * (K-ville settings "s-...", plan changes "p-<run>", ...): the page only passes it back with the action.
 */
function replyActions(r) {
  const out = [];
  const sent = (store.get("bb-acted") || "").split(" ");
  for (const [key, action, cls] of [["confirm", "confirm", "button.btn.primary.small-btn"], ["undo", "undo", "button.btn.small-btn"]]) {
    const a = obj(r[key]), ch = str(a.change_id);
    if (!ch) continue;
    const last = requestRows().filter((x) => x.action === action && x.change_id === ch).sort((x, y) => y.sent.localeCompare(x.sent))[0];
    const done = last ? !requestBad(last) : sent.includes(action + ":" + ch);
    out.push(h(cls, { type: "button", "data-act": action, disabled: done ? "" : null,
      onclick: (e) => {
        store.set("bb-acted", ((store.get("bb-acted") || "") + " " + action + ":" + ch).slice(-600));
        e.currentTarget.disabled = true;
        sendRequest({ action, change_id: ch, text: (str(a.label) || cap(action)) + ": " + str(r.request_text || r.text), sentText: action === "confirm" ? "Confirmed." : "Undone." });
      } }, done ? (action === "confirm" ? "Confirm sent" : "Undo sent") : str(a.label) || cap(action)));
  }
  return out;
}

/** A compact row for a request: status dot, what was asked, status line, links. */
function requestRow(r) {
  const tone = r.status === "failed" || r.status === "overdue" ? "red" : requestOpen(r) ? "blue" : "green";
  const row = h("div.req-row", { "data-req": r.id },
    h("span.dot." + tone + (requestOpen(r) ? ".pulse" : "")),
    h("div.req-body",
      h("div.req-text", r.text.replace(/ \((place-|plan |where )[a-z0-9-]+\)( to \S+)?$/, "") || (r.action === "undo" ? "Undo" : r.action)),
      h("div.req-meta", requestStatusLine(r))));
  const tail = h("div.req-tail");
  const reply = r.reply && typeof r.reply === "object" ? r.reply : null;
  if (reply && !requestOpen(r) && !(r.error && r.answer === r.error) && (r.answer || reply.debate)) tail.append(h("button.chip", { type: "button", "data-act": "read", onclick: () => openAnswer(reply) }, "Read answer"));
  const onScreen = String(location.hash || "").toLowerCase();
  for (const l of r.links.slice(0, 2)) {
    const href = linkHash(l);
    if (!href || href.toLowerCase() === onScreen) continue;
    tail.append(h("a.chip", { href }, l.tab === "briefings" ? "Open briefing" : "Open"));
  }
  if (requestBad(r)) tail.append(h("button.chip", { type: "button", "data-act": "retry", onclick: () => retryRequest(r) }, "Try again"),
    h("button.chip", { type: "button", "data-act": "clear", onclick: () => { markSeen(["cleared:" + r.id]); render(false); } }, "Clear"));
  if (!requestOpen(r)) tail.append(...replyActions(r));
  if (tail.childNodes.length) row.append(tail);
  if ((r.status === "failed" || r.status === "overdue") && r.error) row.append(h("p.req-err", r.error));
  return row;
}

function workStrip() {
  const open = requestsShown().filter((r) => requestOpen(r) && !isPlaceTap(r.text));
  if (!open.length) return null;
  const r = open[0];
  const step = arr(r.steps).length ? str(arr(r.steps)[arr(r.steps).length - 1].text) : "";
  const doing = step || (r.status === "sending" ? "Sending" : r.status === "working" ? "The forecasters are on it" : r.mode === "full" || r.mode === "live" ? "Waiting for the forecasters to start" : "Checking fresh numbers");
  let q = str(r.text);
  if (q.length > 48) q = q.slice(0, 45).replace(/\s+\S*$/, "") + "…";
  const usual = MODE_TIME[r.mode] ? "usually " + MODE_TIME[r.mode] : "";
  return h("button.work-strip", { type: "button", "data-req": r.id, onclick: () => openChatFor(r.id) },
    h("span.dot.blue.pulse"),
    h("span.ws-body", h("span.ws-t", "Working on it" + (q ? ": “" + q + "”" : "") + (open.length > 1 ? " (+" + (open.length - 1) + " more)" : "")),
      h("span.ws-s", [doing, usual, "you can leave; you'll get a push"].filter(Boolean).join(" · "))));
}
