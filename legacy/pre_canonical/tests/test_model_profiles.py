from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from pydantic import ValidationError
from typer.testing import CliRunner

from research_engine.agents.schemas import Verification
from research_engine.cli import app
from research_engine.config import Configuration, ModelProfile, Settings, load_configuration
from research_engine.providers.catalogue import parse_openai_document, validate_router_model
from research_engine.providers.openai import StructuredProvider
from research_engine.providers.usage import usage_receipt, usage_summary
from research_engine.services.smoke import run_smoke, smoke_configuration
from research_engine.workers.accounting import WorkerAccounting
from research_engine.workers.configuration import build_worker_configuration


def test_balanced_default_exact_assignments():
    config = load_configuration(Path("config"))
    expected = {
        "director": ("gpt-6.2-sol", "high"),
        "extractor": ("gpt-6-luna", "low"),
        "verifier": ("gpt-6.1-terra", "medium"),
        "critic": ("anthropic/claude-opus-5.5", "high"),
        "analyst": ("gpt-6.2-sol", "high"),
        "synthesis": ("google/gemini-4-carbon", "high"),
    }
    assert config.execution_profile == "balanced"
    for role, pair in expected.items():
        model = config.models[config.agents[role]]
        assert (model.model, model.reasoning_effort) == pair
    assert all(not p.fallbacks for p in config.models.values())
    assert "astra_high" not in config.agents.values()
    assert config.models["astra_high"].requires_approval


@pytest.mark.parametrize("name", ["economy", "balanced", "deep"])
def test_all_execution_profiles_validate(name):
    config = load_configuration(Path("config"), name)
    assert config.execution_profile == name
    assert config.models["embedding_small"].input_per_million == 0.02
    assert config.research.allow_unrestricted_worker_network is (name == "balanced")
    assert config.research.source == ("hybrid" if name == "balanced" else "web")
    assert all(not p.fallbacks for p in config.models.values())
    assert "astra_high" not in config.agents.values()


@pytest.mark.parametrize("name", ["unknown", "../../.env", "/tmp/secret"])
def test_unknown_or_unsafe_execution_profile_fails(name):
    with pytest.raises(ValueError):
        load_configuration(Path("config"), name)


def test_deep_adds_verification_without_automatic_premium():
    config = load_configuration(Path("config"), "deep")
    assert config.workflow.verification_passes == 2
    assert config.agents["verifier_secondary"] == "opus_high"
    assert config.research.mode == "deep"


def test_gpt_researcher_explicit_models_and_keyword_filter():
    config = build_worker_configuration(load_configuration(Path("config")))
    assert config["FAST_LLM"] == "openai:gpt-6-luna"
    assert config["SMART_LLM"] == config["STRATEGIC_LLM"] == "openai:gpt-6.2-sol"
    assert config["EMBEDDING"] == "openai:text-embedding-3-small"
    assert config["CONTEXT_FILTER"] == "keyword"
    assert config["CURATE_SOURCES"] is True
    assert config["LLM_KWARGS"]["reasoning_effort"] == "high"
    assert config["LLM_KWARGS"]["temperature"] is None
    assert config["LLM_KWARGS"]["service_tier"] == "default"


def test_unsupported_effort_and_premium_fallback_rejected():
    config = load_configuration(Path("config"))
    data = config.model_dump()
    data["models"]["carbon_high"]["reasoning_effort"] = "max"
    with pytest.raises(ValidationError):
        Configuration.model_validate(data)
    data = config.model_dump()
    data["models"]["sol_high"]["fallbacks"] = ["astra_high"]
    with pytest.raises(ValidationError, match="automatic fallbacks"):
        Configuration.model_validate(data)


async def test_premium_requires_explicit_approval_before_sdk():
    config = load_configuration(Path("config"))
    config.agents["director"] = "astra_high"
    with pytest.raises(ValueError, match="explicit approval"):
        await StructuredProvider(config).generate("director", {}, Verification)


def test_reasoning_billed_once_and_actual_cost_separate():
    profile = load_configuration(Path("config")).models["sol_high"]
    receipt = usage_receipt(
        {
            "prompt_tokens": 100,
            "completion_tokens": 200,
            "completion_tokens_details": {"reasoning_tokens": 150},
        },
        profile,
    )
    assert receipt["reasoning_tokens"] == 150
    assert receipt["output_tokens"] == 200
    assert receipt["estimated_cost"] == pytest.approx(0.0022)
    assert receipt["actual_cost"] is None
    router = load_configuration(Path("config")).models["opus_high"]
    actual = usage_receipt({"prompt_tokens": 100, "completion_tokens": 200, "cost": 0.003}, router)
    assert actual["estimated_cost"] != actual["actual_cost"]
    summary = usage_summary([receipt, actual])
    assert summary["actual_cost"] is None
    assert summary["actual_known_cost"] == 0.003
    assert summary["accounted_cost"] == pytest.approx(0.0052)


