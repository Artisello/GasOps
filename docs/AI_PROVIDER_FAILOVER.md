# P5.7 — Optional secondary provider

The assistant defaults to the configured primary, then the existing local deterministic report. Optional failover is restricted to standalone grounded synthesis of already-computed evidence, not document claims, tools, routing or dataset planning. It switches on cooldown, HTTP 408/429/500/502/503/504, timeout or connection failure (not TLS certificate failure). Auth, bad requests, missing model, budget denial and invalid evidence do not themselves trigger switching. Existing citation, quantity and semantic validators still apply.

One alternate remote HTTPS host, independent model and credential; never reuse the primary key. Explicit opt-in is required for transmission of the same synthesis payload and potential costs. Review provider data terms, retention, endpoint and actual model compatibility first.

Server secrets (example placeholders only; keep existing primary unchanged):

    GASOPS_LLM_FALLBACK_ENABLED = "true"
    GASOPS_ALLOW_PAID_LLM = "true"
    GASOPS_LLM_FALLBACK_URL = "https://YOUR_AUTHORIZED_PROVIDER/v1"
    GASOPS_LLM_FALLBACK_MODEL = "YOUR_COMPATIBLE_MODEL"
    GASOPS_LLM_FALLBACK_API_KEY = "YOUR_SEPARATE_KEY"

No key or endpoint automatically provisioned. Without opt-in, or with malformed optional configuration, primary behavior remains unchanged. Local primary cannot fail over remotely. Each actual call reserves the existing shared SQLite budget (30/24h, 4/min); max three calls per reasoner, including format repair. A cooldown skip consumes no reservation. Once switched, eligible repair stays on the secondary; no cycling after its failure. 429 on either provider uses bounded process-local cooldown. Synthesis cache is disabled while fallback is configured. Report model reflects accepted synthesis, usage tracks alternate calls and responses; response count is not acceptance count. User questions may themselves contain personal information: do not submit private data to remote providers.

Offline regression tests use mock endpoints; live secondary availability, pricing, latency and answer quality remain unverified. Existing primary connection test remains primary-only. No new dependencies.
