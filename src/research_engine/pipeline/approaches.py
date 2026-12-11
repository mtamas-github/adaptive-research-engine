"""Search approaches: how searches serving one gap are grouped, so an unproductive
approach is not repeated. Deterministic; no model calls, labels or word matching.

- An approach is the gaps a search served (code-owned identities from
  ``pipeline.work``; for searches recorded without gaps, the criteria they served),
  its kind (broad, or ``site:`` one host) and its language. Searches for different
  gaps are different approaches however alike their words.
- A search is productive when a document it fetched yielded verified evidence for
  the criteria it served, undecided while such a document is still being processed
  (or no outcome was recorded), and unproductive otherwise.
- Within a run, ``COOL_AFTER`` consecutive unproductive searches cool an approach
  for ``COOL_ROUNDS`` rounds; one more exhausts it for the run. A productive search
  resets the count, so repeatedly productive research never cools. A new run starts
  every approach active; the history stays visible.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from research_engine.pipeline.brief import Brief
from research_engine.pipeline.corpus import criterion_key
from research_engine.pipeline.outcomes import (
    COOL_AFTER,
    COOL_ROUNDS,
    History,
    SearchRecord,
    site_of,
)


def keys_of(brief: Brief, criterion_ids: Iterable[str]) -> set[str]:
    by_id = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    return {by_id[i] for i in criterion_ids if i in by_id}


def record_keys(brief: Brief, record: SearchRecord) -> set[str]:
    return set(record.criterion_keys) or keys_of(brief, record.criterion_ids)


def approach(gap_ids: Iterable[str], keys: Iterable[str], text: str, language: str) -> str:
    target = ",".join(sorted(gap_ids)) or "criteria:" + ",".join(sorted(keys))
    return f"{target}|{site_of(text) or 'broad'}|{language}"


def of_record(brief: Brief, record: SearchRecord) -> str:
    return approach(record.gap_ids, record_keys(brief, record), record.query, record.language)


def outcome(history: History, record: SearchRecord, keys: set[str]) -> str:
    """productive, undecided or unproductive (see the module notes)."""
    documents = [d for d in history.documents if d.found_by == record.identity]
    for document in documents:
        if (set(document.evidence_keys) & keys) if keys else document.evidence:
            return "productive"
    if record.outcome is None or any(d.pending and d.readable_chars for d in documents):
        return "undecided"
    return "unproductive"


def states(history: History, brief: Brief, run_id: uuid.UUID | None) -> dict[str, str]:
    """active, cooling or exhausted per approach searched in ``run_id``."""
    streak: dict[str, int] = {}
    last: dict[str, Any] = {}
    for record in sorted(history.searches, key=lambda r: r.at):
        if record.run_id != run_id:
            continue
        key = of_record(brief, record)
        verdict = outcome(history, record, record_keys(brief, record))
        if verdict == "productive":
            streak[key], last[key] = 0, None
        elif verdict == "unproductive":
            streak[key], last[key] = streak.get(key, 0) + 1, record.at
        else:
            streak.setdefault(key, 0)
    result: dict[str, str] = {}
    for key, count in streak.items():
        if count > COOL_AFTER:
            result[key] = "exhausted"
        elif (
            count == COOL_AFTER
            and last.get(key) is not None
            and run_id is not None
            and history.rounds_since(run_id, last[key]) < COOL_ROUNDS
        ):
            result[key] = "cooling"
        else:
            result[key] = "active"
    return result


def attempts(
    history: History, brief: Brief, run_id: uuid.UUID | None, gap: str
) -> list[dict[str, Any]]:
    """What searching for one gap has achieved, per approach, for the planner."""
    current = states(history, brief, run_id)
    rows: dict[str, dict[str, Any]] = {}
    for record in history.searches:
        if gap not in record.gap_ids:
            continue
        key = of_record(brief, record)
        found = [d for d in history.documents if d.found_by == record.identity]
        row = rows.setdefault(
            key,
            {
                "kind": f"site:{record.site}" if record.site else "broad",
                "language": record.language,
                "searches": [],
                "new_documents": 0,
                "evidence": 0,
                "state": current.get(key, "active"),
            },
        )
        row["searches"].append(record.query)
        row["new_documents"] += sum(d.readable_chars > 0 for d in found)
        row["evidence"] += sum(d.evidence for d in found)
    return list(rows.values())
