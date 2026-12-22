# Runtime facts (test `runtime-facts`)

A plumbing check for the test routine: does a session started by the routine load Bluebird's hooks and settings,
reach the repository, and see the network policy of `bluebird-run`? Code records the facts; you only run it.

1. Run `uv run --frozen python -m bb.testfire facts --run RUN`. It writes `ops/runs/testfire/facts-RUN.json`.
2. Its last line is this run step's last line.
