# ENTSOG contract evidence — 1 December 2026

## Observed evidence, not provider guarantees

- User browser, Tarvisio SRG entry, gas day 2026-11-28: both CET and WET request variants returned the same single daily record, a valid 06:00–06:00 local interval, zero kWh/d, Provisional, and identical publication timestamp. Both reported count=1 and total=2, with effective response timezone CET. Changing the requested timezone does not repair this example.
- The separate Nomination response was exactly `{"message":"No result found"}`. The user did not supply its HTTP status; absence of a returned record is not a measured zero or proof of permanent non-publication.
- GitHub Actions run 46615331529, artifact igor-entsog-contract-probe: all nine queries timed out (20-second client timeout); no HTTP status or record received, including Gorizia control. This does not establish an IP restriction or upstream outage.
- Release acceptance artifact: tested commit 43c9505d7ce93720e90e5c5d442fe66a8cc238d9, 2399 passed, 1 skipped, 0 failures, assistant 35/35, structural 8/8. Offline acceptance is not operational certification.
- Independent public technical guide dated 15 November 2026 reports inconsistent count/total and offset behavior, plus 404 No result found for unmatched queries. It is not official provider confirmation: https://voltstack.energy/insights/entsog-api-guide
- Official API manual describes a 60-second server execution cap and notes that full-day timezone variants may produce identical results: https://transparency.entsog.eu/api/archiveDirectories/8/api-manual/ENTSOG_TP_API_UserManual_v3.0.pdf

## Next controlled checks

1. Repeat the two narrow cloud probes with 65-second client timeout. Stop after two consecutive transport failures, provider pause, or Retry-After.
2. On the local machine, execute the standalone probe with `--timeout 65` and only selected cases as needed. Compare identical URLs from the local terminal and hosted environment.
3. For one known point/day, test offset 1 and compare it with an unpaginated single-day response. Do not equate metadata discrepancies with absent rows.
4. Ask ENTSOG to clarify pagination, expected publication latency, and connectivity issues from hosted environments. Keep Piombino interruption coverage separate from its physical flow.
5. Keep original status and missingness; no promotion of provisional data or relaxed balance qualification from this diagnostic.

No production data, cache or credentials are changed by the probe. Do not bypass provider rate limits or access policies.
