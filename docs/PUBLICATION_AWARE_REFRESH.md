# P4.6 — Publication-aware refresh

This changes automatic request eligibility, not data quality, source TTL diagnostics,
or observation timestamps. Explicit refresh and cache-only modes keep their existing
semantics. No new endpoints or packages.

| Source | Behaviour |
|---|---|
| ARERA CMEM,m | Existing 12h interval if previous month absent; 24h once present (monthly publication). |
| Eurostat | 8h near month end (20th onward), otherwise 24h; heuristic, not a promised publication calendar. |
| ACER LNG | Latest weekday 18:00 CET + 30m buffer; reuse when that edition has a non-null EU assessment, max 72h. Missing expected edition: retry after 2h only within six hours after the expected release, otherwise existing 24h interval; immediate check on crossing a new slot. No holiday calendar. |
| GIE AGSI+/ALSI | On automatic latest closed-day incomplete successful retrieval, wait until 19:30 CET + 30m buffer before retrying. Failed transport, historical and manually selected ranges retain existing retry policy. Cold backfill is unchanged. |
| ENTSOG / GIE IIP | Keep existing bounded event and physical-flow policies. Event publication is not a daily fixed-time promise. |
| Open-Meteo | Successful ERA5 archive refreshed once per local civil day, outlook retains 6h cycle. Failed archive retains prior retry behaviour; per-kind attempt timestamps. Explicit refresh retains original loader semantics. |
| Terna | Existing scheduling and explicit acquisition unchanged; API recovery remains P4.7. |

Sources: https://www.arera.it/area-operatori/prezzi-e-tariffe/valore-cmemm-vulnerabili
(ARERA publishes within first two working days); https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Natural_gas_supply_statistics
(55-day reporting deadline, not actual release); https://acer.europa.eu/gas/lng-price-assessment
(weekday before 18:00 CET); https://www.gie.eu/press/gie-further-boosts-its-transparency-platforms-for-gas-storage-and-lng/
(daily 19:30 CET); https://open-meteo.com/en/docs/historical-weather-api (ERA5 daily with five-day delay; existing seven-day archive cutoff unchanged).

All polling extensions bounded; revisions can arrive earlier or later. No confirmation
promotion. Existing freshness thresholds may mark a reused cache as stale, by design;
a deliberate defer is not a refresh failure. Live request savings are not yet measured.

## Public market imports — December 2026

Eurostat `nrg_cb_gasm` uses the documented JSON-stat API, six existing balance items and explicit country/energy-unit filters. Dense/sparse cells, array/object category indices and a global status string use the same validated parser. Invalid cube dimensions/cell positions are rejected before caching. The latest period is the latest non-missing observed consumption month; the dataset update timestamp retains its timezone and precision and is not an individual cell's publication timestamp. HTTP requests explicitly accept JSON, with a 5s connect / 20s read timeout and one attempt. A documented asynchronous warning is deferred without polling in a loop. Existing SQLite keys and TJ/3.6 conversion are retained.

ARERA CMEM,m remains an official public HTML-table download, not a fabricated REST API. EUR/MWh is located by its header, so column order and a separate year header do not change the unit. Identical repeated month/value rows are deduplicated; conflicting values reject the acquisition and preserve the prior valid cache. No acquisition date is substituted for an unknown publication timestamp. CMEM,m, IGI, LNG assessments and the ACER LNG–TTF benchmark remain distinct series.

ACER TERMINAL remains the official historical CSV endpoint. Its background scheduler now uses the same publication window as the loader, tracks the latest EU assessment independently from other available price fields, and measures cache age from the actual acquisition rather than the last cache read. It checks a newly crossed publication window even after weekend cache reuse. It retains explicit missing values and signed benchmark spreads. Monthly and secondary recovery respect a provider's saved Retry-After even for a forced refresh; HTTP 429 on monthly sources also activates the existing denial cooldown.

Real smoke on 3 December 2026: all three official endpoints returned HTTP 200; validated Eurostat October 2026, ARERA November 2026 and ACER 2 December 2026. A second check used the real loaders and SQLite cache, then disabled network access and injected transport failures to verify unchanged original acquisition timestamps and last-valid fallback. These are point-in-time integration checks, not publication-availability guarantees. Automated CI tests are offline fixtures. No new dependency, endpoint discovery job, page or data model.

References: [Eurostat API](https://ec.europa.eu/eurostat/web/user-guides/data-browser/api-data-access/api-detailed-guidelines/api-statistics), [JSON-stat](https://json-stat.org/format/), [ARERA table](https://www.arera.it/area-operatori/prezzi-e-tariffe/valore-cmemm-vulnerabili), [ACER TERMINAL](https://aegis.acer.europa.eu/terminal/price_assessments).
