from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from research_engine.agents.schemas import Extraction, Verification
from research_engine.cli import app
from research_engine.config import Configuration, ModelProfile, Settings, load_configuration
from research_engine.db.models import Base, ResearchTask
from research_engine.observability import metadata_only
from research_engine.providers.openai import strict_schema
from research_engine.services.documents import DocumentStore
from research_engine.services.knowledge import passage_present, verified_claim
from research_engine.services.retrieval import UnsafeURL, canonical_url, extract_text
from research_engine.services.tasks import canonical_key, transition, would_cycle


@pytest.mark.parametrize(
    "kwargs",
    [
        {"temperature": 0.2, "supports_temperature": False},
        {"reasoning_effort": "high"},
        {"concurrency": 0},
        {"retries": 100},
        {"model": ""},
    ],
)
def test_model_validation(kwargs):
    values = {"provider": "openai", "model": "chosen-by-user", "api_key_env": "TEST_KEY", **kwargs}
    with pytest.raises(ValidationError):
        ModelProfile(**values)


def test_profiles_independent_and_secret_free(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "very-secret")
    profile = ModelProfile(provider="openrouter", model="configured/model", api_key_env="TEST_KEY")
    assert profile.key().get_secret_value() == "very-secret"
    assert "very-secret" not in profile.model_dump_json()
    assert "very-secret" not in repr(profile.key())


def test_config_assignments_and_fallbacks():
    with pytest.raises(ValidationError):
        Configuration(agents={"critic": "unknown"})
    with pytest.raises(ValidationError):
        Configuration(
            models={
                "p": {"provider": "openai", "model": "x", "api_key_env": "X", "fallbacks": ["p"]}
            }
        )


def test_config_files():
    config = load_configuration(Path("config"))
    assert config.limits.max_tasks == 20
    assert config.execution_profile == "balanced"
    assert config.models[config.agents["director"]].model == "gpt-6.2-sol"
    assert config.fingerprint() == load_configuration(Path("config")).fingerprint()


def test_tracing_explicit_consent():
    with pytest.raises(ValidationError):
        Settings(langsmith_tracing=True, allow_sensitive_tracing=False)


def test_database_backend_required():
    with pytest.raises(ValidationError):
        Settings(database_url="sqlite://")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1",
        "http://[::1]",
        "http://169.254.169.254",
        "file:///etc/passwd",
        "http://user:pass@example.com",
        "https://example.com:8888",
        "http://localhost",
        "http://private.local",
        "http://10.2.3.4",
        "http://[::ffff:127.0.0.1]",
    ],
)
def test_unsafe_urls(url):
    with pytest.raises(UnsafeURL):
        canonical_url(url)


def test_source_url_dedup():
    assert (
        canonical_url("https://EXAMPLE.com:443/a?utm_source=bad&b=2&a=1#x")
        == "https://example.com/a?a=1&b=2"
    )


def test_document_storage(tmp_path):
    store, project = DocumentStore(tmp_path), uuid.uuid4()
    digest, location = store.put(project, b"original source")
    assert store.put(project, b"original source") == (digest, location)
    assert store.read(project, location, digest) == b"original source"
    with pytest.raises(ValueError):
        store.read(uuid.uuid4(), location, digest)
    Path(location).write_bytes(b"tampered")
    with pytest.raises(ValueError):
        store.read(project, location, digest)


def test_irrelevant_source_is_not_evidence():
    agreement = Verification(
        supported=True,
        rationale="Model agrees",
        jurisdiction_matches=True,
        scope_matches=True,
        time_matches=True,
    )
    assert not verified_claim("direct", "invented passage", "unrelated real page", agreement)
    assert not verified_claim("inference", "some data", "some data", agreement)
    assert verified_claim("direct", "some data", "some data", agreement)
    assert not passage_present("", "anything")


def test_task_dag_cycle():
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert would_cycle([(a, b), (b, c)], c, a)
    assert not would_cycle([(a, b)], c, a)
    assert would_cycle([], a, a)


def test_duplicate_normalisation():
    assert canonical_key("What IS supported?") == canonical_key("what is supported")


def test_task_state_transitions():
    task = ResearchTask(status="pending", version=1)
    transition(task, "running")
    transition(task, "completed")
    assert task.version == 3
    with pytest.raises(ValueError):
        transition(task, "running")


def test_models_and_project_constraints():
    assert len(Base.metadata.tables) == 34
    for table in Base.metadata.tables.values():
        if table.name != "projects":
            assert "project_id" in table.c
    constraints = [
        c for table in Base.metadata.tables.values() for c in table.constraints if c.name
    ]
    assert len([c.name for c in constraints]) == len({c.name for c in constraints})


def test_structured_outputs_reject_malformed():
    with pytest.raises(ValidationError):
        Extraction.model_validate({"claims": [{"text": "unsupported"}]})
    schema = strict_schema(Extraction)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])


def test_html_instructions_are_data():
    assert extract_text(b"<html><script>steal()</script><p>Evidence</p></html>") == "Evidence"


def test_logs_metadata_only():
    result = metadata_only(
        None,
        "info",
        {
            "event": "test",
            "project_id": "x",
            "api_key": "secret",
            "prompt": "private",
            "document": "sensitive",
        },
    )
    assert result == {"event": "test", "project_id": "x"}


def test_cli_help():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ("doctor", "db", "models", "project", "task", "run", "review", "budget", "export"):
        assert name in result.stdout
