from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import Verification
from pydantic import ValidationError
from typer.testing import CliRunner

from research_engine.cli import app
from research_engine.config import Configuration, ModelProfile, load_configuration
from research_engine.providers.catalogue import parse_openai_document, validate_router_model
from research_engine.providers.openai import StructuredProvider
from research_engine.providers.usage import usage_receipt, usage_summary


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


def test_nonfinite_prices_rejected():
    with pytest.raises(ValidationError):
        ModelProfile(
            provider="openai", model="fixture", api_key_env="UNUSED", input_per_million=float("nan")
        )


def test_premium_approval_option_does_not_change_assignments():
    result = CliRunner().invoke(app, ["run", "start", "--help"])
    assert result.exit_code == 0 and "--approve-model" in result.stdout
    config = load_configuration(Path("config"))
    assert "astra_high" not in config.agents.values()
