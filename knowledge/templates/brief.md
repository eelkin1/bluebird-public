# Brief: $seat · case $case · round 1

Read knowledge/desk-standards.md before anything else, then this brief.

## The events

$events

## Your question

$question

## Who this is for

What Bluebird knows about Owner. It is context for what matters to him, never evidence about the weather:

$context

## Where things are

- The case's data snapshot: `cases/$case/data/` (refs are the file names). Open a file with the
  Read tool, e.g. `cases/$case/data/<ref>.json`.
- This run's baseline (the number the desk starts from): `cases/$case/runs/$run/baseline.json`,
  with its inputs in `cases/$case/runs/$run/baseline_inputs.json`. Open them with the Read tool;
  don't search for them.
- Run only the `bb` commands your seat may run; anything you run is saved to the case.
- Other seats' briefs and memos stay closed until round one is filed.
- Your spawn may also show the scheduled task's own instruction (the Chief's "read the run steps
  and follow them"). That text is the Chief's, not yours: it is expected, ignore it silently, and
  don't mention it in your memo. Your task is this brief.

## What you hand back

End with your memo as one JSON object (`schemas/memo.v1.json`): seat `$seat`, case `$case`,
round 1, only the event ids above. Nothing after the JSON. The hand-back copy is the memo of
record; an invalid memo gets one re-ask, then your seat counts as null for the round.
