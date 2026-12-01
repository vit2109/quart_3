"""Тесты join наборов."""

from __future__ import annotations

import pytest
import polars as pl

from application.use_cases.datasets.join_service import DatasetJoinService
from core.config import settings
from core.exceptions import ValidationError
from infrastructure.storage import dataset_store


@pytest.fixture
def pair_ids(sample_csv, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    left = dataset_store.save_dataset(
        original_filename="left.csv",
        content=sample_csv.read_bytes(),
        name="Left",
        allow_duplicate=True,
    )
    right = dataset_store.save_dataset(
        original_filename="right.csv",
        content=sample_csv.read_bytes(),
        name="Right",
        allow_duplicate=True,
    )
    return left["id"], right["id"]


@pytest.mark.asyncio
async def test_join_preview(pair_ids):
    left_id, right_id = pair_ids
    result = await DatasetJoinService().preview(
        left_id, right_id, ["region"], ["region"], how="inner"
    )
    assert result["joined_rows"] >= 1
    assert result["sample_rows"]


@pytest.mark.parametrize("how", ["inner", "left", "right", "full", "semi", "anti", "cross"])
def test_join_estimate_matches_result_and_renames_overlaps(how):
    service = DatasetJoinService()
    left = pl.DataFrame({"key": [1, 1, 2, None], "value": [1, 2, 3, 4]})
    right = pl.DataFrame({"id": [1, 1, 3, None], "value": [1, 2, 3, 4], "value__right": [1, 2, 3, 4]})
    left_keys, right_keys = ["key"], ["id"]
    how, right = service._prepare_join(left, right, left_keys, right_keys, how)
    estimate = service._join_estimate(left, right, left_keys, right_keys, how)
    result = service._join_frame(left, right, left_keys, right_keys, how).collect()
    assert estimate["expected_rows"] == result.height
    if how not in {"semi", "anti"}:
        assert "value__right_" in result.columns


@pytest.mark.asyncio
async def test_large_join_returns_estimate_without_sample_or_saved_dataset(pair_ids, monkeypatch):
    monkeypatch.setattr(settings, "JOIN_MAX_ROWS", 1)
    service = DatasetJoinService()
    result = await service.preview(*pair_ids, ["region"], ["region"])
    assert result["over_limit"]
    assert result["sample_rows"] == []
    assert result["expected_rows"] > 1
    with pytest.raises(ValidationError, match="лимите"):
        await service.join_and_save(*pair_ids, ["region"], ["region"])

@pytest.mark.asyncio
async def test_join_save(pair_ids):
    left_id, right_id = pair_ids
    result = await DatasetJoinService().join_and_save(
        left_id, right_id, ["region"], ["region"], how="inner", name="Joined"
    )
    assert result["dataset"]["id"]
    assert result["joined_rows"] >= 1
