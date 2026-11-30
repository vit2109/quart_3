"""Обёртка над sentence-transformers для офлайн-эмбеддингов (ленивая загрузка)."""

from __future__ import annotations

import gc
import json
import logging
from pathlib import Path
import sys
import threading
import time
from typing import List

from core.config import settings
from core.exceptions import AIError
from core.task_progress import progress
from infrastructure.ai.device_utils import resolve_embedding_device

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_model = None
DEFAULT_EMBEDDING_REPO = "sentence-transformers/all-MiniLM-L6-v2"


def _embedding_files_ready(path: Path) -> bool:
    if not (path / "config.json").is_file() or not (path / "model.safetensors").is_file():
        return False
    try:
        modules = json.loads((path / "modules.json").read_text(encoding="utf-8"))
        return (path / "model.safetensors").stat().st_size > 0 and bool(modules) and all(
            not module["path"] or module["type"].endswith(".Normalize")
            or (path / module["path"] / "config.json").is_file()
            for module in modules
        ) and ((path / "tokenizer.json").is_file() or (path / "vocab.txt").is_file())
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ensure_embedding_model_files() -> Path:
    """Resolve the same local weights for startup, search, and the index worker."""
    configured = settings.EMBEDDING_MODEL
    external = Path(configured)
    if _embedding_files_ready(external):
        return external.resolve()

    is_path = external.is_absolute() or configured.startswith(("./", "../", ".\\", "..\\")) or "\\" in configured
    repo = settings.EMBEDDING_MODEL_REPO if is_path else configured
    if not repo and external.name == DEFAULT_EMBEDDING_REPO.split("/")[-1]:
        repo = DEFAULT_EMBEDDING_REPO
    if repo == DEFAULT_EMBEDDING_REPO and getattr(sys, "frozen", False):
        bundled = Path(sys._MEIPASS) / "embedding_model"
        if _embedding_files_ready(bundled):
            return bundled

    if not repo:
        raise AIError(f"Модель эмбеддингов отсутствует: {configured}. Укажите её репозиторий в EMBEDDING_MODEL_REPO.")
    root = Path(settings.LLAMA_MODELS_DIR) / "embedding"
    if repo == DEFAULT_EMBEDDING_REPO and _embedding_files_ready(root / external.name):
        return (root / external.name).resolve()
    target = root / repo.replace("/", "__")
    if _embedding_files_ready(target):
        return target.resolve()
    if not settings.EMBEDDING_ALLOW_DOWNLOAD:
        raise AIError(f"Модель эмбеддингов {repo} отсутствует. Скачивание отключено в EMBEDDING_ALLOW_DOWNLOAD.")
    try:
        from huggingface_hub import snapshot_download
        from huggingface_hub.utils import WeakFileLock, validate_repo_id

        validate_repo_id(repo)
        target.mkdir(parents=True, exist_ok=True)
        progress("embedding_download", f"Подготовка модели эмбеддингов {repo}")
        with WeakFileLock(target / ".quart-download.lock"):
            if not _embedding_files_ready(target):
                snapshot_download(
                    repo_id=repo, local_dir=str(target), max_workers=2,
                    allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model", "*.jinja", "*.py"],
                )
            if not _embedding_files_ready(target):
                raise OSError("в каталоге нет полного комплекта файлов модели")
        return target.resolve()
    except Exception as exc:
        raise AIError(f"Не удалось скачать модель эмбеддингов {repo}: {exc}") from exc


def _load_model():
    model_source = ensure_embedding_model_files()
    import torch
    from sentence_transformers import SentenceTransformer

    device = resolve_embedding_device()
    threads = max(1, int(settings.EMBEDDING_TORCH_THREADS or 2))
    if device == "cpu":
        torch.set_num_threads(threads)
    logger.info(
        "Loading embedding model %s (device=%s, torch_threads=%s)",
        model_source,
        device,
        threads if device == "cpu" else "n/a",
    )
    try:
        return SentenceTransformer(str(model_source), device=device, local_files_only=True)
    except (RuntimeError, OSError) as exc:
        if device != "cuda" or "cuda" not in str(exc).casefold():
            raise
        logger.warning("Embedding model CUDA initialization failed, retrying on CPU: %s", exc)
        torch.set_num_threads(threads)
        return SentenceTransformer(str(model_source), device="cpu", local_files_only=True)


def get_embedding_model():
    """Ленивая загрузка модели; блокировка не удерживается во время инициализации."""
    global _model
    if _model is not None:
        return _model

    with _lock:
        if _model is not None:
            return _model

    loaded = _load_model()

    with _lock:
        if _model is None:
            _model = loaded
            logger.info("Embedding model ready")
        return _model


def embed_texts(texts: List[str]) -> List[List[float]]:
    """Получить эмбеддинги для списка текстов (мини-пакетами для экономии RAM)."""
    if not texts:
        return []
    model = get_embedding_model()
    batch_size = max(1, int(settings.EMBEDDING_BATCH_SIZE or 8))
    if len(texts) <= batch_size:
        vectors = model.encode(
            texts,
            show_progress_bar=False,
            batch_size=batch_size,
            convert_to_numpy=True,
        )
        return vectors.tolist()

    out: List[List[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        vectors = model.encode(
            batch,
            show_progress_bar=False,
            batch_size=batch_size,
            convert_to_numpy=True,
        )
        out.extend(vectors.tolist())
        del vectors
        gc.collect()
        pause_ms = int(settings.KNOWLEDGE_INDEX_PAUSE_MS or 0)
        if pause_ms > 0:
            time.sleep(pause_ms / 1000.0)
    return out


def embed_query(text: str) -> List[float]:
    """Эмбеддинг одного запроса."""
    return embed_texts([text])[0]
