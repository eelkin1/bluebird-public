const FULL = { maxWidth: "infinity", maxHeight: "infinity" }, LEFT = { textAlign: "leading", maxWidth: "infinity", frameAlign: "leading" };
const APP = "https://claude.ai/artifact/EXAMPLE6dc347516b06657";
const SKY = { light: "#DCEAFE", dark: "#0E1A34" }, PAPER = { light: "#F3F3EF", dark: "#0D1424" }, INK = { light: "#0F1A2E", dark: "#EDF1F7" }, GRAY = { light: "#515A6D", dark: "#A3AEC2" };
const BLUE = { light: "#2962CA", dark: "#7DB3FF" }, RUST = { light: "#A24E1F", dark: "#FF9C62" }, RED = { light: "#B53C27", dark: "#FF7A62" }, TRACK = { color: INK, opacity: 0.16 };
const HOUR = 3600000, OLD = 3 * HOUR, READ_OLD = 10 * HOUR, WET = 10;      // OLD: two hourly runs missed. READ_OLD: longer than the Editor's night. WET: from here the 2 hours are worth a chart (as in the app)
const t = (s, font, weight, o = {}) => Text(String(s), { font, weight, color: INK, lineLimit: 1, ...o });
const gray = (s, font = 13, o = {}) => t(s, font, "regular", { color: GRAY, ...o });
const root = { containerBackground: { linear: [SKY, PAPER], from: "top", to: "bottom" }, tint: BLUE, color: INK, padding: 4, align: "leading", spacing: 0, ...FULL };

const FORMATS = new Map(), formatOf = (locale, options) => { const key = locale + JSON.stringify(options); if (!FORMATS.has(key)) FORMATS.set(key, new Intl.DateTimeFormat(locale, options)); return FORMATS.get(key); };
const dayIn = (ms, zone) => { const p = {}; for (const x of formatOf("en-US", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date(ms))) p[x.type] = x.value; return p.year + "-" + p.month + "-" + p.day; };
const weekday = day => formatOf("en-US", { weekday: "short", timeZone: "UTC" }).format(new Date(day + "T12:00:00Z"));
const clock = (ms, zone) => formatOf("en-US", { hour: "numeric", minute: "2-digit", timeZone: zone }).format(new Date(ms)).toLowerCase();
const str = v => (typeof v === "string" ? v.trim() : ""), num = v => (typeof v === "number" && isFinite(v) ? Math.min(100, Math.max(0, v)) : null), list = v => (Array.isArray(v) ? v : []);

// "Today", "tonight" and the like are true only on the day they were written; the Editor sleeps from midnight to 6 (the app has the same rule).
const DAYWORD = /\b(today|tonight|tomorrow|yesterday|overnight|this (morning|afternoon|evening))\b/i;
/** What is still true at ctx.now: today's read, items whose last day has not passed, the part of the 2 hours still ahead. */
const view = ctx => {
  const s = ctx.state, zone = s.tz || ctx.timeZone, today = dayIn(ctx.now, zone);
  const items = s.items.filter(i => i.last >= today), m = s.minutes, bars = m ? m.bars.filter(b => m.at + b.m * 60000 > ctx.now) : [], near = bars.length > 3;
  const read = s.read && ctx.now - s.read.at < READ_OLD ? s.read : null, top = items[0], kept = x => dayIn(read.at, zone) === today || !DAYWORD.test(x);
  return { zone, today, items, warn: top && top.warn ? top : null, bars: near ? bars : [], wet: near && bars.some(b => b.p >= WET), line: near ? m.line : "",
    head: read && kept(read.headline) ? read.headline : top ? top.title + (top.pct ? ": " + top.pct : "") + ", " + top.where + ", " + top.when : "", points: read ? read.points.filter(kept) : [],
    old: s.at > 0 && ctx.now - s.at >= OLD, temp: s.temp && ctx.now - s.temp.at < 2 * HOUR ? s.temp : null };
};
const from = (ctx, v) => "As of " + (dayIn(ctx.state.at, v.zone) === v.today ? "" : weekday(dayIn(ctx.state.at, v.zone)) + " ") + clock(ctx.state.at, v.zone);
const cap = s => s.slice(0, 1).toUpperCase() + s.slice(1);

