"""Exact trusted identifiers for search planning and offline diagnostic replay."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from research_engine.acquisition_config import AcquisitionScope
from research_engine.agents.acquisition import SearchPlan, SearchQuery
from research_engine.providers.diagnostics import SemanticValidationError
from research_engine.services.retrieval import canonical_url


def search_contract(
    scope: AcquisitionScope, requirements: dict[str, str], query_limit: int
) -> dict[str, Any]:
    return {
        "language_values": scope.languages,
        "jurisdiction_values": scope.jurisdictions,
        "requirement_ids": list(requirements),
        "query_limit": query_limit,
        "rules": (
            "Copy exact language codes into plan.languages; each query.language is ONE listed code. "
            "Copy every required jurisdiction into plan.jurisdictions; each query.jurisdiction is ONE listed operational jurisdiction. "
            "Never combine languages/jurisdictions or replace identifiers with descriptions. "
            "Other legal origins and conditional cross-border applicability belong in query text and source_type, not jurisdiction identifiers. "
            "Use separate concise targeted queries for different languages or jurisdictions, at most query_limit entries including human_followup entries. "
            "These identifier rules do not exclude relevant foreign/EU original sources or change source access/retention restrictions."
        ),
    }


def validate_search_plan(
    plan: SearchPlan, scope: AcquisitionScope, requirements: dict[str, str]
) -> None:
    if not set(scope.languages) <= set(plan.languages):
        raise SemanticValidationError(
            "Plan omitted required languages", "languages", plan.languages, scope.languages
        )
    if not set(scope.jurisdictions) <= set(plan.jurisdictions):
        raise SemanticValidationError(
            "Plan omitted required jurisdictions",
            "jurisdictions",
            plan.jurisdictions,
            scope.jurisdictions,
        )
    for index, query in enumerate(plan.queries):
        validate_search_query(query, scope, requirements, prefix=f"queries[{index}]")


def validate_search_query(
    query: SearchQuery,
    scope: AcquisitionScope,
    requirements: dict[str, str],
    *,
    prefix: str = "query",
) -> None:
    def reject(message: str, field: str, actual: Any, expected: Any) -> None:
        raise SemanticValidationError(message, f"{prefix}.{field}", actual, expected)

    if not set(query.requirement_ids) <= set(requirements):
        reject(
            "Search references an unknown requirement",
            "requirement_ids",
            query.requirement_ids,
            list(requirements),
        )
    if scope.languages and query.language not in scope.languages:
        reject(
            "Search language is outside trusted scope", "language", query.language, scope.languages
        )
    if scope.jurisdictions and query.jurisdiction not in scope.jurisdictions:
        reject(
            "Search jurisdiction is outside trusted scope",
            "jurisdiction",
            query.jurisdiction,
            scope.jurisdictions,
        )
    for field in ["preferred_domains", "restricted_domains"]:
        for index, domain in enumerate(getattr(query, field)):
            try:
                parsed = canonical_url("https://" + domain)
            except ValueError as error:
                raise SemanticValidationError(
                    "Invalid search domain",
                    f"{prefix}.{field}[{index}]",
                    domain,
                    "explicit hostname",
                ) from error
            if urlsplit(parsed).hostname != domain.lower().rstrip(".") or "/" in domain:
                reject("Invalid search domain", f"{field}[{index}]", domain, "explicit hostname")
    if scope.restricted_domains:
        if any(
            not any(d == cap or d.endswith("." + cap) for cap in scope.restricted_domains)
            for d in query.restricted_domains
        ):
            reject(
                "Search loosens mandatory domain restrictions",
                "restricted_domains",
                query.restricted_domains,
                scope.restricted_domains,
            )
        if not query.restricted_domains:
            query.restricted_domains = list(scope.restricted_domains)
