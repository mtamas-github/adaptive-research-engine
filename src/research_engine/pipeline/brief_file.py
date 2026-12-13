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
      permissions_file: projects/<name>/inputs/project.yaml   # optional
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
from typing import Literal

import yaml
from pydantic import Field, TypeAdapter, ValidationError

from research_engine.acquisition_config import SourcePermission
from research_engine.config import Configuration, ModelProfile
from research_engine.config_base import StrictModel
from research_engine.pipeline.boundary import Role
from research_engine.pipeline.brief import (
    Adoption,
    Brief,
    ChildCriterion,
    ChildSpec,
    Criterion,
    Limits,
    Mode,
    ParentRef,
    Programme,
    SourcePolicy,
)
from research_engine.pipeline.corpus import criterion_key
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
    # Follow-ups: ids of the parent brief's criteria this criterion builds on.
    parents: list[str] = Field(default_factory=list, max_length=20)


class ParentEntry(StrictModel):
    """The investigation a follow-up builds on. ``run_id`` is the stable identity;
    the parent brief file supplies its criterion texts, and its fingerprint must match
    the fingerprint recorded with that run."""

    run_id: uuid.UUID
    brief_file: str = Field(min_length=1)


class ChildCriterionEntry(StrictModel):
    id: str = Field(min_length=1, max_length=40)
    text: str = Field(min_length=1, max_length=4000)
    contributes_to: list[str] = Field(default_factory=list, max_length=20)


class ChildEntry(StrictModel):
    key: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=4000)
    criteria: list[ChildCriterionEntry] = Field(min_length=1, max_length=4)
    takes_over: list[str] = Field(default_factory=list, max_length=20)
    max_usd: Decimal | None = None
    max_rounds: int | None = Field(default=None, ge=1)


class AdoptEntry(StrictModel):
    """A finished historical run, recorded (never rewritten) as part of the programme."""

    run_id: uuid.UUID
    brief_file: str = Field(min_length=1)
    role: Literal["programme", "child"] = Field(alias="as")


class ProgrammeEntry(StrictModel):
    children: list[ChildEntry] = Field(default_factory=list, max_length=12)
    adopt: list[AdoptEntry] = Field(default_factory=list, max_length=12)
    decomposition: Literal["off", "propose"] = "off"
    max_proposals: int = Field(default=0, ge=0, le=4)


class SourcesEntry(StrictModel):
    use_acquisition_permissions: bool = True
    # Explicit opt-in: the permissions' reviewed ``*`` rule applies to hosts no rule names.
    open_web_default: bool = False
    # A reviewed project file whose ``acquisition_permissions`` replace the configured ones.
    permissions_file: Path | None = None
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
    max_link_depth: int = 2  # links followed from a search hit or known URL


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
    parent: ParentEntry | None = None
    programme: ProgrammeEntry | None = None


@dataclass(frozen=True)
class LoadedBrief:
    brief: Brief
    profiles: dict[Role, ModelProfile]
    profile_names: dict[Role, str]


def _parent(
    entry: BriefFile, path: Path, config: Configuration
) -> tuple[ParentRef | None, dict[str, str]]:
    wanted = {p for c in entry.criteria for p in c.parents}
    if entry.parent is None:
        if wanted:
            raise ConfigError("Criterion parents need a parent investigation")
        return None, {}
    file = Path(entry.parent.brief_file).expanduser()
    if not file.is_absolute():
        file = path.parent / file
    parent = load_brief(file, config).brief
    if parent.project_id != entry.project_id:
        raise ConfigError("A follow-up must be in its parent investigation's project")
    keys = {c.criterion_id: criterion_key(c) for c in parent.criteria}
    unknown = wanted - set(keys)
    if unknown:
        raise ConfigError(f"Unknown parent criteria: {sorted(unknown)}")
    return ParentRef(entry.parent.run_id, parent.fingerprint()), keys


def load_brief(path: Path, config: Configuration) -> LoadedBrief:
    return brief_from_data(yaml.safe_load(path.read_text()), path, config)


def brief_from_data(data: object, path: Path, config: Configuration) -> LoadedBrief:
    """A brief from its YAML data; ``path`` anchors relative parent and adopted brief
    files (the dashboard stores frozen briefs as data)."""
    entry = BriefFile.model_validate(data)
    denied = frozenset(h.lower() for h in entry.sources.denied_hosts)
    acquisition = config.acquisition
    if entry.sources.permissions_file:
        acquisition = acquisition.model_copy(
            update={"permissions": load_permissions(entry.sources.permissions_file)}
        )
    if entry.sources.open_web_default and not entry.sources.use_acquisition_permissions:
        raise ConfigError("open_web_default needs use_acquisition_permissions")
    configured = (
        policy_from_config(acquisition, denied, entry.sources.open_web_default)
        if entry.sources.use_acquisition_permissions
        else SourcePolicy(permitted_hosts=frozenset(), denied_hosts=denied)
    )
    policy = SourcePolicy(
        permitted_hosts=frozenset(h.lower() for h in entry.sources.permitted_hosts),
        denied_hosts=configured.denied_hosts,
        rules=configured.rules,
        default=configured.default,
    )
    parent, parent_keys = _parent(entry, path, config)
    brief = Brief(
        project_id=entry.project_id,
        question=entry.question,
        criteria=tuple(
            Criterion(c.id, c.text, tuple(parent_keys[p] for p in c.parents))
            for c in entry.criteria
        ),
        parent=parent,
        required_languages=tuple(entry.required_languages),
        jurisdiction=entry.jurisdiction,
        source_policy=policy,
        limits=Limits(**entry.limits.model_dump()),
        mode=entry.mode,
        known_urls=tuple(entry.known_urls),
        programme=_programme(entry, path, config),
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


def _programme(entry: BriefFile, path: Path, config: Configuration) -> Programme | None:
    if entry.programme is None:
        return None
    adopted = []
    for item in entry.programme.adopt:
        file = Path(item.brief_file).expanduser()
        old = load_brief(file if file.is_absolute() else path.parent / file, config).brief
        if old.project_id != entry.project_id:
            raise ConfigError("An adopted run must be in the programme's project")
        adopted.append(
            Adoption(
                run_id=item.run_id,
                fingerprint=old.fingerprint(),
                role=item.role,
                question=old.question,
                criteria=old.criteria,
                jurisdiction=old.jurisdiction,
                languages=old.required_languages,
            )
        )
    return Programme(
        children=tuple(
            ChildSpec(
                key=c.key,
                question=c.question,
                criteria=tuple(
                    ChildCriterion(k.id, k.text, tuple(k.contributes_to)) for k in c.criteria
                ),
                takes_over=tuple(c.takes_over),
                max_usd=c.max_usd,
                max_rounds=c.max_rounds,
            )
            for c in entry.programme.children
        ),
        adopt=tuple(adopted),
        decomposition=entry.programme.decomposition,
        max_proposals=entry.programme.max_proposals,
    )


def load_permissions(path: Path) -> list[SourcePermission]:
    if not path.is_file():
        raise ConfigError(f"Permissions file not found: {path}")
    data = yaml.safe_load(path.read_text()) or {}
    try:
        return TypeAdapter(list[SourcePermission]).validate_python(
            data.get("acquisition_permissions", [])
        )
    except ValidationError as error:
        raise ConfigError(f"Invalid permissions in {path}: {error}") from error
