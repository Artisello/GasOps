# P7.4.2 — Independent chronological model-selection diagnostic

Baseline main 22b8fceac8e3bdcbde42a465b191531788565fa7; PR #273 merged and CI #623 passed. Reuse the validated P7.4.1 calendar and model traces. No new fits, sources, packages or provider calls.

## Fixed protocol (v1)

For each supported horizon, sort all scheduled origin-target pairs, including unavailable pairs. Reserve the first floor(0.6*N) origins for selection and the rest for verification. Remove selection origins whose target extends beyond the first verification training-end date. This maturity purge prevents a long-horizon outcome from entering selection before its calendar label is observable under the immediate-availability assumption. It does not establish historical publication availability. Neither missing labels nor candidate availability move the split.

Selection requires the seasonal baseline to cover at least 80% of retained scheduled origins and at least 12 paired observations. A challenger must have predictions on every baseline selection origin, so rankings compare exactly the same targets, and must improve selection MAE by at least 5%; tie favors baseline. If the baseline has zero error no challenger is admitted. Fixed engineering thresholds are not fitted to the archive and do not imply significance. Missing candidate predictions are recorded, not imputed. An unavailable baseline means no selection.

Freeze the chosen model before scoring the later block. Its comparison with baseline uses common pairs only, records expected/available/paired/missing counts and MAE/RMSE/bias/WAPE, and requires at least 12 pairs and 80% scheduled coverage before reporting a comparative outcome. Descriptive scores may remain visible below the gate but beats_baseline is null. A losing or unavailable challenger remains the chosen model for this diagnostic: no switching to the verification winner and no automatic deployment. Baseline-only selection is a reference result, not demonstrated improvement. Calendar origins are not real issuance timestamps.

For the existing 56 daily-period backtest, H14 has 43 scheduled origins, 25 allocated to selection, 13 purged, 12 retained, and 18 verification. For the 30 monthly-period window, H6 has 25 origins, 15 allocated to selection, five purged, ten retained and ten verification: insufficient by design. Do not silently relax the threshold or extend/tune the window using test results.

## Integration and limits

The existing P4 archive artifact gains horizon_evidence.chronological_selection. No change to one-step guarded_v2 live selection, forecast output, empirical bands, the prospective ledger, UI or release-gate thresholds. The actual CI benchmark is daily revised JRC archive; monthly cases are synthetic. Ten new parameterized cases cover fixed splits, purged targets, future error changes, disappearing challengers, unequal candidate samples, minimum gain, zero baseline and missing coverage. Historical model trace generation may itself depend on successful final fit for state-space models; P7.4.3 will examine that leakage/availability risk and delayed publication. Revised observations, overlapping multi-step errors, small holdouts and model-specific training procedures prevent inference of prospective statistical superiority. No operational certification or automatic promotion. CI required.
