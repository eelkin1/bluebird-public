/* ------------------------------------------------------------------ V1 The Column: the 3D sky over one spot
 * #column-<key>, opened from a briefing, a plan or a place (no new tab). Code bakes the scene (bb.column) and a run
 * writes it to the database in parts (collection `scenes`: `<key>~index`, `<key>~p0`, ...; JC-V1-2) plus one card
 * `now/column/<key>` that says it exists. The page checks every part against the index before it draws anything,
 * then hands the scene to app/src/column3d.js (window.BBColumn), which owns the 3D view. Nothing here makes a number. */
const colState = { key: "", host: null, handle: null, scene: null, err: "", loading: false, hour: 0, flip: "" };
const colScenes = new Map();          // whole-scene sha256 -> scene (a bake read once per visit)

function columnCards() {
  return cardsUnder("now/column/").map((c) => ({ card: c, p: obj(c.payload) })).filter((x) => str(x.p.key));
}
function columnFor(where) {
  const w = obj(where);
  return columnCards().find((x) => (w.case && str(x.p.case) === w.case) || (w.key && x.p.key === w.key)
    || (w.place && str(obj(x.p.place).name).toLowerCase() === String(w.place).toLowerCase())) || null;
}
/** A link to the Column, for a briefing, plan or place that has one; null when none is baked. */
function columnLink(where, label) {
  const c = columnFor(where);
  if (!c) return null;
  return h("a.card.tone.tone-blue.column-link", { href: "#column-" + c.p.key },
    h("div.eyebrow", "The sky in 3D"), h("div", label || ("See what's falling over " + str(obj(c.p.place).name) + ", from the ground to about 39,000 ft ›")));
}

async function sha256Hex(text) {
  if (!(window.crypto && crypto.subtle)) return null;
  const b = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");
}
/** Read a scene's parts and check each against the index the card carries (and the whole); any mismatch means no
 * picture. Each bake writes new part documents, so the card and its parts always belong to one bake. */
async function loadScene(index) {
  if (!state.db) throw new Error("Sign in to Claude to see the 3D view.");
  const have = colScenes.get(index.sha256);
  if (have) return have;
  const scene = JSON.parse(await loadParts(index));
  colScenes.set(index.sha256, scene);
  return scene;
}
/** The text a card's index names, put together from its parts in `scenes`, each part and the whole checked. */
async function loadParts(index) {
  const db = state.db;
  const texts = [];
  for (const p of arr(index.parts)) {
    const d = await db.collection("scenes").doc(str(p.id)).get();
    const t = d.exists ? str(obj(d.data()).text) : "";
    if (!t) throw new Error("Part of this 3D scene is missing; the next run writes it again.");
    const sh = await sha256Hex(t);
    if (sh !== null && sh !== p.sha256) throw new Error("Part of this 3D scene doesn't match; the next run writes it again.");
    texts.push(t);
  }
  const whole = texts.join("");
  const sh = await sha256Hex(whole);
  if (sh !== null ? sh !== index.sha256 : whole.length !== index.bytes) throw new Error("This 3D scene doesn't match its index; the next run writes it again.");
  return whole;
}
async function loadColumnScene(key) {
  const c = columnFor({ key });
  const ix = c && obj(c.p.index);
  if (!ix || !arr(ix.parts).length) throw new Error("This 3D scene isn't on the page yet.");
  const scene = await loadScene(ix);
  let wider = null;
  if (c.p.wider && arr(obj(c.p.wider).parts).length) {
    try { wider = await loadScene(obj(c.p.wider)); } catch (e) { wider = null; }   // the spot still shows; no wider switch
  }
  return { scene, wider };
}

