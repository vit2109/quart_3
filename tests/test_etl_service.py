"""Тесты ETLService."""

from __future__ import annotations

import pytest
import polars as pl

from application.use_cases.etl.etl_service import ETLService
from core.config import settings
from infrastructure.storage import dataset_store


@pytest.fixture
def dataset_id(sample_csv, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    record = dataset_store.save_dataset(
        original_filename="sample.csv",
        content=sample_csv.read_bytes(),
        name="Sample ETL",
    )
    return record["id"]


@pytest.mark.asyncio
async def test_quality_metrics(dataset_id):
    data = await ETLService().quality(dataset_id)
    assert data["rows"] == 4
    assert 0 <= data["completeness"] <= 1
    assert data["duplicate_rows"] == 0


@pytest.mark.asyncio
async def test_process_creates_new_dataset(dataset_id):
    result = await ETLService().process(
        dataset_id,
        {
            "clean_missing": True,
            "remove_duplicates": True,
            "normalize_strings": True,
            "remove_outliers": False,
        },
    )
    assert result["rows_after"] == 4
    assert result["new_dataset"]["id"] != dataset_id


@pytest.mark.asyncio
async def test_preview_matches_cells_by_source_row(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    record = dataset_store.save_dataset(
        original_filename="rows.csv", content=b"id,name,value\n1,First,\n2,  SECOND ,20\n3,Third,30\n",
    )
    preview = await ETLService().preview(record["id"], {"remove_duplicates": False})
    assert preview["rows_removed"] == 1
    assert preview["sample_removed_rows"][0]["row"] == 1
    assert preview["sample_changes"] == [
        {"row": 2, "column": "name", "before": "  SECOND ", "after": "second"},
        {"row": 3, "column": "name", "before": "Third", "after": "third"},
    ]


@pytest.mark.asyncio
async def test_preview_and_process_deduplicate_after_normalization(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    record = dataset_store.save_dataset(
        original_filename="duplicates.csv", content=b"__quart_row_id,name,value\n5,A,1\n5,a,1\n6,B,2\n",
    )
    service = ETLService()
    preview = await service.preview(record["id"], {})
    result = await service.process(record["id"], {})
    assert preview["rows_after"] == result["rows_after"] == 2
    assert preview["sample_removed_rows"][0]["row"] == 2
    from infrastructure.storage.schema_reader import read_dataframe
    frame = read_dataframe(dataset_store.get_dataset_path(result["new_dataset"]["id"]))
    assert frame.columns == ["__quart_row_id", "name", "value"]
    assert frame["name"].to_list() == ["a", "b"]


@pytest.mark.asyncio
async def test_preview_preserves_rows_and_reports_empty_numeric_column(dataset_id, monkeypatch):
    import application.use_cases.etl.etl_service as module

    frame = pl.DataFrame({"id": [1, 2], "empty": pl.Series([None, None], dtype=pl.Int64)})
    monkeypatch.setattr(module, "read_dataframe", lambda _: frame)
    preview = await ETLService().preview(dataset_id, {"clean_missing": False, "remove_outliers": True})
    assert preview["rows_after"] == 2
    assert preview["outlier_columns_skipped"] == ["empty"]
