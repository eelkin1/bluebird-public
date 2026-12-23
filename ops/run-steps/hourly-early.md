# The hourly run, started early by a builder (test `hourly-early`; Owner, 22 Dec 2026)

The same work as the scheduled hourly run, sooner: newest model data in, the app's cards refreshed. Code leaves alerts to Owner's
phone, and missed or stuck briefings, to the scheduled run.

1. Run `uv run --frozen python -m bb.earlyrun claim`. If it prints `refused`, another run has the turn: your last line is its
   reason, and the test is `failed`. Otherwise RUN is the `run` it prints. Use that RUN, not FIRE, below.
2. Follow `ops/run-steps/watchdog.md` from its step 2, with that RUN, until `do` is `done`. If it ever asks for a notification to
   his phone, don't send one: that is a fault. Answer it as failed, and say so in your last line.
3. Your last line is RUN and the `closing` text.
