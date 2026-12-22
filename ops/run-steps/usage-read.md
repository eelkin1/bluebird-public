# Usage figure probe (test `usage-read`; step 1 F1 item 5)

Question: can a scheduled run read the account's own usage figure (how much of the week's limit is used)? Step 4's
Q0 would use it to slow work down before the limit, instead of asking Owner. Never ask Owner for usage numbers.

1. `uv run --frozen python -m bb.testfire probe-usage --run RUN` looks for usage fields Claude Code keeps on this
   machine (key names only) and writes `ops/runs/testfire/usage-RUN.json`.
2. Use ToolSearch with the query "usage limit" and then "rate limit". Note the names of any tools that look like
   they report your account's usage. Do not call any of them that would change anything.
3. Your last line: "usage figure: <where it can be read, or none found>", naming the tool or file.
