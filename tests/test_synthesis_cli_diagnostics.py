"""The synthesis CLI exposes a rejected output's cause without dumping research."""

from decimal import Decimal

from test_canonical_operations import seed

from research_engine import cli
from research_engine.workflow.engine import Engine


async def test_partial_synthesis_cli_shows_original_validation_and_resource_blocker(
    database, project, settings, monkeypatch, capsys
):
    def forbidden(*args, **kwargs):
        raise AssertionError("No provider call is needed for diagnostic rendering")

    _, run, task = await seed(database, project, settings, monkeypatch, forbidden, retries=0)
    monkeypatch.setattr(cli, "Settings", lambda: settings)

    async def result(*args, **kwargs):
        return {
            "paid_calls": 1,
            "result": {
                "synthesis_status": "partial_consolidation",
                "deferred_batches": [
                    {
                        "reason": "Every synthesis premise needs its own source reference; correction blocked: Task allocation cannot cover the next bounded provider operation"
                    }
                ],
                "report": "PRIVATE RESEARCH NARRATIVE",
            },
        }

    monkeypatch.setattr(Engine, "synthesize_only", result)
    await cli.factual_synthesis_command(
        str(run.id),
        str(task.id),
        "terra_medium",
        Decimal(".12"),
        8192,
        60000,
        Decimal(".12"),
        True,
        "fixture-proposal",
        None,
    )
    output = capsys.readouterr().out
    assert "partial_consolidation" in output
    assert "Every synthesis premise needs its own source reference" in output
    assert "correction blocked" in output
    assert "PRIVATE RESEARCH NARRATIVE" not in output
