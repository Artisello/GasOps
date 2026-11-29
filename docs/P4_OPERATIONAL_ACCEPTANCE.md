# P4.9 — Live acceptance and backtesting

## P4.8 — BLOCKED / external dependency

Project-owner decision (29 November 2026): Snam Jarvis API access is reserved for customers and the project has no authorized API credentials. Do not attempt API integration, bypass, scraping of restricted content, or substitute synthetic/estimated values for missing native balance components. Existing explicitly authorized manual imports remain unchanged, not an API substitute. Reopen only if Snam grants authorized access and terms, scope, units and publication conventions are verified. No claim of national physical reconciliation.

P4.1–P4.7 integrated. P4.8 deferred, not completed. P4.9 separates engineering verification, retrospective model evaluation and actual deployment acceptance.

## Reproducible retrospective benchmark

Run from the repository with dependencies installed:

    python -m scripts.p4_acceptance --sha "$(git rev-parse HEAD)" --output p4-backtest.json

CI runs this on the tested checkout. The fixed last 730 calendar days of the bundled JRC ENaGaD Italy v1.1 archive, validated with the existing quality rules, feed the five existing forecast candidates. No new models or fit rules, no imputation of labels, no external requests. Common-date MAE, RMSE, WAPE, bias, sample counts, adaptive policy trace, selection window, next-model choice, baseline comparison and empirical coverage are exported. Unscored candidates remain visible. Gate requires an evaluated chronological adaptive policy, at least 12 verification observations and finite errors; superior MAE is NOT a CI requirement. Public archive includes original and provider-estimated data and is retrospectively revised. This is not a prospective or multi-horizon performance guarantee.

## Deployment acceptance (private)

1. Identify deployed commit independently. Confirm source access and terms, no tokens or confidential material in screenshots/exports.
2. In GasOps, refresh authorized sources, select latest closed gas day, export **igor-system-status.json**. Record actual capture timestamp with timezone and deployed SHA.
3. On a private local checkout, run:

       python -m scripts.p4_acceptance --sha DEPLOYED_40_HEX_SHA --snapshot igor-system-status.json --captured-at ISO_TIMESTAMP_WITH_OFFSET --output p4-live-review.json

   Output is a report on operator-declared evidence, not a signed deployment attestation. Capture freshness, latest gas day, balance availability versus qualification, event points and the five selected source-health rows are reviewed. Missing sources remain missing; historical or stale captures do not establish current acceptance. Snapshot SHA-256 provides file identity, not proof of authenticity. No uploading private exports to public CI.
4. Verify Terna OAuth and each service independently, GIE flow diagnostics, ENTSOG coverage, ACER/ARERA/Eurostat source dates and Groq fallback. Record actual HTTP and schema outcomes privately. Test UI/mobile, browser/session isolation, backup restore, authorization and advisories separately. No release certification from an offline report.
5. For prospective validation archive actual forecasts *before* target realization (commit, origin timestamp, source fingerprint, scope, units, target, estimate and interval), and subsequently archive the authorized observed target with publication vintage. Compare common targets only, preserving missing and revised observations, across a minimum 30 daily targets per horizon as an initial diagnostic threshold. Evaluate baseline MAE/RMSE/WAPE/bias and interval coverage; no threshold guarantees or automatic promotion. This future capture protocol is not yet a persistent forecast ledger.

P4.9 live acceptance remains unverified until deployed evidence is supplied; neither a successful CI nor a complete source row is operational certification. Jarvis remains blocked independently of P4.9.
