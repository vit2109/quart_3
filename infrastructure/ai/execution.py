"""Bound local inference concurrency and propagate timeout/cancellation to workers."""

import asyncio
from contextvars import ContextVar
from functools import wraps
from threading import Event, RLock

from core.exceptions import AIError
from core.task_progress import progress

_inference_lock = RLock()
_cancelled: ContextVar[Event | None] = ContextVar("llm_cancelled", default=None)


def cancellation_event():
    return _cancelled.get()


def check_cancelled():
    event = cancellation_event()
    if event is not None and event.is_set():
        raise AIError("Выполнение LLM отменено или истекло время ожидания.")


async def cancellable_to_thread(function, *args, **kwargs):
    event = Event()
    token = _cancelled.set(event)
    try:
        return await asyncio.to_thread(function, *args, **kwargs)
    finally:
        event.set()
        _cancelled.reset(token)


def serialized_inference(function):
    @wraps(function)
    def run(*args, **kwargs):
        check_cancelled()
        if not _inference_lock.acquire(blocking=False):
            progress("waiting_model", "Ожидание свободной локальной модели")
            while not _inference_lock.acquire(timeout=0.1):
                check_cancelled()
        try:
            check_cancelled()
            result = function(*args, **kwargs)
            check_cancelled()
            return result
        finally:
            _inference_lock.release()
    return run
