# Warm-season playbook (April to October): a stub until level 6.1

Level 6.1 fills this from live warm-season cases and the summer 2025 replays. Until then, what holds:

- **Thunderstorms.** Common busts: morning clouds and rain stabilise the air; storms form earlier or
  later than shown; the cap holds. SPC outlook odds are the chance within 25 miles of a point, so the
  chance at the point is lower. Timing matters more than totals for most of Owner's plans.
- **Rain timing.** Owner usually asks "when" and "how much", not "whether": give the window when it
  starts and ends, and the amount range code gives (`base-<event>.members_total_p10_m` to `_p90_m`).
- **Heat.** Durham and Boston heat is about the afternoon high and the overnight low staying up; the
  trip-wire lines in `config/tripwires.yaml` decide when it matters to a plan.
- **Tropical systems.** Track uncertainty dominates beyond a few days; the National Hurricane Center's
  cone is the official view; argue track only with evidence two centres share.
- **No registered warm-season mechanisms yet.** A move needs a `NEW_*` mechanism that names something
  code can check, or no move at all. "No basis" is a good answer where your tools don't reach.
