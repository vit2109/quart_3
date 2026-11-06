"""Регрессии полного экспорта: объём, выборка, схема и HTTP-имя файла."""

import csv
import io
import json
from datetime import date

import fastexcel
import polars as pl
import pytest

from application.use_cases.export.export_service import ExportService
from core.config import settings
from infrastructure.storage import dataset_store


@pytest.fixture
def export_dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    df = pl.DataFrame({"id": range(1505), "amount": range(1505)})
    return dataset_store.save_dataset(
        original_filename="sales.csv", content=df.write_csv().encode(), name="Продажи",
    )["id"]


@pytest.mark.parametrize("file_format", ["csv", "json", "xlsx"])
def test_export_contains_all_rows(export_dataset, file_format):
    raw, _, _ = ExportService().export_bytes(
        export_dataset, file_format=file_format, limit=10, offset=500,
        sort_by="id", sort_dir="desc",
    )
    if file_format == "csv":
        rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    elif file_format == "json":
        data = json.loads(raw)
        assert data["meta"]["total_rows"] == 1505
        rows = data["rows"]
    else:
        rows = fastexcel.read_excel(raw).load_sheet(0).to_polars().to_dicts()
    assert len(rows) == 1505
    assert int(rows[0]["id"]) == 1504
    assert int(rows[-1]["id"]) == 0


def test_preview_and_export_share_filters_and_aggregations(export_dataset):
    service = ExportService()
    options = dict(
        mode="grouped", group_by=["id"],
        filters=[{"column": "id", "op": "gte", "value": 100}],
        aggregations=[{"column": "amount", "agg": "sum", "alias": "total"}],
        sort_by="id", sort_dir="desc",
    )
    preview = service.query(export_dataset, limit=10, **options)
    raw, _, _ = service.export_bytes(export_dataset, file_format="json", **options)
    data = json.loads(raw)
    assert len(preview["rows"]) == 10
    assert len(data["rows"]) == preview["total_rows"] == 1405
    assert preview["rows"] == data["rows"][:10]


def test_csv_export_exceeds_old_100000_limit(monkeypatch):
    service = ExportService()
    monkeypatch.setattr(service, "_load", lambda _: pl.DataFrame({"id": range(100_005)}))
    monkeypatch.setattr(dataset_store, "get_dataset", lambda _: {"name": "Large"})
    raw, _, _ = service.export_bytes(1)
    assert len(raw.decode("utf-8-sig").splitlines()) == 100_006


def test_empty_xlsx_preserves_columns_and_types(monkeypatch):
    service = ExportService()
    frame = pl.DataFrame({"date": [date(2026, 1, 1)], "amount": [42]}).head(0)
    monkeypatch.setattr(service, "_load", lambda _: frame)
    monkeypatch.setattr(dataset_store, "get_dataset", lambda _: {})
    raw, _, _ = service.export_bytes(1, file_format="xlsx")
    exported = fastexcel.read_excel(raw).load_sheet(0).to_polars()
    assert exported.columns == ["date", "amount"]
    assert exported.height == 0


def test_http_export_unicode_filename(api_client, auth_headers, export_dataset):
    response = api_client.post(
        f"/api/v1/export/download/{export_dataset}?format=csv",
        json={"limit": 100, "offset": 1000}, headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert "%D0%9F" in response.headers["content-disposition"]
    assert len(response.content.decode("utf-8-sig").splitlines()) == 1506
