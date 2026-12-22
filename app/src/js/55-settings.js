/* ------------------------------------------------------------------ the menu and Settings (step 2 L1, item 2.5a)
 * One menu button top right in place of the "Desk OK" pill (its dot keeps the pill's colour, so "something is wrong"
 * still shows) and a Settings home. Every control here writes the same tap documents the K-ville Controls sheet
 * always wrote (app/schema.md "Control taps", "Survey tap"), so runs read them unchanged (bb.appstate, bb.prefs).
 * The daily push limit (step 4 Q2) writes a `push_limit` tap; bb.pushtable reads the newest choice before every push. */
const PUSH_LIMIT = { n: 4, options: [2, 3, 4, 6, 8], kvilleDay: 3 };   // config/alerts.yaml daily_limit (bb/tests/test_pushtable.py)
ICONS.menu = '<path d="M4 7h16M4 12h16M4 17h16"/>';

function healthLine() {
  const p = payload("ops/health/now"), c = card("ops/health/now");
  if (!c) return { st: "none", line: "No health check yet" };
  const bad = arr(p.items).filter((i) => !i.ok).length;
  if (isStale(c)) return { st: "amber", line: "Not updated since " + shortWhen(c.issued_utc, here().tz) };
  if (p.ok || !bad) return { st: "green", line: "All good" };
  return { st: bad >= 2 ? "red" : "amber", line: bad === 1 ? "1 thing needs a look" : bad + " things need a look" };
}
deskPill = function menuButton() {
  const s = healthLine();
  return h("button.pill.menu-btn", { type: "button", "aria-haspopup": "dialog", "data-state": s.st, "aria-label": "Menu. Status: " + s.line,
    onclick: () => openMenu() }, h("span.dot"), icon("menu", 18));
};

function menuRow(label, sub, onclick, href) {
  const inner = [h("div", h("div.mr-t", label), sub ? h("div.small", sub) : null), icon("chevron", 16)];
  return href ? h("a.menu-row", { href, onclick: () => closeSheet() }, ...inner) : h("button.menu-row", { type: "button", onclick }, ...inner);
}
function openMenu() {
  openSheet("Bluebird", h("div.menu-list",
    menuRow("Status", healthLine().line, () => openHealth()),
    menuRow("Settings", "Notifications, alert levels, K-ville this season", () => openSettings()),
    menuRow("What Bluebird knows", "Your plans, places and preferences", null, "#knows"),
    menuRow("Track record", "How the forecasts have done", null, "#scorecard")));
}

