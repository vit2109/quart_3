"""Регрессии валидации и параметров расписаний."""

from unittest.mock import AsyncMock, Mock

import pytest

from application.use_cases.jobs.job_service import JobService, _handle_report_generate
from core.config import settings
from core.scheduler import _parse_cron
from infrastructure.storage import job_store


@pytest.fixture
def schedule_service(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(JobService, "_handlers", {"report_generate": AsyncMock()})
    monkeypatch.setattr("core.db_state.database_available", False)
    return JobService()


@pytest.mark.asyncio
@pytest.mark.parametrize("cron,job_type", [("invalid cron", "report_generate"), ("0 8 * * *", "unknown")])
async def test_invalid_schedule_is_not_saved(schedule_service, cron, job_type):
    with pytest.raises(ValueError):
        await schedule_service.create_schedule("Daily", job_type, {}, cron)
    assert job_store.list_schedules() == []


@pytest.mark.asyncio
async def test_registration_failure_rolls_back(schedule_service, monkeypatch):
    monkeypatch.setattr("core.scheduler.register_schedule", Mock(side_effect=RuntimeError("Unavailable")))
    with pytest.raises(RuntimeError):
        await schedule_service.create_schedule("Daily", "report_generate", {}, "0 8 * * *")
    assert job_store.list_schedules() == []


@pytest.mark.asyncio
async def test_invalid_schedule_stays_disabled(schedule_service):
    schedule = job_store.create_schedule("Legacy", "report_generate", {}, "invalid cron")
    job_store.update_schedule(schedule["id"], enabled=False)
    with pytest.raises(ValueError):
        await schedule_service.toggle_schedule(schedule["id"], True)
    assert job_store.get_schedule(schedule["id"])["enabled"] is False


def test_cron_explicitly_uses_utc():
    assert str(_parse_cron("0 8 * * *").timezone) == "UTC"


@pytest.mark.asyncio
async def test_scheduled_report_preserves_chart_metric(monkeypatch):
    generate = AsyncMock(return_value={"id": 1, "name": "Daily"})
    monkeypatch.setattr("application.use_cases.reports.report_service.ReportService.generate", generate)
    await _handle_report_generate({"dataset_id": 1, "chart_metric": "amount"})
    assert generate.call_args.kwargs["chart_metric"] == "amount"
