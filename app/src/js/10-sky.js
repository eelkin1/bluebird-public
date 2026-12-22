const HOME = { lat: 36.0, lon: -78.94, tz: ET, place: "Durham" };

function here() {
  const c = card("now/where/here"), p = whereSet(c) || obj(c && c.payload);
  return {
    place: str(p.place) || HOME.place, tz: str(p.tz) || HOME.tz,
    lat: isNum(p.lat) ? p.lat : HOME.lat, lon: isNum(p.lon) ? p.lon : HOME.lon,
    sun: obj(p.sun), fresh: !!c && !p.tapped && Date.now() - Date.parse(c.issued_utc) < 3 * 3600e3, card: c, p,
  };
}

/** Solar elevation in degrees (NOAA's low-precision formulas; good to a fraction of a degree). */
function sunElevation(t, lat, lon) {
  const d = (t - Date.UTC(2000, 0, 1, 12)) / 864e5;
  const g = (357.529 + 0.98560028 * d) * Math.PI / 180;
  const q = 280.459 + 0.98564736 * d;
  const L = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * Math.PI / 180;
  const e = (23.439 - 0.00000036 * d) * Math.PI / 180;
  const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L));
  const dec = Math.asin(Math.sin(e) * Math.sin(L));
  const gmst = (18.697374558 + 24.06570982441908 * d) % 24;
  const ha = ((gmst * 15 + lon) * Math.PI / 180) - ra;
  const la = lat * Math.PI / 180;
  return Math.asin(Math.sin(la) * Math.sin(dec) + Math.cos(la) * Math.cos(dec) * Math.cos(ha)) * 180 / Math.PI;
}
/** Minutes since local midnight in a zone, and that midnight as a UTC ms. */
function localMinutes(t, tz) {
  const parts = {};
  try {
    for (const x of new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit",
      day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).formatToParts(new Date(t))) parts[x.type] = x.value;
  } catch (e) { return localMinutes(t, ET); }
  const mins = +parts.hour * 60 + +parts.minute + +parts.second / 60;
  return { mins, midnight: t - mins * 60000 };
}
/** dawn/sunrise/sunset/dusk (ms) for the local day containing t, found by scanning the elevation. */
function computeSun(t, lat, lon, tz) {
  const { midnight } = localMinutes(t, tz);
  const out = {};
  let prev = sunElevation(midnight, lat, lon);
  for (let m = 5; m <= 1440; m += 5) {
    const tt = midnight + m * 60000, e = sunElevation(tt, lat, lon);
    const cross = (lvl, up, dn) => {
      if (prev < lvl && e >= lvl && !(up in out)) out[up] = tt - 300000 * (e - lvl) / (e - prev);
      if (prev >= lvl && e < lvl && !(dn in out)) out[dn] = tt - 300000 * (lvl - e) / (prev - e);
    };
    cross(-6, "dawn", "dusk"); cross(-0.833, "sunrise", "sunset");
    prev = e;
  }
  return out;
}
function sunTimes() {
  const w = here(), s = w.sun, t = Date.now();
  const ms = (k) => Date.parse(s[k]);
  if (w.fresh && ["dawn", "sunrise", "sunset", "dusk"].every((k) => isFinite(ms(k)))) {
    const day = { dawn: ms("dawn"), sunrise: ms("sunrise"), sunset: ms("sunset"), dusk: ms("dusk"), source: "card" };
    if (t - day.dusk < 18 * 3600e3 && day.dawn - t < 18 * 3600e3) return day;
  }
  if (s.polar === "night" || s.polar === "day") return { polar: s.polar, source: "card" };
  return Object.assign(computeSun(t, w.lat, w.lon, w.tz), { source: "computed" });
}
function skyNow() {
  const o = store.get("sky");
  if (o === "day" || o === "night") return o;
  const s = sunTimes(), t = Date.now();
  if (s.polar) return s.polar === "night" ? "night" : "day";
  if (!isFinite(s.dawn) || !isFinite(s.dusk)) {
    const e = sunElevation(t, here().lat, here().lon);
    return e < -6 ? "night" : "day";
  }
  return t >= s.dawn && t < s.dusk ? "day" : "night";
}
function applySky() {
  const sky = skyNow();
  if (sky !== state.sky || document.documentElement.dataset.sky !== sky) {
    state.sky = sky;
    document.documentElement.dataset.sky = sky;
  }
}

