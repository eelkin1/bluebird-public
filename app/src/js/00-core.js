/* ------------------------------------------------------------------ core: DOM helpers, art, time, state */
const $ = (id) => document.getElementById(id);
const str = (v) => (typeof v === "string" ? v : "");
/** Card text with station codes read as places (step 3 C1-13; config/words.yaml): "KRDU's low" -> "Raleigh-Durham
 * airport's low", "Boston Logan (KBOS)" -> "Boston Logan". Never used on K-ville's card text (locked in season). */
const PLACE_CODES = (typeof BB_FACTS !== "undefined" && BB_FACTS.places) || {};
function plainPlaces(v) {
  return str(v).replace(/\s*\((K[A-Z]{3})\)/g, "").replace(/\bK[A-Z]{3}\b/g, (k) => PLACE_CODES[k] || k);
}
const arr = (v) => (Array.isArray(v) ? v : []);
const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
const isNum = (v) => typeof v === "number" && isFinite(v);

/** h("div.card.tone", {onclick, aria-label…}, child, "text", [children]) — every string becomes a text node. */
function h(tag, attrs, ...kids) {
  const [name, ...classes] = String(tag).split(".");
  const n = document.createElement(name || "div");
  if (classes.length) n.className = classes.join(" ");
  if (attrs && (typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs))) { kids.unshift(attrs); attrs = null; }
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className += (n.className ? " " : "") + v;
    else if (k === "style" && typeof v === "object") Object.assign(n.style, v);
    else if (k === "dataset") Object.assign(n.dataset, v);
    else if (k.startsWith("on") && typeof v === "function") { (n.__on || (n.__on = {}))[k.slice(2)] = v; n.addEventListener(k.slice(2), onDispatch); }
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  append(n, kids);
  return n;
}
/** Handlers live on the element (__on), so a redraw can hand an element that stays on screen its new handlers. */
function onDispatch(ev) { const f = this.__on && this.__on[ev.type]; if (f) return f.call(this, ev); }

function morph(a, b) {
  if (a === b) return;
  // A live widget (the Column's 3D view) marks its host data-keep: a redraw leaves it and everything inside alone.
  if (a.nodeType === 1 && b.nodeType === 1 && a.dataset.keep && a.dataset.keep === b.dataset.keep) return;
  if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName || (a.nodeType === 1 && a.id !== b.id)) { a.replaceWith(b); return; }
  if (a.nodeType === 3 || a.nodeType === 8) { if (a.data !== b.data) a.data = b.data; return; }
  if (a.nodeType !== 1) return;
  const keepOpen = a.tagName === "DETAILS" && a.__user;
  for (const at of [...a.attributes]) if (!b.hasAttribute(at.name) && !(keepOpen && at.name === "open")) a.removeAttribute(at.name);
  for (const at of [...b.attributes]) if (a.getAttribute(at.name) !== at.value && !(keepOpen && at.name === "open")) a.setAttribute(at.name, at.value);
  if (a.__on || b.__on) { a.__on = b.__on; for (const t of Object.keys(b.__on || {})) a.addEventListener(t, onDispatch); }
  morphChildren(a, [...b.childNodes]);
}
function morphChildren(parent, kids) {
  const old = [...parent.childNodes];
  kids.forEach((k, i) => { if (i < old.length) morph(old[i], k); else parent.append(k); });
  for (let i = kids.length; i < old.length; i++) old[i].remove();
}
document.addEventListener("click", (ev) => { const s = ev.target.closest && ev.target.closest("summary"); if (s && s.parentElement && s.parentElement.tagName === "DETAILS") s.parentElement.__user = true; }, true);

function append(n, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false || k === "") continue;
    n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return n;
}