function openHour(scene, p) {
  const F = arr(scene.frames), t = (f) => Date.parse(str(f.valid_utc).replace(/Z$/, ":00Z"));
  const wet = (f) => str(obj(obj(f.column).why).falls || obj(f.column).ground_type || "none") !== "none";
  if (!F.length) return 0;
  const now = Date.now(), w = arr(obj(p).window).map((x) => Date.parse(x));
  const from = Math.max(Math.floor(now / 3600000) * 3600000, w.length === 2 && !isNaN(w[0]) ? w[0] : -Infinity);
  const to = w.length === 2 && !isNaN(w[1]) ? w[1] : Infinity;
  const ahead = F.map((f, i) => [f, i]).filter(([f]) => t(f) >= from && t(f) <= to);
  if (ahead.length) { const hit = w.length === 2 ? ahead.find(([f]) => wet(f)) : null; return (hit || ahead[0])[1]; }
  if (t(F[F.length - 1]) < now) { const i = F.findIndex(wet); return i >= 0 ? i : 0; }
  return 0;
}

/** The observer's report of high cloud (code's words, bb.columncheck.seen_high) for an hour in which HRRR has none:
 * that hour's own, or on the hour it is now the one before it, whose time is in the text. */
function columnSeen(F, S, sum) {
  const why = obj(obj(F.column).why), t = arr(S.frames).map((f) => str(f.valid_utc)), i = t.indexOf(str(F.valid_utc));
  if (arr(why.thin_layers).concat(arr(why.cloud_layers)).some((c) => +c.top_m > 3660)) return "";
  const at = (k) => obj(arr(sum.seen_high).find((x) => str(x.valid_utc) === t[k]));
  const now = Math.abs(Date.now() - Date.parse(t[i].replace(/Z$/, ":00Z"))) < 3600000;
  const r = str(at(i).text) || !now || !i ? at(i) : at(i - 1);
  if (!str(r.text)) return "";
  return r.text + (r.little ? " HRRR has none over your spot; those clouds may not be over you."   // review S1: a few, miles away
    : " HRRR is missing that high cloud here, so the picture doesn't show it.");
}

function columnTick() {
  const S = colState.scene, api = colState.handle && colState.handle.api;
  if (!S || !api || api.touched || document.hidden) return;
  const t = arr(S.frames).map((f) => Date.parse(str(f.valid_utc).replace(/Z$/, ":00Z")));
  const hour = Math.floor(Date.now() / 3600000) * 3600000;
  if (!(t[api.hour] < hour) || !(t[t.length - 1] >= hour)) return;       // still current or ahead; or the scene has run out
  api.show(t.findIndex((x) => x >= hour));
}
setInterval(columnTick, 30000);
document.addEventListener("visibilitychange", columnTick);

function columnLeave(route) {
  if (route && route.sub === "column" && route.arg === colState.key) return;
  if (colState.handle) { try { colState.handle.destroy(); } catch (e) { /* gone */ } }
  Object.assign(colState, { key: "", host: null, handle: null, scene: null, err: "", loading: false, hour: 0, flip: "" });
}

async function columnMount(key) {
  colState.loading = true;
  try {
    const { scene, wider } = await loadColumnScene(key);
    const ground = typeof columnGround === "function" ? await columnGround(key, scene, wider) : null;      // the place's real land (app/longsky/js/80-column.js)
    if (colState.key !== key) return;
    colState.scene = scene;
    if (!window.BBColumn) throw new Error("The 3D view didn't load.");
    // A redraw morphs the page into the live DOM, so the node on screen may not be the one built here: use the live one.
    const live = document.querySelector('.col-host[data-keep="column-' + key + '"]');
    if (live) colState.host = live;
    const tz = str(obj(scene.spot).tz) || "America/New_York";
    const zl = (() => { try { return " " + new Intl.DateTimeFormat("en-US", { timeZone: tz, timeZoneName: "short" })
      .formatToParts(new Date(Date.parse(arr(scene.frames)[0].valid_utc.replace(/Z$/, ":00Z")))).find((x) => x.type === "timeZoneName").value; } catch (e) { return ""; } })();
    const c = columnFor({ key });
    colState.handle = await window.BBColumn.mount(colState.host, scene, {
      tz, tzLabel: zl, wider, land: ground, hour: openHour(scene, c && c.p), speed: !!BB_PREVIEW, title: "3D view of the sky over " + str(obj(scene.spot).name),
      onHour: (i) => { colState.hour = i; columnPanel(); },
      // preview only: the speed check saves itself as a tap, so the builder reads it from the page's data
      onSpeed: (m) => { if (!state.db) return; const t = new Date().toISOString(), ua = navigator.userAgent;
        const device = /iPhone/.test(ua) ? "iphone" : /iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1) ? "ipad" : /Macintosh/.test(ua) ? "mac" : "other";
        const id = "speed-" + t.replace(/[-:TZ.]/g, "").toLowerCase() + "-" + Math.random().toString(36).slice(2, 6);
        Promise.resolve().then(() => state.db.collection("taps").doc(id).set(Object.assign({ tap_id: id, kind: "speed", tapped_utc: t, device, scene: key }, m))).catch(() => {}); },
    });
  } catch (e) {
    colState.err = (e && e.message) || "The 3D view couldn't open.";
  } finally {
    colState.loading = false;
    render(false);
    columnPanel();
  }
}

