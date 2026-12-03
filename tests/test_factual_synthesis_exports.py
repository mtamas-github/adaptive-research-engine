"""A consolidated factual artifact replaces linked attempts only in current output."""

from __future__ import annotations

import json
from pathlib import Path

from test_acquisition_controller import controller as controller
from test_continuation_report_scope import report_continuation as report_continuation
from test_retained_continuation_processing import continuation as continuation

from research_engine.services import answers
from research_engine.services.reporting import project_snapshot
from research_engine.services.research_exports import export_research_run


async def test_consolidated_export_retains_attempt_history_and_never_calls_writer(
    report_continuation, tmp_path
):
    c, settings, identifiers, _, coverage = report_continuation
    old_id = next(identifier for identifier in c.knowledge_task_ids if identifier != c.task_id)
    # Existing old attempt report remains an immutable historical artifact.
    source = type(c)(c.engine, c.project_id, c.run_id, old_id)
    await source.checkpoint(
        "acquisition_outcome", {"report": "# Historical attempt only", "coverage": coverage}
    )
    payload = await answers.synthesize_research(c, coverage, allow_model=False)
    assert set(payload["source_task_ids"]) == {str(c.task_id), str(old_id)}
    before = await project_snapshot(c.engine.db, c.project_id)
    root = Path(await export_research_run(c.engine.db, settings, c.run_id, tmp_path / "export"))
    report = (root / "research/research-report.md").read_text()
    assert report.count("# Factual research synthesis") == 1
    assert "# Historical attempt only" not in report
    assert "# Saved fixture report" not in report
    assert all(f"[E:{identifier}]" in report for identifier in identifiers)
    assert "partial; unresolved criteria remain" in report
    history = json.loads((root / "research/report-history.json").read_text())
    assert any(
        "# Historical attempt only" in (root / entry["history_file"]).read_text()
        for entry in history
        if entry.get("history_file")
    )
    assert any(entry.get("consolidated_into") == [str(c.task_id)] for entry in history)
    generation = json.loads((root / "technical/report-generation.json").read_text())
    assert any(row.get("method") == "persisted_factual_synthesis" for row in generation)
    assert await project_snapshot(c.engine.db, c.project_id) == before