function skyTape() {
  const w = here(), s = sunTimes(), t = Date.now();
  const { mins, midnight } = localMinutes(t, w.tz);
  const at = (ms) => Math.max(0, Math.min(100, (ms - midnight) / 864e5 * 100)); // % of the day
  const pc = (ms) => (isFinite(ms) ? at(ms) : null);
  const dawn = pc(s.dawn), rise = pc(s.sunrise), set = pc(s.sunset), dusk = pc(s.dusk);
  let grad;
  if (s.polar === "day") grad = "linear-gradient(90deg, #8fc0f2, #6fb0f5, #8fc0f2)";
  else if (s.polar === "night" || dawn == null || dusk == null) grad = "linear-gradient(90deg, #0c1a3c, #13285a, #0c1a3c)";
  else {
    const noon = (rise + set) / 2;
    grad = `linear-gradient(90deg, #0c1a3c 0%, #13285a ${dawn.toFixed(1)}%, #e9a27a ${rise.toFixed(1)}%, #8fc0f2 ${((rise + noon) / 2).toFixed(1)}%, #6fb0f5 ${noon.toFixed(1)}%, #8fc0f2 ${((noon + set) / 2).toFixed(1)}%, #f0a06b ${set.toFixed(1)}%, #2a3f78 ${dusk.toFixed(1)}%, #0c1a3c ${Math.min(100, dusk + 8).toFixed(1)}%, #0c1a3c 100%)`;
  }
  const nowPct = mins / 1440 * 100;
  const strip = h("div.tape-strip", { style: { background: grad } });
  for (let hr = 0; hr <= 24; hr += 3) strip.append(h("span.tick" + (hr % 6 === 0 ? ".major" : ""), { style: { left: (hr / 24 * 100) + "%" } }));
  strip.append(h("span.caret", { style: { left: nowPct.toFixed(2) + "%" } }), h("span.now", { style: { left: nowPct.toFixed(2) + "%" } }));
  const labels = h("div.tape-labels");
  for (const [hr, l] of [[0, "12 am"], [6, "6 am"], [12, "noon"], [18, "6 pm"], [24, "12 am"]])
    labels.append(h("span", { style: { left: (hr / 24 * 100) + "%" }, class: hr === 0 ? "first" : hr === 24 ? "last" : "" }, l));
  const foot = h("div.tape-foot",
    h("span", isFinite(s.sunrise) ? "Sunrise " + clock(new Date(s.sunrise), w.tz) : ""),
    h("span", isFinite(s.sunset) ? "Sunset " + clock(new Date(s.sunset), w.tz) : ""),
    h("span.ink", "Now " + clock(new Date(t), w.tz)));
  return h("div.tape", { role: "img", "aria-label": `Today's sky in ${w.place}: it is ${state.sky === "night" ? "dark" : "light"} now, ${clock(new Date(t), w.tz)}.` }, strip, labels, foot);
}

/** Phone masthead: logo (opens What Bluebird knows), desk pill, and the rule line under it. */
function masthead(left, right) {
  const w = here();
  return h("div.masthead",
    h("div.mast",
      h("a.brand", { href: "#knows", "aria-label": "What Bluebird knows" }, h("span.logo", bird("logo")), h("span.word", "Bluebird")),
      deskPill()),
    h("div.rule.phone", h("span", left != null ? left : w.place + " · " + longDay(nowDate(), w.tz)), h("span.clock", right != null ? right : clock(nowDate(), w.tz))));
}
