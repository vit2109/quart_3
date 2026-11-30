"""Подготовка настроенных моделей без блокировки первого открытия приложения."""

import asyncio
import logging

from core.task_progress import progress, progress_sink
from infrastructure.ai.llama_client import LocalLLMClient
from infrastructure.ai.model_config import sql_uses_separate_model
from infrastructure.ai.rag.embedding_service import ensure_embedding_model_files

logger = logging.getLogger(__name__)


def prepare_configured_models() -> list[str]:
    steps = [
        ("Модель эмбеддингов", ensure_embedding_model_files),
        ("Модель анализа", LocalLLMClient().prepare_model_files),
    ]
    if sql_uses_separate_model():
        steps.append(("Модель запросов к данным", LocalLLMClient(profile="sql").prepare_model_files))
    errors = []
    for label, prepare in steps:
        progress("checking_model", f"Проверка: {label.lower()}")
        try:
            prepare()
        except Exception as exc:
            logger.warning("Model setup failed (%s): %s", label, exc)
            errors.append(f"{label}: {exc}")
    return errors


class ModelSetup:
    def __init__(self):
        self._task: asyncio.Task | None = None
        self.status = {"status": "idle"}

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.status = {"status": "running", "message": "Проверка локальных моделей"}
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        token = progress_sink.set(lambda info: loop.call_soon_threadsafe(self._update_progress, info))
        try:
            errors = await asyncio.to_thread(prepare_configured_models)
            self.status = {"status": "failed", "errors": errors} if errors else {"status": "ready"}
        except Exception as exc:
            logger.exception("Model setup stopped")
            self.status = {"status": "failed", "errors": [str(exc)]}
        finally:
            progress_sink.reset(token)

    def _update_progress(self, info: dict) -> None:
        if self.status["status"] == "running":
            self.status = {"status": "running", **info}

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
