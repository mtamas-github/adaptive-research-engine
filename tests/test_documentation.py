from __future__ import annotations

import copy
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from jinja2.exceptions import SecurityError
from pydantic import ValidationError

from research_engine.documentation_config import DocumentationConfig, DocumentType
from research_engine.services.documentation import resolve_policy
from research_engine.services.documentation_rendering import (
    build_document_context,
    digest,
    render_document,
    template_text,
)
from research_engine.services.documents import DocumentStore
from research_engine.services.reporting import EXPORTS


def fixture_snapshot():
    ids = {
        key: str(uuid.uuid4())
        for key in (
            "project",
            "task",
            "domain",
            "claim",
            "finding",
            "evidence",
            "source",
            "question",
        )
    }
    data = {key: [] for key in EXPORTS}
    data["project"] = {
        "id": ids["project"],
        "name": "Synthetic system",
        "description": "Infrastructure fixture",
    }
    data["tasks"] = [
        {
            "id": ids["task"],
            "text": "Inspect mode A",
            "status": "completed",
            "question_id": ids["question"],
            "decision_id": None,
            "objective_id": None,
            "parent_id": None,
            "reason": "test",
            "completion_criteria": "Original passage",
        }
    ]
    data["domains"] = [{"id": ids["domain"], "name": "Capabilities"}]
    data["task_domains"] = [
        {"id": str(uuid.uuid4()), "task_id": ids["task"], "domain_id": ids["domain"]}
    ]
    data["claims"] = [
        {
            "id": ids["claim"],
            "task_id": ids["task"],
            "text": "Mode A is supported",
            "kind": "direct",
            "status": "supported",
            "confidence_rationale": "Exact original and scope checked",
        }
    ]
    data["findings"] = [
        {
            "id": ids["finding"],
            "task_id": ids["task"],
            "claim_id": ids["claim"],
            "text": "Mode A is supported",
            "status": "supported",
        }
    ]
    data["evidence"] = [
        {
            "id": ids["evidence"],
            "claim_id": ids["claim"],
            "source_id": ids["source"],
            "document_id": None,
            "excerpt": "Mode A is supported",
            "locator": "Paragraph 1",
            "stance": "supporting",
            "verification_status": "verified",
            "provenance": {"source_content_hash": "original-hash"},
        }
    ]
    data["sources"] = [
        {
            "id": ids["source"],
            "canonical_url": "https://example.com/original",
            "title": "Original test",
            "publisher": "Fixture",
            "published_at": "2026-01-01",
            "jurisdiction": None,
            "retrieval_status": "retrieved",
            "content_hash": "newer-source-hash",
        }
    ]
    return data, ids


def sections(context):
    return {section["name"]: section["entries"] for section in context["sections"]}


def test_three_document_levels_and_strategic_milestone_gate():
    policy = DocumentationConfig()
    assert {t.level for t in policy.document_types.values()} == {
        "investigation",
        "domain",
        "strategic",
    }
    assert "task_completed" not in policy.document_types["strategic_review"].triggers
    with pytest.raises(ValidationError, match="milestone"):
        DocumentType(level="strategic", triggers=["task_completed"])


def test_invalid_template_policy_rejected():
    with pytest.raises(ValidationError, match="Unknown document template"):
        DocumentationConfig(
            document_types={
                "custom": DocumentType(
                    level="domain", template="missing", triggers=["wave_completed"]
                )
            }
        )


def test_project_policy_overrides_merge_without_mutating_defaults():
    defaults = DocumentationConfig()
    resolved = resolve_policy(
        defaults,
        {
            "documentation": {
                "document_types": {"domain_review": {"enabled": False}},
                "strategic_wave_interval": 3,
            }
        },
    )
    assert not resolved.document_types["domain_review"].enabled
    assert defaults.document_types["domain_review"].enabled
    assert resolved.strategic_wave_interval == 3


@pytest.mark.parametrize(
    "change", ["inference", "unsupported", "missing_evidence", "opposed", "different_finding_text"]
)
def test_verified_fact_requires_persisted_direct_support(change):
    data, ids = fixture_snapshot()
    if change == "inference":
        data["claims"][0]["kind"] = "inference"
    elif change == "unsupported":
        data["claims"][0]["status"] = "unsupported"
    elif change == "missing_evidence":
        data["evidence"] = []
    elif change == "different_finding_text":
        data["findings"][0]["text"] = "A broader unsupported conclusion"
    else:
        opposing = {**data["evidence"][0], "id": str(uuid.uuid4()), "stance": "opposing"}
        data["evidence"].append(opposing)
    context, _ = build_document_context(
        data, DocumentationConfig().document_types["investigation_report"], ids["task"]
    )
    assert not sections(context)["verified_facts"]


