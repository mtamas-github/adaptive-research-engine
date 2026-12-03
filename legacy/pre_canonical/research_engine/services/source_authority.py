"""Conservative document identity and evidence-target checks.

A primary hosting domain is a discovery hint, not proof of authorship, licence,
claim truth or jurisdiction. These deterministic checks only select candidates
for the independent verifier; they never approve permissions or evidence.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit


def _fold(value: str) -> str:
    return " ".join(
        "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))
        .casefold()
        .split()
    )


def document_authority(source: Any, document: Any, passages: Iterable[Any]) -> dict[str, Any]:
    """Inspect retained frontmatter without changing text, source policy or history.

    The positive result remains a *candidate*. In particular, regulator approval
    of a prospectus is not regulator authorship or an endorsement of its claims.
    Unknown authorship is explicit rather than inherited from a hosting domain.
    """
    permission = document.provenance.get("permission") or {}
    rows = sorted(
        (p for p in passages if p.acquisition_document_id == document.id and p.text is not None),
        key=lambda p: p.start_offset,
    )
    frontmatter = "".join(p.text for p in rows if p.start_offset < 12000)[:12000]
    text = _fold(frontmatter)
    title = _fold(source.title or "")
    basis = _fold(permission.get("permission_basis", ""))
    declared = permission.get("authority", source.provenance.get("authority", "unknown"))
    origin = document.provenance.get("origin", "external")
    result: dict[str, Any] = {
        "hosting_domain": urlsplit(source.canonical_url).hostname,
        "registry_authority_candidate": declared,
        "document_authorship": "unresolved",
        "authorship_basis": [],
        "policy_scope_review_required": False,
        "independent_verification_required": True,
    }
    if origin == "imported":
        result["document_authorship"] = "imported_background"
        return result

    # Offering frontmatter is document-level evidence of issuer authorship.
    # Mere mentions of prospectuses in legislation/guidance do not trigger it.
    offering = bool(
        re.search(r"\b(?:base prospectus|prospectus de baza|alaptajekoztato)\b", text)
        and re.search(
            r"\b(?:the issuer|note programme|notes will be|offered notes|under this programme|"
            r"incorporated as a limited liability company)\b",
            text,
        )
    )
    if offering:
        result["document_authorship"] = "third_party_issuer_original"
        result["authorship_basis"] = [
            "issuer/offer identification in retained document frontmatter"
        ]
        scoped_policy = any(
            phrase in basis
            for phrase in (
                "exclude third-party",
                "exclude restricted",
                "permission records only",
                "official individual legal texts",
                "eu-owned",
                "esma-owned",
                "asf-owned",
            )
        )
        restriction = bool(
            re.search(
                r"(?:may not be reproduced|reproduction .*unauthori[sz]ed|"
                r"may not be forwarded or distributed|all rights reserved)",
                text,
            )
        )
        result["policy_scope_review_required"] = scoped_policy or restriction
        if scoped_policy:
            result["policy_scope_reason"] = (
                "Issuer prospectus is outside the reviewed official-original/public-permission-record policy; "
                "a regulator hosting or approving it does not clear third-party rights"
            )
        if restriction:
            result["document_restriction_detected"] = True
            result["policy_scope_reason"] = (
                "Retained frontmatter restricts reproduction/distribution; no additional processing or "
                "quotation may rely on the host-domain permission"
            )
        return result

    legal_identity = bool(
        re.search(
            r"\b(?:law|regulation|directive|ordinance|instruction|instructiune|regulament|torveny)\b",
            title,
        )
        and re.search(
            r"(?:hereby issues|adopts the present law|parliament|parlament|"
            r"financial supervisory authority|autoritatea de supraveghere|article\s*1|art\.\s*1)",
            text,
        )
    )
    regulatory_identity = bool(
        re.search(
            r"(?:european securities and markets authority|\besma\b|"
            r"autoritatea de supraveghere financiara|financial supervisory authority|"
            r"financial conduct authority|magyar nemzeti bank|national competent authorit)",
            text,
        )
        and re.search(
            r"(?:register|regulat|guidance|authoris|authoriz|investment services|crowdfunding|"
            r"competent authorit|supraveghere|legislatie)",
            title + " " + text,
        )
    )
    if declared == "primary" and (legal_identity or regulatory_identity):
        result["document_authorship"] = "official_original_candidate"
        result["authorship_basis"] = [
            "legal-instrument self-identification"
            if legal_identity
            else "regulatory/register self-identification in retained text",
            "reviewed source policy permits this original-document category; verifier must confirm authorship",
        ]
    return result


def explicitly_attributed_statement(text: str) -> bool:
    """Only an existing attribution can be verified as an attribution.

    Never rewrite a bare assertion (e.g. a firm's assets/permissions) into a
    weaker attributed claim simply because it appears on an official host.
    """
    value = _fold(text)
    if re.match(r"^(?:according to|as (?:stated|described|reported|listed) (?:in|by))\b", value):
        return True
    if re.match(
        r"^(?:under )?(?:the )?(?:supplied|retained|provided|retrieved)\b.{0,80}\b(?:text|passage)\b",
        value,
    ):
        return True
    if re.search(
        r"\b(?:the )?(?:supplied|retained|provided|retrieved)\b.{0,80}\b(?:text|passage)\b"
        r".{0,12}\b(?:says|states|requires|provides|permits|prohibits|defines|specifies)\b",
        value,
    ):
        return True
    if re.match(
        r"^(?:the )?(?:(?:supplied|retained|provided|retrieved) (?:text|passage) (?:of )?)?"
        r"(?:law|regulation|directive|ordinance|act|article|instructiune|regulament)\b",
        value,
    ) and re.search(
        r"\b(?:states|provides|applies|requires|defines|describes|sets|article|art\.)\b", value
    ):
        return True
    return bool(
        re.match(
            r"^(?:the |on \d.{0,40}, )?[^.]{0,180}\b(?:states|stated|reports|reported|lists|"
            r"identifies|describes|says|explains|reminds|records|specifies|defines|requires|provides|issued)\b",
            value,
        )
        and re.search(
            r"\b(?:source|page|passage|text|list|register|authority|esma|asf|regulator)\b",
            value[:220],
        )
    )


def verification_target(
    claim: Any, authority: dict[str, Any], permission: dict[str, Any]
) -> tuple[str | None, str]:
    """Select a verification question, never the verdict."""
    if authority["policy_scope_review_required"]:
        return None, authority.get(
            "policy_scope_reason", "Document permission scope requires review"
        )
    if (
        authority["document_authorship"] == "imported_background"
        or permission.get("authority") == "secondary"
    ):
        return None, "Imported or secondary material cannot establish independent original evidence"
    if claim.kind == "direct":
        return "empirical_claim", "Independent original support and applicability remain unverified"
    if claim.kind == "reported_unverified":
        if authority["document_authorship"] != "official_original_candidate":
            return (
                None,
                "Reported statement requires document-authorship review; a primary host is insufficient",
            )
        if not explicitly_attributed_statement(claim.text):
            return (
                None,
                "Reported claim lacks explicit attribution; preserve claim text and request classification review",
            )
        return (
            "original_document_statement",
            "Verify only what the identified original actually states, not independent corroboration",
        )
    return None, "Nonempirical claim kind cannot establish independent original evidence"


def automatic_exclusion_can_recheck(provenance: dict[str, Any]) -> bool:
    """Only the old blanket gate is reopened; completed model verdicts remain final."""
    value = provenance.get("verification") or {}
    return (
        provenance.get("verification_processing") == "completed"
        and not value.get("passes")
        and value.get("reason")
        == "Nonempirical, imported or secondary source cannot establish independent original evidence"
    )
