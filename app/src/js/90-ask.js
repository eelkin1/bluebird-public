const RECHECK_CONFIRM = "About 40 minutes. The team re-checks on fresh data.";

async function sampleOrNull() {
  if (!claudeRuntime()) return null;
  if (state.sample !== undefined) return state.sample;
  try { state.sample = await Promise.race([claude.use("sample"), new Promise((r) => setTimeout(() => r(null), 5000))]); }
  catch (e) { state.sample = null; }
  return state.sample;
}
/** The briefing on screen (its case), or "" when the screen isn't about one. */
function caseOnScreen() {
  const r = state.route;
  return r && ["briefing", "room"].includes(r.sub) && r.arg && model.briefing(r.arg) ? r.arg : "";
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
  if (!u || isPlaceTap(u.request_text) || chatShows(str(u.request_id))) return;      // the chat has the Undo right there
  const id = str(u.request_id), at = Date.parse(u.done_utc || u.card.issued_utc);
  if (!(Date.now() - at < 10 * 60e3) || store.get("undo-seen") === id) return;
  store.set("undo-seen", id);
  hopLogo();
  toast(str(u.undo.label) || "Done.", { label: "Undo", run: () => sendRequest({ action: "undo", change_id: str(u.undo.change_id), text: "Undo: " + str(u.undo.label), sentText: "Undo sent." }) }, "ok");
}

// ---- the bar itself, and dictation
$("ask").addEventListener("submit", (ev) => { ev.preventDefault(); const i = $("ask-input"), t = i.value.trim(); i.value = ""; openChat({ text: t }); });
$("ask-input").addEventListener("focus", () => { const i = $("ask-input"), t = i.value; i.value = ""; openChat({ draft: t }); });
/** Dictation types into the chat; the bar's own mic opens the chat and starts it. */
async function setupDictation() {
  let d = null;
  try { d = await claude.use("dictation"); } catch (e) { d = null; }
  if (!d) return;
  const mic = $("chat-mic"), input = $("chat-input");
  let base = "";
  const put = (t) => { input.value = t.trim(); chatGrow(); };
  mic.hidden = false; $("ask-mic").hidden = false;
  d.onPartial(({ text }) => put(base + " " + text));
  d.onFinal(({ text }) => { base = (base + " " + text).trim(); put(base); });
  d.onState(({ state: s }) => { mic.setAttribute("aria-pressed", String(s === "listening")); });
  const listen = () => { base = input.value.trim(); d.start().catch((e) => { if (e && e.code === "not_granted") { mic.hidden = true; $("ask-mic").hidden = true; } }); };
  mic.addEventListener("click", () => {
    if (mic.getAttribute("aria-pressed") === "true") { d.stop().then(() => { if (input.value.trim()) $("chat-form").requestSubmit(); }).catch(() => {}); return; }
    listen();
  });
  $("ask-mic").addEventListener("click", () => { openChat({}); listen(); });
}
