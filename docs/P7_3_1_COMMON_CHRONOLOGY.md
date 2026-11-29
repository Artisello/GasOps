# P7.3.1 — Common normalized daily measure chronology

Addresses audit A04. Early warning previously compared publication time only with capture time, while storage intelligence compared it with acquisition. Both now reuse the existing temporal provenance module for normalized closed-day measures.

- Require timezone-aware capture and acquisition; acquisition must not follow capture.
- If publication time is supplied, require an aware timestamp not later than acquisition. Missing publication timestamp remains unknown; source-specific status, freshness and coverage checks are unchanged (e.g. GIE does not supply a per-day publication timestamp in this normalized path).
- Compare absolute UTC instants to handle repeated local DST hours.
- Require gas-day close no later than capture. This does not independently certify publication status, or establish that a missing timestamp or an acquisition before closure is valid.
- Retain existing reason strings, independent source identity and scope rules, exact days, numeric checks and no-imputation behavior.

Eleven synthetic cases include the adversarial publication-after-acquisition-before-capture case, prior comparator, missing/naive/future acquisition, equal times, missing publication, closure boundary and DST fold.

Scope is deliberately limited to early warning and storage intelligence. Physical balance diagnostics, event direction coverage, D-1 snapshot identity, raw provider record qualification, forecast vintages and cross-source reconciliation are separate P7.3/P7.4 work. An aggregate timestamp is not a proof of constituent chronology. No new dependencies, requests, GME handling, UI or AI. Actual live coverage and correctness remain unverified.
