"""Validated, independent configuration. Secrets never enter configuration snapshots."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Literal, cast

import yaml
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from research_engine.acquisition_config import AcquisitionConfig
from research_engine.config_base import StrictModel as StrictModel
from research_engine.documentation_config import DocumentationConfig


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ARE_", env_file=".env", extra="ignore")
    database_url: str = "postgresql+asyncpg://research:research@127.0.0.1:55432/research"
    checkpoint_url: str = "postgresql://research:research@127.0.0.1:55432/research?options=-csearch_path%3Dcheckpoints"
    config_dir: Path = Path("config")
    execution_profile: str | None = None
    storage_dir: Path = Path("data/documents")
    artifact_dir: Path = Path("artifacts")
    prompt_dir: Path | None = None
    langsmith_tracing: bool = False
    allow_sensitive_tracing: bool = False

    @model_validator(mode="after")
    def validate_database(self) -> Settings:
        if not self.database_url.startswith("postgresql+asyncpg://"):
            raise ValueError("database_url must use PostgreSQL asyncpg")
        if self.langsmith_tracing and not self.allow_sensitive_tracing:
            raise ValueError("Tracing requires explicit allow_sensitive_tracing consent")
        return self


class ModelProfile(StrictModel):
    provider: Literal["openai", "openrouter"]
    model: str = Field(min_length=1)
    api_key_env: str
    purpose: Literal["chat", "embedding"] = "chat"
    provider_project_id: str | None = None
    provider_api_key_id: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_output_tokens: int = Field(default=2048, ge=1)
    reasoning_effort: str | None = None
    supported_reasoning_efforts: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    token_limit_parameter: Literal["max_tokens", "max_completion_tokens"] | None = None
    max_context_chars: int = Field(default=30000, ge=1000, le=100000)
    timeout: float = Field(default=90, gt=0)
    retries: int = Field(default=2, ge=0, le=5)
    concurrency: int = Field(default=2, ge=1, le=32)
    fallbacks: list[str] = Field(default_factory=list)
    structured_output: bool = True
    tools: bool = False
    supports_temperature: bool = True
    supports_reasoning: bool = False
    input_per_million: float = Field(default=0, ge=0)
    output_per_million: float = Field(default=0, ge=0)
    cached_input_per_million: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def capabilities(self) -> ModelProfile:
        if self.temperature is not None and not self.supports_temperature:
            raise ValueError("Temperature is not supported by this model profile")
        if self.reasoning_effort and not self.supports_reasoning:
            raise ValueError("Reasoning settings are not supported by this model profile")
        if (
            self.reasoning_effort
            and self.supported_reasoning_efforts
            and self.reasoning_effort not in self.supported_reasoning_efforts
        ):
            raise ValueError("Reasoning effort is not in the verified supported efforts")
        return self

    def key(self) -> SecretStr:
        value = os.environ.get(self.api_key_env, "")
        if not value:
            raise ValueError(f"Missing secret environment variable: {self.api_key_env}")
        return SecretStr(value)


class Limits(StrictModel):
    max_cost: float = Field(default=25, gt=0)
    task_cost: float = Field(default=1, gt=0)
    max_tasks: int = Field(default=20, ge=1, le=10000)
    max_depth: int = Field(default=3, ge=0, le=20)
    max_followups: int = Field(default=5, ge=0, le=100)
    max_waves: int = Field(default=3, ge=1, le=100)
    max_seconds: int = Field(
        default=1800,
        ge=1,
        description="Cumulative active processing seconds; excludes approval waiting and idle driver time",
    )
    concurrency: int = Field(default=2, ge=1, le=32)
    max_retries: int = Field(default=2, ge=0, le=5)


class WorkflowPolicy(StrictModel):
    research_only: bool = False
    strategic_context_chars: int | None = Field(default=None, ge=8000, le=100000)
    require_human_review: bool = True
    stop_on_critical_blocker: bool = True
    information_weight: float = Field(default=1, ge=0)
    priority_weight: float = Field(default=1, ge=0)
    cost_weight: float = Field(default=1, ge=0)
    duplicate_similarity: float = Field(default=0.94, ge=0.5, le=1)
    verification_passes: int = Field(default=1, ge=1, le=3)


class ResearchConfig(StrictModel):
    fast_profile: str | None = None
    smart_profile: str | None = None
    strategic_profile: str | None = None
    embedding_profile: str | None = None
    curate_sources: bool = False
    context_filter: Literal["keyword", "embeddings", "none"] = "keyword"
    worker_reasoning_effort: Literal["low", "medium", "high"] = "high"
    max_iterations: int = Field(default=3, ge=1, le=10)
    max_search_results: int = Field(default=5, ge=1, le=20)
    mode: Literal["standard", "deep"] = "standard"
    source: Literal["web", "local", "hybrid"] = "web"
    depth: int = Field(default=2, ge=1, le=5)
    breadth: int = Field(default=3, ge=1, le=10)
    timeout: int = Field(default=600, ge=1)
    document_paths: list[Path] = Field(default_factory=list)
    source_urls: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    preserve_sources: bool = False
    max_download_bytes: int = Field(default=5_000_000, ge=100, le=50_000_000)
    # Explicit consent: GPT Researcher performs its own network retrieval.
    allow_unrestricted_worker_network: bool = False


class SearchConfig(StrictModel):
    provider: str = "tavily"
    api_key_env: str = "TAVILY_API_KEY"
    retries: int = Field(default=2, ge=0, le=5)


class AccountingPolicy(StrictModel):
    adaptive_reservations: bool = True
    minimum_task_reservation: float = Field(default=2, gt=0)
    cold_model_estimate: float = Field(default=1.5, gt=0)
    historical_multiplier: float = Field(default=2, ge=1)
    reservation_step: float = Field(default=0.25, gt=0)
    search_usd_per_credit: float = Field(default=0.008, gt=0)
    search_contingency_usd: float = Field(default=0.5, gt=0)
    interrupted_contingency_fraction: float = Field(default=0.25, gt=0, le=1)
    interrupted_minimum_contingency_usd: float = Field(default=0.5, gt=0)
    worker_budget_fraction: float = Field(default=0.65, gt=0, lt=1)
    reporting_delay_hours: int = Field(default=48, ge=1)


class Configuration(StrictModel):
    execution_profile: str | None = None
    models: dict[str, ModelProfile] = Field(default_factory=dict)
    agents: dict[str, str] = Field(default_factory=dict)
    limits: Limits = Field(default_factory=Limits)
    workflow: WorkflowPolicy = Field(default_factory=WorkflowPolicy)
    research: ResearchConfig = Field(default_factory=ResearchConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    documentation: DocumentationConfig = Field(default_factory=DocumentationConfig)
    accounting: AccountingPolicy = Field(default_factory=AccountingPolicy)
    acquisition: AcquisitionConfig = Field(default_factory=AcquisitionConfig)

    @model_validator(mode="after")
    def assignments(self) -> Configuration:
        if self.acquisition.enabled:
            for role in ("planner", "extractor", "coverage", "writer"):
                name = getattr(self.acquisition, f"{role}_profile")
                if name not in self.models or self.models[name].requires_approval:
                    raise ValueError(
                        f"Acquisition {role} needs an explicit non-premium model profile"
                    )
                self.agents[f"acquisition_{role}"] = name
        for role, assignment in self.agents.items():
            if assignment not in self.models:
                raise ValueError(f"Unknown model profile {assignment!r} for {role}")
        for role, name in self.agents.items():
            expected = "embedding" if role == "embeddings" else "chat"
            if self.models[name].purpose != expected:
                raise ValueError(f"Agent {role} requires a {expected} profile")
        for name, profile in self.models.items():
            for fallback in profile.fallbacks:
                if fallback not in self.models or fallback == name:
                    raise ValueError(f"Invalid fallback {fallback!r} for {name}")
                if self.models[fallback].requires_approval:
                    raise ValueError("Approval-required models cannot be automatic fallbacks")
        worker_names = [
            self.research.fast_profile,
            self.research.smart_profile,
            self.research.strategic_profile,
        ]
        for worker_name in worker_names:
            if worker_name and (
                worker_name not in self.models or self.models[worker_name].purpose != "chat"
            ):
                raise ValueError("Unknown or non-chat GPT Researcher model profile")
        providers = {
            (self.models[n].provider, self.models[n].api_key_env) for n in worker_names if n
        }
        if len(providers) > 1:
            raise ValueError(
                "GPT Researcher's three chat profiles must use one isolated provider endpoint"
            )
        embedding = self.research.embedding_profile
        if embedding and (
            embedding not in self.models or self.models[embedding].purpose != "embedding"
        ):
            raise ValueError("Unknown or non-embedding worker profile")
        return self

    def fingerprint(self) -> str:
        fields = set()
        if self.acquisition.question_driven is None:
            fields.add("question_driven")
        if self.acquisition.processing_version == 1:
            fields.update(
                {"processing_version", "semantic_correction_attempts", "downstream_reserve_usd"}
            )
        exclude = {"acquisition": fields} if fields else None
        return hashlib.sha256(self.model_dump_json(exclude=exclude).encode()).hexdigest()


def merge_configuration(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            base[key] = merge_configuration(base[key], value)
        else:
            base[key] = value
    return base


def load_configuration(directory: Path, execution_profile: str | None = None) -> Configuration:
    data: dict[str, Any] = {}
    for section in (
        "models",
        "agents",
        "limits",
        "workflow",
        "research",
        "search",
        "documentation",
        "accounting",
        "acquisition",
    ):
        file = directory / f"{section}.yaml"
        if file.exists():
            # Only substitute ${NAME}; missing values remain invalid rather than choosing a model.
            text = file.read_text()
            import re

            text = re.sub(r"\$\{([A-Z0-9_]+)\}", lambda m: os.getenv(m[1], ""), text)
            data[section] = yaml.safe_load(text) or {}
    selection = directory / "execution.yaml"
    selected = execution_profile
    if selected is None and selection.exists():
        selected = (yaml.safe_load(selection.read_text()) or {}).get("default_profile")
    if selected:
        import re

        if not re.fullmatch(r"[a-z][a-z0-9_-]*", selected):
            raise ValueError("Invalid execution profile name")
        profile_file = directory / "execution-profiles" / f"{selected}.yaml"
        if not profile_file.is_file():
            raise ValueError(f"Unknown execution profile: {selected}")
        overlay = yaml.safe_load(profile_file.read_text()) or {}
        data = merge_configuration(data, overlay)
        data["execution_profile"] = selected
    return Configuration.model_validate(data)


def config_snapshot(config: Configuration) -> dict[str, Any]:
    return cast(
        dict[str, Any], json.loads(config.model_dump_json())
    )  # contains names of secret env vars, never values


def configuration_review_hash(config: Configuration) -> str:
    """Canonical review identity, stable after PostgreSQL JSONB key ordering."""
    return hashlib.sha256(
        json.dumps(
            config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()
