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
- The moving radar (`#radar`): `app/longsky/js/86-radar.js`. It asks the alert server for the last hour through the same connector (`look_at_sky` with `form: "radar"`) and draws it on the scene
  `map-<spot>`, which the hourly run bakes (`bb/radarmap.py`, settings `map` in `config/minute.yaml`). Lower 48 only. Tests: `app/longsky/tests/radar.test.js` on a recorded hour.
- The forecasters on it: `app/longsky/js/88-radarteam.js`. The alert server finds what stands out and makes every number (`marks` in the radar's document, `bb/minute/radarmarks.py`, settings `map.marks` in
  `config/minute.yaml`); the page draws rings, arrows and labels that ride with the rain, and asks Claude once per opening (`sample`, his own usage; not again within 10 minutes unless he taps "Ask again") which
  are worth his time and why. Their words can't hold a number. No Claude: code's own words. No `marks`: the plain map (the website, for now). How often the marks came true: `reports/radar-marks.md`. Tests: `radarteam.test.js`.
- Claude looks at the radar itself: `app/longsky/js/89-radareye.js`. The page paints the scans as pictures (whole map, four earlier ones, close round him) on a scale of 0 to 100 and sends them with the same one
  question (`sample` with `images`, declared as `sample: {images: true}`; the model is Opus 5.6 by name, at Owner's word). Claude hands back strokes on that scale; code turns them into map cells, lets them ride with
  the rain (`marks.flow`) and measures what they go round. "Circle and ask": he draws round something and asks; one more call. A view that can't send pictures falls back to words alone. Tests: `radareye.test.js`.
- The other layers: `app/longsky/js/89-radarlayers.js`. The page asks for `form: "layers"` (the server makes them on the first ask, about 6 s: `bb/minute/layers.py`), paints them on the same grid, sends Claude those that
  aren't empty, and reads off them what a circled spot holds. `model` in there is the newest HRRR run's radar with code's sentence on how far off it is.
- Its graded call: `89-radarcall.js`. `marks.next` is code's call, `home` what fell over the place in the last 72 hours; calls and grades are kept in the page's `calls` collection. Past-storm test: `reports/radar-eye.md`.
- The map ahead of now: `87-radarahead.js`, on `form: "ahead"` (`bb/minute/ahead.py`, weights `ahead.npz`, settings `map.ahead`): a picture every quarter hour for two hours. `RAD.ahead` says which one shows, 0 a real scan.
- On a phone (`lsSmall()`, under 900 pixels wide) the same map has its own layout: `88-radarphone.js` and the last block of `style.css`. One sheet at the foot holds the words, the tabs and the slider; the arrow opens the rest; zoom is by pinch; the ask bar waits behind the chat button. The Mac's layout doesn't pass through it. `tests/radarphone.test.js` measures how much of the screen the map keeps.
  How it learned and did: `reports/radar-ahead.md`. Tests: `radarahead.test.js`, `bb/tests/test_ahead.py`. A new server needs one `python -m bb.minuteserver update` to have the weights.
- His photo of the sky: `89-radarshot.js`. Tests of all three: `radardeep.test.js`. Everything Claude points out is a numbered stop in the card (`lsTeamCard`: All, 1 to 5, the next hour): one sketch at a
  time on the map, code's figures as tiles (`tiles`, `lsEyeFacts`), framed in the part of the screen the card leaves free (`lsTeamFrame`). The layers' answer also carries `ground` (airport reports) and `talk`
  (the local Weather Service office's discussion), so that Claude can set the radar against what lands. The page must declare `sample: {images: true}` and a `calls` rule (read and write: owner).
- The 3D sky (`#column-<key>`, "The sky over ...") stands on the same land: `land-`, `box-` and, for its wider area, `far-<spot>`, read by
  `app/longsky/js/80-column.js` and laid on the model's own map grid in `app/src/column3d.js` (`buildLand`). Until they are there it says so and looks again every minute.
- The Storm Table (`#storm`, `#storm-<spot>`): `app/longsky/js/84-storm.js` (page) and `83-storm3d.js` (drawing), from the card
  `now/storm/<spot>` and its parts in `scenes`. It is the Storms tab: one storm at a time, chosen by the buttons at the top (`more` on the card). The hourly run makes it last, after everything else (`bb/stormrun.py`; switch, time limits
  and all settings in `config/stormtable.yaml`; records in `ops/runs/storm/`). "The team's take" on that page is the card `now/stormteam/<spot>` (`bb/stormteam.py`). "How each model has moved" is the card `now/stormtrend/<spot>` (`bb/stormtrend.py`, `config/stormmodels.yaml`), drawn by `app/longsky/js/85-stormtrend.js`. The storm glides between the models' six-hour steps; every printed number is from a real step. The map comes from `data/world/`, for any place on Earth.
- Public Dashboard (`#public`): `app/longsky/js/87-public.js`, a tab only the owner's own copy has. `own_tab` in `config/longsky.yaml` names a folder with `tab.js`, `tab.css` and `tab.html`, which
  `bb/pagebuild.py` builds in; it draws inside a shadow root, so the chat doesn't read it. No folder, no tab.
- A full briefing's own page: `app/longsky/js/61-briefpage.js` shows what the Briefing Designer made (`bb/designer.py`, `.claude/agents/briefing-designer.md`,
  settings in `config/briefpage.yaml`), in a frame, with the written briefing under it. Tests: `app/longsky/tests/briefpage.test.js`.
- Land: the hourly run bakes the ground under each new place once (`bb/land.py`, `land.per_run` in `config/longsky.yaml`) into `scenes`
  as `land-<position>`; its record (`ops/runs/column/`, field `land`) says which are on the page. A request that adds a place draws its land right after the answer
  (`bb.land --request`). Until a plan's land is there, its spot says the island is being drawn, and the page looks again every minute.
- K-ville's island is Duke's West Campus (`app/longsky/js/26-campus.js`), from `app/longsky/campus/duke-west.json`: real footprints,
  streets, fields and tree cover, built into the page. `campus/bake.py` made it by hand, once (its libraries are not the desk's); its spot,
  size and turn are `campus` in `config/longsky.yaml`. If it can't draw, Durham's own hills show instead.
- Live page: https://claude.ai/artifact/EXAMPLE6dc347516b06657 (private to Owner).
- Capabilities: `db` with rules `cards` read view / write owner, `taps` read view / write owner, `scenes` read view /
  write owner (V1 The Column, from its first publish), `talk` read view / write owner, `requests` read view / write owner; `sample` (with `images: true` since 28 Dec 2026, the radar pictures),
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

The chat was rebuilt on 24 Dec 2026 (Owner: "Just a little less rules, a little more common sense"). `app/src/js/96-chat.js` draws it, over whatever screen
he is on (up from the bottom on the phone, a panel on the right on the Mac), and runs its tools; `app/assist.js`, inlined by the page, talks to Claude:

- One ordinary Claude conversation per chat (`chiefTurn`, the page's `sample` at the default tier). Claude reads the app's own screens as words
  (`screensNow`: Today, the hours, every plan, Storms, the newest briefing, K-ville, whatever he has open) and can `look_up` any other.
- It answers as the Chief in a sentence or two and ends with a link, which the page shows as a button to that screen, or to a full briefing.
- Its other tools do things at once: add, change or remove a plan, watch a place, say where he is, get fresh numbers from the desk, order a full
  briefing, send anything else to the desk, undo, open a screen, bring in a forecaster. Each change shows one line with Undo.
- Only the Chief speaks. A forecaster answers when he asks for one (in words, or by tapping the name at the top) and stays until he goes back.
- He gets the right town on the right day because it is written on what Claude reads: `whereDays` lists his town for each coming day with its weather,
  and a part of a screen about one day carries `data-day`, under a `data-place`. Keep both on anything new that shows a day's numbers.
- He sees the first two sentences; the rest of a longer reply waits behind "More" (`foldReply`).
- Code still makes every forecast number: `checkNumbers` looks for each one on the screens and tool results Claude was shown, in the same unit and
  about the same weather. What he typed is no source, 100 less a shown chance is fine, and so is a sentence that says it is a what-if or general
  knowledge. If the answer itself fails it is written once more; any other sentence that fails is left out, with no second wait. It can't tell a
  real number for the wrong day or town. `took`, `again` and `dropped` on his turn in `talk/one` say how each one went.
- Each opening is a new chat; the older ones are behind "Earlier", and Claude reads their last lines. `talk/one` keeps them across his devices.
- `askedLines` sorts what he asked after the answer, so his weather questions are still scored; `localRoute` handles the few phrases that need no Claude.

`#team`, `#chat` and the older chat links open the chat over the current screen. Tests: `app/tests/assist.test.js` (the conversation) and `app/tests/chat.test.js` (the screen).

## The Column

`#column-<key>` opens the 3D sky over a place inside the page (`app/src/column3d.js`, its own script block;
three.js r128 loads only then). The card `now/column/<key>` carries the scene's index (`payload.index`, and
`payload.wider` for the wider area): part ids `<key>~<HRRR cycle>~<n>` in collection `scenes`, sizes and sha256s.
The page checks every part and the whole before drawing; a missing or altered part means no picture and a plain line.
The hourly watchdog bakes (bb.columnrun) and writes the parts, then the card, then deletes the previous bake's parts.
Tests: `app/tests/column.test.js` (set `BB_THREE=<path to three.min.js r128>` to check the drawing too).
