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

## Follow-up evidence and production fix

- Browser offset=1 for Tarvisio 28 November: returned the identical single record with meta.count=1 and meta.total=1 (offset=0 had total=2). This confirms a repeated record and changing total for this query, not complete revision history.
- Browser Tarvisio 14 November: zero, Provisional, update 15 November 11:10:29 CET. Age alone is not evidence of confirmation.
- Browser SRG 28 November: count=3, total=6, all three distinct expected sectors with Provisional status. Distribution 1206518609, industry 315381021, thermal 536534435 kWh/d; sum 2058.434065 GWh/d. Numeric coverage 3/3, confirmed 0/3.
- User reports roughly 40 seconds browser latency. CI run 46616754036, job 142535742099: extended 65-second diagnostic returned HTTP 200 for Tarvisio (about 29 seconds; one record) and SRG (about 36 seconds excluding pacing; three records). The previous 20-second timeout was insufficient for these observed latencies. Cloud access is possible; no IP restriction established.
- Production SRG range/month, network point/catalog and interruption loaders now retain a 5-second connect timeout and use a 65-second read timeout, one attempt, existing request size and cache policies unchanged. This is a per-read timeout, not an end-to-end guarantee. No relaxation of publication or pagination qualification. Wider operational windows, other point directions and interruption availability remain to be verified on the deployment.

## Programme and interruption follow-up

CI 46626830127, job 142570662785 (1 December 2026), observed HTTP 404 for Nomination and HTTP 200 for Renomination at both Tarvisio and Mazara entry, gas day 28 November. Each successful response reported count=1 and total=2. This does not establish permanent non-publication or revision completeness. The observed 404 remains an error, not a measured zero.

Official ENTSOG API manual v3.0, pp. 6 and 10, documents both /interruptions (planned/unplanned events) and /operationaldatas interruption indicators, including Firm Interruption Planned - Interrupted and Firm Interruption Unplanned - Interrupted. The comparison probe tests exact Piombino, a covering two-day Piombino event window, Ravenna as the same-endpoint control, and Piombino's two firm interruption indicators. These are separate documentary scopes. A capacity indicator cannot certify the event list or be converted automatically into an outage count. Production event recovery keeps its existing six-hour 404 cooldown and covering-window logic. Exact and covering windows now apply the same event-record chronology and identity checks. Live response results remain to be collected; do not infer zero interruptions from HTTP 404.

## P0.27 — Production-loader live acceptance

CI 46628007565, job 142574758780 (1 December 2026), observed Piombino interruptions HTTP 404 in both exact and covering windows, Ravenna interruptions HTTP 200 with count=total=2, and Piombino firm interruption indicators HTTP 200 with count=total=2. These are endpoint observations, not proof of no interruption or of validated positive capacity. The alternate indicator endpoint remains diagnostic, separate from the event list.

Run `python -m scripts.entsog_live_acceptance --day 2026-11-28 --sha "$(git rev-parse HEAD)"` from the repository root with installed requirements and provider connectivity. The opt-in PR CI job uses a disposable cache, live catalogue verification, the actual SRG/point/event loaders, one closed day, sequential requests and original provider pacing/cooldowns within existing loader bounds. It stops on provider pause, two consecutive transport failures or the 35-minute inter-request budget; the workflow has a 45-minute cap. The report is checkpointed after each attempted scope. Unattempted points remain in denominators. Numeric coverage, confirmed dated publications, revision scope, qualification, and complete interruption responses are counted independently. There is no national balance certification or deployment/cache mutation. The one-day acceptance cannot establish 14-day coverage, Streamlit hosting connectivity or a general availability guarantee. A non-blocking CI job marked successful is not itself a coverage pass: inspect the artifact and each denominator.

## P0.29–P0.30 — Bulk Physical Flow bootstrap

CI 46652449789, job 142659942254 (1 December 2026), returned HTTP 200 on both 8-direction x14-day requests for 16–29 November 2026, 112 unique numeric candidates in each, no conflicting cells. Both responses reported count=112, total=120, offset=0, limit=500. No publication or revision scope promotion is justified. The deployment snapshot captured 14:04:31 CET for 29 November had only 96/224 numeric historical flow cells (6 days per direction), all six mapped entries and five exits for the selected day, and an ENTSOG lane marked interrupted at 26/100 planned tasks. These are distinct observations, not proof of persistent deployment throughput.

The automatic recent-window bootstrap uses the production record parser, a live-verified catalogue, two groups of up to eight directions and one 14-day window. Each group is accepted only with its full numeric grid, including valid zero; errors/missing/conflicting cells fall back to the existing per-point loader. Raw responses remain in separate keys with original acquisition timestamps and global response metadata. Snapshots are always documentary/partial (Physical Flow only; pagination scope unverified), never fabricated per-point totals, never a qualified revision history. The normal acquisition journal is not promoted by bulk success; detailed point requests remain necessary for capacity/programme observations. Bulk attempts are scoped and cooldown-bounded, respecting the shared provider embargo. The shared cache projection reads at most two editions per group under a separate 2 MB read budget. Audit includes bulk days per direction. The two calls accelerate time-to-visible-numeric-coverage, not necessarily total request count for all indicators. Live deployment validation remains necessary.

## Piombino quantity response contract correction

Downloaded original CI #809 artifact 15478015816 from run 46628007565 (gas day 28 November 2026). The two successful operationaldatas records returned the exact indicator labels `Planned interruption of firm capacity` and `Unplanned interruption of firm capacity`, despite requesting `Firm Interruption Planned - Interrupted` and `Firm Interruption Unplanned - Interrupted`. Both records had `isNA=1`, empty value, unit kWh/d, periodType day, original interval 28 November 08:00 CET to 29 November 08:00 CET, and publication timestamps on 20 February 2025. Thus HTTP 200 / count=2 / total=2 did not establish two numeric quantities. The parser now accepts the two evidenced aliases, preserves the provider label, reports N/A separately from failures, and never coerces N/A to zero or normalizes the source interval to a gas day. A separate opt-in CI job uses the production parser for 29 November, the date of the reported deployment failure. Until that result is available, the alias mismatch is a demonstrated parser defect, not conclusive proof of the specific 29 November error. Event coverage remains independent. The panel exports the scoped failure diagnostics even with no valid cached quantity copy.
