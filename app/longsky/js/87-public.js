// ------------------------------------------------------------------ Public Dashboard (#public): a tab only the owner's own copy has
/* `own_tab` in config/longsky.yaml names a folder that draws it (`lsOwnTab`, built in by bb/pagebuild.py as LS_TAB). No folder, no tab. */
const PUB = { host: null, end: null };
function lsPublicTab() {
  document.querySelector('#tabs a[data-tab="scorecard"]').after(h("a", { href: "#public", "data-tab": "public" }, h("span.ic", { "data-icon": "public" }), h("span.lb", "Public Dashboard"), h("span.bar")));
  VIEWS.public = () => h("div.pg-public", lsWide() ? null : h("div.ls-top", lsBrand(), lsStatusButton()), h("h1.sr", "Public Dashboard"), h("div", { id: "public-page", "data-keep": "public" }));
}
if (LS_TAB) lsPublicTab();
function lsPublicShow() {
  const host = $("public-page"); if (host === PUB.host) return;
  if (PUB.end) PUB.end(); PUB.host = host; PUB.end = host ? lsOwnTab(host) : null;
}
