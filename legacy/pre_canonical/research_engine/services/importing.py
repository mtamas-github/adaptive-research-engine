"""User-supplied seeds and documents enter as hypotheses, never verified knowledge."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, model_validator

from research_engine.config import StrictModel, merge_configuration
from research_engine.db.models import (
    Artifact,
    Assumption,
    Decision,
    ResearchObjective,
    ResearchProject,
)
from research_engine.db.session import Database
from research_engine.documentation_config import DocumentationConfig
from research_engine.project_config import (
    BackgroundDocument,
    DecisionSeed,
    ObjectiveSeed,
    ProjectResearchConfig,
)
from research_engine.services.documents import DocumentStore
from research_engine.services.domains import ensure_domain
from research_engine.services.tasks import TaskRepository


class TaskSeed(StrictModel):
    text: str = Field(min_length=1)
    domains: list[str] = Field(default_factory=list)


class ProjectSpec(ProjectResearchConfig):
    name: str = Field(min_length=1, max_length=250)
    description: str = ""
    objectives: list[str | ObjectiveSeed] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    tasks: list[str | TaskSeed] = Field(default_factory=list)
    documentation: dict[str, Any] = Field(default_factory=dict)
    hypotheses: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    strategic_preferences: list[str] = Field(default_factory=list)
    decisions: list[DecisionSeed] = Field(default_factory=list)
    documents: list[Path | BackgroundDocument] = Field(default_factory=list)

    @model_validator(mode="after")
    def references(self) -> ProjectSpec:
        objectives = [
            o.key if isinstance(o, ObjectiveSeed) else f"objective-{i}"
            for i, o in enumerate(self.objectives)
        ]
        decisions = [d.key for d in self.decisions]
        if len(objectives) != len(set(objectives)) or len(decisions) != len(set(decisions)):
            raise ValueError("Objective and decision keys must be unique")
        for d in self.required_deliverables:
            if set(d.objective_keys) - set(objectives) or set(d.decision_keys) - set(decisions):
                raise ValueError("Deliverable references unknown objective or decision")
        for decision in self.decisions:
            if set(decision.dependencies) - set(decisions) or decision.key in decision.dependencies:
                raise ValueError("Decision references unknown or self dependency")
        for item in [
            *[o for o in self.objectives if isinstance(o, ObjectiveSeed)],
            *self.decisions,
            *self.required_deliverables,
        ]:
            criteria = [c.key for c in item.acceptance_criteria]
            if isinstance(item, DecisionSeed):
                criteria += [c.key for c in item.required_evidence]
            if len(criteria) != len(set(criteria)):
                raise ValueError("Duplicate acceptance criterion keys")
        return self


async def import_project(
    database: Database, spec_file: Path, store: DocumentStore
) -> ResearchProject:
    spec = ProjectSpec.model_validate(yaml.safe_load(await asyncio.to_thread(spec_file.read_text)))
    DocumentationConfig.model_validate(
        merge_configuration(DocumentationConfig().model_dump(), spec.documentation)
    )
    research_config = ProjectResearchConfig.model_validate(
        {k: getattr(spec, k) for k in ProjectResearchConfig.model_fields}
    ).model_dump(mode="json")
    policy = DocumentationConfig.model_validate(
        merge_configuration(DocumentationConfig().model_dump(), spec.documentation)
    )
    if any(d.document_type not in policy.document_types for d in spec.required_deliverables):
        raise ValueError("Required deliverable references unknown document type")
    async with database.transaction() as session:
        project = ResearchProject(
            name=spec.name,
            description=spec.description,
            status="active",
            settings={"document_ids": [], "documentation": spec.documentation},
        )
        session.add(project)
        await session.flush()
        for index, item in enumerate(spec.objectives):
            objective = (
                item
                if isinstance(item, ObjectiveSeed)
                else ObjectiveSeed(key=f"objective-{index}", text=item)
            )
            session.add(
                ResearchObjective(
                    project_id=project.id,
                    text=objective.text,
                    status="uninvestigated",
                    acceptance_criteria="; ".join(c.text for c in objective.acceptance_criteria),
                    provenance={
                        "key": objective.key,
                        "acceptance_criteria": [
                            c.model_dump() for c in objective.acceptance_criteria
                        ],
                        "classification": "founder_objective",
                    },
                )
            )
        for hypothesis, classification in (
            [(v, "hypothesis") for v in spec.hypotheses]
            + [(v, "assumption") for v in spec.assumptions]
            + [(v, "strategic_preference") for v in spec.strategic_preferences]
        ):
            session.add(
                Assumption(
                    project_id=project.id,
                    text=hypothesis,
                    status="unverified",
                    provenance={"origin": "project_import", "classification": classification},
                )
            )
        for decision in spec.decisions:
            session.add(
                Decision(
                    project_id=project.id,
                    logical_key=decision.key,
                    text=decision.text,
                    alternatives=decision.alternatives,
                    criteria=decision.evaluation_criteria,
                    recommendation="",
                    status="proposed",
                    details={"imported_as_hypothesis": True, **decision.model_dump(mode="json")},
                )
            )
        repo = TaskRepository(session, project.id)
        for name in spec.domains:
            await ensure_domain(session, project.id, name)
        for task in spec.tasks:
            if isinstance(task, str):
                await repo.add(task, reason="imported seed hypothesis")
            else:
                domain_ids = [
                    (await ensure_domain(session, project.id, name)).id for name in task.domains
                ]
                await repo.add(
                    task.text, reason="imported seed hypothesis", domain_ids=domain_ids or None
                )
        locations = []
        for document in spec.documents:
            background = (
                document
                if isinstance(document, BackgroundDocument)
                else BackgroundDocument(path=str(document))
            )
            file = (spec_file.parent / background.path).resolve(strict=True)
            if file.stat().st_size > 50_000_000:
                raise ValueError("Project document exceeds 50MB")
            digest, location = store.put(project.id, file.read_bytes())
            session.add(
                Artifact(
                    project_id=project.id,
                    kind="imported_unverified_document",
                    location=location,
                    content_hash=digest,
                    provenance={
                        "original_name": file.name,
                        "verified": False,
                        **background.model_dump(exclude={"path"}),
                    },
                )
            )
            locations.append(location)
        project.settings = {
            "document_ids": locations,
            "documentation": spec.documentation,
            "research_config": research_config,
            "spec_hash": hashlib.sha256(await asyncio.to_thread(spec_file.read_bytes)).hexdigest(),
        }
        await session.flush()
        await session.refresh(project)
        return project
