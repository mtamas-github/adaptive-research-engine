# ADR 004: Explicit execution profiles, premium approval and usage receipts

Status: accepted, 1 December 2026.

Use shared named model profiles plus Economy/Balanced/Deep YAML overlays. Balanced implements the requested default assignments. New runs snapshot the resolved overlay; resume preserves it. Availability, standard prices and parameter support are checked through unpaid provider catalogues and official model documentation, with sanitized evidence saved under docs/catalogues. Missing models or price/parameter mismatches fail explicitly; no fallback model is configured.

Keep Astra unassigned and require invocation-level explicit approval if an operator deliberately assigns it to a structured role. Reject premium profiles in automatic fallback chains and worker/smoke execution. A CLI approval records its scope in AuditEvent and does not change routing.

GPT Researcher 0.17.0 lacks the current GPT-6.2 pricing/reasoning tables. Apply documented LLM_KWARGS for explicit reasoning and omitted temperature, preserving independent model identities and keyword context filtering. Observe LangChain's completion token metadata instead of treating upstream local cost estimates as actual charges. Billed reasoning is already in output totals; retain a separate breakdown without adding it twice. Preserve provider-reported usage.cost when available, and label mixed/incomplete totals as estimates with actual components retained separately.

Smoke commands require explicit stage, allocation and paid opt-in, with no automatic progression to the proposed pilot/full-investigation budgets. Reservations bound scheduling, while autonomous upstream retry/search expenditure still requires provider-side caps. Catalogue checks and default automated tests never invoke paid inference or search.
