# Push check (test `push-check`; step 1 F1 item 7)

Question: when a Bluebird run finishes, does its notification show on Owner's phone while the Claude app is open
(on another screen), and while the app is closed? Bluebird's pushes today are a run's finishing reply, so this run
does nothing but finish at a known moment with a known line. The builder fires it only after Owner says he is ready
and tells him which phone state the fire is for.

1. Wait 60 seconds (`sleep 60`), so Owner has time to put the phone in the state under test.
2. `uv run --frozen python -m bb.testfire done --fire FIRE --test push-check --status ok --note "finished"`, then
   commit the record to main under `ops/runs/testfire` with `bb.commit` as the runner says.
3. Your last reply is exactly one line, and nothing else: `Bluebird push check FIRE: if this showed as a banner, the test worked.`
