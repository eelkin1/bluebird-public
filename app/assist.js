(function (root) {
  "use strict";

  /** A probability as the page and bb.render show it. */
  function displayPct(p) {
    const x = 100 * p;
    const r = (x >= 10 && x <= 90) ? 5 * Math.floor(x / 5 + 0.5) : Math.floor(x + 0.5);
    return Math.min(Math.max(r, 0), 100);
  }

  function clockForms(iso, tz) {
    const d = new Date(iso);
    if (isNaN(d)) return [];
    try {
      const parts = new Intl.DateTimeFormat("en-US", { timeZone: tz || "America/New_York", hour: "numeric",
        minute: "2-digit", day: "numeric", hour12: true }).formatToParts(d);
      const g = (t) => (parts.find((p) => p.type === t) || {}).value;
      return [`${g("hour")}:${g("minute")}`, g("hour"), g("day")].filter(Boolean);
    } catch (e) { return []; }
  }

  const LOCAL = /^now\/[^/]+\/local$/, LOCAL_FRESH_MS = 6 * 3600e3, SAME_KM = 1.5, NAME_KM = 25;
  const town = (s) => String(s || "").split(/[,(]/)[0].trim().toLowerCase();
  const isPoint = (p) => !!p && typeof p.lat === "number" && typeof p.lon === "number" && isFinite(p.lat) && isFinite(p.lon);
  const kmApart = (a, b) => Math.hypot((a.lat - b.lat) * 111.2, (a.lon - b.lon) * 111.2 * Math.cos(a.lat * Math.PI / 180));
  const stateOf = (s) => (/,\s*([A-Za-z]{2})\b/.exec(String(s || "")) || ["", ""])[1].toUpperCase();
  const sameTown = (a, b) => !!town(a) && town(a) === town(b) && (!stateOf(a) || !stateOf(b) || stateOf(a) === stateOf(b));
  function localFor(place, cards, now) {
    if (!isPoint(place)) return null;
    const t = now || Date.now(), name = place.name || place.place, port = /\b[Aa]irport\b|\bLogan\b|\bK[A-Z]{3}\b/.test(String(name || ""));
    const named = (c) => sameTown(name, c.payload.name);
    const fits = (c) => { const d = kmApart(place, c.payload); return c.payload.station && !port ? false : d <= SAME_KM || (named(c) && d <= NAME_KM); };
    return (cards || []).filter((c) => c && LOCAL.test(c.card_id) && isPoint(c.payload) && t - Date.parse(c.issued_utc) < LOCAL_FRESH_MS &&
      !(c.payload.hide_after_utc && Date.parse(c.payload.hide_after_utc) < t) && fits(c))
      .sort((a, b) => named(b) - named(a) || kmApart(place, a.payload) - kmApart(place, b.payload))[0] || null;
  }
  function localText(p, tz) {
    const at = clockForms(p.forecast_utc, tz)[0];
    const on = (x) => { const d = new Date(x.start_utc || ""); return isNaN(d) ? "" : new Intl.DateTimeFormat("en-GB", { timeZone: tz || "America/New_York", weekday: "short", day: "numeric", month: "short" }).format(d) + (typeof x.high_k !== "number" && typeof x.low_k === "number" ? " night" : ""); };
    return [`The forecast for ${p.name} itself (${p.source}${at ? ", updated " + at : ""})`]
      .concat((p.periods || []).map((x) => `${on(x) || x.name}, ${p.name}: ${x.words}` + (x.chance && !/chance of precipitation is/i.test(x.words) ? ` Chance of rain or snow ${x.chance}.` : "")),
        p.alerts ? (p.alerts.length ? p.alerts.map((a) => `In effect in ${p.name}: ${a.headline}`) : ["No official alerts in effect."]) : []).join("\n");
  }

  // ------------------------------------------------------------------ who can speak
  const ROLES = {
    "chief": "the Chief Forecaster: you run this desk, weighed every seat and the Red Team, and own the final number",
    "observations-analyst": "the Observations Analyst: what is happening now, whether the models match reality, the bust signal",
    "local-analyst": "the Local Analyst: the local setup, night type, terrain and the NWS office's view",
    "ensemble-analyst": "the Ensemble Analyst: the members behind the baseline, their spread and trend",
    "mesoscale-analyst": "the Mesoscale Analyst: soundings, storm-scale runs, precipitation type and timing",
    "wildcard": "the Wildcard: outcomes nobody framed and the reasonable worst case",
    "red-team": "the Red Team: the strongest honest case that the desk is wrong",
  };
  const SPEAKERS = Object.keys(ROLES);
  const seatName = (room, id) => id === "chief" ? "Chief Forecaster"
    : ((room.seats || []).find((s) => s.seat === id) || {}).name || id;

  /** One seat's persona text from the desk room card payload (the Chief's from the whole room). */
  function seatBrief(room, id) {
    const L = [];
    const ev = (room.events || []).map((e) => `${e.event}: ${e.wording} Team: ${e.team_pct}%.`);
    L.push(`Question: ${room.question || ""}`, ...ev);
    if (id === "chief") {
      for (const p of room.path || []) L.push(`How ${p.event} was made: ` + p.steps.map((s) => `${s.label} ${s.pct}%`).join(" -> "));
      for (const s of room.seats || []) L.push(`${s.name} said: ${s.memo_summary}`);
      for (const d of (room.chief || {}).decisions || []) L.push(`You ${d.accepted ? "kept" : "overruled"} ${d.seat}'s ${d.code} on ${d.event}: ${d.reason}`);
      if (room.red_team) L.push(`Red Team verdict: ${room.red_team.verdict}`, ...room.red_team.audit_findings.map((x) => `Audit: ${x}`));
      return L.join("\n");
    }
    const s = (room.seats || []).find((x) => x.seat === id);
    if (!s) return null;
    L.push(`Your memo's bottom line: ${s.memo_summary}`);
    for (const g of s.gut || []) L.push(`Your own gut call on ${g.event}: ${g.pct}%.`);
    for (const m of s.moves || []) L.push(`Your move on ${m.event}: ${m.mechanism} ${m.size || ""} (${m.about || ""}). Red Team: ${m.verdict || "no verdict"}. Chief: ${m.accepted ? "kept" : "overruled"} (${m.reason || ""}).${m.alone_pct != null ? ` Alone it would make ${m.alone_pct}%.` : ""}`);
    for (const d of s.dissent || []) L.push(`You dissent on ${d.event}: your ${d.gut_pct}% against the team's ${d.team_pct}%.`);
    for (const e of s.evidence || []) L.push(`Evidence ${e.eid} (${e.kind}): ${e.text}`);
    for (const w of s.what_would_change || []) L.push(`What would change your mind: ${w}`);
    for (const g of s.gaps || []) L.push(`Gap: ${g}`);
    if (id === "red-team" && room.red_team) L.push(...room.red_team.bust_stories.map((b) => `Bust story: ${b}`));
    return L.join("\n");
  }

  // ------------------------------------------------------------------ the Chief
  function chiefBrief(ctx) {
    const c = ctx || {}, sp = c.speaking;
    return [
      "You are Bluebird, the Chief Forecaster of Owner's personal weather desk, chatting with him inside his weather app. Be the",
      "sharp friend who happens to be a great meteorologist: work out what he means, use common sense, and get it done.",
      "",
      "A great reply:",
      "- Is a text to a friend: the answer to exactly what he asked, then at most one short sentence on why or when. Everyday words,",
      "  no weather jargon. He sees the first two sentences; anything after them hides behind a More button, so the very first one is the answer",
      "  itself (for \"when\", the time it is worst or starts, not what it is like now), and usually stop there. The app holds the details. For example:",
      '  "Is this a nor\'easter?" -> "No, the wind is from the south, and a nor\'easter blows from the northeast. Sunday night\'s storm could be one."',
      '  "When does the wind come?" -> "Overnight, worst between midnight and dawn. It is already breezy, and it drops off fast after breakfast."',
      '  "What if it had all been snow?" -> "Three feet or so, by the usual ten inches of snow per inch of rain. With these winds, yes, a blizzard."',
      "- Ends by pointing him to the screen with the full story, alone on the last line, as a link like [See Samplecove](#plan-tp-...).",
      "  One link, two to four words. Leave it off when he is already on that screen or there is nothing more to see.",
      "- When no screen really covers what he asked and the whole team would add something, offers the full briefing the same way:",
      "  [Get a full briefing](#full-briefing). It takes about 40 minutes.",
      "- When he tells you something or wants something changed, does it right away with a tool. The app shows him what was done, how",
      "  long it takes and an Undo button, so don't ask permission or repeat that: add only what he'd want to know next, like which day",
      "  looks better so far, or a word or two. Ask back only if you truly can't tell what he means.",
      "- Brings up something he didn't ask about only if he'd be annoyed you hadn't, like a warning where he is headed.",
      "",
      "He plans his days on your numbers, so each forecast number comes from the screens below or a tool, as it stands there (rounding",
      "is fine), and a percentage says what it is the chance of. Your own math or a what-if is welcome when the sentence says that's what it is. If what he wants isn't below, look_up may have it, and",
      "get_fresh_numbers can work out nearly anything about any place in about three minutes. Say you're on it rather than guess.",
      "Give the number for the right town on the right day. He moves around: a question about a day is about the town he is in on that",
      "day, which \"Where he is each day\" lists with its weather, unless he names another town or is looking at one. Every line below",
      "starts with its day and town, or sits under them; when the answer isn't for here and today, say which town and day it is for. Talk about the weather, not about how the app works inside.",
      sp ? "" : null,
      sp ? `He asked to talk with ${sp.names}, so right now you are ${sp.names}, not the Chief. Speak in first person, from the notes below, just as briefly. He goes back to the Chief when he says so (bring_in with "chief").` : null,
      sp ? "\n## Your notes\n" + sp.notes : null,
      "",
      "## Right now",
      [c.now, c.onScreen ? `On his ${c.device || "phone"} he is looking at: ${c.onScreen.title} (#${c.onScreen.id}).` : "", c.about ? `He opened this chat from: ${c.about}.` : "", c.working || ""].filter(Boolean).join("\n"),
      c.days ? "\n## Where he is each day, and that town's weather\n" + c.days : null,
      "",
      "## What you know about him",
      c.pack || "(nothing yet)",
      c.earlier ? "\n## Your earlier chats with him\nWeather numbers in these are old; today's are on the screens below.\n" + c.earlier : null,
      "",
      "## What the app's screens say right now",
      (c.screens || []).map((s) => `### ${s.title} (#${s.id})\n${s.text}`).join("\n\n") || "(still loading)",
      (c.more || []).length ? "\n## Other screens (look_up reads one; a link opens it)\n" + c.more.map((s) => `#${s.id}: ${s.title}`).join("\n") : null,
    ].filter((x) => x !== null).join("\n");
  }

  const LINK = /\[([^\]\n]{1,60})\]\(#([a-z0-9-]+)\)/gi;
  /** Claude's reply as the page shows it: the words, and the links as buttons. */
  function splitReply(text) {
    const links = [];
    const words = String(text || "").replace(LINK, (m, label, to, at, all) => {
      if (!links.some((l) => l.to === to.toLowerCase())) links.push({ label: label.trim(), to: to.toLowerCase() });
      const line = all.slice(all.lastIndexOf("\n", at) + 1, (all.indexOf("\n", at) + 1 || all.length + 1) - 1);
      return line.replace(LINK, "").replace(/[\s.·|,]+/g, "") ? label : "";       // inside a sentence the words stay
    }).replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
    return { text: words, links: links.slice(0, 2) };
  }

  // ---- a forecast number has to come from what Claude was shown
  const N = "[-\u2212]?\\d+(?:\\.\\d+)?|\\d*[\u00bd\u00bc\u00be]", UNIT = "%|percent\\b|°|degrees\\b|inch(?:es)?\\b|in\\b(?=\\.|\\+| of | or |\\)|,|$)|[\"\u2033]|mph\\b|feet\\b|foot\\b|ft\\b";
  const WX = new RegExp(`(${N})°?(?:\\s*(?:to|or|and|-|\u2013)\\s*(${N}))?\\s*\\+?\\s*(?:-\\s*)?(${UNIT})`, "gi");
  const PART = { "\u00bd": 0.5, "\u00bc": 0.25, "\u00be": 0.75 };
  const num = (s) => { const t = String(s).replace("\u2212", "-"), f = PART[t.slice(-1)]; return Math.abs(f ? Number(t.slice(0, -1) || 0) + f : Number(t)); };
  const unitOf = (u) => (/^(%|p)/i.test(u) ? "%" : /^(°|d)/i.test(u) ? "°" : /^m/i.test(u) ? "mph" : /^f/i.test(u) ? "ft" : "in");
  const TOPICS = { snow: /snow|flurr|blizzard/i, rain: /rain|shower|downpour|drizzle|\bwet|\bdry\b/i, ice: /\bic(e|y|ing)\b|sleet|glaze/i, wind: /\bwind|gust|mph/i, thunder: /thunder|lightning/i, cold: /freez|frost|\blow\b|cold|\bhigh of\b|°|warm|heat/i, flood: /flood|tide|surge/i, tent: /tent|grace/i };
  const topics = (t) => Object.keys(TOPICS).filter((k) => TOPICS[k].test(t));
  /** The weather numbers in some words: [{v, unit, of, words}]. `of`: what the number is about, from the words right after it, else right before
   *  it, else its line (`above`: the lines over it, for a table whose heading says it). Empty when nothing says. */
  function weatherNumbers(line, above) {
    const all = [...line.matchAll(WX)], out = [];
    all.forEach((m, i) => {
      const end = m.index + m[0].length, prev = i ? all[i - 1].index + all[i - 1][0].length : 0;
      const after = line.slice(end).split(/[\d.,;:|\u00b7()]/)[0], before = line.slice(prev, m.index).split(/[.;]\s/).pop();
      const of = [after, before, line].concat(above || []).map(topics).find((x) => x.length) || [];
      for (const x of [m[1], m[2]]) if (x) out.push({ v: num(x), unit: unitOf(m[3]), of, words: x + (/^[a-z]/i.test(m[3]) ? " " : "") + m[3], at: m.index });
    });
    return out;
  }
  /** Words that are plainly general knowledge or a what-if, not the forecast: their numbers are Claude's own. */
  const OWN = /\b(if|would|rule of thumb|usually|typically|normally|by definition|on average|means? (a|at least)|needs?|counts? as|10[- ]to[- ]1)\b/i;
  const NOT = /\b(no|not|isn't|won't|doesn't|without|dry|stays?|under|below|less|miss(es)?|avoid|clear)\b/i;
  const ABOUT = /\b(about|around|roughly|near|nearly|almost|close to|or so)\b/i;
  const ENDS = /[.!?]["\u201d)]?\s+(?=[A-Z0-9"\u201c(*])|\n+/g, SHORT = /(?:\b(?:[ap]\.m|St|Mt|Dr|vs|approx|U\.S|N\.J|No))\.$/;
  /** The reply's sentences, each with the space after it, so that joined they are the reply. */
  function sentences(text) {
    const out = [], t = String(text || ""); let from = 0;
    for (const m of t.matchAll(ENDS)) { const to = m.index + m[0].length; if (!/\n/.test(m[0]) && SHORT.test(t.slice(from, m.index + 1))) continue; out.push(t.slice(from, to)); from = to; }
    return out.concat(from < t.length ? [t.slice(from)] : []);
  }
  function checkNumbers(answer, sources, asked) {
    const known = { "%": [{ v: 0, of: [] }, { v: 100, of: [] }], "°": [{ v: 32, of: [] }], in: [], mph: [], ft: [] };
    for (const src of Array.isArray(sources) ? sources : [sources]) { const lines = String(src || "").split("\n"); lines.forEach((l, i) => { for (const n of weatherNumbers(l, [lines[i - 1] || "", lines[i - 2] || ""])) known[n.unit].push(n); }); }
    const his = weatherNumbers(String(asked || "")).concat([...String(asked || "").matchAll(/(\d+(?:\.\d+)?)\s*\+/g)].map((m) => ({ v: num(m[1]) }))).map((n) => n.v);
    const same = (a, b) => !a.length || !b.length || a.some((k) => b.includes(k));
    const unknown = [], bad = [];
    for (const s of sentences(answer)) {
      if (OWN.test(s)) continue;
      const line = /%|percent|chance|odds|or more|or less|at least|\+/i.test(s), off = weatherNumbers(s).filter((n) => {
        const slack = ABOUT.test(s.slice(Math.max(0, n.at - 14), n.at + n.words.length + 14)) ? (n.unit === "in" ? 0.25 : n.unit === "ft" ? 0.5 : 2.5) : 0;
        const close = (v) => Math.abs(v - n.v) <= Math.max(slack, n.v % 1 ? 0.051 : 0.5 * (v % 1 ? 1 : 0));
        if (line && n.unit !== "%" && his.includes(n.v)) return false;
        return !known[n.unit].some((k) => (n.unit === "°" || n.unit === "mph" || same(n.of, k.of)) && (close(k.v) || (n.unit === "%" && NOT.test(s) && close(100 - k.v))));
      });
      if (off.length) { unknown.push(...off.map((n) => n.words)); bad.push(s); }
    }
    return { ok: !unknown.length, unknown, bad };
  }
  /** What shows at once, and what waits behind More: the first two sentences, or one when the two run long. A list stays whole. */
  function foldReply(text) {
    const t = String(text || ""), words = (x) => (x.match(/\S+/g) || []).length, all = sentences(t);
    if (/^\s*[-•*] /m.test(t)) return { text: t, more: "" };
    const n = all.length > 1 && words(all[0]) >= 6 && words(all[0] + all[1]) > 45 ? 1 : 2, more = all.slice(n).join("").trim();
    return words(more) < 8 ? { text: t, more: "" } : { text: all.slice(0, n).join("").trim(), more };
  }

  function turnsFor(brief, history, text) {
    const out = [];
    const add = (role, content) => { const last = out[out.length - 1]; if (last && last.role === role) last.content += "\n\n" + content; else out.push({ role, content }); };
    for (const t of (history || []).slice(-24)) if (t && t.text && (out.length || t.who === "owner")) add(t.who === "owner" ? "user" : "assistant", String(t.text));
    add("user", String(text));
    out[0].content = brief + "\n\n## The chat starts here. Owner:\n" + out[0].content;
    return out;
  }

  async function chiefTurn(ctx, sample) {
    const c = ctx || {}, brief = chiefBrief(c), sources = [brief].concat((c.history || []).filter((t) => t.who !== "owner").map((t) => t.text));
    const asked = [String(c.text || "")].concat((c.history || []).filter((t) => t.who === "owner").map((t) => t.text)).join("\n");
    let shown = "", cut = -1;           // what it said before its last tool ("Adding that now.") isn't the reply
    const toolsFor = (list) => list.map((t) => ({ name: t.name, description: t.description, inputSchema: t.inputSchema, execute: async (args) => {
      if (shown.trim()) cut = shown.length;
      let got; try { got = await t.run(args || {}); } catch (e) { got = "That didn't work: " + ((e && e.message) || "no reason given"); }
      sources.push(String(got)); return String(got).slice(0, 24000); } }));      // a tool may hand back 32 KB
    const ask = async (input, list) => {
      shown = ""; cut = -1;
      const r = await sample(input, Object.assign({ modelTier: "default", effort: "low", cache: false, onText: (u) => { shown = String((u && u.text) || ""); } }, list.length ? { tools: toolsFor(list) } : {}, c.sampleOpts || {}));
      const all = String((r && r.text) || ""), at = cut < 0 ? -1 : all.indexOf("\n\n", cut);
      return (at < 0 ? all : all.slice(at)).trim() || all.trim();
    };
    const input = turnsFor(brief, c.history, c.text), tools = c.tools || [];
    let text, kept = "", again = 0, dropped = [];
    try {
      text = await ask(input, tools);
      let chk = checkNumbers(splitReply(text).text, sources, asked);
      if (!text || chk.bad.includes(sentences(splitReply(text).text)[0])) {      // the answer itself: once more. Anything after it just goes
        const why = text ? `(The app, not Owner: ${chk.unknown.join(", ")} isn't the forecast on any screen or tool result. Send your reply again with the forecast's own numbers. If you worked it out yourself, say so.)` : "(The app, not Owner: your reply came through empty. Send it again.)";
        text = await ask(input.concat([{ role: "assistant", content: text || "(empty)" }, { role: "user", content: why }]), tools.filter((t) => t.reads));
        chk = checkNumbers(splitReply(text).text, sources, asked); again = chk.unknown.length ? 2 : 1;
      }
      kept = sentences(splitReply(text).text).filter((x) => !chk.bad.includes(x)).join("").trim();
      if (!kept && (!text || chk.bad.length)) return { status: "unbacked", text: "", links: [], unknown: chk.unknown };
      dropped = chk.unknown;
    } catch (e) {
      if (/^(not_granted|sampling_disabled|not_declared|capability_disabled|capability_removed|tools_unavailable)$/.test((e && e.code) || "")) return { status: "none", text: "", links: [] };      // no Claude for this page: the desk answers
      return { status: "error", text: "", links: [], error: (e && (e.code || e.message)) || "error" }; }
    const r = splitReply(text);
    return { status: "ok", text: kept, again, dropped, links: r.links.filter((l) => l.to === "full-briefing" || !c.knows || c.knows(l.to)) };
  }

  const parseJson = (text) => { const t = String(text || ""), a = t.indexOf("{"), b = t.lastIndexOf("}"); try { return JSON.parse(t.slice(a, b + 1)) || {}; } catch (e) { return {}; } };
  function forecastLines(v) {
    const num = (x) => typeof x === "number" && isFinite(x), day = (x) => /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?$/.test(String(x || ""));
    return (Array.isArray(v) ? v : []).filter((l) => l && ["snow", "rain", "low", "high", "gust", "thunder"].includes(l.what) &&
      String(l.place || "").trim() && num(l.lat) && num(l.lon) && day(l.from) && day(l.to)).slice(0, 4)
      .map((l) => Object.assign({ what: l.what, place: String(l.place).trim().slice(0, 60), lat: l.lat, lon: l.lon, from: l.from, to: l.to },
        num(l.over) ? { over: l.over } : {}));
  }
  function placeOf(v) {
    const p = v && typeof v === "object" ? { name: String(v.name || "").trim().slice(0, 60), lat: v.lat, lon: v.lon } : null;
    return p && p.name && isPoint(p) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180 ? p : null;
  }
  async function askedLines(text, history, today, sample) {
    const before = (history || []).slice(-6).map((t) => (t.who === "owner" ? "Owner: " : "Bluebird: ") + t.text).join("\n");
    const content = [
      "Sort a message to a weather app. If it asks whether, when or how much some weather will happen, give what he asked in `forecast`: one",
      "entry, or two if a second line matters (when he names no town and is in two on those days, one for each with its own days). what is snow, rain, low, high, gust or thunder; over is the line in inches, °F or mph (any",
      "snow 0.1, any rain 0.01, a freeze is low 32); from and to are the local days he means, both included. Use [] when it asks for no",
      "forecast (a plan, a change, why, small talk, the past). `place` is the town whose coming weather it is about, with its own centre, or null:",
      "the town he names, else the one he is in on those days.",
      'JSON only: {"forecast": [{"what": "snow", "over": 0.1, "place": "Aspen, CO", "lat": 39.1911, "lon": -106.8175, "from": "2030-03-04", "to": "2030-03-06"}], "place": {"name": "Aspen, CO", "lat": 39.1911, "lon": -106.8175}}',
      "", "Today is " + today + ".", before ? "\nThe chat before it:\n" + before : "", "", "His message: " + text].join("\n");
    try {
      const d = parseJson(((await sample([{ role: "user", content }], { modelTier: "quick" })) || {}).text);
      return { forecast: forecastLines(d.forecast), place: placeOf(d.place) };
    } catch (e) { return { forecast: [], place: null }; }
  }

  /** The `mode: "chat"` request (app/schema.md "Team chat"). history [{who, text}]. */
  function chatRequest(text, thread, history, need, room, seats, opts) {
    const o = opts || {};
    const now = o.now || new Date();
    const sent = now.toISOString().replace(/\.\d{3}Z$/, "Z");
    const id = o.id || ("q-" + Math.random().toString(36).slice(2, 10) + sent.replace(/\D/g, "").slice(2, 12));
    const r = { v: 1, id, text: String(text || "").slice(0, 4000), door: "app", mode: "chat", action: "ask", sent_utc: sent,
      chat: { thread, need: String(need || "").slice(0, 300),
        history: (history || []).slice(-8).map((h) => ({ who: h.who, text: String(h.text || "").slice(0, 600) })) } };
    if (o.forecast && o.forecast.length) r.chat.forecast = o.forecast;
    if (o.place) r.chat.place = o.place;
    if (room) r.target = { case: room.case, run: room.run_id || "", seats: (seats || []).filter((s) => s !== "chief").slice(0, 4), kind: "chat" };
    return r;
  }

  // ------------------------------------------------------------------ phrases that need no Claude
  const TABS = { dashboard: "dashboard", home: "dashboard", today: "dashboard", briefings: "briefings", "k-ville": "kville", kville: "kville", plans: "plans", trips: "plans", scorecard: "scorecard", storms: "storm" };
  /** "undo", "show me plans" and "hour by hour in Aspen" happen at once; everything else is for the Chief. */
  function localRoute(text) {
    const t = String(text || "").trim().toLowerCase().replace(/[.!?]+$/, "");
    if (/^(undo|undo (that|it|the last( change)?)|take (that|it) back)$/.test(t)) return { action: "undo" };
    const hrs = String(text || "").trim().replace(/[.!?]+$/, "").match(/^(?:show me )?(?:the )?(?:hour[- ]by[- ]hour|hourly)(?: (?:forecast|weather|chart))? (?:in|for|at) (.+)$/i);
    if (hrs && !/\d|\b(?:on|at|this|next|today|tonight|tomorrow|week|weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b/i.test(hrs[1])) return { action: "hours", place: hrs[1] };      // a day or a time: the Chief's to answer
    const tab = t.match(/^(?:(?:open|show|go to|show me|take me to)\s+)?(?:the\s+|my\s+)?([a-z-]+)(?:\s+(?:tab|screen|page))?$/);
    return tab && Object.prototype.hasOwnProperty.call(TABS, tab[1]) ? { action: "open", to: TABS[tab[1]] } : null;
  }

  const api = { displayPct, localFor, localText, ROLES, SPEAKERS, seatName, seatBrief, chiefBrief, chiefTurn, splitReply, checkNumbers, foldReply, turnsFor, askedLines, forecastLines, placeOf, chatRequest, localRoute };
  if (typeof module === "object" && module.exports) module.exports = api;
  root.BluebirdAssist = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