def test_custom_template_cannot_drop_canonical_status_and_citations():
    data, ids = fixture_snapshot()
    definition = DocumentationConfig().document_types["investigation_report"]
    context, _ = build_document_context(data, definition, ids["task"])
    _, markdown = render_document(context, definition, "# Custom presentation\n")
    assert "Verified facts (automated source assessment)" in markdown
    assert f"#evidence-{ids['evidence']}" in markdown
    assert "original-hash" in markdown and "newer-source-hash" not in markdown
    assert "Paragraph 1" in markdown


def test_untrusted_record_text_is_not_a_template_or_html():
    data, ids = fixture_snapshot()
    text = "<script>bad()</script> {{ 7 * 7 }}"
    data["findings"][0]["text"] = data["claims"][0]["text"] = text
    definition = DocumentationConfig().document_types["investigation_report"]
    context, _ = build_document_context(data, definition, ids["task"])
    _, markdown = render_document(context, definition, template_text({}, "standard"))
    assert "<script>" not in markdown
    assert (
        next(s for s in context["sections"] if s["name"] == "verified_facts")["entries"][0][
            "raw_text"
        ]
        == text
    )
    assert "&lt;script&gt;" in markdown
    with pytest.raises(SecurityError):
        render_document(context, definition, "{{ scope.__class__.__mro__ }}")


def test_approved_status_without_human_resolution_is_not_human_approval():
    data, ids = fixture_snapshot()
    data["decisions"] = [
        {
            "id": "decision",
            "logical_key": "selection",
            "text": "Choose mode",
            "recommendation": "Use mode A",
            "status": "approved",
            "version": 1,
            "details": {},
            "provenance": {},
        }
    ]
    data["decision_evidence"] = [
        {
            "id": "link",
            "decision_id": "decision",
            "evidence_id": ids["evidence"],
            "stance": "supporting",
        }
    ]
    definition = DocumentationConfig().document_types["strategic_review"]
    context, _ = build_document_context(data, definition, None)
    assert not sections(context)["approved_decisions"]
    assert sections(context)["recommendations"][0]["status"] == "approval-unconfirmed"
    data["reviews"] = [
        {
            "id": "review",
            "status": "approved",
            "resolution": {"actor": "human"},
            "context": {"proposed_actions": [{"decision_id": "decision"}]},
        }
    ]
    context, dependencies = build_document_context(data, definition, None)
    assert sections(context)["approved_decisions"][0]["status"] == "human-approved"
    assert "human_review:review" in dependencies


def test_missing_evidence_reference_is_rejected():
    data, ids = fixture_snapshot()
    data["risks"] = [
        {
            "id": "risk",
            "text": "A risk",
            "status": "proposed",
            "details": {"evidence_ids": [str(uuid.uuid4())]},
            "provenance": {"task_id": ids["task"]},
        }
    ]
    with pytest.raises(ValueError, match="cross-project"):
        build_document_context(
            data, DocumentationConfig().document_types["domain_review"], ids["domain"]
        )


def test_section_specific_fingerprint_ignores_unrelated_findings():
    data, ids = fixture_snapshot()
    definition = DocumentType(level="domain", sections=["risks"], triggers=["wave_completed"])
    first = build_document_context(data, definition, ids["domain"])
    changed = copy.deepcopy(data)
    changed["findings"][0]["text"] = "New finding irrelevant to risk-only document"
    second = build_document_context(changed, definition, ids["domain"])
    assert digest(first) == digest(second)


def test_content_store_publishes_immutable_complete_files_atomically(tmp_path):
    store, project = DocumentStore(tmp_path), uuid.uuid4()
    payload = b"synthetic" * 100_000
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.put(project, payload), range(16)))
    assert len(set(results)) == 1
    digest_value, location = results[0]
    assert store.read(project, location, digest_value) == payload
    assert not list(Path(location).parent.glob(".pending-*"))


def test_citations_preserve_original_source_metadata_when_source_changes():
    data, ids = fixture_snapshot()
    data["evidence"][0]["provenance"]["source_snapshot"] = {
        "title": "Original edition",
        "publisher": "Original publisher",
        "published_at": "2025-01-01",
        "retrieved_at": "2026-01-01T00:00:00+00:00",
    }
    original_context = build_document_context(
        data, DocumentationConfig().document_types["domain_review"], ids["domain"]
    )
    data["sources"][0]["title"] = "Changed edition"
    context, _ = build_document_context(
        data, DocumentationConfig().document_types["domain_review"], ids["domain"]
    )
    assert context["citations"][0]["title"] == "Original edition"
    assert context["citations"][0]["published_at"] == "2025-01-01"
    assert context["citations"][0]["content_hash"] == "original-hash"
    assert digest(original_context) == digest(
        build_document_context(
            data, DocumentationConfig().document_types["domain_review"], ids["domain"]
        )
    )
