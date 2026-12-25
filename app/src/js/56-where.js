const WHERE_REQ = /^(?:I'm here now: (.+?)(?: \(where ([a-z0-9-]+)\))?|Follow my calendar again)$/;
const WHERE_HOLD_MS = 20 * 60e3;     // an hourly run that began before the tap can still write the old place (as JC-WM-10)

function whereTap() {
  const sent = new Map(requestDocs().map((d) => [d.request_id, str(d.sent_utc)]).concat(pendingAll().map((p) => [p.req.id, p.req.sent_utc])));
  return requestRows().map((r) => {
    const m = WHERE_REQ.exec(r.text);
    return m && r.status !== "failed" && r.status !== "overdue" ? { name: m[1] || "", id: m[2] || "", auto: !m[1], at: sent.get(r.id) || r.at, open: requestOpen(r), row: r } : null;
  }).filter(Boolean).sort((a, b) => b.at.localeCompare(a.at))[0] || null;
}
function whereSet(c) {
  const p = obj(c && c.payload), t = whereTap();
  if (!c || !t || !(t.open || Date.parse(c.issued_utc) < Date.parse(t.at) + WHERE_HOLD_MS)) return null;
  if (str(p.changed_utc) >= t.at) return null;                            // the card already counts it, or something later
  const auto = obj(p.auto), named = (n) => arr(p.choices).find((x) => x && x.name === n);
  const x = t.auto ? Object.assign({}, named(auto.place), { name: auto.place, tz: auto.tz }) : arr(p.choices).find((y) => y && y.id === t.id);
  if (!x || !str(x.name)) return null;                                     // a typed town: its place comes with the reply
  return Object.assign({}, p, { place: x.name, tz: str(x.tz) || p.tz, lat: x.lat, lon: x.lon, source: t.auto ? str(auto.source) || "home" : "manual",
    line: "", until: "", still: false, sun: null, flight: null, plan_id: null, screen: str(x.screen), changed_utc: t.at, tapped: true });
}
function beforeMove(c) { const p = here().p; return !!(c && str(p.changed_utc) && str(c.issued_utc) < str(p.changed_utc)); }

const SAME_TOWN_KM = 8, DAY_HOURS = [8, 22];     // config/near.yaml same_town_km, config/whereabouts.yaml day_hours, checked by bb/tests/test_right_place.py
const kmBetween = (a, b) => Math.hypot(a.lat - b.lat, (a.lon - b.lon) * Math.cos(a.lat * Math.PI / 180)) * 111.2;
function staysAhead() {
  const w = here(), now = Date.now(), all = arr(w.p.stays).filter((s) => s && str(s.place) && isNum(s.lat) && isNum(s.lon)), ms = (t) => Date.parse(str(t)) || null;
  const row = (s) => ({ from: Math.max(now, ms(s.from_utc) || now), until: ms(s.until_utc), place: str(s.place), tz: str(s.tz) || w.tz, lat: s.lat, lon: s.lon, plan_id: str(s.plan_id), screen: "" });
  const on = all.findIndex((s) => (ms(s.from_utc) || 0) <= now && (!ms(s.until_utc) || ms(s.until_utc) > now)), next = all.filter((s) => ms(s.from_utc) > now).map(row);
  const first = on > 0 && !w.p.tapped ? row(all[on]) : { from: now, until: null, place: w.place, tz: w.tz, lat: w.lat, lon: w.lon, plan_id: str(w.p.plan_id), screen: str(w.p.screen) };
  first.until = next.length ? next[0].from : null;
  return [first].concat(next);
}
function stayOn(ymd, stays) {
  const at = (hour, tz) => { let t = Date.parse(ymd + "T12:00:00Z"); for (let i = 0; i < 3; i++) t += (hour * 60 - localMinutes(t, tz).mins) * 60000 + Date.parse(ymd) - Date.parse(ymdIn(tz, t)); return t; };
  let best = stays[0], most = 0;
  for (const s of stays) {
    const lo = at(DAY_HOURS[0], s.tz), hi = at(DAY_HOURS[1], s.tz), spent = Math.min(hi, s.until || hi) - Math.max(lo, s.from);
    if (spent > most || (most === 0 && s.from < hi)) { best = s; most = Math.max(spent, 0); }
  }
  return best;
}
const townOf = (name) => str(name).split(",")[0];
function daysInWords(n) {
  const w = here(), stays = staysAhead(), runs = [];
  if (stays.length < 2) return "";
  for (let i = 0, ymd = ymdIn(w.tz); i < n; i++, ymd = new Date(Date.parse(ymd) + 864e5).toISOString().slice(0, 10)) {
    const p = stayOn(ymd, stays).place, r = runs[runs.length - 1];
    if (r && r.p === p) r.b = ymd; else runs.push({ p, a: ymd, b: ymd });
  }
  return runs.length < 2 ? "" : runs.map((r) => dateLabel(r.a) + (r.a === r.b ? "" : " to " + dateLabel(r.b)) + " in " + r.p).join("; ");
}

function setWhere(x) {
  const w = here(), was = w.p.source === "manual" ? arr(w.p.choices).find((y) => y && y.name === w.place) : null;
  const send = (y) => sendRequest({ text: y ? "I'm here now: " + y.name + " (where " + y.id + ")" : "Follow my calendar again", mode: "known", quiet: true });
  send(x);
  if (BB_PREVIEW) return;
  toast(x ? "You're in " + x.name + "." : "Following your calendar.", { label: "Undo", run: () => { send(was); toast("Undone.", null, "ok"); } }, "ok");
}
function whereLine(w) {
  const src = w.p.source === "manual" ? "Set by you" + (str(w.p.until) ? ", until " + shortWhen(w.p.until, w.tz) + " or your next booked move" : "")
    : w.p.source === "trip" ? "From your trip" : w.p.source === "flight" ? "From your flight" : "From your calendar";
  return src + " · " + tzName(w.tz);
}
function stillThere() {
  const w = here(), x = arr(w.p.choices).find((y) => y && y.name === w.place);
  if (!w.p.still || !x) return null;
  return h("div.card.still", h("b", "Still in " + w.place + "?"), h("p.small", "Your weather and storm warnings follow it. Your calendar says " + str(obj(w.p.auto).place) + "."),
    h("div.choices", h("button.choice", { type: "button", onclick: () => setWhere(x) }, "Yes"), h("button.choice", { type: "button", onclick: () => setWhere(null) }, "Back to my calendar")));
}
function whereRows() {
  const w = here(), manual = w.p.source === "manual", auto = obj(w.p.auto), list = arr(w.p.choices).filter((x) => x && x.id && x.name && x.name !== auto.place);
  const t = whereTap(), finding = t && t.open && !t.id && !t.auto ? t.name : "";
  const asked = requestRows().find((r) => { const m = WHERE_REQ.exec(r.text); return m && m[1] && !m[2]; });
  const failed = asked && ["failed", "overdue"].includes(asked.status) && !(t && t.at > asked.at) && Date.now() - Date.parse(asked.at) < 6 * 3600e3 ? asked : null;
  const town = h("input", { type: "text", id: "where-town", placeholder: "Another town, with its state", "aria-label": "Another town, with its state", maxlength: "48", autocomplete: "off" });
  return h("div.set-where", { id: "set-where" },
    h("div", h("div.mr-t", w.place), h("div.small", whereLine(w))),
    arr(w.p.choices).length || auto.place ? h("div.choices", { role: "group", "aria-label": "Where you are" },
      h("button.choice", { type: "button", "data-where": "auto", "aria-pressed": String(!manual) }, "Automatic" + (auto.place ? ": " + auto.place : "")),
      ...list.map((x) => h("button.choice", { type: "button", "data-where": x.id, "aria-pressed": String(manual && x.name === w.place) }, x.name))) : null,
    h("form.where-form", { onsubmit: (ev) => {
      ev.preventDefault();
      const v = $("where-town").value.trim().replace(/\s+/g, " ").replace(/[()]/g, "");
      if (!v) return;
      delete keptValues["where-town"];
      $("where-town").value = "";
      $("where-town").blur();
      sendRequest({ text: "I'm here now: " + v, mode: "known", sentText: "Finding " + v + ". It takes about a minute." });
    } }, town, h("button.btn", { type: "submit" }, "Set")),
    finding ? h("p.small", { role: "status" }, h("span.dot.blue.pulse"), " Finding " + finding + "…") : null,
    failed ? h("p.req-err", { role: "alert" }, failed.error || DIDNT_COME_BACK) : null,
    h("p.small", "Weather, “today” and quiet hours follow this at once; alerts follow with the next hourly check. K-ville's evening notifications stay on Eastern time."));
}
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("#set-where button[data-where]");
  if (!b) return;
  const id = b.dataset.where;
  if (b.getAttribute("aria-pressed") === "true") return;
  setWhere(id === "auto" ? null : arr(here().p.choices).find((x) => x && x.id === id));
});
