/* ------------------------------------------------------------------ Scorecard, What Bluebird knows, status and settings */
const lsLiveScore = VIEWS.scorecard, lsLiveKnows = VIEWS.knows, lsLiveStatus = openStatus, lsLiveModelRows = modelRows;
VIEWS.scorecard = () => {
  const node = lsLiveScore(), tabs = node.querySelector("#sc-tabs"), proof = node.querySelector(":scope > .proof"), misses = node.querySelector(":scope > .sc-misses"), part = node.querySelector(".sc-body"), use = node.querySelector(".sc-use"), wide = lsWide();
  const lead = part.querySelector(".sc-lead"), inner = part.firstElementChild, secs = lsSections(inner && !inner.classList.contains("quiet") ? [...inner.children] : [...part.children]);
  // the first screen's four lines and the newest misses stay on top; the five parts sit under them
  const top = [proof ? h("section.ls-sec", proof) : null, misses ? lsSec("What it got wrong", ...[...misses.children].filter((n) => !n.classList.contains("sect"))) : null];
  const hero = lsHero({ title: "Scorecard", cls: ".owl", sub: "How Bluebird is doing, scored against what really happened.", extra: wide ? tabs : null, art: h("span.ls-perched", { "aria-hidden": "true" }, lsBird("owl", wide ? 230 : 104)), sky: lsSkyAt(null) });
  const page = lsPage("scorecard", hero, [...top, wide ? null : h("div.ls-tabs", tabs), ...secs.map((s) => { const n = lsSec(s.title, s.nodes); if (n) n.classList.add("long"); return n; }), use ? lsSec("", use) : null]);
  page.querySelector(".ls-sheet").dataset.tab = part.dataset.tab; page.dataset.lead = lead ? "1" : "";
  return page;
};
VIEWS.knows = () => {
  const node = lsLiveKnows(), intro = node.querySelector(":scope > .muted");
  return lsPage("knows", lsHero({ back: ["#dashboard", "Today"], title: "What Bluebird knows", sub: intro ? intro.textContent : null, sky: lsSkyAt(null) }), [h("section.ls-sec.long", node.querySelector(".knows-search"), node.querySelector("#knows-lists"))]);
};

const LS_TONE = { current: "green", behind: "amber", unknown: "red" };
modelRows = (ds, tz) => {
  const out = lsLiveModelRows(ds, tz), by = new Map(ds.models.map((m) => [str(m.id), m]));
  for (const n of out) { const m = by.get(n.dataset && n.dataset.model), tag = m && n.querySelector(".tag"); if (tag) { tag.replaceWith(lsStatus(LS_TONE[m.status] || "red", m.status === "current" ? "Current" : m.status === "behind" ? "Newer run due" : "No run")); const d = n.querySelector(":scope > .dot"); if (d) d.remove(); } }
  return out;
};
deskList = (rows) => h("div.ls-rows", ...rows.map((r) => h("div.ls-row", { "data-state": r.state }, h("div", r.label, h("div.note", r.at)), lsStatus(lsPartTone[r.state] || "none", r.state === "red" ? "Failed" : r.state === "amber" ? "Late" : r.state === "green" ? "On time" : "Not yet"))));
const lsPartTone = { ok: "green", green: "green", late: "amber", amber: "amber", failed: "red", red: "red" };
openStatus = () => {
  lsLiveStatus();
  const p = $("sheet").querySelector(".panel"), ds = model.dataStatus(), big = p.querySelector(".status-big"), ground = p.querySelector(".status");
  if (big) { const st = big.dataset.state; big.replaceChildren(lsStatus(st === "none" ? "amber" : st, big.textContent)); }
  for (const n of p.querySelectorAll(".st-body > .small")) if (/^Amber is late/.test(n.textContent)) n.remove();      // the words say it now
  for (const f of p.querySelectorAll(".st-fold")) {
    const note = f.querySelector("summary .small"), t = f.querySelector("summary span").textContent;
    if (ds && t === "Computer models") note.replaceChildren(lsStatus(ds.all ? "green" : ds.models.some((m) => m.status !== "current" && m.status !== "behind") ? "red" : "amber", note.textContent));
    if (t === "Each part's last run") { const bad = [...f.querySelectorAll("[data-state]")].map((n) => lsPartTone[n.dataset.state]).filter(Boolean); const red = bad.filter((x) => x === "red").length, late = bad.filter((x) => x === "amber").length; note.replaceChildren(lsStatus(red ? "red" : late ? "amber" : "green", red ? red + " failed" : late ? late + " late" : "all on time")); }
  }
  // the rest of the menu lives here too: one door instead of two
  const said = model.digest().items;
  ground.append(h("div.menu-list.ls-menu", said.length ? menuRow("Recent messages", "Everything Bluebird sent you in the last two days", () => openDigest(said)) : null, menuRow("Settings", "Where you are, notifications, alert levels", () => openSettings()), menuRow("What Bluebird knows", "Your plans, places and preferences", null, "#knows")),
    h("p.small.ls-credit", "The land comes from Terrain Tiles on AWS. City buildings and towns: © OpenStreetMap contributors, Overture Maps Foundation and Natural Earth."));
};
