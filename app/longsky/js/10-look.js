const lsWide = () => window.matchMedia("(min-width: 900px)").matches;
const lsStill = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const LS_CLASSIC = Object.assign({}, VIEWS);                  // each screen as it was: what shows if the new one ever fails (90-frame.js)

/** One of the redrawn birds (app/longsky/birds, inlined by the build). */
function lsBird(name, size) { const b = LS_BIRDS[name] || LS_BIRDS.bluebird; return art(b.art, b.box, size); }

Object.assign(ICONS, {
  dashboard: '<path d="M3 17.5h18M6 21h12"/><path d="M6.500 17.500a5.500 5.500 0 0 1 11 0z" fill="currentColor"/><path d="M12 5.500V8M4.600 9.600l1.700 1.600M19.400 9.600l-1.700 1.600"/>',
  plans: '<path d="M4 20c3-1.500 4.500-5 8-5s4-3.500 8-5" stroke-dasharray="2.600 3"/><path d="M8 3.200a4 4 0 0 1 4 4c0 2.700-4 6.600-4 6.600S4 9.900 4 7.200a4 4 0 0 1 4-4z" fill="currentColor"/>',
  briefings: '<path d="M20.500 3.500C12 4 6 9 5.500 18.500 13 18 19.500 13 20.500 3.500z" fill="currentColor"/><path d="M3.500 20.500l4-4"/>',
  storms: '<path d="M3 20c6-1 9.500-4 11.500-9" stroke-dasharray="0.100 3.600"/><path d="M14.500 11 17 4.500"/><circle cx="14.500" cy="11" r="2.600" fill="currentColor"/>',
  public: '<circle cx="8.500" cy="8" r="3.200" fill="currentColor"/><path d="M2.500 19.500a6 6 0 0 1 12 0"/><path d="M15 5a3.200 3.200 0 0 1 0 6M17 14a6 6 0 0 1 4.500 5.500"/>',
  scorecard: '<circle cx="12" cy="12" r="8.500"/><circle cx="12" cy="12" r="3.200" fill="currentColor"/>',
  kville: '<path d="M12 5L3 20h18z"/><path d="M12 11l-4.500 9h9z" fill="currentColor"/><path d="M12 5l1.500-2M12 5l-1.500-2"/>',
  camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.500"/>',
  layers: '<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 12.500l9 5 9-5M3 17l9 5 9-5"/>',
  pen: '<path d="M4 20l1-5L16 4l4 4L9 19z"/><path d="M13.5 6.5l4 4"/>',
  send: '<path d="M12 19V5.500M6 11l6-6 6 6"/>',
  flood: '<path d="M5 11l7-6.500 7 6.500v3.200H5z" fill="currentColor"/><path d="M3 17.500c1.500-1.300 3-1.300 4.500 0s3 1.300 4.500 0 3-1.300 4.500 0 3 1.300 4.500 0M3 21c1.500-1.300 3-1.300 4.500 0s3 1.300 4.500 0 3-1.300 4.500 0 3 1.300 4.500 0"/>',
  wind: '<path d="M3 9h11a3 3 0 1 0-2.800-4M3 13h15.500a2.800 2.800 0 1 1-2.700 3.600M3 17h7.500a2.400 2.400 0 1 1-2.200 3.200"/>',
  rain: '<path d="M7 14.500a4.300 4.300 0 0 1-.3-8.600A5.600 5.600 0 0 1 17.400 7 3.800 3.800 0 0 1 17 14.500z" fill="currentColor"/><path d="M8.500 17.500l-1 3M12.800 17.500l-1 3M17 17.500l-1 3"/>',
  snow: '<path d="M7 13.500a4.300 4.300 0 0 1-.3-8.600A5.600 5.600 0 0 1 17.400 6 3.800 3.800 0 0 1 17 13.500z" fill="currentColor"/><path d="M8 17.300v3.400M6.500 18.200l3 1.700M9.500 18.200l-3 1.700M16 17.300v3.400M14.500 18.200l3 1.700M17.500 18.200l-3 1.700"/>',
  cold: '<path d="M9.500 13.500V5.500a2.500 2.500 0 0 1 5 0v8a4.300 4.300 0 1 1-5 0z"/><circle cx="12" cy="17" r="2.200" fill="currentColor"/>',
  alert: '<path d="M12 4L2.500 20.500h19z"/><path d="M12 10v5M12 17.600v.2"/>',
  sky: '<path d="M2.500 12S6 6 12 6s9.500 6 9.500 6-3.500 6-9.500 6-9.500-6-9.500-6z"/><circle cx="12" cy="12" r="3" fill="currentColor"/>',
  back: '<path d="M15 5.500L8.500 12 15 18.500"/>', chevron: '<path d="M9 5.500l6.500 6.500L9 18.500"/>',
  play: '<path d="M8 5l11 7-11 7z" fill="currentColor"/>', stop: '<rect x="6.500" y="6.500" width="11" height="11" rx="1.500" fill="currentColor"/>',
});

function lsStatus(tone, text) { return h("span.ls-stat." + tone, h("span.ls-dot", { "aria-hidden": "true" }), text); }
