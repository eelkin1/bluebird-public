/* ------------------------------------------------------------------ status (step 4 Q4, item 2.6)
 * One line on the Dashboard (and the desktop rail) and one page behind it, in place of the desk section, the rail's
 * desk box, the model-data screen and the delivery sentences. The page answers three things in order: is anything
 * wrong, when did this last change, what comes next. The parts list and the model runs (bb.datastatus, hourly) are
 * folded under it. Code decides every status; the page shows them. */
const DATA_TONE = { current: "green", behind: "amber", unknown: "grey" };

/** What needs a look: the hourly health check's failed items (or that the check itself is old) and the desk's own warnings. */
function troubles() {
  const c = card("ops/health/now"), old = c && isStale(c);
  return (old ? [{ title: "Not updated since " + shortWhen(c.issued_utc, here().tz), detail: "The hourly check hasn't run since then, so what you see here may be old." }]
    : arr(payload("ops/health/now").items).filter((i) => i && !i.ok).map((i) => ({ title: str(i.title), detail: str(i.detail) })))
    .concat(model.notices().filter((n) => n.tone !== "blue").map((n) => ({ title: n.title, detail: n.why, at: n.at, red: n.tone === "red" })));
}
function healthLine() {
  const c = card("ops/health/now"), bad = troubles();
  if (!bad.length) return c ? { st: "green", line: "All good" } : { st: "none", line: "No health check yet" };
  return { st: bad.length >= 2 || bad.some((x) => x.red) ? "red" : "amber",
    line: bad.length > 1 ? bad.length + " things need a look" : c && isStale(c) ? bad[0].title : "1 thing needs a look" };
}
function lastUpdated() {
  const top = model.top(), c = card("now/weather/here") || card("now/watch/summary");
  return (top && str(top.updated)) || str(c && c.issued_utc);
}
const nextBriefing = () => { const n = model.schedule().next; return n.find((x) => /brief/i.test(str(x.what))) || null; };
const plainWhat = (t) => cap(str(t).trim().replace(/\bdesk\b/gi, "team"));

function statusLine() {
  const w = model.where(), s = healthLine(), up = lastUpdated(), nx = nextBriefing(), bits = [];
  if (up) bits.push("Updated " + shortWhen(up, w.tz));
  if (nx) bits.push("next briefing " + shortWhen(nx.at_utc, w.tz) + (clock(nx.at_utc, w.tz) !== clock(nx.at_utc, ET) ? " (" + clock(nx.at_utc, ET) + " ET)" : ""));
  const text = cap(bits.join(" · ")) || s.line;
  return h("button.status-line", { type: "button", "aria-haspopup": "dialog", onclick: () => openStatus(), "data-state": s.st, "aria-label": "Status: " + s.line + ". " + text },
    h("span.dot"), h("span", text), s.st === "green" || text === s.line ? null : h("span.sl-warn", s.line));
}

const statusFold = (title, note, ...body) => h("details.st-fold", h("summary", h("span", title), h("span.small", note), icon("chevron", 16)), h("div.st-body", ...body));

function openStatus() {
  const w = model.where(), s = healthLine(), bad = troubles(), c = card("ops/health/now"), ds = model.dataStatus(), up = lastUpdated(), top = model.top();
  const body = h("div.stack.status");
  body.append(h("p.status-big.serif", { "data-state": s.st }, s.line + "."));
  if (bad.length) body.append(h("ul.status-bad", ...bad.map((i) => h("li", h("div.q", i.title), i.detail ? h("div.small", i.detail) : null, i.at ? h("div.small", when(i.at, w.tz)) : null))));
  const facts = h("dl.facts"), fact = (k, v) => { if (v) facts.append(h("div", h("dt.small", k), h("dd", v))); };
  fact("Last update", up && when(up, w.tz) + (top && top.stale ? " · old" : ""));
  const b = ds && ds.briefing;
  if (b) fact("Last briefing", when(b.delivered_utc, w.tz) + (b.by === "code" ? " · code's answer; the team didn't finish" : ""));
  for (const x of model.schedule().next.slice(0, 2)) fact("Next: " + plainWhat(x.what).toLowerCase(), when(x.at_utc, w.tz));
  if (facts.children.length) body.append(facts);
  const rel = model.reliability();
  const week = arr(payload("ops/health/now").items).find((i) => i && i.key === "delivered");
  if (rel && !bad.some((i) => i.title === rel)) body.append(h("p.small", [rel, str(week && week.detail)].filter(Boolean).join(" ")));
  body.append(statusFold("Each part's last run", "", deskList(model.deskRows()), h("p.small", "Amber is late, red failed.")));
  if (ds) body.append(statusFold("Computer models", modelsWord(ds), ...modelRows(ds, w.tz)));
  if (c) body.append(h("p.small", "Checked " + when(c.issued_utc, w.tz) + (isStale(c) ? " · this check is old" : "") + ". Times are " + tzName(w.tz) + "."));
  openSheet("Status", body);
}

const modelsWord = (ds) => ds.all ? "all current" : ds.models.filter((m) => m.status === "current").length + " of " + ds.models.length + " current";
function runWord(utc, tz) { return utc ? when(utc, tz) + " run" : "none yet"; }
/** Each model's newest run held against the newest one out, in its groups. */
function modelRows(ds, tz) {
  const out = [];
  for (const g of ds.groups.length ? ds.groups : [{ key: null, title: "Models" }]) {
    const rows = ds.models.filter((m) => !g.key || m.group === g.key);
    if (!rows.length) continue;
    out.push(h("div.eyebrow", plainWhat(g.title)));
    for (const m of rows) {
      const tone = DATA_TONE[m.status] || "grey";
      out.push(h("div.data-row", { "data-model": str(m.id), "data-status": str(m.status) }, h("span.dot." + tone),
        h("div.data-name", h("div.q", str(m.label)),
          h("div.small", "Have: " + runWord(m.have_utc, tz) + (m.status === "behind" && m.expected_utc ? " · newer out: " + runWord(m.expected_utc, tz) : ""))),
        h("span.tag.tone-" + (tone === "grey" ? "blue" : tone), m.status === "current" ? "Current" : m.status === "behind" ? "Behind" : "No record")));
    }
  }
  if (ds.desk) out.push(h("p.small", "The forecasters last met " + when(ds.desk.run_utc, tz) + ". Models pulled for a meeting are only as new as the last one."));
  return out;
}

/** One desk notice (model.notices), as a compact card on Plans. */
function noticeCard(n, tz) {
  return h("div.card.tone.tone-" + n.tone + ".notice", { "data-kind": n.kind },
    h("div.between", h("b.notice-t", n.title), h("span.small", shortWhen(n.at, tz))), n.why ? h("p.small", n.why) : null);
}
function noticeList(ns, tz) { const l = h("div.stack.notices"); for (const n of ns) l.append(noticeCard(n, tz)); return l; }
