"""Private, durable worker checkpoints. Never persist credentials or raw exception bodies."""

from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, TextIO

from research_engine.workers.base import RetrievedSource, WorkerResult


def meaningful_context(value: Any) -> bool:
    if isinstance(value, list):
        return any(meaningful_context(item) for item in value)
    if not isinstance(value, str):
        return bool(value)
    # Upstream's malformed curation output consists exclusively of these labels.
    return bool(value.replace("Title:", "").replace("Content:", "").replace("Source:", "").strip())


def normalize_curation(value: Any, original: Any) -> tuple[Any, bool]:
    if isinstance(value, str) and meaningful_context(value):
        return value, False
    if isinstance(value, list) and value:
        normalized = []
        for item in value:
            if not isinstance(item, dict):
                return original, True
            fields = {str(k).casefold(): v for k, v in item.items()}
            content = fields.get("content") or fields.get("raw_content") or fields.get("body")
            url = fields.get("source") or fields.get("url") or fields.get("href")
            if (
                not isinstance(content, str)
                or not content.strip()
                or not isinstance(url, str)
                or not url.strip()
            ):
                return original, True
            normalized.append({"Title": fields.get("title", ""), "Content": content, "Source": url})
        return normalized, False
    return original, True


class PrivateLog(io.TextIOBase):
    """A non-interactive text stream; never closes or writes to the original stream."""

    def __init__(self, journal: WorkerJournal, original: TextIO) -> None:
        super().__init__()
        self.journal = journal
        self.original = original

    @property
    def encoding(self) -> str:  # type: ignore[override]  # Runtime TextIO encoding is read-only.
        return self.original.encoding or "utf-8"

    @property
    def errors(self) -> str:  # type: ignore[override]
        return self.original.errors or "strict"

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self.original.fileno()

    def write(self, message: str) -> int:
        if self.closed:
            raise ValueError("write to closed log stream")
        if not isinstance(message, str):
            raise TypeError("text stream requires str")
        if message.strip():
            with self.journal.lock:
                logs = self.journal.result.diagnostics.setdefault("log_tail", [])
                logs.append(self.journal.redact(message[:2000]))
                del logs[:-40]
                self.journal.save()
        return len(message)

    def flush(self) -> None:
        pass  # Every captured write is checkpointed synchronously.


class WorkerFailure(RuntimeError):
    def __init__(self, category: str, partial: WorkerResult) -> None:
        super().__init__(
            f"Research worker failed: {category}; inspect persisted partial_worker_result"
        )
        self.partial_result = partial
        self.usage_metadata = partial.usage
        self.failure_diagnostics = {
            "category": category,
            "stage": partial.diagnostics.get("stage"),
            "unverified": True,
            "technical_execution_failure": category
            in {
                "worker_exception",
                "subprocess_failed",
                "worker_timeout",
                "nested_timeout",
                "structured_output_error",
                "search_failed",
            },
        }
        self.usage_metadata = {
            **partial.usage,
            "estimated_cost": partial.estimated_cost,
            "actual_cost": partial.actual_cost,
            "worker_usage": partial.usage,
            "model_usage_complete": partial.usage.get("usage_complete", False),
            "usage_complete": False,
        }


