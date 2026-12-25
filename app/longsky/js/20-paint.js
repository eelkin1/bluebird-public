/* ------------------------------------------------------------------ the painted sky
 * One picture of the week made from the place's hourly steps: sky color from the sun's height there, cloud from the
 * steps' cloud cover (cover p covers p of the picture), grey and streaks from the share of model runs with rain, flakes
 * from the share with snow, stars where it is dark and clear. A drawing: it glides between the 3-hourly steps, and every
 * number and label on top of it stays on the steps themselves. */
const lsHex = (s) => [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16));
const lsClamp = (v, a, b) => Math.max(a, Math.min(b, v));
function lsInterp(x, xs, ys) {
  if (x <= xs[0]) return ys[0];
  for (let i = 1; i < xs.length; i++) if (x <= xs[i]) return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1]);
  return ys[ys.length - 1];
}
// clear-sky [sun's height in degrees, overhead, near the horizon]; the morning and the evening have their own colors
const LS_DAWN = [[-29, "#071230", "#152a5a"], [-17.5, "#0a1638", "#22386e"], [-6.7, "#27407f", "#c98a94"], [-0.5, "#4d7cc4", "#ffc08a"], [10, "#3d86dc", "#bfe0fb"], [24, "#2f7fe0", "#a9d6fb"]];
const LS_DUSK = [[-29, "#0a1739", "#1c3266"], [-17, "#142559", "#4a4a8c"], [-7.5, "#2b3f82", "#d9718a"], [-0.9, "#3a5ba6", "#ff9a5e"], [4.5, "#3f6fc0", "#ffd9a0"], [13, "#3a80d8", "#cfe3f2"], [24, "#2f7fe0", "#a9d6fb"]];
const lsRamp = (keys) => { const e = keys.map((k) => k[0]), ch = [1, 2].map((j) => { const c = keys.map((k) => lsHex(k[j])); return [0, 1, 2].map((i) => c.map((v) => v[i])); });
  return (el) => ch.map((c) => c.map((ys) => lsInterp(el, e, ys))); };
const lsMorning = lsRamp(LS_DAWN), lsEvening = lsRamp(LS_DUSK);

