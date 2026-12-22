const SEEN_KEEP_MS = 4 * 864e5;      // the digest itself goes back 48 h

function seenState() {
  if (!state.seen) {
    let s = null;
    try { s = JSON.parse(store.get("news") || "null"); } catch (e) { s = null; }
    state.seen = { base: str(s && s.base) || str(store.get("seen")), marks: Object.assign({}, obj(s && s.marks)), shared: false };
  }
  return state.seen;
}
/** One item's own key. */
function newsKey(x) { const r = obj(x.refs); return [x.at_utc, str(x.kind), str(r.request || r.alert || r.case || r.plan)].join("|"); }
/** The tab an item is about, when the tab shows the same news. */
function newsTab(x) {
  const alert = str(obj(x.refs).alert);
  if (str(x.kind) === "plan_added" || /^(trip|lookahead)-/.test(alert)) return "tab:plans";
  return /^kv-/.test(alert) ? "tab:kville" : "";
}
function isNews(x) {
  const s = seenState(), at = Date.parse(x.at_utc), r = obj(x.refs);
  if (!s.shared || at <= Date.parse(s.base)) return false;     // no count until the other devices' marks are in
  if (s.marks[newsKey(x)]) return false;
  if (r.request && answerSeen(str(r.request))) return false;
  return ![r.request, r.case, newsTab(x)].some((k) => k && Date.parse(s.marks[str(k)]) >= at);
}
function ownTap(r) { return !str(obj(r.confirm).change_id) && (["undo", "confirm"].includes(str(r.action)) || isPlaceTap(r.request_text)); }
const OWN_TAP_TEXT = /^Answered “(Undo: |Confirm: |(Stop watching this place|Watch this place again|I'm here now): |Follow my calendar again”)/;   // when the reply card is gone
const NEWS_RANK = ["reply", "briefing_fallback", "briefing", "case_stuck", "plan_added", "push"];
const SAME_NEWS_MS = 2 * 3600e3;     // a briefing, its answer and its push are one message; tomorrow's push is another
function inbox() {
  const s = seenState(), out = [];
  if (!s.shared) return out;
  const replies = model.replies(), from = Math.max(Date.parse(s.base) || 0, Date.now() - 48 * 3600e3);
  for (const r of replies) {
    const at = str(r.done_utc) || str(r.card.issued_utc), id = str(r.request_id), c = str(r.case);
    if (r.status !== "done" || !(Date.parse(at) > from) || ownTap(r) || answerSeen(id) || Date.parse(s.marks[c]) >= Date.parse(at)) continue;
    out.push({ about: c || id, at, reply: r, item: null, case: c, tab: "", keys: [id, c] });
  }
  for (const x of arr(payload("now/digest/latest").items)) {
    if (!x || !x.at_utc || !isNews(x)) continue;
    const refs = obj(x.refs), r = refs.request ? replies.find((y) => str(y.request_id) === str(refs.request)) : null;
    if (str(x.kind) === "setting" || /^Working on /.test(str(x.text)) || / from chat: /.test(str(x.text)) || (r ? ownTap(r) : OWN_TAP_TEXT.test(str(x.text)))) continue;
    const c = str(refs.case) || str(r && r.case), about = c || str(refs.request || refs.plan || refs.alert) || newsKey(x);
    let e = out.find((y) => y.about === about && Math.abs(Date.parse(y.at) - Date.parse(x.at_utc)) < SAME_NEWS_MS);
    if (!e) out.push(e = { about, at: x.at_utc, reply: null, item: null, case: c, tab: "", keys: [c] });
    if (!e.item || NEWS_RANK.indexOf(str(x.kind)) < NEWS_RANK.indexOf(str(e.item.kind))) e.item = x;
    if (x.at_utc > e.at) e.at = x.at_utc;
    e.tab = e.tab || newsTab(x);
    e.keys.push(newsKey(x), str(refs.request));
  }
  for (const e of out) {
    e.title = e.reply ? str(e.reply.request_text).replace(/ \((place|plan|where) ?-?[a-z0-9 -]+\)$/, "") : str(e.item.text);
    e.text = e.reply ? answerPreview(e.reply) : "";
  }
  return out.sort((a, b) => str(b.at).localeCompare(str(a.at)));
}
function markSeen(keys) {
  const s = seenState(), at = iso(nowDate());
  const add = keys.map(str).filter(Boolean);
  if (!add.length) return;
  for (const k of add) s.marks[k] = at;
  saveSeen();
}
function seeRoute() {
  const r = state.route;
  if (r.sub === "briefing" || r.sub === "room") markSeen([r.arg]);
  else if (!r.sub && (r.tab === "plans" || r.tab === "kville")) markSeen(["tab:" + r.tab]);
}
function saveSeen() {
  const s = seenState(), old = Date.now() - SEEN_KEEP_MS;
  for (const k of Object.keys(s.marks)) if (!(Date.parse(s.marks[k]) > old)) delete s.marks[k];
  store.set("news", JSON.stringify({ base: s.base, marks: s.marks }));
  if (!s.shared || !state.db || BB_PREVIEW) return;            // before the shared copy is read, a write could erase it
  const doc = { talk_id: "seen", base: s.base, marks: Object.assign({}, s.marks), saved_utc: iso(nowDate()) };
  Promise.resolve().then(() => state.db.collection("talk").doc("seen").set(doc)).catch(() => {});
}
/** Take in the other devices' marks: the later time wins for each. Null docs: the shared copy can't be read. */
function seenTake(docs) {
  const s = seenState(), first = !s.shared, d = obj(arr(docs).find((x) => x && x.talk_id === "seen"));
  const theirs = obj(d.marks);
  let changed = false, ahead = false;
  if (str(d.base) > s.base) { s.base = str(d.base); changed = true; }
  if (!s.base) s.base = iso(nowDate());                        // a first visit anywhere: nothing is "new" yet
  for (const k of Object.keys(theirs)) if (str(theirs[k]) > str(s.marks[k])) { s.marks[k] = str(theirs[k]); changed = true; }
  const old = Date.now() - SEEN_KEEP_MS;
  for (const k of Object.keys(s.marks)) if (s.marks[k] > str(theirs[k]) && Date.parse(s.marks[k]) > old) ahead = true;
  if (s.base > str(d.base)) ahead = true;
  s.shared = true;
  if (docs && ahead) saveSeen();
  else if (changed) store.set("news", JSON.stringify({ base: s.base, marks: s.marks }));
  return first || changed;
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") seeRoute(); });
