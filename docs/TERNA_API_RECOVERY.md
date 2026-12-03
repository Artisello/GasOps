# Terna API recovery (P4.7)

Current import behavior (December 2026): private credential-scoped RAM reuse accepts validated partial windows as well as complete ones. A typical 13/14 gas-day response is reused for ten minutes and remains readable for twelve hours, with original gaps, timestamps, per-service diagnostics and partial status. Invalid duplicates, incompatible quantities, mismatched slot counts and failed/denied service editions do not enter this shared cache. An optional missing historical load forecast does not invalidate complete observed Total Load. Same-account sessions follow the same in-flight worker; different accounts never receive that worker result. Existing quota ledger, rate limits, timeout and retry rules still govern all HTTP calls. Normalized observed history is now also saved privately for forecasting, as documented in [TERNA_HISTORY_FORECAST.md](TERNA_HISTORY_FORECAST.md). The sections below describe the earlier diagnostic rollout rather than new retry/refresh behavior.

Official references:
- https://developer.terna.it/docs/read/Access_Token
- https://developer.terna.it/docs/read/How_to_register_an_application
- https://developer.terna.it/docs/read/apis_catalog/generation/Actual_Generation
- https://developer.terna.it/docs/read/apis_catalog/load/Total_Load
- https://developer.terna.it/contact

The existing OAuth client_credentials endpoint, bearer scheme, generation and load endpoint/parameters are retained. The official Public package covers public APIs; a 403 does not by itself establish the cause (application, credentials, permissions or gateway). No alternative endpoint, redirect, access bypass or credential rotation is attempted.

The HTTP transport now enforces the request-local cached-only policy. HTTP 429 defers subsequent Terna requests within the same explicit central acquisition batch; existing authentication failure reuse is retained for other rejection codes. No persistent or cross-process cooldown, automatic retry, or new API calls. Distinct timeout, connection, invalid JSON and blocked redirect reasons are retained without provider body/credential exposure. Failed actual/forward batches retain controlled per-service status and UUID correlation where available; aggregate HTTP status only if all failed services agree. The observed-power result and session diagnostic retain individual service outcomes, including partial data and deferred services. An OAuth failure is recorded as authentication-stage evidence, not a successful data endpoint request. The source-health export uses the scoped diagnostic rather than applying a Total Load failure to generation or vice versa. A successful response is not proof of complete coverage. MSD1 all-failed diagnostics are preserved in central refresh; partial forward archive schema unchanged.

Source health now assesses the observed 14-day window ending at the adapter's conservative D−2 limit. This accounts for the complete 06:00–06:00 gas-day window requiring observations into the following calendar day. No change to units, slot completeness, timestamp interpretation or forecasts.

## Live operator checklist

1. Confirm account and Public application in Terna Developer Portal. Check the issued Client ID and Client Secret in server-side Streamlit secrets (GASOPS_TERNA_CLIENT_ID and GASOPS_TERNA_CLIENT_SECRET). Never paste keys or tokens in chat or issue trackers.
2. In GasOps, navigate to the Terna electricity view, Giorni gas, Diagnostica accesso Terna. Test OAuth first. If denied, verify the application and keys; if still denied, use official support.
3. Test Actual Generation and Total Load separately. HTTP 200 must also have valid schema and complete intervals. Test Load Forecast and Wind Production Forecast separately. For service denial, give Terna support the service, UTC timestamp, HTTP code and businessID if available. Compare with the portal's official Test API feature to distinguish environment issues from account issues. Do not send secrets.
4. Refresh selected sources and export igor-system-status.json privately. Inspect terna_service_diagnostic and attempt_http_status for the two observed metrics. Check expected window and valid interval coverage. Do not certify operational availability from HTTP success alone.

Seven new focused offline regression cases cover both denied services, mixed HTTP status, authentication-stage failure, batch quota deferral, cached-only policy, independent source-health status and MSD1 failure. No live credentials, provider entitlement, actual data or deployment was verified. 403 recovery remains pending a successful authorized probe.

## Assistant / source-health follow-up

Current assistant acquisition now requests the same bounded 14-day window (two service calls, larger range), and records its scoped diagnostics only after a real current-window attempt. Source health can use its existing API-generated session snapshot without another request. Per metric it selects one snapshot by latest covered day, then coverage and acquisition timestamp; it does not merge vintages. Historical lookups keep a separate single-session snapshot and cannot replace current coverage. No new persistence, credential handling, endpoint, or live verification. Three additional offline cases.

HTTP 200 is retained when a response was obtained but its schema fails validation, with outcome still failed. The assistant prefers its complete current-window request to a short manual view, while unauthenticated reads can reuse existing valid session evidence. Two additional regression cases.
