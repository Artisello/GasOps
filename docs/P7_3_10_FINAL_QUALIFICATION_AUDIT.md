# P7.3.10 — Final qualification and reconciliation audit

Review date 2026-11-29. Reviewed baseline main ac9c61af07a4894749df6e76aff25d1d5d485e1f. PRs #263–271 are merged. CI #615 passed for #270. CI #617 for #271 FAILED: six cross-module assistant cases intercepted source-health's nested source_context call with a mock which asserted no bundled input. The first run did not establish end-to-end acceptance. This PR replaces the global mock with actual session-cache input, retaining all original assertions and the HTTP prohibition. A new successful CI is required; do not infer acceptance from the merge alone.

## Implemented controls and evidence

| Phase | PR | Scope / test evidence | Residual limitation |
|---|---|---|---|
| P7.3.1 | #263 | Shared closed-day chronology, publication <= retrieval <= capture; UTC and DST cases | Not every provider adapter is covered |
| P7.3.2 | #264 | Current/previous paired snapshot, policy and projection digest; cache integrity | Content digests, not provider signatures |
| P7.3.3 | #265 | Direction-specific event validation, tied-copy conflicts, historical IIP edition cutoff | National event total remains unknown |
| P7.3.4 | #266 | Dimensional prefix conversion and exact gas-day intervals | No assumed calorific coefficient or rate-to-total conversion |
| P7.3.5 | #267 | Independent-source gate, three candidate pairs retained separately | No approved live independent equivalence or tolerance |
| P7.3.6 | #268 | Bounded adjacent revision lineage and explicit gaps | Four retained acquisitions per cell; not exhaustive |
| P7.3.7 | #269 | Missing-evidence triage by source/cause separate from main priorities | Usability and real coverage unverified |
| P7.3.8 | #270 | Shared four-indicator qualification and direct aggregate network assistant | Other direct lookups/generative outputs not fully unified |
| P7.3.9 | #271 | Provider-shaped fixtures, constituent chronology and balance qualification | Six assistant test cases failed in #617; correction pending CI |
| P7.3.10 | this PR | Versioned export qualification audit and regression repair | Pending CI and fresh operator exports |

A03, A04, A05 and A06 from P7.1 have targeted code remediation. A03 live window coverage, A05 operator usability, A06 matched live export integrity remain open. No change to historical A01 source coverage or structural A02.

## Final audit correction

The P7.2.10 export evaluator still reconstructed balance qualification using the older status/freshness/coverage rule. New snapshots include qualification_schema=1, bound to capture identity and exposed in status, quality, projection and morning briefing. The evaluator reconstructs normalized measures at original capture time, recomputes balance diagnostics and four indicator classifications using current deterministic rules, checks declared policy identity format, validates the three unapproved cross-source candidate states, and recomputes separate missing-evidence triage. The eight new negative/compatibility tests reject inconsistent evidence and preserve legacy review. Unversioned exports are reviewed with legacy checks only, not treated as current-contract evidence. Balance qualification differences across schema versions are shown without a numerical delta. This is a consistency check of exported fields, not independent source authentication or proof of the deployed version. A missing version cannot be promoted to current evidence.

## Open gates and handoff

- P0: CI green on exact final head, full pytest and commit-bound offline acceptance. #617 failure is a release blocker, even though its PR is merged.
- P0 P7.9: fresh paired system/status and priorities exports, plus quality and morning/report projection when available, same selected closed gas day and documented deployed SHA. No new such evidence supplied. Keep source numerators and denominators separate; no national physical balance or independent cross-source reconciliation certified. Daily production and physical boundary linepack remain structural gaps.
- P0 P7.7: remaining point-specific lookups and GIE briefing adapters have their own quality/freshness semantics; compare them against normalized status before claiming universal consistency. Validate generative output, provider attribution, quotas and safe cache reuse. Do not equate aggregate checks with validation of all AI responses.
- P0 P7.4: independent horizon-specific walk-forward assessment, seasonal naive baseline, chronological holdout, availability/vintage and fall back or abstain on unvalidated improvement.
- P1 P7.5/P7.6: measure task correctness, reading time, cold/warm p50/p95 and snapshot/export cost. No measured latency gain asserted.
- P0 P7.8: access controls, restricted GME isolation and source usage rights, backups and secrets. No GME data or credentials accessed.
- P7.10: present only demonstrated capabilities; no Snam endorsement, trading or operational certification.

No new provider requests, LLM calls, dependencies or persistence. Scope: implementation audit, offline validation pending, live acceptance not verified. P7.4 may proceed once regression and audit CI are green; do not present P7.3 as certified operational readiness.

## CI #619 regression follow-up

CI #619 failed with one remaining regression (1866 passed, 1 skipped). The session-cache repair resolved the previous fixture failures; the constituent chronology check detected a defect in the production code: _network_measure computed constituent_chronology_bad and downgraded freshness, but did not append CONSTITUENT_CHRONOLOGY_WARNING to the normalized Measure. Consequently the specific reason was absent from downstream qualification and could not trigger the direct assistant's hard-invalid exclusion. The fix adds the missing warning and removes a redundant timestamp calculation. The original assertions remain unchanged; the integration test additionally checks presence only in the defective scenario and identical report/AI qualification for that scenario. No change to release acceptance gates. Fresh CI must pass before P7.4.
