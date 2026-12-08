---
doc_authority: intent
---

# OpenRouter ZDR, Logging & Key Separation Policy

All LLM-assisted development workflows and future Phase 6 evaluation gates
route through OpenRouter under strict Zero Data Retention (ZDR), disabled
prompt logging, and spend-capped key isolation.

## Policy Controls

- **Account-Level ZDR:** Enabled across all active model groups under
  `Settings > Privacy` (primary ZDR boundary; cannot be weakened by per-request
  flags).
- **Server-Side Guardrails:** OpenRouter Guardrails attached to all keys enforce
  the single pinned model (`deepseek/deepseek-v4.1-flash-1017`) and the more
  trustworthy ZDR providers (`cloudflare`, `cohere`, `digitalocean`)
  server-side. This is the primary model/provider boundary; `opencode.json`
  request settings are defense in depth.
- **Safety Retention Handling:** **ZDR only** — no Safety Retention exceptions
  for Google or any other model group.
- **Training & Data Collection Opt-Out:** Providers that train on or retain
  prompts are excluded; **OpenRouter Use of Inputs/Outputs** (1% discount) is
  disabled.
- **Prompt/Completion Logging:** **Input & Output Logging** is disabled under
  `Settings > Observability`; no **Broadcast** log sinks are enabled. Request
  metadata (token counts, model, latency, cost) remains available for FinOps.
- **Defense-in-Depth Boundary:** ZDR governs upstream inference retention only.
  Real PII and secrets are still strictly prohibited from prompts and Git via
  `betterleaks`, `.gitignore`, and fabricated `USE_FIXTURES=true` test data.
- **Scope limit:** ZDR enforces providers' published zero-retention routing
  terms. Statutory legal holds and external tools/MCPs (e.g., Exa) sit outside
  OpenRouter routing and are governed separately.

## Key Separation & Spend Caps

| Key Purpose | Storage / Injection | Spend Cap | Guardrail / Scope |
| --- | --- | --- | --- |
| Sandbox Agent (OpenCode) | Host-side `sbx` proxy env (never in `.env` or Git) | Higher cap for interactive development | Account ZDR + OpenRouter Guardrail (single model + vetted ZDR providers) |
| Docs Bot (GitHub Actions) | GitHub Actions repository secret | Very low cap for automated CI | Account ZDR + OpenRouter Guardrail (single model + vetted ZDR providers) |

- Exact cap amounts are set in OpenRouter and intentionally not recorded in Git.
- Keys are never shared across interactive coding and automated CI workflows.
- The environment template keeps `OPENROUTER_API_KEY` blank; real keys are
  injected by `sbx` from the host keychain. `make secrets` verifies zero keys
  appear in the working tree or Git history.

## OpenCode Request-Level ZDR Decision

- **Support status:** OpenCode V2 supports provider-wide request-body overrides
  via `providers.openrouter.body`; model-specific overrides are also available
  via `providers.openrouter.models.<slug>.body`. The V1
  `provider.<id>.models.<slug>.options` shape is migration-compatible but is not
  the documented V2 path.
- **Repo configuration:** Enabled at the provider level in both
  `development/sandbox/opencode-strict/opencode.json` and
  `development/docs_bot/opencode.json` so model changes and overrides remain
  covered by the request-level policy:

```jsonc
"providers": {
  "openrouter": {
    "body": {
      "provider": {
        "only": ["cloudflare", "cohere", "digitalocean"],
        "sort": "price",
        "zdr": true,
        "data_collection": "deny"
      }
    }
  }
}
```

- **Fallback behavior:** `allow_fallbacks` is left at its default (`true`).
  `only` is a hard provider/endpoint allowlist; `allow_fallbacks: true` cannot
  route outside it. With `sort: "price"`, the provider pool is ordered by
  price and fallback proceeds to the next provider in that order. Setting
  `allow_fallbacks: false` would collapse the pool to the cheapest provider and
  surface a transient 429/5xx instead of trying the next allowed provider. If no
  provider satisfies `only` + `zdr` + `data_collection`, the request fails
  closed.
- **Provider allowlist:** `only` restricts providers/endpoints, not model
  variants. The model is pinned by the `model` field and the server-side
  Guardrail. The docs-bot `DOCS_BOT_MODEL` override and sandbox `/models`
  selections are constrained by the Guardrail; changing models requires
  updating the Guardrail.
- **Request body:** `provider.zdr = true` and
  `provider.data_collection = "deny"` are sent on every OpenRouter request.
  Account-level ZDR remains the primary boundary.
- **Version check:** Both the sandbox and docs-bot workflows use the same baked
  OpenCode image (`OPENCODE_VERSION` in
  `development/sandbox/opencode-strict/opencode.dockerfile`), so the V2
  `providers` block applies to both.
- **Migration check:** Neither config currently has a V1 `provider` key, so the
  V2 `providers` block does not mix formats.
- **Caveat:** Editor schema validation may lag the V2 docs; the runtime check is
  `opencode debug config` after editing.

## Human Verification Checklist

Last verified: **2026-12-02** by **Andrei Borissenko**

- [x] `Settings > Privacy`: ZDR enabled for all used model groups
- [x] `Settings > Privacy`: Safety Retention policy explicitly set (`ZDR only`)
- [x] `Settings > Privacy`: OpenRouter Use of Inputs/Outputs (1% discount) OFF
- [x] `Settings > Observability`: Input & Output Logging OFF; Broadcast OFF
- [x] `Settings > Keys`: Separate spend-capped keys confirmed for Sandbox Agent
      and Docs Bot (higher sandbox cap; very low docs-bot cap)
- [x] OpenRouter Guardrails: Guardrails attached to all keys, restricting the
      pinned model and the vetted ZDR providers; negative request confirmed
      enforcement
- [x] OpenCode request-level ZDR behavior checked and recorded above
- [x] `make verify` passes with zero `betterleaks` findings

## References

- [OpenCode V2 models](https://opencode.ai/docs/models)
- [OpenCode V2 providers](https://opencode.ai/docs/providers)
- [OpenRouter ZDR](https://openrouter.ai/docs/guides/features/zdr)
- [OpenRouter data collection](https://openrouter.ai/docs/guides/privacy/data-collection)
- [OpenRouter Guardrails](https://openrouter.ai/docs/guides/features/guardrails)
- [OpenRouter provider routing](https://openrouter.ai/docs/guides/routing/provider-selection)
