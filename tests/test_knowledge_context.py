import asyncio
from threading import Event
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import settings
from core.exceptions import AIError, ValidationError
from infrastructure.ai.execution import cancellation_event

from application.use_cases.knowledge.knowledge_service import KnowledgeService
from infrastructure.ai.context_planner import plan_context


def test_no_evidence_never_calls_llm():
    service = KnowledgeService()
    service._search_blocking = MagicMock(return_value={"results": [], "retrieval": {"mode": "keyword"}})
    service.llm = MagicMock()
    result = service._ask_blocking("Нет сведений", "hybrid", 5, None, "quart_knowledge")
    assert result["llm_status"] == "insufficient_evidence"
    service.llm.generate_context_sync.assert_not_called()


def test_definition_reaches_model_as_exact_excerpt_with_original_offset():
    service = KnowledgeService()
    prefix = "Предыдущий пункт.\n12) "
    definition = "Оператор связи — организация, оказывающая услуги по лицензии;"
    text = prefix + definition + "\n13) Соседний пункт."
    service.llm = MagicMock()

    def generate(context, question, **kwargs):
        plan = plan_context(context, question, kwargs["system"], count_tokens=lambda _: 50,
                            context_size=1000, output_tokens=256)
        assert [s["text"] for s in plan["context"]["knowledge_sources"]] == [definition]
        return {**plan, "text": "Ответ [K1]"}

    service.llm.generate_context_sync.side_effect = generate
    result = service._answer_blocking("Кто такой оператор связи?", "hybrid", {"results": [
        {"id": "complete", "text": text, "metadata": {"document_title": "Закон", "page_number": 2},
         "definition_span": {"start": len(prefix), "end": len(prefix) + len(definition)}},
        {"id": "noise", "text": "Оператор связи обязан подать отчёт."},
    ]})
    source, = result["sources"]
    assert source["excerpt"] == definition
    assert source["excerpt_start"] == len(prefix)
    assert source["text"] == text
    assert source["page_number"] == 2


def test_rag_returns_only_used_sources_with_exact_excerpts_and_diagnostics():
    service = KnowledgeService()
    text = "Общие условия. " * 150 + "Оплата по квитанции 7654321: 15000 рублей." + " Дополнение." * 100
    service._search_blocking = MagicMock(return_value={"results": [
        {"id": f"c{i}", "text": text, "metadata": {"document_title": "Договор", "page_number": i}}
        for i in range(1, 8)
    ], "retrieval": {"mode": "keyword", "warnings": ["Векторный поиск недоступен"]}})
    service.llm = MagicMock()
    def generate(context, question, **kwargs):
        plan = plan_context(context, question, kwargs["system"], count_tokens=lambda msgs: sum(len(m["content"]) // 4 for m in msgs),
                            context_size=1600, output_tokens=700)
        return {"text": "Ответ [K1]", "context": plan["context"], "inference": plan["inference"]}
    service.llm.generate_context_sync.side_effect = generate
    result = service._ask_blocking("квитанции 7654321", "hybrid", 7, None, "quart_knowledge")
    assert result["sources"][0]["source_id"] == "K1"
    assert result["context_coverage"]["truncated"] is True
    assert result["retrieval"]["warnings"]
    for source in result["sources"]:
        assert source["text"] == text
        assert text[source["excerpt_start"]:source["excerpt_start"] + len(source["excerpt"])] == source["excerpt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [AIError("Не удалось загрузить модель"), RuntimeError("backend failure")])
async def test_model_failure_preserves_search_results(error):
    service = KnowledgeService()
    search = {"results": [{"id": "c1", "text": "Полезный фрагмент"}], "retrieval": {"mode": "keyword"}}
    service.search = AsyncMock(return_value=search)
    service._answer_blocking = MagicMock(side_effect=error)
    result = await service.ask("вопрос")
    assert result["llm_status"] == "failed"
    assert result["search"] == search
    assert result["answer"] == ""
    assert str(error) in result["llm_error"]


@pytest.mark.asyncio
async def test_timeout_preserves_hits_and_cancels_worker(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TIMEOUT", 1)
    service = KnowledgeService()
    search = {"results": [{"id": "c1", "text": "Фрагмент"}]}
    service.search = AsyncMock(return_value=search)
    finished = Event()

    def answer(*args):
        event = cancellation_event()
        assert event.wait(3)
        finished.set()

    service._answer_blocking = answer
    result = await service.ask("вопрос")
    assert result["llm_status"] == "timeout"
    assert result["search"] == search
    assert await asyncio.to_thread(finished.wait, 2)


@pytest.mark.asyncio
async def test_search_failure_is_not_reported_as_model_failure():
    service = KnowledgeService()
    service.search = AsyncMock(side_effect=ValidationError("Query is empty"))
    with pytest.raises(ValidationError):
        await service.ask("")


def test_empty_model_answer_is_detected():
    service = KnowledgeService()
    service.llm = MagicMock()
    service.llm.generate_context_sync.return_value = {"text": "  "}
    with pytest.raises(AIError, match="пустой"):
        service._answer_blocking("вопрос", "hybrid", {"results": [{"id": "c1", "text": "Фрагмент"}]})


def test_rag_respects_short_answer_budget(monkeypatch):
    monkeypatch.setattr(settings, "RAG_MAX_TOKENS", 256)
    monkeypatch.setattr(settings, "LLM_MAX_TOKENS", 100)
    service = KnowledgeService()
    service.llm = MagicMock()
    service.llm.generate_context_sync.return_value = {
        "text": "Ответ", "context": {"knowledge_sources": [{"source_id": "K1", "text": "Фрагмент"}]}, "inference": {},
    }
    service._answer_blocking("вопрос", "hybrid", {"results": [{"id": "c1", "text": "Фрагмент"}]})
    assert service.llm.generate_context_sync.call_args.kwargs["max_tokens"] == 100
    assert service.llm.generate_context_sync.call_args.kwargs["repetition_penalty"] == 1.0
