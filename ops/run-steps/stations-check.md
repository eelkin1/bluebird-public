# Do the nearby stations answer? (test `stations-check`)

Code reads the stations near K-ville from the Weather Service once and keeps how many answered.

1. Run `uv run --frozen python -m bb.stations check --run RUN`. It writes `ops/runs/testfire/stations-RUN.json`. Run it once.
2. Its last line is this run step's last line. If it says no nearby stations, the test's status is `failed`.