class WorkerJournal:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.search_budget_usd: float | None = None
        self.secrets = [
            v
            for k, v in os.environ.items()
            if ("KEY" in k or "TOKEN" in k or "SECRET" in k) and len(v) > 5
        ]
        self.result = WorkerResult(
            report="",
            diagnostics={
                "stage": "initializing",
                "events": [],
                "external_fetches": 0,
                "local_documents": 0,
            },
            status="partial",
        )

    def redact(self, value: Any) -> Any:
        data = json.dumps(value, ensure_ascii=False, default=str)
        for secret in self.secrets:
            data = data.replace(secret, "[REDACTED]")
        return json.loads(data)

    def save(self) -> None:
        with self.lock:
            self.result.diagnostics["elapsed_seconds"] = time.monotonic() - self.started
            target = self.path.with_suffix(".tmp")
            target.write_text(json.dumps(self.redact(self.result.model_dump(mode="json"))))
            target.chmod(0o600)
            target.replace(self.path)

    def event(self, event: str, **fields: Any) -> None:
        with self.lock:
            item = {"event": event, "elapsed_seconds": time.monotonic() - self.started, **fields}
            self.result.diagnostics["events"].append(self.redact(item))
            if len(self.result.diagnostics["events"]) > 2000:
                self.result.diagnostics["events"] = self.result.diagnostics["events"][-2000:]
                self.result.diagnostics["events_truncated"] = True
            self.save()

    def phase(self, stage: str) -> None:
        self.result.diagnostics["stage"] = stage
        self.event("stage", stage=stage)

    def source(self, raw: dict[str, Any]) -> None:
        url = raw.get("url") or raw.get("href")
        content = raw.get("raw_content") or raw.get("content") or ""
        if not url or not isinstance(content, str) or not content.strip():
            return
        if not any(s.url == url for s in self.result.sources):
            self.result.sources.append(
                RetrievedSource(url=url, title=raw.get("title") or "", retrieval_status="retrieved")
            )
            self.result.diagnostics["external_fetches"] += 1
        self.event(
            "source_checkpoint",
            url=url,
            content_length=len(content),
            content_hash=hashlib.sha256(content.encode()).hexdigest(),
        )

    def classify(self, mode: str) -> str | None:
        if self.result.usage.get("model_budget_exhausted") or self.result.diagnostics.get(
            "search_budget_exhausted"
        ):
            return "worker_budget_exhausted"
        if mode in {"web", "hybrid"} and not self.result.diagnostics["external_fetches"]:
            events = self.result.diagnostics["events"]
            return (
                "search_failed"
                if any(e["event"] == "search_failed" for e in events)
                else "no_external_evidence"
            )
        if not meaningful_context(self.result.context):
            return "empty_research_context"
        return None


