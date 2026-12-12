from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from research_engine.cli import app
from research_engine.config import Configuration, ModelProfile, load_configuration
from research_engine.providers.catalogue import parse_openai_document, validate_router_model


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
    result = CliRunner().invoke(app, ["pipeline", "run", "--help"])
    assert result.exit_code == 0 and "--approve-model" in result.stdout
    config = load_configuration(Path("config"))
    assert "astra_high" not in config.agents.values()
