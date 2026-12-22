const TIER_WORD = { full: "Full briefing", standard: "Briefing", quick: "Quick take", known: "Answer" };

// ---- small markdown: **bold** inline, "- " lists, paragraphs. Text nodes only, never markup.
function mdInline(text) {
  const out = [], re = /\*\*(.+?)\*\*/g;
  let i = 0, m;
  const s = str(text);
  while ((m = re.exec(s))) { if (m.index > i) out.push(s.slice(i, m.index)); out.push(h("strong", m[1])); i = re.lastIndex; }
  if (i < s.length) out.push(s.slice(i));
  return out;
}
function mdBlocks(text) {
  const nodes = [];
  let list = null, para = [];
  const flush = () => { if (para.length) { nodes.push(h("p", ...mdInline(para.join(" ")))); para = []; } };
  // step 1 F2 1.5: a heading or a list that arrived run together on one line ("# Q? - **Sat** ... - **Sun** ...")
  // is split back into its lines before drawing
  const lines = [];
  for (const raw of str(text).split("\n")) {
    const parts = raw.trim().split(/\s+(?=[-*] \*\*)/);
    lines.push(...parts);
  }
  for (const raw of lines) {
    const line = raw.trim();
    if (/^[-*] /.test(line)) { flush(); if (!list) { list = h("ul.md-list"); nodes.push(list); } list.append(h("li", ...mdInline(line.slice(2)))); continue; }
    if (!line) { flush(); list = null; continue; }
    if (/^#{1,6} /.test(line)) { flush(); list = null; nodes.push(h(/^#{1,2} /.test(line) ? "h3.md-h" : "h4", ...mdInline(line.replace(/^#+ /, "")))); continue; }
    list = null; para.push(line);
  }
  flush();
  return nodes;
}
function mdPreamble(md, bottom) {
  const head = str(md).split(/^## /m)[0].replace(/^# .*$/m, "").trim();
  const plain = (t) => str(t).replace(/\*\*/g, "").replace(/\s+/g, " ").trim();
  const paras = head.split(/\n\s*\n/);
  // the bottom line card is the opening paragraph(s), sometimes clipped with "...": drop what it already shows in full
  const bl = plain(bottom).replace(/(\.\.\.|…)$/, "");
  const lead = [];
  while (paras.length && bl && bl.startsWith(plain(paras[0])) && plain(paras[0])) lead.push(paras.shift());
  return { text: paras.join("\n\n").trim(), lead: lead.join("\n\n") };
}
/** "## 3. Scenarios" sections: [{title, key, body}]. */
function mdSections(md) {
  const out = [];
  for (const chunk of str(md).split(/^## /m).slice(1)) {
    const nl = chunk.indexOf("\n");
    const title = (nl < 0 ? chunk : chunk.slice(0, nl)).trim().replace(/^\d+\.\s*/, "");
    out.push({ title, key: title.toLowerCase(), body: nl < 0 ? "" : chunk.slice(nl + 1).trim() });
  }
  return out;
}
/** "- **Likely: rain only.** Light rain…" items as {title, text}. */
function mdItems(body) {
  const items = [];
  for (const raw of str(body).split("\n")) {
    const line = raw.trim();
    if (/^[-*] /.test(line)) items.push(line.slice(2));
    else if (line && items.length) items[items.length - 1] += " " + line;
  }
  return items.map((t) => {
    const m = /^\*\*(.+?)\*\*\s*(.*)$/.exec(t);
    return m ? { title: m[1].replace(/[.:]$/, ""), text: m[2] } : { title: "", text: t };
  });
}

// ---- data helpers
function scoredParts(id) { return arr(payload("scorecard/cases/latest").cases).filter((c) => c && c.case === id); }
/** What the parts of one question came to: {word, happened}. */
function scoredWord(parts) {
  const yes = parts.filter((c) => c.happened).length;
  return yes && yes < parts.length ? { word: "Part of it happened", happened: true } : { word: outcomeWord(parts[0]), happened: !!yes };
}
function updatesOf(id) { return model.briefings().filter((b) => b.follows && b.follows.case === id); }
function briefingGroups(list, tz) {
  const today = ymdIn(tz), weekAgo = nowDate().getTime() - 7 * 864e5;
  const g = { today: [], week: [], older: [] };
  for (const b of list) {
    if (ymdOf(b.issued, tz) === today) g.today.push(b);
    else if (Date.parse(b.issued) >= weekAgo) g.week.push(b);
    else g.older.push(b);
  }
  return g;
}

// ---- the list
VIEWS.briefings = () => {
  const tz = model.where().tz;
  const list = model.briefings();
  const root = h("div.briefings");
  root.append(masthead(list.length + (list.length === 1 ? " briefing" : " briefings"), model.reliability() ? "Track record" : ""));
  root.append(h("div.between.title-row", h("h1.title-xl", "Briefings")));
  const rel = model.reliability();
  if (rel) root.append(h("p.small.rel-line", rel));

  const sch = model.schedule();
  const reqs = requestRows().filter((r) => requestOpen(r) || ((r.status === "failed" || r.status === "overdue") && Date.now() - Date.parse(r.at) < 6 * 3600e3));
  if (sch.working.length || reqs.length) {
    root.append(sect(1, "In progress"));
    const box = h("div.card.req-box");
    const asked = new Set(reqs.map((r) => r.case).filter(Boolean));
    for (const w of sch.working.filter((x) => !asked.has(str(x.case)))) {
      box.append(h("div.req-row",
        h("span.dot.blue.pulse"),
        h("div.req-body", h("div.req-text", str(w.question) || str(w.case)),
          h("div.req-meta", ["Working", str(w.phase), w.since_utc ? "since " + clock(w.since_utc, tz) : ""].filter(Boolean).join(" · ")))));
    }
    for (const r of reqs.slice(0, 6)) box.append(requestRow(r));
    root.append(box);
  }
  if (sch.next.length) root.append(h("p.small.next-line", "Next: " + sch.next.map((n) => str(n.what) + ", " + when(n.at_utc, tz)).join(" · ")));

  const g = briefingGroups(list, tz);
  let n = sch.working.length || reqs.length ? 2 : 1;
  for (const [key, title] of [["today", "Today"], ["week", "This week"], ["older", "Older"]]) {
    if (!g[key].length && key !== "today") continue;
    root.append(sect(n++, title));
    const box = h("div.card.blist");
    if (!g[key].length) box.append(quiet("Nothing yet today. Ask the forecasters anything, or wait for the next scheduled briefing.", "bluebird"));
    for (const b of g[key]) box.append(briefingRow(b));
    root.append(box);
  }
  if (!list.length) root.append(h("p.empty", "No briefings yet."));
  setTimeout(focusAsked, 0);
  return root;
};

/** One row in the list: question, day and kind, the lead number; code's answer rows carry "Ask again". */
function briefingRow(b) {
  const tz = model.where().tz;
  const lead = b.lead && isNum(b.lead.display_pct) ? b.lead.display_pct : null;
  const sub = [shortWhen(b.issued, tz), TIER_WORD[b.tier] || ""];
  const tags = h("div.tags");
  if (b.status === "partial") tags.append(h("span.tag.tone-amber", "Partial"));
  if (b.status === "team_unfinished") tags.append(h("span.tag.tone-amber", "Code's answer"));
  if (b.status === "team_meeting") tags.append(h("span.tag.tone-amber", b.late ? "Team not finished" : "Team still meeting"));
  if (b.follows) tags.append(h("span.tag.tone-blue", "Update"));
  const parts = scoredParts(b.id);
  if (parts.length) { const w = scoredWord(parts); tags.append(h("span.tag." + (w.happened ? "tone-rust" : "tone-green"), w.word)); }
  const row = h("div.brow-wrap",
    h("a.brow", { href: "#briefing-" + b.id },
      h("div", h("div.q", plainPlaces(cap(b.question)) || b.id), h("div.small", sub.filter(Boolean).join(" · ")), tags.childNodes.length ? tags : null),
      h("div.brow-fig", lead == null ? h("span.num.s", "–") : figure(lead + "%", "s"), b.lead && b.lead.word ? h("div.small", b.lead.word) : null)));
  if (b.status === "team_unfinished") row.append(askAgain(b));
  return row;
}
function askAgain(b) {
  const r = obj(b.retry);
  if (!str(r.text)) return null;
  return h("div.again", h("span.small", str(b.label)),
    h("button.btn.small-btn", { type: "button", "data-again": b.id,
      onclick: () => sendRequest({ text: r.text, mode: REQUEST_MODES.includes(r.mode) ? r.mode : "quick", sentText: "Asked again. A quick run takes about 3 minutes." }) },
      "Ask again"));
}

// ---- one briefing
VIEWS.briefing = (id) => {
  const b = model.briefing(id);
  const root = h("div.briefing");
  root.append(h("a.back", { href: "#briefings" }, "‹ Briefings"));
  if (!b) { root.append(h("p.empty", "That briefing isn't here (yet). It may still be on its way.")); return root; }
  const tz = model.where().tz;

  const meta = h("div.tags.b-meta", h("span.eyebrow", "Briefed " + dayLabel(b.issued, tz) + ", " + clock(b.issued, tz)),
    TIER_WORD[b.tier] ? h("span.tag.tone-blue", TIER_WORD[b.tier]) : null,
    b.status === "partial" ? h("span.tag.tone-amber", "Partial") : null,
    b.status === "team_meeting" ? h("span.tag.tone-amber", b.late ? "Team not finished" : "Team still meeting") : null);
  root.append(meta);
  root.append(h("h1.b-title.serif", plainPlaces(cap(b.question)) || b.id));
  const col = columnLink({ case: b.id });           // V1: the Column baked for this briefing
  if (col) root.append(col);

  if (b.follows) {
    const prev = model.briefing(str(b.follows.case));
    root.append(h("a.card.tone.tone-blue.follow", { href: "#briefing-" + str(b.follows.case) },
      h("div.eyebrow", "Update"), h("div", "Re-check of “" + (prev ? prev.question : str(b.follows.case)) + "”" + (prev ? ", " + dayLabel(prev.issued, tz) : "")),
      str(b.follows.text) ? h("div.small", "You asked: " + str(b.follows.text)) : null));
  }
  for (const u of updatesOf(b.id)) {
    root.append(h("a.card.tone.tone-blue.follow", { href: "#briefing-" + u.id },
      h("div.eyebrow", "Updated since"), h("div", "The team re-checked this " + when(u.issued, tz) + ". Open the update ›")));
  }
  const parts = scoredParts(b.id);
  if (parts.length) {
    const box = h("div.card.tone." + (scoredWord(parts).happened ? "tone-rust" : "tone-green") + ".outcome", h("div.eyebrow", "How it went"));
    for (const sc of parts) {
      if (parts.length > 1 && str(sc.wording)) box.append(h("div.small", plainPlaces(sc.wording)));
      const said = isNum(sc.team_pct) ? sc.team_pct : sc.quick_pct;
      box.append(h("div", outcomeWord(sc) + "." + (isNum(said) ? " We said " + said + "%" + (isNum(sc.baseline_pct) ? ", the models alone " + sc.baseline_pct + "%." : ".") : "")));
      if (str(sc.verdict)) box.append(h("div.small", "The forecasters were " + plainVerdict(sc.verdict) + "."));
    }
    root.append(box);
  }
  if (b.status === "team_meeting") {
    root.append(h("div.card.tone.tone-amber.meeting", h("div", b.late
      ? "The forecasters haven't finished this one. This is the computer models' answer."
      : str(b.label))));
  }
  if (b.status === "team_unfinished") {
    root.append(h("div.card.tone.tone-amber", h("div", str(b.label) || "The team didn't finish this one."),
      b.fallback ? h("div.small", "Source: " + ({ quick_take: "the quick take", baseline: "the models alone", none: "no number" }[b.fallback] || b.fallback)) : null,
      askAgain(b)));
  }
  // the lead: the bottom line, or, when the card clipped it, just the opening paragraphs it holds in full
  const pre = mdPreamble(b.md, b.bottom);
  const leadText = /(\.\.\.|…)$/.test(str(b.bottom).trim()) && pre.lead ? pre.lead : b.bottom;
  if (leadText) for (const para of str(leadText).split(/\n\s*\n/)) root.append(h("p.b-lead", ...mdInline(para)));

  // The odds, as pictures.
  if (b.events.length) {
    root.append(sect(1, "The odds"));
    const grid = h("div.odds-grid" + (b.events.length > 1 ? ".many" : ""));
    for (const e of b.events) grid.append(oddsCard(e));
    root.append(grid);
  }

  const secs = mdSections(b.md);
  const pick = (k) => secs.find((s) => s.key.startsWith(k));
  const used = new Set(["bottom line", "odds"]);
  let n = b.events.length ? 2 : 1;

  if (pre.text) { root.append(sect(n++, "The briefing")); root.append(h("div.card.b-body", ...mdBlocks(pre.text))); }

  const rec = pick("recommendation");
  if (rec) { used.add(rec.key); root.append(h("div.card.tone.tone-blue.rec", h("div.eyebrow", "What to do"), ...mdBlocks(rec.body))); }

  const scen = pick("scenarios");
  if (scen) {
    used.add(scen.key);
    root.append(sect(n++, "Scenarios"));
    const grid = h("div.scen-grid");
    for (const it of mdItems(scen.body)) {
      const k = it.title.toLowerCase();
      const tone = k.startsWith("likely") ? "blue" : /worst|snowiest|wettest|coldest|stormiest/.test(k) ? "rust" : /least|best|mildest/.test(k) ? "green" : "amber";
      const [head, ...rest] = it.title.split(":");
      grid.append(h("div.card.scen.tone.tone-" + tone, h("div.eyebrow." + tone, head),
        rest.length ? h("div.scen-t.serif", cap(rest.join(":").trim())) : null, h("p", ...mdInline(cap(it.text)))));
    }
    root.append(grid);
  }

  const chg = pick("what would change");
  if (chg) {
    used.add(chg.key);
    root.append(sect(n++, "What would change it"));
    const ul = h("ul.card.change-list");
    for (const it of mdItems(chg.body)) ul.append(h("li", icon("eye", 16), h("span", ...mdInline((it.title ? it.title + ". " : "") + it.text))));
    root.append(ul);
  }

  const dis = pick("dissent");
  if (dis) {
    used.add(dis.key);
    root.append(sect(n++, "Dissent"));
    root.append(h("div.card.dissent", ...mdBlocks(dis.body)));
  }

  // The desk room (segment 7) and the rest of the text.
  const room = model.room(b.id);
  if (room) root.append(roomTeaser(b, room));
  const rest = secs.filter((s) => !used.has(s.key));
  if (rest.length) {
    root.append(sect(n++, "The full text"));
    const box = h("div.stack");
    for (const s of rest) box.append(h("details.card.fold", { open: true }, h("summary", h("span.serif", s.title), icon("chevron", 16)), h("div.fold-body", ...mdBlocks(s.body))));
    root.append(box);
  }
  const mine = requestRows().filter((r) => (r.target && r.target.case === b.id) || r.case === b.id);
  if (mine.length) {
    root.append(sect(n++, "Your requests"));
    const box = h("div.card.req-box");
    for (const r of mine.slice(0, 5)) box.append(requestRow(r));
    root.append(box);
  }
  return root;
};

/** One event: the team's number big, its word, the wording, and a 0–100 scale with the team and the models' baseline. */
function oddsCard(e) {
  const team = isNum(e.display_pct) ? e.display_pct : pct(e.p_team);
  const base = pct(e.p_base);
  const codeOnly = e.p_team == null && base != null;   // no forecaster has weighed in (early edition, code's own answer)
  const card = h("div.card.odds", { "data-event": str(e.event) });
  // No event id ("E1") above the number (step 1 F2 1.2); the wording below says what the number is about.
  if (e.word) card.append(h("div.between", h("span"), h("span.tag.tone-blue", cap(str(e.word)))));
  card.append(h("div.odds-fig", team == null ? h("span.num.xl", "–") : figure(team + "%", "xl")));
  card.append(h("p.odds-w", plainPlaces(e.wording)));
  if (team != null) {
    const scale = h("div.scale", { role: "img", "aria-label": codeOnly ? "Models " + base + "%" : "Team " + team + "%" + (base != null ? ", models alone " + base + "%" : "") },
      h("div.scale-track"),
      base != null ? h("div.scale-base", { style: { left: base + "%" } }) : null,
      codeOnly ? null : h("div.scale-team", { style: { left: team + "%" } }));
    card.append(scale);
    if (codeOnly) card.append(h("div.scale-legend", h("span", h("i.k-base"), "Models " + base + "%")));
    else card.append(h("div.scale-legend", h("span", h("i.k-team"), "Team " + team + "%"),
      base != null ? h("span", h("i.k-base"), "Models alone " + base + "%") : null));
  }
  return card;
}

/** Link into the desk room: the seats' birds and how many filed. */
function roomTeaser(b, room) {
  const seats = arr(room.seats);
  const birds = h("div.teaser-birds");
  for (const s of seats.slice(0, 6)) birds.append(bird(SEAT_BIRD[s.seat] || "bluebird", 34));
  return h("a.card.teaser", { href: "#room-" + b.id },
    birds, h("div", h("div.serif.teaser-t", "Inside the forecasters' room"),
      h("div.small", seats.length + (seats.length === 1 ? " forecaster" : " forecasters") + " argued this one. See each answer, or talk to them about it.")),
    icon("chevron", 18));
}
