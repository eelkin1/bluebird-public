window.BBStorm = (() => {
  const K = 0.01, MI = 1.609344, clamp = (v, a, b) => Math.max(a, Math.min(b, v)), bytes = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
  const C = { sea: "#1a2026", land: "#2a3138", coast: "#61707b", line: "#4d5963", iso: "#9fb3bf", rain: ["#2f5a62", "#8fc3c4"], snow: ["#57557a", "#c6c1e6"], ring: "#a9bac5", dot: "#e6edf1", cone: "#f4dccd", air: "#cfe0e6", home: "#D2593A" };

  /** Kilometers east and north of a place on its flat map (bb/stormland.py `project`). */
  function flat(la, lo, la0, lo0) {
    const R = Math.PI / 180, p = la * R, q = la0 * R, d = (lo - lo0) * R, c = Math.acos(clamp(Math.sin(q) * Math.sin(p) + Math.cos(q) * Math.cos(p) * Math.cos(d), -1, 1)), k = 6371 * (c < 1e-9 ? 1 : c / Math.sin(c));
    return [k * Math.cos(p) * Math.sin(d), k * (Math.cos(q) * Math.sin(p) - Math.sin(q) * Math.cos(p) * Math.cos(d))];
  }
  /** Where a storm is at any moment: a smooth curve through its own six-hour positions, fading in and out at its ends. */
  function at(t, h) {
    if (!t || t.length < 2) return { x: 0, y: 0, pa: 1000, on: 0 };
    const n = t.length, a = t[0][0], b = t[n - 1][0], fade = clamp(Math.min((h - a) / 5, (b - h) / 5), 0, 1), q = clamp(h, a, b), i = clamp(Math.floor((q - a) / 6), 0, n - 2), u = (q - t[i][0]) / 6, p = (k) => t[clamp(k, 0, n - 1)];
    const cr = (c) => { const p0 = p(i - 1)[c], p1 = p(i)[c], p2 = p(i + 1)[c], p3 = p(i + 2)[c]; return 0.5 * (2 * p1 + (p2 - p0) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u * u + (3 * p1 - p0 - 3 * p2 + p3) * u * u * u); };
    return { x: cr(1), y: cr(2), pa: cr(3), on: fade * fade * (3 - 2 * fade) };
  }
  const unpack = (f) => { const r = bytes(f.r), s = bytes(f.s), R = new Float32Array(r.length), S = new Float32Array(r.length); for (let k = 0; k < r.length; k++) { R[k] = (r[k] / 28) ** 2; S[k] = R[k] * s[k] / 255; } return { P: new Int16Array(bytes(f.p).buffer), R, S, to: f.to == null ? 1e9 : f.to }; };
  const CONE = 96;                         // cells across the map on which a cone is worked out; between them it is a smooth curve
  /** How far each cell is outside a cone (100 km, below 0 inside): the cone is every circle along its middle, joined up. */
  function outside(band, km) {
    const o = new Float32Array(CONE * CONE), c = km / (CONE - 1);
    for (let y = 0; y < CONE; y++) for (let x = 0; x < CONE; x++) {
      const px = x * c - km / 2, py = km / 2 - y * c; let m = 1e9;
      for (let i = 0; i < band.length - 1; i++) { const [ax, ay, ar] = band[i], [bx, by, br] = band[i + 1], dx = bx - ax, dy = by - ay, u = clamp(((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1); m = Math.min(m, Math.hypot(px - ax - u * dx, py - ay - u * dy) - ar - u * (br - ar)); }
      o[y * CONE + x] = m * K;
    }
    return o;
  }
  /** A table's document made ready to draw: every run's path, and the views: all models together for each way, then each model's own.
   * View `m * ways + i` is way i for model m (0: all of them). */
  function prepare(d) {
    const runs = d.runs.filter((r) => r.t.length > 1).map((r) => {
      const t = r.t.map(([h, la, lo, pa]) => [h, ...flat(la, lo, d.lat, d.lon), pa]);
      return { way: r.way, model: r.centre, name: r.centre + r.member, real: t, t: t.map((q, i) => (i && i < t.length - 1 ? [q[0], (t[i - 1][1] + 2 * q[1] + t[i + 1][1]) / 4, (t[i - 1][2] + 2 * q[2] + t[i + 1][2]) / 4, q[3]] : q)) };
    });
    const span = d.fields.km + 400, models = [null, ...((d.models || []).length > 1 ? d.models.map((m) => m.model) : [])], views = [];
    models.forEach((model) => d.ways.forEach((w, i) => {
      const b = model ? (w.by || {})[model] || { runs: 0 } : w, mid = b.middle ? runs.find((r) => r.name === b.middle[0] + b.middle[1]) : null, all = views[i], same = model && mid && all.mid === mid, f = !model && d.fields.ways[i];
      views.push({ way: i, model, n: b.runs, mid, cone: b.cone || null, here: b.here || null, off: b.cone ? outside(b.cone.band, span) : null, hours: b.cone && b.middle_h != null ? [b.middle_h + b.cone.hours[0], b.middle_h + b.cone.hours[1]] : null, wx: f ? unpack(f) : same ? all.wx : null, since: 0 });
    }));
    return { runs, views, models, n: d.fields.n, km: d.fields.km, span, steps: d.fields.steps };
  }
  function weather(D, doc, now) { if (!doc || doc.n !== D.n || String(doc.steps) !== String(D.steps)) return; for (const v of D.views) { const f = v.model && !v.wx && ((doc.by || {})[v.model] || [])[v.way]; if (f) { v.wx = unpack(f); v.since = now; } } }

  /** The map, painted once: sea, land, hills, lakes, borders, coasts. */
  function mapTexture(T, m, N) {
    const cv = document.createElement("canvas"); cv.width = cv.height = N; const g = cv.getContext("2d"), s = N / m.km, X = (v) => (v / 10 + m.km / 2) * s, Y = (v) => (m.km / 2 - v / 10) * s;
    const paths = (o, close) => { const p = new Int16Array(bytes(o.p).buffer); let k = 0; g.beginPath(); for (const n of o.n) { for (let i = 0; i < n; i++, k += 2) i ? g.lineTo(X(p[k]), Y(p[k + 1])) : g.moveTo(X(p[k]), Y(p[k + 1])); if (close) g.closePath(); } };
    g.fillStyle = C.sea; g.fillRect(0, 0, N, N); paths(m.land, true); g.fillStyle = C.land; g.fill("evenodd");
    const n = m.hills.n, h = new Int8Array(bytes(m.hills.h).buffer), sm = document.createElement("canvas"); sm.width = sm.height = n; const sg = sm.getContext("2d"), im = sg.createImageData(n, n);
    for (let i = 0; i < n * n; i++) { const e = h[i] / 127; im.data.set(e > 0 ? [255, 255, 255, 34 * e] : [0, 8, 16, -34 * e], i * 4); }
    sg.putImageData(im, 0, 0); g.save(); g.clip("evenodd"); g.imageSmoothingQuality = "high"; g.drawImage(sm, 0, 0, N, N); g.restore();
    paths(m.lakes, true); g.fillStyle = C.sea; g.fill(); g.lineJoin = "round"; g.strokeStyle = C.line; g.lineWidth = N / 1500; paths(m.lines); g.stroke();
    g.strokeStyle = C.coast; g.lineWidth = N / 1900; paths(m.land, true); g.stroke(); paths(m.lakes, true); g.stroke();
    const t = new T.CanvasTexture(cv); t.anisotropy = 16; return t;
  }

  const toHalf = (() => { const f = new Float32Array(1), i = new Int32Array(f.buffer); return (v) => { f[0] = v; const x = i[0], s = (x >> 16) & 0x8000, e = ((x >> 23) & 255) - 112; return e <= 0 ? s : e >= 31 ? s | 0x7bff : s | (e << 10) | ((x >> 13) & 0x3ff); }; })();
  // smooth sampling (a cubic spline) keeps the pressure lines round on 50 km cells
  const CUBIC = (N) => `uniform sampler2D f;const float N=${N}.;vec4 cub(vec2 uv){vec2 p=uv*N-.5,i=floor(p),t=p-i;vec2 t2=t*t,t3=t2*t;vec2 w0=(1.-3.*t+3.*t2-t3)/6.,w1=(4.-6.*t2+3.*t3)/6.,w3=t3/6.,w2=1.-w0-w1-w3;vec2 a=w0+w1,b=w2+w3,x=(i-.5+w1/a)/N,y=(i+1.5+w3/b)/N;return (texture2D(f,vec2(x.x,x.y))*a.x+texture2D(f,vec2(y.x,x.y))*b.x)*a.y+(texture2D(f,vec2(x.x,y.y))*a.x+texture2D(f,vec2(y.x,y.y))*b.x)*b.y;}
float iso(float p,float e,float w){float q=p/e,d=abs(fract(q-.5)-.5)/max(fwidth(q),1e-5);return 1.-smoothstep(w,w+1.,d);}`;

  function world(canvas, d, map, o) {
    const T = THREE, gl = new T.WebGLRenderer({ canvas, antialias: true, powerPreference: "low-power" }), D = d, small = !!o.small, N = D.n, NN = N * N, HALF = D.km / 2, cell = D.km / (N - 1), side = D.km * K, col = (c) => new T.Color(c);
    gl.outputEncoding = T.LinearEncoding;                        // the colors above are screen colors, used as they are
    const S = new T.Scene(), cam = new T.PerspectiveCamera(26, 1, 0.5, 140), G = new Float32Array(NN * 4), half = new Uint16Array(NN * 4), V = new T.Vector3(); S.background = col(C.sea); S.fog = new T.Fog(col(C.sea), 48, 78);
    const field = new T.DataTexture(half, N, N, T.RGBAFormat, T.HalfFloatType); field.minFilter = field.magFilter = T.LinearFilter;
    const lay = (m, y, order) => { m.rotation.x = -Math.PI / 2; m.position.y = y; m.renderOrder = order; S.add(m); return m; }, mat = (q) => new T.ShaderMaterial(Object.assign({ transparent: true, depthTest: false, depthWrite: false }, q));
    const W = map.km * K, tex = mapTexture(T, map, Math.min(small ? 3072 : 4096, gl.capabilities.maxTextureSize));
    lay(new T.Mesh(new T.PlaneGeometry(W, W), mat({ transparent: false, uniforms: { map: { value: tex }, sky: { value: col(C.sea) } }, vertexShader: "varying vec2 q,w;void main(){q=uv;w=position.xy;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}",
      fragmentShader: `varying vec2 q,w;uniform sampler2D map;uniform vec3 sky;void main(){gl_FragColor=vec4(mix(texture2D(map,q).rgb,sky,smoothstep(${(W * 0.35).toFixed(1)},${(W * 0.485).toFixed(1)},length(w))),1.);}` })), 0, 0);
    const u = { f: { value: field }, wx: { value: 1 }, r0: { value: col(C.rain[0]) }, r1: { value: col(C.rain[1]) }, s0: { value: col(C.snow[0]) }, s1: { value: col(C.snow[1]) }, ic: { value: col(C.iso) }, rc: { value: col(C.ring) }, px: { value: 1 } };
    lay(new T.Mesh(new T.PlaneGeometry(side, side), mat({ uniforms: u, extensions: { derivatives: true }, vertexShader: "varying vec2 q,w;void main(){q=vec2(uv.x,1.-uv.y);w=position.xy;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}",
      fragmentShader: `varying vec2 q,w;uniform vec3 r0,r1,s0,s1,ic,rc;uniform float px,wx;${CUBIC(N)}
float st(float v,float e){float d=fwidth(v)*1.2+.0001;return smoothstep(e-d,e+d,v);}
vec4 on(vec4 o,vec3 c,float k){float a=k+o.a*(1.-k);return vec4(mix(o.rgb,c,k/max(1e-4,a)),a);}
void main(){vec4 v=cub(q);float r=v.y,s=clamp(v.z/max(r,.05),0.,1.);float l=(st(r,.6)+st(r,2.5)+st(r,6.)+st(r,12.)+st(r,24.))/5.;float sn=smoothstep(.42,.58,s);vec3 c=mix(mix(r0,r1,l),mix(s0,s1,l),sn);float a=st(r,.6)*.72*(.42+.58*l);
float e=smoothstep(0.,.1,min(min(q.x,1.-q.x),min(q.y,1.-q.y)));vec4 o=vec4(c,a*e*wx);
o=on(o,ic,max(iso(v.x,4.,.35*px)*.75,iso(v.x,20.,.9*px))*.2*e*wx);
float d=length(w)/1.609344,rd=abs(fract(d-.5)-.5)/fwidth(d),an=atan(w.y,w.x)*57.2958;gl_FragColor=on(o,rc,(1.-smoothstep(.2*px,.2*px+1.,rd))*step(.5,d)*step(d,3.5)*.5*smoothstep(.28,.4,abs(fract(an*d*.16)-.5)*2.));}` })), 0.01, 3);
    // the cone: where the storm's centre could go. Its edge is worked out from the runs; it fills in softly toward the middle
    const CC = CONE * CONE, ch = new Uint16Array(CC * 4), ctex = new T.DataTexture(ch, CONE, CONE, T.RGBAFormat, T.HalfFloatType), cu = { f: { value: ctex }, c: { value: col(C.cone) }, o: { value: 0 }, px: u.px }, wide = D.span * K; ctex.minFilter = ctex.magFilter = T.LinearFilter;
    lay(new T.Mesh(new T.PlaneGeometry(wide, wide), mat({ uniforms: cu, extensions: { derivatives: true }, vertexShader: "varying vec2 q,w;void main(){q=vec2(uv.x,1.-uv.y);w=position.xy;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}",
      fragmentShader: `varying vec2 q,w;uniform vec3 c;uniform float o,px;${CUBIC(CONE)}
void main(){float d=cub((q*${CONE - 1}.+.5)/${CONE}.).x,p=max(fwidth(d),1e-5),i=1.-smoothstep(-p,p,d),l=1.-smoothstep(.5*px,.5*px+1.,abs(d)/p);
gl_FragColor=vec4(c,o*max(i*mix(.09,.2,smoothstep(0.,2.2,-d)),l*.62)*(1.-smoothstep(${(wide * 0.4).toFixed(1)},${(wide * 0.49).toFixed(1)},length(w))));}` })), 0.015, 5);
    const pg = new T.BufferGeometry(), pp = new Float32Array(D.runs.length * 3), pa = new Float32Array(D.runs.length); pg.setAttribute("position", new T.BufferAttribute(pp, 3)); pg.setAttribute("a", new T.BufferAttribute(pa, 1));
    const pts = new T.Points(pg, mat({ uniforms: { c: { value: col(C.dot) }, z: { value: 7 } }, vertexShader: "attribute float a;varying float o;uniform float z;void main(){o=a;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);gl_PointSize=z;}", fragmentShader: "varying float o;uniform vec3 c;void main(){float d=length(gl_PointCoord-.5)*2.;gl_FragColor=vec4(c,smoothstep(1.,.8,d)*o);}" })); pts.frustumCulled = false; pts.renderOrder = 20; S.add(pts);
    // the middle run's path: solid behind the storm, dashed ahead of it, faint where it has no cone around it
    const paths = D.views.map(({ mid, hours }) => {
      if (!mid) return null; const t = mid.t, p = [], a = Math.max(t[0][0], o.from - 18), b = t[t.length - 1][0], pos = [], hr = [], idx = [];
      for (let i = 0; i <= 200; i++) { const h = a + (b - a) * i / 200, q = at(t, h); p.push([q.x * K, -q.y * K, h]); }
      p.forEach((q, i) => { const m = p[Math.max(0, i - 1)], n = p[Math.min(200, i + 1)], dx = n[0] - m[0], dz = n[1] - m[1], l = Math.hypot(dx, dz) || 1; for (const s of [-1, 1]) { pos.push(q[0] - dz / l * 0.045 * s, 0.02, q[1] + dx / l * 0.045 * s); hr.push(q[2], i / 200); } if (i < 200) idx.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2); });
      const g = new T.BufferGeometry(); g.setAttribute("position", new T.Float32BufferAttribute(pos, 3)); g.setAttribute("h", new T.Float32BufferAttribute(hr, 2)); g.setIndex(idx);
      const m = new T.Mesh(g, mat({ side: T.DoubleSide, uniforms: { c: { value: col(C.dot) }, o: { value: 1 }, now: { value: 0 }, w: { value: new T.Vector2(...(hours || [-999, 999])) } }, vertexShader: "attribute vec2 h;varying vec2 v;void main(){v=h;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}", fragmentShader: "varying vec2 v;uniform vec3 c;uniform float o,now;uniform vec2 w;void main(){float past=smoothstep(now+.6,now-.6,v.x);float dash=smoothstep(.35,.5,abs(fract(v.x/2.)-.5)*2.);float in_=smoothstep(w.x-5.,w.x+1.,v.x)*smoothstep(w.y+5.,w.y-1.,v.x);gl_FragColor=vec4(c,o*mix(.12,1.,in_)*mix(.75*dash,.95,past)*smoothstep(0.,.06,v.y)*smoothstep(1.,.93,v.y));}" })); m.renderOrder = 15; S.add(m); return m;
    });
    for (const [g, c] of [[new T.RingGeometry(0.2, 0.3, 48), "#ffffff"], [new T.CircleGeometry(0.21, 48), C.home]]) lay(new T.Mesh(g, mat({ uniforms: { c: { value: col(c) } }, vertexShader: "void main(){gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}", fragmentShader: "uniform vec3 c;void main(){gl_FragColor=vec4(c,1.);}" })), 0.05, 60);
    // the moving air: short streaks carried by the wind this pressure field makes
    const AIR = small ? 900 : 1700, TAIL = 16, ag = new T.BufferGeometry(), ap = new Float32Array(AIR * (TAIL - 1) * 6), ao = new Float32Array(AIR * (TAIL - 1) * 2), hist = new Float32Array(AIR * TAIL * 2), life = new Float32Array(AIR * 2); ag.setAttribute("position", new T.BufferAttribute(ap, 3)); ag.setAttribute("a", new T.BufferAttribute(ao, 1));
    const air = new T.LineSegments(ag, mat({ uniforms: { c: { value: col(C.air) }, wx: u.wx }, vertexShader: "attribute float a;varying float k;void main(){k=a;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}", fragmentShader: "varying float k;uniform vec3 c;uniform float wx;void main(){gl_FragColor=vec4(c,k*wx);}" })); air.frustumCulled = false; air.renderOrder = 8; S.add(air);
    const spin = o.south ? -1 : 1, f0 = 2 * 7.292e-5 * Math.max(0.35, Math.sin(Math.abs(o.lat) * Math.PI / 180));
    /** Wind (m/s) from the pressure around a point: along the lines, leaning a little toward the low, as friction makes it. */
    const wind = (x, y) => { const i = clamp((x + HALF) / cell, 1, N - 2.01) | 0, j = clamp((HALF - y) / cell, 1, N - 2.01) | 0, q = (j * N + i) * 4, px = (G[q + 4] - G[q - 4]) / (2 * cell), py = (G[q - N * 4] - G[q + N * 4]) / (2 * cell), k = 0.1 / 1.2 / f0 * 0.7, gu = -py * k * spin, gv = px * k * spin, sa = 0.34 * spin; let vx = gu * 0.94 - gv * sa, vy = gu * sa + gv * 0.94; const v = Math.hypot(vx, vy), m = v > 38 ? 38 / v : 1; return [vx * m, vy * m]; };
    const born = (n) => { const x = (Math.random() - 0.5) * HALF * 1.7, y = (Math.random() - 0.5) * HALF * 1.6; for (let t = 0; t < TAIL; t++) { hist[(n * TAIL + t) * 2] = x; hist[(n * TAIL + t) * 2 + 1] = y; } life[n * 2] = 0; life[n * 2 + 1] = 1.6 + Math.random() * 2.6; };
    for (let n = 0; n < AIR; n++) { born(n); life[n * 2] = Math.random() * 3; }
    let tick = 0;
    function blow(dt) {
      tick += dt; const push = tick >= 1 / 30; if (push) tick = 0;
      for (let n = 0; n < AIR; n++) {
        life[n * 2] += dt; if (life[n * 2] > life[n * 2 + 1]) born(n);
        const b = n * TAIL * 2, [vx, vy] = wind(hist[b], hist[b + 1]); if (push) hist.copyWithin(b + 2, b, b + (TAIL - 1) * 2); hist[b] += vx * dt * 9; hist[b + 1] += vy * dt * 9;
        const q = life[n * 2] / life[n * 2 + 1], f = Math.min(1, q * 5, (1 - q) * 4) * clamp((Math.hypot(vx, vy) - 3) / 22, 0, 1);
        for (let t = 0; t < TAIL - 1; t++) { const s = n * (TAIL - 1) + t, c = b + t * 2; ap[s * 6] = hist[c] * K; ap[s * 6 + 1] = ap[s * 6 + 4] = 0.03; ap[s * 6 + 2] = -hist[c + 1] * K; ap[s * 6 + 3] = hist[c + 2] * K; ap[s * 6 + 5] = -hist[c + 3] * K; ao[s * 2] = f * (1 - t / (TAIL - 1)); ao[s * 2 + 1] = f * (1 - (t + 1) / (TAIL - 1)); }
      }
      ag.attributes.position.needsUpdate = ag.attributes.a.needsUpdate = true;
    }
    /** Add `k` of a view's fields at hour h, each carried from its own hour to this one with the storm. */
    function add(w, k, h) {
      const c = at(w.mid.t, h);
      const put = (t0, src, ch, scale) => {
        const q = clamp((h - t0) / 6, 0, Math.max(0, D.steps.length - 1.0001)), j = Math.floor(q), u1 = q - j;
        for (const [m, part] of [[j, 1 - u1], [j + 1, u1]]) {
          if (part < 1e-4) continue; const c0 = at(w.mid.t, t0 + m * 6), dx = c.x - c0.x, dy = c.y - c0.y, off = m * NN, kk = k * part * scale;
          for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
            const ex = x * cell - HALF - c.x, ny = HALF - y * cell - c.y, g = Math.exp(-(ex * ex + ny * ny) / 1.1e6), sx = clamp(x - dx * g / cell, 0, N - 1.001), sy = clamp(y + dy * g / cell, 0, N - 1.001), i = sx | 0, l = sy | 0, a = sx - i, b = sy - l, p = off + l * N + i, e = (y * N + x) * 4;
            for (let n = 0; n < src.length; n++) { const s = src[n]; G[e + ch + n] += kk * ((s[p] * (1 - a) + s[p + 1] * a) * (1 - b) + (s[p + N] * (1 - a) + s[p + N + 1] * a) * b); }
          }
        }
      };
      put(D.steps[0], [w.wx.P], 0, 0.01); put(D.steps[0] - 3, [w.wx.R, w.wx.S], 1, 1);   // pressure is at its hour; rain fell in the six before it, so it belongs to their middle
    }
    let last = "", lastCone = ""; const has = D.steps.length > 0;
    /** Put the views (a share for each, summing to 1) at hour h on the map, with `dots` (0 to 1) of the runs' dots, at the clock's `now`;
     * gives back where that storm is, its pressure, and whether something is still fading in. */
    function show(views, h, dots, now) {
      const near = D.views.map((v, i) => ({ v, i, k: views[i] })).filter((q) => q.k > 0.002), sum = near.reduce((a, q) => a + q.k, 0) || 1; let busy = false;
      // the weather: a view that has none yet leaves the picture of the one before it, fading out; one whose run has ended (`to`) fades too
      const wet = near.filter((q) => has && q.v.wx && q.v.mid), into = (q) => { const f = q.v.since ? clamp((now - q.v.since) / 700, 0, 1) : 1, e = clamp((q.v.wx.to + 3 - h) / 3, 0, 1); if (f < 1) busy = true; return q.k * f * f * (3 - 2 * f) * e * e * (3 - 2 * e); }, W = wet.map(into), tot = W.reduce((a, k) => a + k, 0), key = h.toFixed(4) + wet.map((q, i) => q.i + ":" + W[i].toFixed(4));
      u.wx.value = tot / sum;
      if (tot > 0.002 && key !== last) { last = key; G.fill(0); wet.forEach((q, i) => { if (W[i] > 0.002) add(q.v, W[i] / tot, h); }); for (let i = 0; i < G.length; i++) half[i] = toHalf(G[i]); field.needsUpdate = true; }
      // the cones: one changes into the next, and fades where a view has none
      const co = near.filter((q) => q.v.off), ct = co.reduce((a, q) => a + q.k, 0), ck = co.map((q) => q.i + ":" + q.k.toFixed(4)).join();
      cu.o.value = ct / sum; if (ct > 0.002 && ck !== lastCone) { lastCone = ck; for (let i = 0; i < CC; i++) { let d = 0; for (const q of co) d += q.v.off[i] * q.k; ch[i * 4] = toHalf(d / ct); } ctex.needsUpdate = true; }
      let x = 0, y = 0, p = 0, on = 0, w = 0;
      paths.forEach((m, i) => { if (!m) return; const k = views[i]; m.visible = k > 0.004; m.material.uniforms.o.value = k; m.material.uniforms.now.value = h; if (k <= 0) return; const q = at(D.views[i].mid.t, h); x += q.x * k; y += q.y * k; p += q.pa * k; on += q.on * k; w += k; });
      w = w || 1; D.runs.forEach((r, i) => { let k = 0; for (const q of near) if (q.v.way === r.way && (!q.v.model || q.v.model === r.model) && q.v.mid !== r) k += q.k * (q.v.off ? dots : 1); pa[i] = 0; if (k < 0.002) return; const q = at(r.t, h); pp[i * 3] = q.x * K; pp[i * 3 + 1] = 0.03; pp[i * 3 + 2] = -q.y * K; pa[i] = q.on * k * 0.75; }); pg.attributes.position.needsUpdate = pg.attributes.a.needsUpdate = true;
      return { x: x / w, y: y / w, pa: p / w, on, busy };
    }
    let ww = 0, hh = 0;
    /** v: {yaw, tilt, x, z (what it looks at), dist, pitch (degrees), dx, dy (pixels the picture is moved by)} */
    function draw(v, w, h, dpr) {
      if (w !== ww || h !== hh) { ww = w; hh = h; gl.setPixelRatio(dpr); gl.setSize(w, h, false); u.px.value = Math.max(1, dpr * 0.8); pts.material.uniforms.z.value = (small ? 6 : 7) * dpr; }
      const P = v.pitch * Math.PI / 180 + v.tilt; cam.aspect = w / h; cam.position.set(v.x + Math.sin(v.yaw) * Math.cos(P) * v.dist, Math.sin(P) * v.dist, v.z + Math.cos(v.yaw) * Math.cos(P) * v.dist); cam.lookAt(v.x, 0, v.z); cam.setViewOffset(w, h, v.dx, v.dy, w, h); cam.updateProjectionMatrix(); gl.render(S, cam);
    }
    const where = (x, y) => { V.set(x * K, 0, -y * K).project(cam); return [(V.x + 1) / 2 * ww, (1 - V.y) / 2 * hh]; };
    return { show, blow, draw, where, field: G, destroy() { S.traverse((m) => { if (m.geometry) m.geometry.dispose(); if (m.material) m.material.dispose(); }); tex.dispose(); field.dispose(); ctex.dispose(); gl.dispose(); if (gl.forceContextLoss) gl.forceContextLoss(); } };
  }
  return { prepare, weather, world, flat, at, MI };
})();
