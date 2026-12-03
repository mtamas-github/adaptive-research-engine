"""A fresh subprocess per request prevents GPT Researcher environment/config interference."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

from research_engine.config import Configuration, Settings
from research_engine.services.retrieval import canonical_url
from research_engine.workers.base import ResearchRequest, WorkerResult
from research_engine.workers.configuration import build_worker_configuration, worker_profiles
from research_engine.workers.diagnostics import WorkerFailure


class GPTResearcherWorker:
    def __init__(self, config: Configuration) -> None:
        self.config = config

    async def research(self, request: ResearchRequest) -> WorkerResult:
        return await self._run(request)

    async def check_startup(self, request: ResearchRequest) -> WorkerResult:
        """Same standalone entry/env/config; stop at the first transport dispatch, with sockets blocked."""
        return await self._run(request, startup_check=True)

    async def _run(self, request: ResearchRequest, *, startup_check: bool = False) -> WorkerResult:
        if not self.config.research.allow_unrestricted_worker_network:
            raise ValueError(
                "GPT Researcher requires explicit allow_unrestricted_worker_network; use a network-isolated container for untrusted web research"
            )
        profile_name = self.config.agents.get("researcher")
        if not profile_name:
            raise ValueError("Assign a researcher model before paid execution")
        profiles = worker_profiles(self.config)
        profile = profiles["smart"]
        for item in profiles.values():
            if item.requires_approval:
                raise ValueError(
                    "Approval-required models are disabled in automatic worker execution"
                )
            item.key()
        for url in self.config.research.source_urls:
            canonical_url(url)
        # Only explicitly required secrets and runtime variables reach the child.
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "SSL_CERT_FILE", "SSL_CERT_DIR", "SYSTEMROOT"}
        }
        env[profile.api_key_env] = profile.key().get_secret_value()
        search_key = os.getenv(self.config.search.api_key_env)
        if self.config.research.source in {"web", "hybrid"} and not search_key:
            raise ValueError(f"Missing search credential: {self.config.search.api_key_env}")
        if search_key:
            env[self.config.search.api_key_env] = search_key
        env["LANGCHAIN_TRACING_V2"] = "false"
        env["LANGSMITH_TRACING"] = "false"
        env["TOKENIZERS_PARALLELISM"] = "false"
        # GPT Researcher's openai compatible provider can use an OpenRouter base URL.
        env["OPENAI_API_KEY"] = profile.key().get_secret_value()
        env["OPENAI_BASE_URL"] = (
            "https://openrouter.ai/api/v1"
            if profile.provider == "openrouter"
            else "https://api.openai.com/v1"
        )
        env["OPENAI_API_BASE"] = env["OPENAI_BASE_URL"]
        embedding_name = self.config.research.embedding_profile or self.config.agents.get(
            "embeddings"
        )
        embedding = self.config.models[embedding_name] if embedding_name else None
        if embedding:
            env["ARE_WORKER_EMBEDDING_KEY"] = embedding.key().get_secret_value()
        payload: dict[str, object] = {
            "request": request.model_dump(),
            "startup_check": startup_check,
            "configuration": self.config.model_dump(mode="json"),
            "worker_config": build_worker_configuration(self.config),
            "profiles": {role: item.model_dump() for role, item in profiles.items()},
            "embedding": embedding.model_dump() if embedding else None,
            "research": self.config.research.model_dump(mode="json"),
            "search": self.config.search.model_dump(),
            "profile": profile.model_dump(exclude={"fallbacks"}),
        }
        progress_directory = (
            Settings().artifact_dir.resolve()
            / ".worker-progress"
            / str(uuid.uuid5(uuid.NAMESPACE_URL, request.task_id))
            / str(uuid.uuid4())
        )
        progress_directory.mkdir(parents=True, mode=0o700)
        progress_file = progress_directory / "progress.json"
        payload["progress_path"] = str(progress_file)
        with tempfile.TemporaryDirectory(prefix="are-worker-") as directory:
            input_file, output_file = (
                Path(directory) / "input.json",
                Path(directory) / "output.json",
            )
            input_file.write_text(json.dumps(payload))
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "research_engine.workers.subprocess_entry",
                str(input_file),
                str(output_file),
                cwd=directory,
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )

            def partial() -> WorkerResult:
                if progress_file.exists():
                    result = WorkerResult.model_validate_json(progress_file.read_text())
                else:
                    result = WorkerResult(report="", status="partial")
                result.status = "partial"
                result.diagnostics["progress_location"] = str(progress_file)
                return result

            try:
                await asyncio.wait_for(
                    process.wait(),
                    timeout=min(self.config.research.timeout, request.remaining_seconds)
                    if request.remaining_seconds is not None
                    else self.config.research.timeout,
                )
                if process.returncode or not output_file.exists():
                    raise WorkerFailure("subprocess_failed", partial())
                result = WorkerResult.model_validate_json(output_file.read_text())
                if result.status != "completed":
                    raise WorkerFailure(
                        result.diagnostics.get("failure_category", "retrieval_failed"), result
                    )
                if startup_check and result.diagnostics.get("stage") != "provider_dispatch_blocked":
                    raise WorkerFailure("startup_validation_did_not_reach_dispatch", result)
                return result
            except TimeoutError as exc:
                raise WorkerFailure(
                    "active_execution_limit"
                    if request.remaining_seconds is not None
                    and request.remaining_seconds < self.config.research.timeout
                    else "worker_timeout",
                    partial(),
                ) from exc
            finally:
                if process.returncode is None:
                    import signal

                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
