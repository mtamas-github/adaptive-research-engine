"""Narrow GPTR external-context writer in an isolated child, with one billed call."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from research_engine.config import Configuration
from research_engine.workers.base import WorkerResult
from research_engine.workers.configuration import build_worker_configuration
from research_engine.workers.diagnostics import WorkerFailure


class GPTResearcherWriter:
    def __init__(
        self,
        config: Configuration,
        *,
        offline_response: dict[str, Any] | None = None,
        checkpoint_dir: Path | None = None,
    ):
        self.config, self.offline_response = config, offline_response
        self.checkpoint_dir = (
            checkpoint_dir or Path(tempfile.gettempdir()) / "are-writer-checkpoints"
        )

    async def write(self, bundle: dict[str, Any]) -> WorkerResult:
        profile = self.config.models[self.config.acquisition.writer_profile]
        if profile.requires_approval:
            raise ValueError("Premium writer dispatch is disabled")
        if len(json.dumps(bundle, ensure_ascii=False)) > profile.max_context_chars:
            raise ValueError(
                "Complete evidence bundle exceeds writer context; preserve findings and use a larger authorized context profile"
            )
        config = self.config.model_copy(deep=True)
        config.research.fast_profile = config.research.smart_profile = (
            config.research.strategic_profile
        ) = self.config.acquisition.writer_profile
        profile = config.models[config.acquisition.writer_profile]
        profile.retries = 0
        cfg = build_worker_configuration(config)
        cfg["CURATE_SOURCES"] = False
        cfg["LLM_KWARGS"]["reasoning_effort"] = profile.reasoning_effort
        env = {
            k: v
            for k, v in os.environ.items()
            if k in {"PATH", "HOME", "SSL_CERT_FILE", "SSL_CERT_DIR", "SYSTEMROOT"}
        }
        env["OPENAI_API_KEY"] = (
            profile.key().get_secret_value()
            if self.offline_response is None
            else "offline-never-dispatched"
        )
        env["OPENAI_BASE_URL"] = (
            "https://api.openai.com/v1"
            if profile.provider == "openai"
            else "https://openrouter.ai/api/v1"
        )
        env["LANGSMITH_TRACING"] = env["LANGCHAIN_TRACING_V2"] = "false"
        payload = {
            "config": cfg,
            "profile": profile.model_dump(),
            "bundle": bundle,
            "offline_response": self.offline_response,
        }
        with tempfile.TemporaryDirectory(prefix="are-evidence-writer-") as directory:
            root = Path(directory)
            input_ = root / "input.json"
            self.checkpoint_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            output = self.checkpoint_dir / (str(uuid.uuid4()) + ".json")
            input_.write_text(json.dumps(payload))
            input_.chmod(0o600)
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "research_engine.workers.writer_entry",
                str(input_),
                str(output),
                cwd=directory,
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            try:
                await asyncio.wait_for(process.wait(), timeout=profile.timeout + 30)
                if not output.exists():
                    raise WorkerFailure(
                        "writer_subprocess_failed", WorkerResult(report="", status="failed")
                    )
                result = WorkerResult.model_validate_json(output.read_text())
                if result.status != "completed" or process.returncode:
                    failure = WorkerFailure("writer_processing_failed", result)
                    # A failed complete response (e.g. reasoning-token exhaustion)
                    # still has fully known billed usage. Do not manufacture an
                    # unknown reservation-sized charge around its receipt.
                    if result.usage.get("usage_complete"):
                        failure.usage_metadata["usage_complete"] = True
                        failure.usage_metadata["worker_total_cost_complete"] = True
                    raise failure
                return result
            except TimeoutError as exc:
                partial = (
                    WorkerResult.model_validate_json(output.read_text())
                    if output.exists()
                    else WorkerResult(report="", status="partial")
                )
                raise WorkerFailure("writer_timeout", partial) from exc
            except asyncio.CancelledError as exc:
                if process.returncode is None:
                    import signal

                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
                partial = (
                    WorkerResult.model_validate_json(output.read_text())
                    if output.exists()
                    else WorkerResult(report="", status="partial")
                )
                partial.diagnostics = {**partial.diagnostics, "checkpoint_location": str(output)}
                failure = WorkerFailure("writer_cancelled", partial)
                if partial.usage.get("usage_complete"):
                    failure.usage_metadata["usage_complete"] = True
                    failure.usage_metadata["worker_total_cost_complete"] = True
                raise failure from exc
            finally:
                if process.returncode is None:
                    import signal

                    os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()
