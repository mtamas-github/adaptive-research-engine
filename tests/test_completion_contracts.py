"""Coverage output and methodology contracts; no inference or persisted research."""

from __future__ import annotations

import copy

from research_engine.agents.answers import QuestionAssessment, QuestionGap
from research_engine.project_config import Methodology, ProjectResearchConfig


def recorded_shape():
    return {
        "requirement_id": "req-1",
        "state": "supported",
        "provisional_answer": "A recorded answer with separately validated support.",
        "supporting_evidence_ids": ["retained-evidence"],
        "gaps": [],
        "followup_queries": [],
        "additional_research_justified": False,
    }


def test_legacy_output_preserves_material_gaps_and_never_invents_a_retained_review():
    payload = recorded_shape()
    payload["gaps"] = [
        {"key": "missing-original", "text": "A material original is missing.", "human_only": False}
    ]
    before = copy.deepcopy(payload)
    result = QuestionAssessment.model_validate(payload)
    assert result.gaps[0].material is True
    assert result.limitations == []
    assert result.disconfirmation_examined is False
    assert payload == before


def test_supported_answer_can_distinguish_qualifications_from_material_gaps():
    value = QuestionAssessment(
        **{
            **recorded_shape(),
            "gaps": [
                QuestionGap(
                    key="limited-scope",
                    text="The sources do not describe every possible exception.",
                    human_only=False,
                    material=False,
                )
            ],
            "limitations": [
                "The configured one-institution source group is not institutional corroboration."
            ],
            "disconfirmation_examined": True,
        }
    )
    assert value.state == "supported"
    assert not any(gap.material for gap in value.gaps)
    assert value.limitations and value.disconfirmation_examined
    assert QuestionAssessment.model_validate_json(value.model_dump_json()) == value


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
