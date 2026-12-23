# Does an answer reach the app the way desk-request.md sends it? (test `request-cards`; 22 Dec 2026)

Sends Owner's newest answered request to the app again, unchanged, through the steps a real answer takes. He sees nothing new.

1. Run `uv run --frozen python -m bb.testfire answer-batch --run RUN`. It prints `batch` and `doc_id`.
2. Read `ops/run-steps/app-tools.md` and follow only its section *Writing cards to the app*, with BATCH = that `batch`.
3. Run `cp out/versions.json out/versions-before.json`, then read the app's `cards` again as `ops/run-steps/app-tools.md` says. The
   test is `ok` if the card's version is one higher than before. Your last line is `doc_id`, the two versions, and whether files or `parts` were used.
