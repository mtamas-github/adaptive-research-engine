"""Safe provider failure metadata: never persist SDK messages or response bodies."""

from __future__ import annotations

import re
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError
from pydantic import ValidationError

from research_engine.services.budgets import BudgetExhausted


class StructuredResponseError(ValueError):
    def __init__(self, category: str, finish_reason: str | None = None) -> None:
        super().__init__(category)
        self.category = category
        self.finish_reason = finish_reason


class SemanticValidationError(ValueError):
    """A rejected contract field, distinct from a provider/schema failure."""

    def __init__(self, message: str, field: str, actual: Any, expected: Any):
        self.validation_details = {"field": field, "actual": actual, "expected": expected}
        super().__init__(f"{message}; field={field}; actual={actual!r}; expected={expected!r}")


class OperationValidationError(ValueError):
    def __init__(
        self,
        message: str,
        usage: dict[str, Any],
        artifact: dict[str, str],
        *,
        stage: str | None = None,
        validation: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.usage_metadata = usage
        self.failure_diagnostics = {
            "category": "search_plan_validation"
            if usage.get("request", {}).get("schema_name") == "SearchPlan"
            else "source_reference_validation",
            "message": message,
            "stage": stage,
            "validation": validation,
            "output_artifact": artifact,
            "attempts": usage.get("attempts", []),
            "request": usage.get("request", {}),
            "error_type": "ValueError",
        }
        self.output_artifact = artifact


class ExecutionDeadlineError(TimeoutError):
    """The workflow deadline cannot cover another full-quality provider attempt."""


class ApplicationContextError(ValueError):
    """A local packing guard, before transport; never a provider rejection."""

    category = "application_context_limit"

    def __init__(self, message: str, actual_chars: int, maximum_chars: int):
        super().__init__(message)
        self.actual_chars = actual_chars
        self.maximum_chars = maximum_chars


def safe_request_id(value: Any) -> str | None:
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"req_[a-zA-Z0-9_-]{1,120}", value)
        else None
    )


def failure_details(exc: BaseException) -> dict[str, Any]:
    category = (
        "execution_limit"
        if isinstance(exc, ExecutionDeadlineError)
        else "application_context_limit"
        if isinstance(exc, ApplicationContextError)
        else "budget_limit"
        if isinstance(exc, BudgetExhausted)
        else "source_policy_configuration"
        if isinstance(exc, PermissionError)
        else "timeout"
        if isinstance(exc, (APITimeoutError, TimeoutError))
        else "connection"
        if isinstance(exc, APIConnectionError)
        else "http_error"
        if isinstance(exc, APIStatusError)
        else "structured_output_validation"
        if isinstance(exc, ValidationError)
        else exc.category
        if isinstance(exc, StructuredResponseError)
        else "provider_error"
    )
    chain: list[str] = []
    cause: BaseException | None = exc
    while cause is not None and len(chain) < 8:
        chain.append(type(cause).__name__)
        cause = cause.__cause__
    result: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "category": category,
        "exception_chain": chain,
    }
    if isinstance(
        exc, (BudgetExhausted, ExecutionDeadlineError, PermissionError, ApplicationContextError)
    ):
        result["message"] = str(exc)
    if isinstance(exc, ApplicationContextError):
        result.update(actual_chars=exc.actual_chars, maximum_chars=exc.maximum_chars)
    if isinstance(exc, APIStatusError):
        result["http_status"] = exc.status_code
        result["request_id"] = safe_request_id(exc.request_id)
    if isinstance(exc, ValidationError):
        result["validation"] = exc.errors(
            include_input=False, include_context=False, include_url=False
        )
        result["validation_error_count"] = exc.error_count()
        result["validation_error_types"] = sorted(
            {
                e["type"]
                for e in exc.errors(include_input=False, include_context=False, include_url=False)
            }
        )
    if isinstance(exc, StructuredResponseError):
        result["finish_reason"] = exc.finish_reason
    return result


def failure_message(role: str, attempts: list[dict[str, Any]], request: dict[str, Any]) -> str:
    last = attempts[-1] if attempts else {}
    category = last.get("category", "provider_error")
    explanation = {
        "timeout": "timed out before a complete response was received; provider billing is unknown when no usage receipt exists",
        "execution_limit": "could not dispatch another full attempt within the remaining workflow duration",
        "output_token_limit": "reached the completion-token limit (including reasoning); increase the role's output allowance",
        "structured_output_validation": "returned output that failed the required JSON schema",
        "refusal": "refused the structured request",
        "http_error": "returned an HTTP error; inspect the recorded status and request ID",
        "connection": "could not complete the provider connection",
    }.get(category, "failed before a valid structured result was recorded")
    dispatched = sum(bool(a.get("dispatched")) for a in attempts)
    return (
        f"Agent {role} ({request.get('profile', 'unknown')}, {request.get('model', 'unknown')}) "
        f"{explanation}. Cause: {last.get('error_type', 'unknown')}; "
        f"dispatched attempts: {dispatched}; timeout: {request.get('timeout_seconds', 'unknown')}s; "
        f"output allowance: {request.get('max_output_tokens', 'unknown')} tokens."
    )
