# The plan, fixed before the first forecast

Locked on 24 December 2026, before any of the test's pages was made.

**The question.** Trained code already turns the public numbers into good forecasts. Can Claude forecasters who start from that code's numbers improve them, and if so, is it by reasoning about the weather or by reading what people wrote?

The first study (74 mornings, 60 airports) found the forecasters 7% closer than the National Blend. Ordinary trained code, fed the same numbers and learning from the past alone, then did as well. So this study doesn't ask again whether forecasters
beat the Blend. It asks what they add to the best code we could build.

## What was already chosen, and on what
Everything below was built and chosen on the first study's 74 mornings, "the development mornings". They train the code. None of them is ever scored here.

- **The upgraded code.** Five groups of new numbers were tried, by a rule written before the first try (`develop.py`): add each alone, keep it only if it gains in 90 of 100 redraws of whole weeks, then drop any that the rest does better without. Kept: Europe's AI model (AIFS) for everything, wind for the rain questions, and cloud for highs and lows. Left out, because they didn't earn it: how far the models disagree, and how each model's last runs have moved. Against the first code this
  made the miss 3.5% smaller on rain and 8.8% smaller on highs and lows, measured on the same mornings it was chosen on, so expect less here.
- **How much of a forecaster's change to believe.** Three versions were scored on 40 of the development mornings (2,184 questions, 160 answers): the full change, half of it, and at most 5 points of chance or 1.5°F. **The verdicts use the full change.** It did best in both (d) and (e): 1.2% and 1.6% closer than the
  code, against 0.7% and 1.0% for half and 0.6% and 0.7% for the cap. Its lead over the other two is itself within luck. Scaling every change up or down, the best size was a quarter to a half larger than what they gave, so nothing says they overreach. All three are reported.
- **What the development mornings can't settle.** Whether forecasters help at all: (d) was 1.2% closer than the code (99% range -0.3 to 2.7) and (e) 1.6% (-0.2 to 3.6). They changed 4 to 6% of the numbers. Changes that named the setup did the helping, and those that named a trend did not, on only 68 changes, so
  the forecasters' instructions were left as they were. On those mornings the forecasters worked under slightly different standing instructions from the ones used here (same page, same task, but with file tools to read the page and hand in the answer). The development mornings lie between the test's mornings, in the same months, so the code's new inputs were chosen in the same kind of weather they are tested in. That favors the code a little, not the forecasters.

## Five steps
Each step adds one thing to the one before, so every gain has one cause.

| step | what it is |
|---|---|
| (a) | the National Blend's **13Z run**, which came out after the cut-off, so it is newer than anything the others read |
| (b) | the first trained code |
| (c) | the upgraded trained code |
| (d) | two forecasters who start from (c)'s number beside every question, on a page **without any person's words** |
| (e) | two forecasters who do the same, on the same page **with** the local office's discussion, the airports' own forecasts, and the national centers' discussions |

(d) and (e) are each the plain average of two models' answers, Opus 5.6 and Sonnet 5.6, at medium effort. The page for (d) shows every number (c) reads, run-to-run trends and the Weather Service's point forecast included, so forecasters can't win by having extra numbers, and code can't either.
They hand back only the numbers they would change. Each change must name its reason: the setup, a trend, or (in (e) only) a person's words. A change without one isn't counted, and is reported.

## The mornings and the questions
- **144 mornings** from 13 May to 20 December 2026 that no forecaster has seen, ten airports each, drawn by lot, one from each of ten regions. The draw had 147. Three were dropped before any forecast, on no look at the weather: 14 May, because its page had been used to test the program; 14 July, because its archive holds one file every page needs only as reposted a day later; and 30 September, because its archive lost one.
- The code needs at least 20 earlier mornings to learn from, so the first weeks have no number to start from. No forecaster is asked about those. That leaves **127 mornings, 254 pages of five airports, and 1,016 answers**.
- **The cut-off** is 6:15 AM Eastern. Every model file's own posting time was checked against it. Bulletins and airport forecasts carry only the time in their heading, so any stamped in the last ten minutes is left out. Where an archive has lost one of a model's older runs, the page leaves that trend out; the code doesn't use trends.
- **The questions**, 14 for every airport: the chance of 0.01 in of rain in the daytime 12 hours today and 1, 2 and 4 days ahead; the chance of 0.25 in 1 and 2 days ahead; the high today and 1, 2 and 4 days ahead and the low 1, 2 and 4 days ahead, each as three numbers (10, 50 and 90%, each meaning "at or below"); and one yes-or-no question about tomorrow's high. Today and the yes-or-no question are in no verdict.
- **Nothing of the Blend's is converted.** Its rain chances and its 10, 50 and 90% temperatures are its own.
- **Not here:** January to April, because the models remember that weather. Snow, ice and wind.

