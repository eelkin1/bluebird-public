const CALL = { all: null, now: null, on: false };
const CALL_WORDS = ["dry", "light", "moderate", "heavy"];
/** Which of the four a cell of the radar is. The faintest step is mostly drizzle that never lands: dry. */
const lsCallKind = (c) => { const s = c >> 1, snow = c & 1; return s < 2 ? 0 : s >= (snow ? 5 : 7) ? 3 : s >= (snow ? 4 : 5) ? 2 : 1; };
const lsCallTimes = (d) => arr(obj(d.marks).next).filter((q) => q && isNum(q.code) && isNum(Date.parse(q.at)));
function lsCallLoad() {
  if (CALL.on || !state.db) return; CALL.on = true;
  try { state.db.collection("calls").onSnapshot((snap) => { CALL.all = snap.docs.map((d) => d.data() || {}).filter((c) => arr(c.at).length && arr(c.eye).length === c.at.length && arr(c.code).length === c.at.length); lsCallGrade(); }, () => { CALL.all = null; }); } catch (e) { CALL.all = null; }
}
const lsCallBrief = (d) => (lsCallTimes(d).length ? `- Also hand back \`next\`: your own call, from the pictures, for what falls right on the blue dot at ${lsCallTimes(d).map((q) => clock(q.at, d.tz)).join(", ")}: a list of ${lsCallTimes(d).length} words out of dry, light, moderate, heavy. Judge how fast things have moved from scan to scan and carry them on, and what is growing or dying. In rain, green and yellow are light, orange is moderate, red and pink are heavy; the darkest green counts as dry. Every call is graded against the radar.` : "");
/** What it called, kept with code's own. */
function lsCallTake(json, d) {
  const t = lsCallTimes(d), eye = arr(obj(json).next).map((w) => CALL_WORDS.indexOf(str(w).toLowerCase().trim())); if (!t.length || eye.length !== t.length || eye.some((v) => v < 0)) return;
  const doc = CALL.now = { call_id: d.at.at(-1).replace(/\D/g, "").slice(0, 14), scan: d.at.at(-1), place: str(d.place), lat: d.lat, lon: d.lon, tz: d.tz, at: t.map((q) => q.at), eye, code: t.map((q) => lsCallKind(q.code)), fell: t.map(() => null) };
  if (state.db && !BB_PREVIEW) Promise.resolve().then(() => state.db.collection("calls").doc(doc.call_id).set(doc)).catch((e) => console.warn("radar call", e && e.code));
}
/** What fell on the place at a time, from the server's list of every scan; null: not known. */
function lsCallFell(home, at) {
  const t = Date.parse(at); if (!home || !(t <= Date.parse(home.to))) return null; let v = null; for (const [when, code] of arr(home.rows)) if (Date.parse(when) <= t) v = code; return v === null || v === 1 ? null : lsCallKind(v);
}
function lsCallGrade() {
  const d = RAD.doc, home = d && d.home; if (!home || !CALL.all) return;
  for (const c of CALL.all) {
    if (Math.abs(c.lat - d.lat) > 0.005 || Math.abs(c.lon - d.lon) > 0.005) continue; const fell = c.at.map((t, i) => (isNum(arr(c.fell)[i]) ? c.fell[i] : lsCallFell(home, t))); if (fell.every((v, i) => v === (isNum(arr(c.fell)[i]) ? c.fell[i] : null))) continue;
    c.fell = fell; if (!BB_PREVIEW) Promise.resolve().then(() => state.db.collection("calls").doc(c.call_id).set(JSON.parse(JSON.stringify(c)))).catch(() => {});
  }
}
/** {n, eye, code}: how often each was right, over the times when something fell or one of them said it would. */
function lsCallScore() {
  const out = { n: 0, eye: 0, code: 0 }; for (const c of arr(CALL.all)) c.at.forEach((t, i) => { const v = arr(c.fell)[i]; if (!isNum(v) || !(v || c.eye[i] || c.code[i])) return; out.n++; out.eye += v === c.eye[i]; out.code += v === c.code[i]; }); return out;
}
const lsCallFresh = () => CALL.now && RAD.doc && CALL.now.place === str(RAD.doc.place) && Date.parse(RAD.doc.at.at(-1)) - Date.parse(CALL.now.scan) < 20 * 60000;
/** Code's own next hour is there with every scan; Claude's row joins it once it has made its call. */
const lsCallHas = () => !!(RAD.doc && lsCallTimes(RAD.doc).length);
const lsCallTown = () => str(RAD.doc.place).split(",")[0], lsCallShort = (t) => clock(t, RAD.doc.tz).replace(/\s*[ap]\.?m\.?$/i, "");
const lsCallWord = (code) => { const k = lsCallKind(code); return k ? cap(CALL_WORDS[k]) + (code & 1 ? " snow" : " rain") : "Dry"; };
const lsCallInk = (code) => (lsCallKind(code) ? (code & 1 ? RAD_SNOW : RAD_RAIN)[lsClamp((code >> 1) - 1, 0, 7)] : "rgba(255,255,255,.22)");
function lsCallStrip() {
  if (!lsCallHas()) return ""; return h("button.rd-strip", { type: "button", onclick: () => lsTeamPick("hour") }, h("span", "The next hour over " + lsCallTown()), lsCallQuarters());
}
const lsCallQuarters = () => h("span.rd-quarters", ...lsCallTimes(RAD.doc).map((q) => h("span", h("i", { style: { background: lsCallInk(q.code) }, "aria-hidden": "true" }), h("small", lsCallShort(q.at)), h("b", lsCallWord(q.code)))));
/** Its own stop: code's row and Claude's side by side, and how both have done. */
function lsCallCard() {
  const t = lsCallTimes(RAD.doc), c = lsCallFresh() ? CALL.now : null, s = lsCallScore(), row = (name, cells) => h("tr", h("th", { scope: "row" }, name), ...cells.map((v) => h("td", v)));
  const eye = c && t.map((q) => { const i = c.at.findIndex((a) => Math.abs(Date.parse(a) - Date.parse(q.at)) < 6 * 60000); return i < 0 ? "" : cap(CALL_WORDS[c.eye[i]]); }), from = lsCallWay();
  return [h("h2", "The next hour over " + lsCallTown()), h("table.rd-hour", h("thead", h("tr", h("td", ""), ...t.map((q) => h("th", { scope: "col" }, lsCallShort(q.at))))), h("tbody", row("Code", t.map((q) => lsCallWord(q.code))), eye && eye.some(Boolean) ? row("Claude's eye", eye) : "")),
    h("p.rd-fact", (from ? "The dots on the map mark where the air that will be over you then is now. " : "") + (c ? "Go by code's row." : "Made by code from how the radar has moved.") + (s.n ? ` So far code was right ${s.code} of ${s.n} times and Claude ${s.eye} of ${s.n}.` : c ? " Later scans grade both rows; none is graded yet." : ""))];
}
/** Code's next hour in words, for Claude. */
const lsCallSay = (d) => (lsCallTimes(d).length ? "Code's call for right over him: " + lsCallTimes(d).map((q) => `${clock(q.at, d.tz)} ${lsCallWord(q.code).toLowerCase()}`).join(", ") + "." : "");
function lsCallWay() {
  const d = RAD.doc, see = lsEyeSee(), T = Date.parse(d.at.at(-1)); let x = (d.lon - d.west) / d.cell, y = (d.north - d.lat) / d.cell, t = 0; const hx = x, hy = y, out = [];
  for (const q of lsCallTimes(d)) { const end = (Date.parse(q.at) - T) / 60000; for (; t < end; t += 1) { const v = lsEyeFlow(see, x, y); if (!v) return null; x -= v[0] / 60; y -= v[1] / 60; } if (x < 0 || y < 0 || x > d.nx || y > d.ny) break; out.push({ x, y, at: q.at, code: q.code }); }
  const z = out[out.length - 1]; return z && Math.hypot(z.x - hx, z.y - hy) > 4 ? out : null;
}
function lsCallFrame() {
  const way = lsCallWay(), d = RAD.doc; if (!way) return false; const b = lsEyeBox([[(d.lon - d.west) / d.cell, (d.north - d.lat) / d.cell], ...way.map((p) => [p.x, p.y])]);
  lsTeamFrame([b.x - b.w / 2 - 6, b.x + b.w / 2 + 6, b.y - b.h / 2 - 6, b.y + b.h / 2 + 6]); return true;
}
function lsCallOver(g, boxes, both, { sx, sy, ox, oy }) {
  const way = RAD.at === RAD.pics.length - 1 && lsCallWay(), d = RAD.doc; if (!way) return; const P = way.map((p) => ({ ...p, X: p.x * sx + ox, Y: p.y * sy + oy })), hx = (d.lon - d.west) / d.cell * sx + ox, hy = (d.north - d.lat) / d.cell * sy + oy;
  g.save(); g.lineJoin = g.lineCap = "round"; g.setLineDash([2, 8]); both(5, 2.5, () => { g.beginPath(); g.moveTo(P[P.length - 1].X, P[P.length - 1].Y); for (const p of P.slice(0, -1).reverse()) g.lineTo(p.X, p.Y); g.lineTo(hx, hy); }); g.setLineDash([]); g.font = "700 13px " + LS_RAD_FONT(); g.textAlign = "center"; g.textBaseline = "middle"; let last = [hx, hy];
  for (const p of P) { if (Math.hypot(p.X - last[0], p.Y - last[1]) < 22) continue; const flat = Math.abs(p.X - hx) > Math.abs(p.Y - hy), tx = p.X + (flat ? 0 : 32), ty = p.Y + (flat ? 20 : 0), w = lsCallShort(p.at); last = [p.X, p.Y]; g.fillStyle = "#fff"; g.strokeStyle = "rgba(10,18,38,.9)"; g.lineWidth = 2.5; g.beginPath(); g.arc(p.X, p.Y, 6, 0, 7); g.fill(); g.stroke(); g.lineWidth = 4; g.strokeStyle = "rgba(10,18,38,.9)"; g.strokeText(w, tx, ty); g.fillStyle = "#fff"; g.fillText(w, tx, ty); boxes.push([tx - 20, ty - 9, tx + 20, ty + 9]); }
  g.restore();
}
