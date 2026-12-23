/* ------------------------------------------------------------------ the 3D sky (#column-<key>)
 * The 3D view itself (app/src/column3d.js), its hours, layers and checks are the live ones, untouched. Here the picture fills
 * the page edge to edge on the evening-blue ground, the answer on top of it, and the readings sit on the sheet. */
const lsLiveColumn = VIEWS.column;
VIEWS.column = (key) => {
  const node = lsLiveColumn(key), title = node.querySelector(".col-title"), part = (s) => node.querySelector(":scope > " + s), answer = part(".col-answer"), host = part(".col-host"), panel = part(".col-panel");
  const where = columnFor({ key: str(key) }), plan = where && str(where.p.case) && model.plan(str(where.p.case)), back = plan ? ["#plan-" + plan.id, "Plan"] : ["#dashboard", "Today"];
  const sky = h("div.ls-colsky", h("div.ls-hero-top", h("a.ls-back", { href: back[0] }, icon("back", 22), back[1])), h("h1.col-title", title.textContent), part(".col-alert"), answer || null, host || null, part(".empty"));
  return h("div.ls-page.pg-column.column-view", sky, h("div.ls-sheet", panel || null));
};