VIEWS.column = (key) => {
  key = str(key);
  const root = h("div.column-view");
  root.append(h("a.back", { href: "#dashboard" }, "‹ Back"));
  const c = columnFor({ key });
  const place = c ? str(obj(c.p.place).name) : (colState.scene ? str(obj(colState.scene.spot).name) : "");
  root.append(h("h1.serif.col-title", place ? "The sky over " + place : "The sky in 3D"));
  if (!c && !colState.scene) {
    root.append(h("p.empty", "There's no 3D scene for this place yet. It's baked when a briefing or plan asks for it."));
    return root;
  }
  if (colState.key !== key) {
    columnLeave(null);
    colState.key = key;
    colState.host = h("div.col-host", { "data-keep": "column-" + key });
    columnMount(key);
  }
  // the same children in the same order every time (morph matches by position), so the live 3D host never shifts
  root.append(colState.err ? h("div.card.tone.tone-amber.col-alert", { role: "alert" }, colState.err) : h("div.col-alert"));
  root.append(h("div.col-answer", { id: "col-answer", "data-keep": "colanswer-" + key },
    c && str(c.p.period) ? h("p.col-period", str(c.p.period)) : null));
  root.append(colState.host);
  root.append(h("div.col-panel", { id: "col-panel", "data-keep": "colpanel-" + key }));
  return root;
};

/** The column beside the 3D view: what falls and why (code's line), the temperature by height with the cloud,
 * the 0 °C line and the warm layer, the other models at the nearest sounding site, and the forecasters' pins.
 * Every value is the scene's own; the page converts SI to °F and feet and draws. Heights here are true (not ×5). */
const COL_FT = 3.28084;
function svgEl(tag, attrs, ...kids) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) n.setAttribute(k, String(v));
  for (const k of kids) if (k != null) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return n;
}
const colFt = (m) => Math.round(m * COL_FT / 100) * 100;
const colFtText = (m) => colFt(m).toLocaleString("en-US") + " ft";

