# App card contract

Product Document section 22 ("How data reaches the app"). The repository is canonical; the
app's database is a published copy that `bb app sync` can rebuild. `bb.cards` builds and
validates every document described here; runs never hand-write a card.

## Collections

| Collection | Written by | Read by | Holds |
| --- | --- | --- | --- |
| `cards` | runs only (`ops/run-steps/app-tools.md`) | the page | one document per card |
| `taps` | the page only | runs (read, validate, copy to the ledger) | one document per tap |

## Card document (`cards/<doc_id>`)

`doc_id` is the `card_id` with `/` replaced by `~` (database ids are one path segment).

| Field | Type | Rule |
| --- | --- | --- |
| `card_id` | string | `<tab>/<case_or_plan>/<slot>`; tab is one of `now`, `kville`, `briefings`, `trips`, `scorecard`, `ops`, `context`, `knows` (level R1, `bb.pack`), `replies` (level R1, `bb.requests`), `desk` (level R1, `bb.deskroom`); the other two parts match `[a-z0-9][a-z0-9_.-]{0,63}` |
| `version` | integer | card contract version, currently `1` |
| `issued_utc` | string | UTC, `YYYY-MM-DDTHH:MM:SSZ` |
| `stale_after_utc` | string | UTC, later than `issued_utc`; past it the page shows the card as stale |
| `desk_version` | string | the commit the run started from (short sha) |
| `writer` | string | the writer slot that owns this card; a card is never written by two slots |
| `model_runs` | list | `{model, cycle_utc}` per model run used; may be empty (heartbeat) |
| `payload` | object | tab-specific content; numbers in SI, rendered by the page |

The database keeps its own document `version` for conflict checks; that is separate from the
contract `version` above. A run reads the current database versions first and pins each
write (`if_version`); on a conflict it re-reads and retries once (section 22).

### Heartbeat cards

`card_id = now/heartbeat/<stage>`, stage one of `start`, `baseline_published`,
`agents_done`, `pushed`. Payload: `{run_id, slot, stage, status}` with status `ok` or
`failed`. The footer reads the latest `pushed` card ("Desk last ran 4:24 pm ✓") and turns
amber after one missed slot and red after two.

## Tap document (`taps/<tap_id>`)

| Field | Type | Rule |
| --- | --- | --- |
| `tap_id` | string | `[a-z0-9][a-z0-9_.-]{0,63}`, made by the page |
| `kind` | string | `grace`, `not_yet`, `unknown`, `pause_pushes`, `tenting_season`, `test`, `reading`, `shift`, `push_limit`, `vote` or `catchup_check` |
| `value` | boolean | the state the tap sets |
| `tapped_utc` | string | UTC, `YYYY-MM-DDTHH:MM:SSZ` |
| `nights` | list, optional | grace only: the night(s) the grace covers, `YYYY-MM-DD` (evening date), 1 to 7 |
| `called_utc` | string, optional | grace only: when grace was announced (UTC) |
| `until_utc` | string, optional | grace only: the announced end, if any (UTC) |
| `reason` | string, optional | grace only: `cold`, `ice`, `snow`, `storm`, `wind`, `lightning`, `weather` (weather) or `p_checks`, `event`, `game`, `other` (programmed) |

### Grace taps from the page

- **Grace:** `value: true`, `called_utc` (the posted time he enters, not later than the tap),
  `nights` (tonight plus up to 6 more, evening dates in Durham time), `until_utc` if announced
  (after `called_utc`), `reason` one of `weather`, `p_checks`, `event`, or absent (not stated).
- **No grace:** `value: false`, `nights: [tonight]`, no times.
- **Nothing announced yet:** `kind: not_yet`, `value: true`, the four tap fields only. The ledger
  files it as an `outcome_check` line: no call seen by `tapped_utc`.
- **Useful or not (step 4 P1):** `kind: vote`, `value: true` (useful) or `false`, `case`: the briefing's id. Optional; the latest
  per briefing wins. `bb.ledger taps` files it as a `vote` line; `bb.quality` and the Scorecard read it.
- **Daily push limit (step 4 Q2):** `kind: push_limit`, `value: true`, `n`: one of `config/alerts.yaml`
  `daily_limit.options`. The newest wins, against a change he asked for in words (`bb.pushtable.limit`).
- **Dry-run check-in:** `kind: catchup_check`, `value: true`, `nights: [last night]`. On dry-run
  mornings (config/ladder.yaml `rehearsal`) the catch-up card shows last night's saved readings and one
  "Got it" button. The ledger files it as an `outcome_check` line (`kville_catchup_dryrun`), never an outcome.
- A later tap for the same night replaces an earlier one in scoring (`ledger.latest_calls`); the
  ledger keeps both.

### Reading taps (`kind = reading`, the R9 reading box)

A reading tap has exactly the four tap fields above plus these, and none of the grace fields.
`value` is always `true`.

| Field | Type | Rule |
| --- | --- | --- |
| `read_utc` | string | the minute Owner looked at the app (UTC), not later than the tap |
| `app_f` | integer | the temperature the app showed, whole °F as displayed (the one input kept in °F, because it is the observation; `bb.readings` converts to kelvin) |
| `location` | string | the app's location setting: `27708`, `kville_gps`, `durham` or `other` |

`bb.readings ingest` files each valid reading once (by `tap_id`) under `data/kville/readings/`,
tagged prompted or spontaneous and in or out of the 21:00-02:00 ET window, with the section 19
context fields left empty for a later filler.

