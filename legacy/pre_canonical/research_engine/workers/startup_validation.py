"""Unpaid standalone validation: block every socket and stop before provider transport."""

from __future__ import annotations

import json
import sys
from typing import Any
from urllib.parse import urlsplit

from research_engine.workers.diagnostics import WorkerJournal


class ProviderBoundaryReached(BaseException):
    """Bypass upstream exception suppression without sending a request."""


def install_network_block(journal: WorkerJournal) -> None:
    import httpx
    import requests

    journal.result.diagnostics.update(
        validation_only=True, network_blocked=True, network_requests_sent=0, socket_attempts=0
    )

    def audit(event: str, args: tuple[Any, ...]) -> None:
        if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo", "socket.sendto"}:
            journal.result.diagnostics["socket_attempts"] += 1
            journal.event("unexpected_socket_attempt_blocked", operation=event)
            raise RuntimeError("Network disabled during standalone startup validation")

    sys.addaudithook(audit)

    def boundary(method: str, url: str, body: Any = None) -> None:
        parsed = urlsplit(url)
        if parsed.hostname not in {"api.openai.com", "openrouter.ai", "api.tavily.com"}:
            raise RuntimeError("Unexpected network destination during startup validation")
        fields: dict[str, Any] = {
            "host": parsed.hostname,
            "path": parsed.path,
            "method": method,
            "dispatched": False,
        }
        if body:
            try:
                payload = json.loads(body)
                fields["parameters"] = {
                    k: payload[k]
                    for k in (
                        "model",
                        "reasoning_effort",
                        "max_completion_tokens",
                        "max_tokens",
                        "search_depth",
                        "include_usage",
                    )
                    if k in payload
                }
            except (ValueError, TypeError):
                pass
        journal.event("external_provider_boundary", **fields)
        raise ProviderBoundaryReached()

    async def async_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        boundary(request.method, str(request.url), request.content)

    def sync_send(self: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        boundary(request.method, str(request.url), request.content)

    def requests_send(self: Any, request: Any, **kwargs: Any) -> Any:
        boundary(request.method, str(request.url), request.body)

    httpx.AsyncClient.send = async_send  # type: ignore[method-assign]
    httpx.Client.send = sync_send  # type: ignore[method-assign]
    requests.Session.send = requests_send  # type: ignore[method-assign]
