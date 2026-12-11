"""Verify pending evidence links against their passages (plan §4.2 step 1).

A link is verified only when the verifier confirms support, jurisdiction, scope
and time; otherwise it is rejected with the verdict kept. Links that cannot be
sent, or that the verifier cannot answer even after the correction, are marked
``unverifiable`` rather than left pending.

Each link carries its passage, its document's metadata (D1, …) and the structural
context in force at the passage (C1, …), quoted from the same document version with
the locators it came from. The verdict names the context it relied on; the context
offered and relied on is kept with the verdict.

Evidence sets. A claim the extractor cited to several passages of one document
version (for example a table whose rows continue across passages) is offered as an
evidence set (S1, …) as well as link by link. Each link's verdict classifies its
passage: ``independent`` (establishes the whole claim alone), ``collective``
(establishes it only together with the set), ``partial``, ``contradicts`` or
``insufficient``. The set verdict says whether the passages together establish the
claim and which links are needed. A link is verified when its passage establishes
the claim alone, or when it is one of the needed links of a set that establishes it
together; every passage keeps its own reference, document version and hash. Sets
are bounded (``MAX_SET`` passages), never span documents or stances, and a set too
large to send is verified link by link. When a claim's set cannot be judged whole
(more passages than ``MAX_SET``, or too large to send), a link that does not stand
alone is marked ``unverifiable`` with the reason, not rejected: the complete
evidence was never evaluated. A contradiction is still a rejection.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from research_engine.agents.evidence import EvidenceVerdict, SetVerdict, VerificationChoices
from research_engine.pipeline.caller import Validation, canonical
from research_engine.pipeline.context import Labelled, source_context
from research_engine.pipeline.corpus import LinkRow
from research_engine.pipeline.errors import ModelOutputInvalid
from research_engine.pipeline.packing import batches
from research_engine.pipeline.stage import Stage

MAX_SET = 6  # passages in one evidence set

# A unit is one link, or the links of one evidence set (same claim, stance and version).
type Unit = tuple[LinkRow, ...]


@dataclass
class VerifySummary:
    verified: int = 0
    rejected: int = 0
    unverifiable: int = 0
    unanswered: int = 0
    collective: int = 0  # verified only as part of an evidence set


@dataclass
class _Labels:
    links: dict[str, LinkRow] = field(default_factory=dict)
    sets: dict[str, list[str]] = field(default_factory=dict)  # S label -> E labels
    set_of: dict[str, str] = field(default_factory=dict)  # E label -> S label


def units(links: list[LinkRow]) -> list[Unit]:
    """Group a claim's supporting links on one document version into evidence sets.

    Order follows the first link of each unit; a set's links are in passage order.
    Groups larger than ``MAX_SET`` are split into consecutive sets.
    """
    grouped: dict[tuple[Any, ...], list[LinkRow]] = {}
    order: list[tuple[Any, ...]] = []
    for link in links:
        collective = link.stance == "supporting" and link.claim_id is not None and link.document_id
        key = ("set", link.claim_id, link.document_id) if collective else ("link", link.evidence_id)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(link)
    out: list[Unit] = []
    for key in order:
        members = sorted(grouped[key], key=lambda link: link.start)
        out.extend(tuple(members[i : i + MAX_SET]) for i in range(0, len(members), MAX_SET))
    return out


INCOMPLETE_SET = (
    "evidence set not evaluated whole (more passages than the set limit, or too large "
    "for the verifier context); not supported on the part seen, not a rejection"
)


def partial_views(links: list[LinkRow]) -> set[Any]:
    """Evidence ids of links whose claim cites more than ``MAX_SET`` passages of one
    version: each of its sets shows only part of the cited evidence."""
    counts: dict[tuple[Any, Any], list[Any]] = {}
    for link in links:
        if link.stance == "supporting" and link.claim_id is not None and link.document_id:
            counts.setdefault((link.claim_id, link.document_id), []).append(link.evidence_id)
    return {e for ids in counts.values() if len(ids) > MAX_SET for e in ids}


def _label(group: list[Unit]) -> _Labels:
    labels = _Labels()
    for unit in group:
        refs = []
        for link in unit:
            ref = f"E{len(labels.links) + 1}"
            labels.links[ref] = link
            refs.append(ref)
        if len(unit) > 1:
            set_ref = f"S{len(labels.sets) + 1}"
            labels.sets[set_ref] = refs
            labels.set_of.update(dict.fromkeys(refs, set_ref))
    return labels


async def verify(stage: Stage) -> VerifySummary:
    summary = VerifySummary()
    pending = await stage.corpus.pending_links(stage.brief.project_id, stage.scope_keys)
    sources = await source_context(
        stage.corpus.db,
        stage.brief.project_id,
        [link.passage_id for link in pending if link.passage_id],
    )

    def wire_for(group: list[Unit]) -> Labelled:
        return sources.wire([link.passage_id for u in group for link in u if link.passage_id])

    def build(group: list[Unit]) -> dict[str, Any]:
        labels = _label(group)
        wire = wire_for(group)
        links = []
        for ref, link in labels.links.items():
            document, context = (
                wire.passage_refs.get(link.passage_id, (None, []))
                if link.passage_id
                else (None, [])
            )
            entry: dict[str, Any] = {
                "ref": ref,
                "claim": link.claim,
                "stance": link.stance,
                "document": document,
                "locator": link.locator,
                "context": context,
                "passage": link.passage,
            }
            if ref in labels.set_of:
                entry["set"] = labels.set_of[ref]
            links.append(entry)
        request: dict[str, Any] = {
            "documents": wire.blocks,
            "context": wire.context,
            "links": links,
        }
        if labels.sets:
            request["sets"] = [
                {"ref": s, "claim": labels.links[refs[0]].claim, "links": refs}
                for s, refs in labels.sets.items()
            ]
        request["refs"] = {
            **dict.fromkeys(labels.links, "evidence"),
            **dict.fromkeys(labels.sets, "evidence_set"),
            **wire.refs(),
        }
        return request

    limit = stage.caller.profiles["verifier"].max_context_chars
    # Links whose evidence set cannot be judged whole (more than MAX_SET passages, or
    # too large for the verifier context): an unsupported outcome on a partial view
    # is "unverifiable", never a factual rejection.
    incomplete = partial_views(pending)
    queue: list[Unit] = []
    for unit in units(pending):
        # A set too large to send whole is verified link by link.
        if len(unit) > 1 and len(canonical(build([unit]))) > limit:
            queue.extend((link,) for link in unit)
            incomplete.update(link.evidence_id for link in unit)
        else:
            queue.append(unit)
    groups, oversized = batches(queue, build, limit)
    await _unverifiable(
        stage, [link for u in oversized for link in u], "link exceeds verifier context", summary
    )
    for group in groups:
        labels = _label(group)
        wire = wire_for(group)
        offered = {
            ref: wire.passage_refs[link.passage_id][1]
            if link.passage_id in wire.passage_refs
            else []
            for ref, link in labels.links.items()
        }
        try:
            result = await stage.caller.call(
                "verifier", build(group), VerificationChoices, _validator(offered, labels)
            )
        except ModelOutputInvalid:
            await _unverifiable(
                stage, list(labels.links.values()), "verifier output unusable", summary
            )
            continue
        verdicts = {v.evidence_id: v for v in result.value.verdicts if _problem(v, offered) is None}
        sets = {s.set_id: s for s in result.value.sets if _set_problem(s, labels) is None}
        outcomes = {
            ref: decide(ref, verdict, sets.get(labels.set_of.get(ref, "")))
            for ref, verdict in verdicts.items()
        }
        outcomes = _complete_sets(outcomes, sets)
        decided: dict[Any, tuple[bool, dict[str, Any]]] = {}
        unjudged: dict[Any, tuple[bool, dict[str, Any]]] = {}
        for ref, (passed, how) in outcomes.items():
            evidence_id = labels.links[ref].evidence_id
            set_verdict = sets.get(labels.set_of.get(ref, ""))
            detail = _detail(verdicts[ref], offered[ref], wire)
            detail["support_basis"] = how
            if set_verdict is not None:
                detail["evidence_set"] = _set_record(set_verdict, labels)
            if not passed and evidence_id in incomplete and how != "contradicts":
                detail["unverifiable"] = INCOMPLETE_SET
                unjudged[evidence_id] = (False, detail)
                continue
            decided[evidence_id] = (passed, detail)
            summary.collective += passed and how == "collective"
        await stage.corpus.save_verdicts(stage.brief.project_id, decided, run=stage.run)
        if unjudged:
            await stage.corpus.save_verdicts(
                stage.brief.project_id, unjudged, run=stage.run, status_if_rejected="unverifiable"
            )
        summary.verified += sum(passed for passed, _ in decided.values())
        summary.rejected += sum(not passed for passed, _ in decided.values())
        summary.unverifiable += len(unjudged)
        summary.unanswered += len(labels.links) - len(decided) - len(unjudged)
    return summary


def decide(ref: str, verdict: EvidenceVerdict, set_verdict: SetVerdict | None) -> tuple[bool, str]:
    """Whether a link is verified, and on what basis.

    - independent: its passage (with its context) establishes the whole claim alone;
    - collective: its set establishes the claim together, and this link is one of
      the passages the set verdict says are needed;
    - partial, contradicts, insufficient: rejected, with the classification kept.
    """
    alone = _passes(verdict) and verdict.support in (None, "independent")
    if alone:
        return True, "independent"
    if (
        set_verdict is not None
        and set_verdict.supported
        and set_verdict.jurisdiction_matches
        and set_verdict.scope_matches
        and set_verdict.time_matches
        and ref in set_verdict.evidence_ids
        and verdict.support in ("collective", "partial", "independent")
    ):
        return True, "collective"
    if verdict.support == "contradicts":
        return False, "contradicts"
    if verdict.support in ("collective", "partial"):
        return False, "partial"
    return False, "insufficient"


def _complete_sets(
    outcomes: dict[str, tuple[bool, str]], sets: dict[str, SetVerdict]
) -> dict[str, tuple[bool, str]]:
    """Collective support stands only when every link the set needs has passed.

    A needed link that was rejected or left unanswered withdraws the collective
    support of its set-mates (they are rejected as ``set_incomplete``).
    """
    out = dict(outcomes)
    for verdict in sets.values():
        needed = set(verdict.evidence_ids)
        if all(out.get(ref, (False, ""))[0] for ref in needed):
            continue
        for ref in needed:
            if out.get(ref, (False, ""))[1] == "collective":
                out[ref] = (False, "set_incomplete")
    return out


def _validator(
    offered: dict[str, list[str]], labels: _Labels
) -> Callable[[VerificationChoices], Validation]:
    def validate(value: VerificationChoices) -> Validation:
        problems = [_problem(v, offered) for v in value.verdicts]
        problems += [_set_problem(s, labels) for s in value.sets]
        rejected = tuple(p for p in problems if p)
        return Validation(accepted=len(problems) - len(rejected), rejected=rejected)

    return validate


def _problem(verdict: EvidenceVerdict, offered: dict[str, list[str]]) -> str | None:
    if verdict.evidence_id not in offered:
        return verdict.evidence_id
    foreign = [c for c in verdict.context_refs if c not in offered[verdict.evidence_id]]
    if foreign:
        return f"{verdict.evidence_id}: context {foreign} was not offered with this link"
    return None


def _set_problem(verdict: SetVerdict, labels: _Labels) -> str | None:
    if verdict.set_id not in labels.sets:
        return f"unknown evidence set {verdict.set_id}"
    foreign = [e for e in verdict.evidence_ids if e not in labels.sets[verdict.set_id]]
    if foreign:
        return f"{verdict.set_id}: links {foreign} are not in this set"
    if verdict.supported and not verdict.evidence_ids:
        return f"{verdict.set_id}: a supported set must name the links it needs"
    return None


def _set_record(verdict: SetVerdict, labels: _Labels) -> dict[str, Any]:
    """The set and the links it needed, by evidence id, with the set verdict."""
    members = labels.sets[verdict.set_id]
    return {
        "members": [str(labels.links[e].evidence_id) for e in members],
        "needed": [str(labels.links[e].evidence_id) for e in dict.fromkeys(verdict.evidence_ids)],
        "passages": [str(labels.links[e].passage_id) for e in members],
        "supported": verdict.supported,
        "jurisdiction_matches": verdict.jurisdiction_matches,
        "scope_matches": verdict.scope_matches,
        "time_matches": verdict.time_matches,
        "rationale": verdict.rationale,
    }


def _detail(verdict: EvidenceVerdict, offered: list[str], wire: Labelled) -> dict[str, Any]:
    detail = verdict.model_dump(mode="json")
    if offered:
        detail["context_offered"] = [wire.by_ref[c].record() for c in offered]
        detail["context_relied_on"] = [
            wire.by_ref[c].record() for c in dict.fromkeys(verdict.context_refs)
        ]
    return detail


def _passes(verdict: EvidenceVerdict) -> bool:
    return (
        verdict.supported
        and verdict.jurisdiction_matches
        and verdict.scope_matches
        and verdict.time_matches
    )


async def _unverifiable(
    stage: Stage, links: list[LinkRow], reason: str, summary: VerifySummary
) -> None:
    if not links:
        return
    await stage.corpus.save_verdicts(
        stage.brief.project_id,
        {link.evidence_id: (False, {"unverifiable": reason}) for link in links},
        run=stage.run,
        status_if_rejected="unverifiable",
    )
    summary.unverifiable += len(links)
