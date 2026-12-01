"""Token-aware planning: preserve instructions, question and selection constraints."""

from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Callable

from core.exceptions import AIError
from infrastructure.ai.context_budget import json_safe


def terms(text: str) -> set[str]:
    return set(re.findall(r"[\w]+", text.casefold().replace("ё", "е")))


def relevance(name: str, question: str) -> float:
    name_terms = terms(name)
    return len(name_terms & terms(question)) + (2 if name.casefold() in question.casefold() else 0)


def evidence_excerpt(text: str, question: str, size: int) -> tuple[str, int, int]:
    """An exact, contiguous source span, centred on the densest query matches."""
    if len(text) <= size:
        return text, 0, len(text)
    wanted = terms(question)
    matches = [m for m in re.finditer(r"\w+", text) if m.group().casefold().replace("ё", "е") in wanted]
    centres = [m.start() for m in matches] or [0]
    centre = max(centres, key=lambda pos: sum(abs(m.start() - pos) <= size // 2 for m in matches))
    start = min(max(0, centre - size // 3), max(0, len(text) - size))
    end = min(len(text), start + size)
    # Avoid partial words without growing beyond the selected budget.
    while start < centre and start > 0 and text[start - 1].isalnum() and text[start].isalnum():
        start += 1
    while end > max(centre, start + size // 2) and end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        end -= 1
    return text[start:end], start, end


def context_messages(context: dict, question: str, system: str) -> list[dict]:
    data = json.dumps(context, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return [{"role": "system", "content": system},
            {"role": "user", "content": f"Контекст (JSON):\n{data}\n\nВопрос пользователя:\n{question}"}]


def plan_context(context: dict, question: str, system: str, *, count_tokens: Callable,
                 context_size: int, output_tokens: int, min_output_tokens: int = 128,
                 safety_tokens: int = 32) -> dict:
    """Fit complete structured facts against the backend's actual prompt counter.

    First remove redundant material and low-priority facts; retain at least one
    source/statistic and all explicitly named schema fields. Then shorten output
    if needed. Only irreducible instructions/question/constraints can fail.
    """
    if output_tokens < 1 or context_size < 1:
        raise AIError("Размер контекста и лимит ответа должны быть положительными.")
    work = deepcopy(json_safe(context))
    coverage = work.setdefault("context_coverage", {})
    coverage.setdefault("truncated", False)
    omitted = coverage.setdefault("omitted", {})
    safety = max(0, safety_tokens)
    minimum = min(output_tokens, max(1, min_output_tokens))
    baseline = count_tokens(context_messages({}, question, system))
    if baseline + minimum + safety > context_size:
        raise AIError("Вопрос и обязательные инструкции не помещаются в контекст модели даже без данных. "
                      "Сократите сам вопрос или выберите модель с большим контекстом.")

    # Remove repeated audit fields from the inference copy only. Full audit
    # records remain with the caller; fact values are never rounded or rewritten.
    sources = work.get("knowledge_sources") or []
    focused_sources = set()
    for source in sources:
        definition = source.pop("definition_span", None)
        for key in list(source):
            if key not in {"source_id", "document_id", "document_title", "page_number", "text", "section_title", "section_context"}:
                source.pop(key)
        if definition:
            start, end = definition["start"], definition["end"]
            text = source["text"]
            source.update(text=text[start:end], char_start=start, char_end=end, excerpted=True)
            focused_sources.add(id(source))
    originals = {id(source): source.get("text", "") for source in sources}
    table = work.get("table_result") or {}
    knowledge_table = work.get("knowledge_table") or {}
    for key in ("question", "selection", "source_snapshot", "explanation", "plan", "result_warning"):
        table.pop(key, None)

    stats = work.get("column_stats") or {}
    if stats:
        work["column_stats"] = dict(sorted(stats.items(), key=lambda item: -relevance(item[0], question)))
        stats = work["column_stats"]
    numeric = (table.get("result_summary") or {}).get("numeric_columns") or {}
    if numeric:
        table["result_summary"]["numeric_columns"] = dict(sorted(numeric.items(), key=lambda item: -relevance(item[0], question)))
        numeric = table["result_summary"]["numeric_columns"]
    columns = work.get("columns")
    if isinstance(columns, list) and columns and isinstance(columns[0], dict):
        columns.sort(key=lambda col: -relevance(col.get("name", ""), question))

    def mark(key: str, n: int = 1) -> None:
        coverage["truncated"] = True
        omitted[key] = omitted.get(key, 0) + n

    def measure():
        grouped = work.get("grouped_summary")
        if grouped:
            grouped["returned_groups"] = len(grouped.get("top_groups") or [])
            grouped["result_truncated"] = grouped["returned_groups"] < grouped.get("total_groups", 0)
        if table:
            table["context_rows"] = len(table.get("rows") or [])
            table["context_rows_truncated"] = table["context_rows"] < table.get("total_rows", 0)
        if knowledge_table:
            knowledge_table["context_rows"] = len(knowledge_table.get("rows") or [])
        messages = context_messages(work, question, system)
        return messages, count_tokens(messages)

    def reduce_context() -> bool:
        knowledge_rows = knowledge_table.get("rows") or []
        if len(knowledge_rows) > 1:
            knowledge_rows.pop()
            mark("knowledge_table.rows")
            return True
        for key, items in (("sample_rows", work.get("sample_rows")),
                           ("overview.columns", (work.get("overview") or {}).get("columns")),
                           ("top_correlations", work.get("top_correlations")),
                           ("profile_insights", work.get("profile_insights")),
                           ("table_result.columns", table.get("columns")),
                           ("table_result.rows", table.get("rows"))):
            if items:
                items.pop()
                mark(key)
                return True
        grouped_rows = (work.get("grouped_summary") or {}).get("top_groups") or []
        if len(grouped_rows) > 1:
            grouped_rows.pop()
            mark("grouped_summary.rows")
            return True
        # Omit unrelated columns first; named columns survive the packing step.
        for name, values in (("column_stats", stats), ("numeric_columns", numeric)):
            if len(values) > 1:
                last = next(reversed(values))
                if relevance(last, question) == 0:
                    values.pop(last)
                    mark(name)
                    return True
        if isinstance(columns, list) and len(columns) > 1 and relevance(columns[-1].get("name", ""), question) == 0:
            columns.pop()
            mark("schema.columns")
            return True
        for source in reversed(sources):
            neighbors = source.get("section_context") or {}
            if neighbors and (source is not sources[0] or len(sources) == 1):
                source.pop("section_context")
                mark("section_context")
                return True
        # Preserve the best contextual section ahead of redundant hits.
        if len(sources) > 2 and sources[0].get("section_context"):
            sources.pop()
            mark("knowledge_sources")
            return True
        # Retain the best source. Exact excerpt offsets remain relative to the
        # retrieved chunk, and the full chunk is retained in the audit record.
        for source in reversed(sources):
            if id(source) not in focused_sources and len(source.get("text", "")) > 160:
                text, start, end = evidence_excerpt(originals[id(source)], question, max(160, len(source["text"]) // 2))
                source.update(text=text, char_start=start, char_end=end, excerpted=True)
                mark("source_excerpts")
                return True
        if len(sources) > 1:
            sources.pop()
            mark("knowledge_sources")
            return True
        return False

    messages, input_tokens = measure()
    while input_tokens + output_tokens + safety > context_size and reduce_context():
        messages, input_tokens = measure()
    available = context_size - input_tokens - safety
    if available < minimum:
        raise AIError("Обязательные условия и запрошенные показатели не помещаются в контекст модели. "
                      "Уменьшите число показателей или используйте модель с большим контекстом.")
    actual_output = min(output_tokens, available)
    return {"messages": messages, "context": work, "inference": {
        "context_size": context_size, "input_tokens": input_tokens,
        "requested_output_tokens": output_tokens, "output_tokens": actual_output,
        "safety_tokens": safety, "output_reduced": actual_output < output_tokens,
        "adapted": bool(coverage["truncated"]) or actual_output < output_tokens,
    }}
