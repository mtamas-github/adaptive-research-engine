"""Load a research brief from YAML for the ``pipeline run`` command.

Example (see ``config/pipeline-brief.example.yaml``)::

    project_id: 7c0f…
    question: What agricultural financing is available, and on what terms?
    criteria:
      - {id: c1, text: Which programmes offer loans to farmers?}
    required_languages: [en, hu]
    jurisdiction: Hungary
    mode: full
    sources:
      use_acquisition_permissions: true
      permitted_hosts: []
      denied_hosts: []
    known_urls: []
    limits: {max_usd: 3, max_active_seconds: 1800}
    models: {planner: sol_high, extractor: luna_low, ...}
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import Field

from research_engine.config import Configuration, ModelProfile
from research_engine.config_base import StrictModel
from research_engine.pipeline.boundary import Role
from research_engine.pipeline.brief import Brief, Criterion, Limits, Mode, SourcePolicy
from research_engine.pipeline.errors import ConfigError
from research_engine.pipeline.policy import policy_from_config

DEFAULT_MODELS: dict[Role, str] = {
    "planner": "researcher",
    "extractor": "extractor",
    "verifier": "verifier",
    "assessor": "analyst",
    "writer": "synthesis",
}


class CriterionEntry(StrictModel):
    id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=4000)


class SourcesEntry(StrictModel):
    use_acquisition_permissions: bool = True
    permitted_hosts: list[str] = Field(default_factory=list)
    denied_hosts: list[str] = Field(default_factory=list)


class LimitsEntry(StrictModel):
    max_usd: Decimal
    max_active_seconds: float
    max_rounds: int = 4
    max_model_dispatches: int = 60
    max_searches: int = 24
    max_fetches: int = 48
    report_reserve_fraction: Decimal = Decimal("0.25")
    report_dispatches: int = 8
    queries_per_round: int = 6
    documents_per_round: int = 6


class BriefFile(StrictModel):
    project_id: uuid.UUID
    question: str = Field(min_length=1, max_length=4000)
    criteria: list[CriterionEntry] = Field(min_length=1, max_length=40)
    required_languages: list[str] = Field(default_factory=list, max_length=10)
    jurisdiction: str | None = None
    mode: Mode = Mode.FULL
    sources: SourcesEntry = Field(default_factory=SourcesEntry)
    known_urls: list[str] = Field(default_factory=list, max_length=50)
    limits: LimitsEntry
    models: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class LoadedBrief:
    brief: Brief
    profiles: dict[Role, ModelProfile]
    profile_names: dict[Role, str]


def load_brief(path: Path, config: Configuration) -> LoadedBrief:
    entry = BriefFile.model_validate(yaml.safe_load(path.read_text()))
    denied = frozenset(h.lower() for h in entry.sources.denied_hosts)
    rules = (
        policy_from_config(config.acquisition, denied).rules
        if entry.sources.use_acquisition_permissions
        else ()
    )
    policy = SourcePolicy(
        permitted_hosts=frozenset(h.lower() for h in entry.sources.permitted_hosts),
        denied_hosts=denied,
        rules=rules,
    )
    brief = Brief(
        project_id=entry.project_id,
        question=entry.question,
        criteria=tuple(Criterion(c.id, c.text) for c in entry.criteria),
        required_languages=tuple(entry.required_languages),
        jurisdiction=entry.jurisdiction,
        source_policy=policy,
        limits=Limits(**entry.limits.model_dump()),
        mode=entry.mode,
        known_urls=tuple(entry.known_urls),
    )
    unknown = set(entry.models) - set(DEFAULT_MODELS)
    if unknown:
        raise ConfigError(f"Unknown roles in models: {sorted(unknown)}")
    names: dict[Role, str] = {}
    for role, agent in DEFAULT_MODELS.items():
        name = entry.models.get(role) or config.agents.get(agent, "")
        if name not in config.models:
            raise ConfigError(f"No configured model profile for the {role} role")
        names[role] = name
    return LoadedBrief(brief, {role: config.models[n] for role, n in names.items()}, names)
