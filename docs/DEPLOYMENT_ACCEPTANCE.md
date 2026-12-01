# P0.34 — Deployment acceptance

CI #827 (run 46658253602, PR #358) passed 2,484 tests, one skipped, assistant offline fixture 35/35, and offline release acceptance. This does not attest the live Streamlit cache.

## Operator procedure

1. Deploy the merged commit and open Panoramica using the live cache, not the bundled archive.
2. Select the same closed gas day as the baseline (29 November 2026) if comparing that day. For current readiness, separately review the latest default day.
3. Enable Dettagli operativi, expand Audit cache ENTSOG, and download `igor-deployment-acceptance.json`.
4. Run from the repository root, with dependencies installed:

    python -m scripts.deployment_acceptance --bundle igor-deployment-acceptance.json --output deployment-review.json

The export binds the existing frozen snapshot and matching priorities, the 14-day per-direction cache audit, and the scoped Piombino evidence to the same read transaction. The digest checks accidental modification; it is not a signature, provider authentication, or deployed SHA attestation. GIE gap diagnostics are contained in the frozen source health.

## Interpretation

- Expected numeric flow grid: 16 mapped directions x 14 closed days = 224. A shorter window cannot pass the full-grid criterion.
- Compare numeric coverage with publication/revision qualification independently. Inspect per-direction missing dates and journal observations that did not project.
- AGSI+/ALSI: inspect both 14-day denominators, actual missing dates, and qualification. Do not equate 14/14 with reconciliation.
- Piombino: a successful response with N/A is not a numeric zero, and does not qualify the event list.
- Review preliminary versus qualified program comparisons and the nine balance components using the existing P7 evaluator. The balance remains uncertified where required physical quantities are absent.
- Check time-to-visible coverage on an actual cold deployment separately. The single export is a point-in-time capture, not a latency benchmark.
- Never clear the production cache or issue additional API requests merely to export the bundle.

The previous deployment export precedes PR #358. Actual post-change deployment coverage remains unverified until the operator supplies a new bundle. A passing offline integrity audit is not operational certification.
