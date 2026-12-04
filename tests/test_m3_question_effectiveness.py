"""Replay the retained M3 inputs. Search pages are recorded; fetch success in the
scheduling test is simulated in memory and never creates a finding or verdict.
"""

import json
import uuid
from pathlib import Path

import pytest
from test_acquisition_controller import controller as controller

from research_engine.agents.acquisition import FetchReceipt, SearchPage, SearchQuery
from research_engine.agents.answers import FactualSynthesisBatch, ResearchNarrative
from research_engine.project_config import ProjectResearchConfig
from research_engine.providers.openai import strict_schema
from research_engine.services import acquisition, answers
from research_engine.services.acquisition_store import digest
from research_engine.services.budgets import BudgetExhausted
from research_engine.services.retrieval import canonical_url

AUDIT = Path(__file__).parent / "fixtures/m3-controller-replay"


@pytest.fixture(scope="module")
def m3():
    return json.loads((AUDIT / "recorded-inputs.json").read_bytes())


def test_actual_m3_statements_survive_bad_sibling_and_invalid_historical_bookkeeping(m3):
    op = next(o for o in m3["operations"] if o["id"] == "1129ebcc-3862-4dba-8941-d64c04fdd2f1")
    ref = op["provenance"]["original_request_artifact"]
    data = (AUDIT / "writer-request.json").read_bytes()
    assert digest(data) == ref["content_hash"]
    context = json.loads(data)["context"]
    response = next(
        r
        for r in op["response_artifacts"]
        if r["reference"]["content_hash"]
        == "94adb0d9378a9bf899cadbaad01aa6bd9f52f69beecd3f048a94952bf061ac8c"
    )
    original = FactualSynthesisBatch.model_validate(response["decoded"])
    with pytest.raises(ValueError, match="Duplicate merging cannot change"):
        answers.validate_synthesis_batch(original, context)
    projected = original.model_dump(
        include={"sections"},
        exclude={"sections": {"__all__": {"statements": {"__all__": {"claim_ids"}}}}},
    )
    tests = projected["sections"][0]["statements"]
    tests.extend(
        [dict(tests[0], evidence_ids=["unrelated"]), dict(tests[0], classification="invalid")]
    )
    projected["sections"].append({"title": "Malformed sibling"})
    schema = json.dumps(strict_schema(ResearchNarrative))
    assert all(k not in schema for k in ("dispositions", "gap_reconciliations", "claim_ids"))
    assert '"evidence_ids"' in schema and '"classification"' in schema
    valid, errors = answers.bind_narrative(
        ResearchNarrative.model_validate_json(json.dumps(projected)), context
    )
    assert len(errors) == 3 and sum(len(s.statements) for s in valid) == 9
    for before, after in zip(original.sections, valid, strict=True):
        for a, b in zip(before.statements, after.statements, strict=True):
            assert a.model_dump(exclude={"claim_ids"}) == b.model_dump(exclude={"claim_ids"})
            assert set(a.claim_ids) == set(b.claim_ids)


