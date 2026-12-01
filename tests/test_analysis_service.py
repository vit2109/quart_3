"""Тесты AnalysisService."""

from __future__ import annotations

import pytest
import polars as pl

from application.use_cases.analysis.analysis_service import AnalysisService
from core.config import settings
from core.exceptions import ValidationError
from infrastructure.storage import dataset_store


@pytest.fixture
def dataset_id(sample_csv, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    record = dataset_store.save_dataset(
        original_filename="sample.csv",
        content=sample_csv.read_bytes(),
        name="Sample",
    )
    return record["id"]


@pytest.mark.asyncio
async def test_statistics(dataset_id):
    svc = AnalysisService()
    result = await svc.get_statistics(dataset_id, columns=["amount"])
    assert result["rows"] == 4
    assert "amount" in result["stats"]
    assert result["stats"]["amount"]["mean"] == 187.5


@pytest.mark.asyncio
async def test_correlations(dataset_id):
    svc = AnalysisService()
    result = await svc.get_correlations(dataset_id, "pearson")
    assert "amount" in result["columns"]
    assert "qty" in result["columns"]
    matrix = result["matrix"]
    assert matrix["amount"]["amount"] == 1.0
    assert matrix["amount"]["qty"] is not None


@pytest.mark.asyncio
async def test_compare_periods(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path))
    csv_content = (
        "date,amount,qty\n"
        "2024-01-05,100,10\n"
        "2024-01-20,200,20\n"
        "2024-02-05,150,15\n"
        "2024-02-20,300,30\n"
    ).encode("utf-8")
    record = dataset_store.save_dataset(
        original_filename="periods.csv",
        content=csv_content,
        name="Periods",
    )
    svc = AnalysisService()
    result = await svc.compare_periods(
        record["id"],
        "date",
        {"from": "2024-01-01", "to": "2024-01-31"},
        {"from": "2024-02-01", "to": "2024-02-29"},
        metrics=["amount"],
    )
    assert result["period_a"]["row_count"] == 2
    assert result["period_b"]["row_count"] == 2
    metric = result["metrics"][0]
    assert metric["column"] == "amount"
    assert metric["delta"]["sum"] == 150.0


def test_anomalies_skip_zero_scores_and_cut_ties_by_input_order():
    service = AnalysisService()
    assert service._detect_anomalies_from_df(pl.DataFrame({"v": [7] * 20}), 1, ["v"])["anomaly_count"] == 0
    result = service._detect_anomalies_from_df(pl.DataFrame({"v": [0, 10] * 10}), 1, ["v"])
    assert result["anomaly_count"] == 2
    assert [row["v"] for row in result["anomalies"]] == [0, 10]


def test_forecast_rejects_invalid_dates_and_preserves_zero_recent_mean(monkeypatch):
    service = AnalysisService()
    bad = pl.DataFrame({"date": ["not a date", "still not a date"], "value": [10, 20]})
    monkeypatch.setattr(service, "_load", lambda _: bad)
    with pytest.raises(ValidationError, match="распознать даты"):
        service._forecast_blocking(1, "date", "value", 1)
    good = pl.DataFrame({"date": [f"2026-01-{day:02d}" for day in range(1, 9)], "value": [7, *([0] * 7)]})
    monkeypatch.setattr(service, "_load", lambda _: good)
    result = service._forecast_blocking(1, "date", "value", 1)
    assert result["step_unit"] == "observation"
    assert result["forecast"][0]["yhat"] == -1
