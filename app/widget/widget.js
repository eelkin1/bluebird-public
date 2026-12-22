// Bluebird's Home Screen widget (step 4 V3). It works nothing out: bb/widgetfeed.py writes every number and phrase in data.json, the same
// ones the app shows, and the hourly run publishes that file. This file only chooses what fits in each size and drops what has passed.
const FULL = { maxWidth: "infinity", maxHeight: "infinity" }, LEFT = { textAlign: "leading", maxWidth: "infinity", frameAlign: "leading" };
const APP = "https://claude.ai/artifact/EXAMPLE6dc347516b06657";
const GROUND = { light: "#FFFFFF", dark: "#111418" }, INK = { light: "#111418", dark: "#F4F6F8" }, GRAY = { light: "#111418B3", dark: "#F4F6F8B3" };
const BLUE = { light: "#1F5FBF", dark: "#7DB0FF" }, TRACK = { color: INK, opacity: 0.16 }, WARN = { light: "#B54708", dark: "#FFB26B" };
const HOUR = 3600000, OLD = 3 * HOUR, WET = 10;      // OLD: two hourly runs missed. WET: from here the 2 hours are worth a chart (as in the app)
const t = (s, font, weight, o = {}) => Text(String(s), { font, weight, color: INK, lineLimit: 1, ...o });
const gray = (s, font = 13, o = {}) => t(s, font, "regular", { color: GRAY, ...o });
const root = { containerBackground: { linear: [GROUND, GROUND] }, tint: BLUE, color: INK, lineGap: 3, padding: 4, align: "leading", spacing: 0, ...FULL };

