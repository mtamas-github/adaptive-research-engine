"""CI guard (plan §2 rule 10): pipeline tests fake only the external boundary.

Fakes are passed in through ``Deps``. Patching pipeline internals hides exactly
the interactions that failed in live runs, so it is rejected here.
"""

from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
PATCHING = re.compile(r"monkeypatch\.(setattr|setitem|delattr)|mock\.patch|patch\.object|@patch\b")
PIPELINE_TARGET = re.compile(
    r"(monkeypatch\.setattr|patch(\.object)?)\([^)]*research_engine\.pipeline"
)


def test_pipeline_tests_do_not_patch_anything():
    offenders = [
        f"{path.relative_to(TESTS)}:{number}"
        for path in sorted((TESTS / "pipeline").rglob("*.py"))
        if path.name != Path(__file__).name
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if PATCHING.search(line)
    ]
    assert offenders == [], f"Pass fakes through Deps instead of patching: {offenders}"


def test_no_test_patches_pipeline_internals():
    offenders = [
        f"{path.relative_to(TESTS)}:{number}"
        for path in sorted(TESTS.rglob("test_*.py"))
        if path.name != Path(__file__).name
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if PIPELINE_TARGET.search(line)
    ]
    assert offenders == [], f"Do not patch research_engine.pipeline: {offenders}"
