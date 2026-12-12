"""The report, written from the reloaded corpus (plan §5.4). Never raises an engine error.

Degrades in order: narrative, partial narrative, cited fallback, no-evidence report.
- One writer call when everything fits; it also gives a direct answer and comparison
  tables. Otherwise the evidence is split into parts ordered by source, so a subject
  stays in one part; each part is told it is partial and what was already stated.
  One more writer call then consolidates the parts' statements (by label) into one
  report: a direct answer, merged sections, comparison tables, and duplicates or
  superseded conclusions dropped with the statements that replace them. Statements
  recording conflicting sources are never dropped, and any statement the consolidation leaves out is
  reinstated, so no finding or qualification is lost. If consolidation fails, the
  parts are kept as written.
- Statements are validated one by one: unknown references and affirmative statements
  resting only on opposing evidence are dropped and counted.
- A group that cannot be sent or written falls back to the cited rendering of its
  evidence. A no-evidence report needs no model call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from research_engine.agents.answers import (
    NarrativeStatement,
    NarrativeTable,
    ResearchNarrative,
)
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
from research_engine.pipeline.schemas import ConsolidatedItem, ConsolidatedReport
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
    pending_link_fetches: int = 0
    # Derived research coverage (``investigations.derive_coverage``).
    coverage: str = ""
    # Programme criteria researched by a child: (criterion text, child question, child state).
    delegated: tuple[tuple[str, str, str], ...] = ()
    # Dossier only: child executions of a programme, one line each.
    children: tuple[str, ...] = ()
    # Dossier only: distinct searches run by the project's other executions.
    earlier_searches: int = 0
    # Open gaps of the research plan: (criterion, gap, status, what it waits for).
    outstanding: tuple[tuple[str, str, str, str], ...] = ()
    # Dossier only: each planning of this execution, and proposals refused or waiting.
    planning: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    kind: ReportKind
    markdown: str
    rejected: int
    summary: str = ""
    # How the report was synthesised, and any degradation with its reason (dossier).
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Line:
    text: str
    cited: list[EvidenceItem]
    qualifications: tuple[str, ...] = ()
    classification: str = "verified_fact"


@dataclass(frozen=True)
class Section:
    title: str
    lines: list[Line]
    fallback: bool = False


@dataclass(frozen=True)
class Table:
    title: str
    columns: list[str]
    rows: list[tuple[list[str], list[EvidenceItem]]]


@dataclass
class Narrative:
    """What the writer produced: answer, sections and tables, all bound to evidence."""

    sections: list[Section]
    answer: list[Line] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    rejected: int = 0
    # How it was synthesised (dossier), and why there is no direct answer if so.
    notes: list[str] = field(default_factory=list)
    no_answer: str = ""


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
        empty = Narrative([])
        return Report(
            ReportKind.NO_EVIDENCE,
            render(stage.brief, empty, facts),
            0,
            render_summary(stage.brief, empty, facts),
        )
    groups = _groups(stage, entries(evidence))
    parts: list[Narrative] = []
    stated: list[str] = []
    for number, group in enumerate(groups, 1):
        part = (number, len(groups)) if len(groups) > 1 else None
        written = await _write_group(stage, group, stated, part)
        parts.append(written)
        stated.extend(line.text for section in written.sections for line in section.lines)
    if len(parts) == 1:
        narrative = parts[0]
        narrative.notes.insert(0, "Report written in one writer call.")
    else:
        narrative = await consolidate(stage, parts)
    if not narrative.answer and not narrative.no_answer:
        narrative.no_answer = "the writer gave no direct answer"
    if narrative.no_answer:
        narrative.notes.append(f"Degraded: no direct answer ({narrative.no_answer}).")
    answered = all(
        s.status is CriterionStatus.ANSWERED and not s.stale for s in facts.criteria.values()
    )
    kind = (
        ReportKind.FALLBACK
        if any(s.fallback for s in narrative.sections)
        else ReportKind.NARRATIVE
        if answered
        else ReportKind.PARTIAL_NARRATIVE
    )
    return Report(
        kind,
        render(stage.brief, narrative, facts),
        narrative.rejected,
        render_summary(stage.brief, narrative, facts),
        tuple(narrative.notes),
    )


def _request(
    brief: Brief,
    group: list[Entry],
    stated: list[str],
    today: str | None = None,
    part: tuple[int, int] | None = None,
) -> dict[str, Any]:
    labels = [f"E{i}" for i in range(1, len(group) + 1)]
    request: dict[str, Any] = {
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
    if part:
        request["part"] = {"number": part[0], "of": part[1]}
    return request


def _source_order(entry: Entry) -> tuple[str, str, str]:
    """Host, then path: pages of one publisher and product stay together."""
    url = urlsplit(entry[0].url)
    return (url.hostname or "", url.path, entry[0].url)


def _groups(stage: Stage, evidence: list[Entry]) -> list[list[Entry]]:
    """All evidence in one request if it fits; otherwise parts packed in source
    order, so the evidence about one subject is written together."""
    limit = stage.caller.profiles["writer"].max_context_chars
    margin = MAX_ALREADY_STATED * 400  # room for what earlier groups stated
    today = reference_date(stage)
    if len(canonical(_request(stage.brief, evidence, [], today))) <= limit - margin:
        return [evidence]
    ordered = sorted(evidence, key=_source_order)
    packed, oversized = batches(
        ordered, lambda g: _request(stage.brief, g, [], today, (99, 99)), max(limit - margin, 1)
    )
    return packed + [[item] for item in oversized]


async def _write_group(
    stage: Stage, group: list[Entry], stated: list[str], part: tuple[int, int] | None
) -> Narrative:
    labels = labelled(group)
    last_rejected: list[int] = [0]
    try:
        result = await stage.caller.call(
            "writer",
            _request(stage.brief, group, stated, reference_date(stage), part),
            ResearchNarrative,
            _validator(labels, last_rejected),
            purpose=Purpose.REPORT,
        )
    except (ResourceLimit, ProviderUnavailable, ModelOutputInvalid, ConfigError) as error:
        failed = f"writer call failed ({type(error).__name__}: {error})"
        where = f"part {part[0]} of {part[1]}" if part else "the report"
        return Narrative(
            [_fallback(group)],
            rejected=last_rejected[0],
            notes=[f"Degraded: {where} is listed as cited evidence; {failed}."],
            no_answer="" if part else failed,
        )
    sections, rejected = sections_from(result.value, labels)
    if part:  # a partial view of the evidence: answer and tables come from consolidation
        return Narrative(sections, rejected=rejected)
    answer, dropped = _answer(result.value, labels)
    tables, bad_rows = _tables(result.value, labels)
    return Narrative(sections, answer, tables, rejected + dropped + bad_rows)


def _answer(value: ResearchNarrative, labels: dict[str, Entry]) -> tuple[list[Line], int]:
    lines, rejected = [], 0
    for item in value.answer:
        try:
            statement = NarrativeStatement.model_validate(item)
        except ValidationError:
            rejected += 1
            continue
        if _problem(statement, labels):
            rejected += 1
            continue
        lines.append(_line(statement, labels))
    return lines, rejected


def _tables(value: ResearchNarrative, labels: dict[str, Entry]) -> tuple[list[Table], int]:
    tables, rejected = [], 0
    for raw in value.tables:
        try:
            table = NarrativeTable.model_validate(raw)
        except ValidationError:
            rejected += 1
            continue
        rows = []
        for row in table.rows:
            if any(i not in labels for i in row.evidence_ids):
                rejected += 1
                continue
            cited = [e for i in dict.fromkeys(row.evidence_ids) for e in labels[i]]
            rows.append((_fit(row.cells, len(table.columns)), cited))
        if rows:
            tables.append(Table(table.title, table.columns, rows))
    return tables, rejected


def _fit(cells: list[str], width: int) -> list[str]:
    return (cells + [""] * width)[:width]


def _line(statement: NarrativeStatement, labels: dict[str, Entry]) -> Line:
    return Line(
        statement.text,
        [e for i in dict.fromkeys(statement.evidence_ids) for e in labels[i]],
        tuple(q for q in statement.qualifications if q.strip()),
        statement.classification,
    )


# ------------------------------------------------------------------ consolidation


@dataclass(frozen=True)
class _Statement:
    ref: str
    section: str
    line: Line
    classification: str


async def consolidate(stage: Stage, parts: list[Narrative]) -> Narrative:
    """Merge the parts' statements into one report with one more writer call.

    Bound to the parts' statements by label, so it can reorder, merge and drop but
    never cite anything new. When every statement does not fit one writer request,
    the parts' sections are kept as written and the same call writes only the direct
    answer and comparison tables from statements chosen across all criteria
    (``summary_selection``). Every outcome is recorded in ``notes``; a failure keeps
    the parts as written and says why there is no direct answer.
    """
    appended = Narrative(
        [s for p in parts for s in p.sections],
        rejected=sum(p.rejected for p in parts),
        notes=[n for p in parts for n in p.notes],
    )
    written = [
        (section.title, line)
        for p in parts
        for section in p.sections
        if not section.fallback
        for line in section.lines
    ]
    statements = [
        _Statement(f"S{n}", title, line, line.classification)
        for n, (title, line) in enumerate(written, 1)
    ]
    if len(statements) < 2:
        appended.no_answer = "fewer than two statements were written, so nothing was consolidated"
        return appended
    limit = stage.caller.profiles["writer"].max_context_chars
    request = _consolidation_request(stage, statements)
    summary_only = len(canonical(request)) > limit
    if summary_only:
        chosen = summary_selection(stage, statements, limit)
        if len(chosen) < 2:
            appended.no_answer = (
                "the question and criteria leave no room for statements in one writer request"
            )
            return appended
        request = _consolidation_request(stage, chosen, scope=(len(chosen), len(statements)))
        by_ref = {s.ref: s for s in chosen}
    else:
        by_ref = {s.ref: s for s in statements}
    try:
        result = await stage.caller.call(
            "writer",
            request,
            ConsolidatedReport,
            _consolidation_validator(by_ref),
            purpose=Purpose.REPORT,
        )
    except (ResourceLimit, ProviderUnavailable, ModelOutputInvalid, ConfigError) as error:
        appended.no_answer = f"the consolidation call failed ({type(error).__name__}: {error})"
        appended.notes.append(
            f"Degraded: the {len(parts)} parts are kept as written, not consolidated."
        )
        return appended
    if summary_only:
        # Only the answer and tables are taken; every section stays as written.
        bound = bind_consolidation(
            result.value.model_copy(update={"sections": [], "dropped": []}), by_ref
        )
        appended.answer, appended.tables = bound.answer, bound.tables
        appended.rejected += bound.rejected
        appended.notes.append(
            f"Summary consolidation: all {len(statements)} statements from {len(parts)} parts "
            f"({len(canonical(_consolidation_request(stage, statements)))} characters) exceed "
            f"the writer's request limit ({limit}); the direct answer and comparison tables "
            f"were written from {len(chosen)} statements chosen across all criteria, and the "
            "sections are kept as the parts wrote them."
        )
        return appended
    merged = bind_consolidation(result.value, by_ref)
    fallback = [s for p in parts for s in p.sections if s.fallback]
    merged.sections.extend(fallback)
    merged.rejected += appended.rejected
    merged.notes = [
        *appended.notes,
        f"Consolidated {len(statements)} statements from {len(parts)} parts in one writer call.",
    ]
    return merged


def _consolidation_request(
    stage: Stage, statements: list[_Statement], scope: tuple[int, int] | None = None
) -> dict[str, Any]:
    request: dict[str, Any] = {
        "question": stage.brief.question,
        "reference_date": reference_date(stage),
        "criteria": [{"id": c.criterion_id, "text": c.text} for c in stage.brief.criteria],
        "statements": [
            {
                "ref": s.ref,
                "section": s.section,
                "text": s.line.text,
                "classification": s.classification,
                "qualifications": list(s.line.qualifications),
                **({"criterion_ids": statement_criteria(s)} if scope else {}),
            }
            for s in statements
        ],
        "refs": dict.fromkeys((s.ref for s in statements), "statement"),
    }
    if scope:
        request["scope"] = {"kind": "summary", "statements_shown": scope[0], "of": scope[1]}
    return request


def statement_criteria(statement: _Statement) -> list[str]:
    return list(dict.fromkeys(i for e in statement.line.cited for i in e.criterion_ids))


def summary_selection(stage: Stage, statements: list[_Statement], limit: int) -> list[_Statement]:
    """Statements for a summary consolidation: one criterion at a time in brief order,
    each criterion's statements with the most documents behind them first, while the
    whole request fits ``limit`` characters. Report order is kept."""
    queues = []
    for criterion in stage.brief.criteria:
        own = [s for s in statements if criterion.criterion_id in statement_criteria(s)]
        own.sort(key=lambda s: -len({e.document_id for e in s.line.cited}))
        queues.append(own)
    queues.append([s for s in statements if not statement_criteria(s)])
    chosen: list[_Statement] = []
    taken: set[str] = set()
    total = len(statements)
    while any(queues):
        for queue in queues:
            while queue and queue[0].ref in taken:
                queue.pop(0)
            if not queue:
                continue
            candidate = queue.pop(0)
            trial = sorted([*chosen, candidate], key=lambda s: int(s.ref[1:]))
            request = _consolidation_request(stage, trial, scope=(len(trial), total))
            if len(canonical(request)) <= limit:
                chosen, taken = trial, taken | {candidate.ref}
        queues = [q for q in queues if q]
    return chosen


def bind_consolidation(value: ConsolidatedReport, by_ref: dict[str, _Statement]) -> Narrative:
    """Bind a consolidation to the statements it names.

    - An item naming an unknown statement is dropped (counted as rejected).
    - An item without text keeps its statements as written; with text it merges
      them, citing the union of their evidence and keeping their qualifications
      unless it states its own.
    - A drop is honoured only if the statements replacing it are kept and the
      dropped statement does not record a source conflict (``source_conflict``):
      conflicting sources are never "superseded", while a writer's own conclusion
      drawn from incomplete or wrongly scoped evidence can be.
    - Every statement neither kept nor validly dropped is reinstated under its
      original section title.
    """
    rejected = 0
    used: set[str] = set()

    def lines_for(item: ConsolidatedItem, need_text: bool = False) -> list[Line]:
        nonlocal rejected
        if any(i not in by_ref for i in item.statement_ids) or (need_text and not item.text):
            rejected += 1
            return []
        named = [by_ref[i] for i in dict.fromkeys(item.statement_ids)]
        if not item.text:
            used.update(s.ref for s in named)
            return [s.line for s in named]
        cited = list(dict.fromkeys(e for s in named for e in s.line.cited))
        classification = item.classification or (
            "contradictory"
            if any(s.classification == "contradictory" for s in named)
            else named[0].classification
        )
        if classification != "contradictory" and all(e.stance == "opposing" for e in cited):
            rejected += 1
            return []
        qualifications = (
            tuple(q for q in item.qualifications if q.strip())
            if item.qualifications
            else tuple(dict.fromkeys(q for s in named for q in s.line.qualifications))
        )
        used.update(s.ref for s in named)
        return [Line(item.text, cited, qualifications, classification)]

    answer = [line for item in value.answer for line in lines_for(item, need_text=True)]
    sections: list[Section] = []
    for raw in value.sections:
        lines = [line for item in raw.items for line in lines_for(item)]
        if lines:
            sections.append(Section(raw.title, lines))
    tables: list[Table] = []
    for raw_table in value.tables:
        rows = []
        for row in raw_table.rows:
            if any(i not in by_ref for i in row.statement_ids):
                rejected += 1
                continue
            cited = list(dict.fromkeys(e for i in row.statement_ids for e in by_ref[i].line.cited))
            rows.append((_fit(row.cells, len(raw_table.columns)), cited))
        if rows:
            tables.append(Table(raw_table.title, raw_table.columns, rows))
    dropped = {
        d.statement_id
        for d in value.dropped
        if d.statement_id in by_ref
        and d.statement_id not in used
        and not source_conflict(by_ref[d.statement_id])
        and d.by
        and all(b in used for b in d.by)
    }
    by_title = {section.title: section for section in sections}
    for ref, statement in by_ref.items():
        if ref in used or ref in dropped:
            continue
        target = by_title.get(statement.section)
        if target is None:
            target = Section(statement.section, [])
            sections.append(target)
            by_title[statement.section] = target
        target.lines.append(statement.line)
    return Narrative(sections, answer, tables, rejected)


def source_conflict(statement: _Statement) -> bool:
    """A statement recording conflicting source evidence, which is never dropped.

    Conflict comes from the sources: the statement is classified contradictory and
    cites opposing evidence or evidence from more than one document version. A
    "contradictory" label on a statement resting on one document's supporting
    evidence is the writer's framing, and may be superseded like any conclusion.
    """
    cited = statement.line.cited
    return statement.classification == "contradictory" and (
        any(e.stance == "opposing" for e in cited) or len({e.document_id for e in cited}) > 1
    )


def _consolidation_validator(
    by_ref: dict[str, _Statement],
) -> Callable[[ConsolidatedReport], Validation]:
    def validate(value: ConsolidatedReport) -> Validation:
        items = [i for i in value.answer] + [i for s in value.sections for i in s.items]
        refs = [r for i in items for r in i.statement_ids]
        refs += [r for t in value.tables for row in t.rows for r in row.statement_ids]
        unknown = tuple(f"unknown statement {r}" for r in dict.fromkeys(refs) if r not in by_ref)
        return Validation(accepted=len(items), rejected=unknown)

    return validate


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
        lines = [_line(s, labels) for s in accepted]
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


def render(brief: Brief, narrative: Narrative | list[Section], facts: Facts) -> str:
    """The business report: executive summary first, then the material research
    limitations, comparison tables, findings and sources. Execution details (stop
    reason, searches, refused URLs, work left) are in the dossier (``render_dossier``)."""
    return _render(brief, narrative, facts, summary_only=False)


def render_summary(brief: Brief, narrative: Narrative | list[Section], facts: Facts) -> str:
    """The executive summary alone, with its own source list."""
    return _render(brief, narrative, facts, summary_only=True)


def _render(
    brief: Brief, narrative: Narrative | list[Section], facts: Facts, *, summary_only: bool
) -> str:
    if isinstance(narrative, list):
        narrative = Narrative(narrative)
    sections = narrative.sections
    sources: dict[str, int] = {}

    def cite(items: list[EvidenceItem]) -> str:
        numbers = [sources.setdefault(e.url, len(sources) + 1) for e in items]
        return "".join(f"[{n}]" for n in dict.fromkeys(numbers))

    cited = [e for line in narrative.answer for e in line.cited]
    if not summary_only:
        cited += [e for t in narrative.tables for _, items in t.rows for e in items]
        cited += [e for s in sections for line in s.lines for e in line.cited]
    titles = source_titles(cited)
    out = [f"# {brief.question}"]
    if facts.review_reason:
        out += ["", f"**Review required:** {facts.review_reason}"]
    out += ["", "## Executive summary", ""]
    if not sections and not narrative.answer:
        out.append("No verified evidence is available for this question yet.")
    elif not narrative.answer:
        out.append(
            f"No direct answer was written: {narrative.no_answer or 'none was produced'}. "
            + ("The detailed report lists the findings." if summary_only else "")
            + ("" if summary_only else "The findings below are reported as written.")
        )
    for line in narrative.answer:
        out.append(f"- {line.text} {cite(line.cited)}".rstrip())
        out += [f"  - {q}" for q in line.qualifications]
    out += ["", _coverage_line(brief, facts)] if out[-1] else [_coverage_line(brief, facts)]
    if not summary_only:
        limitations = _limitations(brief, facts)
        if limitations:
            out += ["", "## Research limitations", "", *limitations]
        if facts.outstanding:
            out += ["", "## Outstanding research", "", *_outstanding(facts)]
        for table in narrative.tables:
            out += ["", f"### {table.title}", ""]
            out.append("| " + " | ".join(_cell(c) for c in [*table.columns, "Sources"]) + " |")
            out.append("|" + "---|" * (len(table.columns) + 1))
            for cells, items in table.rows:
                out.append("| " + " | ".join(_cell(c) for c in [*cells, cite(items)]) + " |")
        if sections:
            out += ["", "## Findings"]
        for section in sections:
            out += ["", f"### {section.title}", ""]
            for line in section.lines:
                out.append(f"- {line.text} {cite(line.cited)}".rstrip())
                out += [f"  - {q}" for q in line.qualifications]
    if sources:
        out += ["", "## Sources", ""]
        out += [f"{n}. {titles.get(url) or url} — {url}" for url, n in sources.items()]
    return "\n".join(out) + "\n"


def _coverage_line(brief: Brief, facts: Facts) -> str:
    states = [facts.criteria.get(c.criterion_id) for c in brief.criteria]
    answered = sum(1 for s in states if s and s.status is CriterionStatus.ANSWERED and not s.stale)
    exhausted = sum(1 for s in states if s and s.exhausted)
    line = f"Coverage: {answered} of {len(brief.criteria)} criteria answered"
    if exhausted:
        line += f"; {exhausted} incomplete with no further search value"
    if facts.coverage == "stale":
        line += (
            " (overall: stale — findings from child investigations arrived after the"
            " last assessment, which could not run again within the remaining resources)"
        )
    elif facts.coverage:
        line += f" (overall: {facts.coverage.replace('_', ' ')})"
    return line + "."


def _outstanding(facts: Facts) -> list[str]:
    """Every open gap with what it waits for: the next dependency, task or decision."""
    rows = [
        f"| {_cell(criterion)} | {_cell(gap)} | {status.replace('_', ' ')} | {_cell(waits)} |"
        for criterion, gap, status, waits in facts.outstanding
    ]
    return ["| Criterion | Gap | Status | Waits for |", "|---|---|---|---|", *rows]


def _limitations(brief: Brief, facts: Facts) -> list[str]:
    """What a reader must know to rely on the findings: permission limits, criteria
    not fully answered, and criteria researched by a child investigation."""
    out = [line for line in _policy_limit(facts) if line]
    delegated = {text for text, _, _ in facts.delegated}
    rows = []
    for criterion in brief.criteria:
        state = facts.criteria.get(criterion.criterion_id)
        if state is not None and state.status is CriterionStatus.ANSWERED and not state.stale:
            continue
        if criterion.text in delegated:
            continue
        if state is None or state.answer == NOT_ASSESSED:
            label, gap = "not assessed", ""
        else:
            label = state.status.value + (" (stale)" if state.stale else "")
            gap = state.gaps[0] if state.gaps else state.search_value_reason
        rows.append(f"| {_cell(criterion.text)} | {label} | {_cell(gap) or '—'} |")
    if rows:
        if out:
            out.append("")
        out += ["| Criterion | State | Main gap |", "|---|---|---|", *rows]
    if facts.delegated:
        if out:
            out.append("")
        out += [
            f"- **{_cell(text)}** is researched by the child investigation "
            f"\u201c{_cell(question)}\u201d ({state})."
            for text, question, state in facts.delegated
        ]
    return out


def render_dossier(brief: Brief, facts: Facts, run_lines: list[str]) -> str:
    """Technical execution details, kept out of the business report."""
    out = [f"# Execution dossier: {brief.question}", ""]
    out += [f"- {line}" for line in run_lines]
    if facts.children:
        out += ["", "## Child executions", ""]
        out += [f"- {line}" for line in facts.children]
    if facts.planning:
        out += ["", "## Planning", ""]
        out += [f"- {line}" for line in facts.planning]
    out += _appendix(facts)
    return "\n".join(out) + "\n"


def source_titles(items: list[EvidenceItem]) -> dict[str, str]:
    """One title per source URL: the first one cited, unless it shows decoding
    damage and a later one does not."""
    titles: dict[str, str] = {}
    for item in items:
        current = titles.get(item.url)
        if item.title and (current is None or ("\ufffd" in current and "\ufffd" not in item.title)):
            titles[item.url] = item.title
    return titles


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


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
    out = ["", "## Searches in this execution", ""]
    out += [f"- {query} ({language})" for query, language in facts.searched] or ["- none"]
    if facts.earlier_searches:
        out += [
            "",
            f"Other executions of this project ran {facts.earlier_searches} further distinct "
            "searches (listed in their own dossiers).",
        ]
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
    if facts.pending_link_fetches:
        out.append(f"- Selected links not yet fetched: {facts.pending_link_fetches}")
    return out
