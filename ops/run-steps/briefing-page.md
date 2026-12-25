# A page for a briefing that went out without one (test `briefing-page`; 24 Dec 2026)

Success: Owner's newest full briefing without a page has one in the app, with its words, numbers and time unchanged. Nobody is notified.

1. Run `uv run --frozen python -m bb.designer again`. It prints `case` and `run`. If `case` is null, the test is `ok`: every briefing has its page.
2. Read `ops/run-steps/desk-briefing.md` and follow its step 2 and *Writing cards to the app* with that CASE and RUN. Code starts at
   the page: it asks for the Briefing Designer, the page's files and the card, then says `done`.
3. The test is `ok` if `closing` says "page: in the app". Your last line is `closing`, with anything that was refused on the way.
