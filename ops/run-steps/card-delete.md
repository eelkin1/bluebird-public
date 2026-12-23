# Card delete probe (test `card-delete`; step 1 F1 item 4)

Answered in December 2026. It was written for the ArtifactData tool, which runs lost on 22 Dec 2026: rewrite it for the tools in
`ops/run-steps/app-tools.md` before running it again.

Question: can a run take a card off Owner's page, through the same ArtifactData tool runs use to write cards?
Later work (F2 1.4, "nothing expired on screen") depends on the answer. The probe card is `ops/test/delete-probe` (document id `ops~test~delete-probe`);
no page view reads `ops/test/` cards, so Owner never sees it. APP is the URL in `ops/policy/app.json`.

ArtifactData refuses a write to a document that already exists unless the write carries that document's current
version (`version_mismatch`). Whenever a write below touches the probe while it exists (the `delete`, or the `set`
if an earlier run left the probe behind), add its version from your latest `list` to that write entry, in the
field the tool names for it (`if_version`). Everything else in the write stays exactly as in the file.

1. `uv run --frozen python -m bb.testfire probe-card --run RUN` prints the two batch files.
2. ArtifactData: action `list`, url APP, collection `cards`, out_dir `out/probe/first`, again with its cursor while it
   says there are more pages (to see whether the probe is
   already there, and its version). Then action `batch`, url APP, `writes` = the `writes` array of the `set` file.
3. ArtifactData: action `list`, url APP, collection `cards`, out_dir `out/probe/before`, the same way. Then
   `uv run --frozen python -m bb.testfire probe-listed out/probe/before` (expect `present`).
4. ArtifactData: action `batch`, url APP, `writes` = the `writes` array of the `delete` file, with the probe's version added. If the tool
   refuses the `delete` op, note its exact words and go to step 6.
5. ArtifactData: action `list` again into `out/probe/after`, the same way, then `probe-listed out/probe/after` (expect `absent`).
6. The answer: "deleted" if step 5 printed `absent`; otherwise "not deleted" with the tool's words. If the card is
   still there, set its `stale_after_utc` is already 30 minutes out, so leave it. Your last line is the answer.
