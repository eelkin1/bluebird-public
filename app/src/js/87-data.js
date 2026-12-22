const DATA_TONE = { current: "green", behind: "amber", unknown: "grey" };

/** The compact bar: one segment per model, green when current; tap for the breakdown. */
function dataBar(ds, tz, compact, here) {
  if (!ds) return h("a.data-bar.none", { href: "#data" }, h("span.small", "Data status arrives with the next hourly check."));
  const segs = h("span.db-segs", { "aria-hidden": "true" });
  for (const m of ds.models) segs.append(h("span.db-seg." + (DATA_TONE[m.status] || "grey"), { title: str(m.label) }));
  const n = ds.models.length, ok = ds.models.filter((m) => m.status === "current").length;
  const head = ds.all ? "All model data current" : ok + " of " + n + " models current";
  // On the data screen itself the bar is a picture, not a link to the screen it sits on (step 1 F2 1.1).
  return h((here ? "div" : "a") + ".data-bar" + (ds.all ? ".all" : "") + (compact ? ".compact" : ""), here ? { "aria-label": head } : { href: "#data", "aria-label": head + ". Open the data status" },
    h("span.db-top", h("span.db-title", head), h("span.db-go", compact ? "" : "Details ›")), segs,
    !compact && ds.desk ? h("span.small.db-desk", "Desk last ran " + when(ds.desk.run_utc, tz)) : null);
}

function runWord(utc, tz) { return utc ? when(utc, tz) + " run" : "none yet"; }

/** One desk notice (model.notices), as a compact card. */
function noticeCard(n, tz) {
  return h("div.card.tone.tone-" + n.tone + ".notice", { "data-kind": n.kind },
    h("div.between", h("b.notice-t", n.title), h("span.small", shortWhen(n.at, tz))), n.why ? h("p.small", n.why) : null);
}
function noticeList(ns, tz) { const l = h("div.stack.notices"); for (const n of ns) l.append(noticeCard(n, tz)); return l; }

VIEWS.data = () => {
  const w = model.where(), ds = model.dataStatus();
  const root = h("div.datas");
  root.append(h("div.between.knows-top", h("a.back", { href: "#dashboard" }, "‹ Dashboard"), h("span.eyebrow", "Data status")));
  root.append(h("h1.title-xl.knows-title", "Model data"));
  if (!ds) { root.append(quiet("The data status arrives with the next hourly check.", "heron")); return root; }
  root.append(h("div.card.tone.tone-" + (ds.all ? "green" : "amber") + ".data-head",
    h("div.data-big", h("span.dot." + (ds.all ? "green" : "amber")), h("span", ds.all ? "All model data is current" : ds.line)),
    dataBar(ds, w.tz, true, true),
    h("p.small", "Checked " + when(ds.checked, w.tz) + (ds.stale ? " · this check is old" : "") +
      (ds.refresh ? " · hourly refresh last ran " + when(ds.refresh, w.tz) : ""))));
  // The desk
  const desk = h("div.card.data-desk", h("div.eyebrow.ink", "The forecasters"));
  if (ds.desk) {
    desk.append(h("p", "Last full desk run: ", h("b", when(ds.desk.run_utc, w.tz))));
    if (str(ds.desk.question)) desk.append(h("p.small", "“" + cap(str(ds.desk.question)) + "”",
      model.briefing(str(ds.desk.case)) ? [" · ", h("a", { href: "#briefing-" + str(ds.desk.case) }, "Open briefing")] : null));
  } else desk.append(h("p.small", "No full desk run on record yet."));
  if (ds.briefing) {
    const b = ds.briefing;
    desk.append(h("p.data-brief", "Last briefing delivered: ", h("b", when(b.delivered_utc, w.tz)), b.by === "code" ? " (code's answer; the team didn't finish)" : ""));
    const same = ds.desk && str(ds.desk.case) === str(b.case);  // the same briefing gets one link, not two
    desk.append(h("p.small", "“" + cap(str(b.question)) + "”", !same && model.briefing(str(b.case)) ? [" · ", h("a", { href: "#briefing-" + str(b.case) }, "Open briefing")] : null));
  }
  const nx = model.schedule().next[0];
  if (nx) desk.append(h("p.small", "Next: " + str(nx.what).toLowerCase() + ", " + when(nx.at_utc, w.tz)));
  root.append(desk);
  const ns = model.notices();
  if (ns.length) { root.append(h("div.sect-plain", h("h2", "Desk notices"))); root.append(noticeList(ns, w.tz)); }
  // By model, in its groups
  for (const g of ds.groups.length ? ds.groups : [{ key: null, title: "Models" }]) {
    const rows = ds.models.filter((m) => !g.key || m.group === g.key);
    if (!rows.length) continue;
    root.append(h("div.sect-plain", h("h2", str(g.title)), h("span.tag.tone-" + (g.all_current ? "green" : "amber"), g.all_current ? "current" : "not all current")));
    const list = h("div.card.data-list");
    for (const m of rows) {
      const tone = DATA_TONE[m.status] || "grey";
      list.append(h("div.data-row", { "data-model": str(m.id), "data-status": str(m.status) },
        h("span.dot." + tone),
        h("div.data-name", h("div.q", str(m.label)),
          h("div.small", "Have: " + runWord(m.have_utc, w.tz) + (m.status === "behind" && m.expected_utc ? " · newer out: " + runWord(m.expected_utc, w.tz) : ""))),
        h("span.tag.tone-" + (tone === "grey" ? "blue" : tone), m.status === "current" ? "Current" : m.status === "behind" ? "Behind" : "No record")));
    }
    root.append(list);
  }
  root.append(h("p.small.data-foot", "“Newer out” is when that model's next run should be published (measured delays). Models pulled when the desk runs are only as new as the last desk run."));
  return root;
};
