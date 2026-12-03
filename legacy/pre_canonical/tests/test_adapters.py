from __future__ import annotations

import ast
import asyncio
import importlib.metadata
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from research_engine.agents.schemas import Verification
from research_engine.config import Configuration
from research_engine.providers.openai import ProviderFailure, StructuredProvider
from research_engine.workers.base import ResearchRequest, WorkerResult
from research_engine.workers.gpt_researcher import GPTResearcherWorker


def configured():
    return Configuration.model_validate(
        {
            "models": {
                "primary": {
                    "provider": "openai",
                    "model": "configured-primary",
                    "supports_reasoning": True,
                    "api_key_env": "TEST_OPENAI_KEY",
                    "retries": 0,
                    "fallbacks": ["secondary"],
                },
                "secondary": {
                    "provider": "openrouter",
                    "model": "configured/secondary",
                    "supports_reasoning": True,
                    "api_key_env": "TEST_ROUTER_KEY",
                    "retries": 0,
                },
            },
            "agents": {"verifier": "primary", "researcher": "primary"},
            "research": {"allow_unrestricted_worker_network": True},
        }
    )


async def test_explicit_provider_fallback_recorded(monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "secret-one")
    monkeypatch.setenv("TEST_ROUTER_KEY", "secret-two")
    calls = []

    class FakeClient:
        def __init__(self, **kwargs):
            self.base = kwargs["base_url"]
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            calls.append((self.base, kwargs))
            if "openai.com" in self.base:
                raise ValueError("Malformed structured output")
            payload = Verification(
                supported=True,
                rationale="fixture",
                jurisdiction_matches=True,
                scope_matches=True,
                time_matches=True,
            ).model_dump_json()
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(refusal=None, content=payload), finish_reason="stop"
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
            )

    monkeypatch.setattr("research_engine.providers.openai.AsyncOpenAI", FakeClient)
    _, metadata = await StructuredProvider(configured()).generate("verifier", {}, Verification)
    assert len(calls) == 2
    assert metadata["fallback_events"] == [{"profile": "primary", "error_type": "ValueError"}]
    assert calls[1][1]["extra_body"]["provider"] == {
        "require_parameters": True,
        "allow_fallbacks": False,
    }
    assert "secret-one" not in json.dumps(metadata)


async def test_failed_fallbacks_preserve_events(monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "secret-one")
    monkeypatch.setenv("TEST_ROUTER_KEY", "secret-two")

    class Failing:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def create(self, **kwargs):
            raise ValueError("secret raw response must not escape")

    monkeypatch.setattr("research_engine.providers.openai.AsyncOpenAI", Failing)
    with pytest.raises(ProviderFailure) as error:
        await StructuredProvider(configured()).generate("verifier", {}, Verification)
    assert len(error.value.fallback_events) == 2
    assert "secret raw" not in str(error.value)


async def test_worker_process_environment_isolation(monkeypatch):
    monkeypatch.setenv("TEST_OPENAI_KEY", "worker-only-key")
    monkeypatch.setenv("OPENAI_API_KEY", "parent-must-stay-unchanged")
    monkeypatch.setenv("UNRELATED_SECRET", "must-not-propagate")
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-search-key")
    observed = []

    async def spawn(*args, **kwargs):
        observed.append((json.loads(await asyncio.to_thread(Path(args[-2]).read_text)), kwargs))
        await asyncio.to_thread(
            Path(args[-1]).write_text, WorkerResult(report="fixture").model_dump_json()
        )

        class Process:
            returncode = 0

            async def wait(self):
                await asyncio.sleep(0)

        return Process()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    worker = GPTResearcherWorker(configured())
    await asyncio.gather(
        *(worker.research(ResearchRequest(task_id=str(i), query="synthetic")) for i in range(2))
    )
    assert len(observed) == 2
    assert observed[0][1]["cwd"] != observed[1][1]["cwd"]
    assert all("UNRELATED_SECRET" not in o[1]["env"] for o in observed)
    assert all(o[1]["env"]["OPENAI_API_KEY"] == "worker-only-key" for o in observed)
    assert os.environ["OPENAI_API_KEY"] == "parent-must-stay-unchanged"
    assert "worker-only-key" not in json.dumps([o[0] for o in observed])


def test_installed_gpt_researcher_contract():
    distribution = importlib.metadata.distribution("gpt-researcher")
    module = distribution.locate_file("gpt_researcher/agent.py")
    tree = ast.parse(module.read_text())
    cls = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "GPTResearcher"
    )
    methods = {
        node.name for node in cls.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "conduct_research",
        "write_report",
        "get_research_sources",
        "get_costs",
        "get_step_costs",
    } <= methods
    init = next(
        node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    assert {
        "query",
        "report_type",
        "report_source",
        "source_urls",
        "query_domains",
        "config_path",
        "verbose",
    } <= {arg.arg for arg in init.args.args}
