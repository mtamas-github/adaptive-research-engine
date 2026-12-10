"""External boundary ports. Tests fake these and nothing else (plan §3 rule 8).

Each port performs exactly one physical call. Ports raise ``ProviderError`` on
failure; retries, admission, receipts and validation belong to the caller.

Model request wire contract (what every stage sends as ``request``):

- ``request["refs"]``: ``{label: kind}`` for every request-local label supplied,
  kind in ``{"passage", "evidence", "evidence_set", "statement", "criterion", "document",
  "context"}``. Labels look like ``P1``/``E1``/``S1``.
- planner:   ``criteria`` [{id, text}], ``required_languages`` [str], ``jurisdiction``
- extractor: ``criteria`` [{id, text}], ``documents`` [{ref, url, title, title_basis,
             publisher, ...}], ``context`` [{ref, document, kind, origin, text}],
             ``passages`` [{ref, document, locator, context [C refs], text}]
- verifier:  ``documents``, ``context`` as above,
             ``links`` [{ref, claim, stance, document, locator, context, passage, set?}],
             ``sets`` [{ref S, claim, links [E refs]}] when a claim cites several
             passages of one document version
- assessor:  ``criteria`` [{id, text, omitted}], ``evidence`` [{ref, claim, stance,
             criterion_ids}]
- writer:    ``criteria`` [{id, text}], ``evidence`` [{ref, claim, stance, criterion_ids}],
             ``already_stated`` [str], ``part`` {number, of} when the evidence is split;
             consolidation: ``statements`` [{ref S, section, text, classification,
             qualifications}]
- any role, on correction: ``correction`` {attempt, rejected: [...], reason}

Responses are JSON text matching the schema passed in (see ``pipeline.schemas``).
``instructions`` is the role's prompt text. The pipeline owns prompts, so the
prompt is part of the call identity and of the admission bound.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel

Role = Literal["planner", "extractor", "verifier", "assessor", "writer"]


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None

    @property
    def usage_known(self) -> bool:
        return self.input_tokens is not None and self.output_tokens is not None


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str


@dataclass(frozen=True)
class SearchPage:
    hits: tuple[SearchHit, ...]
    credits: float | None


@dataclass(frozen=True)
class FetchedPage:
    requested_url: str
    final_url: str
    redirect_chain: tuple[str, ...]
    status: int
    content_type: str
    body: bytes = field(repr=False)
    blocked: str = ""  # why robots.txt refused a hop, when it did
    robots_requests: int = 0  # robots.txt files requested for this fetch


class ModelPort(Protocol):
    async def complete(
        self, role: Role, request: dict[str, Any], schema: type[BaseModel], *, instructions: str
    ) -> ModelReply: ...


class SearchPort(Protocol):
    async def search(
        self, query: str, *, language: str, jurisdiction: str | None
    ) -> SearchPage: ...


class FetchPort(Protocol):
    async def fetch(self, url: str) -> FetchedPage: ...
