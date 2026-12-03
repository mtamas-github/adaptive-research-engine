"""Offline acceptance using actual accumulated M2 records, with labelled writer simulation.

The persisted records are fixtures only. No test writes an agricultural finding,
changes an evidence status, or calls a provider. Tests exercise the production
packing, validation, citation binding and rendering functions.
"""

from __future__ import annotations

import copy
import json
import uuid
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from research_engine.agents.answers import FactualSynthesisBatch, ResearchNarrative
from research_engine.config import Configuration
from research_engine.services import answers
from research_engine.services.budgets import BudgetExhausted

FIXTURE = Path(__file__).parent / "fixtures" / "m2-factual-synthesis"


def recorded_corpus():
    return json.loads((FIXTURE / "corpus.json").read_text())


def topic_expectations():
    return json.loads((FIXTURE / "material-topics.json").read_text())


def simulated_writer(context):
    """A declared ideal response, not a new research result or evidence verdict."""
    expected = topic_expectations()
    claims = context["claims"]
    available = {row["id"]: row for row in claims}
    by_evidence = {link["id"]: row["id"] for row in claims for link in row.get("evidence", [])}
    duplicate_ids = expected.get("duplicate_representatives", {})
    duplicate_claims = {
        by_evidence[eid]: by_evidence[representative]
        for eid, representative in duplicate_ids.items()
        if eid in by_evidence and representative in by_evidence
    }
    sections, dispositions = [], []
    represented = set()
    for topic in expected["topics"]:
        evidence_ids = [
            eid
            for eid in topic["evidence_ids"]
            if eid in by_evidence and by_evidence[eid] not in duplicate_claims
        ]
        if not evidence_ids:
            continue
        claim_ids = sorted({by_evidence[eid] for eid in evidence_ids})
        represented.update(claim_ids)
        sections.append(
            {
                "title": topic["title"],
                "requirement_ids": sorted(
                    {key for cid in claim_ids for key in available[cid]["requirement_ids"]}
                ),
                "statements": [
                    {
                        "text": "OFFLINE SIMULATED SYNTHESIS: " + topic["text"],
                        "claim_ids": claim_ids,
                        "evidence_ids": evidence_ids,
                        "classification": "verified_fact",
                        "qualifications": topic["qualifications"],
                    }
                ],
            }
        )
        dispositions.extend(
            {
                "claim_id": cid,
                "status": "merged" if len(claim_ids) > 1 else "included",
                "reason": "OFFLINE SIMULATION: consolidated under " + topic["key"],
            }
            for cid in claim_ids
        )
    for cid, row in available.items():
        if cid in represented:
            continue
        if cid in duplicate_claims and duplicate_claims[cid] in represented:
            dispositions.append(
                {
                    "claim_id": cid,
                    "status": "merged",
                    "reason": "Overlapping finding is represented by its retained, cited counterpart",
                    "represented_by_claim_ids": [duplicate_claims[cid]],
                }
            )
            continue
        peripheral = next(
            (
                expected["defensible_verified_exclusions"][e["id"]]
                for e in row.get("evidence", [])
                if e["id"] in expected["defensible_verified_exclusions"]
            ),
            None,
        )
        if peripheral:
            dispositions.append({"claim_id": cid, "status": "excluded", "reason": peripheral})
        else:
            # A genuine but unfinished provisional finding may remain provisional.
            sections.append(
                {
                    "title": "Provisional material awaiting independent support",
                    "requirement_ids": row["requirement_ids"],
                    "statements": [
                        {
                            "text": "OFFLINE SIMULATED PROVISIONAL: " + row["text"],
                            "claim_ids": [cid],
                            "evidence_ids": [e["id"] for e in row.get("evidence", [])],
                            "classification": "provisional",
                            "qualifications": [
                                "Not independently verified; not an established fact."
                            ],
                        }
                    ],
                }
            )
            dispositions.append(
                {
                    "claim_id": cid,
                    "status": "included",
                    "reason": "Explicit provisional status retained",
                }
            )
    reconciliations = []
    reconciliation_ids = [
        eid
        for eid in ("5c662684-e8c2-4d16-9765-adc6a83309bd", "3579c7db-877b-4349-8bfd-32187649208e")
        if eid in by_evidence
    ]
    for criterion in context.get("coverage_summary", {}).get("requirements", []):
        for gap in criterion.get("gaps", []):
            if reconciliation_ids and gap["key"].endswith("series-continuity"):
                reconciliations.append(
                    {
                        "requirement_id": criterion["requirement_id"],
                        "gap_key": gap["key"],
                        "status": "qualified_by_findings",
                        "text": "OFFLINE SIMULATED RECONCILIATION: publisher metadata asserts national/regional cross-year comparability and identifies coverage periods separately from the 2011 common-method collection. Revision policy and practice are unavailable, and complete uninterrupted availability of every table cell remains unestablished.",
                        "claim_ids": [by_evidence[eid] for eid in reconciliation_ids],
                        "evidence_ids": reconciliation_ids,
                    }
                )
    return FactualSynthesisBatch.model_validate(
        {
            "sections": sections,
            "dispositions": dispositions,
            "gap_reconciliations": reconciliations,
        }
    )