// ---- Settings: real controls only
function setRow(label, sub, control, id) {
  return h("div.set-row", id ? { id } : {}, h("div", h("div.mr-t", label), sub ? h("div.small", sub) : null), control);
}
function switchBtn(id, on, label) {
  return h("button.switch", { type: "button", id, role: "switch", "aria-checked": String(!!on), "aria-label": label, disabled: !state.db },
    h("span.knob"));
}
const pctWord = (x) => Math.round(Number(x) * 100) + "%";
function alertLevels() {
  const t = state.taps.filter((x) => x.kind === "survey").sort((a, b) => str(a.tapped_utc).localeCompare(str(b.tapped_utc))).pop();
  if (!t || !t.answers) return null;
  const a = t.answers, words = { drive: "Move a drive", flight: "Rebook a flight", train: "Change a train", outdoor_event: "Move an outdoor event", trip: "Change a trip" };
  const rows = Object.keys(words).filter((k) => a.act_at && a.act_at[k] != null).map((k) => [words[k], "at " + pctWord(a.act_at[k]) + " or more"]);
  if (a.swap_margin != null) rows.push(["Swap K-ville nights", "for " + a.swap_margin + "+ points better"]);
  if (a.home_by != null) rows.push(["Go home if grace is called by", timeLabel(a.home_by)]);
  return { rows, saved: t.tapped_utc };
}
function pushLimit() {
  const ok = (n) => PUSH_LIMIT.options.includes(Number(n));
  const picks = state.taps.filter((t) => t.kind === "push_limit").map((t) => ({ at: str(t.tapped_utc), n: t.n }));
  for (const i of model.knows("prefs"))
    if (i.fact_id === "push.daily_limit" && i.kind === "setting") picks.push({ at: str(i.since), n: (/(\d+)\.$/.exec(str(i.text)) || [])[1] });
  const p = picks.filter((x) => ok(x.n)).sort((a, b) => a.at.localeCompare(b.at)).pop();
  return p ? Number(p.n) : PUSH_LIMIT.n;
}
function limitRow() {
  const now = pushLimit();
  return h("div.set-limit", { id: "set-limit-row" },
    h("div", h("div.mr-t", "Notifications a day, at most"),
      h("div.small", "Counts every kind. The last one is kept for storms. Briefings always come through, and K-ville keeps its own " + PUSH_LIMIT.kvilleDay + "."),
      h("div.small", { id: "set-warnings" }, "Official warnings for winter storms, ice storms, blizzards, high wind, flash floods, extreme heat, hurricanes, tropical storms and storm surge always come through too. From midnight to 7 am they wait until morning. Tornado and severe thunderstorm warnings that cover your spot buzz at any hour, even overnight.")),
    h("div.choices", { role: "group", "aria-label": "Notifications a day, at most" },
      ...PUSH_LIMIT.options.map((n) => h("button.choice", { type: "button", "data-limit": String(n), "aria-pressed": String(n === now), disabled: !state.db }, String(n)))));
}
function renderSettings(box) {
  const w = here(), until = pausedUntil(), lv = alertLevels();
  box.replaceChildren(
    h("h3.set-h", "Notifications"),
    setRow("Pause notifications", until ? "Paused until " + et(new Date(until).toISOString(), true) + " ET. Minute-by-minute alerts stop within the hour, everything else now" : "Pauses every Bluebird notification for " + CONTROLS.pauseHours + " hours",
      switchBtn("set-pause", !!until, "Pause notifications"), "set-pause-row"),
    limitRow(),
    h("h3.set-h", "When to alert you"),
    lv ? h("div.levels", ...lv.rows.map(([k, v]) => h("div.lv", h("span", k), h("span.small", v))))
      : h("p.small", "Not set yet. Answer a few questions and Bluebird tells you to act at your own chances."),
    h("button.btn", { type: "button", id: "set-levels", disabled: !state.db }, lv ? "Change alert levels" : "Set alert levels"),
    h("div", { id: "set-survey" }),
    h("h3.set-h", "K-ville"),
    setRow("Tenting this season", "K-ville's cards, outlook and evening updates", switchBtn("set-tenting", tentingNow(), "Tenting this season")),
    lockRow(),
    h("h3.set-h", "Where you are"),
    setRow(w.place, "Set by your calendar and trips; tell Bluebird a plan to change it", h("span.small", tzName(w.tz))),
    h("span.small", { id: "settings-status", "data-msg": "" }));
  restoreMsgs(box);
}
/** The lock (step 2 L1): the hourly health check's "lock" item, in code's words, or nothing before it exists. */
function lockRow() {
  const i = arr(payload("ops/health/now").items).find((x) => x.key === "lock");
  if (!i) return null;
  return setRow(i.ok ? "Locked" : "Lock: waiting for you", str(i.title), h("span.dot-l", { "data-ok": i.ok ? "1" : "0" }), "set-lock-row");
}
const tzName = (tz) => ({ "America/New_York": "Eastern time" }[tz] || tz);
function openSettings() {
  const box = h("div.stack.settings");
  openSheet("Settings", box);
  renderSettings(box);
  // while the alert-level questions are open, only they redraw (a choice tap calls render)
  state.sheetRefresh = () => { if ($("set-survey") && $("set-survey").childElementCount) settingsSurvey(); else renderSettings(box); };
}
/** The alert-level questions, inside Settings, whether or not a survey was saved before (a new tap wins). */
function settingsSurvey() {
  const slot = $("set-survey");
  if (!slot) return;
  const lv = state.taps.filter((x) => x.kind === "survey").sort((a, b) => str(a.tapped_utc).localeCompare(str(b.tapped_utc))).pop();
  if (lv && lv.answers && !survey.answers.home_by) survey.answers = JSON.parse(JSON.stringify(lv.answers));
  const box = h("div");
  renderSurvey(box, true);
  slot.replaceChildren(...box.childNodes);
}
async function settingsClick(b) {
  const db = state.db;
  if (!db) return;
  const status = $("settings-status");
  if (b.id === "set-pause") {
    const tapped_utc = iso(new Date()), pause = !pausedUntil();
    await saveTap(db, { tap_id: newId("pause", tapped_utc), kind: "pause_pushes", value: pause, tapped_utc: tapped_utc },
      status, pause ? "Notifications paused for " + CONTROLS.pauseHours + " hours." : "Notifications back on.");
  } else if (b.id === "set-tenting") {
    const tapped_utc = iso(new Date()), next = !tentingNow();
    await saveTap(db, { tap_id: newId("season", tapped_utc), kind: "tenting_season", value: next, tapped_utc: tapped_utc },
      status, next ? "Saved: tenting this season." : "Saved: not tenting this season.");
  } else if (b.dataset.limit) {
    const tapped_utc = iso(new Date()), n = Number(b.dataset.limit);
    if (n === pushLimit()) return;
    await saveTap(db, { tap_id: newId("limit", tapped_utc), kind: "push_limit", value: true, tapped_utc: tapped_utc, n: n },
      status, "Saved: at most " + n + " a day.");
  } else if (b.id === "set-levels") {
    settingsSurvey();
    return;
  } else return;
  const box = document.querySelector("#sheet .settings");
  if (box) renderSettings(box);
}
document.addEventListener("click", (ev) => {
  const b = ev.target.closest("button");
  if (!b || b.disabled || !b.closest("#sheet .settings") || b.closest("#survey")) return;
  settingsClick(b);
});