const link = (...kids) => Link(APP, VStack({ align: "leading", spacing: 0, ...LEFT }, kids));
/** The Dashboard's headline: the whole of it, however long the Editor made it (70 letters at most). */
const headline = (v, font, lines) => link(t(v.head, font, "regular", { design: "serif", lineLimit: lines, lineGap: 0, minScale: 0.8, accentable: true, ...LEFT }));
/** Weather now: the temperature, where, the sky, and at the end what comes next. */
const weather = (ctx, v) => { const w = v.temp, last = v.old ? from(ctx, v) : w && w.next, dry = v.line && !v.wet && !last;      // dry hours give way to what comes next
  return HStack({ spacing: 10, maxWidth: "infinity", height: 34 }, w ? t(w.text, 28, "regular", { fixedSize: true, contentTransition: "numericText" }) : null,
    VStack({ align: "leading", spacing: 1, ...LEFT }, t(w ? w.where + (w.sky && dry ? ", " + w.sky : "") : ctx.state.place || "Bluebird", 13, "semibold", { minScale: 0.85, ...LEFT }),
      dry ? gray(v.line, 13, { minScale: 0.85, ...LEFT }) : w && w.sky ? gray(cap(w.sky), 13, { minScale: 0.85, ...LEFT }) : null),
    last ? t(last, 13, "semibold", { color: v.old ? RUST : BLUE, fixedSize: true }) : null); };
const alarm = (i, font = 15) => HStack({ spacing: 6, maxWidth: "infinity" }, Icon("warning", { font, style: "fill", color: RED, label: "Official warning" }), t(i.title, font, "semibold", { color: RED, minScale: 0.75, ...LEFT }));
/** The next 2 hours, one bar a step, under its own sentence. Dry hours are a line beside the temperature instead. */
const strip = (v, ctx, h) => { const m = ctx.state.minutes;
  return VStack({ spacing: 4, ...LEFT }, HStack({ align: "bottom", spacing: 2, height: h, maxWidth: "infinity", label: "Chance of rain or snow, next 2 hours" }, v.bars.map(x => RoundedRectangle({ radius: 2, fill: x.p >= WET ? BLUE : TRACK, height: Math.max(4, x.p / 100 * h), maxWidth: "infinity" }))),
    HStack({ maxWidth: "infinity" }, gray("Now", 13, LEFT), gray(clock(m.at + v.bars[v.bars.length - 1].m * 60000, v.zone), 13, { fixedSize: true }))); };
const soon = (v, ctx, h) => !v.wet ? null : VStack({ align: "leading", spacing: 6, ...LEFT }, t(v.line, 13, "semibold", { lineLimit: 2, minScale: 0.85, ...LEFT }), strip(v, ctx, h));
/** The Dashboard's highlights, with its colored edges. */
const tall = text => 17 * Math.min(4, Math.ceil(text.length / 42)) + 2;
const point = (text, n) => HStack({ spacing: 10, maxWidth: "infinity", height: tall(text) }, Capsule({ fill: n ? BLUE : RUST, width: 3, maxHeight: "infinity" }), t(text, 13, "regular", { lineLimit: 4, lineGap: 1, minScale: 0.85, ...LEFT }));
const mark = (i, font, o = {}) => i.pct ? t(i.pct, font, "regular", { fixedSize: true, contentTransition: "numericText", ...o }) : Icon(i.warn ? "warning" : "eye", { font: 17, style: "fill", color: i.warn ? RED : BLUE, label: i.warn ? "Official warning" : "On watch", ...o });
const row = (i, h) => HStack({ spacing: 12, height: h, maxWidth: "infinity" }, VStack({ align: "leading", spacing: 2, ...LEFT }, t(i.pct ? i.brief : i.title, 15, "semibold", { minScale: 0.8, ...LEFT }), gray(i.where + ", " + i.when, 13, { minScale: 0.85, ...LEFT })), mark(i, 20));
const watching = (v, h) => VStack({ spacing: 0, ...FULL }, v.items.length ? List({ id: "watch", spacing: 0 }, Header({ height: 30 }, t("On watch", 20, "regular", { design: "serif", ...LEFT })), v.items.map(i => row(i, h))) : gray("Nothing on watch", 15, LEFT));

