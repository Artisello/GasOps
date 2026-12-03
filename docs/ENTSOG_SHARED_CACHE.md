# ENTSOG shared cache and first map load

## Root cause and delivery

The December 3 exports show a 69-unit ENTSOG enrichment plan paused after two accounted units, HTTP 503 with Retry-After 60s. The 14-day bulk flow had one successful group and one failed group; later multi-indicator attempts also timed out. A new host previously had no current local evidence and depended on these live acquisitions. Same-process background sharing alone does not survive replacement of an ephemeral Streamlit host.

The app now installs `data/italian-network/entsog-cache.json` into its ordinary SQLite source cache **before starting the worker and rendering the page**. This performs no HTTP request. The JSON contains only the original public Italian OPD catalogue, bounded native bulk responses for the verified map groups and bounded native SRG sector responses. Original acquisition times, source periods, units, publication flags and raw-response provenance remain intact. Bulk copies retain their existing documentary/partial qualifications; importing them does not certify publication, pagination or revisions. Runtime databases, journals, GME/Terna data, credentials and session state are never exported.

The existing public background worker checks a single public GitHub data-branch file at most hourly. Failures wait fifteen minutes and retain both local and previously validated remote data. This route is independent from an ENTSOG pause; it never clears Retry-After or retries the provider early. A shared-cache checkpoint wakes an already open map while its live-provider job is still pending. Native source keys and validators are reused by the map, point cards, history and source health, with no second observation model or map.

Automatic date selection uses the latest recent day with at least 80% of the best observed flow coverage, matching the existing system-status coverage rule. Explicit user-selected dates are preserved. The fallback is limited to the preceding seven days and prominently shows its real date. Missing cells remain absent. The map displays numeric flow coverage separately from the detailed/history work counter, so `2/69` cannot be read as the number of loaded map points.

## Publication

`.github/workflows/entsog-shared-cache.yml` runs every three hours, plus a daily history pass, and after successful main-branch push checks. PR checks and failed main checks cannot launch the publisher. This also primes a newly deployed cache without waiting for its first cron slot. It calls the existing filtered clients sequentially: the two recent SRG days before catalogue/map work, the two recent map days, optional 14-day SRG and physical history, then the briefing day's existing indicators. Each recent gas day is requested separately (up to eight normal data requests, eleven for history) plus a due catalogue request; no full 90-day crawl per visitor. The cycle stops starting requests after 150 seconds, with at most one existing bounded request still finishing. On a 503/429 or provider embargo it stops and keeps previous usable data.

Only the validated JSON file is committed to `public-entsog-cache`. Main and application code are not changed by this publisher, so each data refresh does not trigger a main-branch application redeploy. The workflow uses its repository-scoped GitHub token; no API secrets are needed. It starts automatically once the workflow is merged into the default branch and Actions scheduling is available. The branch is initialized with the same validated public cache as this PR.

Reproduce a bounded collection:

```sh
python -m scripts.refresh_entsog_shared_cache --output /tmp/entsog-cache.json
python -m scripts.refresh_entsog_shared_cache --history --output /tmp/entsog-cache.json
```

Previous positive responses are loaded first; failed collection cannot erase them. Before publishing, the job also merges the current GitHub branch copy through the same importer and uses the existing blob SHA for an optimistic update. A CDN outage or a stale collector cannot roll back a newer branch copy. Bundle import validates schema, size, unique allowlisted keys, timestamps, bindings, country, units, periods and native response shapes before committing. Newer local data take precedence. A newer response omitting previously numeric cells at the same cache key is not installed. Updates of raw pages are atomic. Limits: 4 MB bundle, 1 MB per native response, at most twelve entries, original timestamps within ninety days.

## Verification and limits

The live collector reproduced HTTP 503 / Retry-After 60s on December 3, 2026. The shipped last-valid cache was acquired December 2 and contains fourteen days through November 30, plus the November 30 indicator copies. Its dates are not advanced to today. With a new disposable SQLite DB, this real cache populated 16/16 map directions with **zero HTTP calls** in about **37 ms** for installation and backend projection on the authoring machine. This is not a browser-rendering or deployment latency guarantee. Subsequent collector failure retained the file unchanged.

Offline regressions cover a cold/new host, process/session sharing, provider pause, pending-page wakeup, persistent reopen, malformed bundles, foreign/private keys, units, duplicate keys, future timestamps, byte limits, local-newer precedence, omissions, exact acquisition dates, manual date selection and advancing only after broad coverage returns. Existing ENTSOG/Piombino, reconciliation, forecast and GME tests remain applicable.

