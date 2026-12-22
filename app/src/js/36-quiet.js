/* ------------------------------------------------------------------ Quiet states and small bird moments
 * Loading, empty, offline: a bird on a wire and one plain line, never a blank screen. Motion stays small and
 * stops entirely when the viewer asks for reduced motion (the stylesheet turns every animation off).
 */
/** An empty state: a perched bird and the line. */
function quiet(text, birdName, extra) {
  return h("div.quiet", h("div.quiet-art", h("span.quiet-wire"), h("span.quiet-bird", bird(birdName || "bluebird", 40))), h("p", text), extra || null);
}
/** Before the first cards arrive: the bird crossing the sky and three soft placeholder cards. */
function loadingView() {
  return h("div.loading-view", { "aria-busy": "true" },
    h("div.glide", h("span.glide-bird", bird("bluebird", 34))),
    h("p.loading-line", "Reading the desk…"),
    h("div.skel", h("i.l1"), h("i.l2"), h("i.l3")), h("div.skel", h("i.l1"), h("i.l2")), h("div.skel", h("i.l1"), h("i.l3")));
}
/** Offline: say so once, keep showing what the page has. */
/** The private preview (built with --preview) says so on every screen, with the day its cards were copied. */
function previewNote() {
  if (!BB_PREVIEW) return null;
  return h("div.card.tone.tone-blue.preview-note", { role: "note" },
    "Preview: cards copied " + BB_PREVIEW + ". Asking the team is off here until the new app goes live.");
}
function offlineNote() {
  if (navigator.onLine !== false) return null;
  return h("div.card.tone.tone-amber.offline", { role: "status" }, "You're offline. This is what the page had; it catches up when you're back.");
}
window.addEventListener("online", () => render(false));
window.addEventListener("offline", () => render(false));
/** A small hop of the logo bird when something new lands. */
function hopLogo() {
  for (const l of document.querySelectorAll(".logo, #rail .brand svg")) { l.classList.remove("hop"); void l.getBoundingClientRect(); l.classList.add("hop"); }
}
