/* Opens a designed page as the app does (a sandboxed frame as tall as the page), on a phone and on a Mac, tries every control, and
 * reports what broke. Run by bb/pagecheck.py:  node bb/pagelook.js PAGE.html OUT_FOLDER '{"phone":[390,844],"mac":[1100,800]}' */
const fs = require("fs"), path = require("path"), { chromium } = require("playwright");
const [, , file, out, sizes, given] = process.argv;          // `given`: a JSON file handed to a page that asks for it ({bbReady: true})
const hand = given ? JSON.parse(fs.readFileSync(given, "utf8")) : null;

/** In the page: what a reader sees, and what is wrong with it. */
function survey(phone) {
  const seen = (n) => { const r = n.getBoundingClientRect(), s = getComputedStyle(n); return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && +s.opacity > 0.05; };
  const W = document.documentElement.clientWidth, cut = [], small = [], off = [], words = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let t; (t = walk.nextNode());) {
    const n = t.parentElement, text = t.data.replace(/\s+/g, " ").trim();
    if (!text || !n || /^(SCRIPT|STYLE|TITLE|DESC|NOSCRIPT)$/i.test(n.tagName) || !seen(n)) continue;
    words.push(text);
    const range = document.createRange(); range.selectNodeContents(t);
    const r = range.getBoundingClientRect(), s = getComputedStyle(n), say = text.slice(0, 60);
    let scrolls = false;
    for (let p = n; p && p !== document.body; p = p.parentElement) {
      const ps = getComputedStyle(p), pr = p.getBoundingClientRect();
      if (/auto|scroll/.test(ps.overflowX + ps.overflowY)) { scrolls = true; break; }
      if (p !== n && /hidden|clip/.test(ps.overflowX + ps.overflowY) && !(p instanceof SVGElement) && (r.left < pr.left - 3 || r.right > pr.right + 3 || r.top < pr.top - 3 || r.bottom > pr.bottom + 3)) { cut.push(say); break; }
    }
    if (!scrolls && (r.left < -2 || r.right > W + 2) && r.width > 0) off.push(say);
    let size = parseFloat(s.fontSize);
    const svg = n.closest("svg"), m = svg && n.getScreenCTM && n.getScreenCTM(); if (m) size *= Math.abs(m.d);
    if (size < (phone ? 11.5 : 11)) small.push(say + " (" + size.toFixed(0) + "px)");
  }
  const tap = [...document.querySelectorAll("button,a[href],input,select,summary,[role=button]")].filter(seen).filter((n) => { const r = n.getBoundingClientRect(); return r.height < 30 && getComputedStyle(n).display !== "inline"; }).map((n) => (n.innerText || n.getAttribute("aria-label") || n.tagName).trim().slice(0, 40));
  const list = (a) => [...new Set(a)].slice(0, 12);
  return { wide: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth) - W, cut: list(cut), off: list(off), small: list(small), tap: phone ? list(tap) : [], words };
}

(async () => {
  const page = fs.readFileSync(file, "utf8"), report = {}, browser = await chromium.launch();
  await Promise.all(Object.entries(JSON.parse(sizes)).map(async ([name, [w, h]]) => {
    const phone = w < 600, bad = [];
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1.5, hasTouch: phone, isMobile: phone });
    const p = await ctx.newPage();
    p.on("pageerror", (e) => bad.push(String(e.message).slice(0, 300)));
    p.on("console", (m) => m.type() === "error" && !/fonts\.g|ERR_|Failed to load resource/.test(m.text()) && bad.push(m.text().slice(0, 300)));
    await p.setContent('<!DOCTYPE html><meta name="viewport" content="width=device-width,initial-scale=1"><body style="margin:0"><div id="h"></div>');
    await p.evaluate(([doc, hand]) => {
      const f = document.createElement("iframe"); f.setAttribute("sandbox", "allow-scripts allow-popups");
      f.style.cssText = "width:100%;border:0;display:block;height:700px"; f.srcdoc = doc; window.heights = [];
      addEventListener("message", (e) => { if (e.source === f.contentWindow && e.data && e.data.bbReady && hand) f.contentWindow.postMessage({ bbBriefing: hand }, "*"); if (e.source === f.contentWindow && e.data && e.data.bbHeight) { heights.push(e.data.bbHeight); f.style.height = Math.min(30000, e.data.bbHeight) + "px"; } });
      document.getElementById("h").append(f);
    }, [page, hand]);
    await p.waitForTimeout(1800);
    const frame = p.frames().find((f) => f !== p.mainFrame());
    const shot = async (label) => p.screenshot({ path: path.join(out, `${name}-${label}.png`), fullPage: true });
    const first = await frame.evaluate(survey, phone), words = [...first.words];
    await shot("start");
    const tall = await p.evaluate(() => heights);
    const settle = tall.length > 6 && tall.at(-1) - tall.at(-4) > 30;
    const controls = await frame.evaluate(() => {
      const all = [...document.querySelectorAll("input[type=range],button,summary,[role=tab],select")].filter((n) => n.getBoundingClientRect().width > 0 && !n.disabled);
      return all.slice(0, 24).map((n, i) => { n.dataset.look = i; return { i, range: n.type === "range", tag: n.tagName, name: (n.getAttribute("aria-label") || n.innerText || "").trim().slice(0, 40) }; });
    });
    let k = 0;
    const later = { cut: [], off: [] };
    const note = async () => { const s = await frame.evaluate(survey, phone); words.push(...s.words); later.cut.push(...s.cut); later.off.push(...s.off); };
    for (const c of controls) {
      try {
        if (c.range) for (const at of [0, 0.35, 0.7, 1]) {
          await frame.evaluate(([i, at]) => { const n = document.querySelector(`[data-look="${i}"]`), a = +n.min || 0, z = +(n.max || 100), s = +n.step || 1; n.value = a + Math.round(((z - a) * at) / s) * s; n.dispatchEvent(new Event("input", { bubbles: true })); n.dispatchEvent(new Event("change", { bubbles: true })); }, [c.i, at]);
          await p.waitForTimeout(150); await note();
          if (at === 0.7 && k < 2) await shot("tried-" + ++k);
        } else {
          await frame.evaluate((i) => { const n = document.querySelector(`[data-look="${i}"]`); if (n && n.click) n.click(); }, c.i);
          await p.waitForTimeout(260); await note();
          if (k < 2) await shot("tried-" + ++k);
        }
      } catch (e) { bad.push(`trying ${c.name || c.tag}: ${String(e.message).slice(0, 160)}`); }
    }
    const uniq = (a) => [...new Set(a)];
    report[name] = { errors: uniq(bad).slice(0, 10), wide: first.wide, cut: uniq([...first.cut, ...later.cut]).slice(0, 12), off: uniq([...first.off, ...later.off]).slice(0, 12), small: first.small, tap: first.tap,
      height: tall.at(-1) || 0, reported: tall.length > 0, grows: settle, controls: controls.map((c) => c.name || c.tag), words: uniq(words) };
    await ctx.close();
  }));
  await browser.close();
  fs.writeFileSync(path.join(out, "look.json"), JSON.stringify(report));
})().catch((e) => { console.error(String(e && e.stack).slice(0, 800)); process.exit(1); });
