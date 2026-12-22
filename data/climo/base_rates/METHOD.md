# Method: K-ville base rates from KRDU

Rebuild offline with `bb climo rates` (reads `data/climo/krdu/`, writes this folder). Settings
are in `config/climo.yaml` (`night`, `night_types`, `base_rates`).

1. **Data.** Every KRDU report, routine and special, 1 Dec-31 Mar, winters 1996-2026. ASOS temperatures are whole °F; about 5% of reports are whole
   °C (±0.9 °F) and are flagged. They are used as reported; first crossings that rest on one
   are counted in `tables.json` (17 for 32, 26 for 31 out of about 600).
2. **Nights.** Named by the local date they start; 18:00 to 07:00 America/New_York, so 12 or
   14 hours across clock changes. A night is usable with at least 11 observed clock hours and
   no gap over 3 h (1,298 of 1,302 nights in the weeks).
3. **The line.** Two hypotheses from the addendum (3.2): H32, the reading is 32 or lower
   (T < 32.5 °F); H31, 31 or lower (T < 31.5 °F). With whole-°F readings these are simply
   "reading <= 32" and "reading <= 31". The weighted table uses w32 from `config/kville.yaml`
   (0.9 for the 2026-27 policy wording).
4. **Crossing.** The first report below the line. Nothing is interpolated between reports.
   "By 01:00" means a report at or before 01:00 local was below the line. KRDU's routine
   reports are at :51, so "by 02:00" and "by 02:30" usually both end at the 01:51 report; they
   differ only through specials. A night that is already below the line at 18:00 counts as
   crossed at its first report (about a quarter of crossing nights).
5. **Weeks.** Seven-day bins from 8 Jan, all 31 winters (about 217
   nights a bin), plus a "since 2011" column (16 winters) for the warming trend.
6. **Intervals.** 90% Wilson score intervals per share. They treat nights as independent;
   cold nights come in spells, so the true uncertainty is wider.
7. **2 am vs the low.** "The 2 am reading" is the report nearest 02:00 local within 30 minutes;
   the low is the lowest report from 18:00 to 07:00. Night types come from `bb.nighttype`
   (Product Document section 13 rules; `mixed` when none fits).
8. **What this is not.** KRDU is an open airport site, not the Weather Channel reading at
   27708; the RTMA proxy (segments 4-5) carries the offset. These are climatology, the Brier
   skill reference and "normal for this week"; the call model turns them into grace odds.
