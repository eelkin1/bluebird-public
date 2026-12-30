/* ------------------------------------------------------------------ the radar map ahead of now (#radar): a picture every quarter hour, worked out by code
 * (bb/minute/ahead.py) from how the last hour moved and changed and from NOAA's storm model. Nothing is drawn between two of its times. The slider runs
 * past the newest scan into them; RAD.ahead is which one shows, 1 being the first, 0 a real scan. */
const AHEAD = { doc: null, pics: [], grids: null, at: [], asking: null };
const AHEAD_FAINT = [105, 165, 235];                    // how solid the color is where it's a guess, likely, and near sure
async function lsAheadAsk() {
  const mcp = claudeRuntime() ? await claude.use("mcp") : null; if (!mcp) return null; let p = null;
  try { p = toolPayload(await mcp.callTool(SKY_SERVER, "look_at_sky", { form: "ahead" }, { cache: false })); if (typeof p === "string") p = JSON.parse(p); } catch (e) { return null; }
  return p && p.kind === "ahead" ? p : null;
}
function lsAheadLeave() { Object.assign(AHEAD, { doc: null, pics: [], grids: null, at: [], asking: null }); RAD.ahead = 0; }
/** Asked for with every new scan; the server needs some seconds for it. */
function lsAheadGet() {
  const host = RAD.host, d = RAD.doc; if (!d || AHEAD.asking || (AHEAD.doc && AHEAD.doc.scan >= d.at.at(-1))) return Promise.resolve(null);
  return AHEAD.asking = (async () => {
    try {
      for (let i = 0; i < 25; i++) {
        const r = await lsAheadAsk(); if (RAD.host !== host || !RAD.doc || !r || r.none) return;
        if (!r.wait) { await lsAheadTake(r); return; } await new Promise((ok) => setTimeout(ok, 3000)); if (RAD.host !== host) return;
      }
    } catch (e) { console.warn("radar ahead", e && (e.code || e.message)); }
  })().finally(() => { AHEAD.asking = null; });
}
async function lsAheadTake(r) {
  const d = RAD.doc, size = d.nx * d.ny; if (r.nx !== d.nx || r.ny !== d.ny || Math.abs(r.west - d.west) > 0.001 || Math.abs(r.north - d.north) > 0.001) return;
  const raw = Uint8Array.from(atob(r.gz), (c) => c.charCodeAt(0)), all = new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()); if (RAD.doc !== d && (!RAD.doc || RAD.doc.nx !== d.nx)) return;
  if (!r.at.length || all.length !== size * r.at.length) return;
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)), ink = [RAD_RAIN.map(rgb), RAD_SNOW.map(rgb)], was = RAD.ahead ? AHEAD.at[RAD.ahead - 1] : "";
  AHEAD.doc = r; AHEAD.all = r.at.map((t, i) => {
    const cv = h("canvas", { width: d.nx, height: d.ny }), g = cv.getContext("2d"), img = g.createImageData(d.nx, d.ny), cells = new Uint8Array(size);
    for (let j = 0; j < size; j++) { const v = all[i * size + j], c = v & 31; cells[j] = c; if (c === 1) { img.data.set([10, 15, 28, 150], j * 4); continue; } if (c < 2) continue; const q = ink[c & 1][(c >> 1) - 1]; img.data.set([q[0], q[1], q[2], AHEAD_FAINT[v >> 5]], j * 4); }
    g.putImageData(img, 0, 0); return { at: t, cv, cells, said: obj(arr(r.said)[i]) };
  });
  lsAheadTrim(was);
}
/** Only times still ahead of the newest scan. `was`: the one that showed. */
function lsAheadTrim(was) {
  const T = Date.parse(RAD.doc.at.at(-1)), left = arr(AHEAD.all).filter((p) => Date.parse(p.at) > T + 4 * 60000 && AHEAD.doc && T - Date.parse(AHEAD.doc.scan) < 30 * 60000);
  Object.assign(AHEAD, { pics: left, at: left.map((p) => p.at) }); const i = AHEAD.at.indexOf(was); RAD.ahead = was && left.length ? Math.max(0, i) + 1 : 0; lsRadarWords(); lsRadarSoon();
}
const lsAheadNow = () => (RAD.ahead ? AHEAD.pics[RAD.ahead - 1] || null : null);
/** Every time the slider can stop at, in minutes from the newest scan. */
const lsAheadStops = () => { const T = Date.parse(RAD.doc.at.at(-1)); return [...RAD.doc.at, ...AHEAD.at].map((t) => Math.round((Date.parse(t) - T) / 60000)); };
/** Going past the newest scan: whatever explains the scan itself steps aside. */
function lsAheadClear() { if (EYE.step) lsEyeStop(); if (SHOT.step) lsShotLeave(); if (DEEP.show) { DEEP.show = ""; lsDeepButton(); } if (lsTeamOn()) { const on = RAD.play; lsTeamPick(0); if (on) lsRadarPlay(true); } }
const lsAheadIn = (t) => { const m = Math.round((Date.parse(t) - Date.parse(RAD.doc.at.at(-1))) / 60000); return m < 60 ? "in " + m + " min" : "in " + Math.floor(m / 60) + " hr" + (m % 60 ? " " + (m % 60) + " min" : ""); };
function lsAheadLine(p) {
  const was = RAD.say; RAD.say = lsRadarSays(RAD.doc, p.cells); const say = lsRadarLine(); RAD.say = was;
  return "By " + clock(p.at, RAD.doc.tz) + ": " + say.replace(/^The radar doesn't see .*/, "out of the radar's sight.").replace(/^Nothing is falling/, "nothing falling").replace(/^(The nearest|Light|Moderate|Heavy)/, (w) => w.toLowerCase()).replace(/^(the nearest \w+) is /, "$1 ");
}
/** Share of the map with rain or snow in a set of cells, percent. */
function lsAheadWet(cells) { let seen = 0, wet = 0; for (const c of cells) { if (c !== 1) seen++; if (c > 1 && lsCallKind(c)) wet++; } return seen ? 100 * wet / seen : 0; }
/** What the card says of a picture ahead: how much of the map is wet by then, and how often the test had it right that far out. */
function lsAheadSays(p) {
  const t = p.said, pc = (v) => (v > 0 && v < 1 ? "under 1%" : Math.round(v) + "%"), a = pc(lsAheadWet(RAD.grid)), b = isNum(t.wet) ? pc(t.wet) : "", tenths = (v) => (v ? v + " in 10" : "fewer than 1 in 10");
  return { wet: !b ? "" : a === b ? "Rain or snow still covers " + b + " of the map." : "By then rain or snow covers " + b + " of the map, " + (t.wet > lsAheadWet(RAD.grid) ? "up" : "down") + " from " + a + ".",
    test: isNum(t.rain) ? `In a test on past storms, ${tenths(t.rain)} spots drawn wet this far ahead were wet. It caught ${tenths(num0(t.found))} heavy spots.` : "" };
}
function lsAheadCard(card) {
  const p = lsAheadNow(); if (!p || EYE.step || SHOT.step || DEEP.show || lsTeamOn()) return false; const d = RAD.doc, n = RAD.ahead, s = lsAheadSays(p);
  const go = (to, name, ...x) => h("button", { type: "button", "aria-label": name, onclick: () => { lsRadarPlay(false); lsRadarStep(RAD.pics.length - 1 + to); } }, ...x);
  card.hidden = false; RAD.host.classList.remove("rd-open");
  card.replaceChildren(...[h("h2", "Forecast for " + clock(p.at, d.tz)), s.wet ? h("p", s.wet) : "", h("p.rd-fact", "Fainter color is less sure." + (s.test ? " " + s.test : "")),
    h("div.rd-turn", go(0, "Back to now", "Back to now"), h("span", ""), h("div", go(n - 1, "Earlier", icon("back", 20)), n < AHEAD.pics.length ? go(n + 1, "Later", icon("chevron", 20)) : ""))].filter(Boolean)); return true;
}
