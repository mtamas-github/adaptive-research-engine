# ADR 002: Isolated GPT Researcher and conservative task allocations

Status: accepted.

GPT Researcher is replaceable behind ResearchWorker. Each execution runs in a fresh subprocess with its own temporary config, working directory and allowlisted environment. This avoids global environment races and accidental model selection across concurrent projects. Worker model names are always explicitly set for upstream FAST/SMART/STRATEGIC roles. Unsupported search names fail closed. Keyword context filtering disables upstream default embeddings; a separate explicit profile enables them.

Budget reservations cover an entire task attempt across project/run/task scopes before scheduling concurrent work. Structured model calls have an additional conservative preflight based on configured prices and retry/fallback bounds. Unknown charges and failed work consume the entire allocation. Worker-reported and agent-estimated components remain distinguishable. This enforces scheduling limits, not external billing: upstream autonomous internals can overshoot before reporting cost. Provider-side caps and runtime network restrictions remain necessary.

Rejected alternatives: changing process environment around each async GPT Researcher call (racy), trusting post-run spend as a hard cap (too late), and silently selecting cheaper fallback models (unreviewable provenance).