Runs never write `taps`. They validate each tap against this table, drop any that fail
(logged, never acted on) and copy the valid ones to the ledger once, keyed by `tap_id`.

## Batch file (`out/cards_batch.json`)

`{"writer": <slot>, "writes": [...]}`, 50 entries or fewer, each
`{op: "set", collection: "cards", doc_id, data}` and, once pinned, `if_version`. `bb.sendcards`
puts each card in its own file and prints the calls that send them.

## Control taps: shift strip and the two switches

| Kind | Fields beyond the four | Meaning; the latest tap wins |
| --- | --- | --- |
| `shift` | `day` (Eastern date), `shift` (`off`, `day`, `night`); `value` true | Owner's shift that day; `night` = the night beginning that evening |
| `pause_pushes` | none | `true` pauses pushes for `controls.pause_hours` (24) from the tap; `false` resumes |
| `tenting_season` | none | `true` / `false`; before any tap, `controls.tenting_default` |

`python -m bb.appstate --listing-dir out/taps/taps` writes `out/appstate.json` (shifts, paused
until, tenting) for the run's alert and card code.

## Morning catch-up and the WN3 line

- In season (`periods`), from `catchup.from_local` (07:12 ET) to `catchup.until_local`, if last
  night has no grace or unknown tap, the Now tab's top card asks "Last night: was grace called?"
  It writes a grace tap (`nights: [last night]`, `called_utc` from "Posted at"), a no-grace tap,
  or `kind: unknown` with `nights` only ("Don't know": an `outcome_check`, counted as missing).
- `ops/wn3/status` (`bb.cards.wn3_card`): payload `{cycle_utc, status}`; the footer reads
  "WN3 cycle 06Z ✓", amber past `stale_after_utc`, red one more period on or when failed.