Fresh data still depend on ENTSOG publication and availability, GitHub Actions scheduling and CDN connectivity. During a prolonged outage the last real copy is visibly stale; the app does not manufacture current-day values. The bundled copy also works when CDN access fails. A persistent local volume remains useful for long history; this public cache only accelerates the bounded map horizon.

Reference: [official ENTSOG API manual v3.0](https://transparency.entsog.eu/api/archiveDirectories/8/api-manual/ENTSOG_TP_API_UserManual_v3.0.pdf), filtered requests and maximum execution time.

## December 3 recovery correction

The new exports at 17:04 UTC show 224/224 physical cells in the old window, but no advancement beyond November 30. A fourteen-day group returns 503 before SRG/point work can run; the publisher workflow is active but had no executions recorded. This is separate from cache projection completeness.

Live bounded controls: one Tarvisio/day query succeeds; the first eight directions over December 1–2 succeed; the second eight-direction two-day request returns 503 with Retry-After 60s, while the same second group over December 1 succeeds. Recent recovery therefore requests the briefing day and last closed day separately, before older windows. Keys and backoff are scoped per actual one-day request; a failure of one date does not reset successful work or immediately retry the same wider window. Provider embargoes remain authoritative. Recent SRG tasks likewise use single days; older bulk history and multi-indicator enrichment run after normal due work. There is no data qualification upgrade.

The map portion of a v1 shared bundle retains three physical windows per group (two recent dates plus the wider historical copy) and one latest indicator window per group, at most nine map/catalogue entries within the 4 MB bundle budget. Cache projection reads up to three physical windows within the existing 2 MB physical byte budget, so a fresh tail cannot hide the older fourteen-day series. Diagnostic exports include the exact-day recent attempts separately from historical bulk attempts. Progress counts include due daily bootstrap groups and distinguish activity accounting from numeric map coverage.

Regression cases cover small requests succeeding before a wide 503, Retry-After and per-date retry isolation, independently due group counts, successful recent cache reuse, SRG single-day priority, old v1 bundle compatibility and offline cold projection retaining the full historical horizon. No other provider, model, settlement rule or dependency is changed. A functioning client cannot guarantee upstream availability; missing/provisional/partial data keep their existing status rather than becoming zero or confirmed data.

The SRG control for December 1 also returned 503 with redundant `operatorKey`/`directionKey` filters, whereas the same exact three `pointDirection` keys without those duplicate filters returned HTTP 200 and all three sector values (1698.458470, 390.193020 and 1154.471774 GWh/d). The loader now sends only the exact point-direction scope; `parse_month` still rejects any different operator/point/direction, indicator, unit or gas-day interval. This is a query simplification supported by the observed response, not a bypass of a provider embargo. The source returned three rows with total six and provisional status: existing metadata/revision and publication caveats are retained.

## SRG cold start after reboot

The shared map file previously excluded `entsog-srg-window-v1:` payloads, so a reboot discarded the three-sector observations even when the map immediately had data. The KPI then waited for live ENTSOG acquisition behind other provider work. The portable v1 envelope now also allows up to three native SRG windows of at most fourteen days (two recent days and an optional history window), within the unchanged 4 MB / 1 MB per-response limits. Older v1 map-only bundles remain readable. The maximum entry count becomes twelve; publish the extended bundle only after deploying the updated reader.

The existing SRG parser validates exactly the three exit points, Physical Flow, kWh/d, gas-day boundaries, pagination metadata, nulls and revisions. The importer installs the original raw payload under its original SQLite key. `source_context()`, `inventory_state()` and the existing status/forecast readers then see the same cached observations before a worker can run; no second model or per-rerun fetch is added. A partial set keeps its sector coverage and does not become a total. Provisional/conflicting/stale observations keep their qualifications and original acquisition time. Older local successes and responses omitting prior numeric cells are protected; explicit nulls and conflicting revisions remain meaningful evidence.

The publisher requests recent SRG days before catalogue/map calls, honors the same provider embargo and optionally collects a fourteen-day SRG history after other bounded work. A map 503 cannot erase already received SRG data. The bundled public copy supports an offline first paint; subsequent source refreshes remain automatic. A selected date outside retained windows still needs the ordinary background acquisition and can remain missing during an upstream outage. A complete numeric SRG proxy is not a certified national gas balance.

Live verification on December 3 recovered 42/42 numeric sector cells for November 19–December 2 and the current daily tail. The updated bundled copy contains those original public payloads alongside the map data (eleven entries / 642,518 bytes). A disposable SQLite database, with every HTTP request forbidden, returned 3/3 SRG coverage for November 24, December 1 and December 2 on first projection and after reopen. Values retain provisional/chronology warnings. Regression cases cover worker startup, history retention while daily windows advance, nulls, conflicting revisions, omissions, newer local copies, invalid identities/units/open periods, DST and provider backoff.
