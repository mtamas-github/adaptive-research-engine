"""The report, written from the reloaded corpus (plan §5.4). Never raises an engine error.

Degrades in order: narrative, partial narrative, cited fallback, no-evidence report.
- One writer call when everything fits; otherwise one per criterion, each told what
  was already stated.
- Statements are validated one by one: unknown references and affirmative statements
  resting only on opposing evidence are dropped and counted.
- A group that cannot be sent or written falls back to the cited rendering of its
  evidence. A no-evidence report needs no model call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from research_engine.agents.answers import NarrativeStatement, ResearchNarrative
from research_engine.pipeline.assess import claim_context
from research_engine.pipeline.brief import Brief
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.errors import (
    ConfigError,
    ModelOutputInvalid,
    ProviderUnavailable,
    ResourceLimit,
)
from research_engine.pipeline.extract import reference_date
from research_engine.pipeline.knowledge import EvidenceItem
from research_engine.pipeline.ledger import Purpose
from research_engine.pipeline.outcome import (
    NOT_ASSESSED,
    CriterionState,
    CriterionStatus,
    ReportKind,
)
from research_engine.pipeline.packing import batches
from research_engine.pipeline.policy import PATH_NOT_GRANTED
from research_engine.pipeline.stage import Stage

MAX_ALREADY_STATED = 30


@dataclass(frozen=True)
class Facts:
    """Everything besides evidence the report states plainly."""

    stop: str
    criteria: dict[str, CriterionState]
    searched: list[tuple[str, str]]
    denials: dict[str, str]
    unprocessed_passages: int
    unverified_links: int
    review_reason: str | None = None
    retained_documents: int = 0


@dataclass(frozen=True)
class Report:
    kind: ReportKind
    markdown: str
    rejected: int


@dataclass(frozen=True)
class Line:
    text: str
    cited: list[EvidenceItem]
    qualifications: tuple[str, ...] = ()


@dataclass(frozen=True)
class Section:
    title: str
    lines: list[Line]
    fallback: bool = False


# One claim with one stance, and every verified link that carries it.
type Entry = tuple[EvidenceItem, ...]


def entries(evidence: list[EvidenceItem]) -> list[Entry]:
    """The writer sees each distinct claim once, so it cannot restate it per link."""
    grouped: dict[tuple[str, str], list[EvidenceItem]] = {}
    for item in evidence:
        grouped.setdefault((" ".join(item.claim.split()), item.stance), []).append(item)
    return [tuple(items) for items in grouped.values()]


async def write(stage: Stage, evidence: list[EvidenceItem], facts: Facts) -> Report:
    if not evidence:
        return Report(ReportKind.NO_EVIDENCE, render(stage.brief, [], facts), 0)
    sections: list[Section] = []
    rejected = 0
    stated: list[str] = []
    for group in _groups(stage, entries(evidence)):
        written, dropped = await _write_group(stage, group, stated)
        rejected += dropped
        sections.extend(written)
        stated.extend(line.text for section in written for line in section.lines)
    answered = all(
        s.status is CriterionStatus.ANSWERED and not s.stale for s in facts.criteria.values()
    )
    kind = (
        ReportKind.FALLBACK
        if any(s.fallback for s in sections)
        else ReportKind.NARRATIVE
        if answered
        else ReportKind.PARTIAL_NARRATIVE
    )
    return Report(kind, render(stage.brief, sections, facts), rejected)


def _request(
    brief: Brief, group: list[Entry], stated: list[str], today: str | None = None
) -> dict[str, Any]:
    labels = [f"E{i}" for i in range(1, len(group) + 1)]
    return {
        "question": brief.question,
        "reference_date": today,
        "criteria": [{"id": c.criterion_id, "text": c.text} for c in brief.criteria],
        "evidence": [
            {
                "ref": label,
                "claim": entry[0].claim,
                "stance": entry[0].stance,
                "criterion_ids": list(dict.fromkeys(i for e in entry for i in e.criterion_ids)),
                **claim_context(entry[0]),
            }
            for label, entry in zip(labels, group, strict=True)
        ],
        "already_stated": stated[-MAX_ALREADY_STATED:],
        "refs": dict.fromkeys(labels, "evidence"),
    }


def _groups(stage: Stage, evidence: list[Entry]) -> list[list[Entry]]:
    """All evidence in one request if it fits; otherwise by criterion, then packed."""
    limit = stage.caller.profiles["writer"].max_context_chars
    margin = MAX_ALREADY_STATED * 400  # room for what earlier groups stated
    today = reference_date(stage)
    if len(canonical(_request(stage.brief, evidence, [], today))) <= limit - margin:
        return [evidence]
    groups: list[list[Entry]] = []
    seen: set[Entry] = set()
    for criterion in stage.brief.criteria:
        items = [
            entry
            for entry in evidence
            if any(criterion.criterion_id in e.criterion_ids for e in entry) and entry not in seen
        ]
        seen.update(items)
        packed, oversized = batches(
            items, lambda g: _request(stage.brief, g, [], today), max(limit - margin, 1)
        )
        groups.extend(packed + [[item] for item in oversized])
    return groups


async def _write_group(
    stage: Stage, group: list[Entry], stated: list[str]
) -> tuple[list[Section], int]:
    labels = labelled(group)
    last_rejected: list[int] = [0]
    try:
        result = await stage.caller.call(
            "writer",
            _request(stage.brief, group, stated, reference_date(stage)),
            ResearchNarrative,
            _validator(labels, last_rejected),
            purpose=Purpose.REPORT,
        )
    except (ResourceLimit, ProviderUnavailable, ModelOutputInvalid, ConfigError):
        return [_fallback(group)], last_rejected[0]
    return sections_from(result.value, labels)


def labelled(group: list[Entry]) -> dict[str, Entry]:
    return {f"E{i}": e for i, e in enumerate(group, 1)}


def sections_from(value: ResearchNarrative, labels: dict[str, Entry]) -> tuple[list[Section], int]:
    """The writer's own sections, headings and qualifications, keeping only
    statements bound to supplied evidence. Returns the sections and the number
    of statements rejected."""
    sections: list[Section] = []
    rejected = 0
    for title, accepted, dropped in _by_section(value, labels):
        rejected += len(dropped)
        lines = [
            Line(
                s.text,
                [e for i in dict.fromkeys(s.evidence_ids) for e in labels[i]],
                tuple(q for q in s.qualifications if q.strip()),
            )
            for s in accepted
        ]
        if lines:
            sections.append(Section(title, lines))
    return sections, rejected


def _by_section(
    value: ResearchNarrative, labels: dict[str, Entry]
) -> list[tuple[str, list[NarrativeStatement], list[str]]]:
    out: list[tuple[str, list[NarrativeStatement], list[str]]] = []
    for section in value.sections:
        raw = section if isinstance(section, dict) else section.model_dump()
        if not isinstance(raw, dict):
            out.append(("Findings", [], ["malformed section"]))
            continue
        title = str(raw.get("title") or "Findings").strip() or "Findings"
        accepted: list[NarrativeStatement] = []
        rejected: list[str] = []
        for item in raw.get("statements", []):
            try:
                statement = NarrativeStatement.model_validate(item)
            except ValidationError:
                rejected.append("malformed statement")
                continue
            problem = _problem(statement, labels)
            if problem:
                rejected.append(problem)
            else:
                accepted.append(statement)
        out.append((title, accepted, rejected))
    return out


def _statements(
    value: ResearchNarrative, labels: dict[str, Entry]
) -> tuple[list[NarrativeStatement], list[str]]:
    sections = _by_section(value, labels)
    return [s for _, a, _ in sections for s in a], [r for _, _, d in sections for r in d]


def _problem(statement: NarrativeStatement, labels: dict[str, Entry]) -> str | None:
    unknown = [i for i in statement.evidence_ids if i not in labels]
    if unknown:
        return f"unknown evidence {unknown}"
    cited = [e for i in statement.evidence_ids for e in labels[i]]
    if statement.classification != "contradictory" and all(e.stance == "opposing" for e in cited):
        return "affirmative statement resting only on opposing evidence"
    return None


def _validator(
    labels: dict[str, Entry], last_rejected: list[int]
) -> Callable[[ResearchNarrative], Validation]:
    def validate(value: ResearchNarrative) -> Validation:
        accepted, rejected = _statements(value, labels)
        last_rejected[0] = len(rejected)
        return Validation(accepted=len(accepted), rejected=tuple(rejected))

    return validate


def _fallback(group: list[Entry]) -> Section:
    lines = [
        Line(f"{entry[0].claim} ({entry[0].stance} evidence)", list(entry), _context(entry[0]))
        for entry in group
    ]
    return Section("Cited evidence (not narrated)", lines, fallback=True)


def _context(item: EvidenceItem) -> tuple[str, ...]:
    return tuple(f"{k.replace('_', ' ').capitalize()}: {v}" for k, v in claim_context(item).items())


# --------------------------------------------------------------------------- rendering


def render(brief: Brief, sections: list[Section], facts: Facts) -> str:
    sources: dict[str, int] = {}

    def cite(items: list[EvidenceItem]) -> str:
        numbers = [sources.setdefault(e.url, len(sources) + 1) for e in items]
        return "".join(f"[{n}]" for n in dict.fromkeys(numbers))

    titles = {e.url: e.title for s in sections for line in s.lines for e in line.cited}
    out = [f"# {brief.question}", "", f"Research stopped: {facts.stop}."]
    out += _policy_limit(facts)
    if facts.review_reason:
        out += ["", f"**Review required:** {facts.review_reason}"]
    if not sections:
        out += ["", "No verified evidence is available for this question yet."]
    if sections:
        out += ["", "## Findings"]
    for section in sections:
        out += ["", f"### {section.title}", ""]
        for line in section.lines:
            out.append(f"- {line.text} {cite(line.cited)}".rstrip())
            out += [f"  - {q}" for q in line.qualifications]
    out += ["", "## Criteria", ""]
    for criterion in brief.criteria:
        state = facts.criteria.get(criterion.criterion_id)
        if state is None or state.answer == NOT_ASSESSED:
            out.append(f"- **{criterion.text}**: not assessed; see the findings above")
            continue
        stale = " (stale: evidence changed since this assessment)" if state.stale else ""
        missing = f" Missing: {'; '.join(state.gaps)}" if state.gaps else ""
        out.append(f"- **{criterion.text}**: {state.status.value}{stale}.{missing}")
    if sources:
        out += ["", "## Sources", ""]
        out += [f"{n}. {titles.get(url) or url} — {url}" for url, n in sources.items()]
    out += _appendix(facts)
    return "\n".join(out) + "\n"


def _policy_limit(facts: Facts) -> list[str]:
    """Say so when refused sources, not the stop reason, bounded the research."""
    refused = len(facts.denials)
    if refused <= facts.retained_documents:
        return []
    paths = sum(PATH_NOT_GRANTED in reason for reason in facts.denials.values())
    return [
        "",
        f"**Source permissions limited this research:** {refused} search results were "
        f"refused ({refused - paths} from publishers not reviewed, {paths} outside the "
        f"permitted paths of reviewed publishers), against {facts.retained_documents} "
        'documents retained. See "Sources not used".',
    ]


def _appendix(facts: Facts) -> list[str]:
    out = ["", "## Searches", ""]
    out += [f"- {query} ({language})" for query, language in facts.searched] or ["- none"]
    if facts.denials:
        out += ["", "## Sources not used", ""]
        out += [f"- {url}: {reason}" for url, reason in facts.denials.items()]
    out += [
        "",
        "## Work left",
        "",
        f"- Passages not yet extracted: {facts.unprocessed_passages}",
        f"- Evidence links not yet verified: {facts.unverified_links}",
    ]
    return out