async def test_recorded_m3_search_pages_allocate_slots_to_both_subjects(
    controller, m3, monkeypatch
):
    c = controller
    searches = [o for o in m3["operations"] if o["agent"] == "acquisition_search"]
    queries = [SearchQuery.model_validate(o["request"]["query_plan"]) for o in searches]
    pages = {
        q.query: SearchPage.model_validate(o["output"])
        for q, o in zip(queries, searches, strict=True)
    }
    brief = next(
        o["output"]["payload"]["brief"]
        for o in m3["operations"]
        if o["agent"] == "acquisition_snapshot"
    )
    c.requirements = {f"req-{i + 1}": t for i, t in enumerate(brief["evidence_requirements"])}
    c.config.max_sources = 4
    c.config.queries_per_round = 3
    pc = ProjectResearchConfig.model_validate(
        next(r for r in m3["tables"]["runs"] if r["id"] == m3["run_id"])["provenance"][
            "project_config"
        ]
    )
    c.config.scope = pc.acquisition_scope
    c.config.permissions = pc.acquisition_permissions
    calls, slots, processing = [], [], []

    async def empty(*args, **kwargs):
        return {}

    async def usable(*_):
        return {r.document_id for r in c.documents.values()}

    async def search(q):
        assert len(await usable()) < c.config.max_sources
        calls.append(q)
        c.queries[c.search_key(q)] = q
        c.search_uses[c.search_key(q)] = [q]
        return pages[q.query]

    async def acquire(url, title, q):
        key = digest(canonical_url(url))
        if key not in c.documents:
            slots.append((q.requirement_ids[0], url))
            c.documents[key] = FetchReceipt(
                status="retrieved",
                document_id=str(uuid.uuid5(uuid.NAMESPACE_URL, url)),
                passage_ids=["offline-placeholder"],
            )

    async def assess(*args, **kwargs):
        return {
            "complete": False,
            "requirements": [
                {
                    "requirement_id": k,
                    "state": "unresolved",
                    "gaps": [],
                    "additional_research_justified": True,
                }
                for k in c.requirements
            ],
            "followup_queries": [q.model_dump() for q in queries],
            "question_gaps": [],
        }

    async def extract(*args, **kwargs):
        processing.append((kwargs["requirement_ids"], kwargs["source_document_ids"]))
        return {}

    async def report(*args, **kwargs):
        return {"report": "Offline scheduler replay. No research findings generated."}

    c.load_inputs = c.restore = c.checkpoint = empty
    c.retained_query_documents = empty
    c.inputs = {"document_manifests": []}
    c.usable_sources, c.search, c.acquire = usable, search, acquire
    monkeypatch.setattr(acquisition.evidence, "restore_processing", empty)
    monkeypatch.setattr(acquisition.evidence, "extract", extract)
    monkeypatch.setattr(acquisition.evidence, "verify", empty)
    monkeypatch.setattr(answers, "assess_questions", assess)
    monkeypatch.setattr(answers, "synthesize_research", report)
    monkeypatch.setattr(answers, "review_material_conclusions", empty)
    result = await c.run(brief, [], pc)
    assert not result.technical_failure and not result.complete
    assert [q.requirement_ids for q in calls] == [["req-1"], ["req-2"]]
    assert [key for key, _ in slots] == ["req-1", "req-1", "req-2", "req-2"]
    for ids, docs in processing:
        assert len(ids) == 1 and docs <= {
            str(uuid.uuid5(uuid.NAMESPACE_URL, url)) for key, url in slots if key in ids
        }
    assert {next(iter(ids)) for ids, _ in processing} == {"req-1", "req-2"}
    assert any("ceiling" in d["reason"] for d in result.coverage["deferred_stages"])
    with pytest.raises(BudgetExhausted, match="source ceiling"):
        await c.source_capacity()
    q = queries[4].model_copy(update={"restricted_domains": ["met.hu", "outside.example"]})
    narrowed = c.permitted_followups([q])
    assert narrowed[0].restricted_domains == ["odp.met.hu"]
    c.validate_query(narrowed[0])
    assert (
        c.permitted_followups([q.model_copy(update={"restricted_domains": ["outside.example"]})])
        == []
    )


async def test_saturated_m3_document_corpus_never_reaches_search_adapter(
    controller, m3, monkeypatch
):
    c = controller
    docs = {d["id"] for d in m3["tables"]["acquisition_documents"]}

    async def retained(*_):
        return docs

    c.config.max_sources = len(docs)
    monkeypatch.setattr(c, "usable_sources", retained)
    query = SearchQuery(
        query="Offline fixture with exhausted M3 capacity",
        requirement_ids=["req-1"],
        language="en",
        jurisdiction="Fixture",
        source_type="original",
        intent="original",
    )
    with pytest.raises(BudgetExhausted, match="source ceiling"):
        await c.search(query)
    assert len(docs) == 24 and c.engine.search_client.calls == []


async def test_no_search_dispatch_with_exhausted_verification_stage(
    controller, settings, monkeypatch
):
    from research_engine.acquisition_resources_config import ResearchStagePolicy
    from research_engine.db.models import ResearchTask
    from research_engine.workflow.engine import Engine

    c = controller
    cfg = c.engine.config
    cfg.acquisition.question_driven = ResearchStagePolicy(enabled=True)
    cfg.acquisition.question_driven.stages["verification"].max_model_calls = 0
    cfg.agents["acquisition_extractor"] = cfg.agents["verifier"] = "fixture"
    cfg.models["fixture"].input_per_million = 0.1
    cfg.models["fixture"].output_per_million = 0.5
    async with c.engine.db.transaction() as session:
        task = await session.get(ResearchTask, c.task_id)
        task.estimated_cost = 2
    guarded = Engine(c.engine.db, settings, cfg, None)
    search = c.engine.search_client
    guarded.search_client = search
    monkeypatch.setattr(c, "engine", guarded)
    q = SearchQuery(
        query="Offline fixture with exhausted verification",
        requirement_ids=["req-1"],
        language="en",
        jurisdiction="Fixture",
        source_type="original",
        intent="original",
    )
    with pytest.raises(BudgetExhausted, match="downstream verification"):
        await c.search(q)
    assert search.calls == []


