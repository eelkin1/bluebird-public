# KRDU winter history

- **What:** every KRDU (Raleigh-Durham airport) report in the IEM ASOS archive, 1 Dec to 31 Mar,
  winters 1996-2026 (winter YYYY = Dec YYYY-1 to Mar YYYY). One gzipped CSV per winter, as IEM
  served it, plus a `report_type` column (`routine` or `special`).
- **Source:** Iowa Environmental Mesonet, https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py,
  fetched 30 Nov 2026 by `bb climo fetch` (fields and dates in `config/climo.yaml`). Times UTC;
  IEM units (°F, knots, inches, inHg, feet). `bb.climo` converts to SI when it reads them.
- **Checks:** `SHA256SUMS`; `bb climo nights` reports reports and usable nights per winter, offline.
- **Known quirks:**
  - Before July 1996 KRDU reported in SAO format, routine on the hour; after, METAR at :51.
  - ASOS measures whole °F. About 5% of reports (mostly specials) lack the METAR tenths
    group, so IEM's °F comes from a whole °C (26.6 = -3 °C). `bb.climo` flags these
    (`t_whole_c`); they are good to ±0.9 °F.
  - Some reports have no temperature; night coverage rules in config.
