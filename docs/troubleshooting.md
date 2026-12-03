# Troubleshooting

- **Docker daemon permission denied/unavailable:** start Docker Desktop or your engine and allow local socket access. `docker info` and `docker compose version` should succeed. No database command installs Docker automatically.
- **Package resolution/download fails:** check access to PyPI and Python package download hosts. Use `uv sync --locked`; do not loosen the lockfile to bypass a transient network error. GPT Researcher's dependency set includes large document/NLP wheels.
- **Database unavailable:** run `docker compose up -d --wait`, inspect `docker compose logs postgres`, and confirm port 55432 is free. Use matching application and checkpoint database/credentials.
- **Missing research/checkpoint tables:** run `research-engine db init`. Compose initialization scripts run only for a fresh volume; Alembic and checkpointer initialization are also needed for existing databases.
- **Migration drift:** run `uv run alembic check`. The migration connection uses public as its introspection search path, because a PostgreSQL username matching `research` otherwise makes research the implicit default schema. Explicit research-schema model references are retained.
- **No model assignments:** fill independent models/agents YAML after explicitly choosing models. Synthetic mode remains usable without profiles or keys.
- **Secret missing even though listed in a file:** the CLI loads local `.env`; library callers should export credentials themselves. YAML `api_key_env` is the name of the environment variable, not the key value.
- **Model refuses/truncates/malformed output:** use a model supporting strict JSON Schema, adjust output/input limits, and inspect AgentExecution error types and recorded fallback audit events. Raw SDK responses are deliberately excluded from terminal logs. Retries are bounded.
- **Task budget cannot cover next call:** configure accurate prices and increase the explicit task allocation/ceiling for a new run, or split a large task. Conservative preflight includes bounded provider retries and configured fallback models.
- **GPT Researcher network opt-in required:** its own scraper is not DNS-pinned by this engine. Opt in only in an appropriately restricted runtime; verifier retrieval still blocks private addresses, redirects to private hosts and large responses.
- **Source inaccessible:** inspect Source retrieval_status and blocked tasks. A report citation alone never substitutes for an original. Correct access or attach an authorized text/PDF copy and add a new task.
- **Task waits forever:** inspect prerequisites, depth, attempts, run stop_reason and project/run/task budgets. Completed investigations can have unresolved blocked work. New work requires a new run after terminal stopping; pause/review uses resume.
- **Resume says pending reviews:** resolve every pending review first. Approved recommendations remain historical records; later model proposals cannot overwrite them.
- **Uncertain external operation:** inspect provider-side execution/billing and saved artifact receipts. Reject or explicitly request a new investigation. The engine deliberately does not replay an uncertain paid request.
- **Artifact/document missing or hash mismatch:** restore the matching document/artifact backup. A database-only backup cannot reproduce external results whose files are missing. Never edit content-addressed files in place.
- **Run already active/being driven:** another driver holds the advisory lock or the project already has a paused/running run. Use run status/resume/cancel; do not start a second driver for the same project.

Keep logs and reports local by default. Enabling LangSmith requires both tracing and sensitive-data consent settings; GPT Researcher child tracing remains disabled. Do not paste raw private source material or keys into public issue reports.
