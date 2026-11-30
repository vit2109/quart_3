"""Гибридный поиск: семантический поиск, BM25 и устойчивое объединение рангов."""

from __future__ import annotations

import math
import logging
import re
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from contextvars import copy_context
from threading import BoundedSemaphore, Thread
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

from infrastructure.ai.rag import chroma_client
from infrastructure.knowledge import chunk_store
from core.config import settings
from core.exceptions import AIError
from core.task_progress import progress
from infrastructure.ai.execution import check_cancelled

logger = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"[\w\d_]+", re.UNICODE)
_DEFINITION_QUESTION = re.compile(
    r"^(?:кто\s+так(?:ой|ая|ое|ие)|что\s+такое|что\s+означает(?:\s+термин)?|"
    r"(?:дайте\s+)?определение(?:\s+термина)?)\s+(.+)$",
    re.IGNORECASE,
)
_ENTRY_END = re.compile(r";|(?=\n[ \t]*(?:\n|\d+(?:\.\d+)*[.)][ \t]+))")
_vector_slot = BoundedSemaphore(1)


def bounded_vector_search(collection_name, query, **kwargs):
    """One active vector worker; a cold or stuck model cannot stall lexical fallback."""
    slot = _vector_slot
    if not slot.acquire(blocking=False):
        raise AIError("Векторный поиск занят предыдущим запросом")
    future = Future()
    context = copy_context()

    def worker():
        try:
            result = context.run(chroma_client.vector_search, collection_name, query, **kwargs)
        except BaseException as exc:
            slot.release()
            future.set_exception(exc)
        else:
            slot.release()
            future.set_result(result)

    try:
        Thread(target=worker, name="rag-vector-search", daemon=True).start()
    except BaseException:
        slot.release()
        raise
    try:
        return future.result(timeout=max(0.01, float(settings.RAG_VECTOR_TIMEOUT)))
    except FutureTimeoutError as exc:
        raise AIError(f"Векторный поиск превысил лимит {settings.RAG_VECTOR_TIMEOUT:g} с") from exc


def _tokens(text: str) -> List[str]:
    return [token.casefold().replace("ё", "е") for token in TOKEN_RE.findall(text or "") if len(token) > 1 or token.isdigit()]


def _definition_term(query: str) -> str | None:
    question = _DEFINITION_QUESTION.fullmatch(" ".join(query.split()).rstrip("?.!"))
    if not question:
        return None
    term = question[1].strip(' «»"“”').lower().replace("ё", "е")
    if len(term) <= 100 and re.fullmatch(r"\w+(?:[ -]\w+){0,7}", term):
        return term
    return None


def _definition_pattern(term: str) -> re.Pattern:
    label = r"\s+".join(map(re.escape, term.split()))
    return re.compile(
        r'(?:^|(?<=;))[ \t]*(?:\d+(?:\.\d+)*[.)][ \t]+|[-*][ \t]+)?'
        rf'(?P<term>[«“"]?{label}[»”"]?)(?:\s+[-–—]\s+|:[ \t]+)',
        re.MULTILINE | re.IGNORECASE,
    )


def _definition_span(text: str, pattern: re.Pattern) -> dict | None:
    # Normalize without changing the character offsets used in citations.
    normalized = text.translate(str.maketrans("Ёё", "Ее"))
    for match in pattern.finditer(normalized):
        start = match.start("term")
        tail = text[match.end(): start + 601]
        boundary = _ENTRY_END.search(tail)
        end = match.end() + (boundary.end() if boundary else len(tail.rstrip()))
        if end - start > 600:
            continue
        body = text[match.end():end].rstrip()
        if len(_tokens(body)) >= 3 and (boundary or body.endswith((".", "!", "?"))):
            return {"start": start, "end": end}
    return None


def _searchable_text(item: Dict[str, Any]) -> str:
    meta = item.get("metadata") or {}
    fields = [item.get("document_title") or meta.get("document_title"), meta.get("filename"),
              meta.get("section_title"), meta.get("document_date"), item.get("text")]
    for key in ("keywords", "numbers"):
        value = meta.get(key)
        if isinstance(value, list):
            fields.extend(str(part) for part in value)
    return " ".join(str(value) for value in fields if value)


