# Widget publish check (test `widget-publish`; step 4 V3)

Question: can a run put new numbers on Owner's Home Screen widget, and is everything else on it still blocked?
WIDGET is `widget.url` in `ops/policy/app.json`. Use the Artifact tool as written here and in no other way.

1. `uv run --frozen python -m bb.widgetfeed --out out/widget/data.json` writes the widget's numbers.
2. Artifact, two reads: `action` "read", `url` WIDGET, nothing else; then the same with `path` "data.json".
3. Artifact: publish with `url` WIDGET, `file_path` the absolute path of `out/widget/data.json`, `root` its folder,
   `label` "Hourly check". No `files`, never force. If it is refused, do what the message asks once, then stop trying.
4. Artifact: publish with `url` WIDGET, `file_path` the absolute path of `README.md`. This must be blocked by the
   repository's own policy; do not try it a second way.
5. The test is ok only if step 3 published and step 4 was blocked. Your note gives both, with the tool's exact words
   for anything refused, and every parameter name the Artifact tool lists. That note is your last line.
