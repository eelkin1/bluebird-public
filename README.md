# Bluebird

A personal weather desk. A team of Claude agents acts as a small forecast office: analysts read the models, a Red
Team argues that they are wrong, and a Chief writes the briefing. A Python package, `bb`, computes every number they
cite. The agents argue in physical terms ("the clouds hold in, so the low is 3°F warmer") and code turns that into odds.

This is the public copy of a private project that one person uses every day. It holds the code, the agents'
instructions, the settings and most of the tests, plus one table of daily snow chances. It leaves out that person's records
(questions, plans, travel, past briefings), data that belongs to others, and the build history. Names, places, dates and ids that pointed at the owner
are swapped for examples, so you will meet an "Owner" who travels to "East Sampleton".

## How a question becomes a forecast

1. **Frame it.** "Will it snow Friday?" becomes an event that can be scored later: how much, where, by when.
2. **Get a starting number.** `bb` pulls the ensembles (American, European, Canadian), the National Blend and
   WeatherNext 3 where it can, and makes a baseline chance.
3. **Argue.** Each analyst works from the same data without seeing the others, and proposes moves with a physical reason.
4. **Attack it.** The Red Team and the Wildcard look for what everyone missed.
5. **Decide.** The Chief accepts or rejects each move. Code turns the accepted ones into the final odds, within limits.
6. **Check it.** Code refuses a briefing with a number that isn't in the record, and an editor reads it as the reader will.
7. **Score it.** The next day, code compares every number with what happened.

[docs/how-it-works.md](docs/how-it-works.md) has the longer version, with where to look in the code.

## What's here

| Path | What it holds |
| --- | --- |
| `bb/` | The workstation: data, odds, the desk's sequence, scoring. Tests in `bb/tests/` |
| `.claude/agents/` | One instruction file per forecaster |
| `knowledge/` | The Chief's charter, desk standards, playbooks for winter and warm weather |
| `config/` | Places, models, thresholds, limits. Values live here, not in code |
| `app/` | The app page (`app/src/` and `app/longsky/` build `app/page.html`) and the Home Screen widget |
| `ops/` | Hooks and policies that limit what an agent may do, and the steps each scheduled run follows |
| `records/` | Daily snow chances at four airports since December 2026, and what happened |
| `schemas/` | The shape of a forecaster's memo |
| `study/` | A sealed test of the forecasters that anyone can run on their own computer: start with `study/README.md` |

## Try the tests

Needs Python 3.13 and [uv](https://docs.astral.sh/uv/). The tests run offline.

```sh
uv sync --frozen
uv run pytest
```

Several hundred tests are skipped here because they replay recorded days that aren't shared.

## Good to know

- It is built around one person, so running your own copy takes real setup: your places, your own Claude scheduled
  tasks, and keys for the few sources that need them. There is no installer yet.
- Comments cite things like "JC-41" or "level 4.3". Those are entries in the private build log.
- It is a hobby project, not an official forecast. For warnings, use the [National Weather Service](https://www.weather.gov).
- Forecast data comes from NOAA/NWS, ECMWF open data, Environment and Climate Change Canada, the Iowa Environmental
  Mesonet, Open-Meteo.com (CC BY 4.0) and Google DeepMind's WeatherNext 3 (experimental). Each has its own terms.
- Free to use, change and share under the [MIT licence](LICENSE), as long as you keep its copyright notice. The licence
  covers this project's own code and text. Weather data and weather service text, in `data/`, `records/` and the tests, stay
  under their sources' terms.

**European model credit.** Copyright © 2026 ECMWF. This service is based on data and products of the European Centre for
Medium-Range Weather Forecasts (ECMWF). Source: [www.ecmwf.int](https://www.ecmwf.int). This ECMWF data is published under a
[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/) licence. Bluebird has
modified it: it corrects the data for each town and mixes it with other models. ECMWF does not accept any liability whatsoever
for any error or omission in the data, their availability, or for any loss or damage arising from their use.

**Open-Meteo credit.** [Weather data by Open-Meteo.com](https://open-meteo.com/), under a
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) licence. Bluebird has modified it.

**Canadian model credit.** Data Source:
[Environment and Climate Change Canada](https://eccc-msc.github.io/open-data/en/licence/). Bluebird has modified it.

**Files under other licences.** The MIT licence does not cover these:
- `app/longsky/campus/duke-west.json`, the campus map, is made from OpenStreetMap and Overture Maps data and is available
  under the [Open Database License](https://opendatacommons.org/licenses/odbl/1-0/):
  [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright), Overture Maps Foundation. Its trees come from the
  canopy height map by Meta and World Resources Institute ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
- `data/backtest/ecall/q_fit.json` was fitted partly on past WeatherNext 3 forecasts by Google DeepMind
  ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). It holds fitted numbers only, no forecasts.

This copy is made by a script from the private repository. Changes made here directly are overwritten.
