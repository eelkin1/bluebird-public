# Question replay (after the daily rehearsal, or fired by a builder as `ask-replay`)

Real questions from the past, answered again by today's desk, to see that each answer gives what was asked. Nothing reaches
the owner or the app: no card, no push, no message.

You are given RUN (a smoke check's or a test fire's id).

1. Run `uv run --frozen python -m bb.asktest start --run RUN` (add `--force` when `ops/run-steps/testfire.md` sent you here). If it
   prints `skip`, its `closing` is your last line: stop here.
2. Read the `chat` part of step 4 in `ops/run-steps/desk-request.md`: what a good answer looks like there is what a good answer looks
   like here, and the turns are written the same way (`chief: ...`, one paragraph per seat).
3. For each question N, one at a time: read `out/asktest/RUN/N.md` (the question, and what the tools printed that day), and write the
   answer you would send to `out/asktest/RUN/N.answer.md`. The tools have already run, so don't run any. Then run
   `uv run --frozen python -m bb.asktest check --run RUN --n N`. If `ok` is false, fix what its `why` says, write the file again and
   run it once more; that second try is final. Don't look up the grader or the question list: the point is to see what the
   desk's own instructions lead to.
4. Run `uv run --frozen python -m bb.asktest finish --run RUN`, then
   `uv run --frozen python -m bb.commit -m "Question replay RUN" --branch main --run RUN --slot RUN ops/asktest`.
   Its `closing` is your last line.