def lexical_search(query: str, items: Sequence[Dict[str, Any]], *, limit: int) -> List[Dict[str, Any]]:
    """Ранжировать фрагменты BM25 с бонусами за точную фразу и заголовок."""
    term = _definition_term(query)
    definition = _definition_pattern(term) if term else None
    query_tokens = _tokens(term or query)
    if not query_tokens or not items:
        return []
    documents = [_tokens(_searchable_text(item)) for item in items]
    avg_length = sum(map(len, documents)) / max(len(documents), 1)
    document_frequency = Counter()
    for tokens in documents:
        document_frequency.update(set(tokens))
    query_phrase = " ".join(query_tokens)
    query_terms = set(query_tokens)
    inverse_frequency = {
        token: math.log(1 + (len(items) - document_frequency[token] + 0.5) /
                        (document_frequency[token] + 0.5))
        for token in query_terms
    }
    ranked: List[Dict[str, Any]] = []
    for item, tokens in zip(items, documents):
        frequencies = Counter(tokens)
        score = 0.0
        for token in query_terms:
            frequency = frequencies[token]
            if not frequency:
                continue
            length_norm = frequency + 1.5 * (0.25 + 0.75 * len(tokens) / max(avg_length, 1))
            score += inverse_frequency[token] * (frequency * 2.5) / length_norm
        searchable = " " + " ".join(tokens) + " "
        meta = item.get("metadata") or {}
        title = " " + " ".join(_tokens(" ".join(str(value) for value in
                         (item.get("document_title") or meta.get("document_title"), meta.get("section_title"))
                         if value))) + " "
        if f" {query_phrase} " in searchable:
            score += 1.5
        if f" {query_phrase} " in title:
            score += 2.0
        if score > 0:
            result = dict(item)
            result["keyword_score"] = round(score, 6)
            if definition:
                span = _definition_span(item.get("text") or "", definition)
                if span:
                    result["definition_span"] = span
            ranked.append(result)
    ranked.sort(key=lambda item: ("definition_span" not in item, -item["keyword_score"], item.get("id", "")))
    return ranked[:limit]


def keyword_score(query: str, text: str, metadata: Optional[Dict[str, Any]] = None) -> float:
    """Совместимый helper для оценки одного фрагмента."""
    ranked = lexical_search(query, [{"id": "item", "text": text, "metadata": metadata or {}}], limit=1)
    return ranked[0]["keyword_score"] if ranked else 0.0


def hybrid_search(collection_name: str, query: str, *, top_k: int = 8, alpha: float = 0.65,
                  document_id: Optional[str] = None) -> List[Dict[str, Any]]:
    return retrieve(collection_name, query, top_k=top_k, alpha=alpha, document_id=document_id)["results"]


def _document_id(item):
    return (item.get("metadata") or {}).get("document_id") or item.get("document_id")


def diversify(hits: List[dict], top_k: int) -> tuple[list[dict], int]:
    """Deduplicate overlapping evidence and prefer different documents first."""
    selected, deferred = [], []
    counts = Counter()
    duplicates = 0
    token_sets = []
    for hit in hits:
        body = set(_tokens(hit.get("text", "")))
        normalized = " ".join((hit.get("text") or "").casefold().split())
        if any(normalized == old[0] or (body and len(body & old[1]) / max(len(body | old[1]), 1) >= 0.85)
               for old in token_sets):
            duplicates += 1
            continue
        token_sets.append((normalized, body))
        doc_id = _document_id(hit) or hit["id"]
        if counts[doc_id] >= max(1, settings.RAG_MAX_CHUNKS_PER_DOCUMENT):
            deferred.append(hit)
        else:
            selected.append(hit)
            counts[doc_id] += 1
    return (selected + deferred)[:top_k], duplicates


