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
  if (!lead.length && paras.length && bl && /(\.\.\.|…)$/.test(plain(bottom)) && plain(paras[0]).startsWith(bl)) lead.push(paras.shift());      // cut inside its first paragraph: show that whole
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

/** What a section says before its list, or all of it when there is no list: mdItems reads only the list, and nothing may go missing. */
const mdIntro = (body) => mdBlocks(str(body).split(/^[ \t]*[-*] /m)[0]);

// ---- data helpers
function scoredParts(id) { return arr(payload("scorecard/cases/latest").cases).filter((c) => c && c.case === id); }
/** What the parts of one question came to: {word, happened}. */
function scoredWord(parts) {
  const yes = parts.filter((c) => c.happened).length;
  return yes && yes < parts.length ? { word: "Part of it happened", happened: true } : { word: outcomeWord(parts[0]), happened: !!yes };
}
function updatesOf(id) { return model.briefings().filter((b) => b.follows && b.follows.case === id); }

// ---- the list
const PHASE_WORD = { framed: "getting started", baseline: "running the numbers", r1_open: "forecasters at work", r1_closed: "forecasters at work",
  scenarios: "arguing it out", challenge: "arguing it out", r2: "settling the numbers", assembled: "writing it up", edited: "writing it up" };
function phaseWord(p) { return PHASE_WORD[str(p)] || ""; }
VIEWS.briefings = () => {
  const tz = model.where().tz;
  const list = model.briefings();
  const root = h("div.briefings");
  root.append(masthead(list.length + (list.length === 1 ? " briefing" : " briefings")));
  root.append(h("div.between.title-row", h("h1.title-xl", "Briefings")));

  const sch = model.schedule();
  const reqs = requestsShown();
  if (sch.working.length || reqs.length) {
    root.append(sect(1, sch.working.length || reqs.some(requestOpen) ? "In progress" : "Didn't go through"));
    const box = h("div.card.req-box");
    const asked = new Set(reqs.map((r) => r.case).filter(Boolean));
    for (const w of sch.working.filter((x) => !asked.has(str(x.case)))) {
      box.append(h("div.req-row",
        h("span.dot.blue.pulse"),
        h("div.req-body", h("div.req-text", str(w.question) || str(w.case)),
          h("div.req-meta", ["Working", phaseWord(w.phase), w.since_utc ? "since " + clock(w.since_utc, tz) : ""].filter(Boolean).join(" · ")))));
    }
    for (const r of reqs.slice(0, 6)) box.append(requestRow(r));
    root.append(box);
  }
  if (sch.next.length) root.append(h("p.small.next-line", "Next: " + sch.next.map((n) => str(n.what) + ", " + when(n.at_utc, tz)).join(" · ")));

  // One row a subject, the newest briefing in it on top; what came before is folded under it (step 4 Q4).
  const weekAgo = nowDate().getTime() - 7 * 864e5, groups = model.briefingSubjects(), fresh = (g) => Date.parse(g.list[0].issued) >= weekAgo;
  let n = sch.working.length || reqs.length ? 2 : 1;
  for (const [title, gs] of [["This week", groups.filter(fresh)], ["Older", groups.filter((g) => !fresh(g))]]) {
    if (!gs.length) continue;
    root.append(sect(n++, title));
    root.append(h("div.card.blist", ...gs.map(subjectRow)));
  }
  if (!list.length) root.append(quiet("No briefings yet. Ask the forecasters anything, or wait for the next scheduled one.", "bluebird"));
  setTimeout(focusAsked, 0);
  return root;
};

