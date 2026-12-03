"""Transport-boundary events persisted by the enclosing operation before processing."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

observer: ContextVar[Callable[[str, dict[str, Any]], Awaitable[None]] | None] = ContextVar(
    "provider_dispatch_observer", default=None
)


async def record(event: str, details: dict[str, Any]) -> None:
    callback = observer.get()
    if callback:
        await callback(event, details)
