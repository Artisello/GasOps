# ENTSOG shared cache and first map load

## Root cause and delivery

The December 3 exports show a 69-unit ENTSOG enrichment plan paused after two accounted units, HTTP 503 with Retry-After 60s. The 14-day bulk flow had one successful group and one failed group; later multi-indicator attempts also timed out. A new host previously had no current local evidence and depended on these live acquisitions. Same-process background sharing alone does not survive replacement of an ephemeral Streamlit host.

The app now installs `data/italian-network/entsog-cache.json` into its ordinary SQLite source cache **before starting the worker and rendering the page**. This performs no HTTP request. The JSON contains only the original public Italian OPD catalogue and bounded native bulk responses for the verified map groups. Original acquisition times, source periods, units, publication flags and raw-response provenance remain intact. Bulk copies retain their existing documentary/partial qualifications; importing them does not certify publication, pagination or revisions. Runtime databases, journals, GME/Terna data, credentials and session state are never exported.

The existing public background worker checks a single public GitHub data-branch file at most hourly. Failures wait fifteen minutes and retain both local and previously validated remote data. This route is independent from an ENTSOG pause; it never clears Retry-After or retries the provider early. A shared-cache checkpoint wakes an already open map while its live-provider job is still pending. Native source keys and validators are reused by the map, point cards, history and source health, with no second observation model or map.

Automatic date selection uses the latest recent day with at least 80% of the best observed flow coverage, matching the existing system-status coverage rule. Explicit user-selected dates are preserved. The fallback is limited to the preceding seven days and prominently shows its real date. Missing cells remain absent. The map displays numeric flow coverage separately from the detailed/history work counter, so `2/69` cannot be read as the number of loaded map points.

## Publication

`.github/workflows/entsog-shared-cache.yml` runs every three hours, plus a daily history pass. It calls the existing filtered client sequentially: the two most recent closed days first, optional 14-day physical history, then the briefing day's existing indicators. At most four normal bulk requests (six for history) plus a due catalogue request; no full 90-day crawl per visitor. The cycle stops starting requests after 150 seconds, with at most one existing bounded request still finishing. On a 503/429 or provider embargo it stops and keeps previous usable data.

Only the validated JSON file is committed to `public-entsog-cache`. Main and application code are not changed by this publisher, so each data refresh does not trigger a main-branch application redeploy. The workflow uses its repository-scoped GitHub token; no API secrets are needed. It starts automatically once the workflow is merged into the default branch and Actions scheduling is available. The branch is initialized with the same validated public cache as this PR.

Reproduce a bounded collection:

```sh
python -m scripts.refresh_entsog_shared_cache --output /tmp/entsog-cache.json
python -m scripts.refresh_entsog_shared_cache --history --output /tmp/entsog-cache.json
```

Previous positive responses are loaded first; failed collection cannot erase them. Before publishing, the job also merges the current GitHub branch copy through the same importer and uses the existing blob SHA for an optimistic update. A CDN outage or a stale collector cannot roll back a newer branch copy. Bundle import validates schema, size, unique allowlisted keys, timestamps, bindings, country, units, periods and native response shapes before committing. Newer local data take precedence. A newer response omitting previously numeric cells at the same cache key is not installed. Updates of raw pages are atomic. Limits: 4 MB bundle, 1 MB per native response, at most nine entries, original timestamps within ninety days.

## Verification and limits

The live collector reproduced HTTP 503 / Retry-After 60s on December 3, 2026. The shipped last-valid cache was acquired December 2 and contains fourteen days through November 30, plus the November 30 indicator copies. Its dates are not advanced to today. With a new disposable SQLite DB, this real cache populated 16/16 map directions with **zero HTTP calls** in about **37 ms** for installation and backend projection on the authoring machine. This is not a browser-rendering or deployment latency guarantee. Subsequent collector failure retained the file unchanged.

Offline regressions cover a cold/new host, process/session sharing, provider pause, pending-page wakeup, persistent reopen, malformed bundles, foreign/private keys, units, duplicate keys, future timestamps, byte limits, local-newer precedence, omissions, exact acquisition dates, manual date selection and advancing only after broad coverage returns. Existing ENTSOG/Piombino, reconciliation, forecast and GME tests remain applicable.

Fresh data still depend on ENTSOG publication and availability, GitHub Actions scheduling and CDN connectivity. During a prolonged outage the last real copy is visibly stale; the app does not manufacture current-day values. The bundled copy also works when CDN access fails. A persistent local volume remains useful for long history; this public cache only accelerates the bounded map horizon.

Reference: [official ENTSOG API manual v3.0](https://transparency.entsog.eu/api/archiveDirectories/8/api-manual/ENTSOG_TP_API_UserManual_v3.0.pdf), filtered requests and maximum execution time.