const FORMATS = new Map(), formatOf = (locale, options) => { const key = locale + JSON.stringify(options); if (!FORMATS.has(key)) FORMATS.set(key, new Intl.DateTimeFormat(locale, options)); return FORMATS.get(key); };
const dayIn = (ms, zone) => { const p = {}; for (const x of formatOf("en-US", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(new Date(ms))) p[x.type] = x.value; return p.year + "-" + p.month + "-" + p.day; };
const weekday = day => formatOf("en-US", { weekday: "short", timeZone: "UTC" }).format(new Date(day + "T12:00:00Z"));
const clock = (ms, zone) => formatOf("en-US", { hour: "numeric", minute: "2-digit", timeZone: zone }).format(new Date(ms)).toLowerCase();
const str = v => (typeof v === "string" ? v.trim() : ""), num = v => (typeof v === "number" && isFinite(v) ? Math.min(100, Math.max(0, v)) : null), list = v => (Array.isArray(v) ? v : []);

/** What is still true at ctx.now: items whose last day has not passed, the part of the 2 hours still ahead. */
const view = ctx => {
  const s = ctx.state, zone = s.tz || ctx.timeZone, today = dayIn(ctx.now, zone);
  const items = s.items.filter(i => i.last >= today).map(i => ({ ...i, days: i.days.filter(d => d.day >= today) }));
  const m = s.minutes, bars = m ? m.bars.filter(b => m.at + b.m * 60000 > ctx.now) : [];
  return { zone, today, items, top: items[0], rest: items.slice(1), bars: bars.length > 3 ? bars : [], wet: bars.length > 3 && bars.some(b => b.p >= WET), line: bars.length > 3 ? m.line : "",
    old: s.at > 0 && ctx.now - s.at >= OLD, temp: s.temp && ctx.now - s.temp.at < 2 * HOUR ? s.temp : null };
};
/** The chance on each day: a bar grows out of a dot, the days of the answer in blue. */
const week = (item, h, z = 13) => HStack({ spacing: 0, maxWidth: "infinity", label: "Chance by day" }, item.days.slice(0, 7).map((d, i) => VStack({ spacing: 4, maxWidth: "infinity" },
  ZStack({ align: "bottom", frameAlign: "bottom", width: 12, height: h }, Capsule({ fill: d.p > 0 ? BLUE : TRACK, width: 12, height: Math.max(12, d.p / 100 * h) })), gray(weekday(d.day).slice(0, h > 80 ? 3 : 2), z, { fixedSize: true }))));
/** The next 2 hours, one bar a step, under its own sentence. */
const strip = (v, ctx, h) => { const m = ctx.state.minutes;
  return VStack({ spacing: 4, ...LEFT }, HStack({ align: "bottom", spacing: 2, height: h, maxWidth: "infinity", label: "Chance of rain or snow, next 2 hours" }, v.bars.map(x => RoundedRectangle({ radius: 2, fill: x.p >= WET ? BLUE : TRACK, height: Math.max(4, x.p / 100 * h), maxWidth: "infinity" }))),
    HStack({ maxWidth: "infinity" }, gray(m.where || "Now", 13, { minScale: 0.7, ...LEFT }), gray(clock(m.at + v.bars[v.bars.length - 1].m * 60000, v.zone), 13, { fixedSize: true }))); };
const hours = (v, ctx, h, lines) => VStack({ align: "leading", spacing: 6, ...LEFT }, lines ? t(v.line, 13, "semibold", { lineLimit: lines, minScale: 0.85, ...LEFT }) : gray("Next 2 hours", 13, LEFT), strip(v, ctx, h));
const chart = (i, h, of) => VStack({ align: "leading", spacing: 8, ...LEFT }, gray(of ? of + " by day" : "Chance each day", 13, LEFT), week(i, h));     // h + 44 tall

const link = (...kids) => Link(APP, VStack({ align: "leading", spacing: 0, ...LEFT }, kids));
const from = (ctx, v) => (dayIn(ctx.state.at, v.zone) === v.today ? "" : weekday(dayIn(ctx.state.at, v.zone)) + " ") + clock(ctx.state.at, v.zone);
/** Most items have a chance. An official warning or outlook has none: a sign stands in its place and its name takes 2 lines. */
const sign = (i, font, o = {}) => Icon(i.warn ? "warning" : "eye", { font, style: "fill", color: i.warn ? WARN : BLUE, label: i.warn ? "Official warning" : "On watch", accentable: true, ...o });
const name = (i, font, o = {}) => t(i.title, font, "semibold", { lineLimit: 2, lineGap: 0, minScale: 0.85, ...LEFT, ...o });
const mark = (i, font) => t(i.pct, font, "bold", { contentTransition: "numericText", accentable: true, fixedSize: true });
const when = (ctx, v, i) => i.when + (v.old ? "\nas of " + from(ctx, v) : "");      // two hourly runs missed: the time of the numbers
/** Where, the chance, of what, when. The narrow one stands beside another block (122 tall), the full one alone (130 tall, 26 more with a note). */
const narrow = (ctx, v, i) => !i.pct ? link(gray(i.where, 15, { minScale: 0.85, ...LEFT }), v.old ? null : sign(i, 28, { padding: { top: 2, bottom: 2 } }), name(i, 15), gray(i.when, 13, { ...LEFT, padding: { top: 8 } }), v.old ? gray("as of " + from(ctx, v), 13, LEFT) : null) : link(gray(i.where, 15, { minScale: 0.85, ...LEFT }), mark(i, 34), t(i.brief, 15, "semibold", { minScale: 0.85, ...LEFT, padding: { top: 2 } }), gray(when(ctx, v, i), 13, { lineLimit: 2, lineGap: 0, ...LEFT, padding: { top: 8 } }));
const full = (ctx, v, i, note) => !i.pct ? link(gray(i.where, 15, LEFT), sign(i, 28, { padding: { top: 8, bottom: 4 } }), name(i, 20), gray(when(ctx, v, i).replace("\n", ", "), 15, { ...LEFT, padding: { top: 8 } })) : link(gray(i.where, 15, LEFT), mark(i, 48), t(i.title, 20, "semibold", { minScale: 0.85, ...LEFT, padding: { top: 2 } }), gray(when(ctx, v, i).replace("\n", ", "), 15, { ...LEFT, padding: { top: 8 } }), note ? gray(i.note, 15, { ...LEFT, padding: { top: 8 } }) : null);
const short = i => (i.days.length && i.when.includes(" to ") ? weekday(i.days[0].day) + " to " : "") + weekday(i.last);      // "Mon", "Fri to Sun": within the week the day alone is enough
const slim = (i, h, v) => { const here = i.where === v.top.where; return VStack({ align: "leading", spacing: 4, height: h, ...LEFT }, HStack({ spacing: 6, ...LEFT }, i.pct ? t(i.pct, 13, "semibold", { fixedSize: true }) : null, i.pct ? gray(here ? i.when : i.where, 13, { minScale: 0.85, ...LEFT }) : t(i.brief, 13, "semibold", { minScale: 0.85, ...LEFT })),
  gray(!i.pct ? (here ? i.when : i.where + ", " + short(i)) : here ? (i.brief === v.top.brief ? "Same again" : i.brief) : i.brief + ", " + short(i), 13, { minScale: 0.85, ...LEFT })); };
const row = (i, h, v, bars) => HStack({ spacing: 12, height: h, maxWidth: "infinity" },
  VStack({ align: "leading", spacing: 4, ...LEFT }, t(i.brief, 13, "semibold", { minScale: 0.85, ...LEFT }), gray(i.where === v.top.where ? i.when : i.where + ", " + i.when, 13, { minScale: 0.85, ...LEFT })),
  bars && i.days.length > 1 ? HStack({ align: "bottom", spacing: 3, width: 60, height: 28, label: "Chance by day" }, i.days.map(d => Capsule({ fill: d.p > 0 ? BLUE : TRACK, width: 6, height: Math.max(6, d.p / 100 * 28) }))) : null,
  i.pct ? t(i.pct, 13, "semibold", { width: 40, frameAlign: "trailing", textAlign: "trailing" }) : sign(i, 17, { width: 40, frameAlign: "trailing" }));

widget = {
  layout: 2,
  initialState: { at: 0, known: false, tz: "", items: [], temp: null, minutes: null },
  refreshMinutes: 60,
  async load(ctx) {
    const d = storage.get("data", null), ms = v => { const n = Date.parse(str(v)); return isNaN(n) ? 0 : n; };
    ctx.state.at = d ? ms(d.at) : 0;
    ctx.state.known = !!(d && str(d.numbersAt));      // no record today: say so, never "Nothing on watch"
    ctx.state.tz = d ? str(d.tz) : "";
    ctx.state.items = list(d && d.items).filter(i => i && str(i.title) && str(i.last)).slice(0, 4).map(i => ({ quiet: i.kind === "quiet", warn: i.kind === "warning", title: str(i.title), where: str(i.where), when: str(i.when), last: str(i.last),
      pct: str(i.pct), word: str(i.word), brief: str(i.brief), note: str(i.note), days: list(i.days).filter(x => x && str(x.day) && num(x.p) !== null).slice(0, 7).map(x => ({ day: str(x.day), p: num(x.p) })) }));
    const w = d && d.temp, m = d && d.minutes;
    ctx.state.temp = w && str(w.text) && ms(w.at) ? { text: str(w.text), at: ms(w.at), where: str(w.where) } : null;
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
    const f = ctx.family, v = view(ctx), i = v.top, small = f === "small", medium = f === "medium", xl = f === "extraLarge", wide = f === "extraWide", H = ctx.height, had = ctx.state.at > 0 && ctx.state.known;
    const warm = v.temp ? v.temp.text + " in " + v.temp.where : "", gap = Spacer({ minLength: 0 }), col = (...kids) => VStack({ align: "leading", spacing: 0, ...FULL }, kids);
    if (!i) return VStack(root, Icon("bird", { font: small || medium ? 48 : 120, style: "duotone", color: BLUE, fill: BLUE, label: "Bluebird" }), Spacer(),
      t(had ? (small ? "All quiet" : "Nothing on watch") : small ? "No numbers" : "No numbers yet", small ? 20 : 28, "semibold", { ...LEFT, minScale: 0.85 }),
      gray(v.old ? "As of " + from(ctx, v) : had ? (small && v.temp ? v.temp.text : warm || "Quiet for now") : "Within the hour", 15, { ...LEFT, minScale: 0.85, padding: { top: 8 } }));
    if (small) {                                 // one answer a page; when rain or snow is near, the 2 hours come first
      const h = H - 66, page = x => !x.pct ? VStack({ align: "leading", spacing: 4, height: h, ...LEFT }, sign(x, 17), name(x, 15), gray(x.where + "\n" + x.when, 13, { lineLimit: 2, lineGap: 0, minScale: 0.85, ...LEFT })) : VStack({ align: "leading", spacing: 6, height: h, ...LEFT }, mark(x, 28), t(x.brief, 15, "semibold", { minScale: 0.85, ...LEFT }), gray(x.where + "\n" + x.when, 13, { lineLimit: 2, lineGap: 0, minScale: 0.85, ...LEFT }));
      const two = v.wet ? VStack({ height: h, ...LEFT }, hours(v, ctx, 50, 0)) : null;      // an official warning stays ahead of it
      return VStack({ ...root, padding: { horizontal: 4, bottom: 4 } }, List({ id: "watch", spacing: 0 }, Header({ height: 30 }, t(v.old ? from(ctx, v) : v.temp ? v.temp.text + " now" : "On watch", 15, "semibold", { minScale: 0.7, ...LEFT })),
        (i.warn ? [page(i), two] : [two, page(i)]).concat(v.rest.map(page))));
    }
    const days = i.days.length > 1, next = days ? null : v.rest.find(x => x.days.length > 1), rest = (h, bars, top = 0) => VStack({ spacing: 0, ...FULL, padding: { top } }, List({ id: "rest", spacing: 0 }, Header({ height: 32 }, t(medium ? "Also" : "Also on watch", medium ? 13 : 15, "semibold", LEFT)), v.rest.map(x => medium ? slim(x, h, v) : row(x, h, v, bars))));
    const left = VStack({ align: "leading", spacing: 0, width: 136 }, narrow(ctx, v, i));
    if (medium) return HStack({ ...root, spacing: 20, align: "top" }, left, v.wet ? hours(v, ctx, 42, 3) : v.rest.length ? VStack({ ...FULL, margin: { top: -4 } }, rest(47)) : days ? chart(i, 76) : Spacer({ minLength: 0 }));
    const temp = v.temp ? gray(warm + " at " + clock(v.temp.at, v.zone), 13, { minScale: 0.85, ...LEFT }) : null, dry = v.line && !v.wet ? gray(v.line, 13, { minScale: 0.85, ...LEFT }) : null;
    const foot = !dry && !temp ? null : VStack({ align: "leading", spacing: 8, ...LEFT, padding: { top: 16 } }, dry, temp), footH = !dry && !temp ? 0 : 8 + (dry ? 24 : 0) + (temp ? 24 : 0);
    if (f === "large" && v.rest.length) return VStack(root, HStack({ align: "top", spacing: 20, maxWidth: "infinity", height: 122 }, left, v.wet ? hours(v, ctx, 42, 3) : days || next ? chart(next || i, 76, next && next.brief) : Spacer({ minLength: 0 })), rest(51, false, 8));
    const note = !!i.note && !v.wet, head = 130 + (note ? 26 : 0), room = H - 40 - head - 60;                                  // 60: a chart's own words and the gap over it
    if (wide) return HStack({ ...root, align: "top", spacing: 32 }, col(full(ctx, v, i, note), v.wet ? VStack({ padding: { top: 16 } }, hours(v, ctx, 90, 2)) : [(days && v.rest.length) || next ? VStack({ padding: { top: 16 } }, chart(next || i, Math.max(24, room - footH), next && next.brief)) : null, gap, foot]),
      col(v.rest.length ? rest(56, true) : days ? chart(i, 200) : null));
    const rows = v.rest.length ? 46 + 48 * Math.min(v.rest.length, 3) : 0, soon = v.wet ? 108 : footH, tall = Math.min(240, room - rows - soon), plot = (days || next) && tall >= 48;      // shorter than 48 the bars all look alike
    return VStack(root, full(ctx, v, i, note), plot ? VStack({ padding: { top: 16 } }, chart(next || i, tall, next && next.brief)) : null, v.wet ? VStack({ padding: { top: 16 } }, hours(v, ctx, plot ? 32 : 80, 2)) : foot, rows ? rest(48, true, 8) : gap);
  },
};