async def test_router_token_parameter_reasoning_and_cost_receipts(monkeypatch):
    config = load_configuration(Path("config"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-router-credential")
    calls = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["base_url"] == "https://openrouter.ai/api/v1"
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append(kwargs)
            result = Verification(
                supported=True,
                rationale="Fixture",
                jurisdiction_matches=True,
                scope_matches=True,
                time_matches=True,
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="stop",
                        message=SimpleNamespace(refusal=None, content=result.model_dump_json()),
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=20,
                    completion_tokens=50,
                    completion_tokens_details={"reasoning_tokens": 40},
                    cost=0.001,
                ),
            )

    monkeypatch.setattr("research_engine.providers.openai.AsyncOpenAI", Client)
    _, metadata = await StructuredProvider(config).generate("critic", {}, Verification)
    assert "max_tokens" in calls[0] and "max_completion_tokens" not in calls[0]
    assert calls[0]["extra_body"]["reasoning"] == {"effort": "high"}
    assert calls[0]["extra_body"]["provider"]["allow_fallbacks"] is False
    assert metadata["actual_cost"] == 0.001
    assert metadata["output_tokens"] == 50 and metadata["reasoning_tokens"] == 40
    assert "fake-router-credential" not in json.dumps(metadata)


def test_worker_callback_counts_reasoning_from_langchain_usage():
    config = load_configuration(Path("config"))
    callback = WorkerAccounting(config.models)
    message = AIMessage(
        content="Answer",
        response_metadata={"model_name": "gpt-6.2-sol"},
        usage_metadata={
            "input_tokens": 100,
            "output_tokens": 200,
            "total_tokens": 300,
            "output_token_details": {"reasoning": 150},
        },
    )
    callback.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]))
    summary = callback.summary()
    assert summary["output_tokens"] == 200
    assert summary["reasoning_tokens"] == 150
    assert summary["estimated_cost"] == pytest.approx(0.0022)
    assert summary["actual_cost"] is None


def test_installed_langchain_accepts_worker_reasoning_without_requests():
    from langchain_openai import ChatOpenAI

    config = build_worker_configuration(load_configuration(Path("config")))
    model = ChatOpenAI(
        model="gpt-6.2-sol",
        api_key="unused-test-key",
        base_url="https://api.openai.com/v1",
        max_tokens=config["SMART_TOKEN_LIMIT"],
        **config["LLM_KWARGS"],
    )
    payload = model._get_request_payload([{"role": "user", "content": "Fixture"}])
    assert payload["reasoning_effort"] == "high"
    assert payload["max_completion_tokens"] == config["SMART_TOKEN_LIMIT"]
    assert payload.get("temperature") is None


def test_catalogue_mismatch_fails_without_substitution():
    config = load_configuration(Path("config"))
    snapshot = json.loads(Path("docs/catalogues/provider-models.json").read_text())
    entry = snapshot["openrouter"]["available"]["google/gemini-4-carbon"]
    validate_router_model(entry, config.models["carbon_high"])
    entry["pricing"]["completion"] = "0.00003"
    with pytest.raises(ValueError, match="pricing differs"):
        validate_router_model(entry, config.models["carbon_high"])
    doc = "| Input | $99 | 1M tokens |\n| Output | $10 | 1M tokens |"
    with pytest.raises(ValueError, match="pricing differs"):
        parse_openai_document(doc, config.models["sol_high"])


@pytest.mark.parametrize(
    "stage,budget", [("connectivity", "6"), ("retrieval", "11"), ("retrieval", "0")]
)
def test_smoke_stage_ceiling(stage, budget):
    with pytest.raises(ValueError):
        smoke_configuration(load_configuration(Path("config")), stage, Decimal(budget))


async def test_paid_smoke_requires_explicit_authorization():
    with pytest.raises(ValueError, match="allow-paid"):
        await run_smoke(
            Settings(),
            load_configuration(Path("config")),
            "connectivity",
            Decimal("5"),
            allow_paid=False,
        )


def test_smoke_plan_cli_is_unpaid():
    result = CliRunner().invoke(
        app, ["smoke", "plan", "--stage", "retrieval", "--profile", "economy", "--budget-usd", "10"]
    )
    assert result.exit_code == 0, result.stdout
    data = json.loads(result.stdout)
    assert not data["paid_calls_executed"]
    assert not data["premium_escalation"]
    assert data["limits"]["max_tasks"] == 1 and data["limits"]["max_followups"] == 0


