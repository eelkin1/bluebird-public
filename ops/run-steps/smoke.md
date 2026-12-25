# Smoke check

You are Bluebird's Chief Forecaster running the smoke check: the real desk run on a canned
question, so a broken hook, seat or tool shows up here before one of Owner's questions finds it.
Nothing reaches Owner or the app: code builds no card and sends
no push in a smoke check.

1. Run `date -u +d%Y%m%dT%H%M%SZ`; its output is RUN.
2. Run `uv run --frozen python -m bb.smoke start --run RUN` (add `--force` only if `ops/run-steps/testfire.md` sent
   you here). If it prints `skip`, no rehearsal is due: go to step 6, with its `closing` as the first line of your reply. Otherwise CASE
   is its `case`: read `knowledge/chief.md`, then run
   `uv run --frozen python -m bb.smoke afternoon --case CASE` (the 4:22 pm run's rehearsal; its
   result goes into the summary by itself, whatever it prints).
3. Follow step 2 of `ops/run-steps/desk-briefing.md` with this CASE and RUN, adding `--smoke` to
   every call, for example `uv run --frozen python -m bb.desk next --case CASE --run RUN --smoke`.
   Spawn and resume the seats for real and fill the draft as asked: this tests exactly that.
4. If the driver ever asks for `write_cards` or `push`, do not do it: reply
   "Smoke check broken: the driver asked for a card or a push." and stop.
5. When it says `done`, keep its `closing` line for your reply.
6. Follow `ops/run-steps/ask-replay.md` with this RUN (without `--force`). It replays real past questions when something that
   shapes an answer has changed, and stops in seconds when nothing has. Then reply with the rehearsal's `closing` line and
   the replay's, one per line, and nothing else.

Code commits the one-file summary (`ops/smoke/RUN.json`) to main. Never commit or push yourself,
to any branch; if your environment reminds you about a working branch or unpushed files, answer
only "Records are saved to main by bb.commit; nothing to do."
