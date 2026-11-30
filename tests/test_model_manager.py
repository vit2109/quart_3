"""Тесты разрешения путей к моделям (без загрузки весов)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import settings
from infrastructure.ai.model_config import resolve_model_profile
from infrastructure.ai.model_manager import (
    _complete_transformers_model, ensure_transformers_model, list_selectable_models, resolve_gguf_path,
)
from core.exceptions import AIError


def test_resolve_gguf_path_from_explicit_file(tmp_path, monkeypatch):
    gguf = tmp_path / "custom.gguf"
    gguf.write_bytes(b"x" * 2_000_000)
    monkeypatch.setattr(settings, "LLAMA_MODEL_PATH", str(gguf))

    profile = resolve_model_profile("main")
    assert resolve_gguf_path(profile) == gguf.resolve()


def test_resolve_gguf_path_relative_to_cwd(tmp_path, monkeypatch):
    rel = Path("models_test") / "rel.gguf"
    full = tmp_path / rel
    full.parent.mkdir(parents=True)
    full.write_bytes(b"x" * 2_000_000)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "LLAMA_MODEL_PATH", str(rel))

    profile = resolve_model_profile("main")
    assert resolve_gguf_path(profile) == full.resolve()


def test_resolve_gguf_path_default_in_models_dir(tmp_path, monkeypatch):
    models = tmp_path / "models"
    models.mkdir()
    default = models / settings.LLAMA_GGUF_FILE
    default.write_bytes(b"x" * 100)

    monkeypatch.setattr(settings, "LLAMA_MODEL_PATH", None)
    monkeypatch.setattr(settings, "LLAMA_MODELS_DIR", str(models))

    profile = resolve_model_profile("main")
    assert resolve_gguf_path(profile) == default.resolve()


def test_missing_model_fails_before_network_when_downloads_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "TRANSFORMERS_MODEL_ID", "org/missing-model")
    monkeypatch.setattr(settings, "LLM_ALLOW_DOWNLOAD", False)
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda **kwargs: pytest.fail("Unexpected network request"))
    with pytest.raises(AIError, match="не подготовлена локально"):
        ensure_transformers_model()


def test_complete_local_model_loads_without_network(tmp_path, monkeypatch):
    local = tmp_path / "hf" / "org__model"
    local.mkdir(parents=True)
    (local / "config.json").write_text("{}")
    (local / "model.safetensors").write_bytes(b"weights")
    (local / "tokenizer.json").write_text("{}")
    monkeypatch.setattr(settings, "LLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "TRANSFORMERS_MODEL_ID", "org/model")
    monkeypatch.setattr(settings, "LLM_ALLOW_DOWNLOAD", False)
    monkeypatch.setattr("huggingface_hub.snapshot_download", lambda **kwargs: pytest.fail("Unexpected network request"))
    assert ensure_transformers_model() == str(local.resolve())


def test_partial_sharded_model_is_not_ready(tmp_path):
    (tmp_path / "config.json").write_text("{}")
    (tmp_path / "model.safetensors.index.json").write_text('{"weight_map":{"a":"first.safetensors","b":"second.safetensors"}}')
    (tmp_path / "first.safetensors").write_bytes(b"weights")
    assert not _complete_transformers_model(tmp_path)
    (tmp_path / "second.safetensors").write_bytes(b"weights")
    assert _complete_transformers_model(tmp_path)


def test_missing_transformers_model_downloads_once_and_is_discovered(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "TRANSFORMERS_MODEL_ID", "org/model")
    monkeypatch.setattr(settings, "LLM_ALLOW_DOWNLOAD", True)
    calls = []

    def download(**kwargs):
        calls.append(kwargs)
        path = Path(kwargs["local_dir"])
        path.mkdir(parents=True)
        (path / "config.json").write_text('{"architectures":["Qwen2ForCausalLM"]}')
        (path / "model.safetensors").write_bytes(b"weights")
        (path / "tokenizer.json").write_text("{}")
        return str(path)

    monkeypatch.setattr("huggingface_hub.snapshot_download", download)
    first = ensure_transformers_model()
    assert first == ensure_transformers_model()
    assert len(calls) == 1
    assert calls[0]["repo_id"] == "org/model"
    assert any(model["path"] == first for model in list_selectable_models())

    irregular = tmp_path / "custom" / "renamed-model"
    irregular.mkdir(parents=True)
    (irregular / "config.json").write_text('{"architectures":["GPT2LMHeadModel"]}')
    (irregular / "model.safetensors").write_bytes(b"weights")
    assert all(model["path"] != str(irregular) for model in list_selectable_models())
    (irregular / "vocab.json").write_text("{}")
    assert any(model["path"] == str(irregular) for model in list_selectable_models())


def test_missing_embedding_files_download_then_resolve_offline(tmp_path, monkeypatch):
    from infrastructure.ai.rag.embedding_service import ensure_embedding_model_files

    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "./models/embedding/all-MiniLM-L6-v2")
    monkeypatch.setattr(settings, "LLAMA_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "EMBEDDING_ALLOW_DOWNLOAD", True)
    monkeypatch.chdir(tmp_path)
    calls = []

    def download(**kwargs):
        calls.append(kwargs)
        path = Path(kwargs["local_dir"])
        (path / "1_Pooling").mkdir()
        (path / "config.json").write_text("{}")
        (path / "modules.json").write_text(
            '[{"path":"1_Pooling","type":"test.Pooling"},{"path":"2_Normalize","type":"test.Normalize"}]'
        )
        (path / "1_Pooling" / "config.json").write_text("{}")
        (path / "model.safetensors").write_bytes(b"weights")
        (path / "tokenizer.json").write_text("{}")
        return str(path)

    monkeypatch.setattr("huggingface_hub.snapshot_download", download)
    first = ensure_embedding_model_files()
    monkeypatch.setattr(settings, "EMBEDDING_ALLOW_DOWNLOAD", False)
    assert first == ensure_embedding_model_files()
    assert len(calls) == 1
    assert calls[0]["repo_id"] == "sentence-transformers/all-MiniLM-L6-v2"


@pytest.mark.asyncio
async def test_model_setup_retries_after_failure_and_deduplicates_active_task(monkeypatch):
    from application.use_cases.ai import model_setup

    responses = iter([["Сеть недоступна"], []])
    monkeypatch.setattr(model_setup, "prepare_configured_models", lambda: next(responses))
    setup = model_setup.ModelSetup()
    setup.start()
    first = setup._task
    setup.start()
    assert setup._task is first
    await first
    assert setup.status == {"status": "failed", "errors": ["Сеть недоступна"]}

    setup.start()
    await setup._task
    assert setup.status == {"status": "ready"}
