"""Token and cost receipts. Completion totals already include billed reasoning tokens."""

from __future__ import annotations

import math
from typing import Any

from research_engine.config import ModelProfile


def usage_receipt(raw: dict[str, Any], profile: ModelProfile) -> dict[str, Any]:
    tokens_in = int(raw.get("prompt_tokens", raw.get("input_tokens", 0)) or 0)
    tokens_out = int(raw.get("completion_tokens", raw.get("output_tokens", 0)) or 0)
    detail = raw.get("completion_tokens_details") or raw.get("output_token_details") or {}
    reasoning = int(detail.get("reasoning_tokens", detail.get("reasoning", 0)) or 0)
    # Do not add reasoning a second time: providers include it in the output total.
    tokens_out = max(tokens_out, reasoning)
    input_details = raw.get("prompt_tokens_details") or raw.get("input_token_details") or {}
    cached = min(
        tokens_in,
        max(0, int(input_details.get("cached_tokens", input_details.get("cache_read", 0)) or 0)),
    )
    cached_rate = profile.cached_input_per_million
    actual = raw.get("cost")
    if actual is not None:
        actual = float(actual)
        if not math.isfinite(actual) or actual < 0:
            raise ValueError("Invalid provider-reported cost")
    return {
        "provider": profile.provider,
        "model": profile.model,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "reasoning_tokens": reasoning,
        "cached_input_tokens": cached,
        "cache_discount_known": cached == 0 or cached_rate is not None,
        "request_id": raw.get("request_id"),
        "generation_id": raw.get("generation_id"),
        "local_callback_id": raw.get("local_callback_id"),
        "configured_provider_project_id": profile.provider_project_id,
        "configured_provider_api_key_id": profile.provider_api_key_id,
        "estimated_cost": (
            (tokens_in - cached) * profile.input_per_million
            + cached * (cached_rate if cached_rate is not None else profile.input_per_million)
            + tokens_out * profile.output_per_million
        )
        / 1_000_000,
        "actual_cost": actual,
        "usage_available": bool(raw),
        "finish_reason": raw.get("finish_reason"),
    }


def unique_receipts(receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Never deduplicate distinct equal-cost calls by their token counts.
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    anonymous = []
    for receipt in receipts:
        identifier = (
            receipt.get("generation_id")
            or receipt.get("request_id")
            or receipt.get("local_callback_id")
        )
        if identifier:
            key = (str(receipt.get("provider", "")), str(identifier))
            previous = seen.get(key)
            if previous is None or (
                previous.get("actual_cost") is None and receipt.get("actual_cost") is not None
            ):
                seen[key] = receipt
        else:
            anonymous.append(receipt)
    return [*seen.values(), *anonymous]


def usage_summary(receipts: list[dict[str, Any]]) -> dict[str, Any]:
    receipts = unique_receipts(receipts)
    actual_complete = bool(receipts) and all(r.get("actual_cost") is not None for r in receipts)
    known = sum(float(r["actual_cost"]) for r in receipts if r.get("actual_cost") is not None)
    estimate = sum(float(r.get("estimated_cost", 0)) for r in receipts)
    expenditure = sum(
        float(r["actual_cost"] if r.get("actual_cost") is not None else r.get("estimated_cost", 0))
        for r in receipts
    )
    return {
        "input_tokens": sum(int(r.get("input_tokens", 0)) for r in receipts),
        "cached_input_tokens": sum(int(r.get("cached_input_tokens", 0)) for r in receipts),
        "output_tokens": sum(int(r.get("output_tokens", 0)) for r in receipts),
        "reasoning_tokens": sum(int(r.get("reasoning_tokens", 0)) for r in receipts),
        "estimated_cost": estimate,
        "actual_cost": known if actual_complete else None,
        "actual_known_cost": known,
        "accounted_cost": expenditure,
        "usage_complete": bool(receipts) and all(r.get("usage_available", False) for r in receipts),
        "usage_receipts": receipts,
    }
