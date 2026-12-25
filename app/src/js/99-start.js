/* ------------------------------------------------------------------ start: the database, live snapshots, the clock */
function setCards(docs) {
  const m = new Map();
  for (const d of docs) if (d && typeof d.card_id === "string") m.set(d.card_id, d);
  state.cards = m;
}
async function start() {
  const timer = setTimeout(() => { if (!state.ready) { state.error = "Can't reach the desk's database. Sign in to Claude and reopen this page."; render(false); } }, 12000);
  let db = null;
  try { db = await claude.use("db"); } catch (e) { db = null; }
  state.db = db;
  if (!db) { clearTimeout(timer); state.error = "Sign in to Claude to see the desk."; render(false); return; }
  db.collection("cards").onSnapshot((snap) => {
    clearTimeout(timer);
    setCards(snap.docs.map((d) => d.data() || {}));
    if (!state.ready) state.loadedIn = (performance.now() / 1000).toFixed(1);
    state.ready = true; state.error = "";
    render(false);
    noticeUndo();
    noticeAnswer();
  }, (e) => { clearTimeout(timer); state.error = "The desk's database refused to load (" + (e && e.code) + ")."; render(false); });
  setupDictation();
  db.collection("taps").onSnapshot((snap) => { state.taps = snap.docs.map((d) => d.data() || {}); render(false); }, () => {});
  // Step 3 C1-7: requests from every device (no rule for the collection yet = none; the page still works)
  try { db.collection("requests").onSnapshot((snap) => { state.requests = snap.docs.map((d) => d.data() || {}); render(false); }, () => { state.requests = []; }); }
  catch (e) { state.requests = []; }
  try { db.collection("talk").onSnapshot((snap) => {
    const docs = snap.docs.map((d) => d.data() || {}), talk = chatTake(docs), seen = seenTake(docs);
    if (talk || seen) render(false);
  }, () => { if (seenTake(null)) render(false); }); }
  catch (e) { seenTake(null); /* local only */ }
}

hydrateArt(document);
window.addEventListener("hashchange", route);
document.addEventListener("click", (ev) => { if (ev.target.closest("[data-close]")) closeSheet(); });
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") { if ($("sheet").hidden) closeChat(); else closeSheet(); }
  // Keep Tab inside an open sheet, and on the phone inside the chat.
  const box = !$("sheet").hidden ? $("sheet") : CHAT.open && !wide() ? $("chat") : null;
  if (ev.key === "Tab" && box) {
    const f = [...box.querySelectorAll("button, a[href], input, textarea, select, summary, [tabindex]:not([tabindex='-1'])")].filter((n) => !n.disabled && n.offsetParent !== null);
    if (f.length) {
      const first = f[0], last = f[f.length - 1];
      if (ev.shiftKey && (document.activeElement === first || !box.contains(document.activeElement))) { ev.preventDefault(); last.focus(); }
      else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
    }
  }
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") { ev.preventDefault(); if (CHAT.open) closeChat(); else openChat({}); }
});
state.route = readHash();
render(true);
// keep time-based states honest while the page stays open (sky, clocks, stale marks)
setInterval(() => { if (!pendingRender) render(false); }, 60000);
if (window.claude && claude.use) start();
else { state.error = "Open this page in Claude to use it."; render(false); }
