# P5.1 — Operational snapshot identity and consistency

Dashboard map, balance, attention and the two exports use one normalized status per render.
Source payloads, cache metadata, health hydration and acquisition journal are read through
one read-only SQLite transaction, released before widgets render. Existing bounded cache
budgets and timestamp filters remain. A background acquisition is not a single provider
transaction: a snapshot may legitimately contain partial data and multiple acquisition
times. No change to source qualification, provider access or missing values.

Each capture has an ID (SHA-256 of canonical normalized status, capture timestamp,
scope and threshold policy), a timezone-aware capture time and scope. IDs identify
the evidence, not authenticity, source confirmation or operational certification.
The dashboard and both JSON exports carry these fields. The quality export is now an
object with metadata, source_coverage and evidence (previously a bare array).
Download buttons for status and quality do not trigger a rerun.

The full briefing deliberately targets the latest closed gas day, not the historical
dashboard selection. It reuses the most recent matching live-cache dashboard projection
for at most five minutes in the same session; it preserves the original capture time/ID
and does not re-read providers. Otherwise it captures a separate read-only window with
the same status/failure rules and a distinct ID. Explicit archive mode never supplies a
current briefing. A historical report does not change when the dashboard refreshes.
Monthly ARERA/Eurostat and GME price/forecast inputs remain separately dated; they
are not asserted to belong to the physical network snapshot.

No cross-session persistence, network changes, new dependencies or Jarvis access.
No claims that the previous discrepancy was solely caused by Streamlit reruns.
Live acceptance: after sources settle, select last closed day, export both files,
generate briefing within five minutes and compare full IDs, dates and coverage.
Different captures must be explicitly distinguished; historical selection remains
a different period from the current briefing. Verify no rerun on downloads in browser.
