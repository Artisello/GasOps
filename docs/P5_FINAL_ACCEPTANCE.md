# P5.10 — Final evidence review (not certification)

P5.9.1 PR #228 audit #2: 64/64 packages, no known advisories, full coverage; CI #519: 1428 passed, 1 skipped, offline acceptance PASS. These results belong to the tested checkout 777ffb692f3326c9ea852323312f32b4e033e83e (PR merge checkout), not automatically to main or the deployed revision. Obtain evidence for the exact deployed SHA. The latest PR checks do not certify Streamlit.

## Evidence collection
1. Establish the exact deployed SHA independently from the deployment logs. Run main-branch CI on that revision; manually dispatch the dependency audit on the same revision. Download release-acceptance.json, security-acceptance.json and p4-backtest.json from those workflows. Never combine different SHA values to force a pass.
2. On the deployment, refresh authorized sources, select latest closed gas day, download igor-system-status.json and igor-quality-evidence.json from the same frozen capture. Compare snapshot IDs.
3. In electricity → daily gas days → Terna verification, run explicit 14-day coverage check and download igor-terna-acceptance.json (if authorized).
4. Generate a public-data-only AI analysis and download its JSON from Scarica analisi. A local fallback or cached response cannot prove current live AI access. The trace is checked, not the raw text or prompts; do not share exports containing confidential data.
5. In Laboratorio previsionale → Registro previsioni reali, export igor-forecast-ledger.json. Register forecasts and later observations regularly. 30 targets per horizon is an initial diagnostic threshold, not a demanded MAE advantage.
6. On a private local checkout, collect the files in a private folder and run:

    python -m scripts.p5_acceptance --sha DEPLOYED_SHA --release release-acceptance.json --security security-acceptance.json --backtest p4-backtest.json --status igor-system-status.json --quality igor-quality-evidence.json --terna igor-terna-acceptance.json --ai igor-ANALYSIS_ID.json --forecast igor-forecast-ledger.json --output p5-live-review.json

All evidence flags except SHA and output are optional; missing evidence is explicit, never passed. Output exclusively creates a new file, summarizes counts/statuses and input hashes, not raw records/questions/keys. Recent live evidence within 24h; security report within 7 days. Exact SHA required for engineering evidence, not available in all live exports: live export deployment identity remains operator-declared. Hashes identify files, not authenticate contents. Exit status measures engineering evidence only, not live certification. No network, provider calls, LLM or production writes.

## Independent manual checks
- Actual upstream access restrictions for private_demo; verify unauthorized users cannot access it, including in an incognito session. A secret URL is not access control.
- Authorized provider terms and account-level no-billing/no-credit status, including Gemini shared-client restrictions. Never enable billing to pass.
- Deployed dependency versions versus audited inventory.
- Persistent volume and private backup permissions, real restore drill with isolated copy.
- Browser/mobile and session isolation, actual source availability and repeated AI validation.
- Jarvis remains blocked: customer-only API, no authorized credentials. No national physical balance reconciliation.
- Source/point coverage is limited to mapped scope; forecast sample counts do not validate predictions or trading performance.

P5 implementation is not an operational certification. Manual checks cannot be marked independently verified by this script. No automatic release approval, model promotion, network calls or paid services.
