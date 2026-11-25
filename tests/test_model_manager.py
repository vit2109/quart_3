"""Тесты разрешения путей к моделям (без загрузки весов)."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import settings
from infrastructure.ai.model_config import resolve_model_profile
from infrastructure.ai.model_manager import resolve_gguf_path, ensure_transformers_model, _complete_transformers_model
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
