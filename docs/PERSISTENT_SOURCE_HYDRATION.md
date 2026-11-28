# Persistent source hydration (P3.2)

The Source Health panel and the final live system-status diagnostic/export read a temporary projection of existing SQLite cache entries. Opening these diagnostics does not call providers, update cache acquisition timestamps, record a new HTTP attempt or mutate the live session. The physical balance still uses its explicitly selected-day evidence; the source-health window is independent. Historical archive views do not opt into live hydration.

- Eurostat: known national monthly cache key, original parser, validated public bundle.
- ARERA: standalone CMEM,m cache, original parser and original acquisition timestamp. Does not require matching Eurostat periods. Previously loaded price evidence remains available if the standalone cache is invalid; the shared monthly refresh attempt is not proof of ARERA-specific failure.
- ENTSOG SRG: existing cache-only monthly/range loader with two monthly windows and its bounded recent-range scan. Prefer a later eligible day, then greater 14-day coverage, then newer acquisition. Aggregate bundle acquisition remains the existing loader's aggregate timestamp, not a row-level vintage. No change to physical selected-day computations.
- GIE: existing national inventory cache projection when absent in diagnostic state; preserve original dates and recorded refresh failures. Does not repair failed provider requests.
- ACER: existing official CSV parser and byte limit.
- Weather: at most eight known cache metadata entries per kind; exact period key, size and original vintage checks, existing gas-day parser, overlapping diagnostic windows. No weather recovery when disabled; outlook remains forecast, never observed.
- Terna electricity: existing consuntivi are session-local and not persisted by this change. A missing session is explicitly noted. GME and other private or licensed/session-only data are not added to persistent storage.

Cached observations retain source freshness, period, partiality and original acquisition metadata. A restored cache is not an API reachability test. Invalid or future raw evidence is excluded, and one source failure does not block the rest. The diagnostic row can identify restored_from_cache. The shared store must still exist on the deployed filesystem; this does not add durable storage across host restarts or guarantee coverage. Additional local cache read/parse cost is unmeasured.

Five offline tests cover independent monthly evidence, invalid price fallback, SRG 14-day window and unchanged balance, inventory recovery, weather vintage/disable policy and ACER invalid/future cache. Existing source adapters and SQLite schema remain unchanged; no new dependencies or provider calls. Live data availability requires a fresh deployment check.
