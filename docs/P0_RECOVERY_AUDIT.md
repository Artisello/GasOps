# P0 source recovery audit

Baseline operator snapshot: gas day 2026-11-28, captured 2026-11-29T23:59:33.055661+00:00 (30 Nov 00:59 CET). Ten core diagnostic series: Eurostat 0/6, ARERA 0/6, SRG 14/14 provisional, AGSI+ 13/14, ALSI 13/14, Terna thermal 0/14, Terna load 0/14, ACER no observations (denominator 0), ERA5 0/14, weather outlook 0/7. No verified coverage among these ten. Prior snapshot only; not a current deployment claim.

After deployment, download a fresh system-status JSON and matching operational-priorities JSON from the same frozen capture. In the authorized private GME session inspect the new history validation separately. Do not send licensed price history, credentials or raw GME payloads. The GME sample gate is not proof of fit quality or backtesting.

Run offline:
```sh
python -m scripts.p0_recovery_audit --sha "$(git rev-parse HEAD)" \
  --baseline-snapshot baseline-status.json --baseline-priorities baseline-priorities.json \
  --snapshot current-status.json --priorities current-priorities.json --output recovery-audit.json
```

The evaluator reuses existing P7 pair integrity and qualification checks, then independently verifies core series identity, counts and chronology. Distinguishes new attempt from newly acquired observations; compares counts only for matched scope and nonzero equal denominator, flags different gas days. ACER denominator is returned rows rather than expected calendar, so no recovery delta from the old zero denominator. No claim of causal improvement, provider authenticity, deployed commit identity, full observational accuracy, or national balance reconciliation. Core ten series are not all point-level sources; existing paired P7 audit covers balance, events, preliminary comparisons, revisions and storage. Terna forward is not one of the ten source-health rows; verify separately in the private session. Full post-update live acceptance requires new exports. No new dependencies or calls.
