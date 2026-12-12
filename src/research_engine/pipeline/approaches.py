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
  every approach active; the history stays visible, with the state each approach
  had right after it was last tried in an earlier run (``ended``; for a ``site:``
  approach also its site's cooling, ``sites_ended``). Searches carried from an
  earlier run's plan are held to that state (``discovery.carried_held``): an
  approach that was cooling or exhausted is planned again, not resumed unseen.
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
    search_entry,
    site_of,
    unproductive_sites,
)

OUTCOME_FIELDS = (
    ("new_documents", "new documents"),
    ("evidence", "evidence"),
    ("already_known", "already known"),
    ("refused", "refused"),
    ("failed", "failed"),
    ("unreadable", "unreadable"),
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


def ended(history: History, brief: Brief, run_id: uuid.UUID | None) -> dict[str, str]:
    """Each approach's state right after its latest search in a run other than
    ``run_id``: the same count as ``states`` (consecutive unproductive searches in
    that run), without the rounds that later let a cooling lapse."""
    streak: dict[str, tuple[uuid.UUID, int]] = {}
    for record in sorted(history.searches, key=lambda r: r.at):
        if record.run_id == run_id:
            continue
        key = of_record(brief, record)
        run, count = streak.get(key, (record.run_id, 0))
        count = count if run == record.run_id else 0
        verdict = outcome(history, record, record_keys(brief, record))
        count = 0 if verdict == "productive" else count + (verdict == "unproductive")
        streak[key] = (record.run_id, count)
    return {
        key: "exhausted" if n > COOL_AFTER else "cooling" if n == COOL_AFTER else "active"
        for key, (_, n) in streak.items()
    }


def sites_ended(history: History, run_id: uuid.UUID | None) -> set[str]:
    """Sites whose ``site:`` searches were cooling right after they were last tried
    in a run other than ``run_id``: ``COOL_AFTER`` or more in that run added nothing
    readable (``outcomes.cooling``, without the rounds that later let it lapse)."""
    last = {
        r.site: r.run_id
        for r in sorted(history.searches, key=lambda r: r.at)
        if r.site and r.run_id != run_id
    }
    by_run = {run: unproductive_sites(history, run) for run in set(last.values())}
    return {site for site, run in last.items() if len(by_run[run].get(site, ())) >= COOL_AFTER}


def line(history: History, record: SearchRecord, run_id: uuid.UUID | None) -> str:
    """One search and what it achieved, compactly: ``query [en]: 2 new documents, 3
    evidence``. History for the planner; never evidence."""
    entry = search_entry(history, record, run_id)
    if entry.get("outcome") == "not recorded":
        result = "outcome not recorded"
    else:
        parts = [f"{entry[k]} {label}" for k, label in OUTCOME_FIELDS if entry.get(k)]
        result = ", ".join(parts) or ("no results" if not record.hits else "nothing new")
    return f"{record.query} [{record.language}]: {result}"


def criterion_history(
    history: History,
    brief: Brief,
    run_id: uuid.UUID | None,
    criteria: Iterable[str],
    shown_gaps: Iterable[str],
) -> dict[str, list[str]]:
    """Earlier searches for each of ``criteria`` (ids), newest first, from every run of
    the project: the searches a gap's approaches do not already show. A search
    serving several criteria is listed under the first of them."""
    keys = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    wanted = [c for c in criteria if c in keys]
    shown = set(shown_gaps)
    result: dict[str, list[str]] = {c: [] for c in wanted}
    for record in sorted(history.searches, key=lambda r: r.at, reverse=True):
        if shown & set(record.gap_ids):
            continue
        served = record_keys(brief, record)
        owner = next((c for c in wanted if keys[c] in served), None)
        if owner is not None:
            result[owner].append(line(history, record, run_id))
    return {c: lines for c, lines in result.items() if lines}


def attempts(
    history: History,
    brief: Brief,
    run_id: uuid.UUID | None,
    gap: str,
    lineage: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """What searching for one gap (and the broader gaps it was divided from) has
    achieved, per approach, for the planner."""
    current = states(history, brief, run_id)
    earlier = ended(history, brief, run_id)
    cooled = sites_ended(history, run_id)
    rows: dict[str, dict[str, Any]] = {}
    own = {gap, *lineage}
    for record in history.searches:
        if not own & set(record.gap_ids):
            continue
        key = of_record(brief, record)
        found = [d for d in history.documents if d.found_by == record.identity]
        before = earlier.get(key, "active")
        if before == "active" and record.site in cooled:
            before = "cooling"
        row = rows.setdefault(
            key,
            {
                "kind": f"site:{record.site}" if record.site else "broad",
                "language": record.language,
                "searches": [],
                "new_documents": 0,
                "evidence": 0,
                "state": current.get(key, "active"),
                **({"earlier_state": before} if key not in current and before != "active" else {}),
            },
        )
        row["searches"].append(record.query)
        row["new_documents"] += sum(d.readable_chars > 0 for d in found)
        row["evidence"] += sum(d.evidence for d in found)
    return list(rows.values())
