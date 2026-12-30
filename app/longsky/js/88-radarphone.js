const SMALL = { full: false, home: true };
const lsSmall = () => innerWidth < 900;
/** What stands on the sheet: the title and words that always show, and what "More" adds. */
function lsSmallParts(on, m, shown) {
  const p = lsAheadNow(), told = TEAM.state === "told", d = RAD.doc, button = (t, fn) => h("button", { type: "button", onclick: fn }, t);
  if (p) { const s = lsAheadSays(p); return { say: [h("p", s.wet + " Fainter is less sure.")], more: [s.test ? h("p.rd-fact", s.test) : ""], who: "Forecast by code", acts: [button("Back to now", () => { lsRadarPlay(false); lsRadarStep(RAD.pics.length - 1); })] }; }
  if (on === "hour") { const [title, ...rest] = lsCallCard(); return { say: [title, SMALL.full ? "" : lsCallQuarters()], more: rest, who: "", acts: [] }; }
  if (m) { const n = m.note, fact = arr(m.tiles).length ? lsTeamTiles(m) : m.fact ? h("p.rd-fact", str(m.fact)) : "", words = !!(n && n.say);
    return { say: [h("h2", str((n && n.label) || m.label)), words ? h("p", n.say) : m.fact ? h("p", str(m.fact)) : ""], more: [n && n.you ? h("p.rd-you", h("b", "For you: "), n.you) : "", words || arr(m.tiles).length ? fact : ""], who: words ? SEAT_WORD[n.who] : "Read by code from the scans", acts: [lsEyeAskOf(m)] }; }
  const sum = told && TEAM.sum, old = told && Date.now() - TEAM.at > TEAM_AGAIN;
  return { say: [h("p", TEAM.state === "asking" ? TEAM_SAYS.reading : sum || lsTeamPlain(shown))], more: [TEAM.state === "asking" ? h("p", lsTeamPlain(shown)) : "", lsCallStrip()], who: sum ? TEAM_SAYS.chief : "", acts: [old ? button("Ask again", () => lsTeamAsk(true)) : ""] };
}
function lsSmallCard(card, shown, stops, on, tab) {
  const p = lsSmallParts(on, shown[RAD.pick - 1], shown), acts = p.acts.filter(Boolean), more = p.more.filter(Boolean), can = !!(more.length || acts.length || p.who), full = SMALL.full && can, held = card.contains(document.activeElement) && document.activeElement.getAttribute("aria-label"), was = card.querySelector(".rd-read"), top = was ? was.scrollTop : 0, key = String(on) + RAD.ahead;
  const turn = () => { SMALL.full = !SMALL.full; lsTeamCard(); lsRadarSoon(); };
  const read = h("div.rd-read", { onclick: (e) => { if (can && !e.target.closest("button, a") && !String(getSelection())) turn(); } }, ...p.say.filter(Boolean), ...(full ? [...more, p.who || acts.length ? h("div.rd-turn", h("span", p.who), h("div", ...acts)) : ""] : []).filter(Boolean));
  card.replaceChildren(...[h("div.rd-first", read, can ? h("button.rd-more-b", { type: "button", "aria-expanded": String(full), "aria-label": full ? "Show less" : "Show more", onclick: turn }, icon("chevron", 20)) : ""), stops.length > 1 ? h("div.rd-tabs", { role: "group", "aria-label": "What to look at" }, ...stops.map(tab)) : ""].filter(Boolean));
  if (RAD.play && was && !full) read.style.minHeight = was.offsetHeight + "px";      // while it plays, the map stays put
  card.classList.toggle("rd-full", full); card.classList.toggle("rd-can", can); if (card.dataset.stop === key) read.scrollTop = top; card.dataset.stop = key;
  if (held) { const b = [...card.querySelectorAll("button")].find((q) => q.getAttribute("aria-label") === held) || card.querySelector(".rd-more-b"); if (b) b.focus({ preventScroll: true }); }
}
function lsSmallHome() {
  const d = RAD.doc, W = RAD.cv.clientWidth, H = RAD.cv.clientHeight; RAD.free = { l: 0, r: 0, t: 0, b: RAD.under, home: true }; SMALL.home = true;
  Object.assign(RAD.view, { x: (d.lon - d.west) / d.cell, z: lsTeamLeast(W, H) }); const f = lsRadarFit(W, H); RAD.view.y = (d.north - d.lat) / d.cell + (RAD.under / 2 - 30) / f.sy;
}
/** Where a town's name would stand under a button or the headline: left out. */
const lsSmallTaken = () => { const at = RAD.cv.getBoundingClientRect(); return [...RAD.host.querySelectorAll(".rd-zoom button, .sk-words h1, .sk-words p, .rd-about, .ls-back")].map((b) => b.getBoundingClientRect()).filter((r) => r.width).map((r) => [r.left - at.left, r.top - at.top, r.right - at.left, r.bottom - at.top]); };
/** The bar for asking Bluebird anything waits behind a button here, so that the map gets its place. */
const lsSmallChat = () => h("button.rd-chat", { type: "button", "aria-label": "Ask Bluebird", onclick: () => openChat({}) }, icon("chat", 20));
