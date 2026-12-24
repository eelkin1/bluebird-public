# The Bluebird app

- Page: `app/page.html`, built by `python -m bb.pagebuild` (never edit the built file by hand) from the shared views in
  `app/src/` and, over them, Long Sky (`app/longsky/`, the look Owner chose on 22 Dec 2026). Long Sky takes each shared view's own
  words, numbers and buttons and sets them in the new frame, so a change to what a screen says belongs in `app/src/`.
  `--check` fails when it is out of date; `--preview "<day>" --out PATH` builds the private-preview copy (requests off).
  Tests: `app/tests/*.test.js` run on both built pages (`BB_PAGE`), and `app/longsky/tests/` presses the new frame.
- Rollback: `app/page-classic.html` is the same views in the frame that was live until the switch, built by the same command, so it stays
  current. To roll back, gate it (`--page app/page-classic.html`) and publish it to the live URL; cards and taps are the same.
  If one new screen fails on a card, that screen alone falls back to its old view by itself (`app/longsky/js/90-frame.js`).
- Live sky (`#sky`, `#sky-<spot>`): `app/longsky/js/81-sky.js` (page) and `82-livesky3d.js` (drawing). It opens the stored card
  `now/sky/<spot>`, then asks the alert server for a newer look through the connector named exactly "Bluebird sky" (tool
  `look_at_sky`), every 5 minutes while open. No connector: the hourly look. The land under it from above is `scenes/box-<spot>`.
- The Storm Table (`#storm`, `#storm-<spot>`): `app/longsky/js/84-storm.js` (page) and `83-storm3d.js` (drawing), from the card
  `now/storm/<spot>` and its parts in `scenes`. The hourly run makes it last, after everything else (`bb/stormrun.py`; switch, time limits
  and all settings in `config/stormtable.yaml`; records in `ops/runs/storm/`). The storm glides between the models' six-hour steps; every printed number is from a real step. The map comes from `data/world/`, for any place on Earth.
- Land: the hourly run bakes the ground under each new place once (`bb/land.py`, `land.per_run` in `config/longsky.yaml`) into `scenes`
  as `land-<position>`; its record (`ops/runs/column/`, field `land`) says which are on the page. A missing one shows plain hills.
- K-ville's island is Duke's West Campus (`app/longsky/js/26-campus.js`), from `app/longsky/campus/duke-west.json`: real footprints,
  streets, fields and tree cover, built into the page. `campus/bake.py` made it by hand, once (its libraries are not the desk's); its spot,
  size and turn are `campus` in `config/longsky.yaml`. If it can't draw, Durham's own hills show instead.
- Live page: https://claude.ai/artifact/EXAMPLE6dc347516b06657 (private to Owner).
- Capabilities: `db` with rules `cards` read view / write owner, `taps` read view / write owner, `scenes` read view /
  write owner (V1 The Column, from its first publish), `talk` read view / write owner, `requests` read view / write owner; `sample`,
  `dictation`, `mcp` (Claude Code Remote: list_triggers, fire_trigger, create_trigger, update_trigger,
  list_environments; the Ask bar's door to the desk), `ui` claims all, `desktop`.
- Preview: https://claude.ai/artifact/EXAMPLE6ae06627893f1cc (private; seeded copy of the cards).
- **Publishing the live page** (next-phase plan 4.1 layer 2, the publish gate; never skip it):
  1. `python -m bb.pagebuild` and commit; merged to main.
  2. Read today's real cards: artifact `db_list` on the live page (slug `your page's id`,
     collection `cards`, limit 1000, `as_file`), then `python -m bb.pagegate check --cards <that file>`. It opens the
     page on those cards on every tab (phone day and night, desktop) and every briefing, and refuses on any failure to
     draw, the page's self-report, a "snag" message, a script error or sideways overflow on the phone. Commit its
     record (`ops/runs/pagegate/`).
     Also press everything on those cards: `node app/tests/press.js CARDS.json NOW_ISO OUT.json phone`, then `desktop`; 0 problems.
  3. `python -m bb.pagegate ok` must print "passed"; then compare `list_files` sha256 with the previous main copy,
     `publish_files` index.html from app/page.html, and compare the sha after.
  A refused page is fixed and gated again; the live page stays as it was.
- Card contract: `app/schema.md`; built and checked by `python -m bb.cards`.

Runs reach the database only through the tools in `ops/run-steps/app-tools.md` on this artifact (`ops/policy/app.json`).
`python -m bb.appdb save` files a listing (one JSON file per document) and writes each document's
`version` to a `{doc_id: version}` file, which `bb.sendcards` pins the next write to.

## Assist module

`app/assist.js` is plain JavaScript that the page inlines. It powers the Ask bar, and code still makes every number:

- `buildAssist(question, cards, pack)` builds the instant-answer prompt from the most relevant cards (numbers already rendered: °F, mph, in, display %) plus the core card.
- `checkNumbers(answer, allowed)` blocks any answer that contains a number not already on those cards. Dates and years pass; clock times must match a card time in his zone.
- `answerInstant(question, cards, pack, sample)` runs both around the page's `sample` and returns `ok`, `blocked`, `need_desk` or `error`.
- `routeIntent(text, actions, pack, {sample})` turns typed text into one page action (`{action, args, via}`) or an ask (`{ask: {text, mode}}`). Obvious phrasings are decided in code. Anything else goes to Claude with the actions as tools; the call is only recorded, and the page shows it before running it. `ACTIONS` is the standard catalogue: open_tab, open_briefing, seat_chat, argue (`seats[]`, 2+), cross_examine, set_want, undo, forget, pause_pushes and kville_tap.

Desk room, each voice one `sample` call playing one seat from the run's `desk/<case>/<run>` card. Every reply is checked against that card; a reply with a new number gets one retry and is then held back. A seat that needs new data ends with `LIVE: ...`, which comes back as `live` so the page can offer "dig deeper (live)":
- `seatChat(room, seat, question, sample, {history, pack, cards})` returns one turn.
- `argue(room, seats[], topic, sample, {rounds, onTurn})`: seats take turns, and the Chief, if present, speaks last and closes.
- `crossExamine(room, seat, topic, sample, {exchanges, onTurn})`: the Chief asks, the seat answers, then the Chief gives a verdict.
- `seatBrief(room, seat)` returns the case file each voice gets.

Nobody changes a number here; a change only comes from a live run. `liveRequest(room, seats, text, kind)` builds the request for "dig deeper (live)": the desk re-runs the case as a new case with those seats on fresh data. It takes about 40 minutes, and the updated briefing publishes and pushes.

Tests: `node --test app/tests/assist.test.js` (run by `bb/tests/test_assist_js.py`). Typed-intent cases are in `app/tests/intents.json`.

## The Column

`#column-<key>` opens the 3D sky over a place inside the page (`app/src/column3d.js`, its own script block;
three.js r128 loads only then). The card `now/column/<key>` carries the scene's index (`payload.index`, and
`payload.wider` for the wider area): part ids `<key>~<HRRR cycle>~<n>` in collection `scenes`, sizes and sha256s.
The page checks every part and the whole before drawing; a missing or altered part means no picture and a plain line.
The hourly watchdog bakes (bb.columnrun) and writes the parts, then the card, then deletes the previous bake's parts.
Tests: `app/tests/column.test.js` (set `BB_THREE=<path to three.min.js r128>` to check the drawing too).
