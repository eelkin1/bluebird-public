# Records

`airport-snow-odds.csv` holds one row for each morning's forecast, airport, day and snow amount, starting 17 December 2026.
It grows by one morning a day.

| Column | Meaning |
| --- | --- |
| `forecast_made` | The date the forecast was made (UTC) |
| `for_day`, `days_ahead` | The day it is for, and how many days ahead that was |
| `airport` | Boston, Raleigh-Durham, Hyannis or Newark |
| `event`, `snow_at_least_inches` | `snow` is 1 inch or more that day, `heavy snow` is 4 inches or more |
| `american`, `european`, `canadian` | The share of that ensemble's members with that much snow |
| `average` | The three shares averaged, each centre counting once |
| `happened` | `yes`, `no`, or blank: the day isn't over, or no measurement was found |

These are raw model shares, not the desk's final forecasts. A morning is left out for every airport if any airport or
model is missing.

Sources: NOAA's GEFS (public domain), ECMWF open data (CC BY 4.0) and Environment and Climate Change Canada's GEPS through
[Open-Meteo.com](https://open-meteo.com) (CC BY 4.0), each turned into a snow chance by `bb`. Results are NOAA's daily snowfall
measurements; Hyannis uses a nearby volunteer station because the airport doesn't measure snow.

This service is based on data and products of the European Centre for Medium-Range Weather Forecasts (ECMWF). Copyright © 2026
ECMWF. Source: [www.ecmwf.int](https://www.ecmwf.int). This ECMWF data is published under a
[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/) licence. Bluebird has
modified it. ECMWF does not accept any liability whatsoever for any error or omission in the data, their availability, or for
any loss or damage arising from their use.

Data Source: [Environment and Climate Change Canada](https://eccc-msc.github.io/open-data/en/licence/). Bluebird has modified it.
[Weather data by Open-Meteo.com](https://open-meteo.com/) ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)).