def instrument_tavily(journal: WorkerJournal) -> None:
    from gpt_researcher.document import DocumentLoader
    from gpt_researcher.retrievers.tavily.tavily_search import TavilySearch

    original_load = DocumentLoader.load

    async def load(self: Any, *args: Any, **kwargs: Any) -> Any:
        journal.phase("local_retrieval")
        try:
            documents = await original_load(self, *args, **kwargs)
        except Exception as exc:
            journal.event("local_retrieval_failed", error_type=type(exc).__name__)
            raise
        journal.event("local_retrieval_completed", count=len(documents))
        journal.result.diagnostics["local_documents_loaded"] = len(documents)
        journal.save()
        return documents

    DocumentLoader.load = load
    import json
    from types import SimpleNamespace

    import gpt_researcher.retrievers.tavily.tavily_search as tavily_module

    http = tavily_module.requests

    def post(url: str, **kwargs: Any) -> Any:
        if url == "https://api.tavily.com/search" and isinstance(kwargs.get("data"), str):
            payload = json.loads(kwargs["data"])
            payload["include_usage"] = True
            kwargs["data"] = json.dumps(payload)
        return http.post(url, **kwargs)

    # Override this module's dependency only; other providers keep separate clients.
    tavily_module.requests = SimpleNamespace(post=post)
    original = TavilySearch._search

    def search(self: Any, query: str, *args: Any, **kwargs: Any) -> Any:
        import uuid

        local_id = str(uuid.uuid4())
        usage = journal.result.usage.setdefault("search_usage", {"attempts": [], "in_flight": 0})
        with journal.lock:
            if journal.search_budget_usd is not None:
                held_credits = (
                    sum(
                        float(
                            a.get("credits")
                            if a.get("credits") is not None
                            else (2 if a.get("search_depth") == "advanced" else 1)
                        )
                        for a in usage["attempts"]
                    )
                    + 2 * usage["in_flight"]
                )
                next_credits = 2 if kwargs.get("search_depth") == "advanced" else 1
                if (held_credits + next_credits) * float(
                    journal.result.diagnostics.get("search_usd_per_credit", 0.008)
                ) > journal.search_budget_usd:
                    journal.result.diagnostics["search_budget_exhausted"] = True
                    journal.event("search_budget_exhausted", dispatched=False)
                    raise ValueError("Worker search budget exhausted before provider dispatch")
            usage["in_flight"] += 1
            journal.event("search_started", provider="tavily", query=query, parameters=kwargs)
        try:
            # 0.17's private signature omits include_usage; preserve its normalization
            # but request usage via a narrowly scoped requests Session wrapper below.
            response = original(self, query, *args, **kwargs)
        except Exception as exc:
            usage["in_flight"] -= 1
            usage["attempts"].append(
                {
                    "provider": "tavily",
                    "request_id": local_id,
                    "search_depth": kwargs.get("search_depth", "basic"),
                    "credits": None,
                    "status": "interrupted_or_failed",
                }
            )
            journal.event(
                "search_failed",
                provider="tavily",
                query=query,
                error_type=type(exc).__name__,
                status_code=getattr(getattr(exc, "response", None), "status_code", None),
            )
            raise
        usage["in_flight"] -= 1
        usage["attempts"].append(
            {
                "provider": "tavily",
                "request_id": response.get("request_id") or local_id
                if isinstance(response, dict)
                else local_id,
                "search_depth": kwargs.get("search_depth", "basic"),
                "credits": response.get("usage", {}).get("credits")
                if isinstance(response, dict)
                else None,
                "status": "completed",
            }
        )
        hits = response.get("results", []) if isinstance(response, dict) else []
        journal.event(
            "search_results",
            provider="tavily",
            query=query,
            results=[
                {k: h.get(k) for k in ("url", "title", "content", "score")}
                for h in hits[:20]
                if isinstance(h, dict)
            ],
            usage=response.get("usage") if isinstance(response, dict) else None,
        )
        return response

    TavilySearch._search = search


def instrument_researcher(child: Any, journal: WorkerJournal) -> None:
    if hasattr(child, "source_curator"):
        original_curate = child.source_curator.curate_sources

        async def curate(source_data: Any, *args: Any, **kwargs: Any) -> Any:
            journal.phase("curation")
            journal.result.context = source_data if isinstance(source_data, list) else [source_data]
            journal.save()
            value = await original_curate(source_data, *args, **kwargs)
            result, fallback = normalize_curation(value, source_data)
            journal.event(
                "curation_completed",
                fallback_to_retrieved_context=fallback,
                input_chars=len(str(source_data)),
                output_chars=len(str(result)),
            )
            return result

        child.source_curator.curate_sources = curate
    browser = getattr(child, "scraper_manager", None)
    if browser:
        original_browse = browser.browse_urls

        async def browse(*args: Any, **kwargs: Any) -> Any:
            journal.phase("fetch")
            pages = await original_browse(*args, **kwargs)
            for page in pages:
                if isinstance(page, dict):
                    journal.source(page)
            return pages

        browser.browse_urls = browse
    manager = getattr(child, "context_manager", None)
    if manager:
        original_context = manager.get_similar_content_by_query

        async def context(*args: Any, **kwargs: Any) -> Any:
            journal.phase("context_filter")
            pages = kwargs.get("pages", args[1] if len(args) > 1 else [])
            journal.event(
                "context_filter_started",
                query=kwargs.get("query", args[0] if args else None),
                input_pages=len(pages),
                input_chars=len(str(pages)),
            )
            value = await original_context(*args, **kwargs)
            if meaningful_context(value):
                with journal.lock:
                    journal.result.context.append(value)
                    journal.save()
            journal.event(
                "context_filtered",
                output_chars=len(str(value)),
                meaningful=meaningful_context(value),
            )
            return value

        manager.get_similar_content_by_query = context
