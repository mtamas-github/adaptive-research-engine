"""Unpaid catalogue GET checks. No completions, embeddings or search requests."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from research_engine.config import Configuration, ModelProfile


def parse_openai_document(text: str, profile: ModelProfile) -> dict[str, Any]:
    def price(metric: str) -> Decimal:
        match = re.search(
            r"^\|\s*" + metric + r"\s*\|\s*\$([\d.]+)\s*\|", text, re.MULTILINE | re.IGNORECASE
        )
        if match is None:
            raise ValueError(f"Cannot verify standard {metric} pricing for {profile.model}")
        return Decimal(match[1])

    input_price = price("Cost" if profile.purpose == "embedding" else "Input")
    output_price = Decimal(0) if profile.purpose == "embedding" else price("Output")
    if input_price != Decimal(str(profile.input_per_million)) or output_price != Decimal(
        str(profile.output_per_million)
    ):
        raise ValueError(
            f"Standard pricing differs from configuration for {profile.model}; no substitution performed"
        )
    if profile.structured_output and "- structured_outputs" not in text:
        raise ValueError(f"Structured output not verified for {profile.model}")
    if profile.reasoning_effort:
        if "reasoning" not in text.lower() or (
            profile.reasoning_effort == "none"
            and "rejects requests that set reasoning effort to `none`" in text
        ):
            raise ValueError(f"Reasoning setting not verified for {profile.model}")
        if "`reasoning.effort` supports" in text:
            paragraph = text.split("`reasoning.effort` supports", 1)[1].split("\n\n", 1)[0]
            if f"`{profile.reasoning_effort}`" not in paragraph:
                raise ValueError(f"Unsupported reasoning effort for {profile.model}")
    if profile.purpose == "chat" and not re.search(
        r"\| Chat Completions \|[^\n]+\| Supported \|", text
    ):
        raise ValueError(f"Chat Completions support not verified for {profile.model}")
    return {
        "input_per_million": str(input_price),
        "output_per_million": str(output_price),
        "structured_output": profile.structured_output,
        "reasoning_effort": profile.reasoning_effort,
        "tools_note": "OpenAI tool calling depends on API family and reasoning effort; engine structured agents do not send tools",
    }


def validate_router_model(entry: dict[str, Any], profile: ModelProfile) -> None:
    pricing = entry.get("pricing", {})
    for field, expected in (
        ("prompt", profile.input_per_million),
        ("completion", profile.output_per_million),
    ):
        if field not in pricing or Decimal(str(pricing[field])) * 1_000_000 != Decimal(
            str(expected)
        ):
            raise ValueError(
                f"Standard pricing differs for {profile.model}; no substitution performed"
            )
    supported = set(entry.get("supported_parameters", []))
    required: set[str] = {profile.token_limit_parameter or "max_tokens"}
    if profile.structured_output:
        required.update({"response_format", "structured_outputs"})
    if profile.reasoning_effort:
        required.add("reasoning")
        if profile.reasoning_effort not in entry.get("reasoning", {}).get("supported_efforts", []):
            raise ValueError(f"Reasoning effort not verified for {profile.model}")
    if profile.temperature is not None:
        required.add("temperature")
    if profile.tools:
        required.add("tools")
    if not required <= supported:
        raise ValueError(
            f"Unsupported parameters for {profile.model}: {', '.join(sorted(required - supported))}"
        )


async def check_catalogues(config: Configuration) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "checked_at": datetime.now(UTC).isoformat(),
        "request_kind": "unpaid catalogue/documentation GET only",
        "models": {},
    }
    async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
        catalogues: dict[str, dict[str, Any]] = {}
        for provider in {p.provider for p in config.models.values()}:
            profile = next(p for p in config.models.values() if p.provider == provider)
            base = (
                "https://api.openai.com/v1"
                if provider == "openai"
                else "https://openrouter.ai/api/v1"
            )
            try:
                response = await client.get(
                    base + "/models",
                    headers={"Authorization": "Bearer " + profile.key().get_secret_value()},
                )
                if response.status_code != 200:
                    raise ValueError(f"{provider} catalogue returned HTTP {response.status_code}")
                catalogues[provider] = {m["id"]: m for m in response.json()["data"]}
            except httpx.HTTPError:
                raise ValueError(
                    f"{provider} catalogue unavailable; no substitution performed"
                ) from None
        documents: dict[str, str] = {}
        for name, profile in config.models.items():
            entry = catalogues[profile.provider].get(profile.model)
            if entry is None:
                raise ValueError(
                    f"Model unavailable: {profile.provider}/{profile.model}; no substitution performed"
                )
            if profile.provider == "openrouter":
                validate_router_model(entry, profile)
                snapshot["models"][name] = {
                    "model": profile.model,
                    "provider": profile.provider,
                    **{
                        key: entry.get(key)
                        for key in (
                            "pricing",
                            "supported_parameters",
                            "reasoning",
                            "canonical_slug",
                        )
                    },
                    "source": "https://openrouter.ai/api/v1/models",
                }
            else:
                url = f"https://developers.openai.com/api/docs/models/{profile.model}.md"
                if profile.model not in documents:
                    try:
                        response = await client.get(url)
                        response.raise_for_status()
                        documents[profile.model] = response.text
                    except httpx.HTTPError:
                        raise ValueError(
                            f"Cannot verify official model documentation: {profile.model}"
                        ) from None
                snapshot["models"][name] = {
                    "model": profile.model,
                    "provider": profile.provider,
                    "source": url,
                    **parse_openai_document(documents[profile.model], profile),
                }
    return snapshot
