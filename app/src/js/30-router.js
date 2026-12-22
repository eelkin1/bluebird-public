const TABS = ["dashboard", "briefings", "kville", "plans", "scorecard"];
const VIEWS = {};          // name -> () => Node   (each tab file registers its views)
const SUB_TAB = { column: "dashboard", knows: "dashboard", data: "dashboard", team: "briefings", briefing: "briefings", room: "briefings" };
const OLD_TALK = ["chat", "argue", "cross", "conference"];

function parseHash(hash) {
  const raw = String(hash || "").replace(/^#/, "").toLowerCase();
  if (TABS.includes(raw)) return { tab: raw, sub: null, arg: null };
  if (raw === "knows" || raw === "data") return { tab: "dashboard", sub: raw, arg: null };
  if (raw === "team") return { tab: "dashboard", sub: "team", arg: "" };
  const m = /^(briefing|room|chat|argue|cross|conference|team|column)-(.+)$/.exec(raw);
  if (m && /^[a-z0-9-]+$/.test(m[2])) {
    const arg = m[2].replace(/^-/, "").replace(/^.*--/, "");
    if (OLD_TALK.includes(m[1])) return { tab: "briefings", sub: "team", arg };
    return { tab: SUB_TAB[m[1]], sub: m[1], arg };
  }
  return { tab: store.get("tab") && TABS.includes(store.get("tab")) ? store.get("tab") : "dashboard", sub: null, arg: null };
}
function hashOf(r) { return r.sub ? (r.sub === "knows" || r.sub === "data" || (r.sub === "team" && !r.arg) ? r.sub : r.sub + "-" + r.arg) : r.tab; }
function go(name) {
  const h2 = "#" + name;
  if (location.hash !== h2) location.hash = h2; else route();
}

const scrollByView = new Map();
let pendingRender = false;
function route() {
  const prev = hashOf(state.route);
  scrollByView.set(prev, window.scrollY);
  state.route = parseHash(location.hash);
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
  if (navigated && ["briefing", "room", "team"].includes(r.sub) && typeof seeAnswersFor === "function") seeAnswersFor(r.arg);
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
  const ws = typeof workStrip === "function" && !["team", "briefings", "dashboard"].includes(name) ? workStrip() : null;   // step 3 C1-9 (those three list open requests themselves)
  if (ws) { const m = node.querySelector(":scope > .masthead"); if (m) m.after(ws); else node.prepend(ws); }
  const pv = name === "dashboard" ? previewNote() : null;
  if (pv) node.prepend(pv);
  if (state.error) node.prepend(h("div.card.tone.tone-amber", { role: "alert", style: { marginBottom: "14px" } }, state.error));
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
  if (typeof kvTabShown === "function") kvTabShown();
  document.documentElement.setAttribute("data-drawn", "1");   // app/src/guard.js: this render finished (4.1 layer 1)
}
const keptValues = {};
document.addEventListener("input", (ev) => { const n = ev.target; if (n && n.id && /^(INPUT|SELECT|TEXTAREA)$/.test(n.tagName) && n.id !== "ask-input") keptValues[n.id] = n.value; });
document.addEventListener("change", (ev) => { const n = ev.target; if (n && n.id && /^(INPUT|SELECT|TEXTAREA)$/.test(n.tagName) && n.id !== "ask-input") keptValues[n.id] = n.value; });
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
  input.placeholder = state.route.sub === "team" ? "Ask Bluebird…" : (window.matchMedia("(min-width: 900px)").matches ? "Type anything: ask, plan, undo…" : (ph[state.route.tab] || "Type anything…"));
  if (typeof renderRail === "function") renderRail();
}

/** The desk pill: ops/health/now's own words, green / amber / red. Tapping it opens the health sheet. */
function deskPill() {
  const p = payload("ops/health/now"), c = card("ops/health/now");
  let text = str(p.pill) || "Desk", st = "none";
  if (c) {
    const bad = arr(p.items).filter((i) => !i.ok).length;
    st = p.ok ? "green" : bad >= 2 ? "red" : "amber";
    if (isStale(c)) { st = "amber"; text = text + " · old"; }
  }
  const b = h("button.pill", { type: "button", "aria-haspopup": "dialog", "data-state": st, "aria-label": "Desk status: " + text,
    onclick: () => openHealth() }, h("span.dot"), h("span.t", text));
  return b;
}
function openHealth() {
  const p = payload("ops/health/now"), c = card("ops/health/now");
  const list = h("div.stack");
  if (!c) list.append(h("p.muted", "The desk hasn't posted its health check yet. It runs every hour."));
  for (const i of arr(p.items)) {
    list.append(h("div.row", { style: { alignItems: "flex-start" } },
      h("span.dot-l", { "data-ok": i.ok ? "1" : "0" }),
      h("div", h("div", { style: { fontWeight: 500 } }, str(i.title)), str(i.detail) ? h("div.small", str(i.detail)) : null)));
  }
  const rel = payload("ops/reliability/week");
  if (str(rel.line)) list.append(h("p.small", str(rel.line)));
  if (c) list.append(h("p.small", "Checked " + when(c.issued_utc, here().tz) + (isStale(c) ? " · this check is old" : "")));
  openSheet("Desk status", list);
}

VIEWS.missing = () => h("div", masthead(), h("p.empty", "Nothing here. ", h("a", { href: "#dashboard" }, "Back to the Dashboard")));

/** The page title follows the screen (screen readers announce it; the tab shows it on desktop). */
function viewTitle(r) {
  const names = { dashboard: "Dashboard", briefings: "Briefings", kville: "K-ville", plans: "Plans", scorecard: "Scorecard", knows: "What Bluebird knows", data: "Data status",
    briefing: "Briefing", room: "Desk room", team: "Ask Bluebird" };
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
