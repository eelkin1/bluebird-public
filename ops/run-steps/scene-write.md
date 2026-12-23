# Scene write probe (test `scene-write`; V1 The Column, segment 1)

Answered in December 2026. It was written for the ArtifactData tool, which runs lost on 22 Dec 2026: rewrite it for the tools in
`ops/run-steps/app-tools.md` before running it again.

Question: how can a run put a 3D scene (hundreds of KB) on Owner's page? Two answers matter: whether the
ArtifactData tool can write a document from a local file (so the scene never passes through your context), and
how large a document it accepts. The probe cards are `ops/test/scene-probe-small` (20 KB) and
`ops/test/scene-probe-big` (200 KB); no page view reads `ops/test/` cards, so Owner never sees them.
APP is the URL in `ops/policy/app.json`. Never paste the big file's content into a tool call.

1. `uv run --frozen python -m bb.scenefire batches --run RUN` prints the probe files.
2. Read the ArtifactData tool's own description and parameter list (from your tool list, not from a file). Record:
   - `uv run --frozen python -m bb.scenefire note --run RUN --key params --text "<every parameter name, comma-separated>"`
   - `... --key file_write --text "<yes: the parameter that takes a local file for writes | no>"`
   - `... --key limit_text --text "<any size limit its description states, quoted; or none stated>"`
3. ArtifactData: action `list`, url APP, collection `cards`, out_dir `out/scene-probe/first`, again with its cursor while it
   says there are more pages (versions of any probe
   left behind; a write to an existing probe needs its version as `if_version`).
4. If file_write is yes: write the BIG probe by that file parameter (the `set_big.json` batch, or `card_big.json` if
   the tool wants one document), then the small one the same way. If no: write ONLY the small probe, by passing the
   `writes` array of `set_small.json` exactly; skip the big one and note `big` as "skipped: no file write".
   Record each outcome: `note --key small --text "<written | refused: tool's exact words>"`, same for `big`.
5. ArtifactData: action `list`, url APP, collection `cards`, out_dir `out/scene-probe/after`, the same way. For each written probe:
   `uv run --frozen python -m bb.scenefire listed out/scene-probe/after --id ops/test/scene-probe-<small|big>`;
   add its printed `blob_chars` to that size's note (20000 and 200000 mean whole).
6. ArtifactData: action `batch`, url APP, `writes` = the `writes` array of `delete.json`, each with its version from
   your latest list (leave out a probe that isn't there). Note `deleted` as "yes" or the tool's words.
7. `note --key answer --text "<file write yes/no; largest whole document seen>"`. Your last line is that answer.
