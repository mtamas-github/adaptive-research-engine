"""Explicitly enabled paid connectivity smoke test; never runs by default."""

import os

import pytest

from research_engine.agents.schemas import Verification
from research_engine.config import Settings, load_configuration
from research_engine.providers.openai import StructuredProvider


@pytest.mark.live
@pytest.mark.skipif(
    os.getenv("ARE_RUN_PAID_TESTS") != "1", reason="Paid tests require ARE_RUN_PAID_TESTS=1"
)
async def test_live_structured_provider():
    settings = Settings()
    config = load_configuration(settings.config_dir)
    result, metadata = await StructuredProvider(config, settings.prompt_dir).generate(
        "verifier",
        {
            "claim": "This is a synthetic connectivity probe",
            "original": "This is a synthetic connectivity probe",
            "excerpt": "This is a synthetic connectivity probe",
            "stance": "supporting",
        },
        Verification,
    )
    assert isinstance(result, Verification)
    assert metadata["model"]
