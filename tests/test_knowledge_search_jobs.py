from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.v1.endpoints.knowledge import SearchRequest, knowledge_search_job, search_knowledge
from application.use_cases.jobs.job_service import JobService, _handle_knowledge_ask, register_default_handlers
from domain.entities.user import UserRole


@pytest.mark.asyncio
async def test_background_search_submits_without_running_model(monkeypatch):
    submit = AsyncMock(return_value={"id": "job-1"})
    ask = AsyncMock()
    monkeypatch.setattr(JobService, "submit", submit)
    monkeypatch.setattr("application.use_cases.knowledge.knowledge_service.KnowledgeService.ask", ask)
    body = SearchRequest(query="оплата", with_llm=True, background=True, mode="keyword", document_id="doc-1")
    response = await search_knowledge(body, None)
    assert response["data"]["job_id"] == "job-1"
    assert response["data"]["llm_timeout"] > 0
    submit.assert_awaited_once_with("knowledge_ask", body.model_dump(exclude={"background", "with_llm"}))
    ask.assert_not_awaited()


@pytest.mark.asyncio
async def test_registered_handler_forwards_search_options(monkeypatch):
    monkeypatch.setattr(JobService, "_handlers", {})
    register_default_handlers()
    assert JobService._handlers["knowledge_ask"] is _handle_knowledge_ask
    ask = AsyncMock(return_value={"llm_status": "completed", "answer": "Ответ"})
    monkeypatch.setattr("application.use_cases.knowledge.knowledge_service.KnowledgeService.ask", ask)
    payload = {"query": "оплата", "mode": "vector", "top_k": 3, "document_id": "doc-1", "collection": "test"}
    result = await JobService._handlers["knowledge_ask"](payload)
    ask.assert_awaited_once_with(**payload)
    assert result["llm_status"] == "completed"


@pytest.mark.asyncio
async def test_search_status_does_not_expose_other_job_types(monkeypatch):
    monkeypatch.setattr(JobService, "get_run", AsyncMock(return_value={"job_type": "report_generate"}))
    with pytest.raises(HTTPException) as error:
        await knowledge_search_job("job-1", None)
    assert error.value.status_code == 404
    run = {"job_type": "knowledge_ask", "status": "completed", "result": {"answer": "Ответ"}}
    monkeypatch.setattr(JobService, "get_run", AsyncMock(return_value=run))
    assert (await knowledge_search_job("job-1", None))["data"] == run


@pytest.mark.asyncio
async def test_original_table_access_uses_role_for_background_submit_and_result(monkeypatch):
    submit = AsyncMock(return_value={"id": "job-1"})
    monkeypatch.setattr(JobService, "submit", submit)
    viewer = SimpleNamespace(role=UserRole.VIEWER)
    analyst = SimpleNamespace(role=UserRole.ANALYST)
    body = SearchRequest(query="Звонки за месяц", with_llm=True, background=True)
    await search_knowledge(body, viewer)
    assert "allow_tables" not in submit.await_args.args[1]
    await search_knowledge(body, analyst)
    assert submit.await_args.args[1]["allow_tables"] is True
    run = {"job_type": "knowledge_ask", "payload": {"allow_tables": True}, "result": {"table_result": {}}}
    monkeypatch.setattr(JobService, "get_run", AsyncMock(return_value=run))
    with pytest.raises(HTTPException) as error:
        await knowledge_search_job("job-1", viewer)
    assert error.value.status_code == 403
    assert (await knowledge_search_job("job-1", analyst))["data"] == run
