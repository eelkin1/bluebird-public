(function (root) {
  "use strict";

  // ------------------------------------------------------------------ rendering (mirrors bb.render, bb.units)
  function displayPct(p) {
    const x = 100 * p;
    const r = (x >= 10 && x <= 90) ? 5 * Math.floor(x / 5 + 0.5) : Math.floor(x + 0.5);
    return Math.min(Math.max(r, 0), 100);
  }
  const kToF = (k) => (k - 273.15) * 9 / 5 + 32;
  const fmt = (v, d) => { const t = v.toFixed(d); return /^-0(\.0+)?$/.test(t) ? t.slice(1) : t; };

  const isProbKey = (k) => k === "p" || k === "share" || /^p_|_p$|^mean_p$|^observed$|^p\d+$/.test(k) && !/_k$/.test(k);

  /** Every way code would show this value (strings), given its key. */
  function renderings(key, v) {
    const out = [];
    const k = String(key || "");
    if (typeof v !== "number" || !isFinite(v)) return out;
    if (/(delta|error|bias)[a-z_]*_k$/.test(k) || /_k_delta$/.test(k)) {
      out.push(fmt(v * 1.8, 1), fmt(v * 1.8, 0));
    } else if (/_k$/.test(k) || k === "k") {
      out.push(fmt(kToF(v), 0), fmt(kToF(v), 1));
    } else if (/_ms$|_m_s$|wind|gust/.test(k) && !/_dir|deg/.test(k)) {
      out.push(fmt(v * 2.2369363, 0));
    } else if (/_mm$/.test(k)) {
      out.push(fmt(v / 25.4, 2), fmt(v / 25.4, 1));
    } else if (/_m$/.test(k) && !/_km$/.test(k)) {
      out.push(fmt(v / 0.0254, 2), fmt(v / 0.0254, 1), fmt(v / 0.0254, 0));
    } else if (/_s$/.test(k)) {
      out.push(fmt(v / 60, 0), fmt(v / 3600, 0), fmt(v / 3600, 1));
    } else if (isProbKey(k) && v >= 0 && v <= 1) {
      out.push(String(displayPct(v)), fmt(100 * v, 0), String(Math.max(1, Math.min(9, Math.floor(v * 10 + 0.5)))));
    }
    out.push(fmt(v, 0), fmt(v, 1), fmt(v, 2), String(v));
    return out;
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

  const NUM = /[-+\u2212]?\d+(?:\.\d+)?/g;
  const norm = (s) => {
    const n = Number(String(s).replace("\u2212", "-").replace(/^\+/, ""));
    return isFinite(n) ? String(Math.abs(n)) : null;
  };

  /** The set of numbers (normalised, unsigned) that the cards, the pack and the question already contain. */
  function allowedNumbers(cards, pack, opts) {
    const o = opts || {};
    const set = new Set();
    const addText = (s) => {
      const clean = String(s).replace(/\b\d{4}-\d\d-\d\d(?:T[\d:.]+Z?)?\b/g, " ")      // ISO dates and stamps
        .replace(/\b[a-z]+(?:[-_][a-z0-9]+)*[-_]\d[\w-]*/gi, " ");
      for (const m of clean.matchAll(NUM)) { const n = norm(m[0]); if (n) set.add(n); }
    };
    const walk = (node, key) => {
      if (node == null) return;
      if (typeof node === "number") { renderings(key, node).forEach((r) => { const n = norm(r); if (n) set.add(n); }); return; }
      if (typeof node === "string") {
        if (/_utc$/.test(String(key)) || /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z$/.test(node)) {
          clockForms(node, o.tz).forEach((c) => set.add(c.includes(":") ? c : norm(c)));
        }
        addText(node);
        return;
      }
      if (Array.isArray(node)) { node.forEach((x) => walk(x, key)); return; }
      if (typeof node === "object") for (const [k, v] of Object.entries(node)) walk(v, k);
    };
    (cards || []).forEach((c) => walk(c && c.payload, ""));
    if (pack && pack.text) addText(pack.text);
    if (o.question) addText(o.question);
    return set;
  }

  // ------------------------------------------------------------------ checkNumbers
  const MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august|september|october|november|december";
  const DATE_NEAR = new RegExp(`(?:\\b(?:${MONTHS})\\.?\\s*$)|(?:^\\s*(?:st|nd|rd|th)?\\s*(?:${MONTHS})\\b)|^(?:st|nd|rd|th)\\b`, "i");

  /**
   * Every number in `answer` must be in `allowed` (from allowedNumbers or buildAssist). Dates (a day next to a
   * month name, ordinals, years) are not forecast numbers and pass. Clock times ("7:12 am") must match a card time.
   */
  function checkNumbers(answer, allowed, opts) {
    const set = allowed instanceof Set ? allowed : new Set(allowed || []);
    const text = String(answer || "");
    const numbers = [];
    const times = /\b(\d{1,2}):(\d{2})\b/g;
    const timeSpans = [];
    for (const m of text.matchAll(times)) {
      const t = `${Number(m[1])}:${m[2]}`;
      timeSpans.push([m.index, m.index + m[0].length]);
      numbers.push({ text: m[0], kind: "time", found: set.has(t) });
    }
    for (const m of text.matchAll(NUM)) {
      const i = m.index, j = i + m[0].length;
      if (timeSpans.some(([a, b]) => i >= a && j <= b)) continue;
      const before = text.slice(Math.max(0, i - 12), i), after = text.slice(j, j + 12);
      const n = norm(m[0]);
      if (/^\d{4}$/.test(m[0]) && Number(m[0]) >= 1900 && Number(m[0]) <= 2100) {
        numbers.push({ text: m[0], kind: "year", found: true }); continue;
      }
      if (DATE_NEAR.test(before) || DATE_NEAR.test(after)) { numbers.push({ text: m[0], kind: "date", found: true }); continue; }
      if (m[0] === "10" && /\bin\s+$/.test(before)) { numbers.push({ text: m[0], kind: "freq", found: true }); continue; }
      if (/^\s*(am|pm|a\.m\.|p\.m\.)/i.test(after)) {
        numbers.push({ text: m[0], kind: "hour", found: set.has(n) }); continue;
      }
      numbers.push({ text: m[0], kind: "number", found: n != null && set.has(n) });
    }
    const unknown = numbers.filter((x) => !x.found).map((x) => x.text);
    return { ok: unknown.length === 0, numbers, unknown };
  }

  // ------------------------------------------------------------------ buildAssist
  const DESKY = /\b(why|seat|analyst|red team|chief|argu|disagree|dissent|move|evidence|team)/i;
  const ALWAYS = ["now/where/here", "now/weather/here", "ops/health/now", "now/dashboard/top"];
  const STOP = new Set("the a an is it be to of in on at for and or what whats will would should i me my we you how about any there this that tonight today".split(" "));
  const words = (s) => String(s || "").toLowerCase().match(/[a-z][a-z'-]+|\d+/g) || [];

  function flatten(node, key, path, out, tz) {
    if (node == null) return out;
    if (Array.isArray(node)) { node.forEach((x, i) => flatten(x, key, `${path}[${i}]`, out, tz)); return out; }
    if (typeof node === "object") {
      for (const [k, v] of Object.entries(node)) {
        if (k === "briefing_md" && typeof v === "string") { out.push(`${path}.${k}: ${v.slice(0, 1500)}`); continue; }
        flatten(v, k, path ? `${path}.${k}` : k, out, tz);
      }
      return out;
    }
    if (typeof node === "number") {
      const r = renderings(key, node);
      let shown = r[0];
      if (/_k$/.test(key) && !/(delta|error|bias)/.test(key)) shown = `${r[0]}°F`;
      else if (isProbKey(key) && node >= 0 && node <= 1) shown = `${r[0]}%`;
      else if (/_ms$|wind|gust/.test(key) && !/_dir|deg/.test(key)) shown = `${r[0]} mph`;
      else if (/_mm$|_m$/.test(key)) shown = `${r[0]} in`;
      out.push(`${path}: ${shown}`);
      return out;
    }
    if (typeof node === "string" && /_utc$/.test(key)) {
      const c = clockForms(node, tz);
      out.push(`${path}: ${node}${c.length ? ` (${c[0]} local)` : ""}`);
      return out;
    }
    out.push(`${path}: ${node}`);
    return out;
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
    return [`The forecast for ${p.name} itself (${p.source}${at ? ", updated " + at : ""})`]
      .concat((p.periods || []).map((x) => `${x.name}: ${x.words}` + (x.chance ? ` Chance of rain or snow ${x.chance}.` : "")),
        p.alerts ? (p.alerts.length ? p.alerts.map((a) => "In effect: " + a.headline) : ["No official alerts in effect."]) : []).join("\n");
  }

  function cardText(card, tz) {
    if (LOCAL.test(card.card_id)) return localText(card.payload, tz);
    return flatten(card.payload || {}, "", "", [], tz).join("\n");
  }

  /**
   * The instant-answer prompt: the question, what Bluebird knows (pack), and the most relevant cards already
   * rendered by code. Claude may only repeat numbers that appear there; anything else goes to the desk.
   */
  function buildAssist(question, cards, pack, opts) {
    const o = Object.assign({ maxChars: 16000, tz: "America/New_York" }, opts || {});
    const q = words(question).filter((w) => !STOP.has(w));
    // the hour-by-hour charts are arrays for drawing, unreadable as text and big enough to crowd out the rest
    const pool = (cards || []).filter((c) => c && c.card_id && c.payload && !/^now\/[^/]+\/hours$/.test(c.card_id));
    const asked = " " + words(String(question || "") + " " + String(o.about || "")).join(" ") + " ";
    const where = (pool.find((c) => c.card_id === "now/where/here") || {}).payload;
    const mine = localFor(where, pool, o.now);
    const scored = pool.map((c) => {
      if (LOCAL.test(c.card_id)) {
        const name = " " + words(town(c.payload.name)).join(" ") + " ";
        return { c, s: c === o.must ? 1000 : name.trim() && asked.includes(name) ? 100 : c === mine ? 50 : 0 };
      }
      const t = (c.card_id + " " + JSON.stringify(c.payload)).toLowerCase();
      let s = ALWAYS.includes(c.card_id) ? 5 : 0;
      if (/^now\/home-[^/]+\/watch$/.test(c.card_id)) s += 3;
      for (const w of q) s += Math.min(3, t.split(w).length - 1);
      if (/^desk\//.test(c.card_id) && DESKY.test(question)) s += 6;     // "why" and seat questions want the desk room
      if (/^scorecard\//.test(c.card_id) && /\b(score|grade|track record|how (has|have|did)|reliab|calibrat)/i.test(question)) s += 6;
      return { c, s };
    }).filter((x) => x.s > 0).sort((a, b) => b.s - a.s);
    const used = [];
    const blocks = [];
    let size = 0;
    for (const { c } of scored) {
      const body = cardText(c, o.tz);
      let block = `### ${c.card_id}\n${body}`;
      const room = o.maxChars - size;
      if (block.length > room) {
        if (room < 1500) continue;
        block = block.slice(0, block.lastIndexOf("\n", room - 20)) + "\n(card cut here)";
      }
      blocks.push(block); used.push(c); size += block.length;
    }
    const content = [
      "You answer Owner's question from Bluebird's app cards below, in one to four plain sentences.",
      "Rules: use only facts on these cards. Repeat a number only exactly as it appears on a card; never compute,",
      "convert, round or estimate a new one. Say which card the answer comes from (its name in plain words).",
      "For a trip's chance over the whole stay, give the plan card's `answer` (the trip's one answer), not a day's figure.",
      "If the cards don't answer it, reply exactly `NEED_DESK: ` and one short line on what the desk should look at.",
      "",
      "## What Bluebird knows about Owner",
      (pack && pack.text) || "(nothing)",
      "",
      "## Cards",
      blocks.join("\n\n") || "(none relevant)",
      "",
      "## Question",
      String(question || ""),
    ].join("\n");
    return { input: [{ role: "user", content }], allowed: allowedNumbers(used, pack, { tz: o.tz, question }), used: used.map((c) => c.card_id) };
  }

  /** Build, ask the page's `sample`, check. {status ok|blocked|need_desk|error, text, unknown, used} */
  async function answerInstant(question, cards, pack, sample, opts) {
    const b = buildAssist(question, cards, pack, opts);
    let res;
    try { res = await sample(b.input, Object.assign({ modelTier: "quick", cache: false }, (opts || {}).sampleOpts || {})); }
    catch (e) { return { status: "error", text: "", error: (e && (e.code || e.message)) || "error", used: b.used }; }
    const text = String((res && res.text) || "").trim();
    if (/^NEED_DESK:/.test(text)) return { status: "need_desk", text: text.replace(/^NEED_DESK:\s*/, ""), used: b.used };
    const chk = checkNumbers(text, b.allowed);
    return chk.ok ? { status: "ok", text, used: b.used, unknown: [] }
      : { status: "blocked", text, used: b.used, unknown: chk.unknown };
  }

  // ------------------------------------------------------------------ routeIntent
  const SEATS = {
    "chief": "chief", "chief forecaster": "chief", "red team": "red-team", "red-team": "red-team",
    "local": "local-analyst", "local analyst": "local-analyst", "ensemble": "ensemble-analyst",
    "ensemble analyst": "ensemble-analyst", "observations": "observations-analyst", "obs": "observations-analyst",
    "observations analyst": "observations-analyst", "mesoscale": "mesoscale-analyst", "meso": "mesoscale-analyst",
    "mesoscale analyst": "mesoscale-analyst", "wildcard": "wildcard", "scout": "scout", "scorekeeper": "scorekeeper",
    "standards editor": "standards-editor", "editor": "standards-editor",
  };
  const TABS = { "dashboard": "dashboard", "home": "dashboard", "now": "dashboard", "briefings": "briefings",
    "briefing": "briefings", "k-ville": "kville", "kville": "kville", "tent": "kville", "plans": "plans",
    "trips": "plans", "scorecard": "scorecard", "scores": "scorecard", "grades": "scorecard" };

  /** The standard page actions (the page may add its own with the same shape). */
  const ACTIONS = [
    { name: "open_tab", description: "Open one of the app's tabs.",
      inputSchema: { type: "object", properties: { tab: { type: "string", enum: ["dashboard", "briefings", "kville", "plans", "scorecard"] } }, required: ["tab"] } },
    { name: "open_briefing", description: "Open a briefing (newest if no case is named).",
      inputSchema: { type: "object", properties: { case: { type: "string" } } } },
    { name: "seat_chat", description: "Chat with one desk seat about a briefing.",
      inputSchema: { type: "object", properties: { seat: { type: "string" }, case: { type: "string" }, topic: { type: "string" } }, required: ["seat"] } },
    { name: "argue", description: "Make two or more desk seats argue about a question or day.",
      inputSchema: { type: "object", properties: { seats: { type: "array", items: { type: "string" } }, topic: { type: "string" }, case: { type: "string" } }, required: ["seats"] } },
    { name: "cross_examine", description: "Have the Chief cross-examine one seat.",
      inputSchema: { type: "object", properties: { seat: { type: "string" }, topic: { type: "string" }, case: { type: "string" } }, required: ["seat"] } },
    { name: "set_want", description: "Set what Owner wants from a plan (e.g. snow yes, flight trouble no).",
      inputSchema: { type: "object", properties: { plan_id: { type: "string" }, what: { type: "string" }, prefer: { type: "string", enum: ["yes", "no"] } }, required: ["what"] } },
    { name: "undo", description: "Undo the last change Bluebird made for Owner.", inputSchema: { type: "object", properties: {} } },
    { name: "forget", description: "Forget one fact Bluebird keeps about Owner.",
      inputSchema: { type: "object", properties: { fact: { type: "string" } }, required: ["fact"] } },
    { name: "pause_pushes", description: "Pause or resume Bluebird's push notifications.",
      inputSchema: { type: "object", properties: { on: { type: "boolean" } }, required: ["on"] } },
    { name: "kville_tap", description: "Record a K-ville tap: a grace call seen, a shift, or an app reading.",
      inputSchema: { type: "object", properties: { kind: { type: "string", enum: ["grace", "shift", "reading"] }, value: { type: "string" } }, required: ["kind"] } },
  ];

  function seatsIn(text) {
    const t = ` ${String(text).toLowerCase().replace(/[^a-z\s-]/g, " ")} `;
    const found = [];
    for (const name of Object.keys(SEATS).sort((a, b) => b.length - a.length)) {
      const re = new RegExp(`\\s${name.replace("-", "[- ]")}\\s`);
      const m = t.match(re);
      if (m && !found.some((f) => f.seat === SEATS[name])) found.push({ seat: SEATS[name], at: m.index });
    }
    return found.sort((a, b) => a.at - b.at).map((f) => f.seat);
  }

  function valid(action, args) {
    const s = (action && action.inputSchema) || {};
    const props = s.properties || {};
    for (const r of s.required || []) if (args == null || args[r] == null || args[r] === "") return false;
    for (const [k, v] of Object.entries(args || {})) {
      const p = props[k];
      if (!p) continue;
      if (p.type === "array" && !Array.isArray(v)) return false;
      if (p.type === "string" && typeof v !== "string") return false;
      if (p.type === "boolean" && typeof v !== "boolean") return false;
      if (p.enum && !p.enum.includes(v)) return false;
    }
    return true;
  }

  function suggestMode(text) {
    const t = String(text).toLowerCase();
    if (/\b(brief me|full (run|briefing)|whole team|convene)\b/.test(t)) return "full";
    if (/\b(quick|fast|rough)\b/.test(t)) return "quick";
    return "known";
  }

  /** Obvious phrasings, decided without Claude. */
  function localRoute(text, actions) {
    const has = (n) => actions.some((a) => a.name === n);
    const t = String(text || "").trim().toLowerCase().replace(/[.!?]+$/, "");
    const topic = (s) => { const m = s.match(/\b(?:about|on|over|regarding)\s+(.+)$/); return m ? m[1] : undefined; };
    if (has("undo") && /^(undo|undo (that|it|the last( change)?)|take (that|it) back)$/.test(t)) return { action: "undo", args: {} };
    if (has("pause_pushes")) {
      if (/^(pause|stop|mute|silence) (the )?(pushes|notifications|alerts)( for now)?$/.test(t)) return { action: "pause_pushes", args: { on: false } };
      if (/^(resume|restart|unmute|turn on) (the )?(pushes|notifications|alerts)$/.test(t)) return { action: "pause_pushes", args: { on: true } };
    }
    const tab = t.match(/^(?:open|show|go to|show me|take me to)?\s*(?:the\s+)?([a-z-]+)(?:\s+tab)?$/);
    if (has("open_tab") && tab && TABS[tab[1]]) return { action: "open_tab", args: { tab: TABS[tab[1]] } };
    const hours = t.match(/^(?:show me |open )?(?:the |an? )?(?:hour[- ]by[- ]hour|hourly)(?: (?:chart|forecast|weather))*(?: (?:for|in|at) (.+))?$/);
    // "Aspen tomorrow", "5 pm", "Boston on Friday": a question about a time, so it goes to the desk
    const timed = hours && hours[1] && /\d|\b(today|tonight|tomorrow|now|noon|midnight|weekend|(this|next) \w+|(mon|tues|wednes|thurs|fri|satur|sun)day|on (mon|tue|wed|thu|fri|sat|sun))\b/.test(hours[1]);
    if (has("open_hours") && hours && !timed) return { action: "open_hours", args: { place: hours[1] ? String(text).trim().replace(/[.!?]+$/, "").slice(-hours[1].length) : "" } };
    const seats = seatsIn(t);
    if (has("argue") && /\b(argue|debate|fight it out|go at it)\b/.test(t) && seats.length >= 2) {
      return { action: "argue", args: Object.assign({ seats }, topic(t) ? { topic: topic(t) } : {}) };
    }
    if (has("cross_examine") && /\b(cross[- ]?examine|interrogate|grill|question)\b/.test(t)) {
      const target = seats.filter((s) => s !== "chief");
      if (target.length === 1) return { action: "cross_examine", args: Object.assign({ seat: target[0] }, topic(t) ? { topic: topic(t) } : {}) };
    }
    if (has("seat_chat") && /^(talk to|chat with|ask)\s+the\s/.test(t) && seats.length === 1 && !/\?$/.test(String(text).trim())) {
      return { action: "seat_chat", args: Object.assign({ seat: seats[0] }, topic(t) ? { topic: topic(t) } : {}) };
    }
    return null;
  }

  /**
   * Typed text -> one page action ({action, args, via}) or a question for the desk ({ask: {text, mode}}).
   * Obvious phrasings are decided here; otherwise, with opts.sample (the page's `sample`), Claude picks among the
   * actions as tools. A tool call is only recorded, never run: the page shows it in the "understood" preview first.
   */
  async function routeIntent(text, actions, pack, opts) {
    const acts = (actions && actions.length ? actions : ACTIONS);
    const local = localRoute(text, acts);
    if (local) return Object.assign(local, { via: "local" });
    const ask = { ask: { text: String(text || "").trim(), mode: suggestMode(text) } };
    const sample = opts && opts.sample;
    if (!sample) return ask;
    let picked = null;
    const tools = acts.map((a) => ({ name: a.name, description: a.description, inputSchema: a.inputSchema,
      execute: (input) => { if (!picked) picked = { action: a.name, args: input || {} }; return { queued: true }; } }));
    const content = [
      "Owner typed this into his weather app's bar. If it asks the app to DO something one of the tools does,",
      "call that one tool once with the right arguments, then reply `done` (a new plan to watch is new_plan, when that",
      "tool is offered). If it is a weather question, feedback, or anything for the forecasting desk, call no tool and reply `ask`.",
      "Seats: chief, red-team, local-analyst, ensemble-analyst, observations-analyst, mesoscale-analyst, wildcard.",
      "",
      "## What Bluebird knows about Owner",
      (pack && pack.text) || "(nothing)",
      "",
      "## He typed",
      String(text || ""),
    ].join("\n");
    try {
      await sample([{ role: "user", content }], Object.assign({ tools, modelTier: "quick", cache: false }, opts.sampleOpts || {}));
    } catch (e) {
      return Object.assign(ask, { error: (e && (e.code || e.message)) || "error" });
    }
    if (picked) {
      const a = acts.find((x) => x.name === picked.action);
      if (picked.action === "argue" && Array.isArray(picked.args.seats) && picked.args.seats.length < 2) return ask;
      if (valid(a, picked.args)) return Object.assign(picked, { via: "claude" });
    }
    return ask;
  }

  // ------------------------------------------------------------------ the desk room: seat chat, argue, cross-examine
  // (segment 14). Each voice is a separate `sample` call playing one seat from its own memo in the run's desk room
  // card (desk/<case>/<run>); every reply's numbers are checked against that card and the cards passed in. A seat
  // can't pull new data here: when a question needs it, the seat ends with `LIVE: <what to pull>` and the page offers
  // "dig deeper (live)" (segment 15).
  const ROLES = {
    "chief": "the Chief Forecaster: you ran this desk, weighed every seat and the Red Team, and own the final number",
    "observations-analyst": "the Observations Analyst: what is happening now, whether the models match reality, the bust signal",
    "local-analyst": "the Local Analyst: the local setup, night type, terrain and the NWS office's view",
    "ensemble-analyst": "the Ensemble Analyst: the members behind the baseline, their spread and trend",
    "mesoscale-analyst": "the Mesoscale Analyst: soundings, storm-scale runs, precipitation type and timing",
    "wildcard": "the Wildcard: outcomes nobody framed and the reasonable worst case",
    "red-team": "the Red Team: the strongest honest case that the desk is wrong",
  };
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

  function voicePrompt(room, id, task, transcript, pack) {
    return [
      `You are ${ROLES[id] || seatName(room, id)} on Bluebird's weather desk, talking with Owner in his app.`,
      "Speak in first person, in plain English, two to five sentences. Argue in physical terms (air masses, wind, cloud, ground).",
      "Use only what is below: repeat a number only exactly as it appears there; never compute or estimate a new one.",
      "You cannot pull new data here. If the answer needs new data, say so and end with a line `LIVE: <what to pull>`.",
      "",
      "## What Owner is like", (pack && pack.text) || "(nothing)",
      "", "## Your case file", seatBrief(room, id) || "(no memo)",
      "", "## The conversation so far", transcript.length ? transcript.map((t) => `${t.name}: ${t.text}`).join("\n") : "(none)",
      "", "## Now", task,
    ].join("\n");
  }

  async function voice(room, id, task, transcript, ctx) {
    const allowed = allowedNumbers([{ payload: room }].concat(ctx.cards || []), ctx.pack, { tz: ctx.tz });
    for (let attempt = 0; attempt < 2; attempt++) {
      const extra = attempt ? "\n(Your last reply used a number that isn't in your case file. Say it again without it.)" : "";
      let res;
      try {
        res = await ctx.sample([{ role: "user", content: voicePrompt(room, id, task + extra, transcript, ctx.pack) }],
          Object.assign({ modelTier: "default", cache: false }, ctx.sampleOpts || {}));
      } catch (e) { return { seat: id, name: seatName(room, id), status: "error", text: "", error: (e && (e.code || e.message)) || "error" }; }
      let text = String((res && res.text) || "").trim();
      const live = (text.match(/\n?LIVE:\s*(.+)\s*$/) || [])[1];
      if (live) text = text.replace(/\n?LIVE:\s*(.+)\s*$/, "").trim();
      const chk = checkNumbers(text, allowed);
      if (chk.ok) return Object.assign({ seat: id, name: seatName(room, id), status: "ok", text }, live ? { live } : {});
      if (attempt === 1) return { seat: id, name: seatName(room, id), status: "blocked", text: "", unknown: chk.unknown };
    }
  }

  async function seatChat(room, seat, question, sample, opts) {
    const o = opts || {};
    const transcript = (o.history || []).concat([{ name: "Owner", text: String(question) }]);
    return voice(room, seat, `Answer Owner's last message as ${seatName(room, seat)}.`, transcript,
      { sample, pack: o.pack, cards: o.cards, tz: o.tz, sampleOpts: o.sampleOpts });
  }

  /** Two or more seats argue; the Chief, if in the room, speaks last. onTurn(turn) fires after each voice. */
  async function argue(room, seats, topic, sample, opts) {
    const o = Object.assign({ rounds: 2 }, opts || {});
    const order = seats.filter((s) => s !== "chief").concat(seats.includes("chief") ? ["chief"] : []);
    const transcript = [{ name: "Owner", text: `Argue this out: ${topic || "the main question"}` }];
    const turns = [];
    for (let r = 0; r < o.rounds; r++) {
      for (const id of order) {
        const task = r === 0 && turns.length === 0 ? `Open the argument for your view on: ${topic || "the main question"}.`
          : (id === "chief" && r === o.rounds - 1) ? "Close it: say where they agree, where they don't, and whether the team's number should change. Don't change any number yourself."
          : "Answer the last speaker directly: concede what's right, push back on what isn't.";
        const t = await voice(room, id, task, transcript, { sample, pack: o.pack, cards: o.cards, tz: o.tz, sampleOpts: o.sampleOpts });
        turns.push(t);
        if (t.status === "ok") transcript.push({ name: t.name, text: t.text });
        if (o.onTurn) o.onTurn(t);
        if (t.status === "error") return { turns, status: "error" };
      }
    }
    return { turns, status: "ok", live: turns.filter((t) => t.live).map((t) => ({ seat: t.seat, live: t.live })) };
  }

  /** The Chief questions one seat for `exchanges` rounds (question, answer). */
  async function crossExamine(room, seat, topic, sample, opts) {
    const o = Object.assign({ exchanges: 3 }, opts || {});
    const transcript = [{ name: "Owner", text: `Chief, cross-examine the ${seatName(room, seat)}${topic ? ` on ${topic}` : ""}.` }];
    const turns = [];
    const ctx = { sample, pack: o.pack, cards: o.cards, tz: o.tz, sampleOpts: o.sampleOpts };
    for (let i = 0; i < o.exchanges; i++) {
      const last = i === o.exchanges - 1;
      for (const [id, task] of [["chief", last ? "Ask your last, sharpest question." : "Ask one pointed question about the weakest part of their case."],
        [seat, "Answer the Chief's question directly. Concede what you can't defend."]]) {
        const t = await voice(room, id, task, transcript, ctx);
        turns.push(t);
        if (t.status === "ok") transcript.push({ name: t.name, text: t.text });
        if (o.onTurn) o.onTurn(t);
        if (t.status === "error") return { turns, status: "error" };
      }
    }
    const v = await voice(room, "chief", "Give your verdict in two sentences: does their case hold, and should the team's number change? Don't change any number yourself.", transcript, ctx);
    turns.push(v);
    if (o.onTurn) o.onTurn(v);
    return { turns, status: v.status === "error" ? "error" : "ok", live: turns.filter((t) => t.live).map((t) => ({ seat: t.seat, live: t.live })) };
  }

  /**
   * The request the page fires for "dig deeper (live)" (segment 15): the desk re-runs the case as a new case with
   * the pressed seats on fresh data, publishes the update and pushes. kind: chat | argue | cross.
   */
  function liveRequest(room, seats, text, kind, opts) {
    const o = opts || {};
    const now = o.now || new Date();
    const sent = now.toISOString().replace(/\.\d{3}Z$/, "Z");
    const rand = o.id || ("q-" + Math.random().toString(36).slice(2, 10) + sent.replace(/\D/g, "").slice(2, 12));
    return { v: 1, id: rand, text: String(text || "").slice(0, 4000), door: "app", mode: "live", action: "ask", sent_utc: sent,
      target: { case: room.case, run: room.run_id, seats: (seats || []).slice(0, 4), kind: ["chat", "argue", "cross"].includes(kind) ? kind : "chat" } };
  }

  /** A quick debate (R1 follow-up F1): the real seats argue on the briefing as it stands; no new data, no number
   *  changes. kind argue (two or more seats), cross (one seat, the Chief asks) or chat (one seat). rounds 1-3. */
  function debateRequest(room, seats, text, kind, opts) {
    const o = opts || {};
    const r = liveRequest(room, seats, text, kind, o);
    r.mode = "debate";
    r.target.kind = ["chat", "argue", "cross"].includes(kind) ? kind : "argue";
    r.target.seats = (seats || []).filter(s => s !== "chief").slice(0, 4);
    r.target.rounds = Math.max(1, Math.min(3, parseInt(o.rounds, 10) || 2));
    return r;
  }

  const TEAM_SPEAKERS = ["chief", "observations-analyst", "local-analyst", "ensemble-analyst", "mesoscale-analyst", "red-team", "wildcard"];
  function teamPrompt(question, room, cardsBlock, transcript, pack, want) {
    const seats = room ? (room.seats || []).filter((s) => TEAM_SPEAKERS.includes(s.seat)).map((s) => s.seat) : [];
    const w = want || {}, asked = (w.seats || []).filter((s) => TEAM_SPEAKERS.includes(s) && s !== "chief");
    const askLine = !asked.length ? null : w.kind === "argue" && asked.length > 1
      ? "Owner asked " + asked.join(" and ") + " to argue: let them answer each other, each holding their own view (the Chief may close in one line)."
      : w.kind === "cross" ? "Owner asked the Chief to press " + asked[0] + ": the Chief asks one sharp question and " + asked[0] + " answers."
      : "Owner asked to hear from " + asked.join(" and ") + ": they answer.";
    const files = room ? ["chief"].concat(seats).map((id) => `### ${id} (${seatName(room, id)})\n${(seatBrief(room, id) || "").slice(0, 2500)}`).join("\n\n") : "(no desk room for this question)";
    return [
      "You run Bluebird's weather desk chat. Owner is chatting with the team in his app and wants short, quick answers.",
      "Pick the one to three seats this message needs (the Chief may answer alone) and write their replies:",
      "first person, plain English, two to four sentences each, in physical terms (air masses, wind, cloud, ground).",
      "Seats: " + (seats.length ? ["chief"].concat(seats).join(", ") : "chief, ensemble-analyst, local-analyst, observations-analyst, mesoscale-analyst, red-team") + ".",
      ...(askLine ? [askLine] : []),
      "When he asks about the weather somewhere, answer from that town's own forecast below: the days he means, with temperatures,",
      "rain or snow, wind, and any warning in effect. Never give another town's or airport's numbers in its place.",
      "Use only what is below. Repeat a number only exactly as it appears below; never compute or estimate one.",
      "Talk about the weather, never about how Bluebird works inside (cases, framing, runs, cards, code, the desk).",
      "If a good answer needs a number that isn't below (a fresher run, another place or time), still answer what you can,",
      "and set need_code to one short line on what code should run. Otherwise set need_code to an empty string.",
      "Set full to true only if the whole team's full briefing (about 40 minutes: fresh data, every forecaster, the Red Team)",
      "would add something real to this answer, such as a plan or storm in the coming days; false for small talk or settled facts.",
      "If his message asks whether, when or how much some weather will happen, also say what he asked in forecast, so it can be",
      "scored once those days pass: one entry, or two if a second line matters. what is snow, rain, low, high, gust or thunder;",
      "over is the line in inches, °F or mph (any snow = 0.1, any rain = 0.01, a freeze = low 32); from and to are the local days",
      "he means, both included (YYYY-MM-DD); lat and lon are the place's. These fields are not shown, so the number rules above",
      "don't apply to them. Use [] when he asks for no forecast (why, how sure, small talk, the past) or the question is still",
      "the one the desk room below already answers.",
      "Set place to the town or spot whose coming weather he is asking about (also when he only says here or there), with its own",
      "centre's lat and lon: not a nearby city's. Use null when he asks about no place's weather, or about the desk room's own question.",
      "Reply with JSON only: {\"turns\": [{\"seat\": \"<seat id>\", \"text\": \"...\"}], \"need_code\": \"\", \"full\": false,",
      "\"place\": {\"name\": \"Aspen, CO\", \"lat\": 39.1911, \"lon\": -106.8175},",
      "\"forecast\": [{\"what\": \"snow\", \"over\": 0.1, \"place\": \"Boston, MA\", \"lat\": 42.36, \"lon\": -71.01, \"from\": \"2030-03-04\", \"to\": \"2030-03-06\"}]}",
      "", "## What Bluebird knows about Owner", (pack && pack.text) || "(nothing)",
      "", "## Desk room" + (room ? `: ${room.question || ""}` : ""), files,
      "", "## Cards", cardsBlock || "(none relevant)",
      "", "## The chat so far", transcript.length ? transcript.map((t) => `${t.name}: ${t.text}`).join("\n") : "(none)",
      "", "## Owner's new message", String(question || ""),
    ].join("\n");
  }
  function parseTeamJson(text) {
    const t = String(text || "").trim();
    const a = t.indexOf("{"), b = t.lastIndexOf("}");
    if (a < 0 || b <= a) return null;
    try { const d = JSON.parse(t.slice(a, b + 1)); return d && typeof d === "object" ? d : null; } catch (e) { return null; }
  }
  function forecastLines(v) {
    const num = (x) => typeof x === "number" && isFinite(x), day = (x) => /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2})?$/.test(String(x || ""));
    return (Array.isArray(v) ? v : []).filter((l) => l && ["snow", "rain", "low", "high", "gust", "thunder"].includes(l.what) &&
      String(l.place || "").trim() && num(l.lat) && num(l.lon) && day(l.from) && day(l.to)).slice(0, 2)
      .map((l) => Object.assign({ what: l.what, place: String(l.place).trim().slice(0, 60), lat: l.lat, lon: l.lon, from: l.from, to: l.to },
        num(l.over) ? { over: l.over } : {}));
  }
  async function teamTurn(question, sample, ctx) {
    const r = await teamOnce(question, sample, ctx || {}, null);
    if (r.status === "error" || !r.place) return r;
    const c = localFor(r.place, (ctx || {}).cards, (ctx || {}).now);
    const fetchIt = () => Object.assign(r, { status: "need_code", turns: [], need_code: `the forecast for ${r.place.name} itself`, getting: r.place.name });
    if (!c) return fetchIt();
    if (r.used.includes(c.card_id)) return r;
    const again = await teamOnce(question, sample, ctx || {}, c);          // its forecast is here, but wasn't in front of the Chief
    return again.status === "error" ? fetchIt() : again;
  }
  function placeOf(v) {
    const p = v && typeof v === "object" ? { name: String(v.name || "").trim().slice(0, 60), lat: v.lat, lon: v.lon } : null;
    return p && p.name && isPoint(p) && Math.abs(p.lat) <= 90 && Math.abs(p.lon) <= 180 ? p : null;
  }
  async function teamOnce(question, sample, c, must) {
    const room = c.room || null;
    const b = buildAssist(question, (c.cards || []).filter((x) => !/^desk\//.test(x.card_id)), c.pack, { tz: c.tz, maxChars: 14000,
      about: (c.history || []).slice(-4).map((t) => t.text).join(" "), must, now: c.now });
    const cardsBlock = b.input[0].content.split("## Cards\n")[1].split("\n\n## Question")[0];
    const transcript = (c.history || []).map((t) => ({ name: t.name || (t.who === "owner" ? "Owner" : t.who), text: t.text }));
    let res;
    try {
      res = await sample([{ role: "user", content: teamPrompt(question, room, cardsBlock, transcript, c.pack, { seats: c.seats, kind: c.kind }) }],
        Object.assign({ modelTier: "quick", cache: false }, c.sampleOpts || {}));
    } catch (e) { return { status: "error", turns: [], need_code: "", error: (e && (e.code || e.message)) || "error" }; }
    const d = parseTeamJson(res && res.text);
    if (!d) return { status: "need_code", turns: [], need_code: "the instant answer didn't come back in shape", dropped: [], used: b.used };
    const allowed = allowedNumbers((room ? [{ payload: room }] : []).concat((c.cards || []).filter((x) => b.used.includes(x.card_id))), c.pack,
      { tz: c.tz, question: [question].concat((c.history || []).map((t) => t.text)).join(" ") });
    const turns = [], dropped = [];
    for (const t of (Array.isArray(d.turns) ? d.turns : []).slice(0, 3)) {
      const seat = TEAM_SPEAKERS.includes(t && t.seat) ? t.seat : null;
      const text = String((t && t.text) || "").trim();
      if (!seat || !text) continue;
      const chk = checkNumbers(text, allowed);
      if (chk.ok) turns.push({ seat, name: room ? seatName(room, seat) : (seat === "chief" ? "Chief Forecaster" : seat), text });
      else dropped.push({ seat, unknown: chk.unknown });
    }
    let need = String(d.need_code || "").trim().slice(0, 300);
    if (!need && (dropped.length || !turns.length)) need = "check the numbers the instant answer couldn't back up";
    return { status: need ? "need_code" : "ok", turns, need_code: need, dropped, full: d.full === true, forecast: forecastLines(d.forecast),
      place: placeOf(d.place), used: b.used };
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

  const api = { buildAssist, checkNumbers, routeIntent, answerInstant, allowedNumbers, localRoute, displayPct,
    seatBrief, seatChat, argue, crossExamine, liveRequest, debateRequest, ROLES, teamTurn, chatRequest, TEAM_SPEAKERS, localFor,
    renderings, ACTIONS, SEATS, valid, suggestMode };
  if (typeof module === "object" && module.exports) module.exports = api;
  root.BluebirdAssist = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
