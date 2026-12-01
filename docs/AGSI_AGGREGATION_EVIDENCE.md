# P0.37 — AGSI aggregation and rounding evidence

## Official documentation

- GIE API manual v013 (6 March 2025), section 2.3.1, PDF page 7: https://www.gie.eu/transparency-platform/GIE_API_documentation_v013.pdf . The three daily flow fields are declared at two-digit accuracy; netWithdrawal is withdrawal minus injection. The optional children field and coveredCapacity are described. The manual does not specify the rounding algorithm or the order of national aggregation. Section 7 documents country/company/facility filters and exact gas-day queries.
- GIE transparency roundtable, slide 21: https://www.gie.eu/download/2022/GIE_TRA_ROUNDTABLE_II_018.pdf . The provider distinguishes source precision from publication precision. This is not a guarantee of any specific national rounding algorithm.
- GIE data definitions: https://agsi.gie.eu/data-definition

The prior deployment audit reported 12 discrepancies among 13 observed days, compatible with the mixed-grid hypothesis. Example gas day 29 November 2026: 694.30 - 77.62 - 616.70 = -0.02 GWh/d. The 0.015 GWh/d conditional independent final rounding bound is exceeded. The alternative 0.105 bound is illustrative, not an acceptance criterion.

## New read-only evidence

If the original Italian country response contains immediate children, compare each of the three country quantities with sums of those children using exact Decimal arithmetic. Decompose the country residual into the sum of child residuals and the aggregation residual. Report confirmed/estimated child counts, the provider's coveredCapacity field when valid, and the conditional per-field bound (n+1)*0.01/2. Reject duplicate identities, mismatched days, missing quantities and oversized child lists; do not recursively sum virtual groups or substitute a computed national measure. Coverage of the returned children, their non-overlap, contemporaneity and the actual provider algorithm remain unverified even if a conditional bound is met. No extra API calls; absent children are explicitly reported. All results remain documentary, including when coveredCapacity is 100%.

The aggregation evidence is available in the existing source-health flow_consistency_audit rows and deployment export. The strict 0.015 threshold, publication rules, flow_review and balance qualification are unchanged.

## Provider questions

Use the Contact Us link on https://agsi.gie.eu/data-definition and identify AGSI / Italy / country aggregate / gas day 2026-11-29. Ask whether national withdrawal, injection and netWithdrawal are separately rounded, the precision before and after aggregation, whether netWithdrawal is computed before or after rounding, and whether the same operator set/vintage is used for each field. Include the three published values above, without API keys. Until provider confirmation and matching component evidence, do not claim a rounding explanation as established.

No live GIE call was made in this change; the existing deployment may not return children. The original component-level methodology remains unresolved.
