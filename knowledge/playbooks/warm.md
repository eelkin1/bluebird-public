# Warm-season playbook (April to October): storms, rain timing, heat, tropical systems

Background every seat may use in the warm season. It is knowledge, not procedure: use what fits the case.
Mechanism codes are the registered moves in `config/mechanisms.yaml`; code applies them and recomputes, so you
argue the physics and never hand-tune a percentage. All six warm-season moves are provisional: no live case has
scored them yet.

## Will it storm here?

- **Where the number starts.** The National Blend's chance of a thunderstorm at the place. In Durham and Boston code
  corrects it from two summers of station reports, because the Blend covers an area and runs high for one point
  (`reports/thunder.md`). It is proven only for Durham, 2 to 8 pm and 8 pm to 2 am; any other hours, and Boston, read
  "uncalibrated". Your job is what the correction can't see: today's cap, cloud and
  boundaries.
- **When.** `bb rain` lists the storm chance by three-hour block, and the hourly runs show when storms fire. Timing
  matters more than totals for most of Owner's plans. Give a window (earliest, most likely, latest).
- **Honest limit.** Nobody can say which neighbourhood gets hit. Say odds for hours and a place, never "it will storm at
  six", and say what he would see first (towers building, wind shift, a line on radar to the west).
- **In Durham** most airport thunder comes in the afternoon, with a second share in the evening, and July is the peak.
  Boston has far less, because cool sea air caps the shore; storms often weaken as they reach the coast.

## The four ingredients

Storms need all four at once. Name each one's state; the missing one is the forecast.

| Ingredient | Read it from `bb sounding` | What to ask |
| --- | --- | --- |
| Moisture | column water, dew point | Does dry air mix down by afternoon and take the fuel away? |
| Instability | fuel from the mixed low levels (the one that stands for an afternoon) | Will the ground get as warm as the model has it? |
| Lift | not in a sounding: a front, trough, sea breeze or outflow edge | What sets it off, and where is it at the hour that matters? |
| Shear | wind change up to six kilometres | Weak: short pulse storms, scattered. Strong: lines and rotating storms that last. |

The **cap** is the warm layer that holds air down. A strong one with no lift means a hot, dry afternoon under a high
storm chance. If it breaks late, the storms are fewer and stronger.

## The usual busts, and the move for each

| What happens | Move | Direction |
| --- | --- | --- |
| The cap holds, or breaks when models kept it | CAP_HOLDS | `S-under`, or `S-over` |
| Cloud and rain left from the night keep the ground cool, or clear early | MORNING_CLOUD_STABILISES | `S-under`, or `S-over` |
| An outflow edge, sea breeze or front arrives at the place, or stays away | BOUNDARY_TRIGGER | `S-over`, or `S-under` |
| Storms run earlier or later than shown, so they miss or hit the hours asked | STORM_TIMING | either |
| Dry ground and deep mixing make a hotter afternoon (wet ground the reverse) | DRY_MIXING_HEAT | the high, up or down |
| Storms or their cool outflow arrive before the day's peak | STORM_OUTFLOW_COOLS | the high, down |

- Aim the first four at `S-over` (likelier) or `S-under` (less likely) on a storm, rain or gust event. A storm event has no
  spread to widen.
- One cause, one move. A cap that holds because morning cloud kept it cool is one argument, not two.
- The Blend already averages many models. "The models show storms" is not an argument; "the sounding's cap is stronger
  than this morning's balloon showed" is.
- Watch the first storms. Yesterday's outflow edge and a decaying overnight cluster set up today's, and models place both
  poorly.

## How bad would they be?

- The Storm Prediction Center's risk level, its odds, and the likely storm type: a line passes in an hour, scattered
  cells can take all evening. Its odds are for severe weather anywhere within 25 miles, so the chance at the place is lower.
- **Durham, January to April: strong shear with little fuel** makes squall lines and brief tornadoes. Never dismiss it
  because the fuel is low. `bb sounding` flags it and gives SHERBS3 (one or more is a warning); read it with SPC.
  At night or over trapped cold air the fuel can sit above a cool surface: the table then adds "raised fuel".
- Gusts come from storms more than from the pressure pattern, so the Blend's gust figures understate a storm's gust.

## Rain timing

Owner usually asks "when" and "how much", not "whether": give the window when it starts and ends, and the amount range
code gives (`base-<event>.members_total_p10_m` to `_p90_m`). For an outdoor plan the useful answer is the driest stretch
(`bb rain --dry`).

## Heat

- It is about the afternoon high and an overnight low that stays up. The trip-wire lines in `config/tripwires.yaml` decide
  when it matters to a plan.
- What beats the forecast high: an early storm or its outflow, cloud, wet ground. What tops it: dry ground, a downslope west wind.
- Boston: a sea breeze can stop the shore's climb by midday while the suburbs keep heating. Logan is not the inland suburbs.

## Tropical systems

Track uncertainty dominates beyond a few days. The National Hurricane Center's cone is the official view and covers the
centre only: rain, tornadoes and wind reach well outside it. Argue track only with evidence two centres share.