async def test_recorded_coverage_correction_fits_native_transport(
    database, project, settings, monkeypatch
):
    from test_canonical_operations import response, seed

    from research_engine.agents.answers import QuestionAssessment
    from research_engine.providers.diagnostics import SemanticValidationError

    context = json.loads((AUDIT / "coverage-request.json").read_bytes())["context"]
    rejected = json.loads((AUDIT / "coverage-rejected.json").read_bytes())
    eligible = {
        e["id"]
        for row in context["support"]
        for e in row["evidence"]
        if e["stance"] == "supporting"
    }
    invalid = set(rejected["supporting_evidence_ids"]) - eligible
    assert len(invalid) == 2 and invalid <= {
        r["claim_id"] for r in context["support"] + context["provisional_index"]
    }
    attempts = []

    def local(request):
        wire = json.loads(request.content)["messages"][-1]["content"].split("\n", 1)[1]
        assert len(wire) <= 60000
        body = json.loads(wire)
        attempts.append(len(wire))
        labels = {
            old["id"]: new["id"]
            for old_row, new_row in zip(context["support"], body["support"], strict=True)
            for old, new in zip(old_row["evidence"], new_row["evidence"], strict=True)
        }
        corrected = "correction" in body
        if corrected:
            assert set(body["correction"]["validation"]["invalid_or_repeated"]) == invalid
        return response(
            request,
            {
                **rejected,
                "supporting_evidence_ids": [
                    labels.get(i, i)
                    for i in rejected["supporting_evidence_ids"]
                    if not corrected or i in eligible
                ],
            },
        )

    engine, run, task = await seed(database, project, settings, monkeypatch, local, retries=0)
    engine.config.agents["acquisition_coverage"] = "luna_low"
    engine.config.models["luna_low"].max_context_chars = 60000

    def validate(value):
        if not set(value.supporting_evidence_ids) <= eligible:
            raise SemanticValidationError(
                "Unsupported reference",
                "supporting_evidence_ids",
                value.supporting_evidence_ids,
                sorted(eligible),
            )

    result = await engine.agent(
        project.id,
        run.id,
        task.id,
        "qd:coverage:recorded-m3",
        "acquisition_coverage",
        QuestionAssessment,
        context,
        validate=validate,
        lossless=True,
    )
    assert (
        len(attempts) == 2
        and set(result.supporting_evidence_ids)
        == set(rejected["supporting_evidence_ids"]) - invalid
    )


async def test_cross_project_unlinked_task_cannot_be_used_for_run(database, project):
    from research_engine.db.models import ResearchProject, ResearchRun
    from research_engine.services.accounting import research_task_ids
    from research_engine.services.tasks import TaskRepository

    async with database.transaction() as session:
        other = ResearchProject(name="Unrelated offline project", description="Isolation test")
        session.add(other)
        await session.flush()
        run = ResearchRun(project_id=other.id, config_hash="test", settings={})
        session.add(run)
        task, _ = await TaskRepository(session, project.id).add("Separate project task")
        await session.flush()
        with pytest.raises(ValueError, match="outside the run project"):
            await research_task_ids(session, run.id, task.id)
        await session.delete(run)
        await session.flush()
        await session.delete(other)


async def test_failed_coverage_still_attempts_funded_partial_writer(controller, monkeypatch):
    from research_engine.providers.diagnostics import ApplicationContextError

    async def failed(*args, **kwargs):
        error = ApplicationContextError("Semantic correction cannot fit", 60301, 60000)
        error.usage_metadata = {
            "validation_failure": {"validation": {"field": "supporting_evidence_ids"}}
        }
        raise error

    writers = []

    async def report(c, coverage, *, allow_model=True):
        writers.append(allow_model)
        assert not coverage["complete"]
        return {"report": "Offline partial report with open questions"}

    monkeypatch.setattr(answers, "assess_questions", failed)
    monkeypatch.setattr(answers, "synthesize_research", report)
    result = await controller.run(
        {
            "question": "Fictional scope",
            "completion_criteria": "Fictional requirement",
            "evidence_requirements": ["Fictional requirement"],
        },
        [],
        ProjectResearchConfig(),
    )
    assert writers == [True] and result.coverage["stop_reason"] == "model_output_repair_exhausted"
    assert not result.complete
