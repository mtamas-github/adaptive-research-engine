"""Read-only provider usage clients. Aggregate data never becomes task costs automatically."""

from __future__ import annotations

import os
from typing import Any

import httpx


class BillingReadError(ValueError):
    pass


async def fetch_usage(
    provider: str,
    *,
    start: int,
    end: int,
    project_id: str | None = None,
    api_key_id: str | None = None,
    generation_id: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    if end <= start:
        raise ValueError("A valid UTC usage interval is required")
    env = {
        "openai": "OPENAI_ADMIN_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "tavily": "TAVILY_API_KEY",
    }
    if provider not in env:
        raise ValueError("Unknown billing provider")
    key = os.getenv(env[provider])
    if not key:
        raise BillingReadError(f"Missing {env[provider]}; no inference-key fallback for billing")
    owned = client is None
    http = client or httpx.AsyncClient(timeout=30, follow_redirects=False)
    headers = {"Authorization": f"Bearer {key}"}

    async def get(path: str, params: Any = None) -> Any:
        response = await http.get(path, headers=headers, params=params)
        if response.status_code != 200:
            raise BillingReadError(
                f"{provider} usage read returned HTTP {response.status_code}; credentials and body withheld"
            )
        return response.json()

    try:
        if provider == "openai":
            params: list[tuple[str, str | int]] = [
                ("start_time", start),
                ("end_time", end),
                ("bucket_width", "1d"),
            ]
            if project_id:
                params.append(("project_ids", project_id))
            token_params = [
                *params,
                ("group_by", "project_id"),
                ("group_by", "api_key_id"),
                ("group_by", "model"),
            ]
            if api_key_id:
                token_params.append(("api_key_ids", api_key_id))
                params.append(("api_key_ids", api_key_id))
            results = {}
            for name, endpoint, query in [
                ("tokens", "usage/completions", token_params),
                (
                    "costs",
                    "costs",
                    [
                        *params,
                        ("group_by", "project_id"),
                        ("group_by", "api_key_id"),
                        ("group_by", "line_item"),
                    ],
                ),
            ]:
                buckets = []
                page = None
                for _ in range(100):
                    response = await get(
                        "https://api.openai.com/v1/organization/" + endpoint,
                        [*query, *(([("page", page)]) if page else [])],
                    )
                    buckets.extend(response.get("data", []))
                    page = response.get("next_page") if response.get("has_more") else None
                    if not page:
                        break
                else:
                    raise BillingReadError(
                        "OpenAI usage pagination limit reached; do not reconcile incomplete data"
                    )
                results[name] = buckets
            return {
                "provider": provider,
                "scope": "organization_project_aggregate",
                "automatic_task_attribution": False,
                "billing_delay_possible": True,
                **results,
            }
        if provider == "openrouter":
            if generation_id:
                result = await get("https://openrouter.ai/api/v1/generation", {"id": generation_id})
                data = result.get("data", {})
                return {
                    "provider": provider,
                    "scope": "generation",
                    "generation_id": data.get("id"),
                    "actual_cost": data.get("total_cost"),
                    "request_id": data.get("request_id"),
                    "model": data.get("model"),
                    "input_tokens": data.get("native_tokens_prompt"),
                    "output_tokens": data.get("native_tokens_completion"),
                    "reasoning_tokens": data.get("native_tokens_reasoning"),
                    "billing_delay_possible": True,
                }
            result = await get("https://openrouter.ai/api/v1/key")
            data = result.get("data", {})
            return {
                "provider": provider,
                "scope": "key_lifetime_aggregate",
                "automatic_task_attribution": False,
                **{
                    k: data.get(k)
                    for k in (
                        "usage",
                        "usage_daily",
                        "usage_weekly",
                        "usage_monthly",
                        "limit",
                        "limit_remaining",
                    )
                },
            }
        from datetime import UTC, datetime

        response = await http.post(
            "https://api.tavily.com/logs",
            headers=headers,
            json={
                "start_date": datetime.fromtimestamp(start, UTC).date().isoformat(),
                "end_date": datetime.fromtimestamp(end, UTC).date().isoformat(),
                "filter_by_api_key": True,
                "limit": 1000,
            },
        )
        if response.status_code == 403:
            usage = await get("https://api.tavily.com/usage")
            key_usage = usage.get("key", {})
            return {
                "provider": provider,
                "scope": "key_credit_aggregate",
                "logs_unavailable_status": 403,
                "automatic_task_attribution": False,
                "actual_usd": None,
                "key_usage": {k: key_usage.get(k) for k in ("usage", "limit")},
                "records": [],
                "billing_delay_possible": True,
            }
        if response.status_code != 200:
            raise BillingReadError(
                f"Tavily usage logs returned HTTP {response.status_code}; response body withheld"
            )
        data = response.json()
        logs = data.get("logs", [])
        return {
            "provider": provider,
            "scope": "key_request_logs",
            "possibly_truncated": len(logs) >= 1000,
            "records": [
                {k: r.get(k) for k in ("request_id", "timestamp", "endpoint", "depth", "credits")}
                for r in logs
            ],
            "actual_usd": None,
            "billing_delay_possible": True,
        }
    finally:
        if owned:
            await http.aclose()
