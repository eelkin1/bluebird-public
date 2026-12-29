const TABS = ["dashboard", "plans", "briefings", "kville", "scorecard"];
const VIEWS = {};          // name -> () => Node   (each tab file registers its views)
const SUB_TAB = { plan: "plans", column: "dashboard", sky: "dashboard", storm: "dashboard", radar: "dashboard", public: "dashboard", hours: "dashboard", knows: "dashboard", briefing: "briefings", room: "briefings", score: "scorecard" };

function parseHash(hash) {
  const raw = String(hash || "").replace(/^#/, "").toLowerCase();
  if (TABS.includes(raw)) return { tab: raw, sub: null, arg: null };
  if (raw === "knows" || raw === "public") return { tab: "dashboard", sub: raw, arg: null };
  if (raw === "sky" || raw === "storm" || raw === "radar") return { tab: "dashboard", sub: raw, arg: "" };
  if (/^scorecard-[a-z]+$/.test(raw)) return { tab: "scorecard", sub: "score", arg: raw.slice(10) };
  const m = /^(plan|briefing|room|column|sky|storm|hours)-(.+)$/.exec(raw);
  if (m && /^[a-z0-9-]+$/.test(m[2])) {
    const arg = m[2].replace(/^-/, "").replace(/^.*--/, "");
    return { tab: SUB_TAB[m[1]], sub: m[1], arg };
  }
  return { tab: store.get("tab") && TABS.includes(store.get("tab")) ? store.get("tab") : "dashboard", sub: null, arg: null };
}
/** The route in the address bar. The model-data screen is part of the Status page (step 4 Q4): an old #data link opens that. */
function readHash() {
  if (/^#data$/i.test(location.hash)) { state.openStatus = true; history.replaceState(null, "", "#dashboard"); }
  const talk = /^#(?:team|chat|argue|cross|conference)(?:-([a-z0-9-]+))?$/i.exec(location.hash);
  if (talk) {
    const id = str(talk[1]).toLowerCase().replace(/^.*--/, "");
    state.openTalk = { case: id };
    history.replaceState(null, "", "#" + (id ? "briefing-" + id : state.route ? hashOf(state.route) : "dashboard"));
  }
  return parseHash(location.hash);
}
function hashOf(r) { return r.sub === "score" ? "scorecard-" + r.arg : r.sub ? (["knows", "public"].includes(r.sub) || (["sky", "storm", "radar"].includes(r.sub) && !r.arg) ? r.sub : r.sub + "-" + r.arg) : r.tab; }
function go(name) {
  const h2 = "#" + name;
  if (location.hash !== h2) location.hash = h2; else route();
}

const scrollByView = new Map();
let pendingRender = false;
function route() {
  const prev = hashOf(state.route);
  scrollByView.set(prev, window.scrollY);
  state.route = readHash();
  if (typeof columnLeave === "function") columnLeave(state.route);
  if (!state.route.sub) store.set("tab", state.route.tab);
  render(true);
  const y = scrollByView.get(hashOf(state.route));
  window.scrollTo(0, y || 0);
}

function render(navigated) {
  const v = $("view");
  const a = document.activeElement;
  if (!navigated && a && v.contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName)) { pendingRender = true; return; }
  pendingRender = false;
  applySky();
  const r = state.route, name = r.sub || r.tab;
  if (navigated && ["briefing", "room"].includes(r.sub) && typeof seeAnswersFor === "function") seeAnswersFor(r.arg);
  if (navigated) seeRoute();
  let node;
  try {
    node = !state.ready && !state.error && name !== "knows" ? loadingView() : (VIEWS[name] || VIEWS.missing)(r.arg);
  } catch (e) {
    console.warn("view failed", name, e);
    node = h("div.card", { style: { marginTop: "20px" } }, h("p", "This screen hit a snag drawing a card. The rest of the app still works."),
      h("p.small", h("a", { href: "#dashboard" }, "Back to the Dashboard")));
  }
  const off = offlineNote();
  if (off) node.prepend(off);
  const ws = typeof workStrip === "function" && !["briefings", "dashboard", "hours"].includes(name) ? workStrip() : null;   // step 3 C1-9 (those list open requests themselves)
  if (ws) { const m = node.querySelector(":scope > .masthead"); if (m) m.after(ws); else node.prepend(ws); }
  const pv = name === "dashboard" ? previewNote() : null;
  if (pv) node.prepend(pv);
  if (state.error) node.prepend(h("div.card.tone.tone-amber", { role: "alert", style: { marginBottom: "14px" } }, state.error));
  const foot = state.ready && creditSpot(node);
  if (foot) foot.append(creditLine());
  const y = window.scrollY;
  // A new screen is drawn fresh (with its entrance); a refresh of the same screen changes only what changed (1.3).
  if (navigated || !v.firstChild) v.replaceChildren(node); else morphChildren(v, [node]);
  restoreValues(v);
  if (typeof kvAfter === "function") kvAfter();
  if (state.sheetRefresh && !$("sheet").hidden) { try { state.sheetRefresh(); } catch (e) { console.warn(e); } }
  if (navigated) { node.classList.add("enter"); document.title = "Bluebird · " + viewTitle(r); }
  else window.scrollTo(0, y);
  for (const t of document.querySelectorAll("#tabs a")) {
    if (t.dataset.tab === r.tab) t.setAttribute("aria-current", "page"); else t.removeAttribute("aria-current");
  }
  renderChrome();
  renderChat();
  if (state.openTalk && state.ready) { const about = state.openTalk.case ? aboutOf("briefing-" + state.openTalk.case) : null; state.openTalk = null; openChat(about ? { about } : {}); }
  if (state.openStatus && state.ready) { state.openStatus = false; openStatus(); }
  if (typeof kvTabShown === "function") kvTabShown();
  document.documentElement.setAttribute("data-drawn", "1");   // app/src/guard.js: this render finished (4.1 layer 1)
}
const keptValues = {};
document.addEventListener("input", (ev) => { const n = ev.target; if (n && n.id && /^(INPUT|SELECT|TEXTAREA)$/.test(n.tagName) && n.id !== "ask-input" && n.id !== "chat-input") keptValues[n.id] = n.value; });
document.addEventListener("change", (ev) => { const n = ev.target; if (n && n.id && /^(INPUT|SELECT|TEXTAREA)$/.test(n.tagName) && n.id !== "ask-input" && n.id !== "chat-input") keptValues[n.id] = n.value; });
function restoreValues(root) {
  for (const [id, v] of Object.entries(keptValues)) { const n = root.querySelector("#" + CSS.escape(id)); if (n) n.value = v; }
}
document.addEventListener("focusout", () => { if (pendingRender) setTimeout(() => { if (pendingRender) render(false); }, 0); });

/** The parts outside the view: desktop top bar (place, clock, pill), the rail's desk box and sub-links. */
function renderChrome() {
  const w = here();
  $("top-place").textContent = w.place;
  $("top-clock").textContent = clock(nowDate(), w.tz);
  const pill = deskPill();
  $("top-pill").replaceWith(Object.assign(pill, { id: "top-pill" }));
  const ph = { dashboard: "Type anything…", briefings: "Ask about a briefing…", kville: "Type anything…",
    plans: "Tell Bluebird about a plan…", scorecard: "Ask why a call went wrong…" };
  const input = $("ask-input");
  input.placeholder = (window.matchMedia("(min-width: 900px)").matches ? "Type anything: ask, plan, undo…" : (ph[state.route.tab] || "Type anything…"));
  if (typeof renderRail === "function") renderRail();
}

/** Where a screen's foot is: the weather sources' credit goes there (Long Sky has its own answer, 90-frame.js). */
function creditSpot(node) { return node; }

VIEWS.missing = () => h("div", masthead(), h("p.empty", "Nothing here. ", h("a", { href: "#dashboard" }, "Back to the Dashboard")));

/** The page title follows the screen (screen readers announce it; the tab shows it on desktop). */
function viewTitle(r) {
  if (r.sub === "score") return "Scorecard, " + (SC_PAGES[r.arg] || SC_PAGES.how).toLowerCase();
  const names = { dashboard: "Dashboard", briefings: "Briefings", kville: "K-ville", plans: "Plans", scorecard: "Scorecard", knows: "What Bluebird knows",
    plan: "Plan", briefing: "Briefing", room: "Desk room", hours: "Hour by hour" };
  return names[r.sub || r.tab] || "Bluebird";
}

(function keepBarsOnScreen() {
  const vv = window.visualViewport;
  const root = document.documentElement;
  const typing = () => { const a = document.activeElement; return !!a && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName); };
  const update = () => {
    if (!vv) return;
    const gap = Math.max(0, Math.round(window.innerHeight - (vv.height + vv.offsetTop)));
    root.style.setProperty("--vv-gap", (typing() || gap > 140 ? 0 : gap) + "px");
  };
  if (vv) { vv.addEventListener("resize", update); vv.addEventListener("scroll", update); }
  window.addEventListener("resize", update);
  document.addEventListener("focusout", () => setTimeout(() => { if (!typing()) { window.scrollTo(window.scrollX, window.scrollY); update(); } }, 120));
  document.addEventListener("focusin", update);
  update();
})();
