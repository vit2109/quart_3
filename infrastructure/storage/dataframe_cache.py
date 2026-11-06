"""LRU-кэш Polars DataFrame по пути файла и mtime."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Dict, Tuple

import polars as pl

from core.config import settings

_lock = threading.RLock()
_cache: OrderedDict[Tuple[str, int, int, str], Tuple[float, pl.DataFrame]] = OrderedDict()


def _cache_key(path: Path, variant: str = "") -> Tuple[str, int, int, str]:
    resolved = path.resolve()
    stat = resolved.stat()
    return (str(resolved), stat.st_mtime_ns, stat.st_size, variant)


def get_cached(path: Path, variant: str = "") -> pl.DataFrame | None:
    """Вернуть кэшированный DataFrame или None."""
    if int(settings.DATAFRAME_CACHE_MAX_MB) <= 0:
        clear_cache()
        return None
    if not path.exists():
        return None
    key = _cache_key(path, variant)
    ttl = max(int(getattr(settings, "DATAFRAME_CACHE_TTL", 600)), 60)
    now = time.monotonic()
    with _lock:
        entry = _cache.get(key)
        if entry and now - entry[0] < ttl:
            _cache.move_to_end(key)
            return entry[1]
        _cache.pop(key, None)
    return None


def put_cached(path: Path, df: pl.DataFrame, variant: str = "") -> None:
    """Сохранить DataFrame в кэш."""
    if not path.exists():
        return
    key = _cache_key(path, variant)
    now = time.monotonic()
    with _lock:
        budget = max(0, int(settings.DATAFRAME_CACHE_MAX_MB)) * 1024 * 1024
        for old_key, (created, _) in list(_cache.items()):
            if (
                now - created >= max(int(settings.DATAFRAME_CACHE_TTL), 60)
                or (old_key[0] == key[0] and old_key[3] == key[3])
            ):
                _cache.pop(old_key, None)
        if not budget or df.estimated_size() > budget:
            return
        _cache[key] = (now, df)
        _prune_locked(max_entries=16, max_bytes=budget)


def invalidate_path(path: Path) -> None:
    """Сбросить кэш для файла (после update/delete датасета)."""
    resolved = str(path.resolve())
    with _lock:
        drop = [k for k in _cache if k[0] == resolved]
        for key in drop:
            _cache.pop(key, None)


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _prune_locked(*, max_entries: int, max_bytes: int) -> None:
    size = sum(df.estimated_size() for _, df in _cache.values())
    while _cache and (len(_cache) > max_entries or size > max_bytes):
        _, (_, frame) = _cache.popitem(last=False)
        size -= frame.estimated_size()
