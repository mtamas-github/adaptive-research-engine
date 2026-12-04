"""Typed pipeline errors. None of these derive from ValueError (plan §3.1).

Rules:
- Only the single top-level run boundary may catch ``Exception``.
- ``except ValueError`` is not used in this package.
- Source denials and unsafe URLs are recorded outcomes, not exceptions.
"""

from __future__ import annotations


class EngineError(Exception):
    """Base class for every error the pipeline raises on purpose."""


class ConfigError(EngineError):
    """Invalid brief, limits or profiles. Raised before any dispatch."""


class ResourceLimit(EngineError):
    """Research must stop; the report is still written from the reserve."""


class BudgetLimit(ResourceLimit):
    """The next call does not fit the remaining research allowance."""


class TimeLimit(ResourceLimit):
    """The next call does not fit the remaining active time."""


class ProviderError(EngineError):
    """One physical model/search call failed. Raised by boundary adapters."""

    def __init__(self, message: str, *, retryable: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class ProviderUnavailable(EngineError):
    """Transport retries are exhausted; the affected stage degrades."""


class ModelOutputInvalid(EngineError):
    """The whole response stayed unusable after the permitted correction."""


class IntegrityViolation(EngineError):
    """Provenance, hash or permission breach. Fail closed for affected material."""
