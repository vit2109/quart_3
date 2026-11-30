from __future__ import annotations

import logging
import json
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

from core.config import settings
from core.exceptions import AIError, ValidationError
from core.task_progress import progress
from infrastructure.ai.device_utils import (
    cuda_available,
    resolve_llm_device,
    torch_dtype_for_device,
)
from infrastructure.ai.model_config import ModelProfileConfig, resolve_model_profile

logger = logging.getLogger(__name__)
_download_lock = threading.Lock()


def models_dir(profile: Optional[ModelProfileConfig] = None) -> Path:
    cfg = profile or resolve_model_profile("main")
    path = Path(cfg.llama_models_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_gguf_path(profile: Optional[ModelProfileConfig] = None) -> Path:
    """Путь к GGUF: из llama_model_path профиля или models/<default>."""
    cfg = profile or resolve_model_profile("main")
    if cfg.llama_model_path:
        configured = Path(cfg.llama_model_path)
        if cfg.selected_format == "gguf" or configured.is_file():
            return configured.resolve()
        portable = Path(cfg.llama_models_dir) / configured.name
        if portable.is_file():
            return portable.resolve()
    return (models_dir(cfg) / cfg.llama_gguf_file).resolve()


def list_local_models() -> list[dict]:
    """Сканирует каталог models/ и возвращает доступные GGUF-модели."""
    cfg = resolve_model_profile("main")
    root = models_dir(cfg)
    seen: set[str] = set()
    items: list[dict] = []

    default_path = resolve_gguf_path(cfg)
    if default_path.is_file() and default_path.suffix.lower() == ".gguf" and default_path.stat().st_size > 1_000:
        key = str(default_path.resolve())
        seen.add(key)
        items.append(
            {
                "id": key,
                "name": default_path.name,
                "path": key,
                "type": "gguf",
                "size_mb": round(default_path.stat().st_size / 1e6, 1),
                "is_default": True,
                "source": "env",
            }
        )

    for gguf in sorted(root.rglob("*.gguf")):
        try:
            if not gguf.is_file() or gguf.stat().st_size < 1_000_000:
                continue
        except OSError:
            continue
        key = str(gguf.resolve())
        if key in seen:
            continue
        seen.add(key)
        try:
            rel = gguf.relative_to(root)
            label = str(rel).replace("\\", "/")
        except ValueError:
            label = gguf.name
        items.append(
            {
                "id": key,
                "name": gguf.name,
                "label": label,
                "path": key,
                "type": "gguf",
                "size_mb": round(gguf.stat().st_size / 1e6, 1),
                "is_default": False,
                "source": "local",
            }
        )

    return items


def list_selectable_models() -> list[dict]:
    """Локальные GGUF и полностью скачанные каталоги Transformers."""
    items = list_local_models()
    cfg = resolve_model_profile("main")
    root = models_dir(cfg)
    configured = Path(cfg.transformers_model_id)
    candidates = [configured]
    candidates.extend(
        config.parent for config in sorted(root.rglob("config.json"))
        if not any(part.startswith(".") or part == "embedding" for part in config.relative_to(root).parts)
    )
    seen = set()
    for candidate in candidates:
        path = candidate.resolve()
        if path in seen or not _ready_transformers_model(path) or not _is_language_model(path):
            continue
        seen.add(path)
        items.append({
            "id": str(path), "path": str(path), "name": path.name,
            "label": path.name.replace("__", "/"), "type": "transformers",
            "is_default": False, "source": "local",
        })
    return items


def _is_language_model(path: Path) -> bool:
    try:
        config = json.loads((path / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(config, dict):
        return False
    architectures = config.get("architectures") or []
    return bool(
        "AutoModelForCausalLM" in (config.get("auto_map") or {})
        or any("ForCausalLM" in architecture or architecture == "GPT2LMHeadModel"
               for architecture in architectures if isinstance(architecture, str))
    )


def validate_model_selection(path: str) -> str:
    candidate = str(Path(path).resolve())
    if any(model["path"] == candidate for model in list_selectable_models()):
        return candidate
    raise ValidationError("Выбранная модель отсутствует в списке локальных моделей.")


def ensure_gguf_model(profile: Optional[ModelProfileConfig] = None) -> Path:
    """Скачивает GGUF с Hugging Face, если файла нет локально."""
    cfg = profile or resolve_model_profile("main")
    target = resolve_gguf_path(cfg)
    if target.is_file() and target.stat().st_size >= 1_000_000:
        return target

    if cfg.selected_format == "gguf":
        raise AIError("Выбранный GGUF-файл отсутствует или загружен не полностью.")

    if not settings.LLM_ALLOW_DOWNLOAD:
        raise AIError("GGUF-модель отсутствует локально. Подготовьте модель до запуска сервера.")

    repo = cfg.llama_hf_repo
    filename = cfg.llama_gguf_file
    logger.info("Downloading GGUF %s/%s -> %s", repo, filename, target)

    try:
        from huggingface_hub import hf_hub_download
    except ImportError as e:
        raise AIError(
            "Для скачивания GGUF нужен huggingface-hub. Выполните: uv add huggingface-hub"
        ) from e

    with _download_lock:
        target = resolve_gguf_path(cfg)
        if target.is_file() and target.stat().st_size >= 1_000_000:
            return target
        try:
            progress("model_download", f"Скачивание модели {filename}")
            downloaded = Path(hf_hub_download(repo_id=repo, filename=filename, local_dir=str(models_dir(cfg))))
            if not downloaded.is_file() or downloaded.stat().st_size < 1_000_000:
                raise OSError("получен неполный файл весов")
            return downloaded.resolve()
        except Exception as exc:
            raise AIError(f"Не удалось скачать GGUF-модель {filename}: {exc}") from exc


def ensure_transformers_model(profile: Optional[ModelProfileConfig] = None) -> str:
    """Вернуть готовый локальный каталог или скачать недостающие файлы."""
    cfg = profile or resolve_model_profile("main")
    model_id = cfg.transformers_model_id
    configured = Path(model_id)
    model_root = models_dir(cfg)
    local_path = configured.is_absolute() or model_id.startswith(("./", "../", ".\\", "..\\")) or "\\" in model_id
    folder_name = configured.name if local_path else model_id.replace("/", "__")
    local_dir = model_root / "hf" / folder_name
    for candidate in (configured, local_dir, model_root / folder_name):
        if _ready_transformers_model(candidate):
            return str(candidate.resolve())
    if cfg.selected_format or local_path or not settings.LLM_ALLOW_DOWNLOAD:
        raise AIError(
            f"Модель {model_id} не подготовлена локально. "
            "Проверьте папку модели, TRANSFORMERS_MODEL_ID и LLM_ALLOW_DOWNLOAD."
        )
    with _download_lock:
        if _ready_transformers_model(local_dir):
            return str(local_dir.resolve())
        try:
            from huggingface_hub import snapshot_download

            progress("model_download", f"Скачивание модели {model_id}")
            snapshot_download(
                repo_id=model_id, local_dir=str(local_dir), max_workers=2,
                allow_patterns=["*.json", "*.safetensors", "*.txt", "*.model", "*.jinja", "*.py"],
            )
            if not _ready_transformers_model(local_dir):
                raise OSError("в каталоге нет полного комплекта весов и токенизатора")
            return str(local_dir.resolve())
        except Exception as exc:
            raise AIError(f"Не удалось скачать модель {model_id}: {exc}") from exc


def _ready_transformers_model(path: Path) -> bool:
    return _complete_transformers_model(path) and any(
        (path / name).is_file()
        for name in ("tokenizer.json", "tokenizer.model", "spiece.model", "sentencepiece.bpe.model",
                     "vocab.txt", "vocab.json", "tekken.json")
    )


def _complete_transformers_model(path: Path) -> bool:
    """Do not treat a partial multi-shard download as an offline-ready model."""
    if not (path / "config.json").is_file():
        return False
    index = path / "model.safetensors.index.json"
    if index.is_file():
        try:
            shards = set(json.loads(index.read_text(encoding="utf-8"))["weight_map"].values())
            return bool(shards) and all((path / shard).is_file() and (path / shard).stat().st_size > 0 for shard in shards)
        except (OSError, ValueError, KeyError, TypeError):
            return False
    return (path / "model.safetensors").is_file() and (path / "model.safetensors").stat().st_size > 0


_llama_lock = threading.Lock()
_llama_instances: Dict[str, object] = {}
_llama_paths: Dict[str, str] = {}

_tf_lock = threading.Lock()
_tf_models: Dict[str, object] = {}
_tf_tokenizers: Dict[str, object] = {}
_tf_model_ids: Dict[str, str] = {}
_MODEL_CACHE_LIMIT = 2


def _profile_key(profile: Optional[ModelProfileConfig] = None) -> ModelProfileConfig:
    return profile or resolve_model_profile("main")


def get_llama_cpp_model(profile: Optional[ModelProfileConfig] = None):
    """Ленивая загрузка GGUF через llama-cpp-python (in-process)."""
    cfg = _profile_key(profile)
    cache_key = cfg.cache_key
    try:
        from llama_cpp import Llama
    except ImportError as e:
        raise AIError(
            "Пакет llama-cpp-python не установлен или не собран. "
            "На Windows нужен Visual Studio Build Tools, либо используйте backend=transformers. "
            f"Детали: {e}"
        ) from e

    gguf = ensure_gguf_model(cfg)
    path = str(gguf.resolve())
    with _llama_lock:
        if cache_key in _llama_instances and _llama_paths.get(cache_key) == path:
            _llama_instances[cache_key] = _llama_instances.pop(cache_key)
            return _llama_instances[cache_key]
        if len(_llama_instances) >= _MODEL_CACHE_LIMIT and cache_key not in _llama_instances:
            oldest = next(iter(_llama_instances))
            del _llama_instances[oldest], _llama_paths[oldest]
        n_ctx = settings.LLAMA_CONTEXT_SIZE
        n_threads = settings.LLAMA_N_THREADS or 4
        llama_kwargs: dict = {
            "model_path": path,
            "n_ctx": n_ctx,
            "n_threads": n_threads,
            "verbose": False,
        }
        if cuda_available() and int(getattr(settings, "LLAMA_N_GPU_LAYERS", 0) or 0) != 0:
            n_gpu = int(settings.LLAMA_N_GPU_LAYERS)
            llama_kwargs["n_gpu_layers"] = n_gpu
            logger.info(
                "Loading llama-cpp model [%s] %s (ctx=%s, threads=%s, n_gpu_layers=%s)",
                cfg.name,
                path,
                n_ctx,
                n_threads,
                n_gpu,
            )
        else:
            logger.info(
                "Loading llama-cpp model [%s] %s (ctx=%s, threads=%s, CPU)",
                cfg.name,
                path,
                n_ctx,
                n_threads,
            )
        instance = Llama(**llama_kwargs)
        _llama_instances[cache_key] = instance
        _llama_paths[cache_key] = path
        return instance


def _load_transformers_from_gguf(
    torch,
    AutoTokenizer,
    AutoModelForCausalLM,
    profile: ModelProfileConfig,
) -> Tuple[object, object, str]:
    """Загрузка локального GGUF через transformers (без llama-cpp и без HF-сервера)."""
    try:
        import gguf  # noqa: F401
    except ImportError as e:
        raise AIError("Для GGUF через transformers нужен пакет gguf: uv add gguf") from e

    gguf_path = ensure_gguf_model(profile)
    model_dir = str(gguf_path.parent)
    filename = gguf_path.name
    device = resolve_llm_device()
    dtype = torch_dtype_for_device(device)
    logger.info(
        "Loading transformers from local GGUF [%s]: %s (%s, %s)",
        profile.name,
        gguf_path,
        device,
        dtype,
    )
    tokenizer = AutoTokenizer.from_pretrained(
        model_dir,
        gguf_file=filename,
        trust_remote_code=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        model_dir,
        gguf_file=filename,
        dtype=dtype,
        trust_remote_code=True,
        low_cpu_mem_usage=True,
    )
    model = model.to(device)
    model.eval()
    return tokenizer, model, f"gguf:{filename}"


def _load_transformers_from_hf(
    torch,
    AutoTokenizer,
    AutoModelForCausalLM,
    profile: ModelProfileConfig,
) -> Tuple[object, object, str]:
    """Загрузка Hugging Face safetensors/bin модели."""
    model_ref = ensure_transformers_model(profile)
    device = resolve_llm_device()
    dtype = torch_dtype_for_device(device)
    logger.info(
        "Loading transformers model [%s]: %s (%s, %s)",
        profile.name,
        model_ref,
        device,
        dtype,
    )
    tokenizer = AutoTokenizer.from_pretrained(model_ref, trust_remote_code=True)
    load_kwargs = {
        "dtype": dtype,
        "trust_remote_code": True,
        "low_cpu_mem_usage": True,
    }
    try:
        if device == "cuda":
            model = AutoModelForCausalLM.from_pretrained(
                model_ref,
                device_map="auto",
                **load_kwargs,
            )
        else:
            model = AutoModelForCausalLM.from_pretrained(model_ref, **load_kwargs)
            model = model.to("cpu")
    except Exception:
        model = AutoModelForCausalLM.from_pretrained(model_ref, **load_kwargs)
        model = model.to(device)
    model.eval()
    return tokenizer, model, model_ref


def _transformers_cache_key(profile: ModelProfileConfig) -> str:
    if profile.selected_format == "gguf":
        return "selected:" + profile.cache_key
    return profile.cache_key


def transformers_model_name(profile: ModelProfileConfig) -> str:
    with _tf_lock:
        ref = _tf_model_ids.get(_transformers_cache_key(profile), profile.transformers_model_id)
    if Path(ref).is_absolute():
        return Path(ref).name.replace("__", "/")
    return ref


def get_transformers_pipeline(profile: Optional[ModelProfileConfig] = None):
    """Ленивая загрузка модели через transformers (in-process)."""
    cfg = _profile_key(profile)
    try:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
    except ImportError as e:
        raise AIError(
            "Нужны пакеты transformers и torch. Выполните: uv add transformers torch"
        ) from e

    prefer_gguf = cfg.selected_format != "transformers" and resolve_gguf_path(cfg).is_file()
    if cfg.selected_format == "gguf" and not prefer_gguf:
        raise AIError("Выбранный GGUF-файл отсутствует.")
    cache_key = _transformers_cache_key(cfg)

    with _tf_lock:
        if (
            cache_key in _tf_models
            and cache_key in _tf_tokenizers
            and _tf_model_ids.get(cache_key)
        ):
            _tf_models[cache_key] = _tf_models.pop(cache_key)
            return _tf_tokenizers[cache_key], _tf_models[cache_key], torch
        if len(_tf_models) >= _MODEL_CACHE_LIMIT:
            oldest = next(iter(_tf_models))
            del _tf_models[oldest], _tf_tokenizers[oldest], _tf_model_ids[oldest]

        errors: list[str] = []
        if prefer_gguf:
            try:
                tokenizer, model, model_ref = _load_transformers_from_gguf(
                    torch, AutoTokenizer, AutoModelForCausalLM, cfg
                )
                _tf_tokenizers[cache_key] = tokenizer
                _tf_models[cache_key] = model
                _tf_model_ids[cache_key] = model_ref
                return tokenizer, model, torch
            except Exception as e:
                if cfg.selected_format == "gguf":
                    raise AIError(f"Не удалось загрузить выбранную GGUF-модель: {e}") from e
                logger.warning("GGUF via transformers failed [%s]: %s", cfg.name, e)
                errors.append(f"gguf: {e}")

        try:
            tokenizer, model, model_ref = _load_transformers_from_hf(
                torch, AutoTokenizer, AutoModelForCausalLM, cfg
            )
            _tf_tokenizers[cache_key] = tokenizer
            _tf_models[cache_key] = model
            _tf_model_ids[cache_key] = model_ref
            return tokenizer, model, torch
        except Exception as e:
            errors.append(f"hf: {e}")
            raise AIError(
                f"Не удалось загрузить модель transformers [{cfg.name}]. "
                + "; ".join(errors)
            ) from e
