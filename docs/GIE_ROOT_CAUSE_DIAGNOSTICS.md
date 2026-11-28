# GIE root-cause diagnostics (P3.1)

A failed inventory refresh previously collapsed many parser failures into validation_or_unavailable. Typed allowlisted error codes now survive retrieval, cache fallback, operational acquisition journal, manual refresh and Source Health export.

Examples: credentials_missing, access_denied, rate_limit, timeout, connection, http_error, invalid_json, invalid_encoding, redirect_blocked, response_too_large, provider_error, schema_missing_field, schema_invalid_shape, pagination_metadata_missing, pagination_invalid, pagination_incomplete, record_count_mismatch, scope_mismatch, period_mismatch, invalid_date, invalid_status, invalid_number, conflicting_records, invalid_request.

The HTTP status is retained when available from an HTTP error. Parser errors do not claim an HTTP error status. Raw payloads, headers, keys, URLs and exception messages are not added to diagnostic fields. Unknown codes and invalid HTTP status values are excluded from the health export. Italian scoped manual-attempt metadata is preferred over a multi-country manual batch so an unrelated country error does not override the national attempt.

The valid cached response and its original acquisition time remain intact after a failure. Empty publication handling and source validation constraints remain in place. Unknown pagination metadata is diagnosed, not accepted or silently reinterpreted. No extra provider request, new dependencies or automatic credential changes.

To verify in deployment, run the existing GIE refresh, then inspect Source Health / export for attempt_reason_code, attempt_http_status, attempt_outcome, attempt_basis and attempt timestamp. Compare against the observation acquisition timestamp. A legacy generic diagnostic remains generic until a new attempt completes. The two previous exports cannot establish the exact provider failure; authenticated live verification is still necessary. The tests use mocked responses and a local SQLite store, not live GIE credentials.
