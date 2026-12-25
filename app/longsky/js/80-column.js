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

/* The ground under that sky is the place's own (bb/land.py): `land-` is fine near the spot, `box-` is 150 km wide and `far-`
 * lies under the wider area. The 3D view asks for the height and the water at a point on Earth and does the rest. */
/** One baked square, ready to read at a point: [metres, share of water, how far inside the square it is in km], or null outside. */
function lsGridAt(g, lat0, lon0) {
  lsOpenGrid(g); const { n, km, m, sea } = g, cos = Math.max(0.05, Math.cos(lat0 * Math.PI / 180));
  return (lat, lon) => {
    const x = (((lon - lon0 + 540) % 360) - 180) * cos * 111.2, y = (lat0 - lat) * 111.2, inside = km / 2 - Math.max(Math.abs(x), Math.abs(y)); if (inside < 0) return null;
    const u = Math.min(n - 1.001, (x / km + 0.5) * (n - 1)), v = Math.min(n - 1.001, (y / km + 0.5) * (n - 1)), i = u | 0, j = v | 0, a = u - i, b = v - j, k = j * n + i, mix = (q) => (q[k] * (1 - a) + q[k + 1] * a) * (1 - b) + (q[k + n] * (1 - a) + q[k + n + 1] * a) * b, w = mix(sea);
    return [w > 0.99 ? 0 : mix(m) / (1 - w), w, inside];      // water is 0 m in the file: a shore cell keeps its land's height
  };
}
/** Several squares as one, the finest first; each fades into the next over its last 2 km. */
function lsGridsAt(list) {
  return (lat, lon) => { let left = 1, m = 0, w = 0, any = 0; for (const f of list) { const q = f(lat, lon); if (!q) continue; const s = f === list[list.length - 1] ? left : left * Math.min(1, q[2] / 2); m += q[0] * s; w += q[1] * s; any += s; left -= s; if (left < 0.001) break; } return any > 0 ? [m / any, w / any] : null; };
}
async function columnGround(key, scene, wider) {
  const at = obj(scene.place), spot = lsLandId(at.lat, at.lon).slice(5), docs = {};
  const read = async () => {
    await Promise.all(["land-", "box-"].concat(wider ? ["far-"] : []).filter((k) => !docs[k]).map(async (k) => { docs[k] = await lsSkyDoc(k + spot); }));
    const { "land-": l, "box-": b, "far-": f } = docs, out = {}, box = b && lsGridAt(b, b.lat, b.lon);
    if (box) {
      const fine = []; if (l) { const a = l.face * Math.PI / 180, d = l.ahead_km / 111.2, la = l.lat + d * Math.cos(a), lo = l.lon + d * Math.sin(a) / Math.max(0.05, Math.cos(l.lat * Math.PI / 180)); fine.push(lsGridAt(l.near, l.lat, l.lon), lsGridAt(l.wide, la, lo)); }
      out.local = lsGridsAt(fine.concat([box]));
    }
    if (f) out.region = lsGridsAt((box ? [box] : []).concat([lsGridAt(f, f.lat, f.lon)]));
    return out;
  };
  const done = (o) => o.local && docs["land-"] && (!wider || o.region);
  let first = {}; try { first = await read(); } catch (e) { console.warn("no land under this sky:", e.message); }
  let tries = 0; const again = async () => {      // a new place's land comes a minute or two after its sky, or with the hourly run
    if (colState.key !== key || (tries += 1) > 60) return;
    let o = {}; try { o = await read(); } catch (e) { /* next minute */ }
    if (colState.key === key && colState.handle) colState.handle.api.setLand(o);
    if (!done(o)) setTimeout(again, 60000);
  };
  if (!done(first)) setTimeout(again, 60000);
  return first;
}
