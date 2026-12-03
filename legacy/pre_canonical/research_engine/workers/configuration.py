"""Version-tested GPT Researcher configuration, constructed without credentials."""

from typing import Any

from research_engine.config import Configuration, ModelProfile


def worker_profiles(config: Configuration) -> dict[str, ModelProfile]:
    fallback = config.agents.get("researcher")
    names = {
        "fast": config.research.fast_profile or fallback,
        "smart": config.research.smart_profile or fallback,
        "strategic": config.research.strategic_profile or fallback,
    }
    if any(name is None for name in names.values()):
        raise ValueError("Assign GPT Researcher chat profiles")
    return {role: config.models[str(name)] for role, name in names.items()}


def build_worker_configuration(config: Configuration) -> dict[str, Any]:
    profiles = worker_profiles(config)
    options: dict[str, Any] = {
        "timeout": max(p.timeout for p in profiles.values()),
        "max_retries": max(p.retries for p in profiles.values()),
        # Override upstream's stale model allowlists using documented LLM_KWARGS.
        "temperature": None,
        "reasoning_effort": config.research.worker_reasoning_effort,
    }
    for profile in profiles.values():
        if not profile.supports_reasoning:
            raise ValueError("GPT Researcher requires declared reasoning support")
        if (
            profile.supported_reasoning_efforts
            and config.research.worker_reasoning_effort not in profile.supported_reasoning_efforts
        ):
            raise ValueError("Unsupported worker reasoning effort")
    if profiles["smart"].provider == "openai":
        options["service_tier"] = "default"
    else:
        options["extra_body"] = {"provider": {"require_parameters": True, "allow_fallbacks": False}}
    result: dict[str, Any] = {
        "RETRIEVER": config.search.provider,
        "REPORT_SOURCE": config.research.source,
        "CURATE_SOURCES": config.research.curate_sources,
        "CONTEXT_FILTER": config.research.context_filter,
        "EMBEDDING": None,
        "TEMPERATURE": None,
        "REASONING_EFFORT": config.research.worker_reasoning_effort,
        "LLM_KWARGS": options,
        "DEEP_RESEARCH_DEPTH": config.research.depth,
        "DEEP_RESEARCH_BREADTH": config.research.breadth,
        "DEEP_RESEARCH_CONCURRENCY": config.limits.concurrency,
        "MAX_ITERATIONS": config.research.max_iterations,
        "MAX_SEARCH_RESULTS_PER_QUERY": config.research.max_search_results,
        "MAX_SUBTOPICS": config.research.breadth,
    }
    for role, profile in profiles.items():
        result[f"{role.upper()}_LLM"] = "openai:" + profile.model
        result[f"{role.upper()}_TOKEN_LIMIT"] = profile.max_output_tokens
    embedding_name = config.research.embedding_profile or config.agents.get("embeddings")
    if embedding_name:
        result["EMBEDDING"] = "openai:" + config.models[embedding_name].model
    return result
