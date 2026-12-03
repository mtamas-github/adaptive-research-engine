"""Explicit Tavily transport. No SDK retry loop; no credentials in receipts."""

from __future__ import annotations

import json
import os
import unicodedata
import uuid
from typing import Any

import httpx

from research_engine.acquisition_config import AcquisitionConfig
from research_engine.agents.acquisition import SearchPage, SearchQuery, SearchResult
from research_engine.providers.dispatch import record


def request_parameters(query: SearchQuery, config: AcquisitionConfig) -> dict[str, Any]:
    restricted = query.restricted_domains or config.scope.restricted_domains
    preferred = query.preferred_domains or config.scope.preferred_domains
    return {
        "query": query.query,
        "search_depth": config.search_depth,
        "max_results": config.results_per_query,
        "topic": "general",
        "include_usage": True,
        "auto_parameters": False,
        "include_answer": False,
        "include_raw_content": False,
        "language": query.language,
        "include_domains": restricted or preferred,
        **(
            {"include_domains_mode": "restrict" if restricted else "prefer"}
            if restricted or preferred
            else {}
        ),
    }


def request_key(parameters: dict[str, Any]) -> str:
    import hashlib

    value = dict(parameters)
    value["query"] = " ".join(unicodedata.normalize("NFKC", value["query"]).casefold().split())
    value["include_domains"] = sorted(value.get("include_domains", []))
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


class SearchFailure(RuntimeError):
    def __init__(self, attempts: list[dict[str, Any]], cost: float):
        super().__init__("Tavily acquisition failed; inspect the recorded search attempts")
        self.usage_metadata = {
            "attempts": attempts,
            "usage_complete": False,
            "accounting_components": {
                "unreconciled": str(cost),
                "unknown_components": ["search_dispatch_without_complete_usage"],
            },
        }


class TavilySearchClient:
    def __init__(self, api_key_env: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key_env, self.transport = api_key_env, transport

    async def search(
        self, query: SearchQuery, config: AcquisitionConfig, usd_per_credit: float
    ) -> tuple[SearchPage, dict[str, Any]]:
        key = os.getenv(self.api_key_env)
        if not key:
            raise ValueError(f"Missing search credential: {self.api_key_env}")
        parameters = request_parameters(query, config)
        attempts = []
        for attempt in range(config.max_search_attempts):
            try:
                async with httpx.AsyncClient(
                    timeout=45, transport=self.transport, trust_env=False
                ) as client:
                    dispatch_id = str(uuid.uuid4())
                    await record(
                        "provider_dispatch_started",
                        {"dispatch_id": dispatch_id, "provider": "tavily", "kind": "search"},
                    )
                    response = await client.post(
                        "https://api.tavily.com/search",
                        json=parameters,
                        headers={"Authorization": f"Bearer {key}"},
                    )
                response.raise_for_status()
                data = response.json()
                credits = (data.get("usage") or {}).get("credits")
                await record(
                    "provider_usage_received",
                    {
                        "dispatch_id": dispatch_id,
                        "kind": "search",
                        "receipt": {
                            "provider": "tavily",
                            "request_id": data.get("request_id"),
                            "credits": credits,
                            "usd_per_credit": usd_per_credit,
                        },
                    },
                )
                await record(
                    "provider_response_received",
                    {
                        "dispatch_id": dispatch_id,
                        "response_text": json.dumps(data, ensure_ascii=False),
                    },
                )
                attempts.append(
                    {
                        "attempt": attempt + 1,
                        "status": "completed",
                        "request_id": data.get("request_id"),
                        "credits": credits,
                        "dispatched": True,
                    }
                )
                page = SearchPage(
                    results=[
                        SearchResult(
                            url=r["url"],
                            title=r.get("title", ""),
                            content=r.get("content", ""),
                            score=r.get("score"),
                        )
                        for r in data.get("results", [])
                        if isinstance(r, dict) and isinstance(r.get("url"), str)
                    ],
                    request_id=data.get("request_id"),
                    credits=credits,
                )
                # Failed preceding attempts are conservatively held, never priced as zero.
                unknown = sum(a["status"] == "failed" for a in attempts) * 2 * usd_per_credit
                estimate = (
                    float(
                        credits
                        if credits is not None
                        else 2
                        if config.search_depth == "advanced"
                        else 1
                    )
                    * usd_per_credit
                )
                return page, {
                    "provider": "tavily",
                    "model": None,
                    "attempts": attempts,
                    "retry_count": attempt,
                    "cache_key": request_key(parameters),
                    "usage_complete": unknown == 0 and credits is not None,
                    "accounted_cost": estimate + unknown,
                    "actual_cost": None,
                    "accounting_components": {
                        "search_estimated": str(estimate),
                        "unreconciled": str(unknown),
                        "unknown_components": (
                            ["search_dispatch_without_complete_usage"]
                            if unknown or credits is None
                            else []
                        ),
                        "breakdown": [
                            {
                                "provider": "tavily",
                                "agent": "acquisition_search",
                                "kind": "search_estimated",
                                "amount": str(estimate),
                                "basis": "provider credits at standard USD/credit; not a USD invoice",
                            }
                        ],
                    },
                    "search_usage": {
                        "attempts": [
                            {"provider": "tavily", **a, "search_depth": config.search_depth}
                            for a in attempts
                        ],
                        "in_flight": 0,
                    },
                }
            except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
                attempts.append(
                    {
                        "attempt": attempt + 1,
                        "status": "failed",
                        "error_type": type(exc).__name__,
                        "dispatched": True,
                    }
                )
        raise SearchFailure(attempts, len(attempts) * 2 * usd_per_credit)
