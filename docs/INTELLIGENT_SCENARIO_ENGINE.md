# Intelligent Scenario Engine (P2)

The existing assistant accepts explicit, semicolon-separated operational scenarios, for example:

- `Scenario operativo: domanda +10%; ingressi -20%; GNL -15%; Monte Carlo`
- `Scenario operativo: freddo 5 °C; sensibilità 2%/°C; stoccaggio max 100 GWh/d`
- `Scenario operativo: importazioni via gasdotto -15%; giorno gas 2026-11-20`

The prefix is intentional: it selects the existing component-aware security stress engine rather than the older generic market/financial scenario. The parser accepts only supported explicit numeric assumptions. Unknown clauses, duplicates, out-of-range values and incomplete cold assumptions are rejected rather than ignored. Default base is the last completed gas day; an explicit date must be a completed day within the preceding 92 days. No unstated demand increase or cold sensitivity is introduced.

The baseline reuses the already acquired public network, inventory and sectoral demand observations. No extra API request or model fit. The chat excludes stale, failed, partial and estimated inputs; missing components remain missing. This is intentionally more conservative than the existing exploratory manual simulator. No demo replacement or user-entered baseline values in this path. The border shock applies uniformly to the mapped pipeline-entry flows, not a certified national import total. LNG is counted once, separately. Demand shocks and the explicit hypothetical cold response compose multiplicatively. Storage withdrawal is capped, not automatically redispatched. Exports, injection and production are held unchanged. Aggregate border reduction cannot be combined with a single-point capacity/outage shock. No new point-targeted scenario functionality.

A complete compatible baseline permits deterministic balance comparison and, only when requested, the existing seeded Monte Carlo risk engine. The stochastic parameters are illustrative defaults, exported with results; the simulated fraction of negative balances is conditional on those assumptions, not an actual probability of national supply failure. No monetary risk is computed without a price input; this route does not use a proxy price. Partial coverage cannot authorize a national deficit or a Monte Carlo probability. This is an aggregate one-gas-day sensitivity analysis, not hydraulic dispatch, topology, price forecasting or an official security-of-supply assessment.

The same report exposes the scenario assumptions, baseline inputs, source references, coverage, model output and SHA-256 input fingerprint in JSON. No new dependencies, menus, external services or LLM calls. The existing chat access policy is unchanged. Free-form requests outside the explicit supported grammar are not covered by this path. Live coverage, scenario usefulness and stochastic calibration are not established by the synthetic regression tests.