widget = {
  layout: 2,
  initialState: { at: 0, known: false, tz: "", place: "", read: null, items: [], temp: null, minutes: null },
  refreshMinutes: 60,
  async load(ctx) {
    const d = storage.get("data", null), ms = v => { const n = Date.parse(str(v)); return isNaN(n) ? 0 : n; };
    ctx.state.at = d ? ms(d.at) : 0;
    ctx.state.known = !!(d && str(d.numbersAt));      // no record today: say so, never "Nothing on watch"
    ctx.state.tz = d ? str(d.tz) : "";
    ctx.state.place = d ? str(d.place) : "";
    ctx.state.items = list(d && d.items).filter(i => i && str(i.title) && str(i.last)).slice(0, 4).map(i => ({ quiet: i.kind === "quiet", warn: i.kind === "warning", title: str(i.title), where: str(i.where), when: str(i.when), last: str(i.last),
      pct: str(i.pct), word: str(i.word), brief: str(i.brief), note: str(i.note), days: list(i.days).filter(x => x && str(x.day) && num(x.p) !== null).slice(0, 7).map(x => ({ day: str(x.day), p: num(x.p) })) }));
    const w = d && d.temp, m = d && d.minutes, r = d && d.read;
    ctx.state.read = r && str(r.headline) && ms(r.at) ? { at: ms(r.at), headline: str(r.headline), tone: str(r.tone), points: list(r.points).map(str).filter(Boolean).slice(0, 3) } : null;
    ctx.state.temp = w && str(w.text) && ms(w.at) ? { text: str(w.text), at: ms(w.at), where: str(w.where), sky: str(w.sky), next: str(w.next) } : null;
    ctx.state.minutes = m && str(m.line) && ms(m.at) ? { at: ms(m.at), where: str(m.where), line: str(m.line), bars: list(m.bars).filter(b => b && typeof b.m === "number" && num(b.p) !== null).slice(0, 24).map(b => ({ m: b.m, p: num(b.p) })) } : null;
  },
  // The strip moves on each quarter hour; the day turns at midnight; old numbers say so.
  timeline(ctx) {
    const next = Math.ceil((ctx.now + 1000) / 900000) * 900000, out = Array.from({ length: 8 }, (_, i) => ({ at: next + i * 900000, state: {} })), d = new Date(ctx.now);
    const midnight = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1).getTime() + 1000, end = out[7].at;
    if (midnight > end) out.push({ at: midnight, state: {} });
    if (ctx.state.at + 24 * HOUR > Math.max(end, midnight)) out.push({ at: ctx.state.at + 24 * HOUR, state: {} });
    return out;
  },
  relevantNow(ctx) { return view(ctx).wet; },
  extraWide: ctx => widget.render(ctx),
  render(ctx) {
    const f = ctx.family, v = view(ctx), small = f === "small", medium = f === "medium", H = ctx.height, had = ctx.state.at > 0 && ctx.state.known, w = v.temp;
    if (!v.head) return VStack(root, Icon("bird", { font: small || medium ? 48 : 120, style: "duotone", color: BLUE, fill: BLUE, label: "Bluebird" }), Spacer(),
      t(had ? (small ? "All quiet" : "Nothing on watch") : small ? "No numbers" : "No numbers yet", small ? 20 : 28, "regular", { design: "serif", ...LEFT, minScale: 0.85 }),
      gray(v.old ? from(ctx, v) : had ? (w ? w.text + (small ? "" : " in " + w.where) : "Quiet for now") : "Within the hour", 15, { ...LEFT, minScale: 0.85, padding: { top: 8 } }));
    if (small || medium) {                       // page 1 is the Dashboard's top, the next pages what is on watch
      const h = H - 64, page = (...kids) => VStack({ align: "leading", spacing: 0, height: h, ...LEFT }, kids), first = v.items.find(i => i !== v.warn) || v.items[0], pages = [];
      const one = i => page(mark(i, 28), t(i.pct ? i.brief : i.title, 15, "semibold", { lineLimit: i.pct ? 1 : 2, lineGap: 0, minScale: 0.8, ...LEFT, padding: { top: 4 } }), gray(i.where, 13, { minScale: 0.85, ...LEFT, padding: { top: 4 } }), gray(i.when, 13, { minScale: 0.85, ...LEFT }));
      const foot = v.wet ? strip(v, ctx, 22) : first ? HStack({ spacing: 8, maxWidth: "infinity", height: 22 }, mark(first, 20), gray((first.pct ? first.brief : first.title) + ", " + first.when, 13, { minScale: 0.8, ...LEFT })) : null;
      if (v.warn && small) pages.push(one(v.warn));
      pages.push(small ? page(headline(v, 17, 5)) : page(v.warn && !v.wet ? alarm(v.warn, 13) : null, headline(v, 20, v.wet || v.warn ? 2 : 3), Spacer({ minLength: 0 }), foot));
      if (small && v.wet) pages.push(page(gray("Next 2 hours", 13, LEFT), Spacer({ minLength: 0 }), strip(v, ctx, 48)));
      if (small) pages.push(...v.items.filter(i => i !== v.warn).map(one));
      else for (let i = 0; i < v.items.length; i += 2) pages.push(page(row(v.items[i], h / 2), v.items[i + 1] ? row(v.items[i + 1], h / 2) : null));
      return VStack({ ...root, padding: { horizontal: 4, bottom: 4 } }, List({ id: "pages", spacing: 0 }, Header({ height: 28 }, t(v.old ? (small ? from(ctx, v).slice(6) : from(ctx, v)) : w ? w.text + (small ? " now" : " in " + w.where + (w.sky ? ", " + w.sky : "")) : "Today", 13, "semibold", { color: v.old ? RUST : INK, minScale: 0.7, ...LEFT })), pages));
    }
    const gap = n => Spacer({ minLength: n, height: n }), warn = v.warn ? [alarm(v.warn), gap(6)] : [], next = soon(v, ctx, f === "large" ? 24 : 40), said = v.points.slice(0, v.wet || v.warn ? 1 : 2), talk = said.map(point);
    const used = 200 + said.reduce((sum, x) => sum + tall(x) + 12, 0) + (v.warn ? 24 : 0) + (v.wet ? 116 : 0), pitch = Math.max(41, Math.min(52, Math.floor((H - 40 - used) / 4)));
    if (f === "extraWide") return HStack({ ...root, align: "top", spacing: 32 }, VStack({ align: "leading", spacing: 0, ...FULL }, weather(ctx, v), gap(12), warn, headline(v, 28, 4), next ? [gap(12), next] : null, gap(12), v.wet ? null : talk[0], Spacer({ minLength: 0 })), watching(v, 52));
    if (f === "large") return VStack(root, weather(ctx, v), gap(8), warn, headline(v, 20, v.wet ? 2 : 3), next ? [gap(8), next] : null, gap(8), watching(v, 45));
    return VStack(root, weather(ctx, v), gap(12), warn, headline(v, 28, 3), next ? [gap(10), next] : null, talk.length ? [gap(14), VStack({ align: "leading", spacing: 10, ...LEFT }, talk)] : null, gap(8), watching(v, pitch));
  },
};