## The trained code
Two ordinary methods, averaged: a regression, and boosted trees (scikit-learn, settings in `rival.py`, fixed). It is trained afresh each week on earlier mornings at all 60 airports, only those more than five days back, so every outcome it learns from was in. It learns from the test's own past mornings too, as a live system would. It meets the
Blend's change to version 5.1 (3 November) as it came, like everyone else.

## The main questions
One to four days ahead. Rain, a quarter inch, and highs and lows count equally: each one's gain is a percentage of its own miss.

1. Does the first trained code beat the newer Blend? (b against a)
2. Did the upgrade make the code better? (c against b)
3. Do forecasters improve on the upgraded code, without a person's words? (d against c)
4. Do a person's words make those forecasters better? (e against d)
5. With everything, do forecasters improve on the upgraded code? (e against c)
6. And on the hardest fifth of the questions alone? (e against c)

Rain is scored by the squared miss. Highs and lows are scored by the quantile score, in degrees, on the three numbers. **"Yes" means the whole 99% range is on the better side**, when whole blocks of 7, 14 and 28 days are redrawn and the widest of the three ranges is used. Anything else is "can't tell" or "no, worse". "Can't tell" never means "the same".

**Hard questions** are the fifth, kind by kind and day by day, where the Blend, the American members and the European members stand furthest apart at the cut-off. The list is sealed in the pages' keys before any forecast, and no outcome went into it.

**The verdict is over every question**, changed or not, so a few safe changes can't look good. Beside it, in every table: how often each forecaster changed a number, the changed ones graded alone, and the same moves in full, halved, and capped at 5 points of chance or 1.5°F.

**How small a gain it can see.** If 127 mornings behave like the 40 development ones, a true gain over the code of about 1.1% for (d) and 1.4% for (e) would be called "yes" four times in five. What a person's words add, (e) against (d), would have to be about 1%, and the development mornings showed 0.4%, so question 4
  may well end as "can't tell". The hardest fifth alone would need about 2%.

## What each outcome would mean
| if | then | and the desk should |
|---|---|---|
| 3 is yes | forecasters add skill the best code lacks, by reasoning over the same numbers. Rare, and the claim that needs the most doubt | have it repeated before relying on it |
| 5 is yes, and 4 is yes | they add skill by reading people | use them for that, and say so |
| 5 is yes, 3 and 4 unclear | they add skill, but the study can't say how | use them, and keep measuring |
| only 6 is yes | they help on hard days | let the code stand, and let them override it on hard days only |
| none is yes | no clear sign they improve the numbers | let code make the numbers, and keep forecasters for the briefing and the warnings |

`grade.py` picks the line by this table.

## Clues, not verdicts
Everything else: by days ahead, kind, region, month and reason given, each forecaster alone, before and after 3 November, while the code had few mornings to learn from and after, quiet questions, the other two rules for a move. Many are looked at, so some will look good by luck.

## Rules
- No outcome is fetched on the runner's computer until every answer is locked. The lock keeps a fingerprint of every file.
- An answer marked "remembered" is left out.
- Before the first forecast, each model is asked for the highs of up to 200 of the study's place-days with no data. If its highs follow the real ones better than luck would in 999 tries of 1,000, that goes at the top of the report.
- The run may be stopped for time or cost, never for results. The pages are in random order, so an unfinished run is still graded, on what it has.
- Every departure from this plan is listed in the report.

## What it can't show
Winter and spring before May. Snow, ice and wind. Places without an airport. The value of the written briefing. And it is still a look back: the live desk saves its forecasters' numbers beside the Blend's every morning, and that record, made before the weather happens, is the last word.