// Static art only (our own constant strings, never card text) is parsed with DOMParser and cloned.
const SVGNS = "http://www.w3.org/2000/svg";
const artCache = new Map();
function art(markup, viewBox, size, cls) {
  const key = viewBox + "|" + markup;
  let base = artCache.get(key);
  if (!base) {
    const doc = new DOMParser().parseFromString(`<svg xmlns="${SVGNS}" viewBox="${viewBox}">${markup}</svg>`, "image/svg+xml");
    base = document.importNode(doc.documentElement, true);
    artCache.set(key, base);
  }
  const s = base.cloneNode(true);
  s.setAttribute("aria-hidden", "true");
  s.setAttribute("focusable", "false");
  if (size) { s.setAttribute("width", size); s.setAttribute("height", size); }
  if (cls) s.setAttribute("class", cls);
  return s;
}
function bird(name, size, flip) {
  const inner = BIRDS[name] || BIRDS.bluebird;
  return art(flip ? `<g transform="translate(64 0) scale(-1 1)">${inner}</g>` : inner, "0 0 64 64", size);
}
const ICONS = {
  dashboard: '<rect x="3" y="3" width="8" height="10" rx="2"/><rect x="13" y="3" width="8" height="6" rx="2"/><rect x="3" y="15" width="8" height="6" rx="2"/><rect x="13" y="11" width="8" height="10" rx="2"/>',
  briefings: '<path d="M6 3h9l4 4v14H6z"/><path d="M9 11h7M9 15h7M9 7h4"/>',
  kville: '<path d="M12 4L3 20h18z"/><path d="M12 4v16M9 20l3-6 3 6"/>',
  plans: '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  scorecard: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
  chat: '<path d="M4 5h16v11H9l-5 4z"/>',
  argue: '<path d="M3 6h10v7H7l-4 3zM21 10h-6v6h3l3 3z"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/>',
  send: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  plane: '<path d="M2 12h20M16 8l5 4-5 4"/>',
  check: '<path d="M5 12l5 5 9-10"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  chevron: '<path d="M9 5l7 7-7 7"/>',
  dots: '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
};
function icon(name, size) {
  const s = art(ICONS[name] || "", "0 0 24 24", size || 18);
  s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor"); s.setAttribute("stroke-width", "1.8");
  s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round");
  return s;
}
function hydrateArt(root) {
  for (const n of (root || document).querySelectorAll("[data-bird]")) if (!n.firstChild) n.append(bird(n.dataset.bird));
  for (const n of (root || document).querySelectorAll("[data-icon]")) if (!n.firstChild) n.append(icon(n.dataset.icon));
}

const ET = "America/New_York";
function zoned(iso, tz, opts) {
  const d = iso instanceof Date ? iso : new Date(iso);
  if (isNaN(d)) return "";
  try { return new Intl.DateTimeFormat("en-GB", Object.assign({ timeZone: tz || ET }, opts)).format(d); }
  catch (e) { return new Intl.DateTimeFormat("en-GB", Object.assign({ timeZone: ET }, opts)).format(d); }
}
/** "7:26 pm" */
function clock(iso, tz) {
  const d = iso instanceof Date ? iso : new Date(iso);
  if (isNaN(d)) return "";
  let parts;
  try { parts = new Intl.DateTimeFormat("en-US", { timeZone: tz || ET, hour: "numeric", minute: "2-digit", hour12: true }).formatToParts(d); }
  catch (e) { parts = new Intl.DateTimeFormat("en-US", { timeZone: ET, hour: "numeric", minute: "2-digit", hour12: true }).formatToParts(d); }
  const g = (t) => (parts.find((p) => p.type === t) || {}).value || "";
  return `${g("hour")}:${g("minute")} ${g("dayPeriod").toLowerCase()}`;
}
const dayLabel = (iso, tz) => zoned(iso, tz, { weekday: "short", day: "numeric", month: "short" });
const longDay = (iso, tz) => zoned(iso, tz, { weekday: "long", day: "numeric", month: "long" });
function when(iso, tz) {
  if (!iso) return "";
  const today = dayLabel(nowDate(), tz) === dayLabel(iso, tz);
  return today ? clock(iso, tz) : dayLabel(iso, tz) + ", " + clock(iso, tz);
}
/** "1:16 pm" today, "Tue 1:16 pm" another day (compact lists). */
function shortWhen(iso, tz) {
  if (!iso) return "";
  const today = dayLabel(nowDate(), tz) === dayLabel(iso, tz);
  return today ? clock(iso, tz) : zoned(iso, tz, { weekday: "short" }) + " " + clock(iso, tz);
}
function dateLabel(ymd) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(str(ymd));
  if (!m) return str(ymd);
  return new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" })
    .format(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])));
}
const nowDate = () => new Date();
const ymdOf = (t, tz) => zoned(t, tz, { year: "numeric", month: "2-digit", day: "2-digit" }).split("/").reverse().join("-");
const iso = (d) => d.toISOString().replace(/\.\d{3}Z$/, "Z");
function ago(isoStr) {
  const m = Math.round((Date.now() - Date.parse(isoStr)) / 60000);
  if (!isFinite(m)) return "";
  if (m < 1) return "just now";
  if (m < 60) return m + " min ago";
  const hrs = Math.round(m / 60);
  return hrs < 36 ? hrs + " h ago" : Math.round(hrs / 24) + " days ago";
}

