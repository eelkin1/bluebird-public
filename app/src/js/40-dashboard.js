/* ------------------------------------------------------------------ Dashboard tab
 * Masthead and sky tape; the desk's read (now/dashboard/top: the editor's headline and highlights, each with its
 * code-worded figures); the weather-now line; On watch (plans, K-ville, Standing Watch); briefings; desk status. */
const TONE_EYEBROW = { calm: "", heads_up: "amber", alert: "red" };

function headlineNode(top) {
  const h1 = h("h1.headline");
  if (top.spans.length) for (const s of top.spans) h1.append(s.em ? h("em", s.t) : s.t);
  else h1.append(top.headline || "The desk has nothing new to flag.");
  return h1;
}
function highlightCard(item, i) {
  const tone = TONES[i % TONES.length];
  const href = linkHash(item.link);
  // a short number (59%, 43°F) leads on the right; a worded figure ("43°F, wind 8 mph ...") goes under the text
  const big = item.figures.length && isNumberFigure(item.figures[0]) ? item.figures[0] : null;
  const rest = big ? item.figures.slice(1) : item.figures;
  const fig = big ? h("div.figs", figure(big, "", tone)) : null;
  const lines = rest.length ? h("ul.hl-figs", ...rest.map((f) => h("li.small", f))) : null;
  const body = h("div.hl", h("div", h("div.eyebrow." + tone, two(i + 1)), h("p.hl-text", item.text), lines), fig);
  return href ? h("a.card.tone.tone-" + tone + ".hl-card", { href }, body) : h("div.card.tone.tone-" + tone + ".hl-card", body);
}
function weatherCard(wx) {
  if (!wx) return null;
  const right = wx.next ? h("span.wx-next", wx.next.text) : wx.gust ? h("span.wx-next", "Gusts " + wx.gust) : null;
  return h("button.card.wx", { type: "button", onclick: () => openWeather(wx), "aria-label": `Weather now in ${wx.place}: ${wx.temp}, ${wx.sky}. Details` },
    h("span.wx-t", wx.temp), h("span.wx-p", wx.place + (wx.sky ? ", " + wx.sky : "")), right,
    wx.stale ? h("span.stale-note.wx-old", "old") : null);
}
/** The next two hours, minute by minute: one bar a step, its height the chance. Under 10% all the way it is one line. */
function minuteCard(m) {
  if (!m) return null;
  const tz = model.where().tz, a = m.bars[0].at, z = m.bars[m.bars.length - 1].at, iso = (t) => new Date(t).toISOString();
  const dry = m.bars.every((b) => b.p < 0.1);
  return h("div.card.minutes", { "data-card": m.card.card_id },
    h("div.q", m.line),
    dry ? null : h("div.mins", { role: "img", "aria-label": m.line }, ...m.bars.map((b) => h("i", { style: { height: Math.max(3, Math.round(b.p * 100)) + "%" } }))),
    dry ? null : h("div.mins-x.small", ...[a, (a + z) / 2, z].map((t) => h("span", clock(iso(t), tz)))),
    h("p.small", (dry ? "" : "Taller means likelier. ") + "From the " + clock(m.at, tz) + " radar over " + m.place));
}
function openWeather(wx) {
  const tz = model.where().tz;
  const hrs = h("div.hours");
  for (const x of wx.hours) hrs.append(h("div.hr", h("span.small", clock(x.at, tz).replace(":00", "")), h("span.tabnum", x.temp == null ? "–" : x.temp + "°"),
    h("span.small", x.prob == null ? "" : x.prob + "%")));
  openSheet("Weather now", h("div.stack",
    h("div.row", h("span.num", wx.temp.replace("°", ""), h("span.u", "°F")), h("div", h("div", wx.place + (wx.sky ? ", " + wx.sky : "")),
      h("div.small", [wx.feels ? "Feels like " + wx.feels : "", wx.wind ? "Wind " + wx.wind : "", wx.gust ? "gusts " + wx.gust : ""].filter(Boolean).join(" · ")))),
    h("p.small", "From the " + wx.from + ". The next 12 hours are Open-Meteo's model: temperature and chance of rain or snow."),
    hrs, h("p.small", freshness(wx.card))));
}
function openDigest(items) {
  const tz = model.where().tz, list = h("ul.digest");
  for (const x of items) list.append(h("li", h("span.small", when(x.at_utc, tz)), h("span", str(x.text))));
  openSheet("Since you last looked", items.length ? list : h("p.muted", "Nothing new."));
}

