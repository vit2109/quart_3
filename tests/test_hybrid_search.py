"""Тесты лексического и гибридного ранжирования базы знаний."""

from infrastructure.ai.rag import hybrid_search
from core.exceptions import AIError
import pytest


def _item(chunk_id, text, *, title="Документ", document_id="doc-1"):
    return {"id": chunk_id, "document_id": document_id, "document_title": title,
            "text": text, "metadata": {"document_id": document_id, "document_title": title}}


def test_lexical_search_prefers_exact_phrase_and_title():
    items = [
        _item("body", "Порядок подготовки: ежемесячный отчет"),
        _item("title", "Краткое описание", title="Ежемесячный отчет"),
        _item("noise", "Отчет содержит общую информацию без указания периода"),
    ]
    ranked = hybrid_search.lexical_search("ежемесячный отчет", items, limit=3)
    assert [item["id"] for item in ranked[:2]] == ["title", "body"]
    assert ranked[0]["keyword_score"] > ranked[-1]["keyword_score"]


@pytest.mark.parametrize("mode", ["hybrid", "vector", "keyword"])
def test_definition_outranks_mentions_and_incomplete_overlap(monkeypatch, mode):
    legal = "В предыдущем пункте описана сеть.\n12) Оператор связи — организация,\nкоторая оказывает услуги по лицензии;\n13) Другой термин — соседний пункт."
    items = [
        _item("partial", legal.split("\nкоторая")[0], document_id="law"),
        _item("complete", legal, document_id="law"),
        _item("mention", "Кто такой оператор связи? " + "Оператор связи обязан подать отчёт. " * 4),
    ]
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", lambda collection: items)
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search",
                        lambda *a, **k: [{**items[-1], "vector_score": .9}])

    hit, = hybrid_search.retrieve(
        "quart_knowledge", "Кто такой оператор связи?", top_k=1, mode=mode,
    )["results"]

    assert hit["id"] == "complete"
    span = hit["definition_span"]
    assert hit["text"][span["start"]:span["end"]] == (
        "Оператор связи — организация,\nкоторая оказывает услуги по лицензии;"
    )


def test_hybrid_search_filters_lexical_candidates_by_document(monkeypatch):
    items = [
        _item("wanted", "регламент обработки обращений", document_id="doc-1"),
        _item("other", "регламент обработки обращений", document_id="doc-2"),
    ]
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", lambda collection: items)
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", lambda *args, **kwargs: [])
    ranked = hybrid_search.hybrid_search(
        "quart_knowledge", "регламент обработки", top_k=5, document_id="doc-1"
    )
    assert [item["id"] for item in ranked] == ["wanted"]
    assert ranked[0]["match"]["keyword_rank"] == 1


def test_vector_failure_uses_scoped_keyword_fallback(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("index offline")
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", unavailable)
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", lambda c: [
        _item("wanted", "платёж квитанция 7654321", document_id="d1"),
        _item("other", "платёж квитанция 7654321", document_id="d2"),
    ])
    result = hybrid_search.retrieve("quart_knowledge", "квитанция 7654321", document_ids=["d1"])
    assert [h["id"] for h in result["results"]] == ["wanted"]
    assert result["retrieval"]["mode"] == "keyword"
    assert result["retrieval"]["warnings"]


def test_lexical_failure_keeps_vector_results(monkeypatch):
    def unavailable(*args):
        raise RuntimeError("manifest offline")
    hit = _item("vector", "Важное условие договора")
    hit["vector_score"] = .9
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", lambda *a, **k: [hit])
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", unavailable)
    result = hybrid_search.retrieve("quart_knowledge", "условие")
    assert result["results"][0]["id"] == "vector"
    assert result["retrieval"]["mode"] == "vector"


def test_both_channels_unavailable_does_not_masquerade_as_no_matches(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("offline")
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", unavailable)
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", unavailable)
    with pytest.raises(AIError, match="Поиск недоступен"):
        hybrid_search.retrieve("quart_knowledge", "query")


def test_overlaps_are_removed_and_sources_diversified():
    hits = [_item(f"d1-{i}", f"Уникальный фрагмент номер {i} тема{i}", document_id="d1") for i in range(5)]
    hits += [_item("copy", hits[0]["text"], document_id="d2"), _item("d2", "Иное подтверждение условия поставки", document_id="d2")]
    results, duplicates = hybrid_search.diversify(hits, 3)
    assert duplicates == 1
    assert results[-1]["id"] == "d2"


def test_empty_scope_never_searches_all_documents(monkeypatch):
    search = lambda *a, **k: pytest.fail("scope must stay empty")
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", search)
    result = hybrid_search.retrieve("quart_knowledge", "query", document_ids=[])
    assert result["results"] == []


def test_irrelevant_vector_hits_do_not_force_an_answer(monkeypatch):
    hit = _item("noise", "Неподходящий текст")
    hit["vector_score"] = .01
    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", lambda *a, **k: [hit])
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", lambda c: [])
    assert hybrid_search.retrieve("quart_knowledge", "7654321")["results"] == []


def test_exact_vector_match_with_zero_distance_keeps_full_score(monkeypatch):
    from infrastructure.ai.rag import chroma_client
    from unittest.mock import MagicMock
    collection = MagicMock()
    collection.count.return_value = 1
    collection.query.return_value = {"documents": [["text"]], "metadatas": [[{}]], "distances": [[0.0]], "ids": [["c1"]]}
    monkeypatch.setattr(chroma_client, "get_collection", lambda c: collection)
    monkeypatch.setattr(chroma_client, "embed_query", lambda q: [1.0])
    assert chroma_client.vector_search("collection", "q")[0]["vector_score"] == 1.0


def test_slow_vector_search_falls_back_without_queuing_more_workers(monkeypatch):
    from threading import BoundedSemaphore, Event
    import time

    release, finished = Event(), Event()
    calls = []
    monkeypatch.setattr(hybrid_search, "_vector_slot", BoundedSemaphore(1))
    monkeypatch.setattr(hybrid_search.settings, "RAG_VECTOR_TIMEOUT", 0.02)

    def slow(*args, **kwargs):
        calls.append(1)
        try:
            assert release.wait(2)
            return []
        finally:
            finished.set()

    monkeypatch.setattr(hybrid_search.chroma_client, "vector_search", slow)
    monkeypatch.setattr(hybrid_search.chunk_store, "all_chunks", lambda c: [_item("c1", "оплата договора")])
    try:
        started = time.monotonic()
        result = hybrid_search.retrieve("quart_knowledge", "оплата", mode="hybrid")
        assert time.monotonic() - started < 1
        assert result["results"][0]["id"] == "c1"
        assert result["retrieval"]["mode"] == "keyword"
        assert "лимит" in result["retrieval"]["warnings"][0]
        second = hybrid_search.retrieve("quart_knowledge", "оплата", mode="vector")
        assert second["results"][0]["id"] == "c1"
        assert "занят" in second["retrieval"]["warnings"][0]
        assert len(calls) == 1
    finally:
        release.set()
        assert finished.wait(2)
