---
description: Show the Bluebird team's reasoning and dissent for the latest number on a case
argument-hint: optional case id (default: the most recent published case)
---
CASE = $ARGUMENTS (if empty, the most recently published case under `cases/`).

Read-only: change no file, run no fetch, start nothing. Find the case's latest run with a
`briefing.md` (`ls cases/CASE/runs/`). Reply with that briefing's part 4 (The argument) and part 8
(Dissent) exactly as rendered, then one line naming the run time. Never retype or recompute a
number: copy the rendered lines. If the case has no published briefing yet, say so in one line.
