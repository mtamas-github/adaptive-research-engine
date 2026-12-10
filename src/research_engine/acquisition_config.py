"""Generic, explicit acquisition limits and trusted retention permissions."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from research_engine.acquisition_resources_config import ResearchStagePolicy
from research_engine.config_base import StrictModel


class SourcePermission(StrictModel):
    domain: str = Field(min_length=1)
    access: bool = True
    processing: bool = True
    quotation: bool = True
    redistribution: bool = False
    review_status: Literal["trusted", "pending"] = "trusted"
    # A trailing slash grants a directory prefix; other entries name exact paths.
    path_prefixes: list[str] = Field(default_factory=list, max_length=100)
    excluded_path_prefixes: list[str] = Field(default_factory=list, max_length=100)
    license_urls: list[str] = Field(default_factory=list, max_length=20)
    excluded_url_substrings: list[str] = Field(default_factory=list, max_length=100)
    restriction_markers: list[str] = Field(default_factory=list, max_length=40)
    attribution: str = ""
    terms_urls: list[str] = Field(default_factory=list, max_length=20)
    full_document: bool = False
    passages: bool = False
    max_passage_chars: int = Field(default=8000, ge=0, le=10000000)
    permission_basis: str = Field(min_length=3, max_length=2000)
    authority: Literal["primary", "secondary", "unknown"] = "unknown"
    independence_group: str | None = None

    @model_validator(mode="after")
    def valid_domain(self) -> SourcePermission:
        if self.domain != "*" and (
            "/" in self.domain or "@" in self.domain or ":" in self.domain or "*" in self.domain
        ):
            raise ValueError(
                "Permission domains must be explicit hostnames, without schemes or wildcards"
            )
        if any(not p.startswith("/") for p in [*self.path_prefixes, *self.excluded_path_prefixes]):
            raise ValueError("Source policy paths must be absolute URL paths")
        if (self.full_document or self.passages) and (not self.access or not self.processing):
            raise ValueError("Retention requires access and processing permission")
        if self.domain == "*":
            # A full-copy licence-class rule needs licence URLs; a passages-only rule is
            # the open-web default, enabled only by a brief (pipeline.policy).
            if self.full_document and not self.license_urls:
                raise ValueError("A licence-class rule must name explicit publisher licence URLs")
            return self
        self.domain = self.domain.encode("idna").decode().lower().rstrip(".")
        return self


class AcquisitionScope(StrictModel):
    languages: list[str] = Field(default_factory=list, max_length=20)
    jurisdictions: list[str] = Field(default_factory=list, max_length=30)
    preferred_source_types: list[str] = Field(default_factory=list, max_length=30)
    preferred_domains: list[str] = Field(default_factory=list, max_length=100)
    restricted_domains: list[str] = Field(default_factory=list, max_length=100)
    known_original_urls: list[str] = Field(default_factory=list, max_length=100)


class AcquisitionConfig(StrictModel):
    # Historical snapshot fields, retained for ledger decoding, never used to select execution.
    enabled: bool = False
    processing_version: Literal[1, 2] = 1
    semantic_correction_attempts: int = Field(default=2, ge=0, le=2)
    downstream_reserve_usd: float = Field(default=0.8, ge=0)
    question_driven: ResearchStagePolicy | None = None
    scope: AcquisitionScope = Field(default_factory=AcquisitionScope)
    permissions: list[SourcePermission] = Field(default_factory=list, max_length=200)
    search_depth: Literal["basic", "advanced"] = "advanced"
    results_per_query: int = Field(default=10, ge=1, le=20)
    max_rounds: int = Field(default=6, ge=1, le=50)
    max_queries: int = Field(default=48, ge=1, le=1000)
    queries_per_round: int = Field(default=8, ge=1, le=100)
    max_sources: int = Field(default=80, ge=1, le=2000)
    max_fetch_attempts: int = Field(default=240, ge=1, le=10000)
    max_passages: int = Field(default=1000, ge=1, le=100000)
    passage_chars: int = Field(default=2400, ge=200, le=12000)
    batch_chars: int = Field(default=14000, ge=1000, le=80000)
    max_model_calls: int = Field(default=160, ge=1, le=10000)
    max_pdf_pages: int = Field(default=2000, ge=1, le=100000)
    search_cache_seconds: int = Field(default=3600, ge=0, le=604800)
    max_search_attempts: int = Field(default=1, ge=1, le=3)
    require_language_coverage: bool = True
    require_jurisdiction_coverage: bool = True
    require_disconfirmation: bool = True
    planner_profile: str = "luna_low"
    extractor_profile: str = "luna_low"
    coverage_profile: str = "terra_medium"
    writer_profile: str = "sol_high"

    @model_validator(mode="after")
    def compatible_limits(self) -> AcquisitionConfig:
        if self.passage_chars > self.batch_chars:
            raise ValueError("A complete passage must fit in an extraction batch")
        return self

    def permission_for(
        self, url: str, declared_licenses: list[str] | None = None
    ) -> SourcePermission | None:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        candidates = [
            p
            for p in self.permissions
            if p.domain != "*"
            and (host == p.domain or host.endswith("." + p.domain))
            and (
                not p.path_prefixes
                or any(
                    parsed.path == prefix
                    or (prefix.endswith("/") and parsed.path.startswith(prefix))
                    for prefix in p.path_prefixes
                )
            )
        ]
        rule = max(
            candidates,
            key=lambda p: (len(p.domain), max(map(len, p.path_prefixes), default=0)),
            default=None,
        )
        from urllib.parse import unquote

        if rule and (
            any(parsed.path.startswith(prefix) for prefix in rule.excluded_path_prefixes)
            or any(
                token.casefold() in unquote(url).casefold()
                for token in rule.excluded_url_substrings
            )
        ):
            return rule.model_copy(
                update={
                    "access": False,
                    "processing": False,
                    "full_document": False,
                    "passages": False,
                    "quotation": False,
                    "redistribution": False,
                }
            )
        if rule:
            return rule
        # Only explicit document-level publisher declarations satisfy a reviewed
        # licence-class rule. A licence mentioned in body text never suffices.
        licenses = {u.rstrip("/").replace("http://", "https://") for u in declared_licenses or []}
        return next(
            (
                p
                for p in self.permissions
                if p.domain == "*"
                and licenses.intersection(
                    u.rstrip("/").replace("http://", "https://") for u in p.license_urls
                )
            ),
            None,
        )

    def check_access(self, url: str) -> None:
        from research_engine.services.retrieval import UnsafeURL

        rule = self.permission_for(url)
        if rule and (not rule.access or rule.review_status != "trusted"):
            raise UnsafeURL("Source access withheld by trusted policy: " + rule.permission_basis)
