# P7.4.1 — Retrospective multi-horizon evidence

Baseline main 127d454c28fc17e133632449d8b14045e7f433fc; PR #272 merged, CI #621 passed. P7.3 offline acceptance completed, not operational certification.

## Existing work reused

Forecast selection already has chronological adaptive and guarded one-step policies. The direct multivariate exploratory model has a distinct lagged multi-horizon evaluation; the prospective SQLite ledger records first/latest actual vintages. Neither should be conflated with the five main models' retrospective multi-horizon evidence. No new model, data source, fitting rule, model selection or UI changes in this phase.

## Protocol

Opt-in horizon_backtest records origin (last training calendar period), target, horizon, actual, estimate and valid native 80% interval if available. Daily H=1,3,7,14; monthly H=1,2,3,6. The existing final 56 daily / 30 monthly calendar periods are the fixed retrospective window. Opportunities equal the number of origins whose H-step target lies inside the window (56-H+1 or 30-H+1 for sufficiently long series). Missing target labels and unavailable predictions remain explicit denominators, not zeros. Seasonal/Bayesian models reuse the existing walk-forward multi-step calculations; state-space models request multiple steps from the current state before advancing it with exactly one observation. No additional fitting; optional longer prediction calls only. Native intervals are evaluated descriptively; empirical residual bands are not backfilled with knowledge of later errors.

Validate model identity, exact origin/target calendar, uniqueness, finite nonnegative actual/estimate and agreement with frozen revised historical labels. Compare each candidate with Seasonal naive on identical origin-target pairs; MAE/RMSE/bias/WAPE and interval sample counts/coverage. Scores from different pair sets must not be used as rankings. Minimum 12 pairs is an initial diagnostic, not statistical significance or operational acceptance. Missing baseline means no comparison.

The existing P4 CI archive benchmark now exports horizon_evidence in its public artifact, with no second set of fits. The existing one-step acceptance gate is unchanged; malformed trace evidence raises an error. Real benchmark data are the bundled revised JRC archive and daily only; monthly capability is tested with synthetic fixtures. Default UI/assistant paths do not collect the larger trace. No provider/LLM calls, paid services, new dependencies or GME changes.

## Limits and next step

No as-of publication vintages: retrospective results may reflect revisions not known at the historical origin. Calendar lead from last training period is not necessarily issuance lead when publication delays occur. Native state-space holdout uses fixed coefficients with sequential state updates, while final model refits; this is not a replay of every production refit. The optional trace records complete pairs, not forecasts with unavailable targets. The denominator preserves missing opportunities. No model promotion, no future coverage guarantee. P7.4.2 will establish horizon-specific chronological selection and independent verification; subsequent phases address empirical interval calibration, prospective ledger, publication lag, drift, fallback/abstention, UI and acceptance. CI validation required.