function columnMast(F, flipSnd, flipName, pins) {
  const col = obj(F.column), why = obj(col.why), prof = arr(col.profile);
  if (!prof.length) return null;
  const z0 = prof[0].z_m;
  const air = prof.map((r) => ({ z: r.z_m - z0, f: kToF(r.t_k) }));
  const other = arr(flipSnd && flipSnd.profile).map((r) => ({ z: r.z_agl_m, f: kToF(r.t_k) }));
  const cl = arr(why.cloud_layers), thin = arr(why.thin_layers), top = Math.max(0, ...cl.concat(thin).map((c) => c.top_m));
  const zmax = Math.min(12000, Math.max(4000, top + 1500));
  const inView = air.concat(other).filter((p) => p.z <= zmax).map((p) => p.f).concat([32]);
  const fmin = Math.floor((Math.min(...inView) - 4) / 10) * 10, fmax = Math.ceil((Math.max(...inView) + 4) / 10) * 10;
  const W = 320, H = 360, L = 52, R = 12, T = 10, B = 30;
  const x = (f) => L + (f - fmin) / (fmax - fmin) * (W - L - R), y = (z) => H - B - z / zmax * (H - T - B);
  const g = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "col-mast", role: "img",
    "aria-label": "Temperature by height over the spot, with the cloud and the freezing line" });
  for (const c of thin) g.append(svgEl("rect", { x: L, width: W - L - R, y: y(Math.min(zmax, c.top_m)), height: Math.max(2, y(c.base_m) - y(Math.min(zmax, c.top_m))), class: "m-thin" }));
  for (const c of cl) g.append(svgEl("rect", { x: L, width: W - L - R, y: y(Math.min(zmax, c.top_m)), height: Math.max(2, y(c.base_m) - y(Math.min(zmax, c.top_m))), class: "m-cloud" }));
  const wn = obj(obj(col.diagnosis).warm_nose);
  if (isNum(wn.base_m)) g.append(svgEl("rect", { x: L, width: W - L - R, y: y(Math.min(zmax, wn.top_m)), height: Math.max(2, y(wn.base_m) - y(Math.min(zmax, wn.top_m))), class: "m-warm" }));
  const stepFt = zmax * COL_FT > 20000 ? 10000 : zmax * COL_FT > 8000 ? 5000 : 2000;
  for (let ft = 0; ft / COL_FT <= zmax; ft += stepFt) {
    g.append(svgEl("line", { x1: L, x2: W - R, y1: y(ft / COL_FT), y2: y(ft / COL_FT), class: "m-grid" }));
    g.append(svgEl("text", { x: L - 6, y: y(ft / COL_FT) + 4, "text-anchor": "end", class: "m-tick" }, ft === 0 ? "ground" : (ft / 1000) + "k ft"));
  }
  const stepF = fmax - fmin > 70 ? 20 : 10;
  for (let f = Math.ceil(fmin / stepF) * stepF; f <= fmax; f += stepF) g.append(svgEl("text", { x: x(f), y: H - 10, "text-anchor": "middle", class: "m-tick" }, f + "°"));
  if (32 >= fmin && 32 <= fmax) {
    g.append(svgEl("line", { x1: x(32), x2: x(32), y1: T, y2: H - B, class: "m-zero" }));
    g.append(svgEl("text", { x: x(32) + 4, y: T + 10, class: "m-tick m-zero-t" }, "32°F"));
  }
  const line = (pts, cls) => svgEl("polyline", { points: pts.filter((p) => p.z <= zmax).map((p) => x(p.f).toFixed(1) + "," + y(p.z).toFixed(1)).join(" "), class: cls });
  if (other.length) g.append(line(other, "m-other"));
  g.append(line(air, "m-air"));
  pins.forEach((p, i) => {
    const zz = arr(p.z_agl_m), mid = isNum(zz[0]) ? (zz[0] + (isNum(zz[1]) ? zz[1] : zz[0])) / 2 : null;
    if (mid == null || mid > zmax) return;
    g.append(svgEl("circle", { cx: W - R - 8, cy: y(mid), r: 8, class: "m-pin" }));
    g.append(svgEl("text", { x: W - R - 8, y: y(mid) + 4, "text-anchor": "middle", class: "m-pin-t" }, String(i + 1)));
  });
  const key = h("p.small.dim.col-key", h("span.k-air", "HRRR over the spot"), other.length ? h("span.k-other", flipName) : null,
    cl.length ? h("span.k-cloud", "cloud") : null, thin.length ? h("span.k-thin", "thin cloud") : null, isNum(wn.base_m) ? h("span.k-warm", "warm layer") : null, "True height, not ×5.");
  return [g, key];
}

