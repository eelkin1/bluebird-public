/* ------------------------------------------------------------------ desktop rail: the desk box and the open case */
function renderRail() {
  const box = $("rail-desk");
  const p = payload("ops/health/now"), ok = card("ops/health/now") ? !!p.ok : null;
  box.replaceChildren(h("div.card.rail-card",
    h("div.between", h("span.eyebrow", { style: { color: "var(--ink)" } }, "Desk"),
      h("span.tag." + (ok === null ? "tone-blue" : ok ? "tone-green" : "tone-amber"), ok === null ? "…" : ok ? "OK" : "Check")),
    dataBar(model.dataStatus(), model.where().tz, true), deskList(model.deskRows())));
  const sub = $("rail-sub"), r = state.route;
  sub.replaceChildren();
  if (r.tab === "briefings" && r.arg) {
    const b = model.briefing(r.arg.split("--").pop());
    if (b) sub.append(h("a", { href: "#briefing-" + b.id }, b.question.length > 34 ? b.question.slice(0, 32) + "…" : b.question));
  }
}
