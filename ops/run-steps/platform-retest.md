# Platform re-test

A builder created this one-off task with the scheduled-task tool from inside the build project, with one harmless
read-only weather connector granted. Question: what does such an agent-created task actually get? The answers
decide how far the hourly tick can go (plan Q0). Never call a connector tool; only look for it.

1. Run `date -u +t%Y%m%dT%H%M%SZ`; its output is RUN.
2. `uv run --frozen python -m bb.testfire facts --run RUN` (settings, SessionStart hook, repo, network).
3. Use ToolSearch with the query "tomorrow weather". Note whether any `mcp__Tomorrow` tool is listed (do not call it).
4. Note whether a file named `CLAUDE.md` is in your context (look for the line "Bluebird is a personal weather
   desk" under a "Bluebird repository" heading in what you were given at the start; do not open the file to
   check). The old canary marker was removed at the lock (step 2 L1).
5. `uv run --frozen python -m bb.testfire done --fire RUN --test platform-retest --status ok --note "connector:
   <yes|no>; claude.md canary in context: <yes|no>"`
6. `uv run --frozen python -m bb.commit -m "Platform re-test RUN" --branch main --run RUN --slot RUN ops/runs/testfire`
7. Reply with the facts line from step 2 and the note from step 5.
