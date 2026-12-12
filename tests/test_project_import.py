"""Project configuration and import: seeds enter as unverified hypotheses."""

from __future__ import annotations

import copy
import uuid

import pytest
from pydantic import ValidationError
from sqlalchemy import delete

from research_engine.db.models import Base, ResearchProject
from research_engine.project_config import Methodology, ProjectResearchConfig
from research_engine.services.documents import DocumentStore
from research_engine.services.importing import ProjectSpec, import_project
from research_engine.services.reporting import project_snapshot


def test_project_schema_rejects_unsafe_and_unknown_configuration():
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", methodology={"unknown": True})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", planning={"enabled": False})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", evidence_policy={"imported_status": "verified"})
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", documents=[{"path": "report.txt", "classification": "verified"}])
    with pytest.raises(ValidationError):
        ProjectSpec(name="bad", agent_instructions={"unknown": "ignore"})
    with pytest.raises(ValidationError):
        ProjectSpec(
            name="bad", objectives=[{"key": "x", "text": "One"}, {"key": "x", "text": "Two"}]
        )


@pytest.mark.integration
async def test_import_preserves_provisional_background_and_complete_decision_seed(
    database, settings, tmp_path
):
    path = tmp_path / "background.txt"
    path.write_text("A previous AI report estimates enormous demand. This remains unverified.")
    spec = tmp_path / "project.yaml"
    spec.write_text(f"""name: synthetic-import-{uuid.uuid4()}
objectives:
  - key: viability
    text: Evaluate viability
    acceptance_criteria:
      - key: demand
        text: Independently validate demand
methodology:
  instructions: Prefer original publications
planning:
  approve_initial_plan: true
documents:
  - path: background.txt
    classification: estimate
    origin: previous_ai_report
decisions:
  - key: enter
    text: Should we enter this market?
    alternatives: [Enter, Wait]
    evaluation_criteria: [Evidence quality]
    required_evidence:
      - key: demand
        text: Independently supported demand
""")
    project = await import_project(database, spec, DocumentStore(settings.storage_dir))
    try:
        data = await project_snapshot(database, project.id)
        artifact = data["artifacts"][0]
        assert artifact["provenance"]["verified"] is False
        assert artifact["provenance"]["classification"] == "estimate"
        assert not data["claims"] and not data["evidence"]
        assert data["decisions"][0]["alternatives"] == ["Enter", "Wait"]
        assert data["decisions"][0]["details"]["required_evidence"][0]["key"] == "demand"
        assert data["objectives"][0]["acceptance_criteria"]
    finally:
        async with database.transaction() as session:
            for table in reversed(Base.metadata.sorted_tables):
                if "project_id" in table.c:
                    await session.execute(delete(table).where(table.c.project_id == project.id))
            await session.execute(delete(ResearchProject).where(ResearchProject.id == project.id))


def test_discovery_languages_are_explicit_and_do_not_modify_existing_methodology():
    original = {"methodology": {"instructions": "Use retained originals where sufficient."}}
    before = copy.deepcopy(original)
    pc = ProjectResearchConfig.model_validate(original)
    assert pc.methodology.required_search_languages == []
    assert original == before
    discovery = Methodology.model_validate({"required_search_languages": ["hu", "ro", "en"]})
    assert discovery.required_search_languages == ["hu", "ro", "en"]
    # A declared discovery obligation is retained in the serialised trusted policy.
    assert discovery.model_dump()["required_search_languages"] == ["hu", "ro", "en"]
