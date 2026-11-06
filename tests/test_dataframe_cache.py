"""Тесты кэша DataFrame."""

from infrastructure.storage import dataframe_cache
from infrastructure.storage.schema_reader import read_dataframe, invalidate_dataframe_cache


def test_dataframe_cache_hit(sample_csv, monkeypatch):
    dataframe_cache.clear_cache()
    df1 = read_dataframe(sample_csv, use_cache=True)
    df2 = read_dataframe(sample_csv, use_cache=True)
    assert df1.height == df2.height == 4
    assert df1.columns == df2.columns

    invalidate_dataframe_cache(sample_csv)
    df3 = read_dataframe(sample_csv, use_cache=True)
    assert df3.height == 4


def test_cache_budget_evicts_least_recently_used(tmp_path, monkeypatch):
    import polars as pl
    from core.config import settings

    dataframe_cache.clear_cache()
    monkeypatch.setattr(settings, "DATAFRAME_CACHE_MAX_MB", 1)
    paths = [tmp_path / f"{name}.csv" for name in "abc"]
    for path in paths:
        path.write_text("x\n1\n")
    frame = pl.DataFrame({"x": range(50_000)})  # 400 KB; в бюджет помещаются два
    dataframe_cache.put_cached(paths[0], frame)
    dataframe_cache.put_cached(paths[1], frame)
    assert dataframe_cache.get_cached(paths[0]) is frame
    dataframe_cache.put_cached(paths[2], frame)
    assert dataframe_cache.get_cached(paths[0]) is frame
    assert dataframe_cache.get_cached(paths[1]) is None
    assert dataframe_cache.get_cached(paths[2]) is frame
    dataframe_cache.clear_cache()


def test_expired_cache_entry_is_released(sample_csv, monkeypatch):
    import polars as pl

    dataframe_cache.clear_cache()
    clock = [100.0]
    monkeypatch.setattr(dataframe_cache.time, "monotonic", lambda: clock[0])
    dataframe_cache.put_cached(sample_csv, pl.DataFrame({"x": [1]}))
    clock[0] += 100_000
    assert dataframe_cache.get_cached(sample_csv) is None
    assert not dataframe_cache._cache
