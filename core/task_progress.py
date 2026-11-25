"""Request-local progress propagated through asyncio.to_thread via contextvars."""

from contextvars import ContextVar
from typing import Callable

progress_sink: ContextVar[Callable | None] = ContextVar("progress_sink", default=None)


def progress(stage: str, message: str, **details) -> None:
    sink = progress_sink.get()
    if sink is not None:
        sink({"stage": stage, "message": message, **details})