/** Everything the picture needs at one moment: {el, L: daylight 0-1, warm: sunset light, zen, hor, cloud, rain, snow, gust, temp}. */
function lsMoment(p, t) {
  const { lat, lon } = lsPart(p, t).p, s = p.steps, T = p.__t || (p.__t = s.map((x) => Date.parse(x[0])));
  const at = (f) => lsInterp(t, T, p["__" + f] || (p["__" + f] = s.map({ temp: (x) => x[1][1], gust: (x) => x[2][1], cloud: (x) => x[3] / 100, rain: (x) => x[4] || 0, snow: (x) => x[5] || 0 }[f])));
  const el = sunElevation(t, lat, lon), climb = (sunElevation(t + 10 * 60000, lat, lon) - sunElevation(t - 10 * 60000, lat, lon)) * 3;      // degrees an hour
  // morning's colors and evening's cross over slowly around noon and midnight, so the sky never steps
  const q = lsClamp(0.5 + climb / (10.5 * Math.max(0.05, Math.cos(lat * Math.PI / 180))), 0, 1), rising = climb > 0, m = lsMorning(el), e = lsEvening(el), [zen, hor] = [0, 1].map((i) => lsMix(e[i], m[i], q));
  return { el, L: lsInterp(el, [-10, -1, 9], [0.03, 0.35, 1]), warm: rising ? 0 : Math.exp(-(((el - 0.5) / 5) ** 2)), zen, hor, cloud: at("cloud"), rain: at("rain"), snow: at("snow"), gust: at("gust"), temp: at("temp") };
}
function lsRandom(seed) { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
/** Soft cloud noise (0-1), `sx` by `sy` pixels a blob, several sizes on top of each other. */
function lsNoise(w, hh, sx, sy, seed, octaves) {
  const out = new Float32Array(w * hh), rnd = lsRandom(seed), cub = (f) => [((-0.5 * f + 1) * f - 0.5) * f, (1.5 * f - 2.5) * f * f + 1, ((-1.5 * f + 2) * f + 0.5) * f, (0.5 * f - 0.5) * f * f];
  let a = 1;
  for (let k = 0; k < octaves; k++, a *= 0.52) {
    const gw = Math.max(2, Math.ceil(w / sx * 2 ** k)) + 3, gh = Math.max(2, Math.ceil(hh / sy * 2 ** k)) + 3, g = new Float32Array(gw * gh), row = new Float32Array(w * gh);
    for (let i = 0; i < g.length; i++) g[i] = rnd();
    for (let x = 0; x < w; x++) {
      const u = x / w * (gw - 3), i = Math.floor(u), c = cub(u - i);
      for (let y = 0; y < gh; y++) { const o = y * gw + i; row[y * w + x] = c[0] * g[o] + c[1] * g[o + 1] + c[2] * g[o + 2] + c[3] * g[Math.min(o + 3, (y + 1) * gw - 1)]; }
    }
    for (let y = 0; y < hh; y++) {
      const v = y / hh * (gh - 3), j = Math.floor(v), c = cub(v - j), r = [0, 1, 2, 3].map((n) => Math.min(j + n, gh - 1) * w), o = y * w;
      for (let x = 0; x < w; x++) out[o + x] += a * (c[0] * row[r[0] + x] + c[1] * row[r[1] + x] + c[2] * row[r[2] + x] + c[3] * row[r[3] + x]);
    }
  }
  // to even shares, so that "60% cloud" covers 60% of the picture
  const pick = []; for (let i = 0; i < out.length; i += Math.max(1, Math.floor(out.length / 4000))) pick.push(out[i]);
  pick.sort((x, y) => x - y);
  const lo = pick[0], hi = pick[pick.length - 1], N = 256, lut = new Float32Array(N + 1);
  for (let i = 0, j = 0; i <= N; i++) { const v = lo + (hi - lo) * i / N; while (j < pick.length && pick[j] < v) j++; lut[i] = j / pick.length; }
  for (let i = 0; i < out.length; i++) out[i] = lut[Math.round(lsClamp((out[i] - lo) / (hi - lo), 0, 1) * N)];
  return out;
}
const LS_CLOUD = { day: "#eef3f9", dayWet: "#566a88", night: "#33456f", nightWet: "#22304a", warm: "#ffb98c" };
for (const k of Object.keys(LS_CLOUD)) LS_CLOUD[k] = lsHex(LS_CLOUD[k]);
const lsMix = (a, b, q) => [a[0] + (b[0] - a[0]) * q, a[1] + (b[1] - a[1]) * q, a[2] + (b[2] - a[2]) * q];

/** Across the window a sunset is an inch wide: average the light over `r` columns each side so the days melt into each other. */
function lsSoften(m, r) {
  const keys = ["L", "warm", "cloud", "rain", "snow"], run = (get) => { const c = [0]; for (const x of m) c.push(c[c.length - 1] + get(x)); return (i) => { const a = Math.max(0, i - r), b = Math.min(m.length, i + r + 1); return (c[b] - c[a]) / (b - a); }; };
  const avg = Object.fromEntries(keys.map((k) => [k, run((x) => x[k])])), z = [0, 1, 2].map((j) => run((x) => x.zen[j])), o = [0, 1, 2].map((j) => run((x) => x.hor[j]));
  return m.map((_, i) => Object.assign(Object.fromEntries(keys.map((k) => [k, avg[k](i)])), { zen: z.map((f) => f(i)), hor: o.map((f) => f(i)), L: 0.3 + 0.7 * avg.L(i) }));
}
/** Paint `cv` (soft, small: the page stretches it). down: the week runs down the page and `t(y)` is the moment at a row;
 *  sideways: it runs across, `t(x)`, with cloud high up and the light near the ground. */
function lsPaint(cv, p, w, hh, opts) {
  cv.width = w; cv.height = hh;
  const g = cv.getContext("2d"), im = g.createImageData(w, hh), D = im.data, down = !opts.across, n = down ? hh : w;
  const m = Array.from({ length: n }, (_, i) => lsMoment(p, opts.t(i))), soft = down ? m : lsSoften(m, opts.soften);
  const base = lsNoise(w, hh, down ? w * 0.9 : hh, down ? opts.blob : hh * 0.34, 3, 6), tex = lsNoise(w, hh, down ? w * 0.5 : hh * 0.6, down ? opts.blob * 0.53 : hh * 0.2, 12, 5);
  const look = soft.map((x, i) => {
    const wet = lsClamp(Math.max(x.rain, x.snow * 0.45) * 1.1, 0, 1);
    let zen = x.zen, hor = x.hor;
    if (!down) { const gy = 0.75 * x.cloud ** 2, lum = 0.45 + 0.55 * x.L; zen = lsMix(lsMix(zen, [31, 71, 150], 0.5 * x.L), [95 * lum, 115 * lum, 145 * lum], gy); hor = lsMix(hor, [159 * lum, 177 * lum, 198 * lum], gy); }
    const c = lsMix(lsMix(LS_CLOUD.night, LS_CLOUD.nightWet, wet), lsMix(LS_CLOUD.day, LS_CLOUD.dayWet, wet), x.L);
    return { zen, hor, c, warm: 0.55 * x.warm * (1 - wet), wet, cut: 1 - x.cloud * (down ? 1.02 : 1.12), most: down ? 0.55 + 0.4 * x.cloud : 0.93, mix: down ? opts.mix(i) : 0 };
  });
  for (let y = 0, o = 0, q = 0; y < hh; y++) for (let x = 0; x < w; x++, o += 4, q++) {
    const k = look[down ? y : x], v = down ? k.mix : (y / hh) ** 1.25;
    let r = k.zen[0] + (k.hor[0] - k.zen[0]) * v, gg = k.zen[1] + (k.hor[1] - k.zen[1]) * v, b = k.zen[2] + (k.hor[2] - k.zen[2]) * v;
    const fall = down ? 0 : lsClamp((Math.abs(y / hh - 0.2) - 0.11) / 0.24, 0, 1.4) * 0.95;
    let d = lsClamp((base[q] - k.cut - fall) / 0.27, 0, 1);
    if (d > 0) {
      d = d * d * (3 - 2 * d) * k.most;
      const sh = 0.8 + 0.34 * tex[q], c = k.c, wm = k.warm;
      r += (Math.min(255, c[0] * sh) * (1 - wm) + LS_CLOUD.warm[0] * wm - r) * d; gg += (Math.min(255, c[1] * sh) * (1 - wm) + LS_CLOUD.warm[1] * wm - gg) * d; b += (Math.min(255, c[2] * sh) * (1 - wm) + LS_CLOUD.warm[2] * wm - b) * d;
    }
    D[o] = r; D[o + 1] = gg; D[o + 2] = b; D[o + 3] = 255;
  }
  g.putImageData(im, 0, 0);
  return m;
}
/** The crisp layer over it: stars, rain streaks and flakes, `density` drawn pixels a page pixel. */
function lsWeatherLayer(cv, p, w, hh, density, momentAt) {
  cv.width = Math.round(w * density); cv.height = Math.round(hh * density);
  const g = cv.getContext("2d"), rnd = lsRandom(7); g.scale(density, density); g.lineCap = "round";
  for (let i = Math.round(w * hh / 700); i > 0; i--) {
    const x = rnd() * w, y = rnd() * hh, m = momentAt(x, y), v = (1 - m.L) ** 3 * Math.max(0, 1.05 - m.cloud) * m.hush * rnd() ** 2;
    if (v > 0.03) { g.fillStyle = `rgba(255,255,255,${Math.min(1, v * 1.2).toFixed(2)})`; g.fillRect(x, y, 1.1, 1.1); }
  }
  for (let i = Math.round(w * hh / 230); i > 0; i--) {
    const x = rnd() * w, y = rnd() * hh, m = momentAt(x, y), q = rnd(), snow = m.snow > m.rain;
    if (q > (snow ? m.snow : m.rain) ** 1.6 * m.fall) continue;
    g.fillStyle = g.strokeStyle = `rgba(222,236,255,${(0.14 + 0.32 * rnd()).toFixed(2)})`;
    if (snow) { g.beginPath(); g.arc(x, y, 0.8 + 1.3 * rnd(), 0, 7); g.fill(); continue; }
    const l = 8 + 17 * rnd(), k = Math.min(0.75, m.gust * 2.237 / 62); g.lineWidth = rnd() < 0.6 ? 0.6 : 1.1;
    g.beginPath(); g.moveTo(x, y); g.lineTo(x - l * k, y + l); g.stroke();
  }
}
/** How light the painted picture is behind a box (0-255), so words on it can pick dark or white ink. */
function lsShade(cv, x, y, w, hh) {
  if (!cv.width || !cv.height) return 60;
  const X = lsClamp(Math.round(x * cv.width), 0, cv.width - 1), Y = lsClamp(Math.round(y * cv.height), 0, cv.height - 1);
  const W = lsClamp(Math.round(w * cv.width), 1, cv.width - X), H = lsClamp(Math.round(hh * cv.height), 1, cv.height - Y), d = cv.getContext("2d").getImageData(X, Y, W, H).data;
  let s = 0; for (let i = 0; i < d.length; i += 4) s += 0.3 * d[i] + 0.59 * d[i + 1] + 0.11 * d[i + 2];
  return s / (d.length / 4);
}
