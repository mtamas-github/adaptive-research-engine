from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from research_engine.config import Settings
from research_engine.services.acquisition_scale_validation import (
    OverlayStore,
    corpus_inventory,
    validate_actual_corpus,
    validate_test_target,
)
from research_engine.services.documents import DocumentStore


def test_scale_simulator_refuses_production_or_nonisolated_database():
    settings = Settings()
    for target in [
        settings.database_url,
        "postgresql+asyncpg://research@127.0.0.1:55432/research",
        "postgresql+asyncpg://research@example.com:55433/research_tests",
        "postgresql+asyncpg://research@127.0.0.1:55433/research",
    ]:
        with pytest.raises(ValueError, match="isolated"):
            validate_test_target(settings, target)


def test_offline_overlay_preserves_original_hash_and_writes_only_temporary_store(tmp_path):
    import uuid

    project_id = uuid.uuid4()
    original = DocumentStore(tmp_path / "original-read-only")
    digest, location = original.put(project_id, b"Owned fixture original")
    before = Path(location).read_bytes()
    overlay = OverlayStore(tmp_path / "simulation", original.root)
    assert overlay.read(project_id, location, digest) == before
    _, new_location = overlay.put(project_id, b"Clearly simulated processing artifact")
    assert Path(new_location).is_relative_to(tmp_path / "simulation")
    assert Path(location).read_bytes() == before
    with pytest.raises(ValueError, match="hash"):
        overlay.read(project_id, location, "0" * 64)


def _actual_snapshot() -> Path:
    path = Path(
        os.getenv(
            "ARE_PRODUCTION_CORPUS_SNAPSHOT",
            "docs/recovery/processing-v2-7b3a56db/before-state.json",
        )
    )
    if not path.exists():
        pytest.skip("Actual permitted production corpus snapshot is not attached to this checkout")
    return path


def test_actual_corpus_inventory_counts_unique_available_and_withheld_passages():
    snapshot = json.loads(_actual_snapshot().read_text())
    inventory = corpus_inventory(snapshot)
    assert inventory["registered_passages"] == 1180
    assert inventory["available_passages"] == 583
    assert inventory["previously_processed"] == 9
    assert inventory["pending_passages"] == 479
    assert inventory["permission_held_passages"] == 95
    assert inventory["processable_passages"] == 488
    assert inventory["withheld_passages"] == 597
    assert not set(inventory["available_ids"]).intersection(inventory["withheld_ids"])
    assert not set(inventory["pending_ids"]).intersection(inventory["permission_held_ids"])


@pytest.mark.integration
@pytest.mark.parametrize("stride", [1, 3])
async def test_actual_production_corpus_complete_remaining_native_path_isolated(
    database, tmp_path, stride
):
    snapshot = _actual_snapshot()
    report = await validate_actual_corpus(
        Settings(),
        database.engine.url.render_as_string(hide_password=False),
        snapshot,
        tmp_path / "scale",
        claim_stride=stride,
    )
    assert report["available_passages"] == 583
    assert report["pending_passages_at_start"] == 479
    assert report["permission_held_passages"] == 95
    assert report["processable_passages"] == 488
    assert report["withheld_passages"] == 597
    assert report["pending_passages_seen_by_native_extraction"] == 479
    assert report["coverage"]["processing"]["available_passages"] == 488
    assert report["coverage"]["processing"]["permission_held_passages"] == 95
    assert report["coverage"]["processing"]["pending_available_passages"] == 0
    assert report["coverage"]["withheld_passages"] == 597
    assert report["external_provider_requests"] == 0
    assert report["external_network_attempts_blocked"] == []
    assert report["original_agricultural_claims_promoted"] == 0
    assert report["historical_ledger_preserved"]
    assert report["wave_preserved"] == 1 and report["attempt_preserved"] == 1
    assert report["simulated_claims"] >= (479 if stride == 1 else 150)
    assert report["model_context_max_chars"] <= 60000
    assert report["scenarios"]["mixed_valid_invalid_reference"] >= 1
    assert report["scenarios"]["overflow_and_incomplete"] >= 1
    assert report["scenarios"]["negative_independent_verdict"] >= 1
    assert report["scenarios"]["invalid_verification_reference"] >= 1
    if stride > 1:
        assert report["scenarios"]["invalid_report_citation"] >= 1
    assert report["coverage"]["complete"] is False
    assert report["task_status"] == "blocked"
    # The fixture carries genuine historical uncertainty elsewhere in the project;
    # never mistake that history for newly unknown simulated provider expenditure.
    assert report["financial_summary"]["unreconciled_exposure"] == "10.000000"


@pytest.mark.integration
async def test_actual_corpus_followup_queue_recovers_without_repeating_completed_processing(
    database, tmp_path
):
    report = await validate_actual_corpus(
        Settings(),
        database.engine.url.render_as_string(hide_password=False),
        _actual_snapshot(),
        tmp_path / "followup-scale",
        claim_stride=6,
        followup_recovery=True,
    )
    assert report["pending_passages_seen_by_native_extraction"] == 479
    assert report["coverage"]["processing"]["permission_held_passages"] == 95
    assert report["coverage"]["processing"]["pending_available_passages"] == 0
    assert report["coverage"]["withheld_passages"] == 597
    assert len(report["coverage"]["requirements"]) == 4
    assert report["coverage"]["technical_failure"] is False
    assert report["search_dispatches_simulated"] == 2
    assert report["scenarios"]["persistent_followup_queue"] >= 1
    assert report["scenarios"]["same_task_stage_recovery"] == 1
    assert report["scenarios"]["completed_v2_extraction_verification_reused"] >= 50
    assert report["provider_operation_charge_keys_unique"]
    assert report["all_persisted_claims_in_report"]
    assert report["original_agricultural_claims_promoted"] == 0
