"""Common audit sections for the UI-independent report exporters."""

import json


def audit_tables(report: dict) -> list[dict]:
    rows = []
    for label, key in (("Статус расчёта", "calculation_status"), ("Ошибка расчёта", "calculation_error"),
                       ("Вопрос", "question"), ("Модель", "model"), ("Backend", "backend"),
                       ("Версия пояснения", "prompt_version"), ("Параметры выборки", "selection"),
                       ("Фильтры", "filters"), ("Версия источника", "source_snapshot"),
                       ("Охват контекста AI", "context_coverage"), ("Параметры LLM", "inference"),
                       ("Поиск источников", "retrieval")):
        value = report.get(key)
        if value is not None:
            rows.append({"Параметр": label, "Значение": json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value})
    tables = [{"title": "Параметры и статус отчёта", "columns": ["Параметр", "Значение"], "rows": rows}] if rows else []
    sources = report.get("knowledge_sources") or []
    if sources:
        tables.append({"title": "Источники пояснения", "columns": ["Ссылка", "Документ", "Фрагмент", "Страница", "Текст"], "rows": [
            {"Ссылка": s.get("source_id"), "Документ": s.get("document_title"), "Фрагмент": s.get("chunk_id"),
             "Страница": s.get("page_number"), "Текст": s.get("text") or s.get("preview")}
            for s in sources
        ]})
    return tables


def chart_data_table(chart: dict) -> dict:
    datasets = chart.get("datasets") or []
    labels = chart.get("labels") or []
    rows = []
    for series in datasets:
        for i, value in enumerate(series.get("data") or []):
            point = value if isinstance(value, dict) else {"y": value}
            rows.append({"Ряд": series.get("label"), "Категория": labels[i] if i < len(labels) else i + 1,
                         "X": point.get("x"), "Значение": point.get("y")})
    return {"title": f"Данные диаграммы: {chart.get('title') or chart.get('type')}",
            "columns": ["Ряд", "Категория", "X", "Значение"], "rows": rows}
