"""Offline regressions: authorship, narrow attribution and pending-work focus.

Recorded document identifiers/frontmatter below diagnose provenance and rights;
synthetic verifier responses are test-only and never enter project knowledge.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace as N

import pytest
from sqlalchemy import select

from research_engine.acquisition_config import AcquisitionConfig, AcquisitionScope, SourcePermission
from research_engine.agents.acquisition_extraction_v2 import ExtractionChoices, VerificationChoices
from research_engine.config import Configuration, ModelProfile
from research_engine.db.models import AcquisitionDocument, Claim, Evidence, SourcePassage
from research_engine.services.acquisition_extraction_v2 import (
    ExtractionV2Mixin,
    ProcessingFocus,
    prioritize_passages,
    relevance_score,
)
from research_engine.services.acquisition_store import save_document
from research_engine.services.source_authority import (
    automatic_exclusion_can_recheck,
    document_authority,
    explicitly_attributed_statement,
    verification_target,
)
from research_engine.services.tasks import TaskRepository
from research_engine.workers.synthetic import SyntheticWorker
from research_engine.workflow.engine import Engine


def identity_fixture(
    text, *, title="Untitled - ESMA Registers", basis=None, domain="registers.esma.europa.eu"
):
    source = N(
        id=uuid.uuid4(),
        title=title,
        canonical_url=f"https://{domain}/publication/downloadFile",
        provenance={"authority": "primary"},
    )
    document = N(
        id=uuid.uuid4(),
        source_id=source.id,
        provenance={
            "origin": "external",
            "permission": {
                "authority": "primary",
                "processing": True,
                "access": True,
                "permission_basis": basis
                or (
                    "ESMA register-specific reuse notice; limited relevant public corporate permission records only"
                ),
            },
        },
    )
    passage = N(
        id=uuid.uuid4(),
        source_id=source.id,
        acquisition_document_id=document.id,
        text=text,
        start_offset=0,
        provenance={"origin": "external"},
    )
    return source, document, passage


@pytest.mark.parametrize("issuer", ["SIA Mintos Finance No. 20", "SIA Mintos Finance No. 10"])
def test_actual_retained_mintos_frontmatter_is_issuer_not_regulator_authorship(issuer):
    # Exact characteristic frontmatter from retained docs 6495458d/188c19e2.
    source, doc, passage = identity_fixture(
        f"Dated 25.03.2025 {issuer} (incorporated as a limited liability company "
        "and registered in the Republic of Latvia) EUR 50 000 000 Note Programme "
        "Under this Programme, the Issuer may from time-to-time issue Notes. "
        "This Base Prospectus has been approved as a base prospectus by the NCA. "
        "Such approval should not be considered as an endorsement of the Issuer."
    )
    assessment = document_authority(source, doc, [passage])
    assert assessment["document_authorship"] == "third_party_issuer_original"
    assert assessment["policy_scope_review_required"]
    assert "hosting" not in assessment["authorship_basis"][0]
    target, reason = verification_target(
        N(kind="reported_unverified", text="The prospectus states X."),
        assessment,
        doc.provenance["permission"],
    )
    assert target is None and "does not clear third-party rights" in reason


def test_actual_prodigy_restriction_is_found_without_expanding_literal_policy_markers():
    source, doc, passage = identity_fixture(
        "IMPORTANT NOTICE THIS OFFER IS AVAILABLE ONLY TO INVESTORS MEETING THE QUALIFICATIONS "
        "DESCRIBED IN THE ATTACHED BASE PROSPECTUS. THE OFFERED NOTES HAVE NOT BEEN APPROVED. "
        "THE BASE PROSPECTUS MAY NOT BE FORWARDED OR DISTRIBUTED TO ANY OTHER PERSON "
        "AND MAY NOT BE REPRODUCED IN ANY MANNER WHATSOEVER.",
        domain="www.asfromania.ro",
        basis="ASF-owned regulatory pages; exclude third-party attachments",
    )
    assessment = document_authority(source, doc, [passage])
    assert assessment["document_restriction_detected"]
    assert assessment["policy_scope_review_required"]
    assert doc.provenance["permission"]["processing"] is True  # Frozen policy is not rewritten.


def test_law_original_and_explicit_attribution_can_be_independently_checked_without_promoting_claim():
    source, doc, passage = identity_fixture(
        "Law no. 126 of 11 June 2018 regarding financial instruments. "
        "Romanian Parliament adopts the present law. Article 1 The present law applies...",
        title="Law no. 126 of 11 June 2018 regarding financial instruments1",
        domain="asfromania.ro",
        basis="ASF-owned regulatory pages; exclude third-party attachments",
    )
    assessment = document_authority(source, doc, [passage])
    claim = N(
        kind="reported_unverified",
        text="Law no. 126 applies, as described in Article 1, to the identified entities.",
    )
    target, _ = verification_target(claim, assessment, doc.provenance["permission"])
    assert target == "original_document_statement"
    assert claim.kind == "reported_unverified"
    assert assessment["independent_verification_required"]
    bare = N(
        kind="reported_unverified",
        text="The firm is authorised to provide every service in Hungary.",
    )
    assert verification_target(bare, assessment, doc.provenance["permission"])[0] is None
    assert explicitly_attributed_statement(
        "The passage defines a delegated agent as a natural or legal person."
    )


def test_primary_host_alone_does_not_establish_document_authorship_or_attribution():
    source, doc, passage = identity_fixture(
        "An unidentified document says something without an identified author."
    )
    assessment = document_authority(source, doc, [passage])
    assert assessment["document_authorship"] == "unresolved"
    assert (
        verification_target(
            N(kind="reported_unverified", text="The source reports a fact."),
            assessment,
            doc.provenance["permission"],
        )[0]
        is None
    )


def test_only_old_automatic_exclusion_reopens_not_a_completed_independent_negative():
    old = {
        "verification_processing": "completed",
        "verification": {
            "verified": False,
            "reason": "Nonempirical, imported or secondary source cannot establish independent original evidence",
        },
    }
    assert automatic_exclusion_can_recheck(old)
    assert not automatic_exclusion_can_recheck(
        {
            **old,
            "verification": {"verified": False, "passes": [{"supported": False}], "protocol": 2},
        }
    )
    assert not automatic_exclusion_can_recheck({**old, "verification": {"verified": True}})


def test_requirement_focus_preserves_all_pending_material_and_spreads_large_documents():
    rows, sources = [], {}
    for document_index in range(3):
        source_id, document_id = uuid.uuid4(), uuid.uuid4()
        sources[source_id] = N(title="Original", provenance={"authority": "primary"})
        for i in range(101):
            text = "Romanian accounting instructions and register navigation."
            if document_index == 2:
                text = "Hungarian provider authorisation and European crowdfunding investment services."
            rows.append(
                N(
                    id=uuid.uuid4(),
                    source_id=source_id,
                    acquisition_document_id=document_id,
                    text=text,
                    start_offset=i * 2400,
                )
            )
    ordered = prioritize_passages(
        rows,
        sources,
        {
            "hu": "Hungarian provider authorisation European crowdfunding",
            "ro": "Romanian accounting",
        },
        {"hu"},
    )
    assert len(ordered) == 303 and {p.id for p in ordered} == {p.id for p in rows}
    assert "Hungarian" in ordered[0].text
    assert len({p.acquisition_document_id for p in ordered[:3]}) == 3
    assert all(p.text for p in ordered)


async def test_production_verifier_rechecks_attribution_but_blocks_issuer_and_preserves_verdicts(
    database, project, settings
):
    """Real production persistence/verification path; all model verdicts simulated."""
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    engine.config.models["fixture"] = ModelProfile(
        provider="openai", model="synthetic-offline", api_key_env="NO_EXTERNAL_KEY"
    )
    engine.config.agents["verifier"] = "fixture"
    config = AcquisitionConfig(
        scope=AcquisitionScope(jurisdictions=["Hungary"]),
        permissions=[
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                permission_basis="Authored synthetic legal test original; exclude third-party attachments",
                authority="primary",
            )
        ],
    )
    official = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/law",
        "Law no. 1 — synthetic fixture",
        b"Law no. 1. Parliament adopts the present law. Article 1. This synthetic provision describes Hungary.",
        config,
    )
    original_fixture_policy = config.model_copy(deep=True)
    original_fixture_policy.permissions[
        0
    ].permission_basis = "Authored synthetic issuer test fixture"
    issuer = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/prospectus",
        "Synthetic issuer prospectus",
        b"Base Prospectus. The Issuer operates this Note Programme. The notes will be issued under this programme.",
        original_fixture_policy,
    )
    async with database.transaction() as session:
        # Reproduce a historically retained attachment whose host-level policy
        # was incorrectly applied. This changes only this isolated fake fixture.
        stored = await session.get(AcquisitionDocument, uuid.UUID(issuer.document_id))
        assert stored
        stored.provenance = {
            **stored.provenance,
            "permission": config.permissions[0].model_dump(mode="json"),
        }
        task, _ = await TaskRepository(session, project.id).add("Offline authorship fixture")
        passages = list(
            await session.scalars(
                select(SourcePassage).where(
                    SourcePassage.acquisition_document_id.in_(
                        [uuid.UUID(official.document_id), uuid.UUID(issuer.document_id)]
                    )
                )
            )
        )
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config, harness.requirements, harness.processed, harness.limit_gaps = (
        config,
        {"r": "Synthetic fixture requirement"},
        set(),
        [],
    )
    harness.inputs = {"brief": {"question": "Synthetic offline fixture only"}}
    for passage in passages:
        value = ExtractionChoices.model_validate(
            {
                "claims": [
                    {
                        "text": "The supplied text of Law no. 1 states a synthetic provision concerning Hungary."
                        if str(passage.acquisition_document_id) == official.document_id
                        else "The prospectus states a synthetic issuer claim.",
                        "kind": "reported_unverified",
                        "requirement_ids": ["r"],
                        "applicable_jurisdictions": ["Hungary"],
                        "legal_origin": None,
                        "time_period": None,
                        "units": None,
                        "denominator": None,
                        "references": [{"passage_id": str(passage.id), "stance": "supporting"}],
                    }
                ],
                "passages": [
                    {
                        "passage_id": str(passage.id),
                        "languages": ["en"],
                        "material": True,
                        "status": "complete",
                        "rationale": "Synthetic test",
                    }
                ],
                "overflow": False,
                "unresolved_questions": [],
            }
        )
        await harness._persist_choices_v2(value, {str(passage.id): passage})
    calls = []

    async def model(operation, role, schema, context, **kwargs):
        calls.append(context)
        result = VerificationChoices(
            verdicts=[
                {
                    "evidence_id": item["evidence_id"],
                    "supported": True,
                    "jurisdiction_matches": True,
                    "scope_matches": True,
                    "time_matches": True,
                    "original_source": True,
                    "rationale": "SIMULATED for synthetic fixture only",
                    "applicable_jurisdictions": ["Hungary"],
                }
                for item in context["evidence"]
            ]
        )
        kwargs["validate"](result)
        return result

    harness.model = model
    await harness.verify()
    assert len(calls) == engine.config.workflow.verification_passes
    assert all(
        e["verification_target"] == "original_document_statement"
        for call in calls
        for e in call["evidence"]
    )
    async with database.transaction() as session:
        claims = list(await session.scalars(select(Claim).where(Claim.task_id == task.id)))
        links = list(
            await session.scalars(
                select(Evidence).where(Evidence.claim_id.in_([c.id for c in claims]))
            )
        )
    verified = [e for e in links if e.verification_status == "verified"]
    rejected = [e for e in links if e.verification_status != "verified"]
    assert len(verified) == len(rejected) == 1
    assert verified[0].provenance["verification_target"] == "original_document_statement"
    assert verified[0].provenance["verification"]["independently_corroborated"] is False
    assert "outside the reviewed" in rejected[0].provenance["verification"]["reason"]
    assert all(c.kind == "reported_unverified" for c in claims)
    await harness.verify()
    assert (
        len(calls) == engine.config.workflow.verification_passes
    )  # Completed outcomes not repeated.


async def test_future_third_party_attachment_is_held_before_any_original_or_passage_retention(
    database, project, settings
):
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    config = AcquisitionConfig(
        permissions=[
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                authority="primary",
                permission_basis="Official regulatory originals only; exclude third-party attachments",
            )
        ]
    )
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/attachment",
        "Synthetic issuer prospectus",
        b"Base Prospectus. The Issuer operates the Note Programme. The notes will be issued.",
        config,
    )
    assert receipt.status == "inaccessible" and not receipt.passage_ids
    assert "outside the reviewed" in receipt.reason
    assert receipt.diagnostics["policy_scope_hold"]
    async with database.transaction() as session:
        document = await session.get(AcquisitionDocument, uuid.UUID(receipt.document_id))
        assert document and document.original_document_id is None
        assert document.provenance["policy_scope_hold"]
        assert document.provenance["permission"]["full_document"] is True


async def test_bounded_extraction_yields_for_coverage_without_losing_unprocessed_passages(
    database, project, settings
):
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    config = AcquisitionConfig(
        passage_chars=200,
        batch_chars=1000,
        permissions=[
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                authority="primary",
                permission_basis="Authored test original",
            )
        ],
    )
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/long-original",
        "Offline synthetic original",
        b"Authored offline fixture content. " * 40,
        config,
    )
    unrelated = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/unrelated",
        "Unrelated preserved fixture",
        b"Unrelated existing material. " * 20,
        config,
    )
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add(
            "Offline bounded extraction fixture"
        )
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config, harness.requirements, harness.processed, harness.limit_gaps = (
        config,
        {"r": "Synthetic fixture requirement"},
        set(),
        [],
    )
    harness.documents, harness.inputs = (
        {receipt.document_id: receipt, unrelated.document_id: unrelated},
        {"brief": {"question": "Synthetic fixture"}},
    )
    checkpoints, calls = [], []

    async def checkpoint(kind, value):
        checkpoints.append((kind, value))

    async def model(operation, role, schema, context, **kwargs):
        calls.append(context)
        result = ExtractionChoices(
            claims=[],
            passages=[
                {
                    "passage_id": p["passage_id"],
                    "languages": ["en"],
                    "material": False,
                    "status": "complete",
                    "rationale": "Synthetic offline fixture only",
                }
                for p in context["passages"]
            ],
            overflow=False,
            unresolved_questions=[],
        )
        kwargs["validate"](result)
        return result

    harness.checkpoint, harness.model = checkpoint, model

    async def no_implicit_verification(**kwargs):
        raise AssertionError("A selected extraction stage must not dispatch global verification")

    harness.verify = no_implicit_verification
    await harness.extract(
        max_batches=1,
        requirement_ids={"r"},
        source_document_ids={receipt.document_id},
        verification_max_groups=0,
        focus_text="New multilingual original fixture",
        focus_key="stable-question-gap",
    )
    assert len(calls) == 1
    assert 0 < len(harness.processed) < len(receipt.passage_ids)
    assert harness.extraction_focus["pending_available"] == len(receipt.passage_ids) - len(
        harness.processed
    )
    assert set(harness.extraction_focus["pending_passage_ids"]) | harness.processed == set(
        receipt.passage_ids
    )
    assert not harness.limit_gaps  # A planned yield is not a resource/coverage failure.
    assert harness.extraction_focus["unselected_pending"] == len(unrelated.passage_ids)
    assert harness.extraction_focus["focus_key"] == "stable-question-gap"
    first_ids = set(harness.processed)
    await harness.extract(
        max_batches=1,
        requirement_ids={"r"},
        source_document_ids={receipt.document_id},
        verification_max_groups=0,
    )
    assert len(calls) == 2 and first_ids < harness.processed
    assert all(p["passage_id"] not in first_ids for p in calls[-1]["passages"])
    assert not harness.processed.intersection(unrelated.passage_ids)


def test_processing_focus_is_generic_strict_and_does_not_reinterpret_empty_selection():
    focus = ProcessingFocus(requirement_ids=set(), claim_ids=set())
    focus.validate({"active": "Unresolved question"})
    assert not focus.matches_claim(N(id=uuid.uuid4(), provenance={"requirement_ids": ["active"]}))
    with pytest.raises(ValueError, match="unknown requirement"):
        ProcessingFocus(requirement_ids={"invented"}).validate({"active": "Question"})
    with pytest.raises(ValueError, match="invalid document"):
        ProcessingFocus(source_document_ids={"invented"}).validate({})
    assert relevance_score("Quantum photon phase measurement", "photon phase") > relevance_score(
        "Unrelated bookkeeping navigation", "photon phase"
    )
    assert relevance_score("rögzített engedély közvetítés", "engedély közvetítés") > 0


async def test_selective_verification_leaves_unselected_candidates_and_bounds_recursive_groups(
    database, project, settings
):
    """Synthetic corpus only: selection is not a promotion or a full candidate sweep."""
    engine = Engine(database, settings, Configuration(), SyntheticWorker(), None)
    engine.config.models["fixture"] = ModelProfile(
        provider="openai",
        model="synthetic-offline",
        api_key_env="NO_EXTERNAL_KEY",
        max_context_chars=6000,
    )
    engine.config.agents["verifier"] = "fixture"
    config = AcquisitionConfig(
        scope=AcquisitionScope(jurisdictions=["Hungary"]),
        permissions=[
            SourcePermission(
                domain="fixture.example.org",
                full_document=True,
                authority="primary",
                permission_basis="Authored synthetic legal fixture",
            )
        ],
    )
    receipt = await save_document(
        engine,
        project.id,
        "https://fixture.example.org/selective-law",
        "Law no. 1 — synthetic",
        b"Law no. 1. Parliament adopts the present law. Article 1 This is an authored synthetic fixture concerning photon measurement in Hungary.",
        config,
    )
    async with database.transaction() as session:
        task, _ = await TaskRepository(session, project.id).add("Offline selected verifier fixture")
        passage = await session.get(SourcePassage, uuid.UUID(receipt.passage_ids[0]))
    run = await engine.create_run(project.id, mode="synthetic")
    harness = ExtractionV2Mixin()
    harness.engine, harness.project_id, harness.run_id, harness.task_id = (
        engine,
        project.id,
        run.id,
        task.id,
    )
    harness.config, harness.requirements, harness.processed, harness.limit_gaps = (
        config,
        {"active": "Photon measurement", "other": "Other retained material"},
        set(),
        [],
    )
    harness.inputs = {"brief": {"question": "Synthetic fixture only"}}
    choices = []
    for i in range(15):
        choices.append(
            {
                "text": f"Synthetic photon measurement proposition {i}",
                "kind": "direct",
                "requirement_ids": ["active" if i < 12 else "other"],
                "applicable_jurisdictions": ["Hungary"],
                "legal_origin": None,
                "time_period": None,
                "units": None,
                "denominator": None,
                "references": [{"passage_id": str(passage.id), "stance": "supporting"}],
            }
        )
    value = ExtractionChoices(
        claims=choices,
        passages=[
            {
                "passage_id": str(passage.id),
                "languages": ["en"],
                "material": True,
                "status": "complete",
                "rationale": "Synthetic only",
            }
        ],
        overflow=False,
        unresolved_questions=[],
    )
    await harness._persist_choices_v2(value, {str(passage.id): passage})
    calls = []

    async def model(operation, role, schema, context, **kwargs):
        calls.append(context)
        result = VerificationChoices(
            verdicts=[
                {
                    "evidence_id": item["evidence_id"],
                    "supported": True,
                    "jurisdiction_matches": True,
                    "scope_matches": True,
                    "time_matches": True,
                    "original_source": True,
                    "rationale": "SIMULATED synthetic fixture verdict",
                    "applicable_jurisdictions": ["Hungary"],
                }
                for item in context["evidence"]
            ]
        )
        kwargs["validate"](result)
        return result

    harness.model = model
    result = await harness.verify(
        max_groups=1,
        requirement_ids={"active"},
        focus_text="photon measurement",
        focus_key="stable-gap",
    )
    assert result["groups_processed"] == 1
    assert 0 < result["completed_selected_links"] < 12
    assert result["remaining_selected_links"] == 12 - result["completed_selected_links"]
    assert len(calls) == engine.config.workflow.verification_passes
    inspected = {e["evidence_id"] for call in calls for e in call["evidence"]}
    assert inspected
    async with database.transaction() as session:
        all_claims = list(await session.scalars(select(Claim).where(Claim.task_id == task.id)))
        unrelated_ids = {c.id for c in all_claims if c.provenance["requirement_ids"] == ["other"]}
        untouched = list(
            await session.scalars(select(Evidence).where(Evidence.claim_id.in_(unrelated_ids)))
        )
        assert len(untouched) == 3
        assert all(e.provenance.get("verification_processing") == "unprocessed" for e in untouched)
    old_count = len(calls)
    second = await harness.verify(
        max_groups=1, requirement_ids={"active"}, focus_text="photon measurement"
    )
    assert second["groups_processed"] == 1
    new_inspected = {e["evidence_id"] for call in calls[old_count:] for e in call["evidence"]}
    assert new_inspected and not new_inspected.intersection(inspected)
    stopped = await harness.verify(max_groups=0, requirement_ids={"active"})
    assert (
        stopped["groups_processed"] == 0
        and len(calls) == old_count + engine.config.workflow.verification_passes
    )
