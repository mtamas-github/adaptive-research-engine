"""Pack queued items into requests that fit a profile's context size.

Stages pack; the caller only refuses oversized requests (plan §5.1).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from research_engine.pipeline.caller import canonical


def batches[T](
    items: Sequence[T], build: Callable[[list[T]], dict[str, Any]], limit: int
) -> tuple[list[list[T]], list[T]]:
    """Greedy, order-preserving batches whose built request fits ``limit`` characters.

    Returns the batches and the items that cannot fit even alone.
    """
    groups: list[list[T]] = []
    oversized: list[T] = []
    current: list[T] = []
    for item in items:
        if len(canonical(build([*current, item]))) <= limit:
            current.append(item)
            continue
        if current:
            groups.append(current)
        if len(canonical(build([item]))) <= limit:
            current = [item]
        else:
            oversized.append(item)
            current = []
    if current:
        groups.append(current)
    return groups, oversized
