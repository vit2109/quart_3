import asyncio
import json
from threading import Event
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import settings
from core.exceptions import AIError, ValidationError
from infrastructure.ai.execution import cancellation_event

from application.use_cases.knowledge.knowledge_service import KnowledgeService
from application.use_cases.knowledge.query_pipeline import ROUTING_SYSTEM, TABLE_SYSTEM, QuestionPlan
from infrastructure.ai.context_planner import plan_context
from infrastructure.knowledge import chunk_store, document_parser, document_store
from infrastructure.storage import dataset_store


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
    service.llm = MagicMock()
    service.llm.generate_context_sync.return_value = {"text": '{"intent":"documents"}'}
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
    service.llm = MagicMock()
    service.llm.generate_context_sync.return_value = {"text": '{"intent":"documents"}'}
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


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
async def test_question_counts_full_table_and_preserves_period(tmp_path, monkeypatch, linked):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "KNOWLEDGE_DIR", str(tmp_path / "knowledge"))
    content = b"date,event\n" + b"2026-10-01,phone\n" * 5100 + b"2026-10-31,phone\n2026-11-01,phone\n"
    extra = {"columns": ["date", "event"]}
    if linked:
        dataset = dataset_store.save_dataset(original_filename="calls.csv", content=content)
        extra.update(dataset_id=dataset["id"], dataset_created_at=dataset["created_at"])
    doc = document_store.save_document(original_filename="calls.csv", content=b"partial snapshot" if linked else content,
                                       title="Звонки", source_type="dataset" if linked else "tabular", extra_meta=extra)
    service = KnowledgeService()
    service.search = AsyncMock()
    service.llm = MagicMock()

    def generate(context, question, *, system, **kwargs):
        assert system == TABLE_SYSTEM
        assert [column["name"] for column in context["columns"]] == ["date", "event"]
        return {"text": json.dumps({
            "period": {"column": "date", "start": "2026-10-31", "end": "2026-10-31"},
            "aggregations": [{"column": "*", "agg": "count", "alias": "Звонки"}],
        })}

    service.llm.generate_context_sync.side_effect = generate
    result = await service.ask("Сколько было звонков 31.10.2026?", allow_tables=True, document_id=doc["id"])
    assert result["answer"] == "Количество строк: 1 [T1]."
    assert result["table_result"]["source_rows"] == 5102
    assert result["table_result"]["filtered_rows"] == 1
    service.search.assert_not_awaited()

    service.llm.generate_context_sync.side_effect = None
    service.llm.generate_context_sync.return_value = {"text": json.dumps({
        "period": {"column": "date", "start": "2027-09-01", "end": "28"},
        "aggregations": [{"column": "*", "agg": "count", "alias": "Число_2027"}],
    })}
    calendar_result = await service.ask("Сколько было звонков в ноябре 2026 года?", allow_tables=True)
    assert calendar_result["answer"] == "Количество строк: 1 [T1]."
    assert calendar_result["table_result"]["plan"]["period"] == {
        "column": "date", "start": "2026-11-01", "end": "2026-11-30",
    }
    assert calendar_result["table_result"]["plan"]["aggregations"][0]["alias"] == "Количество строк"

    service.llm.generate_context_sync.return_value = {"text": '{"aggregations":[{"column":"*","agg":"count"}]}'}
    service.search.return_value = {"results": []}
    failure = await service.ask("Сколько было звонков за последний квартал?", allow_tables=True)
    assert failure["llm_status"] == "clarification_needed"
    assert "границы периода" in failure["pipeline"]["warnings"][0]


@pytest.mark.asyncio
async def test_model_rewrites_query_and_uses_same_section_neighbors(monkeypatch):
    from application.use_cases.knowledge import knowledge_service

    collection = "quart_knowledge"
    parts = document_parser.chunk_text(
        "# Процедура\n\nПеред эскалацией регистрируют обращение.\n\n"
        "Эскалация производится после подтверждения.\n\nСрок уведомления — один час.\n\n"
        "# Иная процедура\n\nСведения об отдельном процессе.", chunk_size=55, overlap=10,
        base_metadata={"document_id": "doc", "source_type": "text"},
    )
    records = [{"id": f"c{i}", "document_id": "doc", "collection": collection, **part} for i, part in enumerate(parts)]
    focus = next(record for record in records if record["text"].startswith("Эскалация"))
    monkeypatch.setattr(chunk_store, "all_chunks", lambda scope: records if scope == collection else [])
    monkeypatch.setattr(knowledge_service, "interpret_question", lambda *args: QuestionPlan(
        intent="documents", search_query="Как выполняется эскалация обращения?"
    ))
    service = KnowledgeService()
    service.search = AsyncMock(return_value={"results": [focus], "collection": collection})
    service.llm = MagicMock()

    def generate(context, question, **kwargs):
        planned = plan_context(context, question, kwargs["system"], count_tokens=lambda _: 100,
                               context_size=1000, output_tokens=256)
        source, = planned["context"]["knowledge_sources"]
        assert "регистрируют обращение" in source["section_context"]["before"]
        assert "один час" in source["section_context"]["after"]
        assert "отдельном процессе" not in str(source)
        return {**planned, "text": "В течение часа [K1]."}

    service.llm.generate_context_sync.side_effect = generate
    result = await service.ask("Что будет дальше?")
    assert service.search.await_args.args == ("Как выполняется эскалация обращения?",)
    assert result["sources"][0]["section_context"]["after"] == "Срок уведомления — один час."


@pytest.mark.asyncio
async def test_mixed_question_scopes_text_retrieval_and_keeps_table_when_answer_fails(monkeypatch):
    from application.use_cases.knowledge import knowledge_service

    documents = [
        {"id": "calls", "source_type": "tabular", "title": "Журнал звонков"},
        {"id": "rules", "source_type": "text", "title": "Регламент"},
        {"id": "other", "source_type": "text", "collection": "private"},
    ]
    monkeypatch.setattr(document_store, "list_documents", lambda: documents)
    table = {
        "source_id": "T1", "title": "Журнал звонков", "rows": [{"Звонки": 12}], "total_rows": 1,
        "plan": {"filters": [], "period": {"column": "date", "start": "2026-10-01", "end": "2026-10-31"}},
    }
    monkeypatch.setattr(knowledge_service, "calculate_table", lambda *args: table)
    service = KnowledgeService()
    service.search = AsyncMock(return_value={"results": [
        {"id": "rule", "text": "Срок ответа — 24 часа.", "metadata": {"source_type": "text"}},
    ]})
    service.llm = MagicMock()

    def generate(context, question, *, system, **kwargs):
        if system == ROUTING_SYSTEM:
            assert context["tables"][0]["number"] == 1
            return {"text": '{"intent":"both","table_number":1}'}
        assert context["knowledge_table"]["rows"] == [{"Звонки": 12}]
        assert "Срок ответа" in context["knowledge_sources"][0]["text"]
        raise AIError("Ответ недоступен")

    service.llm.generate_context_sync.side_effect = generate
    result = await service.ask("Сколько было звонков в октябре и какой срок указан в регламенте?", allow_tables=True)
    assert service.search.await_args.kwargs["document_ids"] == ["rules"]
    assert result["llm_status"] == "failed"
    assert result["table_result"] == table
    assert result["search"]["results"][0]["id"] == "rule"
