"""Actual standalone GPTR report writer. No conduct_research, curation or retriever calls."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from research_engine.config import ModelProfile
from research_engine.workers.accounting import WorkerAccounting
from research_engine.workers.base import WorkerResult
from research_engine.workers.diagnostics import PrivateLog, WorkerJournal


async def main(input_path: str, output_path: str) -> None:
    data = json.loads(await asyncio.to_thread(Path(input_path).read_text))
    output = Path(output_path)
    journal = WorkerJournal(output)
    sys.stdout = PrivateLog(journal, sys.stdout)
    sys.stderr = PrivateLog(journal, sys.stderr)
    offline = data.get("offline_response")
    recorded_dispatches = []
    if offline is not None:
        # Exercise the actual GPTR, LangChain and OpenAI SDK path at the HTTP transport
        # boundary, while denying every socket in this fresh validation subprocess.
        import httpx

        def deny(event: str, args: tuple[Any, ...]) -> None:
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
                raise RuntimeError("Network forbidden in offline writer validation")

        sys.addaudithook(deny)

        async def recorded_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
            if request.url.host not in {"api.openai.com", "openrouter.ai"}:
                raise RuntimeError("Unexpected offline destination")
            body = json.loads(request.content)
            recorded_dispatches.append({"host": request.url.host, "model": body.get("model")})
            if len(recorded_dispatches) > 1:
                raise RuntimeError("Offline writer attempted uncontrolled duplicate dispatch")
            if data["bundle"].get("evidence"):
                for evidence in data["bundle"]["evidence"]:
                    if str(evidence["id"]) not in request.content.decode():
                        raise RuntimeError("Writer omitted supplied evidence context")
            if body.get("stream"):
                message = offline["choices"][0]["message"]["content"]
                chunks = [
                    {
                        "id": "chatcmpl-offline-writer",
                        "object": "chat.completion.chunk",
                        "model": data["profile"]["model"],
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": message},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-offline-writer",
                        "object": "chat.completion.chunk",
                        "model": data["profile"]["model"],
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": offline["choices"][0].get("finish_reason", "stop"),
                            }
                        ],
                        "usage": offline["usage"],
                    },
                ]
                content = (
                    "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
                )
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=content,
                    request=request,
                )
            return httpx.Response(200, json=offline, request=request)

        httpx.AsyncClient.send = recorded_send  # type: ignore[method-assign]
    profile = ModelProfile.model_validate(data["profile"])

    def checkpoint(usage: dict[str, Any]) -> None:
        journal.result.usage = usage
        journal.save()

    accounting = WorkerAccounting({"writer": profile}, checkpoint, max_calls=1)
    try:
        from gpt_researcher import GPTResearcher

        config_path = Path(input_path).with_name("gptr-writer.json")
        await asyncio.to_thread(config_path.write_text, json.dumps(data["config"]))

        class Sink:
            async def send_json(self, *args: Any, **kwargs: Any) -> None:
                pass

            async def send_text(self, *args: Any, **kwargs: Any) -> None:
                pass

        role = data["bundle"]["trusted_brief"].get("writer_instruction", "")
        researcher = GPTResearcher(
            query=data["bundle"]["trusted_brief"]["question"],
            agent="Evidence-bound writer",
            role=role,
            config_path=str(config_path),
            verbose=False,
            websocket=Sink(),
        )
        researcher.cfg.llm_kwargs["callbacks"] = [accounting]
        # A websocket sink makes upstream streaming completion max_attempts=1.
        # The accounting callback prohibits a second dispatch even if the report
        # generator tries its legacy alternative prompt after failure.
        report = await researcher.write_report(
            ext_context=json.dumps(data["bundle"], ensure_ascii=False), custom_prompt=role
        )
        usage = accounting.summary()
        journal.result.report = report
        journal.result.usage = usage
        journal.save()
        if not report.strip() or usage["in_flight_calls"] or usage["unpriced_calls"]:
            raise ValueError("Writer did not produce a fully accounted response")
        if any(r.get("finish_reason") != "stop" for r in usage["usage_receipts"]):
            raise ValueError("Writer response did not finish completely")
        usage["effective_settings"] = profile.model_dump()
        usage["retry_count"] = 0
        result = WorkerResult(
            report=report,
            provider=profile.provider,
            model=profile.model,
            estimated_cost=usage["estimated_cost"],
            actual_cost=usage["actual_cost"],
            usage=usage,
            diagnostics={
                "stage": "external_context_writer",
                "acquisition_calls": 0,
                "curation_calls": 0,
                "offline_validation": offline is not None,
                "recorded_http_dispatches": len(recorded_dispatches)
                if offline is not None
                else None,
            },
        )
        await asyncio.to_thread(output.write_text, result.model_dump_json())
    except Exception as exc:
        journal.result.status = "failed"
        journal.result.provider = profile.provider
        journal.result.model = profile.model
        journal.result.usage = accounting.summary()
        journal.result.diagnostics.update(
            error_type=type(exc).__name__,
            stage="external_context_writer",
            recorded_http_dispatches=len(recorded_dispatches) if offline is not None else None,
        )
        journal.save()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
