# P7.2.10 — Live Source Acceptance

Base 208218e84e32fcba3ed79bd79907f66342ee0b38; #261 merged and CI #593 succeeded.

## Actual owner evidence available before final P7.2 changes

Three supplied status JSONs, gas days 25/26/27 Nov 2026. For 25: 5/9 available, 1/9 qualified, 0/16 events; no snapshot identity or matched priorities. For 26: 7/9 available, 3/9 qualified, 0/16 events, early warning 1/7 evaluated, 0/32 qualified programme comparisons, 0/48 revisions compared. For 27: 5/9 available, 2/9 qualified, 0/16 events, early warning 0/7 evaluated, 0/32 qualified programme comparisons, 0/48 revisions compared. Both latter priority JSONs match snapshot ID, capture time, day and embedded priority content. Programmed-actual version 1 (no preliminary counters); no selected-day event target or persistent revision history fields. These are historical reference observations, not proof of post-P7.2 improvement. Different gas days cannot be a before/after cohort. Raw owner exports not committed.

## Reproducible audit

Download state and priorities for exactly the same displayed capture. From repository root:

```bash
python -m scripts.p7_source_acceptance --sha "$(git rev-parse HEAD)" \
  --snapshot /local/igor-system-status.json \
  --priorities /local/igor-operational-priorities.json \
  --output /local/p7-source-acceptance.json
```

For same-day comparison add --baseline-snapshot and --baseline-priorities. Both captures must have matched identity and strictly later capture for current. Denominators must agree; differences are descriptive, not causal.

Use latest closed gas day and, separately, same historical days 26 and 27 for comparison. After the ordinary application acquisition cycles complete, download both files from the same view without changing day or triggering refresh between them. Prefer a fresh capture that exposes P7.2 selected feature markers (not proof of deployed SHA). Also obtain production candidate and public Snam native report only when authorized; never upload private GME/PDR data. Optional separate reviewer pilot in p6_acceptance is still needed for accuracy/time saving.

Audit checks IDs, exact embedded priorities, coverage, dated components, count consistency, no unsupported national reconciliation/event totals/linepack/commercial imbalance, preliminary vs strict lane, revision and source summaries. Report contains only aggregate counts, selected provenance markers and file SHA-256, not raw measurements or free text. Selected feature markers do not attest every P7.2 change; missing markers indicate not evidenced by this export, not necessarily absent code. No provider/API access, independent truth labels, deployment SHA authentication or operational certification. No required coverage threshold chosen without live evidence. CI tests synthetic; local CLI validation and fresh deployment evidence required before declaring P7.2 operationally accepted.


## P0.16 single-capture alternative

From the system status view, open Dati, periodi e copertura and download "Scarica verifica fonti (stato + priorità)". The single file contains both objects from the same frozen capture. Use:

```bash
python -m scripts.p7_source_acceptance --sha "$(git rev-parse HEAD)" \
  --bundle /local/igor-source-acceptance.json \
  --output /local/p7-source-acceptance.json
```

The two-file mode is unchanged. The new core_source_review reports ten adapter-defined windows independently, with explicit missing, partial, stale, failed and unresolved-attempt blockers. Passing a window does not authenticate its contents or certify a source. The GME local-only check, MASE production evidence and MSD1 forecast gates are separate, not included in the denominator. The evaluator does not call APIs.
