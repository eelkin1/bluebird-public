/* ------------------------------------------------------------------ desktop rail: the status line and the open case */
function renderRail() {
  const box = $("rail-desk");
  box.replaceChildren(h("div.card.rail-card", statusLine()));
  const sub = $("rail-sub"), r = state.route;
  sub.replaceChildren();
  if (r.tab === "briefings" && r.arg) {
    const b = model.briefing(r.arg.split("--").pop());
    if (b) sub.append(h("a", { href: "#briefing-" + b.id }, b.question.length > 34 ? b.question.slice(0, 32) + "…" : b.question));
  }
}
