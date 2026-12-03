from __future__ import annotations

from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class AgentProvider(Protocol):
    async def generate(
        self, role: str, context: dict[str, Any], schema: type[T]
    ) -> tuple[T, dict[str, Any]]: ...
