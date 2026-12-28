# The forecasting engine's morning (daily, 5:50 am in New York; config/engine.yaml, bb.enginerun)

Code does all of it. You run six commands in order and report one line. Never give a view on the weather, and never change a number.
The desk's 6:15 am briefing reads what this saves, so start at once and add nothing in between.

1. `uv run --frozen python -m bb.enginerun ready` (Bash timeout 600000). It waits for the morning's last file and prints `ready`, `again` or `late`.
   After `again`, run it again. After `ready` or `late`, go on: a file that is still late is left out by name.
2. `uv run --frozen --with scikit-learn==1.10.0 python -m bb.enginerun morning` (timeout 600000). It pulls, checks, makes the numbers and saves
   them on the branch `claude/engine`. If it crashes, run it once more: a morning already saved is never made twice, and what hadn't been saved yet goes out then.
3. `uv run --frozen --with scikit-learn==1.10.0 python -m bb.enginewn3 morning` (timeout 600000): the silent second version. If it fails, leave it and go on.
4. `uv run --frozen --with scikit-learn==1.10.0 python -m bb.enginerun settle` (timeout 600000): what happened eight days ago. If it fails, leave it: the
   next morning settles it, and the daily watcher sees that it left no record.
5. `uv run --frozen python -m bb.samedayrun ready` (timeout 600000). It waits for 6:00 am in New York and prints `ready` or `again`. After `again`, run it again.
6. `uv run --frozen --with scikit-learn==1.10.0 python -m bb.samedayrun morning` (timeout 600000): the first of the day's six silent same-day numbers, what happened
   eight days ago, and once a week its lesson. If a line says FAILED, leave it: the daily watcher sees it.

Reply with one line: the morning's date, how many places and numbers it saved, what was missing or odd, the second version's line, the settle line, and the same-day moment's line. Then stop.

Code saves everything on the engine's own three branches. Never commit or push yourself, to any branch; if your environment reminds you about a
working branch or unpushed files, answer only "The engine saves its own records; nothing to do."
