"""Metadata-only structured logging; raw prompts, reports and exceptions are excluded."""

from collections.abc import MutableMapping
from typing import Any

import structlog

ALLOWED = {
    "event",
    "level",
    "timestamp",
    "project_id",
    "run_id",
    "task_id",
    "agent",
    "provider",
    "model",
    "duration_seconds",
    "retry_count",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "actual_cost",
    "accounted_cost",
    "estimated_cost",
    "reported_cost",
    "error_type",
    "status",
    "attempt",
    "error_category",
    "timeout_seconds",
    "request_id",
    "operation_key",
}


def metadata_only(_: Any, __: str, event: MutableMapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key in ALLOWED}


def configure_logging() -> None:
    structlog.configure(
        processors=[
            metadata_only,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )
