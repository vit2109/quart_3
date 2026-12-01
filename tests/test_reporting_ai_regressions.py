"""Regressions from the reporting/AI review, without downloading model weights."""

from __future__ import annotations

from contextlib import nullcontext
from io import BytesIO
import json
from unittest.mock import MagicMock

import polars as pl
import pytest
from pydantic import ValidationError as PydanticValidationError
from pypdf import PdfReader

from application.use_cases.ai import ai_service as ai_module
from application.use_cases.ai.ai_service import AIService
from application.use_cases.ai.nl_query_service import NLQueryPlan, NLQueryService
from application.use_cases.ai.unified_context_service import UnifiedContextService
from application.use_cases.reports.report_service import ReportService
from application.use_cases.reports.pdf_export import report_to_pdf, _chart_drawing
from api.v1.endpoints.reports import _report_to_html, _report_tables_to_csv
from core.config import settings
from core.exceptions import AIError, ValidationError
from core import db_state
from infrastructure.ai.context_budget import encode_context
from infrastructure.ai.llama_client import LocalLLMClient
from infrastructure.ai.context_planner import plan_context
from infrastructure.storage import dataset_store, report_store


def fake_generation(text, model="fake"):
    def generate(context, question, **kwargs):
        plan = plan_context(context, question, kwargs["system"],
                            count_tokens=lambda messages: sum((len(m["content"]) + 2) // 3 for m in messages),
                            context_size=2048, output_tokens=kwargs.get("max_tokens", 700))
        return {"text": text, "context": plan["context"], "inference": plan["inference"], "model": model, "backend": "fake"}
    return generate


@pytest.fixture
def dataset(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(settings, "KNOWLEDGE_DIR", str(tmp_path / "knowledge"))
    monkeypatch.setattr(settings, "USER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db_state, "database_available", False)

    def save(df):
        return dataset_store.save_dataset(original_filename="review.csv", content=df.write_csv().encode("utf-8"))

    return save


def context(record, **kwargs):
    return json.loads(AIService()._build_context_sync(
        record["id"], record, include_correlations=False, sample_rows=6, **kwargs,
    ))


def test_ai_statistics_cover_full_selection_independent_of_order(dataset):
    values = [None] * 1500 + [10] * 1500 + [None] * 1500 + [1000] * 1500
    for ordered in (values, list(reversed(values))):
        record = dataset(pl.DataFrame({"amount": ordered}))
        result = context(record)
        stats = result["column_stats"]["amount"]
        assert stats["count"] == 6000
        assert stats["mean"] == 505
        assert stats["missing"] == 3000
        assert "50.0%" in " ".join(result["profile_insights"])
        assert result["overview"]["stats_scope"] == "full_filtered_dataset"


def test_csv_schema_does_not_silently_null_late_values(dataset):
    from infrastructure.storage.schema_reader import read_dataframe, get_columns

    record = dataset(pl.DataFrame({"value": ["1"] * 1000 + ["important text"]}))
    path = dataset_store.get_dataset_path(record["id"])
    assert read_dataframe(path)["value"][-1] == "important text"
    assert get_columns(path)[0]["kind"] == "string"


def test_wide_ai_context_remains_valid_and_report_is_saved(dataset, monkeypatch):
    record = dataset(pl.DataFrame({f"column_{i}": ["x" * 100] * 3 for i in range(70)}))
    llm = MagicMock()
    llm.ensure_backend_sync.return_value = {"model": "fake", "backend": "fake"}
    llm.generate_context_sync.side_effect = fake_generation("Пояснение отчёта")
    monkeypatch.setattr(ai_module, "LocalLLMClient", lambda **kwargs: llm)
    result = AIService()._analyze_dataset_blocking(record["id"], None, True, False, 6, None, None, None)
    saved = report_store.get_report(result["report_id"])
    assert result["context_preview"] == {"rows": 3, "columns_count": 70}
    assert saved["context"]["context_coverage"]["truncated"] is True
    assert saved["source_snapshot"]["content_hash"] == record["content_hash"]
    assert len(json.dumps(saved["context"], ensure_ascii=False, separators=(",", ":"))) <= settings.AI_CONTEXT_MAX_CHARS
    llm.generate_context_sync.assert_called_once()


def test_context_budget_preserves_constraints_and_truthful_coverage():
    original = {"overview": {"rows": 100}, "filters": [{"column": "region", "value": "A"}],
                "grouped_summary": {"top_groups": [{"g": "x" * 100}] * 20, "total_groups": 20}}
    result = json.loads(encode_context(original, 500))
    assert result["filters"] == original["filters"]
    assert len(original["grouped_summary"]["top_groups"]) == 20
    grouped = result["grouped_summary"]
    assert grouped["returned_groups"] == len(grouped["top_groups"])
    assert grouped["result_truncated"] is True
    with pytest.raises(AIError):
        encode_context({"filters": [{"value": "x" * 1000}]}, 100)


def test_top_sum_includes_low_count_leader_and_ties_are_stable():
    rows = [{"group": f"g{i:02}", "amount": 1} for i in range(40) for _ in range(50 - i)]
    rows += [{"group": "winner", "amount": 100000}]
    service = ReportService()
    for frame in (pl.DataFrame(rows), pl.DataFrame(list(reversed(rows)))):
        result = service._grouped_aggregates(frame, ["group"], ["amount"], 3)
        assert result["top_tables"][0]["rows"][0]["group"] == "winner"
        assert result["top_tables"][0]["rows"][0]["amount__sum"] == 100000
        assert result["table"]["result_truncated"] is True


def test_explicit_empty_report_fields_do_not_trigger_auto_selection(dataset, monkeypatch):
    record = dataset(pl.DataFrame({"group": ["a", "b"], "amount": [10, 20]}))
    service = ReportService()
    monkeypatch.setattr(service, "_hidden_patterns", MagicMock(side_effect=AssertionError("research should be disabled")))
    report = service._generate_blocking(record["id"], "full", group_by=[], metrics=[], chart_types=[])
    assert report["group_by"] == [] and report["metrics"] == [] and report["charts"] == []
    totals = next(t for t in report["tables"] if t["title"] == "Общие итоги")
    assert totals["rows"][0]["count"] == 2
    assert not any("Корреляции" in t["title"] or "Аномалии" in t["title"] for t in report["tables"])


def test_research_uses_pearson_without_sample_normalization_error():
    df = pl.DataFrame({"a": list(range(10)), "b": list(range(10))})
    result = ReportService()._hidden_patterns(df, [], [], ["a", "b"])
    correlations = [r for r in result["rows"] if r["Тип"] == "Корреляция"]
    assert correlations[0]["Сила / значение"] == 1.0


@pytest.mark.parametrize("bad", [
    {"windows": []}, {"having": []}, {"pivot": {}}, {"sort_dir": "sideways"},
    {"filters": [{"column": "a", "unexpected": True}]},
    {"aggregations": [{"column": "a", "agg": "sum", "alias": "x"}, {"column": "a", "agg": "mean", "alias": "x"}]},
    {"group_by": ["x"], "aggregations": [{"column": "a", "alias": "x"}]},
    {"columns": ["a"], "group_by": ["a"]}, {"top_n": 2},
])
def test_nl_rejects_unknown_or_ambiguous_operations(bad):
    with pytest.raises(PydanticValidationError):
        NLQueryPlan.model_validate(bad)


def test_nl_rejects_unknown_sort_and_non_numeric_sum():
    df = pl.DataFrame({"a": ["one", "two"]})
    service = NLQueryService()
    with pytest.raises(ValidationError, match="sort_by"):
        service._execute_plan(df, NLQueryPlan(sort_by="missing"))
    with pytest.raises(ValidationError, match="numeric"):
        service._execute_plan(df, NLQueryPlan(aggregations=[{"column": "a", "agg": "sum"}]))


def test_nl_preview_and_business_limit_are_distinct(dataset, monkeypatch):
    record = dataset(pl.DataFrame({"amount": [1, 2, 3, 4, 5]}))
    service = NLQueryService()
    monkeypatch.setattr(service, "_build_plan", lambda *args: NLQueryPlan(limit=2))
    result = service._query_blocking(record["id"], "Все строки", None)
    assert result["row_count"] == result["total_rows"] == 5
    assert result["returned_rows"] == 2 and result["result_truncated"] is True
    assert result["result_summary"]["numeric_columns"]["amount"]["sum"] == 15
    monkeypatch.setattr(service, "_build_plan", lambda *args: NLQueryPlan(limit=1, top_n=2, sort_by="amount"))
    result = service._query_blocking(record["id"], "Топ-2", None)
    assert result["total_rows"] == 2 and result["returned_rows"] == 1
    assert result["rows"][0]["amount"] == 5


def test_nl_applies_user_selection_before_generated_plan(dataset, monkeypatch):
    record = dataset(pl.DataFrame({"region": ["A", "B", "A"], "amount": [10, 1000, 20]}))
    service = NLQueryService()
    monkeypatch.setattr(service, "_build_plan", lambda *args: NLQueryPlan())
    result = service._query_blocking(record["id"], "Отчёт", None,
                                    [{"column": "region", "op": "eq", "value": "A"}],
                                    ["region"], [{"column": "amount", "agg": "sum", "alias": "total"}])
    assert result["rows"] == [{"region": "A", "total": 30}]
    assert result["filtered_rows"] == 2


@pytest.mark.parametrize("failure,expected_status", [(ValueError("broken"), "failed"), (ValidationError("unsupported window"), "unsupported")])
def test_unified_never_substitutes_profile_for_failed_calculation(dataset, failure, expected_status):
    record = dataset(pl.DataFrame({"amount": [1, 2]}))
    service = UnifiedContextService()
    service.nl = MagicMock()
    service.nl._query_blocking.side_effect = failure
    service.llm = MagicMock()
    result = service._ask_blocking(record["id"], "Сумма?", 5, True, True, True)
    assert result["calculation_status"] == expected_status
    assert result["table_query"] is None
    service.llm.generate_context_sync.assert_not_called()
    saved = report_store.get_report(result["report_id"])
    assert saved["calculation_error"] == str(failure)
    assert saved["question"] == "Сумма?"
    assert "Статус расчёта" in _report_to_html(saved)


def test_unified_preserves_model_selection_documents_and_audit(dataset, monkeypatch):
    from application.use_cases.ai import unified_context_service as module

    record = dataset(pl.DataFrame({"region": ["A", "B"], "amount": [10, 1000]}))
    nl = NLQueryService()
    monkeypatch.setattr(nl, "_build_plan", lambda *args: NLQueryPlan())
    llm = MagicMock()
    llm.ensure_backend_sync.return_value = {"model": "chosen", "backend": "fake"}
    llm.generate_context_sync.side_effect = fake_generation("Показатели подтверждены [K1]", model="chosen")
    nl_factory = MagicMock(return_value=nl)
    llm_factory = MagicMock(return_value=llm)
    service = UnifiedContextService()
    service.knowledge = MagicMock()
    service.knowledge._search_blocking.return_value = {"results": [{
        "id": "c1", "text": "Точное условие", "metadata": {"document_id": "d1", "page_number": 2, "document_title": "Правила"},
    }]}
    monkeypatch.setattr(module, "NLQueryService", nl_factory)
    monkeypatch.setattr(module, "LocalLLMClient", llm_factory)
    filters = [{"column": "region", "op": "eq", "value": "A"}]
    result = service._ask_blocking(record["id"], "Отчёт", 5, True, True, True, filters, [], [], "chosen.gguf", ["d1"])
    assert result["table_query"]["rows"] == [{"region": "A", "amount": 10}]
    assert service.knowledge._search_blocking.call_args.kwargs["document_ids"] == ["d1"]
    nl_factory.assert_called_once_with(model_path="chosen.gguf")
    llm_factory.assert_called_once_with(llama_model_path="chosen.gguf")
    saved = report_store.get_report(result["report_id"])
    assert saved["selection"]["filters"] == filters
    assert saved["knowledge_sources"][0]["page_number"] == 2
    assert saved["knowledge_sources"][0]["text"] == "Точное условие"
    assert saved["model"] == "chosen"
    assert saved["source_snapshot"]["content_hash"] == record["content_hash"]


def test_html_escapes_all_report_text_including_chart_labels():
    payload = '<img src=x onerror="alert(1)">'
    report = {"name": payload, "analysis_text": payload, "dataset_id": payload,
              "report_type": payload, "created_at": payload, "insights": [payload],
              "tables": [{"title": payload, "columns": [payload], "rows": [{payload: payload}]}],
              "charts": [{"title": payload, "type": "bar", "labels": [payload], "datasets": [{"label": payload, "data": [1]}]}]}
    html = _report_to_html(report)
    assert '<img ' not in html
    assert '&lt;img ' in html
    assert '<svg' in html


def test_pdf_and_html_preserve_all_chart_categories():
    chart = {"title": "Все категории", "type": "bar", "labels": [f"Категория-{i}" for i in range(20)],
             "datasets": [{"label": "Сумма", "data": list(range(20))}]}
    drawing = _chart_drawing(chart, "Helvetica")
    bars = next(c for c in drawing.contents if hasattr(c, "categoryAxis"))
    assert len(bars.data[0]) == 20
    report = {"name": "Отчёт", "charts": [chart]}
    text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(report_to_pdf(report))).pages)
    assert "Категория-19" in text
    assert "Категория-19" in _report_to_html(report)
    assert "Категория-19" in _report_tables_to_csv(report)


class Tensor:
    def __init__(self, data):
        self.data = data
        self.shape = (1, len(data))

    def to(self, device):
        return self


def test_transformers_rejects_overflow_before_generation_and_keeps_system(monkeypatch):
    tokenizer = MagicMock()
    tokenizer.model_max_length = 4096
    tokenizer.apply_chat_template.return_value = "rendered"
    tokenizer.return_value = {"input_ids": Tensor(list(range(3000)))}
    model = MagicMock()
    torch = MagicMock()
    torch.inference_mode.return_value = nullcontext()
    monkeypatch.setattr("infrastructure.ai.llama_client.get_transformers_pipeline", lambda *args: (tokenizer, model, torch))
    monkeypatch.setattr(settings, "LLAMA_CONTEXT_SIZE", 2048)
    messages = [{"role": "system", "content": "mandatory"}, {"role": "user", "content": "question"}]
    with pytest.raises(AIError, match="Контекст модели недостаточен"):
        LocalLLMClient()._chat_transformers(messages, max_tokens=700, temperature=0.2)
    model.generate.assert_not_called()
    assert tokenizer.apply_chat_template.call_args.args[0] == messages


def test_llama_cpp_checks_budget_without_dropping_messages(monkeypatch):
    native = MagicMock()
    native.n_ctx.return_value = 2048
    native.tokenize.return_value = list(range(3000))
    monkeypatch.setattr("infrastructure.ai.llama_client.get_llama_cpp_model", lambda *args: native)
    with pytest.raises(AIError, match="Контекст модели недостаточен"):
        LocalLLMClient()._chat_llama_cpp([{"role": "system", "content": "mandatory"}], max_tokens=700, temperature=0.2)
    native.create_chat_completion.assert_not_called()


def test_transformers_within_budget_generates_from_complete_input(monkeypatch):
    tokenizer = MagicMock()
    tokenizer.model_max_length = 4096
    tokenizer.apply_chat_template.return_value = "system and question"
    original = Tensor(list(range(100)))
    tokenizer.return_value = {"input_ids": original}
    tokenizer.decode.return_value = "Пояснение"
    model = MagicMock()
    model.generate.return_value = [list(range(100)) + [1001]]
    torch = MagicMock()
    torch.inference_mode.return_value = nullcontext()
    monkeypatch.setattr("infrastructure.ai.llama_client.get_transformers_pipeline", lambda *args: (tokenizer, model, torch))
    monkeypatch.setattr(settings, "LLAMA_CONTEXT_SIZE", 2048)
    messages = [{"role": "system", "content": "mandatory"}, {"role": "user", "content": "question"}]
    assert LocalLLMClient()._chat_transformers(messages, max_tokens=700, temperature=0.2) == "Пояснение"
    assert model.generate.call_args.kwargs["input_ids"] is original
    tokenizer.decode.assert_called_once_with([1001], skip_special_tokens=True)


@pytest.mark.asyncio
async def test_unified_endpoint_forwards_selection_and_documents(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from api.v1.endpoints.analysis import UnifiedAskRequest, unified_ask

    ask = AsyncMock(return_value={"calculation_status": "computed"})
    monkeypatch.setattr(UnifiedContextService, "ask", ask)
    body = UnifiedAskRequest(question="Отчёт", filters=[{"column": "region", "op": "eq", "value": "A"}],
                             group_by=["region"], aggregations=[{"column": "amount", "agg": "sum"}],
                             model_path="chosen.gguf", document_ids=["d1"])
    response = await unified_ask(42, body, SimpleNamespace(email="review@example.org"))
    assert response["data"]["calculation_status"] == "computed"
    assert ask.call_args.kwargs["filters"][0]["value"] == "A"
    assert ask.call_args.kwargs["model_path"] == "chosen.gguf"
    assert ask.call_args.kwargs["document_ids"] == ["d1"]


def test_pdf_can_split_long_audit_values_across_pages():
    report = {"name": "Длинные параметры", "selection": {"filters": [{"value": "длинное значение " * 1000}]}}
    assert report_to_pdf(report).startswith(b"%PDF")


@pytest.mark.asyncio
async def test_unified_background_job_keeps_the_same_selection(monkeypatch):
    from unittest.mock import AsyncMock
    from api.v1.endpoints.analysis import UnifiedAskRequest, unified_ask
    from application.use_cases.jobs.job_service import JobService, _handle_unified_ask

    submit = AsyncMock(return_value={"id": "run-1"})
    ask = AsyncMock(return_value={"answer": "done"})
    monkeypatch.setattr(JobService, "submit", submit)
    monkeypatch.setattr(UnifiedContextService, "ask", ask)
    body = UnifiedAskRequest(question="Отчёт", background=True, save_report=True,
                             filters=[{"column": "region", "op": "eq", "value": "A"}],
                             document_ids=["d1", "d2"], model_path="chosen.gguf")
    response = await unified_ask(42, body, None)
    assert response["data"]["job_id"] == "run-1"
    ask.assert_not_called()
    job_type, payload = submit.call_args.args
    assert job_type == "unified_ask"
    result = await _handle_unified_ask(payload)
    assert result["answer"] == "done"
    assert ask.call_args.args == (42, "Отчёт")
    assert ask.call_args.kwargs["filters"] == [{"column": "region", "op": "eq", "value": "A"}]
    assert ask.call_args.kwargs["document_ids"] == ["d1", "d2"]
    assert ask.call_args.kwargs["model_path"] == "chosen.gguf"
    assert ask.call_args.kwargs["save_report"] is True

def test_report_charts_follow_metric_ranking_and_pie_has_remainder():
    frame = pl.DataFrame({"group": ["A"] * 4 + ["B"] * 3 + ["C"] * 2 + ["D"], "amount": [1] * 9 + [1000]})
    service = ReportService()
    ranked = service._grouped_aggregates(frame, ["group"], ["amount"], 3, "amount")
    charts = service._build_charts(
        df=frame, group_by=["group"], metrics=["amount"], chart_types=["bar", "pie"],
        chart_metric="amount", top_n=3, grouped_rows=ranked["chart_rows"],
        chart_remainder=ranked["chart_remainder"], pie_supported=ranked["pie_supported"],
    )
    assert charts[0]["labels"] == ["D", "A", "B"]
    assert charts[1]["labels"] == ["D", "A", "B", "Другие группы"]
    assert sum(charts[1]["datasets"][0]["data"]) == 1009