def m2_controller(monkeypatch):
    corpus = recorded_corpus()
    cfg = Configuration.model_validate(corpus["configuration"])
    cfg.agents["acquisition_writer"] = "terra_medium"
    cfg.acquisition.writer_profile = "terra_medium"
    cfg.models["terra_medium"].max_output_tokens = 8192
    cfg.models["terra_medium"].max_context_chars = 60000
    calls, checkpoints = [], []
    rows = copy.deepcopy(corpus["rows"])
    c = N(
        engine=N(config=cfg),
        config=cfg.acquisition,
        project_id=uuid.UUID(corpus["project_id"]),
        run_id=uuid.UUID(corpus["run_id"]),
        task_id=uuid.UUID(corpus["task_id"]),
        requirements=corpus["requirements"],
        inputs={
            "brief": {"question": corpus["question"]},
            "project_config": corpus["project_config"],
        },
        knowledge_task_ids={uuid.UUID(i) for i in corpus["source_task_ids"]},
        epoch=None,
        factual_synthesis=None,
    )

    async def records(controller):
        return rows, []

    async def model(key, role, schema, context):
        assert role == "acquisition_writer" and schema is ResearchNarrative
        calls.append(context)
        value = simulated_writer(context)
        return schema.model_validate(
            value.model_dump(
                include={"sections"},
                exclude={"sections": {"__all__": {"statements": {"__all__": {"claim_ids"}}}}},
            )
        )

    async def checkpoint(kind, value):
        checkpoints.append((kind, value))

    c.model, c.checkpoint = model, checkpoint
    monkeypatch.setattr(answers, "_records", records)
    return c, rows, corpus["coverage"], calls, checkpoints


async def test_actual_m2_material_findings_consolidated_across_attempts(monkeypatch):
    c, rows, coverage, calls, checkpoints = m2_controller(monkeypatch)
    original = copy.deepcopy(rows)
    prepared = await answers.prepare_synthesis(
        c, coverage, profile=c.engine.config.models["terra_medium"], rows=rows
    )
    payload = await answers.synthesize_research(c, coverage, prepared=prepared)
    report = payload["report"]
    assert (
        len(rows) == 51
        and sum(e["status"] == "verified" for r in rows for e in r["evidence"]) == 34
    )
    assert calls and len(calls) == 1
    for topic in topic_expectations()["topics"]:
        assert topic["title"] in report
    for material in (
        "NUTS I",
        "2009–2024",
        "2008–2024",
        "2011",
        "82 agricultural",
        "HUF/hectare",
        "2008–2025",
        "CSV",
        "XLSX",
        "ten-month",
        "NAV",
        "not comprehensive",
        "1 January 2018",
        "2016",
        "current weighting",
    ):
        assert material in report
    assert "tail excerpt without units does not erase" in report
    assert "different source vintages" in report
    assert "Recorded research sufficiency" in report
    assert payload["gap_reconciliations"] == []
    assert "not establish equivalent rental granularity" in report
    assert "not independently verified" in report.lower()
    assert "[E:2b9c8cb3-6a97-4cde-b174-ca30cc69ec6e]" in report
    assert "[E:3579c7db-877b-4349-8bfd-32187649208e]" in report
    assert "[E:d7d5913b-bf29-4639-a35b-8cceac8ea35c]" in report
    assert "[E:7374385f-a988-4757-bce3-1109bdd470ae]" not in report
    assert not coverage["complete"] and rows == original
    assert {d["claim_id"] for d in payload["dispositions"]} == {r["id"] for r in rows}
    assert len(payload["dispositions"]) == 51
    duplicates = [d for d in payload["dispositions"] if d.get("represented_by_claim_ids")]
    assert not duplicates
    assert len(payload["unrepresented_findings"]) >= 9
    assert "[E:e22ffcfb-a279-4881-9a35-9c25a33d9f1c]" not in report
    assert "[E:50c8c8e4-2199-4f2b-bfca-652f01740f02]" in report
    assert any(kind == "factual_research_synthesis" for kind, _ in checkpoints)
    assert len({r["task_id"] for r in rows}) == 2


