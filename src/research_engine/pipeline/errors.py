"""Typed pipeline errors. None of these derive from ValueError (plan §5.5).

Rules:
- Only the single top-level run boundary may catch ``Exception``.
- ``except ValueError`` is not used in this package.
- Source denials and unsafe URLs are recorded outcomes, not exceptions.
"""

from __future__ import annotations


class EngineError(Exception):
    """Base class for every error the pipeline raises on purpose."""


class ConfigError(EngineError):
    """Invalid brief or limits, a mode/brief change on resume, or a request a stage
    failed to fit within the profile's context size. Raised before any dispatch."""


class RunRefused(ConfigError):
    """A new execution was refused: the project already has an unfinished one, named
    in the message. A person resumes or cancels it first; nothing is superseded."""


class ExecutionOwned(ConfigError):
    """Another driver owns this execution and its lease has not expired."""


class RunCancelled(EngineError):
    """The run was cancelled while its driver was still working. The driver stops at
    its next dispatch or save; nothing is recorded as its outcome."""


class OwnershipLost(RunCancelled):
    """This driver no longer owns the run: its lease expired, or another driver took
    the run over after it expired. It dispatches, saves and finishes nothing more."""


class ResourceLimit(EngineError):
    """Admission refused. Research stops; the report is still written from the reserve."""


class BudgetLimit(ResourceLimit):
    """The next dispatch does not fit the remaining USD allowance."""


class TimeLimit(ResourceLimit):
    """The next dispatch does not fit the remaining active time."""


class CountLimit(ResourceLimit):
    """A model-dispatch, search or fetch ceiling is reached."""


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