def retrieve(collection_name: str, query: str, *, top_k: int = 8, alpha: float = 0.65,
             document_id: Optional[str] = None, document_ids: Optional[List[str]] = None,
             mode: str = "hybrid") -> dict:
    """Independent retrieval channels, scoped rank fusion and explicit degradation."""
    if mode not in {"hybrid", "vector", "keyword"}:
        raise ValueError("mode must be hybrid, vector or keyword")
    progress("retrieving", "Поиск и ранжирование фрагментов документов")
    check_cancelled()
    k = max(1, min(int(top_k), 100))
    candidate_count = min(max(k * 4, 20), max(k, int(settings.RAG_CANDIDATE_LIMIT)))
    scope = set(document_ids) if document_ids is not None else None
    if document_id is not None:
        scope = {document_id} if scope is None else scope & {document_id}
    if scope == set():
        return {"results": [], "retrieval": {"mode": mode, "candidate_count": 0, "warnings": [], "documents": 0}}
    where = {"document_id": {"$in": sorted(scope)}} if scope is not None else None
    if scope is not None and len(scope) == 1:
        where = {"document_id": next(iter(scope))}
    vector_hits, keyword_hits = [], []
    errors = []
    succeeded = []
    if mode in {"hybrid", "vector"}:
        try:
            vector_hits = bounded_vector_search(collection_name, query, n_results=candidate_count, where=where)
            vector_hits = [hit for hit in vector_hits if (scope is None or _document_id(hit) in scope)
                           and float(hit.get("vector_score") or 0) >= settings.RAG_MIN_VECTOR_SCORE]
            succeeded.append("vector")
        except Exception as exc:
            check_cancelled()
            logger.warning("Vector retrieval unavailable: %s", exc)
            errors.append(f"Векторный поиск недоступен: {exc}")
    # In vector mode, lexical fallback still provides a useful local search.
    definitions_only = mode == "vector" and bool(vector_hits)
    if not definitions_only or _definition_term(query):
        check_cancelled()
        try:
            lexical_candidates = chunk_store.all_chunks(collection_name)
            if scope is not None:
                lexical_candidates = [item for item in lexical_candidates if _document_id(item) in scope]
            keyword_hits = lexical_search(query, lexical_candidates, limit=candidate_count)
            if definitions_only:
                keyword_hits = [hit for hit in keyword_hits if "definition_span" in hit]
            if not definitions_only or keyword_hits:
                succeeded.append("keyword")
        except Exception as exc:
            logger.warning("Keyword retrieval unavailable: %s", exc)
            errors.append("Лексический поиск недоступен")
    if not succeeded:
        raise AIError("Поиск недоступен: не удалось прочитать ни векторный индекс, ни текстовые фрагменты.")
    merged: Dict[str, Dict[str, Any]] = {}
    vector_rank: Dict[str, int] = {}
    keyword_rank: Dict[str, int] = {}
    for rank, hit in enumerate(vector_hits, 1):
        chunk_id = hit["id"]
        vector_rank[chunk_id] = rank
        merged[chunk_id] = {"id": chunk_id, "text": hit.get("text") or "",
                            "metadata": hit.get("metadata") or {},
                            "vector_score": hit.get("vector_score", 0.0), "keyword_score": 0.0}
    for rank, hit in enumerate(keyword_hits, 1):
        chunk_id = hit["id"]
        keyword_rank[chunk_id] = rank
        current = merged.setdefault(chunk_id, {"id": chunk_id, "text": hit.get("text") or "",
                                               "metadata": hit.get("metadata") or {},
                                               "vector_score": 0.0, "keyword_score": 0.0})
        current["keyword_score"] = hit["keyword_score"]
        current["metadata"] = {**current["metadata"], **(hit.get("metadata") or {})}
        if "definition_span" in hit:
            current["text"] = hit.get("text") or ""
            current["definition_span"] = hit["definition_span"]
    rrf_constant = 60
    vector_weight = alpha if "keyword" in succeeded else 1.0
    keyword_weight = 1 - alpha if "vector" in succeeded else 1.0
    for chunk_id, item in merged.items():
        score = 0.0
        if chunk_id in vector_rank:
            score += vector_weight / (rrf_constant + vector_rank[chunk_id])
        if chunk_id in keyword_rank:
            score += keyword_weight / (rrf_constant + keyword_rank[chunk_id])
        item["hybrid_score"] = round(score, 6)
        item["match"] = {"vector_rank": vector_rank.get(chunk_id), "keyword_rank": keyword_rank.get(chunk_id)}
    ranked = sorted(merged.values(), key=lambda item: (
        "definition_span" not in item, -item["hybrid_score"], item["id"],
    ))
    results, duplicates = diversify(ranked, k)
    return {"results": results, "retrieval": {
        "mode": "+".join(succeeded), "requested_mode": mode, "warnings": errors,
        "candidate_count": len(merged), "duplicates_removed": duplicates,
        "returned_chunks": len(results), "documents": len({_document_id(h) for h in results}),
        "document_ids": sorted(scope) if scope is not None else None,
    }}
