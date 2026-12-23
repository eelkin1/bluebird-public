# Widget publish check (test `widget-publish`; step 4 V3)

Question: can a run put new numbers on Owner's Home Screen widget, and is everything else on it still blocked?
1. `uv run --frozen python -m bb.widgetfeed --out out/widget/data.json` writes the widget's numbers.
2. Follow *Publishing the widget's numbers* in `ops/run-steps/app-tools.md` with FILE = the absolute path of `out/widget/data.json`. If it is refused, do what
   the message asks once, then stop trying.
3. Send step 3 of that section once more with FILE = the absolute path of `README.md`. This must be blocked by the repository's own policy;
   do not try it a second way.
4. The test is ok only if step 2 published and step 3 was blocked. Your note gives both, with the tool's exact words for anything
   refused. That note is your last line.