function columnPanel() {
  const el = document.getElementById("col-panel");
  if (!el || !colState.scene) return;
  const S = colState.scene, F = arr(S.frames)[colState.hour];
  if (!F || !F.column) { el.replaceChildren(); return; }
  const col = obj(F.column), why = obj(col.why);
  const flip = obj(S.flip), st = obj(flip.station), models = obj(flip.models);
  const names = Object.keys(models).sort((a, b) => (a === "hrrr" ? -1 : b === "hrrr" ? 1 : 0));
  if (colState.flip && !names.includes(colState.flip)) colState.flip = "";
  const fm = colState.flip ? obj(models[colState.flip]) : null;
  const fsnd = fm ? obj(obj(fm.frames)[F.valid_utc]) : null;
  const label = (m) => (m === "hrrr" ? "HRRR there" : m.toUpperCase());
  const flipName = colState.flip ? (colState.flip === "hrrr" ? "HRRR" : colState.flip.toUpperCase()) + " at " + str(st.name) : "";
  const pins = arr(S.pins).filter((p) => p.valid_utc === F.valid_utc);
  const card = columnFor({ key: colState.key }), cp = obj(card && card.p);
  // the checks (D2): what was checked and, plainly, where HRRR was wrong. The card's line is the newest (the hourly
  // re-check updates the card, not the scene).
  const sum = obj(Object.keys(obj(cp.checks_summary)).length ? cp.checks_summary : S.checks_summary);
  const seen = columnSeen(F, S, sum);
  const ans = document.getElementById("col-answer");
  if (ans) ans.replaceChildren(...[h("h2.col-why", str(why.line) || ("At the ground: " + str(col.ground_type) + " (HRRR's own call).")),
    seen ? h("p.small.tone-amber.col-seen", seen) : null,
    str(why.doubt) ? h("p.small.tone-amber.col-doubt", why.doubt) : null,
    str(S.period || cp.period) ? h("p.col-period", str(S.period || cp.period)) : null].filter(Boolean));
  const kids = [];
  const mast = columnMast(F, fsnd && fsnd.profile ? fsnd : null, flipName, pins);
  if (mast) kids.push(h("div.col-mast-wrap", mast));
  if (arr(why.steps).length) kids.push(h("ul.col-steps", arr(why.steps).map((s) => h("li", s))));
  if (str(sum.line)) kids.push(h("p.small.col-checks" + (sum.failed ? ".tone-amber" : ""), str(sum.line)));
  if (arr(sum.wrong).length > 1) kids.push(h("details.col-wrong", h("summary.small", "Every hour HRRR was wrong (" + arr(sum.wrong).length + ")"),
    h("ul.small", arr(sum.wrong).map((w) => h("li", str(w.check) + ", " + str(w.when) + ": " + str(w.detail))))));
  if (names.length) {
    // the words are code's (bb.columnmodels.say): the model's own call, its column only as "if something fell"
    const miles = Math.round((+st.km || 0) * 0.621371);
    const where = str(fm && fm.run) + (fm && str(fm.run_note) ? " (" + str(fm.run_note) + ")" : "") + " at " + str(st.name) + ", " + miles + " miles away"
      + (colState.flip === "hrrr" ? " (same model, another place)" : "");
    const say = !fm ? "" : !fsnd || !fsnd.diagnosis ? label(colState.flip) + ": no run covers this hour."
      : where + ". " + (str(fsnd.say) || (str(obj(fsnd.diagnosis).top_down) + "."));
    kids.push(h("div.col-flip", h("p.small", "Compare at the nearest sounding site, " + str(st.name) + ":"),
      h("div.seg", { role: "group", "aria-label": "Other models" },
        [h("button", { type: "button", "aria-pressed": String(!colState.flip), onclick: () => { colState.flip = ""; columnPanel(); } }, "HRRR only")]
          .concat(names.map((m) => h("button", { type: "button", "aria-pressed": String(colState.flip === m), onclick: () => { colState.flip = m; columnPanel(); } }, label(m))))),
      say ? h("p.small.col-flip-say", say) : null));
  }
  if (pins.length) kids.push(h("div.col-pins", h("p.small", "What the forecasters pointed at:"),
    h("ol", pins.map((p) => h("li", h("b", str(p.seat)), " (" + str(p.what) + ", " + str(p.run)
      + (p.station && p.station !== st.id ? " at " + str(p.station).toUpperCase() : "") + "): " + str(p.text))))));
  if (str(cp.wider_note)) kids.push(h("p.small.dim.col-wider-note", str(cp.wider_note)));
  kids.push(h("p.small.dim", "From the HRRR run's own 3 km cell over " + str(obj(S.spot).name) + "; the explanation is written by code from that column."));
  el.replaceChildren(...kids);
}
