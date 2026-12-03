"""Exact live M2 output, plus reference-only negative variants; no provider calls."""

from __future__ import annotations

import copy
import json
import runpy
from pathlib import Path

import pytest

from research_engine.agents.answers import FactualSynthesisBatch
from research_engine.services import answers

FIXTURE = Path(__file__).parent / "fixtures" / "m2-synthesis-rejection"
bind_synthesis_references = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "legacy/synthesis_reference_binding.py")
)["bind_synthesis_references"]
FIRST_UNCITED_CLAIM = "db11d3bd-413a-45fb-990e-04a91c8e976b"


def recorded():
    request = json.loads((FIXTURE / "original-request.json").read_text())
    response = FactualSynthesisBatch.model_validate_json(
        (FIXTURE / "original-response.json").read_bytes()
    )
    return request["context"], response


def approved():
    return FactualSynthesisBatch.model_validate_json(
        (FIXTURE / "approved-candidate.json").read_bytes()
    )


def test_exact_live_response_binds_eight_refs_but_does_not_expand_missing_premise():
    context, original = recorded()
    before, input_before = original.model_dump(), copy.deepcopy(context)
    with pytest.raises(ValueError, match="Every synthesis premise needs its own source"):
        answers.validate_synthesis_batch(original, context)
    bound, changes = bind_synthesis_references(original, context)
    assert len(changes) == 8
    assert all(change["field"].endswith(".evidence_ids") for change in changes)
    assert original.model_dump() == before and context == input_before
    for old, new in zip(original.sections, bound.sections, strict=True):
        for previous, current in zip(old.statements, new.statements, strict=True):
            assert previous.claim_ids == current.claim_ids
            assert previous.text == current.text
            assert previous.qualifications == current.qualifications
            assert previous.classification == current.classification
    assert original.dispositions == bound.dispositions
    # The additional claim approved by the human is deliberately not inferred.
    definition = bound.sections[3].statements[1]
    assert "123f5cfd-e567-4550-affc-ff99d166f395" in definition.evidence_ids
    assert "b7877dda-c99f-4467-bc83-a10cb7c62025" not in definition.claim_ids
    with pytest.raises(ValueError, match="outside its premises"):
        answers.validate_synthesis_batch(bound, context)


def test_exact_human_approved_candidate_needs_no_automatic_repair():
    context, _ = recorded()
    candidate = approved()
    bound, changes = bind_synthesis_references(candidate, context)
    assert changes == [] and bound == candidate
    answers.validate_synthesis_batch(bound, context)
    assert len(bound.dispositions) == 39 and len(bound.gap_reconciliations) == 4


@pytest.mark.parametrize("invalid", ["ambiguous", "withheld", "unverified", "unknown_claim"])
def test_binding_rejects_ambiguous_or_inadmissible_relationships(invalid):
    context, original = recorded()
    row = next(row for row in context["claims"] if row["id"] == FIRST_UNCITED_CLAIM)
    if invalid == "ambiguous":
        alternative = copy.deepcopy(row["evidence"][0])
        alternative["id"] = "another-retained-support"
        row["evidence"].append(alternative)
    elif invalid == "withheld":
        row["evidence"][0].update(status="ineligible", permission_scope_hold=True)
    elif invalid == "unverified":
        row["evidence"][0]["status"] = "unsupported"
    else:
        original.sections[0].statements[0].claim_ids.append("unrelated-task-claim")
    before, context_before = original.model_dump(), copy.deepcopy(context)
    with pytest.raises(ValueError, match="ambiguous or unavailable|unknown synthesis premise"):
        bind_synthesis_references(original, context)
    assert original.model_dump() == before and context == context_before


def test_unique_verified_gap_reference_is_bound_without_changing_gap_or_criteria():
    context, _ = recorded()
    candidate = approved()
    missing = candidate.gap_reconciliations[0].evidence_ids.pop(0)
    original_note = candidate.gap_reconciliations[0].model_dump(exclude={"evidence_ids"})
    bound, changes = bind_synthesis_references(candidate, context)
    assert changes[0]["field"] == "gap_reconciliations[0].evidence_ids"
    assert changes[0]["added_evidence_id"] == missing
    assert bound.gap_reconciliations[0].model_dump(exclude={"evidence_ids"}) == original_note
    answers.validate_synthesis_batch(bound, context)


def test_unique_provisional_support_is_not_promoted_by_binding():
    context, _ = recorded()
    candidate = approved()
    provisional = candidate.sections[2].statements[4]
    assert provisional.classification == "provisional"
    missing = provisional.evidence_ids.pop(0)
    before = copy.deepcopy(context)
    bound, changes = bind_synthesis_references(candidate, context)
    assert changes[0]["added_evidence_id"] == missing
    assert bound.sections[2].statements[4].classification == "provisional"
    answers.validate_synthesis_batch(bound, context)
    candidate.sections[2].statements[4].classification = "verified_fact"
    with pytest.raises(ValueError, match="ambiguous or unavailable"):
        bind_synthesis_references(candidate, context)
    assert context == before
