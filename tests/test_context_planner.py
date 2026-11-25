"""Token budgeting and evidence selection independently of model weights."""

from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.config import settings
from core.exceptions import AIError
from infrastructure.ai.context_planner import plan_context, context_messages, evidence_excerpt
from infrastructure.ai.llama_client import LocalLLMClient


def tokens(messages):
    return sum((len(m["content"]) + 3) // 4 for m in messages) + 20


def test_overflow_is_adapted_preserving_question_system_constraints_and_fact():
    data = {"overview": {"rows": 10000}, "filters": [{"column": "region", "op": "eq", "value": "Москва"}],
            "column_stats": {f"metric_{i}": {"mean": i, "sum": i * 10000, "count": 10000} for i in range(70)},
            "sample_rows": [{"value": "x" * 1000}] * 6}
    question, system = "Поясни metric_69 по выбранному региону", "Обязательные инструкции"
    plan = plan_context(data, question, system, count_tokens=tokens, context_size=2048, output_tokens=700)
    assert plan["inference"]["adapted"] is True
    assert plan["inference"]["input_tokens"] + plan["inference"]["output_tokens"] + 32 <= 2048
    assert plan["messages"][0]["content"] == system
    assert plan["messages"][1]["content"].endswith(question)
    assert plan["context"]["filters"] == data["filters"]
    assert plan["context"]["column_stats"]["metric_69"] == data["column_stats"]["metric_69"]
    assert len(data["sample_rows"]) == 6  # caller's audit context is untouched


def test_output_budget_reduces_when_only_required_data_remains():
    data = {"filters": [{"column": "required", "value": "x" * 4400}]}
    plan = plan_context(data, "вопрос", "инструкции", count_tokens=tokens, context_size=2048, output_tokens=900)
    assert 128 <= plan["inference"]["output_tokens"] < 900
    assert plan["context"]["filters"] == data["filters"]
    assert plan["inference"]["output_reduced"] is True


def test_irreducible_question_is_never_silently_cut():
    with pytest.raises(AIError, match="сам вопрос"):
        plan_context({}, "question " * 3000, "system", count_tokens=tokens, context_size=2048, output_tokens=700)


def test_evidence_excerpt_is_exact_and_locates_late_query_match():
    text = "Общее описание. " * 150 + "Номер квитанции 7654321, сумма 15000 рублей." + " Дополнение." * 50
    excerpt, start, end = evidence_excerpt(text, "квитанции 7654321", 180)
    assert excerpt == text[start:end]
    assert "7654321" in excerpt and "15000" in excerpt
    assert start > 0


def test_sources_are_packed_with_stable_ids_offsets_and_best_source_retained():
    text = "Общие положения. " * 200 + "Договор 7654321 на 15000 рублей." + " Прочее." * 100
    data = {"knowledge_sources": [{"source_id": f"K{i}", "document_title": "Договор", "text": text} for i in range(1, 8)]}
    plan = plan_context(data, "Договор 7654321", "Правила", count_tokens=tokens, context_size=1200, output_tokens=500)
    sources = plan["context"]["knowledge_sources"]
    assert sources and sources[0]["source_id"] == "K1"
    for source in sources:
        assert source["text"] == text[source["char_start"]:source["char_end"]]
        assert "7654321" in source["text"]
    assert plan["inference"]["input_tokens"] == tokens(plan["messages"])


def test_schema_uses_question_relevance_instead_of_first_columns():
    data = {"columns": [{"name": f"field_{i}", "dtype": "Int64"} for i in range(100)]}
    plan = plan_context(data, "Сумма field_99", "Верни JSON", count_tokens=tokens, context_size=1000, output_tokens=400)
    assert any(col["name"] == "field_99" for col in plan["context"]["columns"])
    assert plan["context"]["context_coverage"]["omitted"]["schema.columns"] > 0


def test_empty_or_tiny_output_budget_is_handled():
    with pytest.raises(AIError):
        plan_context({}, "q", "s", count_tokens=tokens, context_size=2048, output_tokens=0)
    result = plan_context({}, "q", "s", count_tokens=tokens, context_size=2048, output_tokens=32)
    assert result["inference"]["output_tokens"] == 32


class TokenTensor:
    def __init__(self, count):
        self.shape = (1, count)
    def to(self, device):
        return self


@pytest.mark.parametrize("repeat", [None, 1.0])
def test_backend_adapts_prompt_then_generates_with_actual_template_budget(monkeypatch, repeat):
    class Tokenizer:
        model_max_length = 32768
        eos_token_id = 0
        def apply_chat_template(self, messages, **kwargs):
            return "\n".join(m["role"] + ":" + m["content"] for m in messages) + "\nassistant:"
        def __call__(self, prompt, **kwargs):
            return {"input_ids": TokenTensor((len(prompt) + 3) // 4)}
        def decode(self, new_tokens, **kwargs):
            return "Ответ"
    tokenizer = Tokenizer()
    model = MagicMock()
    model.config = SimpleNamespace(max_position_embeddings=4096)
    model.generate.side_effect = lambda **kwargs: [[1] * kwargs["input_ids"].shape[-1] + [2, 3]]
    torch = MagicMock()
    torch.inference_mode.return_value = nullcontext()
    monkeypatch.setattr("infrastructure.ai.llama_client.get_transformers_pipeline", lambda *args: (tokenizer, model, torch))
    monkeypatch.setattr(settings, "LLAMA_CONTEXT_SIZE", 2048)
    client = LocalLLMClient()
    monkeypatch.setattr(client, "ensure_backend_sync", lambda: {"backend": "transformers", "model": "fake"})
    context = {"overview": {"rows": 5000}, "sample_rows": [{"large": "x" * 9056}], "column_stats": {"amount": {"sum": 123456}}}
    original_messages = context_messages(context, "Сумма amount", "system")
    assert client._transformers_inputs(tokenizer, original_messages)["input_ids"].shape[-1] == 2309
    result = client.generate_context_sync(context, "Сумма amount", system="system", max_tokens=700,
                                          repetition_penalty=repeat)
    assert result["text"] == "Ответ"
    actual = model.generate.call_args.kwargs
    assert actual["input_ids"].shape[-1] + actual["max_new_tokens"] <= 2048
    assert result["context"]["column_stats"]["amount"]["sum"] == 123456
    assert result["inference"]["adapted"] is True
    assert result["inference"]["generated_tokens"] == 2
    assert result["inference"]["output_truncated"] is False
    if repeat == 1.0:
        assert actual["repetition_penalty"] == 1.0
        assert actual["no_repeat_ngram_size"] == 0


def test_model_native_position_limit_is_respected(monkeypatch):
    monkeypatch.setattr(settings, "LLAMA_CONTEXT_SIZE", 8192)
    assert LocalLLMClient._transformers_context_limit(SimpleNamespace(model_max_length=32768),
        SimpleNamespace(config=SimpleNamespace(max_position_embeddings=4096))) == 4096