// ------------------------------------------------------------------ units: SI in cards, °F / mph / in on screen
const cToF = (c) => c * 9 / 5 + 32;
const kToF = (k) => (k - 273.15) * 9 / 5 + 32;
const msToMph = (v) => v * 2.2369363;
const mmToIn = (v) => v / 25.4;
const round = (v) => { const r = Math.round(v); return Object.is(r, -0) ? 0 : r; };
const deg = (c) => (isNum(c) ? round(cToF(c)) + "°" : "–");
const mph = (v) => (isNum(v) ? round(msToMph(v)) + " mph" : "–");
/** A probability (0-1) by the desk's display rule (bb.render; app/assist.js displayPct). */
const pct = (p) => (isNum(p) ? BluebirdAssist.displayPct(p) : null);

// ------------------------------------------------------------------ state
const state = {
  cards: new Map(), taps: [], ready: false, db: null, error: "",
  route: { tab: "dashboard", sub: null, arg: null }, sky: "day",
  replies: new Map(),
};
/** Step 4 Q1: a card with a later `show_from_utc` is in the database but not on any screen yet (the 6:58 edition is
 * written before the forecasters start; a briefing finished early waits for 7:00). Read cards only through these. */
const showing = (c) => { const t = c && c.payload && c.payload.show_from_utc; return !(t && Date.parse(t) > Date.now()); };
const allCards = () => [...state.cards.values()].filter(showing);
const card = (id) => { const c = state.cards.get(id); return c && showing(c) ? c : null; };
const payload = (id) => obj((card(id) || {}).payload);
const cardsUnder = (prefix) => allCards().filter((c) => str(c.card_id).startsWith(prefix));
const isStale = (c) => !!(c && c.stale_after_utc && Date.parse(c.stale_after_utc) < Date.now());
const store = {
  get(k) { try { return localStorage.getItem("bb-" + k); } catch (e) { return null; } },
  set(k, v) { try { localStorage.setItem("bb-" + k, v); } catch (e) { /* private mode: fine */ } },
};

// ------------------------------------------------------------------ toast and sheet
let toastTimer = 0;
/** A short note at the top. `tone`: "ok" shows a tick (it worked), "fail" an amber mark; anything else no mark,
 * so a failure never wears a tick (step 1 F2 1.5). */
function toast(text, action, tone) {
  const t = $("toast");
  t.dataset.tone = tone || "";
  t.replaceChildren(...(tone === "ok" ? [icon("check", 16)] : tone === "fail" ? [h("span.dot.amber", { "aria-hidden": "true" })] : []), h("span.t", text));
  if (action) t.append(h("button", { type: "button", onclick: () => { hideToast(); action.run(); } }, action.label));
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(hideToast, action ? 9000 : 4000);
}
function hideToast() { $("toast").hidden = true; }

let sheetReturn = null;
function openSheet(title, body, opts) {
  const s = $("sheet"), p = s.querySelector(".panel");
  sheetReturn = document.activeElement;
  // the title wraps and Close keeps its place on screen, however long the title (step 1 F2 1.5)
  const head = h("div.sheet-head",
    h("h2.title-m", { id: "sheet-title" }, title),
    h("button.link", { type: "button", "data-close": "", "aria-label": "Close" }, (opts && opts.closeLabel) || "Close"));
  p.replaceChildren(h("div.grab"), head, body);
  s.hidden = false;
  p.focus();
}
function closeSheet() {
  const s = $("sheet");
  if (s.hidden) return;
  s.hidden = true;
  state.sheetRefresh = null;
  if (sheetReturn && sheetReturn.focus) sheetReturn.focus();
}
