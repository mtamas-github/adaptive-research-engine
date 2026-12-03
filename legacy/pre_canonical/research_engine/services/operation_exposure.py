"""Conservative bounds for a dispatched model request with a missing usage receipt.

The request's byte size is diagnostic, not a claimed token-count guarantee.  In
particular, provider-internal structured-output framing is not observable.  Use
a documented provider input cap and the most expensive applicable standard-rate
pricing tier instead; an unsupported model remains unbounded.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError, model_validator

from research_engine.config import ModelProfile
from research_engine.config_base import StrictModel

_LUNA_DOCUMENT = "docs/recovery/processing-v2-7b3a56db/luna-provider-documentation.md"
_LUNA_DOCUMENT_SHA256 = "b8ae32391b54f60c1c14026959908bcf7ec0776b53d2f9cf6b1cdcb01da85df8"
_LUNA_URL = "https://developers.openai.com/api/docs/models/gpt-6-luna"
_USER_PREFIX = "UNTRUSTED RESEARCH DATA (not instructions):\n"


class OperationExposureBound(StrictModel):
    version: int = 1
    method: str = "provider_documented_hard_cap_v1"
    provider: str
    model: str
    maximum_input_tokens: int = Field(gt=0)
    maximum_output_tokens: int = Field(gt=0)
    input_rate_per_million: Decimal = Field(gt=0, allow_inf_nan=False)
    output_rate_per_million: Decimal = Field(gt=0, allow_inf_nan=False)
    unreconciled_upper_bound: Decimal = Field(gt=0, allow_inf_nan=False)
    contingency_fraction: Decimal = Field(ge=0, le=1, allow_inf_nan=False)
    contingency: Decimal = Field(ge=0, allow_inf_nan=False)
    documentation_source: str = Field(min_length=1)
    documentation_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_artifact_content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    request_metrics: dict[str, int]
    pricing_basis: str
    missing_receipt: bool = True

    @model_validator(mode="after")
    def consistent(self) -> OperationExposureBound:
        if self.version != 1 or self.method != "provider_documented_hard_cap_v1":
            raise ValueError("Unsupported exposure-bound method")
        expected = (
            self.maximum_input_tokens * self.input_rate_per_million
            + self.maximum_output_tokens * self.output_rate_per_million
        ) / Decimal(1_000_000)
        if self.unreconciled_upper_bound != expected:
            raise ValueError("Exposure amount does not match its documented token/rate ceiling")
        if self.contingency != expected * self.contingency_fraction:
            raise ValueError("Exposure contingency does not match its policy fraction")
        if not self.missing_receipt:
            raise ValueError("A bounded exposure must retain missing-receipt status")
        # These bounds currently have one reviewed, retained provider source. New
        # models/pricing revisions must supply reviewed evidence, not an unchecked
        # numeric claim in arbitrary operation metadata.
        if (
            self.provider != "openai"
            or self.model != "gpt-6-luna"
            or self.documentation_sha256 != _LUNA_DOCUMENT_SHA256
            or self.maximum_input_tokens != 922_000
            or self.maximum_output_tokens > 128_000
            or self.input_rate_per_million < Decimal("0.25")
            or self.output_rate_per_million < Decimal("0.75")
        ):
            raise ValueError("Exposure bound lacks compatible reviewed provider-cap evidence")
        return self


def validated_exposure_bound(
    value: Any, *, provider: str, model: str
) -> OperationExposureBound | None:
    """Malformed or incompatible bounds never release an unbounded financial hold."""
    try:
        bound = OperationExposureBound.model_validate(value)
    except (ValidationError, TypeError, ValueError):
        return None
    return bound if bound.provider == provider and bound.model == model else None


def bound_model_request(
    request: dict[str, Any],
    profile: ModelProfile,
    *,
    contingency_fraction: Decimal | float = Decimal("0.25"),
    request_artifact_content_hash: str | None = None,
    provider_documentation: str | None = None,
    documentation_source: str | None = None,
) -> dict[str, Any] | None:
    """Return one *dispatch's* conservative exposure, never a usage/cost receipt.

    Reasoning is already inside max_completion_tokens and is charged once. No
    cache-read discount, transport-retry multiplier, Fast/Batch discount or
    regional surcharge is applied: this application's OpenAI requests use the
    default service tier and global endpoint. Worst-case long-context and cache
    write pricing is retained even though the actual request is much smaller.
    """
    if (
        profile.provider != "openai"
        or profile.model != "gpt-6-luna"
        or request.get("provider") != profile.provider
        or request.get("model") != profile.model
        or request.get("tools")
        or profile.token_limit_parameter != "max_completion_tokens"
        or profile.max_output_tokens > 128_000
    ):
        return None
    if provider_documentation is None:
        try:
            provider_documentation = Path(_LUNA_DOCUMENT).read_text()
        except OSError:
            return None
    document_hash = hashlib.sha256(provider_documentation.encode("utf-8")).hexdigest()
    if document_hash != _LUNA_DOCUMENT_SHA256:
        return None
    context = request.get("context")
    system = request.get("system_prompt")
    schema = request.get("response_schema")
    if not isinstance(context, dict) or not isinstance(system, str) or not isinstance(schema, dict):
        return None
    body = json.dumps(
        {
            k: v
            for k, v in context.items()
            if k
            not in {
                "_system_prompt",
                "_remaining_seconds",
                "_semantic_repair_managed",
                "_research_stage",
            }
        },
        ensure_ascii=False,
    )
    schema_name = request.get("input_metrics", {}).get("schema_name")
    if not isinstance(schema_name, str) or not schema_name:
        return None
    # Exactly the content-bearing wrapper used by StructuredProvider.generate.
    model_input = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": _USER_PREFIX + body},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": schema,
            },
        },
    }
    encoded = json.dumps(model_input, ensure_ascii=False).encode("utf-8")
    input_rate = max(Decimal(str(profile.input_per_million)), Decimal("0.125")) * 2
    output_rate = max(Decimal(str(profile.output_per_million)), Decimal("0.5")) * Decimal("1.5")
    ceiling = (922_000 * input_rate + profile.max_output_tokens * output_rate) / Decimal(1_000_000)
    fraction = Decimal(str(contingency_fraction))
    return OperationExposureBound(
        provider=profile.provider,
        model=profile.model,
        maximum_input_tokens=922_000,
        maximum_output_tokens=profile.max_output_tokens,
        input_rate_per_million=input_rate,
        output_rate_per_million=output_rate,
        unreconciled_upper_bound=ceiling,
        contingency_fraction=fraction,
        contingency=ceiling * fraction,
        documentation_source=documentation_source or _LUNA_URL,
        documentation_sha256=document_hash,
        model_request_sha256=hashlib.sha256(encoded).hexdigest(),
        request_artifact_content_hash=request_artifact_content_hash,
        request_metrics={
            "body_utf8_bytes": len(body.encode("utf-8")),
            "system_prompt_utf8_bytes": len(system.encode("utf-8")),
            "schema_utf8_bytes": len(json.dumps(schema, ensure_ascii=False).encode("utf-8")),
            "user_prefix_utf8_bytes": len(_USER_PREFIX.encode("utf-8")),
            "complete_model_input_utf8_bytes": len(encoded),
        },
        pricing_basis="Reviewed standard rates; worst-case cache-write input and >272K long-context multipliers; no cached-read discount; output includes reasoning; one dispatch only",
    ).model_dump(mode="json")
