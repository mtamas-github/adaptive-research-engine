"""The one generic way to call a model (plan §5.1). Replaces ``Engine.operation``.

``call`` is the whole contract:

1. Refuse a request larger than the profile's context size (a stage bug).
2. Return the stored result if a usable call with the same identity completed
   in any run of the project. No dispatch.
3. Otherwise dispatch. Every physical attempt is admitted by the ledger and
   persisted as ``started`` before it is sent, then settled once.
4. Retry only retryable provider errors, up to ``profile.retries``; then
   ``ProviderUnavailable``.
5. One correction when nothing in the reply is usable; then ``ModelOutputInvalid``.
   A reply with some accepted items is kept as it is.

No role branches, no context trimming, no ``except ValueError``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError

from research_engine.config import ModelProfile
from research_engine.pipeline.boundary import ModelPort, ModelReply, Role
from research_engine.pipeline.errors import (
    ConfigError,
    ModelOutputInvalid,
    ProviderError,
    ProviderUnavailable,
)
from research_engine.pipeline.ledger import Kind, Ledger, Purpose, model_bound, model_cost
from research_engine.pipeline.repository import (
    Dispatch,
    Receipt,
    Repository,
    RunState,
    dispatch_key,
)


@dataclass(frozen=True)
class Validation:
    """What a stage's validator accepted from a parsed reply."""

    accepted: int
    rejected: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.accepted > 0 or not self.rejected


@dataclass(frozen=True)
class CallResult[S: BaseModel]:
    value: S
    validation: Validation
    dispatches: int  # physical dispatches this call made; 0 when reused


type Validator[S: BaseModel] = Callable[[S], Validation]


def accept_all(_: BaseModel) -> Validation:
    return Validation(accepted=1)


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(value: Any) -> str:
    text = value if isinstance(value, str) else canonical(value)
    return hashlib.sha256(text.encode()).hexdigest()


class Caller:
    def __init__(
        self,
        model: ModelPort,
        profiles: Mapping[Role, ModelProfile],
        prompts: Mapping[Role, str],
        ledger: Ledger,
        repo: Repository,
        run: RunState,
        policy_hash: str,
    ) -> None:
        self.model, self.profiles, self.prompts = model, profiles, prompts
        self.ledger, self.repo, self.run, self.policy_hash = ledger, repo, run, policy_hash

    def identity(self, role: Role, request: Mapping[str, Any], schema: type[BaseModel]) -> str:
        """Project-scoped: the same question asked the same way is answered once."""
        profile = self.profiles[role]
        return digest(
            {
                "project": str(self.run.project_id),
                "role": role,
                "model": [
                    profile.provider,
                    profile.model,
                    profile.temperature,
                    profile.reasoning_effort,
                    profile.max_output_tokens,
                ],
                "prompt": digest(self.prompts[role]),
                "schema": digest(schema.model_json_schema()),
                "policy": self.policy_hash,
                "request": request,
            }
        )

    async def call[S: BaseModel](
        self,
        role: Role,
        request: Mapping[str, Any],
        schema: type[S],
        validate: Validator[S] = accept_all,
        *,
        purpose: Purpose = Purpose.RESEARCH,
    ) -> CallResult[S]:
        profile = self.profiles[role]
        if len(canonical(request)) > profile.max_context_chars:
            raise ConfigError(f"{role} request exceeds {profile.max_context_chars} characters")
        identity = self.identity(role, request, schema)
        stored = await self.repo.reusable(self.run.project_id, identity)
        if stored is not None:
            value, validation = _parse(stored, schema, validate)
            if value is not None and validation.usable:
                return CallResult(value, validation, dispatches=0)

        value, validation, dispatches = await self._send(
            role, dict(request), schema, identity, purpose, validate
        )
        if value is None or not validation.usable:
            corrected = {**request, "correction": _correction(validation)}
            value, validation, more = await self._send(
                role, corrected, schema, identity, purpose, validate
            )
            dispatches += more
            if value is None or not validation.usable:
                raise ModelOutputInvalid(f"{role} reply unusable after one correction")
        return CallResult(value, validation, dispatches)

    async def _send[S: BaseModel](
        self,
        role: Role,
        request: dict[str, Any],
        schema: type[S],
        identity: str,
        purpose: Purpose,
        validate: Validator[S],
    ) -> tuple[S | None, Validation, int]:
        """Physical attempts for one request: admitted, persisted, settled, parsed."""
        profile, instructions = self.profiles[role], self.prompts[role]
        size = len(instructions.encode()) + len(canonical(request).encode())
        bound = model_bound(profile, size + len(canonical(schema.model_json_schema()).encode()))
        failure: ProviderError | None = None
        for used in range(1, profile.retries + 2):
            self.ledger.admit(Kind.MODEL, bound, purpose)
            dispatch = Dispatch(
                key=dispatch_key(Kind.MODEL),
                kind=Kind.MODEL,
                agent=role,
                provider=profile.provider,
                bound=bound,
                identity=identity,
                model=profile.model,
                prompt_hash=digest(instructions),
            )
            await self.repo.begin(self.run, dispatch)
            try:
                reply = await self.model.complete(role, request, schema, instructions=instructions)
            except ProviderError as error:
                await self._settle_failure(dispatch, error)
                if not error.retryable:
                    raise ProviderUnavailable(f"{role}: {error}") from error
                failure = error
                continue
            value, validation = _parse(reply.text, schema, validate)
            await self._settle_reply(
                dispatch, profile, reply, value is not None and validation.usable, validation
            )
            return value, validation, used
        raise ProviderUnavailable(f"{role}: retries exhausted ({failure})") from failure

    async def _settle_failure(self, dispatch: Dispatch, error: ProviderError) -> None:
        # A 4xx was refused before any processing; anything else may have been billed.
        refused = error.status is not None and 400 <= error.status < 500
        cost = self.ledger.settle(dispatch.bound, Decimal(0) if refused else None)
        await self.repo.settle(
            self.run,
            dispatch,
            Receipt(
                status="failed",
                cost=cost,
                cost_known=refused,
                active_seconds=self.ledger.active_seconds,
                error=str(error),
                details={"status": error.status, "retryable": error.retryable},
            ),
        )

    async def _settle_reply(
        self,
        dispatch: Dispatch,
        profile: ModelProfile,
        reply: ModelReply,
        usable: bool,
        validation: Validation | None = None,
    ) -> None:
        known = reply.usage_known
        price = (
            model_cost(profile, reply.input_tokens or 0, reply.output_tokens or 0)
            if known
            else None
        )
        await self.repo.settle(
            self.run,
            dispatch,
            Receipt(
                status="completed",
                cost=self.ledger.settle(dispatch.bound, price),
                cost_known=known,
                active_seconds=self.ledger.active_seconds,
                text=reply.text,
                usable=usable,
                input_tokens=reply.input_tokens,
                output_tokens=reply.output_tokens,
                rejected=validation.rejected if validation else (),
            ),
        )


def _parse[S: BaseModel](
    text: str, schema: type[S], validate: Validator[S]
) -> tuple[S | None, Validation]:
    try:
        value = schema.model_validate_json(text)
    except ValidationError as error:
        return None, Validation(accepted=0, rejected=(f"schema: {error.error_count()} error(s)",))
    return value, validate(value)


def _correction(validation: Validation) -> dict[str, Any]:
    return {
        "attempt": 1,
        "rejected": list(validation.rejected),
        "reason": "Nothing in the previous reply was usable. Return only valid items.",
    }
