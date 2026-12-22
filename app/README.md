# The Bluebird app

- Page: `app/page.html`, built from `app/src/` by `python -m bb.pagebuild`. `--check` fails when it is out of date; `--preview "<day>" --out PATH` builds the
  private-preview copy (requests off). Tests: `app/tests/*.test.js`, run by `bb/tests/test_page_v2.py`.
- Rollback: `app/page-v1.html` is the page before the redesign. To roll back, republish it
  to the live URL; its cards and taps are the same.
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

Runs reach the database only through `ArtifactData` on this URL (`ops/policy/app.json`).
An `ArtifactData` read with `out_dir` saves each document's data only; the database
`version` of each document is in the tool's result text, so the agent copies those into a
`{doc_id: version}` file for `bb.cards pin`.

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