async def test_actual_m2_budget_failure_preserves_material_facts_without_promoting_evidence(
    monkeypatch,
):
    c, rows, coverage, _, _ = m2_controller(monkeypatch)
    original = copy.deepcopy(rows)

    async def no_budget(*args, **kwargs):
        raise BudgetExhausted("OFFLINE SIMULATION: report-stage allowance exhausted")

    c.model = no_budget
    prepared = await answers.prepare_synthesis(
        c, coverage, profile=c.engine.config.models["terra_medium"], rows=rows
    )
    payload = await answers.synthesize_research(c, coverage, prepared=prepared)
    report = payload["report"]
    assert "[E:3579c7db-877b-4349-8bfd-32187649208e]" in report
    assert "[E:d7d5913b-bf29-4639-a35b-8cceac8ea35c]" in report
    assert "[E:2b9c8cb3-6a97-4cde-b174-ca30cc69ec6e]" in report
    assert rows == original and not coverage["complete"]
    assert "[E:7374385f-a988-4757-bce3-1109bdd470ae]" not in report


async def test_actual_m2_compact_context_omits_originals_and_duplicate_source_blocks(monkeypatch):
    c, rows, coverage, _, _ = m2_controller(monkeypatch)
    prepared = await answers.prepare_synthesis(
        c, coverage, profile=c.engine.config.models["terra_medium"], rows=rows
    )
    contexts = prepared["contexts"]
    assert len(contexts) == 1
    context = contexts[0]
    assert len(context["sources"]) >= 6
    packed = json.dumps(context, ensure_ascii=False)
    assert len(packed) < c.engine.config.models["terra_medium"].max_context_chars - 500
    for blocked in ('"original"', '"excerpt"', '"adjacent_context"', '"rationales"'):
        assert blocked not in packed
    assert len({r["id"] for r in context["claims"]}) == len(context["claims"])


async def test_actual_m2_cannot_omit_material_disposition_or_cite_foreign_evidence(monkeypatch):
    c, rows, coverage, _, _ = m2_controller(monkeypatch)
    prepared = await answers.prepare_synthesis(
        c, coverage, profile=c.engine.config.models["terra_medium"], rows=rows
    )
    context = prepared["contexts"][0]
    valid = simulated_writer(context)
    missing = valid.model_copy(deep=True)
    missing.dispositions.pop()
    with pytest.raises(ValueError, match="exactly one disposition"):
        answers.validate_synthesis_batch(missing, context)
    foreign = valid.model_copy(deep=True)
    foreign.sections[0].statements[0].evidence_ids.append(str(uuid.uuid4()))
    with pytest.raises(ValueError, match="outside its premises"):
        answers.validate_synthesis_batch(foreign, context)
    promoted = valid.model_copy(deep=True)
    provisional = next(
        statement
        for subject in promoted.sections
        for statement in subject.statements
        if statement.classification == "provisional"
    )
    provisional.classification = "verified_fact"
    with pytest.raises(ValueError, match="cannot become verified facts"):
        answers.validate_synthesis_batch(promoted, context)


async def test_actual_m2_bounded_groups_keep_material_facts_when_report_capacity_runs_out(
    monkeypatch,
):
    c, rows, coverage, _, _ = m2_controller(monkeypatch)
    narrow = c.engine.config.models["terra_medium"].model_copy(update={"max_context_chars": 14000})
    prepared = await answers.prepare_synthesis(c, coverage, profile=narrow, rows=rows)
    assert len(prepared["contexts"]) > 1
    assert all(size <= 11500 for size in prepared["context_chars"])
    assert {r["id"] for context in prepared["contexts"] for r in context["claims"]} == {
        r["id"] for r in prepared["records"]
    }
    original = copy.deepcopy(rows)
    payload = await answers.synthesize_research(c, coverage, prepared=prepared, allow_model=False)
    assert payload["synthesis_status"] == "partial_consolidation"
    for topic in topic_expectations()["topics"]:
        for identifier in topic["evidence_ids"]:
            assert f"[E:{identifier}]" in payload["report"]
    assert len(payload["dispositions"]) == 51 and rows == original


async def test_actual_m2_current_permission_hold_removes_fact_without_status_promotion(monkeypatch):
    c, rows, coverage, _, _ = m2_controller(monkeypatch)
    target = next(
        r
        for r in rows
        if any(e["id"] == "3579c7db-877b-4349-8bfd-32187649208e" for e in r["evidence"])
    )
    for link in target["evidence"]:
        link["permission_scope_hold"] = {"reason": "SIMULATED permission hold"}
    before = copy.deepcopy(rows)
    prepared = await answers.prepare_synthesis(
        c, coverage, profile=c.engine.config.models["terra_medium"], rows=rows
    )
    assert target["id"] not in {r["id"] for r in prepared["records"]}
    assert (
        next(d for d in prepared["inventory"] if d["claim_id"] == target["id"])["status"]
        == "excluded"
    )
    payload = await answers.synthesize_research(c, coverage, prepared=prepared, allow_model=False)
    assert "[E:3579c7db-877b-4349-8bfd-32187649208e]" not in payload["report"]
    assert rows == before
