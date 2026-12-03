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
from research_engine.providers.diagnostics import ExecutionDeadlineError
from research_engine.providers.dispatch import record
from research_engine.services.budgets import BudgetExhausted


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
    """A single dispatched search failure with durable usage independent of parsing."""

    def __init__(
        self,
        attempts: list[dict[str, Any]],
        cost: float,
        *,
        receipt: dict[str, Any] | None = None,
        retryable: bool = False,
    ):
        super().__init__("Tavily acquisition failed; inspect the recorded search attempts")
        self.attempts = attempts
        self.retryable = retryable
        known = receipt is not None and receipt.get("credits") is not None
        self.usage_metadata = {
            "attempts": attempts,
            "usage_complete": known,
            "accounting_components": {
                "search_estimated": str(cost) if known else "0",
                "unreconciled": "0" if known else str(cost),
                "unknown_components": [] if known else ["search_dispatch_without_complete_usage"],
            },
        }
        self.failure_diagnostics = {
            "category": "search_transport_failure" if retryable else "search_response_failure",
            "dispatched": any(a.get("dispatched") for a in attempts),
            "attempts": attempts,
            "error_type": attempts[-1].get("error_type") if attempts else "SearchFailure",
            "message": str(self),
        }


class TavilySearchClient:
    def __init__(self, api_key_env: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key_env, self.transport = api_key_env, transport

    async def search(
        self, query: SearchQuery, config: AcquisitionConfig, usd_per_credit: float
    ) -> tuple[SearchPage, dict[str, Any]]:
        """Execute one HTTP attempt. Resource failures never become search failures."""
        key = os.getenv(self.api_key_env)
        if not key:
            raise ValueError(f"Missing search credential: {self.api_key_env}")
        parameters = request_parameters(query, config)
        dispatch_id = str(uuid.uuid4())
        dispatched = False
        receipt = None
        expected_credits = 2 if config.search_depth == "advanced" else 1
        try:
            async with httpx.AsyncClient(
                timeout=45, transport=self.transport, trust_env=False
            ) as client:
                await record(
                    "provider_dispatch_started",
                    {
                        "dispatch_id": dispatch_id,
                        "provider": "tavily",
                        "kind": "search",
                    },
                )
                dispatched = True
                response = await client.post(
                    "https://api.tavily.com/search",
                    json=parameters,
                    headers={"Authorization": f"Bearer {key}"},
                )
            response.raise_for_status()
            data = response.json()
            credits = (data.get("usage") or {}).get("credits")
            receipt = {
                "provider": "tavily",
                "request_id": data.get("request_id"),
                "credits": credits,
                "usd_per_credit": usd_per_credit,
            }
            await record(
                "provider_usage_received",
                {
                    "dispatch_id": dispatch_id,
                    "kind": "search",
                    "receipt": receipt,
                },
            )
            await record(
                "provider_response_received",
                {
                    "dispatch_id": dispatch_id,
                    "response_text": json.dumps(data, ensure_ascii=False),
                },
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
            await record(
                "provider_result_validated",
                {
                    "dispatch_id": dispatch_id,
                    "response_text": page.model_dump_json(),
                },
            )
            estimate = float(credits if credits is not None else expected_credits) * usd_per_credit
            attempt = {
                "attempt": 1,
                "status": "completed",
                "request_id": data.get("request_id"),
                "credits": credits,
                "dispatched": True,
            }
            return page, {
                "provider": "tavily",
                "model": None,
                "attempts": [attempt],
                "retry_count": 0,
                "cache_key": request_key(parameters),
                "usage_complete": credits is not None,
                "accounted_cost": estimate,
                "actual_cost": None,
                "accounting_components": {
                    "search_estimated": str(estimate) if credits is not None else "0",
                    "unreconciled": "0" if credits is not None else str(estimate),
                    "unknown_components": []
                    if credits is not None
                    else ["search_dispatch_without_complete_usage"],
                    "breakdown": [
                        {
                            "provider": "tavily",
                            "agent": "acquisition_search",
                            "kind": "search_estimated" if credits is not None else "unreconciled",
                            "amount": str(estimate),
                            "basis": "provider credits at standard USD/credit; not a USD invoice",
                        }
                    ],
                },
                "search_usage": {
                    "attempts": [
                        {"provider": "tavily", **attempt, "search_depth": config.search_depth}
                    ],
                    "in_flight": 0,
                },
            }
        except (BudgetExhausted, ExecutionDeadlineError) as exc:
            resource_error: Any = exc
            resource_error.failure_diagnostics = {
                "stage": "acquisition_search",
                "category": "execution_limit"
                if isinstance(exc, ExecutionDeadlineError)
                else "stage_resource_limit",
                "message": str(exc),
                "dispatched": dispatched,
                "error_type": type(exc).__name__,
            }
            if not dispatched:
                resource_error.usage_metadata = {
                    "actual_cost": 0,
                    "usage_complete": True,
                    "accounting_components": {},
                }
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            known = receipt is not None and receipt.get("credits") is not None
            cost = (
                float((receipt or {})["credits"])
                if known
                else expected_credits
                if dispatched
                else 0
            ) * usd_per_credit
            retryable = isinstance(exc, httpx.TransportError) or (
                isinstance(exc, httpx.HTTPStatusError)
                and (exc.response.status_code in {408, 429} or exc.response.status_code >= 500)
            )
            attempt = {
                "attempt": 1,
                "status": "failed",
                "error_type": type(exc).__name__,
                "dispatched": dispatched,
                "credits": receipt.get("credits") if receipt else None,
                "request_id": receipt.get("request_id") if receipt else None,
                "usage_available": known,
            }
            if isinstance(exc, httpx.HTTPStatusError):
                attempt["http_status"] = exc.response.status_code
            raise SearchFailure([attempt], cost, receipt=receipt, retryable=retryable) from exc