def test_nonfinite_prices_rejected():
    with pytest.raises(ValidationError):
        ModelProfile(
            provider="openai", model="fixture", api_key_env="UNUSED", input_per_million=float("nan")
        )


def test_worker_callback_records_unknown_failures_without_raw_errors():
    callback = WorkerAccounting(load_configuration(Path("config")).models)
    callback.on_llm_error(RuntimeError("confidential provider payload"))
    summary = callback.summary()
    assert summary["unpriced_calls"] == 1 and not summary["usage_complete"]
    assert "confidential" not in json.dumps(summary)


async def test_worker_entry_uses_documented_overrides_and_ignores_upstream_prices(
    tmp_path, monkeypatch
):
    import sys
    from types import ModuleType

    from research_engine.workers.subprocess_entry import main

    config = load_configuration(Path("config"))
    observed = {}

    class FakeResearcher:
        def __init__(self, **kwargs):
            observed.update(json.loads(Path(kwargs["config_path"]).read_text()))
            observed["effective_role"] = kwargs["role"]
            observed["max_subtopics"] = kwargs["max_subtopics"]
            self.cfg = SimpleNamespace(llm_kwargs={})
            self.scraper_manager = SimpleNamespace(browse_urls=self.browse)

        async def browse(self, urls):
            return [
                {"url": "https://example.com/original", "raw_content": "Fixture original source"}
            ]

        async def conduct_research(self):
            await self.scraper_manager.browse_urls(["https://example.com/original"])
            callback = self.cfg.llm_kwargs["callbacks"][0]
            message = AIMessage(
                content="Fixture",
                response_metadata={"model_name": "gpt-6.2-sol"},
                usage_metadata={
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "total_tokens": 30,
                    "output_token_details": {"reasoning": 15},
                },
            )
            callback.on_llm_end(LLMResult(generations=[[ChatGeneration(message=message)]]))
            return ["Fixture"]

        async def write_report(self):
            return "Fixture report"

        def get_research_sources(self):
            return []

        def get_costs(self):
            return 999  # deliberately stale/wrong upstream estimate

        def get_step_costs(self):
            return {"unknown-price": 999}

    package = ModuleType("gpt_researcher")
    package.GPTResearcher = FakeResearcher
    retrievers = ModuleType("gpt_researcher.retrievers.utils")
    retrievers.get_all_retriever_names = lambda: ["tavily"]
    monkeypatch.setitem(sys.modules, "gpt_researcher", package)
    monkeypatch.setitem(sys.modules, "gpt_researcher.retrievers.utils", retrievers)
    monkeypatch.setenv("ARE_WORKER_EMBEDDING_KEY", "test-only-unused")
    data = {
        "request": {
            "query": "Fixture",
            "documents": [],
            "brief": {"methodology": "independently test disconfirmation"},
            "research_depth": 3,
            "research_breadth": 2,
        },
        "research": config.research.model_dump(mode="json"),
        "search": config.search.model_dump(),
        "profile": config.models["sol_high"].model_dump(),
        "profiles": {
            "fast": config.models["luna_low"].model_dump(),
            "smart": config.models["sol_high"].model_dump(),
            "strategic": config.models["sol_high"].model_dump(),
        },
        "embedding": config.models["embedding_small"].model_dump(),
        "worker_config": build_worker_configuration(config),
    }
    input_file, output_file = tmp_path / "input.json", tmp_path / "output.json"
    import asyncio

    await asyncio.to_thread(input_file.write_text, json.dumps(data))
    await main(str(input_file), str(output_file))
    output = json.loads(await asyncio.to_thread(output_file.read_text))
    assert output["reported_cost"] is None and output["actual_cost"] is None
    assert output["estimated_cost"] == pytest.approx(0.00022)
    assert output["usage"]["reasoning_tokens"] == 15
    assert output["usage"]["upstream_estimated_cost"] == 999
    assert observed["CONTEXT_FILTER"] == "keyword" and observed["CURATE_SOURCES"] is True
    assert "independently test disconfirmation" in observed["effective_role"]
    assert observed["DEEP_RESEARCH_DEPTH"] == 3 and observed["DEEP_RESEARCH_BREADTH"] == 2
    assert observed["max_subtopics"] == 2
    assert output["usage"]["methodology_binding"] == "role_and_nested_worker_factory"


def test_premium_approval_option_does_not_change_assignments():
    result = CliRunner().invoke(app, ["run", "start", "--help"])
    assert result.exit_code == 0 and "--approve-model" in result.stdout
    config = load_configuration(Path("config"))
    assert "astra_high" not in config.agents.values()