- `kville/grace/night1` payload: optional `wn3` `{p_pct, cycle, counted, text,
  credit}` (WeatherNext's own chance; `counted` true only when model C made the number) and
  optional `night1_model_note` when a fallback model was used. The page shows `text`, then
  `credit`, as written.

- `kville/grace/night1`-`night7` payload: optional `changed`, a code-written line
  ("Up from 30% on Sat's card: newer ECMWF, GEFS and NBM runs (newest Sun 3 pm ET).") when `number_a_pct`
  moved `config/kville.yaml` `grace_card.changed_points` or more since the previous afternoon run's card
  for the same `night_date`. The page shows it under tonight's `why` and under the 7-night list.

## Evening ladder card

`kville/ladder/tonight` (writer = the ladder slot, `ld-<night>-<HHMM>`; `bb.laddernext.ladder_card`):
payload `{night, slot, status: ok|failed, next_update}`, plus when ok `{pct, word, text, model,
partial[], initcheck?, desk?, why?}` and when failed `{text}`. The page shows it under tonight's card only when
`night` equals tonight's `night_date`; stale after the next slot plus 40 minutes. Every word is
code-written: `text` ("Update 8:08 pm: 36% if nothing has been announced by now."), `model`,
`initcheck` (the INIT_ERROR_PERSIST shadow, "shown, not counted"), `desk`, `why` (the night
desk's one-line reason, "Forecast team: ...", no number; only in night_desk mode on), `next_update`.
Level 4.2 adds `reminder?` (the next app-reading prompt from `config/kville.yaml`
readings.prompts_local, until its 30-minute tolerance closes; `bb.ladder.reading_reminder`) and,
on a dry-run evening (`config/ladder.yaml` `rehearsal`), `rehearsal` (a fixed line saying it is a
rehearsal night). Both are shown as text, never pushed.

## Survey tap

`kind: survey`, `value: true`, `answers` `{act_at: {drive, flight, train, outdoor_event, trip},
swap_margin, home_by}` with values from `config/survey.yaml`, and `survey_version`. The Now tab
shows the survey until one of the current version is saved. `python -m bb.prefs` writes the
latest valid one to `config/preferences.yaml`.

## Standing Watch cards

Written by the morning slot (`dm-YYYYMMDD`) from `bb.watchcards`, all under the Now tab, rendered by the
generic card renderer (`title`, `probability`, `why`). Between mornings the hourly refresh (`bb.nowrefresh`,
writer `nr-YYYYMMDD`, 15 Dec 2026) rewrites the same cards with the newest runs' numbers and an `updated` line
("Updated 2:27 pm ET (NBM 18Z, GEFS 12Z). Cases open and close at the 7:12 am check."); it never closes a case. Cards:

| card_id | payload |
| --- | --- |
| `now/watch/summary` | `kind: standing_watch`, `level: summary`, `title` ("All clear for the next 10 days" or "Standing Watch: N cases"), `why` |
| `now/sw-<place>-<hazard>-<first date>/watch` | `level` watching, heads_up or closed; `title`, `probability` (0-1 or null), `why`, `first`, `last`; a closed case carries `hide_after_utc` |
| `now/wn3-<place>/watch` | `level: shown`, WeatherNext's next 15 days at home, labelled not scored |
| `now/<place>/models` | `kind: models` (16 Dec 2026, `bb.modelcards` in the hourly Now refresh): title "What each model says", `place`, `why` = one sentence per model (HRRR, RRFS, GFS, ECMWF ensemble, Canadian ensemble, WeatherNext 2) for the next 3 days, or from a plan's first day, ending "Reference only: the chances above come from NBM and GEFS.", `rows[]` {model, label, run_utc, days[] {date, high_f, low_f, rain_in, snow_in, p_snow_pct}} (rendered text), `updated`. Never changes a chance above it. |
| `now/<place>/trip` | `level: shown`, title "Your trip, day by day", `why` = the daily trip line (each trip day's chance of 1 in of snow, and a major storm when 10% or more); 15 Dec 2026 |

Any card whose `payload.hide_after_utc` has passed is not shown (the page filters it). Any card whose
`payload.show_from_utc` is still ahead is not shown either (step 4 Q1): the page and the chat read cards only
through `allCards()`, `card()` and `cardsUnder()`, which leave it out until then.

A full briefing's own page (24 Dec 2026, `bb.designer`): `briefings/<case>/latest` may carry `design` {enc: "gzip-base64", bytes, sha256,
parts[] {id, n, bytes, sha256}}, the index of the page in `scenes` (`page-<run>~<first 8 of sha256>~<n>`). The card names it only once every part
is there. The app shows it in a sealed frame above the whole written briefing (`app/longsky/js/61-briefpage.js`); a page that is missing,
altered or silent for 12 seconds gives way to the written briefing. Parts leave the database after `keep_days` (config/briefpage.yaml).

The morning's early edition (step 4 Q1, `bb.briefing.early_card`): `briefings/<case>/latest` with `status: team_meeting`,
`p_team` null, `label`, `show_from_utc` (6:58 am ET) and `late_after_utc` (from then the page says the team hasn't
finished). Written before the forecasters start; the finished briefing, or `team_unfinished`, overwrites it. A briefing
finished before 7:00 is written at once with `show_from_utc` 7:00 (its desk room card too).

## Briefings that always arrive (level R1 segment 7, `bb.sweep`)

The hourly watchdog runs the sweep after its own checks; every card below is written under the watchdog run's id
(`w<UTC>`) as writer.

| card_id | payload |
| --- | --- |
| `briefings/<case>/latest` | the case's Briefings card when the team didn't finish (re-run once, still stuck an hour later): the same fields as a desk briefing, with `status: team_unfinished`, `run_id: null`, `label` ("The team didn't finish this one, so this is code's own answer."), `fallback_source` `quick_take` \| `baseline` \| `none`, `retry` `{text, mode: "quick"}` (the page offers "Ask again" with it). A late desk run that publishes overwrites it (the one card with two writers, like the Now cards and the hourly refresh). |
| `ops/schedule/next` | `next[{what, at_utc}]` (the next morning briefing), `in_progress[{case, question, phase, since_utc}]` |
| `ops/briefings/subjects` | step 4 Q4, hourly, `bb.subjects`: `subjects` {<case>: {id, title}}, what each briefing is about, and `plan` when it is about one of his plans (`plans` when more than one), so its page lists it, so Briefings shows one row a subject. A `briefings/<case>/latest` card carries its own `subject` {id, title}; this list covers older ones. |
| `ops/reliability/week` | `days`, `delivered`, `due`, `team`, `fallback`, `missed[]`, `promised` (briefings that carry a promise: the morning one by 07:00, an asked full/standard one within 40 min; config/sweep.yaml `promise`), `on_time`, `late[]` {case, promise_utc, landed_utc or null when code answered, late_min}, `line` ("Briefings delivered: 5 of 5 in the last 7 days; 4 of 5 on time.") (step 1 F2 1.10) |
| `now/where/here` | segment 8, `bb.whereabouts.here`: `place`, `tz`, `source` home \| trip \| flight \| manual, `plan_id`, `line`, `local_time`, `lat`, `lon`, `flight` {plan_id, flight, to, lands_utc} or null, `sun` {elevation_deg, is_day, phase day \| golden \| civil_twilight \| nautical_twilight \| astronomical_twilight \| night, polar null \| night \| day, sunrise, sunset, dawn, dusk, next_sunrise, next_sunset (UTC)}, `next` {what move \| trip \| flight, place, at_utc, flight?}. `stays[]` {from_utc, until_utc or null, place, tz, source, plan_id, lat, lon} (`bb.whereabouts.stays`, 24 Dec 2026): the town he is in now and each he goes to in the next `stays_days` (config/whereabouts.yaml), in order; the page takes a coming day's town from it (`stayOn`), never from `place`. Phone location isn't available in the app frame; the timeline, trips and flights are the source. Step 4 Q4: his own say in Settings wins (`manual`): `until` (his next booked move, a week, or the day he named), `screen` (the Standing Watch's id for the place), `changed_utc` (when he last changed it; a weather card from before it is about the old place), `auto` {place, tz, source} (what the calendar says), `choices[]` {id, name, tz, lat, lon, screen}, `still` (true: ask him on the Dashboard if he is still there). His tap is a request whose text is "I'm here now: <name> (where <id>)" or "Follow my calendar again"; `bb.requests.take` does it in code and the page shows it with the tap (`whereSet`). A typed town is "I'm here now: <words>", which the desk places. |
| `now/minute/here` | step 4 V2, hourly from the minute-alert server (`bb.minutelink`): `place`, `at_utc` (the radar scan), `kind`, `line` (one sentence, code's odds), `minutes[]` [minutes after the scan, chance 0 to 1] every 2 minutes for 2 hours. Stale 2 hours after the scan. Absent where the national radar doesn't reach. |
| `now/sky/<spot>` | the live sky, hourly from the minute-alert server (`bb.minutelink.sky_card`), for where he is and the next plan within 48 hours: `place`, `lat`, `lon`, `tz`, `at` (the satellite scan, UTC), `line`, `look` (`bb/minute/skydoc.py`: grids packed as `{n: {name: [rows, cols]}, gz}`, `over`, `airports`, `rain`, `words`, `model`). The stored look leaves out the photo and the last hour; the "Bluebird sky" connector sends both. Always shown with its scan's own time; from 90 minutes on the page calls it an old look; a place out of the satellites' pictures has `look.none`, one he has left has only `gone`. |
| `now/storm/<spot>` | the Storm Table (level V7, `bb.stormrun`), for where he is, when a forecast centre has a new run out: `key`, `place`, `lat`, `lon`, `tz`, `storm` {pass_utc, share}, `ways[]` {pct, runs, name, short, means, away, pass_utc}, `matters` (enough runs bring rain or wind here for a line on Today; null when unread), `map` (the place's map in `scenes`, `storm-<spot>`, written once ever), `hide_after_utc`, `index` {bytes, sha256, parts[] {id, n, bytes, sha256}}: the whole table is in `scenes` as `storm-<spot>~<stamp>~<n>`, cut and checked as the 3D sky's parts are. Those fields are the next storm's. `more[]` holds each storm after it (`storm`, `early`, `ways`, `matters`, `hide_after_utc`, `index`; parts `storm-<spot>~<stamp>~s<2, 3, ...>-<n>`). `at` {place, lat, lon, tz, map}, on the card or in `more[]`: this storm is worked out for the place his plans put him at as it passes, not for `place`. `early: true` = too far ahead for tested odds: one way, whose `pct` is never shown. `model_index`, on the card or in `more[]`: the weather of each centre's own middle runs, for the page's model switch, read only when he picks a model (parts `storm-<spot>~<stamp>~m<1, 2, ...>-<n>`: `steps`, `n`, `km`, `by` {centre: [fields or null, one a way]}). In the table itself each way has `middle` and `middle_h` (the run drawn and the hour it passes), `cone` {band[] of [km east, km north, half-width km], `inside`, `of`, `hours` from the pass; null when there are too few runs or they are too far apart} and `by` {centre: {runs, middle, middle_h, cone, here}}, and `models[]` {model, runs, never, most: the way most of its runs go, "far", or null when split}. `none: true` when the storm it showed has gone. The percentages are model runs counted, one equal vote a centre; they are not the desk's forecast. |
| `now/stormteam/<spot>` | the team's take on each coming storm (`bb.stormteam`), beside `now/storm/<spot>`, written only when the ways changed or the words are old: `key`, `place`, `tz`, `made_utc`, `storms[]` {pass_utc, place, early, ways[] {name, pct, away}, takes[] {seat, name, take, watch, pick (index into this storm's own `ways`; null on an early look), models? {closest: ecmwf \| gfs \| geps, shift: closer \| farther \| same, back_snow: too much \| about right \| too little} (their calls on the models), sure toss-up \| leaning \| confident \| null}}. The page shows a take beside the storm that passes within 15 hours of `pass_utc`. Words are the seats', checked by code to hold no number. |
| `now/stormtrend/<spot>` | how each model's main runs have moved on each coming storm (`bb.stormtrend`), beside `now/storm/<spot>`: `key`, `place`, `tz`, `storms[]` {pass_utc, place, tz, models[] {model, label, runs[] {run_utc, pass_utc, km, side (km, + = one side of him, - = the other), toward} or {run_utc, none: true}, moved {km (- = closer), since_utc, across} or null}, spread {km}}, `record` {day, storms, models[] {model, label, km}}. The page shows it beside the storm that passes within 15 hours of `pass_utc`. |
| `now/weather/here` | segment 9, `bb.nowwx`: `place`, `source`, `lat`, `lon`, `obs` (nearest METAR: station, name, dist_km, obs_utc, age_min, old, raw, temp_c, dewpoint_c, wind_dir_deg, wind_ms, gust_ms, vis_m, vis_or_more, cover, flight_category) or null, `model` (Open-Meteo: elevation_m, current {t_utc, temp_c, feels_c, rh_pct, precip_mm, code (WMO), cloud_pct, wind_ms, gust_ms}, hours[12] {t_utc, temp_c, precip_mm, precip_prob, snow_cm, gust_ms, code}) or null, `issues[]`. SI; the page renders °F and mph. |
| `now/digest/latest` | segment 9: `items[]` {at_utc, kind briefing \| briefing_fallback \| push \| plan_added \| reply \| setting, text, refs} for the last 48 h, newest first (30 at most), `since_hour`, `more`. The page counts what he hasn't seen yet, with the replies (`talk/seen`, `inbox` in `app/src/js/25-seen.js`), by `at_utc`, `kind` and `refs`. |
| `now/dashboard/top` | segment 10, `bb.dashboard` (the Dashboard Editor, 6 am to midnight where he is; code's own top otherwise): `headline`, `headline_spans[]` {t, em}, `tone` calm \| heads_up \| alert, `highlights[]` {text, figures[{id, text}] (code-worded numbers to show beside the words), link {tab, id} or null}, `foot`, `by` editor \| code, `run`, `updated_utc`. Its words carry no digits. |
| `now/<place>/hours` | step 4 V4, hourly (`bb.pictures.build`), one a place on the screen; `now/at-<lat><lon>/hours` for a town he asked for by name (stays 24 h): `place`, `name`, `lat`, `lon`, `tz`, `steps[]` [valid_utc, [low, middle, high] K, the same for gusts m/s or null, cloud % or null, share wet, share snowing] at the ensembles' own 3-hour times (low and high: 8 of 10 raw futures fall between; not corrected, so the weather lands outside more often), `hourly` {run_utc, rows[] [utc, K, gust, cloud, rain m, snow m]} from HRRR (NOAA's own files, `bb.modelcheck` hrrr_hours) or null, `days[]` {date, partial, models {id: {high_k, low_k, precip_m, snow_m, gust_ms: ten members, or one value for a single run}}}, `models[]` {id, label, run_utc, ensemble, and for a model shown beside the others and counted in nothing: beside true, every_h (hours between its readings), lacks[] (quantities it doesn't forecast)} |
| `now/at-<lat><lon>/local` | 22 Dec 2026 (`bb.localcast`): a town's own forecast. Hourly for where he is, every place in his plans soon, every place he watches and the stations in `config/localcast.yaml`; written with the answer (hidden after `hide_after_utc`) for any other town he asks about. `kind: local`, `place`, `name`, `lat`, `lon`, `source` ("National Weather Service", or "computer models" abroad), `forecast_utc`, `periods[]` {name, start_utc, end_utc, high_k or low_k, chance ("40%") or null, short, words} (from models: `date`, both `high_k` and `low_k`, `short` null), `plain` (24 Dec 2026, optional: `bb.plainwx.words`, the week in lines: sky, humidity, feels-like, fog, wind, tides, sun, the past days; only the chat reads it), `alerts[]` {event, headline} or null when they weren't read. Reference only: no chance, push or K-ville number reads it. Trip cards (`trips/<id>/plan`, field `spot` {name, lat, lon}) draw it over the stay |
| `now/<case>/watch`, field `picture` | step 4 V4 (`bb.pictures.case`): `place`, `group`, `date` (the day its number is about), `days` (how many the case spans), `whose` (whose number the card shows: nbm, gefs, ensembles, ensembles+nbm or null), `quantity`, `line` (SI amount the chance is about, or null), `history[]` [at_utc, chance] where it changed; a null chance starts a stretch it wasn't tracked |
| `trips/<plan_id>/plan` | segment 11, `bb.wants`: `plan_id`, `type`, `title`, `start`, `end`, `want` {what, prefer yes \| no, groups} or null (status only), `status_line` (code's words), `meter` (flights: {level low \| watch \| high, share of the push line, groups, label "Weather at <airport> only; not airline delays."}) or null, `days[]` {date, <group>: {p, line, source, untested}}, `series` {what, points[{at_utc, value; null where a stretch without one begins}]} (last 7 days), `ended`, `outcome[]` {date, group, happened}, `as_of_utc`, `receipt` (19 Dec 2026, `bb.receipt`: an ended trip's "how it turned out", {title, lines[] (code's words), complete, written_utc}) or null, `dots` (21 Dec 2026, step 3 C2, `bb.dots.pooled`: the stay's snow as 20 real member totals, the three ensembles one equal share each: {dots_m[20] (m, sorted), line_m, at_or_above, families, as_of_utc}) or null, `answer` (21 Dec 2026, step 3 3.1, `bb.answers`: the plan's one answer to its snow question, read by every surface: {question_id, line_m, p, shown (rounded once), amount {p10, p50, p90} m or null, window {earliest_utc, likely_utc} or null, lead chance | amount, depth fast | full, version, issued_utc, inputs_utc, votes {centre: shown}}) or null, `changed` (21 Dec 2026, step 3 C2, `bb.wants._changed`: the stay now against the record 20-30 h before: {since_utc, as_of_utc, chance {then, now} | best_day {then, now}, middle_m {then, now}, earliest_utc {then, now}}, each part only when both records have it) or null, `band` (21 Dec 2026, step 3 C2, `bb.dots.band_pooled`: when snow falls over the stay, the three ensembles one equal share each, model blocks read whole: {band[] {start_utc, end_utc, share} (3-hour slots), earliest_utc (1 future in 10 has snow falling by then) or null, likely_utc (half of futures) or null, snow_share, families, as_of_utc}) or null, `hours` (22 Dec 2026, `bb.planhours`: the NWS hourly forecast over a plan of a day or less, one entry per end of a flight: [{at, start_utc, end_utc, low_k, high_k, pop, wind_ms, words, issued_utc}]) or null, `measured_at` (the station the odds are for, when it isn't the plan's own spot) or null. Every plan type has a card; `meter` is on every plan with weather he doesn't want (a flight's is the worse of its two airports); with no odds yet, `status_line` gives the day they start. Active plans and plans ended in the last 14 days.; step 4 V4: `series.what` (`whole stay` \| `best chance` \| `share of line`), `chart` (the place id of its hours card or null), `dots.by_model[]` {centre, dots_m (ten), share, beside true on WeatherNext's row (not in the 20 dots or the chance)} |
| `trips/<plan_id>/page` | 22 Dec 2026, hourly, `bb.planpage` (limits in `config/planpage.yaml`): a plan's own page, `#plan-<plan_id>`. `plan_id`, `spots[]` (one; a flight has both airports) {role, name, lat, lon, tz, covered, alerts[] {event, severity, onset_utc, ends_utc, text, do, by}, days[] (Weather Service periods by local day, SI; a part some of whose figures are Bluebird's own code's lists them in `engine[]`), notes[] (the local office's), forecast_utc, notes_utc, starts (the day its forecast begins, when too far out), through (the last forecast day, when the plan runs past it), missing[] (reads that failed; `alerts_as_of` / `days_as_of` say when the last good one shown was read)}, `judgement` {headline, points[] {text, figures[]}, tone, by code \| editor, written_utc}. `flight` (a flight plan only, 29 Dec 2026, `bb.flightodds`): `p` and `usual` {late30, late60, late120, cancel} (chances; the late ones count a cancelled or diverted flight), `word`, `by` forecast \| history, `run_utc`, `lead_h`, `drivers[]` {at from \| to, say}, `moved` {from, to, airline, history} (points of late60 each adds), `slots[]` {hour, late60, usual}, `faa[]` {airport, what, why, detail} on the day of travel, `trail[]`, `record` {words}; or `none` with the reason there are no odds. Code always words one; the Dashboard Editor's words replace it in the run it already makes, until the forecast under them changes or they are 9 h old. No card when every read failed. |
| `now/plans/asks` | 22 Dec 2026, `bb.plans.asks_card`, written by the 7:05 run, the hourly run and a yes or no: `title`, `why` (empty), `asks[]` {plan_id, type, title, found_in, start, end}: plans Bluebird found that wait for his yes; `hidden[]`: plan ids whose `trips/<plan_id>/plan` card the page must not show (waiting, refused or removed). His tap is a request whose text is "Yes, add this plan: <title> (plan <id>)", "No, skip this plan: ..." or "Ask me again about this plan: ..." (Undo); `bb.requests.take` does it in code. Any plan's card sends "Remove this plan: ...", "Put this plan back: ..." (Undo) and "Change the time of this plan: <title> (plan <id>) to <start UTC>/<end UTC>" the same way, and the page shows each with the tap (`planTaps`). A reply whose Confirm changes a plan carries `plan_change` {action, id, type, title, start, end}, so the page shows it with the Confirm. |
| `ops/health/now` | segment 9: `ok`, `pill` ("Desk OK" or "Desk: N issues"), `items[]` {key paused \| runs \| morning \| delivered \| start \| weather, ok, title, detail}. Step 1 F2 1.10: the morning item says when it landed against the promise ("This morning's briefing landed 7:16, 16 minutes late", not ok); `delivered` is not ok only when a briefing asked for in the last 24 hours never came; the week's late ones are its `detail`, a fact. |
| `ops/data/status` | level RD, hourly from bb.sweep (`bb.datastatus`): `checked_utc`, `all_current`, `line`, `groups[]` {key hourly \| desk, title, all_current}, `models[]` {id, label, group, have_utc, expected_utc, status current \| behind \| unknown, age_h}, `refresh_utc`, `desk` {run_utc, case, question} or null (the newest full desk run), `briefing` {case, question, delivered_utc, by team \| code} or null (the newest delivered briefing). |

A request waiting on a case (`replies/<id>/reply`, status `working`) turns `done` when the case publishes or falls
back; a fallback answer starts "The team didn't finish this one".

## Desk room and Scorecard rows

| card_id | payload |
| --- | --- |
| `desk/<case>/<run>` | `bb.deskroom` (run id lower-cased in the id; written with the briefing card at publish, by writer `desk-briefing`, and backfilled by the sweep for desk runs of the last 14 days): `case`, `run_id`, `question`, `tier`, `night_desk`, `issued_utc`, `events[]` {event, wording, team_pct}, `seats[]` {seat, name, model, effort, why_staffed, role analyst \| red_team, round, filed, `memo_summary`, `gut[]` {event, pct}, `moves[]` {event, code, mechanism, about, target, size (code-rendered, e.g. "-1.5 °F"), capped, verdict (Red Team: stands \| …), accepted, reason, status, alone_pct}, `dissent[]` {event, gut_pct, team_pct} (15 points or more), `evidence[]` {eid, kind, ref, text}, `evidence_refs[]`, `what_would_change[]`, `gaps[]`}, `red_team` {verdict, audit_findings[], bust_stories[], verdicts[]} or null, `chief` {decisions[] {seat, code, event, accepted, reason}, notes[]}, `path[]` {event, wording, label, steps[] {label, pct, kind baseline \| move \| together \| cap \| team}}, `follows`. Every number in its text is already rendered by code; a stale reference shows "(n/a)". |
| `scorecard/proof/latest` | `bb.proof`, with the other Scorecard cards. `summary` (`bb.judgments`; null if it failed, and the page then lists `tiles`) is the first screen: `headline`, `sub`, `judgments[]` {id questions \| rivals \| calls \| timing \| storms \| warnings \| models \| team, label, verdict, short (the same in few words), tone green \| amber \| red \| blue \| none, num, unit, evidence, few, marks[] (questions), closer / same / further (calls), storms (timing)}; `rivals` (`bb.modelrecord`: two past years replayed; null without its file) {place (nearest him), places[], seasons[], cells {place: {season or all: {line, what, without, who[] {id bb \| nws \| nbm \| gefs \| ecmwf \| wn3, name, by, off_f, off, highs, lows, lean}}}}, asked[] {id, name, right, n} (his own scored questions), how, caution}; `models` (`bb.placemodels`; null without its record) {spans[] (mine = his days, all = all time), places[] (every, then an airport id with his name for the place), stays[], best {span: [{id, place, name, off, note}]}, cells {span: {place: {line, rain_line, days, since, few, models[] {id, name, by, off, share (of the worst one's miss), even, since, rain_pct, lean, rain}, apart[], unused[] (the same fields: models no forecast of Bluebird's reads, never ranked)}}}, unused (the line above them), how}; `team[]` {who, name, job, did, stretches, needs, shown, result}. Each judgment opens `#scorecard-<id>`. `tiles[]` {id questions \| days \| words \| watch, label, line, early}; `misses[]` {kind call \| words, date, day, said, happened, official, case} (30 at most) and `miss_count`; `seasons[]` {id, label, questions, board {days, line, early, leads[] {id, label, temps[] {who, name, off_f, off, n, beside_f (the Weather Service on the same days), closer, margin, range}, wet[] {what, who, name, n, days, caught, false_alarms}}}}; `words` {checked, line, moves, kinds[], quotes[]}; `watch` {line, caught, heads_ups[], missed[], winters[]}; `trips[]` {plan, title, complete, rows[] {what, pct, one_day (the likeliest single day's chance, not the trip's), happened, measured, official, against_official}}; `votes`; `note`. °F figures are rendered by code. `storms` (`bb.stormscore`, rules in `ops/prereg/storm-score.md`; null if it failed): `code` {right, of, blind, luck, expected}, `team[]` {seat, name, right, of, blind}, `inside` {in, of}, `rows[]` a storm that has passed {day, place, counted, why, went, ahead, measured, inside, calls[] {who, seat, said, right}}, `waiting[]` {day, place, early, over, calls[]}, `how`. `storms.models` (`bb.stormgrade`): `tracks` by days ahead {storms, km, closer, won}, `snow`, `claim`, `habits`, `canadian` {storms, needs, km}, `live`, `calls[]`, `said[]`. |
| `scorecard/cases/latest` | `bb.scoretab`, daily at 9 am where he is: every question he asked, once. `line`; `cases[]` {case, event, question, wording, date, checkpoint, lead_h, team_pct or quick_pct (only a quick answer; quick_basis `history` = past years), baseline_pct, guidance[] {system, name, pct}, happened, measured, near_miss, brier_team, official {words, yes, right, made_utc} or null, against_official both_right / we_won / they_won / both_wrong / no_lean or null, verdict closer than / further than / same as the baseline (null for a quick answer), mark right / wrong / even / skipped (`bb.judgments.mark`), auto (a morning briefing, not his question), chat (asked in the chat), times_asked, earlier[] {case, asked_utc, pct}, follow_ups[] (his texts), still_open[] (wordings of the question's parts not over yet)}; `waiting[]` {case, event, question, wording, ends_utc, over, pct, times_asked, follow_ups[]}; `unscored[]` (the same plus why, happened, measured); `auto_unscored` (count); `note`. |
| `scorecard/season/archive` | `bb.scorecard` via `bb.scoretab`: `title`, `archive[]` {place, season, kind, not_independent, skill{nbm, members, baseline, wn3}, skill_90, temp_error_k, days}, `live[]`, `note`. Skill is unitless (0 = no better than climatology). |
| `scorecard/kville/reliability` | `title`, `backtest` {nights, bins[] {from_pct, to_pct, nights, said_pct, happened_pct, happened, few_nights}, what}, `live` {nights, bins[], what}, `note`. |
| `scorecard/seats/report` | `title`, `seats[]` {seat, name, runs, moves, kept, overruled, stands, challenged, models[] {model, runs}}, `note`. |
| `scorecard/lookback/latest` | `bb.lookcard`, daily with the others: what each forecaster said on every settled event (`#scorecard-forecasters`). `line`, `caution`, `how`; `events[]` {id, title, when, result, why, questions[] {ask, happened, days[] {day, date}, rows[] {who, name, forecaster, pct[] (one a day, null when it gave none)}}, said[] {who, name, line}}; `ideas[]` {id, name, idea, made, status, tests (later events it was checked on), first (how it fared on the event it came from)}. The words are the Scorekeeper's (reports/lookback); no score and no ranking. |
| `scorecard/records/latest` | `bb.recordcard` from `reports/scorecard/standings.json`: `title`, `lead`, `why`, `record`, `note`; `forecasters[]` {who, name, answered, checked, waiting, stretches, needs, shown, line, model, and once shown: results[], strengths[] {what, state held up \| early sign \| did not hold up, since, line}, echo}; `cuts[]` {id area \| weather \| lead, title, rows[] {id, label, places, waiting, who[] {who, name, stretches, result}}}; `roles[]` {id, name, job, early, lines[]}; `cost` {line, rows[] {name, share_pct, minutes}}; `others[]` {name, line, beside}. Every sentence is code's; no forecaster's score is in the card before `needs` stretches. |
| `scorecard/usage/week` | `weighted_tokens`, `sessions`, `weekly_pct` (null until calibrated), `budget_pct`, `groups` (`group`, `label`, `tokens`, `sessions` by kind of run, config/usage.yaml), `ceiling` (one weekly ceiling in weighted tokens, null until set), `ceiling_share`, `line` (code's words: use by kind, against the ceiling). |

## Dig deeper (level R1 segment 15, `bb.seatlive`)

The page fires a request with `mode: "live"` and `target` {case, run, seats[], kind chat \| argue \| cross}
(`BluebirdAssist.liveRequest(room, seats, text, kind)` builds it). The desk re-runs the case as a new case
(`<case>-N`, tier standard, about 40 minutes) with the pressed seats asked Owner's question on fresh data. Its reply
card is `working` until the new briefing publishes. The new `briefings/<case>-N/latest` card (and its desk room) carries
`follows` {case, run, request_id, seats, kind, text}: show it as an update of the earlier briefing. A live
request without a case is treated as `full`.


## Quick debate (level R1 follow-up F1, `bb.debate`)

The middle of three ways to make seats argue: instant (`BluebirdAssist.argue`, in the page,
seconds), **quick debate** (the real seat agents on the case as it stands, a few minutes) and dig deeper (`live`, a new
case on fresh data, about 40 minutes). A quick debate never changes a number.

The page fires `mode: "debate"` with `target` {case, run, seats[], kind argue \| cross \| chat, rounds 1-3}
(`BluebirdAssist.debateRequest(room, seats, text, kind, {rounds})` builds it). argue takes two to four seats, cross and
chat one (the Chief is implied, never listed). Seats must be in the desk room and not the Scout. A debate without a
case is treated as `known`.

Its reply card `replies/<id>/reply` is rewritten as each turn lands (status `working`, then `done` or `failed`) and
carries `payload.debate`:
- `case`, `run`, `kind`, `seats[]`, `rounds`, `status` (working \| done), `turns_total` (seat turns plus Chief
  questions; the close isn't counted);
- `turns[]` {n, seat (a seat id or `chief`), name, role turn \| question \| close, status ok \| held, text,
  evidence_refs[]}. A `held` turn failed code's number check twice: show its text ("held back") greyed;
- `chief_call` {text, recheck yes \| no, reason}, or null (a seat chat has no close);
- `followup`: when `recheck` is yes, the ready-made `live` request (everything but `sent_utc`, which the page adds when
  Owner taps "Re-check with the team"); otherwise null.

The transcript is also kept in the repo as `cases/<case>/debates/<id>.json`.


## The chat (rebuilt 24 Dec 2026; `app/src/js/96-chat.js`, `app/assist.js`, `bb.chat`)

One Chief answers in a sentence or two and points to the screen with the rest; `app/README.md` says how. Owner, 24 Dec: "i only want to hear from the
chief, unless i specifically ask to speak with a team member."

- **In the page, seconds.** Claude reads the app's screens and answers, or uses a tool. Chats are kept in `localStorage` key `team|one` and the `talk/one`
  document: `turns` [{who, text, at, chat (which chat it belongs to), links, acts [{did, req, undone}], name}], older turns without `chat` count as one chat.
- **At the desk, about three minutes.** When Claude calls `get_fresh_numbers` the page fires `mode: "chat"` with `target` {case (optional), seats (only
  a forecaster he asked for), kind `chat`} and `chat` {thread, history[], need, forecast, place}. `thread` is the chat's id (`t-` + 6-40 a-z0-9), `history` the
  last turns (eight at most, 600 characters each), `need` one line on what to work out. The desk answers as the Chief, or as the forecaster in
  `target.seats`, without spawning seats; `python -m bb.chat run --id ID -- <bb args>` runs a seat tool, or the quick take's pull (`pull --quick --case
  CASE`), and counts its output as evidence for the number check. The answer lands in the same chat, and is pushed.
- **A town's own numbers**: `chat.place` {name, lat, lon} is the town he asks about; `bb.requests take` prints its forecast as `local`. In the
  page, a fresh `now/at-*/local` card counts only for the town it names or a point within 1.5 km, never an airport's for a town.
- **Changes happen at once** (his answer 5a): the desk applies a plan change and the reply carries its Undo.

**Scoring chat questions** (22 Dec 2026, `bb.chatcast`, `config/chatcast.yaml`): `askedLines` returns `forecast`, what he
asked as up to two lines {what snow|rain|low|high|gust|thunder, over (in, °F, mph), place, lat, lon, from, to (local days)}.
Code answers carry it as `chat.forecast`, and the desk's `bb.chat frame` saves it as the case `cases/chat-<id>/` with fresh
odds. An instant answer saves a document in the `requests` collection instead: {request_id, text, mode `instant`, action,
door, sent_utc, status `answered`, forecast}. It shows no request row and has no deadline; the hourly watchdog frames it and
pulls its odds (code only). The page never writes odds.

The reply card `replies/<id>/reply` (mode `chat`) carries `payload.chat`:
- `thread`, `turns[]` {seat (a seat id or `chief`), name, text}: the seats' replies in order;
- `ran[]`: the bb commands run for this answer (shown as "Ran: bb ens ..." under the turns);
- `recheck`: one line when the question needs the whole team on fresh data, else null. The page shows it with a "Get a full briefing" button.
- `days[]` {place, what ("a low of 32°F or colder"), days[] {day, night, pct, temp_f or null, sure good \| fair \| rough}}: when he asked which days, or
  about each one, every day's chance (bb.dayodds). The page draws them as one small row of bars, and the next message reads them.
`answer_md` holds the same words for the push: the Chief's as they are, a forecaster's as `**Name:** text`.


## Contract v2 (level R1 segment 17, `config/contract.yaml`)

The redesigned page reads the cards above. Retired at go-live, with what replaces each:

| retired | replaced by |
| --- | --- |
| `now/<plan_id>/trip` | `trips/<plan_id>/plan` |

Kept at go-live, shown by the page as desk notices (Plans, the Dashboard's desk section for warnings, the data screen; with `now/plans/suspect`): `now/plans/next` (the 7:05 run's
Registrar check: plans waiting for his yes, removed plans, flight mismatches, "Plans not refreshed") and `ops/commit/<slot>`
(a run could not push). Nothing else carries those lines, so they are still written.

Until `v2_live` is set, every card is still written (the current page reads them). From go-live `bb.cards` drops
retired cards from every batch. The builder then deletes the old documents `python -m bb.cards prune --listing-dir DIR`
lists: the retired cards, plus any card more than 14 days past its stale time outside `briefings`, `desk`,
`scorecard`, `replies`, `knows` and `context`. From segment 17 the sweep also writes `context/pack/core` and the four
`knows/*/list` cards every hour, so the page and the chat door always have the current core.