function briefingTags(b) {
  const tags = h("div.tags");
  if (b.status === "partial") tags.append(h("span.tag.tone-amber", "Partial"));
  if (b.status === "team_unfinished") tags.append(h("span.tag.tone-amber", "Code's answer"));
  if (b.status === "team_meeting") tags.append(h("span.tag.tone-amber", b.late ? "Team not finished" : "Team still meeting"));
  const parts = scoredParts(b.id);
  if (parts.length) { const w = scoredWord(parts); tags.append(h("span.tag." + (w.happened ? "tone-rust" : "tone-green"), w.word)); }
  return tags.childNodes.length ? tags : null;
}
const leadPct = (b) => (b.lead && isNum(b.lead.display_pct) ? b.lead.display_pct + "%" : "");
const asked = (b) => plainPlaces(cap(b.question)) || b.id;
function subjectRow(g) {
  const tz = model.where().tz, b = g.list[0], lead = leadPct(b), older = g.list.slice(1);
  const sub = [g.title ? asked(b) : "", [when(b.issued, tz), TIER_WORD[b.tier] || ""].filter(Boolean).join(" · ")].filter(Boolean);
  const row = h("div.brow-wrap", { "data-subject": g.key },
    h("a.brow", { href: "#briefing-" + b.id },
      h("div", h("div.q", g.title || asked(b)), ...sub.map((t) => h("div.small", t)), briefingTags(b)),
      h("div.brow-fig", lead ? figure(lead, "s") : h("span.num.s", "–"), lead ? h("div.small.fig-of", chanceOf(b.lead)) : null, b.lead && b.lead.word ? h("div.small", b.lead.word) : null)));
  if (b.status === "team_unfinished") row.append(askAgain(b));
  if (older.length) row.append(h("details.earlier", h("summary", h("span", older.length + " earlier"), icon("chevron", 14)),
    ...older.map((o, i) => h("a.erow", { href: "#briefing-" + o.id },
      h("div", h("div", when(o.issued, tz)), asked(o) === asked(g.list[i]) ? null : h("div.small", asked(o)), briefingTags(o)),
      h("span.brow-fig", h("span.e-pct", leadPct(o) || "–"), leadPct(o) ? h("span.small.fig-of", chanceOf(o.lead)) : null)))));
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
    root.append(sect(n++, "Scenarios"), ...mdIntro(scen.body));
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
    root.append(sect(n++, "What would change it"), ...mdIntro(chg.body));
    const ul = h("ul.card.change-list");
    for (const it of mdItems(chg.body)) ul.append(h("li", icon("eye", 16), h("span", ...mdInline((it.title ? it.title + ". " : "") + it.text))));
    if (ul.childNodes.length) root.append(ul);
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
  const keep = new Set(requestsShown().map((r) => r.id));
  const mine = requestRows().filter((r) => ((r.target && r.target.case === b.id) || r.case === b.id) && (r.status === "done" || keep.has(r.id)));
  if (mine.length) {
    root.append(sect(n++, "Your requests"));
    const box = h("div.card.req-box");
    for (const r of mine.slice(0, 5)) box.append(requestRow(r));
    root.append(box);
  }
  if (b.status !== "team_meeting") root.append(voteRow(b.id));
  return root;
};

/** Useful or not, optional (step 4 P1): one tap, kept in `taps`; the newest per briefing wins and can be changed. */
function voteOf(id) {
  const t = state.taps.filter((x) => x.kind === "vote" && x.case === id).sort((a, b) => (str(a.tapped_utc) + str(a.tap_id)).localeCompare(str(b.tapped_utc) + str(b.tap_id))).pop();
  return t ? !!t.value : null;
}
function voteRow(id) {
  const now = voteOf(id), msg = h("span.small", { id: "vote-msg-" + id, role: "status" }, state.msgs["vote-msg-" + id] || "");
  const set = async (value) => {
    if (voteOf(id) === value) return;
    if (BB_PREVIEW || !state.db) { msg.textContent = "Not saved: this copy can't save taps."; return; }
    const at = iso(nowDate());
    await saveTap(state.db, { tap_id: newId("vote", at), kind: "vote", value: value, tapped_utc: at, case: id }, msg, "");
  };
  const b = (value, label) => h("button.chip", { type: "button", "data-vote": String(value), "aria-pressed": String(now === value), onclick: () => set(value) }, label);
  return h("div.vote", { role: "group", "aria-label": "Was this briefing useful?" }, h("span.small", "Was this useful?"), b(true, "Useful"), b(false, "Not useful"), msg);
}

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
      codeOnly ? null : h("div.scale-team", { style: { left: "clamp(8px, " + team + "%, calc(100% - 8px))" } }));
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
