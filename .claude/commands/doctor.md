---
description: Check Bluebird's health and list what's broken, worst first, with the fix for each
argument-hint: optional number of days to look back (default 2)
---
DAYS = $ARGUMENTS if it is a whole number from 0 to 30; otherwise (empty, or anything else) DAYS = 2.

Read-only: change no file, push nothing, start nothing. Run
`uv run --frozen python -m bb.doctor --days DAYS` and reply with its output exactly as printed,
then one line: "Fixes are explained in ops/runbook.md (R1-R11)." If it printed nothing or
crashed, reply with its last line and "bb doctor itself failed; see ops/runbook.md R9."
