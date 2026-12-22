# Winter playbook (December to March): storms, damming, overnight lows, K-ville nights

Background every seat may use in the cold season. It is knowledge, not procedure: use what fits the
case. Mechanism codes are the registered moves in `config/mechanisms.yaml`; code applies a move to
every member and recomputes, so you argue the physics and never hand-tune a percentage.

## Durham: cold-air damming (the wedge)

- Signs: high pressure to the north or northeast, a northeast surface wind east of the mountains,
  a ridge of high pressure bulging south along the Piedmont.
- Types: classical (a strong high to the north feeding cold air south; ends slowest), hybrid (a
  weaker high helped by cooling from falling precipitation), in-situ (made almost entirely by
  precipitation cooling; ends fastest). Name the type before you lean colder.
- Models erode shallow cold air too early and make the cold layer too thin and the warm nose too
  thick (NWS Raleigh and NC State; Ellis et al. 2022). A surface too warm under the wedge is
  CAD_COLD_BIAS (°F); an end later than models show is CAD_EROSION_LATE (hours). RRFS has no
  damming record yet.
- What ends it: a cold front, the high moving offshore, the low passing north, or daytime heating.

## Boston and the coast

- In coastal storms a coastal front often separates snow inland from rain at the shore; onshore
  east or northeast wind warms the coast. Place the rain-snow line against Logan, Route 128 and I-495.
- Early-season ocean water is warm; late-season water is colder and less of a problem.
- Cape Cod: ocean influence dominates and snow is usually lighter than inland, except ocean-effect
  bands in cold north to northeast flow over Cape Cod Bay, which models place poorly.
- Stations: KBOS; on the Cape KHYA, KCQX, KPVC, KFMH; New York KJFK, KLGA, KEWR; Durham KRDU and
  ECONet DURH.

## Overnight lows: night types

| Night type | How it cools | Model behaviour | Usual move |
| --- | --- | --- | --- |
| Clear and calm | Fast drop once the surface decouples, slow slide to dawn | Often too warm at open, low-lying sites | RADIATIONAL_DECOUPLING |
| Post-frontal, windy then decoupling | Mixed early; plunges once the wind drops | Wind drop-off timing often wrong | RADIATIONAL_DECOUPLING |
| Clouds arriving | Fast early fall, then a stall | Cloud timing errors of an hour or more are common | CLOUD_ARRIVAL_TIMING |
| Cold front | Cold air arrives on the wind; can cross at any hour | Good on timing | Usually none |
| Cloudy and damp (the wedge) | Barely cools; drizzle | Often too warm; erodes the wedge too early | CAD_COLD_BIAS, CAD_EROSION_LATE |
| Precipitation into dry air | Falls toward the onset wet-bulb within an hour or two of steady precipitation | Often misses the drop | EVAP_COOLING_ONSET |

Evidence: cloud cover and its arrival time from storm-scale runs and `bb wn3 cloud`; whether the wind
goes calm and when (`bb wn3 wind`, HRRR and RRFS 10 m wind); ECONet DURH's 9 m sensor reading warmer
than its 2 m sensor means the surface has decoupled; dry afternoon air means fast cooling and the dew
point is a rough floor on clear, calm nights; snow cover strengthens cooling; cold advection.

## K-ville nights

- The arbiter is The Weather Channel app's reading at K-ville, an observation-dominated blend over
  a model first guess. Monitors anticipate: say how the reading moves after each checkpoint (about
  midnight and 2 am), not only whether it crosses. The line is `config/kville.yaml` `threshold.card_copy`.
- Code learns and applies the TWC correction (the app minus the airport) and says whether it is
  still provisional. Never add your own correction on top, and never up-weight HRRR because it may
  feed the app.
- ECONet DURH sits about five miles from Cameron at a water reclamation plant: a lower bracket and a
  decoupling detector, not K-ville's temperature.
- The evening night check (gated nights): app reading with its minute, RTMA at K-ville, KRDU, the
  app-minus-RTMA gap; cooling and decoupling; code's crossing window ("if it gets there, most likely
  between ..."); the numbers code re-anchored; whether code's flip rule fires (code decides).
- No linear extrapolation: cooling slows overnight and stops under cloud; code carries the current
  model error forward with a decay (`bb initcheck --apply` is code's, not a seat's).

## Common winter busts (for the Red Team and everyone)

Coastal storm: the track shifts late, the storm forms later or farther offshore, the cold air erodes
faster or holds longer. Ice and mixed precipitation: the warm layer is a little warmer or colder than
shown; surface cold lasts longer in damming. Snow amounts: a band sets up nearby, a dry slot, the
snow ratio is wrong. Overnight lows: cloud arrives before the drop, the wind stays up, the air is moister.
