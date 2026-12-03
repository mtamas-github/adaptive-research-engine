"""Historical two-reference writer repair for offline audit of archived responses."""

from typing import Any

from research_engine.agents.answers import FactualSynthesisBatch
from research_engine.providers.diagnostics import SemanticValidationError


def bind_synthesis_references(
    value: FactualSynthesisBatch, context: dict[str, Any]
) -> tuple[FactualSynthesisBatch, list[dict[str, Any]]]:
    """Bind only unique retained support for premises the writer already declared.

    The input remains untouched. This does not infer missing premises, choose
    between alternative sources, repair foreign references or alter a verdict.
    Strict validation must still accept the bound candidate before it is used.
    """
    bound = value.model_copy(deep=True)
    records = {row["id"]: row for row in context["claims"]}
    changes: list[dict[str, Any]] = []

    def bind(item: Any, path: str, *, verified_only: bool) -> None:
        for claim_id in item.claim_ids:
            row = records.get(claim_id)
            if row is None:
                raise SemanticValidationError(
                    "Cannot bind an unknown synthesis premise",
                    path + ".claim_ids",
                    claim_id,
                    sorted(records),
                )
            # Eligibility is projected from persisted permissions and verdicts.
            # Provisional support remains usable only as provisional support.
            provisional = (
                not verified_only
                and row["classification"] == "provisional"
                and item.classification == "provisional"
            )
            supports = {
                link["id"]
                for link in row["evidence"]
                if link["stance"] == "supporting"
                and not link.get("permission_scope_hold")
                and not link.get("policy_scope_hold")
                and link.get("processing_allowed", True)
                and (
                    link["status"] == "verified"
                    or (
                        provisional
                        and link["status"] in {"unsupported", "unverified", "reported_unverified"}
                        and link.get("verification_processing") != "completed"
                        and link.get("verification", {}).get("verified") is not False
                    )
                )
            }
            if supports & set(item.evidence_ids):
                continue
            if len(supports) != 1:
                raise SemanticValidationError(
                    "Missing synthesis support is ambiguous or unavailable",
                    path + ".evidence_ids",
                    {"claim_id": claim_id, "evidence_ids": item.evidence_ids},
                    {"unique_admissible_support_required": sorted(supports)},
                )
            evidence_id = next(iter(supports))
            item.evidence_ids.append(evidence_id)
            changes.append(
                {
                    "field": path + ".evidence_ids",
                    "claim_id": claim_id,
                    "added_evidence_id": evidence_id,
                    "basis": "Unique admissible supporting link for the declared premise",
                }
            )

    for section_index, section in enumerate(bound.sections):
        for statement_index, statement in enumerate(section.statements):
            bind(
                statement,
                f"sections[{section_index}].statements[{statement_index}]",
                verified_only=statement.classification != "provisional",
            )
    for index, note in enumerate(bound.gap_reconciliations):
        bind(note, f"gap_reconciliations[{index}]", verified_only=True)
    return bound, changes
