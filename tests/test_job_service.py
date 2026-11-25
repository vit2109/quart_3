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


@pytest.mark.asyncio
async def test_scheduled_report_keeps_explicit_empty_fields(monkeypatch):
    generate = AsyncMock(return_value={"id": 1, "name": "Daily"})
    monkeypatch.setattr("application.use_cases.reports.report_service.ReportService.generate", generate)
    await _handle_report_generate({"dataset_id": 1, "group_by": [], "metrics": [], "chart_types": [], "include_research": True})
    assert generate.call_args.kwargs["group_by"] == []
    assert generate.call_args.kwargs["metrics"] == []
    assert generate.call_args.kwargs["chart_types"] == []
    assert generate.call_args.kwargs["include_research"] is True


@pytest.mark.asyncio
async def test_job_progress_from_worker_is_persisted_and_request_scoped(tmp_path, monkeypatch):
    import asyncio
    from core.task_progress import progress, progress_sink

    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("core.db_state.database_available", False)
    async def handler(payload):
        await asyncio.to_thread(progress, "retrieving", "Поиск источников")
        return {"answer": "done"}
    monkeypatch.setattr(JobService, "_handlers", {"test": handler})
    record = job_store.create_run("test", {})
    await JobService()._execute(record["id"], "test", {})
    saved = job_store.get_run(record["id"])
    assert saved["status"] == "completed"
    assert saved["progress"]["stage"] == "retrieving"
    assert progress_sink.get() is None


@pytest.mark.asyncio
async def test_submit_returns_before_optional_database_mirror(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(JobService, "_handlers", {"test": AsyncMock(return_value={"answer": "done"})})
    release = asyncio.Event()
    entered = asyncio.Event()

    async def mirror(run):
        entered.set()
        await release.wait()

    service = JobService()
    monkeypatch.setattr(service, "_mirror_run_to_pg", mirror)
    execute = AsyncMock()
    monkeypatch.setattr(service, "_execute", execute)
    try:
        run = await asyncio.wait_for(service.submit("test", {}), timeout=1)
        assert run["id"]
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert not release.is_set()
    finally:
        release.set()
        await asyncio.sleep(0)
