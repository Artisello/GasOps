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
