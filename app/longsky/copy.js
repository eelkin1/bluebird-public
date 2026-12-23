/* The test copy only (bb/pagebuild.py puts this first in a Long Sky preview): its cards, land and 3D skies are files beside
 * the page (cards.json, land.json, columns.json: arrays of {id, data}), so a fresh copy is one publish. Everything else,
 * its own `speed` taps included, goes to its database. Opened without those files it is the plain page on its database. */
const claude = {
  use: async (name) => {
    const real = window.claude ? await window.claude.use(name).catch(() => null) : null;
    if (name !== "db" || location.protocol === "file:") return real;
    const freeze = (x) => { if (x && typeof x === "object" && !Object.isFrozen(x)) { Object.freeze(x); Object.values(x).forEach(freeze); } return x; };      // the database hands out frozen documents
    const file = (f) => fetch(f).then((r) => (r.ok ? r.json() : Promise.reject(new Error(f + " " + r.status)))).then((a) => new Map(a.map((d) => [d.id, freeze(d.data)])));
    let cards = null, got = {};
    try { cards = await file("cards.json"); } catch (e) { return real; }
    const snap = (id, v) => ({ id, exists: !!v, data: () => v }), land = (id) => (/^land-/.test(id) ? "land.json" : "columns.json");
    const none = { onSnapshot: (f) => { f({ docs: [] }); return () => {}; }, doc: () => ({ get: async () => snap("", null), set: async () => {} }) };
    return { collection: (c) => {
      if (c === "cards") return { onSnapshot: (f) => { f({ docs: [...cards].map(([id, v]) => snap(id, v)) }); return () => {}; } };
      if (c === "scenes") return { doc: (id) => ({ get: async () => { const f = land(id); got[f] = got[f] || file(f); return snap(id, (await got[f].catch((e) => { delete got[f]; throw e; })).get(id)); } }) };
      return real ? real.collection(c) : none;
    } };
  },
};
