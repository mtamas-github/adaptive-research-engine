"""Metadata-only LangChain callbacks; upstream pricing estimates are not actual charges."""

from __future__ import annotations

from collections.abc import Callable
from threading import RLock
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from research_engine.config import ModelProfile
from research_engine.providers.usage import usage_receipt, usage_summary


class ModelDispatchBlocked(ValueError):
    """A bounded writer refused another call before the provider transport."""


class WorkerAccounting(BaseCallbackHandler):
    raise_error = True

    def __init__(
        self,
        profiles: dict[str, ModelProfile],
        checkpoint: Callable[[dict[str, Any]], None] | None = None,
        budget_usd: float | None = None,
        max_calls: int | None = None,
    ) -> None:
        self.lock = RLock()
        self.profiles = {p.model: p for p in profiles.values()}
        self.receipts: list[dict[str, Any]] = []
        self.unpriced_calls = 0
        self.checkpoint = checkpoint
        self.active_calls = 0
        self.active_operations: dict[str, Any] = {}
        self.budget_usd = budget_usd
        self.max_calls = max_calls
        self.started_calls = 0
        self.inflight_exposure: dict[str, float] = {}
        self.unknown_exposure = 0.0
        self.budget_exhausted = False

    def reserve_call(self, content: Any, kwargs: dict[str, Any]) -> None:
        if self.max_calls is not None and self.started_calls >= self.max_calls:
            raise ModelDispatchBlocked("Writer call limit reached before provider dispatch")
        self.started_calls += 1
        if self.budget_usd is None:
            return
        invocation = kwargs.get("invocation_params", {})
        model = (
            invocation.get("model_name")
            or invocation.get("model")
            or kwargs.get("metadata", {}).get("ls_model_name")
        )
        profiles = (
            [self.profiles[model]] if model in self.profiles else list(self.profiles.values())
        )
        worst = max(
            (
                (
                    (len(str(content).encode()) + 8192) * p.input_per_million
                    + p.max_output_tokens * p.output_per_million
                )
                / 1_000_000
            )
            * (p.retries + 1)
            for p in profiles
        )
        spent = float(usage_summary(self.receipts)["accounted_cost"])
        if (
            spent + self.unknown_exposure + sum(self.inflight_exposure.values()) + worst
            > self.budget_usd
        ):
            self.budget_exhausted = True
            self.updated()
            raise ValueError(
                "Worker model budget exhausted before provider dispatch; preserve partial research"
            )
        self.inflight_exposure[str(kwargs.get("run_id"))] = worst

    def updated(self) -> None:
        if self.checkpoint:
            self.checkpoint(self.summary())

    def on_llm_start(self, serialized: dict[str, Any], prompts: list[str], **kwargs: Any) -> None:
        with self.lock:
            if kwargs.get("run_id") and str(kwargs["run_id"]) in self.active_operations:
                return
            self.reserve_call(prompts, kwargs)
            self.active_calls += 1
            self.active_operations[str(kwargs.get("run_id"))] = {
                "model": serialized.get("name") or serialized.get("id"),
                "state": "awaiting_provider",
            }
            self.updated()

    def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[Any], **kwargs: Any
    ) -> None:
        with self.lock:
            if kwargs.get("run_id") and str(kwargs["run_id"]) in self.active_operations:
                return
            self.reserve_call(messages, kwargs)
            self.active_calls += 1
            self.active_operations[str(kwargs.get("run_id"))] = {
                "model": serialized.get("name") or serialized.get("id"),
                "state": "awaiting_provider",
            }
            self.updated()

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        with self.lock:
            self.inflight_exposure.pop(str(kwargs.get("run_id")), None)
            self.active_operations.pop(str(kwargs.get("run_id")), None)
            self.active_calls = max(0, self.active_calls - 1)
            # Record a model invocation once, not once per candidate generation.
            output = response.llm_output or {}
            generation = (
                response.generations[0][0]
                if response.generations and response.generations[0]
                else None
            )
            message = getattr(generation, "message", None)
            metadata = getattr(message, "response_metadata", {}) or {}
            usage = (
                getattr(message, "usage_metadata", None)
                or output.get("token_usage")
                or metadata.get("token_usage")
                or {}
            )
            model = str(
                metadata.get("model_name")
                or metadata.get("model")
                or output.get("model_name")
                or ""
            )
            profile = self.profiles.get(model)
            if profile is None:
                profile = next(
                    (p for name, p in self.profiles.items() if model.startswith(name + "-")), None
                )
            if profile is None or not usage:
                self.unpriced_calls += 1
                self.updated()
                return
            if (metadata.get("token_usage") or {}).get("cost") is not None and "cost" not in usage:
                usage = {**usage, "cost": metadata["token_usage"]["cost"]}
            usage = {
                **usage,
                "generation_id": metadata.get("id")
                or (
                    getattr(message, "id", None)
                    if str(getattr(message, "id", "")).startswith(("gen-", "chatcmpl-", "resp_"))
                    else None
                ),
                "request_id": metadata.get("request_id"),
                "local_callback_id": str(kwargs.get("run_id")) if kwargs.get("run_id") else None,
                "finish_reason": metadata.get("finish_reason")
                or (getattr(generation, "generation_info", {}) or {}).get("finish_reason"),
            }
            self.receipts.append(usage_receipt(usage, profile))
            self.updated()

    def on_llm_error(self, error: BaseException, **kwargs: Any) -> None:
        with self.lock:
            if isinstance(error, ModelDispatchBlocked):
                return
            self.unpriced_calls += 1
            self.unknown_exposure += self.inflight_exposure.pop(str(kwargs.get("run_id")), 0)
            self.active_operations.pop(str(kwargs.get("run_id")), None)
            self.active_calls = max(0, self.active_calls - 1)
            self.updated()

    def summary(self) -> dict[str, Any]:
        return {
            **usage_summary(self.receipts),
            "unpriced_calls": self.unpriced_calls,
            "in_flight_calls": self.active_calls,
            "in_flight_operations": self.active_operations,
            "in_flight_model_exposure": sum(self.inflight_exposure.values()),
            "unknown_model_exposure": self.unknown_exposure,
            "model_budget_exhausted": self.budget_exhausted,
            "model_calls": self.started_calls,
            "usage_complete": self.unpriced_calls == 0
            and self.active_calls == 0
            and bool(self.receipts),
        }
