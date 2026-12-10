"""Search intents: what a search is trying to find, and whether that aim progresses.

Deterministic; no model calls, embeddings or classification.

- A proposer (planner or assessor) may give each query an ``intent``: an existing
  intent id (``I-xxxxxx``, as the discovery summary shows it), an existing label, or
  a new short label. An explicit intent is never merged with a different one.
- A query without an intent joins the most similar earlier search's intent only when
  the words overlap enough (Jaccard >= ``JACCARD`` after removing common words,
  years and the ``site:`` operator), the criteria overlap, and the approach is the
  same (broad, or ``site:`` the same site). Otherwise it starts its own intent.
- Two measures per search: *evidence* (verified links from the documents it found,
  for any criterion) and *progress* (verified links for the intent's own
  criteria). A search is productive when it made progress, undecided while a
  document it found is still being processed (or no outcome was recorded), and
  unproductive otherwise.
- Within a run, ``COOL_AFTER`` consecutive unproductive searches cool an intent for
  ``COOL_ROUNDS`` rounds; one more marks it exhausted for the run. A productive
  search resets the count, so a repeatedly productive intent never cools. A new run
  starts every intent active; the history stays visible.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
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

JACCARD = 0.5
LABEL_CHARS = 80
STOP = frozenset(
    """a an and or the of for in on to by with from at as is are be via vs per its it
    this that these those what which who how does do official current new latest""".split()
)
STATES = ("cooling", "exhausted", "active")


def tokens(text: str) -> frozenset[str]:
    text = re.sub(r"\bsite:\S+", " ", text.lower())
    words = re.findall(r"[a-z0-9]+", text)
    return frozenset(w for w in words if w not in STOP and len(w) > 2 and not _year(w))


def _year(word: str) -> bool:
    return len(word) == 4 and word.isdigit() and word[:2] in {"19", "20"}


def _normal(text: str) -> str:
    return " ".join(text.lower().split())


def intent_id(label: str) -> str:
    return "I-" + hashlib.sha256(_normal(label).encode()).hexdigest()[:6]


@dataclass
class Intent:
    id: str
    label: str
    explicit: bool
    site: str | None
    language: str = ""
    criterion_keys: set[str] = field(default_factory=set)
    words: list[frozenset[str]] = field(default_factory=list)
    searches: list[SearchRecord] = field(default_factory=list)


@dataclass
class Intents:
    by_id: dict[str, Intent] = field(default_factory=dict)
    of_search: dict[str, str] = field(default_factory=dict)  # search identity -> intent id

    def match(
        self, text: str, declared: str | None, keys: set[str], language: str = ""
    ) -> str | None:
        """The existing intent a query belongs to, or None for a new one."""
        if declared and declared.strip():
            wanted = declared.strip()
            if wanted in self.by_id:
                return wanted
            for intent in self.by_id.values():
                if intent.explicit and _normal(intent.label) == _normal(wanted):
                    return intent.id
            return None
        words, site = tokens(text), site_of(text)
        best: tuple[float, str] | None = None
        for intent in self.by_id.values():
            if intent.site != site or intent.language != language:
                continue  # a different approach or language is a different intent
            if keys and intent.criterion_keys and not keys & intent.criterion_keys:
                continue
            score = max((_jaccard(words, w) for w in intent.words), default=0.0)
            if score >= JACCARD and (best is None or score > best[0]):
                best = (score, intent.id)
        return best[1] if best else None

    def new_id(self, text: str, declared: str | None) -> str:
        label = (declared or text).strip()
        return label if label.startswith("I-") and len(label) == 8 else intent_id(label)

    def new_query_id(self, text: str, declared: str | None, language: str, keys: set[str]) -> str:
        """Id a new intent gets: an undeclared one is per language and criteria."""
        if declared:
            return self.new_id(text, declared)
        return intent_id(f"{language}:{','.join(sorted(keys))}:{text}")


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def keys_of(brief: Brief, criterion_ids: tuple[str, ...]) -> set[str]:
    by_id = {c.criterion_id: criterion_key(c) for c in brief.criteria}
    return {by_id[i] for i in criterion_ids if i in by_id}


def record_keys(brief: Brief, record: SearchRecord) -> set[str]:
    return set(record.criterion_keys) or keys_of(brief, record.criterion_ids)


def resolve(history: History, brief: Brief) -> Intents:
    intents = Intents()
    for record in sorted(history.searches, key=lambda r: r.at):
        keys = record_keys(brief, record)
        found = intents.match(record.query, record.intent, keys, record.language)
        if found is None:
            found = intents.new_query_id(record.query, record.intent, record.language, keys)
            intents.by_id.setdefault(
                found,
                Intent(
                    id=found,
                    label=(record.intent or record.query).strip()[:LABEL_CHARS],
                    explicit=bool(record.intent),
                    site=site_of(record.query),
                    language=record.language,
                ),
            )
        intent = intents.by_id[found]
        intent.criterion_keys |= keys
        intent.words.append(tokens(record.query))
        intent.searches.append(record)
        intents.of_search[record.identity] = found
    return intents


def outcome(history: History, record: SearchRecord, keys: set[str]) -> str:
    """productive, undecided or unproductive (see the module notes)."""
    documents = [d for d in history.documents if d.found_by == record.identity]
    for document in documents:
        if (set(document.evidence_keys) & keys) if keys else document.evidence:
            return "productive"
    if record.outcome is None or any(d.pending and d.readable_chars for d in documents):
        return "undecided"
    return "unproductive"


def states(history: History, intents: Intents, run_id: uuid.UUID | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for intent in intents.by_id.values():
        streak, last = 0, None
        for record in intent.searches:
            if record.run_id != run_id:
                continue
            verdict = outcome(history, record, intent.criterion_keys)
            if verdict == "productive":
                streak, last = 0, None
            elif verdict == "unproductive":
                streak, last = streak + 1, record.at
        if streak > COOL_AFTER:
            result[intent.id] = "exhausted"
        elif (
            streak == COOL_AFTER
            and last is not None
            and run_id is not None
            and history.rounds_since(run_id, last) < COOL_ROUNDS
        ):
            result[intent.id] = "cooling"
        else:
            result[intent.id] = "active"
    return result


def streaks(history: History, intents: Intents, run_id: uuid.UUID | None) -> dict[str, int]:
    result: dict[str, int] = {}
    for intent in intents.by_id.values():
        streak = 0
        for record in intent.searches:
            if record.run_id == run_id:
                verdict = outcome(history, record, intent.criterion_keys)
                streak = 0 if verdict == "productive" else streak + (verdict == "unproductive")
        result[intent.id] = streak
    return result


def intent_entries(
    history: History, brief: Brief, run_id: uuid.UUID | None
) -> list[dict[str, Any]]:
    """The summary's intent list: cooling and exhausted first, then the busiest."""
    intents = resolve(history, brief)
    state = states(history, intents, run_id)
    streak = streaks(history, intents, run_id)
    ids = {criterion_key(c): c.criterion_id for c in brief.criteria}
    rows = []
    for intent in intents.by_id.values():
        found = [d for r in intent.searches for d in history.documents if d.found_by == r.identity]
        keys = intent.criterion_keys
        row: dict[str, Any] = {
            "id": intent.id,
            "label": intent.label,
            "explicit": intent.explicit,
            "criteria": sorted(ids[k] for k in keys if k in ids),
            "searches": len(intent.searches),
            "this_run": sum(r.run_id == run_id for r in intent.searches),
            "new_documents": sum(d.readable_chars > 0 for d in found),
            "evidence": sum(d.evidence for d in found),
            "progress": sum(len([k for k in d.evidence_keys if k in keys]) for d in found)
            if keys
            else sum(d.evidence for d in found),
            "unproductive_streak": streak[intent.id],
            "state": state[intent.id],
            "recent": [r.query for r in intent.searches[-2:]],
        }
        rows.append(row)
    rows.sort(key=lambda r: (STATES.index(r["state"]), -r["searches"], r["id"]))
    return rows
