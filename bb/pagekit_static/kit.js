/* Small helpers for the kit's data. Optional. Load before your own script: <script src="kit/kit.js"></script> */
const kit = {
  load: (name) => fetch("kit/" + name).then((r) => (r.ok ? r.json() : null)).catch(() => null),
  image: (name) => new Promise((done) => { const i = new Image(); i.onload = () => done(i); i.onerror = () => done(null); i.src = kit.src(name); }),
  src: (name) => (window.KIT_FILES && window.KIT_FILES[name]) || "kit/" + name,
  /** Longitude and latitude to 0..1 across and down a map whose box is [west, east, south, north]. */
  xy: (box, lon, lat) => [(lon - box[0]) / (box[1] - box[0]), (box[3] - lat) / (box[3] - box[2])],
  /** Every frame of one map in frames.json: at(step, col, row) is the value; paint(step, colour) is a canvas of one step,
   *  where colour(value) gives [r, g, b, a] in 0..255. Draw that canvas stretched over the map: it blurs smoothly. */
  async frames(doc, key) {
    const m = doc && doc.maps[key], img = m && (await kit.image(m.file));
    if (!img) return null;
    const c = document.createElement("canvas"), n = doc.ends_utc.length, w = doc.cols, h = doc.rows;
    c.width = w; c.height = h * n;
    const x = c.getContext("2d", { willReadFrequently: true }); x.drawImage(img, 0, 0);
    const px = x.getImageData(0, 0, w, h * n).data, at = (s, i, j) => px[((s * h + j) * w + i) * 4] * m.each;
    return { steps: n, at, paint(s, colour) {
      const o = document.createElement("canvas"); o.width = w; o.height = h;
      const g = o.getContext("2d"), im = g.createImageData(w, h);
      for (let j = 0, k = 0; j < h; j++) for (let i = 0; i < w; i++, k += 4) im.data.set(colour(at(s, i, j)), k);
      g.putImageData(im, 0, 0); return o;
    } };
  },
  /** "Fri 3 pm" in the place's own time. */
  when: (utc, tz, day = true) => new Intl.DateTimeFormat("en-US", { timeZone: tz, hour: "numeric", ...(day ? { weekday: "short" } : {}) }).format(new Date(utc)).replace(",", "").replace("AM", "am").replace("PM", "pm"),
};
