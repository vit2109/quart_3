"""JSON context budgeting without cutting values or losing selection constraints."""

from __future__ import annotations

from copy import deepcopy
import json
import math
from typing import Any

from core.exceptions import AIError


def json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(v) for v in value]
    return str(value)


def encode_context(payload: dict, max_chars: int) -> str:
    """Remove optional complete entries; filters and row counts are mandatory.

    The coverage record travels with the context, including saved AI reports.
    An impossible budget is rejected before inference, never repaired by slicing JSON.
    """
    work = deepcopy(json_safe(payload))
    coverage = work.setdefault("context_coverage", {})
    coverage.update(truncated=False, omitted={})

    def encode() -> str:
        grouped = work.get("grouped_summary")
        if grouped:
            grouped["returned_groups"] = len(grouped.get("top_groups") or [])
            grouped["result_truncated"] = grouped["returned_groups"] < grouped["total_groups"]
        table_result = work.get("table_result")
        if table_result:
            table_result["context_rows"] = len(table_result.get("rows") or [])
            table_result["context_rows_truncated"] = table_result["context_rows"] < table_result.get("total_rows", 0)
        return json.dumps(work, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    def omitted(key: str) -> None:
        coverage["truncated"] = True
        coverage["omitted"][key] = coverage["omitted"].get(key, 0) + 1

    # Examples and research are expendable before exact report statistics.
    lists = [
        ("sample_rows", work.get("sample_rows")),
        ("top_correlations", work.get("top_correlations")),
        ("grouped_summary.rows", (work.get("grouped_summary") or {}).get("top_groups")),
        ("profile_insights", work.get("profile_insights")),
        ("overview.columns", (work.get("overview") or {}).get("columns")),
        ("table_result.rows", (work.get("table_result") or {}).get("rows")),
        ("knowledge_sources", work.get("knowledge_sources")),
    ]
    for name, items in lists:
        while items and len(encode()) > max_chars:
            items.pop()
            omitted(name)
    stats = work.get("column_stats") or {}
    while stats and len(encode()) > max_chars:
        stats.pop(next(reversed(stats)))
        omitted("column_stats")
    summary = ((work.get("table_result") or {}).get("result_summary") or {}).get("numeric_columns") or {}
    while summary and len(encode()) > max_chars:
        summary.pop(next(reversed(summary)))
        omitted("table_result.result_summary.numeric_columns")
    if len(encode()) > max_chars:
        raise AIError(
            "Обязательные параметры отчёта не помещаются в контекст модели. "
            "Сократите число условий или увеличьте бюджет контекста."
        )
    return encode()


def check_token_budget(input_tokens: int, context_size: int, output_tokens: int) -> None:
    if output_tokens < 1 or context_size <= output_tokens or input_tokens + output_tokens > context_size:
        raise AIError(
            f"Контекст модели недостаточен: вход {input_tokens} токенов, "
            f"ответ {output_tokens}, доступно {context_size}. "
            "Сузьте вопрос или число источников либо увеличьте размер контекста модели."
        )
