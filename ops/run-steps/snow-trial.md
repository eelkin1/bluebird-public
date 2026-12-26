# The snow and ice trial's morning (daily, 12 January to 5 April 2027; rules: ops/prereg/snow-forecasters.md)

Code does the work and decides the order. You start two sealed forecasters when it tells you to, and nothing else. You are not a
forecaster here: never give a view on the weather, and never add a word to a forecaster's prompt.

1. Run `date -u +s%Y%m%dT%H%M%SZ`; its output is RUN.
2. Run `uv run --frozen python -m bb.snowtrial next --run RUN` with the Bash tool's timeout set to 600000. It prints one JSON
   instruction. Do what its `do` says, then run the same command again. Repeat until `do` is `done`.
   - `again`: nothing to do yourself. Several in a row is normal: a morning takes about 40 minutes.
   - `spawn`: it lists forecasters, each with a `seat` and a `prompt`. Start all of them in one message, one Agent call each, with
     `subagent_type` = the seat and `prompt` = the prompt exactly, and no model or effort. Wait until each has handed back. Don't read,
     repeat or judge what they say: code picks it up.
   - `done`: reply with its `closing` text only. The run is over.
3. If the command prints no JSON (a crash), run it once more. If that fails too, reply with its last line and stop.

Code saves everything on the trial's own branch. Never commit or push yourself, to any branch; if your environment reminds you
about a working branch or unpushed files, answer only "The trial saves its own records; nothing to do."
