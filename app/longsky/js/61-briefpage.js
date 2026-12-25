const BP = { html: new Map(), bad: new Set(), busy: new Set(), wait: 12000 };

async function bpLoad(ix) {
  const text = await loadParts(ix); if (ix.enc !== "gzip-base64") throw new Error("an unknown kind of page: " + ix.enc);
  const raw = Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
  return new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
}
const bpHost = (sha) => document.querySelector('.bp-host[data-keep="page-' + sha + '"]');
function bpGiveUp(sha, why) { if (BP.bad.has(sha)) return; console.warn("the briefing's page:", why); BP.bad.add(sha); render(false); }
/** Put the page in its place on screen (a redraw may have kept an earlier host, frame and all: then there is nothing to do). */
async function bpMount(ix) {
  const sha = ix.sha256; if (!BP.html.has(sha)) {
    if (BP.busy.has(sha)) return; BP.busy.add(sha);
    const slow = setTimeout(() => bpGiveUp(sha, "too slow"), BP.wait);
    try { BP.html.set(sha, await bpLoad(ix)); } catch (e) { bpGiveUp(sha, e.message); } finally { clearTimeout(slow); BP.busy.delete(sha); }
  }
  const host = bpHost(sha); if (!host || !BP.html.has(sha) || BP.bad.has(sha) || host.querySelector("iframe")) return;
  const f = h("iframe", { title: "The briefing", sandbox: "allow-scripts allow-popups", scrolling: "no" }); f.srcdoc = BP.html.get(sha);
  host.append(f); setTimeout(() => { if (f.isConnected && !host.dataset.on) bpGiveUp(sha, "it said nothing"); }, BP.wait);
}
window.addEventListener("message", (ev) => {
  const tall = ev.data && ev.data.bbHeight; if (!isNum(tall) || tall < 100) return;
  for (const f of document.querySelectorAll(".bp-host iframe")) if (f.contentWindow === ev.source) { f.style.height = Math.min(30000, Math.ceil(tall)) + "px"; f.parentElement.dataset.on = "1"; }
});

const bpWritten = VIEWS.briefing;
VIEWS.briefing = (id) => {
  const node = bpWritten(id), b = model.briefing(id), ix = b && b.design; if (!ix || !state.db || BP.bad.has(ix.sha256)) return node;
  const sheet = node.querySelector(":scope > .ls-sheet"), hero = node.querySelector(":scope > .ls-hero"), wide = lsWide(), title = (wide ? sheet : hero).querySelector(wide ? "h2" : "h1").textContent;
  // while it opens, the answer is already there
  const host = h("div.bp-host", { "data-keep": "page-" + ix.sha256 }, h("p.bp-first", ...mdInline(b.bottom)));
  const top = sheet.querySelector(":scope > .ls-sheet-top"); if (top) top.remove();
  sheet.prepend(h("header.bp-full", h("h2", "The full briefing"), h("p.muted", title)));
  node.classList.add("has-page"); setTimeout(() => bpMount(ix), 0);
  if (wide) { const col = h("div.bp-col", host); sheet.replaceWith(col); col.append(sheet); } else {
    hero.replaceWith(h("nav.bp-top", h("a.ls-back", { href: "#briefings" }, icon("back", 22), "Briefings"))); sheet.before(host); }
  return node;
};
