"""Inference serialization, request-local progress and worker cancellation."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from core.exceptions import AIError
from core.task_progress import progress, progress_sink
from infrastructure.ai.execution import (
    _inference_lock, cancellable_to_thread, cancellation_event, serialized_inference,
)


def test_same_local_inference_resource_is_serialized():
    entered = Event()
    second_entered = Event()
    release = Event()

    @serialized_inference
    def first():
        entered.set()
        assert release.wait(2)
        return 1

    @serialized_inference
    def second():
        second_entered.set()
        return 2

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(first)
        assert entered.wait(2)
        two = pool.submit(second)
        try:
            assert not second_entered.wait(0.1)
        finally:
            release.set()
        assert one.result(timeout=2) == 1
        assert two.result(timeout=2) == 2


def test_reentrant_calls_do_not_report_a_false_waiting_stage():
    events = []

    @serialized_inference
    def inner():
        return 1

    @serialized_inference
    def outer():
        progress("generating", "Generating")
        return inner()

    token = progress_sink.set(events.append)
    try:
        assert outer() == 1
    finally:
        progress_sink.reset(token)
    assert [e["stage"] for e in events] == ["generating"]


@pytest.mark.asyncio
async def test_cancelling_request_signals_worker_and_resets_context():
    entered, finished = Event(), Event()

    def worker():
        event = cancellation_event()
        assert event is not None
        entered.set()
        assert event.wait(2)
        finished.set()

    task = asyncio.create_task(cancellable_to_thread(worker))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(finished.wait, 2)
    assert cancellation_event() is None


@pytest.mark.asyncio
async def test_timed_out_queued_generation_never_starts_later():
    started = Event()

    @serialized_inference
    def worker():
        started.set()

    # Keep inference busy in the event-loop thread while the worker queues.
    _inference_lock.acquire()
    try:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(cancellable_to_thread(worker), timeout=0.05)
    finally:
        _inference_lock.release()
    await asyncio.sleep(0.15)
    assert not started.is_set()


@pytest.mark.asyncio
async def test_cancelled_during_model_loading_never_starts_generation(monkeypatch):
    from infrastructure.ai.llama_client import LocalLLMClient

    entered, release, finished, tokenization_started = Event(), Event(), Event(), Event()
    client = LocalLLMClient()

    def load():
        entered.set()
        assert release.wait(2)
        return {"backend": "transformers", "model": "test"}

    def worker():
        try:
            client.generate_context_sync({}, "question", system="system")
        except AIError:
            pass
        finally:
            finished.set()

    def tokenize(*args):
        tokenization_started.set()
        raise AIError("Unexpected tokenization after cancellation")

    monkeypatch.setattr(client, "ensure_backend_sync", load)
    monkeypatch.setattr("infrastructure.ai.llama_client.get_transformers_pipeline", tokenize)
    task = asyncio.create_task(cancellable_to_thread(worker))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    assert await asyncio.to_thread(finished.wait, 2)
    assert not tokenization_started.is_set()