VIEWS.dashboard = () => {
  const w = model.where(), top = model.top(), wx = model.weatherNow(), dg = model.digest();
  const root = h("div.dash");
  root.append(masthead());
  const main = h("div.dash-main"), side = h("div.dash-side");
  main.append(skyTape());
  const ans = answerBanner();
  if (ans) main.append(ans);
  const col = columnLink({ place: w.place });
  if (col) main.append(col);

  // 01 the desk's read
  const tone = top ? TONE_EYEBROW[top.tone] || "" : "";
  main.append(h("div.eyebrow" + (tone ? "." + tone : ""), { style: { marginTop: "24px" } }, "Today"));
  main.append(top ? headlineNode(top) : h("h1.headline", state.ready ? "The desk hasn't written today's read yet." : "Reading the desk…"));
  const meta = h("div.read-meta");
  if (top) meta.append(h("span.small", (top.by === "editor" ? "Updated " : "Automatic summary, updated ") + when(top.updated, w.tz) + (top.stale ? " · old" : "")));
  if (dg.fresh.length) meta.append(h("button.tag.tone-blue.newtag", { type: "button", onclick: () => openDigest(dg.fresh) }, dg.fresh.length + " new"));
  else if (dg.items.length) meta.append(h("button.link.small-link", { type: "button", onclick: () => openDigest(dg.items) }, "Recent"));
  main.append(meta);
  const wxc = weatherCard(wx);
  if (wxc) main.append(wxc);
  const mc = minuteCard(model.minuteStrip());
  if (mc) main.append(mc);
  if (top && str(top.foot)) main.append(h("p.small.foot", top.foot));

  let items = top ? top.items : [], standIn = false;
  if (!items.length) {
    standIn = true;
    // before the Dashboard Editor's first run: the Standing Watch cases stand in as highlights
    items = model.watch().filter((x) => (x.level === "heads_up" || x.level === "watching") && x.title).slice(0, 4)
      .map((x) => ({ text: x.title + (x.why ? ". " + x.why : ""), figures: x.pct == null ? [] : [x.pct + "%"], link: null }));
  }
  const grid = h("div.hl-grid");
  items.forEach((it, i) => grid.append(highlightCard(it, i)));
  if (items.length) main.append(grid);

  // 02 on watch
  side.append(sect(2, "On watch"));
  const watch = h("div.stack");
  const hs = model.homeSnow();
  if (hs) watch.append(h("div.card.watch-row.home-snow", { "data-card": hs.id }, h("div", h("div.q", hs.title), hs.why ? h("p.small.clamp", hs.why) : null)));
  for (const p of model.plans().filter((p) => !p.ended)) watch.append(miniPlan(p));
  const kv = miniKville(model.kville());
  if (kv && tentingNow()) watch.append(kv);
  for (const x of standIn ? [] : model.watch().filter((x) => x.level === "heads_up" || x.level === "watching")) {
    watch.append(h("div.card.watch-row", h("div", h("div.q", x.title), x.why ? h("p.small.clamp", x.why) : null), x.pct == null ? null : figure(x.pct + "%", "s")));
  }
  // a big miss from the morning scoring (bb/misses.py), for its 36 hours: what we said, what happened, why
  for (const x of model.watch().filter((x) => x.kind === "miss" && x.title)) {
    watch.append(h("div.card.tone.tone-amber.watch-row.miss-row", h("div", h("div.q", plainPlaces(x.title)), x.why ? h("p.small.clamp", plainPlaces(x.why)) : null)));
  }
  if (!watch.children.length) watch.append(quiet("Nothing on watch. Tell Bluebird about a plan and it starts watching.", "wren"));
  side.append(watch);

  // 03 briefings
  side.append(sect(3, "Briefings"));
  const bl = h("div.blist");
  for (const b of model.briefings().slice(0, 3)) bl.append(briefRow(b));
  const sch = model.schedule();
  for (const x of sch.working) bl.prepend(h("div.brow.working", h("div", h("div.q", str(x.question) || str(x.case)), h("div.small", "The team is on it · " + str(x.phase))), h("span.spinner", { "aria-label": "working" })));
  const asked = new Set(sch.working.map((x) => str(x.case)));
  for (const r of requestRows().filter((r) => (requestOpen(r) || r.status === "failed" || r.status === "overdue") && !asked.has(r.case)).slice(0, 3).reverse()) bl.prepend(requestRow(r));
  if (!bl.children.length) bl.append(h("p.empty", "No briefings yet. Type a question below."));
  side.append(bl);
  if (sch.next[0]) side.append(h("div.next-line", h("span.serif.i", "Next: " + str(sch.next[0].what).toLowerCase()), h("span.small", when(sch.next[0].at_utc, w.tz) + (w.tz !== ET ? " · " + clock(sch.next[0].at_utc, ET) + " ET" : ""))));

  // 04 the desk
  side.append(sect(4, "The forecasters"));
  side.append(dataBar(model.dataStatus(), w.tz));
  const warn = model.notices().filter((n) => n.tone !== "blue");
  if (warn.length) side.append(noticeList(warn, w.tz));
  side.append(deskList(model.deskRows()));
  side.append(h("p.small", [w.place + " time", "amber when an update is late, red when it failed"].join(" · ")));
  const rel = model.reliability();
  if (rel) side.append(h("p.small", rel));
  root.append(main, side);
  setTimeout(focusAsked, 0);
  return root;
};

